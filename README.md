<div align="center">

# AutoCase

**把 AI 融进测试日常的自动化工作台**

从一张设计图到一套测试用例，从录制操作到可执行脚本，再到失败自愈与诊断——让 AI 承担重复的生成、定位、编写与修复，测试人员专注在判断与决策上。

**AI 用例生成** · **AI 自动选定位** · **AI 生成脚本** · **AI 自愈修复** · **AI 失败诊断**

[![Vue 3](https://img.shields.io/badge/Vue-3-42b883?style=flat-square&logo=vuedotjs&logoColor=white)](https://vuejs.org/)
[![Vite 5](https://img.shields.io/badge/Vite-5-646CFF?style=flat-square&logo=vite&logoColor=white)](https://vitejs.dev/)
[![Flask 3](https://img.shields.io/badge/Flask-3-000000?style=flat-square&logo=flask&logoColor=white)](https://flask.palletsprojects.com/)
[![Python 3.9+](https://img.shields.io/badge/Python-3.9%2B-3776AB?style=flat-square&logo=python&logoColor=white)](https://www.python.org/)
[![Playwright](https://img.shields.io/badge/Playwright-2EAD33?style=flat-square&logo=playwright&logoColor=white)](https://playwright.dev/)
[![Robot Framework](https://img.shields.io/badge/Robot%20Framework-000000?style=flat-square&logo=robotframework&logoColor=white)](https://robotframework.org/)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow?style=flat-square)](./LICENSE)

[核心能力](#核心能力) · [界面预览](#界面预览) · [快速开始](#快速开始) · [使用流程](#使用流程) · [架构设计](#架构设计) · [开发与测试](#开发与测试)

</div>

---

## 项目简介

AutoCase 的核心亮点，是把 AI 深度融入测试人员的日常工作，而不是在流程旁边挂一个聊天框：从用例生成、元素定位、脚本编写到失败修复与分析，AI 都实际参与其中，把「想测什么」到「脚本稳定跑起来」串成一条闭环：

- **AI 用例生成**：上传 Figma 设计图、界面截图或需求文档，AI 识别功能模块与交互元素并生成带类型、优先级、步骤和预期的结构化测试用例，审核后导出 XMind。
- **AI 自动选定位**：录制时收集多组元素定位候选，由 AI 挑选更稳定、可读的一条；页面变化导致定位失效时，可触发自愈修复。
- **AI 生成脚本**：在真实浏览器中录制操作即可生成 Playwright / Robot Framework 脚本；也可以直接用自然语言描述测试需求，由 Agent 制定计划、编写脚本并试跑校验。
- **AI 自愈修复**：回放或执行失败后，AI 结合失败步骤、页面状态与定位候选自动修复脚本，最多进行 3 轮，尽量把「挂掉的脚本」救回可运行状态。
- **AI 失败诊断**：结合出错代码上下文、文件导入 / 变量、工作区关键字检索与运行时报错，给出原因和可执行的改法，而不是泛泛而谈。
- **调试也留在工作台里**：拼接式调试窗、关键字级断点、单步与进入 / 跳出，加上失败现场的就地改脚本和重跑，让定位问题不必在多个工具间来回切换。

后端采用 Flask + SQLite，前端为 Vue 3 + Vite + Element Plus，数据与密钥都留在本机；同时提供免安装的便携打包，方便交付到没有开发环境的机器。

## 核心能力

### 测试用例生成

- **多模态输入**：支持拖拽或粘贴上传 Figma 设计图、界面截图、需求文档（PNG / JPG / WebP / DOCX / DOC / MD），可在原型图与文档两种模式间切换。
- **模块识别与人工把关**：先分析页面模块、功能点与交互元素，人工审核、增删模块后再生成用例，避免一次性产出大量不可用内容。
- **结构化用例**：按「模块 → 测试点 → 用例」组织，区分功能测试、UI 交互测试、边界值测试、异常场景测试，带 P0–P2 优先级、前置条件、操作步骤与预期结果。
- **审批流转**：待审 → 通过 / 驳回，支持在线编辑、批量删除与重新生成。
- **XMind 导出**：一键导出所有或已通过用例为思维导图，层级与页面结构一致。
- **多模型可配**：支持 DeepSeek、Kimi、豆包（Volcengine）及任意 OpenAI 兼容接口；可在设置页管理多套配置、视觉能力开关与默认 / 修复模型，并测试连通性。

### 自动化脚本生成

**路线一：浏览器录制**

- 在真实浏览器里操作即可采集步骤，记录元素定位候选与截图；定位可逐条确认，失败时按录制时定位降级。
- 支持断言、等待、参数化、文件上传下载、表格、滑块、验证码等常见交互。
- 步骤支持分组、AI 分组命名、动作抽取与复用；工作区动作库保存在 `.autocase/actions.json`。
- 生成前先结合工作区项目画像输出「规划任务书」，再按框架生成 **Playwright TypeScript** 或 **Robot Framework** 脚本；生成后做静态校验与真实回放验证，失败可进入自愈。
- 回放调试页可逐步执行、单步、重试与定位修复；草稿支持单份 JSON 导出、多份 zip 导入导出，方便换机继续生成。

**路线二：Agent 生成**

- 用自然语言描述测试需求，Agent 按 `planner → generator → healer` 编排执行：探索页面并生成计划、实际操作并编写脚本、首次试跑、失败分析与修复（最多 3 轮）。
- 任务详情页实时查看计划文档、最终脚本、阶段日志与 healer 修复记录。
- 产物按批次写入工作区 `autocase/runs/<run_key>/`，保持未提交状态；可只提交本次变更文件的本地 commit，也支持撤回、回滚与 ZIP 下载，不会自动 push。

### 执行与调试

- **用例执行**：选择工作区与用例运行，保留报告、失败截图与执行记录；兼容 Robot Framework 与 `@playwright/test` 工作区。
- **AI 失败诊断**：分析时向模型提供报错原文、出错代码行与上下文、文件导入 / 变量 / Settings 段、工作区关键字定义与调用检索、依赖库运行时能否加载等事实，输出失败原因与可执行改法。
- **逐步调试**：支持关键字级断点、暂停 / 继续、单步，以及「进入 / 跳出」用户关键字内部；暂停条提供「走一步 / 进入 / 跳出 / 继续」，面包屑显示当前步骤与内部调用层级。
- **拼接式调试窗**：Windows 下把被测浏览器（默认 62%）与调试栏（38%）左右拼接；运行中自动收成 44px 竖轨把宽度让给浏览器，遇到暂停、断点、失败或异常自动展开。步骤栏可一键展开显示关键字全名，并记住偏好；长行软换行、去公共缩进，尽量把宽度留给代码。
- **就地修改与重跑**：源码可在调试栏内直接编辑保存并「重新开始」；AI 分析可引用当前失败现场。
- **收尾与兜底**：调试超时上限 30 分钟，暂停 / 断点 / 失败等待不计时；正常完成、手动停止、超时会自动关闭调试栏，断言失败保留现场；任何退出路径都会写入终态，不会停在「运行中」。

### 工程与交付

- **本地优先**：Flask 3 + SQLAlchemy + SQLite，无外部数据库依赖；上传件、导出件、执行产物统一落在 `storage/`。
- **便携打包**：一条命令产出免安装目录或 zip，目标机器不需要安装 Python / Node。
- **可回归的测试**：录制与调试子系统配有并行测试运行器，支持按耗时分层、按文件过滤与失败重试。

## 界面预览

以下截图来自当前开发版本（截图中的内网地址已做模糊处理）。

<p align="center">
  <img src="screenshots/home.png" alt="首页：上传原型图并配置生成参数" width="49%">
  <img src="screenshots/cases.png" alt="用例审批：左侧原型图，右侧测试步骤与预期结果" width="49%">
</p>
<p align="center">
  <sub>左：首页，上传设计图 / 文档并选择项目与模型；右：用例审批，对照原型逐条核对步骤与预期</sub>
</p>

<p align="center">
  <img src="screenshots/recording-records.png" alt="录制记录：录制草稿列表与步骤明细" width="49%">
  <img src="screenshots/run-report.png" alt="执行报告：失败明细、步骤耗时与 AI 分析入口" width="49%">
</p>
<p align="center">
  <sub>左：录制记录，查看录制草稿与步骤明细；右：执行报告，失败步骤、截图与 AI 分析入口</sub>
</p>

<p align="center">
  <img src="screenshots/debug.png" alt="逐步调试页：失败横幅、代码行与步骤列表" width="49%">
  <img src="screenshots/debug-dock.png" alt="拼接式调试栏：窄轨步骤列表与代码区" width="49%">
</p>
<p align="center">
  <sub>左：逐步调试页，失败横幅与源码定位；右：拼接式调试栏，窄轨步骤 + 代码区</sub>
</p>

## 快速开始

### 环境要求

| 组件 | 要求 |
|---|---|
| Python | 3.9 及以上（当前开发环境 3.9） |
| Node.js | 18 及以上（Vite 5 要求；当前开发环境 22） |
| 浏览器 | Chrome 或 Edge（录制、回放与调试需要） |
| OpenCode CLI | 可选；使用 Agent 脚本生成 / AI 能力时需要，通过 `OPENCODE_BIN` 指定 |
| 操作系统 | Windows 10 / 11 推荐；调试栏窗口拼接基于 Win32，为 Windows 特性 |

### 1. 启动后端

```bash
# 在项目根目录创建并激活虚拟环境
python -m venv .venv
# Windows
.venv\Scripts\activate
# Linux / macOS
source .venv/bin/activate

# 安装依赖
cd backend
pip install -r requirements.txt

# 准备环境变量（可选，默认值和示例见下文「配置说明」）
cd ..
copy .env.example .env          # Linux / macOS: cp .env.example .env

# 启动服务
cd backend
python run.py
```

后端默认运行在 `http://localhost:5000`。开发模式下没有开启热重载，修改后端代码后需要重启进程。

### 2. 启动前端

```bash
cd frontend
npm install
npm run dev
```

前端默认运行在 `http://localhost:5173`，`/api` 请求由 Vite 代理到后端 5000 端口。

### 3. 首次配置

1. 打开 `http://localhost:5173/settings`，在模型设置中添加服务商配置（API Key、Base URL、模型名、温度、最大 Token、是否支持视觉），并测试连通性。
2. 如使用脚本生成、录制生成或 Agent 能力，在设置中指定可访问的 Playwright 工作区，并确保其位于 `AUTOMATION_WORKSPACE_ROOT` 之内。
3. 工作区需要是一个可运行的测试项目：
   - Playwright 项目：包含 `package.json` 与 `@playwright/test` 依赖；
   - Robot Framework 项目：包含 `.robot` 用例与对应资源文件、库。
4. 如使用 Agent 生成，确认 `OPENCODE_BIN` 指向可执行文件；模型密钥保存在本地 `opencode.models.json`（已加入 `.gitignore`，不会入库）。

## 使用流程

### 1. 从设计图到测试用例

```text
创建项目 / 迭代 → 上传设计图或文档 → AI 分析模块 → 人工审核模块
→ 选择用例类型与数量 → 生成用例 → 审批 / 编辑 → 导出 XMind
```

- 首页支持原型图模式和文档模式；可开启关联分析，多张图结合上下文理解页面流转。
- 生成时可按模块设置用例类型（功能 / UI 交互 / 边界值 / 异常）和数量，结果进入待审列表。
- 用例列表可按项目、迭代筛选，支持查看、编辑、批量删除、审批通过 / 驳回以及导出 XMind。

### 2. 从浏览器录制到脚本

```text
打开录制 → 在浏览器中操作 → 确认元素定位 → 插入断言 / 调整步骤
→ 分组与动作复用 → 生成规划任务书 → 按工作区框架生成脚本 → 回放校验 / 自愈
```

- 录制过程中会自动打开右侧编排面板；每一步都保留原始定位候选，可切换或降级。
- 生成的目标框架取决于所选工作区的配置，可输出 Playwright TypeScript 或 Robot Framework 脚本。
- 生成失败或回放失败时，可在回放调试页查看差异、重试或让 healer 修复；草稿与生成记录在「录制记录」页管理。

### 3. 从自然语言需求到脚本（Agent）

```text
填写测试需求 → planner 探索并输出计划 → generator 操作页面并生成脚本
→ healer 首次运行 → 失败分析与修复（最多 3 轮）→ 查看 / 提交 / 下载产物
```

- 适合「没有现成用例、只想让 Agent 把某条流程跑通」的场景，脚本直接产出到工作区的 `autocase/runs/<run_key>/`。
- 任务完成后可以在详情页只提交本次新增 / 修改的文件，支持撤回与回滚。

### 4. 执行与调试

1. 在「执行用例」页选择工作区、用例并运行，查看执行结果、失败截图与日志。
2. 失败后可查看 AI 诊断；需要逐步定位时进入调试模式：
   - 左侧步骤栏点步骤序号或行号下断点；
   - 暂停条支持「走一步 / 进入 / 跳出 / 继续」，其中「进入」可下钻到用户关键字内部；
   - 在调试栏内直接修改源码并保存，点击「重新开始」重跑当前用例；
   - 点击「AI 分析」获取结合当前现场的失败原因与建议。
3. 调试窗口会在运行中自动收起，异常 / 暂停时自动展开；用例正常完成、手动停止或超时后自动关闭调试栏并退出拼接。

## 配置说明

### 环境变量

复制 `.env.example` 为 `.env` 后按需修改；完整默认值见 `backend/app/config.py`。

| 变量 | 默认值 | 说明 |
|---|---|---|
| `AUTOMATION_WORKSPACE_ROOT` | `storage/automation_workspaces` | 允许访问的工作区根目录；执行与生成的工作区必须位于其下 |
| `OPENCODE_BIN` | `opencode` | OpenCode 可执行文件名 / 路径，Agent 生成与部分 AI 能力需要 |
| `OPENCODE_CONFIG` | 空 | OpenCode 配置文件路径；留空时使用项目生成的运行时配置 |
| `OPENCODE_TIMEOUT` | `3600` | 单次 Agent 任务超时（秒） |
| `OPENCODE_PURE` | `false` | 诊断用：跳过外部插件 / MCP |
| `OPENCODE_SERVE_HOST` / `OPENCODE_SERVE_PORT` | `127.0.0.1` / `0` | 本地 OpenCode serve 地址；端口 0 表示每次自动选空闲端口 |
| `DATABASE_URL` | `sqlite:///storage/app.db` | 数据库连接串；默认使用本地 SQLite |
| `TEST_RUN_FOLDER` | `storage/test-runs` | 执行产物目录（报告、截图、`output.xml` 等） |
| `TEST_RUN_KEEP` | `20` | 最多保留最近多少次执行的产物 |
| `PORT` / `FLASK_DEBUG` | `5000` / `false` | 后端监听端口与 Flask debug 开关 |
| `SECRET_KEY` | 开发默认值 | 会话签名密钥，生产或多人环境请覆盖 |

### 模型与服务商

模型配置推荐在页面内完成：`设置 → 模型配置`。支持的服务商类型包括：

- DeepSeek：<https://platform.deepseek.com/>
- Kimi（Moonshot）：<https://platform.moonshot.cn/>
- 豆包（Volcengine）：<https://console.volcengine.com/>
- 通用 OpenAI 兼容接口：任何兼容 Chat Completions 的服务

模型配置写入本地 `opencode.models.json`，运行时配置写入 `opencode.runtime.json`；两者都已加入 `.gitignore`。`DEEPSEEK_API_KEY`、`GLM_API_KEY` 等旧环境变量仍可被兼容读取，但推荐使用页面配置。

### 数据与产物

| 路径 | 内容 |
|---|---|
| `storage/app.db` | 项目、迭代、用例、录制草稿、生成记录、执行记录等 |
| `storage/uploads/`、`storage/exports/` | 上传的原图 / 文档，导出的 XMind、ZIP 等 |
| `storage/test-runs/` | 每次脚本执行的报告、截图、`output.xml`、调试状态与 AI 分析 |
| `storage/recording-replays/` | 回放调试产物 |
| 工作区 `.autocase/actions.json` | 录制动作库（动作定义随工作区走） |

## 架构设计

### 技术栈

| 层 | 选型 |
|---|---|
| 前端 | Vue 3、Vite 5、Element Plus、Pinia、Vue Router、Axios、highlight.js |
| 后端 | Flask 3、Flask-SQLAlchemy / SQLAlchemy 2、SQLite、python-dotenv |
| AI 编排 | OpenCode serve（SSE 事件流）、`TextWorker` 常驻会话、统一模型配置 |
| 脚本运行时 | Playwright（TypeScript）、Robot Framework |
| 桌面能力 | Win32 无边框工具窗、窗口拼接与位置守护（Windows） |
| 打包 | `tools/build_portable.py`（复制解释器 + 前端 dist + OpenCode） |

### 模块关系

```text
┌───────────────────────────── Vue 3 前端 ─────────────────────────────┐
│ 上传 / 用例 / 模块 / 设置    录制编排 / 回放 / 执行 / 逐步调试       │
└───────────────────────────────┬──────────────────────────────────────┘
                                │ /api
┌───────────────────────────── Flask 后端 ─────────────────────────────┐
│ 路由蓝图：upload · testcase · export · models · sprint · knowledge   │
│          automation · recording · testrun · browse                   │
│                                                                      │
│ 用例生成       CaseGenerator → 文档抽取 / 提示词 / 会话池 / 模型      │
│ 录制子系统     采集 → IR → 定位 → 规划任务书 → 生成 → 校验 / 回放    │
│ Agent 生成     OpenCodeRunner → planner / generator / healer         │
│ 执行与调试     Runner → Robot / Playwright → 产物 → 调试监听 / 诊断  │
│ 桌面集成       debug_dock / debug_panel（Win32 窗口拼接与无边框窗）  │
└───────────────┬────────────────────────────┬─────────────────────────┘
                │                            │
        SQLite（storage/app.db）     工作区脚本 / .autocase / 执行产物
```

几条贯穿项目的设计取舍：

- **AI 只产出建议与文件，不直接改库**：生成内容先落到工作区或草稿，提交、撤回由用户触发，降低模型误操作的影响面。
- **录制的操作与定位分离**：步骤保存为 IR，定位候选独立维护；生成脚本时按目标工作区框架渲染，便于定位自愈和跨框架复用。
- **调试现场优先**：失败时保留浏览器现场与源码上下文；AI 分析的材料以可验证的事实为主（文件、报错、导入、库加载状态），避免凭空猜测。
- **本地化与可迁移**：默认 SQLite + 本地文件；便携包内置运行时与前端构建产物，并自动修正历史路径。

## 项目结构

```text
Auto_case/
├── backend/
│   ├── app/
│   │   ├── models/                 # 数据表：项目 / 迭代 / 用例 / 录制草稿 / 执行记录等
│   │   ├── routes/                 # 10 个 API 蓝图（见上）
│   │   ├── services/
│   │   │   ├── recording/          # 录制、定位、IR、生成、回放、执行与调试（约 49 个模块）
│   │   │   ├── case_generator.py   # 用例拆分与生成
│   │   │   ├── models_config.py    # 模型配置与运行时配置生成
│   │   │   ├── opencode_runner.py  # Agent 阶段调度与事件流
│   │   │   ├── debug_dock.py       # 调试窗拼接
│   │   │   ├── debug_panel.py      # 调试栏无边框窗口
│   │   │   └── xmind_builder.py    # XMind 导出
│   │   └── utils/                  # 提示词模板、文档抽取、用例解析、校验
│   ├── run.py                      # 后端入口
│   ├── run_tests.py                # 录制 / 调试测试并行运行器
│   ├── test_*.py                   # 单元 / 接口 / 集成测试
│   └── requirements.txt
├── frontend/
│   ├── src/
│   │   ├── views/                  # 13 个页面：Upload / CaseList / Recording / RunDebug 等
│   │   ├── components/             # 复用组件（代码视图、字段、路径选择等）
│   │   ├── api/                    # Axios 接口封装
│   │   ├── router/                 # 路由（懒加载）
│   │   ├── stores/                 # Pinia 状态
│   │   └── styles/                 # 设计变量与通用样式
│   ├── index.html
│   └── package.json
├── tools/
│   ├── build_portable.py           # 便携版打包
│   └── portable/                   # 便携版启动器与说明模板
├── docs/                           # 专题设计与验证记录
├── .opencode/prompts/              # 各 Agent 的 system prompt
├── opencode.json                   # Agent / MCP / 工具定义
├── opencode.models.json            # 本地模型与密钥（gitignore）
├── screenshots/                    # README 截图
├── storage/                        # 运行期数据与产物（默认 gitignore）
├── .env.example
└── README.md
```

## 开发与测试

### 后端测试

录制与调试相关测试使用并行运行器（每个文件独立进程，测试内自带临时数据库与随机端口）：

```bash
cd backend
../.venv/Scripts/python.exe run_tests.py --fast -j 4     # 快速子集（不含浏览器 / 子进程）
../.venv/Scripts/python.exe run_tests.py --slow          # 涉及 Playwright / Robot 子进程的用例
../.venv/Scripts/python.exe run_tests.py -k runner       # 按文件名过滤
../.venv/Scripts/python.exe run_tests.py --list          # 查看分组
../.venv/Scripts/python.exe -m unittest test_recording_runner -v   # 单文件调试
```

其余 `backend/test_*.py` 也可直接用 `python -m unittest <模块名>` 运行。测试运行器支持耗时缓存、`--changed` 只跑改动相关文件以及 `--retry` 失败重试。

### 前端构建

```bash
cd frontend
npm run build
```

构建产物位于 `frontend/dist/`；当该目录存在时，后端会把它挂到同一端口（`create_app` 中的 `_mount_frontend`），无需单独启动静态服务器。

### 开发约定

- 后端默认不热重载，修改 `backend/app` 后需重启 `run.py`；前端 dev server 支持 HMR。
- 新增页面时同步更新 `frontend/src/router/index.js` 与 `api/index.js`；后端按领域拆分蓝图，路由层保持薄。
- 新增自动化相关测试优先放到 `backend/test_recording_*.py`，以便被并行运行器自动发现。
- Agent 提示词集中在 `.opencode/prompts/`，通过 `opencode.json` 引用；「模块地图」与各模块职责可参考根目录的 [`CODEBUDDY.md`](./CODEBUDDY.md)。

## 便携版打包

开发模式需要 Python 与 Node 两个进程，换机器交付成本高。需要交付到干净机器时，直接打包为「解压即可运行」的目录：

```bash
# 在项目根目录执行
.venv\Scripts\python.exe tools\build_portable.py

# 需要空库（不携带历史录制、生成与执行记录）
.venv\Scripts\python.exe tools\build_portable.py --fresh-storage

# 顺带压缩为 zip
.venv\Scripts\python.exe tools\build_portable.py --zip
```

产物位于 `dist_portable/AutoCase/`（约 470MB），结构如下：

```text
启动AutoCase.bat      双击启动；关闭控制台窗口即停止服务
launcher.py           选择端口、启动 Flask、打开浏览器、修正历史绝对路径
runtime/python/       随包携带的 Python 与依赖（目标机无需安装 Python）
backend/              后端源码
frontend/dist/        已构建前端（由 Flask 同端口托管）
opencode/             opencode.exe（脚本生成与任务书需要）
storage/              数据库与历史数据
使用说明.txt
```

目标机器只需要安装 Chrome（以及可访问被测系统的网络）。打包实现中的几个要点：

- **同端口托管前端**：`frontend/dist` 存在时由 Flask 托管，并对 `/recording/runs` 这类 history 路由回退 `index.html`；`/api/*` 的 404 仍返回 JSON，避免前端收到 HTML 后报解析错误。
- **复制解释器本体**：不使用 `.venv`，因为 `pyvenv.cfg` 中写死了本机绝对路径，换机即失效。
- **修正历史路径**：首次启动只在「原路径不存在、且 `storage/uploads` 下有同名文件」时修正 `images.file_path`，不会改动正常数据。
- **工作区根**：便携包默认将工作区根开放到包所在磁盘；如需收紧或工作区在其它盘，在包根 `.env` 中设置 `AUTOMATION_WORKSPACE_ROOT`。
- **交付前检查**：`opencode.models.json` 可能包含明文 Key，对外交付前请清理或替换。

## 常见问题

- **调试栏为什么没有出现？** 拼接式调试窗依赖 Windows 窗口 API；非 Windows 环境或远程桌面下的窗口查找可能受限，其余功能不受影响。
- **执行提示找不到工作区或不支持？** 确认 `AUTOMATION_WORKSPACE_ROOT` 已配置，且工作区位于其下；工作区需有 `.robot` 用例或带 `@playwright/test` 的 `package.json`。
- **AI 分析提示没有模型 / 调用失败？** 先在设置页确认模型配置与连通性；脚本生成类任务还需要可用的 `opencode` 可执行文件，可在 `.env` 中设置 `OPENCODE_BIN`。
- **测试记录或产物越来越大？** 执行产物默认只保留最近 `TEST_RUN_KEEP=20` 次；历史录制与执行记录可在对应页面清理，或打包时使用 `--fresh-storage`。
- **密钥会不会提交到仓库？** `.env`、`opencode.models.json`、`opencode.runtime*.json`、`storage/` 与执行产物都已在 `.gitignore` 中排除；提交前仍建议检查 `git status`。

## 文档

- [`CODEBUDDY.md`](./CODEBUDDY.md)：项目地图、模块职责、路由与数据模型速查，适合作为开发入口。
- `docs/`：用例生成、录制 / 生成 / 回放 / 调试相关的设计与验证文档。
- `.opencode/prompts/`：各 Agent 的提示词原文。

## 许可证

本项目基于 [MIT License](./LICENSE) 开源。
