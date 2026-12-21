# -*- coding: utf-8 -*-
"""调试栏窗口的启停。

不真的起浏览器：单测机上跑一个 Edge 窗口既慢又会干扰人的桌面。这里只验三件容易
出错的事——只允许本机地址（否则这个接口等于「用后端权限执行外部程序」）、已经开着
的窗口要复用、启动失败别把进程和临时目录留下。
"""
import unittest
from unittest import mock

from app.services import debug_panel


def _fake(**kwargs):
    defaults = dict(available=lambda: True,
                    find_by_title=lambda text, min_width=0, min_height=0: [],
                    work_area=lambda hwnd: (0, 0, 1920, 1040),
                    scale=lambda hwnd=0: 1.0,
                    pid_of_window=lambda hwnd: 0,
                    kill_tree=lambda pid: True,
                    activate=lambda hwnd: True)
    defaults.update(kwargs)
    return mock.patch.multiple(debug_panel.winwindows, **defaults)


class SafeUrlTest(unittest.TestCase):
    def test_only_local_origins_are_allowed(self):
        for ok in ('http://localhost:5173/x', 'http://127.0.0.1:5173/x', 'https://localhost/x'):
            self.assertEqual(ok, debug_panel._safe_local(ok))
        for bad in ('http://evil.example.com/x', 'file:///c:/windows', 'javascript:alert(1)',
                    'https://192.168.1.9/x', ''):
            self.assertEqual('', debug_panel._safe_local(bad))


class OpenWindowTest(unittest.TestCase):
    def test_refuses_remote_url_without_starting_anything(self):
        started = []
        with _fake(), mock.patch.object(debug_panel.subprocess, 'Popen',
                                        lambda *a, **k: started.append(a)):
            data = debug_panel.open_window('r1', 'http://evil.example.com/')
        self.assertFalse(data['found'])
        self.assertEqual([], started)

    def test_missing_browser_is_reported_not_raised(self):
        with _fake(), mock.patch.object(debug_panel, '_browser', return_value=None):
            data = debug_panel.open_window('r1', 'http://localhost:5173/x')
        self.assertFalse(data['found'])
        self.assertIn('浏览器', data['reason'])

    def test_existing_window_is_reused(self):
        started = []
        raised = []
        with _fake(find_by_title=lambda text, min_width=0, min_height=0: [42],
                   activate=lambda hwnd: raised.append(hwnd) or True), \
             mock.patch.object(debug_panel.subprocess, 'Popen',
                               lambda *a, **k: started.append(a)):
            data = debug_panel.open_window('r1', 'http://localhost:5173/x')
        self.assertTrue(data['found'])
        self.assertTrue(data['reused'])
        self.assertEqual([], started)
        self.assertEqual([42], raised)

    def test_started_window_is_tracked_and_closable(self):
        proc = mock.Mock()
        proc.poll.return_value = None
        # 第一次 find_by_title 是「已经开着吗」，必须为空才会真的启动。
        seen = {'n': 0}

        def find(text, min_width=0, min_height=0):
            seen['n'] += 1
            return [] if seen['n'] == 1 else [7]

        raised = []
        with _fake(find_by_title=find, pid_of_window=lambda hwnd: 99,
                   activate=lambda hwnd: raised.append(hwnd) or True), \
             mock.patch.object(debug_panel, '_wait_window', return_value=7), \
             mock.patch.object(debug_panel, '_browser', return_value=r'C:\edge.exe'), \
             mock.patch.object(debug_panel.subprocess, 'Popen', lambda *a, **k: proc), \
             mock.patch.object(debug_panel.shutil, 'rmtree', lambda *a, **k: None):
            data = debug_panel.open_window('r1', 'http://localhost:5173/x')
            self.assertTrue(data['found'])
            self.assertIn('r1', debug_panel._RUNNING)
            self.assertTrue(debug_panel.close('r1')['found'])
        proc.terminate.assert_called_once()
        self.assertEqual([7], raised)

    def test_window_that_never_shows_is_cleaned_up(self):
        proc = mock.Mock()
        proc.poll.return_value = None
        killed = []
        with _fake(pid_of_window=lambda hwnd: 99, kill_tree=lambda pid: killed.append(pid)), \
             mock.patch.object(debug_panel, '_wait_window', return_value=0), \
             mock.patch.object(debug_panel, '_browser', return_value=r'C:\edge.exe'), \
             mock.patch.object(debug_panel.subprocess, 'Popen', lambda *a, **k: proc), \
             mock.patch.object(debug_panel.shutil, 'rmtree', lambda *a, **k: None):
            data = debug_panel.open_window('r2', 'http://localhost:5173/x')
        self.assertFalse(data['found'])
        self.assertNotIn('r2', debug_panel._RUNNING)
        # 进程起不来窗口多半是真挂了，不 terminate 会在后台留一个看不见的 Edge。
        proc.terminate.assert_called_once()

    def test_close_without_window_is_quiet(self):
        self.assertFalse(debug_panel.close('never-opened')['found'])

    def test_title_carries_the_run_prefix(self):
        self.assertEqual('AutoCase 调试栏 12345678', debug_panel.title_of('12345678-abcd'))


class RebindTest(unittest.TestCase):
    """「重新开始」时调试栏窗口原地换绑到新 run。"""

    def tearDown(self):
        with debug_panel._LOCK:
            debug_panel._RUNNING.clear()

    def test_rebind_moves_tracking_to_new_run(self):
        proc = mock.Mock()
        debug_panel._RUNNING['oldrun12'] = (proc, 'C:/tmp/profile')
        self.assertTrue(debug_panel.rebind('oldrun12-abc', 'newrun34-def')['found'])
        self.assertNotIn('oldrun12', debug_panel._RUNNING)
        self.assertIs(proc, debug_panel._RUNNING['newrun34'][0])

    def test_rebind_unknown_old_run_is_quiet(self):
        self.assertFalse(debug_panel.rebind('missing', 'newrun34')['found'])


if __name__ == '__main__':
    unittest.main()
