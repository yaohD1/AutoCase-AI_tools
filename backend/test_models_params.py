# -*- coding: utf-8 -*-
"""生成参数（思考强度 / 深度思考 / 最大输出）的单测。

这里只管「录制生成 / AI 分组」这条链路；滑块那一套是直连请求，不读这些键，
所以每个用例都顺带盯一眼 maxTokens 没被碰到。
"""
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from app.services import models_config as mc

GLOBAL = {
    'model': 'glob/m1',
    'provider': {
        'glob': {
            'npm': '@ai-sdk/openai',
            'options': {'baseURL': 'https://glob.example/v1', 'apiKey': 'sk-glob-1234567890'},
            'models': {'m1': {'name': 'm1'}},
        }
    },
}

BASE = {'$schema': 'https://opencode.ai/config.json'}

ARK = {
    'data': [{
        'id': 'm1',
        'context_window': 1048576,
        'max_output_tokens': 393216,
        'effort': {'default_level': 'high', 'supported_levels': ['low', 'high', 'max', 'none']},
        'features': {'thinking': {'types': ['enabled', 'disabled']},
                     'tools': {'function_calling': True}},
        'token_limits': {'context_window': 1048576, 'max_output_token_length': 393216},
        'modalities': {'input_modalities': ['text', 'image'], 'output_modalities': ['text']},
    }],
}

RELAY = {'data': [{'id': 'm1', 'object': 'model', 'owned_by': 'custom'}]}


class ParamsTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix='mp-test-'))
        self.global_file = self.root / 'global.json'
        self.global_file.write_text(json.dumps(GLOBAL), encoding='utf-8')
        (self.root / 'opencode.json').write_text(json.dumps(BASE), encoding='utf-8')
        self.patches = [
            mock.patch.object(mc, 'project_root', lambda: self.root),
            mock.patch.object(mc, 'global_path', lambda: self.global_file),
        ]
        for patch in self.patches:
            patch.start()
        mc._caps_cache.clear()

    def tearDown(self):
        for patch in self.patches:
            patch.stop()
        mc._caps_cache.clear()

    def _runtime_model(self):
        path = mc.runtime_config()
        data = json.loads(path.read_text(encoding='utf-8'))
        return data['provider']['glob']['models']['m1']

    def test_defaults_are_empty(self):
        self.assertEqual({'reasoning': None, 'thinking': None, 'maxOutput': None},
                         mc.model_params('glob/m1'))

    def test_roundtrip_and_runtime_injection(self):
        mc.set_model_params('glob/m1', reasoning='high', thinking=True, max_output=65536)
        self.assertEqual({'reasoning': 'high', 'thinking': True, 'maxOutput': 65536},
                         mc.model_params('glob/m1'))
        model = self._runtime_model()
        self.assertEqual('high', (model.get('options') or {}).get('reasoningEffort'))
        self.assertEqual(65536, (model.get('limit') or {}).get('output'))

    def test_thinking_off_becomes_reasoning_none(self):
        mc.set_model_params('glob/m1', reasoning='high', thinking=False, max_output=None)
        self.assertEqual('none', (self._runtime_model().get('options') or {}).get('reasoningEffort'))

    def test_clear_removes_keys_but_keeps_slider_params(self):
        mc.update_model('glob', 'm1', temperature=0.1, max_tokens=1200, vision=True)
        mc.set_model_params('glob/m1', reasoning='low', thinking=True, max_output=4096)
        mc.set_model_params('glob/m1', reasoning=None, thinking=None, max_output=None)
        self.assertEqual({'reasoning': None, 'thinking': None, 'maxOutput': None},
                         mc.model_params('glob/m1'))
        entry = (mc.load_local().get('autocase') or {}).get('models', {}).get('glob/m1') or {}
        self.assertEqual(1200, entry.get('maxTokens'))
        self.assertEqual(0.1, entry.get('temperature'))
        model = self._runtime_model()
        self.assertNotIn('reasoningEffort', model.get('options') or {})
        self.assertNotIn('output', model.get('limit') or {})

    def test_rejects_absurd_values(self):
        with self.assertRaises(mc.ModelConfigError):
            mc.set_model_params('glob/m1', reasoning='very long level name', max_output=None)
        with self.assertRaises(mc.ModelConfigError):
            mc.set_model_params('glob/m1', reasoning=None, max_output=0)
        with self.assertRaises(mc.ModelConfigError):
            mc.set_model_params('bad-ref', reasoning='high')


class CapabilitiesTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix='mc-caps-'))
        self.global_file = self.root / 'global.json'
        self.global_file.write_text(json.dumps(GLOBAL), encoding='utf-8')
        (self.root / 'opencode.json').write_text(json.dumps(BASE), encoding='utf-8')
        self.patches = [
            mock.patch.object(mc, 'project_root', lambda: self.root),
            mock.patch.object(mc, 'global_path', lambda: self.global_file),
        ]
        for patch in self.patches:
            patch.start()
        mc._caps_cache.clear()

    def tearDown(self):
        for patch in self.patches:
            patch.stop()
        mc._caps_cache.clear()

    def _resp(self, payload, status=200):
        return mock.Mock(status_code=status, json=lambda: payload)

    @mock.patch.object(mc.requests, 'get')
    def test_reads_effort_thinking_limits(self, get):
        get.return_value = self._resp(ARK)
        out = mc.model_capabilities('glob/m1')
        self.assertTrue(out['available'])
        self.assertEqual(['low', 'high', 'max', 'none'], out['capabilities']['effort']['levels'])
        self.assertEqual('high', out['capabilities']['effort']['default'])
        self.assertEqual(['enabled', 'disabled'], out['capabilities']['thinking']['types'])
        self.assertEqual(393216, out['capabilities']['limits']['output'])
        self.assertTrue(out['capabilities']['tools'])

    @mock.patch.object(mc.requests, 'get')
    def test_relay_without_metadata_still_available(self, get):
        get.return_value = self._resp(RELAY)
        out = mc.model_capabilities('glob/m1')
        self.assertTrue(out['available'])
        self.assertIsNone(out['capabilities']['effort'])
        self.assertIsNone(out['capabilities']['thinking'])

    @mock.patch.object(mc.requests, 'get')
    def test_cache_hits_do_not_refetch(self, get):
        get.return_value = self._resp(ARK)
        mc.model_capabilities('glob/m1')
        mc.model_capabilities('glob/m1')
        self.assertEqual(1, get.call_count)

    @mock.patch.object(mc.requests, 'get')
    def test_non_200_is_reported_not_raised(self, get):
        get.return_value = self._resp({'error': 'bad'}, status=401)
        out = mc.model_capabilities('glob/m1')
        self.assertFalse(out['available'])
        self.assertIn('401', out['reason'])


if __name__ == '__main__':
    unittest.main()
