<template>
  <el-dialog
    :model-value="modelValue"
    :width="viewerOpen ? 'min(760px, 96vw)' : 'min(580px, 95vw)'"
    top="7vh"
    append-to-body
    destroy-on-close
    class="api-step-dialog ui-buttons"
    :close-on-click-modal="false"
    :before-close="onBeforeClose"
    @update:model-value="close"
    @open="onOpen"
  >
    <template #header>
      <template v-if="viewerOpen">
        <div class="as-title as-back" @click="viewerOpen = false">
          <span class="as-back-arrow">←</span>接口响应
        </div>
        <div class="as-sub mono">
          {{ pickableItem && pickableItem.method }} {{ pickableItem && shortUrl(pickableItem.url) }}
          <span class="as-sub-dim">
            → {{ pickableItem && pickableItem.status }} · {{ (pickableItem && pickableItem.content_type) || '未知类型' }}
          </span>
        </div>
      </template>
      <template v-else>
        <div class="as-title">接口请求</div>
        <div class="as-sub">{{ editing ? '改完保存即生效，后面的校验引用的是新请求'
          : '回放时沿用浏览器的登录态，不用另填 token' }}</div>
      </template>
    </template>

    <div v-show="!viewerOpen" class="as-body">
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
        <span class="as-sec-act">
          <button
            type="button"
            class="as-add as-add-pick"
            :disabled="!pickableItem"
            :title="pickableItem ? '打开响应原文，点哪个字段就取哪个' : '先在下面点一条刚录到的请求'"
            @click="openViewer"
          >
            <el-icon><Aim /></el-icon>从响应选
          </button>
          <button type="button" class="as-add" @click="addCapture">+ 添加</button>
        </span>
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
        <div class="as-filter">
          <button
            v-for="tab in methodTabs"
            :key="tab.value"
            type="button"
            class="as-tab"
            :class="{ 'is-on': methodFilter === tab.value }"
            @click="methodFilter = tab.value"
          >
            {{ tab.label }}<i>{{ tab.count }}</i>
          </button>
          <el-input
            v-if="pool.length > 6"
            v-model="keyword"
            size="small"
            class="as-search"
            placeholder="搜地址"
            clearable
          />
        </div>
        <div v-if="visiblePool.length" class="as-chips">
          <button
            v-for="(item, index) in visiblePool"
            :key="`${item.method} ${item.url} ${index}`"
            type="button"
            class="as-chip"
            :title="chipTitle(item)"
            @click="fillFrom(item)"
          >
            <b>{{ item.method }}</b><span>{{ shortUrl(item.url) }}</span>
            <i class="as-code" :class="{ 'is-bad': item.status >= 400 }">{{ item.status }}</i>
          </button>
        </div>
        <div v-else class="as-empty">这个筛选下没有请求，换个方法或者刷新一下。</div>
      </div>
    </div>

    <div v-if="viewerOpen" class="as-viewer">
      <ResponseViewer :item="pickableItem" @select="onPickField" />
    </div>

    <template #footer>
      <div v-if="!viewerOpen" class="as-foot">
        <span class="as-pos">{{ positionText }}</span>
        <div class="as-btns">
          <el-button size="small" @click="close">取消</el-button>
          <el-button size="small" type="primary" :loading="saving" @click="save">
            {{ editing ? '保存' : '插入步骤' }}
          </el-button>
        </div>
      </div>
      <div v-else class="as-pick">
        <div class="as-pick-main">
          <div class="as-pick-path">
            <span class="mono">{{ pick.path || '点左边任意一个值' }}</span>
            <template v-if="pick.path">
              <span class="as-pick-eq">=</span>
              <span class="mono" :class="'as-type-' + pick.type">{{ pick.text }}</span>
            </template>
          </div>
          <div class="as-pick-hint">
            取用后进入变量列表，后面的断言和输入都能引用
          </div>
        </div>
        <div class="as-pick-act">
          <span class="as-pick-label">变量名</span>
          <el-input
            v-model="pickVar"
            size="small"
            class="as-pick-var mono"
            :disabled="!pick.path"
            placeholder="total"
          />
          <el-button size="small" @click="viewerOpen = false">返回</el-button>
          <el-button size="small" type="primary" :disabled="!pick.path" @click="applyPick">
            取用
          </el-button>
        </div>
      </div>
    </template>
  </el-dialog>
</template>

<script setup>
import { computed, reactive, ref } from 'vue'
import { ElMessage } from 'element-plus'
import { Aim, Close } from '@element-plus/icons-vue'
import api from '../api'
import ResponseViewer from './ResponseViewer.vue'

const props = defineProps({
  modelValue: { type: Boolean, default: false },
  // 编辑态传整条步骤；新建时为 null。
  step: { type: Object, default: null },
  afterNo: { type: Number, default: null },
  baseUrl: { type: String, default: '' },
  // 其他步骤已经占用的变量名：取用字段时自动起名要避开它们。
  usedVars: { type: Array, default: () => [] }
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

const saving = ref(false)
const poolLoading = ref(false)
const pool = ref([])
// 池子是全局最多的 50 条，翻起来费劲：按方法收窄，再配一个地址搜索。
const methodFilter = ref('ALL')
const keyword = ref('')
// 翻面看响应：viewerOpen 为真时，这张卡整个切成响应视图。
const viewerOpen = ref(false)
const lastPicked = ref(null)
const pick = ref({ path: '', value: null, type: '', text: '' })
const pickVar = ref('')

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
const methodCounts = computed(() => {
  const counts = {}
  pool.value.forEach(item => {
    const method = String(item.method || 'GET').toUpperCase()
    counts[method] = (counts[method] || 0) + 1
  })
  return counts
})
// 只列池子里真实出现过的方法：没有人会想点一个计数为 0 的 DELETE。
const methodTabs = computed(() => {
  const counts = methodCounts.value
  const tabs = [{ value: 'ALL', label: '全部', count: pool.value.length }]
  const known = METHODS.filter(method => counts[method])
  const extra = Object.keys(counts).filter(method => !METHODS.includes(method)).sort()
  known.concat(extra).forEach(method => {
    tabs.push({ value: method, label: method, count: counts[method] })
  })
  return tabs
})
const visiblePool = computed(() => {
  const word = keyword.value.trim().toLowerCase()
  return pool.value.filter(item => {
    const method = String(item.method || 'GET').toUpperCase()
    if (methodFilter.value !== 'ALL' && method !== methodFilter.value) return false
    if (!word) return true
    return String(item.url || '').toLowerCase().includes(word)
  })
})
// 「看响应」对着哪一条：刚点过的优先，其次是表单里 method + 地址能对上的那条。
// 编辑几天前的旧步骤时池子里没有它，这里就是 null，按钮会禁用——不假装能看。
const pickableItem = computed(() => {
  const target = String(form.url || '').trim()
  const picked = lastPicked.value
  if (picked && picked.method === form.method && relativeUrl(picked.url) === target) return picked
  if (!target) return null
  return pool.value.find(item => item.method === form.method && relativeUrl(item.url) === target) || null
})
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
  methodFilter.value = 'ALL'
  keyword.value = ''
  viewerOpen.value = false
  lastPicked.value = null
  pick.value = { path: '', value: null, type: '', text: '' }
  loadPool()
}

function close() {
  emit('update:modelValue', false)
}

/**
 * 点 × 或按 Esc 时先退一层。
 *
 * 不能只靠 `update:modelValue` 拦：Element 的弹窗在 Esc 时自己先把内部 visible
 * 关掉，父组件不回 false 也拦不住。before-close 是唯一能在关闭前插一脚的钩子。
 */
function onBeforeClose(done) {
  if (viewerOpen.value) {
    viewerOpen.value = false
    return
  }
  done()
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
    // 刷新后原来的方法可能一条都不剩了，筛选停在空结果上会让人以为录制断了。
    if (methodFilter.value !== 'ALL' && !methodCounts.value[methodFilter.value]) {
      methodFilter.value = 'ALL'
    }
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

function chipTitle(item) {
  const parts = [`${item.method} ${item.url}`, `→ ${item.status || '?'}`]
  if (item.content_type) parts.push(item.content_type)
  return parts.join('  ')
}

/** 头名大小写看服务端心情，统一按小写找。 */
function headerValue(headers, name) {
  const target = String(name).toLowerCase()
  const hit = Object.keys(headers || {}).find(key => key.toLowerCase() === target)
  return hit === undefined ? '' : headers[hit]
}

/**
 * 把请求池里的一条填进表单。
 *
 * 地址优先转成相对路径：同源的请求换台机器/换域名还得能用，写死 origin 是搬家时
 * 最常见的坏法。只有跨域请求才保留完整地址。
 */
function fillFrom(item) {
  lastPicked.value = item
  form.method = item.method || 'GET'
  const target = relativeUrl(item.url)
  form.url = target
  const headers = item.headers || {}
  // 请求体的类型看请求头，不能看 item.content_type——那是响应头，接口返回 text/html
  // 时会把 JSON 体判成纯文本，填进来就得手改。
  const sentType = headerValue(headers, 'content-type')
  const rows = []
  Object.entries(headers).forEach(([name, value]) => {
    // Content-Type 由后端按 body_type 补，填进来反而会跟用户改的类型打架。
    if (String(name).toLowerCase() === 'content-type') return
    rows.push({ name, value: String(value || '') })
  })
  form.headers = rows
  form.openHeaders = rows.length > 0
  const body = item.body || ''
  const ctype = String(sentType || item.content_type || '').toLowerCase()
  if (!body) {
    form.body_type = 'none'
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

/**
 * 取用响应里的一个字段。
 *
 * 变量名跟「提取变量」步骤共用一个命名空间（回放和生成脚本都按同名引用），
 * 所以起名要避开 usedVars——那份名单由录制页传进来，包含所有步骤的变量。
 */
const VAR_RESERVED = new Set([
  'break', 'case', 'catch', 'class', 'const', 'continue', 'default', 'delete', 'do',
  'else', 'export', 'extends', 'false', 'finally', 'for', 'function', 'if', 'import',
  'in', 'instanceof', 'new', 'null', 'return', 'super', 'switch', 'this', 'throw',
  'true', 'try', 'typeof', 'var', 'void', 'while', 'with', 'let', 'yield', 'await', 'static'
])

function varNameFor(path) {
  const tail = String(path || '').split('.').pop() || ''
  const bare = tail.replace(/\[\d+\]/g, '')
  let name = bare
    .replace(/([a-z0-9])([A-Z])/g, '$1_$2')
    .replace(/[^A-Za-z0-9_]/g, '_')
    .replace(/_+/g, '_')
    .replace(/^_+|_+$/g, '')
    .toLowerCase()
  if (!name) return 'value'
  // 后端规则：字母开头，字母数字下划线，最多 24 位，且不能撞编程语言的保留字。
  if (!/^[a-z]/.test(name)) name = 'v_' + name
  name = name.slice(0, 20)
  if (VAR_RESERVED.has(name)) name = name + '_v'
  return name
}

function nextVarName(base) {
  const taken = new Set((props.usedVars || []).filter(Boolean))
  // 当前表单里已经有的名字不算冲突：它们要么是这条步骤自己的，要么马上会被改掉。
  form.captures.forEach(row => {
    const name = String(row.var || '').trim()
    if (name) taken.delete(name)
  })
  if (!taken.has(base)) return base
  let index = 2
  while (taken.has(`${base}_${index}`)) index += 1
  return `${base}_${index}`
}

function openViewer() {
  if (!pickableItem.value) {
    ElMessage.warning('先在下面点一条刚录到的请求，再回来选字段')
    return
  }
  pick.value = { path: '', value: null, type: '', text: '' }
  pickVar.value = ''
  viewerOpen.value = true
}

function onPickField(field) {
  pick.value = field
  pickVar.value = nextVarName(varNameFor(field.path))
}

function applyPick() {
  const field = pick.value
  if (!field || !field.path) return
  const name = String(pickVar.value || '').trim()
  if (!/^[A-Za-z][A-Za-z0-9_]{0,23}$/.test(name)) {
    ElMessage.warning('变量名只能字母开头，用字母、数字、下划线，最长 24 位')
    return
  }
  // 先填已有的空行，没有空行才新增：用户可能已经点过「+ 添加」占好位置了。
  let row = form.captures.find(item => !String(item.var || '').trim() && !String(item.path || '').trim())
  if (!row) {
    row = { var: '', path: '' }
    form.captures.push(row)
  }
  row.var = name
  row.path = field.path
  viewerOpen.value = false
  ElMessage.success(`已取用 ${field.path}，变量 ${name}`)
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
.as-filter {
  display: flex; flex-wrap: wrap; gap: 6px; align-items: center;
  padding-top: 8px;
}
.as-tab {
  display: inline-flex; gap: 4px; align-items: center;
  padding: 2px 8px; border: 1px solid var(--line-field); border-radius: 999px;
  background: transparent; cursor: pointer;
  font-family: ui-monospace, Consolas, monospace; font-size: 10.5px;
  letter-spacing: .02em; color: var(--muted);
}
.as-tab:hover { border-color: var(--line-field-hover); color: var(--ink-2); }
.as-tab.is-on {
  border-color: transparent; background: var(--accent-soft); color: var(--accent-ink);
}
.as-tab i { font-style: normal; font-size: 10px; opacity: .65; }
.as-tab.is-on i { opacity: .85; }
.as-search { width: 148px; margin-left: auto; }
.as-chips {
  display: flex; flex-wrap: wrap; gap: 6px;
  margin-top: 8px; max-height: 152px; overflow-y: auto;
  scrollbar-width: thin;
}
.as-chip {
  display: inline-flex; gap: 6px; align-items: center; max-width: 100%;
  padding: 4px 9px; border: 1px solid var(--line-field); border-radius: 6px;
  background: var(--bg-sunken); cursor: pointer;
  font-family: ui-monospace, Consolas, monospace; font-size: 11px; color: var(--muted);
}
.as-chip:hover { border-color: var(--line-field-hover); color: var(--ink-2); }
.as-chip b { font-weight: 500; color: var(--accent-ink); }
.as-chip span {
  overflow: hidden; text-overflow: ellipsis; white-space: nowrap; max-width: 200px;
}
.as-code {
  flex: none; padding-left: 6px; border-left: 1px solid var(--line-faint);
  font-style: normal; font-size: 10px; color: var(--faint);
}
.as-code.is-bad { color: var(--warn); }

.as-foot { display: flex; align-items: center; justify-content: space-between; }
.as-pos { font-size: 11px; color: var(--faint); }
.as-btns { display: flex; gap: 8px; }

/* 翻面：标题变成返回，副行是这次请求的口径。 */
.as-back { display: flex; align-items: center; gap: 6px; cursor: pointer; }
.as-back:hover { color: var(--accent-ink); }
.as-back-arrow { font-size: 14px; color: var(--muted); }
.as-back:hover .as-back-arrow { color: var(--accent-ink); }
.as-sub.mono { font-family: ui-monospace, Consolas, 'Courier New', monospace; font-size: 11px; }
.as-sub-dim { color: var(--faint); }

.as-viewer { padding-top: 2px; }

.as-sec-act { display: flex; align-items: center; gap: 10px; }
.as-add-pick { display: inline-flex; align-items: center; gap: 3px; color: var(--accent-ink); }

.as-pick { display: flex; align-items: center; justify-content: space-between; gap: 14px; }
.as-pick-main { min-width: 0; }
.as-pick-path {
  display: flex; gap: 6px; align-items: baseline;
  font-size: 11.5px; color: var(--ink-2);
}
.as-pick-path .mono {
  overflow: hidden; text-overflow: ellipsis; white-space: nowrap;
  font-family: ui-monospace, Consolas, 'Courier New', monospace;
}
.as-pick-eq { flex: none; color: var(--faint); }
.as-pick-hint { margin-top: 3px; font-size: 11px; color: var(--faint); }
.as-pick-act { display: flex; align-items: center; gap: 8px; flex: none; }
.as-pick-label { font-size: 11px; color: var(--muted); }
.as-pick-var { width: 104px; }
.as-type-number { color: var(--accent-ink); }
.as-type-string { color: var(--ok); }
.as-type-boolean, .as-type-null { color: var(--warn); }
</style>
