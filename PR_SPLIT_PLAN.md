# 提交、推送与 PR 指南（升级 Phase 0–4）

> **本文件只是方案。** 所有 `git add` / `commit` / `push` / `PR` / `merge`
> 由仓库维护者执行；助手不执行任何 Git 写操作。

## 0. 当前仓库状态

| 项 | 值 |
|---|---|
| 基线提交 | `b3bf47c`（`fix(p0)` 审计阻断项） |
| 当前分支 | `main`（与 `origin/main` 同步） |
| 远端 | `https://github.com/UniqueDevJing/minutestrace.git` |
| Git 身份 | 胡景晟 `<3573851322@qq.com>`（已配置） |
| `gh` CLI | 2.94.0 已安装 |
| 工作区 | **44 修改 · 3 删除 · 52 新增**，升级 Phase 0–4 的全部改动**一次都没提交过** |

## 1. 为什么是 4 个提交而不是 7 个

升级的**中间状态已经不在磁盘上了**。`b3bf47c` 里的前端还是旧的
（`src/styles.css` + `.product-shell`），Phase 3 重建的前端从未被提交过；
而 Phase 4 的 i18n codemod 又重写了 Phase 3 写下的每一个视图。

因此：

- **「Phase 3 单独一个 commit」在文件层面不存在** —— 要得到它，
  必须先把 codemod 的结果逆向还原，而 `translate('共 {p0} 条', { p0: n })`
  这类改写**无法机械回退**（原表达式已不可恢复）。
- 后端同理：Phase 0 的埋点散落在 `app/ai.py`、`app/models.py` 等
  Phase 1/2 也要改的文件里；Phase 4 的 `review_scoring.py`、`model_diff.py`
  和三个路由的 SSE / 对照端点都长在 Phase 1 新建的目录里。
- 用 `git add -p` 手工挑 hunk 确实能切出 7 个 PR，但**中间态的 CI 会是红的**
  （视图改了一半 `$t()` 调用而目录还没进仓库 → 构建失败）。

**结论**：按**文件归属**切，是 git 能表达、且每个 PR 都能绿的唯一切法。
4 个提交、4 个 PR、4 次合并，边界干净、可审阅、CI 全绿。
阶段叙事放在 commit 正文、PR 正文和 `UPGRADE_PROGRESS.md` 里讲清楚。

## 2. 四个阶段

| # | 分支 | 提交 | 路径 | 命中项 |
|---|---|---|---|---|
| 1 | `refactor/backend-four-layer` | `refactor(backend): four-layer decoupling, observability, data model rebuild and review policies` | `backend/` | 92 |
| 2 | `feat/frontend-design-system-i18n` | `feat(frontend): design system rebuild with full i18n externalisation and collaboration features` | `frontend/` | 77 |
| 3 | `docs/upgrade-plan-and-progress` | `docs: upgrade plan, progress log, audit report and architecture decision records` | `README.md` `UPGRADE_*.md` `AUDIT_*.md` `docs/` `tools/` `PR_SPLIT_PLAN.md` | 9 |
| 4 | `ci/upgrade-quality-gates` | `ci: design token, contrast, bundle budget and i18n coverage gates` | `.github/workflows/ci.yml` `.gitignore` | 2 |

**阶段 1 之后**（后端已提交，前端仍是旧版）：后端 158 passed；
**阶段 2 之后**：前端 28 passed + `check:design` 全绿；
**阶段 3、4**：只动文档与工作流，CI 必然全绿。

## 3. 一键执行（推荐）

```bash
bash tools/commit-and-push.sh            # 真正执行
bash tools/commit-and-push.sh --dry-run  # 只打印计划，不动任何东西
```

脚本分两步：

1. **先把 4 个 PR 全开出来** —— 四个阶段碰的文件集互不重叠，
   所以每个分支都能各自从 `main` 切出来，每个 PR 的 diff 就是干净的一个阶段。
2. **再按 1→2→3→4 逐个合并** —— 合并前先 `gh pr checks --watch` 等 CI 绿，
   合并后同步本地 `main`。

按 `q` 可随时退出；**重跑脚本会从断点续跑**（已合并的阶段自动跳过）。

> 仓库既有合并风格是 `Merge pull request #N from ...`（**merge commit，不是 squash**），
> 所以用 `gh pr merge --merge`，不要用 `--squash`。

## 3.1 只关心 PR 与 merge 的命令

```bash
cd /c/Users/Dominion/WorkBuddy/2026-12-10-18-49-26/minutestrace

# 看已有的 PR
gh pr list --state open
gh pr list --state all --limit 10

# 看某个 PR 的详情：可合并性、CI、变更文件
gh pr view <PR号> --json title,state,mergeable,mergeStateStatus,url,files
gh pr diff <PR号> --stat

# 等 CI 跑完（阻塞直到结束）
gh pr checks <PR号> --watch --interval 15

# 合并（merge commit，与仓库既有风格一致）
gh pr merge <PR号> --merge --delete-branch

# 合并后同步本地
git checkout main
git pull --ff-only origin main
git log --oneline -8
```

参数含义：

| 参数 | 作用 | 本项目用哪个 |
|---|---|---|
| `--merge` | 产生 merge commit，历史里显示 `Merge pull request #N` | ✅ **与仓库现有 4 个 PR 一致** |
| `--squash` | 压成一个提交，历史里只有一行 | ❌ 会丢掉 PR 编号痕迹 |
| `--rebase` | 线性历史，无 merge commit | ❌ 仓库没有这个风格 |
| `--delete-branch` | 合并后删远端分支 | ✅ 建议加 |
| `--auto` | CI 绿了自动合并 | ⚠️ 想自己点合并就别加 |

**合并顺序**：必须 1 → 2 → 3 → 4。四个分支都从同一个 `main` 切出且文件集互不重叠，
所以顺序合并不会产生冲突，但乱序合并会让后面的 PR 落后于 main。

## 4. 手工执行（不用脚本时）

### 阶段 1 · 后端

```bash
cd /c/Users/Dominion/WorkBuddy/2026-12-10-18-49-26/minutestrace
git checkout -b refactor/backend-four-layer main
git add -- backend
git commit -m "refactor(backend): four-layer decoupling, observability, data model rebuild and review policies"
git push -u origin refactor/backend-four-layer
gh pr create --base main --head refactor/backend-four-layer \
  --title "refactor(backend): four-layer decoupling, observability, data model rebuild and review policies" \
  --body "把 1978 行的单体后端拆成 domain / application / infrastructure / api 四层，补上可观测性，重建数据模型，并加入 Phase 4 的审校域规则。main.py 2056 行 → 13 行。分层由 AST 断言机械守护。pytest 158 passed，ruff 全绿，48/48 路由不变，OpenAPI schema 逐字节一致。"
# 等 CI 绿 → 合并
gh pr merge refactor/backend-four-layer --merge --delete-branch
git checkout main && git pull --ff-only
```

### 阶段 2 · 前端

```bash
git checkout -b feat/frontend-design-system-i18n main
git add -- frontend
git commit -m "feat(frontend): design system rebuild with full i18n externalisation and collaboration features"
git push -u origin feat/frontend-design-system-i18n
gh pr create --base main --head feat/frontend-design-system-i18n \
  --title "feat(frontend): design system rebuild with full i18n externalisation and collaboration features" \
  --body "Phase 3 设计系统 + Phase 4 协作能力 + Phase 4 i18n。i18n codemod 重写了 Phase 3 写下的每个视图，按 hunk 拆会产生构建不起来的中间态，因此前端作为一个整体落地。553 条消息键；后端只返回零件、句子由前端按当前语言组装。npm run check:design 全绿，Playwright 28 passed，首屏 JS 108.01 kB gzip（预算 120），CLS 0.000。"
gh pr merge feat/frontend-design-system-i18n --merge --delete-branch
git checkout main && git pull --ff-only
```

### 阶段 3 · 文档

```bash
git checkout -b docs/upgrade-plan-and-progress main
git add -- README.md UPGRADE_PLAN_20261216.md UPGRADE_PROGRESS.md AUDIT_20261216.md docs tools PR_SPLIT_PLAN.md
git commit -m "docs: upgrade plan, progress log, audit report and architecture decision records"
git push -u origin docs/upgrade-plan-and-progress
gh pr create --base main --head docs/upgrade-plan-and-progress \
  --title "docs: upgrade plan, progress log, audit report and architecture decision records" \
  --body "升级方案（Phase 0-5 路线图 + 8 条决策）、已落地并验证的阶段进度日志、八维质检报告与架构决策记录。"
gh pr merge docs/upgrade-plan-and-progress --merge --delete-branch
git checkout main && git pull --ff-only
```

### 阶段 4 · CI

```bash
git checkout -b ci/upgrade-quality-gates main
git add -- .github/workflows/ci.yml .gitignore
git commit -m "ci: design token, contrast, bundle budget and i18n coverage gates"
git push -u origin ci/upgrade-quality-gates
gh pr create --base main --head ci/upgrade-quality-gates \
  --title "ci: design token, contrast, bundle budget and i18n coverage gates" \
  --body "接入 i18n 覆盖率门禁，并把生成的设计令牌与测试产物挡在仓库之外。"
gh pr merge ci/upgrade-quality-gates --merge --delete-branch
git checkout main && git pull --ff-only
```

## 5. 每个 PR 推送前的自检

```bash
# 后端（阶段 1 之后）
cd /c/Users/Dominion/WorkBuddy/2026-12-10-18-49-26/minutestrace
PYTHONPATH=backend .venv/Scripts/python.exe -m ruff check backend/app backend/tests
PYTHONPATH=backend .venv/Scripts/python.exe -m pytest backend/tests -q      # 期望 158 passed

# 前端（阶段 2 之后）
cd frontend
npm run build            # 含 vue-tsc 类型检查
npm run check:design     # 令牌一致性 / 对比度 72 组 / 体积预算 / i18n 553 键
npm run test:e2e         # 期望 28 passed
```

## 6. 已知的坑

1. **`frontend/test-results/` 里若残留大量产物，Playwright 会在启动时直接中止**
   （批量删除被沙箱拦下）。跑测试前先 `rm -rf frontend/test-results`。
2. **`backend/app/security.py` 是删除不是修改**，显示为 `D` 属正常；
   `git add -- backend` 会一并处理。
3. **`backend/app/domain/` 只允许 import `typing` 与 `__future__`**，
   由 `backend/tests/test_architecture_boundaries.py` 用 AST 机械校验 ——
   任何 `import re` 之类的漏网都会让 CI 失败。
4. **`frontend/src/design/status.ts` 与 `theme.ts` 存的是「键」不是已翻译文本**。
   改成存译文会让语言在模块加载时就被固化，切换语言不生效。
   这条在 Phase 3 → 4 的 diff 里很容易被「顺手优化」掉。
5. **后端限流与 SSE ticket 是进程内状态**，当前生产 `--workers 1` 下正确；
   若将来加 worker 必须先换掉这两处。
