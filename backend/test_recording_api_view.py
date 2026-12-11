"""接口旁听池：完整响应的存取与变量命名空间。

「看响应」弹窗要的是完整响应（256KB 上限），而列表只要 2KB 摘要——
两者共用一条记录，最容易出的错是列表把全文也带出去（50 条一起传几百 KB），
或者详情按列表下标取（池子一插新条目就取错人）。这里盯住这两件事，
再加上「接口提取的变量必须和提取变量步骤共用一个命名空间」。
"""
import threading
import unittest

from app.services.recording import session as session_mod
from app.services.recording.session import RecordingSession


def make_session():
    """不启动浏览器的最小会话，够 api_log / api_item / _var_names 用。"""
    s = RecordingSession.__new__(RecordingSession)
    s.status = 'recording'
    s._lock = threading.RLock()
    s._steps = []
    s._api_log = []
    s._api_seq = 0
    s._api_lock = threading.Lock()
    return s


class FakeRequest:
    resource_type = 'xhr'
    method = 'POST'
    url = 'http://example.test/api/device/list'
    post_data = '{"page":1}'
    headers = {'Content-Type': 'application/json', 'Cookie': 'sid=1'}


class FakeResponse:
    status = 200

    def __init__(self, text, headers=None):
        self.request = FakeRequest()
        self.headers = headers or {'content-type': 'application/json'}
        self._text = text

    def text(self):
        return self._text


class ApiLogStoreTest(unittest.TestCase):
    def test_ids_increase_and_survive_pool_trim(self):
        s = make_session()
        for index in range(session_mod.API_LOG_MAX + 3):
            s._remember_api({'method': 'GET', 'url': '/api/%d' % index,
                             'status': 200, 'headers': {}, 'body': ''})
        rows = s.api_log()
        self.assertEqual(session_mod.API_LOG_MAX, len(rows))
        # 最新的在最前，且 id 是全局递增的，不随裁剪回绕。
        self.assertEqual(session_mod.API_LOG_MAX + 3, rows[0]['id'])
        self.assertEqual(4, rows[-1]['id'])

    def test_list_strips_full_body(self):
        s = make_session()
        s._remember_api({'method': 'GET', 'url': '/api/x', 'status': 200,
                         'headers': {'A': '1'}, 'body': '',
                         'preview': '{"a":1}', 'response_body': '{"a":1}'})
        row = s.api_log()[0]
        self.assertNotIn('response_body', row)
        self.assertEqual('{"a":1}', row['preview'])
        # headers 必须是副本：调用方改它不能污染池子。
        row['headers']['A'] = '2'
        self.assertEqual('1', s.api_log()[0]['headers']['A'])

    def test_item_returns_full_body_and_misses_cleanly(self):
        s = make_session()
        s._remember_api({'method': 'GET', 'url': '/api/x', 'status': 200,
                         'headers': {}, 'body': '', 'response_body': '{"a":1}'})
        item_id = s.api_log()[0]['id']
        self.assertEqual('{"a":1}', s.api_item(item_id)['response_body'])
        self.assertIsNone(s.api_item(9999))

    def test_same_request_keeps_one_card_and_moves_to_top(self):
        s = make_session()
        s._remember_api({'method': 'GET', 'url': '/a', 'status': 200,
                         'headers': {}, 'body': ''})
        s._remember_api({'method': 'GET', 'url': '/b', 'status': 200,
                         'headers': {}, 'body': ''})
        s._remember_api({'method': 'GET', 'url': '/a', 'status': 500,
                         'headers': {}, 'body': ''})
        rows = s.api_log()
        self.assertEqual(2, len(rows))
        self.assertEqual('/a', rows[0]['url'])
        self.assertEqual(500, rows[0]['status'])
        self.assertEqual(3, rows[0]['id'])


class ApiResponseCaptureTest(unittest.TestCase):
    def test_body_beyond_view_limit_is_marked_truncated(self):
        s = make_session()
        big = 'x' * (session_mod.API_VIEW_MAX + 10)
        s._on_api_response(FakeResponse(big))
        item = s.api_item(s.api_log()[0]['id'])
        self.assertTrue(item['response_truncated'])
        self.assertEqual(session_mod.API_VIEW_MAX, len(item['response_body']))
        self.assertEqual(session_mod.API_BODY_MAX, len(item['preview']))

    def test_small_body_is_kept_whole(self):
        s = make_session()
        s._on_api_response(FakeResponse('{"total":918}'))
        item = s.api_item(s.api_log()[0]['id'])
        self.assertFalse(item['response_truncated'])
        self.assertEqual('{"total":918}', item['response_body'])

    def test_huge_declared_size_still_lists_but_reads_no_body(self):
        # 卡还是要在：用户得看见「这里发过一个请求」，只是不把 20MB 的体读进来。
        s = make_session()
        huge = {'content-type': 'application/json',
                'content-length': str(session_mod.API_BODY_SKIP_BYTES + 1)}
        s._on_api_response(FakeResponse('{"a":1}', headers=huge))
        item = s.api_item(s.api_log()[0]['id'])
        self.assertEqual('', item['response_body'])
        self.assertEqual('', item['preview'])


class VarNamespaceTest(unittest.TestCase):
    def test_request_captures_count_as_taken_names(self):
        s = make_session()
        s._steps = [
            {'no': 1, 'type': 'capture', 'capture': {'var': 'total'}},
            {'no': 2, 'type': 'request', 'captures': [{'var': 'device_id'}]},
        ]
        self.assertEqual(['total', 'device_id'], s._var_names())
        # 自动名要跳过已占用的：接口那一路也算。
        self.assertEqual('cmp_1', s._next_var_name())
        s._steps.append({'no': 3, 'type': 'capture', 'capture': {'var': 'cmp_1'}})
        self.assertEqual('cmp_2', s._next_var_name())


if __name__ == '__main__':
    unittest.main()
