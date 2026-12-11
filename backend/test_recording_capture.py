"""取值与两值比较：数字怎么切、变量怎么存、比较怎么判。

重点在三处边界：
- 13/67 里取第 2 个；千分位和小数不能被拆成两个数（1,234 不是 1 和 234）；
- 数字个数不够时明确失败，不拿别的数字凑数——静默取错会生成一条看起来
  完全正常的断言，比直接报错难查得多；
- 两边都在回放时现取，失败信息要带上两个实际值。
"""
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from app.services.recording import emit, intent, ir, replay, spec_render, values
from app.services.recording.session import RecordingError, RecordingSession

# 生成物里那条数字正则。这里再抄一份是**故意的**：它要跨三处生效（回放的 Python、
# 投影的 TypeScript、给 Robot 的说明文本），任何一处写成 \d 都会在 Robot 里被吃掉。
NUMBER_PATTERN = r'[0-9]{1,3}(?:,[0-9]{3})+(?:[.][0-9]+)?|[0-9]+(?:[.][0-9]+)?'


def _robot_python():
    """找一个装了 robot 的解释器，找不到就让相关用例跳过。"""
    for candidate in (Path(sys.executable), Path(r'D:\autoproject\ums_auto - 副本\autotest\venv\Scripts\python.exe'),
                      Path(r'D:\autoproject\Auto_case\.venv\Scripts\python.exe')):
        if not candidate.is_file():
            continue
        try:
            probe = subprocess.run([str(candidate), '-c', 'import robot'],
                                   capture_output=True, timeout=25)
        except (OSError, subprocess.SubprocessError):
            continue
        if probe.returncode == 0:
            return str(candidate)
    found = shutil.which('python')
    if found:
        try:
            probe = subprocess.run([found, '-c', 'import robot'], capture_output=True, timeout=25)
            if probe.returncode == 0:
                return found
        except (OSError, subprocess.SubprocessError):
            pass
    return None


RF_PYTHON = _robot_python()


def _target(text, tag='span', mark=None):
    snap = {'tag': tag, 'text': text}
    if mark:
        snap['id'] = mark
    return ir.make_target(
        snap, [],
        {'kind': 'role', 'desc': "getByRole('%s', name='%s')" % (tag, text), 'count': 1},
        'unique')


def _pw_target(text, tag='span'):
    """投影测试专用：要让 locator_expr 拿到 primary.spec。

    make_target 造出来的 primary 只有 kind/desc/count（那是给界面看的），
    投影读的是 spec.method + spec.args，缺了会当成「没有可用定位」。
    """
    return {
        'alias': text,
        'snap': {'tag': tag, 'text': text},
        'candidates': [],
        'primary': {'kind': 'role', 'desc': "getByRole('%s', name='%s')" % (tag, text),
                    'count': 1,
                    'spec': {'method': 'get_by_role', 'args': [tag, text], 'kwargs': {}}},
        'status': 'unique',
    }


class _Loc:
    """只实现取值需要的四个方法，别的一概不认——顺便证明取值不碰别的东西。"""

    def __init__(self, text='', tag='span', value=''):
        self.text = text
        self.tag = tag
        self.value = value

    def evaluate(self, script):
        return self.tag

    def inner_text(self):
        return self.text

    def input_value(self):
        return self.value


class _Page:
    def wait_for_timeout(self, ms):
        pass


class NumberSplitTest(unittest.TestCase):
    def test_slash_keeps_order(self):
        self.assertEqual(replay.extract_numbers('13/67'), ['13', '67'])

    def test_thousand_separator_is_one_number(self):
        # 顺序反了就会先匹配到 1 和 234，用户选「第 1 个」时拿到 1。
        self.assertEqual(replay.extract_numbers('共 1,234 条，本页 10 条'), ['1,234', '10'])

    def test_decimal(self):
        self.assertEqual(replay.extract_numbers('共 12.5 万'), ['12.5'])

    def test_no_number(self):
        self.assertEqual(replay.extract_numbers('已启用'), [])
        self.assertEqual(replay.extract_numbers(''), [])
        self.assertEqual(replay.extract_numbers(None), [])

    def test_to_number(self):
        self.assertEqual(replay.to_number('1,234'), 1234)
        self.assertEqual(replay.to_number('27'), 27)
        self.assertIsNone(replay.to_number('已启用'))


class ValueCompareTest(unittest.TestCase):
    """比较口径只定义一处（values.py）：回放和「验证当前页面」的预演共用。"""

    def test_both_numbers_compare_by_value(self):
        for left, right in (('67', '67.0'), ('1,234', '1234'), ('067', '67')):
            ok, shown = values.compare(left, right)
            self.assertTrue(ok, (left, right))
            # 展示按数字来，67 不该显示成 67.0
            self.assertEqual(values.show(shown[0]), values.show(shown[1]))

    def test_string_fallback_is_exact(self):
        ok, shown = values.compare('共 67 件', '67')
        self.assertFalse(ok)
        self.assertEqual(shown, ('共 67 件', '67'))
        # 中间空格也不忽略：字符串比的是全等
        self.assertFalse(values.compare('共 67 件', '共  67 件')[0])

    def test_number_mode_refuses_text(self):
        with self.assertRaises(values.CompareError):
            values.compare('共 67 件', '67', compare='number')

    def test_text_mode_never_coerces(self):
        self.assertFalse(values.compare('67', '67.0', compare='text')[0])

    def test_not_equal_op(self):
        self.assertTrue(values.compare('67', '68', op='not_equal')[0])
        self.assertFalse(values.compare('67', '67.0', op='not_equal')[0])


class ValuesMatchElementSideTest(unittest.TestCase):
    """「页面元素 + 取第几个」这种一侧：只在预演还没插入的草稿时出现。

    校验口径必须和「提取变量」一致（别名存在、方式合法、第几个在范围内），
    否则预演能过、插入时后端另一套规则又拒，用户不知道该信哪个。
    """

    ALIASES = ['按钮']

    def test_element_side_is_accepted_without_a_variable(self):
        out = intent.validate({
            'type': 'values_match', 'op': 'equal', 'compare': 'auto',
            'left_element': {'target': '按钮', 'mode': 'number', 'nth': 2},
            'right_var': 'total',
        }, self.ALIASES)
        self.assertEqual(out['left_element'], {'target': '按钮', 'mode': 'number', 'nth': 2})
        self.assertIsNone(out['left_var'])

    def test_unknown_alias_is_rejected(self):
        with self.assertRaises(intent.IntentError):
            intent.validate({'type': 'values_match',
                             'left_element': {'target': '不在列表里', 'mode': 'number', 'nth': 1},
                             'right_var': 'total'}, self.ALIASES)

    def test_nth_out_of_range_is_rejected(self):
        with self.assertRaises(intent.IntentError):
            intent.validate({'type': 'values_match',
                             'left_element': {'target': '按钮', 'mode': 'number', 'nth': 99},
                             'right_var': 'total'}, self.ALIASES)

    def test_one_side_is_still_required(self):
        with self.assertRaises(intent.IntentError):
            intent.validate({'type': 'values_match', 'right_var': 'total'}, self.ALIASES)


class VarNameTest(unittest.TestCase):
    def test_ok(self):
        self.assertEqual(ir.check_var_name('  total  '), 'total')
        self.assertEqual(ir.check_var_name('total_1'), 'total_1')

    def test_reject(self):
        for bad in ('', '1abc', 'a-b', 'a' * 30, 'a b'):
            with self.assertRaises(ValueError):
                ir.check_var_name(bad)

    def test_reserved_word(self):
        # 叫 class 会生成出 `const class = ...`，报错在几十行之后，很难联想到这里。
        with self.assertRaises(ValueError):
            ir.check_var_name('class')
        with self.assertRaises(ValueError):
            ir.check_var_name('await')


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
        for step in steps:
            if step.get('target') and not step['target'].get('alias'):
                step['target']['alias'] = '元素%d' % step['no']
        return session

    def recorded(self, text='共 27 条', no=1):
        step = ir.make_step('click', no=no, target=_target(text), label=text)
        step['target']['alias'] = text
        return step


class CaptureInsertTest(_Base):
    def test_insert_number(self):
        session = self.session([self.recorded()])
        session.add_capture_step({'target_alias': '共 27 条', 'var': 'total',
                                  'mode': 'number', 'nth': 2})
        step = session._steps[-1]
        self.assertEqual(step['type'], 'capture')
        self.assertEqual(step['capture'], {'mode': 'number', 'nth': 2, 'var': 'total'})

    def test_default_nth_is_first(self):
        session = self.session([self.recorded()])
        session.add_capture_step({'target_alias': '共 27 条', 'var': 'total'})
        self.assertEqual(session._steps[-1]['capture']['nth'], 1)

    def test_missing_alias(self):
        session = self.session([self.recorded()])
        with self.assertRaises(RecordingError):
            session.add_capture_step({'var': 'total'})

    def test_missing_var(self):
        session = self.session([self.recorded()])
        with self.assertRaises(RecordingError):
            session.add_capture_step({'target_alias': '共 27 条'})

    def test_duplicate_var(self):
        # 同名变量会让后面的断言不知道引用的是哪一个，生成出来是两个重复赋值。
        session = self.session([self.recorded()])
        session.add_capture_step({'target_alias': '共 27 条', 'var': 'total'})
        with self.assertRaises(RecordingError) as ctx:
            session.add_capture_step({'target_alias': '共 27 条', 'var': 'total'})
        self.assertIn('已经用过', str(ctx.exception))

    def test_bad_mode_and_nth(self):
        session = self.session([self.recorded()])
        with self.assertRaises(RecordingError):
            session.add_capture_step({'target_alias': '共 27 条', 'var': 'a', 'mode': 'date'})
        with self.assertRaises(RecordingError):
            session.add_capture_step({'target_alias': '共 27 条', 'var': 'b', 'nth': 0})
        with self.assertRaises(RecordingError):
            session.add_capture_step({'target_alias': '共 27 条', 'var': 'c', 'nth': 99})

    def test_insert_middle(self):
        session = self.session([self.recorded('第一', no=1), self.recorded('第二', no=2)])
        session.add_capture_step({'target_alias': '第一', 'var': 'total'}, after_no=1)
        self.assertEqual([s['type'] for s in session._steps], ['click', 'capture', 'click'])


class ValuesMatchInsertTest(_Base):
    """两值比较的两种右值：变量对变量时这一步完全没有元素。"""

    def session_with_vars(self):
        session = self.session([self.recorded('共 915 条')])
        session.add_capture_step({'target_alias': '共 915 条', 'var': 'total_product'})
        session.add_capture_step({'target_alias': '共 915 条', 'var': 'product_total'})
        return session

    def test_var_vs_var_needs_no_target(self):
        # 两个变量比较时页面上不需要任何东西：target 必须是 None，
        # 否则回放会去页面找那个元素，而这一步本来跟页面无关。
        session = self.session_with_vars()
        checked = intent.validate({'type': 'values_match', 'left_var': 'total_product',
                                   'right_var': 'product_total'}, ['共 915 条'])
        session.add_intent_step(checked)
        step = session._steps[-1]
        self.assertEqual(step['type'], 'assert')
        self.assertIsNone(step['target'])
        self.assertEqual(step['intent']['right_var'], 'product_total')

    def test_var_vs_element_keeps_target(self):
        session = self.session_with_vars()
        checked = intent.validate({'type': 'values_match', 'left_var': 'total_product',
                                   'target': '共 915 条'}, ['共 915 条'])
        session.add_intent_step(checked)
        step = session._steps[-1]
        self.assertEqual(step['target']['alias'], '共 915 条')
        self.assertIsNone(step['intent']['right_var'])

    def test_compare_mode_survives_insert_and_edit(self):
        """比较口径要原样落到 intent 上：回放、预演、生成脚本都只认这一个字段。

        默认 auto 是老行为（能转数字按数字），显式选「按文本」时不能被吞掉——
        0012 和 12 只有按文本才判不相等。
        """
        session = self.session_with_vars()
        session.add_compare_steps({
            'op': 'equal',
            'left': {'var': 'total_product'},
            'right': {'var': 'product_total'},
        })
        self.assertEqual('auto', session._steps[-1]['intent']['compare'])

        session.add_compare_steps({
            'op': 'equal', 'compare': 'text',
            'left': {'var': 'total_product'},
            'right': {'const': '0012'},
        })
        self.assertEqual('text', session._steps[-1]['intent']['compare'])

    def test_unknown_compare_mode_is_rejected(self):
        session = self.session_with_vars()
        before = len(session._steps)
        with self.assertRaises(RecordingError) as ctx:
            session.add_compare_steps({
                'op': 'equal', 'compare': 'fuzzy',
                'left': {'var': 'total_product'},
                'right': {'const': '0012'},
            })
        self.assertIn('自动 / 数字 / 文字', str(ctx.exception))
        self.assertEqual(before, len(session._steps))

    def test_constant_side_needs_no_capture_step(self):
        """右边写常量时只多一条断言：常量不需要提取，也不该占一个变量名。"""
        session = self.session([self.recorded('共 915 条')])
        session.add_compare_steps({
            'op': 'equal',
            'left': {'target_alias': '共 915 条', 'mode': 'number', 'nth': 1},
            'right': {'const': '0'},
        })
        tail = session._steps[-2:]
        self.assertEqual([s['type'] for s in tail], ['capture', 'assert'])
        match = tail[1]['intent']
        self.assertEqual(match['left_var'], 'cmp_1')
        self.assertIsNone(match['right_var'])
        self.assertEqual(match['right_const'], '0')
        # 比较这一步没有元素：常量是字面量，断言不该再去页面上找东西
        self.assertIsNone(tail[1]['target'])

    def test_constant_on_the_left_is_rejected(self):
        """左边是基准，两边都写死就没什么可验的了。"""
        session = self.session([self.recorded('共 915 条')])
        before = len(session._steps)
        with self.assertRaises(RecordingError) as ctx:
            session.add_compare_steps({
                'left': {'const': '0'},
                'right': {'target_alias': '共 915 条', 'mode': 'number', 'nth': 1},
            })
        self.assertIn('常量请放在右边', str(ctx.exception))
        self.assertEqual(len(session._steps), before)


class CaptureRunTest(unittest.TestCase):
    def run_capture(self, text, nth=1, mode='number', tag='span', value=''):
        step = {'type': 'capture', 'target': {'alias': 't'},
                'capture': {'var': 'total', 'mode': mode, 'nth': nth}}
        variables = {}
        with mock.patch.object(replay, '_locator',
                               lambda p, t, f: (_Loc(text, tag, value), {'kind': 'x'})):
            chosen, poll = replay._do_capture(step, _Page(), 'playwright-ts', variables)
        return variables, poll

    def test_take_second_number(self):
        variables, poll = self.run_capture('13/67', 2)
        self.assertEqual(variables['total'], '67')
        self.assertEqual(poll['capture']['raw'], '13/67')
        self.assertEqual(poll['capture']['value'], '67')

    def test_take_first_number(self):
        variables, _ = self.run_capture('共 27 条', 1)
        self.assertEqual(variables['total'], '27')

    def test_text_mode(self):
        variables, _ = self.run_capture('  已启用  ', mode='text')
        self.assertEqual(variables['total'], '已启用')

    def test_input_uses_value(self):
        # 输入框里的数字在 innerText 里看不到。
        variables, _ = self.run_capture('', tag='input', value='27')
        self.assertEqual(variables['total'], '27')

    def test_not_enough_numbers(self):
        with self.assertRaises(replay.ReplayError) as ctx:
            self.run_capture('13/67', 3)
        message = str(ctx.exception)
        self.assertIn('只有 2 个数字', message)
        self.assertIn('第 3 个', message)


class ValuesMatchTest(unittest.TestCase):
    def match(self, left, right_text, op='equal', compare='auto', right_var=None,
              variables=None):
        intent_obj = {'type': 'values_match', 'left_var': 'total', 'op': op,
                      'compare': compare}
        if right_var:
            intent_obj['right_var'] = right_var
        table = dict(variables or {'total': left})
        target = None if right_var else {'alias': 'stat'}
        with mock.patch.object(replay, '_locator',
                               lambda p, t, f: (_Loc(right_text), {'kind': 'x'})):
            replay._match_values(intent_obj, target, _Page(), 'playwright-ts', 0, table)

    def test_equal(self):
        self.match('67', '67')

    def test_equal_with_thousand_separator(self):
        # 页面写 1,234、变量里是 1234，按数字比应当成立。
        self.match('1,234', '1234')

    def test_equal_with_decimal_form(self):
        self.match('27', '27.00')

    def test_not_equal(self):
        self.match('67', '68', op='not_equal')

    def test_fail_reports_both_values(self):
        with self.assertRaises(replay.ReplayError) as ctx:
            self.match('27', '23')
        message = str(ctx.exception)
        self.assertIn('total = 27', message)
        self.assertIn('stat = 23', message)

    def test_element_text_with_extra_words_hints_next_step(self):
        # 右边读的是整段文字时，失败信息要说清「先加一步提取变量」，而不是让人去查业务。
        with self.assertRaises(replay.ReplayError) as ctx:
            self.match('27', '共 23 条')
        self.assertIn('提取变量', str(ctx.exception))

    def test_number_mode_rejects_text(self):
        with self.assertRaises(replay.ReplayError) as ctx:
            self.match('27', '已启用', compare='number')
        self.assertIn('不是数字', str(ctx.exception))

    def test_missing_variable(self):
        with self.assertRaises(replay.ReplayError) as ctx:
            self.match('27', '27', variables={'other': 'x'})
        self.assertIn('还没有值', str(ctx.exception))

    def test_two_variables(self):
        self.match('77', '77', right_var='filtered',
                   variables={'total': '77', 'filtered': '77'})

    def test_text_mode_is_exact(self):
        self.match('27', '27.0', compare='text', op='not_equal')

    def _const_match(self, left, const, op='equal', compare='auto'):
        intent_obj = {'type': 'values_match', 'left_var': 'total', 'op': op,
                      'compare': compare, 'right_const': const}
        # 常量的意义就是「不用去页面上取」：一旦走到 _locator 就说明判断错了。
        with mock.patch.object(replay, '_locator',
                               side_effect=AssertionError('右值是常量时不该读页面元素')):
            replay._match_values(intent_obj, None, _Page(), 'playwright-ts', 0,
                                 {'total': left})

    def test_constant_right_side(self):
        # 「变量不等于 0」：右边是写死的常量，不轮询、不读页面。
        self._const_match('67', '0', op='not_equal')

    def test_constant_compares_as_number(self):
        # 常量也是数字：27 和 '27.0' 按数字比成立，和变量那一路口径一致。
        self._const_match('27', '27.00')

    def test_constant_mismatch_reports_the_constant(self):
        with self.assertRaises(replay.ReplayError) as ctx:
            self._const_match('67', '0')
        message = str(ctx.exception)
        self.assertIn('total = 67', message)
        self.assertIn('常量 0', message)

    def test_empty_constant_is_a_real_value(self):
        # 空串常量是「这段文字是空的」，不能退化成「没有右值」。
        self._const_match('', '')


class ValidateTest(unittest.TestCase):
    ALIASES = ['stat']

    def test_minimal(self):
        out = intent.validate({'type': 'values_match', 'left_var': 'total',
                               'target': 'stat'}, self.ALIASES)
        self.assertEqual(out['left_var'], 'total')
        self.assertEqual(out['op'], 'equal')
        self.assertEqual(out['compare'], 'auto')
        self.assertEqual(out['target'], 'stat')
        self.assertIsNone(out['right_var'])

    def test_two_vars(self):
        out = intent.validate({'type': 'values_match', 'left_var': 'total',
                               'right_var': 'filtered', 'op': 'not_equal'}, self.ALIASES)
        self.assertIsNone(out['target'])
        self.assertEqual(out['right_var'], 'filtered')

    def test_needs_a_right_side(self):
        with self.assertRaises(intent.IntentError):
            intent.validate({'type': 'values_match', 'left_var': 'total'}, self.ALIASES)

    def test_constant_right_side(self):
        out = intent.validate({'type': 'values_match', 'left_var': 'total',
                               'right_const': '0'}, self.ALIASES)
        self.assertEqual(out['right_const'], '0')
        self.assertIsNone(out['right_var'])
        self.assertIsNone(out.get('target'))

    def test_empty_constant_is_not_a_missing_side(self):
        # 空串是合法常量（比「这段文字是空的」），不能因为判真值被当成「没填」。
        out = intent.validate({'type': 'values_match', 'left_var': 'total',
                               'right_const': ''}, self.ALIASES)
        self.assertEqual(out['right_const'], '')

    def test_constant_beats_a_leftover_target(self):
        out = intent.validate({'type': 'values_match', 'left_var': 'total',
                               'right_const': '0', 'target': 'stat'}, self.ALIASES)
        self.assertEqual(out['right_const'], '0')
        self.assertIsNone(out.get('target'))

    def test_constant_is_capped(self):
        with self.assertRaises(intent.IntentError):
            intent.validate({'type': 'values_match', 'left_var': 'total',
                             'right_const': 'x' * (ir.MAX_CONST_LENGTH + 1)}, self.ALIASES)

    def test_bad_op(self):
        with self.assertRaises(intent.IntentError):
            intent.validate({'type': 'values_match', 'left_var': 'total',
                             'target': 'stat', 'op': 'gt'}, self.ALIASES)

    def test_not_offered_to_model(self):
        # 模型看不到页面上的变量，让它产出这个类型只会编出取不到值的名字。
        self.assertNotIn('values_match', ir.CONDITION_INTENT_TYPES)
        self.assertIn('values_match', ir.MANUAL_INTENT_TYPES)


class RenderTest(unittest.TestCase):
    def test_capture_and_match(self):
        steps = [
            {'no': 1, 'type': 'capture', 'target': _pw_target('共 27 条'),
             'capture': {'var': 'total', 'mode': 'number', 'nth': 2}},
            {'no': 2, 'type': 'assert', 'target': _pw_target('27'),
             'intent': {'type': 'values_match', 'left_var': 'total',
                        'op': 'equal', 'compare': 'auto', 'timeout': 10}},
        ]
        out = spec_render.render(steps, title='t')
        code = out['code']
        self.assertIn('__acNums', code)
        self.assertIn('const total = total_nums[1]', code)
        self.assertIn('expect.poll', code)
        self.assertEqual(out['unsupported'], [])

    def test_text_mode_has_no_number_logic(self):
        steps = [{'no': 1, 'type': 'capture', 'target': _pw_target('已启用'),
                  'capture': {'var': 'status', 'mode': 'text', 'nth': 1}}]
        code = spec_render.render(steps, title='t')['code']
        self.assertIn('const status = (await', code)
        self.assertNotIn('status_nums', code)

    def test_two_variables_do_not_poll(self):
        steps = [{'no': 1, 'type': 'assert',
                  'intent': {'type': 'values_match', 'left_var': 'total',
                             'right_var': 'filtered', 'op': 'not_equal',
                             'compare': 'auto'}}]
        code = spec_render.render(steps, title='t')['code']
        self.assertIn('throw new Error', code)
        self.assertNotIn('expect.poll', code)

    def test_constant_right_side_renders_a_literal(self):
        steps = [{'no': 1, 'type': 'assert',
                  'intent': {'type': 'values_match', 'left_var': 'total',
                             'right_const': '0', 'op': 'not_equal',
                             'compare': 'auto'}}]
        code = spec_render.render(steps, title='t')['code']
        self.assertIn('__acNum("0")', code)
        self.assertIn('常量 = ', code)
        # 常量是定值，没有「还没刷出来」这回事，不该被包进轮询。
        self.assertNotIn('expect.poll', code)

    def test_constant_with_template_syntax_does_not_break_the_script(self):
        """常量里出现反引号 / ${ 不能把生成的脚本弄坏：用拼接而不是模板字面量。"""
        steps = [{'no': 1, 'type': 'assert',
                  'intent': {'type': 'values_match', 'left_var': 'total',
                             'right_const': 'a`b${c}', 'op': 'equal',
                             'compare': 'text'}}]
        code = spec_render.render(steps, title='t')['code']
        self.assertIn('a`b${c}', code)
        self.assertNotIn('${a`b', code)


class GeneratedRegexTest(unittest.TestCase):
    """生成物里那条数字正则不能含反斜杠。

    Robot 的测试数据格式把反斜杠当转义符，写 `\\d` 会被吃成 `d`，正则退化成
    `d{1,3}`，一个数字都匹配不到——而 `--dryrun` 查不出来（语法本身没错），
    只有真跑才会在「提取变量」那步失败。这个 bug 真实发生过一次，所以这里
    既查源码文本，也真起 robot 跑一遍。
    """

    def test_emit_prompt_has_no_backslash_regex(self):
        src = Path(emit.__file__).read_text(encoding='utf-8')
        self.assertIn('[0-9]{1,3}(?:,[0-9]{3})', src)
        self.assertNotIn(r'\d{1,3}(?:,\d{3})', src,
                         '说明文本里又出现了 \\d：Robot 会把反斜杠吃掉')

    def test_spec_render_has_no_backslash_regex(self):
        src = Path(spec_render.__file__).read_text(encoding='utf-8')
        self.assertNotIn(r'\d{1,3}(?:,\d{3})', src)
        steps = [{'no': 1, 'type': 'capture', 'target': _pw_target('共 27 条'),
                  'capture': {'var': 'total', 'mode': 'number', 'nth': 1}}]
        code = spec_render.render(steps, title='t')['code']
        self.assertIn('[0-9]{1,3}', code)

    def test_values_module_uses_same_pattern(self):
        self.assertEqual(values.extract_numbers('共 915 条'), ['915'])

    @unittest.skipUnless(RF_PYTHON, '没有可用的 robot 解释器')
    def test_pattern_survives_robot_escaping(self):
        """真跑一遍：把提示词里的正则原样搬进 .robot，能提到数字才算数。"""
        tmp = Path(tempfile.mkdtemp(prefix='cap-regex-'))
        self.addCleanup(shutil.rmtree, tmp, True)
        # code 里没有别的 %，所以这里用 %s 拼是安全的（不能用 f-string：
        # 正则里的 {1,3} 会被当成占位符）。
        code = (
            '*** Settings ***\n'
            'Library    String\n\n'
            '*** Test Cases ***\n'
            '提取\n'
            '    ${raw}=    Set Variable    共 915 条\n'
            "    ${numbers}=    Evaluate    re.findall(r'%s', '''${raw}''')    modules=re\n"
            '    Should Be True    len($numbers) >= 1    未能从原文提取第 1 个数字：${raw}\n'
            "    ${v}=    Evaluate    float($numbers[0].replace(',', ''))\n"
            '    Should Be Equal As Strings    ${v}    915.0\n'
        ) % NUMBER_PATTERN
        path = tmp / 'case.robot'
        path.write_text(code, encoding='utf-8')
        result = subprocess.run(
            [RF_PYTHON, '-m', 'robot', '--outputdir', str(tmp / 'out'),
             '--log', 'NONE', '--report', 'NONE', str(path)],
            capture_output=True, text=True, encoding='utf-8', errors='replace', timeout=180)
        self.assertEqual(result.returncode, 0,
                         '生成的提取代码在 Robot 里跑不通：\n%s' % (result.stdout or '')[-800:])


class RenameTest(_Base):
    def test_rename_updates_references(self):
        """改变量名要连后面的引用一起改，否则断言指向一个不存在的名字。"""
        session = self.session([self.recorded()])
        session.add_capture_step({'target_alias': '共 27 条', 'var': 'total'})
        session.add_intent_step(intent.validate(
            {'type': 'values_match', 'left_var': 'total', 'target': '共 27 条'},
            session.aliases()))
        capture = [s for s in session._steps if s['type'] == 'capture'][0]
        session.update_step(capture['no'], {'var': 'sum'})
        assert_step = [s for s in session._steps if s['type'] == 'assert'][0]
        self.assertEqual(assert_step['intent']['left_var'], 'sum')

    def test_rename_rejects_taken_name(self):
        session = self.session([self.recorded()])
        session.add_capture_step({'target_alias': '共 27 条', 'var': 'total'})
        session.add_capture_step({'target_alias': '共 27 条', 'var': 'other'})
        first = [s for s in session._steps if s['type'] == 'capture'][0]
        with self.assertRaises(RecordingError):
            session.update_step(first['no'], {'var': 'other'})


class CaptureEditTest(_Base):
    """编辑已有提取步骤：改名、重新拾取、改取法，用的都是新建那张表单。"""

    def _capture(self, session):
        return [s for s in session._steps if s['type'] == 'capture'][0]

    def test_repick_keeps_other_fields(self):
        """重新拾取只换元素，变量名和取法不能被顺手清掉。"""
        session = self.session([self.recorded('共 27 条', no=1),
                                self.recorded('共 915 条', no=2)])
        session.add_capture_step({'target_alias': '共 27 条', 'var': 'total',
                                  'mode': 'number', 'nth': 2})
        capture = self._capture(session)
        session.update_step(capture['no'], {'target_alias': '共 915 条'})
        self.assertEqual(capture['target']['alias'], '共 915 条')
        self.assertEqual(capture['capture'], {'var': 'total', 'mode': 'number', 'nth': 2})

    def test_switch_mode_and_index(self):
        session = self.session([self.recorded()])
        session.add_capture_step({'target_alias': '共 27 条', 'var': 'total'})
        capture = self._capture(session)
        session.update_step(capture['no'], {'mode': 'text', 'nth': 1})
        self.assertEqual(capture['capture']['mode'], 'text')
        self.assertEqual(capture['capture']['nth'], 1)

    def test_unknown_alias_rejected(self):
        """拾不到的元素不能靠手写名字混进来：那要等回放才暴露。"""
        session = self.session([self.recorded()])
        session.add_capture_step({'target_alias': '共 27 条', 'var': 'total'})
        capture = self._capture(session)
        with self.assertRaises(RecordingError):
            session.update_step(capture['no'], {'target_alias': '页面上没有这个'})
        self.assertEqual(capture['target']['alias'], '共 27 条')


class CaptureWaitTest(_Base):
    """提取前的固定等待。

    页面刷新后接口还没回来，元素是在的、文本还是上一轮的。读早了会把旧数字存进变量，
    后面那条两值比较照样「通过」，但比的是过期数据——比直接报错难查得多。
    """

    def _capture(self, session):
        return [s for s in session._steps if s['type'] == 'capture'][0]

    def test_insert_keeps_wait(self):
        session = self.session([self.recorded()])
        session.add_capture_step({'target_alias': '共 27 条', 'var': 'total', 'wait': 2})
        self.assertEqual(self._capture(session)['capture']['wait'], 2)

    def test_insert_without_wait_stays_clean(self):
        """老客户端不传 wait，配置里就不该凭空多一个 0 —— 生成时才不会冒出 Sleep 0s。"""
        session = self.session([self.recorded()])
        session.add_capture_step({'target_alias': '共 27 条', 'var': 'total'})
        self.assertNotIn('wait', self._capture(session)['capture'])

    def test_edit_sets_and_clears(self):
        session = self.session([self.recorded()])
        session.add_capture_step({'target_alias': '共 27 条', 'var': 'total'})
        step = self._capture(session)
        session.update_step(step['no'], {'wait': 5})
        self.assertEqual(step['capture']['wait'], 5)
        session.update_step(step['no'], {'wait': 0})
        self.assertNotIn('wait', step['capture'], '0 表示不等，要把键摘掉')

    def test_out_of_range_rejected(self):
        session = self.session([self.recorded()])
        session.add_capture_step({'target_alias': '共 27 条', 'var': 'total'})
        step = self._capture(session)
        for bad in (-1, 31, 'abc'):
            with self.assertRaises(RecordingError):
                session.update_step(step['no'], {'wait': bad})

    def test_payload_carries_wait(self):
        session = self.session([self.recorded()])
        session.add_capture_step({'target_alias': '共 27 条', 'var': 'total', 'wait': 2})
        step = self._capture(session)
        payload = emit._payload('robot-selenium', session._steps, 'x.robot', 't', {}, [])
        item = [s for s in payload['steps'] if s.get('type') == 'capture'][0]
        self.assertEqual(item['capture']['wait'], 2)


class CaptureRunWaitTest(unittest.TestCase):
    """回放侧：先等，再读。等和读的顺序不能反。"""

    def _run(self, wait):
        events = []
        step = {'type': 'capture', 'target': {'alias': 't'},
                'capture': {'var': 'total', 'mode': 'number', 'nth': 1}}
        if wait is not None:
            step['capture']['wait'] = wait

        page = mock.Mock()
        page.wait_for_timeout.side_effect = lambda ms: events.append(('wait', ms))

        def fake_locator(p, t, f):
            events.append(('read', None))
            return _Loc('共 27 条'), {'kind': 'x'}

        with mock.patch.object(replay, '_locator', fake_locator):
            replay._do_capture(step, page, 'playwright-ts', {})
        return events

    def test_waits_before_reading(self):
        events = self._run(2)
        self.assertEqual(events[0], ('wait', 2000))
        self.assertEqual(events[1][0], 'read')

    def test_missing_wait_does_not_wait(self):
        self.assertEqual(self._run(None), [('read', None)])

    def test_zero_does_not_wait(self):
        self.assertEqual(self._run(0), [('read', None)])


if __name__ == '__main__':
    unittest.main()
