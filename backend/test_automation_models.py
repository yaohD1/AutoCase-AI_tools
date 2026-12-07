# -*- coding: utf-8 -*-
"""录制页模型清单的来源。

翻过一次跟头：录制配置页的下拉只列 `opencode/*` 那些内置免费模型，在设置页里
新加的服务一个也看不到。原因是 `/automation/models` 直接跑 `opencode models`
却没带 OPENCODE_CONFIG，opencode 只认全局配置，项目级那份 opencode.models.json
（设置页写的）根本没被读到。
"""
import os
import unittest
from pathlib import Path
from unittest import mock

from app.routes import automation


class ModelsEnvTest(unittest.TestCase):
    def test_env_carries_runtime_config(self):
        target = Path('/tmp/rt.json')
        with mock.patch.object(automation.models_config, 'runtime_config',
                               return_value=target):
            env = automation._models_env()
        self.assertEqual(env['OPENCODE_CONFIG'], str(target))
        # 整份环境要保留，否则 PATH 之类的会丢
        self.assertIsInstance(env, dict)
        self.assertTrue(env)

    def test_env_falls_back_when_config_broken(self):
        saved = os.environ.pop('OPENCODE_CONFIG', None)
        try:
            with mock.patch.object(automation.models_config, 'runtime_config',
                                   side_effect=RuntimeError('boom')):
                env = automation._models_env()
            self.assertNotIn('OPENCODE_CONFIG', env)
        finally:
            if saved is not None:
                os.environ['OPENCODE_CONFIG'] = saved


class ParseModelLinesTest(unittest.TestCase):
    def test_keeps_only_provider_slash_model(self):
        text = 'opencode/big-pickle\n\n4rount-hyper/gpt-6-luna\ngarbage\n'
        values = [m['value'] for m in automation._parse_model_lines(text)]
        self.assertEqual(['opencode/big-pickle', '4rount-hyper/gpt-6-luna'], values)

    def test_drops_lines_with_spaces(self):
        # 带描述或表格对齐的行不是模型名，混进来会让下拉出现点不动的项
        text = 'a/b    # 某模型\nc/d\n'
        values = [m['value'] for m in automation._parse_model_lines(text)]
        self.assertEqual(['c/d'], values)

    def test_splits_provider_and_model(self):
        rows = automation._parse_model_lines('doubao-vision/deepseek-v4-1-flash-261017\n')
        self.assertEqual('doubao-vision', rows[0]['provider'])
        self.assertEqual('deepseek-v4-1-flash-261017', rows[0]['model'])


if __name__ == '__main__':
    unittest.main()
