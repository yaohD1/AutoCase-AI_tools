"""调试执行失败后的一次 AI 分析：只回答「这一行为什么挂、怎么改」。

和 `diagnose.py` 的分工：那个是「这次运行哪几条用例挂了」，材料来自 `test_runs`
的结果表；这里是「这一步为什么挂」，材料来自 `debug/state.json`（错误、失败行、
关键字栈、步骤表）、工作区里的脚本原文，以及 Selenium 留下的失败截图。

**这一层同样只读。** 不写脚本、不改定位：模型从截图看得见页面，看不见 DOM，
编出来的 XPath 形状对、跑起来照样失败，比不改更糟。要改就人来改，或者重新录制。

结果落在 `debug/analysis.json`，由 `/debug/<run_id>` 一起带给前端——那个接口
本来就是每秒轮询的，分析进度顺着同一条通道走，不用再开一个轮询。
"""
import json
import threading
import time
from datetime import datetime
from pathlib import Path

# 脚本片段上限：给多了提示词会涨到几万字符，模型反而抓不住重点。
MAX_CONTEXT_LINES = 60
MAX_KEYWORD_LINES = 120
MAX_STEPS = 14
# 一次 20～60 秒（带截图更慢），HTTP 请求扛不住，所以异步 + 轮询。
ASK_TIMEOUT = 180

SYSTEM_PROMPT = (
    '你是自动化测试排障专家。根据一次 Robot Framework + SeleniumLibrary 调试执行的失败现场，\n'
    '判断这一步为什么失败、怎么改。\n'
    '\n'
    '材料：框架与环境、用例与文件、失败步骤与耗时、失败关键字链、错误原文、\n'
    '出错行上下文、该关键字的全文、最近几步及其状态；可能附一张失败截图。\n'
    '\n'
    '硬规则：\n'
    '1. 先看报错类型再下结论，这几类的修法完全不同：\n'
    '   · `... not found`：定位没匹配到（可能匹配错了元素，也可能元素根本不在当前页）。\n'
    '   · `stale element reference`：元素找到过，但句柄在使用前被页面替换（SPA 重渲染）。\n'
    '   · `element click intercepted`：元素可见，但点击坐标被别的元素盖住（动画未结束、\n'
    '     遮罩、被其它菜单压住）。\n'
    '   · `is not currently interactable` / `not user-editable`：元素在，但当时不可编辑。\n'
    '   · `Timeout` / `timed out`：等的东西一直没出现，先查前置条件（上一步没成功、页面没跳转）。\n'
    '2. 只依据材料。材料里没有页面 DOM 时，不要编造 XPath/CSS；判定为定位失效就写\n'
    '   「需要重新录制该步骤或人工核对页面结构」，after 留空。\n'
    '3. `before` 必须原样引用材料里的那一行（保留缩进）；`after` 给不出就留空字符串。\n'
    '4. 只输出 JSON，不要输出 JSON 以外的任何内容。\n'
    '\n'
    '字段：\n'
    '  category: 定位失效 / 元素状态 / 等待时序 / 环境不可达 / 前置条件缺失 / 断言过期 / 脚本实现错误 / 测试数据问题 / 其它\n'
    '  verdict: script（要改脚本）/ env（环境或站点）/ data（测试数据）/ unknown\n'
    '  reason: 一句话结论，不超过 40 字\n'
    '  detail: 判断依据，要引用材料里的原文\n'
    '  evidence: 字符串数组，每条是材料里的一句原文\n'
    '  fixes: 数组，每项 {label, where, before, after, advice}\n'
    '  confidence: high / medium / low\n'
)

# 正在分析的 run_id：同一份现场只让一个线程去问，否则两次分析会把文件写乱。
_ACTIVE = set()
_LOCK = threading.Lock()


class AnalyzeError(Exception):
    """分析跑不起来。消息直接给用户看。"""


# ---------------------------------------------------------------- 对外入口

def start(app, run_id, model=None):
    """起一个后台线程做分析，立刻返回当前快照。"""
    folder = folder_of(run_id)
    state = _read_state(folder)
    if not state:
        raise AnalyzeError('这次调试执行不存在或已被清理')
    if (state.get('status') or '') != 'failed':
        raise AnalyzeError('这一步还没有失败，没有可分析的现场')

    pick = (model or '').strip() or _model(state.get('workspace') or '',
                                          state.get('file') or '')
    if not pick:
        raise AnalyzeError('没有可用的模型，先到「设置 → 模型服务」里选一个')

    with _LOCK:
        if run_id in _ACTIVE:
            # 已经在分析了：不重复起线程，把现状给前端，让它继续轮询。
            return snapshot(run_id)
        _ACTIVE.add(run_id)

    data = {
        'status': 'running',
        'model': pick,
        'started_at': _now(),
        'finished_at': None,
        'elapsed': 0,
        'error': None,
        'category': '',
        'verdict': 'unknown',
        'confidence': '',
        'reason': '',
        'detail': '',
        'evidence': [],
        'fixes': [],
        'line': state.get('frame', {}).get('lineno'),
    }
    _write(folder, data)

    thread = threading.Thread(target=_work, args=(app, run_id, pick),
                              daemon=True, name='autocase-debug-analyze')
    thread.start()
    return snapshot(run_id)


def snapshot(run_id):
    """读分析结果。没分析过时返回 None，前端据此决定要不要显示面板。"""
    data = _read(folder_of(run_id) / 'analysis.json')
    return data or None


def folder_of(run_id):
    """一次调试执行的 debug 目录。和 runner 用同一个根，但不 import 它。"""
    from flask import current_app

    try:
        configured = current_app.config.get('TEST_RUN_FOLDER')
    except RuntimeError:
        configured = None
    root = Path(configured) if configured else (
        Path(__file__).resolve().parents[4] / 'storage' / 'test-runs')
    return Path(root) / run_id / 'debug'


# ---------------------------------------------------------------- 线程主体

def _work(app, run_id, model):
    started = time.monotonic()
    folder = folder_of(run_id)
    try:
        with app.app_context():
            state = _read_state(folder)
            if not state:
                raise AnalyzeError('这次调试执行不存在或已被清理')
            packet = _packet(folder, state)
            reply = _ask(packet, model, _shots(folder))
            item = _normalize(reply)
    except Exception as exc:  # noqa: BLE001 - 线程里的异常必须落盘，否则界面永远转圈
        data = _read(folder / 'analysis.json') or {}
        data.update({'status': 'failed',
                     'error': '分析失败：%s' % str(exc)[:300],
                     'finished_at': _now(),
                     'elapsed': round(time.monotonic() - started, 1)})
        _write(folder, data)
    else:
        data = dict(item)
        data.update({'status': 'done', 'model': model, 'error': None,
                     'finished_at': _now(),
                     'elapsed': round(time.monotonic() - started, 1)})
        _write(folder, data)
    finally:
        with _LOCK:
            _ACTIVE.discard(run_id)


def _ask(packet, model, images):
    from flask import current_app

    from app.services.oc_text import TextWorker, parse_json

    text = json.dumps(packet, ensure_ascii=False)
    worker = TextWorker.shared(current_app.config)
    try:
        reply = worker.ask(model, SYSTEM_PROMPT, text, images=images or None,
                           timeout=ASK_TIMEOUT)
    except Exception:
        # 截图只是锦上添花：模型不支持图片时，退回纯文本再问一次，
        # 总比整个分析报错强。
        if not images:
            raise
        reply = worker.ask(model, SYSTEM_PROMPT, text, timeout=ASK_TIMEOUT)
    return parse_json(reply)


# ---------------------------------------------------------------- 现场

def _packet(folder, state):
    """组装这一行的现场。取不到的材料只是缺席，不阻断。"""
    frame = state.get('frame') or {}
    error = (state.get('error') or '').strip()
    lineno = _int(frame.get('lineno'))
    file = state.get('file') or ''
    workspace = state.get('workspace') or ''
    source = _read_script(workspace, file)
    lines = source.splitlines() if source else []

    current = state.get('current')
    steps = []
    for item in state.get('steps') or []:
        no = _int(item.get('no'))
        if current and no and no > _int(current):
            continue
        steps.append({'no': no, 'name': item.get('name') or '',
                      'status': item.get('status') or '',
                      'ms': item.get('ms')})
    steps = steps[-MAX_STEPS:]

    packet = {
        'framework': 'robot-selenium',
        'env': 'Robot Framework 3.1.2 + SeleniumLibrary 3.0.0 + selenium 3.14；'
               'SeleniumLibrary 没有 actionability 自动等待，隐式等待 10s',
        'case': state.get('test') or '',
        'file': file,
        'failed_step': {'no': current,
                        'name': _step_name(steps, current),
                        'ms': _step_ms(steps, current)},
        'failed_at': ' > '.join(str(part) for part in (frame.get('path') or [])
                                if part not in ('Capture Page Screenshot',)),
        'error': error[:1500],
    }

    if lines and lineno:
        packet['line'] = {'no': lineno,
                          'text': lines[lineno - 1].strip() if 0 < lineno <= len(lines) else ''}
        packet['context'] = _excerpt(lines, lineno - MAX_CONTEXT_LINES // 2,
                                     lineno + MAX_CONTEXT_LINES // 2, lineno)
        start = _int(frame.get('kw_start'))
        end = _int(frame.get('kw_end'))
        if start and end and end >= start:
            packet['keyword'] = _excerpt(lines, start, end, lineno,
                                         title=frame.get('kw') or '')
    packet['steps'] = steps
    if not error and 'line' not in packet:
        raise AnalyzeError('这次失败没有留下错误信息，无从分析')
    return packet


def _step_name(steps, no):
    for item in steps:
        if item.get('no') == no:
            return item.get('name') or ''
    return ''


def _step_ms(steps, no):
    for item in steps:
        if item.get('no') == no:
            return item.get('ms')
    return None


def _excerpt(lines, start, end, mark, title=''):
    """带行号的片段。滑出文件范围的部分切掉，不补空行。"""
    start = max(1, start)
    end = min(len(lines), end, start + MAX_KEYWORD_LINES - 1)
    if end < start:
        return ''
    out = []
    for no in range(start, end + 1):
        flag = '>>>' if no == mark else '   '
        out.append('%s %4d  %s' % (flag, no, lines[no - 1]))
    head = '# %s（第 %d~%d 行）\n' % (title, start, end) if title else ''
    return head + '\n'.join(out)


def _read_script(workspace, rel_file):
    """读脚本原文。只允许读工作区内的文件，路径越界直接放弃。"""
    if not workspace or not rel_file:
        return ''
    try:
        root = Path(workspace).resolve()
        path = (root / rel_file).resolve()
        if path != root and root not in path.parents:
            return ''
        if not path.is_file():
            return ''
        return path.read_text(encoding='utf-8', errors='replace')
    except OSError:
        return ''


def _shots(folder):
    """Selenium 失败时留下的截图。只带最近一张：多张会把提示词撑爆，也容易看混。"""
    shots = sorted((folder.parent / 'rf-0').glob('selenium-screenshot-*.png'))
    if not shots:
        return []
    return [str(shots[-1])]


# ---------------------------------------------------------------- 模型

def _model(workspace, rel_file):
    """用「录制时选的那个模型」：生成记录里这条脚本用什么生成的，就沿用哪个。

    录制面板的模型下拉最终就落在这里（`recording_generations.model`）。取不到
    （老脚本、生成记录被清理）再回落到全局默认模型。
    """
    from app.services import models_config

    return _generated_with(workspace, rel_file) or models_config.default_model()


def _generated_with(workspace, rel_file):
    from app.models import db
    from app.models.recording_generation import RecordingGeneration

    if not workspace or not rel_file:
        return ''
    try:
        row = (db.session.query(RecordingGeneration.model)
               .filter(RecordingGeneration.workspace == workspace,
                       RecordingGeneration.target_path == rel_file)
               .order_by(RecordingGeneration.created_at.desc())
               .first())
    except Exception:  # noqa: BLE001 - 查不到就当没有，别因此挡住分析
        db.session.rollback()
        return ''
    return str(row[0] or '').strip() if row else ''


# ---------------------------------------------------------------- 杂项

def _normalize(reply):
    """和批量诊断共用一套结果形状，前端两种报告长得一样。"""
    from app.services.recording import diagnose

    return diagnose._normalize(reply)  # noqa: SLF001 - 同一套 JSON 契约


def _read_state(folder):
    data = _read(folder / 'state.json')
    return data if isinstance(data, dict) else {}


def _read(path):
    try:
        with open(path, encoding='utf-8') as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        return None
    return data


def _write(folder, data):
    """原子写：前端每 300ms 读一次，半截 JSON 会让它拿到一个解析失败的快照。"""
    path = folder / 'analysis.json'
    tmp = path.with_suffix('.tmp')
    folder.mkdir(parents=True, exist_ok=True)
    with open(tmp, 'w', encoding='utf-8') as fh:
        json.dump(data, fh, ensure_ascii=False)
    import os

    os.replace(str(tmp), str(path))


def _int(value):
    try:
        return int(value)
    except (TypeError, ValueError):
        return 0


def _now():
    return datetime.utcnow().isoformat(timespec='seconds')
