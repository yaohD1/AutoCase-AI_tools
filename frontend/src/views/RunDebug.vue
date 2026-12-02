<template>
  <div class="rd-page">
    <header class="rd-head">
      <button type="button" class="rd-back" title="返回执行页" @click="leave">←</button>
      <div class="rd-title">
        <h1>调试执行</h1>
        <span class="rd-sub">{{ state.test || '（未命名用例）' }}</span>
      </div>
      <span :class="['rd-badge', state.status]">{{ statusText }}</span>
      <span v-if="breakCount" class="rd-badge brk" :title="`断点在第 ${[...breaks].join('、')} 步`">
        ● {{ breakCount }} 个断点
      </span>
      <span v-if="state.drift && state.drift.length" class="rd-badge warn"
            :title="`第 ${state.drift.join('、')} 步的关键字和源码对不上，行号可能偏了`">
        ⚠ {{ state.drift.length }} 步行号对不上
      </span>
      <div class="rd-actions">
        <el-button size="small" :loading="restarting" @click="restart">重新开始</el-button>
        <el-button size="small" text @click="leave">退出</el-button>
      </div>
    </header>

    <!-- 失败横幅：这是整个功能最要紧的一条信息——浏览器还在，可以去现场看。 -->
    <div v-if="state.status === 'failed'" class="rd-fail">
      <span class="rd-fail-dot"></span>
      <div class="rd-fail-body">
        <div class="rd-fail-title">第 {{ state.current || '?' }} 步失败{{ state.browser === 'open' ? ' · 浏览器窗口还开着' : '' }}</div>
        <div class="rd-fail-text">{{ state.error || '这一步执行失败' }}</div>
        <div class="rd-fail-hint">
          用例停在这里，收尾步骤（Close Browser）没有执行，所以窗口还在。
          可以切到浏览器查元素和页面状态；想接着看后面的步骤就点「继续」，想收工就点「停止」。
        </div>
      </div>
    </div>

    <div class="rd-body">
      <aside class="rd-side">
        <div class="rd-ctrl">
          <button type="button" class="rd-btn" :disabled="!canPlay"
                  :title="state.status === 'running' ? '暂停' : '继续'"
                  @click="togglePlay">
            <span v-if="state.status === 'running'" class="rd-ico-pause"><i></i><i></i></span>
            <span v-else class="rd-ico-play"></span>
          </button>
          <button type="button" class="rd-btn" title="下一步" :disabled="!canStep" @click="stepOnce">
            <span class="rd-ico-step"><i></i><b></b></span>
          </button>
          <button type="button" class="rd-btn" title="停止（会关掉浏览器）" :disabled="!canStop" @click="stopRun">
            <span class="rd-ico-stop"></span>
          </button>
          <span class="rd-count">{{ doneCount }} / {{ state.total || 0 }}</span>
        </div>

        <ol ref="listEl" class="rd-list">
          <li v-for="item in state.steps" :key="item.no"
              :class="['rd-step', item.status, { current: isCurrent(item),
                                                 'has-break': breaks.has(item.no) }]"
              :data-no="item.no"
              :title="`第 ${item.lineno} 行 · ${item.text || ''}\n点击在这里下断点 / 取消断点`"
              @click="toggleBreak(item.no)">
            <span class="rd-dot">
              <template v-if="item.status === 'ok'">✓</template>
              <template v-else-if="item.status === 'failed'">!</template>
              <template v-else-if="breaks.has(item.no)">●</template>
              <template v-else-if="isCurrent(item)">▶</template>
            </span>
            <span class="rd-no">{{ item.no }}</span>
            <span class="rd-name">{{ item.name }}</span>
            <span v-if="item.ms != null" class="rd-ms">{{ msText(item.ms) }}</span>
          </li>
          <li v-if="!state.steps || !state.steps.length" class="rd-step is-empty">暂无步骤</li>
        </ol>
      </aside>

      <section class="rd-code">
        <div class="rd-code-head">
          <span class="rd-code-file" :title="state.file">{{ state.file || '—' }}</span>
          <span v-if="currentStep" class="rd-code-pos">
            第 {{ currentStep.lineno }} 行 · 第 {{ currentStep.no }} 步
          </span>
        </div>
        <div ref="codeEl" class="rd-code-body">
          <div v-for="line in codeLines" :key="line.no"
               :class="['rd-line', lineClass(line)]" :data-line="line.no">
            <!-- 断点槽：只对「能执行的行」可点。Settings、注释、空行没有对应步骤，
                 点了也没意义，所以不渲染可点状态。 -->
            <span v-if="stepByLine[line.no]"
                  :class="['rd-gutter', { on: breaks.has(stepByLine[line.no].no) }]"
                  :title="breaks.has(stepByLine[line.no].no)
                    ? '取消断点' : `在第 ${stepByLine[line.no].no} 步下断点`"
                  @click.stop="toggleBreak(stepByLine[line.no].no)"></span>
            <span v-else class="rd-gutter is-blank"></span>
            <span class="rd-ln">{{ line.no }}</span>
            <span class="rd-src">{{ line.text }}</span>
          </div>
          <div v-if="codeError" class="rd-code-error">{{ codeError }}</div>
        </div>

        <!-- 当前关键字：上半栏是用例正文，位置不动；这里单独显示「正在执行的关键字体」。
             上下分栏而不是整份源码来回滚，是因为关键字定义通常在文件后半段，
             跳过去再跳回来会让人丢掉「现在在流程的哪一步」。 -->
        <section v-if="frameLines.length" class="rd-kw">
          <div class="rd-kw-head">
            <span class="rd-kw-badge">关键字内</span>
            <span class="rd-kw-path" :title="framePath">{{ framePath }}</span>
            <span class="rd-kw-pos">{{ frame && frame.lineno ? `第 ${frame.lineno} 行` : '行号未定位' }}</span>
          </div>
          <div ref="kwEl" class="rd-kw-body">
            <div v-for="line in frameLines" :key="line.no"
                 :class="['rd-line', { current: frame && frame.lineno === line.no }]"
                 :data-kw-line="line.no">
              <span class="rd-gutter is-blank"></span>
              <span class="rd-ln">{{ line.no }}</span>
              <span class="rd-src">{{ line.text }}</span>
            </div>
          </div>
        </section>
      </section>
    </div>
  </div>
</template>

<script setup>
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { ElMessage } from 'element-plus'
import api from '../api'

const route = useRoute()
const router = useRouter()

const EMPTY = { status: 'starting', steps: [], index: 0, total: 0, current: null,
                error: null, drift: [], browser: null, file: '', test: '', mode: 'pause',
                breaks: [], frame: null }
const state = ref({ ...EMPTY })
const codeLines = ref([])
const codeError = ref('')
const restarting = ref(false)
const listEl = ref(null)
const codeEl = ref(null)
const kwEl = ref(null)
// 断点：步骤号集合。前端是唯一真相，每次增删都把完整列表推给后端，
// 不做增量——连点两下时增量容易丢事件，而断点是用户能直接看见的东西。
const breaks = ref(new Set())
const breakCount = computed(() => breaks.value.size)

const runId = computed(() => route.query.run || '')
const workspace = computed(() => route.query.workspace || '')

const finished = computed(() => ['done', 'stopped'].includes(state.value.status))
const canPlay = computed(() => ['running', 'paused', 'failed', 'breakpoint'].includes(state.value.status))
const canStep = computed(() => ['paused', 'failed', 'breakpoint'].includes(state.value.status))
const canStop = computed(() => !finished.value && state.value.status !== 'starting')

const doneCount = computed(() => (state.value.steps || [])
  .filter(item => item.status === 'ok' || item.status === 'failed').length)

const STATUS_TEXT = {
  starting: '准备中', running: '运行中', paused: '已暂停', breakpoint: '断点',
  failed: '失败', done: '已完成', stopped: '已停止',
}
const statusText = computed(() => {
  const status = state.value.status
  if (status === 'failed') return `第 ${state.value.current || '?'} 步失败`
  if (status === 'breakpoint') return `断点 · 第 ${state.value.current || '?'} 步`
  return STATUS_TEXT[status] || status
})

// 当前步：失败时停在失败那一步，运行时是正在执行的那一步。
const currentStep = computed(() => {
  const no = state.value.current
  if (!no) return null
  return (state.value.steps || []).find(item => item.no === no) || null
})

// 关键字体内部的执行位置。后端给的是「哪一行 + 这个关键字在源码里的起止行」，
// 正文直接从这个已经加载好的 codeLines 里切，不用再发一份源码上来。
const frame = computed(() => state.value.frame || null)
const framePath = computed(() => (frame.value?.path || []).join(' › '))
const frameLines = computed(() => {
  const info = frame.value
  if (!info || !info.kw_start) return []
  // kw_end 是闭区间的行号，slice 的结束下标正好等于它。
  return codeLines.value.slice(info.kw_start - 1, info.kw_end)
})

// 一步一行，所以行号能直接反查步骤。源码解析失败时这个表是空的，
// 代码区退化成纯文本展示，不影响单步本身。
const stepByLine = computed(() => {
  const map = {}
  for (const item of state.value.steps || []) {
    if (item.lineno) map[item.lineno] = item
  }
  return map
})

function isCurrent(item) {
  return item.no === state.value.current
    && ['running', 'paused', 'failed', 'breakpoint'].includes(state.value.status)
}

// 一步几毫秒时写成 88ms，超过一秒写成 1.2s。整列数字窄，不换单位会撑开。
function msText(ms) {
  if (ms == null) return ''
  return ms >= 1000 ? `${(ms / 1000).toFixed(1)}s` : `${ms}ms`
}

function lineClass(line) {
  const step = stepByLine.value[line.no]
  if (!step) return ''
  const classes = []
  if (step.status === 'ok') classes.push('done')
  if (step.status === 'failed') classes.push('bad')
  if (breaks.value.has(step.no)) classes.push('has-break')
  if (isCurrent(step)) classes.push('current')
  return classes.join(' ')
}

// ---------- 断点 ----------

let breaksLoaded = false

async function toggleBreak(stepNo) {
  if (!stepNo) return
  const before = new Set(breaks.value)
  const next = new Set(before)
  if (next.has(stepNo)) next.delete(stepNo)
  else next.add(stepNo)
  breaks.value = next
  try {
    await api.setDebugBreaks(runId.value, [...next])
  } catch (error) {
    // 后端没收到就回滚：界面上有个红点、实际不会停，比不加更糟。
    breaks.value = before
    ElMessage.error(errorText(error))
  }
}

// ---------- 数据 ----------

function apply(data) {
  if (!data) return
  state.value = { ...EMPTY, ...data }
  // 断点只在首次加载时从后端同步：轮询间隔里用户刚点的那一下还没回写完成，
  // 每轮都覆盖会让红点闪一下又消失。之后前端就是唯一真相。
  if (!breaksLoaded && Array.isArray(data.breaks)) {
    breaks.value = new Set(data.breaks)
    breaksLoaded = true
  }
}

async function refresh() {
  if (!runId.value) return null
  try {
    const { data } = await api.getDebugRun(runId.value)
    apply(data)
    return data
  } catch (error) {
    // 轮询期间的网络抖动不该打断调试，下一轮再试。
    return null
  }
}

let pollTimer = null

function startPoll() {
  stopPoll()
  pollTimer = setInterval(async () => {
    const data = await refresh()
    if (data && finished.value) stopPoll()
  }, 300)
}

function stopPoll() {
  if (pollTimer) {
    clearInterval(pollTimer)
    pollTimer = null
  }
}

async function loadCode() {
  if (!workspace.value || !state.value.file) return
  try {
    const { data } = await api.getTestSource(workspace.value, state.value.file)
    codeLines.value = String(data.content || '').split('\n').map((text, i) => ({
      no: i + 1, text,
    }))
    codeError.value = ''
  } catch (error) {
    codeLines.value = []
    codeError.value = (error?.response?.data?.error) || '源码读不出来，右侧只显示步骤列表'
  }
}

// ---------- 控制 ----------

async function togglePlay() {
  const action = state.value.status === 'running' ? 'pause' : 'continue'
  try {
    const { data } = await api.controlDebugRun(runId.value, action)
    apply(data)
    if (!finished.value) startPoll()
  } catch (error) {
    ElMessage.error(errorText(error))
  }
}

async function stepOnce() {
  try {
    const { data } = await api.controlDebugRun(runId.value, 'step')
    apply(data)
    startPoll()
  } catch (error) {
    ElMessage.error(errorText(error))
  }
}

async function stopRun() {
  try {
    await api.controlDebugRun(runId.value, 'stop')
    await refresh()
    stopPoll()
  } catch (error) {
    ElMessage.error(errorText(error))
  }
}

async function restart() {
  restarting.value = true
  try {
    const keep = new Set(breaks.value)
    const { data } = await api.startDebugRun({
      workspace: workspace.value,
      cases: [route.query.case].filter(Boolean),
      mode: 'pause',
    })
    apply(data)
    // 断点是这次调试里的「意图」，不该因为重开一轮就丢掉。
    if (keep.size) {
      breaks.value = keep
      await api.setDebugBreaks(data.run_id, [...keep]).catch(() => {})
    }
    router.replace({ path: '/testrun/debug', query: {
      ...route.query, run: data.run_id,
    } })
    startPoll()
    await loadCode()
  } catch (error) {
    ElMessage.error(errorText(error))
  } finally {
    restarting.value = false
  }
}

function errorText(error) {
  return (error && error.response && error.response.data && error.response.data.error)
    || (error && error.message) || '操作失败'
}

function leave() {
  // 退出就是放弃这次调试：留着子进程会让下一次执行报「已经有一次在跑」。
  api.controlDebugRun(runId.value, 'stop').catch(() => {})
  router.push('/recording/runs')
}

// ---------- 滚动跟随 ----------

function scrollToCurrent() {
  const step = currentStep.value
  if (!step || !step.lineno) return
  nextTick(() => {
    const line = codeEl.value?.querySelector(`[data-line="${step.lineno}"]`)
    if (line && line.scrollIntoView) line.scrollIntoView({ block: 'center', behavior: 'smooth' })
    const item = listEl.value?.querySelector(`[data-no="${step.no}"]`)
    if (item && item.scrollIntoView) item.scrollIntoView({ block: 'nearest' })
  })
}

function scrollToFrame() {
  const info = frame.value
  if (!info || !info.lineno) return
  nextTick(() => {
    const line = kwEl.value?.querySelector(`[data-kw-line="${info.lineno}"]`)
    if (line && line.scrollIntoView) line.scrollIntoView({ block: 'center', behavior: 'smooth' })
  })
}

watch(() => state.value.current, scrollToCurrent)
// 关键字切了要重画下半栏（内容整体换了），同一关键字内只是行号变化时滚动跟随。
watch(() => frame.value && `${frame.value.kw}:${frame.value.lineno}`, scrollToFrame)
watch(() => state.value.file, () => loadCode())

onMounted(async () => {
  if (!runId.value) {
    ElMessage.warning('没有调试会话，先回执行页选一条用例')
    router.replace('/recording/runs')
    return
  }
  const data = await refresh()
  if (data) await loadCode()
  startPoll()
})

onBeforeUnmount(() => {
  stopPoll()
  api.controlDebugRun(runId.value, 'stop').catch(() => {})
})
</script>

<style scoped>
.rd-page {
  /* 和调试回放同一套布局约定：挂在 el-main 里，用 100vh 会多出顶栏和 padding。 */
  position: fixed;
  top: 56px;
  right: 0;
  bottom: 0;
  left: 0;
  display: flex;
  flex-direction: column;
  background: var(--bg-page);
  color: var(--ink);
}

.rd-head {
  display: flex;
  align-items: center;
  gap: 12px;
  flex: none;
  height: 44px;
  padding: 0 16px;
  background: var(--bg-card);
  border-bottom: 1px solid var(--line-soft);
}

.rd-back {
  width: 28px;
  height: 28px;
  border: 1px solid var(--line-ctl);
  border-radius: 8px;
  background: transparent;
  color: var(--ink-2);
  font-size: 14px;
  line-height: 1;
  cursor: pointer;
}
.rd-back:hover { border-color: var(--line-ctl-hover); color: var(--accent); }

.rd-title { display: flex; align-items: baseline; gap: 9px; margin-right: 4px; min-width: 0; }
.rd-title h1 { margin: 0; font-size: 15px; font-weight: 600; color: var(--ink); }
.rd-sub { font-size: 12px; color: var(--muted); overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }

.rd-badge { font-size: 11.5px; padding: 2px 8px; border-radius: 6px; background: var(--bg-sunken); color: var(--muted); flex: none; }
.rd-badge.running { background: var(--accent-soft); color: var(--accent-ink); }
.rd-badge.paused { background: #fdf3e3; color: #8a5a12; }
.rd-badge.failed { background: var(--danger-soft); color: var(--danger); }
.rd-badge.done { background: #eaf5ee; color: var(--ok); }
.rd-badge.warn { background: #fdf3e3; color: #8a5a12; }
.rd-badge.brk { background: var(--danger-soft); color: var(--danger); }

.rd-actions { margin-left: auto; display: flex; align-items: center; gap: 6px; flex: none; }

.rd-fail {
  display: flex;
  gap: 10px;
  flex: none;
  padding: 10px 16px;
  background: var(--danger-soft);
  border-bottom: 1px solid var(--line-soft);
}
.rd-fail-dot { width: 7px; height: 7px; margin-top: 5px; border-radius: 50%; background: var(--danger); flex: none; }
.rd-fail-body { min-width: 0; }
.rd-fail-title { font-size: 13px; font-weight: 600; color: var(--danger); }
.rd-fail-text { margin-top: 2px; font-size: 12.5px; color: var(--ink-2); font-family: var(--mono, ui-monospace, monospace); word-break: break-all; }
.rd-fail-hint { margin-top: 4px; font-size: 12px; color: var(--muted); line-height: 1.5; }

.rd-body { flex: 1; display: flex; min-height: 0; }

.rd-side {
  width: 300px;
  flex: none;
  display: flex;
  flex-direction: column;
  border-right: 1px solid var(--line-soft);
  background: var(--bg-card);
  min-height: 0;
}

.rd-ctrl {
  display: flex;
  align-items: center;
  gap: 6px;
  flex: none;
  padding: 8px 10px;
  border-bottom: 1px solid var(--line-soft);
}

.rd-btn {
  width: 30px;
  height: 28px;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  border: 1px solid var(--line-ctl);
  border-radius: 8px;
  background: var(--bg-card);
  cursor: pointer;
}
.rd-btn:hover:not(:disabled) { border-color: var(--line-ctl-hover); }
.rd-btn:disabled { opacity: .4; cursor: default; }

.rd-ico-play { width: 0; height: 0; border-left: 8px solid var(--ink-2); border-top: 5px solid transparent; border-bottom: 5px solid transparent; margin-left: 2px; }
.rd-ico-pause { display: flex; gap: 3px; }
.rd-ico-pause i { width: 2.5px; height: 10px; background: var(--accent); }
.rd-ico-step { display: flex; align-items: center; }
.rd-ico-step i { width: 0; height: 0; border-left: 6px solid var(--ink-2); border-top: 5px solid transparent; border-bottom: 5px solid transparent; }
.rd-ico-step b { width: 2px; height: 10px; background: var(--ink-2); margin-left: 1px; }
.rd-ico-stop { width: 8px; height: 8px; background: var(--ink-2); border-radius: 1.5px; }

.rd-count { margin-left: auto; font-size: 11.5px; color: var(--muted); font-variant-numeric: tabular-nums; }

.rd-list { flex: 1; margin: 0; padding: 4px 0 12px; list-style: none; overflow: auto; }

.rd-step {
  display: flex;
  align-items: center;
  gap: 7px;
  padding: 4px 10px;
  font-size: 12.5px;
  color: var(--ink-2);
  border-left: 2px solid transparent;
  cursor: pointer;
}
.rd-step:hover { background: var(--bg-sunken); }
.rd-step.current { background: var(--accent-soft); border-left-color: var(--accent); color: var(--ink); }
.rd-step.ok .rd-dot { color: var(--ok); }
.rd-step.failed { color: var(--danger); }
.rd-step.failed .rd-dot { color: var(--danger); }
.rd-step.is-empty { color: var(--muted); cursor: default; }
.rd-step.is-empty:hover { background: transparent; }
/* 断点那个红点要盖过「当前步 ▶」，否则停在断点上时看不出是断点让他停的。 */
.rd-step.has-break .rd-dot { color: var(--danger); }
.rd-step.has-break .rd-name { font-weight: 500; }

.rd-dot { width: 12px; flex: none; text-align: center; font-size: 11px; }
.rd-no { width: 22px; flex: none; text-align: right; color: var(--muted); font-variant-numeric: tabular-nums; }
.rd-name { flex: 1; min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.rd-ms { flex: none; font-size: 11px; color: var(--muted); font-variant-numeric: tabular-nums; }

.rd-code { flex: 1; display: flex; flex-direction: column; min-width: 0; }

.rd-code-head {
  display: flex;
  align-items: center;
  gap: 10px;
  flex: none;
  height: 32px;
  padding: 0 14px;
  border-bottom: 1px solid var(--line-soft);
  background: var(--bg-card);
  font-size: 12px;
  color: var(--muted);
}
.rd-code-file { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.rd-code-pos { margin-left: auto; flex: none; font-variant-numeric: tabular-nums; }

.rd-code-body { flex: 1; overflow: auto; padding: 6px 0 40px; background: var(--bg-page); }

/* 下半栏：当前关键字的正文。和上面共用同一套 .rd-line 样式，
   只是因为换了容器，行号、缩进、高亮色都能直接对齐。 */
.rd-kw {
  flex: none;
  display: flex;
  flex-direction: column;
  min-height: 96px;
  max-height: 46%;
  border-top: 1px solid var(--line-soft);
  background: var(--bg-card);
}
.rd-kw-head {
  display: flex;
  align-items: center;
  gap: 8px;
  flex: none;
  height: 30px;
  padding: 0 14px;
  border-bottom: 1px solid var(--line-soft);
  font-size: 12px;
  color: var(--muted);
}
.rd-kw-badge {
  flex: none;
  padding: 1px 6px;
  border-radius: 4px;
  font-size: 10.5px;
  line-height: 1.5;
  color: var(--accent);
  background: var(--accent-soft);
}
.rd-kw-path {
  flex: 1;
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  color: var(--ink-2);
}
.rd-kw-pos { flex: none; font-variant-numeric: tabular-nums; }
.rd-kw-body { flex: 1; overflow: auto; padding: 4px 0 8px; background: var(--bg-page); }
/* 关键字体里的「当前行」比顶层那行更亮一档：它是唯一的执行位置，
   而上面那行只是「调用了这个关键字」，两者要能一眼分开。 */
.rd-kw-body .rd-line.current { background: var(--accent-soft); box-shadow: inset 2px 0 0 var(--accent); }
.rd-kw-body .rd-line.current .rd-src { color: var(--ink); font-weight: 500; }

.rd-line {
  display: flex;
  gap: 12px;
  padding: 1px 14px 1px 0;
  font-family: var(--mono, ui-monospace, "Cascadia Code", Consolas, monospace);
  font-size: 12.5px;
  line-height: 1.55;
  border-left: 3px solid transparent;
  white-space: pre;
}
.rd-line.done { border-left-color: rgba(29, 158, 117, .45); }
.rd-line.bad { border-left-color: var(--danger); background: var(--danger-soft); }
.rd-line.has-break { background: rgba(226, 75, 74, .045); }
.rd-line.current { background: var(--accent-soft); border-left-color: var(--accent); }
/* 失败的那一步同时是当前步时，左边必须是红色：蓝色会让人以为「还没跑完」，
   而这正是唯一需要盯住的一行。 */
.rd-line.bad.current { border-left-color: var(--danger); }
.rd-line.current .rd-src { color: var(--ink); }

/* 断点槽。只对能执行的行可点：Settings 段、注释、空行点了也没意义。 */
.rd-gutter {
  width: 14px;
  flex: none;
  margin-left: 8px;
  position: relative;
  cursor: pointer;
}
.rd-gutter.is-blank { cursor: default; }
.rd-gutter::before {
  content: '';
  position: absolute;
  left: 3px;
  top: 50%;
  width: 8px;
  height: 8px;
  margin-top: -4px;
  border-radius: 50%;
  background: transparent;
}
.rd-gutter:not(.is-blank):hover::before { background: rgba(226, 75, 74, .38); }
.rd-gutter.on::before { background: var(--danger); }

.rd-ln {
  width: 46px;
  flex: none;
  text-align: right;
  color: var(--muted);
  opacity: .65;
  font-variant-numeric: tabular-nums;
  user-select: none;
}
.rd-src { color: var(--ink-2); }

.rd-code-error { padding: 16px; font-size: 12.5px; color: var(--muted); }
</style>
