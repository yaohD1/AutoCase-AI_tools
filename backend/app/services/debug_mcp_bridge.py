# -*- coding: utf-8 -*-
"""调试页面 MCP 的共享桥接约定。

OpenCode 的本地 MCP 子进程由 ``TextWorker`` 的常驻 serve 拉起。后端和 MCP 子进程
不共享内存，所以用 ``storage/debug-page-mcp/<pid>/context.json`` 传递本次分析现场：
谁在分析、对应哪个 debug 目录、什么时候过期。每次模型请求开始前写、结束后删，
MCP 工具调用只认当前有效上下文，避免共享 worker 串到别的调试现场。

这里只依赖标准库，``models_config`` 生成运行时配置时可以直接引用。
"""
import json
import os
import sys
import time
from pathlib import Path

SERVER_NAME = 'autocase-debug-page'
TOOL_PREFIX = SERVER_NAME + '_'
TOOL_NAMES = ('find_elements', 'get_candidates', 'check_locator')
TOOL_IDS = tuple(TOOL_PREFIX + name for name in TOOL_NAMES)
DISABLE_PATTERN = SERVER_NAME + '*'
CONTEXT_FILE = 'context.json'
DEFAULT_TTL = 420.0


def _project_root(root=None):
    if root:
        return Path(root).resolve()
    # debug_mcp_bridge.py -> services -> app -> backend -> 项目根
    return Path(__file__).resolve().parents[3]


def bridge_dir(root=None):
    """本次后端进程专用的桥接目录。

    带 pid 是为了同一台机器同时跑两个后端实例时互不覆盖；目录本身由写入上下文时创建。
    测试可以用 AUTOCASE_DEBUG_MCP_BRIDGE 指到临时目录。
    """
    override = str(os.environ.get('AUTOCASE_DEBUG_MCP_BRIDGE') or '').strip()
    if override:
        return Path(override).expanduser().resolve()
    return (_project_root(root) / 'storage' / 'debug-page-mcp' / str(os.getpid())).resolve()


def context_path(root=None, bridge=None):
    base = Path(bridge).resolve() if bridge else bridge_dir(root)
    return base / CONTEXT_FILE


def _atomic_write(path, data):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + '.tmp.%d' % os.getpid())
    tmp.write_text(json.dumps(data, ensure_ascii=False), encoding='utf-8')
    os.replace(str(tmp), str(path))


def _read_raw(path):
    try:
        data = json.loads(Path(path).read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def write_context(session_id, run_id, debug_dir, ttl=DEFAULT_TTL, root=None, bridge=None):
    """写当前分析上下文；返回落盘内容，方便调用方测试/排查。"""
    sid = str(session_id or '').strip()
    if not sid:
        raise ValueError('session_id 不能为空')
    folder = str(Path(debug_dir).resolve()) if debug_dir else ''
    if not folder:
        raise ValueError('debug_dir 不能为空')
    now = time.time()
    payload = {
        'session_id': sid,
        'run_id': str(run_id or ''),
        'debug_dir': folder,
        'created_at': now,
        'expires_at': now + max(1.0, float(ttl or DEFAULT_TTL)),
    }
    _atomic_write(context_path(root=root, bridge=bridge), payload)
    return payload


def read_context(root=None, bridge=None, now=None):
    """读取仍有效的上下文；过期、损坏或缺失都返回 None。"""
    data = _read_raw(context_path(root=root, bridge=bridge))
    if not data:
        return None
    try:
        expires_at = float(data.get('expires_at') or 0)
    except (TypeError, ValueError):
        return None
    current = time.time() if now is None else float(now)
    if expires_at <= current:
        return None
    if not str(data.get('session_id') or '').strip():
        return None
    if not str(data.get('debug_dir') or '').strip():
        return None
    return data


def clear_context(session_id=None, root=None, bridge=None):
    """清理上下文；给了 session_id 时只在文件仍属于该会话时删除。"""
    path = context_path(root=root, bridge=bridge)
    if session_id:
        data = _read_raw(path)
        if data and str(data.get('session_id') or '') != str(session_id):
            return False
    try:
        path.unlink()
        return True
    except OSError:
        return False


def short_tool_name(name):
    """OpenCode 把 MCP 工具暴露成 ``<server>_<tool>``，这里还原成后端工具名。"""
    value = str(name or '').strip()
    if value.startswith(TOOL_PREFIX):
        return value[len(TOOL_PREFIX):]
    return value


def config_entry(root=None):
    """给 OpenCode 运行时配置用的本地 MCP 定义。"""
    script = Path(__file__).resolve().parent / 'recording' / 'debug_page_mcp.py'
    base = _project_root(root)
    return {
        'type': 'local',
        'command': [
            sys.executable or 'python',
            str(script),
            '--bridge-dir',
            str(bridge_dir(root)),
        ],
        'cwd': str(base),
        'environment': {
            'PYTHONIOENCODING': 'utf-8',
            'PYTHONUTF8': '1',
        },
        'enabled': True,
    }
