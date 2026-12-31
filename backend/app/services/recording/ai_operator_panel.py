# -*- coding: utf-8 -*-
"""AI 执行用例时的步骤面板窗口。

和录制编排面板一样，用一个 `--app` 无壳浏览器窗口显示步骤列表，并贴在
OpenCode 拉起的 Playwright 浏览器右侧。区别是：

* 默认收起：整扇窗口推到屏幕右缘外，只留 36 CSS 宽的把手，点把手才展开；
* 没有面板进程内的录制工具，步骤由 ``ai_operator`` 从 OpenCode 的浏览器工具调用
  投影出来，前端只负责轮询展示；
* 不粘合两个窗口：AI 自己在操作页面，窗口位置只需要摆一次。
"""
import atexit
import os
import shutil
import subprocess
import tempfile
import threading
import time
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from app.services.recording import winwindows

PANEL_PEEK_CSS = 36
PANEL_CAPTION_CSS = 34
PANEL_WIDTH_CSS = 420
PAGE_MIN_CSS = 520
BROWSER_EXES = ('chrome.exe', 'msedge.exe', 'chromium.exe', 'chrome-headless-shell.exe')

# 和录制面板同一个选型：优先系统 Edge（没有「仅适用于自动测试」横幅），
# 再退到系统 Chrome。都没有就不开面板，步骤仍会通过接口返回。
_PANEL_BROWSERS = (
    r'C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe',
    r'C:\Program Files\Microsoft\Edge\Application\msedge.exe',
    r'C:\Program Files\Google\Chrome\Application\chrome.exe',
    r'C:\Program Files (x86)\Google\Chrome\Application\chrome.exe',
)

_PANEL_PROCS = set()
_PANEL_PIDS = set()


def _kill_panel_procs():
    for pid in list(_PANEL_PIDS):
        try:
            winwindows.kill_tree(pid)
        except Exception:
            pass
    _PANEL_PIDS.clear()
    for proc in list(_PANEL_PROCS):
        try:
            proc.terminate()
        except Exception:
            pass
    _PANEL_PROCS.clear()


atexit.register(_kill_panel_procs)


def panel_url(base_url, run_id, theme=None, palette=None):
    """由 RECORDING_PANEL_URL 推出步骤面板页地址。

    录制面板默认是 ``http://localhost:5173/recording``，把末段换成
    ``/ai-operator-panel`` 即可；其他自定义路径保留前缀再拼一段。
    带 ``dock=1`` 让 App 走工具窗形态（无顶栏、无启动幕），但不吃录制面板的 90% 缩放。
    """
    base = str(base_url or '').strip()
    if not base:
        return ''
    parts = urlsplit(base)
    path = (parts.path or '').rstrip('/')
    if path.endswith('/recording'):
        path = path[:-len('/recording')] + '/ai-operator-panel'
    elif not path:
        path = '/ai-operator-panel'
    else:
        path = path + '/ai-operator-panel'
    params = [('dock', '1'), ('run', str(run_id or ''))]
    theme = str(theme or '').strip().lower()
    if theme in ('dark', 'light'):
        params.append(('theme', theme))
    palette = str(palette or '').strip().lower()
    if palette in ('indigo', 'sage', 'glacier'):
        params.append(('palette', palette))
    # 保留原地址上已有的 query（部署前缀之类），只覆盖我们自己的键。
    existing = [(k, v) for k, v in parse_qsl(parts.query, keep_blank_values=True)
                if k not in ('panel', 'embed', 'dock', 'run', 'theme', 'palette')]
    return urlunsplit((parts.scheme, parts.netloc, path, urlencode(existing + params), ''))


def _browser_exe():
    for path in _PANEL_BROWSERS:
        if os.path.exists(path):
            return path
    return ''


def _window_position():
    try:
        area = winwindows.work_area(0)
        if not area:
            return None
        ax, ay, aw, _ah = area
        scale = winwindows.scale(0) or 1.0
        return int(max(0, ax / scale + (aw / scale) * 0.55)), int(max(0, ay / scale))
    except Exception:
        return None


def _wait_panel_window(proc, before, timeout=10.0):
    deadline = time.time() + timeout
    exited_at = None
    while time.time() < deadline:
        wins = winwindows.find_windows(proc.pid)
        if wins:
            return wins[0]
        fresh = winwindows.all_windows() - before
        if fresh:
            return sorted(fresh)[0]
        if proc.poll() is not None:
            exited_at = exited_at or time.time()
            if time.time() - exited_at > 2.5:
                return 0
        else:
            exited_at = None
        time.sleep(0.2)
    return 0


class OperatorPanel:
    """管理 AI 执行时右侧步骤面板窗口的生命周期。"""

    def __init__(self, run_id, base_url, theme=None, palette=None, hidden=True):
        self.run_id = str(run_id or '')
        self.url = panel_url(base_url, self.run_id, theme=theme, palette=palette)
        self.hidden = bool(hidden)
        self._server_pid = 0
        self._hwnd = 0
        self._proc = None
        self._profile = ''
        self._before = set()
        self._lock = threading.RLock()
        self._stop = threading.Event()
        self._opened = threading.Event()
        self._raised = False
        self._thread = None

    def start(self, server_pid, wait=12.5):
        """后台打开面板窗口；等窗口出现后再返回，避免和后面拉起的被测浏览器认错。"""
        if not self.url or not winwindows.available() or not _browser_exe():
            return False
        self._server_pid = int(server_pid or 0)
        self._thread = threading.Thread(
            target=self._run, name='autocase-ai-panel-%s' % self.run_id[:8], daemon=True)
        self._thread.start()
        self._opened.wait(wait)
        with self._lock:
            return bool(self._hwnd)

    def _run(self):
        try:
            if not self._open_window():
                return
            self._opened.set()
            deadline = time.time() + 120
            while not self._stop.is_set() and time.time() < deadline:
                if self._layout_once():
                    return
                self._stop.wait(0.4)
        finally:
            self._opened.set()

    def _open_window(self):
        exe = _browser_exe()
        if not exe:
            return False
        position = _window_position()
        self._before = winwindows.all_windows()
        try:
            self._profile = tempfile.mkdtemp(prefix='autocase-ai-panel-')
            proc = subprocess.Popen(
                [exe, '--app=' + self.url,
                 '--user-data-dir=' + self._profile,
                 '--no-first-run', '--no-default-browser-check',
                 '--disable-sync', '--no-service-autorun',
                 '--disable-features=CalculateNativeWinOcclusion',
                 '--window-size=%d,900' % PANEL_WIDTH_CSS]
                + (['--window-position=%d,%d' % position] if position else [])
                + (['--ignore-certificate-errors'] if self.url.startswith('https') else []),
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except Exception:
            self._cleanup()
            return False
        hwnd = _wait_panel_window(proc, self._before)
        if not hwnd:
            try:
                proc.terminate()
            except Exception:
                pass
            self._cleanup()
            return False
        if self._stop.is_set():
            pid = winwindows.pid_of_window(hwnd)
            if pid and pid != os.getpid():
                winwindows.kill_tree(pid)
            try:
                proc.terminate()
            except Exception:
                pass
            self._cleanup()
            return False
        with self._lock:
            self._proc = proc
            self._hwnd = hwnd
        _PANEL_PROCS.add(proc)
        pid = winwindows.pid_of_window(hwnd)
        if pid:
            _PANEL_PIDS.add(pid)
        return True

    def _find_browser(self):
        with self._lock:
            panel_hwnd = self._hwnd
        candidates = []
        if self._server_pid:
            for pid in winwindows.descendant_pids(self._server_pid, names=BROWSER_EXES):
                for hwnd in winwindows.find_windows(pid):
                    if hwnd != panel_hwnd:
                        candidates.append(hwnd)
        if not candidates:
            fresh = winwindows.all_windows() - self._before
            fresh.discard(panel_hwnd)
            candidates = list(fresh)
        if not candidates:
            return 0

        def area(hwnd):
            rect = winwindows.window_rect(hwnd)
            return rect[2] * rect[3] if rect else 0

        return max(candidates, key=area)

    def _layout_once(self):
        with self._lock:
            hwnd = self._hwnd
            hidden = self.hidden
        if not hwnd or not winwindows.prepare(hwnd, activate=False):
            return False
        browser = self._find_browser()
        if not browser or not winwindows.prepare(browser, activate=False):
            return False
        area = winwindows.work_area(browser) or winwindows.work_area(hwnd)
        if not area:
            return False
        ax, ay, aw, ah = area
        dpr = winwindows.scale(hwnd) or 1.0
        peek = int(round(PANEL_PEEK_CSS * dpr))
        peek = max(24, min(peek, max(24, aw // 20)))
        panel_w = max(360, min(int(round(PANEL_WIDTH_CSS * dpr)),
                               max(360, aw - int(round(PAGE_MIN_CSS * dpr)))))
        caption = int(round(PANEL_CAPTION_CSS * dpr))
        if hidden:
            winwindows.move_visible(browser, ax, ay, aw - peek, ah)
            ok = winwindows.move_visible(hwnd, ax + aw - peek, ay - caption,
                                         panel_w, ah + caption)
        else:
            page_w = max(360, aw - panel_w)
            panel_w = aw - page_w
            ok = False
            for attempt in range(3):
                moved = winwindows.move_visible(browser, ax, ay, page_w, ah)
                moved = winwindows.move_visible(hwnd, ax + page_w, ay, panel_w, ah) and moved
                if not moved:
                    return False
                ok = True
                if attempt == 2:
                    break
                time.sleep(0.05)
                mv = winwindows.visible_rect(browser)
                pv = winwindows.visible_rect(hwnd)
                if mv and pv and abs(pv[0] - (mv[0] + mv[2])) <= 4 and abs(mv[0] - ax) <= 4:
                    break
                # Chromium 有最小窗口宽，系统可能把面板撑得比请求的宽：
                # 按实际宽度把页面让出来，避免两扇窗口叠在一起。
                if pv and panel_w + 2 < pv[2] < aw - 360:
                    panel_w = pv[2]
                    page_w = max(360, aw - panel_w)
                    panel_w = aw - page_w
        if ok:
            try:
                if not self._raised:
                    self._raised = True
                    winwindows.activate(browser)
                if not hidden:
                    winwindows.bring_to_top(hwnd)
            except Exception:
                pass
        return bool(ok)

    def set_hidden(self, hidden):
        """展开 / 收起面板；窗口还没摆好时只记状态，后台摆位线程会按新状态摆。"""
        with self._lock:
            self.hidden = bool(hidden)
        return self._layout_once()

    def _cleanup(self):
        with self._lock:
            hwnd = self._hwnd
            proc = self._proc
            profile = self._profile
            self._hwnd = 0
            self._proc = None
            self._profile = ''
        pid = winwindows.pid_of_window(hwnd) if hwnd else 0
        if pid and pid != os.getpid():
            _PANEL_PIDS.discard(pid)
            winwindows.kill_tree(pid)
        if proc is not None:
            _PANEL_PROCS.discard(proc)
            try:
                proc.terminate()
            except Exception:
                pass
        if profile:
            try:
                shutil.rmtree(profile, ignore_errors=True)
            except Exception:
                pass

    def close(self):
        self._stop.set()
        self._opened.set()
        self._cleanup()
