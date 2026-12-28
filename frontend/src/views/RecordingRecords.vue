<template>
  <div class="list-page ui-buttons rec-page">
    <!-- 页头：返回在左上（导航归左边），右上只有刷新 -->
    <div class="list-head">
      <div class="list-head-main">
        <div class="head-row">
          <button type="button" class="head-back" @click="$router.push('/recording')">
            <svg width="13" height="13" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
              <path d="M13 8H3.5M7 3.5L2.5 8 7 12.5" />
            </svg>
            返回录制
          </button>
          <div class="eyebrow">录制 · RECORDS</div>
        </div>
        <h1 class="list-title">记录</h1>
        <p class="list-sub">
          <template v-if="activeTab === 'drafts'">
            共 <b>{{ draftRows.length }}</b> 条录制记录；可以继续录制、重命名或删除。
          </template>
          <template v-else>
            共 <b>{{ genRows.length }}</b> 条记录<template v-if="pendingCount">，其中 <b>{{ pendingCount }}</b> 条未提交</template>；
            可以预览文件内容、提交到 Git，或撤销这次写入。
          </template>
        </p>
      </div>
      <div class="list-head-actions">
        <!-- 导入 / 导出挨着放：这两个动作是同一件事的两端（家里导、公司入），
             分开放会让人到处找。导出做下拉，因为「当前这条」和「全部」是两个不同的念头。 -->
        <input ref="importInput" type="file" accept=".json,application/json" hidden @change="onImportFile" />
        <el-button :icon="Upload" :loading="importing" @click="pickImportFile">导入</el-button>
        <el-dropdown trigger="click" @command="onExportCommand">
          <el-button :icon="Download">
            导出<el-icon class="el-icon--right"><ArrowDown /></el-icon>
          </el-button>
          <template #dropdown>
            <el-dropdown-menu>
              <el-dropdown-item command="one" :disabled="!draftSelected">
                当前草稿<template v-if="draftSelected">「{{ draftSelected.title || '未命名录制' }}」</template>
              </el-dropdown-item>
              <el-dropdown-item command="all" :disabled="!draftRows.length">
                全部草稿（{{ draftRows.length }} 条，zip）
              </el-dropdown-item>
            </el-dropdown-menu>
          </template>
        </el-dropdown>
        <el-button :icon="Refresh" :loading="loading" @click="reload">刷新</el-button>
      </div>
    </div>

    <!-- 两类记录分开放：录制存档是还没落文件的原始步骤，生成记录是已经写进仓库的结果，
         混在一个列表里按时间排，找「上次录到哪儿」要去生成记录里翻。 -->
    <div class="rec-tabs">
      <button type="button" :class="['rec-tab', { 'is-on': activeTab === 'drafts' }]" @click="switchTab('drafts')">
        录制记录 <span class="rec-tab-count">{{ draftRows.length }}</span>
      </button>
      <button type="button" :class="['rec-tab', { 'is-on': activeTab === 'generations' }]" @click="switchTab('generations')">
        生成记录 <span class="rec-tab-count">{{ genRows.length }}</span>
      </button>
    </div>

    <div class="rec-shell">
      <!-- 左：记录列表。一条记录一行，文件名 + 目录/时间，状态用方片 -->
      <div class="rec-list">
        <div class="rec-list-head">
          <span>{{ activeTab === 'drafts' ? '录制记录' : '生成记录' }}</span>
          <span class="rec-list-count">{{ visibleRows.length }}</span>
        </div>
        <div class="rec-list-scroll">
          <button
            v-for="item in visibleRows"
            :key="item.key"
            type="button"
            :class="['rec-item', { 'is-active': selected && selected.key === item.key }]"
            :title="item.kind === 'draft' ? item.base_url : item.target_path"
            @click="openRecord(item)"
          >
            <!-- 状态收成一个小圆点：录制存档全是同一个状态，挂 6 个一样的橙色片只剩噪点；
                 生成记录那三种状态才真的需要一眼区分，所以只有它常显。 -->
            <span class="rec-head">
              <!-- 圆点始终占位：录制记录里只有选中行点亮，但位置留着，
                   否则选中行的名称会被推开 11px，和其它行左边缘对不齐。 -->
              <span
                :class="['rec-dot', item.kind === 'draft'
                  ? (selected && selected.key === item.key ? 'is-warn' : 'is-blank')
                  : recordStatusTone(item.status)]"
              ></span>
              <span class="rec-name">{{ item.kind === 'draft' ? (item.title || '未命名录制') : baseName(item.target_path) }}</span>
              <!-- 改这条、删这条贴着这条记录本身，比堆在右上方更有归属感；
                   只在选中行出现，平时不占视觉重量。 -->
              <span v-if="item.kind === 'draft' && selected && selected.key === item.key" class="rec-row-act">
                <span
                  class="rec-mini"
                  role="button"
                  tabindex="0"
                  title="重命名"
                  @click.stop="renameDraft"
                  @keydown.enter.stop="renameDraft"
                >
                  <svg width="13" height="13" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round">
                    <path d="M11.5 2.5l2 2L6 12l-2.6.6L4 10z" />
                  </svg>
                </span>
                <span
                  class="rec-mini is-danger"
                  role="button"
                  tabindex="0"
                  title="删除"
                  @click.stop="deleteDraft"
                  @keydown.enter.stop="deleteDraft"
                >
                  <svg width="13" height="13" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round">
                    <path d="M2.5 4.5h11M6 4.5V3h4v1.5M4 4.5l.6 8.2h6.8L12 4.5" />
                  </svg>
                </span>
              </span>
            </span>
            <span class="rec-sub">
              <span class="rec-path">{{ item.kind === 'draft' ? `${item.step_count} 步 · ${shortUrl(item.base_url)}` : dirName(item.target_path) }}</span>
              <span class="rec-time">{{ formatDate(item.updated_at || item.created_at) }}</span>
            </span>
          </button>
          <div v-if="!visibleRows.length && !loading" class="rec-empty">
            {{ activeTab === 'drafts' ? '还没有录制记录：录制页点保存图标，起个名字就会出现在这里' : '还没有生成记录' }}
          </div>
        </div>
      </div>

      <!-- 右：详情。头部固定，中间预览自己滚，提交盒钉在底部 -->
      <div v-if="selected" class="rec-detail">
        <!-- 头部两行：第一行「标题 + 动作」共用一条 32 高的行、垂直居中，
             路径整行退到下面。以前把路径塞在标题块里，32 高的按钮就跨在
             标题和路径两行之间，看着永远是歪的。 -->
        <div class="rec-detail-head">
          <div class="rec-detail-row">
            <div class="rec-title">{{ selected.kind === 'draft' ? (selected.title || '未命名录制') : baseName(selected.target_path) }}</div>
            <!-- 这一排动作统一成「同高同圆角」：状态片 20、按钮 32、间距 8。
                 以前「重命名 / 删除 / 撤销写入」是裸文字，和两边 32 高的按钮对不齐，
                 一排控件高低错开看着就散；现在它们也是 button（文字形态），只是不加框。 -->
            <div class="rec-detail-actions">
              <template v-if="selected.kind === 'draft'">
                <span class="chip is-warn">录制存档</span>
                <!-- 头部只留「下一步」：生成任务书、继续录制。
                     重命名和删除挪到左侧选中行，贴着这条记录本身，少一行按钮。 -->
                <el-button :loading="loadingDraft" :disabled="!selected.step_count" @click="loadDraft">
                  去生成任务书
                </el-button>
                <el-button type="primary" :loading="resuming" :disabled="!selected.step_count" @click="resumeDraft">
                  继续录制
                </el-button>
              </template>
              <template v-else>
                <span :class="['chip', recordStatusTone(selected.status)]">{{ recordStatusLabel(selected.status) }}</span>
                <el-button
                  v-if="selected.status !== 'reverted' && selected.file_exists !== false"
                  :icon="Download"
                  :loading="exportingPackage"
                  @click="exportSelectedPackage"
                >导出生成包</el-button>
                <!-- 和任务书里那颗「去执行」同一条路：带上工作区 + 文件跳到执行页，
                     由执行页定位并勾选这个文件。不在这里直接开跑，登录态还得人看一眼。 -->
                <el-button
                  v-if="selected.status !== 'reverted' && selected.file_exists !== false"
                  type="primary"
                  @click="runSelected"
                >
                  <svg class="rec-run-icon" width="10" height="11" viewBox="0 0 10 11" aria-hidden="true">
                    <path d="M1 0.9L9 5.5L1 10.1Z" fill="currentColor" />
                  </svg>
                  去执行
                </el-button>
                <el-button
                  v-if="selected.status === 'generated' || selected.status === 'committed'"
                  type="danger"
                  text
                  :disabled="reverting"
                  @click="revertSelected"
                >{{ selected.status === 'generated' ? '撤销写入' : '回滚提交' }}</el-button>
              </template>
            </div>
          </div>
          <div class="rec-path is-full" :title="selected.kind === 'draft' ? selected.base_url : selected.target_path">
            {{ selected.kind === 'draft' ? selected.base_url : dirName(selected.target_path) }}
          </div>
        </div>

        <div class="rec-meta">
          <span>{{ frameworkName(selected.framework) }}</span>
          <span class="rec-sep">·</span>
          <template v-if="selected.kind === 'draft'">
            <span>{{ selected.step_count }} 个步骤</span>
            <span class="rec-sep">·</span>
            <span>更新于 {{ formatDate(selected.updated_at) }}</span>
          </template>
          <template v-else>
            <span>模型 {{ selected.model || '—' }}</span>
            <span class="rec-sep">·</span>
            <span>{{ formatDate(selected.created_at) }}</span>
            <span v-if="(selected.steps || []).length" class="rec-sep">·</span>
            <span v-if="(selected.steps || []).length">{{ selected.steps.length }} 个步骤</span>
          </template>
        </div>

        <div class="rec-scroll">
          <!-- 草稿：只渲染步骤清单。没有文件可预览、没有提交可做，把生成记录那套搬过来只会误导。 -->
          <template v-if="selected.kind === 'draft'">
            <div class="rec-note">
              这是一次保存下来的录制。只想重出一次任务书就点「去生成任务书」——只载入步骤，不开浏览器；
              要接着往下录点「继续录制」，它会重新打开浏览器，需要重新登录一次（存档不保存登录态）。
            </div>
            <div v-if="(selected.steps || []).length" class="rec-block">
              <div class="rec-label">已保存的步骤</div>
              <div class="rec-steps">
                <div v-for="(step, index) in selected.steps" :key="step.no" class="rec-step">
                  <span class="rec-step-no">{{ index + 1 }}</span>
                  <span class="rec-step-kind">{{ stepKindLabel(step.type) }}</span>
                  <span class="rec-step-text">{{ step.text || step.value || (step.target && step.target.alias) || '' }}</span>
                </div>
              </div>
            </div>
            <div v-else class="rec-empty">这条存档里没有步骤</div>
          </template>

          <template v-else>
          <div v-if="selected.changed_since_generation && selected.status === 'generated'" class="rec-note is-warn">
            文件在生成后已被改动或删除，提交和撤销都会被拒绝。请先核对文件内容。
          </div>
          <div v-if="selected.status === 'committed'" class="rec-note is-ok">
            已提交 <span class="mono">{{ (selected.commit_hash || '').slice(0, 8) }}</span>
            <template v-if="selected.commit_message">· {{ selected.commit_message }}</template>
          </div>

          <div v-if="(selected.steps || []).length" class="rec-block">
            <div class="rec-label">录制的步骤</div>
            <div class="rec-steps">
              <div v-for="(step, index) in selected.steps" :key="step.no" class="rec-step">
                <span class="rec-step-no">{{ index + 1 }}</span>
                <span class="rec-step-kind">{{ stepKindLabel(step.type) }}</span>
                <span class="rec-step-text">{{ step.text || step.value || '' }}</span>
              </div>
            </div>
          </div>

          <div class="rec-block">
            <div class="rec-label">
              <span>文件内容{{ selected.truncated ? '（已截断）' : '' }}</span>
              <button v-if="selected.file_exists" type="button" class="form-label-act" @click="copyContent">复制</button>
            </div>
            <pre :class="['rec-code', { 'is-empty': !selected.file_exists }]">{{ selected.file_exists ? selected.content : '文件当前不存在（生成后可能已被删除或撤回）' }}</pre>
          </div>

          <div v-if="selected.reply" class="rec-block">
            <div class="rec-label">生成 Agent 的说明</div>
            <div class="rec-reply">{{ selected.reply }}</div>
          </div>

          <!-- 平台自己写/复用的共享库：任务书里没有，但目录里有，必须列出来 -->
          <div v-if="selected.platform_files && selected.platform_files.length" class="rec-block">
            <div class="rec-label">平台另外写入的辅助文件（所有用例共用）</div>
            <div class="rec-reply">
              <div v-for="item in selected.platform_files" :key="item.path" class="rec-platform-row">
                <code>{{ item.path }}</code>
                <span class="rec-platform-state">{{ platformStateName(item.state) }}</span>
                <span v-if="item.note" class="rec-platform-note">{{ item.note }}</span>
              </div>
            </div>
            <div class="rec-hint">内容没变就直接复用，不会重复写；模板更新过时才会覆盖</div>
          </div>
          </template>
        </div>

        <!-- 提交盒：只有未提交时出现，永远是页面里唯一的蓝色主行动 -->
        <div v-if="selected.kind !== 'draft' && selected.status === 'generated'" class="rec-commit">
          <div class="rec-commit-label">提交说明</div>
          <div class="rec-commit-row">
            <el-input v-model="commitMessage" class="form-input" maxlength="500" placeholder="提交说明（可选）" />
            <el-button type="primary" :loading="committing" :disabled="selected.changed_since_generation" @click="commitSelected">
              提交到 Git
            </el-button>
          </div>
        </div>
      </div>

      <div v-else class="rec-detail-empty">从左侧选择一条记录</div>
    </div>

    <!-- 导入预览：先看清「这是哪一份、要往哪个工作区放」，再确认。
         动作会写进工作区的 .autocase/actions.json，这一步是导入唯一有副作用的地方，
         所以放在预览里明说，而不是导入完再提示。 -->
    <el-dialog v-model="importDialog.visible" title="导入录制存档" width="560px"
               :close-on-click-modal="false" :z-index="2600">
      <div v-if="importDialog.info" class="imp-body">
        <div class="imp-row">
          <span class="imp-key">名称</span>
          <span class="imp-val">
            {{ importDialog.info.title || '未命名录制' }}
            <span v-if="importDialog.renamed" class="imp-tag">
              已存在同名，将保存为「{{ importDialog.saved_as }}」
            </span>
          </span>
        </div>
        <div class="imp-row">
          <span class="imp-key">内容</span>
          <span class="imp-val">
            {{ importDialog.info.step_count }} 步
            <template v-if="importDialog.info.group_count">· {{ importDialog.info.group_count }} 段</template>
            <template v-if="importDialog.info.has_teardown"> · 带后置</template>
            <template v-if="importDialog.info.local_action_count">
              · {{ importDialog.info.local_action_count }} 个内置动作
            </template>
          </span>
        </div>
        <div class="imp-row">
          <span class="imp-key">框架</span>
          <span class="imp-val">{{ frameworkName(importDialog.info.framework) || '—' }} · 模型 {{ importDialog.info.model || '未指定' }}</span>
        </div>
        <div class="imp-row">
          <span class="imp-key">起始地址</span>
          <span class="imp-val mono">{{ importDialog.info.base_url }}</span>
        </div>
        <div class="imp-row">
          <span class="imp-key">目标文件</span>
          <span class="imp-val mono">{{ importDialog.info.target_path || '未指定（生成时再定）' }}</span>
        </div>
        <div class="imp-row">
          <span class="imp-key">动作</span>
          <span class="imp-val">
            <template v-if="importDialog.info.library_action_count">
              需要写进工作区动作库 {{ importDialog.info.library_action_count }} 个：
              {{ importDialog.info.action_names.join('、') }}
            </template>
            <template v-else>没有需要写进动作库的动作</template>
          </span>
        </div>
        <div class="imp-row">
          <span class="imp-key">工作区</span>
          <span class="imp-val imp-pick">
            <input class="imp-path" :value="importDialog.workspace" readonly
                   placeholder="选择公司电脑上的工作区（动作会并进它的动作库）" />
            <el-button size="small" @click="openImportPicker">选择…</el-button>
          </span>
        </div>
        <div v-for="warn in importDialog.info.warnings" :key="warn" class="imp-warn">{{ warn }}</div>
      </div>
      <template #footer>
        <el-button @click="importDialog.visible = false">取消</el-button>
        <el-button type="primary" :loading="importing" :disabled="!importDialog.workspace" @click="confirmImport">
          导入到这条工作区
        </el-button>
      </template>
    </el-dialog>

    <PathPickerDialog v-model="importPicker.visible" mode="dir"
                      :workspace="importDialog.workspace"
                      :start-path="importPicker.start"
                      :z-index="2700"
                      @select="onImportWorkspaceSelected" />
  </div>
</template>

<script setup>
import { computed, onActivated, onMounted, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { ElMessage, ElMessageBox } from 'element-plus'
import { ArrowDown, Download, Refresh, Upload } from '@element-plus/icons-vue'
import api from '../api'
import PathPickerDialog from '../components/PathPickerDialog.vue'
import { useTheme } from '../composables/useTheme'

// 续录会另起一个浏览器窗口，主题得跟着当前这个窗口走，否则面板会变回浅色。
const { theme: appTheme, palette: appPalette } = useTheme()

const FRAMEWORKS = [
  { value: 'robot-selenium', label: 'Robot Framework（SeleniumLibrary）' },
  { value: 'playwright-ts', label: 'Playwright TypeScript' }
]
const STEP_LABELS = {
  goto: '打开页面', click: '点击', fill: '输入', select: '选择', new_page: '新标签页',
  assert: '断言', wait: '等待', sleep: '固定等待', press: '按键', reload: '刷新页面',
  slider: '滑块验证', captcha: '验证码', pick: '拾取元素'
}

// 两类记录分开存：切 Tab 不用重新请求，计数也各算各的。
const draftRows = ref([])
const genRows = ref([])
const loading = ref(false)
const selected = ref(null)
const commitMessage = ref('')
const committing = ref(false)
const reverting = ref(false)
const resuming = ref(false)
const exportingPackage = ref(false)
// 只载入步骤（不开浏览器）：按钮转圈用，和「继续录制」分开，两边可以独立点。
const loadingDraft = ref(false)
const deletingDraft = ref(false)
const renamingDraft = ref(false)

// ---- 导入 / 导出 ----
// 场景：家里录、公司只跑生成。文件本身不带工作区（那是本机路径），所以导入时必须
// 选一次目标工作区，动作定义要并进它的 .autocase/actions.json。
const importInput = ref(null)
const importing = ref(false)
const importDialog = ref({
  visible: false, info: null, saved_as: '', renamed: false, workspace: '', text: ''
})
const importPicker = ref({ visible: false, start: '' })
const IMPORT_WORKSPACE_KEY = 'ac-records-import-workspace'

const draftSelected = computed(() => (
  selected.value && selected.value.kind === 'draft' ? selected.value : null
))
// 从录制页带 ?id= 跳过来时优先选中那一条
const route = useRoute()
const router = useRouter()
const wantedId = ref(typeof route.query.id === 'string' ? `generation:${route.query.id}` : '')

// 停留的 Tab 记在 localStorage：常来「录制记录」的人不必每次都点一下。
// 地址上的 ?tab= 优先级更高，方便从别处直接落到某一类。
const TAB_KEY = 'ac-records-tab'
const savedTab = (() => {
  const fromQuery = typeof route.query.tab === 'string' ? route.query.tab : ''
  if (fromQuery === 'drafts' || fromQuery === 'generations') return fromQuery
  try {
    const stored = localStorage.getItem(TAB_KEY)
    if (stored === 'drafts' || stored === 'generations') return stored
  } catch {
    // 隐私模式禁读：按默认走
  }
  return ''
})()
// 用户显式选过（或地址里带过）就不再自动跳：否则空 Tab 会被反复弹走。
const tabTouched = ref(!!savedTab || !!wantedId.value)
const activeTab = ref(wantedId.value ? 'generations' : (savedTab || 'drafts'))
const visibleRows = computed(() => (activeTab.value === 'drafts' ? draftRows.value : genRows.value))

// 未提交只算生成记录：录制存档还没有文件，谈不上提交。
const pendingCount = computed(() => genRows.value.filter(item => item.status === 'generated').length)
const byUpdated = (a, b) => String(b.updated_at || b.created_at || '')
  .localeCompare(String(a.updated_at || a.created_at || ''))

onMounted(load)
// 这一页在 keep-alive 里：从录制页存档后返回，手里还是离开时那份列表和详情。
// 首次激活紧跟 onMounted（那时已经拉过），跳过；之后的每次激活都重新同步。
let activatedOnce = false
onActivated(() => {
  if (!activatedOnce) {
    activatedOnce = true
    return
  }
  load(true)
})

// 录制页生成完点「查看生成记录」时，页面已经在 keep-alive 里，组件不会重建；
// 只靠初始化时读一次 query 会停在上一份详情上。这里跟着 id 再落一次。
watch(() => route.query.id, (id) => {
  if (typeof id !== 'string' || !id) return
  wantedId.value = `generation:${id}`
  activeTab.value = 'generations'
  tabTouched.value = true
  load(true)
})

function switchTab(tab) {
  if (tab !== 'drafts' && tab !== 'generations') return
  activeTab.value = tab
  tabTouched.value = true
  try {
    localStorage.setItem(TAB_KEY, tab)
  } catch {
    // 存不了只影响下次默认落点，不影响这次切换
  }
  const rows = visibleRows.value
  // 另一类里没有当前这条：换 Tab 就跟着换详情，别让右边继续显示上一类的东西。
  if (selected.value && rows.some(item => item.key === selected.value.key)) return
  selected.value = null
  if (rows.length) openRecord(rows[0])
}

async function load(force = false) {
  loading.value = true
  try {
    const [gens, draftRes] = await Promise.all([
      api.listRecordingGenerations(),
      api.listRecordingDrafts()
    ])
    genRows.value = (gens.data.generations || [])
      .map(row => ({ ...row, kind: 'generation', key: `generation:${row.id}` }))
      .sort(byUpdated)
    draftRows.value = (draftRes.data.drafts || [])
      .map(row => ({ ...row, kind: 'draft', key: `draft:${row.id}` }))
      .sort(byUpdated)
    // 第一次进来、也没指定 Tab：一条录制都没有就直接落到生成记录，
    // 否则用户看到的是一个空列表加一句「还没有录制记录」。
    if (!tabTouched.value && activeTab.value === 'drafts' && !draftRows.value.length) {
      activeTab.value = 'generations'
    }
    // 优先留住你正在看的那条：列表会重排，key 不会。只有它被删掉了才退回第一条，
    // 空列表才给空态——避免右半屏永远是「选择一条记录」。
    const rows = visibleRows.value
    const kept = selected.value && rows.find(item => item.key === selected.value.key)
    const target = kept || rows.find(item => item.key === wantedId.value) || rows[0]
    if (!target) {
      selected.value = null
      return
    }
    // force：同一条也要重新取详情。只比 key 的话，覆盖保存过的存档永远显示旧步骤
    // （曾经就是「左边 5 步、右边 7 步」）。
    if (force || !selected.value || selected.value.key !== target.key) await openRecord(target)
  } catch (error) {
    ElMessage.error(errorText(error))
  } finally {
    loading.value = false
  }
}

async function reload() {
  // 列表和详情一起重取，否则刷新只更新左半边。
  await load(true)
}

// ---------------- 导入 ----------------

function pickImportFile() {
  importInput.value?.click()
}

async function onImportFile(event) {
  const file = event.target.files && event.target.files[0]
  // 先清掉选择：同一个文件选第二次也要能触发 change，否则用户会以为按钮坏了。
  event.target.value = ''
  if (!file) return
  if (file.size > 8 * 1024 * 1024) {
    ElMessage.error('这个文件太大，不像是录制存档（正常一份几十 KB）')
    return
  }
  importing.value = true
  try {
    const text = await file.text()
    const { data } = await api.previewRecordingDraftImport(text)
    importDialog.value = {
      visible: true,
      info: data.draft,
      saved_as: data.saved_as,
      renamed: data.renamed,
      // 上一台机器的工作区在这里不一定存在；沿用上次导入选的那个，多半就是这台机器。
      workspace: rememberedWorkspace(),
      text
    }
  } catch (error) {
    ElMessage.error(errorText(error))
  } finally {
    importing.value = false
  }
}

function rememberedWorkspace() {
  try {
    return localStorage.getItem(IMPORT_WORKSPACE_KEY) || ''
  } catch {
    return ''
  }
}

function openImportPicker() {
  // 从已选工作区的上级开始浏览，方便挑同级目录。
  importPicker.value = { visible: true, start: importDialog.value.workspace }
}

function onImportWorkspaceSelected({ path }) {
  importDialog.value.workspace = path
}

async function confirmImport() {
  if (!importDialog.value.text || !importDialog.value.workspace || importing.value) return
  importing.value = true
  try {
    const { data } = await api.importRecordingDraft(
      importDialog.value.text, importDialog.value.workspace)
    try {
      localStorage.setItem(IMPORT_WORKSPACE_KEY, importDialog.value.workspace)
    } catch {
      // 记不住只影响下次要重选，不影响这次导入
    }
    importDialog.value = { ...importDialog.value, visible: false, text: '' }
    // 切到录制记录、并直接选中刚导入的那条：导入完最想看的就是它。
    activeTab.value = 'drafts'
    tabTouched.value = true
    wantedId.value = `draft:${data.draft.id}`
    await load(true)

    const report = data.actions || {}
    const bits = []
    if ((report.added || []).length) bits.push(`动作库新增 ${report.added.length} 个`)
    if ((report.replaced || []).length) bits.push(`覆盖同名动作 ${report.replaced.length} 个`)
    ElMessage.success(`已导入「${data.draft.title}」${bits.length ? '，' + bits.join('、') : ''}`)
  } catch (error) {
    ElMessage.error(errorText(error))
  } finally {
    importing.value = false
  }
}

// ---------------- 导出 ----------------

async function onExportCommand(command) {
  if (command === 'one') await exportDraft(draftSelected.value)
  else if (command === 'all') await exportAllDrafts()
}

async function exportDraft(draft) {
  if (!draft || draft.kind !== 'draft') return
  try {
    const { data } = await api.exportRecordingDraft(draft.id)
    saveBlob(data, `${safeFileName(draft.title || '录制存档')}.acdraft.json`)
  } catch (error) {
    ElMessage.error(errorText(error))
  }
}

async function exportAllDrafts() {
  const ids = draftRows.value.map(row => row.id)
  if (!ids.length) return
  try {
    const { data } = await api.exportRecordingDrafts(ids)
    saveBlob(data, `AutoCase-录制存档-${dateStamp()}.zip`)
  } catch (error) {
    ElMessage.error(errorText(error))
  }
}

function saveBlob(blob, name) {
  const url = URL.createObjectURL(blob)
  const anchor = document.createElement('a')
  anchor.href = url
  anchor.download = name
  document.body.appendChild(anchor)
  anchor.click()
  anchor.remove()
  // 立刻 revoke 会让某些浏览器下到一半就断，推迟一拍。
  setTimeout(() => URL.revokeObjectURL(url), 1000)
}

function safeFileName(title) {
  return String(title || '').replace(/[\\/:*?"<>|\r\n\t]+/g, '_').slice(0, 60) || '录制存档'
}

function dateStamp() {
  const now = new Date()
  const pad = value => String(value).padStart(2, '0')
  return `${now.getFullYear()}${pad(now.getMonth() + 1)}${pad(now.getDate())}`
}

async function openRecord(item) {
  try {
    if (item.kind === 'draft') {
      const { data } = await api.getRecordingDraft(item.id)
      selected.value = { ...data, kind: 'draft', key: `draft:${data.id}` }
      return
    }
    const { data } = await api.getRecordingGeneration(item.id)
    // 后台刷新同一条记录时别覆盖用户已经改过的提交说明。
    const same = selected.value && selected.value.key === `generation:${data.id}`
    selected.value = { ...data, kind: 'generation', key: `generation:${data.id}` }
    if (!same) commitMessage.value = `录制生成：${data.title || data.target_path}`
  } catch (error) {
    ElMessage.error(errorText(error))
  }
}

// 只载入步骤：不开浏览器、不进录制，直接把这批步骤装进会话，跳到录制页点「生成任务书」。
// 和「继续录制」的区别就是「不碰浏览器」，所以也不需要确认弹窗——没有副作用。
async function loadDraft() {
  const draft = selected.value
  if (!draft || draft.kind !== 'draft' || loadingDraft.value) return
  loadingDraft.value = true
  try {
    await api.loadRecordingDraft(draft.id)
    // 带上 draft id：录制页据此把工作区 / 框架 / 目标文件 / 模型一起预填，
    // 否则步骤是新的、配置还是上次留下的，生成出来会落到别的仓库。
    router.push({ path: '/recording', query: { draft: draft.id } })
  } catch (error) {
    if (error && error.response && error.response.status === 409) {
      ElMessage.warning('已有正在进行的录制，请先停止再载入')
    } else {
      ElMessage.error(errorText(error))
    }
  } finally {
    loadingDraft.value = false
  }
}

// 继续录制：按存档重开一次录制，浏览器从起始地址打开、步骤原样恢复。
// 存档不带登录态，这里要提前说清楚，否则用户会以为打开就是登录后的页面。
async function resumeDraft() {
  const draft = selected.value
  try {
    await ElMessageBox.confirm(
      `将从 ${draft.base_url} 重新打开浏览器，并恢复 ${draft.step_count} 个步骤。\n存档不保存登录态，需要在浏览器里重新登录一次。`,
      '继续录制',
      { confirmButtonText: '继续录制', cancelButtonText: '取消', type: 'info' }
    )
  } catch {
    return
  }
  resuming.value = true
  try {
    await api.resumeRecordingDraft(draft.id, { theme: appTheme.value, palette: appPalette.value })
    ElMessage.success('已打开录制浏览器，步骤已恢复')
    router.push('/recording')
  } catch (error) {
    if (error && error.response && error.response.status === 409) {
      ElMessage.warning('已有正在进行的录制，请先停止再继续')
    } else {
      ElMessage.error(errorText(error))
    }
  } finally {
    resuming.value = false
  }
}

// 重命名只改名字：步骤、定位、框架都不动，所以走 PATCH 而不是重新存一份。
// 名字也是生成时的用例名称——保存弹窗和这里是同一个字段，改哪边都算数。
async function renameDraft() {
  const draft = selected.value
  if (!draft || draft.kind !== 'draft') return
  let name
  try {
    const { value } = await ElMessageBox.prompt(
      '给这份录制起个名字；生成脚本时也用它作用例名称。',
      '重命名录制',
      {
        inputValue: draft.title || '',
        inputPlaceholder: '例如：终端资产导入导出',
        inputValidator: v => (String(v || '').trim() ? true : '名字不能为空'),
        confirmButtonText: '保存',
        cancelButtonText: '取消'
      }
    )
    name = String(value || '').trim()
  } catch {
    return
  }
  renamingDraft.value = true
  try {
    const { data } = await api.renameRecordingDraft(draft.id, name)
    // PATCH 只回存档元信息，不带 steps：合并而不是整体替换，否则右半屏的步骤清单会空掉。
    selected.value = { ...selected.value, ...data.draft, kind: 'draft', key: `draft:${data.draft.id}` }
    const row = draftRows.value.find(item => item.id === data.draft.id)
    if (row) row.title = data.draft.title
    ElMessage.success('已重命名')
  } catch (error) {
    ElMessage.error(errorText(error))
  } finally {
    renamingDraft.value = false
  }
}

async function deleteDraft() {
  try {
    await ElMessageBox.confirm(
      '删除后这份存档就没了，已保存的步骤不能恢复。确定吗？',
      '删除录制存档',
      { confirmButtonText: '删除', cancelButtonText: '取消', type: 'warning' }
    )
  } catch {
    return
  }
  deletingDraft.value = true
  try {
    await api.deleteRecordingDraft(selected.value.id)
    ElMessage.success('已删除')
    selected.value = null
    wantedId.value = ''
    await load()
  } catch (error) {
    ElMessage.error(errorText(error))
  } finally {
    deletingDraft.value = false
  }
}

// 去执行：和录制页生成完的「去执行」完全同一条路——只跳执行页，带上工作区和文件，
// 执行页负责定位、勾选这个文件，再由人点「执行所选用例」。
// 不在这里直接调用执行接口：RF 用不了录制侧的登录态，脚本开头有没有登录要先看一眼。
function runSelected() {
  const record = selected.value
  if (!record || record.kind !== 'generation' || !record.workspace || !record.target_path) return
  router.push({
    path: '/recording/runs',
    query: { workspace: record.workspace, file: record.target_path, from: 'generate' }
  })
}

async function copyContent() {
  try {
    await navigator.clipboard.writeText(selected.value.content || '')
    ElMessage.success('已复制文件内容')
  } catch {
    ElMessage.error('复制失败，请手动选择文本')
  }
}

async function commitSelected() {
  committing.value = true
  try {
    await api.commitRecordingGeneration(selected.value.id, commitMessage.value)
    ElMessage.success('已提交')
    await openRecord({ kind: 'generation', id: selected.value.id })
    await load()
  } catch (error) {
    ElMessage.error(errorText(error))
  } finally {
    committing.value = false
  }
}

// 导出生成包：脚本本体 + 定位资源 + 平台辅助库，按工作区相对路径打包，解压即可覆盖。
async function exportSelectedPackage() {
  const record = selected.value
  if (!record || record.kind !== 'generation' || exportingPackage.value) return
  exportingPackage.value = true
  try {
    const { data } = await api.exportRecordingGenerationPackage(record.id)
    saveBlob(data, `AutoCase-生成包-${safeFileName(record.title || baseName(record.target_path))}-${dateStamp()}.zip`)
    ElMessage.success('生成包已导出：解压覆盖到目标工作区根目录即可')
  } catch (error) {
    ElMessage.error(errorText(error))
  } finally {
    exportingPackage.value = false
  }
}

async function revertSelected() {
  const committed = selected.value.status === 'committed'
  try {
    await ElMessageBox.confirm(
      committed ? '将生成一个回滚提交，撤销这次录制生成的文件（含脚本本体和本次写入的平台辅助文件）。确定吗？' : '将删除新写入的文件，或恢复生成前的原内容（含脚本本体和本次写入的平台辅助文件）。确定吗？',
      committed ? '回滚提交' : '撤销写入',
      { confirmButtonText: '确定', cancelButtonText: '取消', type: 'warning' }
    )
  } catch {
    return
  }
  reverting.value = true
  try {
    const { data } = await api.revertRecordingGeneration(selected.value.id)
    const skipped = (data && data.platform_revert && data.platform_revert.skipped) || []
    if (skipped.length) {
      const names = skipped.slice(0, 3).join('、') + (skipped.length > 3 ? ` 等 ${skipped.length} 个` : '')
      ElMessage.warning(`脚本已撤销；平台文件生成后被改动过，未回滚：${names}`)
    } else {
      ElMessage.success('已撤销')
    }
    await openRecord({ kind: 'generation', id: selected.value.id })
    await load()
  } catch (error) {
    ElMessage.error(errorText(error))
  } finally {
    reverting.value = false
  }
}

function frameworkName(value) {
  return (FRAMEWORKS.find(f => f.value === value) || {}).label || (value || '—')
}

// 平台辅助文件的三种状态：新建、覆盖旧版本、内容一致直接复用。
function platformStateName(state) {
  return ({ created: '新建', updated: '已更新', reused: '已存在·复用' })[state] || state || ''
}

function stepKindLabel(type) { return STEP_LABELS[type] || type }

function recordStatusLabel(status) {
  return ({ generated: '未提交', committed: '已提交', reverted: '已撤销' })[status] || status
}

// 状态只借三档颜色：待处理黄、完成绿、撤销灰。没有新的语义色
function recordStatusTone(status) {
  return ({ generated: 'is-warn', committed: 'is-ok', reverted: 'is-mute' })[status] || ''
}

// 同目录下文件名才是区分点，所以列表只显示文件名，目录退成第二行的小字
function baseName(path) {
  const text = String(path || '')
  const cut = text.lastIndexOf('/')
  return cut >= 0 ? text.slice(cut + 1) : text
}

function dirName(path) {
  const text = String(path || '')
  const cut = text.lastIndexOf('/')
  return cut >= 0 ? `${text.slice(0, cut)}/` : '仓库根目录'
}

// 存档没有目标文件，第二行写「几步 · 哪个站点」，比一串完整 URL 好认
function shortUrl(value) {
  try {
    return new URL(value).host || String(value || '')
  } catch {
    return String(value || '')
  }
}

function formatDate(value) {
  if (!value) return '—'
  const d = new Date(value)
  const pad = n => String(n).padStart(2, '0')
  return `${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}`
}

function errorText(error) {
  if (error && error.response && error.response.data && error.response.data.error) return error.response.data.error
  return (error && error.message) || '操作失败'
}
</script>

<style scoped>
/* 一屏两栏：左记录（320）右详情。高度锁在视口内，列表和预览各自滚，
   提交盒固定在右下角 —— 文件很长时也不用滚到底才能提交。 */
.rec-page { height: calc(100dvh - 132px); }

/* ---------- 两类记录的分栏 ----------
   录制记录和生成记录不是一回事：前者是还没落文件的原始步骤，后者是已经写进仓库的结果。
   用一条下划线 Tab 分开，页面骨架（左列表 + 右详情）保持不动。 */
.rec-tabs {
  flex: none;
  display: flex;
  gap: 20px;
  margin: -4px 0 12px;
  border-bottom: 1px solid var(--line-soft);
}
.rec-tab {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  padding: 0 2px 8px;
  border: 0;
  border-bottom: 2px solid transparent;
  margin-bottom: -1px;
  background: none;
  font: inherit;
  font-size: 13px;
  color: var(--muted);
  cursor: pointer;
  transition: color .14s ease, border-color .14s ease;
}
.rec-tab:hover { color: var(--ink-2); }
.rec-tab.is-on { color: var(--accent); border-bottom-color: var(--accent); font-weight: 500; }
.rec-tab-count { font-family: var(--mono); font-size: 11px; color: var(--faint); }
.rec-tab.is-on .rec-tab-count { color: inherit; opacity: .72; }

.rec-shell {
  flex: 1;
  min-height: 0;
  display: grid;
  grid-template-columns: 320px minmax(0, 1fr);
  background: var(--bg-card);
  border: 1px solid var(--line-soft);
  border-radius: var(--radius-card);
  box-shadow: var(--shadow-card);
  overflow: hidden;
}

/* ---------- 左：记录列表 ---------- */
.rec-list {
  display: flex;
  flex-direction: column;
  min-height: 0;
  border-right: 1px solid var(--line-soft);
}

.rec-list-head {
  flex: none;
  display: flex;
  align-items: baseline;
  gap: 6px;
  height: 38px;
  padding: 0 14px;
  border-bottom: 1px solid var(--line-soft);
  font-size: 11.5px;
  color: var(--muted);
}
.rec-list-count {
  font-family: var(--mono);
  font-size: 11px;
  color: var(--faint);
}

.rec-list-scroll {
  flex: 1;
  min-height: 0;
  overflow-y: auto;
  overscroll-behavior: contain;
  padding: 6px 6px 8px;
}
.rec-list-scroll::-webkit-scrollbar { width: 8px; }
.rec-list-scroll::-webkit-scrollbar-thumb { background: var(--scroll-thumb); border-radius: 4px; }

.rec-item {
  display: flex;
  flex-direction: column;
  gap: 3px;
  width: 100%;
  padding: 8px 9px 7px 8px;
  border: 0;
  border-left: 2px solid transparent;
  border-radius: 0 8px 8px 0;
  background: transparent;
  text-align: left;
  cursor: pointer;
  transition: background .14s ease, border-color .14s ease;
}
.rec-item:hover { background: var(--bg-hover); }
.rec-item.is-active { background: var(--accent-soft); border-left-color: var(--accent); }

/* 第一行：圆点 + 名称 + 就地操作；第二行：步骤/站点 + 时间。
   以前是「名称 | 状态片」和「路径 | 时间」两个两列网格，右边形成两条错位的右对齐边。 */
.rec-head {
  display: flex;
  align-items: center;
  gap: 6px;
  min-width: 0;
}
.rec-sub {
  display: flex;
  align-items: baseline;
  justify-content: space-between;
  gap: 10px;
  min-width: 0;
}

/* 状态点：只有 6px，不占横向空间；语义色沿用原来 chip 的三档 */
.rec-dot {
  flex: none;
  width: 5px;
  height: 5px;
  border-radius: 50%;
  background: var(--faint);
}
.rec-dot.is-warn { background: var(--warn); }
.rec-dot.is-ok { background: var(--ok); }
.rec-dot.is-mute { background: var(--faint); }
.rec-dot.is-blank { background: transparent; }

/* 选中行右侧的两个小图标：平时透明，悬停或选中时才露出来 */
.rec-row-act {
  flex: none;
  display: flex;
  align-items: center;
  gap: 1px;
  margin-left: auto;
  opacity: 0;
  transition: opacity .12s ease;
}
.rec-item:hover .rec-row-act,
.rec-item.is-active .rec-row-act { opacity: 1; }
.rec-mini {
  width: 20px;
  height: 20px;
  border-radius: 5px;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  color: var(--faint);
  cursor: pointer;
  transition: background .12s ease, color .12s ease;
}
.rec-mini:hover { background: var(--bg-active); color: var(--ink-2); }
.rec-mini.is-danger:hover { background: var(--danger-soft); color: var(--danger); }
.rec-mini:focus-visible { outline: 2px solid var(--focus-ring); outline-offset: 1px; }

.rec-name {
  min-width: 0;
  flex: 1;
  /* 记录名是给人读的（中文标题、中文文件名），不是机器文本，走正文栈。
     之前套等宽是为了让数字对齐，代价是中文掉进宋体，中英混排一笔一个字重。 */
  font-family: var(--sans);
  font-size: 12.5px;
  color: var(--ink-2);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.rec-item.is-active .rec-name { color: var(--ink); font-weight: 500; }
.rec-path {
  min-width: 0;
  flex: 1;
  font-size: 11px;
  color: var(--faint);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.rec-time {
  flex: none;
  font-size: 11px;
  color: var(--faint);
  font-variant-numeric: tabular-nums;
  white-space: nowrap;
}

.rec-empty {
  padding: 30px 12px;
  text-align: center;
  font-size: 12px;
  color: var(--faint);
}

/* ---------- 右：详情 ---------- */
.rec-detail {
  display: flex;
  flex-direction: column;
  min-height: 0;
  padding: 14px 18px 12px 20px;
}

.rec-detail-head {
  flex: none;
  display: flex;
  flex-direction: column;
  gap: 6px;
}
/* 标题与动作同一行：min-height 对齐 32 高的按钮，两边垂直居中共用一条中线 */
.rec-detail-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 16px;
  min-height: 32px;
}
.rec-detail-main { min-width: 0; }
.rec-title {
  min-width: 0;
  font-size: 15px;
  font-weight: 600;
  letter-spacing: -.01em;
  color: var(--ink);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.rec-path.is-full {
  margin-top: 0;
  font-family: var(--mono);
  font-size: 11.5px;
  color: var(--faint);
}
.rec-detail-actions {
  flex: none;
  display: flex;
  align-items: center;
  gap: 8px;
}
/* Element 自带 .el-button + .el-button 的 12px 左距，和 flex 的 gap 会叠成 20px，
   这一排靠 gap 控制节奏，把它清零。 */
.rec-detail-actions .el-button { margin-left: 0; }
.rec-detail-actions .chip { margin-right: 2px; }
/* 播放三角按当前字色走：实心蓝底上是白的，换成描边形态也不用改 */
.rec-run-icon { display: block; flex: none; }
.rec-detail-actions .list-act:disabled { color: var(--faint); cursor: default; }

.rec-meta {
  flex: none;
  display: flex;
  align-items: center;
  gap: 6px;
  margin-top: 6px;
  font-size: 11.5px;
  color: var(--muted);
  overflow: hidden;
  white-space: nowrap;
}
.rec-sep { color: var(--line-ctl); }

.rec-scroll {
  flex: 1;
  min-height: 0;
  margin-top: 12px;
  overflow-y: auto;
  overscroll-behavior: contain;
  padding-right: 6px;
}
.rec-scroll::-webkit-scrollbar { width: 8px; }
.rec-scroll::-webkit-scrollbar-thumb { background: var(--scroll-thumb); border-radius: 4px; }

/* 提示条：一块淡底 + 一条细边，不用 el-alert 那个带图标的灰盒子 */
.rec-note {
  margin-bottom: 12px;
  padding: 8px 11px;
  border-radius: 8px;
  font-size: 12px;
  line-height: 1.55;
}
.rec-note.is-warn { background: var(--warn-soft); border: 1px solid var(--warn-line); color: var(--warn); }
.rec-note.is-ok { background: var(--ok-soft); border: 1px solid var(--ok-line); color: var(--ok); }

.rec-block { margin-bottom: 14px; }
.rec-label {
  display: flex;
  align-items: baseline;
  justify-content: space-between;
  gap: 8px;
  margin-bottom: 6px;
  font-size: 11.5px;
  color: var(--muted);
}

.rec-steps { border-top: 1px solid var(--line-faint); }
.rec-step {
  display: flex;
  align-items: baseline;
  gap: 10px;
  padding: 5px 0;
  border-bottom: 1px solid var(--line-faint);
  font-size: 12.5px;
  color: var(--ink-2);
}
.rec-step-no {
  flex: none;
  width: 14px;
  text-align: right;
  font-family: var(--mono);
  font-size: 11px;
  color: var(--faint);
}
.rec-step-kind {
  flex: none;
  width: 56px;
  font-size: 11.5px;
  color: var(--muted);
}
.rec-step-text { min-width: 0; word-break: break-word; }

.rec-code {
  margin: 0;
  max-height: 420px;
  overflow: auto;
  padding: 12px 14px;
  border-radius: 10px;
  background: var(--bg-code);
  color: var(--bg-code-ink);
  font-family: var(--mono);
  font-size: 11.5px;
  line-height: 1.65;
  white-space: pre;
}
.rec-code.is-empty {
  background: var(--bg-hover);
  border: 1px solid var(--line-faint);
  color: var(--faint);
  white-space: pre-wrap;
}

.rec-reply {
  padding: 9px 11px;
  border-radius: 8px;
  background: var(--bg-sunken);
  font-size: 12.5px;
  line-height: 1.65;
  color: var(--ink-2);
  white-space: pre-wrap;
}

/* 平台辅助文件：路径一行一条，状态贴在右边，不让长路径把布局撑开 */
.rec-platform-row {
  display: flex;
  align-items: baseline;
  gap: 8px;
  font-family: var(--mono);
  font-size: 11.5px;
  line-height: 1.8;
}
.rec-platform-row code {
  flex: 1;
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.rec-platform-state { flex: none; color: var(--muted); font-family: var(--mono); }
/* 补充说明（目前是「滑块模型 xxx」）：不能 flex:1，否则会把 path 挤成一截省略号 */
.rec-platform-note { flex: none; color: var(--faint); font-family: var(--sans); }
.rec-hint { margin-top: 6px; color: var(--faint); font-size: 11.5px; line-height: 1.5; }

/* 提交盒：钉在底栏，和上方内容用一条细线分开 */
.rec-commit {
  flex: none;
  margin-top: 10px;
  padding-top: 10px;
  border-top: 1px solid var(--line-soft);
}
.rec-commit-label {
  margin-bottom: 1px;
  font-size: 11.5px;
  color: var(--muted);
}
.rec-commit-row {
  display: flex;
  align-items: center;
  gap: 12px;
}
.rec-commit-row :deep(.form-input) { flex: 1; }
.rec-commit-row :deep(.el-input__wrapper) { border-bottom-color: var(--line-field); }

.rec-detail-empty {
  display: flex;
  align-items: center;
  justify-content: center;
  font-size: 12.5px;
  color: var(--faint);
}

/* 窄屏：上下排列，列表限高，详情自己滚 */
@media (max-width: 1080px) {
  .rec-page { height: auto; }
  .rec-shell { grid-template-columns: minmax(0, 1fr); }
  .rec-list {
    border-right: 0;
    border-bottom: 1px solid var(--line-soft);
    max-height: 240px;
  }
  .rec-detail { padding: 14px 16px 12px; }
  .rec-scroll { overflow: visible; }
}

/* ---- 导入预览 ---- */
/* 一列「字段名 + 值」，字段名定宽：值换来换去（名字、路径、动作清单）时左边缘不晃。 */
.imp-body { display: flex; flex-direction: column; gap: 8px; }
.imp-row { display: flex; gap: 12px; align-items: baseline; font-size: 12.5px; }
.imp-key {
  flex: none;
  width: 62px;
  color: var(--muted);
}
.imp-val { flex: 1; min-width: 0; color: var(--ink); word-break: break-all; }
.imp-val.mono { font-family: var(--mono); font-size: 12px; }
.imp-tag {
  margin-left: 6px;
  padding: 0 6px;
  border-radius: 4px;
  background: var(--accent-soft);
  color: var(--accent);
  font-size: 11px;
  line-height: 18px;
  white-space: nowrap;
}
.imp-pick { display: flex; gap: 8px; align-items: center; }
.imp-path {
  flex: 1;
  min-width: 0;
  height: 28px;
  padding: 0 8px;
  border: 1px solid var(--line);
  border-radius: 6px;
  background: var(--bg-sunken);
  color: var(--ink);
  font-family: var(--mono);
  font-size: 11.5px;
}
/* 警告不弹窗：它不阻断导入，只是「有几个动作在对面找不到」，和预览一起看清楚更合适。 */
.imp-warn {
  padding: 6px 8px;
  border-left: 2px solid var(--warn, #d97706);
  background: var(--bg-sunken);
  color: var(--muted);
  font-size: 12px;
  line-height: 1.5;
}
</style>
