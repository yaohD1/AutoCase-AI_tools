<template>
  <div id="app" :class="{ 'is-panel-mode': panelMode, 'is-workspace': workspaceMode }">
    <el-container>
      <el-header v-if="!panelMode">
        <div class="header-content">
          <div class="brand" @click="$router.push('/')">
            <svg class="brand-logo" viewBox="0 0 24 24" width="24" height="24">
              <rect x="1.25" y="1.25" width="21.5" height="21.5" rx="5.5" fill="none" stroke="rgba(255,255,255,.55)" stroke-width="1.25"/>
              <path d="M7.5 15.5v-7l4.5 7v-7" fill="none" stroke="#ffffff" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round"/>
              <circle cx="16.5" cy="12" r="1.6" fill="#60a5fa"/>
            </svg>
            <span class="brand-name">AutoCase</span>
            <span class="brand-divider">/</span>
            <span class="brand-sub">Test Case Generator</span>
          </div>
          <div class="head-actions">
            <!-- 主题面板：外观（浅 / 深 / 自动）和配色分开选。
                 点配色立即生效，不关闭面板，方便来回对比。 -->
            <el-popover
              placement="bottom-end"
              :width="388"
              trigger="click"
              popper-class="theme-popover"
              :show-arrow="false"
              :offset="12"
            >
              <template #reference>
                <el-button text class="head-btn" title="主题配色" aria-label="主题配色">
                  <el-icon :size="17"><Brush /></el-icon>
                </el-button>
              </template>
              <div class="theme-panel" role="dialog" aria-label="主题配色">
                <div class="theme-panel-head">
                  <div>
                    <div class="theme-panel-kicker">APPEARANCE</div>
                    <div class="theme-panel-title">主题与外观</div>
                  </div>
                  <span class="theme-panel-current">{{ activePaletteName }} · {{ isDark ? '深色' : '浅色' }}</span>
                </div>

                <div class="theme-section">
                  <div class="theme-section-label">外观模式</div>
                  <div class="appearance-seg" role="group" aria-label="外观模式">
                    <button
                      v-for="item in appearanceOptions"
                      :key="item.value"
                      type="button"
                      :class="['appearance-btn', { 'is-on': appearance === item.value }]"
                      :aria-pressed="appearance === item.value"
                      @click="setAppearance(item.value)"
                    >
                      <el-icon :size="14">
                        <Sunny v-if="item.value === 'light'" />
                        <Moon v-else-if="item.value === 'dark'" />
                        <Monitor v-else />
                      </el-icon>
                      <span>{{ item.label }}</span>
                    </button>
                  </div>
                </div>

                <div class="theme-section">
                  <div class="theme-section-label">主题配色 <span>点击立即预览</span></div>
                  <div class="theme-grid" role="group" aria-label="主题配色">
                    <button
                      v-for="item in palettes"
                      :key="item.id"
                      type="button"
                      :class="['theme-card', { 'is-on': palette === item.id }]"
                      :aria-pressed="palette === item.id"
                      @click="setPalette(item.id)"
                    >
                      <span class="theme-swatch" :style="previewStyle(item)" aria-hidden="true">
                        <span class="sw-half sw-light">
                          <i class="sw-top"></i>
                          <i class="sw-card"><b></b><b></b></i>
                          <i class="sw-accent"></i>
                        </span>
                        <span class="sw-half sw-dark">
                          <i class="sw-top"></i>
                          <i class="sw-card"><b></b><b></b></i>
                          <i class="sw-accent"></i>
                        </span>
                        <span v-if="palette === item.id" class="theme-card-check">
                          <el-icon :size="10"><Check /></el-icon>
                        </span>
                      </span>
                      <span class="theme-card-name">{{ paletteLabel(item) }}</span>
                      <span class="theme-card-desc">{{ paletteDesc(item) }}</span>
                    </button>
                  </div>
                </div>

                <div class="theme-panel-foot">
                  <span class="theme-panel-dot"></span>
                  每套配色都有独立深色版 · 切换配色不会改变深浅模式
                </div>
              </div>
            </el-popover>

            <!-- 保留原来的一键切换：深色时显示太阳，浅色时显示月亮。 -->
            <el-button
              text
              class="head-btn"
              :title="isDark ? '切换到浅色' : '切换到深色'"
              :aria-label="isDark ? '切换到浅色' : '切换到深色'"
              @click="toggle"
            >
              <el-icon :size="17">
                <Sunny v-if="isDark" />
                <Moon v-else />
              </el-icon>
            </el-button>
            <el-button @click="$router.push('/settings')" text class="head-btn" title="设置">
              <el-icon :size="18"><Setting /></el-icon>
            </el-button>
          </div>
        </div>
      </el-header>
      <el-main>
        <!-- 换页记号：只有真正跳转才扫一次，首屏进入与面板模式都不出。
             靠 :key 换新节点让 CSS 动画重播，不用计时器收尾。 -->
        <div v-if="!panelMode && navTick" :key="navTick" class="nav-line"></div>
        <router-view v-slot="{ Component }">
          <!-- 只定义了 enter（见 motion.css），离开本来就是瞬时的，不要加 mode="out-in"：
               out-in 会等待旧页的离开钩子，和 keep-alive 缓存一起遇到调试页这种固定层根节点时，
               返回后路由虽已切换、afterLeave 却可能不回调，新页面就再也不挂载（整块空白）。 -->
          <transition name="page">
            <keep-alive>
              <component :is="Component" :key="pageKey" />
            </keep-alive>
          </transition>
        </router-view>
      </el-main>
    </el-container>
  </div>
</template>

<script setup>
import { computed, ref, watchEffect } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { Brush, Check, Monitor, Moon, Setting, Sunny } from '@element-plus/icons-vue'
import { useTheme } from './composables/useTheme'

const { isDark, toggle, appearance, palette, palettes, setAppearance, setPalette } = useTheme()

const appearanceOptions = [
  { value: 'light', label: '浅色' },
  { value: 'dark', label: '深色' },
  { value: 'system', label: '自动' },
]
const activePalette = computed(() => palettes.find(p => p.id === palette.value) || palettes[0])
const activePaletteName = computed(() => paletteLabel(activePalette.value))

// 同一套配色的浅色和深色可以有不同名字：
// 例如第二套浅色叫“松石暖白”，深色叫“石墨琥珀”。
function paletteLabel(item) {
  return isDark.value ? (item.darkName || item.name) : (item.lightName || item.name)
}
function paletteDesc(item) {
  return isDark.value ? (item.darkDesc || item.desc) : item.desc
}

function previewStyle(item) {
  return {
    '--sw-light-page': item.light.page,
    '--sw-light-card': item.light.card,
    '--sw-light-top': item.light.topbar,
    '--sw-light-line': item.light.line,
    '--sw-light-accent': item.light.accent,
    '--sw-dark-page': item.dark.page,
    '--sw-dark-card': item.dark.card,
    '--sw-dark-top': item.dark.topbar,
    '--sw-dark-line': item.dark.line,
    '--sw-dark-accent': item.dark.accent,
  }
}

// 录制编排面板（?panel=1）、嵌入外壳（?embed=1）、调试栏（?dock=1）都是工具窗：
// 去掉顶部导航和页面留白，把整块高度让给内容——调试栏只有 556 宽，顶栏那一条
// 既占地方又没用。
const route = useRoute()
const router = useRouter()
const panelMode = computed(() => route.query.panel === '1' || route.query.embed === '1'
  || route.query.dock === '1')

// 每次真实换页 +1，绑在导航线上当 key。
// from.name 为空说明还是首次进入（START_LOCATION），那时不该扫线 ——
// 首屏有自己的阶梯入场，再来一根线就成加载条了。
// 只有 query 变化（比如面板开关）不算换页，页面本身没动。
const navTick = ref(0)
router.beforeEach((to, from) => {
  if (!from.name || to.path === from.path) return
  navTick.value += 1
})

// 组件 key：同一个页面只是 query 变了（「重新开始」换 run）不该整页重建。
// 整页重建会走进场动画——在 --app 无壳窗口里偶发停在 opacity:0，看着就是一片白，
// 而调试页本来就按 runId 重新拉数据，重建纯属多余。别的页面仍按 fullPath 换 key，
// 录制面板这类靠 query 切形态的页面行为不变。
const pageKey = computed(() => (route.name === 'RunDebug' ? route.path : route.fullPath))

// 录制/生成记录是「一屏看完」的工作页：收掉 body 的 8px 默认边距和多余的页面留白，避免 16px 溢出滚出滚动条。
const workspaceMode = computed(() => !panelMode.value && route.path.startsWith('/recording'))
// 独立录制面板窗口（?panel=1）默认按 90% 缩放：窗口尺寸不变，一屏多放些内容。
// 嵌入模式（?embed=1）和主窗口不缩放；调试栏也不是录制面板。
const recordingPanelWindow = computed(() => route.query.panel === '1')

watchEffect(() => {
  document.body.classList.toggle('immersive', panelMode.value || workspaceMode.value)
  document.body.classList.toggle('recording-panel-zoom', recordingPanelWindow.value)
})
</script>

<style>
#app {
  font-family: var(--sans, 'Inter Variable', 'Noto Sans SC Variable', -apple-system, 'PingFang SC', 'Microsoft YaHei UI', sans-serif);
  min-height: 100vh;
  -webkit-font-smoothing: antialiased;
  /* 可变字体默认会做伪粗体/伪斜体，中文一伪粗就糊；关掉，粗体只认真实字重 */
  font-synthesis: none;
}

/* 顶栏：一件深色横条压在页面上方就够，不加渐变之外的装饰。
   去掉了阴影 —— 卡片上没有投影之后，顶栏下面一坨柔光反而显得脏。 */
.el-header {
  background: var(--topbar);
  border-bottom: 1px solid var(--topbar-line);
  height: 56px;
  display: flex;
  align-items: center;
  padding: 0 28px;
  position: sticky;
  top: 0;
  z-index: 100;
}

.header-content {
  width: 100%;
  display: flex;
  justify-content: space-between;
  align-items: center;
}

.brand {
  display: flex;
  align-items: center;
  gap: 10px;
  cursor: pointer;
  user-select: none;
}

.brand-logo {
  flex-shrink: 0;
}
/* 顶栏 Logo 的框线和圆点跟着配色走；不写死蓝色圆点，否则松石/冰川主题会有一粒突兀的蓝。 */
.brand-logo rect { stroke: var(--brand-frame, rgba(255, 255, 255, .55)); }
.brand-logo circle { fill: var(--brand-dot, #60a5fa); }

.brand-name {
  font-size: 15px;
  font-weight: 600;
  color: #ffffff;
  letter-spacing: .01em;
}

.brand-divider {
  color: rgba(255, 255, 255, .22);
  font-size: 13px;
}

.brand-sub {
  font-size: 11.5px;
  color: rgba(255, 255, 255, .38);
  font-weight: 400;
  letter-spacing: .02em;
}

/* 顶栏右侧：深浅色 + 设置。两颗同样大小、同样克制，
   谁都不该比另一个更显眼 —— 这里没有主行动。 */
.head-actions {
  display: flex;
  align-items: center;
  gap: 2px;
}

.head-btn {
  width: 30px;
  height: 30px;
  padding: 0 !important;
  color: rgba(255, 255, 255, 0.55) !important;
  background: transparent !important;
  border: none !important;
  box-shadow: none !important;
  transition: color .16s ease, background .16s ease;
}

.head-btn:hover {
  color: #ffffff !important;
  background: rgba(255, 255, 255, 0.1) !important;
}

.el-main {
  /* 底色之上再铺一层极淡的顶光：纯灰的平面换成有一点纵深的画布。 */
  background: var(--page-glow), var(--bg-page);
  background-attachment: scroll, fixed;
  padding: 28px;
  min-height: calc(100vh - 56px);
  /* 导航线挂在这里的顶边，需要它当定位父级 */
  position: relative;
}

/* 编排面板窗口：无顶部导航、无留白、高度锁死一屏 */
#app.is-workspace .el-main {
  padding: 22px 32px;
}

#app.is-panel-mode .el-main {
  padding: 0;
  min-height: 100vh;
  height: 100vh;
  overflow: hidden;
}

/* 录制面板窗口默认 90% 缩放（等同浏览器缩放到 90% 的观感）：
   窗口物理大小不动，内容按 90% 排，一屏多看几行。
   zoom 放在 body 上，append-to-body 的弹窗 / 浮层也会一起缩放；
   body 和面板容器按 1/0.9 放大布局尺寸，视觉上仍铺满整扇窗口，不留下空白边。 */
body.recording-panel-zoom {
  zoom: 0.9;
  width: calc(100vw / 0.9);
  height: calc(100vh / 0.9);
  overflow: hidden;
}
body.recording-panel-zoom #app.is-panel-mode .el-main,
body.recording-panel-zoom .recording-page.is-panel {
  height: calc(100vh / 0.9);
  min-height: calc(100vh / 0.9);
}

/* body 默认有 8px margin：不抹掉的话 #app 的 100vh 会多出 16px，
   每个普通页面右侧都挂着一条空滚动条。原来只在 immersive 下修了。 */
body { margin: 0; }

/* 底色挂在 html/body 上：页面比视口短时，下面露出来的那块不能是浏览器默认白 */
html,
body { background: var(--bg-page); }

/* 全屏工作区：锁掉 body 滚动，避免内部两列滚动时外层跟着晃 */
body.immersive { margin: 0; overflow: hidden; }

/* ========== 全局 Element Plus 组件样式统一 ========== */

/* 按钮 */
.el-button {
  border-radius: var(--radius-ctl);
  font-weight: 500;
  letter-spacing: -0.2px;
  transition: all 0.2s;
}
/* plain 变体必须排除：它靠 --el-color-primary-light-9 之类的浅色变量画底，
   这里一刀切 background/color 会把底和字都涂成主色（实测调试页「AI 分析」变成
   一块没有文字的蓝块）。:not(.is-plain) 之后 plain 恢复 Element 自己的浅底 + 主色字。 */
.el-button--primary:not(.is-plain) {
  background: var(--accent);
  border-color: var(--accent);
  box-shadow: var(--shadow-primary);
}
.el-button--primary:not(.is-plain):hover {
  background: var(--accent-hover);
  border-color: var(--accent-hover);
  box-shadow: var(--shadow-primary-hover);
}
.el-button--primary:not(.is-plain):active {
  background: var(--accent-hover);
  border-color: var(--accent-hover);
}
.el-button--danger {
  background: var(--danger);
  border-color: var(--danger);
}
.el-button--danger:hover {
  background: var(--danger-hover);
  border-color: var(--danger-hover);
}
.el-button--success {
  background: var(--ok);
  border-color: var(--ok);
}
.el-button--success:hover {
  background: var(--ok);
  border-color: var(--ok);
}
.el-button--warning {
  border-radius: 10px;
}

/* 输入框 */
.el-input__wrapper {
  border-radius: var(--radius-ctl);
  box-shadow: 0 0 0 1px var(--line-field) inset;
  transition: box-shadow .16s ease;
}
.el-input__wrapper:hover {
  box-shadow: 0 0 0 1px var(--line-field-hover) inset;
}
.el-input.is-focus .el-input__wrapper {
  box-shadow: 0 0 0 2px rgba(0, 113, 227, 0.3) inset;
}

/* 表格 */
.el-table {
  border-radius: var(--radius-card);
  overflow: hidden;
  font-size: 14px;
  --el-table-bg-color: var(--bg-card);
  --el-table-tr-bg-color: var(--bg-card);
  --el-table-expanded-cell-bg-color: var(--bg-card);
  --el-table-border-color: var(--line-faint);
  --el-table-header-bg-color: var(--bg-card);
  --el-table-row-hover-bg-color: var(--bg-sunken);
  --el-table-text-color: var(--ink-2);
  --el-table-header-text-color: var(--muted);
}
.el-table th.el-table__cell {
  background: var(--bg-card);
  color: var(--ink-2);
  font-weight: 600;
  font-size: 13px;
}
.el-table [class*="el-table__fixed"] th.el-table__cell,
.el-table [class*="el-table__fixed"] td.el-table__cell {
  background: var(--bg-card) !important;
}
.el-table .el-table__cell {
  border-bottom: 1px solid var(--line-faint);
}

/* 对话框 */
.el-dialog {
  border-radius: var(--radius-card);
  background: var(--bg-card);
}
.el-dialog__header {
  padding: 20px 24px 0;
  font-weight: 600;
  color: var(--ink);
}
.el-dialog__body {
  padding: 20px 24px;
}
.el-overlay {
  background-color: var(--scrim);
}

/* 标签 */
.el-tag {
  border-radius: 6px;
  font-weight: 500;
}

/* 卡片 */
.el-card {
  border-radius: var(--radius-card);
  border: 1px solid var(--line-soft);
  background: var(--bg-card);
  box-shadow: none;
}
.el-card__header {
  border-bottom: 1px solid var(--line-soft);
  padding: 18px 24px;
  font-weight: 600;
  color: var(--ink);
}
.el-card__body {
  padding: 24px;
}

/* 分页 */
.el-pagination .btn-prev,
.el-pagination .btn-next,
.el-pager li {
  border-radius: 8px;
}

/* 表格内工具提示行 */
.el-table__empty-text {
  color: var(--muted);
}

/* 底部消息提示：底色跟着卡片走，只让图标带语义色。
   否则 Element 会拿 --el-color-*-light-9 当底，暗色下是一片半透明的绿/黄，
   飘在内容上既糊又读不清。 */
.el-message {
  border-radius: 10px;
  background: var(--bg-raised);
  border: 1px solid var(--line-soft);
  box-shadow: none;
}
.el-message .el-message__content { color: var(--ink-2); }
.el-message-box {
  border-radius: var(--radius-card);
  background: var(--bg-raised);
  border: 1px solid var(--line-soft);
}

/* 表格操作按钮对齐 */
.table-actions {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  white-space: nowrap;
}

/* ========== 主题与外观面板 ==========
   弹层 teleport 到 body，但仍在 <html> 下，会继承当前的 palette / dark 变量。
   所以切主题时面板自己也会一起变色。 */
.theme-popover.el-popper {
  padding: 0 !important;
  overflow: hidden;
  border: 1px solid var(--line-card-soft) !important;
  border-radius: 16px !important;
  background: var(--bg-raised) !important;
  color: var(--ink) !important;
  box-shadow: var(--shadow-dialog) !important;
}
.theme-panel {
  padding: 16px 16px 0;
  background: var(--bg-raised);
  color: var(--ink);
}
.theme-panel-head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 12px;
  margin-bottom: 14px;
}
.theme-panel-kicker {
  font-size: 9.5px;
  line-height: 1;
  font-weight: 700;
  letter-spacing: .12em;
  color: var(--faint);
}
.theme-panel-title {
  margin-top: 5px;
  font-size: 15px;
  line-height: 1.2;
  font-weight: 650;
  letter-spacing: -.01em;
  color: var(--ink);
}
.theme-panel-current {
  flex: none;
  margin-top: 1px;
  padding: 4px 7px;
  border: 1px solid var(--line-soft);
  border-radius: 6px;
  background: var(--bg-sunken);
  color: var(--muted);
  font-size: 10.5px;
  line-height: 1;
  white-space: nowrap;
}
.theme-section + .theme-section { margin-top: 14px; }
.theme-section-label {
  display: flex;
  align-items: baseline;
  justify-content: space-between;
  margin-bottom: 7px;
  font-size: 11px;
  font-weight: 600;
  color: var(--muted);
}
.theme-section-label span {
  font-size: 10px;
  font-weight: 400;
  color: var(--faint);
}
.appearance-seg {
  display: grid;
  grid-template-columns: repeat(3, 1fr);
  gap: 2px;
  padding: 3px;
  border: 1px solid var(--line-soft);
  border-radius: 10px;
  background: var(--bg-sunken);
}
.appearance-btn {
  height: 30px;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  gap: 6px;
  padding: 0 8px;
  border: 0;
  border-radius: 7px;
  background: transparent;
  color: var(--muted);
  font-size: 12px;
  font-weight: 500;
  cursor: pointer;
  transition: background .15s ease, color .15s ease, box-shadow .15s ease;
}
.appearance-btn:hover { color: var(--ink); }
.appearance-btn.is-on {
  background: var(--bg-card);
  color: var(--ink);
  font-weight: 600;
  box-shadow: 0 1px 3px rgba(16, 24, 40, .12), 0 0 0 1px var(--line-soft);
}
.theme-grid {
  display: grid;
  grid-template-columns: repeat(3, minmax(0, 1fr));
  gap: 8px;
}
.theme-card {
  position: relative;
  min-width: 0;
  padding: 7px 7px 8px;
  border: 1px solid var(--line-soft);
  border-radius: 11px;
  background: var(--bg-card);
  text-align: left;
  cursor: pointer;
  transition: border-color .15s ease, box-shadow .15s ease;
}
.theme-card:hover { border-color: var(--line-card-hover); }
.theme-card.is-on {
  border-color: var(--accent);
  box-shadow: 0 0 0 2px color-mix(in srgb, var(--accent) 16%, transparent);
}
.theme-card:focus-visible,
.appearance-btn:focus-visible {
  outline: 2px solid var(--focus-ring);
  outline-offset: 1px;
}
.theme-swatch {
  position: relative;
  height: 58px;
  display: flex;
  overflow: hidden;
  border: 1px solid var(--line-soft);
  border-radius: 7px;
}
.sw-half {
  position: relative;
  flex: 1;
  overflow: hidden;
}
.sw-light { background: var(--sw-light-page); }
.sw-dark { background: var(--sw-dark-page); }
.sw-top {
  position: absolute;
  left: 0;
  right: 0;
  top: 0;
  height: 10px;
  display: block;
}
.sw-light .sw-top { background: var(--sw-light-top); }
.sw-dark .sw-top { background: var(--sw-dark-top); }
.sw-card {
  position: absolute;
  left: 7px;
  top: 17px;
  width: 30px;
  height: 23px;
  display: flex;
  flex-direction: column;
  justify-content: center;
  gap: 3px;
  padding: 0 5px;
  border: 1px solid;
  border-radius: 4px;
  box-sizing: border-box;
}
.sw-light .sw-card { background: var(--sw-light-card); border-color: var(--sw-light-line); }
.sw-dark .sw-card { background: var(--sw-dark-card); border-color: var(--sw-dark-line); }
.sw-card b {
  display: block;
  height: 2px;
  border-radius: 1px;
  opacity: .35;
}
.sw-light .sw-card b { background: var(--sw-light-accent); }
.sw-dark .sw-card b { background: var(--sw-dark-accent); }
.sw-card b:last-child { width: 65%; opacity: .22; }
.sw-accent {
  position: absolute;
  left: 7px;
  bottom: 7px;
  width: 18px;
  height: 4px;
  display: block;
  border-radius: 2px;
}
.sw-light .sw-accent { background: var(--sw-light-accent); }
.sw-dark .sw-accent { background: var(--sw-dark-accent); }
.theme-card-check {
  position: absolute;
  top: 4px;
  right: 4px;
  width: 16px;
  height: 16px;
  display: grid;
  place-items: center;
  box-sizing: content-box;
  border: 2px solid var(--bg-card);
  border-radius: 50%;
  background: var(--accent);
  color: #fff;
}
.theme-card-name {
  display: block;
  margin-top: 7px;
  overflow: hidden;
  font-size: 11.5px;
  line-height: 1.25;
  font-weight: 650;
  color: var(--ink);
  white-space: nowrap;
  text-overflow: ellipsis;
}
.theme-card-desc {
  display: block;
  margin-top: 2px;
  overflow: hidden;
  font-size: 10px;
  line-height: 1.25;
  color: var(--muted);
  white-space: nowrap;
  text-overflow: ellipsis;
}
.theme-panel-foot {
  display: flex;
  align-items: center;
  gap: 6px;
  margin: 14px -16px 0;
  padding: 10px 16px;
  border-top: 1px solid var(--line-soft);
  background: var(--bg-sunken);
  color: var(--muted);
  font-size: 10.5px;
  line-height: 1.4;
}
.theme-panel-dot {
  width: 5px;
  height: 5px;
  flex: none;
  border-radius: 50%;
  background: var(--accent);
  box-shadow: 0 0 0 3px var(--accent-soft);
}
@media (max-width: 480px) {
  .theme-popover.el-popper { width: calc(100vw - 24px) !important; }
}
</style>
