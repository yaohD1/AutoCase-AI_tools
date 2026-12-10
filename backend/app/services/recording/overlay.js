// 把一批匹配元素全部框出来并编号，用来让用户「人眼确认」生成时到底会点到谁。
//
// 三条硬要求（都有实测依据）：
// 1. 编号顺序必须等于 locator 的匹配顺序 —— 用户选「2 号」，生成就得写 nth(1)。
//    两套顺序必须来自同一次 evaluate_all，所以这个函数只接收一个现成的 els。
// 2. 坐标必须按「浮层所在坐标系」换算，不能直接把 getBoundingClientRect 写进 left/top。
//    页面用 html{zoom:1.25} 或 html{transform:scale(.9)} 做整站缩放时，浮层里的 px 会
//    被一起放大/缩小，而 rect 已经是缩放后的视觉值 —— 直接抄会再乘一次。实测 html
//    zoom 1.25 下框偏 +22px、宽 228 变 284。用探针反推系数再除回去（见 probe）。
// 3. 框要跟着页面走：滚动、缩放、布局变化之后不能停在原地。实测改一次缩放，元素
//    移到 99px，框还留在 71px —— 用户看到的「框不住」多半是这一下。
//
// 浮层不进 DOM 流、pointer-events:none：不能挡住被测页面本身的点击。
// 页面导航后 document 换掉，浮层自然消失，不需要额外清理。
(els, active) => {
  const OLD = document.getElementById('__autocase_boxes');
  if (OLD) {
    // 上一批框的滚动 / 尺寸监听要先摘掉，否则每开一次定位详情就多一套监听。
    try { if (typeof OLD.__acCleanup === 'function') OLD.__acCleanup(); } catch (e) { /* 忽略 */ }
    OLD.remove();
  }

  const layer = document.createElement('div');
  layer.id = '__autocase_boxes';
  layer.setAttribute('data-autocase-overlay', '1');
  layer.style.cssText =
    'position:absolute;left:0;top:0;width:0;height:0;z-index:2147483647;pointer-events:none';

  // 坐标探针：一个看不见的 100×100 方块。它和框在同一个坐标系里，读它的 rect 就能
  // 同时得到「这个坐标系被缩了多少」和「原点在哪」两件事：
  //   缩放 = 探针实际宽度 / 100，原点 = 探针的 left/top。
  // 反过来把每个元素的 rect 先减原点、再除以缩放，换算成这个坐标系里的 px。
  // 正常页面下这两个值分别是 1 和 (-scrollX, -scrollY)，退化成原来的 rect + scrollX/Y。
  const probe = document.createElement('div');
  probe.id = '__autocase_probe';
  probe.style.cssText =
    'position:absolute;left:0;top:0;width:100px;height:100px;visibility:hidden';
  layer.appendChild(probe);
  // 必须先挂上再读 rect：没进文档的节点 getBoundingClientRect 全是 0。
  document.documentElement.appendChild(layer);

  const ROW_SELECTOR = 'tr, li, [role=row], [role=listitem], dd, article';
  const clean = (s) => (s || '').replace(/\s+/g, ' ').trim();

  // 必须先滚动、再算坐标：滚动会改变 getBoundingClientRect 的结果，
  // 反过来做（先画后滚）框就会整体偏移一个滚动距离。
  // behavior:'instant' 是必须的：页面自己声明了 scroll-behavior:smooth 时，
  // scrollIntoView 会把滚动交给一个动画，紧接着读到的 rect 还是滚动前的位置。
  if (els[active]) {
    try {
      els[active].scrollIntoView({ block: 'center', inline: 'nearest', behavior: 'instant' });
    } catch (e) { /* 老浏览器不认 behavior，退回默认 */ }
  }

  const frameOf = () => {
    const pr = probe.getBoundingClientRect();
    return {
      sx: pr.width / 100 || 1,
      sy: pr.height / 100 || 1,
      x0: pr.left,
      y0: pr.top
    };
  };

  // 把一个框摆到元素身上。元素已经不在文档里 / 尺寸为 0 时返回 null，框收起来。
  const place = (box, el, f) => {
    const rect = el.getBoundingClientRect();
    if (!rect.width && !rect.height) {
      box.style.display = 'none';
      return null;
    }
    box.style.display = 'block';
    box.style.left = ((rect.left - f.x0) / f.sx - 3) + 'px';
    box.style.top = ((rect.top - f.y0) / f.sy - 3) + 'px';
    box.style.width = (rect.width / f.sx + 6) + 'px';
    box.style.height = (rect.height / f.sy + 6) + 'px';
    return rect;
  };

  const items = [];
  const pairs = [];

  els.forEach((el, i) => {
    const rect = el.getBoundingClientRect();
    const visible = rect.width > 0 && rect.height > 0;
    const row = el.closest(ROW_SELECTOR);
    items.push({
      index: i,
      tag: el.tagName.toLowerCase(),
      text: clean(el.innerText || el.value || '').slice(0, 40),
      row: row ? clean(row.innerText).slice(0, 40) : null,
      visible: visible
    });
    if (!visible) return;

    const on = i === active;
    const box = document.createElement('div');
    box.style.cssText = [
      'position:absolute',
      'box-sizing:border-box',
      'border-radius:4px',
      'border:2px ' + (on ? 'solid #ff3b30' : 'dashed #8e8e93'),
      on ? 'background:rgba(255,59,48,.10)' : 'background:transparent'
    ].join(';');

    const badge = document.createElement('div');
    badge.textContent = String(i + 1);
    // 徽标的位置也跟着「靠上还是靠下」翻，统一在 layout 里算。
    badge.style.cssText = [
      'position:absolute',
      'padding:0 5px',
      'font:600 11px/16px -apple-system,"Segoe UI",sans-serif',
      'color:#fff',
      'background:' + (on ? '#ff3b30' : '#8e8e93')
    ].join(';');
    box.appendChild(badge);
    layer.appendChild(box);
    pairs.push({ el: el, box: box, badge: badge });
  });

  const layout = () => {
    const f = frameOf();
    pairs.forEach((row) => {
      if (!row.el.isConnected) {
        row.box.style.display = 'none';
        return;
      }
      const rect = place(row.box, row.el, f);
      if (!rect) return;
      // 元素贴着视口顶部时，编号放上面会被裁掉，改放框内。
      const above = rect.top > 25;
      row.badge.style.left = above ? '-2px' : '0px';
      row.badge.style.top = above ? '-19px' : '0px';
      row.badge.style.borderRadius = above ? '3px 3px 3px 0' : '3px 0 3px 3px';
    });
  };
  layout();

  // 跟随：滚动（capture 才能收到内部滚动容器的 scroll，scroll 本身不冒泡）、
  // 窗口尺寸变化（浏览器缩放也会来这一下）、以及元素自身尺寸变化（布局重排）。
  // 全部走 rAF 节流：一次滚动能来几十条事件，逐条重排会卡。
  let raf = 0;
  const schedule = () => {
    if (raf) return;
    raf = requestAnimationFrame(() => {
      raf = 0;
      if (!layer.isConnected) return;
      layout();
    });
  };
  window.addEventListener('scroll', schedule, true);
  window.addEventListener('resize', schedule);
  let ro = null;
  if (typeof ResizeObserver === 'function') {
    ro = new ResizeObserver(schedule);
    pairs.forEach((row) => {
      try { ro.observe(row.el); } catch (e) { /* 忽略 */ }
    });
  }

  // 元素可能被页面自己换掉（列表刷新、弹窗关闭、下拉收起），这种变化既不滚动也不改
  // 尺寸，上面三套监听都收不到，框会停在空气上。用一个低频看门狗查连接状态：
  // MutationObserver 在频繁重渲染的页面上每次改动都会回调，而这里最多几十个元素。
  let watch = 0;
  const sweep = () => {
    if (!layer.isConnected) {
      clearInterval(watch);
      return;
    }
    if (pairs.some((row) => !row.el.isConnected)) layout();
  };
  watch = setInterval(sweep, 400);

  layer.__acCleanup = () => {
    window.removeEventListener('scroll', schedule, true);
    window.removeEventListener('resize', schedule);
    if (ro) ro.disconnect();
    if (watch) {
      clearInterval(watch);
      watch = 0;
    }
    if (raf) {
      cancelAnimationFrame(raf);
      raf = 0;
    }
  };

  return items;
}
