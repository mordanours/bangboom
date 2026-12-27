# Personal Mini-Muse 空间生成规范 & 外部免费 AI 提示词模板（`mini-muse-space-v1`）

> **设计目标**：让不懂 API、不想为 API 充值的普通用户，可以直接把本模板丢给**豆包电脑版 / DeepSeek 网页版 / Kimi / 腾讯元宝 / ChatGPT / Claude** 等任意免费聊天 AI，生成标准单文件 HTML（内置空间元数据）或 JSON 空间包，再一键导入到 Mini-Muse 账号中立即运行。

---

## 一、当前 Mini-Muse 空间的真实底层格式

每个空间（Space）在后端由 **SQLite 结构化记录 + 本地目录文件** 两部分组成：

### 1. 空间元数据（SQLite `spaces` 表）
| 字段 | 类型 | 说明 |
| :--- | :--- | :--- |
| `name` | `string` | 空间名称（2–40 字，例如 `期末复习考题库`） |
| `slug` | `string` | 英文短标识（ASCII `kebab-case`，如 `final-exam-review-bank`，导入时自动去重） |
| `icon` | `string` | Lucide 图标名：`Sparkles \| BookOpen \| FlaskConical \| Target \| Briefcase \| Calendar \| Heart \| Code2` |
| `description` | `string` | 一句话职责简介（≤ 200 字，会注入主对话索引） |
| `board.checklist` | `Array<{id, text, done}>` | 空间推进待办清单 |
| `board.key_facts` | `Array<string>` | 已确认的关键约束 / 核心结论（≤ 10 条） |
| `board.app_state` | `Record<string, any>` | 微应用持久化状态对象（打卡、筛选、日期修改等） |

### 2. 空间目录文件（`data/files/spaces/<slug>/`）
- `memory.md`：Markdown 格式空间长期记忆（需求背景、核心约定、已知进展）
- `app.html`：单文件独立交互式微应用（UTF-8，体积 ≤ 1 MB，运行在 `<iframe sandbox="allow-scripts">` 隔离沙箱中）
- `artifacts/*.md`：本空间关联的 Markdown 文档（`title`, `summary`, `content`）
- 关联定时提醒（SQLite `reminders` 表）：`title`, `detail`, `trigger_at`（东八区 `+08:00` ISO 8601）, `kind`（`once \| cron`）, `cron_expr`

### 3. 微应用 `app.html` 桥接契约（前端 `SpaceMicroApp.tsx` 自动注入）
Mini-Muse 加载 `app.html` 时会自动在 `<head>` 注入以下全局对象：

- **只读上下文 `window.__MUSE_SPACE_DATA__`**：
  ```json
  {
    "space": { "id": "spc_xxx", "slug": "demo", "name": "空间名", "description": "简介", "updated_at": "..." },
    "checklist": [{ "id": "chk_1", "text": "待办事项", "done": false }],
    "key_facts": ["关键结论 1"],
    "app_state": {},
    "artifacts": [{ "id": "art_1", "title": "文档名", "summary": "摘要", "mime_type": "text/markdown" }],
    "reminders": [{ "id": "rem_1", "title": "提醒标题", "detail": "", "trigger_at": "2026-12-28T20:00:00+08:00", "kind": "once", "status": "pending" }]
  }
  ```
- **双向联动 API `window.MuseSpace`**（外部双击独立打开时需判空降级，不可报错）：
  - `window.MuseSpace.getData()`：获取最新空间数据
  - `window.MuseSpace.toggleChecklist(id)`：切换某条待办完成状态
  - `window.MuseSpace.addChecklist(text)`：追加待办
  - `window.MuseSpace.openArtifact(id)`：在主界面抽屉打开空间文档
  - `window.MuseSpace.sendPromptToSpace(prompt)`：向空间助手发送指令（无 API 场景可降级为复制到剪贴板）
  - `window.MuseSpace.saveAppState(stateObj)` 或 `saveAppState(key, value)`：静默保存前端交互状态到 `board.app_state`（不会触发 iframe 刷新）

---

## 二、对外零 API 交换包规范（推荐单文件 HTML 载体）

> **为什么首选「单文件 `.html` + 内嵌 `<script id="muse-space-manifest">`」而不是把 HTML 塞进 JSON 字符串？**
> 1. 豆包电脑版 / DeepSeek 网页版 / Kimi 生成单个完整 HTML 时几乎不会出现转义语法错误，用户还能一键下载或双击预览；
> 2. 导入 Mini-Muse 时，后端只需用标准解析器提取 `<script type="application/json" id="muse-space-manifest">` 里的元数据，并把整份 HTML 存为 `app.html`，一次落地完整空间！

### 标准内嵌元数据块（放在 `app.html` 的 `<head>` 或 `<body>` 内）

```html
<script type="application/json" id="muse-space-manifest">
{
  "schema_version": "mini-muse-space-v1",
  "name": "每日菜单管理",
  "slug": "daily-menu-planner",
  "icon": "Calendar",
  "description": "一周三餐搭配、买菜清单与营养预算管理工作台。",
  "key_facts": [
    "默认面向 1-2 人日常快手菜，每餐准备时间控制在 30 分钟内",
    "周日统一生成下周采购清单"
  ],
  "checklist": [
    "确认忌口食材与本周预算上限",
    "敲定周一至周五晚餐主菜",
    "整理周末采购清单"
  ],
  "memory_md": "# 每日菜单管理\n\n## 目标\n- 规划每周早中晚餐，减少每天想吃什么的决策疲劳。\n",
  "artifacts": [
    {
      "title": "常备调味与食材清单",
      "summary": "厨房常备基础原料与一周采购模板",
      "content": "# 常备清单\n\n- 主食：大米、全麦面包、挂面\n- 蛋白：鸡蛋、鸡胸肉、豆腐\n"
    }
  ],
  "reminders": [
    {
      "title": "确认下周菜单并生成买菜清单",
      "detail": "打开「每日菜单管理」空间勾选下周菜谱",
      "trigger_at": "2026-12-28T20:00:00+08:00",
      "kind": "once"
    }
  ]
}
</script>
```

*（同时兼容纯 JSON 空间包 `.muse-space.json`：字段与上方相同，额外包含 `"app_html": "<!DOCTYPE html>..."`。）*

---

## 三、给用户直接复制使用的「外部 AI 生成提示词模板」

把下面整段提示词发给**豆包 / DeepSeek 网页版 / Kimi / 元宝 / ChatGPT / Claude**，只需把最后一行的 `【我的需求】` 替换成自己的想法，然后把 AI 输出的代码保存为 `.html` 文件（例如 `my-space.html`）即可：

```text
请你为我设计并生成一个可直接导入「Personal Mini-Muse」的专属交互空间。
请严格输出 **一个完整的、自包含的单文件 HTML（不要拆成多个文件，不要省略代码，不要依赖需要编译的 React/Vue 脚手架）**，并遵守以下规范：

### 1. 必须内嵌空间元数据块
在 `<head>` 末尾加入如下 `<script type="application/json" id="muse-space-manifest">` 标签（必须是合法严格 JSON，不能含注释或尾逗号）：
{
  "schema_version": "mini-muse-space-v1",
  "name": "简短中文空间名（2-14字）",
  "slug": "ascii-kebab-case-slug",
  "icon": "Sparkles | BookOpen | FlaskConical | Target | Briefcase | Calendar | Heart | Code2 选其一",
  "description": "一句话说明空间用途",
  "key_facts": ["核心约束或预设规则1", "核心约束或预设规则2"],
  "checklist": ["初始待办1", "初始待办2", "初始待办3"],
  "memory_md": "# 空间名\n\n用 Markdown 简要写明背景与使用约定",
  "artifacts": [
    { "title": "可选配套参考文档标题", "summary": "一句话摘要", "content": "完整 Markdown 正文" }
  ],
  "reminders": []
}

### 2. 视觉与排版规范（极简暖纸编辑部风）
- 配色固定：页面底色 `#faf9f5`、卡片背景 `#f5f4ed`、主文字 `#141413`、次级文字 `#5e5d59`、弱提示 `#87867f`、分割细线 `#dedcd1`。
- 禁止炫酷渐变、霓虹色、大投影；依靠留白、1px 细线与清晰层级排版；支持手机端与桌面端自适应。
- 所有交互与文本使用简体中文。

### 3. 数据联动与状态持久化规范
- 页面运行在 `<iframe sandbox="allow-scripts">` 中，且需要同时支持在电脑浏览器直接双击预览：
  - 读取上下文时兼容：`const SDATA = window.__MUSE_SPACE_DATA__ || {};`
  - 优先从 `SDATA.app_state` 恢复状态（若为空对象 `{}` 则跳过并回退 `try { localStorage } catch(e) {}`）。
  - 保存状态时做判空调用：
    `if (window.MuseSpace && typeof window.MuseSpace.saveAppState === 'function') { window.MuseSpace.saveAppState(stateSnapshot); }`
    同时 `try { localStorage.setItem(KEY, JSON.stringify(stateSnapshot)); } catch(e) {}`。
  - 如页面提供待办勾选/添加或文档打开按钮，分别判空调用 `window.MuseSpace.toggleChecklist(id)`、`window.MuseSpace.addChecklist(text)`、`window.MuseSpace.openArtifact(id)`。
- 禁止使用 `alert()` / `confirm()` / `prompt()`（请用页内轻提示或二次点击确认）。

### 4. 我的需求
【在这里写下你想要的空间主题、核心功能、固定栏目和预置示例数据】
```
