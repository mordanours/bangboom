# BangBoom 工具接入规范（Tool Spec）

> **文档定位**：本规范为 BangBoom 后端新增或修改 AI 工具（`ToolSpec` + `execute_tool`）的统一接入标准。所有注册在 `backend/app/services/tools.py` 中 `TOOL_SPECS` 的工具都会自动汇总到 `GET /api/tools` 清单接口，展示于前端「设置 → 工具」页，并由 `tool_call_logs` 自动记录近 7 天调用统计与缺失工具排行。

---

## 目录

1. [接入流程总览](#1-接入流程总览)
2. [命名规范](#2-命名规范)
3. [描述写法规范](#3-描述写法规范)
4. [参数 Schema 规范](#4-参数-schema-规范)
5. [权限等级判定（L0 / L1 / L2）](#5-权限等级判定l0--l1--l2)
6. [工具分类约定](#6-工具分类约定)
7. [错误返回格式与统计联动](#7-错误返回格式与统计联动)
8. [落盘与持久化约定](#8-落盘与持久化约定)
9. [标准代码模板与交付检查清单](#9-标准代码模板与交付检查清单)

---

## 1. 接入流程总览

接入一个新工具固定按以下 5 步完成，以 `TOOL_SPECS` 为唯一单一数据源（Single Source of Truth）：

1. **声明元数据与 Schema**：在 `backend/app/services/tools.py` 的 `TOOL_SPECS` 中新增 `ToolSpec`（含 `name`、`category`、`permission_level`、可选 `permission_note`、`description`、`parameters`）。
2. **实现执行分支**：在 `backend/app/services/tools.py` 的 `_execute_tool_impl` 中编写执行逻辑（复杂逻辑抽离到独立 `backend/app/services/<domain>.py`）。
3. **接入审批门禁（如为 L2）**：高危或外部写操作必须通过 `_create_l2_approval(...)` 走 Mini Sentinel 挂起审批，并在审批执行入口 `backend/app/routers/activity.py` 注册放行后的执行分支。
4. **评估后台值守授权**：如允许 24 小时定时任务调用，将其名称加入 `backend/app/services/scheduled_jobs.py` 中的 `JOB_ALLOWED_TOOL_NAMES`（仅限安全边界明确的工具）。
5. **补齐单元测试**：覆盖清单可见性（`GET /api/tools`）、正常调用、参数校验失败、权限拦截（若 L2）以及多租户隔离。

---

## 2. 命名规范

| 规则 | 要求 | 正例 | 反例 |
| :--- | :--- | :--- | :--- |
| 字符集 | 仅小写 ASCII 字母、数字、下划线（`snake_case`），匹配 `^[a-z][a-z0-9_]{2,47}$` | `read_artifact`, `pc_browser_snapshot` | `ReadArtifact`, `read-artifact`, `读取文档` |
| 语义结构 | 优先 `<动词>_<资源>`；同域强相关工具使用 `<域前缀>_<动作>` | `save_artifact`, `create_reminder`, `pc_browser_act`, `progress_update_step` | `do_thing`, `helper1`, `tool_a` |
| 动词一致 | 只读用 `read_` / `list_` / `get_` / `search` / `status` / `snapshot`；创建用 `create_` / `save_`；局部修改用 `patch_` / `update_` / `toggle_`；删除用 `delete_`；执行用 `run_` | `list_scheduled_jobs`, `patch_space_app` | `fetch_or_create_doc`, `manage_all` |
| 唯一性 | 必须全局唯一，不得与 `TOOL_SPECS` 现有名称冲突；严禁在未迁移旧数据前随意改名 | — | 复用旧名改语义 |
| 缺失工具参考 | 新增能力前可先查看「设置 → 工具 → 缺失工具排行」，若模型高频自发猜测某合理名称且符合本规范，可优先采用该命名以提升首次命中率 | — | 强行起晦涩缩写 |

---

## 3. 描述写法规范

`ToolSpec.description` 同时服务于**大模型工具选择**与**用户在设置页查阅**，应遵循以下写法：

1. **首部权限标签**：以 `【L0】`、`【L1】` 或 `【L2 高危拦截】` 开头（混合读写工具写 `【L0 读 / L2 写拦截】` 或 `【L1 常规 / L2 敏感拦截】`）。清单服务 `tool_registry.clean_tool_description` 会自动剥离首部标签供前端展示，并自动提取第一句作为列表摘要。
2. **第一句定调（≤ 60 字）**：用简洁简体中文写清「做什么 + 产出/效果是什么」，以中文句号 `。` 结束，保证列表页一行可读。
3. **补充适用时机与前置条件**：说明何时该优先调用、与相近工具的区分（例如 `patch_space_app` 与 `save_space_app` 的分工）。
4. **明确安全边界与失败约束**：写清 SSRF 拦截、只读/审批要求、不可传明文密码、严禁重复提交审批等硬约束。
5. **控制 Token 预算**：普通工具描述控制在 **40–160 字**；核心复杂工具（如沙箱、浏览器快照）尽量控制在 **500 字以内**，避免拉爆小模型上下文窗口。

```python
ToolSpec(
    name="read_artifact",
    category="文件",
    permission_level="L0",
    description="【L0】读取云盘中已有文档（artifact_id）的内容，用于基于既有资料继续分析。",
    parameters={...},
)
```

---

## 4. 参数 Schema 规范

`ToolSpec.parameters` 必须是符合 OpenAI / Anthropic 兼容子集的 JSON Schema 对象：

- **顶层固定**：`"type": "object"`，显式给出 `"properties": {...}`；有必填参数时给出 `"required": [...]`。无参工具写 `{"type": "object", "properties": {}}`。
- **中文参数说明**：每个字段都必须提供清晰、简洁的中文 `"description"`，标明格式样例与取值范围（如 `ISO 8601 东八区触发时间，例如 2026-12-27T20:00:00+08:00`、`最大返回字符数（500-20000，默认 8000）`）。
- **显式约束**：
  - 有限集合必须声明 `"enum": [...]`；
  - 有默认值的可选字段声明 `"default"`，且执行函数内必须再次做类型转换与上下界钳制（不可轻信模型传参）；
  - 数组类型声明 `"items"` 结构；
  - 避免深度超过 2 层的嵌套对象，尽量保持扁平。
- **空间上下文参数 `space_id` 约定**：
  - 空间相关工具的 `space_id` 应设为可选，说明「在专属空间内可留空，默认使用当前空间」；
  - 服务端读取时统一执行 `(str(args.get("space_id") or "").strip() or ctx.current_space_id or None)`，并将 `"main"` 归一化为 `None`；
  - 写入前必须校验目标 `space_id` 属于当前 `user_id`，防止跨租户越权。
- **密钥零入参红线**：
  - 严禁定义 `password` / `api_key` / `token` / `secret` 等明文凭据入参；
  - 外部系统鉴权一律通过凭据保险箱（`credential_id`）或已配置连接器（`connector_id`）间接引用；
  - 透传字典参数（如 `connector_call.params`）必须经过 `_strip_secret_params` 过滤，日志与返回体必须经过 `scrub_sensitive_data` / `scrub_sensitive_text` 脱敏。

---

## 5. 权限等级判定（L0 / L1 / L2）

| 等级 | 名称 | 判定标准 | 执行方式 | 典型示例 |
| :--- | :--- | :--- | :--- | :--- |
| **L0** | 只读查询 | 无状态变更、无外部副作用、不修改本地/云盘/数据库内容，且返回结果已脱敏 | 自动放行，立即执行 | `web_search`, `web_fetch`, `read_artifact`, `memory_search`, `connector_list`, `list_vault_credentials` |
| **L1** | 局部可逆写入 | 仅影响当前用户在 BangBoom 内部的局部数据（文档、空间看板、提醒、记忆、进度、值守任务开关），或低风险本地浏览器跳转/接管，可随时撤销/修改 | 自动执行并留痕（记录统计、发 SSE 卡片或更新看板） | `save_artifact`, `create_reminder`, `save_space_app`, `patch_space_app`, `update_profile_or_memory`, `route_to_space` |
| **L2** | 高危 / 外部写拦截 | 满足任一条件即判为 L2：<br>1. 不可逆删除（如删文档）<br>2. 任意代码或本机终端命令执行<br>3. 外部服务写操作（发消息、建 Issue/页面等）<br>4. 凭据授权使用<br>5. 浏览器敏感交互（密码/OTP/验证码/支付/下单/删除/转账） | **Mini Sentinel 强制挂起**，调用 `_create_l2_approval` 生成待审批单并推送通知，等用户批准后执行 | `delete_artifact`, `run_cloud_sandbox`, `pc_run_command`, `request_credential_use`, `connector_call`（写）, `pc_browser_act`（敏感） |

### 混合等级工具规范
- 若单一工具同时包含读/写或常规/敏感分支（如 `connector_call`、`pc_browser_act`）：
  - `ToolSpec.permission_level` **必须取最高风险等级（`L2`）**；
  - 同时填写 `ToolSpec.permission_note` 说明分级规则（例如 `"读操作 L0 / 写操作 L2 审批"`）；
  - 未知动作或未命中只读白名单时，必须**默认按高危（fail-closed）走 L2 审批**。
- **自动放行授权白名单**：目前仅 `run_cloud_sandbox` 允许用户审批时选择「本空间/主对话 7 天自动放行」（`SPACE_GRANTABLE_ACTION_TYPES`），禁止未经安全评审擅自扩大该白名单。

---

## 6. 工具分类约定

`ToolSpec.category` 使用简短中文分类名，当前标准分类（按 `tool_registry.CATEGORY_ORDER` 排序）如下：

| 分类 | 归属范围 | 现有工具 |
| :--- | :--- | :--- |
| `文件` | 云盘文档的读取、生成、删除 | `read_artifact`, `save_artifact`, `delete_artifact` |
| `空间` | 空间派生、投递笔记/待办、空间微应用读写与修补 | `route_to_space`, `promote_to_space`, `read_space_app`, `save_space_app`, `patch_space_app` |
| `沙箱` | 云端隔离代码执行与文件处理 | `run_cloud_sandbox` |
| `搜索` | 联网搜索、网页抓取、全库 FTS5 记忆检索 | `web_search`, `web_fetch`, `memory_search` |
| `通知` | 定时提醒与 24h 自主定时值守任务 | `create_reminder`, `create_scheduled_job`, `list_scheduled_jobs`, `toggle_scheduled_job` |
| `PC` | PC Companion 本机联动桥、命令执行与隔离浏览器操控 | `pc_companion_status`, `pc_run_command`, `pc_open_browser_auth`, `pc_browser_*` |
| `连接与安全` | 外部连接器（GitHub/Notion/Feishu）与凭据保险箱 | `connector_list`, `connector_call`, `list_vault_credentials`, `request_credential_use` |
| `记忆与进度` | 用户画像/长期记忆写入、干活进度看板与避坑沉淀 | `update_profile_or_memory`, `progress_*` |

- 优先归入上述已有分类，避免为单个工具频繁新增碎片化分类；
- 若确需引入新业务域（≥ 2 个工具），同步更新 `backend/app/services/tool_registry.py` 中的 `CATEGORY_ORDER`。

---

## 7. 错误返回格式与统计联动

### 7.1 统一返回契约

所有工具执行函数必须返回可 JSON 序列化的 `dict[str, Any]`，严禁返回裸字符串或让可预见的业务错误以未捕获异常冒出：

1. **成功返回**：
   ```python
   {
       "ok": True,
       # 业务字段（如 artifact_id / items / count）
       "message": "面向模型与步骤日志的一句话中文结果摘要",  # 可选但推荐
   }
   ```
2. **失败返回**：
   ```python
   {
       "ok": False,
       "error": "清晰、已脱敏的中文失败原因（不可含堆栈或密钥）",
       "hint": "可选：给模型的下一步恢复建议（例如改用其他工具或提示用户补充信息）",
   }
   ```
   - 特定可识别状态可附带标准布尔/枚举字段，例如 PC 离线返回 `"offline": True`，网页抓取失败返回 `"page_kind": "blocked" | "timeout"`。
3. **L2 拦截挂起返回**（由 `_create_l2_approval` 统一生成）：
   ```python
   {
       "ok": True,
       "intercepted_by_sentinel": True,
       "approval_id": "apr_xxxxxxxxxx",
       "deduplicated": False,  # 若命中重复待审批单则为 True
       "message": "已由 Mini Sentinel 拦截并挂起，等用户批准后才会执行。",
   }
   ```
4. **敏感信息脱敏**：任何来自外部接口、网页、子进程或异常对象的文本，在拼入 `error` 或返回体前必须经过 `scrub_sensitive_text` / `scrub_sensitive_data`。

### 7.2 与调用统计的自动联动

`execute_tool` 外层已统一接入 `tool_registry.record_tool_call`（落库表 `tool_call_logs`）：
- **已注册工具**：依据返回 dict 中的 `ok`（默认 `True`）记录 `success = 1 / 0`；若抛出未捕获异常则记录 `success = 0` 并保存脱敏后的 `error_text`。
- **缺失工具**：当 AI 调用不存在于 `KNOWN_TOOL_NAMES` 中的工具名时，系统自动记录 `is_missing = 1, success = 0`，并返回 `{"ok": False, "error": f"未知工具: {name}"}`。
- **查看权限隔离**：`GET /api/tools` 默认聚合近 7 天数据（支持 `days` 参数 1–90 天）；管理员返回全量统计（`scope: "all"`），普通用户仅返回本人调用与缺失统计（`scope: "self"`）。

---

## 8. 落盘与持久化约定

新工具若产生持久化文件或数据库记录，必须遵守以下约定：

### 8.1 文件与文档落盘
- **用户级目录隔离**：所有文件必须写入 `config.ensure_user_dirs(uid)` 提供的用户隔离路径，严禁硬编码全局路径或跨用户读写；文件名须防路径穿越（仅允许受控 slug/安全文件名）。
- **云盘文档（Markdown / 上传文件）**：统一调用 `app.services.artifacts_store.create_markdown_artifact(...)`（或 `artifacts_store` 对应接口），确保**磁盘文件 + `artifacts` 表记录 + FTS5 索引**同步写入，并在 `ctx.attachments` 与 `ctx.events` 追加 `artifact_created` 卡片事件。
- **空间微应用（`app.html`）**：统一经由 `space_app_store.save_space_app` / `patch_space_app`（开启 `verify=True` 沙箱试运行校验），校验不通过禁止覆盖原文件，通过后推送 `space_app_updated` 事件。
- **沙箱大体积产出**：超过简短摘要的大文本/JSON/CSV/图表严禁通过 `stdout` 刷屏输出，须写入沙箱 `./out/<文件名>`，由后端自动扫描落盘为当前空间云盘文档并在结果 `saved_artifacts` 中回传 `artifact_id`。
- **长期记忆与画像**：写入 `profile.md` / `persona.md` / `memory.md` / `spaces/<slug>/memory.md` 后，须调用 `memory_engine.index_memory_doc(...)` 刷新 SQLite FTS5 检索索引。

### 8.2 数据库落盘
- **多租户隔离**：所有业务表必须包含 `user_id` 字段，增删改查一律以当前会话 `uid = config.get_current_user_id()` 过滤，并在 `backend/app/db/database.py` 的 `_TENANT_TABLES` 与 `_MULTI_TENANT_INDEX_SQL` 注册索引。
- **主键与时间格式**：
  - 主键统一使用 `new_id("<3字母前缀>")`（如 `art_`、`rem_`、`apr_`、`tcl_`）；
  - 时间戳统一使用东八区 ISO 8601 `config.now_cst_iso()`（`YYYY-MM-DDTHH:MM:SS+08:00`），便于按字符串排序与区间查询。
- **幂等与防重**：L2 审批单依赖 `_find_pending_duplicate_approval` 指纹去重；高并发或回调型工具应使用唯一键或 `ON CONFLICT` 保证幂等。

---

## 9. 标准代码模板与交付检查清单

### 9.1 最小接入模板

```python
# 1) backend/app/services/tools.py — TOOL_SPECS 中新增声明
ToolSpec(
    name="list_space_bookmarks",
    category="空间",
    permission_level="L0",
    description="【L0】列出指定空间已收藏的参考链接与简短备注，用于整理资料前快速盘点。",
    parameters={
        "type": "object",
        "properties": {
            "space_id": {"type": "string", "description": "可选：目标空间 ID；在专属空间内可留空"},
            "limit": {"type": "integer", "description": "最多返回条数（1-50，默认 20）", "default": 20},
        },
    },
)

# 2) backend/app/services/tools.py — _execute_tool_impl 中新增分支
if name == "list_space_bookmarks":
    target_space = (str(args.get("space_id") or "").strip() or ctx.current_space_id or "").strip()
    if not target_space or target_space == "main":
        return {"ok": False, "error": "请提供有效的 space_id，或在专属空间内调用"}
    try:
        limit = max(1, min(int(args.get("limit") or 20), 50))
    except (TypeError, ValueError):
        limit = 20
    items = bookmark_service.list_bookmarks(space_id=target_space, user_id=uid, limit=limit)
    return {"ok": True, "count": len(items), "items": scrub_sensitive_data(items)}
```

### 9.2 交付前检查清单

- [ ] 工具名符合 `snake_case` 且全局唯一，语义与动词规范一致。
- [ ] `ToolSpec` 已显式填写 `category` 与 `permission_level`（混合等级工具已填 `permission_note`）。
- [ ] `description` 首部标注 `【L0/L1/L2】`，第一句 ≤ 60 字、简体中文且信息准确。
- [ ] `parameters` 为合法 JSON Schema，字段均有中文描述与边界校验，无明文密钥入参。
- [ ] L2 操作全部经 `_create_l2_approval` 挂起，未在模型工具调用中直接执行高危动作。
- [ ] 返回值遵循 `{"ok": True/False, ...}` 约定，错误信息清晰且经脱敏处理。
- [ ] 文件与数据库写入均带 `user_id` 租户隔离、使用 `config.now_cst_iso()` 与 `new_id(...)`。
- [ ] `GET /api/tools` 可见该工具且分类/参数概要正确；单测通过 `pytest` 与 `py_compile`。
