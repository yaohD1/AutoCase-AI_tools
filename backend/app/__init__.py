import os
import json
import subprocess
from flask import Flask, jsonify, request, send_from_directory
from datetime import datetime
from flask_cors import CORS
from sqlalchemy import or_
from app.config import Config
from app.models.database import init_db

def _mount_frontend(app, dist_dir=None):
    """把 frontend/dist 也挂在同一个端口上。

    开发时前端跑 Vite（5173），后端只出接口；打包版里没有 Node，必须由 Flask 把
    构建产物一起发出去，否则双击启动后打开 http://127.0.0.1:5050 只有一张 404。
    找不到 dist 就什么都不做——开发和单元测试环境的行为一个字都不变。

    路由是 history 模式（createWebHistory），所以 /recording/runs 这种前端路由在
    刷新时也要回 index.html；只有 /api 前缀才返回真正的 404，否则前端拿到的是一张
    被当成 JSON 解析的 HTML，报错信息会变得莫名其妙。

    dist_dir 只为测试留口：单测要造一份假的 dist，不能依赖仓库里有没有构建过。
    """
    if dist_dir:
        dist = os.path.abspath(str(dist_dir))
    else:
        root = os.path.dirname(os.path.dirname(app.root_path))  # backend/app -> 项目根
        dist = os.path.abspath(os.path.join(root, 'frontend', 'dist'))
    if not os.path.isfile(os.path.join(dist, 'index.html')):
        return False

    @app.route('/', defaults={'path': ''})
    @app.route('/<path:path>')
    def frontend_assets(path):
        if path == 'api' or path.startswith('api/'):
            return jsonify({'error': '接口不存在：/%s' % path}), 404
        target = os.path.abspath(os.path.join(dist, path))
        # 切的是文件而不是目录，且必须还在 dist 里：挡住 ../ 读走仓库里的其它文件。
        if path and os.path.commonpath([target, dist]) == dist and os.path.isfile(target):
            return send_from_directory(dist, path.replace('\\', '/'))
        return send_from_directory(dist, 'index.html')

    return True


def create_app():
    app = Flask(__name__)
    app.config.from_object(Config)
    # 数据库地址必须在每次 create_app 时重新读：Config 的类属性在 import 那一刻就固化了，
    # 而测试是「先 import app、后设 DATABASE_URL」——多个测试文件一起跑时，后设的那个
    # 不会生效，接下来一句 db.drop_all() 打到的就是真实库。2026-11-24 就是这样清过一次。
    database_url = os.environ.get('DATABASE_URL')
    if database_url:
        app.config['SQLALCHEMY_DATABASE_URI'] = database_url

    CORS(app)
    init_db(app)
    with app.app_context():
        from app.models import AutomationGeneration, db
        stale = AutomationGeneration.query.filter(or_(
            AutomationGeneration.status.in_(['pending', 'running']),
            AutomationGeneration.status.in_(['failed', 'interrupted']) & AutomationGeneration.process_id.isnot(None)
        )).all()
        from app.services.opencode_runner import OpenCodeRunner
        runner = OpenCodeRunner(app.config)
        for generation in stale:
            terminated = True
            process_id = generation.process_id
            if generation.process_id:
                expected_workspace = None
                try:
                    config_snapshot = json.loads(generation.config_snapshot or '{}')
                    _, expected_workspace = runner.resolve_workspace(config_snapshot.get('workspace_path'))
                except (OSError, TypeError, ValueError, json.JSONDecodeError):
                    pass
                if expected_workspace and runner._live_backend_parent(process_id):
                    continue
                try:
                    terminated = bool(expected_workspace) and runner.terminate_pid(
                        process_id, expected_workspace, app.config.get('OPENCODE_BIN')
                    )
                except (OSError, subprocess.SubprocessError):
                    app.logger.exception('Failed to terminate stale automation process: %s', process_id)
                    terminated = False
                if terminated and expected_workspace:
                    lock_path = expected_workspace / '.autocase' / 'generation.lock'
                    try:
                        owner = lock_path.read_text(encoding='ascii').strip()
                    except OSError:
                        owner = ''
                    if owner == f'opencode:{generation.process_id}':
                        runner._release_file_lock(lock_path, owner)
            else:
                expected_workspace = None
                try:
                    config_snapshot = json.loads(generation.config_snapshot or '{}')
                    _, expected_workspace = runner.resolve_workspace(config_snapshot.get('workspace_path'))
                    lock_path = expected_workspace / '.autocase' / 'generation.lock'
                    owner = lock_path.read_text(encoding='ascii').strip()
                    if owner.startswith('opencode:'):
                        process_id = int(owner.split(':', 1)[1])
                        terminated = runner.terminate_pid(process_id, expected_workspace, app.config.get('OPENCODE_BIN'))
                        if terminated:
                            runner._release_file_lock(lock_path, owner)
                    else:
                        terminated = not owner
                except (OSError, TypeError, ValueError, json.JSONDecodeError):
                    terminated = False
            generation.status = 'interrupted'
            generation.stage = 'interrupted'
            generation.error = '服务重启导致 Agent 任务中断'
            if not terminated:
                generation.error += '；残留进程未确认结束，将在下次启动时继续清理'
            generation.completed_at = datetime.utcnow()
            generation.updated_at = datetime.utcnow()
            if terminated:
                generation.process_id = None
            elif process_id:
                generation.process_id = process_id
            try:
                events = json.loads(generation.event_log or '[]')
            except (TypeError, ValueError):
                events = []
            events.append({
                'sequence': (generation.event_cursor or 0) + 1,
                'stage': 'interrupted',
                'event_type': 'interrupted',
                'message': generation.error,
                'created_at': datetime.utcnow().isoformat()
            })
            generation.event_cursor = (generation.event_cursor or 0) + 1
            generation.event_log = json.dumps(events[-500:], ensure_ascii=False)
        if stale:
            db.session.commit()

        # 「执行测试」的运行线程也活在这个进程里：重启后 DB 里会留下 running，
        # 界面永远显示「执行中」，停止按钮也杀不到东西。启动时统一收尾。
        from app.services.recording import runner as test_runner
        interrupted = test_runner.reconcile_interrupted()
        if interrupted:
            app.logger.warning('已把 %d 条中断的测试运行标记为 error', interrupted)
    
    from app.routes.upload import upload_bp
    from app.routes.testcase import testcase_bp
    from app.routes.export import export_bp
    from app.routes.models import models_bp
    from app.routes.sprint import sprint_bp
    from app.routes.knowledge import knowledge_bp
    from app.routes.automation import automation_bp
    from app.routes.recording import recording_bp
    from app.routes.browse import browse_bp
    from app.routes.testrun import testrun_bp

    app.register_blueprint(upload_bp, url_prefix='/api')
    app.register_blueprint(testcase_bp, url_prefix='/api')
    app.register_blueprint(export_bp, url_prefix='/api')
    app.register_blueprint(models_bp, url_prefix='/api')
    app.register_blueprint(sprint_bp, url_prefix='/api')
    app.register_blueprint(knowledge_bp, url_prefix='/api')
    app.register_blueprint(automation_bp, url_prefix='/api')
    app.register_blueprint(recording_bp, url_prefix='/api')
    app.register_blueprint(browse_bp, url_prefix='/api')
    app.register_blueprint(testrun_bp, url_prefix='/api')

    @app.errorhandler(Exception)
    def handle_unexpected_error(error):
        """未捕获异常一律回 JSON。

        默认的 500 是一张 HTML 错误页，前端 axios 拿不到任何文字，只能显示
        "Request failed with status code 500"，真正的原因（比如工作区检查失败）就被吞掉了。
        非 /api 的请求保持 Flask 原样（静态资源等）。
        """
        from werkzeug.exceptions import HTTPException
        if isinstance(error, HTTPException):
            return error
        if not request.path.startswith('/api'):
            return 'Internal Server Error', 500
        app.logger.exception('Unhandled error on %s %s', request.method, request.path)
        return jsonify({
            'error': '服务器内部错误：%s' % (error,),
            'details': [],
        }), 500

    # 放在最后：先让 blueprint 抢到 /api 的规则，剩下的路径才轮到静态文件。
    _mount_frontend(app)
    return app
