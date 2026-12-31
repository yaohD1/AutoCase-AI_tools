<template>
  <div class="aiop-page" :class="{ 'is-handle': hidden }">
    <!-- 收起态：整个窗口被后端挪到屏幕右缘外，只剩最左边 36 CSS 露出来。
         宽度必须和后端 PANEL_PEEK_CSS 一致，否则会露出半截正常界面。 -->
    <button
      v-if="hidden"
      type="button"
      class="aiop-rail"
      title="展开 AI 步骤面板"
      @click="toggle(false)"
    >
      <span class="rail-caret">‹</span>
      <span class="rail-count">{{ steps.length }}</span>
      <span :class="['rail-dot', { live: running }]"></span>
    </button>

    <template v-else>
      <header class="aiop-head">
        <span :class="['aiop-dot', { live: running }]"></span>
        <span class="aiop-head-title">{{ statusText }}</span>
        <span class="aiop-head-count">{{ steps.length }} 步</span>
        <button type="button" class="aiop-fold" title="收起面板" @click="toggle(true)">›</button>
      </header>

      <div v-if="caseTitle" class="aiop-case" :title="caseTitle">{{ caseTitle }}</div>

      <div class="aiop-list">
        <div v-if="missingRun" class="aiop-empty">缺少执行 ID，无法加载步骤</div>
        <div v-else-if="!steps.length" class="aiop-empty">
          <template v-if="running">AI 开始操作后，捕获到的步骤会实时出现在这里…</template>
          <template v-else-if="notFound">这次执行不存在或已过期</template>
          <template v-else>这次执行还没有捕获到操作步骤</template>
        </div>
        <div
          v-for="step in steps"
          :key="step.no"
          :class="['aiop-step', 'is-' + step.status]"
        >
          <span class="aiop-step-no">{{ step.no }}</span>
          <div class="aiop-step-main">
            <div class="aiop-step-top">
              <span class="aiop-step-label">{{ step.label }}</span>
              <span class="aiop-step-status">{{ statusLabel(step.status) }}</span>
            </div>
            <div v-if="step.title" class="aiop-step-title" :title="step.title">{{ step.title }}</div>
            <div v-if="step.value" class="aiop-step-value" :title="step.value">{{ step.value }}</div>
          </div>
        </div>
      </div>

      <footer class="aiop-foot">
        <span class="aiop-foot-tip">{{ running ? '步骤来自浏览器工具调用' : finishText }}</span>
        <button
          v-if="running"
          type="button"
          class="aiop-stop"
          :disabled="cancelling"
          @click="cancelRun"
        >{{ cancelling ? '停止中…' : '停止' }}</button>
      </footer>
    </template>
  </div>
</template>

<script setup>
import { computed, onMounted, onUnmounted, ref } from 'vue'
import { useRoute } from 'vue-router'
import api from '../api'

const route = useRoute()
const runId = String(route.query.run || '').trim()

const run = ref(null)
const hidden = ref(true)
const notFound = ref(false)
const cancelling = ref(false)
const switching = ref(false)
let timer = null
let polling = false

const steps = computed(() => (
  run.value && Array.isArray(run.value.steps) ? run.value.steps : []
))
const running = computed(() => (
  !!run.value && ['starting', 'running'].includes(run.value.status)
))
const caseTitle = computed(() => (run.value && run.value.case && run.value.case.title) || '')
const missingRun = computed(() => !runId)
const statusText = computed(() => {
  const status = run.value && run.value.status
  if (status === 'starting') return '正在启动浏览器…'
  if (status === 'running') return 'AI 执行中'
  if (status === 'done') return '执行完成'
  if (status === 'failed') return '执行失败'
  if (status === 'cancelled') return '已取消'
  return '等待执行'
})
const finishText = computed(() => {
  const status = run.value && run.value.status
  if (status === 'done') return '执行完成，步骤已停止更新'
  if (status === 'failed') return '执行失败，步骤已停止更新'
  if (status === 'cancelled') return '已取消本次执行'
  return '等待开始'
})

function statusLabel(status) {
  if (status === 'done') return '完成'
  if (status === 'error') return '失败'
  if (status === 'running') return '进行中'
  return status || ''
}

async function fetchRun() {
  if (!runId || polling) return
  polling = true
  try {
    const { data } = await api.getAiCaseOperator(runId)
    run.value = data
    notFound.value = false
    // 面板的展开/收起以任务快照为准：用户点把手后后端会同步更新这里。
    if (!switching.value) hidden.value = !!data.panel_hidden
  } catch (error) {
    if (error && error.response && error.response.status === 404) {
      notFound.value = true
    }
  } finally {
    polling = false
  }
}

async function toggle(next) {
  if (switching.value || !runId) return
  const previous = hidden.value
  switching.value = true
  hidden.value = next
  try {
    const { data } = await api.setAiCaseOperatorPanel(runId, next)
    if (data) {
      run.value = data
      hidden.value = !!data.panel_hidden
    }
  } catch (error) {
    if (error && error.response && error.response.status === 404) {
      notFound.value = true
    }
    hidden.value = previous
  } finally {
    switching.value = false
  }
}

async function cancelRun() {
  if (!runId || cancelling.value) return
  cancelling.value = true
  try {
    const { data } = await api.cancelAiCaseOperator(runId)
    if (data) run.value = data
  } catch {
    // 取消失败就留给下一次轮询刷新状态。
  } finally {
    cancelling.value = false
  }
}

onMounted(() => {
  document.title = 'AutoCase AI 步骤面板'
  fetchRun()
  timer = setInterval(fetchRun, 800)
})

onUnmounted(() => {
  if (timer) clearInterval(timer)
  timer = null
})
</script>

<style scoped>
.aiop-page {
  height: 100vh;
  box-sizing: border-box;
  padding: 10px 12px 12px;
  display: flex;
  flex-direction: column;
  gap: 10px;
  background: var(--bg-sunken);
  color: var(--ink);
  font-family: var(--sans, 'Inter Variable', 'Noto Sans SC Variable', -apple-system, 'PingFang SC', 'Microsoft YaHei UI', sans-serif);
}

/* 收起态：只露出窗口最左边的 36 CSS，作为展开把手。 */
.aiop-page.is-handle {
  padding: 0;
  background: var(--bg-card);
}
.aiop-rail {
  position: fixed;
  left: 0;
  top: 0;
  bottom: 0;
  width: 36px;
  border: 0;
  border-left: 1px solid var(--line-soft);
  background: var(--bg-card);
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 12px;
  padding: 14px 0;
  cursor: pointer;
  color: var(--muted);
  box-sizing: border-box;
}
.aiop-rail:hover { color: var(--accent); }
.rail-caret { font-size: 16px; line-height: 1; }
.rail-count {
  font-size: 11.5px;
  font-weight: 700;
  font-variant-numeric: tabular-nums;
  color: var(--muted);
}
.rail-dot {
  width: 7px;
  height: 7px;
  border-radius: 50%;
  background: var(--bg-active);
  margin-top: auto;
}
.rail-dot.live {
  background: var(--ok);
  box-shadow: 0 0 0 3px rgba(52, 199, 89, .18);
}

.aiop-head {
  flex: none;
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 8px 10px;
  border: 1px solid var(--line-soft);
  border-radius: 10px;
  background: var(--bg-card);
  box-shadow: 0 1px 2px rgba(16, 24, 40, .05);
}
.aiop-dot {
  width: 8px;
  height: 8px;
  flex: none;
  border-radius: 50%;
  background: var(--muted);
}
.aiop-dot.live {
  background: var(--ok);
  box-shadow: 0 0 0 3px rgba(52, 199, 89, .18);
}
.aiop-head-title {
  font-size: 13px;
  font-weight: 600;
  color: var(--ink);
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}
.aiop-head-count {
  margin-left: auto;
  font-size: 11.5px;
  font-weight: 600;
  font-variant-numeric: tabular-nums;
  color: var(--muted);
  white-space: nowrap;
}
.aiop-fold {
  flex: none;
  width: 24px;
  height: 24px;
  border: 0;
  border-radius: 6px;
  background: transparent;
  color: var(--muted);
  font-size: 16px;
  line-height: 1;
  cursor: pointer;
  padding: 0;
}
.aiop-fold:hover { background: var(--bg-sunken); color: var(--accent); }

.aiop-case {
  flex: none;
  padding: 0 2px;
  font-size: 12px;
  color: var(--muted);
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}

.aiop-list {
  flex: 1;
  min-height: 0;
  overflow-y: auto;
  display: flex;
  flex-direction: column;
  gap: 7px;
  padding-right: 2px;
}
.aiop-empty {
  padding: 22px 10px;
  border: 1px dashed var(--line-soft);
  border-radius: 10px;
  background: var(--bg-card);
  color: var(--muted);
  font-size: 12.5px;
  line-height: 1.6;
  text-align: center;
}

.aiop-step {
  flex: none;
  display: flex;
  gap: 9px;
  padding: 9px 10px;
  border: 1px solid var(--line-soft);
  border-radius: 10px;
  background: var(--bg-card);
}
.aiop-step.is-running { border-color: var(--accent-line, var(--accent)); }
.aiop-step.is-error { border-color: var(--danger-line, var(--danger)); }
.aiop-step-no {
  flex: none;
  width: 20px;
  height: 20px;
  border-radius: 6px;
  background: var(--bg-sunken);
  color: var(--muted);
  font-size: 11px;
  font-weight: 700;
  font-variant-numeric: tabular-nums;
  display: flex;
  align-items: center;
  justify-content: center;
}
.aiop-step-main { flex: 1; min-width: 0; }
.aiop-step-top {
  display: flex;
  align-items: center;
  gap: 6px;
}
.aiop-step-label {
  font-size: 12.5px;
  font-weight: 600;
  color: var(--ink);
}
.aiop-step-status {
  margin-left: auto;
  font-size: 11px;
  color: var(--muted);
  white-space: nowrap;
}
.aiop-step.is-running .aiop-step-status { color: var(--accent); }
.aiop-step.is-error .aiop-step-status { color: var(--danger); }
.aiop-step-title {
  margin-top: 3px;
  font-size: 12px;
  color: var(--ink-2);
  line-height: 1.5;
  word-break: break-all;
  display: -webkit-box;
  -webkit-line-clamp: 2;
  -webkit-box-orient: vertical;
  overflow: hidden;
}
.aiop-step-value {
  margin-top: 3px;
  padding: 3px 6px;
  border-radius: 5px;
  background: var(--bg-sunken);
  color: var(--ink-2);
  font-size: 11.5px;
  line-height: 1.45;
  word-break: break-all;
  display: -webkit-box;
  -webkit-line-clamp: 2;
  -webkit-box-orient: vertical;
  overflow: hidden;
}

.aiop-foot {
  flex: none;
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 8px 10px;
  border: 1px solid var(--line-soft);
  border-radius: 10px;
  background: var(--bg-card);
}
.aiop-foot-tip {
  flex: 1;
  min-width: 0;
  font-size: 11.5px;
  color: var(--muted);
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}
.aiop-stop {
  flex: none;
  height: 24px;
  padding: 0 10px;
  border: 1px solid var(--danger-line, var(--danger));
  border-radius: 6px;
  background: transparent;
  color: var(--danger);
  font-size: 12px;
  cursor: pointer;
}
.aiop-stop:hover:not(:disabled) { background: var(--danger-soft); }
.aiop-stop:disabled { opacity: .55; cursor: default; }
</style>
