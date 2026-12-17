# MinutesTrace｜多租户循证 AI 会议智能协作工作台

[![Python 3.12](https://img.shields.io/badge/Python-3.12-3776AB?logo=python&logoColor=white)](https://www.python.org/)
[![FastAPI](https://img.shields.io/badge/FastAPI-0.168-009688?logo=fastapi&logoColor=white)](https://fastapi.tiangolo.com/)
[![Vue 3](https://img.shields.io/badge/Vue-3-4FC08D?logo=vuedotjs&logoColor=white)](https://vuejs.org/)
[![MCP 2.3.0](https://img.shields.io/badge/MCP-2.3.0_Streamable_HTTP-111827)](https://modelcontextprotocol.io/)
[![Tests](https://img.shields.io/badge/Backend_Tests-241_passed-16A34A)](#本地运行)
[![Security Scan](https://github.com/UniqueDevJing/minutestrace/actions/workflows/security-scan.yml/badge.svg)](https://github.com/UniqueDevJing/minutestrace/actions/workflows/security-scan.yml)

MinutesTrace 是一套面向团队会议的**多租户（`workspace_id`）资料、转写、纪要、决策谱系与行动项协作工作台**。它把“原始资料—转写片段—纪要结论—跨会议决策时效—行动项—人工确认”串成一条可审计、可回溯的证据链，并提供官方 **`mcp==2.3.0`（stdio + Streamable HTTP，8 工具）** 供 Claude Desktop / Cursor 等外部智能体安全接入。

## 在线体验（仅演示）

- 体验地址：<http://182.92.240.104/minutestrace/>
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
| 我的行动项 | 跨会议行动项、负责人与逾期筛选、批量完成 |
| 界面本地化 | 中文 / 英文双目录，顶栏一键切换，553 条文案全部外置 |

## 技术与架构

| 层次 | 技术 |
| --- | --- |
| API & 协议 | Python 3.12、FastAPI、Pydantic、SQLAlchemy、OpenAPI 3.1（43 paths） |
| Agent & MCP | LangGraph、阿里云百炼兼容接口、官方 `mcp==2.3.0`（stdio + `/mcp/` Streamable HTTP，8 工具） |
| 检索与 ASR | BM25 + 向量余弦 + RRF + 乘性重排（`auto` 策略）、跨会议决策谱系、`dashscope` / `bot` 逐说话人适配器 |
| 队列与可靠性 | 独立 Worker、租约围栏、`available_at` 指数退避、死信队列（`/meeting-center/dead-letters`）、`mt_job_effect` 幂等、SIGTERM 优雅关闭 |
| 安全与多租户 | `workspace_id` 租户隔离、`httpOnly` Cookie + Refresh 轮换复用检测、`mt_domain_event` / `mt_audit_log` 审计流 |
| 前端 | Vue 3、TypeScript、Vite、Vue Router、Lucide、94 语义令牌（浅/深双主题） |
| 数据与部署 | SQLite（开发）、MySQL 8（生产）、Nginx、systemd、独立 API 与 Worker |

## 目录结构

```text
MinutesTrace/
├─ backend/app/        # API、模型、业务状态和任务处理
├─ backend/tests/      # 接口、权限、幂等和状态流转测试
├─ frontend/           # Vue 工作台、数据总览和角色模块
├─ frontend/design/    # 设计令牌源（原始色板 + 浅/深语义映射）
├─ frontend/scripts/   # 令牌构建、对比度校验、体积预算
├─ deploy/             # systemd、Nginx、生产配置与安装脚本
├─ docs/adr/           # 架构决策记录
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
- **阶段 2 的存量升级（`SCHEMA_VERSION=4`）**：升级会补齐结构化纪要表与倒排索引的列、补齐 §4.7 索引清单，把 `"待确认"` 哨兵从库里清空并改用 `needs_confirmation` 布尔位，同时回填倒排表的 `owner_id` / `doc_len`；被复合索引覆盖的冗余单列索引、以及没有查询支撑的索引会被删除以降低写入放大。截止日期与负责人这两个**派生列**（说出口的「周五前」解析成的日历日期、显示名对应的账号）由启动时的回填补齐——它只处理派生值仍缺失的行，健康库上无事可做，旧库上跑一次即可，无需人工干预。
- **备份**：部署前与日常定时运行 `deploy/backup.sh`（MySQL dump + 上传目录打包，默认保留 14 天）；恢复命令见脚本头注释。未做过恢复演练的备份不算备份，首次部署本版本前应在隔离库演练一次恢复。

## 设计令牌与主题（阶段 3）

前端样式不再手写色值。颜色、字号、间距、圆角、动效和布局全部来自令牌源，
构建时生成 CSS，改一个文件即可换肤。

```text
frontend/design/tokens/primitive.json        原始色板（只说「有哪些颜色」）
frontend/design/tokens/semantic.light.json   浅色语义映射
frontend/design/tokens/semantic.dark.json    深色语义映射
frontend/design/tokens/{typography,spacing,radius,layout}.json
        │  npm run build:tokens
        ▼
frontend/src/styles/tokens.css        :root
frontend/src/styles/tokens-dark.css   [data-theme="dark"]
```

### 怎么改

| 想改什么 | 改哪里 |
|---|---|
| 品牌色、深墨绿、米白 | `design/tokens/primitive.json` |
| 某个语义的取值（浅色 / 深色） | `design/tokens/semantic.light.json` / `semantic.dark.json` |
| 字体、字号、行高 | `design/tokens/typography.json` |
| 间距刻度、圆角、动效时长 | `design/tokens/spacing.json` / `radius.json` |
| 侧栏宽度、内容最大宽度、顶栏高度 | `design/tokens/layout.json` |

语义令牌可以引用原始色板（`{palette.coral.600}`）或透明色（`{alpha.ink-13}`），
构建时解析成字面量。**浅色与深色的令牌键集必须完全一致**，少一个构建就失败。

### 主题

三态：`system`（跟随系统）/ `light` / `dark`，选择存在 `localStorage` 的 `mt-theme`。
`index.html` 里有一段内联脚本在首帧前就把主题写到 `<html data-theme>` 上，
所以切主题不会闪；`system` 模式下系统外观变化会实时跟随。

### 门禁命令

```powershell
cd frontend
npm run build:tokens     # 重新生成令牌产物
npm run check:tokens     # 校验已提交产物与源文件一致（CI 用）
npm run check:contrast   # 令牌对比度 WCAG AA（72 组配对 × 2 主题）
npm run check:budget     # 首屏 JS/CSS gzip 预算 + 跨域字体检测
npm run check:i18n       # i18n 覆盖率：中英两侧都不许有残留文案
npm run check:design     # 以上四项一起跑
npm run lhci             # Lighthouse 预算（LCP / TBT / CLS / 可访问性）
```

> 颜色类令牌必须同时登记进 `primitive.json` 与两套 `semantic.*.json`。
> 背景、描边用纯色令牌，**文字落在同色淡底上要用 `-strong` 变体**
> （如 `success-strong` 落在 `success-subtle` 上 = 5.91:1），
> 否则对比度门禁会拦下。决策理由见
> [`docs/adr/0001-design-tokens-and-brand-colors.md`](docs/adr/0001-design-tokens-and-brand-colors.md)。

## 证据生成与 ASR/说话人审核（阶段 2–3）

- **FRAME 事实层**：纪要由原子事实（`facts`，每条强制绑定 `segment_ids`）组装，不直接由原始转写生成；长会议按 `MINUTESTRACE_MINUTES_CHUNK_CHARS` 分块抽取（带重叠、不截断），无效/跨会议证据引用被确定性过滤并留痕，负责人/截止时间无证据支撑时强制「待确认」而非推断。转写内容以不可信数据围栏隔离，注入指令不能改写纪要结构；供应商返回经严格 Schema 校验（未知字段即失败）。置信度只用供应商真实返回值，未知为 `null`，不合成。`GET /meetings/{id}/evidence-metrics` 给出条目/片段/事实覆盖率等真实指标。
- **ASR Provider 化**：`MINUTESTRACE_ASR_PROVIDER=dashscope|funasr|whisperx|bot`（默认 `dashscope` 为云端已验证路径；`bot` 为平台逐说话人音频采集适配器，跳过 diarization、说话人置信度固定 `1.0` 且词级时间戳留空；`funasr`/`whisperx` 为本地适配器骨架，未对真实部署验证）。词级时间戳与片段置信度原样落库，无词级输出时为空，绝不按片段时长合成。
- **说话人审核**：批量改名/合并生成新转写版本（旧证据不失效）；`GET /meetings/{id}/review-queue` 按低置信度/未命名说话人排审核队列，`POST /meetings/{id}/speaker-suggestions` 给出待人工确认的命名建议，模型建议不自动生效。

## 跨会议证据问答与集成（阶段 4）

- **只索引已批准**：`POST /knowledge/ask`、`GET /knowledge/search` 只检索调用者可见会议的**最新已批准**纪要版本；草稿/待确认修订、他人会议、已被新版取代的旧批准版、证据片段无法在本会议内解析的条目都不进入索引。
- **强制引用、无证据拒答**：回答为抽取式（逐字引用已批准条目，不做 LLM 改写），每条结论带结构化引用（会议、纪要版本、说话人、时间戳、片段 ID、证据原文与哈希）；检索无命中时返回 `refused: true` 且引用为空，不猜测。
- **检索策略可显式指定**：`GET /knowledge/search?strategy=` 取 `auto`（默认）/ `lexical` / `hybrid` / `bm25`。`auto` 按嵌入提供者的**实际能力**分流——语义提供者跑「词法 + 向量」双通道融合（加权 RRF，k=60），离线提供者只跑「词法 + 重排」。返回的 `report` 里写明 `strategy` / `requested` / `channels` / `embedding_model`，所以「这次到底跑了哪些通道」在响应里可见，不用猜。`bm25` 只跑倒排索引，是评测对照的基线。
- **导出带证据原文**：`GET /meetings/{id}/export?format=docx|pdf|md` 每条结论后附「证据原文｜说话人 时间戳 片段#ID：原文」，证据丢失时显式标注请人工复核；仍要求最新版本已批准。
- **行动项导出**：`GET /action-items/export?format=csv|md|json&status=open|in_progress|done&meeting_id=&owner=&due=` 导出可见范围内的行动项及证据原文（CSV 带 UTF-8 BOM 并做公式注入转义），可供飞书/钉钉/邮件系统导入派单；本服务不直接外发，外部派单需另行配置凭据并确认。`owner` 接受 `me`（调用者自己的）或某个显示名，`due` 接受 `overdue` / `week` / `none`；导出物同时给出会议原话与解析出的日历日期（如 `周五前（2026-12-18）`）——原话是会议真正说的，日期是能直接写进日历的。
- **MCP 工具接口（官方 `mcp==2.3.0` SDK + Streamable HTTP）**：支持 `stdio`（`PYTHONPATH=backend MINUTESTRACE_MCP_TOKEN=<登录JWT> python -m app.mcp_server`）与 FastAPI 挂载的 Streamable HTTP（`/mcp/`，`Authorization: Bearer <jwt>`），提供 8 个工具：5 个只读工具（`search_approved_minutes` / `ask_approved_minutes` / `list_action_items` / `get_approved_minutes` / `list_meetings`）与 3 个受审计写工具（`create_meeting` / `update_action_item_status` / `approve_minutes_version`），全部复用 HTTP 租户隔离、可见范围、审批门禁与 `mt_domain_event` / `mt_audit_log` 审计流；无 Token 或 Token 失效时直接拒绝，不提供匿名模式。

## 护城河放大与协作能力（升级 Phase 4）

- **首页即待办**：首屏从图表改为「待核验的结论」清单（审校 / 行动项 / 证据三类），每条带徽章、严重度、详情与「去处理」入口。后端只返回**零件**（`round` / `meeting+owner+due` / `meeting+field`），句子由前端用当前语言组装——否则英文界面里会出现夹生的中文句子。
- **三维评分**：`evidence` 证据完整性 0.40 / `actionability` 可落实性 0.35 / `structure` 结构完整性 0.25，各自按问题严重度扣分后取加权平均，一个维度坏掉不能被另外两个健康维度掩盖；分数从 `issues_json` **重算**而非另存一列，避免分数与拆解漂移。
- **多模型对照**：`POST /review-runs/{id}/compare` 返回两个模型输出的差异，按 `missing` / `added` / `wording` / `evidence` 分组，原文与对照并排；措辞比较用字符 bigram Jaccard（阈值 0.45）。
- **跨会议行动项**：`GET /action-items` 支持状态 / 负责人（`me`）/ 截止（`overdue` / `week` / `none`）/ 搜索；`PATCH /action-items/batch` 批量完成，**部分成功会被明确报告**（处理了几项、跳过几项、为什么跳过），绝不静默丢弃。
- **实时状态推送**：`/meeting-center/events-ticket` + `/events`、`/review-runs/{id}/events-ticket` + `/events`。`EventSource` 不能带 Authorization header，所以走一次性 JWT ticket；job 表作 outbox，只有签名（`id/status/progress/attempt/lease_owner`）变化的行才推送，前端按 job id 原地打补丁，不整页重渲染。
- **命令面板（⌘K）**：全局跳转 + 会议远程搜索。搜索打的是**和会议列表同一个端点** `GET /meetings?query=&page_size=8`，不做第二套索引；180ms 防抖 + 请求令牌防竞态。
- **界面本地化**：界面文案 100% 外置到 `src/locales/`（**553 条**）——中文目录是恒等映射，英文目录承载译文；顶栏一键切换，选择记忆在 `localStorage`；标签、状态、相对时间都在**读取时**解析，切换语言立即生效。

## 多租户、审计、会话与混合检索（升级 Phase 5 · P5-1～P5-10）

- **多租户隔离（`workspace_id`）**：`workspace_id` **反范式落到业务表**（`WorkspaceMixin`），不在每次读取时用 join 解析——检索索引用一次索引扫描回答「本租户能看哪些行」，join 会把租户边界塞回热路径。唯一权威判定在 `backend/app/workspaces.py`（不依赖 Web 框架，HTTP 层、MCP 服务、Worker 共用同一套边界）。规则是**租户边界优先于所有权边界**：管理员只是「本工作区内的管理员」，本产品**没有跨租户管理员**——存在一个，隔离就没了。
- **领域事件 + 审计流**：`mt_domain_event`（发生了什么）与 `mt_audit_log`（谁做的、结果如何）分表落库。`GET /audit` 支持 `action` / `target_type` / `outcome` 过滤，`GET /events` 支持 `event_type` / `aggregate_type` / `aggregate_id` 过滤，均为 admin-only + 租户内可见。「谁在何时批准了哪条纪要」可查。
- **会话表 + refresh 轮换 + 复用检测**：`mt_auth_session`。登出**真的结束会话**（撤销整个 token family），而不是等 JWT 自然过期。**已轮换过的 refresh token 再次出现 = 令牌被复制** → 立即撤销整个 family 并记 `refresh_reuse` 原因。`GET /auth/sessions` 列出活跃会话，`DELETE /auth/sessions/{id}` 精确撤销单个。
- **令牌移出 localStorage + Cookie 认证**：凭证存 `mt_access` / `mt_refresh` 两个 **httpOnly** Cookie，JavaScript 读不到（依赖被注入脚本也偷不走）。`secure` 由 `public_base_url` 自动决定——HTTP 站点上标 Secure 等于永不发送，HTTPS 站点上不标等于明文传输；`sameSite=lax` 挡住跨站搭便车。命令行客户端与 MCP 服务不依赖 Cookie，改走请求体传令牌。
- **决策谱系与时效（`mt_decision_lineage`）**：同一结论被后续会议修订时，答案会显式标注 `⚠ 该结论已被 YYYY-MM-DD 的会议更新为：……`——**看不到这条标注的人会照着一个已经不成立的结论行动**。链接判定要求「相似度 ≥ 0.6」**且**主体一致（同项目跨轮次算同一条，跨项目同话题不算），避免 A 项目的决策被 B 项目的决策取代。
- **混合检索（向量 + RRF + 重排）**：`GET /knowledge/search` 与 `POST /knowledge/ask` 的检索链路是「倒排索引 + 可选向量通道 + 加权 RRF 融合（词法 1.0 / 向量 0.45，k=60）+ 乘性重排（新鲜度 + 决策时效）」。**重排是乘性因子不是加性奖励**：相关性是序、新鲜度是修饰，两者不同量纲，相加会让一条不相关但最新的内容盖过一条高度相关但稍旧的内容。向量通道是否参与由 `EmbeddingProvider.semantic` 标记决定——默认离线提供者（`local-hash-v1`）无语义能力（近义词余弦 ≈ 0），**默认策略 `auto` 因此只跑词法 + 重排**，不假装有语义搜索。详见 [`UPGRADE_PROGRESS.md`](UPGRADE_PROGRESS.md) 的 P5-6 章节（含四通道对照实测）。

## 工程门禁与健康检查（阶段 5）

- **PR CI**（`.github/workflows/ci.yml`，PR 与非 main 推送触发）：后端 ruff（pyflakes 门禁，配置见 `pyproject.toml`）+ 全量测试 + 覆盖率门禁（`fail_under` 只升不降）+ `pip-audit`；前端 `vue-tsc` 类型检查构建 + `npm audit --audit-level=high` + **设计门禁**（令牌产物一致性 / 令牌对比度 WCAG AA / 首屏体积与跨域字体 / Lighthouse 预算 / **i18n 覆盖率**）+ Playwright 浏览器回归（closure E2E、axe 可访问性、主题一致性、vitals 预算、虚拟列表 DOM 预算、**语言切换与命令面板**）。
- **依赖契约门禁**（`backend/tests/test_dependency_contract.py`）：`app/` 里出现的每一个第三方导入都必须写进 `backend/requirements.txt`（或明确登记为某个已声明依赖的传递依赖）；每一个**可选**依赖（`prometheus_client`、`opentelemetry`）都必须在缺席时仍然能导入并给出可用结果——测试会用拦截导入的子进程复现「CI 与生产按 requirements 安装」的现场。这条门禁是 2026-12-17 那次 CI 全红事故的直接产物：**本地环境里手装的包会掩盖未声明依赖**，只有 CI 与生产按清单安装才是真相。
- **本地环境必须与清单一致**：开发前用 `.venv\Scripts\python -m pip install -r backend\requirements-dev.txt` 复现 CI 的依赖集合；不要依赖任何「我本地装过了」的包，否则本地全绿而 CI 与生产崩溃。
- **安全扫描**（`.github/workflows/security-scan.yml`）：CodeQL（Python + JS/TS）与 gitleaks 密钥扫描，PR/main/每周定时触发。全部 workflow 的第三方 action 钉到完整 commit SHA（注释标注对应大版本），升级时同步改 SHA 与注释。
- **健康检查**：Worker 每心跳周期写 `mt_worker_heartbeat`（独立线程，长任务不误报）。`GET /health` 为存活+数据库检查（DB 不通返回 503，Worker 状态在响应体 `worker: ok|stale|unknown` 中报告，本地无 Worker 开发/E2E 不受影响）；`GET /health/ready` 为就绪门禁，DB 正常且 Worker 心跳在 `MINUTESTRACE_WORKER_HEALTH_STALE_SECONDS`（默认 120 秒）内才返回 200。部署脚本与生产 workflow 均以 `/health/ready` 为激活门禁，Worker 死亡会触发部署失败/回滚，而不是 API 绿灯下任务无限排队。
- **文档单一现状源**：功能与运维现状以本 README 为准；`openapi.yaml` 为接口契约；历史报告（`QUALITY_GATE_REPORT.md` 等）只作当时记录，结论已被后续阶段取代时以 README 与代码为准。

## 生产部署

自动触发已停用：`.github/workflows/deploy-production.yml` 只保留 `workflow_dispatch` 手动触发，`main` 推送不再自动发布（生产已迁移到新主机，旧主机的自动部署链路随之退役）。仓库内该工作流的 `production` Environment 密钥仍指向已停用的旧主机，**手动触发前必须先把 `PROD_HOST` / `PROD_PORT` / `PROD_USER` / `PROD_SSH_PRIVATE_KEY` / `PROD_KNOWN_HOSTS` / `PROD_APP_DIR` 改成新主机**，否则会在 `scp` 阶段超时。

当前生产主机为 `182.92.240.104`（对外入口 `/minutestrace/`）。发布链路：本地构建发布包 → 上传 → 服务器自检与备份 → 安装脚本切换软链接 → `/health/ready` 门禁 → 失败自动回滚。

### 上线前自检（服务器上执行）

```bash
bash /tmp/preflight.sh --backup
```

`deploy/preflight.sh` 读取 `/opt/minutestrace/minutestrace.env`，逐项校验管理员口令强度、JWT 长度、公开地址、存储目录、数据库连通性，**任何阻塞项都会让部署在切换版本之前中止**；`--repair` 只补齐能安全补齐的项（生成独立管理员口令、把公开地址改回当前入口），不会打印任何凭据。

### 一键发布（本地执行）

```bash
REV=$(git rev-parse HEAD)
npm --prefix frontend ci
npm --prefix frontend run build
tar --exclude='.git' --exclude='frontend/node_modules' --exclude='frontend/dist' \
    --exclude='backend/tests' --exclude='frontend/test-results' --exclude='frontend/playwright-report' \
    -czf minutestrace-source.tgz backend deploy openapi.yaml README.md
tar -czf minutestrace-web.tgz -C frontend/dist .
scp minutestrace-source.tgz root@182.92.240.104:/tmp/minutestrace-source-${REV}.tar.gz
scp minutestrace-web.tgz   root@182.92.240.104:/tmp/minutestrace-web-${REV}.tar.gz
scp deploy/install-server.sh deploy/preflight.sh root@182.92.240.104:/tmp/
ssh root@182.92.240.104 "bash /tmp/preflight.sh --backup"
ssh root@182.92.240.104 "bash /tmp/install-server.sh ${REV}"
```

### 回滚

```bash
ssh root@182.92.240.104 "ln -sfn /opt/minutestrace/releases/<上一版本> /opt/minutestrace/current && \
  ln -sfn /opt/minutestrace/web-releases/<上一版本> /opt/minutestrace/web && \
  systemctl restart minutestrace-api minutestrace-worker && nginx -t && systemctl reload nginx"
```

数据库迁移在启动时自动执行（`backend/app/database.py` 的 `apply_migrations`，当前 `SCHEMA_VERSION=4`）：只做加列、加索引与一次数据订正，不删列不删表，因此回滚到旧版本后旧代码仍可正常启动。

生产服务就绪检查为 `http://127.0.0.1:18119/health/ready`（DB + Worker 心跳），外部存活入口为 `/minutestrace/api/health`。

## 验证命令

```powershell
.venv\Scripts\python -m pip install -r backend\requirements-dev.txt
$env:PYTHONPATH = "backend"
.venv\Scripts\python -m ruff check backend\app backend\tests
.venv\Scripts\python -m pytest backend\tests -q --cov=backend/app
.venv\Scripts\python -m pip_audit -r backend\requirements.txt

cd frontend
npm run build
npm audit --audit-level=high
npm run check:design
npm run test:e2e
```

质量检查记录见 [`QUALITY_GATE_REPORT.md`](QUALITY_GATE_REPORT.md)。

## 相关项目

- [CareNexus](https://github.com/UniqueDevJing/CareNexus/)：基于 LangChain4j + Spring Boot 的智能分诊就医系统。
