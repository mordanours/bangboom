# Personal Mini-Muse（个人版 24h 云端数字管家）

> **Phase 1 MVP 已落地** — 基于 `e:\NotebookMyBuild` 升级构建，适配国内网络环境与 `4 vCPU / 3.6 GiB RAM / 40 GB SSD` 云服务器（`https://mordanours.site`）。

以**主对话（Primary Thread）为日常唯一入口**，随时查资料、落盘文档、定东八区定时提醒；当某件事值得长期跟进时，按需**一键派生专属「空间（Space）」并自动同步主对话上下文**。后台 24h 常驻运行在你的云服务器上，手机锁屏断网也不中断任务执行。

---

## 核心特性（Phase 1）

- **主对话优先 + 按需派生空间（Context Promotion）**：日常聊天、调研、提醒无需强绑空间；提出「给这件事开个空间」或点「派生空间」，自动筛选主对话要点、文档与提醒并无损迁移（物理文件只存一份）。
- **跨端响应式 PWA（iOS 手机竖屏 + 华为平板横屏三栏）**：支持 `100dvh` 安全区适配、系统键盘语音听写 + Web Speech API 辅助；前端采用纯静态 SPA（`Vite + React 19 + Tailwind CSS v4`）+ `Bearer JWT`，后期可零重写引入 Capacitor 打包原生 App。
- **BYOK 三大通用模型协议网关**：内置 **OpenAI 兼容**（DeepSeek / 通义 / 豆包 / 智谱 / Kimi / 中转站）、**Anthropic Claude**、**Ollama（云端可达隧道地址）** 三种流式协议与 Tool Calling 适配器，配每日 Token 防烧钱上限与单轮工具步数上限。
- **国内直连联网检索 + 防 SSRF 抓取**：内置 **博查（Bocha）/ Tavily / 自建 SearXNG** 搜索适配器 + 轻量网页正文提纯（拦截内网、回环与云元数据 IP）。
- **持久化定时提醒与飞书/Bark 推送**：全栈锁定 `Asia/Shanghai` 东八区，SQLite 15 秒轮询触发，支持 5 位 Cron、停机 12 小时内自动补发；支持 **飞书群机器人签名卡片** 与 **iOS Bark** 推送。
- **单人安全鉴权与 Mini Sentinel 门禁**：全量保护 `/api/*`（管理员口令 + 30 天 JWT + IP 登录防爆破限流），密钥经 `Fernet` 加密落库且接口一律脱敏；模型发起的 `delete_artifact`（L2）强制挂起审批，手机确认后才真正删除。

---

## 本地快速启动（Windows）

```powershell
# 一键同时拉起后端 (http://127.0.0.1:8000) 与前端 (http://localhost:5173)
.\start_dev.ps1
```

本地默认开发口令：`muse123456`（登录后可在「系统设置」中修改；生产环境必须通过 `.env.production` 设置强口令 `ADMIN_PASSWORD`）。

---

## 外部配置指南（登录后在「系统设置」完成）

1. **BYOK 模型服务商**：填入 DeepSeek / OpenAI 兼容 / Claude / 可达 Ollama 的 Base URL、模型名与 API Key，点击 **「测试连接」** 查看真实延迟与回复。
   - *说明*：后端部署在公网云服务器时，Phase 1 的 Ollama 地址需为云服务器网络可达地址（如 Tailscale/FRP/带鉴权反代）；免组网直连个人电脑 Ollama 将在 Phase 2 **PC Companion** 联动桥开放。
2. **联网搜索**：选择 **博查 Bocha（国内直连推荐）** 或 Tavily / 自建 SearXNG 并填入密钥。
3. **推送通道**：
   - **飞书群机器人**：新建内部群 → 添加「自定义机器人」→ 复制 Webhook URL（如开启「签名校验」一并填入密钥）。
   - **iOS Bark**：安装 Bark App，复制形如 `https://api.day.app/<你的Key>` 的推送地址填入即可收到锁屏弹窗。
   - 完成后点击 **「测试推送」** 立即验证。

---

## 自动化测试

```powershell
# 后端单元测试 + E2E（隔离临时数据目录，不污染本地 data/）
cd backend
.\.venv\Scripts\python.exe -m pytest -v

# 前端类型检查与生产构建
cd frontend
pnpm build
```

---

## 4C / 3.6GiB 国内服务器（`mordanours.site`）切换上线清场清单

> **重要**：切换前请保留宿主机上的 `/etc/letsencrypt` 与 `/var/www/certbot` 目录，切勿删除 SSL 证书！

### 1. 停掉并清理旧站 `cognitive-loop` 容器与镜像（释放内存和磁盘）

```bash
cd /path/to/NotebookMyBuild   # 进入服务器上的项目目录

# 停止并移除旧容器（不删 SSL 证书目录）
docker compose -f docker-compose.prod.yml down --remove-orphans
docker rm -f cognitive-loop-api cognitive-loop-web 2>/dev/null || true

# 清理不再使用的旧镜像与构建缓存（释放数 GB 空间）
docker image prune -af
docker builder prune -f
df -h / && free -h
```

### 2. 拉取最新代码并生成 `.env.production`

```bash
git pull origin main

cp .env.production.example .env.production
# 生成强随机密钥（填入 .env.production 并修改 ADMIN_PASSWORD）
python3 -c 'import secrets; print("JWT_SECRET=" + secrets.token_hex(32))'
python3 -c 'import base64,os; print("FERNET_KEY=" + base64.urlsafe_b64encode(os.urandom(32)).decode())'
nano .env.production
chmod 600 .env.production
```

### 3. 构建并启动 Mini-Muse（已限制内存上限与日志轮转）

```bash
docker compose -f docker-compose.prod.yml up -d --build

# 查看容器状态与内存占用
docker compose -f docker-compose.prod.yml ps
docker stats --no-stream
```

### 4. 上线自检

```bash
curl -sS https://mordanours.site/api/health
```

返回 `{"ok":true,"service":"mini-muse-api","timezone":"Asia/Shanghai",...}` 即部署成功。  
用 iPhone Safari / 华为平板浏览器打开 `https://mordanours.site` → 登录后点击「添加到主屏幕」，即可作为全屏 PWA 使用。

---

## 目录与文档索引

- 完整工程详设（v3）：[docs/mini-muse/architecture.md](./docs/mini-muse/architecture.md)
- 上下文与服务器规格备忘：[docs/mini-muse/workflow-sync.md](./docs/mini-muse/workflow-sync.md)
- 生产 Nginx（含 SSE 零缓冲 + WebSocket Upgrade 预留）：[infra/nginx.conf](./infra/nginx.conf)
- 生产编排（含内存限制与日志轮转）：[docker-compose.prod.yml](./docker-compose.prod.yml)
