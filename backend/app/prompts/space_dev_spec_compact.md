# BangBoom 空间微应用开发规范（精简强制版）

> 提炼自 `docs/mini-muse/space-dev-spec.md`（`mini-muse-space-v1`）与 `docs/ui/design-rules.md`，生成/修改单文件 `app.html` 必守。

## 1. 首屏零阻塞与性能
- **内联 `<style>` 置顶**：核心样式内联在 `<head>` 最前，先于任何外部 `<link>`/`<script>`。
- **禁阻塞外部 CSS**：严禁 `<head>` 同步 `<link rel="stylesheet" href="https://...">`（字体/KaTeX/图标库等）；外部样式须 JS 异步注入或 `media="print" onload="this.media='all'"`，失败仍可读。
- **CDN 多源竞速 + 3 秒降级**：第三方增强库配 2–3 镜像源（jsDelivr/cdnjs/BootCDN/unpkg）并发竞速、`3000ms` 硬超时，超时或全败静默降级不报错。
- **正文不等 CDN + 静态骨架**：首屏直出可读正文与静态 HTML 骨架（顶栏/导航/首屏内容），禁空壳 `#app`；CDN 就绪后异步增强当前可见区。
- **懒渲染并缓存**：多栏目/多题型仅渲染当前视图，切换按需渲染并缓存，禁首屏全量挂载。
- **尺寸兜底与体积**：每个 `<svg>`/`<img>` 必写 HTML `width`/`height` 属性；数据全内嵌，UTF-8 体积 `< 1MB`（建议 `< 800KB`）。

## 2. 移动端排版与禁横向溢出
- **竖屏优先**（375×667 / 390×844 基线）：
  - **头部总高 ≤ 20% 屏高**（约 80–120px），禁大 Hero 与多层叠罗汉顶栏；标题+状态合并一行小字（`·` 分隔，≤3 项）；搜索收成放大镜图标点开；导航与页签合并单行。
  - 同一关键信息全页不重复；**首屏直达正文**；次要操作收进折叠菜单/弱入口；正文 15–16px、行高 1.6、限宽 740px（移动端左右留白 14–16px）。
- **禁横向溢出（`scrollWidth <= innerWidth`）**：
  - 全局 `*{box-sizing:border-box}`、`html,body{overflow-x:hidden;max-width:100%;width:100%}`、flex/grid 子项 `min-width:0`。
  - 长词/行内代码 `overflow-wrap:anywhere`；`<pre>`、`.katex-display`、表格外层容器与横滑导航条各自内部 `overflow-x:auto;max-width:100%`；消除移动端超视口固定 `width`/`min-width`；`img`/`svg` 设 `max-width:100%`。

## 3. 设计 Token 与按钮风格（暖纸编辑部风）
- **色彩令牌**（对齐 `design-rules.md`）：暖纸底 `#faf9f5`、燕麦卡 `#f5f4ed`（深燕麦 `#e8e6dc`）、墨黑主字 `#141413`、次字 `#5e5d59`、弱提示 `#87867f`、1px 发丝线 `#dedcd1`、珊瑚强调 `#cc785c`；语义色 `ok #4a7c59` / `warn #a8741a` / `danger #b04a3a` 仅用于 6px 状态点与极小文字。
- **排版克制**：衬线标题（`"Noto Serif SC","Songti SC",Georgia,serif`）、无衬线正文、等宽仅用于数字/时间/ID/代码；安静文字列表或 2px 细底线导航；禁装饰性渐变、霓虹色、大阴影；全简体中文、去装饰性英文；保留 `:focus-visible` 2px 墨黑环。
- **按钮风格（沙箱 iframe 兼容）**：
  - 微应用运行在 `<iframe sandbox="allow-scripts" srcDoc>`（不透明源 `about:srcdoc` 且需离线预览），**不得引用主站 `/oil-texture.jpg`**，改用纯 CSS 近似；每视图仅 1 个主按钮，按压 `scale(.97)`：
  - **主按钮（油画 CSS 近似）**：`height:36px; border-radius:10px; background:#f6e2b3; color:#5c3a10; font-weight:600; border:1px solid #d99a2b; box-shadow:0 3px 0 #d99a2b, inset 0 1px 2px rgba(255,255,255,.6); text-shadow:0 1px 0 rgba(255,255,255,.45)`（hover `filter:brightness(1.04)`，active `box-shadow:0 1px 0 #d99a2b`）。
  - **次按钮（暖奶油）**：高 36px（小按钮 28px/圆角 8px）、`background:#fdf3d8; color:#5c3a10; border:1px solid #e3c078`（hover `#cfa450`）；弱按钮透明底 `#5e5d59`；破坏性操作 `#b04a3a` + 二次点击确认（3 秒复原）。

## 4. Manifest、桥接与沙箱红线
- **Manifest**：`<head>` 末嵌 `<script type="application/json" id="muse-space-manifest">` 严格 JSON（无注释/尾逗号/裸 `</script`）：必填 `schema_version:"mini-muse-space-v1"`、`name`（2–40字）、`slug`（ASCII kebab-case）、`icon`（`Sparkles|BookOpen|FlaskConical|Target|Briefcase|Calendar|Heart|Code2`）、`description`（≤200字）；可选 `key_facts`/`checklist`/`app_state`/`memory_md`/`artifacts`/`reminders`（`+08:00` ISO 8601）。
- **双环境与桥接**：`const SDATA=window.__MUSE_SPACE_DATA__||{};`，状态优先读非空 `SDATA.app_state`，否则 `try{localStorage}catch{}`；保存同步判空 `window.MuseSpace?.saveAppState(state)` 与 `try{localStorage.setItem(...)}catch{}`；`toggleChecklist`/`addChecklist`/`openArtifact`/`sendPromptToSpace` 均判空（离线降级复制提示）。
- **沙箱红线**：严禁 `alert()`/`confirm()`/`prompt()`（改用页内 Toast 或二次确认）；每处 `localStorage`/`sessionStorage` 必包独立 `try/catch`；禁 `window.top`/同源依赖；完整闭合 `<!DOCTYPE html>` 至 `</html>`；启动 JS 远低于 1500ms。

## 5. 内容完整与交付检查清单
- **内容**：复习/刷题类按「原题 → 解析 → 总结」分块并按题型分组定位；禁 `// 其余省略` 截断，核心关键词 100% 命中；空列表提供中文空状态与一键复位。
- **大文档/题库注入**：将云盘大文档/题库/数据接入 `app.html` 时，先在源码预留唯一占位符，再优先调用 `inject_artifact_into_space_app` 服务端直注（Markdown/纯文本进 JS 变量用 `format="json_string"`，JSON 数据用 `format="json_raw"`），严禁用 `patch_space_app` 手写大内容。
- **交付必检**：断网首屏可见 · 内联 style 置顶 · 无阻塞外部 CSS · CDN 3 秒降级 · 懒渲染缓存 · SVG/img 均有 `width`/`height` · 体积 <1MB · 头部 ≤20% · 零横向溢出 · 暖纸 Token 与油画 CSS 近似/暖奶油按钮 · Manifest 合法 · 无 `alert/confirm/prompt` · `localStorage` 全 `try/catch`。
