# BangBoom（个人版 24h 云端智慧 AI 管家，原 Personal Mini-Muse）

> **当前版本：`v0.2`（Phase 1 + Phase 2 + Phase A + Phase B + Phase C1 + Phase C2 + 飞书双向私聊机器人已落地）**  
> **定位说明**：当前为**单人自部署版（Single-User Self-Hosted）**——每位使用者在自己的电脑或云服务器上独立运行一份实例，数据、记忆、API Key 与飞书机器人 **100% 物理隔离**。  
> **朋友尝鲜 / 5 分钟上手**：请直接阅读 **[docs/mini-muse/friend-quickstart.md](./docs/mini-muse/friend-quickstart.md)**（含昨晚实测踩过的全部避坑清单）。

以**主对话（Primary Thread）为唯一日常入口**，在网页端、手机 PWA 或 **飞书私聊** 中随时查资料、读链接、唤起长期记忆、沉淀文档、定东八区提醒和 **24 小时自主定时值守**；当某件事值得长期跟进时，按需**一键派生专属「空间（Space）」并生成交互式 HTML 微应用**。

---

## 核心特性总览

- **主对话优先 + 派生空间与交互式微应用**
  - 日常对话无需强绑空间；说一句“给这件事开个空间”即可自动筛选相关上下文、文档与提醒并无损迁移（物理文件只存一份）。
  - 支持在空间内由 AI 构建并经沙箱校验的 **单文件 HTML 微应用**（Anthropic 暖纸极简风 + `window.MuseSpace` 双向数据持久化）。
  - 支持 **零 API 第三方导入（`mini-muse-space-v1`）**：不懂 API 或不想充值的用户，可用豆包 / Kimi 等免费额度按 [规范文档](./docs/mini-muse/space-package-spec.md) 生成空间包后一键导入。
- **24 小时主动值守引擎（Phase C1）**
  - 内置 `scheduled_jobs` 自主定时任务（东八区 5 位 Cron，最短间隔 5 分钟防死循环），到点自主拉起精简 Agent 查资料、写汇总、落盘文档并推送飞书/Bark。
  - 支持 **静默变化监控（`notify_on_change_only`）**（归一化哈希比对，有实质变化才打扰）与 **单次任务硬性 Token 上限**。
- **零内存长期记忆大脑（`profile / persona / memory` + SQLite FTS5）**
  - 三份可读可改的 Markdown 文档：`profile.md`（用户画像）、`persona.md`（管家性格约束）、`memory.md`（全局长期记忆）+ 各空间专属 `memory.md`。
  - 启用 SQLite 原生 **FTS5 全文索引**（CJK 二元组 + 英文分词 + BM25），无需额外向量库，毫秒级召回历史对话、文档、记忆与避坑经验，并在对话压缩时自动去重提炼。
- **智能模型网关与 `search_provider=auto`**
  - 支持 **OpenAI 兼容**（DeepSeek / 通义 / 豆包 / 智谱 / Kimi / 中转站）、**Anthropic Claude**、**本地 Ollama** 三种流式协议与 Tool Calling。
  - 联网搜索默认 **`auto` 自动跟随当前默认模型**（DeepSeek 自动走 `¥5/千次成功请求`、智谱走 `search_std` `¥10/千次`；Ollama 等无内置独立搜索的模型绝不静默跨模型借用 Key，可手动指定搜索源或使用常驻免费的 `web_fetch`）。
- **双层账户与工具联动 + Mini Sentinel L2 安全门禁**
  - **Tier-1 云端连接器（0 MB 浏览器内存）**：内置 **GitHub / Notion / 飞书 / 通用 OAuth 2.1 PKCE (`S256`)**，令牌全程 Fernet 加密，绝不进入模型上下文或日志。
  - **Tier-2 本机隔离浏览器（PC Companion）**：独立 Chrome Profile + Playwright stdio 管道（不暴露公网 CDP 端口），支持 DOM + 按需多模态视觉截图双通道快照（脱敏保护）与可复用 **站点技能卡（`data/skills/*.md`）**、人工接管暂停/恢复；遇到登录、扫码、验证码或支付时诚实挂起交由本人处理，**绝不绕过验证码或风控**。
  - **Mini Sentinel L2**：删除文档、云端沙箱、本机命令、连接器写入与浏览器敏感操作全部强制挂起审批，审批状态与真实执行回执自动回写 AI 上下文（防重复开单）。
- **飞书双向私聊机器人 & 推送闭环**
  - 支持 `POST /api/connectors/feishu/events`（`url_verification` + `Verification Token` + 可选 `X-Lark-Signature` / AES-256-CBC + `event_id` 去重秒级 200 ACK + 严格本人 `open_id` 单人白名单），在手机飞书直接指挥云端主对话。
  - 支持 **飞书机器人** 与 **iOS Bark** 锁屏通知推送；支持 **SFT 轨迹导出**（默认关闭、自动脱敏），方便后续同步 Google Drive 微调专属小模型。

---

## 快速上手（3 种方式）

> 完整图文与实测避坑清单见 **[docs/mini-muse/friend-quickstart.md](./docs/mini-muse/friend-quickstart.md)**。

### 1. Windows 本机一键体验（最推荐朋友试水）

```powershell
git clone https://github.com/mordanours/dynamic-cognitive-loop.git
cd dynamic-cognitive-loop
# 直接双击项目根目录的「启动 BangBoom.bat」，或运行：
.\start_dev.ps1
```

打开浏览器访问 `http://localhost:5173`，本地默认口令 `muse123456`（登录后可在「系统设置」修改）。

### 2. 个人云服务器 24h 部署（适配 4 vCPU / 3.6 GiB RAM / 40 GB SSD）

```bash
# 1) 建议先开 2G Swap（防止前端镜像构建 OOM）
sudo fallocate -l 2G /swapfile && sudo chmod 600 /swapfile && sudo mkswap /swapfile && sudo swapon /swapfile

# 2) 配置 .env.production（chmod 600，填入强随机口令与密钥）并修改 infra/nginx.conf 为你的域名
cp .env.production.example .env.production && chmod 600 .env.production

# 3) 首次签发 Let's Encrypt 证书后，一键部署（自动先做 SQLite WAL 在线备份）
bash -n infra/deploy.sh infra/backup.sh
sudo bash infra/deploy.sh
```

### 3. 日常升级与自动测试

```bash
# 服务器一键热升级（国内节点若 git pull 超时，加上 -c http.version=HTTP/1.1）
git -c http.version=HTTP/1.1 pull origin main && sudo bash infra/deploy.sh
```

```powershell
# 后端全量测试（隔离临时目录，不污染 data/）
cd backend
.\.venv\Scripts\python.exe -m pytest -q

# 前端类型检查与生产构建
cd frontend
npm run build
```

---

## 安全与合规声明

- 本项目当前为 **单人自部署个人版**，**请勿将同一个管理员账号和实例直接共享给多人使用**（会共享隐私记忆、API 额度与审批队列）。
- 生产环境务必设置强 `ADMIN_PASSWORD`、`JWT_SECRET`、`FERNET_KEY`（请离线备份 `FERNET_KEY`），且不要开放 `8000` 端口。
- 严格禁止绕过验证码、反爬风控或未授权会话劫持；计划面向公众多用户开放前，需另行完成多租户隔离与 ICP / PIPL / 等保 2.0 等合规评估。

---

## 文档与反馈索引

- **朋友 5 分钟上手 + 避坑宝典**：[docs/mini-muse/friend-quickstart.md](./docs/mini-muse/friend-quickstart.md)
- **演进路线图（Phase C1–D）**：[docs/mini-muse/roadmap.md](./docs/mini-muse/roadmap.md)
- **生产部署与运维手册**：[docs/mini-muse/deploy-phase-b.md](./docs/mini-muse/deploy-phase-b.md)
- **零 API 空间包规范（`mini-muse-space-v1`）**：[docs/mini-muse/space-package-spec.md](./docs/mini-muse/space-package-spec.md)
- **PC Companion 隔离浏览器说明**：[pc_companion/README.md](./pc_companion/README.md)
- **完整工程详设**：[docs/mini-muse/architecture.md](./docs/mini-muse/architecture.md)
- **Bug 反馈与功能建议**：请前往仓库 [Issues](../../issues/new/choose) 使用内置模板提交（**切勿粘贴任何 API Key / Token / 密码**）。
