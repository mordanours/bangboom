# BangBoom 界面设计规则

视觉底座沿用根目录 `DESIGN.md`（Anthropic 编辑部风：暖纸色、燕麦表面、墨黑文字、发丝线、无阴影）。
交互细节参考公开设计文档：Linear（安静的外壳、悬停才出现的次要操作）、Vercel Geist（统一焦点环、等宽数字）、Apple HIG（动效用来解释变化、移动端 44pt 触控）、Material 3（状态层、空状态）、GitHub Primer（信息分层、批量操作就近放置）。

## 1. 删减（文字预算）

| 规则 | 做法 |
|---|---|
| 不留装饰性英文 | 删除 `ASIA/SHANGHAI`、`24H ONLINE`、`SECTIONS`、`PRIMARY THREAD`、`WARM IVORY · ZERO CHROME` 这类标签。等宽字体只用于数字、时间、ID、代码（`.num`）。 |
| 一个概念一个名字 | 只用中文，不要“CLOUD CONNECTORS · 云端连接器”这种双语标题。 |
| 说明文字 ≤ 1 行 | 标题下的说明只在“改变用户决策”时保留，最多 24 字。其余改成输入框 placeholder、`title` 提示，或折叠到 `<details>` 的“详细说明”。 |
| 技术实现细节不上屏 | Fernet / SQLite / Docker / FRP / JSONL 等实现说明默认折叠，只留“如何操作”。 |
| 空状态只有标题 + 可选一个动作 | 用 `.empty`。不写“这里会按时间线出现……”这类解释。 |
| 不重复列表头 | 页面标题已说明的内容，列表头不再重复（例如“云盘”页内不再写“15 ARTIFACTS”）。 |
| 元信息合并成一行 | `空间名 · 12 KB · 昨天`，用 `·` 分隔，最多 3 项，次要信息 `text-subtle`。 |

## 2. 归纳（功能只在一个地方出现）

- 全局入口：左侧栏顶层只有 主对话 / 空间列表 / 底部工具区（活动、云盘、设置）。
- “派生空间”只保留一个入口：空间列表头部的 `+`。其余位置不再放同义按钮。
- “空间总览”并入空间列表：列表头点击“全部”进入。
- 活动 / 云盘 / 设置 / 空间总览页占满中间区域（右侧栏隐藏），避免与中间内容重复。
- 设置按主题分组，用左侧二级导航切换，不再是 9 个长卡片纵向堆叠：
  模型与预算 · 联网与通知 · 连接器 · 记忆 · 安全 · 数据 · 成员（仅管理员）。
- 每个视图只有一个主按钮（`btn-primary`），其余用 `btn-secondary / btn-small / btn-ghost`。

## 3. 细节

- **颜色**：只用 `index.css` 的令牌（`bg-canvas / bg-oat / text-muted / border-line` …）。不写 `#hex`。语义色（`ok / warn / danger`）仅用于 6px 状态点和极小的状态文字，绝不用于大面积填充或按钮。
- **状态**：`<span class="dot is-ok|is-warn|is-danger|is-live"/>` + 简短中文词（运行中 / 已暂停 / 失败）。不再用 `SUCCEEDED / PAUSED / EXHAUSTED` 这类大写英文徽标。
- **计数**：用 `.section-head`（`名称 + 数量 + 右侧一个安静动作`），数量不补零（`3` 而不是 `03`）。
- **列表**：用 `.list-row`，发丝线分隔，不套盒子。次要操作（删除、编辑）放在带 `data-reveal` 的容器里，悬停或聚焦时出现，触屏常显。
- **时间 / 体积 / token**：统一使用 `src/lib/format.ts`（`formatWhen` 今天 14:30、`formatAgo` 3 分钟前、`formatBytes`、`formatTokens` 2.6 万、`formatDuration`）。不要再写 `.slice(5,16).replace("T"," ")`。
- **按钮**：36px 主/次按钮，28px 小按钮；纯图标按钮用 `.btn-icon` 并带 `aria-label` 与 `title`；破坏性操作用 `.btn-danger`，且需二次确认（点击后按钮文案变“确认删除？”，3 秒后复原）。
- **表单**：`.field` + `.field-label`；开关用 `.switch`；错误态 `aria-invalid="true"`；提示写在 placeholder 或字段下方一行 `.hint`。
- **弹窗**：`.modal-backdrop > .modal`，标题 + 内容 + 右下角“取消（ghost）/ 确认（primary）”，Esc 关闭，点击遮罩关闭。
- **动效**：进入用 `.anim-rise` / `.anim-fade`（≤ 220ms），按钮按压 `scale(.97)`，加载用 `.skeleton` 而不是文字“加载中…”。尊重 `prefers-reduced-motion`（已在全局处理）。
- **焦点**：全局 `:focus-visible` 2px 墨黑环，不要写 `outline-none` 而不给替代。
- **文本层级**：`text-ink` 标题/正文 → `text-muted` 次要 → `text-subtle` 元信息 → `text-faint` 禁用。字号 12 / 13 / 14 / 16，Chinese 行高 ≥ 1.55。
- **助手回复**：衬线正文（`.prose-anthropic`）无气泡；用户消息为右对齐的燕麦色气泡；发送者名称不显示，时间悬停显示。

## 4. 不可破坏的约束

- 不改后端 API、不改 props 契约（除非同文件内部）、不删功能，只改呈现与组织。
- 所有交互元素保持键盘可达；图标按钮必须有 `aria-label`。
- 每个文件改完必须通过 `node node_modules/typescript/bin/tsc -b`（在 `frontend/` 目录）。
