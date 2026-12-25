# -*- coding: utf-8 -*-
"""自愈 Agent 的测试：任务书组装、真实 diff、审查、重跑验证、修订、回滚与接口。"""
import json
import shutil
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

from flask import Flask  # noqa: E402

from app.services.recording import runner, self_heal  # noqa: E402

ORIG = (
    "*** Test Cases ***\n"
    "日常运维菜单\n"
    "    Click Element    //span[text()=\"日常运维\"]\n"
    "    Element Should Be Visible    //div[@id='x']\n"
)
PATCH_LINE = "    Click Element    xpath=//*[@role='option'][normalize-space(.)='日常运维']"
REVISED_LINE = "    Click Element    xpath=//*[@role='menuitem'][normalize-space(.)='日常运维']"


def _patch(line, after=PATCH_LINE):
    return {'file': 'cases/demo.robot', 'edits': [{
        'kind': 'replace', 'line': line,
        'before': '    Click Element    //span[text()="日常运维"]', 'after': after}]}


class SelfHealBase(unittest.TestCase):

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix='rd-selfheal-'))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.app = Flask(__name__)
        self.app.config['TEST_RUN_FOLDER'] = str(self.tmp / 'runs')
        self.ws = self.tmp / 'ws'
        (self.ws / 'cases').mkdir(parents=True)
        self.case_rel = 'cases/demo.robot'
        self.case_file = self.ws / self.case_rel
        self.case_file.write_text(ORIG, encoding='utf-8')
        # Windows 文本模式会把 \n 写成 \r\n：回滚后必须和写下去时的字节完全一致
        self.orig_bytes = self.case_file.read_bytes()
        self.run_id = 'r1'
        self.debug_dir = self.tmp / 'runs' / self.run_id / 'debug'
        self.debug_dir.mkdir(parents=True)
        self.state = {
            'status': 'failed', 'workspace': str(self.ws), 'file': self.case_rel,
            'test': '日常运维菜单', 'current': 1, 'error': 'ElementNotFound',
            'steps': [{'no': 1, 'name': '点菜单', 'status': 'failed'}],
        }
        self.analysis = {
            'status': 'done', 'cause': '定位失效', 'evidence': ['第 1 步定位没匹配到'],
            'writable_files': [self.case_rel],
            'fixes': [{
                'label': '换定位', 'advice': '把 xpath 换成 role=option',
                'verify': '重跑确认第 1 步通过', 'patch': _patch(3),
            }],
        }
        self._write_json(self.debug_dir / 'state.json', self.state)
        self._write_json(self.debug_dir / 'analysis.json', self.analysis)
        self.addCleanup(lambda: self_heal._ACTIVE.discard('ft-test') or None)

    @staticmethod
    def _write_json(path, data):
        Path(path).write_text(json.dumps(data, ensure_ascii=False), encoding='utf-8')

    def _create(self, note='', index=0):
        with self.app.app_context():
            return self_heal.create_task(self.run_id, index, note)

    def _force_model(self, task_id, model='test/model'):
        path = self_heal._task_file(self.debug_dir, task_id)
        data = json.loads(path.read_text(encoding='utf-8'))
        data['model'] = model
        self._write_json(path, data)

    def _task(self, task_id):
        with self.app.app_context():
            return self_heal.get_task(self.run_id, task_id)

    def _run(self, task_id, run_case=None, ask=None):
        patches = []
        if run_case is not None:
            patches.append(mock.patch.object(self_heal, '_run_case', run_case))
        if ask is not None:
            patches.append(mock.patch.object(self_heal, '_ask_model', ask))
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        return self_heal.run_task(self.app, self.run_id, task_id)


def _passed(run_id='vr1'):
    return {'run_id': run_id, 'status': 'passed', 'failed_step': None, 'error': '',
            'row_error': '', 'elapsed': 0.1}


def _failed(run_id='vr1', step=1, name='点菜单', error='还是找不到元素'):
    return {'run_id': run_id, 'status': 'failed', 'failed_step': {'no': step, 'name': name},
            'error': '', 'row_error': error, 'elapsed': 0.2}


class TaskBriefTest(SelfHealBase):

    def test_create_builds_real_diff_and_verify_plan(self):
        task = self._create()
        self.assertEqual(task['status'], 'draft')
        self.assertTrue(task['id'].startswith('ft-'))
        diff = task['brief']['diffs'][0]
        self.assertEqual(diff['file'], self.case_rel)
        self.assertEqual((diff['added'], diff['removed']), (1, 1))
        self.assertIn('-    Click Element    //span[text()="日常运维"]', diff['unified'])
        self.assertIn('+    Click Element    xpath=', diff['unified'])
        verify = task['brief']['verify']
        self.assertEqual(verify['case_id'], 'rf|cases/demo.robot|日常运维菜单')
        self.assertIn('第 1 步', verify['expect'])
        self.assertIn('点菜单', verify['expect'])
        self.assertEqual(verify['hint'], '重跑确认第 1 步通过')
        self.assertEqual(task['brief']['root_cause'], '定位失效')
        self.assertEqual(task['brief']['evidence'], ['第 1 步定位没匹配到'])
        self.assertEqual(task['brief']['risks'], [])
        # 任务书只读：文件一个字节都没动
        self.assertEqual(self.case_file.read_bytes(), self.orig_bytes)

    def test_create_reuses_existing_draft_and_updates_note(self):
        first = self._create()
        second = self._create(note='别动公共库')
        self.assertEqual(first['id'], second['id'])
        self.assertEqual(second['note'], '别动公共库')

    def test_verify_plan_without_current_step(self):
        state = dict(self.state, current=None)
        plan = self_heal._verify_plan(state, {})
        self.assertEqual(plan['expect'], '用例「日常运维菜单」整体通过')

    def test_public_file_and_bypass_are_flagged(self):
        (self.ws / 'res').mkdir()
        res = self.ws / 'res' / 'common.resource'
        res.write_text('*** Keywords ***\n公共步骤\n    Element Should Be Visible    ${x}\n', encoding='utf-8')
        self.analysis['writable_files'] = [self.case_rel, 'res/common.resource']
        self.analysis['fixes'][0]['patch'] = {
            'file': 'res/common.resource',
            'edits': [{'kind': 'replace', 'line': 3,
                       'before': '    Element Should Be Visible    ${x}',
                       'after': '    Skip    暂时跳过'}],
        }
        self._write_json(self.debug_dir / 'analysis.json', self.analysis)
        task = self._create()
        risks = task['brief']['risks']
        texts = [r['text'] for r in risks]
        self.assertTrue(any('公共/资源文件' in t for t in texts), texts)
        self.assertTrue(any('删除了断言/等待' in t for t in texts), texts)
        self.assertTrue(any('新增了可能绕过失败的语句' in t for t in texts), texts)
        self.assertTrue(all(r['level'] in ('warn', 'danger') for r in risks))

    def test_sleep_and_timeout_are_not_flagged_or_steered(self):
        """Sleep / 放宽 timeout 不做限制：不算风险、不进提示词、也不被劝退。"""
        self.analysis['fixes'][0]['patch'] = {
            'file': self.case_rel,
            'edits': [
                {'kind': 'insert', 'line': 3, 'after': '    Sleep    2s'},
                {'kind': 'replace', 'line': 4,
                 'before': "    Element Should Be Visible    //div[@id='x']",
                 'after': "    Element Should Be Visible    //div[@id='x']    timeout=10s"},
            ],
        }
        self._write_json(self.debug_dir / 'analysis.json', self.analysis)
        task = self._create()
        self.assertEqual(task['brief']['risks'], [])
        add_wait = {'unified': '+    Sleep    2s\n'
                               '+    Wait Until Keyword Succeeds    30s    1s    Click Element    ${x}\n'
                               '+    Set Selenium Timeout    30s'}
        self.assertEqual(self_heal._scan_diff([add_wait]), [])
        # 同一行只是把 timeout 放宽（10s -> 30s）：不算删除断言/等待
        relax = {'unified': '-    Wait Until Keyword Succeeds    10s    1s    Click Element    ${x}\n'
                            '+    Wait Until Keyword Succeeds    30s    1s    Click Element    ${x}'}
        self.assertEqual(self_heal._scan_diff([relax]), [])
        for system in (self_heal.REVIEW_SYSTEM, self_heal.REVISE_SYSTEM, self_heal.FOLLOWUP_SYSTEM):
            self.assertNotIn('Sleep', system)
            self.assertNotIn('放宽', system)

    def test_patch_outside_writable_files_is_rejected(self):
        self.analysis['writable_files'] = ['cases/other.robot']
        self._write_json(self.debug_dir / 'analysis.json', self.analysis)
        with self.assertRaises(runner.RunnerError) as ctx:
            self._create()
        self.assertIn('可写清单', str(ctx.exception))

    def test_missing_before_text_is_rejected_at_brief_time(self):
        self.analysis['fixes'][0]['patch']['edits'][0]['before'] = '    Click Element    //span[text()="别的"]'
        self._write_json(self.debug_dir / 'analysis.json', self.analysis)
        with self.assertRaises(runner.RunnerConflict):
            self._create()

    def test_action_fix_brief(self):
        self.analysis['fixes'] = [{'label': '装库', 'advice': '把库复制进 venv',
                                   'action': {'kind': 'copy_file', 'from': 'libs/MyLib', 'to': 'venv/Lib/site-packages/MyLib'}}]
        self._write_json(self.debug_dir / 'analysis.json', self.analysis)
        task = self._create()
        change = task['brief']['changes'][0]
        self.assertEqual(change['kind'], 'copy_file')
        self.assertIn('复制 libs/MyLib', change['summary'])
        self.assertEqual(task['brief']['diffs'], [])
        self.assertTrue(any('工作区环境' in r['text'] for r in task['brief']['risks']))

    def test_advice_only_fix_cannot_create_task(self):
        self.analysis['fixes'] = [{'label': '重新录制', 'advice': '手工重录'}]
        self._write_json(self.debug_dir / 'analysis.json', self.analysis)
        with self.assertRaises(runner.RunnerError):
            self._create()

    def test_requires_done_analysis(self):
        self.analysis['status'] = 'running'
        self._write_json(self.debug_dir / 'analysis.json', self.analysis)
        with self.assertRaises(runner.RunnerError):
            self._create()


class HealLoopTest(SelfHealBase):

    def test_happy_path_passes_and_keeps_change(self):
        task = self._create()
        self._force_model(task['id'])
        asks = []

        def ask(app, model, system, payload, timeout):
            asks.append(system)
            return {'verdict': 'approve', 'issues': []}

        result = self._run(task['id'], run_case=lambda *a, **k: _passed(), ask=ask)
        self.assertEqual(result['status'], 'passed')
        self.assertEqual(len(result['attempts']), 1)
        attempt = result['attempts'][0]
        self.assertEqual(attempt['outcome'], 'passed')
        self.assertEqual(attempt['review']['verdict'], 'approve')
        self.assertEqual(attempt['run']['run_id'], 'vr1')
        self.assertIn('xpath=', self.case_file.read_text(encoding='utf-8'))
        self.assertEqual(asks, [self_heal.REVIEW_SYSTEM])
        self.assertEqual(result['result']['run_id'], 'vr1')
        self.assertTrue(result['result']['diffs'][0]['unified'])

    def _action_analysis(self, name='opencv-python'):
        self.analysis['fixes'] = [{'label': '装库', 'advice': '安装缺少的库',
                                   'action': {'kind': 'install_library', 'name': name}}]
        self._write_json(self.debug_dir / 'analysis.json', self.analysis)

    @staticmethod
    def _fake_install_action(name='opencv-python'):
        return {'kind': 'install_library', 'name': name, 'version': '', 'source': '',
                'label': name, 'python': 'x', 'python_source': 'workspace:venv',
                'installed': ['numpy', name], 'preexisting': False,
                'path': '', 'mtime': None, 'checked': {'ok': True, 'note': '已安装 numpy, ' + name}}

    def test_action_review_payload_includes_actions_and_case_baseline(self):
        self._action_analysis()
        task = self._create()
        self._force_model(task['id'])
        seen = {}

        def ask(app, model, system, payload, timeout):
            if system == self_heal.REVIEW_SYSTEM:
                seen.update(payload)
            return {'verdict': 'approve', 'issues': []}

        fake = lambda root, changes: [self._fake_install_action()]
        with mock.patch.object(self_heal, '_apply_changes', fake):
            done = self._run(task['id'], run_case=lambda *a, **k: _passed(), ask=ask)
        self.assertEqual(done['status'], 'passed')
        self.assertEqual(seen['actions'][0]['kind'], 'install_library')
        self.assertEqual(seen['actions'][0]['action']['name'], 'opencv-python')
        self.assertEqual(seen['applied_actions'][0]['installed'], ['numpy', 'opencv-python'])
        # 动作型任务 manifest 里没有文件：审查/修订仍要拿到用例文件原文（= 基线）
        self.assertEqual(seen['baseline_files'][0]['file'], self.case_rel)
        self.assertTrue(any('Click Element' in line['text']
                            for line in seen['baseline_files'][0]['lines']))

    def test_reviewer_payload_has_brief_diff_and_baseline(self):
        task = self._create()
        self._force_model(task['id'])
        seen = {}

        def ask(app, model, system, payload, timeout):
            if system == self_heal.REVIEW_SYSTEM:
                seen.update(payload)
            return {'verdict': 'approve', 'issues': []}

        result = self._run(task['id'], run_case=lambda *a, **k: _passed(), ask=ask)
        self.assertEqual(result['status'], 'passed')
        self.assertEqual(seen['task']['title'], '换定位')
        self.assertIn('-    Click Element', seen['diff'])
        self.assertTrue(any('Click Element' in line['text']
                            for f in seen['baseline_files'] for line in f['lines']))


    def _action_task_for_loop(self):
        self._action_analysis()
        task = self._create()
        self._force_model(task['id'])
        return task

    def _approve(self, app, model, system, payload, timeout):
        return {'verdict': 'approve', 'issues': [], 'risk_notes': []}

    def test_action_rerun_failure_not_missing_lib_keeps_fix(self):
        """装库后重跑仍失败、但错误不再是缺库/导入错误 → 修复生效，保留下一步交给用户。"""
        task = self._action_task_for_loop()
        fake = lambda root, changes: [self._fake_install_action()]
        run = _failed(step=1, name='新增网元', error='新增网元失败：网元名称不可重复')
        revert = mock.Mock(side_effect=AssertionError('修复生效后不应自动卸载'))
        with mock.patch.object(self_heal, '_apply_changes', fake), \
                mock.patch.object(runner, '_revert_install_library', revert):
            result = self._run(task['id'], run_case=lambda *a, **k: run, ask=self._approve)
        self.assertEqual(result['status'], 'fixed_with_followup')
        self.assertEqual(result['attempts'][0]['outcome'], 'fixed_with_followup')
        self.assertFalse(revert.called)
        self.assertTrue(result['result']['resolved'])
        self.assertEqual(result['result']['residual']['failed_step']['name'], '新增网元')
        self.assertIn('网元名称不可重复', result['result']['residual']['error'])
        self.assertEqual(result['result']['risks'], [])
        self.assertIn('install_library', [a.get('kind') for a in result['attempts'][0]['apply']['actions']])

    def test_action_rerun_still_missing_lib_rolls_back(self):
        """装完库重跑还在报缺库/导入错误 → 原问题没解决，自动卸载并回滚。"""
        task = self._action_task_for_loop()
        fake = lambda root, changes: [self._fake_install_action()]
        run = _failed(step=1, name='登录前置', error="No module named 'cv2'")
        revert = mock.Mock(return_value={'uninstalled': ['numpy', 'opencv-python']})
        with mock.patch.object(self_heal, '_apply_changes', fake), \
                mock.patch.object(runner, '_revert_install_library', revert):
            result = self._run(task['id'], run_case=lambda *a, **k: run, ask=self._approve)
        self.assertEqual(result['status'], 'rolled_back')
        self.assertTrue(revert.called)
        self.assertFalse(result['result']['resolved'])
        self.assertIn('缺库', result['result']['message'])
        self.assertEqual(result['result']['residual']['status'], 'failed')

    def test_first_rerun_failure_stops_without_auto_revision(self):
        """重跑失败后不再自动调模型修订；只调一次 reviewer，然后交用户决定。"""
        task = self._create()
        self._force_model(task['id'])
        calls = []

        def ask(app, model, system, payload, timeout):
            calls.append(system)
            return {'verdict': 'approve', 'issues': [], 'risk_notes': []}

        run = _failed(error='新增网元提示：网元名称不可重复')
        result = self._run(task['id'], run_case=lambda *a, **k: run, ask=ask)
        self.assertEqual(result['status'], 'fixed_with_followup')
        self.assertEqual(len(result['attempts']), 1)
        self.assertEqual(calls, [self_heal.REVIEW_SYSTEM])
        self.assertIn('xpath=', self.case_file.read_text(encoding='utf-8'))
        self.assertIn('新失败', result['result']['message'])

    def test_patch_same_failure_rolls_back_without_revision(self):
        task = self._create()
        self._force_model(task['id'])
        calls = []

        def ask(app, model, system, payload, timeout):
            calls.append(system)
            return {'verdict': 'approve', 'issues': [], 'risk_notes': []}

        result = self._run(task['id'], run_case=lambda *a, **k: _failed(), ask=ask)
        # _failed 的「还是找不到元素」和原错误 ElementNotFound 都归为 element_not_found → 同一问题
        self.assertEqual(result['status'], 'rolled_back')
        self.assertEqual(len(result['attempts']), 1)
        self.assertEqual(calls, [self_heal.REVIEW_SYSTEM])
        self.assertEqual(self.case_file.read_bytes(), self.orig_bytes)
        self.assertFalse(result['result']['resolved'])
        self.assertIn('未解决原问题', result['result']['message'])

    def test_apply_failure_rolls_back_without_run(self):
        task = self._create()
        self._force_model(task['id'])
        run_calls = []
        ask_calls = []

        def ask(app, model, system, payload, timeout):
            ask_calls.append(system)
            return {'verdict': 'approve', 'issues': []}

        def bad_apply(root, changes):
            raise runner.RunnerError('语法校验没通过')

        with mock.patch.object(self_heal, '_apply_changes', side_effect=bad_apply):
            result = self._run(task['id'], run_case=lambda *a, **k: run_calls.append(1) or _passed(), ask=ask)
        self.assertEqual(result['status'], 'rolled_back')
        self.assertEqual(result['attempts'][0]['outcome'], 'apply_failed')
        self.assertEqual(run_calls, [])
        self.assertEqual(ask_calls, [])
        self.assertEqual(self.case_file.read_bytes(), self.orig_bytes)
        self.assertIn('应用修改失败', result['result']['message'])

    def test_reviewer_flag_is_advisory_and_run_continues(self):
        """reviewer 的 flag 只作为风险提示，不再拦截验证运行。"""
        task = self._create()
        self._force_model(task['id'])
        run_calls = []
        asks = []

        def ask(app, model, system, payload, timeout):
            asks.append(system)
            return {'verdict': 'flag', 'issues': ['改了无关代码'], 'risk_notes': []}

        result = self._run(task['id'], run_case=lambda *a, **k: run_calls.append(1) or _passed(), ask=ask)
        self.assertEqual(result['status'], 'passed')
        self.assertEqual(result['attempts'][0]['outcome'], 'passed')
        self.assertEqual(result['attempts'][0]['review']['verdict'], 'flag')
        self.assertEqual(result['attempts'][0]['review']['issues'], ['改了无关代码'])
        self.assertEqual(result['result']['review']['issues'], ['改了无关代码'])
        self.assertEqual(run_calls, [1])
        self.assertEqual(asks, [self_heal.REVIEW_SYSTEM])
        self.assertIn('xpath=', self.case_file.read_text(encoding='utf-8'))

    def test_rule_risks_become_explained_warnings_not_block(self):
        """规则命中的风险只提示不拦截；结果里红字行 + AI 解释给用户看；Sleep 不再算风险。"""
        self.analysis['fixes'][0]['patch'] = {
            'file': self.case_rel,
            'edits': [
                {'kind': 'replace', 'line': 4,
                 'before': "    Element Should Be Visible    //div[@id='x']",
                 'after': '    Sleep    2s'},
            ],
        }
        self._write_json(self.debug_dir / 'analysis.json', self.analysis)
        task = self._create()
        self._force_model(task['id'])
        asks = []

        def ask(app, model, system, payload, timeout):
            asks.append(system)
            return {'verdict': 'approve', 'issues': [], 'risk_notes': [
                {'text': '删除了断言/等待', 'explanation': '原断言在旧页面不适用，改为等待新页面渲染'},
            ]}

        result = self._run(task['id'], run_case=lambda *a, **k: _passed(), ask=ask)
        self.assertEqual(result['status'], 'passed')
        self.assertEqual(result['attempts'][0]['outcome'], 'passed')
        self.assertIn('Sleep    2s', self.case_file.read_text(encoding='utf-8'))
        risks = result['result']['risks']
        self.assertEqual(len(risks), 1)
        self.assertEqual(risks[0]['level'], 'danger')
        self.assertEqual(risks[0]['kind'], 'removed_assert')
        self.assertIn('Element Should Be Visible', risks[0]['code'])
        self.assertIn('原断言在旧页面不适用', risks[0]['explanation'])
        self.assertFalse(any('Sleep' in (r.get('text') or '') for r in risks))
        self.assertEqual(asks, [self_heal.REVIEW_SYSTEM])
        self.assertEqual(result['result']['review']['risks'], risks)

    def test_rule_risk_without_reviewer_has_unavailable_explanation(self):
        self.analysis['fixes'][0]['patch'] = {
            'file': self.case_rel,
            'edits': [
                {'kind': 'replace', 'line': 4,
                 'before': "    Element Should Be Visible    //div[@id='x']",
                 'after': '    Sleep    2s'},
            ],
        }
        self._write_json(self.debug_dir / 'analysis.json', self.analysis)
        task = self._create()
        self._force_model(task['id'])

        def ask(app, model, system, payload, timeout):
            raise RuntimeError('model timeout')

        result = self._run(task['id'], run_case=lambda *a, **k: _passed(), ask=ask)
        self.assertEqual(result['status'], 'passed')
        self.assertEqual(result['attempts'][0]['outcome'], 'passed')
        self.assertEqual(result['attempts'][0]['review']['verdict'], 'skipped')
        self.assertEqual(len(result['result']['risks']), 1)
        self.assertIn('AI 审查不可用', result['result']['risks'][0]['explanation'])

    def test_continue_creates_followup_draft_from_residual_failure(self):
        task = self._action_task_for_loop()
        fake = lambda root, changes: [self._fake_install_action()]

        def reviewer(app, model, system, payload, timeout):
            return {'verdict': 'approve', 'issues': [], 'risk_notes': []}

        run = _failed(step=1, name='新增网元', error='新增网元失败：网元名称不可重复')
        with mock.patch.object(self_heal, '_apply_changes', fake):
            done = self._run(task['id'], run_case=lambda *a, **k: run, ask=reviewer)
        self.assertEqual(done['status'], 'fixed_with_followup')
        seen = {}

        def followup_ask(app, model, system, payload, timeout):
            seen['system'] = system
            seen['payload'] = payload
            return {'label': '修正新增网元定位', 'advice': '改成更稳定的定位',
                    'root_cause': '新增网元按钮命中了旧弹窗', 'patch': _patch(3, REVISED_LINE),
                    'verify': '重跑确认新增网元通过'}

        with mock.patch.object(self_heal, '_ask_model', followup_ask):
            with self.app.app_context():
                child = self_heal.continue_task(self.app, self.run_id, done['id'])
        self.assertEqual(child['status'], 'draft')
        self.assertEqual(child['source'], 'followup')
        self.assertEqual(child['parent_task_id'], done['id'])
        self.assertEqual(seen['system'], self_heal.FOLLOWUP_SYSTEM)
        self.assertEqual(seen['payload']['remaining_failure']['failed_step']['name'], '新增网元')
        self.assertEqual(seen['payload']['current_files'][0]['file'], self.case_rel)
        self.assertEqual(child['brief']['diffs'][0]['file'], self.case_rel)
        self.assertIn('新增网元', child['brief']['verify']['expect'])
        self.assertEqual(child['brief']['title'], '修正新增网元定位')
        self.assertEqual(child['writable_files'], [self.case_rel])
        self.assertEqual(self.case_file.read_bytes(), self.orig_bytes)
        # 再次点击复用同一份 draft，不重复调模型、不新建第二份任务书
        with mock.patch.object(self_heal, '_ask_model', side_effect=AssertionError('不应重复调用')):
            with self.app.app_context():
                again = self_heal.continue_task(self.app, self.run_id, done['id'])
        self.assertEqual(again['id'], child['id'])

    def test_continue_requires_fixed_followup_status(self):
        task = self._create()
        with self.app.app_context():
            with self.assertRaises(runner.RunnerConflict):
                self_heal.continue_task(self.app, self.run_id, task['id'])

    def test_continue_give_up_keeps_files_and_returns_error(self):
        task = self._action_task_for_loop()
        fake = lambda root, changes: [self._fake_install_action()]
        run = _failed(step=1, name='新增网元', error='新增网元失败：网元名称不可重复')
        with mock.patch.object(self_heal, '_apply_changes', fake):
            done = self._run(task['id'], run_case=lambda *a, **k: run, ask=self._approve)
        with mock.patch.object(self_heal, '_ask_model', return_value={'give_up': True, 'reason': '需要人工检查页面'}):
            with self.app.app_context():
                with self.assertRaises(runner.RunnerError) as ctx:
                    self_heal.continue_task(self.app, self.run_id, done['id'])
        self.assertIn('需要人工检查页面', str(ctx.exception))
        self.assertEqual(len([t for t in self_heal.list_tasks(self.run_id) if t.get('parent_task_id') == done['id']]), 0)

    def test_install_library_saves_pip_freeze_snapshot(self):
        self.analysis['fixes'] = [{'label': '装库', 'advice': '安装缺少的库',
                                   'action': {'kind': 'install_library', 'name': 'requests', 'version': '2.32.3'}}]
        self._write_json(self.debug_dir / 'analysis.json', self.analysis)
        task = self._create()
        self._force_model(task['id'])
        fake_apply = lambda root, changes: [{'kind': 'install_library', 'name': 'requests',
                                             'installed': ['requests'], 'preexisting': False,
                                             'path': '', 'mtime': None}]
        ask = lambda *a, **k: {'verdict': 'approve', 'issues': []}
        with mock.patch.object(self_heal, '_apply_changes', fake_apply), \
                mock.patch.object(self_heal, '_pip_freeze', return_value='pytest==8.0\n'):
            done = self._run(task['id'], run_case=lambda *a, **k: _passed(), ask=ask)
        self.assertEqual(done['status'], 'passed')
        base = self_heal._baseline_dir(self.debug_dir, task['id'])
        snap = base / 'pip-freeze.txt'
        self.assertTrue(snap.is_file())
        self.assertIn('pytest==8.0', snap.read_text(encoding='utf-8'))
        manifest = json.loads((base / 'manifest.json').read_text(encoding='utf-8'))
        self.assertEqual(manifest.get('pip_freeze'), 'pip-freeze.txt')

    def test_reviewer_error_is_skipped_and_run_continues(self):
        task = self._create()
        self._force_model(task['id'])

        def ask(app, model, system, payload, timeout):
            raise RuntimeError('model timeout')

        result = self._run(task['id'], run_case=lambda *a, **k: _passed(), ask=ask)
        self.assertEqual(result['status'], 'passed')
        self.assertEqual(result['attempts'][0]['review']['verdict'], 'skipped')
        self.assertIn('model timeout', result['attempts'][0]['review']['error'])

    def test_env_error_keeps_change_unverified_then_manual_rollback(self):
        task = self._create()
        self._force_model(task['id'])

        def ask(app, model, system, payload, timeout):
            return {'verdict': 'approve', 'issues': []}

        run = {'run_id': 'vr9', 'status': 'error', 'failed_step': None,
               'error': '驱动版本不匹配', 'row_error': '', 'elapsed': 0.1}
        result = self._run(task['id'], run_case=lambda *a, **k: run, ask=ask)
        self.assertEqual(result['status'], 'applied_unverified')
        self.assertIn('撤销修改', result['result']['message'])
        self.assertIn('xpath=', self.case_file.read_text(encoding='utf-8'))
        with self.app.app_context():
            undone = self_heal.rollback_task(self.run_id, task['id'])
        self.assertEqual(undone['status'], 'rolled_back')
        self.assertEqual(self.case_file.read_bytes(), self.orig_bytes)

    def test_cancel_during_run_rolls_back(self):
        task = self._create()
        self._force_model(task['id'])

        def ask(app, model, system, payload, timeout):
            return {'verdict': 'approve', 'issues': []}

        cancelled = {'run_id': 'vr1', 'status': 'cancelled', 'failed_step': None,
                     'error': '', 'row_error': '', 'elapsed': 0.1}
        result = self._run(task['id'], run_case=lambda *a, **k: cancelled, ask=ask)
        self.assertEqual(result['status'], 'cancelled')
        self.assertEqual(self.case_file.read_bytes(), self.orig_bytes)

    def test_cancel_running_task_writes_marker(self):
        task = self._create()
        path = self_heal._task_file(self.debug_dir, task['id'])
        data = json.loads(path.read_text(encoding='utf-8'))
        data['status'] = 'running'
        self._write_json(path, data)
        self_heal._ACTIVE.add(task['id'])
        self.addCleanup(lambda: self_heal._ACTIVE.discard(task['id']))
        with self.app.app_context():
            out = self_heal.cancel_task(self.run_id, task['id'])
        self.assertTrue(out['cancel_requested'])
        self.assertTrue(self_heal._cancel_marker(self.debug_dir, task['id']).exists())

    def test_cancel_draft_marks_cancelled(self):
        task = self._create()
        with self.app.app_context():
            out = self_heal.cancel_task(self.run_id, task['id'])
        self.assertEqual(out['status'], 'cancelled')
        self.assertEqual(self.case_file.read_bytes(), self.orig_bytes)



class RollbackAndRecoveryTest(SelfHealBase):

    def _pass_task(self):
        task = self._create()
        self._force_model(task['id'])
        result = self._run(task['id'], run_case=lambda *a, **k: _passed(),
                           ask=lambda *a, **k: {'verdict': 'approve', 'issues': []})
        self.assertEqual(result['status'], 'passed')
        return result

    def test_manual_rollback_after_passed(self):
        task = self._pass_task()
        with self.app.app_context():
            out = self_heal.rollback_task(self.run_id, task['id'])
        self.assertEqual(out['status'], 'rolled_back')
        self.assertIn(self.case_rel, out['result']['rollback']['restored'])
        self.assertEqual(self.case_file.read_bytes(), self.orig_bytes)

    def test_rollback_does_not_overwrite_external_edit(self):
        task = self._pass_task()
        self.case_file.write_bytes('外部手工改过\n'.encode('utf-8'))
        with self.app.app_context():
            out = self_heal.rollback_task(self.run_id, task['id'])
        self.assertEqual(out['status'], 'rolled_back')
        conflicts = out['result']['rollback']['conflicts']
        self.assertEqual(conflicts[0]['path'], self.case_rel)
        self.assertIn('没有覆盖', conflicts[0]['reason'])
        self.assertEqual(self.case_file.read_bytes(), '外部手工改过\n'.encode('utf-8'))

    def test_stale_running_task_is_rolled_back_on_read(self):
        task = self._pass_task()
        # 模拟后端在任务跑到一半时重启：状态还是 running，但进程里没有线程
        path = self_heal._task_file(self.debug_dir, task['id'])
        data = json.loads(path.read_text(encoding='utf-8'))
        data['status'] = 'running'
        self._write_json(path, data)
        out = self._task(task['id'])
        self.assertEqual(out['status'], 'rolled_back')
        self.assertIn('中断', out['result']['message'])
        self.assertEqual(self.case_file.read_bytes(), self.orig_bytes)

    def test_rollback_task_refuses_when_running(self):
        task = self._create()
        path = self_heal._task_file(self.debug_dir, task['id'])
        data = json.loads(path.read_text(encoding='utf-8'))
        data['status'] = 'running'
        self._write_json(path, data)
        with self.app.app_context():
            with self.assertRaises(runner.RunnerConflict):
                self_heal.rollback_task(self.run_id, task['id'])

    def test_rollback_task_refuses_draft(self):
        task = self._create()
        with self.app.app_context():
            with self.assertRaises(runner.RunnerConflict):
                self_heal.rollback_task(self.run_id, task['id'])



    def test_fixed_with_followup_keeps_patch_until_manual_rollback(self):
        task = self._create()
        self._force_model(task['id'])
        ask = lambda *a, **k: {'verdict': 'approve', 'issues': [], 'risk_notes': []}
        run = _failed(step=1, name='新增网元', error='新增网元失败：网元名称不可重复')
        result = self._run(task['id'], run_case=lambda *a, **k: run, ask=ask)
        self.assertEqual(result['status'], 'fixed_with_followup')
        self.assertIn('xpath=', self.case_file.read_text(encoding='utf-8'))
        self.assertEqual(result['result']['residual']['error'], '新增网元失败：网元名称不可重复')
        with self.app.app_context():
            out = self_heal.rollback_task(self.run_id, task['id'])
        self.assertEqual(out['status'], 'rolled_back')
        self.assertIn(self.case_rel, out['result']['rollback']['restored'])
        self.assertEqual(self.case_file.read_bytes(), self.orig_bytes)
        self.assertEqual(out['result']['headline'], '已撤销这次修复')


class StartTaskGuardTest(SelfHealBase):

    class _FakeThread(object):
        def __init__(self, *args, **kwargs):
            self.args = args
            self.kwargs = kwargs
            self.started = False

        def start(self):
            self.started = True

    def test_start_requires_draft(self):
        task = self._create()
        path = self_heal._task_file(self.debug_dir, task['id'])
        data = json.loads(path.read_text(encoding='utf-8'))
        data['status'] = 'passed'
        self._write_json(path, data)
        with self.app.app_context():
            with self.assertRaises(runner.RunnerConflict):
                self_heal.start_task(self.app, self.run_id, task['id'])

    def test_start_unknown_task_is_404(self):
        with self.app.app_context():
            with self.assertRaises(runner.RunnerNotFound):
                self_heal.start_task(self.app, self.run_id, 'ft-00000000')

    def test_start_blocked_by_other_active_run(self):
        task = self._create()
        self._force_model(task['id'])
        runner._ACTIVE['other-run'] = types.SimpleNamespace(debug=None)
        self.addCleanup(lambda: runner._ACTIVE.pop('other-run', None))
        with self.app.app_context():
            with self.assertRaises(runner.RunnerConflict):
                self_heal.start_task(self.app, self.run_id, task['id'])
        self.assertEqual(self._task(task['id'])['status'], 'draft')

    def test_start_allows_own_paused_debug_handle_and_spawns_thread(self):
        task = self._create()
        self._force_model(task['id'])
        runner._ACTIVE[self.run_id] = types.SimpleNamespace(debug=object())
        self.addCleanup(lambda: runner._ACTIVE.pop(self.run_id, None))
        with mock.patch.object(self_heal.threading, 'Thread', self._FakeThread):
            with self.app.app_context():
                out = self_heal.start_task(self.app, self.run_id, task['id'])
        self.addCleanup(lambda: self_heal._ACTIVE.discard(task['id']))
        self.assertEqual(out['status'], 'running')
        self.assertEqual(out['progress']['stage'], 'backup')

    def test_second_task_blocked_while_one_running(self):
        task = self._create()
        self_heal._ACTIVE.add('ft-other')
        self.addCleanup(lambda: self_heal._ACTIVE.discard('ft-other'))
        with self.app.app_context():
            with self.assertRaises(runner.RunnerConflict):
                self_heal.start_task(self.app, self.run_id, task['id'])


class RunOutcomeTest(unittest.TestCase):

    def test_failed_row_picks_failed_step(self):
        info = {'status': 'failed', 'error': '', 'rows': [{
            'status': 'failed', 'error': 'boom',
            'steps': [{'title': '打开', 'status': 'passed'}, {'title': '点菜单', 'status': 'failed'}]}]}
        out = self_heal._run_outcome('v1', info, 0.0)
        self.assertEqual(out['status'], 'failed')
        self.assertEqual(out['failed_step'], {'no': 2, 'name': '点菜单'})

    def test_passed_with_failed_row_is_failed(self):
        info = {'status': 'passed', 'rows': [{'status': 'failed', 'steps': []}]}
        self.assertEqual(self_heal._run_outcome('v1', info, 0.0)['status'], 'failed')

    def test_passed_row_is_passed(self):
        info = {'status': 'passed', 'rows': [{'status': 'passed', 'steps': []}]}
        self.assertEqual(self_heal._run_outcome('v1', info, 0.0)['status'], 'passed')

    def test_env_error_and_stopped(self):
        env = {'status': 'failed', 'rows': [{'status': 'failed', 'env_error': True, 'steps': []}]}
        self.assertEqual(self_heal._run_outcome('v1', env, 0.0)['status'], 'env_error')
        stopped = {'status': 'stopped', 'rows': []}
        self.assertEqual(self_heal._run_outcome('v1', stopped, 0.0)['status'], 'cancelled')
        errored = {'status': 'error', 'error': '驱动没起来', 'rows': []}
        out = self_heal._run_outcome('v1', errored, 0.0)
        self.assertEqual(out['status'], 'error')
        self.assertEqual(out['error'], '驱动没起来')


class RequestTaskTest(SelfHealBase):
    """「按你的想法修」：用户自己写需求 → 模型翻译成 draft 任务书，走同一条执行管线。"""

    def _tasks(self):
        with self.app.app_context():
            return self_heal.list_tasks(self.run_id)

    def _create(self, requirement='把点击改成 role=option', reply=None):
        reply = reply or {
            'label': '改点击定位', 'root_cause': '原定位命中了隐藏项', 'advice': '换成 role=option 的 xpath',
            'evidence': ['页面只有一个 option'], 'patch': _patch(3), 'verify': '重跑确认第 1 步通过'}
        seen = {}

        def fake(app, model, system, payload, timeout):
            seen['system'] = system
            seen['payload'] = payload
            seen['model'] = model
            return reply

        with mock.patch.object(self_heal, '_ask_model', fake), \
                mock.patch.object(self_heal.debug_analysis, '_model', return_value='test/model'):
            with self.app.app_context():
                task = self_heal.create_task_from_request(self.app, self.run_id, requirement)
        return task, seen

    def test_request_builds_draft_with_real_diff_and_verify_plan(self):
        task, seen = self._create()
        self.assertEqual(task['status'], 'draft')
        self.assertEqual(task['source'], 'request')
        self.assertEqual(task['fix_index'], -1)
        self.assertEqual(task['requirement'], '把点击改成 role=option')
        self.assertEqual(task['model'], 'test/model')
        self.assertEqual(task['brief']['title'], '改点击定位')
        self.assertEqual(task['brief']['root_cause'], '原定位命中了隐藏项')
        self.assertEqual(task['brief']['evidence'], ['页面只有一个 option'])
        diff = task['brief']['diffs'][0]
        self.assertEqual(diff['file'], self.case_rel)
        self.assertIn('+    Click Element    xpath=', diff['unified'])
        verify = task['brief']['verify']
        self.assertEqual(verify['case_id'], 'rf|cases/demo.robot|日常运维菜单')
        self.assertIn('第 1 步', verify['expect'])
        self.assertEqual(verify['hint'], '重跑确认第 1 步通过')
        self.assertEqual(task['brief']['risks'], [])
        # 模型拿到：需求原文、分析结论、可写清单、当前磁盘原文（带行号）
        self.assertEqual(seen['system'], self_heal.REQUEST_SYSTEM)
        payload = seen['payload']
        self.assertEqual(payload['requirement'], '把点击改成 role=option')
        self.assertEqual(payload['writable_files'], [self.case_rel])
        self.assertEqual(payload['analysis']['cause'], '定位失效')
        self.assertEqual(payload['files'][0]['file'], self.case_rel)
        self.assertEqual(payload['files'][0]['lines'][2],
                         {'no': 3, 'text': '    Click Element    //span[text()="日常运维"]'})
        self.assertEqual(payload['error'], 'ElementNotFound')
        self.assertEqual(payload['previous_tasks'], [])
        # 只读：文件一个字节都没动；任务书已落盘
        self.assertEqual(self.case_file.read_bytes(), self.orig_bytes)
        self.assertEqual([t['id'] for t in self._tasks()], [task['id']])

    def test_request_reuses_draft_for_same_requirement_without_model_call(self):
        task, _ = self._create()
        with mock.patch.object(self_heal, '_ask_model', side_effect=AssertionError('不应重复调用')):
            with self.app.app_context():
                again = self_heal.create_task_from_request(self.app, self.run_id, '  把点击改成 role=option  ')
        self.assertEqual(again['id'], task['id'])

    def test_request_new_requirement_replaces_existing_draft(self):
        first, _ = self._create()
        second, _ = self._create('改成 role=menuitem', reply={
            'label': '换 menuitem', 'root_cause': '菜单项角色是 menuitem', 'patch': _patch(3, REVISED_LINE)})
        self.assertEqual(second['id'], first['id'])
        self.assertEqual(second['requirement'], '改成 role=menuitem')
        self.assertEqual(second['brief']['title'], '换 menuitem')
        self.assertIn(REVISED_LINE, second['brief']['diffs'][0]['unified'])
        drafts = [t for t in self._tasks() if t['status'] == 'draft']
        self.assertEqual(len(drafts), 1)

    def test_request_clarify_and_give_up_do_not_create_task(self):
        for reply, expect in (({'clarify': '你想改第几步？'}, '你想改第几步'),
                              ({'give_up': True, 'reason': '需要产品确认'}, '需要产品确认')):
            with mock.patch.object(self_heal, '_ask_model', return_value=reply), \
                    mock.patch.object(self_heal.debug_analysis, '_model', return_value='test/model'):
                with self.app.app_context():
                    with self.assertRaises(runner.RunnerError) as ctx:
                        self_heal.create_task_from_request(self.app, self.run_id, '改一下')
            self.assertIn(expect, str(ctx.exception))
        self.assertEqual(self._tasks(), [])

    def test_request_rejects_empty_requirement(self):
        with self.app.app_context():
            with self.assertRaises(runner.RunnerError):
                self_heal.create_task_from_request(self.app, self.run_id, '   ')
        self.assertEqual(self._tasks(), [])

    def test_request_rejects_patch_outside_writable_files(self):
        reply = {'label': '改别的文件', 'patch': {
            'file': 'cases/other.robot',
            'edits': [{'kind': 'replace', 'line': 1, 'before': 'x', 'after': 'y'}]}}
        with mock.patch.object(self_heal, '_ask_model', return_value=reply), \
                mock.patch.object(self_heal.debug_analysis, '_model', return_value='test/model'):
            with self.app.app_context():
                with self.assertRaises(runner.RunnerError) as ctx:
                    self_heal.create_task_from_request(self.app, self.run_id, '改别的文件')
        self.assertIn('可写清单', str(ctx.exception))
        self.assertEqual(self._tasks(), [])

    def test_request_rejects_patch_that_does_not_match_file(self):
        bad = {'file': self.case_rel, 'edits': [{
            'kind': 'replace', 'line': 3,
            'before': '    Click Element    //span[text()="不存在"]', 'after': PATCH_LINE}]}
        with mock.patch.object(self_heal, '_ask_model', return_value={'label': 'x', 'patch': bad}), \
                mock.patch.object(self_heal.debug_analysis, '_model', return_value='test/model'):
            with self.app.app_context():
                with self.assertRaises(runner.RunnerError) as ctx:
                    self_heal.create_task_from_request(self.app, self.run_id, '改定位')
        self.assertIn('对不上', str(ctx.exception))
        self.assertEqual(self._tasks(), [])
        self.assertEqual(self.case_file.read_bytes(), self.orig_bytes)

    def test_request_action_reply_builds_action_change_with_env_risk(self):
        reply = {'label': '装库', 'root_cause': '缺库', 'advice': '安装 requests',
                 'action': {'kind': 'install_library', 'name': 'requests', 'version': '2.32.3'}}
        task, _ = self._create('装上 requests', reply=reply)
        self.assertEqual(task['brief']['changes'][0]['kind'], 'install_library')
        self.assertEqual(task['brief']['changes'][0]['action']['name'], 'requests')
        self.assertTrue(any('工作区环境' in r['text'] for r in task['brief']['risks']))

    def test_request_risky_patch_is_flagged_not_blocked(self):
        # 用户要求删断言：照做，但风险规则要标出来（只提示，不拦）
        reply = {'label': '删掉断言', 'advice': '按你的要求删掉这行断言', 'patch': {
            'file': self.case_rel,
            'edits': [{'kind': 'replace', 'line': 4,
                       'before': "    Element Should Be Visible    //div[@id='x']", 'after': ''}]}}
        task, _ = self._create('把第 4 行断言删掉', reply=reply)
        self.assertTrue(any(r.get('kind') == 'removed_assert' for r in task['brief']['risks']))

    def test_request_blocked_while_other_task_running(self):
        self_heal._ACTIVE.add('ft-other')
        self.addCleanup(self_heal._ACTIVE.discard, 'ft-other')
        with self.app.app_context():
            with self.assertRaises(runner.RunnerConflict):
                self_heal.create_task_from_request(self.app, self.run_id, '改定位')

    def _write_setup_workspace(self):
        """用例通过公共资源里的 Suite Setup 登录，凭据变量在单独的 .py 里。"""
        (self.ws / 'res').mkdir()
        (self.ws / 'vars').mkdir()
        (self.ws / 'vars' / 'data.py').write_text(
            'passwd = "Ailink123456"\nims_url = "https://192.168.23.50"\n', encoding='utf-8')
        (self.ws / 'res' / 'common.resource').write_text(
            '*** Settings ***\nVariables    ../vars/data.py\n\n*** Keywords ***\n'
            '打开浏览器并登录\n    Log    admin@cmcc.com\n    Log    ${passwd}\n', encoding='utf-8')
        self.case_file.write_text(
            '*** Settings ***\nResource    res/common.resource\nSuite Setup    打开浏览器并登录\n\n'
            '*** Test Cases ***\n日常运维菜单\n    Click Element    //span[text()="日常运维"]\n'
            "    Element Should Be Visible    //div[@id='x']\n", encoding='utf-8')
        self.state['file'] = self.case_rel
        self._write_json(self.debug_dir / 'state.json', self.state)

    def test_request_follows_setup_keyword_and_variable_files(self):
        """按想法修要能自己顺着 Suite Setup 追到关键字定义和变量值，不能叫用户补文件。"""
        self._write_setup_workspace()
        reply = {'answer': '账号 admin@cmcc.com（res/common.resource:6），密码 ${passwd} = "Ailink123456"（vars/data.py:1）'}
        result, seen = self._create('帮我查一下这个脚本账号密码输入的啥', reply=reply)
        self.assertEqual(result['answer'], reply['answer'])
        self.assertEqual(self._tasks(), [], '查信息类问题不落任务书')
        payload = seen['payload']
        suite = payload['setup_keywords'][0]
        self.assertEqual('打开浏览器并登录', suite['name'])
        self.assertEqual('res/common.resource', suite['file'])
        self.assertEqual(5, suite['line'])
        body = '\n'.join(row['text'] for row in suite['body'])
        self.assertIn('admin@cmcc.com', body)
        self.assertIn('${passwd}', body)
        vars_by_name = {v['name']: v for v in suite['variables']}
        self.assertEqual('vars/data.py', vars_by_name['passwd']['file'])
        self.assertIn('Ailink123456', vars_by_name['passwd']['text'])
        files = [f['file'] for f in payload['files']]
        self.assertIn('res/common.resource', files)
        self.assertIn('vars/data.py', files)
        self.assertIn('res/common.resource', payload['writable_files'])
        self.assertIn('vars/data.py', payload['writable_files'])
        # 话说清楚：查信息走 answer，不要问用户要文件
        self.assertIn('setup_keywords', seen['system'])
        self.assertIn('answer', seen['system'])
        self.assertIn('顺着', seen['system'])

    def test_request_can_patch_setup_variable_file(self):
        """用户要改登录凭据时，Suite Setup 引用的变量文件也要在可写清单里。"""
        self._write_setup_workspace()
        reply = {'label': '改登录密码', 'root_cause': '测试数据里的密码不对',
                 'advice': '把 vars/data.py 里的 passwd 改成新密码',
                 'patch': {'file': 'vars/data.py', 'edits': [{
                     'kind': 'replace', 'line': 1,
                     'before': 'passwd = "Ailink123456"', 'after': 'passwd = "NewPass123"'}]},
                 'verify': '重跑确认登录成功'}
        task, seen = self._create('把密码改成 NewPass123', reply=reply)
        self.assertEqual(task['status'], 'draft')
        self.assertIn('vars/data.py', task['writable_files'])
        self.assertIn('vars/data.py', seen['payload']['writable_files'])
        self.assertEqual(task['brief']['diffs'][0]['file'], 'vars/data.py')
        self.assertIn('+passwd = "NewPass123"', task['brief']['diffs'][0]['unified'])

    def test_request_requires_done_analysis(self):
        self.analysis['status'] = 'running'
        self._write_json(self.debug_dir / 'analysis.json', self.analysis)
        with self.app.app_context():
            with self.assertRaises(runner.RunnerError):
                self_heal.create_task_from_request(self.app, self.run_id, '改定位')

    def test_followup_from_request_keeps_requirement_and_negative_fix_index(self):
        task, _ = self._create()
        path = self_heal._task_file(self.debug_dir, task['id'])
        data = json.loads(path.read_text(encoding='utf-8'))
        data['status'] = 'fixed_with_followup'
        data['result'] = {'outcome': 'fixed_with_followup', 'message': '原问题已解决，但仍有新失败',
                          'resolved': True,
                          'residual': {'status': 'failed', 'failed_step': {'no': 1, 'name': '点菜单'},
                                       'error': '新失败'}}
        self._write_json(path, data)
        with mock.patch.object(self_heal, '_ask_model', return_value={
                'label': '修新失败', 'advice': '改定位', 'root_cause': '新失败原因',
                'patch': _patch(3, REVISED_LINE), 'verify': '重跑确认'}):
            with self.app.app_context():
                child = self_heal.continue_task(self.app, self.run_id, task['id'])
        self.assertEqual(child['source'], 'followup')
        self.assertEqual(child['fix_index'], -1)
        self.assertEqual(child['requirement'], '把点击改成 role=option')

    def test_request_task_runs_through_same_heal_loop(self):
        task, _ = self._create('把点击改成 role=option')
        seen = {}

        def reviewer(app, model, system, payload, timeout):
            seen['payload'] = payload
            return {'verdict': 'approve', 'issues': [], 'risk_notes': []}

        done = self._run(task['id'], run_case=lambda *a, **k: _passed(), ask=reviewer)
        self.assertEqual(done['status'], 'passed')
        self.assertEqual(done['attempts'][0]['source'], 'request')
        self.assertEqual(seen['payload']['task']['requirement'], '把点击改成 role=option')
        self.assertIn(PATCH_LINE, self.case_file.read_text(encoding='utf-8'))


class FixTaskRouteTest(SelfHealBase):

    def setUp(self):
        super().setUp()
        from app.routes.testrun import testrun_bp
        self.http = Flask(__name__)
        self.http.config['TEST_RUN_FOLDER'] = str(self.tmp / 'runs')
        self.http.register_blueprint(testrun_bp, url_prefix='/api')
        self.client = self.http.test_client()
        self.base = '/api/automation/testrun/debug/%s/fix-tasks' % self.run_id

    def test_create_list_get_cancel_start_flow(self):
        res = self.client.post(self.base, json={'index': 0})
        self.assertEqual(res.status_code, 201)
        task = res.get_json()
        self.assertEqual(task['status'], 'draft')
        tid = task['id']

        res = self.client.get(self.base)
        self.assertEqual(res.status_code, 200)
        self.assertEqual([t['id'] for t in res.get_json()['items']], [tid])

        res = self.client.get('%s/%s' % (self.base, tid))
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.get_json()['brief']['verify']['case_id'], 'rf|cases/demo.robot|日常运维菜单')

        res = self.client.post('%s/%s/cancel' % (self.base, tid))
        self.assertEqual(res.status_code, 202)
        self.assertEqual(res.get_json()['status'], 'cancelled')

        res = self.client.post('%s/%s/start' % (self.base, tid))
        self.assertEqual(res.status_code, 409)

        res = self.client.post('%s/%s/rollback' % (self.base, tid))
        self.assertEqual(res.status_code, 409)

    def test_unknown_task_and_bad_index(self):
        res = self.client.get('%s/ft-00000000' % self.base)
        self.assertEqual(res.status_code, 404)
        res = self.client.post('%s/ft-00000000/start' % self.base)
        self.assertEqual(res.status_code, 404)
        res = self.client.post(self.base, json={'index': 99})
        self.assertEqual(res.status_code, 404)
        res = self.client.post(self.base, json={'index': 'abc'})
        self.assertEqual(res.status_code, 400)
        res = self.client.post(self.base, json={})
        self.assertEqual(res.status_code, 400)

    def test_list_for_unknown_run_is_empty(self):
        res = self.client.get('/api/automation/testrun/debug/no-such-run/fix-tasks')
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.get_json()['items'], [])


    def test_continue_route_rejects_draft_and_returns_followup_draft(self):
        res = self.client.post(self.base, json={'index': 0})
        tid = res.get_json()['id']
        res = self.client.post('%s/%s/continue' % (self.base, tid), json={})
        self.assertEqual(res.status_code, 409)
        path = self_heal._task_file(self.debug_dir, tid)
        data = json.loads(path.read_text(encoding='utf-8'))
        data['status'] = 'fixed_with_followup'
        data['result'] = {'outcome': 'fixed_with_followup', 'message': '原问题已解决，但仍有新失败',
                          'resolved': True, 'residual': {'status': 'failed',
                                                         'failed_step': {'no': 1, 'name': '点菜单'},
                                                         'error': '新增网元提示：名称不可重复'}}
        self._write_json(path, data)
        with mock.patch.object(self_heal, '_ask_model', return_value={
                'label': '换定位', 'advice': '改成 role=menuitem', 'root_cause': '定位变了',
                'patch': _patch(3, REVISED_LINE), 'verify': '重跑确认'}):
            res = self.client.post('%s/%s/continue' % (self.base, tid), json={})
        self.assertEqual(res.status_code, 201)
        child = res.get_json()
        self.assertEqual(child['status'], 'draft')
        self.assertEqual(child['parent_task_id'], tid)
        self.assertEqual(child['brief']['title'], '换定位')
        self.assertEqual(child['brief']['diffs'][0]['file'], self.case_rel)

    def test_continue_route_unknown_task_404(self):
        res = self.client.post('%s/ft-00000000/continue' % self.base, json={})
        self.assertEqual(res.status_code, 404)


    def test_note_is_passed_through(self):
        res = self.client.post(self.base, json={'index': 0, 'note': '只改定位，别动等待'})
        self.assertEqual(res.status_code, 201)
        self.assertEqual(res.get_json()['note'], '只改定位，别动等待')


    def test_from_requirement_route_creates_draft_and_rejects_empty(self):
        with mock.patch.object(self_heal, '_ask_model', return_value={
                'label': '改点击定位', 'root_cause': '定位失效', 'patch': _patch(3), 'verify': '重跑确认'}):
            with mock.patch.object(self_heal.debug_analysis, '_model', return_value='test/model'):
                res = self.client.post('%s/from-requirement' % self.base,
                                       json={'requirement': '把点击改成 role=option'})
        self.assertEqual(res.status_code, 201)
        task = res.get_json()
        self.assertEqual(task['source'], 'request')
        self.assertEqual(task['status'], 'draft')
        self.assertEqual(task['requirement'], '把点击改成 role=option')
        self.assertEqual(task['brief']['diffs'][0]['file'], self.case_rel)

        res = self.client.post('%s/from-requirement' % self.base, json={'requirement': '  '})
        self.assertEqual(res.status_code, 400)
        res = self.client.post('%s/from-requirement' % self.base, json={})
        self.assertEqual(res.status_code, 400)


if __name__ == '__main__':
    unittest.main()

