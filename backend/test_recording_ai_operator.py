import json
import threading
import time
import unittest
from unittest import mock

from app.services.recording import ai_operator


class CasePromptTest(unittest.TestCase):
    def test_steps_parse_json_array_and_strip_label(self):
        case = {
            'title': '忘记密码',
            'module': '登录',
            'preconditions': '前置条件:已打开登录页',
            'steps': json.dumps(['步骤：点击“忘记密码”', '步骤:等待跳转'], ensure_ascii=False),
            'expected': '预期:进入密码找回页面',
        }
        self.assertEqual(ai_operator.case_steps(case), ['点击“忘记密码”', '等待跳转'])
        self.assertEqual(ai_operator.case_preconditions(case), ['已打开登录页'])
        self.assertEqual(ai_operator.case_expected(case), ['进入密码找回页面'])

    def test_steps_parse_plain_lines(self):
        case = {'steps': '步骤1：打开页面\n步骤2：点击登录\n\n'}
        self.assertEqual(ai_operator.case_steps(case), ['打开页面', '点击登录'])

    def test_prompt_contains_case_and_url(self):
        case = {
            'title': '忘记密码',
            'module': '登录',
            'priority': 'P1',
            'preconditions': '已打开登录页',
            'steps': json.dumps(['点击“忘记密码”', '等待跳转'], ensure_ascii=False),
            'expected': '进入密码找回页面',
        }
        prompt = ai_operator.build_prompt(case, 'http://127.0.0.1:8080/login')
        self.assertIn('http://127.0.0.1:8080/login', prompt)
        self.assertIn('忘记密码', prompt)
        self.assertIn('1. 点击“忘记密码”', prompt)
        self.assertIn('进入密码找回页面', prompt)
        self.assertIn('只输出约定的 JSON', prompt)


class ResultAndEventsTest(unittest.TestCase):
    def test_parse_result_plain_and_fenced(self):
        raw = '{"ok": true, "summary": "通过", "steps": [{"no": 1, "status": "passed"}], "error": ""}'
        self.assertTrue(ai_operator.parse_result(raw)['ok'])
        fenced = '说明如下\n```json\n{"ok": false, "summary": "失败", "steps": []}\n```'
        result = ai_operator.parse_result(fenced)
        self.assertFalse(result['ok'])
        self.assertEqual(result['summary'], '失败')

    def test_parse_result_with_surrounding_text(self):
        raw = '执行完了，结论：{"ok": true, "summary": "ok", "steps": []} 以上。'
        self.assertEqual(ai_operator.parse_result(raw)['summary'], 'ok')
        self.assertIsNone(ai_operator.parse_result('没有 JSON'))
        self.assertIsNone(ai_operator.parse_result('{"foo": 1}'))

    def test_short_tool_name(self):
        self.assertEqual(ai_operator._short_tool_name('playwright-test_browser_click'),
                         'browser_click')
        self.assertEqual(ai_operator._short_tool_name('playwright-test-browser_snapshot'),
                         'browser_snapshot')
        self.assertEqual(ai_operator._short_tool_name('playwright-test_browser_navigate'),
                         'browser_navigate')

    def test_events_from_messages(self):
        messages = [
            {'info': {'role': 'user'}, 'parts': [{'type': 'text', 'text': '请执行'}]},
            {'info': {'role': 'assistant'}, 'parts': [
                {'type': 'text', 'text': '我先打开页面'},
                {'type': 'tool', 'callID': 'c1', 'tool': 'playwright-test_browser_navigate',
                 'state': {'status': 'completed', 'input': {'url': 'http://x'},
                           'title': '打开登录页', 'output': 'ok'}},
                {'type': 'tool', 'callID': 'c2', 'tool': 'playwright-test_browser_click',
                 'state': {'status': 'error', 'input': {'ref': 'e1'}, 'error': 'not found'}},
                {'type': 'tool', 'callID': 'c3', 'tool': 'playwright-test_browser_snapshot',
                 'state': {'status': 'pending'}},
                {'type': 'tool', 'callID': 'c4', 'tool': 'playwright-test_browser_type',
                 'state': {'status': 'running', 'input': {'ref': 'e2', 'text': 'abc'}}},
                {'type': 'text', 'text': '{"ok": true, "summary": "通过", "steps": []}'},
            ]},
        ]
        events = ai_operator._events_from_messages(messages)
        self.assertEqual([event['kind'] for event in events], ['text', 'tool', 'tool', 'tool'])
        self.assertEqual(events[0]['text'], '我先打开页面')
        self.assertEqual(events[1]['tool'], 'browser_navigate')
        self.assertEqual(events[1]['status'], 'completed')
        self.assertEqual(events[1]['title'], '打开登录页')
        self.assertEqual(events[2]['status'], 'error')
        self.assertIn('not found', events[2]['output'])
        self.assertEqual(events[3]['status'], 'running')
        self.assertNotIn('c3', [event['id'] for event in events])

    def test_last_assistant_text_skips_other_roles(self):
        messages = [
            {'info': {'role': 'assistant'}, 'parts': [{'type': 'text', 'text': '第一轮'}]},
            {'info': {'role': 'assistant'}, 'parts': [{'type': 'text', 'text': '最终结论'}]},
            {'info': {'role': 'user'}, 'parts': [{'type': 'text', 'text': '用户'}]},
        ]
        self.assertEqual(ai_operator._last_assistant_text(messages), '最终结论')


class RunRegistryTest(unittest.TestCase):
    def setUp(self):
        with ai_operator._RUNS_LOCK:
            ai_operator._RUNS.clear()
            ai_operator._CONTROLS.clear()

    def tearDown(self):
        with ai_operator._RUNS_LOCK:
            for control in ai_operator._CONTROLS.values():
                control['cancel'].set()
            ai_operator._RUNS.clear()
            ai_operator._CONTROLS.clear()

    def test_rejects_second_run_and_supports_cancel(self):
        started = threading.Event()
        finished = threading.Event()

        def fake_run(job_id, app_config, case, page_url, model, timeout, cancel_event):
            ai_operator._set(job_id, status='running')
            started.set()
            while not cancel_event.wait(0.05):
                pass
            ai_operator._kick(job_id, 'cancelled', '已取消本次执行')
            finished.set()

        case = {'id': 'case-1', 'title': '用例', 'steps': '["步骤：打开页面"]'}
        with mock.patch.object(ai_operator, '_run_job', side_effect=fake_run):
            job = ai_operator.start_case_run({}, case, 'http://127.0.0.1:8080', 'p/m')
            self.assertTrue(started.wait(1))
            self.assertIn(job['status'], ('starting', 'running'))
            self.assertEqual(job['case']['id'], 'case-1')
            with self.assertRaises(ai_operator.OperatorBusy):
                ai_operator.start_case_run({}, case, 'http://127.0.0.1:8080', 'p/m')
            cancelled = ai_operator.cancel_run(job['id'])
            self.assertTrue(cancelled['cancelling'])
            self.assertTrue(finished.wait(1))
            self.assertEqual(ai_operator.get_run(job['id'])['status'], 'cancelled')
            self.assertEqual(ai_operator.get_run(job['id'])['error'], '已取消本次执行')

    def test_validation(self):
        with self.assertRaises(ValueError):
            ai_operator.start_case_run({}, {'id': ''}, 'http://x', 'p/m')
        with self.assertRaises(ValueError):
            ai_operator.start_case_run({}, {'id': 'c'}, '', 'p/m')
        with self.assertRaises(ValueError):
            ai_operator.start_case_run({}, {'id': 'c'}, 'http://x', '')
        self.assertIsNone(ai_operator.get_run('missing'))


if __name__ == '__main__':
    unittest.main()
