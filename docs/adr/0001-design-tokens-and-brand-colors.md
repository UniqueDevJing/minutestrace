# ADR 0001 · 设计令牌管线、品牌色与对比度基线

- 状态：**已接受**
- 日期：2026-12-17
- 关联阶段：Phase 3 · 前端设计系统重建
- 相关文件：`frontend/design/tokens/`、`frontend/scripts/`、`frontend/src/styles/`

## 背景

改造前的前端样式由 `frontend/src/styles.css`（775 行）与 `frontend/src/styles/variables.css`
（60 行）两套文件叠写而成，`.product-shell` 一个选择器被定义了 30 次，
`.side-rail` 被定义了 15 次。结果是：

- 改一个颜色要同时改三个地方，改漏一处就出现「白底黑块」；
- 深色主题靠事后覆盖实现，漏覆盖的选择器在深色下不可读；
- 硬编码色值散落在 306 处，无法审计也无法验证；
- 状态文案在各视图里各写一份，出现过原始英文（`approved` / `in_progress`）。

同时方案 §10.8 给出了硬性预算：首屏 JS gzip ≤ 120 kB、首屏 CSS gzip ≤ 25 kB、
LCP ≤ 2.0 s、INP ≤ 200 ms、CLS ≤ 0.05。

## 决策

### 1. 令牌管线：JSON → 语义 → CSS，构建期强制校验

```
design/tokens/primitive.json        原始色板（只说「有哪些颜色」）
design/tokens/semantic.light.json   浅色语义映射
design/tokens/semantic.dark.json    深色语义映射
design/tokens/{typography,spacing,radius,layout}.json
        │  scripts/build-tokens.mjs（零第三方依赖）
        ▼
src/styles/tokens.css        :root
src/styles/tokens-dark.css   [data-theme="dark"]
```

构建脚本做三件在运行时看不出来的事：

1. **解析引用**：语义令牌可写 `{palette.coral.600}` / `{alpha.ink-13}`，
   构建时解析为字面量。品牌色因此只在一个地方改。
2. **强制两套主题键集一致**：浅色少一个键，深色就少一个键，脚本直接抛错。
   这把「深色主题漏配一个变量」从运行时的隐性错误提前到构建期失败。
3. **产物可校验**：`--check` 比对已提交的 CSS 与源文件，不一致时退出码 1。

共生成 **94 个令牌**（颜色 43 + 排版 + 间距 + 圆角 + 动效 + 布局）。

### 2. 品牌色：珊瑚橙 + 深墨绿 + 米白，主色下调至满足 AA

生产实际观感是珊瑚橙 + 深墨绿 + 米白，废弃原来的 `--app-blue` 系列。
但生产珊瑚 `#c76a4d` 对白字只有 **3.75:1**，不达 WCAG AA。

| 令牌 | 浅色 | 深色 | 理由 |
|---|---|---|---|
| `--color-primary` | `#b25a3f` | `#ff9271` | 浅色主色对白字 **4.74:1**；深色主色对深底 **8.13:1** |
| `--color-rail` | `#122a2d` | `#0b1214` | 深墨绿导航与「证据脉冲」面板 |
| `--color-bg` | `#f1eee7` | `#101719` | 米白背景 |

### 3. 为「浅色底上的文字」单独设立 `-strong` 令牌

一个颜色要同时当填充色和文字色时，浅色底上的文字往往不达标。
因此 success / warning / danger / info / primary 各配一个 `-strong` 变体，
专门用于「彩色文字落在同色淡底上」：

| 令牌 | 值 | 落在同色淡底上的对比度 |
|---|---|---|
| `--color-success-strong` | `#316342` | **5.91:1**（底 `#e2efe4`） |
| `--color-primary-strong` | `#9c4c34` | **4.96:1**（底 `#f7e6de`） |

配套的 `--color-*-subtle` 是淡底，`--color-*-strong` 是其上的文字色。
这一对关系由 `scripts/check-token-contrast.mjs` 固化为门禁。

### 4. `text-muted` 从 `#71807d` 降到 `#596764`

`#71807d` 在米白底上是 **4.06:1**，对 10px 的辅助文字不够。
米白背景已经接近纯白，没有再往上提的空间，只能压暗文字。
降到 `#596764` 后，在最浅的 `--color-surface` 上是 **5.83:1**，
在最深的 `--color-bg-subtle` 上是 **4.70:1**，全部达标。

### 5. 对比度校验器只校验「系统承诺的配对」

`scripts/check-token-contrast.mjs` 维护一张**配对白名单**，而不是校验全部组合：

- `--color-success` 等纯色只做填充（脉冲点、警告描边），不是前景色，
  因此「success 落在 success-subtle 上」不是受支持的组合，文字场景用 `-strong`；
- `--color-primary` 是填充色与描边色，落在它上面的文字用 `--color-on-primary`。

按全矩阵校验会逼出无意义的配色妥协；按白名单校验则把「系统承诺过什么」
写成可执行的断言。当前 **72 组配对 × 2 套主题**全部通过。

### 6. 图表不用 ECharts，改用原生 SVG

方案 §10 写的是「ECharts 按需引入」，但 §10.8 的首屏 JS gzip ≤ 120 kB 是硬验收项，
而 ECharts 核心单独就有约 500 kB 裸体积（line 88K + pie 56K + tooltip 108K +
legend 92K + core），实测引入后首屏 JS gzip 达 **271.34 kB**。两者不可兼得。

**决定：放弃 ECharts，用原生 SVG 实现图表。**

| 项 | 引入 ECharts | 原生 SVG |
|---|---|---|
| 首屏 JS gzip | 271.34 kB ❌ | **88.12 kB** ✅ |
| 几何 | `preserveAspectRatio="none"` 会拉伸变形 | 按容器真实像素绘制，1 轴单位 = 1 像素 |
| 主题跟随 | 需要监听主题变化重绘实例 | 颜色全部走 CSS 变量，浏览器自动跟随 |
| 可访问性 | Canvas 图表读屏不可读 | 附 `sr-only` 数据表 + `aria-label` + 键盘导航 |

## 结果

| 门禁 | 阈值 | 实测 |
|---|---|---|
| 首屏 JS gzip | ≤ 120 kB | **88.12 kB** ✅ |
| 首屏 CSS gzip | ≤ 25 kB | **12.81 kB** ✅ |
| `styles/` 硬编码 hex（令牌文件除外） | ≤ 10 处 | **0 处** ✅ |
| 令牌对比度 | ≥ 4.5:1 | **72 组全部通过** ✅ |
| 跨域字体请求 | 0 | **0**（fontsource 自托管）✅ |
| `backdrop-filter` | ≤ 1 处 | **1 处** ✅ |

## 后果

- **正面**：改主题、改品牌色、换间距都只动 `design/tokens/*.json`；
  构建期就会暴露漏配；CI 能在合并前拦住体积与对比度回归。
- **负面**：令牌管线是自研脚本，需要维护；新增颜色必须同时登记进
  `primitive.json` 与两套 `semantic.*.json`，漏一处构建失败（这是刻意的）。
- **需要持续维护的脚本**：
  `build-tokens.mjs`（生成与校验）、`check-token-contrast.mjs`（对比度门禁）、
  `check-bundle-budget.mjs`（体积与跨域字体门禁）。
