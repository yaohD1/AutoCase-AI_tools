"""录制会话。

Playwright 同步 API 必须在同一个线程里使用，所以每个会话占用一个后台线程：
- 线程内持有浏览器，页面操作通过 expose_binding 回调到 _on_event；
- Flask 请求线程只通过命令队列与会话交互，不直接碰 Playwright 对象；
- 循环里调用 wait_for_timeout 让事件得以分发（同步 API 只在调用期间分发事件）。
"""
import atexit
import base64
import copy
import io
import json
import logging
import os
import queue
import re
import shutil
import subprocess
import tempfile
import threading
import time
import uuid
from collections import deque
from urllib.parse import urlencode, urlparse

from PIL import Image
from playwright.sync_api import sync_playwright

logger = logging.getLogger(__name__)

from app.services.recording import intent as intent_mod
from app.services.recording import actions as actions_mod
from app.services.recording import assets, files
from app.services.recording import emit, ir, progress, table_probe, values, verify, winwindows
from app.services.recording.ask_pool import STOP_DELAY_SECONDS as ASK_STOP_DELAY_SECONDS
from app.services.recording.ask_pool import AskPool, disabled_snapshot
from app.services.recording.locators import (PW_SEMANTIC_KINDS, RF_SEMANTIC_KINDS,
                                             best_effort, build_locator, build_specs,
                                             hydrate_target, narrowest, pick_for, pool_for, rank,
                                             rf_row_scoped_specs, row_scoped_spec,
                                             stale_check, status_of)

HERE = os.path.dirname(os.path.abspath(__file__))
RECORDER_JS = os.path.join(HERE, 'recorder.js')
# 录制时给目标元素打的临时属性，用来算出「用户点的是第几个匹配」（见 _count）。
TARGET_MARK_ATTR = 'data-autocase-target'


def _route_segment_is_id(seg):
    """路由里这一段是不是「具体某一条」，而不是页面本身。

    不压掉的话，/terminal/asset/123 和 /terminal/asset/456 会被当成两个页面，
    录一次资产列表就散出几十个「页面」，按页面划分资源文件反而更乱。
    """
    if seg.isdigit():
        return True
    if re.fullmatch(r'[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}', seg, re.I):
        return True
    # mongo id / 长 hash：16 位以上纯十六进制。
    return len(seg) >= 16 and bool(re.fullmatch(r'[0-9a-f]+', seg, re.I))


def normalize_route(url):
    """把一条完整地址压成页面标识：只留路由，去掉 host / query / 具体 ID。

    两种路由都要认：
    - hash 路由（#/terminal/asset）：SPA 常见写法，路由在 fragment 里；
    - history 路由（/terminal/asset）：路由在 path 里。
    只有以 / 开头的 fragment 才当路由，`#section` 这种页内锚点退回 pathname。

    返回值统一成 path 形状（不带 #），同一条路由在两种模式下写法一致。
    取不到地址返回 None——调用方据此不写 page 字段，老数据也不会凭空多一个 /。
    """
    if not url:
        return None
    try:
        parts = urlparse(url)
    except ValueError:
        return None
    raw = parts.fragment if parts.fragment.startswith('/') else parts.path
    # 查询串也可能在 fragment 里（#/asset?page=2），一起剥掉。
    raw = raw.split('?', 1)[0].split('#', 1)[0]
    out = [':id' if _route_segment_is_id(seg) else seg
           for seg in raw.split('/') if seg]
    return '/' + '/'.join(out)


def page_of(doc):
    """由录制时读到的地址与标题，得到「这一步在哪个页面」。

    title 常常没有区分度（很多 SPA 从头到尾一个标签页标题），所以它只是展示用的
    首选值，route 才是划分依据；前端会在标题重复时自动退回 route。
    """
    doc = doc or {}
    route = normalize_route(doc.get('url'))
    if not route:
        return None
    title = (doc.get('title') or '').strip()
    return {'route': route, 'title': title or None}

# 无壳面板是独立进程，不归 Playwright 管：后端要是异常退出（调试时最常见的收场），
# 它就留在桌面上不走了，还占着一个临时 profile。退出时统一收掉。
_PANEL_PROCS = set()
_PANEL_PIDS = set()


def _kill_panel_procs():
    for pid in list(_PANEL_PIDS):
        try:
            winwindows.kill_tree(pid)
        except Exception:
            pass
    _PANEL_PIDS.clear()
    for proc in list(_PANEL_PROCS):
        try:
            proc.terminate()
        except Exception:
            pass
    _PANEL_PROCS.clear()


atexit.register(_kill_panel_procs)

# 面板窗口优先用系统 Edge 打开。Playwright 自带的是 Chrome for Testing，启动后顶部
# 必挂一条「仅适用于自动测试」的提示条——`--test-type`、`--disable-features=...`
# 都关不掉（v148 实测），而面板只有三四百像素宽，这条横幅能吃掉首屏一整行。
# Edge 的 --app 窗口没有这条，标题栏也干净。
_PANEL_BROWSERS = (
    r'C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe',
    r'C:\Program Files\Microsoft\Edge\Application\msedge.exe',
)
# 光有 index 不够：count 数到 1 也可能数错人。这里把「命中元素与目标的关系」一并算出来，
# 上层据此排除「指向别人」的候选（locators.hits_target），并给 index 找到的 nth 定位背书。
FIND_INDEX_JS = """(els, mark) => {
  const attr = '%s';
  const target = document.querySelector('[' + attr + '="' + mark + '"]');
  if (!target) return { index: -1, relation: 'gone' };
  const at = els.indexOf(target);
  if (at >= 0) return { index: at, relation: 'self' };
  for (let i = 0; i < els.length; i++) {
    if (els[i].contains(target)) return { index: i, relation: 'ancestor' };
  }
  for (let i = 0; i < els.length; i++) {
    if (target.contains(els[i])) return { index: i, relation: 'descendant' };
  }
  return { index: -1, relation: 'other' };
}""" % TARGET_MARK_ATTR
# 唯一候选快查：直接读那一个元素身上的标记，省一次 evaluate_all（录制时每步都要跑）。
CLEAR_MARK_JS = (
    "() => document.querySelectorAll('[%s]').forEach((el) => el.removeAttribute('%s'))"
    % (TARGET_MARK_ATTR, TARGET_MARK_ATTR)
)


def _read_js(name):
    with open(os.path.join(HERE, name), encoding='utf-8') as fp:
        return fp.read()


# 把匹配元素全部框出来并编号（人眼确认用）。见 overlay.js 里的两条约束。
def _png_side(png, offset):
    """从 PNG 的 IHDR 里读宽/高（字节流，不用引入图片库）。

    offset 16 是宽、20 是高，各 4 字节大端。
    """
    try:
        if len(png) >= offset + 4 and png[:8] == b'\x89PNG\r\n\x1a\n':
            return int.from_bytes(png[offset:offset + 4], 'big')
    except Exception:  # noqa: BLE001 - 读不出来就走兜底，不值得影响录制
        pass
    return None


def _candidate_rows(candidates, info, framework):
    """候选清单：每条命中了几个、生成时用的是哪条。只给界面看，不参与生成。

    只列**当前框架**那一组：Playwright 和 Robot 各有一套候选，混在一起列十几条，
    用户根本对不上号。顺序沿用录制时的排序（pool_for 已按该框架的偏好排好）。
    """
    adopted = (info or {}).get('desc')
    return [{
        'kind': candidate.get('kind'),
        'desc': candidate.get('desc'),
        'count': candidate.get('count'),
        'relation': candidate.get('relation'),
        'volatile': bool(candidate.get('volatile')),
        'vendor': bool(candidate.get('vendor')),
        'adopted': candidate.get('desc') == adopted,
    } for candidate in pool_for(framework, candidates)]


def _shot_error(exc):
    """把截图失败翻成一句人话。

    以前这里是 `except: return None`，前端只能写「没截到」——用户不知道是页面跳走了、
    浏览器关了，还是根本点得太快。失败原因必须跟着步骤走，弹窗里要说得出来。
    """
    text = str(exc) or exc.__class__.__name__
    low = text.lower()
    if 'target closed' in low or 'has been closed' in low or 'browser has been closed' in low:
        return '浏览器页面已经关了，截不到图'
    if 'context was destroyed' in low or 'navigat' in low:
        return '按下之后页面立刻跳转了，没来得及截'
    if 'timeout' in low:
        return '截图超时：按下这一刻页面正忙'
    if 'detached' in low or 'not attached' in low:
        return '页面结构正在变化，没来得及截'
    return '截图失败：' + text[:80]


OVERLAY_JS = _read_js('overlay.js')
CLEAR_OVERLAY_JS = (
    "() => { const el = document.getElementById('__autocase_boxes');"
    " if (el) {"
    # 浮层挂了 scroll / resize / ResizeObserver 三套监听，直接 remove 会让它们留在
    # window 上继续执行（下一批框一来就叠一套）。先让它自己摘干净再摘节点。
    " try { if (typeof el.__acCleanup === 'function') el.__acCleanup(); } catch (e) {}"
    " el.remove(); } return true; }"
)
# 录制时顺手把匹配元素的内容存下来：浏览器一关就再也查不到了，
# 而步骤栏、生成注释都要能说清「那两个元素分别是什么」。
# pick 可选：给一组 0 基下标时只取这几条（AI 选取用「前 4 条 + 录制时那一条」），
# 不传时仍取前 10 条（不唯一弹窗 / 录制时存匹配）。返回的 n 是元素在原匹配里的 1 基序号，
# 不能按返回列表的位置重新编号——跳着取时位置和真实序号对不上。
MATCH_SUMMARY_JS = """(els, pick) => {
  const indexes = Array.isArray(pick)
    ? pick
    : els.slice(0, 10).map((_, i) => i);
  return indexes
    .filter((i) => Number.isInteger(i) && i >= 0 && i < els.length)
    .map((i) => {
  const el = els[i];
  const row = el.closest('tr, li, [role=row], [role=listitem], dd, article');
  const clean = (s) => (s || '').replace(/\\s+/g, ' ').trim();
  const r = el.getBoundingClientRect();
  // 行矩形给「聚焦到哪一块」和缩略图用：只框按钮的话，6 个「删除」都在最右列，
  // 聚焦出来是一条竖缝，看不到张三/李四。框本身仍然画在元素上。
  const rr = row ? row.getBoundingClientRect() : null;
  return {
    n: i + 1,
    tag: el.tagName.toLowerCase(),
    text: clean(el.innerText || el.value || '').slice(0, 60),
    // 行文本是弹窗里区分「张三 / 李四」的主判据，40 字常把手机号和部门截掉；
    // 120 字够放一行表格，10 条候选也只多 1KB 左右。
    row: row ? clean(row.innerText).slice(0, 120) : null,
    visible: el.getClientRects().length > 0,
    // 视口坐标，给「不唯一」弹窗在截图上画框用。和截图同一时刻取，所以对得上。
    // 负数/超出视口的值原样保留，前端据此把框裁掉并标「在屏幕外」。
    x: Math.round(r.left),
    y: Math.round(r.top),
    w: Math.round(r.width),
    h: Math.round(r.height),
    row_x: rr ? Math.round(rr.left) : null,
    row_y: rr ? Math.round(rr.top) : null,
    row_w: rr ? Math.round(rr.width) : null,
    row_h: rr ? Math.round(rr.height) : null,
  };
  });
}"""
MAX_MATCH_ITEMS = 10
# 录制中多久没「动作」就自动停。判的是**最后一次活动**，不是录制总时长：
# 一直在点就一直活着，录几个小时都不停。活动 = 真正录成步骤的页面事件（点击/输入/
# change/拾取）+ 面板上的任何命令；面板轮询（GET current/events）不算，滚动和悬停
# 也不算（它们只画拾取高亮框）。
# 原来 15 分钟太短：核对导出文件、翻日志、开个会回来就发现已经停了，29 步白录一半。
# 半小时既够人走开一会儿，又不至于让人忘了还开着一个浏览器。
IDLE_SECONDS = 30 * 60
# 停止后浏览器继续开着（用户还要拾取元素、验证断言），但不能永远占着：
# 一小时没有任何命令就自己收掉。
STOPPED_IDLE_SECONDS = 60 * 60
# 事件泵的间隔。Playwright 同步 API 只在调用期间分发事件，binding 回调又只能入队，
# 所以这个值直接决定「页面上的动作 → Python 计数」的延迟。原来 150ms：点完一下，
# 元素早被页面卸掉了，再去数就是 0（未核实）。压到 30ms，按下鼠标的那次预计数
# 才来得及在 click 之前跑完；代价只是录制线程每秒多醒几次。
PUMP_MS = 30
# 就地回放的单步超时。Playwright 默认 30s，放在回放里就是「点一下停止要等半分钟」——
# 命令队列要等当前这一步的同步调用返回才能被处理。
# 但也不能压太狠：5s 会把「查询要 8 秒才出结果」误判成定位失效，
# 而报错文案一样是 Timeout，用户会照着去改定位。10s 能把「慢」和「坏」分开。
REPLAY_STEP_TIMEOUT = 10000
REPLAY_NAV_TIMEOUT = 20000
# 恢复用。录制本身不靠 Playwright 的动作，改默认超时不影响录制。
DEFAULT_TIMEOUT = 30000
# 按下鼠标时的预计数缓存多久：拖拽、按下后移开鼠标都不会有 click，过期就丢。
PRECOUNT_TTL = 5.0
# 最多留几条：只可能命中紧接着的那次 click，不需要攒。
PRECOUNT_MAX = 8
# 输入框每敲一个字符就来一条 fill。同一条元素在这个窗口内复用同一张图：
# 页面没变，重截只是白白多花 50~80ms。
FILL_SHOT_REUSE = 1.5
# 截图自己最多等多久。等待期间录制线程是停着的，不能按 Playwright 默认的 30 秒等：
# 页面真在跳转时它会一直卡到超时，把后面的点击全堵在队列里。
SHOT_TIMEOUT_MS = 1500
# 录屏帧：Chromium 的 screencast 是「画面变了才推帧」，静止时 0 帧。
# 1600×1000 q60 在 120 行表格上实测约 101KB/帧，10 帧环形缓冲约 1MB。
# 保留 10 帧是为了等事件泵把帧收齐：点击时取「时间戳 ≤ 按下时刻」的最后一帧，
# 即使当前帧还在队列里，前一帧也一定是按下之前渲染的。
CAST_MAX_FRAMES = 10
CAST_MAX_WIDTH = 1600
CAST_MAX_HEIGHT = 1000
CAST_QUALITY = 60
# 每步一张图，一次录制几百步：200 张 × 100KB 约 20MB，够回看，也不至于把内存撑爆。
MAX_SHOTS = 200
# 「回到这一步的页面」用记下来的地址重新打开，不走浏览器后退：
# 实测后退会被登录跳转留下的历史条目带偏（URL 落到 /login，前进也回不去）。
# 静音 4 秒是给 SPA 连续几次 framenavigated 上报留的窗口。
NAV_MUTE_SECONDS = 4.0
# goto 到 domcontentloaded 时列表还是空壳，等一拍再框，否则什么都数不到。
GOTO_SETTLE_MS = 900
GOTO_TIMEOUT_MS = 20000
COMMAND_TIMEOUT = 60
# 关闭浏览器这类命令不能把请求线程拖住：关不掉就让线程自己退出。
CLOSE_TIMEOUT = 8
# 「定位详情」最多带回多少个匹配元素：弹窗里再多人也没法一条条看，40 已经够判断了。
LOCATE_MAX_ITEMS = 40
# select 的点击由 change 表达，一律不单独记 click；label 只在真的关联了表单控件时丢弃
# （树组件常用 <label> 当节点，如 label.mdc-tree-node__label，那种点击必须录成步骤）。
PICK_OFF_TAGS = ('select',)
NON_TEXT_INPUT_TYPES = ('button', 'submit', 'reset', 'checkbox', 'radio')
# 被录制页面里的浮层：只显示最近几步，避免面板过高挡住应用。
HUD_RECENT_STEPS = 3
# 悬浮面板与屏幕边缘的留白：贴死看着像被切掉了，留 12px 才像「浮在上面」。
PANEL_FLOAT_GAP = 12
# 收起后留在屏幕右缘的把手宽度（CSS 像素）。必须和嵌入模式收起后那条窄栏同宽（36 CSS），
# 否则两种收起态的宽度差出三分之一，看着像两套东西。
# 面板窗口本身收不到这么窄——Chromium 有最小窗口宽（实测请求 400 CSS 宽被系统撑到 514），
# 只能整扇移出屏幕，露一条边当把手。
PANEL_PEEK_CSS = 36
# 收起时额外上移多少（CSS 像素）：把 --app 窗口自带的标题栏整条推到屏幕上边外，
# 否则屏幕右缘那一条的顶端会露半个标题栏（图标加半颗按钮）。
PANEL_CAPTION_CSS = 34
# 面板窗口的宽度下限（CSS 宽）：再窄配置卡里的字段就挤成竖排了。
# 420 就是嵌入模式面板「收起行」时的宽度，两边对齐。
PANEL_MIN_CSS = 420
# 并排时页面至少要留这么多 CSS 宽，否则被测系统会退化成移动版布局。
PAGE_MIN_CSS = 520
# 定位确认弹窗的设计宽度（CSS）。弹窗按 min(1180px, 100vw - 32px) 排，而面板窗口只有
# 420~900：600 宽时弹窗只能拿到 568，掉进单列，1600 宽的帧缩到 534（0.33 倍），图上
# 13px 的字只剩 4px——等于没有图。弹窗出现时把面板窗口临时放到这个宽度，弹窗自己
# 就回到双栏。低于 LOC_DIALOG_MIN_CSS 直接不放宽：那样只是把单列拉大，图还是读不出。
LOC_DIALOG_CSS = 1180
LOC_DIALOG_MIN_CSS = 980
LOC_DIALOG_HEIGHT_CSS = 840
# 放大后离屏幕边缘留白：贴死看着像全屏了，也不方便看到背后的窗口。
LOC_DIALOG_MARGIN_CSS = 20
# 浏览器自己知道这次导航的起因（刷新 / 前进后退 / 普通跳转），读它比拿「URL 变没变」猜准。
# 同时带回 timeOrigin：它是当前 document 的身份。SPA 在启动时会做 same-document 导航
# （pushState / hash 变化），Playwright 对每一次都会再发一个 framenavigated，但
# performance 里那条 navigation entry 始终是首次加载的，于是「刷一次」会被上报三四遍。
# 用 timeOrigin 判「是不是同一个 document」，重复上报就一眼能看出来。
NAV_INFO_JS = (
    "() => { try { const e = performance.getEntriesByType('navigation')[0];"
    ' return { type: e ? e.type : null, origin: performance.timeOrigin || null,'
    ' title: document.title || null } }'
    ' catch (err) { return null } }'
)


class _PageCast:
    """一个页面的录屏帧环形缓冲。

    为什么不用 page.screenshot：那条命令是跨进程发的，从页面 pointerdown 到它真正
    拿到帧要经过「binding 入队 → 30ms 泵 → 数候选」≈100ms，而页面里的 location.href
    是同步的，8~30ms 就换文档了。截图命令到达时，导航已经提交，拿回来的是新页面，
    而且不报错。实测按下即跳转时 8/8 都截到新页面。

    screencast 是浏览器在**画面变化时主动推帧**，帧在页面线程里就已经生成，导航
    抢不走。后端只留最近 CAST_MAX_FRAMES 帧，点击时按 payload 里的 _t（页面时钟）
    挑「时间戳 ≤ 按下时刻」的最后一帧。静止页面上可能只有一帧、时间戳很旧，但画面
    本来就没变，它仍然是正确的那一帧。

    ack 必须立刻发：Chromium 收不到 ack 就不再推下一帧。
    """

    def __init__(self, cdp):
        self.cdp = cdp
        self.frames = deque(maxlen=CAST_MAX_FRAMES)
        self.ok = False
        # ack 不在帧回调里发：回调是在事件分发中间执行的，那里再走一次 CDP
        # 会把 binding 事件挤后。实测回车提交表单时 press 会被 goto 吃掉。
        # 先记下来，等这一轮 wait_for_timeout 结束再统一发。
        self._acks = []

    def start(self):
        self.cdp.send('Page.startScreencast', {
            'format': 'jpeg',
            'quality': CAST_QUALITY,
            'maxWidth': CAST_MAX_WIDTH,
            'maxHeight': CAST_MAX_HEIGHT,
            'everyNthFrame': 1,
        })
        self.ok = True

    def on_frame(self, params):
        try:
            self.frames.append((params['metadata']['timestamp'],
                                params['data'],
                                params.get('metadata') or {}))
        except Exception:
            return
        self._acks.append(params['sessionId'])

    def flush_acks(self):
        pending, self._acks = self._acks, []
        for session_id in pending:
            try:
                self.cdp.send('Page.screencastFrameAck', {'sessionId': session_id})
            except Exception:
                # 页面正在销毁 / CDP 断开：下一帧自然会停，不需要额外处理。
                pass

    def pick(self, t_ms):
        """取时间戳 <= t_ms 的最后一帧。t_ms 是页面里的 epoch 毫秒。"""
        if not t_ms:
            return None
        for ts, data, meta in reversed(self.frames):
            try:
                if ts * 1000 <= float(t_ms) + 1:
                    return ts, data, meta
            except (TypeError, ValueError):
                continue
        return None

    def stop(self):
        try:
            if self.ok:
                self.cdp.send('Page.stopScreencast')
        except Exception:
            pass
        self.ok = False
        self.frames.clear()
# 点击之后这么短时间内到达的导航算「这次点击的结果」，不单独记一步 goto。
# 用一次性窗口而不是「上一步是不是 click」：后者会让点击之后的刷新、以及任何
# 「点完按钮页面自己跳」都永久丢失（刷新那条 bug 的根因）。
NAV_FROM_CLICK_SECONDS = 1.5
STEP_TITLES = {'goto': '打开', 'reload': '刷新', 'click': '点击', 'fill': '输入', 'select': '选择',
               'press': '按键', 'dialog': '弹窗',
               'new_page': '标签页', 'assert': '断言', 'wait': '等待', 'sleep': '等待',
               'slider': '滑块验证', 'captcha': '验证码识别', 'close': '关闭浏览器',
               # 下面几类也要有名字：元素下拉的「第 N 步 · xx」直接取这张表，
               # 缺了就会把内部类型名（capture / upload）暴露给用户。
               'call': '动作', 'upload': '文件操作', 'download': '文件操作', 'capture': '提取变量'}
STATUS_LABELS = {'unique': '唯一定位', 'fragile': '结构定位', 'ambiguous': '定位不唯一', 'stale': '定位已变化'}
STATUS_TONES = {'unique': 'ok', 'fragile': 'warn', 'ambiguous': 'bad'}
def _check_nav_url(url):
    """「打开页面」只接受 http/https 且带主机名。

    手动插入一步和就地改地址共用这一条：两处各写一遍校验，迟早有一处漏。
    """
    url = (url or '').strip()
    parsed = urlparse(url)
    if parsed.scheme not in ('http', 'https') or not parsed.netloc:
        raise RecordingError('地址必须是 http 或 https')
    return url


# 就地编辑允许改的字段。参数类字段只改值；target_alias 是「换元素」的入口——
# 传的是拾取到的别名，后端解析成完整 target 再替换（见 _replace_step_target）。
EDITABLE_FIELDS = {
    # 输入：改要填的内容，也换目标元素（拾错输入框、或这步的定位失效了）。
    # 以前只给 value，等于「定位坏了只能重录」，而输入框是最容易点错的一类元素。
    'fill': ('value', 'target_alias'),
    'select': ('value', 'label'),
    'goto': ('url',),
    'sleep': ('seconds',),
    # 按键改键名；弹窗改「确定 / 取消」——录制时一律 accept，要 cancel 只能在这里改。
    'press': ('value',),
    'dialog': ('value',),
    # 断言和等待只差「最长等待」这一个参数，所以两者都能就地改等待与刷新节奏。
    # 改成 0 秒会从等待退回立即断言，step type 跟着变。
    # intent 是整条替换：改期望值、换类型、行断言改列，都走这一条（validate 统一校验）。
    'assert': ('timeout', 'interval', 'reload', 'intent'),
    'wait': ('timeout', 'interval', 'reload', 'intent'),
    # 点击：执行前等待（先等元素出现再点）、失败重试（次数 / 间隔），以及换目标元素
    # （点错、定位失效时就地重拾）。重试和等待是两个开关：一个管「还没出来」，一个管
    # 「出来但这一下点不中」。
    'click': ('settle', 'retry', 'target_alias'),
    # 滑块 / 验证码的参数都在 step 上（不是 target）：改它不碰页面，纯数据。
    'slider': ('selector', 'attempts', 'timeout', 'model'),
    # 提取变量是纯读操作：改取法、改第几个数字、改变量名都不碰页面，停止录制后也能改。
    # 换元素走统一的 target_alias。wait 是「提取前再等几秒」：页面刷新后元素在、
    # 内容还是上一轮的，读早了会存到旧数值（实测踩过几次）。
    'capture': ('mode', 'nth', 'var', 'target_alias', 'wait'),
    'captcha': ('selector', 'input_selector', 'charset', 'length', 'attempts', 'timeout', 'model'),
    # 接口步骤的三块都是纯数据：整块替换，前端弹窗总是提交完整对象。
    # 校验和取值跟着请求一起改，避免出现「地址换了、校验还指着旧字段」的半新半旧状态。
    'request': ('request', 'checks', 'captures'),
    # 导入：换文件（path 由前端传资产相对路径），换控件（target_alias）。
    # 下载：换校验条件，换触发按钮。
    'upload': ('file', 'target_alias'),
    'download': ('expect', 'target_alias'),
}
CAPTCHA_CHARSETS = ('digits', 'alnum', 'any')
MAX_VALUE_LENGTH = 500
# 新录入的点击默认带「执行前等待」（面板上那个闹钟）：先等元素可见再点。
# 不补历史草稿——同一个录制重新生成时，不该凭空多出一堆等待。
DEFAULT_SETTLE_SECONDS = 5

# 录制时的接口旁听：面板里那排「刚录到的请求」。
# 只留最近 50 条——够覆盖一次操作流程，再多也没人往下翻。
# 响应体存两份：preview 是列表里那点摘要（认得出是哪个请求），response_body 是
# 给「看响应」弹窗用的全文，上限 256KB——够看清结构，又不至于把 50 条池子撑到几百兆。
API_LOG_MAX = 50
API_BODY_MAX = 2000
API_VIEW_MAX = 256 * 1024
API_BODY_SKIP_BYTES = 512 * 1024
API_TEXT_TYPES = ('application/json', 'text/', '+json', 'application/xml',
                  'application/javascript')
# 这些头每台机器都不一样（Host / UA / Accept-Encoding），照抄进脚本只会让回放
# 换个环境就失败。真正要带的是 Content-Type、Authorization、X-* 这类业务头。
API_SKIP_HEADERS = ('host', 'content-length', 'connection', 'accept-encoding',
                    'user-agent', 'accept', 'origin', 'referer', 'accept-language',
                    'sec-fetch-mode', 'sec-fetch-site', 'sec-fetch-dest')


def default_settle(kind):
    """新录入的步骤要不要带默认等待。只有点击带，别的类型没有「先等可见」这层语义。"""
    return {'timeout': DEFAULT_SETTLE_SECONDS} if kind == 'click' else None


CAPTURE_WAIT_MAX = 30


def _clamp_capture_wait(value):
    """提取前的等待秒数：空值当 0，范围 0~30。

    和点击的 settle 不是一回事：settle 等的是「元素出现」，而这里元素早就出现了，
    只是内容还没被接口刷成新的。所以是固定等待，不是条件等待。
    """
    if value in (None, ''):
        return 0.0
    try:
        seconds = float(value)
    except (TypeError, ValueError):
        raise RecordingError('等待时间必须是数字')
    if not 0 <= seconds <= CAPTURE_WAIT_MAX:
        raise RecordingError('等待时间需在 0 ~ %d 秒之间' % CAPTURE_WAIT_MAX)
    return seconds


def _capture_conf(mode, nth, var, wait):
    """提取配置。wait 为 0 就不写这个键：生成时不会凭空多一行 Sleep。"""
    conf = {'mode': mode, 'nth': nth, 'var': var}
    if wait:
        conf['wait'] = wait
    return conf
# 文本框里这些键只改文本或移光标，结果由紧随其后的 fill 全量表达（见 _press_only_edits_text）。
TEXT_EDIT_KEYS = frozenset([
    'Backspace', 'Delete', 'ArrowUp', 'ArrowDown', 'ArrowLeft', 'ArrowRight',
    'Home', 'End', 'PageUp', 'PageDown', 'Space',
])
# textarea 里回车是换行，同样被 fill 覆盖；单行输入框里的回车是提交，必须保留。
TEXTAREA_EDIT_KEYS = TEXT_EDIT_KEYS | {'Enter'}


def _press_only_edits_text(step):
    """这条 press 是否只是「改文本 / 移光标」，其结果会被紧接着的 fill 完整覆盖。

    只看按键和元素类型。单行输入框里的 Enter 是提交表单，Escape 是取消浮层，
    都不能吞；Tab 是跳焦点，更不能吞。
    """
    key = (step.get('value') or '').split('+')[-1]
    snap = ((step.get('target') or {}).get('snap') or {})
    tag = snap.get('tag')
    if tag == 'textarea':
        return key in TEXTAREA_EDIT_KEYS
    if tag == 'input':
        return key in TEXT_EDIT_KEYS
    return False


def vanished_primary(ordered):
    """点击 / 回车把页面带走了：这一步的元素已经不在当前 document 上，所有候选都数不到。

    这不是「定位写错了」，而是「计数的时候页面已经翻篇」。用快照里语义最强的那条顶上，
    count 记 0 表示没核实过，界面上会提示复核。

    不这么兜底的话，凡是会跳转的步骤（点链接、回车提交表单）都会因为没有唯一候选
    而在生成时被整体拒绝——而这恰恰是录制里最常见的一类步骤。
    """
    if not ordered or any(c.get('count', 0) > 0 for c in ordered):
        return None
    return dict(ordered[0], count=0)


def _clamp(value, low, high, default):
    """把表单里的数字收进区间。

    传了空串、None、或者被输入法带进来的中文，都退回默认值——
    不要因为一个可选字段填错，就让用户已经拾取好的这一步整体插不进去。
    """
    try:
        number = int(float(value))
    except (TypeError, ValueError):
        return default
    return max(low, min(number, high))


def _clean_expect(expect):
    """下载校验条件归一。插入和改参数共用一份规则，避免两个入口对同一组数字给出不同结论。

    min_rows 写成一千万、timeout 写成半小时，都会让一次回放卡到没法用；
    parse 认不出来就退回 none（只看存在和体积），不要因为一个可选字段就整步失败。

    min_rows_var 和 min_rows 二选一：导出条数本身是页面上的数时，用变量表达
    「至少和页面说的一样多」，那条固定数字就作废（回放优先读变量）。
    """
    expect = expect if isinstance(expect, dict) else {}
    parse = str(expect.get('parse') or 'none').strip().lower()
    if parse not in ir.DOWNLOAD_PARSERS:
        parse = 'none'
    min_rows_var = str(expect.get('min_rows_var') or '').strip()
    if min_rows_var:
        try:
            min_rows_var = ir.check_var_name(min_rows_var)
        except ValueError as exc:
            raise RecordingError(str(exc)) from exc
    return {
        'name': str(expect.get('name') or '').strip()[:80],
        'min_bytes': _clamp(expect.get('min_bytes'), 0, 1024 * 1024 * 1024, 0),
        'parse': parse,
        'min_rows': _clamp(expect.get('min_rows'), 0, 1000000, 0),
        'min_rows_var': min_rows_var,
        # 导出文件通常自带表头，而 min_rows_var 取的是页面上的「共 N 条」（数据行）。
        # 不补这几行，「至少 N 行」会被表头凑数：少导一条（N-1 条 + 表头）照样通过。
        # 只在变量模式里生效，固定数字模式填的就是文件行数，用户自己心里有数。
        'header_rows': _clamp(expect.get('header_rows'), 0, 50, 0),
        'timeout': _clamp(expect.get('timeout'), 5, 180, 30),
    }


class RecordingError(Exception):
    pass

class RecordingBusy(RecordingError):
    """已有一个正在进行的录制。"""


def _group_seq_of(gid):
    """从 g7 这种 id 里取序号，恢复存档时用来接着往下发号。"""
    text = str(gid or '')
    if text.startswith('g') and text[1:].isdigit():
        return int(text[1:])
    return 0


class RecordingSession(object):
    _current = None
    _current_lock = threading.Lock()

    def __init__(self, base_url, headless=False, driver=None, panel_url=None,
                 panel_ratio=0.45, hud_panel=False, embed_url=None,
                 ask_daemon=None, ask_model=None, ask_config=None, workspace=None,
                 framework=None, panel_float=False, panel_width=520,
                 restore_steps=None, draft_id=None, theme=None, palette=None, restore_teardown=None,
                 restore_actions=None, restore_groups=None, draft_title=None):
        self.id = uuid.uuid4().hex
        self.base_url = base_url
        # 这次录制要按哪个框架生成。以前它只活在前端 state 和面板 URL 里，后端每次请求
        # 都各自兜底成 playwright-ts——面板丢了参数时定位会静默换写法，界面上看不出来。
        self.framework = (framework or '').strip() or None
        # 录制窗口（嵌入外壳 / 并排面板 / 回放窗口）都是全新的浏览器 profile，
        # localStorage 里没有主窗口那份 ac-theme。主题只能随地址带过去，
        # 否则这些窗口会退回系统偏好（Playwright 默认还是浅色），一片白。
        self._theme = theme if theme in ('dark', 'light') else None
        # 配色同样只认三种合法值，非法值忽略，让前端按默认靛蓝处理。
        self._palette = palette if palette in ('indigo', 'sage', 'glacier') else None
        # 工作区在录制开始时可能还没填（用户可以边录边配）。为空时动作库只在内存里，
        # 封装的调用照常工作，只是关掉窗口就没了——界面上会明说。
        self.workspace = str(workspace) if workspace else None
        self.status = 'starting'
        self.error = None
        # 停止收尾的两个阶段，前端弹窗靠它们决定「继续转圈」还是「可以消失」：
        # closing = 已经在关（不再接命令），close_done = 浏览器真的关完了。
        self._closing = False
        self._shutdown_done = False
        self._headless = headless
        # 录制期常驻的解析进程：起停都跟着录制走，失败只影响解析速度。
        # 测试里传 False 关掉，否则每个浏览器用例都会真起一个 opencode。
        self._ask_enabled = (os.environ.get('RECORDING_ASK_DAEMON', '1').lower()
                             not in ('0', 'false', 'no')) if ask_daemon is None else bool(ask_daemon)
        self._ask_model = ask_model
        self._ask_config = ask_config or {}
        self._ask = None
        # 仅供测试：在录制线程内、进入循环前调用 driver(session, page) 模拟用户操作。
        self._driver = driver
        # 嵌入模式：主页面是 AutoCase 外壳页，被测系统在它的 iframe 里。
        # 此时不再开第二个窗口，左侧宽度 = 窗口宽度 - 面板宽度。
        self._embed_url = embed_url
        self._embed = bool(embed_url)
        self._app_origin = '{0.scheme}://{0.netloc}'.format(urlparse(base_url))
        # 并排模式：额外开一个窗口加载前端录制页，与被测页面左右摆开。
        self._panel_url = panel_url
        self._panel_ratio = panel_ratio if 0.2 <= panel_ratio <= 0.8 else 0.45
        # 悬浮模式：被测页面独占整屏，面板作为置顶窄条浮在右侧。
        # 默认关闭：面板压在页面上，页面右侧那一截其实看不见，操作时两边都不舒服；
        # 并排（下面 _layout_native）页面完整可见，占比又和嵌入模式一致。
        self._panel_float = bool(panel_float)
        # 面板宽按 **CSS 像素** 存，和嵌入模式里那块面板同口径（那里也是 420/600 CSS）。
        # 摆窗口时再乘显示器缩放比折成物理像素，两种模式看起来才一样宽。
        self._panel_width = int(panel_width) if isinstance(panel_width, int) else 520
        self._panel_hidden = False
        # 回放期间自动收起面板的标记：只有「是我们收的」才由我们展开。
        self._replay_panel_auto = False
        self._panel_context = None
        self._panel_page = None
        # 面板的「无壳窗口」形态（Windows + 有头）：独立 Chromium 实例跑 --app，
        # 没有标签栏和地址栏，看起来就是 AutoCase 自己的侧栏。
        # 这条路走不通（非 Windows / 起不来）就退回同浏览器的第二个窗口。
        self._panel_proc = None
        self._panel_profile = None
        self._panel_hwnd = 0
        # 面板窗口是否正被「定位确认弹窗」临时放大着。放大期间粘合是停掉的，
        # 选完必须把两边重新摆一次，否则以后拖页面面板不跟。
        self._panel_expanded = False
        # 调试回放窗口：独立 context，和录制 context 隔离。
        # 关键：录制 context 会给每个新页面补一条 new_page 步骤（见 _handle_new_page），
        # 回放页要是开在同一个 context 里，步骤列表会凭空多一步。
        self._replay_context = None
        self._replay_page = None
        self._replay_closing = False
        # 正在关闭：关窗要几百毫秒到几秒（Playwright 收 context + 面板进程），
        # 这期间录制线程还活着但不再处理命令，接口要立刻回「录制已结束」而不是排进队列等超时。
        self._closed = False
        # 被测窗口的 HWND 与「粘合」线程：拖其中一个，另一个跟着走。
        self._main_hwnd = 0
        self._glue = None
        self._chromium_path = None
        # 页面内悬浮面板默认关闭，只保留操作点的即时徽标。
        self._hud_panel = hud_panel
        self._lock = threading.RLock()
        # 录制时旁路记下的接口请求（最近 API_LOG_MAX 条），只给面板的请求池用。
        # 独立一把锁：它由录制线程的事件回调写、由 Flask 线程读，和主锁混用会让
        # 「取快照」和「记一条请求」互相等，录制窗口会卡。
        self._api_log = []
        self._api_seq = 0
        self._api_lock = threading.Lock()
        self._ready = threading.Event()
        self._commands = queue.Queue()
        # Playwright 回调只入队，真正的同步调用在录制线程的循环里执行（在回调内调用会死锁）。
        self._inbox = queue.Queue()
        self._errors = []
        # 最近一次画框落在哪个 frame：清除时不必遍历所有页面。
        self._overlay_frame = None
        self._events = []
        self._steps = []
        # 就地续录的锚点：录到的下一步落在这个步骤后面，而不是列表末尾。None = 末尾。
        # 存的是步骤对象本身，不是编号：插入/删除/拖动都会重编号，编号一变锚点就指错。
        self._insert_after = None
        # 就地回放：在**录制用的这个浏览器**里按步骤执行，失败停在原地不关窗口。
        # 和 replay.py 的区别是那边另起一个浏览器求结论，这边复用现场求「改完能接着验」。
        # None = 没跑过；dict 结构见 replay_snapshot()。
        self._replay = None
        # 长等待里被「插队」处理命令时，不属于快通道的命令原样存这儿，
        # 等这一步跑完再按原顺序处理（queue.Queue 没法塞回队头）。
        self._deferred = []
        # 具名动作库：项目级（.autocase/actions.json）+ 本次会话新封装的。
        # 读不出来只是没有可复用的动作，不该让录制起不来。
        try:
            self._actions = actions_mod.load(self.workspace)
        except Exception:  # noqa: BLE001
            self._actions = {}
        self._actions_error = None
        # 分组：只收拢，不封装。步骤上带 group = 组 id，这里只存名字。
        # 成员不单独存——「连续几步 group 相同」就是成员，这样永远不会出现「组里有洞」。
        self._groups = {}
        self._group_seq = 0
        self._picks = []
        # 回放里 healer 修过的定位。每条都能撤销：改定位是「事后推测」，
        # 推错的代价是脚本静默点错，必须留一条退路。
        self._heal_history = []
        # 元素身份 → 别名。同一个元素复用同一个别名，不同元素撞名时加后缀（见 _alias_for）。
        self._alias_keys = {}
        # 存档续录：这份会话是从哪条草稿恢复的，再次保存时覆盖同一条。
        self._draft_id = draft_id
        # 存档名。前端每个窗口各存一份 config，面板里保存的名字主窗口看不到，
        # 所以把名字挂在会话上一起回给所有窗口（保存 / 续录时写入）。
        self._draft_title = (draft_title or '').strip() or None
        # 恢复后浏览器的第一次导航对应存档里的「打开页面」，不能再记一条 goto。
        self._restored = False
        # 后置处理：{'action': <动作 id>, 'args': {...}}，指向动作库里一个具名动作。
        # 它不在 _steps 里，所以不参与编号、拖拽和定位复核；只在生成和回放时被追加。
        self._teardown = None
        self._restore(restore_steps or [], restore_teardown, restore_actions, restore_groups)
        self._wired = set()
        self._last_url = {}
        # frame id → 当前 document 的身份（performance.timeOrigin）。同一个 document
        # 只会有一条 navigation entry，重复的 framenavigated 靠它去重。
        self._doc_stamp = {}
        # 新标签页已经由 new_page 那一步表示过的首次导航，不该再判成一次跳转。
        self._skip_nav = set()
        # 「回到这一步的页面」是录制器自己发起的导航：不能记成用户跳转了一步，
        # 否则每回去看一次就多一条 goto。时间窗而不是一次性标记，因为 SPA 一次
        # goto 会连续上报几次 framenavigated。
        self._nav_mute_until = 0.0
        # 离开时的地址：用户从「回去看」的页面选完，得能回到刚才停的地方。
        self._return_url = None
        # frame id → 最近一次点击的时间。用来判断「这次导航是不是点击引起的」，取用即失效。
        self._pending_click = {}
        # mark → (时间, 候选计数, 同名元素快照, 按下那一刻的截图)：pointerdown 时先数一遍，
        # click 命中后即取走。下拉项、选中态这类元素会被点击自己从 DOM 上带走，
        # click 回来再数只能数到 0；同一时刻截的图也是唯一能证明「点的是哪一个」的东西。
        self._precounts = {}
        # 每步的截图：shot_id → {data, mime, w, h}。只在内存里，会话关闭即清。
        self._shots = {}
        # 页面 id → _PageCast。录屏帧是「点击前那一帧」的唯一可靠来源，见 _PageCast。
        self._casts = {}
        # 重新接上新页面时，旧页面的 cast 要停掉：不然 Chromium 会一直给已销毁的页面编码。
        self._cast_pages = {}
        # 输入/按键没有 pointerdown 那个时机，只能事件到达时截。fill 每个字符来一条，
        # 同一元素短时间内沿用上一张，否则打字会被「每个字符一张 80ms 的图」拖死。
        self._fill_shots = {}
        self._pick = False
        # 暂停录制：浏览器照常可用，但操作不再记为步骤（同 Playwright codegen 的 Pause）。
        self._paused = False
        self._opened = False
        self._last_activity = time.time()
        self._browser = None
        self._context = None
        # 停止录制时抓一份 cookie / localStorage 快照。生成的脚本要在真实环境里跑一遍
        # 才能算验证，而登录态属于环境、不属于脚本 —— 不能写进用例，只能由运行器注入。
        # 只在内存里放一份，落盘由调用方用临时文件处理（里面有会话凭据）。
        self._storage_state = None
        self._thread = threading.Thread(target=self._run, name='recording-%s' % self.id[:8], daemon=True)

    # ---- 会话管理（Flask 线程调用）----

    @classmethod
    def start_new(cls, base_url, headless=False, driver=None, panel_url=None,
                  panel_ratio=0.45, hud_panel=False, embed_url=None,
                  ask_daemon=None, ask_model=None, ask_config=None, workspace=None,
                  framework=None, panel_float=False, panel_width=520,
                  restore_steps=None, draft_id=None, theme=None, palette=None, restore_teardown=None,
                  restore_actions=None, restore_groups=None, draft_title=None):
        with cls._current_lock:
            current = cls._current
            if current is not None and current.status in ('starting', 'recording'):
                raise RecordingBusy('已有正在进行的录制，请先停止或取消')
        # 上一轮停止后浏览器还开着，开新的之前必须收掉，否则会留下一个没人管的窗口。
        if current is not None:
            current.dispose()
        session = cls(base_url, headless=headless, driver=driver, panel_url=panel_url,
                      panel_ratio=panel_ratio, hud_panel=hud_panel, embed_url=embed_url,
                      ask_daemon=ask_daemon, ask_model=ask_model, ask_config=ask_config,
                      workspace=workspace, framework=framework,
                      panel_float=panel_float, panel_width=panel_width,
                      restore_steps=restore_steps, draft_id=draft_id, theme=theme, palette=palette,
                      restore_teardown=restore_teardown,
                      # 这两个漏传过一次：步骤恢复了，但步骤上只有组 id、名字在 groups 里，
                      # 结果续录进来每一段都叫「分组」；只收拢的动作也变成「动作已删除」。
                      restore_actions=restore_actions, restore_groups=restore_groups,
                      draft_title=draft_title)
        with cls._current_lock:
            cls._current = session
        session._thread.start()
        session._ready.wait(COMMAND_TIMEOUT)
        if session.error:
            raise RecordingError(session.error)
        if session.status != 'recording':
            raise RecordingError('录制未能启动')
        return session

    @classmethod
    def restore_only(cls, base_url='', workspace=None, framework=None,
                     restore_steps=None, draft_id=None,
                     restore_teardown=None, restore_actions=None, restore_groups=None,
                     draft_title=None):
        """只把存档的步骤装进会话，**不启动浏览器**，直接停在 stopped。

        用途是「只想重新生成一次任务书」：从记录页点一下，步骤就出现在录制页，
        不用为了看一眼步骤把浏览器打开再关掉。语义上等同「录完已经停止」的会话：
        生成、改步骤、删除、排序都能用；回放、拾取、继续录这类要碰浏览器的操作
        会立刻得到「录制已结束」，和停止后的行为一致（`_call` 先看 `_closed`，
        不会去等一个根本不存在的线程）。

        不传 driver / headless：没有浏览器可开，这些参数没有意义。
        """
        with cls._current_lock:
            current = cls._current
            if current is not None and current.status in ('starting', 'recording'):
                raise RecordingBusy('已有正在进行的录制，请先停止或取消')
        # 上一轮的浏览器（嵌入模式停止后可能还开着）先收掉，和 start_new 一致。
        if current is not None:
            current.dispose()
        session = cls(base_url or '', headless=True, driver=None,
                      panel_url=None, hud_panel=False, embed_url=None,
                      # 不启常驻解析进程：它只在录制时有用，这里凭空起一个只会白占内存。
                      ask_daemon=False,
                      workspace=workspace, framework=framework,
                      restore_steps=restore_steps, draft_id=draft_id,
                      restore_teardown=restore_teardown,
                      restore_actions=restore_actions, restore_groups=restore_groups,
                      draft_title=draft_title)
        # 线程不启动，但 _thread 对象要留着：_call 用 is_alive() 判断，未启动就是 False。
        session.status = 'stopped'
        session._closed = True
        session._ready.set()
        with cls._current_lock:
            cls._current = session
        return session

    @classmethod
    def current(cls):
        return cls._current

    @classmethod
    def dispose_current(cls, timeout=CLOSE_TIMEOUT):
        """把当前会话的浏览器收掉（应用退出、测试 teardown 用）。"""
        current = cls._current
        if current is not None:
            current.dispose(timeout=timeout)

    def set_pick(self, on):
        return self._call('set_pick', on=bool(on))

    def set_pause(self, on):
        """暂停 / 继续录制（浏览器保持可用，暂停期间的操作不入库）。"""
        return self._call('set_pause', on=bool(on))

    def open_replay_window(self, framework=None):
        """在录制浏览器里另开一个窗口跑调试回放。

        用独立 context，不挂在录制 context 下——否则「开窗口」本身会被记成一步
        new_page。窗口关闭时由 _on_replay_context_closed 收掉回放沙箱。
        """
        return self._call('replay_window', timeout=25, framework=framework or '')

    def close_replay_window(self):
        """关掉回放窗口（用户点「退出」或录制结束收尾时用）。"""
        return self._call('replay_window_close', timeout=15)

    def stop(self):
        """停止记录，并把录制浏览器关掉（嵌入模式除外：那是用户的操作界面）。

        停止后生成、回放、改步骤都不依赖那个窗口；定位复核已经在停止的那一刻
        算完写进步骤，所以没有「留着窗口再修一下」的诉求。
        """
        # 停止即结束：浏览器已经关了、录制线程也退了，再点一次不该报「录制已结束」。
        thread = getattr(self, '_thread', None)
        if thread is None or not thread.is_alive() or getattr(self, '_closed', False):
            return self.snapshot()
        return self._call('stop')

    def close_browser(self):
        """关掉浏览器与面板窗口（录制结果保留）。

        独立窗口布局下停止时就已经关了，这里再关一次要按幂等处理——
        嵌入模式仍需要这个显式出口。
        """
        thread = getattr(self, '_thread', None)
        if thread is None or not thread.is_alive() or getattr(self, '_closed', False):
            return dict(self.snapshot(), browser_open=False)
        return self._call('close', timeout=CLOSE_TIMEOUT)

    def storage_state(self):
        """录制结束时抓到的登录态快照；浏览器已关也能取到。

        只给「跑一遍生成的脚本」用：登录态属于运行环境，不属于用例本身，
        所以在界面上不可见，也不会被写进用户的仓库。
        """
        cached = getattr(self, '_storage_state', None)
        if cached:
            return cached
        # 有些测试会绕过 __init__ 直接造会话，没有线程也调用不到浏览器。
        thread = getattr(self, '_thread', None)
        if thread is None or not thread.is_alive():
            return None
        try:
            return self._call('storage_state', timeout=COMMAND_TIMEOUT)
        except RecordingError:
            return None

    def verify_intent(self, intent):
        """在当前页面上判断一条断言此刻是否成立。"""
        return self._call('verify', intent=intent)

    def describe_table(self, target):
        """把「刚拾取的那一格」所在的表读出来：行定位、表头、每列在行内的位置。

        只在浏览器还开着时可用。结果给面板选列用，落进断言后生成端不再碰页面——
        页面结构到生成那一刻可能已经变了，但表头名和列序号留得住。
        """
        return self._call('describe_table', target=target)

    def highlight(self, no, index=None, framework='playwright-ts', desc=None):
        """把这一步会用的定位所匹配到的元素全部框出来，index 指向的那个实心高亮。

        只在浏览器还开着时可用；关掉之后没有页面可画，返回 ok=False。

        `desc` 指定「框这一条候选」（定位详情里展开序号时用），不传就是「当前采用的那条」。
        """
        return self._call('highlight', no=no, index=index, framework=framework, desc=desc)

    def locate(self, no, framework='playwright-ts'):
        """这一步「生成时到底用哪条定位」，以及它此刻在当前页面上还在不在、唯不唯一。

        只读录制数据，只往页面上画一次框（不画出来等于没验证）。浏览器关掉时 ok=False。
        """
        return self._call('locate', no=no, framework=framework)

    def ai_locator_context(self, no, framework='playwright-ts'):
        """给「AI 选取」准备当前页面上的候选上下文（实时命中数 + 少量匹配元素信息）。

        只在用户手动点按钮时调用；Playwright 对象不能跨线程，所以在录制线程里数。
        """
        return self._call('ai_locator_context', no=no, framework=framework)

    def clear_highlight(self):
        return self._call('clear_highlight')

    def set_chosen(self, no, desc, index=None):
        """用户看过框之后明确指定「就是这个（第 index 个匹配）」。

        必须连 desc 一起存：index 是**某一条候选**的匹配顺序，换一条候选就不是同一个
        元素了（不同选择器的匹配顺序不一定相同）。生成时据此走用户选的那条。

        index 可以不传：这时候用户选的是「这条候选」本身（它本来就唯一命中），
        没有「第几个」可言。
        """
        return self._call('set_chosen', no=no, desc=desc, index=index,
                          timeout=COMMAND_TIMEOUT)

    def clear_chosen(self, no):
        """清掉手动指定，回到自动挑选。"""
        return self._call('clear_chosen', no=no, timeout=COMMAND_TIMEOUT)

    def set_degraded(self, no):
        """用户明确「这一步允许降级」：不再追问，生成时按最窄候选 + 录制时的序号写。

        纯内存操作，不碰页面。停止即关浏览器之后，用户仍然要能说「这一步就这样吧」——
        否则带待确认定位的录制会卡在「改不了也生成不了」上。线程还活着时走命令通道，
        是为了和录制线程里的步骤写入串行。
        """
        thread = getattr(self, '_thread', None)
        if thread is not None and thread.is_alive() and not getattr(self, '_closed', False):
            return self._call('degrade', no=no, timeout=COMMAND_TIMEOUT)
        return self._degrade_now(no)

    def cancel(self):
        """内部中止：关浏览器但不重校验定位。界面上没有入口（只有「停止录制」），
        主要给测试 teardown 这类「不关心最终定位状态」的场景用。"""
        return self._call('cancel')

    def dispose(self, timeout=CLOSE_TIMEOUT):
        """尽力关掉浏览器，失败也不抛：调用方只需要它「别留下窗口」。"""
        try:
            self._call('close', timeout=timeout)
        except Exception:
            pass

    def relayout(self):
        """把被测页面和面板窗口重新摆成左右并排。

        界面上没有入口（「并排」按钮实测太鸡肋，已去掉）：开始录制时 `_run` 会自动
        排一次，之后靠粘合跟着走。留着这个线程安全的入口给验证脚本和测试用——
        直接调 `layout_windows()` 会碰到 Playwright 对象，只能在会话线程里执行。
        """
        return self._call('relayout')

    def focus_sheet(self, on=True):
        """任务书浮层：把面板窗口临时铺到屏幕中央，关掉再摆回并排。

        浮层是长文档，宽度不能受并排分栏限制——并排时面板只有屏幕的 45%，
        两栏排版在里面挤成一条。停止录制后本来也不需要同时看两个窗口。
        """
        return self._call('focus_sheet', on=bool(on))

    def goto_step_doc(self, no):
        """回到第 no 步录制时所在的那个页面，供用户当场重新框选定位。"""
        return self._call('goto_doc', no=int(no))

    def goto_back(self):
        """从「回去看」的页面回到离开时那一页。"""
        return self._call('goto_back')

    def _call(self, name, timeout=COMMAND_TIMEOUT, **kwargs):
        # 用线程是否存活判断，而不是状态：停止后（嵌入模式）浏览器还开着，命令照样要能发进去。
        # `_closed` 覆盖「正在关窗」这一段：线程还在，但已经没有循环去取命令了。
        if getattr(self, '_closed', False) or not self._thread.is_alive():
            raise RecordingError('录制已结束')
        reply = queue.Queue(maxsize=1)
        self._commands.put((name, kwargs, reply))
        try:
            ok, value = reply.get(timeout=timeout)
        except queue.Empty:
            raise RecordingError('录制线程没有响应，请重试')
        if not ok:
            raise RecordingError(value)
        return value

    # ---- 读取（任意线程，只读内存）----

    @property
    def paused(self):
        """暂停中：状态仍是 recording（浏览器照常可用），但不再收新步骤。

        有些测试/工具会绕过 __init__ 直接造会话，取值一律走 getattr。
        """
        return bool(getattr(self, '_paused', False))

    @property
    def pick(self):
        """拾取模式：浏览器里点元素只登记为可引用元素，不记录成步骤。

        可以在页面里按 Esc 退出，界面靠事件流读到这个值才发现状态变了。
        """
        return bool(getattr(self, '_pick', False))

    def snapshot(self):
        # 有些测试/工具会绕过 __init__ 直接造会话，取值一律走 getattr。
        pool = getattr(self, '_ask', None)
        with self._lock:
            steps = [ir.public_step(s) for s in self._steps]
            picks = [{'seq': p['seq'], 'target': ir.public_step({'no': 0, 'type': 'pick', 'target': p['target']})['target']}
                     for p in self._picks]
            return {
                'id': self.id,
                'status': self.status,
                'base_url': self.base_url,
                # 这次录制选的框架（不是当前请求带的那个）：前端和生成侧都能据此对齐。
                'framework': getattr(self, 'framework', None),
                'pick': self._pick,
                # 暂停中：浏览器可用但不记录操作。
                'paused': self._paused,
                # 就地续录锚点：非空表示接下来录到的步骤落在这个编号后面。
                # 前端据此在列表里标出「从这里继续」，也靠它把按钮换成「回到末尾」。
                'insert_after': self.insert_after,
                'error': self.error,
                'steps': steps,
                # 分组：连续几步一个名字，只影响显示和生成时的函数边界，不是动作。
                # 名称单独给，步骤上的 group 只是 id（前端按连续段渲染）。
                'groups': self.groups_snapshot(),
                'picks': picks,
                # 具名动作库：前端用它渲染调用卡的名字、动作库抽屉和封装弹窗的参数表。
                'actions': self.actions_snapshot(),
                # 后置处理：null 表示没设。设了之后它是收尾用的动作，不在 steps 里。
                'teardown': self.teardown_snapshot(),
                # 动作库有没有落盘。没选工作区时是 False，界面上要说明「只在本次有效」。
                # 绕过 __init__ 造的会话没有 workspace 属性，一律走 getattr。
                'actions_saved': bool(getattr(self, 'workspace', None)),
                'actions_error': getattr(self, '_actions_error', None),
                'aliases': self.aliases(),
                # 下拉里要区分「删除」和「删除#2」，只给字符串分不出来（见 alias_items）。
                'alias_items': self.alias_items(),
                # 面板窗口是否开着，前端据此显示「重新并排」按钮。
                # 面板可能是同浏览器的第二个窗口，也可能是 --app 起的独立无壳窗口
                'panel': self._panel_page is not None or bool(getattr(self, '_panel_hwnd', 0)),
                # 面板是悬浮窄条还是左右分屏：前端据此决定标题条上放哪些快捷操作。
                'panel_float': bool(getattr(self, '_panel_float', False)),
                # 面板被收起（窗口已隐藏）：页内胶囊据此把自己显示出来并接管「展开」。
                'panel_hidden': bool(getattr(self, '_panel_hidden', False)),
                # 浏览器的生命周期比录制长：停止后仍开着，前端据此决定能否继续拾取 / 验证。
                'browser_open': self._browser_open(),
                # 就地回放：null 表示没跑过；running 时前端把轮询调快并在列表里跟高亮。
                'replay': self.replay_snapshot(),
                # 停止收尾进度：closing 时前端显示转圈，close_done 时才收起弹窗。
                # 两个值都走 getattr：测试 / 工具会绕过 __init__ 直接造会话。
                'closing': bool(getattr(self, '_closing', False)),
                'close_done': bool(getattr(self, '_shutdown_done', False)),
                # 回放窗口是否开着：前端据此把按钮文案换成「切换到回放窗口」，避免点两次。
                'replay_window': getattr(self, '_replay_page', None) is not None,
                # 有没有抓到登录态：生成本身不依赖它，但「跑一遍」依赖。
                'auth_saved': bool(getattr(self, '_storage_state', None)),
                # 断言解析器（录制期常驻的 opencode）状态：就绪 / 启动中 / 不可用。
                'ask': pool.snapshot() if pool is not None else disabled_snapshot(),
                # 生成进度：主界面和录制面板是两个窗口，只靠各自的本地 loading
                # 会出现「一边点完，另一边还能点」，所以状态放服务端一起返回。
                'emit': progress.PROGRESS.snapshot(),
                # 这份会话是从哪条存档恢复的 / 存过哪条：前端据此把按钮写成
                # 「更新存档」，也避免同一段录制在列表里堆出好几条。
                'draft_id': getattr(self, '_draft_id', None),
                # 存档名：前端每个窗口的 config 各自独立，名字只写进保存时那个窗口，
                # 别的窗口（配置页 / 刷新后）拿不到。挂在快照上统一回给它们。
                'draft_title': getattr(self, '_draft_title', None),
            }

    def _browser_open(self):
        # `_closed` 先判：关窗要几百毫秒到几秒，这期间 `_browser` 还没置空，
        # 界面轮询会看到「已经回话说关了、快照又说开着」。
        return (not getattr(self, '_closed', False)
                and getattr(self, '_browser', None) is not None
                and self.status in ('starting', 'recording', 'stopped', 'idle_timeout'))

    def _capture_storage_state(self):
        """抓一份 cookie / localStorage 快照。必须在会话线程里调（Playwright 对象不是线程安全的）。

        只抓一次：停止后再点一次停止、或关浏览器时都不该重新抓 —— 那时页面可能已经被
        「回去看」跳到了别的步骤，抓到的就不是用户真正用来生成的那份登录态了。
        """
        cached = getattr(self, '_storage_state', None)
        if cached:
            return cached
        if getattr(self, '_context', None) is None:
            return None
        try:
            try:
                # indexedDb 只有较新的 Playwright 支持；老版本会 TypeError。
                state = self._context.storage_state(indexed_db=True)
            except TypeError:
                state = self._context.storage_state()
        except Exception:
            return None
        if not isinstance(state, dict):
            return None
        self._storage_state = state
        return state

    def ir(self):
        """完整 IR（含可执行的定位 spec），供回放与生成使用；不返回给前端。"""
        with self._lock:
            return [ir.replay_view(s) for s in self._steps]

    def action_definitions(self):
        """生成用的动作定义：完整子步骤与定位，只走服务端链路，不发给前端。

        返回副本而不是引用：生成是另一个线程，写手跑的几十秒里用户可能还在改录制。
        """
        actions = getattr(self, '_actions', None) or {}
        lock = getattr(self, '_lock', None)
        if lock is None:
            return {aid: actions_mod.clean(a) for aid, a in actions.items()}
        with lock:
            return {aid: actions_mod.clean(a) for aid, a in actions.items()}

    def events_after(self, after=-1):
        with self._lock:
            return [dict(e) for e in self._events if e['seq'] > after]

    def aliases(self):
        seen = []
        with self._lock:
            targets = [s['target'] for s in self._steps if s.get('target')]
            targets += [p['target'] for p in self._picks]
        for t in targets:
            alias = t.get('alias')
            if alias and alias not in seen:
                seen.append(alias)
        return seen

    def alias_items(self):
        """给界面用的别名列表：带上是第几步 / 拾取来的，用户才分得清「删除」和「删除#2」。"""
        items = []
        seen = set()
        with self._lock:
            rows = [(s['target'], s['no'], s['type']) for s in self._steps if s.get('target')]
            rows += [(p['target'], None, 'pick') for p in self._picks]
        for target, no, kind in rows:
            alias = target.get('alias')
            if not alias or alias in seen:
                continue
            seen.add(alias)
            items.append({
                'alias': alias,
                'hint': ('第 %d 步 · %s' % (no, STEP_TITLES.get(kind, kind))) if no else '拾取',
                'desc': (target.get('primary') or {}).get('desc'),
                # 元素上的原文（录制时抓的，最多 80 字）。「提取变量」要拿它算出
                # 「这段文字里有几个数字」让用户点选，否则只能让人自己数是第几个。
                'text': ((target.get('snap') or {}).get('text') or '')[:80],
            })
        return items

    # ---- 别名分配 ----
    #
    # 别名是断言唯一能指认元素的手段（`add_intent_step` 靠它找目标），所以必须唯一。
    # 但「唯一」不能简单地对重名加后缀：同一个按钮点两次会产生两个别名，
    # 下拉里就出现两个其实指向同一元素的选项。身份按「同一个元素」判，而不是「同一个名字」。

    @staticmethod
    def _alias_key(snap, primary, frame):
        """判断两次操作是不是同一个元素。

        主定位唯一时，主定位本身就是身份——两个不同元素不可能同时命中同一个唯一选择器。
        没有唯一候选时退回结构路径：同一元素两次操作得到的路径相同，不同行里的同名按钮不同。
        """
        if primary is not None:
            return ('locator', primary['desc'])
        return ('path', snap.get('css') or '', snap.get('tag') or '', id(frame))

    @staticmethod
    def _merge_key(snap, primary, frame):
        """「同一元素的连续输入合并成一步」用的身份。

        不能用 CSS 路径：真实页面在第一次输入之后几乎都会改 DOM——包一层 div、
        插一个隐藏 input（自动填充/验证码）、冒出校验错误态——路径一变，一次输入就
        被切成好几条 fill。主定位唯一时选择器本身就是身份，DOM 怎么重排都不变；
        没有唯一候选时才退回结构路径（那时确实只能靠结构区分同名元素）。
        """
        if primary is not None:
            return ('locator', primary['desc'], id(frame))
        return ('path', snap.get('css') or '', snap.get('tag') or '', id(frame))

    def _restore(self, steps, teardown=None, local_actions=None, groups=None):
        """把存档的步骤灌回会话（续录）。

        存档里没有 `_frame` / `_doc`——那是 Playwright 的页面对象，不能序列化。
        代价是这些步骤在停止时不会参与定位复核（`_revalidate_all` 只处理带 frame
        的步骤），保留录制时算出的定位；续录时页面往往已经换了一屏，这正合适。

        别名要预占：`_alias_for` 靠 `_alias_keys` 判重，不预占的话续录的新元素会
        撞上旧别名，生成时两个不同元素叫同一个名字。
        """
        # 动作定义要先进库，否则前端拿到的只有 id：
        # 后置一个，外加「只收拢步骤没入库」的那些局部动作。
        self._restore_teardown(teardown)
        self._restore_local_actions(local_actions)
        if not steps:
            return
        self._steps = [copy.deepcopy(s) for s in steps]
        # 组名要在步骤之前灌：_renumber 会顺手做一次 normalize，那时得能查到名字，
        # 否则空名会当成「这个组不存在」被清掉。
        for item in (groups or []):
            gid = (item or {}).get('id')
            if gid:
                self._groups[gid] = {
                    'name': item.get('name') or '分组',
                    'desc': item.get('desc') or '',
                }
                self._group_seq = max(self._group_seq, _group_seq_of(gid))
        self._renumber()
        # 老存档存的是前端视图（ir.public_step），candidates 里的定位 spec 被剥掉了：
        # 续录后生成任务书会直接 KeyError('spec')，回放也会在 chosen['spec'] 上崩。
        # 快照还在，按它把定位重建回来；新存档本身带 spec，这一步是空操作。
        for step in self._steps:
            hydrate_target((step.get('target') or {}))
        # 浏览器马上就会打开起始地址，那次导航对应存档里的第一步，标记一下别重复记。
        self._restored = bool(self._steps)
        for step in self._steps:
            alias = (step.get('target') or {}).get('alias')
            if alias:
                self._alias_keys['restored:%s' % alias] = alias

    def _alias_for(self, target, key):
        """返回该元素在本次录制内唯一的别名。调用方需持有 self._lock。"""
        known = self._alias_keys.get(key)
        if known:
            return known
        base = target.get('alias') or 'element'
        used = set(self._alias_keys.values())
        alias = base
        n = 2
        while alias in used:
            suffix = '#%d' % n
            alias = base[:ir.ALIAS_MAX_LENGTH - len(suffix)] + suffix
            n += 1
        self._alias_keys[key] = alias
        return alias

    def _index_of(self, no):
        idx = next((i for i, s in enumerate(self._steps) if s['no'] == no), None)
        if idx is None:
            raise RecordingError('没有编号为 %s 的步骤' % no)
        return idx

    def _tied(self, idx):
        # 点击打开新标签页后紧跟的 new_page 与前一步绑定，不能单独移动或插入到中间。
        if self._steps[idx]['type'] == 'new_page':
            return True
        return idx + 1 < len(self._steps) and self._steps[idx + 1]['type'] == 'new_page'

    # ---- 具名动作（封装 / 调用 / 解封）----
    #
    # 动作是纯数据，真正的改写都在 actions 模块里做；这里只负责加锁、重编号、
    # 落盘和把异常翻译成 RecordingError（路由按 409 返回，前端能直接显示原因）。

    def actions_snapshot(self):
        """给前端的动作列表。steps 只给数量，定义留在后端——调用卡不需要渲染内部。

        取值一律走 getattr：测试和一些工具会绕过 __init__ 直接造会话。
        """
        def build():
            steps = getattr(self, '_steps', []) or []
            ref = getattr(self, '_teardown', None) or {}
            teardown_id = ref.get('action')
            return [{
                'id': action['id'],
                'name': action['name'],
                'desc': action.get('desc') or '',
                'params': [dict(p) for p in action.get('params') or []],
                'steps': len(action.get('steps') or []),
                'calls': len(actions_mod.calls_of(steps, action['id'])),
                # 这个动作是不是正被当成后置用。被占用时不能删，界面上也要标一下。
                'used_as': 'teardown' if action['id'] == teardown_id else None,
                # 只收拢步骤、没进动作库的动作。界面上标「仅本次」，并提供「存入动作库」。
                'local': bool(action.get('local')),
            } for action in (getattr(self, '_actions', None) or {}).values()]

        lock = getattr(self, '_lock', None)
        if lock is None:
            return build()
        with lock:
            return build()

    def steps_for_naming(self, nos):
        """给「AI 起名」读的一小段步骤，按传入顺序返回深拷贝。

        只读、不上指令队列：起名要等模型几秒到十几秒，塞进录制线程会让这段时间里
        用户的所有操作都卡住。深拷贝是因为读的线程和录制线程同时可能在改这些 dict。

        拷的是 `public_step()` 的结果，不是原始步骤：录制出来的步骤上挂着
        `_frame` / `_doc`（Playwright 的 Frame / Document，拾取和合并判断要用），
        直接 deepcopy 会顺着引用把 Frame 内部的对象一起拷，报
        `cannot pickle '_queue.SimpleQueue' object`。快照和存档都靠 public_step
        过滤下划线字段躲过这一劫，这里漏了会直接让「AI 起名 / AI 分组」整个挂掉。
        """
        want = []
        for no in (nos or []):
            try:
                want.append(int(no))
            except (TypeError, ValueError):
                continue
        if not want:
            return []
        lock = getattr(self, '_lock', None)

        def build():
            by_no = {}
            for step in getattr(self, '_steps', []) or []:
                by_no.setdefault(step.get('no'), step)
            return [copy.deepcopy(ir.public_step(by_no[no])) for no in want if no in by_no]

        if lock is None:
            return build()
        with lock:
            return build()

    def steps_for_grouping(self, nos=None):
        """AI 分组要读的步骤：给了 nos 就按流程顺序取这些，没给就是整条流程。

        和 steps_for_naming 一样只读、不进录制线程的指令队列——分组要等模型几十秒，
        排进队列会把这段时间的录制操作全卡住。同样只拷 `public_step()` 的结果，
        否则步骤上的 `_frame` / `_doc` 会把 Playwright 对象带进 deepcopy。
        """
        want = None
        if nos:
            want = set()
            for no in nos:
                try:
                    want.add(int(no))
                except (TypeError, ValueError):
                    continue
        lock = getattr(self, '_lock', None)

        def build():
            out = []
            for step in getattr(self, '_steps', []) or []:
                if want is not None and step.get('no') not in want:
                    continue
                out.append(copy.deepcopy(ir.public_step(step)))
            return out

        if lock is None:
            return build()
        with lock:
            return build()

    def action_detail(self, action_id, call_no=None):
        """展开动作卡用：子步骤按这次调用的实参填好再给前端。

        动作定义本身留在服务端（snapshot 只给步数）；这里只读一次，不参与轮询。
        `call_no` 决定 `{{参数}}` 用哪一次调用的值填——同一个动作在不同调用点
        展开时看到的输入值本来就不一样。
        """
        def build():
            action = (getattr(self, '_actions', None) or {}).get(action_id)
            if action is None:
                raise RecordingError('动作不存在，可能已被删除')
            steps = getattr(self, '_steps', []) or []
            calls = actions_mod.calls_of(steps, action_id)
            call = None
            if call_no is not None:
                try:
                    wanted = int(call_no)
                except (TypeError, ValueError):
                    raise RecordingError('调用步骤编号必须是整数')
                call = next((s for s in steps if s.get('no') == wanted), None)
                if call is None or call.get('type') != 'call' \
                        or call.get('action') != action_id:
                    raise RecordingError('第 %s 步不是这个动作的调用' % wanted)
            elif calls:
                call = next((s for s in steps if s.get('no') == calls[0]), None)
            args = dict((call or {}).get('args') or {})
            items = []
            for sub in action.get('steps') or []:
                filled = actions_mod.fill_args(sub, args)
                items.append(ir.public_step(actions_mod.clean(filled)))
            return {
                'id': action['id'],
                'name': action['name'],
                'desc': action.get('desc') or '',
                'params': [dict(p) for p in action.get('params') or []],
                'steps': len(action.get('steps') or []),
                'items': items,
                'calls': calls,
            }

        lock = getattr(self, '_lock', None)
        if lock is None:
            return build()
        with lock:
            return build()

    def group_steps(self, nos, name, desc='', params=None, into_library=True):
        """把连续的几步合成一个动作，原位置替换成一次调用。

        into_library=False 是「只想让步骤少一点」：定义留在本次会话里，不写动作库。
        两种情况在界面、解封、回放、生成上完全一样，只有「下次录制还能不能用」
        这一个差别，所以这里只是不打入库存那一步。
        """
        with self._lock:
            # 只有入动作库才占库位；局部动作不落盘，不该被 200 的上限挡住。
            if into_library and len(self._library_actions()) >= actions_mod.MAX_ACTIONS:
                raise RecordingError('动作库最多 %d 个，请先删掉不用的' % actions_mod.MAX_ACTIONS)
            try:
                steps, action = actions_mod.group(
                    self._steps, nos, name, desc=desc, params=params,
                    local=not into_library)
            except actions_mod.ActionError as exc:
                raise RecordingError(str(exc))
            self._steps = steps
            self._actions[action['id']] = action
            self._renumber()
        if into_library:
            self._save_actions()
        self._schedule_hud()
        return self.snapshot()

    def ungroup_step(self, no):
        """把某一次调用还原成它包含的步骤。动作定义保留，别处还在用。"""
        with self._lock:
            try:
                self._steps = actions_mod.ungroup(self._steps, self._actions, no)
            except actions_mod.ActionError as exc:
                raise RecordingError(str(exc))
            self._renumber()
        self._schedule_hud()
        return self.snapshot()

    # ---- 分组（只收拢步骤，不封装成动作）----
    # 段是步骤上的一个标记，不是新对象：成员由「连续几步 group 相同」推导，不单独存列表，
    # 所以永远不会出现「段里有洞」。改值/删步/插入都走原有入口，这里只管标记和名字。

    def mark_group(self, nos, name, desc=''):
        """把一段连续步骤圈成一个分组。可重复调用：同一批步骤换了名字就是改名。"""
        with self._lock:
            a, b = self._group_range(nos)
            gid = self._next_group_id()
            self._groups[gid] = {'name': self._group_name(name), 'desc': (desc or '').strip()[:200]}
            for step in self._steps:
                if a <= step['no'] <= b:
                    step['group'] = gid
            self._normalize_groups()
        self._schedule_hud()
        return self.snapshot()

    def mark_groups(self, groups):
        """AI 方案落地：一段一个名字，一次事务。

        先整体校验再动数据：一步不合法就整批拒绝，避免流程里留下半套分组。
        """
        items = []
        for item in groups or []:
            if not isinstance(item, dict):
                raise RecordingError('分组格式不对')
            try:
                first, last = int(item.get('from')), int(item.get('to'))
            except (TypeError, ValueError):
                raise RecordingError('分组缺少起止步骤')
            a, b = self._group_range(list(range(min(first, last), max(first, last) + 1)))
            items.append((a, b, self._group_name(item.get('name')),
                          (item.get('desc') or '').strip()[:200]))
        if not items:
            raise RecordingError('没有要分组的内容')
        with self._lock:
            # AI 方案只覆盖未分组的步骤：计划出来之后用户又手动分了组，
            # 这里整批拒绝，绝不覆盖用户自己的分组。
            for a, b, _name, _desc in items:
                if any(s.get('group') for s in self._steps if a <= s['no'] <= b):
                    raise RecordingError(
                        '第 %d~%d 步里有已经分过组的步骤，AI 分组不会改动已有分组'
                        '（可能刚手动分过组，请重新生成方案）' % (a, b))
            for a, b, name, desc in items:
                gid = self._next_group_id()
                self._groups[gid] = {'name': name, 'desc': desc}
                for step in self._steps:
                    if a <= step['no'] <= b:
                        step['group'] = gid
            self._normalize_groups()
        self._schedule_hud()
        return self.snapshot()

    def rename_group(self, gid, name=None, desc=None):
        with self._lock:
            meta = self._groups.get(gid)
            if meta is None:
                raise RecordingError('分组不存在，可能已被拆开')
            if name is not None:
                meta['name'] = self._group_name(name)
            if desc is not None:
                meta['desc'] = (desc or '').strip()[:200]
        return self.snapshot()

    def clear_group(self, gid):
        """拆开分组：只去标记，步骤一步不动。"""
        with self._lock:
            if gid not in self._groups:
                raise RecordingError('分组不存在，可能已被拆开')
            for step in self._steps:
                if step.get('group') == gid:
                    step.pop('group', None)
            self._groups.pop(gid, None)
            self._normalize_groups()
        self._schedule_hud()
        return self.snapshot()

    def groups_snapshot(self):
        """按当前顺序输出连续段。同名不同 gid 是两段，前端不需要自己算边界。"""
        meta_by_id = getattr(self, '_groups', None) or {}
        out = []
        for step in (getattr(self, '_steps', None) or []):
            gid = step.get('group')
            if not gid:
                continue
            if out and out[-1]['id'] == gid:
                out[-1]['to'] = step['no']
                out[-1]['count'] += 1
                continue
            meta = meta_by_id.get(gid) or {}
            out.append({
                'id': gid,
                'name': meta.get('name') or '',
                'desc': meta.get('desc') or '',
                'from': step['no'],
                'to': step['no'],
                'count': 1,
            })
        return out

    def _next_group_id(self):
        self._group_seq = getattr(self, '_group_seq', 0) + 1
        return 'g%d' % self._group_seq

    def _group_name(self, name):
        text = str(name or '').strip()
        if not text:
            raise RecordingError('分组得有个名字')
        if len(text) > 40:
            raise RecordingError('分组名最多 40 个字')
        return text

    def _group_range(self, nos):
        """校验「连续、范围合法、没把标签页切换切开」，返回起止编号。"""
        nums = []
        for value in (nos or []):
            try:
                nums.append(int(value))
            except (TypeError, ValueError):
                raise RecordingError('步骤编号必须是整数')
        nums = sorted(set(nums))
        if not nums:
            raise RecordingError('没有选中步骤')
        a, b = nums[0], nums[-1]
        if nums != list(range(a, b + 1)):
            raise RecordingError('分组必须是连续的一整段')
        if a < 1 or b > len(self._steps):
            raise RecordingError('步骤编号超出范围')
        # 「点击 → 新标签页」是一对：切开会让切换步骤挂在前一段的末尾外。
        if self._steps[a - 1].get('type') == 'new_page':
            raise RecordingError('第 %d 步是标签页切换，要和它的上一步在同一段里' % a)
        if b < len(self._steps) and self._steps[b].get('type') == 'new_page':
            raise RecordingError('第 %d 步之后切了新标签页，两者要在同一段里' % b)
        return a, b

    def _normalize_groups(self):
        """同一个组只能是一个连续跑：裂开的那些段里，只留最长的一段。

        留最长而不是留第一段，因为它对「拖出去」和「拖进来」都对：
        把 5 步里的 1 步拖出去 → 4 > 1，原来的段还在，被拖走的那步脱离；
        反过来若留第一段，被拖到前面的那一步会反过来把整段抢走。
        最后回收没有成员的组定义。
        """
        groups = getattr(self, '_groups', None)
        if groups is None or not getattr(self, '_steps', None):
            return
        runs = {}
        order = []
        for step in self._steps:
            gid = step.get('group')
            if gid not in runs:
                runs[gid] = []
                order.append(gid)
            runs[gid].append(step)
        for gid in order:
            if not gid:
                continue
            members = runs[gid]
            best = []
            current = []
            for step in self._steps:
                if step.get('group') == gid:
                    current.append(step)
                elif current:
                    if len(current) > len(best):
                        best = current
                    current = []
            if current and len(current) > len(best):
                best = current
            keep = {id(step) for step in best}
            for step in members:
                if id(step) not in keep:
                    step.pop('group', None)
        alive = {s.get('group') for s in self._steps if s.get('group')}
        for gid in list(groups):
            if gid not in alive:
                groups.pop(gid, None)

    def edit_action(self, action_id, call_no, items, flow, dropped=None):
        """保存动作编辑：动作的新步骤顺序 + 流程的新顺序，一次事务。

        改动作定义会影响所有调用点，这是动作的语义；拖出来的步骤只落在本次
        展开的调用点（call_no）后面/所在位置。`dropped` 是拖进动作后又删掉的流程步骤。
        """
        with self._lock:
            try:
                steps, action = actions_mod.edit(
                    self._steps, self._actions, action_id, call_no, items, flow,
                    dropped=dropped)
            except actions_mod.ActionError as exc:
                raise RecordingError(str(exc))
            self._steps = steps
            self._actions[action_id] = action
            self._renumber()
        self._save_actions()
        self._schedule_hud()
        return self.snapshot()

    # ---- 后置处理 ----
    # 后置是一段「不在流程里执行」的动作：用户选中录制好的几步，把它设成 Test Teardown /
    # afterEach。它必须由「具名动作」承载，这样生成侧才有名字可写进 Settings，
    # 解封、参数替换、动作库复用也都直接复用既有实现。
    #
    # 步骤搬走而不是复制：留在流程里会执行两次（一次是正常步骤、一次是收尾），
    # 而且后置里的点击/输入往往依赖前面的页面状态，重复跑一次没有意义。

    def set_teardown(self, nos, name, desc='', params=None):
        """把选中的连续步骤搬进后置处理。"""
        with self._lock:
            if getattr(self, '_teardown', None):
                raise RecordingError('已经设过后置处理，请先解除再重设')
            if len(self._library_actions()) >= actions_mod.MAX_ACTIONS:
                raise RecordingError('动作库最多 %d 个，请先删掉不用的' % actions_mod.MAX_ACTIONS)
            try:
                # 后置允许只选一步：「退出登录」这种收尾常常就一个点击。
                steps, action = actions_mod.group(
                    self._steps, nos, name, desc=desc, params=params, min_steps=1)
            except actions_mod.ActionError as exc:
                raise RecordingError(str(exc))
            call = next((s for s in steps
                         if s.get('type') == 'call' and s.get('action') == action['id']), None)
            args = dict((call or {}).get('args') or {})
            # 刚生成的调用节点要从流程里摘掉：后置只在收尾时执行一次。
            self._steps = [s for s in steps if s is not call]
            self._actions[action['id']] = action
            self._teardown = {'action': action['id'], 'args': args}
            self._renumber()
        self._save_actions()
        self._schedule_hud()
        return self.snapshot()

    def clear_teardown(self):
        """解除后置，并把它的子步骤还原到流程末尾。

        动作定义留在动作库里（和「解封」一致）：用户解除了绑定，不代表要扔掉这段封装，
        下次还可能直接插进来或再挂回去。
        """
        with self._lock:
            ref = getattr(self, '_teardown', None)
            if not ref:
                raise RecordingError('没有后置处理')
            action = self._actions.get(ref.get('action')) or {}
            block = [copy.deepcopy(s) for s in action.get('steps') or []]
            self._teardown = None
            if block:
                for sub in block:
                    sub['no'] = 0
                self._steps.extend(block)
                self._renumber()
        self._schedule_hud()
        return self.snapshot()

    def update_teardown_args(self, args):
        """改后置这次用的实参。只允许动作声明过的键，和调用点同一套规则。"""
        if not isinstance(args, dict):
            raise RecordingError('args 必须是对象')
        with self._lock:
            ref = getattr(self, '_teardown', None)
            if not ref:
                raise RecordingError('没有后置处理')
            action = self._actions.get(ref.get('action')) or {}
            keys = [p['key'] for p in action.get('params') or []]
            unknown = sorted(set(args) - set(keys))
            if unknown:
                raise RecordingError('这个后置动作没有这些参数：%s' % '、'.join(unknown))
            merged = dict(ref.get('args') or {})
            for key in keys:
                if key not in args:
                    continue
                value = args.get(key)
                value = '' if value is None else str(value)
                if len(value) > MAX_VALUE_LENGTH:
                    raise RecordingError('参数 %s 的值最长 %d 个字符' % (key, MAX_VALUE_LENGTH))
                merged[key] = value
            ref['args'] = merged
        self._schedule_hud()
        return self.snapshot()

    def teardown_definition(self):
        """生成与存档用的完整定义：动作（含子步骤与定位）+ 这次用的实参。

        返回 deep copy：生成在另一个线程跑，写手执行期间用户还可能改录制。
        """
        def build():
            ref = getattr(self, '_teardown', None)
            if not ref:
                return None
            action = (getattr(self, '_actions', None) or {}).get(ref.get('action'))
            if action is None:
                # 动作被删了就没有可生成的东西，别让下游拿到半份定义。
                return None
            return {'action': actions_mod.clean(action), 'args': dict(ref.get('args') or {})}

        lock = getattr(self, '_lock', None)
        if lock is None:
            return build()
        with lock:
            return build()

    def teardown_snapshot(self):
        """给前端的后置视图：名字、参数、实参、子步骤（只用于展示）。"""
        def build():
            ref = getattr(self, '_teardown', None)
            if not ref:
                return None
            action = (getattr(self, '_actions', None) or {}).get(ref.get('action'))
            if action is None:
                return {
                    'action': ref.get('action'), 'name': ref.get('args', {}).get('_label') or '后置处理',
                    'desc': '', 'params': [], 'args': dict(ref.get('args') or {}),
                    'missing': True, 'steps': 0, 'items': [],
                }
            return {
                'action': ref.get('action'),
                'name': action.get('name') or '后置处理',
                'desc': action.get('desc') or '',
                'params': [dict(p) for p in action.get('params') or []],
                'args': dict(ref.get('args') or {}),
                'missing': False,
                'steps': len(action.get('steps') or []),
                'items': [ir.public_step(s) for s in (action.get('steps') or [])],
            }

        lock = getattr(self, '_lock', None)
        if lock is None:
            return build()
        with lock:
            return build()

    def _restore_teardown(self, definition):
        """续录时恢复后置。动作定义随存档一起带回来，动作库缺它就补进去。"""
        if not isinstance(definition, dict):
            return
        action = definition.get('action')
        if not isinstance(action, dict) or not action.get('id') or not action.get('name'):
            return
        known = getattr(self, '_actions', None)
        if known is None:
            return
        # 动作库里已有同 id 的不覆盖：库里那份可能被用户改过名或改过说明。
        if action['id'] not in known:
            known[action['id']] = actions_mod.clean(action)
        self._teardown = {'action': action['id'], 'args': dict(definition.get('args') or {})}

    def local_actions(self):
        """存档用：只收拢步骤、没进动作库的那批动作定义。

        它们不在文件里，草稿不带上就会在续录后变成「动作已删除」的空白调用。
        """
        def build():
            # 没有工作区就没有动作库文件：这时候「封装」出来的动作只活在内存里，
            # 存档不带上，重启或续录后调用点全变成「动作已删除」。
            persisted = bool(getattr(self, 'workspace', None))
            return [actions_mod.clean(a) for a in
                    (getattr(self, '_actions', None) or {}).values()
                    if a.get('local') or not persisted]

        lock = getattr(self, '_lock', None)
        if lock is None:
            return build()
        with lock:
            return build()

    def _restore_local_actions(self, definitions):
        """续录时恢复局部动作。不写动作库，也不刷模块级库，只进内存。"""
        known = getattr(self, '_actions', None)
        if known is None or not isinstance(definitions, list):
            return
        for action in definitions:
            if not isinstance(action, dict) or not action.get('id') or not action.get('name'):
                continue
            item = actions_mod.clean(dict(action, local=True))
            if not isinstance(item.get('steps'), list) or not item['steps']:
                continue
            # 同 id 已在动作库里（用户后来把它「存入动作库」了）就以库为准。
            if action['id'] not in known:
                known[action['id']] = item

    def insert_call(self, action_id, args=None, after_no=None):
        """插入一次调用。args 缺的键用「第一次调用时的值」补齐，省得每次重填。"""
        with self._lock:
            after_no = self._after_no_for_manual(after_no)
            action = self._actions.get(action_id)
            if action is None:
                raise RecordingError('动作不存在，可能已被删除')
            keys = [p['key'] for p in action.get('params') or []]
            incoming = args if isinstance(args, dict) else {}
            defaults = self._default_args(action)
            step = ir.make_step(
                'call', 0, source='manual', action=action_id, label=action['name'],
                page_index=self._page_index_near(after_no),
                args={k: str(incoming.get(k, defaults.get(k, ''))) for k in keys},
            )
            step['text'] = action.get('desc') or None
            self._insert_step(step, after_no)
            self._renumber()
        self._schedule_hud()
        return self.snapshot()

    def update_call(self, no, args):
        """改这一次调用的实参。只允许动作声明过的键，拼错的会静默失效。"""
        if not isinstance(args, dict):
            raise RecordingError('args 必须是对象')
        with self._lock:
            step = self._steps[self._index_of(no)]
            if step.get('type') != 'call':
                raise RecordingError('这一步不是动作调用')
            action = self._actions.get(step.get('action')) or {}
            keys = [p['key'] for p in action.get('params') or []]
            unknown = sorted(set(args) - set(keys))
            if unknown:
                raise RecordingError('这个动作没有这些参数：%s' % '、'.join(unknown))
            merged = dict(step.get('args') or {})
            for key in keys:
                if key not in args:
                    continue
                value = args.get(key)
                value = '' if value is None else str(value)
                if len(value) > MAX_VALUE_LENGTH:
                    raise RecordingError('参数 %s 的值最长 %d 个字符' % (key, MAX_VALUE_LENGTH))
                merged[key] = value
            step['args'] = merged
        self._schedule_hud()
        return self.snapshot()

    def update_action(self, action_id, changes):
        """改动作名 / 说明。子步骤不允许在这里改——要改就解封，改完重新封装。"""
        if not isinstance(changes, dict):
            raise RecordingError('请求体必须是对象')
        unknown = sorted(set(changes) - {'name', 'desc'})
        if unknown:
            raise RecordingError('动作只支持改名称和说明：%s' % '、'.join(unknown))
        with self._lock:
            action = self._actions.get(action_id)
            if action is None:
                raise RecordingError('动作不存在')
            if 'name' in changes:
                name = (changes.get('name') or '').strip()
                if not name:
                    raise RecordingError('动作名不能为空')
                if len(name) > actions_mod.MAX_NAME:
                    raise RecordingError('动作名最长 %d 个字' % actions_mod.MAX_NAME)
                action['name'] = name
                # 调用卡上的名字是快照，动作改名后要跟着改，否则同一条流程里新旧名字并存。
                for step in self._steps:
                    if step.get('type') == 'call' and step.get('action') == action_id:
                        step['label'] = name
            if 'desc' in changes:
                desc = (changes.get('desc') or '').strip()
                if len(desc) > actions_mod.MAX_DESC:
                    raise RecordingError('说明最长 %d 个字' % actions_mod.MAX_DESC)
                action['desc'] = desc
                for step in self._steps:
                    if step.get('type') == 'call' and step.get('action') == action_id:
                        step['text'] = desc or None
        self._save_actions()
        self._schedule_hud()
        return self.snapshot()

    def promote_action(self, action_id):
        """把「只收拢步骤」的局部动作收进动作库，之后的录制也能用。

        这是局部动作的后悔药：封装时只想着少几行，录完发现这段挺值得复用，
        不必解封重来。
        """
        with self._lock:
            action = self._actions.get(action_id)
            if action is None:
                raise RecordingError('动作不存在')
            if not action.get('local'):
                return self.snapshot()
            if not getattr(self, 'workspace', None):
                raise RecordingError('还没有选择工作区，动作库无处可写；选好工作区再存')
            if len(self._library_actions()) >= actions_mod.MAX_ACTIONS:
                raise RecordingError('动作库最多 %d 个，请先删掉不用的' % actions_mod.MAX_ACTIONS)
            action.pop('local', None)
        self._save_actions()
        self._schedule_hud()
        return self.snapshot()

    def remove_action(self, action_id):
        """删掉动作。还有调用点时拒绝：否则那些步骤会变成指向空气的调用。"""
        with self._lock:
            action = self._actions.get(action_id)
            if action is None:
                raise RecordingError('动作不存在')
            if (getattr(self, '_teardown', None) or {}).get('action') == action_id:
                raise RecordingError('动作「%s」正在当后置处理用，请先解除后置再删' % action['name'])
            calls = actions_mod.calls_of(self._steps, action_id)
            if calls:
                raise RecordingError('动作「%s」还在第 %s 步被调用，请先解封再删'
                                     % (action['name'], '、'.join(str(n) for n in calls)))
            self._actions.pop(action_id, None)
        self._save_actions()
        return self.snapshot()

    def _default_args(self, action):
        """同一动作的第二次调用沿用第一次的实参：多数时候只改其中一两个值。"""
        keys = [p['key'] for p in action.get('params') or []]
        for step in self._steps:
            if step.get('type') == 'call' and step.get('action') == action.get('id'):
                args = step.get('args') or {}
                return {k: args.get(k, '') for k in keys}
        return {k: '' for k in keys}

    def _library_actions(self):
        """会写进动作库的那些：局部动作（local）不算。"""
        return {aid: a for aid, a in (getattr(self, '_actions', None) or {}).items()
                if not a.get('local')}

    def _save_actions(self):
        """落盘。没有工作区或写失败只是降级为「仅本次会话」，不打断用户操作。

        只写非局部的动作：local 的语义就是「不进动作库」，每次落盘都得把它排除，
        否则删一个别的动作顺手就把它带进去了。
        """
        workspace = getattr(self, 'workspace', None)
        if not workspace:
            self._actions_error = '还没有选择工作区，动作只在本次录制有效'
            return
        path = actions_mod.save(workspace, self._library_actions())
        self._actions_error = None if path else '动作库写入失败，动作只在本次录制有效'

    # 可能开出新标签页的步骤。只有紧跟在这些步骤后面的 new_page 才是「绑定」的。
    _OPENS_PAGE = ('click', 'press', 'call')

    def _binds_prev(self, idx):
        """这条 new_page 是否真的绑在「上一步打开了它」上。

        绑定成立时才要求成对删除：随手删掉一个「点击 → 切新页」的切换，后面的步骤
        会留在旧页上执行，回放必挂。
        反之（上一步本身也是切换、或上一步是打开页面/等待这类不可能开新页的步骤）
        说明这条是多余的记录，必须允许单删——否则列表里两条一模一样的
        「切换到新打开的标签页」，用户一条也删不掉，整个会话卡死。
        """
        if idx <= 0:
            return False
        return self._steps[idx - 1].get('type') in self._OPENS_PAGE

    def remove_step(self, no, force=False):
        with self._lock:
            idx = self._index_of(no)
            if (not force and self._steps[idx]['type'] == 'new_page'
                    and self._binds_prev(idx)):
                raise RecordingError('标签页切换随前一步一起删除')
            # 删除前一步时，它打开的标签页切换一并删除。
            drop = {idx}
            if idx + 1 < len(self._steps) and self._steps[idx + 1]['type'] == 'new_page':
                drop.add(idx + 1)
            self._steps = [s for i, s in enumerate(self._steps) if i not in drop]
            self._renumber()
        self._schedule_hud()
        return self.snapshot()

    def move_step(self, no, direction):
        with self._lock:
            idx = self._index_of(no)
            target = idx - 1 if direction == 'up' else idx + 1
            if target < 0 or target >= len(self._steps):
                return self.snapshot()
            if self._tied(idx) or self._tied(target):
                raise RecordingError('这一步与标签页切换绑定，不能移动')
            self._steps[idx], self._steps[target] = self._steps[target], self._steps[idx]
            self._renumber()
        self._schedule_hud()
        return self.snapshot()

    def move_step_to(self, no, position):
        """拖拽排序：把步骤（含绑定的标签页切换）移动到 position（0 基，含自身的列表）。

        position 用「移除自身之后的列表下标」，与前端拖拽库的 newIndex 语义一致。
        """
        try:
            to = int(position)
        except (TypeError, ValueError):
            raise RecordingError('位置必须是整数')
        with self._lock:
            idx = self._index_of(no)
            if self._steps[idx]['type'] == 'new_page':
                raise RecordingError('标签页切换随前一步一起移动')
            block = [idx]
            if idx + 1 < len(self._steps) and self._steps[idx + 1]['type'] == 'new_page':
                block.append(idx + 1)
            moving = [self._steps[i] for i in block]
            rest = [step for i, step in enumerate(self._steps) if i not in block]
            pos = max(0, min(len(rest), to))
            # 不能插到「点击 → 标签页切换」之间，否则绑定就断了。
            if 0 < pos < len(rest) and rest[pos]['type'] == 'new_page':
                pos -= 1
            self._steps = rest[:pos] + moving + rest[pos:]
            # 落点的左右邻居同属一段时，被拖的这几步并进去；否则它们就脱离了原来的段。
            before = rest[pos - 1].get('group') if pos > 0 else None
            after = rest[pos].get('group') if pos < len(rest) else None
            if before and before == after:
                for step in moving:
                    step['group'] = before
            else:
                for step in moving:
                    step.pop('group', None)
            self._renumber()
        self._schedule_hud()
        return self.snapshot()

    def update_step(self, no, changes):
        """就地修改一步。

        两类改动走同一个入口，都只碰内存里的步骤对象、不看页面：
        - 参数：值 / 秒数 / 滑块重试 / 下载校验条件 / 整条断言内容（含行断言的列与行范围）；
        - 换元素：`target_alias` 传拾取到的别名，解析成完整 target 后替换。
          只改「用哪个元素」，不改这一步做什么；换不出新语义，所以不需要重录。
        """
        if not isinstance(changes, dict):
            raise RecordingError('请求体必须是对象')
        with self._lock:
            idx = self._index_of(no)
            step = self._steps[idx]
            kind = step['type']
            allowed = EDITABLE_FIELDS.get(kind)
            if not allowed:
                raise RecordingError('这一步没有可编辑的内容')
            unexpected = sorted(set(changes) - set(allowed))
            if unexpected:
                raise RecordingError('这一步不支持修改：%s' % '、'.join(unexpected))
            # 先换元素：后面处理 file 时要按新控件决定旧的 input 路径还留不留。
            if 'target_alias' in changes:
                self._replace_step_target(step, changes.get('target_alias'))
            if kind == 'capture':
                conf = dict(step.get('capture') or {})
                old_var = conf.get('var')
                if 'mode' in changes:
                    mode = str(changes.get('mode') or '').strip()
                    if mode not in ir.CAPTURE_MODES:
                        raise RecordingError('取值方式只能是 %s' % ' / '.join(ir.CAPTURE_MODES))
                    conf['mode'] = mode
                if 'nth' in changes:
                    try:
                        nth = int(changes.get('nth'))
                    except (TypeError, ValueError):
                        raise RecordingError('取第几个数字必须是整数')
                    if not 1 <= nth <= ir.MAX_CAPTURE_INDEX:
                        raise RecordingError('取第几个数字需在 1 ~ %d 之间' % ir.MAX_CAPTURE_INDEX)
                    conf['nth'] = nth
                if 'var' in changes:
                    try:
                        var = ir.check_var_name(changes.get('var'))
                    except ValueError as exc:
                        raise RecordingError(str(exc))
                    for other in self._steps:
                        if other is not step and other.get('type') == 'capture' \
                                and (other.get('capture') or {}).get('var') == var:
                            raise RecordingError('变量名 %s 已经用过了，换一个' % var)
                    conf['var'] = var
                    # 改名要连后面的引用一起改。否则断言还指着一个已经不存在的变量名，
                    # 到回放才报「变量未定义」，而用户刚才只是想把名字改短一点。
                    if old_var and old_var != var:
                        for other in self._steps:
                            intent = other.get('intent') or {}
                            if intent.get('type') != 'values_match':
                                continue
                            patch = {}
                            if intent.get('left_var') == old_var:
                                patch['left_var'] = var
                            if intent.get('right_var') == old_var:
                                patch['right_var'] = var
                            if patch:
                                other['intent'] = dict(intent, **patch)
                if 'wait' in changes:
                    # 0 表示不等：把键摘掉，生成时才不会多出一行 Sleep。
                    seconds = _clamp_capture_wait(changes.get('wait'))
                    if seconds > 0:
                        conf['wait'] = seconds
                    else:
                        conf.pop('wait', None)
                step['capture'] = conf
            elif kind == 'request':
                # 三块整块替换：前端弹窗永远提交完整对象，后端不猜「没传的字段该保留还是清空」。
                try:
                    conf, out_checks, out_captures = ir.check_request(
                        changes.get('request', step.get('request')),
                        changes.get('checks', step.get('checks')),
                        changes.get('captures', step.get('captures')))
                except ValueError as exc:
                    raise RecordingError(str(exc))
                # 变量名和「提取变量」步骤共用一个命名空间，重名会让后生成的断言取到另一个值。
                self._assert_vars_free(step, out_captures)
                step['request'] = conf
                step['checks'] = out_checks
                step['captures'] = out_captures
                step['label'] = ir.request_label(step)
            elif kind == 'goto':
                step['url'] = _check_nav_url(changes.get('url'))
            elif kind == 'sleep':
                try:
                    seconds = float(changes.get('seconds'))
                except (TypeError, ValueError):
                    raise RecordingError('等待时间必须是数字')
                if not 0.1 <= seconds <= 600:
                    raise RecordingError('等待时间需在 0.1 ~ 600 秒之间')
                step['intent'] = dict(step.get('intent') or {'type': 'sleep'}, seconds=seconds)
                step['text'] = '固定等待 %s 秒' % seconds
            elif kind == 'press':
                key = (changes.get('value') or '').strip()
                if not key:
                    raise RecordingError('按键不能为空')
                if len(key) > 40:
                    raise RecordingError('按键名太长')
                step['value'] = key
            elif kind == 'dialog':
                action = (changes.get('value') or '').strip()
                if action not in ('accept', 'dismiss'):
                    raise RecordingError('弹窗动作只能是 accept 或 dismiss')
                step['value'] = action
                step['dialog'] = dict(step.get('dialog') or {}, action=action)
            elif kind in ('assert', 'wait'):
                if 'intent' in changes:
                    # 整条替换和「只调等待」不能混着来：两套字段一起传，最后写进去的
                    # 是哪个值取决于执行顺序，用户看到的和落库的可能不是一回事。
                    mixed = sorted(set(changes) - {'intent'})
                    if mixed:
                        raise RecordingError('整条替换断言内容时不能再单独传：%s' % '、'.join(mixed))
                    self._replace_step_intent(step, changes['intent'])
                else:
                    try:
                        merged = intent_mod.apply_poll(step.get('intent') or {}, changes)
                    except intent_mod.IntentError as exc:
                        raise RecordingError(str(exc))
                    step['intent'] = merged
                    # 等待时长决定它到底是「立即断言」还是「等到成立」，类型跟着变，
                    # 生成端才能挑对模板（expect 一次 vs Wait Until / expect.poll）。
                    step['type'] = ir.step_type_for_intent(merged['type'], merged)
            elif kind == 'click':
                # 两个开关各自独立：只传 retry 不能把 settle 擦掉，反之亦然。
                if 'settle' in changes:
                    settle = changes.get('settle')
                    if settle in (None, False):
                        step.pop('settle', None)
                    else:
                        raw = settle.get('timeout') if isinstance(settle, dict) else settle
                        try:
                            seconds = float(raw)
                        except (TypeError, ValueError):
                            raise RecordingError('等待时间必须是数字')
                        if not 0.5 <= seconds <= 360:
                            raise RecordingError('等待时间需在 0.5 ~ 360 秒之间')
                        step['settle'] = {'timeout': seconds}
                if 'retry' in changes:
                    retry = changes.get('retry')
                    if retry in (None, False):
                        step.pop('retry', None)
                    else:
                        conf = retry if isinstance(retry, dict) else {}
                        try:
                            times = int(conf.get('times') or 0)
                            gap = int(conf.get('gap_ms') or 0)
                        except (TypeError, ValueError):
                            raise RecordingError('重试次数和间隔必须是整数')
                        # 次数是总尝试次数，最小 2 才有意义（1 等于不重试）。
                        if not 2 <= times <= 5:
                            raise RecordingError('重试次数需在 2 ~ 5 之间（含第一次点击）')
                        if not 50 <= gap <= 5000:
                            raise RecordingError('重试间隔需在 50 ~ 5000 毫秒之间')
                        step['retry'] = {'times': times, 'gap_ms': gap}
            elif kind == 'slider':
                cfg = dict(step.get('slider') or {})
                if 'selector' in changes:
                    cfg['selector'] = str(changes.get('selector') or '').strip()[:500]
                if 'attempts' in changes:
                    cfg['attempts'] = _clamp(changes.get('attempts'), 0, 5, 2)
                if 'timeout' in changes:
                    cfg['timeout'] = _clamp(changes.get('timeout'), 5, 90, 20)
                if 'model' in changes:
                    # 空串是有意义的：表示「回到设置里的那个」，不是「没改」
                    cfg['model'] = str(changes.get('model') or '').strip()[:200]
                step['slider'] = cfg
            elif kind == 'captcha':
                cfg = dict(step.get('captcha') or {})
                if 'selector' in changes:
                    cfg['selector'] = str(changes.get('selector') or '').strip()[:500]
                if 'input_selector' in changes:
                    cfg['input_selector'] = str(changes.get('input_selector') or '').strip()[:500]
                if 'charset' in changes:
                    charset = str(changes.get('charset') or '').strip()
                    if charset not in CAPTCHA_CHARSETS:
                        raise RecordingError('字符集只能是 %s' % ' / '.join(CAPTCHA_CHARSETS))
                    cfg['charset'] = charset
                if 'length' in changes:
                    cfg['length'] = _clamp(changes.get('length'), 0, 12, 0)
                if 'attempts' in changes:
                    cfg['attempts'] = _clamp(changes.get('attempts'), 0, 5, 2)
                if 'timeout' in changes:
                    cfg['timeout'] = _clamp(changes.get('timeout'), 5, 90, 20)
                if 'model' in changes:
                    cfg['model'] = str(changes.get('model') or '').strip()[:200]
                step['captcha'] = cfg
            elif kind == 'upload':
                if 'file' in changes:
                    info = changes.get('file')
                    if not isinstance(info, dict):
                        raise RecordingError('文件信息格式不对')
                    rel = str(info.get('path') or '').strip()
                    if not rel:
                        raise RecordingError('请先选择要导入的文件')
                    try:
                        real = assets.abs_path(self.workspace, rel)
                    except assets.AssetError as exc:
                        raise RecordingError(str(exc)) from exc
                    if not real.is_file():
                        raise RecordingError('文件不存在：%s' % rel)
                    step['file'] = dict(step.get('file') or {},
                                        path=rel,
                                        name=str(info.get('name') or real.name)[:120],
                                        size=int(info.get('size') or real.stat().st_size),
                                        sha256=str(info.get('sha256') or '')[:64])
            elif kind == 'download':
                if 'expect' in changes:
                    step['expect'] = _clean_expect(changes.get('expect'))
            else:  # fill / select
                # 只换元素（target_alias）时不带 value：这时候不该逼前端把原值回传，
                # 否则「只想换个输入框」会被判成「值必须是字符串」。
                if 'value' in changes:
                    value = changes.get('value')
                    if not isinstance(value, str):
                        raise RecordingError('值必须是字符串')
                    if len(value) > MAX_VALUE_LENGTH:
                        raise RecordingError('值最长 %d 个字符' % MAX_VALUE_LENGTH)
                    step['value'] = value
                if 'label' in changes:
                    label = changes.get('label')
                    step['label'] = (label or '').strip() or None
        self._schedule_hud()
        return self.snapshot()

    def _pick_of(self, alias):
        """最近一次拾取里叫这个名字的元素。"""
        return next((p for p in reversed(self._picks)
                     if (p.get('target') or {}).get('alias') == alias), None)

    def _target_for_reuse(self, alias):
        """按别名取一份可以挂到步骤上的 target：(target, frame, page_index)。

        拾取优先于已录步骤：同一个别名可能先在主标签页录过、后来又在新标签页重拾，
        这时用户要的是**刚刚点的那个**。取反了会把步骤指回旧页面的旧元素，
        而且要等到回放才暴露。
        """
        pick = self._pick_of(alias)
        if pick is not None:
            return pick.get('target'), pick.get('_frame'), pick.get('page_index')
        target, frame = self._find_target_with_frame(alias)
        return target, frame, None

    def _retarget_references(self, old_alias, new_alias, new_target, step):
        """把引用旧别名的断言 / 等待改到新元素上。

        两种引用都在这一个地方：intent.target（断言目标）和 intent.table.alias
        （行断言「认哪张表」的锚点）。断言的 step['target'] 也要跟着换，否则
        intent 指向新元素、step 里的定位还是旧的，生成出来的两半对不上。
        """
        if not old_alias or not new_alias or old_alias == new_alias:
            return
        for other in self._steps:
            if other is step:
                continue
            intent = other.get('intent')
            if not isinstance(intent, dict):
                continue
            if intent.get('target') == old_alias:
                intent['target'] = new_alias
                if other.get('type') in ('assert', 'wait'):
                    other['target'] = copy.deepcopy(new_target)
            table = intent.get('table')
            if isinstance(table, dict) and table.get('alias') == old_alias:
                table['alias'] = new_alias

    def _replace_step_target(self, step, alias):
        """换掉这一步的目标元素。alias 只能来自拾取或已录元素的别名。

        不给「手写定位」的入口：手写的选择器绕开了录制时的唯一性校验，
        真错了要到回放才暴露。拾取走的是同一套 make_target，候选也是齐的。
        """
        alias = str(alias or '').strip()
        if not alias:
            raise RecordingError('缺少要换成的元素')
        target, frame, page_index = self._target_for_reuse(alias)
        if target is None:
            raise RecordingError('没有名为 %r 的元素，请先在浏览器里拾取' % alias)
        old_alias = ((step.get('target') or {}).get('alias') or '').strip()
        step['target'] = copy.deepcopy(target)
        # 换元素后，引用旧别名的断言 / 等待要一起换到新元素上：
        # 它们引用的是「这一步点的那个元素」，而用户改的正是这个。
        # 不跟着换的话，回放时会报「元素不存在」，而界面上看起来什么都没错。
        self._retarget_references(old_alias, step['target'].get('alias'), step['target'], step)
        if frame is not None:
            step['_frame'] = frame
        # 元素可能在另一个标签页上：拾取时记下的页序号比「当前页」可靠。
        # 生成端按 page_index 分页面，不跟着走会把步骤写到错的页上。
        if page_index is not None:
            step['page_index'] = page_index
        # 导入的 input 路径是按旧控件算出来的；换了控件必须作废，
        # 否则回放会往旧元素里塞文件。空串表示回放时按 target 现场再找一次。
        if step.get('type') == 'upload' and old_alias != alias:
            step['file'] = dict(step.get('file') or {}, selector='')

    def _replace_step_intent(self, step, raw):
        """整条替换断言 / 等待的意图：改期望值、换类型、行断言改列都走这里。

        校验复用 intent.validate —— 和插入同一条规则，不另写一套。目标元素按别名重新
        解析，所以断言换元素也是这一条路（intent.target 传新别名即可）。
        """
        try:
            checked = intent_mod.validate(raw, self.aliases())
        except intent_mod.IntentError as exc:
            raise RecordingError(str(exc))
        # 先解析目标、后落库：解析失败时不能留下「intent 已换、target 还是旧的」这种
        # 半截状态，那种步骤生成出来的定位和断言对不上，比直接报错难查得多。
        target = frame = page_index = None
        if checked.get('target'):
            target, frame, page_index = self._target_for_reuse(checked['target'])
            if target is None:
                raise RecordingError('没有名为 %r 的元素' % checked['target'])
        step['intent'] = checked
        step['value'] = checked.get('value')
        if target is not None:
            step['target'] = copy.deepcopy(target)
            if frame is not None:
                step['_frame'] = frame
            if page_index is not None:
                step['page_index'] = page_index
        else:
            # 换成不需要目标的断言（地址 / 整页文字）时把 target 清成 None，
            # 不删键：步骤对象一直带着这个键，删掉会让下游的 step['target'] 直接 KeyError。
            step['target'] = None
        step['type'] = ir.step_type_for_intent(checked['type'], checked)

    def patch_target(self, no, patch):
        """把回放里验证过的定位写回这一步。只换定位，不碰业务字段。

        写回的是「当前页面上重新数出来的一份候选 + 新的主定位」，不是随手改一个
        字符串：回放（PW 读 primary / RF 读 candidates）和生成端用的是同一套挑选
        函数，两边会同时改口，不会出现「回放过了、生成的还是旧定位」。

        patch 里允许的键：primary / candidates / clear_frame。别的键一律拒绝——
        这个入口只该被 healer 用，别让它长成第二个「随便改步骤」的后门。
        """
        unexpected = sorted(set(patch or {}) - {'primary', 'candidates', 'clear_frame', 'retry_only'})
        if unexpected:
            raise RecordingError('修复补丁里有不支持的字段：%s' % '、'.join(unexpected))
        with self._lock:
            idx = self._index_of(no)
            step = self._steps[idx]
            target = step.get('target')
            if not target:
                raise RecordingError('这一步没有目标元素，无法修复定位')
            before = copy.deepcopy(target)
            if patch.get('primary'):
                target['primary'] = copy.deepcopy(patch['primary'])
            if patch.get('candidates'):
                target['candidates'] = copy.deepcopy(patch['candidates'])
            if patch.get('clear_frame'):
                snap = dict(target.get('snap') or {})
                snap['frame_url'] = None
                snap['frame_name'] = None
                target['snap'] = snap
            # 用户亲手挑过的那条可能已经被换掉了，留着会让生成端去调一个不存在的候选。
            chosen = target.get('chosen')
            if chosen:
                descs = {c.get('desc') for c in target.get('candidates') or []}
                if chosen.get('desc') not in descs:
                    target.pop('chosen', None)
            self._heal_history.append({'no': no, 'before': before,
                                       'after': copy.deepcopy(target),
                                       'at': time.time()})
        self._schedule_hud()
        return self.snapshot()

    def undo_heal(self, no=None):
        """撤销最近一次（或某一编号的）定位修复。"""
        with self._lock:
            if not self._heal_history:
                raise RecordingError('没有可撤销的修复')
            idx = len(self._heal_history) - 1
            if no is not None:
                found = next((i for i in range(len(self._heal_history) - 1, -1, -1)
                              if self._heal_history[i]['no'] == no), None)
                if found is None:
                    raise RecordingError('第 %s 步没有可撤销的修复' % no)
                idx = found
            record = self._heal_history.pop(idx)
            step = self._steps[self._index_of(record['no'])]
            step['target'] = record['before']
        self._schedule_hud()
        return self.snapshot()

    def heal_history(self):
        with self._lock:
            return [{'no': r['no'], 'at': r['at'],
                     'before': (r['before'].get('primary') or {}).get('desc'),
                     'after': (r['after'].get('primary') or {}).get('desc')}
                    for r in self._heal_history]

    def add_capture_step(self, config=None, after_no=None):
        """插入一步「提取变量」：把页面上一处文字读出来存进变量。

        capture 是纯读：不改页面，所以和点击 / 输入不同，**录制中和停止后走同一条路**。
        不需要命令通道，也不要求浏览器还开着——真正去读页面发生在回放时，
        录制这边只是把「读哪个元素、抽第几个数字、存成什么名字」记下来。
        """
        config = config or {}
        alias = str(config.get('target_alias') or '').strip()
        if not alias:
            raise RecordingError('先拾取要提取的元素')
        try:
            var = ir.check_var_name(config.get('var'))
        except ValueError as exc:
            raise RecordingError(str(exc))
        mode = str(config.get('mode') or 'number').strip()
        if mode not in ir.CAPTURE_MODES:
            raise RecordingError('取值方式只能是 %s' % ' / '.join(ir.CAPTURE_MODES))
        raw_nth = config.get('nth')
        if raw_nth in (None, ''):
            nth = 1
        else:
            try:
                nth = int(raw_nth)
            except (TypeError, ValueError):
                raise RecordingError('取第几个数字必须是整数')
        if not 1 <= nth <= ir.MAX_CAPTURE_INDEX:
            raise RecordingError('取第几个数字需在 1 ~ %d 之间' % ir.MAX_CAPTURE_INDEX)
        wait = _clamp_capture_wait(config.get('wait'))
        with self._lock:
            after_no = self._after_no_for_manual(after_no)
            target = self._find_target(alias)
            if target is None:
                raise RecordingError('没有名为 %r 的元素' % alias)
            # 同名变量会让后面的断言不知道引用的是哪一个，生成出来也是重复赋值。
            for other in self._steps:
                if other.get('type') == 'capture' and (other.get('capture') or {}).get('var') == var:
                    raise RecordingError('变量名 %s 已经用过了，换一个' % var)
            step = ir.make_step('capture', no=0, target=target, source='manual',
                                page_index=self._page_index_near(after_no),
                                capture=_capture_conf(mode, nth, var, wait))
            self._insert_step(step, after_no)
            self._renumber()
        self._schedule_hud()
        return self.snapshot()

    def add_action_step(self, config=None, after_no=None):
        """插入一步「点击 / 输入」：手写一个动作，落在指定步骤之后。

        产物和录制得到的点击、输入完全一样（同一种 step type、同一份 target），
        回放和生成走同一条路，不需要为它多写一套模板。

        和录制唯一的区别：**不会真的在页面上执行**。点击要现场按下、输入要真的打字，
        而这一步只知道「以后要做什么」。所以它只解决「漏了一步、想插在这里」，
        不解决「想靠它改变当前页面状态」——后者要先录出来（就近续录见 set_insert_after）。

        元素必须来自拾取或已录元素：手写定位绕开了录制时的唯一性校验，错了要到回放才暴露。
        """
        config = config or {}
        kind = str(config.get('type') or 'click').strip()
        if kind not in ('click', 'fill'):
            raise RecordingError('只能插入点击或输入')
        alias = str(config.get('target_alias') or '').strip()
        if not alias:
            raise RecordingError('先拾取要操作的页面元素')
        value = None
        if kind == 'fill':
            value = config.get('value')
            if value is None:
                value = ''
            if not isinstance(value, str):
                raise RecordingError('输入内容必须是文字')
            if len(value) > MAX_VALUE_LENGTH:
                raise RecordingError('输入内容最长 %d 个字符' % MAX_VALUE_LENGTH)
        with self._lock:
            after_no = self._after_no_for_manual(after_no)
            target, _, page_index = self._target_for_reuse(alias)
            if target is None:
                raise RecordingError('没有名为 %r 的元素，请先在浏览器里拾取' % alias)
            if page_index is None:
                page_index = self._page_index_near(after_no)
            # deepcopy：拾取得到的 target 还挂在 _picks 上，共享同一个对象时
            # 后面改某一步的元素会连带改掉另一步（_replace_step_target 也是这么做的）。
            step = ir.make_step(kind, no=0, target=copy.deepcopy(target), value=value,
                                page_index=page_index, source='manual')
            if kind == 'click':
                # 和录制的点击一致：先等元素可见再点，慢页面不会一上来就扑空。
                step['settle'] = default_settle('click')
            self._insert_step(step, after_no)
            self._renumber()
        self._schedule_hud()
        return self.snapshot()

    def add_compare_steps(self, config=None, after_no=None):
        """一次插好「取两个值 + 比一次」。

        表单里直接拾两侧时走这里。变量在这儿是纯中间物：只比一次的话，让用户先插
        两条提取步骤、再回来选两次变量，等于把一件事拆成三遍做。

        产物仍然是标准的三条步骤——变量看得见、改得动，后面的断言也能复用，
        生成出来就是「抽两个数 + 比一次」，读得懂。三条一起插是为了不留半截：
        只插进一条提取步骤，用户根本看不出发生过什么。
        """
        config = config or {}
        op = str(config.get('op') or 'equal').strip()
        if op not in ('equal', 'not_equal'):
            raise RecordingError('比较关系只能是相等或不相等')
        compare = str(config.get('compare') or 'auto').strip()
        if compare not in ('auto', 'number', 'text'):
            raise RecordingError('比较方式只能是自动 / 数字 / 文字')
        # 先在锁外把两侧都校验完：报错时手上不能已经有插进去的步骤。
        sides = [self._compare_side(config.get('left'), '左边'),
                 self._compare_side(config.get('right'), '右边')]
        if sides[0].get('const') is not None:
            raise RecordingError('左边要用变量或页面元素：常量请放在右边')
        with self._lock:
            after_no = self._after_no_for_manual(after_no)
            used = self._var_names()
            for side in sides:
                if side.get('const') is not None:
                    # 常量不产生提取步骤，也不占用变量名。左边不行：整条断言本来就
                    # 是「拿一个随页面变的值去比一个定值」，两边都写死就没什么可验的了。
                    continue
                if not side.get('target_alias'):
                    # 这一侧引用已有变量：不新建提取步骤，但变量必须真的存在，
                    # 否则这条断言要到回放才报「还没有值」，那时已经离现场很远了。
                    if side['var'] not in used:
                        raise RecordingError('变量 %s 还没有值：先给它插一步「提取变量」'
                                             % side['var'])
                    continue
                name = side.get('var')
                if name:
                    if name in used:
                        raise RecordingError('变量名 %s 已经用过了，换一个' % name)
                else:
                    name = self._next_var_name(used)
                used.append(name)
                side['var'] = name
            page_index = self._page_index_near(after_no)
            block = []
            for side in sides:
                if side.get('const') is not None or not side.get('target_alias'):
                    continue          # 常量 / 引用已有变量：不新建提取步骤
                target = self._find_target(side['target_alias'])
                if target is None:
                    raise RecordingError('没有名为 %r 的元素' % side['target_alias'])
                block.append(ir.make_step('capture', no=0, target=target, source='manual',
                                          page_index=page_index,
                                          capture={'mode': side['mode'], 'nth': side['nth'],
                                                   'var': side['var']}))
            match = {'type': 'values_match', 'target': None, 'value': None,
                     'timeout': None, 'interval': None, 'reload': False,
                     'left_var': sides[0]['var'], 'left_element': None,
                     'right_var': sides[1]['var'], 'right_element': None,
                     'right_const': sides[1].get('const'),
                     'op': op, 'compare': compare}
            step = ir.make_step(ir.step_type_for_intent('values_match', match), no=0,
                                target=None, source='manual', page_index=page_index)
            step['intent'] = match
            step['text'] = None
            block.append(step)
            self._insert_block(block, after_no)
            self._renumber()
        self._schedule_hud()
        return self.snapshot()

    def _compare_side(self, raw, label):
        """一侧值从哪来：引用已有变量、手写常量，或者「页面元素 + 取第几个数字」。"""
        if not isinstance(raw, dict):
            raise RecordingError('%s还没有选' % label)
        var = str(raw.get('var') or '').strip()
        alias = str(raw.get('target_alias') or '').strip()
        # 常量用 `in` 判断而不是判真值：空串是合法常量（比「这段文字是空的」），
        # 和「没填」要分开。它比变量和元素都优先——前端只会给一种，这里只定规则。
        if 'const' in raw and raw.get('const') is not None:
            text = str(raw['const'])
            if len(text) > ir.MAX_CONST_LENGTH:
                raise RecordingError('常量最长 %d 个字符' % ir.MAX_CONST_LENGTH)
            return {'var': None, 'target_alias': None, 'const': text}
        if not alias:
            if not var:
                raise RecordingError('%s还没有选变量，也没有拾取元素' % label)
            try:
                return {'var': ir.check_var_name(var), 'target_alias': None}
            except ValueError as exc:
                raise RecordingError(str(exc)) from exc
        mode = str(raw.get('mode') or 'number').strip()
        if mode not in ir.CAPTURE_MODES:
            raise RecordingError('取值方式只能是 %s' % ' / '.join(ir.CAPTURE_MODES))
        try:
            nth = int(raw.get('nth') or 1)
        except (TypeError, ValueError):
            raise RecordingError('取第几个数字必须是整数') from None
        if not 1 <= nth <= ir.MAX_CAPTURE_INDEX:
            raise RecordingError('取第几个数字需在 1 ~ %d 之间' % ir.MAX_CAPTURE_INDEX)
        if var:
            try:
                var = ir.check_var_name(var)
            except ValueError as exc:
                raise RecordingError(str(exc)) from exc
        return {'var': var or None, 'target_alias': alias, 'mode': mode, 'nth': nth}

    def _var_names(self):
        """当前已经占用的变量名。

        「提取变量」步骤和接口步骤的 captures 是同一个命名空间——生成脚本时都写成
        同名变量，断言和输入引用的也是它。自动变量名（cmp_1）必须看见接口这一路，
        否则会先给出一个必然冲突的名字，等用户点插入才报错。
        """
        names = []
        for step in self._steps:
            if step.get('type') == 'capture':
                var = (step.get('capture') or {}).get('var')
                if var:
                    names.append(var)
            elif step.get('type') == 'request':
                names.extend(c.get('var') for c in (step.get('captures') or [])
                             if c.get('var'))
        return names

    def _next_var_name(self, used=None):
        """自动变量名：cmp_1、cmp_2……跳过已经占用的。

        比「提取变量」表单里那个必填的名字好记：这一路是临时中间物，用户没有
        理由在插入前先想一个名字；名字进了步骤列表之后随时能改。
        """
        used = set(used if used is not None else self._var_names())
        index = 1
        while 'cmp_%d' % index in used:
            index += 1
        return 'cmp_%d' % index

    def _insert_block(self, block, after_no):
        """整块插在 after_no 后面，块内顺序不变。

        不能复用 _insert_step 循环插：那样每插一条都要重算一次位置，遇到
        「点击 → 新标签页」的挪位规则时会把自己挤散。取值必须排在比较前面。

        和单步插入一样：没给落点就跟着补录锚点，插在锚点后面时锚点前移到块尾。
        """
        anchor = getattr(self, '_insert_after', None)
        if after_no is None and anchor is not None and self._identity_index(anchor) is not None:
            after_no = anchor.get('no')
        if after_no is None:
            self._steps.extend(block)
            return
        if int(after_no) == 0:
            self._steps[0:0] = block
            return
        idx = self._index_of(after_no)
        at_anchor = anchor is not None and self._steps[idx] is anchor
        idx += 1
        if idx < len(self._steps) and self._steps[idx]['type'] == 'new_page':
            idx += 1
        self._steps[idx:idx] = block
        if at_anchor and block:
            self._insert_after = block[-1]

    def add_intent_step(self, intent, text=None, after_no=None):
        """插入断言 / 等待 / 睡眠。intent 必须已由 intent.validate 校验过。

        text 保存用户原文；after_no 为空则追加到末尾，否则插入到该步骤之后。
        断言的标签页跟着锚点走：以前固定写 0，多标签页录制时断言会被写到主标签页上。
        """
        step_type = ir.step_type_for_intent(intent['type'], intent)
        with self._lock:
            after_no = self._after_no_for_manual(after_no)
            target = None
            if intent.get('target'):
                target = self._find_target(intent['target'])
                if target is None:
                    raise RecordingError('没有名为 %r 的元素' % intent['target'])
            page_index = self._page_index_near(after_no)
            step = ir.make_step(step_type, no=0, target=target, value=intent.get('value'),
                                page_index=page_index, source='manual')
            step['intent'] = intent
            step['text'] = text
            self._insert_step(step, after_no)
            self._renumber()
        self._schedule_hud()
        return self.snapshot()

    def insert_wait(self, no, seconds=1.0, position='before'):
        """在指定步骤前/后插一条固定等待（录制风险提示 / 即时回放提示的一键补等待）。

        插的是普通 sleep 步骤，后续回放/生成完全按普通录制步骤处理，不引入任何自动等待。
        """
        st = getattr(self, '_replay', None)
        if st and st.get('running'):
            raise RecordingError('回放进行中，等这次回放结束再插入等待')
        try:
            checked = intent_mod.validate({'type': 'sleep', 'seconds': seconds}, self.aliases())
        except intent_mod.IntentError as exc:
            raise RecordingError(str(exc))
        after = str(position or 'before') == 'after'
        with self._lock:
            idx = self._index_of(no)
            target = self._steps[idx]
            if after:
                at = idx
                # 不能拆开「点击 → 新标签页」：要插在点击后时落到 new_page 后面。
                if at + 1 < len(self._steps) and self._steps[at + 1].get('type') == 'new_page':
                    at += 1
                step = ir.make_step('sleep', no=0, source='manual',
                                    page_index=target.get('page_index') or 0)
                step['intent'] = checked
                if target.get('group'):
                    step['group'] = target['group']
                self._steps.insert(at + 1, step)
            else:
                # 不能插进「点击 → 新标签页」之间：目标本身是 new_page 时插到触发它的点击前。
                if target.get('type') == 'new_page' and idx > 0:
                    idx -= 1
                    target = self._steps[idx]
                step = ir.make_step('sleep', no=0, source='manual',
                                    page_index=target.get('page_index') or 0)
                step['intent'] = checked
                # 插在分组里时跟着组走，免得把一个连续分组切成两段。
                if target.get('group'):
                    step['group'] = target['group']
                self._steps.insert(idx, step)
            # 提示对应的是插入前那次风险/回放，插完就摘掉，避免改完还挂着旧提示。
            target.pop('replay_hint', None)
            target.pop('risk_hint', None)
            self._renumber()
        self._schedule_hud()
        return self.snapshot()

    def insert_wait_before(self, no, seconds=1.0):
        return self.insert_wait(no, seconds, 'before')

    def _insert_step(self, step, after_no):
        """插到 after_no 之后（None 表示跟着补录锚点，没有锚点才追加到末尾）。
        调用方需持有 self._lock。

        `0` 是特殊值：插到最前面。列表里没有「第 0 步」，但「补在第 1 步之前」
        需要一个落点——回放从第 1 步就挂了的时候，补的那一步只能在它前面。

        手动插入一律吃锚点，和录制的步骤走同一个落点：不然「从第 74 步继续录制」
        之后点工具栏的刷新，新步骤会掉到末尾（第 76 步），和用户看到的锚点对不上。
        插在锚点后面时锚点前移到新步骤——否则接下来录的那一步会插到这一步**前面**，
        刚插的刷新就跑到后面去了。
        """
        anchor = getattr(self, '_insert_after', None)
        if after_no is None and anchor is not None and self._identity_index(anchor) is not None:
            after_no = anchor.get('no')
        if after_no is None:
            self._steps.append(step)
            return
        if int(after_no) == 0:
            self._steps.insert(0, step)
            return
        idx = self._index_of(after_no)
        at_anchor = anchor is not None and self._steps[idx] is anchor
        # 不能插进「点击 → 标签页切换」之间，否则那一步的绑定就断了。
        if idx + 1 < len(self._steps) and self._steps[idx + 1]['type'] == 'new_page':
            idx += 1
        self._steps.insert(idx + 1, step)
        if at_anchor:
            self._insert_after = step

    def _after_no_for_manual(self, after_no):
        """手动插入的落点：显式给了就用，否则跟着「就地续录锚点」，都没有就追加到末尾。

        为什么需要这条兜底：刷新、关闭、滑块、验证码、导入、下载、动作调用在工具栏
        加的时候不知道用户想插在哪儿——不读锚点就永远落在末尾，用户只能加完再往上拖。
        锚点只由用户显式设置（回放失败不再自动接管），所以这里读到的一定是他自己选的。

        解析出来的落点还要传给 _page_index_near：新步骤属于哪个标签页得看锚点，
        不能按「当前页」猜，多标签页录制时那样会把步骤挂到错的页上。
        """
        if after_no is not None:
            return after_no
        anchor = getattr(self, '_insert_after', None)
        if anchor is None:
            return None
        if self._identity_index(anchor) is None:
            return None
        return anchor.get('no')

    def set_insert_after(self, no=None):
        """把「接下来录到的步骤落在哪里」指到某一步之后；no 为空表示回到末尾。

        补录漏掉的一步时，先录到末尾再拖过去很别扭：步骤一长，拖拽的落点根本对不准。
        指一个锚点之后，用户照常在页面上操作，新步骤就长在这条线后面，顺序天然正确。

        只影响**新录到的**步骤，已经存在的步骤一律不动；锚点跟着每一步往后走，
        连续补录仍然保持先后顺序。
        """
        with self._lock:
            if no in (None, '', 0, '0'):
                self._insert_after = None
            else:
                try:
                    self._insert_after = self._steps[self._index_of(int(no))]
                except (TypeError, ValueError):
                    raise RecordingError('锚点步骤必须是整数') from None
        self._schedule_hud()
        return self.snapshot()

    @property
    def insert_after(self):
        """当前锚点的编号；没有锚点、或锚点步骤已被删掉时是 None。

        锚点被删后自动回到末尾，不留一个指向不存在步骤的锚点——
        那种状态会让「下一步落在哪」变得不可预测，而用户已经看不到原因了。
        """
        anchor = getattr(self, '_insert_after', None)
        if anchor is None or self._identity_index(anchor) is None:
            return None
        return anchor.get('no')

    def _identity_index(self, step):
        """步骤对象在列表里的下标，按**对象身份**找。

        不能用 list.index / in：它们按 == 比内容，两个内容相同的 dict 会被认成同一个，
        连续补两步一模一样的点击时，锚点会悄悄指向前面那一条。找不到返回 None。
        """
        for i, item in enumerate(self._steps):
            if item is step:
                return i
        return None

    def _tail_step(self):
        """本次录制最后落下的那一步。调用方需持有 self._lock。

        正常追加时它就是列表末尾；就地插入时末尾是原有的后续步骤，不能拿它当「上一步」——
        否则输入合并、新标签页补地址这些判断会被未来步骤干扰。锚点每插一步就前移，
        所以它就是刚录完的那一步。
        """
        anchor = getattr(self, '_insert_after', None)
        if anchor is not None and self._identity_index(anchor) is not None:
            return anchor
        return self._steps[-1] if self._steps else None

    def _append_recorded(self, step):
        """把刚录到的一步落到列表里。调用方需持有 self._lock。

        有锚点时插在锚点后面并把锚点前移到这一步，所以连续补录的顺序是对的；
        没有锚点就是普通追加。和 _insert_step 一样不能让「点击 → 标签页切换」分开。
        """
        anchor = getattr(self, '_insert_after', None)
        at = self._identity_index(anchor) if anchor is not None else None
        if at is None:
            self._insert_after = None
            self._steps.append(step)
            return
        idx = at + 1
        if idx < len(self._steps) and self._steps[idx]['type'] == 'new_page':
            idx += 1
        self._steps.insert(idx, step)
        self._insert_after = step

    def add_reload_step(self, after_no=None):
        """插入一步「刷新页面」，录制中顺带真的刷新一次。

        刷新只走这条路，不做自动检测：自动检测分不清「SPA 启动时的同文档导航」
        和「用户真的刷了」，已经证明会多记。显式添加还有个好处是能补录——
        行内「+」可以让它落在任意一步之后。

        停止即关浏览器之后仍然可用：这一步不读页面内容，只是往列表里加一条，
        真正的刷新发生在回放时。录制线程还在时才需要走命令通道去实际刷新。
        """
        thread = getattr(self, '_thread', None)
        if thread is None or not thread.is_alive() or getattr(self, '_closed', False):
            return self._add_reload(after_no)
        return self._call('reload', after_no=after_no)

    def add_goto_step(self, url, after_no=None):
        """插入一步「打开页面」，录制中顺带真的导航过去。

        和「关闭浏览器」不一样：那一步只声明、不动浏览器；这里必须真跳——不跳的话
        用户接着点的是旧页面，录下来的步骤和脚本要表达的「先去那一页」对不上。
        停止录制后只往列表里加一条：那时已经没有「当前页面」需要对齐了。
        """
        url = _check_nav_url(url)
        thread = getattr(self, '_thread', None)
        if thread is None or not thread.is_alive() or getattr(self, '_closed', False):
            return self._add_goto(url, after_no)
        return self._call('goto', url=url, after_no=after_no)

    def add_close_step(self, after_no=None):
        """插入一步「关闭浏览器」。

        和「刷新」不同，这一步**不会真的去关浏览器**——关了这次录制就结束了，后面的
        操作再也录不到。它只是一条声明：生成出的脚本走到这里时结束浏览器。所以录制中
        和停止后都只改列表，没有命令通道。
        """
        with self._lock:
            after_no = self._after_no_for_manual(after_no)
            step = ir.make_step('close', no=0, source='manual',
                                page_index=self._page_index_near(after_no))
            self._insert_step(step, after_no)
            self._renumber()
        self._schedule_hud()
        return self.snapshot()

    def _assert_vars_free(self, exclude, captures):
        """接口提取的变量名不能和已有变量撞车。

        「提取变量」步骤和接口的 captures 共用一个命名空间（生成端都写成同名变量）。
        撞了之后后一个会静默盖掉前一个，断言比的到底是哪个值就说不清了，
        而且要到回放通过之后才会发现。
        """
        wanted = {item['var'] for item in (captures or []) if item.get('var')}
        if not wanted:
            return
        for other in self._steps:
            if other is exclude:
                continue
            if other.get('type') == 'capture':
                names = [(other.get('capture') or {}).get('var')]
            elif other.get('type') == 'request':
                names = [item.get('var') for item in (other.get('captures') or [])]
            else:
                names = []
            for name in names:
                if name and name in wanted:
                    raise RecordingError('变量名 %s 已经用过了（第 %s 步），换一个'
                                         % (name, other.get('no')))

    def add_request_step(self, request, checks=None, captures=None, after_no=None):
        """插入一步「调接口」。纯数据，录制中和停止后走同一条路。

        不真的发一次：录制时发出去会改服务端数据（新建、修改、删除都可能是 POST），
        而这一步是给人补的——填完点插入，列表里立刻多一行才对。
        要验证它通不通，走「即时回放」那一步，那是明确的执行动作。
        """
        try:
            conf, out_checks, out_captures = ir.check_request(request, checks, captures)
        except ValueError as exc:
            raise RecordingError(str(exc))
        with self._lock:
            after_no = self._after_no_for_manual(after_no)
            self._assert_vars_free(None, out_captures)
            step = ir.make_step('request', no=0, source='manual',
                                page_index=self._page_index_near(after_no),
                                request=conf, checks=out_checks, captures=out_captures)
            self._insert_step(step, after_no)
            self._renumber()
        self._schedule_hud()
        return self.snapshot()

    # 这两类步骤不给复制：close 是收尾，复制一条会让后面的步骤永远跑不到；
    # new_page 是「点击打开了新标签页」的内部记录，凭空多一条会把后续步骤绑到错的页上。
    COPY_BLOCKED = ('close', 'new_page')

    def duplicate_step(self, no):
        """把第 no 步原样复制一份，插在它后面。

        为什么值得单开一个入口：断言、下载校验、提取变量这些步骤的配置全在字段里
        （intent / expect / capture / allowWait / timeout / retry），重填一遍要重新
        拾取元素、重新填条件；复制一份再改两个字段就够。而这一步的定位快照是同一
        页面同一时刻数出来的，直接沿用比重新拾取更准——所以状态也一并带过去，
        不标成「待确认」。

        只清两样东西：no（重新编号）和 target.shot（截图是按原步骤号存的，带过去
        会指向那一步的画面）。内部字段（_frame 等 Playwright 对象）用 replay_view
        剔掉，深拷贝才不会把整个 Frame 拖进来。
        """
        with self._lock:
            try:
                src = self._steps[self._index_of(int(no))]
            except (TypeError, ValueError):
                raise RecordingError('要复制的步骤号必须是整数') from None
            if src['type'] in self.COPY_BLOCKED:
                raise RecordingError('「%s」这一步不适合复制' % (src.get('label') or src['type']))
            step = copy.deepcopy(ir.replay_view(src))
            step['no'] = 0
            step['source'] = 'manual'
            step.pop('shot', None)
            target = step.get('target')
            if target:
                target.pop('shot', None)
                target.pop('page_gone', None)
            self._insert_step(step, src['no'])
            self._renumber()
        self._schedule_hud()
        return self.snapshot()

    def add_slider_step(self, config=None, after_no=None):
        """插入一步「滑块验证」。

        不做拖动识别：滑块拖动在 DOM 里只是一串 pointermove，和「按住拖一下滚动条」
        长得一模一样，自动识别必然误判。让用户在工具栏显式加一步，语义最清楚。
        这一步没有目标元素，只有三个参数：容器选择器（可空 = 自动识别）、
        重试次数、单次超时。
        """
        return self._call('slider', config=config or {}, after_no=after_no)

    def add_captcha_step(self, config=None, after_no=None):
        """插入一步「验证码识别」。

        和滑块一样是用户显式加的一步：验证码图片和「商品缩略图」在 DOM 里没有
        可靠区别，自动识别只会到处乱认，不如让用户点一下拾取。

        这一步只负责把码填进输入框，不点提交 —— 提交是后面 click 步骤的事，
        这样同一步也能用在注册、找回密码、点「获取短信验证码」上。
        """
        return self._call('captcha', config=config or {}, after_no=after_no)

    def add_upload_step(self, config=None, after_no=None):
        """插入一步「导入文件」。

        和滑块、验证码一样不做自动识别：用户点「选择文件」弹出的是操作系统的文件对话框，
        录制器既拿不到用户选了什么，也不能在 capture 阶段 preventDefault —— 拦下来页面就
        收不到 change，只会录成一个不起作用的假点击。显式加一步，语义最清楚。

        config: {'target': 元素别名, 'file': {'path', 'name', 'size', 'sha256'}}
        """
        return self._call('upload', config=config or {}, after_no=after_no)

    def add_download_step(self, config=None, after_no=None):
        """插入一步「校验下载」。

        下载本身由前面那次点击触发，这一步只负责「等文件落地 + 断言文件本身」。
        独立成一步而不是挂在点击上：文件什么时候下完由后端和网络决定，
        和点击不是同一件事，分开才能单独设超时、单独看失败原因。

        config: {'target': 元素别名, 'expect': {'name', 'min_bytes', 'parse',
                 'min_rows', 'min_rows_var', 'timeout'}}
        """
        return self._call('download', config=config or {}, after_no=after_no)

    def _add_slider(self, config=None, after_no=None, **_):
        config = config or {}
        with self._lock:
            after_no = self._after_no_for_manual(after_no)
            page = self._current_page()
            step = ir.make_step(
                'slider', no=0, source='manual',
                page_index=self._page_index_near(after_no) if after_no else (
                    self._page_index(page) if page is not None else 0),
                slider={
                    # 拾取给的是绝对路径，200 字容易截断成非法选择器，放宽到 500。
                    'selector': str(config.get('selector') or '').strip()[:500],
                    'attempts': max(0, min(int(config.get('attempts') or 2), 5)),
                    # 整步超时：问模型 + 拖动 + 等判定 + 重试共用这一个预算。
                    # 用户设 70，这一步就最多 70 秒（不是每段各 70）。
                    'timeout': max(5, min(int(config.get('timeout') or 60), 90)),
                    # 这一步单独用的视觉模型（provider/model）。空 = 跟设置里的。
                    # 有的模型偶尔不响应，用户不想为了换一次模型去改全局设置。
                    'model': str(config.get('model') or '').strip()[:200],
                },
            )
            self._insert_step(step, after_no)
            self._renumber()
        self._schedule_hud()
        return self.snapshot()

    def _add_captcha(self, config=None, after_no=None, **_):
        """插入一条「识别验证码并填入」。

        和滑块的区别：滑块自己判断过没过，验证码只负责把码填对 —— 提交是后面
        click「登录」那一步的事。所以这里没有 timeout 之外的成败判定参数。
        """
        config = config or {}
        with self._lock:
            after_no = self._after_no_for_manual(after_no)
            page = self._current_page()
            step = ir.make_step(
                'captcha', no=0, source='manual',
                page_index=self._page_index_near(after_no) if after_no else (
                    self._page_index(page) if page is not None else 0),
                captcha={
                    # 拾取给的是绝对路径，200 字容易截断成非法选择器，放宽到 500。
                    'selector': str(config.get('selector') or '').strip()[:500],
                    'model': str(config.get('model') or '').strip()[:200],
                    'input_selector': str(config.get('input_selector') or '').strip()[:500],
                    'charset': str(config.get('charset') or 'digits').strip()[:10],
                    'length': max(0, min(int(config.get('length') or 0), 12)),
                    'attempts': max(0, min(int(config.get('attempts') or 2), 5)),
                    # 整步超时：问模型 + 拖动 + 等判定 + 重试共用这一个预算。
                    # 用户设 70，这一步就最多 70 秒（不是每段各 70）。
                    'timeout': max(5, min(int(config.get('timeout') or 60), 90)),
                },
            )
            self._insert_step(step, after_no)
            self._renumber()
        self._schedule_hud()
        return self.snapshot()

    def _root_for(self, page, target):
        """目标元素在哪个 frame 里。和回放同一套判断：frame_url 优先，frame_name 兜底。

        老数据只有 frame_url；SPA 换路由或带临时 query 时 url 会失配，所以要留 name 这一手。
        """
        snap = (target or {}).get('snap') or {}
        url = snap.get('frame_url')
        name = snap.get('frame_name')
        if not url and not name:
            return page
        for frame in page.frames:
            if url and frame.url == url:
                return frame
        if name:
            for frame in page.frames:
                if frame.name == name:
                    return frame
        return page

    def _file_input_selector(self, page, target):
        """从拾取到的元素出发，找到真正的 input[type=file]，返回它的 CSS 路径。

        用户能点到的是按钮，真 input 被组件藏着（display:none 或零尺寸）。找不到就返回空串
        ——回放时还会在真实页面上再找一次，那时页面可能才渲染出上传控件，两步都失败才报错。
        """
        root = self._root_for(page, target)
        primary = (target or {}).get('primary') or {}
        spec = primary.get('spec')
        if not spec:
            for cand in (target or {}).get('candidates') or []:
                if cand.get('spec') and cand.get('count') == 1:
                    spec = cand['spec']
                    break
        if not spec:
            return ''
        try:
            locator = build_locator(root, spec)
            if locator.count() > 1 and primary.get('index') is not None:
                locator = locator.nth(primary['index'])
            found = locator.first.evaluate(files.FIND_INPUT_JS)
        except Exception:
            # 元素已经不在、页面正在跳转、或定位写法在这个浏览器上不支持：
            # 空串表示「没找到」，由回放阶段再试一次，不要在这里中断用户的编辑。
            return ''
        return found if isinstance(found, str) else ''

    def _resolve_target(self, value):
        """把接口传来的 target 变成 target 对象。

        平时前端传的是别名（拾取过、或已录过那一步），按别名回查。
        但也允许直接传完整 target：删掉原步骤之后别名就查不到了，
        而用户手上的定位其实还在；从动作库/草稿复制步骤时也是同一种情况。
        """
        if isinstance(value, dict) and value.get('primary'):
            return value
        return self._find_target_with_frame(str(value or '').strip())[0]

    def _add_upload(self, config=None, after_no=None, **_):
        """插入一条「把文件塞进上传控件」。

        文件先在工作区里落定再记步骤：资产路径是相对路径，回放和生成代码都按项目根解析，
        换机器、进 CI 才不会断。前端传来的 size / sha256 只用于展示，真伪以磁盘为准。
        """
        config = config or {}
        raw = config.get('target')
        if isinstance(raw, dict):
            alias = str(raw.get('alias') or '').strip() or '目标元素'
        else:
            alias = str(raw or '').strip()
        if not alias:
            raise RecordingError('请先拾取「选择文件」按钮或上传区域')
        info = config.get('file') or {}
        rel = str(info.get('path') or '').strip()
        if not rel:
            raise RecordingError('请先选择要导入的文件')
        try:
            real = assets.abs_path(self.workspace, rel)
        except assets.AssetError as exc:
            raise RecordingError(str(exc)) from exc
        if not real.is_file():
            raise RecordingError('文件不存在：%s' % rel)
        with self._lock:
            after_no = self._after_no_for_manual(after_no)
            target = self._resolve_target(raw)
            if target is None:
                raise RecordingError('没有名为 %r 的元素' % alias)
            page = self._current_page()
            page_index = self._page_index_near(after_no) if after_no else (
                self._page_index(page) if page is not None else 0)
        selector = ''
        if page is not None:
            try:
                selector = self._file_input_selector(page, target)
            except Exception:
                selector = ''
        payload = {
            'path': rel,
            'name': str(info.get('name') or real.name)[:120],
            'size': int(info.get('size') or real.stat().st_size),
            'sha256': str(info.get('sha256') or '')[:64],
            # 录制时算好的 input 路径：回放优先用它，失效时再按 target 现场找一次。
            'selector': selector,
        }
        with self._lock:
            step = ir.make_step('upload', no=0, target=target, source='manual',
                                page_index=page_index, file=payload)
            self._insert_step(step, after_no)
            self._renumber()
        self._schedule_hud()
        return self.snapshot()

    def _add_download(self, config=None, after_no=None, **_):
        """插入一条「等文件下载完并校验」。

        参数归一交给 _clean_expect：改参数走的是同一个函数，两个入口不会给出不同结论。
        """
        config = config or {}
        raw = config.get('target')
        if isinstance(raw, dict):
            alias = str(raw.get('alias') or '').strip() or '目标元素'
        else:
            alias = str(raw or '').strip()
        if not alias:
            raise RecordingError('请先拾取触发下载的按钮')
        clean = _clean_expect(config.get('expect'))
        with self._lock:
            after_no = self._after_no_for_manual(after_no)
            target = self._resolve_target(raw)
            if target is None:
                raise RecordingError('没有名为 %r 的元素' % alias)
            page = self._current_page()
            step = ir.make_step(
                'download', no=0, target=target, source='manual',
                page_index=self._page_index_near(after_no) if after_no else (
                    self._page_index(page) if page is not None else 0),
                expect=clean,
            )
            self._insert_step(step, after_no)
            self._renumber()
        self._schedule_hud()
        return self.snapshot()

    def _add_reload(self, after_no=None):
        page = self._current_page()
        with self._lock:
            after_no = self._after_no_for_manual(after_no)
            # 刷的是「你现在看的这页」，但步骤要记在落点那一步的页上：
            # 在别的标签页的锚点后面插入时，两者本来就可以不是同一页。
            page_index = self._page_index(page) if page is not None else 0
            if after_no is not None:
                page_index = self._page_index_near(after_no)
            step = ir.make_step('reload', no=0, source='manual',
                                page_index=page_index)
            self._insert_step(step, after_no)
            self._renumber()
        # 只有录制中才真的刷：停止后插这一步只是编辑列表，没有「当前状态」需要对齐。
        if page is not None and self.status == 'recording':
            try:
                self._reload_page(page)
            except Exception as exc:
                self._schedule_hud()
                raise RecordingError('刷新页面失败：%s' % exc)
        self._schedule_hud()
        return self.snapshot()

    def _reload_page(self, page):
        """真的刷新一次。嵌入模式刷 iframe——外壳页刷新不代表被测系统刷新过。"""
        frame = None
        if self._embed:
            for item in page.frames:
                if item is not page.main_frame and self._is_app_frame(item):
                    frame = item
        if frame is not None:
            # 用 setTimeout 把刷新推到 evaluate 返回之后，避免「执行上下文已销毁」的报错。
            frame.evaluate('setTimeout(function () { location.reload(); }, 0)')
            return
        page.reload(wait_until='domcontentloaded')

    def _goto_page(self, page, url):
        """真的打开一次。嵌入模式跳 iframe——外壳页跳走了，被测系统根本没动。"""
        frame = None
        if self._embed:
            for item in page.frames:
                if item is not page.main_frame and self._is_app_frame(item):
                    frame = item
        (frame or page).goto(url, wait_until='domcontentloaded')

    def _add_goto(self, url, after_no=None):
        page = self._current_page()
        with self._lock:
            after_no = self._after_no_for_manual(after_no)
            # 步骤记在落点那一步的页上：在别的标签页的锚点后面插入时，
            # 「现在看的这页」和「这一步所属的页」本来就可以不是同一个。
            page_index = (self._page_index_near(after_no) if after_no is not None
                          else (self._page_index(page) if page is not None else 0))
            step = ir.make_step('goto', no=0, url=url, source='manual',
                                page_index=page_index)
            self._insert_step(step, after_no)
            self._renumber()
        if page is not None and self.status == 'recording':
            # 这一跳是我们自己发起的：_on_navigated 那边不能再记一条同样的 goto。
            self._manual_nav_url = url
            try:
                self._goto_page(page, url)
            except Exception as exc:  # noqa: BLE001 - 超时/证书错误都给一句人话
                self._manual_nav_url = ''
                self._schedule_hud()
                raise RecordingError('打开页面失败：%s' % str(exc)[:200])
        self._schedule_hud()
        return self.snapshot()

    def _page_index_near(self, after_no=None):
        """断言落在哪个标签页：插在某步之后就用那一步的页，追加就用最后一步的页。"""
        if after_no is not None:
            try:
                return self._steps[self._index_of(after_no)].get('page_index') or 0
            except RecordingError:
                return 0
        for step in reversed(self._steps):
            if step.get('page_index'):
                return step['page_index']
        return 0

    def _find_target(self, alias):
        return self._find_target_with_frame(alias)[0]

    def _find_target_with_frame(self, alias):
        """按别名找目标，并把「它在哪个 frame 里」一起带出来（验证要在原来的 frame 上做）。"""
        if not alias:
            return None, None
        for s in reversed(self._steps):
            if s.get('target') and s['target'].get('alias') == alias:
                return s['target'], s.get('_frame')
        for p in self._picks:
            if p['target'].get('alias') == alias:
                return p['target'], p.get('_frame')
        return None, None

    def _renumber(self):
        for i, s in enumerate(self._steps, 1):
            s['no'] = i
        # 编号变了，段的连续性可能也变了（插入/删除/拖动都走这里），顺手维护不变式。
        self._normalize_groups()

    # ---- 线程主循环（只在录制线程内执行 Playwright 调用）----

    def _run(self):
        try:
            with sync_playwright() as p:
                # 面板的 --app 窗口要自己拉进程，得先拿到同一个 Chromium 的可执行文件。
                try:
                    self._chromium_path = p.chromium.executable_path
                except Exception:
                    self._chromium_path = None
                self._browser = p.chromium.launch(headless=self._headless)
                # no_viewport：页面跟随真实窗口大小。Playwright 默认会给 1280×720 的
                # viewport（用 CDP 覆盖渲染尺寸），窗口最大化后页面仍按 1280 渲染，
                # 右边就会空一大块，录制到的也不是用户看到的尺寸。
                # ignore_https_errors：被测系统多是内网地址 + 自签名证书，Chromium 默认
                # 直接报 net::ERR_CERT_AUTHORITY_INVALID，页面根本进不去，录制无从开始。
                # 这是给测试用的浏览器，不做证书校验；产物脚本的证书策略由目标项目的
                # playwright.config 决定（那边需要 ignoreHTTPSErrors: true）。
                self._context = self._browser.new_context(no_viewport=True, ignore_https_errors=True)
                # 悬浮面板开关要在 recorder.js 之前写进页面。
                # 嵌入模式强制关闭：面板本来就在同一个窗口的右边，再浮一层只会盖住被测页面。
                # 独立面板窗口则默认开——面板收起后，页内那颗胶囊是重新打开它的唯一入口。
                hud_on = bool(self._hud_panel) and not self._embed
                self._context.add_init_script(
                    script='window.__AUTOCASE_HUD_PANEL = %s;' % ('true' if hud_on else 'false')
                )
                # 嵌入模式下外壳页（AutoCase 自己）不参与录制，按 origin 告诉注入脚本跳过它。
                if self._embed:
                    shell_origin = '{0.scheme}://{0.netloc}'.format(urlparse(self._embed_url))
                    self._context.add_init_script(
                        script='window.__AUTOCASE_SKIP_ORIGIN = %s;' % json.dumps(shell_origin)
                    )
                self._context.add_init_script(path=RECORDER_JS)
                self._context.on('page', self._on_new_page)
                # 接口旁听是纯观察：不拦请求、不改请求，只记一张卡给面板用。
                # 挂 context 级而不是 page 级，多标签页里发的请求也能收到。
                self._context.on('response', self._on_api_response)
                page = self._context.new_page()
                self._wire(page)
                self._opened = True
                if self._embed:
                    # 先最大化再加载：被测页面按最终宽度完成首次布局，
                    # 否则它会按浏览器默认窗口（约 1280）渲染，全屏后右侧空一大块。
                    self._maximize(page)
                page.goto(self._embed_url or self.base_url, wait_until='domcontentloaded')
                if self._embed:
                    # 外壳页很快，真正要等的是 iframe 里的被测系统。
                    # 它要是被浏览器换成了错误页，启动就该失败并说清楚原因——
                    # 否则状态是「录制中」，用户面对的却是一张打不开的错误页。
                    state = self._wait_app_frame(page)
                    if state == 'error':
                        raise RecordingError(
                            '被测系统没有打开：%s 在浏览器里显示的是错误页。'
                            '常见原因：HTTPS 证书不受信任、地址或端口不通、内网不可达，'
                            '或者该站点禁止被 iframe 嵌入（X-Frame-Options / frame-ancestors）。'
                            % self.base_url)
                self._open_panel()
                # 面板窗口的页面比窗口本身晚一两百毫秒加载完，Chromium 在那一刻会把自己的
                # 窗口提到前台，把刚设给被测页面的焦点抢走（实测启动后 fg 一直是面板）。
                # 等它安静下来再补一次激活，用户落地就能在页面上操作。
                self._raise_after_panel()
                self.status = 'recording'
                self._start_ask_pool()
                if self._driver is not None:
                    self._driver(self, page)
                self._process_inbox()
                self._ready.set()
                self._loop()
        except Exception as exc:
            self.error = str(exc)
            self.status = 'failed'
        finally:
            self._stop_ask_pool()
            self._ready.set()

    # ---- 解析进程（断言智能识别）----

    def _start_ask_pool(self):
        """录制一开始就把解析用的 opencode 拉起来并预热。

        只起一个线程，不阻塞录制：起进程 + 预热要 7 秒，用户这会儿正在看页面。
        """
        if not self._ask_enabled:
            return
        pool = AskPool(self._ask_config, self._ask_model)
        self._ask = pool
        pool.start()

    def _stop_ask_pool(self, delay=0):
        pool = getattr(self, '_ask', None)
        if pool is not None:
            pool.stop(delay=delay)

    def ask_pool(self):
        return getattr(self, '_ask', None)

    def _process_inbox(self):
        while True:
            try:
                task = self._inbox.get_nowait()
            except queue.Empty:
                return
            try:
                task()
            except Exception as exc:
                self._errors.append(str(exc))

    def _loop(self):
        while True:
            self._process_inbox()
            if self._drain_commands():
                return
            # 回放不是一个阻塞命令：每轮跑一步就回主循环，这样「停止」能插进来，
            # 帧也能继续出。75 步一口气跑完的话，用户既停不了也看不清。
            if self._replay_running():
                self._replay_tick()
            if self.status == 'recording' and not self._paused and time.time() - self._last_activity > IDLE_SECONDS:
                # 暂停期间不判超时：用户可能正在页面上查资料或读提示。
                self._mark_stopped('idle_timeout', revalidate=False)
                self._shutdown()
                return
            if self.status in ('stopped', 'idle_timeout') and time.time() - self._last_activity > STOPPED_IDLE_SECONDS:
                # 停止后浏览器一直开着，但没人用了就收掉，别在机器上留窗口。
                self._shutdown()
                return
            try:
                self._pump()
            except Exception as exc:
                self.error = '浏览器已关闭：%s' % exc
                self._mark_stopped('closed', revalidate=False)
                self._shutdown()
                return

    # ---- 就地回放：在录制用的这个浏览器里跑，失败停在原地 ----
    #
    # 和 replay.py 的分工：那边另起一个浏览器，求的是「这份录制还能不能走通」的结论；
    # 这里复用现场，求的是「错了就地改，改完接着验」。所以这边失败**不关浏览器、
    # 不抛异常**，只把状态留在 self._replay 里等用户处理。
    #
    # 为什么要拆成一轮一步（而不是像 replay._run 那样 while 到底）：
    # 同步 Playwright 调用会一直占着录制线程，75 步跑完之前「停止」进不来，用户只能等。
    # 拆开之后每步回到 _loop，命令队列就能插进来。

    def _replay_running(self):
        st = getattr(self, '_replay', None)
        return bool(st and st.get('running'))

    def replay_snapshot(self):
        """给前端的回放状态。任意线程只读，所以不带 steps/page 这类重对象。"""
        st = getattr(self, '_replay', None)
        if not st:
            return None
        return {
            'running': bool(st.get('running')),
            'status': st.get('status'),
            'from_no': st.get('from_no'),
            'total': st.get('total'),
            'done': st.get('done'),
            'current': st.get('current'),
            'failed_no': st.get('failed_no'),
            'error': st.get('error'),
            'fresh': bool(st.get('fresh')),
            'seconds': st.get('seconds'),
            # 慢速回放时每步之间的停顿（毫秒）；0 = 正常速度。
            'delay_ms': int(st.get('delay_ms') or 0),
            # 全量回放前清掉过哪些站点（origin 列表）。前端据此标一句「已清登录态」，
            # 也让「为什么这次 goto 落到了登录页、上次没有」有据可查。
            'reset': list(st.get('reset') or []),
        }

    def start_replay(self, from_no=None, fresh=False, delay_ms=0):
        """开始就地回放。from_no 为空或 fresh 为真时从第 1 步开始。

        delay_ms 是慢速回放时每步之间的停顿（毫秒），只影响观看节奏，
        不改断言等待和超时。
        """
        return self._call('replay_start', from_no=from_no, fresh=fresh, delay_ms=delay_ms)

    def stop_replay(self):
        """停回放：先把标志位落下，再走命令收尾。

        只发命令是不够的——命令要等当前这一步的同步调用返回才轮得到。
        标志位一改，这一步跑完 `_replay_tick` 就不会再开始下一步。
        """
        st = getattr(self, '_replay', None)
        if st and st.get('running'):
            st['running'] = False
            st['status'] = 'stopping'
        return self._call('replay_stop')

    @staticmethod
    def _replay_origin_no(step):
        """展开后的步骤对应前端看到的哪一步。

        动作调用会展开成多条子步骤，编号就重排了；前端只认原编号，
        所以子步骤一律回指它那次 call 的编号。
        """
        if step.get('_orig_no') is not None:
            return step['_orig_no']
        action = step.get('_action') or {}
        return action.get('call_no')

    def _page_for_step(self, step):
        pages = self._context.pages
        index = step.get('page_index') or 0
        return pages[index] if index < len(pages) else pages[-1]

    def _step_by_no(self, no):
        for step in self._steps:
            if step.get('no') == no:
                return step
        return None

    # 清站点数据时连 IndexedDB / Cache Storage 一起清：登录 token 存在哪一层，
    # 不能按站点猜。只清 cookie 是不够的——SPA 把 token 放 localStorage 时，
    # /login 仍会被前端脚本直接送去首页（实测过）。
    _RESET_STORAGE_TYPES = 'all'

    def _replay_reset_origins(self, steps):
        """这次回放会碰到哪些站点：所有 goto 的 origin + 当前开着的页面 + 起始地址。

        按 origin（协议 + 主机 + 端口）收，不按主机收：同一个门户的另一个端口
        是另一套系统，它的 localStorage 得单独清。
        """
        origins = []

        def add(url):
            try:
                parts = urlparse(str(url or ''))
            except Exception:  # noqa: BLE001 - 地址畸形就跳过，不值得因此中断回放
                return
            if parts.scheme not in ('http', 'https') or not parts.netloc:
                return
            origin = '%s://%s' % (parts.scheme, parts.netloc)
            if origin not in origins:
                origins.append(origin)

        for step in steps:
            if step.get('type') == 'goto':
                add(step.get('url'))
        pages = list(getattr(self._context, 'pages', []) or [])
        for page in pages[:8]:
            try:
                add(page.url)
            except Exception:  # noqa: BLE001
                continue
        add(getattr(self, 'base_url', '') or '')
        return origins

    def _reset_site_state(self, steps):
        """把被测站点的登录态清干净。清不掉也照跑，不阻断回放。

        Chromium 后端用 CDP 的 Storage.clearDataForOrigin，一次连 cookie 和各类
        存储都清掉；拿不到 CDP（别的后端 / 版本不认）就退回「清 cookie + 在现有
        页面上清 localStorage」，够用，只是别的 origin 的 IndexedDB 清不到。
        """
        context = getattr(self, '_context', None)
        if context is None:
            return []
        origins = self._replay_reset_origins(steps)
        if not origins:
            return []
        try:
            pages = list(context.pages)
        except Exception:  # noqa: BLE001 - 浏览器正好在关，当没有页面处理
            pages = []
        cleared_all = True
        cdp = None
        for origin in origins:
            try:
                if cdp is None:
                    if not pages:
                        raise RuntimeError('没有可用的页面来建 CDP 会话')
                    cdp = context.new_cdp_session(pages[0])
                cdp.send('Storage.clearDataForOrigin',
                         {'origin': origin, 'storageTypes': self._RESET_STORAGE_TYPES})
            except Exception:  # noqa: BLE001
                logger.warning('清空 %s 的站点数据失败，退回清 cookie', origin, exc_info=True)
                cleared_all = False
                break
        if cdp is not None:
            # 用完就摘：这个会话是临时借来的，留着会在录制全程挂一条 CDP 连接。
            try:
                cdp.detach()
            except Exception:  # noqa: BLE001 - 浏览器正在关时 detach 会失败
                pass
        try:
            context.clear_cookies()
        except Exception:  # noqa: BLE001
            logger.warning('清 cookie 失败', exc_info=True)
            cleared_all = False
        if not cleared_all:
            # 兜底只对「当前就在这个 origin 上的页面」有效，够覆盖最常见的情形。
            for page in pages:
                try:
                    page.evaluate('() => { try { localStorage.clear(); sessionStorage.clear(); } '
                                  'catch (e) { /* 跨源页会抛 */ } }')
                except Exception:  # noqa: BLE001 - 页面正在跳转，跳过
                    pass
        return origins

    def _reset_browser_zoom(self):
        """回放前把录制浏览器的页面缩放恢复默认（100%）。

        调试时用户常用 Ctrl+滚轮 / Ctrl+加减 缩放页面看细节；录制浏览器只有一个，
        点「即时回放」后会带着这个缩放跑，响应式断点和元素尺寸都跟录制时不一样。
        Playwright / CDP 没有浏览器缩放接口，走 Win32 给主窗口发 Ctrl+0。
        """
        if getattr(self, '_headless', True) or not winwindows.available():
            return False
        panel = getattr(self, '_panel_hwnd', 0) or 0
        hwnd = getattr(self, '_main_hwnd', 0) or 0
        if not hwnd or hwnd == panel or not winwindows.is_visible(hwnd):
            hwnd = 0
            try:
                pid = self._browser_pid()
                for item in (winwindows.find_windows(pid) if pid else []):
                    if item != panel:
                        hwnd = item
                        break
            except Exception:
                hwnd = 0
            if hwnd:
                self._main_hwnd = hwnd
        if not hwnd:
            return False
        try:
            ok = winwindows.reset_browser_zoom(hwnd)
        except Exception:
            logger.warning('回放前重置浏览器缩放失败', exc_info=True)
            return False
        if ok:
            # 缩放变化由浏览器异步应用，等一下让布局按 100% 落定再跑第一步。
            time.sleep(0.2)
        return ok

    def _start_replay_now(self, from_no=None, fresh=False, delay_ms=0):
        if self._context is None or not self._context.pages:
            raise RecordingError('浏览器已关闭，没有可以回放的页面')
        if self.status not in ('recording', 'stopped'):
            raise RecordingError('当前状态不能回放')
        # 全程用副本：actions.expand 会就地改 no，直接喂会话里的步骤会把它编号打乱。
        raw = []
        for step in self._steps:
            item = dict(step)
            item['_orig_no'] = step.get('no')
            raw.append(item)
        from app.services.recording import replay as replay_mod
        steps = replay_mod._expand(raw, self._actions)
        if not steps:
            raise RecordingError('还没有可回放的步骤')
        start = 0
        if from_no is not None and not fresh:
            start = None
            for i, step in enumerate(steps):
                if self._replay_origin_no(step) == int(from_no):
                    start = i
                    break
            if start is None:
                # 找不到就从第 1 步跑是最坏的结果：界面说「从第 30 步开始」，
                # 实际跑的是第 1 步，用户会以为改的那一处没生效，白等一轮。
                # 起点可能刚被删除，或者编号在插入/拖动后变了——直接说清楚。
                raise RecordingError('找不到第 %s 步，可能刚被删除或编号变了' % from_no)
        # 调试时可能缩放过录制页面：回放要按默认缩放跑，否则响应式断点和元素尺寸
        # 会跟录制时不一致。失败不影响回放，照常继续。
        self._reset_browser_zoom()
        # 回放期间必须停收步骤：系统自己的点击同样会走 expose_binding，
        # 不停的话就跑一步往列表里插一步。暂停态仍然允许拾取（见 _on_event），
        # 失败后改定位正好用得上。
        self._set_paused(True)
        # 全量回放要「和录制那天一样从零开始」：录制时用的是全新的 context，
        # 登录步骤才真的执行过一次；回放复用的正是这个 context，cookie 和
        # localStorage 一直留着，goto 登录页会被 SSO 直接 302 到首页，
        # 下一步「输入用户名」就报元素找不到——看着像定位坏了，其实是已登录。
        # 从第 N 步续跑（改完定位验一步）不能清：那一步本来就发生在登录之后。
        reset = []
        if start == 0:
            try:
                reset = self._reset_site_state(steps)
            except Exception:  # noqa: BLE001 - 环境准备失败不该让回放起不来
                logger.warning('回放前清站点数据失败，按当前登录态继续', exc_info=True)
        # 回放一开始把面板收起来，把整块宽度还给被测页面。
        # 并排时页面只剩半屏，会掉进响应式断点：表格藏列、虚拟列表只渲染可见行、
        # 同名节点多出来，断言就按「压缩后的页面」判断了（实测第 59 步的
        # strict mode violation 就是这么来的）。跑完或失败再放回来——那时候
        # 用户要看的是失败原因，不是页面。
        self._replay_panel_auto = not bool(getattr(self, '_panel_hidden', False))
        if self._replay_panel_auto:
            try:
                self._set_panel_mode_now(True)
            except Exception:  # noqa: BLE001 - 收不起来也要继续跑，最多还是原来的宽度
                logger.warning('回放开始时收起面板失败', exc_info=True)
                self._replay_panel_auto = False
        try:
            delay_ms = int(delay_ms or 0)
        except (TypeError, ValueError):
            delay_ms = 0
        # 上限兜底：接口层已经拦过，这里防止内部调用传进离谱的停顿把回放拖死。
        delay_ms = max(0, min(5000, delay_ms))
        self._replay = {
            'running': True,
            'status': 'running',
            'steps': steps,
            'index': start,
            'delay_ms': delay_ms,
            'from_no': self._replay_origin_no(steps[start]),
            'total': len(steps),
            'done': 0,
            'current': None,
            'failed_no': None,
            'error': None,
            'fresh': bool(fresh or from_no is None),
            'framework': getattr(self, 'framework', None),
            'workspace': getattr(self, 'workspace', None),
            'run_dir': replay_mod._replay_dir(),
            'vars': {},
            'probe': None,
            'reset': reset,
            'started_at': time.time(),
        }
        # 回给前端的是完整快照，不是 replay 那一小块：前端拿它直接 applySession，
        # 只回 replay 会把整份会话覆盖成「只有回放字段」，列表当场变空。
        return self.snapshot()

    def _stop_replay_now(self):
        st = getattr(self, '_replay', None)
        if st:
            # 不加 running 判断：stop_replay 在外面已经把标志位落下了，
            # 这里再判一次会导致状态永远停在 stopping。
            st.update({'running': False, 'status': 'stopped', 'current': None,
                       'seconds': round(time.time() - st.get('started_at', time.time()), 1)})
            self._replay_restore_timeout()
        return self.snapshot()

    def _replay_should_stop(self):
        """给长循环的停止钩子：滑块、验证码、断言轮询都靠它做到「一秒内收手」。

        这些循环本来就是 while，自己在每圈开头问一句，比在超时上做文章准得多——
        Playwright 的同步调用没法中途取消，但循环是我们自己的。
        """
        st = getattr(self, '_replay', None)
        if st is None or not st.get('running'):
            from app.services.recording.replay import ReplayStopped
            raise ReplayStopped()

    def _replay_arm_timeout(self, page):
        """把这一步的等待上限压到 5s。

        只在回放期间生效：默认的 30s 会让「点停止」等半分钟才有人应答，
        用户以为按钮坏了。
        """
        try:
            page.set_default_timeout(REPLAY_STEP_TIMEOUT)
            page.set_default_navigation_timeout(REPLAY_NAV_TIMEOUT)
        except Exception:  # noqa: BLE001 - 页面可能刚被关掉
            pass

    def _replay_restore_timeout(self):
        if self._context is not None:
            for page in list(self._context.pages):
                try:
                    page.set_default_timeout(DEFAULT_TIMEOUT)
                    page.set_default_navigation_timeout(DEFAULT_TIMEOUT)
                except Exception:  # noqa: BLE001
                    pass
        # 顺带收尾面板：这个方法在通过 / 失败 / 停止三条出口上都会走到，
        # 放这里就不用每个出口各写一遍（少一个出口漏写，面板就永远收着）。
        self._replay_panel_end()

    def _replay_panel_end(self):
        """回放结束把面板放回来。开始前就收着的不动——那是用户自己的选择。"""
        if not getattr(self, '_replay_panel_auto', False):
            return
        self._replay_panel_auto = False
        try:
            self._set_panel_mode_now(False)
        except Exception:  # noqa: BLE001 - 放不回来不该影响回放结论
            logger.warning('回放结束后展开面板失败', exc_info=True)

    def _replay_tick(self):
        st = getattr(self, '_replay', None)
        # 主循环已经用 _replay_running 挡过一道，这里再挡一次：停止命令和 tick
        # 可能在同一轮里交错，少这一句就会在已经失败/停止的状态上再跑一步。
        if not st or not st.get('running'):
            return
        from app.services.recording import replay as replay_mod
        try:
            self._replay_step(st, replay_mod)
        except replay_mod.ReplayStopped:
            # 人不看了，不是这一步错了：不写红标，也不留 failed_no
            st.update({'running': False, 'status': 'stopped', 'current': None,
                       'seconds': round(time.time() - st['started_at'], 1)})
            self._replay_restore_timeout()
            return
        except Exception as exc:  # noqa: BLE001 - 一步失败不能把整次录制带走
            self._replay_fail(st, exc)
            return
        if st['index'] >= len(st['steps']):
            st.update({'running': False, 'status': 'done', 'current': None,
                       'done': st['total'],
                       'seconds': round(time.time() - st['started_at'], 1)})
            self._replay_restore_timeout()
            self._touch()

    def _replay_step(self, st, replay_mod):
        """跑一步。dialog / new_page 需要「下一步提前布控」，逻辑照抄 replay._run。"""
        steps = st['steps']
        i = st['index']
        step = steps[i]
        st['current'] = self._replay_origin_no(step)
        upcoming = steps[i + 1] if i + 1 < len(steps) else None
        page = self._page_for_step(step)
        self._replay_arm_timeout(page)
        probe = st.get('probe')
        if upcoming and upcoming.get('type') == 'dialog' and probe is None:
            probe = replay_mod._arm_dialog(self._page_for_step(upcoming), upcoming,
                                           {'seen': [], 'no': upcoming.get('no')})
            st['probe'] = probe
        if upcoming and upcoming.get('type') == 'new_page':
            with self._context.expect_page() as info:
                _chosen, _poll, hint = replay_mod.run_step_with_timing(
                    step, page, st['framework'],
                    workspace=st['workspace'], run_dir=st['run_dir'],
                    variables=st['vars'], should_stop=self._replay_should_stop,
                    pump=self._serve_ui_commands)
            info.value.wait_for_load_state()
            self._replay_arm_timeout(info.value)
            st['index'] = i + 2
            st['done'] = i + 2
            st['current'] = self._replay_origin_no(upcoming)
            self._replay_mark_ok(step, hint)
            self._replay_clear_error(st)
            self._replay_pace(st, info.value, self._replay_origin_no(upcoming), st['index'])
            return
        _chosen, _poll, hint = replay_mod.run_step_with_timing(
            step, page, st['framework'],
            workspace=st['workspace'], run_dir=st['run_dir'],
            variables=st['vars'], should_stop=self._replay_should_stop,
            pump=self._serve_ui_commands)
        if step.get('type') == 'dialog' and probe and probe.get('no') == step.get('no'):
            if not probe.get('seen'):
                raise RecordingError('这一步应该有弹窗，但实际没有弹出来（上一步可能没点中）')
            replay_mod._disarm_dialog(probe)
            st['probe'] = None
        st['index'] = i + 1
        st['done'] = i + 1
        self._replay_mark_ok(step, hint)
        self._replay_pace(st, page, self._replay_origin_no(step), st['index'])

    def _replay_pace(self, st, page, done_origin, next_index):
        """慢速回放：两个用户可见步骤之间停一下，方便人眼看清楚。

        - 动作调用展开出的子步骤共用同一个原始编号，只在整次调用结束后停一次；
        - 最后一步结束后不停（结论条直接出现，不白等）；
        - 用 yieldpoint.sleep 而不是 time.sleep：每 250ms 检查停止标志并处理面板命令，
          慢速播放时点「停止回放」仍然能马上响应。
        """
        delay = int(st.get('delay_ms') or 0)
        if delay <= 0:
            return
        steps = st.get('steps') or []
        if next_index >= len(steps):
            return
        if self._replay_origin_no(steps[next_index]) == done_origin:
            return
        from app.services.recording import yieldpoint
        yieldpoint.sleep(page, delay, stop=self._replay_should_stop,
                         pump=self._serve_ui_commands)

    def _replay_fail(self, st, exc):
        no = st.get('current')
        message = str(exc)
        # 挂在「调用动作」这一步上的失败，光说第 2 步没意义——真正的现场在动作内部。
        action = self._replay_action_of(st) or {}
        if action.get('name'):
            message = '动作「%s」第 %s/%s 步 · %s' % (
                action.get('name'), action.get('index') or '?', action.get('total') or '?', message)
        # 一句话的 message 对排查不够（「NoneType is not callable」看不出哪一行），
        # 堆栈只进服务端日志，不进界面。
        logger.error('就地回放失败（第 %s 步）：%s', no, message, exc_info=True)
        st.update({'running': False, 'status': 'failed', 'failed_no': no,
                   'error': message, 'current': None,
                   'seconds': round(time.time() - st['started_at'], 1)})
        self._replay_restore_timeout()
        origin = self._step_by_no(no)
        if origin is not None:
            # 失败原因写回步骤：用户切走再回来还看得到，也随草稿一起存。
            # 只记第一次（后续重试失败不动它原来的时间），免得覆盖掉最早那条现场。
            if not origin.get('replay_error'):
                origin['replay_error'] = {
                    'message': message[:400],
                    'at': time.strftime('%Y-%m-%d %H:%M:%S'),
                }
            # 时序类失败（明确被提示条/遮罩挡住）也挂等待提示，界面可一键插入固定等待。
            hint = getattr(exc, 'hint', None)
            origin.pop('replay_hint', None)
            if hint:
                origin['replay_hint'] = hint
            # 锚点不在这里动：失败步只是「刚才跑到哪儿」，不是用户选的续录位置。
            # 以前自动把锚点切到失败步，用户明明选了第 74 步，插一步却落到 75 之后，
            # 界面上还看不出是谁改的。要在这里继续录，点红卡上的「从这里继续录制」。
        self._touch()

    @staticmethod
    def _replay_action_of(st):
        """当前这一步属于哪个动作调用（不在动作里就是 None）。"""
        try:
            step = st['steps'][st['index']]
        except (KeyError, IndexError, TypeError):
            return None
        return step.get('_action')

    def _replay_mark_ok(self, step, hint=None):
        """一步跑通：摘掉旧失败/旧等待提示；这次实测慢或重试过就挂上新提示。"""
        origin = self._step_by_no(self._replay_origin_no(step))
        if origin is None:
            return
        origin.pop('replay_error', None)
        origin.pop('replay_hint', None)
        if hint:
            origin['replay_hint'] = hint

    def _replay_clear_error(self, st):
        """这一步跑通了，把上一轮留在它身上的失败标记摘掉。

        不做这一步的话，用户改完定位、回放绿了，列表里那条红色还挂着，
        看起来像没修好。
        """
        origin = self._step_by_no(st.get('current'))
        if origin is not None:
            origin.pop('replay_error', None)
            origin.pop('replay_hint', None)


    def _pump(self):
        pages = self._context.pages
        if not pages:
            raise RecordingError('没有打开的页面')
        pages[0].wait_for_timeout(PUMP_MS)
        # 帧回调里只入队，ack 在这里统一发：把 CDP 往返挪出事件分发，避免
        # 「回车提交表单」这类紧挨着导航的操作被挤到 goto 后面。
        for cast in list(self._casts.values()):
            cast.flush_acks()

    # 回放的一步可能卡十几秒（等模型、等断言），这期间队列里的命令没人取，
    # 界面上点「收起面板」「停止」就是整整十几秒没反应。
    # 这几个命令只动窗口几何 / 回放标志，不碰页面内容也不碰步骤列表，允许插队。
    FAST_COMMANDS = ('panel_mode', 'panel_width', 'panel_expand', 'panel_restore',
                     'relayout', 'replay_stop')

    def _serve_ui_commands(self):
        """在当前一步的等待里顺手把「改窗口 / 停回放」做掉。

        其余命令（加步骤、拾取、验证、保存……）原样暂存，等这一步结束再按原顺序处理：
        在一段同步操作中间改步骤列表，编号和落点都会错。
        """
        queued = []
        while True:
            try:
                queued.append(self._commands.get_nowait())
            except queue.Empty:
                break
        if not queued:
            return
        keep = []
        for name, kwargs, reply in queued:
            if name not in self.FAST_COMMANDS:
                keep.append((name, kwargs, reply))
                continue
            self._touch()
            try:
                reply.put((True, self._run_fast_command(name, kwargs)))
            except Exception as exc:  # noqa: BLE001 - 出错也要回话，否则请求线程干等 60 秒
                reply.put((False, str(exc)))
        if keep:
            self._deferred.extend(keep)

    def _run_fast_command(self, name, kwargs):
        if name == 'replay_stop':
            return self._stop_replay_now()
        if name == 'panel_mode':
            return self._set_panel_mode_now(bool(kwargs.get('mode')))
        if name == 'panel_width':
            return self._set_panel_width_now(int(kwargs['width']))
        if name == 'panel_expand':
            return self._expand_panel_now()
        if name == 'panel_restore':
            return self._restore_panel_now()
        return {'laid_out': self.layout_windows()}

    def _drain_commands(self):
        while True:
            deferred = getattr(self, '_deferred', None)
            if deferred:
                # 先处理被插队时暂存的：它们比队列里的先到，顺序不能翻。
                name, kwargs, reply = deferred.pop(0)
            else:
                try:
                    name, kwargs, reply = self._commands.get_nowait()
                except queue.Empty:
                    return False
            self._touch()
            try:
                if name == 'stop':
                    if self.status == 'recording':
                        if self._replay_running():
                            # 回放中点「停止」：先把回放收掉，否则它还在驱动页面，
                            # 而 stop 接下来要关浏览器。
                            self._stop_replay_now()
                        # 停止时**不再**复核定位（revalidate=False）。
                        # 旧行为会把每个目标按「停止那一刻的页面」重数一遍并写回：
                        # 弹窗 / 下拉 / 抽屉里的元素此刻天然不在页面上，于是唯一命中的候选
                        # 被写成 0 个、primary 清空、status 从 unique 掉成 ambiguous；
                        # 回放随后一条候选都挑不出来，报「目标没有可用的定位」。
                        # 生成侧本来就不看 status（emit._pick_locator 只按候选 + pick_for 挑），
                        # 所以复核的收益只有一条界面提示，代价却是把好定位改坏。
                        result = self._mark_stopped('stopped', revalidate=False)
                        # 停止 = 结束：浏览器不再保留，生成 / 回放 / 改步骤都不需要它。
                        # 嵌入模式例外：那个浏览器就是用户的操作界面（被测页在 iframe 里），
                        # 关掉等于把人从正在看的页面上踢出去，所以仍然留着。
                        if not self._embed:
                            # 面板窗口先不关：前端正靠它显示「正在关闭录制窗口」的转圈。
                            # 收尾（解析进程约 5s + 关浏览器）走完后，面板由 _shutdown 最后
                            # 收掉，转圈随窗口一起消失；在此之前 snapshot 会回 closing=true，
                            # 关完后回 close_done=true，主窗口据此收弹窗。
                            self._closing = True
                            reply.put((True, dict(result, browser_open=False,
                                                 closing=True, close_done=False)))
                            self._safe_shutdown()
                            return True
                        # 嵌入模式确实还需要它：延迟收解析池，用户可能补一条断言再解析。
                        self._stop_ask_pool(delay=ASK_STOP_DELAY_SECONDS)
                    else:
                        result = self.snapshot()
                elif name == 'close':
                    # 先把结果回给请求线程，再关窗口——面板可能就活在这个浏览器里。
                    # 状态要按「关掉之后」写，不能等 _shutdown 之后再取（那时已经回不了话）。
                    self._capture_storage_state()
                    result = dict(self.snapshot(), browser_open=False)
                    reply.put((True, result))
                    self._safe_shutdown()
                    return True
                elif name == 'cancel':
                    result = self._mark_stopped('cancelled', revalidate=False)
                elif name == 'set_pick':
                    self._set_pick(kwargs['on'])
                    result = {'pick': self._pick}
                elif name == 'set_pause':
                    self._set_paused(kwargs['on'])
                    result = {'paused': self._paused}
                elif name == 'replay_window':
                    result = self._open_replay_window_now(kwargs.get('framework'))
                elif name == 'replay_window_close':
                    result = self._close_replay_window_now()
                elif name == 'replay_start':
                    result = self._start_replay_now(kwargs.get('from_no'), kwargs.get('fresh'),
                                                    kwargs.get('delay_ms'))
                elif name == 'replay_stop':
                    result = self._stop_replay_now()
                elif name == 'relayout':
                    result = {'laid_out': self.layout_windows()}
                elif name == 'panel_mode':
                    result = self._set_panel_mode_now(bool(kwargs.get('mode')))
                elif name == 'panel_width':
                    result = self._set_panel_width_now(int(kwargs['width']))
                elif name == 'panel_expand':
                    result = self._expand_panel_now()
                elif name == 'panel_restore':
                    result = self._restore_panel_now()
                elif name == 'focus_sheet':
                    result = {'focused': self.sheet_windows(bool(kwargs.get('on', True)))}
                elif name == 'goto_doc':
                    result = self._goto_doc_now(kwargs['no'])
                elif name == 'goto_back':
                    result = self._goto_back_now()
                elif name == 'verify':
                    result = self._verify_now(kwargs['intent'])
                elif name == 'describe_table':
                    result = self._describe_table_now(kwargs['target'])
                elif name == 'goto':
                    result = self._add_goto(kwargs['url'], kwargs.get('after_no'))
                elif name == 'reload':
                    result = self._add_reload(kwargs.get('after_no'))
                elif name == 'slider':
                    result = self._add_slider(kwargs.get('config'), kwargs.get('after_no'))
                elif name == 'captcha':
                    result = self._add_captcha(kwargs.get('config'), kwargs.get('after_no'))
                elif name == 'upload':
                    result = self._add_upload(kwargs.get('config'), kwargs.get('after_no'))
                elif name == 'download':
                    result = self._add_download(kwargs.get('config'), kwargs.get('after_no'))
                elif name == 'highlight':
                    result = self._highlight_now(kwargs['no'], kwargs.get('index'),
                                                 kwargs.get('framework') or 'playwright-ts',
                                                 kwargs.get('desc'))
                elif name == 'locate':
                    result = self._locate_now(kwargs['no'], kwargs.get('framework') or 'playwright-ts')
                elif name == 'ai_locator_context':
                    result = self._ai_locator_context_now(kwargs['no'],
                                                          kwargs.get('framework') or 'playwright-ts')
                elif name == 'clear_highlight':
                    result = self._clear_highlight_now()
                elif name == 'set_chosen':
                    result = self._set_chosen_now(kwargs['no'], kwargs['desc'],
                                                 kwargs.get('index'))
                elif name == 'clear_chosen':
                    result = self._clear_chosen_now(kwargs['no'])
                elif name == 'degrade':
                    result = self._degrade_now(kwargs['no'])
                elif name == 'storage_state':
                    result = self._capture_storage_state()
                else:
                    raise RecordingError('未知命令：%s' % name)
                reply.put((True, result))
            except Exception as exc:
                reply.put((False, str(exc)))
            if name == 'cancel':
                self._safe_shutdown()
                return True

    def _mark_stopped(self, status, revalidate):
        """结束记录：不再入库新步骤。

        浏览器由调用方决定去留：用户点「停止」时会在拿到快照后调 `_shutdown`
        （嵌入模式除外），其余路径（闲置超时 / 手关窗口 / 取消）本来就已经关了。

        `revalidate` 目前所有调用方都传 False（停止不再重数定位，见 stop 命令处）。
        参数留着是为了将来做「手动复核」时不改签名。
        """
        self._process_inbox()
        # 先抓登录态，再（如果要求）重校验定位：重校验会跳页面，抓晚了拿到的可能不是录制时那份。
        self._capture_storage_state()
        with self._lock:
            self.status = 'stopping'
            # 没等到 click 的预计数不能再落到下一轮，缓存清掉。
            self._precounts.clear()
        if revalidate:
            self._revalidate_all()
        with self._lock:
            self.status = status
        self._push_hud()
        return self.snapshot()

    def _safe_shutdown(self):
        """`_shutdown` 的兜底包装。

        走到这里时结果已经回过请求方，再抛一次会让 `_drain_commands` 的 except
        对同一个 reply 重复 put —— 队列只有一格，录制线程会永久卡在那里。
        """
        try:
            self._shutdown()
        except Exception:
            pass

    def _shutdown(self):
        """关面板窗口与浏览器；状态保持不变（录到的结果仍然有效）。

        任何一步失败都不能往外抛：调用方（`_drain_commands`）已经把结果回过请求方了，
        再抛一次会走它的 except 分支对同一个 reply 再 put 一次——队列只有一格，会死锁。
        """
        # 先立旗子：关窗期间线程还活着，但已经没有循环取命令了，接口不能傻等。
        self._closed = True
        self._closing = True
        # 录屏先停：浏览器一关，帧就没用了；显式 stop 也让 Chromium 立刻停编码。
        # 截图字节只在内存里，和会话同生命周期——这里清掉就是「录制结束全删」。
        with self._lock:
            casts = list(self._casts.values())
            self._casts.clear()
            self._cast_pages.clear()
        for cast in casts:
            cast.stop()
        with self._lock:
            self._shots.clear()
            self._fill_shots.clear()
        # 解析进程跟着浏览器一起收：浏览器都关了，没人会再插断言。
        try:
            self._stop_ask_pool()
        except Exception:
            pass
        try:
            for page in list(self._context.pages) if self._context is not None else []:
                try:
                    page.evaluate('window.__pwSetPick(false)')
                except Exception:
                    pass
        except Exception:
            pass
        try:
            # 面板窗口是独立 context，先关它再关浏览器。
            if self._panel_context is not None:
                self._panel_context.close()
        except Exception:
            pass
        try:
            # 回放窗口也是独立 context；不关的话它会比录制浏览器活得更久。
            self._close_replay_window_now()
        except Exception:
            pass
        try:
            # 主动关窗时 _on_replay_context_closed 会被 _replay_closing 挡住，
            # 这里补一次停沙箱，否则回放无头浏览器会一直挂着。
            from app.services.recording import debug
            debug.stop_current()
        except Exception:
            pass
        # 无壳面板是独立进程，粘合线程也要收掉，否则钩子会一直挂在已销毁的窗口上。
        try:
            self._stop_glue()
        except Exception:
            pass
        try:
            self._cleanup_panel_app()
        except Exception:
            pass
        self._panel_page = None
        self._panel_context = None
        try:
            if self._browser is not None:
                self._browser.close()
        except Exception:
            pass
        # 无论 close() 成没成，引用都要断掉：snapshot 靠它判断 browser_open，
        # 留着就变成「接口说关了、界面说还开着」。
        self._browser = None
        # 到这一步面板和被测浏览器都已经收完（面板由上面的 cleanup 关掉），
        # 前端轮询看到它就可以把「正在关闭」的弹窗收掉了。
        self._shutdown_done = True

    def _touch(self):
        self._last_activity = time.time()

    def _set_pick(self, on):
        self._pick = on
        for page in list(self._context.pages):
            self._apply_pick(page)
        self._push_hud()

    def _apply_pick(self, page):
        # 嵌入模式下被测页面在 iframe 里，拾取开关要发给每个 frame。
        for frame in page.frames:
            try:
                frame.evaluate('window.__pwSetPick(%s)' % ('true' if self._pick else 'false'))
            except Exception:
                pass

    # ---- 暂停录制 ----

    def _set_paused(self, on):
        self._paused = bool(on)
        self._touch()
        for page in list(self._context.pages):
            self._apply_pause(page)
        self._push_hud()
        message = '已暂停录制' if self._paused else '继续录制'
        for page in list(self._context.pages):
            for frame in page.frames:
                if self._is_app_frame(frame):
                    self._push_badge_frame(frame, 'warn' if self._paused else 'ok', message)
                    break

    def _apply_pause(self, page):
        value = 'true' if self._paused else 'false'
        for frame in page.frames:
            try:
                frame.evaluate('window.__pwSetPaused(%s)' % value)
            except Exception:
                pass

    # ---- 编排面板窗口（独立 context，与被测页面左右并排）----

    def _open_panel(self):
        """额外开一个窗口加载前端录制页。打不开就退回单窗口录制，不影响录制本身。

        优先走 `--app` 无壳窗口：它没有标签栏和地址栏，跟被测窗口贴在一起时看起来
        就是 AutoCase 自己的侧栏，而不是「又开了一个浏览器」。起不来（非 Windows、
        无头、Chromium 路径拿不到）就退回原来的「同浏览器再开一个窗口」。
        """
        if not self._panel_url or self._browser is None:
            return
        # 先把被测窗口定下来：面板一开，同一个进程里就有两个 Chrome 窗口了，
        # 再靠 find_windows(pid)[0] 认主窗口有可能认到面板上（下面认领面板时要
        # 用它做排除基准）。
        self._main_hwnd = self._main_window_hwnd()
        if self._open_panel_app():
            self._layout_panel_with_retry('app')
            return
        try:
            # no_viewport：让页面跟随窗口大小，而不是被固定 viewport 框住。
            # ignore_https_errors：AutoCase 自己被 https + 自签名证书访问时（嵌入模式），
            # 面板窗口同样不能因为证书被拦在外面。
            self._panel_context = self._browser.new_context(no_viewport=True, ignore_https_errors=True)
            page = self._panel_context.new_page()
            page.goto(self._panel_url, wait_until='domcontentloaded', timeout=15000)
            self._panel_page = page
        except Exception as exc:
            logger.warning('面板窗口打不开，退回单窗口录制：%s', exc)
            self._panel_page = None
            try:
                if self._panel_context is not None:
                    self._panel_context.close()
            except Exception:
                pass
            self._panel_context = None
            return
        # 这条兜底路径的窗口和被测页在同一个浏览器进程里，但 CDP 的
        # Browser.getWindowForTarget 对新 context 的页面不保证可用（实测报
        # "No web contents in the target"）。以前异常被 except: pass 吞掉、
        # layout_windows 还返回 True，用户看到的就是「被测窗口缩了一点、面板没出来」。
        # 这里先用 Win32 把窗口认出来，之后走和 --app 同一条原生摆位。
        if self._adopt_panel_window():
            self._layout_panel_with_retry('playwright')
        else:
            logger.warning('面板页已打开，但在浏览器进程里没找到它对应的窗口，改用 CDP 摆位')
            # 认不出窗口就别硬摆（会把别人的窗口挪走）。至少把面板页提到前台，
            # 用户能看到「又开了一个窗口」，而不是以为面板根本没出来。
            try:
                page.bring_to_front()
            except Exception:
                pass
            self._layout_panel_with_retry('cdp')

    def _adopt_panel_window(self, timeout=2.0):
        """给 Playwright 兜底打开的面板页找到它对应的顶层窗口。

        同一个浏览器进程里现在有两个窗口：被测页和面板页。只按标题认面板
        （前端 panel=1 时把 document.title 设成「AutoCase 录制面板」）；
        标题没出来就等，实在等不到时只在「恰好只有一个候选」的情况下才认——
        猜错窗口比不认更糟：会把被测窗口当成面板摆到右边，两扇窗口叠在一起。
        """
        pid = self._browser_pid()
        if not pid:
            return False
        main = self._main_hwnd or self._main_window_hwnd()
        deadline = time.time() + timeout
        while time.time() < deadline:
            wins = [h for h in winwindows.find_windows(pid) if h != main]
            titled = next((h for h in wins if '录制面板' in winwindows.window_title(h)), None)
            if titled:
                self._panel_hwnd = titled
                return True
            time.sleep(0.1)
        wins = [h for h in winwindows.find_windows(pid) if h != main]
        if len(wins) == 1:
            self._panel_hwnd = wins[0]
            return True
        if wins:
            logger.warning('面板窗口认不出来：进程 %s 下有 %d 个候选窗口', pid, len(wins))
        return False

    def _layout_panel_with_retry(self, how, delays=(0.0, 0.4, 1.0)):
        """把面板摆到右边，失败就重试几次。

        窗口刚创建时 Win32 的边框尺寸还没定，第一遍 move_visible 可能算歪；被测
        窗口从最大化还原也要几百毫秒。这些都是几百毫秒内自愈的，不该让用户自己
        去任务栏把面板点出来——那正是「面板有时候不出来」的现场。
        """
        for attempt, delay in enumerate(delays):
            if delay:
                time.sleep(delay)
            try:
                if self.layout_windows():
                    return True
            except Exception:
                logger.warning('面板摆位异常（第 %d 次）', attempt + 1, exc_info=True)
        logger.warning('面板窗口没能并排（%s），只把它提到前面，位置可能不理想', how)
        # 摆位失败时至少别让面板躺在最大化窗口下面。
        try:
            self._raise_pair(self._main_window_hwnd())
        except Exception:
            pass
        return False

    # ---- 调试回放窗口（独立 context，不进录制步骤）----

    def _replay_url(self, framework):
        """回放页地址：从面板 / 嵌入地址取 origin，再拼回放路由。

        没有前端地址（比如脚本直接开录制、没配面板）时返回 None，调用方退回
        「整页跳过去」，至少功能还在，只是会离开录制现场。
        """
        base = (getattr(self, '_panel_url', '') or getattr(self, '_embed_url', '') or '').strip()
        if not base:
            return None
        parts = urlparse(base)
        if not parts.scheme or not parts.netloc:
            return None
        params = {
            'framework': framework or self.framework or '',
            # window=1：回放页据此知道自己是「被管理窗口」，退出走 close 而不是路由跳转。
            'window': '1',
        }
        # 测试 / 工具会绕过 __init__ 造会话，主题按缺省处理（不带参数）。
        theme = getattr(self, '_theme', None)
        if theme:
            params['theme'] = theme
        palette = getattr(self, '_palette', None)
        if palette in ('indigo', 'sage', 'glacier'):
            params['palette'] = palette
        query = urlencode(params)
        return '%s://%s/recording/replay?%s' % (parts.scheme, parts.netloc, query)

    def _open_replay_window_now(self, framework):
        if self._browser is None or self._context is None:
            raise RecordingError('浏览器已关闭，无法打开回放窗口')
        url = self._replay_url(framework)
        if url is None:
            raise RecordingError('没有前端地址，无法打开回放窗口')
        # 已经开着一个就换掉，避免点两次叠出两个回放窗口。
        self._close_replay_window_now()
        context = None
        try:
            context = self._browser.new_context(no_viewport=True, ignore_https_errors=True)
            page = context.new_page()
            # 用户直接点窗口右上角 X 时也要收掉回放沙箱，否则 headless 那边会一直挂着。
            context.on('close', lambda _ctx: self._on_replay_context_closed())
            page.goto(url, wait_until='domcontentloaded', timeout=15000)
        except Exception as exc:
            try:
                if context is not None:
                    context.close()
            except Exception:
                pass
            raise RecordingError('打开回放窗口失败：%s' % exc)
        self._replay_context = context
        self._replay_page = page
        self._place_replay_window(page)
        try:
            page.bring_to_front()
        except Exception:
            pass
        return {'open': True}

    def _place_replay_window(self, page):
        """回放窗口铺满屏幕。

        回放是「左画面右步骤」，窗口小了右侧步骤栏会被压得很窄，等于看不见
        正在跑哪一步。先请求最大化（保留标题栏和关闭按钮，符合桌面上「全屏」的
        直觉）；headless 或窗口管理器拒绝时再退到铺满可用区域。
        """
        if self._maximize(page):
            return
        try:
            size = self._context.pages[0].evaluate(
                '() => ({ w: screen.availWidth, h: screen.availHeight })')
            total_w = int(size.get('w') or 0)
            total_h = int(size.get('h') or 0)
            if total_w <= 0 or total_h <= 0:
                return
            self._set_window_bounds(page, {
                'left': 0, 'top': 0,
                'width': total_w, 'height': total_h,
            })
        except Exception:
            pass

    def _close_replay_window_now(self):
        context, self._replay_context = self._replay_context, None
        self._replay_page = None
        self._replay_closing = True
        try:
            if context is not None:
                context.close()
        except Exception:
            pass
        finally:
            self._replay_closing = False
        # 窗口没了，回放沙箱也没有继续跑的意义（页面里的 stop 请求可能因为
        # 窗口先被销毁而没发出来）。
        try:
            from app.services.recording import debug
            debug.stop_current()
        except Exception:
            pass
        return {'open': False}

    def _on_replay_context_closed(self):
        """窗口被用户关掉（不是我们主动 close）时，顺手把回放沙箱收掉。"""
        if self._replay_closing:
            return
        self._replay_context = None
        self._replay_page = None
        try:
            from app.services.recording import debug
            debug.stop_current()
        except Exception:
            pass

    def _panel_browser(self):
        """给面板窗口挑一个浏览器：优先系统 Edge，没有就退回自带的 Chromium。"""
        for path in _PANEL_BROWSERS:
            if os.path.exists(path):
                return path
        return self._chromium_path

    def _panel_window_position(self):
        """预定位：让面板第一帧就出现在屏幕右侧，返回 (x, y)，单位 DIP。

        后面的 Win32 摆位失败时（窗口还没就绪、被测窗口还在从最大化还原），
        这层兜底能保证面板不会正好落在屏幕中央、被最大化的被测窗口完全盖住——
        那正是用户看到的「面板没出来」。坐标只求「靠右且可见」，不追求精确，
        紧接着的摆位会校准。
        """
        try:
            main = self._main_window_hwnd()
            area = winwindows.work_area(main) if main else None
            if not area:
                return None
            ax, ay, aw, ah = area
            scale = (winwindows.scale(main) if main else 1.0) or 1.0
            # work_area 是物理像素，--window-position 是 DIP。取工作区 55% 处：
            # 即使 Chromium 的边框换算差出几十像素，窗口也仍在屏内、靠右半边。
            x = int(max(0, ax / scale + (aw / scale) * 0.55))
            return x, int(max(0, ay / scale))
        except Exception:
            return None

    def _open_panel_app(self):
        """用 --app 起一个无壳浏览器当面板窗口。成功返回 True。"""
        exe = self._panel_browser()
        if not winwindows.available() or self._headless or not exe:
            return False
        position = self._panel_window_position()
        before = winwindows.all_windows()
        try:
            self._panel_profile = tempfile.mkdtemp(prefix='autocase-panel-')
            proc = subprocess.Popen(
                [exe, '--app=' + self._panel_url,
                 '--user-data-dir=' + self._panel_profile,
                 '--no-first-run', '--no-default-browser-check',
                 # Edge 会拿 Windows 登录的账号弹「同步你的浏览数据」，那是个独立窗口，
                 # 出现在被测页面上面挡一半屏。关掉同步和后台服务自动启动就没这回事了。
                 '--disable-sync', '--no-service-autorun',
                 # 收起后整扇窗口在屏幕右缘外：浏览器会认为它被遮挡/不可见，把渲染
                 # 降到几乎停止，点把手回来时要白等一秒。关掉遮挡检测，出屏也照常渲染。
                 '--disable-features=CalculateNativeWinOcclusion',
                 '--window-size=%d,900' % self._panel_css_width()]
                # 启动参数里就把窗口定到右侧：即使后续 Win32 摆位没成功，
                # 面板也不会正好开在屏幕正中、被最大化页面盖住。
                + (['--window-position=%d,%d' % position] if position else [])
                # 只有 AutoCase 自己跑在 https 上（自签名证书）才需要放行；平时是
                # http://localhost，加了这个参数反而会被挂一条黄色安全警告条。
                + (['--ignore-certificate-errors'] if self._panel_url.startswith('https') else []),
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except Exception:
            self._cleanup_panel_app()
            return False
        hwnd = self._wait_panel_window(proc, before)
        if not hwnd:
            try:
                proc.terminate()
            except Exception:
                pass
            self._panel_proc = None
            self._cleanup_panel_app()
            return False
        self._panel_proc = proc
        _PANEL_PROCS.add(proc)
        self._panel_hwnd = hwnd
        pid = winwindows.pid_of_window(hwnd)
        if pid:
            _PANEL_PIDS.add(pid)
        return True

    def _wait_panel_window(self, proc, before, timeout=12.0):
        """等 --app 的窗口出现。

        先按进程号找（正常情况就是这样）；找不到就退回「启动后新冒出来的那个
        浏览器窗口」——Edge 的启动器把活交给真正的浏览器进程后就自己退了，
        pid 对不上，只看 pid 会误判成启动失败。
        """
        deadline = time.time() + timeout
        exited_at = None
        while time.time() < deadline:
            wins = winwindows.find_windows(proc.pid)
            if wins:
                return wins[0]
            fresh = winwindows.all_windows() - before
            if fresh:
                return sorted(fresh)[0]
            if proc.poll() is not None:
                exited_at = exited_at or time.time()
                # 启动器退出后再给两秒：真正的浏览器进程可能还在起。
                if time.time() - exited_at > 2.5:
                    return 0
            else:
                exited_at = None
            time.sleep(0.2)
        return 0

    def _close_panel_now(self):
        """立刻收掉编排面板窗口，被测浏览器仍然留着。

        停止时用户已经确认结束，面板再停在「已停止」上只是让人干等：关一扇
        `--app` 窗口要先杀一个独立浏览器进程、再删一份临时 profile，而定位复核
        和关浏览器都排在这后面。复核用的是被测页面（`_context`），面板是另一个
        进程 / context，先关不影响结果。

        幂等：`_cleanup_panel_app` 用完即把句柄与进程置空，`_shutdown` 再走一遍
        不会重复杀；兜底形态的面板 context 这里直接关掉并断引用。
        """
        try:
            # 先停粘合线程：它还在按面板窗口句柄定时摆位，窗口没了再摆只会报错。
            self._stop_glue()
        except Exception:
            pass
        try:
            self._cleanup_panel_app()
        except Exception:
            pass
        if self._panel_context is not None:
            try:
                self._panel_context.close()
            except Exception:
                pass
            self._panel_context = None
            self._panel_page = None

    def _cleanup_panel_app(self):
        """收掉 --app 面板窗口和它的临时 profile。

        按**窗口所属进程**杀整棵树，而不是 terminate 那个 Popen：Edge/Chrome 的
        启动器把活交给真正的浏览器进程后自己就退了，terminate 拿的是个空壳，
        窗口会留在桌面上不走（实测残留过 7 个）。
        """
        pid = winwindows.pid_of_window(self._panel_hwnd) if self._panel_hwnd else 0
        if pid and pid != os.getpid():
            _PANEL_PIDS.discard(pid)
            winwindows.kill_tree(pid)
        self._panel_hwnd = 0
        proc = self._panel_proc
        self._panel_proc = None
        if proc is not None:
            _PANEL_PROCS.discard(proc)
            try:
                proc.terminate()
            except Exception:
                pass
        profile = self._panel_profile
        self._panel_profile = None
        if profile:
            try:
                shutil.rmtree(profile, ignore_errors=True)
            except Exception:
                pass

    def layout_windows(self):
        """摆好被测窗口与面板窗口。

        默认并排：两个窗口紧贴成一对，宽度按嵌入模式的 CSS 比例折算（见
        `_panel_physical_width`），页面完整可见、不被面板压住。

        悬浮（`RECORDING_PANEL_FLOAT`）只在显式开启时走；收起时一律走并排的
        把手逻辑——悬浮那边没有恢复入口。
        """
        if self._context is None or self._embed:
            # 嵌入模式只有一个窗口，不需要并排。
            return False
        if getattr(self, '_panel_float', False) and not getattr(self, '_panel_hidden', False):
            if self._layout_float():
                return True
            logger.warning('悬浮面板摆位失败，退回左右并排')
        if self._layout_native():
            return True
        if self._panel_page is None:
            # 无壳面板是**另一个进程**的窗口，下面的 CDP 兜底根本够不着它。
            # 以前这里照样 return True：被测窗口被挪了一下、面板原地不动，
            # 前端却弹「已重新并排」——用户看到的就是「右边空一大块」还提示成功。
            # 宁可如实报失败，让界面说「无法调整窗口位置」。
            return False
        try:
            main = self._context.pages[0]
            size = main.evaluate('() => ({ w: screen.availWidth, h: screen.availHeight })')
            total_w = int(size.get('w') or 0)
            total_h = int(size.get('h') or 0)
            if total_w <= 0 or total_h <= 0:
                return False
            gap = 8
            panel_w = max(360, int(total_w * self._panel_ratio))
            main_w = max(480, total_w - panel_w - gap)
            panel_w = total_w - main_w - gap
            moved_main = self._set_window_bounds(
                main, {'left': 0, 'top': 0, 'width': main_w, 'height': total_h})
            moved_panel = False
            if self._panel_page is not None:
                moved_panel = self._set_window_bounds(
                    self._panel_page,
                    {'left': main_w + gap, 'top': 0, 'width': max(320, panel_w), 'height': total_h})
            # 两扇都摆到位才算成功：以前无条件 True，面板没动也会报「已重新并排」。
            return bool(moved_main and moved_panel)
        except Exception:
            return False

    # ---- 两个窗口贴成一对（Windows 原生）----

    def _browser_pid(self):
        """Playwright 浏览器主进程的 pid。窗口都在它名下。"""
        try:
            cdp = self._browser.new_browser_cdp_session()
            info = cdp.send('SystemInfo.getProcessInfo')
            cdp.detach()
            for item in info.get('processInfo') or []:
                if item.get('type') == 'browser':
                    return int(item.get('id') or 0)
        except Exception:
            pass
        return 0

    def _main_window_hwnd(self):
        """被测页面的窗口句柄。窗口被关掉过就重新找一次。"""
        if self._main_hwnd and winwindows.is_usable(self._main_hwnd):
            return self._main_hwnd
        pid = self._browser_pid()
        wins = winwindows.find_windows(pid) if pid else []
        self._main_hwnd = wins[0] if wins else 0
        return self._main_hwnd

    def _layout_float(self):
        """页面占满整屏，面板作为置顶窄条浮在右侧。

        只在 `RECORDING_PANEL_FLOAT=1` 时走（默认关）。默认并排 `_layout_native`
        已经按嵌入模式的比例分好了，页面完整可见；悬浮看起来像在页面上贴了张卡片，
        页面右缘那一截还被盖住，两边都不舒服。留着它是因为某些超宽屏上有人更喜欢
        页面一点不让——但收起走并排的把手，不在这里隐藏窗口。
        """
        if not winwindows.available() or self._embed or self._headless:
            return False
        panel = getattr(self, '_panel_hwnd', 0)
        if not panel or not winwindows.prepare(panel):
            return False
        main = self._main_window_hwnd()
        if not main or not winwindows.prepare(main):
            return False
        area = winwindows.work_area(main) or winwindows.work_area(panel)
        if not area:
            return False
        ax, ay, aw, ah = area
        # 悬浮时不能粘合：拖页面窗口会把面板一起拖走，而悬浮面板的位置是固定的。
        self._stop_glue()
        if getattr(self, '_panel_hidden', False):
            # 收起交给并排那条路：悬浮模式没有把手，隐藏掉就再也叫不回来了。
            return False
        if not self._place_float_panel(ax, ay, aw, ah):
            return False
        winwindows.move_visible(main, ax, ay, aw, ah)
        self._raise_pair(main)
        return True

    def _place_float_panel(self, ax, ay, aw, ah):
        """把面板摆到工作区右侧，上下留 12px 呼吸。

        宽度按配置的 CSS 宽折成物理像素：配置是 520 CSS，175% 缩放的屏上是 910 物理。
        屏幕很窄（<1260）时退成三分之一屏，至少保证面板能用。
        """
        gap = PANEL_FLOAT_GAP
        if aw >= 1260:
            dpr = winwindows.scale(self._panel_hwnd) or 1.0
            want = int(round(self._panel_css_width() * dpr))
            width = max(360, min(want, aw - 900))
        else:
            width = max(320, aw // 3)
        height = max(420, ah - gap * 2)
        left = ax + aw - width - gap
        top = ay + gap
        if not winwindows.show_window(self._panel_hwnd, True):
            return False
        if not winwindows.move_visible(self._panel_hwnd, left, top, width, height):
            return False
        # 浏览器最大化会盖住面板：不置顶的话用户会以为面板被关了。
        winwindows.set_topmost(self._panel_hwnd, True)
        return True

    def set_panel_mode(self, mode):
        """展开 / 收起面板。

        收起只能**隐藏整个窗口**：Chromium 有最小窗口尺寸（实测请求 240x72 被撑到
        921x211），做不出 200x38 的胶囊。胶囊由页面内的 HUD 承担，它点击后回来调这里。
        """
        mode = (mode or '').strip().lower()
        if mode not in ('expanded', 'hidden'):
            raise RecordingError('不支持的面板状态：%s' % mode)
        self._panel_hidden = mode == 'hidden'
        return self._call('panel_mode', mode=self._panel_hidden)

    def _set_panel_mode_now(self, hidden):
        self._panel_hidden = bool(hidden)
        laid_out = self.layout_windows()
        self._push_hud()
        return {'laid_out': laid_out, 'panel_hidden': self._panel_hidden}

    def set_panel_width(self, width):
        """改面板宽度（CSS 像素），把两个窗口重新摆一次。

        并排模式下「收起行 / 展开行」要跟着改窗口宽度——嵌入模式那边改的是 CSS 宽度，
        这边改的是另一扇窗口，前端动不了，只能回过头来调这里，两边行为才对得上。
        """
        try:
            css = int(width)
        except (TypeError, ValueError):
            raise RecordingError('面板宽度必须是数字：%s' % width)
        if not 320 <= css <= 900:
            raise RecordingError('面板宽度超出范围：%s' % css)
        return self._call('panel_width', width=css)

    def _set_panel_width_now(self, css):
        self._panel_width = int(css)
        laid_out = self.layout_windows()
        self._push_hud()
        return {'laid_out': laid_out, 'panel_width': self._panel_css_width()}

    def expand_for_loc_dialog(self):
        """定位确认弹窗要出现时，把面板窗口临时放大到双栏能放下的宽度。

        弹窗是 append-to-body 到面板窗口的：窗口多宽，弹窗就多宽。600 宽的面板里
        弹窗只有 568，左图 534×184，1600 宽的帧缩成 0.33 倍，字读不出来。
        改前端布局治不了这个——再排也只能把 4px 的字排得整齐一点。
        """
        return self._call('panel_expand')

    def restore_after_loc_dialog(self):
        """弹窗全部选完后把面板放回去：重新并排（或按原状态收回屏幕外）。"""
        return self._call('panel_restore')

    def _expand_panel_now(self):
        if self._embed or self._headless or not winwindows.available():
            return {'expanded': False, 'reason': 'not-native'}
        hwnd = getattr(self, '_panel_hwnd', 0)
        if not hwnd or not winwindows.prepare(hwnd):
            return {'expanded': False, 'reason': 'no-panel'}
        area = winwindows.work_area(hwnd)
        if not area:
            return {'expanded': False, 'reason': 'no-area'}
        ax, ay, aw, ah = area
        dpr = winwindows.scale(hwnd) or 1.0
        margin = int(round(LOC_DIALOG_MARGIN_CSS * dpr))
        width = min(int(round(LOC_DIALOG_CSS * dpr)), aw - margin * 2)
        # 屏太窄就干脆别放：拉不到 980 CSS 的话弹窗还是单列，白跳一下窗口。
        if width < int(round(LOC_DIALOG_MIN_CSS * dpr)):
            return {'expanded': False, 'reason': 'screen-too-small',
                    'css_width': round(width / dpr)}
        height = min(int(round(LOC_DIALOG_HEIGHT_CSS * dpr)), ah - margin * 2)
        # 放大期间必须断开粘合：粘合会把这次 SetWindowPos 当成用户拖动，顺手把
        # 被测窗口也拽走，等还原时页面已经不在原位了。
        self._stop_glue()
        self._panel_expanded = True
        ok = winwindows.move_visible(hwnd, ax + (aw - width) // 2,
                                     ay + (ah - height) // 2, width, height)
        if not ok:
            self._panel_expanded = False
            return {'expanded': False, 'reason': 'move-failed'}
        # 弹窗要能直接被看见、直接点：放大后如果躲在别的窗口后面，用户会以为又没弹。
        winwindows.bring_to_top(hwnd)
        winwindows.activate(hwnd)
        return {'expanded': True, 'css_width': round(width / dpr),
                'css_height': round(height / dpr),
                'screen_css': [round(aw / dpr), round(ah / dpr)]}

    def _restore_panel_now(self):
        if not getattr(self, '_panel_expanded', False):
            return {'restored': False, 'reason': 'not-expanded'}
        self._panel_expanded = False
        # 重新走一遍标准摆位，而不是回放一个记下来的矩形：收起态在屏幕外、悬浮态
        # 有自己的算法、并排态要重开粘合——这些 layout_windows 一次都能处理对。
        ok = self.layout_windows()
        return {'restored': bool(ok), 'panel_width': self._panel_css_width()}

    def _panel_css_width(self):
        """面板按界面尺寸要多宽（CSS 像素）。和嵌入模式那块面板同一个口径。"""
        css = int(getattr(self, '_panel_width', PANEL_MIN_CSS) or PANEL_MIN_CSS)
        return max(PANEL_MIN_CSS, min(css, 900))

    def _panel_physical_width(self, hwnd, aw):
        """面板窗口该多宽（物理像素）。

        按 CSS 宽折：嵌入模式里面板就是 600 CSS 宽，并排时只有折成物理像素才和它看起来
        一样宽（这台机器 175% 缩放，600 CSS 就是 1050 物理，差出将近一倍）。同时留出
        页面最低的 CSS 宽，别把被测系统压成移动版。

        真正的下限由系统定：Chromium 有最小窗口宽（实测请求 400 CSS 宽被撑到 514），
        摆窄了会被强行撑开，所以调用方摆完还得回读一次实际宽度再让位。
        """
        dpr = winwindows.scale(hwnd) or 1.0
        want = int(round(self._panel_css_width() * dpr))
        room = aw - int(round(PAGE_MIN_CSS * dpr))
        return max(360, min(want, max(360, room)))

    def _layout_native(self):
        """按显示器工作区把两个窗口摆成紧贴的一对，然后开粘合。

        宽度按 CSS 像素折算（见 `_panel_physical_width`），和嵌入模式同一套比例，
        所以「两窗口并排」和「iframe 嵌入」看到的面板一样宽。

        收起时面板整扇滑出屏幕右缘，只留 PANEL_PEEK_CSS 宽的一条把手——Chromium 有最小
        窗口宽，缩不出真正的胶囊，把窗口推出屏幕是唯一留得住入口又不遮挡页面的做法。

        贴的是**可见边界**而不是窗口矩形：Win10 每个窗口左右各有约 8px 不可见的
        拉伸边框，按矩形贴死视觉上会漏 16px 的桌面，看着像一条黑缝。
        """
        if not winwindows.available() or self._embed or self._headless:
            return False
        if not getattr(self, '_panel_hwnd', 0):
            logger.debug('面板并排跳过：还没有面板窗口句柄')
            return False
        if not winwindows.prepare(self._panel_hwnd):
            # 面板窗口被用户关掉了：别再按旧句柄摆位，走兜底分支即可。
            logger.debug('面板并排跳过：面板窗口不可用（可能已被关闭）')
            return False
        main = self._main_window_hwnd()
        if not main:
            logger.debug('面板并排跳过：找不到被测窗口句柄')
            return False
        if not winwindows.prepare(main):
            logger.debug('面板并排跳过：被测窗口没能从最大化/最小化还原')
            return False
        area = winwindows.work_area(main) or winwindows.work_area(self._panel_hwnd)
        if not area:
            logger.debug('面板并排跳过：拿不到工作区')
            return False
        ax, ay, aw, ah = area

        if getattr(self, '_panel_hidden', False):
            # 收起：面板整体挪到屏幕右缘外，只露一条把手；页面把这条让出来。
            # 往上多挪一个标题栏的高度，让标题栏整条落到屏幕上边外——不然那一条的
            # 顶端会露半个标题栏（图标加半颗按钮），看着像窗口被裁坏了。
            # 不粘合——拖页面窗口时把手该钉在屏幕边上，不该跟着跑。
            self._stop_glue()
            peek = int(round(PANEL_PEEK_CSS * (winwindows.scale(self._panel_hwnd) or 1.0)))
            peek = max(24, min(peek, max(24, aw // 20)))
            panel_w = self._panel_physical_width(self._panel_hwnd, aw)
            # Chrome 的 --app 窗口把标题栏画在客户区里面，Win32 的「客户区顶」就等于
            # 窗口顶，量不出它的高度，只能按经验值估（100% 缩放下约 33 CSS）。宁可多挪
            # 几个像素把标题栏整条推到屏幕上边外，也别留半截在那儿。
            caption = int(round(PANEL_CAPTION_CSS * (winwindows.scale(self._panel_hwnd) or 1.0)))
            winwindows.move_visible(main, ax, ay, aw - peek, ah)
            winwindows.move_visible(self._panel_hwnd, ax + aw - peek, ay - caption,
                                    panel_w, ah + caption)
            return True

        panel_w = self._panel_physical_width(self._panel_hwnd, aw)
        page_w = max(360, aw - panel_w)
        panel_w = aw - page_w
        # 摆完回头看一眼：刚从最大化还原的窗口，边框尺寸在还原那一刻才变，
        # 第一遍 move_visible 用的还是最大化时的旧边框，能差出几十像素
        # （实测 806 摆成 896，面板右边界直接跑到屏幕外）。给它一拍再看，不对就再摆。
        for attempt in range(3):
            moved = winwindows.move_visible(main, ax, ay, page_w, ah)
            moved = winwindows.move_visible(self._panel_hwnd, ax + page_w, ay, panel_w, ah) and moved
            if not moved:
                return False
            if attempt == 2:
                break
            time.sleep(0.05)
            if self._pair_is_flush(main, ax, page_w, panel_w):
                break
            # 系统把面板撑宽了（Chromium 的最小窗口宽）：按实际宽度把页面让出来，
            # 否则两扇窗口会叠在一起，页面右边被吃掉一截，看着像卡住了。
            pv = winwindows.visible_rect(self._panel_hwnd)
            if pv and panel_w + 2 < pv[2] < aw - 360:
                panel_w = pv[2]
                page_w = max(360, aw - panel_w)
                panel_w = aw - page_w
        self._start_glue(main)
        self._raise_pair(main)
        return True

    def _raise_after_panel(self, delay=1.2):
        """面板窗口加载完成后补一次激活，把焦点还给被测页面。

        不用 sleep：`/start` 不该为了焦点问题多等一秒。Timer 跑在独立线程，
        只是几个 Win32 调用，不碰 Playwright 对象；会话已经关掉时句柄失效，
        `activate` 内部自己吞掉异常。
        """
        if not getattr(self, '_panel_hwnd', 0):
            return None
        main = self._main_window_hwnd()
        if not main:
            return None
        timer = threading.Timer(delay, lambda: self._raise_pair(main))
        timer.daemon = True
        timer.start()
        return timer

    def _raise_pair(self, main):
        """摆完把两扇窗口提到最前。

        `move_visible` 用的是 `SWP_NOZORDER | SWP_NOACTIVATE`——只改坐标，不动层级。
        桌面上只要有全屏窗口，刚启动的录制窗口就整个躺在它下面，用户看不到、以为浏览器
        没打开（实测 WindowFromPoint 三个点全落回编辑器窗口）。只调 SetWindowPos(HWND_TOP)
        也不行，前台窗口会把它抢回去，得 BringWindowToTop + SetForegroundWindow。

        面板只提层级、不抢焦点：焦点留给被测页面，用户启动后马上要在那上面操作。
        """
        panel = getattr(self, '_panel_hwnd', 0)
        shown = winwindows.activate(main)
        # 顺序不能反：先把焦点设给被测页面，再把面板提到它上面（BringWindowToTop 不动
        # 焦点）。反过来面板会被 SetForegroundWindow 连带压到后面，明明摆了却不显示。
        if panel and not getattr(self, '_panel_hidden', False):
            winwindows.bring_to_top(panel)
        return shown

    def _pair_is_flush(self, main, ax, page_w, panel_w, tol=4):
        """两个窗口是不是真的按预期贴住了。

        校验四件事：被测窗口落在工作区左边、宽度是分到的那份、面板的左边就是被测
        窗口的右边、面板宽度也是分到的那份。刚从最大化还原时最容易有哪条不成立。
        """
        mv = winwindows.visible_rect(main)
        pv = winwindows.visible_rect(self._panel_hwnd)
        if not mv or not pv:
            return False
        return (abs(mv[0] - ax) <= tol and abs(mv[2] - page_w) <= tol
                and abs(pv[0] - (mv[0] + mv[2])) <= tol
                and abs(pv[2] - panel_w) <= tol)

    def _start_glue(self, main_hwnd=None):
        """粘合：拖任意一个窗口，另一个按同样的位移跟着走。

        先停旧的再起新的：重新并排时窗口位置变了，旧钩子留着只会互相打架。
        """
        self._stop_glue()
        main = main_hwnd or self._main_window_hwnd()
        if not main or not getattr(self, '_panel_hwnd', 0):
            return False
        glue = winwindows.Glue(main, self._panel_hwnd)
        if glue.start():
            self._glue = glue
            return True
        return False

    def _stop_glue(self):
        glue = getattr(self, '_glue', None)
        if glue is not None:
            try:
                self._glue.stop()
            except Exception:
                pass
            self._glue = None

    def sheet_windows(self, on=True):
        """任务书浮层的窗口形态：铺宽读文档 / 收回并排。

        embed 模式只有一个窗口、也没有独立面板窗口，直接返回 False，
        前端拿到 False 就不做任何事（浮层照样是窗口内的 96vw）。
        """
        if self._context is None or self._embed:
            return False
        # 两种面板窗口（同浏览器的新窗口 / --app 无壳窗口）都算「有面板」，
        # 一个都没有就是单窗口录制，铺宽/收回都无从谈起。
        if self._panel_page is None and not getattr(self, '_panel_hwnd', 0):
            return False
        if not on:
            return self.layout_windows()
        if getattr(self, '_panel_hwnd', 0):
            # 无壳面板：直接把它铺到工作区中间，读完再 layout_windows 摆回去。
            # 铺之前先解开粘合，否则被拖的会拉着被测窗口一起跑。
            self._stop_glue()
            area = winwindows.work_area(self._panel_hwnd)
            if not area:
                return False
            ax, ay, aw, ah = area
            width = max(720, min(aw - 60, 1280))
            height = max(480, ah - 60)
            # 面板可能因为「收起」被藏起来了：读任务书得先把它放出来，否则铺了也看不见。
            winwindows.show_window(self._panel_hwnd, True)
            winwindows.set_topmost(self._panel_hwnd, True)
            return winwindows.move_visible(
                self._panel_hwnd, ax + (aw - width) // 2, ay + (ah - height) // 2, width, height)
        if self._panel_page is None:
            return False

        try:
            size = self._panel_page.evaluate(
                '() => ({ w: screen.availWidth, h: screen.availHeight })')
            total_w = int(size.get('w') or 0)
            total_h = int(size.get('h') or 0)
            if total_w <= 0 or total_h <= 0:
                return False
            # 不铺满：留一圈桌面边缘，用户还能一眼看出这是原来的面板窗口，
            # 也知道关掉之后它会回到右边那条。
            width = max(720, min(total_w - 60, 1280))
            height = max(480, total_h - 60)
            self._set_window_bounds(self._panel_page, {
                'left': max(0, (total_w - width) // 2),
                'top': max(0, (total_h - height) // 2),
                'width': width,
                'height': height,
            })
            return True
        except Exception:
            return False

    @staticmethod
    def _set_window_bounds(page, bounds):
        """用 CDP 摆一个窗口，返回是否真的设上了。

        以前异常一律吞掉、调用方无条件 return True：面板窗口没动，界面照样提示
        「已重新并排」。现在把失败如实返回，让上层去重试或报错。
        """
        try:
            cdp = page.context.new_cdp_session(page)
            info = cdp.send('Browser.getWindowForTarget')
            cdp.send('Browser.setWindowBounds', {
                'windowId': info['windowId'],
                'bounds': dict(bounds, windowState='normal')
            })
            cdp.detach()
            return True
        except Exception as exc:
            logger.warning('CDP 摆位失败：%s', exc)
            return False

    @staticmethod
    def _maximize(page):
        """把窗口最大化，返回是否真的设上了。

        嵌入模式是单窗口，直接最大化，让被测页面拿到整屏宽度；
        回放窗口也走这里（最大化失败时要退到「铺满可用区域」，所以得有返回值）。
        """
        try:
            cdp = page.context.new_cdp_session(page)
            info = cdp.send('Browser.getWindowForTarget')
            cdp.send('Browser.setWindowBounds', {
                'windowId': info['windowId'],
                'bounds': {'windowState': 'maximized'}
            })
            cdp.detach()
            return True
        except Exception:
            return False

    # ---- 被录制页面里的浮层（面板 + 即时徽标）----

    def _schedule_hud(self):
        """把「推浮层」排进录制线程；Flask 线程（增删步骤）也可以安全调用。"""
        if self._context is None:
            return
        try:
            self._inbox.put(self._push_hud)
        except Exception:
            pass

    def _push_hud(self):
        """只在录制线程里执行：把最近几步与整体状态刷到被录制页面。"""
        if self._context is None or not self._hud_panel or self._embed:
            # 嵌入模式没有独立面板可收起，浮层只会盖住被测页面。
            return
        payload = json.dumps(self._hud_payload(), ensure_ascii=False)
        for page in list(self._context.pages):
            try:
                page.evaluate('window.__pwHudUpdate(%s)' % payload)
            except Exception:
                # 页面正在导航或已关闭，下一次推送会补上。
                pass

    def _hud_payload(self):
        with self._lock:
            steps = list(self._steps)
            recent = [self._hud_item(step) for step in steps[-HUD_RECENT_STEPS:]]
            ambiguous = sum(1 for step in steps if (step.get('target') or {}).get('status') == 'ambiguous')
            return {
                'status': self.status,
                'pick': self._pick,
                'total': len(steps),
                'panel_hidden': bool(getattr(self, '_panel_hidden', False)),
                'ambiguous': ambiguous,
                'steps': recent,
            }

    @staticmethod
    def _hud_item(step):
        """给浮层用的精简视图：只带编号、类型、一句标题和主定位。"""
        target = step.get('target') or {}
        primary = target.get('primary') or {}
        alias = (target.get('alias') or '').strip()
        kind = step.get('type')
        if kind in ('goto', 'new_page'):
            title = step.get('url') or ('新标签页' if kind == 'new_page' else '')
        elif kind == 'reload':
            title = '刷新页面'
        elif kind == 'close':
            title = '关闭浏览器'
        elif kind == 'sleep':
            title = '固定等待'
        elif kind == 'press':
            title = ('%s 上按 %s' % (alias, step.get('value') or '')).strip()
        elif kind == 'dialog':
            info = step.get('dialog') or {}
            action = '确定' if (info.get('action') or step.get('value')) == 'accept' else '取消'
            title = '弹窗「%s」→ %s' % ((info.get('message') or '')[:24], action)
        elif kind in ('assert', 'wait'):
            title = alias or (step.get('text') or '')
        elif kind == 'call':
            # 动作调用在页面上什么都没做，浮层只能显示「调用了谁」，不能退回空字符串。
            title = '调用「%s」' % (step.get('label') or '动作')
        else:
            title = alias or (step.get('value') or '')
        return {
            'no': step.get('no'),
            'type': kind,
            'title': str(title)[:60],
            'locator': primary.get('desc') or '',
            'status': target.get('status') or 'none',
        }

    @staticmethod
    def _push_badge_frame(frame, tone, text, hold=None, big=False):
        payload = {'tone': tone, 'text': text}
        # hold / big 只在需要更醒目的场合带：收起面板后这是唯一的「录进去了」反馈，
        # 默认那 1.7 秒 + 11.5px 容易被当成误触忽略掉。
        if hold:
            payload['hold'] = int(hold)
        if big:
            payload['big'] = True
        try:
            frame.evaluate('window.__pwHudBadge(%s)'
                           % json.dumps(payload, ensure_ascii=False))
        except Exception:
            pass

    def _schedule_badge(self, frame, status, kind, alias=None, no=None):
        try:
            self._inbox.put(lambda: self._push_badge(frame, status, kind, alias, no))
        except Exception:
            pass

    def _push_badge(self, frame, status, kind, alias=None, no=None):
        """在某一步被记录后，于操作点弹一个短徽标说明结果。

        面板收起时换成「已录制 · 点击「X」」并停留更久：那时界面上没有任何
        步骤列表，用户只有这一下能确认自己的操作被记下来了。定位不唯一 /
        只是结构定位也必须在这里说清，不然要等展开面板才发现录了一堆脆定位。
        """
        tone = STATUS_TONES.get(status, 'warn')
        label = STATUS_LABELS.get(status) or ''
        name = ('「%s」' % alias[:12]) if alias else ''
        title = STEP_TITLES.get(kind, kind)
        if kind == 'pick':
            self._push_badge_frame(frame, tone, '已拾取%s · %s' % (name or '元素', label))
            return
        if getattr(self, '_panel_hidden', False):
            text = '已录制 · %s%s' % (title, name)
            if status in ('fragile', 'ambiguous', 'stale'):
                text += ' · ' + label
            self._push_badge_frame(frame, tone, text, hold=2600, big=True)
            return
        self._push_badge_frame(frame, tone, '#%s %s%s · %s' % (no, title, name, label))

    def _on_hud_action(self, source, payload):
        # binding 回调：只入队。
        self._inbox.put(lambda: self._handle_hud_action(payload))

    def _handle_hud_action(self, payload):
        action = payload if isinstance(payload, str) else (payload or {}).get('action')
        if action == 'pick-off':
            # 页面里按 Esc 退出拾取。拾取开关存在 Python 这边（工具栏、轮询都读它），
            # 页内 JS 自己关掉的话，面板会一直显示「退出拾取」，点了才同步。
            self._set_pick(False)
            return
        if action == 'pause-toggle':
            # 页面里按 Ctrl+`。键盘事件会发给每个 frame，一次按键这里会收到 N 条，
            # 250ms 内只认第一条——不去重的话两个 frame 就互相抵消，按一下等于没按。
            if getattr(self, 'status', None) != 'recording':
                return
            now = time.monotonic()
            if now - getattr(self, '_pause_toggle_at', 0) < 0.25:
                return
            self._pause_toggle_at = now
            self._set_paused(not self.paused)
            return
        if action == 'expand-panel':
            # 面板收起来之后，页面里那颗胶囊是唯一还能点到的入口。
            self._set_panel_mode_now(False)
            return
        if action != 'undo':
            return
        with self._lock:
            if not self._steps:
                return
            idx = len(self._steps) - 1
            drop = {idx}
            # 「点击 → 标签页切换」和「点击 → 弹窗」都是绑定的：单独删掉后一半会留下一个
            # 无处安放的 dialog 步骤，撤销时一起删，保持结构合法。
            if self._steps[idx]['type'] in ('new_page', 'dialog') and idx > 0:
                drop.add(idx - 1)
            self._steps = [step for i, step in enumerate(self._steps) if i not in drop]
            self._renumber()
        self._touch()
        self._push_hud()
        if self._context is not None:
            for page in list(self._context.pages):
                self._push_badge_frame(page.main_frame, 'warn', '已撤销上一步')

    def _is_app_frame(self, frame):
        """哪个 frame 算「被测页面」：普通模式是顶层页面；嵌入模式按 origin 判断——
        外壳页（AutoCase 自己）不算，iframe 里的应用、以及它 target=_blank 打开的新标签页都算。"""
        try:
            if self._embed:
                return frame.url.startswith(self._app_origin)
            return frame.parent_frame is None
        except Exception:
            return False

    def _wait_app_frame(self, page, timeout=25):
        """嵌入模式启动时等 iframe 里的被测系统就绪，避免第一屏操作还没加载完。

        返回 'loaded' / 'error' / 'timeout'：
        'error' 表示这个 iframe 已经变成浏览器错误页（证书、DNS、端口），等下去没有意义，
        调用方应当直接失败并报出原因，而不是让用户对着错误页点录制。
        """
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if self._error_frames(page):
                return 'error'
            for frame in page.frames:
                if frame is page.main_frame or not self._is_app_frame(frame):
                    continue
                try:
                    frame.wait_for_load_state('domcontentloaded', timeout=2000)
                except Exception:
                    continue
                # 错误页自己也会触发 domcontentloaded：等到了不等于加载对了。
                # 不加这一句，点不动的那张「拒绝连接」错误页会被判成「已就绪」，
                # 用户还能在上面点出两条假步骤来。
                if self._frame_failed(frame):
                    return 'error'
                return 'loaded'
            try:
                page.wait_for_timeout(200)
            except Exception:
                return 'timeout'
        return 'timeout'

    def _error_frames(self, page):
        """被浏览器换成错误页的 iframe。

        这类 frame 的 url 是 chrome-error://chromewebdata/，`_is_app_frame` 不认它，
        于是等待会一路空转到超时，最后「录制已开始」却只有一张错误页。
        """
        found = []
        for frame in page.frames:
            if frame is page.main_frame:
                continue
            if self._frame_failed(frame):
                found.append(frame.url)
        return found

    def _frame_failed(self, frame):
        """这个 frame 是不是被浏览器换成了错误页。

        证书不受信任、端口不通、被 X-Frame-Options 拒绝嵌入，最终都是这个 URL。
        """
        try:
            return frame.url.startswith('chrome-error://')
        except Exception:
            return False

    # ---- 接口旁听 ----

    def _on_api_response(self, response):
        """把页面自己发出的一个 xhr / fetch 记成一张卡，给面板的请求池用。

        只在 response 上挂：response.request 同时带着方法、地址、请求体和响应
        状态，一个事件就能凑齐一张卡。失败的请求（连接断开、超时）没有 response
        可拿，这里就不记——接口步骤要复现的是「能打通的那次」。

        跑在录制线程的事件回调里，不能做重活：声明体积超过 512KB 或不是文本类型
        就直接跳过。拖慢了的话，用户点一下要等半秒才知道录上了，比没这个功能更难受。
        读一次全文，切出两份：列表用的 2KB 摘要，和详情弹窗用的 256KB。
        """
        try:
            request = response.request
            if request.resource_type not in ('xhr', 'fetch'):
                return
            url = request.url or ''
            if not url.lower().startswith(('http://', 'https://')):
                return
            headers = response.headers or {}
            ctype = str(headers.get('content-type') or '')
            try:
                size = int(headers.get('content-length') or 0)
            except (TypeError, ValueError):
                size = 0
            text = ''
            if size <= API_BODY_SKIP_BYTES and any(t in ctype.lower() for t in API_TEXT_TYPES):
                try:
                    text = response.text() or ''
                except Exception:      # noqa: BLE001 - 响应体已释放 / 页面正在关
                    text = ''
            sent = request.post_data or ''
            keep = {}
            for name, value in (request.headers or {}).items():
                if name.lower() in API_SKIP_HEADERS:
                    continue
                keep[name] = str(value)[:1000]
            self._remember_api({
                'method': (request.method or 'GET').upper(),
                'url': url,
                'status': int(response.status),
                'headers': keep,
                'body': sent[:API_BODY_MAX],
                'content_type': ctype[:120],
                'preview': text[:API_BODY_MAX],
                'response_body': text[:API_VIEW_MAX],
                'response_truncated': len(text) > API_VIEW_MAX,
                'ts': time.time(),
            })
        except Exception:              # noqa: BLE001 - 旁听失败不能影响录制
            return

    def _remember_api(self, item):
        """同一方法 + 地址 + 请求体只留最新一条，并把它提到最前面。

        页面上的查询会反复发同一个请求（翻页、轮询、重渲染），不去重的话
        50 条上限几秒就被同一张卡占满，用户根本翻不到想插的那一个。

        每条带一个自增 id：前端拿 id 回拉完整响应，比用列表下标稳——池子随时会插新条目。
        """
        key = (item['method'], item['url'], item['body'])
        with self._api_lock:
            self._api_seq += 1
            item = dict(item, id=self._api_seq)
            self._api_log = [x for x in self._api_log
                             if (x['method'], x['url'], x['body']) != key]
            self._api_log.insert(0, item)
            del self._api_log[API_LOG_MAX:]

    def api_log(self):
        """给面板的请求池。拷一份出去，读的人不该看见后续插入。

        不带 response_body：50 条 × 256KB 一起塞给列表没有必要，详情走 api_item()，
        点开哪条拉哪条。
        """
        with self._api_lock:
            rows = []
            for item in self._api_log:
                row = {k: v for k, v in item.items() if k != 'response_body'}
                row['headers'] = dict(item.get('headers') or {})
                rows.append(row)
            return rows

    def api_item(self, item_id):
        """按 id 取一条，带完整响应体。找不到返回 None。"""
        with self._api_lock:
            for item in self._api_log:
                if item.get('id') == item_id:
                    return dict(item, headers=dict(item.get('headers') or {}))
        return None

    # ---- 页面与事件 ----

    def _on_new_page(self, page):
        self._inbox.put(lambda: self._handle_new_page(page))
    def _handle_new_page(self, page):
        # 停止后浏览器还开着，用户可能又开新标签页；那时不该再往列表里加步骤。
        if self._opened and id(page) not in self._wired and self.status == 'recording':
            with self._lock:
                index = self._page_index(page)
                last = self._tail_step()
                if last and last.get('type') == 'new_page' and not last.get('url'):
                    # 一次「打开新标签页」会来两次 page 事件（弹出的空页与真正要用的那页
                    # 都还停在 about:blank）。上一条还在等 URL，就并进去，只更新页序号，
                    # 否则列表里会出现两条一模一样的「切换到新打开的标签页」。
                    last['page_index'] = index
                else:
                    self._append_recorded(ir.make_step('new_page', no=0, page_index=index))
                self._renumber()
        self._wire(page)
        # 绑定前页面可能已经跳转完成，framenavigated 不会再触发，这里补上当前 url。
        url = page.url
        if not url.startswith('about:'):
            with self._lock:
                last = self._tail_step()
                if last and last['type'] == 'new_page' and last.get('url') is None:
                    last['url'] = url
                    self._last_url[id(page.main_frame)] = url
                    # 这个 frame 的第一次导航就是它自己打开的那次，已经由 new_page 表示。
                    # 显式记一笔，避免「新 document + 地址没变」被下面的兜底逻辑当成刷新。
                    self._skip_nav.add(id(page.main_frame))
        # 新标签页的文档是新的，浮层需要按当前步骤重画一次。
        self._schedule_hud()

    def _wire(self, page):
        if id(page) in self._wired:
            return
        self._wired.add(id(page))
        try:
            page.expose_binding('__pwEmit', self._on_event)
        except Exception:
            pass
        try:
            # 浮层上的「撤销上一步」走独立 binding，和录制事件分开。
            page.expose_binding('__pwHudAction', self._on_hud_action)
        except Exception:
            pass
        page.on('framenavigated', lambda frame, pg=page: self._on_navigated(pg, frame))
        # 弹窗是浏览器自己的对话框，注入的 recorder.js 拿不到，只能在 Playwright 这层接。
        page.on('dialog', lambda dialog, pg=page: self._on_dialog(pg, dialog))
        page.on('close', lambda pg=page: self._drop_cast(pg))
        if self._pick:
            self._apply_pick(page)
        if self._paused:
            self._apply_pause(page)
        # 开录屏必须早于第一次 goto：用户可能在页面刚打开时就点，那时也得有帧。
        self._start_cast(page)
        self._push_hud()

    def _start_cast(self, page):
        """给一个页面开录屏。失败只是没有「点击前那一帧」，不能影响录制本身。"""
        with self._lock:
            if id(page) in self._casts:
                return
        try:
            cdp = page.context.new_cdp_session(page)
            cast = _PageCast(cdp)
            cdp.on('Page.screencastFrame', cast.on_frame)
            cast.start()
        except Exception:
            logger.debug('录屏启动失败：%s', page.url, exc_info=True)
            return
        with self._lock:
            self._casts[id(page)] = cast
            self._cast_pages[id(page)] = page

    def _drop_cast(self, page):
        with self._lock:
            cast = self._casts.pop(id(page), None)
            self._cast_pages.pop(id(page), None)
        if cast is not None:
            cast.stop()

    def _on_navigated(self, page, frame):
        self._inbox.put(lambda: self._handle_navigated(page, frame))

    def _on_dialog(self, page, dialog):
        """接住 alert / confirm / prompt。

        必须在这个回调里就把弹窗处理掉：Playwright 一旦有 dialog 监听，就不再自动接管，
        不 accept / dismiss 的话页面会一直挂着，用户看到的是「点了按钮就卡死」。
        默认自动接受（用户录制时本来就是在点「确定」），录制结果里再记一步 dialog。

        代价是用户没法在录制时点「取消」：Playwright 不把弹窗交给浏览器 UI，我们也就
        无从得知用户点了哪个。录到的动作固定是 accept，需要取消时在步骤上改。
        """
        info = {'kind': None, 'message': None, 'action': 'accept'}
        try:
            info['kind'] = dialog.type
            info['message'] = (dialog.message or '')[:200]
        except Exception:
            pass
        try:
            dialog.accept()
        except Exception:
            # 已经关掉了或者被别处处理了：不影响录制，只是这一步标成 failed。
            info['action'] = 'failed'
        self._inbox.put(lambda: self._handle_dialog(page, info))

    def _handle_dialog(self, page, info):
        # 停止/暂停期间弹的框不该变成步骤，但上面已经 accept 了，页面不会卡。
        if self.status != 'recording' or self._paused:
            return
        # beforeunload 是「确定离开此页」的浏览器确认框，不是用户主动的交互。
        # 记成步骤会让回放多一次确认，而且它出现与否跟时序有关，比步骤本身还脆。
        if info.get('kind') == 'beforeunload':
            return
        self._touch()
        action = info.get('action') or 'accept'
        with self._lock:
            step = ir.make_step('dialog', no=0, value=action,
                                page_index=self._page_index(page),
                                dialog={'kind': info.get('kind'),
                                        'message': info.get('message'),
                                        'action': action})
            self._append_recorded(step)
            self._renumber()
        self._schedule_hud()

    def _handle_navigated(self, page, frame):
        # 拾取模式是跨页面的：新 document 里 recorder.js 会重新注入，开关得重发一遍。
        # 不重发的话，Alt+点开下一页之后高亮框和十字准星都没了，人还以为拾取自己退了。
        if self.pick:
            try:
                frame.evaluate('window.__pwSetPick(true)')
            except Exception:
                # 新文档还没就绪：recorder.js 的 ensurePickLayer 会自己重试。
                pass
        # 嵌入模式下被测页面是外壳里的 iframe，也要按「页面跳转」记录。
        if not self._is_app_frame(frame):
            return
        url = frame.url
        if not url or url.startswith('about:'):
            return
        info = self._nav_info(frame, self._doc_stamp.get(id(frame)))
        nav_type = info.get('type') if info else None
        stamp = info.get('origin') if info else None
        key = id(frame)
        # 录制器自己发起的「回去看」：这次页面变化不能记成用户跳转了一步，
        # 但身份要更新掉，否则后面所有 same_url / stamp 判断都错位。
        if time.monotonic() < getattr(self, '_nav_mute_until', 0):
            self._last_url[key] = url
            if stamp is not None:
                self._doc_stamp[key] = stamp
            return
        # 新标签页打开时的第一次导航已由 new_page 表示，这里只登记身份。
        if key in self._skip_nav:
            self._skip_nav.discard(key)
            self._last_url[key] = url
            if stamp is not None:
                self._doc_stamp[key] = stamp
            return
        same_url = self._last_url.get(key) == url
        # 同一个 document 的又一次上报：SPA 启动时的 pushState / hash 变化都会各自触发
        # 一次 framenavigated，但它们并不产生新的 navigation entry。真正的导航一定是
        # 新 document，所以 timeOrigin 会变。靠它把「一次导航多条上报」压成一条。
        if stamp is not None and self._doc_stamp.get(key) == stamp:
            self._last_url[key] = url
            return
        if stamp is not None:
            self._doc_stamp[key] = stamp
        self._last_url[key] = url
        # 停止 / 暂停期间浏览器还开着，用户照样会点，但这些动作不该入库。
        if self.status != 'recording' or self._paused:
            return
        # 续录：浏览器打开的就是存档第一步那个地址，这次导航已经记过了。
        # 不吞掉的话，步骤列表开头会出现两条一样的「打开页面」。
        insert_head = False
        if getattr(self, '_restored', False):
            self._restored = False
            if self._steps and self._steps[0].get('type') == 'goto':
                self._schedule_hud()
                return
            # 存档的第一步不是「打开页面」（从中间开始录 / 老存档）：
            # 补的这条要插到最前面，追加到末尾会变成「先点后开页」。
            insert_head = True
        with self._lock:
            # 手动插入的「打开页面」会真的跳一次，这一跳是我们自己发起的：
            # 不在这里吞掉，列表里就会多出一条一模一样的「打开页面」。
            manual = getattr(self, '_manual_nav_url', '')
            if manual:
                self._manual_nav_url = ''
                if url == manual:
                    self._schedule_hud()
                    return
            prev = self._tail_step()
            # 新标签页的第一次跳转只补全 url，不单独记一步。
            if prev and prev['type'] == 'new_page' and prev.get('url') is None:
                prev['url'] = url
                self._schedule_hud()
                return
            # 刷新不自动记：用户按 F5 只影响浏览器里的当前状态，步骤由工具栏的
            # 「刷新页面」显式添加（那一步同时保证刷新后的页面与后续步骤对得上）。
            # 这里一并吞掉「按钮自己刷出来的那次」，避免它退化成一条 goto。
            if nav_type == 'reload':
                return
            if nav_type == 'back_forward':
                # Playwright 不告诉你方向；goto 在脚本语义上已经够了（测试不关心历史栈）。
                step_type = 'goto'
            elif same_url:
                # 地址没变却换了 document：刷新（已由按钮负责）或地址栏重输同一地址。
                # 两者都不该自动变成「打开页面」。
                return
            elif self._clicked_recently(frame):
                # 点击引起的跳转不单独记 goto：脚本里点完自然会跳。但「会跳到哪」要记在
                # 点击那一步上——生成时据此写「点完等跳转落地」，站点一慢也不至于下一步扑空。
                self._mark_click_nav(url)
                return
            else:
                step_type = 'goto'
            step = ir.make_step(step_type, no=0, url=url,
                                page_index=self._page_index(page))
            # 只有「存档续录补第一步」才插到最前面；就地续录时锚点就是落点。
            if insert_head and self.insert_after is None:
                self._steps.insert(0, step)
            else:
                self._append_recorded(step)
            self._renumber()
        # 导航后文档是新的，浮层得按当前步骤重画一次。
        self._schedule_hud()

    def _nav_info(self, frame, prev_stamp=None):
        """这次导航的起因：navigate / reload / back_forward，外加当前 document 的 timeOrigin。

        读 performance 是唯一可靠的办法——URL 变没变区分不了「谁发起的导航」，
        而刷新恰恰就是「地址没变的导航」。

        刚提交导航的那一瞬，evaluate 有可能还落在旧 document 上（读到的是上一次的
        timeOrigin）。那就等一小会儿再读一次：新 document 的身份一定不同。
        """
        info = self._read_nav_info(frame)
        if prev_stamp is None or info is None or info.get('origin') != prev_stamp:
            return info
        try:
            frame.wait_for_timeout(80)
        except Exception:
            return info
        retry = self._read_nav_info(frame)
        return retry or info

    def _read_nav_info(self, frame):
        try:
            value = frame.evaluate(NAV_INFO_JS)
        except Exception:
            return None
        return value if isinstance(value, dict) else None

    def _clicked_recently(self, frame):
        """这一步导航是不是刚发生的点击引起的。一次性窗口，不再用「上一步是不是 click」判。"""
        now = time.time()
        key = id(frame)
        at = self._pending_click.get(key)
        if at is None:
            return False
        if now - at > NAV_FROM_CLICK_SECONDS:
            self._pending_click.pop(key, None)
            return False
        return True

    def _mark_click_nav(self, url):
        """把这次跳转的落点记到触发它的点击步骤上（nav_to）。

        只往回看三步：点击之后一般紧跟 new_page，再往前就跨过了别的操作，那不是这次跳转
        的原因。SPA 连着几次 framenavigated 时以最后一个落点为准（一般就是重定向后的终址）。
        """
        for step in reversed(self._steps[-3:]):
            if step['type'] == 'click':
                step['nav_to'] = url
                return

    def _page_index(self, page):
        try:
            return self._context.pages.index(page)
        except ValueError:
            return 0

    def _doc_identity(self, frame):
        """录制这一刻元素所在的页面/document。

        stop 时要用它判断「这个 target 还在不在当前页面上」：登录页的步骤在登录成功
        之后就不该拿聊天页重算，否则 count 全变 0，会被误报成「不唯一 / 找不到」。
        URL 是「页面是否翻走」的主判据；timeOrigin 只在旧数据没有 URL 时兜底。
        """
        try:
            url = frame.url
        except Exception:
            url = None
        stamp = self._doc_stamp.get(id(frame))
        title = None
        if stamp is None:
            try:
                info = frame.evaluate(NAV_INFO_JS)
                stamp = info.get('origin') if isinstance(info, dict) else None
                # 顺手把标题读回来：这条兜底路径只在旧版注入脚本（没发 _doc_url）时走，
                # 读得到就带上，读不到前端退回用路由末段显示。
                title = info.get('title') if isinstance(info, dict) else None
            except Exception:
                stamp = None
            if stamp is not None:
                self._doc_stamp[id(frame)] = stamp
        return {'url': url, 'title': title, 'stamp': stamp}

    def _same_page(self, doc, frame):
        """target 录制时的页面是否还是这个 frame 当前的那一个。

        只看 URL：停止时地址变了（/login → /global），就不该拿当前 DOM 去数旧元素。
        不能只靠 timeOrigin——SPA 的 pushState 换了页面内容，timeOrigin 却还是同一个。
        URL 相同（刷新 / 重新进入同一地址）才重算；旧数据没有 URL 时退回 timeOrigin。

        代价是 query / hash 变化也会被当成「翻页」，跳过复核。这是有意的保守选择：
        保留录制时的定位不会误报，拿新页面重算却会把好好的步骤洗成「不唯一」。
        """
        if not doc:
            return True
        try:
            url = frame.url
        except Exception:
            return False
        recorded = doc.get('url')
        if recorded:
            return url == recorded
        stamp = self._doc_stamp.get(id(frame))
        return doc.get('stamp') is not None and stamp is not None and doc['stamp'] == stamp

    def _count(self, frame, specs, mark=None, keep_mark=False, snap=None):
        """逐条在页面上数匹配数；mark 存在时顺带算出「用户点的是第几个匹配」。

        Playwright 的语义选择器（get_by_role 等）内部怎么排序我们拿不到，
        所以录制那一刻由 recorder.js 给目标元素打一个临时属性，再在页面里 findIndex，
        这样不唯一的步骤也能生成 .nth(i)，指向用户真正操作的那个元素。

        光知道「第几个」还不够：count 数到 1 也可能是数错了人。所以每条候选同时记下
        命中元素与目标的关系（self / ancestor / descendant / other / gone），
        count == 1 的候选也要过一遍——这是「唯一定位」唯一一次被证伪的机会。

        snap 传进来时，还会尝试给「行内元素 + 自身定位不唯一」的目标挂一个行锚点
        （getByRole('row').filter({hasText}) 再往下找），比 .nth(i) 耐得住列表增删。

        keep_mark=True 用于 pointerdown 的预计数：标记要留到 click 那一下，
        否则 click 的 snap 会换个新 mark，缓存就对不上了。
        """
        out = []
        for spec in specs:
            index = None
            relation = None
            try:
                locator = build_locator(frame, spec)
                n = locator.count()
                if mark and n == 1:
                    # 唯一候选走便宜的一步：直接读那一个元素身上的标记。
                    # 命中目标时一次往返就够，跟改造前一样快。
                    # 注意这里不写 index：index 的语义是「多个匹配里排第几」，
                    # count == 1 时它毫无意义，写个 0 会让前端把整条定位渲染成 .nth(0)。
                    if locator.get_attribute(TARGET_MARK_ATTR) == mark:
                        relation = 'self'
                    else:
                        _, relation = self._relation(locator, mark)
                elif mark and n > 1:
                    index, relation = self._relation(locator, mark)
            except Exception:
                n = -1
            item = {'kind': spec['kind'], 'desc': spec['desc'], 'count': n, 'spec': spec}
            # volatile 必须从 spec 搬过来：它是在 build_specs 里根据「文本里有没有数字」
            # 算出来的，而候选这一层的排序读的是 item。漏搬的后果不是报错，是排序静默失效——
            # 界面上明明有一条不含数字的候选，选出来的却还是那条会跟着数据变的。
            if spec.get('volatile'):
                item['volatile'] = True
            # vendor 同理：组件库的 class 名字（v-field__input）要能被排序和界面看见。
            if spec.get('vendor'):
                item['vendor'] = True
            if index is not None:
                item['index'] = index
            if relation:
                item['relation'] = relation
            out.append(item)
        if mark and snap:
            out.extend(self._row_anchors(frame, snap, out, mark))
        if mark and not keep_mark:
            self._clear_marks(frame)
        return out

    def _row_anchors(self, frame, snap, counted, mark):
        """给「行内元素 + 自身定位不唯一」的目标挂行锚点，两个框架各一条。

        行键不是猜的：拿这一行每个单元格的文本挨个试，要求它能让这一行在全页唯一命中、
        而且这一行真的包住目标元素。试不出来就不加——宁可退回 .nth(i)，也不要锚错行。

        只在语义候选 count > 1 时才做：目标自己就有唯一定位时，再套一层行作用域
        只会让脚本更长、依赖更多。两个框架各判各的——RF 快照能投影出 testid、Playwright
        未必有同名属性，一边唯一不代表另一边唯一。

        返回列表（可能 0~2 条）：Playwright 那条是链式 spec，RF 那条是一条自足的 xpath。
        """
        scope = snap.get('row_scope') or {}
        role = scope.get('role')
        texts = [t for t in (scope.get('texts') or []) if t]
        if not role or not texts:
            return []
        pw_inner = narrowest([c for c in counted
                              if c['kind'] in PW_SEMANTIC_KINDS and (c.get('count') or 0) > 1])
        rf_inner = narrowest([c for c in counted
                              if c['kind'] in RF_SEMANTIC_KINDS and (c.get('count') or 0) > 1])
        out = []
        for text in texts[:6]:
            if pw_inner is not None:
                spec = row_scoped_spec(role, text, pw_inner['spec'])
                if spec is not None and self._anchor_ok(frame, spec, mark):
                    out.append({'kind': 'row_scoped', 'desc': spec['desc'], 'count': 1,
                                'relation': 'self', 'spec': spec})
                    pw_inner = None
            if rf_inner is not None:
                for spec in rf_row_scoped_specs(scope, text, rf_inner):
                    if self._anchor_ok(frame, spec, mark):
                        out.append({'kind': 'rf_row_scoped', 'desc': spec['desc'], 'count': 1,
                                    'relation': 'self', 'spec': spec})
                        rf_inner = None
                        break
            if pw_inner is None and rf_inner is None:
                break
        return out

    def _anchor_ok(self, frame, spec, mark):
        """这条行锚点是不是真的框住了目标：全页唯一命中 + 命中的就是目标本身。"""
        try:
            locator = build_locator(frame, spec)
            if locator.count() != 1:
                return False
            found = locator.evaluate_all(FIND_INDEX_JS, mark)
        except Exception:
            # 行里有奇怪字符、或页面正在变：这条键不能用，试下一个。
            return False
        return isinstance(found, dict) and found.get('relation') == 'self'

    def _relation(self, locator, mark):
        """目标在匹配集合里的位置，以及它与命中元素的关系。算不出来返回 (None, None)。"""
        try:
            found = locator.evaluate_all(FIND_INDEX_JS, mark)
        except Exception:
            # frame 已销毁 / 元素被这次点击带走：没有关系信息，交给上层按「未验证」放行。
            return None, None
        if not isinstance(found, dict):
            return None, None
        index = found.get('index')
        if not isinstance(index, int) or isinstance(index, bool):
            index = None
        relation = found.get('relation')
        if not isinstance(relation, str):
            relation = None
        return index, relation

    def _clear_marks(self, frame):
        """摘掉本页所有临时标记。只在正常事件计数完 / 预计数被取走时调用。"""
        try:
            frame.evaluate(CLEAR_MARK_JS)
        except Exception:
            pass

    def _mark_alive(self, frame, mark):
        """按下时打了标记的元素现在还在不在：被这次点击带走的，界面就不该再弹确认框。"""
        try:
            return frame.locator('css=[%s="%s"]' % (TARGET_MARK_ATTR, mark)).count() > 0
        except Exception:
            # 页面正在导航 / frame 已销毁：当作不在了，宁可少弹一次。
            return False

    def _handle_precount(self, frame, snap, page=None):
        """pointerdown 时先数一遍候选，按 mark 缓存，等 click 来取。

        下拉项、选中态、菜单按钮这类元素会被点击自己从 DOM 上带走：等 click 回来再数，
        所有候选都是 0，只能标成「未核实」，而这恰恰是录制里很常见的一类点击。
        按下这一刻元素还在，数出来的才是用户点的时候页面的真实情况。

        只缓存、不落库：按下后拖走、或者按了没点（拖拽排序）都不会有 click，
        靠 TTL 过期，不会凭空多出步骤。
        """
        mark = snap.get('_mark')
        if not mark:
            return
        # 不传 snap：行锚点要挨个试行内文本，放在 pointerdown 里会拖慢预计数，
        # 让 click 赶不上这份缓存。真正的锚点在 click 拿到缓存后补（见 _handle_click）。
        counted = self._count(frame, build_specs(snap), mark=mark, keep_mark=True)
        # 一条都没数到：按下时页面已经在动（或元素本来就在别的 frame），缓存没有意义。
        if not any((c.get('count') or 0) > 0 for c in counted):
            return
        # 同名元素的快照也在这时候取：点完它们可能就没了，这份快照是「当场选第几个」的依据。
        matches = self._collect_matches(frame, counted)
        # 录屏帧是缓冲区里取的，不是现场截图：一次查表，微秒级。
        # 所以不再只在「不唯一」时取——唯一点击也留一张，步骤详情里能回看当时页面。
        # 只有一种情况会没有：录屏还没出过帧（页面刚打开就点），这时带 error 让界面说清楚。
        shot = self._cast_shot(page, frame, snap)
        if shot is None:
            shot = {'error': '没拿到按下之前的帧（录屏还没出帧）'}
        now = time.monotonic()
        with self._lock:
            self._precounts = {k: v for k, v in self._precounts.items()
                               if now - v[0] <= PRECOUNT_TTL}
            self._precounts[mark] = (now, counted, matches, shot)
            while len(self._precounts) > PRECOUNT_MAX:
                self._precounts.pop(next(iter(self._precounts)))

    def _shot_clip(self, page, frame):
        """截图该截哪一块：被测页面在 iframe 里时，只截那个 iframe。

        这是之前最要命的一处：embed 模式下整页是「AutoCase 外壳 + 右边编排面板」，
        被测系统只是左边的 iframe。截整页不但把我们自己的界面拍进去，框的坐标
        （iframe 内的）放到整页图上还会整体偏移——图看着有，实际对不上。
        传进来的 frame 是被点元素所在的 frame，它的位置就是被测区域。

        主流页面（元素在主 frame）返回 None，整页就是被测页面，不用裁。
        """
        if page is None or frame is None:
            return None
        try:
            if frame == page.main_frame:
                return None
            handle = frame.frame_element()
        except Exception:
            # 取不到 iframe 的位置（frame 正在销毁）：退回整页，总比没有图强。
            return None
        try:
            box = handle.bounding_box()
        except Exception:
            return None
        finally:
            # frame_element() 给的是 ElementHandle，不主动释放会在长会话里攒下来。
            try:
                handle.dispose()
            except Exception:
                pass
        if not box:
            return None
        left, top = float(box.get('x') or 0), float(box.get('y') or 0)
        width, height = float(box.get('width') or 0), float(box.get('height') or 0)
        if width < 8 or height < 8:
            return None
        # clip 必须落在页面内：超出视口 Playwright 直接报错。
        # 外层的 shell 页不滚动，正常情况下这里不会裁掉任何东西。
        try:
            view_w, view_h = page.evaluate('[window.innerWidth, window.innerHeight]')
        except Exception:
            view_w, view_h = left + width, top + height
        left, top = max(0.0, left), max(0.0, top)
        right = min(float(view_w), float(box.get('x') or 0) + width)
        bottom = min(float(view_h), float(box.get('y') or 0) + height)
        if right - left < 8 or bottom - top < 8:
            return None
        return {'x': left, 'y': top, 'width': right - left, 'height': bottom - top}

    def _cast_shot(self, page, frame, snap):
        """从录屏环形缓冲里取「按下之前」的那一帧。

        这是给弹窗用的唯一截图来源：帧在页面线程里就生成了，导航抢不走。
        fill / press 也走这里——事件到达时页面已经是输入后的状态，只有按下前那一帧
        才能说明「输入之前长什么样」。

        被测页面在 iframe 里时，整帧包含 AutoCase 自己的外壳；这里按 iframe 的
        位置裁掉外壳，并把 w/h 记成 iframe 的 CSS 尺寸，前端画框的百分比才对得上。
        """
        t = (snap or {}).get('_t')
        cast = self._casts.get(id(page))
        if not t or cast is None:
            return None
        hit = cast.pick(t)
        if hit is None:
            return None
        _ts, raw, _meta = hit
        try:
            data = base64.b64decode(raw)
        except Exception:
            return None
        try:
            with Image.open(io.BytesIO(data)) as img:
                img_w, img_h = img.size
        except Exception:
            return None

        clip = None
        try:
            if frame is not None and page is not None and frame != page.main_frame:
                clip = self._shot_clip(page, frame)
                if clip is None:
                    return None
        except Exception:
            return None

        if clip:
            try:
                vw, vh = page.evaluate('[window.innerWidth, window.innerHeight]')
            except Exception:
                vw, vh = img_w, img_h
            sx = img_w / float(vw or img_w)
            sy = img_h / float(vh or img_h)
            left = max(0, int(round(clip['x'] * sx)))
            top = max(0, int(round(clip['y'] * sy)))
            right = min(img_w, int(round((clip['x'] + clip['width']) * sx)))
            bottom = min(img_h, int(round((clip['y'] + clip['height']) * sy)))
            if right - left < 8 or bottom - top < 8:
                return None
            try:
                with Image.open(io.BytesIO(data)) as img:
                    cropped = img.crop((left, top, right, bottom)).convert('RGB')
                    buf = io.BytesIO()
                    cropped.save(buf, format='JPEG', quality=75, optimize=True)
                data = buf.getvalue()
            except Exception:
                return None
            return {'data': data, 'mime': 'image/jpeg',
                    'w': int(round(clip['width'])), 'h': int(round(clip['height']))}

        vw = int((snap or {}).get('_vw') or 0)
        vh = int((snap or {}).get('_vh') or 0)
        if vw <= 0 or vh <= 0:
            vw, vh = img_w, img_h
        return {'data': data, 'mime': 'image/jpeg', 'w': vw, 'h': vh}

    def _capture_shot(self, page, frame, matches):
        """按下鼠标那一刻截一张**视口**图，给「不唯一」弹窗画框用。

        为什么在这里截：precount 是 pointerdown 发的，比 click 和跳转都早。等点完再截，
        「点一下跳走」的那类只会得到一张新页面（甚至白屏）——而那正是最需要图的场景。

        只截视口不截全页：长列表的全页图能到 3000px，传输和渲染都慢，
        多换来的只是「屏幕外那几屏」，而屏幕外的元素本来也没法用眼睛确认。
        图只在内存里，不落盘、不进工作区；录制结束就没了。
        """
        if page is None or not matches:
            return {'error': '这一步没有可截的页面'}
        clip = self._shot_clip(page, frame)
        try:
            png = page.screenshot(type='png', clip=clip, timeout=SHOT_TIMEOUT_MS)
        except Exception as exc:  # noqa: BLE001 - 截图失败不能影响录制，但原因要留下
            return {'error': _shot_error(exc)}
        if not png:
            return {'error': '浏览器没有返回图片'}
        if clip:
            # 有 clip 时尺寸就是裁出来的那块（CSS 像素），不用再按 DPR 折算。
            return {'data': png, 'mime': 'image/png',
                    'w': int(round(clip['width'])), 'h': int(round(clip['height']))}
        # 有头浏览器上 viewport_size 是 None，而 PNG 的像素尺寸又受设备缩放影响。
        # 画框用的是 CSS 像素，所以这里统一按 devicePixelRatio 折回 CSS 尺寸——
        # 直接用 PNG 宽度当分母的话，125% 缩放的机器上框会整体偏小一圈。
        png_w, png_h = _png_side(png, 16), _png_side(png, 20)
        try:
            dpr = page.evaluate('window.devicePixelRatio') or 1
        except Exception:
            dpr = 1
        size = page.viewport_size or {}
        return {'data': png, 'mime': 'image/png',
                'w': int(round(png_w / dpr)) if png_w else size.get('width'),
                'h': int(round(png_h / dpr)) if png_h else size.get('height')}

    def _take_precount(self, mark):
        """取走按下鼠标时算好的计数；过期或没有就返回 None（退回现场再数）。"""
        if not mark:
            return None
        with self._lock:
            item = self._precounts.pop(mark, None)
        if item is None or time.monotonic() - item[0] > PRECOUNT_TTL:
            return None
        # 老数据/老测试可能只塞了两三项，按下标取，别用解包。
        return item[1], item[2], (item[3] if len(item) > 3 else None)

    def _register_shot(self, shot):
        """截图进内存字典，返回给前端的元信息（不含字节）。

        id 递增不复用：步骤重新编号（插入/删除）之后仍能按 id 找到自己的那张图。
        没有图但有失败原因时，把原因原样带回去——前端据此显示「为什么没截到」，
        而不是一句空的「没截到」。
        """
        if not shot:
            return None
        if not shot.get('data'):
            error = shot.get('error')
            return {'error': error} if error else None
        with self._lock:
            self._shot_seq = getattr(self, '_shot_seq', 0) + 1
            shot_id = 'shot-%d' % self._shot_seq
            self._shots[shot_id] = shot
            # 1600 宽的帧约 100KB：留最近 200 张（约 20MB），够回看整场录制；
            # 再老的图已经被步骤行翻过去了，留着只是占内存。
            while len(self._shots) > MAX_SHOTS:
                self._shots.pop(next(iter(self._shots)))
        return {'id': shot_id, 'w': shot.get('w'), 'h': shot.get('h')}

    def _shot_for(self, kind, page, frame, matches, cached_shot, key, snap=None):
        """给这一步配一张图：优先用录屏里按下/输入之前的那一帧。

        fill / press 没有 pointerdown 那个时机（fill 是 input，press 是 keydown），
        事件到达时页面已经是输入后的状态；录屏帧按 _t 取，刚好是输入之前。
        只有录屏没帧（极少见）才退回现场截图，且只对 fill/press 这么做——
        click 绝不退回截图：那正是「跳转后拍到新页面」的来源。
        """
        if cached_shot:
            return self._register_shot(cached_shot)
        if kind not in ('fill', 'press'):
            return None
        cast = self._cast_shot(page, frame, snap or {})
        if cast:
            return self._register_shot(cast)
        # 连续输入会合并成上一条 fill：直接沿用它的图，不必再截。
        # 打一段长文字中间停两秒也只会重截一次，不会每停一次就多一张。
        if kind == 'fill':
            with self._lock:
                last = self._tail_step()
            if last and last.get('type') == 'fill' and last.get('_key') == key:
                prev_meta = (last.get('target') or {}).get('shot')
                if prev_meta and prev_meta.get('id'):
                    return dict(prev_meta)
        now = time.monotonic()
        with self._lock:
            hit = self._fill_shots.get(key)
        if hit and now - hit[0] <= FILL_SHOT_REUSE:
            return dict(hit[1])
        meta = self._register_shot(self._capture_shot(page, frame, matches))
        if meta and meta.get('id'):
            with self._lock:
                self._fill_shots[key] = (now, dict(meta))
                while len(self._fill_shots) > 20:
                    self._fill_shots.pop(next(iter(self._fill_shots)))
        return meta

    def shot(self, no):
        """按步骤号取截图字节（步骤重新编号后依然正确，因为 id 挂在 target 上）。"""
        step = self._find_step(no)
        meta = ((step.get('target') or {}).get('shot') or {}) if step else {}
        return self._shots.get(meta.get('id'))

    def _collect_matches(self, frame, counted):
        """不唯一时，把「这批匹配到底是哪几个」存一份到 target 上。

        只取「命中数 > 1 的候选里最窄的那条」：用 getByRole 的 100 个匹配去列没有意义，
        但也不能拿 count=1 的 css 路径（它必然最窄，却只说明一个元素，没有可比性）。
        这一步发生在用户操作之后、录制线程里，实测 4–20ms。
        """
        pool = [c for c in counted if (c.get('count') or 0) > 1]
        if not pool:
            return None
        best = narrowest(pool)
        if best is None or (best.get('count') or 0) < 2:
            return None
        spec = best['spec']
        try:
            locator = build_locator(frame, spec)
            items = locator.evaluate_all(MATCH_SUMMARY_JS)
        except Exception:
            # 页面正在导航、或元素已消失：没有就没有，不能因此丢步骤。
            return None
        if not isinstance(items, list) or len(items) < 2:
            return None
        return {
            'desc': best['desc'],
            'count': best.get('count'),
            # evaluate_all 里已截到 10 条；count 会更大，界面据此提示「只列前 10」。
            'items': items[:MAX_MATCH_ITEMS],
        }

    # ---- 定位预览：把匹配元素框出来给人看 ----

    def _find_step(self, no):
        with self._lock:
            for step in self._steps:
                if step['no'] == no:
                    return step
        raise RecordingError('没有第 %s 步' % no)

    def _app_frame(self):
        """录制时没存 frame 的步骤（手工插入的）兜底用被测页面的主 frame。"""
        try:
            for page in self._context.pages:
                for frame in page.frames:
                    if self._is_app_frame(frame):
                        return frame
        except Exception:
            pass
        return None

    def _goto_doc_now(self, no):
        """把浏览器带回第 no 步录制时所在的页面，让用户当场重新框选。

        用每步记下来的 `_doc.url` 重新打开，而不是 go_back：那个地址是 click
        捕获阶段读的，早于应用的路由，所以正是「点击之前」的那一页。
        """
        step = self._find_step(no)
        url = ((step.get('_doc') or {}).get('url'))
        if not url:
            return {'ok': False, 'reason': 'no_url'}
        # 步骤上那个 frame 可能是停止后才销毁的（页面重开过），退到当前应用 frame 再试一次。
        for frame in (step.get('_frame'), self._app_frame()):
            if frame is None:
                continue
            # 只记第一次离开的地方：用户可能连着看几条，最后要为「回到刚才那页」负责。
            if self._return_url is None:
                try:
                    self._return_url = frame.url or None
                except Exception:
                    self._return_url = None
            self._nav_mute_until = time.monotonic() + NAV_MUTE_SECONDS
            try:
                frame.goto(url, wait_until='domcontentloaded', timeout=GOTO_TIMEOUT_MS)
            except Exception:  # noqa: BLE001 - 换一个 frame 再试
                continue
            frame.wait_for_timeout(GOTO_SETTLE_MS)
            return {'ok': True, 'url': url, 'return_url': self._return_url, 'step': no}
        return {'ok': False, 'reason': 'goto_failed'}

    def _goto_back_now(self):
        """从「回去看」的页面回到离开时那一页。"""
        url = self._return_url
        if not url:
            return {'ok': False, 'reason': 'no_return'}
        frame = self._app_frame()
        if frame is None:
            return {'ok': False, 'reason': 'no_frame'}
        self._nav_mute_until = time.monotonic() + NAV_MUTE_SECONDS
        try:
            frame.goto(url, wait_until='domcontentloaded', timeout=GOTO_TIMEOUT_MS)
        except Exception as exc:  # noqa: BLE001
            return {'ok': False, 'reason': 'goto_failed', 'detail': str(exc)[:200]}
        frame.wait_for_timeout(GOTO_SETTLE_MS)
        self._return_url = None
        return {'ok': True, 'url': url}

    def _highlight_now(self, no, index, framework, desc=None):
        """在页面上框出这一步的目标元素。必须在录制线程里跑（Playwright 对象不跨线程）。

        `desc` 是「预览某一条候选」，只影响这一次画框、不写回录制数据：定位详情里
        展开「选第几个」时要把那一行候选的第 n 个直接框出来，而默认框的是自动挑选
        的那条——两条候选的匹配顺序不一定一样，框错条等于指着另一个元素说「就是它」。
        """
        step = self._find_step(no)
        target = step.get('target') or {}
        frame = step.get('_frame') or self._app_frame()
        if frame is None:
            return {'ok': False, 'reason': 'no_frame', 'count': 0, 'items': [], 'active': 0}
        candidates = target.get('candidates') or []
        # 框哪一条，按「信息量最大」排：
        # 1) 用户亲手挑过的，就是他正在确认的东西；
        # 2) 录制时匹配到多个元素的那条——框出来才有「原来有 3 个」这个信息。
        #    结构定位（css 唯一）的步骤尤其需要它，否则框出来只有一个框，看不出风险；
        # 3) 否则才是生成时默认会用的那条。
        chosen = None
        picked = target.get('chosen') or {}
        # 用户选的是「那次框架」下的候选：切过框架之后它属于另一套池子，生成侧不采用它
        # （见 emit._pick_locator），这里也不能拿它去框——否则框出来的和写进脚本的不是一条。
        allowed = {c['kind'] for c in pool_for(framework, candidates)}
        # 指定了候选就只框它：这一条要是连当前框架的池子里都没有（切过框架），
        # 说明界面上那行本来就不该显示，回落到默认反而会框出一个它没指的元素。
        preview = None
        if desc:
            preview = next((c for c in candidates
                            if c['desc'] == desc and c['kind'] in allowed), None)
            if preview is None:
                return {'ok': False, 'reason': 'no_candidate', 'count': 0, 'items': [], 'active': 0}
        picked_hit = None
        if picked.get('desc'):
            picked_hit = next((c for c in candidates
                               if c['desc'] == picked['desc'] and c['kind'] in allowed), None)
            chosen = picked_hit
        if preview is not None:
            # 预览的那条压过上面所有「谁最该框」的判断，且不再沿用「用户上次选的序号」：
            # 那个序号属于另一条候选，搬到这条上会指到毫不相干的位置。
            chosen = preview
            picked_hit = None
        if chosen is None:
            matches = target.get('matches') or {}
            if matches.get('desc'):
                chosen = next((c for c in candidates if c['desc'] == matches['desc']), None)
        if chosen is None:
            chosen = pick_for(framework, candidates) or best_effort(framework, candidates)
        if chosen is None:
            return {'ok': False, 'reason': 'no_candidate', 'count': 0, 'items': [], 'active': 0}
        try:
            locator = build_locator(frame, chosen['spec'])
            count = locator.count()
        except Exception as exc:  # noqa: BLE001 - frame 已销毁/页面已关
            return {'ok': False, 'reason': 'frame_lost', 'detail': str(exc)[:200],
                    'count': 0, 'items': [], 'active': 0}
        if count <= 0:
            # 录制中跳转过的步骤：旧页面的元素在新页面上一个都数不到。
            return {'ok': False, 'reason': 'not_found', 'desc': chosen['desc'],
                    'count': 0, 'items': [], 'active': 0}
        active = index if isinstance(index, int) else None
        if active is not None and preview is not None and not 0 <= active < count:
            # 预览指定候选时序号必须严格对上：用户要的是「第 5 个」，
            # 页面变了凑不出第 5 个就该什么都不框，不能框第 1 个去冒充。
            # 不指定候选时保持老规矩（回落第 1 个）：准星那边要的是「至少框一个出来」。
            return {'ok': False, 'reason': 'out_of_range', 'desc': chosen['desc'],
                    'count': count, 'items': [], 'active': 0}
        # 序号只跟着「真的采用的那条候选」走：旧选择被框架过滤掉时，它的 index 已经无意义。
        if active is None and picked_hit is not None:
            active = picked.get('index')
        if active is None:
            active = chosen.get('index')
        if not isinstance(active, int) or not 0 <= active < count:
            active = 0
        try:
            items = locator.evaluate_all(OVERLAY_JS, active)
        except Exception as exc:  # noqa: BLE001
            return {'ok': False, 'reason': 'overlay_failed', 'detail': str(exc)[:200],
                    'desc': chosen['desc'], 'count': count, 'items': [], 'active': active}
        self._overlay_frame = frame
        return {'ok': True, 'desc': chosen['desc'], 'count': count,
                'active': active, 'items': items or []}

    def _clear_highlight_now(self):
        frame = getattr(self, '_overlay_frame', None)
        if frame is not None:
            try:
                frame.evaluate(CLEAR_OVERLAY_JS)
            except Exception:
                pass
        return {'ok': True}

    def _top_up_candidates(self, step, target, frame, framework):
        """按「现在的规则」把快照重新投影一遍，补上候选里还没有的那几条。

        为什么需要：候选是录制那一刻按当时的规则算好存进草稿的。规则改进之后——
        比如组件库的 class 名字（v-field__input / el-input__inner）以前被整类当成噪音丢掉——
        老步骤不会自己长出新候选，于是「定位详情」里明明该有一条不依赖结构位置的定位，
        用户却只能看到 id 和 css。这里只补缺的：已有候选、主定位、手动选定一律不动。

        新候选必须带 relation：只按「命中几个」判断会重演「唯一但指错了人」。
        录制时靠 recorder.js 给目标元素打的临时属性算，这里用同一个属性重打一次
        （元素还是用当前采用的那条定位 + 序号找回来），算完只清掉自己这一批标记，
        不碰录制线程可能还挂着的标记。

        页面已经不是录它的那一页（URL 变了）就什么都不做：拿新页面重数只会得到 0，
        把候选写坏正是「停止录制时自动复核」那次事故的成因。
        """
        snap = target.get('snap')
        if not isinstance(snap, dict) or not snap:
            return 0
        if not self._same_page(step.get('_doc'), frame):
            return 0
        try:
            fresh = build_specs(snap)
        except (TypeError, ValueError, KeyError):
            # 快照来自旧版本或人工改过：不因为一条坏数据卡住定位详情。
            return 0
        with self._lock:
            have = {(c.get('kind'), c.get('desc')) for c in target.get('candidates') or []}
        missing, seen = [], set(have)
        for spec in fresh:
            key = (spec['kind'], spec['desc'])
            if key in seen:
                continue
            seen.add(key)
            missing.append(spec)
        if not missing:
            return 0
        info = emit._locator_info(target, framework)
        if not info or not info.get('spec'):
            return 0
        try:
            locator = build_locator(frame, info['spec'])
            count = locator.count()
        except Exception:  # noqa: BLE001 - frame 已销毁 / 页面已关
            return 0
        if count <= 0:
            # 当前页面上找不到这个元素：补出来的候选没有可信的 relation，不如不补。
            return 0
        index = info.get('nth')
        if not isinstance(index, int) or not 0 <= index < count:
            index = 0
        mark = 'topup'
        try:
            locator.nth(index).evaluate(
                '(el, m) => el.setAttribute(%r, m)' % TARGET_MARK_ATTR, mark)
        except Exception:  # noqa: BLE001 - 标不上就没有 relation，宁可不补
            return 0
        # keep_mark：_count 默认算完会清掉页面上所有标记，那会把录制线程正在用的
        # 预计数标记一起抹掉（之后会被当成「元素已被点走」）。自己这批自己清。
        counted = self._count(frame, missing, mark=mark, keep_mark=True)
        try:
            frame.evaluate(
                "() => document.querySelectorAll('[%s=\"%s\"]').forEach("
                "el => el.removeAttribute('%s'))" % (TARGET_MARK_ATTR, mark, TARGET_MARK_ATTR))
        except Exception:  # noqa: BLE001
            pass
        added = [item for item in counted if (item.get('count') or 0) > 0]
        if not added:
            return 0
        with self._lock:
            target['candidates'] = list(target.get('candidates') or []) + added
        return len(added)

    def _locate_now(self, no, framework='playwright-ts'):
        """这一步采用的定位 + 它此刻在当前页面上的状态（存在 / 唯一 / 可见）。

        **「采用」必须和生成脚本同口径**：直接问 `emit._locator_info`，不在这儿另写
        一份「哪条最好」的判断——两份判断迟早会变成「弹窗说 A、生成写 B」。

        打开这一步时会顺手把「按现在的规则能生成、但候选里还没有」的定位补进来
        （见 _top_up_candidates）：候选是录制那一刻存下来的，规则改进了老步骤不会自己长出来。
        补候选只增不改——已有候选、主定位、手动选定都不动；仍然是一次画框之外的唯一副作用。
        """
        step = self._find_step(no)
        target = step.get('target') or {}
        frame = step.get('_frame') or self._app_frame()
        if target and frame is not None:
            # 必须在算「采用哪条」之前补：否则弹窗里显示的还是补之前挑的那条，
            # 和用户接下来能点、生成真正会写的那条对不上。
            try:
                self._top_up_candidates(step, target, frame, framework)
            except Exception:  # noqa: BLE001 - 补候选是增强，出错也要能看旧的
                pass
        info = emit._locator_info(target, framework) if target else None
        base = {
            'no': no,
            'alias': target.get('alias'),
            'framework': framework,
            'checked_at': time.time(),
            'page_url': None,
            'page_gone': bool(target.get('page_gone')),
            'mode': (info or {}).get('mode'),
            'code': (info or {}).get('locator'),
            'kind': (info or {}).get('kind'),
            'desc': (info or {}).get('desc'),
            'recorded_count': (info or {}).get('matches'),
            'candidates': _candidate_rows(target.get('candidates') or [], info, framework),
            # 用户手动指定 / AI 选取过哪一条：界面要能显示「已选定」。
            # 只给 desc，index 属于「多个匹配里选第几个」，那条信息在候选行上已经有了。
            'chosen': (target.get('chosen') or {}).get('desc'),
            # 手动选的是这一条的第几个（0 基）。只有 count > 1 的候选才会有值：
            # 界面要在这里显示「第 2 个」，否则用户看不出自己到底选了什么。
            'chosen_index': (target.get('chosen') or {}).get('index'),
        }
        if not target:
            return dict(base, ok=False, reason='no_target', count=0, exists=False, unique=False)
        if frame is None:
            return dict(base, ok=False, reason='no_frame', count=0, exists=False, unique=False)
        try:
            base['page_url'] = frame.url
        except Exception:  # noqa: BLE001 - frame 已经 detach
            pass
        if not info or not info.get('spec'):
            # 所有候选在录制时就是 0 个（页面当时已经翻走），没有能在当前页面查的东西。
            return dict(base, ok=False, reason='no_candidate', count=0, exists=False, unique=False)
        try:
            locator = build_locator(frame, info['spec'])
            count = locator.count()
        except Exception as exc:  # noqa: BLE001 - frame 已销毁 / 页面已关
            return dict(base, ok=False, reason='frame_lost', detail=str(exc)[:200],
                        count=0, exists=False, unique=False)
        index = info.get('nth')
        if not isinstance(index, int) or not 0 <= index < max(count, 1):
            index = 0
        items = []
        if count:
            try:
                # OVERLAY_JS 把每个匹配都框出来并编号，顺手带回可见性和文字——一次调用两件事。
                items = locator.evaluate_all(OVERLAY_JS, index) or []
            except Exception as exc:  # noqa: BLE001
                return dict(base, ok=False, reason='overlay_failed', detail=str(exc)[:200],
                            count=count, exists=True, unique=count == 1)
        active = next((item for item in items if item.get('index') == index),
                      items[0] if items else None)
        return dict(
            base,
            ok=True,
            reason=None,
            index=index,
            count=count,
            exists=count > 0,
            unique=count == 1,
            visible=bool(active and active.get('visible')),
            items=items[:LOCATE_MAX_ITEMS],
        )

    def _ai_locator_context_now(self, no, framework='playwright-ts'):
        """收集「AI 选取」需要的上下文：目标快照 + 每条候选此刻的命中数和少量匹配摘要。

        候选先补一遍（和打开定位详情同口径），但只返回当前框架下、此刻真的命中的候选；
        命中 0 个或录制时就指错（relation=other）的直接不给模型，避免它选一条跑不通的。
        这里只读页面，不写录制数据；真正采用仍走 set_chosen。
        """
        step = self._find_step(no)
        target = step.get('target') or {}
        if not target:
            raise RecordingError('这一步没有目标元素')
        frame = step.get('_frame') or self._app_frame()
        if frame is None:
            raise RecordingError('看不到页面，浏览器可能已经关闭')
        try:
            self._top_up_candidates(step, target, frame, framework)
        except Exception:  # noqa: BLE001 - 补候选是增强，出错也用已有候选
            pass
        snap = target.get('snap') or {}
        candidates = []
        for index, candidate in enumerate(pool_for(framework, target.get('candidates') or []), 1):
            if candidate.get('relation') == 'other':
                continue
            spec = candidate.get('spec')
            if not spec:
                continue
            try:
                locator = build_locator(frame, spec)
                live_count = int(locator.count())
            except Exception:  # noqa: BLE001 - 页面正在变化/元素消失：这条此刻不可用
                continue
            if live_count <= 0:
                continue
            recorded_index = candidate.get('index')
            recorded_nth = (recorded_index + 1
                            if isinstance(recorded_index, int)
                            and not isinstance(recorded_index, bool)
                            and recorded_index >= 0 else None)
            matches = []
            try:
                # 命中唯一时 1 条就够；多命中时前 4 条 + 录制时那一条（超出前 4 才补）。
                # 目标常在第 5 个以后，前 4 条里看不到它，补上 recorded_nth 对应的匹配，
                # 模型才能用行文字/可见性核对序号，而不是只盲信 recorded_nth。
                if live_count == 1:
                    pick = [0]
                elif recorded_nth is None:
                    pick = None  # 老数据没有录制序号：退回前 10 条
                elif recorded_nth > 4:
                    pick = [0, 1, 2, 3, recorded_nth - 1]
                else:
                    pick = [0, 1, 2, 3]
                raw_items = locator.evaluate_all(MATCH_SUMMARY_JS, pick) or []
                limit = 10 if pick is None else len(pick)
                for item in raw_items[:limit]:
                    if not isinstance(item, dict):
                        continue
                    n = item.get('n')
                    if not isinstance(n, int) or isinstance(n, bool):
                        n = len(matches) + 1
                    entry = {'n': n}
                    if live_count > 1 and recorded_nth is not None and n == recorded_nth:
                        entry['recorded'] = True
                    for key in ('tag', 'text', 'row', 'visible'):
                        value = item.get(key)
                        if value not in (None, ''):
                            entry[key] = value
                    matches.append(entry)
            except Exception:  # noqa: BLE001 - 匹配摘要拿不到不影响选候选
                matches = []
            row = {
                'id': index,
                'kind': candidate.get('kind'),
                'desc': candidate.get('desc'),
                'live_count': live_count,
                'recorded_count': candidate.get('count'),
                'relation': candidate.get('relation'),
                # id_loose / rf_id_loose 是含数字、可能是自增序号的 id：对规则是「降级」，
                # 对模型也要明说它不稳定，否则模型会把 input-v-162 当成「稳定 id」。
                'volatile': (bool(candidate.get('volatile'))
                             or candidate.get('kind') in ('id_loose', 'rf_id_loose')),
                'vendor': bool(candidate.get('vendor')),
                'recorded_nth': recorded_nth,
                'matches': matches,
            }
            candidates.append(row)
        if not candidates:
            raise RecordingError('当前页面上没有命中的候选，无法让 AI 选取')
        page_url = ''
        page_title = ''
        try:
            page_url = frame.url or ''
        except Exception:  # noqa: BLE001
            pass
        try:
            page_title = frame.title() or ''
        except Exception:  # noqa: BLE001
            pass
        info = emit._locator_info(target, framework) if target else None
        return {
            'step': {
                'no': no,
                'type': step.get('type'),
                'label': step.get('label') or '',
                'value': step.get('value') or '',
            },
            'target': {
                'alias': target.get('alias') or '',
                'page': target.get('page') or None,
                'snapshot': snap,
            },
            'framework': framework,
            'page_url': page_url,
            'page_title': page_title,
            'current': {
                'desc': (info or {}).get('desc'),
                'kind': (info or {}).get('kind'),
                'mode': (info or {}).get('mode'),
            },
            'candidates': candidates,
        }

    def _set_chosen_now(self, no, desc, index=None):
        step = self._find_step(no)
        target = step.get('target') or {}
        with self._lock:
            for candidate in target.get('candidates') or []:
                if candidate['desc'] == desc and index is not None:
                    candidate['index'] = int(index)
                    candidate.pop('index_invalid', None)
            # index 为 None：用户选的是「这条候选」，不是「其中的第几个」。
            # 这种情况不能编一个 0 出来——生成侧会把 index 直接当 .nth() 用。
            target['chosen'] = {'desc': desc,
                                'index': int(index) if index is not None else None}
        return self.snapshot()

    def _clear_chosen_now(self, no):
        """取消手动指定，回到自动挑选。

        没有这个出口的话，用户挑错一次就只能重新拾取元素——而重新拾取会换别名，
        后面引用它的断言全要改。
        """
        step = self._find_step(no)
        with self._lock:
            (step.get('target') or {}).pop('chosen', None)
        return self.snapshot()

    def _degrade_now(self, no):
        """用户明确「这一步允许降级」：按最窄候选 + 录制时的序号生成，不再追问。

        和「选一个」的区别：选一个说的是「取第 2 个」，降级说的是「我不看了，
        你按录制时那个写」。两者都会让这一步不再算待确认。
        """
        step = self._find_step(no)
        target = step.get('target')
        if not target:
            raise RecordingError('这一步没有目标元素，无法降级')
        with self._lock:
            target['degraded'] = True
        return self.snapshot()

    def _apply_record_ui_context(self, step, ctx):
        """录制期 A：把操作当时的浮层上下文挂到步骤上（只提示，不改生成）。"""
        if not isinstance(ctx, dict):
            return
        if ctx.get('in_dialog'):
            step['ui_context'] = {'in_dialog': True}
        present = []
        for item in (ctx.get('present') or []):
            text = str(item or '').strip()
            if text and text not in present:
                present.append(text)
        if not present or step.get('risk_hint'):
            return
        step['risk_hint'] = {
            'kind': 'record_before',
            'placement': 'before',
            'source': 'record',
            'message': '操作时已有%s' % '、'.join(present),
            'seconds': 1.0,
            'at': time.strftime('%Y-%m-%d %H:%M:%S'),
        }

    def _handle_ui_risk(self, data):
        """录制期 B：操作后冒出新浮层/提示条/加载层，给触发它的那一步挂等待提示。"""
        action_id = str(data.get('action_id') or '')
        kinds = []
        for item in (data.get('kinds') or []):
            text = str(item or '').strip()
            if text and text not in kinds:
                kinds.append(text)
        if not action_id or not kinds:
            return
        with self._lock:
            step = None
            for item in reversed(self._steps):
                if item.get('_action_id') == action_id:
                    step = item
                    break
            if step is None or step.get('risk_hint'):
                return
            step['risk_hint'] = {
                'kind': 'record_after',
                'placement': 'after',
                'source': 'record',
                'message': '操作后出现%s' % '、'.join(kinds),
                'seconds': 1.0,
                'at': time.strftime('%Y-%m-%d %H:%M:%S'),
            }
        self._touch()
        self._schedule_hud()

    def _on_event(self, source, raw):
        # binding 回调：只入队。
        self._inbox.put(lambda: self._handle_event(source, raw))

    def _handle_event(self, source, raw):
        data = json.loads(raw)
        kind = data['type']
        # 页面里那颗「录制中 · N 步」胶囊：面板窗口收起后，它是唯一还能点到的入口。
        # 它不改步骤，所以不受「暂停 / 已停止」的限制。
        if kind == 'panel_expand':
            self._set_panel_mode_now(False)
            return
        # 操作后延迟到达的 UI 风险探测：只给已录步骤补提示，不产生新步骤。
        # 用户可能刚好暂停/停止，但这一步是刚才录下的，仍要挂上去。
        if kind == 'ui_risk':
            st = getattr(self, '_replay', None)
            if not (st and st.get('running')):
                self._handle_ui_risk(data)
            return
        # 停止后浏览器还开着：拾取仍要做（断言要用），但不能再记操作步骤。
        # 暂停期间同理，拾取是显式动作，仍然允许。
        if kind != 'pick' and (self._paused or self.status != 'recording'):
            return
        snap = data['snap']
        frame = source['frame']
        page = source['page']
        action_id = str(data.get('action_id') or '')
        ui_context = data.get('ui_context')
        self._touch()

        # 按下鼠标时先数一遍候选：只存缓存，不落库。随后的 click 会按 mark 取走。
        if kind == 'precount':
            self._handle_precount(frame, snap, page)
            return

        # 点可写入的文本框只是聚焦，值由随后的 fill 表达，记成 click 会多一步。
        # 只读框例外：点它是展开日期面板 / 下拉筛选，那一步是流程的一部分。
        if (kind == 'click' and snap['tag'] == 'input'
                and snap.get('type') not in NON_TEXT_INPUT_TYPES and not snap.get('readonly')):
            return
        if kind == 'click' and snap['tag'] == 'textarea' and not snap.get('readonly'):
            return
        if kind == 'click' and snap['tag'] in PICK_OFF_TAGS:
            return
        if kind == 'click' and snap['tag'] == 'label' and snap.get('label_control'):
            return

        # 记录元素所在的 iframe（主框架为 None），回放时据此找到同一个框架。
        # frame_name 是给 SeleniumLibrary 的 Select Frame 用的：它认 name/id，不认 url。
        if frame.parent_frame is not None:
            try:
                frame_name = frame.name or None
            except Exception:
                frame_name = None
            snap = dict(snap, frame_url=frame.url, frame_name=frame_name)
        # _mark 只用于这一轮求 index，不留在 target 里（它只是个临时 DOM 属性名）。
        mark = snap.pop('_mark', None)
        # 记下元素属于哪个 document：停止录制时只对「还在当前页面上」的 target 重算。
        # 优先用 recorder.js 在页面里读到的值，避免和导航抢时序；旧注入脚本没有这两个字段时兜底。
        doc = {'url': snap.pop('_doc_url', None),
               'title': snap.pop('_doc_title', None),
               'stamp': snap.pop('_doc_stamp', None)}
        if not doc['url'] and doc['stamp'] is None:
            doc = self._doc_identity(frame)
        counted = None
        cached_matches = None
        cached_shot = None
        vanished_after = False
        if mark:
            # 按下鼠标时已经数过：直接用那一刻的结果。点击自己把元素带走后，
            # 现在再数只会得到 0（未核实），但用户点的时候它明明在。
            cached = self._take_precount(mark)
            if cached is not None:
                counted, cached_matches, cached_shot = cached
                # 缓存来自按下那一刻，元素现在可能已经被这次点击带走了。
                # 界面靠这个标记决定还弹不弹「当场选第几个」：元素都没了，
                # 再框只会框到页面上剩下的同名元素，张冠李戴。
                vanished_after = not self._mark_alive(frame, mark)
                # 行锚点在按下鼠标时故意没算（会拖慢预计数）。这一刻标记还在，
                # 补上它：不补的话，凡是走了缓存的步骤都会丢掉「按 WO-2 那一行定位」。
                try:
                    counted.extend(self._row_anchors(frame, snap, counted, mark))
                except Exception:
                    pass
                self._clear_marks(frame)
        if counted is None:
            counted = self._count(frame, build_specs(snap), mark=mark, snap=snap)
        primary, ordered = rank(counted)
        unverified = False
        if primary is None:
            primary = vanished_primary(ordered)
            unverified = primary is not None
        status = 'stale' if unverified else status_of(primary)
        target = ir.make_target(snap, ordered, primary, status, page=page_of(doc))
        # 合并键要提前算：fill 每敲一个字符来一条，截图得知道「是不是同一个元素」才能复用。
        key = self._merge_key(snap, primary, frame)
        if vanished_after:
            target['vanished_after'] = True
        # 先取出缓存里的快照：unverified 分支也要用它去取图，漏赋值会让整条步骤
        # 在取图时抛 UnboundLocalError（回车提交表单那条 press 就是这么丢的）。
        matches = cached_matches
        if unverified:
            target['unverified'] = True
        else:
            # 页面上存在同名元素时就把「那几个分别是什么」记下来。
            # 不止 ambiguous 要记：更常见的是 getByRole 命中 3 个、于是退到 css 绝对路径
            # 标成「结构定位」——那种步骤用户更该看见「其实有 3 个，你点的是第 2 个」。
            # 浏览器一关这份快照就取不到了，必须在录制当时存。
            if matches is None and any((c.get('count') or 0) > 1 for c in ordered):
                matches = self._collect_matches(frame, ordered)
            if matches:
                target['matches'] = matches
        # 截图统一在录屏缓冲里取，不再现场截：
        # - click / pick 取「按下之前」那一帧，导航再快也抢不走；
        # - fill / press 取「输入之前」那一帧（_shot_for 内部处理）；
        # - 唯一定位也留一张，步骤详情里能回看当时页面；一张约 100KB，200 张封顶。
        if kind in ('click', 'pick'):
            shot = self._register_shot(
                cached_shot or self._cast_shot(page, frame, snap)
                or {'error': '没拿到按下之前的帧（录屏还没出帧）'})
        else:
            shot = self._shot_for(kind, page, frame, matches, cached_shot, key, snap=snap)
        if shot:
            target['shot'] = shot
        index = self._page_index(page)

        with self._lock:
            # 别名在这里定，不在 make_target 里定：唯一性要看已录入的步骤，是会话状态。
            target['alias'] = self._alias_for(target, self._alias_key(snap, primary, frame))
            seq = len(self._events)
            self._events.append({'seq': seq, 'type': kind, 'status': status,
                                 'desc': primary['desc'] if primary else None})

            if kind == 'pick':
                # 记下页序号：停止后用户可能拿这次拾取去替换某一步的元素，
                # 那一步的页面归属要跟着走，不能凭「当前页」猜。
                self._picks.append({'seq': seq, 'target': target, '_frame': frame,
                                    '_doc': doc, 'page_index': index})
                self._schedule_badge(frame, status, 'pick', target.get('alias'))
                self._schedule_hud()
                return

            # 「上一步」要用本次录制最后落下的那条：就地续录时列表末尾是原有的后续步骤，
            # 拿末尾做输入合并会把两步不相干的操作并成一条。
            prev = self._tail_step()
            if (kind == 'fill' and prev and prev['type'] == 'press'
                    and prev.get('_key') == key and _press_only_edits_text(prev)):
                # 用户在文本框里退格改字：按键的结果已经完整落在下面这条 fill 里了，
                # 留着它不但多一步，还会把「同一元素连续输入」切成两段。
                at = self._identity_index(prev)
                if at is None:
                    at = len(self._steps) - 1
                self._steps.pop(at)
                # 被删掉的正好是锚点时，锚点要退回它前一步；否则锚点指向一个
                # 已经不在列表里的对象，后续录制又会掉回末尾，用户看不明白为什么。
                if getattr(self, '_insert_after', None) is prev:
                    self._insert_after = self._steps[at - 1] if at > 0 else None
                self._renumber()
                prev = self._tail_step()
            if kind == 'fill' and prev and prev['type'] == 'fill' and prev.get('_key') == key:
                prev['value'] = data.get('value')
                prev['target'] = target
                prev['_frame'] = frame
                prev['_doc'] = doc
                if action_id:
                    prev['_action_id'] = action_id
                self._apply_record_ui_context(prev, ui_context)
                self._schedule_hud()
                return

            step = ir.make_step(kind, no=0, target=target, value=data.get('value'),
                                label=data.get('label'), page_index=index)
            if kind == 'click':
                # 新录的点击默认带 5 秒执行前等待（面板上的闹钟）：先等元素可见再点，
                # 慢页面不会一上来就扑空。用户仍然可以点闹钟关掉或改秒数。
                step['settle'] = default_settle('click')
            if kind == 'press':
                # 键名走 value：生成端两种框架都是「对元素发一个键」，只需要一个字符串。
                step['value'] = data.get('key')
                step['label'] = None
            step['_key'] = key
            step['_frame'] = frame
            step['_doc'] = doc
            if action_id:
                step['_action_id'] = action_id
            self._apply_record_ui_context(step, ui_context)
            self._append_recorded(step)
            if kind in ('click', 'press'):
                # 记下时刻而不是「上一步是点击」：只有紧跟着的这次导航才算它引起的，
                # 之后用户再刷新/页面自己跳，仍然照记。
                # 按键也要记：搜索框按 Enter 提交后页面会跳转，那不该再录一条「打开 URL」。
                self._pending_click[id(frame)] = time.time()
            self._renumber()
            no = step['no']
        # 徽标要读计数结果，`_count` 已经算完；这里排进队列，避免在锁里做 Playwright 调用。
        self._schedule_badge(frame, status, kind, target.get('alias'), no)
        self._schedule_hud()

    # ---- 插入前验证（只在录制线程里跑，直接读当前页面）----

    def _describe_table_now(self, alias):
        """读「拾取的那一格」所在的表。

        用录制时那一格自己的 css 去找 —— 它是 cssPath 生成的完整路径，在当前文档里
        唯一；比按别名重算定位可靠（重算会挑语义候选，命中的可能是同一列的别的格）。
        """
        target, frame = self._find_target_with_frame(alias)
        if target is None:
            raise RecordingError('没有名为 %r 的元素' % alias)
        page = self._page_of(frame) or self._current_page()
        if page is None:
            raise RecordingError('浏览器里没有可用的页面')
        frame = frame if self._page_of(frame) is not None else self._text_frame(page)
        snap = target.get('snap') or {}
        info = table_probe.describe(frame, snap.get('css') or '')
        info['alias'] = alias
        info['page_index'] = self._page_index(page)
        meta = target.get('page') or {}
        info['route'] = meta.get('route') or ''
        info['title'] = meta.get('title') or ''
        return info

    def _page_at(self, index):
        """按录制时记下的页序号取页面；取不到就退回「用户此刻在看的那一页」。"""
        try:
            pages = self._context.pages
            if isinstance(index, int) and 0 <= index < len(pages):
                return pages[index]
        except Exception:
            pass
        return self._current_page()

    def _verify_now(self, intent):
        """在当前页面上判断这条断言此刻是否成立。

        只回答「现在」：不等待、不重跑流程。所以 false 不代表脚本一定失败——
        断言插在点击之后时，当前页面可能还没走到那一步。
        """
        kind = intent.get('type')
        # 两值比较的右值可以是另一个变量，那种情况下这一步根本没有元素。必须在解析
        # 目标之前分出去，否则会拿 None 去查别名，报「没有名为 None 的元素」。
        if kind == 'values_match':
            return self._verify_values(intent)
        # 行断言没有目标别名：它要的是「表格在哪」。表格信息里带着拾取时的别名，
        # 用它回到原来的 frame；别名被删了才退回按页序号找。
        if kind == 'row_match':
            table = intent.get('table') or {}
            _, frame = self._find_target_with_frame(table.get('alias'))
            page = self._page_of(frame) or self._page_at(table.get('page_index'))
            if page is None:
                raise RecordingError('浏览器里没有可用的页面')
            frame = frame if self._page_of(frame) is not None else self._text_frame(page)
            return verify.check(frame, None, intent)
        target, frame = self._find_target_with_frame(intent.get('target'))
        page = self._page_of(frame) or self._current_page()
        if page is None:
            raise RecordingError('浏览器里没有可用的页面')
        # 这几类断言没有目标元素：两个看整页文字，一个看地址。
        if kind in ('page_text_contains', 'page_text_not_contains', 'url_contains'):
            return verify.check(self._text_frame(page), None, intent)
        if target is None:
            raise RecordingError('没有名为 %r 的元素' % intent.get('target'))
        # frame 已经随着页面导航失效时退回当前页，至少给个「找不到」而不是抛异常。
        frame = frame if self._page_of(frame) is not None else None
        return verify.check(frame or self._text_frame(page), target, intent)

    def _verify_values(self, intent):
        """两值比较的预演：按各自的「提取变量」规则把两边的值现在读一遍，再按回放
        同一套口径判一次。

        录制阶段变量本来没有值——capture 存的是「取第几个数字」这条规则，所以预演
        只能把规则重跑一遍。结论仍然是「此刻」：元素来自流程前面另一页、当前页面上
        已经没有它时，明确说预演不了，不拿别的数字凑一个看起来正常的结论。
        """
        left_name = (intent.get('left_var') or '').strip()
        left_element = intent.get('left_element') or None
        if left_element:
            # 草稿里直接拾的一侧：变量还没建出来，只有别名和「取第几个」。
            left_value = self._preview_element(left_element)
            left_label = left_element['target']
        else:
            left_value = self._preview_var(left_name)
            left_label = left_name
        right_var = (intent.get('right_var') or '').strip()
        right_element = intent.get('right_element') or None
        right_const = intent.get('right_const')
        if right_var:
            right_value = self._preview_var(right_var)
            right_label = right_var
            note = ('两边都是变量，各自按「提取变量」的规则当场读了一次；'
                    '回放时是另一套页面数据，数字会随页面变')
        elif right_const is not None:
            # 常量是写死的，预演和回放读的是同一个值，这里是整条断言里唯一不随页面变的一半。
            right_value = right_const
            right_label = '常量 %s' % right_const
            note = ('右边是你手写的常量，不随页面变；左边按「提取变量」的规则当场读了一次')
        elif right_element:
            right_value = self._preview_element(right_element)
            right_label = right_element['target']
            note = ('两边都直接读页面上的数字，插入时会自动补两条「提取变量」；'
                    '回放时数字随页面变，比的是同一次运行里的两处')
        else:
            target, frame = self._target_on_live_page(intent.get('target'))
            right_value, _ = verify.element_value(frame, target)
            right_label = target.get('alias') or '右边元素'
            note = ('右边读的是整段文字，和变量里归一化过的数字全等比较基本不成立；'
                    '要跟其中的数字比，先对它加一步「提取变量」')
        try:
            ok, shown = values.compare(left_value, right_value,
                                       intent.get('op') or 'equal',
                                       intent.get('compare') or 'auto')
        except values.CompareError as exc:
            # 和回放同一条规则：要求按数字比但有一边不是数字，是写法问题不是页面问题。
            raise verify.VerifyError(str(exc)) from exc
        return verify.values_match_result(intent, ok, left_label, shown[0],
                                          right_label, shown[1], note=note)

    def _preview_element(self, element):
        """草稿里「元素 + 取第几个数字」那一侧：当场按规则读一次。"""
        target, frame = self._target_on_live_page(element.get('target'))
        value, _, _ = verify.capture_value(frame, target, element.get('mode'),
                                           int(element.get('nth') or 1))
        return value

    def _preview_var(self, name):
        """把一个变量按它那一步的提取规则，在当前页面上算出来。"""
        step = None
        for s in self._steps:
            conf = s.get('capture') or {}
            if s.get('type') == 'capture' and (conf.get('var') or '').strip() == name:
                # 同名变量本该唯一（插入时就挡了）；真重复时以最后一步为准，和回放
                # 边走边覆盖的语义一致。
                step = s
        if step is None:
            raise verify.VerifyError('变量 %s 没有对应的「提取变量」步骤，预演不了' % name)
        if not step.get('target'):
            raise verify.VerifyError('第 %s 步「提取变量」没有元素，预演不了' % step.get('no'))
        conf = step.get('capture') or {}
        value, _, _ = verify.capture_value(
            self._frame_for_step(step), step.get('target'),
            conf.get('mode'), int(conf.get('nth') or 1))
        return value

    def _target_on_live_page(self, alias):
        """在「此刻能读的页面」上还原一个目标；找不到就明确报错，不要退化成空值。"""
        target, frame = self._find_target_with_frame(alias)
        page = self._page_of(frame) or self._current_page()
        if page is None:
            raise RecordingError('浏览器里没有可用的页面')
        if target is None:
            raise RecordingError('没有名为 %r 的元素' % alias)
        return target, (frame if self._page_of(frame) is not None else self._text_frame(page))

    def _frame_for_step(self, step):
        """这一步的元素该在哪读：优先它录制时所在的 frame，失效了退回它所在的那一页。

        提取变量的元素未必在当前这一页（例如它录在购物车页，用户此刻停在下单页），
        所以按步骤记下的页序号找，而不是「用户正在看的那一页」。
        """
        frame = step.get('_frame')
        page = self._page_of(frame) or self._page_at(step.get('page_index'))
        if page is None:
            raise RecordingError('浏览器里没有可用的页面')
        return frame if self._page_of(frame) is not None else self._text_frame(page)

    @staticmethod
    def _page_of(frame):
        if frame is None:
            return None
        try:
            return None if frame.is_detached() else frame.page
        except Exception:
            return None

    def _current_page(self):
        """用户此刻在看的页面：最近打开的那个（面板是独立 context，不在这里面）。"""
        try:
            pages = [p for p in self._context.pages if not p.is_closed()]
        except Exception:
            return None
        return pages[-1] if pages else None

    def _text_frame(self, page):
        """「整个页面的文字」落在哪个 frame：普通模式是顶层文档，嵌入模式是被测 iframe。"""
        try:
            for frame in page.frames:
                if frame is not page.main_frame and self._is_app_frame(frame):
                    return frame
            return page.main_frame
        except Exception:
            return page.main_frame

    def _revalidate_all(self):
        """把每个目标按当前页面重数一遍。

        **目前没有自动调用方**：停止录制不再走这里（见 stop 命令处的说明）——
        它会把「此刻不在页面上」写成 0 命中和 ambiguous，把弹窗里的定位改坏。
        保留这份实现，是因为它仍是唯一一处「全部目标重新计数」的代码，
        将来要做「手动复核 / 生成前预检」可以直接复用；复用时务必先处理全 0 的情况。
        """
        # 同一个目标可能被多个步骤引用（例如点击后又被断言引用），只能按目标去重；
        # 并且必须用记录它的那个框架重新计数，否则会把主定位误清空。
        with self._lock:
            owners = {}
            for step in self._steps:
                target, frame = step.get('target'), step.get('_frame')
                if target is not None and frame is not None:
                    owners.setdefault(id(target), (target, frame, step.get('_doc')))
            for pick in self._picks:
                owners.setdefault(id(pick['target']), (pick['target'], pick['_frame'], pick.get('_doc')))
        for target, frame, doc in owners.values():
            # 录制时在别的页面上（登录页 → 登录成功后）：旧元素已经随旧页面销毁，
            # 不能拿当前页面重算。否则所有 count 变 0，界面会把「页面翻走了」误报成
            # 「不唯一 / 找不到」，生成也会被拦。保留录制时的 candidates / primary /
            # status，只标 page_gone，让界面提示「未复核，生成请回放确认」。
            if not self._same_page(doc, frame):
                with self._lock:
                    target['page_gone'] = True
                continue
            previous_primary = target.get('primary')
            previous = previous_primary['desc'] if previous_primary else None
            # index 是录制那一刻算的，复核时元素上的临时标记早就没了，
            # 按 desc 把旧 index 带过来，别让复核把降级定位的信息洗掉。
            kept_index = {c['desc']: c.get('index') for c in (target.get('candidates') or [])}
            counted = self._count(frame, build_specs(target['snap']))
            # 行锚点是录制时用「目标元素上的临时标记」试出来的，复核时标记早就没了，重建不出来。
            # 直接把录制时那几条搬过来重数：还能唯一命中就留着，不能就丢弃（说明这一行变了）。
            for item in [c for c in (target.get('candidates') or [])
                         if c['kind'] in ('row_scoped', 'rf_row_scoped')]:
                try:
                    if build_locator(frame, item['spec']).count() == 1:
                        counted.append({'kind': item['kind'], 'desc': item['desc'], 'count': 1,
                                        'relation': 'self', 'spec': item['spec']})
                except Exception:
                    pass
            for item in counted:
                kept = kept_index.get(item['desc'])
                if kept is None:
                    continue
                item['index'] = kept
                n = item.get('count')
                # 元素变少了（列表被删了几行）：用户选的序号已经不存在。
                # 保留它而不是静默改回第一个——静默会点到别的元素，比报错更糟；
                # 标出来让界面提示「你选的第 3 个现在只有 2 个」。
                if isinstance(n, int) and n > 0 and kept >= n:
                    item['index_invalid'] = True
            primary, ordered = rank(counted)
            if target.get('unverified'):
                # 录制当场就没数到（页面跳走了），复核同样数不到是正常的，保留降级主定位；
                # 否则这里会把 primary 清空，生成时又变成「元素已找不到」。
                primary = vanished_primary(ordered) or target.get('primary')
                if primary is not None:
                    primary = dict(primary, count=0)
            with self._lock:
                target.pop('page_gone', None)
                target['candidates'] = ordered
                target['primary'] = primary
                # 没核实过的定位不能报成 unique：界面上要能看出「这条要回放确认」。
                target['status'] = ('stale' if target.get('unverified')
                                    else stale_check(previous, primary, previous_primary))
                # 用户手动指定的那个元素同样要复核：选的是第 3 个，现在只剩 2 个。
                chosen = target.get('chosen')
                if chosen:
                    match = next((c for c in ordered if c['desc'] == chosen.get('desc')), None)
                    count = match.get('count') if match else None
                    if isinstance(count, int) and count > 0 and chosen.get('index', 0) >= count:
                        chosen['index_invalid'] = True
                    else:
                        chosen.pop('index_invalid', None)
