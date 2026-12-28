# -*- coding: utf-8 -*-
"""AI 执行用例（原生浏览器工具试跑）。

最小版本：把一条用例交给 OpenCode 的 ``case-operator`` agent，只开放
Playwright MCP 自带的 ``browser_*`` 工具（有头浏览器），让模型像用户一样
逐步操作并回报结果。不接录制工具集，不读写工作区文件，不生成脚本。

OpenCode 的工作目录固定用临时目录：浏览器工具不依赖项目文件，这样也不会
被各工作区自带的 opencode.json 干扰。
"""
import copy
import json
import os
import re
import shutil
import tempfile
import threading
import time
import uuid
from collections import deque
from datetime import datetime
from pathlib import Path

import requests

from app.services.opencode_runner import OpenCodeRunner

AGENT_NAME = 'case-operator'
DEFAULT_TIMEOUT = int(os.environ.get('AI_OPERATOR_TIMEOUT') or 900)
POLL_INTERVAL = 0.8
MAX_EVENTS = 400
MAX_KEEP = 30

_RUNS = {}
_CONTROLS = {}
_RUNS_LOCK = threading.RLock()


class OperatorBusy(RuntimeError):
    """已经有一条用例在跑：同一时间只允许一条，避免多个浏览器窗口抢焦点。"""


class _Cancelled(RuntimeError):
    pass


def _now_iso():
    return datetime.now().strftime('%Y-%m-%d %H:%M:%S')


def _trim(value, limit):
    text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
    text = str(text or '')
    return text if len(text) <= limit else text[:limit] + '…'


def _strip_label(value, label):
    return re.sub(r'^%s\d*[：:]\s*' % re.escape(label), '', str(value or '').strip())


def _split_lines(value):
    if isinstance(value, list):
        return [str(item).strip() for item in value if str(item).strip()]
    text = str(value or '').strip()
    if not text:
        return []
    return [line.strip() for line in text.splitlines() if line.strip()]


def case_steps(case):
    """把 TestCase.steps 统一成纯步骤文本列表（去掉「步骤：」标签）。"""
    raw = (case or {}).get('steps')
    items = []
    if isinstance(raw, list):
        items = raw
    elif isinstance(raw, str) and raw.strip():
        text = raw.strip()
        if text.startswith('['):
            try:
                parsed = json.loads(text)
                if isinstance(parsed, list):
                    items = parsed
            except ValueError:
                pass
        if not items:
            items = _split_lines(text)
    return [_strip_label(item, '步骤') for item in items if str(item).strip()]


def case_preconditions(case):
    raw = (case or {}).get('preconditions')
    items = _split_lines(raw)
    return [_strip_label(item, '前置条件') for item in items if item]


def case_expected(case):
    raw = (case or {}).get('expected')
    items = _split_lines(raw)
    return [_strip_label(item, '预期') for item in items if item]


def build_prompt(case, base_url):
    """把用例渲染成给 case-operator 的用户消息。"""
    steps = case_steps(case)
    preconditions = case_preconditions(case)
    expected = case_expected(case)
    title = str((case or {}).get('title') or '未命名用例').strip()
    lines = ['请执行下面这条测试用例。', '', '起始地址：%s' % base_url, '用例标题：%s' % title]
    module = str((case or {}).get('module') or '').strip()
    if module:
        lines.append('所属模块：%s' % module)
    priority = str((case or {}).get('priority') or '').strip()
    if priority:
        lines.append('优先级：%s' % priority)
    lines.append('')
    lines.append('前置条件：')
    if preconditions:
        lines.extend('- %s' % item for item in preconditions)
    else:
        lines.append('- （无）')
    lines.append('')
    lines.append('测试步骤：')
    if steps:
        lines.extend('%d. %s' % (index, item) for index, item in enumerate(steps, 1))
    else:
        lines.append('（用例没有提供步骤）')
    lines.append('')
    lines.append('预期结果：')
    if expected:
        lines.extend('- %s' % item for item in expected)
    else:
        lines.append('（无）')
    lines.append('')
    lines.append('按你的系统提示执行，最后只输出约定的 JSON。')
    return '\n'.join(lines)


def _short_tool_name(name):
    value = str(name or '').strip()
    for prefix in ('playwright-test_', 'playwright-test-', 'playwright-test'):
        if value.startswith(prefix):
            value = value[len(prefix):]
            break
    value = value.lstrip('_-')
    match = re.search(r'browser_[a-z_]+', value)
    return match.group(0) if match else value


def _clean_input(value):
    if not isinstance(value, dict):
        return {}
    return {str(key): _trim(item, 300) for key, item in value.items()}


def parse_result(text):
    """从模型最后一条回复里抠出 JSON 结论；抠不出就返回 None。"""
    raw = str(text or '').strip()
    if not raw:
        return None
    candidates = [raw]
    fenced = re.search(r'```(?:json)?\s*(.*?)```', raw, re.S)
    if fenced:
        candidates.append(fenced.group(1).strip())
    decoder = json.JSONDecoder()
    for candidate in candidates:
        index = 0
        while True:
            start = candidate.find('{', index)
            if start < 0:
                break
            try:
                payload, _end = decoder.raw_decode(candidate[start:])
            except ValueError:
                index = start + 1
                continue
            if isinstance(payload, dict) and any(k in payload for k in ('ok', 'steps', 'summary')):
                return payload
            index = start + 1
    return None


def _events_from_messages(messages):
    """把 OpenCode 会话消息投影成前端可读的操作时间线。"""
    events = []
    for message in messages if isinstance(messages, list) else []:
        info = message.get('info') if isinstance(message, dict) else None
        if not isinstance(info, dict) or info.get('role') != 'assistant':
            continue
        parts = message.get('parts') if isinstance(message, dict) else None
        for part in parts if isinstance(parts, list) else []:
            if not isinstance(part, dict):
                continue
            kind = part.get('type')
            if kind == 'tool':
                state = part.get('state') if isinstance(part.get('state'), dict) else {}
                status = str(state.get('status') or '').strip().lower()
                if status in ('', 'pending'):
                    continue
                if status == 'failed':
                    status = 'error'
                tool = _short_tool_name(part.get('tool'))
                inputs = _clean_input(state.get('input'))
                title = state.get('title') or inputs.get('element') or inputs.get('url') or ''
                output = state.get('output') if state.get('output') is not None else state.get('error')
                events.append({
                    'kind': 'tool',
                    'id': str(part.get('callID') or part.get('id') or len(events)),
                    'tool': tool,
                    'status': status if status in ('running', 'completed', 'error') else 'running',
                    'title': _trim(title, 180),
                    'input': inputs,
                    'output': _trim(output, 600) if output else '',
                })
            elif kind == 'text':
                text = str(part.get('text') or '').strip()
                if text and parse_result(text) is None:
                    events.append({
                        'kind': 'text',
                        'id': str(part.get('id') or len(events)),
                        'text': _trim(text, 4000),
                    })
    return events[-MAX_EVENTS:]


def _last_assistant_text(messages):
    for message in reversed(messages if isinstance(messages, list) else []):
        info = message.get('info') if isinstance(message, dict) else None
        if not isinstance(info, dict) or info.get('role') != 'assistant':
            continue
        parts = message.get('parts') if isinstance(message, dict) else None
        text = ''.join(
            str(part.get('text') or '') for part in (parts if isinstance(parts, list) else [])
            if isinstance(part, dict) and part.get('type') == 'text'
        ).strip()
        if text:
            return text
    return ''


def _message_error(messages):
    for message in reversed(messages if isinstance(messages, list) else []):
        info = message.get('info') if isinstance(message, dict) else None
        if not isinstance(info, dict):
            continue
        error = info.get('error')
        if error:
            return _trim(error, 400)
    return ''


def _fetch_messages(base_url, session_id):
    try:
        response = requests.get('%s/session/%s/message' % (base_url, session_id), timeout=15)
        if response.status_code != 200:
            return []
        data = response.json() or []
    except (requests.RequestException, ValueError):
        return []
    if isinstance(data, list):
        return data
    if isinstance(data, dict):
        return data.get('messages') or data.get('data') or []
    return []


def _session_busy(base_url, session_id):
    try:
        status = requests.get('%s/session/status' % base_url, timeout=10).json() or {}
    except (requests.RequestException, ValueError):
        return None
    if not isinstance(status, dict):
        return None
    return session_id in status


def _abort(base_url, session_id):
    if not base_url or not session_id:
        return
    try:
        requests.post('%s/session/%s/abort' % (base_url, session_id), timeout=5)
    except requests.RequestException:
        pass


def _set(job_id, **fields):
    with _RUNS_LOCK:
        job = _RUNS.get(job_id)
        if not job:
            return
        job.update(fields)
        job['updated_at'] = _now_iso()


def _kick(job_id, status, error=''):
    fields = {'status': status, 'error': error, 'finished_at': _now_iso()}
    _set(job_id, **fields)


def _prune_locked():
    finished = [job for job in _RUNS.values() if job['status'] not in ('starting', 'running')]
    finished.sort(key=lambda item: item.get('finished_at') or '')
    for job in finished[:-MAX_KEEP] if len(finished) > MAX_KEEP else []:
        _RUNS.pop(job['id'], None)
        _CONTROLS.pop(job['id'], None)


def _normalize_case(case):
    return {
        'id': str((case or {}).get('id') or ''),
        'title': str((case or {}).get('title') or '未命名用例'),
        'module': str((case or {}).get('module') or ''),
        'priority': str((case or {}).get('priority') or ''),
        'preconditions': (case or {}).get('preconditions') or '',
        'steps': (case or {}).get('steps') or '',
        'expected': (case or {}).get('expected') or '',
    }


def start_case_run(app_config, case, base_url, model, timeout=None):
    """创建一条执行任务并在后台线程跑起来，立即返回任务快照。"""
    normalized = _normalize_case(case)
    if not normalized['id']:
        raise ValueError('缺少用例 id')
    base_url = str(base_url or '').strip()
    if not base_url:
        raise ValueError('缺少起始地址')
    model = str(model or '').strip()
    if not model:
        raise ValueError('缺少模型')
    with _RUNS_LOCK:
        if any(job['status'] in ('starting', 'running') for job in _RUNS.values()):
            raise OperatorBusy('已经有一个 AI 执行用例在运行，请等它结束')
        job_id = uuid.uuid4().hex[:12]
        now = _now_iso()
        _RUNS[job_id] = {
            'id': job_id,
            'status': 'starting',
            'case': {key: normalized[key] for key in ('id', 'title', 'module', 'priority')},
            'base_url': base_url,
            'model': model,
            'created_at': now,
            'updated_at': now,
            'finished_at': None,
            'events': [],
            'final_text': '',
            'result': None,
            'error': '',
            'cancelling': False,
        }
        cancel_event = threading.Event()
        _CONTROLS[job_id] = {'cancel': cancel_event}
        _prune_locked()
    wait_timeout = int(timeout or DEFAULT_TIMEOUT)
    thread = threading.Thread(
        target=_run_job,
        args=(job_id, dict(app_config), normalized, base_url, model, wait_timeout, cancel_event),
        name='autocase-ai-operator-%s' % job_id,
        daemon=True,
    )
    thread.start()
    return get_run(job_id)


def get_run(run_id):
    with _RUNS_LOCK:
        job = _RUNS.get(str(run_id or ''))
        if not job:
            return None
        out = {
            'id': job['id'],
            'status': job['status'],
            'case': dict(job.get('case') or {}),
            'base_url': job.get('base_url') or '',
            'model': job.get('model') or '',
            'created_at': job.get('created_at') or '',
            'updated_at': job.get('updated_at') or '',
            'finished_at': job.get('finished_at'),
            'events': [dict(event) for event in (job.get('events') or [])],
            'final_text': job.get('final_text') or '',
            'result': copy.deepcopy(job.get('result')),
            'error': job.get('error') or '',
            'cancelling': bool(job.get('cancelling')),
        }
        return out


def cancel_run(run_id):
    run_id = str(run_id or '')
    with _RUNS_LOCK:
        job = _RUNS.get(run_id)
        if not job:
            return None
        if job['status'] in ('starting', 'running'):
            job['cancelling'] = True
            job['updated_at'] = _now_iso()
            control = _CONTROLS.get(run_id)
            if control:
                control['cancel'].set()
    return get_run(run_id)


def _run_job(job_id, app_config, case, page_url, model, timeout, cancel_event):
    runner = OpenCodeRunner(app_config)
    process = None
    sse_stop = None
    sse_thread = None
    workdir = None
    server_url = None
    session_id = None
    stderr_lines = deque(maxlen=40)
    try:
        if cancel_event.is_set():
            raise _Cancelled()
        model_ref = runner._resolve_model(model)
        if model_ref is None:
            raise ValueError('模型格式应为 providerID/modelID')
        config_path = runner._config_path()
        port = runner._free_port()
        server_url = 'http://%s:%d' % (runner._serve_host(), port)
        # 固定临时目录：不读工作区文件，也不让目标仓库自带的 opencode.json 影响本 agent。
        workdir = tempfile.mkdtemp(prefix='autocase-operator-')
        process = runner._start_serve(Path(workdir), config_path, port)
        threading.Thread(
            target=runner._drain_stderr,
            args=(process.stderr, stderr_lines.append),
            name='autocase-operator-stderr-%s' % job_id,
            daemon=True,
        ).start()
        runner._wait_serve_healthy(server_url, process, 60)
        if cancel_event.is_set():
            raise _Cancelled()

        created = requests.post(
            '%s/session' % server_url,
            json={'title': 'AutoCase AI 执行用例', 'agent': AGENT_NAME, 'model': model_ref},
            timeout=30,
        )
        if created.status_code not in (200, 201):
            raise RuntimeError('OpenCode 会话创建失败（%s）：%s'
                               % (created.status_code, _trim(created.text, 300)))
        try:
            session_payload = created.json() or {}
        except ValueError:
            session_payload = {}
        session_id = session_payload.get('id') if isinstance(session_payload, dict) else None
        if not session_id:
            raise RuntimeError('OpenCode 没有返回会话 id')

        driver = {
            'sid': session_id, 'busy': False, 'done': threading.Event(),
            'fatal': None, 'last_activity': time.monotonic(),
        }

        def on_bus_event(event):
            driver['last_activity'] = time.monotonic()
            try:
                runner._handle_bus_side_effects(event, driver, server_url)
            except Exception:  # noqa: BLE001 - 总线事件处理失败不影响轮询
                pass

        sse_stop = threading.Event()
        sse_thread = threading.Thread(
            target=runner._consume_sse,
            args=(server_url, sse_stop, on_bus_event),
            name='autocase-operator-sse-%s' % job_id,
            daemon=True,
        )
        sse_thread.start()

        _set(job_id, status='running')
        prompt = build_prompt(case, page_url)
        body = {
            'parts': [{'type': 'text', 'text': prompt}],
            'agent': AGENT_NAME,
            'model': {'providerID': model_ref['providerID'], 'modelID': model_ref['id']},
        }
        sent = requests.post(
            '%s/session/%s/prompt_async' % (server_url, session_id),
            json=body,
            timeout=60,
        )
        if sent.status_code not in (200, 202, 204):
            raise RuntimeError('OpenCode 派发失败（%s）：%s'
                               % (sent.status_code, _trim(sent.text, 300)))

        deadline = time.monotonic() + max(30, timeout)
        busy_deadline = time.monotonic() + 60
        seen_busy = False
        last_fetch = 0.0
        while True:
            if cancel_event.is_set():
                raise _Cancelled()
            if process.poll() is not None:
                raise RuntimeError('OpenCode 服务提前退出（%s）' % process.returncode)
            now = time.monotonic()
            if now > deadline:
                # 超时前把已经跑出来的内容留一份，用户至少能看到卡在哪一步。
                messages = _fetch_messages(server_url, session_id)
                _set(job_id, events=_events_from_messages(messages),
                     final_text=_last_assistant_text(messages))
                raise RuntimeError('AI 执行超时（超过 %d 秒）' % timeout)
            if now - last_fetch >= POLL_INTERVAL:
                last_fetch = now
                messages = _fetch_messages(server_url, session_id)
                _set(job_id, events=_events_from_messages(messages),
                     final_text=_last_assistant_text(messages))
            busy = _session_busy(server_url, session_id)
            if busy is True:
                seen_busy = True
            elif busy is False:
                if seen_busy:
                    break
                if now > busy_deadline:
                    raise RuntimeError('OpenCode 派发后 60 秒内没有开始处理')
            if cancel_event.wait(POLL_INTERVAL):
                raise _Cancelled()

        messages = _fetch_messages(server_url, session_id)
        final_text = _last_assistant_text(messages)
        events = _events_from_messages(messages)
        result = parse_result(final_text)
        message_error = _message_error(messages)
        if not final_text and message_error:
            raise RuntimeError('模型返回错误：%s' % message_error)
        _set(
            job_id,
            events=events,
            final_text=final_text,
            result=result,
            status='done',
            finished_at=_now_iso(),
        )
    except _Cancelled:
        if server_url and session_id:
            _abort(server_url, session_id)
        _kick(job_id, 'cancelled', '已取消本次执行')
    except Exception as exc:  # noqa: BLE001 - 后台线程的失败必须落到任务状态里
        detail = str(exc) or exc.__class__.__name__
        tail = [line for line in stderr_lines if line.strip()][-2:]
        if tail and detail.startswith('OpenCode server'):
            detail = '%s | %s' % (detail, ' '.join(_trim(line, 180) for line in tail))
        if server_url and session_id:
            _abort(server_url, session_id)
        _kick(job_id, 'failed', detail[:800])
    finally:
        if sse_stop is not None:
            sse_stop.set()
        try:
            runner._terminate_process(process)
        except Exception:  # noqa: BLE001
            pass
        if process is not None and getattr(process, 'stderr', None) is not None:
            try:
                process.stderr.close()
            except Exception:  # noqa: BLE001
                pass
        if workdir:
            shutil.rmtree(workdir, ignore_errors=True)
        with _RUNS_LOCK:
            _CONTROLS.pop(job_id, None)
