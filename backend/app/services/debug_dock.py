# -*- coding: utf-8 -*-
"""调试拼接：被测浏览器摆左边，调试栏贴右边，两块严丝合缝铺满工作区。

为什么只能平铺、不能「嵌进去」：被测页面是 Selenium 另起的 Chromium 进程，调试栏是
本项目的前端页面，两者是不同的顶层窗口。跨进程 SetParent 把 A 塞进 B 的客户区，焦点、
缩放、DPI、输入法全乱，Chromium 自己也会把渲染尺寸改回去。所以「拼接」在 Win32 里
就是两个窗口摆齐，界面上看起来是一整块。

真正的难点不是第一次摆位，而是**脚本自己会把窗口撑满**：被测项目的登录前置里就有
`Maximize Browser Window`，跑到那一步窗口会瞬间铺满整块屏，把拼接冲掉。所以 dock 是
幂等操作——前端在轮询里反复调，谁把它撑大就再按回去。这也是「用了全屏所以拼接失效」
的准确答案：不是拼接失效，是摆位被脚本覆盖了，得守着。

认窗口靠进程树，不靠标题：被测系统的标题随项目变，类名（Chrome_WidgetWin_1）又和桌面
上别的 Chromium 一样。从 robot 的 pid 往下找 chrome.exe，才不会错抓用户自己开的浏览器。
"""
import logging
import os

from app.services.recording import runner, winwindows

logger = logging.getLogger(__name__)

# 浏览器占的比例。再大调试栏排不开步骤树，再小被测页面会触发响应式断点、
# 和真实执行时的布局不一致——这个比例是折中，前端可以传自己的偏好。
DEFAULT_RATIO = 0.62
MIN_RATIO = 0.45
MAX_RATIO = 0.78
# 右栏的下限：低于这个宽度，调试页的步骤列表和代码区会挤成一条。
PANEL_MIN_W = 420
# 判定「已经在目标位置」的容差（物理像素）。摆过就不再动，免得每秒一次 SetWindowPos
# 跟用户手动拖窗口打架。
TOLERANCE = 8
# 收起后留在屏幕上的竖轨宽度（CSS 像素）。调试栏窗口本身宽度不变，只把左边界推到
# 屏幕右缘外——留在屏上的是窗口**最左边**这一条，所以前端要把内容画在左侧。
HANDLE = 44

BROWSER_EXES = ('chrome.exe', 'msedge.exe', 'chromium.exe')
PANEL_TITLE = 'AutoCase 调试栏'


def _clamp(value, low, high):
    return max(low, min(high, value))


def _run_key(run_id):
    return str(run_id or '')[:8]


def panel_hwnd(run_id):
    """调试栏窗口。前端把标题改成 `AutoCase 调试栏 <run 前 8 位>`，这里按它找。"""
    key = _run_key(run_id)
    if not key:
        return 0
    found = winwindows.find_by_title('%s %s' % (PANEL_TITLE, key), min_width=200, min_height=120)
    return found[0] if found else 0


def browser_hwnd(run_id):
    """被测浏览器窗口：robot 子孙进程里面积最大的那个 Chromium 窗口。

    拿不到 robot 的 pid 时退回本进程：调试进程本来就是后端起的，被测浏览器一定在
    「后端 -> robot -> chromedriver -> chrome」这条链上。少这一层兜底的话，进程刚
    启动、RunHandle 还没 attach 的那几百毫秒里 dock 会一直报「找不到浏览器」。
    """
    pid = runner.debug_pid(run_id) or os.getpid()
    best, best_area = 0, 0
    for child in winwindows.descendant_pids(pid, names=BROWSER_EXES):
        for hwnd in winwindows.find_windows(child, min_width=200, min_height=120):
            rect = winwindows.window_rect(hwnd)
            if not rect:
                continue
            area = rect[2] * rect[3]
            if area > best_area:
                best, best_area = hwnd, area
    return best


def _already(hwnd, target):
    rect = winwindows.visible_rect(hwnd)
    if not rect:
        return False
    return all(abs(rect[i] - target[i]) <= TOLERANCE for i in range(4))


def dock(run_id, ratio=None, collapsed=False, force_raise=False):
    """把两块窗口摆好。可反复调用：已经摆正就什么都不做。

    `collapsed` 是「收成右缘一条竖轨」：浏览器吃满整块工作区，调试栏窗口整体推到屏幕
    外、只留最左边 44px。这样宽度全还给被测页面（单步时要看的就是它），要改代码或看
    失败原因时再展开。

    返回里 `found` 指被测浏览器是否找到，`panel` 指调试栏是否找到——两个分开报，
    前端才能说清「浏览器缩了但调试栏没跟过来」这种半截状态。
    """
    if not winwindows.available():
        return {'supported': False, 'found': False, 'panel': False}

    hwnd = browser_hwnd(run_id)
    if not hwnd:
        return {'supported': True, 'found': False, 'panel': bool(panel_hwnd(run_id)),
                'reason': '找不到被测浏览器窗口', 'pid': runner.debug_pid(run_id)}

    area = winwindows.work_area(hwnd)
    if not area:
        return {'supported': True, 'found': False, 'panel': False, 'reason': '取不到工作区'}
    ax, ay, aw, ah = area

    try:
        ratio = float(ratio) if ratio is not None else DEFAULT_RATIO
    except (TypeError, ValueError):
        ratio = DEFAULT_RATIO
    ratio = _clamp(ratio, MIN_RATIO, MAX_RATIO)
    left_w = int(round(aw * ratio))
    # 右栏太窄就把接缝往左推，别让调试页挤成一团。
    left_w = min(left_w, max(int(aw * MIN_RATIO), aw - PANEL_MIN_W))
    right_w = aw - left_w

    if collapsed:
        # 浏览器吃满，只给竖轨留一条。竖轨是 CSS 像素，换成物理像素再扣。
        scale = winwindows.scale(hwnd) or 1.0
        handle = int(round(HANDLE * scale))
        left_target = (ax, ay, aw - handle, ah)
        # 面板宽度不变（展开时还是 973），只把左边界推到屏幕外：留在屏上的是它最左边一条。
        panel_target = (ax + aw - handle, ay, right_w, ah)
    else:
        left_target = (ax, ay, left_w, ah)
        panel_target = (ax + left_w, ay, right_w, ah)

    browser_moved = False
    if not _already(hwnd, left_target):
        # 最大化状态下 SetWindowPos 改尺寸不生效，必须先还原。
        winwindows.prepare(hwnd)
        winwindows.move_visible(hwnd, *left_target)
        browser_moved = True

    panel = panel_hwnd(run_id)
    panel_moved = False
    if panel and not _already(panel, panel_target):
        winwindows.prepare(panel)
        winwindows.move_visible(panel, *panel_target)
        panel_moved = True

    # 初次拼接（或脚本 Maximize 后重新摆位）必须把两块窗口提上来：
    # 被测浏览器先激活拿焦点，再把调试栏提到它上面但不抢焦点。
    # 已经摆正的轮询不重复激活，避免每 1.5 秒把焦点从用户手里抢走。
    if force_raise or browser_moved or panel_moved:
        winwindows.activate(hwnd)
        if panel:
            winwindows.bring_to_top(panel)

    return {'supported': True, 'found': True, 'panel': bool(panel),
            'collapsed': bool(collapsed), 'left': left_w, 'right': right_w,
            'area': list(area),
            'ratio': round(left_w / float(aw), 3) if aw else ratio}


def undock(run_id):
    """退出拼接：被测浏览器放回最大化，调试栏窗口由前端自己关。

    浏览器是被测项目自己拉起来的，脚本里也会最大化它——把它还原成最大化，
    比留在半屏更像「本来该有的样子」。
    """
    if not winwindows.available():
        return {'supported': False, 'found': False}
    hwnd = browser_hwnd(run_id)
    if not hwnd:
        return {'supported': True, 'found': False}
    try:
        winwindows.show_maximized(hwnd)
        return {'supported': True, 'found': True}
    except Exception:  # noqa: BLE001 - 退出拼接失败不该拦住收尾
        logger.exception('调试拼接还原失败')
        return {'supported': True, 'found': False}
