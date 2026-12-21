# -*- coding: utf-8 -*-
"""调试拼接的摆位计算。

这里测的是算术和调用顺序，不碰真的窗口：Win32 那层在单测机上跑不了，也没必要——
真正容易错的是「比例算错一像素」「已摆正还每秒 SetWindowPos」「最大化状态下直接改尺寸」，
这三种都能用假窗口暴露出来。
"""
import unittest
from unittest import mock

from app.services import debug_dock


def _fake(**kwargs):
    defaults = dict(available=lambda: True,
                    find_by_title=lambda text, min_width=0, min_height=0: [],
                    find_windows=lambda pid, min_width=0, min_height=0: [],
                    work_area=lambda hwnd: (0, 0, 1920, 1040),
                    visible_rect=lambda hwnd: (0, 0, 800, 600),
                    window_rect=lambda hwnd: (0, 0, 800, 600),
                    prepare=lambda hwnd: True,
                    move_visible=lambda hwnd, left, top, w, h: True,
                    show_maximized=lambda hwnd: True,
                    activate=lambda hwnd: True,
                    bring_to_top=lambda hwnd: True,
                    descendant_pids=lambda pid, names=None: [123])
    defaults.update(kwargs)
    return mock.patch.multiple(debug_dock.winwindows, **defaults)


class DockTest(unittest.TestCase):
    def test_split_is_62_percent_and_the_rest_goes_to_panel(self):
        moved = []
        with mock.patch.object(debug_dock.runner, 'debug_pid', return_value=99), \
             _fake(find_windows=lambda pid, min_width=0, min_height=0: [11],
                   find_by_title=lambda text, min_width=0, min_height=0: [22],
                   move_visible=lambda hwnd, left, top, w, h: moved.append((hwnd, left, top, w, h))):
            data = debug_dock.dock('r1')
        self.assertTrue(data['found'])
        self.assertTrue(data['panel'])
        # 1920 * 0.62 = 1190.4 -> 1190，右边 730
        self.assertEqual((11, 0, 0, 1190, 1040), moved[0])
        self.assertEqual((22, 1190, 0, 730, 1040), moved[1])

    def test_already_placed_means_no_win32_calls(self):
        # 轮询每秒调一次：已经摆正还在 SetWindowPos，用户手动拖窗口就会被拽回去。
        # 也不能重复 activate，否则每 1.5 秒就从用户手里抢一次焦点。
        moved = []
        raised = []
        with mock.patch.object(debug_dock.runner, 'debug_pid', return_value=99), \
             _fake(find_windows=lambda pid, min_width=0, min_height=0: [11],
                   find_by_title=lambda text, min_width=0, min_height=0: [22],
                   visible_rect=lambda hwnd: (1190, 0, 730, 1040) if hwnd == 22
                   else (0, 0, 1190, 1040),
                   move_visible=lambda *a, **k: moved.append(a) or True,
                   activate=lambda hwnd: raised.append(('activate', hwnd)) or True,
                   bring_to_top=lambda hwnd: raised.append(('top', hwnd)) or True):
            data = debug_dock.dock('r1')
        self.assertTrue(data['found'])
        self.assertEqual([], moved)
        self.assertEqual([], raised)

    def test_initial_dock_raises_browser_then_panel(self):
        # 初次摆位后，被测浏览器拿焦点，调试栏再提到它上面但不抢焦点。
        raised = []
        with mock.patch.object(debug_dock.runner, 'debug_pid', return_value=99), \
             _fake(find_windows=lambda pid, min_width=0, min_height=0: [11],
                   find_by_title=lambda text, min_width=0, min_height=0: [22],
                   activate=lambda hwnd: raised.append(('activate', hwnd)) or True,
                   bring_to_top=lambda hwnd: raised.append(('top', hwnd)) or True):
            debug_dock.dock('r1')
        self.assertEqual([('activate', 11), ('top', 22)], raised)

    def test_force_raise_works_even_when_windows_are_already_placed(self):
        # 用户主动点「拼接」时即使坐标没变，也要把两块窗口重新提到前面。
        raised = []
        with mock.patch.object(debug_dock.runner, 'debug_pid', return_value=99), \
             _fake(find_windows=lambda pid, min_width=0, min_height=0: [11],
                   find_by_title=lambda text, min_width=0, min_height=0: [22],
                   visible_rect=lambda hwnd: (1190, 0, 730, 1040) if hwnd == 22
                   else (0, 0, 1190, 1040),
                   activate=lambda hwnd: raised.append(('activate', hwnd)) or True,
                   bring_to_top=lambda hwnd: raised.append(('top', hwnd)) or True):
            debug_dock.dock('r1', force_raise=True)
        self.assertEqual([('activate', 11), ('top', 22)], raised)

    def test_maximized_browser_is_restored_before_moving(self):
        # 最大化窗口直接 SetWindowPos 改尺寸不生效，拼接会看起来「什么都没发生」。
        calls = []
        with mock.patch.object(debug_dock.runner, 'debug_pid', return_value=99), \
             _fake(find_windows=lambda pid, min_width=0, min_height=0: [11],
                   prepare=lambda hwnd: calls.append(('prepare', hwnd)) or True,
                   move_visible=lambda hwnd, left, top, w, h: calls.append(('move', hwnd)) or True):
            debug_dock.dock('r1')
        self.assertEqual(('prepare', 11), calls[0])
        self.assertEqual(('move', 11), calls[1])

    def test_panel_keeps_a_usable_width_on_small_screens(self):
        # 1366 宽：0.62 给浏览器只有 846，调试页的步骤树放不下，接缝要往左让。
        moved = []
        with mock.patch.object(debug_dock.runner, 'debug_pid', return_value=99), \
             _fake(find_windows=lambda pid, min_width=0, min_height=0: [11],
                   find_by_title=lambda text, min_width=0, min_height=0: [22],
                   work_area=lambda hwnd: (0, 0, 1000, 800),
                   move_visible=lambda hwnd, left, top, w, h: moved.append((hwnd, w)) or True):
            debug_dock.dock('r1')
        self.assertEqual((11, 580), moved[0])
        self.assertEqual((22, 420), moved[1])

    def test_ratio_is_clamped(self):
        moved = []
        with mock.patch.object(debug_dock.runner, 'debug_pid', return_value=99), \
             _fake(find_windows=lambda pid, min_width=0, min_height=0: [11],
                   move_visible=lambda hwnd, left, top, w, h: moved.append(w) or True):
            debug_dock.dock('r1', 0.95)
        self.assertEqual(1498, moved[0])  # 0.78 * 1920 = 1497.6，向上取整

    def test_missing_browser_reports_which_side_is_missing(self):
        with _fake():
            data = debug_dock.dock('r1')
        self.assertFalse(data['found'])
        self.assertFalse(data['panel'])
        self.assertTrue(data['supported'])

    def test_browser_ignores_windows_from_other_processes(self):
        # 只有 robot 子孙进程下的 chrome 才是被测浏览器；桌面别的 Chrome 不能抓错。
        seen = []
        with mock.patch.object(debug_dock.runner, 'debug_pid', return_value=99), \
             _fake(descendant_pids=lambda pid, names=None: seen.append((pid, names)) or [],
                   find_windows=lambda pid, min_width=0, min_height=0: []):
            debug_dock.dock('r1')
        self.assertEqual(99, seen[0][0])
        self.assertIn('chrome.exe', seen[0][1])

    def test_bigger_window_wins_when_a_process_has_several(self):
        rects = {11: (0, 0, 400, 300), 12: (0, 0, 1600, 900), 13: (0, 0, 200, 200)}
        moved = []
        with mock.patch.object(debug_dock.runner, 'debug_pid', return_value=99), \
             _fake(descendant_pids=lambda pid, names=None: [11, 12, 13],
                   find_windows=lambda pid, min_width=0, min_height=0: [pid],
                   window_rect=lambda hwnd: rects[hwnd],
                   move_visible=lambda hwnd, left, top, w, h: moved.append(hwnd) or True):
            debug_dock.dock('r1')
        self.assertEqual(12, moved[0])

    def test_collapsed_keeps_only_a_44px_strip_at_the_right_edge(self):
        # 收起 = 宽度全还给浏览器：Browser 吃满，调试栏整体推到屏外只留左边一条。
        moved = []
        with mock.patch.object(debug_dock.runner, 'debug_pid', return_value=99), \
             _fake(find_windows=lambda pid, min_width=0, min_height=0: [11],
                   find_by_title=lambda text, min_width=0, min_height=0: [22],
                   scale=lambda hwnd=0: 2.0,
                   move_visible=lambda hwnd, left, top, w, h: moved.append((hwnd, left, w, h)) or True):
            data = debug_dock.dock('r1', collapsed=True)
        self.assertTrue(data['collapsed'])
        # 工作区 1920，44 CSS * 2 = 88 物理：浏览器 1832，竖轨从左边界起只露 88
        self.assertEqual((11, 0, 1832, 1040), moved[0])
        self.assertEqual((22, 1832, 730, 1040), moved[1])

    def test_expanded_after_collapsed_moves_the_panel_back(self):
        moved = []
        with mock.patch.object(debug_dock.runner, 'debug_pid', return_value=99), \
             _fake(find_windows=lambda pid, min_width=0, min_height=0: [11],
                   find_by_title=lambda text, min_width=0, min_height=0: [22],
                   move_visible=lambda hwnd, left, top, w, h: moved.append((hwnd, left, w)) or True):
            debug_dock.dock('r1', collapsed=False)
        self.assertEqual((11, 0, 1190), moved[0])
        self.assertEqual((22, 1190, 730), moved[1])

    def test_undock_puts_the_browser_back_to_maximized(self):
        asked = []
        with mock.patch.object(debug_dock.runner, 'debug_pid', return_value=99), \
             _fake(find_windows=lambda pid, min_width=0, min_height=0: [11],
                   show_maximized=lambda hwnd: asked.append(hwnd) or True):
            data = debug_dock.undock('r1')
        self.assertTrue(data['found'])
        self.assertEqual([11], asked)

    def test_undock_without_browser_is_quiet(self):
        with _fake():
            data = debug_dock.undock('r1')
        self.assertFalse(data['found'])
        self.assertTrue(data['supported'])

    def test_non_windows_degrades_to_unsupported(self):
        with _fake(available=lambda: False):
            self.assertEqual({'supported': False, 'found': False, 'panel': False},
                             debug_dock.dock('r1'))


if __name__ == '__main__':
    unittest.main()
