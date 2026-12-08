"""插入断言前的「当前页面状态」检查。

回答的是一个很窄的问题：这条断言，此刻在这个页面上成不成立？
不等待、不重跑流程、不生成代码——所以它不能替代回放校验：

- 断言插在「点击提交」之后时，当前页面还没提交，现在不成立是正常的；
- 反之现在成立，也不代表流程走到那里时仍然成立（例如提示语已经消失）。

正因为口径是「此刻」，结果里必须带上实际看到的值，让用户自己判断有没有意义。
"""
from app.services.recording import table_probe, values
from app.services.recording.locators import best_effort, build_locator, pick_for

PW_FRAMEWORK = 'playwright-ts'
MAX_ACTUAL = 200
# 读文字/状态都是瞬时动作，给个短超时防止被挂在未加载完的元素上。
READ_TIMEOUT_MS = 2000
# innerText 对 input/textarea 是空的，断言「文字包含」时用户想看的往往是输入框里的值。
JS_VISIBLE_TEXT = (
    "el => (el.tagName === 'INPUT' || el.tagName === 'TEXTAREA') "
    "? (el.value || '') : (el.innerText || el.textContent || '')"
)
# 整页文字的口径要跟「真正执行时」一致，否则录制时说成立、跑起来失败：
#   Robot 的 Wait Until Page (Does Not) Contain 用 XPath `//*[contains(., text)]`，
#   Playwright 的 toContainText 用元素 textContent —— 两者都包含被隐藏的文本。
# 所以这里也用 textContent，不再用 innerText（innerText 只算可见文本，会比执行侧宽松，
# 尤其「数据还在 DOM 里但被隐藏」时会出现「验证通过、回放不通过」）。
JS_BODY_TEXT = "() => (document.body ? (document.body.textContent || '') : '')"
# 读「提取变量」的元素时用这一条，和回放的 element_value 逐字对应：输入类控件读
# value，其余读可见文本。两值比较里的数字是拿这条读出来的，口径差一点就对不上。
JS_ELEMENT_VALUE = (
    "el => { const t = (el.tagName || '').toLowerCase();"
    " if (t === 'input' || t === 'textarea' || t === 'select') return el.value || '';"
    " return el.innerText != null ? el.innerText : (el.textContent || ''); }"
)


class VerifyError(ValueError):
    """验证无法给出结论（元素定位不可用、页面读不到等），可向用户展示。"""


def _norm(text):
    return ' '.join(str(text or '').split())


def _clip(text):
    text = _norm(text)
    return text if len(text) <= MAX_ACTUAL else text[:MAX_ACTUAL] + '…'


def _locator(frame, target):
    """在当前页面上还原这个目标。和生成同口径：优先唯一候选，否则最窄候选 + 序号。"""
    candidates = target.get('candidates') or []
    chosen = pick_for(PW_FRAMEWORK, candidates) or best_effort(PW_FRAMEWORK, candidates)
    if not chosen:
        raise VerifyError('这个元素当前在页面上找不到（所有候选都匹配 0 个）')
    spec = chosen.get('spec') or {}
    try:
        locator = build_locator(frame, spec)
    except Exception as exc:
        raise VerifyError('无法按这条定位查找元素：%s' % exc)
    index = chosen.get('index')
    if index is not None and (chosen.get('count') or 1) > 1:
        locator = locator.nth(index)
    return locator, chosen


def _result(kind, ok, actual, expected=None, detail=None, chosen=None, matches=None):
    out = {
        'ok': bool(ok),
        'kind': kind,
        'expected': expected,
        'actual': _clip(actual) if actual is not None else None,
        'detail': detail,
    }
    if chosen:
        out['locator'] = chosen['desc']
        out['matches'] = chosen.get('count')
        out['nth'] = (chosen.get('index') + 1) if chosen.get('index') is not None else None
    if matches is not None:
        out['matches'] = matches
    return out


def check(frame, target, intent):
    """在当前 frame 上判断一条断言，返回 {'ok', 'kind', 'expected', 'actual', 'detail', ...}。

    ok 只代表「此刻成立」，语义由调用方在界面里说明清楚。

    轮询等待例外：它等的是「之后」的状态，此刻不成立完全是正常的，
    所以额外带一个 poll 字段，前端据此换掉红色结论和提示语。
    """
    result = _check(frame, target, intent)
    if intent.get('timeout'):
        result['poll'] = {
            'timeout': intent.get('timeout'),
            'interval': intent.get('interval'),
            'reload': bool(intent.get('reload')),
        }
        if not result.get('ok'):
            result['detail'] = '这是轮询等待，等的是之后的页面状态，此刻不成立属正常'
    return result


def _check(frame, target, intent):
    if frame is None:
        raise VerifyError('没有可用的页面')
    kind = intent.get('type')
    value = intent.get('value')
    try:
        if kind == 'page_text_contains':
            text = _norm(frame.evaluate(JS_BODY_TEXT))
            return _result(kind, value in text, text, expected=value,
                           detail=None if value in text else '当前页面文字里没有这段内容')
        if kind == 'page_text_not_contains':
            text = _norm(frame.evaluate(JS_BODY_TEXT))
            has = value in text
            return _result(kind, not has, text, expected=value,
                           detail='当前页面文字里还有这段内容' if has else None)
        if kind == 'url_contains':
            url = frame.url or ''
            return _result(kind, value in url, url, expected=value)
        if kind in ('sleep',):
            return _result(kind, True, None, detail='固定等待不需要校验')
        # 行断言不是「某个元素怎样」：条件在表格里横向铺开，交给 table_probe 判。
        if kind == 'row_match':
            try:
                return table_probe.check(frame, intent)
            except table_probe.TableProbeError as exc:
                raise VerifyError(str(exc))
        if target is None:
            raise VerifyError('这一步需要目标元素')
        locator, chosen = _locator(frame, target)
        total = locator.count()
        if total == 0:
            # absent 的成立条件就是「找不到」：不能沿用其余类型的「匹配不到 = 不成立」，
            # 否则这个断言在录制时永远验证不通过、回放时却通过，两边口径对不上。
            if kind == 'absent':
                return _result(kind, True, '不存在', expected=value, chosen=chosen, matches=0)
            return _result(kind, False, None, expected=value, chosen=chosen, matches=0,
                           detail='当前页面上匹配不到这个元素')
        return _check_with_locator(kind, value, locator, chosen)
    except VerifyError:
        raise
    except Exception as exc:
        raise VerifyError('读取当前页面失败：%s' % exc)


def _check_with_locator(kind, value, locator, chosen):
    if kind == 'absent':
        # 走到这里说明 count > 0：元素还在页面上，断言不成立。
        return _result(kind, False, '存在', chosen=chosen, detail='这个元素还在页面上')
    if kind in ('visible', 'wait_visible'):
        visible = locator.is_visible()
        return _result(kind, visible, '可见' if visible else '不可见', chosen=chosen)
    if kind in ('hidden', 'wait_hidden'):
        visible = locator.is_visible()
        return _result(kind, not visible, '可见' if visible else '不可见', chosen=chosen)
    if kind == 'enabled':
        enabled = locator.is_enabled()
        return _result(kind, enabled, '可用' if enabled else '不可用', chosen=chosen)
    actual = _norm(locator.evaluate(JS_VISIBLE_TEXT, timeout=READ_TIMEOUT_MS))
    if kind == 'text_contains':
        return _result(kind, value in actual, actual, expected=value, chosen=chosen)
    if kind == 'text_equals':
        return _result(kind, _norm(value) == actual, actual, expected=value, chosen=chosen)
    if kind == 'value_equals':
        raw = locator.input_value(timeout=READ_TIMEOUT_MS)
        return _result(kind, _norm(raw) == _norm(value), raw, expected=value, chosen=chosen)
    raise VerifyError('未知的断言意图：%s' % kind)


def element_value(frame, target):
    """读某个目标此刻的值，返回 (原文, 命中的候选)。找不到就抛 VerifyError。

    口径和回放的 element_value 一致：输入类控件读 value，其余读可见文本。

    这里刻意不做空白折叠（本文件其他断言用 _norm 把连续空白压成一个）：两值比较
    是全等判断，折叠过的字符串会让预演比回放宽松，而「预演说成立、回放失败」是最
    难查的一类差异。
    """
    locator, chosen = _locator(frame, target)
    if locator.count() == 0:
        raise VerifyError('这个元素当前在页面上找不到（所有候选都匹配 0 个）')
    raw = str(locator.evaluate(JS_ELEMENT_VALUE, timeout=READ_TIMEOUT_MS) or '').strip()
    return raw, chosen


def capture_value(frame, target, mode='number', nth=1):
    """按「提取变量」的规则当场取一次值，返回 (值, 原文, 命中的候选)。

    录制阶段变量本来没有值——capture 存的是「取第几个数字」这条规则。所以预演只能
    把规则重跑一遍。取不到就报错，不拿别的数字凑数：和回放同一个原则，静默取错会
    让人拿着一个错的基准去查业务。
    """
    raw, chosen = element_value(frame, target)
    if (mode or 'number') == 'text':
        return raw, raw, chosen
    numbers = values.extract_numbers(raw)
    if len(numbers) < nth:
        raise VerifyError('这段文字里只有 %d 个数字，取不到第 %d 个（原文：%s）'
                          % (len(numbers), nth, raw[:60] or '空'))
    return numbers[nth - 1], raw, chosen


def values_match_result(intent, ok, left_label, left_value, right_label, right_value, note=None):
    """两值比较的预演结论：期望放右边、实际放左边，和表单里「左边是基准」的读法一致。

    不相等时给期望加个 ≠，否则结果块里两个值看起来像「要求相等却写着不成立」。
    """
    prefix = '≠ ' if (intent.get('op') or 'equal') == 'not_equal' else ''
    return {
        'ok': bool(ok),
        'kind': 'values_match',
        'expected': '%s%s = %s' % (prefix, right_label, values.show(right_value)),
        'actual': '%s = %s' % (left_label, values.show(left_value)),
        'detail': None,
        'note': note,
    }


def describe(result):
    """给日志/测试用的一句话结论。"""
    if result.get('ok'):
        return '当前页面状态：成立'
    return '当前页面状态：不成立（%s）' % (result.get('detail') or '')
