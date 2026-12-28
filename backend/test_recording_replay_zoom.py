"""即时回放前把录制浏览器的页面缩放恢复默认。

用户调试时常用 Ctrl+滚轮 / Ctrl+加减 缩放录制页面；回放复用同一个浏览器窗口，
缩放会一直留着，响应式断点和元素尺寸就跟录制时不一样。回放开始前给主窗口
发一次 Ctrl+0（Win32 快捷键）恢复默认缩放。
"""
import unittest
from unittest import mock

from app.services.recording import replay as replay_mod
from app.services.recording import winwindows
from app.services.recording.session import RecordingSession
from test_recording_replay_here import _session as _replay_session, _step


class ReplayZoomTest(unittest.TestCase):
    def _session(self, headless=False, main=123, panel=0):
        s = RecordingSession.__new__(RecordingSession)
        s._headless = headless
        s._main_hwnd = main
        s._panel_hwnd = panel
        return s

    def test_headless_skips(self):
        s = self._session(headless=True)
        with mock.patch.object(winwindows, 'reset_browser_zoom') as reset:
            self.assertFalse(s._reset_browser_zoom())
            reset.assert_not_called()

    def test_resets_main_window(self):
        s = self._session()
        with mock.patch.object(winwindows, 'available', return_value=True), \
             mock.patch.object(winwindows, 'is_visible', return_value=True), \
             mock.patch.object(winwindows, 'reset_browser_zoom', return_value=True) as reset, \
             mock.patch('app.services.recording.session.time.sleep'):
            self.assertTrue(s._reset_browser_zoom())
            reset.assert_called_once_with(123)

    def test_never_sends_shortcut_to_panel_window(self):
        """面板是独立窗口时，主窗口句柄万一指向面板，要重新找被测窗口。"""
        s = self._session(main=456, panel=456)
        s._browser_pid = lambda: 999
        with mock.patch.object(winwindows, 'available', return_value=True), \
             mock.patch.object(winwindows, 'is_visible', return_value=True), \
             mock.patch.object(winwindows, 'find_windows', return_value=[456, 123]) as find, \
             mock.patch.object(winwindows, 'reset_browser_zoom', return_value=True) as reset, \
             mock.patch('app.services.recording.session.time.sleep'):
            self.assertTrue(s._reset_browser_zoom())
            find.assert_called_once_with(999)
            reset.assert_called_once_with(123)
            self.assertEqual(s._main_hwnd, 123)

    def test_start_replay_resets_zoom_before_running(self):
        s = _replay_session([_step(1)])
        called = []
        s._reset_browser_zoom = lambda: called.append(True)
        with mock.patch.object(replay_mod, '_run_step', return_value=(None, None)):
            s._start_replay_now()
        self.assertEqual(called, [True])


if __name__ == '__main__':
    unittest.main()
