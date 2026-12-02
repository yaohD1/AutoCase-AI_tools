/* 品牌启动幕的节奏控制。
   幕布本体写在 index.html 里（#ac-boot），样式也是内联的 —— 首帧就得有它，
   等 Vue 挂载后再插一个全屏遮罩，中间那段正是「白屏 / 半截页面」最难看的时候。
   这里只管两件事：什么时候揭开、以及首页入场该往后推迟多少。

   三个数字就是整段节奏，改这里就够了：
     HOLD  幕布从「导航开始」起至少停多久 —— 现在是 3.3s：
           作画 2.82s（方框 → N → 蓝点 → 文字逐个描轮廓 1.82s → 同时填色 → 横线）
           + 收笔后静止 0.48s。
           原来写的是 4.12s（静止 1.3s）。但首屏那 0.9s 的渲染只能落在
           「作画结束之后」，也就是这段静止里，留得再长也只是把这段空白拉长。
           3.3s 是「作画收完 + 一点余量」，真正的揭幕时刻由下面 liftBoot 的
           两帧 rAF 兜底：首屏没渲染完就不会揭，所以调短不会露出半成品。
     PRE   首页淡入比幕布起手早多少毫秒 —— 必须早一点。CSS 动画的
           startTime 是「样式算完的第一帧」而不是写类的那一刻，实测比这里
           算的晚 100ms 出头；不提前的话，幕布已经把下半屏让开了，页面还是 0。
     LIFT  上升时长，必须和 index.html 里 boot-lift 的 .4s 一致 */

const HOLD = 3300
const PRE = 160
const LIFT = 400
/* 作画收笔的时刻：方框/N/文字都在 2.17s 收笔，蓝点 2.17–2.52s，横线 2.52–2.82s。
   之后才允许开始首屏渲染：渲染会占住主线程（83 步列表实测 0.9s），落在描边段里
   就是「动画卡一下」。留 80ms 余量给定时器抖动。 */
const DRAW_END = 2900

export function bootPending() {
  return document.documentElement.dataset.boot === '1'
}

/* 首屏渲染该推迟多久：没有幕布就是 0（行为和以前完全一致）。
   返回的是「距离作画收笔还有多少毫秒」，等于让渲染起在动画的静止段。
   已经过了作画段（加载本身就很慢）就返回 0：那时再等只是白等，
   而且动画早已播完，不会再有抢帧。 */
export function bootRenderDelay() {
  if (!bootPending()) return 0
  return Math.max(0, DRAW_END - performance.now())
}

/* 首页入场该推迟多久：没有幕布就是 0（行为和以前完全一致）。
   有幕布时写进 --boot-off 交给 CSS，让动画在首帧就处于 delay 阶段（opacity:0）——
   比「先不加类、揭幕后再补」可靠：后者会让已经在 DOM 里的元素先以 opacity:1
   亮一帧，再被拉回 0，也就是闪一下。 */
export function bootDelay() {
  return bootPending() ? Math.max(0, holdLeft() - PRE) : 0
}

function holdLeft() {
  // performance.now() 是相对导航开始的，所以加载慢的机器不会再多等这 1520ms，
  // 只有本地秒开时才会真的看到它
  return Math.max(0, HOLD - performance.now())
}

export function liftBoot() {
  const el = document.getElementById('ac-boot')
  // el 为空只可能是被 8s 兜底摘掉了，那时 data-boot 也已清掉，一起早退
  if (!bootPending() || !el) {
    if (el) el.remove()
    return
  }

  window.setTimeout(() => {
    // 等主线程真的空下来再揭幕：首屏渲染不是「mount 完就结束」，后面还有布局、
    // 首次绘制和字体落位的收尾（面板页实测挂载后仍有 200~300ms 的长任务）。
    // 到点直接加类的话，升起动画的第一帧正好撞在这些收尾工作上，看起来就是
    // 「动画末尾卡一下」——rAF 在主线程忙的时候不会回调，正好当「等空闲」用。
    requestAnimationFrame(() => requestAnimationFrame(() => {
      if (!el.isConnected) return
      el.classList.add('is-lift')
      // 动画走完再把节点摘掉：留着它虽然已经移出屏幕，但会一直占一个合成层
      window.setTimeout(() => {
        el.remove()
        document.documentElement.removeAttribute('data-boot')
      }, LIFT + 240)
    }))
  }, holdLeft())
}
