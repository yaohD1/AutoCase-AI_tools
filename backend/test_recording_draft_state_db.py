# -*- coding: utf-8 -*-
"""未保存检测：真存档 + 真数据库走一遍。

单元测试用的是「手写的存档对象」，能证明归一化规则对；但真正会踩的坑在落库这一段：
`drafts.save()` 会把步骤 json.dumps 后再读回来，`_lean_target` 还会剥掉 shot / matches，
空值变成 None。只要有一处没对齐，就会出现「刚存完又提示没保存」——那比不提示更烦。

这里覆盖的就是这条闭环：存 → 立即查（必须不脏）→ 加一步（必须脏）→ 再存（又干净）。
"""
import os
import tempfile
import types
import unittest
from pathlib import Path

_TMP = tempfile.mkdtemp(prefix='draft-state-')
_SLASH = chr(47)
os.environ['DATABASE_URL'] = 'sqlite:///' + os.path.join(_TMP, 'test.db').replace(chr(92), _SLASH)
os.environ['AUTOMATION_WORKSPACE_ROOT'] = os.path.join(_TMP, 'workspaces')
Path(os.environ['AUTOMATION_WORKSPACE_ROOT'], 'proj').mkdir(parents=True, exist_ok=True)

from app import create_app  # noqa: E402
from app.services.recording import drafts  # noqa: E402
from test_support import reset_database  # noqa: E402

CONFIG = {'title': '终端资产导入导出4610', 'workspace': 'D:/ws', 'framework': 'robot-selenium',
          'target_path': '测试用例层/a.robot', 'model': 'doubao-vision/deepseek', 'python': ''}


def fake_session(steps):
    """够 drafts.save / drafts.state 用的会话替身。"""
    state = types.SimpleNamespace(
        _draft_id=None,
        base_url='https://192.168.123.135/#/',
        workspace='D:/ws',
        framework='robot-selenium',
        _steps=steps,
        ir=lambda: [dict(step) for step in state._steps],
        snapshot=lambda: {'steps': [dict(step) for step in state._steps],
                          'groups': [{'id': 'g1', 'name': '进入页面'}], 'picks': []},
        groups_snapshot=lambda: [{'id': 'g1', 'name': '进入页面'}],
        local_actions=lambda: [],
        teardown_definition=lambda: None,
    )
    return state


STEP_ONE = {'no': 1, 'type': 'goto', 'url': 'https://192.168.123.135/#/',
            'target': {'alias': '首页'}}
STEP_TWO = {'no': 2, 'type': 'click', 'label': '新增',
            'target': {'alias': '新增按钮', 'chosen': {'desc': 'rf xpath://button', 'index': None},
                       'candidates': [{'kind': 'rf_xpath', 'desc': 'rf xpath://button',
                                       'count': 1, 'spec': {'method': 'locator', 'args': ['xpath=//button']}}],
                       'primary': {'kind': 'rf_xpath', 'desc': 'rf xpath://button', 'count': 1},
                       'shot': 'data:image/png;base64,AAAA', 'matches': [1]}}


class SaveThenCheckTest(unittest.TestCase):

    def setUp(self):
        self.app = create_app()
        self.ctx = self.app.app_context()
        self.ctx.push()
        reset_database()

    def tearDown(self):
        self.ctx.pop()

    def test_save_then_state_is_clean(self):
        session = fake_session([STEP_ONE, STEP_TWO])
        drafts.save(session, config=CONFIG)
        info = drafts.state(session, config=CONFIG)
        self.assertTrue(info['has_draft'])
        self.assertFalse(info['dirty'], info['changed'])
        self.assertEqual(info['saved_steps'], 2)
        self.assertTrue(info['digest'])

    def test_add_step_then_save_cleans_again(self):
        session = fake_session([STEP_ONE, STEP_TWO])
        drafts.save(session, config=CONFIG)
        session._steps.append({'no': 3, 'type': 'sleep', 'seconds': 1})
        info = drafts.state(session, config=CONFIG)
        self.assertTrue(info['dirty'])
        self.assertIn('步骤 2 → 3', info['changed'])
        drafts.save(session, config=CONFIG)
        self.assertFalse(drafts.state(session, config=CONFIG)['dirty'])

    def test_revalidation_after_save_stays_clean(self):
        """存档后停止录制会复核定位：count / status / shot 变了也不算用户改动。"""
        session = fake_session([STEP_ONE, STEP_TWO])
        drafts.save(session, config=CONFIG)
        target = session._steps[1]['target']
        target['candidates'] = [{'kind': 'rf_xpath', 'desc': 'rf xpath://button', 'count': 3}]
        target['primary'] = {'kind': 'rf_xpath', 'desc': 'rf xpath://button', 'count': 3}
        target['status'] = 'stale'
        target['page_gone'] = False
        target['shot'] = 'data:image/png;base64,BBBB'
        self.assertFalse(drafts.state(session, config=CONFIG)['dirty'])

    def test_save_records_title_on_session(self):
        """名字记到会话上，别的窗口才拿得到（config 是每个窗口各自一份）。"""
        session = fake_session([STEP_ONE])
        drafts.save(session, config=CONFIG)
        self.assertEqual(session._draft_id is not None, True)
        self.assertEqual(session._draft_title, CONFIG['title'])

    def test_title_change_is_dirty(self):
        session = fake_session([STEP_ONE])
        drafts.save(session, config=CONFIG)
        self.assertTrue(drafts.state(session, config=dict(CONFIG, title='改过的名字'))['dirty'])


if __name__ == '__main__':
    unittest.main()
