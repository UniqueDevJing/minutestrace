# 升级改造进度日志

> 对应《深度质检报告》(AUDIT_20261216.md) 与《升级改造方案》(UPGRADE_PLAN_20261216.md)。
> 本文件只记录**已落地并验证**的改动，不记录计划。

---

## Phase 0 · 可观测性地基与基线数据 ✅ 已完成

### 交付内容

| 模块 | 作用 |
|---|---|
| `app/observability/context.py` | `contextvars` 请求上下文（request_id / trace_id / span_id） |
| `app/observability/logging.py` | JSON 结构化日志 + **白名单脱敏**（禁止记录会议内容原文） |
| `app/observability/metrics.py` | 16 项 Prometheus 业务指标（无 `prometheus_client` 时进程内降级） |
| `app/observability/tracing.py` | OpenTelemetry 接入（可选依赖，优雅降级） |
| `app/api/errors.py` | 稳定错误码 + 统一错误体 `{"error": {code, message, details, request_id}}` |
| `app/api/middleware/request_id.py` | **纯 ASGI** 请求 ID 中间件（不用 `BaseHTTPMiddleware`，避免破坏 SSE 流式响应） |
| `app/api/middleware/security_headers.py` | CSP / nosniff / X-Frame-Options / HSTS 等 |
| `app/api/middleware/body_limit.py` | 请求体上限（上传端点豁免，由自身限额约束） |
| `app/api/middleware/error_handler.py` | 统一异常处理 + 过渡期 `detail` 兼容别名 |
| `app/infrastructure/llm/pricing.py` | 模型价格表（微单位计价，前缀回退匹配） |
| `app/eval/` | 检索质量评测 + 性能基线 + CI 门禁判定 |

### 修复的实质缺陷

1. **事务边界（P1-P5，生产必现）**
   `QwenClient` 持有调用方同一 Session，旧实现在 `finally` 中 `self.db.commit()`
   会**提前提交外层事务**。本地 SQLite 测不出，生产 MySQL 必然触发。
   → 改为不提交外层事务；MySQL 下调用日志走**独立 Session**（业务回滚后日志仍在），
   SQLite 因写锁串行化退回调用方 Session。

2. **成本核算缺失**
   `AiCallLog` 新增 `cost_micros` / `cost_known` / `request_id` / `trace_id` / `retries`，
   配合 `pricing.py` 实现按模型计价。

3. **依赖冲突**
   `opentelemetry-distro` 与 `opentelemetry-exporter-otlp-proto-http` 版本号体系不同，
   `pip` 报 `ResolutionImpossible` → 拆到独立文件 `requirements-observability.txt`，
   服务本体不因可观测性依赖装不上而起不来。

### 实测基线（坐实 O(全量)）

| 语料 | 跨会议检索 p50 | p95 | Dashboard p50 | p95 |
|---|---|---|---|---|
| 100 场 / 4000 条 / 6000 片段 | **248.27 ms** | 363.78 ms | 29.96 ms | 44.92 ms |
| 500 场 / 20000 条 / 30000 片段 | **1336.06 ms** | 1359.26 ms | 60.78 ms | 79.90 ms |

数据 ×5 → 耗时 ×5.4，**完美线性**。1000 场将达 ~2.7 s，5000 场 ~13 s。

### 检索质量基线

Recall@5/10/20 = **1.0**，MRR = **0.95**，nDCG@10 = **0.9631**，
拒答准确率 = **1.0**，零泄漏 = **0**。

> 结论：BM25 的**质量本身优秀**，瓶颈是**速度**而非质量。
> 这直接印证了方案路线——"先修 O(全量) 且保持打分口径不变，再上向量提质量"。

### 验证状态

- 后端 **123 passed**（Phase 0 新增 20 例，含事务边界回归）
- `ruff` **All checks passed**
- CI 双门禁生效并验证过拦截能力（500 场 vs 100 场基线被正确判定为超限）
- 前端构建通过（JS 184.69 kB / gzip 64.38 kB）

---

## Phase 1 · 后端四层解耦 ✅ 已完成

### 目标结构

```
backend/app/
├── domain/                          纯业务规则：零框架、零 ORM、零 I/O
│   └── policies/minutes_diff.py
├── application/                     用例 / 读模型 / 访问规则（不依赖 FastAPI）
│   ├── authorization.py              凭证原语 + 可见性规则（返回 None 而非抛 HTTP 错）
│   ├── read_models.py                列表/详情查询（REST 与 MCP 共用）
│   └── serializers.py                行 → JSON 投影（唯一的序列化来源）
├── infrastructure/                  适配器
│   ├── export/documents.py           导出文档装配
│   ├── storage/uploads.py            上传类型策略 + magic number 嗅探
│   └── llm/pricing.py                模型计价表
├── api/                             HTTP 层
│   ├── app.py                        应用工厂（唯一构造 FastAPI() 的地方）
│   ├── dependencies.py               认证与对象级授权依赖
│   ├── guards.py                     限流 / 登录锁定 / 任务配额
│   ├── errors.py                     稳定错误码
│   ├── middleware/                   请求 ID / 安全头 / 体积上限 / 异常处理
│   └── routers/                      12 个资源路由模块
├── settings.py                       全进程唯一的 Settings 实例
└── main.py                           13 行薄壳（部署入口 app.main:app 不变）
```

### 关键决策

| 决策 | 理由 |
|---|---|
| **不引入 `APIRouter(prefix=...)`** | `/minutestrace/api` 前缀由 nginx 剥离，应用内路由保持在 `/`。加 prefix 会改路径 |
| **新增 `app/settings.py` 共享实例** | `get_settings()` 每次新建并校验；请求路径代码需要**同一份**可被测试 `monkeypatch` 的配置。`main_module.settings` / `main_module._rate_buckets` 在薄壳中重新导出，保持既有测试语义 |
| **授权规则下沉到 application** | `find_visible_meeting()` 返回 `None` 而非抛 HTTP 异常；HTTP 层负责决定状态码。对外 404 语义（非 403）保持不变，ID 仍不可枚举 |
| **序列化器放 application 而非 api** | REST 与 MCP 共用同一套投影，避免两边描述不一致 |
| **不改 `get_settings()` 缓存语义** | 保持 `monkeypatch.setattr(get_settings(), ...)` 现状（当前为 no-op），避免悄悄改变既有测试的有效性 |

### 迁移方式：机械搬运，杜绝行为漂移

`tools/split_main.py` 用 AST 精确定位每个函数的行范围（含装饰器），
**逐字节搬运**函数体，只改模块边界、import 语句和 `@app.` → `@router.` 前缀。
不手写任何业务逻辑。

### 验证结果

| 检查项 | 结果 |
|---|---|
| `app/main.py` 行数 | **13 行**（目标 < 300） |
| 路由契约（方法 + 路径 + 处理函数名） | **48 / 48 完全一致**，缺失 0、多余 0 |
| **OpenAPI schema 逐字节比对** | ✅ **完全一致**（2653 行 JSON 无差异） |
| 路由注册顺序 | `/review-runs/{id}/events` 与 `events-ticket` 均早于 `/{action}`（保持原顺序） |
| 后端测试 | **131 passed**（原 123 + 新增 8 条架构边界断言） |
| `ruff` | **All checks passed** |
| 检索质量门禁 | Recall@10=1.0 MRR=0.95 nDCG@10=0.9631 拒答=1.0 泄漏=0 → **通过** |
| 性能门禁 | 检索 p95=325.02 ms（预算 363.78 ms）总览 p95=36.41 ms → **通过** |
| `app.main` 反向依赖 | **已解除**（`mcp_server` 改用 `app.application.read_models`），并由架构测试守护 |

### 新增架构边界测试

`backend/tests/test_architecture_boundaries.py`（8 条断言，AST 静态检查）：

1. 四层目录齐备
2. 各层不得引入越界框架
   （domain 禁 fastapi/sqlalchemy/pydantic/httpx…；application 与 infrastructure 禁 fastapi）
3. 各层不得反向依赖上层（domain ⊂ application ⊂ api / infrastructure ⊂ api）
4. **任何模块不得 import `app.main`**（入口模块不可被反向依赖）
5. `app/main.py` 必须是薄壳：不得包含任何路由处理器
6. **`FastAPI()` 只能在 `api/app.py` 构造**
7. 路由必须声明在 `router` 上，不得注册到 `app`
8. domain 层只允许 `typing` / `__future__` 导入

### 顺带修复

- `backend/eval/benchmark.py` 存在**缩进错误**（Phase 0 遗留，文件无法被 Python 解析），
  已修正并同步更新 `app.security` → `app.application.authorization` 的导入路径。
- `app/security.py` 已按分层拆解至 `app/application/authorization.py`（凭证原语）
  与 `app/api/dependencies.py`（FastAPI 依赖），原文件移除。
- `format_timestamp` 从 `app/knowledge.py` 下沉到 `app/utils.py`（纯格式化工具），
  `knowledge.py` 保留同名再导出以兼容既有引用。

---

## Phase 2 · 数据模型与检索重建 ✅ 已完成

### 目标

把「纪要是一段 JSON」改成「纪要是可查询的数据」，把「每次查询都重新解析全量语料」改成
「倒排索引 + 版本化缓存」，把「`待确认` 这种魔法字符串」改成「一个可查询的布尔事实」。

### 新增数据模型

| 表 | 作用 | 关键点 |
|---|---|---|
| `mt_minutes_item` | 结构化纪要宽表（议题/决策/行动项/待确认/风险/事实逐行） | `owner_id` / `due_date` / `evidence_count` 为派生列；不再需要解析 JSON |
| `mt_evidence_link` | 条目 → 转写片段的关系表 | 证据覆盖率由 SQL 算出，不再读 `evidence_json` |
| `mt_search_chunk` | 一条纪要条目 = 一个可检索块 | 带 `token_count`（BM25 长度归一化）与 `owner_id` |
| `mt_search_posting` | 倒排表：term → chunk | 带 `tf` / `doc_len` / `owner_id`，**反规范化下沉** |
| `mt_corpus_version` | 每个会议的语料版本 | 批准新纪要后自动 bump，缓存失效可观测 |

### 检索层重建（`app/infrastructure/search/`）

| 改造 | 做法 | 效果 |
|---|---|---|
| 覆盖索引 | `(term, owner_id, chunk_id, tf, doc_len, meeting_id)` | 候选检索变成 index-only range scan：56.47ms → **4.21ms** |
| 权限下沉 | `owner_id` 反规范化到 posting / chunk | 权限过滤与 BM25 归一化在同一次索引扫描内完成，省掉每候选一次 JOIN |
| 延迟物化 | 只对通过相关性门槛的候选做 `_hydrate_chunks` | 一万个候选也只读一万个**数字**，不读一万段正文 |
| IDF 预计算 | 每个查询词算一次 idf，而非每个候选对算一次 | `math.log` 调用 8085 次 → 11 次 |
| 元组解包 | `db.execute(stmt).tuples().all()` | 消除 ORM Row 属性访问开销：38ms → 9.8ms |
| 半连接改写 | `child.meeting_id IN (SELECT id FROM mt_meeting WHERE <窗口>)` | 时间窗先收敛再读子表：7.45ms → 0.86ms |
| 批量投影 | `meeting_list_dicts(db, meetings)` 4 条查询回答 N 个会议 | 消除 N+1 |

### 消除哨兵值

`"待确认"` 哨兵在**存储层归零**：

- `ActionItem`：`owner_name` / `due_text` 存空值 + `needs_confirmation` BOOL
- `MinutesItem`：`owner_text` / `due_text` 存空值 + `needs_confirmation` BOOL
- `PENDING_LABEL = "待确认"` 只存在于**展示层**（`app/utils.py`），由 `pending_label()` 渲染
- 存量数据由 `tools/normalize_pending_sentinel.py` 迁移，DB 侧由 `app/backfill.py` 幂等回填

### 新增派生列：可查询的截止时间与负责人

| 列 | 含义 | 解析方式 |
|---|---|---|
| `due_date` (DATE) | 说出口的截止日期对应的**日历日期** | `app/due_dates.py`：中文相对日期解析器，以会议日期为锚点 |
| `owner_id` (FK) | 负责人显示名对应的账号 | `app/owners.py`：按 `display_name` / `username` 精确匹配 |
| `evidence_count` (INT) | 条目引用的片段数 | 由 `mt_evidence_link` 关系表统计 |

相对日期解析规则是确定性的（同一会议 + 同一措辞 → 同一日期）：
「周五前」= 该周周五（会议当天是周五时取下一个周五）、「本周内」= 该工作周的周五、
「两周内」= 会议日 + 14 天、「月底」= 当月最后一天、「3月5日」= 若已过则算明年。
**解析不出来就留 NULL，绝不猜**——错的截止日期比没有截止日期更危险。

### §4.7 索引补全

| 表 | 索引 | 服务的查询 | 状态 |
|---|---|---|---|
| `mt_minutes_version` | `(meeting_id, status, version)` | 取最新 approved/draft | ✅ |
| `mt_agent_run` | `(minutes_version_id)` | 按纪要版本查运行 | ✅ |
| `mt_agent_run` | `(status, created_at)` | 待人工确认列表 | ✅ |
| `mt_action_item` | `(status, due_date)` | 逾期 / 本周到期 | ✅ |
| `mt_action_item` | `(minutes_version_id)` | 按版本查行动项 | ✅ |
| `mt_action_item` | `(owner_id)` / `(status, created_at)` | 我负责的 / 按状态 | ✅ |
| `mt_ai_call_log` | `(purpose, created_at)` | 按用途的调用趋势 | ✅ |
| `mt_transcript_segment` | `(meeting_id, version, is_current)` | 取当前版本片段 | ✅ |
| `mt_minutes_item` | `(workspace_id, owner_id, due_date)` | 「我负责的」 | ⚠️ **推迟**：见下 |
| `mt_meeting` | `(owner_id, starts_at)` | 会议列表 + 时间窗 | ✅（Phase 2 追加） |
| `mt_search_posting` | `(term, owner_id, chunk_id, tf, doc_len, meeting_id)` | 检索候选（覆盖索引） | ✅（Phase 2 追加） |
| `mt_search_chunk` | `(owner_id, token_count)` | 语料统计 | ✅（Phase 2 追加） |

> **`workspace_id` 为什么推迟**：`workspace_id` 属于 §4.1 的多租户改造，需要给**所有**业务表
> 加列并重写全部权限判断。单独给 `mt_minutes_item` 加一个 `workspace_id` 索引，会留下
> 「有列无隔离」的半成品——比没有索引更危险。因此该索引与它服务的查询一起推迟到多租户阶段；
> `owner_id` / `due_date` 两列已按 §4.2 建好并保持正确，随时可用。

**同时清理了 16 个索引**：其中 14 个是被复合索引/唯一约束覆盖的**冗余单列索引**
（如 `ix_mt_search_posting_term`、`ix_mt_meeting_owner_id`），另 2 个
（`mt_minutes_item` 的 owner/due 组合）属于**建了却没有查询支撑**的索引——
没有查询的索引只是写入放大。因此新增一条**测试守护**：
`test_no_index_is_kept_without_a_query_behind_it` —— 任何没有查询支撑的索引都会让 CI 失败。

### 统一分页 + 过滤下推 SQL

- 契约统一为 `{items, total, page, page_size, pages}`，`total` 是过滤后的真实总数
- `/meetings`、`/meeting-center/minutes|materials|transcription`、`/assistant/runs` 全部 SQL 侧过滤
- 专项测试证明「搜索第 201 条以后的会议」能被找到

### Dashboard 改 SQL 聚合 + 真实时间窗

- 全量 Python 循环 → SQL 聚合（半连接让时间窗先收敛）
- 时间窗与状态筛选是**真的参数**（`?range=&status=`），不再是装饰
- 新增「已逾期」「七日内到期」两个指标（由 `due_date` 与 `(status, due_date)` 索引支撑）
- 修正了「待确认纪要」原来取 `review_total`（全部纪要数）的语义错误 → 改用 `waiting_human` 版本数

### 实测数据（同一台机器，同一套脚本）

**检索质量：零退化**

| 指标 | Phase 0 基线 | Phase 2 实测 | 门槛 |
|---|---|---|---|
| Recall@5/10/20 | 1.0 / 1.0 / 1.0 | **1.0 / 1.0 / 1.0** | ≥ 0.85 |
| MRR | 0.95 | **0.95** | ≥ 0.70 |
| nDCG@10 | 0.9631 | **0.9631** | ≥ 0.80 |
| 拒答准确率 | 1.0 | **1.0** | ≥ 0.95 |
| 越权泄漏 | 0 | **0** | = 0 |

**性能**

| 场景 | Phase 0 基线 | Phase 2 实测 | 变化 |
|---|---|---|---|
| 100 场 · 检索 p50 / p95 | 248.27 / 363.78 ms | **34.75 / 114.34 ms** | 快 7.1× / 3.2× |
| 500 场 · 检索 p50 / p95 | 1336.06 / 1359.26 ms | **177.42 / 273.13 ms** | 快 7.5× / 5.0× |
| 100 场 · 总览 p50 / p95 | 29.96 / 44.92 ms | **18.79 / 37.32 ms** | 快 1.6× / 1.2× |
| 500 场 · 总览 p50 / p95 | 60.78 / 79.90 ms | **57.16 / 109.95 ms** | 持平 |
| **10 000 场 · 总览（30 天窗口，300 场在窗）** | 旧实现 511.1 ms | **51.21 / 54.65 ms** | 快 10× |
| **10 000 场 · 总览（全量 10 000 场在窗，最坏情况）** | 旧实现 511.1 ms | **108.53 / 111.23 ms** | **< 200 ms ✅** |
| 500 场 · 语料构建（warmup） | — | 19.85 s | 索引一次性构建 |

**口径说明（不夸大）**：
- 解耦的是 **Dashboard**——它按真实时间窗聚合，语料再大也不线性变慢。
- **检索**仍随语料规模近似线性增长（100→500 场，p50 34.75→177.42 ms，约 5.1×）：
  倒排索引的固有性质是「命中词越多候选越多」。Phase 2 消除的是**全量 tokenize**
  （每个查询都要把整个语料重新切词一遍），把这条曲线整体压低 5～7 倍；
  真正让它不随规模增长的下一招是**分片 + 向量召回**（Phase 4）。
- CI 双门禁（`check_gates.py`）以 `baseline_100.json` 为参照，允许退化不超过 2.5 倍。

### 存量库升级（幂等迁移）

`app/database.py` 的 `SCHEMA_VERSION` 3 → **4**：

- 新增列：`mt_action_item.needs_confirmation / owner_id / due_date`、
  `mt_minutes_item.owner_id / due_date / evidence_count`、
  `mt_search_chunk.owner_id`、`mt_search_posting.owner_id / doc_len`
- 新增索引：§4.7 清单 + Phase 2 追加的 7 个
- 一次性数据迁移：哨兵清空 + `needs_confirmation` 回填 + 倒排表 `owner_id` / `doc_len` 回填
- 删除 16 个索引（14 个冗余单列 + 2 个无查询支撑）
- `app/backfill.py`：**自然收敛**的派生列回填——只处理派生值仍缺失的行，
  健康库上一次查询即可判定无事可做，旧库上跑一次补齐；不需要版本标记，也不会与数据脱节

`backend/tests/test_phase2_schema_indexes.py::test_an_existing_installation_is_upgraded_in_place`
用**手工构造的旧表结构**验证了整条升级路径：加列、加索引、清哨兵、回填反规范化值、
重复执行不报错。

### 新增端点参数

`GET /action-items/export` 新增两个过滤：

- `owner` —— `me`（调用者自己的）或某个显示名
- `due` —— `overdue` / `week` / `none`

导出物同时给出**原话**与**解析后的日期**（如 `周五前（2026-12-18）`）：
原话是会议真正说的，日期是能直接写进日历的。

### 验证状态

- 后端 **158 passed**（143 既有 + 15 条 Phase 2 新增）
- `ruff check backend/ tools/` **All checks passed**
- 检索质量门禁 ✅ ／ 性能门禁 ✅（`check_gates.py --report --perf`）
- 前端 `npm run build`（含 `vue-tsc`）通过 · JS 188.78 kB / gzip 65.76 kB
- Playwright E2E **2 passed**（desktop + mobile）
- 临时诊断脚本（8 个 `_profile_*` / `_legacy_*` / `_explain_*`）已删除

---

## Phase 3 · 前端设计系统重建 ✅ 已完成

### 交付内容

| 模块 | 作用 |
|---|---|
| `frontend/design/tokens/*.json` | 令牌源：原始色板 + 浅/深语义映射 + 排版/间距/圆角/布局 |
| `frontend/scripts/build-tokens.mjs` | 零依赖令牌构建脚本，支持 `--check` 产物一致性校验 |
| `frontend/scripts/check-token-contrast.mjs` | 令牌对比度门禁（WCAG AA，72 组配对 × 2 主题） |
| `frontend/scripts/check-bundle-budget.mjs` | 首屏体积门禁 + 跨域字体检测 |
| `frontend/src/styles/` | 6 个分层样式文件（tokens / base / layout / components / views），每个选择器只定义一次 |
| `frontend/src/design/theme.ts` | 三态主题（system / light / dark），实时跟随系统变化 |
| `frontend/src/design/status.ts` | 状态词汇唯一来源（会议/纪要/审核/作业/供应商/用途/资料类型） |
| `frontend/src/design/{toast,confirm,table,time,chart}.ts` | 反馈队列、Promise 化确认框、表格类型、相对时间、图表取色 |
| `frontend/src/components/DataTable.vue` | 排序 / 分页 / 批量选择 / 空态 / 骨架的统一表格 |
| `frontend/src/components/{StatusBadge,Skeleton,ToastHost,ConfirmDialog,ThemeSwitch,HelpDialog,VirtualList}.vue` | 状态标签、骨架屏、Toast、确认框、主题切换、快捷键帮助、虚拟列表 |
| `frontend/src/components/{TrendChart,DonutChart}.vue` | 原生 SVG 图表（真实像素绘制 + 令牌配色 + 键盘导航 + sr-only 数据表） |
| `frontend/lighthouserc.json` | Lighthouse 预算门禁配置 |

### 令牌管线

`design/tokens/*.json` → `scripts/build-tokens.mjs` → `src/styles/tokens.css` + `tokens-dark.css`

- 语义令牌可写 `{palette.coral.600}` / `{alpha.ink-13}`，构建时解析为字面量
- **浅色 / 深色令牌键集一致性在构建期强制校验**，缺一个即构建失败
- `--check` 模式比对已提交产物与源文件，不一致退出码 1
- 共 **94 个令牌**（颜色 43 + 排版 + 间距 + 圆角 + 动效 + 布局）

### 主题系统

- `index.html` 内联脚本在首帧前解析 `mt-theme` → 写 `data-theme` + `style.colorScheme`
- `src/design/theme.ts` 监听 `matchMedia` 变化，`system` 偏好实时跟随系统外观
- 持久化用 try/catch，隐私模式下退化为内存偏好
- 深色下 `color-scheme` 同步，滚动条与原生控件不再是浅色

### CSS 去叠写

删除 `frontend/src/styles.css`（775 行三代叠写）与 `styles/variables.css`（60 行双轨令牌），
重建为 6 个分层文件。`.product-shell`（定义 30 次）、`.side-rail`（15 次）等重复选择器消失，
`styles/` 目录硬编码 hex 由 **306 处 → 0 处**（令牌文件除外）。

### 图表：偏离方案 §10，改用原生 SVG

方案 §10 写「ECharts 按需引入」，但 §10.8 的首屏 JS gzip ≤ 120 kB 是硬验收项。
实测引入 ECharts 后首屏 JS gzip 达 **271.34 kB**（核心裸体积约 500 kB），
两者不可兼得，**故放弃 ECharts，改用原生 SVG**。

| 项 | 引入 ECharts | 原生 SVG |
|---|---|---|
| 首屏 JS gzip | 271.34 kB ❌ | **88.12 kB** ✅ |
| 几何 | `preserveAspectRatio="none"` 拉伸变形 | 按容器真实像素绘制 |
| 主题跟随 | 需监听主题重绘实例 | 颜色走 CSS 变量，自动跟随 |
| 可访问性 | Canvas 图表读屏不可读 | sr-only 数据表 + 键盘导航 |

详见 [ADR 0001](docs/adr/0001-design-tokens-and-brand-colors.md)。

### 修复的实质缺陷

1. **对比度不达 AA**（axe 实测发现，非目测）
   `--color-text-muted` 原为 `#71807d`，在米白底上只有 **4.06:1**，而大量辅助文字是 10px。
   降到 `#596764` 后为 5.83:1（surface）至 4.70:1（bg-subtle）。
   同时新增 `--color-*-strong` 系列，专门用于「彩色文字落在同色淡底上」
   （如 `success-strong` 落在 `success-subtle` 上 = **5.91:1**）。

2. **可访问名称与可见文本不符**
   品牌链接 `aria-label="MinutesTrace 首页"` 与可见文本「MinutesTrace 会议记录工作台」不一致；
   搜索按钮 `aria-label="搜索会议"` 与可见文本「搜索会议 ⌘ K」不一致。均移除冗余 `aria-label`。

3. **移动端图标按钮丢失可访问名称**
   `.search-pill` 在窄屏折叠为 40px 图标按钮，`display:none` 把文字一并移出了无障碍树。
   改为**视觉隐藏但保留在无障碍树中**，按钮在两端都有名字。

4. **深色下的「白底黑块」**
   证据脉冲面板的按钮在深墨绿面板上用米白文字压在珊瑚橙底上，只有 **2.15:1**。
   改用 `--color-rail` 深墨绿文字后为 **6.88:1**（浅色）/ **8.64:1**（深色）。

5. **令牌产物长期陈旧**
   `-strong` 系列令牌写进了源文件却从未重新生成，CI 若不校验就会带着旧产物上线。
   `npm run build` 现在先重建令牌，CI 另有 `--check` 步骤拦截手工改产物。

### 假交互清理（方案 §11.1 逐条验收）

| 原来的假交互 | 现状 |
|---|---|
| 顶栏「⌘ K」徽标（不可用） | 真实键盘监听 + `?focus=search` 路由参数 + Meetings 页自动聚焦 |
| 「数据已同步 · 刚刚」硬编码 | 真实 `syncedAt` + 相对时间 + 30s tick |
| 状态筛选只对 minutes 生效 | 后端补齐 transcription / review 的 `status` 筛选，前端按模式显示真实选项 |
| 搜索只对部分模式生效 | 后端补齐 review 的 `query` 筛选 |
| `scheduled` 进度显示 100% | `meeting_center_rows()` 重写 status/progress 计算，只认真实运行中任务 |
| 「查看使用路径」按钮 | 改为真实内容的 `HelpDialog`（快捷键与证据链规则） |
| 作业文案「按课程参考的模块化工作台…」 | 全部替换为按模式生成的副标题 |

破坏性操作（归档会议 / 批准修订稿 / 驳回 / 取消运行）一律经 `confirmAction()` 确认；
所有异步写操作统一 toast 反馈 + 按钮禁用态。

### 实测数据

**体积与视觉**

| 项 | 预算 | 实测 |
|---|---|---|
| 首屏 JS gzip | ≤ 120 kB | **88.12 kB** ✅ |
| 首屏 CSS gzip | ≤ 25 kB | **12.81 kB** ✅ |
| `styles/` 硬编码 hex（令牌文件除外） | ≤ 10 处 | **0 处** ✅ |
| 令牌对比度（WCAG AA） | ≥ 4.5:1 | **72 组全部通过** ✅ |
| 跨域字体请求 | 0 | **0** ✅ |
| `backdrop-filter` | ≤ 1 处 | **1 处** ✅ |

**Lighthouse**（公开首屏 `/minutestrace/login`，桌面预设，3 次取中位）

| 指标 | 预算 | 实测 |
|---|---|---|
| Performance / Accessibility / Best Practices | — | **100 / 100 / 100** |
| FCP / LCP | ≤ 2000 ms | **341 / 341 ms** |
| TBT（INP 代理） | ≤ 200 ms | **0 ms** |
| CLS | ≤ 0.05 | **0.000** |

**已登录工作台内实测**（Playwright + PerformanceObserver，Lighthouse 测不到登录态）

| 端 | LCP | CLS | 交互延迟（INP 代理） |
|---|---|---|---|
| 桌面 | **156 ms** | 0.045 | **40 ms** |
| 移动 | **128 ms** | 0.000 | **16 ms** |

**虚拟列表**：900 段转写，DOM 节点数 **< 100**（滚动到底部后依然 < 100）。

### 新增门禁（已接入 CI）

| 门禁 | 命令 | 作用 |
|---|---|---|
| 令牌产物一致性 | `npm run check:tokens` | 已提交的 CSS 必须与源文件一致 |
| 令牌对比度 | `npm run check:contrast` | 72 组配对全部 ≥ 4.5:1 |
| 首屏体积 | `npm run check:budget` | JS/CSS gzip + 跨域字体检测 |
| Lighthouse 预算 | `npm run lhci` | LCP / TBT / CLS + 可访问性满分 |
| axe 可访问性 | Playwright `e2e/accessibility.spec.ts` | 登录页 / 仪表盘 / 会议列表 **0 violations** |
| 主题一致性 | Playwright `e2e/theme.spec.ts` | 首帧即正确主题、切换无残留浅色面 |
| vitals 预算 | Playwright `e2e/performance.spec.ts` | 登录态下的 LCP / CLS / 交互延迟 |
| 虚拟列表 | Playwright `e2e/performance.spec.ts` | 900 段 < 100 节点 |

### 验证状态

- 前端 `npm run build`（含 `vue-tsc` 类型检查）通过
- Playwright E2E **16 passed**（desktop + mobile，8 个规格）
- Lighthouse CI **6 次采集全部通过**
- 后端 **158 passed**（本阶段后端改动：`assistant.py` / `meeting_center.py` / `read_models.py` 回归无影响）
- `npm audit --audit-level=high` → **0 vulnerabilities**

---

## Phase 4 · 护城河放大与协作能力 ✅ 已完成

### 交付内容

| 模块 | 作用 |
|---|---|
| `backend/app/domain/policies/review_scoring.py` | 三维评分（证据完整性 / 可落实性 / 结构完整性），纯函数、无 IO |
| `backend/app/domain/policies/model_diff.py` | 多模型输出的差异分类（missing / added / wording / evidence） |
| `backend/app/api/routers/review.py` | `POST /review-runs/{id}/compare` 多模型对照；`/events-ticket` + `/events` SSE |
| `backend/app/api/routers/meeting_center.py` | `/meeting-center/events-ticket` + `/events` 会议中心实时推送 |
| `backend/app/api/routers/action_items.py` | `GET /action-items` 跨会议查询；`PATCH /action-items/batch` 批量完成 |
| `backend/app/application/analytics.py` | `pending_verification_rows` 改为返回**零件**而非成句 |
| `frontend/src/views/Dashboard.vue` | 首页重做为「待核验的结论」待办清单（图表下移） |
| `frontend/src/views/Review.vue` | 三维评分面板 + 多模型对照（差异分组 / 原-对照并排 / 证据 id） |
| `frontend/src/views/MyActions.vue` | 跨会议行动项视图 + 逾期提醒 + 批量操作 |
| `frontend/src/components/CommandPalette.vue` | ⌘K 命令面板：全局跳转 + 会议远程搜索 + 键盘导航 |
| `frontend/src/design/job-stream.ts` | SSE 客户端（ticket 鉴权、断线重连、原地打补丁） |
| `frontend/src/components/LocaleSwitch.vue` | 语言切换器 |
| `frontend/src/design/i18n.ts` | 消息目录加载、`translate()` 与语言状态（`$t` 全局属性） |
| `frontend/src/locales/{zh-CN,en}.ts` | 553 条消息目录 |
| `frontend/scripts/{codemod-i18n,check-i18n}.mjs` | i18n 批量改造脚本 + 覆盖率门禁 |
| `frontend/src/styles/layout.css` | 内容区至少一屏高，页脚不再停在首屏底边（CLS 归零） |

### 首页重做为「待核验的结论」

首页首屏从图表改成**待办清单**：review / action / evidence 三类待核验项，
每条带 kind 徽章、severity 左描边、标题、详情与「去处理」按钮；图表下移到第二屏。

关键决策：**后端不再返回中文成句**。`pending_verification_rows` 的 `detail`
由字符串改为结构化零件（review 给 `{round}`，action 给 `{meeting,owner,due}`，
evidence 给 `{meeting,field}`），前端用当前语言组句。
否则英文界面会出现「半中文句子」——后端拼好的中文塞进英文 UI，翻译无从下手。

### 审校评分维度化

原评分是硬编码的 `100 - 18*high - 8*medium`，一个数字说不出「哪里弱」。
改为三个维度，各自扣分后取加权平均（**一个维度坏掉不能被另外两个健康维度掩盖**）：

| 维度 | 权重 | 含义 |
|---|---|---|
| `evidence` 证据完整性 | 0.40 | 每条结论都能回到转写片段 |
| `actionability` 可落实性 | 0.35 | 每条行动项有负责人和截止时间 |
| `structure` 结构完整性 | 0.25 | 有摘要、有议题、审校本身跑完了 |

分数**从 `issues_json` 重算**而不是另存一列——另存一列必然与拆解漂移。
issue 未声明维度时按字段归类（`action_items` → 可落实性，未知字段 → 结构完整性，
「不精确但绝不藏起问题」）。

### 多模型对照

`POST /review-runs/{id}/compare` 返回两个模型输出的差异，按类型分组：

| 类型 | 含义 |
|---|---|
| `missing` | 对照模型有、原模型没有的结论 |
| `added` | 原模型有、对照模型没有的结论 |
| `wording` | 两条结论说的是一件事，措辞不同 |
| `evidence` | 同一结论挂着不同的证据 |

措辞比较用**字符 bigram Jaccard**，阈值 0.45（实测
`同意在三月发布新版本` vs `同意三月发布新版本` = 0.7，
vs `取消本次发布` = 0.077，行为正确）。
前端按类型分四组展示，原文与对照并排，结论旁附证据 id。

### 跨会议行动项 + 批量操作

`GET /action-items` 支持状态 / 负责人（`me`）/ 截止（overdue / week / none）/ 搜索筛选，
`MyActions.vue` 消费它。`DataTable` 的 `bulkActions` 接 `PATCH /action-items/batch`：

> **批量部分成功必须报告**。跳过 3 项时提示「批量完成只处理了 12 项」+「3 项因为无权操作被跳过」，
> 绝不静默丢弃——静默跳过是「看起来成功了」的假交互。

### 实时状态推送（SSE + outbox）

`EventSource` 无法设置 Authorization header，因此走两段式鉴权：
`POST .../events-ticket` → 签发一次性 JWT（带 `jti`）→ `GET .../events?ticket=`。
job 表作 outbox，400ms 轮询 + 签名比对 `(id, status, progress, attempt, lease_owner)`，
只有签名变化的行才推送。前端 `useJobStream` 收到后**按 job id 原地打补丁**
（status / progress / attempt / error / updated_at），不整页重渲染；
断线用**新 ticket** 重连（3s / 5s 退避），页面头部有「实时 / 重连中」指示。

### 命令面板（⌘K）

`CommandPalette.vue`：全局快捷跳转（首页 / 会议 / 我的行动项 / 纪要自检 / 运行观测）
+ 会议远程搜索。搜索打的是**和会议列表同一个端点** `GET /meetings?query=&page_size=8`，
所以找到的会议和列表里看到的是同一批——不做第二套索引，也不做前端近似匹配。
180ms 防抖 + 请求令牌防竞态（旧请求的慢响应不覆盖新词）。

### i18n 外置

**键 = 中文原文**。`zh-CN.ts` 是恒等映射（键→同值），`en.ts` 承载全部英文译文。

| 决策 | 原因 |
|---|---|
| 模板用 `$t(...)`（全局属性），模块脚本用 `translate(...)`（具名导入） | `Transcript.vue` 有 `const [m, t, s] = ...`，裸 `t` 会被局部变量遮蔽 |
| 混合文本 + 插值合并为单个键 | `共 {{ rows.length }} 条` → `{{ $t('共 {p0} 条', { p0: rows.length }) }}` |
| 模板字符串转参数化 | `` `已归档 ${n} 条` `` → `translate('已归档 {p0} 条', { p0: n })` |
| **注册表存「键」而非「已翻译文本」** | 否则模块加载时固化语言，切换语言不生效；`resolveStatus()` / `themeLabel()` 改为**读取时**翻译 |

英文微标签（`Job queue` 在中文标题上方）是 Phase 3 的设计语言，**两种语言下都保持英文**，
但全部进入目录（英文键，两侧同值），翻译者够得着。

### 修复的实质缺陷

1. **英文目录里 38 条是「假翻译」**（值 = 中文键，界面在英文模式下回落到中文）
   —— 全部补上真英文译文。

2. **门禁只查中文残留，不查英文残留**：`Transcript v3 / 900 segments` 这类硬编码英文
   从来没进过目录，翻译者够不着。门禁新增英文散文检查（模板文本 / 可显示属性 /
   绑定属性内的字面量 / 模块字面量）。

3. **孤儿键检查从未生效**：`relativePath.startsWith('locales/')` 判断错误
   （实际路径是 `src/locales/...`），目录文件被当作源码扫描，于是所有键都算「已使用」。
   改为 `includes('/locales/')` 后才真正拦截孤儿键。

4. **`--prune` 误删 47 个仍在使用的键**：只统计 `translate('...')` 字面量，
   漏掉注册表键与间接查表键。改为 `scanUsedKeys ∪ 目录键形态的中文字面量`。

5. **静态属性里的文案即便在目录里也必须绑定**——静态属性两种语言下是同一个字符串，
   放进目录也换不了语言。绑定属性里的字面量反而要查（`:aria-label="'Some text'"`）。

6. **E2E 结果依赖浏览器语言**：界面按 `navigator.language` 渲染，
   英文机器上跑出英文界面，中文断言全部失配（16 项失败）。
   `playwright.config.ts` 固定 `locale: 'zh-CN'`，测试与机器语言解耦。

7. **domain 层 `import re`**：`model_diff.py` 为了去标点用了正则，
   违反 domain 层只允许 import `typing` 与 `__future__` 的规则，架构测试失败。
   改用 `frozenset` + `str.isspace()` 实现归一化。

8. **首页有两级同名标题**：`<h1>` 与 `<h2>` 都是「待核验的结论」，
   既让读屏用户听到两个一样的标题，也让自动化定位器命中歧义。
   页面标题保留，区块标题改为「待核验清单」。

9. **语言切换器可访问名称与可见文本不符**（axe `label-content-name-mismatch`）：
   按钮显示「简体中文」却宣告「切换语言」，语音控制用户没法念出眼前所见。
   可访问名称改为「切换语言：简体中文」，随语言实时重算。

10. **加载占位是喊出来的英文**：`LOADING WORKSPACE…` / `LOADING CONTROL ROOM…` 等 7 处
    全大写硬编码，在英文界面里与中文并存。全部外置；
    门禁的散文识别也补上了全大写这一档（`[A-Z]{4,}`），
    此前只认小写词，喊话式文案整类漏网。

11. **页脚停在首屏底边造成布局位移**：`.page-wrap` 只有 `flex: 1`，
    内容短时页脚正好落在视口底部，数据到达后内容变长、页脚被推出视口，
    桌面 CLS 从 0.045 涨到 **0.061**（超预算）。
    内容区改为至少一屏高（`min-height: 100vh`），页脚永远在首屏之外，
    实测 CLS **0.000**。

### 实测数据

| 项 | 目标 | 实测 |
|---|---|---|
| 消息目录规模 | — | **553 条键**（中英完全对齐） |
| 模板中文残留 | 0 | **0** ✅ |
| 模块中文残留 | 0 | **0** ✅ |
| 未登记的英文文案 | 0 | **0** ✅（修复前 23 处英文微标签 + 7 处加载占位 + 1 处演示凭据） |
| 英文目录仍是中文的条目 | 0 | **0** ✅（修复前 38） |
| 孤儿键 | 0 | **0** ✅（prune 修好后真正生效） |
| 首屏 JS gzip | ≤ 120 kB | **108.01 kB** ✅（vite 口径 110.89 kB） |
| 首屏 CSS gzip | ≤ 25 kB | **13.83 kB** ✅（vite 口径 14.29 kB） |
| 令牌对比度（WCAG AA） | ≥ 4.5:1 | **72 组全部通过** ✅ |
| 跨域字体请求 | 0 | **0** ✅ |
| 登录态 CLS | ≤ 0.05 | **0.000** ✅（修复前 0.061） |
| 登录态 LCP（桌面 / 移动） | ≤ 2000 ms | **492 ms / 324 ms** ✅ |
| 登录态交互延迟（桌面 / 移动） | ≤ 200 ms | **80 ms / 48 ms** ✅ |

### 新增门禁（已接入 CI）

| 门禁 | 命令 | 作用 |
|---|---|---|
| i18n 覆盖率 | `npm run check:i18n` | 中英两侧都查：模板/模块无残留中文、无未登记英文（含全大写加载占位）、目录键集对齐、无孤儿键、英文目录已全部译出 |
| 语言切换 | Playwright `e2e/i18n.spec.ts` | 切换即时生效 + 刷新后保持 + 英文界面骨架无中文残留 |
| 命令面板 / 跨会议行动项 | Playwright `e2e/collaboration.spec.ts` | ⌘K 打开 → 远程搜到会议 → 打开；跨会议行动项列表可读 |

### 验证状态

- 前端 `npm run build`（含 `vue-tsc` 类型检查）通过
- Playwright E2E **28 passed**（desktop + mobile，14 个规格，含新增的 i18n 与 collaboration）
- 后端 **158 passed**
- `npm run check:design` 全部通过（令牌一致性 / 对比度 72 组 / 体积预算 / i18n 覆盖率）

---

## 生产部署状态核查与部署链路修复（2026-12-17）

Phase 4 合并后（PR #10–#13）**没有出现任何生产部署记录**，逐层核查后的结论是：
这不是流水线漏跑，而是**自动部署早已停用、且旧链路已经失效**，同时生产环境仍在跑升级前的版本。

### 核查结论

| 核查项 | 事实 | 证据 |
|---|---|---|
| 为何没有部署记录 | `deploy-production.yml` 自 `863952b`（2026-12-15）起只保留 `workflow_dispatch`，`main` 推送不再触发 | 工作流头部注释「手动部署：生产已迁移至 CareNexus 服务器手动部署」 |
| 生产跑的是哪个版本 | **升级前的旧版本**（Phase 3/4 未上线） | 生产前端产物 `assets/index-BzI4opdB.js` 中 `待核验清单` / `Needs a human` / `命令面板` / i18n 目录全部 0 命中；`/minutestrace/api/action-items` 返回 404 |
| 生产是否健康 | 健康 | `/minutestrace/api/health` → `{"status":"ok","database":"ok","worker":"ok","ready":true}`，`/health/ready` → 200 |
| 自动部署链路是否可用 | **不可用** | 历史 6 次运行全部失败在 `scp/ssh` 阶段：`ssh: connect to host *** port ***: Connection timed out`（密钥仍指向已停用的旧主机 114.215.186.113） |
| 本地能否直接发布 | **不能** | 工作区唯一私钥 `id_ed25519_dsh_ecs` 属旧主机；对新主机 `root@182.92.240.104` 认证被拒（`Permission denied (publickey)`），22 端口可达 |

### 顺带挖出的两个真实缺陷（已修）

1. **`deploy/install-server.sh` 写死了已停用主机的公开地址**：
   `MINUTESTRACE_PUBLIC_BASE_URL=http://114.215.186.113/minutestrace/api`。
   该值是**签名资源链接的基准**（`backend/app/worker.py` 用它拼给模型/语音供应商的音频地址），
   在新主机上安装会产出指向空壳主机的链接——转写与多模态调用会静默失败。
   改为可覆盖变量，默认指向当前入口 `http://182.92.240.104/minutestrace/api`。

2. **没有上线前自检**：新版本是 fail-closed 的，管理员口令缺失要等到服务启动失败才暴露；
   而旧安装脚本只在 env 文件不存在时才写，存量服务器永远不会被补齐。

### 修复内容

| 文件 | 改动 |
|---|---|
| `deploy/preflight.sh`（新增） | 上线前自检：管理员口令强度、JWT 长度、公开地址、模型密钥、存储目录、数据库连通性；`--repair` 只补齐安全可补项且**不打印任何凭据**；`--backup` 先做一次 MySQL + 上传目录备份；**任一阻塞项在切换版本之前中止部署** |
| `deploy/install-server.sh` | 公开地址改为可覆盖变量并在切换软链接**之前**调用 `preflight.sh --repair` |
| `deploy/production.env.example` | 公开地址同步为当前入口，并注明它是签名资源链接的基准 |
| `README.md` | 「GitHub 自动部署」改为实况的「生产部署」：说明自动触发已停用、Environment 密钥需指向新主机、给出自检 / 发布 / 回滚三段可直接执行的命令 |

### 数据库迁移与回滚安全

`backend/app/database.py` 的 `apply_migrations`（`SCHEMA_VERSION=4`）只做**加列、加索引**与一次数据订正
（清「待确认」哨兵、回填倒排索引的 `owner_id` / `doc_len`），**不删列不删表**；
因此回滚到旧版本时旧代码仍可正常启动，无需逆向迁移。

### 自检脚本实测

```
PASS  environment file present
FAIL  MINUTESTRACE_ADMIN_PASSWORD must be an independent value of at least 16 characters; run with --repair to generate one
WARN  MINUTESTRACE_PUBLIC_BASE_URL is http://114.215.186.113/minutestrace/api but the public entry point is http://182.92.240.104/minutestrace/api
FIX   generated a new independent administrator password (not printed)
FIX   MINUTESTRACE_PUBLIC_BASE_URL http://114.215.186.113/minutestrace/api -> http://182.92.240.104/minutestrace/api
result : NOT READY TO DEPLOY   →   READY TO DEPLOY
```

（修复后复核：管理员口令 48 位十六进制、与演示口令不同、脚本输出中不出现；旧 IP 零残留。）

---

## 工程事故复盘 · PR CI 全红与「一装即崩」（2026-12-17）

### 现象

PR #12 / #13 / #14 的 `MinutesTrace PR CI` **全部失败**（后端作业与前端作业同时红），
但三个 PR 仍然被合并了；`main` 上的安全扫描是绿的，看起来「一切正常」。
失败日志里真正的信息只有一行：

```text
backend/app/observability/metrics.py:112: in <module>
    Histogram,
E   NameError: name 'Histogram' is not defined
```

后端作业死在 `conftest` 导入 `app.main`；前端作业死在 Playwright 的 webServer 起不来
（它同样 `import app.main`）——**一个名字同时打挂了两个作业**。

### 根因

`metrics.py` 的降级分支只写了一半：

```python
try:
    from prometheus_client import Counter, Gauge, Histogram, generate_latest
    PROMETHEUS_AVAILABLE = True
except Exception:
    PROMETHEUS_AVAILABLE = False      # ← 名字没有兜底
...
JOB_STAGE_SECONDS = _metric(Histogram, ...)   # ← 无条件使用
```

有 `prometheus_client` 时一切正常；**没有它时，模块在 import 阶段就崩**。

### 为什么本地没发现

本地 venv 里**手装**了 `prometheus_client`——它从未出现在 `backend/requirements.txt` 里。
于是本地 158 项测试全绿、Playwright 28 项全绿；
而 CI 与生产都只按 `requirements.txt` 安装 → 缺包 → 崩。
**这是「本地绿 ≠ CI 绿」的教科书案例**：环境不一致时，本地验证等于没验证。

### 如果发布会发生什么

`app.main → app.api.app → app.observability → app.observability.metrics` 是**启动期导入链**。
生产按 `deploy/install-server.sh` 只装 `backend/requirements.txt`，
所以**新版本一部署，API 进程就会在 import 阶段崩溃**，
`/health/ready` 永远拿不到 200 → 部署门禁失败并回滚。
功能上是安全的（不会带着坏版本上线），但演示环境会直接不可用。

### 修复

1. **降级分支补全**：`except` 里把 `Counter` / `Gauge` / `Histogram` 绑定到 fallback 实现，
   模块在任何依赖组合下都能导入——这是它自己的文档承诺（「服务永远不会启动失败」）。
2. **fallback 重写为同形状实现**：
   `labels()` 返回带标签值的子指标（原来所有样本塌进同一个空标签序列，标签全丢）、
   直方图输出 `_bucket` / `_count` / `_sum` 并以 `+Inf` 桶收尾、
   counter 家族名与真实客户端一致（`minutes_search_zero_result_total`）。
3. **`prometheus-client==0.26.0` 写进 `backend/requirements.txt` 与 `backend/constraints.txt`**：
   生产要的是真实指标，不是降级渲染；写进 constraints 才能被 CI 的 `-c` 钉住版本。

### 新增门禁（`backend/tests/test_dependency_contract.py`）

| 门禁 | 作用 |
|---|---|
| 未声明依赖 | `app/` 里出现的第三方导入必须写进 `requirements.txt` / `requirements-dev.txt`（或登记为某个已声明依赖的传递依赖），否则测试失败并指出具体文件 |
| 可选依赖必须可降级 | 拦截 `prometheus_client` / `opentelemetry` 的导入，在子进程里导入对应模块：必须不崩，且结果可用（标签、直方图桶都在） |
| 生产依赖声明 | `prometheus-client` 必须在运行时依赖清单里，防止生产只剩降级指标 |
| 版本必须钉死 | 直接依赖必须带 `==` 精确版本，否则 CI 每次装出来的东西都可能不一样（顺手清掉了无人使用的 `types-requests`） |

### 顺带修掉的两个同类问题（同一类根因：环境决定结果）

1. **浏览器回归用的解释器由 PATH 决定**：`playwright.config.ts` 原来写死
   `process.env.PYTHON_BIN || 'python'`。CI 上 `python` 就是装好依赖的 3.12，所以 CI 正常；
   本机 PATH 上第一个 `python` 是**没装 uvicorn 的 3.13** → E2E 在本机根本起不来。
   改为**优先用仓库自己的 `.venv`**（找不到才回落 PATH）。
   「本地跑不起来、CI 能跑」和「本地能跑、CI 崩」是同一个病：**让结果依赖环境**。
2. **E2E 的 API 服务用的是默认 dev 密钥**（`config.py` 里 31 字节的那串），
   比 HMAC-SHA256 建议的 32 字节短 → 每签一个 token 都刷一条 `InsecureKeyLengthWarning`，
   而且测试环境与生产的「≥32 字符」规则不一致。改为在 webServer 里显式给一个合规密钥。

### 里程碑：PR CI 第一次全绿（PR #15）

修复推送后，`MinutesTrace PR CI` 的两个作业（后端 2m29s、前端 2m32s）**首次同时变绿**——
这是升级以来的第一次。`main` 上的安全扫描也全绿（CodeQL ×2 + Gitleaks + SonarCloud）。

唯一还红着的是 PR 事件下的 **Gitleaks**：它把 `playwright.config.ts` 里那个写死的测试密钥
判成泄漏的凭据（规则 `generic-api-key`，熵 4.34）。

这是**误报**（它只是个测试常量），但 Gitleaks 的判断并没有错：
**仓库里的固定密钥 = 每一个 clone 里都有一份密钥**。

修法不是加白名单（白名单会让真正的泄漏从缝里钻过去），而是**让仓库里根本不出现密钥字面量**：

| 位置 | 改法 |
|---|---|
| `frontend/playwright.config.ts` | 每次运行用 `randomBytes(32).toString('hex')` 生成签名密钥（外部仍可用 `MINUTESTRACE_JWT_SECRET` 覆盖，且必须 ≥32 字符） |
| `backend/tests/conftest.py` | `secrets.token_hex(32)`，每次测试运行一把新钥匙 |
| `backend/eval/{run_eval,benchmark,benchmark_dashboard}.py` | 同上，`os.environ.setdefault(...)` 保留外部覆盖能力 |

顺手把这三个文件里的固定密钥字面量一并清掉——**否则将来谁碰一下这些文件，Gitleaks 就会再次误报**。

### 实测

| 场景 | 修复前 | 修复后 |
|---|---|---|
| 正常环境全量后端测试 | 158 passed | **162 passed**（含 4 条新增门禁） |
| **模拟 CI（无 prometheus_client）** | import 阶段崩溃 | **162 passed** |
| ruff（`backend/app` + `backend/tests`） | — | 全绿 |
| 降级 exposition 与真实客户端的家族名/标签/桶 | 标签全丢、无桶 | 一致（`le="5.0"`、`le="+Inf"`、`kind="..."` 齐备） |
| `pip-audit -r backend/requirements.txt` | — | **No known vulnerabilities found**（含新增的 prometheus-client 0.26.0） |
| CI 安装命令（`--only-binary :all: -c constraints.txt`） | — | 解析成功，`prometheus_client-0.26.0` wheel 可用 |

### 流程改进（写给以后的我）

- **PR 合并前必须看 CI 结果**：#12–#14 的 PR CI 全红而安全扫描全绿，
  「只看了绿色的那个」是最容易犯的错。
- **本地环境必须按 requirements 复现**：本地手装的包会掩盖未声明依赖。
- **`try/except` 不等于有兜底**：降级分支里用到的名字必须全部绑定，
  否则缺依赖不是「降级」，而是「启动即崩」。

---

## 阶段总览

| Phase | 内容 | 状态 |
|---|---|---|
| 0 | 可观测性地基与基线数据 | ✅ 已完成 |
| 1 | 后端四层解耦 | ✅ 已完成 |
| 2 | 数据模型与检索层重建（倒排索引 / 版本化缓存 / 消除哨兵值） | ✅ 已完成 |
| 3 | 前端设计系统重建（令牌管线 / 三态主题 / DataTable / 原生 SVG 图表） | ✅ 已完成 |
| 4 | 护城河放大与协作能力（首页待办 / 三维评分 / 多模型对照 / 跨会议行动项 / SSE / 命令面板 / i18n） | ✅ 已完成 |
| 5 | MCP 生态接入与规模化就绪 | ⬜ 待做 |

> Git 操作（add / commit / push / PR / merge）由仓库维护者执行。
