import json
import uuid
from datetime import datetime

from app.models.database import db


class RecordingGeneration(db.Model):
    """录制生成的记录。与 automation_generations 完全独立：表、接口、回滚逻辑都不共用。"""
    __tablename__ = 'recording_generations'

    id = db.Column(db.String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    workspace = db.Column(db.String(1000), nullable=False)
    target_path = db.Column(db.String(500), nullable=False)
    framework = db.Column(db.String(50), nullable=False)
    title = db.Column(db.String(200))
    model = db.Column(db.String(200))
    # generated：已写入工作区，未提交；committed：已提交；reverted：已回滚
    status = db.Column(db.String(20), nullable=False, default='generated')
    original_existed = db.Column(db.Boolean, nullable=False, default=False)
    # 生成前目标文件的内容（base64），用于未提交时回滚
    original_content = db.Column(db.Text)
    # 生成后写入的内容指纹，用于判断文件在生成后是否又被改动
    generated_sha256 = db.Column(db.String(64), nullable=False)
    commit_hash = db.Column(db.String(64))
    commit_message = db.Column(db.String(500))
    step_summary = db.Column(db.Text)
    reply = db.Column(db.Text)
    # 平台在任务书之外写入/复用的共享库（JSON 数组）：任务书里看不到，但目录里有。
    platform_files = db.Column(db.Text)
    # 这次生成真正改动的文件（工作区相对路径 JSON 数组）：导出生成包时一起带走。
    changed_files = db.Column(db.Text)
    # 平台辅助文件（.autocase 定位资源/辅助库/滑块模型）生成前内容与生成后指纹（JSON）。
    platform_backups = db.Column(db.Text)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    updated_at = db.Column(db.DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    def to_dict(self):
        try:
            steps = json.loads(self.step_summary or '[]')
        except ValueError:
            steps = []
        try:
            platform_files = json.loads(self.platform_files or '[]')
        except ValueError:
            platform_files = []
        return {
            'id': self.id,
            'workspace': self.workspace,
            'target_path': self.target_path,
            'framework': self.framework,
            'title': self.title,
            'model': self.model,
            'status': self.status,
            'commit_hash': self.commit_hash,
            'commit_message': self.commit_message,
            'steps': steps,
            'platform_files': platform_files,
            'created_at': _iso(self.created_at),
            'updated_at': _iso(self.updated_at),
        }


def _iso(value):
    """库里存的是 naive UTC，必须带 Z 再给前端。

    不带时区标记时浏览器会把 '2026-12-03T10:56:28' 当成本地时间，
    北京时间就整整早 8 小时——生成记录列表里「10:56 生成」其实是 18:56。
    录制存档（recording_draft）早就这么处理了，这里跟上。
    """
    return value.isoformat() + 'Z' if value else None
