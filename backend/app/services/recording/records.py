"""录制生成的记录：预览、提交、回滚。

只服务于录制生成，数据在 recording_generations 表里，不读写 automation_generations。
提交与回滚只针对记录里的那一个目标文件；文件在生成后被改动时拒绝操作，不静默覆盖。
"""
import base64
import hashlib
import io
import json
import posixpath
import re
import subprocess
import time
import zipfile
from datetime import datetime
from pathlib import Path, PurePosixPath

from app.models import db
from app.models.recording_generation import RecordingGeneration

GIT_TIMEOUT = 60
PREVIEW_LIMIT = 20000
MAX_MESSAGE = 500


class RecordError(Exception):
    pass


def _sha(data):
    return hashlib.sha256(data).hexdigest()


def _target(record):
    return Path(record.workspace) / record.target_path


def _summary(steps):
    return [{'no': s.get('no'), 'type': s.get('type'), 'text': s.get('text'), 'value': s.get('value')}
            for s in steps]


def create(workspace, target_path, framework, title, model, original, generated, steps, reply,
           status='generated', platform_files=None, changed_files=None, platform_backups=None):
    """original / generated 为字节内容；original 为 None 表示生成前文件不存在。

    status='failed' 用于「写了一半就失败」的场景：这时没有可信的 generated 内容，
    但 original 仍然要留下来，否则覆盖掉的旧文件就再也拿不回来了。
    platform_files 是平台自己写/复用的共享库，任务书里没有，但目录里有。
    """
    record = RecordingGeneration(
        workspace=str(Path(workspace).resolve()),
        target_path=target_path,
        framework=framework,
        title=title,
        model=model,
        status=status,
        original_existed=original is not None,
        original_content=base64.b64encode(original).decode('ascii') if original is not None else None,
        # 字段是 NOT NULL，失败记录没有可信的写入内容，存空串表示「这条没有生成结果」。
        generated_sha256=_sha(generated) if generated is not None else '',
        step_summary=json.dumps(_summary(steps), ensure_ascii=False),
        reply=reply or '',
        platform_files=json.dumps(platform_files or [], ensure_ascii=False),
        changed_files=json.dumps(changed_files or [], ensure_ascii=False),
        platform_backups=json.dumps(platform_backups or {}, ensure_ascii=False),
    )
    db.session.add(record)
    db.session.commit()
    return record


def _current_bytes(record):
    path = _target(record)
    return path.read_bytes() if path.is_file() else None


def _ensure_unchanged(record):
    current = _current_bytes(record)
    if current is None or _sha(current) != record.generated_sha256:
        raise RecordError('目标文件在生成后已被改动或删除，请先确认后再提交或回滚')


def _git(workspace, args, timeout=GIT_TIMEOUT, check=True):
    result = subprocess.run(
        ['git', '-C', str(workspace), *args],
        capture_output=True, text=True, encoding='utf-8', errors='replace', timeout=timeout,
    )
    if check and result.returncode != 0:
        detail = (result.stderr or result.stdout or '').strip()[-400:]
        raise RecordError('git %s 失败：%s' % (args[0], detail))
    return result


def preview(record):
    current = _current_bytes(record)
    text = current.decode('utf-8', errors='replace') if current is not None else ''
    if record.status == 'failed' or not record.generated_sha256:
        changed = current is not None
    else:
        changed = current is None or _sha(current) != record.generated_sha256
    try:
        platform_files = json.loads(record.platform_files or '[]')
    except ValueError:
        platform_files = []
    return {
        'content': text[:PREVIEW_LIMIT],
        'truncated': len(text) > PREVIEW_LIMIT,
        'file_exists': current is not None,
        'changed_since_generation': changed,
        'reply': record.reply or '',
        'platform_files': platform_files,
    }


def _restore_original(record):
    target = _target(record)
    if record.original_existed:
        target.write_bytes(base64.b64decode(record.original_content))
    elif target.is_file():
        target.unlink()


def commit(record, message):
    if record.status != 'generated':
        raise RecordError('只有未提交的记录可以提交')
    message = (message or '').strip()
    if not message:
        raise RecordError('提交说明不能为空')
    if len(message) > MAX_MESSAGE:
        raise RecordError('提交说明过长')
    _ensure_unchanged(record)
    workspace = record.workspace
    if _git(workspace, ['rev-parse', '--is-inside-work-tree'], check=False).stdout.strip() != 'true':
        raise RecordError('工作区不是 Git 仓库，无法提交')
    if not _git(workspace, ['status', '--porcelain', '--', record.target_path]).stdout.strip():
        raise RecordError('目标文件没有可提交的变化')
    _git(workspace, ['add', '--', record.target_path])
    _git(workspace, ['commit', '--only', '-m', message, '--', record.target_path], timeout=120)
    head = _git(workspace, ['rev-parse', 'HEAD']).stdout.strip()
    record.status = 'committed'
    record.commit_hash = head
    record.commit_message = message
    db.session.commit()
    return record


def _revert_platform_files(record):
    """回滚本次生成写过的平台辅助文件（.autocase 定位资源/辅助库/滑块模型）。

    只在当前文件仍是这次生成写出来的内容（sha256 等于生成后指纹）时才恢复：
    - 生成前不存在 → 删除这次新建的文件，避免留下无用资源/库；
    - 生成前存在 → 写回生成前内容，避免留下这次追加的定位变量。
    生成后又被别的生成或手工改过的文件跳过，不覆盖新内容；返回 {restored, deleted, skipped}。
    """
    report = {'restored': [], 'deleted': [], 'skipped': []}
    try:
        backups = json.loads(getattr(record, 'platform_backups', None) or '{}')
    except ValueError:
        backups = {}
    if not isinstance(backups, dict) or not backups:
        return report
    root = Path(record.workspace).resolve()
    for rel, info in backups.items():
        if not isinstance(info, dict):
            continue
        rel = _workspace_rel(record.target_path, rel)
        if not rel:
            report['skipped'].append(str(rel))
            continue
        path = (root / rel).resolve()
        try:
            path.relative_to(root)
        except ValueError:
            report['skipped'].append(rel)
            continue
        try:
            current = path.read_bytes() if path.is_file() else None
            current_sha = _sha(current) if current is not None else None
            if current_sha != info.get('after'):
                report['skipped'].append(rel)
                continue
            before = info.get('before')
            if before is None:
                if path.is_file():
                    path.unlink()
                report['deleted'].append(rel)
            else:
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(base64.b64decode(before))
                report['restored'].append(rel)
        except (OSError, ValueError):
            report['skipped'].append(rel)
    return report


def revert(record):
    if record.status == 'generated':
        _ensure_unchanged(record)
        _restore_original(record)
    elif record.status == 'failed':
        # 写入失败的记录：文件可能只写了一半，也可能根本没写。这时不校验哈希——
        # 用户要的就是「把原来的东西还回来」，多校验反而把唯一的救命通道堵死。
        _restore_original(record)
    elif record.status == 'committed':
        if not record.commit_hash:
            raise RecordError('记录缺少提交哈希，无法回滚')
        result = _git(record.workspace, ['revert', '--no-edit', record.commit_hash], check=False, timeout=120)
        if result.returncode != 0:
            _git(record.workspace, ['revert', '--abort'], check=False)
            detail = (result.stderr or result.stdout or '').strip()[-400:]
            raise RecordError('git revert 失败，已取消：%s' % detail)
    else:
        raise RecordError('该记录已回滚')
    # 脚本本体恢复成功后，一并回滚这次生成写入的平台文件，避免 .autocase 里残留无用代码。
    record._platform_revert = _revert_platform_files(record)
    record.status = 'reverted'
    db.session.commit()
    return record


# ---- 导出生成包：把这次生成写出的文件按工作区相对路径打成一个 zip ----
#
# 家里生成、公司覆盖的场景：用户不想一条条找脚本和 .autocase 下的资源/库。
# 包里只放这次生成真正碰过的文件（脚本本体 + 平台辅助文件 + 越界改动），
# 解压到目标工作区根目录即可覆盖同名文件。共享定位资源文件覆盖前要提醒备份。

PACKAGE_KIND = 'autocase.generation.package'
PACKAGE_VERSION = 1
MAX_PACKAGE_BYTES = 100 * 1024 * 1024
_UNSAFE_NAME = re.compile(r'[\\/:*?"<>|\r\n\t]+')


def _norm_rel(rel):
    return str(rel or '').strip().replace('\\', '/')


def _workspace_rel(target_path, rel):
    """把平台文件路径统一成工作区相对路径。

    platform_files 有两种基准：定位资源文件是工作区相对的
    （`.autocase/locators/...`），RF 的共享库/滑块模型是相对用例目录的
    （`../../../../.autocase/libraries/...`）。导出包里必须统一成工作区相对路径，
    否则解压覆盖会写到工作区外面去。
    """
    text = _norm_rel(rel)
    if not text:
        return None
    if text.startswith('../') or text == '..':
        base = PurePosixPath(_norm_rel(target_path)).parent
        text = posixpath.normpath(str(base / text))
    else:
        text = posixpath.normpath(text)
    if (not text or text in ('.', '..') or text.startswith('../') or text.startswith('/')
            or re.match(r'^[A-Za-z]:', text)):
        return None
    return text


def _package_entries(record):
    """这次生成涉及的文件：[(工作区相对路径, 角色)]，按顺序去重。"""
    target_rel = _workspace_rel(record.target_path, record.target_path)
    entries = []
    seen = set()

    def add(rel, role):
        rel = _workspace_rel(record.target_path, rel)
        if not rel or rel in seen:
            return
        seen.add(rel)
        entries.append((rel, role))

    if target_rel:
        add(target_rel, 'target')
    try:
        platform_files = json.loads(record.platform_files or '[]')
    except ValueError:
        platform_files = []
    for item in platform_files or []:
        rel = item.get('path') if isinstance(item, dict) else item
        role = 'locator' if '/locators/' in _norm_rel(rel) else 'platform'
        add(rel, role)
    try:
        changed = json.loads(getattr(record, 'changed_files', None) or '[]')
    except ValueError:
        changed = []
    for rel in changed or []:
        add(rel, 'changed')
    return entries


def _safe_existing(workspace, rel):
    root = Path(workspace).resolve()
    path = (root / rel).resolve()
    try:
        path.relative_to(root)
    except ValueError:
        return None
    return path if path.is_file() else None


def export_package(record):
    """返回 (zip 字节, 下载文件名)。

    目标文件（脚本）必须在；平台辅助文件/改动文件缺失时记进 manifest.missing，
    不因为一个共享库没落盘就让整个导出失败。
    """
    if record.status == 'failed':
        raise RecordError('这次生成失败了，没有可导出的生成包')
    workspace = Path(record.workspace)
    if not workspace.is_dir():
        raise RecordError('工作区目录不存在：%s' % record.workspace)

    files = []
    missing = []
    total = 0
    for rel, role in _package_entries(record):
        path = _safe_existing(workspace, rel)
        if path is None:
            if role == 'target':
                raise RecordError('目标文件不存在，无法导出：%s' % rel)
            missing.append(rel)
            continue
        try:
            data = path.read_bytes()
        except OSError as exc:
            if role == 'target':
                raise RecordError('读取目标文件失败：%s' % exc)
            missing.append(rel)
            continue
        total += len(data)
        if total > MAX_PACKAGE_BYTES:
            raise RecordError('生成包过大（超过 100MB），请检查这次改动的文件')
        files.append((rel, role, data))

    manifest = {
        'kind': PACKAGE_KIND,
        'version': PACKAGE_VERSION,
        'exported_at': datetime.utcnow().isoformat() + 'Z',
        'generation_id': record.id,
        'title': record.title,
        'framework': record.framework,
        'target_path': record.target_path,
        'usage': ('把压缩包解压到目标工作区根目录并覆盖同名文件即可；'
                  '.autocase/locators 下的定位资源文件是按目录共享的，覆盖前建议先备份。'),
        'files': [],
    }
    if missing:
        manifest['missing'] = missing
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, 'w', zipfile.ZIP_DEFLATED) as bundle:
        for rel, role, data in files:
            bundle.writestr(rel, data)
            manifest['files'].append({
                'path': rel,
                'role': role,
                'size': len(data),
                'sha256': _sha(data),
            })
        # 清单放进 .autocase/，不往工作区根目录多丢一个 manifest.json。
        bundle.writestr('.autocase/generation-package.json', json.dumps(manifest, ensure_ascii=False, indent=1))

    title = record.title or Path(record.target_path).stem
    safe = _UNSAFE_NAME.sub('_', str(title)).strip(' ._')[:60] or '生成包'
    stamp = time.strftime('%Y%m%d-%H%M')
    return buffer.getvalue(), 'AutoCase-生成包-%s-%s.zip' % (safe, stamp)
