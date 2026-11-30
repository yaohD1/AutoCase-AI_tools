"""执行页右侧「看代码」用的只读接口：`runner.source_of()`。

这个接口把一个前端传来的相对路径拼到工作区后面再读盘，所以测试的重点不是
「能不能读出文件」，而是「能不能被绕过」：绝对路径、`..`、软链接都要挡住。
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
        self.assertTrue(issubclass(runner.RunnerNotFound, runner.RunnerError))


if __name__ == '__main__':
    unittest.main()
