/* 调试拼接的开窗参数，集中一处：尺寸、位置、窗口名。
 *
 * 拼接 = 被测浏览器摆左 62%、调试栏窗口贴右 38%，两块铺满工作区。真正的摆位由后端
 * 用 Win32 做（页面拿不到另一个进程的窗口），这里只负责在点击的同一个手势里把窗口
 * 开出来，先给一个接近正确的位置和尺寸，后端再校准。
 *
 * 为什么不能在本页直接缩：本页是用户的应用窗口，缩窄后要恢复、还可能带着别的路由，
 * 而 window.resizeTo 对普通标签页无效。独立窗口才有自己的句柄和生命周期。
 */

// 浏览器占的比例，和 debug_dock.DEFAULT_RATIO 一致；右栏再窄步骤树就排不开了。
const BROWSER_RATIO = 0.62
const MIN_W = 420
const NAME = 'autocase-debug-dock'

export function dockUrl(router, payload) {
  // 调试栏窗口是后端用 --app 另起的 Edge，临时 profile 不共享主窗口的 localStorage。
  // 主题和配色必须跟 URL 一起带过去（index.html 的内联脚本会优先读这两个参数并写回
  // 本窗口），否则调试栏会掉回默认的浅色，和主窗口的深浅模式对不上。
  const root = document.documentElement
  const theme = root.dataset.theme === 'dark' ? 'dark' : 'light'
  const palette = root.dataset.palette || ''
  return new URL(dockHref(router, { ...payload, theme, palette }), window.location.origin).href
}

export function dockHref(router, { run, workspace, caseId, theme, palette }) {
  const query = { run, workspace, case: caseId, dock: '1' }
  if (theme === 'dark' || theme === 'light') query.theme = theme
  if (palette === 'indigo' || palette === 'sage' || palette === 'glacier') query.palette = palette
  return router.resolve({
    name: 'RunDebug',
    query,
  }).href
}

/* 预开必须在点击的同一个手势里调用：await 之后再 window.open，Chrome 不再把它
   当用户手势，直接拦掉。 */
export function openDockWindow(href = 'about:blank') {
  const availW = (window.screen && window.screen.availWidth) || 1920
  const availH = (window.screen && window.screen.availHeight) || 1040
  const width = Math.max(MIN_W, Math.round(availW * (1 - BROWSER_RATIO)))
  const left = Math.max(0, availW - width)
  return window.open(
    href,
    NAME,
    `popup=yes,width=${width},height=${availH},left=${left},top=0`
  )
}
