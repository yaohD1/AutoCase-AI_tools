# -*- coding: utf-8 -*-
"""定位详情「AI 选取」：只做候选选择，不生成新定位，也不自动触发。

这里覆盖三层：
- locator_ai：提示词裁剪、回复解析、候选校验（单候选短路 / 多匹配序号 / 无效编号）；
- session._ai_locator_context_now：实时命中数、跳过 0 命中和 relation=other 的候选；
- 路由契约放到 test_recording_routes.py 里（需要临时数据库起应用）。
"""
import json
import unittest
from unittest.mock import patch

from app.services.recording import locator_ai
from app.services.recording.session import RecordingError, RecordingSession


def _context(candidates, snapshot=None):
    return {
        'step': {'no': 1, 'type': 'click', 'label': '点击', 'value': ''},
        'target': {
            'alias': '登录按钮',
            'page': None,
            'snapshot': snapshot or {
                'tag': 'button', 'text': '登录', 'role': 'button',
                'css': '#app > div > button', 'class_raw': 'btn btn-primary',
                'x': 10, 'y': 20, '_doc_url': 'http://example.com/secret',
            },
        },
        'framework': 'playwright-ts',
        'page_url': 'http://example.com/login',
        'page_title': '登录',
        'candidates': candidates,
    }


def _candidate(cid, desc, count, kind='role', **extra):
    row = {
        'id': cid, 'kind': kind, 'desc': desc,
        'live_count': count, 'recorded_count': count,
        'relation': 'self', 'volatile': False, 'vendor': False,
        'recorded_nth': None, 'matches': [],
    }
    row.update(extra)
    return row


class ParseReplyTest(unittest.TestCase):
    def test_plain_json(self):
        out = locator_ai.parse_reply('{"id": 2, "nth": 1, "reason": "testid 更稳定"}')
        self.assertEqual(out['id'], 2)

    def test_fenced_json_with_noise(self):
        text = '好的，我选第二条：\n```json\n{"id": "2", "nth": null, "reason": "语义明确"}\n```'
        out = locator_ai.parse_reply(text)
        self.assertEqual(out['id'], '2')

    def test_alias_keys_accepted(self):
        self.assertEqual(locator_ai.parse_reply('{"candidate_id": 1}')['candidate_id'], 1)
        self.assertEqual(locator_ai.parse_reply('{"candidate": 3}')['candidate'], 3)

    def test_non_json_or_missing_id_returns_none(self):
        self.assertIsNone(locator_ai.parse_reply(''))
        self.assertIsNone(locator_ai.parse_reply('我选第二条'))
        self.assertIsNone(locator_ai.parse_reply('{"nth": 1, "reason": "x"}'))


class BuildPromptTest(unittest.TestCase):
    def test_snapshot_is_compacted(self):
        system, prompt = locator_ai.build_prompt(_context([_candidate(1, "getByRole('button')", 1)]))
        self.assertIn('JSON', system)
        data = json.loads(prompt)
        snap = data['target']['snapshot']
        self.assertEqual(snap['tag'], 'button')
        self.assertEqual(snap['text'], '登录')
        # 坐标、文档地址这类和选定位无关的字段不能发给模型
        for key in ('x', 'y', '_doc_url', '_doc_title', '_t'):
            self.assertNotIn(key, snap)
        self.assertEqual(data['candidates'][0]['id'], 1)
        self.assertNotIn('id', data['target'])  # 目标里只有 alias/page/snapshot

    def test_long_text_is_trimmed(self):
        _, prompt = locator_ai.build_prompt(_context(
            [_candidate(1, 'getByText(...)', 1)],
            snapshot={'tag': 'div', 'text': '长' * 500}))
        self.assertLess(len(json.loads(prompt)['target']['snapshot']['text']), 200)


class ChooseTest(unittest.TestCase):
    def test_no_candidates_raises(self):
        with self.assertRaises(locator_ai.LocatorAIError):
            locator_ai.choose(_context([]), lambda s, p: '{}')

    def test_single_unique_candidate_short_circuits_model(self):
        called = []

        def ask(system, prompt):
            called.append(1)
            return '{}'

        out = locator_ai.choose(
            _context([_candidate(1, "getByTestId('login')", 1, kind='testid')]), ask)
        self.assertEqual(called, [])
        self.assertEqual(out['desc'], "getByTestId('login')")
        self.assertIsNone(out['index'])
        self.assertIsNone(out['nth'])
        self.assertIn('直接采用', out['reason'])

    def test_single_multi_candidate_asks_model(self):
        seen = {}

        def ask(system, prompt):
            seen['prompt'] = prompt
            return '{"id": 1, "nth": 2, "reason": "第二个是登录"}'

        out = locator_ai.choose(
            _context([_candidate(1, "getByText('登录')", 3, kind='text',
                                 matches=[{'n': 1, 'text': '登录'}, {'n': 2, 'text': '登录'}])]),
            ask)
        self.assertIn('"live_count": 3', seen['prompt'])
        self.assertEqual(out['index'], 1)
        self.assertEqual(out['nth'], 2)
        self.assertEqual(out['reason'], '第二个是登录')

    def test_chooses_unique_candidate_among_many(self):
        out = locator_ai.choose(_context([
            _candidate(1, "getByText('登录')", 3, kind='text'),
            _candidate(2, "getByTestId('login')", 1, kind='testid'),
        ]), lambda s, p: '{"id": 2, "reason": "testid 唯一"}')
        self.assertEqual(out['id'], 2)
        self.assertEqual(out['desc'], "getByTestId('login')")
        self.assertIsNone(out['index'])
        self.assertIsNone(out['nth'])

    def test_multi_candidate_without_nth_uses_recorded_nth(self):
        out = locator_ai.choose(_context([
            _candidate(1, "getByText('删除')", 4, kind='text', recorded_nth=3),
        ]), lambda s, p: '{"id": 1, "nth": null, "reason": "按录制位置"}')
        self.assertEqual(out['index'], 2)
        self.assertEqual(out['nth'], 3)

    def test_multi_candidate_with_invalid_nth_and_no_recorded_raises(self):
        with self.assertRaises(locator_ai.LocatorAIError) as ctx:
            locator_ai.choose(_context([
                _candidate(1, "getByText('删除')", 4, kind='text'),
            ]), lambda s, p: '{"id": 1, "nth": 9, "reason": "乱给"}')
        self.assertIn('有效序号', str(ctx.exception))

    def test_invalid_candidate_id_raises(self):
        with self.assertRaises(locator_ai.LocatorAIError) as ctx:
            locator_ai.choose(_context([
                _candidate(1, "getByRole('button')", 1),
                _candidate(2, "getByText('登录')", 2, kind='text'),
            ]), lambda s, p: '{"id": 99, "reason": "编的"}')
        self.assertIn('编号无效', str(ctx.exception))

    def test_reply_without_json_raises(self):
        with self.assertRaises(locator_ai.LocatorAIError):
            locator_ai.choose(_context([
                _candidate(1, "getByRole('button')", 1),
                _candidate(2, "getByText('登录')", 2, kind='text'),
            ]), lambda s, p: '我觉得第一条更好')

    def test_reason_is_trimmed_and_defaulted(self):
        out = locator_ai.choose(_context([
            _candidate(1, "getByRole('button')", 1),
            _candidate(2, "getByText('登录')", 2, kind='text'),
        ]), lambda s, p: '{"id": 1}')
        self.assertEqual(out['reason'], 'AI 选择了这条定位')

    def test_string_id_and_float_nth_are_coerced(self):
        out = locator_ai.choose(_context([
            _candidate(1, "getByRole('button')", 1),
            _candidate(2, "getByText('登录')", 2, kind='text'),
        ]), lambda s, p: '{"id": "2", "nth": 2.0, "reason": "第二条"}')
        self.assertEqual(out['id'], 2)
        self.assertEqual(out['index'], 1)


class FakeLocator:
    def __init__(self, count, items=None, error=None):
        self._count = count
        self._items = items or []
        self._error = error
        self.evaluated = 0
        self.pick = 'unset'

    def count(self):
        if self._error:
            raise self._error
        return self._count

    def evaluate_all(self, _js, pick=None):
        self.evaluated += 1
        self.pick = pick
        if pick is None:
            return self._items[:10]
        return [item for i, item in enumerate(self._items) if i in pick]


class FakeFrame:
    url = 'http://192.168.1.10/#/login'

    def title(self):
        return '登录页'


class AiLocatorContextTest(unittest.TestCase):
    def _session(self, target, frame=FakeFrame()):
        session = RecordingSession.__new__(RecordingSession)
        step = {'no': 1, 'type': 'click', 'label': '点击', 'value': '',
                'target': target, '_frame': frame}
        session._find_step = lambda no: step
        session._app_frame = lambda: frame
        session._top_up_candidates = lambda *a, **k: 0
        return session

    def _run(self, target, locators, framework='playwright-ts'):
        session = self._session(target)

        def build(_frame, spec):
            loc = locators.get(spec.get('name') or spec.get('text') or spec.get('css'))
            if loc is None:
                raise RuntimeError('unexpected spec')
            return loc

        with patch('app.services.recording.session.build_locator', side_effect=build):
            return session._ai_locator_context_now(1, framework)

    def _role(self, name='登录'):
        return {
            'kind': 'role', 'desc': "getByRole('button', { name: '%s' })" % name,
            'spec': {'kind': 'role', 'role': 'button', 'name': name},
            'count': 1, 'index': 0, 'relation': 'self',
        }

    def _text(self, text='登录', count=2, relation='self'):
        return {
            'kind': 'text', 'desc': "getByText('%s')" % text,
            'spec': {'kind': 'text', 'text': text},
            'count': count, 'index': 1, 'relation': relation,
        }

    def test_lists_only_live_candidates_with_matches(self):
        target = {
            'alias': '登录按钮',
            'snap': {'tag': 'button', 'text': '登录'},
            'candidates': [self._role(), self._text(), self._text('错误', relation='other')],
        }
        locators = {
            '登录': FakeLocator(1, [{'tag': 'button', 'text': '登录', 'visible': True,
                                     'x': 1, 'y': 2}]),
        }
        # role 和 text 的 spec key 都是 name/text，分别用不同对象区分
        session = self._session(target)
        role_loc = FakeLocator(1, [{'tag': 'button', 'text': '登录', 'visible': True,
                                    'row': None, 'x': 1}])
        text_loc = FakeLocator(2, [{'tag': 'a', 'text': '登录', 'visible': False},
                                   {'tag': 'button', 'text': '登录', 'visible': True}])
        other_loc = FakeLocator(5)

        def build(_frame, spec):
            if spec.get('kind') == 'role':
                return role_loc
            if spec.get('kind') == 'text':
                return other_loc if spec.get('text') == '错误' else text_loc
            raise RuntimeError('unexpected')

        with patch('app.services.recording.session.build_locator', side_effect=build):
            out = session._ai_locator_context_now(1, 'playwright-ts')

        self.assertEqual(out['page_url'], 'http://192.168.1.10/#/login')
        self.assertEqual(out['page_title'], '登录页')
        self.assertEqual(out['step']['label'], '点击')
        self.assertEqual(out['target']['alias'], '登录按钮')
        self.assertEqual(out['target']['snapshot']['tag'], 'button')
        rows = {row['kind']: row for row in out['candidates']}
        self.assertEqual(set(rows), {'role', 'text'})  # relation=other 不给模型
        role_row = rows['role']
        self.assertEqual(role_row['live_count'], 1)
        self.assertEqual(role_row['matches'], [{'n': 1, 'tag': 'button', 'text': '登录',
                                                'visible': True}])
        text_row = rows['text']
        self.assertEqual(text_row['live_count'], 2)
        self.assertEqual(text_row['recorded_nth'], 2)  # index 1 -> 第 2 个
        self.assertEqual([m['n'] for m in text_row['matches']], [1, 2])
        self.assertTrue(text_row['matches'][1]['visible'])
        # 每条候选只数一次、取一次摘要
        self.assertEqual(role_loc.evaluated, 1)
        self.assertEqual(text_loc.evaluated, 1)

    def test_recorded_nth_within_first_four_uses_first_four(self):
        """recorded_nth 本来就在前 4 条里：只取前 4 条，并在对应那条标 recorded。"""
        target = {'alias': '删除', 'candidates': [self._text('删除', count=8)]}
        items = [{'n': i + 1, 'tag': 'button', 'text': '删除',
                  'row': '第%d行 孙七 删除' % (i + 1), 'visible': True} for i in range(8)]
        loc = FakeLocator(8, items)
        session = self._session(target)
        with patch('app.services.recording.session.build_locator', return_value=loc):
            out = session._ai_locator_context_now(1)
        row = out['candidates'][0]
        self.assertEqual(loc.pick, [0, 1, 2, 3])
        self.assertEqual([m['n'] for m in row['matches']], [1, 2, 3, 4])
        self.assertEqual(row['recorded_nth'], 2)  # self._text 的 index 是 1
        self.assertEqual(row['matches'][1].get('recorded'), True)
        self.assertNotIn('recorded', row['matches'][0])

    def test_recorded_match_is_marked_when_beyond_first_four(self):
        target = {'alias': '删除', 'candidates': [{
            'kind': 'text', 'desc': "getByText('删除')",
            'spec': {'kind': 'text', 'text': '删除'},
            'count': 8, 'index': 4, 'relation': 'self',
        }]}
        items = [{'n': i + 1, 'tag': 'button', 'text': '删除',
                  'row': '第%d行' % (i + 1), 'visible': True} for i in range(8)]
        loc = FakeLocator(8, items)
        session = self._session(target)
        with patch('app.services.recording.session.build_locator', return_value=loc):
            out = session._ai_locator_context_now(1)
        row = out['candidates'][0]
        self.assertEqual(loc.pick, [0, 1, 2, 3, 4])
        self.assertEqual(row['recorded_nth'], 5)
        recorded = [m for m in row['matches'] if m.get('recorded')]
        self.assertEqual(len(recorded), 1)
        self.assertEqual(recorded[0]['n'], 5)
        self.assertIn('第5行', recorded[0]['row'])

    def test_unique_candidate_gets_only_one_match(self):
        target = {'alias': '登录按钮', 'candidates': [self._role()]}
        loc = FakeLocator(1, [{'n': 1, 'tag': 'button', 'text': '登录', 'visible': True}])
        session = self._session(target)
        with patch('app.services.recording.session.build_locator', return_value=loc):
            out = session._ai_locator_context_now(1)
        self.assertEqual(loc.pick, [0])
        self.assertEqual(len(out['candidates'][0]['matches']), 1)
        self.assertNotIn('recorded', out['candidates'][0]['matches'][0])

    def test_missing_recorded_nth_falls_back_to_first_ten_matches(self):
        """老候选没有有效 index（-1）：recorded_nth 为 None，退回前 10 条。"""
        target = {'alias': '删除', 'candidates': [{
            'kind': 'text', 'desc': "getByText('删除')",
            'spec': {'kind': 'text', 'text': '删除'},
            'count': 12, 'index': -1, 'relation': 'self',
        }]}
        items = [{'n': i + 1, 'tag': 'button', 'text': '删除', 'row': '第%d行' % (i + 1),
                  'visible': True} for i in range(12)]
        loc = FakeLocator(12, items)
        session = self._session(target)
        with patch('app.services.recording.session.build_locator', return_value=loc):
            out = session._ai_locator_context_now(1)
        row = out['candidates'][0]
        self.assertIsNone(loc.pick)
        self.assertIsNone(row['recorded_nth'])
        self.assertEqual(len(row['matches']), 10)
        self.assertEqual(row['matches'][-1]['n'], 10)

    def test_zero_hit_and_broken_candidates_are_skipped(self):
        target = {'alias': '登录按钮', 'candidates': [
            self._role('零命中'), self._text('坏掉', count=1),
            self._text('可用', count=1),
        ]}
        zero = FakeLocator(0)
        broken = FakeLocator(0, error=RuntimeError('detached'))

        def build(_frame, spec):
            key = spec.get('name') or spec.get('text')
            return {'零命中': zero, '坏掉': broken, '可用': FakeLocator(1, [])}[key]

        session = self._session(target)
        with patch('app.services.recording.session.build_locator', side_effect=build):
            out = session._ai_locator_context_now(1)
        self.assertEqual([row['desc'] for row in out['candidates']], ["getByText('可用')"])

    def test_no_live_candidates_raises(self):
        target = {'alias': '登录按钮', 'candidates': [self._role('零命中')]}
        session = self._session(target)
        with patch('app.services.recording.session.build_locator', return_value=FakeLocator(0)):
            with self.assertRaises(RecordingError) as ctx:
                session._ai_locator_context_now(1)
        self.assertIn('没有命中', str(ctx.exception))

    def test_missing_frame_raises(self):
        target = {'alias': '登录按钮', 'candidates': [self._role()]}
        session = self._session(target, frame=None)
        with self.assertRaises(RecordingError):
            session._ai_locator_context_now(1)

    def test_loose_id_candidate_is_marked_volatile(self):
        """input-v-162 这类自增 id 对规则只是降级，交给模型前必须明说它不稳定。"""
        target = {'alias': '输入框', 'candidates': [{
            'kind': 'rf_id_loose', 'desc': 'rf id:input-v-162',
            'spec': {'args': ['xpath=//*[@id="input-v-162"]']},
            'count': 1, 'index': 0, 'relation': 'self', 'volatile': False,
        }]}
        session = self._session(target)
        with patch('app.services.recording.session.build_locator',
                   return_value=FakeLocator(1, [{'tag': 'input', 'visible': True}])):
            out = session._ai_locator_context_now(1, 'robot-selenium')
        self.assertTrue(out['candidates'][0]['volatile'])

    def test_rf_framework_uses_rf_candidates(self):
        target = {'alias': '终端总数', 'candidates': [{
            'kind': 'rf_xpath', 'desc': "xpath=//span[text()='终端总数']",
            'spec': {'args': ["xpath=//span[text()='终端总数']"]},
            'count': 1, 'index': 0, 'relation': 'self',
        }]}
        loc = FakeLocator(1, [{'tag': 'span', 'text': '终端总数', 'visible': True}])
        session = self._session(target)
        with patch('app.services.recording.session.build_locator', return_value=loc):
            out = session._ai_locator_context_now(1, 'robot-selenium')
        self.assertEqual(out['framework'], 'robot-selenium')
        self.assertEqual(out['candidates'][0]['kind'], 'rf_xpath')
        self.assertEqual(out['candidates'][0]['live_count'], 1)


if __name__ == '__main__':
    unittest.main()
