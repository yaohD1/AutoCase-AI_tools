"""按 IR 在浏览器中重放一遍，验证录制结果与断言意图是否成立。

只用于验收和预览，不生成代码、不写文件。任一步失败即抛出 ReplayError，并带上步骤号。

回放校验的是「这份录制在真实页面上还能不能走通」，也就是定位有没有失效，
而不是「生成的脚本写得对不对」。所以两个框架都能校验：RF 的 rf_* 候选本来就是
用 Playwright 的 xpath= / css= 在浏览器里数出来的，换一套候选即可，不需要 Selenium。
"""
import json
import math
import re
import tempfile
import time
from pathlib import Path
from urllib.parse import urljoin, urlparse

from playwright.sync_api import expect, sync_playwright

from app.services.recording import (assets, captcha, files, slider, table_probe, values,
                                    yieldpoint)
# 重新导出：取值规则是 values.py 定的，但回放调用点（含测试）一直按 replay 的名字用。
from app.services.recording.values import extract_numbers, to_number
from app.services.recording.ir import PAGE_READY, read_json_path
from app.services.recording.locators import (best_effort, build_locator, pick_for,
                                             picked_candidate)

ASSERT_TIMEOUT_MS = 5000
# 刷新轮询里单次判断的窗口：只等渲染，不等结果。结果要靠下一轮刷新。
POLL_CHECK_MS = 1000
PW_FRAMEWORK = 'playwright-ts'
RF_FRAMEWORK = 'robot-selenium'

# 即时回放里用来暴露「需要等待」的阈值：动作步骤执行耗时超过它就记提示；
# 失败后先短重试几次，重试期间把单次动作等待压短，避免失败步骤一拖十几秒。
TIMING_ACTION_TYPES = ('click', 'fill', 'select', 'press')
SLOW_ACTION_MS = 1000
TIMING_RETRY_DELAYS_MS = (300, 500)
TIMING_RETRY_TIMEOUT_MS = 1500
TIMING_HINT_MAX_SECONDS = 30.0

# Playwright 的时序类异常文案（定位错/语法错不在此列，重试也救不回来）。
_TIMING_MARKERS = (
    'intercepts pointer events',
    'element is not visible',
    'element is not enabled',
    'element is not stable',
    'element is not attached',
    'waiting for locator',
    'waiting for element',
    'not clickable',
    'not visible',
    'not enabled',
    'not stable',
)


class ReplayError(Exception):
    def __init__(self, message, step_no=None, step_type=None):
        super().__init__(message)
        self.step_no = step_no
        self.step_type = step_type


class ReplayStopped(Exception):
    """用户在回放中途点了停止。

    和 ReplayError 分开：这不是「这一步失败」，不该往步骤上写红标，
    也不该让调用方以为定位失效。它只是「人不看了」。
    """


class ReplayTimingError(Exception):
    """重试后仍失败，且现场明确是遮挡/时序类问题：带一份等待提示给界面。"""
    def __init__(self, message, hint=None):
        super().__init__(message)
        self.hint = hint


def _page_for(context, step):
    # 每一步都记录了它发生在哪个标签页（page_index），不能简单使用"最新打开的页面"。
    pages = context.pages
    index = step.get('page_index') or 0
    return pages[index] if index < len(pages) else pages[-1]


def element_value(loc):
    """读元素当前的值：输入类控件读 value，其余读可见文本。

    只看可见文本会漏掉输入框里的数字（比如筛选条件填了 27，页面上并没有这段文字）。
    """
    tag = ''
    try:
        tag = (loc.evaluate('el => (el.tagName || "").toLowerCase()') or '')
    except Exception:
        pass
    if tag in ('input', 'textarea', 'select'):
        try:
            return (loc.input_value() or '').strip()
        except Exception:
            pass
    return (loc.inner_text() or '').strip()


def _frame_of(page, snap):
    """按录制时记下的 url / name 找 iframe。

    老数据只有 frame_url；新数据还带 frame_name，url 匹配不上时用它兜底
    （SPA 换路由、带临时 query 都会让 url 全等匹配失效）。
    """
    frame_url = snap.get('frame_url')
    frame_name = snap.get('frame_name')
    for frame in page.frames:
        if frame_url and frame.url == frame_url:
            return frame
    if frame_name:
        return next((f for f in page.frames if f.name == frame_name), None)
    return None


def choose_locator(target, framework=PW_FRAMEWORK):
    """按框架挑回放要用的候选。

    Playwright 用录制时判定的主定位；Robot 必须换成 RF 组的候选 —— 两组是不同写法，
    PW 的 getByRole 在 SeleniumLibrary 里没有对应物，拿主定位去回放 RF 等于没验证。
    都不唯一时和生成保持一致：降级到最窄候选 + 录制时的序号。

    用户亲手在「定位详情」里选过的候选排在最前，和生成侧共用 locators.picked_candidate。
    界面显示「node-stats 第 2 个」、回放却还跑录制时的动态文本（8/27），等于改了没改。
    """
    candidates = target.get('candidates') or []
    picked = picked_candidate(target, framework)
    if picked is not None:
        return picked
    if framework == RF_FRAMEWORK:
        chosen = pick_for(framework, candidates) or best_effort(framework, candidates)
    else:
        # 和生成 / 界面共用同一套自动选择：有可用语义候选时不让唯一 css 胜出；
        # 老数据没有候选或全不可用时再退回录制时的 primary。
        chosen = (pick_for(framework, candidates) or best_effort(framework, candidates)
                  or target.get('primary'))
    # 老数据可能没有 candidates（或 RF 组为空），退回主定位，至少有东西可试。
    return chosen or target.get('primary')


def _locator(page, target, framework=PW_FRAMEWORK):
    """返回 (locator, 选中的候选)。候选一并返回，回放报告要知道用的是哪条、命中几个。"""
    if not target:
        raise ReplayError('这一步没有目标元素')
    snap = target.get('snap') or {}
    root = page
    if snap.get('frame_url') or snap.get('frame_name'):
        root = _frame_of(page, snap)
        if root is None:
            raise ReplayError('找不到目标 iframe：%s' % (snap.get('frame_name') or snap.get('frame_url')))
    chosen = choose_locator(target, framework)
    if not chosen:
        raise ReplayError('目标没有可用的定位')
    spec = chosen.get('spec')
    if not spec:
        # 老存档续录：候选只剩展示字段，没有能拿去查页面的表达式。
        # 不能猜一条（猜错就是点错元素），直接说清怎么恢复。
        raise ReplayError('这一步的目标缺少定位信息（存档续录可能没带上），请重新拾取该元素')
    locator = build_locator(root, spec)
    index = chosen.get('index')
    if index is not None and chosen.get('count', 1) > 1:
        locator = locator.nth(index)
    return locator, chosen


def _act(method, *args, timeout_ms=None):
    if timeout_ms:
        return method(*args, timeout=timeout_ms)
    return method(*args)


def _is_timing_error(exc):
    """是不是「等一等就能过」的时序类失败。"""
    low = str(exc or '').lower()
    if any(marker in low for marker in _TIMING_MARKERS):
        return True
    # Playwright 动作超时（locator.click: Timeout 10000ms exceeded...）
    return 'timeout' in low and ('locator.' in low or 'waiting for' in low)


def _blocker_desc(exc):
    """从 Playwright 的遮挡报错里认出挡住操作的浮层；认不出返回空串。"""
    msg = str(exc or '')
    if 'intercepts pointer events' not in msg.lower():
        return ''
    for line in msg.splitlines():
        if 'intercepts pointer events' not in line.lower():
            continue
        classes = ' '.join(re.findall(r'class="([^"]*)"', line)).lower()
        if any(k in classes for k in ('snackbar', 'toast', 'notification', 'message', 'alert')):
            return '提示条'
        if any(k in classes for k in ('loading', 'spinner', 'progress')):
            return '加载层'
        if any(k in classes for k in ('overlay', 'mask', 'modal', 'dialog', 'drawer')):
            return '弹窗/遮罩'
        return '页面浮层'
    return '页面浮层'


def _suggest_wait_seconds(elapsed):
    """实测等待时间向上取到 0.5 秒，至少 1 秒；别让用户猜该填多少。"""
    value = max(1.0, math.ceil(max(0.0, elapsed) * 2) / 2.0)
    return round(min(TIMING_HINT_MAX_SECONDS, value), 1)


def _hint_now():
    return time.strftime('%Y-%m-%d %H:%M:%S')


def _success_hint(step, elapsed, attempts, last_exc):
    """动作成功时，慢/重试过就记一条提示；正常步骤返回 None。"""
    if attempts > 1:
        cause = _blocker_desc(last_exc) if last_exc is not None else ''
        reason = ('被%s挡住' % cause) if cause else '元素出现较慢'
        return {
            'kind': 'retry',
            'message': '重试 %d 次后通过：%s' % (attempts - 1, reason),
            'seconds': _suggest_wait_seconds(elapsed),
            'elapsed': round(elapsed, 1),
            'attempts': attempts,
            'at': _hint_now(),
        }
    # 点击触发导航时耗时会包含等页面加载，不代表点之前需要等待；有 nav_to 的跳过。
    if elapsed * 1000 >= SLOW_ACTION_MS and not step.get('nav_to'):
        return {
            'kind': 'slow',
            'message': '这一步耗时 %.1f 秒才完成' % elapsed,
            'seconds': _suggest_wait_seconds(elapsed),
            'elapsed': round(elapsed, 1),
            'attempts': attempts,
            'at': _hint_now(),
        }
    return None


def _failure_hint(exc, attempts, elapsed):
    """失败时只有明确识别到遮挡物才提示等待；定位错不误导。"""
    cause = _blocker_desc(exc)
    if not cause:
        return None
    return {
        'kind': 'blocked',
        'message': '被%s挡住' % cause,
        'seconds': _suggest_wait_seconds(elapsed),
        'elapsed': round(elapsed, 1),
        'attempts': attempts,
        'at': _hint_now(),
    }


def run_step_with_timing(step, page, framework=PW_FRAMEWORK, workspace=None, run_dir=None,
                         variables=None, should_stop=None, pump=None):
    """执行一步并顺带探测时序问题，返回 (chosen, poll, hint)。

    正常步骤只多一次计时，不改变行为。动作步骤：
    - 成功但耗时超过阈值 → 给「此处可能需要等待」提示（Playwright 自动等过去了，
      RF/Selenium 不会自动等，所以必须在这里把问题暴露出来）；
    - 时序类失败 → 短重试；重试成功记提示，仍失败时若识别到遮挡物再带提示。
    """
    is_action = (step.get('type') or '') in TIMING_ACTION_TYPES
    started = time.monotonic()
    attempts = 0
    last_exc = None
    while True:
        attempts += 1
        kwargs = {}
        if attempts > 1:
            kwargs['timeout_ms'] = TIMING_RETRY_TIMEOUT_MS
        try:
            result = _run_step(
                step, page, framework, workspace=workspace, run_dir=run_dir,
                variables=variables, should_stop=should_stop, pump=pump, **kwargs)
            if isinstance(result, tuple) and len(result) >= 2:
                chosen, poll = result[0], result[1]
            else:
                chosen, poll = None, None
            elapsed = time.monotonic() - started
            hint = _success_hint(step, elapsed, attempts, last_exc) if is_action else None
            return chosen, poll, hint
        except ReplayStopped:
            raise
        except Exception as exc:
            if not is_action or not _is_timing_error(exc):
                raise
            last_exc = exc
            if attempts > len(TIMING_RETRY_DELAYS_MS):
                elapsed = time.monotonic() - started
                hint = _failure_hint(exc, attempts, elapsed)
                if hint:
                    raise ReplayTimingError(str(exc), hint) from exc
                raise
            if should_stop:
                should_stop()
            delay = TIMING_RETRY_DELAYS_MS[attempts - 1]
            yieldpoint.sleep(page, delay, stop=should_stop, pump=pump)


def _assert(intent, target, page, framework=PW_FRAMEWORK, variables=None, should_stop=None,
            pump=None):
    """执行一条断言/等待，返回 (选中的候选, 轮询信息或 None)。

    分两种口径：
    - 不刷新：交给 Playwright 自己的等待，一次调用等到超时，行为最接近生成的脚本；
    - 刷新轮询：Playwright 没有「刷到满足条件为止」的原生 API，得自己循环。
      单次判断只给 1 秒窗口，失败就刷新再来，周期约等于 interval，不会因为
      单次判断吃掉整个超时。
    """
    if intent.get('type') == 'row_match':
        # 表格行断言的「目标」是表格本身，步骤上根本没有 target。
        # 以前这里走到 _locator 就报「这一步没有目标元素」——录制时能加、回放必挂。
        return _poll_row_match(intent, page, should_stop, pump)
    if intent.get('reload'):
        return _poll_with_reload(intent, target, page, framework, variables, should_stop, pump)
    timeout_ms = int(float(intent['timeout']) * 1000) if intent.get('timeout') else ASSERT_TIMEOUT_MS
    return _assert_once(intent, target, page, framework, timeout_ms, variables), None


def _poll_row_match(intent, page, should_stop=None, pump=None):
    """表格行断言：轮询到「表里出现这么一行」为止。

    没有目标元素可解析，所以不走 _locator，直接让 table_probe 在当前页面上查一次；
    不成立就等 500ms 再来，和用户设的 timeout 对齐。
    """
    timeout = float(intent.get('timeout') or 20)
    started = time.monotonic()
    last = None
    while True:
        if should_stop:
            should_stop()
        if pump:
            pump()
        try:
            result = table_probe.check(page.main_frame, intent)
        except table_probe.TableProbeError as exc:
            raise ReplayError(str(exc)) from exc
        if result.get('ok'):
            return None, {'row_match': result.get('detail') or ''}
        last = result
        if time.monotonic() - started >= timeout:
            raise ReplayError(
                '表格行断言等了 %g 秒仍不成立（%s）：要求 %s，实际 %s'
                % (timeout, (last or {}).get('detail') or '没找到匹配行',
                   (last or {}).get('expected') or '?', (last or {}).get('actual') or '?'))
        if intent.get('reload'):
            page.reload(wait_until='domcontentloaded')
        yieldpoint.sleep(page, 500, stop=should_stop, pump=pump)


def _wait_briefly(page, ms, should_stop=None, pump=None):
    """分段等待：每 250ms 给一次停止检查。

    一次等 5 秒的轮询间隔如果整段睡过去，用户点停止后最多要等 5 秒才有反应；
    拆开之后最坏 250ms。
    """
    left = float(ms)
    while left > 0:
        if should_stop:
            should_stop()
        if pump:
            pump()
        chunk = min(250.0, left)
        page.wait_for_timeout(chunk)
        left -= chunk


def _poll_with_reload(intent, target, page, framework, variables=None, should_stop=None,
                      pump=None):
    timeout = float(intent['timeout'])
    interval = float(intent.get('interval') or 5)
    started = time.monotonic()
    deadline = started + timeout
    attempts = 0
    last = None
    while True:
        attempts += 1
        if should_stop:
            should_stop()
        if pump:
            pump()
        try:
            # reload 之后 DOM 已经就绪，这里只是给渲染留一点余量，不能给太长，
            # 否则「1 秒判断 + 间隔」会让实际周期明显大于用户设的间隔。
            chosen = _assert_once(intent, target, page, framework, POLL_CHECK_MS, variables)
            return chosen, {'attempts': attempts, 'reload': True,
                            'interval': interval, 'elapsed': round(time.monotonic() - started, 1)}
        except ReplayStopped:
            # 停止不是「这次判断没通过」，不能被下面那个宽 catch 当成失败吞掉
            raise
        except Exception as exc:  # noqa: BLE001 - 判断失败就是还没好，继续下一轮
            last = exc
        if time.monotonic() >= deadline:
            raise ReplayError(
                '轮询等待 %g 秒仍未成立（每 %g 秒刷新一次，共尝试 %d 次）：%s'
                % (timeout, interval, attempts, last))
        page.reload(wait_until='domcontentloaded')
        _wait_briefly(page, interval * 1000, should_stop, pump)


def _do_capture(step, page, framework, variables):
    """把元素上的一个值读出来存进变量。

    存的是「取第几个数字」这条规则，回放时才落到具体值——所以录制那天是 13/67、
    回放这天是 18/77，取到的自然是 77。取不到就明确失败，不拿别的数字凑数：
    静默取错会生成一条看起来完全正常的断言，比直接报错难查得多。
    """
    if variables is None:
        raise ReplayError('取值需要变量表，回放调用方式不对')
    conf = step.get('capture') or {}
    var = (conf.get('var') or '').strip()
    if not var:
        raise ReplayError('这一步没有变量名')
    mode = conf.get('mode') or 'number'
    nth = int(conf.get('nth') or 1)
    # 前置固定等待：刷新之后元素在、内容还是上一轮的，读早了会把旧数值存进变量，
    # 后面的断言全对但比的是错东西。等的是「数据刷新」，不是「元素出现」，所以不能
    # 用等可见代替。老步骤没有这个键，按 0 处理。
    delay = float(conf.get('wait') or 0)
    if delay > 0:
        page.wait_for_timeout(int(delay * 1000))
    loc, chosen = _locator(page, step['target'], framework)
    try:
        raw = element_value(loc)
    except Exception as exc:
        raise ReplayError('读不到「%s」的值：%s' % (var, exc)) from exc
    if mode == 'text':
        value = raw.strip()
    else:
        numbers = extract_numbers(raw)
        if len(numbers) < nth:
            raise ReplayError(
                '这段文字里只有 %d 个数字，取不到第 %d 个（原文：%s）'
                % (len(numbers), nth, (raw or '')[:60] or '空'))
        value = numbers[nth - 1]
    variables[var] = value
    return chosen, {'capture': {'var': var, 'value': value, 'mode': mode,
                                'nth': nth, 'raw': (raw or '')[:80]}}


def _absolute_url(page, url):
    """把 `/api/x` 补成完整地址。

    APIRequestContext 只吃绝对 URL（相对路径直接报 Invalid URL），而录制面板里
    存的是相对路径——换个环境域名就变了，写死完整地址反而不能搬家。
    """
    if url.lower().startswith(('http://', 'https://')):
        return url
    base = page.url or ''
    if base.startswith(('http://', 'https://')):
        parsed = urlparse(base)
        return urljoin('%s://%s' % (parsed.scheme, parsed.netloc), url)
    raise ReplayError('当前页面还没有地址，接口步骤无法补全相对路径：%s' % url)


def _json_compare(actual, op, expect):
    """JSON 字段的期望值比较。

    eq / ne 按字符串比，但两边都能转成数字时按数字比：服务端有时候返回 42，
    面板里填的是 "42"，字符串比较虽然也能过；而 42.0 和 "42" 按字符串就过不了，
    按数字能过。数值比数值才是用户填期望值时脑子里想的那件事。
    """
    if op == 'exists':
        return True
    left = '' if actual is None else str(actual)
    if op in ('eq', 'ne'):
        same = left == expect
        if not same:
            try:
                same = float(left) == float(expect)
            except (TypeError, ValueError):
                same = False
        return same if op == 'eq' else not same
    if op == 'contains':
        return expect in left
    try:
        left_num, expect_num = float(left), float(expect)
    except (TypeError, ValueError):
        return False
    return left_num > expect_num if op == 'gt' else left_num < expect_num


def _check_response(check, status, text, data):
    """执行一条校验，返回 (是否通过, 失败说明)。"""
    kind = check.get('kind')
    op = check.get('op')
    want = check.get('value')
    if kind == 'status':
        ok = (status == want) if op == 'eq' else (status != want)
        return ok, '状态码不符：期望 %s%s，实际 %s' % (
            '不等于 ' if op == 'ne' else '', want, status)
    if kind == 'json':
        path = check.get('path') or ''
        if data is None:
            return False, '响应不是合法 JSON，无法校验 %s' % path
        found, actual = read_json_path(data, path)
        if not found:
            return False, 'JSON 字段 %s 不存在（响应里没有这个键）' % path
        if op == 'exists':
            return True, ''
        ok = _json_compare(actual, op or 'eq', want)
        op_text = {'eq': '等于', 'ne': '不等于', 'contains': '包含',
                   'gt': '大于', 'lt': '小于'}.get(op, op)
        return ok, 'JSON 字段 %s 不符：期望%s %s，实际 %s' % (path, op_text, want, actual)
    if kind == 'text':
        ok = (str(want) in (text or '')) if op == 'contains' else (str(want) not in (text or ''))
        return ok, ('响应文本不含「%s」' % want) if op == 'contains' else (
            '响应文本不该含「%s」' % want)
    return False, '不认识的校验类型：%s' % kind


def _do_request(step, page, variables):
    """发一次接口请求，按 checks 校验、按 captures 取值。

    走 page.request：它和当前浏览器共享 cookie，录制时登录过，这里就不用再登一次。
    代价是它只共享 cookie，不共享 Authorization 这类自定义头——那种必须写在步骤的
    headers 里（面板会把录制时抓到的 Authorization 一并填进去）。

    校验全跑完再一起报错，而不是第一个不过就抛：一个接口常常是三处一起看，
    逐条报能让人一次改完，不用来回跑。
    """
    conf = step.get('request') or {}
    method = (conf.get('method') or 'GET').upper()
    url = _absolute_url(page, str(conf.get('url') or ''))
    headers = dict(conf.get('headers') or {})
    body_type = conf.get('body_type') or 'none'
    body = conf.get('body') or ''
    timeout = float(conf.get('timeout') or 15) * 1000

    # Content-Type 只补默认值，不覆盖用户填的：有人会写 application/json;charset=UTF-8。
    if body_type == 'json':
        if not any(k.lower() == 'content-type' for k in headers):
            headers['Content-Type'] = 'application/json'
    elif body_type == 'form':
        if not any(k.lower() == 'content-type' for k in headers):
            headers['Content-Type'] = 'application/x-www-form-urlencoded'

    kwargs = {'method': method, 'headers': headers, 'timeout': timeout,
              'fail_on_status_code': False}
    if body_type in ('json', 'form', 'text') and body:
        # data 传字符串而不是 dict：dict 会被请求库重新序列化，用户写的键序和
        # 空格全变，遇到对 body 做签名的接口就会失败。
        kwargs['data'] = body
    try:
        resp = page.request.fetch(url, **kwargs)
    except Exception as exc:      # noqa: BLE001 - 网络错误、URL 写错、页面已关，都收成一句
        raise ReplayError('接口请求发不出去：%s' % str(exc)[:200]) from exc

    status = int(resp.status)
    try:
        text = resp.text()
    except Exception:             # 二进制响应 / 已释放
        text = ''
    data = None
    if text.strip():
        try:
            data = json.loads(text)
        except ValueError:
            data = None

    failures = []
    for check in (step.get('checks') or []):
        ok, message = _check_response(check, status, text, data)
        if not ok:
            failures.append(message)
    if failures:
        raise ReplayError('；'.join(failures))

    got = {}
    for item in (step.get('captures') or []):
        var = item.get('var') or ''
        path = item.get('path') or ''
        if data is None:
            raise ReplayError('响应不是合法 JSON，取不到变量 %s（%s）' % (var, path))
        found, value = read_json_path(data, path)
        if not found:
            raise ReplayError('响应里没有 %s，取不到变量 %s' % (path, var))
        if isinstance(value, (dict, list)):
            value = json.dumps(value, ensure_ascii=False)
        stored = '' if value is None else str(value)
        got[var] = stored
        if variables is not None:
            variables[var] = stored

    return None, {'request': {'method': method, 'url': url, 'status': status,
                              'checks': len(step.get('checks') or []), 'vars': got}}


def _compare_values(left, right, op, compare):
    """按口径比较两个值，返回 (是否通过, 展示用的一对值)。

    口径本身在 values.py：同一套规则还要给「验证当前页面」的预演用，那边要是自己
    写一份，就会出现预演说成立、回放说失败的场面。这里只负责把错误换成带步骤语义的。
    """
    try:
        return values.compare(left, right, op, compare)
    except values.CompareError as exc:
        raise ReplayError(str(exc)) from exc


def _mismatch_text(left_name, shown, right_name, op, element_side=False):
    a, b = shown
    want = '相等' if op == 'equal' else '不相等'
    # 两个实际值都要报出来：只说「不相等」，用户不知道是取错了数还是页面真的不一致。
    text = '要求两边%s，实际 %s = %s，%s = %s' % (want, left_name, values.show(a), right_name, values.show(b))
    # 右值直接读元素时，拿到的是整段文字。和变量里归一化过的数字比当然不等，
    # 这不是页面不一致，是用法差一步——把话说清楚，别让用户去查业务。
    if element_side:
        text += '（右边读的是整段文字；要跟其中的数字比，先对它加一步「提取变量」抽出数字）'
    return text


def _match_values(intent, target, page, framework, timeout, variables):
    """比较两个运行时值：左值来自变量，右值是元素（读文本 / value）、另一个变量或常量。

    右值要轮询——筛选、排序之后的统计数字是异步刷新的，取第一次很可能还是旧值。
    左值不重试：它是基准，在 capture 那一步已经取过一次了，这里再等没有意义。
    右值是常量的时候没有「还没刷出来」这回事，比一次就定论，不进轮询。
    """
    variables = variables or {}
    left_name = (intent.get('left_var') or '').strip()
    if not left_name:
        raise ReplayError('两值比较缺少左边引用的变量')
    if left_name not in variables:
        raise ReplayError('变量 %s 还没有值：它前面的「提取变量」步骤可能漏了，或者变量名被改过'
                          % left_name)
    left = variables[left_name]
    op = intent.get('op') or 'equal'
    if op not in ('equal', 'not_equal'):
        raise ReplayError('比较关系只能是相等或不相等')
    compare = intent.get('compare') or 'auto'
    right_var = (intent.get('right_var') or '').strip()
    if right_var:
        if right_var not in variables:
            raise ReplayError('变量 %s 还没有值' % right_var)
        ok, shown = _compare_values(left, variables[right_var], op, compare)
        if not ok:
            raise ReplayError(_mismatch_text(left_name, shown, right_var, op))
        return None
    # 手写的常量：不读页面也不读变量，直接和字面量比，所以没有轮询可言。
    # 「变量不等于 0」这类断言用它，比为了一个固定的 0 去建一条提取步骤省事。
    right_const = intent.get('right_const')
    if right_const is not None:
        ok, shown = _compare_values(left, right_const, op, compare)
        if not ok:
            raise ReplayError(_mismatch_text(left_name, shown, '常量 %s' % right_const, op))
        return None
    loc, chosen = _locator(page, target, framework)
    right_name = (target or {}).get('alias') or '右边元素'
    deadline = time.monotonic() + max(timeout, 0) / 1000.0
    shown = None
    while True:
        try:
            current = element_value(loc)
        except Exception as exc:
            raise ReplayError('读不到右边元素的值：%s' % exc) from exc
        ok, shown = _compare_values(left, current, op, compare)
        if ok:
            return chosen
        if time.monotonic() >= deadline:
            break
        page.wait_for_timeout(200)
    raise ReplayError(_mismatch_text(left_name, shown, right_name, op, element_side=True))


# 只有「期望元素存在」的断言才按文本收敛：hidden 类如果收敛成 0 个匹配，
# expect(...).to_be_hidden 反而会通过，等于把失败改成假绿。
_NARROW_KINDS = ('visible', 'wait_visible', 'enabled', 'text_contains',
                 'text_equals', 'value_equals')


def _narrow_by_target(loc, want):
    """定位匹配到多行时，用断言里的目标文本收敛成一行。返回 (locator, 是否收敛)。

    表格里的 `tr > td:nth-of-type(2)` 天生匹配每一行。strict 模式在「旧数据还没刷掉」
    的那一瞬间就抛错——实测 timeout=15s 也只用了 0.02 秒——等待根本没机会生效。
    按文本过滤后，目标不在页面上是 0 个匹配，expect 才会老实等到它出现。
    """
    want = (want or '').strip()
    if not want:
        return loc, False
    try:
        if loc.count() <= 1:
            return loc, False
    except Exception:  # noqa: BLE001 - 数不出来就按原样走，别把断言本身搞挂
        return loc, False
    try:
        return loc.filter(has_text=want), True
    except Exception:  # noqa: BLE001
        return loc, False


def _assert_once(intent, target, page, framework, timeout, variables=None):
    kind = intent['type']
    value = intent.get('value')
    if kind == PAGE_READY:
        # 和 Playwright 同口径：当前文档已经到这个状态就立刻返回，不再等——回放要的
        # 正是这个行为，否则「已经加载完」也要白等满超时。
        page.wait_for_load_state(intent.get('state') or 'load', timeout=timeout)
        return None
    if kind == 'url_contains':
        page.wait_for_url(lambda url: value in url, timeout=timeout)
        return None
    if kind == 'page_text_contains':
        # 整页文字断言没有目标元素：body 的文字里包含即可，和生成时写的 expect(body).toContainText 同口径。
        expect(page.locator('body')).to_contain_text(value, timeout=timeout)
        return None
    if kind == 'page_text_not_contains':
        # 反向：整页可见文字里不许出现。用 not_to_contain_text 而不是「取文本再判断」，
        # 这样 timeout 是真的在轮询（列表删完那一下才返回），不是睡满再判一次。
        expect(page.locator('body')).not_to_contain_text(value, timeout=timeout)
        return None
    if kind == 'values_match':
        # 放在解析目标之前：右值可能是另一个变量，那种情况下这一步根本没有元素。
        return _match_values(intent, target, page, framework, timeout, variables)
    loc, chosen = _locator(page, target, framework)
    if kind in _NARROW_KINDS:
        loc, narrowed = _narrow_by_target(loc, intent.get('target'))
        if narrowed and isinstance(chosen, dict):
            # 报告里能看出这条不是原生单匹配，而是按文本收敛过的。
            chosen = dict(chosen, narrowed=True)
    if kind in ('visible', 'wait_visible'):
        expect(loc).to_be_visible(timeout=timeout)
    elif kind == 'absent':
        # 元素不存在即成立。to_have_count(0) 会一直轮询到「匹配数归零」，
        # 比 to_be_hidden 更明确：后者对「从未出现过」和「存在但不可见」一视同仁。
        expect(loc).to_have_count(0, timeout=timeout)
    elif kind in ('hidden', 'wait_hidden'):
        expect(loc).to_be_hidden(timeout=timeout)
    elif kind == 'enabled':
        expect(loc).to_be_enabled(timeout=timeout)
    elif kind == 'text_contains':
        expect(loc).to_contain_text(value, timeout=timeout)
    elif kind == 'text_equals':
        expect(loc).to_have_text(value, timeout=timeout)
    elif kind == 'value_equals':
        expect(loc).to_have_value(value, timeout=timeout)
    else:
        raise ReplayError('未知的断言意图：%s' % kind)
    return chosen


def _arm_dialog(page, step, probe):
    """在触发弹窗的那一步之前注册处理方式。

    Playwright 一旦有 dialog 监听就不再自动接管，而等走到 dialog 步骤再注册已经晚了：
    页面在弹窗出现的那一刻就挂起了。所以必须提前一步装好。
    """
    action = step.get('value') or 'accept'

    def on_dialog(dialog):
        try:
            probe['seen'].append({'kind': dialog.type, 'message': dialog.message})
        except Exception:
            pass
        try:
            if action == 'dismiss':
                dialog.dismiss()
            else:
                dialog.accept()
        except Exception:
            pass

    probe['page'] = page
    probe['handler'] = on_dialog
    page.on('dialog', on_dialog)
    return probe


def _disarm_dialog(probe):
    """卸掉没用上的监听。

    多余注册的 handler 会替后面的弹窗拿主意（把 Playwright 默认的 auto-dismiss 改成 accept），
    而这一步其实没有弹窗，必须清掉，否则会悄悄改变后续步骤的行为。
    """
    if not probe:
        return
    page, handler = probe.get('page'), probe.get('handler')
    if page is not None and handler is not None:
        try:
            page.remove_listener('dialog', handler)
        except Exception:
            pass


def _replay_dir():
    """这次回放的下载目录。

    放在 storage/recording-replays 而不是系统临时目录：断言失败时用户要能自己去
    把文件打开看一眼，知道「到底导出成什么样了」比只看到一句「行数不符」有用得多。
    不自动清理——回放不常跑，文件也都是KB级。
    """
    base = Path(__file__).resolve().parents[4] / 'storage' / 'recording-replays'
    base.mkdir(parents=True, exist_ok=True)
    return Path(tempfile.mkdtemp(dir=str(base), prefix='run-'))


def _do_upload(step, page, framework, workspace):
    """把文件塞进上传控件，返回 (用到的候选, 文件明细)。

    用户录到的目标几乎都不是 input 本身：他点的是「选择文件」按钮，真 input 被组件藏着。
    所以按三级顺序找：录制时算好的 selector → 从目标元素现场再找一次 → 目标自己就是 input。
    第三级还要留，是因为有些组件把 input 做成透明的覆盖层，用户确实可能直接拾取到它。
    """
    info = step.get('file') or {}
    rel = str(info.get('path') or '').strip()
    if not rel:
        raise ReplayError('这一步没有选文件')
    if not workspace:
        raise ReplayError('没有工作区，找不到导入的文件（资产是相对工作区存的）')
    try:
        path = assets.abs_path(workspace, rel)
    except assets.AssetError as exc:
        raise ReplayError(str(exc)) from exc
    if not path.is_file():
        raise ReplayError('文件不存在：%s（资产要跟用例一起提交，不能只在录制那台机器上）' % rel)

    target = step.get('target') or {}
    loc, chosen = _locator(page, target, framework)
    snap = target.get('snap') or {}
    root = page
    if snap.get('frame_url') or snap.get('frame_name'):
        root = _frame_of(page, snap)
        if root is None:
            raise ReplayError('找不到目标所在的 iframe')
    size = path.stat().st_size
    filled = False
    selector = str(info.get('selector') or '').strip()
    if selector:
        try:
            hit = root.locator(selector)
            if hit.count() > 0:
                hit.first.set_input_files(str(path))
                filled = True
        except Exception:
            # selector 是录制那一刻的结构路径，页面改过就会失效。失效不是错误，
            # 走下一级从目标元素现场找。
            filled = False
    if not filled:
        try:
            found = loc.first.evaluate(files.FIND_INPUT_JS)
        except Exception:
            found = ''
        if isinstance(found, str) and found:
            root.locator(found).first.set_input_files(str(path))
            filled = True
    if not filled:
        try:
            loc.set_input_files(str(path))
        except Exception as exc:
            raise ReplayError(
                '这个元素不是文件上传控件，也没在它附近找到 input[type=file]。'
                '请重新拾取「选择文件」按钮所在的区域：%s' % exc) from exc
    return chosen, {'file': {'name': path.name, 'size': size, 'path': rel}}


def min_rows_of(expect_conf, variables):
    """这一步「至少几行」到底是多少：固定数字，或者一个变量的值。

    变量那一路取不到、或者不是数字，一律报错。静默退回 0 会让整条行数校验消失，
    而这种失败看起来像「校验通过了」——比直接报错难查得多。
    """
    conf = expect_conf or {}
    var = (conf.get('min_rows_var') or '').strip()
    if not var:
        return int(conf.get('min_rows') or 0)
    pool = variables or {}
    if var not in pool:
        raise ReplayError('行数变量 %s 还没有值：它前面的「提取变量」步骤可能漏了，'
                          '或者变量名被改过' % var)
    raw = pool[var]
    try:
        rows = int(float(str(raw).replace(',', '').strip()))
    except (TypeError, ValueError):
        raise ReplayError('行数变量 %s 的值不是数字：%r' % (var, raw)) from None
    # 变量取的是页面上的「共 N 条」，导出文件里还有表头。加上它才是文件应有的行数；
    # 不加的话表头会顶替掉「少一条数据」的差值，校验形同虚设。
    header = max(0, int(conf.get('header_rows') or 0))
    return max(0, rows) + header


def _do_download(step, page, framework, run_dir, variables=None):
    """点一下触发下载，等文件落盘并按 expect 校验。

    不用「盯目录里多了谁」来等（Selenium 那边才需要那么做）：Playwright 的 download 事件
    由浏览器直接交给我们，save_as 写完才算返回，天然没有 .crdownload 半截文件的问题。
    """
    expect_conf = dict(step.get('expect') or {})
    # 行数可能是变量：导出条数跟着页面数据变时，写死一个数只会在数据变多时误报。
    expect_conf['min_rows'] = min_rows_of(expect_conf, variables)
    timeout = float(expect_conf.get('timeout') or 30)
    # 正常路径由 _run 传 run_dir；单独调这一步（测试、预览）时给个临时目录，不要抛 TypeError。
    folder = Path(run_dir or tempfile.mkdtemp(prefix='ac-download-')) / 'downloads'
    folder.mkdir(parents=True, exist_ok=True)
    loc, chosen = _locator(page, step['target'], framework)
    try:
        with page.expect_download(timeout=timeout * 1000) as waiting:
            loc.click()
        download = waiting.value
    except Exception as exc:
        raise ReplayError(
            '点击后 %g 秒内没有开始下载。如果这个按钮会先打开一个新标签页、再由那个页面下载，'
            '这一步要放在真正触发下载的那次点击之后：%s' % (timeout, exc)) from exc
    name = assets.safe_name(download.suggested_filename or 'download')
    target = folder / name
    index = 2
    while target.exists():
        # 同名不覆盖：同一条用例连续导出两个文件时，前一个还要留着做对比。
        target = folder / ('%s-%d%s' % (Path(name).stem, index, Path(name).suffix))
        index += 1
    try:
        download.save_as(str(target))
    except Exception as exc:
        raise ReplayError('下载的文件保存失败：%s' % exc) from exc
    result = files.verify(target, expect_conf)
    result.pop('path', None)
    if not result.get('ok'):
        raise ReplayError('下载的文件不符合预期：%s' % (result.get('error') or '未知原因'))
    return chosen, {'file': result}


def _run_step(step, page, framework=PW_FRAMEWORK, workspace=None, run_dir=None, variables=None,
              should_stop=None, pump=None, timeout_ms=None):
    """执行一步，返回 (这一步实际用到的定位候选, 附加信息)。

    附加信息目前只有轮询等待用得上（试了几次、刷了几轮），没有的话是 None。
    timeout_ms 只在时序重试时传入，把单次动作等待压短，别让失败步骤一拖十几秒。
    """
    kind = step['type']
    if kind == 'capture':
        return _do_capture(step, page, framework, variables)
    if kind == 'request':
        # 接口步骤不碰元素，也不需要 page 可见：登录态在 context 上，cookie 自动带。
        return _do_request(step, page, variables)
    if kind == 'goto':
        url = step['url']
        # 同源同路径、只有 hash 不同时，goto 只是一次同文档跳转，页面**不会重新加载**：
        # 上一轮留下的弹层、半填的输入框全都在。实测「从头回放」接着上一次失败的页面跑，
        # 第一步 fill 就被滑块弹层的遮罩挡住，10 秒后报「元素找不到」。
        # 先清成空白页，保证「从头」真的是从头。
        try:
            if page.url.split('#')[0] == url.split('#')[0]:
                page.goto('about:blank')
        except Exception:  # noqa: BLE001 - 读不到当前地址就按原样导航
            pass
        page.goto(url, wait_until='domcontentloaded')
        return None, None
    if kind == 'reload':
        # 和 goto 不等价：这里要的正是「重新加载当前文档」，而不是重新请求一个地址。
        page.reload(wait_until='domcontentloaded')
        return None, None
    if kind == 'close':
        # 不真的关：回放的浏览器是调试器自己的，关掉之后后面的步骤（包括后置处理）
        # 全部落到已关闭的会话上，报出来的失败会指向「定位失效」这个错误方向。
        # 这一步在回放里要验证的只是「存在且写法对」，真正的关闭由调用方收尾。
        return None, None
    if kind == 'click':
        loc, chosen = _locator(page, step['target'], framework)
        _act(loc.click, timeout_ms=timeout_ms)
        return chosen, None
    if kind == 'fill':
        loc, chosen = _locator(page, step['target'], framework)
        _act(loc.fill, step.get('value') or '', timeout_ms=timeout_ms)
        return chosen, None
    if kind == 'select':
        loc, chosen = _locator(page, step['target'], framework)
        _act(loc.select_option, step.get('value'), timeout_ms=timeout_ms)
        return chosen, None
    if kind == 'press':
        loc, chosen = _locator(page, step['target'], framework)
        _act(loc.press, step.get('value'), timeout_ms=timeout_ms)
        return chosen, None
    if kind == 'dialog':
        # accept / dismiss 在触发它的前一步之前就注册好了（见 _run）。
        # 这里只把事件循环转一下，让那个回调落地——同步 API 只在调用期间分发事件。
        page.wait_for_timeout(200)
        return None, None
    if kind == 'sleep':
        # 分段睡：一次「固定等待 30 秒」会把命令队列锁 30 秒（收起面板、停止都没反应）。
        yieldpoint.sleep(page, float(step['intent']['seconds']) * 1000,
                         stop=should_stop, pump=pump)
        return None, None
    if kind == 'slider':
        # 这一条不是「点一个元素」，而是一段固定流程（找容器 → 问视觉模型 → 拖动）。
        # 失败要抛出去：滑块没过就继续往下走，后面的断言会在错误页面上跑，失败信息更远。
        try:
            outcome = slider.solve(page, step.get('slider') or {}, should_stop=should_stop,
                                   pump=pump)
        except slider.SliderError as exc:
            raise ReplayError(str(exc)) from exc
        if not outcome.get('ok'):
            raise ReplayError(outcome.get('error') or '滑块验证没有通过')
        return None, {'slider': outcome}
    if kind == 'captcha':
        # 和滑块一样是「一段固定流程」，但它不判成败：码填进去了就算这一步成功，
        # 码对不对由后面的提交 + 断言决定。所以这里没有 ok 字段要检查。
        try:
            outcome = captcha.solve(page, step.get('captcha') or {}, should_stop=should_stop,
                                    pump=pump)
        except captcha.CaptchaError as exc:
            raise ReplayError(str(exc)) from exc
        return None, {'captcha': outcome}
    if kind == 'upload':
        return _do_upload(step, page, framework, workspace)
    if kind == 'download':
        return _do_download(step, page, framework, run_dir, variables)
    if kind in ('assert', 'wait'):
        return _assert(step['intent'], step.get('target'), page, framework, variables,
                       should_stop=should_stop, pump=pump)
    raise ReplayError('回放不支持的步骤：%s' % kind)


def _step_label(step):
    """给明细里没有 alias / url 的步骤补一句人话，否则报告里只剩一个破折号。"""
    kind = step.get('type')
    if kind == 'reload':
        return '刷新当前页面'
    if kind == 'close':
        return '关闭浏览器'
    if kind == 'press':
        return '按键：%s' % (step.get('value') or '')
    if kind == 'dialog':
        info = step.get('dialog') or {}
        action = '确定' if (info.get('action') or step.get('value')) == 'accept' else '取消'
        message = (info.get('message') or '').strip()
        return '弹窗（%s）：%s' % (action, message[:40] or info.get('kind') or '未捕获')
    if kind == 'capture':
        conf = step.get('capture') or {}
        var = conf.get('var') or '变量'
        if (conf.get('mode') or 'number') == 'text':
            return '提取变量：读整段文字存入 %s' % var
        return '提取变量：取第 %s 个数字存入 %s' % (conf.get('nth') or 1, var)
    if kind == 'request':
        conf = step.get('request') or {}
        return '接口：%s %s' % (conf.get('method') or 'GET',
                               (conf.get('url') or '')[:80])
    if kind == 'slider':
        selector = ((step.get('slider') or {}).get('selector') or '').strip()
        return '滑块验证（%s）' % (selector or '自动识别容器')
    if kind == 'captcha':
        conf = step.get('captcha') or {}
        bits = ['字母数字' if conf.get('charset') == 'alnum'
                else ('任意字符' if conf.get('charset') == 'any' else '数字')]
        if conf.get('length'):
            bits.append('%d 位' % conf['length'])
        if not (conf.get('selector') or '').strip():
            bits.append('自动找图')
        return '验证码识别（%s）' % ' · '.join(bits)
    return None


def _entry(step, chosen, ok, error=None, poll=None, hint=None):
    """回放报告里的一行：这一步行不行、用哪条定位、命中几个、取第几个。"""
    target = step.get('target') or {}
    # 滑块把结果放在 poll 里带出来，这里拆出去（见下面的字段说明）。
    slider_detail = poll.get('slider') if isinstance(poll, dict) else None
    captcha_detail = poll.get('captcha') if isinstance(poll, dict) else None
    file_detail = poll.get('file') if isinstance(poll, dict) else None
    capture_detail = poll.get('capture') if isinstance(poll, dict) else None
    request_detail = poll.get('request') if isinstance(poll, dict) else None
    used = None
    if chosen:
        matches = chosen.get('count')
        spec = chosen.get('spec') or {}
        # syntax 是真正会被写进脚本的写法（RF 为 xpath= / css=，PW 为 getByRole(...)），
        # 前端拿它和生成结果对照，避免「回放用的定位」和「生成的定位」各说各话。
        syntax = spec['args'][0] if spec.get('method') == 'locator' and spec.get('args') else chosen['desc']
        used = {
            'kind': chosen['kind'],
            'desc': chosen['desc'],
            'syntax': syntax,
            'matches': matches,
            # 命中多个时才记录取第几个，和生成的语义保持一致（0 基 → 展示 1 基）
            'nth': (chosen.get('index') + 1) if (matches or 0) > 1 and chosen.get('index') is not None else None,
            'degraded': (matches or 0) > 1,
        }
    return {
        'no': step.get('no'),
        'type': step.get('type'),
        'alias': target.get('alias'),
        # goto 没有目标元素，报告里用 URL 代替 alias，否则明细里只剩一个破折号
        'url': step.get('url'),
        # reload 既没有 alias 也没有 url，给它一句说明，别让明细里空着。
        'label': _step_label(step),
        'ok': ok,
        'error': error,
        'used': used,
        # 轮询等待才有的明细：等了几秒、刷新了几轮。失败时靠它区分「设备没起来」和「定位写错了」。
        # 滑块的结果不能塞进 poll：前端把 poll 当「等了多久 / 刷新几次」渲染，
        # 塞进去就会显示成「轮询 undefineds」。单独一个字段。文件同理。
        'poll': None if (slider_detail or captcha_detail or file_detail
                         or capture_detail or request_detail) else poll,
        'slider': slider_detail,
        'captcha': captcha_detail,
        # 取值的落点：变量名 + 这次读到的值。前端据此显示「total = 67」，
        # 比只给一个对勾有用——用户能立刻看出抽的是不是他想要的那个数。
        'capture': capture_detail,
        # upload / download 的落盘结果：文件名、体积、行数。前端拿它在步骤行里显示
        # 「导出成功 · 123KB · 18 行」，比只给一个绿色对勾有用得多。
        'file': file_detail,
        # 接口步骤的结果：方法、地址、实际状态码、取到了哪些变量。
        'request': request_detail,
        # 时序提示（需要等待）：即时回放用来显示「一键插入固定等待」。
        'hint': hint,
    }


def _run(steps, framework, headless, on_step, workspace=None):
    done = 0
    run_dir = _replay_dir()
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=headless)
        try:
            # 和录制用同一套证书策略：内网系统多为自签名证书，校验一开就
            # net::ERR_CERT_AUTHORITY_INVALID，回放连页面都进不去，会被误报成定位失效。
            # accept_downloads 默认就是 True，这里显式写出来：回放依赖它，关掉之后
            # expect_download 永远等不到事件，报出来的错会指向「按钮没点中」这个错误方向。
            context = browser.new_context(ignore_https_errors=True, accept_downloads=True)
            context.new_page()
            # 取值步骤写进来、两值比较读出去，都走这张表。作用域是一次回放：
            # 两次运行之间不该串值，否则上一轮的 27 会顶替这一轮没取到的情况。
            variables = {}
            i = 0
            # 下一步要是弹窗步骤，处理方式必须在当前步执行之前交给浏览器，所以在这里拿着。
            probe = None
            while i < len(steps):
                step = steps[i]
                upcoming = steps[i + 1] if i + 1 < len(steps) else None
                if upcoming and upcoming['type'] == 'dialog' and probe is None:
                    probe = _arm_dialog(_page_for(context, upcoming), upcoming,
                                        {'seen': [], 'no': upcoming.get('no')})
                try:
                    if upcoming and upcoming['type'] == 'new_page':
                        # 录制时这一步打开了新标签页，回放时同样要接住它，并等它加载完。
                        with context.expect_page() as info:
                            chosen, poll, hint = run_step_with_timing(
                                step, _page_for(context, step), framework,
                                workspace=workspace, run_dir=run_dir,
                                variables=variables)
                        info.value.wait_for_load_state()
                        if on_step:
                            on_step(_entry(step, chosen, True, poll=poll, hint=hint))
                            on_step(_entry(upcoming, None, True))
                        i += 2
                        done += 2
                        continue
                    chosen, poll, hint = run_step_with_timing(
                        step, _page_for(context, step), framework,
                        workspace=workspace, run_dir=run_dir,
                        variables=variables)
                    if step['type'] == 'dialog' and probe and probe.get('no') == step.get('no'):
                        # 弹窗没出现就别装作成功：多半是上一步没点中，或者页面改成了自定义弹层。
                        if not probe['seen']:
                            raise ReplayError('这一步应该有弹窗，但实际没有弹出来（上一步可能没点中）')
                        _disarm_dialog(probe)
                        probe = None
                except Exception as exc:
                    _disarm_dialog(probe)
                    probe = None
                    if on_step:
                        on_step(_entry(step, None, False, str(exc),
                                       hint=getattr(exc, 'hint', None)))
                    raise ReplayError('第 %s 步（%s）失败：%s' % (step.get('no'), step.get('type'), exc),
                                      step_no=step.get('no'), step_type=step.get('type'))
                if on_step:
                    on_step(_entry(step, chosen, True, poll=poll, hint=hint))
                i += 1
                done += 1
        finally:
            browser.close()
    return done


def replay(steps, headless=True, framework=PW_FRAMEWORK, actions=None, workspace=None):
    """steps 为 RecordingSession.ir() 的结果。返回执行过的步骤数。失败抛 ReplayError。"""
    return _run(_expand(steps, actions), framework, headless, None, workspace=workspace)


def teardown_steps(teardown, after_no=0):
    """把后置处理展开成可执行的原子步骤，接在流程末尾。

    「跑一遍」必须执行后置：它常常是「退出登录」「清理测试数据」这类收尾，不做的话
    浏览器会带着登录态和脏数据跑到下一段；而且后置本身也是要验证的步骤——生成出来的
    脚本里它会执行，回放却不跑，等于两套结论。

    后置的子步骤本来就不带页面引用（动作定义 clean 过），编号接着流程往下排，
    报告里是一段连续的步骤。
    """
    if not teardown:
        return []
    action = teardown.get('action') or {}
    out = []
    for index, sub in enumerate(action.get('steps') or [], 1):
        item = dict(sub)
        item['no'] = after_no + index
        # 标记一下：调用方要把它映射成「没有对应录制步骤」。
        item['_teardown'] = True
        out.append(item)
    return out


def _expand(steps, actions):
    """动作调用先展开成子步骤再跑：_run 只认识原子操作。

    展开会按展开后的顺序重排编号，所以报告里的步号是「展开后」的。
    失败时用户看的是描述（哪一步、什么类型），编号错位不影响定位问题。
    """
    if not actions or not any(s.get('type') == 'call' for s in steps):
        return steps
    from app.services.recording import actions as actions_mod
    return actions_mod.expand(steps, actions)


def replay_checked(steps, framework=PW_FRAMEWORK, headless=True, actions=None, workspace=None):
    """回放并把每一步的结果收集成报告。

    失败不抛异常（前端需要展示「前面几步走通了、第 N 步定位失效」），
    返回 {'ok', 'done', 'total', 'steps': [...], 'error', 'failed_no'}。
    """
    steps = _expand(steps, actions)
    trace = []
    payload = {'framework': framework, 'total': len(steps), 'steps': trace}
    try:
        done = _run(steps, framework, headless, trace.append, workspace=workspace)
    except ReplayError as exc:
        payload.update({'ok': False, 'done': len(trace), 'error': str(exc),
                        'failed_no': exc.step_no, 'failed_type': exc.step_type})
        return payload
    payload.update({'ok': True, 'done': done, 'error': None, 'failed_no': None})
    return payload

