# -*- coding: utf-8 -*-
"""「进入 / 跳出」的焦点状态机。

监听器是跑在 robot 子进程里的，整条链路只能靠真机验证；这里把最容易错的纯状态
抽出来测：焦点落在哪一帧、穿过 FOR/IF 之后的父子关系、以及「继续」必须清掉焦点
（否则用户以为在全速跑，实际每一步内部还在停）。
"""
import json
import os
import tempfile
import unittest
from unittest import mock

from app.services.recording.RfDebugListener import RfDebugListener


class _Base(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix='autocase-into-')
        with mock.patch.dict(os.environ, {'AUTOCASE_DEBUG_DIR': self.dir}):
            self.l = RfDebugListener()
        # 两个顶层步骤，第二步有自己的正文（用户关键字），这样 can_into 才有意义。
        self.l.total = 2
        self.l.state['steps'] = [
            {'no': 1, 'name': '打开浏览器登录', 'status': 'pending', 'lineno': 10},
            {'no': 2, 'name': '进入页面', 'status': 'pending', 'lineno': 11},
        ]
        self.l.keywords = {
            '打开浏览器登录': {'name': '打开浏览器登录', 'lineno': 1, 'end': 30, 'file': 'a.resource',
                         'calls': [{'name': '输入账号', 'lineno': 5},
                                   {'name': '点击登录', 'lineno': 6}]},
            '输入账号': {'name': '输入账号', 'lineno': 40, 'end': 50, 'file': 'a.resource',
                     'calls': []},
        }
        self.gate = mock.patch.object(self.l, '_gate', return_value=True)
        self.gate.start()
        self.addCleanup(self.gate.stop)

    def tearDown(self):
        import shutil
        shutil.rmtree(self.dir, ignore_errors=True)

    def top(self, name='打开浏览器登录'):
        self.l.start_keyword(name, {'type': 'Keyword'})
        return self.l.stack[-1]

    def inner(self, name='输入账号'):
        self.l.start_keyword(name, {'type': 'Keyword'})
        return self.l.stack[-1]


class FrameIdentityTest(_Base):
    def test_inner_keyword_points_at_the_outer_frame(self):
        outer = self.top()
        inner = self.inner()
        self.assertEqual(outer['id'], inner['kw_parent'])
        self.assertNotEqual(outer['id'], inner['id'])

    def test_control_structures_are_transparent(self):
        # FOR 不是关键字：它里面的调用应该仍认「打开浏览器登录」为父，
        # 否则进了循环，「进入」就永远匹配不上、一步都不停。
        outer = self.top()
        self.l.start_keyword('FOR', {'type': 'For'})
        inner = self.inner()
        self.assertEqual(outer['id'], inner['kw_parent'])

    def test_top_level_frame_has_no_parent(self):
        outer = self.top()
        self.assertEqual(0, outer['kw_parent'])


class FocusTest(_Base):
    def test_into_pins_focus_on_the_current_frame(self):
        outer = self.top()
        self.assertTrue(self.l._apply_control('into', outer))
        self.assertEqual(outer['id'], self.l.focus)
        self.assertFalse(self.l.auto)

    def test_out_steps_back_one_keyword_level(self):
        outer = self.top()
        inner = self.inner()
        self.l.focus = inner['id']
        self.l._apply_control('out', inner)
        self.assertEqual(outer['id'], self.l.focus)

    def test_out_at_top_level_stays_at_zero(self):
        outer = self.top()
        self.l.focus = outer['id']
        self.l._apply_control('out', outer)
        self.assertEqual(0, self.l.focus)

    def test_continue_clears_focus(self):
        # 「继续」必须是「不想要内部停顿了」，否则用户点了继续还在每步内部停。
        outer = self.top()
        self.l.focus = outer['id']
        self.assertTrue(self.l._apply_control('run', outer))
        self.assertEqual(0, self.l.focus)
        self.assertTrue(self.l.auto)

    def test_step_keeps_focus(self):
        outer = self.top()
        self.l.focus = outer['id']
        self.assertTrue(self.l._apply_control('step', outer))
        self.assertEqual(outer['id'], self.l.focus)
        self.assertFalse(self.l.auto)


class InnerStopTest(_Base):
    def test_child_stops_when_its_parent_is_the_focus(self):
        outer = self.top()
        self.l.focus = outer['id']
        self.l.auto = False
        # 真实闸门会阻塞在暂停里；这里在它被调用的瞬间留一份 state，那就是用户看到的。
        seen = {}

        def fake_gate(**kwargs):
            seen.update(self.l.state)
            return True

        self.l._gate.side_effect = fake_gate
        self.inner()
        self.assertTrue(self.l._gate.called)
        self.assertTrue(seen.get('inside'))
        self.assertTrue(seen.get('can_into'))

    def test_child_runs_through_when_focus_is_elsewhere(self):
        self.top()
        self.l.focus = 999          # 别人的帧
        self.l.auto = False
        self.l._gate.reset_mock()
        self.inner()
        self.assertFalse(self.l._gate.called)

    def test_library_keyword_stops_but_cannot_be_entered(self):
        # 内部第一层常常全是库调用；不停就等于「进入」什么都没发生。停，但不能再进。
        outer = self.top()
        self.l.focus = outer['id']
        self.l.auto = False
        seen = {}

        def fake_gate(**kwargs):
            seen.update(self.l.state)
            return True

        self.l._gate.side_effect = fake_gate
        self.l.start_keyword('Click Element', {'type': 'Keyword'})
        self.assertTrue(self.l._gate.called)
        self.assertTrue(seen.get('inside'))
        self.assertFalse(seen.get('can_into'))

    def test_full_speed_does_not_stop_inside(self):
        # 用户点过「继续」之后 auto=True：即使焦点还在，也不能再拦。
        outer = self.top()
        self.l.focus = outer['id']
        self.l.auto = True
        self.l._gate.reset_mock()
        self.inner()
        self.assertFalse(self.l._gate.called)


class CanIntoTest(_Base):
    def _stopped_at_gate(self, name):
        # 停在这一步前面时界面读到的 state：在闸门被调用的那一刻抓一份。
        seen = {}

        def fake_gate(**kwargs):
            seen.update(self.l.state)
            return True

        self.l._gate.side_effect = fake_gate
        self.l.start_keyword(name, {'type': 'Keyword'})
        return seen

    def test_top_step_with_body_can_be_entered(self):
        self.assertTrue(self._stopped_at_gate('打开浏览器登录').get('can_into'))

    def test_library_step_cannot_be_entered(self):
        self.assertFalse(self._stopped_at_gate('Sleep').get('can_into'))


class BrowserGoneTest(_Base):
    """浏览器被关掉/崩溃之后的失败：没有现场可保，不能留在闸门上等一个不会来的「继续」。"""

    GONE = ('InvalidSessionIdException: Message: invalid session id: session deleted as the browser '
            'has closed the connection\nfrom disconnected: not connected to DevTools')

    def _fail_top(self, message):
        self.top()
        self.l._gate.reset_mock()
        self.l.last_error = message
        self.l.end_keyword('打开浏览器登录', {'type': 'Keyword', 'status': 'FAIL'})

    def test_closed_browser_does_not_hold_the_failure_scene(self):
        self._fail_top(self.GONE)
        self.assertFalse(self.l._gate.called)
        self.assertEqual('failed', self.l.state.get('status'))

    def test_ordinary_failure_still_holds_for_inspection(self):
        self._fail_top('ElementNotFound: 找不到元素')
        self.assertTrue(self.l._gate.called)

    def test_suite_setup_failure_with_closed_browser_does_not_hold(self):
        self.l.start_keyword('打开浏览器登录', {'type': 'Setup'})
        self.l._gate.reset_mock()
        self.l.last_error = 'WebDriverException: Message: chrome not reachable'
        self.l.end_keyword('打开浏览器登录', {'type': 'Setup', 'status': 'FAIL'})
        self.assertFalse(self.l._gate.called)
        self.assertEqual('failed', self.l.state.get('status'))


if __name__ == '__main__':
    unittest.main()
