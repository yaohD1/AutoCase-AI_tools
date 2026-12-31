import axios from 'axios'

const api = axios.create({
  baseURL: '/api',
  timeout: 300000,
  headers: {
    'Content-Type': 'application/json'
  }
})

api.interceptors.response.use(
  response => response,
  error => {
    // 带 silent 的请求允许失败：例如「目标文件是否已存在」的探测，
    // 目录还没建时后端就返回 404，这不是异常，不该在控制台留红字。
    if (!error.config?.silent) console.error('API Error:', error)
    return Promise.reject(error)
  }
)

export default {
  // 项目相关
  getProjects() {
    return api.get('/projects')
  },
  createProject(data) {
    return api.post('/projects', data)
  },
  getProject(id) {
    return api.get(`/projects/${id}`)
  },
  updateProject(id, data) {
    return api.put(`/projects/${id}`, data)
  },
  deleteProject(id) {
    return api.delete(`/projects/${id}`)
  },
  
  // 迭代
  getSprints(params) {
    return api.get('/sprints', { params })
  },
  createSprint(data) {
    return api.post('/sprints', data)
  },
  updateSprint(id, data) {
    return api.put(`/sprints/${id}`, data)
  },
  deleteSprint(id) {
    return api.delete(`/sprints/${id}`)
  },
  
  // 文件上传
  uploadFile(formData, onUploadProgress) {
    return api.post('/upload', formData, {
      headers: { 'Content-Type': 'multipart/form-data' },
      onUploadProgress
    })
  },
  deleteFile(id) {
    return api.delete(`/upload/${id}`)
  },
  getFile(id) {
    return api.get(`/upload/${id}`)
  },
  
  // 用例生成
  generateTestcases(data) {
    return api.post('/generate', data)
  },
  // 首页：分析时挂起会话，用户改完模块再用同一个会话接着生成
  analyzeSession(data) {
    return api.post('/analyze-session', data, { timeout: 600000 })
  },
  generateSession(data) {
    return api.post('/generate-session', data, { timeout: 900000 })
  },
  analyzeImage(data) {
    return api.post('/analyze-image', data)
  },
  getTestcases(params) {
    return api.get('/cases', { params })
  },
  getTestcase(id) {
    return api.get(`/cases/${id}`)
  },
  createTestcase(data) {
    return api.post('/cases', data)
  },
  updateTestcase(id, data) {
    return api.put(`/cases/${id}`, data)
  },
  deleteTestcase(id) {
    return api.delete(`/cases/${id}`)
  },
batchDeleteTestcases(ids) {
    return api.post('/cases/batch-delete', { ids })
  },

  // 待审用例
  getPendingTestcases(params) {
    return api.get('/cases/pending', { params })
  },
  approveTestcase(id, data) {
    return api.post(`/cases/${id}/approve`, data)
  },
  failTestcase(id) {
    return api.post(`/cases/${id}/fail`)
  },

  // 待审模块
  getPendingModules(params) {
    return api.get('/pending-modules', { params })
  },
  approvePendingModule(id, data) {
    return api.post(`/pending-modules/${id}/approve`, data)
  },
  failPendingModule(id) {
    return api.post(`/pending-modules/${id}/fail`)
  },
  batchDeleteModules(ids) {
    return api.post('/pending-modules/batch-delete', { ids })
  },
  savePendingModules(data) {
    return api.post('/pending-modules', data)
  },
  getApprovedModules(params) {
    return api.get('/pending-modules/approved', { params })
  },

// 导出
  exportXmind(data) {
    return api.post('/export', data)
  },
  downloadFile(filename) {
    return api.get(`/download/${filename}`, { responseType: 'blob' })
  },

  // 文档
  getDocumentContent(filename) {
    return api.get(`/documents/${filename}/content`)
  },

  // 模型服务（直接管理 opencode 的 provider / model）
  getModels() {
    return api.get('/models')
  },
  createModelProvider(data) {
    return api.post('/models/providers', data)
  },
  updateModelProvider(provider, data) {
    return api.put(`/models/providers/${encodeURIComponent(provider)}`, data)
  },
  deleteModelProvider(provider) {
    return api.delete(`/models/providers/${encodeURIComponent(provider)}`)
  },
  hideModelProvider(provider, hidden) {
    return api.post(`/models/providers/${encodeURIComponent(provider)}/hidden`, { hidden })
  },
  createModel(provider, data) {
    return api.post(`/models/providers/${encodeURIComponent(provider)}/models`, data)
  },
  updateModel(provider, model, data) {
    return api.patch(`/models/providers/${encodeURIComponent(provider)}/models/${encodeURIComponent(model)}`, data)
  },
  // 改模型 ID：后端会把默认模型 / 自愈 / 滑块三处引用一起搬过去，
  // 否则改名后那三处会指向一个不存在的模型。
  renameModel(provider, model, data) {
    return api.post(`/models/providers/${encodeURIComponent(provider)}/models/${encodeURIComponent(model)}/rename`, data)
  },
  deleteModel(provider, model) {
    return api.delete(`/models/providers/${encodeURIComponent(provider)}/models/${encodeURIComponent(model)}`)
  },
  setDefaultModel(model) {
    return api.put('/models/default', { model })
  },
  // 录制回放「AI 自愈」单独用的模型，和生成链路的默认模型分开存。
  getHealerModel() {
    return api.get('/models/healer')
  },
  setHealerModel(model) {
    return api.put('/models/healer', { model })
  },
  // 滑块验证专用模型：必须能读图，所以不跟随全局默认。
  getSliderModel() {
    return api.get('/models/slider')
  },
  setSliderModel(model) {
    return api.put('/models/slider', { model })
  },
  // 测试连通会主动打一次外部请求，「连不上」是它要报告的结果而不是异常，
  // 默认 silent：真正的失败会由调用方整理成提示弹出来，不必再在控制台留一行红字。
  testModel(data, config = {}) {
    return api.post('/models/test', data, { silent: true, ...config })
  },
  // 模型的生成参数 + 端点声明的可配档位。只给「生成 / AI 分组」用，
  // 滑块那条链路是直连请求，不读这里。
  getModelParams(ref) {
    return api.get('/models/params', { params: { ref }, silent: true })
  },
  setModelParams(data) {
    return api.put('/models/params', data)
  },
  // 拉服务商的模型目录：只读请求，不消耗 token。「拉不到」同样是要报告的
  // 结果，所以也是 silent。
  remoteModels(data, config = {}) {
    return api.post('/models/remote', data, { silent: true, ...config })
  },
  applyModels() {
    return api.post('/models/apply')
  },

  // 知识库
  uploadKnowledgeFile(formData) {
    return api.post('/knowledge/upload', formData, {
      headers: { 'Content-Type': 'multipart/form-data' }
    })
  },
  getKnowledgeFiles(params) {
    return api.get('/knowledge/files', { params })
  },
  getKnowledgeFile(id) {
    return api.get(`/knowledge/files/${id}`)
  },
   deleteKnowledgeFile(id) {
     return api.delete(`/knowledge/files/${id}`)
   },

  // 执行测试：在目标项目自己的环境里跑勾选的用例
  listTestCases(workspace, refresh = false) {
    return api.get('/automation/testrun/cases', {
      params: { workspace, refresh: refresh ? 1 : undefined },
      // 枚举要起一次 Playwright / robot 的进程，500 条用例的 RF 项目约 3 秒，
      // 留足余量，别让前端在慢机器上先超时。
      timeout: 240000
    })
  },
  // 只枚举指定文件：生成完脚本跳过来定位用它。不吃 discover 的 2 分钟缓存，
  // 也不受「测试用例层 / tests」这类目录约定限制。
  listTestCasesIn(workspace, files) {
    return api.get('/automation/testrun/cases', {
      params: { workspace, files: (files || []).join(',') },
      timeout: 240000
    })
  },
  // 当前工作区的 Chrome / chromedriver 版本对照（只读、不联网）
  getTestRunDriver(workspace) {
    return api.get('/automation/testrun/driver', { params: { workspace }, timeout: 60000 })
  },
  // 驱动管理：共享缓存驱动清单 + 各 Robot 项目的驱动对照（workspace 可选，保证当前项目在列表里）
  getDrivers(workspace) {
    return api.get('/automation/drivers', {
      params: workspace ? { workspace } : {},
      timeout: 60000
    })
  },
  deleteDriver(version) {
    return api.delete(`/automation/drivers/${encodeURIComponent(version)}`, { timeout: 60000 })
  },
  listTestRuns(workspace, limit = 20) {
    return api.get('/automation/testrun/runs', { params: { workspace, limit } })
  },
  startTestRun(payload) {
    return api.post('/automation/testrun/runs', payload, { timeout: 120000 })
  },
  getTestRun(id) {
    return api.get(`/automation/testrun/runs/${id}`)
  },
  // AI 初步诊断：异步任务，202 立刻返回，结果靠轮询 run 详情里的 diagnoses 拿。
  // indexes 是 results 数组下标；不传就诊断全部失败（后端默认最多 5 条）。
  diagnoseTestRun(id, indexes = null) {
    return api.post(`/automation/testrun/runs/${id}/diagnose`,
      indexes ? { indexes } : {}, { timeout: 30000 })
  },
  stopTestRun(id) {
    return api.post(`/automation/testrun/runs/${id}/stop`)
  },
  // 调试执行：跑生成好的脚本，一步一停，失败时浏览器留在现场
  startDebugRun(payload) {
    return api.post('/automation/testrun/debug', payload, { timeout: 120000 })
  },
  getDebugRun(id) {
    return api.get(`/automation/testrun/debug/${id}`)
  },
  controlDebugRun(id, action) {
    return api.post(`/automation/testrun/debug/${id}/control`, { action }, { timeout: 30000 })
  },

  // 调试拼接：被测浏览器摆左、调试栏贴右。轮询里反复调，脚本的 Maximize 撑大后自动按回。
  debugDock(id, ratio, collapsed, raise = false) {
    return api.post(`/automation/testrun/debug/${id}/dock`,
                    { ratio, collapsed: collapsed ? 1 : 0, raise: raise ? 1 : 0 }, { timeout: 15000 })
  },
  // 调试栏窗口：后端用 --app 起无壳浏览器，没有标签栏和地址栏。
  openDockPanel(id, url) {
    return api.post(`/automation/testrun/debug/${id}/panel`, { url }, { timeout: 30000 })
  },
  closeDockPanel(id) {
    return api.post(`/automation/testrun/debug/${id}/panel/close`, {}, { timeout: 15000 })
  },
  // 重新开始时调试栏窗口不换，只把后端登记从旧 run 挪到新 run 名下。
  rebindDockPanel(id, fromId) {
    return api.post(`/automation/testrun/debug/${id}/panel/rebind`,
                    { from: fromId }, { timeout: 15000 })
  },
  undockDebug(id) {
    return api.post(`/automation/testrun/debug/${id}/undock`, {}, { timeout: 15000 })
  },
  // 断点整体替换：每次增删都发完整列表，避免增量在连点时丢事件
  setDebugBreaks(id, steps) {
    return api.post(`/automation/testrun/debug/${id}/breaks`, { steps })
  },
  // 在调试现场拾取元素定位：start 开拾取、stop 关。候选结果跟着 getDebugRun 轮询带回
  debugPick(id, action = 'start') {
    return api.post(`/automation/testrun/debug/${id}/pick`, { action }, { timeout: 15000 })
  },
  // 悬停定位候选时让调试现场在被测页面上用红框圈出命中的元素（locator 为空 = 收框）。
  // 纯辅助：失败静默，不打扰用户，也不该在控制台留红字。
  previewDebugLocator(id, locator = '') {
    return api.post(`/automation/testrun/debug/${id}/preview`, { locator },
      { timeout: 8000, silent: true })
  },
  // 让 AI 分析「这一行为什么挂」。异步：立刻回 202，结果跟着 getDebugRun 的轮询带回来
  analyzeDebugRun(id) {
    return api.post(`/automation/testrun/debug/${id}/analyze`, {}, { timeout: 20000 })
  },
  // 执行 / 撤销 AI 分析里的第 index 条结构化改法（后端做 before 校验、备份、语法校验）
  applyDebugFix(id, index) {
    return api.post(`/automation/testrun/debug/${id}/apply-fix`, { index }, { timeout: 180000 })
  },
  revertDebugFix(id, index) {
    return api.post(`/automation/testrun/debug/${id}/revert-fix`, { index }, { timeout: 60000 })
  },
  // 自愈 Agent：任务书（只读）→ 用户确认 → 自动备份 / 应用 / 审查 / 重跑验证 / 回滚
  createFixTask(id, payload) {
    return api.post(`/automation/testrun/debug/${id}/fix-tasks`, payload || {}, { timeout: 30000 })
  },
  listFixTasks(id) {
    return api.get(`/automation/testrun/debug/${id}/fix-tasks`)
  },
  getFixTask(id, taskId) {
    return api.get(`/automation/testrun/debug/${id}/fix-tasks/${taskId}`)
  },
  startFixTask(id, taskId) {
    return api.post(`/automation/testrun/debug/${id}/fix-tasks/${taskId}/start`, {}, { timeout: 20000 })
  },
  cancelFixTask(id, taskId) {
    return api.post(`/automation/testrun/debug/${id}/fix-tasks/${taskId}/cancel`, {}, { timeout: 15000 })
  },
  rollbackFixTask(id, taskId) {
    return api.post(`/automation/testrun/debug/${id}/fix-tasks/${taskId}/rollback`, {}, { timeout: 60000 })
  },
  continueFixTask(id, taskId, payload) {
    // 让 AI 针对新失败生成下一份 draft 任务书，可能等一次模型调用（最长 300s）
    return api.post(`/automation/testrun/debug/${id}/fix-tasks/${taskId}/continue`, payload || {}, { timeout: 330000 })
  },
  // 用户自己写修复需求 → AI 按需求生成 draft 任务书（只读，不执行；可能等一次模型调用，最长 300s）
  createRequestFixTask(id, payload) {
    return api.post(`/automation/testrun/debug/${id}/fix-tasks/from-requirement`, payload || {}, { timeout: 330000 })
  },
  // 产物（失败截图）直接走 URL：<img src> 用不了 axios 的 baseURL，这里补上 /api 前缀
  testRunArtifactUrl(id, path) {
    return `/api/automation/testrun/runs/${id}/artifact?path=${encodeURIComponent(path)}`
  },
  // 只读一个用例脚本的源码，给执行页右侧的代码视图。path 是相对工作区的路径。
  getTestSource(workspace, path) {
    return api.get('/automation/testrun/source', { params: { workspace, path } })
  },
  // 调试页改完脚本后写回。后端会先用项目自己的解释器跑一遍 --dryrun，
  // 校验不过就 400 且磁盘不变，所以前端拿到报错不用自己回滚。
  saveTestSource({ workspace, path, content, mtime, runId }) {
    return api.put('/automation/testrun/source', {
      workspace, path, content, mtime, run_id: runId,
    }, { timeout: 180000 })
  },
  restoreTestSource({ workspace, path, name, runId }) {
    return api.post('/automation/testrun/source/restore', {
      workspace, path, name, run_id: runId,
    }, { timeout: 60000 })
  },
  // 自包含 HTML（截图内联）：直接当下载链接用，不走 axios
  testRunExportUrl(id) {
    return `/api/automation/testrun/runs/${id}/export`
  },

  // 自动化工具（录制生成，与「自动化脚本」的 generation 完全独立）
  getRecordingCurrent() {
    return api.get('/automation/recording/current')
  },
  getRecordingEvents(after = -1) {
    // 增量游标：录制中用它当「有新步骤」的信号，比每次拉完整快照轻得多。
    return api.get('/automation/recording/events', { params: { after } })
  },
  startRecording(baseUrl, extra = {}) {
    return api.post('/automation/recording/start', { base_url: baseUrl, ...extra })
  },
  focusRecordingSheet(open) {
    // 任务书浮层：让后端把面板窗口铺宽 / 收回并排。调不动也不影响浮层显示。
    return api.post('/automation/recording/panel/sheet', { open: !!open })
  },
  gotoRecordingStepDoc(no) {
    // 回到这一步录制时所在的页面：页面跑掉之后重新框选定位用。
    return api.post('/automation/recording/goto-doc', { no })
  },
  gotoRecordingBack() {
    return api.post('/automation/recording/goto-back')
  },
  updateRecordingStep(no, payload) {
    return api.patch(`/automation/recording/steps/${no}`, payload)
  },
  reorderRecordingStep(no, position) {
    return api.post(`/automation/recording/steps/${no}/order`, { position })
  },
  setRecordingPick(on) {
    return api.post('/automation/recording/pick', { on })
  },
  setRecordingPause(paused) {
    return api.post('/automation/recording/pause', { paused })
  },
  stopRecording() {
    return api.post('/automation/recording/stop')
  },
  // 停止后浏览器仍然开着，需要显式关掉
  closeRecordingBrowser() {
    return api.post('/automation/recording/close')
  },
  // 展开 / 收起面板窗口：收起后屏幕右缘留一条把手，点它再展开
  setRecordingPanelMode(mode) {
    return api.post('/automation/recording/panel/mode', { mode })
  },
  // 改面板宽度（CSS 像素）：并排模式下窗口宽度前端改不了，得让后端重摆
  setRecordingPanelWidth(width) {
    return api.post('/automation/recording/panel/width', { width })
  },
  // 定位确认弹窗出现 / 关闭时临时放大、还原面板窗口。
  // 弹窗是 append-to-body 到面板窗口的：600 宽的面板里它只有 568，单列下左图缩到
  // 0.33 倍（13px 字剩 4px），放大窗口是唯一能让图变清楚的办法。
  expandRecordingPanel() {
    return api.post('/automation/recording/panel/expand')
  },
  restoreRecordingPanel() {
    return api.post('/automation/recording/panel/restore')
  },
  // 调试回放：逐步执行录制 IR，能暂停 / 单步 / 看画面
  startDebugReplay(payload) {
    return api.post('/automation/recording/debug/start', payload || {})
  },
  getDebugReplayState() {
    return api.get('/automation/recording/debug/state')
  },
  controlDebugReplay(action, extra) {
    return api.post('/automation/recording/debug/control', { action, ...(extra || {}) })
  },
  // 回放失败后的修复决定：apply（应用并重试）/ skip / stop
  decideDebugHeal(decision, writeback) {
    return api.post('/automation/recording/debug/heal', { decision, writeback: !!writeback })
  },
  undoRecordingHeal(no) {
    return api.post('/automation/recording/heal/undo', no == null ? {} : { no })
  },
  // 插入前验证：只看当前页面这一刻的状态，不回放
  verifyRecordingIntent(intent) {
    return api.post('/automation/recording/verify', { intent }, { timeout: 30000 })
  },
  // 行断言：读出刚拾取的那一格所在的表（表头、行定位、列位置），给面板选列用
  describeRecordingTable(target) {
    return api.post('/automation/recording/table/describe', { target }, { timeout: 30000 })
  },
  // force：单独删「切换到新标签页」。默认后端会拒（它会和打开它的那步绑在一起），
  // 前端已经弹过警告、用户确认过才带这个参数。
  deleteRecordingStep(no, force = false) {
    return api.delete(`/automation/recording/steps/${no}${force ? '?force=1' : ''}`)
  },
  moveRecordingStep(no, direction) {
    return api.post(`/automation/recording/steps/${no}/move`, { direction })
  },
  // 即时回放：在录制用的浏览器里跑，不新开窗口。from_no 给了就是从这步接着跑。
  // delay_ms 是慢速回放时每步之间的停顿（毫秒，0 = 正常速度）。
  // 请求本身只负责「开始」，跑的过程靠轮询 snapshot.replay 看进度。
  startRecordingReplay({ from_no = null, fresh = false, delay_ms = 0 } = {}) {
    return api.post('/automation/recording/replay/start', { from_no, fresh, delay_ms })
  },
  stopRecordingReplay() {
    return api.post('/automation/recording/replay/stop')
  },
  // AI 执行用例（最小试跑）：只让模型用原生 Playwright 浏览器工具操作页面，不写录制步骤。
  startAiCaseOperator(payload) {
    return api.post('/automation/recording/ai-operator/start', payload)
  },
  getAiCaseOperator(runId) {
    return api.get(`/automation/recording/ai-operator/${runId}`)
  },
  cancelAiCaseOperator(runId) {
    return api.post(`/automation/recording/ai-operator/${runId}/cancel`)
  },
  setAiCaseOperatorPanel(runId, hidden) {
    return api.post(`/automation/recording/ai-operator/${runId}/panel`, { hidden: !!hidden })
  },
  // 封装：把连续的几步换成一个具名动作，原位置变成一次调用。
  // params 每项 {step, key, label, field}，不传就是不参数化。
  // intoLibrary=false 表示只收拢步骤：动作只在本次会话里，不写动作库。
  groupRecordingAction(steps, name, desc = '', params = [], intoLibrary = true) {
    return api.post('/automation/recording/actions', {
      steps, name, desc, params, into_library: intoLibrary,
    })
  },
  // AI 起名：按这段步骤问模型要一个名字。要等几秒到十几秒，只在点按钮时调。
  suggestRecordingActionName(steps) {
    return api.post('/automation/recording/actions/name', { steps }, { timeout: 60000 })
  },
  // 后悔药：把「只收拢步骤」的动作补进动作库。
  promoteRecordingAction(actionId) {
    return api.post(`/automation/recording/actions/${actionId}/promote`)
  },
  // AI 自动分组：只出方案，不改流程。模型要几十秒，超时给足。
  planRecordingGroups(steps = null) {
    return api.post('/automation/recording/groups/plan', { steps }, { timeout: 300000 })
  },
  // 把方案落成段标记：步骤一步不动，也不进动作库。
  applyRecordingGroups(groups) {
    return api.post('/automation/recording/groups/apply', { groups }, { timeout: 120000 })
  },
  // 手动成组：框选几步包成一段。
  markRecordingGroup(steps, name, desc = '') {
    return api.post('/automation/recording/groups', { steps, name, desc })
  },
  renameRecordingGroup(gid, payload) {
    return api.patch(`/automation/recording/groups/${gid}`, payload)
  },
  // 拆开分组：去标记，步骤留在原位（不是解封动作）。
  clearRecordingGroup(gid) {
    return api.delete(`/automation/recording/groups/${gid}`)
  },
  renameRecordingAction(actionId, payload) {
    return api.patch(`/automation/recording/actions/${actionId}`, payload)
  },
  deleteRecordingAction(actionId) {
    return api.delete(`/automation/recording/actions/${actionId}`)
  },
  // 展开动作卡：子步骤按这次调用的实参填好返回（不参与轮询，点开才取一次）。
  getRecordingAction(actionId, callNo = null) {
    return api.get(`/automation/recording/actions/${actionId}`,
      { params: callNo == null ? {} : { call_no: callNo } })
  },
  // 保存动作编辑：items 是动作新顺序，flow 是流程新顺序；后端一次事务完成。
  editRecordingAction(actionId, payload) {
    return api.put(`/automation/recording/actions/${actionId}/edit`, payload)
  },
  // 插入一次调用；args 缺的键会用第一次调用时的值补上。
  insertRecordingCall(actionId, afterNo = null, args = null) {
    return api.post(`/automation/recording/actions/${actionId}/calls`, { after_no: afterNo, args })
  },
  // 解封：把这一次调用还原成它包含的原始步骤（动作定义保留）。
  ungroupRecordingStep(no) {
    return api.post(`/automation/recording/steps/${no}/ungroup`)
  },
  updateRecordingCallArgs(no, args) {
    return api.patch(`/automation/recording/steps/${no}/args`, { args })
  },
  addRecordingStep(payload) {
    return api.post('/automation/recording/steps', payload)
  },
  // 录制/回放提示「此处需要等待」后一键在这步之前或之后插入固定等待步骤。
  insertRecordingWait(no, seconds = 1, position = 'before') {
    return api.post(`/automation/recording/steps/${no}/insert-wait`, { seconds, position })
  },
  // 刷新页面要后端点一次浏览器（录制中会真的刷），所以有独立接口，超时给宽一点。
  addRecordingReload(afterNo = null) {
    return api.post('/automation/recording/reload', { after_no: afterNo }, { timeout: 30000 })
  },
  // 打开页面：录制中会真的导航过去（要等 domcontentloaded），超时给宽一点。
  addRecordingGoto(url, afterNo = null) {
    return api.post('/automation/recording/steps/goto',
      { url, after_no: afterNo }, { timeout: 60000 })
  },
  // 接口请求步骤：纯数据插入，不真的发请求（发出去会改服务端数据），所以不用长超时。
  addRecordingRequest(payload) {
    return api.post('/automation/recording/steps/request', payload)
  },
  // 录制时旁听到的 xhr/fetch，面板「刚录到的请求」拉这一份。没有录制时后端返回空列表。
  getRecordingApiLog() {
    return api.get('/automation/recording/api-log', { silent: true })
  },
  // 单条请求的完整响应，给「看响应」弹窗用。列表里只带 2KB 摘要，全文按需拉。
  getRecordingApiItem(id) {
    return api.get(`/automation/recording/api-log/${id}`, { silent: true })
  },
  // 关闭浏览器步骤：只往步骤列表里加一条声明，录制中的浏览器不会被真的关掉。
  // 路径放在 /steps/ 下，和「关掉录制浏览器」的 /recording/close 区分开。
  addRecordingClose(afterNo = null) {
    return api.post('/automation/recording/steps/close', { after_no: afterNo }, { timeout: 30000 })
  },
  // 复制一条已有步骤插在它后面：断言 / 下载校验 / 提取变量重填成本高，复制比新写快。
  duplicateRecordingStep(no) {
    return api.post(`/automation/recording/steps/${no}/duplicate`)
  },
  // 后置处理：和封装同一个弹窗（同一套参数表），区别只在这次调用生成到收尾位置。
  setRecordingTeardown(steps, name, desc = '', params = []) {
    return api.post('/automation/recording/teardown', { steps, name, desc, params })
  },
  updateRecordingTeardownArgs(args) {
    return api.patch('/automation/recording/teardown', { args })
  },
  clearRecordingTeardown() {
    return api.delete('/automation/recording/teardown')
  },
  // 滑块验证：没有目标元素，只有容器选择器（可空）、重试次数、单次超时。
  // 取值：把页面上的一处文字读进变量。纯读操作，停止录制后也能加。
  addRecordingCapture(payload) {
    return api.post('/automation/recording/capture', payload)
  },
  // 两值比较的合并插入：两侧直接拾元素时，后端一次补两条提取步骤 + 一条比较。
  addRecordingCompare(payload) {
    return api.post('/automation/recording/compare', payload)
  },
  // 手动补一步「点击 / 输入」：和录制得到的步骤同构，只是不会当场执行。
  addRecordingAction(payload) {
    return api.post('/automation/recording/action', payload)
  },
  // 就地续录：no 为空表示回到「插到列表末尾」。
  setRecordingInsertAfter(no = null) {
    return api.post('/automation/recording/insert-after', { no })
  },
  addRecordingSlider(payload) {
    return api.post('/automation/recording/slider', payload, { timeout: 30000 })
  },
  // 验证码识别：验证码位置必填（拾取），输入框可空（空则从验证码附近往上找）。
  addRecordingCaptcha(payload) {
    return api.post('/automation/recording/captcha', payload, { timeout: 30000 })
  },
  // 文件资产：先传文件再插步骤。浏览器拿不到本地绝对路径，只能把字节传上来。
  uploadRecordingAsset(file) {
    const form = new FormData()
    form.append('file', file)
    // 这个实例的默认头写死了 application/json，而 axios 一旦读到 JSON 头，
    // 就会把 FormData 序列化成 JSON 字符串发出去，后端 request.files 是空的
    // （界面上表现为「没有收到文件」）。这里必须让浏览器自己带 multipart 的
    // boundary：请求级把头置空，再用 transformRequest 跳过默认的 JSON 序列化。
    return api.post('/automation/recording/assets', form, {
      timeout: 120000,
      headers: { 'Content-Type': undefined },
      transformRequest: [(data) => data],
    })
  },
  listRecordingAssets() {
    return api.get('/automation/recording/assets')
  },
  // 导入文件：target 是拾取到的按钮别名，file 是资产引用（相对工作区）。
  addRecordingUpload(payload) {
    return api.post('/automation/recording/upload', payload, { timeout: 60000 })
  },
  // 校验下载：target 是触发下载的按钮别名，expect 是校验口径。
  addRecordingDownload(payload) {
    return api.post('/automation/recording/download', payload, { timeout: 30000 })
  },
  // 在浏览器里把这一步的匹配元素全部框出来并编号，供人眼确认；index 省略就按当前选中的那个。
  // desc 是「框这一条候选」——定位详情里展开序号时要框的是那一行，不是自动挑选的那条。
  highlightRecordingStep(no, index = null, framework = null, desc = null) {
    return api.post('/automation/recording/highlight',
      { no, index, framework, desc }, { timeout: 30000 })
  },
  clearRecordingHighlight() {
    return api.post('/automation/recording/highlight/clear', {}, { timeout: 30000 })
  },
  // 用户看过框之后指定「就是这个（第 index 个匹配）」；desc 必传，index 离开候选没有意义。
  chooseRecordingTarget(no, desc, index) {
    return api.post(`/automation/recording/steps/${no}/chosen`, { desc, index }, { timeout: 30000 })
  },
  // 定位详情：采用的定位 + 此刻页面上的存在性 / 唯一性。顺带在页面上把匹配框出来。
  aiPickRecordingTarget(no, model, framework) {
    return api.post(`/automation/recording/steps/${no}/ai-pick`, { model, framework }, { timeout: 180000 })
  },
  locateRecordingStep(no, framework) {
    return api.post(`/automation/recording/steps/${no}/locate`, { framework }, { timeout: 30000 })
  },
  // 「允许降级」：这一步不再追问，生成时按最窄候选 + 录制时的序号写。
  degradeRecordingTarget(no) {
    return api.post(`/automation/recording/steps/${no}/degrade`, {}, { timeout: 30000 })
  },
  // 按下那一刻的视口截图。直接给 <img> 用，所以返回地址而不是请求。
  recordingStepShotUrl(no, shotId) {
    return `/api/automation/recording/steps/${no}/shot?v=${encodeURIComponent(shotId || '')}`
  },
  parseRecordingIntent(text, model) {
    return api.post('/automation/recording/intent', { text, model }, { timeout: 180000 })
  },
  detectRecordingWorkspace(workspacePath, python) {
    const params = { workspace_path: workspacePath }
    if (python) params.python = python
    return api.get('/automation/recording/detect', { params })
  },
  // 下载与本机 Chrome 同版本的 chromedriver 到机器级共享缓存（不动项目 tools/）。
  downloadRecordingDriver(chromeVersion) {
    return api.post('/automation/recording/driver/download',
      { chrome_version: chromeVersion || '' }, { timeout: 180000 })
  },
  // 项目画像：录制开始时后端会在后台学一份，这里只读它学到的东西。
  getRecordingMemory(workspacePath, framework) {
    const params = { workspace_path: workspacePath }
    if (framework) params.framework = framework
    return api.get('/automation/recording/memory', { params })
  },
  refreshRecordingMemory(data) {
    // 学习要读 6~8 个文件，但接口只是「排进后台」就返回，所以超时不用给长。
    return api.post('/automation/recording/memory/refresh', data, { timeout: 30000 })
  },
  forgetRecordingMemory(workspacePath) {
    return api.delete('/automation/recording/memory', { params: { workspace_path: workspacePath } })
  },
  planRecording(data) {
    // 规划只读项目，不再限制读多少文件（最长 15 分钟）；超时要跟着放宽，
    // 否则前端先断开、后端还在跑，用户会看到一条假的失败。
    return api.post('/automation/recording/plan', data, { timeout: 960000 })
  },
  // 中止正在进行的规划 / 生成：后端会 abort 会话并杀掉 serve。
  cancelRecordingEmit() {
    return api.post('/automation/recording/emit/cancel', {}, { timeout: 15000 })
  },
  generateRecording(data) {
    return api.post('/automation/recording/generate', data, { timeout: 1900000 })
  },
  // 还原这次生成里越界改动过的文件；paths 为空表示清单里的全部。
  revertRecordingBackup(backupId, paths, workspacePath) {
    return api.post(`/automation/recording/backups/${encodeURIComponent(backupId)}/revert`,
      { paths, workspace_path: workspacePath }, { timeout: 60000 })
  },
  // 回放校验要起浏览器把录制重跑一遍，10 步大概十几秒，超时给宽一点
  replayRecording(data) {
    return api.post('/automation/recording/replay', data, { timeout: 300000 })
  },
  // 调试回放窗口：开/关都走服务端，窗口是录制浏览器里另起的一个 context，
  // 这样录制页不会被导航走，也不会多记一条 new_page 步骤。
  openReplayWindow(data) {
    return api.post('/automation/recording/replay/window', data, { timeout: 40000 })
  },
  closeReplayWindow() {
    return api.post('/automation/recording/replay/window/close', {}, { timeout: 20000 })
  },
  listRecordingGenerations() {
    return api.get('/automation/recording/generations')
  },
  getRecordingGeneration(id) {
    return api.get(`/automation/recording/generations/${id}`)
  },
  // 导出这次生成写出的文件（脚本本体 + 定位资源 + 辅助库），按工作区相对路径打成 zip。
  exportRecordingGenerationPackage(id) {
    return api.get(`/automation/recording/generations/${id}/export`, { responseType: 'blob', timeout: 60000 })
  },
  commitRecordingGeneration(id, message) {
    return api.post(`/automation/recording/generations/${id}/commit`, { message })
  },
  revertRecordingGeneration(id) {
    return api.post(`/automation/recording/generations/${id}/revert`)
  },
  // 录制存档：把没录完的步骤存下来，下次接着录（浏览器和录制状态都不动）
  saveRecordingDraft(payload) {
    return api.post('/automation/recording/drafts', payload)
  },
  // 停止录制 / 去生成之前查一次「跟上一次存档比有没有改动」。只读，不落库。
  checkRecordingDraft(payload) {
    return api.post('/automation/recording/draft-state', payload)
  },
  listRecordingDrafts() {
    return api.get('/automation/recording/drafts')
  },
  getRecordingDraft(id) {
    return api.get(`/automation/recording/drafts/${id}`)
  },
  renameRecordingDraft(id, title) {
    return api.patch(`/automation/recording/drafts/${id}`, { title })
  },
  deleteRecordingDraft(id) {
    return api.delete(`/automation/recording/drafts/${id}`)
  },
  resumeRecordingDraft(id, payload = {}) {
    return api.post(`/automation/recording/drafts/${id}/resume`, payload, { timeout: 120000 })
  },
  // 录制存档的导入 / 导出：家里录、公司只跑「生成脚本」时用。
  // 导出走 blob：服务端会在 Content-Disposition 里给中文文件名，前端拿到的是二进制。
  exportRecordingDraft(id) {
    return api.get(`/automation/recording/drafts/${id}/export`, { responseType: 'blob' })
  },
  exportRecordingDrafts(ids) {
    return api.post('/automation/recording/drafts/export', { ids },
      { responseType: 'blob', timeout: 60000 })
  },
  // 只解析不落库：先让用户看清要导入什么、会动到工作区里哪些动作。
  previewRecordingDraftImport(text) {
    return api.post('/automation/recording/drafts/import/preview', { text })
  },
  // 必须带 workspace：文件里不含本机路径，而动作要并进那个工作区的动作库。
  importRecordingDraft(text, workspacePath) {
    return api.post('/automation/recording/drafts/import',
      { text, workspace_path: workspacePath }, { timeout: 120000 })
  },
  // 只载入步骤、不开浏览器：用于「去生成任务书」，步骤直接出现在录制页，生成完不用关窗口。
  loadRecordingDraft(id) {
    return api.post(`/automation/recording/drafts/${id}/load`, {}, { timeout: 60000 })
  },
  // 目录浏览（只读）：工作区路径相对 AUTOMATION_WORKSPACE_ROOT，目标文件路径相对工作区
  browseAutomationDirs(path = '') {
    return api.get('/automation/browse', { params: { path } })
  },
  browseAutomationFiles(workspace, path = '', framework = '', options = {}) {
    return api.get('/automation/browse/files', { params: { workspace, path, framework }, ...options })
  },
  // 在选择器里新建文件夹：给了 workspace 就以工作区为基准，否则以根目录为基准。
  createAutomationFolder(payload) {
    return api.post('/automation/browse/mkdir', payload)
  },

  // 自动化脚本
  getAutomationConfig(projectId) {
    return api.get('/automation/config', { params: { project_id: projectId } })
  },
  getAutomationModels(refresh = false) {
    return api.get('/automation/models', { params: refresh ? { refresh: 1 } : {} })
  },
  saveAutomationConfig(data) {
    return api.put('/automation/config', data)
  },
  generateAutomation(data) {
    return api.post('/automation/generate', data, { timeout: 1900000 })
  },
  previewAutomationCases(data) {
    return api.post('/automation/cases/preview', data)
  },
  generateAutomationFromCases(data) {
    return api.post('/automation/generate-from-cases', data, { timeout: 1900000 })
  },
  getAutomationGenerations(projectId, limit = 20) {
    return api.get('/automation/generations', { params: { project_id: projectId, limit } })
  },
  getAutomationGeneration(id, projectId) {
    return api.get(`/automation/generations/${id}`, { params: { project_id: projectId } })
  },
  getAutomationGenerationEvents(id, projectId, after = 0) {
    return api.get(`/automation/generations/${id}/events`, { params: { project_id: projectId, after } })
  },
  cancelAutomationGeneration(id, projectId) {
    return api.post(`/automation/generations/${id}/cancel`, null, { params: { project_id: projectId } })
  },
  retryAutomationGeneration(id, projectId) {
    return api.post(`/automation/generations/${id}/retry`, null, { params: { project_id: projectId }, timeout: 1900000 })
  },
  getAutomationArtifacts(id, projectId, kind) {
    return api.get(`/automation/generations/${id}/artifacts`, { params: { project_id: projectId, kind } })
  },
  getAutomationArtifact(id, projectId, path) {
    return api.get(`/automation/generations/${id}/artifact`, { params: { project_id: projectId, path } })
  },
  commitAutomationGeneration(id, projectId, message) {
    return api.post(`/automation/generations/${id}/commit`, { message }, { params: { project_id: projectId } })
  },
  revertAutomationGeneration(id, projectId, force = false) {
    return api.post(`/automation/generations/${id}/revert`, { force }, { params: { project_id: projectId } })
  },
  downloadAutomationGeneration(id, projectId) {
    return api.get(`/automation/generations/${id}/download`, { params: { project_id: projectId }, responseType: 'blob' })
  }
 }
