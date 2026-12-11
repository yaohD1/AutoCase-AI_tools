"""接口步骤（request）：字段校验、回放执行、脚本投影、生成提示词。

这一层最容易出错的地方不是「能不能发请求」，而是三处口径必须一致：
- 面板填进来的字段（方法 / 地址 / body_type / 校验 / 取值）；
- 回放真的发出去的那条请求（URL 怎么补全、Content-Type 怎么补）；
- 生成脚本和 healer 投影写出来的那一行。
任何一处不一致，用户看到的就是「回放通过、脚本 401」或者反过来的场面。
"""
import unittest

from app.services.recording import emit, ir, replay, spec_render


class RequestIrTest(unittest.TestCase):
    def test_relative_url_and_checks_are_normalized(self):
        step = ir.make_step('request', no=3, source='manual', request={
            'method': 'post',
            'url': '/api/device/list?page=1',
            'headers': {'Content-Type': 'application/json', 'Host': 'example.com'},
            'body_type': 'json',
            'body': '{"name":"箱体A"}',
        }, checks=[
            {'kind': 'status', 'op': 'eq', 'value': 200},
            {'kind': 'json', 'path': '$.data.total', 'op': 'eq', 'value': '42'},
        ], captures=[{'var': 'total', 'path': 'data.total'}])

        # 方法统一大写；Host 由请求库自己算，带进来只会让回放换个环境就冲突。
        self.assertEqual(step['request']['method'], 'POST')
        self.assertNotIn('Host', step['request']['headers'])
        self.assertEqual(step['request']['timeout'], ir.DEFAULT_REQUEST_TIMEOUT)
        # $. 前缀去掉，路径按同一套规则存。
        self.assertEqual(step['checks'][1]['path'], 'data.total')
        self.assertEqual(step['captures'][0], {'var': 'total', 'path': 'data.total'})
        self.assertEqual(step['label'], 'POST /api/device/list?page=1')

    def test_full_url_label_drops_origin(self):
        step = ir.make_step('request', no=1, request={
            'url': 'https://10.0.0.8:8443/api/login'})
        self.assertEqual(step['label'], 'GET /api/login')

    def test_rejects_bad_inputs(self):
        cases = [
            ({'url': ''}, '地址'),
            ({'url': 'ftp://x/a'}, '/ 开头'),
            ({'url': '/a', 'method': 'TRACE'}, '不支持的请求方法'),
            ({'url': '/a', 'body_type': 'json', 'body': '{oops'}, '合法 JSON'),
            ({'url': '/a', 'timeout': 999}, '0.2~120'),
        ]
        for request, word in cases:
            with self.subTest(request=request):
                with self.assertRaises(ValueError) as ctx:
                    ir.make_step('request', no=1, request=request)
                self.assertIn(word, str(ctx.exception))

    def test_check_validation(self):
        bad = [
            ([{'kind': 'status', 'op': 'eq', 'value': 'abc'}], '状态码'),
            ([{'kind': 'status', 'op': 'eq', 'value': 999}], '100~599'),
            ([{'kind': 'json', 'path': 'data..total'}], 'JSON 路径'),
            ([{'kind': 'json', 'op': 'exists'}], 'JSON 路径'),
            ([{'kind': 'json', 'path': 'a', 'op': 'gt', 'value': 'x'}], '数字'),
            ([{'kind': 'text', 'op': 'contains', 'value': ''}], '期望值'),
            ([{'kind': 'text', 'op': 'exists'}], '不支持'),
        ]
        for checks, word in bad:
            with self.subTest(checks=checks):
                with self.assertRaises(ValueError) as ctx:
                    ir.check_request({'url': '/a'}, checks, [])
                self.assertIn(word, str(ctx.exception))

    def test_duplicate_variable_names_are_rejected(self):
        with self.assertRaises(ValueError) as ctx:
            ir.check_request({'url': '/a'}, [], [{'var': 'x', 'path': 'a'},
                                                 {'var': 'x', 'path': 'b'}])
        self.assertIn('重复', str(ctx.exception))

    def test_read_json_path(self):
        data = {'data': {'total': 42, 'list': [{'id': 7}, {'id': 9}]}}
        self.assertEqual(ir.read_json_path(data, 'data.total'), (True, 42))
        self.assertEqual(ir.read_json_path(data, 'data.list[1].id'), (True, 9))
        self.assertEqual(ir.read_json_path(data, 'data.none')[0], False)
        self.assertEqual(ir.read_json_path(data, 'data.list[5]')[0], False)
        # 值为 null 与「字段不存在」必须分开：前者存在，取变量时存空串。
        self.assertEqual(ir.read_json_path({'a': None}, 'a'), (True, None))


class _FakeRequest:
    def __init__(self, status=200, body='{"total": 42, "data": {"total": 42}}'):
        self.calls = []
        self._status = status
        self._body = body

    def fetch(self, url, **kwargs):
        self.calls.append((url, kwargs))
        return _FakeResponse(self._status, self._body)


class _FakeResponse:
    def __init__(self, status, body):
        self.status = status
        self._body = body

    def text(self):
        return self._body


class _FakePage:
    def __init__(self, url='http://10.0.0.8/app', request=None):
        self.url = url
        self.request = request or _FakeRequest()


class RequestReplayTest(unittest.TestCase):
    def _step(self, **kwargs):
        return ir.make_step('request', no=2, request=kwargs.pop('request', {'url': '/api/x'}),
                            checks=kwargs.pop('checks', []),
                            captures=kwargs.pop('captures', []))

    def test_relative_url_becomes_absolute_and_headers_default(self):
        page = _FakePage()
        step = self._step(request={'method': 'POST', 'url': '/api/x?page=2',
                                   'body_type': 'json', 'body': '{"a":1}'})
        replay._do_request(step, page, {})
        url, kwargs = page.request.calls[0]
        self.assertEqual(url, 'http://10.0.0.8/api/x?page=2')
        self.assertEqual(kwargs['method'], 'POST')
        self.assertEqual(kwargs['headers']['Content-Type'], 'application/json')
        # body 原样传字符串，不重新序列化（签名接口依赖原始字节）。
        self.assertEqual(kwargs['data'], '{"a":1}')
        self.assertEqual(kwargs['timeout'], 15000)

    def test_checks_and_captures(self):
        page = _FakePage()
        variables = {}
        step = self._step(
            request={'url': 'https://other.example/api/x'},
            checks=[{'kind': 'status', 'op': 'eq', 'value': 200},
                    {'kind': 'json', 'path': 'data.total', 'op': 'eq', 'value': '42'},
                    {'kind': 'json', 'path': 'data.missing', 'op': 'exists'}],
            captures=[{'var': 'total', 'path': 'data.total'}])
        with self.assertRaises(replay.ReplayError) as ctx:
            replay._do_request(step, page, variables)
        # 校验全跑完再一起报，第一条过了、第三条没过时也要把第三条说出来。
        self.assertIn('data.missing', str(ctx.exception))
        # 绝对地址不补全。
        self.assertEqual(page.request.calls[0][0], 'https://other.example/api/x')

    def test_captures_write_variables(self):
        page = _FakePage(request=_FakeRequest(body='{"data":{"total":7}}'))
        variables = {}
        step = self._step(captures=[{'var': 'total', 'path': 'data.total'}])
        _, extra = replay._do_request(step, page, variables)
        self.assertEqual(variables['total'], '7')
        self.assertEqual(extra['request']['status'], 200)
        self.assertEqual(extra['request']['vars'], {'total': '7'})

    def test_status_mismatch_message(self):
        page = _FakePage(request=_FakeRequest(status=500))
        step = self._step(checks=[{'kind': 'status', 'op': 'eq', 'value': 200}])
        with self.assertRaises(replay.ReplayError) as ctx:
            replay._do_request(step, page, {})
        self.assertIn('500', str(ctx.exception))
        self.assertIn('200', str(ctx.exception))

    def test_non_json_response(self):
        page = _FakePage(request=_FakeRequest(body='<html>ok</html>'))
        step = self._step(checks=[{'kind': 'json', 'path': 'a', 'op': 'exists'}])
        with self.assertRaises(replay.ReplayError) as ctx:
            replay._do_request(step, page, {})
        self.assertIn('不是合法 JSON', str(ctx.exception))

    def test_json_compare_numeric(self):
        self.assertTrue(replay._json_compare(42, 'eq', '42'))
        self.assertTrue(replay._json_compare(42.0, 'eq', '42'))
        self.assertTrue(replay._json_compare('abc', 'ne', '42'))
        self.assertFalse(replay._json_compare('abc', 'gt', '1'))
        self.assertTrue(replay._json_compare('43', 'gt', '42'))
        self.assertTrue(replay._json_compare('运行中', 'contains', '运行'))


class RequestEmitTest(unittest.TestCase):
    def _step(self):
        return ir.make_step('request', no=4, request={
            'method': 'POST', 'url': '/api/device/list',
            'headers': {'Authorization': 'Bearer T'},
            'body_type': 'json', 'body': '{"name":"a"}'},
            checks=[{'kind': 'status', 'op': 'eq', 'value': 200},
                    {'kind': 'json', 'path': 'data.total', 'op': 'eq', 'value': '1'}],
            captures=[{'var': 'total', 'path': 'data.total'}])

    def test_prompt_item_carries_three_blocks(self):
        item = emit._steps_for_prompt([self._step()], 'playwright-ts')[0]
        self.assertEqual(item['type'], 'request')
        self.assertEqual(item['request']['method'], 'POST')
        self.assertEqual(item['request']['headers'], {'Authorization': 'Bearer T'})
        self.assertEqual(len(item['checks']), 2)
        self.assertEqual(item['captures'][0]['var'], 'total')
        # 接口步骤没有定位：不能把 target 的空壳塞给写手，否则它会去建定位变量。
        self.assertNotIn('target', item)

    def test_signature_tracks_method_and_url(self):
        step = self._step()
        before = emit.steps_signature([step])
        step['request']['url'] = '/api/other'
        self.assertNotEqual(before, emit.steps_signature([step]))

    def test_plan_step_stays_light(self):
        item = emit._plan_step(self._step())
        self.assertEqual(item['request']['method'], 'POST')
        self.assertEqual(item['request']['checks'], 2)
        self.assertEqual(item['request']['variables'], ['total'])
        # 请求头可能带 token，规划用不上，不要发给规划模型。
        self.assertNotIn('headers', item['request'])

    def test_spec_projection_is_executable_js(self):
        out = spec_render.render([self._step()])
        code = out['code']
        self.assertIn('page.request.post(new URL("/api/device/list", page.url()).toString()', code)
        self.assertIn('const __acPick', code)
        self.assertIn('__acText4', code)
        self.assertIn('const total = String', code)
        # 响应体只读一次：既 json() 又 text() 在 Playwright 里第二次必抛。
        self.assertNotIn('resp.json()', code)
        self.assertEqual(out['unsupported'], [])

    def test_secret_headers_are_flagged(self):
        warnings = emit._request_secrets_warning([self._step()])
        self.assertEqual(len(warnings), 1)
        self.assertIn('Authorization', warnings[0])
        # 不带凭据的请求不该刷提醒。
        clean = ir.make_step('request', no=5, request={'url': '/api/menu'})
        self.assertEqual(emit._request_secrets_warning([clean]), [])

    def test_plain_request_has_no_warning(self):
        clean = ir.make_step('request', no=6, request={
            'url': '/api/menu', 'headers': {'Content-Type': 'application/json'}})
        self.assertEqual(emit._request_secrets_warning([clean]), [])


if __name__ == '__main__':
    unittest.main()
