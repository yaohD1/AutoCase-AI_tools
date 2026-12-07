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


class DefaultModelRefTest(unittest.TestCase):
    """面板「没选过模型」时预选哪个。

    翻过一次车：`opencode models` 第一行永远是这个程序内置的免费模型
    `opencode/big-pickle`，前端以前直接取列表第 0 项，于是每个干净的浏览器
    默认都是它，保存草稿还把它一起存下来。默认值必须来自设置页，而不是列表顺序。
    """

    def _call(self, default, models):
        with mock.patch.object(automation.models_config, 'default_model',
                               return_value=default):
            return automation._default_model_ref(models)

    def test_uses_configured_default(self):
        models = [{'value': 'opencode/big-pickle'}, {'value': 'doubao-vision/x'}]
        self.assertEqual(self._call('doubao-vision/x', models), 'doubao-vision/x')

    def test_empty_when_default_not_listed(self):
        # 配置里有、但这次 `opencode models` 没列出来（key 失效 / provider 被删）：
        # 返回空让前端自己兜底，别往下拉里塞一个选不中的值。
        models = [{'value': 'opencode/big-pickle'}]
        self.assertEqual(self._call('cctq-codex/gpt-6-luna', models), '')

    def test_empty_when_not_configured(self):
        self.assertEqual(self._call('', [{'value': 'opencode/big-pickle'}]), '')

    def test_broken_config_does_not_break_listing(self):
        with mock.patch.object(automation.models_config, 'default_model',
                               side_effect=RuntimeError('boom')):
            self.assertEqual(automation._default_model_ref([{'value': 'a/b'}]), '')


if __name__ == '__main__':
    unittest.main()
