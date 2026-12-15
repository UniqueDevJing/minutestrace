# MinutesTrace 系统级质检与优化报告

> **现状说明（2026-12-15）**：本文为历史质检记录，下方早期结论（7 项测试等）已被六阶段改造取代。功能/运维现状以 `README.md` 为单一现状源，接口契约以 `openapi.yaml` 为准；六阶段实施结果见文末「六阶段改造实施结果」。

## 范围与结论

检查对象为 FastAPI 后端、持久化任务 Worker、LangGraph 审校、SSE 事件流、文件上传/导出、管理员配置和 Vue 工作台。覆盖会议→资料→转写→说话人→纪要→Agent 审校→人工批准→导出的完整链路。

当前结论：**本地链路已通过，可进入预发布验收；生产仍需 MySQL、真实百炼 Key、Nginx 与多进程场景复测。**

本次复核补充了四组可重复的演示数据：已完成会议、待人工确认会议、客户成功复盘和待开始会议；每组数据包含真实关联的转写片段、资料文件、纪要版本、行动项、Agent 节点和模型调用记录。种子逻辑为增量写入，不会覆盖已有会议。

## 优化优先级清单

| 编号 | 级别 | 问题/风险 | 修复状态 |
|---|---|---|---|
| MT-P0-01 | 致命 | 非管理员 dashboard 原始统计查询包含其他所有者数据 | 已修复：会议、审校、行动项、证据片段统计统一按 owner 过滤 |
| MT-P0-02 | 致命 | 同一幂等键并发创建任务可能触发唯一键 500 | 已修复：捕获 `IntegrityError`，返回已创建任务 |
| MT-P1-01 | 严重 | DB 提交失败后已落盘文件成为孤儿文件 | 已修复：提交异常 rollback 并删除最终文件 |
| MT-P1-02 | 严重 | stale worker 恢复逻辑会把所有 running AgentRun 改成 queued | 已修复：只恢复与过期 Job 关联的运行 |
| MT-P1-03 | 严重 | 会议详情页提交任务后不自动刷新，用户无法可靠观察状态 | 已修复：任务进行中每 2.5 秒轮询，卸载时清理定时器 |
| MT-P2-01 | 建议 | SSE ticket replay cache 仍为单进程内存结构，多 worker 不能共享 | 待后续：生产多副本时迁移 Redis/数据库票据存储 |
| MT-P2-02 | 建议 | `MinutesVersion(meeting_id, version)` 缺少数据库唯一约束 | 待后续：配套生产迁移脚本后增加约束 |
| MT-P1-04 | 严重 | 演示环境仅有一条会议，首页统计、资料中心和运行观测无法展示完整产品闭环 | 已修复：增加四组互相关联且可重复执行的演示数据，并保留生产禁用种子保护 |
| MT-P2-03 | 建议 | 工作台中英文文案混杂，招聘展示时产品定位不够直接 | 已优化：统一侧栏、面包屑、首页关键文案与卡片层级 |

## 验证记录

- 后端：`PYTHONPATH=backend .venv\Scripts\python -m pytest -q`，7 项通过；`compileall` 通过。
- 前端：`npm run build` 通过，产物 JS gzip 约 61.5 KB。
- 演示数据：四组会议、19 条转写片段、3 份纪要、3 条 Agent 运行轨迹和 9 条模型调用记录可由启动种子自动生成；重复启动不会重复插入。
- 依赖：当前生产依赖未发现 npm 审计漏洞；Python 依赖已锁定版本。

## 上线前人工门禁

1. 使用生产 MySQL 执行迁移/备份恢复演练，禁止 SQLite 作为生产库。
2. 注入随机 JWT Secret、非默认演示密码和百炼 Key，确认生产启动校验通过。
3. 运行两个 Worker 实例验证同一幂等键只产生一个 Job，并验证 stale recovery 不误改其他运行。
4. 实测 512 MB 边界、错误 MIME、断点重连、导出中文字体和对象级越权。
5. 若部署多副本，先完成 Redis/数据库 SSE ticket 共享，再开放横向扩容。

## 本轮创新改造与第二轮质检（2026-11-21）

### 产品改造

首页新增“证据兑现状态”面板，把会议记录真正落到执行层：证据覆盖率、可回溯行动项、负责人缺口、截止时间缺口和待人工确认版本均由 `/dashboard` 按当前用户权限实时计算。面板提供直达正式纪要处理入口，避免只展示“AI 已生成”的空泛指标。

### 验证证据

- 后端 `PYTHONPATH=backend python -m pytest backend/tests -q`：7 项通过，保留 1 条 LangGraph 弃用提示。
- 前端 `npm run build`：通过，`vue-tsc` 与 Vite 构建均通过。
- 浏览器质检：本地登录、首页 API 数据渲染、桌面端截图和 390px 手机端截图均通过；未发现横向溢出，新面板在移动端折叠为单列。
- 对抗式校准：临时移除 dashboard 的 `visible_meetings` 所有者过滤后，`test_dashboard_stats_do_not_include_other_owners` 按预期失败；恢复过滤后，原测试重新通过。

### 仍需上线前确认

- 真实服务器的 MySQL、Nginx、systemd、百炼 Key 与上传 512 MB 边界尚未在本地替代环境中证明，部署后仍需读取服务健康检查证据。
- SSE ticket 仍为单进程内存结构，多副本前必须迁移到 Redis 或数据库。
- `MinutesVersion(meeting_id, version)` 的生产唯一约束仍需配套迁移脚本。


## 六阶段改造实施结果（2026-12-15，分支 fix/minutestrace-upgrade，本地提交未推送）

| 阶段 | 内容 | 提交 |
|---|---|---|
| 0 | 安全止血：fail-closed 配置、SSRF 白名单、限流配额 | ce868c2 |
| 1 | 数据完整性：转写版本化、批准证据、Worker 租约、唯一约束/迁移、备份脚本 | a01e753 |
| 2 | FRAME 事实层、分块抽取、注入隔离、真实置信度、证据指标 | 44fcbc3 |
| 3 | ASR Provider 接口、词级时间戳、说话人改名/合并/审核队列 | 1c77a6b |
| 4 | 跨会议证据 RAG（只索引最新已批准、强制引用、无证据拒答）、导出带证据原文（docx/pdf/md）、行动项导出（csv/md/json）、只读 MCP 工具接口（JWT 鉴权） | bc28103 |
| 5 | PR CI（ruff/覆盖率/pip-audit/npm audit/E2E）、CodeQL+gitleaks、actions 钉 SHA、健康检查查 DB/Worker 心跳、依赖漏洞升级、文档单一现状源 | 本提交 |

验证证据（2026-12-15 本地实测）：

- 后端全量：`pytest backend/tests -q --cov=backend/app` → **98 passed**，覆盖率 **85.29%**（CI 门禁 fail_under=80）。
- `ruff check backend/app backend/tests` 通过；`pip-audit -r backend/requirements.txt` → No known vulnerabilities found（升级 fastapi 0.168.1 / langgraph 1.3.3 / PyJWT 2.15.1 / python-multipart 0.0.34 / pydantic-settings 2.16.4 / pytest 9.2.0 后）。
- 前端 `npm run build`（vue-tsc + vite）通过；`npm audit` 本地被 registry 策略 403 拦截，未在本地验证，CI 中执行。
- 真实服务冒烟（uvicorn API + Worker + MCP stdio，隔离 SQLite）：`/health` 与 `/health/ready` 均 200 且 worker=ok；登录后 `/knowledge/ask` 返回带引用答案、无证据问题 refused=true；行动项 CSV 含证据原文；MCP initialize/tools/list/tools/call 正常。冒烟发现并修复 API+Worker 并发 seed 竞态（Worker 不再 seed，seed 冲突重试）。
- 未验证：生产 MySQL/HTTPS/真实百炼与 ASR 供应商、FunASR/WhisperX 真实部署 CER/DER、GitHub Actions 实际运行（本地未推送）、飞书/钉钉/邮件外部派单（仅提供导出导入面）。
