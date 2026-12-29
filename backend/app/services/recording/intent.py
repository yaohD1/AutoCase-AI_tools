"""断言 / 等待的自然语言 → 固定 schema 意图。

模型调用由调用方注入（ask_model），这里只负责构造提示词、解析 JSON、校验字段。
校验失败直接抛错，不做静默兜底。
"""
import json
import re

from app.services.recording.ir import (CAPTURE_MODES, CONDITION_INTENT_TYPES,
                                       DEFAULT_READY_SECONDS, DEFAULT_TIME_FORMAT, INTENT_TYPES,
                                       MAX_CAPTURE_INDEX, MAX_CONST_LENGTH, MAX_TIME_MINUTES,
                                       MAX_TIME_TOLERANCE, PAGE_READY, POLL_INTENT_TYPES,
                                       READY_STATES, ROW_SCOPES, TEXT_CELL_MATCHES,
                                       TIME_FORMAT_LITERALS, TIME_FORMAT_TOKENS, TIME_MODES,
                                       check_var_name)

# 需要目标元素的意图。url_contains / page_text_contains / page_text_not_contains 不需要目标。
NEEDS_TARGET = {'visible', 'hidden', 'absent', 'text_contains', 'text_equals', 'value_equals', 'enabled',
                'wait_visible', 'wait_hidden'}
NEEDS_VALUE = {'text_contains', 'text_equals', 'value_equals', 'url_contains', 'page_text_contains',
               'page_text_not_contains'}
MAX_SLEEP_SECONDS = 60
# 轮询等待的上限。设备重启这类场景常见 300~600 秒，留到 1 小时。
MAX_WAIT_SECONDS = 3600
MIN_POLL_INTERVAL = 1
MAX_POLL_INTERVAL = 300
DEFAULT_POLL_INTERVAL = 5
POLL_KEYS = ('timeout', 'interval', 'reload')

# 给模型看的一句话说明：哪些要目标元素、哪些只看整页/地址。
# 之前的提示词只列了类型名，模型只能靠猜，常常把「页面提示出现」解析成需要选元素的 text_contains。
TYPE_HINTS = {
    'visible': '某个元素可见（需要 target）',
    'hidden': '某个元素不存在或不可见（需要 target）',
    'text_contains': '某个元素的文字包含 value（需要 target）',
    'text_equals': '某个元素的文字等于 value（需要 target）',
    'value_equals': '输入框的值等于 value（需要 target）',
    'enabled': '某个元素可用、未被禁用（需要 target）',
    'url_contains': '当前地址包含 value（不需要 target）',
    'page_text_contains': '整个页面的文字里包含 value（不需要 target）',
    'page_text_not_contains': '整个页面的文字里不包含 value（不需要 target；查询后验证数据消失用它）',
    'absent': '页面上找不到某个元素（需要 target；比整页文字准，不受筛选条件回显干扰）',
    'wait_visible': '（已废弃，用 visible + timeout 代替）',
    'wait_hidden': '（已废弃，用 hidden + timeout 代替）',
    'sleep': '固定等待 seconds 秒',
}

POLL_FIELD_HINT = (
    'timeout：最长等待秒数，可选。不填表示「此刻必须成立」，填了表示「最多等到几秒后成立」；'
    'reload：true 表示等待期间反复刷新页面；'
    'interval：每隔几秒刷新一次，只在 reload 为 true 时有意义；'
    '这三个字段对除 sleep 外的所有类型都有效。'
    '描述里出现「最多等 360 秒」「每 5 秒刷新一次」时，要分别写进 timeout 和 interval，并把 reload 置为 true；'
    '只说「等到某元素出现」不提刷新时，给 timeout、reload 写 false。'
    '不要再输出 wait_visible / wait_hidden，它们已合并进 visible / hidden + timeout。'
)


SYSTEM_PROMPT = (
    '你是一个只做格式转换的助手。把用户给出的中文断言或等待描述转换为一个 JSON 对象。'
    '只输出 JSON，不调用任何工具，不解释，不加代码块以外的文字。'
)


class IntentError(ValueError):
    pass


def build_prompt(text, aliases):
    """aliases: 已录入的目标别名列表。模型只能从中选择，不能编造。"""
    alias_lines = '\n'.join('- %s' % a for a in aliases) or '- （暂无已录元素）'
    type_lines = '\n'.join('- %s：%s' % (kind, TYPE_HINTS.get(kind, '')) for kind in CONDITION_INTENT_TYPES)
    return (
        '把下面的中文描述转换为一个 JSON 对象，只输出 JSON，不要解释。\n'
        '可用的 type 只有：' + ', '.join(CONDITION_INTENT_TYPES) + '\n'
        '各类型的含义：\n%s\n'
        '字段：type（必填）、target（已录元素别名，只能从下面的别名里选；不需要 target 的类型必须省略或写 null）、'
        'value（文字或值，text_contains / text_equals / value_equals / url_contains / page_text_contains / '
        'page_text_not_contains 必填）、'
        'seconds（仅 sleep 使用，0 到 %d 之间的数字）。\n'
        '%s\n'
        '描述里说的是「页面上出现/包含某段文字」而不是某个具体元素时，用 page_text_contains，不要硬选一个别名。\n'
        '描述里说「不包含 / 不出现 / 找不到 / 消失了」时：说的是整页某段文字用 page_text_not_contains，'
        '指的是某个具体元素用 absent，都不要用 hidden（hidden 只表示「元素在但看不见」）。\n'
        '已录元素别名：\n%s\n'
        '描述：%s\n' % (type_lines, MAX_SLEEP_SECONDS, POLL_FIELD_HINT, alias_lines, text)
    )


def _extract_json(raw):
    raw = (raw or '').strip()
    fence = re.search(r'```(?:json)?\s*(\{.*\})\s*```', raw, re.S)
    if fence:
        raw = fence.group(1)
    start, end = raw.find('{'), raw.rfind('}')
    if start < 0 or end < start:
        raise IntentError('模型没有返回 JSON')
    try:
        return json.loads(raw[start:end + 1])
    except ValueError as exc:
        raise IntentError('模型返回的 JSON 无法解析：%s' % exc)


MAX_COLUMNS = 8
MAX_SELECTOR = 600
MAX_CELL_VALUE = 200
# 自定义行号上限：一页几百行已经超出正常用法，再大基本是把总行数填进来了。
MAX_SCOPE_ROW = 2000


def scope_rows(raw):
    """把「第几行」规范成 '2' 或 '2-5'；认不出来返回空串。

    只认数字（允许「第」「行」和 ~ ～ - 至 这类连接词）。「倒数第二行」「最后一行」
    不解析——那不是行号，猜错了会静默断到别的行上，不如让用户自己数清楚。
    """
    text = re.sub(r'\s+', '', str(raw or ''))
    text = text.replace('～', '-').replace('~', '-').replace('—', '-').replace('－', '-')
    text = text.replace('至', '-').replace('到', '-')
    text = text.replace('第', '').replace('行', '')
    m = re.match(r'^(\d{1,4})(?:-(\d{1,4}))?$', text)
    if not m:
        return ''
    start = int(m.group(1))
    end = int(m.group(2)) if m.group(2) else start
    if start < 1 or end < start or end > MAX_SCOPE_ROW:
        return ''
    return str(start) if start == end else '%d-%d' % (start, end)


def _bounded_int(raw, default, low, high, label):
    if raw is None or raw == '':
        value = default
    else:
        try:
            if isinstance(raw, bool):
                raise ValueError
            value = int(str(raw).strip())
        except (TypeError, ValueError):
            raise IntentError('%s必须是整数' % label)
    if value < low or value > high:
        raise IntentError('%s需在 %d 到 %d 之间' % (label, low, high))
    return value


def _time_format_info(fmt):
    """检查时间格式，返回 (是否含完整日期, 是否含完整时间)。

    只允许 YYYY/MM/DD/HH/mm/ss 这几个 token，且按从大到小排列；日期三个一组，
    时间至少写 HH mm（ss 可选），要么整组不写。格式串会原样交给前端/回放端解析，
    这里挡住乱七八糟的写法，免得运行时才发现配错了。
    """
    text = re.sub(r'\s+', ' ', str(fmt or '')).strip()
    if not text:
        raise IntentError('时间格式不能为空')
    if len(text) > 32:
        raise IntentError('时间格式太长（最多 32 个字符）')
    order = {token: i for i, token in enumerate(TIME_FORMAT_TOKENS)}
    tokens = []
    i = 0
    while i < len(text):
        token = next((t for t in TIME_FORMAT_TOKENS if text.startswith(t, i)), None)
        if token:
            if token in tokens:
                raise IntentError('时间格式里 %s 重复了' % token)
            tokens.append(token)
            i += len(token)
            continue
        if text[i] not in TIME_FORMAT_LITERALS:
            raise IntentError('时间格式只能使用 YYYY/MM/DD/HH/mm/ss 和 - / : . 空格')
        i += 1
    ranks = [order[t] for t in tokens]
    if ranks != sorted(ranks):
        raise IntentError('时间格式顺序不对，应按 YYYY MM DD HH mm ss 排列')
    date_tokens = {'YYYY', 'MM', 'DD'}
    time_tokens = {'HH', 'mm', 'ss'}
    has_date = bool(date_tokens & set(tokens))
    has_time = bool(time_tokens & set(tokens))
    if has_date and date_tokens - set(tokens):
        raise IntentError('时间格式的日期部分要写全 YYYY MM DD')
    if has_time and not {'HH', 'mm'} <= set(tokens):
        raise IntentError('时间格式的时间部分至少要写 HH mm（秒 ss 可选）')
    if not has_date and not has_time:
        raise IntentError('时间格式至少要包含日期或时间')
    return has_date, has_time


def _time_rule(raw):
    """校验时间条件：规则 / 格式 / 最近分钟数 / 容差 / 可选时区。"""
    if not isinstance(raw, dict):
        raise IntentError('时间条件缺少规则配置')
    mode = str(raw.get('mode') or '').strip()
    if mode not in TIME_MODES:
        raise IntentError('时间规则只能是：格式正确 / 今天 / 最近 N 分钟')
    raw_fmt = raw.get('format')
    fmt = re.sub(r'\s+', ' ', str(DEFAULT_TIME_FORMAT if raw_fmt is None else raw_fmt)).strip()
    has_date, _ = _time_format_info(fmt)
    if mode in ('today', 'recent') and not has_date:
        raise IntentError('「%s」需要带年月日的时间格式'
                          % ('今天' if mode == 'today' else '最近 N 分钟'))
    out = {'mode': mode, 'format': fmt}
    if mode == 'recent':
        out['minutes'] = _bounded_int(raw.get('minutes'), 1, 1, MAX_TIME_MINUTES, '最近分钟数')
        out['tolerance'] = _bounded_int(raw.get('tolerance'), 60, 0, MAX_TIME_TOLERANCE, '容差秒数')
    tz = str(raw.get('timezone') or '').strip()
    if tz:
        if tz.upper() == 'UTC':
            out['timezone'] = 'UTC'
        else:
            m = re.match(r'^([+-])(\d{1,2})(?::?(\d{2}))?$', tz)
            if not m:
                raise IntentError('时区只能留空（本机）、UTC 或 +08:00 这样的偏移')
            hours = int(m.group(2))
            minutes = int(m.group(3) or 0)
            if minutes > 59 or hours > 14 or (hours == 14 and minutes > 0):
                raise IntentError('时区偏移超出范围')
            out['timezone'] = '%s%02d:%02d' % (m.group(1), hours, minutes)
    return out


def _row_match_fields(obj):
    """校验「表格行断言」的表格与列条件。

    条件是「同一行里这些列同时成立」，所以每一列都必须有位置。位置存两份：
    表头文字（运行时优先按它找列）和录制时的列序号（表头找不到时兜底）。
    """
    table = obj.get('table')
    if not isinstance(table, dict):
        raise IntentError('表格行断言需要表格信息，请先拾取表格里的单元格')
    rows = str(table.get('rows_selector') or '').strip()
    if not rows:
        raise IntentError('缺少表格行定位，请重新拾取表格')
    if len(rows) > MAX_SELECTOR:
        raise IntentError('表格行定位过长，请重新拾取表格')
    try:
        page_index = int(table.get('page_index') or 0)
    except (TypeError, ValueError):
        page_index = 0
    headers = table.get('headers') or []
    if not isinstance(headers, list):
        headers = []
    table_out = {
        'rows_selector': rows,
        'header_selector': str(table.get('header_selector') or '').strip()[:MAX_SELECTOR],
        'headers': [str(h).strip()[:60] for h in headers if str(h).strip()][:40],
        # alias 用来在「验证当前页面」时回到录制那一刻的 frame；表格在 iframe 里时
        # 没有它就只能拿当前页猜，会读错文档。
        'alias': str(table.get('alias') or '')[:80],
        'route': str(table.get('route') or '')[:200],
        'page_index': page_index,
    }

    raw_columns = obj.get('columns')
    if not isinstance(raw_columns, list) or not raw_columns:
        raise IntentError('至少填一列条件')
    if len(raw_columns) > MAX_COLUMNS:
        raise IntentError('一条断言最多 %d 列条件' % MAX_COLUMNS)
    columns = []
    for raw in raw_columns:
        if not isinstance(raw, dict):
            raise IntentError('列条件格式不对')
        try:
            index = int(raw.get('index'))
        except (TypeError, ValueError):
            index = -1
        if index < 0:
            raise IntentError('列条件缺少列位置，请重新拾取表格')
        header = str(raw.get('header') or '').strip()[:60]
        # 时间条件不填期望值：判定口径是运行时的「现在」，录下来的时间戳不能写死。
        if raw.get('op') == 'time':
            columns.append({
                'header': header,
                'index': index,
                'value': '',
                'op': 'time',
                'time': _time_rule(raw.get('time')),
            })
            continue
        value = str(raw.get('value') or '').strip()
        if not value:
            raise IntentError('每列都要填期望值')
        if len(value) > MAX_CELL_VALUE:
            raise IntentError('期望值太长（最多 %d 字）' % MAX_CELL_VALUE)
        # 面板产 contains；值里带 * / ? 就是通配。存下来是为了生成端和回放端
        # 不必各自再猜一遍（也方便以后加 equals）。
        op = raw.get('op')
        if op not in TEXT_CELL_MATCHES:
            op = 'glob' if ('*' in value or '?' in value) else 'contains'
        columns.append({
            'header': header,
            'index': index,
            'value': value,
            'op': op,
        })

    scope = obj.get('scope') or 'any'
    if scope not in ROW_SCOPES:
        raise IntentError('行范围只能是 %s' % ' / '.join(ROW_SCOPES))
    spec = ''
    if scope == 'custom':
        spec = scope_rows(obj.get('scope_rows') or obj.get('scopeRows'))
        if not spec:
            raise IntentError('自定义行范围请填「第几行」，例如 2 或 2-5（最多 %d 行）'
                              % MAX_SCOPE_ROW)
    return {'table': table_out, 'columns': columns, 'scope': scope,
            'scope_rows': spec or None}


def _element_side(raw, aliases):
    """「页面元素 + 取哪一个数字」这种取值写法。

    只在预演还没插入的草稿时出现：那种时候变量还没有名字，页面上只有别名和规则。
    插入时走 add_compare_steps，它先把这些规则变成真正的「提取变量」步骤，
    所以落进录制的断言永远是「变量 vs 变量」这一种形态。
    """
    if not isinstance(raw, dict):
        raise IntentError('取值来源格式不对')
    alias = str(raw.get('target') or '').strip()
    if alias not in aliases:
        raise IntentError('元素 %r 不在已录元素中，请先拾取' % alias)
    mode = str(raw.get('mode') or 'number').strip()
    if mode not in CAPTURE_MODES:
        raise IntentError('取值方式只能是 %s' % ' / '.join(CAPTURE_MODES))
    try:
        nth = int(raw.get('nth') or 1)
    except (TypeError, ValueError):
        raise IntentError('取第几个数字必须是整数')
    if not 1 <= nth <= MAX_CAPTURE_INDEX:
        raise IntentError('取第几个数字需在 1 ~ %d 之间' % MAX_CAPTURE_INDEX)
    return {'target': alias, 'mode': mode, 'nth': nth}


def _values_match_fields(obj, aliases):
    """两值比较：两侧都是「变量」或「元素 + 取第几个」。

    这里不校验「变量是否已经存在」：断言可以先写好、提取变量步骤后补，步骤顺序也能再调。
    名字合法就行，有没有值由回放判——真缺了会报「变量 total 还没有值」，
    比在插入时猜更准，也不会挡住「先写断言」这种正常操作。

    element 那两侧同样是「此时还没有变量」的产物：预演一条还没插入的草稿时，
    前端只有别名和规则，先按元素算一次，插入时才落成变量。
    """
    left = str(obj.get('left_var') or '').strip()
    left_element = _element_side(obj['left_element'], aliases) if obj.get('left_element') else None
    if not left and not left_element:
        raise IntentError('两值比较要先指定左边的变量')
    if left:
        try:
            left = check_var_name(left)
        except ValueError as exc:
            raise IntentError(str(exc))
    op = str(obj.get('op') or 'equal').strip()
    if op not in ('equal', 'not_equal'):
        raise IntentError('比较关系只能是相等或不相等')
    compare = str(obj.get('compare') or 'auto').strip()
    if compare not in ('auto', 'number', 'text'):
        raise IntentError('比较方式只能是自动 / 数字 / 文字')
    out = {'left_var': left or None, 'left_element': left_element,
           'op': op, 'compare': compare, 'right_var': None, 'right_element': None,
           'right_const': None}
    right_var = str(obj.get('right_var') or '').strip()
    right_element = _element_side(obj['right_element'], aliases) if obj.get('right_element') else None
    # 手写的常量。「变量不等于 0」这种断言，右边本来就没有元素可拾、也不值得为它
    # 单独建一个变量，所以允许直接写字面量。用 `is not None` 判断：空串是合法的常量
    # （比「这段文字是空的」），和「没填」要分开。
    right_const = obj.get('right_const')
    if right_var:
        try:
            out['right_var'] = check_var_name(right_var)
        except ValueError as exc:
            raise IntentError(str(exc))
    elif right_const is not None:
        text = str(right_const)
        if len(text) > MAX_CONST_LENGTH:
            raise IntentError('常量最长 %d 个字符' % MAX_CONST_LENGTH)
        out['right_const'] = text
    elif right_element:
        out['right_element'] = right_element
    else:
        target = obj.get('target')
        if target not in aliases:
            raise IntentError('右边要选一个元素、引用另一个变量，或者填一个常量')
        out['target'] = target
    return out


def validate(obj, aliases):
    """校验意图对象，返回规范化后的意图。字段不合法时抛 IntentError。"""
    if not isinstance(obj, dict):
        raise IntentError('意图必须是对象')
    kind = obj.get('type')
    if kind not in INTENT_TYPES + (PAGE_READY,):
        raise IntentError('未知的意图类型：%r' % kind)

    intent = {'type': kind, 'target': None, 'value': None, 'seconds': None,
              'timeout': None, 'interval': None, 'reload': False,
              # 只有 row_match 会用；其余类型保持 null，前端按类型判断，不需要额外分支。
              'table': None, 'columns': None, 'scope': None, 'scope_rows': None}

    if kind == 'row_match':
        intent.update(_row_match_fields(obj))
        intent.update(_poll_fields(obj))
        return intent

    if kind == 'values_match':
        intent.update(_values_match_fields(obj, aliases))
        intent.update(_poll_fields(obj))
        return intent

    if kind in NEEDS_TARGET:
        target = obj.get('target')
        if target not in aliases:
            raise IntentError('目标 %r 不在已录元素中，请从下拉框选择或先拾取' % target)
        intent['target'] = target

    if kind in NEEDS_VALUE:
        value = obj.get('value')
        if not isinstance(value, str) or not value.strip():
            raise IntentError('%s 需要填写文字或值' % kind)
        intent['value'] = value.strip()

    if kind == 'sleep':
        try:
            seconds = float(obj.get('seconds'))
        except (TypeError, ValueError):
            raise IntentError('sleep 需要秒数')
        if not 0 < seconds <= MAX_SLEEP_SECONDS:
            raise IntentError('sleep 秒数需在 0 到 %d 之间' % MAX_SLEEP_SECONDS)
        intent['seconds'] = seconds

    if kind == PAGE_READY:
        state = obj.get('state') or 'load'
        if state not in READY_STATES:
            raise IntentError('等待加载的状态只能是 %s' % ' / '.join(READY_STATES))
        intent['state'] = state
        # 只认超时，不认「等不到就刷新」：刷新会把这个文档的加载状态重置掉，
        # 越刷越等不到，语义上也不成立。
        intent.update(_poll_fields({k: v for k, v in obj.items() if k != 'reload'}))
        if not intent['timeout']:
            intent['timeout'] = DEFAULT_READY_SECONDS
        return intent

    # 除 sleep 外都能带「最长等待」：填了就从立即断言变成轮询等待，不用选两次。
    if kind != 'sleep':
        intent.update(_poll_fields(obj))

    return intent


def apply_poll(intent, changes):
    """就地改「最长等待 / 刷新间隔」，返回新的 intent。

    changes 里出现的键才覆盖，没出现的保持原值；timeout 显式给 null 表示改回立即断言。
    校验仍然走 _poll_fields，避免编辑入口和插入入口出现两套规则。
    """
    merged = dict(intent or {})
    for key in POLL_KEYS:
        if key in changes:
            merged[key] = changes[key]
    merged.update(_poll_fields(merged))
    return merged


def _number(raw, what):
    try:
        return float(raw)
    except (TypeError, ValueError):
        raise IntentError('%s必须是秒数' % what)


def _poll_fields(obj):
    """轮询等待的三个可选参数。

    timeout 缺省表示「沿用框架默认超时」（PW/RF 都约 5 秒），保持老行为不变；
    但勾了 reload 就必须显式给 timeout —— 每 5 秒刷一次却只等 5 秒，等于没等。
    """
    out = {'timeout': None, 'interval': None, 'reload': bool(obj.get('reload'))}
    raw_timeout = obj.get('timeout')
    if raw_timeout in (None, ''):
        if out['reload']:
            raise IntentError('勾了「等不到就刷新页面」就必须填写最长等待秒数')
        return out
    timeout = _number(raw_timeout, '最长等待')
    # 模型有时用 0 表达「不等待」。这和没填是同一个意思，不该变成一个莫名其妙的报错；
    # 但勾了「等不到就刷新」时 0 秒仍然不成立，按缺省处理继续报错。
    if timeout == 0:
        if out['reload']:
            raise IntentError('勾了「等不到就刷新页面」就必须填写最长等待秒数')
        return out
    if not 0 < timeout <= MAX_WAIT_SECONDS:
        raise IntentError('最长等待需在 0 到 %d 秒之间' % MAX_WAIT_SECONDS)
    out['timeout'] = timeout
    if not out['reload']:
        return out
    raw_interval = obj.get('interval')
    interval = DEFAULT_POLL_INTERVAL if raw_interval in (None, '') else _number(raw_interval, '刷新间隔')
    if not MIN_POLL_INTERVAL <= interval <= MAX_POLL_INTERVAL:
        raise IntentError('刷新间隔需在 %d 到 %d 秒之间' % (MIN_POLL_INTERVAL, MAX_POLL_INTERVAL))
    if interval > timeout:
        raise IntentError('刷新间隔不能大于最长等待')
    out['interval'] = interval
    return out


def parse_intent(text, aliases, ask_model):
    """ask_model(system, prompt) -> str，由调用方提供（所选 OpenCode 模型）。"""
    if not (text or '').strip():
        raise IntentError('描述不能为空')
    raw = ask_model(SYSTEM_PROMPT, build_prompt(text.strip(), aliases))
    return validate(_extract_json(raw), aliases)
