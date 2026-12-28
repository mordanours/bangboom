# BangBoom 空间微应用开发规范（AI 生成前必读）

> **精简注入版同步提醒**：后端自动注入给 AI 的精简规范位于 [backend/app/prompts/space_dev_spec_compact.md](../../backend/app/prompts/space_dev_spec_compact.md)（修改本规范时请务必同步更新精简版）。
> **文档定位**：本规范为 BangBoom 空间微应用（单文件 `app.html`）的**强制执行标准与交付检查清单**。凡生成、重构或修改 BangBoom 空间微应用前，AI 与开发者**必须先完整通读本文档**并逐项对照执行。
> **协议版本**：`mini-muse-space-v1`
> **前置参考**：底层存储与导入导出契约详见 [space-package-spec.md](space-package-spec.md)

---

## 目录

1. [首屏性能规范（2026-12-28 期末复习微应用教训）](#1-首屏性能规范2026-12-28-期末复习微应用教训)
2. [移动端排版规范](#2-移动端排版规范)
3. [设计风格与视觉 Token](#3-设计风格与视觉-token)
4. [结构、桥接与沙箱规范](#4-结构桥接与沙箱规范)
5. [内容组织与数据完整性规范](#5-内容组织与数据完整性规范)
6. [交付前检查清单（必检项）](#6-交付前检查清单必检项)
7. [规范引用方式与后续接入约定](#7-规范引用方式与后续接入约定)

---

## 1. 首屏性能规范（2026-12-28 期末复习微应用教训）

> **事故复盘**：2026-12-28 期末复习微应用在弱网/手机端出现长时间白屏、巨型 SVG 撑爆视口、全部题目一次挂载卡顿等问题。根因在于阻塞式外部 CSS/字体/CDN 脚本、无兜底尺寸的矢量图标以及全量同步渲染。以下规范全部为**硬性约束**。

### 1.1 资源加载顺序与防阻塞
- [ ] **内联 `<style>` 置顶**：所有核心布局与视觉样式必须内联写在 `<head>` 中，且**位于任何外部 `<link>`、字体或 `<script>` 之前**，确保首字节解析后立即完成样式绘制。
- [ ] **禁止阻塞渲染的外部 CSS**：严禁在 `<head>` 直接写同步 `<link rel="stylesheet" href="https://...">`（包括 Google Fonts、KaTeX CSS、图标库 CSS 等）。外部样式必须通过 JS 动态异步注入（或采用 `media="print" onload="this.media='all'"`），且加载失败时页面可读性不受损。
- [ ] **CDN 多源竞速 + 3 秒超时降级**：如需加载第三方增强库（如 KaTeX、Marked、Highlight.js），必须配置至少 2–3 个镜像源并发竞速（如 `jsDelivr` / `cdnjs` / `BootCDN` / `unpkg`），并设置 **3000ms 硬超时**；超时或全部失败后静默降级，不得阻塞交互或弹出报错。

```html
<!-- 推荐模式：CDN 多源竞速 + 3 秒超时降级 -->
<script>
function loadExternalAssetRace(urls, type, timeoutMs = 3000) {
  return new Promise((resolve, reject) => {
    let settled = false;
    let failed = 0;
    const timer = setTimeout(() => {
      if (!settled) { settled = true; reject(new Error('CDN_TIMEOUT')); }
    }, timeoutMs);

    urls.forEach((url) => {
      const el = type === 'css'
        ? Object.assign(document.createElement('link'), { rel: 'stylesheet', href: url })
        : Object.assign(document.createElement('script'), { src: url, async: true });
      el.onload = () => {
        if (settled) return;
        settled = true;
        clearTimeout(timer);
        resolve(url);
      };
      el.onerror = () => {
        el.remove();
        failed += 1;
        if (!settled && failed >= urls.length) {
          settled = true;
          clearTimeout(timer);
          reject(new Error('CDN_ALL_FAILED'));
        }
      };
      document.head.appendChild(el);
    });
  });
}
</script>
```

### 1.2 渐进渲染与视图缓存
- [ ] **正文不等 CDN，先出内容再升级**：打开页面后立即输出可读正文（纯文本、语义化 HTML、可读公式原文或基础表格），待 CDN 增强库就绪后再异步对当前可见区域做二次升级渲染（如公式排版、代码高亮）。
- [ ] **静态骨架直接写 HTML，JS 只做增强**：页面的顶部栏、主导航、首屏容器骨架（甚至首个默认视图的核心内容）必须直接写在静态 HTML 中，避免 `<div id="app"></div>` 空壳等待 JS 执行才出首屏。
- [ ] **只渲染当前视图，切换再渲染并缓存**：多栏目/多题型/多章节应用禁止在首屏一次性把所有面板 DOM 全部渲染挂载。仅渲染当前激活视图；切换至其他视图时按需渲染，并对已渲染结果做内存或 DOM 缓存，切回时直接复用。

### 1.3 图标尺寸兜底与单文件体积
- [ ] **所有 SVG / 图片必须写 HTML 级 `width` 和 `height` 属性**：每一个 `<svg>`、`<img>` 标签都必须在标签属性上显式声明固定尺寸（如 `<svg width="16" height="16" viewBox="0 0 24 24" ...>`），确保即使 CSS 未加载或失效，也不会出现撑满全屏的巨型图标。
- [ ] **单文件体积 < 1MB，数据内嵌**：所有结构化数据、题目、日程、文案直接内嵌在单文件 HTML 内（无后端接口依赖），整个 `app.html` UTF-8 字节数**严格小于 `1,000,000` 字节（1MB）**（后端硬性限制 `_MAX_APP_HTML_BYTES = 1_000_000`，建议控制在 **800KB 以内** 以预留 manifest 与状态注入余量）。

---

## 2. 移动端排版规范

> **设计原则**：以手机竖屏（375×667 / 390×844）作为第一设计基线，再向上兼容桌面端。目标只有一个：**打开即读正文，拒绝信息轰炸与顶栏堆叠**。

- [ ] **头部总高 ≤ 屏幕 20%**：移动端首屏顶部区域（含标题、状态、导航）总高度不得超过视口高度的 20%（约 `80px–120px`）；禁止大号 Hero 横幅、装饰性大头图或三层堆叠顶栏。
- [ ] **标题 + 状态合并一行小字**：空间标题与核心状态（如进度、倒计时、计数）压缩合并在一行紧凑展示，使用简洁分隔符（如 `·`），避免标题占两行、状态卡片再占半屏。
- [ ] **搜索收成图标点开**：移动端默认只显示一个放大镜图标按钮，不常驻整行搜索框；点击后再展开轻量搜索栏或浮层，支持一键清空与关闭。
- [ ] **导航与页签合并**：顶栏主导航与内容分类页签合二为一（或紧贴单行横向可滚动），严禁出现「顶栏 Tab + 二级筛选条 + 三级按钮组」的多层叠罗汉。
- [ ] **不重复显示同一信息**：同一关键信息在同屏/全局只出现一次（例如：**考试时间**只在顶部状态或专属日程位出现一次，不得在标题、公告条、每张卡片副标题中反复重复）。
- [ ] **阅读舒适参数**：正文默认字号 `15px–16px`、行高 `1.6`、阅读容器最大宽度 `740px`（桌面端居中，移动端左右留白 `14px–16px`）。
- [ ] **打开直接看到正文**：首屏加载完成后，用户视线无需滚动即可直接阅读第一条核心正文内容；统计概览、说明文档、工具区不得挡在正文之前。
- [ ] **次要操作收起，不按钮铺满**：导出、重置进度、全部展开/折叠、过滤详情、复制提示词等低频操作，统一收进「更多」折叠菜单或底部弱入口，严禁在卡片或顶部铺满五颜六色的操作按钮。
- [ ] **禁止横向溢出（硬性红线）**：在 `375px` / `390px` 移动端视口及 iOS Safari 沙箱 `<iframe>` 中，页面整体**严禁出现可左右拖动、右侧大片空白或整页底部横向滚动条**（始终满足 `scrollWidth <= innerWidth`）：
  - **全局根约束**：全局设置 `*, *::before, *::after { box-sizing: border-box; }`，`html, body` 设置 `overflow-x: hidden; max-width: 100%; width: 100%;`，所有布局容器设置 `max-width: 100%` 且 flex/grid 子项加 `min-width: 0`。
  - **长文本 / 代码 / 公式防撑爆**：正文与行内代码启用 `overflow-wrap: anywhere;`；`<pre>` 代码块设置 `overflow-x: auto; max-width: 100%;`，横滚只发生在代码块内部；KaTeX 块级公式 `.katex-display`（及超宽公式容器）设置 `overflow-x: auto; max-width: 100%;`。
  - **表格外层包裹横滚**：所有 Markdown / HTML 表格必须由外层滚动容器包裹（`overflow-x: auto; max-width: 100%;`），表格本身不撑破页面宽度。
  - **横向导航与下拉约束**：科目横向条、页签行、定位下拉等控件宽度严格约束在视口内（`width: 100%; max-width: 100%`），横向滚动仅发生在导航条内部，不使用超出视口的负外边距；下拉框移动端使用百分比限宽 + `min-width: 0`。
  - **消除移动端固定宽与媒体溢出**：移动端移除一切可能超过视口的固定 `width` / `min-width`（如搜索框、侧边栏残留、定宽下拉框等，统一改为百分比或 `max-width: 100%`）；所有 `img`、`svg` 设置 `max-width: 100%`。

---

## 3. 设计风格与视觉 Token

> **核心气质**：**极简暖纸编辑部风（Warm Editorial Paper）**——克制、安静、高可读性，像一本排版考究的纸质手账与杂志，而不是后台管理系统或赛博霓虹面板。

### 3.1 必须使用的色彩 Token

```css
:root {
  --bg-page: #faf9f5;       /* 暖奶油页面底色 */
  --bg-card: #f5f4ed;       /* 卡片 / 次级区块底色 */
  --text-main: #141413;     /* 主文字 */
  --text-secondary: #5e5d59;/* 次级文字 / 副标题 / 元信息 */
  --text-muted: #87867f;    /* 弱提示 / 占位符（可选辅助色） */
  --border-line: #dedcd1;   /* 1px 分割细线 */
  --accent: #cc785c;        /* 珊瑚强调色（当前态、重点标记、主操作点缀） */
}
```

### 3.2 字体、导航与禁用样式
- [ ] **衬线标题**：页面主标题、章节/板块标题使用衬线字体族（`font-family: "Noto Serif SC", "Songti SC", "STSong", Georgia, serif;`），正文使用系统无衬线字体保证清晰度；**不依赖必须阻塞加载的在线字体**。
- [ ] **安静的文字列表导航**：导航与题型/分类入口采用干净的文字列表或轻量下划线指示（选中态用字重 + `--accent` 珊瑚色文字或 `2px` 细底线），避免沉重的胶囊色块堆砌。
- [ ] **严禁炫酷视觉污染**：
  - 禁止使用 `linear-gradient` / `radial-gradient` 装饰性渐变；
  - 禁止霓虹色、高饱和纯色大背景块；
  - 禁止大面积扩散投影（heavy `box-shadow`）；层级区分统一依靠**留白、底色微差（`#faf9f5` vs `#f5f4ed`）与 `1px solid #dedcd1` 细线**。
- [ ] **全中文交互**：除专有名词、代码或英文原题外，所有按钮、状态、提示与空状态文案统一使用简体中文。

---

## 4. 结构、桥接与沙箱规范

### 4.1 内嵌 Manifest 规范（`mini-muse-space-v1`）
在 `<head>` 末尾嵌入严格合法的 JSON 元数据块（**无注释、无尾逗号、无未转义换行**，且不得包含裸 `</script` 字符串）：

```html
<script type="application/json" id="muse-space-manifest">
{
  "schema_version": "mini-muse-space-v1",
  "name": "简短中文空间名（2-14字，上限40字）",
  "slug": "ascii-kebab-case-slug",
  "icon": "BookOpen",
  "description": "一句话说明空间核心职责（≤200字）",
  "key_facts": ["关键约束或核心结论（建议≤10条，单条≤240字）"],
  "checklist": ["初始待办1", "初始待办2"],
  "app_state": {},
  "memory_md": "# 空间名\n\n背景与使用约定",
  "artifacts": [
    {
      "title": "配套参考文档标题（≤120字）",
      "summary": "一句话摘要（≤200字）",
      "content": "# 文档正文\n\n完整 Markdown 内容"
    }
  ],
  "reminders": [
    {
      "title": "提醒标题（≤120字）",
      "detail": "提醒详情（≤500字）",
      "trigger_at": "2026-12-28T20:00:00+08:00",
      "kind": "once"
    }
  ]
}
</script>
```

**字段硬性校验规则**（对齐后端 `space_package.py`）：
| 字段 | 必填 | 约束 |
| :--- | :---: | :--- |
| `schema_version` | 是 | 固定为 `"mini-muse-space-v1"` |
| `name` | 是 | 2–40 字中文/中英名（建议 2–14 字） |
| `slug` | 是 | ASCII `kebab-case`（仅小写字母、数字、短横线） |
| `icon` | 是 | 仅限 8 选 1：`Sparkles` \| `BookOpen` \| `FlaskConical` \| `Target` \| `Briefcase` \| `Calendar` \| `Heart` \| `Code2` |
| `description` | 是 | 一句话职责说明，≤ 200 字 |
| `key_facts` | 建议 | 字符串数组，建议 ≤ 10 条（后端截断上限 20 条） |
| `checklist` | 建议 | 字符串数组或 `{id, text, done}` 数组（上限 50 条） |
| `app_state` | 可选 | 初始持久化状态 JSON 对象 |
| `memory_md` | 建议 | Markdown 格式空间长期记忆 |
| `artifacts` | 可选 | `{title, summary, content}` 数组（上限 20 份） |
| `reminders` | 可选 | `trigger_at` 必须为东八区 `+08:00` ISO 8601，`kind` 为 `once` 或 `cron`（`cron` 需配 `cron_expr`） |

### 4.2 双环境运行兼容（BangBoom 沙箱 + 本地双击预览）
- [ ] **上下文读取判空**：必须写作 `const SDATA = window.__MUSE_SPACE_DATA__ || {};`，读取 `SDATA.app_state`、`SDATA.checklist`、`SDATA.artifacts` 等属性时均做空对象/空数组兜底。
- [ ] **状态恢复优先级**：优先从 `SDATA.app_state` 恢复（当且仅当其为非空对象时）；否则回退读取 `localStorage`（必须在 `try/catch` 内），再回退默认值。
- [ ] **桥接 API 判空调用**：调用 `window.MuseSpace` 任意方法前必须同时判断对象与函数存在：
  - `window.MuseSpace?.saveAppState(snapshot)`（静默保存状态至 `board.app_state`，不会刷新 iframe）
  - `window.MuseSpace?.toggleChecklist(id)` / `addChecklist(text)`
  - `window.MuseSpace?.openArtifact(id)`
  - `window.MuseSpace?.sendPromptToSpace(prompt)`（离线/无桥接时降级为复制到剪贴板并给出页内提示）
- [ ] **`localStorage` / `sessionStorage` 强制 `try/catch`**：在 `<iframe sandbox="allow-scripts">`（无 `allow-same-origin`）环境下，直接访问 `localStorage` 会立即抛出 `SecurityError` 导致整页脚本崩溃！**每一处存储读写都必须包裹在独立的 `try { ... } catch (e) {}` 中**。

```js
const SDATA = window.__MUSE_SPACE_DATA__ || {};
const STORAGE_KEY = 'muse_space_state_v1';

function loadState(defaultState) {
  if (SDATA.app_state && typeof SDATA.app_state === 'object' && Object.keys(SDATA.app_state).length > 0) {
    return Object.assign({}, defaultState, SDATA.app_state);
  }
  try {
    const raw = window.localStorage.getItem(STORAGE_KEY);
    if (raw) return Object.assign({}, defaultState, JSON.parse(raw));
  } catch (_err) {}
  return Object.assign({}, defaultState);
}

function persistState(nextState) {
  if (window.MuseSpace && typeof window.MuseSpace.saveAppState === 'function') {
    window.MuseSpace.saveAppState(nextState);
  }
  try {
    window.localStorage.setItem(STORAGE_KEY, JSON.stringify(nextState));
  } catch (_err) {}
}
```

### 4.3 `<iframe sandbox="allow-scripts">` 沙箱红线
- [ ] **严禁调用 `alert()` / `confirm()` / `prompt()`**：沙箱无 `allow-modals` 权限，浏览器会直接拦截，且后端 `space_app_verifier.py` 会直接判定校验失败并拒绝落盘。请改用**页内轻提示（Toast）**或**二次点击确认**（如「重置」→「再次点击确认重置」）。
- [ ] **严禁依赖 `allow-same-origin` / `allow-top-navigation` / `allow-popups`**：不得通过 `window.top` 操作宿主页面，不依赖 Cookie 或同源请求。
- [ ] **HTML 必须完整闭合，初始化脚本不得阻塞**：包含完整 `<!DOCTYPE html>` 与 `</html>`；启动期同步脚本执行时间须远低于 **1.5 秒**（`space_app_verifier.py` Node VM 试运行超时阈值为 `1500ms`），杜绝死循环与重计算阻塞主线程。

---

## 5. 内容组织与数据完整性规范

### 5.1 复习 / 刷题 / 知识类微应用结构规范
- [ ] **原题 → 解析 → 总结三段独立板块**：每道题或核心知识点必须清晰拆分为三个视觉独立的区块：
  1. **原题**（默认直接可见，保持题干、条件、选项完整）；
  2. **解析**（支持按需展开/收起自测，或清晰分隔呈现推导步骤与答案）；
  3. **总结**（独立板块提炼核心公式、易错点、同类题通法与避坑提示）。
- [ ] **按题型分组定位**：必须提供按题型/章节（如选择、填空、简答、计算、证明等）分组的安静导航入口与题号定位能力，支持点击即切至对应题型或平滑定位到指定题目，且结合第 1 节「仅渲染当前视图 + 缓存」原则执行。

### 5.2 数据完整性验证（杜绝省略与幻觉截断）
- [ ] **严禁任何形式的数据省略**：禁止在内置数据数组中出现 `// 其余题目同理省略`、`...` 等占位注释；用户提供的原始题库、清单、日程或资料必须完整落盘。
- [ ] **关键词命中检查**：交付前必须针对源资料提取核心关键词清单（例如：所有章节名、关键概念/定理/公式名、重点题号、日期节点、人名或专有术语），对生成的 `app.html` 执行一次**全文关键词命中检查**，确保核心实体 100% 命中、无遗漏、无乱码。

### 5.3 空状态说明
- [ ] **所有动态列表与筛选结果必须有空状态**：当搜索无匹配结果、筛选条件无数据、错题本/收藏夹/待办为空时，不得呈现空白区域，必须渲染温和清晰的简体中文空状态说明，并提供一键恢复操作（例如「未找到匹配条目」+「清空搜索词 / 查看全部」按钮）。

---

## 6. 交付前检查清单（必检项）

每次生成或修改 `app.html` 完毕后，**交付给用户或导入 BangBoom 前**必须逐项核对，全部勾选通过方可交付：

### A. 首屏性能与兜底
- [ ] **断网/无 CDN 首屏可见**：禁用外部网络或未加载任何 CDN 时，打开页面立即可见完整静态骨架、标题状态与首屏正文，无白屏、无报错。
- [ ] **内联样式优先**：核心 `<style>` 位于 `<head>` 中所有外部资源标签之前；无任何同步阻塞外部 CSS。
- [ ] **CDN 降级策略**：如使用了外部 CDN，已实现多源竞速 + 3 秒超时静默降级，且正文渲染不等待 CDN。
- [ ] **懒渲染与缓存**：多视图/多题型页面仅渲染当前激活视图，切换时再渲染并缓存结果。
- [ ] **图标尺寸兜底**：全文检索 `<svg` 与 `<img`，确认**每一个**均带有 HTML 原生 `width` 和 `height` 属性。

### B. 移动端排版与设计风
- [ ] **移动端头部占比 ≤ 20%**：在 `375×667` / `390×844` 视口下，头部总高度不超过屏幕 20%，打开第一屏直接看到正文。
- [ ] **信息克制不重复**：标题与状态合并单行；搜索收成图标点开；导航与页签合并；同一关键信息（如考试时间）不重复出现；次要操作已收起。
- [ ] **暖纸编辑部风合规**：底色 `#faf9f5`、卡片 `#f5f4ed`、主字 `#141413`、次字 `#5e5d59`、细线 `#dedcd1`、强调 `#cc785c`；衬线标题；正文 `15–16px` / 行距 `1.6` / 限宽 `740px`；无渐变、无霓虹、无大投影。
- [ ] **禁止横向溢出（零左右拖动）**：在 `375×667` / `390×844` 移动端视口（含 iOS Safari 沙箱 `<iframe>`）下整页无横向滚动条、不可左右拖动；`html, body` 已设 `overflow-x: hidden; max-width: 100%` 且全局 `box-sizing: border-box`；长词/URL/行内代码已设 `overflow-wrap: anywhere`；`<pre>` 代码块、KaTeX 公式容器、表格外层容器与横向导航条的横滚均严格限制在自身内部；移动端无超视口固定 `width` / `min-width`；所有 `img` / `svg` 均设 `max-width: 100%`。

### C. 结构、沙箱与体积
- [ ] **Manifest 合法**：`<script type="application/json" id="muse-space-manifest">` 可被 `JSON.parse` 严格解析，`schema_version === "mini-muse-space-v1"`，`icon` 属于 8 个允许枚举值之一。
- [ ] **文件大小达标**：单文件 UTF-8 体积严格 `< 1MB`（`< 1,000,000` 字节），建议 `< 800KB`。
- [ ] **无禁用弹窗**：全文无裸调用 `alert(` / `confirm(` / `prompt(`。
- [ ] **沙箱存储安全**：所有 `localStorage` / `sessionStorage` 访问均在 `try/catch` 中；`SDATA` 与 `window.MuseSpace.*` 全部判空兼容；能通过 `space_app_verifier.py` 沙箱校验无报错。

### D. 内容与交互可用性
- [ ] **内容结构完整**：复习/刷题类已按「原题 → 解析 → 总结」独立分块，且支持按题型分组定位。
- [ ] **关键词命中检查通过**：源材料中的核心知识点、题型、时间节点全部完整命中，无截断或省略注释。
- [ ] **搜索、定位与空状态可用**：搜索框展开/收起/实时过滤正常；分组与题号定位准确；无匹配结果时显示空状态说明与一键复位入口。

---

## 7. 规范引用方式与后续接入约定

### 7.1 生成空间的 Prompt 模板强制引用方式
所有用于生成 BangBoom 空间微应用的系统提示词、Agent 流程、Skill 或外部 AI 提示词模板，**必须在开头显式要求 AI 先读取本规范**：

```markdown
在编写任何空间微应用 HTML 之前，请先完整阅读并严格遵循《BangBoom 空间微应用开发规范》：
`docs/mini-muse/space-dev-spec.md`

重点执行：
1. 首屏性能（内联 style 置顶、外部 CSS 异步、CDN 多源竞速 3 秒降级、先出正文再升级、懒渲染缓存、静态骨架、SVG/图片 width/height 兜底、单文件 <1MB）；
2. 移动端排版（头部 ≤20% 屏高、标题状态同行、搜索收图标、导航页签合并、信息不重复、正文 15-16px/行距 1.6/限宽 740px、首屏直达正文、次要操作收起、禁止横向溢出）；
3. 暖纸编辑部风（#faf9f5 / #f5f4ed / #141413 / #5e5d59 / #dedcd1 / #cc785c，衬线标题，无渐变霓虹大投影）；
4. mini-muse-space-v1 manifest、SDATA/MuseSpace 判空、localStorage try/catch、禁 alert/confirm/prompt；
5. 内容完整（复习类原题→解析→总结与题型定位、关键词命中自检、空状态说明）并过完第 6 节交付检查清单。
```

### 7.2 `space_package.py` 模板同步计划（仅文档说明，不改代码）
> **范围说明**：本次任务**仅落地本规范文档，不修改任何后端/前端代码**；相关代码改造另行立项执行。

后续在更新 `backend/app/services/space_package.py` 中的 `build_external_ai_prompt_template()` 时，建议在现有 4 段提示词基础上补充以下要点（同时同步更新 [space-package-spec.md](space-package-spec.md) 第三节的对外复制模板）：
1. **首屏性能与降级约束**：补充「内联 `<style>` 置顶」「禁止阻塞外部 CSS」「CDN 多源竞速 + 3 秒超时降级」「所有 `<svg>`/`<img>` 必带 `width`/`height`」「静态骨架 + 懒渲染缓存」「总大小 < 1MB」；
2. **移动端排版约束**：补充「头部总高 ≤ 20%」「标题+状态同行」「搜索收为图标」「导航页签合并」「不重复展示关键信息」「正文 15–16px / 行距 1.6 / 限宽 740px / 首屏直达正文」；
3. **视觉细节补充**：在已有暖纸配色中补充强调色 `#cc785c`、衬线标题与安静文字列表导航要求；
4. **内容与自检要求**：补充「复习类按原题→解析→总结分块并按题型定位」「严禁省略数据，须做关键词完整性核验」「空状态说明」及精简版交付自检项。
