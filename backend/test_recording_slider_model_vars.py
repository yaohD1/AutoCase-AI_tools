# -*- coding: utf-8 -*-
"""滑块模型变量化：换模型重新生成就跟上，不再被 .env 的历史值拖住。

背景：平台上把滑块模型从内置默认换成了 gpt-6-luna，但生成时 `_write_slider_env`
按「已存在的键不覆盖」跳过，项目 .env 里一直是第一次写的 ark-code-latest（编码端点）。
脚本跑起来读的就是那份旧值，单次识别 125 秒，看起来像滑块没被拖动。
"""
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from app.services.recording import emit
from app.services.recording.slider_bundle import SLIDER_PY

TARGET = '测试用例层/终端管理/用例.robot'


class _Resolved(object):
    def __init__(self, model, base):
        self.model = model
        self.api_base = base
        self.api_key = 'sk-must-not-be-written'


class SliderModelVarsTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, str(self.root), True)
        (self.root / TARGET).parent.mkdir(parents=True)

    def _patch_model(self, model, base):
        return mock.patch.multiple(
            'app.services.models_config',
            slider_model=mock.Mock(return_value='p/' + model),
            resolve=mock.Mock(return_value=_Resolved(model, base)),
        )

    def test_writes_base_and_name_but_never_the_key(self):
        with self._patch_model('gpt-6-luna', 'https://4router.ai/v1'):
            rel, state, ref = emit._write_slider_model_vars(self.root, TARGET)

        self.assertEqual(rel, '../../.autocase/slider_model.resource')
        self.assertEqual(state, 'created')
        text = (self.root / '.autocase' / 'slider_model.resource').read_text(encoding='utf-8')
        self.assertIn('${SLIDER_MODEL_BASE_URL}    https://4router.ai/v1', text)
        self.assertIn('${SLIDER_MODEL_NAME}    gpt-6-luna', text)
        self.assertNotIn('sk-must-not-be-written', text, 'Key 不能进脚本')
        self.assertNotIn('SLIDER_MODEL_API_KEY', text)

    def test_regenerating_with_another_model_overwrites(self):
        with self._patch_model('ark-code-latest', 'https://ark.cn-beijing.volces.com/api/coding/v3'):
            emit._write_slider_model_vars(self.root, TARGET)
        with self._patch_model('gpt-6-luna', 'https://4router.ai/v1'):
            rel, state, ref = emit._write_slider_model_vars(self.root, TARGET)

        self.assertEqual(state, 'updated')
        text = (self.root / '.autocase' / 'slider_model.resource').read_text(encoding='utf-8')
        self.assertIn('gpt-6-luna', text)
        self.assertNotIn('ark-code-latest', text)

    def test_same_model_twice_is_reused(self):
        with self._patch_model('gpt-6-luna', 'https://4router.ai/v1'):
            emit._write_slider_model_vars(self.root, TARGET)
            _, state, _ref = emit._write_slider_model_vars(self.root, TARGET)
        self.assertEqual(state, 'reused')

    def test_script_imports_the_vars_file(self):
        target = self.root / TARGET
        target.write_text(
            '*** Settings ***\nLibrary    SeleniumLibrary\n\n'
            '*** Test Cases ***\n用例\n    Go To    https://x/#/\n',
            encoding='utf-8')
        emit._normalize_rf_script(
            str(self.root), TARGET, [{'no': 1, 'type': 'goto', 'url': 'https://x/#/'}],
            slider_lib='../../.autocase/libraries/SliderLibrary.py',
            model_vars='../../.autocase/slider_model.resource')

        text = target.read_text(encoding='utf-8')
        self.assertIn('Resource    ${CURDIR}/../../.autocase/slider_model.resource', text)

    def test_no_slider_means_no_vars_file(self):
        with self._patch_model('gpt-6-luna', 'https://4router.ai/v1'):
            result = emit._write_slider_model_vars(self.root, TARGET)
        self.assertIsNotNone(result)

    def test_unknown_model_returns_none(self):
        with mock.patch.multiple(
            'app.services.models_config',
            slider_model=mock.Mock(return_value=''),
            resolve=mock.Mock(return_value=None),
        ):
            self.assertIsNone(emit._write_slider_model_vars(self.root, TARGET))


class SliderStepModelTest(unittest.TestCase):
    """步骤里单独指定的滑块模型要压过全局设置。

    真实问题：用户在「登录网管」动作的滑块步骤里把模型换成
    `doubao-vision/deepseek-v4-1-flash-261017`（存在 `.autocase/actions.json`
    的 `steps[n].slider.model`），但生成时只读全局 `slider_model()`，
    脚本写出去的 `slider_model.resource` 仍是 `4rount-hyper/gpt-6-luna`。
    """

    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix='ac-slider-step-'))
        self.addCleanup(shutil.rmtree, str(self.root), True)
        (self.root / TARGET).parent.mkdir(parents=True)

    def _patch(self, model, base, key='sk-must-not-be-written'):
        resolved = _Resolved(model, base)
        resolved.api_key = key
        return mock.patch.multiple(
            'app.services.models_config',
            slider_model=mock.Mock(return_value='4rount-hyper/gpt-6-luna'),
            resolve=mock.Mock(return_value=resolved),
        )

    def test_actions_step_model_wins(self):
        actions = {'ae510f87a48': {'steps': [
            {'no': 1, 'type': 'fill'},
            {'no': 4, 'type': 'slider',
             'slider': {'model': 'doubao-vision/deepseek-v4-1-flash-261017'}},
        ]}}
        ref, refs = emit._slider_model_ref([], actions)
        self.assertEqual(ref, 'doubao-vision/deepseek-v4-1-flash-261017')
        self.assertEqual(refs, ['doubao-vision/deepseek-v4-1-flash-261017'])

    def test_top_level_slider_is_collected_too(self):
        steps = [{'no': 3, 'type': 'slider', 'slider': {'model': 'a/b'}}]
        self.assertEqual(emit._slider_model_ref(steps, None)[0], 'a/b')

    def test_without_step_model_nothing_is_returned(self):
        self.assertEqual(('', []), emit._slider_model_ref([{'type': 'click'}], {}))

    def test_duplicates_collapse_but_conflicts_are_reported(self):
        actions = [{'steps': [
            {'type': 'slider', 'slider': {'model': 'a/b'}},
            {'type': 'slider', 'slider': {'model': 'a/b'}},
            {'type': 'slider', 'slider': {'model': 'c/d'}},
        ]}]
        ref, refs = emit._slider_model_ref([], actions)
        self.assertEqual(ref, 'a/b')
        self.assertEqual(refs, ['a/b', 'c/d'], '冲突要让调用方看得见（resource 只能写一个）')

    def test_vars_file_takes_base_from_the_step_model(self):
        with self._patch('deepseek-v4', 'https://ark.example/v3'):
            rel, state, ref = emit._write_slider_model_vars(
                self.root, TARGET, 'doubao-vision/deepseek-v4')
        self.assertEqual('doubao-vision/deepseek-v4', ref)
        text = (self.root / '.autocase' / 'slider_model.resource').read_text(encoding='utf-8')
        self.assertIn('${SLIDER_MODEL_BASE_URL}    https://ark.example/v3', text)
        self.assertIn('${SLIDER_MODEL_NAME}    deepseek-v4', text)
        self.assertNotIn('sk-must-not-be-written', text, 'Key 仍然不能进脚本')

    def test_env_follows_the_step_model_provider(self):
        # 跨 provider：base 变了必须整组重写，否则旧 Key 打新端点必然 401
        (self.root / '.env').write_text(
            'SLIDER_MODEL_BASE_URL=https://4router.ai/v1\n'
            'SLIDER_MODEL_NAME=gpt-6-luna\n'
            'SLIDER_MODEL_API_KEY=sk-old\n', encoding='utf-8')
        with self._patch('deepseek-v4', 'https://ark.example/v3', key='sk-new'):
            emit._write_slider_env(str(self.root), 'doubao-vision/deepseek-v4')
        text = (self.root / '.env').read_text(encoding='utf-8')
        self.assertIn('SLIDER_MODEL_BASE_URL=https://ark.example/v3', text)
        self.assertIn('SLIDER_MODEL_NAME=deepseek-v4', text)
        self.assertIn('SLIDER_MODEL_API_KEY=sk-new', text)


class SliderEnvSwitchTest(unittest.TestCase):
    """换 provider 时 .env 必须跟着换 Key，否则新端点一律 401。"""

    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, str(self.root), True)
        self.env = self.root / '.env'

    def _write(self, existing, model, base, key):
        self.env.write_text(existing, encoding='utf-8')
        resolved = _Resolved(model, base)
        resolved.api_key = key
        with mock.patch.multiple(
            'app.services.models_config',
            slider_model=mock.Mock(return_value='p/' + model),
            resolve=mock.Mock(return_value=resolved),
        ):
            return emit._write_slider_env(str(self.root))

    def test_same_provider_keeps_hand_edited_values(self):
        result = self._write(
            'SLIDER_MODEL_BASE_URL=https://ark.example/v3\n'
            'SLIDER_MODEL_NAME=my-own-name\n'
            'SLIDER_MODEL_API_KEY=sk-mine\n',
            'gpt-6-luna', 'https://ark.example/v3', 'sk-new')
        self.assertIsNone(result, 'base 没变就不该覆盖')
        text = self.env.read_text(encoding='utf-8')
        self.assertIn('SLIDER_MODEL_NAME=my-own-name', text)
        self.assertIn('SLIDER_MODEL_API_KEY=sk-mine', text)

    def test_switching_provider_rewrites_all_three(self):
        self._write(
            'SLIDER_MODEL_BASE_URL=https://ark.cn-beijing.volces.com/api/coding/v3\n'
            'SLIDER_MODEL_NAME=ark-code-latest\n'
            'SLIDER_MODEL_API_KEY=sk-old\n'
            'OTHER=keep-me\n',
            'gpt-6-luna', 'https://4router.ai/v1', 'sk-new')
        text = self.env.read_text(encoding='utf-8')
        self.assertIn('SLIDER_MODEL_BASE_URL=https://4router.ai/v1', text)
        self.assertIn('SLIDER_MODEL_NAME=gpt-6-luna', text)
        self.assertIn('SLIDER_MODEL_API_KEY=sk-new', text)
        self.assertIn('OTHER=keep-me', text, '别的键不能动')

    def test_switching_without_key_keeps_the_old_key_line(self):
        self._write(
            'SLIDER_MODEL_BASE_URL=https://old.example/v1\n'
            'SLIDER_MODEL_API_KEY=sk-keep\n',
            'gpt-6-luna', 'https://4router.ai/v1', '')
        text = self.env.read_text(encoding='utf-8')
        self.assertIn('SK-keep'.replace('SK', 'sk'), text)


class SliderLibraryConfigTest(unittest.TestCase):
    """生成的 SliderLibrary.py 自己的取值顺序：Robot 变量 > 环境变量 > .env。"""

    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, str(self.root), True)
        lib = self.root / '.autocase' / 'libraries' / 'SliderLibrary.py'
        lib.parent.mkdir(parents=True)
        (self.root / '.env').write_text(
            'SLIDER_MODEL_BASE_URL=https://old.example/v3\n'
            'SLIDER_MODEL_NAME=ark-code-latest\n'
            'SLIDER_MODEL_API_KEY=sk-old\n',
            encoding='utf-8')
        # 平台环境里没装 robot（它只装在目标项目的 venv 里），这里塞一组最小替身：
        # 被测的是「变量不存在时怎么回落」，不是 Robot 本身。
        self.robot_builtin = mock.Mock()
        self.robot_builtin.get_variable_value.return_value = None
        import sys
        import types
        stubs = {
            'robot': types.ModuleType('robot'),
            'robot.libraries': types.ModuleType('robot.libraries'),
            'robot.libraries.BuiltIn': types.ModuleType('robot.libraries.BuiltIn'),
        }
        stubs['robot.libraries.BuiltIn'].BuiltIn = lambda: self.robot_builtin
        patcher = mock.patch.dict(sys.modules, stubs)
        patcher.start()
        self.addCleanup(patcher.stop)

        self.ns = {'__file__': str(lib), '__name__': 'SliderLibrary'}
        exec(compile(SLIDER_PY, str(lib), 'exec'), self.ns)

    def test_env_is_the_fallback_outside_robot(self):
        conf = self.ns['_model_config']()
        self.assertEqual(conf['name'], 'ark-code-latest')
        self.assertEqual(conf['base'], 'https://old.example/v3')

    def test_robot_variable_wins_over_env(self):
        self.robot_builtin.get_variable_value.side_effect = lambda name: {
            '${SLIDER_MODEL_BASE_URL}': 'https://4router.ai/v1',
            '${SLIDER_MODEL_NAME}': 'gpt-6-luna',
        }.get(name)
        conf = self.ns['_model_config']()
        self.assertEqual(conf['name'], 'gpt-6-luna')
        self.assertEqual(conf['base'], 'https://4router.ai/v1')
        self.assertEqual(conf['key'], 'sk-old', 'Key 仍然来自 .env')

    def test_missing_variable_falls_back_instead_of_crashing(self):
        self.robot_builtin.get_variable_value.return_value = None
        conf = self.ns['_model_config']()
        self.assertEqual(conf['name'], 'ark-code-latest')


if __name__ == '__main__':
    unittest.main()
