"""给「封装为动作」起名字：把一小段步骤交回模型，要一个动宾结构的短名字。

为什么要单独一个模块，而不是塞进 actions.py：actions.py 是纯函数（不碰网络、
不碰线程），这样封装逻辑才能被随便单测。起名要等模型，还得能吃失败，性质完全不同。

调用路径有两条，优先走第一条：
1. 录制期常驻的 AskPool（`ask_pool.py`）。录制一开始就起好进程并预热过，
   同一条 serve 已经跑过断言解析，所以这里是热连接。
2. `oc_text.TextWorker.shared()`，进程级常驻的 serve。录制外（比如续录前的
   编辑界面）或 AskPool 没起来时用这条，第一次会付 5~7 秒的 struct 启动成本。

实测（4rount-hyper/gpt-6-luna，同一段 4 步）：
- 直连 provider `/chat/completions`：4~55 秒（首调是上游模型冷启动）；
- 走 opencode serve：13 秒（该进程首调）、2.9 秒、10 秒。
所以这不是「进程慢」，是模型本身偶尔要十几秒。界面必须按「按钮 + 转圈」做，
不能指望它秒回。
"""
import re

from app.services import models_config

# 一次起名最多等这么久。超过就报错让用户重试，挂着不如直接说没拿到。
TIMEOUT = 45
MAX_NAME = 40
MAX_DESC = 200

SYSTEM = (
    '你在整理自动化测试录制的操作步骤。给这一小段步骤起一个动作用名。\n'
    '要求：\n'
    '- 6~12 个汉字，动宾结构，说清「做什么」，比如「查询终端」「新增并保存记录」；\n'
    '- 不要编号、不要引号、不要句号，不要写成「第一步…」这种描述；\n'
    '- desc 用一句话说明这段做了什么，不超过 30 字，可以留空；\n'
    '- 只返回 JSON：{"name": "...", "desc": "..."}，不要任何解释。'
)

# 名字里不该出现的东西：模型很爱加书名号、引号、编号、结尾句号。
_STRIP = '「」『』""\'\'《》【】[]()（）'
_LEADING_NO = re.compile(r'^\s*(?:第?\s*\d+\s*[.、)）:：]\s*|[-*•]\s*)')


class NamingError(RuntimeError):
    """起名不可用。消息直接给用户看。"""


def _one_line(step):
    """把一步压成一行中文。只取「人话」需要的字段，不带定位信息。

    定位不能给模型看：一长串 xpath 会把提示词带偏，它开始讨论选择器好不好，
    而不去想这段在业务上做了什么。
    """
    target = step.get('target') or {}
    alias = (target.get('alias') or '').strip()
    snap = target.get('snap') or {}
    text = (snap.get('text') or '').strip()
    kind = step.get('type')
    value = step.get('value')
    if value is not None and not isinstance(value, str):
        value = str(value)

    if kind == 'click':
        return '点击「%s」' % (alias or text or '元素')
    if kind == 'fill':
        return '在「%s」输入 %s' % (alias or '输入框', _quote(value))
    if kind == 'select':
        return '在「%s」选择 %s' % (alias or '下拉框', _quote(value))
    if kind == 'upload':
        return '上传文件到「%s」' % (alias or '上传控件')
    if kind == 'download':
        return '点击「%s」并下载文件' % (alias or '下载')
    if kind == 'wait':
        return '等待「%s」出现' % (alias or value or '页面就绪')
    if kind == 'assert':
        return '断言：%s' % ((step.get('text') or alias or '页面状态')[:40])
    if kind in ('goto', 'reload'):
        url = step.get('url') or ''
        return '刷新页面' if kind == 'reload' else ('打开 %s' % url if url else '打开页面')
    if kind == 'sleep':
        secs = step.get('seconds') or step.get('value') or ''
        return '固定等待 %s 秒' % secs if secs else '固定等待'
    if kind == 'new_page':
        return '打开新标签页'
    if kind == 'dialog':
        return '处理浏览器弹窗'
    if kind == 'press':
        return '按键 %s' % (value or '')
    if kind == 'call':
        return '调用动作「%s」' % (step.get('label') or '')
    if kind == 'capture':
        return '提取变量 %s' % (alias or '')
    return alias or kind or '操作'


def _quote(value):
    text = (value or '').strip()
    if not text:
        return '（清空）'
    return text if len(text) <= 20 else text[:20] + '…'


def digest(steps):
    """把步骤压成给模型看的几行文字。"""
    lines = [_one_line(step) for step in (steps or [])]
    return '\n'.join('%d. %s' % (i, line) for i, line in enumerate(lines, 1))


def clean_name(raw):
    """把模型给的名字收拾干净；收拾完不像名字就返回空串。"""
    name = str(raw or '').strip().splitlines()[0] if str(raw or '').strip() else ''
    name = _LEADING_NO.sub('', name).strip()
    name = name.strip(_STRIP).strip()
    name = name.rstrip('。.，,；;：:')
    # 「动作名：查询终端」这类前缀，模型偶尔会自作多情加上。
    name = re.sub(r'^(?:动作名?|名称|名字)\s*[:：]\s*', '', name)
    name = name.strip(_STRIP).strip()
    if not name or len(name) < 2:
        return ''
    return name[:MAX_NAME]


def clean_desc(raw):
    desc = str(raw or '').replace('\n', ' ').strip().strip(_STRIP).strip()
    desc = desc.rstrip('。.，,')
    return desc[:MAX_DESC]


def pick_model():
    """起名 / 分组用的模型：默认模型的加速通道，没有这条通道就用默认。

    实测同一段提示词：默认通道 32.7 秒、3.2 秒（还截断过一次）；加速通道
    17.2 / 6.0 秒，两次都完整。所以只要 `provider-fast` 存在就优先它，
    不存在（自建 provider 多半没有）就老老实实用默认。
    """
    ref = (models_config.default_model() or '').strip()
    if '/' not in ref:
        return ref
    provider, model = ref.split('/', 1)
    fast = '%s-fast/%s' % (provider, model)
    try:
        known = {str(m.get('id') or '') for m in models_config.flat_models(include_hidden=True)}
    except Exception:  # noqa: BLE001 - 列表读不出来就按没有加速通道处理
        return ref
    return fast if fast in known else ref


def _shared_text(prompt, model=None, system=None, timeout=None):
    """走进程级常驻 serve（`oc_text.TextWorker`）。没有配置模型时抛 NamingError。"""
    from app.services.oc_text import TextError, TextWorker
    ref = (model or '').strip() or pick_model()
    if not ref:
        raise NamingError('没有配置模型。到「设置 → 模型服务」里选一个默认模型再试')
    try:
        return TextWorker.shared().ask(ref, system or SYSTEM, prompt,
                                       timeout=timeout or TIMEOUT)
    except TextError as exc:
        raise NamingError('模型调用失败：%s' % str(exc)[:200]) from exc


def _ask_pool_text(pool, prompt, system=None, timeout=None):
    """走录制期常驻 serve。不可用就抛 AskUnavailable，由上层退回第二条路。"""
    return pool.ask(system or SYSTEM, prompt, timeout=timeout or TIMEOUT)


def ask_json(system, prompt, pool=None, model=None, timeout=None):
    """按「常驻池优先 → 进程级 serve 兜底」要一份 JSON。失败一律抛 NamingError。

    起名和批量分组共用这一条：两条路的意义是「录制中就复用已经热好的进程」，
    不是「失败重试两次」。池子**答了但不是 JSON** 属于模型问题，不再换进程重问——
    第二次大概率同样答非所问，只会让用户多等十几秒。
    """
    from app.services.oc_text import parse_json

    raw = None
    source = 'pool'
    if pool is not None:
        try:
            raw = _ask_pool_text(pool, prompt, system=system, timeout=timeout)
        except Exception:  # noqa: BLE001 - 池子没起来/挂了，退回进程级 serve
            raw = None
    if raw is None:
        source = 'shared'
        raw = _shared_text(prompt, model, system=system, timeout=timeout)
    try:
        data = parse_json(raw)
    except Exception as exc:  # noqa: BLE001
        raise NamingError('模型没有返回可解析的结果：%s' % str(exc)[:120]) from exc
    if not isinstance(data, dict):
        raise NamingError('模型没有返回可解析的结果')
    data['_source'] = source
    return data


def suggest(steps, pool=None, model=None):
    """给这段步骤起个名字，返回 {'name', 'desc', 'source'}。

    pool 是录制期常驻的 AskPool（可为 None）。它不可用就退回进程级 serve：
    「慢一点但能用」比「点了没反应」合适。
    """
    steps = list(steps or [])
    if not steps:
        raise NamingError('这段里没有步骤')
    data = ask_json(SYSTEM, '步骤：\n' + digest(steps), pool=pool, model=model)
    name = clean_name(data.get('name') or data.get('action') or '')
    if not name:
        raise NamingError('模型给的名字不可用：%s' % str(data.get('name') or '空')[:60])
    return {'name': name, 'desc': clean_desc(data.get('desc') or ''),
            'source': data.get('_source') or 'shared'}
