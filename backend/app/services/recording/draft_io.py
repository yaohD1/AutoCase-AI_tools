# -*- coding: utf-8 -*-
"""录制存档的导出 / 导入。

用这个功能走的是一条固定路线：**在家里录、到公司只生成脚本**。所以打包时必须解决
两个「草稿自己不完整」的问题：

1. `call` 步骤里只有动作 id（`step['action']`），动作定义放在**工作区**的
   `.autocase/actions.json`。换台机器这个文件不存在，那些步骤在续录时会变成
   「动作已删除」，生成出来的脚本里调用点直接缺内容。导出因此按引用把定义带上，
   导入时合并进目标工作区的动作库。
2. `workspace` / `python` / `id` / 时间戳都是「这台机器」的事实：路径换机器就失效，
   id 再导入必然撞车。所以一律不写进文件，导入时重新生成、重新选工作区。

文件本身是一个朴素的 JSON（不是二进制签名包）：出问题时能用记事本打开看，
也不会因为版本升级把人挡在门外——`version` 只用于提示，不做强制拒绝。
"""
import io
import json
import re
import zipfile
from datetime import datetime

from app.services.recording import actions as actions_mod

KIND = 'autocase.recording.draft'
VERSION = 1

# 77 步的草稿序列化出来约 60KB；8MB 已经宽到不合理，但它卡的是「有人拿别的文件
# 当存档导入」这种误操作，不是正常体量。
MAX_BYTES = 8 * 1024 * 1024
MAX_STEPS = 5000
MAX_ACTIONS = 200
MAX_TITLE = 200

# Windows 文件名里不能出现的字符：导出时按标题起名，得先洗一遍。
_UNSAFE_NAME = re.compile(r'[\\/:*?"<>|\r\n\t]+')
_DRIVE = re.compile(r'^[A-Za-z]:')


class DraftIOError(ValueError):
    """文件读不懂 / 不像存档 / 越界。路由把它翻成 400。"""


def _iso(value):
    return value.isoformat() + 'Z' if value else None


def _clean_title(text, limit=MAX_TITLE):
    return str(text or '').strip()[:limit]


def safe_file_name(title, suffix='.acdraft.json'):
    """导出文件名：标题洗掉非法字符，空了就退回「录制存档」。"""
    base = _UNSAFE_NAME.sub('_', _clean_title(title, 80)).strip(' ._') or '录制存档'
    return base + suffix


def action_ids_of(steps, teardown=None):
    """按出现顺序收集步骤引用的动作 id。

    后置处理（teardown）自带完整定义，不依赖动作库，所以不在这里收集——`None` 参数
    留着是为了调用方读起来不困惑：知道「后置为什么不参与」比省一个参数重要。
    """
    ids, seen = [], set()
    for step in steps or []:
        if not isinstance(step, dict) or step.get('type') != 'call':
            continue
        action_id = step.get('action')
        if not isinstance(action_id, str) or not action_id or action_id in seen:
            continue
        seen.add(action_id)
        ids.append(action_id)
    return ids


def export_one(draft, workspace=None):
    """一条草稿 → 可下载的字典。workspace 只用来查动作库，不进文件。"""
    steps = draft.steps() if callable(getattr(draft, 'steps', None)) else []
    picks = draft.picks() if callable(getattr(draft, 'picks', None)) else []
    teardown = draft.teardown() if callable(getattr(draft, 'teardown', None)) else None
    local_actions = (draft.local_actions()
                     if callable(getattr(draft, 'local_actions', None)) else [])
    groups = draft.groups() if callable(getattr(draft, 'groups', None)) else []

    local_ids = {a.get('id') for a in local_actions if isinstance(a, dict)}
    library = actions_mod.load(workspace) if workspace else {}
    wanted, missing = [], []
    for action_id in action_ids_of(steps):
        if action_id in local_ids:
            continue          # 草稿里自带，不用再从库里搬
        item = library.get(action_id)
        if item is None:
            missing.append(action_id)
        else:
            wanted.append(actions_mod.clean(item))

    warnings = ['动作 %s 在工作区动作库里找不到，导入后这些调用会显示成「动作已删除」'
                % action_id for action_id in missing]

    return {
        'kind': KIND,
        'version': VERSION,
        'exported_at': _iso(datetime.utcnow()),
        'draft': {
            'title': draft.title or '',
            'base_url': draft.base_url or '',
            'framework': draft.framework or '',
            'model': draft.model or '',
            'target_path': draft.target_path or '',
            'step_count': len(steps),
            'steps': steps,
            'picks': picks,
            'teardown': teardown,
            'local_actions': local_actions,
            'groups': groups,
            'created_at': _iso(getattr(draft, 'created_at', None)),
            'updated_at': _iso(getattr(draft, 'updated_at', None)),
        },
        'actions': wanted,
        'warnings': warnings,
    }


def export_many(pairs):
    """多条草稿 → 一个 zip 的字节流。每份一个 json，另附 manifest。"""
    buffer = io.BytesIO()
    manifest = {'kind': KIND + '.bundle', 'version': VERSION,
                'exported_at': _iso(datetime.utcnow()), 'drafts': []}
    used = set()
    with zipfile.ZipFile(buffer, 'w', zipfile.ZIP_DEFLATED) as bundle:
        for draft, workspace in pairs:
            payload = export_one(draft, workspace)
            name = safe_file_name(payload['draft']['title'])
            # 同一个标题导出两次会重名，zip 里就静默少一份；加序号避开。
            if name in used:
                stem = name[:-len('.acdraft.json')]
                index = 2
                while '%s-%d.acdraft.json' % (stem, index) in used:
                    index += 1
                name = '%s-%d.acdraft.json' % (stem, index)
            used.add(name)
            bundle.writestr(name, json.dumps(payload, ensure_ascii=False, indent=1))
            manifest['drafts'].append({
                'file': name,
                'title': payload['draft']['title'],
                'step_count': payload['draft']['step_count'],
                'actions': len(payload['actions']),
            })
        bundle.writestr('manifest.json', json.dumps(manifest, ensure_ascii=False, indent=1))
    return buffer.getvalue()


def _safe_relative(path):
    """目标文件必须是工作区内的相对路径。

    这一条不是形式主义：`emit` 拿它拼绝对路径后往磁盘写，绝对路径或 `..` 能把文件
    写到工作区外。导入的是别人给的文件，更要挡住。
    """
    text = str(path or '').strip().replace('\\', '/')
    if not text:
        return ''
    if _DRIVE.match(text) or text.startswith('/'):
        raise DraftIOError('目标文件必须是工作区内的相对路径，不能是：%s' % text)
    parts = [part for part in text.split('/') if part not in ('', '.')]
    if '..' in parts:
        raise DraftIOError('目标文件路径不能包含 ..：%s' % text)
    return '/'.join(parts)


def _as_list(value, label, limit):
    if value in (None, ''):
        return []
    if not isinstance(value, list):
        raise DraftIOError('%s 应该是数组' % label)
    if len(value) > limit:
        raise DraftIOError('%s 太多了（%d > %d）' % (label, len(value), limit))
    return value


def parse(text):
    """把上传的内容解析成可信的 payload。

    只做结构校验，不改内容：步骤里有哪些 type 由录制端决定，这里不认白名单，
    否则以后加一种交互就得回来改这里。
    """
    if isinstance(text, bytes):
        raw = text
    else:
        raw = str(text or '').encode('utf-8')

    if not raw.strip():
        raise DraftIOError('文件是空的')
    if len(raw) > MAX_BYTES:
        raise DraftIOError('文件太大（%d 字节），不可能是一份录制存档' % len(raw))

    for encoding in ('utf-8-sig', 'utf-8', 'gbk'):
        try:
            decoded = raw.decode(encoding)
            break
        except UnicodeDecodeError:
            continue
    else:
        raise DraftIOError('文件不是 UTF-8 编码，读不出内容')

    try:
        data = json.loads(decoded)
    except ValueError as exc:
        raise DraftIOError('不是合法的 JSON：%s' % exc)

    if not isinstance(data, dict):
        raise DraftIOError('文件内容不是一个对象')
    if data.get('kind') != KIND:
        raise DraftIOError('这不是 AutoCase 的录制存档（kind=%r）' % data.get('kind'))
    version = data.get('version')
    if not isinstance(version, int) or version < 1:
        raise DraftIOError('文件缺少版本号')
    if version > VERSION:
        raise DraftIOError('这份存档来自更新的版本（v%d），当前最高支持 v%d'
                           % (version, VERSION))

    draft = data.get('draft')
    if not isinstance(draft, dict):
        raise DraftIOError('文件里没有 draft')

    steps = draft.get('steps')
    if not isinstance(steps, list) or not steps:
        raise DraftIOError('这份存档没有录制步骤')
    if len(steps) > MAX_STEPS:
        raise DraftIOError('步骤太多（%d）' % len(steps))
    for index, step in enumerate(steps, 1):
        if not isinstance(step, dict):
            raise DraftIOError('第 %d 步不是对象' % index)
        if not isinstance(step.get('type'), str) or not step['type'].strip():
            raise DraftIOError('第 %d 步缺少 type' % index)

    base_url = str(draft.get('base_url') or '').strip()
    if not base_url.lower().startswith(('http://', 'https://')):
        raise DraftIOError('存档里的站点地址不合法：%r' % base_url)

    teardown = draft.get('teardown')
    if teardown is not None and not isinstance(teardown, (dict, list)):
        raise DraftIOError('后置处理的结构不对')

    items = _as_list(data.get('actions'), '动作定义', MAX_ACTIONS)
    cleaned_actions = []
    for item in items:
        if not isinstance(item, dict) or not item.get('id') or not item.get('name'):
            raise DraftIOError('动作定义缺少 id / name')
        if not isinstance(item.get('steps'), list) or not item['steps']:
            raise DraftIOError('动作 %s 没有子步骤' % item.get('name'))
        cleaned_actions.append(actions_mod.clean(item))

    return {
        'kind': KIND,
        'version': version,
        'draft': {
            'title': _clean_title(draft.get('title')),
            'base_url': base_url,
            'framework': str(draft.get('framework') or '')[:50],
            'model': str(draft.get('model') or '')[:200],
            'target_path': _safe_relative(draft.get('target_path')),
            'steps': steps,
            'picks': _as_list(draft.get('picks'), '可引用元素', MAX_STEPS),
            'teardown': teardown,
            'local_actions': _as_list(draft.get('local_actions'), '局部动作', MAX_ACTIONS),
            'groups': _as_list(draft.get('groups'), '分组', MAX_STEPS),
        },
        'actions': cleaned_actions,
        'warnings': [str(w) for w in _as_list(data.get('warnings'), '提示', 50)],
    }


def summary(payload):
    """预览弹窗要展示的那点信息。"""
    draft = payload['draft']
    local_ids = {a.get('id') for a in draft.get('local_actions') or []}
    referenced = [i for i in action_ids_of(draft['steps']) if i not in local_ids]
    return {
        'title': draft['title'],
        'base_url': draft['base_url'],
        'framework': draft['framework'],
        'model': draft['model'],
        'target_path': draft['target_path'],
        'step_count': len(draft['steps']),
        'group_count': len(draft.get('groups') or []),
        'has_teardown': bool(draft.get('teardown')),
        'local_action_count': len(draft.get('local_actions') or []),
        'library_action_count': len(payload['actions']),
        'referenced_action_count': len(referenced),
        'action_names': [a.get('name') for a in payload['actions']],
        'warnings': payload['warnings'],
    }


def next_title(base, taken):
    """同名时另起一个，不动别人的存档。

    用户选的就是「总是新建副本」：反复从家里导入同一份时，覆盖会越导越乱，
    而副本能让人一眼看出哪份是今天带过来的。
    """
    base = _clean_title(base) or '未命名录制'
    taken = {str(t or '').strip() for t in (taken or [])}
    if base not in taken:
        return base
    for index in range(1, 100):
        suffix = '(导入)' if index == 1 else '(导入%d)' % index
        candidate = base[:MAX_TITLE - len(suffix) - 1].rstrip() + ' ' + suffix
        if candidate not in taken:
            return candidate
    return base[:MAX_TITLE]


def _same_definition(left, right):
    """两个动作定义是不是同一个。比较的是净化后的完整内容，顺序无关。"""
    return (json.dumps(actions_mod.clean(left), ensure_ascii=False, sort_keys=True)
            == json.dumps(actions_mod.clean(right), ensure_ascii=False, sort_keys=True))


def merge_actions(workspace, items):
    """把存档里的动作并进工作区动作库。

    - 库里没有 → 新增；
    - 有且一模一样 → 不动（反复导入同一份不会把文件写花）；
    - 有但内容不同 → **以存档为准**：草稿是在那份定义上录的，参数与子步骤必须对得上，
      否则生成时调用点会和录制时不是同一套动作。被替换的名字会在返回值里列出来，
      预览弹窗让用户先看到再确认。
    """
    report = {'added': [], 'replaced': [], 'unchanged': []}
    if not items:
        return report
    if not workspace:
        raise DraftIOError('没有指定工作区，动作定义无处安放')

    library = actions_mod.load(workspace)
    changed = False
    for item in items:
        action_id = item['id']
        previous = library.get(action_id)
        if previous is None:
            report['added'].append(item['name'])
            library[action_id] = item
            changed = True
        elif _same_definition(previous, item):
            report['unchanged'].append(item['name'])
        else:
            report['replaced'].append(item['name'])
            library[action_id] = item
            changed = True

    if changed:
        if actions_mod.save(workspace, library) is None:
            raise DraftIOError('动作库写入失败：%s 可能没有写权限' % workspace)
    return report


def draft_values(payload, title):
    """payload → RecordingDraft 的列值。id / workspace / python 由导入方决定。"""
    draft = payload['draft']
    steps = draft['steps']
    local = draft.get('local_actions') or []
    groups = draft.get('groups') or []
    teardown = draft.get('teardown')
    return {
        'title': title,
        'base_url': draft['base_url'],
        'framework': draft['framework'],
        'target_path': draft['target_path'],
        'model': draft['model'],
        'step_count': len(steps),
        'steps_json': json.dumps(steps, ensure_ascii=False),
        'picks_json': json.dumps(draft.get('picks') or [], ensure_ascii=False),
        'teardown_json': json.dumps(teardown, ensure_ascii=False) if teardown else None,
        'local_actions_json': (json.dumps(local, ensure_ascii=False) if local else None),
        'groups_json': json.dumps(groups, ensure_ascii=False) if groups else None,
    }


def dump(payload):
    """写出给人看的 JSON：缩进一档，中文不转义。"""
    return json.dumps(payload, ensure_ascii=False, indent=1)
