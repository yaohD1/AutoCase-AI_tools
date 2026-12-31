"""调试执行（跑生成物）的测试：源码行号解析 + 真跑一遍 robot 验证暂停与单步。

和 `test_recording_verify.py` 的区别：那边测「录制 IR 的预演」，这边测「生成脚本的执行」。
共同点是都要真的起进程，所以慢一点是正常的。
"""
import json
import importlib.util
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from app.services.recording import rundebug  # noqa: E402
from app.services.recording import debug_analysis  # noqa: E402
from app.services.recording import runner  # noqa: E402
from app.services.recording import debug_context  # noqa: E402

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

# 关键字体用用例：行号是手数的，测试里按真实行号断言（改这段要跟着改断言）。
KEYWORD_CASE = """*** Test Cases ***
目标用例
    查询终端导入日志    admin

*** Keywords ***
查询终端导入日志
    [Arguments]    ${name}
    Wait Until Element Is Visible    ${搜索框}    5s
    Click Element    ${搜索框}
    Input Text    ${搜索框}    ${name}
    Click Element    ${查询按钮}

导出资产
    ${file}=    Download File    ${导出按钮}
    Sleep    3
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

    def test_into_and_out_are_forwarded(self):
        # 「进入 / 跳出」只改 mode：焦点由 listener 那边按当前帧算，父进程不该猜帧 id。
        dbg = self._dbg().prepare(mode='pause')
        dbg.control('into')
        control = json.loads((dbg.dir / 'control.json').read_text(encoding='utf-8'))
        self.assertEqual(control['mode'], 'into')
        self.assertEqual(control['rev'], 2)
        dbg.control('out')
        control = json.loads((dbg.dir / 'control.json').read_text(encoding='utf-8'))
        self.assertEqual(control['mode'], 'out')
        self.assertEqual(control['rev'], 3)

    def test_state_reports_inside_and_can_into(self):
        # 前端据此点亮「进入」、把徽标换成「已暂停·内部」；缺了这两个字段按钮永远是灰的。
        dbg = self._dbg().prepare(mode='pause')
        raw = json.loads((dbg.dir / 'state.json').read_text(encoding='utf-8'))
        raw.update({'inside': True, 'can_into': True, 'focus': 12})
        (dbg.dir / 'state.json').write_text(json.dumps(raw, ensure_ascii=False), encoding='utf-8')
        state = dbg.state()
        self.assertTrue(state['inside'])
        self.assertTrue(state['can_into'])
        self.assertEqual(12, state['focus'])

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

    def test_file_survives_registry_drop(self):
        """注销后重建的那份 DebugRun 没有 case，路径只能从 state.json 里读回来。

        少了它，/debug 接口回的 file 是空串：界面上代码还在、也能点「编辑」，
        一保存就得到「没有指定文件」——前端拿空路径去 PUT，后端自然拒。
        """
        dbg = self._dbg().prepare(mode='pause')
        rundebug.drop('t1')
        again = rundebug.DebugRun('t1', None, {}, dbg.dir.parent)
        self.assertEqual(again.state()['file'], 'case.robot')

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


class ParseRobotKeywordsTest(unittest.TestCase):
    """关键字体解析：调试时「进到第几行」全靠这张表，行号错一步高亮就偏。"""

    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(prefix='rd-kw-'))
        self.addCleanup(shutil.rmtree, self.dir, True)

    def _write(self, text, name='case.robot'):
        path = self.dir / name
        path.write_text(text, encoding='utf-8')
        return path

    def test_body_and_call_lines(self):
        path = self._write(KEYWORD_CASE)
        defs = rundebug.parse_robot_keywords(path)
        item = defs['查询终端导入日志']
        self.assertEqual(item['lineno'], 6)
        self.assertEqual(item['end'], 11)
        # [Arguments] 是设置项，不是调用；续行也不算。
        self.assertEqual([call['lineno'] for call in item['calls']], [8, 9, 10, 11])
        self.assertEqual(item['calls'][0]['name'], 'Wait Until Element Is Visible')
        # 正文所在的文件必须跟着走：跨文件时前端要拿它去加载源码。
        self.assertEqual(item['file'], 'case.robot')

    def test_assignment_cell_stripped(self):
        path = self._write(KEYWORD_CASE)
        defs = rundebug.parse_robot_keywords(path)
        self.assertEqual(defs['导出资产']['calls'][0]['name'], 'Download File')

    def test_missing_section_is_empty(self):
        """没有 *** Keywords *** 时返回空表，不能抛错——库关键字用例本来就没有。"""
        path = self._write(ROBOT_CASE)
        self.assertEqual(rundebug.parse_robot_keywords(path), {})

    def test_drift_between_step_and_keyword_names_is_visible(self):
        """用例正文调用名和定义名对不上（拼错、改名）时，那张表里就没有它。"""
        path = self._write(KEYWORD_CASE)
        defs = rundebug.parse_robot_keywords(path)
        self.assertNotIn('queryterminal', defs)


CROSS_CASE = """*** Settings ***
Resource    ../pages/order.resource
Resource    ${CURDIR}/local.resource

*** Test Cases ***
下单
    提交订单
"""

ORDER_RESOURCE = """*** Settings ***
Resource    common.resource

*** Keywords ***
提交订单
    [Arguments]    ${id}
    点击下单
    Sleep    1
"""

COMMON_RESOURCE = """*** Keywords ***
点击下单
    Click Element    id=submit
"""

LOCAL_RESOURCE = """*** Keywords ***
本地关键字
    Log    本地
"""


class CrossFileKeywordTest(unittest.TestCase):
    """跨文件关键字索引。

    人工写的用例正文几乎不放在自己文件里：`*** Keywords ***` 是空的，实现全在
    `Resource` 指向的页面对象层。只解析本文件的话索引为空，调试下半栏永远不出现，
    用户会以为功能坏了——所以这条链必须展开，并且带上是哪个文件。
    """

    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(prefix='rd-xkw-'))
        self.addCleanup(shutil.rmtree, self.dir, True)

    def _write(self, rel, text):
        path = self.dir / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding='utf-8')
        return path

    def test_resource_chain_is_followed(self):
        self._write('cases/case.robot', CROSS_CASE)
        self._write('pages/order.resource', ORDER_RESOURCE)
        self._write('pages/common.resource', COMMON_RESOURCE)
        self._write('cases/local.resource', LOCAL_RESOURCE)

        defs = rundebug.parse_robot_keywords(self.dir / 'cases/case.robot', root=self.dir)

        self.assertIn('提交订单', defs)
        self.assertIn('点击下单', defs)
        self.assertIn('本地关键字', defs, '${CURDIR} 要按当前文件目录展开')
        body = defs['提交订单']
        self.assertEqual(body['file'], 'pages/order.resource')
        self.assertEqual((body['lineno'], body['end']), (5, 8))
        # 调用行号是各自文件内的行号，不是用例文件里的。
        self.assertEqual([call['lineno'] for call in body['calls']], [7, 8])
        self.assertEqual(defs['点击下单']['file'], 'pages/common.resource')

    def test_case_file_keywords_win(self):
        """用例文件自己定义的同名关键字优先级最高（Robot 先查本 suite）。"""
        self._write('cases/case.robot', CROSS_CASE + """
*** Keywords ***
提交订单
    Log    本文件覆盖
""")
        self._write('pages/order.resource', ORDER_RESOURCE)
        self._write('pages/common.resource', COMMON_RESOURCE)
        self._write('cases/local.resource', LOCAL_RESOURCE)

        defs = rundebug.parse_robot_keywords(self.dir / 'cases/case.robot', root=self.dir)
        self.assertEqual(defs['提交订单']['file'], 'cases/case.robot')

    def test_later_resource_wins(self):
        """同级资源同名时按「后 import 覆盖」——和 Robot 的搜索顺序一致。"""
        self._write('cases/case.robot', '*** Settings ***\n'
                    'Resource    ../pages/a.resource\n\n'
                    '*** Test Cases ***\n用例\n    Log    1\n')
        self._write('pages/a.resource', '*** Settings ***\n'
                    'Resource    b.resource\nResource    c.resource\n')
        self._write('pages/b.resource', '*** Keywords ***\n同名\n    Log    b\n')
        self._write('pages/c.resource', '*** Keywords ***\n同名\n    Log    c\n')

        defs = rundebug.parse_robot_keywords(self.dir / 'cases/case.robot', root=self.dir)
        self.assertEqual(defs['同名']['file'], 'pages/c.resource')

    def test_circular_import_terminates(self):
        self._write('pages/a.resource', '*** Settings ***\nResource    b.resource\n'
                    '*** Keywords ***\n甲\n    Log    1\n')
        self._write('pages/b.resource', '*** Settings ***\nResource    a.resource\n'
                    '*** Keywords ***\n乙\n    Log    1\n')
        self._write('cases/case.robot', '*** Settings ***\n'
                    'Resource    ../pages/a.resource\n\n'
                    '*** Test Cases ***\n用例\n    Log    1\n')

        defs = rundebug.parse_robot_keywords(self.dir / 'cases/case.robot', root=self.dir)
        self.assertEqual(sorted(defs), ['乙', '甲'])

    def test_missing_resource_is_skipped(self):
        """一个坏 import 不该让整次调试起不来：索引少几条，最多是高亮不准。"""
        self._write('cases/case.robot', '*** Settings ***\n'
                    'Resource    ../pages/不存在的文件.resource\n\n'
                    '*** Test Cases ***\n用例\n    Log    1\n')
        self.assertEqual(
            rundebug.parse_robot_keywords(self.dir / 'cases/case.robot', root=self.dir), {})

    def test_variable_path_is_not_guessed(self):
        """路径里有静态求不出的变量时跳过，不猜——猜错了会指向同名的另一个文件。"""
        self._write('cases/case.robot', '*** Settings ***\n'
                    'Resource    ${工作区}/页面对象层/x.resource\n\n'
                    '*** Test Cases ***\n用例\n    Log    1\n')
        self.assertEqual(
            rundebug.parse_robot_keywords(self.dir / 'cases/case.robot', root=self.dir), {})

    def test_gbk_resource_is_decoded(self):
        """老项目的资源文件有 GBK 的：硬按 utf-8 读会把关键字名解成乱码，永远对不上。"""
        path = self.dir / 'pages' / 'gbk.resource'
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes('*** Keywords ***\n中文关键字\n    Log    1\n'.encode('gbk'))
        self._write('cases/case.robot', '*** Settings ***\n'
                    'Resource    ../pages/gbk.resource\n\n'
                    '*** Test Cases ***\n用例\n    Log    1\n')

        defs = rundebug.parse_robot_keywords(self.dir / 'cases/case.robot', root=self.dir)
        self.assertIn('中文关键字', defs)


class AtomicWriteRetryTest(unittest.TestCase):
    """replace 失败必须重试。

    Windows 上目标文件正被读时 `os.replace` 抛 PermissionError（实测：两个读者 +
    3000 次替换失败 2124 次）。一次失败就放手的话，`failed` 这条状态会整条丢掉：
    界面永远停在 running，调试也永远等不到失败态。这里用「前几次必定失败」锁住重试。
    """

    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(prefix='rd-atomic-'))
        self.addCleanup(shutil.rmtree, self.dir, True)

    def _flaky(self, module, failures):
        calls = {'n': 0}
        real = module.os.replace

        def flaky(src, dst):
            calls['n'] += 1
            if calls['n'] <= failures:
                raise PermissionError(13, 'file is being read')
            return real(src, dst)

        orig = module.os.replace
        module.os.replace = flaky
        self.addCleanup(lambda: setattr(module.os, 'replace', orig))
        return calls

    def test_parent_write_retries(self):
        path = self.dir / 'state.json'
        calls = self._flaky(rundebug, 3)
        rundebug._atomic_write(path, {'status': 'failed'})
        self.assertEqual(json.loads(path.read_text(encoding='utf-8'))['status'], 'failed')
        self.assertEqual(calls['n'], 4)

    def test_listener_write_retries(self):
        spec = importlib.util.spec_from_file_location(
            'rf_debug_listener_atomic', Path(rundebug.__file__).with_name('RfDebugListener.py'))
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        path = self.dir / 'state.json'
        calls = self._flaky(module, 2)
        module._atomic_write(str(path), {'status': 'failed'})
        self.assertEqual(json.loads(path.read_text(encoding='utf-8'))['status'], 'failed')
        self.assertEqual(calls['n'], 3)


class ListenerFrameTest(unittest.TestCase):
    """listener 的调用栈上报：不真跑 robot，直接喂回调，验证行号落到哪一行。

    这块最容易错的地方不是「找不到」，而是「找错了还给一个看着精确的行号」，
    所以每一档回落都要单独断言。
    """

    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(prefix='rd-frame-'))
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.path = self.dir / 'case.robot'
        self.path.write_text(KEYWORD_CASE, encoding='utf-8')
        (self.dir / 'keywords.json').write_text(
            json.dumps(rundebug.parse_robot_keywords(self.path), ensure_ascii=False),
            encoding='utf-8')
        (self.dir / 'state.json').write_text(json.dumps({
            'status': 'running', 'index': 0, 'total': 1, 'current': None,
            'steps': [{'no': 1, 'name': '查询终端导入日志', 'lineno': 3,
                       'status': 'pending', 'ms': None, 'error': None}],
            'error': None,
        }, ensure_ascii=False), encoding='utf-8')
        # rev 比 listener 的 seen_rev(0) 大 + mode=run：闸门第一次就读到放行，不会阻塞。
        (self.dir / 'control.json').write_text(
            json.dumps({'mode': 'run', 'rev': 5, 'stop': False, 'breaks': []}),
            encoding='utf-8')
        os.environ['AUTOCASE_DEBUG_DIR'] = str(self.dir)
        self.addCleanup(os.environ.pop, 'AUTOCASE_DEBUG_DIR', None)

        spec = importlib.util.spec_from_file_location(
            'rf_debug_listener_test', Path(rundebug.__file__).with_name('RfDebugListener.py'))
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        self.module = module
        self.listener = module.RfDebugListener()

    def _reload_listener(self):
        """listener 只在 __init__ 读一次 keywords.json，换索引就得换一个实例。"""
        self.listener = self.module.RfDebugListener()
        return self.listener

    def _frame(self):
        with open(self.dir / 'state.json', encoding='utf-8') as fh:
            return json.load(fh).get('frame')

    def test_inner_call_maps_to_keyword_body_line(self):
        self.listener.start_keyword('查询终端导入日志', {'type': 'Keyword'})
        self.listener.start_keyword('Click Element', {'type': 'Keyword'})
        frame = self._frame()
        self.assertEqual(frame['lineno'], 9, '该落在关键字体里的 Click Element 那一行')
        self.assertEqual(frame['kw'], '查询终端导入日志')
        self.assertEqual((frame['kw_start'], frame['kw_end']), (6, 11))
        self.assertEqual(frame['path'], ['查询终端导入日志', 'Click Element'])

    def test_cursor_moves_forward_between_calls(self):
        self.listener.start_keyword('查询终端导入日志', {'type': 'Keyword'})
        self.listener.start_keyword('Click Element', {'type': 'Keyword'})
        self.listener.end_keyword('Click Element', {'type': 'Keyword', 'status': 'PASS'})
        self.listener.start_keyword('Input Text', {'type': 'Keyword'})
        self.assertEqual(self._frame()['lineno'], 10)

    def test_library_keyword_inside_keeps_call_line(self):
        """库关键字内部没有源码：高亮停在「调用它的那一行」，不能瞎猜。"""
        self.listener.start_keyword('查询终端导入日志', {'type': 'Keyword'})
        self.listener.start_keyword('Wait Until Element Is Visible', {'type': 'Keyword'})
        self.assertEqual(self._frame()['lineno'], 8)
        self.listener.start_keyword('Assert Table Row', {'type': 'Keyword'})
        frame = self._frame()
        self.assertEqual(frame['lineno'], 8, '父层是库关键字时沿用父层那一行')
        self.assertEqual(frame['path'][-1], 'Assert Table Row')

    def test_paused_before_step_still_carries_its_body(self):
        """单步停在第一步之前时，下半栏也要有内容。

        闸门是在 `start_keyword` 里、正文还没上报之前停的。不带上的话这块会整片
        消失——而那一刻恰恰是用户最想看的：「这一步要干什么」。
        """
        self.module.MAX_WAIT_SECONDS = 0.15
        (self.dir / 'control.json').write_text(json.dumps({
            'mode': 'pause', 'rev': 9, 'stop': False, 'breaks': [],
        }), encoding='utf-8')
        self.listener.start_keyword('查询终端导入日志', {'type': 'Keyword'})
        state = json.loads((self.dir / 'state.json').read_text(encoding='utf-8'))
        self.assertEqual(state['status'], 'paused')
        frame = state['frame']
        self.assertIsNotNone(frame, '暂停时不能把 frame 清成空')
        self.assertEqual(frame['kw'], '查询终端导入日志')
        self.assertIsNone(frame['lineno'], '用例文件的行号不能拿来高亮资源文件')
        self.assertEqual((frame['kw_start'], frame['kw_end']), (6, 11))

    def test_successful_step_clears_frame(self):
        """一步成功结束要清掉 frame：留着会让界面停在上一行，看着像还没跑完。"""
        self.listener.start_keyword('查询终端导入日志', {'type': 'Keyword'})
        self.listener.start_keyword('Click Element', {'type': 'Keyword'})
        self.listener.end_keyword('Click Element', {'type': 'Keyword', 'status': 'PASS'})
        self.listener.end_keyword('查询终端导入日志',
                                  {'type': 'Keyword', 'status': 'PASS', 'elapsedtime': 120})
        self.assertIsNone(self._frame())

    def test_structure_keyword_does_not_update_frame(self):
        """FOR / IF 只占栈位，不参与高亮——它们不是调用行。"""
        self.listener.start_keyword('查询终端导入日志', {'type': 'Keyword'})
        self.listener.start_keyword('FOR', {'type': 'FOR'})
        self.listener.start_keyword('Click Element', {'type': 'Keyword'})
        self.assertEqual(self._frame()['lineno'], 9, '循环体里的调用仍然要对到真实行')
        self.assertEqual(self._frame()['path'][-1], 'Click Element')

    def test_top_step_exposes_its_own_body(self):
        """停在顶层步骤上时就要能看到这一步的实现，不能等到进了子调用才闪一下。

        人工写的用例正文都在资源文件里，暂停时下半栏空着等于什么都没说。
        """
        self.listener.start_keyword('查询终端导入日志', {'type': 'Keyword'})
        frame = self._frame()
        self.assertEqual(frame['kw'], '查询终端导入日志')
        self.assertEqual((frame['kw_start'], frame['kw_end']), (6, 11))
        self.assertIsNone(frame['lineno'], '还没跑进正文，行号必须留空，不能拿用例文件的行号顶上')

    def test_frame_carries_source_file(self):
        """正文在资源文件里时，frame 必须带 file：前端拿用例文件去切行号会切到别处。"""
        (self.dir / 'keywords.json').write_text(json.dumps({
            '查询终端导入日志': {
                'name': '查询终端导入日志', 'lineno': 6, 'end': 11,
                'file': '页面对象层/查询页面操作.resource',
                'calls': [{'lineno': 8, 'name': 'Click Element'}],
            },
        }, ensure_ascii=False), encoding='utf-8')
        listener = self._reload_listener()
        listener.start_keyword('查询终端导入日志', {'type': 'Keyword'})
        listener.start_keyword('Click Element', {'type': 'Keyword'})
        frame = self._frame()
        self.assertEqual(frame['file'], '页面对象层/查询页面操作.resource')
        self.assertEqual(frame['lineno'], 8)

    def test_setup_keyword_body_is_indexed(self):
        """`Suite Setup` 也要查正文：登录挂掉是最常见的失败，那一步最需要看到行号。"""
        (self.dir / 'keywords.json').write_text(json.dumps({
            '打开浏览器及登录北京网管页面': {
                'name': '打开浏览器及登录北京网管页面', 'lineno': 40, 'end': 52,
                'file': '登录/公共的前置后置.resource', 'calls': [],
            },
        }, ensure_ascii=False), encoding='utf-8')
        listener = self._reload_listener()
        listener.start_keyword('打开浏览器及登录北京网管页面', {'type': 'Setup'})
        frame = self._frame()
        self.assertEqual(frame['kw'], '打开浏览器及登录北京网管页面')
        self.assertEqual(frame['file'], '登录/公共的前置后置.resource')
        self.assertIsNone(frame['lineno'])


class ListenerStageTest(unittest.TestCase):
    """前置/后置失败必须报出来。

    手写脚本常把「打开浏览器并登录」放在 `Suite Setup`：它一挂，robot 直接把用例判
    FAIL，用例体一个关键字都不执行，步骤表全是 pending。只按步骤表收尾就会得出
    「已完成」——用户以为跑通了，实际一行都没跑。这一组用例盯的就是这个假绿灯。
    """

    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(prefix='rd-stage-'))
        self.addCleanup(shutil.rmtree, self.dir, True)
        (self.dir / 'state.json').write_text(json.dumps({
            'status': 'starting', 'index': 0, 'total': 2, 'current': None,
            'steps': [{'no': 1, 'name': '进入服务器管理二级菜单', 'lineno': 6,
                       'status': 'pending', 'ms': None, 'error': None},
                      {'no': 2, 'name': '删除服务器', 'lineno': 7,
                       'status': 'pending', 'ms': None, 'error': None}],
            'error': None,
        }, ensure_ascii=False), encoding='utf-8')
        self._control('pause', 1)
        os.environ['AUTOCASE_DEBUG_DIR'] = str(self.dir)
        self.addCleanup(os.environ.pop, 'AUTOCASE_DEBUG_DIR', None)

        spec = importlib.util.spec_from_file_location(
            'rf_debug_listener_stage', Path(rundebug.__file__).with_name('RfDebugListener.py'))
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        self.listener = module.RfDebugListener()

    def _control(self, mode, rev, stop=False):
        (self.dir / 'control.json').write_text(
            json.dumps({'mode': mode, 'rev': rev, 'stop': stop, 'breaks': []}),
            encoding='utf-8')

    def _state(self):
        with open(self.dir / 'state.json', encoding='utf-8') as fh:
            return json.load(fh)

    def _wait(self, check, timeout=5):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            state = self._state()
            if check(state):
                return state
            time.sleep(0.02)
        self.fail('等不到期望的状态：%s' % self._state())

    def test_setup_does_not_consume_a_step_number(self):
        """前置不在用例正文里，占掉序号会让后面的步骤全部错位。"""
        self.listener.start_keyword('打开浏览器并登录网管2', {'type': 'Setup'})
        self.listener.end_keyword('打开浏览器并登录网管2',
                                  {'type': 'Setup', 'status': 'PASS'})
        self.assertEqual(self.listener.index, 0)
        self.assertEqual(self._state()['steps'][0]['status'], 'pending')

    def test_test_setup_is_labelled_by_scope(self):
        self.listener.start_test('用例', {})
        self.listener.start_keyword('打开页面', {'type': 'Setup'})
        self.assertEqual(self.listener.stage, 'test_setup')
        self.assertEqual(self._state().get('stage'), 'test_setup')

    def test_stage_pass_clears_active_stage(self):
        """后置 PASS 后要清掉 stage，避免继续执行时界面一直挂着 suite_teardown。"""
        self.listener.start_keyword('清理测试数据并关闭浏览器', {'type': 'Teardown'})
        self.assertEqual(self._state().get('stage'), 'suite_teardown')
        self.listener.end_keyword('清理测试数据并关闭浏览器',
                                  {'type': 'Teardown', 'status': 'PASS'})
        state = self._state()
        self.assertIsNone(state.get('stage'))
        self.assertEqual(state['stage_trace'][-1]['stage'], 'suite_teardown')
        self.assertEqual(state['stage_trace'][-1]['status'], 'PASS')

    def test_suite_setup_failure_is_reported_and_held(self):
        """失败要写进 error + stage，并且停在原地——teardown 一跑浏览器就没了。"""
        self.listener.start_keyword('打开浏览器并登录网管2', {'type': 'Setup'})
        self.listener.log_message({'level': 'FAIL',
                                   'message': "Button with locator '//button[text()=\"登录\"]' not found."})
        worker = threading.Thread(
            target=self.listener.end_keyword,
            args=('打开浏览器并登录网管2', {'type': 'Setup', 'status': 'FAIL'}))
        worker.start()
        self.addCleanup(lambda: worker.is_alive() and self._control('run', 99, stop=True))
        state = self._wait(lambda item: item.get('status') == 'failed')
        self.assertEqual(state.get('stage'), 'suite_setup')
        self.assertIn('登录', state.get('error'))
        self.assertTrue(worker.is_alive(), '前置失败后应该停在原地，而不是继续往下跑')

        self._control('run', 99)
        worker.join(5)
        self.assertFalse(worker.is_alive())

        # 收尾必须落在 failed：步骤一个都没跑，只能靠这一条说明白。
        self.listener.close()
        final = self._state()
        self.assertEqual(final['status'], 'failed')
        self.assertEqual(final['stage'], 'suite_setup')
        self.assertIn('登录', final['error'])

    def test_step_failure_keeps_full_error_text(self):
        """报错原文要完整写进 state：只留 400 字会把「其他元素挡住了点击」那半句切掉。"""
        self.listener.start_test('非管理员登录&登出', {})
        self._control('run', 2)
        self.listener.start_keyword('角色配置权限-所有', {'type': 'Keyword'})
        message = ('ElementClickInterceptedException: Message: element click intercepted: '
                   'Element <button class="' + 'x' * 380 + '">...</button> is not clickable at '
                   'point (1143, 342). Other element would receive the click: '
                   '<div class="v-overlay__content" tabindex="-1">...</div>')
        self.assertGreater(len(message), 400)
        self.listener.log_message({'level': 'FAIL', 'message': message})
        worker = threading.Thread(
            target=self.listener.end_keyword,
            args=('角色配置权限-所有', {'type': 'Keyword', 'status': 'FAIL'}))
        worker.start()
        self.addCleanup(lambda: worker.is_alive() and self._control('run', 99, stop=True))
        state = self._wait(lambda item: item.get('status') == 'failed')
        self.assertEqual(state.get('error'), message)
        self.assertIn('Other element would receive the click', state['error'])
        self.assertEqual(state['steps'][0]['error'], message)
        self._control('run', 99)
        worker.join(5)
        self.assertFalse(worker.is_alive())

    def test_setup_trace_keeps_swallowed_child_failures(self):
        """前置外层 PASS，也要留下被 Run Keyword And Ignore Error 吞掉的真实失败。"""
        self.listener.keywords = {
            '打开浏览器并登录网管2': {
                'name': '打开浏览器并登录网管2', 'lineno': 41, 'end': 50,
                'file': '页面对象层/登录/公共的前置后置.resource',
                'calls': [{'name': '拖动滑块完成拼图', 'lineno': 47}],
            },
            '拖动滑块完成拼图': {
                'name': '拖动滑块完成拼图', 'lineno': 44, 'end': 48,
                'file': '页面对象层/登录/登录页面操作.resource',
                'calls': [{'name': 'Run Keyword And Ignore Error', 'lineno': 46}],
            },
            '计算距离并拖动滑块': {
                'name': '计算距离并拖动滑块', 'lineno': 37, 'end': 42,
                'file': '页面对象层/登录/登录页面操作.resource',
                'calls': [{'name': 'Match Gaps', 'lineno': 40}],
            },
        }
        self.listener.start_keyword('打开浏览器并登录网管2', {'type': 'Setup'})
        self.listener.start_keyword('拖动滑块完成拼图', {'type': 'Keyword'})
        self.listener.start_keyword('Run Keyword And Ignore Error', {'type': 'Keyword'})
        for _ in range(2):
            self.listener.start_keyword('计算距离并拖动滑块', {'type': 'Keyword'})
            self.listener.start_keyword('Match Gaps', {'type': 'Keyword'})
            self.listener.log_message({
                'level': 'FAIL', 'message': "No keyword with name 'Match Gaps' found.",
            })
            self.listener.end_keyword('Match Gaps', {'type': 'Keyword', 'status': 'FAIL'})
            self.listener.end_keyword('计算距离并拖动滑块',
                                      {'type': 'Keyword', 'status': 'FAIL'})
        self.listener.end_keyword('Run Keyword And Ignore Error',
                                  {'type': 'Keyword', 'status': 'PASS'})
        self.listener.end_keyword('拖动滑块完成拼图', {'type': 'Keyword', 'status': 'PASS'})
        self.listener.end_keyword('打开浏览器并登录网管2',
                                  {'type': 'Setup', 'status': 'PASS'})

        trace = self._state().get('stage_trace') or []
        self.assertEqual(len(trace), 1)
        block = trace[0]
        self.assertEqual(block['stage'], 'suite_setup')
        self.assertEqual(block['name'], '打开浏览器并登录网管2')
        self.assertEqual(block['status'], 'PASS', '外层 Robot 结果确实是 PASS')
        match = next(item for item in block['issues'] if item['keyword'] == 'Match Gaps')
        self.assertEqual(match['count'], 2, '循环里的同一失败要聚合，不能无限膨胀')
        self.assertTrue(match['ignored'])
        self.assertIn("No keyword with name 'Match Gaps'", match['message'])
        self.assertEqual(match['file'], '页面对象层/登录/登录页面操作.resource')
        self.assertEqual(match['line'], 40)
        self.assertIn('Run Keyword And Ignore Error', match['path'])

        # 进入测试正文会清空当前 stage，但不能清掉刚记录的前置摘要。
        self.listener.start_test('用例', {})
        self.assertEqual(len(self._state().get('stage_trace') or []), 1)

    def test_clean_run_is_still_done(self):
        self.listener.start_keyword('打开浏览器并登录网管2', {'type': 'Setup'})
        self.listener.end_keyword('打开浏览器并登录网管2',
                                  {'type': 'Setup', 'status': 'PASS'})
        self.listener.start_test('用例', {})
        self.listener.end_test('用例', {'status': 'PASS'})
        self.listener.end_suite('套件', {'status': 'PASS'})
        self.listener.close()
        final = self._state()
        self.assertEqual(final['status'], 'done')
        self.assertTrue(final.get('finished_at'))
        self.assertIsNotNone(final.get('elapsed_ms'))

    def test_failure_without_a_step_is_still_failed(self):
        """没有落点的失败（用例级前置、模板、teardown）也不能被收尾写成 done。"""
        self.listener.start_test('用例', {})
        self.listener.end_test('用例', {'status': 'FAIL',
                                       'message': 'Parent suite setup failed: X'})
        self.listener.close()
        state = self._state()
        self.assertEqual(state['status'], 'failed')
        self.assertIn('Parent suite setup failed', state['error'])


IMPORT_ERROR_XML = """<?xml version="1.0" encoding="UTF-8"?>
<robot generator="Robot 3.1.2">
<suite id="s1" name="服务器管理菜单中功能-2660">
<test id="s1-t1" name="删除服务器信息-编号2660">
<status status="FAIL">Parent suite setup failed</status>
</test>
<status status="FAIL">Suite setup failed</status>
</suite>
<statistics><total><stat pass="0" fail="1">All Tests</stat></total></statistics>
<errors>
<msg timestamp="20261210 16:10:44.744" level="ERROR">Error in file 'D:\\x\\页面对象层\\登录\\登录页面操作.resource': Importing test library 'MyTestLibrary2' failed: ModuleNotFoundError: No module named 'MyTestLibrary2'
Traceback (most recent call last):
  None</msg>
<msg timestamp="20261210 16:10:44.744" level="ERROR">Error in file 'D:\\x\\页面对象层\\登录\\登录页面操作.resource': Importing test library 'MyTestLibrary2' failed: ModuleNotFoundError: No module named 'MyTestLibrary2'
Traceback (most recent call last):
  None</msg>
<msg timestamp="20261210 16:10:44.900" level="ERROR">Error in file 'D:\\x\\页面对象层\\日常运维\\故障管理\\故障管理页面操作.resource': Importing test library 'AutoLibrary.yamllib.YamlEditLibrary' failed: ModuleNotFoundError: No module named 'AutoLibrary'</msg>
</errors>
</robot>
"""


class ImportWarningTest(unittest.TestCase):
    """库/资源导入失败只写在 output.xml 的 <errors> 里，listener 收不到。

    它们不判失败，但相关关键字一跑就报「找不到关键字」。界面上要先说清楚，
    否则用户对着一句莫名其妙的报错根本不知道是环境缺包。
    """

    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(prefix='rd-imp-'))
        self.addCleanup(shutil.rmtree, self.dir, True)
        (self.dir / 'rf-0').mkdir()
        (self.dir / 'rf-0' / 'output.xml').write_text(IMPORT_ERROR_XML, encoding='utf-8')

    def test_errors_are_shortened_and_deduped(self):
        items = rundebug._import_warnings(self.dir / 'debug')
        self.assertEqual(len(items), 2, items)
        self.assertEqual(items[0]['file'], '登录页面操作.resource')
        self.assertNotIn('Traceback', items[0]['text'])
        self.assertIn('No module named', items[0]['text'])
        self.assertEqual(items[1]['file'], '故障管理页面操作.resource')

    def test_no_output_file_returns_empty(self):
        empty = Path(tempfile.mkdtemp(prefix='rd-imp-empty-'))
        self.addCleanup(shutil.rmtree, empty, True)
        self.assertEqual(rundebug._import_warnings(empty / 'debug'), [])

    def test_state_carries_warnings(self):
        dbg = rundebug.DebugRun('t-imp', None, {}, self.dir)
        dbg.dir.mkdir(parents=True, exist_ok=True)
        (dbg.dir / 'state.json').write_text(json.dumps({
            'status': 'done', 'index': 0, 'total': 0, 'steps': [], 'error': None,
        }, ensure_ascii=False), encoding='utf-8')
        self.assertEqual(len(dbg.state()['warnings']), 2)


STAGE_LIVE_ROBOT = """*** Settings ***
Suite Setup    打开浏览器并登录
Suite Teardown    收尾清理
Resource    helpers.resource

*** Test Cases ***
删除服务器信息
    进入服务器管理二级菜单
"""

STAGE_LIVE_HELPERS = """*** Keywords ***
打开浏览器并登录
    Fail    Button with locator '//button[text()="登录"]' not found.

收尾清理
    Log    关闭浏览器

进入服务器管理二级菜单
    Log    进入
"""


@unittest.skipUnless(RF_PYTHON, '没有可用的 robot 解释器，跳过真跑用例')
class LiveStageTest(unittest.TestCase):
    """真跑一遍「Suite Setup 定义在资源文件里、并且失败」。

    只喂假 attrs 不够：`type` 的真实取值、套件级 setup 的 depth、失败之后
    robot 还会不会发 end_test/end_suite，都是 Robot 版本相关的行为。
    """

    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(prefix='rd-live-stage-'))
        self.addCleanup(shutil.rmtree, self.dir, True)
        (self.dir / 'case.robot').write_text(STAGE_LIVE_ROBOT, encoding='utf-8')
        (self.dir / 'helpers.resource').write_text(STAGE_LIVE_HELPERS, encoding='utf-8')
        self.dbg = rundebug.DebugRun('t-live-stage', self.dir,
                                     {'file': 'case.robot', 'title': '删除服务器信息'},
                                     self.dir / 'run').prepare(mode='pause')
        env = dict(os.environ)
        env.update(self.dbg.env())
        self.proc = subprocess.Popen(
            [RF_PYTHON, '-m', 'robot', '--listener', self.dbg.listener_path(),
             '--outputdir', str(self.dir / 'out'), '--output', 'output.xml',
             '--log', 'NONE', '--report', 'NONE',
             '--test', '删除服务器信息', str(self.dir / 'case.robot')],
            cwd=str(self.dir), env=env,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.addCleanup(self._kill)

    def _kill(self):
        if self.proc.poll() is None:
            self.proc.kill()
            self.proc.wait(10)

    def _wait(self, check, timeout=30):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            state = self.dbg.state()
            if check(state):
                return state
            time.sleep(0.05)
        self.fail('等不到期望的状态：%s' % self.dbg.state())

    def test_suite_setup_failure_surfaces_instead_of_done(self):
        state = self._wait(lambda item: item['status'] == 'failed')
        self.assertEqual(state['stage'], 'suite_setup')
        # 真跑一遍才能确认 attrs 里的 type 是 'Setup'、正文在资源文件里也能定位到行：
        # 这两件事都是 Robot 版本相关的行为，喂假 attrs 是测不出来的。
        self.assertEqual(state['frame']['file'], 'helpers.resource')
        self.assertEqual(state['frame']['lineno'], 3)
        self.assertIn('登录', state['error'])
        # 一步都没执行：这正是原来被误判成「已完成」的样子。
        self.assertTrue(all(item['status'] == 'pending' for item in state['steps']))
        # 失败留住进程：teardown 还没跑，窗口（这里是浏览器）还在现场。
        self.assertIsNone(self.proc.poll(), '前置失败后 robot 不该继续跑到结束')

        self.dbg.control('continue')
        self.assertIsNotNone(self.proc.wait(30))
        final = self._wait(lambda item: item['status'] in ('failed', 'done', 'stopped'))
        self.assertEqual(final['status'], 'failed', '前置失败被收尾写成了 done')
        self.assertEqual(final['stage'], 'suite_setup')
        self.assertIn('登录', final['error'])


STAGE_SWALLOW_ROBOT = """*** Settings ***
Suite Setup    打开浏览器并登录
Resource    helpers.resource

*** Test Cases ***
删除服务器信息
    Fail    Element with locator '//div[text()="日常运维"]' not found.
"""

STAGE_SWALLOW_HELPERS = """*** Keywords ***
打开浏览器并登录
    Run Keyword And Ignore Error    拖动滑块完成拼图
    Log    登录完成

拖动滑块完成拼图
    Run Keyword And Ignore Error    计算距离并拖动滑块

计算距离并拖动滑块
    ${distance}=    Match Gaps    full    gap
"""


@unittest.skipUnless(RF_PYTHON, '没有可用的 robot 解释器，跳过真跑用例')
class LiveStageTraceTest(unittest.TestCase):
    """真跑 Robot：前置整体 PASS，但内部 Match Gaps 失败被 ignore 掉。"""

    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(prefix='rd-live-trace-'))
        self.addCleanup(shutil.rmtree, self.dir, True)
        (self.dir / 'case.robot').write_text(STAGE_SWALLOW_ROBOT, encoding='utf-8')
        (self.dir / 'helpers.resource').write_text(STAGE_SWALLOW_HELPERS, encoding='utf-8')
        self.dbg = rundebug.DebugRun('t-live-trace', self.dir,
                                     {'file': 'case.robot', 'title': '删除服务器信息'},
                                     self.dir / 'run').prepare(mode='pause')
        env = dict(os.environ)
        env.update(self.dbg.env())
        self.proc = subprocess.Popen(
            [RF_PYTHON, '-m', 'robot', '--listener', self.dbg.listener_path(),
             '--outputdir', str(self.dir / 'out'), '--output', 'output.xml',
             '--log', 'NONE', '--report', 'NONE',
             '--test', '删除服务器信息', str(self.dir / 'case.robot')],
            cwd=str(self.dir), env=env,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.addCleanup(self._kill)

    def _kill(self):
        if self.proc.poll() is None:
            self.proc.kill()
            self.proc.wait(10)

    def _wait(self, check, timeout=30):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            state = self.dbg.state()
            if check(state):
                return state
            time.sleep(0.05)
        self.fail('等不到期望的状态：%s' % self.dbg.state())

    def test_swallowed_setup_failure_is_in_stage_trace(self):
        # 准备阶段默认停在第一步前；先放行，让用例走到故意失败的那一步。
        self.dbg.control('continue')
        state = self._wait(lambda item: item['status'] == 'failed')
        # stage_trace 落在原始 state.json 里：AI 分析和前端测试报告都读它（快照里也带一份）。
        raw = json.loads((self.dbg.dir / 'state.json').read_text(encoding='utf-8'))
        trace = raw.get('stage_trace') or []
        block = next(item for item in trace if item['stage'] == 'suite_setup')
        self.assertEqual(block['status'], 'PASS')
        match = next(item for item in block['issues'] if item['keyword'] == 'Match Gaps')
        self.assertTrue(match['ignored'])
        self.assertIn("No keyword with name 'Match Gaps'", match['message'])
        self.assertIn('Run Keyword And Ignore Error', match['path'])
        self.assertTrue(match['file'].endswith('helpers.resource'))
        self.assertEqual(match['line'], 10)

        self.dbg.control('continue')
        self.assertIsNotNone(self.proc.wait(30))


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

    def test_continue_after_failure_runs_teardown_and_stays_failed(self):
        self._wait(lambda s: s['status'] == 'paused')
        self.dbg.control('continue')
        self._wait(lambda s: s['status'] == 'failed')
        self.dbg.control('continue')
        self.assertIsNotNone(self.proc.wait(20))
        state = self._wait(lambda s: s.get('browser') == 'closed' and s.get('finished_at'))
        self.assertEqual(state['status'], 'failed')
        self.assertIn('第三步故意失败', state['error'])
        self.assertEqual(state['current'], 5)
        self.assertEqual(state['steps'][4]['status'], 'failed')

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


KEYWORD_LIVE_CASE = """*** Settings ***
Library    BuiltIn

*** Test Cases ***
进入关键字
    两步走

*** Keywords ***
两步走
    Log    甲
    Sleep    500ms
    Log    乙
"""


@unittest.skipUnless(RF_PYTHON, '没有可用的 robot 解释器，跳过真跑用例')
class LiveKeywordFrameTest(unittest.TestCase):
    """真跑一遍带用户关键字的用例：验证 listener 确实能收到内层事件并落到行号。

    这条不能只靠单元测试——`attrs['type']` 的真实取值、内层事件到底会不会上报，
    都是 Robot 版本相关的行为，喂假 attrs 验不出来。
    """

    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(prefix='rd-live-kw-'))
        self.addCleanup(shutil.rmtree, self.dir, True)
        (self.dir / 'case.robot').write_text(KEYWORD_LIVE_CASE, encoding='utf-8')
        self.dbg = rundebug.DebugRun('t-live-kw', self.dir,
                                     {'file': 'case.robot', 'title': '进入关键字'},
                                     self.dir / 'run').prepare(mode='pause')
        env = dict(os.environ)
        env.update(self.dbg.env())
        self.proc = subprocess.Popen(
            [RF_PYTHON, '-m', 'robot', '--listener', self.dbg.listener_path(),
             '--outputdir', str(self.dir / 'out'), '--output', 'output.xml',
             '--log', 'NONE', '--report', 'NONE',
             '--test', '进入关键字', str(self.dir / 'case.robot')],
            env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.addCleanup(self._kill)

    def _kill(self):
        if self.proc.poll() is None:
            self.proc.kill()
            self.proc.wait(10)

    def test_frame_tracks_inner_line(self):
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline and self.dbg.state()['status'] != 'paused':
            time.sleep(0.05)
        self.dbg.control('continue')
        seen = []
        while time.monotonic() < deadline:
            state = self.dbg.state()
            if state['frame']:
                seen.append(state['frame'])
            if state['status'] in ('done', 'stopped'):
                break
            time.sleep(0.03)
        self.assertTrue(seen, '一次内层 frame 都没上报：listener 没收到关键字体内部的事件')
        # 暂停那一刻下半栏就得有内容：这一步自己的正文（`两步走`），行号留空——
        # 用例文件的行号拿去高亮资源文件会指到无关的一行。
        self.assertEqual('两步走', seen[0]['kw'])
        self.assertIsNone(seen[0]['lineno'])
        # 继续之后要能跟到关键字内部：`Sleep` 在关键字体第 11 行。
        self.assertIn(11, {item['lineno'] for item in seen}, seen)
        self.assertIn('Sleep', max(seen, key=lambda item: len(item['path']))['path'])
        self.assertIsNotNone(self.proc.wait(20), '用例跑完进程应该正常退出')


ANALYZE_CASE = """*** Test Cases ***
分析目标
    进入页面

*** Keywords ***
进入页面
    Wait Until Element Is Visible    ${按钮}    10s
    Click Element    ${按钮}
"""


class DebugAnalysisTest(unittest.TestCase):
    """失败后「AI 分析」的现场组装与结果落盘。

    这里不调模型：把该给模型看的东西凑齐、把结果按约定写进 analysis.json 就够了。
    真模型那一步是黑盒，塞进单元测试只会得到一条时灵时不灵的用例。
    """

    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(prefix='rd-ai-'))
        self.addCleanup(shutil.rmtree, self.dir, True)
        (self.dir / 'case.robot').write_text(ANALYZE_CASE, encoding='utf-8')
        self.debug_dir = self.dir / 'run' / 'debug'
        self.debug_dir.mkdir(parents=True)
        # folder_of 靠 current_app 配置定位产物目录，测试里没有 app，直接换成临时目录。
        self._orig = debug_analysis.folder_of
        debug_analysis.folder_of = lambda run_id: self.debug_dir
        self.addCleanup(lambda: setattr(debug_analysis, 'folder_of', self._orig))

    def _state(self, **extra):
        data = {
            'status': 'failed', 'current': 1, 'total': 1,
            'test': '分析目标', 'file': 'case.robot', 'workspace': str(self.dir),
            'error': "Element with locator 'xpath=//按钮' not found.",
            'steps': [{'no': 1, 'name': '进入页面', 'status': 'failed',
                       'ms': 1200, 'lineno': 3},
                      {'no': 2, 'name': '收尾', 'status': 'pending', 'ms': None,
                       'lineno': 4}],
            'frame': {'path': ['进入页面', 'Wait Until Element Is Visible',
                               'Capture Page Screenshot'],
                      'lineno': 7, 'kw': '进入页面', 'kw_start': 6, 'kw_end': 8},
        }
        data.update(extra)
        (self.debug_dir / 'state.json').write_text(
            json.dumps(data, ensure_ascii=False), encoding='utf-8')
        return data

    def test_packet_has_line_error_and_keyword(self):
        packet = debug_analysis._packet(self.debug_dir, self._state())
        # 出错行必须是源码里的那一行，行号来自 state.json 的 frame.lineno。
        self.assertEqual(packet['line']['no'], 7)
        self.assertIn('Wait Until Element Is Visible', packet['line']['text'])
        # 关键字栈去掉平台自己补的截图关键字，只留人看得懂的调用链。
        self.assertEqual(packet['failed_at'], '进入页面 > Wait Until Element Is Visible')
        self.assertIn('>>>    7', packet['keyword'])
        self.assertIn('进入页面（第 6~8 行）', packet['keyword'])
        # 失败之后的步骤算「还没执行」，不给模型看，免得它去分析没发生的事。
        self.assertEqual([item['no'] for item in packet['steps']], [1])
        self.assertEqual(packet['env'].count('SeleniumLibrary'), 2)

    def test_packet_without_source_still_returns_error(self):
        state = self._state(file='不存在的.robot')
        packet = debug_analysis._packet(self.debug_dir, state)
        self.assertNotIn('line', packet)
        self.assertIn('not found', packet['error'])

    def test_packet_reads_keyword_file(self):
        """出错行在资源文件里时要读那个文件。

        拿用例文件的第 N 行去喂模型，模型看到的是完全无关的一段代码，
        结论必然是错的——这比不给代码更糟。
        """
        (self.dir / 'pages').mkdir()
        (self.dir / 'pages' / 'kw.resource').write_text(
            '*** Keywords ***\n进入页面\n    Click Element    ${按钮}\n', encoding='utf-8')
        state = self._state(frame={
            'path': ['进入页面', 'Click Element'], 'lineno': 3,
            'kw': '进入页面', 'kw_start': 1, 'kw_end': 3,
            'file': 'pages/kw.resource',
        })
        packet = debug_analysis._packet(self.debug_dir, state)
        self.assertEqual(packet['file'], 'case.robot')
        self.assertEqual(packet['keyword_file'], 'pages/kw.resource')
        self.assertIn('Click Element', packet['line']['text'])
        self.assertIn('进入页面', packet['keyword'])

    def test_packet_names_the_stage_when_setup_failed(self):
        """前置失败时 current 是 0：不换成名字，模型会去分析一个不存在的「第 0 步」。"""
        state = self._state(stage='suite_setup', current=0,
                            error='Button with locator \'//button[text()="登录"]\' not found.')
        packet = debug_analysis._packet(self.debug_dir, state)
        self.assertIsNone(packet['failed_step']['no'])
        self.assertIn('Suite Setup', packet['failed_step']['name'])

    def test_packet_carries_stage_trace_with_swallowed_issue(self):
        (self.dir / 'pages').mkdir(exist_ok=True)
        (self.dir / 'pages' / 'login.resource').write_text(
            '*** Keywords ***\n计算距离并拖动滑块\n    ${distance}=    Match Gaps    a    b\n',
            encoding='utf-8')
        trace = [{
            'stage': 'suite_setup', 'name': '打开浏览器并登录', 'status': 'PASS', 'ms': 120,
            'issues': [{
                'keyword': 'Match Gaps', 'status': 'FAIL',
                'message': "No keyword with name 'Match Gaps' found.",
                'file': 'pages/login.resource', 'line': 3,
                'path': ['打开浏览器并登录', 'Run Keyword And Ignore Error', 'Match Gaps'],
                'ignored': True, 'count': 50,
            }],
        }]
        packet = debug_analysis._packet(self.debug_dir, self._state(stage_trace=trace))
        block = packet['stage_trace'][0]
        self.assertEqual(block['status'], 'PASS')
        issue = block['issues'][0]
        self.assertTrue(issue['ignored'])
        self.assertEqual(issue['count'], 50)
        self.assertEqual(issue['line'], 3)
        self.assertIn('Match Gaps', issue['line_text'])
        # 前置文件必须进入可写清单并带原文，模型才写得出可执行 patch（前端才有「执行修改」按钮）。
        self.assertIn('pages/login.resource', packet['writable_files'])
        stage_file = packet['stage_files'][0]
        self.assertEqual('pages/login.resource', stage_file['file'])
        excerpt = '\n'.join(stage_file.get('excerpts') or [])
        self.assertIn('    ${distance}=    Match Gaps    a    b', excerpt)

    def test_packet_stage_files_keep_indent_and_probe_stage_library(self):
        """前置文件的原文要保留 `\\` 缩进，库也要探测：否则 AI 只能给文字建议。"""
        from unittest import mock

        (self.dir / 'pages').mkdir(exist_ok=True)
        (self.dir / 'pages' / 'login.resource').write_text(
            '*** Settings ***\n'
            'Library    MissingLib\n'
            '\n'
            '*** Keywords ***\n'
            '拖动滑块完成拼图\n'
            '    :FOR    ${index}    IN RANGE    50\n'
            '    \\    Run Keyword And Ignore Error    计算距离并拖动滑块\n'
            '    \\    Exit For Loop If    ${index} > 0\n',
            encoding='utf-8')
        trace = [{
            'stage': 'suite_setup', 'name': '打开浏览器并登录', 'status': 'PASS', 'ms': 120,
            'issues': [{
                'keyword': '计算距离并拖动滑块', 'status': 'FAIL',
                'message': "No keyword with name 'Match Gaps' found.",
                'file': 'pages/login.resource', 'line': 7,
                'path': ['打开浏览器并登录', 'Run Keyword And Ignore Error', '计算距离并拖动滑块'],
                'ignored': True, 'count': 50,
            }],
        }]
        probed = [{'name': 'MissingLib', 'line': 2, 'ok': False,
                   'error': "No module named 'MissingLib'"}]
        with mock.patch.object(debug_context, 'library_imports', return_value=probed):
            packet = debug_analysis._packet(self.debug_dir, self._state(stage_trace=trace))
        self.assertIn('pages/login.resource', packet['writable_files'])
        stage_file = packet['stage_files'][0]
        self.assertEqual('pages/login.resource', stage_file['file'])
        self.assertEqual('MissingLib', stage_file['imports'][0]['target'])
        excerpt = '\n'.join(stage_file.get('excerpts') or [])
        self.assertIn('    \\    Run Keyword And Ignore Error    计算距离并拖动滑块', excerpt)
        self.assertEqual('pages/login.resource', packet['stage_library_imports'][0]['file'])
        self.assertFalse(packet['stage_library_imports'][0]['ok'])
        asked = [item.get('asked') for item in packet.get('keyword_lookup') or []]
        self.assertIn('Match Gaps', asked)

    def test_packet_lists_local_libraries_for_action_fixes(self):
        """工作区 libs/ 里的库要让模型看见，才可能给出 copy_file / install_library 动作。"""
        lib = self.dir / 'libs' / 'MyTestLibrary2'
        lib.mkdir(parents=True)
        (lib / '__init__.py').write_text('class MyTestLibrary2:\n    pass\n', encoding='utf-8')
        (lib / 'sliding.py').write_text('X = 1\n', encoding='utf-8')
        packet = debug_analysis._packet(self.debug_dir, self._state())
        self.assertIn({'path': 'libs/MyTestLibrary2', 'name': 'MyTestLibrary2', 'kind': 'dir'},
                      packet.get('local_libraries') or [])

    def test_prompt_requires_stage_trace_for_precondition_failures(self):
        self.assertIn('stage_trace', debug_analysis.SYSTEM_PROMPT)
        self.assertIn('ignored=true', debug_analysis.SYSTEM_PROMPT)
        self.assertIn('stage_files', debug_analysis.SYSTEM_PROMPT)
        self.assertIn('stage_library_imports', debug_analysis.SYSTEM_PROMPT)
        self.assertIn('writable_files', debug_analysis.SYSTEM_PROMPT)

    def test_location_points_to_keyword_file(self):
        """第 2 段「错在哪一行」：资源文件的目录、文件名、行号、那行代码都要给全。"""
        (self.dir / 'pages').mkdir()
        (self.dir / 'pages' / 'kw.resource').write_text(
            '*** Keywords ***\n进入页面\n    Click Element    ${按钮}\n', encoding='utf-8')
        state = self._state(frame={
            'path': ['进入页面', 'Click Element'], 'lineno': 3,
            'kw': '进入页面', 'kw_start': 1, 'kw_end': 3,
            'file': 'pages/kw.resource'})
        loc = debug_analysis._location(state)
        self.assertEqual(loc['dir'], 'pages')
        self.assertEqual(loc['name'], 'kw.resource')
        self.assertEqual(loc['file'], 'pages/kw.resource')
        self.assertEqual(loc['line'], 3)
        self.assertEqual(loc['text'], 'Click Element    ${按钮}')
        self.assertFalse(loc['in_case'])
        # 用例正文里是第 3 行在调它，用户改脚本要先找到调用处。
        self.assertEqual(loc['case_line'], 3)

    def test_location_falls_back_to_case_step(self):
        """顶层直接调库关键字时 listener 给不出 frame，退回用例文件的步骤行。"""
        loc = debug_analysis._location(self._state(frame=None))
        self.assertEqual(loc['file'], 'case.robot')
        self.assertEqual(loc['line'], 3)
        self.assertTrue(loc['in_case'])
        self.assertIsNone(loc['case_line'], '同一个文件不用再报一次调用处')

    def test_packet_falls_back_to_case_step_when_frame_missing(self):
        """断言类失败没有 frame（Run Keyword If ... Fail / Should Be Equal）：
        listener 给不出 frame，state.frame 是 null，要回到步骤行，模型才看得到那句断言。"""
        packet = debug_analysis._packet(self.debug_dir, self._state(frame=None))
        self.assertEqual(packet['line']['no'], 3)
        self.assertEqual(packet['line']['text'], '进入页面')
        self.assertIn('>>>    3', packet['context'])
        self.assertNotIn('keyword', packet)

    def test_packet_does_not_fall_back_to_case_line_for_keyword_file(self):
        """frame 指向资源文件但缺行号时，不能拿用例文件的行号去切资源文件。"""
        (self.dir / 'pages').mkdir()
        (self.dir / 'pages' / 'kw.resource').write_text(
            '*** Keywords ***\n进入页面\n    Click Element    ${按钮}\n', encoding='utf-8')
        state = self._state(frame={'path': ['进入页面'], 'lineno': None,
                                   'kw': '进入页面', 'kw_start': 1, 'kw_end': 3,
                                   'file': 'pages/kw.resource'})
        packet = debug_analysis._packet(self.debug_dir, state)
        self.assertNotIn('line', packet)

    def test_start_survives_assertion_failure_without_frame(self):
        """断言类失败 state.frame 是 null：点「AI 分析」不能因为取行号崩掉。"""
        from unittest import mock

        self.addCleanup(debug_analysis._ACTIVE.discard, 'r-assert')
        self._state(frame=None)
        fake = mock.Mock()
        with mock.patch.object(debug_analysis, '_model', return_value='p/m'), \
                mock.patch.object(debug_analysis.threading, 'Thread', return_value=fake):
            data = debug_analysis.start(None, 'r-assert')
        self.assertEqual(data['status'], 'running')
        self.assertEqual(data['location']['line'], 3)
        self.assertEqual(data['location']['text'], '进入页面')
        fake.start.assert_called_once()

    def test_location_without_line_keeps_keyword_range(self):
        """只知道关键字定义范围时给范围，不编一个假行号。"""
        state = self._state(frame={'path': ['进入页面'], 'lineno': None,
                                   'kw': '进入页面', 'kw_start': 6, 'kw_end': 8,
                                   'file': 'case.robot'})
        loc = debug_analysis._location(state)
        self.assertIsNone(loc['line'])
        self.assertEqual(loc['kw_start'], 6)
        self.assertEqual(loc['kw_end'], 8)

    def test_normalize_maps_new_fields_and_keeps_old_ones(self):
        long_cause = '页面还停在加载中，按钮没有渲染出来，所以定位不到。' * 20
        item = debug_analysis._normalize({
            'error_meaning': '登录按钮没找到',
            'cause': long_cause,
            'fixes': [{'label': '点击前等页面加载完', 'advice': '避免抢在渲染前点击'}],
        })
        self.assertEqual(item['error_meaning'], '登录按钮没找到')
        self.assertTrue(item['cause'].startswith('页面还停在加载中'))
        self.assertLessEqual(len(item['cause']), debug_analysis.LIMIT_CAUSE)
        # 旧字段填同一份内容：老页面和外部脚本还在读 detail/reason。
        self.assertEqual(item['detail'], item['error_meaning'])
        self.assertEqual(item['reason'], item['cause'])
        self.assertEqual(item['fixes'][0]['label'], '点击前等页面加载完')

    def test_normalize_accepts_old_detail_reason_reply(self):
        """模型偶尔还按旧提示词返回 detail/reason，不能因此变成空白结论。"""
        item = debug_analysis._normalize({'detail': '元素没出现', 'reason': '上一步没跳转'})
        self.assertEqual(item['error_meaning'], '元素没出现')
        self.assertEqual(item['cause'], '上一步没跳转')

    def test_refuses_when_not_failed(self):
        self._state(status='running', error=None)
        with self.assertRaises(debug_analysis.AnalyzeError):
            debug_analysis.start(None, 'r1')

    def test_snapshot_reads_written_result(self):
        self.assertIsNone(debug_analysis.snapshot('r1'))
        (self.debug_dir / 'analysis.json').write_text(
            json.dumps({'status': 'done', 'reason': '元素没出现'}, ensure_ascii=False),
            encoding='utf-8')
        self.assertEqual(debug_analysis.snapshot('r1')['reason'], '元素没出现')

    def test_state_snapshot_carries_analysis(self):
        dbg = rundebug.DebugRun('t-ai', self.dir,
                                {'file': 'case.robot', 'title': '分析目标'},
                                self.dir / 'run').prepare(mode='pause')
        self.assertIsNone(dbg.state()['analysis'])
        (dbg.dir / 'analysis.json').write_text(
            json.dumps({'status': 'running', 'model': 'x/y'}, ensure_ascii=False),
            encoding='utf-8')
        self.assertEqual(dbg.state()['analysis']['status'], 'running')

    def test_prepare_records_workspace(self):
        """分析要回读脚本原文，跑完被注销后只剩 state.json —— 工作区必须落盘。"""
        dbg = rundebug.DebugRun('t-ai2', self.dir,
                                {'file': 'case.robot', 'title': '分析目标'},
                                self.dir / 'run').prepare(mode='pause')
        state = json.loads((dbg.dir / 'state.json').read_text(encoding='utf-8'))
        self.assertEqual(state['workspace'], str(self.dir))

    def test_latest_screenshot_is_picked(self):
        shots = self.dir / 'run' / 'rf-0'
        shots.mkdir(parents=True)
        for name in ('selenium-screenshot-1.png', 'selenium-screenshot-2.png'):
            (shots / name).write_bytes(b'png')
        picked = debug_analysis._shots(self.debug_dir)
        self.assertEqual(len(picked), 1)
        self.assertTrue(picked[0].endswith('selenium-screenshot-2.png'))

    def test_latest_screenshot_by_time_not_name(self):
        """文件名排序会把 -10 排到 -9 前面，取「最近一张」必须按修改时间。"""
        shots = self.dir / 'run' / 'rf-0'
        shots.mkdir(parents=True)
        older = shots / 'selenium-screenshot-9.png'
        newer = shots / 'selenium-screenshot-10.png'
        older.write_bytes(b'png')
        newer.write_bytes(b'png')
        os.utime(str(older), (1000, 1000))
        os.utime(str(newer), (2000, 2000))
        picked = debug_analysis._shots(self.debug_dir)
        self.assertTrue(picked[0].endswith('selenium-screenshot-10.png'))

    def test_shot_path_is_relative_to_run(self):
        """给前端的是 rf-0/xxx.png，不是本机绝对路径。"""
        shots = self.dir / 'run' / 'rf-0'
        shots.mkdir(parents=True)
        (shots / 'selenium-screenshot-1.png').write_bytes(b'png')
        picked = debug_analysis._shots(self.debug_dir)
        self.assertEqual(debug_analysis._shot_rel(self.debug_dir, picked),
                         'rf-0/selenium-screenshot-1.png')
        self.assertEqual(debug_analysis._shot_rel(self.debug_dir, []), '')

    def test_state_carries_shot_for_old_analysis(self):
        """老的分析结果没有 shot 字段：靠 state.shot 兜底，面板照样能显示画面。"""
        dbg = rundebug.DebugRun('t-ai3', self.dir,
                                {'file': 'case.robot', 'title': '分析目标'},
                                self.dir / 'run').prepare(mode='pause')
        shots = dbg.dir.parent / 'rf-0'
        shots.mkdir(parents=True)
        (shots / 'selenium-screenshot-1.png').write_bytes(b'png')
        self.assertEqual(dbg.state()['shot'], 'rf-0/selenium-screenshot-1.png')
        self.assertEqual(dbg.state()['analysis'], None)

    def test_vision_flag_survives_image_rejection(self):
        """模型不收图时会静默退回纯文本——必须回一个 vision=False，别让前端以为是看过的。"""
        from unittest import mock

        from flask import Flask

        from app.services import oc_text

        worker = mock.Mock()
        worker.ask.side_effect = [RuntimeError('model does not support image input'),
                                  '{"reason": "元素没出现"}']
        app = Flask(__name__)
        with mock.patch.object(oc_text.TextWorker, 'shared',
                               classmethod(lambda cls, cfg=None: worker)):
            with app.app_context():
                reply, vision = debug_analysis._ask({}, 'x/y', ['a.png'])
        self.assertEqual(reply['reason'], '元素没出现')
        self.assertFalse(vision)
        self.assertEqual(worker.ask.call_count, 2)
        # 第二次必须不带图片，否则还是不支持的模型，永远问不出结果。
        self.assertNotIn('images', worker.ask.call_args_list[1].kwargs)


    def test_ask_runs_page_tools_then_returns_final(self):
        """模型先调页面工具、拿到 tool_transcript 后再给最终分析：一轮循环要接得上。"""
        from unittest import mock

        from flask import Flask

        from app.services import oc_text

        class _Tools(object):
            available = True

            def __init__(self):
                self.calls = []

            def run(self, name, args):
                self.calls.append((name, args))
                return {'ok': True, 'items': [{'ref': 'e1', 'text': '保存'}]}

            def trace(self):
                return [{'tool': name, 'args': args, 'ok': True} for name, args in self.calls]

        worker = mock.Mock()
        worker.ask.side_effect = [
            '{"tool": "find_elements", "args": {"text": "保存"}}',
            '{"error_meaning": "保存按钮没找到", "cause": "按钮改名了", "fixes": []}',
        ]
        tools = _Tools()
        progress = []
        app = Flask(__name__)
        with mock.patch.object(oc_text.TextWorker, 'shared',
                               classmethod(lambda cls, cfg=None: worker)):
            with app.app_context():
                reply, vision = debug_analysis._ask(
                    {'page_tools': ['find_elements']}, 'x/y', [],
                    tools=tools, on_progress=progress.append)
        self.assertEqual(reply['cause'], '按钮改名了')
        self.assertEqual(tools.calls, [('find_elements', {'text': '保存'})])
        self.assertEqual(worker.ask.call_count, 2)
        # 第一轮带工具协议；第二轮带上第一轮的工具结果。
        self.assertIn('只读页面查询工具', worker.ask.call_args_list[0].args[1])
        second = json.loads(worker.ask.call_args_list[1].args[2])
        self.assertIn('tool_transcript', second)
        self.assertIn('e1', json.dumps(second['tool_transcript'], ensure_ascii=False))
        self.assertTrue(progress)
        self.assertFalse(vision)

    def test_ask_reports_unknown_tool_and_continues(self):
        from unittest import mock

        from flask import Flask

        from app.services import oc_text

        class _Tools(object):
            available = True

            def run(self, name, args):
                return {'ok': True}

        worker = mock.Mock()
        worker.ask.side_effect = [
            '{"tool": "click_element", "args": {}}',
            '{"error_meaning": "元素没找到", "cause": "页面改版", "fixes": []}',
        ]
        app = Flask(__name__)
        with mock.patch.object(oc_text.TextWorker, 'shared',
                               classmethod(lambda cls, cfg=None: worker)):
            with app.app_context():
                reply, _vision = debug_analysis._ask({}, 'x/y', [], tools=_Tools())
        self.assertEqual(reply['cause'], '页面改版')
        second = json.loads(worker.ask.call_args_list[1].args[2])
        result = second['tool_transcript'][-1]['content']['tool_result']
        self.assertFalse(result['ok'])
        self.assertIn('未知工具', result['error'])

    def test_ask_without_tools_keeps_single_shot_prompt(self):
        from unittest import mock

        from flask import Flask

        from app.services import oc_text

        worker = mock.Mock()
        worker.ask.return_value = '{"reason": "元素没出现"}'
        app = Flask(__name__)
        with mock.patch.object(oc_text.TextWorker, 'shared',
                               classmethod(lambda cls, cfg=None: worker)):
            with app.app_context():
                reply, vision = debug_analysis._ask({}, 'x/y', [])
        self.assertEqual(reply['reason'], '元素没出现')
        self.assertFalse(vision)
        self.assertEqual(worker.ask.call_count, 1)
        self.assertNotIn('只读页面查询工具', worker.ask.call_args.args[1])

    def test_ask_resets_text_worker_after_vision_timeout(self):
        """带图那轮超时：重启 serve 丢掉挂死的上游连接，再退回纯文本重试，别接着卡死。"""
        from unittest import mock

        from flask import Flask

        from app.services import oc_text

        class _Tools(object):
            available = True

            def run(self, name, args):
                return {'ok': True}

            def trace(self):
                return []

        worker = mock.Mock()
        worker.ask.side_effect = [
            RuntimeError('模型调用超时或断开：HTTPConnectionPool(host=127.0.0.1): Read timed out. (read timeout=180)'),
            '{"tool": "find_elements", "args": {"text": "保存"}}',
            '{"error_meaning": "x", "cause": "按钮改名了", "fixes": []}',
        ]
        app = Flask(__name__)
        with mock.patch.object(oc_text.TextWorker, 'shared',
                               classmethod(lambda cls, cfg=None: worker)):
            with mock.patch.object(oc_text.TextWorker, 'shutdown') as shutdown:
                with app.app_context():
                    reply, vision = debug_analysis._ask(
                        {'page_tools': ['find_elements']}, 'x/y', ['a.png'], tools=_Tools())
        self.assertEqual(shutdown.call_count, 1)
        self.assertFalse(vision)
        self.assertEqual(worker.ask.call_count, 3)
        # 第一轮带图；超时后降级成纯文本，不再带 images。
        self.assertIn('images', worker.ask.call_args_list[0].kwargs)
        self.assertNotIn('images', worker.ask.call_args_list[1].kwargs)
        self.assertEqual(reply['cause'], '按钮改名了')

    def test_ask_does_not_restart_worker_when_image_unsupported(self):
        """模型明确说不收图是能力问题，不是卡死：直接退回纯文本，不用重启 serve。"""
        from unittest import mock

        from flask import Flask

        from app.services import oc_text

        worker = mock.Mock()
        worker.ask.side_effect = [
            RuntimeError('当前模型没有开启图片输入'),
            '{"error_meaning": "x", "cause": "y", "fixes": []}',
        ]
        app = Flask(__name__)
        with mock.patch.object(oc_text.TextWorker, 'shared',
                               classmethod(lambda cls, cfg=None: worker)):
            with mock.patch.object(oc_text.TextWorker, 'shutdown') as shutdown:
                with app.app_context():
                    reply, vision = debug_analysis._ask({}, 'x/y', ['a.png'])
        self.assertFalse(shutdown.called)
        self.assertFalse(vision)
        self.assertEqual(reply['cause'], 'y')

    def test_ask_resets_worker_when_stall_escapes(self):
        """纯文本那轮也超时：这次分析虽然失败，也要重启 serve，别把卡死的连接留给下一次。"""
        from unittest import mock

        from flask import Flask

        from app.services import oc_text

        worker = mock.Mock()
        worker.ask.side_effect = RuntimeError('模型调用超时或断开：Read timed out. (read timeout=180)')
        app = Flask(__name__)
        with mock.patch.object(oc_text.TextWorker, 'shared',
                               classmethod(lambda cls, cfg=None: worker)):
            with mock.patch.object(oc_text.TextWorker, 'shutdown') as shutdown:
                with app.app_context():
                    with self.assertRaises(RuntimeError):
                        debug_analysis._ask({}, 'x/y', [])
        self.assertEqual(shutdown.call_count, 1)

    def test_ask_no_tools_disables_question(self):
        """opencode 的 question 工具必须关掉：模型一「反问用户」，opencode 就一直等回答，卡到超时。"""
        from app.services.opencode_runner import ASK_NO_TOOLS

        for name in ('question', 'bash', 'edit', 'write', 'read', 'glob', 'grep', 'task',
                     'webfetch', 'todowrite', 'websearch', 'skill', 'apply_patch', 'submit_plan'):
            self.assertIs(ASK_NO_TOOLS.get(name), False, name)

    def test_ask_nudges_model_when_it_skips_tools(self):
        """模型没查页面就直接下结论：工具可用、失败又和定位有关时，催它先查一次再收答案。"""
        from unittest import mock

        from flask import Flask

        from app.services import oc_text

        class _Tools(object):
            available = True

            def __init__(self):
                self.calls = []

            def run(self, name, args):
                self.calls.append((name, args))
                return {'ok': True, 'items': [{'ref': 'e1', 'text': '日常运维'}]}

            def trace(self):
                return [{'tool': n, 'args': a, 'ok': True} for n, a in self.calls]

        worker = mock.Mock()
        worker.ask.side_effect = [
            '{"error_meaning": "找不到", "cause": "定位失效", "fixes": []}',
            '{"tool": "find_elements", "args": {"text": "日常运维"}}',
            '{"error_meaning": "找不到", "cause": "定位失效", "fixes": []}',
        ]
        tools = _Tools()
        app = Flask(__name__)
        with mock.patch.object(oc_text.TextWorker, 'shared',
                               classmethod(lambda cls, cfg=None: worker)):
            with app.app_context():
                reply, _vision = debug_analysis._ask(
                    {'error': "Element with locator '//span[...]' not found.", 'probe': {'ok': True}},
                    'x/y', [], tools=tools)
        self.assertEqual(tools.calls, [('find_elements', {'text': '日常运维'})])
        self.assertEqual(worker.ask.call_count, 3)
        self.assertEqual(reply['cause'], '定位失效')
        first = json.loads(worker.ask.call_args_list[0].args[2])
        self.assertIn('tool_required', first)
        second = json.loads(worker.ask.call_args_list[1].args[2])
        self.assertIn('tool_transcript', second)
        self.assertIn('hint', json.dumps(second['tool_transcript'], ensure_ascii=False))

    def test_ask_does_not_nudge_non_locator_failure(self):
        """缺库之类与页面无关的失败：模型直接给结论就收，不催它查页面。"""
        from unittest import mock

        from flask import Flask

        from app.services import oc_text

        class _Tools(object):
            available = True

            def run(self, name, args):
                raise AssertionError('不该调用工具')

            def trace(self):
                return []

        worker = mock.Mock()
        worker.ask.return_value = '{"error_meaning": "缺库", "cause": "缺 cv2", "fixes": []}'
        app = Flask(__name__)
        with mock.patch.object(oc_text.TextWorker, 'shared',
                               classmethod(lambda cls, cfg=None: worker)):
            with app.app_context():
                reply, _vision = debug_analysis._ask(
                    {'error': "ModuleNotFoundError: No module named 'cv2'", 'probe': {'ok': False}},
                    'x/y', [], tools=_Tools())
        self.assertEqual(worker.ask.call_count, 1)
        self.assertEqual(reply['cause'], '缺 cv2')

    def test_ask_retries_reasoning_stream_glitch(self):
        """4router 推理模型偶尔先推 reasoning-delta（opencode 报 reasoning part ... not found）：原样重发一次。"""
        from unittest import mock

        from flask import Flask

        from app.services import oc_text

        class _Tools(object):
            available = True

            def run(self, name, args):
                return {'ok': True}

            def trace(self):
                return []

        worker = mock.Mock()
        worker.ask.side_effect = [
            RuntimeError('模型返回错误：{\'name\': \'UnknownError\', \'data\': {\'message\': \'"reasoning part rs_abc:0 not found"\'}}'),
            '{"tool": "find_elements", "args": {"text": "日常运维"}}',
            '{"error_meaning": "x", "cause": "定位失效", "fixes": []}',
        ]
        app = Flask(__name__)
        with mock.patch.object(oc_text.TextWorker, 'shared',
                               classmethod(lambda cls, cfg=None: worker)):
            with app.app_context():
                reply, _vision = debug_analysis._ask({}, 'x/y', [], tools=_Tools())
        self.assertEqual(worker.ask.call_count, 3)
        self.assertEqual(reply['cause'], '定位失效')

    def test_progress_updates_running_analysis_only(self):
        (self.debug_dir / 'analysis.json').write_text(
            json.dumps({'status': 'running', 'progress': ''}), encoding='utf-8')
        debug_analysis._progress(self.debug_dir, '正在查看当前页面上的元素…')
        data = json.loads((self.debug_dir / 'analysis.json').read_text(encoding='utf-8'))
        self.assertEqual(data['progress'], '正在查看当前页面上的元素…')
        (self.debug_dir / 'analysis.json').write_text(
            json.dumps({'status': 'done', 'progress': ''}), encoding='utf-8')
        debug_analysis._progress(self.debug_dir, '不该覆盖')
        data = json.loads((self.debug_dir / 'analysis.json').read_text(encoding='utf-8'))
        self.assertEqual(data['progress'], '')


class AnalysisBrevityTest(unittest.TestCase):
    """面板只露三行：报错什么意思、为什么失败、怎么改。

    真实事故：模型给了一段 200 字的推理 + 6 条依据（其中 3 条是界面上已经显示着的
    报错原文和脚本行）+ 3 条带解释的建议，用户滚一屏才看完，其中大半是重复信息。
    提示词里写了 40 字上限，模型没照做——所以长度必须由代码兜住。
    """

    ERROR = ('InvalidElementStateException: Message: invalid element state: '
             'Element is not currently interactable and may not be manipulated')

    def _reply(self, **extra):
        data = {
            'category': '元素状态',
            'verdict': 'script',
            'detail': '编辑弹窗已打开，但定位到的输入框不可交互（疑似命中隐藏残留）。'
                      '报错是 InvalidElementStateException，不是 not found，说明确实定位到了。'
                      '紧接着的 Wait Until Element Is Enabled 立即通过，整个步骤仅 518ms。',
            'reason': '序号型变量在新增与编辑两个弹窗之间复用，命中了旧弹窗残留的隐藏 input，'
                      '而不是当前编辑弹窗里的「网元IP」框。',
            'evidence': [
                self.ERROR,
                'Wait Until Element Is Enabled    ${拓扑管理输入框2}    10s',
                '{"no": 10, "name": "修改网元地址", "status": "failed", "ms": 518}',
                '这一步只花了 518ms，等待没有真正生效',
                '截图里还留着「保存成功」提示',
                '多余的第五条依据',
            ],
            'fixes': [
                {'label': '重新录制网元IP输入框的定位', 'where': 'case.robot:104',
                 'before': '    Input Text    ${拓扑管理输入框2}    192.168.251.66', 'after': '',
                 'advice': '用编辑弹窗里唯一可见的那个框，不要沿用新增弹窗的序号变量'},
                {'label': '等提示消失再点编辑', 'where': '', 'before': '', 'after': '',
                 'advice': '旧弹层没清干净时点编辑，容易又命中残留'},
                {'label': '第三条不该出现', 'where': '', 'before': '', 'after': '',
                 'advice': ''},
            ],
            'confidence': 'high',
        }
        data.update(extra)
        return data

    def test_long_fields_are_clipped(self):
        item = debug_analysis._normalize(self._reply(), self.ERROR)
        self.assertLessEqual(len(item['error_meaning']), debug_analysis.LIMIT_ERROR_MEANING)
        self.assertLessEqual(len(item['cause']), debug_analysis.LIMIT_CAUSE)
        # 旧字段与新字段同源：老页面、老记录都还能读到内容。
        self.assertEqual(item['error_meaning'], item['detail'])
        self.assertEqual(item['cause'], item['reason'])
        self.assertEqual(len(item['evidence']), debug_analysis.LIMIT_EVIDENCE)
        self.assertEqual(len(item['fixes']), debug_analysis.LIMIT_FIXES)
        self.assertLessEqual(len(item['fixes'][0]['label']), debug_analysis.LIMIT_LABEL)
        self.assertLessEqual(len(item['fixes'][0]['advice']), debug_analysis.LIMIT_ADVICE)

    def test_evidence_that_ui_already_shows_is_dropped(self):
        """报错原文、脚本行、步骤 JSON 都在界面上，留着的只有「518ms 等待没生效」这类新信息。"""
        item = debug_analysis._normalize(self._reply(), self.ERROR)
        joined = ' | '.join(item['evidence'])
        self.assertNotIn('InvalidElementStateException', joined)
        self.assertNotIn('Wait Until Element Is Enabled', joined)
        self.assertNotIn('"no": 10', joined)
        self.assertIn('518ms', joined)
        self.assertIn('保存成功', joined)

    def test_clip_breaks_at_sentence_end(self):
        text = '第一步先看报错类型。第二步再核对定位是否指到当前弹窗里的那个框。'
        clipped = debug_analysis._clip(text, 14)
        self.assertTrue(clipped.endswith('。'), clipped)
        self.assertLessEqual(len(clipped), 14)

    def test_clip_never_exceeds_limit(self):
        text = '没有标点的一句话' * 20
        self.assertLessEqual(len(debug_analysis._clip(text, 30)), 30)


class FinalizeStateTest(unittest.TestCase):
    """进程被杀/超时退出时由父进程补 state.json 终态，不能让它永远停在 running。"""

    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(prefix='rd-fin-'))
        self.addCleanup(shutil.rmtree, self.dir, True)
        (self.dir / 'case.robot').write_text(ROBOT_CASE, encoding='utf-8')
        self.dbg = rundebug.DebugRun('t-fin', self.dir,
                                     {'file': 'case.robot', 'title': '调试目标用例'},
                                     self.dir / 'run').prepare(mode='run')

    def _raw(self):
        return json.loads((self.dbg.dir / 'state.json').read_text(encoding='utf-8'))

    def test_stop_and_timeout_finalize_active_state(self):
        raw = self._raw()
        raw.update({'status': 'running', 'index': 1})
        raw['steps'][1]['status'] = 'running'
        (self.dbg.dir / 'state.json').write_text(json.dumps(raw, ensure_ascii=False), encoding='utf-8')
        self.assertTrue(rundebug.finalize_state(self.dbg.dir, 'timeout', '执行超时', mark_current_failed=True))
        got = self._raw()
        self.assertEqual(got['status'], 'timeout')
        self.assertEqual(got['error'], '执行超时')
        self.assertEqual(got['browser'], 'closed')
        self.assertEqual(got['steps'][1]['status'], 'failed')
        self.assertEqual(got['steps'][1]['error'], '执行超时')
        self.assertTrue(got.get('finished_at'))
        self.assertIsNotNone(got.get('elapsed_ms'))

    def test_state_snapshot_carries_timing(self):
        raw = self._raw()
        raw.update({'status': 'done', 'finished_at': '2026-12-17 18:24:14',
                    'elapsed_ms': 12345})
        (self.dbg.dir / 'state.json').write_text(json.dumps(raw, ensure_ascii=False), encoding='utf-8')
        snapshot = self.dbg.state()
        self.assertEqual(snapshot['elapsed_ms'], 12345)
        self.assertEqual(snapshot['finished_at'], '2026-12-17 18:24:14')

    def test_state_snapshot_carries_stage_trace(self):
        """测试报告的「前置 / 后置」靠快照里的 stage_trace：阶段名、耗时、被忽略的失败。"""
        raw = self._raw()
        raw['stage_trace'] = [{
            'stage': 'suite_setup', 'name': '打开浏览器并登录网管2', 'status': 'PASS', 'ms': 31547,
            'issues': [{'keyword': 'Match Gaps', 'status': 'FAIL', 'message': 'No keyword',
                        'ignored': True, 'count': 49}],
        }]
        (self.dbg.dir / 'state.json').write_text(json.dumps(raw, ensure_ascii=False), encoding='utf-8')
        trace = self.dbg.state()['stage_trace']
        self.assertEqual(trace[0]['stage'], 'suite_setup')
        self.assertEqual(trace[0]['ms'], 31547)
        self.assertEqual(trace[0]['issues'][0]['keyword'], 'Match Gaps')
        self.assertTrue(trace[0]['issues'][0]['ignored'])

    def test_state_snapshot_stage_trace_defaults_to_empty(self):
        self.assertEqual(self.dbg.state()['stage_trace'], [])

    def test_terminal_state_is_not_overwritten(self):
        raw = self._raw()
        raw['status'] = 'done'
        (self.dbg.dir / 'state.json').write_text(json.dumps(raw, ensure_ascii=False), encoding='utf-8')
        self.assertFalse(rundebug.finalize_state(self.dbg.dir, 'timeout', '迟到的超时'))
        self.assertEqual(self._raw()['status'], 'done')

    def test_phase_reads_raw_status_only(self):
        self.assertEqual('starting', self.dbg.phase())
        raw = self._raw()
        raw['status'] = 'paused'
        (self.dbg.dir / 'state.json').write_text(json.dumps(raw, ensure_ascii=False), encoding='utf-8')
        self.assertEqual('paused', self.dbg.phase())

    def test_read_failure_keeps_last_good_snapshot(self):
        """state.json 偶发读不到时不能把状态打回 starting：前端拿它切调试栏收起/展开，
        状态抖一拍就会让被测浏览器窗口在两个尺寸之间来回跳。"""
        raw = self._raw()
        raw.update({'status': 'running', 'current': 2, 'index': 1})
        (self.dbg.dir / 'state.json').write_text(json.dumps(raw, ensure_ascii=False), encoding='utf-8')
        self.assertEqual('running', self.dbg.state()['status'])
        # 模拟 listener 正在原子重写：读到坏 JSON（重试三次都失败）。
        (self.dbg.dir / 'state.json').write_text('{"status": "run', encoding='utf-8')
        snapshot = self.dbg.state()
        self.assertEqual('running', snapshot['status'])
        self.assertEqual(2, snapshot['current'])
        self.assertEqual(1, snapshot['index'])
        self.assertEqual('running', self.dbg.phase())
        # 读失败时返回的是副本：调用方改它不该污染下一次兜底。
        snapshot['status'] = 'done'
        self.assertEqual('running', self.dbg.state()['status'])

    def test_read_failure_without_history_still_falls_back_to_starting(self):
        fresh = rundebug.DebugRun('t-fin2', self.dir, {}, self.dir / 'run')
        fresh.dir.mkdir(parents=True, exist_ok=True)
        (fresh.dir / 'state.json').write_text('not json', encoding='utf-8')
        self.assertEqual('starting', fresh.state()['status'])

    def test_missing_state_file_returns_false(self):
        shutil.rmtree(self.dbg.dir, ignore_errors=True)
        self.assertFalse(rundebug.finalize_state(self.dbg.dir, 'stopped'))


class FailureProbeTest(unittest.TestCase):
    """失败瞬间探测：原定位提取、策略解析、probe.json 落盘。

    不真起 robot/Selenium：直接喂 listener 回调与假 driver，验证探测只读、可降级。
    """

    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(prefix='rd-probe-'))
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.state = {
            'status': 'running', 'index': 0, 'total': 1, 'current': None,
            'steps': [{'no': 1, 'name': 'Click Element', 'lineno': 3,
                       'text': 'Click Element    xpath://button[@id="save"]',
                       'status': 'pending', 'ms': None, 'error': None}],
            'error': None, 'file': 'case.robot', 'workspace': str(self.dir),
        }
        (self.dir / 'state.json').write_text(json.dumps(self.state, ensure_ascii=False), encoding='utf-8')
        (self.dir / 'case.robot').write_text(
            '*** Test Cases ***\n目标\n    Click Element    xpath://button[@id="save"]\n',
            encoding='utf-8')
        (self.dir / 'control.json').write_text(
            json.dumps({'mode': 'run', 'rev': 5, 'stop': False, 'breaks': []}), encoding='utf-8')
        os.environ['AUTOCASE_DEBUG_DIR'] = str(self.dir)
        self.addCleanup(os.environ.pop, 'AUTOCASE_DEBUG_DIR', None)
        spec = importlib.util.spec_from_file_location(
            'rf_debug_listener_probe_test', Path(rundebug.__file__).with_name('RfDebugListener.py'))
        self.module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.module)
        self.listener = self.module.RfDebugListener()

    def _probe(self):
        return json.loads((self.dir / 'probe.json').read_text(encoding='utf-8'))

    def test_locator_from_error_keeps_inner_quotes(self):
        msg = "Element with locator 'xpath://button[text()='登录']' not found."
        self.assertEqual(self.module._locator_from_error(msg),
                         "xpath://button[text()='登录']")

    def test_parse_locator_prefix_and_implicit_strategy(self):
        parse = self.module._parse_locator
        self.assertEqual(parse('xpath://a'), ('xpath', '//a'))
        self.assertEqual(parse('xpath=//a'), ('xpath', '//a'))
        self.assertEqual(parse('//a'), ('xpath', '//a'))
        self.assertEqual(parse('css:.a'), ('css', '.a'))
        self.assertEqual(parse('.a'), ('css', '.a'))
        self.assertEqual(parse('partial link:登录')[0], 'partial link')
        self.assertIsNone(parse('dom:x')[0])

    def test_probe_uses_error_locator_and_records_matches(self):
        calls = []
        result = {
            'count': 1,
            'matches': [{'tag': 'button', 'text': '保存', 'role': '', 'name': '保存',
                         'visible': True, 'enabled': True, 'covered': False, 'covered_by': ''}],
            'page': {'url': 'http://a/', 'title': 'A'},
        }

        class _Driver(object):
            def execute_script(self, script, *args):
                calls.append(args)
                return result

        self.listener._driver = lambda: _Driver()
        self.listener._probe("Element with locator 'xpath://button[@id=\"save\"]' not found.")
        data = self._probe()
        self.assertTrue(data['ok'])
        self.assertEqual(data['source'], 'error')
        self.assertEqual(data['count'], 1)
        self.assertEqual(data['matches'][0]['text'], '保存')
        self.assertEqual(data['page']['url'], 'http://a/')
        self.assertEqual(calls[0][0], 'xpath')
        self.assertEqual(calls[0][1], '//button[@id="save"]')

    def test_probe_falls_back_to_source_step_when_error_lacks_locator(self):
        self.listener._driver = lambda: type('D', (), {
            'execute_script': lambda self, script, *args: {'count': 0, 'matches': [], 'page': {}}})()
        self.listener._probe('stale element reference: element is not attached')
        data = self._probe()
        self.assertTrue(data['ok'])
        self.assertEqual(data['source'], 'source')
        self.assertEqual(data['locator'], 'xpath://button[@id="save"]')
        self.assertEqual(data['file'], 'case.robot')
        self.assertEqual(data['line'], 3)
        self.assertEqual(data['count'], 0)

    def test_probe_without_driver_marks_not_ok(self):
        self.listener._driver = lambda: None
        self.listener._probe("Element with locator 'xpath://x' not found.")
        data = self._probe()
        self.assertFalse(data['ok'])
        self.assertIn('驱动', data['error'])

    def test_probe_refuses_when_browser_gone(self):
        self.listener._probe('session deleted as the browser has closed')
        data = self._probe()
        self.assertFalse(data['ok'])
        self.assertIn('浏览器', data['error'])

    def test_failed_step_triggers_probe_before_gate(self):
        probed = []
        self.listener._probe = lambda message, include_step=True: probed.append((message, include_step))
        self.listener._gate = lambda **kwargs: False
        self.listener.start_keyword('Click Element', {'type': 'Keyword'})
        self.listener.end_keyword('Click Element', {'type': 'Keyword', 'status': 'FAIL'})
        self.assertEqual(len(probed), 1)
        self.assertTrue(probed[0][1], '普通步骤失败要允许从顶层步骤行找定位')

    def test_setup_failure_probe_does_not_use_step_row(self):
        probed = []
        self.listener._probe = lambda message, include_step=True: probed.append((message, include_step))
        self.listener._gate = lambda **kwargs: False
        self.listener.start_keyword('打开页面', {'type': 'Setup'})
        self.listener.end_keyword('打开页面', {'type': 'Setup', 'status': 'FAIL'})
        self.assertEqual(len(probed), 1)
        self.assertFalse(probed[0][1], '前置没占步骤号，不能拿第一步文本去解析')

    def _reload_listener(self):
        spec = importlib.util.spec_from_file_location(
            'rf_debug_listener_probe_test2', Path(rundebug.__file__).with_name('RfDebugListener.py'))
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        self.module = module
        return module.RfDebugListener()

    def test_inner_keyword_failure_falls_back_to_deepest_call_line(self):
        (self.dir / 'case.robot').write_text(
            '*** Test Cases ***\n目标\n    查询日志\n\n*** Keywords ***\n查询日志\n'
            '    Click Element    xpath://button[@id="save"]\n', encoding='utf-8')
        (self.dir / 'keywords.json').write_text(
            json.dumps(rundebug.parse_robot_keywords(self.dir / 'case.robot', root=self.dir),
                       ensure_ascii=False), encoding='utf-8')
        state = dict(self.state)
        state['steps'] = [{'no': 1, 'name': '查询日志', 'lineno': 3, 'text': '查询日志',
                           'status': 'pending', 'ms': None, 'error': None}]
        (self.dir / 'state.json').write_text(json.dumps(state, ensure_ascii=False), encoding='utf-8')
        listener = self._reload_listener()
        listener._driver = lambda: type('D', (), {
            'execute_script': lambda self, script, *args: {
                'count': 1, 'matches': [{'visible': True}], 'page': {}}})()
        listener.start_keyword('查询日志', {'type': 'Keyword'})
        listener.start_keyword('Click Element', {'type': 'Keyword'})
        listener._gate = lambda **kwargs: False
        listener.end_keyword('Click Element', {'type': 'Keyword', 'status': 'FAIL'})
        listener.end_keyword('查询日志', {'type': 'Keyword', 'status': 'FAIL'})
        data = self._probe()
        self.assertTrue(data['ok'])
        self.assertEqual(data['source'], 'source')
        self.assertEqual(data['locator'], 'xpath://button[@id="save"]')
        self.assertEqual(data['line'], 7)

    def test_best_failed_call_prefers_deepest_then_latest(self):
        self.listener._failed_calls = [(2, 1, 'a', 7, 'Click Element'),
                                       (1, 2, 'a', 3, '查询日志')]
        self.assertEqual(self.listener._best_failed_call()[:2], (2, 1))
        self.listener._failed_calls.append((2, 3, 'a', 8, 'Click Element'))
        self.assertEqual(self.listener._best_failed_call()[:2], (2, 3))
        self.listener._failed_calls = []
        self.assertIsNone(self.listener._best_failed_call())

    def test_strip_named_locator_argument(self):
        strip = self.module.RfDebugListener._strip_named_locator
        self.assertEqual(strip('locator=xpath://a'), 'xpath://a')
        self.assertEqual(strip('LOCATOR=${定位}'), '${定位}')
        self.assertEqual(strip('LOCATOR = ${定位}'), '${定位}')
        self.assertEqual(strip('xpath://a'), 'xpath://a')
        self.assertEqual(strip(''), '')

    def test_capture_locator_arg_reads_first_or_named_argument(self):
        self.listener._resolve_variable_arg = lambda text: 'RESOLVED:' + text
        capture = self.listener._capture_locator_arg
        self.assertEqual(capture({'args': ['${定位}', '5s']}), 'RESOLVED:${定位}')
        self.assertEqual(capture({'args': ['timeout=5s', 'locator=${定位}']}), 'RESOLVED:${定位}')
        self.assertEqual(capture({'args': []}), '')
        self.assertEqual(capture({}), '')
        self.assertEqual(capture({'args': [123]}), '')

    def test_resolve_variable_arg_skips_plain_and_unresolved_text(self):
        resolve = self.listener._resolve_variable_arg
        self.assertEqual(resolve('xpath://button[@id="save"]'), 'xpath://button[@id="save"]')
        self.assertEqual(resolve(''), '')
        # 当前后端环境没装 robot：变量没上下文解析不出，必须返回空串而不是瞎猜
        self.assertEqual(resolve('${未定义变量}'), '')

    def test_resolve_variable_arg_uses_runtime_variables(self):
        import types
        fake = types.ModuleType('robot')
        libs = types.ModuleType('robot.libraries')
        builtin_mod = types.ModuleType('robot.libraries.BuiltIn')

        class _BuiltIn(object):
            def replace_variables(self, text):
                if '${未定义}' in text:
                    raise RuntimeError('variable not found')
                return {
                    '${定位}': 'xpath://button[@id="go"]',
                    'prefix-${定位}': 'prefix-xpath://a',
                    '${嵌套}': '${仍残留}',
                }.get(text, text)

        builtin_mod.BuiltIn = _BuiltIn
        libs.BuiltIn = builtin_mod
        fake.libraries = libs
        keys = ('robot', 'robot.libraries', 'robot.libraries.BuiltIn')
        saved = {key: sys.modules.get(key) for key in keys}
        sys.modules['robot'] = fake
        sys.modules['robot.libraries'] = libs
        sys.modules['robot.libraries.BuiltIn'] = builtin_mod
        try:
            resolve = self.listener._resolve_variable_arg
            self.assertEqual(resolve('${定位}'), 'xpath://button[@id="go"]')
            self.assertEqual(resolve('prefix-${定位}'), 'prefix-xpath://a')
            self.assertEqual(resolve('${未定义}'), '')
            self.assertEqual(resolve('${嵌套}'), '', '替换后仍残留变量标记时丢弃')
        finally:
            for key, old in saved.items():
                if old is None:
                    sys.modules.pop(key, None)
                else:
                    sys.modules[key] = old

    def test_probe_prefers_runtime_locator_when_error_lacks_locator(self):
        (self.dir / 'case.robot').write_text(
            '*** Test Cases ***\n目标\n    查询日志\n\n*** Keywords ***\n查询日志\n'
            '    Click Element    ${首行配置按钮}\n', encoding='utf-8')
        (self.dir / 'keywords.json').write_text(
            json.dumps(rundebug.parse_robot_keywords(self.dir / 'case.robot', root=self.dir),
                       ensure_ascii=False), encoding='utf-8')
        state = dict(self.state)
        state['steps'] = [{'no': 1, 'name': '查询日志', 'lineno': 3, 'text': '查询日志',
                           'status': 'pending', 'ms': None, 'error': None}]
        (self.dir / 'state.json').write_text(json.dumps(state, ensure_ascii=False), encoding='utf-8')
        listener = self._reload_listener()
        listener._resolve_variable_arg = lambda text: (
            '//tbody/tr[1]/td[11]//i[contains(@class,"mdi-tune-vertical-variant")]'
            if text == '${首行配置按钮}' else '')
        calls = []

        class _Driver(object):
            def execute_script(self, script, *args):
                calls.append(args)
                return {'count': 0, 'matches': [], 'page': {'url': 'http://a/'}}

        listener._driver = lambda: _Driver()
        listener._gate = lambda **kwargs: False
        listener.start_keyword('查询日志', {'type': 'Keyword'})
        listener.start_keyword('Click Element', {'type': 'Keyword', 'args': ['${首行配置按钮}']})
        listener.end_keyword('Click Element', {'type': 'Keyword', 'status': 'FAIL'})
        listener.end_keyword('查询日志', {'type': 'Keyword', 'status': 'FAIL'})
        data = self._probe()
        self.assertTrue(data['ok'])
        self.assertEqual(data['source'], 'source')
        self.assertEqual(data['locator'],
                         '//tbody/tr[1]/td[11]//i[contains(@class,"mdi-tune-vertical-variant")]')
        self.assertEqual(data['line'], 7)
        self.assertEqual(calls[0][0], 'xpath')
        self.assertEqual(data['count'], 0)

    def _variable_step_listener(self, resolver):
        state = dict(self.state)
        state['steps'][0]['text'] = 'Click Element    ${首行按钮}'
        (self.dir / 'state.json').write_text(json.dumps(state, ensure_ascii=False), encoding='utf-8')
        (self.dir / 'case.robot').write_text(
            '*** Test Cases ***\n目标\n    Click Element    ${首行按钮}\n', encoding='utf-8')
        listener = self._reload_listener()
        listener._resolve_variable_arg = resolver
        listener._driver = lambda: type('D', (), {
            'execute_script': lambda self, script, *args: {'count': 0, 'matches': [], 'page': {}}})()
        return listener

    def test_probe_resolves_variable_from_source_when_runtime_missing(self):
        listener = self._variable_step_listener(
            lambda text: 'xpath://button[@id="go"]' if text == '${首行按钮}' else '')
        listener._probe('stale element reference: element is not attached')
        data = self._probe()
        self.assertTrue(data['ok'])
        self.assertEqual(data['source'], 'source')
        self.assertEqual(data['locator'], 'xpath://button[@id="go"]')
        self.assertEqual(data['file'], 'case.robot')
        self.assertEqual(data['line'], 3)

    def test_probe_skips_unresolvable_variable_source_line(self):
        listener = self._variable_step_listener(lambda text: '')
        listener._probe('stale element reference: element is not attached')
        data = self._probe()
        self.assertFalse(data['ok'])
        self.assertIn('未能确定失败步骤的定位', data['error'])


class DebugTagTest(unittest.TestCase):
    """诊断标签：探测事实优先、模型分类兜底；探测包随 packet / state 传递。"""

    def test_tag_from_probe_facts(self):
        tag = debug_analysis._tag_of
        self.assertEqual(tag({'ok': True, 'count': 0}, '其它'), ('定位未找到', 'locator'))
        self.assertEqual(tag({'ok': True, 'count': 2}, ''), ('定位不唯一', 'locator'))
        self.assertEqual(tag({'ok': True, 'count': 1, 'matches': [{'visible': False}]}, ''),
                         ('元素不可见', 'locator'))
        self.assertEqual(tag({'ok': True, 'count': 1, 'matches': [{'visible': True, 'covered': True}]}, ''),
                         ('元素被遮挡', 'locator'))
        self.assertEqual(tag({'ok': True, 'count': 1,
                              'matches': [{'visible': True, 'covered': False, 'enabled': False}]}, ''),
                         ('元素不可用', 'locator'))

    def test_tag_falls_back_to_category_when_probe_absent_or_failed(self):
        tag = debug_analysis._tag_of
        self.assertEqual(tag(None, '等待时序'), ('等待超时', 'timing'))
        self.assertEqual(tag({'ok': False, 'error': 'x'}, '断言过期'), ('断言不符', 'assert'))
        self.assertEqual(tag({'ok': True, 'count': 1,
                              'matches': [{'visible': True, 'covered': False, 'enabled': True}]},
                             '环境不可达'), ('环境不可达', 'env'))
        self.assertEqual(tag(None, ''), ('', ''))

    def test_probe_summary_is_compact(self):
        summary = debug_analysis._probe_summary({
            'ok': True, 'locator': 'xpath://x', 'source': 'error', 'count': 1,
            'matches': [{'tag': 'button'}], 'page': {'url': 'http://a/'},
            'file': 'case.robot', 'line': 3, 'at': 'now', 'error': '',
        })
        self.assertEqual(summary['count'], 1)
        self.assertNotIn('file', summary)
        self.assertIsNone(debug_analysis._probe_summary(None))

    def test_packet_and_debug_state_include_probe(self):
        d = Path(tempfile.mkdtemp(prefix='rd-probe-packet-'))
        self.addCleanup(shutil.rmtree, d, True)
        (d / 'case.robot').write_text(ANALYZE_CASE, encoding='utf-8')
        dbg = rundebug.DebugRun('t-probe', d, {'file': 'case.robot', 'title': '分析目标'},
                                d / 'run').prepare(mode='pause')
        state = json.loads((dbg.dir / 'state.json').read_text(encoding='utf-8'))
        state.update({'status': 'failed', 'error': "Element with locator 'xpath://x' not found."})
        (dbg.dir / 'state.json').write_text(json.dumps(state, ensure_ascii=False), encoding='utf-8')
        probe = {'ok': True, 'locator': 'xpath://x', 'count': 0, 'matches': [], 'page': {}}
        (dbg.dir / 'probe.json').write_text(json.dumps(probe, ensure_ascii=False), encoding='utf-8')
        self.assertEqual(dbg.state()['probe']['count'], 0)
        packet = debug_analysis._packet(dbg.dir, state)
        self.assertEqual(packet['probe']['locator'], 'xpath://x')


class DebugScrollTest(unittest.TestCase):
    """调试执行滚动：钩住 SeleniumLibrary 的元素查找，命中元素后滚进视口。"""

    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(prefix='rd-scroll-'))
        self.addCleanup(shutil.rmtree, self.dir, True)
        os.environ['AUTOCASE_DEBUG_DIR'] = str(self.dir)
        self.addCleanup(os.environ.pop, 'AUTOCASE_DEBUG_DIR', None)
        spec = importlib.util.spec_from_file_location(
            'rf_debug_listener_scroll_test',
            Path(rundebug.__file__).with_name('RfDebugListener.py'))
        self.module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.module)
        self.listener = self.module.RfDebugListener()

    def _library(self, result):
        calls = []

        class Driver(object):
            def execute_script(self, script, *args):
                calls.append((script, args))
                return True

        class Finder(object):
            def __init__(self):
                self.seen = []

            def find(self, *args, **kwargs):
                self.seen.append((args, kwargs))
                return result

        finder = Finder()
        lib = type('Lib', (), {'_element_finder': finder, 'driver': Driver()})()
        return lib, finder, calls

    def test_hook_scrolls_found_element_and_keeps_return(self):
        element = object()
        lib, finder, calls = self._library(element)
        self.listener._selenium_library = lambda: lib
        self.listener._hook_scroll()
        returned = finder.find('xpath://button', tag='button')
        self.assertIs(returned, element)
        self.assertEqual(finder.seen, [(('xpath://button',), {'tag': 'button'})])
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0][0], self.module.SCROLL_JS)
        self.assertEqual(calls[0][1], (element,))

    def test_hook_scrolls_only_first_when_list(self):
        first, second = object(), object()
        lib, finder, calls = self._library([first, second])
        self.listener._selenium_library = lambda: lib
        self.listener._hook_scroll()
        finder.find('xpath://li')
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0][1], (first,))

    def test_hook_installs_once(self):
        lib, finder, calls = self._library(object())
        self.listener._selenium_library = lambda: lib
        self.listener._hook_scroll()
        first = finder.find
        self.listener._scroll_hooked = False
        self.listener._hook_scroll()
        self.assertIs(finder.find, first)
        finder.find('xpath://a')
        self.assertEqual(len(calls), 1)

    def test_scroll_error_does_not_break_find(self):
        element = object()
        lib, finder, _ = self._library(element)

        class BadDriver(object):
            def execute_script(self, *args):
                raise RuntimeError('stale element')

        lib.driver = BadDriver()
        self.listener._selenium_library = lambda: lib
        self.listener._hook_scroll()
        self.assertIs(finder.find('xpath://a'), element)

    def test_hook_noop_without_library_or_finder(self):
        self.listener._selenium_library = lambda: None
        self.listener._hook_scroll()
        self.assertFalse(self.listener._scroll_hooked)
        self.listener._selenium_library = lambda: object()
        self.listener._hook_scroll()
        self.assertFalse(self.listener._scroll_hooked)

    def test_start_keyword_installs_hook(self):
        called = []
        self.listener._hook_scroll = lambda: called.append(1)
        self.listener._gate = lambda **kwargs: False
        self.listener.start_keyword('Log', {'type': 'Keyword'})
        self.assertEqual(called, [1])


class StepShotTest(unittest.TestCase):
    """步骤截图：顶层步骤闸门放行后、真正执行前留一张上一步稳定后的画面。"""

    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(prefix='rd-stepshot-'))
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.state = {
            'status': 'running', 'index': 0, 'total': 3, 'current': None,
            'steps': [{'no': n, 'name': '步骤%d' % n, 'lineno': n + 2,
                       'text': 'Log    x', 'status': 'pending', 'ms': None, 'error': None}
                      for n in (1, 2, 3)],
            'error': None, 'file': 'case.robot', 'workspace': str(self.dir),
        }
        (self.dir / 'state.json').write_text(json.dumps(self.state, ensure_ascii=False),
                                             encoding='utf-8')
        (self.dir / 'control.json').write_text(
            json.dumps({'mode': 'run', 'rev': 5, 'stop': False, 'breaks': []}), encoding='utf-8')
        os.environ['AUTOCASE_DEBUG_DIR'] = str(self.dir)
        self.addCleanup(os.environ.pop, 'AUTOCASE_DEBUG_DIR', None)
        spec = importlib.util.spec_from_file_location(
            'rf_debug_listener_stepshot_test', Path(rundebug.__file__).with_name('RfDebugListener.py'))
        self.module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.module)
        self.module.STEP_SHOT_SETTLE = 0
        self.listener = self.module.RfDebugListener()
        self.listener._hook_scroll = lambda: None
        self.saved = []

    def _driver(self):
        saved = self.saved

        class _Driver(object):
            def save_screenshot(self, path):
                saved.append(path)
                with open(path, 'wb') as fh:
                    fh.write(b'png')
                return True

        return _Driver()

    def test_first_step_does_not_take_shot_second_step_does(self):
        self.listener._driver = self._driver
        self.listener._gate = lambda **kwargs: True
        self.listener.start_keyword('步骤1', {'type': 'Keyword'})
        self.assertFalse((self.dir / 'shots').exists(), '第 1 步前没有上一步，不该截图')
        self.listener.end_keyword('步骤1', {'type': 'Keyword', 'status': 'PASS'})
        self.assertEqual(self.listener.index, 1)
        self.listener.start_keyword('步骤2', {'type': 'Keyword'})
        self.listener.end_keyword('步骤2', {'type': 'Keyword', 'status': 'PASS'})
        shot = self.dir / 'shots' / 'step-0001.png'
        self.assertTrue(shot.is_file(), '第 2 步开始前要截第 1 步完成后的画面')
        self.assertEqual(shot.read_bytes(), b'png')
        self.assertFalse(list(self.dir.glob('shots/*.tmp*')), '临时文件不能残留')

    def test_gate_stop_does_not_take_shot(self):
        self.listener._driver = self._driver
        self.listener._gate = lambda **kwargs: False
        self.listener.index = 1
        self.listener.start_keyword('步骤1', {'type': 'Keyword'})
        self.assertEqual(self.saved, [])

    def test_prune_keeps_last_five_shots(self):
        self.listener._driver = self._driver
        for n in range(1, 7):
            self.listener._step_shot(n)
        names = sorted(p.name for p in (self.dir / 'shots').glob('step-*.png'))
        self.assertEqual(names, ['step-%04d.png' % n for n in range(2, 7)])

    def test_missing_driver_and_errors_are_silent(self):
        self.listener._driver = lambda: None
        self.listener._step_shot(1)
        self.assertFalse((self.dir / 'shots').exists())

        class _BadDriver(object):
            def save_screenshot(self, path):
                raise RuntimeError('chrome died')

        self.listener._driver = lambda: _BadDriver()
        self.listener._step_shot(1)  # 不抛即可
        self.listener._gate = lambda **kwargs: True
        self.listener.index = 1
        self.listener.start_keyword('步骤2', {'type': 'Keyword'})  # 不阻断步骤

    def test_failure_branch_does_not_take_step_shot(self):
        self.listener._driver = self._driver
        self.listener._gate = lambda **kwargs: False
        self.listener._probe = lambda message, include_step=True: None
        self.listener.index = 1
        self.listener.start_keyword('步骤2', {'type': 'Keyword'})
        self.listener.end_keyword('步骤2', {'type': 'Keyword', 'status': 'FAIL'})
        self.assertFalse((self.dir / 'shots').exists(), '失败步沿用失败截图，不写步骤图')


class AnalysisShotTest(unittest.TestCase):
    """AI 分析只带一张失败瞬间截图：失败前步骤截图不再塞给模型。"""

    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix='rd-stepshot-ai-'))
        self.addCleanup(shutil.rmtree, self.root, True)
        self.folder = self.root / 'debug'
        (self.folder / 'shots').mkdir(parents=True)
        self.rf = self.root / 'rf-0'
        self.rf.mkdir()

    def _step_shot(self, no, data=b'png'):
        (self.folder / 'shots' / ('step-%04d.png' % no)).write_bytes(data)

    def _failure_shot(self, name='selenium-screenshot-1.png', data=b'png'):
        (self.rf / name).write_bytes(data)

    def _state(self, current=6, stage='', steps=None):
        steps = steps if steps is not None else [
            {'no': n, 'name': '步骤%d' % n} for n in range(1, 7)]
        return {'current': current, 'stage': stage, 'steps': steps,
                'error': 'boom', 'file': 'case.robot', 'workspace': str(self.root)}

    def test_only_failure_shot_even_if_step_shots_exist(self):
        for n in (1, 2, 4, 5, 6):
            self._step_shot(n)
        self._failure_shot()
        items = debug_analysis._analysis_shots(self.folder, self._state())
        self.assertEqual(len(items), 1)
        item = items[0]
        self.assertEqual((item['order'], item['kind'], item['step_no']), (1, 'failure', 6))
        self.assertEqual(item['label'], '失败瞬间')
        self.assertEqual(item['step_name'], '步骤6')
        self.assertTrue(item['path'].endswith('selenium-screenshot-1.png'))

    def test_stage_failure_marks_label_and_zero_step(self):
        self._failure_shot()
        items = debug_analysis._analysis_shots(
            self.folder, self._state(current=0, stage='suite_setup'))
        self.assertEqual(len(items), 1)
        self.assertIn('套件前置', items[0]['label'])
        self.assertEqual(items[0]['step_no'], 0)
        self.assertEqual(items[0]['step_name'], '')

    def test_step_shots_alone_are_not_sent(self):
        self._step_shot(2)
        items = debug_analysis._analysis_shots(self.folder, self._state())
        self.assertEqual(items, [])

    def test_empty_failure_shot_is_skipped(self):
        self._step_shot(2)
        self._failure_shot(data=b'')
        items = debug_analysis._analysis_shots(self.folder, self._state())
        self.assertEqual(items, [])

    def test_packet_screenshots_metadata_and_optional(self):
        self._step_shot(2)
        self._failure_shot()
        state = self._state()
        items = debug_analysis._analysis_shots(self.folder, state)
        packet = debug_analysis._packet(self.folder, state, items)
        self.assertEqual([s['kind'] for s in packet['screenshots']], ['failure'])
        self.assertEqual(packet['screenshots'][0]['order'], 1)
        self.assertEqual(packet['screenshots'][0]['step_no'], 6)
        self.assertNotIn('path', packet['screenshots'][0])
        self.assertNotIn('screenshots', debug_analysis._packet(self.folder, state))

    def test_shots_meta_uses_relative_paths(self):
        self._step_shot(2)
        self._failure_shot()
        items = debug_analysis._analysis_shots(self.folder, self._state())
        meta = debug_analysis._shots_meta(self.folder, items)
        self.assertEqual([m['path'] for m in meta], ['rf-0/selenium-screenshot-1.png'])

    def test_own_failure_shot_beats_rf_dir(self):
        """listener 自己留的 debug/shots/failure.png 优先于 rf-0 里的 Selenium 图。"""
        (self.folder / 'shots' / 'failure.png').write_bytes(b'own')
        self._failure_shot('selenium-screenshot-9.png')
        picked = debug_analysis._shots(self.folder)
        self.assertEqual(len(picked), 1)
        self.assertTrue(picked[0].endswith('shots/failure.png') or picked[0].endswith('shots\\failure.png'))

    def test_workspace_custom_screenshot_dir_is_reused(self):
        """项目把截图配到 ./screenshots/ 时：rf-0 没图，也要从工作区找最近的失败图。"""
        ws = self.root / 'workspace'
        (ws / 'screenshots').mkdir(parents=True)
        shot = ws / 'screenshots' / 'selenium-screenshot-888.png'
        shot.write_bytes(b'ws')
        self._failure_shot()
        (self.rf / 'selenium-screenshot-1.png').unlink()
        state = self._state()
        state['workspace'] = str(ws)
        (self.folder / 'state.json').write_text(json.dumps(state, ensure_ascii=False), encoding='utf-8')
        picked = debug_analysis._shots(self.folder)
        self.assertEqual(len(picked), 1)
        target = self.folder / 'shots' / 'failure.png'
        self.assertTrue(target.is_file(), '工作区外的失败图要复制进 debug/shots 才能给前端读')
        self.assertEqual(target.read_bytes(), b'ws')


class ToastCaptureTest(unittest.TestCase):
    """页面提示采集：install/fetch 脚本、时间线对齐、probe.json 落盘与 packet 透传。"""

    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(prefix='rd-toast-'))
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.state = {
            'status': 'running', 'index': 0, 'total': 2, 'current': None,
            'steps': [{'no': 1, 'name': '新增网元', 'lineno': 3, 'text': '新增网元',
                       'status': 'pending', 'ms': None, 'error': None},
                      {'no': 2, 'name': '点菜单', 'lineno': 4, 'text': '点菜单',
                       'status': 'pending', 'ms': None, 'error': None}],
            'error': None, 'file': 'case.robot', 'workspace': str(self.dir),
        }
        (self.dir / 'state.json').write_text(json.dumps(self.state, ensure_ascii=False), encoding='utf-8')
        (self.dir / 'control.json').write_text(
            json.dumps({'mode': 'run', 'rev': 5, 'stop': False, 'breaks': []}), encoding='utf-8')
        os.environ['AUTOCASE_DEBUG_DIR'] = str(self.dir)
        self.addCleanup(os.environ.pop, 'AUTOCASE_DEBUG_DIR', None)
        spec = importlib.util.spec_from_file_location(
            'rf_debug_listener_toast_test', Path(rundebug.__file__).with_name('RfDebugListener.py'))
        self.module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.module)
        self.listener = self.module.RfDebugListener()
        self.listener._hook_scroll = lambda: None

    def test_install_script_has_no_unreplaced_placeholder(self):
        script = self.module.TOAST_INSTALL_JS.replace('__TOAST_MAX__', '20')
        self.assertNotIn('__TOAST_MAX__', script)
        self.assertIn('MutationObserver', script)

    def test_hook_toast_only_when_driver_has_url(self):
        calls = []

        class _D(object):
            current_url = 'http://a/'

            def execute_script(self, script, *args):
                calls.append(script)

        self.listener._driver = lambda: _D()
        self.listener._hook_toast()
        self.assertTrue(self.listener._toast_hooked)
        self.assertGreaterEqual(len(calls), 1)
        self.listener._hook_toast()
        self.assertEqual(len(calls), 2, '不会对同一页面重复注入，也不会重复清空')

    def test_first_test_keeps_suite_setup_toasts_then_second_test_clears(self):
        """Suite Setup 里记下的提示（登录失败的 snackbar）不能被首个用例的清空动作抹掉。"""
        scripts = []

        class _D(object):
            current_url = 'http://a/'

            def execute_script(self, script, *args):
                scripts.append(script)

        self.listener._driver = lambda: _D()
        self.listener._toast_cleared = True       # Suite Setup 阶段首次注入时已经清过旧提示
        self.listener._toast_hooked = True
        self.listener._toast_url = 'http://a/'
        self.listener._timeline = [
            {'ts': 1000, 'step': 0, 'name': '拖动滑块完成拼图', 'stage': 'suite_setup'}]

        self.listener.start_test('用例1', {})
        self.listener._hook_toast()
        self.assertFalse(any('localStorage.removeItem' in s for s in scripts),
                         '首个用例开始时不能清掉前置阶段记下的提示')
        self.assertEqual(len(self.listener._timeline), 1, '前置阶段的时间线要保留给首用例对齐提示')
        self.assertIn('MutationObserver', scripts[-1])

        self.listener.start_test('用例2', {})
        self.listener._hook_toast()
        self.assertTrue(any('localStorage.removeItem' in s for s in scripts),
                        '后续用例仍要清掉上一轮残留的提示')
        self.assertEqual(self.listener._timeline, [])

    def test_suite_setup_toast_has_keyword_and_stage_without_step_no(self):
        """前置阶段弹出的提示不能算到当前失败步上：step_no 留空，带上 keyword/stage。"""
        self.listener.index = 1
        self.listener._test_started_ts = 5000
        self.listener._timeline = [
            {'ts': 1000, 'step': 0, 'name': '拖动滑块完成拼图', 'stage': 'suite_setup'}]
        items = self.listener._toasts_for_probe([
            {'text': '用户名或密码错误，请重试!', 'ts': 1500, 'cls': 'v-snackbar__content'}])
        self.assertIsNone(items[0]['step_no'])
        self.assertEqual(items[0]['keyword'], '拖动滑块完成拼图')
        self.assertEqual(items[0]['stage'], 'suite_setup')

        # 时间线被截断、找不到对应关键字时，也不能退回当前失败步号：
        # 关键字名退回 stage_trace 里的前置名称。
        self.listener._timeline = []
        self.listener.state['stage_trace'] = [
            {'stage': 'suite_setup', 'name': '打开浏览器并登录网管IMS', 'status': 'PASS', 'issues': []}]
        items = self.listener._toasts_for_probe([
            {'text': '用户名或密码错误，请重试!', 'ts': 1500, 'cls': 'v-snackbar__content'}])
        self.assertIsNone(items[0]['step_no'])
        self.assertEqual(items[0]['stage'], 'suite_setup')
        self.assertEqual(items[0]['keyword'], '打开浏览器并登录网管IMS')

    def test_fetch_toasts_returns_normalized_list(self):
        self.listener._toast_hooked = True
        self.listener._driver = lambda: type('D', (), {
            'execute_script': lambda self, script, *args: [
                {'text': ' 网元名称不可重复 ', 'ts': 1000, 'cls': 'el-message__content'},
                {'text': '', 'ts': 2000},
                {'text': '保存成功', 'ts': 3000, 'cls': ''}]})()
        items = self.listener._fetch_toasts()
        self.assertEqual([i['text'] for i in items], ['网元名称不可重复', '保存成功'])
        self.assertEqual(items[0]['ts'], 1000)

    def test_toasts_align_to_step_and_keyword(self):
        self.listener.index = 1
        self.listener._timeline = [
            {'ts': 1000, 'step': 1, 'name': '网元列表-新增网元'},
            {'ts': 2000, 'step': 1, 'name': 'Click Element'},
            {'ts': 5000, 'step': 2, 'name': '进入日志管理二级菜单'},
        ]
        items = self.listener._toasts_for_probe([
            {'text': '网元名称不可重复', 'ts': 2500, 'cls': ''},
        ])
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]['step_no'], 1)
        self.assertEqual(items[0]['keyword'], 'Click Element')
        self.assertTrue(items[0]['time'])
        self.assertEqual(items[0]['text'], '网元名称不可重复')

    def test_probe_writes_toasts_and_own_failure_shot_even_if_locator_unknown(self):
        saved = []

        class _Driver(object):
            def execute_script(self, script, *args):
                if 'MutationObserver' in script:
                    return True
                if 'JSON.stringify' in script or 'fetch' in script or 'return out' in script:
                    return [{'text': '网元名称不可重复', 'ts': 4000, 'cls': 'el-message'}]
                if 'localStorage.removeItem' in script:
                    return None
                return {'count': 0, 'matches': [], 'page': {}}

            def save_screenshot(self, path):
                saved.append(path)
                with open(path, 'wb') as fh:
                    fh.write(b'png')
                return True

        self.listener._toast_hooked = True
        self.listener._timeline = [{'ts': 3000, 'step': 1, 'name': 'Click Element'}]
        self.listener._driver = lambda: _Driver()
        self.listener._probe('stale element reference: element is not attached')
        data = json.loads((self.dir / 'probe.json').read_text(encoding='utf-8'))
        self.assertFalse(data['ok'])
        self.assertEqual(data['toasts'][0]['text'], '网元名称不可重复')
        self.assertEqual(data['toasts'][0]['step_no'], 1)
        self.assertTrue((self.dir / 'shots' / 'failure.png').is_file())
        self.assertEqual(len(saved), 1)

    def test_packet_and_probe_summary_include_toasts(self):
        probe = {'ok': True, 'locator': 'xpath://x', 'count': 0, 'matches': [], 'page': {},
                 'toasts': [{'text': '网元名称不可重复', 'time': '16:46:01', 'step_no': 1,
                             'keyword': 'Click Element'}]}
        summary = debug_analysis._probe_summary(probe)
        self.assertEqual(summary['toasts'][0]['text'], '网元名称不可重复')
        state = dict(self.state)
        state.update({'status': 'failed', 'current': 1, 'error': 'ElementNotInteractableException'})
        (self.dir / 'state.json').write_text(json.dumps(state, ensure_ascii=False), encoding='utf-8')
        (self.dir / 'probe.json').write_text(json.dumps(probe, ensure_ascii=False), encoding='utf-8')
        packet = debug_analysis._packet(self.dir, state)
        self.assertEqual(packet['toasts'][0]['text'], '网元名称不可重复')
        self.assertEqual(packet['probe']['toasts'][0]['step_no'], 1)



class NetworkCaptureTest(unittest.TestCase):
    """失败前最近接口请求：hook 脚本、probe.json 落盘、packet 透传给 AI。"""

    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(prefix='rd-net-'))
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.state = {
            'status': 'running', 'index': 0, 'total': 2, 'current': None,
            'steps': [{'no': 1, 'name': '新增网元', 'lineno': 3, 'text': '新增网元',
                       'status': 'pending', 'ms': None, 'error': None},
                      {'no': 2, 'name': '点菜单', 'lineno': 4, 'text': '点菜单',
                       'status': 'pending', 'ms': None, 'error': None}],
            'error': None, 'file': 'case.robot', 'workspace': str(self.dir),
        }
        (self.dir / 'state.json').write_text(json.dumps(self.state, ensure_ascii=False), encoding='utf-8')
        (self.dir / 'control.json').write_text(
            json.dumps({'mode': 'run', 'rev': 5, 'stop': False, 'breaks': []}), encoding='utf-8')
        os.environ['AUTOCASE_DEBUG_DIR'] = str(self.dir)
        self.addCleanup(os.environ.pop, 'AUTOCASE_DEBUG_DIR', None)
        spec = importlib.util.spec_from_file_location(
            'rf_debug_listener_net_test', Path(rundebug.__file__).with_name('RfDebugListener.py'))
        self.module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.module)
        self.listener = self.module.RfDebugListener()
        self.listener._hook_scroll = lambda: None

    def test_install_and_fetch_scripts_have_no_placeholders(self):
        install = (self.module.NET_INSTALL_JS.replace('__NET_TOKEN__', 'tok')
                   .replace('__NET_MAX__', '10').replace('__NET_BODY__', '300'))
        fetch = (self.module.NET_FETCH_JS.replace('__NET_TOKEN__', 'tok')
                 .replace('__NET_MAX__', '10').replace('__NET_BODY__', '300'))
        self.assertNotIn('__NET_TOKEN__', install)
        self.assertNotIn('__NET_MAX__', fetch)
        self.assertIn('XMLHttpRequest', install)
        self.assertIn('fetch', install)
        self.assertIn('return res.slice(-MAX)', fetch)

    def test_hook_network_injects_each_keyword_and_rotates_token_per_test(self):
        scripts = []

        class _D(object):
            current_url = 'http://a/'

            def execute_script(self, script, *args):
                scripts.append(script)

        self.listener._driver = lambda: _D()
        token1 = self.listener._net_token
        self.listener._hook_network()
        self.listener._hook_network()
        self.assertEqual(len(scripts), 2, '每个关键字都执行注入脚本（同 URL 刷新后也要重装）')
        self.assertIn(token1, scripts[0])
        self.listener.start_test('用例1', {})
        self.assertEqual(self.listener._net_token, token1, '首用例保留 Suite Setup 期间的记录')
        self.listener.start_test('用例2', {})
        self.assertNotEqual(self.listener._net_token, token1, '后续用例换 token，隔离上一轮请求')

    def test_hook_network_registers_cdp_for_new_documents(self):
        cdp_calls = []
        scripts = []

        class _D(object):
            current_url = 'http://a/'

            def execute_script(self, script, *args):
                scripts.append(script)

            def execute_cdp_cmd(self, cmd, params):
                cdp_calls.append((cmd, params))
                if cmd == 'Page.addScriptToEvaluateOnNewDocument':
                    return {'identifier': 'cdp-1'}
                return {}

        self.listener._driver = lambda: _D()
        self.listener._hook_network()
        self.assertEqual(cdp_calls[0][0], 'Page.addScriptToEvaluateOnNewDocument')
        self.assertIn(self.listener._net_token, cdp_calls[0][1]['source'])
        self.assertEqual(self.listener._net_cdp_id, 'cdp-1')
        # 同一 token 不重复注册，只做当前文档注入
        self.listener._hook_network()
        self.assertEqual(len(cdp_calls), 1)
        # 后续用例换 token：先摘旧脚本，再注册带新 token 的脚本
        self.listener.start_test('用例1', {})
        self.listener.start_test('用例2', {})
        self.listener._hook_network()
        self.assertEqual(cdp_calls[1][0], 'Page.removeScriptToEvaluateOnNewDocument')
        self.assertEqual(cdp_calls[1][1], {'identifier': 'cdp-1'})
        self.assertEqual(cdp_calls[2][0], 'Page.addScriptToEvaluateOnNewDocument')
        self.assertIn(self.listener._net_token, cdp_calls[2][1]['source'])

    def test_network_for_probe_normalizes_and_aligns_step(self):
        self.listener._net_token = 'tok'
        self.listener._net_hooked = True
        raw = []
        for i in range(12):
            raw.append({
                'method': 'get', 'url': 'example.test/api/%d' % i, 'status': 200 if i else 500,
                'ms': 12, 'pending': False, 'error': '', 'body': 'x' * 500, 'ts': 1000 + i,
            })
        raw.append({'method': 'POST', 'url': 'example.test/api/pending', 'status': 0,
                    'ms': None, 'pending': True, 'error': '', 'body': '', 'ts': 2000})
        raw[-1]['repeat'] = 3
        raw.append({'method': '', 'url': 'example.test/no-method', 'status': 200, 'ts': 2000})
        self.listener._driver = lambda: type('D', (), {
            'execute_script': lambda self, script, *args: raw})()
        self.listener.index = 1
        self.listener._timeline = [{'ts': 1000, 'step': 1, 'name': '新增网元'}]
        items = self.listener._network_for_probe()
        self.assertEqual(len(items), 10)
        # 最近 10 条：丢掉最前面的 3 条（含第 0~2 条），保留 pending 那条
        self.assertEqual(items[-1]['url'], 'example.test/api/pending')
        self.assertTrue(items[-1]['pending'])
        self.assertEqual(items[-1]['repeat'], 3)
        self.assertIsNone(items[-1]['ms'])
        self.assertNotIn('body', items[-1])
        first = items[0]
        self.assertEqual(first['method'], 'GET')
        self.assertEqual(first['step_no'], 1)
        self.assertEqual(first['keyword'], '新增网元')
        self.assertEqual(len(first['body']), 300)
        self.assertTrue(first['time'])

    def test_probe_writes_network_even_if_locator_unknown(self):
        network = [{'method': 'POST', 'url': 'example.test/api/save', 'status': 500,
                    'ms': 20, 'pending': False, 'error': '', 'body': '{"msg":"boom"}',
                    'time': '16:46:01', 'step_no': 1}]
        self.listener._network_for_probe = lambda: network
        self.listener._toasts_for_probe = lambda: []
        self.listener._failure_shot = lambda: ''
        self.listener._probe('stale element reference: element is not attached')
        data = json.loads((self.dir / 'probe.json').read_text(encoding='utf-8'))
        self.assertFalse(data['ok'])
        self.assertEqual(data['network'], network)

    def test_packet_includes_network_trimmed_and_prompt_mentions_it(self):
        network = []
        for i in range(12):
            network.append({'method': 'POST', 'url': 'example.test/api/%d' % i,
                            'status': 500 if i == 11 else 200, 'ms': 30,
                            'pending': False, 'error': '', 'body': 'y' * 500,
                            'time': '16:46:01', 'step_no': 2})
        probe = {'ok': True, 'locator': 'xpath://x', 'count': 0, 'matches': [], 'page': {},
                 'toasts': [], 'network': network}
        state = dict(self.state)
        state.update({'status': 'failed', 'current': 2, 'error': 'ElementNotFound'})
        (self.dir / 'state.json').write_text(json.dumps(state, ensure_ascii=False), encoding='utf-8')
        (self.dir / 'probe.json').write_text(json.dumps(probe, ensure_ascii=False), encoding='utf-8')
        packet = debug_analysis._packet(self.dir, state)
        self.assertEqual(len(packet['network']), 10)
        self.assertEqual(packet['network'][-1]['status'], 500)
        self.assertEqual(len(packet['network'][-1]['body']), 300)
        self.assertEqual(packet['network'][-1]['step_no'], 2)
        self.assertIn('`network`', debug_analysis.SYSTEM_PROMPT)


class NetworkHookBrowserTest(unittest.TestCase):
    """真实 Chromium 验证 hook：fetch/XHR 成功、500、断网、URL/正文脱敏、跨刷新保留。"""

    @classmethod
    def setUpClass(cls):
        from playwright.sync_api import sync_playwright
        cls.pw = sync_playwright().start()
        cls.browser = cls.pw.chromium.launch(headless=True)
        spec = importlib.util.spec_from_file_location(
            'rf_debug_listener_net_browser', Path(rundebug.__file__).with_name('RfDebugListener.py'))
        cls.module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cls.module)
        cls.token = 'browsertok'

    @classmethod
    def tearDownClass(cls):
        cls.browser.close()
        cls.pw.stop()

    def _page(self):
        page = self.browser.new_page()

        def handler(route):
            url = route.request.url
            if '/index.html' in url:
                route.fulfill(status=200, content_type='text/html',
                              body='<html><body>ok</body></html>')
            elif '/api/ok' in url:
                route.fulfill(status=200, content_type='application/json',
                              body=json.dumps({'total': 3, 'token': 'secret-token',
                                               'list': [1, 2, 3]}))
            elif '/api/err' in url:
                route.fulfill(status=500, content_type='application/json',
                              body='{"code":500,"msg":"boom"}')
            elif '/api/fail' in url:
                route.abort()
            elif '/api/long' in url:
                route.fulfill(status=200, content_type='application/json',
                              body=json.dumps({'data': ['x' * 400], 'msg': 'tail-marker'}))
            else:
                route.fulfill(status=200, content_type='text/plain', body='ok')

        page.route('**/*', handler)
        page.goto('http://example.test/index.html')
        return page

    def _scripts(self):
        install = (self.module.NET_INSTALL_JS.replace('__NET_TOKEN__', self.token)
                   .replace('__NET_MAX__', str(self.module.NETWORK_MAX))
                   .replace('__NET_BODY__', str(self.module.NETWORK_BODY_CHARS)))
        fetch = (self.module.NET_FETCH_JS.replace('__NET_TOKEN__', self.token)
                 .replace('__NET_MAX__', str(self.module.NETWORK_MAX))
                 .replace('__NET_BODY__', str(self.module.NETWORK_BODY_CHARS)))
        return install, fetch

    def test_captures_fetch_xhr_and_masks_sensitive_parts(self):
        page = self._page()
        install, fetch_js = self._scripts()
        try:
            page.evaluate(install)
            page.evaluate("""async () => {
              await fetch('/api/ok?token=abc&id=3');
              await fetch('/api/err');
              try { await fetch('/api/fail'); } catch (e) {}
              await new Promise((resolve) => {
                const x = new XMLHttpRequest();
                x.open('GET', '/api/xhr?password=xx');
                x.onloadend = resolve;
                x.send();
              });
            }""")
            page.wait_for_timeout(200)
            data = page.evaluate('() => {' + fetch_js + '}')
            self.assertEqual(len(data), 4)
            ok, err, fail, xhr = data
            self.assertEqual(ok['status'], 200)
            self.assertIn('/api/ok?token=***&id=3', ok['url'])
            self.assertIn('"token": "***"', ok['body'])
            self.assertNotIn('secret-token', ok['body'])
            self.assertEqual(err['status'], 500)
            self.assertIn('boom', err['body'])
            self.assertEqual(fail['status'], 0)
            self.assertFalse(fail['pending'])
            self.assertTrue(fail['error'])
            self.assertEqual(xhr['status'], 200)
            self.assertIn('/api/xhr?password=***', xhr['url'])
            self.assertEqual(xhr['body'], 'ok')
        finally:
            page.close()

    def test_merges_consecutive_identical_polling_requests(self):
        page = self._page()
        install, fetch_js = self._scripts()
        try:
            page.evaluate(install)
            page.evaluate("""async () => {
              for (let i = 0; i < 5; i++) { await fetch('/api/ok?poll=1'); }
            }""")
            page.wait_for_timeout(150)
            data = page.evaluate('() => {' + fetch_js + '}')
            self.assertEqual(len(data), 1)
            self.assertEqual(data[0]['status'], 200)
            self.assertEqual(data[0]['repeat'], 5)
            self.assertEqual(data[0]['url'].split('?')[0], 'example.test/api/ok')
        finally:
            page.close()

    def test_long_body_keeps_head_and_tail(self):
        page = self._page()
        install, fetch_js = self._scripts()
        try:
            page.evaluate(install)
            page.evaluate("""async () => {
              await fetch('/api/long');
            }""")
            page.wait_for_timeout(150)
            data = page.evaluate('() => {' + fetch_js + '}')
            body = data[0]['body']
            self.assertLessEqual(len(body), 300)
            self.assertIn('…', body)
            self.assertIn('tail-marker', body)
        finally:
            page.close()

    def test_keeps_last_ten_and_survives_reload(self):
        page = self._page()
        install, fetch_js = self._scripts()
        try:
            page.evaluate(install)
            page.evaluate("""async () => {
              for (let i = 0; i < 12; i++) { await fetch('/api/ok?n=' + i); }
            }""")
            data = page.evaluate('() => {' + fetch_js + '}')
            self.assertEqual(len(data), 10)
            self.assertIn('n=2', data[0]['url'])
            self.assertIn('n=11', data[-1]['url'])
            # 刷新后 window 上的 hook 丢了，重新注入同一 token：旧记录仍在且能继续追加
            page.reload()
            page.evaluate(install)
            page.evaluate("async () => { await fetch('/api/ok?n=after'); }")
            page.wait_for_timeout(100)
            data = page.evaluate('() => {' + fetch_js + '}')
            self.assertEqual(len(data), 10)
            self.assertIn('n=after', data[-1]['url'])
            self.assertIn('n=11', data[-2]['url'])
        finally:
            page.close()


class PickProtocolTest(unittest.TestCase):
    """调试页「拾取元素」：control.json 的 pick 字段、pick.json 状态机、候选生成。"""

    SNAP = {
        'tag': 'button', 'id': 'search-btn', 'text': '查询', 'name': '查询',
        'role': 'button', 'aria_label': '查询', 'placeholder': None, 'testid': None,
        'label': None, 'attr_name': None, 'class_raw': 'el-button primary', 'css': '#search-btn',
        '_mark': 'ac1234',
    }

    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(prefix='rd-pick-'))
        self.addCleanup(shutil.rmtree, self.dir, True)
        (self.dir / 'case.robot').write_text(ROBOT_CASE, encoding='utf-8')

    def _dbg(self):
        return rundebug.DebugRun('p1', self.dir, {'file': 'case.robot', 'title': '调试目标用例'},
                                 self.dir / 'run').prepare(mode='pause')

    def _control(self, dbg):
        return json.loads((dbg.dir / 'control.json').read_text(encoding='utf-8'))

    def test_pick_start_and_stop_write_control_without_bumping_rev(self):
        dbg = self._dbg()
        before = self._control(dbg)['rev']
        dbg.pick('start')
        ctrl = self._control(dbg)
        self.assertEqual(ctrl['pick']['on'], True)
        self.assertEqual(ctrl['pick']['id'], 1)
        self.assertEqual(ctrl['rev'], before, '拾取不是放行命令，不能动 rev')
        self.assertEqual(dbg.state()['pick']['phase'], 'waiting')
        dbg.pick('stop')
        self.assertEqual(self._control(dbg)['pick']['on'], False)
        self.assertFalse((dbg.state().get('pick') or {}).get('on'))

    def test_step_turns_pick_off(self):
        dbg = self._dbg()
        dbg.pick('start')
        dbg.control('step')
        ctrl = self._control(dbg)
        self.assertFalse(ctrl['pick']['on'])
        self.assertEqual(ctrl['rev'], 2)
        self.assertFalse((dbg.state().get('pick') or {}).get('on'))

    def test_unknown_pick_action_rejected(self):
        dbg = self._dbg()
        with self.assertRaises(rundebug.DebugError):
            dbg.pick('whatever')

    def test_snap_generates_specs_once_and_done_returns_ranked_candidates(self):
        dbg = self._dbg()
        dbg.pick('start')
        # listener 写回点击快照。
        (dbg.dir / 'pick.json').write_text(json.dumps({
            'id': 1, 'step': 1, 'phase': 'snap', 'snap': self.SNAP,
            'at': '2026-01-01 00:00:00'}, ensure_ascii=False), encoding='utf-8')
        state = dbg.state()
        self.assertEqual(state['pick']['phase'], 'snap')
        specs = json.loads((dbg.dir / 'pick_specs.json').read_text(encoding='utf-8'))
        self.assertEqual(specs['id'], 1)
        self.assertEqual(specs['mark'], 'ac1234')
        kinds = [s['kind'] for s in specs['specs']]
        self.assertIn('rf_id', kinds)
        self.assertTrue(all(k.startswith('rf_') for k in kinds), kinds)
        # 幂等：再读一次不改规格文件。
        mtime = (dbg.dir / 'pick_specs.json').stat().st_mtime_ns
        dbg.state()
        self.assertEqual((dbg.dir / 'pick_specs.json').stat().st_mtime_ns, mtime)
        # listener 计数写回。
        counted = [
            {'kind': 'rf_id', 'desc': 'rf id:search-btn', 'count': 1, 'relation': 'self',
             'spec': {'kind': 'rf_id', 'desc': 'rf id:search-btn', 'method': 'locator',
                      'args': ["xpath=//*[@id='search-btn']"]}},
            {'kind': 'rf_xpath', 'desc': "rf xpath://button[normalize-space(.)='查询']",
             'count': 2, 'relation': 'self', 'index': 0,
             'spec': {'kind': 'rf_xpath', 'desc': 'x', 'method': 'locator',
                      'args': ["xpath=//button[normalize-space(.)='查询']"]}},
        ]
        (dbg.dir / 'pick.json').write_text(json.dumps({
            'id': 1, 'step': 1, 'phase': 'done', 'snap': self.SNAP, 'counted': counted,
            'visible': True, 'at': '2026-01-01 00:00:00'}, ensure_ascii=False), encoding='utf-8')
        state = dbg.state()
        view = state['pick']
        self.assertEqual(view['phase'], 'done')
        self.assertFalse(view['on'], '有结果后自动收尾')
        self.assertEqual(view['element']['tag'], 'button')
        self.assertTrue(view['element']['visible'])
        self.assertEqual(len(view['candidates']), 2)
        best = [c for c in view['candidates'] if c['recommended']]
        self.assertEqual(len(best), 1)
        self.assertEqual(best[0]['locator'], "xpath=//*[@id='search-btn']")
        self.assertEqual(view['recommended'], "xpath=//*[@id='search-btn']")
        multi = next(c for c in view['candidates'] if not c['recommended'])
        self.assertEqual(multi['count'], 2)
        self.assertEqual(multi['index'], 0)

    def test_multi_match_exposes_seq_options_and_inline_nth(self):
        """多命中候选：带序号下拉选项（第几个/描述/可复制定位），默认定位内联成 (...)[n]。"""
        dbg = self._dbg()
        dbg.pick('start')
        counted = [
            {'kind': 'rf_id', 'desc': 'rf id:search-btn', 'count': 1, 'relation': 'self',
             'spec': {'kind': 'rf_id', 'desc': 'rf id:search-btn', 'method': 'locator',
                      'args': ["xpath=//*[@id='search-btn']"]}},
            {'kind': 'rf_xpath', 'desc': "rf xpath://a[@role='link'][normalize-space(.)='设备看板']",
             'count': 54, 'relation': 'self', 'index': 2,
             'items': [
                 {'index': 0, 'tag': 'a', 'text': '设备看板', 'row': '首页 设备看板', 'visible': True},
                 {'index': 1, 'tag': 'a', 'text': '设备看板', 'row': '运维 设备看板', 'visible': True},
                 {'index': 2, 'tag': 'a', 'text': '设备看板', 'row': '监控 设备看板', 'visible': True},
             ],
             'spec': {'kind': 'rf_xpath', 'desc': 'x', 'method': 'locator',
                      'args': ["xpath=//a[@role='link'][normalize-space(.)='设备看板']"]}},
        ]
        (dbg.dir / 'pick.json').write_text(json.dumps({
            'id': 1, 'step': 1, 'phase': 'done', 'snap': self.SNAP, 'counted': counted,
            'visible': True}, ensure_ascii=False), encoding='utf-8')
        view = dbg.state()['pick']
        self.assertEqual(view['recommended'], "xpath=//*[@id='search-btn']")
        multi = next(c for c in view['candidates'] if c['kind'] == 'rf_xpath')
        self.assertTrue(multi['indexable'])
        self.assertEqual(multi['base'], "xpath=//a[@role='link'][normalize-space(.)='设备看板']")
        self.assertEqual(multi['locator'],
                         "xpath=(//a[@role='link'][normalize-space(.)='设备看板'])[3]",
                         '默认定位要内联成目标所在的那个序号')
        opts = multi['options']
        self.assertEqual([o['index'] for o in opts], [0, 1, 2])
        self.assertEqual(opts[2]['label'], '监控 设备看板')
        self.assertEqual(opts[2]['locator'],
                         "xpath=(//a[@role='link'][normalize-space(.)='设备看板'])[3]")
        self.assertEqual(opts[0]['locator'],
                         "xpath=(//a[@role='link'][normalize-space(.)='设备看板'])[1]")

    def test_css_multi_match_not_indexable_and_no_default(self):
        """css 多命中：不能内联序号，indexable=False；index 为空时不给可直接复制的定位。"""
        dbg = self._dbg()
        dbg.pick('start')
        counted = [
            {'kind': 'rf_css', 'desc': 'rf css:.row-del', 'count': 2, 'relation': 'other',
             'index': None, 'items': [{'index': 0, 'tag': 'button', 'text': '删除'},
                                      {'index': 1, 'tag': 'button', 'text': '删除'}],
             'spec': {'kind': 'rf_css', 'desc': 'rf css:.row-del', 'method': 'locator',
                      'args': ['css=.row-del']}},
        ]
        (dbg.dir / 'pick.json').write_text(json.dumps({
            'id': 1, 'step': 1, 'phase': 'done', 'snap': self.SNAP, 'counted': counted,
            'visible': True}, ensure_ascii=False), encoding='utf-8')
        view = dbg.state()['pick']
        item = view['candidates'][0]
        self.assertFalse(item['indexable'])
        self.assertEqual(item['options'], [])
        self.assertEqual(item['locator'], 'css=.row-del')

    def test_old_pick_result_hidden_after_new_round(self):
        dbg = self._dbg()
        dbg.pick('start')
        (dbg.dir / 'pick.json').write_text(json.dumps({
            'id': 1, 'step': 1, 'phase': 'done', 'snap': self.SNAP, 'counted': [],
            'at': '2026-01-01 00:00:00'}, ensure_ascii=False), encoding='utf-8')
        dbg.pick('start')
        state = dbg.state()
        self.assertEqual(state['pick']['phase'], 'waiting')
        self.assertEqual(state['pick']['candidates'], [])

    def test_cancelled_phase_passed_through(self):
        dbg = self._dbg()
        dbg.pick('start')
        (dbg.dir / 'pick.json').write_text(json.dumps({
            'id': 1, 'step': 1, 'phase': 'cancelled'}, ensure_ascii=False), encoding='utf-8')
        state = dbg.state()
        self.assertEqual(state['pick']['phase'], 'cancelled')
        self.assertFalse(state['pick']['on'])

    # ---------- 悬停预览定位：control.json 的 preview 字段 ----------

    def test_preview_writes_control_without_bumping_rev(self):
        dbg = self._dbg()
        before = self._control(dbg)['rev']
        out = dbg.preview("xpath=//button[@id='ok']")
        ctrl = self._control(dbg)
        self.assertEqual(ctrl['preview'], {'seq': out['seq'], 'locator': "xpath=//button[@id='ok']"})
        self.assertEqual(ctrl['rev'], before, '悬停预览不是放行命令，不能动 rev')
        # 空串 = 收框：seq 还得往前走，listener 才会去把红框摘掉。
        cleared = dbg.preview('')
        ctrl = self._control(dbg)
        self.assertEqual(ctrl['preview']['locator'], '')
        self.assertGreater(cleared['seq'], out['seq'])
        self.assertEqual(ctrl['rev'], before)

    def test_preview_seq_increases_so_same_locator_can_replay(self):
        dbg = self._dbg()
        first = dbg.preview("css=#save")
        second = dbg.preview("css=#save")
        self.assertGreater(second['seq'], first['seq'],
                           '同一条定位再悬停一次也要能被 listener 重新执行')

    def test_continue_and_pick_start_drop_preview(self):
        dbg = self._dbg()
        dbg.preview("xpath=//button[@id='ok']")
        dbg.control('step')
        self.assertEqual(self._control(dbg)['preview']['locator'], '')
        dbg.preview("xpath=//button[@id='ok']")
        dbg.pick('start')
        self.assertEqual(self._control(dbg)['preview']['locator'], '')
        # 没在预览时 _drop_preview 不该白涨 seq。
        seq = self._control(dbg)['preview']['seq']
        dbg.control('pause')
        self.assertEqual(self._control(dbg)['preview']['seq'], seq)

    def test_ai_query_round_trip_through_files(self):
        dbg = self._dbg()
        seen = {}

        def responder():
            path = dbg.dir / 'ai_query.json'
            deadline = time.time() + 5
            data = None
            while time.time() < deadline:
                try:
                    data = json.loads(path.read_text(encoding='utf-8'))
                    break
                except (OSError, ValueError):
                    time.sleep(0.01)
            if not data:
                return
            seen.update(data)
            (dbg.dir / 'ai_query_result.json').write_text(json.dumps(
                {'id': data['id'], 'ok': True, 'result': {'count': 1}},
                ensure_ascii=False), encoding='utf-8')

        thread = threading.Thread(target=responder)
        thread.start()
        res = dbg.ai_query('check', locator='xpath=//a', timeout=3)
        thread.join(5)
        self.assertTrue(res['ok'])
        self.assertEqual(res['result']['count'], 1)
        self.assertEqual(seen['action'], 'check')
        self.assertEqual(seen['locator'], 'xpath=//a')

    def test_ai_query_times_out_without_listener(self):
        dbg = self._dbg()
        res = dbg.ai_query('find', args={'text': 'x'}, timeout=1)
        self.assertFalse(res['ok'])
        self.assertIn('超时', res['error'])


class ListenerPickTest(unittest.TestCase):
    """listener 侧拾取状态机：注入一次、点击写 snap、Esc 写 cancelled、按规格计数。"""

    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(prefix='rd-pick-listen-'))
        self.addCleanup(shutil.rmtree, self.dir, True)
        (self.dir / 'state.json').write_text(json.dumps({
            'status': 'paused', 'index': 0, 'total': 1, 'steps': [],
            'error': None}, ensure_ascii=False), encoding='utf-8')
        os.environ['AUTOCASE_DEBUG_DIR'] = str(self.dir)
        self.addCleanup(os.environ.pop, 'AUTOCASE_DEBUG_DIR', None)
        spec = importlib.util.spec_from_file_location(
            'rf_debug_listener_pick', Path(rundebug.__file__).with_name('RfDebugListener.py'))
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        self.module = module
        self.listener = module.RfDebugListener()

    def _ctrl(self, **pick):
        return {'mode': 'pause', 'rev': 1, 'stop': False, 'breaks': [], 'pick': pick}

    def _driver(self, script):
        calls = []

        def execute_script(source, *args):
            calls.append((source, args))
            return script(source, args)
        driver = type('Driver', (), {})()
        driver.execute_script = execute_script
        driver.calls = calls
        return driver

    def _pick(self):
        return json.loads((self.dir / 'pick.json').read_text(encoding='utf-8'))

    def test_injects_once_then_writes_snap_on_click(self):
        state = {'installed': False, 'result': None}

        def script(source, args):
            if 'function (raw)' in source:
                state['installed'] = True
                return None
            if 'installed:' in source:
                return {'result': state['result'], 'cancelled': False,
                        'installed': state['installed']}
            return True
        driver = self._driver(script)
        self.listener._driver = lambda: driver
        ctrl = self._ctrl(id=7, on=True, step=2)
        self.assertTrue(self.listener._pick_tick(ctrl))
        self.assertTrue(state['installed'])
        self.assertEqual(self.listener._pick_active, 7)
        n = len(driver.calls)
        # 第二轮：没有点击，不再注入，只取结果。
        self.listener._pick_tick(ctrl)
        self.assertEqual(len(driver.calls), n + 1)
        self.assertFalse((self.dir / 'pick.json').exists())
        # 用户点中。
        state['result'] = {'tag': 'button', 'id': 'ok', '_mark': 'm1'}
        self.listener._pick_tick(ctrl)
        data = self._pick()
        self.assertEqual(data['phase'], 'snap')
        self.assertEqual(data['id'], 7)
        self.assertEqual(data['step'], 2)
        self.assertEqual(data['snap']['id'], 'ok')
        # 再轮询不重复写。
        mtime = (self.dir / 'pick.json').stat().st_mtime_ns
        self.listener._pick_tick(ctrl)
        self.assertEqual((self.dir / 'pick.json').stat().st_mtime_ns, mtime)

    def test_cancel_writes_cancelled(self):
        state = {'installed': True, 'result': None, 'cancelled': False}

        def script(source, args):
            if 'installed:' in source:
                return {'result': state['result'], 'cancelled': state['cancelled'],
                        'installed': state['installed']}
            return True
        driver = self._driver(script)
        self.listener._driver = lambda: driver
        self.listener._pick_active = 3
        ctrl = self._ctrl(id=3, on=True, step=1)
        state['cancelled'] = True
        self.listener._pick_tick(ctrl)
        self.assertEqual(self._pick()['phase'], 'cancelled')

    def test_off_removes_pick_layer(self):
        driver = self._driver(lambda source, args: True)
        self.listener._driver = lambda: driver
        self.listener._pick_active = 5
        self.listener._pick_tick(self._ctrl(id=5, on=False))
        self.assertEqual(self.listener._pick_active, 0)
        self.assertIn('__pwSetPick(false)', driver.calls[-1][0])

    def test_count_tick_writes_done_with_counted(self):
        driver = self._driver(lambda source, args: [])
        driver.calls = []

        def script(source, *args):
            driver.calls.append((source, args))
            if 'var specs = arguments[0]' in source:
                return [{'kind': 'rf_id', 'desc': 'rf id:ok', 'count': 1,
                         'relation': 'self', 'index': None}]
            if 'getComputedStyle' in source:
                return {'visible': True, 'width': 80, 'height': 30}
            return True
        driver.execute_script = script
        self.listener._driver = lambda: driver
        self.listener._pick_active = 0
        (self.dir / 'pick.json').write_text(json.dumps({
            'id': 4, 'step': 1, 'phase': 'snap', 'snap': {'tag': 'button', 'id': 'ok'},
            'at': 'x'}, ensure_ascii=False), encoding='utf-8')
        (self.dir / 'pick_specs.json').write_text(json.dumps({
            'id': 4, 'step': 1, 'mark': 'm1',
            'specs': [{'kind': 'rf_id', 'desc': 'rf id:ok', 'strategy': 'xpath',
                       'value': "//*[@id='ok']"}]}, ensure_ascii=False), encoding='utf-8')
        ctrl = self._ctrl(id=4, on=True, step=1)
        self.listener._pick_done.add(4)
        self.listener._pick_tick(ctrl)
        data = self._pick()
        self.assertEqual(data['phase'], 'done')
        self.assertEqual(data['counted'][0]['count'], 1)
        self.assertEqual(data['counted'][0]['spec']['args'], ["xpath=//*[@id='ok']"])
        self.assertTrue(data['visible'])
        self.assertEqual(self.listener._pick_specs_id, 4)


    def _ai_result(self):
        return json.loads((self.dir / 'ai_query_result.json').read_text(encoding='utf-8'))

    def test_ai_query_find_executes_once_and_writes_result(self):
        calls = []

        def script(source, args):
            calls.append((source, args))
            return {'total': 2, 'items': [{'tag': 'div', 'text': '日常运维'}],
                    'page': {'url': 'http://a/'}}

        driver = self._driver(script)
        self.listener._driver = lambda: driver
        (self.dir / 'ai_query.json').write_text(json.dumps(
            {'id': 'q1', 'action': 'find', 'args': {'text': '日常运维', 'limit': 5}},
            ensure_ascii=False), encoding='utf-8')
        self.listener._ai_query_tick()
        data = self._ai_result()
        self.assertTrue(data['ok'])
        self.assertEqual(data['id'], 'q1')
        self.assertEqual(data['result']['total'], 2)
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0][1][0], {'text': '日常运维', 'limit': 5})
        # 同一个 id 只处理一次
        self.listener._ai_query_tick()
        self.assertEqual(len(calls), 1)

    def test_ai_query_check_parses_locator_and_probes(self):
        calls = []

        def script(source, args):
            calls.append(args)
            return {'count': 1, 'matches': [{'text': '日常运维', 'visible': True}],
                    'page': {'url': 'http://a/'}}

        driver = self._driver(script)
        self.listener._driver = lambda: driver
        (self.dir / 'ai_query.json').write_text(json.dumps(
            {'id': 'q2', 'action': 'check', 'locator': "xpath=//*[@role='option']"},
            ensure_ascii=False), encoding='utf-8')
        self.listener._ai_query_tick()
        data = self._ai_result()
        self.assertTrue(data['ok'])
        self.assertEqual(data['result']['count'], 1)
        self.assertEqual(calls[0][0], 'xpath')
        self.assertEqual(calls[0][1], "//*[@role='option']")

    def test_ai_query_reports_unsupported_locator_strategy(self):
        driver = self._driver(lambda source, args: {})
        self.listener._driver = lambda: driver
        (self.dir / 'ai_query.json').write_text(json.dumps(
            {'id': 'q3', 'action': 'check', 'locator': 'dom:x'}, ensure_ascii=False), encoding='utf-8')
        self.listener._ai_query_tick()
        data = self._ai_result()
        self.assertFalse(data['ok'])
        self.assertIn('不支持', data['error'])


class ListenerPreviewTest(unittest.TestCase):
    """listener 侧悬停预览：按 seq 去重、按定位策略调 JS、空定位/放行收框。"""

    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(prefix='rd-preview-listen-'))
        self.addCleanup(shutil.rmtree, self.dir, True)
        (self.dir / 'state.json').write_text(json.dumps({
            'status': 'paused', 'index': 0, 'total': 1, 'steps': [],
            'error': None}, ensure_ascii=False), encoding='utf-8')
        os.environ['AUTOCASE_DEBUG_DIR'] = str(self.dir)
        self.addCleanup(os.environ.pop, 'AUTOCASE_DEBUG_DIR', None)
        spec = importlib.util.spec_from_file_location(
            'rf_debug_listener_preview', Path(rundebug.__file__).with_name('RfDebugListener.py'))
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        self.module = module
        self.listener = module.RfDebugListener()

    def _ctrl(self, **preview):
        return {'mode': 'pause', 'rev': 1, 'stop': False, 'breaks': [],
                'pick': {'id': 0, 'on': False, 'step': None}, 'preview': preview}

    def _driver(self, script):
        calls = []

        def execute_script(source, *args):
            calls.append((source, args))
            return script(source, args)
        driver = type('Driver', (), {})()
        driver.execute_script = execute_script
        driver.calls = calls
        return driver

    def test_preview_runs_script_once_per_seq(self):
        driver = self._driver(lambda source, args: {'ok': True})
        self.listener._driver = lambda: driver
        ctrl = self._ctrl(seq=1, locator="xpath=//button[@id='ok']")
        self.listener._preview_tick(ctrl)
        self.assertEqual(len(driver.calls), 1)
        self.assertEqual(driver.calls[0][1], ('xpath', "//button[@id='ok']"))
        self.assertTrue(self.listener._preview_on)
        # 同一个 seq 不再重复画（闸门每 60ms 就转一圈）。
        self.listener._preview_tick(ctrl)
        self.assertEqual(len(driver.calls), 1)
        # seq 变了（换了一条候选）：再画一次。
        self.listener._preview_tick(self._ctrl(seq=2, locator='css=#search-btn'))
        self.assertEqual(len(driver.calls), 2)
        self.assertEqual(driver.calls[1][1], ('css', '#search-btn'))

    def test_preview_handles_inline_nth_xpath(self):
        driver = self._driver(lambda source, args: {'ok': True})
        self.listener._driver = lambda: driver
        self.listener._preview_tick(self._ctrl(seq=1, locator='xpath=(//button)[3]'))
        self.assertEqual(driver.calls[0][1], ('xpath', '(//button)[3]'))

    def test_empty_locator_clears_the_box(self):
        driver = self._driver(lambda source, args: {'ok': True})
        self.listener._driver = lambda: driver
        self.listener._preview_tick(self._ctrl(seq=1, locator="css=#save"))
        self.listener._preview_tick(self._ctrl(seq=2, locator=''))
        self.assertIn('removeChild', driver.calls[-1][0])
        self.assertFalse(self.listener._preview_on)
        # 已经收过了：再收到空定位不再白调一次。
        n = len(driver.calls)
        self.listener._preview_tick(self._ctrl(seq=3, locator=''))
        self.assertEqual(len(driver.calls), n)

    def test_preview_off_clears_once(self):
        driver = self._driver(lambda source, args: {'ok': True})
        self.listener._driver = lambda: driver
        self.listener._preview_tick(self._ctrl(seq=1, locator='css=#save'))
        n = len(driver.calls)
        self.listener._preview_off()
        self.assertEqual(len(driver.calls), n + 1)
        self.assertIn('removeChild', driver.calls[-1][0])
        self.assertFalse(self.listener._preview_on)
        # 没有框的时候不再白调。
        self.listener._preview_off()
        self.assertEqual(len(driver.calls), n + 1)

    def test_unsupported_strategy_is_ignored(self):
        driver = self._driver(lambda source, args: {'ok': True})
        self.listener._driver = lambda: driver
        self.listener._preview_tick(self._ctrl(seq=1, locator='dom:x'))
        self.assertEqual(driver.calls, [])
        self.assertFalse(self.listener._preview_on)

    def test_no_driver_is_silent(self):
        self.listener._driver = lambda: None
        self.listener._preview_tick(self._ctrl(seq=1, locator='css=#save'))
        self.assertFalse(self.listener._preview_on)


class PatchNormalizeTest(unittest.TestCase):
    """AI 改法里的结构化 patch：合法的保留，非法/超限的丢掉但 fix 仍作为建议存在。"""

    def _fixes(self, fixes):
        item = debug_analysis._normalize({'fixes': fixes})
        return item['fixes']

    def test_valid_replace_kept_and_sorted(self):
        fixes = self._fixes([
            {'label': '改定位', 'advice': '改第 2 行',
             'patch': {'file': '元素定位层/菜单.resource', 'edits': [
                 {'kind': 'replace', 'line': 2,
                  'before': '${菜单}    //div[text()="运维"]',
                  'after': '${菜单}    //div[@id="menu"]'}]}},
        ])
        self.assertEqual(1, len(fixes))
        patch = fixes[0]['patch']
        self.assertEqual('元素定位层/菜单.resource', patch['file'])
        self.assertEqual(2, patch['edits'][0]['line'])
        self.assertEqual(2, patch['edits'][0]['end_line'])
        self.assertIn('//div[@id="menu"]', patch['edits'][0]['after'])

    def test_multiline_and_insert_and_delete(self):
        fixes = self._fixes([
            {'label': '多处改', 'advice': '替换两行并插一行',
             'patch': {'file': 'x.resource', 'edits': [
                 {'kind': 'insert', 'line': 6, 'after': '    Sleep    1', 'anchor': '    Click Element    ${x}'},
                 {'kind': 'replace', 'line': 1, 'end_line': 2,
                  'before': '*** Variables ***\n${x}    //div', 'after': '*** Variables ***\n${x}    //span'},
                 {'kind': 'replace', 'line': 4, 'before': '    # 旧行', 'after': ''},
             ]}},
        ])
        edits = fixes[0]['patch']['edits']
        self.assertEqual(['replace', 'replace', 'insert'], [e['kind'] for e in edits])
        self.assertEqual(2, edits[0]['end_line'])
        self.assertEqual('', edits[1]['after'])
        self.assertEqual(6, edits[2]['line'])
        self.assertEqual('    Click Element    ${x}', edits[2]['anchor'])

    def test_invalid_patch_dropped_but_advice_kept(self):
        bad_cases = [
            {'file': '../etc/passwd', 'edits': [{'kind': 'replace', 'line': 1, 'before': 'a', 'after': 'b'}]},
            {'file': 'C:/x.resource', 'edits': [{'kind': 'replace', 'line': 1, 'before': 'a', 'after': 'b'}]},
            {'file': '', 'edits': [{'kind': 'replace', 'line': 1, 'before': 'a', 'after': 'b'}]},
            {'file': 'x.resource', 'edits': []},
            {'file': 'x.resource', 'edits': [{'kind': 'delete', 'line': 1, 'before': 'a'}]},
            {'file': 'x.resource', 'edits': [{'kind': 'replace', 'line': 0, 'before': 'a', 'after': 'b'}]},
            # before 行数与 line..end_line 对不上
            {'file': 'x.resource', 'edits': [{'kind': 'replace', 'line': 1, 'end_line': 3,
                                               'before': 'a', 'after': 'b'}]},
            # 区间重叠
            {'file': 'x.resource', 'edits': [
                {'kind': 'replace', 'line': 1, 'end_line': 3, 'before': 'a\nb\nc', 'after': 'b'},
                {'kind': 'replace', 'line': 2, 'before': 'x', 'after': 'y'}]},
            # 同一行后插两次
            {'file': 'x.resource', 'edits': [
                {'kind': 'insert', 'line': 3, 'after': 'x'},
                {'kind': 'insert', 'line': 3, 'after': 'y'}]},
        ]
        for patch in bad_cases:
            fixes = self._fixes([{'label': '建议', 'advice': '说明', 'patch': patch}])
            self.assertNotIn('patch', fixes[0], patch)
            self.assertEqual('建议', fixes[0]['label'])

    def test_noop_edit_is_dropped(self):
        fixes = self._fixes([
            {'label': '没变化', 'advice': '说明',
             'patch': {'file': 'x.resource', 'edits': [
                 {'kind': 'replace', 'line': 1, 'before': 'a', 'after': 'a'}]}},
        ])
        self.assertNotIn('patch', fixes[0])

    def test_backslash_continuation_before_is_kept(self):
        """FOR 循环里的 `\\` 续行前缀是原文的一部分，patch 校验不能把它吃掉。"""
        before = '    \\    Run Keyword And Ignore Error    计算距离并拖动滑块'
        after = '    \\    计算距离并拖动滑块'
        fixes = self._fixes([
            {'label': '别吞掉登录失败', 'advice': '第 46 行直接调用',
             'patch': {'file': '页面对象层/登录/登录页面操作.resource', 'edits': [
                 {'kind': 'replace', 'line': 46, 'before': before, 'after': after}]}},
        ])
        edit = fixes[0]['patch']['edits'][0]
        self.assertEqual(before, edit['before'])
        self.assertEqual(after, edit['after'])

    def test_oversize_text_drops_patch(self):
        long_before = 'x' * (debug_analysis.LIMIT_PATCH_CHARS + 10)
        fixes = self._fixes([
            {'label': '太长', 'advice': '说明',
             'patch': {'file': 'x.resource', 'edits': [
                 {'kind': 'replace', 'line': 1, 'before': long_before, 'after': 'y'}]}},
        ])
        self.assertNotIn('patch', fixes[0])


class ActionNormalizeTest(unittest.TestCase):
    """动作型改法：copy_file / install_library 的白名单校验。"""

    def _fixes(self, fixes):
        return debug_analysis._normalize({'fixes': fixes})['fixes']

    def test_copy_file_kept(self):
        fixes = self._fixes([{
            'label': '把库复制进 venv', 'advice': '复制 MyTestLibrary2',
            'action': {'kind': 'copy_file', 'from': 'libs/MyTestLibrary2',
                       'to': 'venv/Lib/site-packages/MyTestLibrary2'}}])
        self.assertEqual('copy_file', fixes[0]['action']['kind'])
        self.assertEqual('libs/MyTestLibrary2', fixes[0]['action']['from'])
        self.assertEqual('venv/Lib/site-packages/MyTestLibrary2', fixes[0]['action']['to'])
        self.assertNotIn('patch', fixes[0])

    def test_install_library_kept(self):
        fixes = self._fixes([{
            'label': '安装库', 'advice': 'pip install',
            'action': {'kind': 'install_library', 'name': 'MyTestLibrary2', 'version': '0.1.0'}}])
        self.assertEqual('install_library', fixes[0]['action']['kind'])
        self.assertEqual('MyTestLibrary2', fixes[0]['action']['name'])
        self.assertEqual('0.1.0', fixes[0]['action']['version'])

    def test_install_library_local_source_kept(self):
        fixes = self._fixes([{
            'label': '本地安装', 'advice': '用本地目录安装',
            'action': {'kind': 'install_library', 'source': 'libs/MyTestLibrary2'}}])
        self.assertEqual('libs/MyTestLibrary2', fixes[0]['action']['source'])

    def test_invalid_actions_dropped(self):
        bad = [
            {'kind': 'copy_file', 'from': '../x', 'to': 'venv/Lib/site-packages/x'},
            {'kind': 'copy_file', 'from': 'libs/x', 'to': '/tmp/x'},
            {'kind': 'copy_file', 'from': 'venv/Lib/site-packages/x', 'to': 'libs/x'},
            {'kind': 'copy_file', 'from': 'libs/x', 'to': 'libs/x/inside'},
            {'kind': 'copy_file', 'from': 'libs/x', 'to': 'libs/x'},
            {'kind': 'install_library', 'name': 'bad name; rm -rf'},
            {'kind': 'install_library', 'name': 'x', 'version': '1.0; rm'},
            {'kind': 'run_command', 'cmd': 'whoami'},
        ]
        for action in bad:
            fixes = self._fixes([{'label': '建议', 'advice': '说明', 'action': action}])
            self.assertNotIn('action', fixes[0], action)
            self.assertEqual('建议', fixes[0]['label'])

    def test_patch_wins_when_both_given(self):
        fixes = self._fixes([{
            'label': '两样都给', 'advice': '说明',
            'patch': {'file': 'x.resource', 'edits': [
                {'kind': 'replace', 'line': 1, 'before': 'a', 'after': 'b'}]},
            'action': {'kind': 'copy_file', 'from': 'libs/a', 'to': 'venv/a'},
        }])
        self.assertIn('patch', fixes[0])
        self.assertNotIn('action', fixes[0])


class CommandNormalizeTest(unittest.TestCase):
    """纯建议也要能带一条可复制的手工命令：缺库等场景至少让用户知道怎么执行。"""

    def _fixes(self, fixes):
        return debug_analysis._normalize({'fixes': fixes})['fixes']

    def test_command_kept_for_advice_only_fix(self):
        command = '& "D:\\autotest - 副本\\venv\\Scripts\\python.exe" -m pip install opencv-python'
        fixes = self._fixes([{
            'label': '补齐 cv2 依赖', 'advice': '给工作区 Python 安装 opencv-python',
            'command': command,
        }])
        self.assertEqual(command, fixes[0]['command'])
        self.assertNotIn('patch', fixes[0])
        self.assertNotIn('action', fixes[0])

    def test_multiline_command_kept(self):
        command = '& "C:\\venv\\Scripts\\python.exe" -m pip install opencv-python\r\n& "C:\\venv\\Scripts\\python.exe" -c "import cv2"'
        fixes = self._fixes([{'label': '装库并验证', 'advice': '安装后导入检查', 'command': command}])
        self.assertEqual(command.replace('\r\n', '\n'), fixes[0]['command'])

    def test_blank_or_oversize_command_dropped(self):
        long_command = 'x' * (debug_analysis.LIMIT_COMMAND + 1)
        for command in ('', '   ', None, long_command, {'cmd': 'x'}):
            fixes = self._fixes([{'label': '建议', 'advice': '说明', 'command': command}])
            self.assertNotIn('command', fixes[0], command)

    def test_prompt_requires_command_when_action_cannot_be_given(self):
        self.assertIn('command', debug_analysis.SYSTEM_PROMPT)
        self.assertIn('pip install', debug_analysis.SYSTEM_PROMPT)


class ApplyFixTest(unittest.TestCase):
    """执行 / 撤销 AI 改法：文件真的变了、有备份、能还原；不一致就拒绝且不写盘。"""

    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix='rd-fix-'))
        self.addCleanup(shutil.rmtree, self.root, True)
        (self.root / '元素定位层').mkdir()
        (self.root / '数据').mkdir()
        (self.root / '元素定位层' / '菜单.resource').write_text(
            '*** Variables ***\n'
            '${菜单}    //div[text()="运维"]\n\n'
            '*** Keywords ***\n'
            '打开菜单\n'
            '    Click Element    ${菜单}\n',
            encoding='utf-8')
        (self.root / '数据' / '公共数据.py').write_text(
            'url = "https://a/"\nemail = "a@b.com"\n', encoding='utf-8')
        self.run_id = 'r-fix-1'
        self.artifacts = Path(tempfile.mkdtemp(prefix='rd-fix-art-'))
        self.addCleanup(shutil.rmtree, self.artifacts, True)
        self.debug_dir = self.artifacts / self.run_id / 'debug'
        self.debug_dir.mkdir(parents=True)
        (self.debug_dir / 'state.json').write_text(json.dumps({
            'status': 'failed', 'workspace': str(self.root),
            'file': '用例.robot', 'current': 1}, ensure_ascii=False), encoding='utf-8')
        orig = runner._artifacts_root
        runner._artifacts_root = lambda: self.artifacts
        self.addCleanup(lambda: setattr(runner, '_artifacts_root', orig))
        self._write_analysis([
            {'label': '改定位', 'advice': '改第 2 行',
             'patch': {'file': '元素定位层/菜单.resource', 'edits': [
                 {'kind': 'replace', 'line': 2, 'end_line': 2,
                  'before': '${菜单}    //div[text()="运维"]',
                  'after': '${菜单}    //div[@id="menu"]'}]}},
            {'label': '纯建议', 'advice': '加等待'},
        ])

    def _write_analysis(self, fixes, writable=None):
        data = {'status': 'done', 'fixes': fixes,
                'writable_files': writable if writable is not None
                else ['元素定位层/菜单.resource', '数据/公共数据.py']}
        (self.debug_dir / 'analysis.json').write_text(
            json.dumps(data, ensure_ascii=False), encoding='utf-8')
        return data

    def _read(self, rel='元素定位层/菜单.resource'):
        return (self.root / rel).read_text(encoding='utf-8')

    def test_apply_replaces_line_backs_up_and_marks_applied(self):
        data = runner.debug_apply_fix(self.run_id, 0)
        self.assertIn('//div[@id="menu"]', self._read())
        self.assertEqual('元素定位层/菜单.resource', data['result']['path'])
        self.assertTrue(data['result']['backup'])
        self.assertTrue((self.root / data['result']['backup']).is_file())
        fix = data['analysis']['fixes'][0]
        self.assertTrue(fix['applied']['backup_name'].endswith('.bak'))
        self.assertEqual('元素定位层/菜单.resource', fix['applied']['path'])
        # 落盘到 analysis.json，刷新页面后状态还在
        saved = json.loads((self.debug_dir / 'analysis.json').read_text(encoding='utf-8'))
        self.assertTrue(saved['fixes'][0]['applied'])

    def test_apply_twice_conflicts(self):
        runner.debug_apply_fix(self.run_id, 0)
        with self.assertRaises(runner.RunnerConflict):
            runner.debug_apply_fix(self.run_id, 0)

    def test_apply_advice_only_fix_rejected(self):
        with self.assertRaises(runner.RunnerError):
            runner.debug_apply_fix(self.run_id, 1)

    def test_apply_file_not_in_writable_list_rejected(self):
        self._write_analysis(self._analysis_fixes(), writable=['其它.robot'])
        with self.assertRaises(runner.RunnerError):
            runner.debug_apply_fix(self.run_id, 0)
        self.assertNotIn('//div[@id="menu"]', self._read())

    def test_apply_stale_before_conflicts_and_leaves_file(self):
        (self.root / '元素定位层' / '菜单.resource').write_text(
            '*** Variables ***\n${菜单}    //div[text()="别的"]\n', encoding='utf-8')
        with self.assertRaises(runner.RunnerConflict):
            runner.debug_apply_fix(self.run_id, 0)
        self.assertIn('//div[text()="别的"]', self._read())

    def test_apply_python_file_with_syntax_check(self):
        fixes = self._analysis_fixes()
        fixes[0]['patch'] = {'file': '数据/公共数据.py', 'edits': [
            {'kind': 'replace', 'line': 2, 'end_line': 2,
             'before': 'email = "a@b.com"', 'after': 'email = "new@b.com"'}]}
        self._write_analysis(fixes)
        data = runner.debug_apply_fix(self.run_id, 0)
        self.assertIn('new@b.com', self._read('数据/公共数据.py'))
        self.assertIn('Python', data['result']['checked']['note'])
        # 语法错误：拒绝且不写盘
        fixes[0]['patch']['edits'][0]['before'] = 'email = "new@b.com"'
        fixes[0]['patch']['edits'][0]['after'] = 'email = = "x"'
        self._write_analysis(fixes)
        with self.assertRaises(runner.RunnerError):
            runner.debug_apply_fix(self.run_id, 0)
        self.assertIn('new@b.com', self._read('数据/公共数据.py'))

    def test_apply_insert_and_delete_edits(self):
        fixes = self._analysis_fixes()
        fixes[0]['patch'] = {'file': '元素定位层/菜单.resource', 'edits': [
            {'kind': 'insert', 'line': 6, 'after': '    Sleep    1',
             'anchor': '    Click Element    ${菜单}'},
            {'kind': 'replace', 'line': 4, 'end_line': 4, 'before': '', 'after': ''},
        ]}
        self._write_analysis(fixes)
        runner.debug_apply_fix(self.run_id, 0)
        lines = self._read().splitlines()
        self.assertEqual('    Sleep    1', lines[-1])
        self.assertEqual('*** Keywords ***', lines[3])

    def test_apply_fix_to_stage_file_in_writable_list(self):
        """前置阶段文件进了 writable_files 后，AI 改法就能按序号执行。"""
        rel = '页面对象层/登录/登录页面操作.resource'
        target = self.root / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text('*** Keywords ***\n打开\n    Log    a\n', encoding='utf-8')
        fixes = [{'label': '改前置文件', 'advice': '改第 3 行',
                  'patch': {'file': rel, 'edits': [
                      {'kind': 'replace', 'line': 3, 'before': '    Log    a',
                       'after': '    Log    b'}]}}]
        self._write_analysis(fixes, writable=[rel])
        runner.debug_apply_fix(self.run_id, 0)
        self.assertIn('Log    b', target.read_text(encoding='utf-8'))

    def test_revert_restores_and_marks_reverted(self):
        runner.debug_apply_fix(self.run_id, 0)
        data = runner.debug_revert_fix(self.run_id, 0)
        self.assertIn('//div[text()="运维"]', self._read())
        self.assertNotIn('//div[@id="menu"]', self._read())
        self.assertTrue(data['analysis']['fixes'][0]['reverted'])
        with self.assertRaises(runner.RunnerError):
            runner.debug_revert_fix(self.run_id, 0)

    def test_revert_refuses_when_file_changed_after_apply(self):
        runner.debug_apply_fix(self.run_id, 0)
        target = self.root / '元素定位层' / '菜单.resource'
        time.sleep(0.01)
        target.write_text(target.read_text(encoding='utf-8') + '\n# 手改\n', encoding='utf-8')
        with self.assertRaises(runner.RunnerConflict):
            runner.debug_revert_fix(self.run_id, 0)
        self.assertIn('# 手改', self._read())

    def test_apply_refused_while_running(self):
        orig = runner.debug_running
        runner.debug_running = lambda run_id: True
        self.addCleanup(lambda: setattr(runner, 'debug_running', orig))
        with self.assertRaises(runner.RunnerConflict):
            runner.debug_apply_fix(self.run_id, 0)
        self.assertNotIn('//div[@id="menu"]', self._read())

    def _analysis_fixes(self):
        return json.loads((self.debug_dir / 'analysis.json').read_text(encoding='utf-8'))['fixes']


class ActionApplyTest(unittest.TestCase):
    """动作型改法（copy_file / install_library）：真的复制/安装，能撤销，越界就拒绝。"""

    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix='rd-action-'))
        self.addCleanup(shutil.rmtree, self.root, True)
        self.run_id = 'r-action-1'
        self.artifacts = Path(tempfile.mkdtemp(prefix='rd-action-art-'))
        self.addCleanup(shutil.rmtree, self.artifacts, True)
        self.debug_dir = self.artifacts / self.run_id / 'debug'
        self.debug_dir.mkdir(parents=True)
        (self.debug_dir / 'state.json').write_text(json.dumps({
            'status': 'failed', 'workspace': str(self.root),
            'file': '用例.robot', 'current': 1}, ensure_ascii=False), encoding='utf-8')
        orig = runner._artifacts_root
        runner._artifacts_root = lambda: self.artifacts
        self.addCleanup(lambda: setattr(runner, '_artifacts_root', orig))

    def _write_analysis(self, fixes):
        data = {'status': 'done', 'fixes': fixes, 'writable_files': []}
        (self.debug_dir / 'analysis.json').write_text(
            json.dumps(data, ensure_ascii=False), encoding='utf-8')
        return data

    def _copy_fix(self):
        return {'label': '把本地库复制进 venv', 'advice': '复制 MyTestLibrary2',
                'action': {'kind': 'copy_file', 'from': 'libs/MyTestLibrary2',
                           'to': 'venv/Lib/site-packages/MyTestLibrary2'}}

    def test_copy_file_dir_and_revert_deletes_new_target(self):
        src = self.root / 'libs' / 'MyTestLibrary2'
        src.mkdir(parents=True)
        (src / '__init__.py').write_text('class MyTestLibrary2:\n    pass\n', encoding='utf-8')
        (src / 'sliding.py').write_text('X = 1\n', encoding='utf-8')
        dst = self.root / 'venv' / 'Lib' / 'site-packages' / 'MyTestLibrary2'
        self._write_analysis([self._copy_fix()])
        data = runner.debug_apply_fix(self.run_id, 0)
        self.assertTrue((dst / '__init__.py').is_file())
        self.assertTrue((dst / 'sliding.py').is_file())
        applied = data['analysis']['fixes'][0]['applied']
        self.assertEqual('copy_file', applied['kind'])
        self.assertEqual('venv/Lib/site-packages/MyTestLibrary2', applied['path'])
        runner.debug_revert_fix(self.run_id, 0)
        self.assertFalse(dst.exists())

    def test_copy_file_overwrites_with_backup_and_restores(self):
        src = self.root / 'libs' / 'pkg'
        src.mkdir(parents=True)
        (src / '__init__.py').write_text('VALUE = 2\n', encoding='utf-8')
        dst = self.root / 'venv' / 'Lib' / 'site-packages' / 'pkg'
        dst.mkdir(parents=True)
        (dst / '__init__.py').write_text('VALUE = 1\n', encoding='utf-8')
        self._write_analysis([{
            'label': '覆盖旧库', 'advice': '覆盖',
            'action': {'kind': 'copy_file', 'from': 'libs/pkg',
                       'to': 'venv/Lib/site-packages/pkg'}}])
        data = runner.debug_apply_fix(self.run_id, 0)
        self.assertIn('VALUE = 2', (dst / '__init__.py').read_text(encoding='utf-8'))
        applied = data['analysis']['fixes'][0]['applied']
        self.assertTrue(applied['backup'])
        runner.debug_revert_fix(self.run_id, 0)
        self.assertIn('VALUE = 1', (dst / '__init__.py').read_text(encoding='utf-8'))

    def test_copy_file_rejects_outside_and_venv_source(self):
        (self.root / 'libs').mkdir()
        (self.root / 'libs' / 'a.py').write_text('x = 1\n', encoding='utf-8')
        (self.root / 'venv' / 'Lib' / 'site-packages').mkdir(parents=True)
        cases = [
            {'kind': 'copy_file', 'from': '../outside', 'to': 'venv/x'},
            {'kind': 'copy_file', 'from': 'libs/a.py', 'to': '../outside/x'},
            {'kind': 'copy_file', 'from': 'venv/Lib/site-packages', 'to': 'libs/x'},
            {'kind': 'copy_file', 'from': 'libs', 'to': 'libs/a.py'},
        ]
        for action in cases:
            self._write_analysis([{'label': 'x', 'advice': 'y', 'action': action}])
            with self.assertRaises(runner.RunnerError, msg=action):
                runner.debug_apply_fix(self.run_id, 0)

    def test_install_library_success_and_revert(self):
        from unittest import mock

        fake_python = self.root / 'venv' / 'Scripts' / 'python.exe'
        fake_python.parent.mkdir(parents=True)
        fake_python.write_text('', encoding='utf-8')
        self._write_analysis([{
            'label': '安装 MyTestLibrary2', 'advice': 'pip install',
            'action': {'kind': 'install_library', 'name': 'MyTestLibrary2', 'version': '0.1.0'}}])
        state = {'installed': False}
        calls = []

        def fake_run(args, **kwargs):
            calls.append(args)
            if 'list' in args:
                rows = [{'name': 'MyTestLibrary2', 'version': '0.1.0'}] if state['installed'] else []
                return subprocess.CompletedProcess(args, 0, stdout=json.dumps(rows), stderr='')
            if 'install' in args:
                state['installed'] = True
                return subprocess.CompletedProcess(
                    args, 0, stdout='Successfully installed MyTestLibrary2-0.1.0', stderr='')
            if 'uninstall' in args:
                state['installed'] = False
                return subprocess.CompletedProcess(args, 0, stdout='Successfully uninstalled', stderr='')
            return subprocess.CompletedProcess(args, 1, stdout='', stderr='unexpected')

        with mock.patch.object(runner.detect, 'find_python',
                               return_value=(str(fake_python), 'workspace:venv/Scripts/python.exe')), \
                mock.patch.object(runner.subprocess, 'run', side_effect=fake_run):
            data = runner.debug_apply_fix(self.run_id, 0)
            applied = data['analysis']['fixes'][0]['applied']
            self.assertEqual('install_library', applied['kind'])
            self.assertEqual(['mytestlibrary2'], applied['installed'])
            self.assertFalse(applied['preexisting'])
            self.assertTrue(any('install' in ' '.join(c) for c in calls))
            runner.debug_revert_fix(self.run_id, 0)
        self.assertFalse(state['installed'])
        self.assertTrue(any('uninstall' in ' '.join(c) for c in calls))

    def test_install_library_failure_not_marked_applied(self):
        from unittest import mock

        fake_python = self.root / 'venv' / 'Scripts' / 'python.exe'
        fake_python.parent.mkdir(parents=True)
        fake_python.write_text('', encoding='utf-8')
        self._write_analysis([{
            'label': '安装不存在库', 'advice': 'pip install',
            'action': {'kind': 'install_library', 'name': 'NoSuchLibraryXYZ'}}])

        def fake_run(args, **kwargs):
            if 'list' in args:
                return subprocess.CompletedProcess(args, 0, stdout='[]', stderr='')
            return subprocess.CompletedProcess(args, 1, stdout='', stderr='No matching distribution found')

        with mock.patch.object(runner.detect, 'find_python',
                               return_value=(str(fake_python), 'workspace:venv/Scripts/python.exe')), \
                mock.patch.object(runner.subprocess, 'run', side_effect=fake_run):
            with self.assertRaises(runner.RunnerError) as ctx:
                runner.debug_apply_fix(self.run_id, 0)
        self.assertIn('pip install 失败', str(ctx.exception))
        saved = json.loads((self.debug_dir / 'analysis.json').read_text(encoding='utf-8'))
        self.assertNotIn('applied', saved['fixes'][0])

    def test_install_library_requires_workspace_venv(self):
        from unittest import mock

        self._write_analysis([{
            'label': '安装库', 'advice': 'pip install',
            'action': {'kind': 'install_library', 'name': 'MyTestLibrary2'}}])
        with mock.patch.object(runner.detect, 'find_python',
                               return_value=('C:/Python39/python.exe', 'PATH')):
            with self.assertRaises(runner.RunnerError) as ctx:
                runner.debug_apply_fix(self.run_id, 0)
        self.assertIn('工作区自己的虚拟环境', str(ctx.exception))


if __name__ == '__main__':
    unittest.main()


class DebugPageToolsTest(unittest.TestCase):
    """PageTools：find -> get_candidates -> check 的调度、快照留存与现场失效降级。"""

    SNAP = {
        'tag': 'div', 'id': 'menu-ops', 'text': '日常运维', 'text_flat': '日常运维',
        'role': 'option', 'role_attr': 'option', 'aria_label': None, 'placeholder': None,
        'testid': None, 'label': None, 'attr_name': None,
        'class_raw': 'v-list-item v-list-group__header', 'css': '#menu-ops',
    }

    class _FakeDbg(object):
        def __init__(self, snap):
            self.snap = snap
            self.queries = []
            self.status = 'failed'

        def state(self):
            return {'status': self.status}

        def ai_query(self, action, args=None, locator='', timeout=12):
            self.queries.append({'action': action, 'args': args, 'locator': locator})
            if action == 'find':
                return {'ok': True, 'result': {
                    'total': 1,
                    'items': [{
                        'tag': 'div', 'text': '日常运维', 'role': 'option', 'id': 'menu-ops',
                        'class_raw': 'v-list-item v-list-group__header', 'clickable': True,
                        'visible': True, 'covered': False, 'covered_by': '',
                        'rect': {'x': 0, 'y': 0, 'w': 10, 'h': 10}, 'snap': self.snap,
                    }],
                    'page': {'url': 'http://x/#/dashboard', 'title': 'X'}}}
            if action == 'check':
                return {'ok': True, 'result': {
                    'count': 1,
                    'matches': [{'tag': 'div', 'text': '日常运维', 'id': 'menu-ops',
                                 'role': 'option', 'visible': True, 'enabled': True,
                                 'covered': False, 'covered_by': ''}],
                    'page': {'url': 'http://x/#/dashboard', 'title': 'X'}}}
            return {'ok': False, 'error': 'unknown'}

    def _tools(self, fake):
        from unittest import mock

        from app.services.recording import debug_page_tools
        patcher = mock.patch.object(debug_page_tools.rundebug, 'current', return_value=fake)
        patcher.start()
        self.addCleanup(patcher.stop)
        return debug_page_tools.PageTools('r1')

    def test_find_candidates_check_round_trip(self):
        fake = self._FakeDbg(self.SNAP)
        tools = self._tools(fake)
        self.assertTrue(tools.available)
        found = tools.run('find_elements', {'text': '日常运维'})
        self.assertTrue(found['ok'])
        self.assertEqual(found['items'][0]['ref'], 'e1')
        self.assertEqual(found['items'][0]['role'], 'option')
        self.assertNotIn('snap', found['items'][0])
        cands = tools.run('get_candidates', {'ref': 'e1'})
        self.assertTrue(cands['ok'])
        locs = [c['locator'] for c in cands['candidates']]
        self.assertIn("xpath=//*[@id='menu-ops']", locs)
        self.assertTrue(any(c['unique'] and c['count'] == 1 for c in cands['candidates']))
        chk = tools.run('check_locator', {'locator': "xpath=//*[@role='option'][normalize-space(.)='日常运维']"})
        self.assertTrue(chk['ok'])
        self.assertEqual(chk['count'], 1)
        self.assertTrue(chk['unique'])
        self.assertEqual([c['tool'] for c in tools.trace()],
                         ['find_elements', 'get_candidates', 'check_locator'])
        self.assertTrue(all(c['ok'] for c in tools.trace()))
        # 同一元素再 find 一次：ref 接着编号，旧 ref 仍指向原快照。
        again = tools.run('find_elements', {'text': '日常运维'})
        self.assertEqual(again['items'][0]['ref'], 'e2')
        self.assertIn('e1', tools.snaps)

    def test_unavailable_when_run_gone_or_resumed(self):
        tools = self._tools(None)
        self.assertFalse(tools.available)
        res = tools.run('find_elements', {'text': 'x'})
        self.assertFalse(res['ok'])
        self.assertIn('调试已结束', res['error'])

        fake = self._FakeDbg(self.SNAP)
        tools = self._tools(fake)
        fake.status = 'running'
        res = tools.run('find_elements', {'text': 'x'})
        self.assertFalse(res['ok'])
        self.assertIn('已继续或结束', res['error'])
        self.assertEqual(fake.queries, [])
