# AutoCase 项目地图

AI 驱动的测试用例自动生成平台。从设计图/文档识别功能模块、生成测试用例、审批、导出 XMind；并提供两条自动化脚本生成路径（浏览器录制生成、OpenCode Agent 生成）以及脚本执行与调试。

## 技术栈

- 后端：Flask 3.0 + SQLAlchemy + SQLite，启动入口 `backend/run.py`
- 前端：Vue 3 + Vite + Element Plus + Pinia + Vue Router + Axios
- AI 调用：统一经由 OpenCode 的 HTTP serve（`-p` 起本地服务），模型/provider 由 `opencode.models.json` 配置
- 脚本生成目标框架：Playwright TypeScript、Robot Framework
- 打包：`tools/build_portable.py` 产出免安装版

## 顶层目录

| 路径 | 内容 |
|---|---|
| `backend/` | Flask 后端：`app/`（应用代码）、`run.py`、`generate_xmind.js`、测试脚本 |
| `frontend/` | Vue 前端：`src/`、Vite 配置 |
| `storage/` | 运行期文件：`uploads/` 上传件、`exports/` 导出件、`automation_controls/` 取消标记 |
| `docs/` | 设计/实验文档与界面截图 |
| `.opencode/prompts/` | 各 agent 的 system prompt（planner / generator / healer / recording-*） |
| `opencode.json` | OpenCode 基础配置：MCP、agent 定义、prompt 文件引用 |
| `opencode.models.json` | provider / model / 密钥 / 默认模型的本地配置（gitignore） |
| `opencode.runtime.json` | 由配置合并生成的运行时 OpenCode 配置 |
| `tools/` | 打包与 UI 验证辅助脚本 |

## 后端模块地图（`backend/app/`）

| 模块 | 位置 | 职责 |
|---|---|---|
| 应用装配 | `__init__.py` | `create_app()`：加载配置、初始化 DB、收尾中断任务、注册 10 个蓝图、`_mount_frontend()` 托管打包版前端 |
| 配置 | `config.py` | 目录、超时、上传格式等全局常量；读取项目根 `.env` |
| 数据层 | `models/database.py` | `db` 实例、`init_db()`、`migrate_db()` 裸 SQL 补列 |
| 路由 | `routes/` | 10 个蓝图，统一前缀 `/api`（见下表） |
| 服务 | `services/` | 用例生成、模型配置、脚本生成/执行、录制子系统 |
| 工具 | `utils/` | 提示词模板、文档抽取、用例 Markdown 解析、检索器、校验 |

### 路由蓝图（`__init__.py:143-163`）

| 蓝图 | 文件 | 主要接口 |
|---|---|---|
| `upload_bp` | `routes/upload.py` | `/upload`、`/images/<f>`、`/documents/<f>/content` |
| `testcase_bp` | `routes/testcase.py` | `/projects`、`/analyze-*`、`/generate*`、`/cases*`、`/pending-modules*` |
| `export_bp` | `routes/export.py` | `/export`（XMind）、`/download/<f>` |
| `models_bp` | `routes/models.py` | `/models`、`/models/providers*`、`/models/default`、`/models/healer`、`/models/slider`、`/models/test` |
| `sprint_bp` | `routes/sprint.py` | `/sprints` CRUD |
| `knowledge_bp` | `routes/knowledge.py` | `/knowledge/upload`、`/knowledge/files` |
| `automation_bp` | `routes/automation.py` | `/automation/generate`、`/generations*`、`/automation/config` |
| `recording_bp` | `routes/recording.py` | `/automation/recording/*`（录制/规划/生成/草稿/回放/调试） |
| `testrun_bp` | `routes/testrun.py` | `/automation/testrun/*`（运行/调试/诊断/源码/窗口） |
| `browse_bp` | `routes/browse.py` | `/automation/browse*`（工作区与目标文件浏览） |

### 核心服务

| 文件 | 职责 |
|---|---|
| `services/case_generator.py` | 拆模块 / 生成用例，提示词编排、分批、会话续用、降级重试、历史用例去重注入 |
| `services/models_config.py` | provider/model 配置 CRUD、默认/healer/slider 模型引用、连通测试、生成运行时配置 |
| `services/oc_text.py` | `TextWorker`：常驻 OpenCode 会话执行单次文本/图片问答，`ask()` / `ask_json()` |
| `services/opencode_runner.py` | `OpenCodeRunner`：管理 serve 进程、SSE 事件、阶段派发、工作区守卫、commit/revert |
| `services/session_pool.py` | 首页"分析→用户改→生成"之间挂起的会话令牌池（TTL 2h，上限 20） |
| `services/xmind_builder.py` | 按 模块→测试点→用例 分组，调用 `generate_xmind.js` 输出 XMind |
| `services/automation_generator.py` | 早期直生成路径的辅助逻辑（工作区解析等） |
| `services/debug_dock.py` / `debug_panel.py` | 调试时把浏览器与调试栏拼接为左右窗口，管理无壳工具窗 |

### 录制子系统 `services/recording/`（约 49 个模块）

| 分组 | 关键文件 | 职责 |
|---|---|---|
| 会话与采集 | `session.py`、`recorder.js`、`yieldpoint.py` | 注入页面脚本采集操作事件，维护 `RecordingSession`，产出 IR 步骤 |
| IR 与定位 | `ir.py`、`locators.py`、`locator_vars.py` | 步骤 schema、定位候选构建与排序、定位变量抽取 |
| 结构整理 | `actions.py`、`grouping.py`、`naming.py`、`intent.py` | 动作封装、AI 分组、命名、自然语言断言解析 |
| 项目画像 | `memory.py`、`projectmap.py` | 后台学习项目写法/地图并注入生成提示词 |
| 特殊交互 | `captcha.py`、`slider.py`、`files.py`、`table_probe.py` | 验证码、滑块、上传下载、表格解析及其代码模板 |
| 脚本生成 | `emit.py`、`emit_session.py`、`spec_render.py`、`guard.py`、`toolchain.py` | 规划任务书 → LLM 写脚本 → 静态/真跑校验 → 越界文件报告 |
| 回放与自愈 | `replay.py`、`debug.py`、`healer.py`、`llm_healer.py`、`verify.py` | 解释执行 IR、逐步调试、定位自愈、断言验证、HTML 报告 |
| 草稿存档 | `drafts.py`、`draft_io.py`、`records.py` | 草稿落库、JSON/zip 导入导出、生成记录与回滚 |
| 脚本执行调试 | `runner.py`、`rundebug.py`、`RfDebugListener.py`、`debug_analysis.py` | 执行生成脚本、步骤级断点、源码改写回滚、AI 失败分析 |

## 数据模型（`backend/app/models/`，12 张表）

| 表 | 文件 | 内容 |
|---|---|---|
| `projects` / `sprints` | `project.py` / `sprint.py` | 项目与迭代 |
| `images` | `image.py` | 上传的原型图与文档 |
| `testcases` | `testcase.py` | 用例正文（模块/测试点/步骤/预期/类型/状态） |
| `pending_modules` | `pending_module.py` | 待审模块及生成配置 |
| `knowledge_files` | `knowledge_file.py` | 知识库文档与抽取文本 |
| `automation_configs` / `automation_generations` | `automation.py` | Agent 配置与任务记录（阶段/事件/产物/提交） |
| `project_memories` | `project_memory.py` | 工作区项目画像与地图缓存 |
| `recording_drafts` / `recording_generations` | `recording_draft.py` / `recording_generation.py` | 录制草稿与生成记录 |
| `test_runs` | `test_run.py` | 脚本执行记录（结果、诊断、产物） |

## 前端模块地图（`frontend/src/`）

### 路由与页面（`router/index.js`）

| 路径 | 组件 | 职责 |
|---|---|---|
| `/` | `views/Upload.vue` | 上传原型图/文档/知识库、审核模块、生成用例；自动化工作台入口 |
| `/cases` | `views/CaseList.vue` | 用例筛选、查看、审批、批量删除、导出 XMind |
| `/modules` | `views/ModuleList.vue` | 审核 AI 模块、勾选模块生成用例 |
| `/settings` | `views/Settings.vue` | provider/model 管理与连通测试、项目/迭代管理 |
| `/scripts` | `views/Scripts.vue` | 按需求或按用例发起 Agent 脚本任务 |
| `/scripts/records` | `views/AutomationRecords.vue` | Agent 任务列表、状态、ZIP 下载 |
| `/scripts/generations/:id` | `views/AutomationGenerationDetail.vue` | 任务详情：日志、阶段、产物、提交/撤回/取消 |
| `/recording` | `views/Recording.vue` | 浏览器录制工作台：步骤编辑、定位、断言、规划、生成 |
| `/recording/replay` | `views/ReplayDebug.vue` | 录制 IR 的回放调试与自愈 |
| `/recording/records` | `views/RecordingRecords.vue` | 录制存档、生成记录、JSON 导入导出 |
| `/recording/runs` | `views/TestRuns.vue` | 执行用例、报告、失败截图、AI 诊断、代码视图 |
| `/testrun/debug` | `views/RunDebug.vue` | 生成脚本的逐步调试、断点、就地改脚本 |

### 其他前端模块

| 路径 | 职责 |
|---|---|
| `api/index.js` | 单 axios 实例（baseURL `/api`），按 14 组封装全部后端接口 |
| `stores/caseStore.js` | Pinia 用例状态定义 |
| `components/` | 复用组件：接口步骤、用例/模块字段、代码视图、模型参数、路径选择、响应查看、步骤插入菜单 |
| `composables/useBoot.js`、`useTheme.js` | 启动幕与主题切换 |
| `styles/` | 设计变量、按钮/表单/列表/弹窗/动效样式 |
| `vite.config.js` | dev server 5173，`/api` 代理到后端 5000 |

## 主链路

```
用例生成：上传 → analyze-session → 审核模块 → generate-session → 审批 → 导出 XMind
录制生成：录制操作 → IR → /plan 任务书 → /generate 脚本 → 回放/自愈 → 草稿存档
Agent 生成：自然语言需求 → planner → generator → healer → 脚本 → 提交/ZIP
脚本执行：选用例 → 运行/调试执行 → 报告/截图 → AI 诊断 → 源码改写
```

前后端协作：长超时 axios + 游标轮询事件 + 快照轮询状态 + MJPEG 图片流 + Win32 无壳工具窗。

## 关键文件速查

| 想改什么 | 去哪里 |
|---|---|
| 模型列表 / 密钥 / 默认模型 | `services/models_config.py`、`routes/models.py` |
| AI 请求体 / 图片处理 | `services/oc_text.py` |
| 拆模块 / 生成提示词 | `services/case_generator.py`、`utils/prompt_templates.py` |
| 用例审批状态流转 | `routes/testcase.py` |
| XMind 结构 | `services/xmind_builder.py`、`backend/generate_xmind.js` |
| 录制采集与 IR | `services/recording/session.py`、`ir.py`、`locators.py` |
| 录制脚本生成 | `services/recording/emit.py`、`emit_session.py` |
| 录制草稿导入导出 | `services/recording/draft_io.py` |
| Agent 阶段派发 | `services/opencode_runner.py`、`routes/automation.py` |
| 脚本执行与断点调试 | `services/recording/runner.py`、`routes/testrun.py` |
| 前端页面与接口 | `frontend/src/router/index.js`、`frontend/src/api/index.js` |
