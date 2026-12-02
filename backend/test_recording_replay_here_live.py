"""就地回放的真跑验证：真浏览器、真录制，跑完不关窗口。

纯状态机（失败记在哪一步、锚点、暂停）在 test_recording_replay_here.py 里用替身验过了。
这里只回答一个问题：**在真的录制会话里，回放是不是真能把录到的步骤重演一遍**。

失败分支不在这里跑：让它真失败一次要点一条不存在的定位，而 `click()` 的默认超时是 30s，
测试会卡住半分钟换一个「必然失败」的结论——那条路径由状态机测试覆盖更划算。
"""
import copy
import http.server
import threading
import time
import unittest

from app.services.recording.session import RecordingSession

PAGE = '''<!doctype html><html><head><meta charset="utf-8"></head><body style="margin:0">
<button id="a" style="position:absolute;left:40px;top:40px;width:160px;height:50px">第一步</button>
<button id="b" style="position:absolute;left:40px;top:120px;width:160px;height:50px">第二步</button>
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


def _wait_for(check, timeout=25):
    end = time.time() + timeout
    while time.time() < end:
        if check():
            return True
        time.sleep(0.05)
    return check()


def _grab_page(session, page):
    session._test_page = page


def _click(session, page, selector, hold=0.12):
    box = _in_thread(session, lambda: page.locator(selector).bounding_box())
    x = box['x'] + box['width'] / 2
    y = box['y'] + box['height'] / 2
    _in_thread(session, lambda: page.mouse.move(x, y))
    _in_thread(session, lambda: page.mouse.down())
    time.sleep(hold)
    _in_thread(session, lambda: page.mouse.up())


class LiveReplayTest(unittest.TestCase):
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

    def test_replay_in_recording_browser_runs_to_done(self):
        session = RecordingSession.start_new(
            self.base + '/page', headless=True, ask_daemon=False, driver=_grab_page)
        page = session._test_page

        # 录一步真点击：回放要验的是「录到的东西能不能重演」，不是手工造的 IR。
        _click(session, page, '#a')
        self.assertTrue(_wait_for(
            lambda: any(s['type'] == 'click' for s in session.snapshot()['steps'])),
            '点击没有落库')
        total = len(session.snapshot()['steps'])

        session.start_replay(fresh=True)
        self.assertTrue(_wait_for(
            lambda: (session.replay_snapshot() or {}).get('status') in ('done', 'failed')),
            '回放没有结束')

        snap = session.replay_snapshot()
        self.assertEqual(snap['status'], 'done', snap.get('error'))
        self.assertEqual(snap['done'], total)
        # 回放不能把浏览器带走：后面还要在这上面改定位、补步骤
        self.assertTrue(session.snapshot()['browser_open'])
        # 回放期间必须停收步骤，否则系统自己的点击会变成新步骤
        self.assertTrue(session.paused)

    def test_live_failure_keeps_browser_and_clears_after_fix(self):
        session = RecordingSession.start_new(
            self.base + '/page', headless=True, ask_daemon=False, driver=_grab_page)
        page = session._test_page
        # 默认 30s 太长：这条用例要的就是「点不到」，没必要真等半分钟。
        _in_thread(session, lambda: page.set_default_timeout(2000))

        _click(session, page, '#a')
        self.assertTrue(_wait_for(
            lambda: any(s['type'] == 'click' for s in session.snapshot()['steps'])),
            '点击没有落库')
        step = next(s for s in session._steps if s['type'] == 'click')
        good = copy.deepcopy(step['target'])
        bad = {'kind': 'css', 'desc': 'css=#nope', 'count': 1,
               'spec': {'method': 'locator', 'args': ['css=#nope']}}
        step['target']['primary'] = dict(bad)
        step['target']['candidates'] = [dict(bad)]

        session.start_replay(from_no=step['no'])
        self.assertTrue(_wait_for(
            lambda: (session.replay_snapshot() or {}).get('status') in ('done', 'failed')),
            '回放没有结束')
        snap = session.replay_snapshot()
        self.assertEqual(snap['status'], 'failed')
        self.assertEqual(snap['failed_no'], step['no'])
        # 失败现场必须留着：浏览器不关、页面停在原地，否则「就地改」无从谈起
        self.assertTrue(session.snapshot()['browser_open'])
        self.assertTrue(step.get('replay_error'), '失败原因没有记到步骤上')
        self.assertIs(session._insert_after, step, '续录锚点没有落到失败步')

        # 改回正确+定位，从这一步接着跑：要能过，而且红标要自己掉
        step['target'] = good
        session.start_replay(from_no=step['no'])
        self.assertTrue(_wait_for(
            lambda: (session.replay_snapshot() or {}).get('status') in ('done', 'failed')),
            '复验没有结束')
        snap = session.replay_snapshot()
        self.assertEqual(snap['status'], 'done', snap.get('error'))
        self.assertFalse(step.get('replay_error'), '跑通了还留着失败标记')


if __name__ == '__main__':
    unittest.main()
