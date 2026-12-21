import { ref, computed } from 'vue'

/* ==================== 主题系统 ====================
   两件互相独立的事：
     1. 外观：light / dark / system —— 存 ac-theme
     2. 配色：indigo / sage / glacier —— 存 ac-palette

   浅色和深色是两套完整的 token，不是把浅色简单反色；
   每套配色都有自己的深色表面和强调色。切配色不会改变深浅模式，
   切深浅也不会丢掉当前配色。

   DOM 约定：
     <html data-palette="indigo|sage|glacier">
     <html data-theme="dark" class="dark"> 仅深色时存在
   Element Plus 的 dark/css-vars.css 认 html.dark；我们的 token 认 data-theme。
   两者必须同时设置，否则会一半暗一半亮。

   首屏由 index.html 的内联脚本先定好，这里负责运行时切换和跨标签同步。 */

const THEME_KEY = 'ac-theme'
const PALETTE_KEY = 'ac-palette'
const DEFAULT_PALETTE = 'indigo'

export const THEME_PALETTES = [
  {
    id: 'indigo',
    name: '靛蓝云白',
    lightName: '靛蓝云白',
    darkName: '靛蓝云白',
    desc: '低饱和靛蓝',
    darkDesc: '深海军蓝与靛蓝',
    light: { page: '#f4f6fb', card: '#ffffff', topbar: '#17223a', accent: '#3d5fe0', line: '#d2dbf0' },
    dark: { page: '#101521', card: '#171e2e', topbar: '#0d1528', accent: '#5574f4', line: '#33405b' },
  },
  {
    id: 'sage',
    // 浅色是暖白 + 松石绿；深色不沿用绿色底，换成石墨 + 暖铜的“石墨琥珀”。
    name: '暖调双生',
    lightName: '松石暖白',
    darkName: '石墨琥珀',
    desc: '暖白与松石绿',
    darkDesc: '石墨底与暖铜',
    light: { page: '#f4f2ec', card: '#fffdf9', topbar: '#1b2f27', accent: '#0f7b68', line: '#bed2c7' },
    dark: { page: '#17181b', card: '#212226', topbar: '#1a1b1f', accent: '#b97042', line: '#3a3a3f' },
  },
  {
    id: 'glacier',
    name: '冰川海盐',
    lightName: '冰川海盐',
    darkName: '冰川海盐',
    desc: '浅海盐与深青',
    darkDesc: '深海盐与青色',
    light: { page: '#f1f6f7', card: '#ffffff', topbar: '#12313b', accent: '#0b7f90', line: '#bcd7db' },
    dark: { page: '#0e1a1e', card: '#14242a', topbar: '#0d242b', accent: '#1e98aa', line: '#2c4851' },
  },
]

const PALETTE_IDS = THEME_PALETTES.map(p => p.id)
const APPEARANCE_VALUES = ['light', 'dark', 'system']

const media = typeof window !== 'undefined' && window.matchMedia
  ? window.matchMedia('(prefers-color-scheme: dark)')
  : null

function readAppearance() {
  try {
    const value = localStorage.getItem(THEME_KEY)
    return APPEARANCE_VALUES.includes(value) ? value : 'system'
  } catch (e) {
    return 'system'
  }
}

function readPalette() {
  try {
    const value = localStorage.getItem(PALETTE_KEY)
    return PALETTE_IDS.includes(value) ? value : DEFAULT_PALETTE
  } catch (e) {
    return DEFAULT_PALETTE
  }
}

function persist(key, value) {
  try {
    localStorage.setItem(key, value)
  } catch (e) { /* 隐私模式下写不进去就算了，本次会话仍然生效 */ }
}

const appearance = ref(readAppearance())
const palette = ref(readPalette())
const systemDark = ref(media ? media.matches : false)

// 对外的 theme 仍是最终解析出来的 'light' / 'dark'，
// Recording / RecordingRecords 传给后端窗口的字段不用改。
const theme = computed(() => {
  if (appearance.value === 'system') return systemDark.value ? 'dark' : 'light'
  return appearance.value
})
const isDark = computed(() => theme.value === 'dark')

function currentPaletteMeta() {
  return THEME_PALETTES.find(p => p.id === palette.value) || THEME_PALETTES[0]
}

function apply() {
  if (typeof document === 'undefined') return
  const root = document.documentElement
  root.dataset.palette = palette.value

  if (isDark.value) {
    root.dataset.theme = 'dark'
    root.classList.add('dark')
  } else {
    delete root.dataset.theme
    root.classList.remove('dark')
  }

  // 移动端地址栏、表单控件（滚动条、日期选择器）都读这个
  const meta = document.querySelector('meta[name="theme-color"]')
  if (meta) {
    const entry = currentPaletteMeta()
    meta.setAttribute('content', isDark.value ? entry.dark.page : entry.light.page)
  }
}

function setAppearance(next) {
  if (!APPEARANCE_VALUES.includes(next)) return
  appearance.value = next
  apply()
  persist(THEME_KEY, next)
}

function setPalette(next) {
  if (!PALETTE_IDS.includes(next)) return
  palette.value = next
  apply()
  persist(PALETTE_KEY, next)
}

function toggle() {
  setAppearance(isDark.value ? 'light' : 'dark')
}

// 首次进入还没有手动选过外观时，跟随系统；系统变了就实时更新。
// 用户明确选了 light / dark 之后，不再跟着系统跑。
if (media) {
  const onChange = event => {
    systemDark.value = event.matches
    if (appearance.value === 'system') apply()
  }
  if (media.addEventListener) media.addEventListener('change', onChange)
  else if (media.addListener) media.addListener(onChange)
}

// 另一个标签页改了主题时，当前页也跟着变，避免两个窗口颜色不一致。
if (typeof window !== 'undefined') {
  window.addEventListener('storage', event => {
    if (event.key === THEME_KEY) {
      appearance.value = readAppearance()
      apply()
    } else if (event.key === PALETTE_KEY) {
      palette.value = readPalette()
      apply()
    }
  })
}

apply()

export function useTheme() {
  return {
    theme,
    isDark,
    appearance,
    palette,
    palettes: THEME_PALETTES,
    setAppearance,
    setPalette,
    toggle,
  }
}
