import http.server
import os
import tempfile
import threading
import time
import unittest
from unittest import mock
from urllib.parse import parse_qs, urlparse

# 用临时数据库启动应用，避免测试改动真实的 storage/app.db。必须在导入 app 之前设置。
_TMP = tempfile.mkdtemp(prefix='recording-routes-')
os.environ['DATABASE_URL'] = 'sqlite:///' + os.path.join(_TMP, 'test.db').replace('\\', '/')

from app import create_app  # noqa: E402
from app.services.opencode_runner import OpenCodeRunner  # noqa: E402
from app.services.recording.session import RecordingSession  # noqa: E402

PAGE = (
    '<!doctype html><html><head><meta charset="utf-8"><title>录制测试</title></head>'
    '<body><input placeholder="用户名"><p>登录成功</p></body></html>'
).encode('utf-8')
MODEL = 'volcengine-plan/deepseek-v4-flash'
START = '/api/automation/recording/start'


class _PageHandler(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.send_header('Content-Type', 'text/html; charset=utf-8')
        self.end_headers()
        self.wfile.write(PAGE)

    def log_message(self, *args):
        pass


def setUpModule():
    global _SERVER, _BASE, _ASK_ENV
    # 这些用例验证的是接口契约，不需要真的起一个 opencode 解析进程。
    _ASK_ENV = os.environ.get('RECORDING_ASK_DAEMON')
    os.environ['RECORDING_ASK_DAEMON'] = '0'
    _SERVER = http.server.ThreadingHTTPServer(('127.0.0.1', 0), _PageHandler)
    threading.Thread(target=_SERVER.serve_forever, daemon=True).start()
    _BASE = 'http://127.0.0.1:%d/index.html' % _SERVER.server_address[1]


def tearDownModule():
    _SERVER.shutdown()
    _SERVER.server_close()
    if _ASK_ENV is None:
        os.environ.pop('RECORDING_ASK_DAEMON', None)
    else:
        os.environ['RECORDING_ASK_DAEMON'] = _ASK_ENV


class RecordingRoutesTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = create_app()
        cls.app.config['TESTING'] = True
        cls.app.config['RECORDING_HEADLESS'] = True
        cls.client = cls.app.test_client()

    def setUp(self):
        # 上一轮可能是「停止但浏览器还开着」的会话，先收掉再开始。
        RecordingSession.dispose_current()
        RecordingSession._current = None

    def tearDown(self):
        session = RecordingSession.current()
        if session is not None:
            session.dispose()

    def _start(self):
        r = self.client.post(START, json={'base_url': _BASE})
        self.assertEqual(r.status_code, 201, r.get_json())
        return r.get_json()

    def _stop(self):
        return self.client.post('/api/automation/recording/stop')

    def _verify(self, intent):
        return self.client.post('/api/automation/recording/verify', json={'intent': intent})

    def test_start_rejects_non_http_url(self):
        r = self.client.post(START, json={'base_url': 'file:///etc/passwd'})
        self.assertEqual(r.status_code, 400)

    def test_start_prefills_target_path_title_and_python(self):
        """录制窗口是独立 profile：目标文件等配置必须随 start 带过去，不能只带 3 项。"""
        class _FakeSession:
            def snapshot(self):
                return {'status': 'recording', 'steps': []}

        body = {
            'base_url': _BASE, 'model': MODEL, 'workspace': 'demo',
            'framework': 'robot-selenium', 'target_path': 'tests/login.robot',
            'title': '登录成功', 'python': 'D:/proj/.venv/Scripts/python.exe',
        }
        with mock.patch.object(RecordingSession, 'start_new', return_value=_FakeSession()) as start:
            r = self.client.post(START, json=body)
        self.assertEqual(r.status_code, 201, r.get_json())
        query = parse_qs(urlparse(start.call_args[1]['panel_url']).query)
        self.assertEqual(query['target_path'], ['tests/login.robot'])
        self.assertEqual(query['title'], ['登录成功'])
        self.assertEqual(query['python'], ['D:/proj/.venv/Scripts/python.exe'])
        self.assertEqual(query['workspace'], ['demo'])

    def test_start_omits_empty_prefill_values(self):
        """空值不能拼进 URL 把录制窗口里的默认值覆盖掉。"""
        class _FakeSession:
            def snapshot(self):
                return {'status': 'recording', 'steps': []}

        with mock.patch.object(RecordingSession, 'start_new', return_value=_FakeSession()) as start:
            r = self.client.post(START, json={'base_url': _BASE, 'target_path': '   ', 'title': ''})
        self.assertEqual(r.status_code, 201, r.get_json())
        query = parse_qs(urlparse(start.call_args[1]['panel_url']).query)
        self.assertNotIn('target_path', query)
        self.assertNotIn('title', query)

    def test_start_is_exclusive_and_stop_is_idempotent(self):
        self._start()
        busy = self.client.post(START, json={'base_url': _BASE})
        self.assertEqual(busy.status_code, 409)

        events = self.client.get('/api/automation/recording/events?after=-1').get_json()
        self.assertEqual(events['status'], 'recording')
        self.assertEqual(events['cursor'], -1)

        stopped = self._stop().get_json()
        self.assertEqual(stopped['status'], 'stopped')
        # 停止 = 结束：统一并排后不再有「浏览器留给拾取」的特例，窗口一并关掉。
        self.assertFalse(stopped['browser_open'])
        self.assertEqual(self._stop().status_code, 200)

    def test_stop_closes_browser_and_rejects_later_actions(self):
        """停止 = 结束：录制浏览器关掉，后续拾取 / 验证都没有页面可读。

        生成、回放、改步骤都不依赖那个窗口，定位复核也已经在停止那一刻算完。
        """
        self._start()
        stopped = self._stop().get_json()
        self.assertEqual(stopped['status'], 'stopped')
        self.assertFalse(stopped['browser_open'])
        # 浏览器一关，拾取与验证就没有页面可读了
        self.assertEqual(self.client.post('/api/automation/recording/pick', json={'on': True}).status_code, 409)
        self.assertEqual(
            self._verify({'type': 'page_text_contains', 'value': '登录成功'}).status_code, 409)
        # 关闭是幂等的，也仍然是 stopped
        self.assertEqual(self.client.post('/api/automation/recording/close').status_code, 200)

    def test_stop_exposes_close_progress(self):
        """停止弹窗靠 closing / close_done 决定什么时候收掉转圈。"""
        self._start()
        stopped = self._stop().get_json()
        self.assertTrue(stopped['closing'])
        self.assertFalse(stopped['close_done'])

        current = {}
        deadline = time.time() + 10
        while time.time() < deadline:
            current = self.client.get('/api/automation/recording/current').get_json()
            if current.get('close_done'):
                break
            time.sleep(0.05)
        self.assertTrue(current.get('close_done'))
        self.assertFalse(current.get('browser_open'))

    def test_verify_reads_the_current_page(self):
        self._start()
        hit = self._verify({'type': 'page_text_contains', 'value': '登录成功'})
        self.assertEqual(hit.status_code, 200, hit.get_json())
        self.assertTrue(hit.get_json()['ok'])
        self.assertIn('登录成功', hit.get_json()['actual'])

        miss = self._verify({'type': 'page_text_contains', 'value': '查无此文'})
        self.assertEqual(miss.status_code, 200, miss.get_json())
        self.assertFalse(miss.get_json()['ok'])
        self.assertIn('没有这段内容', miss.get_json()['detail'])

        url = self._verify({'type': 'url_contains', 'value': 'index.html'})
        self.assertTrue(url.get_json()['ok'])
        self._stop()

    def test_verify_rejected_after_stop(self):
        # 统一并排后停止就关浏览器：没有页面可读，必须明确报 409 而不是给个假结果。
        self._start()
        self._stop()
        r = self._verify({'type': 'page_text_contains', 'value': '登录成功'})
        self.assertEqual(r.status_code, 409)

    def test_verify_rejects_unknown_target(self):
        self._start()
        r = self._verify({'type': 'visible', 'target': '不存在'})
        self.assertEqual(r.status_code, 400)
        self._stop()

    def test_pick_toggles_on_active_session(self):
        self._start()
        on = self.client.post('/api/automation/recording/pick', json={'on': True})
        self.assertEqual(on.status_code, 200)
        self.assertTrue(on.get_json()['pick'])
        off = self.client.post('/api/automation/recording/pick', json={'on': False})
        self.assertFalse(off.get_json()['pick'])
        self._stop()

    def test_sleep_step_keeps_user_text_and_insert_position(self):
        self._start()
        r = self.client.post('/api/automation/recording/steps',
                             json={'intent': {'type': 'sleep', 'seconds': 1}, 'text': '等 1 秒'})
        self.assertEqual(r.status_code, 200, r.get_json())
        last = r.get_json()['steps'][-1]
        self.assertEqual((last['type'], last['text']), ('sleep', '等 1 秒'))

        inserted = self.client.post('/api/automation/recording/steps',
                                    json={'intent': {'type': 'sleep', 'seconds': 2}, 'text': '中间', 'after_no': 1})
        steps = inserted.get_json()['steps']
        self.assertEqual(steps[1]['text'], '中间')
        self.assertEqual([s['no'] for s in steps], list(range(1, len(steps) + 1)))
        self._stop()

    def test_assert_with_timeout_becomes_wait_and_can_be_edited(self):
        """断言和等待是同一个东西：加了最长等待就是 wait，去掉就退回 assert，不用删了重插。"""
        self._start()
        r = self.client.post('/api/automation/recording/steps',
                             json={'intent': {'type': 'page_text_contains', 'value': '登录成功',
                                              'timeout': 30, 'reload': True, 'interval': 5}})
        self.assertEqual(r.status_code, 200, r.get_json())
        step = r.get_json()['steps'][-1]
        self.assertEqual(step['type'], 'wait')
        self.assertEqual(step['intent']['timeout'], 30)
        self.assertTrue(step['intent']['reload'])

        # 改成立即断言：类型跟着退回 assert，等待参数清空
        patched = self.client.patch('/api/automation/recording/steps/%d' % step['no'],
                                    json={'timeout': None, 'reload': False})
        self.assertEqual(patched.status_code, 200, patched.get_json())
        step = patched.get_json()['steps'][-1]
        self.assertEqual(step['type'], 'assert')
        self.assertIsNone(step['intent']['timeout'])
        self.assertFalse(step['intent']['reload'])

        # 只给 timeout 时，没提到的字段保持原值（刷新仍然是关的）
        back = self.client.patch('/api/automation/recording/steps/%d' % step['no'],
                                 json={'timeout': 60})
        step = back.get_json()['steps'][-1]
        self.assertEqual(step['type'], 'wait')
        self.assertFalse(step['intent']['reload'])
        self._stop()

    def test_edit_rejects_reload_without_timeout(self):
        """只勾刷新不给最长等待，等于每刷一次就放弃，必须拦下来。"""
        self._start()
        created = self.client.post('/api/automation/recording/steps',
                                   json={'intent': {'type': 'page_text_contains', 'value': '登录成功'}})
        no = created.get_json()['steps'][-1]['no']
        r = self.client.patch('/api/automation/recording/steps/%d' % no,
                              json={'timeout': None, 'reload': True})
        self.assertEqual(r.status_code, 409, r.get_json())
        self.assertIn('最长等待', r.get_json()['error'])
        self._stop()

    def test_invalid_intent_is_rejected_before_writing(self):
        self._start()
        before = len(self.client.get('/api/automation/recording/current').get_json()['steps'])
        unknown = self.client.post('/api/automation/recording/steps', json={'intent': {'type': 'screenshot'}})
        self.assertEqual(unknown.status_code, 400)
        missing_alias = self.client.post('/api/automation/recording/steps',
                                         json={'intent': {'type': 'visible', 'target': '不存在'}})
        self.assertEqual(missing_alias.status_code, 400)
        after = len(self.client.get('/api/automation/recording/current').get_json()['steps'])
        self.assertEqual(before, after)
        self._stop()

    def test_delete_missing_step_is_conflict(self):
        self._start()
        self.assertEqual(self.client.delete('/api/automation/recording/steps/99').status_code, 409)
        self._stop()

    def test_intent_parse_requires_model_choice(self):
        self._start()
        r = self.client.post('/api/automation/recording/intent', json={'text': '等 1 秒'})
        self.assertEqual(r.status_code, 400)
        self._stop()

    def test_intent_parse_returns_preview_without_writing_step(self):
        self._start()
        before = len(self.client.get('/api/automation/recording/current').get_json()['steps'])
        with mock.patch.object(OpenCodeRunner, 'ask_text',
                               return_value='{"type": "url_contains", "value": "index"}') as ask:
            r = self.client.post('/api/automation/recording/intent', json={'text': 'URL 包含 index', 'model': MODEL})
        self.assertEqual(r.status_code, 200, r.get_json())
        intent = r.get_json()['intent']
        self.assertEqual(intent['type'], 'url_contains')
        self.assertEqual(intent['value'], 'index')
        # 模型没提等待时，三个等待字段必须是空值——否则生成端会以为这一步要等 N 秒或者要刷新。
        self.assertIsNone(intent['timeout'])
        self.assertIsNone(intent['interval'])
        self.assertFalse(intent['reload'])
        self.assertEqual(r.get_json()['model'], MODEL)
        self.assertEqual(ask.call_args[0][0], MODEL)
        after = len(self.client.get('/api/automation/recording/current').get_json()['steps'])
        self.assertEqual(before, after)
        self._stop()

    def test_intent_parse_reports_unusable_model_reply(self):
        self._start()
        with mock.patch.object(OpenCodeRunner, 'ask_text', return_value='抱歉，我无法回答'):
            r = self.client.post('/api/automation/recording/intent', json={'text': '可见', 'model': MODEL})
        self.assertEqual(r.status_code, 422)
        self._stop()

    def test_intent_parse_reports_opencode_failure(self):
        self._start()
        with mock.patch.object(OpenCodeRunner, 'ask_text', side_effect=RuntimeError('serve 未启动')):
            r = self.client.post('/api/automation/recording/intent', json={'text': '可见', 'model': MODEL})
        self.assertEqual(r.status_code, 502)
        self.assertIn('serve 未启动', r.get_json()['error'])
        self._stop()

    def test_reload_step_is_inserted_and_does_not_double_record(self):
        """浏览器里的刷新会被自动检测到，工具栏按钮又自己刷一次：只该产生一条步骤。"""
        self._start()
        r = self.client.post('/api/automation/recording/reload', json={})
        self.assertEqual(r.status_code, 200, r.get_json())
        types = [s['type'] for s in r.get_json()['steps']]
        self.assertEqual(types, ['goto', 'reload'])
        # 刷新后的导航事件由录制线程处理，等它过去再确认没有多记一条
        import time
        time.sleep(1.0)
        again = self.client.get('/api/automation/recording/current').get_json()
        self.assertEqual([s['type'] for s in again['steps']], ['goto', 'reload'])
        self._stop()

    def test_reload_requires_a_session(self):
        self.assertEqual(self.client.post('/api/automation/recording/reload', json={}).status_code, 404)

    def test_insert_after_sets_and_clears_anchor(self):
        """就地续录只改「下一步落在哪」，已有步骤一条都不动。"""
        self._start()
        first = self.client.get('/api/automation/recording/current').get_json()['steps'][0]
        r = self.client.post('/api/automation/recording/insert-after', json={'no': first['no']})
        self.assertEqual(r.status_code, 200, r.get_json())
        self.assertEqual(r.get_json()['insert_after'], first['no'])
        cleared = self.client.post('/api/automation/recording/insert-after', json={'no': None})
        self.assertEqual(cleared.status_code, 200)
        self.assertIsNone(cleared.get_json()['insert_after'])
        self._stop()

    def test_insert_after_rejects_unknown_step(self):
        self._start()
        r = self.client.post('/api/automation/recording/insert-after', json={'no': 99})
        self.assertEqual(r.status_code, 400, r.get_json())
        self.assertIn('没有编号', r.get_json()['error'])
        self._stop()

    def test_action_step_requires_a_picked_element(self):
        """补的点击必须来自拾取：手写定位要等回放才暴露，宁可在这一步就报错。"""
        self._start()
        r = self.client.post('/api/automation/recording/action', json={
            'type': 'click', 'target_alias': '不存在的元素'})
        self.assertEqual(r.status_code, 400, r.get_json())
        self.assertIn('没有名为', r.get_json()['error'])
        self._stop()

    def test_no_session_is_not_found(self):
        self.assertEqual(self.client.get('/api/automation/recording/current').status_code, 404)
        self.assertEqual(self.client.get('/api/automation/recording/events').status_code, 404)
        self.assertEqual(self.client.post('/api/automation/recording/steps', json={}).status_code, 404)
        self.assertEqual(self.client.post('/api/automation/recording/intent', json={}).status_code, 404)
        self.assertEqual(self.client.post('/api/automation/recording/compare', json={}).status_code, 404)
        self.assertEqual(self.client.post('/api/automation/recording/action', json={}).status_code, 404)
        self.assertEqual(self.client.post('/api/automation/recording/insert-after', json={}).status_code, 404)

    def test_compare_rejects_unknown_alias(self):
        """合并插入的入口：元素没拾过就报 400，别等到回放才发现那一步是空的。"""
        self._start()
        r = self.client.post('/api/automation/recording/compare', json={
            'op': 'equal',
            'left': {'target_alias': '不存在的元素'},
            'right': {'target_alias': '也不存在'},
        })
        self.assertEqual(r.status_code, 400, r.get_json())
        self.assertIn('没有名为', r.get_json()['error'])

    def test_highlight_requires_a_step_number(self):
        r = self.client.post('/api/automation/recording/highlight', json={'index': 1})
        self.assertEqual(r.status_code, 400)
        self.assertIn('no', r.get_json()['error'])

    def test_highlight_rejects_non_integer_index(self):
        r = self.client.post('/api/automation/recording/highlight', json={'no': 1, 'index': '2'})
        self.assertEqual(r.status_code, 400)
        self.assertIn('index', r.get_json()['error'])

    def test_highlight_rejects_non_string_desc(self):
        # desc 是「框哪一条候选」。数码会被当成 0 号候选传下去，宁可直接拒掉。
        r = self.client.post('/api/automation/recording/highlight', json={'no': 1, 'desc': 3})
        self.assertEqual(r.status_code, 400)
        self.assertIn('desc', r.get_json()['error'])

    def test_highlight_passes_desc_through(self):
        """定位详情里悬停序号时要把「哪一条候选」一起送下去，否则框的是自动挑选那条。"""
        session = _FrameworkSession()
        RecordingSession._current = session
        r = self.client.post('/api/automation/recording/highlight',
                             json={'no': 1, 'index': 2, 'desc': "getByRole('button')"})
        self.assertEqual(r.status_code, 200, r.get_json())
        self.assertEqual(session.seen_desc, "getByRole('button')")

    def test_highlight_without_desc_keeps_null(self):
        # 空字符串按「没指定」处理：前端表单清空后会送 ''，不能变成「找一条空 desc 的候选」。
        session = _FrameworkSession()
        RecordingSession._current = session
        r = self.client.post('/api/automation/recording/highlight', json={'no': 1, 'desc': ''})
        self.assertEqual(r.status_code, 200, r.get_json())
        self.assertIsNone(session.seen_desc)

    def test_choose_target_requires_desc_and_index(self):
        # desc 不能省：index 是某一条候选的匹配顺序，脱离候选没有意义。
        missing_desc = self.client.post('/api/automation/recording/steps/1/chosen', json={'index': 0})
        self.assertEqual(missing_desc.status_code, 400)
        negative = self.client.post('/api/automation/recording/steps/1/chosen',
                                    json={'desc': 'getByRole(...)', 'index': -1})
        self.assertEqual(negative.status_code, 400)
        bad_index = self.client.post('/api/automation/recording/steps/1/chosen',
                                     json={'desc': 'getByRole(...)', 'index': '2'})
        self.assertEqual(bad_index.status_code, 400)

    def test_choose_target_index_is_optional(self):
        """选一条本来就唯一的候选时不该逼人给序号：传了 index 反而会写出 .nth(0)。"""
        missing_index = self.client.post('/api/automation/recording/steps/1/chosen',
                                         json={'desc': 'rf num:终端总数'})
        # 没有会话时是 404（说明校验通过了、走到了 session），不是 400。
        self.assertEqual(missing_index.status_code, 404)

    def test_choose_target_null_desc_means_clear(self):
        """desc 传 null 是「取消手动指定」；字段缺失才是参数错误。两者不能混成一个判断。"""
        cleared = self.client.post('/api/automation/recording/steps/1/chosen',
                                   json={'desc': None})
        self.assertEqual(cleared.status_code, 404)

    def test_highlight_without_session_is_not_found(self):
        r = self.client.post('/api/automation/recording/highlight', json={'no': 1})
        self.assertEqual(r.status_code, 404)

    # ---- 框架：这次录制选的那个是兜底，不是 playwright-ts ----

    def test_start_hands_framework_to_session(self):
        class _FakeSession:
            def snapshot(self):
                return {'status': 'recording', 'steps': []}

        with mock.patch.object(RecordingSession, 'start_new', return_value=_FakeSession()) as start:
            r = self.client.post(START, json={'base_url': _BASE, 'framework': 'robot-selenium'})
        self.assertEqual(r.status_code, 201, r.get_json())
        self.assertEqual(start.call_args[1]['framework'], 'robot-selenium')

    def test_start_without_framework_leaves_it_empty(self):
        class _FakeSession:
            def snapshot(self):
                return {'status': 'recording', 'steps': []}

        with mock.patch.object(RecordingSession, 'start_new', return_value=_FakeSession()) as start:
            self.client.post(START, json={'base_url': _BASE})
        self.assertIsNone(start.call_args[1]['framework'])

    def test_highlight_falls_back_to_session_framework(self):
        """面板刷新 / 旧书签没带 framework 时，按这次录制选的来，别静默换成 Playwright。"""
        session = _FrameworkSession()
        RecordingSession._current = session
        r = self.client.post('/api/automation/recording/highlight', json={'no': 1})
        self.assertEqual(r.status_code, 200, r.get_json())
        self.assertEqual(session.seen, 'robot-selenium')

    def test_locate_falls_back_to_session_framework(self):
        session = _FrameworkSession()
        RecordingSession._current = session
        r = self.client.post('/api/automation/recording/steps/1/locate', json={})
        self.assertEqual(r.status_code, 200, r.get_json())
        self.assertEqual(session.seen, 'robot-selenium')

    def test_request_framework_still_wins(self):
        # 显式传了就以请求为准：用户中途在面板里换了框架，不能拿会话里的旧值盖回去。
        session = _FrameworkSession()
        RecordingSession._current = session
        self.client.post('/api/automation/recording/highlight',
                         json={'no': 1, 'framework': 'playwright-ts'})
        self.assertEqual(session.seen, 'playwright-ts')


class _ActionSession:
    """只回答「封装 / 起名」这几个接口的假会话。"""

    def __init__(self):
        self.status = 'recording'
        self.framework = 'robot-selenium'
        self.seen = {}

    def snapshot(self):
        return {'status': self.status, 'browser_open': True, 'actions': [], 'steps': []}

    def group_steps(self, nos, name, desc='', params=None, into_library=True):
        self.seen = {'nos': list(nos), 'name': name, 'desc': desc,
                     'params': params, 'into_library': into_library}
        return self.snapshot()

    def steps_for_naming(self, nos):
        self.seen['naming_nos'] = list(nos)
        return [{'no': n, 'type': 'click', 'target': {'alias': '第 %s 步' % n}} for n in nos]

    def steps_for_grouping(self, nos=None):
        self.seen['grouping_nos'] = nos
        pool = [{'no': n, 'type': 'click', 'target': {'alias': '第 %s 步' % n}}
                for n in range(1, 7)]
        if not nos:
            return pool
        want = set(nos)
        return [s for s in pool if s['no'] in want]

    def mark_groups(self, groups):
        self.seen['applied'] = list(groups)
        return self.snapshot()

    def mark_group(self, nos, name, desc=''):
        self.seen['marked'] = {'steps': list(nos), 'name': name, 'desc': desc}
        return self.snapshot()

    def rename_group(self, gid, name=None, desc=None):
        self.seen['renamed'] = {'id': gid, 'name': name, 'desc': desc}
        return self.snapshot()

    def clear_group(self, gid):
        self.seen['cleared'] = gid
        return self.snapshot()

    def ask_pool(self):
        return None

    def promote_action(self, action_id):
        self.seen['promoted'] = action_id
        return self.snapshot()

    def dispose(self, timeout=None):
        pass


class _AiPickSession:
    """只回答「AI 选取」接口的假会话。"""

    def __init__(self, browser_open=True, framework='playwright-ts'):
        self.browser_open = browser_open
        self.framework = framework
        self.seen = {}
        self.context = {
            'step': {'no': 1, 'type': 'click', 'label': '点击', 'value': ''},
            'target': {'alias': '登录按钮', 'page': None, 'snapshot': {'tag': 'button', 'text': '登录'}},
            'framework': framework,
            'page_url': 'http://example.com/login',
            'page_title': '登录',
            'current': {'desc': "getByRole('button', { name: '登录' })", 'kind': 'role', 'mode': 'unique'},
            'candidates': [
                {'id': 1, 'kind': 'role', 'desc': "getByRole('button', { name: '登录' })",
                 'live_count': 1, 'recorded_count': 1, 'relation': 'self', 'recorded_nth': None, 'matches': []},
                {'id': 2, 'kind': 'text', 'desc': "getByText('登录')",
                 'live_count': 2, 'recorded_count': 2, 'relation': 'self', 'recorded_nth': 2,
                 'matches': [{'n': 1, 'text': '登录'}, {'n': 2, 'text': '登录'}]},
            ],
        }
        self.context_error = None

    def snapshot(self):
        return {'browser_open': self.browser_open, 'steps': []}

    def ai_locator_context(self, no, framework):
        self.seen['context'] = (no, framework)
        if self.context_error is not None:
            raise self.context_error
        return self.context

    def set_chosen(self, no, desc, index):
        self.seen['chosen'] = (no, desc, index)
        return {'steps': [], 'chosen': desc, 'chosen_index': index}

    def dispose(self, timeout=None):
        pass


class AiPickRoutesTest(unittest.TestCase):
    """定位详情「AI 选取」：只在手动调用时校验候选并写入 chosen。"""

    @classmethod
    def setUpClass(cls):
        cls.app = create_app()
        cls.app.config['TESTING'] = True
        cls.client = cls.app.test_client()

    def setUp(self):
        RecordingSession._current = None

    def tearDown(self):
        RecordingSession._current = None

    def _session(self, **kwargs):
        session = _AiPickSession(**kwargs)
        RecordingSession._current = session
        return session

    def _post(self, body=None):
        return self.client.post('/api/automation/recording/steps/1/ai-pick', json=body or {})

    def test_without_session_is_not_found(self):
        r = self._post({'model': 'volcengine-plan/deepseek-v4-flash'})
        self.assertEqual(r.status_code, 404)

    def test_browser_closed_is_conflict(self):
        self._session(browser_open=False)
        r = self._post({'model': 'volcengine-plan/deepseek-v4-flash'})
        self.assertEqual(r.status_code, 409)
        self.assertIn('浏览器', r.get_json()['error'])

    def test_requires_model(self):
        self._session()
        r = self._post({})
        self.assertEqual(r.status_code, 400)
        self.assertIn('模型', r.get_json()['error'])
        # 只填 provider 没填模型名也不行
        r = self._post({'model': 'volcengine-plan'})
        self.assertEqual(r.status_code, 400)

    def test_success_writes_chosen_and_returns_reason(self):
        from app.routes import recording as recording_routes
        session = self._session(framework='robot-selenium')
        with mock.patch.object(recording_routes, '_ask_text',
                               return_value='{"id": 2, "nth": 2, "reason": "第二个才是登录按钮"}') as ask:
            r = self._post({'model': 'volcengine-plan/deepseek-v4-flash', 'framework': 'robot-selenium'})
        self.assertEqual(r.status_code, 200, r.get_json())
        data = r.get_json()
        self.assertEqual(session.seen['context'], (1, 'robot-selenium'))
        self.assertEqual(session.seen['chosen'], (1, "getByText('登录')", 1))
        self.assertEqual(data['ai_pick']['desc'], "getByText('登录')")
        self.assertEqual(data['ai_pick']['index'], 1)
        self.assertEqual(data['ai_pick']['nth'], 2)
        self.assertEqual(data['ai_pick']['reason'], '第二个才是登录按钮')
        self.assertEqual(data['ai_pick']['model'], 'volcengine-plan/deepseek-v4-flash')
        # 模型调用带上了选中的模型、系统提示和候选上下文
        self.assertEqual(ask.call_args[0][1], 'volcengine-plan/deepseek-v4-flash')
        self.assertIn('"live_count": 2', ask.call_args[0][3])

    def test_framework_falls_back_to_session(self):
        from app.routes import recording as recording_routes
        session = self._session(framework='robot-selenium')
        with mock.patch.object(recording_routes, '_ask_text',
                               return_value='{"id": 1, "reason": "角色定位唯一"}'):
            r = self._post({'model': 'volcengine-plan/deepseek-v4-flash'})
        self.assertEqual(r.status_code, 200, r.get_json())
        self.assertEqual(session.seen['context'], (1, 'robot-selenium'))
        self.assertIsNone(session.seen['chosen'][2])

    def test_unparseable_reply_is_rejected_without_writing_chosen(self):
        from app.routes import recording as recording_routes
        session = self._session()
        with mock.patch.object(recording_routes, '_ask_text', return_value='我觉得第一条好'):
            r = self._post({'model': 'volcengine-plan/deepseek-v4-flash'})
        self.assertEqual(r.status_code, 422)
        self.assertIn('没有返回可用', r.get_json()['error'])
        self.assertNotIn('chosen', session.seen)

    def test_context_error_is_conflict(self):
        from app.services.recording.session import RecordingError
        session = self._session()
        session.context_error = RecordingError('当前页面上没有命中的候选，无法让 AI 选取')
        r = self._post({'model': 'volcengine-plan/deepseek-v4-flash'})
        self.assertEqual(r.status_code, 409)
        self.assertIn('没有命中', r.get_json()['error'])

    def test_model_failure_is_bad_gateway(self):
        from app.routes import recording as recording_routes
        session = self._session()
        with mock.patch.object(recording_routes, '_ask_text', side_effect=RuntimeError('超时')):
            r = self._post({'model': 'volcengine-plan/deepseek-v4-flash'})
        self.assertEqual(r.status_code, 502)
        self.assertIn('AI 选取失败', r.get_json()['error'])
        self.assertNotIn('chosen', session.seen)


class LocalActionRoutesTest(unittest.TestCase):
    """「只收拢不入库」与 AI 起名的接口契约。"""

    @classmethod
    def setUpClass(cls):
        cls.app = create_app()
        cls.app.config['TESTING'] = True
        cls.client = cls.app.test_client()

    def setUp(self):
        RecordingSession._current = None

    def tearDown(self):
        RecordingSession._current = None

    def _session(self):
        session = _ActionSession()
        RecordingSession._current = session
        return session

    def test_group_passes_into_library_false(self):
        session = self._session()
        r = self.client.post('/api/automation/recording/actions',
                             json={'steps': [1, 2], 'name': '填账号', 'into_library': False})
        self.assertEqual(r.status_code, 200, r.get_json())
        self.assertFalse(session.seen['into_library'])

    def test_group_defaults_to_library(self):
        # 老客户端不带这个字段时必须还是「入库」，否则升级后行为悄悄变了。
        session = self._session()
        self.client.post('/api/automation/recording/actions',
                         json={'steps': [1, 2], 'name': '填账号'})
        self.assertTrue(session.seen['into_library'])

    def test_group_rejects_non_boolean_flag(self):
        self._session()
        r = self.client.post('/api/automation/recording/actions',
                             json={'steps': [1, 2], 'name': 'x', 'into_library': 'yes'})
        self.assertEqual(r.status_code, 400)
        self.assertIn('into_library', r.get_json()['error'])

    def test_promote_reaches_session(self):
        session = self._session()
        r = self.client.post('/api/automation/recording/actions/a1/promote')
        self.assertEqual(r.status_code, 200, r.get_json())
        self.assertEqual('a1', session.seen['promoted'])

    def test_suggest_name_without_session(self):
        r = self.client.post('/api/automation/recording/actions/name', json={'steps': [1]})
        self.assertEqual(r.status_code, 404)

    def test_suggest_name_requires_steps(self):
        session = self._session()
        session.steps_for_naming = lambda nos: []
        r = self.client.post('/api/automation/recording/actions/name', json={'steps': [9]})
        self.assertEqual(r.status_code, 400)
        self.assertIn('步骤', r.get_json()['error'])

    def test_suggest_name_returns_model_result(self):
        from app.routes import recording as recording_routes
        session = self._session()
        with mock.patch.object(recording_routes.naming, 'suggest',
                              return_value={'name': '查询终端', 'desc': '输入并查询',
                                            'source': 'pool'}) as suggest:
            r = self.client.post('/api/automation/recording/actions/name',
                                 json={'steps': [3, 4]})
        self.assertEqual(r.status_code, 200, r.get_json())
        self.assertEqual('查询终端', r.get_json()['name'])
        self.assertEqual([3, 4], session.seen['naming_nos'])
        self.assertEqual(['第 3 步', '第 4 步'], [s['target']['alias'] for s in suggest.call_args[0][0]])

    def test_plan_without_session(self):
        r = self.client.post('/api/automation/recording/groups/plan', json={})
        self.assertEqual(r.status_code, 404)

    def test_plan_rejects_short_selection(self):
        self._session()
        r = self.client.post('/api/automation/recording/groups/plan', json={'steps': [1]})
        self.assertEqual(r.status_code, 400)
        self.assertIn('2 步', r.get_json()['error'])

    def test_plan_rejects_too_many_steps(self):
        from app.routes import recording as recording_routes
        session = self._session()
        session.steps_for_grouping = lambda nos=None: [{'no': i, 'type': 'click'}
                                                       for i in range(1, 500)]
        r = self.client.post('/api/automation/recording/groups/plan', json={})
        self.assertEqual(r.status_code, 400)
        self.assertIn(str(recording_routes.MAX_GROUPING_STEPS), r.get_json()['error'])

    def test_plan_keeps_action_calls_inside_runs(self):
        """动作调用不再断段：段是折叠不是动作，组里套一次调用是正常的。"""
        from app.routes import recording as recording_routes
        session = self._session()
        session.steps_for_grouping = lambda nos=None: [
            {'no': 1, 'type': 'click'}, {'no': 2, 'type': 'call'},
            {'no': 3, 'type': 'click'}, {'no': 4, 'type': 'click'},
        ]
        calls = []

        def fake_plan(steps, pool=None, model=None):
            calls.append([s['no'] for s in steps])
            return [{'from': steps[0]['no'], 'to': steps[-1]['no'],
                     'count': len(steps), 'name': '甲段', 'desc': ''}]

        with mock.patch.object(recording_routes.grouping, 'plan', side_effect=fake_plan):
            r = self.client.post('/api/automation/recording/groups/plan', json={})
        self.assertEqual(r.status_code, 200, r.get_json())
        self.assertEqual([[1, 2, 3, 4]], calls)
        self.assertEqual([(1, 4)], [(g['from'], g['to']) for g in r.get_json()['groups']])

    def test_plan_skips_grouped_steps(self):
        """AI 分组只把未分组步骤交给模型，已有分组原样保留。"""
        from app.routes import recording as recording_routes
        session = self._session()
        session.steps_for_grouping = lambda nos=None: [
            {'no': 1, 'type': 'click', 'group': 'g1'},
            {'no': 2, 'type': 'click', 'group': 'g1'},
            {'no': 3, 'type': 'click'},
            {'no': 4, 'type': 'click'},
            {'no': 5, 'type': 'click'},
        ]
        calls = []

        def fake_plan(steps, pool=None, model=None):
            calls.append([s['no'] for s in steps])
            return [{'from': steps[0]['no'], 'to': steps[-1]['no'],
                     'count': len(steps), 'name': '甲段', 'desc': ''}]

        with mock.patch.object(recording_routes.grouping, 'plan', side_effect=fake_plan):
            r = self.client.post('/api/automation/recording/groups/plan', json={})
        self.assertEqual(r.status_code, 200, r.get_json())
        self.assertEqual([[3, 4, 5]], calls)
        data = r.get_json()
        self.assertEqual([(3, 5)], [(g['from'], g['to']) for g in data['groups']])
        self.assertEqual(3, data['steps'])
        self.assertEqual(2, data['skipped'])

    def test_plan_rejects_when_all_grouped(self):
        session = self._session()
        session.steps_for_grouping = lambda nos=None: [
            {'no': 1, 'type': 'click', 'group': 'g1'},
            {'no': 2, 'type': 'click', 'group': 'g1'},
        ]
        r = self.client.post('/api/automation/recording/groups/plan', json={})
        self.assertEqual(r.status_code, 400)
        self.assertIn('已分过组', r.get_json()['error'])

    def test_plan_maps_model_failure_to_409(self):
        from app.routes import recording as recording_routes
        self._session()
        with mock.patch.object(recording_routes.grouping, 'plan',
                               side_effect=recording_routes.grouping.NamingError('模型没回')):
            r = self.client.post('/api/automation/recording/groups/plan', json={})
        self.assertEqual(r.status_code, 409)
        self.assertIn('模型没回', r.get_json()['error'])

    def test_apply_only_marks(self):
        session = self._session()
        r = self.client.post('/api/automation/recording/groups/apply',
                             json={'groups': [{'from': 1, 'to': 3, 'name': '登录'}]})
        self.assertEqual(r.status_code, 200, r.get_json())
        self.assertEqual([{'from': 1, 'to': 3, 'name': '登录', 'desc': ''}],
                         session.seen['applied'])

    def test_mark_group_route(self):
        session = self._session()
        r = self.client.post('/api/automation/recording/groups',
                             json={'steps': [1, 2, 3], 'name': '登录'})
        self.assertEqual(r.status_code, 200, r.get_json())
        self.assertEqual({'steps': [1, 2, 3], 'name': '登录', 'desc': ''}, session.seen['marked'])

    def test_mark_group_requires_steps(self):
        self._session()
        r = self.client.post('/api/automation/recording/groups', json={'name': '登录'})
        self.assertEqual(r.status_code, 400)

    def test_rename_group_route(self):
        session = self._session()
        r = self.client.patch('/api/automation/recording/groups/g1', json={'name': '账号登录'})
        self.assertEqual(r.status_code, 200, r.get_json())
        self.assertEqual({'id': 'g1', 'name': '账号登录', 'desc': None}, session.seen['renamed'])

    def test_rename_group_rejects_empty_body(self):
        self._session()
        r = self.client.patch('/api/automation/recording/groups/g1', json={})
        self.assertEqual(r.status_code, 400)

    def test_clear_group_route(self):
        session = self._session()
        r = self.client.delete('/api/automation/recording/groups/g1')
        self.assertEqual(r.status_code, 200, r.get_json())
        self.assertEqual('g1', session.seen['cleared'])

    def test_apply_rejects_overlap(self):
        self._session()
        r = self.client.post('/api/automation/recording/groups/apply', json={'groups': [
            {'from': 1, 'to': 3, 'name': '登录'}, {'from': 3, 'to': 5, 'name': '查询'}]})
        self.assertEqual(r.status_code, 409)
        self.assertIn('重叠', r.get_json()['error'])

    def test_apply_requires_groups(self):
        self._session()
        r = self.client.post('/api/automation/recording/groups/apply', json={})
        self.assertEqual(r.status_code, 400)

    def test_apply_rejects_overwriting_existing_group(self):
        session = self._session()
        session.steps_for_grouping = lambda nos=None: [
            {'no': 1, 'type': 'click', 'group': 'g1'},
            {'no': 2, 'type': 'click', 'group': 'g1'},
            {'no': 3, 'type': 'click'},
            {'no': 4, 'type': 'click'},
        ]
        r = self.client.post('/api/automation/recording/groups/apply',
                             json={'groups': [{'from': 2, 'to': 4, 'name': '覆盖'}]})
        self.assertEqual(r.status_code, 409)
        self.assertIn('已经分过组', r.get_json()['error'])
        self.assertNotIn('applied', session.seen)

    def test_suggest_name_maps_failure_to_409(self):
        from app.routes import recording as recording_routes
        self._session()
        with mock.patch.object(recording_routes.naming, 'suggest',
                              side_effect=recording_routes.naming.NamingError('模型没配')):
            r = self.client.post('/api/automation/recording/actions/name', json={'steps': [1]})
        self.assertEqual(r.status_code, 409)
        self.assertIn('模型没配', r.get_json()['error'])


class _FrameworkSession:
    """只回答「用的是哪个框架」的假会话：框架兜底不需要真的打开浏览器。"""

    def __init__(self, framework='robot-selenium'):
        self.framework = framework
        self.status = 'recording'
        self.seen = None

    def snapshot(self):
        return {'status': self.status, 'browser_open': True, 'framework': self.framework}

    def highlight(self, no, index=None, framework=None, desc=None):
        self.seen = framework
        self.seen_desc = desc
        return {'ok': True, 'framework': framework}

    def locate(self, no, framework=None):
        self.seen = framework
        return {'ok': True, 'framework': framework}

    def dispose(self, timeout=None):
        # tearDown 会收会话：假会话没有浏览器可关。
        pass


if __name__ == '__main__':
    unittest.main()
