"""表格断言的动态时间条件：意图校验 / 生成载荷 / 运行时判定。

录制时操作日志的时间列会录到一个具体时间戳（2026-12-29 17:11:18），写死进脚本
第二天必挂。时间列改成在回放时按「现在」判断：最近 N 分钟 / 今天 / 格式正确。
判定逻辑只加在 table_probe.MATCH_JS 里——平台验证、RF 库、Playwright utils
跑的是同一段 JS。
"""
import ast
import datetime
import sys
import types
import unittest
from unittest import mock

from playwright.sync_api import sync_playwright

from app.services.recording import emit, intent, table_bundle, table_probe

FMT = 'YYYY-MM-DD HH:mm:ss'
RECENT = {'mode': 'recent', 'format': FMT, 'minutes': 10, 'tolerance': 60}


def row_intent(columns, **over):
    raw = {
        'type': 'row_match',
        'table': {
            'rows_selector': 'tbody tr',
            'header_selector': 'thead th',
            'headers': ['操作', '操作时间'],
            'alias': '操作日志',
            'route': '/log',
            'page_index': 0,
        },
        'columns': columns,
        'scope': 'first',
    }
    raw.update(over)
    return raw


def time_col(rule=None, **over):
    col = {'header': '操作时间', 'index': 1, 'op': 'time', 'time': rule or RECENT}
    col.update(over)
    return col


class TimeIntentTest(unittest.TestCase):
    def test_recent_normalized_with_defaults(self):
        checked = intent.validate(row_intent([
            {'header': '操作', 'index': 0, 'value': '导入'},
            {'header': '操作时间', 'index': 1, 'op': 'time',
             'time': {'mode': 'recent', 'format': FMT}},
        ]), [])
        self.assertEqual('time', checked['columns'][1]['op'])
        self.assertEqual('', checked['columns'][1]['value'])
        self.assertEqual({'mode': 'recent', 'format': FMT, 'minutes': 1, 'tolerance': 60},
                         checked['columns'][1]['time'])
        # 文本列还是老形状，不凭空多出 time 字段
        self.assertNotIn('time', checked['columns'][0])

    def test_today_and_format_keep_only_mode_and_format(self):
        for rule, mode in (
                ({'mode': 'today', 'format': FMT}, 'today'),
                ({'mode': 'format', 'format': 'HH:mm:ss'}, 'format')):
            checked = intent.validate(row_intent([time_col(rule)]), [])
            self.assertEqual({'mode': mode, 'format': rule['format']},
                             checked['columns'][0]['time'])

    def test_timezone_is_canonicalized(self):
        for raw, want in (('UTC', 'UTC'), ('+8', '+08:00'), ('+08:00', '+08:00'),
                          ('-0530', '-05:30'), ('  ', None)):
            rule = dict(RECENT, timezone=raw)
            checked = intent.validate(row_intent([time_col(rule)]), [])
            self.assertEqual(want, checked['columns'][0]['time'].get('timezone'), raw)

    def test_rejects_bad_rule_and_format(self):
        bad_rules = [
            {'mode': 'yesterday', 'format': FMT},
            {'mode': 'recent', 'format': ''},
            {'mode': 'recent', 'format': 'YYYY-MM-DD HH:mm:ss.SSS'},
            {'mode': 'recent', 'format': 'YYYY-MM-DD HH'},
            {'mode': 'recent', 'format': 'MM-DD HH:mm:ss'},
            {'mode': 'recent', 'format': 'HH:mm:ss'},
            {'mode': 'today', 'format': 'HH:mm:ss'},
            {'mode': 'recent', 'format': 'DD-MM-YYYY HH:mm:ss'},
            {'mode': 'recent', 'format': 'YYYY-YYYY-MM-DD HH:mm:ss'},
            {'mode': 'recent', 'format': 'YYYY年MM月DD日 HH:mm:ss'},
            {'mode': 'recent', 'format': FMT, 'minutes': 0},
            {'mode': 'recent', 'format': FMT, 'minutes': 1441},
            {'mode': 'recent', 'format': FMT, 'minutes': 'abc'},
            {'mode': 'recent', 'format': FMT, 'minutes': 1.5},
            {'mode': 'recent', 'format': FMT, 'tolerance': -1},
            {'mode': 'recent', 'format': FMT, 'tolerance': 3601},
            {'mode': 'recent', 'format': FMT, 'timezone': 'CST'},
            {'mode': 'recent', 'format': FMT, 'timezone': '+15:00'},
            {'mode': 'recent', 'format': FMT, 'timezone': '+08:60'},
        ]
        for rule in bad_rules:
            with self.assertRaises(intent.IntentError, msg=repr(rule)):
                intent.validate(row_intent([time_col(rule)]), [])
        with self.assertRaises(intent.IntentError):
            intent.validate(row_intent([{'header': '操作时间', 'index': 1, 'op': 'time'}]), [])

    def test_custom_format_and_time_only_format_allowed_for_format_mode(self):
        for fmt in ('YYYY/MM/DD HH:mm:ss', 'YYYY.MM.DD HH:mm', 'YYYY-MM-DDTHH:mm:ss',
                    'YYYYMMDD HHmmss', 'HH:mm:ss'):
            mode = 'format'
            checked = intent.validate(row_intent([time_col({'mode': mode, 'format': fmt})]), [])
            self.assertEqual(fmt, checked['columns'][0]['time']['format'])

    def test_time_only_columns_do_not_need_text_value(self):
        checked = intent.validate(row_intent([time_col()]), [])
        self.assertEqual(1, len(checked['columns']))
        # 文本列空值仍然要拦
        with self.assertRaises(intent.IntentError):
            intent.validate(row_intent([{'header': '操作', 'index': 0, 'value': ' '}]), [])


class TimePayloadTest(unittest.TestCase):
    def _step(self, columns, **over):
        checked = intent.validate(row_intent(columns, **over), [])
        return {'no': 4, 'type': 'assert', 'intent': checked}

    def test_rf_payload_emits_time_dict_literal(self):
        step = self._step([
            {'header': '操作', 'index': 0, 'value': '导入'},
            time_col(),
        ])
        payload = emit._row_assert_payload(step, emit.RF_FRAMEWORK, '${日志表格行}')
        self.assertEqual(
            [['操作', 0, '导入'],
             {'header': '操作时间', 'index': 1, 'op': 'time', 'time': RECENT}],
            payload['conditions'])
        literal = payload['call'].split('    ')[2]
        parsed = ast.literal_eval(literal)
        self.assertEqual([('操作', 0, '导入'), payload['conditions'][1]], parsed)
        self.assertIn("'op': 'time'", payload['call'])
        self.assertIn("'minutes': 10", payload['call'])

    def test_pw_payload_emits_time_object(self):
        step = self._step([time_col()])
        payload = emit._row_assert_payload(step, emit.PW_FRAMEWORK)
        self.assertEqual([{'header': '操作时间', 'index': 1, 'op': 'time', 'time': RECENT}],
                         payload['conditions'])
        self.assertIn('"op": "time"', payload['call'])
        self.assertIn('"mode": "recent"', payload['matches_call'])
        self.assertIn("'first'", payload['call'])

    def test_timezone_kept_in_payload(self):
        rule = dict(RECENT, timezone='UTC')
        payload = emit._row_assert_payload(
            self._step([time_col(rule)]), emit.RF_FRAMEWORK, '${x}')
        self.assertIn("'timezone': 'UTC'", payload['call'])

    def test_plan_step_includes_time_rule(self):
        described = emit._plan_step(self._step([
            {'header': '操作', 'index': 0, 'value': '导入'},
            time_col(),
        ]))
        cols = described['intent']['columns']
        self.assertEqual({'header': '操作', 'value': '导入'}, cols[0])
        self.assertEqual({'header': '操作时间', 'value': '', 'op': 'time',
                          'time': RECENT}, cols[1])

    def test_prompt_mentions_dynamic_time(self):
        # 写手看到的规则里要明确「时间列已拼好，不要写死录制时间」。
        self.assertIn('op=time', emit.FRAMEWORK_RULES[emit.RF_FRAMEWORK])
        self.assertIn('"time"', emit.FRAMEWORK_RULES[emit.PW_FRAMEWORK])


class TimeLibraryTest(unittest.TestCase):
    def setUp(self):
        stubs = {
            'robot': types.ModuleType('robot'),
            'robot.api': types.ModuleType('robot.api'),
            'robot.libraries': types.ModuleType('robot.libraries'),
            'robot.libraries.BuiltIn': types.ModuleType('robot.libraries.BuiltIn'),
        }
        stubs['robot.api'].logger = mock.Mock()
        stubs['robot.libraries.BuiltIn'].BuiltIn = lambda: mock.Mock()
        patcher = mock.patch.dict(sys.modules, stubs)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.ns = {'__name__': 'TableLibrary'}
        exec(compile(table_bundle.TABLE_PY, 'TableLibrary.py', 'exec'), self.ns)
        self.lib = self.ns['TableLibrary']()

    def test_python_conditions_keep_time_rule(self):
        raw = "[('操作', 0, '导入'), {'header': '操作时间', 'index': 1, 'op': 'time', " \
              "'time': {'mode': 'recent', 'format': '%s', 'minutes': 10, 'tolerance': 60}}]" % FMT
        checks = self.lib._conditions(raw)
        self.assertEqual(2, len(checks))
        self.assertEqual('time', checks[1]['op'])
        self.assertEqual(RECENT, checks[1]['time'])
        # 老的三元组照常能读
        self.assertNotIn('op', checks[0])

    def test_python_failure_describes_time_and_near_miss(self):
        checks = self.lib._conditions([
            ('操作', 0, '导入'),
            {'header': '操作时间', 'index': 1, 'op': 'time', 'time': RECENT},
        ])
        text = self.lib._failure(checks, 'first', {
            'total': 2, 'nearMiss': {
                'at': 1, 'header': '操作时间', 'value': '2026-12-29 10:00:00',
                'reason': '不在最近 10 分钟内（早于窗口）'},
            'sample': [{'at': 1, 'cells': ['导入', '2026-12-29 10:00:00']}],
        })
        self.assertIn('操作 包含 导入', text)
        self.assertIn('操作时间 在最近 10 分钟内（格式 %s，允许误差 60 秒）' % FMT, text)
        self.assertIn('最接近的第 1 行「操作时间」= "2026-12-29 10:00:00"', text)

    def test_rf_library_passes_time_condition_and_fails_readably(self):
        lib = self.ns['TableLibrary']()
        fake = mock.Mock()
        fake.driver.execute_script.return_value = {
            'ok': False, 'total': 2,
            'nearMiss': {'at': 1, 'header': '操作时间', 'value': '2026-12-29 10:00:00',
                         'reason': '不在最近 10 分钟内（早于窗口）'},
            'sample': [{'at': 1, 'cells': ['导入', '2026-12-29 10:00:00']}],
        }
        lib._selenium = fake
        with self.assertRaises(AssertionError) as ctx:
            lib.assert_table_row('tbody tr', [{'header': '操作时间', 'index': 1,
                                               'op': 'time', 'time': RECENT}], scope='first')
        arg = fake.driver.execute_script.call_args[0][1]
        self.assertEqual('time', arg['columns'][0]['op'])
        self.assertEqual(RECENT, arg['columns'][0]['time'])
        msg = str(ctx.exception)
        self.assertIn('在最近 10 分钟内', msg)
        self.assertIn('最接近的第 1 行', msg)

    def test_ts_library_knows_time_conditions(self):
        body = table_bundle.TABLE_TS
        self.assertIn('export type RowTimeRule', body)
        self.assertIn('function normalizeCondition', body)
        self.assertIn('function timeRuleText', body)
        self.assertIn('最接近的第', body)
        self.assertIn('timeHit', body)


class FakeFrame:
    def __init__(self, result):
        self.result = result
        self.arg = None

    def evaluate(self, script, arg=None):
        self.arg = arg
        return self.result


class TimeCheckTest(unittest.TestCase):
    def _intent(self, rule=None):
        return intent.validate(row_intent([
            {'header': '操作', 'index': 0, 'value': '导入'},
            time_col(rule),
        ]), [])

    def test_forwards_time_config_and_describes_expected(self):
        frame = FakeFrame({'ok': True, 'index': 0, 'row': ['导入', '2026-12-29 17:11:18'],
                           'cells': ['导入', '2026-12-29 17:11:18'],
                           'total': 2, 'headers': ['操作', '操作时间']})
        result = table_probe.check(frame, self._intent())
        self.assertTrue(result['ok'])
        col = frame.arg['columns'][1]
        self.assertEqual('time', col['op'])
        self.assertEqual(RECENT, col['time'])
        self.assertIn('操作时间 在最近 10 分钟内（格式 %s，允许误差 60 秒）' % FMT,
                      result['expected'])

    def test_near_miss_reason_shown(self):
        frame = FakeFrame({'ok': False, 'total': 2, 'sample': [], 'nearMiss': {
            'at': 1, 'header': '操作时间', 'value': '2026-12-29 10:00:00',
            'reason': '不在最近 10 分钟内（早于窗口，当前 2026-12-29 18:00:00，允许误差 60 秒）'}})
        result = table_probe.check(frame, self._intent())
        self.assertFalse(result['ok'])
        self.assertIn('最接近的第 1 行「操作时间」= "2026-12-29 10:00:00"', result['detail'])
        self.assertIn('不在最近 10 分钟内', result['detail'])


PAGE = (
    '<!doctype html><html><head><meta charset="utf-8"></head><body>'
    '<table><thead><tr><th>操作</th><th>操作时间</th></tr></thead><tbody>'
    '<tr><td>导入</td><td id="t1">2026-12-29 17:55:00</td></tr>'
    '<tr><td>删除</td><td id="t2">2026-12-29 10:00:00</td></tr>'
    '</tbody></table></body></html>'
)


def _ts(hour, minute=0, second=0, day=29, month=12, year=2026):
    return int(datetime.datetime(year, month, day, hour, minute, second).timestamp() * 1000)


class TimeMatchBrowserTest(unittest.TestCase):
    """真实 Chromium 里跑 MATCH_JS：时间判定必须用浏览器侧同一段逻辑。"""

    @classmethod
    def setUpClass(cls):
        cls.pw = sync_playwright().start()
        cls.browser = cls.pw.chromium.launch(headless=True)
        cls.page = cls.browser.new_page()
        cls.page.set_content(PAGE)

    @classmethod
    def tearDownClass(cls):
        cls.browser.close()
        cls.pw.stop()

    def ev(self, columns, now_ms=None, scope='first', rows='tbody tr'):
        args = {'rows': rows, 'headerSelector': '', 'columns': columns,
                'scope': scope, 'scopeRows': ''}
        if now_ms is not None:
            args['nowMs'] = now_ms
        return self.page.evaluate(table_probe.MATCH_JS, args)

    def cols(self, value, rule, op='导入'):
        return [{'header': '操作', 'index': 0, 'value': op},
                {'header': '操作时间', 'index': 1, 'value': '', 'op': 'time', 'time': rule}]

    def test_recent_passes_first_row_and_reports_near_miss(self):
        now = _ts(18, 0, 0)
        res = self.ev(self.cols('导入', RECENT), now)
        self.assertTrue(res['ok'], res)
        self.assertEqual(0, res['index'])
        # 最近 1 分钟 + 无容差：17:55 已经过去 5 分钟，不成立，但要带出最接近的一行
        miss = self.ev(self.cols('导入', dict(RECENT, minutes=1, tolerance=0)), now)
        self.assertFalse(miss['ok'])
        self.assertEqual(1, miss['nearMiss']['at'])
        self.assertIn('不在最近 1 分钟内', miss['nearMiss']['reason'])
        self.assertIn('2026-12-29 18:00:00', miss['nearMiss']['reason'])

    def test_tolerance_edges_and_future(self):
        now = _ts(18, 0, 0)
        # 17:55 过去 300 秒：1 分钟 + 容差 240 秒刚好够（300 <= 60+240）
        self.assertTrue(self.ev(self.cols('导入', dict(RECENT, minutes=1, tolerance=240)), now)['ok'])
        self.assertFalse(self.ev(self.cols('导入', dict(RECENT, minutes=1, tolerance=239)), now)['ok'])
        # 未来时间只允许容差范围内的时钟偏差
        page_now = _ts(17, 54, 0)
        self.assertTrue(self.ev(self.cols('导入', dict(RECENT, minutes=10, tolerance=60)), page_now)['ok'])
        early = _ts(17, 54, 0)
        self.assertFalse(self.ev(self.cols('导入', dict(RECENT, minutes=10, tolerance=30)), early)['ok'])

    def test_today_uses_runtime_date(self):
        self.assertTrue(self.ev(self.cols('导入', {'mode': 'today', 'format': FMT}),
                                _ts(23, 0, 0))['ok'])
        miss = self.ev(self.cols('导入', {'mode': 'today', 'format': FMT}),
                       _ts(0, 0, 0, day=30))
        self.assertFalse(miss['ok'])
        self.assertIn('不是今天', miss['nearMiss']['reason'])
        self.assertIn('2026-12-30', miss['nearMiss']['reason'])

    def test_format_mode_checks_shape_and_calendar(self):
        res = self.ev(self.cols('导入', {'mode': 'format', 'format': FMT}))
        self.assertTrue(res['ok'])
        self.page.evaluate("document.getElementById('t1').textContent = '2026-02-30 10:00:00'")
        try:
            bad = self.ev(self.cols('导入', {'mode': 'format', 'format': FMT}))
            self.assertFalse(bad['ok'])
            self.assertIn('不是合法日期', bad['nearMiss']['reason'])
        finally:
            self.page.evaluate("document.getElementById('t1').textContent = '2026-12-29 17:55:00'")

    def test_date_only_minute_and_time_only_formats(self):
        self.page.evaluate("document.getElementById('t1').textContent = '2026-12-29'")
        try:
            self.assertTrue(self.ev(self.cols('导入', {'mode': 'today', 'format': 'YYYY-MM-DD'}),
                                    _ts(12, 0, 0))['ok'])
            self.assertFalse(self.ev(self.cols('导入', {'mode': 'recent', 'format': 'YYYY-MM-DD',
                                                        'minutes': 10, 'tolerance': 0}),
                                     _ts(12, 0, 0))['ok'])
        finally:
            self.page.evaluate("document.getElementById('t1').textContent = '2026-12-29 17:55'")
        self.assertTrue(self.ev(self.cols('导入', {'mode': 'recent', 'format': 'YYYY-MM-DD HH:mm',
                                                   'minutes': 10, 'tolerance': 60}),
                                _ts(18, 0, 0))['ok'])
        self.page.evaluate("document.getElementById('t1').textContent = '17:55:00'")
        try:
            self.assertTrue(self.ev(self.cols('导入', {'mode': 'format',
                                                       'format': 'HH:mm:ss'}))['ok'])
        finally:
            self.page.evaluate("document.getElementById('t1').textContent = '2026-12-29 17:55:00'")

    def test_timezone_and_midnight_boundary(self):
        now = _ts(18, 0, 0)  # 2026-12-29 18:00:00 +08:00
        # 同一单元格按 UTC 读是 09:55，按 +08:00 读是 17:55
        utc = dict(RECENT, timezone='UTC')
        local = dict(RECENT, timezone='+08:00')
        self.assertFalse(self.ev(self.cols('导入', utc), now)['ok'])
        self.assertTrue(self.ev(self.cols('导入', local), now)['ok'])
        # 跨午夜：+08:00 的 00:05 看 23:55 属于最近 15 分钟，但不属于今天
        page_now = _ts(0, 5, 0, day=30)
        self.page.evaluate("document.getElementById('t1').textContent = '2026-12-29 23:55:00'")
        try:
            self.assertTrue(self.ev(self.cols('导入', dict(RECENT, minutes=15, timezone='+08:00')),
                                    page_now)['ok'])
            self.assertFalse(self.ev(self.cols('导入', {'mode': 'today', 'format': FMT,
                                                        'timezone': '+08:00'}), page_now)['ok'])
        finally:
            self.page.evaluate("document.getElementById('t1').textContent = '2026-12-29 17:55:00'")

    def test_check_uses_real_runtime_now(self):
        # 不注入 nowMs：走真实 Date.now()，整条 table_probe.check 链路跑一遍。
        now_text = datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S')
        old_text = (datetime.datetime.now() - datetime.timedelta(hours=3)).strftime(
            '%Y-%m-%d %H:%M:%S')
        page = self.browser.new_page()
        try:
            page.set_content(
                '<table><thead><tr><th>操作</th><th>操作时间</th></tr></thead><tbody>'
                '<tr><td>导入</td><td>%s</td></tr>'
                '<tr><td>删除</td><td>%s</td></tr>'
                '</tbody></table>' % (now_text, old_text))
            checked = intent.validate(row_intent([
                {'header': '操作', 'index': 0, 'value': '导入'},
                time_col(),
            ]), [])
            hit = table_probe.check(page, checked)
            self.assertTrue(hit['ok'], hit)
            self.assertIn('最近 10 分钟内', hit['expected'])

            miss = table_probe.check(page, intent.validate(row_intent([
                {'header': '操作', 'index': 0, 'value': '删除'},
                time_col(dict(RECENT, minutes=1, tolerance=0)),
            ], scope='custom', scope_rows='2'), []))
            self.assertFalse(miss['ok'])
            self.assertIn('最接近的第 2 行「操作时间」', miss['detail'])
        finally:
            page.close()

    def test_any_row_can_match_recent(self):
        now = _ts(18, 0, 0)
        # 首行「导入」不满足操作=删除；任意一行里第二行操作=删除，但时间是旧的
        miss = self.ev(self.cols('删除', RECENT, op='删除'), now, scope='any')
        self.assertFalse(miss['ok'])
        self.assertEqual(2, miss['nearMiss']['at'])
        # 文本条件不满足的行不能算 nearMiss
        no_near = self.ev(self.cols('不存在', dict(RECENT, minutes=1, tolerance=0), op='不存在'),
                          now, scope='any')
        self.assertFalse(no_near.get('nearMiss'))


if __name__ == '__main__':
    unittest.main()
