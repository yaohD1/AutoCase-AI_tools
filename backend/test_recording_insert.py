"""中间插一步：手动补点击/输入，和「就地续录」把新步骤落在锚点后面。

两种补录解决的是同一个痛点——录完发现中间漏了一步，只能补到末尾再拖过去，
步骤一长就拖不准。它们分工不同：
- 已经停止录制：用「插入点击 / 输入」，元素靠拾取，这一步不会真的在页面上执行；
- 还在录制：用「从这一步之后继续录制」，接下来录到的动作长在这里。

两件事都必须守住：不许把「点击 → 标签页切换」拆开（那一步的绑定会断），
以及锚点不能用编号（插入/删除都会重编号，编号一变就指错步骤）。
"""
import tempfile
import unittest
from pathlib import Path

from app.services.recording import ir
from app.services.recording.session import RecordingError, RecordingSession


def _target(text, tag='span'):
    step_target = ir.make_target(
        {'tag': tag, 'text': text}, [],
        {'kind': 'role', 'desc': "getByRole('%s', name='%s')" % (tag, text), 'count': 1},
        'unique')
    step_target['alias'] = text
    return step_target


class _Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.ws = Path(self.tmp.name)
        (self.ws / '.assets').mkdir(parents=True, exist_ok=True)

    def tearDown(self):
        self.tmp.cleanup()

    def session(self, steps=None, picks=None):
        session = RecordingSession('http://example.test/', workspace=str(self.ws))
        session._steps = steps or []
        session._picks = picks or []
        return session

    def step(self, step_type='click', no=1, text='提交'):
        step = ir.make_step(step_type, no=no, target=_target(text), label=text,
                            page_index=0)
        return step

    def fill_session(self):
        return self.session([self.step(no=1), self.step(no=2, text='保存'),
                             self.step(no=3, text='关闭')])


class ActionInsertTest(_Base):
    def test_insert_click_in_the_middle(self):
        session = self.fill_session()
        session.add_action_step({'type': 'click', 'target_alias': '保存'}, after_no=1)
        steps = session._steps
        self.assertEqual([s['no'] for s in steps], [1, 2, 3, 4])
        self.assertEqual(steps[1]['type'], 'click')
        self.assertEqual(steps[1]['target']['alias'], '保存')
        self.assertEqual(steps[1]['source'], 'manual')
        # 和录制的点击一致：默认带「先等可见」。
        self.assertEqual(steps[1]['settle'], {'timeout': 5})

    def test_append_when_no_anchor(self):
        session = self.fill_session()
        session.add_action_step({'type': 'click', 'target_alias': '关闭'})
        self.assertEqual(session._steps[-1]['target']['alias'], '关闭')
        self.assertEqual(session._steps[-1]['no'], 4)

    def test_insert_fill_keeps_value(self):
        session = self.fill_session()
        session.add_action_step({'type': 'fill', 'target_alias': '保存', 'value': 'admin'},
                                after_no=2)
        step = session._steps[2]
        self.assertEqual(step['type'], 'fill')
        self.assertEqual(step['value'], 'admin')
        # 输入没有「先等可见」这层语义，不该凭空多一个 settle。
        self.assertNotIn('settle', step)

    def test_empty_value_means_clear(self):
        # 空串是合法值：回放时把输入框清空，和录制时删空一次是同一件事。
        session = self.fill_session()
        session.add_action_step({'type': 'fill', 'target_alias': '保存', 'value': ''}, after_no=1)
        self.assertEqual(session._steps[1]['value'], '')

    def test_missing_value_defaults_to_empty(self):
        session = self.fill_session()
        session.add_action_step({'type': 'fill', 'target_alias': '保存'}, after_no=1)
        self.assertEqual(session._steps[1]['value'], '')

    def test_reject_bad_type(self):
        session = self.fill_session()
        # 空值 / None 落回默认的 click（前端不传就是点击），真正要挡的是别的步骤类型。
        for kind in ('select', 'goto', 'press'):
            with self.assertRaises(RecordingError):
                session.add_action_step({'type': kind, 'target_alias': '保存'}, after_no=1)

    def test_reject_missing_target(self):
        session = self.fill_session()
        with self.assertRaises(RecordingError):
            session.add_action_step({'type': 'click', 'target_alias': ''}, after_no=1)
        with self.assertRaises(RecordingError):
            session.add_action_step({'type': 'click', 'target_alias': '页面上没有这个名字'},
                                    after_no=1)

    def test_reject_overlong_value(self):
        session = self.fill_session()
        with self.assertRaises(RecordingError):
            session.add_action_step({'type': 'fill', 'target_alias': '保存',
                                     'value': 'x' * 501}, after_no=1)

    def test_target_is_copied_not_shared(self):
        """拾取对象还挂在 _picks 上，共享同一个 dict 会连带改掉拾取记录。"""
        pick = {'target': _target('保存'), '_frame': None, 'page_index': 0, 'seq': 1}
        session = self.session([self.step(no=1)], picks=[pick])
        session.add_action_step({'type': 'click', 'target_alias': '保存'}, after_no=1)
        session._steps[1]['target']['alias'] = '改过'
        self.assertEqual(pick['target']['alias'], '保存')

    def test_page_index_follows_target(self):
        """元素是在第 2 个标签页上拾的：步骤要跟着走，否则生成时会写到错的页上。"""
        pick = {'target': _target('保存'), '_frame': None, 'page_index': 2, 'seq': 1}
        session = self.session([self.step(no=1)], picks=[pick])
        session.add_action_step({'type': 'click', 'target_alias': '保存'}, after_no=1)
        self.assertEqual(session._steps[1]['page_index'], 2)

    def test_never_split_click_and_new_page(self):
        """after_no 指着一个「点击 → 标签页切换」，只能插到这一对之后。"""
        click = self.step(no=1)
        new_page = ir.make_step('new_page', no=2, page_index=1)
        tail = self.step(no=3, text='关闭')
        session = self.session([click, new_page, tail])
        session.add_action_step({'type': 'click', 'target_alias': '提交'}, after_no=1)
        self.assertEqual([s['type'] for s in session._steps],
                         ['click', 'new_page', 'click', 'click'])


class DuplicateStepTest(_Base):
    """复制这一步：把已有步骤照抄一份插在它后面。

    起因是断言写起来麻烦：条件、等待、重试、下载校验口径都在字段里，想再插一条
    类似的就得回表单重填一遍。复制是「改两个字段再跑」最快的路径。

    三条底线：配置与定位状态原样带过去（同一页面同一时刻的结论）、副本和原步骤
    不共享对象（改副本不能把原件改了）、收尾和标签页切换不许复制。
    """

    def _assert_step(self, no=2):
        step = ir.make_step('assert', no=no, target=_target('提交'), page_index=0)
        step['intent'] = {'type': 'text_contains', 'target': '提交',
                          'value': '保存成功', 'seconds': 10}
        step['timeout'] = 10
        step['interval'] = 200
        step['reload'] = False
        step['text'] = '提交后出现「保存成功」'
        return step

    def test_copies_assert_right_after_source(self):
        session = self.session([self.step(no=1),
                                self._assert_step(no=2),
                                self.step(no=3, text='关闭')])
        session.duplicate_step(2)
        self.assertEqual([s['no'] for s in session._steps], [1, 2, 3, 4])
        copy = session._steps[2]
        self.assertEqual(copy['type'], 'assert')
        self.assertEqual(copy['intent'], {'type': 'text_contains', 'target': '提交',
                                          'value': '保存成功', 'seconds': 10})
        self.assertEqual(copy['timeout'], 10)
        self.assertEqual(copy['interval'], 200)
        self.assertEqual(copy['text'], '提交后出现「保存成功」')
        # 复制出来的是「手动插入」的步骤，和重新拾取一条同类步骤一致。
        self.assertEqual(copy['source'], 'manual')

    def test_copy_does_not_share_objects(self):
        session = self.session([self.step(no=1), self._assert_step(no=2)])
        src = session._steps[1]
        before = len(src['target']['candidates'])
        session.duplicate_step(2)
        copy = session._steps[2]
        copy['intent']['value'] = '被改过的期望'
        copy['target']['candidates'].clear()
        self.assertEqual(src['intent']['value'], '保存成功')
        self.assertEqual(len(src['target']['candidates']), before)

    def test_keeps_locator_state_but_drops_shot(self):
        session = self.session([self.step(no=1), self._assert_step(no=2)])
        src = session._steps[1]
        src['target']['status'] = 'ambiguous'
        src['target']['shot'] = 'shot-2-abc.png'
        session.duplicate_step(2)
        copy = session._steps[2]
        # 定位快照与状态照旧：同一页面同一时刻数出来的，没必要重新确认。
        self.assertEqual(copy['target']['status'], 'ambiguous')
        self.assertEqual(copy['target']['alias'], '提交')
        # 截图按原步骤号存，带过去会指向那一步的画面。
        self.assertNotIn('shot', copy['target'])

    def test_keeps_group_and_retry(self):
        first = self.step(no=1)
        first['group'] = 'g1'
        first['retry'] = {'times': 3, 'gap_ms': 500}
        second = self.step(no=2, text='保存')
        second['group'] = 'g1'
        session = self.session([first, second])
        session.duplicate_step(1)
        copy = session._steps[1]
        self.assertEqual(copy['retry'], {'times': 3, 'gap_ms': 500})
        self.assertEqual(copy['group'], 'g1')

    def test_download_expect_kept(self):
        """下载校验最典型：文件名 / 体积 / 行数 / 表头一整串，重填最费事。"""
        step = ir.make_step('download', no=1, target=_target('导出'))
        step['expect'] = {'name': '*.xlsx', 'min_bytes': 1024, 'parse': 'xlsx',
                          'min_rows': 40, 'min_rows_var': '', 'header_rows': 1,
                          'timeout': 60}
        session = self.session([step])
        session.duplicate_step(1)
        self.assertEqual(len(session._steps), 2)
        self.assertEqual(session._steps[1]['expect'], step['expect'])

    def test_never_split_click_and_new_page(self):
        """点击打开新标签页时，副本落在标签页切换之后，原配对不能被拆开。"""
        click = self.step(no=1)
        new_page = ir.make_step('new_page', no=2, page_index=1)
        tail = self.step(no=3, text='关闭')
        session = self.session([click, new_page, tail])
        session.duplicate_step(1)
        self.assertEqual([s['type'] for s in session._steps],
                         ['click', 'new_page', 'click', 'click'])

    def test_rejects_close_and_new_page(self):
        session = self.session([self.step(no=1),
                                ir.make_step('new_page', no=2, page_index=1),
                                ir.make_step('close', no=3)])
        for no in (2, 3):
            with self.assertRaises(RecordingError):
                session.duplicate_step(no)
        self.assertEqual(len(session._steps), 3)

    def test_unknown_step_raises(self):
        session = self.session([self.step(no=1)])
        with self.assertRaises(RecordingError):
            session.duplicate_step(99)


class InsertAnchorTest(_Base):
    def _record(self, session, text, kind='click'):
        """模拟录制线程落一步：_append_recorded + 重编号，返回刚落地的那一步。"""
        step = self.step(kind, no=0, text=text)
        session._append_recorded(step)
        session._renumber()
        return step

    def test_recorded_step_lands_after_anchor(self):
        session = self.session([self.step(no=1), self.step(no=2, text='保存'),
                                self.step(no=3, text='关闭')])
        session.set_insert_after(1)
        self._record(session, '新点的一步')
        aliases = [s['target']['alias'] for s in session._steps]
        self.assertEqual(aliases, ['提交', '新点的一步', '保存', '关闭'])
        self.assertEqual([s['no'] for s in session._steps], [1, 2, 3, 4])

    def test_anchor_moves_forward_with_each_step(self):
        """连续补录要保持先后顺序：第二、三步依次长在第一步后面。"""
        session = self.session([self.step(no=1), self.step(no=2, text='保存')])
        session.set_insert_after(1)
        self._record(session, '第一步')
        self._record(session, '第二步')
        aliases = [s['target']['alias'] for s in session._steps]
        self.assertEqual(aliases, ['提交', '第一步', '第二步', '保存'])
        self.assertEqual(session.insert_after, 3)

    def test_back_to_tail(self):
        session = self.session([self.step(no=1), self.step(no=2, text='保存')])
        session.set_insert_after(1)
        session.set_insert_after(None)
        self.assertIsNone(session.insert_after)
        self._record(session, '末尾的')
        self.assertEqual(session._steps[-1]['target']['alias'], '末尾的')

    def test_anchor_falls_back_when_step_removed(self):
        """锚点步骤被删后不能继续指着一个不在列表里的对象。"""
        session = self.session([self.step(no=1), self.step(no=2, text='保存')])
        session.set_insert_after(2)
        session.remove_step(2)
        self.assertIsNone(session.insert_after)
        self._record(session, '末尾的')
        self.assertEqual(session._steps[-1]['target']['alias'], '末尾的')

    def test_anchor_rejects_unknown_no(self):
        session = self.session([self.step(no=1)])
        with self.assertRaises(RecordingError):
            session.set_insert_after(9)
        with self.assertRaises(RecordingError):
            session.set_insert_after('abc')

    def test_snapshot_exposes_anchor(self):
        session = self.session([self.step(no=1), self.step(no=2, text='保存')])
        self.assertIsNone(session.snapshot()['insert_after'])
        session.set_insert_after(2)
        self.assertEqual(session.snapshot()['insert_after'], 2)

    def test_tail_step_points_at_anchor(self):
        """就地插入时列表末尾是原有的后续步骤，输入合并/补地址必须看刚录的那一步。"""
        session = self.session([self.step(no=1), self.step(no=2, text='保存')])
        session.set_insert_after(1)
        recorded = self._record(session, '新步')
        self.assertIs(session._tail_step(), recorded)
        self.assertEqual(session._tail_step()['target']['alias'], '新步')

    def test_plain_append_without_anchor(self):
        session = self.session([self.step(no=1)])
        self._record(session, '末尾的')
        self.assertEqual([s['target']['alias'] for s in session._steps], ['提交', '末尾的'])

    def test_no_anchor_keeps_tail_semantics(self):
        session = self.session([self.step(no=1)])
        self._record(session, '末尾的')
        self.assertEqual(session._tail_step()['target']['alias'], '末尾的')


class ManualInsertAnchorTest(_Base):
    """工具栏加的滑块/验证码：不带 after_no 时也要落到锚点上，别永远堆在末尾。

    这两类步骤在列表行里本来没有「+」，只能从工具栏加；工具栏不知道落点，
    所以只能靠会话里的锚点兜底。锚点只由用户显式设置。
    """

    def test_slider_follows_the_recording_anchor(self):
        session = self.fill_session()
        session.set_insert_after(2)
        session._add_slider({'selector': '.puzzle'})
        types = [s['type'] for s in session._steps]
        self.assertEqual(types, ['click', 'click', 'slider', 'click'])
        self.assertEqual([s['no'] for s in session._steps], [1, 2, 3, 4])
        self.assertEqual(session._steps[2]['slider']['selector'], '.puzzle')

    def test_captcha_follows_the_recording_anchor(self):
        session = self.fill_session()
        session.set_insert_after(1)
        session._add_captcha({'selector': '#code'})
        self.assertEqual([s['type'] for s in session._steps],
                         ['click', 'captcha', 'click', 'click'])

    def test_explicit_after_no_wins_over_the_anchor(self):
        session = self.fill_session()
        session.set_insert_after(3)
        session._add_slider({'selector': '.puzzle'}, after_no=1)
        self.assertEqual([s['type'] for s in session._steps],
                         ['click', 'slider', 'click', 'click'])

    def test_no_anchor_still_appends(self):
        session = self.fill_session()
        session._add_slider({'selector': '.puzzle'})
        self.assertEqual(session._steps[-1]['type'], 'slider')
        self.assertEqual(session._steps[-1]['no'], 4)

    def test_dead_anchor_falls_back_to_the_tail(self):
        """锚点步骤被删掉后不能插到一个不存在的位置上。"""
        session = self.fill_session()
        session.set_insert_after(3)
        session.remove_step(3)
        session._add_slider({'selector': '.puzzle'})
        self.assertEqual(session._steps[-1]['type'], 'slider')

    def test_zero_inserts_at_the_head(self):
        """回放第 1 步就挂了：补的那一步只能落在它前面，用 0 表示「第 1 步之前」。"""
        session = self.session([self.step(no=1), self.step(no=2, text='保存')])
        session._add_slider({'selector': '.puzzle'}, after_no=0)
        self.assertEqual(session._steps[0]['type'], 'slider')
        self.assertEqual([s['no'] for s in session._steps], [1, 2, 3])
        self.assertEqual([s['type'] for s in session._steps], ['slider', 'click', 'click'])


class ToolbarInsertAnchorTest(_Base):
    """工具栏的一键插入（刷新 / 关闭 / 断言 / 提取 / 动作调用 / 两值比较）。

    这些入口以前只有一部分读锚点，刷新和关闭会直接追加到末尾：用户明明选了
    「从第 74 步之后继续录制」，点一下刷新，新步骤却掉到第 76 步。落点必须和
    录制的步骤完全一致，否则「锚点」在界面上就是一句空话。
    """

    def test_close_follows_the_recording_anchor(self):
        session = self.fill_session()
        session.set_insert_after(2)
        session.add_close_step()
        self.assertEqual([s['type'] for s in session._steps],
                         ['click', 'click', 'close', 'click'])
        # 锚点前移到刚插的这一步，接下来录的才不会跑到它前面去。
        self.assertEqual(session.insert_after, 3)

    def test_reload_follows_the_recording_anchor(self):
        session = self.fill_session()
        session.set_insert_after(1)
        session._add_reload()
        self.assertEqual([s['type'] for s in session._steps],
                         ['click', 'reload', 'click', 'click'])
        self.assertEqual(session.insert_after, 2)

    def test_intent_follows_the_recording_anchor(self):
        session = self.fill_session()
        session.set_insert_after(3)
        session.add_intent_step({'type': 'sleep', 'value': 2})
        self.assertEqual([s['type'] for s in session._steps],
                         ['click', 'click', 'click', 'sleep'])
        self.assertEqual(session.insert_after, 4)

    def test_capture_follows_the_recording_anchor(self):
        pick = {'target': _target('保存'), '_frame': None, 'page_index': 0, 'seq': 1}
        session = self.session([self.step(no=1), self.step(no=2, text='保存')], picks=[pick])
        session.set_insert_after(1)
        session.add_capture_step({'target_alias': '保存', 'var': 'n1'})
        self.assertEqual([s['type'] for s in session._steps],
                         ['click', 'capture', 'click'])
        self.assertEqual(session.insert_after, 2)

    def test_call_follows_the_recording_anchor(self):
        session = self.fill_session()
        session._actions = {'a1': {'id': 'a1', 'name': '登录', 'desc': '',
                                   'params': [], 'steps': []}}
        session.set_insert_after(1)
        session.insert_call('a1')
        self.assertEqual([s['type'] for s in session._steps],
                         ['click', 'call', 'click', 'click'])
        self.assertEqual(session.insert_after, 2)

    def test_compare_block_lands_after_the_anchor(self):
        block = [ir.make_step('capture', no=0,
                              capture={'mode': 'number', 'nth': 1, 'var': 'cmp_1'}),
                 ir.make_step('capture', no=0,
                              capture={'mode': 'number', 'nth': 1, 'var': 'cmp_2'}),
                 ir.make_step('assert', no=0)]
        session = self.fill_session()
        session.set_insert_after(2)
        session._insert_block(block, None)
        session._renumber()
        self.assertEqual([s['type'] for s in session._steps],
                         ['click', 'click', 'capture', 'capture', 'assert', 'click'])
        # 整块插完，锚点落在块尾。
        self.assertEqual(session.insert_after, 5)

    def test_block_zero_inserts_at_the_head(self):
        block = [ir.make_step('capture', no=0), ir.make_step('assert', no=0)]
        session = self.fill_session()
        session._insert_block(block, 0)
        session._renumber()
        self.assertEqual([s['type'] for s in session._steps][:2], ['capture', 'assert'])
        self.assertEqual(session._steps[2]['no'], 3)

    def test_replay_failure_does_not_take_over_the_anchor(self):
        """失败步不是用户选的续录位置：它不能把用户设的第 1 步悄悄换掉。"""
        import time
        session = self.session([self.step(no=1), self.step(no=2, text='保存'),
                                self.step(no=3, text='关闭')])
        session.set_insert_after(1)
        st = {'steps': [{'type': 'click'}, {'type': 'click'}, {'type': 'click'}],
              'index': 1, 'current': 2, 'status': 'running', 'started_at': time.time()}
        session._replay = st
        session._replay_fail(st, RecordingError('定位不到'))
        self.assertEqual(session.insert_after, 1)
        self.assertTrue(session._steps[1].get('replay_error'))


if __name__ == '__main__':
    unittest.main()
