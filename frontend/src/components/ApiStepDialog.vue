<template>
  <el-dialog
    :model-value="modelValue"
    width="min(580px, 95vw)"
    top="7vh"
    append-to-body
    destroy-on-close
    class="api-step-dialog ui-buttons"
    :close-on-click-modal="false"
    @update:model-value="close"
    @open="onOpen"
  >
    <template #header>
      <div class="as-title">接口请求</div>
      <div class="as-sub">{{ editing ? '改完保存即生效，后面的校验引用的是新请求'
        : '回放时沿用浏览器的登录态，不用另填 token' }}</div>
    </template>

    <div class="as-body">
      <div class="as-line">
        <el-select v-model="form.method" class="as-method" size="small" @change="onMethodChange">
          <el-option v-for="m in METHODS" :key="m" :label="m" :value="m" />
        </el-select>
        <el-input
          v-model="form.url"
          class="as-url mono"
          size="small"
          placeholder="/api/device/list?page=1 或完整地址"
        />
      </div>
      <div class="as-hint">以 / 开头按当前页面地址补全；换环境（域名变了）也还能用</div>

      <button type="button" class="as-fold" @click="form.openHeaders = !form.openHeaders">
        <span>请求头 · {{ filledHeaders.length }}</span>
        <span class="as-fold-act">{{ form.openHeaders ? '收起' : '展开' }}</span>
      </button>
      <div v-if="form.openHeaders" class="as-sect">
        <div v-for="(row, index) in form.headers" :key="index" class="as-hrow">
          <el-input v-model="row.name" size="small" class="as-hname mono" placeholder="Authorization" />
          <el-input v-model="row.value" size="small" class="as-hvalue mono" placeholder="Bearer ..." />
          <el-button text :icon="Close" title="删掉这一行" @click="form.headers.splice(index, 1)" />
        </div>
        <button type="button" class="as-add" @click="form.headers.push({ name: '', value: '' })">
          + 请求头
        </button>
      </div>

      <button type="button" class="as-fold" @click="form.openBody = !form.openBody">
        <span>请求体 · {{ BODY_LABELS[form.body_type] }}</span>
        <span class="as-fold-act">{{ form.openBody ? '收起' : '展开' }}</span>
      </button>
      <div v-if="form.openBody" class="as-sect">
        <el-select v-model="form.body_type" size="small" class="as-btype" @change="onBodyTypeChange">
          <el-option v-for="item in BODY_TYPES" :key="item.value" :label="item.label" :value="item.value" />
        </el-select>
        <el-input
          v-if="form.body_type !== 'none'"
          v-model="form.body"
          type="textarea"
          :rows="3"
          class="mono as-textarea"
          :placeholder="bodyPlaceholder"
        />
      </div>

      <div class="as-sec">
        <span>校验</span>
        <button type="button" class="as-add" @click="addCheck">+ 添加</button>
      </div>
      <div v-if="!form.checks.length" class="as-empty">
        没有校验也可以：这一步就只负责发请求、取变量。想确认返回对不对，加一条状态码。
      </div>
      <div v-for="(row, index) in form.checks" :key="'c' + index" class="as-crow">
        <el-select v-model="row.kind" size="small" class="as-ckind" @change="onKindChange(row)">
          <el-option label="状态码" value="status" />
          <el-option label="JSON 字段" value="json" />
          <el-option label="响应文本" value="text" />
        </el-select>
        <el-input
          v-if="row.kind === 'json'"
          v-model="row.path"
          size="small"
          class="as-cpath mono"
          placeholder="data.total"
        />
        <el-select v-model="row.op" size="small" class="as-cop">
          <el-option v-for="op in opsFor(row.kind)" :key="op.value" :label="op.label" :value="op.value" />
        </el-select>
        <el-input
          v-if="row.op !== 'exists'"
          v-model="row.value"
          size="small"
          class="as-cvalue mono"
          :placeholder="row.kind === 'status' ? '200' : '期望值'"
        />
        <span v-else class="as-exists">只要求这个字段存在</span>
        <el-button text :icon="Close" title="删掉这条" @click="form.checks.splice(index, 1)" />
      </div>

      <div class="as-sec">
        <span>提取变量</span>
        <button type="button" class="as-add" @click="addCapture">+ 添加</button>
      </div>
      <div v-if="!form.captures.length" class="as-empty">
        从响应里取字段存成变量，后面的断言就能引用它（例如拿接口返回的总数和页面显示比）。
      </div>
      <div v-for="(row, index) in form.captures" :key="'v' + index" class="as-vrow">
        <el-input v-model="row.var" size="small" class="as-vvar mono" placeholder="total" />
        <span class="as-varrow">←</span>
        <el-input v-model="row.path" size="small" class="as-vpath mono" placeholder="data.total" />
        <el-button text :icon="Close" title="删掉这条" @click="form.captures.splice(index, 1)" />
      </div>

      <div v-if="pool.length" class="as-pool">
        <div class="as-sec">
          <span>刚录到 {{ pool.length }} 个请求，点一个填入</span>
          <button type="button" class="as-add" :disabled="poolLoading" @click="loadPool">
            {{ poolLoading ? '读取中' : '刷新' }}
          </button>
        </div>
        <div class="as-chips">
          <button
            v-for="item in pool.slice(0, 8)"
            :key="item.key"
            type="button"
            class="as-chip"
            :title="`${item.method} ${item.url}`"
            @click="fillFrom(item)"
          >
            <b>{{ item.method }}</b><span>{{ shortUrl(item.url) }}</span>
          </button>
        </div>
      </div>
    </div>

    <template #footer>
      <div class="as-foot">
        <span class="as-pos">{{ positionText }}</span>
        <div class="as-btns">
          <el-button size="small" @click="close">取消</el-button>
          <el-button size="small" type="primary" :loading="saving" @click="save">
            {{ editing ? '保存' : '插入步骤' }}
          </el-button>
        </div>
      </div>
    </template>
  </el-dialog>
</template>

<script setup>
import { computed, reactive, ref } from 'vue'
import { ElMessage } from 'element-plus'
import { Close } from '@element-plus/icons-vue'
import api from '../api'

const props = defineProps({
  modelValue: { type: Boolean, default: false },
  // 编辑态传整条步骤；新建时为 null。
  step: { type: Object, default: null },
  afterNo: { type: Number, default: null },
  baseUrl: { type: String, default: '' }
})
const emit = defineEmits(['update:modelValue', 'saved'])

const METHODS = ['GET', 'POST', 'PUT', 'PATCH', 'DELETE']
const BODY_TYPES = [
  { value: 'none', label: '无' },
  { value: 'json', label: 'JSON' },
  { value: 'form', label: '表单' },
  { value: 'text', label: '纯文本' }
]
const BODY_LABELS = { none: '无', json: 'JSON', form: '表单', text: '纯文本' }
// 和后端 ir.REQUEST_CHECK_OPS 一一对应：多给一档，提交时才报错，白白让人填半天。
const OPS = {
  status: [{ value: 'eq', label: '等于' }, { value: 'ne', label: '不等于' }],
  json: [
    { value: 'eq', label: '等于' }, { value: 'ne', label: '不等于' },
    { value: 'contains', label: '包含' }, { value: 'exists', label: '存在' },
    { value: 'gt', label: '大于' }, { value: 'lt', label: '小于' }
  ],
  text: [{ value: 'contains', label: '包含' }, { value: 'not_contains', label: '不含' }]
}
const JSON_NO_VALUE = ['exists']
const MAX_POOL = 8

const saving = ref(false)
const poolLoading = ref(false)
const pool = ref([])

const form = reactive({
  method: 'GET',
  url: '',
  headers: [],
  body_type: 'none',
  body: '',
  timeout: 15,
  openHeaders: false,
  openBody: false,
  checks: [],
  captures: []
})

const editing = computed(() => !!props.step)
const filledHeaders = computed(() => form.headers.filter(row => String(row.name || '').trim()))
const bodyPlaceholder = computed(() => {
  if (form.body_type === 'form') return 'name=箱体A&page=1'
  if (form.body_type === 'text') return '原样作为请求体发出去'
  return '{"name":"箱体A"}'
})
const positionText = computed(() => {
  if (editing.value) return `第 ${props.step.no} 步`
  return props.afterNo === null ? '插入到末尾' : `插入到第 ${props.afterNo} 步之后`
})

function baseHeaders(data) {
  return (data && data.headers) || {}
}

function onOpen() {
  const step = props.step
  if (step) {
    const conf = step.request || {}
    form.method = conf.method || 'GET'
    form.url = conf.url || ''
    form.headers = Object.entries(baseHeaders(conf)).map(([name, value]) => ({ name, value }))
    form.body_type = conf.body_type || 'none'
    form.body = conf.body || ''
    form.timeout = conf.timeout || 15
    form.checks = (step.checks || []).map(row => ({ ...row }))
    form.captures = (step.captures || []).map(row => ({ ...row }))
    form.openHeaders = form.headers.length > 0
    form.openBody = form.body_type !== 'none'
  } else {
    form.method = 'GET'
    form.url = ''
    form.headers = []
    form.body_type = 'none'
    form.body = ''
    form.timeout = 15
    form.openHeaders = false
    form.openBody = false
    form.checks = [{ kind: 'status', op: 'eq', value: '200' }]
    form.captures = []
  }
  pool.value = []
  loadPool()
}

function close() {
  emit('update:modelValue', false)
}

function onMethodChange(method) {
  // 改方法时不要动用户已经填好的体；只有「从 GET 改成写操作」这种明显的空体才顺手补上。
  if (method !== 'GET' && form.body_type === 'none' && !form.body) {
    form.body_type = 'json'
  }
  if (method === 'GET' && form.body_type === 'none') {
    form.openBody = form.body.trim().length > 0
  }
}

function onBodyTypeChange(value) {
  if (value !== 'none') form.openBody = true
}

function opsFor(kind) {
  return OPS[kind] || OPS.status
}

function onKindChange(row) {
  const options = opsFor(row.kind)
  if (!options.some(item => item.value === row.op)) {
    row.op = options[0].value
  }
  if (row.kind === 'status') {
    row.path = ''
    if (!row.value) row.value = '200'
  } else if (row.kind === 'text') {
    row.path = ''
  }
}

function addCheck() {
  form.checks.push({ kind: 'status', op: 'eq', value: '200' })
}

function addCapture() {
  form.captures.push({ var: '', path: '' })
}

async function loadPool() {
  if (poolLoading.value) return
  poolLoading.value = true
  try {
    const { data } = await api.getRecordingApiLog()
    pool.value = (data && data.items) || []
  } catch {
    pool.value = []
  } finally {
    poolLoading.value = false
  }
}

function shortUrl(url) {
  try {
    const parsed = new URL(url, props.baseUrl || undefined)
    return parsed.pathname + (parsed.search || '')
  } catch {
    return url
  }
}

/**
 * 把请求池里的一条填进表单。
 *
 * 地址优先转成相对路径：同源的请求换台机器/换域名还得能用，写死 origin 是搬家时
 * 最常见的坏法。只有跨域请求才保留完整地址。
 */
function fillFrom(item) {
  form.method = item.method || 'GET'
  const target = relativeUrl(item.url)
  form.url = target
  const headers = item.headers || {}
  const rows = []
  Object.entries(headers).forEach(([name, value]) => {
    // Content-Type 由后端按 body_type 补，填进来反而会跟用户改的类型打架。
    if (String(name).toLowerCase() === 'content-type') return
    rows.push({ name, value: String(value || '') })
  })
  form.headers = rows
  form.openHeaders = rows.length > 0
  const body = item.body || ''
  const ctype = String(item.content_type || '').toLowerCase()
  if (!body) {
    form.body_type = form.method === 'GET' ? 'none' : 'none'
    form.body = ''
  } else if (ctype.includes('json')) {
    form.body_type = 'json'
    form.body = body
  } else if (ctype.includes('form')) {
    form.body_type = 'form'
    form.body = body
  } else {
    form.body_type = 'text'
    form.body = body
  }
  form.openBody = !!body
  const preview = String(item.preview || '').trim()
  if (preview && !form.checks.length) {
    form.checks = [{ kind: 'status', op: 'eq', value: String(item.status || 200) }]
  }
  ElMessage.success('已填入，改一下就能用')
}

function relativeUrl(url) {
  const raw = String(url || '')
  if (!props.baseUrl) return raw
  try {
    const absolute = new URL(raw)
    const base = new URL(props.baseUrl)
    if (absolute.origin === base.origin) {
      return absolute.pathname + (absolute.search || '')
    }
  } catch {
    // 不是合法绝对地址就原样用
  }
  return raw
}

function payload() {
  const headers = {}
  form.headers.forEach(row => {
    const name = String(row.name || '').trim()
    if (!name) return
    headers[name] = String(row.value ?? '')
  })
  const checks = form.checks.map(row => {
    const item = { kind: row.kind, op: row.op }
    if (row.kind === 'json') item.path = String(row.path || '').trim()
    if (row.op !== 'exists') item.value = String(row.value ?? '').trim()
    return item
  })
  const captures = form.captures
    .filter(row => String(row.var || '').trim() || String(row.path || '').trim())
    .map(row => ({ var: String(row.var || '').trim(), path: String(row.path || '').trim() }))
  return {
    request: {
      method: form.method,
      url: String(form.url || '').trim(),
      headers,
      body_type: form.body_type,
      body: form.body_type === 'none' ? '' : form.body,
      timeout: Number(form.timeout) || 15
    },
    checks,
    captures
  }
}

async function save() {
  if (saving.value) return
  const body = payload()
  if (!body.request.url) {
    ElMessage.warning('先填接口地址')
    return
  }
  saving.value = true
  try {
    let res
    if (editing.value) {
      res = await api.updateRecordingStep(props.step.no, body)
    } else {
      res = await api.addRecordingRequest({ ...body, after_no: props.afterNo })
    }
    emit('saved', res.data)
    emit('update:modelValue', false)
  } catch (error) {
    // 后端的校验文案（JSON 路径、状态码范围、变量重名）比前端能编的准确，直接用。
    const message = error?.response?.data?.error || error?.message || '保存失败'
    ElMessage.error({ message, duration: 6000 })
  } finally {
    saving.value = false
  }
}
</script>

<style scoped>
.as-title { font-size: 15px; font-weight: 500; color: var(--ink); }
.as-sub { margin-top: 4px; font-size: 11.5px; color: var(--muted); }

.as-body { max-height: 66vh; overflow-y: auto; padding-right: 2px; }

.as-line { display: flex; gap: 8px; align-items: center; }
.as-method { width: 92px; flex: none; }
.as-url { flex: 1; }
.mono :deep(.el-input__inner),
.mono :deep(.el-textarea__inner) {
  font-family: ui-monospace, Consolas, 'Courier New', monospace;
  font-size: 12px;
}
.as-hint { margin-top: 6px; font-size: 11px; color: var(--faint); }

.as-fold {
  display: flex; align-items: center; justify-content: space-between;
  width: 100%; margin-top: 14px; padding: 0;
  background: none; border: 0; cursor: pointer;
  font-size: 11.5px; color: var(--muted); text-align: left;
}
.as-fold:hover { color: var(--ink-2); }
.as-fold-act { color: var(--faint); }

.as-sect { margin-top: 8px; }
.as-hrow { display: flex; gap: 6px; align-items: center; margin-bottom: 6px; }
.as-hname { width: 172px; flex: none; }
.as-hvalue { flex: 1; }
.as-btype { width: 110px; margin-bottom: 6px; }
.as-textarea :deep(.el-textarea__inner) { line-height: 1.5; }

.as-sec {
  display: flex; align-items: center; justify-content: space-between;
  margin-top: 16px; padding-bottom: 6px;
  border-bottom: 1px solid var(--line-soft);
  font-size: 11.5px; color: var(--muted);
}
.as-add {
  padding: 2px 6px; background: none; border: 0; border-radius: 6px;
  font-size: 11.5px; color: var(--accent-ink); cursor: pointer;
}
.as-add:hover { background: var(--accent-soft); }
.as-add:disabled { color: var(--faint); cursor: default; }

.as-empty {
  padding: 10px 0 2px; font-size: 11.5px; line-height: 1.6; color: var(--faint);
}

.as-crow, .as-vrow {
  display: flex; gap: 6px; align-items: center;
  padding: 7px 0; border-bottom: 1px solid var(--line-faint);
}
.as-ckind { width: 96px; flex: none; }
.as-cpath { width: 150px; flex: none; }
.as-cop { width: 78px; flex: none; }
.as-cvalue { flex: 1; }
.as-exists { flex: 1; font-size: 11px; color: var(--faint); }
.as-vvar { width: 132px; flex: none; }
.as-varrow { flex: none; color: var(--faint); font-size: 11.5px; }
.as-vpath { flex: 1; }

.as-pool { margin-top: 4px; }
.as-chips { display: flex; flex-wrap: wrap; gap: 6px; padding-top: 8px; }
.as-chip {
  display: inline-flex; gap: 6px; align-items: center; max-width: 100%;
  padding: 4px 9px; border: 1px solid var(--line-field); border-radius: 6px;
  background: var(--bg-sunken); cursor: pointer;
  font-family: ui-monospace, Consolas, monospace; font-size: 11px; color: var(--muted);
}
.as-chip:hover { border-color: var(--line-field-hover); color: var(--ink-2); }
.as-chip b { font-weight: 500; color: var(--accent-ink); }
.as-chip span {
  overflow: hidden; text-overflow: ellipsis; white-space: nowrap; max-width: 220px;
}

.as-foot { display: flex; align-items: center; justify-content: space-between; }
.as-pos { font-size: 11px; color: var(--faint); }
.as-btns { display: flex; gap: 8px; }
</style>
