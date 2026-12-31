# -*- coding: utf-8 -*-
"""定位详情里的「AI 选取」：只在用户手动点击时调用，不参与自动录制/生成。

和录制里的滑块求解一样，模型只做「从已经校验过的候选里选一条」的判断，
不做新的定位生成，也不绕过现有校验：后端先在当前页面上实时数一遍每条候选的
命中数，把候选和少量页面上下文交给模型，模型只返回候选编号、序号和理由；
最终仍由 ``session.set_chosen`` 写入，生成/回放继续走同一套 chosen 口径。
"""
import json
import re

MAX_REASON = 500
MAX_CONTEXT_TEXT = 300


class LocatorAIError(Exception):
    """AI 没有给出可用的选择，message 直接给界面看。"""


def _trim(value, limit=MAX_CONTEXT_TEXT):
    if value is None:
        return ''
    if not isinstance(value, str):
        try:
            value = json.dumps(value, ensure_ascii=False)
        except (TypeError, ValueError):
            value = str(value)
    text = ' '.join(value.split())
    return text if len(text) <= limit else text[:limit - 1] + '…'


def _compact_snapshot(snap):
    """只保留定位判断需要的元素信息，避免把整份快照/页面源码发给模型。"""
    if not isinstance(snap, dict):
        return {}
    keep = (
        'tag', 'type', 'role', 'role_attr', 'name', 'label', 'aria_label',
        'placeholder', 'testid', 'test_attrs', 'title', 'alt', 'text', 'text_flat',
        'id', 'attr_name', 'class_raw', 'css', 'css_stable', 'row_scope', 'readonly',
    )
    out = {}
    for key in keep:
        if key not in snap or snap.get(key) in (None, '', [], {}):
            continue
        value = snap.get(key)
        if key == 'row_scope' and isinstance(value, dict):
            out[key] = {
                'role': value.get('role'),
                'texts': [_trim(item, 120) for item in (value.get('texts') or [])[:6]],
            }
        elif key == 'test_attrs' and isinstance(value, list):
            out[key] = [[_trim(pair[0], 60), _trim(pair[1], 120)]
                        for pair in value[:8] if isinstance(pair, (list, tuple)) and len(pair) >= 2]
        elif key == 'class_raw':
            out[key] = _trim(value, 240)
        elif key == 'css':
            out[key] = _trim(value, 240)
        else:
            out[key] = _trim(value, 160) if isinstance(value, str) else value
    return out


def _system_prompt():
    return (
        '你是测试自动化定位选择助手。根据目标元素、操作上下文和候选定位，'
        '从给定候选中选出最稳定、最可能长期有效的一条。\n'
        '选择原则：\n'
        '1. 优先语义明确且唯一的定位：data-testid、稳定 id/name、role+可访问名称、'
        'label、placeholder 等。\n'
        '2. 避开位置结构定位（css 路径、nth-of-type 等）、带可变数字的文本候选（volatile）、'
        '以及过于泛化的组件库 class（vendor）。带数字的自增 id（kind 为 id_loose / rf_id_loose）'
        '和框架生成 id（如 input-v-162、el-id-*、:r1:）同样不稳定，除非没有更好的候选，不要选。\n'
        '3. 多个候选都稳定时，优先当前命中数恰好为 1 的那条；绝不选当前命中 0 个的候选。\n'
        '4. 如果只能选命中多个的候选，必须根据 matches 里的 text/row/visible 信息，'
        '选出最符合目标元素的那一个，并在 nth 里给出从 1 开始的序号'
        '（matches 的 n 就是该候选当前匹配顺序；matches 可能只列出前几条和录制时那条，'
        '带 "recorded": true 的条目就是录制时点中的位置，可结合 recorded_nth 核对；'
        '超出列出的条数时以 recorded_nth 为准）。\n'
        '5. 只能从给定候选中选，不要编造新的定位表达式。\n'
        '只输出一个 JSON 对象，不要 Markdown 代码块，不要额外解释：\n'
        '{"id": 候选编号, "nth": 1 或 null, "reason": "简短中文理由"}'
    )


def build_prompt(context):
    target = dict(context.get('target') or {})
    if isinstance(target.get('snapshot'), dict):
        target['snapshot'] = _compact_snapshot(target['snapshot'])
    payload = {
        'step': context.get('step') or {},
        'target': target,
        'page_url': context.get('page_url') or '',
        'page_title': context.get('page_title') or '',
        'candidates': context.get('candidates') or [],
    }
    return _system_prompt(), json.dumps(payload, ensure_ascii=False, indent=2)


def parse_reply(text):
    """从模型回复里抠出 {id, nth, reason}；抠不出返回 None。"""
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
            if isinstance(payload, dict) and (
                    'id' in payload or 'candidate_id' in payload or 'candidate' in payload):
                return payload
            index = start + 1
    return None


def _as_int(value):
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float) and value.is_integer():
        return int(value)
    if isinstance(value, str):
        text = value.strip()
        if text.isdigit() or (text.startswith('-') and text[1:].isdigit()):
            try:
                return int(text)
            except ValueError:
                return None
    return None


def choose(context, ask):
    """根据 context 调模型选候选，返回 {'id','desc','index','nth','reason','kind'}。"""
    candidates = [c for c in (context.get('candidates') or []) if isinstance(c, dict)]
    if not candidates:
        raise LocatorAIError('当前页面上没有可用候选，无法让 AI 选取')
    if len(candidates) == 1:
        only = candidates[0]
        count = int(only.get('live_count') or 0)
        if count <= 0:
            raise LocatorAIError('当前页面上没有命中的候选，无法让 AI 选取')
        if count == 1:
            return {
                'id': only.get('id'),
                'desc': only.get('desc'),
                'index': None,
                'nth': None,
                'reason': '当前只有一个可用候选，已直接采用',
                'kind': only.get('kind'),
            }
    system, prompt = build_prompt(context)
    reply = ask(system, prompt)
    parsed = parse_reply(reply)
    if not parsed:
        raise LocatorAIError('AI 没有返回可用的选择结果')
    raw_id = parsed.get('id')
    if raw_id is None:
        raw_id = parsed.get('candidate_id')
    if raw_id is None:
        raw_id = parsed.get('candidate')
    candidate_id = _as_int(raw_id)
    chosen = next((c for c in candidates if c.get('id') == candidate_id), None)
    if chosen is None:
        raise LocatorAIError('AI 返回的候选编号无效')
    count = int(chosen.get('live_count') or 0)
    if count <= 0:
        raise LocatorAIError('AI 选择的候选在当前页面上没有命中，已取消')
    nth = _as_int(parsed.get('nth'))
    if count == 1:
        index = None
        nth_out = None
    else:
        if nth is None or nth < 1 or nth > count:
            recorded = _as_int(chosen.get('recorded_nth'))
            if recorded is not None and 1 <= recorded <= count:
                nth = recorded
            else:
                raise LocatorAIError(
                    'AI 选择的候选命中 %d 个元素，但没有给出有效序号' % count)
        index = nth - 1
        nth_out = nth
    reason = _trim(parsed.get('reason') or '', MAX_REASON)
    if not reason:
        reason = 'AI 选择了这条定位'
    return {
        'id': chosen.get('id'),
        'desc': chosen.get('desc'),
        'index': index,
        'nth': nth_out,
        'reason': reason,
        'kind': chosen.get('kind'),
    }
