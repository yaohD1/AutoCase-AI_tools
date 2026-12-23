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

# 浏览器占的比例。前端可以拖动分割线改变它，这里只保留一个默认值和
# 极端边界：再大右栏没有可用空间，再小被测页面会触发响应式断点。
DEFAULT_RATIO = 0.62
MIN_RATIO = 0.35
MAX_RATIO = 0.85
# 右栏的下限（CSS 像素）。Chromium 的 --app 窗口还有自己的最小宽度（实测约
# 514 CSS），所以这里留 520，并按显示器缩放折成物理像素，避免把面板撑出屏幕。
PANEL_MIN_W = 520
# 被测页面也要留出可操作宽度，不能为了放大调试栏把浏览器压成一条缝。
BROWSER_MIN_W = 320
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


def _split_widths(area_w, ratio, panel_min_w=PANEL_MIN_W, browser_min_w=BROWSER_MIN_W):
    """按比例算出左右宽度，并把两边的最小可用宽度算进去。

    返回值里的 min_ratio/max_ratio 是这一块屏幕实际能拖到的范围，前端拖动时
    用它做边界，避免拖到一半被后端悄悄截断。
    """
    area_w = max(1, int(area_w))
    panel_min_w = max(1, int(panel_min_w))
    browser_min_w = max(1, int(browser_min_w))
    try:
        ratio = float(ratio) if ratio is not None else DEFAULT_RATIO
    except (TypeError, ValueError):
        ratio = DEFAULT_RATIO
    ratio = _clamp(ratio, MIN_RATIO, MAX_RATIO)

    desired = int(round(area_w * ratio))
    min_left = max(1, min(area_w - 1, max(int(round(area_w * MIN_RATIO)), browser_min_w)))
    max_left = max(min_left, min(area_w - 1,
                                  min(int(round(area_w * MAX_RATIO)),
                                      area_w - panel_min_w)))
    left_w = max(min_left, min(max_left, desired))
    return left_w, area_w - left_w, min_left / float(area_w), max_left / float(area_w)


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

    `force_raise` 只在用户主动唤起时传 True（激活并提到前台一次）；守护轮询不传，
    只静默摆位，不抢焦点。
    """
    if not winwindows.available():
        return {'supported': False, 'found': False, 'panel': False}

    hwnd = browser_hwnd(run_id)
    if not hwnd:
        return {'supported': True, 'found': False, 'panel': bool(panel_hwnd(run_id)),
                'reason': '找不到被测浏览器窗口', 'pid': runner.debug_pid(run_id)}

    panel = panel_hwnd(run_id)

    # 用户把窗口最小化时别去碰它：守护里的 prepare() 会把窗口还原，等于替用户
    # 把窗口弹回来。等用户自己还原（或主动点「拼接」）之后下一拍再摆。
    if not force_raise and winwindows.is_minimized(hwnd):
        return {'supported': True, 'found': True, 'panel': bool(panel),
                'minimized': True, 'collapsed': bool(collapsed)}

    area = winwindows.work_area(hwnd)
    if not area:
        return {'supported': True, 'found': False, 'panel': False, 'reason': '取不到工作区'}
    ax, ay, aw, ah = area
    scale = winwindows.scale(hwnd) or 1.0

    left_w, right_w, min_ratio, max_ratio = _split_widths(
        aw, ratio,
        panel_min_w=int(round(PANEL_MIN_W * scale)),
        browser_min_w=int(round(BROWSER_MIN_W * scale)))
    ratio = left_w / float(aw)

    if collapsed:
        # 浏览器吃满，只给竖轨留一条。竖轨是 CSS 像素，换成物理像素再扣。
        handle = int(round(HANDLE * scale))
        left_target = (ax, ay, aw - handle, ah)
        # 面板宽度不变（展开时还是 973），只把左边界推到屏幕外：留在屏上的是它最左边一条。
        panel_target = (ax + aw - handle, ay, right_w, ah)
    else:
        left_target = (ax, ay, left_w, ah)
        panel_target = (ax + left_w, ay, right_w, ah)

    if not _already(hwnd, left_target):
        # 最大化状态下 SetWindowPos 改尺寸不生效，必须先还原。
        # 守护轮询（force_raise=False）用不激活的还原：脚本 Maximize Browser Window
        # 把窗口撑满后，这里只把它摆回设定比例，不能把前台从用户手里抢走。
        winwindows.prepare(hwnd, activate=force_raise)
        winwindows.move_visible(hwnd, *left_target)

    if panel and not _already(panel, panel_target) \
            and (force_raise or not winwindows.is_minimized(panel)):
        winwindows.prepare(panel, activate=force_raise)
        winwindows.move_visible(panel, *panel_target)

    # 只有用户主动唤起（点调试执行后的首次拼接、点「拼接」、重新开始）才激活窗口：
    # 被测浏览器先拿焦点，再把调试栏提到它上面但不抢焦点。
    # 之后守护轮询（脚本 Maximize、状态切换、用户拖窗口）只做静默摆位——
    # move_visible 本来就是 SWP_NOZORDER|SWP_NOACTIVATE，这里绝不能再 activate，
    # 否则用户切到别的应用后，1.5 秒内窗口就会自己窜回前台。
    if force_raise:
        winwindows.activate(hwnd)
        if panel:
            winwindows.bring_to_top(panel)

    return {'supported': True, 'found': True, 'panel': bool(panel),
            'collapsed': bool(collapsed), 'left': left_w, 'right': right_w,
            'area': list(area),
            'ratio': round(ratio, 3),
            'min_ratio': round(min_ratio, 3),
            'max_ratio': round(max_ratio, 3)}


def undock(run_id):
    """退出拼接：被测浏览器放回最大化，调试栏窗口由前端自己关。

    浏览器是被测项目自己拉起来的，脚本里也会最大化它——把它还原成最大化，
    比留在半屏更像「本来该有的样子」。

    注意：`ShowWindow(SW_MAXIMIZE)` 会顺带激活窗口（实测会把前台抢回来）。
    自动收尾（跑完 / 停止 / 超时）时用户可能已经切到别的应用，所以只有浏览器
    本来就在前台才走最大化；在后台时只静默铺满工作区（SetWindowPos 不激活）。
    """
    if not winwindows.available():
        return {'supported': False, 'found': False}
    hwnd = browser_hwnd(run_id)
    if not hwnd:
        return {'supported': True, 'found': False}
    try:
        if winwindows.is_foreground(hwnd):
            winwindows.show_maximized(hwnd)
        else:
            area = winwindows.work_area(hwnd)
            if area:
                winwindows.prepare(hwnd, activate=False)
                winwindows.move_visible(hwnd, *area)
        return {'supported': True, 'found': True}
    except Exception:  # noqa: BLE001 - 退出拼接失败不该拦住收尾
        logger.exception('调试拼接还原失败')
        return {'supported': True, 'found': False}
