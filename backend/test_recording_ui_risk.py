"""录制期 UI 风险提示：A 操作时上下文（弹窗内/已有浮层）+ B 操作后新出现的浮层。

一组直接跑真 recorder.js（注入页面、真实点击、读 __pwEmit 事件），
一组跑真录制会话（recorder.js → Python session → 步骤上的 ui_context / risk_hint）。
"""
import json
import http.server
import threading
import time
import unittest

from app.services.recording.session import RECORDER_JS, RecordingSession

PAGE = '''<!doctype html><html><head><meta charset="utf-8"></head><body style="margin:0">
<button id="open" style="display:block;margin:20px">打开弹窗</button>
<button id="plain" style="display:block;margin:20px">普通操作</button>
<div id="dlg" role="dialog" style="display:none;position:fixed;left:20px;top:100px;
     width:240px;height:120px;background:#fff;border:1px solid #ccc">
  <button id="save" style="display:block;margin:20px">保存</button>
</div>
<div id="toast-box"></div>
<script>
document.getElementById('open').addEventListener('click', function () {
  setTimeout(function () { document.getElementById('dlg').style.display = 'block'; }, 50);
});
document.getElementById('save').addEventListener('click', function () {
  setTimeout(function () {
    var t = document.createElement('div');
    t.className = 'v-snackbar__content';
    t.textContent = '保存成功';
    t.style.cssText = 'position:fixed;left:20px;top:10px;padding:8px;background:#333;color:#fff';
    document.body.appendChild(t);
  }, 30);
});
</script>
</body></html>'''


class _Handler(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        body = PAGE.encode('utf-8')
        self.send_response(200)
        self.send_header('Content-Type', 'text/html; charset=utf-8')
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


class _BrowserBase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from playwright.sync_api import sync_playwright
        cls._pw = sync_playwright().start()
        cls._browser = cls._pw.chromium.launch()

    @classmethod
    def tearDownClass(cls):
        cls._browser.close()
        cls._pw.stop()


class RecorderJsRiskTest(_BrowserBase):
    def setUp(self):
        self.page = self._browser.new_page()
        self.page.set_content(PAGE)
        self.page.evaluate("""() => {
            window.__events = [];
            window.__pwEmit = (raw) => window.__events.push(raw);
        }""")
        self.page.add_script_tag(path=RECORDER_JS)

    def tearDown(self):
        self.page.close()

    def _events(self, kind=None):
        events = [json.loads(raw) for raw in self.page.evaluate('window.__events')]
        return [e for e in events if kind is None or e.get('type') == kind]

    def test_click_inside_dialog_marks_context(self):
        self.page.evaluate("document.getElementById('dlg').style.display = 'block'")
        self.page.click('#save')
        click = self._events('click')[-1]
        self.assertTrue(click['ui_context']['in_dialog'])
        self.assertTrue(click.get('action_id'))

    def test_existing_toast_is_reported_in_action_context(self):
        self.page.evaluate("""() => {
            const t = document.createElement('div');
            t.className = 'v-snackbar__content';
            t.textContent = '正在保存';
            t.style.cssText = 'position:fixed;left:20px;top:10px;padding:8px';
            document.body.appendChild(t);
        }""")
        self.page.click('#plain')
        click = self._events('click')[-1]
        self.assertIn('提示条', click['ui_context']['present'])

    def test_new_dialog_after_click_emits_risk(self):
        self.page.click('#open')
        self.page.wait_for_timeout(600)
        click = self._events('click')[-1]
        risks = [e for e in self._events('ui_risk') if e.get('action_id') == click['action_id']]
        self.assertEqual(len(risks), 1)
        self.assertEqual(risks[0]['kinds'], ['弹窗'])

    def test_new_toast_after_click_inside_dialog_emits_risk(self):
        self.page.evaluate("document.getElementById('dlg').style.display = 'block'")
        self.page.click('#save')
        self.page.wait_for_timeout(600)
        click = self._events('click')[-1]
        risks = [e for e in self._events('ui_risk') if e.get('action_id') == click['action_id']]
        self.assertEqual(risks[0]['kinds'], ['提示条'])


def _in_thread(session, fn, timeout=20):
    done = threading.Event()
    box = {}

    def task():
        try:
            box['value'] = fn()
        except Exception as exc:  # noqa: BLE001
            box['error'] = exc
        finally:
            done.set()

    session._inbox.put(task)
    if not done.wait(timeout):
        raise RuntimeError('录制线程超时')
    if 'error' in box:
        raise box['error']
    return box['value']


def _wait_for(check, timeout=10):
    end = time.time() + timeout
    while time.time() < end:
        if check():
            return True
        time.sleep(0.05)
    return check()


class RecordingRiskSessionTest(unittest.TestCase):
    """真 recorder.js + 真录制会话：风险提示落到对应步骤上。"""

    @classmethod
    def setUpClass(cls):
        cls.server = http.server.ThreadingHTTPServer(('127.0.0.1', 0), _Handler)
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        cls.base = 'http://127.0.0.1:%d' % cls.server.server_address[1]

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def setUp(self):
        RecordingSession._current = None

    def tearDown(self):
        RecordingSession.dispose_current()

    def _start(self):
        return RecordingSession.start_new(
            self.base + '/', headless=True, ask_daemon=False,
            driver=lambda session, page: setattr(session, '_test_page', page))

    def _click(self, session, page, selector, hold=0.25):
        box = _in_thread(session, lambda: page.locator(selector).bounding_box())
        x = box['x'] + box['width'] / 2
        y = box['y'] + box['height'] / 2
        _in_thread(session, lambda: page.mouse.move(x, y))
        _in_thread(session, lambda: page.mouse.down())
        time.sleep(hold)
        _in_thread(session, lambda: page.mouse.up())

    def test_dialog_open_and_in_dialog_click_get_risk_hints(self):
        session = self._start()
        page = session._test_page
        self._click(session, page, '#open')
        self.assertTrue(_wait_for(lambda: any(
            s.get('risk_hint') and s['risk_hint'].get('placement') == 'after'
            for s in session.snapshot()['steps'])), '操作后打开弹窗没有产生等待提示')
        open_step = next(s for s in session.snapshot()['steps'] if s.get('risk_hint'))
        self.assertIn('弹窗', open_step['risk_hint']['message'])

        self._click(session, page, '#save')
        self.assertTrue(_wait_for(lambda: any(
            s.get('ui_context', {}).get('in_dialog') and s.get('risk_hint')
            for s in session.snapshot()['steps'])), '弹窗内点击没有记录上下文/后续提示')
        save_step = next(s for s in session.snapshot()['steps']
                         if s.get('ui_context', {}).get('in_dialog'))
        self.assertIn('提示条', save_step['risk_hint']['message'])
        self.assertEqual(save_step['risk_hint']['placement'], 'after')


if __name__ == '__main__':
    unittest.main()
