# MinutesTrace｜基于 FastAPI + LangGraph 的智能会议助手

MinutesTrace 是一套面向团队会议的资料、转写、纪要和行动项工作台。它把“原始资料—转写片段—纪要结论—行动项—人工确认”串成一条可回溯的数据链，适合需要留痕、复核和持续跟进的研发、产品与客户成功团队。

## 在线体验（仅演示）

- 体验地址：<http://114.215.186.113/minutestrace/>
- 普通成员：`demo` / `demo123456`
- 管理员：`admin`（密码不公开，见下）

演示成员账号仅用于公开演示，不包含真实会议资料。当前服务器显式开启 `MINUTESTRACE_PUBLIC_DEMO=true`；普通生产环境保持 `false`，并通过环境变量注入独立账号、数据库、JWT Secret 和阿里云百炼密钥。

> **演示口令边界（阶段 0 安全止血）**
>
> - `demo123456` 是公开口令，任何人都能登录演示成员；演示环境禁止放入真实会议资料、真实密钥以外的任何敏感数据，并受登录/上传/任务限流与配额约束。
> - 管理员不得与演示成员共用口令。生产（含公开演示）启动时强制要求独立的 `MINUTESTRACE_ADMIN_PASSWORD`（至少 16 字符、与演示口令不同），否则服务拒绝启动（fail-closed）。管理员口令只保存在服务器环境文件（如 `/opt/minutestrace/minutestrace.env`，权限 0600）中，禁止写入仓库、README 或工单。
> - 轮换口令：修改服务器环境文件中的 `MINUTESTRACE_DEMO_PASSWORD` / `MINUTESTRACE_ADMIN_PASSWORD` 后重启 API 与 Worker，种子逻辑会同步更新已存账号的密码哈希；轮换后旧口令立即失效。怀疑泄露时先轮换管理员口令，再轮换 JWT Secret（会使全部登录态失效）。
> - 现有演示服务器在部署本版本前，必须先在环境文件中新增 `MINUTESTRACE_ADMIN_PASSWORD`（强随机值），否则新版本会拒绝启动；这是有意的 fail-closed，不是部署故障。
> - 演示入口目前为 HTTP，仅可承载演示数据。承载真实会议前必须启用 HTTPS（域名 + 证书，Nginx 终止 TLS 并将 HTTP 跳转 HTTPS），并把 `MINUTESTRACE_PUBLIC_BASE_URL` 改为 `https://…`；非演示生产环境已在代码层强制要求 HTTPS 公开地址。

## 项目亮点

- **资料到结论的证据链**：每条议题、决定、风险和行动项都可回到具体转写片段和时间戳。
- **结果来源可辨识**：纪要明确标注模型生成或规则回退；模型不可用不会伪装成“审查通过”，会把原因带入人工确认。
- **异步任务状态机**：上传、转写、纪要生成和 Agent 自检独立排队，支持进度、重试、失败原因和重启恢复。
- **人工确认边界**：Agent 只能生成草稿和修订建议；未经过人工批准的版本不能作为正式纪要导出。
- **版本与行动项独立管理**：纪要版本不会覆盖正式记录，行动项支持负责人、截止时间、状态和后续跟踪。
- **面向运营的观测**：记录任务耗时、模型调用、Token、失败原因、Agent 节点和运行状态，便于定位线上问题。
- **角色与数据隔离**：普通成员只能访问自己负责的会议，管理员拥有组织、模型、提示词和全局观测权限。

## 完整业务流程

```text
创建会议
    → 上传音视频或导入 TXT / Markdown / SRT / VTT
    → Worker 异步转写并保留说话人与时间戳
    → 生成摘要、议题、决定、风险和行动项
    → 绑定每条内容的真实转写证据并记录生成来源
    → Agent 检查证据、缺项与冲突
    → 人工确认并形成正式版本
    → Word / PDF 导出与行动项跟踪
```

## 功能模块

| 模块 | 能力 |
| --- | --- |
| 会议空间 | 创建、状态管理、参会人、议程、会议详情和权限隔离 |
| 资料中心 | 音视频与文本导入、文件校验、资料归属和转写入口 |
| 转写任务 | 异步处理、分段、说话人、时间戳、重试与错误记录 |
| 纪要工作台 | 摘要、议题、决定、风险、待确认和证据跳转 |
| Agent 自检 | 完整性、可落实性、冲突检查、修订建议和人工审批 |
| 行动项 | 负责人、截止时间、状态、来源片段和持续跟进 |
| 运行观测 | 任务、模型调用、Token、耗时、失败原因和节点轨迹 |
| 系统配置 | 模型配置、Prompt 版本、部门和员工账号 |

## 技术与架构

| 层次 | 技术 |
| --- | --- |
| API | Python 3.12、FastAPI、Pydantic、SQLAlchemy |
| Agent / 模型 | LangGraph、阿里云百炼兼容接口、SSE |
| 任务处理 | 独立 Worker、幂等键、重试、心跳和僵尸任务恢复 |
| 前端 | Vue 3、TypeScript、Vite、Vue Router、Lucide |
| 数据 | SQLite（开发）、MySQL 8（生产） |
| 部署 | Nginx、systemd、独立 API 与 Worker |

## 目录结构

```text
MinutesTrace/
├─ backend/app/        # API、模型、业务状态和任务处理
├─ backend/tests/      # 接口、权限、幂等和状态流转测试
├─ frontend/           # Vue 工作台、数据总览和角色模块
├─ deploy/             # systemd、Nginx、生产配置与安装脚本
├─ openapi.yaml        # 接口契约
└─ QUALITY_GATE_REPORT.md
```

## 本地运行

### 后端与 Worker

```powershell
uv venv --python 3.12 .venv
.venv\Scripts\python -m pip install -r backend\requirements.txt
$env:PYTHONPATH = "backend"
.venv\Scripts\python -m uvicorn app.main:app --port 8000
```

另开终端运行 Worker：

```powershell
$env:PYTHONPATH = "backend"
.venv\Scripts\python -m app.worker
```

### 前端

```powershell
cd frontend
npm install
npm run dev
```

默认入口：<http://127.0.0.1:5173/minutestrace/>。

## 配置与生产边界

复制 `backend/.env.example` 为本地环境文件，配置数据库、JWT Secret、文件存储、上传限制、任务超时和模型接口。`MINUTESTRACE_ENVIRONMENT` 只接受 `development`/`test`/`production`，写错会拒绝启动而不是悄悄按开发环境种演示账号。普通生产环境拒绝 SQLite、默认 JWT Secret、默认演示密码和非 HTTPS 公开地址；公开演示模式只在明确开启 `MINUTESTRACE_PUBLIC_DEMO=true` 时创建演示身份与演示数据，且仍强制独立管理员口令。账号、密钥和真实资料不会写入仓库。

模型/ASR 的 Base URL 必须为 HTTPS 且主机在 `MINUTESTRACE_PROVIDER_ALLOWED_HOSTS` 白名单内（默认 `dashscope.aliyuncs.com,*.aliyuncs.com`），管理员在后台改模型地址、Worker 拉取转写结果时同样校验，防止 SSRF 与 API Key 外送；接入其他供应商时先把其官方主机加入白名单。登录失败、上传与转写/纪要/审校等高成本接口有限流（429 + `Retry-After`），任务另有每会议所有者的进行中/每日配额，均可通过 `MINUTESTRACE_*_LIMIT*` / `MINUTESTRACE_MAX_*_JOBS*` 环境变量调整（0 表示关闭该项，仅建议本地调试）。

生产入口为 `/minutestrace/`，API 前缀为 `/minutestrace/api/`。部署时必须同时运行 API、Worker 和 Nginx，具体文件见 [`deploy/`](deploy/)。

## 数据完整性与迁移（阶段 1）

- **转写版本化**：重新转写、手工改文本/说话人都会生成新的转写版本，旧版本片段不删除；纪要证据 ID 永远能回溯到被引用时的原文。`GET /meetings/{id}/transcript?version=N` 可读历史版本，响应含版本清单。批准页展示候选修订全文、与原版本的条目级 diff 以及每条证据原文，不再盲批。
- **SRT/VTT**：上传与解析均真实支持（含说话人、`<v>` 标签、cue 设置），无效 cue（时钟越界、结束不晚于开始）会被跳过，全部无效时任务失败而不是生成假证据。PDF/DOCX 暂不支持直接转写，入队时即返回 422。上传按文件头（magic bytes）校验扩展名。
- **Worker 租约**：任务领取写入租约所有者与到期时间，运行中按 `MINUTESTRACE_WORKER_HEARTBEAT_SECONDS` 续租，Worker 周期性（`MINUTESTRACE_WORKER_RECOVERY_INTERVAL_SECONDS`）回收过期租约，不再只在启动时恢复；租约被回收后旧 Worker 不能覆盖新状态（fencing）。
- **唯一约束与迁移**：纪要版本 `(meeting_id, version)`、转写片段 `(meeting_id, version, ordinal)`、Agent 步骤 `(run_id, sequence)` 均有唯一约束。启动时幂等迁移会给现有库补列/补索引并记录 `mt_schema_version`；若存量数据已有重复行，启动会 fail-closed 并提示先备份清理。当前迁移只做加列/加索引，未引入 Alembic（需要降级/数据改写时再引入，避免双轨）。
- **备份**：部署前与日常定时运行 `deploy/backup.sh`（MySQL dump + 上传目录打包，默认保留 14 天）；恢复命令见脚本头注释。未做过恢复演练的备份不算备份，首次部署本版本前应在隔离库演练一次恢复。

## 跨会议证据问答与集成（阶段 4）

- **只索引已批准**：`POST /knowledge/ask`、`GET /knowledge/search` 只检索调用者可见会议的**最新已批准**纪要版本；草稿/待确认修订、他人会议、已被新版取代的旧批准版、证据片段无法在本会议内解析的条目都不进入索引。
- **强制引用、无证据拒答**：回答为抽取式（逐字引用已批准条目，不做 LLM 改写），每条结论带结构化引用（会议、纪要版本、说话人、时间戳、片段 ID、证据原文与哈希）；检索无命中时返回 `refused: true` 且引用为空，不猜测。检索为中文二元组 + 拉丁词的 BM25 词法检索——当前部署未配置向量供应商，不伪装语义搜索；后续接真实向量索引时只替换语料构建层，批准/引用契约不变。
- **导出带证据原文**：`GET /meetings/{id}/export?format=docx|pdf|md` 每条结论后附「证据原文｜说话人 时间戳 片段#ID：原文」，证据丢失时显式标注请人工复核；仍要求最新版本已批准。
- **行动项导出**：`GET /action-items/export?format=csv|md|json&status=open|in_progress|done&meeting_id=` 导出可见范围内的行动项及证据原文（CSV 带 UTF-8 BOM 并做公式注入转义），可供飞书/钉钉/邮件系统导入派单；本服务不直接外发，外部派单需另行配置凭据并确认。
- **MCP 工具接口**：`PYTHONPATH=backend MINUTESTRACE_MCP_TOKEN=<登录JWT> python -m app.mcp_server` 启动 stdio MCP 服务，只读工具 `search_approved_minutes` / `ask_approved_minutes` / `list_action_items` / `get_approved_minutes`，与 HTTP 相同的 JWT + 可见范围 + 已批准边界；无 Token 或 Token 失效时工具调用直接失败，不提供匿名模式。

## GitHub 自动部署

`.github/workflows/deploy-production.yml` 会在 `main` 分支推送后执行后端测试、前端构建，并通过 SSH 发布到 `/opt/minutestrace`。发布前保留当前 `current` 与 `web` 软链接，安装脚本或健康检查失败时恢复上一版本。

仓库的 `production` Environment 需要配置 `PROD_HOST`、`PROD_PORT`、`PROD_USER`、`PROD_SSH_PRIVATE_KEY`、`PROD_KNOWN_HOSTS` 和 `PROD_APP_DIR`。生产服务健康检查为 `http://127.0.0.1:18119/health`，外部入口为 `/minutestrace/api/health`。

## 验证命令

```powershell
$env:PYTHONPATH = "backend"
.venv\Scripts\python -m pytest backend\tests -q

cd frontend
npm run build
```

质量检查记录见 [`QUALITY_GATE_REPORT.md`](QUALITY_GATE_REPORT.md)。

## 相关项目

- [CareNexus](https://github.com/UniqueDevJing/CareNexus/)：基于 LangChain4j + Spring Boot 的智能分诊就医系统。
