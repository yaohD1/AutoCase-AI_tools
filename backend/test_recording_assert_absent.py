# -*- coding: utf-8 -*-
"""「数据不在了」两类断言：page_text_not_contains（整页不含文字）与 absent（元素不存在）。

只覆盖不依赖浏览器的部分：意图校验、录制时「此刻是否成立」的判定、Playwright 任务书投影。
生成侧的 Robot 关键字映射由 test_recording_emit 覆盖（它读的是提示词）。
"""
import unittest
from unittest import mock

from app.services.recording import intent, spec_render, verify


class FakeFrame(object):
    """只实现 verify._check 会用到的那一个方法。"""

    def __init__(self, text=''):
        self._text = text
        self.url = 'http://a/'

    def evaluate(self, js, *args, **kwargs):  # noqa: ARG002 - 签名对齐 Playwright
        return self._text


class TextAssertTest(unittest.TestCase):
    def test_not_contains_ok_when_text_gone(self):
        out = verify.check(FakeFrame('终端资产 共 3 条'), None,
                           {'type': 'page_text_not_contains', 'value': '460880000000055'})
        self.assertTrue(out['ok'])

    def test_not_contains_fails_when_text_still_there(self):
        out = verify.check(FakeFrame('终端资产 460880000000055'), None,
                           {'type': 'page_text_not_contains', 'value': '460880000000055'})
        self.assertFalse(out['ok'])
        self.assertIn('还有这段内容', out['detail'])


class AbsentVerifyTest(unittest.TestCase):
    """absent 的成立条件就是「找不到」。

    这里单独盯一下：其余类型在 count == 0 时一律判不成立，
    absent 必须反过来——否则录制时点「验证」永远说不成立，回放却通过。
    """

    def _check(self, count):
        loc = mock.Mock()
        loc.count.return_value = count
        with mock.patch.object(verify, '_locator',
                               return_value=(loc, {'desc': 'css=.row', 'count': count})):
            return verify.check(object(), {'candidates': [{'spec': {}}]},
                                {'type': 'absent', 'target': '那一行'})

    def test_ok_when_element_missing(self):
        self.assertTrue(self._check(0)['ok'])

    def test_fails_when_element_still_present(self):
        out = self._check(1)
        self.assertFalse(out['ok'])
        self.assertIn('还在页面上', out['detail'])


class SpecProjectionTest(unittest.TestCase):
    def test_page_text_not_contains_line(self):
        line = spec_render._assert_line({
            'type': 'assert',
            'intent': {'type': 'page_text_not_contains', 'value': 'abc'},
        })
        self.assertIn('not.toContainText', line[0])
        self.assertIn('"abc"', line[0])


class ValidateTest(unittest.TestCase):
    def test_absent_requires_known_target(self):
        got = intent.validate({'type': 'absent', 'target': '提交'}, ['提交'])
        self.assertEqual(got['target'], '提交')
        with self.assertRaises(intent.IntentError):
            intent.validate({'type': 'absent'}, ['提交'])

    def test_page_text_not_contains_requires_value(self):
        got = intent.validate({'type': 'page_text_not_contains', 'value': ' abc '}, [])
        self.assertEqual(got['value'], 'abc')
        self.assertIsNone(got['target'])
        with self.assertRaises(intent.IntentError):
            intent.validate({'type': 'page_text_not_contains'}, [])


if __name__ == '__main__':
    unittest.main()
