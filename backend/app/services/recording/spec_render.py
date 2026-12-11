"""把录制步骤渲染成一份可以真的跑起来的 Playwright spec。

**它只服务一件事**：给 AI 自愈提供一个「和回放等价」的现场。

为什么不能直接拿录制步骤去跑官方 healer：官方 healer 的入口是 `test_run`，
它需要一个 Playwright 项目；而回放是 Python 直接驱动浏览器、按步骤 JSON 解释执行的，
磁盘上根本没有 spec。没有 spec，healer 连第一步都过不去。

所以这里做一次投影：把 steps 翻译成 spec。**必须和 `replay._run_step` 一一对应**——
渲染出来的用例点错了元素，healer 修的就是一个不存在的问题，
结论再漂亮也是错的。定位一律走 `locators.render_pw` / `render_chain`，
和回放、计数、预览共用同一份 spec，不另写一套字符串拼接。

已知边界：
- iframe 内的步骤暂不投影（`frameLocator` 需要原始选择器，录制里只有 url/name）。
- `dialog` 简化为统一 accept，按消息内容分流的情况会失真。
这两类会在文件头写进注释，让 healer 和用户都能看到「这份投影不完整」。
"""

import json

from app.services.recording.locators import render_chain, render_pw

# 断言意图 → Playwright 断言方法。没列进来的意图说明投影不了，直接写 todo 注释，
# 不要瞎猜一个断言塞进去——那会让 healer 以为这里本来就该这么验。
_ASSERT_METHOD = {
    'visible': 'toBeVisible',
    'hidden': 'toBeHidden',
    'enabled': 'toBeEnabled',
    'text_contains': 'toContainText',
    'text_equals': 'toHaveText',
    'value_equals': 'toHaveValue',
}

_VALUE_ASSERTS = ('text_contains', 'text_equals', 'value_equals')


def js(value):
    """渲染成 JS 字面量。中文保留原样，引号用双引号并转义。"""
    if isinstance(value, bool):
        return 'true' if value else 'false'
    if isinstance(value, (int, float)):
        return json.dumps(value)
    if value is None:
        return 'null'
    return json.dumps(str(value), ensure_ascii=False)


def locator_expr(target):
    """target → `page.getByRole(...)` 这样的表达式。拿不到就返回 None。"""
    if not target:
        return None
    primary = target.get('primary') or {}
    spec = primary.get('spec') or {}
    chain = spec.get('chain')
    if chain:
        rendered = render_chain(chain)
        return 'page.' + rendered if rendered else None
    method = spec.get('method')
    if method:
        rendered = render_pw(method, spec.get('args') or [], spec.get('kwargs') or {})
        if rendered:
            return 'page.' + rendered
    # 旧的录制数据里 primary 可能只有 desc 没有 spec：那就退到第一条能渲染的候选，
    # 而不是整步放弃——放弃会让后面的步骤全部错位到另一个页面状态上。
    for item in target.get('candidates') or []:
        item_spec = (item or {}).get('spec') or {}
        method = item_spec.get('method')
        if not method:
            continue
        rendered = render_pw(method, item_spec.get('args') or [], item_spec.get('kwargs') or {})
        if rendered:
            return 'page.' + rendered
    return None


def _timeout_ms(step):
    intent = step.get('intent') or {}
    seconds = intent.get('timeout')
    if seconds:
        try:
            return int(float(seconds) * 1000)
        except (TypeError, ValueError):
            return None
    return None


def _assert_line(step):
    intent = step.get('intent') or {}
    kind = intent.get('type')
    value = intent.get('value')
    timeout = _timeout_ms(step)
    opts = ' { timeout: %d }' % timeout if timeout else ''

    if kind == 'values_match':
        # 放在 target 解析之前：右值可能是另一个变量，那种情况下没有元素。
        return _values_match_lines(step, intent, timeout)
    if kind == 'page_ready':
        state = intent.get('state') or 'load'
        return ["  await page.waitForLoadState('%s')" % state]
    if kind == 'url_contains':
        return ['  await expect(page).toHaveURL(new RegExp(%s))' % js(value)]
    if kind == 'page_text_contains':
        return ['  await expect(page.locator(%s)).toContainText(%s%s)'
                % (js('body'), js(value), opts)]
    if kind == 'page_text_not_contains':
        return ['  await expect(page.locator(%s)).not.toContainText(%s%s)'
                % (js('body'), js(value), opts)]
    if kind == 'absent':
        # 元素不存在：toHaveCount(0) 会轮询到匹配数归零，比 not.toBeVisible 明确
        # （后者对「从未出现过」和「存在但隐藏」一视同仁）。
        expr = locator_expr(step.get('target'))
        if not expr:
            return ['  // 无法投影的断言（没有可用定位）：absent']
        return ['  await expect(%s).toHaveCount(0%s)' % (expr, opts)]
    if kind == 'sleep':
        return ['  await page.waitForTimeout(%d)' % int(float(intent.get('seconds') or 0) * 1000)]

    expr = locator_expr(step.get('target'))
    if not expr:
        return ['  // 无法投影的断言（没有可用定位）：%s' % (kind or '未知')]
    method = _ASSERT_METHOD.get(kind)
    if not method:
        return ['  // 无法投影的断言意图：%s' % (kind or '未知')]
    if kind in _VALUE_ASSERTS:
        return ['  await expect(%s).%s(%s%s)' % (expr, method, js(value), opts)]
    return ['  await expect(%s).%s(%s)' % (expr, method, opts)]


def _read_call(step, expr):
    """读元素时用哪个方法：输入类控件读 value，其余读文本。和回放同一个口径。"""
    tag = ((step.get('target') or {}).get('snap') or {}).get('tag') or ''
    return 'inputValue()' if tag in ('input', 'textarea', 'select') else 'innerText()'


def _capture_lines(step, unsupported):
    """提取变量投影：读出来 → 按规则取 → 存成 const。

    数字个数不够就抛错，和回放一样不凑数。投影要是静默取到第一个数，
    自愈 agent 会拿着一个错的基准去比对，报出来的失败就指向别处了。
    """
    conf = step.get('capture') or {}
    var = (conf.get('var') or '').strip()
    expr = locator_expr(step.get('target'))
    if not var or not expr:
        unsupported.append('第 %s 步是提取变量，但缺少变量名或可用定位' % step.get('no'))
        return ['  // 提取变量缺少变量名或定位：%s' % step.get('no')]
    call = _read_call(step, expr)
    mode = conf.get('mode') or 'number'
    nth = int(conf.get('nth') or 1)
    if mode == 'text':
        return ['  const %s = (await %s.%s).trim()' % (var, expr, call)]
    return [
        '  const %s_raw = (await %s.%s).trim()' % (var, expr, call),
        '  const %s_nums = __acNums(%s_raw)' % (var, var),
        '  if (%s_nums.length < %d) throw new Error(`取值 %s：这段文字里只有 ${%s_nums.length} 个数字，取不到第 %d 个`)'
        % (var, nth, var, var, nth),
        '  const %s = %s_nums[%d]' % (var, var, nth - 1),
    ]


def _values_match_lines(step, intent, timeout):
    """两值比较投影。右值是元素时用 expect.poll：统计数字是异步刷新的，
    只读一次会把「还没刷完」误判成「不相等」。"""
    left = (intent.get('left_var') or '').strip()
    op = intent.get('op') or 'equal'
    compare = intent.get('compare') or 'auto'
    cmp = '===' if op == 'equal' else '!=='
    op_text = '相等' if op == 'equal' else '不相等'
    poll_opts = ', { timeout: %d }' % timeout if timeout else ''

    def wrap(name):
        return 'String(%s).trim()' % name if compare == 'text' else '__acNum(%s)' % name

    right_var = (intent.get('right_var') or '').strip()
    if right_var:
        # 直接写「反向条件成立就抛」，比 if(!(a !== b)) 好读，也不容易看反。
        bad = '===' if op == 'not_equal' else '!=='
        return ['  if (%s %s %s) throw new Error(`要求两边%s，实际 %s = ${%s}，%s = ${%s}`)'
                % (wrap(left), bad, wrap(right_var), op_text, left, left, right_var, right_var)]
    # 手写常量：用户明确要求拿一个固定值去比（「不等于 0」），不是从页面抄来的数字，
    # 所以「别写死录制那天的数字」那条规则不适用。用字符串拼接而不是模板字面量，
    # 免得常量里出现反引号或 ${ 把生成的脚本弄坏。
    right_const = intent.get('right_const')
    if right_const is not None:
        lit = js(right_const)
        bad = '===' if op == 'not_equal' else '!=='
        return ['  if (%s %s %s) throw new Error("要求两边%s，实际 %s = " + %s + "，常量 = " + %s)'
                % (wrap(left), bad, wrap(lit), op_text, left, left, lit)]
    expr = locator_expr(step.get('target'))
    if not expr:
        return ['  // 两值比较缺少右边元素：%s' % step.get('no')]
    raw = '(await %s.%s).trim()' % (expr, _read_call(step, expr))
    probe = raw if compare == 'text' else '__acNum(%s)' % raw
    want = ('String(%s).trim()' % left) if compare == 'text' else '__acNum(%s)' % left
    return ['  await expect.poll(async () => %s %s %s%s).toBe(true)'
            % (probe, cmp, want, poll_opts)]


def _request_lines(step, unsupported):
    """接口步骤投影成 page.request 调用。

    必须和 replay._do_request 等价：同样的 URL 补全、同样的 Content-Type 默认值、
    同样的校验口径。投影里的请求和回放发的不是同一条，healer 就会去修一个
    根本不存在的失败。

    响应体只能读一次：先 `text()`，要 JSON 再从那段文本 parse。既 json() 又 text()
    在 Playwright 里第二次会抛 Response body is unavailable。
    """
    conf = step.get('request') or {}
    no = step.get('no') or 0
    method = (conf.get('method') or 'GET').lower()
    url = str(conf.get('url') or '')
    target = js(url) if url.lower().startswith(('http://', 'https://')) \
        else 'new URL(%s, page.url()).toString()' % js(url)

    headers = dict(conf.get('headers') or {})
    body_type = conf.get('body_type') or 'none'
    has_ctype = any(k.lower() == 'content-type' for k in headers)
    if body_type == 'json' and not has_ctype:
        headers['Content-Type'] = 'application/json'
    elif body_type == 'form' and not has_ctype:
        headers['Content-Type'] = 'application/x-www-form-urlencoded'

    opts = []
    if headers:
        opts.append('headers: { %s }' % ', '.join('%s: %s' % (js(k), js(v))
                                                  for k, v in headers.items()))
    body = conf.get('body') or ''
    if body_type in ('json', 'form', 'text') and body:
        opts.append('data: %s' % js(body))
    opts.append('timeout: %d' % int(float(conf.get('timeout') or 15) * 1000))

    resp = '__acResp%s' % no
    text = '__acText%s' % no
    data = '__acBody%s' % no
    lines = [
        '  const %s = await page.request.%s(%s, { %s })'
        % (resp, method, target, ', '.join(opts)),
        '  const %s = await %s.text()' % (text, resp),
    ]
    checks = step.get('checks') or []
    captures = step.get('captures') or []
    need_json = any((c.get('kind') == 'json') for c in checks) or bool(captures)
    if need_json:
        lines.append('  let %s = null' % data)
        lines.append('  try { %s = JSON.parse(%s) } catch (e) { %s = null }'
                     % (data, text, data))

    for index, check in enumerate(checks):
        kind = check.get('kind')
        op = check.get('op') or 'eq'
        want = check.get('value')
        if kind == 'status':
            bad = '%s.status() !== %s' % (resp, want) if op == 'eq' \
                else '%s.status() === %s' % (resp, want)
            lines.append('  if (%s) throw new Error("第 %s 步接口状态码不符：期望%s %s，实际 " '
                         '+ %s.status())' % (bad, no, '不等于' if op == 'ne' else '', want, resp))
            continue
        if kind == 'json':
            path = check.get('path') or ''
            value = '__acV%s_%s' % (no, index)
            lines.append('  const %s = __acPick(%s, %s)'
                         % (value, data, js(path)))
            if op == 'exists':
                lines.append('  if (%s === undefined) throw new Error("第 %s 步响应里没有 %s")'
                             % (value, no, path))
            elif op in ('eq', 'ne'):
                bad = '!==' if op == 'eq' else '==='
                lines.append('  if (%s === undefined || String(%s) %s %s) '
                             'throw new Error("第 %s 步 %s" + %s + %s + "，实际 " + String(%s))'
                             % (value, value, bad, js(want), no, path,
                                js(' 应为 ' if op == 'eq' else ' 不应为 '),
                                js(str(want)), value))
            elif op == 'contains':
                lines.append('  if (%s === undefined || String(%s).indexOf(%s) < 0) '
                             'throw new Error("第 %s 步 %s" + %s + %s)'
                             % (value, value, js(want), no, path,
                                js(' 不含 '), js(str(want))))
            else:
                sign = '>' if op == 'gt' else '<'
                lines.append('  if (%s === undefined || !(Number(%s) %s %s)) '
                             'throw new Error("第 %s 步 %s" + %s + %s + "，实际 " + String(%s))'
                             % (value, value, sign, js(want), no, path,
                                js(' 应大于 ' if op == 'gt' else ' 应小于 '),
                                js(str(want)), value))
            continue
        if kind == 'text':
            bad = 'indexOf(%s) < 0' % js(want) if op == 'contains' \
                else 'indexOf(%s) >= 0' % js(want)
            lines.append('  if (%s.%s) throw new Error("第 %s 步响应文本" + %s + %s)'
                         % (text, bad, no, js(' 含 ' if op == 'contains' else ' 不该含 '),
                            js(str(want))))

    for item in captures:
        var = item.get('var') or ''
        path = item.get('path') or ''
        value = '__acC%s_%s' % (no, var)
        lines.append('  const %s = __acPick(%s, %s)' % (value, data, js(path)))
        lines.append('  if (%s === undefined) throw new Error("第 %s 步响应里没有 %s，取不到变量 %s")'
                     % (value, no, path, var))
        lines.append('  const %s = String(%s)' % (var, value))
    return lines


def _step_lines(step, unsupported):
    kind = step.get('type')
    value = step.get('value')

    if kind == 'capture':
        return _capture_lines(step, unsupported)
    if kind == 'request':
        return _request_lines(step, unsupported)
    if kind == 'goto':
        return ['  await page.goto(%s, { waitUntil: \'domcontentloaded\' })' % js(step.get('url'))]
    if kind == 'reload':
        return ['  await page.reload({ waitUntil: \'domcontentloaded\' })']
    if kind == 'close':
        return ['  await page.close()']
    if kind == 'sleep':
        intent = step.get('intent') or {}
        return ['  await page.waitForTimeout(%d)' % int(float(intent.get('seconds') or 0) * 1000)]
    if kind == 'dialog':
        # 统一 accept：具体是 accept 还是 dismiss 由开头注册的处理器决定，
        # 这里只需要把事件循环转一下，让弹窗回调落地。
        return ['  await page.waitForTimeout(200)']
    if kind == 'new_page':
        unsupported.append('第 %s 步是「新开标签页」，投影不支持多标签页' % step.get('no'))
        return ['  // 新开标签页：投影不支持']
    if kind == 'slider':
        # 投影不执行滑块：它要调视觉模型，沙箱里没有那份配置。写成空操作而不是
        # 写一个不存在的 solveSlider 调用——后者会让 healer 去「修」一个假报错。
        unsupported.append('第 %s 步是滑块验证，投影只占位不执行（需要视觉模型）' % step.get('no'))
        return ['  // 滑块验证：投影不执行，回放时由视觉求解器完成']
    if kind == 'captcha':
        # 同理不投影：沙箱里没有视觉模型的配置，写一个不存在的 solveCaptcha
        # 只会让 healer 去「修」一个假报错。
        unsupported.append('第 %s 步是验证码识别，投影只占位不执行（需要视觉模型）' % step.get('no'))
        return ['  // 验证码识别：投影不执行，回放时由视觉求解器完成']
    if kind in ('assert', 'wait'):
        return _assert_line(step)

    expr = locator_expr(step.get('target'))
    if not expr:
        unsupported.append('第 %s 步（%s）没有可用定位' % (step.get('no'), kind))
        return ['  // 第 %s 步（%s）没有可用定位，跳过' % (step.get('no'), kind)]

    if kind == 'click':
        return ['  await %s.click()' % expr]
    if kind == 'fill':
        return ['  await %s.fill(%s)' % (expr, js(value or ''))]
    if kind == 'select':
        return ['  await %s.selectOption(%s)' % (expr, js(value))]
    if kind == 'press':
        return ['  await %s.press(%s)' % (expr, js(value))]
    unsupported.append('第 %s 步类型 %s 不能投影' % (step.get('no'), kind))
    return ['  // 不支持的步骤类型：%s' % kind]


def render(steps, title='AutoCase 录制回放', upto=None):
    """把步骤渲染成一份 spec。

    `upto` 是「渲染到第几步为止」（0 基下标，含）。自愈时只渲染到失败那一步：
    后面的步骤依赖失败之后的状态，硬塞进去只会制造一批二次失败，把真正的错误淹掉。

    返回 `{'code': str, 'unsupported': [str], 'errors': [str]}`。
    errors 是投影本身的硬伤（比如一条定位都拿不到），调用方据此决定要不要放弃自愈。
    """
    steps = list(steps or [])
    if upto is not None:
        steps = steps[:upto + 1]

    body = []
    unsupported = []
    uses_capture = any(s.get('type') == 'capture' for s in steps)
    uses_match = any(((s.get('intent') or {}).get('type') == 'values_match') for s in steps)
    uses_request = any(s.get('type') == 'request' for s in steps)
    for step in steps:
        body.extend(_step_lines(step, unsupported))

    dialog_accepts = any((s.get('type') == 'dialog'
                          and (s.get('value') or 'accept') == 'accept') for s in steps)
    dialog_dismiss = any((s.get('type') == 'dialog'
                          and (s.get('value') or '') == 'dismiss') for s in steps)

    head = [
        '// 由 AutoCase 自动生成：录制步骤的可执行投影，仅供 AI 自愈验证使用。',
        '// 和回放共用同一份定位规格；改这里的定位等于改回放行为，请同步。',
        'import { test, expect } from \'@playwright/test\'',
        '',
    ]
    # 数字切分和归一化必须和 values.extract_numbers / to_number 完全一致（回放与
    # 「验证当前页面」都走那一份），否则投影会把「1,234 vs 1234」判成不等，
    # 自愈 agent 就会去修一个其实没坏的地方。
    if uses_capture or uses_match:
        head.extend([
            '// 与回放同一套数字规则：千分位先匹配，避免 1,234 被拆成两个数。',
            'const __acNums = (s: string) => String(s).match(/[0-9]{1,3}(?:,[0-9]{3})+(?:[.][0-9]+)?|[0-9]+(?:[.][0-9]+)?/g) || []',
            "const __acNum = (s: string) => { const v = Number(String(s).replace(/,/g, '').trim()); return Number.isFinite(v) ? v : String(s).trim() }",
            '',
        ])
    if uses_request:
        head.extend([
            '// 接口取值路径：与 ir.read_json_path 同一套规则（点分字段 + [n] 下标）。',
            'const __acPick = (obj: any, path: string): any => path.split(".").reduce((cur: any, key: string) => {',
            '  if (cur == null) return undefined',
            '  const m = key.match(/^(.*?)\\[(\\d+)\\]$/)',
            '  if (!m) return cur[key]',
            '  const arr = m[1] ? cur[m[1]] : cur',
            '  return Array.isArray(arr) ? arr[Number(m[2])] : undefined',
            '}, obj)',
            '',
        ])
    head.append('test(%s, async ({ page }) => {' % js(title))
    if dialog_accepts or dialog_dismiss:
        action = 'dismiss' if dialog_dismiss and not dialog_accepts else 'accept'
        head.append("  page.on('dialog', (dialog) => dialog.%s())" % action)

    tail = ['})', '']
    code = '\n'.join(head + body + tail)
    return {'code': code, 'unsupported': unsupported, 'errors': []}
