# -*- coding: utf-8 -*-
"""调试栏窗口：用 `--app=` 起一个无壳浏览器，贴在被测浏览器右边。

为什么不用 `window.open`：普通弹窗自带标签栏和地址栏（约 90px），拼接缝上会多出一整条
浏览器外壳——看起来是「两块界面拼在一起」，不是一整块工作区。`--app` 窗口没有这些，
和录制面板用的是同一条路。

为什么由后端开：前端点完按钮再 `window.open` 会丢用户手势，被弹窗拦截；后端开不受这个
限制，也能顺手拿到进程、在调试结束时收干净（临时 profile 不留垃圾）。
"""
import atexit
import os
import shutil
import subprocess
import tempfile
import threading
import time
from urllib.parse import urlparse

from app.services.recording import winwindows

# 和录制面板同一批：优先系统 Edge，两条路径覆盖 64/32 位安装。
BROWSERS = (
    r'C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe',
    r'C:\Program Files\Microsoft\Edge\Application\msedge.exe',
)
TITLE = 'AutoCase 调试栏'
WAIT_SECONDS = 12.0

_RUNNING = {}   # run 前 8 位 -> (Popen, profile 目录)
_LOCK = threading.Lock()


def _key(run_id):
    return str(run_id or '')[:8]


def title_of(run_id):
    return '%s %s' % (TITLE, _key(run_id))


def _browser():
    for path in BROWSERS:
        if os.path.exists(path):
            return path
    return None


def _safe_local(url):
    """只允许本机地址。

    这个接口会用后端的权限起进程，把任意 URL 传进来等于开了个「执行外部程序」的口子。
    调试栏永远是本机的开发服务器，限制成 localhost / 127.0.0.1 就够，也更安全。
    """
    try:
        parsed = urlparse(url or '')
    except Exception:
        return ''
    if parsed.scheme not in ('http', 'https'):
        return ''
    if parsed.hostname not in ('localhost', '127.0.0.1', '::1'):
        return ''
    return url


def _wait_window(run_id, timeout=WAIT_SECONDS):
    """等页面把标题设上。--app 窗口先出来、标题后到，不轮询就会错过。"""
    deadline = time.time() + timeout
    while time.time() < deadline:
        found = winwindows.find_by_title(title_of(run_id), min_width=200, min_height=120)
        if found:
            return found[0]
        time.sleep(0.2)
    return 0


def _reap(run_id):
    """关掉上一次给这个 run 起的窗口和临时目录。"""
    key = _key(run_id)
    with _LOCK:
        entry = _RUNNING.pop(key, None)
    if not entry:
        return False
    proc, profile = entry
    # Edge 会留几个渲染子进程，只 terminate 主进程收不干净；先按窗口反查它自己的
    # 浏览器进程号，连树一起杀。
    found = winwindows.find_by_title(title_of(run_id), min_width=120, min_height=60)
    pid = winwindows.pid_of_window(found[0]) if found else 0
    try:
        if proc.poll() is None:
            proc.terminate()
    except Exception:
        pass
    if pid:
        winwindows.kill_tree(pid)
    if profile:
        try:
            shutil.rmtree(profile, ignore_errors=True)
        except Exception:
            pass
    return True


def close(run_id):
    """关掉调试栏窗口，连同临时 profile 一起清掉。

    只 terminate 主进程的话，Edge 的子进程和几十 MB 的临时目录都会留下来；
    重新开始 / 退出拼接都走这里，攒几轮就明显了。
    """
    key = _key(run_id)
    with _LOCK:
        entry = _RUNNING.get(key)
    if not entry:
        return {'found': False}
    _reap(run_id)
    return {'found': True}


def rebind(old_id, new_id):
    """调试栏窗口没关，但调试换了新一轮（「重新开始」）：把登记挪到新 run 名下。

    不挪的话新 run 既找不到这个窗口来摆位，退出时也关不掉它——进程记在旧 key 上，
    新 key 的 close 返回 found=False，窗口就变成没人管的孤儿。
    """
    old_key, new_key = _key(old_id), _key(new_id)
    if not old_key or not new_key:
        return {'found': False}
    with _LOCK:
        if old_key == new_key:
            return {'found': old_key in _RUNNING}
        entry = _RUNNING.pop(old_key, None)
        if entry is None:
            return {'found': False}
        _RUNNING[new_key] = entry
    return {'found': True}


def open_window(run_id, url, width=560, height=900):
    """起无壳窗口并返回它是否真的出现了。

    已经开着就直接复用（同一次调试点两下「拼接」不该开出两个窗口）。
    """
    if not winwindows.available():
        return {'supported': False, 'found': False}
    href = _safe_local(url)
    if not href:
        return {'supported': True, 'found': False, 'reason': '调试栏地址不合法'}
    exe = _browser()
    if not exe:
        return {'supported': True, 'found': False, 'reason': '没找到可用的浏览器'}

    existing = winwindows.find_by_title(title_of(run_id), min_width=200, min_height=120)
    if existing:
        # 复用也要显式提到前台：后台进程新起的窗口在 Windows 上很容易落在
        # 用户主窗口后面，接口返回 found=True 但人眼看不到。
        winwindows.activate(existing[0])
        return {'supported': True, 'found': True, 'reused': True}

    _reap(run_id)
    profile = tempfile.mkdtemp(prefix='autocase-debugpanel-')
    area = winwindows.work_area(0) or (0, 0, 1920, 1040)
    scale = winwindows.scale(0) or 1.0
    # 先按右半边预定位：即使后面的 Win32 摆位失败，窗口也不会开在屏幕正中顶着被测页面。
    left = int((area[0] + area[2] * 0.62) / scale)
    try:
        proc = subprocess.Popen(
            [exe, '--app=' + href,
             '--user-data-dir=' + profile,
             '--no-first-run', '--no-default-browser-check',
             '--disable-sync', '--no-service-autorun',
             # 收起后窗口大半在屏幕外，浏览器会认为它被遮挡、把渲染降下来甚至停掉，
             # 点「展开」回来会白屏一两秒。关掉遮挡检测，出屏也照常画。
             '--disable-features=CalculateNativeWinOcclusion',
             '--window-size=%d,%d' % (width, height),
             '--window-position=%d,%d' % (left, int(area[1] / scale))],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except Exception:  # noqa: BLE001 - 起不来就让前端回退到弹窗
        shutil.rmtree(profile, ignore_errors=True)
        return {'supported': True, 'found': False, 'reason': '调试栏窗口启动失败'}

    with _LOCK:
        _RUNNING[_key(run_id)] = (proc, profile)

    hwnd = _wait_window(run_id)
    if not hwnd:
        # _reap 里已经 terminate + 清临时目录，不用再走一遍 close。
        _reap(run_id)
        return {'supported': True, 'found': False, 'reason': '调试栏窗口没有出现'}
    # --app 窗口是后端子进程创建的，Windows 的前台锁经常让它直接躺在用户
    # 主窗口后面。开完立刻激活，保证「自动打开」是真的看得见。
    winwindows.activate(hwnd)
    return {'supported': True, 'found': True}


@atexit.register
def _cleanup():
    for key in list(_RUNNING):
        try:
            _reap(key)
        except Exception:
            pass
