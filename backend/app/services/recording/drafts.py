"""录制存档：把还没录完的步骤落库，下次接着录。

与 records.py 分开：那边是「已经写进脚本文件」的生成记录（带 sha / commit），
这里只是步骤快照，没有文件可写。

存的是 `snapshot()` 里的公开步骤——已经剥掉 `_frame` / `_doc` 这类页面对象，
保留 `target.snap`（role / name / testid / css 等定位信号）。恢复时原样灌回会话，
生成任务书和调试回放都只吃这些纯数据，不依赖内存里的页面引用。
"""
import hashlib
import json
from datetime import datetime

from app.models import db
from app.models.recording_draft import RecordingDraft
# 动作定义的上限跟动作库共用一份：草稿里带的局部动作不该比动作库还多。
from app.services.recording.actions import MAX_ACTIONS

MAX_TITLE = 200
# 一份草稿最多存这么多步：再多就不是「没录完」，而是该直接生成脚本了；
# 也避免一次误操作把几百兆的截图塞进 sqlite。
MAX_STEPS = 800


def _lean_target(target):
    """去掉只服务于「录制当场」的大字段。

    shot 是按下那一刻的截图（base64），matches 是候选元素清单——生成、回放、
    续录都用不到，留着只会让草稿膨胀几十倍。
    """
    if not isinstance(target, dict):
        return target
    out = dict(target)
    out.pop('shot', None)
    out.pop('matches', None)
    return out


def _lean_steps(steps):
    out = []
    for step in (steps or [])[:MAX_STEPS]:
        item = dict(step)
        if 'target' in item:
            item['target'] = _lean_target(item['target'])
        out.append(item)
    return out


def _lean_actions(actions):
    """局部动作进存档前同样瘦身：子步骤里的截图比步骤本身还容易把草稿撑大。"""
    out = []
    for action in (actions or [])[:MAX_ACTIONS]:
        item = dict(action)
        item['steps'] = _lean_steps(action.get('steps') or [])
        out.append(item)
    return out


def _clean(value, limit=None):
    text = str(value or '').strip()
    return text[:limit] if limit else text


# ---- 未保存检测 -------------------------------------------------------------
# 「跟上一次保存比有没有变」不能拿 steps_json 直接比：count / relation / status 是
# 「在页面上数出来的运行值」，手选候选、重新拾取、旧路径的复核都会改它们；保存时
# _lean_target 还会剥掉 shot / matches。两边一比，刚存完立刻又判「脏」。
# 所以比的是「用户能编辑的那部分」：剔除会自变的字段后做规范哈希。
# 不落库（不加列）：老存档没有指纹字段照样能比，存档侧现算一次就行。
_VOLATILE_KEYS = frozenset((
    'candidates',      # 候选清单：测量值，换一条、重数一次都会变
    'primary',         # rank() 的产物，跟着候选一起变
    'status', 'page_gone', 'unverified', 'revalidated_at',
    'shot', 'matches',  # 保存时本来就会被剥掉（_lean_target）
))

FINGERPRINT_VERSION = 1

# 存档里同样会存这几项配置，改了也该提示——不然改了工作区再续录，人还以为在旧目录。
CONFIG_KEYS = ('title', 'workspace', 'framework', 'target_path', 'model', 'python')
CONFIG_LABELS = {
    'title': '用例名称', 'workspace': '工作区', 'framework': '框架',
    'target_path': '目标文件', 'model': '生成模型', 'python': 'Python',
}


def _canon(value):
    """收敛成可哈希的规范形：剔掉会自变的字段，空值统一成「没有」。

    空值统一是必须的：存档里被剥掉的字段读出来是 None，会话里可能是 '' 或 []，
    不统一的话每存一次都会显示「有改动」。
    """
    if isinstance(value, dict):
        out = {}
        for key in sorted(value):
            if key in _VOLATILE_KEYS:
                continue
            item = _canon(value[key])
            if item is None or item == '' or item == [] or item == {}:
                continue
            out[key] = item
        return out
    if isinstance(value, (list, tuple)):
        return [_canon(item) for item in value]
    if isinstance(value, float) and value.is_integer():
        return int(value)
    return value


def _digest(payload):
    text = json.dumps(payload, ensure_ascii=False, sort_keys=True, default=str)
    return hashlib.sha256(text.encode('utf-8')).hexdigest()


def _config_slice(values):
    values = values if isinstance(values, dict) else {}
    return {key: _clean(values.get(key), 1000) for key in CONFIG_KEYS}


def _group_brief(groups):
    """分组只比「用户改得到的部分」：id、名字、说明。

    两边的形状天生不一样：会话侧 `groups_snapshot()` 给的是**连续段视图**，每段还带
    from / to / count（成员数、起止步号）；存档侧只存 id / name / desc（成员靠步骤上的
    group 字段）。形状不一直接比，只要分过组就永远「不相等」——刚存完立刻又判脏，
    弹窗还说「分组名改了」，其实谁也没改。所以先把两边都收敛成同一份简报再比。
    段的边界变化不用管：步骤本身变了，steps 那一项就会判出来。
    """
    out = []
    for item in (groups or []):
        if not isinstance(item, dict):
            continue
        out.append({'id': item.get('id') or '',
                    'name': item.get('name') or '',
                    'desc': item.get('desc') or ''})
    return out


def fingerprint(steps, groups=None, actions=None, teardown=None, config=None):
    """步骤 + 分组 + 局部动作 + 后置处理 + 配置 的语义指纹。

    不含 picks（可引用元素）：拾取是「加一个可用定位」，不改已录的步骤语义，
    为它弹一次「要不要保存」只会打断录制。要保它也简单，把 picks 加进 payload 即可。
    """
    return _digest({
        'v': FINGERPRINT_VERSION,
        'steps': _canon(steps or []),
        'groups': _canon(_group_brief(groups)),
        'actions': _canon(actions or []),
        'teardown': _canon(teardown),
        'config': _canon(_config_slice(config)),
    })


def _session_material(session):
    """当前会话里参与比较的四样东西。绕过 __init__ 造的会话也要能用，一律 getattr。"""
    read_actions = getattr(session, 'local_actions', None)
    actions = read_actions() if callable(read_actions) else []
    read_teardown = getattr(session, 'teardown_definition', None)
    teardown = read_teardown() if callable(read_teardown) else None
    groups = session.groups_snapshot() if hasattr(session, 'groups_snapshot') else []
    return session.ir(), groups, actions, teardown


def _draft_material(draft):
    config = {key: getattr(draft, key, None) for key in CONFIG_KEYS}
    return draft.steps(), draft.groups(), draft.local_actions(), draft.teardown(), config


def _changed_hints(draft, cur_config, cur_steps, cur_groups, cur_actions, cur_teardown):
    """给界面看的「改在哪」，最多几条，够人判断就行。"""
    hints = []
    saved_steps = draft.steps()
    saved_count, cur_count = len(saved_steps), len(cur_steps)
    if saved_count != cur_count:
        hints.append('步骤 %d → %d' % (saved_count, cur_count))
    else:
        saved_canon = _canon(saved_steps)
        cur_canon = _canon(cur_steps)
        for index, (before, after) in enumerate(zip(saved_canon, cur_canon)):
            if before != after:
                no = cur_steps[index].get('no') or index + 1
                hints.append('第 %s 步有改动' % no)
                break
    for key in CONFIG_KEYS:
        before = _clean(getattr(draft, key, None))
        after = _clean((cur_config or {}).get(key))
        if before != after:
            hints.append('%s改了' % CONFIG_LABELS.get(key, key))
    if (_canon(_group_brief(draft.groups())) != _canon(_group_brief(cur_groups))):
        hints.append('分组名改了')
    if _canon(draft.local_actions() or []) != _canon(cur_actions or []):
        hints.append('动作定义改了')
    if _canon(draft.teardown()) != _canon(cur_teardown):
        hints.append('后置处理改了')
    return hints


def state(session, config=None, draft=None):
    """当前会话相对上一次存档，有没有未保存的改动。

    返回：has_draft / draft_id / title / saved_at / saved_steps / current_steps /
    dirty / never_saved / changed[]。`dirty` 为真表示「现在停或去生成，这些改动就丢了」。

    `draft` 可以直接传进来（测试、或调用方手里已经有那条存档）：不传就按会话上的
    `_draft_id` 去查；会话没存过档时自然是「没存过」那一支。
    """
    steps, groups, actions, teardown = _session_material(session)
    cur_config = _config_slice(config)
    if draft is None:
        draft_id = getattr(session, '_draft_id', None)
        draft = db.session.get(RecordingDraft, draft_id) if draft_id else None
    out = {
        'has_draft': draft is not None,
        'draft_id': draft.id if draft is not None else None,
        'title': (draft.title or '') if draft is not None else _clean(cur_config.get('title')),
        'saved_at': draft.updated_at.isoformat() + 'Z' if draft is not None and draft.updated_at else None,
        'saved_steps': len(draft.steps()) if draft is not None else 0,
        'current_steps': len(steps),
        'never_saved': draft is None and bool(steps),
        'dirty': False,
        # 当前内容的指纹：前端记住用户点过「不保存，继续」的那一版，
        # 后续再点停止/生成时内容没变就不再问第二遍。
        'digest': '',
        'changed': [],
    }
    if draft is None:
        # 没存过：有步骤就算「会丢」，一条没录没什么可丢的。
        out['dirty'] = bool(steps)
        out['digest'] = fingerprint(steps, groups, actions, teardown, cur_config)
        if steps:
            out['changed'] = ['还没存档过']
        return out
    saved = fingerprint(*_draft_material(draft))
    current = fingerprint(steps, groups, actions, teardown, cur_config)
    out['digest'] = current
    out['dirty'] = saved != current
    if out['dirty']:
        out['changed'] = _changed_hints(draft, cur_config, steps, groups, actions, teardown)
    return out


def save(session, config=None, title=None):
    """把当前会话存成一条草稿；同一条会话再次保存时覆盖原来那条。"""
    config = config or {}
    snapshot = session.snapshot()
    # 存完整 IR 而不是 snapshot['steps']：后者是给前端渲染的视图，会把
    # target.candidates 的定位 spec 剥掉，续录后生成任务书 / 回放就拿不到真定位
    # （RF 会直接 KeyError('spec')）。ir() 只是去掉 _frame 这类页面对象，不碰 spec。
    steps = _lean_steps(session.ir())
    draft = None
    draft_id = getattr(session, '_draft_id', None)
    if draft_id:
        draft = db.session.get(RecordingDraft, draft_id)
    if draft is None:
        draft = RecordingDraft()
        db.session.add(draft)

    draft.title = _clean(title or config.get('title'), MAX_TITLE) or None
    # base_url 以会话为准：前端配置可能在录制开始后被改过，那个值并不对应这个浏览器。
    draft.base_url = session.base_url
    draft.workspace = _clean(config.get('workspace') or getattr(session, 'workspace', None), 1000)
    draft.framework = _clean(config.get('framework') or getattr(session, 'framework', None), 50)
    draft.target_path = _clean(config.get('target_path'), 500)
    draft.model = _clean(config.get('model'), 200)
    draft.python = _clean(config.get('python'), 1000)
    draft.step_count = len(steps)
    draft.steps_json = json.dumps(steps, ensure_ascii=False)
    # 后置处理跟步骤一起走。存的是「动作定义 + 实参」而不是一个 id：
    # 动作库是项目级的，换了工作区这条引用就指向空气，存档里必须自带一份。
    read_teardown = getattr(session, 'teardown_definition', None)
    teardown = read_teardown() if callable(read_teardown) else None
    draft.teardown_json = json.dumps(teardown, ensure_ascii=False) if teardown else None
    # 「只收拢步骤、没进动作库」的那批动作。它们不在 .autocase/actions.json 里，
    # 不跟着存档走，续录后这些调用就是一片「动作已删除」。
    read_local = getattr(session, 'local_actions', None)
    local_actions = read_local() if callable(read_local) else []
    draft.local_actions_json = (json.dumps(_lean_actions(local_actions), ensure_ascii=False)
                                if local_actions else None)
    # 分组只存 id + 名字：成员是「连续几步 group 相同」，随 steps_json 里的 group 字段走，
    # 单独存一份步骤列表反而会出现两边对不上。
    groups = snapshot.get('groups') or []
    # 名字兜底：某条会话如果没能把组名恢复回来（比如进程跑的还是旧代码），快照里的
    # name 就是空串；这时沿用这份存档里已有的同名 id，别让用户起的名字被一次保存抹掉。
    known = {}
    try:
        for item in (draft.groups() or []):
            if item.get('id') and item.get('name'):
                known[item['id']] = item['name']
    except (ValueError, TypeError):
        known = {}
    draft.groups_json = (json.dumps([{'id': g['id'],
                                      'name': g.get('name') or known.get(g['id']) or '',
                                      'desc': g.get('desc') or ''}
                                     for g in groups], ensure_ascii=False)
                         if groups else None)
    # 可引用元素（拾取入库的）跟着走：续录后断言还能引用到它们。同样剥掉大字段。
    picks = snapshot.get('picks') or []
    draft.picks_json = json.dumps(
        [dict(p, target=_lean_target(p.get('target'))) for p in picks][:MAX_STEPS],
        ensure_ascii=False)
    db.session.commit()

    # 记住这条：本次录制之后再点「保存步骤」就是更新它，不在列表里堆副本。
    session._draft_id = draft.id
    # 名字一起记到会话上：前端每个窗口的 config 各自独立，只有保存的那个窗口知道名字，
    # 配置页 / 刷新后的窗口要靠快照里的 draft_title 回填。
    session._draft_title = draft.title
    return draft


def list_all(limit=50):
    return RecordingDraft.query.order_by(RecordingDraft.updated_at.desc()).limit(limit).all()


def all_titles(limit=2000):
    """现有存档的标题（去重后）。导入时用来避开重名，只读标题这一列。"""
    rows = db.session.query(RecordingDraft.title).limit(limit).all()
    return [row[0] for row in rows if row[0]]


def get(draft_id):
    return db.session.get(RecordingDraft, draft_id)


def rename(draft, title):
    """只改录制名称，不动步骤。

    名字是列表里唯一的辨认依据，空名字会让它重新掉回「未命名录制」，
    所以这里不接受空串；超长直接拒绝而不是悄悄截断——用户看到的名字
    应该就是他输入的那个。
    """
    name = _clean(title)
    if not name:
        raise ValueError('录制名称不能为空')
    if len(name) > MAX_TITLE:
        raise ValueError('录制名称最长 %d 个字' % MAX_TITLE)
    draft.title = name
    db.session.commit()
    return draft


def delete(draft):
    db.session.delete(draft)
    db.session.commit()


def steps_of(draft):
    return draft.steps()


def teardown_of(draft):
    """存档里的后置处理定义；没有就是 None。"""
    return draft.teardown()


def local_actions_of(draft):
    """存档里的局部动作定义（不进动作库的那批）。老存档没有这一列，返回空列表。"""
    read = getattr(draft, 'local_actions', None)
    return read() if callable(read) else []


def groups_of(draft):
    """存档里的分组名。老存档没有这一列，返回空列表（步骤也就没有 group 标记）。"""
    read = getattr(draft, 'groups', None)
    return read() if callable(read) else []


def touch(draft):
    """续录时把「最近使用」顶上去，列表按它排序。"""
    draft.updated_at = datetime.utcnow()
    db.session.commit()
    return draft
