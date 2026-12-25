# -*- coding: utf-8 -*-
"""AI 分析的第 1、2 类补充上下文：出错文件事实 + 全工作区关键字/库检索。

之前只给出错行附近几十行，模型会把明明导入过的 Library 说成「没导入」，也看不到
`Date Dec One Min` 其实在 libspec 和别的资源文件里出现过。这里锁住：
- file_facts：Settings 导入段、Variables 段、本文件定义的关键字；
- keyword_lookup：库里/资源里有没有定义、哪些文件调用过、出错文件有没有导入、近似候选。
"""
import json
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from app.services.recording import debug_analysis, debug_context

RESOURCE = """*** Settings ***
Library    SeleniumLibrary    timeout=10    implicit_wait=10    #screenshot_root_directory=./screenshots/
Library    DateTime
Library    MyTestLibrary
Resource    ../../../元素定位层/日常运维/日志管理/安全日志页面元素.resource
Variables    ../../../测试数据层/公共数据.py

*** Variables ***
${操作时间}    2026-12-14 10:00:00

*** Keywords ***
安全日志列表断言
    ${操作时间减少一分钟}=    Date Dec One Min    ${操作时间}
    Log    ${操作时间减少一分钟}
"""

LIBSPEC = """<?xml version="1.0" encoding="UTF-8"?>
<keywordspec format="ROBOT" name="MyTestLibrary" type="library">
<kw name="Date Dec One Min">
<arguments><arg>date_string=</arg></arguments>
</kw>
<kw name="Date Add One Min">
<arguments><arg>date_string=</arg></arguments>
</kw>
</keywordspec>
"""

OTHER_RESOURCE = """*** Keywords ***
告警列表断言
    ${告警时间减少一分钟}=    Date Dec One Min    ${告警时间}
"""

TARGET_FILE = '页面对象层/日常运维/日志管理/安全日志页面操作.resource'


class FileFactsTest(unittest.TestCase):
    def test_settings_imports_variables_and_defined_keywords(self):
        facts = debug_context.file_facts(RESOURCE.splitlines())
        kinds = [(item['kind'], item['target']) for item in facts['imports']]
        self.assertEqual([
            ('Library', 'SeleniumLibrary'),
            ('Library', 'DateTime'),
            ('Library', 'MyTestLibrary'),
            ('Resource', '../../../元素定位层/日常运维/日志管理/安全日志页面元素.resource'),
            ('Variables', '../../../测试数据层/公共数据.py'),
        ], kinds)
        # 行内注释不能混进参数，行号要对得上源码
        selenium = facts['imports'][0]
        self.assertEqual(2, selenium['line'])
        self.assertNotIn('#screenshot', selenium['args'])
        self.assertEqual('timeout=10    implicit_wait=10', selenium['args'])
        # 原文段落在，模型能直接看到 Library DateTime / MyTestLibrary 确实导入了
        self.assertIn('*** Settings ***', facts['settings'])
        self.assertIn('Library    DateTime', facts['settings'])
        self.assertIn('${操作时间}', facts['variables'])
        self.assertEqual([{'name': '安全日志列表断言', 'lineno': 12}],
                         facts['defined_keywords'])

    def test_missing_sections_are_simply_absent(self):
        facts = debug_context.file_facts(['*** Test Cases ***', 'A', '    Log    hi'])
        self.assertNotIn('imports', facts)
        self.assertNotIn('settings', facts)
        self.assertNotIn('defined_keywords', facts)


class LookupTermsTest(unittest.TestCase):
    def test_error_message_wins_and_line_call_is_added(self):
        terms = debug_context.lookup_terms(
            "No keyword with name 'Date Dec One Min' found.",
            '${操作时间减少一分钟}=    Date Dec One Min    ${操作时间}')
        self.assertEqual(['Date Dec One Min'], terms)

    def test_generic_error_falls_back_to_the_called_keyword(self):
        terms = debug_context.lookup_terms(
            "Element with locator 'xpath=//按钮' not found.",
            '${操作时间减少一分钟}=    Date Dec One Min    ${操作时间}')
        self.assertEqual(['Date Dec One Min'], terms)

    def test_assignment_and_variables_are_not_keywords(self):
        self.assertEqual([], debug_context.lookup_terms('', '${只看赋值}='))
        self.assertEqual([], debug_context.lookup_terms('', 'FOR'))

    def test_stage_terms_are_looked_up_before_the_failing_line_call(self):
        """前置里被吞掉的缺失关键字（Match Gaps）比当前出错行的 Click Element 更该查。"""
        terms = debug_context.lookup_terms(
            "Element with locator 'xpath=//按钮' not found.",
            '    Click Element    ${按钮}', extra_terms=['Match Gaps'])
        self.assertEqual(['Match Gaps', 'Click Element'], terms)


class _Workspace(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix='autocase-lookup-'))
        self.addCleanup(shutil.rmtree, self.root, True)
        (self.root / 'libspecs').mkdir()
        (self.root / 'libspecs' / 'MyTestLibrary_346145d.libspec').write_text(
            LIBSPEC, encoding='utf-8')
        target = self.root / TARGET_FILE
        target.parent.mkdir(parents=True)
        target.write_text(RESOURCE, encoding='utf-8')
        other = self.root / '页面对象层/日常运维/故障管理/故障管理页面操作.resource'
        other.parent.mkdir(parents=True)
        other.write_text(OTHER_RESOURCE, encoding='utf-8')

    def facts(self):
        return debug_context.file_facts(RESOURCE.splitlines())


class KeywordLookupTest(_Workspace):
    def test_library_definition_usage_and_import_status(self):
        lookup = debug_context.keyword_lookup(
            str(self.root), TARGET_FILE, self.facts()['imports'], ['Date Dec One Min'])
        self.assertEqual(1, len(lookup))
        entry = lookup[0]
        self.assertTrue(entry['found_in_project'])
        self.assertEqual([{'library': 'MyTestLibrary', 'libspec': 'MyTestLibrary_346145d.libspec'}],
                         entry['defined_in_libraries'])
        # 出错文件第 5 行确实导入了 MyTestLibrary
        self.assertTrue(entry['library_imported_by_failing_file'])
        # 别的资源文件里也在调用它，可以当同类写法参照
        files = [item['file'] for item in entry['used_in']]
        self.assertIn('页面对象层/日常运维/故障管理/故障管理页面操作.resource', files)
        self.assertIn('Date Dec One Min', entry['used_in'][0]['text'])

    def test_not_imported_library_is_reported_plainly(self):
        imports = [item for item in self.facts()['imports']
                   if item['target'] != 'MyTestLibrary']
        entry = debug_context.keyword_lookup(
            str(self.root), TARGET_FILE, imports, ['Date Dec One Min'])[0]
        self.assertTrue(entry['defined_in_libraries'])
        self.assertFalse(entry['library_imported_by_failing_file'])

    def test_user_keyword_definition_and_resource_import(self):
        other = '页面对象层/日常运维/故障管理/故障管理页面操作.resource'
        lookup = debug_context.keyword_lookup(
            str(self.root), TARGET_FILE, [], ['告警列表断言'])
        entry = lookup[0]
        self.assertEqual([{'name': '告警列表断言', 'file': other, 'line': 2}],
                         entry['defined_as_user_keyword'])
        self.assertFalse(entry['imported_by_failing_file'])
        lookup = debug_context.keyword_lookup(
            str(self.root), TARGET_FILE,
            [{'line': 9, 'kind': 'Resource',
              'target': '../故障管理/故障管理页面操作.resource', 'args': ''}],
            ['告警列表断言'])
        self.assertTrue(lookup[0]['imported_by_failing_file'])

    def test_missing_keyword_gets_similar_candidates(self):
        # 拼错/记错名字时：给最接近的现成关键字（库里和资源里都找）
        entry = debug_context.keyword_lookup(
            str(self.root), TARGET_FILE, self.facts()['imports'],
            ['Date Dec One Minute'])[0]
        self.assertFalse(entry['found_in_project'])
        names = [item['name'] for item in entry['similar_keywords']]
        self.assertIn('Date Dec One Min', names)
        self.assertEqual('library', entry['similar_keywords'][0]['source'])

    def test_plain_missing_keyword_has_no_similar_noise(self):
        entry = debug_context.keyword_lookup(
            str(self.root), TARGET_FILE, self.facts()['imports'],
            ['Totally Unrelated Thing'])[0]
        self.assertFalse(entry['found_in_project'])
        self.assertNotIn('similar_keywords', entry)
        self.assertNotIn('defined_in_libraries', entry)


class LibraryImportProbeTest(unittest.TestCase):
    """库装没装必须问运行时：libspec 只是文档，工程里带着它不代表能 import。"""

    class _Result(object):
        def __init__(self, stdout):
            self.stdout = stdout
            self.stderr = ''
            self.returncode = 0

    def _probe(self, stdout, imports, python='py.exe'):
        with mock.patch.object(debug_context.subprocess, 'run',
                               return_value=self._Result(stdout)) as patched:
            rows = debug_context.library_imports('ws', imports, python=python)
        return rows, patched

    def test_runtime_import_error_is_reported(self):
        stdout = json.dumps([
            {'name': 'DateTime', 'line': 4, 'ok': True, 'error': ''},
            {'name': 'MyTestLibrary', 'line': 5, 'ok': False,
             'error': "Importing test library 'MyTestLibrary' failed: "
                      "ModuleNotFoundError: No module named 'MyTestLibrary'"},
        ])
        rows, patched = self._probe(stdout, [
            {'line': 4, 'kind': 'Library', 'target': 'DateTime', 'args': ''},
            {'line': 5, 'kind': 'Library', 'target': 'MyTestLibrary', 'args': ''},
        ])
        self.assertTrue(rows[0]['ok'])
        self.assertFalse(rows[1]['ok'])
        self.assertIn('ModuleNotFoundError', rows[1]['error'])
        # 用项目自己的 Python 探，且在工作区目录下跑（相对路径的库要能解析）
        cmd, kwargs = patched.call_args[0][0], patched.call_args[1]
        self.assertEqual(['py.exe', '-c'], cmd[:2])
        self.assertEqual('ws', kwargs['cwd'])

    def test_unresolvable_imports_are_not_probed(self):
        imports = [
            {'line': 1, 'kind': 'Library', 'target': '${CURDIR}/mylib.py', 'args': ''},
            {'line': 2, 'kind': 'Resource', 'target': 'x.resource', 'args': ''},
            {'line': 3, 'kind': 'Library', 'target': 'MyLib',
             'args': 'a    WITH NAME    Alias'},
        ]
        rows, patched = self._probe('[]', imports)
        self.assertEqual([], rows)
        sent = json.loads(patched.call_args[1]['input'])
        # 变量路径、Resource 都不探；WITH NAME 及其后的别名不算导入参数
        self.assertEqual([{'name': 'MyLib', 'args': ['a'], 'line': 3}], sent)

    def test_probe_crash_is_not_a_verdict(self):
        rows, _ = self._probe(json.dumps({'fatal': 'robot 不可用'}),
                              [{'line': 1, 'kind': 'Library', 'target': 'X', 'args': ''}])
        self.assertEqual([], rows)

    def test_keyword_lookup_marks_unavailable_library(self):
        workspace = Path(tempfile.mkdtemp(prefix='autocase-probe-'))
        self.addCleanup(shutil.rmtree, workspace, True)
        (workspace / 'libspecs').mkdir()
        (workspace / 'libspecs' / 'MyTestLibrary_346145d.libspec').write_text(
            LIBSPEC, encoding='utf-8')
        entry = debug_context.keyword_lookup(
            str(workspace), TARGET_FILE,
            [{'line': 5, 'kind': 'Library', 'target': 'MyTestLibrary', 'args': ''}],
            ['Date Dec One Min'],
            lib_status=[{'name': 'MyTestLibrary', 'ok': False,
                         'error': "Importing test library 'MyTestLibrary' failed: "
                                  "ModuleNotFoundError: No module named 'MyTestLibrary'"}])[0]
        self.assertFalse(entry['defined_in_libraries'][0]['import_ok'])
        self.assertIn('ModuleNotFoundError',
                      entry['defined_in_libraries'][0]['import_error'])
        self.assertTrue(entry['library_unavailable'])


class PacketContextTest(_Workspace):
    """_packet 确实把上面两类材料带进给模型的 JSON。"""

    def test_packet_carries_imports_settings_and_lookup(self):
        debug_dir = self.root / 'run' / 'debug'
        debug_dir.mkdir(parents=True)
        state = {
            'status': 'failed', 'current': 1, 'total': 1,
            'test': '安全日志', 'file': 'case.robot', 'workspace': str(self.root),
            'error': "No keyword with name 'Date Dec One Min' found.",
            'steps': [{'no': 1, 'name': '安全日志列表断言', 'status': 'failed',
                       'ms': 100, 'lineno': 3}],
            'frame': {'path': ['安全日志列表断言', 'Date Dec One Min'],
                      'lineno': 13, 'kw': '安全日志列表断言',
                      'kw_start': 12, 'kw_end': 14, 'file': TARGET_FILE},
        }
        packet = debug_analysis._packet(debug_dir, state)
        self.assertIn('Library    MyTestLibrary', packet['file_settings'])
        self.assertIn('${操作时间}', packet['file_variables'])
        targets = [item['target'] for item in packet['file_imports']]
        self.assertIn('MyTestLibrary', targets)
        self.assertEqual(['安全日志列表断言'],
                         [item['name'] for item in packet['defined_keywords']])
        lookup = packet['keyword_lookup'][0]
        self.assertEqual('Date Dec One Min', lookup['asked'])
        self.assertTrue(lookup['found_in_project'])
        self.assertTrue(lookup['library_imported_by_failing_file'])
        # 关键字正文要完整（这里包含最后一行调用）
        self.assertIn('Date Dec One Min', packet['keyword'])

    def test_lookup_failure_does_not_break_the_packet(self):
        debug_dir = self.root / 'run2' / 'debug'
        debug_dir.mkdir(parents=True)
        state = {
            'status': 'failed', 'current': 1, 'total': 1,
            'test': 'x', 'file': 'case.robot', 'workspace': str(self.root),
            'error': "No keyword with name 'Date Dec One Min' found.",
            'steps': [], 'frame': None,
        }
        orig = debug_context.keyword_lookup
        debug_context.keyword_lookup = lambda *a, **k: (_ for _ in ()).throw(RuntimeError('boom'))
        try:
            packet = debug_analysis._packet(debug_dir, state)
        finally:
            debug_context.keyword_lookup = orig
        self.assertNotIn('keyword_lookup', packet)
        self.assertIn('No keyword with name', packet['error'])


class VariableDefsTest(unittest.TestCase):
    """出错行里的 ${变量} 定义在哪：Resource 链的 *** Variables *** 与 Variables 导入的 .py。"""

    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix='autocase-vardefs-'))
        self.addCleanup(shutil.rmtree, self.root, True)
        (self.root / '元素定位层').mkdir()
        (self.root / '页面对象层').mkdir()
        (self.root / '测试数据层').mkdir()
        (self.root / '元素定位层' / '菜单页面元素.resource').write_text(
            '*** Variables ***\n'
            '${一级菜单日常运维}    //div[text()="日常运维"]\n'
            '${二级菜单日志管理}    //div[text()="日志管理"]\n',
            encoding='utf-8')
        (self.root / '测试数据层' / '公共数据.py').write_text(
            '# 公共数据\nemail = "admin@ailink.com"\nurl = "https://192.168.1.1/"\n',
            encoding='utf-8')
        (self.root / '页面对象层' / '菜单页面操作.resource').write_text(
            '*** Settings ***\n'
            'Resource    ../元素定位层/菜单页面元素.resource\n'
            'Variables    ../测试数据层/公共数据.py\n\n'
            '*** Keywords ***\n'
            '点击日常运维\n'
            '    Click Element    ${一级菜单日常运维}\n',
            encoding='utf-8')
        self.source = '页面对象层/菜单页面操作.resource'

    def test_var_names_in_line_skips_non_scalar_and_extensions(self):
        names = debug_context.var_names_in_line(
            '    Log    ${a} @{list} &{dict} ${b}[0] ${c.attr} %{ENV} ${a}')
        self.assertEqual(['a', 'b', 'c'], names)

    def test_defs_found_in_resource_chain(self):
        imports = debug_context._file_imports(self.root, self.source)
        defs = debug_context.variable_defs(
            str(self.root), self.source, imports,
            ['    Click Element    ${一级菜单日常运维}'])
        self.assertEqual(1, len(defs))
        item = defs[0]
        self.assertEqual('一级菜单日常运维', item['name'])
        self.assertEqual('元素定位层/菜单页面元素.resource', item['file'])
        self.assertEqual(2, item['line'])
        self.assertEqual('variables', item['kind'])
        self.assertIn('//div[text()="日常运维"]', item['text'])

    def test_defs_found_in_python_variable_file(self):
        imports = debug_context._file_imports(self.root, self.source)
        defs = debug_context.variable_defs(
            str(self.root), self.source, imports, ['    Input Text    id=x    ${email}'])
        self.assertEqual(1, len(defs))
        self.assertEqual('测试数据层/公共数据.py', defs[0]['file'])
        self.assertEqual(2, defs[0]['line'])
        self.assertEqual('python', defs[0]['kind'])
        # Robot 变量名不区分大小写：大写引用也能找到小写定义。
        loose = debug_context.variable_defs(
            str(self.root), self.source, imports, ['    Input Text    id=x    ${EMAIL}'])
        self.assertEqual('测试数据层/公共数据.py', loose[0]['file'])

    def test_unknown_variable_is_absent(self):
        imports = debug_context._file_imports(self.root, self.source)
        self.assertEqual([], debug_context.variable_defs(
            str(self.root), self.source, imports, ['    Click Element    ${不存在}']))

    def test_circular_import_is_safe(self):
        (self.root / '页面对象层' / 'A.resource').write_text(
            '*** Settings ***\nResource    B.resource\n', encoding='utf-8')
        (self.root / '页面对象层' / 'B.resource').write_text(
            '*** Settings ***\nResource    A.resource\n', encoding='utf-8')
        chain = debug_context.resource_chain(str(self.root), '页面对象层/A.resource')
        self.assertEqual(['页面对象层/B.resource'], chain)

    def test_packet_carries_variable_defs_and_writable_files(self):
        debug_dir = self.root / 'run' / 'debug'
        debug_dir.mkdir(parents=True)
        state = {
            'status': 'failed', 'current': 1, 'total': 1,
            'test': '菜单', 'file': '用例.robot', 'workspace': str(self.root),
            'error': "Element with locator '//div[text()=\"日常运维\"]' not found.",
            'steps': [{'no': 1, 'name': '点击日常运维', 'status': 'failed', 'ms': 10}],
            'frame': {'path': ['点击日常运维', 'Click Element'],
                      'lineno': 7, 'kw': '点击日常运维', 'kw_start': 6, 'kw_end': 7,
                      'file': self.source},
        }
        (self.root / '用例.robot').write_text(
            '*** Settings ***\nResource    页面对象层/菜单页面操作.resource\n', encoding='utf-8')
        packet = debug_analysis._packet(debug_dir, state)
        self.assertEqual('一级菜单日常运维', packet['variable_defs'][0]['name'])
        files = packet['writable_files']
        self.assertIn('用例.robot', files)
        self.assertIn(self.source, files)
        self.assertIn('元素定位层/菜单页面元素.resource', files)
        self.assertIn('测试数据层/公共数据.py', files)


class SetupKeywordsTest(unittest.TestCase):
    """顺着用例的 Suite Setup 追到关键字定义和变量值（账号/密码常藏在公共资源/变量文件里）。"""

    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix='autocase-setup-'))
        self.addCleanup(shutil.rmtree, self.root, True)
        (self.root / '用例').mkdir()
        (self.root / '资源').mkdir()
        (self.root / '数据').mkdir()
        (self.root / '用例' / '登录用例.robot').write_text(
            '*** Settings ***\n'
            'Resource    ../资源/公共前置.resource\n'
            'Suite Setup    打开浏览器并登录网管IMS\n'
            '\n'
            '*** Test Cases ***\n'
            '测试\n'
            '    [Setup]    准备数据\n'
            '    Log    hi\n', encoding='utf-8')
        (self.root / '资源' / '公共前置.resource').write_text(
            '*** Settings ***\n'
            'Variables    ../数据/公共数据.py\n'
            '\n'
            '*** Keywords ***\n'
            '打开浏览器并登录网管IMS\n'
            '    Open Browser    ${ims_url}    gc\n'
            '    登录    admin@cmcc.com    ${passwd}\n'
            '\n'
            '准备数据\n'
            '    Log    ${passwd}\n', encoding='utf-8')
        (self.root / '数据' / '公共数据.py').write_text(
            'email = "admin@ailink.com"\n'
            'passwd = "Ailink123456"\n'
            'ims_url = "https://192.168.23.50"\n', encoding='utf-8')

    def test_setup_keyword_body_and_variable_defs_are_resolved(self):
        items = debug_context.setup_keywords(str(self.root), '用例/登录用例.robot')
        self.assertEqual(2, len(items))
        suite = items[0]
        self.assertEqual('Suite Setup', suite['setting'])
        self.assertEqual('打开浏览器并登录网管IMS', suite['name'])
        self.assertEqual('资源/公共前置.resource', suite['file'])
        self.assertEqual(5, suite['line'])
        body = '\n'.join(row['text'] for row in suite['body'])
        self.assertIn('admin@cmcc.com', body)
        self.assertIn('${passwd}', body)
        self.assertNotIn('准备数据', body, '正文不能串到下一个关键字')
        vars_by_name = {v['name']: v for v in suite['variables']}
        self.assertIn('passwd', vars_by_name)
        self.assertEqual('数据/公共数据.py', vars_by_name['passwd']['file'])
        self.assertEqual(2, vars_by_name['passwd']['line'])
        self.assertIn('Ailink123456', vars_by_name['passwd']['text'])
        self.assertIn('ims_url', vars_by_name)
        # 用例体里的 [Setup] 也要追到定义
        self.assertEqual('[Setup]', items[1]['setting'])
        self.assertEqual('准备数据', items[1]['name'])
        self.assertEqual('资源/公共前置.resource', items[1]['file'])


if __name__ == '__main__':
    unittest.main()
