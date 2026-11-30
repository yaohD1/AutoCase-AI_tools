# -*- coding: utf-8 -*-
"""测试连通的单测：流式解析、耗时口径、错误提取、stream_options 重试。

不打真实网络，全部用假响应替掉 requests.post。真实服务的行为靠真机验证
（一次 20 token 上下），单测只保证分支不退化。
"""
import json
import unittest
from unittest import mock

from app.services import models_config as mc


class FakeResponse(object):
    def __init__(self, status=200, body='', lines=None):
        self.status_code = status
        self._body = body
        self._lines = list(lines or [])
        self.closed = False

    @property
    def text(self):
        return self._body

    def iter_lines(self, decode_unicode=False):
        for item in self._lines:
            yield item

    def close(self):
        self.closed = True


def sse(*chunks):
    """把若干 dict 包成 SSE 行，末尾补 [DONE]。"""
    return ['data: %s' % json.dumps(c, ensure_ascii=False) for c in chunks] + ['data: [DONE]']


def delta(text):
    return {'choices': [{'delta': {'content': text}}]}


def usage_chunk(prompt, completion):
    return {'choices': [], 'usage': {'prompt_tokens': prompt,
                                     'completion_tokens': completion,
                                     'total_tokens': prompt + completion}}


PROVIDER = {
    'options': {'baseURL': 'https://api.example/v1', 'apiKey': 'sk-test'},
    'models': {'m1': {}, 'm2': {}},
}


class ConnectTest(unittest.TestCase):
    def setUp(self):
        self.patches = [mock.patch.object(mc, '_raw_provider', lambda pid: PROVIDER)]
        for patch in self.patches:
            patch.start()

    def tearDown(self):
        for patch in self.patches:
            patch.stop()

    def run_with(self, response, provider='p', model='m1'):
        with mock.patch.object(mc.requests, 'post', return_value=response) as post:
            out = mc.test_connection(provider, model)
        return out, post

    # ------------------------------------------------------------ 成功路径

    def test_stream_ok(self):
        fake = FakeResponse(200, lines=sse(delta('Hi'), delta(' there'), usage_chunk(7, 13)))
        out, _ = self.run_with(fake)
        self.assertTrue(out['success'])
        self.assertEqual(out['model'], 'm1')
        self.assertEqual(out['provider'], 'p')
        self.assertEqual(out['reply'], 'Hi there')
        self.assertEqual(out['tokens'], {'prompt': 7, 'completion': 13, 'total': 20})
        self.assertTrue(out['streamed'])
        self.assertIsNotNone(out['ttft_ms'])
        self.assertGreaterEqual(out['total_ms'], 0)
        self.assertEqual(out['url'], 'https://api.example/v1/chat/completions')
        self.assertEqual(out['hint'], '')

    def test_reasoning_content_counts_as_first_frame(self):
        """推理模型首帧只有 reasoning_content，也要算「已开始输出」。"""
        fake = FakeResponse(200, lines=sse(
            {'choices': [{'delta': {'reasoning_content': '想一想'}}]},
            delta('答案'),
        ))
        out, _ = self.run_with(fake)
        self.assertTrue(out['success'])
        self.assertIsNotNone(out['ttft_ms'])
        self.assertEqual(out['reply'], '想一想答案')

    def test_gateway_ignores_stream_returns_plain_json(self):
        """少数网关无视 stream，直接回一整个 JSON：按非流式处理，不算失败。"""
        body = json.dumps({'choices': [{'message': {'content': 'pong'}}],
                           'usage': {'prompt_tokens': 3, 'completion_tokens': 1,
                                     'total_tokens': 4}})
        out, _ = self.run_with(FakeResponse(200, body=body, lines=[body]))
        self.assertTrue(out['success'])
        self.assertFalse(out['streamed'])
        self.assertEqual(out['reply'], 'pong')
        self.assertEqual(out['tokens']['total'], 4)
        # 没有流可量，首字只能退化成总耗时，不能留空让前端显示「首字 0ms」。
        self.assertEqual(out['ttft_ms'], out['total_ms'])

    def test_usage_absent_leaves_tokens_none(self):
        out, _ = self.run_with(FakeResponse(200, lines=sse(delta('hi'))))
        self.assertTrue(out['success'])
        self.assertIsNone(out['tokens'])

    def test_model_defaults_to_first(self):
        out, _ = self.run_with(FakeResponse(200, lines=sse(delta('x'))), model=None)
        self.assertEqual(out['model'], 'm1')

    def test_url_not_doubled(self):
        provider = {'options': {'baseURL': 'https://x/v1/chat/completions',
                                'apiKey': 'sk'}, 'models': {'m1': {}}}
        with mock.patch.object(mc, '_raw_provider', lambda pid: provider):
            out, _ = self.run_with(FakeResponse(200, lines=sse(delta('x'))))
        self.assertEqual(out['url'], 'https://x/v1/chat/completions')

    def test_response_closed(self):
        fake = FakeResponse(200, lines=sse(delta('x')))
        self.run_with(fake)
        self.assertTrue(fake.closed)

    # ------------------------------------------------------------ 失败路径

    def test_http_400_subscription(self):
        body = json.dumps({'error': {'code': 'InvalidSubscription', 'message': '订阅已过期'}})
        out, _ = self.run_with(FakeResponse(400, body=body))
        self.assertFalse(out['success'])
        self.assertEqual(out['status'], 400)
        self.assertEqual(out['code'], 'InvalidSubscription')
        self.assertEqual(out['error'], '订阅已过期')
        self.assertIn('续订', out['hint'])
        self.assertIn('InvalidSubscription', out['detail'])

    def test_http_401_hint(self):
        body = json.dumps({'error': {'message': '无效的令牌'}})
        out, _ = self.run_with(FakeResponse(401, body=body))
        self.assertFalse(out['success'])
        self.assertEqual(out['error'], '无效的令牌')
        self.assertIn('鉴权', out['hint'])

    def test_http_404_points_at_base_url(self):
        out, _ = self.run_with(FakeResponse(404, body='not found'))
        self.assertIn('Base URL', out['hint'])

    def test_http_500_is_server_side(self):
        out, _ = self.run_with(FakeResponse(502, body='bad gateway'))
        self.assertIn('服务端', out['hint'])

    def test_stream_options_rejected_retries_without_it(self):
        """只有这个参数被点名时才重试：它只影响能否取回 usage。"""
        bad = FakeResponse(400, body=json.dumps(
            {'error': {'message': 'unknown field: stream_options'}}))
        good = FakeResponse(200, lines=sse(delta('ok')))
        bodies = []

        def post(url, **kwargs):
            bodies.append(kwargs['json'])
            return bad if len(bodies) == 1 else good

        with mock.patch.object(mc.requests, 'post', side_effect=post):
            out = mc.test_connection('p', 'm1')
        self.assertTrue(out['success'])
        self.assertIn('stream_options', bodies[0])
        self.assertNotIn('stream_options', bodies[1])
        self.assertIn('stream_options', out['note'])

    def test_plain_400_does_not_retry(self):
        """别的 400 不许重试，否则一次点击会打两次付费请求。"""
        bodies = []

        def post(url, **kwargs):
            bodies.append(kwargs['json'])
            return FakeResponse(400, body='{"error":{"message":"模型名不存在"}}')

        with mock.patch.object(mc.requests, 'post', side_effect=post):
            out = mc.test_connection('p', 'm1')
        self.assertFalse(out['success'])
        self.assertEqual(len(bodies), 1)

    def test_error_inside_stream(self):
        chunk = {'error': {'code': 'overloaded', 'message': '服务繁忙'}}
        out, _ = self.run_with(FakeResponse(200, lines=['data: %s' % json.dumps(chunk)]))
        self.assertFalse(out['success'])
        self.assertEqual(out['code'], 'overloaded')
        self.assertEqual(out['error'], '服务繁忙')

    def test_empty_body(self):
        out, _ = self.run_with(FakeResponse(200, body='', lines=[]))
        self.assertFalse(out['success'])
        self.assertIn('为空', out['error'])

    def test_timeout(self):
        def boom(*args, **kwargs):
            raise mc.requests.Timeout('read timed out')

        with mock.patch.object(mc.requests, 'post', side_effect=boom):
            out = mc.test_connection('p', 'm1')
        self.assertFalse(out['success'])
        self.assertEqual(out['status'], 0)
        self.assertIn('Timeout', out['error'])
        # 没到达服务端时没有 HTTP 语义，但也要给一句往哪查。
        self.assertIn('未到达服务端', out['hint'])
        self.assertIsNone(out['tokens'])

    def test_missing_key(self):
        with mock.patch.object(mc, '_raw_provider', lambda pid: {'options': {}}):
            out = mc.test_connection('p', 'm1')
        self.assertFalse(out['success'])
        self.assertIn('API Key', out['error'])

    def test_builtin_provider_says_so(self):
        """opencode 自带的免费模型不在任何配置里，不能报成「没填 Key」。"""
        with mock.patch.object(mc, '_raw_provider', lambda pid: {}):
            out = mc.test_connection('opencode', 'beam-free')
        self.assertFalse(out['success'])
        self.assertIn('内置托管', out['error'])
        self.assertNotIn('API Key', out['error'])

    def test_missing_base_url(self):
        with mock.patch.object(mc, '_raw_provider',
                               lambda pid: {'options': {'apiKey': 'sk'}}):
            out = mc.test_connection('p', 'm1')
        self.assertIn('Base URL', out['error'])

    def test_missing_model(self):
        with mock.patch.object(mc, '_raw_provider',
                               lambda pid: {'options': {'apiKey': 'sk',
                                                        'baseURL': 'https://x'}}):
            out = mc.test_connection('p', None)
        self.assertIn('模型', out['error'])


class TokensTest(unittest.TestCase):
    def test_total_filled_from_parts(self):
        self.assertEqual(mc._tokens_of({'prompt_tokens': 2, 'completion_tokens': 3}),
                         {'prompt': 2, 'completion': 3, 'total': 5})

    def test_none_when_absent(self):
        self.assertIsNone(mc._tokens_of(None))
        self.assertIsNone(mc._tokens_of({}))
        self.assertIsNone(mc._tokens_of({'foo': 1}))

    def test_partial_kept_as_none(self):
        out = mc._tokens_of({'total_tokens': 9})
        self.assertEqual(out, {'prompt': None, 'completion': None, 'total': 9})


if __name__ == '__main__':
    unittest.main()
