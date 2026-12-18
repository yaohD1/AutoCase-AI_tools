# -*- coding: utf-8 -*-
"""chromedriver 共享缓存：版本解析、选择优先级、下载落盘与 runner 接入。"""
import io
import os
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock

from app.services.recording import chromedriver


def _zip_with(exe_bytes, member='chromedriver-win64/chromedriver.exe'):
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, 'w', zipfile.ZIP_DEFLATED) as archive:
        archive.writestr(member, exe_bytes)
    return buffer.getvalue()


class VersionTest(unittest.TestCase):
    def test_major(self):
        self.assertEqual(chromedriver.major('158.0.8127.108'), '158')
        self.assertEqual(chromedriver.major(' 157.0.8103.50 '), '157')
        self.assertIsNone(chromedriver.major(''))
        self.assertIsNone(chromedriver.major(None))

    def test_driver_version_reads_output(self):
        fake = mock.Mock(stdout='ChromeDriver 157.0.8103.50 (abc-def)\n', stderr='')
        with tempfile.TemporaryDirectory() as tmp:
            exe = Path(tmp) / 'chromedriver.exe'
            exe.write_bytes(b'x')
            with mock.patch.object(chromedriver.subprocess, 'run', return_value=fake):
                self.assertEqual(chromedriver.driver_version(exe), '157.0.8103.50')
            with mock.patch.object(chromedriver.subprocess, 'run', side_effect=OSError('no')):
                self.assertIsNone(chromedriver.driver_version(exe))

    def test_driver_version_missing_file(self):
        self.assertIsNone(chromedriver.driver_version(r'C:/no/such/chromedriver.exe'))
        self.assertIsNone(chromedriver.driver_version(''))


class CacheAndResolveTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.ws = self.root / 'ws'
        self.ws.mkdir()
        self.cache = self.root / 'cache'
        self.cache.mkdir()

    def tearDown(self):
        self._tmp.cleanup()

    def add_cached(self, version):
        folder = self.cache / version
        folder.mkdir(parents=True, exist_ok=True)
        exe = folder / chromedriver.DRIVER_NAME
        exe.write_bytes(b'x')
        return exe

    def add_project(self):
        tools = self.ws / 'tools'
        tools.mkdir(parents=True, exist_ok=True)
        exe = tools / chromedriver.DRIVER_NAME
        exe.write_bytes(b'x')
        return exe

    def test_find_cached_picks_largest_same_major(self):
        self.add_cached('158.0.8000.1')
        newer = self.add_cached('158.0.8127.107')
        self.add_cached('157.0.8103.50')
        path, version = chromedriver.find_cached('158', root=self.cache)
        self.assertEqual(path, newer)
        self.assertEqual(version, '158.0.8127.107')
        self.assertEqual(chromedriver.find_cached('159', root=self.cache), (None, ''))

    def test_status_prefers_matching_project_driver(self):
        self.add_project()
        with mock.patch.object(chromedriver, 'chrome_version', return_value='158.0.8127.108'), \
                mock.patch.object(chromedriver, '_version_of_file', return_value='158.0.8100.1'):
            info = chromedriver.status(self.ws)
        self.assertTrue(info['match'])
        self.assertEqual(info['source'], 'project')

    def test_status_mismatch_uses_cache_when_present(self):
        self.add_project()
        cached = self.add_cached('158.0.8127.107')
        with mock.patch.object(chromedriver, 'chrome_version', return_value='158.0.8127.108'), \
                mock.patch.object(chromedriver, 'cache_root', return_value=self.cache), \
                mock.patch.object(chromedriver, '_version_of_file', return_value='157.0.8103.50'):
            info = chromedriver.status(self.ws)
            self.assertFalse(info['match'])
            self.assertEqual(info['source'], 'cache')
            self.assertEqual(info['cached_path'], str(cached))

    def test_status_mismatch_without_cache(self):
        self.add_project()
        with mock.patch.object(chromedriver, 'chrome_version', return_value='158.0.8127.108'), \
                mock.patch.object(chromedriver, '_version_of_file', return_value='157.0.8103.50'), \
                mock.patch.object(chromedriver, 'cache_root', return_value=self.cache):
            info = chromedriver.status(self.ws)
        self.assertFalse(info['match'])
        self.assertEqual(info['source'], 'project-mismatch')
        self.assertIn('下载匹配驱动', info['reason'])

    def test_resolve_driver_priority(self):
        project = self.add_project()
        with mock.patch.object(chromedriver, 'chrome_version', return_value='158.0.8127.108'), \
                mock.patch.object(chromedriver, '_version_of_file', return_value='158.0.8100.1'):
            picked = chromedriver.resolve_driver(self.ws)
        self.assertEqual(picked['source'], 'project')
        self.assertEqual(picked['path'], str(project))

        cached = self.add_cached('158.0.8127.107')
        with mock.patch.object(chromedriver, 'chrome_version', return_value='158.0.8127.108'), \
                mock.patch.object(chromedriver, '_version_of_file', return_value='157.0.8103.50'), \
                mock.patch.object(chromedriver, 'cache_root', return_value=self.cache):
            picked = chromedriver.resolve_driver(self.ws)
        self.assertEqual(picked['source'], 'cache')
        self.assertEqual(picked['path'], str(cached))
        self.assertTrue(picked['matched'])

        with tempfile.TemporaryDirectory() as empty:
            with mock.patch.object(chromedriver, 'chrome_version', return_value='158.0.8127.108'), \
                    mock.patch.object(chromedriver, '_version_of_file', return_value='157.0.8103.50'), \
                    mock.patch.object(chromedriver, 'cache_root', return_value=Path(empty) / 'none'):
                picked = chromedriver.resolve_driver(self.ws)
        self.assertEqual(picked['source'], 'project-mismatch')
        self.assertFalse(picked['matched'])


class DownloadTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.cache = self.root / 'cache'

    def tearDown(self):
        self._tmp.cleanup()

    def test_download_writes_cache_and_validates(self):
        payload = _zip_with(b'MZ-fake')
        with mock.patch.object(chromedriver, '_known_good_version', return_value=''), \
                mock.patch.object(chromedriver, '_fetch', return_value=payload), \
                mock.patch.object(chromedriver, '_version_of_file', return_value='158.0.8127.108'):
            data = chromedriver.download('158.0.8127.108', root=self.cache)
        self.assertTrue(data['ok'])
        self.assertEqual(data['version'], '158.0.8127.108')
        self.assertTrue(Path(data['path']).is_file())
        self.assertEqual(Path(data['path']).parent.name, '158.0.8127.108')

    def test_download_falls_back_to_official_url(self):
        payload = _zip_with(b'MZ-fake')
        seen = []

        def fake_fetch(url, timeout=60):
            seen.append(url)
            if len(seen) == 1:
                raise OSError('mirror timeout')
            return payload

        with mock.patch.object(chromedriver, '_known_good_version', return_value=''), \
                mock.patch.object(chromedriver, '_fetch', side_effect=fake_fetch), \
                mock.patch.object(chromedriver, '_version_of_file', return_value='158.0.8127.108'):
            data = chromedriver.download('158.0.8127.108', root=self.cache)
        self.assertEqual(len(seen), 2)
        self.assertIn('cdn.npmmirror.com', seen[0])
        self.assertIn('storage.googleapis.com', seen[1])
        self.assertEqual(data['source'], seen[1])

    def test_download_all_sources_fail_raises(self):
        with mock.patch.object(chromedriver, '_known_good_version', return_value=''), \
                mock.patch.object(chromedriver, '_fetch', side_effect=OSError('offline')):
            with self.assertRaises(RuntimeError) as ctx:
                chromedriver.download('158.0.8127.108', root=self.cache)
        self.assertIn('下载驱动失败', str(ctx.exception))

    def test_download_bad_zip_raises_and_writes_nothing(self):
        with mock.patch.object(chromedriver, '_known_good_version', return_value=''), \
                mock.patch.object(chromedriver, '_fetch', return_value=b'not a zip'):
            with self.assertRaises(RuntimeError):
                chromedriver.download('158.0.8127.108', root=self.cache)
        self.assertEqual(list(self.cache.glob('**/*.exe')), [])

    def test_download_version_mismatch_raises(self):
        payload = _zip_with(b'MZ-fake')
        with mock.patch.object(chromedriver, '_known_good_version', return_value=''), \
                mock.patch.object(chromedriver, '_fetch', return_value=payload), \
                mock.patch.object(chromedriver, '_version_of_file', return_value='157.0.8103.50'):
            with self.assertRaises(RuntimeError) as ctx:
                chromedriver.download('158.0.8127.108', root=self.cache)
        self.assertIn('版本不对', str(ctx.exception))
        self.assertEqual(list(self.cache.glob('**/*.exe')), [])

    def test_download_without_chrome_version_raises(self):
        with mock.patch.object(chromedriver, 'chrome_version', return_value=None):
            with self.assertRaises(RuntimeError):
                chromedriver.download('', root=self.cache)


if __name__ == '__main__':
    unittest.main()


class EnvWiringTest(unittest.TestCase):
    """runner 接入选中的驱动、环境错误识别与 diagnose/debug_analysis 短路。"""

    def test_env_for_puts_cache_first_when_project_mismatch(self):
        from app.services.recording import runner
        picked = {'path': r'C:/cache/158.0.8127.107/chromedriver.exe',
                  'version': '158.0.8127.107', 'chrome_version': '158.0.8127.108',
                  'matched': True, 'source': 'cache'}
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / 'tools').mkdir()
            with mock.patch.object(chromedriver, 'resolve_driver', return_value=picked):
                env = runner._env_for(tmp)
        self.assertEqual(env['PATH'].split(os.pathsep)[0], str(Path(picked['path']).parent))

    def test_env_for_keeps_project_tools_when_matching(self):
        from app.services.recording import runner
        picked = {'path': r'C:/ws/tools/chromedriver.exe', 'version': '158.0.8127.108',
                  'chrome_version': '158.0.8127.108', 'matched': True, 'source': 'project'}
        with tempfile.TemporaryDirectory() as tmp:
            tools = Path(tmp) / 'tools'
            tools.mkdir()
            with mock.patch.object(chromedriver, 'resolve_driver', return_value=picked):
                env = runner._env_for(tmp)
        self.assertEqual(env['PATH'].split(os.pathsep)[0], str(tools))

    def test_env_error_marks_driver_errors(self):
        from app.services.recording import runner
        msg = ("WebDriverException: Message: unknown error: JavaScript code failed\n"
               "from unknown command: 'Runtime.evaluate' wasn't found\n"
               "  (Session info: chrome=158.0.8127.108)")
        self.assertTrue(runner.is_env_error(msg))
        self.assertTrue(runner.is_env_error('This version of ChromeDriver only supports Chrome version 100'))
        self.assertTrue(runner.is_env_error('session not created: cannot connect'))
        self.assertTrue(runner.is_env_error('page.goto: net::ERR_CERT_AUTHORITY_INVALID'))
        self.assertFalse(runner.is_env_error("Element with locator 'xpath://x' not found."))
        self.assertFalse(runner.is_env_error(''))

    def test_diagnose_short_circuits_driver_error(self):
        from app.services.recording import diagnose
        row = {'env_error': True, 'error': "unknown error: JavaScript code failed\n"
                                           "from unknown command: 'Runtime.evaluate' wasn't found"}
        item = diagnose._diagnose_one(None, 0, row, '', 'm')
        self.assertEqual(item['verdict'], 'env')
        self.assertEqual(item['status'], 'skipped')
        self.assertIn('chromedriver', item['reason'])

    def test_debug_analysis_env_reply_for_runtime_evaluate(self):
        from app.services.recording import debug_analysis
        item = debug_analysis._env_reply("unknown command: 'Runtime.evaluate' wasn't found")
        self.assertEqual(item['category'], '环境不可达')
        self.assertEqual(item['tag'], '环境不可达')
        self.assertEqual(item['tag_kind'], 'env')
        self.assertTrue(item['fixes'])

    def test_detect_includes_chrome_env(self):
        from app.services.recording import detect
        with tempfile.TemporaryDirectory() as tmp:
            ws = Path(tmp)
            (ws / 'a.robot').write_text('*** Test Cases ***\nA\n    Log    hi\n', encoding='utf-8')
            with mock.patch.object(chromedriver, 'chrome_version', return_value='158.0.8127.108'), \
                    mock.patch.object(chromedriver, '_version_of_file', return_value=None):
                got = detect.detect(ws, python='python')
        self.assertIn('chrome', got)
        self.assertEqual(got['chrome']['chrome_version'], '158.0.8127.108')
        self.assertFalse(got['chrome']['match'])


class DriverManagementTest(unittest.TestCase):
    """驱动管理：列出缓存、删除、手动指定版本与 runner 透传。"""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.cache = self.root / 'cache'
        self.cache.mkdir()

    def tearDown(self):
        self._tmp.cleanup()

    def add_cached(self, version):
        folder = self.cache / version
        folder.mkdir(parents=True, exist_ok=True)
        exe = folder / chromedriver.DRIVER_NAME
        exe.write_bytes(b'x' * 16)
        return exe

    def test_list_cached_sorted_and_filters_invalid(self):
        self.add_cached('157.0.8103.50')
        self.add_cached('158.0.8127.107')
        self.add_cached('158.0.8127.108')
        (self.cache / 'not-a-version').mkdir()
        (self.cache / '159.0.1.1').mkdir()
        items = chromedriver.list_cached(root=self.cache)
        self.assertEqual([item['version'] for item in items],
                         ['158.0.8127.108', '158.0.8127.107', '157.0.8103.50'])
        self.assertEqual(items[0]['major'], '158')
        self.assertTrue(items[0]['path'].endswith(chromedriver.DRIVER_NAME))
        self.assertGreater(items[0]['size'], 0)
        self.assertTrue(items[0]['modified_at'])

    def test_delete_cached_removes_folder_and_rejects_bad_version(self):
        self.add_cached('158.0.8127.107')
        removed = chromedriver.delete_cached('158.0.8127.107', root=self.cache)
        self.assertEqual(removed['version'], '158.0.8127.107')
        self.assertFalse((self.cache / '158.0.8127.107').exists())
        with self.assertRaises(RuntimeError) as ctx:
            chromedriver.delete_cached('../158.0.8127.107', root=self.cache)
        self.assertIn('格式不正确', str(ctx.exception))
        with self.assertRaises(RuntimeError) as ctx:
            chromedriver.delete_cached('158.0.8127.107', root=self.cache)
        self.assertIn('没有这个版本', str(ctx.exception))

    def test_delete_cached_reports_locked_file(self):
        self.add_cached('158.0.8127.108')
        with mock.patch.object(chromedriver.shutil, 'rmtree', side_effect=PermissionError('in use')):
            with self.assertRaises(RuntimeError) as ctx:
                chromedriver.delete_cached('158.0.8127.108', root=self.cache)
        self.assertIn('删除驱动失败', str(ctx.exception))

    def test_cache_driver_path_validates_version(self):
        path = chromedriver.cache_driver_path('158.0.8127.108', root=self.cache)
        self.assertEqual(path, self.cache / '158.0.8127.108' / chromedriver.DRIVER_NAME)
        with self.assertRaises(RuntimeError):
            chromedriver.cache_driver_path('158', root=self.cache)
        with self.assertRaises(RuntimeError):
            chromedriver.cache_driver_path('../../x', root=self.cache)

    def test_project_driver_info_reads_version(self):
        tools = self.root / 'ws' / 'tools'
        tools.mkdir(parents=True)
        exe = tools / chromedriver.DRIVER_NAME
        exe.write_bytes(b'x')
        with mock.patch.object(chromedriver, '_version_of_file', return_value='157.0.8103.50'):
            info = chromedriver.project_driver_info(self.root / 'ws')
        self.assertEqual(info['version'], '157.0.8103.50')
        self.assertEqual(info['path'], str(exe))
        self.assertIsNone(chromedriver.project_driver_info(self.root / 'empty'))

    def test_resolve_driver_manual_version(self):
        cached = self.add_cached('158.0.8127.107')
        self.add_cached('157.0.8103.50')
        with mock.patch.object(chromedriver, 'chrome_version', return_value='158.0.8127.108'), \
                mock.patch.object(chromedriver, '_version_of_file', return_value=None), \
                mock.patch.object(chromedriver, 'cache_root', return_value=self.cache):
            picked = chromedriver.resolve_driver(self.root / 'ws', '158.0.8127.107')
            self.assertEqual(picked['source'], 'manual')
            self.assertEqual(picked['path'], str(cached))
            self.assertTrue(picked['matched'])
            other = chromedriver.resolve_driver(self.root / 'ws', '157.0.8103.50')
            self.assertEqual(other['source'], 'manual')
            self.assertFalse(other['matched'])
            missing = chromedriver.resolve_driver(self.root / 'ws', '999.0.0.1')
            # 手动版本不存在时退回自动匹配：本机 Chrome 158 命中同主版本缓存。
            self.assertEqual(missing['source'], 'cache')

    def test_env_for_puts_manual_driver_first(self):
        from app.services.recording import runner
        cached = self.add_cached('157.0.8103.50')
        picked = {'path': str(cached), 'version': '157.0.8103.50',
                  'chrome_version': '158.0.8127.108', 'matched': False, 'source': 'manual'}
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / 'tools').mkdir()
            with mock.patch.object(chromedriver, 'resolve_driver', return_value=picked) as called:
                env = runner._env_for(tmp, '157.0.8103.50')
        called.assert_called_once_with(tmp, '157.0.8103.50')
        self.assertEqual(env['PATH'].split(os.pathsep)[0], str(cached.parent))

    def test_active_driver_versions_tracks_resolved_cache(self):
        from app.services.recording import runner
        handle = runner.RunHandle('r1')
        handle.resolved_cache_version = '158.0.8127.107'
        with mock.patch.dict(runner._ACTIVE, {'r1': handle}, clear=True):
            self.assertEqual(runner.active_driver_versions(), {'158.0.8127.107'})
        with mock.patch.dict(runner._ACTIVE, {}, clear=True):
            self.assertEqual(runner.active_driver_versions(), set())
