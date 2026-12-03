"""断言多匹配时的文本收敛。

真实故障：表格里手工插的「元素可见 862198086581831」被解析成
`tr > td:nth-of-type(2)`——一个纯结构定位，天生匹配每一行。点完查询、新数据还没
回来的一两秒里页面上是旧的 10 行，strict 模式当场就抛 violation（实测 timeout=15s
也只用了 0.02 秒），15 秒等待根本没机会生效。

收敛规则：匹配到多个时，用断言里的目标文本过滤成一个；目标不在页面上就变成 0 个，
expect 才会老实等它出现。只对「期望元素存在」的断言做，hidden 类收敛成 0 个会假绿。
"""
import unittest
from unittest import mock

from app.services.recording import replay

WANT = '862198086581831'
STRUCT = {'desc': 'locator("tr > td:nth-of-type(2)")', 'count': 1}


class NarrowByTargetTest(unittest.TestCase):
    @staticmethod
    def _loc(count, filter_raises=False):
        loc = mock.MagicMock()
        loc.count.return_value = count
        if filter_raises:
            loc.filter.side_effect = RuntimeError('boom')
        return loc

    def test_single_match_is_left_alone(self):
        loc = self._loc(1)
        out, narrowed = replay._narrow_by_target(loc, WANT)
        self.assertIs(out, loc)
        self.assertFalse(narrowed)
        loc.filter.assert_not_called()

    def test_multi_match_narrows_by_text(self):
        loc = self._loc(10)
        out, narrowed = replay._narrow_by_target(loc, WANT)
        self.assertTrue(narrowed)
        self.assertIs(out, loc.filter.return_value)
        loc.filter.assert_called_once_with(has_text=WANT)

    def test_empty_target_keeps_original(self):
        loc = self._loc(10)
        out, narrowed = replay._narrow_by_target(loc, '   ')
        self.assertIs(out, loc)
        self.assertFalse(narrowed)
        loc.filter.assert_not_called()

    def test_count_failure_keeps_original(self):
        """数不出来就按原样走：别让收敛本身把断言搞挂。"""
        loc = mock.MagicMock()
        loc.count.side_effect = RuntimeError('boom')
        out, narrowed = replay._narrow_by_target(loc, WANT)
        self.assertIs(out, loc)
        self.assertFalse(narrowed)

    def test_filter_failure_keeps_original(self):
        loc = self._loc(3, filter_raises=True)
        out, narrowed = replay._narrow_by_target(loc, WANT)
        self.assertIs(out, loc)
        self.assertFalse(narrowed)


class AssertUsesNarrowTest(unittest.TestCase):
    def _run(self, kind, count=10, target_text=WANT):
        loc = mock.MagicMock()
        loc.count.return_value = count
        with mock.patch.object(replay, '_locator', return_value=(loc, dict(STRUCT))), \
                mock.patch.object(replay, 'expect'):
            chosen = replay._assert_once(
                {'type': kind, 'target': target_text, 'value': 'v'},
                {'snap': {}}, mock.MagicMock(), 'playwright', 1000)
        return loc, chosen

    def test_visible_narrows(self):
        loc, chosen = self._run('visible')
        loc.filter.assert_called_once_with(has_text=WANT)
        self.assertTrue(chosen.get('narrowed'))

    def test_text_contains_narrows(self):
        loc, _ = self._run('text_contains')
        loc.filter.assert_called_once()

    def test_enabled_narrows(self):
        loc, _ = self._run('enabled')
        loc.filter.assert_called_once()

    def test_hidden_does_not_narrow(self):
        """hidden 收敛成 0 个匹配会通过，等于把失败改成假绿。"""
        loc, chosen = self._run('hidden')
        loc.filter.assert_not_called()
        self.assertNotIn('narrowed', chosen)

    def test_wait_hidden_does_not_narrow(self):
        loc, _ = self._run('wait_hidden')
        loc.filter.assert_not_called()

    def test_single_match_does_not_narrow(self):
        loc, chosen = self._run('visible', count=1)
        loc.filter.assert_not_called()
        self.assertNotIn('narrowed', chosen)

    def test_empty_target_does_not_narrow(self):
        loc, chosen = self._run('visible', target_text='')
        loc.filter.assert_not_called()
        self.assertNotIn('narrowed', chosen)


if __name__ == '__main__':
    unittest.main()
