# -*- coding: utf-8 -*-
"""未保存检测：会话 vs 上一次存档，到底算不算「有改动」。

这个功能要解决的是一个真实痛点：录完直接点「停止录制」或「去生成任务书」，
没存下来的步骤就只剩内存里那一份——关窗、重开录都找不回来。

测试盯的不是字符串相等，而是**判对**：
- count / status 是「在页面上数出来的运行值」，换候选、重新拾取都会变，不能算用户改动；
- 存档时 `_lean_target` 会剥掉 shot / matches，读回来是 None，不能算改动；
- 空值（None / '' / []）要归一，否则每存一次都提示「有改动」；
- 真改了步骤、配置、分组、动作、后置，必须判出来。
"""
import types
import unittest
from datetime import datetime

from app.services.recording import drafts

STEPS = [
    {'no': 1, 'type': 'goto', 'url': 'https://x/dashboard'},
    {'no': 2, 'type': 'click', 'label': '新增',
     'target': {'alias': '新增按钮', 'chosen': {'desc': 'rf xpath://button[.="新增"]', 'index': None}}},
]

CONFIG = {'title': '终端资产导入导出4610', 'workspace': 'D:/ws', 'framework': 'robot-selenium',
          'target_path': '测试用例层/a.robot', 'model': 'doubao-vision/deepseek', 'python': ''}


def fake_session(steps=None, groups=None, actions=None, teardown=None, draft_id='d1'):
    steps = STEPS if steps is None else steps
    return types.SimpleNamespace(
        _draft_id=draft_id,
        ir=lambda: steps,
        groups_snapshot=lambda: groups if groups is not None else [{'id': 'g1', 'name': '进入页面'}],
        local_actions=lambda: actions if actions is not None else [],
        teardown_definition=lambda: teardown,
    )


def fake_draft(steps=None, groups=None, actions=None, teardown=None, **config):
    steps = STEPS if steps is None else steps
    values = dict(CONFIG, **config)
    return types.SimpleNamespace(
        id='d1',
        updated_at=datetime(2026, 12, 8, 7, 20),
        steps=lambda: steps,
        groups=lambda: groups if groups is not None else [{'id': 'g1', 'name': '进入页面'}],
        local_actions=lambda: actions if actions is not None else [],
        teardown=lambda: teardown,
        **{key: values.get(key) for key in drafts.CONFIG_KEYS},
    )


def check(session=None, draft=None, config=None):
    return drafts.state(session or fake_session(), config=CONFIG if config is None else config,
                        draft=draft or fake_draft())


class NoDraftTest(unittest.TestCase):

    def test_steps_without_draft_are_dirty(self):
        session = fake_session()
        del session._draft_id          # 没存过档的会话
        info = drafts.state(session, config=CONFIG, draft=None)
        self.assertFalse(info['has_draft'])
        self.assertTrue(info['never_saved'])
        self.assertTrue(info['dirty'])
        self.assertEqual(info['changed'], ['还没存档过'])

    def test_empty_session_is_clean(self):
        session = fake_session(steps=[])
        del session._draft_id
        info = drafts.state(session, config=CONFIG, draft=None)
        self.assertFalse(info['dirty'])
        self.assertFalse(info['never_saved'])


class SameContentTest(unittest.TestCase):

    def test_same_content_is_clean(self):
        info = check()
        self.assertTrue(info['has_draft'])
        self.assertFalse(info['dirty'])
        self.assertEqual(info['changed'], [])
        self.assertEqual(info['saved_steps'], 2)
        self.assertEqual(info['current_steps'], 2)

    def test_revalidation_noise_is_not_a_change(self):
        """停止录制复核定位后 count / status 变了：这不是用户改的，不能提示保存。"""
        revalidated = [
            dict(STEPS[0]),
            {'no': 2, 'type': 'click', 'label': '新增',
             'target': {'alias': '新增按钮',
                        'chosen': {'desc': 'rf xpath://button[.="新增"]', 'index': None},
                        'status': 'stale', 'page_gone': False,
                        'candidates': [{'kind': 'rf_xpath', 'desc': 'x', 'count': 3},
                                       {'kind': 'rf_css', 'desc': 'y', 'count': 1}],
                        'primary': {'kind': 'rf_xpath', 'desc': 'x', 'count': 3},
                        'shot': 'data:image/png;base64,AAAA', 'matches': [1, 2, 3]}},
        ]
        self.assertFalse(check(session=fake_session(steps=revalidated))['dirty'])

    def test_empty_values_are_normalised(self):
        """存档里 python 是 None、会话里是 ''：同一个意思。"""
        session = fake_session()
        draft = fake_draft(python=None)
        self.assertFalse(drafts.state(session, config=CONFIG, draft=draft)['dirty'])

    def test_group_segment_view_is_not_a_change(self):
        """会话侧给的是「连续段视图」（每段带 from/to/count），存档侧只存 id/name/desc。

        形状不同不能被判成「分组名改了」——真实草稿（「下挂设备」83 步那批）刚保存完
        再点停止，弹窗就是这么误报的：用户什么都没改，却被告知分组名改了。
        """
        segments = [{'id': 'g1', 'name': '进入页面', 'desc': '',
                     'from': 1, 'to': 2, 'count': 2}]
        info = check(session=fake_session(groups=segments))
        self.assertFalse(info['dirty'])
        self.assertEqual(info['changed'], [])

    def test_digest_ignores_segment_geometry(self):
        """段号 / 成员数是算出来的：同一份分组，几何不同也必须同一个 digest。"""
        brief = [{'id': 'g1', 'name': '进入页面'}]
        segments = [{'id': 'g1', 'name': '进入页面', 'desc': '',
                     'from': 1, 'to': 2, 'count': 2}]
        self.assertEqual(drafts.fingerprint(STEPS, brief),
                         drafts.fingerprint(STEPS, segments))

    def test_digest_tracks_content_not_revalidation(self):
        """digest 是给前端记「这一版已经点过不保存」用的：内容没变就必须相同。"""
        plain = check()['digest']
        noisy_steps = [dict(STEPS[0]),
                       dict(STEPS[1], target=dict(STEPS[1]['target'], candidates=[{'count': 3}]))]
        self.assertEqual(plain, check(session=fake_session(steps=noisy_steps))['digest'])
        more = STEPS + [{'no': 3, 'type': 'sleep', 'seconds': 1}]
        self.assertNotEqual(plain, check(session=fake_session(steps=more))['digest'])


class ChangedTest(unittest.TestCase):

    def test_added_step(self):
        session = fake_session(steps=STEPS + [{'no': 3, 'type': 'sleep', 'seconds': 1}])
        info = drafts.state(session, config=CONFIG, draft=fake_draft())
        self.assertTrue(info['dirty'])
        self.assertIn('步骤 2 → 3', info['changed'])
        self.assertEqual(info['current_steps'], 3)

    def test_edited_step(self):
        steps = [dict(STEPS[0]), dict(STEPS[1], label='编辑')]
        info = drafts.state(fake_session(steps=steps), config=CONFIG, draft=fake_draft())
        self.assertTrue(info['dirty'])
        self.assertIn('第 2 步有改动', info['changed'])

    def test_changed_chosen_locator(self):
        steps = [dict(STEPS[0]),
                 {'no': 2, 'type': 'click', 'label': '新增',
                  'target': {'alias': '新增按钮',
                             'chosen': {'desc': 'rf xpath://*[@placeholder="新"]', 'index': None}}}]
        self.assertTrue(drafts.state(fake_session(steps=steps), config=CONFIG,
                                     draft=fake_draft())['dirty'])

    def test_config_changes(self):
        for key, label in (('title', '用例名称改了'), ('workspace', '工作区改了'),
                           ('target_path', '目标文件改了'), ('model', '生成模型改了')):
            config = dict(CONFIG, **{key: '改过的值'})
            info = drafts.state(fake_session(), config=config, draft=fake_draft())
            self.assertTrue(info['dirty'], key)
            self.assertIn(label, info['changed'], key)

    def test_groups_actions_teardown(self):
        groups = [{'id': 'g1', 'name': '进页面'}]
        self.assertIn('分组名改了',
                      drafts.state(fake_session(groups=groups), CONFIG, fake_draft())['changed'])
        actions = [{'id': 'a1', 'name': '登录', 'params': [], 'steps': []}]
        self.assertIn('动作定义改了',
                      drafts.state(fake_session(actions=actions), CONFIG, fake_draft())['changed'])
        teardown = {'action': {'name': '清理'}, 'args': {}}
        self.assertIn('后置处理改了',
                      drafts.state(fake_session(teardown=teardown), CONFIG, fake_draft())['changed'])


class FingerprintTest(unittest.TestCase):

    def test_key_order_does_not_matter(self):
        a = drafts.fingerprint([{'type': 'click', 'no': 1}])
        b = drafts.fingerprint([{'no': 1, 'type': 'click'}])
        self.assertEqual(a, b)

    def test_version_is_part_of_the_digest(self):
        # 改归一化规则时升版本号，老存档会被判成「脏」一次——这是有意的：
        # 宁可多提示一次，也不要静默认为「没改」。
        self.assertEqual(drafts.FINGERPRINT_VERSION, 1)


if __name__ == '__main__':
    unittest.main()
