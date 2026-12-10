"""就地回放：在录制线程里跑步骤，失败停在原地。

这里不起浏览器，把 `replay._run_step` 替身掉，只验状态机：
失败是否记在**正确的步骤**上（动作展开后要回指 call 的编号）、
续录锚点是否落到失败步、暂停是否被强制打开。

真跑一遍的画面由手工验证覆盖——状态机对错不需要浏览器也能证明。
"""
import queue
import threading
import time
import unittest
from unittest import mock

from app.services.recording import replay as replay_mod
from app.services.recording.session import RecordingError, RecordingSession


class FakePage:
    def wait_for_timeout(self, ms):
        pass

    def reload(self, **kwargs):
        pass


class FakeContext:
    def __init__(self):
        self.pages = [FakePage()]


def _step(no, type_='click', **extra):
    item = {'no': no, 'type': type_, 'target': {'alias': '元素%d' % no}}
    item.update(extra)
    return item


def _session(steps):
    s = RecordingSession.__new__(RecordingSession)
    s._lock = threading.RLock()
    s._steps = steps
    s._actions = {}
    s._paused = False
    s._insert_after = None
    s._replay = None
    s._commands = queue.Queue()
    s._deferred = []
    s._context = FakeContext()
    s.status = 'recording'
    s.framework = 'playwright-ts'
    s.workspace = None
    s._last_activity = time.time()
    # 面板默认展开；摆窗口要 win32，状态机测试里换成记录调用就够。
    s._panel_hidden = False
    s._replay_panel_auto = False
    s._set_panel_mode_now = lambda hidden: {'panel_hidden': hidden}
    # 真的 _set_paused 会去 page.evaluate 开关注入脚本，这里只看标志位。
    s._set_paused = lambda on: setattr(s, '_paused', bool(on))
    # 接口层回给前端的是完整快照；状态机测试只关心 replay 那一块。
    s.snapshot = lambda: {'replay': s.replay_snapshot()}
    return s


class ReplayHereTest(unittest.TestCase):
    def test_runs_to_done(self):
        s = _session([_step(1), _step(2)])
        with mock.patch.object(replay_mod, '_run_step', return_value=(None, None)):
            s._start_replay_now()
            s._replay_tick()
            s._replay_tick()
        snap = s.replay_snapshot()
        self.assertEqual(snap['status'], 'done')
        self.assertEqual(snap['done'], 2)
        self.assertFalse(snap['running'])
        # 回放期间必须停收步骤，否则系统自己的点击会被录成新步骤
        self.assertTrue(s._paused)

    def test_panel_collapses_during_replay_and_restores(self):
        """并排时页面只剩半屏，会掉进响应式断点把断言带偏：回放期间要收起来。"""
        s = _session([_step(1)])
        calls = []
        s._set_panel_mode_now = lambda hidden: calls.append(hidden) or {'panel_hidden': hidden}
        with mock.patch.object(replay_mod, '_run_step', return_value=(None, None)):
            s._start_replay_now()
            self.assertEqual(calls, [True])
            s._replay_tick()
        self.assertEqual(calls, [True, False])

    def test_panel_restores_on_failure(self):
        """失败时用户要看原因、要改定位，面板必须回来。"""
        s = _session([_step(1)])
        calls = []
        s._set_panel_mode_now = lambda hidden: calls.append(hidden) or {'panel_hidden': hidden}
        with mock.patch.object(replay_mod, '_run_step', side_effect=RuntimeError('挂了')):
            s._start_replay_now()
            s._replay_tick()
        self.assertEqual(calls, [True, False])
        self.assertEqual(s.replay_snapshot()['status'], 'failed')

    def test_panel_already_hidden_is_left_alone(self):
        """开始前就是收着的，那是用户自己的选择，结束后不该被我们撑开。"""
        s = _session([_step(1)])
        s._panel_hidden = True
        calls = []
        s._set_panel_mode_now = lambda hidden: calls.append(hidden) or {'panel_hidden': hidden}
        with mock.patch.object(replay_mod, '_run_step', return_value=(None, None)):
            s._start_replay_now()
            s._replay_tick()
        self.assertEqual(calls, [])

    def test_failure_stays_on_step(self):
        s = _session([_step(1), _step(2), _step(3)])

        def fake(step, page, framework=None, **kw):
            if step['no'] == 2:
                raise RuntimeError('元素不可见')
            return None, None

        with mock.patch.object(replay_mod, '_run_step', side_effect=fake):
            s._start_replay_now()
            s._replay_tick()
            s._replay_tick()

        snap = s.replay_snapshot()
        self.assertEqual(snap['status'], 'failed')
        self.assertEqual(snap['failed_no'], 2)
        self.assertIn('元素不可见', snap['error'])
        # 失败原因落在步骤上，切走再回来还能看到
        self.assertEqual(s._steps[1]['replay_error']['message'], '元素不可见')
        # 失败不再自动接管锚点：失败步只是跑到了哪儿，不是用户选的续录位置。
        # 要接着录，界面红卡上有一个显式的「从这里继续录制」。
        self.assertIsNone(s._insert_after)
        # 停下之后不再往下跑
        with mock.patch.object(replay_mod, '_run_step', return_value=(None, None)) as m:
            s._replay_tick()
            m.assert_not_called()

    def test_resume_from_no(self):
        s = _session([_step(1), _step(2), _step(3)])
        ran = []

        def fake(step, page, framework=None, **kw):
            ran.append(step['no'])
            return None, None

        with mock.patch.object(replay_mod, '_run_step', side_effect=fake):
            s._start_replay_now(from_no=2)
            s._replay_tick()

        self.assertEqual(ran, [2])
        self.assertEqual(s.replay_snapshot()['from_no'], 2)

    def test_unknown_from_no_raises(self):
        """起点编号不存在时必须报错，不能静默从第 1 步跑。

        静默回退是最坏的结果：界面说「从第 30 步开始」，实际跑的是第 1 步，
        用户会以为改的那一处没生效，白等一整轮。
        """
        s = _session([_step(1), _step(2)])
        with mock.patch.object(replay_mod, '_run_step', return_value=(None, None)) as m:
            with self.assertRaises(RecordingError) as ctx:
                s._start_replay_now(from_no=99)
            m.assert_not_called()
        self.assertIn('第 99 步', str(ctx.exception))
        self.assertIsNone(s._replay)

    def test_call_expanded_still_reports_origin_no(self):
        s = _session([_step(1), _step(2, 'call', action='a1'), _step(3)])
        s._actions = {'a1': {'id': 'a1', 'name': '登录', 'steps': [
            {'type': 'fill', 'target': {'alias': 'user'}},
            {'type': 'click', 'target': {'alias': 'ok'}},
        ]}}

        def fake(step, page, framework=None, **kw):
            if (step.get('target') or {}).get('alias') == 'ok':
                raise RuntimeError('按钮不在')
            return None, None

        with mock.patch.object(replay_mod, '_run_step', side_effect=fake):
            s._start_replay_now()
            s._replay_tick()
            s._replay_tick()
            s._replay_tick()

        snap = s.replay_snapshot()
        # 子步骤失败要记到那次 call 上，而不是展开后的 3
        self.assertEqual(snap['failed_no'], 2)
        # 失败挂在 call 上，但要说清是动作内部第几步：只说「第 2 步」找不到现场。
        self.assertEqual(s._steps[1]['replay_error']['message'],
                         '动作「登录」第 2/2 步 · 按钮不在')
        # 展开用的是副本，会话里的编号不能被重排
        self.assertEqual([x['no'] for x in s._steps], [1, 2, 3])

    def test_stop_between_steps(self):
        s = _session([_step(1), _step(2)])
        with mock.patch.object(replay_mod, '_run_step', return_value=(None, None)):
            s._start_replay_now()
            s._replay_tick()
        s._stop_replay_now()
        self.assertEqual(s.replay_snapshot()['status'], 'stopped')
        self.assertFalse(s.replay_snapshot()['running'])

    def test_snapshot_is_none_before_first_run(self):
        s = _session([_step(1)])
        self.assertIsNone(s.replay_snapshot())


class StopHookTest(unittest.TestCase):
    """长循环里的停止检查：要真的能提前退出，而且不能被轮询的宽 catch 吞掉。"""

    def test_wait_briefly_exits_immediately(self):
        page = FakePage()
        calls = []

        def stop():
            calls.append(1)
            raise replay_mod.ReplayStopped()

        with self.assertRaises(replay_mod.ReplayStopped):
            replay_mod._wait_briefly(page, 5000, stop)
        # 第一次检查就退出，没有把 5 秒睡满
        self.assertEqual(len(calls), 1)

    def test_poll_reload_does_not_swallow_stop(self):
        page = FakePage()
        calls = {'n': 0}

        def stop():
            calls['n'] += 1
            if calls['n'] >= 2:
                raise replay_mod.ReplayStopped()

        intent = {'type': 'visible', 'reload': True, 'timeout': 30, 'interval': 1}
        # 每轮判断都失败，第二轮的停止检查必须冒泡，而不是被当成「还没好」继续转
        with mock.patch.object(replay_mod, '_assert_once', side_effect=Exception('还没好')):
            with self.assertRaises(replay_mod.ReplayStopped):
                replay_mod._poll_with_reload(intent, None, page, 'playwright-ts', None, stop)
        self.assertGreaterEqual(calls['n'], 2)



class FastCommandTest(unittest.TestCase):
    """回放卡在一整步里的时候，「收起面板 / 停止回放」不能排到这一步后面。

    实测事故：滑块那一步在等模型（当时超时 180 秒），用户点面板上的「›」收起，
    整整三分钟没反应——命令在队列里，而队列要等这一步跑完才轮得到。
    """

    def _session(self):
        s = _session([_step(1)])
        s._panel_hidden = False
        s._set_panel_mode_now = lambda hidden: {'panel_hidden': bool(hidden)}
        return s

    def test_panel_command_is_answered_inside_a_step(self):
        s = self._session()
        reply = queue.Queue(maxsize=1)
        s._commands.put(('panel_mode', {'mode': True}, reply))
        s._serve_ui_commands()
        ok, value = reply.get_nowait()
        self.assertTrue(ok)
        self.assertTrue(value['panel_hidden'])

    def test_other_commands_are_deferred_in_order(self):
        """加步骤 / 拾取这类不能插队：在一段同步操作中间改列表，编号和落点都会错。"""
        s = self._session()
        first, second = queue.Queue(maxsize=1), queue.Queue(maxsize=1)
        s._commands.put(('slider', {'config': {}, 'after_no': None}, first))
        s._commands.put(('set_pause', {'on': True}, second))
        s._serve_ui_commands()
        self.assertTrue(first.empty())
        self.assertEqual([name for name, _, _ in s._deferred], ['slider', 'set_pause'])
        # 这一步结束后按原顺序处理：_drain_commands 先吃 deferred
        s._drain_commands()
        self.assertFalse(second.empty())
        self.assertEqual(s._deferred, [])

    def test_no_command_is_noop(self):
        s = self._session()
        s._serve_ui_commands()
        self.assertEqual(s._deferred, [])


class SiteResetTest(unittest.TestCase):
    """全量回放前清登录态：录的时候浏览器是干净的，回放不能带着上次的 cookie。

    真实事故：一条流程「goto 登录页 → 填用户名 → 点登录」，即时回放时 goto 被 SSO
    直接 302 到首页，下一步在首页上找不到用户名输入框，报出来像定位坏了。
    """

    def test_full_replay_resets_site_state(self):
        s = _session([_step(1), _step(2)])
        s._reset_site_state = lambda steps: ['https://a.example']
        with mock.patch.object(replay_mod, '_run_step', return_value=(None, None)):
            s._start_replay_now()
        self.assertEqual(s.replay_snapshot()['reset'], ['https://a.example'])

    def test_replay_from_a_middle_step_keeps_the_login(self):
        """从第 N 步续跑验的就是「登录之后那一步」，清了反而跑不了。"""
        s = _session([_step(1), _step(2)])
        s._reset_site_state = lambda steps: ['should-not-clear']
        with mock.patch.object(replay_mod, '_run_step', return_value=(None, None)):
            s._start_replay_now(from_no=2)
        self.assertEqual(s.replay_snapshot()['reset'], [])

    def test_reset_failure_does_not_block_replay(self):
        """清不干净也得照跑：回放的价值在步骤本身，不在环境准备。"""
        s = _session([_step(1)])
        s._reset_site_state = mock.Mock(side_effect=RuntimeError('CDP 挂了'))
        with mock.patch.object(replay_mod, '_run_step', return_value=None):
            # _start_replay_now 内部不吞异常的话这里会炸；异常必须挡住
            try:
                s._start_replay_now()
            except RuntimeError:
                self.fail('清站点数据失败不该让回放起不来')

    def test_origins_cover_every_goto_and_open_page(self):
        s = _session([
            _step(1, 'goto', url='https://a.example:20027/x/index.html#/DeviceStatus'),
            _step(2, 'goto', url='https://a.example/#/login'),
            _step(3, 'goto', url='https://a.example:20027/y'),      # 同 origin，去重
            _step(4, 'goto', url='file:///d/tmp/x.html'),           # 非 http，丢掉
        ])
        s.base_url = 'https://a.example'
        s._context = _FakeContext(['https://b.example/login'])
        self.assertEqual(
            s._replay_reset_origins(s._steps),
            ['https://a.example:20027', 'https://a.example', 'https://b.example'])

    def test_clears_each_origin_through_cdp(self):
        ctx = _FakeContext(['https://a.example/login'])
        s = _session([_step(1, 'goto', url='https://a.example/login'),
                      _step(2, 'goto', url='https://a.example:20027/x')])
        s._context = ctx
        origins = s._reset_site_state(s._steps)
        self.assertEqual(origins, ['https://a.example', 'https://a.example:20027'])
        self.assertEqual([p['origin'] for _, p in ctx.cdp.sent], origins)
        self.assertTrue(all(p['storageTypes'] == 'all' for _, p in ctx.cdp.sent))
        self.assertEqual(ctx.cookies_cleared, 1)
        # CDP 一把清干净了就不必再逐页 evaluate（那一步在跳转中的页面上可能卡住）
        self.assertEqual(ctx.pages[0].evals, [])

    def test_falls_back_when_cdp_is_unavailable(self):
        ctx = _FakeContext(['https://a.example/login'], cdp_ok=False)
        s = _session([_step(1, 'goto', url='https://a.example/login')])
        s._context = ctx
        origins = s._reset_site_state(s._steps)
        self.assertEqual(origins, ['https://a.example'])
        self.assertEqual(ctx.cookies_cleared, 1)
        self.assertEqual(len(ctx.pages[0].evals), 1)
        self.assertIn('localStorage.clear', ctx.pages[0].evals[0])

    def test_no_context_means_nothing_to_clear(self):
        s = _session([_step(1, 'goto', url='https://a.example/login')])
        s._context = None
        self.assertEqual(s._reset_site_state(s._steps), [])


class _FakeCdp:
    def __init__(self):
        self.sent = []

    def send(self, method, params):
        self.sent.append((method, dict(params or {})))


class _FakeReplayPage:
    def __init__(self, url):
        self.url = url
        self.evals = []

    def evaluate(self, script):
        self.evals.append(script)


class _FakeContext:
    def __init__(self, urls, cdp_ok=True):
        self.pages = [_FakeReplayPage(u) for u in urls]
        self.cdp = _FakeCdp()
        self.cdp_ok = cdp_ok
        self.cookies_cleared = 0

    def new_cdp_session(self, page):
        if not self.cdp_ok:
            raise RuntimeError('没有 CDP')
        return self.cdp

    def clear_cookies(self):
        self.cookies_cleared += 1


if __name__ == '__main__':
    unittest.main()
