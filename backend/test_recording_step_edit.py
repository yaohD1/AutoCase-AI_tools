"""插入后的步骤还能不能改：参数、整条断言、以及换元素。

这组用例覆盖「配置完插进去就锁死」那个问题的修复面：
- 滑块 / 验证码：参数全在 step 上，改它不碰页面；
- 导入 / 下载：换文件、换校验条件、换控件；
- 断言：整条意图替换（改期望值、换类型、行断言改列与行范围）；
- 换元素：alias 只能来自拾取或已录元素，拾取优先于旧步骤。
"""
import tempfile
import unittest
from pathlib import Path

from app.services.recording import ir
from app.services.recording.session import RecordingError, RecordingSession


def _target(text, tag='button', mark=None):
    snap = {'tag': tag, 'text': text}
    if mark:
        snap['id'] = mark
    return ir.make_target(
        snap, [],
        {'kind': 'role', 'desc': "getByRole('%s', name='%s')" % (tag, text), 'count': 1},
        'unique')


def _intent(kind, **kw):
    base = {'type': kind, 'target': None, 'value': None, 'seconds': None,
            'timeout': None, 'interval': None, 'reload': False,
            'table': None, 'columns': None, 'scope': None, 'scope_rows': None}
    base.update(kw)
    return base


class _Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.ws = Path(self.tmp.name)
        (self.ws / '.assets').mkdir(parents=True, exist_ok=True)

    def tearDown(self):
        self.tmp.cleanup()

    def session(self, steps, picks=None):
        session = RecordingSession('http://example.test/', workspace=str(self.ws))
        session._steps = steps
        session._picks = picks or []
        return session


class SliderEditTest(_Base):
    def test_params_can_change_after_insert(self):
        session = self.session([ir.make_step(
            'slider', no=1, slider={'selector': '#old', 'attempts': 2, 'timeout': 20})])
        session.update_step(1, {'selector': '#new', 'attempts': 4, 'timeout': 45})
        self.assertEqual(session._steps[0]['slider'],
                         {'selector': '#new', 'attempts': 4, 'timeout': 45})

    def test_params_are_clamped(self):
        """手输越界值不该把这一步弄坏，收到边界上。"""
        session = self.session([ir.make_step(
            'slider', no=1, slider={'selector': '', 'attempts': 2, 'timeout': 20})])
        session.update_step(1, {'attempts': 99, 'timeout': 1})
        self.assertEqual(session._steps[0]['slider']['attempts'], 5)
        self.assertEqual(session._steps[0]['slider']['timeout'], 5)

    def test_empty_selector_means_auto_detect(self):
        session = self.session([ir.make_step(
            'slider', no=1, slider={'selector': '#old', 'attempts': 2, 'timeout': 20})])
        session.update_step(1, {'selector': '   '})
        self.assertEqual(session._steps[0]['slider']['selector'], '')


class CaptchaEditTest(_Base):
    def setUp(self):
        super().setUp()
        self.step = ir.make_step('captcha', no=1, captcha={
            'selector': '#img', 'input_selector': '', 'charset': 'digits',
            'length': 4, 'attempts': 2, 'timeout': 20})

    def test_params_can_change(self):
        session = self.session([self.step])
        session.update_step(1, {'input_selector': '#code', 'charset': 'alnum', 'length': 6})
        cfg = session._steps[0]['captcha']
        self.assertEqual(cfg['input_selector'], '#code')
        self.assertEqual(cfg['charset'], 'alnum')
        self.assertEqual(cfg['length'], 6)

    def test_unknown_charset_is_rejected(self):
        session = self.session([self.step])
        with self.assertRaises(RecordingError):
            session.update_step(1, {'charset': 'emoji'})

    def test_length_is_clamped(self):
        session = self.session([self.step])
        session.update_step(1, {'length': 99})
        self.assertEqual(session._steps[0]['captcha']['length'], 12)


class UploadEditTest(_Base):
    def _step(self):
        asset = self.ws / '.assets' / 'old.csv'
        asset.write_text('a,b\n')
        return ir.make_step('upload', no=1, target=_target('导入'),
                            file={'path': '.assets/old.csv', 'name': 'old.csv', 'size': 4,
                                  'sha256': '', 'selector': '#file'})

    def test_switch_file_keeps_input_selector(self):
        session = self.session([self._step()])
        newer = self.ws / '.assets' / 'new.csv'
        newer.write_bytes(b'a,b\nc,d\n')
        session.update_step(1, {'file': {'path': '.assets/new.csv'}})
        info = session._steps[0]['file']
        self.assertEqual(info['path'], '.assets/new.csv')
        self.assertEqual(info['name'], 'new.csv')
        self.assertEqual(info['size'], 8)
        # 控件没换，录制时算好的 input 路径仍然有效，不该被清掉
        self.assertEqual(info['selector'], '#file')

    def test_missing_file_is_rejected(self):
        session = self.session([self._step()])
        with self.assertRaises(RecordingError):
            session.update_step(1, {'file': {'path': '.assets/nope.csv'}})

    def test_path_escape_is_rejected(self):
        session = self.session([self._step()])
        with self.assertRaises(RecordingError):
            session.update_step(1, {'file': {'path': '../outside.csv'}})

    def test_switch_target_clears_input_selector(self):
        """换了上传控件，旧控件算出来的 input 路径必须作废，否则回放会塞进旧元素。"""
        session = self.session([self._step()], picks=[
            {'seq': 1, 'target': _target('上传区', mark='new'), '_frame': None, 'page_index': 0}])
        session.update_step(1, {'target_alias': '上传区'})
        self.assertEqual(session._steps[0]['target']['alias'], '上传区')
        self.assertEqual(session._steps[0]['file']['selector'], '')
        # 文件本身不受影响
        self.assertEqual(session._steps[0]['file']['path'], '.assets/old.csv')


class DownloadEditTest(_Base):
    def _step(self):
        return ir.make_step('download', no=1, target=_target('导出'),
                            expect={'name': '*.xlsx', 'min_bytes': 1024, 'parse': 'none',
                                    'min_rows': 0, 'timeout': 30})

    def test_expect_can_change(self):
        session = self.session([self._step()])
        session.update_step(1, {'expect': {'name': '导出_*.xlsx', 'min_bytes': 2048,
                                           'parse': 'xlsx', 'min_rows': 3, 'timeout': 60}})
        self.assertEqual(session._steps[0]['expect'], {
            'name': '导出_*.xlsx', 'min_bytes': 2048, 'parse': 'xlsx',
            'min_rows': 3, 'min_rows_var': '', 'header_rows': 0, 'timeout': 60})

    def test_bad_parse_falls_back_and_numbers_are_clamped(self):
        session = self.session([self._step()])
        session.update_step(1, {'expect': {'parse': 'pdf', 'min_bytes': -5, 'timeout': 9999}})
        expect = session._steps[0]['expect']
        self.assertEqual(expect['parse'], 'none')
        self.assertEqual(expect['min_bytes'], 0)
        self.assertEqual(expect['timeout'], 180)

    def test_switch_trigger_button(self):
        session = self.session([self._step()], picks=[
            {'seq': 1, 'target': _target('下载报表', mark='dl'), '_frame': None, 'page_index': 1}])
        session.update_step(1, {'target_alias': '下载报表'})
        self.assertEqual(session._steps[0]['target']['alias'], '下载报表')
        self.assertEqual(session._steps[0]['page_index'], 1)


class AssertEditTest(_Base):
    def _step(self, kind='text_contains', value='保存成功'):
        step = ir.make_step('assert', no=1, target=_target('提示'), value=value)
        step['intent'] = _intent(kind, target='提示', value=value)
        return step

    def test_expected_value_can_change(self):
        session = self.session([self._step()])
        session.update_step(1, {'intent': _intent('text_contains', target='提示',
                                                  value='保存失败')})
        self.assertEqual(session._steps[0]['intent']['value'], '保存失败')
        self.assertEqual(session._steps[0]['value'], '保存失败')
        self.assertEqual(session._steps[0]['type'], 'assert')

    def test_giving_timeout_turns_it_into_wait(self):
        session = self.session([self._step()])
        session.update_step(1, {'intent': _intent('text_contains', target='提示',
                                                  value='保存成功', timeout=30)})
        self.assertEqual(session._steps[0]['type'], 'wait')

    def test_switching_type_replaces_target_and_value(self):
        session = self.session([self._step()])
        session.update_step(1, {'intent': _intent('url_contains', value='/home')})
        step = session._steps[0]
        self.assertEqual(step['intent']['type'], 'url_contains')
        self.assertEqual(step['value'], '/home')
        self.assertIsNone(step['target'])

    def test_mixing_intent_with_poll_keys_is_rejected(self):
        session = self.session([self._step()])
        with self.assertRaises(RecordingError):
            session.update_step(1, {'intent': _intent('text_contains', target='提示',
                                                      value='x'), 'timeout': 10})

    def test_unknown_target_is_rejected(self):
        session = self.session([self._step()])
        with self.assertRaises(RecordingError):
            session.update_step(1, {'intent': _intent('text_contains', target='不存在',
                                                      value='x')})

    def test_poll_only_edit_still_works(self):
        """老的「只改等待」入口不能被整条替换挤掉。"""
        session = self.session([self._step()])
        session.update_step(1, {'timeout': 20})
        self.assertEqual(session._steps[0]['intent']['timeout'], 20)
        self.assertEqual(session._steps[0]['type'], 'wait')


class RowMatchEditTest(_Base):
    def _step(self):
        step = ir.make_step('assert', no=1)
        step['intent'] = {
            'type': 'row_match',
            'target': None, 'value': None, 'seconds': None,
            'table': {'rows_selector': 'table tbody tr', 'header_selector': '',
                      'headers': ['操作', '操作对象', '操作结果'], 'alias': '日志表',
                      'route': '/log', 'page_index': 0},
            'columns': [{'header': '操作', 'index': 0, 'value': '导入', 'op': 'contains'}],
            'scope': 'any', 'scope_rows': None,
            'timeout': None, 'interval': None, 'reload': False,
        }
        return step

    def test_columns_and_scope_can_change(self):
        session = self.session([self._step()])
        intent = dict(session._steps[0]['intent'])
        intent['columns'] = [
            {'header': '操作', 'index': 0, 'value': '导入终端资产', 'op': 'contains'},
            {'header': '操作结果', 'index': 2, 'value': '成功', 'op': 'contains'},
        ]
        intent['scope'] = 'custom'
        intent['scope_rows'] = '2-5'
        session.update_step(1, {'intent': intent})
        stored = session._steps[0]['intent']
        self.assertEqual([c['header'] for c in stored['columns']], ['操作', '操作结果'])
        self.assertEqual(stored['scope'], 'custom')
        self.assertEqual(stored['scope_rows'], '2-5')

    def test_empty_columns_are_rejected(self):
        session = self.session([self._step()])
        intent = dict(session._steps[0]['intent'], columns=[])
        with self.assertRaises(RecordingError):
            session.update_step(1, {'intent': intent})


class PickPriorityTest(_Base):
    def test_latest_pick_wins_over_recorded_step(self):
        """同名元素在新标签页重拾时，用户要的是刚点的那个，不是旧页面上那个。"""
        old = _target('导出', mark='old')
        new = _target('导出', mark='new')
        step = ir.make_step('download', no=1, target=old,
                            expect={'name': '', 'min_bytes': 0, 'parse': 'none',
                                    'min_rows': 0, 'timeout': 30})
        session = self.session([step], picks=[
            {'seq': 1, 'target': new, '_frame': None, 'page_index': 2}])
        session.update_step(1, {'target_alias': '导出'})
        self.assertEqual(session._steps[0]['target']['snap']['id'], 'new')
        self.assertEqual(session._steps[0]['page_index'], 2)

    def test_unknown_alias_is_rejected(self):
        step = ir.make_step('download', no=1, target=_target('导出'),
                            expect={'name': '', 'min_bytes': 0, 'parse': 'none',
                                    'min_rows': 0, 'timeout': 30})
        session = self.session([step])
        with self.assertRaises(RecordingError):
            session.update_step(1, {'target_alias': '不存在'})


class ClickEditTest(_Base):
    """点击：换目标元素（重新拾取）+ 执行前等待。"""

    def _step(self, text='全部#2'):
        step = ir.make_step('click', no=1, target=_target(text))
        step['settle'] = {'timeout': 5}
        return step

    def test_repick_renames_and_moves_downstream_refs(self):
        """换元素后别名跟着换，引用它的断言一起换到新元素上，不会留下断掉的引用。"""
        step = self._step('全部#2')
        check = ir.make_step('assert', no=2, target=_target('全部#2'), value='3')
        check['intent'] = _intent('text_contains', target='全部#2', value='3')
        new = _target('未分类', mark='new')
        session = self.session([step, check], picks=[
            {'seq': 1, 'target': new, '_frame': None, 'page_index': 0}])
        session.update_step(1, {'target_alias': '未分类'})
        self.assertEqual(session._steps[0]['target']['snap']['id'], 'new')
        self.assertEqual(session._steps[0]['target']['alias'], '未分类')
        self.assertEqual(session._steps[1]['intent']['target'], '未分类')
        self.assertEqual(session._steps[1]['target']['snap']['id'], 'new')

    def test_unrelated_assertion_is_left_alone(self):
        """只换一步的元素，别处引用别的元素的断言不该被牵连。"""
        step = self._step('全部#2')
        check = ir.make_step('assert', no=2, target=_target('状态'), value='在线')
        check['intent'] = _intent('text_contains', target='状态', value='在线')
        session = self.session([step, check], picks=[
            {'seq': 1, 'target': _target('未分类', mark='new'), '_frame': None, 'page_index': 0}])
        session.update_step(1, {'target_alias': '未分类'})
        self.assertEqual(session._steps[1]['intent']['target'], '状态')
        self.assertEqual(session._steps[1]['target']['snap']['text'], '状态')

    def test_settle_can_change_and_turn_off(self):
        session = self.session([self._step()])
        session.update_step(1, {'settle': {'timeout': 8}})
        self.assertEqual(session._steps[0]['settle'], {'timeout': 8})
        session.update_step(1, {'settle': None})
        self.assertNotIn('settle', session._steps[0])

    def test_unknown_alias_is_rejected(self):
        session = self.session([self._step()])
        with self.assertRaises(RecordingError):
            session.update_step(1, {'target_alias': '不存在'})


class UnsupportedTypeTest(_Base):
    def test_fill_accepts_target_alias(self):
        """输入框拾错了、或这步定位失效，要能就地换元素——不必重录整段。

        真实场景：录制时把「请输入下挂设备名称」当成了目标，复核后每个候选都是 0 个，
        界面只能改值、没地方换定位，只能删掉重录。
        """
        step = ir.make_step('fill', no=1, target=_target('用户名', tag='input'), value='a')
        session = self.session([step], picks=[
            {'seq': 1, 'target': _target('密码', mark='new', tag='input'),
             '_frame': None, 'page_index': 0}])
        session.update_step(1, {'target_alias': '密码', 'value': 'b'})
        self.assertEqual(session._steps[0]['value'], 'b')
        self.assertEqual(session._steps[0]['target']['alias'], '密码')

    def test_fill_target_only_does_not_require_value(self):
        """只想换输入框时，不该被「值必须是字符串」拦住。"""
        step = ir.make_step('fill', no=1, target=_target('用户名', tag='input'), value='留着')
        session = self.session([step], picks=[
            {'seq': 1, 'target': _target('密码', mark='new', tag='input'),
             '_frame': None, 'page_index': 0}])
        session.update_step(1, {'target_alias': '密码'})
        self.assertEqual(session._steps[0]['value'], '留着')
        self.assertEqual(session._steps[0]['target']['alias'], '密码')

    def test_fill_still_rejects_unknown_keys(self):
        step = ir.make_step('fill', no=1, target=_target('用户名', tag='input'), value='a')
        session = self.session([step])
        with self.assertRaises(RecordingError):
            session.update_step(1, {'label': '用户名'})

    def test_assert_rejects_target_alias_key(self):
        """断言换元素走的是 intent.target，不是 target_alias：两个入口并存会打架。"""
        step = ir.make_step('assert', no=1, target=_target('提示'), value='x')
        step['intent'] = _intent('text_contains', target='提示', value='x')
        session = self.session([step])
        with self.assertRaises(RecordingError):
            session.update_step(1, {'target_alias': '提示'})


if __name__ == '__main__':
    unittest.main()
