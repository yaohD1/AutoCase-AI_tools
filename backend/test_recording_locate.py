# -*- coding: utf-8 -*-
"""「定位详情」：采用的定位 + 此刻页面上的存在性 / 唯一性。

这里测的是「后端算出来的答案对不对」，不测 Playwright：
真正的 count 在浏览器里，测试环境没有桌面，用假 locator 顶替。
最重要的一条是**口径一致**——弹窗里显示的必须是生成脚本会写的那一条。
"""
import unittest
from unittest.mock import patch

from app.services.recording import emit, replay
from app.services.recording.session import RecordingSession


def role_candidate(count=1, relation='self'):
    return {
        'kind': 'role',
        'desc': "getByRole('button', { name: '登录' })",
        'spec': {'kind': 'role', 'role': 'button', 'name': '登录'},
        'count': count,
        'index': 0,
        'relation': relation,
    }


def text_candidate(count=2):
    return {
        'kind': 'text',
        'desc': "getByText('登录')",
        'spec': {'kind': 'text', 'text': '登录'},
        'count': count,
        'index': 0,
        'relation': 'self',
    }


def rf_candidate():
    return {
        'kind': 'rf_xpath',
        'desc': "xpath=//button[normalize-space()='登录']",
        # RF 组的 display 字符串就是 spec.args[0]（见 emit._fmt），这里照它的形状造。
        'spec': {'args': ["xpath=//button[normalize-space()='登录']"]},
        'count': 1,
        'index': 0,
        'relation': 'self',
    }


class FakeLocator:
    def __init__(self, count, items=None, error=None):
        self._count = count
        self._items = items or []
        self._error = error
        self.drawn_with = None

    def count(self):
        if self._error:
            raise self._error
        return self._count

    def evaluate_all(self, _js, active):
        self.drawn_with = active
        return self._items


class FakeFrame:
    url = 'http://192.168.1.10/#/login'


class LocateNowTest(unittest.TestCase):
    def _session(self, target, frame=FakeFrame()):
        session = RecordingSession.__new__(RecordingSession)
        session._find_step = lambda no: {'no': no, 'target': target, '_frame': frame}
        session._app_frame = lambda: frame
        return session

    def _run(self, target, locator, frame=FakeFrame(), framework='playwright-ts'):
        session = self._session(target, frame=frame)
        with patch('app.services.recording.session.build_locator', return_value=locator):
            return session._locate_now(1, framework)

    def test_reports_exists_and_unique(self):
        target = {'alias': '登录按钮', 'candidates': [role_candidate(1), text_candidate(2)]}
        locator = FakeLocator(1, [{'index': 0, 'visible': True, 'text': '登录'}])
        out = self._run(target, locator)
        self.assertTrue(out['ok'])
        self.assertTrue(out['exists'])
        self.assertTrue(out['unique'])
        self.assertTrue(out['visible'])
        self.assertEqual(out['count'], 1)
        self.assertEqual(out['alias'], '登录按钮')

    def test_locator_matches_what_the_generator_writes(self):
        """弹窗里的那条，必须和生成时用的完全一致（同一口径，不另写判断）。"""
        target = {'candidates': [role_candidate(1), text_candidate(2)]}
        out = self._run(target, FakeLocator(1, [{'index': 0, 'visible': True}]))
        self.assertEqual(out['code'], emit._locator_info(target, 'playwright-ts')['locator'])
        self.assertEqual(out['kind'], 'role')
        self.assertEqual(out['mode'], 'unique')

    def test_many_matches_is_not_unique(self):
        target = {'candidates': [text_candidate(2)]}
        locator = FakeLocator(2, [{'index': 0, 'visible': True}, {'index': 1, 'visible': False}])
        out = self._run(target, locator)
        self.assertTrue(out['ok'])
        self.assertTrue(out['exists'])
        self.assertFalse(out['unique'])
        self.assertEqual(out['count'], 2)
        # 当前用的是第几个，画框也要画在同一个上
        self.assertEqual(locator.drawn_with, out['index'])

    def test_missing_element_reports_not_exists(self):
        target = {'candidates': [role_candidate(1)]}
        locator = FakeLocator(0)
        out = self._run(target, locator)
        self.assertTrue(out['ok'])
        self.assertFalse(out['exists'])
        self.assertFalse(out['unique'])
        self.assertEqual(out['count'], 0)
        self.assertIsNone(locator.drawn_with)  # 0 个就不用画了

    def test_chosen_candidate_wins(self):
        """用户亲手挑过的候选，生成和弹窗都得跟着走。"""
        target = {'candidates': [role_candidate(1), text_candidate(3)],
                  'chosen': {'desc': "getByText('登录')", 'index': 1}}
        out = self._run(target, FakeLocator(3, [{'index': 0, 'visible': True},
                                                {'index': 1, 'visible': True},
                                                {'index': 2, 'visible': True}]))
        self.assertEqual(out['kind'], 'text')
        self.assertEqual(out['index'], 1)
        self.assertEqual(out['count'], 3)

    def test_chosen_multi_candidate_reports_its_index(self):
        """手动选了「第 2 个」：弹层要在行上标出来，否则用户看不出自己选了什么。"""
        target = {'candidates': [text_candidate(3)],
                  'chosen': {'desc': "getByText('登录')", 'index': 1}}
        out = self._run(target, FakeLocator(3, [{'index': 0, 'visible': True},
                                                {'index': 1, 'visible': True},
                                                {'index': 2, 'visible': True}]))
        self.assertEqual(out['chosen'], "getByText('登录')")
        self.assertEqual(out['chosen_index'], 1)

    def test_chosen_unique_candidate_has_no_index(self):
        """唯一命中的候选没有「第几个」：这里给 0 会让界面写成「第 1 个」。"""
        target = {'candidates': [role_candidate(1)],
                  'chosen': {'desc': "getByRole('button', { name: '登录' })", 'index': None}}
        out = self._run(target, FakeLocator(1, [{'index': 0, 'visible': True}]))
        self.assertEqual(out['chosen'], "getByRole('button', { name: '登录' })")
        self.assertIsNone(out['chosen_index'])

    def test_no_frame_reports_reason(self):
        target = {'candidates': [role_candidate(1)]}
        out = self._run(target, FakeLocator(1), frame=None)
        self.assertFalse(out['ok'])
        self.assertEqual(out['reason'], 'no_frame')

    def test_frame_lost_maps_to_reason(self):
        target = {'candidates': [role_candidate(1)]}
        out = self._run(target, FakeLocator(1, error=RuntimeError('Target closed')))
        self.assertFalse(out['ok'])
        self.assertEqual(out['reason'], 'frame_lost')

    def test_no_target_is_not_an_error_to_hide(self):
        out = self._run({}, FakeLocator(1))
        self.assertFalse(out['ok'])
        self.assertEqual(out['reason'], 'no_target')

    def test_page_gone_is_surfaced(self):
        """录制时就翻页走了的步骤：结论要带上这个标记，别让用户以为是定位坏了。"""
        target = {'candidates': [role_candidate(0)], 'page_gone': True, 'unverified': True}
        out = self._run(target, FakeLocator(0))
        self.assertTrue(out['page_gone'])
        self.assertFalse(out['exists'])

    def test_candidates_are_filtered_by_framework(self):
        """两套候选混在一起会列十几条，用户对不上号：只给当前框架那一组。"""
        target = {'candidates': [role_candidate(1), text_candidate(2), rf_candidate()]}
        pw = self._run(target, FakeLocator(1, [{'index': 0, 'visible': True}]))
        self.assertEqual([row['kind'] for row in pw['candidates']], ['role', 'text'])
        robot = self._run(target, FakeLocator(1, [{'index': 0, 'visible': True}]),
                          framework='robot-selenium')
        self.assertEqual([row['kind'] for row in robot['candidates']], ['rf_xpath'])

    def test_adopted_candidate_is_marked_once(self):
        target = {'candidates': [role_candidate(1), text_candidate(2)]}
        out = self._run(target, FakeLocator(1, [{'index': 0, 'visible': True}]))
        adopted = [row for row in out['candidates'] if row['adopted']]
        self.assertEqual(len(adopted), 1)
        self.assertEqual(adopted[0]['kind'], 'role')


class ManualPickTest(unittest.TestCase):
    """手动选候选：弹层里点一行就用它。

    和「选第几个匹配」不是一回事——这里选的是「这条候选」，它本来就唯一命中，
    所以 index 必须留空。编一个 0 出去，生成时会写成 .nth(0)。
    """

    def test_chosen_unique_candidate_has_no_index(self):
        target = {'candidates': [role_candidate(1)],
                  'chosen': {'desc': "getByRole('button', { name: '登录' })", 'index': None}}
        cand, index, mode = emit._pick_locator(target, 'playwright-ts')
        self.assertEqual(cand['kind'], 'role')
        self.assertIsNone(index)
        self.assertEqual(mode, 'chosen')

    def test_chosen_multi_candidate_keeps_index(self):
        target = {'candidates': [text_candidate(3)],
                  'chosen': {'desc': "getByText('登录')", 'index': 2}}
        cand, index, mode = emit._pick_locator(target, 'playwright-ts')
        self.assertEqual(mode, 'chosen')
        self.assertEqual(index, 2)

    def test_chosen_dead_candidate_falls_back(self):
        # 手选的那条此刻命不中（count=0）：不能采用，否则生成一条必错的定位。
        # 落回自动挑选，界面上「存在·唯一」和真正写进脚本的东西才是同一个。
        target = {'candidates': [role_candidate(1), text_candidate(0)],
                  'chosen': {'desc': "getByText('登录')", 'index': None}}
        cand, _, mode = emit._pick_locator(target, 'playwright-ts')
        self.assertEqual(cand['kind'], 'role')
        self.assertEqual(mode, 'unique')

    def test_stale_index_falls_back_when_matches_shrink(self):
        # 当初选的是「第 3 个」，页面现在只剩 1 个匹配：那个序号已经指向别人了，
        # 不能因为 count 变成 1 就把它当成「用户选的唯一候选」照用。
        target = {'candidates': [text_candidate(1)],
                  'chosen': {'desc': "getByText('登录')", 'index': 2}}
        cand, _, mode = emit._pick_locator(target, 'playwright-ts')
        self.assertEqual(mode, 'unique')
        self.assertEqual(cand['kind'], 'text')

    def test_chosen_from_other_framework_ignored(self):
        # 切过框架之后，另一套候选池里的 desc 不能再生效。
        target = {'candidates': [rf_candidate()],
                  'chosen': {'desc': "getByRole('button', { name: '登录' })", 'index': None}}
        cand, _, mode = emit._pick_locator(target, 'robot-selenium')
        self.assertEqual(cand['kind'], 'rf_xpath')
        self.assertEqual(mode, 'unique')


class ReplayUsesChosenTest(unittest.TestCase):
    """回放必须和生成选同一条候选。

    真实故障：第 60 步界面显示「node-stats 第 2 个」，回放却还跑录制时的
    `getByText('8/27')`——8/27 是会变的统计值，页面刷新后再也找不到，于是
    「明明换了定位还是报错」。根因是 choose_locator 只读 primary，从不看 chosen。
    """

    @staticmethod
    def _target(cands, chosen=None, primary=None):
        target = {'candidates': cands}
        if chosen is not None:
            target['chosen'] = chosen
        if primary is not None:
            target['primary'] = primary
        return target

    def test_replay_uses_chosen_multi_candidate(self):
        target = self._target([text_candidate(29)],
                              chosen={'desc': "getByText('登录')", 'index': 1},
                              primary=role_candidate(1))
        picked = replay.choose_locator(target, 'playwright-ts')
        self.assertEqual(picked['desc'], "getByText('登录')")
        self.assertEqual(picked['index'], 1)

    def test_replay_uses_chosen_unique_candidate(self):
        target = self._target([role_candidate(1)],
                              chosen={'desc': "getByRole('button', { name: '登录' })",
                                      'index': None})
        picked = replay.choose_locator(target, 'playwright-ts')
        self.assertEqual(picked['kind'], 'role')
        self.assertIsNone(picked['index'])

    def test_replay_falls_back_to_primary_without_chosen(self):
        target = self._target([role_candidate(1), text_candidate(3)],
                              primary=role_candidate(1))
        picked = replay.choose_locator(target, 'playwright-ts')
        self.assertEqual(picked['kind'], 'role')

    def test_replay_ignores_dead_chosen(self):
        """手选的那条 count=0 说明元素已经不在了，照用只会必错。"""
        target = self._target([role_candidate(1), text_candidate(0)],
                              chosen={'desc': "getByText('登录')", 'index': None},
                              primary=role_candidate(1))
        picked = replay.choose_locator(target, 'playwright-ts')
        self.assertEqual(picked['kind'], 'role')

    def test_replay_ignores_chosen_from_other_framework(self):
        target = self._target([rf_candidate()],
                              chosen={'desc': "getByRole('button', { name: '登录' })",
                                      'index': None})
        picked = replay.choose_locator(target, 'robot-selenium')
        self.assertEqual(picked['kind'], 'rf_xpath')

    def test_replay_and_emit_pick_the_same(self):
        """同一个 target，两条路必须落到同一条——这是「界面显示 A、回放跑 B」的护栏。"""
        cases = [
            ([text_candidate(29)], {'desc': "getByText('登录')", 'index': 1}, None),
            ([role_candidate(1)],
             {'desc': "getByRole('button', { name: '登录' })", 'index': None}, None),
            ([role_candidate(1), text_candidate(0)],
             {'desc': "getByText('登录')", 'index': None}, role_candidate(1)),
        ]
        for cands, chosen, primary in cases:
            target = self._target(cands, chosen, primary)
            picked = replay.choose_locator(target, 'playwright-ts')
            cand, index, _mode = emit._pick_locator(target, 'playwright-ts')
            self.assertEqual(picked['desc'], cand['desc'])
            # 唯一匹配时序号不参与定位（count==1 不会 .nth()），报告里 0 和 None 等价。
            if (picked.get('count') or 0) > 1:
                self.assertEqual(picked.get('index'), index)


class ClearChosenTest(unittest.TestCase):
    """取消手动指定要能回到自动挑选，否则挑错一次只能重新拾取（换别名，断言全要改）。"""

    def test_clear_removes_chosen(self):
        import threading
        session = RecordingSession.__new__(RecordingSession)
        session._steps = [{'no': 1, 'target': {'alias': 'a',
                                               'chosen': {'desc': 'x', 'index': None}}}]
        session._lock = threading.Lock()
        session._snapshot_now = lambda: {}
        with patch.object(RecordingSession, 'snapshot', lambda self: {}):
            session._clear_chosen_now(1)
        self.assertNotIn('chosen', session._steps[0]['target'])


if __name__ == '__main__':
    unittest.main()
