# -*- coding: utf-8 -*-
"""录制存档导出 / 导入的契约。

这个功能要解决的是一个具体场景：家里录制，公司只跑「生成脚本」。所以测试盯的是
「换了机器之后草稿还能不能自洽」，而不是简单的 json 序列化：

- `call` 步骤引用的动作定义必须跟着文件走（它原本在工作区的 actions.json 里）；
- `workspace` / `python` / `id` 绝不能写进文件（换机器就是错的值）；
- 导入时不认文件里的路径写法，`..` 和绝对路径要把文件写穿到工作区外；
- 反复导入同一份不能把动作库或名字搞乱。
"""
import io
import json
import tempfile
import types
import unittest
import zipfile
from datetime import datetime
from pathlib import Path

from app.services.recording import draft_io


def fake_draft(title='终端资产导入导出4610', steps=None, local_actions=None,
               picks=None, teardown=None, groups=None):
    """够用的假草稿：只要实现模型上那几个读取方法。"""
    steps = steps if steps is not None else [
        {'no': 1, 'type': 'goto', 'url': 'https://x/dashboard'},
        {'no': 2, 'type': 'call', 'action': 'login01', 'args': {}},
        {'no': 3, 'type': 'call', 'action': 'local01', 'args': {}},
        {'no': 4, 'type': 'click', 'target': {'alias': '查询'}},
    ]
    local_actions = local_actions if local_actions is not None else [
        {'id': 'local01', 'name': '收拢的两步', 'desc': '', 'params': [],
         'steps': [{'no': 1, 'type': 'click'}]},
    ]
    return types.SimpleNamespace(
        title=title, base_url='https://192.168.123.135', framework='robot-selenium',
        model='opencode/big-pickle', target_path='测试用例层/终端管理/a.robot',
        created_at=datetime(2026, 12, 3, 10, 0), updated_at=datetime(2026, 12, 7, 6, 48),
        steps=lambda: steps, picks=lambda: picks or [],
        teardown=lambda: teardown, local_actions=lambda: local_actions,
        groups=lambda: groups or [{'id': 'g1', 'name': '进入页面'}])


class ExportTest(unittest.TestCase):

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.ws = Path(self._tmp.name) / 'ws'
        (self.ws / '.autocase').mkdir(parents=True)
        self.write_library([
            {'id': 'login01', 'name': '登录网管', 'desc': '',
             'params': [], 'steps': [{'no': 1, 'type': 'fill'}]},
            {'id': 'unused01', 'name': '没用到的动作', 'desc': '',
             'params': [], 'steps': [{'no': 1, 'type': 'click'}]},
        ])

    def tearDown(self):
        self._tmp.cleanup()

    def write_library(self, items):
        (self.ws / '.autocase' / 'actions.json').write_text(
            json.dumps({'version': 1, 'actions': items}, ensure_ascii=False), 'utf-8')

    def test_collects_only_referenced_library_actions(self):
        payload = draft_io.export_one(fake_draft(), str(self.ws))
        names = [a['name'] for a in payload['actions']]
        # 只带 call 用到的库动作；局部动作草稿自带、没被引用的库动作不搬。
        self.assertEqual(['登录网管'], names)
        self.assertEqual([], payload['warnings'])

    def test_workspace_and_python_never_exported(self):
        payload = draft_io.export_one(fake_draft(), str(self.ws))
        flat = json.dumps(payload, ensure_ascii=False)
        self.assertNotIn('D:\\\\autoproject', flat)
        self.assertNotIn('workspace', payload['draft'])
        self.assertNotIn('python', payload['draft'])
        self.assertNotIn('id', payload['draft'])

    def test_missing_action_becomes_warning(self):
        steps = [{'no': 1, 'type': 'call', 'action': 'gone01', 'args': {}}]
        payload = draft_io.export_one(fake_draft(steps=steps), str(self.ws))
        self.assertEqual([], payload['actions'])
        self.assertTrue(any('gone01' in w for w in payload['warnings']))

    def test_no_workspace_still_exports(self):
        """没绑工作区的草稿也要能导出，只是带不上动作。"""
        payload = draft_io.export_one(fake_draft(), None)
        self.assertEqual([], payload['actions'])
        self.assertEqual('终端资产导入导出4610', payload['draft']['title'])

    def test_bundle_zip_has_manifest_and_unique_names(self):
        blob = draft_io.export_many([
            (fake_draft('同名'), str(self.ws)),
            (fake_draft('同名'), str(self.ws)),
        ])
        with zipfile.ZipFile(io.BytesIO(blob)) as bundle:
            names = bundle.namelist()
            manifest = json.loads(bundle.read('manifest.json').decode('utf-8'))
        self.assertEqual(3, len(names))                  # 两份 json + manifest
        self.assertEqual(2, len(manifest['drafts']))
        self.assertEqual(2, len({n for n in names if n.endswith('.acdraft.json')}))


class ParseTest(unittest.TestCase):

    def setUp(self):
        self.payload = draft_io.export_one(fake_draft(), None)

    def test_roundtrip_keeps_steps(self):
        parsed = draft_io.parse(draft_io.dump(self.payload))
        self.assertEqual(self.payload['draft']['steps'], parsed['draft']['steps'])
        self.assertEqual('测试用例层/终端管理/a.robot', parsed['draft']['target_path'])

    def test_rejects_other_json(self):
        with self.assertRaises(draft_io.DraftIOError):
            draft_io.parse('{"hello": 1}')

    def test_rejects_newer_version(self):
        payload = dict(self.payload, version=99)
        with self.assertRaises(draft_io.DraftIOError) as ctx:
            draft_io.parse(draft_io.dump(payload))
        self.assertIn('更新', str(ctx.exception))

    def test_rejects_empty_steps(self):
        payload = json.loads(draft_io.dump(self.payload))
        payload['draft']['steps'] = []
        with self.assertRaises(draft_io.DraftIOError):
            draft_io.parse(json.dumps(payload, ensure_ascii=False))

    def test_rejects_absolute_target_path(self):
        payload = json.loads(draft_io.dump(self.payload))
        payload['draft']['target_path'] = 'D:\\autoproject\\a.robot'
        with self.assertRaises(draft_io.DraftIOError):
            draft_io.parse(json.dumps(payload, ensure_ascii=False))

    def test_rejects_parent_traversal(self):
        payload = json.loads(draft_io.dump(self.payload))
        payload['draft']['target_path'] = '../../外面.robot'
        with self.assertRaises(draft_io.DraftIOError):
            draft_io.parse(json.dumps(payload, ensure_ascii=False))

    def test_rejects_oversize(self):
        with self.assertRaises(draft_io.DraftIOError) as ctx:
            draft_io.parse('{"kind": "autocase.recording.draft", "pad": "%s"}'
                           % ('x' * (draft_io.MAX_BYTES + 10)))
        self.assertIn('太大', str(ctx.exception))

    def test_backslashes_normalised(self):
        payload = json.loads(draft_io.dump(self.payload))
        payload['draft']['target_path'] = '测试用例层\\终端管理\\a.robot'
        parsed = draft_io.parse(json.dumps(payload, ensure_ascii=False))
        self.assertEqual('测试用例层/终端管理/a.robot', parsed['draft']['target_path'])

    def test_gbk_file_is_readable(self):
        """老机器导出的文件可能是 GBK：读不出来等于文件废了。"""
        text = json.dumps(self.payload, ensure_ascii=False)
        parsed = draft_io.parse(text.encode('gbk'))
        self.assertEqual(self.payload['draft']['title'], parsed['draft']['title'])


class TitleTest(unittest.TestCase):

    def test_no_conflict(self):
        self.assertEqual('新录制', draft_io.next_title('新录制', ['别的']))

    def test_suffixes_on_conflict(self):
        self.assertEqual('新录制 (导入)', draft_io.next_title('新录制', ['新录制']))
        self.assertEqual('新录制 (导入2)',
                         draft_io.next_title('新录制', ['新录制', '新录制 (导入)']))

    def test_long_title_stays_within_limit(self):
        base = '长' * 300
        name = draft_io.next_title(base, [base[:draft_io.MAX_TITLE]])
        self.assertLessEqual(len(name), draft_io.MAX_TITLE)


class MergeActionsTest(unittest.TestCase):

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.ws = Path(self._tmp.name) / 'ws'
        (self.ws / '.autocase').mkdir(parents=True)
        self.library_path = self.ws / '.autocase' / 'actions.json'
        self.library_path.write_text(json.dumps({'version': 1, 'actions': [
            {'id': 'a1', 'name': '登录网管', 'desc': '', 'params': [],
             'steps': [{'no': 1, 'type': 'fill', 'value': '旧'}]},
        ]}, ensure_ascii=False), 'utf-8')

    def tearDown(self):
        self._tmp.cleanup()

    def read_library(self):
        data = json.loads(self.library_path.read_text('utf-8'))
        return {a['id']: a for a in data['actions']}

    def test_adds_new_actions(self):
        report = draft_io.merge_actions(str(self.ws), [
            {'id': 'a2', 'name': '终端管理', 'desc': '', 'params': [],
             'steps': [{'no': 1, 'type': 'click'}]}])
        self.assertEqual(['终端管理'], report['added'])
        self.assertIn('a2', self.read_library())

    def test_same_definition_is_untouched(self):
        lib = self.read_library()
        report = draft_io.merge_actions(str(self.ws), [lib['a1']])
        self.assertEqual(['登录网管'], report['unchanged'])
        self.assertEqual([], report['added'])
        self.assertEqual([], report['replaced'])

    def test_different_definition_wins(self):
        """草稿是在那份定义上录的，必须以存档为准，否则参数对不上。"""
        report = draft_io.merge_actions(str(self.ws), [
            {'id': 'a1', 'name': '登录网管', 'desc': '', 'params': [],
             'steps': [{'no': 1, 'type': 'fill', 'value': '新'}]}])
        self.assertEqual(['登录网管'], report['replaced'])
        self.assertEqual('新', self.read_library()['a1']['steps'][0]['value'])

    def test_requires_workspace(self):
        with self.assertRaises(draft_io.DraftIOError):
            draft_io.merge_actions('', [{'id': 'a1', 'name': 'x', 'steps': [{}]}])


class DraftValuesTest(unittest.TestCase):

    def test_columns_carry_no_machine_paths(self):
        payload = draft_io.parse(draft_io.dump(draft_io.export_one(fake_draft(), None)))
        values = draft_io.draft_values(payload, '标题 (导入)')
        self.assertEqual('标题 (导入)', values['title'])
        self.assertEqual(4, values['step_count'])
        self.assertNotIn('workspace', values)
        self.assertNotIn('python', values)
        self.assertEqual([], json.loads(values['picks_json']))
        self.assertIsNotNone(values['local_actions_json'])

    def test_summary_counts_actions(self):
        payload = draft_io.export_one(fake_draft(), None)
        info = draft_io.summary(payload)
        self.assertEqual(4, info['step_count'])
        # 两个 call：一个指向库动作、一个指向草稿自带的局部动作。
        self.assertEqual(1, info['referenced_action_count'])
        self.assertEqual(1, info['local_action_count'])


if __name__ == '__main__':
    unittest.main()
