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
                    scale=lambda hwnd=0: 1.0,
                    prepare=lambda hwnd, activate=True: True,
                    is_minimized=lambda hwnd: False,
                    is_foreground=lambda hwnd: False,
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

    def test_forced_first_dock_raises_browser_then_panel(self):
        # 用户主动唤起（点调试执行 / 点拼接）的那一次：被测浏览器拿焦点，
        # 调试栏再提到它上面但不抢焦点。
        raised = []
        with mock.patch.object(debug_dock.runner, 'debug_pid', return_value=99), \
             _fake(find_windows=lambda pid, min_width=0, min_height=0: [11],
                   find_by_title=lambda text, min_width=0, min_height=0: [22],
                   activate=lambda hwnd: raised.append(('activate', hwnd)) or True,
                   bring_to_top=lambda hwnd: raised.append(('top', hwnd)) or True):
            debug_dock.dock('r1', force_raise=True)
        self.assertEqual([('activate', 11), ('top', 22)], raised)

    def test_guard_reposition_never_steals_foreground(self):
        # 守护轮询（没带 force_raise）：脚本 Maximize 撑大、状态切换、用户拖窗口
        # 都只静默摆位。一旦这里 activate，用户切到别的应用后 1.5 秒内就会被
        # 被测浏览器窜回前台。
        raised = []
        moved = []
        with mock.patch.object(debug_dock.runner, 'debug_pid', return_value=99), \
             _fake(find_windows=lambda pid, min_width=0, min_height=0: [11],
                   find_by_title=lambda text, min_width=0, min_height=0: [22],
                   move_visible=lambda *a, **k: moved.append(a) or True,
                   activate=lambda hwnd: raised.append(('activate', hwnd)) or True,
                   bring_to_top=lambda hwnd: raised.append(('top', hwnd)) or True):
            debug_dock.dock('r1')
        self.assertTrue(moved)
        self.assertEqual([], raised)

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
        # 守护轮询的还原必须带 activate=False（SW_SHOWNOACTIVATE）：SW_RESTORE
        # 会把窗口激活，等于替脚本把前台抢回来。
        calls = []
        with mock.patch.object(debug_dock.runner, 'debug_pid', return_value=99), \
             _fake(find_windows=lambda pid, min_width=0, min_height=0: [11],
                   prepare=lambda hwnd, activate=True: calls.append(('prepare', hwnd, activate)) or True,
                   move_visible=lambda hwnd, left, top, w, h: calls.append(('move', hwnd)) or True):
            debug_dock.dock('r1')
        self.assertEqual(('prepare', 11, False), calls[0])
        self.assertEqual(('move', 11), calls[1])

    def test_forced_raise_restores_with_activation(self):
        calls = []
        with mock.patch.object(debug_dock.runner, 'debug_pid', return_value=99), \
             _fake(find_windows=lambda pid, min_width=0, min_height=0: [11],
                   prepare=lambda hwnd, activate=True: calls.append(('prepare', hwnd, activate)) or True,
                   move_visible=lambda hwnd, left, top, w, h: calls.append(('move', hwnd)) or True):
            debug_dock.dock('r1', force_raise=True)
        self.assertEqual(('prepare', 11, True), calls[0])

    def test_minimized_browser_is_left_alone_by_guard(self):
        # 用户把被测浏览器最小化了：守护别去 prepare（SW_RESTORE/SW_SHOWNOACTIVATE
        # 都会把它从任务栏弹回来），等用户自己还原。
        calls = []
        with mock.patch.object(debug_dock.runner, 'debug_pid', return_value=99), \
             _fake(find_windows=lambda pid, min_width=0, min_height=0: [11],
                   find_by_title=lambda text, min_width=0, min_height=0: [22],
                   is_minimized=lambda hwnd: hwnd == 11,
                   prepare=lambda hwnd, activate=True: calls.append(('prepare', hwnd)) or True,
                   move_visible=lambda *a, **k: calls.append(('move', a[0])) or True,
                   activate=lambda hwnd: calls.append(('activate', hwnd)) or True,
                   bring_to_top=lambda hwnd: calls.append(('top', hwnd)) or True):
            data = debug_dock.dock('r1')
        self.assertTrue(data['found'])
        self.assertTrue(data.get('minimized'))
        self.assertEqual([], calls)

    def test_force_raise_still_restores_minimized_browser(self):
        calls = []
        with mock.patch.object(debug_dock.runner, 'debug_pid', return_value=99), \
             _fake(find_windows=lambda pid, min_width=0, min_height=0: [11],
                   is_minimized=lambda hwnd: hwnd == 11,
                   prepare=lambda hwnd, activate=True: calls.append(('prepare', hwnd, activate)) or True,
                   move_visible=lambda hwnd, left, top, w, h: calls.append(('move', hwnd)) or True,
                   activate=lambda hwnd: calls.append(('activate', hwnd)) or True,
                   bring_to_top=lambda hwnd: calls.append(('top', hwnd)) or True):
            debug_dock.dock('r1', force_raise=True)
        self.assertEqual(('prepare', 11, True), calls[0])
        self.assertEqual(('move', 11), calls[1])
        self.assertIn(('activate', 11), calls)

    def test_panel_keeps_a_usable_width_on_small_screens(self):
        # 1000 宽：0.62 只给右栏 380，低于 520 的下限，接缝要往左让。
        moved = []
        with mock.patch.object(debug_dock.runner, 'debug_pid', return_value=99), \
             _fake(find_windows=lambda pid, min_width=0, min_height=0: [11],
                   find_by_title=lambda text, min_width=0, min_height=0: [22],
                   work_area=lambda hwnd: (0, 0, 1000, 800),
                   move_visible=lambda hwnd, left, top, w, h: moved.append((hwnd, w)) or True):
            debug_dock.dock('r1')
        self.assertEqual((11, 480), moved[0])
        self.assertEqual((22, 520), moved[1])

    def test_ratio_is_clamped_and_reports_drag_limits(self):
        moved = []
        with mock.patch.object(debug_dock.runner, 'debug_pid', return_value=99), \
             _fake(find_windows=lambda pid, min_width=0, min_height=0: [11],
                   move_visible=lambda hwnd, left, top, w, h: moved.append(w) or True):
            data = debug_dock.dock('r1', 0.95)
        # 上限 0.85 还要给右栏留 520：1920 - 520 = 1400。
        self.assertEqual(1400, moved[0])
        self.assertEqual(0.729, data['max_ratio'])
        self.assertEqual(0.35, data['min_ratio'])

    def test_ratio_lower_bound_keeps_browser_usable(self):
        moved = []
        with mock.patch.object(debug_dock.runner, 'debug_pid', return_value=99), \
             _fake(find_windows=lambda pid, min_width=0, min_height=0: [11],
                   move_visible=lambda hwnd, left, top, w, h: moved.append(w) or True):
            debug_dock.dock('r1', 0.05)
        self.assertEqual(672, moved[0])  # 0.35 * 1920

    def test_panel_minimum_scales_with_dpi(self):
        # 1920 物理像素、200% 缩放：520 CSS 面板 = 1040 物理，浏览器最多 880。
        moved = []
        with mock.patch.object(debug_dock.runner, 'debug_pid', return_value=99), \
             _fake(find_windows=lambda pid, min_width=0, min_height=0: [11],
                   find_by_title=lambda text, min_width=0, min_height=0: [22],
                   scale=lambda hwnd=0: 2.0,
                   move_visible=lambda hwnd, left, top, w, h: moved.append((hwnd, w)) or True):
            debug_dock.dock('r1', 0.85)
        self.assertEqual((11, 880), moved[0])
        self.assertEqual((22, 1040), moved[1])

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
                   work_area=lambda hwnd: (0, 0, 3840, 2080),
                   scale=lambda hwnd=0: 2.0,
                   move_visible=lambda hwnd, left, top, w, h: moved.append((hwnd, left, w, h)) or True):
            data = debug_dock.dock('r1', collapsed=True)
        self.assertTrue(data['collapsed'])
        # 工作区 3840、200% 缩放：44 CSS * 2 = 88 物理，浏览器 3752，竖轨从左边界起只露 88
        self.assertEqual((11, 0, 3752, 2080), moved[0])
        self.assertEqual((22, 3752, 1459, 2080), moved[1])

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
        # 浏览器本来就在前台：直接最大化（激活也无所谓，用户正看着它）。
        asked = []
        with mock.patch.object(debug_dock.runner, 'debug_pid', return_value=99), \
             _fake(find_windows=lambda pid, min_width=0, min_height=0: [11],
                   is_foreground=lambda hwnd: True,
                   show_maximized=lambda hwnd: asked.append(hwnd) or True):
            data = debug_dock.undock('r1')
        self.assertTrue(data['found'])
        self.assertEqual([11], asked)

    def test_undock_in_background_fills_work_area_without_activating(self):
        # 自动收尾时浏览器在后台：SW_MAXIMIZE 会激活窗口、把前台抢回来（实测），
        # 改成静默铺满工作区。
        calls = []
        with mock.patch.object(debug_dock.runner, 'debug_pid', return_value=99), \
             _fake(find_windows=lambda pid, min_width=0, min_height=0: [11],
                   is_foreground=lambda hwnd: False,
                   show_maximized=lambda hwnd: calls.append(('max', hwnd)) or True,
                   prepare=lambda hwnd, activate=True: calls.append(('prepare', hwnd, activate)) or True,
                   move_visible=lambda hwnd, left, top, w, h: calls.append(('move', hwnd, left, top, w, h)) or True):
            data = debug_dock.undock('r1')
        self.assertTrue(data['found'])
        self.assertEqual([('prepare', 11, False), ('move', 11, 0, 0, 1920, 1040)], calls)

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
