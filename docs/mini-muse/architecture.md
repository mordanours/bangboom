# 个人版 Mini-Muse（v3 工程详设与开发实施手册）

> **版本状态**：v3 工程详设版（已完成架构排雷与全链路开发拆解，可直接作为编码实施唯一基准）  
> **部署目标**：`e:\NotebookMyBuild` → 国内云服务器（`4 vCPU / 3.6 GiB RAM + 1.9 GiB Swap / 40 GB SSD`，域名 `https://mordanours.site`）  
> **核心定位**：面向国内网络环境的 **个人版 Mini-Muse**——以**主对话（Primary Thread）为日常唯一入口**，随时查资料、落盘文档、建定时提醒；当某件事值得长期跟进时，按需**一键派生专属“空间（Space）”并自动同步主对话上下文**；云服务器 24h 常驻运行，二期支持个人电脑联动与沙盒审批。

---

## 0. 开工前架构审计：v2 文档的 10 个隐患与 v3 修正决议

在正式写代码前，对 v2 方案结合 `mordanours.site` 现有部署与 `4C / 3.6GiB` 国内服务器实情进行了全面审计，修正以下 10 处会导致返工或线上故障的设计缺陷：

| # | 原 v2 设计隐患 / 逻辑漏洞 | v3 工程修正方案 |
| :- | :--- | :--- |
| **1** | **前端框架冲突**：前文提及 Next.js，既无法直接塞进现有 `infra/nginx.conf` 纯静态托管，又在 3.6GiB 服务器上多吃数百 MB Node 内存，且与后期 **Capacitor** 原生打包要求的纯静态产物冲突。 | **定死采用 `Vite + React 19 + TypeScript + Tailwind CSS v4` 纯静态 SPA + PWA**。Nginx 静态托管内存占用 < 15MB，与现有配置和未来 Capacitor 封装 100% 兼容。 |
| **2** | **公网裸奔风险**：服务器绑定公网域名 `mordanours.site`，但 v2 完全缺失网页登录鉴权设计，任何扫到域名的人都能盗刷 BYOK API Key、读取私人记忆与云盘文件。 | **Phase 1 必做单人管理员鉴权**：基于 `.env.production` 配置管理员口令哈希 + `JWT_SECRET` 签发 30 天长效设备 Token，全量保护 `/api/*` 与文件下载，并加 IP 登录防爆破限流。 |
| **3** | **国内服务器“联网查资料”盲区**：国内机房无法直连 Google / DuckDuckGo，且 Phase 1 不开重型浏览器，若无国内可用检索适配器，“联网查资料”功能写出来必超时报错。 | **可插拔国内直连检索 + 轻量正文提取**：内置 **博查 (Bocha) / Tavily / Bing 兼容 / 自定义 SearXNG** 搜索适配器 + `httpx` 轻量网页正文提纯（带 SSRF 内网地址拦截，内存开销 < 20MB）。 |
| **4** | **现有 Nginx 配置会卡死流式对话与大文件**：现有 `infra/nginx.conf` 未关 `proxy_buffering`，会导致 SSE 流式输出被缓冲卡顿；缺少 WebSocket `Upgrade` 头；`10m` 上传限制偏小。 | **同步升级 `infra/nginx.conf`**：为 `/api/stream` 与 SSE 接口关闭缓冲（`proxy_buffering off`）、补齐 WebSocket Upgrade 透传（供二期 PC 联动复用）、上传上限提至 `50m`。 |
| **5** | **云端连“局域网 Ollama”逻辑不通**：后端部署在公网云服务器上，根本不可能直连你家路由器下的 `192.168.x.x:11434` 或 `localhost:11434`。 | **明确两阶段连通边界**：Phase 1 的 Ollama 地址必须是**云服务器网络可达地址**（如 Tailscale / FRP / 公网带鉴权反代，UI 内明确提示）；Phase 2 通过 `PC Companion` 反向隧道才支持免组网穿透本地电脑 Ollama。 |
| **6** | **空间派生后的“后续归属”与“文件双份分裂”**：v2 只讲了建空间那一刻复制文件，没讲建完后主对话再聊到该主题怎么办，且物理拷贝文件会导致两处修改版本分裂。 | **单一文件实体 + 动态关联 + 跨空间投递工具**：文件物理只存一份，通过 `artifacts.space_id` 划归/挂载到空间；主对话长聊采用**滑动窗口 + 滚动摘要**防爆 Token，并给主脑配备 `route_to_space` 工具，支持在主对话直接把新提醒/笔记投递进已有空间。 |
| **7** | **SQLite 与本地 `.json` 双数据源冲突**：既在 `muse.sqlite` 存空间索引，又写 `space_index.json`、`meta.json`、`credentials.enc`，极易引发双写不一致。 | **严格单一事实来源（SSOT）**：所有结构化元数据、消息、提醒、任务队列及 Fernet 加密后的凭据**唯一存放在 SQLite (WAL)**；磁盘 `/data/` 仅存放真实文档资产与 `profile.md` / `memory.md`。 |
| **8** | **移动端语音输入与飞书单/双向边界模糊**：iOS Safari PWA 自建录音转写坑多且耗钱；普通飞书群 Webhook 只能单向发通知，收不到审批点击回调。 | **语音采用系统输入法原生听写 + Web Speech 辅助**（零延迟零成本，预留音频转写接口）；飞书在 Phase 1 先做 **群 Webhook + iOS Bark 极简开箱即用通知**（卡片带网页深链一键跳回手机审批/查看），同时模块化预留飞书自建应用 WebSocket 长连接入口。 |
| **9** | **定时提醒时区错乱、重启丢任务与手机锁屏断流**：容器默认 UTC 会导致提醒差 8 小时；内存定时器重启即丢；前端断开 HTTP 会导致耗时检索半途而废。 | **全栈锁死 `Asia/Shanghai` 时区**；提醒落库并通过 15 秒轮询扫描 + **停机重启 Misfire 补发机制**；耗时对话/检索在后端独立后台 Task 运行并写入 `tasks` 表，手机锁屏断网不影响云端跑完落盘。 |
| **10** | **小内存服务器构建死机与日志爆盘风险**：3.6GiB 内存机器上若无限制并发 `pnpm build` 易触发宿主机 OOM；21GB 剩余磁盘无日志轮转易被撑满。 | **`docker-compose.prod.yml` 升级**：替换旧 `cognitive-loop` 命名，限定 Node 构建内存峰值 `1536MB`，配置容器 `mem_limit` 与 Docker `json-file` 日志轮转（单容器最大 `3 × 10MB`）。 |

---

## 1. 系统总体架构与三端分工

### 1.1 三端运行职责

| 运行位置 | 角色定位 | 实际运行组件 | 资源与边界约束 |
| :--- | :--- | :--- | :--- |
| **iOS 手机 + 华为平板** | **跨端交互壳** | Vite + React 19 响应式 PWA（后期通过 Capacitor 零重写封装原生 App） | 竖屏单手拇指导航（适配 iOS 刘海与底部安全区）；平板横屏自动切换三栏工作台。 |
| **1 年国内云服务器**<br>*(4C / 3.6GiB / 40GB)* | **24h 云端大脑与存储底座** | Nginx (HTTPS/静态壳) + FastAPI 网关 + APScheduler/SQLite 轮询引擎 + 联网检索器 + 持久化云盘 `/data` | 常驻内存目标控制在 `< 450 MiB`；即使手机关机、电脑休眠，依然 24h 准点跑任务发飞书提醒。 |
| **个人电脑 / Mac**<br>*(Phase 2 接入)* | **PC Companion 联动节点** | 轻量 Python/Node 守护脚本，通过加密 WebSocket 主动连向云服务器 `wss://mordanours.site/api/bridge/ws` | 无需家庭公网 IP；电脑开机时接管本地重开发、本地 Ollama 推理与桌面浏览器手动登录授权；关机自动回退纯云端模式。 |

### 1.2 核心数据与控制流图

```mermaid
flowchart TD
    subgraph Client["1. 跨端前端壳 (iOS 手机竖屏 / 华为平板三栏 PWA)"]
        AuthUI["管理员登录锁屏"]
        MainChat["主对话 (Primary Thread)<br>日常唯一入口 + SSE 实时进度"]
        SpaceView["按需空间工作台 (Spaces)<br>微看板卡片 + 专属对话 + 专属文件"]
        ActivityUI["Activity 活动与提醒中心<br>后台任务流 / 定时提醒 / 待审批"]
        DriveUI["云盘与设置页<br>Markdown 预览 / 上传 / BYOK 三协议配置"]
    end

    subgraph Notify["2. 国内触达通道"]
        Feishu["飞书群机器人 Webhook 卡片<br>(预留自建应用长连接)"]
        Bark["选配: iOS Bark 原生推送"]
    end

    subgraph Server["3. 国内 4C4G 云服务器 (mordanours.site)"]
        Nginx["Nginx 443 SSL<br>静态 SPA + SSE 零缓冲反代 + WS Upgrade"]
        subgraph FastAPI["FastAPI 核心服务容器"]
            AuthMW["JWT 单人鉴权 & 登录限流 + Fernet 密钥库"]
            TaskRunner["独立后台任务执行器<br>(解耦手机断网/锁屏)"]
            MemoryMgr["上下文组装器 + 滚动摘要压缩<br>(主对话 ↔ 空间双向隔离知情)"]
            Promoter["空间派生引擎 (Context Promoter)<br>抽取主对话记录/文件/提醒一键建空间"]
            LLMRouter["BYOK 三协议网关 + 每日 Token 护栏<br>(OpenAI 兼容 / Anthropic / Ollama)"]
            Tools["内置工具集 (L0/L1/L2 分级)<br>国内联网搜索 / 正文提取(防SSRF) / 文档落盘 / 提醒CRUD / 跨空间投递"]
            Scheduler["SQLite 持久化提醒调度器<br>(Asia/Shanghai 15s 轮询 + 漏推补发)"]
            Sentinel["Mini Sentinel 安全门禁<br>(高危动作挂起写 approvals 表)"]
        end
        subgraph DataVol["持久化数据卷 (/data)"]
            SQLite[("db/muse.sqlite (WAL)<br>唯一结构化事实来源")]
            Files["files/ & memory/profile.md<br>主云盘与各空间真实文件"]
        end
    end

    Client <-->|"HTTPS / REST + SSE"| Nginx
    Nginx <--> AuthMW
    AuthMW --> TaskRunner
    TaskRunner <--> MemoryMgr
    TaskRunner <--> LLMRouter
    LLMRouter <-->|"Tool Calls"| Sentinel
    Sentinel -->|"L0/L1 放行"| Tools
    Sentinel -->|"L2 挂起"| SQLite
    Sentinel -->|"推送待审批链接"| Feishu
    Tools <--> SQLite
    Tools <--> Files
    TaskRunner -->|"一键派生空间"| Promoter
    Promoter <--> SQLite
    Promoter <--> Files
    Scheduler <--> SQLite
    Scheduler --> Feishu
    Scheduler --> Bark
```

---

## 2. 存储架构与完整数据库设计（SQLite SSOT）

### 2.1 宿主机持久化目录结构

统一挂载宿主机 `./data:/data`（彻底替代旧 `./vault` 双挂载，便于一键备份迁移）：

```text
./data/
├── db/
│   └── muse.sqlite                 # SQLite 3 (WAL 模式)：所有表、加密密钥、看板配置唯一事实来源
├── memory/
│   └── profile.md                  # 用户长期个人画像（学业/科研方向、作息习惯、偏好，支持前端直接编辑）
└── files/
    ├── general/                    # 主对话日常生成或用户上传的文档（按 YYYY-MM/ 组织或扁平安全命名）
    │   └── 2026-12_world_models_survey.md
    └── spaces/                     # 按需派生空间的专属目录
        └── <space_slug>/
            ├── memory.md           # 该空间专属长期背景与进展摘要（可读可改）
            └── artifacts/          # 该空间内生成的报告、表格、上传文献
```

### 2.2 SQLite 完整表结构设计（`backend/app/db/schema.sql`）

所有时间字段统一存储带时区的 ISO 8601 字符串（默认东八区 `+08:00`），启用 `PRAGMA journal_mode=WAL; PRAGMA foreign_keys=ON;`：

1. **`system_settings`（全局键值配置表）**
   - `key TEXT PRIMARY KEY`（如 `daily_token_cap`, `max_tool_steps`, `feishu_webhook_url`, `feishu_secret_enc`, `bark_url_enc`, `search_provider`, `search_api_key_enc`, `timezone`）
   - `value_text TEXT NOT NULL`
   - `updated_at TEXT NOT NULL`

2. **`llm_providers`（BYOK 三协议模型配置表）**
   - `id TEXT PRIMARY KEY`（如 `prov_deepseek`, `prov_claude`, `prov_ollama`）
   - `name TEXT NOT NULL`（显示名称，如 `DeepSeek 官方`）
   - `protocol TEXT NOT NULL CHECK(protocol IN ('openai', 'anthropic', 'ollama'))`
   - `base_url TEXT NOT NULL`
   - `api_key_enc TEXT NOT NULL DEFAULT ''`（Fernet 加密密文，Ollama 无密钥可为空）
   - `fast_model TEXT NOT NULL`（用于标题生成、滚动摘要、轻路由，如 `deepseek-flash`）
   - `strong_model TEXT NOT NULL`（用于主对话复杂推理、工具编排、空间派生，如 `deepseek-v4-pro`）
   - `is_default INTEGER NOT NULL DEFAULT 0`
   - `enabled INTEGER NOT NULL DEFAULT 1`
   - `created_at TEXT NOT NULL`, `updated_at TEXT NOT NULL`

3. **`spaces`（按需派生的空间表）**
   - `id TEXT PRIMARY KEY`（如 `spc_8f3a21c0`）
   - `slug TEXT NOT NULL UNIQUE`（安全目录名，如 `world-model-benchmark`）
   - `name TEXT NOT NULL`（如 `世界模型评测研究`）
   - `icon TEXT NOT NULL DEFAULT 'Sparkles'`（Lucide 图标名或 Emoji）
   - `description TEXT NOT NULL`（一句话职责定义，注入主对话 `space_index`）
   - `board_json TEXT NOT NULL DEFAULT '{}'`（微看板结构化状态：`{"checklist": [...], "pinned_notes": [...], "milestones": [...]}`）
   - `status TEXT NOT NULL DEFAULT 'active' CHECK(status IN ('active', 'archived'))`
   - `source_msg_id TEXT`（派生自哪条主对话消息）
   - `created_at TEXT NOT NULL`, `updated_at TEXT NOT NULL`

4. **`messages`（主对话与各空间统一消息流表）**
   - `id TEXT PRIMARY KEY`
   - `space_id TEXT REFERENCES spaces(id) ON DELETE CASCADE`（**`NULL` 代表主对话 Primary Thread**；非空代表对应 Space 内对话）
   - `task_id TEXT`（关联后台执行任务 ID，方便前端展示工具调用时间线）
   - `role TEXT NOT NULL CHECK(role IN ('user', 'assistant', 'system_card'))`（`system_card` 用于渲染“空间已派生”、“提醒已触发”等内嵌交互卡）
   - `content TEXT NOT NULL`
   - `attachments_json TEXT NOT NULL DEFAULT '[]'`（关联的 `artifact_id` 列表或卡片元数据）
   - `model_used TEXT`
   - `input_tokens INTEGER NOT NULL DEFAULT 0`
   - `output_tokens INTEGER NOT NULL DEFAULT 0`
   - `created_at TEXT NOT NULL`
   - *索引*：`CREATE INDEX idx_messages_scope_time ON messages(space_id, created_at);`

5. **`conversation_summaries`（长对话防爆 Token 滚动摘要表）**
   - `scope_key TEXT PRIMARY KEY`（主对话为 `'main'`，空间为 `'space:<space_id>'`）
   - `summary_text TEXT NOT NULL`
   - `last_summarized_msg_id TEXT NOT NULL`
   - `message_count_covered INTEGER NOT NULL DEFAULT 0`
   - `updated_at TEXT NOT NULL`

6. **`artifacts`（持久化云盘文件与生成产物表）**
   - `id TEXT PRIMARY KEY`（如 `art_9c41e2`）
   - `space_id TEXT REFERENCES spaces(id) ON DELETE SET NULL`（`NULL` 属于主云盘；派生空间时直接 `UPDATE space_id = ?` 即可完成归属同步，无需复制双份文件）
   - `title TEXT NOT NULL`
   - `rel_path TEXT NOT NULL UNIQUE`（相对于 `/data/files/` 的路径）
   - `mime_type TEXT NOT NULL DEFAULT 'text/markdown'`
   - `size_bytes INTEGER NOT NULL DEFAULT 0`
   - `summary TEXT NOT NULL DEFAULT ''`（100 字内摘要，供模型检索而不必每次读全文）
   - `source_type TEXT NOT NULL CHECK(source_type IN ('agent_generated', 'user_upload', 'web_clip'))`
   - `created_at TEXT NOT NULL`, `updated_at TEXT NOT NULL`

7. **`reminders`（定时提醒与主动巡检调度表）**
   - `id TEXT PRIMARY KEY`（如 `rem_51ab09`）
   - `space_id TEXT REFERENCES spaces(id) ON DELETE SET NULL`（可空；主对话直接创建的日常提醒为 `NULL`）
   - `artifact_id TEXT REFERENCES artifacts(id) ON DELETE SET NULL`（可空；推送卡片附带该文档直达查看链接）
   - `title TEXT NOT NULL`
   - `detail TEXT NOT NULL DEFAULT ''`
   - `kind TEXT NOT NULL DEFAULT 'once' CHECK(kind IN ('once', 'cron'))`
   - `trigger_at TEXT NOT NULL`（下一次触发的东八区时间 ISO 字符串，用于索引快速扫描）
   - `cron_expr TEXT`（若 `kind='cron'`，存放标准 5 位 cron 表达式，触发后自动计算下一次 `trigger_at`）
   - `channels_json TEXT NOT NULL DEFAULT '["feishu", "web"]'`
   - `status TEXT NOT NULL DEFAULT 'pending' CHECK(status IN ('pending', 'sent', 'failed', 'cancelled', 'expired'))`
   - `retry_count INTEGER NOT NULL DEFAULT 0`
   - `last_triggered_at TEXT`
   - `last_error TEXT`
   - `created_at TEXT NOT NULL`
   - *索引*：`CREATE INDEX idx_reminders_due ON reminders(status, trigger_at);`

8. **`tasks`（Activity 活动中心与后台异步执行记录表）**
   - `id TEXT PRIMARY KEY`（如 `tsk_77d10a`）
   - `space_id TEXT REFERENCES spaces(id) ON DELETE SET NULL`
   - `title TEXT NOT NULL`
   - `kind TEXT NOT NULL CHECK(kind IN ('chat_agent', 'space_promote', 'scheduled_job'))`
   - `status TEXT NOT NULL CHECK(status IN ('running', 'waiting_approval', 'succeeded', 'failed', 'cancelled'))`
   - `steps_json TEXT NOT NULL DEFAULT '[]'`（记录每一步工具调用：`[{"step":1, "tool":"web_search", "summary":"检索世界模型基准", "status":"done", "ts":"..."}]`）
   - `error_text TEXT`
   - `token_total INTEGER NOT NULL DEFAULT 0`
   - `created_at TEXT NOT NULL`, `finished_at TEXT`

9. **`approvals`（Mini Sentinel 高危动作审批表）**
   - `id TEXT PRIMARY KEY`
   - `task_id TEXT NOT NULL REFERENCES tasks(id) ON DELETE CASCADE`
   - `space_id TEXT`
   - `action_type TEXT NOT NULL`（如 `delete_artifact`, `delete_space`, `external_request`, `pc_command`）
   - `risk_reason TEXT NOT NULL`
   - `payload_json TEXT NOT NULL`
   - `status TEXT NOT NULL DEFAULT 'pending' CHECK(status IN ('pending', 'approved', 'rejected', 'expired'))`
   - `created_at TEXT NOT NULL`, `resolved_at TEXT`

10. **`token_usage_daily`（每日用量护栏统计表）**
    - `date_cst TEXT NOT NULL`（`YYYY-MM-DD` 东八区日期）
    - `provider_id TEXT NOT NULL`
    - `input_tokens INTEGER NOT NULL DEFAULT 0`
    - `output_tokens INTEGER NOT NULL DEFAULT 0`
    - `tool_steps INTEGER NOT NULL DEFAULT 0`
    - `PRIMARY KEY (date_cst, provider_id)`

---

## 3. 核心后端引擎详细设计

### 3.1 单人安全鉴权与密钥保护（`app/services/security.py`）
- **环境变量基线（`.env.production`）**：
  - `ADMIN_PASSWORD`（或 `ADMIN_PASSWORD_HASH`）：管理员登录密码；
  - `JWT_SECRET`：64 位随机字符串，用于签发 `HS256` JWT（有效期 30 天）；
  - `FERNET_KEY`：标准 URL-safe base64 32 字节密钥（若未配置则在 `/data/db/.fernet_key` 自动生成并持久化 `0600` 权限，确保容器重建不丢失已存 API Key）。
- **防爆破与脱敏**：
  - `POST /api/auth/login` 按客户端真实 IP（读取 Nginx `X-Real-IP`）做内存滑动窗口限流：连续失败 5 次封禁该 IP 15 分钟；
  - 所有含密钥的配置读取接口一律只返回 `has_key: true` 与掩码 `sk-****xxxx`，更新时若前端传空或未修改字段则保留原加密值。

### 3.2 BYOK 三大协议统一路由器（`app/services/llm_router.py`）
定义统一的异步接口：`stream_turn(messages, tools, tier="strong"|"fast") -> AsyncIterator[LLMChunk | ToolCallRequest | UsageInfo]`：

1. **`OpenAICompatibleAdapter`**：
   - 使用 `httpx.AsyncClient` 直调 `{base_url}/chat/completions`（不强绑特定版本重型 SDK，更容易精细兼容 DeepSeek、火山方舟豆包、阿里百炼、智谱、Kimi、OpenRouter 的细微字段差异）；
   - 自动处理 `reasoning_content`（如 DeepSeek 思考流）与标准 `tool_calls` 流式拼接。
2. **`AnthropicAdapter`**：
   - 调用 `{base_url}/v1/messages`（附带 `anthropic-version: 2023-06-01` 与 `x-api-key`）；
   - 自动将顶层 `system` 消息抽离，并将内部统一 JSON Schema 工具定义转换为 Anthropic `tools[].input_schema` 及 `tool_use` / `tool_result` 内容块格式。
3. **`OllamaAdapter`**：
   - 调用 `{base_url}/api/chat`（或兼容 `/v1/chat/completions`），默认超时放宽至 180 秒；
   - **连通性自检提示**：若检测到后端运行在公网 Linux 容器且用户输入 `localhost` / `127.0.0.1` / `192.168.*`，前端与测试接口直接给出友好提示：*“当前后端运行在云服务器上，Phase 1 请填写云服务器可访问的隧道/Tailscale 地址；本地电脑直连将在 Phase 2 PC 联动桥开放。”*
4. **防烧钱硬护栏**：
   - 每次调用前检查 `token_usage_daily`：若当日总 Token 超过 `daily_token_cap`（默认 `500,000` tokens/天，可在设置页随时调），立刻阻断自动任务并返回明确提示；
   - 单次 Agent 工具循环硬上限 `max_tool_steps = 8`，防止死循环烧干余额。

### 3.3 内置 Agent 工具箱与 Mini Sentinel 分级（`app/services/tools.py`）

Phase 1 为主对话与空间 Agent 装配 **8 个高价值原子工具**，每个工具绑定硬编码安全等级：

| 工具名 | 安全等级 | 输入参数 | 核心行为与边界保护 |
| :--- | :---: | :--- | :--- |
| `web_search` | `L0` | `query`, `max_results=5` | 调用已配置的国内可用搜索源（支持 **Bocha 博查 / Tavily / SearXNG**）；若未配搜索 Key，返回提示引导配置或请用户直接发链接。 |
| `web_fetch` | `L0` | `url` | 使用 `httpx` 抓取公开网页并提取干净正文（最大读取 2MB，超时 15s）。**强制 SSRF 防护**：解析目标域名 DNS，严禁访问回环、私网网段与 `169.254.169.254`。 |
| `save_artifact` | `L1` | `title`, `content_md`, `summary`, `space_id?` | 将调研报告、笔记或代码保存为 Markdown 文件至 `/data/files/...` 并登记 `artifacts` 表，对话流自动渲染文档预览卡片。 |
| `read_artifact` | `L0` | `artifact_id` | 读取云盘已有文档内容（长文档支持按字符区间截取），用于基于既有资料继续深挖。 |
| `create_reminder` | `L1` | `title`, `trigger_at_cst`, `detail?`, `cron_expr?`, `artifact_id?`, `space_id?` | 在 `reminders` 表创建单次或周期提醒（校验东八区时间合法性），对话流返回提醒确认卡。 |
| `update_profile_or_memory` | `L1` | `target` (`profile` \| `space_memory`), `new_bullet` | 向 `profile.md` 或当前空间的 `memory.md` 追加提炼出的用户长期偏好或项目关键结论。 |
| `route_to_space` | `L1` | `space_id`, `note?`, `checklist_item?` | **主对话跨空间投递**：当用户在主对话随口提到某个已存在空间的待办或进展时，无需切走即可更新目标空间的看板清单或记忆。 |
| `promote_to_space` | `L1` | `suggested_name`, `topic_keywords`, `description` | **触发空间派生引擎**（见 3.4）：当用户明确说“给这件事开一个空间”时调用。 |
| `delete_artifact` | **`L2`** | `artifact_id`, `reason` | **Mini Sentinel 强制拦截**：任何由模型发起的删除文件/删除空间请求一律挂起，生成 `Pending Approval` 卡片，必须用户手动点批准才真正删除。 |

### 3.4 上下文组装与“按需派生空间（Context Promotion）”精确逻辑

#### A. 双轨上下文组装（`app/services/context_builder.py`）
- **在主对话（`space_id IS NULL`）发言时**：
  1. 系统提示词 + 当前精确东八区时间（精确到星期几，方便模型换算“明晚 8 点”、“下周三”）；
  2. `profile.md`（控制在 1500 字内）；
  3. **活跃空间目录索引（自动从 `spaces` 表生成，极省 Token）**：仅列出每个空间的 `id`、`name`、`description` 及未完成清单数；
  4. 主对话近期未触发提醒（前 10 条 `pending` 提醒，方便用户说“把明晚那个提醒改到 9 点”）；
  5. `conversation_summaries['main']`（早期主对话滚动摘要）+ 最近 **20 条**主对话消息。
  - *自动滚动压缩*：当未压缩主对话消息超过 30 条时，后台异步用 `fast_model` 将最早的 15 条合并进 `conversation_summaries['main']`，保证主对话聊一年也不会爆 Token 或变慢。
- **在某个空间内（`space_id = X`）发言时**：
  1. 系统提示词 + 当前东八区时间 + `profile.md`；
  2. 该空间的 `spaces.board_json` + `/data/files/spaces/<slug>/memory.md`；
  3. 该空间名下的全部 `artifacts` 标题/摘要索引 + 该空间关联的 `reminders`；
  4. `conversation_summaries['space:X']` + 该空间最近 **20 条**消息（**完全隔离主对话杂聊与其他空间内容，专注且省钱**）。

#### B. 按需派生空间算法（`app/services/promoter.py`）
可通过两种方式触发：**① 用户在主对话直接口头说“帮我给刚才聊的世界模型开个空间”**（由 `promote_to_space` 工具触发）；**② 用户在主对话界面点击「从近期对话派生空间」快捷按钮**。

执行事务步骤：
1. **候选素材收集**：拉取主对话最近 40 条消息 + 主对话下（`space_id IS NULL`）最近创建的 20 个 `artifacts` 摘要与 `pending` 状态的 `reminders`；
2. **结构化筛选与初始化（调用一次 `strong_model` JSON 输出）**：
   - 让模型仅挑选**与目标空间主题强相关**的 `artifact_ids`、`reminder_ids` 与历史讨论要点；
   - 生成空间元数据：`name`、`slug`、`icon`、`description`；
   - 生成初始 `memory.md`（把主对话里已经聊出的结论、背景需求完整浓缩进去）；
   - 生成初始微看板 `board_json`：
     - `checklist`：接下来要推进的 3~5 个具体步骤（带完成状态）；
     - `key_facts`：从主对话同步过来的 2~4 条关键信息/约束卡。
3. **落盘与无损归属迁移**：
   - 创建 `/data/files/spaces/<slug>/memory.md` 与 `artifacts/` 目录；
   - 在 SQLite 事务中插入 `spaces` 记录；
   - 将筛出的关联 `artifacts.space_id` 和 `reminders.space_id` 更新指向新 `space_id`（关联文件移动至该空间 `artifacts/` 目录并同步更新 `rel_path`，确保物理文件只有唯一一份）；
   - 在新空间写入首条欢迎与同步摘要卡片，同时在主对话插入一张 `system_card`（显示已同步了多少条上下文、几份文档、几条提醒，带「进入空间」按钮）。

### 3.5 可靠后台任务与定时推送调度（`app/services/scheduler.py` & `notifier.py`）
- **后台解耦（防手机锁屏断连）**：
  - 用户发消息请求 `POST /api/chat/send` 时，后端立即创建 `user` 消息与 `tasks` 记录（`status='running'`），启动独立后台 `asyncio.create_task` 并立刻返回 `{task_id}`（或直接挂接 `GET /api/tasks/{task_id}/stream` SSE 流）。
  - 即使手机中途锁屏断开 SSE，后台协程依旧跑完工具链、保存文档、写入 `assistant` 回复消息；用户重新点亮手机打开页面，直接拉取最新消息或重连 `task_id` 即可看到完整结果。
- **定时提醒与漏推补发**：
  - FastAPI `lifespan` 启动后台协程，每 **15 秒**按东八区当前时间查询 `SELECT * FROM reminders WHERE status = 'pending' AND trigger_at <= :now_cst`；
  - 若 `now - trigger_at <= 12h`：立即投递推送（若延迟超过 5 分钟，标题自动加 `[延迟补发]` 标记）；
  - 若 `now - trigger_at > 12h`：标记为 `expired` 并在前端 Activity 顶部显著提醒，避免半夜重启突然狂轰滥炸过期通知；
  - **推送通道**：
    1. **飞书群自定义机器人 Webhook**：支持可选加签密钥（`timestamp + "\n" + secret` HMAC-SHA256），发送排版清晰的飞书交互式消息卡片（含提醒标题、备注、关联空间名，以及点击直接打开 `https://mordanours.site/?space=...` 或 `?artifact=...` 的按钮）；
    2. **iOS Bark 推送**（选配）：填一个 Bark Key/URL 即可让 iPhone 原生锁屏弹窗并点击跳回 PWA；
    3. **测试按钮**：设置页提供「发送一条测试飞书/Bark 通知」按钮，当场验证连通性。

---

## 4. 前后端代码目录结构与 API 契约

### 4.1 仓库目标目录树

```text
e:\NotebookMyBuild\
├── backend/
│   ├── Dockerfile                      # Python 3.12-slim 轻量镜像（国内源友好）
│   ├── pyproject.toml                  # fastapi, uvicorn, httpx, cryptography, croniter, beautifulsoup4, lxml, pydantic
│   └── app/
│       ├── main.py                     # FastAPI 入口、lifespan 启动 DB 初始化与 15s 调度器
│       ├── config.py                   # 环境变量、路径常量 (/data)、东八区时间工具
│       ├── db/
│       │   ├── schema.sql              # 上述 10 张核心表 DDL
│       │   └── database.py             # SQLite WAL 连接管理与原子事务封装
│       ├── models/
│       │   └── schemas.py              # Pydantic 请求/响应强类型契约
│       ├── services/
│       │   ├── security.py             # 管理员密码校验、JWT 签发中间件、IP 限流、Fernet 加解密
│       │   ├── llm_router.py           # OpenAI / Anthropic / Ollama (含 bridge:// 隧道) 三协议流式网关 + Token 记账
│       │   ├── web_research.py         # 国内可用搜索适配器 (Bocha/Tavily/SearXNG) + 防 SSRF 网页正文提纯
│       │   ├── tools.py                # Phase 1 + Phase 2 内置工具执行器 (含微应用/云沙箱/凭据/PC联动) + Mini Sentinel L0/L1/L2 拦截
│       │   ├── context_builder.py      # 主对话/空间双轨 Prompt 组装 + 异步滚动摘要压缩
│       │   ├── agent_runner.py         # 独立后台 Agent 工具循环 + SSE 事件广播总线
│       │   ├── promoter.py             # 主对话 → 新空间一键派生与资产归属同步引擎 (含初始 app.html 生成)
│       │   ├── space_app_store.py      # 空间交互式微应用 app.html 存储与 Muse 风格默认模板构建器
│       │   ├── sandbox_runner.py       # 云端隔离 Python 沙盒执行器 (敏感环境变量剥离 + 超时强杀 + 临时目录清理)
│       │   ├── vault.py                # Mini Sentinel Fernet 加密凭据保险箱 CRUD 与严格脱敏序列化
│       │   ├── pc_bridge.py            # PC Companion WebSocket 单用户会话注册表与 JSON-RPC 双向调用网关
│       │   ├── progress_store.py       # 干活进度看板计划与避坑经验持久化
│       │   ├── notifier.py             # 飞书富文本卡片 (支持签名) + iOS Bark 推送客户端
│       │   └── scheduler.py            # 15s 持久化提醒扫描、Cron 下次时间计算与 Misfire 补发
│       └── routers/
│           ├── auth.py                 # POST /api/auth/login, GET /api/auth/me
│           ├── chat.py                 # GET /api/messages, POST /api/chat/send, GET /api/tasks/{id}/stream
│           ├── spaces.py               # GET/POST/PATCH/DELETE /api/spaces, POST /api/spaces/promote, GET/PUT /api/spaces/{id}/app
│           ├── artifacts.py            # GET/POST/PUT/DELETE /api/artifacts, 文件上传与 Markdown/原文件读取
│           ├── reminders.py            # GET/POST/PATCH/DELETE /api/reminders
│           ├── activity.py             # GET /api/activity, POST /api/approvals/{id}/resolve (执行 L2 审批动作并写回聊天卡片)
│           ├── progress.py             # GET/POST/PATCH /api/progress 干活进度看板与经验库
│           ├── vault.py                # GET/POST/DELETE /api/vault 凭据保险箱脱敏管理
│           ├── bridge.py               # GET /api/bridge/status, POST /api/bridge/token, WS /api/bridge/ws
│           └── settings.py             # GET/PUT /api/settings, LLM Providers CRUD & 连通性测试, 推送测试, profile.md 读写
├── frontend/
│   ├── Dockerfile                      # Node 22 构建静态 dist -> nginx:alpine 运行镜像
│   ├── index.html                      # PWA meta (apple-mobile-web-app-capable, viewport-fit=cover)
│   ├── package.json                    # React 19, Vite, Tailwind v4, lucide-react, react-markdown, remark-gfm
│   ├── public/
│   │   ├── manifest.json               # PWA 安装清单 (standalone 全屏模式)
│   │   └── icons/                      # iOS apple-touch-icon & PWA 192/512 图标
│   └── src/
│       ├── main.tsx
│       ├── App.tsx                     # 响应式自适应外壳（手机底部 4 Tab vs 华为平板横屏三栏工作台）
│       ├── index.css                   # Tailwind v4 主题变量、移动端 100dvh 与安全区适配
│       ├── lib/
│       │   ├── api.ts                  # 带 JWT 自动注入的 REST 客户端 + SSE 流式订阅器
│       │   └── types.ts                # 前后端对齐的 TypeScript 接口定义
│       └── components/
│           ├── LoginScreen.tsx         # 极简管理员口令解锁页
│           ├── ChatWorkspace.tsx       # 主对话 / 空间对话共用流（支持工具步骤折叠卡、内嵌产物卡、提醒卡、派生空间卡、语音/快捷输入栏）
│           ├── SpaceListDrawer.tsx     # 空间列表 +「从主对话一键派生空间」弹窗
│           ├── SpaceBoardPanel.tsx     # 空间专属微看板（进度 Checklist 勾选、关键结论卡、空间专属记忆编辑、关联文件与提醒）
│           ├── SpaceMicroApp.tsx       # Muse 风格空间交互式微应用沙盒容器（sandboxed iframe + window.MuseSpace postMessage 桥 + HTML 编辑器）
│           ├── ProgressBoard.tsx       # 干活进度看板与踩坑避坑经验面板
│           ├── ActivityHub.tsx         # Activity 中心（待审批 Sentinel 卡片、运行中后台任务、即将到期提醒管理与手动新建）
│           ├── DriveViewer.tsx         # 云盘文件柜（全部/主云盘/按空间筛选、Markdown 渲染预览与在线编辑、上传资料）
│           └── SettingsPanel.tsx       # BYOK 三协议配置与测试、搜索源与飞书/Bark 推送配置与测试、凭据保险箱、PC Companion 桥接面板与 profile.md 编辑
├── pc_companion/                       # Phase 2 个人电脑联动守护进程（WebSocket 客户端：本地 Ollama 隧道 / 命令执行 / 桌面浏览器授权）
│   ├── pyproject.toml
│   ├── companion.py
│   └── README.md
├── infra/
│   └── nginx.conf                      # 已升级支持 SSE 零缓冲、WebSocket Upgrade 与 50MB 上传
├── docs/
│   └── mini-muse/
│       ├── architecture.md             # 本文档（v3 工程详设）
│       └── workflow-sync.md            # 上下文与服务器规格备忘
├── .env.production.example
├── docker-compose.prod.yml             # 适配 4C/3.6GiB 内存限制与日志轮转的生产编排
└── start_dev.ps1                       # Windows 本地一键联调启动脚本
```

### 4.2 跨端 UI 交互细节规范（iOS 手机 + 华为平板）

1. **iOS 手机竖屏模式（`< 1024px`）**：
   - 使用 `height: 100dvh` 与 `padding-bottom: env(safe-area-inset-bottom)`，彻底解决 iOS Safari / 主屏幕 PWA 底部横条遮挡输入框和软键盘顶飞顶栏的问题；
   - 底部固定 4 栏导航：**① 主对话**（默认首页，右上角带快捷「+ 派生空间」按钮）、**② 空间**（已创建的额外空间卡片列表，点进后顶部可一键切「空间对话 / 空间看板」）、**③ 活动**（角标显示待审批数与今日提醒数）、**④ 云盘与设置**。
2. **华为平板横屏模式（`>= 1024px`）**：
   - 自动展开为高效率**三栏布局**：
     - **左栏（240px）**：`主对话` 置顶入口 + `空间列表` + 底部 `活动 / 云盘 / 设置` 切换；
     - **中栏（自适应主区）**：当前选中的主对话流或某空间对话流，实时展示工具执行进度条；
     - **右栏（360px~420px 上下文副屏）**：在主对话时默认显示「即将触发的提醒 + 最近生成文档预览」；进入某个空间时自动切换显示该空间的「微看板 Checklist + 空间专属文件阅读器」，点任意文档卡直接在右栏对照阅读。

### 4.3 Phase 2 集成交付状态（已合入实现）
- **Muse 风格空间交互式微应用（Space Micro-App）**：后端 `space_app_store.py` + `spaces.py`（`GET/PUT /api/spaces/{id}/app`）+ `promoter.py` 初始 `app.html` 生成 + 工具 `read_space_app` / `save_space_app`（触发 `space_app_updated` SSE 热刷新）；前端 `SpaceMicroApp.tsx` 使用 `<iframe sandbox="allow-scripts">`（无 `allow-same-origin`）配合严格 `event.source` / `spaceId` 校验的 `window.MuseSpace` postMessage 桥。
- **云端隔离沙盒与凭据保险箱**：`sandbox_runner.py` 提供脱敏环境变量、目录隔离与超时强杀的 Python 沙盒；`vault.py` + `routers/vault.py`（`/api/vault`）提供 Fernet 加密存储与掩码读取。两者通过 `run_cloud_sandbox`、`list_vault_credentials`、`request_credential_use` 工具接入，高敏执行统一走 Mini Sentinel L2 审批并在 `activity.py` `resolve_approval` 中执行并写回 `approvals.payload_json["execution_result"]` 与聊天 `system_card`。
- **PC Companion 联动桥**：`pc_bridge.py` + `routers/bridge.py`（`/api/bridge/status`、`/api/bridge/token`、`WS /api/bridge/ws`）+ `pc_companion/companion.py` 实现本地 Ollama `bridge://` 隧道透传、L1 浏览器授权（`pc_open_browser_auth`）与 L2 受控本机命令执行（`pc_run_command`）。

---

## 5. 服务器部署与 Nginx / Docker 改造细则（适配 4C / 3.6GiB）

### 5.1 `infra/nginx.conf` 关键升级点
- 保留现有 `mordanours.site` / `www.mordanours.site` 的 80→443 跳转与 `/etc/letsencrypt/live/mordanours.site/` SSL 证书路径不变；
- `client_max_body_size` 由 `10m` 提升至 `50m`；
- `/api/` 反代块新增：
  ```nginx
  proxy_http_version 1.1;
  proxy_set_header Upgrade $http_upgrade;
  proxy_set_header Connection "upgrade";
  proxy_buffering off;
  proxy_cache off;
  proxy_read_timeout 300s;
  ```
  同时打通 SSE 零延迟流式打字机体验与二期 PC Companion 的 WebSocket 长连接。

### 5.2 `docker-compose.prod.yml` 资源与日志约束
- 服务名更新为 `mini-muse-api`（挂载 `./data:/data`）与 `mini-muse-web`；
- 为防止 3.6GiB 内存被异常请求耗尽及 21GB 剩余磁盘被日志写满：
  - `api` 容器设置 `mem_limit: 1024m`；`web` 容器设置 `mem_limit: 256m`；
  - Frontend `Dockerfile` 构建阶段注入 `ENV NODE_OPTIONS="--max-old-space-size=1536"`；
  - 两个容器统一配置 `logging: { driver: "json-file", options: { "max-size": "10m", "max-file": "3" } }`。

---

## 6. Phase 1 开发工作包精细拆解（WBS：7 步闭环实施计划）

为保证零返工、每一步皆可独立运行验证，Phase 1 按以下 **7 个顺序工作包** 执行：

### Step 1｜工程底座、SQLite 10 表初始化与安全鉴权层
- **开发内容**：
  - 创建 `backend/pyproject.toml`、`app/config.py`、`app/db/schema.sql`、`app/db/database.py`；
  - 实现 `app/services/security.py` 与 `app/routers/auth.py`（管理员密码校验、JWT 签发与校验依赖、IP 登录限流、Fernet 密钥自动初始化与加解密工具函数）；
  - 初始化默认 `/data/memory/profile.md` 模板与默认系统设置。
- **自测标准**：启动后端，未带 Token 访问 `/api/settings` 返回 `401`；正确密码登录拿到 JWT，加密写入再解密读取字符串完全一致。

### Step 2｜BYOK 三协议网关、连通性测试与设置中心 API
- **开发内容**：
  - 实现 `app/services/llm_router.py`：`OpenAICompatibleAdapter`、`AnthropicAdapter`、`OllamaAdapter` 统一流式文本与 Tool Calling 解析，以及 `token_usage_daily` 记账与日限额拦截；
  - 实现 `app/routers/settings.py`：Provider 增删改查（API Key 脱敏回显）、`POST /api/settings/providers/{id}/test` 真实握手测速接口、全局 `profile.md` 读写接口。
- **自测标准**：单元测试模拟三协议报文解析通过；配置 DeepSeek / OpenAI 兼容或 Ollama 后测试接口能返回延迟毫秒数与模型回复，超日限额时准确阻断。

### Step 3｜国内联网检索、云盘文档管理与飞书/Bark 持久化提醒引擎
- **开发内容**：
  - 实现 `app/services/web_research.py`（Bocha/Tavily/SearXNG 搜索适配器 + 带私网 IP 黑名单防 SSRF 的 `web_fetch` 正文提取器）；
  - 实现 `app/routers/artifacts.py`（主云盘/空间文件读写、上传、编辑与安全路径校验防目录穿越 `..`）；
  - 实现 `app/services/notifier.py`（飞书签名卡片 Webhook + iOS Bark 推送 + 一键测试推送接口）与 `app/services/scheduler.py`（东八区 15s 轮询、Cron 计算、停机 12h 内漏推补发）及 `app/routers/reminders.py`。
- **自测标准**：写入一条 5 秒后到期的提醒，调度器自动触发并将状态置为 `sent`；SSRF 测试访问 `http://127.0.0.1` 或 `http://169.254.169.254` 被立即拦截拒绝。

### Step 4｜主对话/空间双轨 Agent 循环、Mini Sentinel 与按需空间派生引擎
- **开发内容**：
  - 实现 `app/services/context_builder.py`（双轨 Prompt 组装 + 超 30 条消息异步滚动摘要压缩）；
  - 实现 `app/services/tools.py`（9 个工具注册与执行 + `L2` 删除动作转入 `approvals` 挂起并推飞书通知）；
  - 实现 `app/services/promoter.py`（扫描主对话消息/文件/提醒 → 结构化生成新 Space 微看板与 `memory.md` → 原子迁移关联文件与提醒归属 → 写入主对话跳转卡片）；
  - 实现 `app/services/agent_runner.py`（解耦 HTTP 的独立后台任务循环 + SSE 实时事件流推送）以及 `chat.py`、`spaces.py`、`activity.py` 路由。
- **自测标准**：模拟主对话完成“查资料落盘 + 设提醒”闭环；随后调用空间派生接口，验证新空间目录、`memory.md`、`board_json` 生成正确，且原有关联文档与提醒的 `space_id` 已准确同步挂载到新空间。

### Step 5｜响应式跨端 PWA 前端壳（iOS 手机竖屏 + 华为平板三栏）
- **开发内容**：
  - 初始化 `frontend/`（Vite + React 19 + TypeScript + Tailwind CSS v4 + PWA `manifest.json` 与图标）；
  - 开发 `LoginScreen`、`App.tsx` 自适应双形态布局骨架；
  - 开发 `ChatWorkspace`（SSE 流式打字机、实时工具执行步骤折叠条、内嵌文档预览卡/提醒卡/空间派生卡、快捷派生按钮）；
  - 开发 `SpaceListDrawer` + `SpaceBoardPanel`（微看板 Checklist 勾选与新增、关键结论展示、空间记忆与关联文件对照浏览）；
  - 开发 `ActivityHub`（Sentinel 待审批一键批准/拒绝、后台运行任务追踪、提醒管理）与 `DriveViewer`、`SettingsPanel`（三协议可视化配置与一键测连、飞书/Bark 一键测推、今日 Token 进度条）。
- **自测标准**：`pnpm build` 零 TypeScript / Vite 报错；在 390×844（iPhone 竖屏）与 1180×820（平板横屏）双视口下验证布局无溢出遮挡、交互全通。

### Step 6｜生产部署底座改造与全链路自动化回归测试
- **开发内容**：
  - 升级 `infra/nginx.conf`、`docker-compose.prod.yml`、`.env.production.example`、本地 `start_dev.ps1` 与全新项目 `README.md`；
  - 编写 `backend/tests/test_mini_muse_e2e.py` 端到端自动化测试套件（覆盖鉴权、Fernet 加密脱敏、SSRF 拦截、提醒到期调度与补发、L2 审批拦截、主对话消息与空间派生同步全流程）。
- **自测标准**：`pytest` 全绿通过；前后端本地联调与前端生产构建全部通过。

### Step 7｜云服务器切换上线清场指南交付
- **交付内容**：提供针对你 `4C / 3.6GiB` 国内服务器的精确上线命令清单（备份必要配置 → 停掉并清理旧 `cognitive-loop` 容器与旧镜像释放内存硬盘 → 写入 `.env.production` → `docker compose -f docker-compose.prod.yml up -d --build` 启动验证）。

---

## 7. Phase 2 & Phase 3 演进接口预留说明（确保一期不留技术债）

1. **Phase 2（云端沙盒 + PC Companion 联动节点）预留点**：
   - `infra/nginx.conf` 在 Phase 1 即配好 WebSocket `Upgrade` 头，Phase 2 新增 `/api/bridge/ws` 无需再改网关；
   - `tasks` 与 `approvals` 表在 Phase 1 即已就绪，Phase 2 新增“在联动的本地电脑执行命令 / 唤起本地浏览器授权 / 穿透调用本地电脑 Ollama”只需新增一个 `PCBridgeTool` 并标记为 `L2` 审批即可无缝接入现有 Activity 卡片。
2. **Phase 3（Capacitor 原生 App 打包）预留点**：
   - 前端所有 API 基地址支持环境变量 `VITE_API_BASE_URL`（Web PWA 默认相对路径 `""`，打包原生 App 时指向 `https://mordanours.site`），登录态统一走 `Authorization: Bearer <jwt>` 头（不强依赖仅同域可用的 Cookie），未来引入 Capacitor 打包 iOS / HarmonyOS-Android 安装包时前后端代码零返工。
