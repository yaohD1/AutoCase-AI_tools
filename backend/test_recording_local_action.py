# -*- coding: utf-8 -*-
"""「只收拢步骤、不进动作库」的封装，以及 AI 起名。

两件事分开测，因为它们坏起来的表现完全不同：
- 局部动作的边界在于**它绝不能出现在 .autocase/actions.json 里**。一旦漏进去，
  用户下次录制会看到一堆一次性动作，而这正是他要避免的。
- 起名是锦上添花，坏掉必须只影响「名字没换」，绝不能连带封装失败。
"""
import json
import tempfile
import threading
import unittest
from pathlib import Path

from app.services.recording import actions as a
from app.services.recording import naming
from app.services.recording.session import RecordingError, RecordingSession

def target(alias, name=None):
    return {'alias': alias, 'snap': {'tag': 'input', 'name': name or alias},
            'candidates': [], 'primary': None, 'status': 'unique'}


LOGIN = [
    {'no': 1, 'type': 'fill', 'value': 'admin', 'target': target('用户名', 'username')},
    {'no': 2, 'type': 'fill', 'value': '123456', 'target': target('密码', 'password')},
    {'no': 3, 'type': 'click', 'value': None, 'target': target('登录按钮')},
    {'no': 4, 'type': 'assert', 'value': None, 'text': '工作台', 'target': target('工作台')},
]


def make_session(workspace=None, steps=None):
    session = RecordingSession.__new__(RecordingSession)
    session.id = 'test-session'
    session.base_url = 'http://example.test'
    session.status = 'recording'
    session.error = None
    session.workspace = workspace
    session._lock = threading.RLock()
    session._steps = [dict(s) for s in (steps or LOGIN)]
    session._actions = {}
    session._actions_error = None
    session._picks = []
    session._alias_keys = {}
    session._pick = False
    session._paused = False
    session._panel_page = None
    session._panel_hwnd = 0
    session._browser = None
    session._storage_state = None
    session._ask = None
    session._schedule_hud = lambda: None
    return session


def library_file(workspace):
    return Path(workspace) / a.LIBRARY_DIR / a.LIBRARY_FILE


class LocalGroupTest(unittest.TestCase):
    def test_local_flag_on_action(self):
        _, action = a.group(LOGIN, [1, 2], '填账号', local=True)
        self.assertTrue(action.get('local'))

    def test_flag_absent_by_default(self):
        _, action = a.group(LOGIN, [1, 2], '填账号')
        self.assertNotIn('local', action)

    def test_not_written_to_library(self):
        with tempfile.TemporaryDirectory() as tmp:
            session = make_session(workspace=tmp)
            data = session.group_steps([1, 2], '填账号', into_library=False)
            self.assertFalse(library_file(tmp).exists(), '局部动作不该落盘')
            self.assertTrue(data['actions'][0]['local'])
            # 4 步里收走 2 步 → 1 条调用 + 剩下 2 步。
            self.assertEqual(3, len(data['steps']))
            self.assertEqual('call', data['steps'][0]['type'])

    def test_still_in_snapshot(self):
        """不落盘不等于看不见：动作列表、步数、调用数都要照常。"""
        session = make_session()
        data = session.group_steps([1, 2, 3], '登录', into_library=False)
        self.assertEqual(1, len(data['actions']))
        self.assertEqual(3, data['actions'][0]['steps'])
        self.assertEqual(1, data['actions'][0]['calls'])
        self.assertTrue(data['actions'][0]['local'])

    def test_library_group_untouched_by_local_group(self):
        """先入一个库、再收一个局部：库里只能有新入库的那个。"""
        with tempfile.TemporaryDirectory() as tmp:
            session = make_session(workspace=tmp)
            session.group_steps([1, 2], '填账号', into_library=True)
            session.group_steps([2, 3], '登录收尾', into_library=False)
            stored = a.load(tmp)
            self.assertEqual(['填账号'], [x['name'] for x in stored.values()])

    def test_removing_local_action_does_not_touch_library(self):
        with tempfile.TemporaryDirectory() as tmp:
            session = make_session(workspace=tmp)
            session.group_steps([1, 2], '填账号', into_library=True)
            before = library_file(tmp).read_text(encoding='utf-8')
            session.group_steps([2, 3], '收尾', into_library=False)
            local_id = [x['id'] for x in session.actions_snapshot() if x['local']][0]
            session.ungroup_step([s['no'] for s in session._steps
                                  if s.get('action') == local_id][0])
            session.remove_action(local_id)
            self.assertEqual(before, library_file(tmp).read_text(encoding='utf-8'))

    def test_ungroup_restores_sub_steps(self):
        session = make_session()
        session.group_steps([1, 2], '填账号', into_library=False)
        data = session.ungroup_step(1)
        self.assertEqual(4, len(data['steps']))
        self.assertEqual('admin', data['steps'][0]['value'])

    def test_insert_local_call_again(self):
        """局部动作也能在本次录制里再插一次——只是别的录制看不到它。"""
        session = make_session()
        session.group_steps([1, 2], '填账号', into_library=False)
        action_id = session.actions_snapshot()[0]['id']
        data = session.insert_call(action_id)
        self.assertEqual(2, data['actions'][0]['calls'])

    def test_local_actions_only_returns_local(self):
        with tempfile.TemporaryDirectory() as tmp:
            session = make_session(workspace=tmp)
            session.group_steps([1, 2], '填账号', into_library=True)
            session.group_steps([2, 3], '收尾', into_library=False)
            local = session.local_actions()
            self.assertEqual(['收尾'], [x['name'] for x in local])
            self.assertTrue(local[0]['local'])


class PromoteTest(unittest.TestCase):
    def test_promote_writes_library(self):
        with tempfile.TemporaryDirectory() as tmp:
            session = make_session(workspace=tmp)
            session.group_steps([1, 2], '填账号', into_library=False)
            action_id = session.actions_snapshot()[0]['id']
            data = session.promote_action(action_id)
            self.assertFalse(data['actions'][0]['local'])
            stored = a.load(tmp)
            self.assertEqual(['填账号'], [x['name'] for x in stored.values()])

    def test_promote_reports_missing_workspace(self):
        session = make_session()
        session.group_steps([1, 2], '填账号', into_library=False)
        action_id = session.actions_snapshot()[0]['id']
        with self.assertRaises(RecordingError) as ctx:
            session.promote_action(action_id)
        self.assertIn('工作区', str(ctx.exception))

    def test_promote_library_action_is_noop(self):
        with tempfile.TemporaryDirectory() as tmp:
            session = make_session(workspace=tmp)
            session.group_steps([1, 2], '填账号', into_library=True)
            action_id = session.actions_snapshot()[0]['id']
            data = session.promote_action(action_id)
            self.assertFalse(data['actions'][0]['local'])


class RestoreTest(unittest.TestCase):
    def test_restore_local_actions(self):
        """续录：草稿里的局部动作要能灌回来，否则调用全是「动作已删除」。"""
        session = make_session(workspace=None)
        session.group_steps([1, 2], '填账号', into_library=False)
        saved = session.local_actions()
        self.assertEqual(1, len(saved))

        restored = make_session(steps=[])
        restored._restore(LOGIN, None, saved)
        ids = [x['id'] for x in restored.actions_snapshot()]
        self.assertEqual([saved[0]['id']], ids)
        self.assertTrue(restored.actions_snapshot()[0]['local'])

    def test_restore_ignores_broken_entries(self):
        session = make_session(steps=[])
        session._restore([], None, [{'id': 'a1'}, 'nope', {'id': 'a2', 'name': 'x', 'steps': []}])
        self.assertEqual([], session.actions_snapshot())

    def test_restore_does_not_override_library_copy(self):
        """后来被「存入动作库」的，以库为准，别被草稿里的旧名字覆盖。"""
        session = make_session(steps=[])
        session._actions['a1'] = {'id': 'a1', 'name': '库里改过的', 'steps': [{'no': 1, 'type': 'click'}]}
        session._restore([], None, [{'id': 'a1', 'name': '草稿里的', 'local': True,
                                     'steps': [{'no': 1, 'type': 'click'}]}])
        self.assertEqual('库里改过的', session._actions['a1']['name'])


class LibraryPayloadTest(unittest.TestCase):
    def test_save_strips_local_flag(self):
        """就算有人把局部动作传进 save()，写出来也不能带 local。"""
        with tempfile.TemporaryDirectory() as tmp:
            _, action = a.group(LOGIN, [1, 2], '填账号', local=True)
            a.save(tmp, {action['id']: action})
            raw = json.loads(library_file(tmp).read_text(encoding='utf-8'))
            self.assertNotIn('local', raw['actions'][0])


class DigestTest(unittest.TestCase):
    def test_digest_is_human_text(self):
        text = naming.digest(LOGIN)
        self.assertIn('在「用户名」输入 admin', text)
        self.assertIn('点击「登录按钮」', text)

    def test_digest_hides_locators(self):
        step = dict(LOGIN[2], target={'alias': '登录', 'primary': {'desc': 'xpath=//div[99]'}})
        text = naming.digest([step])
        self.assertNotIn('xpath', text)

    def test_digest_covers_common_types(self):
        steps = [{'no': 1, 'type': 'wait', 'value': '结果表'},
                 {'no': 2, 'type': 'upload', 'target': {'alias': '附件'}},
                 {'no': 3, 'type': 'download', 'target': {'alias': '导出'}},
                 {'no': 4, 'type': 'reload'},
                 {'no': 5, 'type': 'call', 'label': '登录'}]
        text = naming.digest(steps)
        self.assertIn('等待「结果表」出现', text)
        self.assertIn('上传文件', text)
        self.assertIn('下载', text)
        self.assertIn('刷新页面', text)
        self.assertIn('调用动作「登录」', text)


class CleanNameTest(unittest.TestCase):
    def test_strips_quotes_and_numbering(self):
        self.assertEqual('查询终端', naming.clean_name('1. 「查询终端」'))
        self.assertEqual('查询终端', naming.clean_name('动作名：查询终端。'))

    def test_rejects_too_short(self):
        self.assertEqual('', naming.clean_name('查'))
        self.assertEqual('', naming.clean_name(''))
        self.assertEqual('', naming.clean_name(None))

    def test_truncates(self):
        self.assertEqual(naming.MAX_NAME, len(naming.clean_name('长' * 80)))


class SuggestTest(unittest.TestCase):
    class FakePool(object):
        def __init__(self, reply):
            self.reply = reply
            self.calls = 0

        def ask(self, system, prompt, timeout=None):
            self.calls += 1
            if isinstance(self.reply, Exception):
                raise self.reply
            return self.reply

    def test_uses_pool_reply(self):
        pool = self.FakePool('{"name": "查询终端", "desc": "输入名称并查询"}')
        out = naming.suggest(LOGIN, pool=pool)
        self.assertEqual('查询终端', out['name'])
        self.assertEqual('输入名称并查询', out['desc'])
        self.assertEqual('pool', out['source'])
        self.assertEqual(1, pool.calls)

    def test_falls_back_when_pool_raises(self):
        pool = self.FakePool(RuntimeError('解析器未就绪'))
        seen = {}

        def fake_shared(prompt, model=None, **kwargs):
            seen['prompt'] = prompt
            return '{"name": "登录流程", "desc": ""}'

        original = naming._shared_text
        naming._shared_text = fake_shared
        try:
            out = naming.suggest(LOGIN, pool=pool)
        finally:
            naming._shared_text = original
        self.assertEqual('登录流程', out['name'])
        self.assertEqual('shared', out['source'])
        self.assertIn('用户名', seen['prompt'])

    def test_rejects_unusable_name(self):
        pool = self.FakePool('{"name": "1.", "desc": ""}')
        with self.assertRaises(naming.NamingError):
            naming.suggest(LOGIN, pool=pool)

    def test_rejects_unparseable_reply(self):
        pool = self.FakePool('我建议叫「登录」')
        with self.assertRaises(Exception):
            naming.suggest(LOGIN, pool=pool)

    def test_empty_steps(self):
        with self.assertRaises(naming.NamingError) as ctx:
            naming.suggest([], pool=self.FakePool('{}'))
        self.assertIn('没有步骤', str(ctx.exception))


if __name__ == '__main__':
    unittest.main()
