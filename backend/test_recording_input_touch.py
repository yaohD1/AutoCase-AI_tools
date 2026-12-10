"""页面自己回填进输入框的值，不该被录成「输入」步骤。

洞在哪：input 事件原来只按「暂停 / 拾取 / 非文本型 input」过滤，完全不看值是谁改的。
而页面回填值时同样会 `dispatchEvent(new Event('input', { bubbles: true }))`：

  · 进页面时日期筛选初始化成「最近一天」
  · 点某一行之后，把这一行的编号带进上面的搜索框
  · 点「查询」之后，把格式化好的时间范围写回两个输入框

这些都会被当成用户输入，凭空多出几步。回放时页面本来就会自己填一遍，多出来的步骤
不但没用，定位还多半不唯一（录的是一堆长得一样的日期框）。

判据：人要输入，必然先点这个框、或者 Tab 到它上面敲键——两条都落在 pointerdown /
keydown 上；页面自己填的时候，人根本没碰过它。

这一组直接跑真 recorder.js：注入页面，用 Playwright 造真实点击和键盘（trusted），
用 evaluate 派发（非 trusted），读它 emit 出来的事件。不复制一份判断逻辑到测试里。
"""
import json
import unittest

from app.services.recording.session import RECORDER_JS

HTML = '''<!doctype html><html><head><meta charset="utf-8"></head><body>
<div class="filter">
  <input id="date" type="text" value="">
  <input id="other" type="text" value="">
  <textarea id="note"></textarea>
</div>
</body></html>'''


class AutoFilledInputTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from playwright.sync_api import sync_playwright
        cls._pw = sync_playwright().start()
        cls._browser = cls._pw.chromium.launch()

    @classmethod
    def tearDownClass(cls):
        cls._browser.close()
        cls._pw.stop()

    def setUp(self):
        self.page = self._browser.new_page()
        self.page.set_content(HTML)
        # __pwEmit 是 recorder.js 往外送事件的唯一出口；必须在它安装前就就位。
        self.page.evaluate("""() => {
            window.__events = [];
            window.__pwEmit = (raw) => window.__events.push(raw);
        }""")
        self.page.add_script_tag(path=RECORDER_JS)

    def tearDown(self):
        self.page.close()

    def _fills(self):
        events = [json.loads(raw) for raw in self.page.evaluate('window.__events')]
        return [e for e in events if e.get('type') == 'fill']

    def _program_fill(self, selector, value):
        """模拟页面脚本回填：赋值 + 派发 input（isTrusted 为 false）。"""
        self.page.evaluate("""([sel, val]) => {
            const el = document.querySelector(sel);
            el.value = val;
            el.dispatchEvent(new Event('input', { bubbles: true }));
        }""", [selector, value])

    def test_programmatic_fill_is_ignored(self):
        """没人碰过这个框，页面自己填进去的值不是用户输入。"""
        self._program_fill('#date', '2026-12-09 11:27:18')
        self.assertEqual(self._fills(), [], '页面回填被当成了用户输入')

    def test_programmatic_textarea_fill_is_ignored(self):
        self._program_fill('#note', '自动带出的备注')
        self.assertEqual(self._fills(), [])

    def test_typing_is_recorded(self):
        """真实点击 + 键盘输入照常录。

        每敲一个字符就是一个 input 事件，recorder.js 逐个上报，合并成一条是后端
        session 的活（同一元素连续 fill）。这里只确认值都送出来了、最后一条是完整的。
        """
        self.page.click('#date')
        self.page.keyboard.type('2026')
        fills = self._fills()
        self.assertTrue(fills, '真实输入一条都没录到')
        self.assertEqual(fills[-1]['value'], '2026')

    def test_keyboard_tabbing_is_enough(self):
        """没点过框，但 Tab 到它上面敲了键，也算碰过。"""
        self.page.click('#other')
        self.page.keyboard.press('Shift+Tab')   # 回到 #date
        self.page.keyboard.type('x')
        fills = self._fills()
        self.assertTrue(fills, 'Tab 过去之后敲键应该录进来')
        self.assertEqual(fills[-1]['value'], 'x')

    def test_fill_after_clicking_the_field_is_recorded(self):
        """点开日期面板、再点日期：值由脚本写回，但这是用户选的，必须录。"""
        self.page.click('#date')
        self._program_fill('#date', '2026-12-10')
        fills = self._fills()
        self.assertEqual(len(fills), 1, [e.get('type') for e in fills])
        self.assertEqual(fills[0]['value'], '2026-12-10')

    def test_clicking_another_field_does_not_whitelist(self):
        """碰过 A 框不代表 B 框的值也是人填的——按元素记，不按页面记。"""
        self.page.click('#other')
        self._program_fill('#date', '2026-12-09')
        self.assertEqual(self._fills(), [], '点的是 other，date 的回填不该被录')

    def test_repeated_input_on_touched_field_merges(self):
        """碰过的框里连续输入，仍然由后端合并成一条（这里只确认事件都发得出去）。"""
        self.page.click('#date')
        self.page.keyboard.type('ab')
        values = [e['value'] for e in self._fills()]
        self.assertTrue(values)
        self.assertEqual(values[-1], 'ab')


if __name__ == '__main__':
    unittest.main()
