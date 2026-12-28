from flask_sqlalchemy import SQLAlchemy
from flask import Flask
import sqlite3

db = SQLAlchemy()

def migrate_db(app: Flask):
    uri = app.config.get('SQLALCHEMY_DATABASE_URI', '')
    if not uri.startswith('sqlite:///'):
        return
    db_path = uri.replace('sqlite:///', '')
    try:
        conn = sqlite3.connect(db_path)
        cur = conn.cursor()
        cur.execute("PRAGMA table_info(images)")
        cols = [r[1] for r in cur.fetchall()]
        if 'original_name' not in cols:
            cur.execute("ALTER TABLE images ADD COLUMN original_name VARCHAR(255)")
        cur.execute("PRAGMA table_info(testcases)")
        cols = [r[1] for r in cur.fetchall()]
        if 'image_id' not in cols:
            cur.execute("ALTER TABLE testcases ADD COLUMN image_id VARCHAR(36)")
        cur.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='knowledge_files'")
        if not cur.fetchone():
            cur.execute("""CREATE TABLE knowledge_files (
                id VARCHAR(36) PRIMARY KEY,
                project_id VARCHAR(36) NOT NULL,
                filename VARCHAR(255) NOT NULL,
                original_name VARCHAR(255),
                file_path VARCHAR(500) NOT NULL,
                content TEXT,
                file_size INTEGER,
                created_at TIMESTAMP
            )""")
        cur.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='automation_configs'")
        if cur.fetchone():
            cur.execute("PRAGMA table_info(automation_configs)")
            cols = [r[1] for r in cur.fetchall()]
            for name, definition in (
                ('opencode_model', "VARCHAR(200) DEFAULT ''"),
                ('max_heal_attempts', 'INTEGER DEFAULT 3'),
                ('seed_file', "VARCHAR(255) DEFAULT 'tests/seed.spec.ts'")
            ):
                if name not in cols:
                    cur.execute(f"ALTER TABLE automation_configs ADD COLUMN {name} {definition}")
            cur.execute(
                "UPDATE automation_configs SET specs_path = 'autocase/tests' "
                "WHERE specs_path IS NULL OR specs_path = '' OR specs_path = 'tests'"
            )
        cur.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='automation_generations'")
        if cur.fetchone():
            cur.execute("PRAGMA table_info(automation_generations)")
            cols = [r[1] for r in cur.fetchall()]
            for name, definition in (
                ('stage', "VARCHAR(50) DEFAULT 'pending'"),
                ('run_key', 'VARCHAR(40)'),
                ('requirement', 'TEXT'),
                ('mode', "VARCHAR(20) DEFAULT 'requirement'"),
                ('event_log', 'TEXT'),
                ('test_result', 'TEXT'),
                ('heal_attempts', 'INTEGER DEFAULT 0'),
                ('heal_records', 'TEXT'),
                ('event_cursor', 'INTEGER DEFAULT 0'),
                ('artifact_index', 'TEXT'),
                ('commit_status', "VARCHAR(20) DEFAULT 'uncommitted'"),
                ('commit_hash', 'VARCHAR(80)'),
                ('commit_message', 'VARCHAR(500)'),
                ('committed_files', 'TEXT'),
                ('started_at', 'TIMESTAMP'),
                ('process_id', 'INTEGER'),
                ('updated_at', 'TIMESTAMP')
            ):
                if name not in cols:
                    cur.execute(f"ALTER TABLE automation_generations ADD COLUMN {name} {definition}")
        cur.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='project_memories'")
        if cur.fetchone():
            cur.execute("PRAGMA table_info(project_memories)")
            cols = [r[1] for r in cur.fetchall()]
            if 'map_md' not in cols:
                cur.execute("ALTER TABLE project_memories ADD COLUMN map_md TEXT")
        # 录制存档的后置处理：老库没有这一列，按需补。
        cur.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='recording_drafts'")
        if cur.fetchone():
            cur.execute("PRAGMA table_info(recording_drafts)")
            cols = [r[1] for r in cur.fetchall()]
            if 'teardown_json' not in cols:
                cur.execute("ALTER TABLE recording_drafts ADD COLUMN teardown_json TEXT")
            # 「只收拢步骤、不进动作库」的局部动作定义。它们不在 .autocase/actions.json
            # 里，存档不带一份，续录后那些调用就都成了「动作已删除」。
            if 'local_actions_json' not in cols:
                cur.execute("ALTER TABLE recording_drafts ADD COLUMN local_actions_json TEXT")
            # 分组名（id/name/desc）。成员靠步骤上的 group 字段，这张表只补名字；
            # 老存档没有这一列，读出来就是没有分组，不需要回填。
            if 'groups_json' not in cols:
                cur.execute("ALTER TABLE recording_drafts ADD COLUMN groups_json TEXT")
        # 执行测试的 AI 诊断结果：跟着某一次运行走，存成 JSON 列。
        cur.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='test_runs'")
        if cur.fetchone():
            cur.execute("PRAGMA table_info(test_runs)")
            cols = [r[1] for r in cur.fetchall()]
            if 'diagnoses_json' not in cols:
                cur.execute("ALTER TABLE test_runs ADD COLUMN diagnoses_json TEXT")
        # 生成时平台在任务书之外写的共享库：不记下来，记录页就只有 .robot，
        # 用户却在目录里看到 .autocase/，对不上账。
        cur.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='recording_generations'")
        if cur.fetchone():
            cur.execute("PRAGMA table_info(recording_generations)")
            cols = [r[1] for r in cur.fetchall()]
            if 'platform_files' not in cols:
                cur.execute("ALTER TABLE recording_generations ADD COLUMN platform_files TEXT")
            if 'changed_files' not in cols:
                cur.execute("ALTER TABLE recording_generations ADD COLUMN changed_files TEXT")
            if 'platform_backups' not in cols:
                cur.execute("ALTER TABLE recording_generations ADD COLUMN platform_backups TEXT")
        # 模型配置改由 opencode.models.json 提供，旧的纯 API 配置表直接丢掉。
        # 里面的数据是早期手填的、早已失效；留着只会让「到底哪份在生效」更难判断。
        cur.execute("DROP TABLE IF EXISTS ai_configs")
        conn.commit()
        conn.close()
    except Exception:
        pass

def init_db(app: Flask):
    db.init_app(app)
    migrate_db(app)
    with app.app_context():
        db.create_all()
