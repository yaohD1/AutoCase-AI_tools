<!-- 只读代码视图。给执行页右侧「代码」页签用：
     左侧文件行点 </> → 这里显示那个 .robot / .spec.ts 的源码。

     两个实现上的决定：
     1. 行号单独一列，靠 line-height 对齐而不是把行号拼进代码。拼进去的话复制
        会带行号，而且中文行宽不同容易错位。代码用 white-space:pre 不折行，
        每行高度恒定，行号列就是天然对齐的。
     2. 行号列 sticky left：横向滚动时停住，纵向滚动时跟内容一起走，不需要写
        scroll 监听去同步两个容器（那种同步在快速滚动时总会落后一帧）。 -->
<template>
  <div class="code-view">
    <div v-if="!file" class="code-hint">
      <div class="code-hint-ico">&lt;/&gt;</div>
      <p class="code-hint-title">还没选文件</p>
      <p class="code-hint-sub">把鼠标放到左侧文件名上，点 <b>&lt;/&gt;</b> 看它的脚本</p>
    </div>

    <template v-else>
      <div class="code-bar">
        <span class="code-bar-ico">&lt;/&gt;</span>
        <div class="code-bar-id">
          <div class="code-bar-name" :title="file.path">{{ file.name }}</div>
          <div v-if="fileDir" class="code-bar-dir">{{ fileDir }}</div>
        </div>
        <span v-if="data" class="code-bar-meta">{{ data.lines }} 行 · {{ sizeText }}</span>
        <button type="button" class="code-bar-btn" :disabled="!data" @click="copy">复制</button>
        <button type="button" class="code-bar-btn" :disabled="loading" @click="reload">刷新</button>
      </div>

      <div v-if="loading" class="code-hint is-quiet">
        <p class="code-hint-sub">正在读取 {{ file.name }}…</p>
      </div>

      <div v-else-if="error" class="code-hint">
        <div class="code-hint-ico is-bad">!</div>
        <p class="code-hint-title">读不到这个文件</p>
        <p class="code-hint-sub">{{ error }}</p>
        <button type="button" class="code-hint-btn" @click="reload">重试</button>
      </div>

      <template v-else>
        <div ref="bodyEl" class="code-body">
          <div class="code-grid">
            <div class="code-gutter" aria-hidden="true">
              <div v-for="n in lines" :key="n">{{ n }}</div>
            </div>
            <pre class="code-src"><code class="hljs" v-html="html"></code></pre>
          </div>
        </div>
        <div v-if="data?.truncated" class="code-note">
          文件较大，只显示前 {{ lines }} 行（编码 {{ data.encoding }}）
        </div>
      </template>
    </template>
  </div>
</template>

<script>
/* 这个 Map 必须放在这里，不能放进 <script setup>。
   script setup 里的顶层变量是「每个组件实例一份」——切页签时 CodeView 被卸载重建，
   缓存就跟着没了，于是每次切回来都要重新请求一次源码。
   写成普通 <script> 里的模块级变量，才能真的跨实例存活。 */
const sourceCache = new Map()
</script>

<script setup>
import { computed, nextTick, ref, watch } from 'vue'
import { ElMessage } from 'element-plus'
import api from '../api'
import { highlightCode } from '../utils/highlight'

const props = defineProps({
  // 工作区绝对路径，和左侧文件树用的是同一个
  workspace: { type: String, default: '' },
  // { path, name }：path 是相对工作区的路径，直接来自用例清单
  file: { type: Object, default: null }
})

const bodyEl = ref(null)
const loading = ref(false)
const error = ref('')
const data = ref(null)

// 按 workspace + path 缓存：切到报告再切回来不该重新请求
const cacheKey = () => `${props.workspace}::${props.file?.path || ''}`

const html = computed(() => {
  if (!data.value) return ''
  return highlightCode(data.value.content, data.value.language)
})
const lines = computed(() => data.value?.lines || 0)
// 目录先用路径自己推：文件还没读回来时文件条不该是空的，否则加载完会跳一下
const fileDir = computed(() => {
  if (data.value?.dir) return data.value.dir
  const path = props.file?.path || ''
  const cut = path.lastIndexOf('/')
  return cut > 0 ? path.slice(0, cut) : ''
})
const sizeText = computed(() => {
  const size = data.value?.size || 0
  if (size < 1024) return `${size} B`
  return `${(size / 1024).toFixed(1)} KB`
})

async function load(force = false) {
  const file = props.file
  if (!file?.path || !props.workspace) {
    data.value = null
    return
  }
  const key = cacheKey()
  if (!force && sourceCache.has(key)) {
    data.value = sourceCache.get(key)
    error.value = ''
    resetScroll()
    return
  }
  loading.value = true
  error.value = ''
  try {
    const { data: payload } = await api.getTestSource(props.workspace, file.path)
    data.value = payload
    sourceCache.set(key, payload)
    resetScroll()
  } catch (err) {
    data.value = null
    sourceCache.delete(key)
    error.value = err?.response?.data?.error || err?.message || '未知错误'
  } finally {
    loading.value = false
  }
}

function reload() {
  load(true)
}

function resetScroll() {
  nextTick(() => {
    if (bodyEl.value) bodyEl.value.scrollTop = 0
  })
}

async function copy() {
  if (!data.value) return
  const text = data.value.content
  try {
    await navigator.clipboard.writeText(text)
    ElMessage.success('已复制到剪贴板')
    return
  } catch (err) {
    // 剪贴板 API 在非安全上下文或权限被拒时不可用，退回到 textarea 选中复制
  }
  const holder = document.createElement('textarea')
  holder.value = text
  holder.setAttribute('readonly', '')
  holder.style.cssText = 'position:fixed;top:-1000px;opacity:0'
  document.body.appendChild(holder)
  holder.select()
  let ok = false
  try {
    ok = document.execCommand('copy')
  } catch (err) {
    ok = false
  }
  document.body.removeChild(holder)
  if (ok) ElMessage.success('已复制到剪贴板')
  else ElMessage.warning('复制失败，请手动选中代码复制')
}

watch(() => [props.workspace, props.file?.path], () => load(), { immediate: true })
</script>

<style scoped>
.code-view {
  flex: 1;
  min-height: 0;
  display: flex;
  flex-direction: column;
  /* 代码块在浅色主题下也是深底（tokens 里 --bg-code 两套都是深色），
     所以语法配色只需要一套，不用跟着主题切 */
  --c-comment: #6b7684;
  --c-keyword: #ff7b72;
  --c-string: #a5d6ff;
  --c-number: #79c0ff;
  --c-variable: #ffa657;
  --c-section: #d2a8ff;
  --c-meta: #7ee787;
  --c-line: 21px;
  /* 把整块代码收成一张独立的深色面板：圆角 + 边框，
     和外面浅色的报告区之间有一条清楚的边界，而不是一块直接贴上去的黑。
     文件条保持浅底（它用的是正文色变量），圆角裁切交给 overflow。 */
  margin-top: 10px;
  border: 1px solid var(--line-soft);
  border-radius: 10px;
  background: var(--bg-card);
  overflow: hidden;
  box-shadow: 0 1px 2px rgba(16, 24, 40, .06);
}

/* ---------- 文件条 ---------- */
.code-bar {
  flex: none;
  display: flex;
  align-items: center;
  gap: 9px;
  padding: 9px 14px;
  border-bottom: 1px solid var(--line-faint);
}
.code-bar-ico {
  flex: none;
  width: 22px;
  height: 22px;
  display: grid;
  place-items: center;
  border-radius: 5px;
  background: var(--accent-soft);
  color: var(--accent-ink);
  font: 600 10px/1 ui-monospace, Consolas, monospace;
}
.code-bar-id { flex: 1; min-width: 0; }
.code-bar-name {
  overflow: hidden;
  font: 500 12.5px/1.3 ui-monospace, Consolas, "Cascadia Mono", monospace;
  color: var(--ink);
  text-overflow: ellipsis;
  white-space: nowrap;
}
.code-bar-dir {
  margin-top: 2px;
  overflow: hidden;
  font: 11px/1.3 ui-monospace, Consolas, monospace;
  color: var(--faint);
  text-overflow: ellipsis;
  white-space: nowrap;
}
.code-bar-meta {
  flex: none;
  font-size: 11px;
  color: var(--faint);
  font-variant-numeric: tabular-nums;
}
.code-bar-btn {
  flex: none;
  padding: 3px 9px;
  border: 1px solid var(--line-soft);
  border-radius: 6px;
  background: var(--bg-sunken);
  color: var(--ink-2);
  font: inherit;
  font-size: 11.5px;
  cursor: pointer;
}
.code-bar-btn:hover:not(:disabled) { border-color: var(--line-field-hover); color: var(--ink); }
.code-bar-btn:disabled { opacity: .5; cursor: default; }

/* ---------- 代码区 ---------- */
.code-body {
  flex: 1;
  min-height: 0;
  overflow: auto;
  background: var(--bg-code);
  overscroll-behavior: contain;
}
.code-body::-webkit-scrollbar { width: 10px; height: 10px; }
.code-body::-webkit-scrollbar-thumb { background: #2f3742; border-radius: 5px; }
.code-body::-webkit-scrollbar-corner { background: transparent; }

.code-grid {
  display: flex;
  align-items: flex-start;
  min-width: min-content;
  padding: 10px 0 24px;
}
.code-gutter {
  position: sticky;
  left: 0;
  z-index: 1;
  flex: none;
  width: 46px;
  padding-right: 12px;
  text-align: right;
  color: #46505f;
  background: var(--bg-code);
  font: 12px/var(--c-line) ui-monospace, Consolas, "Cascadia Mono", monospace;
  font-variant-numeric: tabular-nums;
  user-select: none;
}
/* 行号列右侧一条极淡的分隔，横滚时不会和代码糊在一起 */
.code-gutter::after {
  content: "";
  position: absolute;
  top: 0;
  right: 0;
  bottom: 0;
  width: 1px;
  background: rgba(255, 255, 255, .05);
}
.code-src {
  flex: 1;
  min-width: min-content;
  margin: 0;
  padding: 0 20px 0 14px;
  background: none;
  font: 12px/var(--c-line) ui-monospace, Consolas, "Cascadia Mono", monospace;
  tab-size: 4;
}
.code-src code {
  display: block;
  background: none;
  color: var(--bg-code-ink);
  white-space: pre;
}

/* ---------- 语法配色（自己接 highlight.js 的 token 类） ---------- */
.code-src :deep(.hljs-comment),
.code-src :deep(.hljs-quote) { color: var(--c-comment); font-style: italic; }
.code-src :deep(.hljs-keyword),
.code-src :deep(.hljs-selector-tag),
.code-src :deep(.hljs-literal) { color: var(--c-keyword); }
.code-src :deep(.hljs-string),
.code-src :deep(.hljs-regexp),
.code-src :deep(.hljs-symbol) { color: var(--c-string); }
.code-src :deep(.hljs-number) { color: var(--c-number); }
.code-src :deep(.hljs-variable),
.code-src :deep(.hljs-template-variable),
.code-src :deep(.hljs-attr) { color: var(--c-variable); }
.code-src :deep(.hljs-section),
.code-src :deep(.hljs-title) { color: var(--c-section); font-weight: 600; }
.code-src :deep(.hljs-meta) { color: var(--c-meta); }
.code-src :deep(.hljs-built_in),
.code-src :deep(.hljs-type) { color: var(--c-number); }

/* ---------- 空态 / 错误态 ---------- */
.code-hint {
  flex: 1;
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  gap: 3px;
  padding: 24px;
  background: var(--bg-code);
  text-align: center;
}
.code-hint.is-quiet { background: none; }
.code-hint.is-quiet .code-hint-sub { color: var(--muted); }
.code-hint-ico {
  width: 38px;
  height: 38px;
  margin-bottom: 8px;
  display: grid;
  place-items: center;
  border: 1px dashed rgba(255, 255, 255, .16);
  border-radius: 9px;
  color: #5b6575;
  font: 600 12px/1 ui-monospace, monospace;
}
.code-hint-ico.is-bad { border-color: var(--danger-line); color: var(--danger); }
/* 空态压在深色代码底上：正文色在同底色下会灰掉看不清，统一用代码区的浅色字。 */
.code-hint-title { margin: 0; font-size: 13px; color: var(--bg-code-ink); }
.code-hint-sub { margin: 0; font-size: 11.5px; line-height: 1.7; color: #778295; }
.code-hint-sub b { color: var(--bg-code-ink); font-weight: 600; }
.code-hint-btn {
  margin-top: 10px;
  padding: 4px 12px;
  border: 1px solid var(--line-soft);
  border-radius: 6px;
  background: var(--bg-sunken);
  color: var(--ink-2);
  font: inherit;
  font-size: 11.5px;
  cursor: pointer;
}
.code-note {
  flex: none;
  padding: 6px 14px;
  border-top: 1px solid var(--line-faint);
  color: var(--warn);
  font-size: 11px;
}
</style>
