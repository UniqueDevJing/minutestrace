# MinutesTrace 大幅升级改造重构方案

> 日期：2026-12-16 · 基线：`b3bf47c` · 配套文档：`AUDIT_20261216.md`（78 项问题清单）
> **目标**：把 MinutesTrace 从「一个有正确内核的演示级产品」升级为「在证据可信度维度上领先市场、在工程与体验维度上达到 2026 年市场先进水平」的团队会议智能工作台。
> **原则**：① 信任内核只增强不削弱；② 假交互零容忍——界面上不存在不能工作的东西；③ 一切性能设计以「1 万场会议」为标尺；④ 每个阶段都有可验证的验收标准，不靠"感觉变好了"。

---

## 目录

1. [战略定位：护城河前置](#1-战略定位护城河前置)
2. [技术选型与关键决策](#2-技术选型与关键决策)
3. [目标后端架构蓝图](#3-目标后端架构蓝图)
4. [数据模型升级](#4-数据模型升级)
5. [检索层重建（核心）](#5-检索层重建核心)
6. [API 契约升级](#6-api-契约升级)
7. [可观测性体系](#7-可观测性体系)
8. [任务与异步体系](#8-任务与异步体系)
9. [安全体系升级](#9-安全体系升级)
10. [前端设计系统重建](#10-前端设计系统重建)
11. [前端功能重建](#11-前端功能重建)
12. [测试与质量门禁](#12-测试与质量门禁)
13. [分阶段路线图](#13-分阶段路线图)
14. [验收标准总表](#14-验收标准总表)
15. [风险登记与应对](#15-风险登记与应对)

---

## 1. 战略定位：护城河前置

### 1.1 唯一的差异化资产

市场对标（13 款主流产品，见《质检报告》§8）确认：**「独立 Review Agent 校验」是全行业公开产品的空白点**。没有一家提供：

> 第二模型独立审校 → 逐项差异对比 → 每条证据原文并排核对 → 人工批准才生成新版本

MinutesTrace 已经实现了它（`Review.vue` + `agent_graph.py` + `evidence.py`），但**把它藏在了「纪要自检」这个侧栏入口里**，而导航首屏给的是「运行观测」（一个内部运维页）。

### 1.2 定位重定义

| 维度 | 现状定位 | 目标定位 |
|---|---|---|
| 核心卖点 | 「会议记录工作台」（功能罗列） | **「唯一敢把模型结论摆到原始录音旁边让你逐条核对的会议助手」** |
| 首页 | 数据总览（4 个 KPI + 3 个装饰图表） | **待核验的结论流**（今天哪些结论需要人确认） |
| 导航主轴 | 9 个平级模块 | **3 条主线**：会议 → 纪要 → 核验；运维与设置降为次级 |
| 差异化露出 | 无 | 首页 / 纪要页 / 导出物 三处显性露出 |
| 商业叙事 | 无 | 「可信 AI 会议纪要」——引用可点击回原文、审校有差异、人工确认才生效 |

### 1.3 目标用户画像

- **主用户**：需要为会议结论负责任的**项目负责人 / 客户成功 / 研发 PM**——他们要的是「我能不能直接把这页发给老板」
- **付费触发点**：**审校工作台**（差异化能力）+ **导出物可信度**（每条结论带证据原文）+ **跨会议决策追踪**

### 1.4 三条必须新增的产品能力（市场趋势对齐）

| 能力 | 趋势依据 | 实现路径 | 优先级 |
|---|---|---|---|
| **混合检索 + 决策时效链** | Ava/Acta/Meeting Synth 全部采用「RRF + 重排 + supersedes 链」 | 见 §5 | P1 |
| **bot 入会采集（per-speaker audio）** | Vexa（~3k★）/ Meetscribe / ai-meeting-notetaker 全部在做；平台侧直接给逐说话人音频 → **绕过 diarization 不确定性** | 新增 `bot` 采集适配器 + `speaker` 维度的证据链 | P2 |
| **MCP 写入能力 + 远程 transport** | Vexa 17 工具 / minutes 34 工具；「批准修订」是 MCP 最该开放的写操作 | 见 §3.6 | P2 |

---

## 2. 技术选型与关键决策

### 2.1 决策总表

| 决策点 | 选择 | 备选 | 理由 |
|---|---|---|---|
| **后端框架** | 保持 FastAPI 0.168 | / | ASR/LLM 生态在 Python；已装 LangGraph；零迁移成本 |
| **数据库** | **保持 MySQL 8** | PostgreSQL + pgvector | 见 §2.2 |
| **迁移工具** | **引入 Alembic** | 继续手写 DDL | 见 §2.3 |
| **检索** | **应用层倒排索引 + 版本化缓存 + 可选向量矩阵** | 直接上 pgvector / Elasticsearch | 见 §2.4 |
| **任务队列** | **保留并强化 DB 队列**（租约已有） | Celery + Redis | 见 §2.5 |
| **认证** | **httpOnly Cookie + Refresh 轮换 + 会话表** | 保持 localStorage JWT | 见 §2.6 |
| **观测** | **OTel SDK + JSON 日志 + Prometheus** | 纯日志 | 见 §2.7 |
| **前端框架** | **保持 Vue 3.5 + Vite 7** | 迁移 Next.js | 见 §2.8 |
| **前端状态** | **Pinia + TanStack Vue Query** | 仅 Vue Query | 见 §2.8 |
| **设计系统** | **令牌单一来源（JSON → CSS）+ reka-ui 基座** | 继续手写 CSS | 见 §10 |
| **图表** | **ECharts 按需引入**（或 visx 风格自研 SVG） | 手写 SVG / Chart.js | 见 §2.9 |
| **长列表** | **@tanstack/vue-virtual** | 不做 | 见 §11.3 |
| **i18n** | **vue-i18n**（zh-CN / en） | 不做 | 见 §11.6 |
| **MCP** | **官方 MCP Python SDK + Streamable HTTP** | 手写 JSON-RPC | 见 §2.10 |

---

### 2.2 数据库：保持 MySQL 8（不迁 PostgreSQL）

**结论：不迁移。**

**理由：**

1. **向量收益与场景不匹配**。pgvector 的 HNSW 优势出现在百万级向量。本项目语料是「已批准纪要条目」——1000 场会议 ≈ 5 万条，仍然很小。这个规模下 **numpy 暴力余弦在 50k × 384 维 float32 上约 10-20 ms**，比"加一个 pgvector 扩展 + 迁移 200 万行数据"的成本低一个数量级。
2. **迁移风险 > 收益**。生产已有真实数据（MySQL 8），迁移涉及：字符集/排序规则差异、`JSON` vs `TEXT` 列形态、迁移窗口、备份回滚预案。**在产品价值尚未验证前做基础设施迁移是错误顺序。**
3. **真正被需要的是"倒排 + 缓存"，不是"向量"**。当前 O(全量) 的根因是**每次查询重建语料**，这与数据库类型无关——MySQL 上做倒排表同样能解决，且这才是本阶段的主要收益。

**保留升级路径（写进架构决策记录 ADR-002）**：当出现以下任一条件时启动 PG 迁移 —— 单租户语料 > 50 万条 / 需要多租户行级隔离 / 需要 `tsvector` 中文分词扩展 / 需要 `LISTEN/NOTIFY` 替代轮询。

**同时要做的事**：把 `content_json` 等 11 个 `Text` 字段里的**核心结构化数据**抽到关系表（§4），让 MySQL 也能承担真实查询。

---

### 2.3 迁移工具：引入 Alembic

当前 `_MIGRATION_COLUMNS` 字典式 DDL 已经不够用——本次升级要新增 **7 张表、13 个字段、9 个索引、2 个唯一约束**，其中包含数据回填（JSON → 关系表）。手写脚本不可回滚、不可版本化、不可在测试库重放。

```
backend/
  alembic.ini
  migrations/
    env.py                 # 从 app.config 读 DATABASE_URL；比对 metadata
    versions/
      0001_baseline.py     # 标记当前 schema 为 baseline（不重建）
      0002_search_index.py # 检索索引表
      0003_minutes_items.py# 纪要结构化宽表 + 回填脚本
      0004_evidence_links.py
      0005_auth_sessions.py # 会话表 + 令牌家族
      0006_jobs_dlq_effects.py
      0007_indexes_and_costs.py
```

**验收**：`alembic upgrade head` 在空库与生产快照上都能成功；`downgrade -1` 在每个版本上可回滚；CI 增加「迁移后 schema == metadata」的一致性断言。

---

### 2.4 检索：应用层倒排 + 版本化缓存 + 可选向量

**目标**：把单次跨会议问答从 **O(全量 JSON 解析 + O(全量 tokenize)** 降到 **O(查询词 postings 交集)**。

**三层架构：**

```
┌─ L1 语料快照缓存（进程内，LRU=2）
│   key = corpus_version（DB 里的单调计数器）
│   value = {inverted_index, df 表, avgdl, chunk 元数据}
│   失效 = approved 版本变更 / 用户可见会议集合变更 → corpus_version++
│
├─ L2 倒排索引（MySQL 表 mt_search_posting，启动时构建进内存）
│   term → [(chunk_id, tf, positions)]
│   BM25 分数在内存里算（不需要每查询访问 DB）
│
└─ L3 向量侧（可选，Phase 3 启用）
    mt_search_chunk.embedding = LONGBLOB (float32)
    numpy 矩阵常驻内存 → 暴力余弦 → top-k
    融合：RRF(k=60)
```

**BM25 参数**沿用现有实现（k1=1.5, b=0.75），**保持打分口径不变**——这样升级前后可以用同一套评测集对比，证明是"同质量、更快"而不是"换了算法"。

**中文分词**：现有二元组切分保留（`_CJK` 大小写不敏感正则 + bigram），作为 L2 索引的 key。

**向量侧**：
- 嵌入模型：`bge-m3`（多语言，中文强）或 `text-embedding-3-small`
- 维度 384（`all-MiniLM-L6-v2`）起步，768（`bge-small-zh`）备选
- 向量来源必须是**已批准纪要的条目文本**（与 BM25 同一 corpus），保证两路召回同源

**重排（可选，Phase 4）**：`bge-reranker-v2-m3`（多语言），仅对 top-50 重排，**超时 500ms 即降级为 RRF 顺序**。

**上线门槛**：100-200 条标注查询集（自然语言提问、人名、议题关键词、时间码），门槛 **Recall@10 ≥ 0.85、MRR ≥ 0.7、nDCG@10 ≥ 0.8**；窄权限用户的零泄漏测试必须通过。

---

### 2.5 任务队列：保留 DB 队列并强化（不引入 Redis/Celery）

**当前实现的正确性评价（要承认）**：`mt_job` 已有 **幂等键唯一约束 + 租约 + fencing + 心跳 + 僵尸回收 + 最大尝试次数**，这比 Celery 的默认配置**更严谨**（Celery 默认 `acks_late=False` + `prefetch_multiplier=4` 是公认的事故源）。

**保留它的理由**：① 生产是 systemd + MySQL，引入 Redis 会扩张运维面；② 队列与业务库同库 → 事务内入队天然一致；③ 现有 `worker.py` 822 行的租约逻辑**已通过测试**。

**必须补的四件事：**

| 补强 | 实现 |
|---|---|
| **延迟重试** | `mt_job.available_at` 字段 + `claim_next_job` 过滤 `available_at <= now()`；退避 `min(3600, 2**attempt * 60)` + 全抖动 |
| **死信表** | `mt_job_dlq`（job_id, kind, error, payload, failed_at, replayed_at）；DLQ 深度进健康检查 + 告警 |
| **幂等效果表** | `mt_job_effect(kind, job_key)` 唯一键；`INSERT ... ON DUPLICATE KEY` 判重，避免重试产生重复副作用 |
| **优雅关闭** | SIGTERM → 停止领新任务 → 跑完手上任务（最多 30s）→ 释放租约 → 退出；systemd 加 `TimeoutStopSec=45` |

**实时/流式路径另走 WebSocket**，不塞进队列（业界共识：实时转写走 WS 直连，队列只负责会后处理）。

---

### 2.6 认证：httpOnly Cookie + Refresh 轮换（这是 SSE 的硬约束）

**关键论点（不只是安全洁癖）**：当前 `Review.vue` 用 `EventSource` 接收 SSE，而 **`EventSource` API 不支持自定义请求头**——这就是为什么现在必须用 `localStorage` 里的 token 拼 query 参数（`events?ticket=...`）。**Cookie 是 SSE 场景下唯一干净的认证方式。** 行业方案（Vexa / Meetscribe / ai-meeting-notetaker）全部用 session cookie。

**目标架构：**

```
POST /auth/login       → Set-Cookie: mt_sid=<opaque session id>; HttpOnly; SameSite=Lax; Secure
                          body: { access_token, expires_in: 900, user }   ← 短期 JWT，仅存内存
POST /auth/refresh     → 轮换 refresh（256-bit 不透明串，DB 只存 SHA-256）
                          复用检测：旧 refresh 二次出现 → 撤销整个令牌家族 + 告警
POST /auth/logout      → 撤销 session + 清 Cookie
```

**数据库：**

```sql
mt_auth_session(id, user_id, created_at, last_seen_at, expires_at, idle_expires_at,
                revoked_at, revoke_reason, ip, user_agent)
mt_refresh_token(id, session_id, token_hash UNIQUE, parent_hash, issued_at,
                 expires_at, used_at, revoked_at)
```

**访问令牌**：JWT 15 分钟，claims 含 `sub / sid / role / jti / exp / iss / aud`，`algorithms=["HS256"]` 显式固定。存**内存**（Pinia store），不落 localStorage；刷新页面用 refresh cookie 换新 access token。

**CSRF**：Cookie 认证的端点要求 `X-CSRF-Token`（double submit），`SameSite=Lax` 作基线。

**登出即时生效**：`mt_auth_session.revoked_at` + 每次鉴权查一次（会话表主键查询，成本极低），彻底解决 P0-S1。

---

### 2.7 观测：OTel + JSON 日志 + Prometheus

**接入清单：**

```
opentelemetry-distro
opentelemetry-instrumentation-fastapi / asgi / httpx / sqlalchemy
opentelemetry-exporter-otlp-proto-http
prometheus-fastapi-instrumentator
python-json-logger
```

**接入顺序（易错点）**：`RequestIDMiddleware`（纯 ASGI，**不要用 BaseHTTPMiddleware**，它会多一层 body 缓冲影响流式响应）→ OTel ASGI middleware → 业务路由。`add_middleware` 后加的在外层。

**三重 ID 职责分离：**

| ID | 来源 | 用途 |
|---|---|---|
| `trace_id` | OTel traceparent | 跨服务追踪，关联日志与指标 |
| `X-Request-ID` | 入口中间件（已存在则透传） | 客户端报障线索、告警去重 |
| `job_id` / `meeting_id` | 业务层 | 会议任务链路关联 |

**必须有的业务指标（这是「运行观测」页真正该有的东西）：**

| 指标 | 类型 | 标签 | 告警阈值建议 |
|---|---|---|---|
| `minutes_job_stage_seconds` | Histogram | `stage=upload/transcribe/diarize/summarize/review` | p95 > 120s |
| `minutes_job_total` | Counter | `kind, outcome` | 失败率 > 5% |
| `minutes_queue_depth` | Gauge | `queue` | > 50 持续 5 分钟 |
| `minutes_queue_age_seconds` | Histogram | `queue` | p95 > 60 |
| `minutes_search_seconds` | Histogram | `leg=bm25/vector/rrf/rerank` | p95 > 500ms |
| `minutes_search_zero_result` | Counter | `leg` | 突增 = 检索退化 |
| `minutes_llm_tokens` | Counter | `purpose, kind` | — |
| `minutes_llm_cost_micros` | Counter | `purpose, model` | 月度预算 |
| `minutes_llm_call_total` | Counter | `purpose, outcome` | 失败率 > 2% |
| `auth_refresh_total` | Counter | `result=ok/reuse_detected/expired` | reuse_detected > 0 立即告警 |
| `mt_dlq_depth` | Gauge | `kind` | > 0 告警 |

**日志规范**：JSON 行，`{ts, level, logger, msg, service, request_id, trace_id, span_id, user_id?, meeting_id?, job_id?}`。
**日志白名单制**：只允许记录字段名与计数，**禁止记录会议内容原文**（会议纪要是敏感数据，必须 allowlist 而非 denylist）。

**采样**：`OTEL_TRACES_SAMPLER=parentbased_traceidratio` + arg=0.1，错误与慢请求在 Collector tail_sampling 里 100% 保留。`/health` `/health/ready` `/metrics` 必须排除出 trace。

---

### 2.8 前端框架：保持 Vue 3.5 + Vite 7

**不迁移到 React/Next.js。** 理由：① 迁移成本 = 重写 862 行模板 + 全部样式，投入产出比极低；② Vue 3.5 + Vite 7 是 2026 年完全主流的栈（同类项目里 Vue 栈与 React 栈数量相当）；③ 当前 bundle 仅 184 kB gzip 64 kB，**性能预算充裕**；④ 真正的问题是设计系统与交互真实性，不是框架。

**但要补齐的能力库：**

```
pinia                        客户端状态（会话、主题、全局通知）
@tanstack/vue-query          服务端状态（缓存、去重、失效、重试、乐观更新）
@tanstack/vue-virtual        长列表虚拟化
echarts (按需引入)           图表
vue-i18n                     国际化
reka-ui (Radix Vue)          无障碍交互基座（Dialog/Select/Tooltip/Tabs/Toast）
@vueuse/core                 已有
```

**状态分工原则**：
- **Pinia**：会话、主题、通知、UI 偏好
- **Vue Query**：会议列表、纪要、行动项、观测数据 —— 所有服务端数据
- **组件本地 state**：表单草稿、展开折叠

---

### 2.9 图表：ECharts 按需引入

**替换手写 SVG**（当前 `Dashboard.vue` 的 `preserveAspectRatio="none"` 会让圆点变形、无 tooltip、无交互）。

**必须按需引入**，否则 157-204 kB 全量包会拖垮首屏：

```ts
// charts/index.ts
import * as echarts from 'echarts/core'
import { LineChart, PieChart, BarChart } from 'echarts/charts'
import { GridComponent, TooltipComponent, LegendComponent, DatasetComponent } from 'echarts/components'
import { CanvasRenderer } from 'echarts/renderers'
echarts.use([LineChart, PieChart, BarChart, GridComponent, TooltipComponent, LegendComponent, DatasetComponent, CanvasRenderer])
```

**图表必须动态 import 成独立 chunk**（不能进 vendor chunk）。

**图表配色必须走设计令牌**（见 §10.2）——一次性消灭 P0-F2 的双轨冲突。

**必须实现的能力**：tooltip（会议数/时长/占比）、图例可点击筛选、空状态、加载骨架、`prefers-reduced-motion` 关闭动画、暗色主题独立色板。

---

### 2.10 MCP：换官方 SDK + 加写能力 + 远程 transport

**当前**：`mcp_server.py` 279 行手写 JSON-RPC over stdio，4 个只读工具。

**目标**：
- 官方 `mcp` Python SDK
- **Streamable HTTP transport**（这样 Claude Code / Cursor / 任意 MCP 客户端可以远程接入，而不是只能本机 stdio）
- **工具扩展到 8 个**：

| 工具 | 类型 | 说明 |
|---|---|---|
| `search_approved_minutes` | 读 | 保持 |
| `ask_approved_minutes` | 读 | 保持，增加 `supersedes` 时效标注 |
| `list_action_items` | 读 | 保持 |
| `get_approved_minutes` | 读 | 保持 |
| `get_review_run` | 读 | **新增**：查看审校运行轨迹与问题清单 |
| `list_pending_reviews` | 读 | **新增**：待人工确认的修订稿 |
| `create_review_run` | 写 | **新增**：发起审校 |
| `approve_review_run` | 写 | **新增**：批准修订（**必须走与 HTTP 相同的证据校验与幂等路径**） |

**写操作的信任边界**：MCP 写操作**不得绕过** HTTP 层的证据校验、审批门与审计记录——通过同一个 service 层调用，不直接碰 ORM。

---

## 3. 目标后端架构蓝图

### 3.1 目录结构

```
backend/app/
├── domain/                        # 纯业务，零框架依赖，可 100% 单测
│   ├── entities/                  # Meeting, MinutesVersion, MinutesItem, ActionItem,
│   │                               # TranscriptSegment, EvidenceLink, AgentRun, Job
│   ├── value_objects/             # OwnerAssignment, DueDate, EvidenceRef, Money
│   ├── policies/                  # 证据绑定策略 / 审批策略 / fail-closed 规则
│   │   ├── evidence_policy.py     # ← 从 evidence.py 抽出的领域规则
│   │   ├── approval_policy.py     # ← 从 agent_graph.py 抽出的判定规则
│   │   └── permission_policy.py
│   ├── events/                    # 领域事件（供 outbox / 通知 / 观测）
│   └── errors.py                  # 领域异常（与 HTTP 状态码解耦）
│
├── application/                   # 用例编排，依赖 ports（Protocol 接口）
│   ├── use_cases/
│   │   ├── ingest_meeting.py      # 上传 → 资产登记 → 转写任务
│   │   ├── transcribe.py          # 分片 → ASR → 版本化片段
│   │   ├── generate_minutes.py    # FRAME 两阶段
│   │   ├── review_minutes.py      # Agent 图编排
│   │   ├── decide_review.py       # 批准/驳回/取消/恢复
│   │   ├── track_action_items.py
│   │   └── answer_question.py     # 跨会议问答（含检索编排）
│   ├── ports/                     # ← 所有外部依赖的抽象
│   │   ├── llm.py                 # LLMProvider Protocol
│   │   ├── asr.py                 # ASRProvider Protocol
│   │   ├── search.py              # SearchIndex Protocol
│   │   ├── repository.py          # Repository Protocol
│   │   ├── storage.py             # ObjectStorage Protocol
│   │   ├── queue.py               # JobQueue Protocol
│   │   └── clock.py
│   └── dto.py                     # 应用层 DTO（与 Pydantic schema 解耦）
│
├── infrastructure/                # 适配器实现
│   ├── db/
│   │   ├── models.py              # SQLAlchemy 2.0 模型（拆分 + 新表）
│   │   ├── repositories/          # 每个聚合一个 Repository
│   │   ├── session.py             # async engine / session 工厂 / 事务边界
│   │   └── unit_of_work.py
│   ├── llm/
│   │   ├── qwen.py                # 连接池 + 重试 + 熔断 + 成本
│   │   └── resilient.py           # 装饰器：重试/熔断/超时/成本核算
│   ├── asr/
│   │   ├── dashscope.py           # 已验证
│   │   ├── funasr.py              # 需真机验证
│   │   ├── whisperx.py            # 需真机验证
│   │   └── bot_capture.py         # 新增：平台侧逐说话人音频
│   ├── search/
│   │   ├── inverted.py            # BM25 倒排
│   │   ├── vector.py              # numpy 向量矩阵
│   │   ├── fusion.py              # RRF
│   │   └── rerank.py              # cross-encoder
│   ├── storage/
│   │   ├── local.py
│   │   └── s3.py                  # MinIO/S3 兼容
│   ├── queue/
│   │   ├── db_queue.py            # 强化版 DB 队列
│   │   └── worker.py              # 消费循环 + 优雅关闭
│   ├── telemetry/
│   │   ├── logging.py             # JSON formatter
│   │   ├── tracing.py             # OTel setup
│   │   └── metrics.py             # Prometheus + 业务指标
│   └── export/
│       ├── docx.py                # ← 从 main.py 抽出
│       ├── pdf.py                 # ← 从 main.py 抽出
│       ├── markdown.py
│       └── evidence_appendix.py   # 新增：证据附录（导出物差异化）
│
├── api/                           # HTTP 层，薄
│   ├── app.py                     # app 工厂 + lifespan
│   ├── deps.py                    # 依赖注入（会话/鉴权/分页/追踪）
│   ├── middleware/
│   │   ├── request_id.py
│   │   ├── security_headers.py    # CSP / HSTS / X-Frame 等
│   │   ├── rate_limit.py
│   │   ├── error_handler.py       # 统一错误响应
│   │   └── body_limit.py
│   ├── routers/
│   │   ├── auth.py  meetings.py  minutes.py  review.py
│   │   ├── actions.py  knowledge.py  admin.py  observability.py
│   │   └── search.py
│   ├── schemas/                   # Pydantic v2 请求/响应
│   └── errors.py                  # HTTP 错误码映射
│
├── mcp/                           # MCP server（官方 SDK）
└── workers/                       # 独立进程入口
```

### 3.2 分层规则（可自动化验证）

参考同类项目里唯一做了对的实践（`ai-meetmind` 的 dependency boundary tests）：

```
domain        ← 不得 import application / infrastructure / api / 任何三方库（除 pydantic）
application   ← 只能 import domain + ports（ports 只依赖 Protocol）
infrastructure← 可以 import application + domain + 一切三方库
api           ← 可以 import application + domain，**不得直接 import infrastructure.models**
```

**落地方式**：CI 增加一条 `pytest` 架构边界测试，用 AST 解析 import 图，违规即失败。这把"分层"从口号变成可执行约束。

### 3.3 请求生命周期（目标）

```
Client
  ↓
nginx (TLS / 限流 / 静态资源)
  ↓
RequestIDMiddleware      → 生成/透传 X-Request-ID，写入 contextvars
  ↓
OTel ASGI Middleware     → 建立 span，提取 traceparent
  ↓
SecurityHeadersMiddleware→ CSP / HSTS / nosniff / frame-options
  ↓
BodyLimitMiddleware      → 请求体上限
  ↓
RateLimitMiddleware      → Redis/DB 滑动窗口（多实例安全）
  ↓
CORS
  ↓
Router → Depends(get_db / current_user / require_admin)
  ↓
  Application UseCase   ← 只调 ports，不碰 SQLAlchemy / httpx
  ↓
  Infrastructure Adapter
  ↓
ErrorHandlerMiddleware   → 统一错误体 + request_id
```

### 3.4 事务边界（修 P1-P5）

**规则：事务只在 infrastructure 层开启，application 层看不到 commit。**

```python
# infrastructure/db/unit_of_work.py
class UnitOfWork:
    async def __aenter__(self):
        self.session = SessionLocal()
        self.session.begin()      # 事务在这里开
        return self
    async def __aexit__(self, exc_type, ...):
        if exc_type: await self.session.rollback()
        else: await self.session.commit()
        await self.session.close()
```

**`ai.py` 的 `finally: self.db.commit()` 必须删除** —— 改为把 `AiCallLog` 的写入交给调用方在同一事务里提交，或用独立 session（`sessionmaker` 的独立实例）单独提交。**这是最容易被忽略的 bug 类型：测试环境永远测不出来。**

### 3.5 模型调用层重建

```python
# infrastructure/llm/resilient.py
class ResilientLLM:
    def __init__(self, provider: LLMProvider, *, max_retries=3, base_delay=1.0):
        self._provider = provider
        self._client = httpx.AsyncClient(          # ← 单例，连接池 + keep-alive
            timeout=httpx.Timeout(connect=10, read=90, write=30, pool=10),
            limits=httpx.Limits(max_connections=20, max_keepalive_connections=10),
        )
        self._breaker = CircuitBreaker(threshold=5, reset_after=30)
        self._cost_table = CostTable()               # model → 每百万 token 单价

    async def call(self, purpose, system, user, schema=None):
        async with self._breaker.guard():
            for attempt in range(self._max_retries):
                try:
                    result = await self._provider.json_call(...)
                    self._cost_table.record(purpose, result.usage)
                    return result
                except RetryableError as exc:
                    if attempt == self._max_retries - 1: raise
                    delay = min(30, (2 ** attempt)) * (0.5 + random.random())  # 全抖动
                    await asyncio.sleep(delay)
```

**必须修的四点：**
1. **连接池**：`httpx.AsyncClient` 单例复用（当前 `httpx.post` 每次新建连接）
2. **重试**：仅对可恢复错误（超时/连接错/429/5xx）重试；**4xx 校验错误立即失败不重试**
3. **熔断**：连续失败 N 次后短路，避免雪崩
4. **成本核算**：`AiCallLog` 加 `cost_micros` 字段，按 model × purpose 记账

**另外必做**：把「每次调用重校验 provider URL 防 SSRF」的现有逻辑**保留**（这是本项目的优秀设计），但把 `validate_provider_url` 提到 adapter 层，application 层不再需要知道。

### 3.6 MCP 层重建

见 §2.10。关键约束：**MCP 写操作必须复用 HTTP 的 service 层**（同一套证据校验、审批门、审计、幂等），不允许 MCP 直接操作 ORM。

---

## 4. 数据模型升级

### 4.1 核心变化总览

| 现有 | 目标 | 理由 |
|---|---|---|
| `mt_minutes_version.content_json` (Text, 纪要全文) | **拆分**：`mt_minutes_item` 结构化宽表 + `content_json` 只留摘要与元数据 | 让纪要可 SQL 过滤/统计/排序 |
| `mt_action_item.evidence_json` (Text) | **升级**：`mt_evidence_link` 关系表 | 证据可查询、可反向追溯 |
| `mt_action_item.owner_name`/`due_text` = "待确认" | **`owner_id` FK + `owner_text` + `needs_confirmation` BOOL；`due_date` DATE + `due_text` + `needs_due_confirmation` BOOL** | 消除哨兵值语义 |
| 无检索表 | **`mt_search_chunk` + `mt_search_posting`** | 解决 O(全量) |
| 无会话表 | **`mt_auth_session` + `mt_refresh_token`** | 解决令牌不可吊销 |
| `mt_job` 无延迟/死信 | **+ `available_at`、`mt_job_dlq`、`mt_job_effect`** | 强化队列 |
| `mt_ai_call_log` 无成本/请求 ID | **+ `cost_micros`、`request_id`、`trace_id`、`retries`、`cached`** | 可观测 |
| 无组织隔离 | **`mt_workspace` + 所有业务表加 `workspace_id`** | 多租户就绪 |

### 4.2 新的纪要结构化宽表

```sql
CREATE TABLE mt_minutes_item (
    id                  BIGINT PRIMARY KEY AUTO_INCREMENT,
    meeting_id          INT      NOT NULL,
    minutes_version_id  INT      NOT NULL,
    workspace_id        INT      NOT NULL,
    section             VARCHAR(16)  NOT NULL,  -- topics/decisions/action_items/open_questions/risks/facts
    ordinal             INT      NOT NULL,
    title               VARCHAR(240) NOT NULL DEFAULT '',
    body                TEXT     NOT NULL,
    owner_id            INT      NULL,
    owner_text          VARCHAR(80) NOT NULL DEFAULT '',
    due_date            DATE     NULL,
    due_text            VARCHAR(80) NOT NULL DEFAULT '',
    needs_confirmation  BOOLEAN  NOT NULL DEFAULT FALSE,
    evidence_count      INT      NOT NULL DEFAULT 0,
    created_at          DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
    KEY idx_item_version (minutes_version_id, section, ordinal),
    KEY idx_item_owner (workspace_id, owner_id, due_date),
    KEY idx_item_due (workspace_id, due_date, needs_confirmation),
    CONSTRAINT fk_item_version FOREIGN KEY (minutes_version_id) REFERENCES mt_minutes_version(id),
    CONSTRAINT fk_item_owner FOREIGN KEY (owner_id) REFERENCES mt_user(id)
);
```

**回填脚本**（Alembic 0003）：从 `content_json` 解析出每条 item 写入此表，`evidence_count` 由 `evidence_segment_ids` 长度得出，`owner_text` 若是 "待确认" 则 `owner_id=NULL` 且 `needs_confirmation=1`。

**效果**：
```sql
-- 现在可以了（以前必须全表读 JSON 在 Python 里数）
SELECT owner_id, COUNT(*) FROM mt_minutes_item
WHERE needs_confirmation = 1 AND section = 'action_items'
GROUP BY owner_id;
```

### 4.3 证据关系表

```sql
CREATE TABLE mt_evidence_link (
    id                BIGINT PRIMARY KEY AUTO_INCREMENT,
    workspace_id      INT NOT NULL,
    minutes_item_id   BIGINT NOT NULL,
    transcript_segment_id INT NOT NULL,
    minutes_version_id INT NOT NULL,
    evidence_hash     CHAR(64) NOT NULL,   -- 快照，保证"证据原文永续"
    quote             TEXT    NOT NULL,     -- 引用时点的原文快照
    speaker_label     VARCHAR(40) NOT NULL,
    start_ms          INT NOT NULL,
    end_ms            INT NOT NULL,
    created_at        DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
    UNIQUE KEY uq_link (minutes_item_id, transcript_segment_id),
    KEY idx_seg (transcript_segment_id)
);
```

**这是本项目护城河的基础设施化**。有了它：
- 「哪些结论引用了片段 X」可查
- 「这条结论的证据原文是什么」可查（不必回表 join）
- 「有哪些结论没有证据」可查（`evidence_count = 0`）
- 证据覆盖率可以由 SQL 直接算出，不需要 Python 循环

### 4.4 检索索引表

```sql
CREATE TABLE mt_search_chunk (
    id               BIGINT PRIMARY KEY AUTO_INCREMENT,
    workspace_id     INT NOT NULL,
    meeting_id       INT NOT NULL,
    minutes_version_id INT NOT NULL,
    minutes_item_id  BIGINT NULL,
    chunk_index      INT NOT NULL,
    heading_path     VARCHAR(240) NOT NULL DEFAULT '',  -- 会议标题 › 议题 › 决策
    content          TEXT NOT NULL,
    embedding        LONGBLOB NULL,     -- float32, 维度见 meta
    embedding_model  VARCHAR(64) NULL,
    created_at       DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
    UNIQUE KEY uq_chunk (minutes_version_id, chunk_index),
    KEY idx_ws_meeting (workspace_id, meeting_id)
);

CREATE TABLE mt_search_posting (
    term        VARCHAR(64) NOT NULL,
    chunk_id    BIGINT NOT NULL,
    tf          INT NOT NULL,
    positions   VARCHAR(255) NOT NULL DEFAULT '',
    KEY idx_term (term),
    KEY idx_chunk (chunk_id)
);

-- 语料版本计数器（缓存失效依据）
CREATE TABLE mt_corpus_version (
    workspace_id INT PRIMARY KEY,
    version      BIGINT NOT NULL DEFAULT 0,
    updated_at   DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP
);
```

### 4.5 会话表

```sql
CREATE TABLE mt_auth_session (
    id           CHAR(36) PRIMARY KEY,
    user_id      INT NOT NULL,
    created_at   DATETIME NOT NULL,
    last_seen_at DATETIME NOT NULL,
    expires_at   DATETIME NOT NULL,
    idle_expires_at DATETIME NOT NULL,
    revoked_at   DATETIME NULL,
    revoke_reason VARCHAR(32) NULL,
    ip           VARCHAR(64) NULL,
    user_agent   VARCHAR(255) NULL,
    KEY idx_user (user_id, revoked_at)
);

CREATE TABLE mt_refresh_token (
    id          BIGINT PRIMARY KEY AUTO_INCREMENT,
    session_id  CHAR(36) NOT NULL,
    token_hash  CHAR(64) NOT NULL,     -- sha256(raw)，绝不存明文
    parent_hash CHAR(64) NULL,
    issued_at   DATETIME NOT NULL,
    expires_at  DATETIME NOT NULL,
    used_at     DATETIME NULL,
    revoked_at  DATETIME NULL,
    UNIQUE KEY uq_hash (token_hash),
    KEY idx_session (session_id)
);
```

### 4.6 队列补强表

```sql
CREATE TABLE mt_job_dlq (
    id BIGINT PRIMARY KEY AUTO_INCREMENT,
    job_id INT NOT NULL,
    kind VARCHAR(40) NOT NULL,
    error TEXT NOT NULL,
    payload_json TEXT NOT NULL,
    failed_at DATETIME NOT NULL,
    replayed_at DATETIME NULL,
    KEY idx_kind (kind, replayed_at)
);

CREATE TABLE mt_job_effect (
    job_kind VARCHAR(40) NOT NULL,
    job_key  VARCHAR(160) NOT NULL,
    created_at DATETIME NOT NULL,
    PRIMARY KEY (job_kind, job_key)
);
```

### 4.7 索引补全清单

| 表 | 索引 | 服务的查询 |
|---|---|---|
| `mt_minutes_version` | `(meeting_id, status, version DESC)` | 取最新 approved/draft |
| `mt_agent_run` | `(minutes_version_id)` | 按纪要版本查运行 |
| `mt_agent_run` | `(status, created_at DESC)` | 待确认列表 |
| `mt_action_item` | `(status, due_date)` | 逾期/本周到期 |
| `mt_action_item` | `(minutes_version_id)` | 按版本查行动项 |
| `mt_minutes_item` | `(workspace_id, owner_id, due_date)` | 「我负责的」 |
| `mt_ai_call_log` | `(purpose, created_at DESC)` | 按用途的调用趋势 |
| `mt_transcript_segment` | `(meeting_id, version, is_current)` | 取当前版本片段 |

---

## 5. 检索层重建（核心）

### 5.1 现状 vs 目标

| | 现状 | 目标 |
|---|---|---|
| 语料构建 | 每次查询全量加载 + 解析 JSON | 变更时增量构建，版本化缓存 |
| 打分 | 每查询对全部文档 tokenize | 只遍历查询词的 postings |
| 复杂度 | O(全量条目 × 片段) | O(postings 交集) + O(chunk 数) 缓存 |
| 语义 | 纯 BM25 | BM25 + 向量 + RRF + 可选重排 |
| 时效 | 无 | `supersedes` 链 + 按会议日期标注 |
| 质量保证 | 无评测 | 100-200 条标注集 + Recall/MRR/nDCG 门槛 |

### 5.2 语料构建与失效

```
语料构成单元（chunk）：
  会议标题 › 议题标题 › 条目正文  [+ 证据片段原文]
  —— 与现有 approved_corpus 的 document 字段保持一致，保证打分可比
```

**失效触发**（任一发生 → `mt_corpus_version.version += 1`）：
- 新的纪要版本被批准
- 纪要版本被撤回/驳回
- 说话人重命名（影响引用文本）
- 可见会议集合变化（成员权限变更）

**缓存策略**：
- 进程内 LRU 保留 2 个版本的语料索引
- 版本号检查用 `SELECT version FROM mt_corpus_version WHERE workspace_id=?`（单行主键查询，亚毫秒）
- Worker 进程在写入批准动作后主动 bump 版本，API 进程通过版本号感知

### 5.3 混合检索流程

```
用户提问
   ↓
[权限过滤前置] workspace_id / owner 过滤 —— 必须在打分之前
   ↓
┌─ BM25 路 ─────────────────┐   ┌─ 向量路（Phase 3）────────────┐
│ postings 交集 → top 50      │   │ embedding → numpy 余弦 → top 50 │
│ df/avgdl 来自缓存           │   │ （矩阵常驻内存）                │
└─────────────┬───────────────┘   └───────────────┬───────────────┘
              ↓                                   ↓
         RRF 融合：score = Σ 1/(60 + rank_i)
              ↓
         [重排 Phase 4] 仅对 top 20~50，超时 500ms 降级为 RRF 顺序
              ↓
         证据门槛：每条结果必须能解析出可点击的 segment 引用
              ↓
         返回 hits + citations（meeting / version / speaker / timestamp / quote / hash）
```

**权限过滤必须前置**：这是硬性要求（业界方案的共识），且需要「窄权限用户跑全量查询，返回结果不得出现无权限内容」的零泄漏测试。

### 5.4 决策时效（supersedes）

新增 `mt_decision_lineage`：

```sql
CREATE TABLE mt_decision_lineage (
    id BIGINT PRIMARY KEY AUTO_INCREMENT,
    workspace_id INT NOT NULL,
    topic_key VARCHAR(120) NOT NULL,   -- 议题归一化键
    minutes_item_id BIGINT NOT NULL,
    meeting_id INT NOT NULL,
    decided_at DATETIME NOT NULL,
    supersedes_id BIGINT NULL,
    is_current BOOLEAN NOT NULL DEFAULT TRUE,
    KEY idx_topic (workspace_id, topic_key, decided_at DESC),
    KEY idx_current (workspace_id, topic_key, is_current)
);
```

检索返回时，若同一 `topic_key` 存在多条记录，**标记哪条已被推翻**，并在答案里注明「该结论在 2026-11-05 的会议中已被更新」。

### 5.5 质量评测

```
backend/eval/
├── datasets/
│   ├── retrieval_qa.jsonl     # 150 条：query / relevant_chunk_ids / expected_citations
│   ├── refusal_qa.jsonl       # 50 条：无答案问题，期望拒答
│   └── temporal_qa.jsonl      # 30 条：跨会议时效问题
├── run_eval.py                # 输出 Recall@5/10/20、MRR、nDCG@10、拒答准确率、零泄漏断言
└── baseline.json              # 升级前基线（用于对比）
```

**上线门槛**：Recall@10 ≥ 0.85、MRR ≥ 0.7、nDCG@10 ≥ 0.8、拒答准确率 ≥ 0.95、零泄漏测试 100% 通过。

---

## 6. API 契约升级

### 6.1 统一分页

```jsonc
// GET /api/v2/meetings?limit=20&offset=0&sort=-starts_at&status=ended&q=搜索词
{
  "items": [ ... ],
  "page": { "limit": 20, "offset": 0, "total": 137, "has_more": true },
  "meta": { "request_id": "..." }
}
```

- **过滤全部下推到 SQL**（修 P0-P3：现在是"先取前 200 条再在内存里搜"）
- `total` 用 `COUNT(*)` 单独查询（不用 `len(items)`）
- 排序白名单枚举，防止任意字段排序

### 6.2 统一错误体

```jsonc
{
  "error": {
    "code": "MEETING_FORBIDDEN",
    "message": "该会议不存在或无权访问",
    "details": { "field": "meeting_id" },
    "request_id": "01HQ..."
  }
}
```

错误码枚举集中在 `api/errors.py`，前端可按 code 做精确处理（而不是匹配中文 message）。

### 6.3 SSE 规范化

```jsonc
// GET /api/v2/review-runs/{id}/events
event: run.snapshot
id: 128
data: {"run": {...}}

event: run.step
id: 129
data: {"step": {...}}

event: heartbeat
data: {"ts": "..."}
```

- **支持 `Last-Event-ID`** → 断线续传（当前断开后只能整页重拉）
- **心跳间隔 15s**（防 nginx `proxy_read_timeout` 断连）
- **事件类型化**（当前只有一个 `run` 事件，前端靠全量 JSON 覆盖）
- **票据改为 session 鉴权**（Cookie）→ 不再需要 query string 传 ticket

### 6.4 批量端点

```
POST /api/v2/action-items/bulk-update   { ids: [...], patch: { status: "done" } }
POST /api/v2/meetings/bulk-archive       { ids: [...] }
POST /api/v2/review-runs/bulk-cancel     { ids: [...] }
```

批量操作是市场产品的标配（运营/管理员场景），当前只能逐条点击。

### 6.5 导出物升级（差异化机会）

导出物是**产品价值最直接的承载面**。当前导出 docx/pdf/md，方案 §2.10 提到「证据附录」：

**新版导出结构：**
1. 封面页：会议标题 / 时间 / 参会人 / 纪要版本 / 生成来源（模型 or 规则） / 人工确认状态
2. 正文：摘要 / 议题 / 决策 / 行动项 / 待确认 / 风险
3. **证据附录**（差异化）：每条结论下方缩进引用 → `【SEG 123】03:42 张三：「……原文……」`
4. **可信度区块**：证据覆盖率 / 待确认项数 / 审校问题数 / 审校评分
5. 页脚：`由 MinutesTrace 生成 · 修订由人确认后生效 · 文档 ID: xxx`

同时修复 P3-F1：文件名改为 `会议纪要 - {会议标题} - {日期}.docx`。

---

## 7. 可观测性体系

见 §2.7 的接入清单与指标表。这里补充**「运行观测」页的目标形态**：

```
┌─────────────────────────────────────────────────────────────┐
│ 运营总览                                                       │
│  [队列深度 12] [今日任务 47] [失败率 1.2%] [DLQ 0] [LLM 成本 ¥3.42] │
├──────────────────────────┬──────────────────────────────────┤
│ 任务阶段耗时（p50/p95）    │ 失败原因分布                       │
│  ▓▓▓▓▓░░ 转写 42s/180s    │  ▓▓▓ ASR 超时 12                  │
│  ▓▓░░░░ 摘要 8s/35s      │  ▓▓ 证据校验失败 5                 │
├──────────────────────────┼──────────────────────────────────┤
│ 模型调用趋势（按 purpose）  │ 检索质量（Recall@10 趋势）        │
│  ▁▃▅▂▇                    │  ▁▂▃▃▅▆  （零结果率告警）        │
├──────────────────────────┴──────────────────────────────────┤
│ 实时任务流：正在跑什么 / 排队什么 / 谁在工作                   │
└─────────────────────────────────────────────────────────────┘
```

**改造要点**：当前 `/assistant/observability` 返回的是原始 AI 调用记录列表（业务表），不是观测。目标页面必须给出**指标 + 趋势 + 异常定位**，并支持点击下钻到具体任务。

---

## 8. 任务与异步体系

### 8.1 保留 DB 队列的四项补强

见 §2.5 表格。补充**关键的调度细节**：

```python
# infrastructure/queue/db_queue.py —— claim 时应用延迟与退避
def claim_next_job(session, worker_id, lease_seconds):
    now = utcnow()
    stmt = (
        select(Job)
        .where(
            Job.status == "queued",
            Job.available_at <= now,
            (Job.lease_expires_at.is_(None)) | (Job.lease_expires_at < now),
        )
        .order_by(Job.available_at.asc(), Job.id.asc())
        .limit(1)
        .with_for_update(skip_locked=True)   # MySQL 8 支持 SKIP LOCKED
    )
```

- `available_at` 支持**延迟重试**（退避：`min(3600, 2**attempt * 60) * 全抖动`）
- `with_for_update(skip_locked=True)` 保证多 worker 不抢同一任务（**MySQL 8 原生支持**）
- DLQ：超过 `job_max_attempts` → 写入 `mt_job_dlq` 并置 status='dead'

### 8.2 幂等效果表

```python
def apply_effect(session, kind: str, key: str, fn):
    """同一 (kind, key) 只执行一次。重试安全。"""
    inserted = session.execute(
        insert(JobEffect).values(job_kind=kind, job_key=key)
        .on_duplicate_key_update(job_key=key)   # MySQL
    )
    if inserted.rowcount == 0:
        return False          # 已执行过，跳过
    fn()
    return True
```

**典型 key**：`summary:meeting:9821:v2`、`transcribe:asset:4417:attempt-independent`。

### 8.3 优雅关闭

```python
# worker.py
_shutdown = asyncio.Event()

def handle_sigterm(signum, frame):
    _shutdown.set()          # 停止领新任务
    # 当前任务跑完（最多 30s）后释放租约并退出

async def run_forever(self):
    while not _shutdown.is_set():
        job = self.claim()
        if job is None:
            await asyncio.sleep(POLL_INTERVAL); continue
        await self.process(job)
    # 退出前：把所有本 worker 持有的 lease 置为过期，让别的 worker 立即接手
```

systemd 配套：`TimeoutStopSec=45`、`KillSignal=SIGTERM`。

### 8.4 SSE 与队列解耦

**当前**：SSE 端点轮询 DB 拿 run 状态。
**目标**：run 状态变化时**写领域事件** → outbox 表 → SSE 推送。好处：
- 推送不再依赖轮询间隔（当前有延迟）
- 事件天然带 `event_id`，支持 `Last-Event-ID` 断线续传
- 领域事件同时进审计日志与指标

```sql
CREATE TABLE mt_event_outbox (
    id BIGINT PRIMARY KEY AUTO_INCREMENT,
    workspace_id INT NOT NULL,
    topic VARCHAR(64) NOT NULL,     -- review_run / job / minutes
    aggregate_id INT NOT NULL,
    event_type VARCHAR(64) NOT NULL,
    payload_json TEXT NOT NULL,
    created_at DATETIME NOT NULL,
    published_at DATETIME NULL,
    KEY idx_pending (published_at, id)
);
```

---

## 9. 安全体系升级

| # | 问题 | 方案 | 验收 |
|---|---|---|---|
| 1 | P0-S1 令牌不可吊销 | 会话表 + refresh 轮换 + 复用检测 | 登出后旧 access token **立即**失效；旧 refresh 二次使用 → 整族撤销 + 告警 |
| 2 | P1-S2 token 在 localStorage | access token 只在内存；refresh 走 httpOnly Cookie | `localStorage` 中无任何凭证（自动化断言） |
| 3 | P1-S3 bcrypt 无显式 rounds | `bcrypt.gensalt(rounds=12)` 显式声明 + 迁移路径 | 代码中无隐式默认 |
| 4 | P1-S4 导航权限不一致 | 路由 meta.roles + 后端统一 `require_admin`；前端按 role 隐藏入口 | 非 admin 登录后侧栏不出现管理项；直接访问 URL 被前端重定向 + 后端 403 |
| 5 | P2-S5 无 CSP | 中间件下发 CSP；`script-src 'self'`；字体改本地自托管 | 浏览器 console 无 CSP violation |
| 6 | P2-S6 无统一中间件 | 加 BodyLimit / SecurityHeaders / ErrorHandler / RateLimit | 4 个中间件有单测 |
| 7 | P2-S7 无审计事件 | 领域事件统一落 `mt_event_outbox` + 审计查询端点 | 「谁在何时批准了哪条纪要」可查 |
| 8 | 上传配额 | 保留现有；补 `workspace` 维度 | 多租户配额隔离 |
| 9 | 令牌泄露应急 | 提供「管理员强制下线所有会话」端点 | 一个操作踢掉全部设备 |

**保留不动的现有安全能力**（§质检 §4 P3-S8 全表）：Prompt 注入双层隔离、SSRF 每次调用重校验、JSON Schema strict + 二次校验、越权 404 防枚举、生产 fail-closed 启动校验、上传配额 + 幂等键 + sha256 去重。

---

## 10. 前端设计系统重建

### 10.1 现状问题与目标

| 现状 | 目标 |
|---|---|
| 两套令牌并存（`--teal/--coral` vs `--app-*`），7 个死令牌 | **单一来源**：JSON → 语义映射 → CSS 变量 |
| 305 处硬编码 hex | 目标 **≤ 10 处**（仅允许在 token 定义文件内） |
| 十余个选择器被重复定义（`.product-shell` 30 次） | 每个选择器**只定义一次**，无覆盖 |
| 无主题 | **light / dark / system 三态** + 首帧防闪烁 |
| `focus-visible` 0 处 | 全局焦点环，WCAG 2.4.7 通过 |
| Google Fonts `@import` 阻塞 | **本地自托管字体**（`fontsource`）+ `font-display: swap` |
| `backdrop-filter` 10 处 | 收敛到 **≤ 1 处**（仅 topbar 桌面端，且走 `@supports` 回退） |

### 10.2 令牌管线

```
frontend/src/design/tokens/
├── primitive.json        # 原始色板：blue-500 / slate-100 / red-500 ...
├── semantic.light.json   # 语义映射：--color-bg / --color-text / --color-border ...
├── semantic.dark.json    # 暗色映射
├── typography.json
├── spacing.json
└── radius.json
        ↓  (构建期脚本 build-tokens.mjs，无需额外依赖)
frontend/src/styles/tokens.css        # :root { --color-*: ... }
frontend/src/styles/tokens-dark.css   # [data-theme="dark"] { --color-*: ... }
```

**语义令牌清单（最小集，≤ 40 个）：**

```
颜色: --color-bg / --color-bg-subtle / --color-surface / --color-surface-raised
      --color-border / --color-border-strong
      --color-text / --color-text-secondary / --color-text-muted / --color-text-inverse
      --color-primary / --color-primary-hover / --color-primary-subtle / --color-on-primary
      --color-success / --color-warning / --color-danger / --color-info (+ 各自 -subtle)
      --color-chart-1..8
排版: --font-sans / --font-mono / --text-xs..--text-3xl / --leading-tight|normal|relaxed / --weight-*
间距: --space-1..--space-12
圆角: --radius-sm|md|lg|xl|full
阴影: --shadow-sm|md|lg / --focus-ring
动效: --duration-fast|base|slow / --ease-out|in-out
```

**品牌色决策**：当前生产用的是**珊瑚橙 + 深墨绿 + 米白**（`--coral #ff9271` / `#213a3b` / `#fffdf8`），而 `--app-blue #3568f5` 那套是另一套设计稿的残留。**以生产实际观感为准，保留珊瑚橙/墨绿/米白作为品牌三色**，把 `--app-blue` 系列废弃。这条决策要写进 ADR，避免反复。

### 10.3 主题系统

```html
<!-- index.html <head> 内联，防首帧闪烁 -->
<script>
  (function () {
    try {
      var t = localStorage.getItem('mt-theme') || 'system';
      var dark = t === 'dark' || (t === 'system' &&
        window.matchMedia('(prefers-color-scheme: dark)').matches);
      document.documentElement.dataset.theme = dark ? 'dark' : 'light';
      document.documentElement.style.colorScheme = dark ? 'dark' : 'light';
    } catch (e) {}
  })();
</script>
```

- 三态：`system` / `light` / `dark`，`system` 时**不写** `data-theme`（交给媒体查询）
- 切换时同步 `color-scheme`（否则滚动条/原生控件仍是浅色）
- 持久化用 `try/catch`（隐私模式会抛错）

### 10.4 焦点可见性（WCAG 2.4.7）

```css
:focus-visible {
  outline: 2px solid var(--color-primary);
  outline-offset: 2px;
  border-radius: var(--radius-sm);
}
:focus:not(:focus-visible) { outline: none; }
```

配套：所有可交互元素有 `aria-label` 或可见文本；焦点环对比度 ≥ 3:1。

### 10.5 组件基座

用 **reka-ui**（Radix Vue 的社区分支）提供无障碍基座（Dialog / Select / Tabs / Tooltip / Toast / Dropdown），样式全部走令牌。

**必须自建的业务组件**（不要用通用库凑）：
`DataTable`（排序 + 分页 + 虚拟滚动 + 列宽 + 空态 + 加载骨架）· `EvidenceChip`（证据引用徽标，可点击回原文）· `DiffBlock`（差异对比）· `StatusBadge`（状态映射**唯一来源**）· `ScoreRing`（评分环）· `JobProgress`（任务进度）· `EmptyState` / `ErrorState` / `Skeleton` 三件套。

### 10.6 状态标签单一来源

修 P2-F5：把 `statusLabel` / `statusText` 两份不一致的映射合并到 `design/status.ts`：

```ts
export const MEETING_STATUS: Record<string, { label: string; tone: Tone }> = {
  draft:     { label: '草稿',   tone: 'neutral' },
  scheduled: { label: '待开始', tone: 'info' },
  live:      { label: '进行中', tone: 'primary' },
  ended:     { label: '已结束', tone: 'success' },
  archived:  { label: '已归档', tone: 'neutral' },
}
export const REVIEW_STATUS = { queued: '排队中', running: '复核中', waiting_human: '待人工确认', approved: '已批准', rejected: '已驳回', cancelled: '已取消', failed: '运行失败' }
export const JOB_STATUS = { ... }
```

**未知状态必须兜底为「未知状态」而非透出原始英文。**

### 10.7 字体本地化

```bash
npm i @fontsource-variable/inter @fontsource-variable/jetbrains-mono
```

- 删除 `@import url('https://fonts.googleapis.com/...')`
- `font-display: swap` 防 FOIT
- 中文回退：`'Inter Variable', 'PingFang SC', 'Microsoft YaHei', sans-serif`
- 字体子集化（中文不需要全量字重）——用 `@fontsource` 的 unicode-range 分片即可

### 10.8 性能预算（写进 CI）

| 项 | 预算 |
|---|---|
| 首屏 JS（gzip） | ≤ 120 kB（当前 64.38 kB，留出图表/虚拟列表空间） |
| 首屏 CSS（gzip） | ≤ 25 kB（当前 14.54 kB） |
| LCP | ≤ 2.0 s |
| INP | ≤ 200 ms |
| CLS | ≤ 0.05 |
| 字体请求 | 0 个跨域请求 |

用 `lighthouserc.json` + CI 门槛，超预算即失败。

---

## 11. 前端功能重建

### 11.1 消除全部假交互（修 P0-F1）

| 假交互 | 目标实现 |
|---|---|
| `⌘ K` 搜索徽标 | **实现真命令面板**：`Cmd/Ctrl+K` 打开，全局搜索会议/纪要/行动项 + 快捷跳转（reka-ui Dialog + 模糊搜索） |
| Dashboard「近 30 天」「全部状态」 | **真筛选器**：日期范围选择 + 状态下拉，**下推到 API**（`/dashboard?from=&to=&status=`） |
| 「数据已同步 · 刚刚」 | **真实值**：取请求完成时间 → 「刚刚 / N 分钟前」，并在窗口聚焦时刷新 |
| ModuleCenter 搜索框 | **每个模块都可搜**：后端各端点支持 `q` 参数并下推到 SQL |
| 状态筛选只对 minutes | **所有模块统一筛选条**，按模块动态显示可用筛选项 |
| `scheduled` 进度 100% | **进度按真实语义计算**：待开始 = 0%，进行中按阶段推进 |

### 11.2 首页重做：从「数据总览」到「待核验的结论」

```
┌───────────────────────────────────────────────────────────────┐
│ 早上好 · 今天有 3 条纪要待你确认                                │
│ [ 查看待确认 ]  [ 新建会议 ]                                    │
├───────────────────────────────────────────────────────────────┤
│ 待你确认（3）                                                  │
│ ┌───────────────────────────────────────────────────────────┐ │
│ │ Q4 产品复盘与增长计划     ● 等待人工确认   证据覆盖 92%   │ │
│ │ 3 个问题待解决 · 上次审校 08:12              [ 打开复核台 ] │ │
│ └───────────────────────────────────────────────────────────┘ │
├───────────────────────────────────────────────────────────────┤
│ 我的行动项（5）        │  会议节奏（近 7 天）                  │
│ [ ] 确认季度口径 - 12/20  │  ▁▃▅▂▇▄                          │
│ [ ] 回复客户报价 - 明天   │                                   │
└───────────────────────────────────────────────────────────────┘
```

**关键设计原则**：把「需要人做事的事」放在最上面，指标和图表降为辅助。当前首页是「4 个 KPI + 3 个装饰图表」，信息密度低且不驱动行动。

### 11.3 长列表虚拟化

- 转写稿（600-900 段/场）→ `@tanstack/vue-virtual`
- 行动项列表（跨会议）→ 虚拟滚动
- 表格 → 行虚拟化（`DataTable` 内建）
- **固定行高优先**；转写片段高度随文本变化 → 用 `measureElement` 动态测量
- 骨架屏行高与真实行高一致（防 CLS 恶化）

### 11.4 数据表格统一（`DataTable`）

必备能力：**排序**（服务端）· **分页**（服务端）· **列宽拖拽** · **固定列** · **行选择 + 批量操作**（接 §6.4 批量端点）· **空状态** · **加载骨架** · **错误重试** · **密度切换**（紧凑/舒适）。

当前 `ModuleCenter.vue` 的 5 张表全部无排序无分页、操作列 7 按钮平铺。

### 11.5 危险操作与反馈

- 归档 / 驳回 / 停用模型 / 修改 Prompt → **确认对话框**，必须填写原因（归档/驳回），原因进审计日志
- 所有异步操作 → **按钮 loading 态 + 禁用重复点击** + 成功/失败 **Toast**
- 当前 `selfCheck/archive/saveModel/exportFile` **四个函数全部无 try/catch**（P2-F4）

### 11.6 国际化

- `vue-i18n`，初始 `zh-CN` + `en`
- 抽取所有硬编码文案（约 200+ 条）
- kicker 类装饰性英文（`Meeting rhythm` 等）统一口径：中文界面全中文
- 日期/数字用 `Intl.DateTimeFormat` / `Intl.NumberFormat`（`zh-CN` 默认格式目前是手写 `.slice(0,10)`）

### 11.7 可访问性

- 全局 `focus-visible`（§10.4）
- axe-core 自动化扫描进 CI（0 violations 门槛）
- 语义化标签：`<nav> <main> <header> <table>`、`<button>` 而非 `<div @click>`
- 状态变更用 `aria-live="polite"` 播报
- 图表提供**文字替代**（`aria-label` + 数据表视图切换）
- 色彩对比度 ≥ 4.5:1（正文）/ 3:1（大字与图形）

### 11.8 SSE 客户端封装

统一 `useEventStream()` composable：
- 自动重连 + **指数退避**
- `Last-Event-ID` 断线续传
- 心跳保活
- 页面隐藏时保持连接（后台标签页）
- 组件卸载时正确清理

当前 `Review.vue` 的 SSE 逻辑是组件内联的，且 `onerror` 里 `setTimeout` 无退避、无最大重试次数。

---

## 12. 测试与质量门禁

### 12.1 保留并扩建后端测试（现有 87 用例是强项）

```
backend/tests/
├── domain/          # 纯领域规则单测（evidence_policy / approval_policy）
├── application/     # 用例级测试（mock ports，不碰 DB）
├── integration/     # DB 集成（真实 MySQL，不是 SQLite）
├── contract/        # OpenAPI ↔ 实现一致性
├── eval/            # 检索质量评测（§5.5）
└── boundaries/      # 架构边界测试（§3.2）
```

**关键增量**：
1. **现有测试全部保留**，重构时逐条迁移，不允许「重构顺便删测试」
2. **领域规则单测**（不依赖 DB，毫秒级）——这是四层拆分最大的收益
3. **集成测试跑真实 MySQL**（当前 SQLite 与 MySQL 行为有差异——这在 CareNexus 项目里已经付出过代价）
4. **架构边界测试**（AST import 检查）
5. **迁移一致性测试**（`alembic upgrade head` 后 schema == metadata）
6. **检索评测**（§5.5）

### 12.2 前端测试

```
frontend/
├── e2e/                     # Playwright
│   ├── auth.spec.ts
│   ├── meeting-flow.spec.ts     # 上传→转写→纪要→复核→批准→导出（完整闭环，扩展现有 closure-e2e）
│   ├── review-approve.spec.ts   # 核心护城河路径
│   ├── action-items.spec.ts
│   ├── permissions.spec.ts       # 成员 vs 管理员
│   └── a11y.spec.ts             # axe 扫描
├── visual/                  # 视觉回归（Playwright 截图比对）
└── unit/                    # Vitest + @vue/test-utils（design/status.ts 等纯函数优先）
```

**新增关键用例（当前完全没有）**：
- **权限矩阵**：成员访问管理页 → 前端重定向 + 后端 403
- **护城河路径**：证据缺失的纪要**不能**被批准（回归保护）
- **失败路径**：模型不可用 → 纪要标记为「规则回退」且**必须**人工确认
- **登出失效**：登出后旧 token 立即 401

### 12.3 CI 门禁

```
后端: ruff → mypy(strict, 目标层) → pytest + coverage ≥ 85 → 迁移一致性 → 架构边界
      → pip-audit → 检索评测门槛
前端: vue-tsc(strict) → eslint + stylelint → vitest → build → playwright → axe → Lighthouse 预算
基建: 依赖许可证扫描 → 镜像漏洞扫描（Trivy）
```

**新增硬门禁**：
- **禁止硬编码色值**（stylelint 规则 + CI 脚本扫描 `styles/` 目录 hex 数量）
- **禁止 `localStorage` 存凭证**（静态断言）
- **设计令牌必须被引用**（无未使用的 token）

---

## 13. 分阶段路线图

> 每个阶段独立可发布、独立可验收。**不追求一次性大重写**——但 Phase 1-3 是不可绕过的地基。

### Phase 0 · 地基与观测（1 周）

**目标**：让后面每一步都可观测、可验证。

| 任务 | 验收标准 |
|---|---|
| 结构化 JSON 日志 + `X-Request-ID` 中间件 + contextvars | 每个 API 请求的日志都带 `request_id`；X-Request-ID 从响应头返回 |
| OTel SDK + FastAPI/httpx/SQLAlchemy instrumentation | `/api/minutes/*` 能看到完整 span 树；trace_id 与日志关联 |
| Prometheus + 业务指标（队列深度/任务耗时/失败率） | `/metrics` 暴露 ≥ 10 个业务指标 |
| `AiCallLog` 加 `cost_micros` / `request_id` / `trace_id` | 观测页能显示本月 LLM 成本 |
| 统一错误体 + 错误码枚举 | 所有 4xx/5xx 返回统一结构 + request_id |
| **基线性能基准测试**（新增） | 记录当前 N=4/50/500 场会议下的 Dashboard 与问答耗时，作为改造对照 |
| 建立 `minutestrace-eval` 检索标注集（150 条） | 评测脚本可跑，产出当前 Recall/MRR 基线 |

**产出**：可观测的地基 + 两份基线数据（性能 + 检索质量）。

---

### Phase 1 · 后端解耦（2-3 周）

**目标**：`main.py` 从 1978 行降到 < 300 行（只剩 app 工厂 + 装配）。

| 任务 | 验收标准 |
|---|---|
| 引入 Alembic + baseline 迁移 | `alembic upgrade head` 在空库/生产快照均可回滚 |
| 抽 `domain/policies`（证据/审批/权限规则） | 规则单测 < 5ms 跑完，不依赖 DB |
| 抽 `application/use_cases` + `ports` | use case 测试用 mock ports，无 DB 依赖 |
| 抽 `infrastructure/export`（docx/pdf/md） | 导出物输出与重构前**逐字节一致**（回归对比） |
| 抽 `infrastructure/llm`（连接池 + 重试 + 熔断 + 成本） | 模型调用 P95 延迟下降；连续故障触发熔断可观测 |
| **修 `ai.py` 的 `finally` 提前提交** | 加回归测试：外层事务回滚后 `AiCallLog` 不落库 |
| 抽 `api/routers` + 中间件 | 47 个路由按域拆分，行为不变（E2E 全绿） |
| 架构边界测试 | 违规 import 即 CI 失败 |
| `mcp_server` 解除对 `main` 的反向依赖 | 无循环依赖 |

**产出**：分层清晰的后端 + 全部现有测试保持绿。

---

### Phase 2 · 数据模型与检索重建（2-3 周）

**目标**：解决 O(全量)，把纪要变成可查询数据。

| 任务 | 验收标准 |
|---|---|
| `mt_minutes_item` 结构化宽表 + 回填 | 回填后 SQL 聚合结果与原 Python 循环结果**逐项一致** |
| `mt_evidence_link` 关系表 + 回填 | 证据覆盖率由 SQL 算出，数值与现有一致 |
| 消除 `"待确认"` 哨兵 → `needs_confirmation` BOOL | 全库无 `"待确认"` 字面量（`owner_text` 除外） |
| 索引补全（§4.7） | 关键查询 `EXPLAIN` 命中索引，无全表扫描 |
| `mt_search_chunk` + `mt_search_posting` + 倒排索引 | 检索走 postings，**不再全量 tokenize** |
| 语料版本化缓存（`mt_corpus_version`） | 批准新纪要后，语料版本自动 bump，缓存失效可观测 |
| 统一分页 + 过滤下推 SQL | 「搜索第 201 条以后的会议」能找到；`total` 真实 |
| Dashboard 改 SQL 聚合 + 时间窗 | Dashboard 响应时间与数据量**解耦**（1 万场会议仍是 < 200ms） |
| 检索评测达标 | Recall@10 ≥ 0.85、MRR ≥ 0.7、nDCG@10 ≥ 0.8 |

**产出**：性能结构性解决 + 数据可查询。

---

### Phase 3 · 前端设计系统重建（2-3 周）

**目标**：视觉与交互达到市场先进水平。

| 任务 | 验收标准 |
|---|---|
| 令牌管线（JSON → 语义 → CSS） | `styles/` 目录硬编码 hex ≤ 10 处（仅 token 文件内） |
| 主题系统（light/dark/system）+ 防闪烁 | 切换无闪烁；首帧即正确主题；`color-scheme` 同步 |
| 深色主题视觉完整 | 全部页面在深色下无「白底黑块」 |
| CSS 去叠写 | 每个选择器只定义一次；删除三处历史覆盖层 |
| 字体本地化 | 0 个跨域字体请求；`font-display: swap` |
| 全局 `focus-visible` | axe 0 violations |
| `DataTable` 组件（排序/分页/批量/空态/骨架） | 全部表格统一使用 |
| 状态标签单一来源 | 无状态显示原始英文 |
| 图表替换（ECharts 按需 + 令牌配色 + tooltip + 交互） | 折线图无变形；tooltip 可用；图表配色走令牌 |
| 骨架屏 + 虚拟列表 | 转写 900 段 DOM 节点 < 100 |
| 危险操作确认 + Toast + loading 态 | 所有破坏性操作有确认；所有异步操作有反馈 |
| 移除全部假交互（§11.1） | 逐项验收，**不允许残留静态假控件** |
| 清理作业文案 | 「按课程参考的模块化工作台」等表述清零 |
| Lighthouse 预算进 CI | 预算全项通过 |

**产出**：视觉与体验达标。

---

### Phase 4 · 护城河放大与协作能力（2 周）

**目标**：把「独立 Review Agent 校验」从隐藏功能变成产品主张。

| 任务 | 验收标准 |
|---|---|
| 首页重做为「待核验的结论」 | 首页首屏是待办而非图表 |
| 复核台增强（多模型对照 + 证据并排 + 差异分类） | 审校可对比两个模型输出；差异按类型分组 |
| 审校评分升级（当前硬编码 `100 - 18*high - 8*medium`） | 评分维度化：证据完整性/可落实性/结构完整性 分项 |
| 导出物证据附录 + 可信度区块 | 导出物含每条结论的原文引用 |
| `DataTable` 批量操作接后端批量端点 | 行动项可批量完成 |
| 行动项跨会议视图 + 逾期提醒 | 「我负责的逾期行动项」SQL 查询可用 |
| 会议中心实时状态推送（SSE + outbox） | 任务状态变更 < 1s 反映到界面 |
| 命令面板（⌘K） | 全局搜索 + 快捷跳转 |
| i18n（zh-CN / en） | 界面全量文案外置 |

**产出**：产品主张清晰、护城河可见。

---

### Phase 5 · 生态与规模化（2 周）

**目标**：进入 MCP 生态 + 为规模化留好路。

| 任务 | 验收标准 |
|---|---|
| MCP 换官方 SDK + Streamable HTTP | Claude Code / Cursor 可远程接入 |
| MCP 工具扩到 8 个（含 3 个写操作） | 写操作复用 HTTP 的校验/审批/审计路径 |
| bot 采集适配器（平台侧逐说话人音频） | 绕过 diarization，speaker 置信度 100% |
| `mt_decision_lineage` + 跨会议决策时效 | 答案能标注「已被 2026-11-05 的会议更新」 |
| 混合检索（向量 + RRF + 重排） | 评测集上 Recall/MRR 显著优于 BM25 基线（提升 ≥ 15%） |
| 会话表 + refresh 轮换 + 复用检测 | 登出即时失效；复用检测触发告警 |
| 令牌移出 localStorage + Cookie 认证 | localStorage 无凭证；SSE 改走 Cookie 鉴权 |
| 队列补强（延迟重试 / DLQ / 幂等效果 / 优雅关闭） | kill worker 后任务被重投且无重复副作用 |
| 领域事件 + 审计流 | 「谁在何时批准了哪条纪要」可查 |
| 多租户 `workspace_id` 落地 | 数据隔离到 workspace 维度 |

**产出**：生态接入 + 规模化就绪。

---

### 依赖关系

```
Phase 0 ──▶ Phase 1 ──▶ Phase 2 ──▶ Phase 3
   │                       │            │
   └──────▶ Phase 4 ◀──────┴────────────┘
               │
               └──▶ Phase 5
```

Phase 3（前端）依赖 Phase 2 的分页/筛选契约；Phase 4 依赖 Phase 1 的分层（写操作要走 service 层）；Phase 5 依赖 Phase 2 的检索基础设施。

---

## 14. 验收标准总表

### 14.1 性能（以 1 万场会议 / 5 万条纪要条目为标尺）

| 场景 | 现状 | 目标 |
|---|---|---|
| Dashboard 首屏 | O(全量)，随数据线性劣化 | **< 200ms**，与数据量解耦 |
| 跨会议问答（BM25） | 全量 JSON 解析 + 全量 tokenize | **< 300ms**，命中倒排 |
| 跨会议问答（混合 + 重排） | 不存在 | **< 800ms**（重排超时自动降级） |
| 会议列表翻页 | 全表 + 内存过滤 | **< 150ms**，SQL 分页 |
| 模型调用 P95 | 无连接池，每次新建 TLS | **下降 ≥ 30%**（连接复用） |
| 转写稿 900 段渲染 | 全量 DOM | DOM 节点 **< 100** |

### 14.2 正确性与信任

| 项 | 标准 |
|---|---|
| 无证据结论 | 100% 不可被批准（现有行为保持） |
| 模型不可用 | 纪要必须标记「规则回退」且强制人工确认（现有行为保持） |
| Prompt 注入 | 现有双层隔离测试全绿且**保持绿** |
| SSRF | 现有重校验测试全绿且**保持绿** |
| 检索零泄漏 | 窄权限用户跑全量查询，0 条越权结果 |
| 拒答准确率 | ≥ 0.95（无证据时必须拒答） |

### 14.3 体验

| 项 | 标准 |
|---|---|
| 假交互残留 | **0 处**（逐项核对清单） |
| `focus-visible` | 全站覆盖，axe 0 violations |
| 主题 | light/dark/system 三态，首帧无闪烁 |
| 危险操作 | 100% 有确认 + 原因记录 + 审计 |
| 异步操作 | 100% 有 loading 态 + 结果反馈 |
| 导出物 | 100% 含证据附录 + 可信度区块 |
| 移动端 | 390×844 全页面无横向滚动，正文字号 ≥ 12px |

### 14.4 工程

| 项 | 标准 |
|---|---|
| `main.py` | < 300 行 |
| 硬编码色值（`styles/`） | ≤ 10 处 |
| 重复选择器定义 | 0 |
| 架构边界违规 | 0（CI 强制） |
| 后端覆盖率 | ≥ 85%（不降） |
| 迁移可回滚 | 每个版本 `downgrade` 可用 |
| 令牌泄露 | localStorage 中 0 凭证 |
| 登出生效 | **立即**（原最长 12 小时） |

---

## 15. 风险登记与应对

| # | 风险 | 概率 | 影响 | 应对 |
|---|---|---|---|---|
| R1 | 四层拆分导致现有 87 个测试大面积失败，重构被拖成长期泥潭 | 高 | 高 | **每抽一个模块就跑全量测试**；先抽 `export`（最独立）验证流程；domain 层纯函数化优先（收益最大、风险最低） |
| R2 | 迁移回填脚本在生产数据上出错 | 中 | 高 | 回填脚本**先在生产快照副本上跑 + 逐行比对**；回填与表切换分两步（双写 → 校验 → 切读 → 删旧列） |
| R3 | 令牌体系切换导致现有登录态全部失效 | 高 | 中 | 这是**预期行为**（旧 JWT 无吊销能力是 P0）。提前公告；提供「强制全员重新登录」的一键能力 |
| R4 | 前端大改导致视觉回归 | 中 | 中 | 用现有生产截图作为**基线快照**；每个 Phase 3 子任务后跑视觉回归 |
| R5 | 混合检索引入外部嵌入服务 → 成本与延迟上升 | 中 | 中 | 向量侧做成**可选开关**；先只上 BM25 提速；向量侧用国内可访问的 provider（阿里云/DashScope 兼容） |
| R6 | bot 采集依赖第三方会议平台的 API 稳定性 | 高 | 中 | 保持「上传录音」为主路径；bot 是**增量能力**，失败不影响主流程 |
| R7 | Phase 5 的多租户改造触及全部表 | 中 | 高 | `workspace_id` 加列是**可空 + 默认值**，与代码改造解耦；分两步走 |
| R8 | 团队规模小，5 个 Phase 无法并行 | 高 | 中 | **严格串行**，每 Phase 独立可发布；Phase 0/2 是必投，Phase 3 是用户可感，Phase 4/5 可按优先级砍 |

---

## 附录 A：新增依赖清单

```
后端生产依赖：
  alembic>=1.13
  opentelemetry-distro / -sdk / -exporter-otlp-proto-http
  opentelemetry-instrumentation-{fastapi,asgi,httpx,sqlalchemy}
  prometheus-fastapi-instrumentator
  python-json-logger
  numpy>=1.26                      # 向量矩阵（Phase 5）
  httpx                            # 已有，改为复用 AsyncClient
  mcp                              # 官方 MCP SDK（Phase 5）
  redis                            # 可选：多实例限流（若不选 DB 表方案）

后端开发依赖（从 requirements.txt 分离）：
  pytest / pytest-cov / ruff / mypy / pip-audit

前端运行时依赖：
  pinia
  @tanstack/vue-query
  @tanstack/vue-virtual
  echarts                          # 按需引入
  vue-i18n
  reka-ui
  @fontsource-variable/inter
  @fontsource-variable/jetbrains-mono

前端开发依赖：
  vitest / @vue/test-utils / jsdom
  @axe-core/playwright
  eslint / eslint-plugin-vue / stylelint / stylelint-config-standard
  lighthouserc / @lhci/cli
  vitest-axe
```

**`backend/requirements.txt` 必须拆分**（当前把 `pytest==9.2.0` 混进生产依赖，且 CI 用的是 `requirements-dev.txt` + `constraints.txt`——三份依赖文件口径不一致，需要统一）。

---

## 附录 B：关键取舍记录（ADR 摘要）

| ADR | 决策 | 替代方案 | 理由 |
|---|---|---|---|
| ADR-001 | 保留 MySQL 8 | 迁移 PostgreSQL + pgvector | 向量收益与场景不匹配；迁移风险 > 收益；O(全量) 的根因是缓存缺失不是数据库类型 |
| ADR-002 | 保留并强化 DB 队列 | 引入 Celery + Redis | 现有租约/fencing/心跳比 Celery 默认配置更严谨；避免扩张运维面 |
| ADR-003 | Cookie + Refresh 轮换 | 维持 localStorage JWT | `EventSource` 不支持自定义头 → Cookie 是 SSE 场景唯一干净方案；顺带解决令牌不可吊销 |
| ADR-004 | 保持 Vue 3.5 | 迁移 Next.js | 迁移成本 ≫ 收益；bundle 健康；真问题是设计系统不是框架 |
| ADR-005 | 品牌色取珊瑚橙/墨绿/米白 | `--app-blue` 那套 | 以生产实际观感为准；`--app-*` 系列是历史补丁残留 |
| ADR-006 | 混合检索的向量侧用 numpy 暴力余弦 | pgvector / 向量数据库 | 5 万条规模下 numpy ≈ 10-20ms；避免新基础设施依赖 |
| ADR-007 | 四层架构 + AST 边界测试 | 保持扁平模块 | 分层必须可验证才有效；参考 ai-meetmind 的 dependency boundary tests |
| ADR-008 | 先做 BM25 提速再做向量 | 直接上混合检索 | 先解决 O(全量)（真问题），向量是增量质量收益；分两步可分别验证 |

---

*方案生成：2026-12-16 · 配套《深度质检报告》`AUDIT_20261216.md` · 基线 commit `b3bf47c`*
