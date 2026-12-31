"""Robot 调试执行的子进程侧闸门。

**文件名必须是 RfDebugListener.py，且和下面的类名完全一致。** robot 加载
`--listener xxx.py` 时按文件名去找模块里的同名属性，对不上就退回整个模块，
然后报一句「Listener 没有 ROBOT_LISTENER_API_VERSION」——那个报错和真正的原因
毫无关系，所以这个文件不能改回 snake_case。

这个文件**必须自包含**：它以 `--listener` 的形式被 robot 子进程加载，跑在目标项目
自己的 Python 环境里（比如 Python 3.9 + Robot 3.1.2），不能 import 本项目的任何模块。

它做四件事：

1. 只把**顶层步骤**算作一步。Robot 的 listener 会把自定义关键字内部的调用也报上来，
   不按深度过滤的话，`登录网管` 一步会膨胀成十几步，对不上源码。
2. 每一步执行前在这里阻塞，等父进程写的 `control.json`。这就是「暂停 / 单步 / 继续」。
3. 顺便把**调用栈**上报出去（只用于显示，不影响闸门）：父进程据此把
   `*** Keywords ***` 里的当前行高亮出来，「这一步里面跑到哪一行」才看得见。
4. 步骤失败时同样阻塞，且**不返回**——用例没结束，`Suite Teardown    Close Browser`
   就不会执行，浏览器窗口留着给人查现场。这是这个功能最主要的价值。
5. 前置/后置执行期间聚合记录内部失败（含被 Run Keyword And Ignore Error 吞掉的子调用），
   结束阶段时写入 `state.stage_trace`，供失败后的 AI 分析追查「前置为什么没成功」。

为什么用文件而不是 HTTP：Flask 那个进程正在等 robot 结束，listener 又反过来请求它，
一旦哪边单线程就是死锁。文件是单向的，没有这种耦合，代价只是 60ms 的轮询延迟。

Robot 3.1.2 的 listener v2 **拿不到行号**（attrs 里只有 kwname/libname/args/doc/status…，
`lineno` 和 `source` 是 3.2 之后才有的）。所以这里只上报「第几步」，行号由父进程
预先解析源码、按顺序对齐得出。
"""
import json
import os
import re
import time
import uuid

STATE_FILE = 'state.json'
CONTROL_FILE = 'control.json'
PROBE_FILE = 'probe.json'
PICK_FILE = 'pick.json'
PICK_SPECS_FILE = 'pick_specs.json'
AI_QUERY_FILE = 'ai_query.json'
AI_QUERY_RESULT_FILE = 'ai_query_result.json'
# 终态：调试页只在状态变了且落在这些值里时补写结束时间/总耗时。
TERMINAL_STATUSES = ('done', 'failed', 'stopped', 'timeout', 'error')
# 步骤截图：每步开始前（闸门放行后、真正执行前）截一张「上一步完成后的稳定画面」，
# 按已完成步号命名，环形保留最近几张。失败步本身仍由 SeleniumLibrary 的失败截图
# （rf-0/selenium-screenshot-*.png）负责；这里补的是「失败前几步页面长什么样」。
SHOT_DIR = 'shots'
STEP_SHOT_KEEP = 5
# 截前等待秒数：上一步若触发了异步出现的提示（setTimeout 后弹的 toast/snackbar），
# 立刻截会只有空页面。实测 150~300ms 延迟的提示在 0.25s 仍截不到、0.3s 能稳定截到，
# 所以取 0.3s；只在调试路径的步骤开始前发生，不影响普通批量执行。
STEP_SHOT_SETTLE = 0.3
# 探测结果只给最近几个命中：N 很大时全给会把 probe.json / 提示词撑爆。
PROBE_MAX_MATCHES = 5
# 失败瞬间自己留一张截图到 debug/shots/failure.png：项目可能把 SeleniumLibrary 的
# screenshot_root_directory 指到 ./screenshots/，失败图不一定落在 rf-0/ 下。
FAILURE_SHOT_FILE = 'failure.png'
# 页面提示（toast/snackbar/alert）最多留这么多条，避免提示词和 probe.json 膨胀。
TOAST_MAX = 20
# 接口请求摘要：最多留最近 10 条 XHR/fetch，响应正文只截前 300 字。
NETWORK_MAX = 10
NETWORK_BODY_CHARS = 300
# 调试期间每进入一个关键字记一笔时间线，用来把 toast 的时间戳对应到当时步骤/关键字。
TIMELINE_MAX = 500
# 前置/后置调用摘要：只留最近几个阶段、每个阶段最多几类失败，避免 state.json 被循环刷爆。
STAGE_TRACE_MAX_BLOCKS = 4
STAGE_TRACE_MAX_ISSUES = 20
STAGE_TRACE_PATH_ITEMS = 12
STAGE_TRACE_MESSAGE_CHARS = 300
# 步骤失败的报错原文上限：实测 Selenium 最长 574 字，
# 放 4000 既能完整显示又不怕极端消息把状态文件撑爆。
ERROR_TEXT_MAX = 4000
# 这些 BuiltIn 关键字会把子调用的失败吞掉、让外层继续跑；摘要里标出来，AI 才知道不是没发生。
STAGE_SWALLOWERS = ('run keyword and ignore error', 'run keyword and return status')
# 60ms 足够跟上人手点击，又不至于把 CPU 烧起来（一次调试通常几十步）。
POLL_SECONDS = 0.06
# 单步之间不应该有可见的停顿：用户点「单步」就是要「走一步然后停」。
MAX_WAIT_SECONDS = 3600
# 这些报错说明浏览器窗口已经没了（用户手关、崩溃、休眠断开）：现场什么都不剩，
# 再在闸门上等「继续」只会让 robot 进程和运行记录一起僵在「执行中」。
BROWSER_GONE_MARKS = (
    'invalid session id',
    'session deleted as the browser has closed',
    'no such window',
    'browser has closed',
    'not connected to devtools',
    'chrome not reachable',
    'target page, context or browser has been closed',
    'disconnected: not connected',
)

# 调试执行时把当前操作的元素滚进视口。SeleniumLibrary 的元素类关键字都会经过
# `_element_finder.find()`，在那一层拿到的是已经解析过变量/多行/封装的真实结果。
# 只在元素没有完整落在视口内时滚，避免每步都来回抖动；只做副作用，不改返回值，
# 任何异常都在 Python 侧吞掉，不能影响用例本身。
SCROLL_JS = r"""
var el = arguments[0];
if (!el) { return false; }
var r = el.getBoundingClientRect();
if (!r || (!r.width && !r.height)) { return false; }
var doc = el.ownerDocument || document;
var win = (doc && doc.defaultView) || window;
if (r.top >= 0 && r.left >= 0 && r.bottom <= win.innerHeight && r.right <= win.innerWidth) {
  return false;
}
try {
  el.scrollIntoView({block: 'center', inline: 'nearest', behavior: 'instant'});
} catch (e) {
  try { el.scrollIntoView(); } catch (e2) { return false; }
}
return true;
"""

# 失败瞬间探测原定位：在页面内按定位策略重新数元素，并给出每个命中的状态。
# 只读页面、不改页面；元素统计不经过 Selenium find_elements，避免撞上隐式等待
# （定位没命中时 find_elements 会白等 10 秒）。
PROBE_JS = r"""
var strategy = arguments[0];
var value = arguments[1];
var maxMatches = arguments[2];
var nodes = [];
try {
  if (strategy === 'xpath') {
    var snap = document.evaluate(value, document, null,
      XPathResult.ORDERED_NODE_SNAPSHOT_TYPE, null);
    for (var i = 0; i < snap.snapshotLength; i++) {
      nodes.push(snap.snapshotItem(i));
    }
  } else if (strategy === 'css') {
    nodes = Array.prototype.slice.call(document.querySelectorAll(value));
  } else if (strategy === 'id') {
    var byId = document.getElementById(value);
    if (byId) nodes.push(byId);
  } else if (strategy === 'name') {
    nodes = Array.prototype.slice.call(document.getElementsByName(value));
  } else if (strategy === 'class') {
    nodes = Array.prototype.slice.call(document.getElementsByClassName(value));
  } else if (strategy === 'tag') {
    nodes = Array.prototype.slice.call(document.getElementsByTagName(value));
  } else if (strategy === 'link' || strategy === 'partial link') {
    var links = document.getElementsByTagName('a');
    var needle = String(value || '').replace(/^\s+|\s+$/g, '');
    for (var k = 0; k < links.length; k++) {
      var anchor = (links[k].innerText || links[k].textContent || '').replace(/^\s+|\s+$/g, '');
      if (strategy === 'link' ? anchor === needle : anchor.indexOf(needle) !== -1) {
        nodes.push(links[k]);
      }
    }
  } else {
    return {error: 'unsupported strategy: ' + strategy};
  }
} catch (e) {
  return {error: String(e)};
}
function _acDetail(el) {
  var rect = el.getBoundingClientRect();
  var style = window.getComputedStyle(el);
  // 与 Selenium 的 is_displayed 同口径：宽高都要 > 0，display/visibility 正常，
  // 且自身及祖先的 opacity 不为 0。Vuetify / MDC 的原生 checkbox/radio 就是
  // opacity:0 隐藏的，Playwright 认它可见，Selenium 判不可见。
  var opacity = 1;
  for (var cur = el; cur && cur.nodeType === 1; cur = cur.parentElement) {
    var os = window.getComputedStyle(cur).opacity;
    if (os !== '') opacity *= parseFloat(os);
    if (opacity === 0) break;
  }
  var visible = rect.width > 0 && rect.height > 0
    && style.visibility !== 'hidden' && style.display !== 'none' && opacity !== 0;
  var covered = null;
  var coveredBy = '';
  if (visible) {
    var cx = rect.left + rect.width / 2;
    var cy = rect.top + rect.height / 2;
    if (cx >= 0 && cy >= 0 && cx <= window.innerWidth && cy <= window.innerHeight) {
      var top = document.elementFromPoint(cx, cy);
      covered = !(top === el || el.contains(top));
      if (covered && top) {
        coveredBy = String(top.tagName || '').toLowerCase() + (top.id ? '#' + top.id : '');
      }
    }
  }
  var raw = el.innerText || el.textContent || '';
  var text = String(raw).replace(/\s+/g, ' ').replace(/^\s+|\s+$/g, '').slice(0, 160);
  var name = el.getAttribute('aria-label') || el.getAttribute('title')
    || el.getAttribute('name') || '';
  return {
    tag: String(el.tagName || '').toLowerCase(),
    id: String(el.id || ''),
    text: text,
    role: String(el.getAttribute('role') || ''),
    name: String(name || ''),
    visible: !!visible,
    enabled: !el.disabled,
    covered: covered,
    covered_by: coveredBy
  };
}
var matches = [];
for (var m = 0; m < nodes.length && m < maxMatches; m++) {
  matches.push(_acDetail(nodes[m]));
}
return {count: nodes.length, matches: matches,
        page: {url: location.href, title: document.title}};
"""

# AI 只读页面查询（调试失败、闸门停住时由父进程的 AI 分析触发）：
# 只查页面，不点击、不输入、不跳转。find 按可见文字/tag/role 找元素并带回快照
# （候选定位由父进程用 locators.py 生成，listener 自己 import 不到项目代码）；
# check 复用 PROBE_JS 数一条定位的命中数、可见性与遮挡。
AI_FIND_JS = r"""
var filter = arguments[0] || {};
var needle = String(filter.text || '').replace(/\s+/g, ' ').replace(/^\s+|\s+$/g, '').toLowerCase();
var tagWanted = String(filter.tag || '').toLowerCase();
var roleWanted = String(filter.role || '').toLowerCase();
var visibleOnly = filter.visible_only !== false;
var interactiveOnly = !!filter.interactive_only;
var limit = Math.max(1, Math.min(30, Number(filter.limit) || 12));
function clean(s) { return String(s || '').replace(/\s+/g, ' ').replace(/^\s+|\s+$/g, ''); }
function cssPathOf(el) {
  var parts = [];
  var cur = el;
  var depth = 0;
  while (cur && cur.nodeType === 1 && depth < 8) {
    if (cur.id) { parts.unshift('#' + cur.id); break; }
    var tag = String(cur.tagName || '').toLowerCase();
    var idx = 1;
    var sib = cur;
    while ((sib = sib.previousElementSibling)) { if (sib.tagName === cur.tagName) idx++; }
    parts.unshift(tag + ':nth-of-type(' + idx + ')');
    cur = cur.parentElement;
    depth++;
  }
  return parts.join(' > ');
}
function detailOf(el, text, flat) {
  var tag = String(el.tagName || '').toLowerCase();
  var rect = el.getBoundingClientRect();
  var style = window.getComputedStyle(el);
  var visible = (rect.width > 0 || rect.height > 0) && style.display !== 'none' && style.visibility !== 'hidden' && style.opacity !== '0';
  var aria = el.getAttribute('aria-label') || '';
  var ph = el.getAttribute('placeholder') || '';
  var ttl = el.getAttribute('title') || '';
  var roleAttr = el.getAttribute('role') || '';
  var covered = null;
  var coveredBy = '';
  if (visible) {
    var cx = rect.left + rect.width / 2;
    var cy = rect.top + rect.height / 2;
    if (cx >= 0 && cy >= 0 && cx <= window.innerWidth && cy <= window.innerHeight) {
      var top = document.elementFromPoint(cx, cy);
      covered = !(top === el || el.contains(top));
      if (covered && top) coveredBy = String(top.tagName || '').toLowerCase() + (top.id ? '#' + top.id : '');
    }
  }
  var clickable = false;
  try { clickable = style.cursor === 'pointer'; } catch (e) {}
  if (['a', 'button', 'select', 'textarea', 'option'].indexOf(tag) !== -1) clickable = true;
  if (tag === 'input' && String(el.getAttribute('type') || '').toLowerCase() !== 'hidden') clickable = true;
  if (roleAttr && ['button', 'link', 'option', 'menuitem', 'tab', 'checkbox', 'radio', 'switch'].indexOf(roleAttr) !== -1) clickable = true;
  var cls = '';
  try { cls = String(el.getAttribute('class') || '').slice(0, 240); } catch (e) {}
  var noText = (tag === 'input' || tag === 'textarea' || tag === 'select');
  var snap = {
    tag: tag,
    type: el.getAttribute('type'),
    role: roleAttr,
    role_attr: roleAttr,
    name: (aria || ttl || (noText ? '' : text)).slice(0, 80) || null,
    aria_label: aria || null,
    placeholder: ph || null,
    testid: el.getAttribute('data-testid') || null,
    text: text.slice(0, 80) || null,
    text_flat: flat.slice(0, 80) || null,
    id: el.id || null,
    attr_name: el.getAttribute('name') || null,
    class_raw: cls || null,
    css: cssPathOf(el),
    css_stable: el.id ? ('#' + el.id) : '',
    _doc_url: location.href,
    _doc_title: document.title,
    _vw: window.innerWidth,
    _vh: window.innerHeight
  };
  return {
    tag: tag,
    text: text.slice(0, 80),
    text_len: text.length,
    role: roleAttr,
    id: el.id || '',
    attr_name: el.getAttribute('name') || '',
    aria_label: aria,
    placeholder: ph,
    title: ttl,
    testid: el.getAttribute('data-testid') || '',
    class_raw: cls,
    type: el.getAttribute('type') || '',
    visible: !!visible,
    covered: covered,
    covered_by: coveredBy,
    clickable: clickable,
    rect: {x: Math.round(rect.left), y: Math.round(rect.top), w: Math.round(rect.width), h: Math.round(rect.height)},
    snap: snap
  };
}
var nodes = document.querySelectorAll('*');
var found = [];
for (var i = 0; i < nodes.length && found.length < 400; i++) {
  var el = nodes[i];
  var tag = String(el.tagName || '').toLowerCase();
  if (tag === 'script' || tag === 'style' || tag === 'noscript' || tag === 'meta' || tag === 'link' || tag === 'head' || tag === 'html' || tag === 'body') continue;
  if (tagWanted && tag !== tagWanted) continue;
  if (roleWanted && String(el.getAttribute('role') || '').toLowerCase() !== roleWanted) continue;
  var flat = clean(el.textContent || '');
  var aria = el.getAttribute('aria-label') || '';
  var ph = el.getAttribute('placeholder') || '';
  var ttl = el.getAttribute('title') || '';
  var hay = (flat + ' ' + aria + ' ' + ph + ' ' + ttl).toLowerCase();
  if (needle && hay.indexOf(needle) === -1) continue;
  if (needle && flat.length > needle.length + 60) continue;
  var text = clean(el.innerText || '');
  var d = detailOf(el, text, flat);
  if (visibleOnly && !d.visible) continue;
  if (interactiveOnly && !d.clickable) continue;
  found.push(d);
}
found.sort(function (a, b) {
  var at = (a.text.toLowerCase() === needle) ? 0 : 1;
  var bt = (b.text.toLowerCase() === needle) ? 0 : 1;
  if (at !== bt) return at - bt;
  var ac = a.clickable ? 0 : 1;
  var bc = b.clickable ? 0 : 1;
  if (ac !== bc) return ac - bc;
  var av = a.visible ? 0 : 1;
  var bv = b.visible ? 0 : 1;
  if (av !== bv) return av - bv;
  if (a.text.length !== b.text.length) return a.text.length - b.text.length;
  return (a.rect.w * a.rect.h) - (b.rect.w * b.rect.h);
});
var out = found.slice(0, limit);
return {total: found.length, items: out, page: {url: location.href, title: document.title}};
"""

# 调试现场拾取定位：逐条候选在当前页面里数命中数，并判断命中元素与目标的
# 关系（self / ancestor / descendant / other / gone）。目标由 recorder.js 打的
# data-autocase-target 标记认出（和录制侧 FIND_INDEX_JS 同一口径）。
PICK_COUNT_JS = r"""
var specs = arguments[0];
var mark = arguments[1];
var attr = 'data-autocase-target';
var target = mark ? document.querySelector('[' + attr + '="' + mark + '"]') : null;
var out = [];
for (var i = 0; i < specs.length; i++) {
  var spec = specs[i];
  var nodes = [];
  try {
    if (spec.strategy === 'xpath') {
      var snap = document.evaluate(spec.value, document, null,
        XPathResult.ORDERED_NODE_SNAPSHOT_TYPE, null);
      for (var k = 0; k < snap.snapshotLength; k++) {
        nodes.push(snap.snapshotItem(k));
      }
    } else if (spec.strategy === 'css') {
      nodes = Array.prototype.slice.call(document.querySelectorAll(spec.value));
    }
  } catch (e) {
    out.push({kind: spec.kind, desc: spec.desc, count: -1, error: String(e)});
    continue;
  }
  var count = nodes.length;
  var relation = null;
  var index = null;
  if (mark && !target) {
    relation = 'gone';
  } else if (mark) {
    var at = nodes.indexOf(target);
    if (at >= 0) { relation = 'self'; index = count > 1 ? at : null; }
    else {
      for (var a = 0; a < count; a++) {
        if (nodes[a].contains && nodes[a].contains(target)) { relation = 'ancestor'; index = a; break; }
      }
      if (!relation) {
        for (var d = 0; d < count; d++) {
          if (target.contains && target.contains(nodes[d])) { relation = 'descendant'; index = d; break; }
        }
      }
      if (!relation) { relation = 'other'; }
    }
  }
  // 多命中时把前几个匹配压缩成一行摘要，给界面上的序号下拉框看：
  // 光有「第 3 个」没法选，得知道第 1、2、3 个分别是什么。
  var items = [];
  if (count > 1) {
    for (var m = 0; m < count && m < 12; m++) {
      var el = nodes[m];
      var row = el.closest ? el.closest('tr, li, [role=row], [role=listitem], dd, article') : null;
      items.push({
        index: m,
        tag: String(el.tagName || '').toLowerCase(),
        text: String((el.innerText || el.textContent || '')).replace(/\s+/g, ' ').trim().slice(0, 60),
        row: row ? String(row.innerText || '').replace(/\s+/g, ' ').trim().slice(0, 120) : null,
        visible: !!(el.getClientRects && el.getClientRects().length),
      });
    }
  }
  out.push({kind: spec.kind, desc: spec.desc, count: count, relation: relation, index: index,
            items: items});
}
return out;
"""

# 拾取结果的页面摘要：元素长什么样、可不可见。用目标标记找元素，找不到返回 null。
PICK_DETAIL_JS = r"""
var mark = arguments[0];
if (!mark) { return null; }
var el = document.querySelector('[data-autocase-target="' + mark + '"]');
if (!el) { return null; }
var r = el.getBoundingClientRect();
var st = window.getComputedStyle(el);
var visible = (r.width > 0 || r.height > 0) && st.visibility !== 'hidden' && st.display !== 'none';
return {visible: !!visible, width: Math.round(r.width), height: Math.round(r.height)};
"""

# 注入 recorder.js 时的引导：不装录制面板（HUD），只开拾取层。点击后结果先存到
# window 上等 Python 侧来取；Esc 或再次关闭拾取时记取消标记。
PICK_BOOT_JS = r"""
(function () {
  window.__AUTOCASE_HUD_PANEL = false;
  if (window.__autocase_pick_result) { try { delete window.__autocase_pick_result; } catch (e) {} }
  window.__autocase_pick_cancel = false;
  window.__pwEmit = function (raw) {
    var data = null;
    try { data = JSON.parse(raw); } catch (e) { return; }
    if (!data || data.type !== 'pick') { return; }
    window.__autocase_pick_result = data.snap || null;
    try { window.__pwSetPick(false); } catch (e) {}
  };
  window.__pwHudAction = function (action) {
    if (action === 'pick-off') {
      window.__autocase_pick_cancel = true;
      try { window.__pwSetPick(false); } catch (e) {}
    }
  };
})();
"""

PICK_ON_JS = r"""
if (typeof window.__pwSetPaused === 'function') { window.__pwSetPaused(true); }
if (typeof window.__pwSetPick === 'function') { window.__pwSetPick(true); }
return !!window.__pwRecorderInstalled;
"""

PICK_OFF_JS = r"""
try { if (typeof window.__pwSetPick === 'function') { window.__pwSetPick(false); } } catch (e) {}
return true;
"""

PICK_FETCH_JS = r"""
var result = window.__autocase_pick_result || null;
var cancelled = !!window.__autocase_pick_cancel;
if (result || cancelled) {
  window.__autocase_pick_result = null;
  window.__autocase_pick_cancel = false;
}
return {result: result, cancelled: cancelled,
        installed: !!window.__pwRecorderInstalled && typeof window.__pwSetPick === 'function'};
"""

PICK_CLEAR_MARK_JS = (
    "document.querySelectorAll('[data-autocase-target]')"
    ".forEach(function (el) { el.removeAttribute('data-autocase-target'); }); return true;"
)

# 悬停预览：调试栏里鼠标停在一条定位候选上时，在被测页面上用红框圈出这条定位
# 第一个命中的元素（「这条定位到底会点到谁」）。和拾取层分开：拾取是蓝框跟着鼠标
# 走，这里只按定位画框，不改页面、不滚动、不拦事件。元素不在视口内或当前不可见
# 时在页面顶部贴一条红色提示，而不是把框画到看不见的地方。
PREVIEW_JS = r"""
var strategy = arguments[0];
var value = arguments[1];
var HOST_ID = '__autocase_preview';
var STYLE = ':host { all: initial; }' +
  '.pv-box { position: fixed; box-sizing: border-box; display: none; border: 2px solid #ff3b30;' +
  ' border-radius: 3px; background: rgba(255, 59, 48, .12);' +
  ' box-shadow: 0 0 0 1px rgba(255, 255, 255, .55), 0 0 14px rgba(255, 59, 48, .45);' +
  ' pointer-events: none; }' +
  '.pv-tag { position: fixed; left: 50%; top: 12px; transform: translateX(-50%); display: none;' +
  ' box-sizing: border-box; max-width: 90vw; padding: 5px 12px; border-radius: 999px;' +
  ' background: #ff3b30; color: #fff; font: 500 12px/1.4 -apple-system, BlinkMacSystemFont,' +
  ' "Segoe UI", "Microsoft YaHei", sans-serif; white-space: nowrap; overflow: hidden;' +
  ' text-overflow: ellipsis; box-shadow: 0 6px 18px rgba(0, 0, 0, .28); pointer-events: none; }';
function pvClear() {
  var old = document.getElementById(HOST_ID);
  if (old && old.parentNode) { old.parentNode.removeChild(old); }
}
var nodes = [];
try {
  if (strategy === 'xpath') {
    var snap = document.evaluate(value, document, null,
      XPathResult.ORDERED_NODE_SNAPSHOT_TYPE, null);
    for (var i = 0; i < snap.snapshotLength; i++) {
      nodes.push(snap.snapshotItem(i));
    }
  } else if (strategy === 'css') {
    nodes = Array.prototype.slice.call(document.querySelectorAll(value));
  } else if (strategy === 'id') {
    var byId = document.getElementById(value);
    if (byId) nodes.push(byId);
  } else if (strategy === 'name') {
    nodes = Array.prototype.slice.call(document.getElementsByName(value));
  } else if (strategy === 'class') {
    nodes = Array.prototype.slice.call(document.getElementsByClassName(value));
  } else if (strategy === 'tag') {
    nodes = Array.prototype.slice.call(document.getElementsByTagName(value));
  } else if (strategy === 'link' || strategy === 'partial link') {
    var links = document.getElementsByTagName('a');
    var needle = String(value || '').replace(/^\s+|\s+$/g, '');
    for (var k = 0; k < links.length; k++) {
      var anchor = (links[k].innerText || links[k].textContent || '').replace(/^\s+|\s+$/g, '');
      if (strategy === 'link' ? anchor === needle : anchor.indexOf(needle) !== -1) {
        nodes.push(links[k]);
      }
    }
  } else {
    pvClear();
    return {ok: false, error: 'unsupported strategy: ' + strategy};
  }
} catch (e) {
  pvClear();
  return {ok: false, error: String(e)};
}
if (!nodes.length) {
  pvClear();
  return {ok: false, count: 0};
}
var el = nodes[0];
var rect = el.getBoundingClientRect();
var w = Math.round(rect.width);
var h = Math.round(rect.height);
var vw = window.innerWidth || document.documentElement.clientWidth || 0;
var vh = window.innerHeight || document.documentElement.clientHeight || 0;
var host = document.getElementById(HOST_ID);
if (!host) {
  host = document.createElement('div');
  host.id = HOST_ID;
  host.setAttribute('data-autocase-preview', '1');
  host.style.cssText =
    'position:fixed;left:0;top:0;width:0;height:0;z-index:2147483647;pointer-events:none;';
  document.documentElement.appendChild(host);
}
var root = host.shadowRoot || host;
var box = root.querySelector ? root.querySelector('.pv-box') : null;
if (!box) {
  if (host.attachShadow && !host.shadowRoot) {
    try { root = host.attachShadow({mode: 'open'}); } catch (e2) { root = host; }
  }
  var styled = false;
  if ('adoptedStyleSheets' in root && typeof CSSStyleSheet === 'function') {
    try {
      var sheet = new CSSStyleSheet();
      sheet.replaceSync(STYLE);
      root.adoptedStyleSheets = [sheet];
      styled = true;
    } catch (e3) { styled = false; }
  }
  var wrap = document.createElement('div');
  wrap.innerHTML = (styled ? '' : '<style>' + STYLE + '</style>') +
    '<div class="pv-box"></div><div class="pv-tag"></div>';
  root.appendChild(wrap);
  box = root.querySelector('.pv-box');
}
var tag = root.querySelector('.pv-tag');
if (!w || !h) {
  box.style.display = 'none';
  tag.textContent = '定位命中的元素当前不可见';
  tag.style.display = 'block';
  return {ok: true, count: nodes.length, visible: false};
}
var off = '';
if (rect.bottom <= 0) off = '上方';
else if (rect.top >= vh) off = '下方';
else if (rect.right <= 0) off = '左侧';
else if (rect.left >= vw) off = '右侧';
if (off) {
  box.style.display = 'none';
  tag.textContent = '命中的元素不在当前视口内（在' + off + '）';
  tag.style.display = 'block';
  return {ok: true, count: nodes.length, offscreen: off};
}
box.style.display = 'block';
box.style.left = Math.round(rect.left) + 'px';
box.style.top = Math.round(rect.top) + 'px';
box.style.width = w + 'px';
box.style.height = h + 'px';
tag.style.display = 'none';
return {ok: true, count: nodes.length,
        rect: {x: Math.round(rect.left), y: Math.round(rect.top), w: w, h: h}};
"""

PREVIEW_CLEAR_JS = r"""
var host = document.getElementById('__autocase_preview');
if (host && host.parentNode) { host.parentNode.removeChild(host); }
return true;
"""


# 页面提示观察器：注入一次后持续监听新增的 toast/snackbar/alert 节点，
# 把出现的文字记在 window 与 localStorage（跨页面跳转仍保留，同源）。
# 只记录，不改页面；任何异常都不能影响用例执行。
TOAST_INSTALL_JS = r"""
(function () {
  var KEY = '__autocase_toasts';
  var HOOK = '__autocase_toast_hooked';
  var win = window;
  function readStore() {
    var arr = [];
    try {
      var raw = win.localStorage && win.localStorage.getItem(KEY);
      if (raw) { arr = JSON.parse(raw) || []; }
    } catch (e) { arr = []; }
    if ((!arr || !arr.length) && win[KEY]) { arr = win[KEY]; }
    return arr || [];
  }
  function saveStore(arr) {
    win[KEY] = arr;
    try {
      if (win.localStorage) { win.localStorage.setItem(KEY, JSON.stringify(arr)); }
    } catch (e) {}
  }
  var SEL = '.el-message,.el-notification,.el-message-box__message,.ant-message-notice,'
    + '.ant-notification-notice,.v-snackbar,.v-snack__wrapper,.v-snack__content,'
    + '.v-alert,[role="alert"],[role="status"],[class*="toast"],[class*="Toast"],'
    + '[class*="snackbar"],[class*="Snackbar"]';
  function record(el, seenAt) {
    if (!el || el.nodeType !== 1) { return; }
    var text = String(el.innerText || el.textContent || '')
      .replace(/\s+/g, ' ').replace(/^\s+|\s+$/g, '');
    if (!text || text.length > 300) { return; }
    var st = win.getComputedStyle ? win.getComputedStyle(el) : null;
    if (st && (st.display === 'none' || st.visibility === 'hidden' || st.opacity === '0')) {
      return;
    }
    var arr = readStore();
    var ts = seenAt || Date.now();
    var last = arr.length ? arr[arr.length - 1] : null;
    if (last && last.text === text && (ts - (last.ts || 0) < 1500)) { return; }
    arr.push({text: text, ts: ts, cls: String(el.className || '').slice(0, 80)});
    if (arr.length > __TOAST_MAX__) { arr = arr.slice(-__TOAST_MAX__); }
    saveStore(arr);
  }
  function schedule(el) {
    // 入场动画期间 opacity 可能还是 0：隔一会儿多试几次，record 自己会去重。
    // 时间戳记节点刚出现的时刻，不是延迟回调执行的时刻，后面才能对上是哪一步触发的。
    var seenAt = Date.now();
    var delays = [60, 300, 700];
    for (var d = 0; d < delays.length; d++) {
      try {
        (function (node, ms, at) {
          setTimeout(function () { try { record(node, at); } catch (e) {} }, ms);
        })(el, delays[d], seenAt);
      } catch (e) { try { record(el, seenAt); } catch (e2) {} }
    }
  }
  function checkNode(node) {
    if (!node || node.nodeType !== 1) { return; }
    try {
      if (node.matches && node.matches(SEL)) { schedule(node); }
      else if (node.closest && node.closest(SEL)) { schedule(node.closest(SEL)); }
    } catch (e) {}
    try {
      if (node.querySelectorAll) {
        var list = node.querySelectorAll(SEL);
        for (var i = 0; i < list.length && i < 5; i++) { schedule(list[i]); }
      }
    } catch (e) {}
  }
  if (!win[HOOK]) {
    win[HOOK] = true;
    var obs = new MutationObserver(function (muts) {
      try {
        for (var i = 0; i < muts.length; i++) {
          var m = muts[i];
          if (m.type === 'childList') {
            for (var j = 0; j < m.addedNodes.length; j++) { checkNode(m.addedNodes[j]); }
          } else if (m.type === 'characterData' && m.target && m.target.parentElement) {
            checkNode(m.target.parentElement);
          } else if (m.type === 'attributes' && m.target) {
            checkNode(m.target);
          }
        }
      } catch (e) {}
    });
    var start = function () {
      var root = document.body || document.documentElement;
      if (root) {
        obs.observe(root, {childList: true, subtree: true, characterData: true,
                           attributes: true, attributeFilter: ['class', 'style', 'aria-hidden']});
      }
    };
    if (document.body) { start(); }
    else { try { document.addEventListener('DOMContentLoaded', start); } catch (e) {} }
  }
  return true;
})();
"""

TOAST_FETCH_JS = r"""
return (function () {
  var KEY = '__autocase_toasts';
  var win = window;
  var out = [];
  var map = {};
  function add(item) {
    if (!item || !item.text) { return; }
    var key = String(item.ts || 0) + '|' + String(item.text);
    if (map[key]) { return; }
    map[key] = true;
    out.push({text: String(item.text).slice(0, 300), ts: Number(item.ts) || 0,
              cls: String(item.cls || '').slice(0, 80)});
  }
  var arr = [];
  try {
    var raw = win.localStorage && win.localStorage.getItem(KEY);
    if (raw) { arr = JSON.parse(raw) || []; }
  } catch (e) { arr = []; }
  if ((!arr || !arr.length) && win[KEY]) { arr = win[KEY]; }
  for (var i = 0; i < (arr || []).length; i++) { add(arr[i]); }
  return out;
})();
"""

# 接口请求观察器：只 hook XHR/fetch（静态资源不进），把最近的接口调用记在
# window + localStorage（跨页面跳转仍保留，同源），失败时由 probe 取回。
# 不记录请求头/请求体，响应只留截断摘要；URL 与响应里的 token/password 等做掩码。
# 每个调试运行/用例带 token，避免读到上一次调试或上一个用例留下的旧记录。
NET_INSTALL_JS = r"""
(function () {
  var KEY = '__autocase_net';
  var HOOK = '__autocase_net_hooked';
  var RUN = '__NET_TOKEN__';
  var MAX = __NET_MAX__;
  var BODY_MAX = __NET_BODY__;
  var win = window;
  win[HOOK] = RUN;
  win.__autocase_net_run = RUN;
  function currentRun() { return win.__autocase_net_run || RUN; }
  function readStore() {
    var arr = [];
    try {
      var raw = win.localStorage && win.localStorage.getItem(KEY);
      if (raw) { arr = JSON.parse(raw) || []; }
    } catch (e) { arr = []; }
    if ((!arr || !arr.length) && win[KEY]) { arr = win[KEY]; }
    var run = currentRun();
    arr = (arr || []).filter(function (x) { return x && x.run === run; });
    return arr;
  }
  function saveStore(arr) {
    // 多存一些再在读取时合并连续重复的轮询请求，避免 10 条里全是同一个接口的重复调用。
    var STORE_MAX = MAX * 4;
    if (arr.length > STORE_MAX) { arr = arr.slice(-STORE_MAX); }
    win[KEY] = arr;
    try { if (win.localStorage) { win.localStorage.setItem(KEY, JSON.stringify(arr)); } } catch (e) {}
  }
  function maskUrl(raw) {
    var s = String(raw || '');
    try {
      var u = new URL(s, win.location && win.location.href ? win.location.href : undefined);
      var q = [];
      var params = new URLSearchParams(u.search || '');
      params.forEach(function (v, k) {
        if (/token|auth|password|passwd|pwd|secret|cookie|session|signature|^sig$|^key$/i.test(k)) {
          q.push(encodeURIComponent(k) + '=***');
        } else {
          q.push(encodeURIComponent(k) + '=' + encodeURIComponent(String(v).slice(0, 60)));
        }
      });
      var host = u.host ? u.host : '';
      return (host + (u.pathname || '') + (q.length ? '?' + q.join('&') : '')).slice(0, 200);
    } catch (e) { return s.split('#')[0].slice(0, 200); }
  }
  function snippet(text) {
    if (text == null) { return ''; }
    var s = String(text);
    if (!s) { return ''; }
    try {
      s = s.replace(/("(?:[^"]*(?:token|password|passwd|pwd|secret|cookie|authorization)[^"]*)"\s*:\s*)"[^"]*"/gi, '$1"***"');
    } catch (e) {}
    s = s.replace(/\s+/g, ' ');
    if (s.length > BODY_MAX) {
      // 保留头尾：列表类响应开头是数据，错误信息（msg/message）常在末尾。
      var head = Math.max(0, BODY_MAX - 80);
      s = s.slice(0, head) + '…' + s.slice(-70);
    }
    return s;
  }
  function record(entry) {
    try {
      var arr = readStore();
      arr.push(entry);
      saveStore(arr);
    } catch (e) {}
  }
  function update(id, patch) {
    try {
      var arr = readStore();
      for (var i = 0; i < arr.length; i++) {
        if (arr[i] && arr[i].id === id) {
          for (var k in patch) {
            if (Object.prototype.hasOwnProperty.call(patch, k)) { arr[i][k] = patch[k]; }
          }
          saveStore(arr);
          return;
        }
      }
    } catch (e) {}
  }
  var seq = 0;
  function start(method, url) {
    seq += 1;
    var id = String(Date.now()) + '-' + String(seq) + '-' + Math.random().toString(36).slice(2, 6);
    var entry = {
      id: id, run: currentRun(), method: String(method || 'GET').toUpperCase().slice(0, 10),
      url: maskUrl(url), status: 0, ms: null, pending: true, error: '', body: '',
      ts: Date.now()
    };
    record(entry);
    return id;
  }
  if (win.fetch && !win.fetch.__autocase_net__) {
    var origFetch = win.fetch;
    var wrappedFetch = function (input, init) {
      var method = (init && init.method) || (input && input.method) || 'GET';
      var url = (typeof input === 'string') ? input : ((input && input.url) || '');
      var id = start(method, url);
      var started = Date.now();
      var p;
      try { p = origFetch.apply(this, arguments); }
      catch (e) {
        update(id, {pending: false, ms: Date.now() - started, status: 0,
                    error: String((e && e.message) || e).slice(0, 120)});
        throw e;
      }
      return p.then(function (resp) {
        try {
          var status = Number(resp && resp.status) || 0;
          var patch = {status: status, pending: false, ms: Date.now() - started};
          var ct = '';
          try { ct = String((resp.headers && resp.headers.get && resp.headers.get('content-type')) || ''); } catch (e2) {}
          update(id, patch);
          if (resp && resp.clone && /json|text\/plain|javascript/i.test(ct)) {
            resp.clone().text().then(function (text) {
              update(id, {body: snippet(text)});
            }).catch(function () {});
          }
        } catch (e) {
          update(id, {pending: false, ms: Date.now() - started, status: 0});
        }
        return resp;
      }, function (err) {
        update(id, {pending: false, status: 0, ms: Date.now() - started,
                    error: String((err && err.message) || err).slice(0, 120)});
        throw err;
      });
    };
    wrappedFetch.__autocase_net__ = true;
    try { win.fetch = wrappedFetch; } catch (e) {}
  }
  if (win.XMLHttpRequest && win.XMLHttpRequest.prototype) {
    var XP = win.XMLHttpRequest.prototype;
    if (!XP.open.__autocase_net__) {
      var origOpen = XP.open;
      var origSend = XP.send;
      XP.open = function (method, url) {
        try { this.__ac_net = {method: method, url: url}; } catch (e) {}
        return origOpen.apply(this, arguments);
      };
      XP.open.__autocase_net__ = true;
      XP.send = function () {
        var info = this.__ac_net || {};
        var id = start(info.method || 'GET', info.url || '');
        var started = Date.now();
        var xhr = this;
        var done = false;
        function finish() {
          if (done) { return; }
          done = true;
          try {
            var status = Number(xhr.status) || 0;
            var body = '';
            var ct = '';
            try { ct = String((xhr.getResponseHeader && xhr.getResponseHeader('content-type')) || ''); } catch (e) {}
            if (/json|text\/plain|javascript/i.test(ct) && (xhr.responseType === '' || xhr.responseType === 'text')) {
              try { body = snippet(xhr.responseText); } catch (e) {}
            }
            update(id, {status: status, pending: false, ms: Date.now() - started, body: body,
                        error: status === 0 ? '请求失败/被中断' : ''});
          } catch (e) {}
        }
        try {
          xhr.addEventListener('loadend', finish);
          xhr.addEventListener('error', finish);
          xhr.addEventListener('abort', finish);
        } catch (e) {}
        try { return origSend.apply(this, arguments); }
        catch (e) {
          update(id, {pending: false, ms: Date.now() - started, status: 0,
                      error: String((e && e.message) || e).slice(0, 120)});
          throw e;
        }
      };
    }
  }
  return true;
})();
"""

NET_FETCH_JS = r"""
return (function () {
  var KEY = '__autocase_net';
  var RUN = '__NET_TOKEN__';
  var MAX = __NET_MAX__;
  var win = window;
  var arr = [];
  try {
    var raw = win.localStorage && win.localStorage.getItem(KEY);
    if (raw) { arr = JSON.parse(raw) || []; }
  } catch (e) { arr = []; }
  if ((!arr || !arr.length) && win[KEY]) { arr = win[KEY]; }
  arr = (arr || []).filter(function (x) { return x && x.run === RUN; });
  var res = [];
  for (var i = 0; i < arr.length; i++) {
    var it = arr[i] || {};
    var item = {
      method: String(it.method || 'GET').slice(0, 10),
      url: String(it.url || '').slice(0, 200),
      status: Number(it.status) || 0,
      ms: it.ms == null ? null : Number(it.ms),
      pending: !!it.pending,
      error: String(it.error || '').slice(0, 120),
      body: String(it.body || '').slice(0, __NET_BODY__),
      ts: Number(it.ts) || 0
    };
    var prev = res.length ? res[res.length - 1] : null;
    if (prev && !prev.pending && !item.pending && prev.method === item.method &&
        prev.url === item.url && prev.status === item.status && prev.error === item.error) {
      // 连续相同的轮询请求合并成一条，带 repeat 次数，别把最近 10 条占满。
      prev.ms = item.ms;
      prev.ts = item.ts;
      if (item.body) { prev.body = item.body; }
      prev.repeat = (Number(prev.repeat) || 1) + 1;
      continue;
    }
    res.push(item);
  }
  return res.slice(-MAX);
})();
"""

_LOCATOR_PREFIX = re.compile(
    r'^(xpath|css|id|name|class|tag|link|partial[ _]?link|dom|sizzle|jquery)\s*[:=]\s*(.*)$',
    re.I | re.S)
_ASSIGN_RE = re.compile(r'^[$@&]\{[^}]*\}=?$')
_CELL_RE = re.compile(r'\t| {2,}')

# SeleniumLibrary 里「第一个参数就是 locator」的关键字。只有这些才从源码行取
# 第一个参数；其它关键字（Go To / Sleep 等）的第一个参数不是定位，不能瞎探。
SELENIUM_LOCATOR_KEYWORDS = {
    'click element', 'click link', 'click button', 'click image',
    'double click element', 'mouse over', 'focus',
    'input text', 'input password', 'clear element text', 'press keys',
    'select checkbox', 'unselect checkbox',
    'select from list by value', 'select from list by label', 'select from list by index',
    'unselect from list by value', 'unselect from list by label', 'unselect from list by index',
    'element should be visible', 'element should not be visible',
    'element should contain', 'element should not contain',
    'element text should be', 'element text should not be',
    'element should be enabled', 'element should be disabled',
    'element attribute value should be', 'element should be focused',
    'wait until element is visible', 'wait until element is not visible',
    'wait until element contains', 'wait until element does not contain',
    'wait until page contains element', 'wait until page does not contain element',
    'wait until element is enabled', 'wait until element is not enabled',
    'page should contain element', 'page should not contain element',
    'get text', 'get value', 'get element attribute', 'scroll element into view',
    'drag and drop',
}

# 启动准备阶段自动放行的库关键字：浏览器还没起来 / 还在建 options、开页面、设等待。
# 这些步骤停住没有任何页面可看；生成脚本开头固定是这一串（中间可能夹下载目录等自定义库关键字）。
STARTUP_KEYWORDS = {
    'evaluate', 'call method', 'create dictionary', 'create list',
    'ensure download dir',
    'create webdriver', 'open browser',
    'set selenium implicit wait', 'set selenium speed', 'set selenium timeout',
    'maximize browser window', 'set window size', 'set window position',
    'go to', 'go back', 'reload page',
    'comment', 'no operation',
}


def _locator_from_error(message):
    """从 SeleniumLibrary 报错原文里取 locator（运行时解析后的真实值，最准）。

    报错形如 `Element with locator 'xpath://...' not found.`。定位文本自身常带
    单引号（如 `//button[text()='登录']`），所以不能简单地按引号切：先匹配
    「'...' + not found/not visible/...」这一完整结尾，再退到普通引号匹配。
    """
    text = str(message or '')
    if not text:
        return ''
    tail = (r'\s+(?:not\s+(?:found|visible|enabled|clickable|interactable)'
            r'|is\s+not\s+visible|was\s+not\s+found)')
    patterns = (
        re.compile(r"locator\s+'(.*?)'" + tail, re.I | re.S),
        re.compile(r'locator\s+"(.*?)"' + tail, re.I | re.S),
        re.compile(r"locator\s+'([^']+)'", re.I | re.S),
        re.compile(r'locator\s+"([^"]+)"', re.I | re.S),
    )
    for pattern in patterns:
        found = pattern.search(text)
        if found:
            locator = found.group(1).strip()
            if locator:
                return locator
    return ''


def _parse_locator(text):
    """把 SeleniumLibrary 的 locator 拆成 (strategy, value)。

    支持前缀 `xpath:` / `css:` / ...（也接受历史写法 `xpath=`）；没有前缀时
    按 SeleniumLibrary 的约定：`//` 或 `(/` 开头算 xpath，其余算 css。
    dom/sizzle/jquery 依赖插件，这里不探，返回 (None, 原因)。
    """
    raw = str(text or '').strip()
    if not raw:
        return None, '定位为空'
    found = _LOCATOR_PREFIX.match(raw)
    if found:
        name = re.sub(r'[\s_]+', ' ', found.group(1).lower()).strip()
        value = found.group(2)
        if name in ('dom', 'sizzle', 'jquery'):
            return None, '不支持的定位策略 %s' % name
        return name, value
    if raw.startswith(('//', '(/', '(//')):
        return 'xpath', raw
    return 'css', raw


def _read_source_text(path):
    """读脚本源码：只用来解析失败调用行的第一个参数，失败就返回空串。"""
    try:
        with open(path, 'rb') as fh:
            raw = fh.read()
    except OSError:
        return ''
    if raw.startswith(b'\xef\xbb\xbf'):
        return raw.decode('utf-8-sig', errors='replace')
    for encoding in ('utf-8', 'gbk'):
        try:
            return raw.decode(encoding)
        except UnicodeDecodeError:
            continue
    return raw.decode('utf-8', errors='replace')


def _atomic_write(path, data):
    """先写临时文件再 replace。父进程每 300ms 读一次，读到半截 JSON 会直接抛异常。

    **replace 必须重试**：Windows 上目标文件正被读取时，`os.replace` 会抛
    PermissionError（实测：两个读者并发读 + 3000 次替换，失败 2124 次）。父进程
    正好在读 state.json 的那几微秒撞上写入，整次状态更新就被丢掉——丢的要是
    `failed`，界面会永远停在 running，测试也永远等不到失败态。
    """
    tmp = path + '.tmp'
    with open(tmp, 'w', encoding='utf-8') as fh:
        json.dump(data, fh, ensure_ascii=False)
    for attempt in range(8):
        try:
            os.replace(tmp, path)
            return
        except PermissionError:
            time.sleep(0.004 * (attempt + 1))
        except OSError:
            return


def _fmt_ms(ts):
    """毫秒时间戳 → HH:MM:SS，给 AI 材料里对齐提示和步骤用。"""
    try:
        value = float(ts) / 1000.0
    except (TypeError, ValueError):
        return ''
    if value <= 0:
        return ''
    return time.strftime('%H:%M:%S', time.localtime(value))


def _parse_started(value):
    """把 DebugRun.prepare 写下的本地时间字符串转成 epoch 秒；解析不出返回 None。"""
    text = str(value or '').strip()[:19]
    if not text:
        return None
    try:
        return time.mktime(time.strptime(text, '%Y-%m-%d %H:%M:%S'))
    except (ValueError, OverflowError):
        return None


def _norm(name):
    """`BuiltIn.Log` 和源码里的 `Log` 是同一个关键字，比对时要去掉库前缀。"""
    return (name or '').split('.')[-1].strip().lower()


def _short(name):
    """上报给界面时也去掉库前缀：`BuiltIn.Sleep` 写成 `Sleep` 更像源码那一行。

    只用于展示，匹配仍走 `_norm`——两者对大小写的处理不同，不能合并。
    """
    return (name or '').split('.')[-1].strip()


def _elapsed_ms(attrs):
    """Robot listener 的 elapsedtime 可能是数字或字符串，统一成非负整数毫秒。"""
    try:
        return max(0, int(float((attrs or {}).get('elapsedtime'))))
    except (TypeError, ValueError):
        return None


class RfDebugListener:
    ROBOT_LISTENER_API_VERSION = 2

    def __init__(self):
        # `--listener` 冒号分隔参数，Windows 路径里的冒号会被当分隔符切碎，所以走环境变量。
        self.dir = os.environ.get('AUTOCASE_DEBUG_DIR') or ''
        self.index = 0
        self.depth = 0
        self.test = ''
        # 已经消费过的控制命令版本号。所有放行都由「rev 变大」触发，
        # 这样「继续 → 单步 → 继续」反复切换不会漏掉中间任何一次。
        self.seen_rev = 0
        self.auto = False
        self.stopped = False
        self.last_error = ''
        # 前置/后置（`Suite Setup` / `[Setup]` 这类）不是「第几步」，但失败最要命：
        # 套件前置挂了，用例体一步都不会执行，步骤表全是 pending，光看步骤表会以为
        # 一切正常。所以这里单独记一份，收尾时用它决定写 done 还是 failed。
        self.stage = None            # 'suite_setup' / 'test_setup' 等当前阶段
        self.suite_error = ''        # 前置/后置失败的原话（带「套件前置失败：」前缀）
        self.suite_stage = None      # 失败发生在哪一侧，收尾时回填给界面
        # 当前前置/后置的调用摘要。顶层阶段开始时重置，结束时追加到 state.stage_trace。
        # 即使 Robot 判定前置 PASS，里面被 Run Keyword And Ignore Error 吞掉的失败也要留下。
        self._stage_name = ''
        self._stage_issues = []
        self._stage_started = 0.0
        self.in_test = False         # 已进入用例（用来区分套件级和用例级的前置）
        self.result = ''             # robot 给的整体结果：PASS / FAIL / SKIP
        self.result_message = ''     # 用例/套件级失败原因
        self.step_failed = False     # 已标红过某一步（收尾时不再重复报 failed）
        # 这一步在闸门里等了多久（毫秒），算步骤耗时时要从 robot 给的 elapsedtime 里扣掉。
        self.waited_ms = 0
        self.state = self._load_state()
        # 调试总耗时按墙上时间算：首尾都包含前置/后置/人工单步等待，和运行记录
        # 的 duration_ms 是同一口径。开始时间由 DebugRun.prepare 落盘（便于重启后
        # 从 state.json 恢复）；这里缓存一份 epoch 秒，避免每次 _save 都重复解析。
        self._started_ts = _parse_started(self.state.get('started_at')) or time.time()
        self.total = len(self.state.get('steps') or [])
        # `*** Keywords ***` 的正文：名字 → {lineno, end, calls}。父进程 prepare 时写好，
        # 这里只读一次（一次调试里源码不会变，变了就是 drift，另有一套提示）。
        self.keywords = self._load_keywords()
        # 当前调用栈，每层一个 {name, type, body, cursor, line, id, kw_parent}。
        # depth 只用来判断顶层，栈用来给「进到关键字里第几行」定位。
        self.stack = []
        # 本步内失败过的调用 (depth, seq, 相对文件, 行号, 关键字名, 运行时定位)：
        # 失败会沿栈逐层冒泡，这里给源码兜底解析 locator 取「最深且最近」的那次。
        self._failed_calls = []
        self._fail_seq = 0
        # 「进入某一步内部」的焦点：停在哪一帧的内部，0 = 只看顶层。
        # 用帧 id 而不是名字：同一个关键字在循环/多处调用里名字一样，id 才是「这一次」。
        self.focus = 0
        self._frame_seq = 0
        self._frame_parent = {}   # 帧 id -> 最近的「关键字」祖先 id（已穿过 FOR/IF）
        self._scroll_hooked = False  # SeleniumLibrary 的滚动包装只挂一次
        self._toast_hooked = False   # 页面提示观察器只注入一次
        self._toast_url = ''         # 注入观察器时的页面地址：页面跳转后要重新注入
        self._toast_cleared = False  # 清一次历史提示，避免拿到上一轮残留；首用例不清前置的
        # 接口请求观察器：每次调试/后续用例换一个 token，避免读到上一次或上一个用例的记录。
        self._net_token = uuid.uuid4().hex[:12]
        # Chromium CDP 的新文档注入脚本 id / 已注册的 token：页面整页跳转时也能从
        # 文档最开始就挂上 hook，不会漏掉新页面加载阶段发出的接口请求。
        self._net_cdp_id = ''
        self._net_cdp_token = ''
        self._net_hooked = False   # 当前页面是否成功装过接口观察器
        self._test_seq = 0           # 已进入的用例数：区分首用例与后续用例（见 start_test）
        self._test_started_ts = 0    # 当前用例开始的时间戳（ms）：区分前置阶段的提示
        # 拾取定位状态：当前进入的拾取 id、已注入的 id、已写 snap 的 id、已数完的 id。
        # 同一个 id 只做一次，避免每 60ms 一轮的闸门循环反复注入/重复写文件。
        self._pick_active = 0        # 正在等用户点选的拾取 id（0 = 没在拾取）
        self._pick_done = set()      # 已写回 pick.json 的拾取 id
        self._pick_specs_id = 0      # 已计数的拾取 id
        self._pick_js = None         # recorder.js 正文缓存（按需读一次）
        self._preview_seq = 0        # 已处理的悬停预览 seq（同一个 seq 只画一次）
        self._preview_on = False     # 页面上当前有没有悬停预览的红框
        self._ai_query_done = set()  # 已处理的 AI 页面查询 id（同一个 id 只查一次）
        # 关键字时间线：每次进入关键字记 {ts, step, name}，用来把 toast 出现时间
        # 对齐到当时正在执行的顶层步骤/关键字（toast 可能很快就消失，失败时已看不到）。
        self._timeline = []
        self._timeline_seq = 0
        # 启动自动放行：prepare() 写的初始 pause（rev=1）不是用户按的暂停，
        # 先把它消费掉，让浏览器/地址/登录这些准备步骤自动跑完，再停在第一个
        # 真正的业务步骤前（见 _startup_step）。用户中途按了任何控制键都会关掉它。
        ctrl = self._read_control()
        self._startup = False
        if int(ctrl.get('rev') or 0) == 1 and (ctrl.get('mode') or 'pause') == 'pause':
            self.seen_rev = 1
            self._startup = True
        self.state['status'] = 'running'

    # ---------- 文件协议 ----------

    def _path(self, name):
        return os.path.join(self.dir, name) if self.dir else ''

    def _load_keywords(self):
        path = self._path('keywords.json')
        if not path or not os.path.exists(path):
            return {}
        try:
            with open(path, encoding='utf-8') as fh:
                data = json.load(fh)
        except (OSError, ValueError):
            return {}
        return data if isinstance(data, dict) else {}

    def _load_state(self):
        path = self._path(STATE_FILE)
        if not path or not os.path.exists(path):
            return {'status': 'running', 'index': 0, 'total': 0, 'steps': [], 'error': None}
        try:
            with open(path, encoding='utf-8') as fh:
                return json.load(fh)
        except (OSError, ValueError):
            return {'status': 'running', 'index': 0, 'total': 0, 'steps': [], 'error': None}

    def _save(self, **fields):
        if not self.dir:
            return
        self.state.update(fields)
        self.state['index'] = self.index
        self.state['total'] = self.total
        status = self.state.get('status')
        if status in TERMINAL_STATUSES:
            # 结束时间/总耗时只在终态落盘：失败后点「继续」会先回到 running，
            # 这时把上一轮的 elapsed 清掉，最终以真正收尾那一刻为准。
            now = time.time()
            self.state['finished_at'] = time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(now))
            self.state['elapsed_ms'] = max(0, int(round((now - self._started_ts) * 1000)))
        else:
            self.state.pop('finished_at', None)
            self.state.pop('elapsed_ms', None)
        try:
            _atomic_write(self._path(STATE_FILE), self.state)
        except OSError:
            # 写不进去不该把回放带崩：父进程读不到状态最多是界面不动，
            # 但 listener 抛异常会让整个用例失败，那是更坏的结局。
            pass

    def _read_control(self):
        path = self._path(CONTROL_FILE)
        if not path or not os.path.exists(path):
            return {}
        try:
            with open(path, encoding='utf-8') as fh:
                return json.load(fh)
        except (OSError, ValueError):
            return {}

    def _mark(self, **fields):
        steps = self.state.get('steps') or []
        if 0 <= self.index < len(steps):
            steps[self.index].update(fields)

    def _breaks(self):
        """断点步骤号集合。每次现读：运行中随时加断点要能立刻生效。

        读不到就当没有断点——断点是个辅助功能，不该因为文件半截就卡住整个回放。
        """
        raw = self._read_control().get('breaks') or []
        breaks = set()
        for item in raw:
            try:
                breaks.add(int(item))
            except (TypeError, ValueError):
                continue
        return breaks

    # ---------- 页面交互：失败探测 + 执行滚动 ----------

    def _selenium_library(self):
        """取当前 SeleniumLibrary 实例；没有 robot 上下文/没装库时返回 None。"""
        try:
            from robot.libraries.BuiltIn import BuiltIn
            return BuiltIn().get_library_instance('SeleniumLibrary')
        except Exception:  # noqa: BLE001 - 没有 robot 上下文/没装库时只是没有探测
            return None

    def _driver_of(self, library):
        """从 SeleniumLibrary 实例取当前 WebDriver；取不到返回 None。"""
        if library is None:
            return None
        for attr in ('driver', '_driver'):
            try:
                candidate = getattr(library, attr, None)
            except Exception:  # noqa: BLE001
                candidate = None
            if candidate is not None:
                return candidate
        try:
            return getattr(getattr(library, '_cache', None), 'current', None)
        except Exception:  # noqa: BLE001
            return None

    def _driver(self):
        """从 SeleniumLibrary 取当前 WebDriver；取不到返回 None，不影响调试。"""
        return self._driver_of(self._selenium_library())

    def _scroll_result(self, library, result):
        """把刚找到的目标元素滚进视口（只在它没完整可见时滚）。"""
        element = result
        if isinstance(result, (list, tuple)):
            element = result[0] if result else None
        if element is None:
            return
        driver = self._driver_of(library)
        if driver is None:
            return
        try:
            driver.execute_script(SCROLL_JS, element)
        except Exception:  # noqa: BLE001 - 滚动只是辅助，失败不能影响关键字本身
            pass

    def _hook_scroll(self):
        """给 SeleniumLibrary 的元素查找挂一层「命中后滚进视口」包装。

        SeleniumLibrary 的所有元素类关键字（Click / Input / Should Be Visible /
        Wait Until ...）最终都走 `find_element()` → `_element_finder.find()`。
        包在这里拿到的是变量替换后的真实定位结果，不用再解析源码；只装一次，
        找不到库/实例时静默跳过，下次关键字再试。
        """
        if self._scroll_hooked:
            return
        library = self._selenium_library()
        finder = getattr(library, '_element_finder', None)
        original = getattr(finder, 'find', None)
        if not callable(original):
            return
        if getattr(original, '__autocase_scroll__', False):
            self._scroll_hooked = True
            return

        def find_with_scroll(*args, **kwargs):
            result = original(*args, **kwargs)
            try:
                self._scroll_result(library, result)
            except Exception:  # noqa: BLE001 - 滚动只是辅助，绝不能影响关键字本身
                pass
            return result

        find_with_scroll.__autocase_scroll__ = True
        try:
            finder.find = find_with_scroll
        except Exception:  # noqa: BLE001
            return
        self._scroll_hooked = True

    def _hook_toast(self):
        """在页面注入 toast/snackbar 观察器；页面跳转后自动重新注入。

        只在浏览器真正有可读地址时才动手（单元测试的假 driver 没有 current_url，
        不会产生额外调用）。每个用例首次注入前清掉 localStorage 里的旧提示。
        """
        driver = self._driver()
        if driver is None:
            return
        try:
            url = str(driver.current_url or '')
        except Exception:  # noqa: BLE001 - 没有页面/驱动未就绪，下次再说
            return
        if not url or (self._toast_hooked and url == self._toast_url):
            return
        try:
            if not self._toast_cleared:
                driver.execute_script(
                    "try{localStorage.removeItem('__autocase_toasts');"
                    "window.__autocase_toasts=[];}catch(e){}")
                self._toast_cleared = True
            driver.execute_script(
                TOAST_INSTALL_JS.replace('__TOAST_MAX__', str(TOAST_MAX)))
            self._toast_hooked = True
            self._toast_url = url
        except Exception:  # noqa: BLE001 - 页面未就绪/跳转中，下次重试
            return

    def _hook_network(self):
        """在每个关键字开始前确保接口观察器装在当前页面上。

        和 toast 不同，这里每次都执行注入脚本：同 URL 刷新后 window 上的 hook 会丢，
        只靠 URL 变化判断会漏掉刷新后的请求。脚本内部有幂等保护，重复执行只是设一下
        当前 run token，不会重复包 fetch/XHR。拿不到 URL 的假 driver 直接跳过。
        """
        driver = self._driver()
        if driver is None:
            return
        try:
            url = str(driver.current_url or '')
        except Exception:  # noqa: BLE001 - 没有页面/驱动未就绪
            return
        if not url:
            return
        token = getattr(self, '_net_token', '') or uuid.uuid4().hex[:12]
        self._net_token = token
        script = (NET_INSTALL_JS.replace('__NET_TOKEN__', token)
                  .replace('__NET_MAX__', str(NETWORK_MAX))
                  .replace('__NET_BODY__', str(NETWORK_BODY_CHARS)))
        # 当前文档直接注入；Chromium 下再注册「新文档自动注入」，整页跳转/刷新后
        # 新页面脚本一执行就有 hook，不会漏掉加载阶段的接口请求。
        if getattr(self, '_net_cdp_token', '') != token:
            cdp = getattr(driver, 'execute_cdp_cmd', None)
            if callable(cdp):
                old_id = getattr(self, '_net_cdp_id', '')
                if old_id:
                    try:
                        cdp('Page.removeScriptToEvaluateOnNewDocument',
                            {'identifier': old_id})
                    except Exception:  # noqa: BLE001 - 旧脚本删不掉不影响新注册
                        pass
                try:
                    res = cdp('Page.addScriptToEvaluateOnNewDocument', {'source': script})
                    self._net_cdp_id = str((res or {}).get('identifier') or '')
                except Exception:  # noqa: BLE001 - 非 Chromium/旧驱动，退回按关键字注入
                    self._net_cdp_id = ''
            self._net_cdp_token = token
        try:
            driver.execute_script(script)
            self._net_hooked = True
        except Exception:  # noqa: BLE001 - 观察器只是辅助材料
            return

    # ---------- 页面拾取：注入 recorder.js、取点击结果、计数候选 ----------

    def _pick_recorder_js(self):
        """recorder.js 正文（和本文件同目录）。读不到返回空串。"""
        if self._pick_js is not None:
            return self._pick_js
        path = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'recorder.js')
        try:
            with open(path, encoding='utf-8') as fh:
                self._pick_js = fh.read()
        except OSError:
            self._pick_js = ''
        return self._pick_js

    def _pick_start(self, driver, pick_id):
        """把 recorder.js 注入页面并打开拾取层。返回是否成功。"""
        try:
            driver.execute_script(PICK_BOOT_JS)
            source = self._pick_recorder_js()
            if source:
                driver.execute_script(source)
            return bool(driver.execute_script(PICK_ON_JS))
        except Exception:  # noqa: BLE001 - 页面未就绪/跳转中，下一轮再试
            return False

    def _pick_write(self, data):
        if not self.dir:
            return
        try:
            _atomic_write(self._path(PICK_FILE), data)
        except OSError:
            pass

    def _pick_count_tick(self, driver, pick_id, specs_data):
        """按父进程给的候选定位在当前页面里数命中数，写回 pick.json。"""
        if self._pick_specs_id == pick_id:
            return
        self._pick_specs_id = pick_id
        specs = specs_data.get('specs') or []
        mark = str(specs_data.get('mark') or '')
        try:
            counted = driver.execute_script(PICK_COUNT_JS, specs, mark)
            detail = driver.execute_script(PICK_DETAIL_JS, mark)
        except Exception as exc:  # noqa: BLE001 - 页面已跳转/关闭
            counted, detail = [], None
            self._pick_write({'id': pick_id, 'step': specs_data.get('step'),
                              'phase': 'error', 'error': str(exc)[:160],
                              'at': time.strftime('%Y-%m-%d %H:%M:%S')})
            return
        try:
            driver.execute_script(PICK_CLEAR_MARK_JS)
        except Exception:  # noqa: BLE001
            pass
        out = []
        by_key = {(s.get('kind'), s.get('desc')): s for s in specs}
        for item in (counted or []):
            if not isinstance(item, dict):
                continue
            base = by_key.get((item.get('kind'), item.get('desc'))) or {}
            out.append({
                'kind': item.get('kind'), 'desc': item.get('desc'),
                'count': item.get('count'), 'index': item.get('index'),
                'relation': item.get('relation'),
                'items': item.get('items') or [],
                'spec': {'kind': base.get('kind') or item.get('kind'),
                         'desc': base.get('desc') or item.get('desc'),
                         'method': 'locator',
                         'args': [('xpath=' + base.get('value', ''))
                                  if base.get('strategy') == 'xpath'
                                  else ('css=' + base.get('value', ''))]},
            })
        pick = self._read_json(PICK_FILE) or {}
        snap = pick.get('snap') or {}
        self._pick_write({'id': pick_id, 'step': specs_data.get('step'),
                          'phase': 'done', 'snap': snap, 'counted': out,
                          'visible': (detail or {}).get('visible'),
                          'at': time.strftime('%Y-%m-%d %H:%M:%S')})

    def _pick_off(self):
        """收起页面上的拾取层（放行 / 停止时调用）。没有拾取在跑就什么都不做。"""
        if not self._pick_active:
            return
        self._pick_active = 0
        driver = self._driver()
        if driver is None:
            return
        try:
            driver.execute_script(PICK_OFF_JS)
        except Exception:  # noqa: BLE001
            pass

    def _pick_tick(self, ctrl=None):
        """拾取一轮：处理注入/取结果，并在 snap 后按规格文件计数。返回是否正在拾取。"""
        ctrl = ctrl if isinstance(ctrl, dict) else self._read_control()
        spec = ctrl.get('pick') or {}
        pick_id = int(spec.get('id') or 0)
        on = bool(spec.get('on'))
        if not on or not pick_id:
            self._pick_off()
            return False
        driver = self._driver()
        if driver is None:
            return True
        if pick_id not in self._pick_done:
            if self._pick_active != pick_id:
                if not self._pick_start(driver, pick_id):
                    return True
                self._pick_active = pick_id
                return True
            try:
                got = driver.execute_script(PICK_FETCH_JS)
            except Exception:  # noqa: BLE001
                got = None
            if isinstance(got, dict) and got.get('installed') is False and not got.get('result') \
                    and not got.get('cancelled'):
                # 页面在拾取期间跳转过：recorder 已经随旧文档走了，重新注入。
                self._pick_active = 0
                return True
            if isinstance(got, dict):
                snap = got.get('result')
                if isinstance(snap, dict):
                    self._pick_done.add(pick_id)
                    self._pick_active = 0
                    self._pick_write({'id': pick_id, 'step': spec.get('step'),
                                      'phase': 'snap', 'snap': snap,
                                      'at': time.strftime('%Y-%m-%d %H:%M:%S')})
                    return True
                if got.get('cancelled'):
                    self._pick_done.add(pick_id)
                    self._pick_active = 0
                    self._pick_write({'id': pick_id, 'step': spec.get('step'),
                                      'phase': 'cancelled',
                                      'at': time.strftime('%Y-%m-%d %H:%M:%S')})
                    return True
            return True
        # 已交卷：等父进程写好候选规格后计数。
        if self._pick_specs_id != pick_id:
            try:
                specs_data = self._read_json(PICK_SPECS_FILE)
            except Exception:  # noqa: BLE001
                specs_data = None
            if isinstance(specs_data, dict) and specs_data.get('id') == pick_id:
                self._pick_count_tick(driver, pick_id, specs_data)
        return True

    # ---------- 悬停预览定位（闸门里由调试栏触发） ----------

    def _preview_tick(self, ctrl=None):
        """按调试栏 hover 的定位在页面里画红框；空定位 = 收框。同一个 seq 只做一次。"""
        ctrl = ctrl if isinstance(ctrl, dict) else self._read_control()
        spec = ctrl.get('preview') or {}
        try:
            seq = int(spec.get('seq') or 0)
        except (TypeError, ValueError):
            return
        if not seq or seq == self._preview_seq:
            return
        self._preview_seq = seq
        locator = str(spec.get('locator') or '').strip()
        driver = self._driver()
        if driver is None:
            return
        if not locator:
            if self._preview_on:
                self._preview_on = False
                try:
                    driver.execute_script(PREVIEW_CLEAR_JS)
                except Exception:  # noqa: BLE001 - 预览是辅助能力，出错不能让闸门崩
                    pass
            return
        strategy, value = _parse_locator(locator)
        if not strategy:
            return
        try:
            driver.execute_script(PREVIEW_JS, strategy, value)
            self._preview_on = True
        except Exception:  # noqa: BLE001 - 页面跳转/关闭时画不上就算了
            pass

    def _preview_off(self):
        """收掉页面上的预览红框（放行 / 单步 / 停止时调用）。"""
        if not self._preview_on:
            return
        self._preview_on = False
        driver = self._driver()
        if driver is None:
            return
        try:
            driver.execute_script(PREVIEW_CLEAR_JS)
        except Exception:  # noqa: BLE001
            pass

    # ---------- AI 只读页面查询（失败闸门里由父进程触发） ----------

    def _ai_query_write(self, data):
        if not self.dir:
            return
        try:
            _atomic_write(self._path(AI_QUERY_RESULT_FILE), data)
        except OSError:
            pass

    def _ai_query_tick(self):
        """读 ai_query.json，执行一次只读页面查询，写回 ai_query_result.json。

        action=find  -> AI_FIND_JS：按文字/tag/role 找元素并带回快照；
        action=check -> PROBE_JS：数一条 xpath/css 定位的命中数、可见性与遮挡。
        同一个 id 只处理一次；只读页面，不点击、不输入、不跳转。
        """
        try:
            req = self._read_json(AI_QUERY_FILE)
        except Exception:  # noqa: BLE001
            return
        if not isinstance(req, dict):
            return
        qid = req.get('id')
        if qid is None or qid in self._ai_query_done:
            return
        self._ai_query_done.add(qid)
        action = str(req.get('action') or '').strip()
        out = {'id': qid, 'action': action, 'ok': False, 'result': None, 'error': '',
               'at': time.strftime('%Y-%m-%d %H:%M:%S')}
        try:
            driver = self._driver()
            if driver is None:
                raise RuntimeError('浏览器不可用')
            if action == 'find':
                res = driver.execute_script(AI_FIND_JS, req.get('args') or {})
                out['result'] = res
                out['ok'] = True
            elif action == 'check':
                locator = str(req.get('locator') or '').strip()
                strategy, value = _parse_locator(locator)
                if not strategy:
                    raise RuntimeError(value or '无法解析定位')
                res = driver.execute_script(PROBE_JS, strategy, value, PROBE_MAX_MATCHES)
                if isinstance(res, dict) and res.get('error'):
                    raise RuntimeError('页面探测失败：%s' % res.get('error'))
                out['result'] = res
                out['ok'] = True
            else:
                raise RuntimeError('不认识的查询动作：%s' % action)
        except Exception as exc:  # noqa: BLE001 - 查询失败只回错误，不能影响闸门
            out['error'] = str(exc)[:300]
        self._ai_query_write(out)

    def _read_json(self, name):
        path = self._path(name)
        if not path or not os.path.exists(path):
            return None
        try:
            with open(path, encoding='utf-8') as fh:
                return json.load(fh)
        except (OSError, ValueError):
            return None

    def _fetch_toasts(self):
        """取回页面里记录的提示（toast/snackbar）。没有 driver 或没有提示返回 []。"""
        if not self._toast_hooked:
            return []
        driver = self._driver()
        if driver is None:
            return []
        try:
            raw = driver.execute_script(TOAST_FETCH_JS)
        except Exception:  # noqa: BLE001 - 页面已跳转/关闭时取不到就算了
            return []
        if not isinstance(raw, list):
            return []
        out = []
        for item in raw:
            if not isinstance(item, dict):
                continue
            text = str(item.get('text') or '').strip()
            if not text:
                continue
            out.append({'text': text[:300], 'ts': int(item.get('ts') or 0),
                        'cls': str(item.get('cls') or '')[:80]})
        return out[-TOAST_MAX:]

    def _keyword_at(self, ts):
        """按时间戳找出当时正在执行的关键字（时间线里 <= ts 的最近一条）。"""
        if not ts or not self._timeline:
            return None
        found = None
        for item in self._timeline:
            if item.get('ts', 0) <= ts:
                found = item
            else:
                break
        if found is None:
            return None
        # 同一时刻同一层级可能连进多个库关键字：回退到当时最外层的用户关键字
        # （timeline 只记关键字进入；depth 最小的那层就是顶层业务关键字）。
        return found

    def _fetch_network(self):
        """取回页面里记录的最近接口请求。没有 driver/记录返回 []。"""
        if not getattr(self, '_net_hooked', False):
            return []
        driver = self._driver()
        if driver is None:
            return []
        token = getattr(self, '_net_token', '') or ''
        if not token:
            return []
        script = (NET_FETCH_JS.replace('__NET_TOKEN__', token)
                  .replace('__NET_MAX__', str(NETWORK_MAX))
                  .replace('__NET_BODY__', str(NETWORK_BODY_CHARS)))
        try:
            raw = driver.execute_script(script)
        except Exception:  # noqa: BLE001 - 辅助材料，读不到就算了
            return []
        return raw if isinstance(raw, list) else []

    def _network_for_probe(self):
        """把接口请求摘要对齐到步骤/关键字，最多留最近 NETWORK_MAX 条。"""
        raw = self._fetch_network()
        out = []
        for item in raw:
            if not isinstance(item, dict):
                continue
            method = str(item.get('method') or '').upper()[:10]
            url = str(item.get('url') or '')[:200]
            if not method or not url:
                continue
            ts = int(item.get('ts') or 0)
            hit = self._keyword_at(ts) or {}
            entry = {
                'method': method,
                'url': url,
                'status': int(item.get('status') or 0),
                'ms': item.get('ms') if isinstance(item.get('ms'), (int, float)) else None,
                'pending': bool(item.get('pending')),
            }
            repeat = item.get('repeat')
            if isinstance(repeat, int) and not isinstance(repeat, bool) and repeat > 1:
                entry['repeat'] = repeat
            error = str(item.get('error') or '').strip()
            if error:
                entry['error'] = error[:120]
            body = str(item.get('body') or '')
            if body:
                entry['body'] = body[:NETWORK_BODY_CHARS]
            if ts:
                entry['time'] = _fmt_ms(ts)
            if hit:
                step_no = int(hit.get('step')) if hit.get('step') else None
                if step_no is not None:
                    entry['step_no'] = step_no
                if hit.get('name'):
                    entry['keyword'] = str(hit.get('name'))
                if hit.get('stage'):
                    entry['stage'] = str(hit.get('stage'))
            out.append(entry)
        return out[-NETWORK_MAX:]

    def _toasts_for_probe(self, driver_toasts=None):
        """把抓到的提示对齐到步骤/关键字，带上出现时间。失败时调用。"""
        raw = driver_toasts if isinstance(driver_toasts, list) else self._fetch_toasts()
        out = []
        for item in raw:
            if not isinstance(item, dict):
                continue
            text = str(item.get('text') or '').strip()
            if not text:
                continue
            ts = int(item.get('ts') or 0)
            hit = self._keyword_at(ts) or {}
            keyword = str(hit.get('name') or '')
            if hit:
                # step=0 表示前置/后置阶段调用：不属于用例步骤，step_no 留空。
                step_no = int(hit.get('step')) if hit.get('step') else None
                stage = str(hit.get('stage') or '')
            elif ts and self._test_started_ts and ts < self._test_started_ts:
                # 时间线被截断/没记到时，也不能把前置里的提示误算到当前失败步上；
                # 关键字名退回 stage_trace 里的前置名称（如「打开浏览器并登录网管IMS」）。
                step_no = None
                stage = 'suite_setup'
                keyword = ''
                for block in reversed(self.state.get('stage_trace') or []):
                    if isinstance(block, dict) and block.get('stage') == stage:
                        keyword = str(block.get('name') or '')
                        break
            else:
                # _end_keyword 里先 self.index += 1 再 _probe；index 此时就是失败步号。
                step_no = int(self.index) if self.index else None
                stage = ''
            out.append({
                'text': text[:300],
                'ts': ts,
                'time': _fmt_ms(ts),
                'step_no': step_no,
                'keyword': keyword,
                'stage': stage,
            })
        return out[-TOAST_MAX:]

    def _failure_shot(self):
        """失败瞬间自己留一张到 debug/shots/failure.png，避免项目自定义截图目录导致丢图。"""
        if not self.dir:
            return ''
        driver = self._driver()
        if driver is None:
            return ''
        try:
            folder = os.path.join(self.dir, SHOT_DIR)
            os.makedirs(folder, exist_ok=True)
            path = os.path.join(folder, FAILURE_SHOT_FILE)
            tmp = os.path.join(folder, 'failure.tmp.png')
            if not driver.save_screenshot(tmp):
                return ''
            for attempt in range(8):
                try:
                    os.replace(tmp, path)
                    return path
                except PermissionError:
                    time.sleep(0.004 * (attempt + 1))
            return ''
        except Exception:  # noqa: BLE001 - 截图只是辅助材料，失败不能影响收尾
            return ''

    def _step_shot(self, step_no):
        """在「下一步开始执行前」截一张当前页面，记成第 step_no 步完成后的画面。

        时机选在闸门放行之后而不是上一步 end_keyword 里：上一步刚结束时若页面弹了
        提示（toast/snackbar）还在入场，放行后的这一刻更稳定；单步暂停时用户看到的
        也是这个画面。任何异常都吞掉，不能影响用例本身；写临时名再 replace，
        避免读到半张图。
        """
        if not self.dir or step_no <= 0:
            return
        driver = self._driver()
        if driver is None:
            return
        try:
            if STEP_SHOT_SETTLE > 0:
                time.sleep(STEP_SHOT_SETTLE)
            folder = os.path.join(self.dir, SHOT_DIR)
            os.makedirs(folder, exist_ok=True)
            path = os.path.join(folder, 'step-%04d.png' % step_no)
            tmp = os.path.join(folder, 'step-%04d.tmp.png' % step_no)
            if not driver.save_screenshot(tmp):
                return
            for attempt in range(8):
                try:
                    os.replace(tmp, path)
                    break
                except PermissionError:
                    time.sleep(0.004 * (attempt + 1))
            self._prune_shots(folder, step_no)
        except Exception:  # noqa: BLE001 - 截图只是辅助材料，失败不能影响步骤本身
            pass

    @staticmethod
    def _prune_shots(folder, current):
        """环形清理：只留 step_no 附近最近 STEP_SHOT_KEEP 张步骤截图。"""
        try:
            names = os.listdir(folder)
        except OSError:
            return
        cutoff = current - STEP_SHOT_KEEP
        if cutoff < 1:
            return
        for name in names:
            match = re.match(r'^step-(\d+)\.png$', name)
            if not match:
                continue
            try:
                no = int(match.group(1))
            except ValueError:
                continue
            if no <= cutoff:
                try:
                    os.remove(os.path.join(folder, name))
                except OSError:
                    pass

    def _resolve_variable_arg(self, text):
        """用 Robot 运行时变量把带 `${变量}` 的参数换成真实值。

        只做「当前值替换」，不猜、不读源码变量表：变量未定义/已离开作用域、
        替换后仍残留变量标记或结果不是字符串，都返回空串由调用方跳过。
        """
        raw = str(text or '').strip()
        if not raw:
            return ''
        if not any(mark in raw for mark in ('${', '@{', '&{', '%{')):
            return raw
        try:
            from robot.libraries.BuiltIn import BuiltIn
            value = BuiltIn().replace_variables(raw)
        except Exception:  # noqa: BLE001 - 没有 robot 上下文/变量未定义都只是解析不出
            return ''
        if not isinstance(value, str):
            return ''
        value = value.strip()
        if not value or any(mark in value for mark in ('${', '@{', '&{', '%{')):
            return ''
        return value

    @staticmethod
    def _strip_named_locator(text):
        """`Click Element    locator=${x}` 这种命名实参只取 `locator=` 后面的值。"""
        raw = str(text or '').strip()
        named = re.match(r'^locator\s*=\s*(.*)$', raw, re.I | re.S)
        return named.group(1).strip() if named else raw

    def _capture_locator_arg(self, attrs):
        """关键字启动时抓下「第一实参就是 locator」的运行时值。

        必须在 start_keyword 解析：库关键字的 attrs['args'] 是源码原样（带
        `${变量}`），而失败发生在 end_keyword 时，用户关键字的局部变量可能已
        随作用域退出。只在 SELENIUM_LOCATOR_KEYWORDS 上做，开销只在元素关键字。
        """
        args = attrs.get('args') or []
        if not isinstance(args, (list, tuple)) or not args:
            return ''
        raw = ''
        for item in args:
            if isinstance(item, str) and re.match(r'^\s*locator\s*=', item, re.I):
                raw = item
                break
        if not raw:
            first = args[0]
            raw = first if isinstance(first, str) else ''
        if not raw:
            return ''
        return self._resolve_variable_arg(self._strip_named_locator(raw))

    def _locator_from_source(self, include_step=True):
        """错误信息没带 locator 时的兜底：读失败调用行 / 顶层步骤行的第一个参数。

        只认「第一个参数就是 locator」的 SeleniumLibrary 关键字。运行时捕获的
        定位最优先；源码里带 `${变量}` 的先用 Robot 运行时变量替换，解析不出
        才跳过，不猜。返回 (locator, 相对文件, 行号)。
        """
        workspace = str(self.state.get('workspace') or '')
        steps = self.state.get('steps') or []
        candidates = []
        best = self._best_failed_call()
        if best:
            best_rel = best[2] if len(best) > 2 else ''
            best_line = best[3] if len(best) > 3 else None
            best_locator = best[5] if len(best) > 5 else ''
            if best_locator:
                return best_locator, best_rel or '', best_line
            if workspace and best_rel and best_line:
                best_path = os.path.join(workspace, str(best_rel).replace('/', os.sep))
                best_lines = _read_source_text(best_path).splitlines()
                if 0 < int(best_line) <= len(best_lines):
                    candidates.append((best_lines[int(best_line) - 1], best_rel, best_line))
        if include_step and 0 <= self.index < len(steps):
            step = steps[self.index] or {}
            text = str(step.get('text') or '').strip()
            if text:
                candidates.append((text, self.state.get('file') or '', step.get('lineno')))
        for idx in range(len(self.stack) - 1, -1, -1):
            frame = self.stack[idx]
            lineno = frame.get('line')
            rel = ''
            if idx == 0:
                rel = self.state.get('file') or ''
            else:
                for j in range(idx - 1, -1, -1):
                    body = self.stack[j].get('body')
                    if body:
                        rel = body.get('file') or ''
                        break
            runtime = frame.get('locator_arg') or ''
            if runtime:
                return runtime, rel, lineno
            if not lineno:
                continue
            if not rel or not workspace:
                continue
            path = os.path.join(workspace, str(rel).replace('/', os.sep))
            lines = _read_source_text(path).splitlines()
            if 0 < int(lineno) <= len(lines):
                candidates.append((lines[int(lineno) - 1], rel, lineno))
        seen = set()
        for text, rel, lineno in candidates:
            key = (text, rel, lineno)
            if key in seen:
                continue
            seen.add(key)
            cells = [cell for cell in _CELL_RE.split(str(text).strip()) if cell]
            while len(cells) > 1 and _ASSIGN_RE.match(cells[0]):
                cells = cells[1:]
            if len(cells) < 2 or _norm(cells[0]) not in SELENIUM_LOCATOR_KEYWORDS:
                continue
            arg = self._strip_named_locator(cells[1])
            if not arg:
                continue
            if any(mark in arg for mark in ('${', '@{', '&{', '%{')):
                arg = self._resolve_variable_arg(arg)
                if not arg:
                    continue
            return arg, rel, lineno
        return '', '', None

    def _probe(self, message, include_step=True):
        """失败瞬间在当前页面重查原定位：命中数 0/1/N 与每个命中的状态。

        只写 probe.json，不改状态、不抛异常。失败发生时页面还没被后续步骤
        （或 teardown）改掉，这一刻抓比事后 AI 分析时再抓真实。
        """
        if not self.dir:
            return
        data = {
            'ok': False, 'error': '', 'locator': '', 'source': '',
            'locator_strategy': '', 'count': None, 'matches': [], 'page': {},
            'file': '', 'line': None, 'at': time.strftime('%Y-%m-%d %H:%M:%S'),
            'toasts': [], 'network': [],
        }
        try:
            if self._browser_gone(message):
                raise RuntimeError('浏览器已关闭，无法探测当前页面')
            # 提示采集和失败截图不依赖定位是否解析成功，先做，保证材料留下来。
            try:
                data['toasts'] = self._toasts_for_probe()
            except Exception:  # noqa: BLE001 - 提示只是辅助材料
                data['toasts'] = []
            try:
                data['network'] = self._network_for_probe()
            except Exception:  # noqa: BLE001 - 接口摘要只是辅助材料
                data['network'] = []
            try:
                self._failure_shot()
            except Exception:  # noqa: BLE001 - 截图只是辅助材料
                pass
            locator = _locator_from_error(message)
            source = 'error' if locator else ''
            rel = ''
            lineno = None
            if not locator:
                locator, rel, lineno = self._locator_from_source(include_step=include_step)
                source = 'source' if locator else ''
            if not locator:
                raise RuntimeError('未能确定失败步骤的定位（错误信息未带 locator，源码也解析不出）')
            data['locator'] = locator
            data['source'] = source
            data['file'] = rel
            data['line'] = lineno
            strategy, value = _parse_locator(locator)
            if not strategy:
                raise RuntimeError(value or '无法解析定位')
            data['locator_strategy'] = strategy
            driver = self._driver()
            if driver is None:
                raise RuntimeError('Selenium 驱动不可用')
            result = driver.execute_script(PROBE_JS, strategy, value, PROBE_MAX_MATCHES)
            if not isinstance(result, dict):
                raise RuntimeError('页面探测没有返回结果')
            if result.get('error'):
                raise RuntimeError('页面探测失败：%s' % result['error'])
            data['count'] = int(result.get('count') or 0)
            data['matches'] = result.get('matches') or []
            data['page'] = result.get('page') or {}
            data['ok'] = True
        except Exception as exc:  # noqa: BLE001 - 探测失败只写 error，不能中断失败收尾
            data['error'] = str(exc)[:200]
        try:
            _atomic_write(self._path(PROBE_FILE), data)
        except OSError:
            pass

    # ---------- 闸门 ----------

    def _startup_step(self, name):
        """这一步是不是启动准备步骤（浏览器还没就绪时的初始化/登录）。

        只认固定的一批库关键字和「登录 / 进入 / 打开」开头的用户关键字：生成脚本
        开头固定是 Evaluate / Call Method / Create Webdriver / Set Selenium Implicit
        Wait / Maximize Browser Window / Go To，然后第一个用户关键字通常是
        「登录并进入xxx」。遇到第一个真正的业务关键字就结束自动放行。
        """
        low = _norm(name)
        if low in STARTUP_KEYWORDS:
            return True
        raw = (name or '').strip()
        if low.startswith(('登录', '进入', '打开', 'login', 'open ')):
            return True
        if '登录' in raw or 'login' in low or 'sign in' in low or 'signin' in low:
            return True
        return False

    def _apply_control(self, mode, frame=None):
        """把一条控制命令落到焦点和放行状态上。纯状态，不读文件，方便单测。

        焦点用帧 id：同一个关键字可能在循环里跑很多次，名字相同，只有 id 能区分
        「这一次」。`into` 钉在当前帧上，`out` 退回它的父帧，`run` 直接清空。
        """
        # 用户一旦发出任何控制命令（暂停/走一步/继续/进入），启动自动放行就交还
        # 给用户：之后按正常的单步/继续语义走，别再自动跳过步骤。
        self._startup = False
        if mode == 'into':
            # 下钻一层：焦点落在当前这一帧上，它的第一个子关键字前就会停。
            self.focus = (frame or {}).get('id') or 0
            self.auto = False
        elif mode == 'out':
            # 退一层：焦点回到父关键字，父层的下一个子关键字前停。
            self.focus = self._frame_parent.get(self.focus, 0)
            self.auto = False
        elif mode == 'run':
            # 继续 = 不再需要内部停顿了：清掉焦点，全速跑到断点/失败/结束。
            self.focus = 0
            self.auto = True
        else:
            self.auto = False
        return mode in ('run', 'step', 'into', 'out')

    def _browser_gone(self, message):
        """失败原因是不是「浏览器已经没了」。"""
        low = (message or '').lower()
        return any(mark in low for mark in BROWSER_GONE_MARKS)

    def _gate(self, force_pause=False, paused_frame=None, frame=None):
        """返回 False 表示该收摊了。force_pause 用于失败后强制停住。

        `paused_frame` 是「正在等你的这一步」的正文。不传的话，单步停在第一步前
        时下半栏是空的——那正是用户最想看的时刻：这一步到底要干什么。

        `frame` 是正在被放行的那一帧：「进入」要拿它的 id 当焦点，才能停在它的
        子关键字前；失败后的 force_pause 没有帧可进，传 None 即可。
        """
        if force_pause:
            self.auto = False
        deadline = time.monotonic() + MAX_WAIT_SECONDS
        announced = False
        while True:
            if self.stopped:
                return False
            ctrl = self._read_control()
            if ctrl.get('stop'):
                self.stopped = True
                self._save(status='stopped')
                return False
            mode = ctrl.get('mode') or 'pause'
            rev = int(ctrl.get('rev') or 0)
            if rev > self.seen_rev:
                self.seen_rev = rev
                if self._apply_control(mode, frame):
                    # 放行 / 单步：先把页面上的拾取层收掉（父进程同时把 pick.on 置 false）。
                    try:
                        self._pick_off()
                    except Exception:  # noqa: BLE001
                        pass
                    # 悬停预览的红框也一起收掉：继续执行后页面会变，框停在原处就是误导。
                    try:
                        self._preview_off()
                    except Exception:  # noqa: BLE001
                        pass
                    # 记下「刚刚消费了什么、焦点落在哪」：排查「点了进入却没进去」时，
                    # 状态文件里能看到这一笔，不用去猜是命令没到还是匹配失败。
                    self._save(focus=self.focus)
                    return True
            if self.auto:
                return True
            if time.monotonic() > deadline:
                # 父进程失联（比如被强杀）时不能永远挂着，否则 robot 进程收不掉。
                return False
            if not announced:
                announced = True
                # 失败和断点是两种需要人处理的状态，前者提示「浏览器还开着」，
                # 后者提示「断在这里，点继续」。统一改写成 paused 会把这个区别抹掉。
                if self.state.get('status') not in ('failed', 'breakpoint'):
                    # 只改 status/current/frame：inside / focus / can_into 由调用方
                    # 在进闸门前写好（内部暂停要先置 inside=True）。这里再写一遍
                    # 「不是内部」会把刚进去的状态擦掉，界面上永远看不到「已进入」。
                    fields = {'status': 'paused', 'current': self.index + 1}
                    # 只在有正文时覆盖：库关键字（Sleep / Click Element）没有正文，
                    # 传 None 会把上一次的位置抹掉，那比不更新更糟。
                    if paused_frame:
                        fields['frame'] = paused_frame
                    self._save(**fields)
            # 停住期间处理「拾取元素」：注入拾取层、取点击结果、按候选计数。
            try:
                self._pick_tick(ctrl)
            except Exception:  # noqa: BLE001 - 拾取是辅助能力，出错不能让闸门崩
                pass
            # 停住期间处理「悬停预览定位」：在页面上用红框圈出候选定位命中的元素。
            try:
                self._preview_tick(ctrl)
            except Exception:  # noqa: BLE001 - 预览是辅助能力，出错不能让闸门崩
                pass
            # 停住期间处理 AI 的只读页面查询：只查 DOM，不点不输入。
            try:
                self._ai_query_tick()
            except Exception:  # noqa: BLE001 - 查询是辅助能力，出错不能让闸门崩
                pass
            time.sleep(POLL_SECONDS)

    # ---------- Robot 回调 ----------

    def start_test(self, name, attrs):
        self.test = name
        self.in_test = True
        self.index = 0
        self.depth = 0
        self.stack = []
        self._failed_calls = []
        self._test_seq += 1
        self._test_started_ts = int(time.time() * 1000)
        # 第一个用例不能清掉 Suite Setup 期间刚记下的提示（登录失败的 snackbar 等），
        # 否则失败时 probe.toasts 是空的，AI 只能看到被吞掉的滑块报错。
        # 后续用例才清上一轮残留；时间线也只在后续用例重置，前置的仍用来对齐提示。
        if self._test_seq > 1:
            self._timeline = []
            self._toast_cleared = False
            # 后续用例换 token：不把上一个用例的接口请求带进这次失败分析。
            self._net_token = uuid.uuid4().hex[:12]
        self._toast_hooked = False
        self._toast_url = ''
        self.focus = 0
        self._frame_parent.clear()
        self.stage = None
        self._stage_name = ''
        self._stage_issues = []
        self._stage_started = 0.0
        # 前置里被 ignore 的失败原文只属于 stage_trace，不能串到测试步骤的失败原因里。
        self.last_error = ''
        # stage_trace 不清：Suite Setup 的摘要要留给后面的失败步骤分析用。
        self._save(test=name, frame=None, stage=None)

    def start_keyword(self, name, attrs):
        self.depth += 1
        if not self._scroll_hooked:
            self._hook_scroll()
        self._hook_toast()
        self._hook_network()
        # 库关键字（Click Element/Sleep）在时间线里只记最近的用户关键字：
        # toast 是用户关键字内部的点击触发的，写「网元列表-新增网元」比写「Sleep」
        # 更有意义；没有用户关键字包围时退回库关键字名。
        owner = ''
        for item in reversed(self.stack):
            if item.get('body'):
                owner = _short(item.get('name') or '')
                break
        self._timeline.append({
            'ts': int(time.time() * 1000),
            'step': (self.index + 1) if self.in_test else self.index,
            'name': owner or _short(name),
            'depth': self.depth,
            'stage': self.stage or '',
        })
        if len(self._timeline) > TIMELINE_MAX:
            self._timeline = self._timeline[-TIMELINE_MAX // 2:]
        kind = attrs.get('type')
        if self.depth == 1 and kind in ('Keyword', 'Setup', 'Teardown'):
            # 每开始一个新的顶层步骤/前置后置就清掉上一步的失败记录。
            self._failed_calls = []
        # 每一层都入栈（包括 FOR / IF），靠 type 判断要不要更新界面：
        # 栈必须和 depth 严格对应，否则退回父层时找不到自己的位置。
        self._frame_seq += 1
        # 最近的「关键字」祖先，跳过 FOR / IF 这种控制结构：进入之后要停在 focus
        # 的直接子关键字前，中间隔着循环体也不能漏掉。
        kw_parent = 0
        for item in reversed(self.stack):
            if (item.get('type') or '').lower() == 'keyword' or item.get('body'):
                kw_parent = item.get('id') or 0
                break
        frame = {'name': name, 'type': kind, 'body': None, 'cursor': 0, 'line': None,
                 'id': self._frame_seq, 'kw_parent': kw_parent}
        # 定位实参在进入关键字时就要解析：库关键字此时变量表仍在（含用户关键字
        # 参数），等 end_keyword 失败时局部变量可能已随作用域退出。只对元素类关键字做。
        if _norm(name) in SELENIUM_LOCATOR_KEYWORDS:
            frame['locator_arg'] = self._capture_locator_arg(attrs)
        # 前置/后置也是用户关键字（`打开浏览器及登录北京网管页面` 就是），正文一样要查：
        # 登录挂了是最常见的失败，这时更需要看到它跑到资源文件的哪一行。
        if kind in ('Keyword', 'Setup', 'Teardown'):
            frame['body'] = self.keywords.get(_norm(name))
        self.stack.append(frame)
        self._frame_parent[frame['id']] = kw_parent

        # 前置/后置不是「一步」：它们不在用例正文里，占掉序号会让后面的步骤全部错位。
        # 但要记下「现在跑的是前置」，否则它失败时没有任何地方能承接这条信息。
        if self.depth == 1 and kind in ('Setup', 'Teardown'):
            self.stage = ('test_' if self.in_test else 'suite_') + kind.lower()
            self._stage_name = _short(name)
            self._stage_issues = []
            self._stage_started = time.monotonic()
            # 新的阶段不要继承上一阶段的失败原文，否则被忽略的旧错误会串进来。
            self.last_error = ''
            # 前置的正文常在资源文件里（`打开浏览器及登录北京网管页面`）。这里就把
            # frame 挂上：停在「等前置跑完」的那一刻，下半栏也能看到它现在跑到哪一行。
            self._save(stage=self.stage, frame=self._frame_of(frame, self_owner=True))
            return

        # 只有顶层的关键字才算「一步」。FOR / IF 这类结构不是关键字，靠 type 排除。
        if self.depth != 1:
            if kind == 'Keyword':
                self._locate(frame)
                frame_now = self._frame_of(frame)
                self._save(frame=frame_now)
                # 「进入」之后停在这里：focus 的直接子关键字——**包括库关键字**。
                # 一开始只停用户关键字，实测直接失效：大量用户关键字内部第一层就是
                # `Input Text` / `Click Element`，被过滤掉之后「进入」一步都没停。
                # 停在库关键字上是完全可用的：界面显示「在 X.resource 第 N 行调用
                # Input Text」并高亮那行，只是不能再往里进（can_into=False）。

                if (self.focus and frame['kw_parent'] == self.focus and not self.auto):
                    self.auto = False
                    self._save(status='paused', inside=True, focus=self.focus,
                               can_into=bool(frame.get('body')), frame=frame_now)
                    wait_from = time.monotonic()
                    if not self._gate(paused_frame=frame_now, frame=frame):
                        return
                    self.waited_ms += (time.monotonic() - wait_from) * 1000
                    self._save(status='running', inside=False, can_into=False)
            return
        if kind != 'Keyword':
            return
        step_no = self.index + 1
        steps = self.state.get('steps') or []
        if 0 <= self.index < len(steps):
            frame['line'] = steps[self.index].get('lineno')
        # 顶层步骤自己就可能是资源文件里的用户关键字（人工写的用例几乎都这样）。
        # 先把它的正文挂上，停在「等下一步」时下半栏才不是空的：用户想看的正是
        # 「这一步要干什么」，而不是等它内部再调一个关键字时才闪一下。
        frame_now = self._frame_of(frame, self_owner=True)
        # 能不能「进入」这一步：顶层往往就是资源文件里的用户关键字，有正文才进得去。
        # 现在这一步还没执行，立刻上报：界面停在它前面时，「进入」按钮要能点亮。
        can_into = bool(frame.get('body'))
        self._save(inside=False, focus=0, can_into=can_into)
        # 启动准备步骤（建浏览器、打开地址、登录）自动放行，别停在没页面可看的
        # 第一步前；到第一个业务步骤再恢复单步暂停。
        if self._startup:
            if self._startup_step(name):
                self.auto = True
            else:
                self._startup = False
                self.auto = False
        # 断点：这一步在执行前要先停一下。把它当成一次「强制暂停」处理——
        # 不能只是把 auto 设成 False 就完事，那样用户点过一次「继续」之后
        # auto 又变 True，下一轮跑到同一个断点（循环里很常见）就悄悄溜过去了。
        if step_no in self._breaks():
            self.auto = False
            self._save(status='breakpoint', current=step_no, frame=frame_now,
                       inside=False, can_into=can_into)
        wait_from = time.monotonic()
        # 暂停时也要看得到「这一步的实现」：把 frame_now 交给闸门，它写 paused 时带上。
        if not self._gate(paused_frame=frame_now, frame=frame):
            return
        # robot 的关键字计时在 listener 回调之前就开始了，所以在闸门里等用户点
        # 「单步」的那几秒会被算进这一步的耗时。不扣掉的话，一个瞬间完成的
        # Log 会显示 4384ms，用户会以为脚本慢得离谱。
        self.waited_ms = (time.monotonic() - wait_from) * 1000
        # 上一步完成后的稳定画面：第 1 步前没有「上一步」，不截。截图耗时也计入
        # waited_ms（从步骤耗时里扣掉），否则会被算成这一步执行慢。
        if self.index >= 1:
            shot_from = time.monotonic()
            self._step_shot(self.index)
            self.waited_ms += (time.monotonic() - shot_from) * 1000
        # 名字上报回去，父进程拿它和源码第 index 行比对：人名对不上就说明
        # 源码被改过或脚本里有循环，行号高亮会漂——这种情况必须让用户看见，
        # 而不是给一个看起来精确、实际错位的行号。
        self._mark(status='running', actual=name)
        self._save(status='running', current=step_no, error=None, frame=frame_now,
                   inside=False, can_into=False)

    def _owner_line(self):
        """栈里最近的、有确定行号的一层。全都没有就返回 None。"""
        for item in reversed(self.stack[:-1]):
            if item.get('line'):
                return item['line']
        return None

    def _locate(self, frame):
        """给「关键字体里的这次调用」找源码行。

        三种父层要分开处理：
        - 父层是用户关键字（有正文）→ 在正文的调用行里按名字找；
        - 父层是库关键字（比如 `Wait Until Keyword Succeeds`）→ 它的内部在项目里没有
          源码，沿用父层那一行就是最诚实的答案；
        - 父层是 FOR / IF 这类控制结构 → 它本身也在用户关键字正文里，往上穿一层，
          循环体里的调用仍然要对到真实行，否则一进循环高亮就丢了。

        按名字从上次位置往后找，走到末尾再从头找一遍：循环里同一句会重复出现，
        回绕比「按调用次数取模」稳，偶发的漂移由父进程的 drift 提示兜住。
        """
        parent = self.stack[-2] if len(self.stack) >= 2 else None
        if parent is None:
            return
        body = parent.get('body')
        if not body:
            if (parent.get('type') or '').lower() == 'keyword':
                frame['line'] = self._owner_line()
                return
            # 控制结构：找到它所在的那个关键字体，继续按名字对行。
            parent = None
            for item in reversed(self.stack[:-2]):
                if item.get('body'):
                    parent = item
                    break
            if parent is None:
                frame['line'] = self._owner_line()
                return
            body = parent['body']
        key = _norm(frame['name'])
        calls = body.get('calls') or []
        start = parent.get('cursor') or 0
        found = None
        for i in range(start, len(calls)):
            if _norm(calls[i].get('name')) == key:
                found = i
                break
        if found is None:
            for i in range(0, min(start, len(calls))):
                if _norm(calls[i].get('name')) == key:
                    found = i
                    break
        if found is None:
            frame['line'] = self._owner_line()
            return
        parent['cursor'] = found + 1
        frame['line'] = calls[found]['lineno']

    def _frame_of(self, frame, self_owner=False):
        """把「当前在哪个关键字体里」压成前端要的一小块。

        `owner` 取最近的、有正文的祖先——也就是当前这一行所属的关键字。
        这样嵌一层用户关键字时，下半栏会换成内层关键字的正文；而进到库关键字
        内部时，仍然停在调用它的那一行，不会跳到一个项目里不存在的定义。

        `self_owner` 用于顶层步骤自己就有正文的情况（关键字写在 Resource 里）：
        这时界面要显示的是「这一步的实现」，`lineno` 必须留空——用例文件那一行
        的行号拿去高亮资源文件，会指到完全无关的一行。同理 `file` 取正文所在的
        文件，前端据此去加载源码，而不是拿用例文件去切。
        """
        owner = frame if (self_owner and frame.get('body')) else None
        if owner is None:
            for item in reversed(self.stack[:-1]):
                if item.get('body'):
                    owner = item
                    break
        if owner is None:
            return None
        body = owner['body']
        return {
            'path': [_short(item['name']) for item in self.stack],
            'name': _short(frame['name']),
            'lineno': None if owner is frame else frame.get('line'),
            'kw': body['name'],
            'kw_start': body['lineno'],
            'kw_end': body['end'],
            'file': body.get('file') or '',
            'depth': len(self.stack),
        }

    def end_keyword(self, name, attrs):
        # 栈必须和 depth 严格对应：下面任何一条分支提前 return，都不能漏掉这一对。
        try:
            if (attrs.get('status') or '').upper() == 'FAIL':
                self._remember_failure(name)
                if self.stage:
                    self._remember_stage_issue(name, attrs)
            self._end_keyword(name, attrs)
        finally:
            if self.stack:
                self.stack.pop()
            self.depth -= 1

    def _remember_failure(self, name):
        """记下失败的调用位置：顶层失败收尾时从源码兜底解析 locator 要用。

        失败沿调用栈逐层冒泡，每层的 end_keyword 都是 FAIL。这里同时记深度和
        序号，取值时取「最深且最近」，既不落到外层调用行，也不被更早的忽略
        型失败（Run Keyword And Ignore Error）顶掉。
        """
        if not self.stack:
            return
        frame = self.stack[-1]
        lineno = frame.get('line')
        locator_arg = frame.get('locator_arg') or ''
        if not lineno and not locator_arg:
            return
        if len(self.stack) == 1:
            rel = self.state.get('file') or ''
        else:
            rel = ''
            for j in range(len(self.stack) - 2, -1, -1):
                body = self.stack[j].get('body')
                if body:
                    rel = body.get('file') or ''
                    break
        if not rel and not locator_arg:
            return
        self._fail_seq += 1
        if len(self._failed_calls) >= 40:
            self._failed_calls = self._failed_calls[-20:]
        self._failed_calls.append((self.depth, self._fail_seq, rel, lineno, name, locator_arg))

    def _best_failed_call(self):
        best = None
        for item in self._failed_calls:
            if best is None or (item[0], item[1]) > (best[0], best[1]):
                best = item
        return best

    def _end_keyword(self, name, attrs):
        kind = attrs.get('type')
        if self.depth == 1 and kind in ('Setup', 'Teardown'):
            self._finish_stage(kind, attrs)
            return
        if self.depth == 1 and kind == 'Keyword':
            ok = attrs.get('status') == 'PASS'
            elapsed = attrs.get('elapsedtime')
            ms = None
            if elapsed is not None:
                ms = max(0, int(elapsed) - int(self.waited_ms))
            self._mark(status='ok' if ok else 'failed', ms=ms,
                       error=None if ok else (self.last_error or '这一步执行失败'))
            self.waited_ms = 0
            self.index += 1
            if ok:
                # 一步成功就走干净：不清的话，停下时会显示上一步内部最后一行，
                # 看起来像「停在了那里」，实际那行已经执行完了。
                self._save(status='running', current=self.index, frame=None)
            else:
                message = self.last_error or '这一步执行失败'
                # 失败**保留** frame：出错的那一行正是用户最想看到的东西。
                self._save(status='failed', error=message, current=self.index,
                           browser='open', inside=False, can_into=False)
                self.last_error = ''
                self.step_failed = True
                # 先落 failed 再探测：探测要跑一次页面脚本，别让界面等它才看到失败。
                self._probe(message)
                # 浏览器已经关了/崩了：没有现场可保，挂着只会让进程永远不收尾，
                # 运行记录也一直停在「执行中」。放它正常走完，由收尾把结果落成 failed。
                if self._browser_gone(message):
                    return
                # 失败即停，且**不往下走**：用例没结束，teardown 不会跑，
                # 浏览器窗口留在失败现场。
                if not self._gate(force_pause=True):
                    return
                self._save(status='running', error=None)

    def _stage_trace_path(self):
        """当前调用链，去掉空名并截到最近几层；控制结构保留，方便看出循环/忽略包裹。"""
        names = []
        for item in self.stack:
            short = _short(item.get('name') or '')
            if short:
                names.append(short[:120])
        return names[-STAGE_TRACE_PATH_ITEMS:]

    def _remember_stage_issue(self, name, attrs):
        """记下前置/后置内部的一次失败，即使外层把它 ignore 掉、最终阶段是 PASS。

        同一个关键字/位置/错误重复出现（例如拼图循环 50 次）时只累加 count，
        否则一个循环就能把 state.json 和 AI 提示词撑爆。
        """
        if not self.stage or not self.stack:
            return
        frame = self.stack[-1]
        lineno = frame.get('line')
        rel = ''
        owner = None
        for item in reversed(self.stack):
            body = item.get('body')
            if body:
                owner = item
                break
        if owner:
            body = owner.get('body') or {}
            rel = body.get('file') or ''
            if not lineno:
                # 顶层 Setup 自身失败时 frame.line 为空，用关键字定义行兜底；
                # 嵌套库关键字没有正文时，用最近有正文的调用行兜底。
                lineno = (body.get('lineno') if owner is frame else owner.get('line'))
        elif frame:
            rel = self.state.get('file') or ''

        message = str(self.last_error or (attrs or {}).get('message') or '').strip()
        message = message[:STAGE_TRACE_MESSAGE_CHARS]
        path = self._stage_trace_path()
        ignored = any(
            _norm(item.get('name') or '') in STAGE_SWALLOWERS
            for item in self.stack[:-1]
        )
        key = (_norm(name), rel, lineno, message)
        for issue in self._stage_issues:
            if issue.get('_key') == key:
                issue['count'] = int(issue.get('count') or 1) + 1
                issue['ignored'] = bool(issue.get('ignored') or ignored)
                if not issue.get('path') and path:
                    issue['path'] = path
                return
        if len(self._stage_issues) >= STAGE_TRACE_MAX_ISSUES:
            return
        self._stage_issues.append({
            '_key': key,
            'keyword': _short(name),
            'status': 'FAIL',
            'message': message,
            'file': rel,
            'line': lineno or None,
            'path': path,
            'ignored': ignored,
            'count': 1,
        })

    def _record_stage_trace(self, stage, attrs, elapsed_ms=None):
        """把当前阶段摘要追加到 state.stage_trace，并清空内存中的临时收集器。"""
        issues = []
        for raw in self._stage_issues:
            issues.append({k: v for k, v in raw.items() if k != '_key'})
        block = {
            'stage': stage,
            'name': self._stage_name,
            'status': str((attrs or {}).get('status') or '').upper(),
            'ms': elapsed_ms,
            'issues': issues,
        }
        trace = list(self.state.get('stage_trace') or [])
        trace.append(block)
        self.state['stage_trace'] = trace[-STAGE_TRACE_MAX_BLOCKS:]
        self._stage_name = ''
        self._stage_issues = []
        self._stage_started = 0.0

    def _finish_stage(self, kind, attrs):
        """前置/后置跑完。失败时留在现场——这一步挂了，用例体一步都不会执行。

        这类失败在步骤表里**没有落点**（一步都还没开始），所以只能写进 error +
        stage。不卡住的话 teardown 会立刻把浏览器关掉，唯一的现场也丢了。
        """
        stage = self.stage or ('suite_' + kind.lower())
        self.stage = None
        elapsed_ms = _elapsed_ms(attrs)
        if elapsed_ms is None and self._stage_started:
            elapsed_ms = max(0, int((time.monotonic() - self._stage_started) * 1000))
        self._record_stage_trace(stage, attrs, elapsed_ms)
        if attrs.get('status') == 'PASS':
            # PASS 也要落盘：外层过了，但 issues 里可能有被 ignore 掉的真实失败。
            # 同时清掉当前 stage：后置跑完后状态文件里不能再挂着 suite_teardown，
            # 否则「继续执行脚本」跑完收尾时界面还会误以为停在后置阶段。
            self._save(stage=None, stage_trace=self.state.get('stage_trace') or [])
            return
        self.suite_stage = stage
        self.suite_error = self.last_error or attrs.get('message') or '这一步执行失败'
        self.result = 'FAIL'
        self.last_error = ''
        self._save(status='failed', error=self.suite_error, current=self.index,
                   browser='open', stage=stage, inside=False, can_into=False)
        # 前置/后置失败也要留现场探测；它没占步骤号，不能拿用例第一步的文本去解析。
        self._probe(self.suite_error, include_step=False)
        # 前置/后置失败也一样：浏览器都没了，保现场没有意义，直接放行收尾。
        if self._browser_gone(self.suite_error):
            return
        if not self._gate(force_pause=True):
            return
        self._save(status='running', error=None, stage=None)

    def end_test(self, name, attrs):
        """用例级结果。前置失败时用例被直接判 FAIL，测试体里一个关键字都不会有——
        这时只有这里能拿到 robot 的判词，所以要记下来给收尾用。"""
        self.in_test = False
        self.stage = None
        if attrs.get('status') == 'FAIL':
            self.result = 'FAIL'
            self.result_message = str(attrs.get('message') or self.result_message)

    def end_suite(self, name, attrs):
        """套件级结果。`Suite setup failed: ...` 的原文在这里，作为最后一道兜底。"""
        if attrs.get('status') == 'FAIL':
            self.result = 'FAIL'
            message = str(attrs.get('message') or '').strip()
            if message and not self.suite_error:
                self.result_message = message

    def log_message(self, message):
        if message.get('level') == 'FAIL':
            # 报错原文要完整给到界面：只留 400 字会把
            # 「is not clickable at point … Other element would receive the click…」这半句——恰恰是定位原因的半句——切掉。
            # 只留一个很大的上限防极端消息把 state.json 撑爆（实测最长 574 字）。
            self.last_error = str(message.get('message') or '')[:ERROR_TEXT_MAX]

    def close(self):
        if self.stopped:
            return
        # 这里原来无条件写 done。套件前置挂在登录上时用例体一步都没跑，步骤表全是
        # pending，界面就显示「已通过」——用户以为跑通了，实际一行都没执行。
        # 失败必须留得下来：前置/后置的失败优先，其次是用例体里已经标红的步骤失败。
        if self.suite_error:
            self._save(status='failed', error=self.suite_error, current=self.index,
                       stage=self.suite_stage, browser='closed')
            return
        if self.result == 'FAIL':
            error = self.result_message
            if not error:
                for item in reversed(self.state.get('steps') or []):
                    if item.get('status') == 'failed' and item.get('error'):
                        error = item.get('error')
                        break
            # 失败后用户点「继续执行脚本」跑完后置清理，用例本身仍然是失败的；
            # 不能因为 step_failed 已标红就写成 done，否则界面会显示「已通过」。
            self._save(status='failed', error=error or '用例执行失败',
                       current=self.index, stage=self.suite_stage, browser='closed')
            return
        self._save(status='done', current=self.index, stage=None, browser='closed')
