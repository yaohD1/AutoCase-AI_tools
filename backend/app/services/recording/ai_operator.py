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
from app.services.recording.ai_operator_panel import OperatorPanel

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


def _strip_step_marker(value):
    """去掉「步骤：」标签和「1. / 1、」这类序号，避免 prompt 里出现「1. 1. ...」。"""
    text = _strip_label(value, '步骤')
    return re.sub(r'^\d+\s*[.、)）]\s*', '', text).strip()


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
    return [_strip_step_marker(item) for item in items if str(item).strip()]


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


# 面板里展示的「步骤」来自浏览器工具调用：真正改变页面或输入的操作算一步，
# snapshot / 截图 / 读控制台 / 读网络只是观察，不单独占一行，否则列表会被刷屏。
STEP_TOOL_LABELS = {
    'browser_navigate': '打开页面',
    'browser_navigate_back': '后退',
    'browser_click': '点击',
    'browser_type': '输入',
    'browser_select_option': '选择',
    'browser_press_key': '按键',
    'browser_hover': '悬停',
    'browser_drag': '拖拽',
    'browser_wait_for': '等待',
    'browser_file_upload': '上传文件',
    'browser_handle_dialog': '处理弹窗',
    'browser_evaluate': '执行脚本',
    'browser_close': '关闭页面',
}
STEP_SKIP_TOOLS = frozenset({
    'browser_snapshot', 'browser_take_screenshot',
    'browser_console_messages', 'browser_network_requests',
})
_SECRET_HINT = re.compile(r'password|passwd|pwd|密码|口令', re.I)


def _step_value(value, limit=180):
    if isinstance(value, (list, tuple)):
        value = '，'.join(str(item) for item in value if str(item).strip())
    text = str(value if value is not None else '').strip()
    return text if len(text) <= limit else text[:limit] + '…'


def _step_from_event(event):
    tool = str(event.get('tool') or '').strip()
    if not tool or tool in STEP_SKIP_TOOLS:
        return None
    label = STEP_TOOL_LABELS.get(tool) or tool
    inputs = event.get('input') if isinstance(event.get('input'), dict) else {}
    element = _step_value(inputs.get('element') or inputs.get('ref') or '', 120)
    title = ''
    value = ''
    if tool == 'browser_navigate':
        title = _step_value(inputs.get('url') or '')
    elif tool == 'browser_navigate_back':
        title = '返回上一页'
    elif tool in ('browser_click', 'browser_hover'):
        title = element or ('页面元素' if tool == 'browser_click' else '悬停元素')
    elif tool == 'browser_type':
        title = element or '输入框'
        text = _step_value(inputs.get('text') or '')
        if text and _SECRET_HINT.search(element):
            text = '••••••'
        value = text
    elif tool == 'browser_select_option':
        title = element or '下拉框'
        value = _step_value(inputs.get('values') or inputs.get('value') or '')
    elif tool == 'browser_press_key':
        title = _step_value(inputs.get('key') or '按键')
    elif tool == 'browser_drag':
        start = _step_value(inputs.get('startElement') or inputs.get('startRef') or '起点', 100)
        end = _step_value(inputs.get('endElement') or inputs.get('endRef') or '终点', 100)
        title = start
        value = '拖到 ' + end
    elif tool == 'browser_wait_for':
        parts = []
        for key, prefix in (('time', ''), ('text', '出现文字：'), ('textGone', '消失文字：')):
            item = _step_value(inputs.get(key) or '')
            if item:
                parts.append(prefix + item)
        title = '，'.join(parts) or '等待页面变化'
    elif tool == 'browser_file_upload':
        title = _step_value(inputs.get('paths') or '')
    elif tool == 'browser_handle_dialog':
        accept = inputs.get('accept')
        accepted = accept if isinstance(accept, bool) else str(accept).strip().lower() in ('true', '1', 'yes')
        title = '接受弹窗' if accepted else '取消弹窗'
        value = _step_value(inputs.get('promptText') or '')
    elif tool in ('browser_evaluate', 'browser_run_code_unsafe'):
        source = _step_value(inputs.get('function') or inputs.get('code') or '')
        title = source.splitlines()[0] if source else '执行页面脚本'
    elif tool == 'browser_close':
        title = '关闭页面'
    else:
        title = _step_value(event.get('title') or inputs.get('element') or inputs.get('url') or '')
    status = str(event.get('status') or 'running').strip().lower()
    if status == 'completed':
        status = 'done'
    elif status not in ('running', 'done', 'error'):
        status = 'running'
    return {
        'type': tool,
        'label': label,
        'title': title,
        'value': value,
        'status': status,
        'tool': tool,
    }


def steps_from_events(events):
    """把操作事件投影成步骤列表，面板直接照着渲染。

    同一个 callID 在 running → completed 之间会被轮询多次，按 id 就地更新状态，
    不重复追加行。事件被 MAX_EVENTS 截断时，编号从当前可见的第一条重新开始。
    """
    steps = []
    index_by_id = {}
    for event in events if isinstance(events, list) else []:
        if not isinstance(event, dict) or event.get('kind') != 'tool':
            continue
        step = _step_from_event(event)
        if not step:
            continue
        event_id = str(event.get('id') or '')
        if event_id and event_id in index_by_id:
            existing = steps[index_by_id[event_id]]
            existing['status'] = step['status']
            for key in ('title', 'value'):
                if step[key]:
                    existing[key] = step[key]
            continue
        step['no'] = len(steps) + 1
        if event_id:
            index_by_id[event_id] = len(steps)
        steps.append(step)
    return steps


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


def start_case_run(app_config, case, base_url, model, timeout=None,
                   panel_url=None, theme=None, palette=None):
    """创建一条执行任务并在后台线程跑起来，立即返回任务快照。"""
    normalized = _normalize_case(case)
    # 已保存用例带 id；手动编写的临时用例没有 id，但必须有步骤。
    if not normalized['id'] and not case_steps(normalized):
        raise ValueError('缺少用例步骤')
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
            'panel_hidden': True,
        }
        cancel_event = threading.Event()
        _CONTROLS[job_id] = {'cancel': cancel_event}
        _prune_locked()
    # 面板地址/主题塞进 app_config 副本：_run_job 的参数表保持不动，已有单测的
    # fake_run 不用跟着改签名。
    job_config = dict(app_config or {})
    if panel_url:
        job_config['RECORDING_PANEL_URL'] = str(panel_url).strip()
    theme = str(theme or '').strip().lower()
    if theme in ('dark', 'light'):
        job_config['AI_OPERATOR_THEME'] = theme
    palette = str(palette or '').strip().lower()
    if palette in ('indigo', 'sage', 'glacier'):
        job_config['AI_OPERATOR_PALETTE'] = palette
    wait_timeout = int(timeout or DEFAULT_TIMEOUT)
    thread = threading.Thread(
        target=_run_job,
        args=(job_id, job_config, normalized, base_url, model, wait_timeout, cancel_event),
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
            'steps': steps_from_events(job.get('events') or []),
            'final_text': job.get('final_text') or '',
            'result': copy.deepcopy(job.get('result')),
            'error': job.get('error') or '',
            'cancelling': bool(job.get('cancelling')),
            'panel_hidden': bool(job.get('panel_hidden', True)),
        }
        return out


def set_panel_hidden(run_id, hidden):
    """展开/收起步骤面板，并同步到任务快照里给前端轮询。"""
    run_id = str(run_id or '')
    hidden = bool(hidden)
    panel = None
    with _RUNS_LOCK:
        job = _RUNS.get(run_id)
        if not job:
            return None
        job['panel_hidden'] = hidden
        job['updated_at'] = _now_iso()
        control = _CONTROLS.get(run_id)
        if control:
            panel = control.get('panel')
    if panel is not None:
        try:
            panel.set_hidden(hidden)
        except Exception:  # noqa: BLE001 - 摆窗口失败不影响任务状态
            pass
    return get_run(run_id)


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
    panel = None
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
        panel_url = str(app_config.get('RECORDING_PANEL_URL') or '').strip()
        if panel_url:
            try:
                with _RUNS_LOCK:
                    current = _RUNS.get(job_id) or {}
                    panel_hidden = bool(current.get('panel_hidden', True))
                panel = OperatorPanel(
                    job_id, panel_url,
                    theme=app_config.get('AI_OPERATOR_THEME'),
                    palette=app_config.get('AI_OPERATOR_PALETTE'),
                    hidden=panel_hidden,
                )
                with _RUNS_LOCK:
                    control = _CONTROLS.get(job_id)
                    if control is not None:
                        control['panel'] = panel
                # 先等面板窗口出现（最多几秒），再派发任务：这样面板摆位记录的
                # 「启动前窗口集合」里还没有 Playwright 浏览器，不会认错窗口。
                panel.start(process.pid)
            except Exception:  # noqa: BLE001 - 面板起不来不影响执行
                panel = None
        if cancel_event.is_set():
            raise _Cancelled()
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
        if panel is not None:
            try:
                panel.close()
            except Exception:  # noqa: BLE001
                pass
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
