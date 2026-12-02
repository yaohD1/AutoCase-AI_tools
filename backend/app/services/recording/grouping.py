"""把一段录制步骤交给模型分组并命名（「AI 自动分组」）。

和 naming.py 的分工：那边给**一段**起一个名字，这边先把一大段**切成若干段**再各自
起名。共同点是都要等模型几秒到几十秒、都可能答歪，所以都走 `naming.ask_json`
那条「常驻池优先、进程级兜底」的路。

纯函数（`segment_runs` / `normalize` / `apply_plan`）和网络调用分开写：
切分校验这部分是整件事里最容易错的地方，必须能脱离模型单测。

实测（4rount-hyper-fast/gpt-6-luna，真实 82 步录制）：
- 30 步 → 10 段，6.0~17.2 秒，覆盖 100%；
- 49 步 → 15 段，47.9 秒，覆盖 100%；
- 默认通道同一条提示词出现过「只返回 3 段就停」（截断），所以必须校验 + 重试一次。
"""
from app.services.recording import naming
from app.services.recording.naming import NamingError, _one_line

# 分组比起名要看得更长，给它更多时间；超过就报错让用户重试。
TIMEOUT = 180
# 一段最少几步：单步的段没有意义（名字比内容还长），直接留在流程里更清楚。
MIN_SIZE = 2
# 一段最多几步：合并兜底时超过这个数就宁可报错，也不悄悄造一个巨大的段。
MAX_SIZE = 10
# 模型答歪时最多问几次。第二次仍不行就如实失败，不拿半份结果改流程。
ATTEMPTS = 2

SYSTEM = (
    '你在帮测试工程师整理自动化测试的录制步骤：把给出的连续步骤按「业务意图」切成若干段，'
    '每段在生成的脚本里会写成一个有名字的小节（Robot Framework 的用户关键字 / TS 的函数）。\n'
    '规则：\n'
    '- 必须覆盖给出的全部步骤，不重不漏，顺序不能变；\n'
    '- 每段 %d~6 步，单步不要单独成段；\n'
    '- 一段只做一件事：查询、导入、筛选、断言、切换页签各自分开；\n'
    '- 「输入某字段 + 点查询 + 等结果出现」是同一段，不要拆开；\n'
    '- 名字 6~12 个汉字，动宾结构，说清这一段做什么；这个名字会直接当函数名，'
    '所以不要带「动作」「封装」这类词，也不要编号；\n'
    '- 只返回 JSON：{"groups":[{"from":步骤号,"to":步骤号,"name":"...","desc":"..."}]}。\n'
    '  from / to 用给你的步骤号，不要自己重编号；desc 一句话说明，不超过 30 字。'
) % MIN_SIZE

STRICT = (
    '\n上一次的划分没有覆盖全部步骤。这次务必从第 1 步一直切到最后一步，'
    '既不遗漏也不重复，相邻两段首尾相接。'
)


def segment_runs(steps):
    """把步骤切成「可以分组的连续段」。

    只有一件事会把一段断开：`new_page`。标签页切换必须跟着它的前一步，
    段边界落在它后面，模型就不可能把「点击 + 切换」拆到两段里。

    `call`（已封装的调用）**不再断开**：段只是折叠，不是新动作，
    组里套一个调用完全正常（生成时就是函数里再调一个函数）。
    以前断在这里是因为分组等于封装，动作不能嵌套动作；那个约束已经不适用了。

    返回 `[[step, ...], ...]`，每段内部都是可自由分组的步骤。
    """
    runs = []
    current = []
    for step in steps or []:
        current.append(step)
        if step.get('type') == 'new_page':
            # 跟着前一步走：并把这一段就此收尾，避免后面接不上。
            runs.append(current)
            current = []
    if current:
        runs.append(current)
    return runs


def digest(steps):
    """给模型看的步骤清单。两处刻意的处理：

    - new_page 单独一行会让模型以为「开标签页」是个可命名的动作，并把点击和新页面
      分到两段；所以并进前一步写成一句。
    - 步骤号保留原编号（不重排），回来才能按号落到流程里。
    """
    out = []
    for i, step in enumerate(steps or []):
        if step.get('type') == 'new_page':
            continue
        text = _one_line(step)
        if i + 1 < len(steps) and steps[i + 1].get('type') == 'new_page':
            text += '（并在新标签页打开）'
        out.append('%s. %s' % (step.get('no'), text))
    return '\n'.join(out)


def _index_of(steps):
    return {step.get('no'): i for i, step in enumerate(steps)}


def normalize(raw, steps):
    """把模型给的 from/to 收拾成「严格覆盖这一段」的划分。返回分组列表。

    能自动修的就修（单步段并进邻居、边界落在 new_page 上右移）；修完还不成形
    就抛 NamingError 让上层重试——宁可让用户重点一次，也不能悄悄改错流程。
    """
    if not steps:
        return []
    index = _index_of(steps)
    total = len(steps)
    items = []
    for group in raw or []:
        if not isinstance(group, dict):
            continue
        try:
            a = int(group.get('from'))
            b = int(group.get('to'))
        except (TypeError, ValueError):
            continue
        if a not in index or b not in index:
            continue
        i, j = index[a], index[b]
        if j < i:
            i, j = j, i
        name = naming.clean_name(group.get('name') or '')
        items.append({'i': i, 'j': j, 'name': name,
                      'desc': naming.clean_desc(group.get('desc') or '')})
    if not items:
        raise NamingError('模型没有给出可用的分组')

    items.sort(key=lambda item: item['i'])
    # 首尾接到段上：模型偶尔会从第 2 步开始，补齐比报错合适。
    if items[0]['i'] > 0:
        items[0]['i'] = 0
    if items[-1]['j'] < total - 1:
        items[-1]['j'] = total - 1

    merged = [items[0]]
    for item in items[1:]:
        last = merged[-1]
        if item['i'] <= last['j']:
            # 重叠：模型写重了一段，取并集。名字留前一段的。
            last['j'] = max(last['j'], item['j'])
            if not last['name']:
                last['name'] = item['name']
        elif item['i'] > last['j'] + 1:
            # 中间漏了几步：并进前一段，别让它们悬空。漏太多会在下面的
            # 长度上限上被拦下来，那就重试，而不是造一个巨大的动作。
            last['j'] = item['i'] - 1
            merged.append(item)
        else:
            # 首尾相接：正常的相邻两段，**不能**合并。曾经把这三种情况写成
            # 「i <= last.j + 1 就合并」，结果模型给的 10 段被并成了一段 30 步。
            merged.append(item)

    # 单步段并进邻居：它自己成不了一个动作，留着就是一段「点一下」。
    changed = True
    while changed and len(merged) > 1:
        changed = False
        for k, item in enumerate(merged):
            if item['j'] - item['i'] + 1 >= MIN_SIZE:
                continue
            target = merged[k - 1] if k > 0 else merged[k + 1]
            if k > 0:
                target['j'] = max(target['j'], item['j'])
            else:
                target['i'] = min(target['i'], item['i'])
            merged.pop(k)
            changed = True
            break
    if len(merged) == 1 and merged[0]['j'] - merged[0]['i'] + 1 < MIN_SIZE:
        raise NamingError('这一段只有 %d 步，分组没有意义' % total)

    for item in merged:
        size = item['j'] - item['i'] + 1
        if size > MAX_SIZE:
            raise NamingError('模型把第 %s~%s 步并成了一段（%d 步），超过上限 %d'
                              % (steps[item['i']].get('no'), steps[item['j']].get('no'),
                                 size, MAX_SIZE))

    fixed = _fix_new_page(merged, steps)
    if fixed is None:
        raise NamingError('划分切在了「点击 → 新标签页」中间，无法自动修正')

    out = []
    for item in fixed:
        head, tail = steps[item['i']], steps[item['j']]
        out.append({
            'from': head.get('no'),
            'to': tail.get('no'),
            'count': item['j'] - item['i'] + 1,
            'name': item['name'] or '未命名动作',
            'desc': item['desc'],
        })
    return out


def _fix_new_page(items, steps):
    """边界不能落在「点击 → new_page」中间：把那一格让给前一段。

    让完如果后一段只剩一步，就并进前一段；并完超过上限才认输（返回 None）。
    """
    for k in range(len(items) - 1):
        cur, nxt = items[k], items[k + 1]
        if nxt['i'] >= len(steps) or steps[nxt['i']].get('type') != 'new_page':
            continue
        cur['j'] = nxt['i']
        nxt['i'] = nxt['i'] + 1
        if nxt['j'] < nxt['i']:
            items.pop(k + 1)
            return _fix_new_page(items, steps)
    for item in items:
        if item['j'] - item['i'] + 1 > MAX_SIZE:
            return None
    return items


def plan(steps, pool=None, model=None):
    """切分并命名。返回分组列表；失败抛 NamingError。

    只在**一段可分组区间**上调用（见 segment_runs）；跨 call / new_page 的切分
    由上层先断好，模型不参与判断哪些步骤不能动。
    """
    steps = list(steps or [])
    if len(steps) < MIN_SIZE:
        raise NamingError('这一段只有 %d 步，分组没有意义' % len(steps))
    text = digest(steps)
    last_error = None
    for attempt in range(ATTEMPTS):
        prompt = '步骤：\n' + text + (STRICT if attempt else '')
        try:
            data = naming.ask_json(SYSTEM, prompt, pool=pool, model=model, timeout=TIMEOUT)
            return normalize(data.get('groups'), steps)
        except NamingError as exc:
            last_error = exc
    raise NamingError('AI 没给出可用的划分（%s）。可以重试一次，或者手动选中几段分别封装'
                      % str(last_error)[:80])


def apply_plan(session, groups):
    """把分组落成段标记。步骤一步不动，也不建动作——段只是折叠。"""
    return session.mark_groups(groups)


def check_groups(groups, steps):
    """校验前端传回来的分组（用户可能改过名字、取消过勾选）。"""
    index = _index_of(steps)
    out = []
    prev_end = -1
    for group in groups or []:
        if not isinstance(group, dict):
            raise NamingError('分组格式不对')
        try:
            a = int(group.get('from'))
            b = int(group.get('to'))
        except (TypeError, ValueError):
            raise NamingError('分组缺少起止步骤')
        if a not in index or b not in index:
            raise NamingError('分组指向的步骤不存在，可能刚被改动过')
        i, j = index[a], index[b]
        if j < i:
            i, j = j, i
        if j - i + 1 < MIN_SIZE:
            raise NamingError('第 %s~%s 步只有 %d 步，不能单独成段'
                              % (a, b, j - i + 1))
        if i <= prev_end:
            raise NamingError('分组之间有重叠：第 %s 步被用了两次' % a)
        prev_end = j
        name = naming.clean_name(group.get('name') or '')
        if not name:
            raise NamingError('第 %s~%s 步还没有名字' % (a, b))
        out.append({'from': a, 'to': b, 'name': name,
                    'desc': naming.clean_desc(group.get('desc') or '')})
    if not out:
        raise NamingError('没有要应用的分组')
    return out
