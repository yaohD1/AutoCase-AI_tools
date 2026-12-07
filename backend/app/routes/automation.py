import json
import hashlib
import os
import re
import subprocess
import threading
import time
from queue import Empty, Full, Queue
from datetime import datetime
from pathlib import Path
from urllib.parse import urlparse

from flask import Blueprint, current_app, jsonify, request, send_file

from app.models import AutomationConfig, AutomationGeneration, Project, TestCase, db
from app.services import models_config
from app.services.opencode_runner import OpenCodeRunner, WorkspaceBusyError
from app.utils.case_markdown import parse_cases, render_cases


automation_bp = Blueprint('automation', __name__)


# stage 单调递增：事件与子会话交错会把 generation.stage 打回 orchestrator（进度条回跳），
# 用 rank 保证“当前阶段”只前进不后退；日志分组仍用每条事件的真实 stage，不受影响。
_STAGE_RANK = {'pending': -1, 'queued': -1, 'orchestrator': 0, 'planner': 1,
               'generator': 2, 'test_run': 3, 'healer': 4, 'completed': 5}


def _new_run_key():
    """Return a readable UTC batch key; add a counter only on same-second collisions."""
    base = datetime.utcnow().strftime('%Y%m%d-%H%M%S')
    candidate = base
    suffix = 1
    while AutomationGeneration.query.filter_by(run_key=candidate).first():
        suffix += 1
        candidate = f'{base}-{suffix}'
    return candidate


def _advance_stage(current, incoming):
    if not incoming:
        return current or 'orchestrator'
    if _STAGE_RANK.get(incoming, -1) >= _STAGE_RANK.get(current, -1):
        return incoming
    return current or incoming


def _append_generation_event(app, generation_id, event, artifacts):
    with app.app_context():
        for attempt in range(3):
            generation = AutomationGeneration.query.get(generation_id)
            if not generation:
                return
            try:
                events = json.loads(generation.event_log or '[]')
            except (TypeError, ValueError):
                events = []
            events.append({
                'sequence': (generation.event_cursor or 0) + 1,
                'stage': event.get('stage', 'orchestrator'),
                'event_type': event.get('event_type', 'output'),
                'message': event.get('message', '')[:4000],
                'created_at': datetime.utcnow().isoformat()
            })
            generation.event_cursor = (generation.event_cursor or 0) + 1
            if generation.status not in ('completed', 'failed', 'interrupted'):
                generation.stage = _advance_stage(generation.stage, event.get('stage'))
            generation.event_log = json.dumps(events, ensure_ascii=False)
            generation.artifact_index = json.dumps(artifacts or [], ensure_ascii=False)
            generation.updated_at = datetime.utcnow()
            try:
                db.session.commit()
                return
            except Exception:
                db.session.rollback()
                if attempt == 2:
                    app.logger.exception('Failed to persist automation event: %s', generation_id)
                else:
                    time.sleep(0.05 * (2 ** attempt))


def _wait_for_events(event_queue, timeout=5):
    deadline = time.monotonic() + timeout
    while event_queue.unfinished_tasks and time.monotonic() < deadline:
        time.sleep(0.05)


def _force_mark_generation_failed(app, generation_id, error_message, process_id=None):
    with app.app_context():
        for attempt in range(3):
            generation = AutomationGeneration.query.get(generation_id)
            if not generation:
                return
            generation.status = 'failed'
            generation.stage = generation.stage or 'orchestrator'
            generation.error = error_message
            generation.process_id = process_id
            generation.completed_at = datetime.utcnow()
            generation.updated_at = datetime.utcnow()
            try:
                db.session.commit()
                return
            except Exception:
                db.session.rollback()
                if attempt < 2:
                    time.sleep(0.05 * (2 ** attempt))
        app.logger.error('Failed to mark automation generation failed after retries: %s', generation_id)


def _run_generation(app, generation_id, workspace, manifest, model, timeout):
    runner = OpenCodeRunner(app.config)
    event_write_lock = threading.Lock()
    event_queue = Queue(maxsize=1000)

    def callback(event, artifacts):
        try:
            event_queue.put_nowait((event, artifacts))
        except Full:
            app.logger.warning('Dropping OpenCode log event because the event queue is full: %s', generation_id)

    def write_events():
        while True:
            item = event_queue.get()
            try:
                if item is None:
                    return
                with event_write_lock:
                    _append_generation_event(app, generation_id, item[0], item[1])
            finally:
                event_queue.task_done()

    writer = threading.Thread(target=write_events, daemon=True)
    writer.start()

    def process_callback(pid):
        with event_write_lock, app.app_context():
            generation = AutomationGeneration.query.get(generation_id)
            if generation:
                generation.process_id = pid
                if generation.status in ('pending', 'queued'):
                    generation.status = 'running'
                    generation.stage = generation.stage or 'orchestrator'
                generation.updated_at = datetime.utcnow()
                db.session.commit()
    try:
        result = runner.run(
            workspace,
            manifest,
            generation_id,
            model=model,
            timeout=timeout,
            event_callback=callback,
            process_callback=process_callback
        )
        _wait_for_events(event_queue)
        with event_write_lock, app.app_context():
            generation = AutomationGeneration.query.get(generation_id)
            if not generation:
                return
            cancellation_won = generation.status == 'interrupted' and not result.get('interrupted')
            generation.status = 'interrupted' if result.get('interrupted') or cancellation_won else ('completed' if result['success'] else 'failed')
            generation.stage = 'interrupted' if result.get('interrupted') or cancellation_won else ('completed' if result['success'] else _advance_stage(generation.stage, result.get('stage')))
            generation.files = json.dumps(result['files'], ensure_ascii=False)
            generation.artifact_index = json.dumps(result.get('artifacts', []), ensure_ascii=False)
            generation.test_result = json.dumps({
                'success': result['success'],
                'return_code': result['return_code'],
                'return_code_hex': result.get('return_code_hex'),
                'return_code_name': result.get('return_code_name'),
                'elapsed_seconds': result.get('elapsed_seconds'),
                'timed_out': result.get('timed_out', False),
                'output': result.get('output', '')[-20000:]
            }, ensure_ascii=False)
            generation.heal_attempts = result.get('heal_attempts', 0)
            generation.heal_records = json.dumps(result.get('heal_records', []), ensure_ascii=False)
            generation.process_id = result.get('process_id') if result.get('cleanup_failed') else None
            if result.get('interrupted') or cancellation_won:
                generation.error = '任务已被用户中止。'
                if result.get('scope_violations'):
                    # 中止前已写到范围外的文件，也要告诉用户，否则它们会悄悄留在工作区。
                    generation.error += f"中止前已有范围外文件：{', '.join(result['scope_violations'])}。"
                final_message = result.get('output') or generation.error
            elif result.get('stalled'):
                generation.error = f"OpenCode 在 {result.get('idle_timeout_seconds')} 秒内没有任何新活动，疑似卡死，已提前中止。"
                if result.get('cleanup_failed'):
                    generation.error += ' 进程未能干净退出，工作区锁已保留。'
                generation.error += ' 建议：确认目标应用与模型服务可正常访问后点击「重试」；若反复卡死，可拆分需求或减少单次生成的用例数量。'
                final_message = f"{generation.error}\n{result.get('output') or ''}"
            elif result['success']:
                generation.error = None
                final_message = result.get('output') or 'OpenCode 工作流已完成。'
            elif result.get('timed_out'):
                generation.error = f"OpenCode 运行超过 {result.get('timeout_seconds')} 秒总时限，已中止。"
                if result.get('cleanup_failed'):
                    generation.error += ' 进程未能干净退出，工作区锁已保留。'
                generation.error += ' 建议：拆分需求、减少单次生成的用例数量，或在服务端配置调大 OPENCODE_TIMEOUT 后重试。'
                final_message = f"{generation.error}\n{result.get('output') or ''}"
            elif result.get('cleanup_failed'):
                generation.error = 'OpenCode 进程未能干净退出，工作区锁已保留。'
                generation.error += ' 建议：确认工作区内无残留 opencode 进程、并释放 .autocase/generation.lock 后重试。'
                final_message = f"{generation.error}\n{result.get('output') or ''}"
            elif any(marker in (result.get('output') or '').lower() for marker in ('ai_apicallerror', 'stream error')):
                generation.error = '模型 API 流式请求失败，OpenCode 未能完成本次工作流。'
                generation.error += ' 建议：检查 AI 配置的模型名称、API Key、Base URL 是否有效及额度是否充足，然后重试。'
                final_message = f"{generation.error}\n{result.get('output') or ''}"
            elif result.get('scope_violations'):
                generation.error = 'Agent 试图修改自动化测试范围之外的文件，已判失败。'
                generation.error += ' 建议：确认涉及文件是否为框架运行产物（如 .playwright-mcp/ 快照），若是可将其加入服务端文件白名单后重试。'
                final_message = f"{generation.error}\n涉及文件：{', '.join(result['scope_violations'])}"
            elif result.get('stage_error'):
                generation.error = result['stage_error']
                generation.error += ' 建议：展开对应 Agent 的执行日志查看输出，修正需求、Seed 或测试目录配置后重试。'
                final_message = f"{generation.error}\n{result.get('output') or ''}"
            elif result.get('return_code') not in (0, None):
                code = result.get('return_code')
                code_hex = result.get('return_code_hex') or 'unknown hex code'
                code_name = result.get('return_code_name') or 'unknown status'
                generation.error = f"OpenCode 异常退出（code {code}，{code_hex}，{code_name}）。"
                generation.error += ' 建议：展开下方对应 Agent 的执行日志定位具体报错，修正后重试。'
                final_message = f"{generation.error}\n{result.get('output') or ''}"
            elif not result.get('files'):
                generation.error = 'OpenCode 工作流结束，但在测试目录下没有检测到任何新增或修改的测试文件。'
                generation.error += ' 建议：检查「测试目录」(specs_path) 是否与目标项目 playwright.config 的 testDir 一致、「运行环境」是否为目标项目支持的合法值，然后重试。'
                final_message = f"{generation.error}\n{result.get('output') or ''}"
            else:
                generation.error = 'OpenCode 工作流失败，具体原因见下方执行日志。'
                generation.error += ' 建议：展开下方各 Agent 的执行日志查看报错细节，修正需求或配置后重试。'
                final_message = f"{generation.error}\n{result.get('output') or ''}"
            generation.completed_at = datetime.utcnow()
            generation.updated_at = datetime.utcnow()
            try:
                events = json.loads(generation.event_log or '[]')
            except (TypeError, ValueError):
                events = []
            events.append({
                'sequence': (generation.event_cursor or 0) + 1,
                'stage': generation.stage,
                'event_type': 'interrupted' if result.get('interrupted') or cancellation_won else ('completed' if result['success'] else 'failed'),
                'message': final_message[-4000:],
                'created_at': datetime.utcnow().isoformat()
            })
            generation.event_cursor = (generation.event_cursor or 0) + 1
            generation.event_log = json.dumps(events, ensure_ascii=False)
            db.session.commit()
    except Exception as exc:
        app.logger.exception('Automation generation failed: %s', exc)
        _wait_for_events(event_queue)
        residual_process_id = None
        try:
            lock_path = workspace / '.autocase' / 'generation.lock'
            lock_owner = lock_path.read_text(encoding='ascii').strip()
            if lock_owner.startswith('opencode:'):
                residual_process_id = int(lock_owner.split(':', 1)[1])
        except (OSError, ValueError):
            pass
        with app.app_context():
            generation = AutomationGeneration.query.get(generation_id)
            if generation:
                if generation.status == 'interrupted':
                    if residual_process_id and not generation.process_id:
                        generation.process_id = residual_process_id
                        generation.updated_at = datetime.utcnow()
                        db.session.commit()
                    return
                generation.status = 'failed'
                generation.stage = _advance_stage(generation.stage, 'orchestrator')
                error_message = '自动化任务执行异常：' + (str(exc)[:2000] or '未知错误')
                generation.error = error_message
                generation.test_result = json.dumps({
                    'success': False,
                    'return_code': -1,
                    'output': error_message
                }, ensure_ascii=False)
                generation.process_id = residual_process_id
                generation.completed_at = datetime.utcnow()
                generation.updated_at = datetime.utcnow()
                try:
                    events = json.loads(generation.event_log or '[]')
                except (TypeError, ValueError):
                    events = []
                events.append({
                    'sequence': (generation.event_cursor or 0) + 1,
                    'stage': 'failed',
                    'event_type': 'error',
                    'message': error_message,
                    'created_at': datetime.utcnow().isoformat()
                })
                generation.event_cursor = (generation.event_cursor or 0) + 1
                generation.event_log = json.dumps(events, ensure_ascii=False)
                try:
                    db.session.commit()
                except Exception:
                    db.session.rollback()
                    _force_mark_generation_failed(app, generation_id, error_message, residual_process_id)
    finally:
        _wait_for_events(event_queue)
        try:
            event_queue.put(None, timeout=5)
        except Full:
            pass
        writer.join(timeout=5)


def _default_config(project_id):
    return {
        'project_id': project_id,
        'framework': 'playwright',
        'language': 'typescript',
        'workspace_path': '',
        'specs_path': 'autocase/tests',
        'base_url': '',
        'environment_name': 'test',
        'browser': 'chromium',
        'auth_state_path': '',
        'opencode_model': '',
        'max_heal_attempts': 3,
        'overwrite_policy': 'reject',
        'seed_file': 'tests/seed.spec.ts',
    }


def _apply_config(config, data):
    allowed = {
        'framework', 'language', 'workspace_path', 'specs_path', 'base_url',
        'environment_name', 'browser', 'auth_state_path', 'opencode_model',
        'max_heal_attempts', 'overwrite_policy', 'seed_file'
    }
    for key in allowed:
        if key in data:
            setattr(config, key, data[key])


def _normalise_config(config):
    if not config.framework:
        config.framework = 'playwright'
    if not config.language:
        config.language = 'typescript'
    if not config.specs_path:
        config.specs_path = 'autocase/tests'
    if not config.environment_name:
        config.environment_name = 'test'
    if not config.browser:
        config.browser = 'chromium'
    if config.max_heal_attempts is None:
        config.max_heal_attempts = 3
    if not config.overwrite_policy:
        config.overwrite_policy = 'reject'
    if not config.seed_file:
        config.seed_file = 'tests/seed.spec.ts'


def _validate_config(config, require_generation=False):
    for field, maximum in (
        ('workspace_path', 500), ('specs_path', 255), ('base_url', 500),
        ('environment_name', 100), ('auth_state_path', 500), ('opencode_model', 200),
        ('seed_file', 255)
    ):
        value = getattr(config, field, '') or ''
        if not isinstance(value, str) or len(value) > maximum:
            return f'{field} must be a string shorter than {maximum} characters'
    if config.framework != 'playwright' or config.language != 'typescript':
        return 'Only Playwright + TypeScript is supported in this version'
    if config.browser not in ('chromium', 'firefox', 'webkit'):
        return 'browser must be chromium, firefox or webkit'
    if config.overwrite_policy not in ('reject', 'overwrite'):
        return 'overwrite_policy must be reject or overwrite'
    specs_path = Path(config.specs_path or 'tests')
    if specs_path.is_absolute() or '..' in specs_path.parts:
        return 'specs_path must be a relative directory without ..'
    seed_path = Path(config.seed_file or 'tests/seed.spec.ts')
    if seed_path.is_absolute() or '..' in seed_path.parts or not seed_path.name.endswith('.spec.ts'):
        return 'seed_file must be a relative .spec.ts path without ..'
    if require_generation and not (config.workspace_path or '').strip():
        return 'workspace_path is required for generation'
    if config.base_url:
        parsed = urlparse(config.base_url or '')
        if require_generation and (parsed.scheme not in ('http', 'https') or not parsed.netloc):
            return 'base_url must be a valid http or https URL'
        if parsed.username or parsed.password:
            return 'base_url must not contain embedded credentials; use storage_state instead'
        if parsed.query or parsed.fragment:
            return 'base_url must not contain query parameters or fragments; use storage_state instead'
    attempts = config.max_heal_attempts
    if isinstance(attempts, bool) or not isinstance(attempts, int) or not 0 <= attempts <= 3:
        return 'max_heal_attempts must be an integer between 0 and 3'
    return None


@automation_bp.route('/automation/config', methods=['GET'])
def get_automation_config():
    project_id = request.args.get('project_id')
    if not project_id:
        return jsonify({'error': 'project_id required'}), 400
    if not Project.query.get(project_id):
        return jsonify({'error': 'Project not found'}), 404
    config = AutomationConfig.query.filter_by(project_id=project_id).first()
    return jsonify({'config': config.to_dict() if config else _default_config(project_id)}), 200


_MODELS_CACHE = {'items': [], 'fetched_at': 0.0}
# 缓存只用来省下每次打开面板 1~2 秒的命令启动开销。原来 300 秒太长：设置页刚加的
# 模型要等五分钟才出现在下拉里，看着就像「没加上」。
_MODELS_CACHE_TTL = 60


def _parse_model_lines(stdout):
    models = []
    seen = set()
    for raw in (stdout or '').splitlines():
        line = raw.strip()
        if not line or '/' not in line or ' ' in line:
            continue
        provider, _, model = line.partition('/')
        provider = provider.strip()
        model = model.strip()
        if not provider or not model or line in seen:
            continue
        seen.add(line)
        models.append({'value': line, 'provider': provider, 'model': model})
    return models


def _default_model_ref(models):
    """面板「还没选过模型」时该预选哪个。

    `opencode models` 的第一行永远是 `opencode/*` 那批内置免费模型（big-pickle），
    前端以前直接取列表第 0 项，于是谁的 localStorage 一空，默认就变成一个没人配过、
    也没打算用的模型，保存草稿还会把它一起存下来。这里改为回设置页里的全局默认；
    它不在这次列表里（被删了、或者根本没配）就返回空，让前端自己兜底。
    """
    try:
        ref = models_config.default_model()
    except Exception:  # noqa: BLE001 - 配置读不出来不该让整页模型列表变空
        return ''
    if not ref:
        return ''
    return ref if any(m.get('value') == ref for m in (models or [])) else ''


def _models_env():
    """跑 `opencode models` 时用的环境。

    不传 OPENCODE_CONFIG 时 opencode 只读全局配置（~/.config/opencode/opencode.json），
    设置页里添加的自定义服务一个都不会出现——它们只写在项目级的 opencode.models.json，
    要靠这份合成配置才被认到。这里用和生成时同一个文件，两边的模型清单才对得上。
    合成失败就退回默认查找：配置坏了不该让整页模型列表变空。
    """
    env = dict(os.environ)
    try:
        env['OPENCODE_CONFIG'] = str(models_config.runtime_config())
    except Exception:  # noqa: BLE001
        pass
    return env


@automation_bp.route('/automation/models', methods=['GET'])
def list_automation_models():
    refresh = request.args.get('refresh') in ('1', 'true', 'yes')
    now = time.time()
    if not refresh and _MODELS_CACHE['items'] and now - _MODELS_CACHE['fetched_at'] < _MODELS_CACHE_TTL:
        return jsonify({'models': _MODELS_CACHE['items'], 'cached': True,
                        'default': _default_model_ref(_MODELS_CACHE['items'])}), 200
    binary = current_app.config.get('OPENCODE_BIN') or 'opencode'
    try:
        result = subprocess.run(
            [binary, 'models'], capture_output=True, text=True, env=_models_env(),
            encoding='utf-8', errors='replace', timeout=30
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return jsonify({'models': [], 'error': f'无法执行 opencode models：{exc}'}), 200
    if result.returncode != 0:
        detail = (result.stderr or result.stdout or '').strip()[:300]
        return jsonify({'models': [], 'error': f'opencode models 退出码 {result.returncode}：{detail}'}), 200
    models = _parse_model_lines(result.stdout)
    _MODELS_CACHE['items'] = models
    _MODELS_CACHE['fetched_at'] = now
    return jsonify({'models': models, 'cached': False,
                    'default': _default_model_ref(models)}), 200


@automation_bp.route('/automation/config', methods=['PUT'])
def save_automation_config():
    data = request.get_json() or {}
    project_id = data.get('project_id')
    if not project_id:
        return jsonify({'error': 'project_id required'}), 400
    if not Project.query.get(project_id):
        return jsonify({'error': 'Project not found'}), 404
    config = AutomationConfig.query.filter_by(project_id=project_id).first()
    if not config:
        config = AutomationConfig(project_id=project_id)
        db.session.add(config)
    _apply_config(config, data)
    _normalise_config(config)
    validation_error = _validate_config(config)
    if validation_error:
        return jsonify({'error': validation_error}), 400
    db.session.commit()
    return jsonify({'success': True, 'config': config.to_dict()}), 200


def _clean_requirement(requirement, base_url):
    """Remove the duplicated base URL from the requirement text so the URL lives only in base_url."""
    text = str(requirement or '')
    base = str(base_url or '').strip()
    if base:
        for candidate in {base, base.rstrip('/')}:
            if candidate:
                text = text.replace(candidate, ' ')
    return ' '.join(text.split())


def _build_dispatch(requirement, base_url, specs_path, plan_path, max_heal_attempts, seed_file, project, cases_file=None):
    """代码定死的子 agent 字段行；Python 负责替换 <PLAN_FILE>/<GENERATED_FILES>，不得增删字段。
    cases_file 只在“按用例生成”模式下传入：此时没有 planner，generator 直接拿用例文件。"""
    runtime = [f'requirement: {requirement}']
    if base_url:
        runtime.append(f'base_url: {base_url}')
    runtime.append(f'specs_path: {specs_path}')
    runtime.append(f'plan_path: {plan_path}')
    # 让前端日志可读：各阶段的过程说明默认用中文，代码、命令、路径、选择器保持原文。
    runtime.append(
        'output_language: Simplified Chinese for progress notes, summaries and explanations; '
        'keep code, commands, paths, selectors and identifiers unchanged.'
    )
    # 运行环境写死进派发行，避免 agent 猜 shell（此前在 Windows 上反复用错命令）。
    is_windows = os.name == 'nt'
    runtime.append(
        f'os: {"Windows" if is_windows else "POSIX"}; shell: {"PowerShell" if is_windows else "sh"}; '
        'prefer Playwright MCP tools over shell commands.'
    )
    seeded = runtime + [
        f'seed_file: {seed_file}',
        f'project: {project}',
    ]
    if cases_file:
        # 按用例模式：没有 planner，generator 直接以规范化用例文件为依据逐条写脚本。
        generator = seeded + [
            f'cases_file: {cases_file}',
            'Write one spec per case in cases_file. Keep the case title as the test title.',
            'For every page.goto use the complete base_url above; never use a relative path such as "/login".',
        ]
        return {'generator': generator, 'healer': _healer_dispatch(runtime, max_heal_attempts)}
    generator = seeded + [
        'plan_file: <PLAN_FILE>',
        'For every page.goto use the complete base_url above; never use a relative path such as "/login".',
    ]
    return {
        'planner': list(seeded),
        'generator': generator,
        'healer': _healer_dispatch(runtime, max_heal_attempts),
    }


def _healer_dispatch(runtime, max_heal_attempts):
    return runtime + [
        f'max_heal_attempts: {max_heal_attempts}',
        'generated_files: <GENERATED_FILES>',
        'Run the tests against the complete base_url above.',
    ]


def _build_manifest(project, config, requirement, storage_state, workspace, run_key, mode='requirement', cases_file=None):
    artifact_root = f'autocase/runs/{run_key}' if run_key else 'autocase'
    base_url = config.base_url or ''
    specs_path = f'{artifact_root}/tests'
    plan_path = f'{artifact_root}/test-plans'
    max_heal_attempts = config.max_heal_attempts if config.max_heal_attempts is not None else 3
    clean_requirement = _clean_requirement(requirement, base_url)
    manifest = {
        'version': 1,
        'mode': mode,
        'project_id': project.id,
        'project_name': project.name,
        'requirement': clean_requirement,
        'base_url': base_url,
        'specs_path': specs_path,
        'plan_path': plan_path,
        'cases_file': cases_file,
        'run_key': run_key,
        'max_heal_attempts': max_heal_attempts,
        'overwrite_policy': config.overwrite_policy or 'reject',
        'dispatch': _build_dispatch(
            clean_requirement, base_url, specs_path, plan_path, max_heal_attempts,
            config.seed_file or 'tests/seed.spec.ts', config.browser or 'chromium',
            cases_file=cases_file if mode == 'cases' else None,
        ),
    }
    if storage_state:
        manifest['storage_state'] = str(storage_state.relative_to(workspace)).replace('\\', '/')
    return manifest


def _generation_artifact_paths(generation, config):
    if generation.run_key:
        root = f'autocase/runs/{generation.run_key}'
        return f'{root}/tests', f'{root}/test-plans'
    return config.get('specs_path') or 'tests', 'test-plans'


@automation_bp.route('/automation/generate', methods=['POST'])
def generate_automation_scripts():
    data = request.get_json() or {}
    project_id = data.get('project_id')
    requirement = data.get('requirement')
    if not project_id or not isinstance(requirement, str) or not requirement.strip():
        return jsonify({'error': 'project_id and requirement are required'}), 400
    if len(requirement) > 30000:
        return jsonify({'error': 'requirement must be shorter than 30000 characters'}), 400

    project = Project.query.get(project_id)
    if not project:
        return jsonify({'error': 'Project not found'}), 404

    config = AutomationConfig.query.filter_by(project_id=project_id).first()
    if not config:
        config = AutomationConfig(project_id=project_id)
        db.session.add(config)
    if isinstance(data.get('config'), dict):
        _apply_config(config, data['config'])
    _normalise_config(config)
    validation_error = _validate_config(config, require_generation=True)
    if validation_error:
        return jsonify({'error': validation_error}), 400

    runner = OpenCodeRunner(current_app.config)
    requirement = requirement.strip()
    try:
        _, workspace = runner.resolve_workspace(config.workspace_path)
        runner.validate_workspace(workspace)
        storage_state = runner.resolve_storage_state(workspace, config.auth_state_path)
    except ValueError as exc:
        return jsonify({'error': str(exc)}), 400

    generation = AutomationGeneration(
        project_id=project_id,
        run_key=_new_run_key(),
        status='pending',
        stage='starting',
        requirement=requirement,
        config_snapshot=json.dumps(config.to_dict(), ensure_ascii=False),
        testcase_ids=json.dumps([], ensure_ascii=False),
        event_log=json.dumps([], ensure_ascii=False),
        artifact_index=json.dumps([], ensure_ascii=False),
        heal_attempts=0,
        commit_status='uncommitted',
        started_at=datetime.utcnow(),
        process_id=None,
        updated_at=datetime.utcnow()
    )
    db.session.add(generation)
    db.session.commit()

    manifest = _build_manifest(project, config, requirement, storage_state, workspace, generation.run_key)
    generation.stage = 'queued'
    db.session.commit()
    app = current_app._get_current_object()
    runner.register_run(generation.id)
    thread = threading.Thread(
        target=_run_generation,
        args=(app, generation.id, workspace, manifest, config.opencode_model or None, app.config.get('OPENCODE_TIMEOUT', 3600)),
        daemon=True
    )
    thread.start()
    response = generation.to_dict()
    response['location'] = f'/scripts/generations/{generation.id}'
    return jsonify({'success': True, 'generation': response}), 202


def _cases_input(data, seed_file):
    """Accept either Markdown text or a list of approved testcase ids; return (markdown, error)."""
    markdown = data.get('cases_markdown')
    case_ids = data.get('case_ids')
    if isinstance(markdown, str) and markdown.strip():
        return markdown, None
    if isinstance(case_ids, list) and case_ids:
        cases = TestCase.query.filter(TestCase.id.in_(case_ids), TestCase.status == 'approved').all()
        if len(cases) != len(set(case_ids)):
            return None, '部分用例不存在或尚未审批通过'
        return _render_approved_cases(cases, seed_file), None
    return None, '需要提供 cases_markdown 或已审批的 case_ids'


def _render_approved_cases(cases, seed_file):
    """Turn stored testcases into the canonical Markdown, stripping the stored label prefixes."""
    rendered = []
    for case in cases:
        steps = json.loads(case.steps) if case.steps and case.steps.strip().startswith('[') else []
        rendered.append({
            'title': case.title,
            'priority': case.priority or 'P2',
            'module': _strip_label(case.module, '模块'),
            'test_point': _strip_label(case.test_point, '测试点'),
            'preconditions': [s for s in (case.preconditions or '').split('\n') if s.strip()],
            'steps': steps,
            'expected': [case.expected] if case.expected else [],
        })
    return render_cases(seed_file, rendered)


def _strip_label(value, label):
    return re.sub(rf'^{label}[：:]\s*', '', (value or '').strip())


@automation_bp.route('/automation/cases/preview', methods=['POST'])
def preview_cases():
    """Parse and validate cases without starting a run, so the UI can show errors first."""
    data = request.get_json() or {}
    config = AutomationConfig.query.filter_by(project_id=data.get('project_id')).first()
    seed = (config.seed_file if config else None) or 'tests/seed.spec.ts'
    markdown, error = _cases_input(data, seed)
    if error:
        return jsonify({'error': error}), 400
    seed_file, cases, errors = parse_cases(markdown)
    return jsonify({'success': not errors, 'seed_file': seed_file, 'case_count': len(cases), 'errors': errors}), 200


@automation_bp.route('/automation/generate-from-cases', methods=['POST'])
def generate_from_cases():
    """按用例生成：没有 planner，用例直接作为 generator 的输入。与 /automation/generate 并存。"""
    data = request.get_json() or {}
    project_id = data.get('project_id')
    if not project_id:
        return jsonify({'error': 'project_id is required'}), 400
    seed = (data.get('config') or {}).get('seed_file') if isinstance(data.get('config'), dict) else None
    existing = AutomationConfig.query.filter_by(project_id=project_id).first()
    seed = seed or (existing.seed_file if existing else None) or 'tests/seed.spec.ts'
    markdown, error = _cases_input(data, seed)
    if error:
        return jsonify({'error': error}), 400
    seed_file, cases, errors = parse_cases(markdown)
    if errors:
        return jsonify({'error': '用例格式有误', 'errors': errors}), 400

    project = Project.query.get(project_id)
    if not project:
        return jsonify({'error': 'Project not found'}), 404

    config = AutomationConfig.query.filter_by(project_id=project_id).first()
    if not config:
        config = AutomationConfig(project_id=project_id)
        db.session.add(config)
    if isinstance(data.get('config'), dict):
        _apply_config(config, data['config'])
    _normalise_config(config)
    validation_error = _validate_config(config, require_generation=True)
    if validation_error:
        return jsonify({'error': validation_error}), 400

    runner = OpenCodeRunner(current_app.config)
    try:
        _, workspace = runner.resolve_workspace(config.workspace_path)
        runner.validate_workspace(workspace)
        storage_state = runner.resolve_storage_state(workspace, config.auth_state_path)
    except ValueError as exc:
        return jsonify({'error': str(exc)}), 400

    run_key = _new_run_key()
    # 用例以规范化 Markdown 写进批次目录，generator 只读这一份，原始输入不动。
    cases_dir = workspace / 'autocase' / 'runs' / run_key / 'cases'
    cases_dir.mkdir(parents=True, exist_ok=True)
    cases_file = f'autocase/runs/{run_key}/cases/cases.md'
    (workspace / cases_file).write_text(render_cases(seed_file, cases), encoding='utf-8')

    generation = AutomationGeneration(
        project_id=project_id,
        run_key=run_key,
        mode='cases',
        status='pending',
        stage='starting',
        requirement=f'按用例生成：{len(cases)} 条用例',
        config_snapshot=json.dumps(config.to_dict(), ensure_ascii=False),
        testcase_ids=json.dumps(data.get('case_ids') or [], ensure_ascii=False),
        event_log=json.dumps([], ensure_ascii=False),
        artifact_index=json.dumps([], ensure_ascii=False),
        heal_attempts=0,
        commit_status='uncommitted',
        started_at=datetime.utcnow(),
        process_id=None,
        updated_at=datetime.utcnow()
    )
    db.session.add(generation)
    db.session.commit()

    manifest = _build_manifest(project, config, generation.requirement, storage_state, workspace, run_key,
                               mode='cases', cases_file=cases_file)
    generation.stage = 'queued'
    db.session.commit()
    app = current_app._get_current_object()
    runner.register_run(generation.id)
    thread = threading.Thread(
        target=_run_generation,
        args=(app, generation.id, workspace, manifest, config.opencode_model or None, app.config.get('OPENCODE_TIMEOUT', 3600)),
        daemon=True
    )
    thread.start()
    response = generation.to_dict()
    response['location'] = f'/scripts/generations/{generation.id}'
    return jsonify({'success': True, 'generation': response}), 202


@automation_bp.route('/automation/generations/<generation_id>/retry', methods=['POST'])
def retry_generation(generation_id):
    generation = _get_project_generation(generation_id)
    if not generation:
        return jsonify({'error': 'Generation not found'}), 404
    if generation.status in ('pending', 'queued', 'running'):
        return jsonify({'error': '任务正在进行中，无法重试。'}), 409
    if generation.process_id:
        return jsonify({'error': '上一次运行的进程尚未清理，请先停止任务或稍后再试。'}), 409

    project = Project.query.get(generation.project_id)
    if not project:
        return jsonify({'error': 'Project not found'}), 404
    config = AutomationConfig.query.filter_by(project_id=generation.project_id).first()
    if not config:
        return jsonify({'error': '自动化配置不存在，请先保存配置。'}), 400
    _normalise_config(config)
    validation_error = _validate_config(config, require_generation=True)
    if validation_error:
        return jsonify({'error': validation_error}), 400

    runner = OpenCodeRunner(current_app.config)
    requirement = (generation.requirement or '').strip()
    if not requirement:
        return jsonify({'error': '原始需求为空，无法重试。'}), 400
    try:
        _, workspace = runner.resolve_workspace(config.workspace_path)
        runner.validate_workspace(workspace)
        storage_state = runner.resolve_storage_state(workspace, config.auth_state_path)
    except ValueError as exc:
        return jsonify({'error': str(exc)}), 400

    # 就地重置当前任务，复用同一条记录（不新建），使用当前配置 + 原需求重跑。
    generation.status = 'pending'
    if not generation.run_key:
        generation.run_key = _new_run_key()
    generation.stage = 'starting'
    generation.config_snapshot = json.dumps(config.to_dict(), ensure_ascii=False)
    generation.files = json.dumps([], ensure_ascii=False)
    generation.warnings = json.dumps([], ensure_ascii=False)
    generation.event_log = json.dumps([], ensure_ascii=False)
    generation.event_cursor = 0
    generation.artifact_index = json.dumps([], ensure_ascii=False)
    generation.test_result = None
    generation.heal_attempts = 0
    generation.heal_records = json.dumps([], ensure_ascii=False)
    generation.commit_status = 'uncommitted'
    generation.commit_hash = None
    generation.commit_message = None
    generation.committed_files = json.dumps([], ensure_ascii=False)
    generation.error = None
    generation.started_at = datetime.utcnow()
    generation.completed_at = None
    generation.process_id = None
    generation.updated_at = datetime.utcnow()
    db.session.commit()

    manifest = _build_manifest(project, config, requirement, storage_state, workspace, generation.run_key)
    generation.stage = 'queued'
    db.session.commit()
    app = current_app._get_current_object()
    runner.register_run(generation.id)
    thread = threading.Thread(
        target=_run_generation,
        args=(app, generation.id, workspace, manifest, config.opencode_model or None, app.config.get('OPENCODE_TIMEOUT', 3600)),
        daemon=True
    )
    thread.start()
    response = generation.to_dict()
    response['location'] = f'/scripts/generations/{generation.id}'
    return jsonify({'success': True, 'generation': response}), 202


@automation_bp.route('/automation/generations', methods=['GET'])
def list_generations():
    project_id = request.args.get('project_id')
    if not project_id:
        return jsonify({'error': 'project_id required'}), 400
    # 任务记录页需要更长的一段历史；脚本页只要最近几条用来判断有没有任务在跑。
    try:
        limit = int(request.args.get('limit', 20))
    except (TypeError, ValueError):
        limit = 20
    limit = max(1, min(limit, 200))
    generations = AutomationGeneration.query.filter_by(project_id=project_id).order_by(
        AutomationGeneration.created_at.desc()
    ).limit(limit).all()
    return jsonify({'generations': [generation.to_dict(include_events=False) for generation in generations]}), 200


@automation_bp.route('/automation/generations/<generation_id>', methods=['GET'])
def get_generation(generation_id):
    generation = AutomationGeneration.query.get(generation_id)
    project_id = request.args.get('project_id')
    if not project_id or not generation or generation.project_id != project_id:
        return jsonify({'error': 'Generation not found'}), 404
    return jsonify({'generation': generation.to_dict(include_events=False)}), 200


def _get_project_generation(generation_id):
    project_id = request.args.get('project_id')
    generation = AutomationGeneration.query.get(generation_id)
    if not project_id or not generation or generation.project_id != project_id:
        return None
    return generation


def _mark_generation_interrupted(generation, message):
    generation.status = 'interrupted'
    generation.stage = 'interrupted'
    generation.error = message
    generation.completed_at = datetime.utcnow()
    generation.updated_at = datetime.utcnow()
    try:
        events = json.loads(generation.event_log or '[]')
    except (TypeError, ValueError):
        events = []
    events.append({
        'sequence': (generation.event_cursor or 0) + 1,
        'stage': 'interrupted',
        'event_type': 'interrupted',
        'message': message,
        'created_at': datetime.utcnow().isoformat()
    })
    generation.event_cursor = (generation.event_cursor or 0) + 1
    generation.event_log = json.dumps(events, ensure_ascii=False)


def _cleanup_residual_generation(app, generation_id, process_id, workspace):
    runner = OpenCodeRunner(app.config)
    terminated = runner.terminate_pid(process_id, workspace, app.config.get('OPENCODE_BIN'))
    with app.app_context():
        generation = AutomationGeneration.query.get(generation_id)
        if not generation:
            return
        if terminated:
            generation.process_id = None
            lock_path = workspace / '.autocase' / 'generation.lock'
            runner._release_file_lock(lock_path, f'opencode:{process_id}')
        else:
            generation.error = 'OpenCode cancellation was requested, but the process could not be terminated safely; the workspace lock was retained.'
        generation.updated_at = datetime.utcnow()
        db.session.commit()


@automation_bp.route('/automation/generations/<generation_id>/cancel', methods=['POST'])
def cancel_generation(generation_id):
    generation = _get_project_generation(generation_id)
    if not generation:
        return jsonify({'error': 'Generation not found'}), 404
    if generation.status not in ('pending', 'running', 'interrupted', 'failed'):
        return jsonify({'error': 'Only pending or running generations can be cancelled'}), 409

    runner = OpenCodeRunner(current_app.config)
    if generation.status == 'failed' and not generation.process_id:
        return jsonify({'success': True, 'generation': generation.to_dict(include_events=False)}), 200
    if generation.status == 'interrupted':
        if not generation.process_id:
            return jsonify({'success': True, 'generation': generation.to_dict(include_events=False)}), 200
        process_id = generation.process_id
        try:
            config = json.loads(generation.config_snapshot or '{}')
            _, workspace = runner.resolve_workspace(config.get('workspace_path'))
        except (OSError, TypeError, ValueError, json.JSONDecodeError) as exc:
            return jsonify({'error': str(exc)}), 409
        app = current_app._get_current_object()
        threading.Thread(
            target=_cleanup_residual_generation,
            args=(app, generation.id, process_id, workspace),
            daemon=True
        ).start()
        return jsonify({'success': True, 'cancellation_requested': True, 'generation': generation.to_dict(include_events=False)}), 202

    process_id = generation.process_id
    workspace = None
    try:
        config = json.loads(generation.config_snapshot or '{}')
        _, workspace = runner.resolve_workspace(config.get('workspace_path'))
    except (OSError, TypeError, ValueError, json.JSONDecodeError):
        pass
    if not workspace:
        return jsonify({'error': 'The generation workspace could not be resolved safely'}), 409
    if workspace and not process_id:
        try:
            owner = (workspace / '.autocase' / 'generation.lock').read_text(encoding='ascii').strip()
            if owner.startswith('opencode:'):
                process_id = int(owner.split(':', 1)[1])
        except (OSError, ValueError):
            pass
    if process_id:
        if not workspace:
            return jsonify({'error': 'The OpenCode process could not be terminated safely'}), 409
    try:
        runner = OpenCodeRunner(current_app.config)
        cancel_path = runner._cancel_path(generation.id)
        cancel_path.write_text('requested', encoding='ascii')
    except OSError as exc:
        return jsonify({'error': f'Could not request cancellation: {exc}'}), 409

    runner.request_cancel(generation.id)

    _mark_generation_interrupted(generation, 'OpenCode workflow cancellation requested by the user.')
    db.session.commit()
    return jsonify({
        'success': True,
        'cancellation_requested': True,
        'generation': generation.to_dict(include_events=False)
    }), 202


@automation_bp.route('/automation/generations/<generation_id>/events', methods=['GET'])
def get_generation_events(generation_id):
    generation = _get_project_generation(generation_id)
    if not generation:
        return jsonify({'error': 'Generation not found'}), 404
    try:
        after = max(0, int(request.args.get('after', 0)))
    except ValueError:
        after = 0
    try:
        events = json.loads(generation.event_log or '[]')
    except (TypeError, ValueError):
        events = []
    return jsonify({
        'events': [event for event in events if event.get('sequence', 0) > after],
        'cursor': generation.event_cursor or 0,
        'status': generation.status,
        'stage': generation.stage
    }), 200


@automation_bp.route('/automation/generations/<generation_id>/artifacts', methods=['GET'])
def get_generation_artifacts(generation_id):
    generation = _get_project_generation(generation_id)
    if not generation:
        return jsonify({'error': 'Generation not found'}), 404
    try:
        artifacts = json.loads(generation.artifact_index or '[]')
    except (TypeError, ValueError):
        artifacts = []
    kind = request.args.get('kind')
    if kind:
        artifacts = [artifact for artifact in artifacts if artifact.get('kind') == kind]
    return jsonify({'artifacts': artifacts}), 200


@automation_bp.route('/automation/generations/<generation_id>/artifact', methods=['GET'])
def get_generation_artifact(generation_id):
    generation = _get_project_generation(generation_id)
    if not generation:
        return jsonify({'error': 'Generation not found'}), 404
    relative_path = request.args.get('path', '').replace('\\', '/')
    path = Path(relative_path)
    if not relative_path or path.is_absolute() or '..' in path.parts:
        return jsonify({'error': 'Invalid artifact path'}), 400
    try:
        artifacts = json.loads(generation.artifact_index or '[]')
    except (TypeError, ValueError):
        artifacts = []
    matching = next((artifact for artifact in artifacts if artifact.get('path') == relative_path), None)
    if not matching or matching.get('kind') not in ('plan', 'script', 'config'):
        return jsonify({'error': 'Artifact not found'}), 404
    try:
        config = json.loads(generation.config_snapshot or '{}')
    except (TypeError, ValueError):
        return jsonify({'error': 'Generation configuration is invalid'}), 409
    runner = OpenCodeRunner(current_app.config)
    try:
        _, workspace = runner.resolve_workspace(config.get('workspace_path'))
    except (ValueError, TypeError, json.JSONDecodeError) as exc:
        return jsonify({'error': str(exc)}), 400
    try:
        target = (workspace / path).resolve()
    except OSError:
        return jsonify({'error': 'Artifact path is unavailable'}), 404
    if target != workspace and workspace not in target.parents:
        return jsonify({'error': 'Artifact path escaped workspace'}), 400
    if target.name in ('.env', '.auth') or '.auth' in target.parts or (target.suffix in ('.json', '.key', '.pem') and 'test-plans' not in target.parts):
        return jsonify({'error': 'Artifact is not readable'}), 403
    try:
        if not target.is_file() or target.stat().st_size > 2 * 1024 * 1024:
            return jsonify({'error': 'Artifact is unavailable'}), 404
        content = target.read_text(encoding='utf-8', errors='replace')
    except OSError:
        return jsonify({'error': 'Artifact is unavailable'}), 404
    return jsonify({
        'path': relative_path,
        'kind': matching.get('kind'),
        'content': content
    }), 200


@automation_bp.route('/automation/generations/<generation_id>/commit', methods=['POST'])
def commit_generation(generation_id):
    generation = _get_project_generation(generation_id)
    if not generation:
        return jsonify({'error': 'Generation not found'}), 404
    if generation.status != 'completed':
        return jsonify({'error': 'Only completed generations can be committed'}), 409
    if generation.commit_status == 'committed':
        return jsonify({'generation': generation.to_dict()}), 200
    data = request.get_json() or {}
    message = str(data.get('message') or 'test: generate Playwright tests').strip()
    if not message or len(message) > 200:
        return jsonify({'error': 'Commit message must be between 1 and 200 characters'}), 400
    config = json.loads(generation.config_snapshot or '{}')
    runner = OpenCodeRunner(current_app.config)
    lock = None
    file_lock = None
    try:
        _, workspace = runner.resolve_workspace(config.get('workspace_path'))
        lock = runner._workspace_lock(workspace)
        file_lock = runner._acquire_file_lock(workspace)
        files = json.loads(generation.files or '[]')
        paths = [item.get('path') for item in files if item.get('path')]
        specs_path, plan_path = _generation_artifact_paths(generation, config)
        violations = runner._file_scope(files, specs_path, plan_path)
        if violations:
            return jsonify({'error': 'Generation contains files outside the commit scope', 'files': violations}), 409
        allowed = [path for path in paths if path.startswith(f'{plan_path.rstrip("/")}/') or path.startswith(f'{specs_path.rstrip("/")}/') or (not generation.run_key and path.startswith('playwright.config.'))]
        if not allowed:
            return jsonify({'error': 'No committable generated files found'}), 409
        expected_hashes = {item.get('path'): item.get('sha256') for item in files}
        changed_since_generation = []
        for path in allowed:
            target = (workspace / path).resolve()
            if not target.is_file():
                changed_since_generation.append(path)
                continue
            digest = hashlib.sha256(target.read_bytes()).hexdigest()
            if expected_hashes.get(path) and digest != expected_hashes[path]:
                changed_since_generation.append(path)
        if changed_since_generation:
            return jsonify({'error': 'Generated files changed after the task completed; review and regenerate before committing', 'files': changed_since_generation}), 409
        commit_hash = runner.commit_files(workspace, allowed, message)
    except (ValueError, OSError, subprocess.CalledProcessError) as exc:
        return jsonify({'error': str(exc)}), 409
    finally:
        if file_lock:
            runner._release_file_lock(file_lock, f'launcher:{os.getpid()}')
        if lock:
            lock.release()
    generation.commit_status = 'committed'
    generation.commit_hash = commit_hash
    generation.commit_message = message
    generation.committed_files = json.dumps(allowed, ensure_ascii=False)
    generation.updated_at = datetime.utcnow()
    db.session.commit()
    return jsonify({'success': True, 'generation': generation.to_dict()}), 200


def _revert_summary(result):
    if result.get('mode') == 'revert':
        return f"已撤回：对本批次提交执行 git revert，生成反向提交 {(result.get('revert_commit') or '')[:12]}。"
    parts = []
    if result.get('deleted'):
        parts.append(f"删除新增文件 {len(result['deleted'])} 个")
    if result.get('restored'):
        parts.append(f"还原修改文件 {len(result['restored'])} 个")
    if result.get('skipped'):
        parts.append(f"跳过 {len(result['skipped'])} 个（与 HEAD 一致）")
    if result.get('failed'):
        parts.append(f"失败 {len(result['failed'])} 个")
    return '已撤回：' + ('，'.join(parts) if parts else '无可撤回改动') + '。'


@automation_bp.route('/automation/generations/<generation_id>/revert', methods=['POST'])
def revert_generation(generation_id):
    generation = _get_project_generation(generation_id)
    if not generation:
        return jsonify({'error': 'Generation not found'}), 404
    if generation.status in ('pending', 'queued', 'running') or generation.process_id:
        return jsonify({'error': '任务正在进行中，无法撤回。请先停止任务。'}), 409
    if generation.commit_status == 'reverted':
        return jsonify({'error': '本批次改动已撤回，无需重复操作。'}), 409
    data = request.get_json(silent=True) or {}
    force = bool(data.get('force'))
    try:
        config = json.loads(generation.config_snapshot or '{}')
    except (TypeError, ValueError):
        return jsonify({'error': '任务配置无效，无法定位工作区。'}), 409
    try:
        files = json.loads(generation.files or '[]')
    except (TypeError, ValueError):
        files = []
    committed = generation.commit_status == 'committed' and bool(generation.commit_hash)
    if not committed and not files:
        return jsonify({'error': '没有可撤回的改动记录。'}), 409
    specs_path, plan_path = _generation_artifact_paths(generation, config)

    runner = OpenCodeRunner(current_app.config)
    lock = None
    file_lock = None
    try:
        _, workspace = runner.resolve_workspace(config.get('workspace_path'))
        runner.validate_workspace(workspace)
        lock = runner._workspace_lock(workspace)
        file_lock = runner._acquire_file_lock(workspace)
        result = runner.revert_files(
            workspace,
            files,
            specs_path,
            plan_path,
            commit_hash=generation.commit_hash if committed else None,
            force=force
        )
    except (ValueError, OSError, RuntimeError, subprocess.SubprocessError) as exc:
        return jsonify({'error': f'撤回失败：{exc}'}), 409
    finally:
        if file_lock:
            runner._release_file_lock(file_lock, f'launcher:{os.getpid()}')
        if lock:
            lock.release()

    if result.get('drifted') and not force:
        return jsonify({
            'error': '部分文件在生成后被手动修改过，撤回会覆盖这些改动。',
            'require_force': True,
            'drifted': result['drifted'],
            'preview': result.get('preview', {})
        }), 409

    generation.commit_status = 'reverted'
    generation.updated_at = datetime.utcnow()
    try:
        events = json.loads(generation.event_log or '[]')
    except (TypeError, ValueError):
        events = []
    events.append({
        'sequence': (generation.event_cursor or 0) + 1,
        'stage': generation.stage,
        'event_type': 'reverted',
        'message': _revert_summary(result),
        'created_at': datetime.utcnow().isoformat()
    })
    generation.event_cursor = (generation.event_cursor or 0) + 1
    generation.event_log = json.dumps(events, ensure_ascii=False)
    db.session.commit()
    return jsonify({'success': True, 'result': result, 'generation': generation.to_dict()}), 200


@automation_bp.route('/automation/generations/<generation_id>/download', methods=['GET'])
def download_generation(generation_id):
    generation = AutomationGeneration.query.get(generation_id)
    project_id = request.args.get('project_id')
    if not generation or generation.status != 'completed' or generation.project_id != project_id:
        return jsonify({'error': 'Completed generation not found'}), 404
    archive_key = generation.run_key or generation.id
    path = Path(current_app.config['EXPORT_FOLDER']) / f'automation_{archive_key}.zip'
    if not path.exists():
        return jsonify({'error': 'Generated archive not found'}), 404
    return send_file(path, as_attachment=True, download_name=path.name)
