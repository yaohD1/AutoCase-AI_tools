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
        <el-button size="small" :loading="restarting" @click="restart()">重新开始</el-button>
        <el-button size="small" text @click="leave">退出</el-button>
      </div>
    </header>

    <!-- 库导入失败：不判用例失败，但用到它的关键字一跑就报「找不到关键字」。
         只写在 output.xml 的 <errors> 里，先在这里说清楚，省得对着一句莫名其妙的
         「No keyword with name ... found」猜。 -->
    <div v-if="state.warnings && state.warnings.length" class="rd-warn">
      <span class="rd-warn-ico" aria-hidden="true">!</span>
      <div class="rd-warn-body">
        <div class="rd-warn-title">
          {{ state.warnings.length }} 处导入失败，用到它们的关键字会报「找不到关键字」
        </div>
        <ul class="rd-warn-list">
          <li v-for="(item, i) in state.warnings" :key="i" :title="item.text">
            <span v-if="item.file" class="rd-warn-file">{{ item.file }}</span>
            <span class="rd-warn-text">{{ item.text }}</span>
          </li>
        </ul>
      </div>
    </div>

    <!-- 失败横幅：这是整个功能最要紧的一条信息——浏览器还在，可以去现场看。 -->
    <div v-if="state.status === 'failed'" class="rd-fail">
      <span class="rd-fail-dot"></span>
      <div class="rd-fail-body">
        <div class="rd-fail-title">{{ failTitle }}{{ state.browser === 'open' ? ' · 浏览器窗口还开着' : '' }}</div>
        <div class="rd-fail-text">{{ state.error || '这一步执行失败' }}</div>
        <div class="rd-fail-hint">{{ failHint }}</div>
      </div>
      <div class="rd-fail-acts">
        <el-button size="small" type="primary" plain :loading="analyzing || analysisRunning"
                   :title="analysisHint" @click="analyzeFailure">
          <span v-if="!(analyzing || analysisRunning)" class="rd-ai-spark">✦</span>
          {{ analysis && analysis.status === 'done' ? '重新分析' : 'AI 分析' }}
        </el-button>
        <el-button v-if="analysis" size="small" text @click="analysisOpen = !analysisOpen">
          {{ analysisOpen ? '收起' : '展开' }}
        </el-button>
      </div>
    </div>

    <!-- AI 分析结果：只回答「为什么挂、怎么改」，不写脚本（模型看不见 DOM，补丁不可信）。 -->
    <section v-if="state.status === 'failed' && analysis && analysisOpen" class="rd-ai">
      <header class="rd-ai-head">
        <span class="rd-ai-title">AI 分析</span>
        <span v-if="analysis.status === 'running'" class="rd-ai-state">分析中…</span>
        <span v-else-if="analysis.status === 'failed'" class="rd-ai-state bad">失败</span>
        <template v-else>
          <span v-if="analysis.category" class="rd-ai-tag">{{ analysis.category }}</span>
          <span v-if="analysis.confidence" class="rd-ai-tag muted">置信度 {{ confidenceText }}</span>
        </template>
        <span class="rd-ai-meta">
          {{ analysis.model || '（未记录模型）' }}<template v-if="analysis.elapsed"> · {{ analysis.elapsed }}s</template>
        </span>
        <!-- 失败画面：模型看到的就是这一张。放在头行最右，不占高度；点开看原图，
             对不上结论时能立刻发现是「模型看错了图」还是「结论本身错」。 -->
        <a v-if="shotUrl && !shotBroken" class="rd-ai-shot" :href="shotUrl" target="_blank"
           rel="noopener" :title="shotTip">
          <img :src="shotUrl" alt="失败截图" @error="shotBroken = true" />
        </a>
        <span v-if="shotUrl && analysis.vision === false" class="rd-ai-shot-note">模型未看图</span>
      </header>

      <div v-if="analysis.status === 'running'" class="rd-ai-pending">
        把这一行的现场（错误、脚本原文、失败截图）交给模型，通常 20~60 秒。分析不写脚本，只给结论。
      </div>
      <div v-else-if="analysis.status === 'failed'" class="rd-ai-pending bad">
        {{ analysis.error || '分析失败，稍后再试一次' }}
      </div>
      <div v-else class="rd-ai-body">
        <!-- 固定四段，顺序就是排查顺序：报错翻译 → 出错位置 → 原因分析 → 推荐改法。
             「位置」不来自模型：文件、行号、那一行代码由服务端从现场算出，
             模型只负责把报错翻成人话、解释为什么、给方向。 -->
        <p v-if="errorMeaning" class="rd-ai-line">
          <span class="rd-ai-k">报错</span>
          <span class="rd-ai-mean">{{ errorMeaning }}</span>
        </p>
        <div v-if="loc" class="rd-ai-line">
          <span class="rd-ai-k">位置</span>
          <span class="rd-ai-loc">
            <span class="rd-ai-file" :title="loc.file">
              <span v-if="loc.dir" class="rd-ai-dir">{{ loc.dir }}/</span><b class="rd-ai-name">{{ loc.name }}</b>
              <span class="rd-ai-ln">{{ locLine }}</span>
              <span v-if="locCall" class="rd-ai-ln is-muted">{{ locCall }}</span>
            </span>
            <code v-if="loc.text" class="rd-ai-src">{{ loc.text }}</code>
          </span>
        </div>
        <p class="rd-ai-line">
          <span class="rd-ai-k">原因</span>
          <span class="rd-ai-reason">{{ causeText || '（模型没有给出结论）' }}</span>
        </p>

        <div v-if="analysis.fixes && analysis.fixes.length" class="rd-ai-line">
          <span class="rd-ai-k">改法</span>
          <div class="rd-ai-fixes">
            <div v-for="(fix, i) in analysis.fixes" :key="i" class="rd-ai-fix-row">
              <span class="rd-ai-num">{{ FIX_NUM[i] || i + 1 }}</span>
              <span class="rd-ai-fix-text">
                {{ fix.label }}
                <span v-if="fix.advice" class="rd-ai-sep">·</span>{{ fix.advice }}
              </span>
            </div>
          </div>
        </div>

        <button v-if="hasDeep" type="button" class="rd-ai-more" @click="aiDetailOpen = !aiDetailOpen">
          {{ aiDetailOpen ? '收起依据与改法' : deepLabel }}
          <span :class="['rd-ai-caret', { 'is-open': aiDetailOpen }]">›</span>
        </button>

        <div v-if="aiDetailOpen && hasDeep" class="rd-ai-deep">
          <div v-if="analysis.evidence && analysis.evidence.length" class="rd-ai-block">
            <div class="rd-ai-label">依据</div>
            <ul class="rd-ai-list">
              <li v-for="(item, i) in analysis.evidence" :key="i">{{ item }}</li>
            </ul>
          </div>
          <div v-if="codeFixes.length" class="rd-ai-block">
            <div class="rd-ai-label">脚本改法</div>
            <div v-for="(fix, i) in codeFixes" :key="i" class="rd-ai-fix">
              <div v-if="fix.where" class="rd-ai-where">{{ fix.where }}</div>
              <pre v-if="fix.before" class="rd-ai-code bad">- {{ fix.before }}</pre>
              <pre v-if="fix.after" class="rd-ai-code good">+ {{ fix.after }}</pre>
            </div>
          </div>
        </div>
      </div>
    </section>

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
          <div class="rd-code-meta">
            <span v-if="editing" class="rd-code-dirty"
                  title="Ctrl+S 保存并重新开始 · Esc 取消 · Tab 缩进 2 空格｜改的是磁盘上的脚本文件，下次重新生成会覆盖">
              {{ dirty ? '已修改 · 保存会先校验语法再重新开始' : '未修改' }}
            </span>
            <span v-else-if="currentStep" class="rd-code-pos">
              第 {{ currentStep.lineno }} 行 · 第 {{ currentStep.no }} 步
            </span>
            <div class="rd-code-acts">
              <template v-if="editing">
                <button type="button" class="rd-mini primary" :disabled="saving"
                        title="保存并重新开始（Ctrl+S）" @click="saveAndRun">
                  {{ saving ? '校验中…' : '保存并重新开始' }}
                </button>
                <button type="button" class="rd-mini" :disabled="saving" @click="cancelEdit">
                  取消
                </button>
              </template>
              <template v-else>
                <button type="button" class="rd-mini" :disabled="!canEdit" :title="editHint"
                        @click="startEdit()">编辑</button>
                <button v-if="backups.length" type="button" class="rd-mini" :disabled="!canEdit"
                        title="把上一次保存前的版本放回去，然后重新开始" @click="restorePrev">
                  恢复上一版
                </button>
              </template>
            </div>
          </div>
        </div>
        <!-- 校验没通过：toast 三秒就消失，这里常驻一条，把 robot 的原话摊开
             （关键字名、以及它建议的正确写法），能定位到行就把行号一起标出来。 -->
        <div v-if="editing && saveFail" class="rd-save-fail">
          <span class="rd-save-fail-txt">
            <b>语法校验没通过</b>，文件没改动。
            <template v-if="saveFail.line">第 {{ saveFail.line }} 行：</template>{{ saveFail.message }}
          </span>
          <button type="button" class="rd-save-fail-x" title="关闭" @click="saveFail = null">×</button>
        </div>
        <div v-if="editing" class="rd-code-body rd-edit">
          <!-- 行号单独一列，跟着 textarea 一起滚。改代码时最需要的就是「我现在在第几行」，
               而这正是报错里给的那个数字。 -->
          <div ref="editLnEl" class="rd-edit-ln">
            <span v-for="n in editLineCount" :key="n"
                  :class="['rd-ln', { 'is-bad': saveFail && saveFail.line === n }]">{{ n }}</span>
            <!-- 文本域底部有 40px 内距（留出最后一行贴着底边也能点），行号列补同样的高度，
                 否则滚到文件末尾时行号会提前停住，和代码错开。 -->
            <span class="rd-edit-ln-pad"></span>
          </div>
          <textarea ref="editEl" v-model="draft" class="rd-edit-box" spellcheck="false"
                    @scroll="syncEditScroll"
                    @keydown.tab.prevent="insertIndent"
                    @keydown.ctrl.s.prevent="saveAndRun"
                    @keydown.meta.s.prevent="saveAndRun"
                    @keydown.esc.prevent="cancelEdit"></textarea>
        </div>
        <div v-else ref="codeEl" class="rd-code-body">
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
             跳过去再跳回来会让人丢掉「现在在流程的哪一步」。
             人工写的用例正文常在 Resource 里，所以这里要按 frame.file 单独加载：
             拿用例文件去切资源文件的行号，会切出一段完全无关的代码。 -->
        <section v-if="frame" class="rd-kw">
          <div class="rd-kw-head">
            <span class="rd-kw-badge">关键字内</span>
            <span class="rd-kw-file" :title="frameFile || '用例文件'">{{ frameFileName }}</span>
            <span class="rd-kw-path" :title="framePath">{{ framePath }}</span>
            <span class="rd-kw-pos">{{ frame && frame.lineno ? `第 ${frame.lineno} 行` : '行号未定位' }}</span>
          </div>
          <div ref="kwEl" class="rd-kw-body">
            <div v-if="frameLoading" class="rd-kw-tip">正在读 {{ frameFileName }}…</div>
            <div v-else-if="frameError" class="rd-kw-tip is-err">{{ frameError }}</div>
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
                breaks: [], frame: null, shot: '', analysis: null,
                stage: null, warnings: [] }
const state = ref({ ...EMPTY })
const codeLines = ref([])
const codeError = ref('')
const restarting = ref(false)
const listEl = ref(null)
const codeEl = ref(null)
const kwEl = ref(null)

// ---------- 就地改代码 ----------
// 编辑的永远是当前这一份用例文件，不换文件：调试页的诉求是「这一行写错了」，
// 关键字定义通常也在同一份脚本里。改别的文件请去编辑器。
const editing = ref(false)
const draft = ref('')
const saving = ref(false)
const editEl = ref(null)
const editLnEl = ref(null)
// 最近一次 source_of 的返回：mtime 用于乐观锁，backups 决定「恢复上一版」要不要出现。
const source = ref({})

const backups = computed(() => source.value?.backups || [])
// 执行中不给改：suite 早解析进内存了，改了不影响这一轮，只会让人以为生效了。
const canEdit = computed(() => ['failed', 'paused', 'breakpoint', 'done', 'stopped']
  .includes(state.value.status))
const editHint = computed(() => (canEdit.value
  ? '改完保存，先用项目自己的解释器校验语法，再重新开始'
  : '执行中不能改，先暂停或停止'))
const editLineCount = computed(() => draft.value.split('\n').length)
// 校验没通过时留在代码区：toast 三秒就没了，用户回头想「刚才是哪行」就没了依据。
// line 是能定位到的那一行（关键字不存在时按关键字名反查），定位不到就是 0。
const saveFail = ref(null)
watch(draft, () => { if (saveFail.value) saveFail.value = null })
const dirty = computed(() => editing.value
  && draft.value !== codeLines.value.map(line => line.text).join('\n'))// 断点：步骤号集合。前端是唯一真相，每次增删都把完整列表推给后端，
// 不做增量——连点两下时增量容易丢事件，而断点是用户能直接看见的东西。
const breaks = ref(new Set())
const breakCount = computed(() => breaks.value.size)

const runId = computed(() => route.query.run || '')
const workspace = computed(() => route.query.workspace || '')

const finished = computed(() => ['done', 'stopped'].includes(state.value.status))
const canPlay = computed(() => ['running', 'paused', 'failed', 'breakpoint'].includes(state.value.status))
const canStep = computed(() => ['paused', 'failed', 'breakpoint'].includes(state.value.status))
const canStop = computed(() => !finished.value && state.value.status !== 'starting')

// ---------- AI 分析 ----------
// 失败横幅右边那个按钮：把这一行的现场（错误、脚本原文、失败截图）交给模型，
// 只出结论和改法，不写脚本——模型看得见截图、看不见 DOM，编出来的定位跑不通。
// 模型用「录制时选的那个」：后端从生成记录里取，取不到再回落设置里的默认模型。
const analysis = computed(() => state.value.analysis || null)
const analyzing = ref(false)
// 面板默认展开：点了按钮就是想看结论，再让用户点一次「展开」没道理。
const analysisOpen = ref(true)
// 依据和代码改法默认收起来：面板上只留「报错什么意思 / 为什么 / 怎么改」三行。
// 想看证据（比如想确认那 518ms 是不是等待没生效）再点开。
const aiDetailOpen = ref(false)
const CONF_TEXT = { high: '高', medium: '中', low: '低' }
const confidenceText = computed(() => CONF_TEXT[analysis.value?.confidence] || '')
// 四段按固定顺序展示：报错翻译、出错位置、原因分析、推荐改法。
// 老记录只有 detail/reason，取不到新字段时退回旧字段，历史分析不会变成一片空白。
const errorMeaning = computed(() => (analysis.value?.error_meaning || analysis.value?.detail || '').trim())
const causeText = computed(() => (analysis.value?.cause || analysis.value?.reason || '').trim())
const loc = computed(() => analysis.value?.location || null)
const locLine = computed(() => {
  const item = loc.value
  if (!item) return ''
  if (item.line) return `第 ${item.line} 行`
  if (item.kw_start) {
    return item.kw_end && item.kw_end !== item.kw_start
      ? `关键字第 ${item.kw_start}~${item.kw_end} 行`
      : `第 ${item.kw_start} 行`
  }
  return '行号未定位'
})
// 出错行在资源文件里时，再补一句「用例第几行在调它」——改脚本要先找到调用处。
const locCall = computed(() => {
  const item = loc.value
  if (!item || item.in_case || !item.case_line) return ''
  return `用例第 ${item.case_line} 行调用`
})
// 后端在跑分析时按钮也要转：POST 立刻返回（202），只靠 analyzing 会一秒就停，
// 看起来像点了个寂寞。
const analysisRunning = computed(() => analysis.value?.status === 'running')
// 依据 / 代码改法只在「真有东西」时才给入口：模型经常两样都不给。
const codeFixes = computed(() => (analysis.value?.fixes || [])
  .filter(fix => fix.before || fix.after || fix.where))
const hasDeep = computed(() => !!((analysis.value?.evidence || []).length || codeFixes.value.length))
const deepLabel = computed(() => {
  const parts = []
  const n = (analysis.value?.evidence || []).length
  if (n) parts.push(`依据 ${n} 条`)
  if (codeFixes.value.length) parts.push('脚本改法')
  return parts.join(' · ') || '详情'
})
const FIX_NUM = ['①', '②', '③']
// 分析时用的那张失败截图。后端只回相对运行目录的路径，这里拼成产物地址
// （和运行记录页同一个读图接口，<img> 能直接用）。
// 老的分析结果没有 shot 字段，退回 state.shot——不然重分析之前面板上什么都不显示。
const shotUrl = computed(() => {
  const rel = analysis.value?.shot || state.value?.shot || ''
  return rel && runId.value ? api.testRunArtifactUrl(runId.value, rel) : ''
})
// 产物只留最近 20 次运行：老运行的截图已经被清掉了，别在头行留一个破图标。
const shotBroken = ref(false)
watch(shotUrl, () => { shotBroken.value = false })
const shotTip = computed(() => (analysis.value?.vision === false
  ? '失败时的画面。当前模型没有开启图片输入，这次结论只依据文字'
  : '失败时的画面，AI 分析参考的就是这一张；点开看原图'))
const analysisHint = computed(() => (analyzing.value || analysisRunning.value
  ? '正在分析，别重复点'
  : '让模型看这一步的错误、脚本原文和失败截图，给出原因和改法（不改脚本）'))

async function analyzeFailure() {
  if (analyzing.value || analysisRunning.value || !runId.value) return
  analyzing.value = true
  analysisOpen.value = true
  aiDetailOpen.value = false
  try {
    const { data } = await api.analyzeDebugRun(runId.value)
    // 后端立刻回「运行中」的快照，先摆上去：按钮转着、界面什么都不变会让人以为没点到。
    if (data) state.value = { ...state.value, analysis: data }
    startPoll()
  } catch (error) {
    ElMessage.error(errorText(error))
  } finally {
    analyzing.value = false
  }
}

const doneCount = computed(() => (state.value.steps || [])
  .filter(item => item.status === 'ok' || item.status === 'failed').length)

const STATUS_TEXT = {
  starting: '准备中', running: '运行中', paused: '已暂停', breakpoint: '断点',
  failed: '失败', done: '已完成', stopped: '已停止',
}
// 前置/后置不占步骤号（它不在用例正文里），失败时 current 还是 0。
// 不换成这套名字，界面会显示「第 0 步失败」——比没有信息更让人困惑。
const STAGE_TEXT = {
  suite_setup: '套件前置失败', test_setup: '用例前置失败',
  suite_teardown: '套件后置失败', test_teardown: '用例后置失败',
}
const failTitle = computed(() => STAGE_TEXT[state.value.stage]
  || `第 ${state.value.current || '?'} 步失败`)
const failHint = computed(() => {
  const stage = state.value.stage || ''
  if (stage.endsWith('setup')) {
    return '前置挂了，用例主体一步都没执行，收尾也还没跑，所以窗口还在。'
      + '可以切过去看页面是什么样；点「继续」会执行收尾并结束，点「停止」直接收工。'
  }
  return '用例停在这里，收尾步骤（Close Browser）没有执行，所以窗口还在。'
    + '可以切到浏览器查元素和页面状态；想接着看后面的步骤就点「继续」，想收工就点「停止」。'
})
const statusText = computed(() => {
  const status = state.value.status
  if (status === 'failed') return STAGE_TEXT[state.value.stage] || `第 ${state.value.current || '?'} 步失败`
  if (status === 'breakpoint') return `断点 · 第 ${state.value.current || '?'} 步`
  return STATUS_TEXT[status] || status
})

// 当前步：失败时停在失败那一步，运行时是正在执行的那一步。
const currentStep = computed(() => {
  const no = state.value.current
  if (!no) return null
  return (state.value.steps || []).find(item => item.no === no) || null
})

// 关键字体内部的执行位置。后端给的是「哪一行 + 这个关键字在哪个文件的第几行到第几行」。
// 人工写的用例关键字普遍定义在页面对象层的 .resource 里，所以正文不能只从
// codeLines（用例文件）里切——文件不对，行号就指到别处去了。
const frame = computed(() => state.value.frame || null)
const framePath = computed(() => (frame.value?.path || []).join(' › '))
// 按文件缓存资源文件正文：一次调试里同一个文件会被反复进入，每次重拉纯属浪费。
const frameCode = ref({})
const frameFile = computed(() => (frame.value?.file || state.value.file || ''))
const frameFileName = computed(() => {
  if (!frame.value) return ''
  const file = frame.value.file || ''
  if (!file || file === state.value.file) return baseName(state.value.file) || '用例文件'
  return baseName(file)
})
const frameEntry = computed(() => {
  const file = frameFile.value
  // 用例文件已经在 codeLines 里，不用再拉一次。
  if (!file || file === state.value.file) return null
  return frameCode.value[file] || null
})
const frameLoading = computed(() => !!frameEntry.value?.loading)
const frameError = computed(() => frameEntry.value?.error || '')
const frameLines = computed(() => {
  const info = frame.value
  if (!info || !info.kw_start) return []
  const file = info.file || ''
  const lines = (!file || file === state.value.file)
    ? codeLines.value
    : (frameCode.value[file]?.lines || [])
  // kw_end 是闭区间的行号，slice 的结束下标正好等于它。
  return lines.slice(info.kw_start - 1, info.kw_end)
})

function baseName(path) {
  return String(path || '').split(/[\\/]/).pop()
}

async function loadFrameCode(file) {
  if (!file || file === state.value.file) return
  const loaded = frameCode.value[file]
  // 失败过的允许重试：文件可能刚被保存过，卡在错误上就永远看不到了。
  if (loaded && !loaded.error) return
  const mark = (patch) => {
    frameCode.value = { ...frameCode.value, [file]: { ...(frameCode.value[file] || {}), ...patch } }
  }
  mark({ loading: true, error: '' })
  try {
    const { data } = await api.getTestSource(workspace.value, file)
    mark({
      loading: false,
      lines: String(data.content || '').split('\n').map((text, i) => ({ no: i + 1, text })),
    })
  } catch (error) {
    mark({ loading: false, lines: [], error: (error?.response?.data?.error) || `读不到 ${file}` })
  }
}

watch(frameFile, (file) => { loadFrameCode(file) })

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
  // 正在改代码时行号已经不可信（改一行全体下移），这时候下断点必然下错位置。
  if (editing.value) return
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
  const knownFile = state.value.file
  state.value = { ...EMPTY, ...data }
  // 跑完被注销的调试记录只能靠落盘的 state.json 重建，老版本没在里面存 file，
  // 回的是空串。代码区早就按原路径读出来了，这时把路径丢掉，界面看着一切正常，
  // 点「保存」却变成「没有指定文件」。空值不覆盖已知路径。
  if (!state.value.file && knownFile) state.value.file = knownFile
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
    // mtime 是这一版内容的「身份证」：保存时带回去，中间被重新生成过就冲突。
    source.value = data || {}
    codeLines.value = String(data.content || '').split('\n').map((text, i) => ({
      no: i + 1, text,
    }))
    codeError.value = ''
  } catch (error) {
    source.value = {}
    codeLines.value = []
    codeError.value = (error?.response?.data?.error) || '源码读不出来，右侧只显示步骤列表'
  }
}

// ---------- 就地改代码 ----------

function startEdit() {
  if (!canEdit.value) {
    ElMessage.warning(editHint.value)
    return
  }
  // 进编辑前先记住只读态滚到哪了。原地编辑的意思就是「页面不变」：
  // 滚动位置得原样带过去，否则一进编辑就回到第一行，看代码的人会当场丢上下文。
  const keepScroll = codeEl.value ? codeEl.value.scrollTop : 0
  draft.value = codeLines.value.map(line => line.text).join('\n')
  saveFail.value = null
  editing.value = true
  nextTick(() => {
    const el = editEl.value
    if (!el) return
    el.focus()
    const lines = draft.value.split('\n')
    // 行高在 CSS 里固定成 20px，和只读态逐行等距，所以这里可以直接按像素换算。
    const lineHeight = parseFloat(getComputedStyle(el).lineHeight) || 20
    // 光标落在「视口顶上那一行」，而不是第 1 行，也不是失败那一行——
    // 用户看到的画面和光标位置必须对得上。
    const target = Math.min(lines.length,
      Math.max(1, Math.floor(keepScroll / lineHeight) + 1))
    const head = lines.slice(0, target - 1)
      .reduce((sum, text) => sum + text.length + 1, 0)
    el.setSelectionRange(head, head + (lines[target - 1] || '').length)
    const applyScroll = () => {
      el.scrollTop = keepScroll
      syncEditScroll()
    }
    applyScroll()
    // 刚挂载的那一帧内容还没排版，scrollTop 会被钳成 0；下一帧再校一次。
    requestAnimationFrame(() => {
      if (Math.abs(el.scrollTop - keepScroll) > 2) applyScroll()
    })
  })
}

function insertIndent() {
  const el = editEl.value
  if (!el) return
  const { selectionStart: start, selectionEnd: end } = el
  const value = draft.value
  const selected = value.slice(start, end)
  if (selected.includes('\n')) {
    // 选中多行：每行行首都补两个空格，选中范围跟着走。
    const lineStart = value.lastIndexOf('\n', start - 1) + 1
    const block = value.slice(lineStart, end)
    const shifted = block.split('\n').map(line => `  ${line}`).join('\n')
    setDraftAndSelection(value.slice(0, lineStart) + shifted + value.slice(end),
      lineStart, lineStart + shifted.length)
    return
  }
  // 单行/无选中：插入两个空格。Robot 的行内分隔符就是至少两个空格，
  // Tab 字符它根本不认，所以这里不能插真正的 \t。
  setDraftAndSelection(`${value.slice(0, start)}  ${value.slice(end)}`, start + 2, start + 2)
}

function setDraftAndSelection(text, start, end) {
  draft.value = text
  nextTick(() => {
    const el = editEl.value
    if (!el) return
    el.setSelectionRange(start, end)
    syncEditScroll()
  })
}

function cancelEdit() {
  if (saving.value) return
  if (dirty.value && !window.confirm('放弃这次的修改？')) return
  editing.value = false
  draft.value = ''
  saveFail.value = null
}

function syncEditScroll() {
  if (editLnEl.value && editEl.value) editLnEl.value.scrollTop = editEl.value.scrollTop
}

async function saveAndRun() {
  if (saving.value) return
  if (!dirty.value) {
    editing.value = false
    return
  }
  // 没有文件路径就没有「保存」这回事，先去后端拿不到的答案也没意义。
  if (!state.value.file) {
    ElMessage.error('这次调试记录里没有用例文件路径，退出后重新发起调试执行再改代码')
    return
  }
  saving.value = true
  try {
    const { data } = await api.saveTestSource({
      workspace: workspace.value,
      path: state.value.file,
      content: draft.value,
      mtime: source.value?.mtime,
      runId: runId.value,
    })
    const ms = data.checked?.ms || 0
    ElMessage.success(ms
      ? `语法校验通过（${(ms / 1000).toFixed(1)}s），正在重新开始`
      : '已保存，正在重新开始')
    // 内容变了，步骤号和行号的对应关系也变了，旧断点没有意义。
    // 编辑态由 restart 收尾：起不来时它会把这个状态还回来，草稿还在。
    await restart({ keepBreaks: false })
  } catch (error) {
    // 校验没过时后端根本没写盘，停在编辑态，光标和内容都还在。
    const message = errorText(error)
    // robot dryrun 只给关键字名、不给行号，这里按名字反查一次：
    // 单元格之间是两个以上空格或 Tab，拆开第一格就是关键字名。
    const hit = /No keyword with name '([^']+)'/.exec(message)
    saveFail.value = { message, line: lineOfKeyword(hit && hit[1]) }
    scrollToLine(saveFail.value.line)
  } finally {
    saving.value = false
  }
}

function lineOfKeyword(name) {
  if (!name) return 0
  const rows = draft.value.split('\n')
  for (let i = 0; i < rows.length; i += 1) {
    const cells = rows[i].trim().split(/\s{2,}|\t+/)
    if (cells[0] === name) return i + 1
  }
  return 0
}

function scrollToLine(line) {
  if (!line) return
  nextTick(() => {
    const box = editEl.value
    if (!box) return
    // 行高固定 20px（.rd-edit-box 的 line-height），往上留三行让上下文露出来。
    box.scrollTop = Math.max(0, (line - 4) * 20)
    syncEditScroll()
  })
}

async function restorePrev() {
  try {
    const { data } = await api.restoreTestSource({
      workspace: workspace.value, path: state.value.file, runId: runId.value,
    })
    ElMessage.success(`已恢复 ${data.restored}，正在重新开始`)
    await restart({ keepBreaks: false })
  } catch (error) {
    ElMessage.error(errorText(error))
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

async function restart(options = {}) {
  restarting.value = true
  // 起不来的话（比如改了用例标题、旧 id 找不到了）要把编辑态还回去：
  // 内容已经写盘了，草稿还在 draft 里，让人能接着改比退回只读更合理。
  const wasEditing = editing.value
  editing.value = false
  try {
    // 断点是这次调试里的「意图」，不该因为重开一轮就丢掉——但源码改过之后
    // 步骤号整体位移了，旧断点会落到别的步骤上，那种情况必须由调用方明确传 false。
    const keep = options.keepBreaks === false ? new Set() : new Set(breaks.value)
    const { data } = await api.startDebugRun({
      workspace: workspace.value,
      cases: [route.query.case].filter(Boolean),
      mode: 'pause',
    })
    apply(data)
    if (keep.size) {
      breaks.value = keep
      await api.setDebugBreaks(data.run_id, [...keep]).catch(() => {})
    } else if (breaks.value.size) {
      breaks.value = new Set()
    }
    router.replace({ path: '/testrun/debug', query: {
      ...route.query, run: data.run_id,
    } })
    startPoll()
    // 新一轮会把关键字索引和行号重新算一遍，缓存里的资源文件正文可能已经变了。
    frameCode.value = {}
    await loadCode()
  } catch (error) {
    editing.value = wasEditing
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
  if (editing.value && dirty.value && !window.confirm('还有未保存的修改，退出就丢了。确定退出？')) {
    return
  }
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
// 跨文件时文件名也得算进 key：同名关键字在两个资源里各有一份，行号可能一样。
watch(() => frame.value && `${frame.value.file}:${frame.value.kw}:${frame.value.lineno}`, scrollToFrame)
watch(() => state.value.file, () => {
  frameCode.value = {}
  loadCode()
})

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

/* 导入告警：整条通栏，和失败横幅同一套节奏（贴着头部，下边框收口）。
   用 warn 那支黄，不要红——它不判失败，只是「这几条关键字一跑就会报找不到」。 */
.rd-warn {
  display: flex;
  gap: 9px;
  flex: none;
  padding: 8px 16px;
  background: var(--warn-soft);
  border-bottom: 1px solid var(--warn-line);
}
.rd-warn-ico {
  width: 14px; height: 14px; margin-top: 1px; flex: none;
  border-radius: 50%;
  background: var(--warn);
  color: #fff;
  font-size: 10px; font-weight: 700; line-height: 14px; text-align: center;
}
.rd-warn-body { min-width: 0; }
.rd-warn-title { font-size: 12.5px; font-weight: 600; color: var(--warn); }
.rd-warn-list { margin: 3px 0 0; padding-left: 15px; }
.rd-warn-list li {
  font-size: 11.5px; line-height: 1.65; color: var(--ink-2);
  overflow: hidden; text-overflow: ellipsis; white-space: nowrap;
}
.rd-warn-file { margin-right: 5px; color: var(--warn); font-family: var(--mono, ui-monospace, monospace); }
.rd-warn-text { font-family: var(--mono, ui-monospace, monospace); }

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
/* 分析按钮靠右：横幅正文可能很长，按钮不能跟着换行跑到中间去。 */
.rd-fail-acts { margin-left: auto; flex: none; display: flex; align-items: flex-start; gap: 4px; }
/* 描边小按钮：全局修好 plain 之后底色已经是浅主色，这里只把底色收到全透明、
   字提亮一档，避免在红色横幅上又叠一层蓝调色块。 */
.rd-fail-acts :deep(.el-button--primary.is-plain) {
  background: transparent;
  border-color: rgba(10, 132, 255, .5);
  color: var(--accent-ink);
}
.rd-fail-acts :deep(.el-button--primary.is-plain:not(.is-disabled):hover) {
  background: var(--accent-soft);
  border-color: rgba(10, 132, 255, .7);
  color: var(--accent-ink);
}
.rd-ai-spark { margin-right: 4px; font-size: 11px; }

/* AI 分析结果：横幅下面一块独立区域，内容长了自己滚，不挤代码区。 */
.rd-ai {
  flex: none;
  max-height: 46vh;
  overflow: auto;
  padding: 10px 16px 14px;
  background: var(--bg-card);
  border-bottom: 1px solid var(--line-soft);
}
.rd-ai-head { display: flex; align-items: center; gap: 8px; }
.rd-ai-title { font-size: 12.5px; font-weight: 600; color: var(--ink); }
.rd-ai-state { font-size: 12px; color: var(--muted); }
.rd-ai-state.bad { color: var(--danger); }
.rd-ai-tag {
  font-size: 11.5px; padding: 1px 6px; border-radius: 4px;
  background: var(--danger-soft); color: var(--danger);
}
.rd-ai-tag.muted { background: transparent; color: var(--muted); border: 1px solid var(--line-soft); }
.rd-ai-meta {
  margin-left: auto; font-size: 11.5px; color: var(--muted);
  font-family: var(--mono, ui-monospace, monospace);
}
/* 失败截图缩略图：24px 见方，只证明「分析时看的是这张」，要看细节点开原图。
   放头行是为了不把面板撑高——用户要的是结论，不是一张图占掉三行。 */
.rd-ai-shot {
  flex: none; width: 24px; height: 24px; border-radius: 4px; overflow: hidden;
  border: 1px solid var(--line-soft); background: var(--bg-sunken);
  display: block; line-height: 0;
}
.rd-ai-shot img { width: 100%; height: 100%; object-fit: cover; display: block; }
.rd-ai-shot:hover { border-color: var(--accent-ink); }
.rd-ai-shot-note { flex: none; font-size: 11px; color: var(--muted); white-space: nowrap; }
.rd-ai-pending { margin-top: 8px; font-size: 12.5px; color: var(--muted); line-height: 1.7; }
.rd-ai-pending.bad { color: var(--danger); }
.rd-ai-body { margin-top: 8px; max-width: 780px; }
/* 报错 / 位置 / 原因 / 改法 共用一条 28px 标签列，正文都从 36px 开始，读起来是一列。 */
.rd-ai-line { display: flex; gap: 8px; margin: 0 0 5px; }
.rd-ai-k { flex: none; width: 28px; font-size: 11.5px; color: var(--muted); line-height: 1.75; }
.rd-ai-mean { font-size: 12.5px; color: var(--ink-2); line-height: 1.7; }
/* 原因是这一段的主体：正常字重、行高放宽。一百多字加粗会压成一坨。 */
.rd-ai-reason { font-size: 13px; color: var(--ink); line-height: 1.8; }
.rd-ai-loc { min-width: 0; display: flex; flex-direction: column; gap: 3px; }
.rd-ai-file { font-size: 12.5px; line-height: 1.6; color: var(--ink-2); word-break: break-all; }
.rd-ai-dir { color: var(--muted); }
.rd-ai-name { font-weight: 500; color: var(--ink); }
.rd-ai-ln {
  margin-left: 6px; font-family: ui-monospace, Consolas, monospace;
  font-size: 11.5px; color: var(--accent-ink);
}
.rd-ai-ln.is-muted { color: var(--faint); }
.rd-ai-src {
  display: inline-block; max-width: 100%; overflow: hidden; text-overflow: ellipsis;
  white-space: nowrap; padding: 1px 6px; border-radius: 4px;
  background: var(--bg-sunken); border: 1px solid var(--line-faint);
  font-family: ui-monospace, Consolas, monospace; font-size: 11.5px; color: var(--ink-2);
}
.rd-ai-fixes { display: flex; flex-direction: column; gap: 3px; min-width: 0; }
.rd-ai-fix-row { display: flex; gap: 6px; font-size: 12.5px; line-height: 1.7; color: var(--ink-2); }
.rd-ai-num { flex: none; font-size: 11.5px; line-height: 1.85; color: var(--accent-ink); }
.rd-ai-fix-text { min-width: 0; }
.rd-ai-sep { margin: 0 4px; color: var(--faint); }
.rd-ai-more {
  margin: 8px 0 0 36px; padding: 0; border: 0; background: transparent;
  color: var(--accent-ink); font-size: 11.5px; line-height: 1.6;
  display: inline-flex; align-items: center; gap: 3px;
}
.rd-ai-more:hover { text-decoration: underline; }
.rd-ai-caret { display: inline-block; transition: transform .15s; }
.rd-ai-caret.is-open { transform: rotate(90deg); }
.rd-ai-deep { margin: 8px 0 0 36px; padding-top: 8px; border-top: 1px solid var(--line-soft); }
.rd-ai-block { margin-top: 10px; }
.rd-ai-label { font-size: 12px; font-weight: 600; color: var(--muted); margin-bottom: 4px; }
.rd-ai-list { margin: 0; padding-left: 16px; }
.rd-ai-list li { font-size: 12px; color: var(--ink-2); line-height: 1.7; }
.rd-ai-fix { margin-top: 8px; }
.rd-ai-where { font-size: 11.5px; color: var(--muted); font-family: var(--mono, ui-monospace, monospace); }
.rd-ai-code {
  margin: 5px 0 0; padding: 6px 8px; font-size: 12px;
  font-family: var(--mono, ui-monospace, monospace);
  white-space: pre-wrap; word-break: break-all;
  border-radius: 4px; background: var(--bg-sunken);
}
.rd-ai-code.bad { color: var(--danger); }
.rd-ai-code.good { color: var(--ok); }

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
.rd-code-meta { margin-left: auto; flex: none; display: flex; align-items: center; gap: 10px; }
.rd-code-pos { flex: none; font-variant-numeric: tabular-nums; }
.rd-code-dirty { flex: none; color: var(--warn, #b57d00); }

/* 头部的小按钮：这一行原本只有文字，加整块 el-button 会把 32px 撑高。
   做成矮一号的描边块，和左边的文件路径同一视觉重量。 */
.rd-code-acts { display: flex; align-items: center; gap: 6px; }
.rd-mini {
  height: 22px;
  padding: 0 9px;
  border: 1px solid var(--line-ctl);
  border-radius: 6px;
  background: var(--bg-card);
  color: var(--ink-2);
  font-size: 11.5px;
  line-height: 1;
  cursor: pointer;
  white-space: nowrap;
}
.rd-mini:hover:not(:disabled) { border-color: var(--accent); color: var(--accent); }
.rd-mini:disabled { opacity: .4; cursor: default; }
.rd-mini.primary {
  border-color: var(--accent);
  background: var(--accent);
  color: #fff;
}
.rd-mini.primary:hover:not(:disabled) { background: var(--accent-hover, var(--accent)); color: #fff; }

.rd-code-body { flex: 1; overflow: auto; padding: 6px 0 40px; background: var(--bg-page); }

/* 编辑态：行号一列 + 文本域一列。字体和行高必须和只读态一致，
   否则「切到编辑」那一下整份代码会跳一格，看不出哪行是刚才失败的那行。 */
.rd-edit { display: flex; padding: 6px 0 0; overflow: hidden; }
/* 语法校验失败的常驻提示：顶替原来那条三秒消失的 toast。允许折行，
   robot 的原话（含「Did you mean: SeleniumLibrary.Press Key」）一个字都不裁。 */
.rd-save-fail {
  display: flex; align-items: flex-start; gap: 8px;
  margin: 8px 14px 0; padding: 6px 10px;
  border: 1px solid var(--danger); border-radius: 6px;
  background: var(--danger-soft); color: var(--danger);
  font-size: 11.5px; line-height: 1.7;
}
.rd-save-fail-txt { min-width: 0; word-break: break-word; }
.rd-save-fail-x {
  flex: none; padding: 0 2px; border: 0; background: transparent;
  color: inherit; font-size: 14px; line-height: 1; cursor: pointer;
}
.rd-edit-ln .rd-ln.is-bad {
  background: var(--danger-soft); color: var(--danger); font-weight: 700; opacity: 1;
}
/* 左边留 37px：只读态每行有 3px 左边框 + 断点槽 8+14 + gap 12，不补上这几px，
   切过去文字会横向挪一下。 */
.rd-edit-ln {
  flex: none;
  width: 46px;
  margin-left: 37px;
  overflow: hidden;
  text-align: right;
  font-family: var(--mono, ui-monospace, "Cascadia Code", Consolas, monospace);
  font-size: 12.5px;
  line-height: 20px;
  color: var(--muted);
  font-variant-numeric: tabular-nums;
  background: var(--bg-page);
  user-select: none;
}
.rd-edit-ln .rd-ln { display: block; }
.rd-edit-ln-pad { display: block; height: 40px; }
.rd-edit-box {
  flex: 1;
  min-width: 0;
  /* 上内距必须是 0：只读态每行自己的 padding 已经去掉了，首行位置由容器那 6px 决定。 */
  padding: 0 14px 40px 12px;
  border: 0;
  outline: none;
  resize: none;
  background: var(--bg-page);
  color: var(--ink);
  font-family: var(--mono, ui-monospace, "Cascadia Code", Consolas, monospace);
  font-size: 12.5px;
  line-height: 20px;
  tab-size: 4;
  white-space: pre;
  overflow: auto;
}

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
/* 正文来自哪个文件。人工写的用例正文常年在页面对象层，不标出来会以为看的是
   当前用例——两个文件的缩进结构完全不同，认错了行号也会跟着对错。 */
.rd-kw-file {
  flex: none;
  max-width: 38%;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  padding: 1px 6px;
  border: 1px solid var(--line-soft);
  border-radius: 4px;
  font-size: 10.5px;
  font-family: ui-monospace, Consolas, monospace;
  color: var(--muted);
  background: var(--bg-sunken);
}
.rd-kw-tip { padding: 10px 14px; font-size: 11.5px; color: var(--faint); }
.rd-kw-tip.is-err { color: var(--warn); }
.rd-kw-pos { flex: none; font-variant-numeric: tabular-nums; }
.rd-kw-body { flex: 1; overflow: auto; padding: 4px 0 8px; background: var(--bg-page); }
/* 关键字体里的「当前行」比顶层那行更亮一档：它是唯一的执行位置，
   而上面那行只是「调用了这个关键字」，两者要能一眼分开。 */
.rd-kw-body .rd-line.current { background: var(--accent-soft); box-shadow: inset 2px 0 0 var(--accent); }
.rd-kw-body .rd-line.current .rd-src { color: var(--ink); font-weight: 500; }

.rd-line {
  display: flex;
  gap: 12px;
  /* 行高固定成 20px、去掉上下 1px 内距：编辑态是 textarea，它只能是 line-height
     的整数倍。以前是 1.55（19.4px）+ 上下各 1px = 21.4px/行，两个状态每行差
     1.4px，滚到 200 行就错位十几行——「一进编辑就跳一下」就是这么来的。 */
  padding: 0 14px 0 0;
  font-family: var(--mono, ui-monospace, "Cascadia Code", Consolas, monospace);
  font-size: 12.5px;
  line-height: 20px;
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
