# -*- coding: utf-8 -*-
"""AI 自动分组：切段、校验、修正，以及把结果落回流程。

真正要守住的两条：
1. **覆盖必须严格**——不重不漏。分组是在改用户的流程，漏一步或重一步都比「不分组」糟。
2. **不能切在「点击 → 新标签页」中间**，切了标签页切换就挂在前一段外面。
   `call` 反而**要能包进段里**：段是折叠不是动作，组里套一次调用完全正常。

模型那一层用假的池子喂固定 JSON，不打网络；真实效果另外实测（见工作日志）。
"""
import threading
import unittest

from app.services.recording import grouping
from app.services.recording.session import RecordingError, RecordingSession


def step(no, kind='click', alias=None, value=None):
    return {
        'no': no, 'type': kind, 'value': value, 'text': None, 'page_index': 0,
        'target': ({'alias': alias, 'snap': {}, 'candidates': [], 'primary': None,
                    'status': 'unique'} if alias else None),
    }


STEPS = [
    step(1, 'goto'),
    step(2, 'fill', '用户名', 'admin'),
    step(3, 'click', '登录'),
    step(4, 'click', '查询'),
    step(5, 'wait', '结果表'),
    step(6, 'click', '导出'),
]


def make_session(steps=None):
    session = RecordingSession.__new__(RecordingSession)
    session.id = 'test-grouping'
    session.base_url = 'http://example.test'
    session.status = 'recording'
    session.error = None
    session.workspace = None
    session._lock = threading.RLock()
    session._steps = [dict(s) for s in (steps or STEPS)]
    session._actions = {}
    session._groups = {}
    session._group_seq = 0
    session._actions_error = None
    session._picks = []
    session._alias_keys = {}
    session._pick = False
    session._paused = False
    session._panel_page = None
    session._panel_hwnd = 0
    session._browser = None
    session._storage_state = None
    session._ask = None
    session._schedule_hud = lambda: None
    return session


def groups_of(steps, *ranges):
    """按 [(from, to, name), ...] 造模型回复。"""
    return [{'from': a, 'to': b, 'name': name, 'desc': ''} for a, b, name in ranges]


class SegmentRunsTest(unittest.TestCase):
    def test_plain_run(self):
        runs = grouping.segment_runs(STEPS)
        self.assertEqual([[1, 2, 3, 4, 5, 6]], [[s['no'] for s in r] for r in runs])

    def test_call_stays_inside_run(self):
        """段只是折叠：已封装的调用可以留在段里，生成时就是函数里再调一个函数。"""
        steps = [step(1), step(2, 'call'), step(3), step(4)]
        runs = grouping.segment_runs(steps)
        self.assertEqual([[1, 2, 3, 4]], [[s['no'] for s in r] for r in runs])

    def test_new_page_stays_with_previous(self):
        """「点击 → 新标签页」是一对：切开就没法封，必须留在一段里。"""
        steps = [step(1), step(2), step(3, 'new_page'), step(4), step(5)]
        runs = grouping.segment_runs(steps)
        # new_page 跟着它的前一步收尾，所以第 3 步留在前一段，后面的段从第 4 步起。
        self.assertEqual([[1, 2, 3], [4, 5]], [[s['no'] for s in r] for r in runs])

    def test_leading_new_page_does_not_crash(self):
        runs = grouping.segment_runs([step(1, 'new_page'), step(2)])
        self.assertEqual([[1], [2]], [[s['no'] for s in r] for r in runs])


class UngroupedRunsTest(unittest.TestCase):
    """AI 自动分组只能碰没分过组的步骤：已有分组把未分组步骤隔开。"""

    def test_all_ungrouped(self):
        runs = grouping.ungrouped_runs(STEPS)
        self.assertEqual([[1, 2, 3, 4, 5, 6]], [[s['no'] for s in r] for r in runs])

    def test_grouped_steps_split_runs(self):
        steps = [dict(s) for s in STEPS]
        steps[1]['group'] = 'g1'
        steps[2]['group'] = 'g1'
        runs = grouping.ungrouped_runs(steps)
        self.assertEqual([[1], [4, 5, 6]], [[s['no'] for s in r] for r in runs])

    def test_fully_grouped_returns_nothing(self):
        steps = [dict(s, group='g1') for s in STEPS]
        self.assertEqual([], grouping.ungrouped_runs(steps))

    def test_new_page_stays_with_ungrouped_previous(self):
        steps = [step(1), step(2), step(3, 'new_page'), step(4), step(5)]
        runs = grouping.ungrouped_runs(steps)
        self.assertEqual([[1, 2, 3], [4, 5]], [[s['no'] for s in r] for r in runs])

    def test_new_page_after_grouped_step_is_skipped_too(self):
        """前一步已经分组时，它的 new_page 也不能留给 AI。"""
        steps = [step(1), step(2), step(3, 'new_page'), step(4), step(5)]
        steps[1]['group'] = 'g1'
        runs = grouping.ungrouped_runs(steps)
        self.assertEqual([[1], [4, 5]], [[s['no'] for s in r] for r in runs])

    def test_grouped_new_page_excludes_its_opener(self):
        """异常数据兜底：new_page 自己有分组时，打开它的那一步也不能被 AI 圈走。"""
        steps = [step(1), step(2), step(3, 'new_page'), step(4), step(5)]
        steps[2]['group'] = 'g1'
        runs = grouping.ungrouped_runs(steps)
        self.assertEqual([[1], [4, 5]], [[s['no'] for s in r] for r in runs])


class NormalizeTest(unittest.TestCase):
    def test_adjacent_groups_are_not_merged(self):
        """回归：曾经把「首尾相接」也当成重叠合并，10 段被并成 1 段 30 步。"""
        out = grouping.normalize(groups_of(STEPS, (1, 2, '登录'), (3, 4, '查询'),
                                           (5, 6, '等待导出')), STEPS)
        self.assertEqual([(1, 2), (3, 4), (5, 6)], [(g['from'], g['to']) for g in out])
        self.assertEqual(['登录', '查询', '等待导出'], [g['name'] for g in out])

    def test_overlap_merged(self):
        out = grouping.normalize(groups_of(STEPS, (1, 3, '登录'), (3, 4, '查询'),
                                           (5, 6, '导出')), STEPS)
        self.assertEqual([(1, 4), (5, 6)], [(g['from'], g['to']) for g in out])
        self.assertEqual('登录', out[0]['name'], '合并后保留前一段的名字')

    def test_gap_filled_into_previous(self):
        out = grouping.normalize(groups_of(STEPS, (1, 2, '甲'), (5, 6, '乙')), STEPS)
        self.assertEqual([(1, 4), (5, 6)], [(g['from'], g['to']) for g in out])

    def test_missing_head_and_tail_extended(self):
        out = grouping.normalize(groups_of(STEPS, (2, 4, '甲')), STEPS)
        self.assertEqual([(1, 6)], [(g['from'], g['to']) for g in out])

    def test_single_step_group_merged(self):
        out = grouping.normalize(groups_of(STEPS, (1, 2, '甲'), (3, 3, '乙'), (4, 6, '丙')), STEPS)
        self.assertEqual([(1, 3), (4, 6)], [(g['from'], g['to']) for g in out])

    def test_no_upper_limit(self):
        """刻意不设段长上限：模型偶尔并得很大，预览名单里一眼能看见。

        以前这里会抛「超过上限」逼着重试，白等十几秒，而用户本来就能取消勾选。
        现在只保证覆盖，长度交给用户判断。
        """
        steps = [step(i) for i in range(1, 21)]
        out = grouping.normalize(groups_of(steps, (1, 20, '全流程')), steps)
        self.assertEqual([(1, 20)], [(g['from'], g['to']) for g in out])

    def test_unknown_numbers_ignored(self):
        out = grouping.normalize([{'from': 99, 'to': 100, 'name': 'x'},
                                  {'from': 1, 'to': 6, 'name': '全流程'}], STEPS)
        self.assertEqual([(1, 6)], [(g['from'], g['to']) for g in out])

    def test_empty_reply_rejected(self):
        with self.assertRaises(grouping.NamingError):
            grouping.normalize([], STEPS)

    def test_boundary_on_new_page_moves_left(self):
        """切在「点击 → 新标签页」中间时，把新标签页让给前一段。"""
        steps = [step(1), step(2), step(3, 'new_page'), step(4), step(5), step(6)]
        out = grouping.normalize(groups_of(steps, (1, 2, '甲'), (3, 6, '乙')), steps)
        self.assertEqual([(1, 3), (4, 6)], [(g['from'], g['to']) for g in out])

    def test_missing_name_falls_back(self):
        out = grouping.normalize([{'from': 1, 'to': 6, 'name': ''}], STEPS)
        self.assertEqual('未命名动作', out[0]['name'])

    def test_counts_reported(self):
        out = grouping.normalize(groups_of(STEPS, (1, 2, '甲'), (3, 6, '乙')), STEPS)
        self.assertEqual([2, 4], [g['count'] for g in out])


class CheckGroupsTest(unittest.TestCase):
    def test_ok(self):
        out = grouping.check_groups(groups_of(STEPS, (1, 3, '登录'), (4, 6, '查询导出')), STEPS)
        self.assertEqual(2, len(out))
        self.assertEqual('登录', out[0]['name'])

    def test_overlap_rejected(self):
        with self.assertRaises(grouping.NamingError):
            grouping.check_groups(groups_of(STEPS, (1, 4, '甲'), (3, 6, '乙')), STEPS)

    def test_single_step_rejected(self):
        with self.assertRaises(grouping.NamingError):
            grouping.check_groups(groups_of(STEPS, (1, 1, '甲')), STEPS)

    def test_call_inside_accepted(self):
        steps = [step(1), step(2, 'call'), step(3)]
        out = grouping.check_groups(groups_of(steps, (1, 3, '登录')), steps)
        self.assertEqual(1, len(out))
        self.assertEqual((1, 3), (out[0]['from'], out[0]['to']))

    def test_empty_name_rejected(self):
        with self.assertRaises(grouping.NamingError):
            grouping.check_groups([{'from': 1, 'to': 2, 'name': ''}], STEPS)

    def test_missing_step_rejected(self):
        with self.assertRaises(grouping.NamingError):
            grouping.check_groups(groups_of(STEPS, (1, 2, '甲'), (5, 99, '乙')), STEPS)

    def test_existing_group_rejected(self):
        steps = [dict(s) for s in STEPS]
        steps[1]['group'] = 'g1'
        steps[2]['group'] = 'g1'
        with self.assertRaises(grouping.NamingError) as ctx:
            grouping.check_groups(groups_of(STEPS, (1, 3, '甲')), steps)
        self.assertIn('已经分过组', str(ctx.exception))
        out = grouping.check_groups(groups_of(STEPS, (4, 6, '查询')), steps)
        self.assertEqual([(4, 6)], [(g['from'], g['to']) for g in out])


class ApplyTest(unittest.TestCase):
    def test_marks_steps_without_touching_them(self):
        """落地方案只是打标记：步骤一步不动，编号不变，也不生成动作。"""
        session = make_session()
        data = session.mark_groups(groups_of(STEPS, (1, 3, '登录'), (4, 6, '查询导出')))
        self.assertEqual(6, len(data['steps']))
        self.assertEqual([1, 2, 3, 4, 5, 6], [s['no'] for s in data['steps']])
        self.assertEqual([], data['actions'], '分组不该建动作')
        self.assertEqual([(1, 3, '登录'), (4, 6, '查询导出')],
                         [(g['from'], g['to'], g['name']) for g in data['groups']])
        self.assertEqual(['g1', 'g1', 'g1', 'g2', 'g2', 'g2'],
                         [s.get('group') for s in data['steps']])

    def test_call_can_live_inside_group(self):
        steps = [step(1), step(2, 'call'), step(3)]
        session = make_session(steps)
        data = session.mark_groups(groups_of(steps, (1, 3, '含调用的段')))
        self.assertEqual(['g1', 'g1', 'g1'], [s.get('group') for s in data['steps']])
        self.assertEqual('call', data['steps'][1]['type'], '调用本身不动')

    def test_partial_group_leaves_rest_alone(self):
        session = make_session()
        data = session.mark_groups(groups_of(STEPS, (2, 4, '中间段')))
        self.assertEqual([None, 'g1', 'g1', 'g1', None, None],
                         [s.get('group') for s in data['steps']])
        self.assertEqual([(2, 4)], [(g['from'], g['to']) for g in data['groups']])

    def test_rejects_broken_range(self):
        session = make_session()
        with self.assertRaises(RecordingError):
            session.mark_groups([{'from': 1, 'to': 9, 'name': '越界'}])

    def test_mark_groups_keeps_existing_groups(self):
        """AI 分组只给未分组步骤打标记，用户手动分的组原样保留。"""
        session = make_session()
        session.mark_group([1, 2], '登录')
        data = session.mark_groups(groups_of(STEPS, (3, 4, '查询'), (5, 6, '导出')))
        self.assertEqual([(1, 2, '登录'), (3, 4, '查询'), (5, 6, '导出')],
                         [(g['from'], g['to'], g['name']) for g in data['groups']])
        self.assertEqual(['g1', 'g1', 'g2', 'g2', 'g3', 'g3'],
                         [s.get('group') for s in data['steps']])

    def test_mark_groups_rejects_overwriting_existing_group(self):
        """方案生成后用户又手动分了组：整批拒绝，已有分组和步骤一步不动。"""
        session = make_session()
        session.mark_group([1, 2], '登录')
        with self.assertRaises(RecordingError) as ctx:
            session.mark_groups(groups_of(STEPS, (2, 4, '查询'), (5, 6, '导出')))
        self.assertIn('已经分过组', str(ctx.exception))
        self.assertEqual([(1, 2, '登录')],
                         [(g['from'], g['to'], g['name']) for g in session.groups_snapshot()])
        self.assertEqual(['g1', 'g1', None, None, None, None],
                         [s.get('group') for s in session.snapshot()['steps']])

    def test_rejects_non_contiguous(self):
        session = make_session()
        with self.assertRaises(RecordingError):
            session.mark_group([1, 2, 4], '断开的')

    def test_rejects_splitting_new_page_pair(self):
        steps = [step(1), step(2), step(3, 'new_page'), step(4)]
        session = make_session(steps)
        with self.assertRaises(RecordingError):
            session.mark_group([3, 4], '切换起头')
        with self.assertRaises(RecordingError):
            session.mark_group([1, 2], '把切换留在外面')

    def test_absorb_one_step_extends_group(self):
        """把紧挨着段的下一步并进来：范围 = 原段 + 这一步，名字沿用。

        前端「并入相邻段」就是按这个调用：拖拽只在「左右邻居同属一段」时认归属，
        段尾/段首/1 步的段都落不进去，所以端点得靠再圈一次范围补上。
        """
        session = make_session()
        session.mark_group([1, 2, 3], '登录')
        data = session.mark_group([1, 2, 3, 4], '登录')
        self.assertEqual(1, len(data['groups']), '并入后仍然只是一段')
        self.assertEqual((1, 4), (data['groups'][0]['from'], data['groups'][0]['to']))
        self.assertEqual('登录', data['groups'][0]['name'])
        self.assertEqual(['g2'] * 4, [s.get('group') for s in data['steps'][:4]],
                         '整段换成同一个新 gid，不留两条并存的标记')

    def test_rename_keeps_members(self):
        session = make_session()
        session.mark_group([1, 2, 3], '登录')
        data = session.rename_group('g1', name='账号登录')
        self.assertEqual('账号登录', data['groups'][0]['name'])
        self.assertEqual(3, data['groups'][0]['count'])

    def test_clear_group_keeps_steps(self):
        session = make_session()
        session.mark_group([1, 2, 3], '登录')
        data = session.clear_group('g1')
        self.assertEqual(6, len(data['steps']))
        self.assertEqual([], data['groups'])
        self.assertEqual([None] * 6, [s.get('group') for s in data['steps']])

    def test_dragged_step_leaves_group(self):
        """把段中间的步骤拖出去：原来的段收缩，不会留下一个带洞的组。"""
        session = make_session()
        session.mark_group([1, 2, 3], '登录')
        session.move_step_to(2, 5)
        data = session.snapshot()
        ids = [s.get('group') for s in data['steps']]
        self.assertEqual(2, ids.count('g1'), '原来的段收缩到剩两步')
        self.assertIsNone(ids[-1], '被拖出去的那一步不再属于这个段')

    def test_dropped_into_group_adopts_it(self):
        """拖进某一段中间：左右邻居同属一段，它就跟过去，而不是把段从中间撕开。"""
        session = make_session()
        session.mark_group([1, 2], '登录')
        session.mark_group([4, 5, 6], '查询')
        session.move_step_to(3, 4)
        data = session.snapshot()
        ids = [s.get('group') for s in data['steps']]
        self.assertEqual(['g1', 'g1', 'g2', 'g2', 'g2', 'g2'], ids)


class PlanTest(unittest.TestCase):
    class FakePool(object):
        def __init__(self, reply):
            self.reply = reply
            self.prompts = []

        def ask(self, system, prompt, timeout=None):
            self.prompts.append(prompt)
            return self.reply if isinstance(self.reply, str) else str(self.reply)

    def test_parses_pool_reply(self):
        pool = self.FakePool('{"groups":[{"from":1,"to":3,"name":"登录"},'
                             '{"from":4,"to":6,"name":"查询导出"}]}')
        out = grouping.plan(STEPS, pool=pool)
        self.assertEqual([(1, 3), (4, 6)], [(g['from'], g['to']) for g in out])
        self.assertIn('点击「登录」', pool.prompts[0])

    def test_retries_once_then_fails(self):
        steps = [step(i) for i in range(1, 13)]
        # 给一个「没有任何可用分组」的回复：这仍然要重试一次，第二次还不行就失败。
        pool = self.FakePool('{"groups":[]}')
        with self.assertRaises(grouping.NamingError) as ctx:
            grouping.plan(steps, pool=pool)
        self.assertIn('没有给出可用的分组', str(ctx.exception))
        # 第二次带上「上一次没覆盖全」的提醒，仍然不行就报错，不交半份结果。
        self.assertEqual(2, len(pool.prompts))
        self.assertIn('没有覆盖全部步骤', pool.prompts[1])

    def test_prompt_asks_for_four_to_twelve_steps(self):
        """粒度是产品决定：4~12 步是「名字还说得清」与「正文够短」的折中。

        实测 74 步同一条流程：2~6 步出 27 段（太碎），8~16 步出 7 段但名字开始失真
        （16 步的段叫「验证导入资产结果」）。4~12 是对照后的挡位，别再随手改。
        """
        self.assertIn('4~12 步', grouping.SYSTEM)

    def test_digest_joins_new_page_into_previous(self):
        steps = [step(1, 'click', '打开'), step(2, 'new_page')]
        text = grouping.digest(steps)
        self.assertNotIn('2. ', text)
        self.assertIn('并在新标签页打开', text)


class InternalRefTest(unittest.TestCase):
    """录制出来的步骤上挂着 `_frame` / `_doc`（Playwright 的 Frame / Document）。

    这两个字段是给拾取和合并判断用的，`public_step()` 会把下划线开头的键过滤掉，
    所以快照和存档一直没暴露问题。但分组/起名以前是**直接 deepcopy 原始步骤**，
    于是顺着 `_frame` 把 Frame 内部的对象也拷了进去，接口报
    「服务器内部错误：cannot pickle '_queue.SimpleQueue' object」。

    复现时用一个真的 SimpleQueue 当替身：它和真 Frame 一样不可序列化，
    只要代码里还有裸 deepcopy，这里就会失败。
    """

    def _session_with_refs(self):
        import queue
        steps = [step(1, 'goto'), step(2, 'click', '登录')]
        steps[1]['_frame'] = queue.SimpleQueue()
        steps[1]['_doc'] = object()
        return make_session(steps)

    def test_grouping_ignores_internal_refs(self):
        out = self._session_with_refs().steps_for_grouping()
        self.assertEqual([1, 2], [s['no'] for s in out])
        self.assertNotIn('_frame', out[1])
        self.assertNotIn('_doc', out[1])
        # 业务字段要还在：分组靠 alias / snap / type 说话。
        self.assertEqual('登录', out[1]['target']['alias'])

    def test_naming_ignores_internal_refs(self):
        out = self._session_with_refs().steps_for_naming([2])
        self.assertEqual([2], [s['no'] for s in out])
        self.assertNotIn('_frame', out[0])

    def test_returned_steps_are_independent_copies(self):
        """仍然要是深拷贝：读的时候录制线程可能正在改同一个 dict。"""
        session = self._session_with_refs()
        out = session.steps_for_grouping()
        out[1]['target']['alias'] = '改过了'
        self.assertEqual('登录', session._steps[1]['target']['alias'])


if __name__ == '__main__':
    unittest.main()
