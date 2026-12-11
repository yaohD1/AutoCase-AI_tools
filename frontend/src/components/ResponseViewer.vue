<template>
  <div class="rv">
    <div class="rv-bar">
      <el-input
        v-model="keyword"
        size="small"
        class="rv-search"
        :prefix-icon="Search"
        placeholder="搜字段名、路径，或页面上看到的那个值"
        :disabled="!isJson"
        clearable
      />
      <span class="rv-count">{{ countText }}</span>
    </div>

    <div v-loading="loading" class="rv-body">
      <div v-if="error" class="rv-empty">{{ error }}</div>
      <template v-else-if="!loading">
        <div v-if="!raw" class="rv-empty">
          这条请求没留下响应体：可能是非文本类型（图片、文件流），或者响应超过了 512KB。
        </div>
        <template v-else-if="!isJson">
          <div class="rv-empty">这段响应不是 JSON，只能看，不能点选字段。</div>
          <pre class="rv-raw">{{ raw }}</pre>
        </template>
        <template v-else-if="keyword.trim()">
          <div v-if="!hitRows.length" class="rv-empty">
            没找到。换成字段名试试，或者清空搜索按结构翻。
          </div>
          <button
            v-for="(row, index) in visibleHits"
            :key="row.path + '#' + index"
            type="button"
            class="rv-hit"
            :class="{ 'is-on': selected === row.path }"
            :title="`${row.path} = ${row.text}`"
            @click="pick(row)"
          >
            <span class="rv-path">{{ row.path || '(整个响应)' }}</span>
            <span class="rv-val-inline" :class="'is-' + row.type">{{ row.text }}</span>
            <span class="rv-ctx">{{ row.siblings }}</span>
          </button>
          <div v-if="hitMore" class="rv-more">还有 {{ hitMore }} 处没列出来，把搜索写具体一点</div>
        </template>
        <template v-else>
          <template v-for="(row, index) in rows" :key="row.kind + ':' + (row.path || 'root') + ':' + index">
            <div
              v-if="row.kind === 'more'"
              class="rv-more"
              :style="{ paddingLeft: 8 + row.depth * 14 + 'px' }"
            >
              <button type="button" class="rv-more-btn" @click="expandAll(row)">
                还有 {{ row.left }} 项 · 展开
              </button>
            </div>
            <div
              v-else
              class="rv-row"
              :class="{
                'is-leaf': row.kind === 'leaf',
                'is-node': row.kind === 'node',
                'is-on': row.kind === 'leaf' && selected === row.path
              }"
              :style="rowStyle(row)"
              @click="onRow(row)"
            >
              <span class="rv-key">
                <i v-if="row.kind === 'node'" class="rv-caret">{{ row.open ? '▾' : '▸' }}</i>
                <i v-else class="rv-caret"></i>
                <span class="rv-kname">{{ row.key }}</span>
              </span>
              <span class="rv-val">
                <span v-if="row.kind === 'node'" class="rv-size">
                  {{ row.type === 'array' ? row.count + ' 项' : row.count + ' 个字段' }}
                </span>
                <span v-else :class="'is-' + row.type">{{ row.text }}</span>
              </span>
              <span v-if="row.kind === 'leaf'" class="rv-take">取用</span>
            </div>
          </template>
        </template>
      </template>
    </div>

    <div v-if="truncated" class="rv-note">
      响应超过 256KB，只保留了前 256KB，后半段的字段搜不到。
    </div>
    <div v-else-if="capped" class="rv-note">
      响应太长，只索引了前 5000 个节点，更深的字段搜不到。
    </div>
  </div>
</template>

<script setup>
import { computed, ref, watch } from 'vue'
import { Search } from '@element-plus/icons-vue'
import api from '../api'

const props = defineProps({
  item: { type: Object, default: null }
})
const emit = defineEmits(['select'])

const ARRAY_PREVIEW = 3
const NODE_LIMIT = 5000
const HIT_LIMIT = 200
const SIBLING_KEYS = ['name', 'label', 'title', 'code', 'status', 'type', 'msg', 'message']

const loading = ref(false)
const error = ref('')
const raw = ref('')
const json = ref(null)
const isJson = ref(false)
const truncated = ref(false)
const keyword = ref('')
const selected = ref('')
const collapsed = ref(new Set())
const arrayFull = ref(new Set())

function kindOf(value) {
  if (value === null) return 'null'
  if (Array.isArray(value)) return 'array'
  if (typeof value === 'object') return 'object'
  if (typeof value === 'number') return 'number'
  if (typeof value === 'boolean') return 'boolean'
  return 'string'
}

function entriesOf(node, kind) {
  return kind === 'array' ? node.map((item, index) => [index, item]) : Object.entries(node)
}

function childPath(parent, key, parentKind) {
  if (parentKind === 'array') return `${parent}[${key}]`
  return parent ? `${parent}.${key}` : String(key)
}

/** 数组元素显示成 [0]，和路径里的写法一致；光写 0 看不出它是下标。 */
function labelOf(key, parentKind) {
  return parentKind === 'array' ? `[${key}]` : String(key)
}

function previewValue(node) {
  const kind = kindOf(node)
  if (kind === 'string') {
    const text = String(node)
    const shown = text.length > 90 ? text.slice(0, 90) + '…' : text
    return JSON.stringify(shown)
  }
  if (kind === 'null') return 'null'
  return String(node)
}

/** 认记录用的旁证：同类元素里挑几个短标量拼一行，同值在多条记录里出现时靠它区分。 */
function siblingText(entries, selfKey) {
  if (!entries || !entries.length) return ''
  const scalars = entries.filter(([key, value]) => {
    const kind = kindOf(value)
    return String(key) !== String(selfKey) && kind !== 'object' && kind !== 'array'
  })
  const preferred = scalars.filter(([key]) => SIBLING_KEYS.includes(String(key)))
  const rest = scalars.filter(([key]) => !SIBLING_KEYS.includes(String(key)))
  const picked = []
  for (const [key, value] of preferred.concat(rest)) {
    if (picked.length >= 3) break
    const text = previewValue(value)
    if (text.length > 40) continue
    picked.push(`${key} ${text}`)
  }
  return picked.join(' · ')
}

/** 千分位和首尾空格会让「页面上是 1,234、响应里是 1234」这种明明存在的值搜不到。 */
function normalize(text) {
  return String(text || '').replace(/,/g, '').trim().toLowerCase()
}

const rows = computed(() => {
  if (!isJson.value) return []
  const out = []
  const walk = (node, path, key, depth, entries, parentKind) => {
    const kind = kindOf(node)
    if (kind !== 'object' && kind !== 'array') {
      out.push({
        kind: 'leaf', path, key, depth, type: kind, value: node,
        text: previewValue(node),
        siblings: parentKind === 'array' ? '' : siblingText(entries, key)
      })
      return
    }
    const kids = entriesOf(node, kind)
    const open = !collapsed.value.has(path)
    out.push({ kind: 'node', path, key, depth, type: kind, count: kids.length, open })
    if (!open) return
    const limit = kind === 'array' && !arrayFull.value.has(path)
      ? Math.min(ARRAY_PREVIEW, kids.length) : kids.length
    kids.slice(0, limit).forEach(([childKey, child]) => {
      walk(child, childPath(path, childKey, kind), labelOf(childKey, kind), depth + 1, kids, kind)
    })
    // 「还有 N 项」必须排在它自己那几个元素后面，堆到列表末尾就不知道是谁的了。
    if (limit < kids.length) {
      out.push({ kind: 'more', path, depth: depth + 1, left: kids.length - limit })
    }
  }

  const rootKind = kindOf(json.value)
  if (rootKind === 'object' || rootKind === 'array') {
    const kids = entriesOf(json.value, rootKind)
    kids.forEach(([childKey, child]) => {
      walk(child, childPath('', childKey, rootKind), labelOf(childKey, rootKind), 0, kids, rootKind)
    })
  } else {
    out.push({ kind: 'leaf', path: '', key: '(整个响应)', depth: 0, type: rootKind, value: json.value, text: previewValue(json.value), siblings: '' })
  }
  return out
})

/** 搜索走全量索引：可见行里折叠着的字段也要能搜到。 */
const index = computed(() => {
  if (!isJson.value) return { leaves: [], capped: false }
  const leaves = []
  let nodes = 0
  let hitCap = false
  const walk = (node, path, key, depth, entries, parentKind) => {
    if (nodes >= NODE_LIMIT) { hitCap = true; return }
    nodes += 1
    const kind = kindOf(node)
    if (kind === 'object' || kind === 'array') {
      const kids = entriesOf(node, kind)
      kids.slice(0, 200).forEach(([childKey, child]) => {
        walk(child, childPath(path, childKey, kind), labelOf(childKey, kind), depth + 1, kids, kind)
      })
      return
    }
    leaves.push({
      path, key, depth, type: kind, value: node,
      text: previewValue(node),
      siblings: parentKind === 'array' ? '' : siblingText(entries, key)
    })
  }
  const rootKind = kindOf(json.value)
  if (rootKind === 'object' || rootKind === 'array') {
    const rootKids = entriesOf(json.value, rootKind)
    rootKids.forEach(([childKey, child]) => {
      walk(child, childPath('', childKey, rootKind), labelOf(childKey, rootKind), 0, rootKids, rootKind)
    })
  } else {
    leaves.push({ path: '', key: '(整个响应)', depth: 0, type: rootKind, value: json.value, text: previewValue(json.value), siblings: '' })
  }
  return { leaves, capped: hitCap }
})

const hitRows = computed(() => {
  const word = keyword.value.trim()
  if (!word) return []
  const target = normalize(word)
  const matched = []
  for (const leaf of index.value.leaves) {
    const inPath = normalize(leaf.path).includes(target)
    const valueText = normalize(leaf.type === 'string' ? leaf.value : leaf.text)
    const exact = valueText === target
    const contains = valueText.includes(target)
    if (!inPath && !contains) continue
    // 数字精确命中排最前：页面上的「2」多半就是这个 2 本身，而不是某个 id 里的 2。
    let rank = 4
    if (exact && leaf.type === 'number') rank = 0
    else if (exact) rank = 1
    else if (inPath) rank = 2
    else rank = 3
    matched.push({ ...leaf, rank })
  }
  matched.sort((a, b) => a.rank - b.rank)
  return matched
})

const hitMore = computed(() => Math.max(0, hitRows.value.length - HIT_LIMIT))
const visibleHits = computed(() => hitRows.value.slice(0, HIT_LIMIT))
const capped = computed(() => index.value.capped)
const countText = computed(() => {
  if (!isJson.value) return ''
  if (keyword.value.trim()) return `${hitRows.value.length} 处命中`
  return `${rows.value.length} 行`
})

function rowStyle(row) {
  return {
    paddingLeft: `${8 + row.depth * 14}px`,
    '--keyw': `${Math.max(70, 200 - row.depth * 14)}px`
  }
}

function onRow(row) {
  if (row.kind === 'node') {
    const next = new Set(collapsed.value)
    if (next.has(row.path)) next.delete(row.path)
    else next.add(row.path)
    collapsed.value = next
    return
  }
  if (row.kind === 'leaf') pick(row)
}

function expandAll(row) {
  const next = new Set(arrayFull.value)
  next.add(row.path)
  arrayFull.value = next
}

function pick(row) {
  selected.value = row.path
  emit('select', { path: row.path, value: row.value, text: row.text, type: row.type })
}

async function load() {
  if (!props.item || !props.item.id) return
  loading.value = true
  error.value = ''
  raw.value = ''
  json.value = null
  isJson.value = false
  truncated.value = false
  keyword.value = ''
  selected.value = ''
  collapsed.value = new Set()
  arrayFull.value = new Set()
  try {
    const { data } = await api.getRecordingApiItem(props.item.id)
    const detail = (data && data.item) || {}
    raw.value = detail.response_body || ''
    truncated.value = !!detail.response_truncated
    if (!raw.value) return
    try {
      json.value = JSON.parse(raw.value)
      isJson.value = true
    } catch {
      // 不是 JSON 就退成只读文本，别把整段响应吞掉。
      isJson.value = false
    }
  } catch (err) {
    error.value = err?.response?.data?.error || err?.message || '读不到这条响应'
  } finally {
    loading.value = false
  }
}

watch(() => props.item && props.item.id, load, { immediate: true })
</script>

<style scoped>
.rv { display: flex; flex-direction: column; min-height: 0; }
.rv-bar { display: flex; gap: 10px; align-items: center; padding-bottom: 10px; }
.rv-search { flex: 1; }
.rv-count { flex: none; font-size: 11px; color: var(--faint); white-space: nowrap; }
.rv-body { flex: 1; min-height: 200px; max-height: 56vh; overflow-y: auto; padding-right: 2px; }

.rv-row {
  display: grid; grid-template-columns: var(--keyw) minmax(0, 1fr) auto;
  gap: 10px; align-items: center; height: 22px; border-radius: 4px;
  cursor: default; position: relative;
}
.rv-row:hover { background: var(--bg-hover); }
.rv-row.is-node { cursor: pointer; }
.rv-row.is-leaf { cursor: pointer; }
.rv-row.is-on { background: var(--accent-soft); box-shadow: inset 2px 0 0 var(--accent); }

.rv-key { display: flex; align-items: center; gap: 4px; overflow: hidden; }
.rv-kname {
  overflow: hidden; text-overflow: ellipsis; white-space: nowrap;
  font-family: ui-monospace, Consolas, monospace; font-size: 12px; color: var(--muted);
}
.rv-row.is-node .rv-kname { color: var(--ink-2); }
.rv-caret {
  width: 11px; flex: none; font-style: normal; font-size: 10px;
  color: var(--faint); text-align: center;
}
.rv-val {
  overflow: hidden; text-overflow: ellipsis; white-space: nowrap;
  font-family: ui-monospace, Consolas, monospace; font-size: 12px;
}
.rv-size { font-size: 10.5px; color: var(--faint); }
.rv-val .is-string, .rv-val-inline.is-string { color: var(--ok); }
.rv-val .is-number, .rv-val-inline.is-number { color: var(--accent-ink); }
.rv-val .is-boolean, .rv-val .is-null,
.rv-val-inline.is-boolean, .rv-val-inline.is-null { color: var(--warn); }

.rv-take {
  position: absolute; right: 8px; top: 50%; transform: translateY(-50%);
  padding: 1px 6px; border-radius: 4px;
  background: var(--accent-soft); color: var(--accent-ink);
  font-size: 10.5px; opacity: 0; pointer-events: none;
}
.rv-row.is-leaf:hover .rv-take { opacity: 1; }

.rv-more { padding: 1px 0; }
.rv-more-btn {
  padding: 2px 6px; border: 0; border-radius: 5px; background: none;
  font-family: ui-monospace, Consolas, monospace; font-size: 11px;
  color: var(--accent-ink); cursor: pointer;
}
.rv-more-btn:hover { background: var(--accent-soft); }

.rv-hit {
  display: grid; grid-template-columns: minmax(0, 1.4fr) 92px minmax(0, 1.4fr);
  gap: 10px; align-items: center; width: 100%; height: 26px;
  padding: 0 6px; margin-bottom: 2px; border: 0; border-radius: 5px;
  background: none; text-align: left; cursor: pointer;
}
.rv-hit:hover { background: var(--bg-hover); }
.rv-hit.is-on { background: var(--accent-soft); box-shadow: inset 2px 0 0 var(--accent); }
.rv-path {
  overflow: hidden; text-overflow: ellipsis; white-space: nowrap;
  font-family: ui-monospace, Consolas, monospace; font-size: 11.5px; color: var(--ink-2);
}
.rv-val-inline {
  overflow: hidden; text-overflow: ellipsis; white-space: nowrap;
  font-family: ui-monospace, Consolas, monospace; font-size: 11.5px;
}
.rv-ctx {
  overflow: hidden; text-overflow: ellipsis; white-space: nowrap;
  font-size: 10.5px; color: var(--faint);
}

.rv-raw {
  margin: 0; padding: 10px; border-radius: 7px; background: var(--bg-code);
  color: var(--bg-code-ink);
  font-family: ui-monospace, Consolas, monospace; font-size: 11.5px; line-height: 1.65;
  white-space: pre-wrap; word-break: break-all;
}
.rv-empty { padding: 18px 0; font-size: 11.5px; line-height: 1.7; color: var(--faint); }
.rv-note { padding-top: 8px; font-size: 11px; color: var(--warn); }
</style>
