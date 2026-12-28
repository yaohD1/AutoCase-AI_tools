"""调试执行：把**生成好的脚本**一步一步跑，能暂停、单步，失败时把浏览器留在现场。

和 `debug.py` 的区别要说清楚，两个名字很像但解决的不是一回事：

- `debug.py` 调试的是**录制 IR**——自己解释执行，不碰生成物；
- 这里调试的是**生成物**（.robot / .spec.ts）——由框架自己去跑，我们只在步骤边界插桩。

`debug.py` 那套能拿到「第几步、命中几个元素」，因为步骤是我们自己解释的；这里拿不到，
框架只告诉我们「第几个关键字、成功还是失败」。所以这里显示的是**代码行**，
行号靠解析源码 + 按顺序对齐得来。

停下来的位置仍只到**顶层步骤**，但用户需要知道「这一步里面跑到哪一行」——比如
`查询终端导入日志` 卡在某个 `Wait Until` 上。所以 listener 会额外上报当前调用栈，
父进程把栈里的关键字名映射到 `*** Keywords ***` 的正文行，前端在下半栏跟着高亮。
关键字定义常在 `Resource` 指向的页面对象层（人工写的用例尤其如此），所以这张索引
沿 Resource 递归展开，每条正文带上所在文件；前端按文件加载源码、按各自的行号高亮。
单步和断点仍停在顶层：进入每一行会让「单步」变成几十次点击，成本远高于收益。

为什么不是通用调试器（pdb / debugpy / DAP）：
生成物里一行就是一个关键字，`点击按钮` 这一行内部是 Selenium 的几十行。停在这几十行
中间对人没有意义——真正要看的是「点完这一下，页面变成什么样了」。停在关键字边界
既够用，又不用接管目标项目的 Python 进程（那会把 robot 自己的异常处理搅乱）。
"""
import json
import os
import re
import threading
import time
import xml.etree.ElementTree as ElementTree
from pathlib import Path

# 解析源码时最多认这么多步：一条用例超过这个数基本是模板生成的，
# 再多给前端也看不过来，而且 state.json 每步都要重写一遍。
MAX_STEPS = 500
# 终态：到了这里就不能再被收尾盖掉（failed 可能是保现场的失败态）。
TERMINAL_STATUSES = ('done', 'failed', 'stopped', 'timeout', 'error')

SECTION_RE = re.compile(r'^\*{2,}\s*(.*?)\s*\*{2,}\s*$')
# Robot 的单元格分隔是「2 个以上空格」或制表符，单个空格是单元格内容的一部分
# （`Go To    https://a b` 里那个空格属于参数）。
CELL_RE = re.compile(r'\t| {2,}')
# 用例级的设置项，不是执行步骤，不该出现在步骤列表里。
SETTING_RE = re.compile(r'^\[\s*(documentation|tags|setup|teardown|timeout|template)\s*\]',
                        re.IGNORECASE)
# `${x}=    Evaluate    ...` 的第一个单元格是赋值目标，不是关键字名。
# 不剥掉的话步骤列表里全是 `${options}=`、`${file}=`，用户根本看不出这步在干什么。
ASSIGN_RE = re.compile(r'^[$@&]\{[^}]*\}=?$')
# 关键字正文里的控制结构。它们不是「调用」，listener 也不会以 type=Keyword 报上来，
# 混进 calls 会让行号匹配错位。
KEYWORD_STRUCTURE = {'for', 'end', 'if', 'else', 'else if', 'while', 'try', 'except',
                     'finally', 'return', 'break', 'continue', 'var'}

# `Resource` 只在 `*** Settings ***` 段里成立。路径允许带 `${CURDIR}`/`${EXECDIR}`，
# 这两个 Robot 自己会展开，静态解析时按同样规则补全，否则跨目录引用全找不到。
RESOURCE_RE = re.compile(r'^\s*Resource\s{1,}(.+?)\s*$', re.IGNORECASE)
# 一个用例正常带 20~30 个资源文件（实测这个项目 24 个）。80 已经能兜住「公共关键字
# 全 import」的极端写法；再多基本是路径写错或循环展开，继续走只会更慢。
MAX_RESOURCE_FILES = 80
MAX_RESOURCE_DEPTH = 6


class DebugError(Exception):
    pass


def _norm(name):
    """`BuiltIn.Log` 和源码里的 `Log` 是同一个关键字，比对时要去掉库前缀。"""
    return (name or '').split('.')[-1].strip().lower()


def parse_robot_steps(path, test_name=None):
    """把 .robot 源文件解析成「第几行是什么步骤」。

    Robot 3.1.2 不给位置信息（listener 的 attrs 里没有 lineno，TestSuiteBuilder 解析
    出来的 keyword 节点也没有），所以行号只能自己从源码里数。

    只认 `*** Test Cases ***` 段里、指定用例名下的缩进行。`[Documentation]` 这类
    设置项、注释、`...` 续行都不算步骤。
    """
    try:
        lines = Path(path).read_text(encoding='utf-8', errors='replace').splitlines()
    except OSError as exc:
        raise DebugError('读不到源码文件：%s' % exc)

    in_cases = False
    current = None
    # 按用例名分组：用例名对不上时还能退回第一个，不至于整页空白。
    buckets = {}
    order = []
    for lineno, raw in enumerate(lines, 1):
        head = SECTION_RE.match(raw)
        if head:
            in_cases = head.group(1).strip().lower() in ('test cases', 'test case', 'tasks', 'task')
            current = None
            continue
        if not in_cases:
            continue
        stripped = raw.strip()
        if not stripped or stripped.startswith('#'):
            continue
        # 用例名行不缩进；步骤行必须以空格或制表符开头。
        if raw[:1] not in (' ', '\t'):
            current = stripped
            if current not in buckets:
                buckets[current] = []
                order.append(current)
            continue
        if current is None:
            continue
        if SETTING_RE.match(stripped) or stripped.startswith('...'):
            continue
        cells = [cell for cell in CELL_RE.split(stripped) if cell]
        while len(cells) > 1 and ASSIGN_RE.match(cells[0]):
            cells = cells[1:]
        if not cells or len(buckets[current]) >= MAX_STEPS:
            continue
        buckets[current].append({
            'no': len(buckets[current]) + 1,
            'name': cells[0],
            'text': stripped,
            'lineno': lineno,
        })

    if not buckets:
        raise DebugError('在 %s 里没解析到「*** Test Cases ***」段或任何步骤' % Path(path).name)
    matched = bool(test_name) and test_name in buckets
    steps = buckets[test_name] if matched else buckets[order[0]]
    for item in steps:
        item.update({'status': 'pending', 'ms': None, 'error': None})
    return steps, matched


def parse_robot_keywords(path, root=None):
    """把 `*** Keywords ***` 里每个用户关键字的正文解析出来——**跨文件**。

    为什么需要它：调试一旦停在某个步骤上，用户要看的是「这个关键字跑到第几行」。
    Robot 3.1.2 的 listener 只给名字，行号得自己从源码里数，所以先把每个关键字的
    正文起止行和「可执行的调用行」都记下来，listener 进到下一层时按名字对号入座。

    **为什么必须跨文件**：人工写的用例基本不在自己文件里写关键字，正文全在
    `Resource` 指定的页面对象层——只解析本文件的话这张表是空的，调试下半栏永远
    不出现，用户以为功能坏了。这里沿 `Resource` 递归展开，每个正文带上 `file`
    （相对 root 的路径），listener 原样透传给前端，前端才知道该加载哪个文件。

    优先级沿用 Robot 的搜索顺序：本文件的定义优先于它 import 的资源；同级资源里
    **后 import 的优先**（DFS 先展开子资源、再合并本文件，后合并的覆盖先合并的）。

    `calls` 只放真正会触发 listener 事件的调用行，行号是**各自文件内**的行号。
    """
    path = Path(path)
    base = Path(root) if root else path.resolve().parent
    index = {}
    seen = set()
    _collect_keywords(path, base, index, seen, 0)
    return index


def _collect_keywords(path, root, index, seen, depth):
    """递归一个文件：先展开它 import 的资源，再用自己的定义覆盖。"""
    try:
        key = os.path.normcase(str(Path(path).resolve()))
    except OSError:
        return
    if key in seen or depth > MAX_RESOURCE_DEPTH or len(seen) >= MAX_RESOURCE_FILES:
        return
    seen.add(key)
    try:
        text = _read_source(path)
    except OSError:
        # 单个文件读不到不该让整次调试起不来：调用它的那一步最多是高亮不准。
        return
    defs, imports = _parse_keyword_file(text)
    rel = _rel_posix(path, root)
    for body in defs.values():
        body['file'] = rel
    for raw in imports:
        target = _resource_target(path, raw)
        if target is not None:
            _collect_keywords(target, root, index, seen, depth + 1)
    # 放在子资源之后合并：本文件自己的定义优先级更高。
    index.update(defs)


def _parse_keyword_file(text):
    """一次扫完：`*** Keywords ***` 的正文 + `*** Settings ***` 里的 Resource 引用。"""
    defs = {}
    imports = []
    section = ''
    current = None
    for lineno, raw in enumerate(text.splitlines(), 1):
        head = SECTION_RE.match(raw)
        if head:
            section = head.group(1).strip().lower()
            current = None
            continue
        stripped = raw.strip()
        if section in ('settings', 'setting'):
            if stripped and not stripped.startswith('#'):
                found = RESOURCE_RE.match(raw)
                if found:
                    imports.append(found.group(1).strip())
            continue
        if section not in ('keywords', 'keyword'):
            continue
        if not stripped or stripped.startswith('#'):
            continue
        # 关键字名不缩进；缩进的都是正文。用例正文里的空行不影响归属。
        if raw[:1] not in (' ', '\t'):
            current = {'name': stripped, 'lineno': lineno, 'end': lineno, 'calls': []}
            defs[_norm(stripped)] = current
            continue
        if current is None:
            continue
        current['end'] = lineno
        if stripped.startswith('...'):
            continue
        cells = [cell for cell in CELL_RE.split(stripped) if cell]
        while len(cells) > 1 and ASSIGN_RE.match(cells[0]):
            cells = cells[1:]
        if not cells:
            continue
        # `[Arguments]` / `[Teardown]` 是关键字自己的设置项，不是调用。
        if cells[0].startswith('['):
            continue
        if _norm(cells[0]) in KEYWORD_STRUCTURE:
            continue
        current['calls'].append({'lineno': lineno, 'name': cells[0]})
    return defs, imports


def _read_source(path):
    """按 BOM → utf-8 → gbk 依次试。老项目里 `Resource` 有 GBK 的，硬按 utf-8

    读会把关键字名解成乱码，listener 那边按名字就永远对不上。
    """
    raw = Path(path).read_bytes()
    if raw.startswith(b'\xef\xbb\xbf'):
        return raw.decode('utf-8-sig', errors='replace')
    for encoding in ('utf-8', 'gbk'):
        try:
            return raw.decode(encoding)
        except UnicodeDecodeError:
            continue
    return raw.decode('utf-8', errors='replace')


def _resource_target(importer, raw):
    """把 `Resource` 那一格解析成真实文件。解不出来就返回 None，不猜。"""
    text = str(raw or '').strip().strip('"').strip("'")
    if not text or text.startswith('#'):
        return None
    # Robot 自己会展开这两个内置变量；其它变量静态求不出值，跳过比猜错强。
    text = text.replace('${CURDIR}', str(Path(importer).parent))
    text = text.replace('${EXECDIR}', os.getcwd())
    if '${' in text or '%{' in text:
        return None
    candidate = Path(text)
    if not candidate.is_absolute():
        candidate = Path(importer).parent / candidate
    try:
        candidate = candidate.resolve()
    except OSError:
        return None
    return candidate if candidate.is_file() else None


def _rel_posix(path, root):
    try:
        rel = os.path.relpath(str(path), str(root))
    except ValueError:          # 跨盘符（Windows 上才有），给绝对路径
        rel = str(path)
    return rel.replace('\\', '/')


def _atomic_write(path, data):
    """先写临时文件再 replace，失败要重试。

    Windows 上目标文件正被读取时 `os.replace` 会抛 PermissionError（实测并发读 +
    3000 次替换失败 2124 次）。listener 每 60ms 读一次 control.json，撞上的话
    「继续/单步」这一次点击就丢了，用户点了没反应。所以重试几次再放手。
    """
    tmp = str(path) + '.tmp'
    with open(tmp, 'w', encoding='utf-8') as fh:
        json.dump(data, fh, ensure_ascii=False)
    for attempt in range(8):
        try:
            os.replace(tmp, str(path))
            return
        except PermissionError:
            time.sleep(0.004 * (attempt + 1))
        except OSError:
            return


def _latest_shot(folder):
    """这次执行留下的最新一张失败截图，路径相对运行目录，给前端 <img> 用。

    按修改时间取最新，不能按文件名：字符串里 `-10.png` 排在 `-9.png` 前面。
    没有截图（比如还没失败过、或站点没产生）就回空串，前端据此不渲染。
    """
    root = Path(folder).parent
    try:
        # listener 失败瞬间自己留的图优先：项目自定义截图目录时 rf-0/ 里可能没有。
        own = Path(folder) / 'shots' / 'failure.png'
        if own.is_file():
            return own.relative_to(root).as_posix()
        shots = list((root / 'rf-0').glob('selenium-screenshot-*.png'))
        if not shots:
            return ''
        shots.sort(key=lambda path: path.stat().st_mtime)
        return shots[-1].relative_to(root).as_posix()
    except OSError:
        return ''


def _read_analysis(folder):
    """读 AI 分析结果。没分析过、或文件正在被替换时返回 None。

    写的一方是原子替换（analysis.py 先写 .tmp 再 os.replace），这里读不到就当没有：
    分析面板是辅助信息，读失败不该影响调试页本身。
    """
    try:
        with open(Path(folder) / 'analysis.json', encoding='utf-8') as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def _read_probe(folder):
    """读失败瞬间 listener 写的页面定位探测；没探测过/正在替换时返回 None。

    和 analysis.json 一样是附加事实：读不到就当没有，不能影响调试页本身。
    """
    try:
        with open(Path(folder) / 'probe.json', encoding='utf-8') as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


PICK_FILE = 'pick.json'
PICK_SPECS_FILE = 'pick_specs.json'
AI_QUERY_FILE = 'ai_query.json'
AI_QUERY_RESULT_FILE = 'ai_query_result.json'


def _read_json(path):
    try:
        with open(path, encoding='utf-8') as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def _rf_specs(snap):
    """从页面快照生成 Robot/Selenium 候选定位（只取 rf_ 组，按 RF 偏好排序）。"""
    from app.services.recording.locators import build_specs, pool_for
    counted = [{'kind': s['kind'], 'desc': s['desc'], 'spec': s}
               for s in build_specs(snap or {}) if str(s.get('kind') or '').startswith('rf_')]
    return [item['spec'] for item in pool_for('robot-selenium', counted)]


def _write_pick_specs(folder, pick):
    """父进程看到拾取快照后生成候选定位，交给 listener 在页面里逐条计数。

    pick.json 里只存了 snap（原始快照）；候选的生成/排序用本项目自己的 locators，
    listener 跑在目标项目环境里 import 不到这些代码，所以由父进程算好写进
    pick_specs.json，listener 只负责在页面里数命中数。
    """
    specs = []
    for spec in _rf_specs(pick.get('snap') or {}):
        args = spec.get('args') or []
        raw = str(args[0]) if args else ''
        if raw.startswith('xpath='):
            strategy, value = 'xpath', raw[6:]
        elif raw.startswith('css='):
            strategy, value = 'css', raw[4:]
        else:
            continue
        specs.append({'kind': spec.get('kind'), 'desc': spec.get('desc'),
                      'strategy': strategy, 'value': value})
    payload = {'id': pick.get('id'), 'step': pick.get('step'), 'specs': specs,
               'mark': str((pick.get('snap') or {}).get('_mark') or '')}
    _atomic_write(Path(folder) / PICK_SPECS_FILE, payload)


def _pick_item_label(it):
    """序号下拉框里一行匹配的说明：优先行文本（一排「删除」只有行文本分得清），其次自身文本。"""
    for field in ('row', 'text'):
        text = str(it.get(field) or '').strip()
        if text:
            return text if len(text) <= 28 else text[:27] + '…'
    return '<%s>' % (it.get('tag') or '元素')


def _pick_view(folder, pick):
    """给前端的一份拾取视图：元素摘要 + 按 RF 偏好排序的候选 + 推荐那条。

    多命中的候选（count > 1）额外带 items / options：
    - items：页面上前几个匹配的摘要（第几个、行文本、是否可见）；
    - options：每个序号对应的「可复制定位」，xpath 用 inline_nth 把序号写进表达式
      （xpath=(...)[n]），Selenium 直接拿去用；css 带不了序号，indexable=False。
    默认选中目标元素所在的那个序号（counted.index），所以直接复制就是对的；
    目标不在匹配里（index 为空）时不给默认值，必须由人在下拉框里选。
    """
    from app.services.recording.locators import inline_nth, pick_for, pool_for
    snap = pick.get('snap') or {}
    counted = pick.get('counted') or []
    primary = pick_for('robot-selenium', counted) if counted else None
    ordered = pool_for('robot-selenium', counted) if counted else []
    candidates = []
    for item in ordered:
        spec = item.get('spec') or {}
        raw = str((spec.get('args') or [''])[0])
        if raw.startswith('xpath='):
            locator = raw
        elif raw.startswith('css='):
            locator = raw
        else:
            locator = str(item.get('desc') or '')
        count = item.get('count')
        index = item.get('index')
        indexable = False
        options = []
        if isinstance(count, int) and count > 1:
            # 只有 xpath 能把序号写进定位表达式；css 交给调用方按不可索引处理。
            inline_ok, _ = inline_nth(locator, 0)
            indexable = inline_ok != locator
            if indexable:
                for it in (item.get('items') or [])[:12]:
                    try:
                        n = int(it.get('index'))
                    except (TypeError, ValueError):
                        continue
                    options.append({
                        'index': n, 'label': _pick_item_label(it),
                        'text': str(it.get('text') or ''), 'visible': it.get('visible') is not False,
                        'locator': inline_nth(locator, n)[0],
                        'option': it.get('index'),
                    })
        effective = locator
        if indexable and isinstance(index, int) and index >= 0:
            effective = inline_nth(locator, index)[0]
        candidates.append({
            'kind': item.get('kind'), 'desc': item.get('desc'),
            'base': locator, 'locator': effective,
            'count': count, 'index': index, 'indexable': indexable,
            'options': options,
            'relation': item.get('relation'), 'volatile': bool(item.get('volatile')),
            'vendor': bool(item.get('vendor')),
            'recommended': bool(primary and item.get('desc') == primary.get('desc')),
        })
    recommended = next((c for c in candidates if c['recommended']), None)
    element = {
        'tag': snap.get('tag') or '', 'id': snap.get('id') or '',
        'name': snap.get('name') or '', 'text': snap.get('text') or '',
        'role': snap.get('role') or '', 'visible': pick.get('visible'),
    }
    return {
        'id': pick.get('id'), 'step': pick.get('step'),
        'phase': pick.get('phase') or 'picked',
        'error': pick.get('error') or '',
        'element': element, 'candidates': candidates,
        'recommended': recommended.get('locator') if recommended else '',
        'at': pick.get('at') or '',
    }


def _pick_state(folder, on=False, pick_id=None, step=None):
    """读拾取结果；拿到 snap 阶段就顺手生成 pick_specs.json 让 listener 去计数。

    幂等：同一个 id 的规格只写一次，state() 每 300ms 轮询一次不会反复重写文件。
    还没点到元素时 pick.json 不存在，返回一个 waiting 视图让前端知道拾取正在进行。
    旧一轮的 pick.json 不再显示：只认当前这轮（或当前 on 时）的结果。
    """
    pick = _read_json(Path(folder) / PICK_FILE)
    if pick and pick_id and pick.get('id') not in (None, pick_id):
        # 上一轮拾取的残留结果：这一轮已经重新发起，不能拿旧元素冒充新结果。
        # pick_id 为 0 表示父进程重启过、只从落盘文件重建：没有「当前轮」，显示最后一次结果。
        pick = None
    if not pick:
        if not on:
            return None
        return {'on': True, 'id': pick_id, 'step': step, 'phase': 'waiting',
                'error': '', 'element': None, 'candidates': [],
                'recommended': '', 'at': ''}
    if pick.get('phase') == 'cancelled':
        # 取消的那一轮没有元素/候选，统一成同一套字段，前端不用到处判空。
        return {'on': bool(on), 'id': pick.get('id'), 'step': pick.get('step'),
                'phase': 'cancelled', 'error': '', 'element': None,
                'candidates': [], 'recommended': '', 'at': pick.get('at') or ''}
    phase = pick.get('phase') or ''
    if phase == 'snap' and pick.get('snap'):
        specs_path = Path(folder) / PICK_SPECS_FILE
        specs = _read_json(specs_path)
        if not specs or specs.get('id') != pick.get('id'):
            try:
                _write_pick_specs(folder, pick)
            except OSError:
                pass
    view = _pick_view(folder, pick)
    view['on'] = bool(on)
    return view


# output.xml 只在跑完时写一次，但前端每 300ms 轮询一次；每次都解析一个可能几 MB 的
# 文件毫无意义，按 (mtime, size) 缓存一份。
_WARN_CACHE = {}
_WARN_LIMIT = 5
_ERROR_LINE = re.compile(r"Error in file '([^']+)':\s*(.*)", re.S)


def _parse_import_errors(path):
    """从 output.xml 的 `<errors>` 里取「库/资源文件导入失败」。

    这些错误进不了 listener（实测 Robot 3.1.2 不把它当 log_message 推给监听器），
    只写在 output.xml 里。它们不判失败，但用到对应库的关键字一跑就报「找不到关键字」，
    用户看到的是一个莫名其妙的失败，所以要在界面上先说明。
    """
    try:
        root = ElementTree.parse(str(path)).getroot()
    except (OSError, ElementTree.ParseError):
        # 文件还没写完或被截断：这一轮先当没有，下次轮询再读。
        return []
    items = []
    seen = set()
    for node in root.findall('./errors/msg'):
        text = (node.text or '').strip()
        if not text:
            continue
        # 只取第一行：后面是 traceback 和 PYTHONPATH，界面上放不下也不需要。
        head = text.splitlines()[0]
        match = _ERROR_LINE.search(head)
        if match:
            name = Path(match.group(1).replace('\\', '/')).name
            detail = match.group(2)
        else:
            name, detail = '', head
        detail = re.sub(r'\s+', ' ', detail).strip()[:180]
        if not detail or (name, detail) in seen:
            continue
        seen.add((name, detail))
        items.append({'file': name, 'text': detail})
        if len(items) >= _WARN_LIMIT:
            break
    return items


def _import_warnings(folder):
    """这次执行留下的导入错误（带缓存）。没有 output.xml 就是空列表。"""
    path = Path(folder).parent / 'rf-0' / 'output.xml'
    try:
        stat = path.stat()
    except OSError:
        return []
    stamp = (stat.st_mtime_ns, stat.st_size)
    cached = _WARN_CACHE.get(str(path))
    if cached and cached[0] == stamp:
        return cached[1]
    items = _parse_import_errors(path)
    if len(_WARN_CACHE) > 64:
        # 一次调试一个目录，正常远到不了这个数；真到了说明跑了很多轮，
        # 留着也没人再查，清掉比慢慢涨着好。
        _WARN_CACHE.clear()
    _WARN_CACHE[str(path)] = (stamp, items)
    return items


class DebugRun:
    """一次调试执行的父进程侧：管文件协议、给前端出状态、把命令写回去。"""

    def __init__(self, run_id, workspace, case, artifacts):
        self.run_id = run_id
        self.workspace = Path(workspace) if workspace else None
        self.case = case or {}
        self.dir = Path(artifacts) / 'debug'
        self.mode = 'pause'
        self.rev = 1
        self.steps = []
        self.matched = False
        self.error = None
        # 断点步骤号（1-based）。空集合 = 一路跑到底。
        self.breaks = set()
        # 拾取定位：递增 id（每次拾取一轮一个新 id，listener 按 id 去重）+ 当前是否在拾取。
        self.pick_id = 0
        self.pick_on = False
        self.pick_step = None
        # 悬停预览：seq 递增（listener 按 seq 去重）+ 当前要框的定位（'' = 收框）。
        # 和拾取分开：拾取是蓝框跟鼠标走，预览只是「这条定位会框住谁」的红框。
        self.preview_seq = 0
        self.preview_req = {'seq': 0, 'locator': ''}
        # AI 只读页面查询：和 listener 走文件协议（请求/结果各一个 JSON），同一时刻只发一条。
        self._ai_lock = threading.Lock()
        self._ai_seq = 0
        # 上一次成功读到的 state.json 快照。读失败时沿用它，而不是凭空造一个 starting：
        # 前端每 300ms 轮询一次，状态字抖一拍就会让调试栏收起/展开、被测窗口忽宽忽窄。
        self._last_raw = None

    # ---------- 准备 ----------

    def prepare(self, mode='pause'):
        """解析源码、落初始状态。返回 self 便于链式调用。"""
        self.dir.mkdir(parents=True, exist_ok=True)
        file = self.case.get('file') or ''
        source = (self.workspace / file) if self.workspace and file else None
        if source is None or not source.is_file():
            raise DebugError('找不到用例文件：%s' % (file or '（空）'))
        self.steps, self.matched = parse_robot_steps(source, self.case.get('title'))
        # 关键字体单独落一个文件给 listener 读：塞进 state.json 会让前端每 300ms
        # 轮询都拖着几十行源码，而且 listener 的 _save 每次都要把它整份重写一遍。
        # 跨文件之后这张表会带上整条 Resource 链（这个项目实测 24 个文件 / 400 个
        # 关键字），所以只存行号和调用行，正文由前端按 file 去源码接口拿。
        self.keywords = parse_robot_keywords(source, root=self.workspace)
        _atomic_write(self.dir / 'keywords.json', self.keywords)
        self.mode = 'run' if mode == 'run' else 'pause'
        _atomic_write(self.dir / 'state.json', {
            'status': 'starting',
            'index': 0,
            'total': len(self.steps),
            'current': None,
            'steps': self.steps,
            'error': None,
            'test': self.case.get('title') or '',
            # 用例文件路径必须落盘：跑完被注销后，父进程只能靠这份 state.json 重建
            # 一份只读的 DebugRun（case 是空的）。少了这一项，重启后 /debug 接口回的
            # file 就是空串，前端拿它去保存会得到「没有指定文件」——界面上的代码还在，
            # 点保存却报错，看起来毫无道理。
            'file': file,
            # 工作区也要落盘：失败后点「AI 分析」要回读脚本原文，而那时可能已经
            # 不是内存里那个 DebugRun 了（重启过后只能从 state.json 重建）。
            'workspace': str(self.workspace) if self.workspace else '',
            # 本次调试开始时间：分析失败截图时用来区分本轮新图和上一轮残留的旧图。
            'started_at': time.strftime('%Y-%m-%d %H:%M:%S'),
        })
        _atomic_write(self.dir / 'control.json', {'mode': self.mode, 'rev': self.rev,
                                                  'stop': False, 'breaks': [],
                                                  'pick': {'id': 0, 'on': False, 'step': None},
                                                  'preview': {'seq': 0, 'locator': ''}})
        return self

    def _write_control(self, stop=False):
        """控制文件的唯一写入口。

        断点存在这里而不是单独一个文件：listener 每步只读一次文件，
        分成两份会让「暂停在第 3 步时加了个断点」这种操作产生竞态。
        """
        _atomic_write(self.dir / 'control.json', {
            'mode': self.mode,
            'rev': self.rev,
            'stop': stop,
            # 断点按步骤号升序，读出来的人和日志都好对。
            'breaks': sorted(self.breaks),
            'pick': {'id': self.pick_id, 'on': self.pick_on, 'step': self.pick_step},
            'preview': self.preview_req or {'seq': 0, 'locator': ''},
        })

    def listener_path(self):
        # 文件名必须写成 RfDebugListener.py（大驼峰），而且要**和类名完全一致**：
        # robot 加载 `--listener xxx.py` 时是按文件名去找同名属性的，找不到就退回
        # 整个模块，然后报「没有 ROBOT_LISTENER_API_VERSION」——报错和真正的原因
        # 完全对不上，所以这里不能改成 snake_case。
        return str(Path(__file__).with_name('RfDebugListener.py'))

    def env(self):
        return {'AUTOCASE_DEBUG_DIR': str(self.dir)}

    # ---------- 读状态 ----------

    def _read_state(self):
        path = self.dir / 'state.json'
        # 读也可能撞上 listener 正在替换文件（同样是 Windows 的共享冲突）。
        # 重试两次，还读不到就沿用上一次成功读到的快照——不能凭空造一个 'starting'：
        # 前端每 300ms 轮询一次，状态字只要抖一拍（running → starting → running），
        # 依赖状态的逻辑就会来回切（调试栏收起/展开、被测窗口忽宽忽窄）。
        for attempt in range(3):
            try:
                with open(path, encoding='utf-8') as fh:
                    raw = json.load(fh)
                if isinstance(raw, dict):
                    self._last_raw = raw
                    return raw
            except (OSError, ValueError):
                pass
            if attempt < 2:
                time.sleep(0.01)
        if isinstance(self._last_raw, dict):
            # 给副本：调用方改返回的 dict 不该污染下一次兜底。
            return dict(self._last_raw)
        return {'status': 'starting', 'index': 0, 'total': len(self.steps),
                'steps': self.steps, 'error': None}

    def phase(self):
        """只读状态字（watchdog 每秒都要看，不走 state() 的截图/分析文件读取）。"""
        return (self._read_state().get('status') or 'starting')

    def state(self):
        """给前端的一份快照。行号对不上的步骤会标出来，不假装精确。"""
        raw = self._read_state()
        steps = raw.get('steps') or []
        drift = []
        for item in steps:
            actual = item.get('actual')
            if actual and _norm(actual) != _norm(item.get('name')):
                drift.append(item.get('no'))
        pick = _pick_state(self.dir, on=self.pick_on, pick_id=self.pick_id,
                           step=self.pick_step)
        if pick and self.pick_on and pick.get('phase') in ('done', 'cancelled', 'error'):
            # 这一轮已经有结果（点中了 / 取消了 / 出错了）：拾取自动收尾，
            # 不然界面上还挂着「结束拾取」，浏览器里却早就不在拾取模式了。
            self.pick_on = False
            pick['on'] = False
            try:
                self._write_control()
            except OSError:
                pass
        elif pick and not self.pick_on and pick.get('id') == self.pick_id:
            # 显式结束拾取（点「结束拾取」或放行）后：结果还在（有元素/候选就保留），
            # 但不该再显示成「等点选」；只有 waiting 这种半截态才清掉。
            if pick.get('phase') == 'waiting':
                pick = None
        return {
            'run_id': self.run_id,
            'status': raw.get('status') or 'starting',
            'index': raw.get('index') or 0,
            'total': raw.get('total') or len(steps),
            'current': raw.get('current'),
            'steps': steps,
            'error': raw.get('error') or self.error,
            'test': raw.get('test') or self.case.get('title') or '',
            # 内存里的 DebugRun 有 case，落盘重建的那份没有：优先用 state.json 里的，
            # 它才是「这次调试到底在跑哪个文件」的唯一可靠来源。
            'file': raw.get('file') or self.case.get('file') or '',
            'mode': self.mode,
            'rev': self.rev,
            'matched': self.matched,
            # 有循环或源码被改过时，行号会漂。宁可明说，也不要给一个看着精确的错行号。
            'drift': drift,
            'browser': raw.get('browser'),
            'breaks': sorted(self.breaks),
            # 关键字体内部的执行位置。null = 当前停在顶层步骤边界，没有更深的行。
            # 结构见 RfDebugListener._frame_of：path / lineno / kw / kw_start / kw_end / file。
            'frame': raw.get('frame'),
            # 停在某一步内部（点过「进入」）：进度仍算顶层那一步，界面上只换坐标说明。
            'inside': bool(raw.get('inside')),
            # 当前这一帧有没有正文、能不能再往下进。库关键字（Sleep / Click）没有正文，
            # 置灰「进入」按钮，而不是让人点一下之后什么都没发生。
            'can_into': bool(raw.get('can_into')),
            # 焦点所在帧 id。前端只需要知道「进没进去」，0 就是没进。
            'focus': int(raw.get('focus') or 0),
            # 失败画面。老的分析结果里没有 shot 字段，靠这一项兜底：
            # 用户重新分析之前也能在面板上看到当时页面长什么样。
            'shot': _latest_shot(self.dir),
            # 失败发生在哪一侧：None = 普通步骤，suite_setup / test_setup /
            # suite_teardown / test_teardown = 前置后置。它们不占步骤号，
            # 前端据此把「第 N 步失败」换成「套件前置失败」。
            'stage': raw.get('stage'),
            # 前置 / 后置阶段跑完后的摘要：阶段名、耗时、被忽略的失败明细（listener
            # 写进 state.json）。测试报告要摆「套件前置 · 31.5s」「其中 3 处失败被忽略」，
            # 以前只给 AI 分析用，现在随快照一起给前端。
            'stage_trace': raw.get('stage_trace') or [],
            # 库/资源文件导入失败的提示。不判失败，但相关关键字一跑就报找不到。
            'warnings': _import_warnings(self.dir),
            # AI 分析结果（失败后点「AI 分析」才有）。单独一个文件：listener 会整份
            # 重写 state.json，把几十行结论塞进去等于每步都重写一遍。
            'analysis': _read_analysis(self.dir),
            # 失败瞬间的页面定位探测（listener 写 probe.json）：命中数/可见性/遮挡。
            # 没失败、没探到或读不到时是 None。
            'probe': _read_probe(self.dir),
            # 本次调试的起止时间与总耗时（毫秒）：终态时 listener/父进程落盘，
            # 前端徽标旁边显示「耗时 x.xs」；老状态文件没有就返回 None。
            'started_at': raw.get('started_at'),
            'finished_at': raw.get('finished_at'),
            'elapsed_ms': raw.get('elapsed_ms'),
            # 拾取定位：waiting（等点选）/ snap（已点，等计数）/ done（有候选）/
            # cancelled / error；没拾取过是 None。父进程在这里按需生成 pick_specs.json。
            'pick': pick,
        }

    # ---------- 拾取定位 ----------

    def pick(self, action='start'):
        """开始 / 结束拾取。不动 rev：拾取不是放行命令，不该让暂停中的执行跑起来。"""
        if action == 'start':
            self.pick_id += 1
            self.pick_on = True
            self.pick_step = self._read_state().get('current')
            for name in (PICK_FILE, PICK_SPECS_FILE):
                try:
                    (self.dir / name).unlink()
                except OSError:
                    pass
        elif action == 'stop':
            self.pick_on = False
        else:
            raise DebugError('不认识的拾取命令：%s' % action)
        # 开始新一轮拾取时把悬停预览收掉：页面上马上要挂蓝色拾取层，别叠个红框。
        self._drop_preview()
        self._write_control()
        return self.state()

    # ---------- 悬停预览定位 ----------

    def preview(self, locator=''):
        """悬停预览：把「要框哪条定位」写进控制文件，listener 在被测页面里画红框。

        空字符串 = 收框。和拾取一样**不动 rev**：预览不是放行命令，不该让暂停
        中的执行跑起来。前端悬停有防抖，一次悬停最多一次小文件写入。
        """
        self.preview_seq += 1
        text = str(locator or '').strip()
        self.preview_req = {'seq': self.preview_seq, 'locator': text}
        self._write_control()
        return {'seq': self.preview_seq, 'locator': text}

    def _drop_preview(self):
        """收掉悬停预览（放行 / 重新拾取时）：seq 加一，listener 下一轮把红框摘掉。"""
        if not self.preview_req or not self.preview_req.get('locator'):
            return
        self.preview_seq += 1
        self.preview_req = {'seq': self.preview_seq, 'locator': ''}

    # ---------- AI 只读页面查询 ----------

    def ai_query(self, action, args=None, locator='', timeout=12):
        """给停在失败现场的 listener 发一条只读页面查询，等它写回结果。

        返回 {'ok': True, 'result': ...} 或 {'ok': False, 'error': ...}。
        查询只在 listener 停在失败闸门里时有人处理；用户点了继续/停止、浏览器已关闭，
        或调用方等超时，都返回 ok=False，由调用方降级成「这轮没有页面工具」。
        """
        if not self.dir:
            return {'ok': False, 'error': '没有调试目录'}
        try:
            wait = max(1.0, float(timeout))
        except (TypeError, ValueError):
            wait = 12.0
        with self._ai_lock:
            self._ai_seq += 1
            qid = 'q%d' % self._ai_seq
            req = {'id': qid, 'action': str(action or '')}
            if args is not None:
                req['args'] = args
            if locator:
                req['locator'] = str(locator)
            try:
                _atomic_write(self.dir / AI_QUERY_FILE, req)
            except OSError as exc:
                return {'ok': False, 'error': '写页面查询请求失败：%s' % exc}
            path = self.dir / AI_QUERY_RESULT_FILE
            deadline = time.monotonic() + wait
            while time.monotonic() < deadline:
                data = _read_json(path)
                if isinstance(data, dict) and data.get('id') == qid:
                    if data.get('ok'):
                        return {'ok': True, 'result': data.get('result')}
                    return {'ok': False, 'error': str(data.get('error') or '页面查询失败')}
                time.sleep(0.05)
            return {'ok': False, 'error': '页面查询超时：调试可能已继续或浏览器已关闭'}

    # ---------- 断点 ----------

    def set_breaks(self, steps):
        """整体替换断点集合。

        刻意**不动 rev**：rev 是「放行」的计数器，加上一个断点不该让暂停中的
        执行跑起来。界面上点一下断点，回放还在原地等，这才是对的。
        """
        clean = set()
        for item in steps or []:
            try:
                value = int(item)
            except (TypeError, ValueError):
                continue
            if value > 0:
                clean.add(value)
        self.breaks = clean
        self._write_control()
        return self.state()

    # ---------- 写控制 ----------

    def control(self, action):
        # into / out 是「进入这一步」和「跳出」，只在暂停中有意义：
        # into 让 listener 把焦点钉在当前帧，下一步停在它的子关键字前；
        # out 焦点回父帧，父层的下一个子关键字前停（逐层退，不一下跑回顶层）。
        mapping = {'continue': 'run', 'resume': 'run', 'pause': 'pause', 'step': 'step',
                   'into': 'into', 'out': 'out'}
        if action not in mapping:
            raise DebugError('不认识的调试命令：%s' % action)
        self.mode = mapping[action]
        self.rev += 1
        # 放行 / 单步时自动退出拾取：脚本一跑起来，页面上的拾取层就失效了。
        self.pick_on = False
        # 悬停预览的红框也一起收掉：继续执行后页面会变，框停在原处就是误导。
        self._drop_preview()
        self._write_control()
        return self.state()

    def release(self):
        """收尾：让还挂在闸门上的 listener 走掉，别留着子进程。"""
        self.rev += 1
        self.mode = 'run'
        try:
            self._write_control(stop=True)
        except OSError:
            pass


_registry = {}
_registry_lock = threading.Lock()
# 「重新开始」会把旧 run 收掉、起一个新 run；主窗口和调试栏窗口是两个页面，
# 记下旧 -> 新的对应关系，旧窗口轮询到 successor_run_id 后自己切过去。
_successors = {}


def _parse_started(value):
    """把 prepare() 写下的本地时间字符串转成 epoch 秒；解析不出返回 None。"""
    text = str(value or '').strip()[:19]
    if not text:
        return None
    try:
        return time.mktime(time.strptime(text, '%Y-%m-%d %H:%M:%S'))
    except (ValueError, OverflowError):
        return None


def finalize_state(debug_dir, status, error=None, mark_current_failed=False):
    """执行线程已结束（停止/超时/异常退出）但 listener 没写终态时，由父进程补上。

    listener 只有在它自己正常走到 close() 时才会写 done；进程被看门狗或
    `runner.stop` 杀掉时，state.json 会永远停在 running，前端轮询到已注销的
    state.json 就一直显示「运行中」。这里只补非终态，listener 已经写好的
    done/failed 原样保留。返回是否真的写了。
    """
    path = Path(debug_dir) / 'state.json'
    try:
        raw = json.loads(path.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return False
    if not isinstance(raw, dict):
        return False
    if raw.get('status') in TERMINAL_STATUSES:
        return False
    raw['status'] = status
    raw['error'] = error if error is not None else raw.get('error')
    raw['inside'] = False
    raw['can_into'] = False
    raw['focus'] = 0
    # 父进程替 listener 补终态时也要补耗时：被停止/超时/异常退出时 listener
    # 的 close() 没机会写，界面同样需要显示这次跑了多久。
    now = time.time()
    raw['finished_at'] = time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(now))
    started_ts = _parse_started(raw.get('started_at'))
    if started_ts is not None:
        raw['elapsed_ms'] = max(0, int(round((now - started_ts) * 1000)))
    if status in ('stopped', 'timeout', 'error'):
        raw['browser'] = 'closed'
    if mark_current_failed:
        steps = raw.get('steps') or []
        idx = raw.get('index')
        if not isinstance(idx, int):
            idx = len(steps) - 1
        if 0 <= idx < len(steps) and steps[idx].get('status') == 'running':
            steps[idx]['status'] = 'failed'
            steps[idx]['error'] = error or '执行未完成'
    try:
        _atomic_write(path, raw)
    except OSError:
        return False
    return True


def register(dbg):
    with _registry_lock:
        _registry[dbg.run_id] = dbg
    return dbg


def current(run_id):
    with _registry_lock:
        return _registry.get(run_id)


def drop(run_id):
    with _registry_lock:
        _registry.pop(run_id, None)


def set_successor(old_id, new_id):
    if old_id and new_id and old_id != new_id:
        _successors[str(old_id)] = str(new_id)


def successor(run_id):
    return _successors.get(str(run_id or ''))
