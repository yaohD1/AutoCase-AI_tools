# -*- coding: utf-8 -*-
"""AutoCase 调试现场的只读页面查询 MCP server。

由 OpenCode 以本地 stdio MCP 方式拉起。工具实现复用 ``debug_page_tools.PageTools``，
查询仍然走 listener 的 ``ai_query.json / ai_query_result.json`` 文件协议，所以这里
不接触浏览器、不点击、不输入、不跳转。

上下文由 ``debug_mcp_bridge`` 的短生命周期文件提供：后端在发起一次模型请求前写入，
请求结束立即清理；工具调用只认当前有效的 debug 目录。
"""
import argparse
import contextlib
import io
import json
import sys
import threading
import time
from pathlib import Path

# 直接作为脚本启动时 sys.path[0] 是 recording 目录；补上 backend 才能 import app.*
_BACKEND_ROOT = Path(__file__).resolve().parents[3]
if str(_BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(_BACKEND_ROOT))

# 导入 app.services 会触发包的 __init__；把任何意外 stdout 输出收起来，保证 MCP 的
# JSON-RPC 通道干净。真正的错误仍然打到 stderr，由 OpenCode 的 MCP 日志接收。
with contextlib.redirect_stdout(io.StringIO()):
    from app.services import debug_mcp_bridge
    from app.services.recording import debug_page_tools, rundebug


TOOL_SCHEMAS = (
    {
        'name': 'find_elements',
        'description': (
            '在当前调试页面上按可见文字、标签或 ARIA role 查找元素。只读，不点击、'
            '不输入、不跳转。返回精简元素清单，每条带 ref，后续可交给 get_candidates。'
        ),
        'inputSchema': {
            'type': 'object',
            'properties': {
                'text': {'type': 'string', 'description': '元素上可见文字的一部分'},
                'tag': {'type': 'string', 'description': '可选，如 button / input / a'},
                'role': {'type': 'string', 'description': '可选，如 button / option / dialog'},
                'interactive_only': {'type': 'boolean', 'description': '只看可交互元素'},
                'limit': {'type': 'integer', 'minimum': 1, 'maximum': 30,
                          'description': '最多返回多少条，默认 12'},
            },
            'additionalProperties': False,
        },
    },
    {
        'name': 'get_candidates',
        'description': (
            '对 find_elements 返回的某个 ref，按 AutoCase 录制侧的定位规则生成 RF '
            '候选定位，并在当前页面逐条验证命中数、可见性和遮挡。'
        ),
        'inputSchema': {
            'type': 'object',
            'properties': {
                'ref': {'type': 'string', 'description': 'find_elements 返回的 ref，例如 e1'},
            },
            'required': ['ref'],
            'additionalProperties': False,
        },
    },
    {
        'name': 'check_locator',
        'description': (
            '在当前调试页面验证一条 SeleniumLibrary 定位（xpath=... 或 css=...），'
            '返回命中数、可见数量、是否唯一、是否被遮挡以及匹配元素摘要。'
        ),
        'inputSchema': {
            'type': 'object',
            'properties': {
                'locator': {'type': 'string', 'description': 'xpath=... 或 css=...'},
            },
            'required': ['locator'],
            'additionalProperties': False,
        },
    },
)


class DebugPageMcpServer(object):
    """MCP 协议层 + 一次分析会话的 PageTools 缓存。"""

    MAX_SESSIONS = 8
    SESSION_IDLE_SECONDS = 600.0

    def __init__(self, bridge_dir=None):
        self.bridge_dir = str(Path(bridge_dir).resolve()) if bridge_dir else None
        self._lock = threading.Lock()
        self._sessions = {}

    def _read_context(self):
        return debug_mcp_bridge.read_context(bridge=self.bridge_dir)

    def _prune(self, now):
        with self._lock:
            for sid, item in list(self._sessions.items()):
                if (item['expires_at'] <= now or
                        now - item['last_used'] > self.SESSION_IDLE_SECONDS):
                    self._sessions.pop(sid, None)
            while len(self._sessions) > self.MAX_SESSIONS:
                oldest = min(self._sessions, key=lambda key: self._sessions[key]['last_used'])
                self._sessions.pop(oldest, None)

    def _tools_for(self, ctx, now):
        sid = str(ctx.get('session_id') or '')
        raw_dir = str(ctx.get('debug_dir') or '').strip()
        debug_dir = str(Path(raw_dir).resolve()) if raw_dir else ''
        try:
            expires_at = float(ctx.get('expires_at') or 0)
        except (TypeError, ValueError):
            expires_at = now
        if not sid or not debug_dir:
            raise RuntimeError('调试上下文不完整')

        with self._lock:
            existing = self._sessions.get(sid)
            if existing and existing['debug_dir'] == debug_dir:
                existing['last_used'] = now
                existing['expires_at'] = max(existing['expires_at'], expires_at)
                return existing['tools']

        folder = Path(debug_dir)
        if not folder.is_dir():
            raise RuntimeError('调试目录不存在或已清理')
        # DebugRun 的文件协议只需要 dir 与 ai_query() 所需的锁/序号；不需要浏览器对象。
        dbg = rundebug.DebugRun(str(ctx.get('run_id') or ''), None, {}, str(folder.parent))
        dbg.dir = folder
        tools = debug_page_tools.PageTools(str(ctx.get('run_id') or ''), dbg=dbg)
        with self._lock:
            self._sessions[sid] = {
                'tools': tools,
                'debug_dir': debug_dir,
                'last_used': now,
                'expires_at': expires_at,
            }
        return tools

    def call_tool(self, name, args):
        name = debug_mcp_bridge.short_tool_name(str(name or '').strip())
        args = args if isinstance(args, dict) else {}
        if name not in debug_page_tools.TOOL_NAMES:
            return {'ok': False, 'error': '未知工具：%s（可用：%s）'
                    % (name or '（空）', '、'.join(debug_page_tools.TOOL_NAMES))}
        ctx = self._read_context()
        if not ctx:
            return {'ok': False, 'error': '调试现场已结束或分析会话已失效'}
        now = time.time()
        self._prune(now)
        try:
            tools = self._tools_for(ctx, now)
            return tools.run(name, args)
        except Exception as exc:  # noqa: BLE001 - 工具失败必须作为结果交给模型
            return {'ok': False, 'error': '页面查询失败：%s' % str(exc)[:200]}


def _tool_result(result):
    payload = result if isinstance(result, dict) else {'ok': False, 'error': '工具返回格式错误'}
    return {
        'content': [{'type': 'text', 'text': json.dumps(payload, ensure_ascii=False)}],
        'isError': payload.get('ok') is False,
    }


def _protocol_version(params):
    requested = str((params or {}).get('protocolVersion') or '2024-11-05')
    supported = {'2024-11-05', '2025-03-26', '2025-06-18', '2025-11-25'}
    return requested if requested in supported else '2024-11-05'


def handle_message(server, msg):
    """处理一条 JSON-RPC 消息；通知返回 None。"""
    if not isinstance(msg, dict):
        return None
    method = str(msg.get('method') or '')
    mid = msg.get('id')
    params = msg.get('params') if isinstance(msg.get('params'), dict) else {}

    if method == 'initialize':
        return {
            'jsonrpc': '2.0',
            'id': mid,
            'result': {
                'protocolVersion': _protocol_version(params),
                'capabilities': {'tools': {'listChanged': False}},
                'serverInfo': {'name': debug_mcp_bridge.SERVER_NAME, 'version': '1.0.0'},
            },
        }
    if method in ('notifications/initialized', 'notifications/cancelled'):
        return None
    if method == 'ping':
        return {'jsonrpc': '2.0', 'id': mid, 'result': {}}
    if method == 'tools/list':
        return {'jsonrpc': '2.0', 'id': mid, 'result': {'tools': list(TOOL_SCHEMAS)}}
    if method == 'tools/call':
        name = str(params.get('name') or '').strip()
        args = params.get('arguments') if isinstance(params.get('arguments'), dict) else {}
        try:
            result = server.call_tool(name, args)
        except Exception as exc:  # noqa: BLE001
            result = {'ok': False, 'error': '页面查询失败：%s' % str(exc)[:200]}
        return {'jsonrpc': '2.0', 'id': mid, 'result': _tool_result(result)}
    if mid is None:
        return None
    return {
        'jsonrpc': '2.0',
        'id': mid,
        'error': {'code': -32601, 'message': 'Method not found: %s' % method},
    }


def _write(message):
    sys.stdout.write(json.dumps(message, ensure_ascii=False, separators=(',', ':')) + '\n')
    sys.stdout.flush()


def main(argv=None):
    parser = argparse.ArgumentParser(add_help=False)
    parser.add_argument('--bridge-dir', default='')
    args, _ = parser.parse_known_args(argv or sys.argv[1:])

    try:
        sys.stdin.reconfigure(encoding='utf-8', errors='replace')
        sys.stdout.reconfigure(encoding='utf-8', newline='\n')
    except (AttributeError, OSError, ValueError):
        pass

    server = DebugPageMcpServer(args.bridge_dir or None)
    for raw in sys.stdin:
        line = raw.strip()
        if not line:
            continue
        try:
            message = json.loads(line)
        except ValueError as exc:
            _write({'jsonrpc': '2.0', 'id': None,
                    'error': {'code': -32700, 'message': 'Parse error: %s' % exc}})
            continue
        reply = handle_message(server, message)
        if reply is not None:
            _write(reply)
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
