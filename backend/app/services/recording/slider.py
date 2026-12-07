"""滑块验证码求解：拼图缺口型。

只做一件事：把可拖的拼图块拖到缺口上。不碰账号密码、不碰登录接口，
也不假设站点地址 —— 容器和手柄都是运行时从页面上找出来的。

能力边界（决定了它能用在哪儿）：
- 只对**前端校验**的拼图组件有效（vue-puzzle-vcode 及同类开源组件）。
  拖对了组件自己放行，服务端不二次校验。
- 带服务端风控的（极验、腾讯验证码这类）不保证：它们还会看轨迹、设备指纹。
- 点选文字、算术题、短信验证码都不属于这里。

一次求解的步骤和顺序都是实测出来的，改之前先读注释：
找容器 → 隐藏拼图块 → 截图放大 → 问视觉模型 → 自标定比例拖动 → 轮询结果。
失败重试不是「再拖一次」：组件复位后会重新出题，缺口位置变了，所以是
「重找容器 → 重新截图 → 重新问模型」，只有识别也失败才退回上次坐标。
"""

import base64
import io
import json
import logging
import math
import random
import re
import time

import requests
from PIL import Image

from app.services import models_config
from app.services.recording import yieldpoint

logger = logging.getLogger(__name__)

# 常见拼图组件的容器类名。只用来「先试一遍」，试不到还有基于 canvas 尺寸的兜底，
# 所以这是个捷径列表，不是白名单 —— 新站点加不进来也能用。
CONTAINER_SELECTORS = (
    '.vue-puzzle-vcode',
    '[class*="puzzle-vcode"]',
    '[class*="slide-verify"]',
    '[class*="verify-slider"]',
    '[class*="captcha"]',
)

# 拖动手柄的类名。
HANDLE_SELECTORS = (
    '.range-btn',
    '[class*="range-btn"]',
    '[class*="slider-btn"]',
    '[class*="drag-btn"]',
    '[class*="verify-btn"]',
)

# 失败提示。不同组件措辞不一样，这里只收「明确表示没通过」的句子。
# 特别注意别把「拖动滑块完成验证」这类**初始提示**收进来——它一直在页面上，
# 收进来会让每次松手都立刻判失败。
FAIL_WORDS = ('验证失败', '验证不通过')
# 一步滑块的默认超时（秒）。这是**整步预算**：问模型、拖动、等判定、失败重试
# 全算在这一个数里，不是每段各给一次。用户把步骤超时设成 70，意思就是「这一步
# 最多 70 秒」，所以报错里的秒数必须和设置里的一致。
STEP_TIMEOUT = 60
# 安全策略拒答的常见说法。模型不肯答时 HTTP 是 200，正文是一句话，
# 以前被当成「没解析出坐标」，报错看起来像定位失败。
REFUSAL_WORDS = ('不能帮助', '不能提供', '无法帮助', '无法提供', '不能协助', '无法协助',
                 '不能识别', '无法识别', '抱歉', '拒绝', 'cannot help', "can't help",
                 'not able to help', 'sorry')

SCALE = 2           # 发给模型前放大倍数：小图上视觉精度不够，2 倍是实测够用的档
PROBE_PX = 24       # 标定位移比例时先走的鼠标距离
MAX_SIDE = 640      # 容器宽超过这个值多半不是验证码，直接不认


class SliderError(Exception):
    """求解失败，message 直接给用户看。"""


def _short(value, width=80):
    text = str(value or '').replace('\n', ' ')
    return text if len(text) <= width else text[:width - 1] + '…'


def _plausible(box):
    if not box:
        return False
    return (200 <= box['width'] <= MAX_SIDE and 110 <= box['height'] <= 300
            and box['width'] > box['height'])


def _canvas_boxes(page, root=None):
    """取候选画布。`root` 是用户拾取到的容器 / 画布，None 表示整页。

    拾取给的可能是外层容器（.vue-puzzle-vcode）也可能直接是 canvas，
    两种都要能落成一组候选 —— 前者取内部画布，后者把自己算进来。
    """
    els = []
    if root is not None:
        try:
            if root.evaluate('(el) => el.tagName.toLowerCase() === "canvas"'):
                els.append(root)
        except Exception:  # noqa: BLE001 - 取不到标签名就只找后代
            pass
        try:
            els.extend(root.query_selector_all('canvas'))
        except Exception:  # noqa: BLE001 - 元素在遍历中消失是常事
            pass
    else:
        try:
            els.extend(page.query_selector_all('canvas'))
        except Exception:  # noqa: BLE001
            pass
    out = []
    for el in els:
        try:
            box = el.bounding_box()
        except Exception:  # noqa: BLE001
            continue
        if box:
            out.append({'el': el, 'box': box})
    return out


def _find_handle(page, bg_box):
    """拖动手柄：优先按类名找，再按「贴着容器底部、50 见方」的几何找。

    注意是贴着**底部**而不是顶部：实测这个组件 bg 在 y=245 高 160，
    手柄在 y=425，即容器下方 20px。按「距顶部 160 以内」写过一次，全部落空。
    """
    bottom = bg_box['y'] + bg_box['height']
    for sel in HANDLE_SELECTORS:
        for el in page.query_selector_all(sel):
            try:
                box = el.bounding_box()
            except Exception:  # noqa: BLE001
                continue
            if not box:
                continue
            if not (30 <= box['width'] <= 90 and 30 <= box['height'] <= 90):
                continue
            if abs(box['x'] - bg_box['x']) < 60 and 0 <= box['y'] - bottom < 90:
                return {'el': el, 'box': box, 'selector': sel}
    return None


def _find_piece(canvases, bg_box):
    """拼图块：宽不到 100、高度接近容器、初始位置贴背景图左上角。"""
    for item in canvases:
        box = item['box']
        if box['width'] >= 100 or box['height'] < 60:
            continue
        if abs(box['x'] - bg_box['x']) < 40 and abs(box['y'] - bg_box['y']) < 24:
            return item
    return None


def find_scene(page, root=None):
    """在当前页面上找一组「背景 + 拼图块 + 手柄」。

    `root` 是用户拾取到的元素（容器或画布）。给了就只在它的范围里找，
    页面上有多个验证码时才不会认错。

    返回 None 表示这一步现在没有滑块。调用方据此给「页面上没有找到滑块」，
    而不是抛一个看不懂的 Playwright 异常。
    """
    canvases = _canvas_boxes(page, root)
    if not canvases:
        return None
    # 容器本身也可能「看着像」背景图（310×230 同样落在尺寸区间里），但它配不上手柄：
    # 手柄在它内部，而 _find_handle 找的是贴着底边外侧的那一个。
    # 所以按面积从大到小逐个试，配不上就自然落到它内部真正的画布上。
    candidates = [c for c in canvases if _plausible(c['box'])]
    for bg in sorted(candidates, key=lambda c: -(c['box']['width'] * c['box']['height'])):
        handle = _find_handle(page, bg['box'])
        if handle is None:
            continue
        return {'bg': bg, 'piece': _find_piece(canvases, bg['box']), 'handle': handle}
    return None


def _scene_by_selector(page, selector):
    """按用户指定的选择器框定范围找滑块。

    选择器可以指向外层容器（.vue-puzzle-vcode），也可以直接指向画布 ——
    拾取这两种都可能给到。真正落成场景的是容器内部那块背景画布。
    """
    try:
        els = page.query_selector_all(selector)
    except Exception as exc:  # noqa: BLE001 - 非法选择器要让用户看到原因
        raise SliderError('容器选择器无效：%s' % _short(exc, 120)) from exc
    for el in els:
        scene = find_scene(page, root=el)
        if scene:
            return scene
    return None


def _locate(page, selector):
    """先按用户指定的选择器找，找不到再全页自动识别。

    选择器失效（元素暂时不在、写错了）不该让整步直接失败：自动识别是
    更宽松的兜底，页面上只有一个验证码时它照样能找到。
    """
    scene = _scene_by_selector(page, selector) if selector else None
    return scene if scene is not None else find_scene(page)


def _set_piece_visible(piece, visible):
    if not piece:
        return
    try:
        if visible:
            piece['el'].evaluate("el => { el.style.visibility = ''; }")
        else:
            # 拼图块和缺口形状完全一样、叠在同一片区域。不藏起来，模型会把块本身
            # 当成缺口 —— 这是实测踩过最多的一个坑，六轮失败全栽在这。
            piece['el'].evaluate("el => { el.style.visibility = 'hidden'; }")
    except Exception:  # noqa: BLE001 - 藏不住就继续，最多是识别精度下降
        logger.debug('切换拼图块可见性失败', exc_info=True)


def _enlarge(png):
    img = Image.open(io.BytesIO(png)).convert('RGB')
    width, height = img.size
    img = img.resize((width * SCALE, height * SCALE), Image.LANCZOS)
    buf = io.BytesIO()
    img.save(buf, format='PNG')
    return buf.getvalue(), width, height


def _prompt(width, height):
    """问缺口位置的提示词。

    刻意不提「验证码 / 滑块 / 求解缺口」：安全策略严的模型看到这几个词会直接拒答
    （实测 gpt-6-luna 7 秒回「我不能帮助识别或求解验证码」）。换成中性的几何描述之后
    同一个模型 5 秒就给出正确坐标。
    """
    return ('这是一张界面截图的局部（已放大 %d 倍，原图 %dx%d）。'
            '图中有一个比周围亮的矩形凹槽，里面是空的、没有内容。'
            '请给出这个凹槽左边缘的 x 坐标，坐标系按这张放大后的 %dx%d 图算。'
            '只输出 JSON：{"x": 整数}'
            % (SCALE, width, height, width * SCALE, height * SCALE))


def _parse_x(text):
    match = re.search(r'\{[^{}]*"x"\s*:\s*(-?\d+)[^{}]*\}', text or '')
    if match:
        return int(match.group(1))
    match = re.search(r'"x"\s*:\s*(-?\d+)', text or '')
    return int(match.group(1)) if match else None


def ask_model(png, width, height, ref=None, stop=None, pump=None, timeout=None):
    """把截图发给视觉模型，要缺口左边缘的 x（原图坐标系）。

    返回 (x, 说明)。失败抛 SliderError。

    `timeout` 是这一步的剩余预算，空则用 STEP_TIMEOUT。

    `stop` / `pump` 透传给 yieldpoint：请求期间每 200ms 让出一次，
    这样等模型的这段时间里，界面上的收起面板 / 停止回放还能生效。
    """
    timeout = int(timeout or STEP_TIMEOUT)
    ref = ref or models_config.slider_model()
    if not ref:
        raise SliderError('没有配置滑块模型。请到录制回放页的设置里选一个能看图的模型。')
    resolved = models_config.resolve(ref)
    if resolved is None:
        raise SliderError('滑块模型 %s 不存在，请到设置里重新选择。' % ref)

    b64 = base64.b64encode(png).decode()
    body = {
        'model': resolved.model,
        # 推理模型（deepseek-v4 这类）先想再答：1200 会全花在 reasoning 上、content 变成空串
        # （实测 finish_reason=length，正文 0 字）。关掉思考后正文只要十几 token，4000 只是保险。
        'max_tokens': max(4000, int(resolved.max_tokens or 0)),
        'thinking': {'type': 'disabled'},
        'messages': [{'role': 'user', 'content': [
            {'type': 'text', 'text': _prompt(width, height)},
            {'type': 'image_url', 'image_url': {'url': 'data:image/png;base64,' + b64}},
        ]}],
    }
    url = (resolved.api_base or '').rstrip('/') + '/chat/completions'
    headers = {'Authorization': 'Bearer ' + (resolved.api_key or ''),
               'Content-Type': 'application/json'}
    try:
        resp = yieldpoint.call(lambda: requests.post(url, headers=headers, json=body,
                                                     timeout=timeout),
                               stop=stop, pump=pump, deadline=timeout + 8)
    except yieldpoint.WaitTimeout as exc:
        raise SliderError('滑块模型 %g 秒没有响应（%s）。到设置里换一个能看图的模型，或稍后再试。'
                          % (timeout, ref)) from exc
    except requests.Timeout as exc:
        raise SliderError('滑块模型 %g 秒没有响应（%s）。到设置里换一个能看图的模型，或稍后再试。'
                          % (timeout, ref)) from exc
    except requests.RequestException as exc:
        raise SliderError('调用滑块模型失败（%s）：%s' % (ref, _short(exc))) from exc
    if resp.status_code in (400, 422) and 'thinking' in body:
        # 别的兼容端点不认 thinking 参数：去掉再问一次（只会发生在第一次）。
        body.pop('thinking', None)
        try:
            resp = yieldpoint.call(lambda: requests.post(url, headers=headers, json=body,
                                                         timeout=timeout),
                                   stop=stop, pump=pump, deadline=timeout + 8)
        except Exception as exc:  # noqa: BLE001 - 重试的网络错误同样翻成可读提示
            raise SliderError('调用滑块模型失败（%s）：%s' % (ref, _short(exc))) from exc
    if resp.status_code != 200:
        raise SliderError('滑块模型返回 %d：%s' % (resp.status_code, _short(resp.text, 160)))

    payload = resp.json()
    message = (payload.get('choices') or [{}])[0].get('message') or {}
    # content 是答案，reasoning_content 是思考过程；两个都找一遍，
    # 因为模型偶尔会把 JSON 只写在思考里（content 空）。
    for field in ('content', 'reasoning_content'):
        value = _parse_x(message.get(field))
        if value is not None:
            x = value / float(SCALE)
            if x < 0 or x > width:
                raise SliderError('模型给的坐标 %s 超出图片宽度 %s，这次识别不可用。' % (x, width))
            return x, '%s · %s' % (ref, field)
    text = str(message.get('content') or '')
    # 拒答和「答了但看不懂」要分开：前者换提示词或换模型才有用，
    # 后者是这次识别不准。以前两种都报「没有返回可解析的坐标」，方向完全指错。
    if any(word in text.lower() for word in REFUSAL_WORDS):
        raise SliderError('模型拒绝做这次识别（%s）：%s。换一个模型，或改用中性说法再试。'
                          % (ref, _short(text, 80)))
    raise SliderError('模型没有返回可解析的坐标（%s）：%s' % (ref, _short(text, 120)))


def _dpr(page):
    try:
        return page.evaluate('window.devicePixelRatio')
    except Exception:  # noqa: BLE001 - 读不到只是日志缺一项
        return '?'


def _capture(page, scene):
    """截一张「只有缺口、没有拼图块」的容器图，返回 (png, clip)。

    拼图块和缺口形状完全一样、还叠在同一片区域，不藏起来模型会认错。
    """
    box = scene['bg']['box']
    clip = {'x': box['x'], 'y': box['y'], 'width': box['width'], 'height': box['height']}
    _set_piece_visible(scene['piece'], False)
    try:
        # scale='css' 不能省：默认按设备像素截，125% 缩放的屏幕上 310 宽会出成 387 宽的图，
        # 模型按这张图给的 x 又被当成 CSS 像素去拖，正好差一个缩放倍数（实测拖偏 27%）。
        png = page.screenshot(clip=clip, scale='css')
    finally:
        # 必须恢复：拖动靠组件自己移动那块 canvas，藏着的状态下拖了也看不见。
        _set_piece_visible(scene['piece'], True)
    return png, clip


def _read_gap(page, scene, model=None, stop=None, pump=None, model_timeout=None):
    """截图 + 问模型，返回 (缺口 x, 说明, 原图宽, clip)。

    单独抽出来是因为重试也要走一遍：失败后组件会重新出题，缺口位置已经变了。

    `model` 是这一步单独指定的视觉模型（`provider/model`）。空表示用设置里那个——
    有些模型偶尔不响应，用户希望能就地换一个重试。
    `model_timeout` 是这一步配的「模型超时」，透传给 ask_model。
    """
    png, clip = _capture(page, scene)
    big, width, height = _enlarge(png)
    started = time.perf_counter()
    # 容器尺寸、设备缩放和模型坐标一起记：拖偏了要能判断是「模型认错」还是
    # 「截图尺寸和页面坐标对不上」（后者在 125% 缩放的屏幕上会差一个倍数）。
    logger.info('滑块识别：容器 %s×%s dpr=%s 图 %s×%s',
                round(clip['width']), round(clip['height']),
                _dpr(page), width, height)
    x, note = ask_model(big, width, height, ref=model or None, stop=stop, pump=pump,
                        timeout=model_timeout)
    logger.info('滑块识别：模型给 x=%s（%s），耗时 %.1fs', round(x, 1), note,
                time.perf_counter() - started)
    return x, note, width, clip


def _nudge(x, width):
    """识别不出来时的兜底：在上次坐标附近挪几像素。"""
    return min(max(x + random.choice((-2, 0, 2)), 1), max(width - 1, 1))


def _wait_reset(page, timeout=4.0):
    """等上一次的失败提示消失，再去拖。

    提示还挂在页面上时，_wait_result 一读 body 就会把它当成这次的结果，
    明明拖对了也判失败。等不到就走（有些站点文案是常驻的，不该无限等）。
    """
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            body = page.inner_text('body')
        except Exception:  # noqa: BLE001 - 跳转中读不到 body，直接放行
            return
        if not any(word in body for word in FAIL_WORDS):
            return
        page.wait_for_timeout(200)


def _glide(page, from_x, from_y, to_x, to_y, steps=26):
    """带缓动和轻微抖动的移动。直线匀速是机器特征，很多组件会看这个。"""
    for i in range(1, steps + 1):
        p = i / steps
        eased = 1 - math.pow(1 - p, 2.4)
        jitter = math.sin(i * 0.9) * 0.7 if i < steps - 3 else 0
        page.mouse.move(from_x + (to_x - from_x) * eased, from_y + jitter)
        time.sleep(random.uniform(0.008, 0.017))
    page.mouse.move(to_x, to_y)


def _piece_dx(piece, start_x):
    if not piece:
        return None
    try:
        box = piece['el'].bounding_box()
    except Exception:  # noqa: BLE001
        return None
    return (box['x'] - start_x) if box else None


def _drag(page, scene, piece_offset, target):
    """拖到目标位置。返回 (鼠标总位移, 实测比例)。

    比例不能写死：不同站点的 CSS 缩放、组件实现都会让它偏离 1:1。
    先走一小段量出「鼠标走 N，拼图块走多少」，再按真实比例算剩下的距离。
    """
    handle = scene['handle']['box']
    start_x = handle['x'] + handle['width'] / 2
    start_y = handle['y'] + handle['height'] / 2
    piece_start = (scene['piece']['box']['x'] if scene['piece'] else None)

    page.mouse.move(start_x, start_y)
    page.mouse.down()
    time.sleep(random.uniform(0.1, 0.16))

    _glide(page, start_x, start_y, start_x + PROBE_PX, start_y, steps=8)
    time.sleep(0.06)
    moved = _piece_dx(scene['piece'], piece_start) if piece_start is not None else None
    if moved is not None and abs(moved) < 2:
        # 按住拖了 24px，拼图块一动没动：这不是「比例不对」，是拖动根本没被组件接收。
        # 实测有的站点把按钮设成 pointer-events:none，鼠标命中的是下层图片，
        # mousedown 到不了绑事件的那个元素。继续拖只会白等一整个预算，
        # 最后报「模型没响应」——把方向指错到模型上，所以这里立刻停。
        try:
            page.mouse.up()
        except Exception:  # noqa: BLE001 - 释放失败不影响报错
            pass
        raise SliderError(
            '按住了滑块但拼图块没有移动：这个组件的拖动按钮没有接收模拟鼠标'
            '（常见原因是按钮 pointer-events:none，事件被下层元素挡住）。'
            '这不是模型的问题——模型给的坐标是 %s。可以先手工过一次滑块再继续回放。'
            % round(target))
    ratio = 1.0
    if moved and moved > 4:
        ratio = moved / float(PROBE_PX)
        ratio = min(max(ratio, 0.5), 2.0)

    total = (target - piece_offset) / ratio
    total = max(total, PROBE_PX + 4)
    _glide(page, start_x + PROBE_PX, start_y, start_x + total, start_y, steps=24)
    time.sleep(random.uniform(0.08, 0.14))
    page.mouse.move(start_x + total, start_y)
    time.sleep(0.05)
    page.mouse.up()
    return total, ratio


def _alive(el):
    try:
        return bool(el.evaluate('el => el.isConnected'))
    except Exception:  # noqa: BLE001 - 上下文销毁说明页面已经跳走
        return False


def _wait_result(page, bg_el, timeout, should_stop=None, pump=None):
    """等组件给结论：消失=通过，出现失败字样=失败，到点还挂着=超时。

    不能用固定 sleep：校验是异步的，松手后要过一两秒才有结果；
    固定等 2.5 秒会把「校验中」当成失败（实测把 4/4 通过误判成 0/4）。
    """
    started = time.time()
    while time.time() - started < timeout:
        # 用户点停止就别再等结论了：这一轮最多 250ms 就会走到这里。
        if should_stop:
            should_stop()
        # 顺手把「收起面板」这类几十毫秒的命令做掉，别让它们排到这一步之后。
        if pump:
            pump()
        if not _alive(bg_el):
            return 'pass', round(time.time() - started, 1)
        try:
            body = page.inner_text('body')
        except Exception:  # noqa: BLE001 - 跳转中读不到 body，下一轮再读
            body = ''
        if any(word in body for word in FAIL_WORDS):
            return 'fail', round(time.time() - started, 1)
        page.wait_for_timeout(250)
    return 'timeout', round(time.time() - started, 1)


def _budget_text(budget, spent):
    """整步预算用完时的说明。

    秒数必须和用户在步骤里设的那个一致，否则又会回到「我设 70，为什么报 30」。
    括号里的分解只是这个预算花到哪了，不是三个各自独立的超时。
    """
    parts = []
    if spent.get('model', 0) >= 1:
        parts.append('问模型 %.0f 秒' % spent['model'])
    if spent.get('judge', 0) >= 1:
        parts.append('等判定 %.0f 秒' % spent['judge'])
    detail = '（%s）' % '、'.join(parts) if parts else ''
    return ('这一步 %g 秒超时%s。到步骤里把「超时」调大，或换一个更快的模型。'
            % (budget, detail))


def solve(page, config=None, on_tick=None, should_stop=None, pump=None):
    """在当前页面过滑块。返回结果字典，不抛异常（除了真没找到滑块）。

    `config` 来自步骤里的 slider 字段：
      selector  手填的容器选择器，空则自动识别
      attempts  失败后最多重试几次（默认 2，即最多拖 3 次）
      timeout   整步超时（默认 60）：问模型 + 拖动 + 等判定 + 重新识别，
                所有环节共用这一个预算。用户设 70，这一步就最多花 70 秒。

    重试会重新出题、重新识别：组件复位后缺口位置变了，拿旧坐标再拖一次没有意义。
    预算耗尽就直接收工，不会为了走完重试次数硬撑。

    `on_tick` 在每次真正拖完、等结果前调用一次，供调用方出帧——
    这个动作要几十秒量级，中间不刷新画面用户会以为卡死。
    """
    config = config or {}
    attempts = max(0, min(int(config.get('attempts') or 2), 5))
    budget = max(5, min(int(config.get('timeout') or STEP_TIMEOUT), 90))
    selector = str(config.get('selector') or '').strip()
    # 这一步指定的模型；空就是设置里那个。只在识别那一跳用得上。
    model = str(config.get('model') or '').strip()[:200]

    started = time.perf_counter()
    deadline = started + budget
    spent = {'model': 0.0, 'judge': 0.0}

    def left():
        return deadline - time.perf_counter()

    # 用户指定了选择器就以它为准：页面上有多个验证码时，「自动识别」挑最大的那个
    # 经常不是他想要的。选择器失效（元素暂时不在、写错了）才退回全局自动识别。
    scene = _locate(page, selector)
    if scene is None:
        raise SliderError('当前页面上没有找到滑块（没找到符合尺寸的 canvas 和拖动手柄）。')

    read_started = time.perf_counter()
    try:
        ai_x, model_note, width, clip = _read_gap(page, scene, model, should_stop, pump,
                                                  model_timeout=max(1, left()))
    except SliderError as exc:
        spent['model'] += time.perf_counter() - read_started
        # 预算被模型这一跳吃完了：报「这一步 90 秒超时」，而不是「模型 89 秒没响应」。
        # 后者会让人以为配置是 89，其实 89 只是扣掉定位/截图后剩下的。
        if left() <= 1:
            raise SliderError(_budget_text(budget, spent)) from exc
        raise
    spent['model'] += time.perf_counter() - read_started
    reads = [{'attempt': 1, 'x': round(ai_x, 1), 'via': 'model'}]

    last = {'verdict': 'timeout', 'wait': 0, 'ratio': 1.0, 'distance': 0, 'attempt': 0}
    for attempt in range(1, attempts + 2):
        if should_stop:
            should_stop()
        # 预算用完了就别再开下一轮：剩下的重试只会把失败时间拖得更长。
        if left() <= 0:
            raise SliderError(_budget_text(budget, spent))
        if attempt > 1:
            # 失败后组件会重新出题：缺口位置已经变了，照旧坐标再拖一次只是
            # 把同一段轨迹交给它复判，白等一个超时。
            # 所以是「重找容器 → 重新截图 → 重新问模型」，只有识别这一步也失败了
            # 才退回上次坐标（±2px），那种情况至少还有一次机会。
            page.wait_for_timeout(1200)
            _wait_reset(page)
            fresh = _locate(page, selector)
            # 重绘有个一两百毫秒的空窗：失败提示已经消失，但新画布还没插回来。
            # 这时候直接判「组件消失」会把一次正常的重试误报成失败。
            for _ in range(4):
                if fresh is not None:
                    break
                page.wait_for_timeout(300)
                fresh = _locate(page, selector)
            if fresh is None:
                raise SliderError(
                    '滑块没有通过，重试时组件已经从页面上消失了（可能被关掉或页面跳走）。'
                    '上一次识别的缺口坐标是 %s。' % round(ai_x))
            scene = fresh
            read_started = time.perf_counter()
            reread_error = None
            try:
                ai_x, model_note, width, clip = _read_gap(page, scene, model, should_stop, pump,
                                                          model_timeout=max(1, left()))
                reads.append({'attempt': attempt, 'x': round(ai_x, 1), 'via': 'model'})
            except SliderError as exc:
                reread_error = exc
            spent['model'] += time.perf_counter() - read_started
            if reread_error is not None:
                # 预算已经见底就别退回旧坐标硬拖了，直接报整步超时。
                if left() <= 1:
                    raise SliderError(_budget_text(budget, spent)) from reread_error
                ai_x = _nudge(ai_x, width)
                reads.append({'attempt': attempt, 'x': round(ai_x, 1),
                              'via': 'fallback', 'why': _short(reread_error, 60)})
                logger.warning('第 %d 次重试重新识别失败，沿用上次坐标：%s',
                               attempt, reread_error)
        bg_box = scene['bg']['box']
        clip = {'x': bg_box['x'], 'y': bg_box['y'],
                'width': bg_box['width'], 'height': bg_box['height']}
        piece_offset = (scene['piece']['box']['x'] - bg_box['x']) if scene['piece'] else 0
        distance, ratio = _drag(page, scene, piece_offset, ai_x)
        if on_tick:
            try:
                on_tick()
            except Exception:  # noqa: BLE001 - 出帧失败不该打断求解
                pass
        judge_started = time.perf_counter()
        verdict, wait = _wait_result(page, scene['bg']['el'], max(1, left()), should_stop, pump)
        spent['judge'] += time.perf_counter() - judge_started
        last = {'verdict': verdict, 'wait': wait, 'ratio': round(ratio, 4),
                'distance': round(distance), 'attempt': attempt}
        if verdict == 'pass':
            break

    result = dict(last)
    result.update({
        'ok': last['verdict'] == 'pass',
        'ai_x': round(ai_x, 1),
        'model': model_note,
        'elapsed': round(time.perf_counter() - started, 1),
        'container': '%s × %s' % (round(clip['width']), round(clip['height'])),
        # 每一次尝试用的是哪个坐标、是模型给的还是兜底挪的。
        # 回放报告和排障都靠它区分「模型这次认错了」和「拖动没被接收」。
        'reads': reads,
    })
    if not result['ok']:
        result['error'] = {
            'fail': '拖到了位置但组件判定不对（缺口坐标 %s，实测比例 %s）。'
                    % (result['ai_x'], result['ratio']),
            'timeout': '这一步 %s 秒的超时用完了，组件还没给结论（拖完等了 %s 秒）。'
                       % (budget, last['wait']),
        }.get(last['verdict'], '滑块没有通过。')
    return result


def describe(result):
    """给回放明细用的一句话。"""
    if result.get('ok'):
        how = '第 %d 次' % result.get('attempt', 1)
        if result.get('attempt', 1) > 1:
            reads = result.get('reads') or []
            via = reads[-1].get('via') if reads else 'model'
            how += '·重新识别' if via == 'model' else '·沿用坐标'
        return '滑块已通过（%s，缺口 %s，拖动 %s px，%.1fs）' % (
            how, result.get('ai_x'), result.get('distance'), result.get('elapsed', 0))
    return '滑块未通过：%s' % (result.get('error') or '原因不明')
