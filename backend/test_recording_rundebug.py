"""调试执行（跑生成物）的测试：源码行号解析 + 真跑一遍 robot 验证暂停与单步。

和 `test_recording_verify.py` 的区别：那边测「录制 IR 的预演」，这边测「生成脚本的执行」。
共同点是都要真的起进程，所以慢一点是正常的。
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from app.services.recording import rundebug  # noqa: E402

ROBOT_CASE = """*** Settings ***
Library    String

*** Test Cases ***
调试目标用例
    Log    第一步
    ${x}=    Set Variable    27
    Log    第二步 ${x}
    Sleep    200ms
    Fail    第三步故意失败
    Log    不该执行到这里

另一个用例
    Log    不该被选中
"""


def _robot_python():
    """找一个装了 robot 的解释器。找不到就跳过端到端用例，而不是让整套测试挂掉。"""
    candidates = [os.environ.get('AUTOCASE_TEST_RF_PYTHON')]
    candidates.append(str(Path(sys.executable)))
    for name in ('python', 'python3'):
        found = shutil.which(name)
        if found:
            candidates.append(found)
    for extra in (
        r'D:\autoproject\ums_auto - 副本\autotest\venv\Scripts\python.exe',
        r'D:\autoproject\Auto_case\.venv\Scripts\python.exe',
    ):
        candidates.append(extra)
    seen = set()
    for python in candidates:
        if not python or python in seen or not Path(python).is_file():
            continue
        seen.add(python)
        try:
            probe = subprocess.run([python, '-c', 'import robot; print(robot.version.VERSION)'],
                                   capture_output=True, text=True, timeout=25)
        except (OSError, subprocess.SubprocessError):
            continue
        if probe.returncode == 0 and probe.stdout.strip():
            return python
    return None


RF_PYTHON = _robot_python()


class ParseRobotStepsTest(unittest.TestCase):
    """源码解析：行号是整个「右边高亮第几行」的地基，算错一步全部错位。"""

    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(prefix='rd-parse-'))
        self.addCleanup(shutil.rmtree, self.dir, True)

    def _write(self, text, name='case.robot'):
        path = self.dir / name
        path.write_text(text, encoding='utf-8')
        return path

    def test_steps_and_linenos(self):
        path = self._write(ROBOT_CASE)
        steps, matched = rundebug.parse_robot_steps(path, '调试目标用例')
        self.assertTrue(matched)
        # 只有第一段用例的 6 步，`另一个用例` 不能被算进来。
        self.assertEqual(len(steps), 6)
        # 行号是文件里的真实行号：第 6 行是第一句 Log。
        self.assertEqual([item['lineno'] for item in steps], [6, 7, 8, 9, 10, 11])
        self.assertEqual(steps[0]['name'], 'Log')
        self.assertEqual(steps[4]['name'], 'Fail')

    def test_assignment_prefix_stripped(self):
        """`${x}=    Set Variable` 的第一个单元格是赋值目标，不是关键字名。"""
        path = self._write(ROBOT_CASE)
        steps, _ = rundebug.parse_robot_steps(path, '调试目标用例')
        self.assertEqual(steps[1]['name'], 'Set Variable')
        self.assertIn('${x}=', steps[1]['text'])

    def test_settings_and_comments_skipped(self):
        path = self._write(
            '*** Test Cases ***\n'
            '用例\n'
            '    [Documentation]    说明不是步骤\n'
            '    [Tags]    smoke\n'
            '    # 注释也不算\n'
            '    Log    真步骤\n'
            '    ...    续行属于上一步\n'
            '    Log    第二步\n'
        )
        steps, _ = rundebug.parse_robot_steps(path, '用例')
        self.assertEqual([item['name'] for item in steps], ['Log', 'Log'])
        self.assertEqual([item['lineno'] for item in steps], [6, 8])

    def test_picks_named_case(self):
        path = self._write(ROBOT_CASE)
        steps, matched = rundebug.parse_robot_steps(path, '另一个用例')
        self.assertTrue(matched)
        self.assertEqual(len(steps), 1)
        self.assertEqual(steps[0]['text'], 'Log    不该被选中')

    def test_unknown_case_falls_back_to_first(self):
        """用例名对不上（改名、空格差异）时退回第一个用例，至少能显示代码。"""
        path = self._write(ROBOT_CASE)
        steps, matched = rundebug.parse_robot_steps(path, '不存在的用例')
        self.assertFalse(matched)
        self.assertEqual(steps[0]['name'], 'Log')
        self.assertEqual(len(steps), 6)

    def test_missing_section_raises(self):
        path = self._write('*** Settings ***\nLibrary    String\n')
        with self.assertRaises(rundebug.DebugError):
            rundebug.parse_robot_steps(path, '用例')

    def test_steps_numbering_is_sequential(self):
        path = self._write(ROBOT_CASE)
        steps, _ = rundebug.parse_robot_steps(path, '调试目标用例')
        self.assertEqual([item['no'] for item in steps], list(range(1, 7)))


class FileProtocolTest(unittest.TestCase):
    """control / state 两个文件的初始状态：listener 靠 rev 变化决定放不放行。"""

    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(prefix='rd-proto-'))
        self.addCleanup(shutil.rmtree, self.dir, True)
        (self.dir / 'case.robot').write_text(ROBOT_CASE, encoding='utf-8')

    def _dbg(self):
        return rundebug.DebugRun('t1', self.dir, {'file': 'case.robot', 'title': '调试目标用例'},
                                 self.dir / 'run')

    def test_prepare_writes_pause_state(self):
        dbg = self._dbg().prepare(mode='pause')
        control = json.loads((dbg.dir / 'control.json').read_text(encoding='utf-8'))
        self.assertEqual(control['mode'], 'pause')
        # rev 从 1 起：listener 的已读版本是 0，第一条命令必须是「变大」才生效。
        self.assertEqual(control['rev'], 1)
        state = json.loads((dbg.dir / 'state.json').read_text(encoding='utf-8'))
        self.assertEqual(state['total'], 6)
        self.assertTrue(all(item['status'] == 'pending' for item in state['steps']))

    def test_control_bumps_rev(self):
        dbg = self._dbg().prepare(mode='pause')
        dbg.control('step')
        control = json.loads((dbg.dir / 'control.json').read_text(encoding='utf-8'))
        self.assertEqual(control['mode'], 'step')
        self.assertEqual(control['rev'], 2)
        dbg.control('continue')
        control = json.loads((dbg.dir / 'control.json').read_text(encoding='utf-8'))
        self.assertEqual(control['mode'], 'run')
        self.assertEqual(control['rev'], 3)

    def test_unknown_action_rejected(self):
        dbg = self._dbg().prepare(mode='pause')
        with self.assertRaises(rundebug.DebugError):
            dbg.control('跳到底')

    def test_state_reports_drift(self):
        """listener 报的关键字名和源码对不上时要标出来，不能装作行号是对的。"""
        dbg = self._dbg().prepare(mode='pause')
        raw = json.loads((dbg.dir / 'state.json').read_text(encoding='utf-8'))
        raw['steps'][0]['actual'] = 'Click Element'
        (dbg.dir / 'state.json').write_text(json.dumps(raw, ensure_ascii=False), encoding='utf-8')
        self.assertEqual(dbg.state()['drift'], [1])

    def test_state_readable_after_registry_drop(self):
        """跑完注销后仍要能读：前端最后一轮轮询拿到的是终态，回 404 会让人以为记录丢了。"""
        dbg = self._dbg().prepare(mode='pause')
        rundebug.drop('t1')
        self.assertIsNone(rundebug.current('t1'))
        again = rundebug.DebugRun('t1', None, {}, dbg.dir.parent)
        state = again.state()
        self.assertEqual(state['total'], 6)
        self.assertEqual(len(state['steps']), 6)

    def test_set_breaks_writes_without_bumping_rev(self):
        """加断点不能动 rev：rev 是「放行」的计数器，加个断点把暂停中的执行放跑就错了。"""
        dbg = self._dbg().prepare(mode='pause')
        before = json.loads((dbg.dir / 'control.json').read_text(encoding='utf-8'))
        dbg.set_breaks([3, 5])
        after = json.loads((dbg.dir / 'control.json').read_text(encoding='utf-8'))
        self.assertEqual(after['breaks'], [3, 5])
        self.assertEqual(after['rev'], before['rev'])
        self.assertEqual(after['mode'], 'pause')
        self.assertEqual(dbg.state()['breaks'], [3, 5])

    def test_set_breaks_ignores_bad_values(self):
        dbg = self._dbg().prepare(mode='pause')
        dbg.set_breaks(['2', 0, -1, None, 'abc', 4])
        self.assertEqual(dbg.state()['breaks'], [2, 4])


@unittest.skipUnless(RF_PYTHON, '没有可用的 robot 解释器，跳过真跑用例')
class LiveRunTest(unittest.TestCase):
    """真起 robot 子进程：验证「启动即暂停 / 单步 / 失败停住」这三件核心行为。"""

    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(prefix='rd-live-'))
        self.addCleanup(shutil.rmtree, self.dir, True)
        (self.dir / 'case.robot').write_text(ROBOT_CASE, encoding='utf-8')
        self.dbg = rundebug.DebugRun('t-live', self.dir,
                                     {'file': 'case.robot', 'title': '调试目标用例'},
                                     self.dir / 'run').prepare(mode='pause')
        env = dict(os.environ)
        env.update(self.dbg.env())
        self.proc = subprocess.Popen(
            [RF_PYTHON, '-m', 'robot', '--listener', self.dbg.listener_path(),
             '--outputdir', str(self.dir / 'out'), '--output', 'output.xml',
             '--log', 'NONE', '--report', 'NONE',
             '--test', '调试目标用例', str(self.dir / 'case.robot')],
            env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.addCleanup(self._kill)

    def _kill(self):
        if self.proc.poll() is None:
            self.proc.kill()
            self.proc.wait(10)

    def _wait(self, predicate, timeout=20):
        deadline = time.monotonic() + timeout
        last = None
        while time.monotonic() < deadline:
            last = self.dbg.state()
            if predicate(last):
                return last
            time.sleep(0.15)
        self.fail('等待超时，最后状态：%s' % json.dumps(
            {'status': last['status'], 'current': last['current']}, ensure_ascii=False))

    def _done(self, state):
        return sum(1 for item in state['steps'] if item['status'] == 'ok')

    def test_pauses_before_first_step(self):
        state = self._wait(lambda s: s['status'] == 'paused')
        self.assertEqual(self._done(state), 0)
        self.assertEqual(state['current'], 1)

    def test_step_advances_exactly_one(self):
        self._wait(lambda s: s['status'] == 'paused')
        self.dbg.control('step')
        state = self._wait(lambda s: s['status'] == 'paused' and self._done(s) == 1)
        self.assertEqual(state['steps'][0]['status'], 'ok')
        # 第 2 步不该被执行。
        self.assertEqual(state['steps'][1]['status'], 'pending')

        self.dbg.control('step')
        state = self._wait(lambda s: s['status'] == 'paused' and self._done(s) == 2)
        self.assertEqual(state['steps'][1]['status'], 'ok')

    def test_step_ms_excludes_gate_wait(self):
        """闸门里等的那几秒不能算进步骤耗时，否则瞬间完成的 Log 会显示好几千毫秒。"""
        self._wait(lambda s: s['status'] == 'paused')
        time.sleep(1.2)
        self.dbg.control('step')
        state = self._wait(lambda s: s['status'] == 'paused' and self._done(s) == 1)
        self.assertIsNotNone(state['steps'][0]['ms'])
        self.assertLess(state['steps'][0]['ms'], 600,
                        '等待时间被算进了步骤耗时：%s' % state['steps'][0]['ms'])

    def test_failure_holds_browser_open(self):
        self._wait(lambda s: s['status'] == 'paused')
        self.dbg.control('continue')
        state = self._wait(lambda s: s['status'] == 'failed')
        self.assertEqual(state['current'], 5)
        self.assertIn('第三步故意失败', state['error'])
        # 标记浏览器还开着：这是这个功能最主要的用途。
        self.assertEqual(state['browser'], 'open')
        # 用例没结束，robot 进程必须还活着——它一死浏览器就没了。
        self.assertIsNone(self.proc.poll(), '失败后 robot 进程退出了，窗口保不住')
        # 失败之后的那一步不能被执行。
        self.assertEqual(state['steps'][5]['status'], 'pending')

    def test_continue_after_failure_finishes(self):
        self._wait(lambda s: s['status'] == 'paused')
        self.dbg.control('continue')
        self._wait(lambda s: s['status'] == 'failed')
        self.dbg.control('continue')
        state = self._wait(lambda s: s['status'] in ('done', 'stopped'))
        self.assertEqual(state['status'], 'done')
        self.assertIsNotNone(self.proc.wait(20))

    def test_breakpoint_stops_before_that_step(self):
        """自动执行到断点要停下，而且停在这一步**之前**——此时它还没执行。"""
        self._wait(lambda s: s['status'] == 'paused')
        self.dbg.set_breaks([3])
        self.dbg.control('continue')
        state = self._wait(lambda s: s['status'] == 'breakpoint')
        self.assertEqual(state['current'], 3)
        # 前两步跑完，第三步还没动。
        self.assertEqual(self._done(state), 2)
        self.assertEqual(state['steps'][2]['status'], 'pending')

    def test_breakpoint_hits_only_once(self):
        """再点继续要能走过去，不能原地反复停——否则「继续」就失效了。"""
        self._wait(lambda s: s['status'] == 'paused')
        self.dbg.set_breaks([3])
        self.dbg.control('continue')
        self._wait(lambda s: s['status'] == 'breakpoint')
        self.dbg.control('continue')
        # 越过第三步后一路跑到第五步失败，中间不该再停一次。
        state = self._wait(lambda s: s['status'] == 'failed')
        self.assertEqual(state['current'], 5)
        self.assertEqual(state['steps'][2]['status'], 'ok')

    def test_breakpoint_added_while_paused_takes_effect(self):
        """断点不能只在启动时读一次：用户跑到第 40 步才想起来在第 50 步停，也得管用。"""
        self._wait(lambda s: s['status'] == 'paused')
        # 先跑起来，再改成「停在第 3 步」——如果我把它缓存了，这次改动就丢了。
        self.dbg.control('continue')
        self.dbg.set_breaks([3])
        state = self._wait(lambda s: s['status'] in ('breakpoint', 'failed'))
        self.assertEqual(state['status'], 'breakpoint',
                         '运行中设的断点没生效：listener 把 breaks 缓存住了')


if __name__ == '__main__':
    unittest.main()
