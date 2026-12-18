# -*- coding: utf-8 -*-
"""执行测试页的驱动版本检测接口：只读返回 Chrome/chromedriver 对照，并守住工作区边界。"""
import os
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock

_TMP = tempfile.mkdtemp(prefix='testrun-driver-')
os.environ.setdefault('DATABASE_URL', 'sqlite:///' + os.path.join(_TMP, 'test.db').replace(chr(92), '/'))

from app import create_app  # noqa: E402
from app.services.recording import chromedriver, detect, runner  # noqa: E402

DRIVER = '/api/automation/testrun/driver'


class DriverStatusRouteTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = create_app()
        cls.app.config['TESTING'] = True
        cls.client = cls.app.test_client()

    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix='ws-root-'))
        self.app.config['AUTOMATION_WORKSPACE_ROOT'] = str(self.root)
        (self.root / 'proj').mkdir()

    def tearDown(self):
        shutil.rmtree(self.root, ignore_errors=True)

    def test_returns_chrome_env_for_workspace(self):
        fake = {
            'chrome_version': '158.0.8127.108', 'driver_version': '157.0.8103.50',
            'driver_path': 'x/tools/chromedriver.exe', 'match': False,
            'source': 'project-mismatch', 'reason': '版本不一致',
            'cached_version': '', 'cached_path': '',
        }
        with mock.patch.object(detect, 'chrome_env', return_value=fake) as called:
            response = self.client.get(DRIVER, query_string={'workspace': 'proj'})
        self.assertEqual(response.status_code, 200)
        data = response.get_json()
        self.assertEqual(data['chrome']['chrome_version'], '158.0.8127.108')
        self.assertFalse(data['chrome']['match'])
        self.assertEqual(data['chrome']['source'], 'project-mismatch')
        self.assertTrue(Path(data['workspace']).samefile(self.root / 'proj'))
        called.assert_called_once_with(str((self.root / 'proj').resolve()))

    def test_missing_workspace_is_400(self):
        response = self.client.get(DRIVER, query_string={'workspace': 'nope'})
        self.assertEqual(response.status_code, 400)
        self.assertIn('error', response.get_json())

    def test_workspace_outside_root_is_400(self):
        outside = Path(tempfile.mkdtemp(prefix='ws-outside-'))
        try:
            response = self.client.get(DRIVER, query_string={'workspace': str(outside)})
        finally:
            shutil.rmtree(outside, ignore_errors=True)
        self.assertEqual(response.status_code, 400)
        self.assertIn('AUTOMATION_WORKSPACE_ROOT', response.get_json()['error'])

    def test_empty_workspace_is_400(self):
        response = self.client.get(DRIVER)
        self.assertEqual(response.status_code, 400)
        self.assertIn('工作区', response.get_json()['error'])

    def test_driver_status_includes_cached_drivers(self):
        fake = {
            'chrome_version': '158.0.8127.108', 'driver_version': '', 'driver_path': '',
            'match': False, 'source': 'missing', 'reason': '', 'cached_version': '',
            'cached_path': '',
        }
        cached = [{'version': '158.0.8127.107', 'major': '158', 'path': 'x',
                   'size': 10, 'modified_at': '2026-12-17 10:00:00'}]
        with mock.patch.object(detect, 'chrome_env', return_value=fake), \
                mock.patch.object(chromedriver, 'list_cached', return_value=cached):
            response = self.client.get(DRIVER, query_string={'workspace': 'proj'})
        self.assertEqual(response.status_code, 200)
        data = response.get_json()
        self.assertEqual(data['drivers'][0]['version'], '158.0.8127.107')
        self.assertTrue(data['drivers'][0]['matches_chrome'])

    def test_list_drivers_route(self):
        from app.services.recording import chromedriver
        cached = [{'version': '158.0.8127.107', 'major': '158', 'path': 'x',
                   'size': 10, 'modified_at': '2026-12-17 10:00:00'},
                  {'version': '157.0.8103.50', 'major': '157', 'path': 'y',
                   'size': 10, 'modified_at': '2026-12-16 10:00:00'}]
        with mock.patch.object(chromedriver, 'chrome_version', return_value='158.0.8127.108'), \
                mock.patch.object(chromedriver, 'list_cached', return_value=cached), \
                mock.patch.object(chromedriver, 'cache_root', return_value=Path(self.root) / 'cache'), \
                mock.patch.object(chromedriver, 'project_driver_info', return_value=None):
            response = self.client.get('/api/automation/drivers')
        self.assertEqual(response.status_code, 200)
        data = response.get_json()
        self.assertEqual(data['chrome_version'], '158.0.8127.108')
        self.assertEqual(len(data['drivers']), 2)
        self.assertTrue(data['drivers'][0]['matches_chrome'])
        self.assertFalse(data['drivers'][1]['matches_chrome'])
        self.assertFalse(data['drivers'][0]['in_use'])

    def test_delete_driver_success_and_conflict(self):
        from app.services.recording import chromedriver
        removed = {'version': '158.0.8127.107', 'path': 'x'}
        with mock.patch.object(chromedriver, 'cache_driver_path', return_value=Path(self.root) / 'x'), \
                mock.patch.object(chromedriver, 'delete_cached', return_value=removed):
            response = self.client.delete('/api/automation/drivers/158.0.8127.107')
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.get_json()['ok'])

        with mock.patch.object(chromedriver, 'cache_driver_path', return_value=Path(self.root) / 'x'), \
                mock.patch.object(runner, 'active_driver_versions', return_value={'158.0.8127.107'}):
            response = self.client.delete('/api/automation/drivers/158.0.8127.107')
        self.assertEqual(response.status_code, 409)
        self.assertIn('使用', response.get_json()['error'])

    def test_delete_driver_rejects_bad_version_and_missing(self):
        from app.services.recording import chromedriver
        with mock.patch.object(chromedriver, 'cache_driver_path', side_effect=RuntimeError('格式不正确')):
            response = self.client.delete('/api/automation/drivers/bad')
        self.assertEqual(response.status_code, 400)
        with mock.patch.object(chromedriver, 'cache_driver_path', return_value=Path(self.root) / 'x'), \
                mock.patch.object(chromedriver, 'delete_cached',
                                  side_effect=RuntimeError('共享缓存里没有这个版本的驱动：1.2.3.4')):
            response = self.client.delete('/api/automation/drivers/1.2.3.4')
        self.assertEqual(response.status_code, 404)

    def test_create_run_passes_driver_version(self):
        fake = {'framework': 'robot-selenium', 'root': '/ws', 'note': None, 'discovered_at': 1,
                'cases': [{'id': 'rf|a.robot|x', 'file': 'a.robot', 'title': 'x',
                           'file_total': 1, '_private': 'hidden'}]}
        created = mock.Mock(id='run-1')
        created.to_dict.return_value = {'id': 'run-1'}
        with mock.patch.object(runner, 'discover', return_value=fake), \
                mock.patch.object(runner, 'start', return_value=created) as started, \
                mock.patch.object(runner, 'progress', return_value=None):
            response = self.client.post('/api/automation/testrun/runs',
                                        json={'workspace': 'proj', 'cases': ['rf|a.robot|x'],
                                              'driver_version': '158.0.8127.107'})
        self.assertEqual(response.status_code, 201)
        self.assertEqual(started.call_args.kwargs.get('driver_version'), '158.0.8127.107')

    def test_create_run_missing_driver_version_is_400(self):
        fake = {'framework': 'robot-selenium', 'root': '/ws', 'note': None, 'discovered_at': 1,
                'cases': [{'id': 'rf|a.robot|x', 'file': 'a.robot', 'title': 'x',
                           'file_total': 1, '_private': 'hidden'}]}
        with mock.patch.object(runner, 'discover', return_value=fake):
            response = self.client.post('/api/automation/testrun/runs',
                                        json={'workspace': 'proj', 'cases': ['rf|a.robot|x'],
                                              'driver_version': '999.0.0.1'})
        self.assertEqual(response.status_code, 400)
        self.assertIn('所选驱动不存在', response.get_json()['error'])


class ProjectDriverMatrixTest(unittest.TestCase):
    """驱动管理页的「项目对照」：每个 Robot 项目都出现，并标出该用哪个驱动。"""

    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix='ws-driver-matrix-'))
        self.project = self.root / 'proj'
        self.project.mkdir()
        tools = self.project / 'tools'
        tools.mkdir()
        (tools / 'chromedriver.exe').write_bytes(b'x')

    def tearDown(self):
        shutil.rmtree(self.root, ignore_errors=True)

    def _rows(self, chrome, matrix, extra=None, matched_cache=None):
        from app.routes import testrun as routes
        cached = [{'version': '158.0.8127.107', 'major': '158', 'path': 'c',
                   'size': 10, 'modified_at': '2026-12-17 10:00:00'}] if matched_cache else []
        with mock.patch.object(chromedriver, 'chrome_version', return_value=chrome), \
                mock.patch.object(chromedriver, 'list_cached', return_value=cached), \
                mock.patch.object(chromedriver, 'cache_root', return_value=self.root / 'cache'), \
                mock.patch.object(routes, '_project_drivers', return_value=matrix):
            app = create_app()
            app.config['TESTING'] = True
            app.config['AUTOMATION_WORKSPACE_ROOT'] = str(self.root)
            client = app.test_client()
            params = {'workspace': extra} if extra else {}
            response = client.get('/api/automation/drivers', query_string=params)
        self.assertEqual(response.status_code, 200)
        return response.get_json()

    def test_project_with_matching_driver_uses_project(self):
        data = self._rows('158.0.8127.108', [{
            'project': 'autotest', 'workspace': str(self.project), 'has_driver': True,
            'version': '158.0.8103.50', 'matches_chrome': True, 'path': 'x',
        }], matched_cache=True)
        self.assertEqual(data['chrome_major'], '158')
        self.assertEqual(data['matched_cache_version'], '158.0.8127.107')
        row = data['project_drivers'][0]
        self.assertEqual(row['use_source'], 'project')
        self.assertEqual(row['use_version'], '158.0.8103.50')

    def test_project_mismatch_with_matching_cache_uses_cache(self):
        data = self._rows('158.0.8127.108', [{
            'project': 'autotest', 'workspace': str(self.project), 'has_driver': True,
            'version': '157.0.8103.50', 'matches_chrome': False, 'path': 'x',
        }], matched_cache=True)
        row = data['project_drivers'][0]
        self.assertEqual(row['use_source'], 'cache')
        self.assertEqual(row['use_version'], '158.0.8127.107')
        self.assertFalse(row['matches_chrome'])

    def test_project_mismatch_without_cache_is_missing(self):
        data = self._rows('159.0.8154.108', [{
            'project': 'autotest', 'workspace': str(self.project), 'has_driver': True,
            'version': '157.0.8103.50', 'matches_chrome': False, 'path': 'x',
        }])
        row = data['project_drivers'][0]
        self.assertEqual(row['use_source'], 'missing')
        self.assertEqual(row['use_version'], '')

    def test_project_without_driver_is_missing(self):
        data = self._rows('159.0.8154.108', [{
            'project': 'UIProject', 'workspace': str(self.project), 'has_driver': False,
            'version': '', 'matches_chrome': False, 'path': '',
        }])
        row = data['project_drivers'][0]
        self.assertEqual(row['use_source'], 'missing')
        self.assertFalse(row['has_driver'])

    def test_endpoint_without_mocks_lists_current_workspace_project(self):
        from app.routes import testrun as routes
        with mock.patch.object(chromedriver, 'chrome_version', return_value='159.0.8154.108'), \
                mock.patch.object(chromedriver, 'list_cached', return_value=[]), \
                mock.patch.object(chromedriver, 'cache_root', return_value=self.root / 'cache'), \
                mock.patch.object(chromedriver, 'project_driver_info', return_value=None), \
                mock.patch.object(routes, '_known_workspaces', return_value=[]), \
                mock.patch.object(routes, '_robot_workspaces', return_value=[]):
            app = create_app()
            app.config['TESTING'] = True
            app.config['AUTOMATION_WORKSPACE_ROOT'] = str(self.root)
            response = app.test_client().get('/api/automation/drivers',
                                             query_string={'workspace': 'proj'})
        self.assertEqual(response.status_code, 200)
        rows = response.get_json()['project_drivers']
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]['project'], 'proj')
        self.assertEqual(rows[0]['use_source'], 'missing')

    def test_only_robot_workspaces_are_listed(self):
        from app.routes import testrun as routes
        with mock.patch.object(routes, '_known_workspaces', return_value=[]), \
                mock.patch.object(routes, '_robot_workspaces', return_value=[str(self.project)]), \
                mock.patch.object(chromedriver, 'project_driver_info',
                                  return_value={'workspace': str(self.project), 'path': 'x',
                                                'version': '157.0.8103.50'}):
            rows = routes._project_drivers('159.0.8154.108')
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]['project'], 'proj')
        self.assertFalse(rows[0]['matches_chrome'])
        self.assertTrue(rows[0]['has_driver'])


if __name__ == '__main__':
    unittest.main()
