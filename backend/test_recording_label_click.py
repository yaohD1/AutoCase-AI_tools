"""树组件用 <label> 当节点时，点击必须能录成步骤。

真实案例：艾灵 AiUMS 左侧核心网树节点是 `label.mdc-tree-node__label`
（如 5GCCP220 / 5GCCP215 / 5GCCP116）。旧规则把所有 `label` 的 click 都丢掉，
理由是「点 label 只是操作关联的表单控件，值由 change/fill 表达」——但树节点
label 没有关联任何表单控件，点击后也没有后续 change，整步就消失了。

现在的口径：只有真的关联了表单控件的 label 才丢；没有关联的 label 按普通
可点元素记录。这一组用真实浏览器跑真 recorder.js 和真录制会话。
"""
import http.server
import threading
import time
import unittest

from app.services.recording.session import RecordingSession

TREE_PAGE = '''<!doctype html><html><head><meta charset="utf-8"></head><body style="margin:0">
<ul class="mdc-tree" style="list-style:none;padding:0;margin:0">
  <li><div><label class="mdc-tree-node__label"
      style="display:block;padding:8px 12px">5GCCP215</label></div></li>
  <li><div><label class="mdc-tree-node__label"
      style="display:block;padding:8px 12px">5GCCP116</label></div></li>
</ul>
</body></html>'''

FORM_PAGE = '''<!doctype html><html><head><meta charset="utf-8"></head><body style="margin:0">
<label id="agree-label" for="agree" style="display:block;padding:12px;width:200px">同意协议</label>
<input id="agree" type="checkbox">
</body></html>'''

PAGES = {'/tree': TREE_PAGE, '/form': FORM_PAGE}


class _Handler(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        body = PAGES.get(self.path.split('?')[0], TREE_PAGE).encode('utf-8')
        self.send_response(200)
        self.send_header('Content-Type', 'text/html; charset=utf-8')
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


def _in_thread(session, fn, timeout=20):
    done = threading.Event()
    box = {}

    def task():
        try:
            box['value'] = fn()
        except Exception as exc:  # noqa: BLE001 - 交回测试线程再抛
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


def _idle_scenario(session, page):
    session._test_page = page


class _Base(unittest.TestCase):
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

    def _start(self, path):
        return RecordingSession.start_new(
            self.base + path, headless=True, ask_daemon=False, driver=_idle_scenario)

    def _click(self, session, page, selector, hold=0.3):
        box = _in_thread(session, lambda: page.locator(selector).bounding_box())
        x = box['x'] + box['width'] / 2
        y = box['y'] + box['height'] / 2
        _in_thread(session, lambda: page.mouse.move(x, y))
        _in_thread(session, lambda: page.mouse.down())
        time.sleep(hold)
        _in_thread(session, lambda: page.mouse.up())


class LabelClickTest(_Base):
    def test_tree_label_click_is_recorded(self):
        """树节点 label（没有关联表单控件）点击后要落成一步点击。"""
        session = self._start('/tree')
        page = session._test_page
        self._click(session, page, 'label.mdc-tree-node__label:has-text("5GCCP215")')

        self.assertTrue(_wait_for(
            lambda: any(s['type'] == 'click' for s in session.snapshot()['steps'])),
            '树节点 label 点击没有落库')
        step = next(s for s in session.snapshot()['steps'] if s['type'] == 'click')
        snap = step['target']['snap']
        self.assertEqual(snap['tag'], 'label')
        self.assertEqual(snap['text'], '5GCCP215')
        self.assertIsNone(snap['label'], 'label 不该把自己当成 label 文本')
        self.assertFalse(snap['label_control'])
        # 不能生成只匹配表单控件的 get_by_label 候选。
        self.assertNotIn('get_by_label', step['target']['primary']['desc'])
        self.assertIn('5GCCP215', step['target']['primary']['desc'])

    def test_form_label_click_is_still_dropped(self):
        """关联 checkbox 的 label：label 本身不记，记的是被它触发的 checkbox 点击。"""
        session = self._start('/form')
        page = session._test_page
        self._click(session, page, '#agree-label')

        self.assertTrue(_wait_for(
            lambda: any(s['type'] == 'click' for s in session.snapshot()['steps'])),
            '点 label 没有触发 checkbox 的点击步骤')
        steps = [s for s in session.snapshot()['steps'] if s['type'] == 'click']
        tags = [s['target']['snap']['tag'] for s in steps]
        self.assertNotIn('label', tags, '关联表单控件的 label 点击应该被丢掉：%s' % tags)
        self.assertEqual(tags, ['input'])
        self.assertEqual(steps[0]['target']['snap'].get('type'), 'checkbox')


if __name__ == '__main__':
    unittest.main()
