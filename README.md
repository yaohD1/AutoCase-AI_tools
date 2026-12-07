# AutoCase - AI驱动的测试用例自动生成工具

## 项目简介

AutoCase 是一个基于多 AI 模型的自动化测试用例生成平台，支持从 UI 设计图/文档自动识别功能模块、智能生成测试用例，并提供审批流程和 XMind 思维导图导出。

## 项目截图

### 首页 — 图片上传 & AI 分析
![首页](./screenshots/home.png)

### 用例列表 & 审批
![用例列表](./screenshots/cases.png)

### XMind 思维导图导出
![导出](./screenshots/export.png)

## 核心功能

- **图片/文档上传**：支持拖拽上传 Figma 设计图、截图、需求文档
- **AI 智能分析**：自动识别 UI 界面中的功能模块和交互元素
- **多 AI 模型支持**：DeepSeek、Kimi、豆包(Volcengine) 及通用 OpenAI 兼容接口
- **用例审批流程**：待审用例 → 通过/驳回，支持编辑后审批
- **项目管理**：支持项目和迭代(Sprint)两级管理
- **多类型用例**：功能测试、UI交互测试、边界值测试、异常场景测试
- **XMind 导出**：一键导出所有用例为思维导图，按 模块→测试点→用例 结构组织

## 技术栈

### 后端
- **Flask 3.0** — Web 框架
- **SQLAlchemy** — ORM & SQLite 数据持久化
- **适配器模式** — 统一的 AI 调用接口，支持 DeepSeek / Kimi / Volcengine / 通用 OpenAI
- **requests / aiohttp** — HTTP 客户端
- **XMind Python** — 思维导图生成
- **Pillow** — 图片处理

### 前端
- **Vue 3** — 渐进式框架
- **Vite** — 构建工具
- **Element Plus** — UI 组件库
- **Pinia** — 状态管理
- **Vue Router** — 路由
- **Axios** — HTTP 客户端

## 快速开始

### 1. 环境要求

- Python 3.9+
- Node.js 16+

### 2. 后端启动

```bash
# 创建虚拟环境
python -m venv .venv

# 激活虚拟环境
# Windows
.venv\Scripts\activate
# Linux/Mac
source .venv/bin/activate

# 安装依赖
cd backend
pip install -r requirements.txt

# 配置环境变量
copy ..\.env.example ..\.env
# 编辑 .env 文件，填入 API 密钥（可选，也支持页面内配置）

# 启动服务
python run.py
```

后端默认运行在 `http://localhost:5000`

### 3. 前端启动

```bash
cd frontend
npm install
npm run dev
```

前端默认运行在 `http://localhost:5173`

### 4. 便携部署（换机器 / 交付给别人）

开发模式要 Python + Node 两个进程，换台机器光装环境就得半天。要用一台干净机器时，
直接打一个「解压双击就能跑」的包：

```bash
# 在项目根执行
.venv\Scripts\python.exe tools\build_portable.py

# 想要空库（不带历史录制与运行记录）
.venv\Scripts\python.exe tools\build_portable.py --fresh-storage

# 顺带压一个 zip，方便拷走
.venv\Scripts\python.exe tools\build_portable.py --zip
```

产物在 `dist_portable/AutoCase/`（约 470MB）：

```
启动AutoCase.bat      双击启动；关掉控制台窗口就停服务
launcher.py           选端口、起 Flask、开浏览器、修历史绝对路径
runtime/python/       随包带的 Python 与全部依赖（目标机不用装 Python）
backend/              后端源码
frontend/dist/        已构建前端（由 Flask 在同一端口发出）
opencode/             opencode.exe（生成脚本/任务书用）
storage/              数据库与历史数据
使用说明.txt
```

目标机只需要 Chrome，以及能连到被测系统的网络。几个实现上的要点：

- **前端不再需要独立的静态服务器**：`app._mount_frontend()` 会在 `frontend/dist`
  存在时把它挂在 Flask 同一个端口上，并对 `/recording/runs` 这类 history 路由回退
  `index.html`；`/api/*` 仍返回 JSON 404（回退成 HTML 会让前端报 `Unexpected token '<'`）。
  没有 dist 时这个函数什么都不做，开发和单测行为不变。
- **Python 是复制解释器本体**，不是复用 `.venv`：venv 的 `pyvenv.cfg` 里写死了本机
  绝对路径，换机器直接失效。
- **首次启动会修 `images.file_path`**：上传时存的是绝对路径，换机后前缀变了；只在
  「原路径不存在、且 uploads 下有同名文件」时改，反复启动不会动正常数据。
- **工作区路径不跟着走**：数据库里存的是相对用例路径，但工作区本身要重新指定
  （界面里选一次即可）。便携包默认把工作区根放开到「包所在的那个盘」，所以盘上的
  真实项目能直接选到；想收紧或工作区在别的盘，在包根 `.env` 里设
  `AUTOMATION_WORKSPACE_ROOT`。`opencode.models.json` 带明文 Key，交付前先换掉。

## 配置说明

### AI 服务商配置

支持两种配置方式：

**方式一：环境变量（.env）**
```
DEEPSEEK_API_KEY=your_key
GLM_API_KEY=your_key
```

**方式二：页面内配置（推荐）**

启动后在设置页面 `http://localhost:5173/settings` 添加 AI 配置，支持：
- 服务商类型选择（DeepSeek / Kimi / Volcengine / 通用）
- API Key 和自定义 API Base URL
- 模型名称、温度参数、最大 Token 数
- Vision 能力开关
- 测试连通性

支持的 AI 服务商：
- **DeepSeek**: https://platform.deepseek.com/
- **Kimi (Moonshot)**: https://platform.moonshot.cn/
- **豆包 (Volcengine)**: https://console.volcengine.com/
- **通用 OpenAI 兼容**：任何兼容 OpenAI Chat Completions 的接口

## 使用流程

1. **创建项目/迭代**：新建项目，可选添加迭代(Sprint)
2. **配置 AI 服务商**：在设置页添加 AI 模型的 API Key 和参数
3. **上传设计图/文档**：拖拽上传 UI 设计图、截图或需求文档
4. **AI 分析模块**：AI 自动识别界面中的模块、功能点和交互元素
5. **审核模块**：确认 AI 分析的模块是否准确，选择用例类型和数量
6. **生成测试用例**：确认后 AI 自动生成测试用例
7. **审批用例**：对待审用例逐一审核，编辑优化后通过或驳回
8. **导出 XMind**：导出为思维导图格式

### 录制存档的导入导出（在家录、在公司生成）

录制这活儿只有在自己电脑上才顺手，但生成脚本往往得在公司机器上跑。录制记录页右上角有
「导入 / 导出」，就是给这条路线用的：

- **导出**：下拉里有「当前草稿」和「全部草稿（zip）」，后者每份一个 json 加一个
  `manifest.json` 清单。
- **导入**：选文件 → 预览（名称、步骤数、起始地址、目标文件、会写进工作区的动作）→
  选一次目标工作区 → 确认。

几个必须知道的行为：

| 行为 | 为什么 |
|---|---|
| 文件里**没有**工作区、Python 解释器、草稿 id | 这些是「上一台机器」的事实：路径过去就是错的，id 再导入必然撞车。导入时工作区由你重选，解释器留空由生成时重新探测 |
| 文件里**带着**被 `call` 引用的动作定义 | 动作存在工作区 `.autocase/actions.json`，不在草稿里；不带过去，对面那些步骤会变成「动作已删除」 |
| 导入会把动作**并进**所选工作区的动作库 | 库里没有 → 新增；完全相同 → 不动；同名但内容不同 → 以存档为准（草稿是在那份定义上录的，参数必须对得上） |
| 同名草稿**总是新建副本**，标题加 `(导入)` / `(导入2)` | 反复从家里导同一份时，覆盖会越导越乱，副本能看出哪份是今天带来的 |
| 文件是普通 JSON，不是压缩包 | 出问题能用记事本打开看，也不会因为版本升级把人挡在门外（`version` 只提示不阻断） |

导入还会顺手挡掉几类错误文件：不是本平台的 json、版本比当前新、步骤为空、目标文件写成
绝对路径或带 `..`（那会把文件写到工作区外面）。

### 用例格式

生成的测试用例遵循以下结构：

```
模块：用户登录
├── 测试点：登录功能
│   ├── 用例：正常登录 #P0
│   │   ├── 前置条件：用户已注册
│   │   ├── 步骤1：输入正确的用户名
│   │   ├── 步骤2：输入正确的密码
│   │   ├── 步骤3：点击登录按钮
│   │   └── 预期：登录成功，跳转到首页
```

## API 文档

### 项目管理

| 方法 | 路径 | 说明 |
|------|------|------|
| `GET` | `/api/projects` | 获取项目列表 |
| `POST` | `/api/projects` | 创建项目 |
| `GET` | `/api/projects/<id>` | 获取项目详情 |
| `PUT` | `/api/projects/<id>` | 更新项目 |
| `DELETE` | `/api/projects/<id>` | 删除项目 |

### 迭代管理

| 方法 | 路径 | 说明 |
|------|------|------|
| `GET` | `/api/sprints` | 获取迭代列表 |
| `POST` | `/api/sprints` | 创建迭代 |
| `PUT` | `/api/sprints/<id>` | 更新迭代 |
| `DELETE` | `/api/sprints/<id>` | 删除迭代 |

### 文件上传

| 方法 | 路径 | 说明 |
|------|------|------|
| `POST` | `/api/upload` | 上传图片/文档 |
| `GET` | `/api/upload/<id>` | 获取文件信息 |
| `DELETE` | `/api/upload/<id>` | 删除文件 |
| `GET` | `/api/images/<filename>` | 获取图片文件 |
| `GET` | `/api/documents/<filename>/content` | 获取文档文本内容 |

### AI 分析 & 生成

| 方法 | 路径 | 说明 |
|------|------|------|
| `POST` | `/api/analyze-image` | AI 分析图片识别模块 |
| `POST` | `/api/generate` | 生成测试用例 |

### 用例管理

| 方法 | 路径 | 说明 |
|------|------|------|
| `GET` | `/api/cases` | 获取用例列表 |
| `GET` | `/api/cases/<id>` | 获取用例详情 |
| `PUT` | `/api/cases/<id>` | 更新用例 |
| `DELETE` | `/api/cases/<id>` | 删除用例 |
| `POST` | `/api/cases/batch-delete` | 批量删除用例 |
| `GET` | `/api/cases/pending` | 获取待审用例（含原型图） |
| `POST` | `/api/cases/<id>/approve` | 审批通过用例 |
| `POST` | `/api/cases/<id>/fail` | 驳回用例 |

### 模块管理

| 方法 | 路径 | 说明 |
|------|------|------|
| `GET` | `/api/pending-modules` | 获取待审模块列表 |
| `POST` | `/api/pending-modules` | 保存待审模块 |
| `GET` | `/api/pending-modules/approved` | 获取已通过模块 |
| `POST` | `/api/pending-modules/<id>/approve` | 审批通过模块 |
| `POST` | `/api/pending-modules/<id>/fail` | 驳回模块 |
| `POST` | `/api/pending-modules/batch-delete` | 批量删除模块 |

### 导出

| 方法 | 路径 | 说明 |
|------|------|------|
| `POST` | `/api/export` | 导出 XMind |
| `GET` | `/api/download/<filename>` | 下载导出文件 |

### AI 配置

| 方法 | 路径 | 说明 |
|------|------|------|
| `GET` | `/api/ai-configs` | 获取 AI 配置列表 |
| `POST` | `/api/ai-configs` | 创建 AI 配置 |
| `PUT` | `/api/ai-configs/<id>` | 更新 AI 配置 |
| `DELETE` | `/api/ai-configs/<id>` | 删除 AI 配置 |
| `POST` | `/api/ai-configs/test-connection` | 测试 AI 连通性 |

## 项目结构

```
Auto_case/
├── backend/
│   ├── app/
│   │   ├── adapters/        # AI 适配器（Base / DeepSeek / Kimi / Volcengine / General）
│   │   ├── models/          # 数据模型（Project / Sprint / Image / TestCase / PendingModule / AIConfig）
│   │   ├── routes/          # API 路由（upload / testcase / export / config / sprint）
│   │   ├── services/        # 业务服务（CaseGenerator / XMindBuilder）
│   │   ├── utils/           # 工具函数（prompt_templates / file_utils）
│   │   └── __init__.py      # Flask 应用工厂 & 蓝图注册
│   ├── run.py               # 启动入口
│   └── requirements.txt     # Python 依赖
├── frontend/
│   ├── src/
│   │   ├── api/             # API 请求封装
│   │   ├── components/      # 可复用组件
│   │   ├── router/          # 路由配置
│   │   ├── stores/          # Pinia 状态管理
│   │   ├── views/           # 页面组件
│   │   │   ├── Upload.vue   # 上传 & AI 分析
│   │   │   ├── ModuleList.vue  # 模块管理 & 审批
│   │   │   ├── CaseList.vue    # 用例列表 & 审批
│   │   │   └── Settings.vue    # AI 配置管理
│   │   ├── App.vue
│   │   └── main.js
│   └── package.json
├── storage/
│   ├── uploads/             # 上传文件存储
│   └── exports/             # 导出文件存储
├── docs/                    # 项目文档
├── .env.example             # 环境变量模板
└── README.md
```

## 架构设计

### AI 适配器模式

项目使用适配器模式统一多 AI 服务商的调用接口：

```
BaseAIAdapter (抽象基类)
├── DeepSeekAdapter    — DeepSeek API
├── KimiAdapter        — Kimi (Moonshot) API
├── VolcengineAdapter  — 豆包 (字节) API
└── GeneralAdapter     — 通用 OpenAI 兼容 API
```

所有适配器实现统一的 `generate_cases` / `optimize_image` / `generate_from_text` 方法，`CaseGenerator` 服务无需关心底层调用差异。

### 业务流程

```
上传设计图 → AI 分析模块 → 审核模块 → 生成用例 → 审批用例 → 导出 XMind
                ↓                            ↓
        AI 适配器调用              待审/通过/驳回 状态流转
```

## 注意事项

- 图片大小建议不超过 16MB
- 支持 JPG / PNG / WebP / DOCX / DOC / MD 格式
- API Key 请妥善保管，建议在设置页面配置而非硬编码
- 本地运行即可，暂不支持部署

## 自动化脚本 Agent

首页“自动化脚本”入口直接调用项目内的 OpenCode `playwright-test-orchestrator`，不依赖已生成的业务测试用例。用户输入自然语言测试需求后，Agent 按以下顺序执行：

```text
planner 探索页面并生成计划
    → generator 通过 Playwright 实际操作并生成脚本
    → healer 首次运行脚本
    → healer 分析失败并修复，最多 3 次
```

脚本和计划按批次写入后端配置的 Git 工作区 `autocase/runs/<run_key>/`，保持未提交状态。工作区必须位于 `AUTOMATION_WORKSPACE_ROOT` 下，并包含 `package.json`，同时是可运行的 Playwright 项目。可选的 `storageState` 文件必须位于工作区内。OpenCode 可执行文件和配置通过 `OPENCODE_BIN`、`OPENCODE_CONFIG` 配置，API Key 使用 OpenCode 自己的 provider 配置，不写入 AutoCase 数据库。

启动后会进入任务详情页，实时查看 planner 计划文档、最终测试脚本、执行日志和 healer 修复记录。任务完成后可以只对本次生成文件创建本地 Git commit，不会自动 push，也不会提交工作区其他修改。

相关接口：

- `GET /api/automation/config?project_id=<id>`：读取项目自动化配置
- `PUT /api/automation/config`：保存 Base URL、工作区和 OpenCode 参数
- `POST /api/automation/generate`：提交自然语言测试需求并启动 orchestrator
- `GET /api/automation/generations?project_id=<id>`：查看 Agent 任务记录
- `GET /api/automation/generations/<id>?project_id=<id>`：查看任务详情和阶段状态
- `GET /api/automation/generations/<id>/events?project_id=<id>&after=<cursor>`：读取增量事件
- `GET /api/automation/generations/<id>/artifact?project_id=<id>&path=<relative_path>`：查看计划或脚本
- `POST /api/automation/generations/<id>/commit?project_id=<id>`：只创建本次变更文件的本地 commit
- `GET /api/automation/generations/<id>/download`：下载本次 Git 变更文件 ZIP

## 许可证

MIT License
