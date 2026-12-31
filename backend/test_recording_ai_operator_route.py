# -*- coding: utf-8 -*-
"""AI 执行用例（手动步骤 / 保存为用例）路由测试。"""
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

_TMP = tempfile.mkdtemp(prefix='ai-operator-route-')
_SLASH = chr(47)
os.environ.setdefault('DATABASE_URL', 'sqlite:///' + os.path.join(_TMP, 'test.db').replace(chr(92), _SLASH))
os.environ.setdefault('AUTOMATION_WORKSPACE_ROOT', os.path.join(_TMP, 'workspaces'))
Path(os.environ['AUTOMATION_WORKSPACE_ROOT']).mkdir(parents=True, exist_ok=True)

from app import create_app  # noqa: E402
from test_support import reset_database  # noqa: E402

START = '/api/automation/recording/ai-operator/start'
CASES = '/api/cases'


class AiOperatorRouteTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = create_app()
        cls.app.config['TESTING'] = True
        cls.client = cls.app.test_client()

    def setUp(self):
        with self.app.app_context():
            reset_database()

    def _start(self, **body):
        return self.client.post(START, json=body)

    def _make_project_sprint(self, project_name='测试项目', sprint_name='v1.0'):
        project = self.client.post('/api/projects', json={'name': project_name}).get_json()['project']
        sprint = self.client.post('/api/sprints', json={
            'project_id': project['id'], 'name': sprint_name,
        }).get_json()['sprint']
        return project, sprint

    def test_start_accepts_custom_case_without_id(self):
        snapshot = {'id': 'run-1', 'status': 'starting', 'case': {'title': '手动用例'}}
        body = {
            'case': {
                'title': '手动用例',
                'preconditions': '已登录',
                'steps': ['1. 打开页面', '2. 点击登录'],
                'expected': '进入首页',
            },
            'base_url': 'http://127.0.0.1:8080',
            'model': 'p/m',
        }
        with mock.patch('app.routes.recording.ai_operator.start_case_run', return_value=snapshot) as called:
            resp = self._start(**body)
        self.assertEqual(resp.status_code, 202)
        case = called.call_args.args[1]
        self.assertEqual(case['id'], '')
        self.assertEqual(case['title'], '手动用例')
        self.assertEqual(case['preconditions'], '已登录')
        self.assertEqual(case['steps'], ['打开页面', '点击登录'])
        self.assertEqual(case['expected'], '进入首页')

    def test_start_rejects_custom_case_without_title_or_steps(self):
        base = {'base_url': 'http://127.0.0.1:8080', 'model': 'p/m'}
        resp = self._start(case={'title': '', 'steps': ['打开页面']}, **base)
        self.assertEqual(resp.status_code, 400)
        resp = self._start(case={'title': '手动用例', 'steps': []}, **base)
        self.assertEqual(resp.status_code, 400)

    def test_start_still_accepts_saved_case_id(self):
        project, sprint = self._make_project_sprint()
        saved = self.client.post(CASES, json={
            'project_id': project['id'], 'sprint_id': sprint['id'],
            'title': '已保存用例', 'steps': ['打开页面'],
        }).get_json()['testcase']
        snapshot = {'id': 'run-2', 'status': 'starting', 'case': {'id': saved['id'], 'title': '已保存用例'}}
        with mock.patch('app.routes.recording.ai_operator.start_case_run', return_value=snapshot) as called:
            resp = self._start(case_id=saved['id'], base_url='http://127.0.0.1:8080', model='p/m')
        self.assertEqual(resp.status_code, 202)
        self.assertEqual(called.call_args.args[1]['id'], saved['id'])
        self.assertEqual(called.call_args.args[1]['title'], '已保存用例')

    def test_start_rejects_unknown_saved_case(self):
        resp = self._start(case_id='missing', base_url='http://127.0.0.1:8080', model='p/m')
        self.assertEqual(resp.status_code, 404)

    def test_start_passes_panel_options(self):
        snapshot = {'id': 'run-3', 'status': 'starting', 'case': {'title': '手动用例'}}
        body = {
            'case': {'title': '手动用例', 'steps': ['打开页面']},
            'base_url': 'http://127.0.0.1:8080',
            'model': 'p/m',
            'theme': 'dark',
            'palette': 'glacier',
        }
        with mock.patch('app.routes.recording.ai_operator.start_case_run', return_value=snapshot) as called:
            resp = self._start(**body)
        self.assertEqual(resp.status_code, 202)
        kwargs = called.call_args.kwargs
        self.assertEqual(kwargs['panel_url'], self.app.config.get('RECORDING_PANEL_URL'))
        self.assertEqual(kwargs['theme'], 'dark')
        self.assertEqual(kwargs['palette'], 'glacier')

    def test_panel_endpoint_toggles_hidden_state(self):
        snapshot = {'id': 'run-4', 'status': 'running', 'panel_hidden': False}
        with mock.patch('app.routes.recording.ai_operator.set_panel_hidden', return_value=snapshot) as called:
            resp = self.client.post('/api/automation/recording/ai-operator/run-4/panel',
                                    json={'hidden': False})
        self.assertEqual(resp.status_code, 200)
        called.assert_called_once_with('run-4', False)
        self.assertFalse(resp.get_json()['panel_hidden'])
        resp = self.client.post('/api/automation/recording/ai-operator/run-4/panel', json={})
        self.assertEqual(resp.status_code, 400)
        with mock.patch('app.routes.recording.ai_operator.set_panel_hidden', return_value=None):
            resp = self.client.post('/api/automation/recording/ai-operator/missing/panel',
                                    json={'hidden': True})
        self.assertEqual(resp.status_code, 404)

    def test_create_testcase_saves_approved_with_json_steps(self):
        project, sprint = self._make_project_sprint()
        resp = self.client.post(CASES, json={
            'project_id': project['id'],
            'sprint_id': sprint['id'],
            'module': '配置管理',
            'title': '手动保存用例',
            'preconditions': '已登录',
            'steps': '1. 打开页面\n2、点击保存\n',
            'expected': '保存成功',
        })
        self.assertEqual(resp.status_code, 201)
        case = resp.get_json()['testcase']
        self.assertEqual(case['status'], 'approved')
        self.assertEqual(case['module'], '配置管理')
        self.assertEqual(case['title'], '手动保存用例')
        self.assertEqual(json.loads(case['steps']), ['打开页面', '点击保存'])
        listed = self.client.get(CASES, query_string={
            'project_id': project['id'], 'sprint_id': sprint['id'], 'status': 'approved',
        }).get_json()['testcases']
        self.assertIn(case['id'], [item['id'] for item in listed])

    def test_update_testcase_edits_existing_case_fields(self):
        project, sprint = self._make_project_sprint()
        case = self.client.post(CASES, json={
            'project_id': project['id'], 'sprint_id': sprint['id'],
            'title': '原标题', 'steps': ['打开页面'],
        }).get_json()['testcase']
        resp = self.client.put('/api/cases/%s' % case['id'], json={
            'title': '新标题',
            'preconditions': '已登录',
            'steps': json.dumps(['打开页面', '点击登录'], ensure_ascii=False),
            'expected': '登录成功',
        })
        self.assertEqual(resp.status_code, 200)
        updated = resp.get_json()['testcase']
        self.assertEqual(updated['title'], '新标题')
        self.assertEqual(updated['preconditions'], '已登录')
        self.assertEqual(updated['expected'], '登录成功')
        self.assertEqual(json.loads(updated['steps']), ['打开页面', '点击登录'])

    def test_create_testcase_validates_project_sprint_title_steps(self):
        project, sprint = self._make_project_sprint()
        other_project, _ = self._make_project_sprint('另一个项目', 'v2.0')
        base = {
            'project_id': project['id'], 'sprint_id': sprint['id'],
            'title': '标题', 'steps': ['打开页面'],
        }
        self.assertEqual(self.client.post(CASES, json={**base, 'title': ''}).status_code, 400)
        self.assertEqual(self.client.post(CASES, json={**base, 'steps': []}).status_code, 400)
        self.assertEqual(self.client.post(CASES, json={**base, 'sprint_id': ''}).status_code, 400)
        self.assertEqual(self.client.post(CASES, json={**base, 'project_id': ''}).status_code, 400)
        self.assertEqual(self.client.post(CASES, json={**base, 'sprint_id': 'missing'}).status_code, 400)
        self.assertEqual(self.client.post(CASES, json={
            **base, 'sprint_id': self.client.post('/api/sprints', json={
                'project_id': other_project['id'], 'name': 'v3.0',
            }).get_json()['sprint']['id'],
        }).status_code, 400)


if __name__ == '__main__':
    unittest.main()
