<template>
  <el-dialog
    :model-value="modelValue"
    :title="dialogTitle"
    width="min(720px, 92vw)"
    top="0"
    append-to-body
    destroy-on-close
    class="path-picker-dialog"
    modal-class="path-picker-modal"
    :z-index="zIndex"
    :close-on-press-escape="!creating"
    @update:model-value="close"
    @open="onOpen"
  >
    <div class="picker">
      <div class="picker-bar">
        <div class="crumbs">
          <button type="button" class="crumb" :class="{ current: !path }" @click="go('')">
            {{ mode === 'dir' ? '工作区根目录' : '工作区' }}
          </button>
          <template v-for="(segment, index) in segments" :key="`${segment}-${index}`">
            <span class="crumb-sep">/</span>
            <button
              type="button"
              class="crumb"
              :class="{ current: index === segments.length - 1 }"
              @click="go(segmentPath(index))"
            >{{ segment }}</button>
          </template>
        </div>
        <div class="bar-actions">
          <el-button
            text
            size="small"
            :disabled="(mode === 'file' && !workspace) || !!error"
            @click="startCreate"
          >＋ 新建文件夹</el-button>
          <el-button text size="small" :disabled="!path" @click="go(parentPath)">↑ 上一级</el-button>
        </div>
      </div>

      <div v-if="mode === 'file' && !workspace" class="picker-empty">请先选择工作区，再选择目标文件。</div>
      <div v-else v-loading="loading" class="picker-list">
        <div v-if="error" class="picker-error">{{ error }}</div>
        <template v-else>
          <!-- 新建文件夹：就地输入，回车即建并直接进去，不再多开一层弹窗。 -->
          <div v-if="creating" class="row is-dir is-creating">
            <el-icon class="row-icon"><Folder /></el-icon>
            <el-input
              ref="folderInput"
              v-model="newDirName"
              size="small"
              placeholder="文件夹名，回车创建"
              maxlength="80"
              @keyup.enter="submitDir"
              @keyup.esc="cancelCreate"
            />
            <el-button
              size="small"
              type="primary"
              :loading="creatingBusy"
              :disabled="!newDirName.trim()"
              @click="submitDir"
            >创建</el-button>
            <el-button size="small" text :disabled="creatingBusy" @click="cancelCreate">取消</el-button>
          </div>

          <!-- 文件模式把文件排在前面：这里的目标是选文件，子目录只用于进入下级。 -->
          <div v-if="mode === 'file' && files.length" class="list-label">文件 · {{ files.length }}</div>
          <div
            v-for="file in files"
            :key="`f-${file.path}`"
            :class="['row', 'is-file', { selected: selectedFile === file.path }]"
            role="button"
            tabindex="0"
            @click="selectFile(file)"
            @keydown.enter="selectFile(file)"
          >
            <el-icon class="row-icon"><Document /></el-icon>
            <span class="row-name">{{ file.name }}</span>
            <span class="row-size">{{ formatSize(file.size) }}</span>
          </div>

          <div v-if="mode === 'file' && dirs.length" class="list-label">子目录 · {{ dirs.length }}</div>
          <div
            v-for="dir in dirs"
            :key="`d-${dir.path}`"
            class="row is-dir"
            role="button"
            tabindex="0"
            @click="go(dir.path)"
            @keydown.enter="go(dir.path)"
          >
            <el-icon class="row-icon"><Folder /></el-icon>
            <span class="row-name">{{ dir.name }}</span>
            <span class="row-marks">
              <em v-for="mark in dir.marks || []" :key="mark" :class="['mark', `mark-${mark}`]">{{ markLabel(mark) }}</em>
            </span>
            <span v-if="mode === 'dir'" class="row-pick" @click.stop="choose(dir.path)">选择</span>
            <span v-else class="row-enter">进入 ›</span>
          </div>

          <div v-if="!dirs.length && !files.length && !creating" class="picker-empty">
            {{ mode === 'dir' ? '这个目录下没有子目录' : '这个目录下没有可选的测试文件' }}
          </div>
        </template>
      </div>

      <div v-if="mode === 'file' && workspace" class="picker-new">
        <el-input
          v-model="newName"
          :placeholder="`新建文件名，例如 ${defaultFile}`"
          maxlength="120"
          clearable
          @keyup.enter="confirm"
        >
          <template #prepend>新建</template>
        </el-input>
        <div :class="['picker-hint', { 'is-error': !!invalidReason }]">{{ nameHint }}</div>
      </div>
    </div>

    <template #footer>
      <div class="picker-footer">
        <span class="picker-target" :title="pendingPath">{{ pendingLabel }}</span>
        <div class="picker-actions">
          <el-button @click="close(false)">取消</el-button>
          <el-button type="primary" :disabled="confirmDisabled" @click="confirm">确定</el-button>
        </div>
      </div>
    </template>
  </el-dialog>
</template>

<script setup>
import { computed, nextTick, ref } from 'vue'
import { ElMessage } from 'element-plus'
import { Document, Folder } from '@element-plus/icons-vue'
import api from '../api'

const props = defineProps({
  modelValue: { type: Boolean, default: false },
  // dir：选择工作区（路径相对 AUTOMATION_WORKSPACE_ROOT）；file：选择目标文件（路径相对工作区）
  mode: { type: String, default: 'dir' },
  workspace: { type: String, default: '' },
  framework: { type: String, default: 'robot-selenium' },
  startPath: { type: String, default: '' },
  defaultName: { type: String, default: '' },
  // 打开时预填的「新建文件名」。用来「换个目录但保持同名」：
  // 不预填的话，用户要改的只是目录，却得把整个文件名再敲一遍。
  initialName: { type: String, default: '' },
  // 调用方可能处在自己的全屏浮层里（例如任务书），需要把弹窗压到它上面
  zIndex: { type: Number, default: undefined }
})
const emit = defineEmits(['update:modelValue', 'select', 'loaded'])

const DEFAULT_EXT = { 'robot-selenium': '.robot', 'playwright-ts': '.spec.ts' }
const MARK_LABELS = { git: 'Git', node: 'Node', playwright: 'Playwright', python: 'Python', robot: 'Robot' }
// 文件名主体上限。Windows 单个文件名是 255 个 UTF-16 字符，但中文名通常还带目录，
// 80 已经足够描述清楚，再长只会让路径列和报告标题都放不下。
const MAX_NAME = 80
// Windows 文件名不允许的字符。以前只挡了 `/` 和 `\`，但 `:` `?` `*` 这些同样写不进去，
// 原来是等 emit 报错才暴露，用户看到的只是「失败」。
const BAD_CHARS = ['/', '\\', ':', '*', '?', '"', '<', '>', '|']

const path = ref('')
// dirs/files 属于哪个目录。点「选择」会先改 path 再确认，所以要用独立变量记住列表来源。
const listingPath = ref('')
const dirs = ref([])
const files = ref([])
const loading = ref(false)
const error = ref('')
const selectedFile = ref('')
const newName = ref('')
// 新建文件夹：就地输入，不弹二级弹窗（弹窗套弹窗的层级很难看）
const creating = ref(false)
const creatingBusy = ref(false)
const newDirName = ref('')
const folderInput = ref(null)

const dialogTitle = computed(() => (props.mode === 'dir' ? '选择工作区目录' : '选择目标文件'))
const segments = computed(() => (path.value ? path.value.split('/').filter(Boolean) : []))
const parentPath = computed(() => segments.value.slice(0, -1).join('/'))
const defaultFile = computed(() => {
  const base = props.defaultName || 'recorded_flow'
  const ext = DEFAULT_EXT[props.framework] || '.robot'
  return base.includes('.') ? base : base + ext
})

// 只允许填文件名，子目录请在列表里进入，避免拼出工作区外的路径。
const illegalChars = computed(() => BAD_CHARS.filter(ch => newName.value.includes(ch)))
const invalidName = computed(() => illegalChars.value.length > 0 || newName.value.trim().includes('..'))
// 为什么不能确定，逐条说清楚。以前只把按钮置灰、hint 里放一句笼统的「只能填写文件名」，
// 粘贴一个带 `/` 的标题进来，看起来就像「粘贴没生效」。
const invalidReason = computed(() => {
  const name = newName.value.trim()
  if (!name) return ''
  const parts = []
  if (illegalChars.value.length) {
    // `/` 和 `\` 单独说明：它们是路径分隔符，含义是「放进子目录」，和其余非法字符不同。
    const seps = illegalChars.value.filter(ch => ch === '/' || ch === '\\')
    const others = illegalChars.value.filter(ch => ch !== '/' && ch !== '\\')
    if (seps.length) parts.push('不能包含 / 或 \\（要放进子目录，请先在列表里进入该目录）')
    if (others.length) parts.push(`不能包含 ${others.join(' ')}`)
  }
  if (name.includes('..')) parts.push('不能包含 ..')
  return parts.join('；')
})
/** `a/b.robot` → ['a/b', '.robot']；没有扩展名时第二项为空串。 */
function splitExt(name) {
  const cut = name.lastIndexOf('.')
  return cut > 0 ? [name.slice(0, cut), name.slice(cut)] : [name, '']
}
const normalisedName = computed(() => {
  let name = newName.value.trim().replace(/^\/+/, '')
  if (!name || invalidName.value) return ''
  if (!name.includes('.')) name += DEFAULT_EXT[props.framework] || '.robot'
  // 截断只砍主体、保住扩展名：`很长很长的名字.robot` 不能变成 `很长很长的名.rob`。
  const [body, ext] = splitExt(name)
  return body.length > MAX_NAME ? `${body.slice(0, MAX_NAME)}${ext}` : name
})
const truncated = computed(() => {
  const raw = newName.value.trim()
  if (!raw || invalidName.value) return false
  const full = raw.includes('.') ? raw : `${raw}${DEFAULT_EXT[props.framework] || '.robot'}`
  return splitExt(full)[0].length > MAX_NAME
})
const pendingPath = computed(() => {
  if (props.mode !== 'file') return path.value
  if (!props.workspace) return ''
  if (normalisedName.value) return join(path.value, normalisedName.value)
  return selectedFile.value
})
const pendingLabel = computed(() => {
  if (props.mode === 'dir') return path.value ? `相对路径：${path.value}` : '将选择根目录本身'
  if (invalidReason.value) return `文件名不合法：${invalidReason.value}`
  if (!pendingPath.value) return '请选择文件或填写新文件名'
  return `目标文件：${pendingPath.value}`
})
// 文件模式下「确定」只要用户动了手就能点：填了非法名也让点，点了再把原因弹出来。
// 灰按钮无法解释自己为什么灰——上次的「粘贴后按钮还是黑的」就是这么来的。
const hasTarget = computed(() => !!selectedFile.value || !!newName.value.trim())
const confirmDisabled = computed(() => {
  if (props.mode === 'dir') return loading.value || !!error.value
  return !props.workspace || !hasTarget.value
})
const nameHint = computed(() => {
  if (invalidReason.value) return invalidReason.value
  if (!normalisedName.value) return `留空则在 ${path.value || '工作区根目录'} 下选择已有文件。`
  const exists = files.value.some(file => file.path === pendingPath.value)
  // 截断后的完整名字在 footer 的「目标文件：…」里已经显示了，这里不重复一遍，
  // 否则一行提示会顶满整个弹窗宽度。
  const cut = truncated.value ? `名字超过 ${MAX_NAME} 字，已按上限截断。` : ''
  return exists ? `${cut}该文件已存在，生成时会提示是否覆盖。` : `${cut}将写入 ${pendingPath.value}`
})

function markLabel(mark) { return MARK_LABELS[mark] || mark }
function join(base, name) { return base ? `${base}/${name}` : name }
function segmentPath(index) { return segments.value.slice(0, index + 1).join('/') }
function formatSize(size) {
  const value = Number(size || 0)
  if (value >= 1024 * 1024) return `${(value / 1024 / 1024).toFixed(1)} MB`
  if (value >= 1024) return `${Math.round(value / 1024)} KB`
  return `${value} B`
}

function close(visible = false) {
  // 没创建的半截输入不跟着留到下一次打开
  cancelCreate()
  emit('update:modelValue', visible)
}

// ---- 新建文件夹 ----
function startCreate() {
  creating.value = true
  newDirName.value = ''
  nextTick(() => folderInput.value?.focus())
}

function cancelCreate() {
  creating.value = false
  newDirName.value = ''
}

async function submitDir() {
  const name = newDirName.value.trim()
  if (!name || creatingBusy.value) return
  creatingBusy.value = true
  try {
    const { data } = await api.createAutomationFolder({
      // 文件模式的路径相对工作区，目录模式相对根目录——和两个 GET 接口的基准保持一致。
      workspace: props.mode === 'file' ? props.workspace : '',
      path: path.value,
      name
    })
    ElMessage.success(`已创建文件夹：${data.name}`)
    cancelCreate()
    await go(data.path)
  } catch (err) {
    // 不关输入行：名字重了或含非法字符时，用户改两个字就能重试。
    ElMessage.warning(err.response?.data?.error || '创建文件夹失败')
  } finally {
    creatingBusy.value = false
  }
}

function onOpen() {
  error.value = ''
  selectedFile.value = ''
  newName.value = String(props.initialName || '').trim()
  go(props.startPath || '')
}

async function go(target, allowFallback = true) {
  // 换目录时收起输入行：否则它会跟着到新目录，一不小心就建到别处去。
  cancelCreate()
  path.value = target || ''
  if (props.mode === 'file' && !props.workspace) {
    dirs.value = []
    files.value = []
    return
  }
  loading.value = true
  error.value = ''
  selectedFile.value = ''
  try {
    const { data } = props.mode === 'dir'
      ? await api.browseAutomationDirs(path.value)
      : await api.browseAutomationFiles(props.workspace, path.value, props.framework)
    path.value = data.path || ''
    listingPath.value = path.value
    dirs.value = data.dirs || []
    files.value = props.mode === 'dir' ? [] : (data.files || [])
    if (props.mode === 'dir' && data.root) emit('loaded', { root: data.root })
  } catch (err) {
    dirs.value = []
    files.value = []
    loading.value = false
    // 记住的路径可能已经被改名或删除：退回起点重来一次，别把用户卡在错误页。
    if (allowFallback && path.value) {
      await go('', false)
      return
    }
    error.value = err.response?.data?.error || '读取目录失败'
    return
  }
  loading.value = false
}

function selectFile(file) {
  selectedFile.value = file.path
  newName.value = ''
}

function choose(target) {
  path.value = target
  confirm()
}

function confirm() {
  if (props.mode === 'file') {
    // 按钮在填了非法名时仍可点，所以校验挪到这里：点一下就知道哪儿不对，比灰着强。
    if (invalidReason.value) {
      ElMessage.warning(invalidReason.value)
      return
    }
    if (!pendingPath.value) {
      ElMessage.warning('请选择列表里的文件，或填写一个新的文件名')
      return
    }
  }
  emit('select', {
    path: pendingPath.value,
    // dirs 是「当前列表所属目录」的子目录；dirsOf 让调用方判断它是否就是刚选中的目录。
    dirs: dirs.value.map(item => item.name),
    dirsOf: listingPath.value,
    files: files.value.map(item => item.path)
  })
  close(false)
}
</script>

<style scoped>
.picker { display:flex; flex-direction:column; gap:12px; flex:1; min-height:0; }
.picker-bar { display:flex; align-items:center; justify-content:space-between; gap:12px; padding:8px 10px; border:1px solid var(--line-soft); border-radius:10px; background:var(--bg-sunken); flex:none; }
.bar-actions { display:flex; align-items:center; gap:2px; flex-shrink:0; }
.crumbs { display:flex; align-items:center; flex-wrap:wrap; gap:2px; min-width:0; }
.crumb { padding:2px 6px; border:none; border-radius:6px; background:transparent; color:var(--accent); font-size:12.5px; font-weight:600; cursor:pointer; max-width:220px; overflow:hidden; text-overflow:ellipsis; white-space:nowrap; }
.crumb:hover { background:var(--accent-soft); }
.crumb.current { color:var(--ink); cursor:default; }
.crumb.current:hover { background:transparent; }
.crumb-sep { color:var(--faint); font-size:12px; }

/* 列表区高度不再是固定 320：基准 320，窗口矮时由 flex 压缩，最低 140 再往下就滚动。 */
.picker-list { flex:1 1 320px; min-height:140px; overflow-y:auto; border:1px solid var(--line-soft); border-radius:10px; padding:6px; }
.picker-list::-webkit-scrollbar { width:8px; }
.picker-list::-webkit-scrollbar-thumb { background:var(--scroll-thumb); border-radius:4px; }
.list-label { padding:8px 10px 4px; color:var(--faint); font-size:11.5px; font-weight:700; letter-spacing:.3px; }
.row { display:flex; align-items:center; gap:10px; padding:9px 10px; border-radius:8px; cursor:pointer; transition:background .15s ease; }
.row:hover { background:var(--bg-hover); }
.row.is-file.selected { background:var(--accent-soft); box-shadow:inset 0 0 0 1px var(--accent-line); }
/* 新建输入行：不是真目录，别给「可点击」的悬停反馈 */
.row.is-creating, .row.is-creating:hover { background:var(--bg-sunken); cursor:default; }
.row.is-creating .el-input { flex:1; min-width:0; }
.row.is-creating .el-button { flex-shrink:0; margin-left:0; }
.row-icon { color:var(--muted); font-size:16px; flex-shrink:0; }
.row.is-dir .row-icon { color:var(--warn); }
.row-name { flex:1; min-width:0; color:var(--ink); font-size:13.5px; overflow:hidden; text-overflow:ellipsis; white-space:nowrap; }
.row-marks { display:flex; gap:4px; flex-shrink:0; }
.mark { padding:1px 6px; border-radius:5px; font-style:normal; font-size:11px; font-weight:600; background:var(--chip-bg); color:var(--chip-ink); }
.mark-git { background:var(--warn-soft); color:var(--warn); }
.mark-playwright { background:var(--ok-soft); color:var(--ok); }
.mark-robot { background:var(--accent-soft); color:var(--accent-ink); }
.mark-python { background:var(--bg-sunken); color:var(--ink-2); }
.mark-node { background:var(--ok-soft); color:var(--ok); }
.row-size { flex-shrink:0; color:var(--faint); font-size:12px; font-variant-numeric:tabular-nums; }
.row-enter { flex-shrink:0; color:var(--faint); font-size:12px; }
.row-pick { flex-shrink:0; padding:3px 10px; border:1px solid var(--accent-line); border-radius:6px; background:var(--bg-card); color:var(--accent); font-size:12px; font-weight:600; }
.row-pick:hover { background:var(--accent); border-color:var(--accent); color:#fff; }
.picker-empty { display:flex; align-items:center; justify-content:center; height:100%; min-height:120px; padding:24px; color:var(--muted); font-size:13px; }
.picker-error { padding:12px; color:var(--danger); font-size:13px; line-height:1.6; }

.picker-new { display:flex; flex-direction:column; gap:6px; }
.picker-hint { color:var(--muted); font-size:12px; line-height:1.5; }
/* 非法文件名的说明要能被一眼看到：贴在输入框下面、用错误色，而不是和普通提示同色。 */
.picker-hint.is-error { color:var(--danger); }

.picker-footer { display:flex; align-items:center; justify-content:space-between; gap:16px; }
.picker-target { min-width:0; color:var(--ink-2); font-size:12.5px; overflow:hidden; text-overflow:ellipsis; white-space:nowrap; }
.picker-actions { display:flex; gap:8px; flex-shrink:0; }
</style>

<!-- el-dialog 被 append-to-body 挪到了 body 下，scoped 选择器够不着它，只能写全局。
     全部挂在 .path-picker-modal 前缀下（由 modal-class 提供），不影响其他弹窗。 -->
<style>
/* 原来靠 top="8vh" 定位：弹窗高度一旦接近窗口高，底边就贴住屏幕（1080×700 时只剩 22px）。
   改成在遮罩层里 flex 居中 —— 上下留白永远对称；窗口矮时弹窗自己收缩，列表内部滚动。 */
.path-picker-modal .el-overlay-dialog {
  display: flex;
  align-items: center;
  justify-content: center;
  padding: 28px 24px;
  box-sizing: border-box;
  overflow: auto;
}
.path-picker-modal .el-dialog {
  margin: 0 !important;      /* Element 用 margin-top 表达 top，这里交给上面的 flex */
  max-width: 100%;
  max-height: 100%;          /* 不越过遮罩层的 padding box */
  display: flex;
  flex-direction: column;
}
.path-picker-modal .el-dialog__header,
.path-picker-modal .el-dialog__footer { flex: none; }
/* min-height:0 是必需的：flex 子项默认 min-height:auto 不会收缩，
   列表就会把弹窗顶出 max-height，等于没限高。 */
.path-picker-modal .el-dialog__body {
  flex: 1;
  min-height: 0;
  display: flex;
  flex-direction: column;
  overflow: hidden;
}
</style>
