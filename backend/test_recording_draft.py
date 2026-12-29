# -*- coding: utf-8 -*-
"""录制存档：保存 / 列表 / 详情 / 删除 / 续录恢复。

存档的意义是「系统关了也能接着录」，所以这里重点验三件事：
  1. 存进去的步骤能原样读回来，且剥掉了只服务录制当场的大字段（shot / matches）；
  2. 同一条会话重复保存是覆盖，不在列表里堆副本；
  3. 续录时 start_new 拿得到 restore_steps，步骤灌回会话后编号与别名都还在。
"""
import copy
import os
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

_TMP = tempfile.mkdtemp(prefix='recording-drafts-')
_SLASH = chr(47)
os.environ['DATABASE_URL'] = 'sqlite:///' + os.path.join(_TMP, 'test.db').replace(chr(92), _SLASH)
os.environ['AUTOMATION_WORKSPACE_ROOT'] = os.path.join(_TMP, 'workspaces')
Path(os.environ['AUTOMATION_WORKSPACE_ROOT'], 'proj').mkdir(parents=True, exist_ok=True)

from app import create_app  # noqa: E402
from app.models import db  # noqa: E402
from app.models.recording_draft import RecordingDraft  # noqa: E402
from app.services.recording import drafts, emit, ir, locators  # noqa: E402
from app.services.recording.session import RecordingSession  # noqa: E402
from test_support import reset_database  # noqa: E402

# 录制时的完整目标：candidates / primary 都带 spec，才是能拿去查询页面的定位。
_SNAP = {
    'tag': 'button', 'role': 'button', 'role_attr': 'button', 'name': '登录',
    'text': '登录', 'css': '#ok', 'id': 'login-btn',
}


def _recorded_step(snap=None, no=1):
    """按真实录制链路造一步：候选由 build_specs 生成，每条都带 spec。"""
    snap = dict(snap or _SNAP)
    candidates = [{'kind': spec['kind'], 'desc': spec['desc'], 'count': 1,
                   'index': None, 'relation': 'self', 'spec': spec}
                  for spec in locators.build_specs(snap)]
    return {
        'no': no, 'type': 'click', 'text': None, 'value': None, 'page_index': 0,
        'source': 'record', 'label': None, 'url': None, 'intent': None, 'dialog': None,
        'target': {
            'snap': snap,
            'candidates': candidates,
            'primary': dict(candidates[0]),
            'status': 'unique', 'alias': '登录按钮', 'count': 1,
            # 只服务录制当场的大字段：存档必须剥掉，否则一份草稿能胀到几十兆。
            'shot': 'data:image/jpeg;base64,AAAA',
            'matches': [{'text': '登录', 'tag': 'button'}],
        },
    }


STEP = _recorded_step()


class FakeSession(object):
    base_url = 'http://x/login'
    workspace = 'proj'
    framework = 'playwright-ts'
    status = 'recording'

    def __init__(self, steps=None):
        self._steps = copy.deepcopy(steps if steps is not None else [STEP])
        self._draft_id = None

    def snapshot(self):
        return {'steps': copy.deepcopy(self._steps), 'picks': []}

    def ir(self):
        return [ir.replay_view(s) for s in self._steps]

    def local_actions(self):
        return copy.deepcopy(getattr(self, '_local', []))

    def set_local_actions(self, actions):
        self._local = copy.deepcopy(actions)
        return self


class DraftServiceTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = create_app()
        cls.app.config['TESTING'] = True
        cls.client = cls.app.test_client()

    def setUp(self):
        with self.app.app_context():
            reset_database()

    def test_save_strips_heavy_fields(self):
        with self.app.app_context():
            draft = drafts.save(FakeSession(), {'title': '登录流程', 'model': 'm1'})
            stored = draft.steps()
            self.assertEqual(len(stored), 1)
            target = stored[0]['target']
            self.assertNotIn('shot', target)
            self.assertNotIn('matches', target)
            # 定位靠的是 snap，这个必须留着，否则续录后生成不出候选定位。
            self.assertEqual(target['snap']['name'], '登录')
            self.assertEqual(target['alias'], '登录按钮')

    def test_save_keeps_locator_spec(self):
        """存档必须保留定位 spec：续录后生成任务书、回放都要拿它去查页面。"""
        with self.app.app_context():
            draft = drafts.save(FakeSession(), {'title': '登录流程'})
            target = draft.steps()[0]['target']
            methods = [c['spec']['method'] for c in target['candidates']]
            self.assertIn('get_by_role', methods)
            # 稳定 id 现在排在 role 前面，主定位是 #login-btn
            self.assertEqual(target['candidates'][0]['spec']['method'], 'locator')
            self.assertEqual(target['primary']['spec']['args'], ['#login-btn'])

    def test_save_keeps_groups(self):
        """分组名要跟着存档走，成员靠步骤上的 group 字段，两者都不能丢。"""
        session = FakeSession()
        session._steps[0]['group'] = 'g1'
        session.snapshot = lambda: {
            'steps': copy.deepcopy(session._steps), 'picks': [],
            'groups': [{'id': 'g1', 'name': '登录网管', 'desc': '账号密码',
                        'from': 1, 'to': 1, 'count': 1}],
        }
        with self.app.app_context():
            draft = drafts.save(session, {'title': '分组'})
            self.assertEqual([{'id': 'g1', 'name': '登录网管', 'desc': '账号密码'}],
                             drafts.groups_of(draft))
            self.assertEqual('g1', draft.steps()[0]['group'])

    def test_detail_carries_group_names(self):
        """详情（从生成记录里打开那条路）也要带组名：步骤上只有 g1/g2 这种 id，
        少了 groups 一项，界面上每一段都会退化成「分组」。"""
        session = FakeSession()
        session._steps[0]['group'] = 'g1'
        session.snapshot = lambda: {
            'steps': copy.deepcopy(session._steps), 'picks': [],
            'groups': [{'id': 'g1', 'name': '登录网管', 'desc': '',
                        'from': 1, 'to': 1, 'count': 1}],
        }
        with self.app.app_context():
            draft = drafts.save(session, {'title': '分组'})
            body = draft.to_dict(with_steps=True)
            self.assertEqual('登录网管', body['groups'][0]['name'])
            self.assertEqual('g1', body['steps'][0]['group'])

    def test_save_keeps_names_when_snapshot_lost_them(self):
        """会话里的组名丢了（旧进程、恢复失败）也不能把存档里已有的名字一起抹掉。"""
        session = FakeSession()
        session._steps[0]['group'] = 'g1'
        session.snapshot = lambda: {
            'steps': copy.deepcopy(session._steps), 'picks': [],
            'groups': [{'id': 'g1', 'name': '登录网管', 'desc': '',
                        'from': 1, 'to': 1, 'count': 1}],
        }
        with self.app.app_context():
            draft = drafts.save(session, {'title': '分组'})
            # 第二次保存：快照里的名字变空了，靠存档里那份兜底。
            session.snapshot = lambda: {
                'steps': copy.deepcopy(session._steps), 'picks': [],
                'groups': [{'id': 'g1', 'name': '', 'desc': '',
                            'from': 1, 'to': 1, 'count': 1}],
            }
            same = drafts.save(session, {'title': '分组'})
            self.assertEqual('登录网管', drafts.groups_of(same)[0]['name'],
                             '名字不该被一次空快照覆盖')

    def test_save_twice_updates_same_row(self):
        with self.app.app_context():
            session = FakeSession()
            first = drafts.save(session, {'title': 'a'})
            session._steps.append(copy.deepcopy(STEP))
            second = drafts.save(session, {'title': 'b'})
            self.assertEqual(first.id, second.id)
            self.assertEqual(RecordingDraft.query.count(), 1)
            self.assertEqual(second.step_count, 2)
            self.assertEqual(second.title, 'b')

    def test_list_omits_steps_and_detail_has_them(self):
        with self.app.app_context():
            drafts.save(FakeSession(), {'title': '登录流程'})
        listed = self.client.get('/api/automation/recording/drafts').get_json()
        self.assertEqual(len(listed['drafts']), 1)
        self.assertNotIn('steps', listed['drafts'][0])
        detail = self.client.get('/api/automation/recording/drafts/%s' % listed['drafts'][0]['id'])
        self.assertEqual(detail.status_code, 200)
        self.assertEqual(len(detail.get_json()['steps']), 1)

    def test_delete(self):
        with self.app.app_context():
            draft = drafts.save(FakeSession(), {'title': 'x'})
            draft_id = draft.id
        self.assertEqual(self.client.delete('/api/automation/recording/drafts/%s' % draft_id).status_code, 200)
        with self.app.app_context():
            self.assertIsNone(drafts.get(draft_id))

    def test_restore_preloads_steps_and_aliases(self):
        """续录：步骤灌回会话后编号连续、别名预占，新元素不会撞名。"""
        session = RecordingSession.__new__(RecordingSession)
        session._steps = []
        session._alias_keys = {}
        session._restore([copy.deepcopy(STEP), dict(copy.deepcopy(STEP), no=99)])
        self.assertEqual([s['no'] for s in session._steps], [1, 2])
        self.assertEqual(session._alias_keys, {'restored:登录按钮': '登录按钮'})
        # 恢复后浏览器打开起始地址的那次导航，要当成存档里的「打开页面」，
        # 否则步骤列表开头会多出一条重复的 goto。
        self.assertTrue(session._restored)

    def test_restore_ignores_empty(self):
        session = RecordingSession.__new__(RecordingSession)
        session._steps = []
        session._alias_keys = {}
        session._restore([])
        self.assertEqual(session._steps, [])

    def test_restore_hydrates_spec_for_old_draft(self):
        """老存档只剩前端视图（candidates 没有 spec），续录要按快照把定位补回来。

        线上症状：RF 框架续录后点「生成任务书」，emit._fmt 取 candidate['spec']
        直接 KeyError('spec') → 500「服务器内部错误：'spec'」。
        """
        public = ir.public_step(copy.deepcopy(STEP))
        self.assertNotIn('spec', public['target']['candidates'][0])
        session = RecordingSession.__new__(RecordingSession)
        session._steps = []
        session._alias_keys = {}
        session._restore([public])
        target = session._steps[0]['target']
        self.assertTrue(all(c.get('spec') for c in target['candidates']))
        info = emit._locator_info(target, 'robot-selenium')
        self.assertIsNotNone(info)
        self.assertFalse(info.get('missing_spec'))
        self.assertTrue(info['locator'].startswith('xpath='))

    def test_prepare_reports_unlocated_step(self):
        """确实补不出定位时，报「第 N 步请重新拾取」，而不是让 KeyError 冒到全局 500。"""
        public = ir.public_step(copy.deepcopy(STEP))
        root = os.path.join(os.environ['AUTOMATION_WORKSPACE_ROOT'], 'proj')
        with self.assertRaises(emit.EmitError) as ctx:
            emit._prepare(root, [public], 'robot-selenium', '', {})
        self.assertIn('第 1 步', str(ctx.exception))
        self.assertIn('缺少定位信息', str(ctx.exception))


class DraftRouteTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = create_app()
        cls.app.config['TESTING'] = True
        cls.client = cls.app.test_client()

    def setUp(self):
        with self.app.app_context():
            reset_database()
        RecordingSession._current = None

    def test_save_requires_a_session(self):
        res = self.client.post('/api/automation/recording/drafts', json={'title': 'x'})
        self.assertEqual(res.status_code, 404)

    def test_save_from_current_session(self):
        RecordingSession._current = FakeSession()
        res = self.client.post('/api/automation/recording/drafts',
                               json={'title': '登录流程', 'workspace': 'proj',
                                     'framework': 'playwright-ts', 'model': 'm1'})
        self.assertEqual(res.status_code, 200)
        data = res.get_json()['draft']
        self.assertEqual(data['step_count'], 1)
        self.assertEqual(data['base_url'], 'http://x/login')
        self.assertEqual(data['title'], '登录流程')

    def test_resume_passes_steps_and_draft_id(self):
        with self.app.app_context():
            draft = drafts.save(FakeSession(), {'title': '登录流程', 'workspace': 'proj',
                                                'framework': 'playwright-ts'})
            draft_id = draft.id

        started = {}

        class FakeStarted(object):
            def snapshot(self):
                return {'id': 's1', 'status': 'recording', 'steps': draft.steps()}

            def dispose(self):
                pass

        def fake_start(base_url, **kwargs):
            started['base_url'] = base_url
            started.update(kwargs)
            return FakeStarted()

        with mock.patch.object(RecordingSession, 'start_new', side_effect=fake_start), \
                mock.patch('app.routes.recording._prime_project_memory'):
            res = self.client.post('/api/automation/recording/drafts/%s/resume' % draft_id)
        self.assertEqual(res.status_code, 201)
        self.assertEqual(started['base_url'], 'http://x/login')
        self.assertEqual(started['draft_id'], draft_id)
        self.assertEqual(len(started['restore_steps']), 1)
        self.assertEqual(started['restore_steps'][0]['target']['alias'], '登录按钮')
        # 分组名和「只收拢」的动作也要一起递过去：步骤上只有 g1/g2 这种 id，
        # 名字单独存，漏一个续录进来就全变成「分组」。
        self.assertIn('restore_groups', started)
        self.assertIn('restore_actions', started)

    def test_start_new_forwards_restore_groups(self):
        """start_new 必须把 restore_groups / restore_actions 交给构造函数。

        路由测试把 start_new 整个换掉了，所以「路由传了、start_new 丢在半路」这种
        断链在那里看不出来——续录后每段都叫「分组」就是这个断链造成的。
        """
        captured = {}

        def fake_init(self, base_url, **kwargs):
            captured.update(kwargs)
            self.id = 's1'
            self.error = None
            self.status = 'recording'
            self._thread = mock.Mock()
            self._ready = mock.Mock()
            self._ready.wait = lambda timeout=None: True

        groups = [{'id': 'g1', 'name': '登录网管', 'desc': ''}]
        actions = [{'id': 'a1', 'name': '查询'}]
        RecordingSession._current = None
        with mock.patch.object(RecordingSession, '__init__', fake_init):
            RecordingSession.start_new('http://x/login', restore_steps=[dict(STEP)],
                                       restore_groups=groups, restore_actions=actions)
        self.assertEqual(groups, captured.get('restore_groups'))
        self.assertEqual(actions, captured.get('restore_actions'))
        RecordingSession._current = None

    def test_save_carries_local_actions(self):
        """「只收拢步骤」的动作不进动作库，存档必须自带一份，否则续录后调用全成孤儿。"""
        session = FakeSession().set_local_actions([{
            'id': 'a_local', 'name': '查询终端', 'desc': '', 'local': True,
            'params': [], 'steps': [dict(STEP, no=1), dict(STEP, no=2)],
        }])
        with self.app.app_context():
            draft = drafts.save(session, {'title': '带局部动作'})
            self.assertEqual(1, len(draft.local_actions()))
            self.assertEqual('查询终端', draft.local_actions()[0]['name'])
            self.assertTrue(draft.local_actions()[0]['local'])
            # 子步骤里的截图同样要剥掉，不然草稿会被撑大几十倍。
            self.assertNotIn('shot', draft.local_actions()[0]['steps'][0]['target'])

    def test_save_without_local_actions_writes_null(self):
        with self.app.app_context():
            draft = drafts.save(FakeSession(), {'title': '普通'})
            self.assertIsNone(draft.local_actions_json)
            self.assertEqual([], drafts.local_actions_of(draft))

    def test_resume_passes_local_actions(self):
        session = FakeSession().set_local_actions([{
            'id': 'a_local', 'name': '查询终端', 'local': True, 'params': [],
            'steps': [dict(STEP, no=1)],
        }])
        with self.app.app_context():
            draft = drafts.save(session, {'title': '带局部动作', 'workspace': 'proj'})
            draft_id = draft.id

        started = {}

        class FakeStarted(object):
            def snapshot(self):
                return {'id': 's1', 'status': 'recording', 'steps': []}

            def dispose(self):
                pass

        def fake_start(base_url, **kwargs):
            started.update(kwargs)
            return FakeStarted()

        with mock.patch.object(RecordingSession, 'start_new', side_effect=fake_start), \
                mock.patch('app.routes.recording._prime_project_memory'):
            res = self.client.post('/api/automation/recording/drafts/%s/resume' % draft_id)
        self.assertEqual(res.status_code, 201)
        self.assertEqual(1, len(started['restore_actions']))
        self.assertEqual('a_local', started['restore_actions'][0]['id'])

    def test_resume_rejects_missing_draft(self):
        res = self.client.post('/api/automation/recording/drafts/nope/resume')
        self.assertEqual(res.status_code, 404)

    def _saved_draft_id(self, title='登录流程'):
        with self.app.app_context():
            draft = drafts.save(FakeSession(), {'title': title, 'workspace': 'proj',
                                                'framework': 'playwright-ts'})
            return draft.id

    def test_rename_draft(self):
        """改名只动名字：列表里认错名字时不用重存一份，步骤一步都不能少。"""
        draft_id = self._saved_draft_id()
        res = self.client.patch('/api/automation/recording/drafts/%s' % draft_id,
                                json={'title': '  终端资产导入导出  '})
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.get_json()['draft']['title'], '终端资产导入导出')
        with self.app.app_context():
            draft = drafts.get(draft_id)
            self.assertEqual(draft.title, '终端资产导入导出')
            self.assertEqual(len(draft.steps()), 1)

    def test_rename_rejects_blank_name(self):
        draft_id = self._saved_draft_id()
        for bad in ('', '   ', None, 123):
            res = self.client.patch('/api/automation/recording/drafts/%s' % draft_id,
                                    json={'title': bad})
            self.assertEqual(res.status_code, 400)

    def test_rename_rejects_overlong_name(self):
        draft_id = self._saved_draft_id()
        res = self.client.patch('/api/automation/recording/drafts/%s' % draft_id,
                                json={'title': 'x' * 201})
        self.assertEqual(res.status_code, 400)

    def test_rename_missing_draft(self):
        res = self.client.patch('/api/automation/recording/drafts/nope',
                                json={'title': '随便'})
        self.assertEqual(res.status_code, 404)

    def test_load_restores_steps_without_browser(self):
        with self.app.app_context():
            draft = drafts.save(FakeSession(), {'title': '登录流程', 'workspace': 'proj',
                                                'framework': 'playwright-ts'})
            draft_id = draft.id
        captured = {}

        class FakeLoaded(object):
            def snapshot(self):
                return {'id': 's2', 'status': 'stopped', 'steps': draft.steps(),
                        'browser_open': False}

        def fake_restore(**kwargs):
            captured.update(kwargs)
            return FakeLoaded()

        with mock.patch.object(RecordingSession, 'restore_only', side_effect=fake_restore):
            res = self.client.post('/api/automation/recording/drafts/%s/load' % draft_id)
        self.assertEqual(res.status_code, 201)
        data = res.get_json()
        # 会话直接是 stopped：前端据此把「生成任务书」当可用状态，不显示录制中。
        self.assertEqual(data['status'], 'stopped')
        self.assertFalse(data['browser_open'])
        # 步骤随会话一起给，前端不用再取一次。
        self.assertEqual(len(data['steps']), 1)
        self.assertEqual(data['steps'][0]['target']['alias'], '登录按钮')
        # 配置跟着回给前端，录制页据此预填工作区 / 框架 / 目标文件。
        self.assertEqual(data['draft']['id'], draft_id)
        self.assertEqual(captured['restore_steps'][0]['target']['alias'], '登录按钮')
        self.assertEqual(captured['draft_id'], draft_id)
        self.assertEqual(captured['framework'], 'playwright-ts')

    def test_load_missing_draft(self):
        res = self.client.post('/api/automation/recording/drafts/nope/load')
        self.assertEqual(res.status_code, 404)

    def test_load_rejects_when_recording(self):
        """正在录的时候不许把存档塞进来：会把当前会话换掉，录到一半的步骤就没了。"""
        RecordingSession._current = FakeSession()  # status = 'recording'
        with self.app.app_context():
            draft = drafts.save(FakeSession(), {'title': '登录流程'})
            draft_id = draft.id
        res = self.client.post('/api/automation/recording/drafts/%s/load' % draft_id)
        self.assertEqual(res.status_code, 409)


class RestoreOnlyTest(unittest.TestCase):
    """`restore_only` 要造出「停止后的会话」：能生成、能改步骤，但不碰浏览器。"""

    @classmethod
    def setUpClass(cls):
        cls.app = create_app()
        cls.app.config['TESTING'] = True

    def setUp(self):
        RecordingSession._current = None

    def tearDown(self):
        RecordingSession._current = None

    def _restore(self):
        return RecordingSession.restore_only(
            base_url='http://x/login',
            workspace=str(Path(os.environ['AUTOMATION_WORKSPACE_ROOT'], 'proj')),
            framework='playwright-ts',
            restore_steps=[copy.deepcopy(STEP)],
            draft_id='d1',
        )

    def test_session_is_stopped_and_has_steps(self):
        session = self._restore()
        self.assertEqual(session.status, 'stopped')
        self.assertFalse(session._thread.is_alive(), '不该起录制线程')
        self.assertEqual(len(session.ir()), 1)
        self.assertEqual(session.ir()[0]['target']['alias'], '登录按钮')
        self.assertTrue(session.snapshot()['steps'])
        self.assertFalse(session.snapshot()['browser_open'])

    def test_browser_commands_refuse_instead_of_hanging(self):
        """拾取 / 回放要碰浏览器：必须立刻说「录制已结束」，不能排进队列等超时。"""
        session = self._restore()
        with self.assertRaises(Exception) as caught:
            session.set_pick(True)
        self.assertIn('录制已结束', str(caught.exception))

    def test_stop_is_idempotent(self):
        session = self._restore()
        self.assertEqual(session.stop()['status'], 'stopped')

    def test_replaces_previous_session(self):
        first = self._restore()
        second = self._restore()
        self.assertIs(RecordingSession.current(), second)
        self.assertIsNot(first, second)


if __name__ == '__main__':
    unittest.main()
