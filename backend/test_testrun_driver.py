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
from app.services.recording import detect  # noqa: E402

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


if __name__ == '__main__':
    unittest.main()
