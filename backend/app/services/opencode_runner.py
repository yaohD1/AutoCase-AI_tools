import difflib
import json
import hashlib
import logging
import os
import re
import shutil
import socket
import subprocess
import tempfile
import threading
import time
import zipfile
from collections import deque
from datetime import datetime
from pathlib import Path
from queue import Empty, Full, Queue

import requests


logger = logging.getLogger(__name__)


class WorkspaceBusyError(ValueError):
    pass


class PartialResult(RuntimeError):
    """超时中止时已经拿到的部分输出。

    规划最常见的失败不是「什么都没干」，而是「在推理里把任务书想完了、正文还没开始吐」。
    把这段扔掉等于每次重来，也看不出它离成功有多远。异常里带上就能让上层决定：
    能解析出完整 JSON 就直接用，解析不了至少把「跑了几轮、推理多少字符」报给用户。
    """

    def __init__(self, message, partial=None):
        super().__init__(message)
        self.partial = partial or {}


# 一次性文本调用时关闭的内置工具，避免模型在解析意图时去读写文件、联网或反问用户。
# 必须列全 opencode 的内置工具（/experimental/tool/ids：invalid, question, bash, read, glob,
# grep, edit, write, task, webfetch, todowrite, websearch, skill, apply_patch, submit_plan）：
# 漏掉 question 时，模型会调它「反问用户」，opencode 一直等回答，整次调用就卡到超时。
ASK_NO_TOOLS = {
    'invalid': False, 'question': False, 'bash': False, 'read': False, 'glob': False,
    'grep': False, 'edit': False, 'write': False, 'task': False, 'webfetch': False,
    'todowrite': False, 'websearch': False, 'skill': False, 'apply_patch': False,
    'submit_plan': False, 'list': False,
    # 调试页面查询 MCP 只在 debug_analysis 的原生工具请求里临时打开；其他文本调用
    # 必须显式关掉，否则 OpenCode 会把 MCP 工具默认一起挂给模型。
    'autocase-debug-page*': False,
}


class OpenCodeRunner:
    _locks = {}
    _locks_guard = threading.Lock()
    _active_runs = {}
    _active_runs_guard = threading.Lock()

    def __init__(self, app_config):
        self.app_config = app_config

    @classmethod
    def _register_active_run(cls, generation_id):
        with cls._active_runs_guard:
            return cls._active_runs.setdefault(
                generation_id,
                {'cancel_event': threading.Event(), 'process': None}
            )

    @classmethod
    def register_run(cls, generation_id):
        return cls._register_active_run(generation_id)

    @classmethod
    def _set_active_process(cls, generation_id, process):
        with cls._active_runs_guard:
            record = cls._active_runs.get(generation_id)
            if record:
                record['process'] = process

    @classmethod
    def _unregister_active_run(cls, generation_id):
        with cls._active_runs_guard:
            cls._active_runs.pop(generation_id, None)

    @classmethod
    def request_cancel(cls, generation_id):
        with cls._active_runs_guard:
            record = cls._active_runs.get(generation_id)
            if not record:
                return False
            record['cancel_event'].set()
            return True

    def resolve_workspace(self, workspace_path):
        root = Path(self.app_config['AUTOMATION_WORKSPACE_ROOT']).resolve()
        provided = Path(workspace_path or '').expanduser()
        workspace = (provided if provided.is_absolute() else root / provided).resolve()
        if workspace != root and root not in workspace.parents:
            raise ValueError('workspace_path must stay inside AUTOMATION_WORKSPACE_ROOT')
        if not workspace.exists() or not workspace.is_dir():
            raise ValueError('workspace_path must point to an existing directory')
        return root, workspace

    def validate_workspace(self, workspace):
        package_path = workspace / 'package.json'
        if not package_path.exists():
            raise ValueError('workspace must contain package.json')
        try:
            package = json.loads(package_path.read_text(encoding='utf-8'))
        except (OSError, ValueError):
            raise ValueError('workspace package.json is invalid')
        dependencies = {}
        dependencies.update(package.get('dependencies') or {})
        dependencies.update(package.get('devDependencies') or {})
        if '@playwright/test' not in dependencies:
            raise ValueError('workspace package.json must declare @playwright/test')
        try:
            result = subprocess.run(
                ['git', '-C', str(workspace), 'rev-parse', '--show-toplevel'],
                check=True,
                capture_output=True,
                text=True,
                encoding='utf-8',
                errors='replace',
                timeout=10
            )
            repository_root = Path(result.stdout.strip()).resolve()
            if repository_root != workspace:
                raise ValueError('workspace must be the Git repository root')
        except (subprocess.SubprocessError, OSError):
            raise ValueError('workspace must be a Git repository')

    def resolve_storage_state(self, workspace, storage_state_path):
        if not storage_state_path:
            return None
        state = Path(storage_state_path).expanduser()
        if state.is_absolute():
            resolved = state.resolve()
        else:
            resolved = (workspace / state).resolve()
        if resolved != workspace and workspace not in resolved.parents:
            raise ValueError('auth_state_path must stay inside workspace_path')
        if not resolved.exists() or not resolved.is_file():
            raise ValueError('auth_state_path does not exist')
        return resolved

    def _config_path(self, include_debug_mcp=False):
        # 显式指定优先（测试和自建脚本就是这么用的）。
        configured = self.app_config.get('OPENCODE_CONFIG')
        if configured:
            path = Path(str(configured)).expanduser().resolve()
            if not path.is_file():
                raise ValueError('OpenCode config file was not found')
            return path
        # 默认走「进仓库的 opencode.json + 本地的 opencode.models.json」合并结果。
        # 模型页改完配置后，下一次启动 serve 就会读到新的 provider。
        from app.services import models_config
        return models_config.runtime_config(include_debug_mcp=include_debug_mcp)

    def _cancel_path(self, generation_id):
        root = Path(self.app_config['AUTOMATION_CONTROL_FOLDER']).resolve()
        root.mkdir(parents=True, exist_ok=True)
        return root / f'automation-cancel-{generation_id}'

    @classmethod
    def _workspace_lock(cls, workspace):
        key = str(workspace).lower()
        with cls._locks_guard:
            lock = cls._locks.setdefault(key, threading.Lock())
        if not lock.acquire(blocking=False):
            raise WorkspaceBusyError('another OpenCode generation is already running in this workspace')
        return lock

    @staticmethod
    def _process_exists(pid):
        try:
            os.kill(pid, 0)
            return True
        except (OSError, ValueError, SystemError):
            return False

    @staticmethod
    def _live_backend_parent(pid):
        if os.name == 'nt':
            try:
                script = (
                    f"$p=Get-CimInstance Win32_Process -Filter \"ProcessId = {int(pid)}\"; "
                    f"if ($p) {{ (Get-CimInstance Win32_Process -Filter \"ProcessId = $($p.ParentProcessId)\").CommandLine }}"
                )
                result = subprocess.run(
                    ['powershell', '-NoProfile', '-NonInteractive', '-Command', script],
                    capture_output=True,
                    text=True,
                    encoding='utf-8',
                    errors='replace',
                    timeout=5,
                    check=False
                )
                parent_command = result.stdout.strip().lower().replace('\\', '/')
                return 'backend/run.py' in parent_command or 'backend\\run.py' in result.stdout.lower()
            except (OSError, subprocess.SubprocessError):
                return False
        try:
            proc_dir = Path('/proc') / str(int(pid))
            parent_pid = int((proc_dir / 'stat').read_text(encoding='ascii').split(') ', 1)[1].split()[1])
            command = (Path('/proc') / str(parent_pid) / 'cmdline').read_bytes().replace(b'\0', b' ').decode('utf-8', errors='replace').lower()
            return 'backend/run.py' in command
        except (OSError, ValueError, UnicodeError, IndexError):
            return False

    def _acquire_file_lock(self, workspace):
        lock_path = workspace / '.autocase' / 'generation.lock'
        lock_path.parent.mkdir(parents=True, exist_ok=True)
        for _ in range(2):
            descriptor = None
            try:
                descriptor = os.open(str(lock_path), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
                os.write(descriptor, f'launcher:{os.getpid()}'.encode('ascii'))
                os.close(descriptor)
                descriptor = None
                return lock_path
            except FileExistsError:
                try:
                    raw_owner = lock_path.read_text(encoding='ascii').strip()
                    if raw_owner.startswith('opencode:'):
                        owner = int(raw_owner.split(':', 1)[1])
                    elif raw_owner.startswith('launcher:'):
                        owner = None
                    else:
                        owner = int(raw_owner)
                except (OSError, ValueError):
                    owner = None
                if owner and not self._process_exists(owner):
                    try:
                        lock_path.unlink()
                    except OSError:
                        pass
                    continue
                if owner is None:
                    try:
                        stale = time.time() - lock_path.stat().st_mtime > 300
                    except OSError:
                        stale = False
                    if stale:
                        try:
                            lock_path.unlink()
                        except OSError:
                            pass
                        continue
                raise WorkspaceBusyError('another OpenCode generation is already running in this workspace')
            except OSError:
                if descriptor is not None:
                    try:
                        os.close(descriptor)
                    except OSError:
                        pass
                raise
        raise WorkspaceBusyError('another OpenCode generation is already running in this workspace')

    @staticmethod
    def _release_file_lock(lock_path, expected_owner=None):
        try:
            if expected_owner and lock_path.read_text(encoding='ascii').strip() != expected_owner:
                return
            lock_path.unlink()
        except (OSError, UnicodeError):
            pass

    @staticmethod
    def _terminate_process(process, workspace=None, expected_binary=None):
        if process is None or process.poll() is not None:
            return True
        try:
            # terminate_pid force-kills the whole server tree (shim + real binary + MCP
            # children). Its own liveness probe uses os.kill(pid, 0), which keeps reporting
            # True on Windows while we still hold the child handle, so we do not trust its
            # return value here. process.wait() on the owned handle is authoritative.
            OpenCodeRunner.terminate_pid(process.pid, workspace, expected_binary)
            process.wait(timeout=10)
            return True
        except (OSError, subprocess.SubprocessError):
            return process.poll() is not None

    @staticmethod
    def _lock_owner_matches(workspace, pid):
        # The headless server is launched with cwd=workspace, so on Windows its command line
        # carries no workspace path. The generation lock records the exact owning pid, which
        # lets us tie a bare `opencode serve` process back to this workspace safely.
        try:
            owner = (Path(workspace) / '.autocase' / 'generation.lock').read_text(encoding='ascii').strip()
        except (OSError, UnicodeError, ValueError):
            return False
        return owner == f'opencode:{int(pid)}'

    @staticmethod
    def terminate_pid(pid, expected_workspace=None, expected_binary=None):
        if not pid:
            return True
        if os.name == 'nt':
            try:
                if not OpenCodeRunner._process_exists(pid):
                    return True
                command_line = subprocess.run(
                    [
                        'powershell', '-NoProfile', '-NonInteractive', '-Command',
                        f"(Get-CimInstance Win32_Process -Filter \"ProcessId = {int(pid)}\").CommandLine"
                    ],
                    capture_output=True,
                    text=True,
                    encoding='utf-8',
                    errors='replace',
                    timeout=5,
                    check=False
                ).stdout.strip()
                binary_name = Path(expected_binary or 'opencode').stem.lower()
                if not command_line or binary_name not in command_line.lower():
                    return False
                if expected_workspace:
                    actual_command = command_line.lower().replace('\\', '/')
                    expected_path = str(Path(expected_workspace).resolve()).lower().replace('\\', '/')
                    if expected_path not in actual_command and not OpenCodeRunner._lock_owner_matches(expected_workspace, pid):
                        return False
                result = subprocess.run(
                    ['taskkill', '/F', '/T', '/PID', str(pid)],
                    capture_output=True,
                    text=True,
                    encoding='utf-8',
                    errors='replace',
                    timeout=10,
                    check=False
                )
                if result.returncode != 0:
                    return False
                deadline = time.monotonic() + 5
                while OpenCodeRunner._process_exists(pid) and time.monotonic() < deadline:
                    time.sleep(0.1)
                return not OpenCodeRunner._process_exists(pid)
            except (OSError, subprocess.SubprocessError):
                return False
        else:
            try:
                if not OpenCodeRunner._process_exists(pid):
                    return True
                proc_dir = Path('/proc') / str(int(pid))
                command_line = (proc_dir / 'cmdline').read_bytes().replace(b'\0', b' ').decode('utf-8', errors='replace')
                process_cwd = os.path.realpath(proc_dir / 'cwd')
                binary_name = Path(expected_binary or 'opencode').stem.lower()
                if binary_name not in command_line.lower():
                    return False
                if expected_workspace:
                    expected_path = str(Path(expected_workspace).resolve())
                    if expected_path not in command_line and expected_path != process_cwd:
                        return False
            except (OSError, ProcessLookupError, ValueError, UnicodeError):
                return False
            try:
                os.killpg(pid, 9)
            except ProcessLookupError:
                try:
                    os.kill(pid, 9)
                except OSError:
                    return False
            except OSError:
                return False
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline:
                if not OpenCodeRunner._process_exists(pid):
                    try:
                        os.killpg(pid, 0)
                    except OSError:
                        return True
                time.sleep(0.1)
            return not OpenCodeRunner._process_exists(pid)

    def _command(self, workspace, model=None, prompt='', serve_url=None):
        binary = self.app_config.get('OPENCODE_BIN') or 'opencode'
        command = [
            binary, 'run',
            '--agent', 'playwright-test-orchestrator',
            '--dir', str(workspace),
            '--format', 'json',
            '--print-logs',
            '--auto'
        ]
        if serve_url:
            command.extend(['--attach', serve_url])
        if self.app_config.get('OPENCODE_PURE'):
            command.insert(2, '--pure')
        if model:
            command.extend(['--model', model])
        command.append(prompt)
        return command

    @staticmethod
    def _exit_code_details(return_code):
        if return_code is None:
            return {'decimal': None, 'hex': None, 'name': 'unknown'}
        unsigned = return_code & 0xffffffff
        known = {
            0xC0000409: 'STATUS_STACK_BUFFER_OVERRUN',
            0xC0000005: 'STATUS_ACCESS_VIOLATION',
            0xC0000135: 'STATUS_DLL_NOT_FOUND',
            0xC0000142: 'STATUS_DLL_INIT_FAILED'
        }
        return {
            'decimal': return_code,
            'hex': f'0x{unsigned:08X}',
            'name': known.get(unsigned, 'unknown')
        }

    def _child_environment(self, config_path):
        blocked_markers = ('KEY', 'TOKEN', 'SECRET', 'PASSWORD', 'PASSWD', 'AUTH', 'COOKIE', 'CREDENTIAL', 'DATABASE', 'REDIS', 'SENTRY', 'DSN')
        env = {
            key: value for key, value in os.environ.items()
            if not any(marker in key.upper() for marker in blocked_markers)
        }
        env['OPENCODE_CONFIG'] = str(config_path)
        return env

    def _serve_host(self):
        return self.app_config.get('OPENCODE_SERVE_HOST') or '127.0.0.1'

    @staticmethod
    def _free_port():
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
            probe.bind(('127.0.0.1', 0))
            return probe.getsockname()[1]

    def _serve_command(self, port):
        binary = self.app_config.get('OPENCODE_BIN') or 'opencode'
        command = [binary, 'serve', '--port', str(port), '--hostname', self._serve_host()]
        if self.app_config.get('OPENCODE_PURE'):
            command.insert(2, '--pure')
        return command

    def _start_serve(self, workspace, config_path, port):
        popen_kwargs = {
            'cwd': str(workspace),
            'env': self._child_environment(config_path),
            'stdout': subprocess.DEVNULL,
            'stderr': subprocess.PIPE,
            'text': True,
            'encoding': 'utf-8',
            'errors': 'replace',
            'bufsize': 1,
        }
        command = self._serve_command(port)
        if os.name != 'nt':
            return subprocess.Popen(command, start_new_session=True, **popen_kwargs)
        # On Windows, isolate the server into its own process group and (when the OS
        # permits) break it away from the launcher's Job Object. This guarantees that
        # tearing down the OpenCode process tree with `taskkill /T` can never cascade
        # back into the Flask backend, even when both run inside an IDE-managed job.
        group_flag = getattr(subprocess, 'CREATE_NEW_PROCESS_GROUP', 0x00000200)
        breakaway_flag = getattr(subprocess, 'CREATE_BREAKAWAY_FROM_JOB', 0x01000000)
        for flags in (group_flag | breakaway_flag, group_flag):
            try:
                return subprocess.Popen(command, creationflags=flags, **popen_kwargs)
            except OSError:
                continue
        return subprocess.Popen(command, **popen_kwargs)

    @staticmethod
    def _drain_stderr(stream, sink):
        if not stream:
            return
        try:
            for line in stream:
                if line is None:
                    continue
                line = line.rstrip('\r\n')
                if not line:
                    continue
                try:
                    sink(line)
                except Exception:
                    pass
        except (ValueError, OSError):
            pass
        finally:
            try:
                stream.close()
            except OSError:
                pass

    def _wait_serve_healthy(self, base_url, process, timeout):
        deadline = time.monotonic() + max(5, int(timeout or 60))
        last_error = 'no response'
        while time.monotonic() < deadline:
            if process is not None and process.poll() is not None:
                raise RuntimeError(f'OpenCode server exited early with code {process.returncode}')
            try:
                response = requests.get(f'{base_url}/global/health', timeout=3)
                if response.status_code == 200:
                    try:
                        payload = response.json()
                    except ValueError:
                        payload = {}
                    if not isinstance(payload, dict) or payload.get('healthy', True):
                        return payload if isinstance(payload, dict) else {}
                last_error = f'health endpoint returned {response.status_code}'
            except requests.RequestException as exc:
                last_error = str(exc)
            time.sleep(0.5)
        raise RuntimeError(f'OpenCode server did not become healthy within {timeout} seconds: {last_error}')

    def _consume_sse(self, base_url, stop_event, on_event, reconnect_limit=6):
        attempt = 0
        while not stop_event.is_set() and attempt <= reconnect_limit:
            response = None
            try:
                response = requests.get(f'{base_url}/event', stream=True, timeout=(5, 90))
                if response.status_code != 200:
                    attempt += 1
                    if stop_event.wait(1.0):
                        break
                    continue
                attempt = 0
                # /event 的 Content-Type 是 text/event-stream 且不带 charset，requests 会按
                # RFC 对 text/* 默认使用 Latin-1 解码，导致 UTF-8 中文和 ' 等字符损坏成乱码
                # （如 I'm→Iâm、中文→æä¼é­）。这里强制 UTF-8，保证 AI 输出正确入库。
                response.encoding = 'utf-8'
                data_buffer = []
                for raw_line in response.iter_lines(decode_unicode=True):
                    if stop_event.is_set():
                        break
                    if raw_line is None:
                        continue
                    line = raw_line.rstrip('\r')
                    if line == '':
                        if data_buffer:
                            self._dispatch_sse_payload('\n'.join(data_buffer), on_event)
                            data_buffer = []
                        continue
                    if line.startswith(':'):
                        continue
                    if line.startswith('data:'):
                        data_buffer.append(line[5:].lstrip())
                if data_buffer:
                    self._dispatch_sse_payload('\n'.join(data_buffer), on_event)
                if stop_event.is_set():
                    break
                attempt += 1
                if stop_event.wait(1.0):
                    break
            except requests.RequestException:
                if stop_event.is_set():
                    break
                attempt += 1
                if stop_event.wait(1.0):
                    break
            finally:
                if response is not None:
                    try:
                        response.close()
                    except Exception:
                        pass

    @staticmethod
    def _dispatch_sse_payload(payload, on_event):
        try:
            event = json.loads(payload)
        except (TypeError, ValueError):
            return
        if not isinstance(event, dict):
            return
        try:
            on_event(event)
        except Exception:
            pass

    def _abort_sessions(self, base_url, session_ids):
        for session_id in list(session_ids or []):
            if not session_id:
                continue
            try:
                requests.post(f'{base_url}/session/{session_id}/abort', timeout=3)
            except requests.RequestException:
                pass

    @staticmethod
    def _split_model(model):
        # OpenCode model strings are `providerID/modelID`; the HTTP API needs them split.
        if not model or '/' not in str(model):
            return None
        provider_id, _, model_id = str(model).partition('/')
        provider_id = provider_id.strip()
        model_id = model_id.strip()
        if not provider_id or not model_id:
            return None
        return {'id': model_id, 'providerID': provider_id}

    def _resolve_model(self, model):
        """解析模型，并在派发前确认它真的存在——否则只会白等 60 秒。

        OpenCode 对「不存在的 provider / model」既不报错也不排队：`prompt_async`
        照样返回 204，会话却永远不进 busy，连一条 assistant 消息都不留。我们原先
        只能等到 busy 超时，再甩一句「派发后 60 秒内没有开始处理」——既没说缺什么，
        也没给下一步。实测同一份项目、同一个模型：写对 1.5 秒开始，把 provider 首字母
        从 `4rount-hyper` 写成 `4Rount-hyper` 就永远不开始（库里真实的失败记录就是后者）。

        所以这里先查一遍模型列表：只是大小写不一致就按配置里的写法纠正并继续；
        真不存在就直接抛错，把「缺哪个、最接近的是哪个」说清楚，省掉那 60 秒。
        读不到模型配置时不做校验——不能因为读不到列表就挡住正常生成。
        """
        ref = self._split_model(model)
        if ref is None:
            return None
        try:
            from app.services import models_config
            entries = models_config.flat_models(include_hidden=True)
        except Exception:  # noqa: BLE001 - 读不到配置就跳过校验，保持原行为
            logger.debug('模型校验跳过：读不到模型列表', exc_info=True)
            return ref
        if not entries:
            return ref
        wanted = '%s/%s' % (ref['providerID'], ref['id'])
        known = {}
        for entry in entries:
            name = str(entry.get('id') or '')
            if not name:
                continue
            if name == wanted:
                return ref
            known.setdefault(name.lower(), entry)

        hit = known.get(wanted.lower())
        if hit is not None:
            fixed = '%s/%s' % (hit.get('provider'), hit.get('model'))
            logger.warning('模型名 %s 与配置不一致（大小写），已按 %s 派发', wanted, fixed)
            return {'id': hit['model'], 'providerID': hit['provider']}

        close = difflib.get_close_matches(wanted.lower(), list(known), n=3, cutoff=0.5)
        hint = '、'.join(known[name]['id'] for name in close)
        raise ValueError(
            '模型 %s 不在当前配置里%s。请到设置页重新选一次模型。'
            % (wanted, ('，最接近的是 ' + hint) if hint else '')
        )

    def _auto_reply_permission(self, base_url, event_type, properties):
        # Replaces `run --auto`: any permission the agent config marks as `ask`
        # surfaces here and is approved so the workflow never blocks on a prompt.
        request_id = properties.get('id')
        session_id = properties.get('sessionID') or properties.get('sessionId')
        if not request_id or not base_url:
            return
        try:
            if event_type == 'permission.v2.asked' and session_id:
                requests.post(
                    f'{base_url}/api/session/{session_id}/permission/{request_id}/reply',
                    json={'reply': 'always'}, timeout=5
                )
            else:
                requests.post(
                    f'{base_url}/permission/{request_id}/reply',
                    json={'reply': 'always'}, timeout=5
                )
        except requests.RequestException:
            pass

    def _handle_bus_side_effects(self, event, driver, base_url):
        # Side effects that must run for every server event: auto-approve permissions,
        # track when the orchestrator session starts/finishes, and capture fatal errors.
        if not isinstance(event, dict):
            return
        event_type = str(event.get('type') or '')
        properties = event.get('properties') if isinstance(event.get('properties'), dict) else {}
        if event_type in ('permission.asked', 'permission.v2.asked'):
            self._auto_reply_permission(base_url, event_type, properties)
            return
        session_id = driver.get('sid')
        if not session_id:
            return
        event_session = properties.get('sessionID') or properties.get('sessionId')
        if event_session != session_id:
            return
        if event_type == 'session.status':
            status = properties.get('status') if isinstance(properties.get('status'), dict) else {}
            if status.get('type') == 'busy':
                driver['busy'] = True
        elif event_type in ('message.part.updated', 'message.part.delta', 'message.updated'):
            driver['busy'] = True
        elif event_type == 'session.error':
            driver['fatal'] = self._summarize_error(properties.get('error')) or 'OpenCode 报告会话错误。'
        elif event_type == 'session.idle' and driver['busy']:
            driver['done'].set()

    _STAGE_LABELS = {
        'orchestrator': '总控协调', 'planner': 'Planner 规划', 'generator': 'Generator 生成',
        'test_run': 'Healer 执行测试', 'healer': 'Healer 执行与修复'
    }

    @staticmethod
    def _agent_to_stage(agent):
        # 只认我们自己的三个 agent；explore/general 等内置子 agent 不属于任何阶段，返回 None，
        # 由调用方继承父会话的阶段（否则 explore 会被误标成 planner）。
        value = (agent or '').strip().lower()
        if value.endswith('planner'):
            return 'planner'
        if value.endswith('generator'):
            return 'generator'
        if value.endswith('healer'):
            return 'healer'
        return None

    @staticmethod
    def _info_session(properties):
        info = properties.get('info')
        if isinstance(info, dict):
            return info.get('sessionID') or info.get('sessionId')
        return None

    @staticmethod
    def _summarize_error(error):
        if not error:
            return ''
        if isinstance(error, dict):
            for key in ('message', 'error', 'reason', 'detail', 'data'):
                if error.get(key):
                    return str(error[key])[:1500]
            return json.dumps(error, ensure_ascii=False)[:1500]
        return str(error)[:1500]

    @staticmethod
    def _summarize_tool_input(tool_input):
        if not isinstance(tool_input, dict):
            return ''
        for key in ('url', 'command', 'filePath', 'path', 'pattern', 'description', 'title', 'query', 'subagent_type'):
            value = tool_input.get(key)
            if value:
                return str(value)[:200]
        return ''

    def _stage_for(self, state, session_id):
        if session_id and session_id in state['session_stage']:
            stage = state['session_stage'][session_id]
            state['current_stage'] = stage
            return stage
        return state.get('current_stage') or 'orchestrator'

    def _register_task_session(self, state, tool_state, parent_stage):
        metadata = tool_state.get('metadata') if isinstance(tool_state.get('metadata'), dict) else {}
        child_id = metadata.get('sessionID') or metadata.get('sessionId')
        if not child_id:
            return
        tool_input = tool_state.get('input') if isinstance(tool_state.get('input'), dict) else {}
        agent = tool_input.get('subagent_type') or tool_input.get('subagent') or tool_input.get('agent') or ''
        # 能识别为自己的阶段 agent 才用它的阶段；内置子 agent（explore 等）沿用父会话阶段，
        # 避免 generator 调用 explore 时被误标成 planner。
        stage = self._agent_to_stage(str(agent)) or parent_stage
        state['session_stage'].setdefault(child_id, stage)
        if stage == 'healer':
            state['healer_sessions'].add(child_id)

    def _map_bus_event(self, event, state):
        if not isinstance(event, dict):
            return None
        event_type = str(event.get('type') or '')
        properties = event.get('properties')
        if not isinstance(properties, dict):
            properties = {}

        if event_type in ('server.connected', 'message.part.removed'):
            return None

        if event_type == 'message.part.delta':
            return self._map_delta(properties, state)

        if event_type == 'session.error':
            session_id = properties.get('sessionID') or self._info_session(properties)
            message = self._summarize_error(properties.get('error')) or 'OpenCode 报告会话错误。'
            return self._stage_for(state, session_id), 'error', message

        if event_type == 'session.idle':
            session_id = properties.get('sessionID') or self._info_session(properties)
            stage = self._stage_for(state, session_id)
            label = self._STAGE_LABELS.get(stage, stage)
            # 仅代表该会话本轮 LLM 轮次结束（不等于交付物完成），措辞避免误导为“已成功”。
            return stage, 'diagnostic', f'{label} 本轮结束，等待下一步调度。'

        if event_type in ('permission.asked', 'permission.v2.asked'):
            session_id = properties.get('sessionID') or properties.get('sessionId')
            if event_type == 'permission.v2.asked':
                action = properties.get('action') or 'permission'
                detail = ', '.join(str(item) for item in (properties.get('resources') or []))[:200]
            else:
                action = properties.get('permission') or 'permission'
                detail = ', '.join(str(item) for item in (properties.get('patterns') or []))[:200]
            suffix = f'（{detail}）' if detail else ''
            return self._stage_for(state, session_id), 'diagnostic', f'权限请求：{action}{suffix} — 已自动批准'

        if event_type in ('message.part.updated', 'message.updated'):
            part = properties.get('part')
            if isinstance(part, dict):
                return self._map_part(part, state)
            return None

        return None

    def _map_part(self, part, state):
        if not isinstance(part, dict):
            return None
        session_id = part.get('sessionID') or part.get('sessionId')
        part_type = part.get('type')
        part_id = part.get('id')
        if part_id and part_type:
            part_types = state.setdefault('part_type', {})
            part_types[part_id] = part_type
            if len(part_types) > 2000:
                part_types.clear()
        stage = self._stage_for(state, session_id)

        if len(state['seen']) > 8000:
            state['seen'].clear()

        if part_type == 'tool':
            tool = part.get('tool') or 'tool'
            tool_state = part.get('state') if isinstance(part.get('state'), dict) else {}
            status = tool_state.get('status') or 'unknown'
            if tool == 'task':
                self._register_task_session(state, tool_state, stage)
                stage = self._stage_for(state, session_id)
            if status not in ('running', 'completed', 'error'):
                return None
            key = (part_id, tool, status)
            if key in state['seen']:
                return None
            state['seen'].add(key)
            detail = tool_state.get('title') or self._summarize_tool_input(tool_state.get('input'))
            message = f'{tool} [{status}]' + (f' {detail}' if detail else '')
            if status == 'error':
                output = tool_state.get('output') or tool_state.get('error')
                if output:
                    message = f'{message}\n{str(output)[:1200]}'
                return stage, 'error', message
            return stage, 'tool', message

        if part_type == 'text':
            time_info = part.get('time') if isinstance(part.get('time'), dict) else {}
            completed = time_info.get('end') or time_info.get('completed')
            text = (part.get('text') or '').strip()
            if not text:
                return None
            if not completed:
                return None
            key = (part_id, 'text-final')
            if key in state['seen']:
                return None
            state['seen'].add(key)
            # 只采集 healer 的最终文本作为“失败原因/结论”，不采 _map_delta 的流式碎片。
            if stage == 'healer' and session_id:
                state.setdefault('heal_reasons', {}).setdefault(session_id, []).append(text[:2000])
            return stage, 'text', text[:2000]

        if part_type == 'reasoning':
            time_info = part.get('time') if isinstance(part.get('time'), dict) else {}
            completed = time_info.get('end') or time_info.get('completed')
            text = (part.get('text') or '').strip()
            if not text or not completed:
                return None
            key = (part_id, 'reasoning-final')
            if key in state['seen']:
                return None
            state['seen'].add(key)
            return stage, 'diagnostic', f'[推理] {text[:800]}'

        if part_type in ('step-start', 'step-finish', 'file', 'patch'):
            # patch 是 OpenCode 内部的文件变更快照（大量 .playwright-mcp/page-*.yml 噪声），
            # 真正的文件写入已由 tool(write/edit) 事件和结束时的 git 变更覆盖，无需原样 dump。
            return None

        compact = json.dumps(part, ensure_ascii=False)[:800]
        key = (part_id, part_type, 'raw')
        if key in state['seen']:
            return None
        state['seen'].add(key)
        return stage, 'diagnostic', f'{part_type}: {compact}'

    def _map_delta(self, properties, state):
        # Delta 事件只是同一个 text/reasoning part 的中间片段。
        # 若把定时截取的尾部作为独立日志写入，最终 part 完成时会出现多条半截和重复文本。
        # 保留事件消费流程，但只在 _map_part() 收到完成 part 时持久化完整内容。
        return None

    @staticmethod
    def _git_snapshot(workspace, extra_roots=()):
        listed = subprocess.run(
            ['git', '-C', str(workspace), 'ls-files', '-co', '--exclude-standard', '-z'],
            check=True,
            capture_output=True,
            timeout=20
        ).stdout.decode('utf-8', errors='replace').split('\0')
        status = OpenCodeRunner._git_status(workspace)
        snapshot = {}
        for raw_path in listed:
            if not raw_path:
                continue
            path = raw_path.replace('\\', '/')
            if path == '.autocase/generation.lock':
                continue
            target = (workspace / path).resolve()
            if target.is_file():
                digest = hashlib.sha256(target.read_bytes()).hexdigest()
            else:
                digest = '<missing>'
            snapshot[path] = {'hash': digest, 'status': status.get(path, '')}
        for root_name in extra_roots:
            root = (workspace / root_name).resolve()
            if root != workspace and workspace not in root.parents:
                continue
            if not root.exists() or not root.is_dir():
                continue
            for target in root.rglob('*'):
                if not target.is_file() or target.is_symlink():
                    continue
                relative = target.relative_to(workspace).as_posix()
                if relative in snapshot:
                    continue
                snapshot[relative] = {
                    'hash': hashlib.sha256(target.read_bytes()).hexdigest(),
                    'status': status.get(relative, '??')
                }
        return snapshot

    @staticmethod
    def _changed_files(workspace, before, extra_roots=()):
        after = OpenCodeRunner._git_snapshot(workspace, extra_roots)
        paths = set(before) | set(after)
        changed = []
        for path in sorted(paths):
            normalized = path.replace('\\', '/')
            # opencode serve 启动时会把 agent 定义导出为 .claude/agents、.github/agents 兼容文件，
            # 这是框架运行时产物而非本任务的测试产物；忽略它们，避免误判越界并污染归档/提交。
            if normalized.startswith('.claude/agents/') or normalized.startswith('.github/agents/'):
                continue
            # Playwright MCP 每次操作都会往工作区写 page-*.yml 快照，是运行噪声，不算测试产物。
            if normalized.startswith('.playwright-mcp/'):
                continue
            old = before.get(path, {}).get('hash')
            new = after.get(path, {}).get('hash')
            if old == new:
                continue
            changed.append({
                'path': path,
                'status': after.get(path, {}).get('status') or 'D',
                'sha256': after.get(path, {}).get('hash') if path in after else None,
                'kind': OpenCodeRunner._artifact_kind(path)
            })
        return changed

    @staticmethod
    def _new_files_in(workspace, before, extra_roots, root, suffixes):
        # 阶段衔接：只取本阶段新增（不在 before 快照里）且位于 root 下的文件。
        prefix = Path(root or '').as_posix().rstrip('/') + '/'
        return [
            item['path'] for item in OpenCodeRunner._changed_files(workspace, before, extra_roots)
            if item['path'] not in before
            and item['path'].replace('\\', '/').startswith(prefix)
            and item['path'].endswith(tuple(suffixes))
        ]

    @staticmethod
    def _newest_new_file(workspace, before, extra_roots, root, suffix):
        found = OpenCodeRunner._new_files_in(workspace, before, extra_roots, root, (suffix,))
        if not found:
            return None
        return max(found, key=lambda relative: (workspace / relative).stat().st_mtime)

    @staticmethod
    def _plan_problems(path):
        # 计划必须带 Seed 行和至少一个用例标题，否则不进入 generator。
        text = path.read_text(encoding='utf-8', errors='replace')
        problems = []
        if not re.search(r'^\*\*Seed:\*\*', text, re.M):
            problems.append('缺少 **Seed:** 行')
        if not re.search(r'^#{4}\s', text, re.M):
            problems.append('缺少 #### 用例标题')
        return problems

    @staticmethod
    def _artifact_kind(path):
        normalized = path.replace('\\', '/')
        if '/test-plans/' in f'/{normalized}' or normalized.startswith('test-plans/'):
            return 'plan'
        if normalized.endswith('.spec.ts') or normalized.endswith('.spec.js'):
            return 'script'
        return 'config'

    @classmethod
    def _artifact_index(cls, workspace, specs_path, before, plan_path=None):
        plan_path = plan_path or 'test-plans'
        current = cls._git_snapshot(workspace, (specs_path or 'tests', plan_path))
        specs = Path(specs_path or 'tests').as_posix().rstrip('/') + '/'
        plans = Path(plan_path).as_posix().rstrip('/') + '/'
        artifacts = []
        for path, info in current.items():
            normalized = path.replace('\\', '/')
            if not (normalized.startswith(plans) or normalized.startswith(specs) or normalized.startswith('playwright.config.')):
                continue
            old_hash = before.get(path, {}).get('hash')
            if old_hash == info.get('hash'):
                continue
            artifacts.append({
                'path': normalized,
                'kind': cls._artifact_kind(normalized),
                'status': info.get('status') or '??',
                'sha256': info.get('hash')
            })
        return sorted(artifacts, key=lambda item: item['path'])

    @staticmethod
    def _git_status(workspace):
        result = subprocess.run(
            ['git', '-C', str(workspace), 'status', '--porcelain', '--untracked-files=all'],
            check=True,
            capture_output=True,
            text=True,
            encoding='utf-8',
            errors='replace',
            timeout=20
        )
        current = {}
        for line in result.stdout.splitlines():
            if len(line) < 4:
                continue
            status = line[:2].strip() or '??'
            path = line[3:].strip().replace('\\', '/')
            current[path] = status
        return current

    def _archive(self, workspace, files, generation_id):
        export_folder = Path(self.app_config['EXPORT_FOLDER'])
        export_folder.mkdir(parents=True, exist_ok=True)
        archive_path = export_folder / f'automation_{generation_id}.zip'
        with zipfile.ZipFile(archive_path, 'w', zipfile.ZIP_DEFLATED) as archive:
            for item in files:
                relative = Path(item['path'])
                target = (workspace / relative).resolve()
                if target != workspace and workspace not in target.parents:
                    continue
                if target.is_file():
                    archive.write(target, relative.as_posix())
        return archive_path


    @staticmethod
    def _heal_roots(manifest):
        # healer 只在当前批次目录内产生修复 diff；旧任务继续兼容历史目录。
        roots = []
        manifest = manifest or {}
        for name in (manifest.get('specs_path'), manifest.get('plan_path'), 'scripts', 'tests'):
            normalized = str(name).strip().replace('\\', '/').strip('/')
            if normalized and normalized not in roots:
                roots.append(normalized)
        return tuple(roots)

    @staticmethod
    def _text_snapshot(workspace, roots, max_file_bytes=256 * 1024, max_total_bytes=2 * 1024 * 1024):
        # 抓取 roots 下文本文件内容，用于 healer 修复前后对比；跳过二进制、超大文件与总量上限。
        snapshot = {}
        total = 0
        for root_name in roots:
            root = workspace / root_name
            try:
                root = root.resolve()
            except OSError:
                continue
            if root != workspace and workspace not in root.parents:
                continue
            if not root.exists() or not root.is_dir():
                continue
            for target in root.rglob('*'):
                try:
                    if not target.is_file() or target.is_symlink():
                        continue
                    if target.stat().st_size > max_file_bytes:
                        continue
                    relative = target.relative_to(workspace).as_posix()
                    if relative in snapshot:
                        continue
                    content = target.read_text(encoding='utf-8')
                except (OSError, UnicodeDecodeError, ValueError):
                    continue
                total += len(content)
                if total > max_total_bytes:
                    return snapshot
                snapshot[relative] = content
        return snapshot

    @staticmethod
    def _diff_snapshot(before, after, max_diff_chars=8000):
        changes = []
        for path in sorted(set(before) | set(after)):
            old = before.get(path)
            new = after.get(path)
            if old == new:
                continue
            if old is None:
                status = 'added'
            elif new is None:
                status = 'deleted'
            else:
                status = 'modified'
            diff_lines = difflib.unified_diff(
                (old or '').splitlines(), (new or '').splitlines(),
                fromfile='a/' + path, tofile='b/' + path, lineterm=''
            )
            diff_text = '\n'.join(diff_lines)[:max_diff_chars]
            changes.append({'path': path, 'status': status, 'diff': diff_text})
        return changes

    def _finalize_heal_record(self, state, session_id, workspace, manifest):
        entry = state.get('heal_snapshots', {}).get(session_id)
        if entry is None or session_id in state.get('heal_done', set()):
            return
        state.setdefault('heal_done', set()).add(session_id)
        try:
            after = self._text_snapshot(workspace, self._heal_roots(manifest))
        except Exception:
            after = {}
        changes = self._diff_snapshot(entry.get('before') or {}, after)
        reasons = state.get('heal_reasons', {}).get(session_id) or []
        reason = '\n\n'.join(r for r in reasons if r).strip()[:4000]
        state.setdefault('heal_records', []).append({
            'index': len(state['heal_records']) + 1,
            'reason': reason or '（无文字说明）',
            'changes': changes,
            'started_at': entry.get('started_at'),
            'ended_at': datetime.utcnow().isoformat()
        })

    def _track_heal(self, event, state, workspace, manifest):
        if not isinstance(event, dict):
            return
        roots = self._heal_roots(manifest)
        # 开始：新出现的 healer 会话，抓“修复前”快照（此时 healer 尚未改文件）。
        for session_id in list(state.get('healer_sessions', ())):
            if session_id in state.get('heal_snapshots', {}) or session_id in state.get('heal_done', set()):
                continue
            try:
                before = self._text_snapshot(workspace, roots)
            except Exception:
                before = {}
            state.setdefault('heal_snapshots', {})[session_id] = {
                'before': before, 'started_at': datetime.utcnow().isoformat()
            }
        # 结束：healer 会话 idle → 生成 before/after diff 记录。
        if str(event.get('type') or '') != 'session.idle':
            return
        properties = event.get('properties') if isinstance(event.get('properties'), dict) else {}
        session_id = properties.get('sessionID') or self._info_session(properties)
        if not session_id or session_id not in state.get('heal_snapshots', {}) or session_id in state.get('heal_done', set()):
            return
        self._finalize_heal_record(state, session_id, workspace, manifest)

    @staticmethod
    def _file_scope(files, specs_path, plan_path=None):
        specs = Path(specs_path or 'tests').as_posix().rstrip('/') + '/'
        plans = Path(plan_path or 'test-plans').as_posix().rstrip('/') + '/'
        batch_scope = specs.startswith('autocase/runs/') and plans.startswith('autocase/runs/')
        allowed_root_files = {'package.json', 'package-lock.json', 'pnpm-lock.yaml', 'yarn.lock'}
        violations = []
        for item in files:
            path = item['path'].replace('\\', '/')
            allowed = (
                path.startswith(specs)
                or path.startswith(plans)
                or path.startswith('.autocase/')
                or (not batch_scope and path in allowed_root_files)
                or (not batch_scope and path.startswith('playwright.config.'))
                # opencode serve 自动导出的 agent 兼容文件，属于框架产物，不算越界修改
                or path.startswith('.claude/agents/')
                or path.startswith('.github/agents/')
                or path.startswith('.playwright-mcp/')
            )
            if not allowed:
                violations.append(path)
        return violations

    @staticmethod
    def _overwrite_violations(files, before, overwrite_policy):
        if overwrite_policy != 'reject':
            return []
        return [item['path'] for item in files if item['path'] in before]

    @staticmethod
    def commit_files(workspace, paths, message):
        if not paths:
            raise ValueError('No files to commit')
        result = subprocess.run(
            ['git', '-C', str(workspace), 'status', '--porcelain', '--', *paths],
            check=True,
            capture_output=True,
            text=True,
            encoding='utf-8',
            errors='replace',
            timeout=20
        )
        if not result.stdout.strip():
            raise ValueError('No changes remain for the selected files')
        subprocess.run(
            ['git', '-C', str(workspace), 'add', '--', *paths],
            check=True,
            capture_output=True,
            text=True,
            encoding='utf-8',
            errors='replace',
            timeout=20
        )
        subprocess.run(
            ['git', '-C', str(workspace), 'commit', '--only', '-m', message, '--', *paths],
            check=True,
            capture_output=True,
            text=True,
            encoding='utf-8',
            errors='replace',
            timeout=60
        )
        commit = subprocess.run(
            ['git', '-C', str(workspace), 'rev-parse', 'HEAD'],
            check=True,
            capture_output=True,
            text=True,
            encoding='utf-8',
            errors='replace',
            timeout=20
        )
        return commit.stdout.strip()

    @staticmethod
    def revert_files(workspace, files, specs_path, plan_path=None, commit_hash=None, force=False):
        """撤回本批次 agent 在工作区留下的改动；只处理真实产物（specs/、test-plans/、playwright.config.*）。

        commit_hash 非空（已提交）→ git revert --no-edit 生成反向提交；
        否则（未提交）→ 按当前 git 状态分桶：未跟踪文件删除、已跟踪改动 git checkout HEAD 还原。
        任一待处理文件的当前内容与生成时记录的 sha256 不一致即为 drift；drift 且未 force 时不动手，
        返回 drifted 清单交由上层二次确认。全程只用带 pathspec 的命令，不碰本批之外的文件。
        """
        specs_prefix = Path(specs_path or 'tests').as_posix().rstrip('/') + '/'
        plans_prefix = Path(plan_path or 'test-plans').as_posix().rstrip('/') + '/'

        def _in_scope(p):
            p = p.replace('\\', '/')
            return p.startswith(plans_prefix) or p.startswith(specs_prefix) or p.startswith('playwright.config.')

        recorded = {}
        for item in files or []:
            path = (item.get('path') or '').replace('\\', '/')
            if path and _in_scope(path):
                recorded[path] = item.get('sha256')
        allowed = sorted(recorded)

        def _sha(path):
            target = (workspace / path).resolve()
            if target != workspace and workspace not in target.parents:
                return None
            try:
                return hashlib.sha256(target.read_bytes()).hexdigest() if target.is_file() else None
            except OSError:
                return None

        def _git(args, timeout=60, check=False):
            return subprocess.run(['git', '-C', str(workspace), *args], check=check,
                                  capture_output=True, text=True, encoding='utf-8', errors='replace', timeout=timeout)

        # ---- 已提交：对本批 commit 生成反向提交 ----
        if commit_hash:
            dirty = OpenCodeRunner._git_status(workspace)
            drifted = [p for p in allowed if p in dirty]
            if drifted and not force:
                return {'mode': 'revert', 'deleted': [], 'restored': [], 'skipped': [], 'failed': [],
                        'drifted': drifted, 'preview': {'restore': drifted}, 'revert_commit': None}
            if drifted:
                _git(['checkout', 'HEAD', '--', *drifted], timeout=30)
            result = _git(['revert', '--no-edit', commit_hash])
            if result.returncode != 0:
                _git(['revert', '--abort'], timeout=30)
                raise RuntimeError((result.stderr or result.stdout or 'git revert 失败').strip()[:500])
            head = _git(['rev-parse', 'HEAD'], timeout=20, check=True)
            return {'mode': 'revert', 'deleted': [], 'restored': allowed, 'skipped': [], 'failed': [],
                    'drifted': drifted, 'revert_commit': head.stdout.strip()}

        # ---- 未提交：按当前状态分桶还原/删除 ----
        if not allowed:
            return {'mode': 'working_tree', 'deleted': [], 'restored': [], 'skipped': [], 'failed': [],
                    'drifted': [], 'revert_commit': None}
        current = OpenCodeRunner._git_status(workspace)
        to_delete, to_restore, skipped, drifted = [], [], [], []
        for path in allowed:
            status = current.get(path)
            if status in ('??', 'A'):
                if _sha(path) is None:
                    skipped.append(path)
                    continue
                if recorded.get(path) and _sha(path) != recorded[path]:
                    drifted.append(path)
                to_delete.append(path)
            elif status:
                if recorded.get(path) and _sha(path) not in (None, recorded[path]):
                    drifted.append(path)
                to_restore.append(path)
            else:
                skipped.append(path)
        if drifted and not force:
            return {'mode': 'working_tree', 'deleted': [], 'restored': [], 'skipped': skipped, 'failed': [],
                    'drifted': drifted, 'preview': {'delete': to_delete, 'restore': to_restore}, 'revert_commit': None}
        restored, deleted, failed = [], [], []
        if to_restore:
            res = _git(['checkout', 'HEAD', '--', *to_restore])
            if res.returncode == 0:
                restored = list(to_restore)
            else:
                for path in to_restore:
                    if _git(['checkout', 'HEAD', '--', path], timeout=30).returncode == 0:
                        restored.append(path)
                    else:
                        failed.append(path)
        if to_delete:
            _git(['rm', '--cached', '--ignore-unmatch', '-q', '--', *to_delete], timeout=30)
            for path in to_delete:
                target = (workspace / path).resolve()
                if target != workspace and workspace not in target.parents:
                    continue
                try:
                    if target.is_file():
                        target.unlink()
                        deleted.append(path)
                except OSError:
                    failed.append(path)
        return {'mode': 'working_tree', 'deleted': deleted, 'restored': restored, 'skipped': skipped,
                'failed': failed, 'drifted': drifted, 'revert_commit': None}

    def ask_text(self, model, system, text, timeout=120):
        """一次性、无工具的文本调用：临时 serve、一个会话、同步取回回复后立即结束。

        用于意图解析这类不需要读写文件的短任务。工作目录是临时目录，不加载项目 agent，
        但沿用项目的 OpenCode 配置，模型与 provider 的解析方式和正式运行一致。
        """
        model_ref = self._resolve_model(model)
        if model_ref is None:
            raise ValueError('模型格式应为 providerID/modelID')
        config_path = self._config_path()
        port = self._free_port()
        base_url = f'http://{self._serve_host()}:{port}'
        workdir = tempfile.mkdtemp(prefix='autocase-ask-')
        process = None
        try:
            process = self._start_serve(Path(workdir), config_path, port)
            self._wait_serve_healthy(base_url, process, 60)
            created = requests.post(f'{base_url}/session', json={'title': 'AutoCase ask'}, timeout=30)
            if created.status_code not in (200, 201):
                raise RuntimeError(f'OpenCode 会话创建失败（{created.status_code}）')
            session_id = (created.json() or {}).get('id')
            if not session_id:
                raise RuntimeError('OpenCode 没有返回会话 id')
            body = {
                'parts': [{'type': 'text', 'text': text}],
                'system': system,
                'tools': dict(ASK_NO_TOOLS),
                'format': {'type': 'text'},
                'model': {'providerID': model_ref['providerID'], 'modelID': model_ref['id']},
            }
            reply = requests.post(f'{base_url}/session/{session_id}/message', json=body, timeout=timeout)
            if reply.status_code != 200:
                raise RuntimeError(f'OpenCode 调用失败（{reply.status_code}）：{reply.text[:300]}')
            payload = reply.json() or {}
            error = (payload.get('info') or {}).get('error')
            if error:
                raise RuntimeError(f'OpenCode 返回错误：{str(error)[:300]}')
            return ''.join(
                part.get('text', '') for part in payload.get('parts', []) if part.get('type') == 'text'
            ).strip()
        except requests.RequestException as exc:
            raise RuntimeError(f'OpenCode 请求失败：{exc}')
        finally:
            self._terminate_process(process)
            shutil.rmtree(workdir, ignore_errors=True)

    # 宽写权限下仍然要挡的三类路径（规则是「最后命中者生效」，所以都排在 '*' 后面）：
    # - `.git/`：能写 hooks 就等于能执行任意命令，比 bash 权限还绕过一层；
    # - `.opencode/`：里面是插件和 agent 定义，改了等于改自己的权限规则；
    # - `node_modules/`：不是源码，写进去只会把依赖树搞坏。
    WRITE_EXCLUDE = ('.git', '.git/**', '.opencode/**', 'node_modules/**')

    def _emit_config(self, writable, workspace, scope='workspace'):
        """给 recording-emitter 生成一份临时配置。

        两种范围：
        - `workspace`（默认）：可写整个工作区，只排除 WRITE_EXCLUDE。这样一次生成可以
          顺带写辅助文件（helper / fixture），不必为了「只准写一个文件」的硬约束重启一个
          serve——越界改动由 guard 列出来，用户可以在界面上手动还原。
        - `file`：只允许 writable 这一个文件。规划期会话不可复用时的保底路径。

        细节（都是实测出来的）：
        - 写权限匹配的是**相对工作区路径**：opencode 调用的是
          `ask({permission:"edit", patterns:[path.relative(worktree, filepath)]})`。
          file 模式的白名单必须写相对路径本身；只写 `**/x.spec.ts` 会变成
          「只允许这个文件名」，模型能把它写进任意目录。工作区不是 git 仓库根时，
          算出来的相对路径会带上临时目录名，一条都命中不了——真实流程由
          `validate_workspace()` 强制 git 仓库根，所以只在自建脚本里踩得到。
        - 临时配置必须和原配置放在**同一目录**：配置里的 `{file:.opencode/prompts/...}`
          是按配置文件所在目录解析的，挪到别处会让 agent 的提示词全部加载失败。
        - `edit` 权限覆盖 edit / write / apply_patch 三种写文件途径（1.18.31 上模型
          实际调用的是 `apply_patch`），所以 `write` 再写一遍是冗余保险。
        - `bash` 必须 deny：`echo > file` 直接绕过 edit 权限。实测放行
          `npx playwright test*` 也不划算——模型看输出必然加 `2>&1 | tail`，管道会被
          整条拒掉，每拒一次浪费一轮；而验收本来就在后端跑。
        - `task` 也要 deny：子 agent 有自己的一套权限，等于开后门。
        """
        base_path = self._config_path()
        if scope == 'file' and not writable:
            return base_path, lambda: None
        try:
            data = json.loads(base_path.read_text(encoding='utf-8'))
        except (OSError, ValueError) as exc:
            raise RuntimeError(f'读取 OpenCode 配置失败：{exc}')
        agent = (data.get('agent') or {}).get('recording-emitter')
        if not isinstance(agent, dict):
            raise RuntimeError('OpenCode 配置里缺少 recording-emitter agent，无法限定写权限')

        if scope == 'file':
            rel = str(writable).replace('\\', '/')
            absolute = Path(workspace).resolve() / rel
            rule = {'*': 'deny'}
            for pattern in (rel, './' + rel, absolute.as_posix()):
                rule.setdefault(pattern, 'allow')
            native = str(absolute)
            if native != absolute.as_posix():
                rule.setdefault(native, 'allow')
            edit_rule = write_rule = rule
        else:
            edit_rule = {'*': 'allow'}
            for pattern in self.WRITE_EXCLUDE:
                edit_rule[pattern] = 'deny'
            write_rule = dict(edit_rule)

        agent['permission'] = {
            'edit': dict(edit_rule),
            'write': dict(write_rule),
            'bash': {'*': 'deny'},
            'task': 'deny',
        }
        handle, name = tempfile.mkstemp(prefix=base_path.stem + '.emit-', suffix='.json',
                                        dir=str(base_path.parent))
        os.close(handle)
        path = Path(name)
        try:
            path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding='utf-8')
        except OSError as exc:
            path.unlink(missing_ok=True)
            raise RuntimeError(f'写入临时 OpenCode 配置失败：{exc}')

        def drop():
            try:
                path.unlink(missing_ok=True)
            except OSError:
                pass

        return path, drop

    def emit_planning(self, workspace, model, prompt, timeout=420):
        """规划阶段：只读 agent 扫一遍项目，产出一份任务书（JSON 文本）。

        writable 传 None 表示不改写权限配置，直接用项目里 recording-planner 的定义——
        那个 agent 的 permission 已经是 edit/write 全 deny，读得到项目、写不了任何文件。
        规划失败不该让整次生成失败，调用方负责降级（见 emit._plan）。

        超时给 420 秒而不是 240：实测 10 步录制最省的路径也要「读 1 个用例 + 写 1500 token
        JSON」约 90 秒，多数成功案例在 80-190 秒之间，240 秒卡在分布中间，等于每次都在赌。
        """
        return self.emit_recording(
            workspace, model, prompt, timeout=timeout, writable=None,
            agent='recording-planner', title='AutoCase recording plan',
        )

    def emit_profile(self, workspace, model, prompt, timeout=300):
        """项目画像：只读 agent 扫一遍项目，产出一份「这个项目怎么写测试」的 JSON。

        与规划的区别是它不带任何录制步骤、也不产出任务书，只描述项目本身，
        所以结果可以存库、跨多次录制复用（见 services/recording/memory.py）。
        """
        return self.emit_recording(
            workspace, model, prompt, timeout=timeout, writable=None,
            agent='recording-profiler', title='AutoCase project profile',
        )

    def emit_recording(self, workspace, model, prompt, timeout=600, writable=None,
                       agent='recording-emitter', title='AutoCase recording emit'):
        """录制生成专用：在目标工作区内运行指定 agent，等它结束后返回最后的文本回复。

        与 run() 不同，这里只有一个 agent、一个会话，不写 manifest，也不做 heal 记录。
        serve 的工作目录就是目标工作区，agent 能读到项目里已有的文件与库。
        writable 给出时，agent 只被允许写这一个文件，其余写入由 opencode 直接拒绝。
        agent 默认是写脚本的 recording-emitter；规划阶段传 recording-planner，
        那个 agent 自己的 permission 就是全 deny，所以 writable 传 None 也不会放权。
        """
        model_ref = self._resolve_model(model)
        if model_ref is None:
            raise ValueError('模型格式应为 providerID/modelID')
        config_path, drop_config = self._emit_config(writable, workspace)
        port = self._free_port()
        base_url = f'http://{self._serve_host()}:{port}'
        process = None
        session_id = None
        try:
            process = self._start_serve(Path(workspace), config_path, port)
            self._wait_serve_healthy(base_url, process, 60)
            created = requests.post(
                f'{base_url}/session',
                json={'title': title, 'agent': agent, 'model': model_ref},
                timeout=30,
            )
            if created.status_code not in (200, 201):
                raise RuntimeError(f'OpenCode 会话创建失败（{created.status_code}）')
            session_id = (created.json() or {}).get('id')
            if not session_id:
                raise RuntimeError('OpenCode 没有返回会话 id')
            body = {
                'parts': [{'type': 'text', 'text': prompt}],
                'agent': agent,
                'model': {'providerID': model_ref['providerID'], 'modelID': model_ref['id']},
            }
            sent = requests.post(f'{base_url}/session/{session_id}/prompt_async', json=body, timeout=60)
            if sent.status_code not in (200, 202, 204):
                raise RuntimeError(f'OpenCode 派发失败（{sent.status_code}）：{sent.text[:300]}')
            deadline = time.monotonic() + timeout
            # prompt_async 是异步派发：刚派发时状态可能还没变成 busy，不能把"没有 busy"当成"已结束"。
            # 先等它进入 busy（与 run() 的 busy_deadline 一致），再等它离开 busy。
            busy_deadline = time.monotonic() + 60
            seen_busy = False
            while True:
                if process.poll() is not None:
                    raise RuntimeError(f'OpenCode 服务提前退出（{process.returncode}）')
                now = time.monotonic()
                if now > deadline:
                    # 先把已经生成的东西抢出来再抛：abort 之后就查不到这条会话了。
                    raise PartialResult(
                        f'录制生成超过 {timeout} 秒仍未结束',
                        self._salvage(base_url, session_id),
                    )
                status = requests.get(f'{base_url}/session/status', timeout=10).json() or {}
                busy = session_id in status
                if busy:
                    seen_busy = True
                elif seen_busy:
                    break
                elif now > busy_deadline:
                    raise RuntimeError('OpenCode 派发后 60 秒内没有开始处理')
                time.sleep(1)
            messages = requests.get(f'{base_url}/session/{session_id}/message', timeout=30).json() or []
            return self._last_text(messages)
        except requests.RequestException as exc:
            raise RuntimeError(f'OpenCode 请求失败：{exc}')
        finally:
            if session_id and process is not None and process.poll() is None:
                try:
                    requests.post(f'{base_url}/session/{session_id}/abort', timeout=5)
                except requests.RequestException:
                    pass
            self._terminate_process(process)
            drop_config()

    @staticmethod
    def _salvage(base_url, session_id):
        """超时中止前，把会话里已经生成的内容抢出来。

        返回 {'text': 正文, 'reasoning_chars': 推理字符数, 'rounds': 已跑轮数}。
        正文能拼出完整 JSON 时上层会直接用；拼不出也能告诉用户「它跑到第几轮、
        推理写了多少」，而不是只丢一句超时。
        """
        try:
            messages = requests.get(f'{base_url}/session/{session_id}/message', timeout=10).json() or []
        except requests.RequestException:
            return {}
        text, reasoning, rounds = [], 0, 0
        for message in messages if isinstance(messages, list) else []:
            info = message.get('info') or {}
            if info.get('role') != 'assistant':
                continue
            rounds += 1
            for part in message.get('parts') or []:
                kind = part.get('type')
                if kind == 'text':
                    text.append(part.get('text') or '')
                elif kind == 'reasoning':
                    reasoning += len(part.get('text') or '')
        return {
            'text': ''.join(text).strip(),
            'reasoning_chars': reasoning,
            'rounds': rounds,
        }

    @staticmethod
    def _last_text(messages):
        for message in reversed(messages if isinstance(messages, list) else []):
            info = message.get('info') or {}
            if info.get('role') != 'assistant':
                continue
            text = ''.join(p.get('text', '') for p in message.get('parts', []) if p.get('type') == 'text').strip()
            if text:
                return text
        return ''

    def run(self, workspace, manifest, generation_id, model=None, timeout=3600, event_callback=None, process_callback=None):
        active_run = self._register_active_run(generation_id)
        lock = None
        file_lock = None
        process = None
        serve_process = None
        sse_stop = None
        sse_thread = None
        serve_stderr_thread = None
        base_url = None
        preserve_file_lock = False
        interrupted = False
        timed_out = False
        stalled = False
        stall_timeout = 180  # 运行中停滞阈值：busy 状态下超过该秒数无任何新事件即判定卡死，提前中止
        run_started = time.monotonic()
        current_stage = 'orchestrator'
        output_lines = deque(maxlen=2000)
        binary = self.app_config.get('OPENCODE_BIN')
        map_state = {'session_stage': {}, 'current_stage': 'orchestrator', 'seen': set(), 'healer_sessions': set(),
                     'heal_snapshots': {}, 'heal_reasons': {}, 'heal_records': [], 'heal_done': set()}
        driver = {'sid': None, 'busy': False, 'done': threading.Event(), 'fatal': None,
                  'last_activity': time.monotonic()}

        artifact_cache = {'items': [], 'last': 0.0}

        def emit(stage, event_type, message):
            if event_callback:
                try:
                    # 产物索引实时化：此前 emit 恒传 []，artifacts 只在 run() 收尾收集一次，
                    # 导致 planner/generator 完成后侧栏“测试计划/脚本”在任务进行中始终为空。
                    # 这里节流收集（每 5 秒最多一次 git 快照），让产物随阶段推进实时出现。
                    now = time.monotonic()
                    if now - artifact_cache['last'] >= 5.0:
                        artifact_cache['last'] = now
                        try:
                            artifact_cache['items'] = self._artifact_index(
                                workspace, manifest.get('specs_path'), before, manifest.get('plan_path'))
                        except Exception:
                            pass
                    event_callback({
                        'event_type': event_type,
                        'stage': stage,
                        'message': str(message)[:4000]
                    }, artifact_cache['items'])
                except Exception:
                    pass

        def live_stage():
            return map_state.get('current_stage') or 'orchestrator'

        def on_bus_event(event):
            driver['last_activity'] = time.monotonic()
            try:
                self._handle_bus_side_effects(event, driver, base_url)
            except Exception:
                pass
            mapped = self._map_bus_event(event, map_state)
            if mapped:
                emit(mapped[0], mapped[1], mapped[2])
            try:
                self._track_heal(event, map_state, workspace, manifest)
            except Exception:
                pass

        def serve_sink(line):
            output_lines.append(line)
            emit(live_stage(), 'server', line)

        try:
            lock = self._workspace_lock(workspace)
            file_lock = self._acquire_file_lock(workspace)
            specs_path = manifest.get('specs_path') or 'tests'
            plan_path = manifest.get('plan_path') or 'test-plans'
            for relative in (specs_path, plan_path):
                target = (workspace / relative).resolve()
                if target != workspace and workspace not in target.parents:
                    raise ValueError('automation artifact path must stay inside workspace')
                target.mkdir(parents=True, exist_ok=True)
            extra_roots = (specs_path, plan_path)
            before = self._git_snapshot(workspace, extra_roots)
            task_dir = workspace / '.autocase'
            task_dir.mkdir(parents=True, exist_ok=True)
            manifest_path = task_dir / f'automation-request-{generation_id}.json'
            cancel_path = self._cancel_path(generation_id)
            manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding='utf-8')
            config_path = self._config_path()
            emit('orchestrator', 'started', f'OpenCode workflow started for {workspace.name}.')

            serve_host = self._serve_host()
            configured_port = int(self.app_config.get('OPENCODE_SERVE_PORT') or 0)
            port = configured_port or self._free_port()
            base_url = f'http://{serve_host}:{port}'
            emit('orchestrator', 'server', f'Starting OpenCode server on {serve_host}:{port} for real-time subagent logs ...')
            serve_process = self._start_serve(workspace, config_path, port)
            self._set_active_process(generation_id, serve_process)
            file_lock.write_text(f'opencode:{serve_process.pid}', encoding='ascii')
            serve_stderr_thread = threading.Thread(
                target=self._drain_stderr, args=(serve_process.stderr, serve_sink), daemon=True
            )
            serve_stderr_thread.start()
            health = self._wait_serve_healthy(
                base_url, serve_process, self.app_config.get('OPENCODE_SERVE_STARTUP_TIMEOUT', 60)
            )
            emit('orchestrator', 'server_ready', f"OpenCode server ready (version {health.get('version', 'unknown')}).")
            if process_callback:
                process_callback(serve_process.pid)

            sse_stop = threading.Event()
            sse_thread = threading.Thread(target=self._consume_sse, args=(base_url, sse_stop, on_bus_event), daemon=True)
            sse_thread.start()

            model_ref = self._resolve_model(model)
            return_code = 0
            try:
                # 总超时在三个阶段之间共享；每个阶段内部的启动/停滞判定各自独立计时。
                deadline = time.monotonic() + timeout

                def run_phase(agent, stage, text):
                    # 每个阶段一个新会话，由 Python 直接驱动（不再经过 orchestrator LLM）。
                    # 关键：agent 必须在每轮 prompt_async 指定，POST /session 会忽略 body 里的 agent。
                    nonlocal return_code, interrupted, timed_out, stalled
                    driver['sid'] = None
                    driver['busy'] = False
                    driver['fatal'] = None
                    driver['done'].clear()
                    driver['last_activity'] = time.monotonic()
                    session_body = {'title': f'AutoCase {generation_id} {stage}', 'agent': agent}
                    if model_ref:
                        session_body['model'] = model_ref
                    try:
                        create = requests.post(f'{base_url}/session', json=session_body, timeout=30)
                    except requests.RequestException as exc:
                        raise RuntimeError(f'Failed to create OpenCode {stage} session: {exc}')
                    if create.status_code not in (200, 201):
                        raise RuntimeError(
                            f'OpenCode {stage} session creation failed ({create.status_code}): {create.text[:500]}'
                        )
                    try:
                        session_payload = create.json()
                    except ValueError:
                        session_payload = {}
                    session_id = session_payload.get('id') if isinstance(session_payload, dict) else None
                    if not session_id:
                        raise RuntimeError(f'OpenCode {stage} session creation returned no session id')
                    map_state['session_stage'][session_id] = stage
                    map_state['current_stage'] = stage
                    if stage == 'healer':
                        map_state['healer_sessions'].add(session_id)
                    driver['sid'] = session_id
                    emit(stage, 'process_started', f'OpenCode {agent} session {session_id} created on server {base_url}.')

                    prompt_body = {'parts': [{'type': 'text', 'text': text}], 'agent': agent}
                    if model_ref:
                        prompt_body['model'] = {'providerID': model_ref['providerID'], 'modelID': model_ref['id']}
                    try:
                        send = requests.post(
                            f'{base_url}/session/{session_id}/prompt_async', json=prompt_body, timeout=60
                        )
                    except requests.RequestException as exc:
                        raise RuntimeError(f'Failed to dispatch {stage} prompt: {exc}')
                    if send.status_code not in (200, 202, 204):
                        raise RuntimeError(
                            f'OpenCode {stage} prompt dispatch failed ({send.status_code}): {send.text[:500]}'
                        )
                    emit(stage, 'server', f'{stage} prompt dispatched; streaming agent activity from the server event bus.')

                    busy_deadline = time.monotonic() + 180
                    while not driver['done'].is_set():
                        if active_run['cancel_event'].is_set() or cancel_path.exists():
                            interrupted = True
                            emit(stage, 'interrupted', 'OpenCode workflow cancellation requested by the user.')
                            self._abort_sessions(base_url, map_state['session_stage'])
                            return False
                        if serve_process.poll() is not None:
                            return_code = serve_process.returncode or 1
                            emit(stage, 'error', f'OpenCode server exited unexpectedly with code {return_code}.')
                            return False
                        if time.monotonic() > deadline:
                            timed_out = True
                            emit(stage, 'error', f'OpenCode workflow timed out after {timeout} seconds.')
                            self._abort_sessions(base_url, map_state['session_stage'])
                            return False
                        if not driver['busy'] and time.monotonic() > busy_deadline:
                            return_code = 1
                            emit(stage, 'error', f'OpenCode {stage} did not start processing the prompt within 180 seconds.')
                            self._abort_sessions(base_url, map_state['session_stage'])
                            return False
                        if driver['busy'] and (time.monotonic() - driver['last_activity']) > stall_timeout:
                            # 运行中停滞检测：某工具/会话卡死时提前中止，并明确报“疑似卡死”。
                            stalled = True
                            emit(stage, 'error',
                                 f'OpenCode workflow stalled: no activity for {stall_timeout} seconds; aborting early.')
                            self._abort_sessions(base_url, map_state['session_stage'])
                            return False
                        driver['done'].wait(0.3)
                    if driver['fatal']:
                        return_code = 1
                        emit(stage, 'error', f"OpenCode {stage} reported an error: {driver['fatal']}")
                        return False
                    return True

                dispatch = manifest.get('dispatch') or {}
                plan_file = None
                generated_files = []
                scope_violations = []
                stage_error = None
                cases_mode = manifest.get('mode') == 'cases'
                if cases_mode:
                    # 按用例模式：用例已由后端解析并规范化，planner 不运行，直接进入 generator。
                    planned = True
                    plan_file = manifest.get('cases_file')
                else:
                    planned = run_phase('playwright-test-planner', 'planner', '\n'.join(dispatch.get('planner') or []))
                if planned and not cases_mode:
                    plan_file = self._newest_new_file(workspace, before, extra_roots, plan_path, '.md')
                    problems = self._plan_problems(workspace / plan_file) if plan_file else ['planner 未保存计划文件']
                    if problems:
                        stage_error = '计划校验未通过：' + '；'.join(problems)
                        emit('planner', 'error', stage_error)
                    # 阶段结束即检查范围：越界文件不等到收尾才发现，并且阻止后续阶段。
                    scope_violations = self._file_scope(self._changed_files(workspace, before, extra_roots), specs_path, plan_path)
                    if scope_violations:
                        emit('planner', 'error', 'planner 修改了范围外的文件：' + ', '.join(scope_violations))
                    planned = not stage_error and not scope_violations
                generated = planned and run_phase(
                    'playwright-test-generator', 'generator',
                    '\n'.join(line.replace('<PLAN_FILE>', plan_file or '') for line in dispatch.get('generator') or [])
                )
                if generated:
                    generated_files = self._new_files_in(workspace, before, extra_roots, specs_path, ('.spec.ts', '.spec.js'))
                    scope_violations = self._file_scope(self._changed_files(workspace, before, extra_roots), specs_path, plan_path)
                    if scope_violations:
                        emit('generator', 'error', 'generator 写入了 specs_path 之外的文件：' + ', '.join(scope_violations))
                    elif not generated_files:
                        stage_error = 'generator 没有在 specs_path 下生成任何测试文件。'
                        emit('generator', 'error', stage_error)
                    generated = not stage_error and not scope_violations
                if generated and (manifest.get('max_heal_attempts') or 0) > 0:
                    run_phase(
                        'playwright-test-healer', 'healer',
                        '\n'.join(line.replace('<GENERATED_FILES>', ', '.join(generated_files))
                                  for line in dispatch.get('healer') or [])
                    )
                if return_code == 0 and not interrupted and not timed_out and not stalled:
                    emit('orchestrator', 'process_exit', 'OpenCode 工作流顺序执行结束。')
            finally:
                if sse_stop is not None:
                    sse_stop.set()
                if serve_process is not None and serve_process.poll() is None:
                    # The server command line carries no --dir (it uses cwd), and this is our
                    # own child process, so terminate it without the workspace substring guard.
                    if not self._terminate_process(serve_process, None, binary):
                        preserve_file_lock = True
                        emit(live_stage(), 'error', 'OpenCode server did not stop cleanly; the workspace lock was retained.')
                if sse_thread is not None:
                    sse_thread.join(timeout=3)
                if serve_stderr_thread is not None:
                    serve_stderr_thread.join(timeout=2)
                emit('orchestrator', 'server_stopped', 'OpenCode server stopped.')
                try:
                    manifest_path.unlink()
                except OSError:
                    pass
                try:
                    cancel_path.unlink()
                except OSError:
                    pass

            current_stage = map_state.get('current_stage') or 'orchestrator'
            cleanup_failed = preserve_file_lock
            files = [] if cleanup_failed else self._changed_files(workspace, before, extra_roots)
            violations = ['OpenCode process cleanup failed'] if cleanup_failed else []
            if not cleanup_failed:
                violations.extend(self._overwrite_violations(files, before, manifest.get('overwrite_policy', 'reject')))
                violations.extend(self._file_scope(files, specs_path, plan_path))
            violations = sorted(set(violations))
            archive_path = self._archive(
                workspace, files, manifest.get('run_key') or generation_id
            ) if files and not violations else None
            output = '\n'.join(output_lines)
            success = (return_code == 0 and bool(files) and not violations and not stage_error
                       and not interrupted and not timed_out and not stalled)
            if not files:
                output += '\nOpenCode completed without workspace changes.'
            # 兜底：若某 healer 会话没有收到 session.idle（异常中止等），run 收尾时补记一次。
            for heal_sid in list(map_state.get('heal_snapshots', {})):
                if heal_sid not in map_state['heal_done']:
                    try:
                        self._finalize_heal_record(map_state, heal_sid, workspace, manifest)
                    except Exception:
                        pass
            heal_attempts = len(map_state['heal_records']) or min(max(len(map_state['healer_sessions']), output.count('playwright-test-healer')), 3)
            return {
                'success': success,
                'return_code': return_code,
                'return_code_hex': self._exit_code_details(return_code)['hex'],
                'return_code_name': self._exit_code_details(return_code)['name'],
                'output': output[-200000:],
                'files': files,
                'artifacts': [] if cleanup_failed else self._artifact_index(
                    workspace, manifest.get('specs_path'), before, manifest.get('plan_path')
                ),
                'archive_path': str(archive_path) if archive_path else None,
                'heal_attempts': heal_attempts,
                'heal_records': map_state['heal_records'],
                'scope_violations': violations,
                'stage_error': stage_error,
                'timed_out': timed_out,
                'timeout_seconds': timeout if timed_out else None,
                'stalled': stalled,
                'idle_timeout_seconds': stall_timeout if stalled else None,
                'interrupted': interrupted,
                'elapsed_seconds': round(time.monotonic() - run_started, 1),
                'stage': current_stage,
                'cleanup_failed': cleanup_failed,
                'process_id': serve_process.pid if serve_process is not None and cleanup_failed else None
            }
        finally:
            # Safety net: ensure the SSE consumer and both child processes are torn down
            # even when startup failed before the inner teardown block ran.
            if sse_stop is not None:
                sse_stop.set()
            if process is not None and process.poll() is None:
                try:
                    self._terminate_process(process, workspace, binary)
                except Exception:
                    pass
            if serve_process is not None and serve_process.poll() is None:
                try:
                    if not self._terminate_process(serve_process, None, binary):
                        preserve_file_lock = True
                except Exception:
                    preserve_file_lock = True
            if file_lock and not preserve_file_lock:
                owner = f'opencode:{serve_process.pid}' if serve_process is not None else f'launcher:{os.getpid()}'
                self._release_file_lock(file_lock, owner)
            if lock:
                lock.release()
            self._unregister_active_run(generation_id)
