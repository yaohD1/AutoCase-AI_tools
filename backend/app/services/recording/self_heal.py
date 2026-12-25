# -*- coding: utf-8 -*-
"""自愈 Agent：任务书（只读）→ 备份 → 应用 → 风险审查（只提示）→ 重跑验证 → 定稿 / 有遗留 / 回滚。

分工：
  - 模型：出改法（AI 分析里已有的 patch / action）、独立审查 diff 并解释风险语句；
  - 代码：任务书组装、真实 diff、白名单、语法校验、备份与回滚、跑用例、判定；
  - 用户：确认任务书；重跑若暴露新失败，不再自动改，交给用户决定保留 / 撤销 / 继续生成新任务书。

任务落盘在 <debug 目录>/fix_tasks/<task_id>.json，baseline 在 <debug 目录>/fix_tasks/<task_id>/baseline/。
同一时刻只允许一个自愈任务在跑（runner 本身也只允许一个运行）。
"""
import difflib
import hashlib
import json
import logging
import os
import re
import shutil
import subprocess
import threading
import time
import uuid
from datetime import datetime
from pathlib import Path

from app.services.recording import debug_analysis, debug_context, runner

logger = logging.getLogger(__name__)

MAX_ATTEMPTS = 1  # 一份任务书只执行一次；重跑暴露新问题就停下交给用户，不再自动修订
VERIFY_TIMEOUT = 600
TASK_DEADLINE = 1800
REVISE_TIMEOUT = 300
REVIEW_TIMEOUT = 180
REQUEST_TIMEOUT = 300  # 按用户需求生成任务书的一次模型调用
POLL_INTERVAL = 1.0

ST_DRAFT = 'draft'
ST_RUNNING = 'running'
ST_PASSED = 'passed'
ST_ROLLED_BACK = 'rolled_back'
ST_CANCELLED = 'cancelled'
ST_UNVERIFIED = 'applied_unverified'
ST_FAILED = 'failed'
# 原问题已解决、修改已保留，但重跑用例仍被新的失败阻塞：不自动继续改，等用户决定。
ST_FIXED_BLOCKED = 'fixed_with_followup'
TERMINAL = (ST_PASSED, ST_ROLLED_BACK, ST_CANCELLED, ST_UNVERIFIED, ST_FAILED, ST_FIXED_BLOCKED)

_TASK_ID_RE = re.compile(r'^ft-[0-9a-f]{8}$')
_ASSERT_RE = re.compile(r'\b(Should\w*|Wait Until\w*)\b')
# 明确掩盖失败/跳过用例的语句：高风险，但只提示不拦截。
_BYPASS_RE = re.compile(r'(?:^|\s)(Skip If|Skip|Run Keyword And Ignore Error)(?:\s|$)')
_ACTIVE = set()
_LOCK = threading.Lock()

REVIEW_SYSTEM = (
    '你是自动化测试修复的独立审查者。给你一份任务书（根因、补充要求、声明的改动、验证方式）、'
    '这次修改的真实 diff（必要时附基线文件片段 baseline_files）和规则扫描出的风险语句 rule_risks。'
    '如果这次修改是动作型（actions 非空、diff 为空，例如安装库 / 复制文件），'
    '就按 actions 与 applied_actions 审查动作本身是否与任务书一致、是否合理。\n'
    '你的审查不会拦截执行，只作为「修改结论」里的风险提示和解释给用户看，由用户决定是否保留或撤销。\n'
    '只输出一个 JSON 对象：{"verdict": "approve" 或 "flag", '
    '"issues": ["问题，最多 3 条，每条不超过 60 字"], '
    '"risk_notes": [{"text": "对应的规则风险 text（原样抄）", '
    '"explanation": "为什么会这样改，结合本次失败说明，不超过 100 字", '
    '"safer": "更稳妥的替代写法或注意事项，不超过 80 字，没有就空串"}]}。\n'
    'verdict=flag 只在改动明显和本次失败无关、方向可疑，或有绕过失败嫌疑时使用。\n'
    'rule_risks 里的每一项都必须给出一条 risk_notes 解释原因；没有 rule_risks 时 risk_notes 给空数组。'
    '正常修定位/流程、和任务书一致就判 approve，issues 给空数组。不要复述 diff，不要输出 JSON 以外的内容。'
)

REVISE_SYSTEM = (
    '你是自动化测试修复 agent。上一次修改没有通过验证，请根据失败信息给出新的完整修改。\n'
    '输入 JSON：任务书（根因 root_cause、补充要求 note、验证标准 verify）、writable_files、'
    '基线文件原文 baseline_files（每行带行号 no）、之前的尝试 attempts（diff、审查意见、运行结果）、最新失败 last_failure。\n'
    '只输出一个 JSON 对象，二选一：\n'
    '  · 新的完整修改：{"patch": {"file": "相对路径", "edits": [...]}, "action": {...}, '
    '"verify": "可选，不超过 60 字"}。patch 和 action 按需给，可以只给一个，也可以同时给；'
    '每次尝试都会先回滚到基线重新开始，所以上次有效的修改（例如已经装好的库、复制好的文件）这次要一并给出；\n'
    '  · 判断修不好：{"give_up": true, "reason": "不超过 60 字"}。\n'
    'patch 的格式：edits 每项 {kind: "replace"|"insert", line, end_line?, before?, after, anchor?}；'
    'replace 的 before 必须和基线原文逐字一致（保留缩进和单元格间空格），after 是替换后的完整行；'
    'insert 在第 line 行之后插入 after（line=0 表示文件最前）。\n'
    '规则：\n'
    '- edits 的行号、before 永远相对「基线文件原文」：每次尝试都会从基线重新开始，不是在上一次的结果上改；\n'
    '- 只能改 writable_files 里的文件；\n'
    '- 不要删断言、不要加 Skip、不要用 Run Keyword And Ignore Error 吞错；\n'
    '- 依据 last_failure 的真实原因改：是定位失效就改定位，是等待/时序就改等待方式，是前置失败就改前置；\n'
    '- 没把握就 give_up，不要瞎编。'
)


FOLLOWUP_SYSTEM = (
    '你是自动化测试修复 agent。上一轮修复已经生效并保留（例如缺库已装上），但重跑用例被新的失败阻塞。'
    '请只针对这个新的失败给出一份新的修改建议，用于生成任务书（不会立即执行）。\n'
    '输入 JSON：parent_brief（上一轮任务书）、writable_files、current_files（当前磁盘原文，每行带行号，行号相对它）、'
    'previous_attempts（上一轮尝试记录）、remaining_failure（最新失败步骤和错误）。\n'
    '只输出一个 JSON 对象，二选一：\n'
    '  · {"label": "不超过 30 字，动词开头", "advice": "不超过 90 字", "root_cause": "不超过 100 字", '
    '"patch": {"file": "相对路径", "edits": [...]}, "action": {...}, "verify": "可选，不超过 60 字"}；'
    'patch 和 action 可以只给一个或同时给；\n'
    '  · 判断不适合自动修或没把握：{"give_up": true, "reason": "不超过 60 字"}。\n'
    'patch 的 edits 每项 {kind: "replace"|"insert", line, end_line?, before?, after, anchor?}；'
    'replace 的 before 必须和 current_files 原文逐字一致（保留缩进和单元格间空格），行号相对 current_files；'
    'insert 在第 line 行之后插入 after（line=0 表示文件最前）。\n'
    '规则：\n'
    '- 只能改 writable_files 里的文件；\n'
    '- 这是新问题的新任务书，不要重复上一轮已经生效的安装/复制/修改；\n'
    '- 不要删除断言、不要加 Skip 或用 Run Keyword And Ignore Error 吞错；\n'
    '- 没把握就 give_up，不要瞎编。'
)

REQUEST_SYSTEM = (
    '你是自动化测试修复 agent。用户看过 AI 分析后，自己写了一条修复需求；'
    '请把这条需求翻译成一份可执行的任务书（只读草案，用户确认后才会执行）。\n'
    '输入 JSON：requirement（用户需求原文）、case（用例名）、file（用例文件）、failed_step（失败步骤）、'
    'error（原始报错）、analysis（AI 之前给出的原因 cause / 报错含义 error_meaning / 依据 evidence / 改法 fixes，仅供参考）、'
    'writable_files（允许 patch.file 写的文件清单）、files（这些文件当前磁盘上的原文，每行带行号 no）、'
    'setup_keywords（用例 Suite/Test Setup、Teardown、Template 调用的关键字：setting / name / 定义文件 file / '
    '定义行 line / 正文 body / 正文引用的变量定义 variables，已顺着 Resource、Variables 导入追到定义文件）、'
    'previous_tasks（这次调试之前生成过的任务书摘要，可能为空）。\n'
    '只输出一个 JSON 对象，四选一：\n'
    '  · 用户在查信息、问问题，不需要改文件：{"answer": "不超过 200 字，直接用输入里的实际值和文件:行号回答"}；\n'
    '  · 能按需求改：{"label": "不超过 30 字，动词开头", "root_cause": "不超过 100 字：为什么这样改能解决这次失败", '
    '"advice": "不超过 90 字：改了什么、为什么", "evidence": ["最多 3 条，每条不超过 40 字，来自输入的事实"], '
    '"patch": {"file": "相对路径", "edits": [...]}, "action": {...}, "verify": "可选，不超过 60 字：怎么验证"}；'
    'patch 和 action 可以只给一个，也可以同时给；\n'
    '  · 需求太模糊、缺关键信息：{"clarify": "不超过 80 字，具体要用户补充什么"}；\n'
    '  · 这个需求做不了或明显不对：{"give_up": true, "reason": "不超过 60 字"}。\n'
    'patch 的格式：edits 每项 {kind: "replace"|"insert", line, end_line?, before?, after, anchor?}，最多 12 处；'
    'replace 的 before 必须和 files 里的原文逐字一致（保留缩进和单元格间空格），after 是替换后的完整行；'
    'insert 在第 line 行之后插入 after（line=0 表示文件最前）。\n'
    '规则：\n'
    '- 行号、before 永远相对 files 里的当前磁盘原文；\n'
    '- 只能改 writable_files 里的文件；需要装库或复制文件时用 action（install_library / copy_file）；\n'
    '- 用户问账号、密码、URL、变量值、某步调用了什么时，自己从 files / setup_keywords.body / '
    'setup_keywords.variables / analysis 依据里顺着找，直接引用实际值和 文件:行号 回答；'
    '输入材料已顺着 Resource / Variables 导入给出，不要回头要求用户补充文件，也不要对查信息类需求返回 clarify / give_up；\n'
    '- 用户需求是最高优先级，按用户说的方向改，不要擅自扩大范围，也不要改回 AI 分析里用户没采纳的那套改法；\n'
    '- 如果用户的要求会削弱校验或掩盖失败（例如删断言、加 Skip、忽略错误），照做，但要在 advice 里写清这样做的代价；'
    '风险会由审查单独提示给用户；\n'
    '- 依据 files 和报错写准确的 before/after，不要编造原文里没有的行；没把握就 clarify 或 give_up。'
)


class _Cancelled(Exception):
    pass


class _Deadline(Exception):
    pass


# ---------------------------------------------------------------- 小工具

def _now():
    return datetime.utcnow().isoformat(timespec='seconds')


def _read_json(path):
    try:
        with open(path, encoding='utf-8') as fh:
            data = json.load(fh)
        return data if isinstance(data, dict) else None
    except (OSError, ValueError):
        return None


def _write_json(path, data):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + '.tmp')
    with open(tmp, 'w', encoding='utf-8') as fh:
        json.dump(data, fh, ensure_ascii=False, indent=2)
    os.replace(str(tmp), str(path))


def _sha256_bytes(data):
    return hashlib.sha256(data).hexdigest()


def _sha256_file(path):
    try:
        return _sha256_bytes(Path(path).read_bytes())
    except OSError:
        return ''


def _inside_path(root, rel):
    """工作区内路径；越界/空返回 None。"""
    root = Path(root).resolve()
    target = (root / str(rel or '')).resolve()
    if target == root or root not in target.parents:
        return None
    return target


def _split_lines(text):
    lines = str(text or '').replace('\r\n', '\n').replace('\r', '\n').split('\n')
    if lines and lines[-1] == '':
        lines.pop()
    return lines


def _decode(raw):
    """和 runner.apply_patch 同一套解码（utf-8 / 带 BOM / 常见本地编码）。"""
    try:
        return runner._decode_source(raw)[0]
    except Exception:  # noqa: BLE001 - 解码失败退回 utf-8 容错
        return raw.decode('utf-8', errors='replace')


def _tasks_dir(folder):
    return Path(folder) / 'fix_tasks'


def _task_file(folder, task_id):
    return _tasks_dir(folder) / ('%s.json' % task_id)


def _task_dir(folder, task_id):
    return _tasks_dir(folder) / str(task_id)


def _baseline_dir(folder, task_id):
    return _task_dir(folder, task_id) / 'baseline'


def _cancel_marker(folder, task_id):
    return _task_dir(folder, task_id) / 'cancel'


def _cancel_requested(folder, task_id):
    return _cancel_marker(folder, task_id).exists()


def _check_cancel(folder, task_id):
    if _cancel_requested(folder, task_id):
        raise _Cancelled()


def _save_task(folder, task):
    _write_json(_task_file(folder, task['id']), task)


def _conflict_text(rb):
    items = ['%s（%s）' % (c.get('path') or '?', c.get('reason') or '')
             for c in (rb or {}).get('conflicts') or []]
    return '；'.join(items)[:300] or '未知原因'


def _close_attempt(attempt):
    attempt['finished_at'] = _now()


# ---------------------------------------------------------------- 任务书内容

def _patch_summary(patch):
    file = str(patch.get('file') or '')
    parts = []
    for edit in patch.get('edits') or []:
        try:
            line = int(edit.get('line'))
        except (TypeError, ValueError):
            continue
        after = str(edit.get('after') or '')
        after_n = len(after.split('\n')) if after else 0
        if edit.get('kind') == 'insert':
            parts.append('第 %d 行后插入 %d 行' % (line, after_n))
        else:
            end = int(edit.get('end_line') or line)
            if end == line:
                parts.append('第 %d 行改为 %d 行' % (line, after_n))
            else:
                parts.append('第 %d~%d 行改为 %d 行' % (line, end, after_n))
    return '%s：%s' % (file, '；'.join(parts[:6]) or '修改')


def _action_summary(action):
    kind = str(action.get('kind') or '')
    if kind == 'copy_file':
        return '复制 %s → %s' % (action.get('from') or '', action.get('to') or '')
    if kind == 'install_library':
        if action.get('source'):
            return '安装本地库 %s' % action.get('source')
        spec = str(action.get('name') or '')
        if action.get('version'):
            spec += '==' + str(action.get('version'))
        return '安装库 %s' % spec
    return kind


def _edited_text(text, patch):
    """把 patch 应用到内存里的原文（与 runner.apply_patch 同一套核对规则），返回改后文本。"""
    lines = _split_lines(text)
    edits = sorted(patch.get('edits') or [], key=lambda item: (
        int(item.get('line') or 0),
        0 if item.get('kind') == 'insert' else 1,
        int(item.get('end_line') or item.get('line') or 0)))
    spans = []
    for edit in edits:
        kind = str(edit.get('kind') or 'replace')
        try:
            line = int(edit.get('line'))
        except (TypeError, ValueError):
            raise runner.RunnerError('改法的行号不合法')
        if kind == 'replace':
            end_line = int(edit.get('end_line') or line)
            if line < 1 or end_line < line or end_line > len(lines):
                raise runner.RunnerConflict(
                    '第 %s 行已不在文件里（文件只有 %d 行），请重新分析' % (line, len(lines)))
            before = [runner._norm_text_line(item)
                      for item in str(edit.get('before') or '').replace('\r\n', '\n').split('\n')]
            actual = [runner._norm_text_line(item) for item in lines[line - 1:end_line]]
            if before != actual:
                raise runner.RunnerConflict(
                    '文件内容和分析时不一致（第 %s 行已变化），请重新分析' % line)
            after = str(edit.get('after') or '').replace('\r\n', '\n').replace('\r', '\n')
            spans.append((line - 1, end_line, after.split('\n') if after else []))
        elif kind == 'insert':
            if line < 0 or line > len(lines):
                raise runner.RunnerConflict(
                    '要在第 %s 行后插入，但文件只有 %d 行，请重新分析' % (line, len(lines)))
            anchor = edit.get('anchor')
            if anchor and line > 0 and runner._norm_text_line(anchor) != runner._norm_text_line(lines[line - 1]):
                raise runner.RunnerConflict(
                    '文件内容和分析时不一致（第 %s 行已变化），请重新分析' % line)
            after = str(edit.get('after') or '').replace('\r\n', '\n').replace('\r', '\n')
            spans.append((line, line, after.split('\n') if after else []))
        else:
            raise runner.RunnerError('不认识的修改方式：%s' % kind)
    new_lines = list(lines)
    for start, end, replacement in sorted(spans, key=lambda item: item[0], reverse=True):
        new_lines[start:end] = replacement
    return '\n'.join(new_lines)


def _unified_diff(old_text, new_text, rel):
    old_lines = _split_lines(old_text)
    new_lines = _split_lines(new_text)
    out = list(difflib.unified_diff(old_lines, new_lines, fromfile='a/' + rel, tofile='b/' + rel,
                                    lineterm='', n=3))
    added = sum(1 for line in out if line.startswith('+') and not line.startswith('+++'))
    removed = sum(1 for line in out if line.startswith('-') and not line.startswith('---'))
    return {'file': rel, 'unified': '\n'.join(out), 'added': added, 'removed': removed}


def _scan_diff(diffs):
    """风险扫描（只提示，不再阻断执行）。

    只扫删除断言/等待、Skip、Run Keyword And Ignore Error 这类可能掩盖失败的语句；
    新增 Sleep、放宽 timeout / 隐式等待不算风险：不扫描、不提示，也不交给 AI 解释。
    """
    flags = []
    for item in diffs or []:
        removed = []
        added = []
        for raw in (item.get('unified') or '').split('\n'):
            if raw.startswith('+++') or raw.startswith('---') or raw.startswith('@@'):
                continue
            if raw.startswith('-'):
                removed.append(raw)
            elif raw.startswith('+'):
                added.append(raw)
        added_texts = [raw[1:].strip() for raw in added]
        for raw in removed:
            text = raw[1:].strip()
            match = _ASSERT_RE.search(text)
            if not match:
                continue
            # 同一行只是改了参数（例如放宽 timeout）不算删除断言：新增行里还留着同一个关键字
            if any(match.group(0) in added_text for added_text in added_texts):
                continue
            flags.append({'level': 'danger', 'kind': 'removed_assert',
                          'text': '删除了断言/等待：%s' % text[:80], 'code': raw[:200]})
        for raw in added:
            text = raw[1:].strip()
            if not text:
                continue
            if _BYPASS_RE.search(text):
                flags.append({'level': 'danger', 'kind': 'bypass',
                              'text': '新增了可能绕过失败的语句：%s' % text[:80], 'code': raw[:200]})
    seen = set()
    out = []
    for item in flags:
        key = (item.get('text'), item.get('code'))
        if key in seen:
            continue
        seen.add(key)
        out.append(item)
    return out[:8]


def _norm_cmp(text):
    return ' '.join(str(text or '').split()).strip().lower()


def _extract_missing_modules(texts):
    """从根因/证据文字里抽取缺的模块名（如 `缺少 cv2`、`No module named 'cv2'`）。"""
    joined = ' '.join(str(t or '') for t in texts or [])
    found = []
    patterns = (
        r'缺少\s*[`\'"]?([A-Za-z_][A-Za-z0-9_.]*)',
        r'缺\s*[`\'"]?([A-Za-z_][A-Za-z0-9_.]*)',
        r'No module named\s*[`\'"]?([A-Za-z_][A-Za-z0-9_.]*)',
        r'ModuleNotFoundError[^A-Za-z_]*([A-Za-z_][A-Za-z0-9_.]*)',
    )
    for pattern in patterns:
        for m in re.finditer(pattern, joined, re.I):
            mod = m.group(1).strip().lower().rstrip('.')
            if mod and mod not in found:
                found.append(mod)
    return found[:6]


def _original_failure(state, analysis):
    """任务创建时记下原失败指纹，用来判断重跑后原问题是否已经消除。"""
    step_no = 0
    try:
        step_no = int(state.get('current') or 0)
    except (TypeError, ValueError):
        step_no = 0
    step_name = ''
    for item in state.get('steps') or []:
        if item.get('no') == step_no:
            step_name = str(item.get('name') or '')
            break
    texts = [analysis.get('cause') or ''] + list(analysis.get('evidence') or [])
    return {'step_no': step_no, 'step_name': step_name,
            'error': str(state.get('error') or '')[:500],
            'missing_modules': _extract_missing_modules(texts)}


def _residual_from_run(run):
    """从重跑结果里取给用户看的新失败摘要。"""
    if not isinstance(run, dict):
        return None
    step = run.get('failed_step')
    return {
        'run_id': str(run.get('run_id') or ''),
        'status': str(run.get('status') or ''),
        'failed_step': step if isinstance(step, dict) else None,
        'error': str(run.get('row_error') or run.get('error') or '')[:600],
        'row_error': str(run.get('row_error') or '')[:600],
        'run_error': str(run.get('error') or '')[:400],
        'elapsed': run.get('elapsed') or 0,
    }


def _looks_missing_library(text, modules):
    low = str(text or '').lower()
    if any(key in low for key in ('no module named', 'modulenotfounderror', 'importerror')):
        return True
    for mod in modules or []:
        low_mod = str(mod or '').lower()
        if low_mod and low_mod in low and any(key in low for key in ('module', 'import', 'missing', '缺少')):
            return True
    return False


def _failure_signature(text):
    """把错误文案归成可比较的失败指纹，避免只换了几个字就误判成「新问题」。"""
    low = str(text or '').lower()
    if any(key in low for key in ('no module named', 'modulenotfounderror', 'importerror')):
        modules = _extract_missing_modules([text])
        return ('missing_library', modules[0] if modules else '')
    if any(key in low for key in ('not found', '找不到', 'no such element', 'elementnotfound', 'element not found')):
        m = re.search(r"['\"]([^'\"]{4,})['\"]", str(text or ''))
        return ('element_not_found', m.group(1).strip().lower() if m else '')
    if 'timeout' in low or '超时' in low:
        return ('timeout', '')
    if any(key in low for key in ('should', 'assert', '断言', 'expected')):
        return ('assertion', _norm_cmp(text))
    return ('message', _norm_cmp(text))


def _classify_verification(task, run):
    """重跑失败但修改已经应用时，判断「原问题是否已经消除」。

    - 动作型任务（安装库 / 复制文件）：动作执行成功，且重跑错误不再是缺库/导入错误，
      就认为原问题已解决；重跑剩下的失败是新的阻塞。
    - 脚本 patch 任务：比较失败指纹；同一个元素找不到 / 同一条错误仍存在，算没修好；
      失败换成了另一个定位、另一类错误（如重名/断言/超时），才认为原问题已解决。
    """
    brief = task.get('brief') or {}
    changes = brief.get('changes') or []
    action_only = bool(changes) and all(
        ch.get('kind') in ('install_library', 'copy_file') for ch in changes)
    original = task.get('original_failure') or {}
    modules = list(original.get('missing_modules') or [])
    modules += _extract_missing_modules([brief.get('root_cause') or '', ' '.join(brief.get('evidence') or [])])
    new_text = str(run.get('row_error') or run.get('error') or '')
    if action_only:
        still_lib = _looks_missing_library(new_text, modules)
        return {'resolved': not still_lib, 'action_only': True,
                'reason': ('动作已执行，重跑错误不再是缺库/导入错误' if not still_lib
                           else '重跑仍然出现缺库/导入错误')}
    original_error = str(original.get('error') or '')
    old_sig = _failure_signature(original_error)
    new_sig = _failure_signature(new_text)
    if new_sig != old_sig:
        return {'resolved': True, 'action_only': False,
                'reason': '重跑失败已变成另一个问题（%s → %s）' % (old_sig[0], new_sig[0])}
    if old_sig[0] == 'element_not_found' and old_sig[1] and new_sig[1] and old_sig[1] != new_sig[1]:
        return {'resolved': True, 'action_only': False,
                'reason': '重跑找不到的是另一个定位元素'}
    return {'resolved': False, 'action_only': False,
            'reason': '重跑仍是同一类失败（%s）' % (old_sig[0],)}


def _brief_changes(root, state, analysis, fix):
    """把一条 AI 改法变成任务书里的 changes + 真实 diff + 风险标记。"""
    case_file = str(state.get('file') or '').replace('\\', '/')
    changes = []
    diffs = []
    risks = []
    patch = fix.get('patch')
    if patch:
        file = str(patch.get('file') or '').replace('\\', '/')
        allowed = set(analysis.get('writable_files') or [])
        if allowed and file not in allowed:
            raise runner.RunnerError('这条改法要改的文件不在本次分析的可写清单里：%s' % file)
        target = _inside_path(root, file)
        if target is None:
            raise runner.RunnerError('这条改法要改的文件不在工作区内：%s' % file)
        if not target.is_file():
            raise runner.RunnerNotFound('要改的文件不存在：%s' % file)
        old_text = _decode(target.read_bytes())
        new_text = _edited_text(old_text, patch)
        diffs = [_unified_diff(old_text, new_text, file)]
        changes = [{'kind': 'patch', 'file': file, 'edits': patch.get('edits') or [],
                    'summary': _patch_summary(patch)}]
        if case_file and file != case_file:
            risks.append({'level': 'warn',
                          'text': '改的是公共/资源文件 %s，可能影响引用它的其他用例' % file})
    else:
        action = fix.get('action') or {}
        summary = _action_summary(action)
        changes = [{'kind': action.get('kind'), 'action': action, 'summary': summary}]
        risks.append({'level': 'warn', 'text': '会改动工作区环境：%s' % summary})
    risks.extend(_scan_diff(diffs))
    return changes, diffs, risks[:8]


def _verify_plan(state, fix):
    file = str(state.get('file') or '').replace('\\', '/')
    title = str(state.get('test') or '')
    case_id = 'rf|%s|%s' % (file, title)
    step_no = 0
    try:
        step_no = int(state.get('current'))
    except (TypeError, ValueError):
        step_no = 0
    step_name = ''
    for item in state.get('steps') or []:
        if item.get('no') == step_no:
            step_name = str(item.get('name') or '')
            break
    if step_no > 0:
        expect = '第 %d 步%s通过，且用例「%s」整体通过' % (
            step_no, '「%s」' % step_name if step_name else '', title)
    else:
        expect = '用例「%s」整体通过' % title
    return {'case_id': case_id, 'case_title': title, 'expect': expect,
            'hint': str(fix.get('verify') or '').strip()[:120]}



# ---------------------------------------------------------------- 对外入口

def create_task(run_id, index, note=''):
    """生成任务书（只读，不改任何文件）。同一 fix 已有待确认的任务书就复用。"""
    folder = debug_analysis.folder_of(run_id)
    state = debug_analysis._read_state(folder)
    if not state:
        raise runner.RunnerNotFound('这次调试执行不存在或已被清理')
    analysis = debug_analysis.read_analysis(folder)
    if not analysis or analysis.get('status') != 'done':
        raise runner.RunnerError('还没有 AI 分析结果，先点「AI 分析」')
    fixes = analysis.get('fixes') or []
    try:
        idx = int(index)
    except (TypeError, ValueError):
        raise runner.RunnerError('改法序号不合法')
    if idx < 0 or idx >= len(fixes):
        raise runner.RunnerNotFound('找不到这条改法')
    fix = fixes[idx]
    if not isinstance(fix, dict) or not (fix.get('patch') or fix.get('action')):
        raise runner.RunnerError('这条改法只是建议，没有可以自动执行的修改')
    workspace = state.get('workspace') or ''
    if not workspace or not Path(workspace).is_dir():
        raise runner.RunnerError('这次调试没有记录工作区路径，无法生成任务书')
    root = Path(workspace).resolve()
    note = str(note or '').strip()[:500]

    for old in list_tasks(run_id):
        if old.get('fix_index') == idx and old.get('status') == ST_DRAFT:
            if note and note != (old.get('note') or ''):
                old['note'] = note
                _save_task(folder, old)
            return old

    changes, diffs, risks = _brief_changes(root, state, analysis, fix)
    brief = {
        'title': str(fix.get('label') or fix.get('advice') or '修复').strip()[:60],
        'advice': str(fix.get('advice') or '').strip()[:200],
        'root_cause': str(analysis.get('cause') or '').strip()[:400],
        'evidence': [str(x).strip()[:120] for x in (analysis.get('evidence') or []) if str(x).strip()][:3],
        'changes': changes,
        'diffs': diffs,
        'verify': _verify_plan(state, fix),
        'risks': risks,
        'rollback': '执行前自动备份原文件和环境快照；原问题未解决、取消或异常会自动回滚；修复已生效但出现新失败时会保留修改并交给你决定。',
    }
    task = {
        'id': 'ft-' + uuid.uuid4().hex[:8],
        'run_id': run_id,
        'fix_index': idx,
        'source': 'analysis',
        'parent_task_id': '',
        'status': ST_DRAFT,
        'created_at': _now(),
        'started_at': None,
        'finished_at': None,
        'elapsed': 0,
        'note': note,
        'model': '',
        'workspace': str(root),
        'case_file': str(state.get('file') or '').replace('\\', '/'),
        'case_title': str(state.get('test') or ''),
        'original_failure': _original_failure(state, analysis),
        'writable_files': list(analysis.get('writable_files') or []),
        'brief': brief,
        'progress': {'stage': ST_DRAFT, 'text': '任务书待确认', 'attempt': 0,
                     'max_attempts': MAX_ATTEMPTS, 'updated_at': _now(), 'elapsed': 0},
        'attempts': [],
        'result': None,
    }
    _save_task(folder, task)
    return task


def list_tasks(run_id):
    try:
        folder = debug_analysis.folder_of(run_id)
    except Exception:  # noqa: BLE001
        return []
    if not _tasks_dir(folder).is_dir():
        return []
    out = []
    for path in _tasks_dir(folder).glob('ft-*.json'):
        task = get_task(run_id, path.stem)
        if task:
            out.append(task)
    out.sort(key=lambda t: (t.get('created_at') or '', t.get('id') or ''))
    return out


def get_task(run_id, task_id):
    task_id = str(task_id or '')
    if not _TASK_ID_RE.match(task_id):
        return None
    folder = debug_analysis.folder_of(run_id)
    task = _read_json(_task_file(folder, task_id))
    if not task:
        return None
    task['cancel_requested'] = _cancel_requested(folder, task_id)
    if task.get('status') == ST_RUNNING:
        _recover_stale(folder, task)
    return task


def _recover_stale(folder, task):
    """状态还是 running 但进程里已经没有这个任务的线程（后端重启/线程异常退出）：按 baseline 收尾。"""
    task_id = task['id']
    with _LOCK:
        if task_id in _ACTIVE:
            return
    root = Path(task.get('workspace') or '')
    base = _baseline_dir(folder, task_id)
    manifest = _read_json(base / 'manifest.json')
    rb = {}
    if manifest:
        try:
            rb = _rollback(root, base, manifest, task)
        except Exception:  # noqa: BLE001
            logger.exception('中断任务回滚失败')
            rb = {'conflicts': [{'path': '', 'reason': '回滚失败'}]}
    task['status'] = ST_ROLLED_BACK if manifest else ST_FAILED
    task['finished_at'] = _now()
    task['progress'] = {'stage': 'done', 'text': '任务被中断，已回滚到修改前',
                        'attempt': len(task.get('attempts') or []), 'max_attempts': MAX_ATTEMPTS,
                        'updated_at': _now(), 'elapsed': task.get('elapsed') or 0}
    task['result'] = {
        'outcome': task['status'],
        'message': ('任务被中断（后端重启或线程异常），已自动回滚到修改前' if manifest
                    else '任务被中断（还没开始改文件）'),
        'rollback': rb,
    }
    _save_task(folder, task)


def _check_runner_idle(run_id):
    with runner._ACTIVE_LOCK:
        items = list(runner._ACTIVE.items())
    for rid, handle in items:
        if rid == run_id and getattr(handle, 'debug', None) is not None:
            continue  # 本次调试停在失败闸门上：验证运行开始时会顺手收掉它
        raise runner.RunnerConflict('已有一次运行在进行中，等它结束再执行修复')


def start_task(app, run_id, task_id):
    """用户确认后启动 agent 线程；只有 draft 能启动。"""
    folder = debug_analysis.folder_of(run_id)
    task = get_task(run_id, task_id)
    if not task:
        raise runner.RunnerNotFound('任务书不存在')
    if task.get('status') != ST_DRAFT:
        raise runner.RunnerConflict('这份任务书已经开始执行了')
    if runner.debug_running(run_id):
        raise runner.RunnerConflict('这次调试正在执行，先暂停或停止再修复')
    _check_runner_idle(run_id)
    with _LOCK:
        if _ACTIVE:
            raise runner.RunnerConflict('已有自愈任务在跑，等它结束')
        _ACTIVE.add(task['id'])
    task['status'] = ST_RUNNING
    task['started_at'] = _now()
    task['progress'] = {'stage': 'backup', 'text': '正在备份要改的文件…', 'attempt': 0,
                        'max_attempts': MAX_ATTEMPTS, 'updated_at': _now(), 'elapsed': 0}
    _save_task(folder, task)
    thread = threading.Thread(target=_worker_entry, args=(app, run_id, task['id']),
                              daemon=True, name='autocase-self-heal-%s' % task['id'])
    thread.start()
    return task


def cancel_task(run_id, task_id):
    folder = debug_analysis.folder_of(run_id)
    task = get_task(run_id, task_id)
    if not task:
        raise runner.RunnerNotFound('任务书不存在')
    status = task.get('status')
    if status == ST_DRAFT:
        task['status'] = ST_CANCELLED
        task['finished_at'] = _now()
        task['progress'] = {'stage': 'done', 'text': '已放弃任务书', 'attempt': 0,
                            'max_attempts': MAX_ATTEMPTS, 'updated_at': _now(), 'elapsed': 0}
        task['result'] = {'outcome': ST_CANCELLED, 'message': '已放弃任务书，没有改动任何文件'}
        _save_task(folder, task)
        return task
    if status == ST_RUNNING:
        marker = _cancel_marker(folder, task_id)
        marker.parent.mkdir(parents=True, exist_ok=True)
        marker.write_text('1', encoding='utf-8')
        task['cancel_requested'] = True
        task['progress'] = dict(task.get('progress') or {}, text='正在取消并回滚…')
        return task
    raise runner.RunnerConflict('任务已经结束，不需要取消')


def rollback_task(run_id, task_id):
    """手动撤销：已定稿 / 修复生效但有遗留 / 已应用未验证的任务恢复到 baseline。"""
    folder = debug_analysis.folder_of(run_id)
    task = get_task(run_id, task_id)
    if not task:
        raise runner.RunnerNotFound('任务书不存在')
    status = task.get('status')
    if status == ST_RUNNING:
        raise runner.RunnerConflict('任务正在执行，先点「取消并回滚」')
    if status not in (ST_PASSED, ST_UNVERIFIED, ST_FIXED_BLOCKED):
        raise runner.RunnerConflict('只有已定稿、修复已生效或未验证的任务需要撤销')
    root = Path(task.get('workspace') or '')
    base = _baseline_dir(folder, task_id)
    manifest = _read_json(base / 'manifest.json')
    if not manifest:
        raise runner.RunnerError('没有找到这次修复的备份清单，无法撤销')
    rb = _rollback(root, base, manifest, task)
    task['status'] = ST_ROLLED_BACK
    task['finished_at'] = _now()
    task['progress'] = {'stage': 'done', 'text': '已撤销修复，文件/环境恢复为修改前内容',
                        'attempt': len(task.get('attempts') or []), 'max_attempts': MAX_ATTEMPTS,
                        'updated_at': _now(), 'elapsed': task.get('elapsed') or 0}
    message = '已撤销这次修复，文件/环境恢复为修改前内容'
    if rb.get('conflicts'):
        message += '；有文件没回滚成功：%s' % _conflict_text(rb)
    task['result'] = {'outcome': ST_ROLLED_BACK, 'headline': '已撤销这次修复',
                      'summary': message, 'message': message, 'resolved': False,
                      'residual': None, 'review': None, 'risks': [], 'diffs': [],
                      'run_id': '', 'rollback': rb}
    _save_task(folder, task)
    return task


def _files_context(root, rels, limit=240, max_files=10, anchors=None):
    """把工作区里的文件读成 [{file, lines:[{no, text}]}]；长文件有锚点时取锚点附近的窗口。"""
    anchors = anchors or {}
    seen = set()
    out = []
    for rel in rels:
        rel = str(rel or '').replace('\\', '/')
        if not rel or rel in seen:
            continue
        seen.add(rel)
        target = _inside_path(root, rel)
        if target is None or not target.is_file():
            continue
        try:
            text = _decode(target.read_bytes())
        except OSError:
            continue
        lines = _split_lines(text)
        if len(lines) <= limit:
            picks = list(range(len(lines)))
        else:
            anchor = anchors.get(rel) or 0
            if anchor:
                start = max(0, min(len(lines) - limit, anchor - 1 - limit // 2))
                picks = list(range(start, start + limit))
            else:
                picks = list(range(limit))
        out.append({'file': rel, 'lines': [{'no': i + 1, 'text': lines[i]} for i in picks]})
        if len(out) >= max_files:
            break
    return out


def _current_files_context(root, task, limit=240):
    """读取当前磁盘上的文件原文，给「继续修复新问题」的模型当基线。"""
    allowed = []
    case_file = str(task.get('case_file') or '').replace('\\', '/')
    if case_file:
        allowed.append(case_file)
    for ch in (task.get('brief') or {}).get('changes') or []:
        rel = str(ch.get('file') or '').replace('\\', '/')
        if rel:
            allowed.append(rel)
    for rel in task.get('writable_files') or []:
        allowed.append(str(rel or '').replace('\\', '/'))
    return _files_context(root, allowed, limit=limit, max_files=10)


def _residual_text(residual):
    residual = residual or {}
    step = residual.get('failed_step') or {}
    parts = []
    if step.get('no'):
        parts.append('第 %s 步%s' % (step.get('no'), '「%s」' % step.get('name') if step.get('name') else ''))
    err = str(residual.get('error') or residual.get('run_error') or '').strip()
    if err:
        parts.append(err[:160])
    return ' · '.join(parts) or '重跑用例失败（没有更多错误信息）'


def continue_task(app, run_id, task_id, note=''):
    """用户决定继续修新失败时，生成一份新的 draft 任务书（只读，不改文件，不执行）。

    上一轮已生效的修改保留在当前磁盘上；新任务书以当前文件内容为基线，
    由 AI 根据 residual failure 给出新的 patch/action，再走正常的用户确认流程。
    """
    folder = debug_analysis.folder_of(run_id)
    task = get_task(run_id, task_id)
    if not task:
        raise runner.RunnerNotFound('任务书不存在')
    if task.get('status') != ST_FIXED_BLOCKED:
        raise runner.RunnerConflict('只有「修复已生效但仍有新失败」的任务可以继续生成任务书')
    note = str(note or '').strip()[:500]
    for old in list_tasks(run_id):
        if old.get('parent_task_id') == task['id'] and old.get('source') == 'followup' and old.get('status') == ST_DRAFT:
            if note and note != (old.get('note') or ''):
                old['note'] = note
                _save_task(folder, old)
            return old
    with _LOCK:
        if _ACTIVE:
            raise runner.RunnerConflict('已有自愈任务在跑，等它结束再生成新任务书')
    root = Path(task.get('workspace') or '')
    if not root.is_dir():
        raise runner.RunnerError('工作区不存在，无法生成后续任务书')
    residual = (task.get('result') or {}).get('residual') or {}
    if not residual:
        attempts = task.get('attempts') or []
        residual = _residual_from_run((attempts[-1].get('run') if attempts else {})) or {}
    if not residual:
        raise runner.RunnerError('没有记录到新的失败信息，无法生成后续任务书')
    model = _task_model(app, task)
    if not model:
        raise runner.RunnerError('没有可用的模型，无法为这个新失败生成任务书')
    brief = task.get('brief') or {}
    payload = {
        'parent_brief': {
            'title': brief.get('title') or '',
            'root_cause': brief.get('root_cause') or '',
            'advice': brief.get('advice') or '',
            'verify': (brief.get('verify') or {}).get('expect') or '',
            'changes': [c.get('summary') or '' for c in brief.get('changes') or []],
        },
        'writable_files': list(task.get('writable_files') or []),
        'current_files': _current_files_context(root, task),
        'previous_attempts': _attempts_digest(task),
        'remaining_failure': residual,
        'note': note or task.get('note') or '',
    }
    try:
        reply = _ask_model(app, model, FOLLOWUP_SYSTEM, payload, REVISE_TIMEOUT)
    except Exception as exc:  # noqa: BLE001
        raise runner.RunnerError('AI 生成后续任务书失败：%s' % str(exc)[:200])
    if not isinstance(reply, dict):
        raise runner.RunnerError('AI 后续任务书回复不是 JSON 对象')
    if reply.get('give_up'):
        raise runner.RunnerError('AI 判断这个新问题不适合自动修：%s'
                                 % (str(reply.get('reason') or '没有说明')[:160]))
    changes = _changes_from_reply(reply, task)
    if not changes:
        raise runner.RunnerError('AI 没有给出可执行的新修改建议')

    # 用当前磁盘内容生成真实 diff / 校验 patch 可应用；只读，不写文件。
    diffs = []
    risks = []
    case_file = str(task.get('case_file') or '').replace('\\', '/')
    allowed = set(task.get('writable_files') or [])
    for ch in changes:
        if ch.get('kind') != 'patch':
            continue
        file = str(ch.get('file') or '').replace('\\', '/')
        if allowed and file not in allowed:
            raise runner.RunnerError('AI 想改的文件不在可写清单里：%s' % file)
        target = _inside_path(root, file)
        if target is None:
            raise runner.RunnerError('AI 想改的文件不在工作区内：%s' % file)
        if not target.is_file():
            raise runner.RunnerNotFound('AI 想改的文件不存在：%s' % file)
        old_text = _decode(target.read_bytes())
        new_text = _edited_text(old_text, {'file': file, 'edits': ch.get('edits') or []})
        diffs.append(_unified_diff(old_text, new_text, file))
        if case_file and file != case_file:
            risks.append({'level': 'warn', 'text': '改的是公共/资源文件 %s，可能影响引用它的其他用例' % file})
    if any(ch.get('kind') in ('install_library', 'copy_file') for ch in changes):
        for ch in changes:
            if ch.get('kind') in ('install_library', 'copy_file'):
                risks.append({'level': 'warn', 'text': '会改动工作区环境：%s' % (ch.get('summary') or '')})
    risks.extend(_scan_diff(diffs))
    risks = risks[:8]

    verify = dict(brief.get('verify') or {})
    step = residual.get('failed_step') or {}
    try:
        step_no = int(step.get('no') or 0)
    except (TypeError, ValueError):
        step_no = 0
    if step_no:
        verify['expect'] = '第 %d 步%s通过，且用例「%s」整体通过' % (
            step_no, '「%s」' % step.get('name') if step.get('name') else '', task.get('case_title') or '')
    verify['hint'] = str(reply.get('verify') or '').strip()[:120]

    label = str(reply.get('label') or ('继续修复：%s' % (brief.get('title') or '新失败'))).strip()[:60]
    root_cause = str(reply.get('root_cause') or '').strip()[:400]
    if not root_cause:
        root_cause = '上一轮修复后仍有新失败：%s' % _residual_text(residual)
    advice = str(reply.get('advice') or '').strip()[:200]
    evidence = []
    if task.get('status') == ST_FIXED_BLOCKED:
        evidence.append('上一轮修复已生效并保留：%s' % ((brief.get('title') or '修改')[:60]))
    if step_no:
        evidence.append('重跑失败步骤：第 %d 步%s' % (step_no, '「%s」' % step.get('name') if step.get('name') else ''))
    err_text = str(residual.get('error') or residual.get('run_error') or '').strip()
    if err_text:
        evidence.append(err_text[:120])
    evidence = evidence[:3]
    brief2 = {
        'title': label,
        'advice': advice,
        'root_cause': root_cause,
        'evidence': evidence,
        'changes': changes,
        'diffs': diffs,
        'verify': verify,
        'risks': risks,
        'rollback': brief.get('rollback') or '执行前自动备份原文件和环境快照；原问题未解决、取消或异常会自动回滚；修复已生效但出现新失败时会保留修改并交给你决定。',
    }
    original_failure = {
        'step_no': step_no,
        'step_name': str(step.get('name') or ''),
        'error': str(residual.get('error') or residual.get('run_error') or '')[:500],
        'missing_modules': _extract_missing_modules([root_cause, ' '.join(evidence)]),
    }
    new_task = {
        'id': 'ft-' + uuid.uuid4().hex[:8],
        'run_id': run_id,
        'fix_index': task.get('fix_index'),
        'source': 'followup',
        'parent_task_id': task['id'],
        'status': ST_DRAFT,
        'created_at': _now(),
        'started_at': None,
        'finished_at': None,
        'elapsed': 0,
        'note': note,
        'requirement': task.get('requirement') or '',
        'model': model,
        'workspace': str(root),
        'case_file': case_file,
        'case_title': str(task.get('case_title') or ''),
        'original_failure': original_failure,
        'writable_files': list(task.get('writable_files') or []),
        'brief': brief2,
        'progress': {'stage': ST_DRAFT, 'text': '后续任务书待确认', 'attempt': 0,
                     'max_attempts': MAX_ATTEMPTS, 'updated_at': _now(), 'elapsed': 0},
        'attempts': [],
        'result': None,
    }
    _save_task(folder, new_task)
    return new_task



def _request_files_context(root, state, analysis, setup=None, limit=240, max_files=10):
    """给「按需求生成任务书」的模型看当前磁盘原文：用例文件 + 可写清单 + 前置关键字/变量文件。

    长文件按锚点取窗口：用例/报错行用失败行，公共资源用关键字定义行，变量文件用变量定义行。
    """
    case_file = str(state.get('file') or '').replace('\\', '/')
    rels = []
    if case_file:
        rels.append(case_file)
    rels.extend(str(rel or '').replace('\\', '/') for rel in (analysis.get('writable_files') or []))
    anchors = {}
    for item in setup or []:
        if not isinstance(item, dict):
            continue
        rel = str(item.get('file') or '').replace('\\', '/')
        if rel:
            rels.append(rel)
            try:
                if int(item.get('line') or 0):
                    anchors.setdefault(rel, int(item.get('line')))
            except (TypeError, ValueError):
                pass
        for var in item.get('variables') or []:
            if not isinstance(var, dict):
                continue
            var_rel = str(var.get('file') or '').replace('\\', '/')
            if not var_rel:
                continue
            rels.append(var_rel)
            try:
                if int(var.get('line') or 0):
                    anchors.setdefault(var_rel, int(var.get('line')))
            except (TypeError, ValueError):
                pass
    frame = state.get('frame') or {}
    try:
        frame_line = int(frame.get('lineno') or 0)
    except (TypeError, ValueError):
        frame_line = 0
    if frame.get('file') and frame_line:
        anchors[str(frame.get('file')).replace('\\', '/')] = frame_line
    try:
        cur = int(state.get('current') or 0)
    except (TypeError, ValueError):
        cur = 0
    if cur and case_file:
        for item in state.get('steps') or []:
            try:
                if int(item.get('no') or 0) == cur and item.get('lineno'):
                    anchors.setdefault(case_file, int(item.get('lineno')))
                    break
            except (TypeError, ValueError):
                continue
    return _files_context(root, rels, limit=limit, max_files=max_files, anchors=anchors)


def _request_history(run_id, skip_id=''):
    """这个 run 之前生成过的任务书摘要：让模型知道哪些改法已经试过、结果如何。"""
    out = []
    for t in list_tasks(run_id):
        if skip_id and t.get('id') == skip_id:
            continue
        brief = t.get('brief') or {}
        out.append({
            'title': str(brief.get('title') or '')[:60],
            'source': t.get('source') or '',
            'status': t.get('status') or '',
            'requirement': str(t.get('requirement') or '')[:120],
            'changes': [str(c.get('summary') or '')[:80] for c in (brief.get('changes') or [])][:3],
        })
    return out[-4:]


def _brief_from_request(root, state, analysis, reply):
    """「用户需求 → 模型回复」变成任务书里的 changes + 真实 diff + 风险标记。

    复用单条改法的组装（白名单、before 核对、真实 diff、风险规则）；patch 和 action 可以同时给。
    任何一处对不上就报错给用户，不落一份执行不了的任务书。
    """
    changes = []
    diffs = []
    risks = []
    patch = debug_analysis._clean_patch(reply.get('patch'))
    action = debug_analysis._clean_action(reply.get('action'))
    if patch:
        try:
            c, d, r = _brief_changes(root, state, analysis, {'patch': patch})
        except runner.RunnerConflict as exc:
            raise runner.RunnerError('AI 给的改法和当前文件对不上：%s' % str(exc)[:200])
        changes += c
        diffs += d
        risks += r
    if action:
        c, d, r = _brief_changes(root, state, analysis, {'action': action})
        changes += c
        diffs += d
        risks += r
    return changes, diffs, risks[:8]


def create_task_from_request(app, run_id, requirement):
    """用户自己写修复需求 → 模型翻译成 draft 任务书（只读，不改文件，不执行）。

    和 AI 分析给的改法走同一条执行管线：真实 diff 由后端算、白名单、风险提示 + 审查、
    重跑验证、失败回滚。同一 run 只保留一份待确认的需求任务书，换需求重新生成会原地更新。
    """
    requirement = ' '.join(str(requirement or '').split()).strip()[:500]
    if not requirement:
        raise runner.RunnerError('先写下你的修复需求')
    folder = debug_analysis.folder_of(run_id)
    state = debug_analysis._read_state(folder)
    if not state:
        raise runner.RunnerNotFound('这次调试执行不存在或已被清理')
    analysis = debug_analysis.read_analysis(folder)
    if not analysis or analysis.get('status') != 'done':
        raise runner.RunnerError('还没有 AI 分析结果，先点「AI 分析」')
    workspace = state.get('workspace') or ''
    if not workspace or not Path(workspace).is_dir():
        raise runner.RunnerError('这次调试没有记录工作区路径，无法生成任务书')
    root = Path(workspace).resolve()
    case_file = str(state.get('file') or '').replace('\\', '/')
    with _LOCK:
        if _ACTIVE:
            raise runner.RunnerConflict('已有自愈任务在跑，等它结束再生成新任务书')
    existing = None
    for old in list_tasks(run_id):
        if old.get('source') == 'request' and old.get('status') == ST_DRAFT:
            existing = old
    if existing and (existing.get('requirement') or '') == requirement:
        return existing
    model = _task_model(app, {'workspace': str(root), 'case_file': case_file})
    if not model:
        raise runner.RunnerError('没有可用的模型，无法生成任务书')
    allowed = list(analysis.get('writable_files') or [])
    # 前置/后置关键字定义和它引用的变量文件：模型要能顺着代码查账号/密码/URL 等；
    # 用户要求改这些文件（改登录凭据、去掉吞错）时也要在可写清单里。
    try:
        setup_ctx = debug_context.setup_keywords(str(root), case_file)
    except Exception:  # noqa: BLE001 - 只是补充材料，查不到不影响生成
        logger.warning('前置关键字追踪失败，生成任务书继续', exc_info=True)
        setup_ctx = []
    extra_rels = []
    for item in setup_ctx:
        extra_rels.append(item.get('file'))
        for var in item.get('variables') or []:
            extra_rels.append(var.get('file'))
    for rel in extra_rels:
        text = str(rel or '').replace('\\', '/').strip()
        if not text or text in allowed:
            continue
        target = _inside_path(root, text)
        if target is None or not target.is_file():
            continue
        if target.suffix.lower() not in ('.robot', '.resource', '.py', '.yaml', '.yml'):
            continue
        allowed.append(text)
    request_analysis = dict(analysis, writable_files=allowed)
    step_no = 0
    try:
        step_no = int(state.get('current') or 0)
    except (TypeError, ValueError):
        step_no = 0
    step_name = ''
    for item in state.get('steps') or []:
        if item.get('no') == step_no:
            step_name = str(item.get('name') or '')
            break
    payload = {
        'requirement': requirement,
        'case': str(state.get('test') or ''),
        'file': case_file,
        'failed_step': {'no': step_no or None, 'name': step_name},
        'error': str(state.get('error') or '')[:1500],
        'analysis': {
            'cause': str(analysis.get('cause') or '')[:400],
            'error_meaning': str(analysis.get('error_meaning') or '')[:200],
            'evidence': [str(x).strip()[:120] for x in (analysis.get('evidence') or []) if str(x).strip()][:3],
            'fixes': [{'label': str(f.get('label') or '')[:40], 'advice': str(f.get('advice') or '')[:120]}
                      for f in (analysis.get('fixes') or []) if isinstance(f, dict)][:2],
        },
        'writable_files': allowed,
        'files': _request_files_context(root, state, request_analysis, setup=setup_ctx),
        'setup_keywords': setup_ctx,
        'previous_tasks': _request_history(run_id, (existing or {}).get('id') or ''),
    }
    try:
        reply = _ask_model(app, model, REQUEST_SYSTEM, payload, REQUEST_TIMEOUT)
    except Exception as exc:  # noqa: BLE001
        raise runner.RunnerError('AI 生成任务书失败：%s' % str(exc)[:200])
    if not isinstance(reply, dict):
        raise runner.RunnerError('AI 回复不是 JSON 对象，换个说法再试一次')
    answer = str(reply.get('answer') or '').strip()
    if answer and not reply.get('patch') and not reply.get('action'):
        return {'answer': answer[:800], 'requirement': requirement}
    clarify = str(reply.get('clarify') or '').strip()
    if clarify:
        raise runner.RunnerError('AI 需要你补充一下：%s' % clarify[:160])
    if reply.get('give_up'):
        raise runner.RunnerError('AI 判断这个需求做不了：%s'
                                 % (str(reply.get('reason') or '没有说明')[:160]))
    changes, diffs, risks = _brief_from_request(root, state, request_analysis, reply)
    if not changes:
        raise runner.RunnerError('AI 没有给出可执行的修改（只有文字建议），把需求写具体一点再试一次')

    label = str(reply.get('label') or '').strip()[:60] or '按你的需求修改'
    advice = str(reply.get('advice') or '').strip()[:200]
    root_cause = str(reply.get('root_cause') or '').strip()[:400] or str(analysis.get('cause') or '').strip()[:400]
    evidence = [str(x).strip()[:120] for x in (reply.get('evidence') or []) if str(x).strip()][:3]
    if not evidence:
        evidence = [str(x).strip()[:120] for x in (analysis.get('evidence') or []) if str(x).strip()][:3]
    brief = {
        'title': label,
        'advice': advice,
        'root_cause': root_cause,
        'evidence': evidence,
        'changes': changes,
        'diffs': diffs,
        'verify': _verify_plan(state, {'verify': reply.get('verify')}),
        'risks': risks,
        'rollback': '执行前自动备份原文件和环境快照；原问题未解决、取消或异常会自动回滚；修复已生效但出现新失败时会保留修改并交给你决定。',
    }
    task = {
        'id': existing['id'] if existing else 'ft-' + uuid.uuid4().hex[:8],
        'run_id': run_id,
        'fix_index': -1,
        'source': 'request',
        'parent_task_id': '',
        'status': ST_DRAFT,
        'created_at': (existing or {}).get('created_at') or _now(),
        'started_at': None,
        'finished_at': None,
        'elapsed': 0,
        'note': '',
        'requirement': requirement,
        'model': model,
        'workspace': str(root),
        'case_file': case_file,
        'case_title': str(state.get('test') or ''),
        'original_failure': _original_failure(state, analysis),
        'writable_files': allowed,
        'setup_keywords': [{'setting': item.get('setting'), 'name': item.get('name'),
                            'file': item.get('file'), 'line': item.get('line')}
                           for item in setup_ctx],
        'brief': brief,
        'progress': {'stage': ST_DRAFT, 'text': '任务书待确认', 'attempt': 0,
                     'max_attempts': MAX_ATTEMPTS, 'updated_at': _now(), 'elapsed': 0},
        'attempts': [],
        'result': None,
    }
    _save_task(folder, task)
    return task


# ---------------------------------------------------------------- baseline / 回滚

def _pip_freeze(root):
    """工作区自己的 venv 的 pip freeze 文本；没有工作区 venv 或执行失败返回空串。"""
    try:
        from app.services.recording import detect
        python, basis = detect.find_python(str(root))
    except Exception:  # noqa: BLE001 - 快照只是辅助信息，拿不到不影响任务
        return ''
    if not python or not str(basis or '').startswith('workspace:'):
        return ''
    try:
        proc = subprocess.run([python, '-m', 'pip', 'freeze', '--disable-pip-version-check'],
                              capture_output=True, text=True, encoding='utf-8', errors='replace',
                              timeout=60)
    except (OSError, subprocess.SubprocessError):
        return ''
    if proc.returncode != 0:
        return ''
    return (proc.stdout or '').strip() + '\n'


def _ensure_baseline(base, manifest, root, changes):
    """把还没进清单的 patch 文件补进 baseline（修订可能改到任务书之外的 writable 文件）。

    install_library 动的是工作区 venv 的包：另存一份 pip freeze 快照到 baseline，
    回滚时用于对照环境（包的新增/升级由 runner.install_workspace_library 记录并撤销）。
    """
    known = {e['path'] for e in manifest.get('files') or []}
    added = False
    for ch in changes or []:
        if ch.get('kind') != 'patch':
            continue
        rel = str(ch.get('file') or '').replace('\\', '/')
        if not rel or rel in known:
            continue
        target = _inside_path(root, rel)
        if target is None:
            raise runner.RunnerError('要改的文件不在工作区内：%s' % rel)
        entry = {'path': rel, 'existed': target.is_file(), 'sha256': '', 'bytes': 0,
                 'mtime': None, 'snapshot': ''}
        if entry['existed']:
            data = target.read_bytes()
            snap = 'files/%d.bin' % len(manifest['files'])
            (Path(base) / 'files').mkdir(parents=True, exist_ok=True)
            (Path(base) / snap).write_bytes(data)
            entry.update({'sha256': _sha256_bytes(data), 'bytes': len(data),
                          'mtime': target.stat().st_mtime, 'snapshot': snap})
        manifest['files'].append(entry)
        known.add(rel)
        added = True
    if any(ch.get('kind') == 'install_library' for ch in (changes or [])) and not manifest.get('pip_freeze'):
        text = _pip_freeze(root)
        if text:
            (Path(base) / 'pip-freeze.txt').write_text(text, encoding='utf-8')
            manifest['pip_freeze'] = 'pip-freeze.txt'
            added = True
    if added:
        _write_json(Path(base) / 'manifest.json', manifest)
    return manifest


def _snapshot_baseline(base, root, task):
    base = Path(base)
    if base.exists():
        shutil.rmtree(base)
    (base / 'files').mkdir(parents=True, exist_ok=True)
    manifest = {'files': [], 'created_at': _now()}
    _ensure_baseline(base, manifest, root, task['brief'].get('changes') or [])
    _write_json(base / 'manifest.json', manifest)
    return manifest


def _rollback(root, base, manifest, task):
    """按 baseline 还原：文件恢复/删除、动作撤销。返回 {restored, deleted, reverted, conflicts}。"""
    root = Path(root).resolve()
    base = Path(base)
    result = {'restored': [], 'deleted': [], 'reverted': [], 'conflicts': []}
    last = task.get('last_written') or {}
    for entry in manifest.get('files') or []:
        rel = entry.get('path') or ''
        target = _inside_path(root, rel)
        if target is None:
            result['conflicts'].append({'path': rel, 'reason': '路径不在工作区内'})
            continue
        if entry.get('existed'):
            cur = _sha256_file(target) if target.is_file() else ''
            if cur == (entry.get('sha256') or ''):
                continue
            expect = last.get(rel)
            if cur and expect and cur != expect:
                result['conflicts'].append({'path': rel, 'reason': '文件在修复之后又被改过，没有覆盖'})
                continue
            snap = base / (entry.get('snapshot') or '')
            try:
                data = snap.read_bytes()
            except OSError:
                result['conflicts'].append({'path': rel, 'reason': '备份文件读不到'})
                continue
            if _sha256_bytes(data) != entry.get('sha256'):
                result['conflicts'].append({'path': rel, 'reason': '备份文件校验不一致'})
                continue
            try:
                target.parent.mkdir(parents=True, exist_ok=True)
                tmp = target.with_name(target.name + '.tmp')
                tmp.write_bytes(data)
                os.replace(str(tmp), str(target))
            except OSError as exc:
                result['conflicts'].append({'path': rel, 'reason': '恢复失败：%s' % exc})
                continue
            if _sha256_file(target) == entry.get('sha256'):
                result['restored'].append(rel)
            else:
                result['conflicts'].append({'path': rel, 'reason': '恢复后校验不一致'})
        else:
            if not target.exists():
                continue
            expect = last.get(rel)
            cur = _sha256_file(target) if target.is_file() else ''
            if expect and cur and cur != expect:
                result['conflicts'].append({'path': rel, 'reason': '新建文件在修复之后又被改过，没有删除'})
                continue
            try:
                if target.is_dir():
                    shutil.rmtree(target)
                else:
                    target.unlink()
                result['deleted'].append(rel)
            except OSError as exc:
                result['conflicts'].append({'path': rel, 'reason': '删除失败：%s' % exc})
    for applied in task.get('applied_actions') or []:
        kind = applied.get('kind')
        try:
            if kind == 'copy_file':
                runner._revert_copy_file(root, applied)
                result['reverted'].append(applied.get('path') or applied.get('to') or '')
            elif kind == 'install_library':
                runner._revert_install_library(root, applied)
                result['reverted'].append(applied.get('name') or applied.get('label') or '')
        except Exception as exc:  # noqa: BLE001
            result['conflicts'].append({'path': applied.get('path') or applied.get('name') or '',
                                        'reason': str(exc)[:200]})
    task['applied_actions'] = []
    task['last_written'] = {}
    return result



# ---------------------------------------------------------------- 应用 / diff

def _apply_changes(root, changes):
    applied = []
    for ch in changes or []:
        kind = ch.get('kind')
        if kind == 'patch':
            res = runner.apply_patch(str(root), {'file': ch.get('file'), 'edits': ch.get('edits')})
            applied.append({'kind': 'patch', 'path': res.get('path') or ch.get('file'),
                            'mtime': res.get('mtime'), 'backup': res.get('backup') or '',
                            'checked': res.get('checked') or {}, 'lines': res.get('lines')})
        elif kind == 'copy_file':
            action = ch.get('action') or {}
            res = runner.copy_workspace_path(str(root), action)
            applied.append(dict(res, kind='copy_file', action=action))
        elif kind == 'install_library':
            action = ch.get('action') or {}
            res = runner.install_workspace_library(str(root), action)
            applied.append(dict(res, kind='install_library', action=action))
        else:
            raise runner.RunnerError('不认识的修改类型：%s' % kind)
    return applied


def _written_hashes(root, changes):
    out = {}
    for ch in changes or []:
        if ch.get('kind') != 'patch':
            continue
        rel = str(ch.get('file') or '').replace('\\', '/')
        target = _inside_path(root, rel)
        if target is not None and target.is_file():
            out[rel] = _sha256_file(target)
    return out


def _diffs_for(root, base, manifest, changes):
    entries = {e['path']: e for e in (manifest.get('files') or [])}
    out = []
    for ch in changes or []:
        if ch.get('kind') != 'patch':
            continue
        rel = ch['file']
        entry = entries.get(rel) or {}
        old_text = ''
        if entry.get('existed') and entry.get('snapshot'):
            try:
                old_text = _decode((Path(base) / entry['snapshot']).read_bytes())
            except OSError:
                old_text = ''
        target = _inside_path(root, rel)
        new_text = ''
        if target is not None and target.is_file():
            new_text = _decode(target.read_bytes())
        out.append(_unified_diff(old_text, new_text, rel))
    return out


# ---------------------------------------------------------------- 模型：审查 / 修订

def _task_model(app, task):
    if task.get('model'):
        return task['model']
    model = ''
    try:
        with app.app_context():
            model = debug_analysis._model(task.get('workspace') or '', task.get('case_file') or '')
    except Exception:  # noqa: BLE001 - 没配模型就退化成只走确定性规则
        model = ''
    task['model'] = model or ''
    return task['model']


def _ask_model(app, model, system, payload, timeout):
    """一次文本模型调用（无图无工具）。4router 的 reasoning 流式毛刺原样重试一次。"""
    from app.services import oc_text
    text = json.dumps(payload, ensure_ascii=False)
    with app.app_context():
        worker = oc_text.TextWorker.shared(app.config)
        try:
            raw = worker.ask(model, system, text, timeout=timeout)
        except Exception as exc:  # noqa: BLE001
            if 'reasoning part' not in str(exc):
                raise
            raw = worker.ask(model, system, text, timeout=timeout)
    return oc_text.parse_json(raw)


def _normalize_risk_notes(notes):
    out = []
    for item in notes or []:
        if isinstance(item, dict):
            out.append({'text': str(item.get('text') or item.get('rule') or '').strip()[:160],
                        'explanation': str(item.get('explanation') or item.get('reason') or '').strip()[:320],
                        'safer': str(item.get('safer') or item.get('suggestion') or '').strip()[:200]})
        elif isinstance(item, str) and item.strip():
            out.append({'text': '', 'explanation': item.strip()[:320], 'safer': ''})
    return out


def _merge_risks(rule_risks, notes, reviewed=True):
    """规则命中的风险行 + reviewer 的解释，合成给结果横幅展示的列表。"""
    items = _normalize_risk_notes(notes)
    used = set()
    out = []
    for i, rule in enumerate(rule_risks or []):
        text = rule.get('text') or ''
        key = _norm_cmp(text)
        note = None
        for j, item in enumerate(items):
            if j in used:
                continue
            nk = _norm_cmp(item.get('text'))
            if nk and (nk == key or nk in key or key in nk):
                note = item
                used.add(j)
                break
        if note is None and i < len(items) and i not in used:
            cand = items[i]
            if not cand.get('text'):
                note = cand
                used.add(i)
        fallback = ('AI 未单独解释这条风险语句，请结合 diff 和失败场景确认是否确有必要。'
                    if reviewed else 'AI 审查不可用，未生成针对性解释；请重点核对这条改动是否确有必要。')
        out.append({
            'level': rule.get('level') or 'warn',
            'kind': rule.get('kind') or 'risk',
            'text': text,
            'code': rule.get('code') or '',
            'explanation': (note or {}).get('explanation') or fallback,
            'safer': (note or {}).get('safer') or '',
        })
    return out


def _review(app, task, changes, diffs, base=None, manifest=None, applied=None):
    """独立审查（只提示，不拦截）：规则扫描 + reviewer 解释/意见。

    返回 verdict / issues / risks。verdict=flag 只是风险提示，运行验证仍会继续；
    risks 里每项带具体代码行和 AI 解释，由用户在修改结论里判断是否保留或撤销。
    """
    rule_risks = _scan_diff(diffs)
    brief = task.get('brief') or {}
    payload = {
        'task': {
            'title': brief.get('title') or '',
            'root_cause': brief.get('root_cause') or '',
            'note': task.get('note') or '',
            'requirement': task.get('requirement') or '',
            'verify': (brief.get('verify') or {}).get('expect') or '',
            'declared': [c.get('summary') or '' for c in changes or []],
        },
        'diff': '\n'.join(d.get('unified') or '' for d in diffs or [])[:8000],
        'rule_risks': [{'text': r.get('text') or '', 'level': r.get('level') or '',
                        'code': r.get('code') or ''} for r in rule_risks],
    }
    actions = []
    for ch in changes or []:
        if ch.get('kind') in ('copy_file', 'install_library'):
            actions.append({'kind': ch.get('kind'),
                            'summary': ch.get('summary') or _action_summary(ch.get('action') or {}),
                            'action': ch.get('action') or {}})
    if actions:
        payload['actions'] = actions
        done = []
        for item in applied or []:
            if item.get('kind') not in ('copy_file', 'install_library'):
                continue
            row = {'kind': item.get('kind'),
                   'checked': (item.get('checked') or {}).get('note') or ''}
            if item.get('installed'):
                row['installed'] = item['installed']
            if item.get('to'):
                row['to'] = item['to']
            done.append(row)
        if done:
            payload['applied_actions'] = done
    if base is not None and manifest:
        payload['baseline_files'] = _baseline_context(base, manifest, task, limit=80)

    model = _task_model(app, task)
    if not model:
        return {'verdict': 'skipped', 'issues': [], 'risks': _merge_risks(rule_risks, [], reviewed=False),
                'error': '没有可用的模型'}
    try:
        reply = _ask_model(app, model, REVIEW_SYSTEM, payload, REVIEW_TIMEOUT)
    except Exception as exc:  # noqa: BLE001 - 审查失败不挡流程，只标未审查
        return {'verdict': 'skipped', 'issues': [], 'risks': _merge_risks(rule_risks, [], reviewed=False),
                'error': str(exc)[:200]}
    if not isinstance(reply, dict):
        return {'verdict': 'skipped', 'issues': [], 'risks': _merge_risks(rule_risks, [], reviewed=False),
                'error': '审查回复不是 JSON 对象'}
    verdict = 'flag' if str(reply.get('verdict') or '').strip().lower() == 'flag' else 'approve'
    issues = [str(x).strip()[:80] for x in (reply.get('issues') or []) if str(x).strip()][:3]
    notes = reply.get('risk_notes') or reply.get('risks') or []
    return {'verdict': verdict, 'issues': issues, 'risks': _merge_risks(rule_risks, notes, reviewed=True)}


def _changes_from_reply(reply, task):
    """修订回复 → 本次尝试的完整 changes。patch 和 action 可以同时给（每次尝试都从基线重来）。"""
    changes = []
    allowed = set(task.get('writable_files') or [])
    patch = debug_analysis._clean_patch(reply.get('patch'))
    if patch and (not allowed or patch['file'] in allowed):
        changes.append({'kind': 'patch', 'file': patch['file'], 'edits': patch['edits'],
                        'summary': _patch_summary(patch)})
    action = debug_analysis._clean_action(reply.get('action'))
    if action:
        changes.append({'kind': action['kind'], 'action': action, 'summary': _action_summary(action)})
    return changes


def _baseline_context(base, manifest, task, limit=240):
    out = []
    seen = set()
    for entry in manifest.get('files') or []:
        rel = entry.get('path') or ''
        seen.add(rel)
        text = ''
        if entry.get('existed') and entry.get('snapshot'):
            try:
                text = _decode((Path(base) / entry['snapshot']).read_bytes())
            except OSError:
                text = ''
        lines = _split_lines(text)
        if len(lines) <= limit:
            pick = list(range(len(lines)))
        else:
            anchors = []
            for ch in task['brief'].get('changes') or []:
                if ch.get('kind') == 'patch' and ch.get('file') == rel:
                    for edit in ch.get('edits') or []:
                        try:
                            anchors.append(int(edit.get('line') or 1))
                        except (TypeError, ValueError):
                            pass
            keep = set()
            for anchor in anchors or [1]:
                for i in range(max(1, anchor - 20), min(len(lines), anchor + 20) + 1):
                    keep.add(i)
            pick = sorted(keep)[:limit]
        out.append({'file': rel, 'lines': [{'no': i + 1, 'text': lines[i]} for i in pick]})
    # 任务书只改了动作（install_library / copy_file）时 manifest 里没有文件：修订如果要改成
    # 脚本 patch，得能看到用例文件原文（此时它还没被改过，就是基线）。
    case_file = str(task.get('case_file') or '').replace('\\', '/')
    if case_file and case_file not in seen:
        target = _inside_path(task.get('workspace') or '', case_file)
        text = ''
        if target is not None and target.is_file():
            try:
                text = _decode(target.read_bytes())
            except OSError:
                text = ''
        lines = _split_lines(text)
        pick = list(range(min(len(lines), limit)))
        out.append({'file': case_file, 'lines': [{'no': i + 1, 'text': lines[i]} for i in pick]})
    return out


def _attempts_digest(task):
    out = []
    for a in task.get('attempts') or []:
        out.append({
            'no': a.get('no'), 'source': a.get('source'),
            'diff': '\n'.join(d.get('unified') or '' for d in (a.get('diffs') or []))[:2500],
            'apply': a.get('apply') or {}, 'review': a.get('review') or {},
            'run': a.get('run') or {}, 'outcome': a.get('outcome') or '',
        })
    return out[-MAX_ATTEMPTS:]


def _failure_digest(outcome):
    kind = (outcome or {}).get('kind')
    if kind == 'apply':
        return {'type': 'apply', 'error': outcome.get('error') or ''}
    if kind == 'review':
        return {'type': 'review', 'issues': outcome.get('issues') or []}
    run = (outcome or {}).get('run') or {}
    return {'type': 'run', 'status': run.get('status') or '',
            'failed_step': run.get('failed_step'), 'error': run.get('error') or '',
            'row_error': run.get('row_error') or '', 'elapsed': run.get('elapsed')}


def _revise(app, task, manifest, base, root, outcome):
    model = _task_model(app, task)
    if not model:
        return {'give_up': True, 'reason': '没有可用的模型，无法继续修订'}
    brief = task.get('brief') or {}
    payload = {
        'brief': {'title': brief.get('title') or '', 'root_cause': brief.get('root_cause') or '',
                  'note': task.get('note') or '',
                  'requirement': task.get('requirement') or '',
                  'verify': (brief.get('verify') or {}).get('expect') or ''},
        'writable_files': task.get('writable_files') or [],
        'baseline_files': _baseline_context(base, manifest, task),
        'attempts': _attempts_digest(task),
        'last_failure': _failure_digest(outcome),
    }
    try:
        reply = _ask_model(app, model, REVISE_SYSTEM, payload, REVISE_TIMEOUT)
    except Exception as exc:  # noqa: BLE001
        return {'give_up': True, 'reason': 'AI 修订失败：%s' % str(exc)[:120]}
    if not isinstance(reply, dict):
        return {'give_up': True, 'reason': 'AI 修订回复不是 JSON 对象'}
    if reply.get('give_up'):
        return {'give_up': True, 'reason': str(reply.get('reason') or '模型认为修不好')[:120]}
    changes = _changes_from_reply(reply, task)
    if not changes:
        return {'give_up': True, 'reason': 'AI 修订没有给出可执行的修改'}
    return {'changes': changes, 'verify': str(reply.get('verify') or '').strip()[:120]}



# ---------------------------------------------------------------- 验证运行

def _start_verify_run(app, workspace, case_id):
    """起一次只跑这条用例的普通运行，返回 TestRun id。"""
    with app.app_context():
        run = runner.start(app, str(workspace), [case_id], framework='robot-selenium')
        return run.id


def _read_verify_run(app, verify_id):
    """跨线程读验证运行的状态与用例行。"""
    from app.models import db
    from app.models.test_run import TestRun
    with app.app_context():
        try:
            run = db.session.get(TestRun, verify_id)
            if run is None:
                return None
            return {'status': run.status or '', 'error': run.error or '', 'rows': run.results()}
        except Exception:  # noqa: BLE001
            logger.warning('读验证运行状态失败', exc_info=True)
            return None


def _run_outcome(verify_id, info, begin):
    status = str(info.get('status') or '')
    rows = info.get('rows') or []
    row = rows[0] if rows else None
    out = {'run_id': verify_id, 'status': status, 'failed_step': None,
           'error': str(info.get('error') or '')[:400],
           'row_error': str((row or {}).get('error') or '')[:600],
           'elapsed': round(time.monotonic() - begin, 1)}
    if row:
        for i, step in enumerate(row.get('steps') or []):
            if step.get('status') == 'failed':
                out['failed_step'] = {'no': i + 1, 'name': str(step.get('title') or '')}
                break
    if status == 'passed':
        out['status'] = 'passed' if (not row or row.get('status') == 'passed') else 'failed'
    elif status == 'failed':
        out['status'] = 'env_error' if (row and row.get('env_error')) else 'failed'
    elif status == 'error':
        out['status'] = 'error'
    elif status in ('stopped', 'cancelled'):
        out['status'] = 'cancelled'
    else:
        out['status'] = 'error'
    return out


def _run_case(app, root, case_id, folder, task, task_id, started):
    """重跑失败用例并等它结束。返回 {run_id, status, failed_step, error, row_error, elapsed}。"""
    attempt_no = (task.get('progress') or {}).get('attempt') or 0
    verify_id = _start_verify_run(app, root, case_id)
    begin = time.monotonic()
    last_note = ''
    while True:
        time.sleep(POLL_INTERVAL)
        if _cancel_requested(folder, task_id):
            try:
                runner.stop(verify_id)
            except Exception:  # noqa: BLE001
                pass
            return {'run_id': verify_id, 'status': 'cancelled', 'error': '', 'failed_step': None,
                    'elapsed': round(time.monotonic() - begin, 1)}
        if time.monotonic() - started > TASK_DEADLINE:
            try:
                runner.stop(verify_id)
            except Exception:  # noqa: BLE001
                pass
            raise _Deadline()
        info = _read_verify_run(app, verify_id) or {}
        prog = runner.progress(verify_id) or {}
        note = str(prog.get('message') or '').strip()
        if note and note != last_note:
            last_note = note
            _progress(folder, task, 'verify',
                      '第 %d 次尝试：正在重跑用例验证（%s）…' % (attempt_no, note), attempt_no, started)
        status = str(info.get('status') or '')
        if status and status != 'running':
            return _run_outcome(verify_id, info, begin)
        if time.monotonic() - begin > VERIFY_TIMEOUT:
            try:
                runner.stop(verify_id)
            except Exception:  # noqa: BLE001
                pass
            return {'run_id': verify_id, 'status': 'timeout',
                    'error': '验证运行超过 %d 秒没结束' % VERIFY_TIMEOUT,
                    'failed_step': None, 'elapsed': round(time.monotonic() - begin, 1)}


# ---------------------------------------------------------------- worker

def _progress(folder, task, stage, text, attempt, started):
    task['progress'] = {'stage': stage, 'text': text, 'attempt': attempt,
                        'max_attempts': MAX_ATTEMPTS, 'updated_at': _now(),
                        'elapsed': round(time.monotonic() - started, 1)}
    _save_task(folder, task)


def _result_fields(attempt, headline, summary, resolved=None, residual=None):
    """终态结果横幅要用的结论字段，供前端直接展示。"""
    review = (attempt or {}).get('review') or None
    run = (attempt or {}).get('run') or None
    return {
        'headline': headline,
        'summary': summary,
        'resolved': resolved,
        'residual': residual,
        'review': review,
        'risks': (review or {}).get('risks') or [],
        'diffs': (attempt or {}).get('diffs') or [],
        'run_id': (run or {}).get('run_id') or '',
        'run_status': (run or {}).get('status') or '',
    }


def _finish(folder, task, status, message, attempt, started, rollback=None, extra=None):
    task['status'] = status
    task['finished_at'] = _now()
    task['elapsed'] = round(time.monotonic() - started, 1)
    task['progress'] = {'stage': 'done', 'text': message,
                        'attempt': (attempt or {}).get('no') or len(task.get('attempts') or []),
                        'max_attempts': MAX_ATTEMPTS, 'updated_at': _now(), 'elapsed': task['elapsed']}
    result = {'outcome': status, 'message': message}
    if extra:
        result.update(extra)
    if attempt:
        result.setdefault('diffs', attempt.get('diffs') or [])
        result.setdefault('run_id', (attempt.get('run') or {}).get('run_id') or '')
    if rollback is not None:
        result['rollback'] = rollback
    task['result'] = result
    _save_task(folder, task)
    return task


def run_task(app, run_id, task_id):
    """自愈主循环（同步执行；start_task 在后台线程里调它，测试也可以直接调）。

    一份任务书只执行一次：备份 → 应用 → 审查（只提示）→ 重跑验证。
    - 通过：passed，保留修改；
    - 原问题已解决但重跑出现新失败：fixed_with_followup，保留修改，把新失败交给用户决定；
    - 原问题仍未解决 / 应用失败：rolled_back，自动回滚；
    - 验证运行没跑起来 / 超时：applied_unverified，保留修改供用户手动确认或撤销。
    不再自动修订，避免一次改太多把用例方向改歪。
    """
    started = time.monotonic()
    with app.app_context():
        folder = debug_analysis.folder_of(run_id)
    task = _read_json(_task_file(folder, task_id))
    if not task:
        return None
    with _LOCK:
        _ACTIVE.add(task_id)
    root = Path(task.get('workspace') or '')
    base = _baseline_dir(folder, task_id)
    manifest = None
    try:
        _progress(folder, task, 'backup', '正在备份要改的文件…', 0, started)
        manifest = _snapshot_baseline(base, root, task)
        task['baseline'] = {'files': [e['path'] for e in manifest['files']]}
        _save_task(folder, task)
        changes = [dict(c) for c in (task['brief'].get('changes') or [])]
        source = task.get('source') if task.get('source') in ('followup', 'request') else 'brief'
        attempt = {'no': 1, 'source': source, 'started_at': _now(), 'finished_at': None,
                   'changes': changes, 'diffs': [], 'apply': None, 'review': None,
                   'run': None, 'outcome': ''}
        task['attempts'].append(attempt)
        _ensure_baseline(base, manifest, root, changes)
        _progress(folder, task, 'apply', '正在应用修改…', 1, started)
        try:
            applied = _apply_changes(root, changes)
        except runner.RunnerError as exc:
            attempt['apply'] = {'ok': False, 'error': str(exc)[:400]}
            attempt['outcome'] = 'apply_failed'
            _close_attempt(attempt)
            _save_task(folder, task)
            _progress(folder, task, 'rollback', '应用修改失败，正在回滚到修改前…', 1, started)
            rb = _rollback(root, base, manifest, task)
            message = '应用修改失败，已回滚到修改前：%s' % str(exc)[:300]
            if rb.get('conflicts'):
                message += '；有文件没回滚成功：%s' % _conflict_text(rb)
            extra = _result_fields(attempt, '应用修改失败，已恢复原文件', message, resolved=None, residual=None)
            return _finish(folder, task, ST_ROLLED_BACK, message, attempt, started, rollback=rb, extra=extra)

        attempt['apply'] = {'ok': True, 'files': _written_hashes(root, changes),
                            'actions': [a for a in applied
                                        if a.get('kind') in ('copy_file', 'install_library')]}
        task['last_written'] = attempt['apply']['files']
        task['applied_actions'] = (task.get('applied_actions') or []) + attempt['apply']['actions']
        attempt['diffs'] = _diffs_for(root, base, manifest, changes)
        _save_task(folder, task)

        _progress(folder, task, 'review', '正在审查改动并解释风险语句…', 1, started)
        review = _review(app, task, changes, attempt['diffs'], base, manifest, applied)
        attempt['review'] = review
        _save_task(folder, task)

        _progress(folder, task, 'verify', '正在重跑用例验证…', 1, started)
        try:
            run = _run_case(app, root, task['brief']['verify']['case_id'], folder, task, task_id, started)
        except runner.RunnerError as exc:
            run = {'run_id': '', 'status': 'error', 'error': str(exc)[:400], 'failed_step': None}
        attempt['run'] = run
        if run.get('status') == 'cancelled':
            raise _Cancelled()
        if run.get('status') == 'passed':
            attempt['outcome'] = 'passed'
            _close_attempt(attempt)
            extra = _result_fields(attempt, '修复已生效，用例已通过',
                                   '已应用修改并通过重跑验证。', resolved=True, residual=None)
            return _finish(folder, task, ST_PASSED, '已修改并通过重跑验证', attempt, started, extra=extra)
        if run.get('status') in ('error', 'env_error', 'timeout'):
            attempt['outcome'] = 'unverified'
            _close_attempt(attempt)
            detail = run.get('error') or run.get('row_error') or '环境问题'
            if run.get('status') == 'timeout':
                message = ('修改已应用，但验证运行超时：%s。修改已保留，可以手动跑一次，或点「撤销修改」恢复原文件。'
                           % detail)
            else:
                message = ('修改已应用，但验证运行没能跑起来：%s。修改已保留，可以手动跑一次，或点「撤销修改」恢复原文件。'
                           % detail)
            extra = _result_fields(attempt, '修改已应用，但验证未能完成', message, resolved=None, residual=None)
            _save_task(folder, task)
            return _finish(folder, task, ST_UNVERIFIED, message, attempt, started, extra=extra)

        # 普通重跑失败：不再自动修订，先判断原问题是否已经消除，再交给用户决定。
        _save_task(folder, task)
        cls = _classify_verification(task, run)
        residual = _residual_from_run(run)
        if cls.get('resolved'):
            attempt['outcome'] = 'fixed_with_followup'
            _close_attempt(attempt)
            summary = '已应用修改，原来的失败原因已消除（%s）；重跑用例仍然失败，新失败需要你决定下一步。' % (
                cls.get('reason') or '原症状已消失')
            extra = _result_fields(attempt, '原问题已解决，但用例仍未通过', summary,
                                   resolved=True, residual=residual)
            message = '原问题已解决，但用例仍有新失败；修改已保留，等待你决定'
            _save_task(folder, task)
            return _finish(folder, task, ST_FIXED_BLOCKED, message, attempt, started, extra=extra)

        attempt['outcome'] = 'failed'
        _close_attempt(attempt)
        _save_task(folder, task)
        _progress(folder, task, 'rollback', '重跑没有解决原问题，正在回滚到修改前…', 1, started)
        rb = _rollback(root, base, manifest, task)
        message = '重跑仍未解决原问题（%s），已自动回滚到修改前' % (cls.get('reason') or '原因未消除')
        if rb.get('conflicts'):
            message += '；有文件没回滚成功：%s' % _conflict_text(rb)
        extra = _result_fields(attempt, '原问题未解决，已恢复原文件', message, resolved=False, residual=residual)
        return _finish(folder, task, ST_ROLLED_BACK, message, attempt, started, rollback=rb, extra=extra)
    except _Cancelled:
        _progress(folder, task, 'rollback', '已取消，正在回滚到修改前…', len(task.get('attempts') or []), started)
        rb = _rollback(root, base, manifest, task) if manifest else {}
        message = '已取消并回滚到修改前'
        if rb.get('conflicts'):
            message += '；有文件没回滚成功：%s' % _conflict_text(rb)
        extra = {'headline': '已取消并回滚', 'summary': message, 'resolved': None,
                 'residual': None, 'review': None, 'risks': [], 'diffs': []}
        return _finish(folder, task, ST_CANCELLED, message, None, started, rollback=rb, extra=extra)
    except _Deadline:
        _progress(folder, task, 'rollback', '任务超时，正在回滚到修改前…', len(task.get('attempts') or []), started)
        rb = _rollback(root, base, manifest, task) if manifest else {}
        message = '任务超过 %d 分钟没完成，已自动回滚到修改前' % max(1, TASK_DEADLINE // 60)
        if rb.get('conflicts'):
            message += '；有文件没回滚成功：%s' % _conflict_text(rb)
        extra = {'headline': '任务超时，已自动回滚', 'summary': message, 'resolved': None,
                 'residual': None, 'review': None, 'risks': [], 'diffs': []}
        return _finish(folder, task, ST_ROLLED_BACK, message, None, started, rollback=rb, extra=extra)
    except Exception as exc:  # noqa: BLE001 - 线程里的异常必须落盘，否则界面永远转圈
        logger.exception('自愈任务失败')
        rb = {}
        if manifest is not None:
            try:
                rb = _rollback(root, base, manifest, task)
            except Exception:  # noqa: BLE001
                logger.exception('异常后回滚失败')
        touched = bool(rb.get('restored') or rb.get('deleted') or rb.get('reverted'))
        status = ST_ROLLED_BACK if touched else ST_FAILED
        message = '任务出错：%s' % str(exc)[:300]
        if touched:
            message += '；已回滚到修改前'
        if rb.get('conflicts'):
            message += '；有文件没回滚成功：%s' % _conflict_text(rb)
        extra = {'headline': '任务出错，已恢复原文件' if touched else '任务失败',
                 'summary': message, 'resolved': None, 'residual': None,
                 'review': None, 'risks': [], 'diffs': []}
        return _finish(folder, task, status, message, None, started, rollback=rb, extra=extra)
    finally:
        with _LOCK:
            _ACTIVE.discard(task_id)


def _worker_entry(app, run_id, task_id):
    try:
        run_task(app, run_id, task_id)
    except Exception as exc:  # noqa: BLE001
        logger.exception('自愈任务异常退出')
        try:
            with app.app_context():
                folder = debug_analysis.folder_of(run_id)
            task = _read_json(_task_file(folder, task_id))
            if task and task.get('status') == ST_RUNNING:
                task['status'] = ST_FAILED
                task['finished_at'] = _now()
                task['progress'] = {'stage': 'done', 'text': '任务异常退出：%s' % str(exc)[:200],
                                    'attempt': len(task.get('attempts') or []),
                                    'max_attempts': MAX_ATTEMPTS, 'updated_at': _now(),
                                    'elapsed': task.get('elapsed') or 0}
                task['result'] = {'outcome': ST_FAILED, 'message': '任务异常退出：%s' % str(exc)[:300]}
                _save_task(folder, task)
        except Exception:  # noqa: BLE001
            logger.exception('写任务失败状态也失败')
    finally:
        with _LOCK:
            _ACTIVE.discard(task_id)

