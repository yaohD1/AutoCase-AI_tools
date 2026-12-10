<template>
  <el-dialog
    :model-value="modelValue"
    width="min(520px, 94vw)"
    top="8vh"
    append-to-body
    destroy-on-close
    class="model-params-dialog"
    :close-on-click-modal="false"
    @update:model-value="close"
    @open="onOpen"
  >
    <template #header>
      <div class="mp-title">模型参数</div>
      <div class="mp-sub">{{ model || '还没选择模型' }}</div>
    </template>

    <div v-loading="loading" class="mp-body">
      <div v-if="caps" class="mp-facts">
        <span v-if="caps.limits.context">上下文 <b>{{ human(caps.limits.context) }}</b></span>
        <span v-if="caps.limits.output">输出 <b>{{ human(caps.limits.output) }}</b></span>
        <span v-if="caps.modalities.input.includes('image')">视觉</span>
        <span v-if="caps.tools">工具调用</span>
        <span class="mp-facts-src">端点声明</span>
      </div>

      <div v-if="thinkingSupported" class="mp-row">
        <div class="mp-label">
          <div class="mp-name">深度思考</div>
          <div class="mp-hint">关闭后直接作答，不再先推理</div>
        </div>
        <el-switch v-model="form.thinking" :disabled="saving" />
      </div>

      <div v-if="levels.length" class="mp-row mp-row--block">
        <div class="mp-row-head">
          <div class="mp-name">思考强度</div>
          <div class="mp-hint">{{ defaultLevel ? `端点默认 ${labelOf(defaultLevel)}` : '端点未给默认值' }}</div>
        </div>
        <div class="mp-levels" :class="{ 'is-off': thinkingSupported && !form.thinking }">
          <button
            v-for="item in levels"
            :key="item"
            type="button"
            class="mp-level"
            :class="{ 'is-active': form.reasoning === item, 'is-default': item === defaultLevel }"
            :disabled="saving || (thinkingSupported && !form.thinking)"
            @click="form.reasoning = item"
          >
            <span class="mp-bars" aria-hidden="true">
              <i v-for="n in 3" :key="n" :style="{ height: barHeight(item, n) }"></i>
            </span>
            <span class="mp-level-name">{{ labelOf(item) }}</span>
            <span v-if="item === defaultLevel" class="mp-level-tag">默认</span>
          </button>
        </div>
      </div>

      <div class="mp-row">
        <div class="mp-label">
          <div class="mp-name">最大输出</div>
          <div class="mp-hint">
            留空按端点默认<template v-if="caps && caps.limits.output">，上限 {{ caps.limits.output.toLocaleString() }}</template>
          </div>
        </div>
        <el-input
          v-model="form.maxOutput"
          class="mp-num"
          size="small"
          placeholder="默认"
          :disabled="saving"
          @input="form.maxOutput = form.maxOutput.replace(/[^0-9]/g, '')"
        >
          <template #suffix><span class="mp-unit">tokens</span></template>
        </el-input>
      </div>

      <div class="mp-test">
        <div class="mp-test-result">
          <template v-if="testing">正在发一次最小请求…</template>
          <template v-else-if="testResult">
            <span :class="testResult.ok ? 'is-ok' : 'is-bad'">{{ testResult.ok ? '通过' : '未通过' }}</span>
            <template v-if="testResult.ok">
              · <code>{{ testResult.total }}</code> · 首字 {{ testResult.ttft }}
            </template>
            <template v-else> · {{ testResult.error }}</template>
          </template>
          <template v-else-if="!caps">这个服务没有返回参数清单，按端点默认运行</template>
          <template v-else>保存前可以发一次最小请求，确认这个模型是通的</template>
        </div>
        <el-button size="small" :disabled="testing || saving || !model" @click="testConn">
          {{ testing ? '测试中' : '测试连通' }}
        </el-button>
      </div>
    </div>

    <template #footer>
      <div class="mp-foot">
        <el-button text :disabled="saving" @click="close">取消</el-button>
        <el-button type="primary" :loading="saving" @click="save">保存</el-button>
      </div>
    </template>
  </el-dialog>
</template>

<script setup>
import { computed, reactive, ref } from 'vue'
import { ElMessage } from 'element-plus'
import api from '../api'

const props = defineProps({
  modelValue: { type: Boolean, default: false },
  model: { type: String, default: '' }
})
const emit = defineEmits(['update:modelValue'])

const LOADING = { thinking: true, reasoning: '', maxOutput: '' }
const loading = ref(false)
const saving = ref(false)
const testing = ref(false)
const caps = ref(null)
const testResult = ref(null)
const form = reactive({ ...LOADING })

const provider = computed(() => (props.model || '').split('/')[0] || '')
const modelId = computed(() => (props.model || '').split('/').slice(1).join('/'))
const levels = computed(() => {
  const all = caps.value?.effort?.levels || []
  return all.filter(level => level !== 'none')
})
const defaultLevel = computed(() => caps.value?.effort?.default || '')
const thinkingSupported = computed(() => {
  if (!caps.value) return false
  const types = caps.value.thinking?.types || []
  return types.includes('disabled') || (caps.value.effort?.levels || []).includes('none')
})

const NAMES = { minimal: '最小', low: '低', medium: '中', high: '高', max: '最高', none: '关' }
function labelOf(level) {
  return NAMES[level] || level
}
// 柱高按档位在列表里的位置算，不是按名字猜：端点给什么顺序就画什么高低。
function barHeight(level, n) {
  const index = Math.max(levels.value.indexOf(level), 0) + 1
  const total = Math.max(levels.value.length, 1)
  const peak = 8 + Math.round((index / total) * 14)
  return `${Math.round(peak * (n / 3)) + (n === 3 ? 0 : 2)}px`
}
function human(value) {
  const num = Number(value) || 0
  if (num >= 1000000) return `${(num / 1000000).toFixed(1)}M`
  if (num >= 1000) return `${Math.round(num / 1000)}K`
  return String(num)
}

async function onOpen() {
  testResult.value = null
  Object.assign(form, LOADING)
  caps.value = null
  if (!props.model.includes('/')) return
  loading.value = true
  try {
    const { data } = await api.getModelParams(props.model)
    caps.value = data.capabilities || null
    const params = data.params || {}
    form.thinking = params.thinking !== false
    form.reasoning = params.reasoning || ''
    form.maxOutput = params.maxOutput ? String(params.maxOutput) : ''
    // 没配过强度时，先落在端点默认档上：用户不点也能看出「现在跑的是哪一档」。
    if (!form.reasoning && defaultLevel.value) form.reasoning = defaultLevel.value
    if (params.reasoning === null && params.thinking === null && !data.available) {
      form.thinking = true
    }
  } catch (error) {
    ElMessage.error(error.response?.data?.error || '读取模型参数失败')
  } finally {
    loading.value = false
  }
}

async function testConn() {
  if (testing.value) return
  testing.value = true
  testResult.value = null
  try {
    const { data } = await api.testModel({ provider: provider.value, model: modelId.value })
    testResult.value = data.success
      ? { ok: true, total: `${((data.total_ms || 0) / 1000).toFixed(1)}s`, ttft: `${((data.ttft_ms || 0) / 1000).toFixed(1)}s` }
      : { ok: false, error: data.error || data.hint || '连不上' }
  } catch (error) {
    testResult.value = { ok: false, error: error.response?.data?.error || error.message || '请求失败' }
  } finally {
    testing.value = false
  }
}

async function save() {
  if (saving.value) return
  const maxOutput = form.maxOutput === '' ? null : Number(form.maxOutput)
  if (maxOutput !== null && (!maxOutput || maxOutput > 2000000)) {
    return ElMessage.warning('最大输出要在 1 ~ 2,000,000 之间')
  }
  saving.value = true
  try {
    await api.setModelParams({
      ref: props.model,
      thinking: thinkingSupported.value ? form.thinking : null,
      reasoning: thinkingSupported.value && !form.thinking ? null : (form.reasoning || null),
      maxOutput
    })
    ElMessage.success('已保存，下次生成生效')
    close()
  } catch (error) {
    ElMessage.error(error.response?.data?.error || '保存失败')
  } finally {
    saving.value = false
  }
}

function close() {
  emit('update:modelValue', false)
}
</script>

<style>
/* 弹窗本体是 teleport 到 body 的，scoped 的 :deep 选不中，只能放一份全局规则。 */
.model-params-dialog.el-dialog {
  border-radius: var(--radius-card);
  background: var(--bg-card);
  box-shadow: var(--shadow-dialog), 0 0 0 1px var(--line-soft);
  padding: 0;
  overflow: hidden;
}
.model-params-dialog .el-dialog__header {
  padding: 17px 52px 13px 22px;
  margin: 0;
  border-bottom: 1px solid var(--line-soft);
}
.model-params-dialog .el-dialog__headerbtn { top: 13px; right: 14px; }
.model-params-dialog .el-dialog__body { padding: 0; }
.model-params-dialog .el-dialog__footer {
  padding: 12px 22px;
  border-top: 1px solid var(--line-soft);
  background: var(--bg-sunken);
}
</style>

<style scoped>
.mp-title { font-size: 18px; font-weight: 600; letter-spacing: -.01em; color: var(--ink); }
.mp-sub {
  margin-top: 4px; font-family: var(--mono, ui-monospace, Menlo, monospace);
  font-size: 11.5px; color: var(--muted); overflow: hidden;
  text-overflow: ellipsis; white-space: nowrap;
}
.mp-body { padding: 0 22px 4px; }

.mp-facts {
  display: flex; align-items: center; gap: 9px; flex-wrap: wrap;
  padding: 9px 0 10px; border-bottom: 1px solid var(--line-faint);
  font-size: 11.5px; color: var(--muted);
}
.mp-facts b { font-weight: 600; color: var(--ink-2); font-family: var(--mono, ui-monospace, Menlo, monospace); }
.mp-facts-src { margin-left: auto; color: var(--faint); }

.mp-row {
  display: flex; align-items: flex-start; gap: 18px;
  padding: 14px 0; border-bottom: 1px solid var(--line-soft);
}
.mp-row--block { display: block; }
.mp-row-head { display: flex; align-items: baseline; justify-content: space-between; gap: 12px; }
.mp-label { flex: 1; min-width: 0; }
.mp-name { font-size: 12.5px; color: var(--ink-2); line-height: 1.4; }
.mp-hint { margin-top: 3px; font-size: 11.5px; line-height: 1.5; color: var(--faint); }

.mp-levels { display: grid; grid-template-columns: repeat(auto-fit, minmax(0, 1fr)); gap: 8px; margin-top: 10px; }
.mp-levels.is-off { opacity: .45; }
.mp-level {
  display: flex; flex-direction: column; gap: 7px; align-items: flex-start;
  padding: 9px 10px 8px; border-radius: 9px; cursor: pointer;
  border: 1px solid var(--line-field); background: var(--bg-sunken);
  color: var(--ink-2); text-align: left; transition: border-color .14s ease, background .14s ease;
}
.mp-level:hover:not(:disabled) { border-color: var(--line-field-hover); }
.mp-level.is-active { border-color: var(--accent); background: var(--accent-soft); color: var(--ink); }
.mp-level:disabled { cursor: default; }
.mp-bars { display: flex; align-items: flex-end; gap: 3px; height: 24px; }
.mp-bars i { width: 4px; border-radius: 1px; background: var(--faint); display: block; }
.mp-level.is-active .mp-bars i { background: var(--accent); }
.mp-level-name { font-size: 12px; line-height: 1; }
.mp-level-tag { font-size: 10.5px; line-height: 1.4; color: var(--accent-ink); }

.mp-num { flex: none; width: 108px; }
.mp-unit { font-size: 10.5px; color: var(--faint); }

.mp-test {
  display: flex; align-items: center; gap: 12px;
  padding: 13px 0 2px;
}
.mp-test-result { flex: 1; min-width: 0; font-size: 11.5px; line-height: 1.5; color: var(--muted); }
.mp-test-result code { font-family: var(--mono, ui-monospace, Menlo, monospace); color: var(--ink-2); }
.mp-test-result .is-ok { color: var(--ok); }
.mp-test-result .is-bad { color: var(--danger); }

.mp-foot { display: flex; justify-content: flex-end; gap: 8px; }

@media (max-width: 560px) {
  .mp-row { gap: 12px; }
}
</style>
