# -*- coding: utf-8 -*-
"""调试页面 MCP 桥接、协议和原生工具调用的单测。"""
import json
import os
import shutil
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from flask import Flask

from app.services import debug_mcp_bridge
from app.services import oc_text
from app.services.recording import debug_analysis
from app.services.recording import debug_page_mcp
from app.services.recording import debug_page_tools
from app.services.recording import rundebug


SNAP = {
    'tag': 'div', 'id': 'menu-ops', 'text': '日常运维', 'text_flat': '日常运维',
    'role': 'option', 'role_attr': 'option', 'aria_label': None, 'placeholder': None,
    'testid': None, 'label': None, 'attr_name': None,
    'class_raw': 'v-list-item v-list-group__header', 'css': '#menu-ops',
}


class BridgeTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix='mcp-bridge-'))
        self.addCleanup(lambda: shutil.rmtree(self.root, ignore_errors=True))
        self.bridge = self.root / 'bridge'
        self.debug_dir = self.root / 'run' / 'debug'
        self.debug_dir.mkdir(parents=True)

    def test_context_roundtrip_ttl_and_session_scoped_clear(self):
        data = debug_mcp_bridge.write_context(
            's1', 'r1', self.debug_dir, ttl=60, bridge=self.bridge)
        self.assertEqual('s1', data['session_id'])
        self.assertEqual(str(self.debug_dir.resolve()), data['debug_dir'])
        self.assertEqual('s1', debug_mcp_bridge.read_context(bridge=self.bridge)['session_id'])
        self.assertFalse(debug_mcp_bridge.clear_context('other', bridge=self.bridge))
        self.assertTrue(debug_mcp_bridge.context_path(bridge=self.bridge).is_file())
        self.assertTrue(debug_mcp_bridge.clear_context('s1', bridge=self.bridge))
        self.assertIsNone(debug_mcp_bridge.read_context(bridge=self.bridge))

        debug_mcp_bridge.write_context('s1', 'r1', self.debug_dir, ttl=60, bridge=self.bridge)
        path = debug_mcp_bridge.context_path(bridge=self.bridge)
        raw = json.loads(path.read_text(encoding='utf-8'))
        raw['expires_at'] = time.time() - 1
        path.write_text(json.dumps(raw), encoding='utf-8')
        self.assertIsNone(debug_mcp_bridge.read_context(bridge=self.bridge))

    def test_short_name_and_config_entry(self):
        self.assertEqual('find_elements',
                         debug_mcp_bridge.short_tool_name('autocase-debug-page_find_elements'))
        self.assertEqual('other', debug_mcp_bridge.short_tool_name('other'))
        entry = debug_mcp_bridge.config_entry(self.root)
        self.assertEqual('local', entry['type'])
        self.assertTrue(entry['enabled'])
        self.assertTrue(any('debug_page_mcp.py' in item for item in entry['command']))
        self.assertIn('--bridge-dir', entry['command'])


class McpProtocolTest(unittest.TestCase):
    def test_initialize_list_call_and_errors(self):
        class FakeServer(object):
            def call_tool(self, name, args):
                return {'ok': True, 'name': name, 'args': args}

        server = FakeServer()
        init = debug_page_mcp.handle_message(server, {
            'jsonrpc': '2.0', 'id': 1, 'method': 'initialize',
            'params': {'protocolVersion': '2025-11-25'},
        })
        self.assertEqual('2025-11-25', init['result']['protocolVersion'])
        listed = debug_page_mcp.handle_message(server, {
            'jsonrpc': '2.0', 'id': 2, 'method': 'tools/list',
        })
        self.assertEqual(list(debug_page_tools.TOOL_NAMES),
                         [item['name'] for item in listed['result']['tools']])
        called = debug_page_mcp.handle_message(server, {
            'jsonrpc': '2.0', 'id': 3, 'method': 'tools/call',
            'params': {'name': 'find_elements', 'arguments': {'text': '保存'}},
        })
        payload = json.loads(called['result']['content'][0]['text'])
        self.assertEqual({'ok': True, 'name': 'find_elements', 'args': {'text': '保存'}}, payload)
        self.assertFalse(called['result']['isError'])
        self.assertIsNone(debug_page_mcp.handle_message(server, {
            'jsonrpc': '2.0', 'method': 'notifications/initialized',
        }))
        unknown = debug_page_mcp.handle_message(server, {
            'jsonrpc': '2.0', 'id': 4, 'method': 'wat',
        })
        self.assertEqual(-32601, unknown['error']['code'])


class McpServerDispatchTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix='mcp-server-'))
        self.addCleanup(lambda: shutil.rmtree(self.root, ignore_errors=True))
        self.bridge = self.root / 'bridge'
        self.debug_dir = self.root / 'run' / 'debug'
        self.debug_dir.mkdir(parents=True)
        (self.debug_dir / 'state.json').write_text(
            json.dumps({'status': 'failed'}), encoding='utf-8')
        debug_mcp_bridge.write_context('s1', 'r1', self.debug_dir,
                                       ttl=60, bridge=self.bridge)
        self.server = debug_page_mcp.DebugPageMcpServer(self.bridge)

    def _fake_query(self, action, args=None, locator='', timeout=12):
        if action == 'find':
            return {'ok': True, 'result': {
                'total': 1,
                'items': [{
                    'tag': 'div', 'text': '日常运维', 'role': 'option', 'id': 'menu-ops',
                    'class_raw': 'v-list-item v-list-group__header', 'clickable': True,
                    'visible': True, 'covered': False, 'covered_by': '',
                    'rect': {'x': 0, 'y': 0, 'w': 10, 'h': 10}, 'snap': SNAP,
                }],
                'page': {'url': 'http://x/#/dashboard', 'title': 'X'},
            }}
        if action == 'check':
            return {'ok': True, 'result': {
                'count': 1,
                'matches': [{'tag': 'div', 'text': '日常运维', 'id': 'menu-ops',
                             'role': 'option', 'visible': True, 'enabled': True,
                             'covered': False, 'covered_by': ''}],
                'page': {'url': 'http://x/#/dashboard', 'title': 'X'},
            }}
        return {'ok': False, 'error': 'unknown'}

    def test_dispatch_find_candidates_and_check(self):
        def fake_query(dbg, action, args=None, locator='', timeout=12):
            return self._fake_query(action, args=args, locator=locator, timeout=timeout)

        with mock.patch.object(rundebug.DebugRun, 'ai_query', new=fake_query):
            found = self.server.call_tool('find_elements', {'text': '日常运维'})
            self.assertTrue(found['ok'])
            self.assertEqual('e1', found['items'][0]['ref'])
            cands = self.server.call_tool('get_candidates', {'ref': 'e1'})
            self.assertTrue(cands['ok'])
            self.assertTrue(cands['candidates'])
            checked = self.server.call_tool(
                'check_locator', {'locator': "xpath=//*[@id='menu-ops']"})
            self.assertTrue(checked['ok'])
            self.assertEqual(1, checked['count'])
            cached = self.server._sessions['s1']['tools']
            self.assertEqual([c['tool'] for c in cached.trace()],
                             ['find_elements', 'get_candidates', 'check_locator'])
            self.assertEqual('未知工具', self.server.call_tool('click', {})['error'][:4])

    def test_missing_or_expired_context_returns_tool_error(self):
        debug_mcp_bridge.clear_context('s1', bridge=self.bridge)
        result = self.server.call_tool('find_elements', {'text': '保存'})
        self.assertFalse(result['ok'])
        self.assertIn('已结束或分析会话已失效', result['error'])
        path = debug_mcp_bridge.context_path(bridge=self.bridge)
        path.write_text(json.dumps({
            'session_id': 'old', 'run_id': 'r1',
            'debug_dir': str(self.debug_dir), 'expires_at': time.time() - 1,
        }), encoding='utf-8')
        self.assertFalse(self.server.call_tool('check_locator', {'locator': 'xpath=//x'})['ok'])


class OcTextMcpTest(unittest.TestCase):
    def test_tool_map_only_enables_debug_mcp(self):
        tool_map = oc_text._tool_map_for_mcp(
            {'other': {'status': 'connected'}, debug_mcp_bridge.SERVER_NAME: {'status': 'connected'}},
            debug_mcp_bridge.TOOL_IDS)
        self.assertFalse(tool_map['other*'])
        self.assertTrue(tool_map[debug_mcp_bridge.DISABLE_PATTERN])
        for tool_id in debug_mcp_bridge.TOOL_IDS:
            self.assertTrue(tool_map[tool_id])
        self.assertFalse(tool_map['bash'])

    def test_trace_and_progress_from_tool_parts(self):
        messages = [{'parts': [{
            'type': 'tool', 'tool': 'autocase-debug-page_find_elements', 'callID': 'c1',
            'state': {'status': 'completed', 'input': {'text': '保存'},
                      'output': '{"ok": true}'},
        }]}]
        self.assertEqual([{'tool': 'find_elements', 'args': {'text': '保存'}, 'ok': True}],
                         oc_text._trace_from_messages(messages, debug_mcp_bridge.TOOL_PREFIX))
        progress = []
        running = [{'parts': [{
            'type': 'tool', 'tool': 'autocase-debug-page_find_elements', 'callID': 'c2',
            'state': {'status': 'running', 'input': {'text': '保存'}},
        }]}]
        oc_text._notify_tool_parts(running, debug_mcp_bridge.TOOL_PREFIX,
                                   set(), set(), lambda n, p: progress.append((n, p)))
        oc_text._notify_tool_parts(messages, debug_mcp_bridge.TOOL_PREFIX,
                                   set(), set(), lambda n, p: progress.append((n, p)))
        self.assertEqual([('find_elements', 'started'), ('find_elements', 'completed')], progress)

    def test_post_payload_format_compat(self):
        worker = oc_text.TextWorker({})
        calls = []

        class Reply(object):
            status_code = 200
            text = ''

            def json(self):
                return {'parts': [{'type': 'text', 'text': 'ok'}]}

        def fake_post(url, json=None, timeout=None):
            calls.append(json)
            return Reply()

        ref = {'providerID': 'p', 'id': 'm'}
        parts = [{'type': 'text', 'text': 'hi'}]
        with mock.patch.object(oc_text.requests, 'post', side_effect=fake_post):
            self.assertEqual('ok', worker._post_payload('http://x', 's', ref, 'sys', parts, 10)[1])
            worker._post_payload('http://x', 's', ref, 'sys', parts, 10, tools={'x': True})
        self.assertEqual({'type': 'text'}, calls[0]['format'])
        self.assertNotIn('format', calls[1])

    def test_ask_with_tools_cleans_context_and_reports_trace(self):
        root = Path(tempfile.mkdtemp(prefix='mcp-ask-'))
        self.addCleanup(lambda: shutil.rmtree(root, ignore_errors=True))
        bridge = root / 'bridge'
        debug_dir = root / 'run' / 'debug'
        debug_dir.mkdir(parents=True)
        worker = oc_text.TextWorker({})
        worker._mcp_status = {'other': {'status': 'connected'}}
        messages = [{'parts': [{
            'type': 'tool', 'tool': 'autocase-debug-page_find_elements', 'callID': 'c1',
            'state': {'status': 'completed', 'input': {'text': '保存'},
                      'output': '{"ok": true}'},
        }]}]
        progress = []
        with mock.patch.dict(os.environ, {'AUTOCASE_DEBUG_MCP_BRIDGE': str(bridge)}), \
                mock.patch.object(worker, 'debug_mcp_ready', return_value=True), \
                mock.patch.object(worker, '_ensure_serve', return_value='http://x'), \
                mock.patch.object(worker, 'open_session', return_value=('http://x', 'sid')), \
                mock.patch.object(worker, '_post_payload', return_value=({}, '{"ok": true}')), \
                mock.patch.object(worker, '_fetch_session_messages', return_value=messages), \
                mock.patch.object(worker, 'close_session') as close_session:
            raw, trace = worker.ask_with_tools(
                'p/m', 'sys', 'hi', debug_mcp_bridge.TOOL_IDS,
                {'session_id': 'sess-1', 'run_id': 'r1', 'debug_dir': str(debug_dir), 'ttl': 60},
                on_tool_progress=lambda n, p: progress.append((n, p)))
        self.assertEqual('{"ok": true}', raw)
        self.assertEqual([{'tool': 'find_elements', 'args': {'text': '保存'}, 'ok': True}], trace)
        self.assertIn(('find_elements', 'completed'), progress)
        self.assertFalse(debug_mcp_bridge.context_path(bridge=bridge).exists())
        close_session.assert_called_once_with('http://x', 'sid')

    def test_ask_with_tools_rebuilds_map_after_serve_restart(self):
        root = Path(tempfile.mkdtemp(prefix='mcp-retry-'))
        self.addCleanup(lambda: shutil.rmtree(root, ignore_errors=True))
        bridge = root / 'bridge'
        debug_dir = root / 'run' / 'debug'
        debug_dir.mkdir(parents=True)
        worker = oc_text.TextWorker({})
        worker._mcp_status = {'old': {'status': 'connected'}}
        worker.debug_mcp_ready = mock.Mock(side_effect=[True, True])
        worker._ensure_serve = mock.Mock(return_value='http://old')
        worker._ask_with_tools_session = mock.Mock(side_effect=[
            oc_text.TextError('serve died'), ('{"ok": true}', [])])
        worker._alive = mock.Mock(return_value=False)

        def restart():
            worker._mcp_status = {'new': {'status': 'connected'}}
            return 'http://new'

        worker._start = mock.Mock(side_effect=restart)
        with mock.patch.dict(os.environ, {'AUTOCASE_DEBUG_MCP_BRIDGE': str(bridge)}):
            raw, trace = worker.ask_with_tools(
                'p/m', 'sys', 'hi', debug_mcp_bridge.TOOL_IDS,
                {'session_id': 'sess-2', 'run_id': 'r1', 'debug_dir': str(debug_dir), 'ttl': 60})
        self.assertEqual('{"ok": true}', raw)
        self.assertEqual([], trace)
        self.assertEqual(2, worker._ask_with_tools_session.call_count)
        second_map = worker._ask_with_tools_session.call_args_list[1].args[4]
        self.assertFalse(second_map['new*'])
        self.assertTrue(second_map[debug_mcp_bridge.DISABLE_PATTERN])


class NativeAnalysisTest(unittest.TestCase):
    class _Tools(object):
        available = True
        mcp_enabled = True
        run_id = 'r1'

        def __init__(self, debug_dir):
            self.debug_dir = str(debug_dir)
            self.calls = []
            self.native_trace = None

        def run(self, name, args):
            self.calls.append((name, args))
            return {'ok': True, 'items': [{'ref': 'e1', 'text': '保存'}]}

        def trace(self):
            return list(self.calls)

        def record_native_trace(self, trace):
            self.native_trace = list(trace or [])
            self.calls.extend({'tool': item.get('tool'), 'args': item.get('args'), 'ok': True}
                              for item in (trace or []))

    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix='mcp-analysis-'))
        self.addCleanup(lambda: shutil.rmtree(self.root, ignore_errors=True))
        self.debug_dir = self.root / 'debug'
        self.debug_dir.mkdir(parents=True)
        self.tools = self._Tools(self.debug_dir)
        self.app = Flask(__name__)

    def _worker(self, **kwargs):
        worker = mock.Mock()
        worker.debug_mcp_ready.return_value = True
        worker.ask_with_tools.return_value = (
            '{"error_meaning": "找不到保存按钮", "cause": "按钮改名了", "fixes": []}', [])
        for key, value in kwargs.items():
            setattr(worker, key, value)
        return worker

    def test_native_mcp_path_records_trace_and_context(self):
        worker = self._worker()
        worker.ask_with_tools.return_value = (
            '{"error_meaning": "找不到保存按钮", "cause": "按钮改名了", "fixes": []}',
            [{'tool': 'find_elements', 'args': {'text': '保存'}, 'ok': True}])
        progress = []
        with mock.patch.object(oc_text.TextWorker, 'shared',
                               classmethod(lambda cls, cfg=None: worker)):
            with self.app.app_context():
                reply, vision = debug_analysis._ask(
                    {'error': 'Element not found'}, 'p/m', [], tools=self.tools,
                    on_progress=progress.append)
        self.assertEqual('按钮改名了', reply['cause'])
        self.assertFalse(vision)
        self.assertEqual([{'tool': 'find_elements', 'args': {'text': '保存'}, 'ok': True}],
                         self.tools.native_trace)
        worker.ask_with_tools.assert_called_once()
        call = worker.ask_with_tools.call_args
        self.assertEqual(debug_mcp_bridge.TOOL_IDS, call.kwargs['tool_ids'])
        self.assertEqual(str(self.debug_dir), call.kwargs['context']['debug_dir'])
        self.assertEqual('r1', call.kwargs['context']['run_id'])

    def test_native_mcp_unavailable_falls_back_to_legacy_loop(self):
        worker = self._worker()
        worker.debug_mcp_ready.return_value = False
        worker.ask.return_value = '{"error_meaning": "缺库", "cause": "缺少 cv2", "fixes": []}'
        with mock.patch.object(oc_text.TextWorker, 'shared',
                               classmethod(lambda cls, cfg=None: worker)):
            with self.app.app_context():
                reply, _vision = debug_analysis._ask(
                    {'error': 'ModuleNotFoundError: No module named cv2'}, 'p/m', [], tools=self.tools)
        self.assertEqual('缺少 cv2', reply['cause'])
        worker.ask_with_tools.assert_not_called()
        self.assertEqual(1, worker.ask.call_count)

    def test_native_vision_error_retries_without_images(self):
        worker = self._worker()
        worker.ask_with_tools.side_effect = [
            RuntimeError('当前模型没有开启图片输入'),
            ('{"error_meaning": "x", "cause": "按钮改名了", "fixes": []}',
             [{'tool': 'find_elements', 'args': {'text': '保存'}, 'ok': True}]),
        ]
        with mock.patch.object(oc_text.TextWorker, 'shared',
                               classmethod(lambda cls, cfg=None: worker)):
            with self.app.app_context():
                reply, vision = debug_analysis._ask(
                    {'error': 'Element not found'}, 'p/m', ['a.png'], tools=self.tools)
        self.assertEqual('按钮改名了', reply['cause'])
        self.assertFalse(vision)
        self.assertEqual(2, worker.ask_with_tools.call_count)
        self.assertEqual(['a.png'], worker.ask_with_tools.call_args_list[0].kwargs['images'])
        self.assertIsNone(worker.ask_with_tools.call_args_list[1].kwargs['images'])

    def test_native_vision_timeout_restarts_and_retries_without_images(self):
        worker = self._worker()
        worker.ask_with_tools.side_effect = [
            RuntimeError('模型调用超时或断开：Read timed out.'),
            ('{"error_meaning": "x", "cause": "按钮改名了", "fixes": []}',
             [{'tool': 'find_elements', 'args': {'text': '保存'}, 'ok': True}]),
        ]
        with mock.patch.object(oc_text.TextWorker, 'shared',
                               classmethod(lambda cls, cfg=None: worker)), \
                mock.patch.object(oc_text.TextWorker, 'shutdown') as shutdown:
            with self.app.app_context():
                reply, vision = debug_analysis._ask(
                    {'error': 'Element not found'}, 'p/m', ['a.png'], tools=self.tools)
        self.assertEqual('按钮改名了', reply['cause'])
        self.assertFalse(vision)
        self.assertEqual(1, shutdown.call_count)
        self.assertIsNone(worker.ask_with_tools.call_args_list[1].kwargs['images'])

    def test_native_transport_error_falls_back_to_legacy_loop(self):
        worker = self._worker()
        worker.ask_with_tools.side_effect = oc_text.ToolTransportUnavailable('no mcp')
        worker.ask.return_value = '{"error_meaning": "缺库", "cause": "页面变了", "fixes": []}'
        with mock.patch.object(oc_text.TextWorker, 'shared',
                               classmethod(lambda cls, cfg=None: worker)):
            with self.app.app_context():
                reply, _vision = debug_analysis._ask(
                    {'error': 'ModuleNotFoundError: No module named cv2'}, 'p/m', [], tools=self.tools)
        self.assertEqual('页面变了', reply['cause'])
        self.assertEqual(1, worker.ask.call_count)

    def test_native_skips_tools_on_locator_failure_falls_back(self):
        worker = self._worker()
        worker.ask_with_tools.return_value = (
            '{"error_meaning": "找不到", "cause": "没查页面", "fixes": []}', [])
        worker.ask.side_effect = [
            '{"tool": "find_elements", "args": {"text": "保存"}}',
            '{"error_meaning": "找不到", "cause": "查过了", "fixes": []}',
        ]
        with mock.patch.object(oc_text.TextWorker, 'shared',
                               classmethod(lambda cls, cfg=None: worker)):
            with self.app.app_context():
                reply, _vision = debug_analysis._ask(
                    {'error': 'Element not found'}, 'p/m', [], tools=self.tools)
        self.assertEqual('查过了', reply['cause'])
        self.assertEqual(1, worker.ask_with_tools.call_count)
        self.assertEqual(2, worker.ask.call_count)
        self.assertEqual(1, len(self.tools.calls))


if __name__ == '__main__':
    unittest.main()
