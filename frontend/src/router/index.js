import { createRouter, createWebHistory } from 'vue-router'
// 路由级懒加载。之前这 12 个视图全是静态 import：面板窗口只要 /recording 一个页面，
// 却要先把 Upload / CaseList / Settings 等全部下载解析一遍，加上 10k 行的 Recording.vue
// 一起压在首屏 —— 实测挂载后有一个 1.1s 的长任务，启动幕的描边动画就卡在那一帧。
// 拆开之后每个窗口只解析自己那一页，面板首屏的长任务降到 100ms 级。
const Upload = () => import('../views/Upload.vue')
const CaseList = () => import('../views/CaseList.vue')
const ModuleList = () => import('../views/ModuleList.vue')
const Settings = () => import('../views/Settings.vue')
const Scripts = () => import('../views/Scripts.vue')
const AutomationGenerationDetail = () => import('../views/AutomationGenerationDetail.vue')
const AutomationRecords = () => import('../views/AutomationRecords.vue')
const Recording = () => import('../views/Recording.vue')
const AiOperatorPanel = () => import('../views/AiOperatorPanel.vue')
const ReplayDebug = () => import('../views/ReplayDebug.vue')
const RecordingRecords = () => import('../views/RecordingRecords.vue')
const TestRuns = () => import('../views/TestRuns.vue')
const RunDebug = () => import('../views/RunDebug.vue')

const routes = [
  {
    path: '/',
    name: 'Upload',
    component: Upload
  },
  {
    path: '/cases',
    name: 'CaseList',
    component: CaseList
  },
  {
    path: '/modules',
    name: 'ModuleList',
    component: ModuleList
  },
  {
    path: '/settings',
    name: 'Settings',
    component: Settings
  },
  {
    path: '/scripts',
    name: 'Scripts',
    component: Scripts
  },
  {
    path: '/scripts/records',
    name: 'AutomationRecords',
    component: AutomationRecords
  },
  {
    path: '/scripts/generations/:id',
    name: 'AutomationGenerationDetail',
    component: AutomationGenerationDetail
  },
  {
    path: '/recording',
    name: 'Recording',
    component: Recording
  },
  {
    // AI 执行用例的步骤面板：后端用 --app 窗口打开，默认收起成右侧把手。
    path: '/ai-operator-panel',
    name: 'AiOperatorPanel',
    component: AiOperatorPanel
  },
  {
    path: '/recording/replay',
    name: 'RecordingReplay',
    component: ReplayDebug
  },
  {
    path: '/recording/records',
    name: 'RecordingRecords',
    component: RecordingRecords
  },
  {
    path: '/recording/runs',
    name: 'TestRuns',
    component: TestRuns
  },
  {
    path: '/testrun/debug',
    name: 'RunDebug',
    component: RunDebug
  },
  // 调试浮窗：同一个调试记录的紧凑遥控页，由调试页 window.open 出来。
  // 带 panel=1 复用全屏工作区的样式（去掉顶栏和页面留白）。
  {
    path: '/:pathMatch(.*)*',
    redirect: '/'
  }
]

const router = createRouter({
  history: createWebHistory(),
  routes,
  // 换页回到顶部：内容区比视口长的时候，从长列表跳到短页面会停在半空，
  // 新页面淡入后看到的第一屏是空白。前进/后退仍由浏览器恢复原位置。
  scrollBehavior(to, from, savedPosition) {
    return savedPosition || { top: 0 }
  }
})

export default router
