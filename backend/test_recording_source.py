"""执行页右侧「看代码」用的只读接口：`runner.source_of()`，以及调试页的就地改代码。

这个接口把一个前端传来的相对路径拼到工作区后面再读盘，所以测试的重点不是
「能不能读出文件」，而是「能不能被绕过」：绝对路径、`..`、软链接都要挡住。
写那侧（`save_source`）比读更严，还要保证三件事：**校验不过不落盘、字节层面
别把 CRLF/GBK 改成别的、改之前留一份能恢复的**。
"""
import tempfile
import unittest
from pathlib import Path

from app.services.recording import runner


class SourceTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.ws = self.root / '工作区'
        (self.ws / '测试用例层' / '大屏').mkdir(parents=True)

    def tearDown(self):
        self._tmp.cleanup()

    def write(self, rel, text, encoding='utf-8'):
        path = self.ws / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(text.encode(encoding))
        return path

    # ---------- 正常读取 ----------

    def test_reads_robot_file(self):
        body = '*** Settings ***\nLibrary    SeleniumLibrary\n\n*** Test Cases ***\n登录\n    打开浏览器\n'
        self.write('测试用例层/大屏/登录.robot', body)
        data = runner.source_of(str(self.ws), '测试用例层/大屏/登录.robot')
        self.assertEqual(data['name'], '登录.robot')
        self.assertEqual(data['dir'], '测试用例层/大屏')
        self.assertEqual(data['language'], 'robotframework')
        self.assertEqual(data['content'], body.rstrip('\n'))
        self.assertEqual(data['lines'], 6)      # 含一个空行，末尾换行不算
        self.assertFalse(data['truncated'])

    def test_blank_lines_are_counted(self):
        self.write('a.robot', '第一条\n\n\n第二条\n')
        data = runner.source_of(str(self.ws), 'a.robot')
        self.assertEqual(data['lines'], 4)
        self.assertEqual(data['content'].count('\n'), 3)

    def test_no_trailing_newline(self):
        self.write('a.robot', '只有一行')
        data = runner.source_of(str(self.ws), 'a.robot')
        self.assertEqual(data['lines'], 1)
        self.assertEqual(data['content'], '只有一行')

    def test_empty_file(self):
        self.write('a.robot', '')
        data = runner.source_of(str(self.ws), 'a.robot')
        self.assertEqual(data['content'], '')
        self.assertEqual(data['lines'], 0)

    def test_crlf_is_normalized(self):
        """目标项目里的脚本是 CRLF 写的。不统一换行，行号列会带不可见的 \\r。"""
        self.write('a.robot', '第一行\r\n第二行\r\n第三行\r\n')
        data = runner.source_of(str(self.ws), 'a.robot')
        self.assertNotIn('\r', data['content'])
        self.assertEqual(data['lines'], 3)

    def test_utf8_bom(self):
        # encoding='utf-8-sig' 写出去时自己会加 BOM，这里不能再手写一个
        self.write('a.robot', '*** Settings ***\n', encoding='utf-8-sig')
        data = runner.source_of(str(self.ws), 'a.robot')
        self.assertEqual(data['encoding'], 'utf-8-sig')
        self.assertFalse(data['content'].startswith('\ufeff'))

    def test_gbk_fallback(self):
        """项目里还有 GBK 的老脚本，按 utf-8 读会得到一屏问号。"""
        self.write('老脚本.robot', '*** Settings ***\n# 中文注释\n', encoding='gbk')
        data = runner.source_of(str(self.ws), '老脚本.robot')
        self.assertEqual(data['encoding'], 'gbk')
        self.assertIn('中文注释', data['content'])

    def test_language_by_suffix(self):
        cases = {
            'a.robot': 'robotframework',
            'b.resource': 'robotframework',
            'c.ts': 'typescript',
            'd.js': 'javascript',
            'e.json': 'json',
            'f.yaml': 'yaml',
            'g.md': 'markdown',
            'h.py': 'python',
            'i.txt': 'plaintext',
        }
        for name, language in cases.items():
            self.write(name, 'x')
            self.assertEqual(
                runner.source_of(str(self.ws), name)['language'], language, name)

    def test_case_insensitive_suffix(self):
        self.write('A.ROBOT', 'x')
        self.assertEqual(runner.source_of(str(self.ws), 'A.ROBOT')['language'], 'robotframework')

    # ---------- 路径校验 ----------

    def test_rejects_parent_escape(self):
        self.write('../外面.robot', 'secret')
        for bad in ('../外面.robot', '测试用例层/../../外面.robot', '..\\外面.robot'):
            with self.assertRaises(runner.RunnerError) as ctx:
                runner.source_of(str(self.ws), bad)
            self.assertEqual(ctx.exception.status, 400, bad)

    def test_rejects_absolute_path(self):
        outside = self.root / '外面.robot'
        outside.write_text('secret', encoding='utf-8')
        for bad in (str(outside), str(outside).replace('\\', '/'), 'C:/Windows/win.ini'):
            with self.assertRaises(runner.RunnerError, msg=bad):
                runner.source_of(str(self.ws), bad)

    def test_rejects_dot_dot_in_middle_after_resolve(self):
        """`a/../a/../..` 这种绕一圈的写法也要挡：判据是 resolve 后的落点。"""
        self.write('a.robot', 'x')
        with self.assertRaises(runner.RunnerError):
            runner.source_of(str(self.ws), 'x/../../a.robot')

    def test_rejects_symlink_escape(self):
        """Windows 上建软链要权限，建不出来就跳过——不能因为环境跳过整个用例。"""
        outside = self.root / '外面.robot'
        outside.write_text('secret', encoding='utf-8')
        link = self.ws / '链接.robot'
        try:
            link.symlink_to(outside)
        except (OSError, NotImplementedError):
            self.skipTest('这台机器建不了软链接')
        with self.assertRaises(runner.RunnerError) as ctx:
            runner.source_of(str(self.ws), '链接.robot')
        self.assertEqual(str(ctx.exception), '文件不在工作区内')

    def test_rejects_suffix_outside_whitelist(self):
        for bad in ('.env', 'config.pem', 'run.exe', 'a.bat', '没有后缀'):
            self.write(bad, 'x')
            with self.assertRaises(runner.RunnerError) as ctx:
                runner.source_of(str(self.ws), bad)
            self.assertIn('不能在这里查看', str(ctx.exception), bad)

    def test_empty_path(self):
        for bad in ('', '   ', None):
            with self.assertRaises(runner.RunnerError) as ctx:
                runner.source_of(str(self.ws), bad)
            self.assertIn('没有指定文件', str(ctx.exception))

    def test_too_long_path(self):
        with self.assertRaises(runner.RunnerError) as ctx:
            runner.source_of(str(self.ws), 'a' * 401 + '.robot')
        self.assertIn('太长', str(ctx.exception))

    def test_missing_file_is_404(self):
        with self.assertRaises(runner.RunnerNotFound) as ctx:
            runner.source_of(str(self.ws), '测试用例层/没有这个.robot')
        self.assertEqual(ctx.exception.status, 404)

    def test_directory_is_404(self):
        (self.ws / '目录.robot').mkdir()
        with self.assertRaises(runner.RunnerNotFound):
            runner.source_of(str(self.ws), '目录.robot')

    # ---------- 截断 ----------

    def test_truncates_by_lines(self):
        body = '\n'.join('第%d行' % i for i in range(runner.SOURCE_MAX_LINES + 20))
        self.write('长.robot', body)
        data = runner.source_of(str(self.ws), '长.robot')
        self.assertTrue(data['truncated'])
        self.assertEqual(data['lines'], runner.SOURCE_MAX_LINES)

    def test_truncates_by_bytes(self):
        # 1MB 上下：这里直接造一个超过上限的文件，确认只读前面那一段
        self.write('大.robot', 'x' * (runner.SOURCE_LIMIT + 1024))
        data = runner.source_of(str(self.ws), '大.robot')
        self.assertTrue(data['truncated'])
        self.assertLessEqual(len(data['content']), runner.SOURCE_LIMIT)

    def test_size_is_reported_for_small_file(self):
        self.write('a.robot', 'abc')
        data = runner.source_of(str(self.ws), 'a.robot')
        self.assertEqual(data['size'], 3)
        self.assertFalse(data['truncated'])

    # ---------- 路由契约 ----------

    def test_route_maps_status(self):
        """路由靠异常自带的 status 区分 400/404，别在路由里再判一次字符串。"""
        self.assertEqual(getattr(runner.RunnerError('x'), 'status', None), 400)
        self.assertEqual(getattr(runner.RunnerNotFound('x'), 'status', None), 404)
        self.assertEqual(getattr(runner.RunnerConflict('x'), 'status', None), 409)
        self.assertTrue(issubclass(runner.RunnerNotFound, runner.RunnerError))
        self.assertTrue(issubclass(runner.RunnerConflict, runner.RunnerError))


class SourceWriteBase(unittest.TestCase):
    """写那侧的公共夹具：一个临时工作区 + 两个帮手。"""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.ws = self.root / '工作区'
        (self.ws / '用例').mkdir(parents=True)

    def tearDown(self):
        self._tmp.cleanup()

    def write(self, rel, text, encoding='utf-8'):
        path = self.ws / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(text.encode(encoding))
        return path

    def save(self, rel, text, **kwargs):
        return runner.save_source(str(self.ws), rel, text, **kwargs)


class SaveSourceTest(SourceWriteBase):
    """调试页就地改代码：写盘那一步的契约。

    这里不真的调 robot：校验是 `_rf_dryrun` 的事，测试只关心「它说不通过时，
    磁盘有没有被动过」。真实 robot 的行为在 test_recording_source_live.py 里
    （需要项目环境，默认跳过）。
    """

    # ---------- 正常写入 ----------

    def test_writes_content(self):
        path = self.write('用例/登录.robot', '*** Test Cases ***\n登录\n    Log    a\n')
        data = self.save('用例/登录.robot', '*** Test Cases ***\n登录\n    Log    b\n')
        self.assertFalse(data['unchanged'])
        self.assertEqual(data['lines'], 3)
        self.assertIn('Log    b', path.read_text(encoding='utf-8'))

    def test_same_content_is_not_rewritten(self):
        """没改动就别动 mtime：否则「保存」会让文件的修改时间凭空变一次。"""
        self.write('用例/登录.robot', '*** Test Cases ***\n登录\n    Log    a\n')
        before = (self.ws / '用例/登录.robot').stat().st_mtime
        data = self.save('用例/登录.robot', '*** Test Cases ***\n登录\n    Log    a')
        self.assertTrue(data['unchanged'])
        self.assertEqual((self.ws / '用例/登录.robot').stat().st_mtime, before)

    def test_preserves_crlf(self):
        """目标项目里的脚本是 CRLF 写的。整份变 LF 会把 diff 弄成「全改了」。"""
        path = self.write('用例/登录.robot', '*** Test Cases ***\r\n登录\r\n    Log    a\r\n')
        self.save('用例/登录.robot', '*** Test Cases ***\n登录\n    Log    b\n')
        raw = path.read_bytes()
        self.assertIn(b'\r\n', raw)
        self.assertNotIn(b'Log    b\n', raw)

    def test_preserves_trailing_newline(self):
        path = self.write('用例/登录.robot', '*** Test Cases ***\n登录\n')
        self.save('用例/登录.robot', '*** Test Cases ***\n登录')
        self.assertTrue(path.read_bytes().endswith(b'\n'))

    def test_no_trailing_newline_stays_without(self):
        path = self.write('用例/登录.robot', '*** Test Cases ***')
        self.save('用例/登录.robot', '*** Test Cases ***\n登录')
        self.assertFalse(path.read_bytes().endswith(b'\n'))

    def test_gbk_file_stays_gbk(self):
        """老脚本可能是 GBK 的。按 utf-8 写回去会变成半边乱码。"""
        path = self.write('用例/老.robot', '*** Test Cases ***\n登录\n# 中文注释\n', encoding='gbk')
        self.save('用例/老.robot', '*** Test Cases ***\n登录\n# 中文注释改过\n')
        self.assertIn('中文注释改过', path.read_bytes().decode('gbk'))

    def test_bom_is_kept(self):
        path = self.write('用例/登录.robot', '*** Test Cases ***\n登录\n', encoding='utf-8-sig')
        self.save('用例/登录.robot', '*** Test Cases ***\n登录\n    Log    a\n')
        self.assertTrue(path.read_bytes().startswith(b'\xef\xbb\xbf'))

    # ---------- 校验 ----------

    def test_validation_failure_keeps_file(self):
        """校验不通过时磁盘必须一个字节都没动，这样前端收到 400 就不必再回滚。"""
        path = self.write('用例/登录.robot', '*** Test Cases ***\n登录\n')
        before = path.read_bytes()
        original = runner._rf_dryrun
        runner._rf_dryrun = lambda root, probe: (False, "No keyword with name '乱写' found.", 0.01)
        try:
            with self.assertRaises(runner.RunnerError) as ctx:
                self.save('用例/登录.robot', '*** Test Cases ***\n登录\n    乱写\n')
        finally:
            runner._rf_dryrun = original
        self.assertIn('No keyword', str(ctx.exception))
        self.assertEqual(path.read_bytes(), before)

    def test_validation_failure_leaves_no_probe(self):
        """校验用的是同目录临时副本，失败后不能留在用户目录里。"""
        self.write('用例/登录.robot', '*** Test Cases ***\n登录\n')
        original = runner._rf_dryrun
        runner._rf_dryrun = lambda root, probe: (False, '坏了', 0.01)
        try:
            with self.assertRaises(runner.RunnerError):
                self.save('用例/登录.robot', '*** Test Cases ***\n登录\n    乱写\n')
        finally:
            runner._rf_dryrun = original
        leftovers = list((self.ws / '用例').glob('*%s*' % runner.PROBE_MARK))
        self.assertEqual(leftovers, [])

    def test_validate_false_skips_probe(self):
        self.write('用例/登录.robot', '*** Test Cases ***\n登录\n')
        called = []
        original = runner._rf_dryrun
        runner._rf_dryrun = lambda root, probe: called.append(probe) or (True, '', 0)
        try:
            self.save('用例/登录.robot', '*** Test Cases ***\n登录\n    Log    a\n', validate=False)
        finally:
            runner._rf_dryrun = original
        self.assertEqual(called, [])

    def test_resource_is_dryrun_via_probe(self):
        """`.resource` 不能直接交给 robot（会报 Unsupported file format），
        但保存前同样要校验：`_rf_dryrun` 会用临时包装 .robot 去解析它。"""
        self.write('用例/公共.resource', '*** Keywords ***\n打开\n    Log    a\n')
        called = []
        original = runner._rf_dryrun
        runner._rf_dryrun = lambda root, probe: called.append(probe) or (True, '', 0)
        try:
            self.save('用例/公共.resource', '*** Keywords ***\n打开\n    Log    b\n')
        finally:
            runner._rf_dryrun = original
        self.assertEqual(len(called), 1)
        self.assertTrue(str(called[0]).endswith('.resource'))

    def test_resource_validation_failure_keeps_file(self):
        """资源文件校验不通过时也不落盘、不留临时副本。"""
        path = self.write('用例/公共.resource', '*** Keywords ***\n打开\n    Log    a\n')
        before = path.read_bytes()
        original = runner._rf_dryrun
        runner._rf_dryrun = lambda root, probe: (False, "Error in file 'x.resource': bad", 0.01)
        try:
            with self.assertRaises(runner.RunnerError):
                self.save('用例/公共.resource', '*** Keywords ***\n打开\n    Log    b\n')
        finally:
            runner._rf_dryrun = original
        self.assertEqual(path.read_bytes(), before)
        leftovers = list((self.ws / '用例').glob('*%s*' % runner.PROBE_MARK))
        self.assertEqual(leftovers, [])

    def test_preexisting_library_error_does_not_block_save(self):
        """原文件里的库加载失败（环境缺库）不能挡住对其它行的修改。

        例如登录资源里 `Library MyTestLibrary2` 没装，dryrun 会报 Importing test library
        failed；AI 改法去掉吞错的 Run Keyword And Ignore Error 时不应因此写不进去。
        """
        path = self.write('用例/公共.resource', '*** Keywords ***\n打开\n    Log    a\n')
        calls = []
        original = runner._rf_dryrun
        message = ("Error in file 'x.resource': Importing test library 'MissingLib' failed: "
                   "ModuleNotFoundError: No module named 'MissingLib'")

        def fake(root, probe):
            calls.append(probe)
            return False, message, 0.01

        runner._rf_dryrun = fake
        try:
            data = self.save('用例/公共.resource', '*** Keywords ***\n打开\n    Log    b\n')
        finally:
            runner._rf_dryrun = original
        self.assertIn('Log    b', path.read_text(encoding='utf-8'))
        self.assertTrue(data['checked']['ok'])
        self.assertIn('原有的库加载错误', data['checked']['note'])
        self.assertEqual(2, len(calls), '先校验新内容，失败后再用原文做基线')

    def test_new_library_error_is_rejected(self):
        """原来没有库错误、修改后新增了错误 Library：必须拒绝且不写盘。"""
        path = self.write('用例/公共.resource', '*** Keywords ***\n打开\n    Log    a\n')
        before = path.read_bytes()
        calls = []
        original = runner._rf_dryrun

        def fake(root, probe):
            calls.append(probe)
            if len(calls) == 1:
                return False, ("Error in file 'x.resource': Importing test library 'BadLib' "
                               "failed: No module named 'BadLib'"), 0.01
            return True, '', 0.01

        runner._rf_dryrun = fake
        try:
            with self.assertRaises(runner.RunnerError) as ctx:
                self.save('用例/公共.resource', '*** Keywords ***\n打开\n    Library    BadLib\n')
        finally:
            runner._rf_dryrun = original
        self.assertIn('BadLib', str(ctx.exception))
        self.assertEqual(path.read_bytes(), before)

    def test_validation_message_hides_probe_name(self):
        """校验报错里的临时副本名要换回真实文件名，用户才认得出来。"""
        self.write('用例/公共.resource', '*** Keywords ***\n打开\n    Log    a\n')
        original = runner._rf_dryrun
        runner._rf_dryrun = lambda root, probe: (
            False, "Error in file '%s': Bad" % probe.name, 0.01)
        try:
            with self.assertRaises(runner.RunnerError) as ctx:
                self.save('用例/公共.resource', '*** Keywords ***\n打开\n    Log    b\n')
        finally:
            runner._rf_dryrun = original
        message = str(ctx.exception)
        self.assertIn('公共.resource', message)
        self.assertNotIn(runner.PROBE_MARK, message)

    # ---------- 并发与边界 ----------

    def test_mtime_conflict(self):
        """前端读到的是旧内容、磁盘上已经换了新版本：不能拿旧的盖新的。"""
        path = self.write('用例/登录.robot', '*** Test Cases ***\n登录\n')
        stale = path.stat().st_mtime - 5
        with self.assertRaises(runner.RunnerConflict):
            self.save('用例/登录.robot', '*** Test Cases ***\n登录\n    Log    a\n',
                      expect_mtime=stale)

    def test_matching_mtime_passes(self):
        path = self.write('用例/登录.robot', '*** Test Cases ***\n登录\n')
        data = self.save('用例/登录.robot', '*** Test Cases ***\n登录\n    Log    a\n',
                         expect_mtime=path.stat().st_mtime)
        self.assertFalse(data['unchanged'])

    def test_rejects_suffix_outside_write_whitelist(self):
        """「能看」不等于「能改」：.py 改了就是改执行环境，不是改用例。"""
        self.write('用例/run.py', 'print(1)\n')
        with self.assertRaises(runner.RunnerError):
            self.save('用例/run.py', 'print(2)\n')

    def test_rejects_traversal(self):
        with self.assertRaises(runner.RunnerError):
            self.save('../外面.robot', 'x')

    def test_missing_file(self):
        with self.assertRaises(runner.RunnerNotFound):
            self.save('用例/没有.robot', 'x')

    def test_too_large(self):
        self.write('用例/大.robot', 'x\n')
        big = 'x' * (runner.SOURCE_WRITE_LIMIT + 10)
        with self.assertRaises(runner.RunnerError):
            self.save('用例/大.robot', big, validate=False)


class BackupTest(SourceWriteBase):
    """备份与恢复。"""

    def test_backup_keeps_previous_bytes(self):
        path = self.write('用例/登录.robot', '*** Test Cases ***\n登录\n')
        before = path.read_bytes()
        data = self.save('用例/登录.robot', '*** Test Cases ***\n登录\n    Log    a\n')
        self.assertTrue(data['backup'].endswith('.bak'))
        backup = self.ws / Path(data['backup'].replace('/', '\\'))
        self.assertEqual(backup.read_bytes(), before)

    def test_restore_brings_previous_back(self):
        path = self.write('用例/登录.robot', '*** Test Cases ***\n登录\n')
        before = path.read_bytes()
        self.save('用例/登录.robot', '*** Test Cases ***\n登录\n    Log    a\n')
        data = runner.restore_source(str(self.ws), '用例/登录.robot')
        self.assertTrue(data['restored'].endswith('.bak'))
        self.assertEqual(path.read_bytes(), before)

    def test_restore_without_backup(self):
        self.write('用例/登录.robot', '*** Test Cases ***\n登录\n')
        with self.assertRaises(runner.RunnerError):
            runner.restore_source(str(self.ws), '用例/登录.robot')

    def test_backups_are_capped(self):
        self.write('用例/登录.robot', '*** Test Cases ***\n登录\n')
        for index in range(runner.BACKUP_KEEP + 4):
            self.save('用例/登录.robot', '*** Test Cases ***\n登录\n    Log    %d\n' % index,
                      validate=False)
        rows = runner._backups_for(self.ws, Path('用例/登录.robot'), self.ws / '用例/登录.robot')
        self.assertEqual(len(rows), runner.BACKUP_KEEP)

    def test_source_of_reports_backups(self):
        """界面靠这个字段决定「恢复上一版」要不要出现。"""
        self.write('用例/登录.robot', '*** Test Cases ***\n登录\n')
        self.assertEqual(runner.source_of(str(self.ws), '用例/登录.robot')['backups'], [])
        self.save('用例/登录.robot', '*** Test Cases ***\n登录\n    Log    a\n')
        rows = runner.source_of(str(self.ws), '用例/登录.robot')['backups']
        self.assertEqual(len(rows), 1)
        self.assertTrue(rows[0]['name'].endswith('.bak'))


if __name__ == '__main__':
    unittest.main()
