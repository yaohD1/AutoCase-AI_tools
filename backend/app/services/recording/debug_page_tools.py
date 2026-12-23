# -*- coding: utf-8 -*-
"""调试现场 AI 的只读页面查询工具。

调试失败后浏览器停在现场（listener 挂在失败闸门里等用户处理）。模型通过这里查页面：

- find_elements：按可见文字 / tag / role 找元素，返回精简清单；
- get_candidates：用录制侧同一套 locators 规则给某个元素生成候选定位，并在当前页面逐条验证；
- check_locator：验证任意一条 SeleniumLibrary 定位的命中数、可见性和遮挡。

所有动作都是只读 JS（不点击、不输入、不跳转）。查询经 ``rundebug.DebugRun.ai_query``
走文件协议交给 listener，由 listener 在目标项目自己的浏览器会话里执行。
"""
from app.services.recording import rundebug

TOOL_NAMES = ('find_elements', 'get_candidates', 'check_locator')
# 单次页面查询的等待上限：listener 在闸门里每 60ms 轮询一次，正常几十毫秒就回；
# 超过这个时间说明调试已经继续/结束或浏览器没了，让模型按「工具不可用」继续。
QUERY_TIMEOUT = 12.0
MAX_FIND = 12
MAX_CANDIDATES = 12
MAX_LOCATOR_CHARS = 500


def _brief_args(args):
    """给 analysis.json 留的调用记录：只留短字段，别把整段 locator 反复存很多份。"""
    out = {}
    for key in ('text', 'tag', 'role', 'interactive_only', 'limit', 'ref', 'locator'):
        if key not in args:
            continue
        value = args.get(key)
        if value in (None, ''):
            continue
        if isinstance(value, str) and len(value) > 200:
            value = value[:200]
        out[key] = value
    return out


class PageTools(object):
    """一次 AI 分析期间使用的页面工具会话。

    同一个 run 的多次 find / check 共享缓存和 ref 序号：模型第二次 find 返回的 ref
    接着编号（e4、e5…），之前拿到的 ref 仍然能查到原来的元素快照。

    ``dbg`` 可以由 MCP 子进程注入：那种场景下当前进程没有 ``rundebug`` 内存注册表，
    但会传入一个只实现文件协议的 DebugRun 对象。
    """

    # 后端分析器据此决定是否优先走 OpenCode 原生 MCP 工具；测试里的假工具没有这个
    # 属性，仍走原来的自定义 JSON 工具循环，保证兼容。
    mcp_enabled = True

    def __init__(self, run_id, query_timeout=QUERY_TIMEOUT, dbg=None):
        self.run_id = str(run_id or '')
        self.timeout = float(query_timeout)
        self.dbg = dbg if dbg is not None else (
            rundebug.current(self.run_id) if self.run_id else None)
        self._ref_seq = 0
        self.snaps = {}
        self.meta = {}
        self.cache = {}
        self.calls = []

    @property
    def available(self):
        """这次调试的 listener 还挂着（失败后浏览器现场还在）。"""
        return self.dbg is not None

    @property
    def debug_dir(self):
        """当前调试目录；给 MCP 桥接写上下文用。"""
        folder = getattr(self.dbg, 'dir', None) if self.dbg is not None else None
        return folder

    def trace(self):
        """给 analysis.json 的调用摘要：[{tool, args, ok}]。"""
        return list(self.calls)

    def record_native_trace(self, trace):
        """原生 MCP 工具调用发生在 OpenCode 侧，这里把结果并回分析记录。"""
        for item in trace or []:
            if not isinstance(item, dict):
                continue
            name = str(item.get('tool') or '').strip()
            if not name:
                continue
            args = item.get('args') if isinstance(item.get('args'), dict) else {}
            self.calls.append({'tool': name, 'args': _brief_args(args),
                               'ok': bool(item.get('ok'))})

    def _alive(self):
        if self.dbg is None:
            return False
        try:
            # DebugRun 有轻量的 phase()；MCP 子进程里不必走完整的 state() 快照。
            phase = getattr(self.dbg, 'phase', None)
            if callable(phase):
                return (phase() or '') == 'failed'
            state = self.dbg.state()
        except Exception:  # noqa: BLE001 - 读状态失败就当现场没了
            return False
        return (state.get('status') or '') == 'failed'

    def _query(self, action, **kw):
        if self.dbg is None:
            return {'ok': False, 'error': '调试已结束，页面工具不可用'}
        if not self._alive():
            return {'ok': False, 'error': '调试已继续或结束，页面工具不可用'}
        try:
            return self.dbg.ai_query(action, timeout=self.timeout, **kw)
        except Exception as exc:  # noqa: BLE001 - 工具失败要交给模型，不能打断分析
            return {'ok': False, 'error': '页面查询失败：%s' % str(exc)[:160]}

    # ---------- 工具实现 ----------

    def find(self, args):
        """按可见文字 / tag / role 查当前页面，返回精简元素清单（快照留在服务端）。"""
        args = args if isinstance(args, dict) else {}
        clean = {}
        for key in ('text', 'tag', 'role'):
            value = str(args.get(key) or '').strip()
            if value:
                clean[key] = value[:80]
        if args.get('interactive_only'):
            clean['interactive_only'] = True
        try:
            limit = int(args.get('limit') or MAX_FIND)
        except (TypeError, ValueError):
            limit = MAX_FIND
        clean['limit'] = max(1, min(30, limit))
        res = self._query('find', args=clean)
        if not res.get('ok'):
            return {'ok': False, 'error': res.get('error') or '查询页面失败'}
        data = res.get('result') or {}
        items = []
        for raw in data.get('items') or []:
            if not isinstance(raw, dict):
                continue
            self._ref_seq += 1
            ref = 'e%d' % self._ref_seq
            self.snaps[ref] = raw.get('snap') or {}
            self.meta[ref] = raw
            items.append({
                'ref': ref,
                'tag': raw.get('tag') or '',
                'text': raw.get('text') or '',
                'role': raw.get('role') or '',
                'id': raw.get('id') or '',
                'class': str(raw.get('class_raw') or '')[:120],
                'clickable': bool(raw.get('clickable')),
                'visible': bool(raw.get('visible')),
                'covered': raw.get('covered'),
                'covered_by': raw.get('covered_by') or '',
                'rect': raw.get('rect') or {},
            })
        return {'ok': True, 'total': data.get('total'), 'items': items,
                'page': data.get('page') or {}}

    def candidates(self, ref):
        """对 find 返回的 ref 生成 RF 候选定位，并在当前页面逐条数命中/可见性。"""
        ref = str(ref or '').strip()
        snap = self.snaps.get(ref)
        if not isinstance(snap, dict) or not snap:
            return {'ok': False, 'error': '未知的元素引用 %s，请先调用 find_elements 并使用返回的 ref' % (ref or '（空）')}
        from app.services.recording.locators import build_specs, pool_for
        try:
            specs = [s for s in build_specs(snap) if str(s.get('kind') or '').startswith('rf_')]
        except Exception as exc:  # noqa: BLE001 - 快照字段异常只影响这一条工具结果
            return {'ok': False, 'error': '生成候选定位失败：%s' % str(exc)[:160]}
        counted = [{'kind': s['kind'], 'desc': s['desc'], 'spec': s} for s in specs]
        ordered = pool_for('robot-selenium', counted)
        out = []
        seen = set()
        for item in ordered:
            spec_args = (item.get('spec') or {}).get('args') or ['']
            raw = str(spec_args[0])
            if not (raw.startswith('xpath=') or raw.startswith('css=')):
                continue
            if raw in seen:
                continue
            seen.add(raw)
            chk = self._check(raw)
            out.append({
                'locator': raw,
                'kind': item.get('kind') or '',
                'count': chk.get('count'),
                'visible_count': chk.get('visible_count'),
                'unique': bool(chk.get('unique')),
                'covered': chk.get('covered'),
                'volatile': bool(item.get('volatile')),
                'vendor': bool(item.get('vendor')),
            })
            if len(out) >= MAX_CANDIDATES:
                break
        meta = self.meta.get(ref) or {}
        return {'ok': True, 'ref': ref, 'element': {
            'tag': meta.get('tag') or '',
            'text': meta.get('text') or '',
            'role': meta.get('role') or '',
            'id': meta.get('id') or '',
            'class': str(meta.get('class_raw') or '')[:120],
            'clickable': bool(meta.get('clickable')),
            'visible': bool(meta.get('visible')),
        }, 'candidates': out}

    def check(self, locator):
        """验证一条定位：返回 count / visible_count / unique / covered / matches。"""
        locator = str(locator or '').strip()
        if not locator:
            return {'ok': False, 'error': 'locator 为空'}
        if len(locator) > MAX_LOCATOR_CHARS:
            return {'ok': False, 'error': 'locator 太长（超过 %d 字符）' % MAX_LOCATOR_CHARS}
        return self._check(locator)

    def _check(self, locator):
        cached = self.cache.get(locator)
        if cached is not None:
            return cached
        res = self._query('check', locator=locator)
        if not res.get('ok'):
            out = {'ok': False, 'locator': locator, 'error': res.get('error') or '验证失败'}
            self.cache[locator] = out
            return out
        data = res.get('result') or {}
        matches = [m for m in (data.get('matches') or []) if isinstance(m, dict)]
        count = data.get('count')
        visible = sum(1 for m in matches if m.get('visible'))
        covered = None
        if count == 1 and matches:
            covered = matches[0].get('covered')
        out = {
            'ok': True,
            'locator': locator,
            'count': count,
            'visible_count': visible if isinstance(count, int) and count <= len(matches) else None,
            'unique': count == 1,
            'covered': covered,
            'matches': [{k: m.get(k) for k in ('tag', 'text', 'id', 'role', 'visible', 'enabled',
                                                 'covered', 'covered_by')} for m in matches],
            'page': data.get('page') or {},
        }
        self.cache[locator] = out
        return out

    def run(self, name, args):
        """模型的一次工具调用；未知工具/参数错误返回 ok=False 让模型自己修正。"""
        name = str(name or '').strip()
        args = args if isinstance(args, dict) else {}
        if name == 'find_elements':
            result = self.find(args)
        elif name == 'get_candidates':
            result = self.candidates(args.get('ref'))
        elif name == 'check_locator':
            result = self.check(args.get('locator'))
        else:
            result = {'ok': False, 'error': '未知工具：%s（可用：%s）' % (name or '（空）', '、'.join(TOOL_NAMES))}
        self.calls.append({'tool': name, 'args': _brief_args(args), 'ok': bool(result.get('ok'))})
        return result