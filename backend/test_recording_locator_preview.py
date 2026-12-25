# -*- coding: utf-8 -*-
"""悬停定位候选 → 被测页面上红框圈出命中的元素（RfDebugListener.PREVIEW_JS）。

不复制一份画框逻辑到测试里：直接跑 listener 里的那段 JS，在真 Chromium 里看
红框到底画在谁身上、该收的时候收没收干净。
"""
import importlib.util
import unittest
from pathlib import Path

from app.services.recording import rundebug

LISTENER = Path(rundebug.__file__).with_name('RfDebugListener.py')

PAGE = """<!doctype html><html><head><meta charset="utf-8">
<style>body{margin:0;font:14px sans-serif}</style></head><body>
<div style="padding:30px">
  <button id="save" class="btn" style="padding:6px 14px">保存</button>
  <button class="dup" style="padding:6px 14px">重复一</button>
  <button class="dup" style="padding:6px 14px">重复二</button>
  <div id="hidden" style="display:none">看不见</div>
</div>
<div style="height:2200px"></div>
<button id="far" style="padding:6px 14px">很下面</button>
</body></html>"""


def _load_listener():
    spec = importlib.util.spec_from_file_location('rf_debug_listener_preview_js', LISTENER)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class LocatorPreviewJsTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from playwright.sync_api import sync_playwright
        cls.module = _load_listener()
        cls._pw = sync_playwright().start()
        cls._browser = cls._pw.chromium.launch()

    @classmethod
    def tearDownClass(cls):
        cls._browser.close()
        cls._pw.stop()

    def setUp(self):
        self.page = self._browser.new_page(viewport={'width': 900, 'height': 600})
        self.page.set_content(PAGE)

    def tearDown(self):
        self.page.close()

    # ---- 夹具 ----

    def _run(self, source, *args):
        """按 Selenium execute_script 的口径跑：函数体 + arguments[i]。"""
        return self.page.evaluate(
            """([source, args]) => new Function(source).apply(null, args)""",
            [source, list(args)])

    def _preview(self, strategy, value):
        return self._run(self.module.PREVIEW_JS, strategy, value)

    def _clear(self):
        return self._run(self.module.PREVIEW_CLEAR_JS)

    def _host(self):
        return self.page.evaluate("""() => {
            const host = document.getElementById('__autocase_preview');
            if (!host) return null;
            const root = host.shadowRoot || host;
            const box = root.querySelector('.pv-box');
            const tag = root.querySelector('.pv-tag');
            if (!box) return {empty: true};
            const st = getComputedStyle(box);
            const r = box.getBoundingClientRect();
            return {
                display: st.display,
                border: st.borderTopColor,
                left: r.left, top: r.top, width: r.width, height: r.height,
                tag: tag ? tag.textContent : '',
                tagDisplay: tag ? getComputedStyle(tag).display : '',
            };
        }""")

    def _rect(self, selector):
        return self.page.eval_on_selector(selector, """el => {
            const r = el.getBoundingClientRect();
            return {x: r.left, y: r.top, w: r.width, h: r.height};
        }""")

    # ---- 画框 ----

    def test_xpath_preview_frames_the_matched_element_in_red(self):
        res = self._preview('xpath', "//button[@id='save']")
        self.assertTrue(res['ok'])
        btn = self._rect('#save')
        host = self._host()
        self.assertIsNotNone(host)
        self.assertEqual(host['display'], 'block')
        self.assertEqual(host['border'], 'rgb(255, 59, 48)')
        self.assertAlmostEqual(host['left'], btn['x'], delta=1)
        self.assertAlmostEqual(host['top'], btn['y'], delta=1)
        self.assertAlmostEqual(host['width'], btn['w'], delta=1)
        self.assertAlmostEqual(host['height'], btn['h'], delta=1)
        self.assertEqual(host['tagDisplay'], 'none')

    def test_css_multi_match_frames_the_first_hit(self):
        res = self._preview('css', '.dup')
        self.assertTrue(res['ok'])
        self.assertEqual(res['count'], 2)
        first = self._rect('.dup >> nth=0')
        host = self._host()
        self.assertEqual(host['display'], 'block')
        self.assertAlmostEqual(host['left'], first['x'], delta=1)
        self.assertAlmostEqual(host['top'], first['y'], delta=1)

    def test_inline_nth_xpath_frames_that_nth_match(self):
        res = self._preview('xpath', '(//button[@class="dup"])[2]')
        self.assertTrue(res['ok'])
        second = self._rect('.dup >> nth=1')
        host = self._host()
        self.assertAlmostEqual(host['top'], second['y'], delta=1)

    def test_second_preview_reuses_the_same_host(self):
        self._preview('css', '#save')
        self._preview('xpath', '(//button[@class="dup"])[2]')
        count = self.page.evaluate("document.querySelectorAll('#__autocase_preview').length")
        self.assertEqual(count, 1)
        second = self._rect('.dup >> nth=1')
        host = self._host()
        self.assertAlmostEqual(host['top'], second['y'], delta=1)

    # ---- 没命中 / 出错 / 看不见 ----

    def test_no_match_removes_an_existing_box(self):
        self._preview('css', '#save')
        res = self._preview('xpath', "//button[@id='nope']")
        self.assertFalse(res['ok'])
        self.assertEqual(res.get('count'), 0)
        self.assertIsNone(self._host())

    def test_invalid_locator_clears_without_raising(self):
        self._preview('css', '#save')
        res = self._preview('xpath', '//*[@id=')
        self.assertFalse(res['ok'])
        self.assertIn('error', res)
        self.assertIsNone(self._host())

    def test_offscreen_element_shows_a_hint_instead_of_an_offscreen_box(self):
        res = self._preview('css', '#far')
        self.assertTrue(res['ok'])
        self.assertEqual(res.get('offscreen'), '下方')
        host = self._host()
        self.assertEqual(host['display'], 'none')
        self.assertEqual(host['tagDisplay'], 'block')
        self.assertIn('下方', host['tag'])

    def test_hidden_element_shows_a_hint(self):
        res = self._preview('css', '#hidden')
        self.assertTrue(res['ok'])
        self.assertFalse(res.get('visible', True))
        host = self._host()
        self.assertEqual(host['display'], 'none')
        self.assertIn('不可见', host['tag'])

    # ---- 收框 / 不动页面 ----

    def test_clear_removes_the_box(self):
        self._preview('css', '#save')
        self.assertIsNotNone(self._host())
        self._clear()
        self.assertIsNone(self._host())

    def test_preview_does_not_touch_page_layout_or_scroll(self):
        before = self.page.evaluate(
            "[window.scrollY, document.body.scrollHeight, document.body.children.length]")
        self._preview('css', '#save')
        after = self.page.evaluate(
            "[window.scrollY, document.body.scrollHeight, document.body.children.length]")
        self.assertEqual(before, after)


if __name__ == '__main__':
    unittest.main()
