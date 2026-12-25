"""执行测试的 HTTP 接口：枚举用例、发起运行、看进度与报告、下载失败截图。

运行是异步的（一次可能几百条用例、几分钟），所以这里只负责「建记录 + 起线程」，
前端按 `GET /runs/<id>` 轮询；进度走内存，结果落库。
"""
import logging
import time
from datetime import datetime
from pathlib import Path

from flask import Blueprint, Response, current_app, jsonify, request, send_file
from werkzeug.utils import secure_filename

from app.models import db
from app.models.project_memory import ProjectMemory
from app.models.recording_generation import RecordingGeneration
from app.models.test_run import TestRun
from app.services import debug_dock, debug_panel
from app.services.recording import chromedriver, debug_analysis, diagnose, report_html, runner, self_heal

testrun_bp = Blueprint('testrun', __name__)
logger = logging.getLogger(__name__)


def _workspace(value):
    """工作区必须落在 AUTOMATION_WORKSPACE_ROOT 内：这个接口会真的在磁盘上执行进程。"""
    configured = (current_app.config.get('AUTOMATION_WORKSPACE_ROOT') or '').strip()
    if not configured:
        raise runner.RunnerError('没有配置 AUTOMATION_WORKSPACE_ROOT，无法执行')
    root = Path(configured).expanduser().resolve()
    text = str(value or '').strip()
    if not text:
        raise runner.RunnerError('还没有选择工作区')
    candidate = Path(text).expanduser()
    target = (candidate if candidate.is_absolute() else root / candidate).resolve()
    if target != root and root not in target.parents:
        raise runner.RunnerError('工作区必须位于 AUTOMATION_WORKSPACE_ROOT（%s）内' % root.name)
    if not target.is_dir():
        raise runner.RunnerError('工作区不存在：%s' % text)
    return str(target)


@testrun_bp.route('/automation/testrun/cases', methods=['GET'])
def list_cases():
    """列出可执行用例。refresh=1 强制重新解析（默认缓存 2 分钟）。

    files=a.robot,b.robot 时只解析这几个文件：不读缓存、也不按目录约定扫描。
    生成完脚本立刻跳过来定位就用它——刚写出的文件既不在缓存里，也可能不在
    「测试用例层 / tests」这些约定目录下。
    """
    try:
        workspace = _workspace(request.args.get('workspace'))
        files = [item.strip() for item in (request.args.get('files') or '').split(',') if item.strip()]
        if files:
            data = runner.cases_in(workspace, files)
        else:
            data = runner.discover(workspace, force=request.args.get('refresh') in ('1', 'true'))
    except runner.RunnerError as exc:
        return jsonify({'error': str(exc)}), 400
    except Exception as exc:  # noqa: BLE001
        logger.exception('枚举用例失败')
        return jsonify({'error': '枚举用例失败：%s' % exc}), 500
    return jsonify({
        'workspace': data['root'],
        'framework': data['framework'],
        'note': data.get('note'),
        # 请求了但这些文件里没解析出用例：前端据此提示「重新扫描」，不当作整页失败。
        'missing': data.get('missing') or [],
        'cases': [
            {key: value for key, value in case.items() if not key.startswith('_')}
            for case in data['cases']
        ],
        'discovered_at': data.get('discovered_at') or time.time(),
    })


def _cached_drivers(chrome_version=None):
    """共享缓存里的驱动清单，附「是否匹配当前 Chrome」与「是否正在使用」。"""
    active = runner.active_driver_versions()
    chrome_major = chromedriver.major(chrome_version) if chrome_version is not None \
        else chromedriver.major(chromedriver.chrome_version())
    out = []
    for item in chromedriver.list_cached():
        row = dict(item)
        row['matches_chrome'] = bool(chrome_major and item.get('major') == chrome_major)
        row['in_use'] = item.get('version') in active
        out.append(row)
    return out


def _known_workspaces():
    """已知工作区候选：工作区根目录下的直接子目录 + 数据库里出现过的绝对路径。"""
    found = []
    seen = set()

    def add(value):
        text = str(value or '').strip()
        if not text:
            return
        key = text.replace('\\', '/').rstrip('/').lower()
        if key in seen:
            return
        seen.add(key)
        found.append(text)

    configured = (current_app.config.get('AUTOMATION_WORKSPACE_ROOT') or '').strip()
    if configured:
        root = Path(configured).expanduser()
        try:
            if root.is_dir():
                for child in sorted(root.iterdir(), key=lambda item: item.name.lower()):
                    if child.is_dir() and not child.name.startswith('.'):
                        add(str(child))
        except OSError:
            pass
    try:
        for model in (TestRun, RecordingGeneration, ProjectMemory):
            for (value,) in db.session.query(model.workspace).distinct().all():
                add(value)
    except Exception:  # noqa: BLE001 - 库读不到时退化为只扫根目录
        db.session.rollback()
    return found


def _repo_root():
    """AutoCase 自己的仓库根目录：里面的试跑目录（如 .tmp）不该当成用户项目展示。"""
    return Path(__file__).resolve().parents[3]


def _robot_workspaces():
    """数据库里记录过的 Robot 项目工作区（跑过用例 / 生成过录制脚本 / 学过画像）。"""
    found = []
    seen = set()
    try:
        for model in (ProjectMemory, TestRun, RecordingGeneration):
            rows = db.session.query(model.workspace).filter(
                model.framework == 'robot-selenium').distinct().all()
            for (value,) in rows:
                text = str(value or '').strip()
                if not text:
                    continue
                key = text.replace('\\', '/').rstrip('/').lower()
                if key in seen:
                    continue
                seen.add(key)
                found.append(text)
    except Exception:  # noqa: BLE001 - 库读不到时退化为空列表
        db.session.rollback()
    return found


def _project_drivers(chrome_version, extra_workspace=None):
    """各 Robot 项目的驱动对照（只读展示，不修改项目文件）。

    列表 = 自带 tools/chromedriver.exe 的已知工作区 + 数据库里记录过的 Robot 项目
    + 当前执行页打开的工作区。没有自带驱动的项目也列出来（has_driver=False），
    这样「不匹配 / 缺少驱动」能在项目这一行直接看到并下载。
    """
    chrome_major = chromedriver.major(chrome_version) if chrome_version \
        else chromedriver.major(chromedriver.chrome_version())
    repo = _repo_root()
    candidates = []
    seen = set()

    def add(value, always=False):
        text = str(value or '').strip()
        if not text:
            return
        target = Path(text).expanduser()
        try:
            resolved = target.resolve()
        except OSError:
            return
        if not resolved.is_dir():
            return
        key = str(resolved).replace('\\', '/').rstrip('/').lower()
        if key in seen:
            return
        if not always:
            try:
                if resolved == repo or repo in resolved.parents:
                    return
            except OSError:
                pass
        seen.add(key)
        candidates.append(str(resolved))

    for workspace in _known_workspaces():
        try:
            if chromedriver.project_driver(workspace) is None:
                continue
        except Exception:  # noqa: BLE001
            continue
        add(workspace, always=True)
    for workspace in _robot_workspaces():
        add(workspace)
    if extra_workspace:
        add(extra_workspace, always=True)

    rows = []
    for workspace in candidates:
        try:
            info = chromedriver.project_driver_info(workspace)
        except Exception:  # noqa: BLE001 - 单个目录读失败不影响其它项目
            continue
        has_driver = bool(info)
        row = dict(info) if info else {'workspace': workspace, 'path': '', 'version': ''}
        row['project'] = Path(workspace).name or workspace
        row['major'] = chromedriver.major(row.get('version')) or ''
        row['matches_chrome'] = bool(chrome_major and row['major'] == chrome_major)
        row['has_driver'] = has_driver
        rows.append(row)
    rows.sort(key=lambda row: ((row.get('project') or '').lower(), row.get('workspace') or ''))
    return rows


@testrun_bp.route('/automation/drivers', methods=['GET'])
def list_drivers():
    """驱动管理：共享缓存里的驱动（可删除）+ 各 Robot 项目的驱动对照（只读）。

    `workspace` 可选：执行测试页跳过来时带上当前项目，保证它出现在列表里。
    """
    chrome = chromedriver.chrome_version() or ''
    chrome_major = chromedriver.major(chrome)
    active = sorted(runner.active_driver_versions())
    try:
        root = str(chromedriver.cache_root())
    except Exception:  # noqa: BLE001
        root = ''
    cached = _cached_drivers(chrome)
    matched_cache = next((item for item in cached if item.get('matches_chrome')), None)
    extra_workspace = ''
    raw_workspace = str(request.args.get('workspace') or '').strip()
    if raw_workspace:
        try:
            extra_workspace = _workspace(raw_workspace)
        except runner.RunnerError:
            extra_workspace = ''
    projects = _project_drivers(chrome, extra_workspace=extra_workspace)
    for row in projects:
        if row.get('matches_chrome'):
            row['use_source'] = 'project'
            row['use_version'] = row.get('version') or ''
            row['use_path'] = row.get('path') or ''
        elif matched_cache:
            row['use_source'] = 'cache'
            row['use_version'] = matched_cache.get('version') or ''
            row['use_path'] = matched_cache.get('path') or ''
        else:
            row['use_source'] = 'missing'
            row['use_version'] = ''
            row['use_path'] = ''
    return jsonify({
        'chrome_version': chrome,
        'chrome_major': chrome_major or '',
        'cache_root': root,
        'drivers': cached,
        'project_drivers': projects,
        'matched_cache_version': (matched_cache or {}).get('version') or '',
        'active_versions': active,
    }), 200


@testrun_bp.route('/automation/drivers/<version>', methods=['DELETE'])
def delete_driver(version):
    """删除共享缓存里某个版本的驱动；正在被运行中的任务使用或文件被占用时拒绝。"""
    text = str(version or '').strip()
    try:
        chromedriver.cache_driver_path(text)
    except RuntimeError as exc:
        return jsonify({'error': str(exc)}), 400
    if text in runner.active_driver_versions():
        return jsonify({'error': '该驱动正在被运行中的任务使用，请等任务结束后再删除'}), 409
    try:
        removed = chromedriver.delete_cached(text)
    except RuntimeError as exc:
        message = str(exc)
        status = 404 if '没有这个版本' in message else 409
        return jsonify({'error': message}), status
    return jsonify({'ok': True, 'removed_version': removed.get('version') or text}), 200


@testrun_bp.route('/automation/testrun/driver', methods=['GET'])
def driver_status():
    """当前工作区的 Chrome / chromedriver 版本对照。只读、不联网、不写盘。

    执行测试页用它决定：要不要在点「执行所选用例」/「调试执行」前提醒版本不匹配。
    真正下载复用 /automation/recording/driver/download。
    """
    from app.services.recording import detect

    try:
        workspace = _workspace(request.args.get('workspace'))
    except runner.RunnerError as exc:
        return jsonify({'error': str(exc)}), 400
    chrome = detect.chrome_env(workspace)
    return jsonify({
        'workspace': workspace,
        'chrome': chrome,
        'drivers': _cached_drivers(chrome.get('chrome_version') or ''),
    }), 200


@testrun_bp.route('/automation/testrun/runs', methods=['GET'])
def list_runs():
    workspace = request.args.get('workspace')
    query = TestRun.query
    if workspace:
        try:
            query = query.filter_by(workspace=_workspace(workspace))
        except runner.RunnerError as exc:
            return jsonify({'error': str(exc)}), 400
    limit = min(int(request.args.get('limit') or 20), 100)
    runs = query.order_by(TestRun.started_at.desc()).limit(limit).all()
    return jsonify({'runs': [run.to_dict(with_results=False) for run in runs]})


@testrun_bp.route('/automation/testrun/debug', methods=['POST'])
def start_debug_run():
    """起一次调试执行：跑**生成好的脚本**，每一步停下来等人放行。

    和 `/runs` 的区别：那个是一口气跑完出报告；这个是把过程摊开，能暂停、单步，
    失败时浏览器留在现场。所以只接受一条用例——一份步骤表只装得下一条。
    """
    body = request.get_json(silent=True) or {}
    try:
        run = runner.start(current_app._get_current_object(), _workspace(body.get('workspace')),
                           body.get('cases') or [],
                           framework=(body.get('framework') or '').strip() or None,
                           debug={'mode': body.get('mode') or 'pause'},
                           driver_version=(body.get('driver_version') or '').strip() or None)
    except runner.RunnerError as exc:
        return jsonify({'error': str(exc)}), 400
    except Exception as exc:  # noqa: BLE001
        logger.exception('发起调试执行失败')
        return jsonify({'error': '发起调试执行失败：%s' % exc}), 500
    return jsonify(dict(runner.debug_state(run.id), run_id=run.id)), 201


@testrun_bp.route('/automation/testrun/debug/<run_id>', methods=['GET'])
def get_debug_run(run_id):
    try:
        return jsonify(runner.debug_state(run_id))
    except runner.RunnerError as exc:
        return jsonify({'error': str(exc)}), 404


@testrun_bp.route('/automation/testrun/debug/<run_id>/control', methods=['POST'])
def control_debug_run(run_id):
    body = request.get_json(silent=True) or {}
    action = (body.get('action') or '').strip()
    if action == 'stop':
        # 停止直接杀进程：listener 可能正挂在闸门上，让它自己走到下一个检查点
        # 要等一步的执行时间，一个卡住的 Wait Until 就是十几秒。
        stopped = runner.stop(run_id)
        return jsonify({'stopped': bool(stopped), 'status': 'stopped'}), 200
    try:
        return jsonify(runner.debug_control(run_id, action))
    except runner.RunnerError as exc:
        return jsonify({'error': str(exc)}), 400


@testrun_bp.route('/automation/testrun/debug/<run_id>/dock', methods=['POST'])
def debug_dock_window(run_id):
    """调试拼接：被测浏览器摆左 62%，调试栏贴右。

    可以反复调：脚本里的 `Maximize Browser Window` 会把窗口撑满、把拼接冲掉，
    前端在轮询里每秒调一次，偏离了就摆回来；已经摆正时这里不做任何 Win32 调用，
    不会跟用户手动拖窗口打架。失败回 200 + found=false，不在调试页弹红字。
    """
    body = request.get_json(silent=True) or {}
    try:
        return jsonify(debug_dock.dock(run_id, body.get('ratio'),
                                     bool(body.get('collapsed')),
                                     bool(body.get('raise')))), 200
    except Exception as exc:  # noqa: BLE001
        logger.exception('调试拼接摆位失败')
        return jsonify({'supported': False, 'found': False, 'panel': False,
                        'error': '窗口操作失败：%s' % exc}), 200


@testrun_bp.route('/automation/testrun/debug/<run_id>/panel', methods=['POST'])
def open_debug_panel(run_id):
    """开调试栏窗口（--app 无壳浏览器），拼接的右半边。

    由后端开而不是前端 window.open：普通弹窗自带标签栏和地址栏，拼起来中间会横着
    一条浏览器外壳；后端开还能在调试结束时把进程和临时 profile 一起收掉。
    """
    body = request.get_json(silent=True) or {}
    try:
        return jsonify(debug_panel.open_window(run_id, body.get('url'))), 200
    except Exception as exc:  # noqa: BLE001
        logger.exception('打开调试栏窗口失败')
        return jsonify({'supported': False, 'found': False,
                        'error': '窗口启动失败：%s' % exc}), 200


@testrun_bp.route('/automation/testrun/debug/<run_id>/panel/close', methods=['POST'])
def close_debug_panel(run_id):
    try:
        return jsonify(debug_panel.close(run_id)), 200
    except Exception:  # noqa: BLE001 - 收尾失败不该挡住退出
        logger.exception('关闭调试栏窗口失败')
        return jsonify({'found': False}), 200


@testrun_bp.route('/automation/testrun/debug/<run_id>/panel/rebind', methods=['POST'])
def rebind_debug_panel(run_id):
    """调试栏窗口原地换绑到新一轮调试（在调试栏里点「重新开始」时用）。"""
    body = request.get_json(silent=True) or {}
    try:
        return jsonify(debug_panel.rebind(body.get('from'), run_id)), 200
    except Exception:  # noqa: BLE001
        logger.exception('换绑调试栏窗口失败')
        return jsonify({'found': False}), 200


@testrun_bp.route('/automation/testrun/debug/<run_id>/undock', methods=['POST'])
def debug_undock_window(run_id):
    """退出拼接：被测浏览器放回最大化（它本来就是最大化的）。"""
    try:
        return jsonify(debug_dock.undock(run_id)), 200
    except Exception as exc:  # noqa: BLE001
        logger.exception('退出调试拼接失败')
        return jsonify({'supported': False, 'found': False,
                        'error': '窗口操作失败：%s' % exc}), 200


@testrun_bp.route('/automation/testrun/debug/<run_id>/pick', methods=['POST'])
def pick_debug_run(run_id):
    """开始 / 结束在调试现场拾取元素定位（只取候选，不改脚本）。"""
    body = request.get_json(silent=True) or {}
    action = (body.get('action') or 'start').strip()
    try:
        return jsonify(runner.debug_pick(run_id, action))
    except runner.RunnerError as exc:
        return jsonify({'error': str(exc)}), 400


@testrun_bp.route('/automation/testrun/debug/<run_id>/preview', methods=['POST'])
def preview_debug_locator(run_id):
    """悬停定位候选时，让调试现场在被测页面上用红框圈出命中的元素（只画框，不改页面）。"""
    body = request.get_json(silent=True) or {}
    try:
        return jsonify(runner.debug_preview(run_id, body.get('locator') or ''))
    except runner.RunnerError as exc:
        return jsonify({'error': str(exc)}), 400


@testrun_bp.route('/automation/testrun/debug/<run_id>/breaks', methods=['POST'])
def set_debug_breaks(run_id):
    """整体替换断点集合。前端每次增删都把完整列表发上来，不做增量——
    增量在「连点两下」时会丢事件，而断点是用户能直接看见的东西，丢了很困惑。"""
    body = request.get_json(silent=True) or {}
    try:
        return jsonify(runner.debug_set_breaks(run_id, body.get('steps') or []))
    except runner.RunnerError as exc:
        return jsonify({'error': str(exc)}), 400


@testrun_bp.route('/automation/testrun/debug/<run_id>/apply-fix', methods=['POST'])
def apply_debug_fix(run_id):
    """执行 AI 分析里的第 index 条结构化改法（带备份 + 语法校验写回文件）。"""
    body = request.get_json(silent=True) or {}
    try:
        data = runner.debug_apply_fix(run_id, body.get('index'))
    except runner.RunnerError as exc:
        return jsonify({'error': str(exc)}), getattr(exc, 'status', 400)
    except Exception as exc:  # noqa: BLE001
        logger.exception('执行 AI 改法失败')
        return jsonify({'error': '执行改法失败：%s' % exc}), 500
    return jsonify(data)


@testrun_bp.route('/automation/testrun/debug/<run_id>/revert-fix', methods=['POST'])
def revert_debug_fix(run_id):
    """撤销一条已经执行的 AI 改法：按备份把文件还原回去。"""
    body = request.get_json(silent=True) or {}
    try:
        data = runner.debug_revert_fix(run_id, body.get('index'))
    except runner.RunnerError as exc:
        return jsonify({'error': str(exc)}), getattr(exc, 'status', 400)
    except Exception as exc:  # noqa: BLE001
        logger.exception('撤销 AI 改法失败')
        return jsonify({'error': '撤销改法失败：%s' % exc}), 500
    return jsonify(data)


@testrun_bp.route('/automation/testrun/debug/<run_id>/fix-tasks', methods=['POST'])
def create_fix_task(run_id):
    """生成自愈任务书（只读，不改文件）：真实 diff + 验证方式 + 风险标记。"""
    body = request.get_json(silent=True) or {}
    try:
        data = self_heal.create_task(run_id, body.get('index'), body.get('note') or '')
    except runner.RunnerError as exc:
        return jsonify({'error': str(exc)}), getattr(exc, 'status', 400)
    except Exception as exc:  # noqa: BLE001
        logger.exception('生成自愈任务书失败')
        return jsonify({'error': '生成任务书失败：%s' % exc}), 500
    return jsonify(data), 201


@testrun_bp.route('/automation/testrun/debug/<run_id>/fix-tasks', methods=['GET'])
def list_fix_tasks(run_id):
    """这次调试的全部任务书（前端刷新后据此恢复进度显示）。"""
    try:
        return jsonify({'items': self_heal.list_tasks(run_id)})
    except Exception as exc:  # noqa: BLE001
        logger.exception('读取自愈任务列表失败')
        return jsonify({'error': '读取任务列表失败：%s' % exc}), 500


@testrun_bp.route('/automation/testrun/debug/<run_id>/fix-tasks/<task_id>', methods=['GET'])
def get_fix_task(run_id, task_id):
    try:
        task = self_heal.get_task(run_id, task_id)
    except Exception as exc:  # noqa: BLE001
        logger.exception('读取自愈任务失败')
        return jsonify({'error': '读取任务失败：%s' % exc}), 500
    if not task:
        return jsonify({'error': '任务书不存在'}), 404
    return jsonify(task)


@testrun_bp.route('/automation/testrun/debug/<run_id>/fix-tasks/<task_id>/start', methods=['POST'])
def start_fix_task(run_id, task_id):
    """用户确认任务书后启动自愈 agent：备份 → 应用 → 审查 → 重跑验证 → 定稿/修订/回滚。"""
    try:
        data = self_heal.start_task(current_app._get_current_object(), run_id, task_id)
    except runner.RunnerError as exc:
        return jsonify({'error': str(exc)}), getattr(exc, 'status', 400)
    except Exception as exc:  # noqa: BLE001
        logger.exception('启动自愈任务失败')
        return jsonify({'error': '启动自愈任务失败：%s' % exc}), 500
    return jsonify(data), 202


@testrun_bp.route('/automation/testrun/debug/<run_id>/fix-tasks/<task_id>/cancel', methods=['POST'])
def cancel_fix_task(run_id, task_id):
    """放弃任务书，或取消正在跑的修复并回滚。"""
    try:
        data = self_heal.cancel_task(run_id, task_id)
    except runner.RunnerError as exc:
        return jsonify({'error': str(exc)}), getattr(exc, 'status', 400)
    except Exception as exc:  # noqa: BLE001
        logger.exception('取消自愈任务失败')
        return jsonify({'error': '取消自愈任务失败：%s' % exc}), 500
    return jsonify(data), 202


@testrun_bp.route('/automation/testrun/debug/<run_id>/fix-tasks/<task_id>/rollback', methods=['POST'])
def rollback_fix_task(run_id, task_id):
    """手动撤销：已定稿 / 已应用未验证的任务恢复到修改前。"""
    try:
        data = self_heal.rollback_task(run_id, task_id)
    except runner.RunnerError as exc:
        return jsonify({'error': str(exc)}), getattr(exc, 'status', 400)
    except Exception as exc:  # noqa: BLE001
        logger.exception('撤销自愈任务失败')
        return jsonify({'error': '撤销自愈任务失败：%s' % exc}), 500
    return jsonify(data)


@testrun_bp.route('/automation/testrun/debug/<run_id>/fix-tasks/<task_id>/continue', methods=['POST'])
def continue_fix_task(run_id, task_id):
    """用户决定继续修新失败：AI 根据 residual failure 生成新的 draft 任务书（只读，不执行）。"""
    body = request.get_json(silent=True) or {}
    try:
        data = self_heal.continue_task(current_app._get_current_object(), run_id, task_id, body.get('note') or '')
    except runner.RunnerError as exc:
        return jsonify({'error': str(exc)}), getattr(exc, 'status', 400)
    except Exception as exc:  # noqa: BLE001
        logger.exception('生成后续自愈任务书失败')
        return jsonify({'error': '生成后续任务书失败：%s' % exc}), 500
    return jsonify(data), 201


@testrun_bp.route('/automation/testrun/debug/<run_id>/fix-tasks/from-requirement', methods=['POST'])
def create_fix_task_from_requirement(run_id):
    """用户自己写修复需求 → AI 生成 draft 任务书（只读，不执行）。"""
    body = request.get_json(silent=True) or {}
    try:
        data = self_heal.create_task_from_request(
            current_app._get_current_object(), run_id, body.get('requirement') or '')
    except runner.RunnerError as exc:
        return jsonify({'error': str(exc)}), getattr(exc, 'status', 400)
    except Exception as exc:  # noqa: BLE001
        logger.exception('按需求生成任务书失败')
        return jsonify({'error': '按需求生成任务书失败：%s' % exc}), 500
    # 纯查信息的问题只回 answer，不落任务书。
    return jsonify(data), (200 if data.get('answer') and not data.get('id') else 201)


@testrun_bp.route('/automation/testrun/debug/<run_id>/analyze', methods=['POST'])
def analyze_debug_run(run_id):
    """让 AI 分析「这一行为什么挂」。

    只读：产出结论和改法，**不写脚本**。调试现场还活着时，模型可以调只读页面工具
    （find_elements / get_candidates / check_locator）查真实页面并现场验证定位，
    再据此给出定位补丁；现场已关、没有工具时只能看截图，不许编 XPath。
    异步：一条几十秒，接口立刻回 202；结果跟着 /debug/<run_id> 的轮询带回去。
    """
    body = request.get_json(silent=True) or {}
    model = (body.get('model') or '').strip() or None
    try:
        data = debug_analysis.start(current_app._get_current_object(), run_id, model)
    except debug_analysis.AnalyzeError as exc:
        return jsonify({'error': str(exc)}), 400
    except Exception as exc:  # noqa: BLE001
        logger.exception('发起调试失败分析失败')
        return jsonify({'error': '发起分析失败：%s' % exc}), 500
    return jsonify(data), 202


@testrun_bp.route('/automation/testrun/runs', methods=['POST'])
def create_run():
    body = request.get_json(silent=True) or {}
    try:
        workspace = _workspace(body.get('workspace'))
        run = runner.start(current_app._get_current_object(), workspace, body.get('cases') or [],
                           framework=(body.get('framework') or '').strip() or None,
                           driver_version=(body.get('driver_version') or '').strip() or None)
    except runner.RunnerError as exc:
        return jsonify({'error': str(exc)}), 400
    except Exception as exc:  # noqa: BLE001
        logger.exception('发起执行失败')
        return jsonify({'error': '发起执行失败：%s' % exc}), 500
    data = run.to_dict(with_results=False)
    data['progress'] = runner.progress(run.id)
    return jsonify(data), 201


@testrun_bp.route('/automation/testrun/runs/<run_id>', methods=['GET'])
def get_run(run_id):
    run = db.session.get(TestRun, run_id)
    if run is None:
        return jsonify({'error': '运行记录不存在'}), 404
    # 调试失败被强杀时 output.xml 收不全，老记录的结果行可能空着：
    # 失败现场还在就从 state.json 补一条，别让报告一直是「有失败但 0/0/0/0」。
    runner.backfill_failed_row(run)
    data = run.to_dict()
    data['progress'] = runner.progress(run.id)
    return jsonify(data)


@testrun_bp.route('/automation/testrun/runs/<run_id>/stop', methods=['POST'])
def stop_run(run_id):
    run = db.session.get(TestRun, run_id)
    if run is None:
        return jsonify({'error': '运行记录不存在'}), 404
    stopped = runner.stop(run_id)
    if not stopped and run.status == 'running':
        # 进程已经不在了（后端重启过、或线程崩了），记录却还挂着 running：
        # 这时「停止」就是替它收尾，否则界面永远停在「执行中」，谁也关不掉。
        run.status = 'stopped'
        run.finished_at = run.finished_at or datetime.utcnow()
        # 进程已经没了，算不出真实耗时；留 0（界面显示「—」），别编一个出来。
        run.error = run.error or '这次运行已被中断，没有结果'
        db.session.commit()
    # 进程可能刚好自己结束了：这时 stop 返回 False，但状态本来就该是「跑完了」，
    # 不该回一个 409 让用户以为操作失败。
    return jsonify({'stopped': bool(stopped), 'status': run.status})


@testrun_bp.route('/automation/testrun/runs/<run_id>/diagnose', methods=['POST'])
def diagnose_run(run_id):
    """让 AI 对失败用例做一次初步诊断。

    只读：产出原因和改法，**不写脚本**。实测模型给的定位补丁跑起来仍然失败
    （它从截图看得见文字，看不见 DOM），所以写回这件事不在这一层做。

    异步：一条 20～45 秒，HTTP 请求扛不住；返回 202，前端轮询 run 详情拿结果。
    """
    run = db.session.get(TestRun, run_id)
    if run is None:
        return jsonify({'error': '运行记录不存在'}), 404
    body = request.get_json(silent=True) or {}
    indexes = body.get('indexes')
    if indexes is not None and not isinstance(indexes, list):
        return jsonify({'error': 'indexes 必须是数组'}), 400
    try:
        data = diagnose.start(current_app._get_current_object(), run_id, indexes)
    except diagnose.DiagnoseError as exc:
        return jsonify({'error': str(exc)}), 400
    except Exception as exc:  # noqa: BLE001
        logger.exception('发起诊断失败')
        return jsonify({'error': '发起诊断失败：%s' % exc}), 500
    return jsonify(data), 202


@testrun_bp.route('/automation/testrun/runs/<run_id>/artifact', methods=['GET'])
def get_artifact(run_id):
    run = db.session.get(TestRun, run_id)
    if run is None:
        return jsonify({'error': '运行记录不存在'}), 404
    try:
        path = runner.artifact_path(run, request.args.get('path'))
    except runner.RunnerError as exc:
        return jsonify({'error': str(exc)}), 400
    # secure_filename 会把中文名清空，这里只用来挡下载头里的异常字符，实际读取仍走校验过的绝对路径。
    name = secure_filename(path.name) or 'artifact%s' % path.suffix
    return send_file(str(path), as_attachment=False, download_name=name)


@testrun_bp.route('/automation/testrun/source', methods=['GET'])
def get_source():
    """读一个用例脚本的源码，给执行页右侧的代码视图。

    和执行无关的纯读取：不落库、不改文件。失败用 RunnerError.status 区分
    404（文件没了）和 400（路径非法），前端据此换文案。
    """
    try:
        workspace = _workspace(request.args.get('workspace'))
        data = runner.source_of(workspace, request.args.get('path'))
    except runner.RunnerError as exc:
        return jsonify({'error': str(exc)}), getattr(exc, 'status', 400)
    except Exception as exc:  # noqa: BLE001
        logger.exception('读取源码失败')
        return jsonify({'error': '读取源码失败：%s' % exc}), 500
    return jsonify(data)


@testrun_bp.route('/automation/testrun/source', methods=['PUT'])
def put_source():
    """把调试页改过的内容写回脚本。

    三步都在这一个请求里做完：语法校验（用项目自己的解释器跑 `--dryrun`）→
    备份 → 落盘。校验不通过时磁盘上的文件一个字节都没动，所以前端拿到 400
    就说明「没改上」，不需要再回滚一次。

    执行中的调试拒绝写入：suite 早就解析进内存了，改文件不会影响这一轮，
    只会让人以为改了就生效。要改就先暂停或停止。
    """
    body = request.get_json(silent=True) or {}
    try:
        workspace = _workspace(body.get('workspace'))
        if runner.debug_running(body.get('run_id')):
            raise runner.RunnerConflict('这次调试正在执行，先暂停或停止再改')
        data = runner.save_source(workspace, body.get('path'), body.get('content'),
                                  expect_mtime=body.get('mtime'),
                                  validate=body.get('validate', True))
    except runner.RunnerError as exc:
        return jsonify({'error': str(exc)}), getattr(exc, 'status', 400)
    except Exception as exc:  # noqa: BLE001
        logger.exception('保存源码失败')
        return jsonify({'error': '保存源码失败：%s' % exc}), 500
    return jsonify(data)


@testrun_bp.route('/automation/testrun/source/restore', methods=['POST'])
def restore_source():
    """把上一次保存前的版本放回去。调试时改坏了，这一下比手抄回去快。"""
    body = request.get_json(silent=True) or {}
    try:
        workspace = _workspace(body.get('workspace'))
        if runner.debug_running(body.get('run_id')):
            raise runner.RunnerConflict('这次调试正在执行，先暂停或停止再改')
        data = runner.restore_source(workspace, body.get('path'), body.get('name'))
    except runner.RunnerError as exc:
        return jsonify({'error': str(exc)}), getattr(exc, 'status', 400)
    except Exception as exc:  # noqa: BLE001
        logger.exception('恢复源码失败')
        return jsonify({'error': '恢复源码失败：%s' % exc}), 500
    return jsonify(data)


@testrun_bp.route('/automation/testrun/runs/<run_id>/export', methods=['GET'])
def export_run(run_id):
    """导出自包含 HTML：截图内联，双击即可看，不依赖项目自身报告。"""
    run = db.session.get(TestRun, run_id)
    if run is None:
        return jsonify({'error': '运行记录不存在'}), 404
    if run.status == 'running':
        return jsonify({'error': '运行还没结束，先等它跑完再导出'}), 409
    runner.backfill_failed_row(run)
    try:
        text = report_html.render(run)
    except Exception as exc:  # noqa: BLE001 - 导出失败不该把 500 变成白屏
        logger.exception('导出报告失败')
        return jsonify({'error': '导出报告失败：%s' % exc}), 500
    stamp = run.started_at.strftime('%Y%m%d-%H%M%S') if run.started_at else run_id[:8]
    response = Response(text, mimetype='text/html')
    response.headers['Content-Disposition'] = 'attachment; filename="autocase-report-%s.html"' % stamp
    return response
