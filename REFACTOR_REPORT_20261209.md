# MinutesTrace 深度对照与重构回执

日期：2026-12-09
范围：本地 `main` 工作区；不含生产探测、不含真实会议资料、不含真实模型调用。

## 对照结论

本次没有把公开项目当作可以直接复制的模板，而是把它们解决的真实问题映射回 MinutesTrace 的现有数据流：

| 外部项目吸收的设计 | MinutesTrace 原有缺口 | 本轮落地方式 |
| --- | --- | --- |
| [Quill](https://github.com/Team-AER/quill) 的时间戳/证据回看 | 纪要只保存片段 ID，阅读器需要再次猜测如何回看 | `GET /meetings/{id}/minutes` 同步返回引用片段；前端 SEG 链接带原文预览并跳转转写 |
| [AI Meeting Minutes](https://github.com/alinur527/ai-meeting-minutes) 的人工确认与行动项留痕 | 模型失败可能被空问题列表掩盖；回退结果没有来源标识 | `_meta.generation_source/provider_status`；模型审查失败生成高严重度问题，不能自动通过 |
| 可维护会议系统普遍采用的阶段化处理 | 无效证据在生成后被静默过滤；审批入口信任旧快照 | 生成阶段归一化并保留无效引用；审批事务内按当前会议片段再次校验 |
| 生产任务系统的幂等与租约思路 | 同一会议并发生成可能同时计算同一版本号 | 生成与批准都按会议行锁串行化版本分配（MySQL）；现有幂等键和任务重试保持不变 |

## 已完成的代码重构

- `backend/app/ai.py`：为模型调用增加显式状态，不再用 `None/[]` 代表成功。
- `backend/app/schemas.py`：为审查响应增加严格的 `ReviewIssues` 契约；坏 JSON 或缺字段不会被当作“没有问题”。
- `backend/app/worker.py`：新增证据归一化函数；纪要写入生成来源、模型状态、无效引用；任务结果也返回这些信息。
- `backend/app/agent_graph.py`：统一审查五类内容的证据；检测混合有效/无效 ID；模型不可用时 fail-closed。
- `backend/app/main.py`：纪要 API 返回证据片段；行动项 API 返回来源片段；批准时重新校验证据并锁定会议版本号。
- `frontend/src/views/Minutes.vue`：显示模型/规则来源和模型状态，结论的证据链接带片段预览。
- `frontend/src/styles.css`：补充来源成功状态样式。

## 证据化验证

### CONFIRMED

1. 后端全量测试：

   ```powershell
   D:\Python\python.exe -m pytest -q
   ```

   原始结果：`37 passed, 1 warning in 21.87s`。

2. 前端构建：

   ```powershell
   npm run build
   ```

   原始结果：Vite 构建成功，JS gzip `63.24 kB`，CSS gzip `14.54 kB`。

3. 浏览器冒烟：

   ```powershell
   $env:PATH='D:\Python;'+$env:PATH
   npm run test:e2e -- --reporter=line
   ```

   原始结果：`2 passed (12.9s)`。该套件目前是登录/列表/纪要入口冒烟，不等价于完整业务验收。

4. 测试信号校准：临时移除 `topics` 证据校验后，新增回归用例明确失败：`1 failed`；恢复代码后再次全量 `36 passed`。因此本轮新增测试确实能捕获该类回归。

### UNVERIFIED

- MySQL 8 多 Worker 并发下的行锁行为和版本冲突恢复：本地没有把生产数据库作为测试替身，不能把 SQLite 结果外推为生产结论。
- 真实 ASR/LLM 的超时、429、坏 JSON 与供应商恢复：本轮仅使用本地故障注入，不消耗真实额度。
- 多进程部署下 SSE ticket 的共享一次性消费：现实现仍是进程内 replay cache，生产多 Worker 需 Redis/共享存储改造后再验收。
- 长音频内存峰值、上传断点续传和浏览器完整“上传→转写→纪要→审查→批准→导出”闭环：当前 E2E 尚未覆盖，不能宣称上线级通过。

## 后续优先级

P0：为 SSE ticket 引入共享 TTL 存储；在 MySQL 隔离环境运行并发 Worker/审批测试。
P1：补齐真实浏览器主流程和 provider 故障恢复；把模型来源、人工确认和失败原因纳入运营告警。
P2：补充音频播放器/时间戳跳转、断点上传和长音频性能基线。
