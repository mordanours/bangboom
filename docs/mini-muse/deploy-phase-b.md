# Phase B 生产部署与运维手册（`mordanours.site`）

> 适用目标：**4 vCPU / 3.6 GiB RAM / 40 GB SSD** 国内云服务器（`https://mordanours.site`）。  
> 架构红线：**云端零无头浏览器容器**；云端仅跑 `mini-muse-api`（FastAPI + SQLite WAL + Tier-1 云端连接器）与 `mini-muse-web`（Nginx + 静态前端）。本机隔离浏览器能力全部由 Tier-2 PC Companion 通过出站加密 `wss://` 隧道回连。

---

## 1. 服务器规格确认与前置条件

| 项目 | 预算 / 要求 | 说明 |
| :--- | :--- | :--- |
| CPU / 内存 / 磁盘 | 4 vCPU / 3.6 GiB RAM / 40 GB SSD | 实测可用主机规格 |
| `mini-muse-api` | `mem_limit: 1024m` | 不含 Playwright/Chromium，满足 FastAPI + SQLite + 连接器 |
| `mini-muse-web` | `mem_limit: 256m` | Nginx 1.27 Alpine，仅托管静态资源与反代 |
| 合计容器上限 / 系统余量 | `1280 MiB` / 约 `1.7–2.0 GiB` | 留给内核、Docker、页缓存与 SSH |
| 日志轮转上限 | 单容器 `10m x 3`（合计 ≤ 60 MB） | 避免撑爆 40 GB SSD |
| 必备软件 | Docker Engine + Compose v2 (`docker compose`)、`python3`、`certbot`、`git` | 开放入站 TCP `80` / `443`；**不要开放 `8000`** |
| DNS 解析 | `mordanours.site` 与 `www.mordanours.site` A 记录指向服务器公网 IP | 若暂未解析 `www`，签证书与 `nginx.conf` 仅保留主域名 |

> **强烈建议添加 2 GB Swap（保护前端镜像构建）**  
> `frontend/Dockerfile` 当前设置了 `NODE_OPTIONS="--max-old-space-size=1536"`。在 3.6 GiB 无 swap 主机上边跑线上容器边执行 `docker compose up -d --build` 时，Vite 构建可能触发 OOM。首次部署前执行：
>
> ```bash
> sudo fallocate -l 2G /swapfile
> sudo chmod 600 /swapfile
> sudo mkswap /swapfile
> sudo swapon /swapfile
> echo '/swapfile none swap sw 0 0' | sudo tee -a /etc/fstab
> ```

---

## 2. 配置 `.env.production` 与生成密钥

```bash
cd /opt/mini-muse   # 替换为你的仓库实际路径
cp .env.production.example .env.production
chmod 600 .env.production
```

用 Python 生成强随机密钥（**不要保留任何 `CHANGE_ME` 占位符**）：

```bash
# 1) JWT_SECRET (64 位十六进制随机串)
python3 -c "import secrets; print(secrets.token_hex(32))"

# 2) FERNET_KEY (合法 Fernet base64 密钥；加密保存 API Key / OAuth Token / Bridge Token)
python3 -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
```

如果宿主机未安装 `cryptography`，也可直接用 OpenSSL 生成 32 字节 URL-safe Base64（与 Fernet 格式等价）或通过容器生成：

```bash
docker run --rm python:3.12-slim sh -c "pip install -q cryptography && python -c 'from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())'"
```

编辑 `.env.production`，填入：

- `ADMIN_PASSWORD`：强管理员登录口令
- `JWT_SECRET`：上面生成的 64 位 hex 字符串
- `FERNET_KEY`：上面生成的 Fernet Base64 密钥（**务必另行离线备份；丢失后 SQLite 中已加密的凭据无法解密**）
- `APP_PUBLIC_URL=https://mordanours.site`
- `OLLAMA_BASE_URL`：**保持注释状态**（云服务器无 GPU，Ollama 建议留在本地 PC Companion 运行，避免拖垮 3.6 GiB 内存）

> 安全提醒：`.env.production` 权限必须为 `600`，且已被 `.gitignore` 忽略，禁止提交到 Git。

---

## 3. 签发 TLS 证书（Let's Encrypt / certbot）

`infra/nginx.conf` 直接引用 `/etc/letsencrypt/live/mordanours.site/{fullchain,privkey}.pem`。首次部署前若无证书，容器会因缺少证书启动失败（`infra/deploy.sh` 也会提前拦截并提示）。

### 3.1 首次签发（服务器 80 端口空闲时）

```bash
sudo mkdir -p /var/www/certbot
sudo certbot certonly --standalone \
  -d mordanours.site -d www.mordanours.site \
  --agree-tos --no-eff-email -m your-email@example.com
```

### 3.2 自动续期（部署完成后配置）

证书每 90 天到期，使用 webroot 续期并在续期后平滑重载 Nginx（不中断容器）：

```bash
sudo crontab -e
# 每天凌晨 03:17 检查续期，续期成功才重载 mini-muse-web
17 3 * * * certbot renew --quiet --webroot -w /var/www/certbot --deploy-hook "docker exec mini-muse-web nginx -s reload"
```

---

## 4. 首次部署与日常更新

```bash
cd /opt/mini-muse
chmod +x infra/deploy.sh infra/backup.sh
bash infra/deploy.sh
```

`infra/deploy.sh` 会按顺序执行：

1. 检查 `docker`、`docker compose`、`awk`、`df` 等依赖与 `docker-compose.prod.yml`；
2. 校验 `.env.production` 存在、权限建议、无 `CHANGE_ME` 占位符且 4 个核心变量非空（不打印任何密钥值）；
3. 检查磁盘剩余空间 `>= 3 GB`，检测可用内存与 swap（低于 1800 MiB 或无 swap 时打印 OOM 预警）；
4. 检查 `infra/nginx.conf` 引用的 TLS 证书与私钥文件可读；
5. 确保 `data/{db,memory,files/general,files/spaces}` 存在（**绝不清空 `data/`**）；
6. 若 `data/db/muse.sqlite` 已存在，自动调用 `infra/backup.sh` 执行在线 WAL 安全备份；
7. 校验 Compose 配置并执行 `docker compose -f docker-compose.prod.yml up -d --build`（**绝不执行 `down -v` 或清理数据卷**）；
8. 轮询 `mini-muse-api` 容器内 `http://127.0.0.1:8000/api/health`（最长 60s），确认 `mini-muse-web` 为 `running`，并探测本机 HTTPS 反代（`--resolve` 绑定 `127.0.0.1`）；
9. 输出服务状态、回调地址、WebSocket 地址与回滚提示。

> **Dockerfile 审计备注（仅记录，未改动 Dockerfile）**  
> - `backend/Dockerfile`：运行用户为 `root`（适配 bind mount）；依赖与 `pyproject.toml` 重复列写；`CMD` 未传 `--proxy-headers`（`security.py` 已显式读取 `X-Real-IP`/`X-Forwarded-For`，若后续需 `request.url.scheme` 自动识别建议补充）；未装 `pypdf`（`web_fetch` 遇 PDF 会诚实返回 `binary_or_pdf` 提示）；无内置 Playwright。  
> - `frontend/Dockerfile`：`NODE_OPTIONS="--max-old-space-size=1536"` 建议配合 2 GB swap；`corepack` 构建时需访问 npmjs/pnpm 源，国内主机若拉取缓慢可在构建环境配置镜像代理。

---

## 5. 部署后冒烟测试清单

1. **基础健康与 HTTPS**
   - `curl -fsS https://mordanours.site/api/health` 返回 `{"ok": true, "service": "mini-muse-api", "timezone": "Asia/Shanghai", ...}`。
   - `docker ps` 确认 `mini-muse-api` 为 `(healthy)`、`mini-muse-web` 为 `Up`。
   - 浏览器访问 `https://mordanours.site`，确认 HTTP 自动 301 跳转 HTTPS、HSTS 生效、无证书告警。
2. **管理员登录与安全基线**
   - 用 `.env.production` 中的 `ADMIN_PASSWORD` 登录；确认页面**不再出现**默认口令告警。
   - 确认外部访问 `http://<服务器IP>:8000/api/health` 不可达（仅容器内网暴露）。
3. **主对话 SSE 流式与 `search_provider=auto` 检查**
   - 打开「系统设置」，确认 `search_provider` 为 `auto`；若未填搜索 API Key，发送一条含公开文章链接的消息，验证可触发零 Key `web_fetch` 正常返回，且消息流逐字输出无明显缓冲卡顿。
   - 检查「画像 / 人设 / 记忆」三个标签页可正常读写 `data/memory/*.md`。
4. **Tier-1 云端连接器（GitHub / Notion / Feishu）与 OAuth 回调**
   - 在「系统设置 → 云端连接器（OAuth / API）」中添加至少一个测试连接器（例如 GitHub PAT 或 Notion Token），点击「测试」确认状态变为 `connected`，且界面仅展示掩码 Token（绝不回显明文）。
   - 如使用 OAuth 2.1 / PKCE（GitHub OAuth App / Notion Integration / Generic OAuth2），在第三方平台将 Callback/Redirect URL 配置为：
     ```text
     https://mordanours.site/api/connectors/oauth/callback
     ```
   - 确认该回调响应头包含 `Cache-Control: no-store` 与 `Referrer-Policy: no-referrer`（已在 `infra/nginx.conf` 配置）。
   - 触发一次连接器写操作（如 `create_issue`），确认进入 Mini Sentinel L2 审批队列而不是直接执行。
5. **Tier-2 PC Companion 远程 `wss://` 配对与隔离浏览器**
   - 在「系统设置 → 本机隔离浏览器（PC Companion）」生成/旋转配对 Token。
   - 在个人电脑安装并启动（详见 `pc_companion/README.md`）：
     ```bash
     pip install -e "./pc_companion[browser]" && playwright install chromium
     muse-companion --server wss://mordanours.site/api/bridge/ws --token <YOUR_TOKEN> --allow-browser
     ```
   - 确认 Web 端状态变为已连接，且能力标签包含 `browser_isolated` / `browser_takeover`。
   - 保持连接空闲超过 5 分钟，确认未被 Nginx 断开（`/api/bridge/ws` 已配置 `proxy_read_timeout 3600s`）。
   - 访问需登录或含验证码页面时，确认云端返回 `needs_human_takeover: true`，不会试图绕过验证码或上传明文 Cookie。

---

## 6. 定时备份、恢复与回滚

### 6.1 每日在线安全备份（cron）

`infra/backup.sh` 使用 Python `sqlite3.Connection.backup()` 对运行中的 SQLite WAL 数据库执行在线一致性快照（**严禁直接 `cp` 正在写入的 WAL 数据库**），并运行 `PRAGMA integrity_check` 与 `tar -tzf` 完整性校验，打包 `muse.sqlite`（以及若存在的 `.fernet_key` / `.jwt_secret`）、`data/memory/`、`data/files/` 至 `backups/mini-muse-YYYYMMDD-HHMMSS.tar.gz`，自动清理超过 `KEEP_DAYS=14` 天的旧备份以保护 40 GB SSD。

```bash
sudo crontab -e
# 每天凌晨 03:30 CST 执行备份，日志写入 /var/log/mini-muse-backup.log
30 3 * * * cd /opt/mini-muse && KEEP_DAYS=14 bash infra/backup.sh >> /var/log/mini-muse-backup.log 2>&1
```

手动立即备份并查看产物：

```bash
bash infra/backup.sh
ls -lh backups/
```

> 建议定期把 `backups/*.tar.gz` 与 `.env.production` **加密同步到服务器外**（异地对象存储或个人电脑离线盘），防止单机磁盘故障。备份包权限为 `600`，`backups/` 目录权限为 `700`。

### 6.2 数据恢复步骤

```bash
cd /opt/mini-muse

# 1) 先校验目标备份包完整性
tar -tzf backups/mini-muse-YYYYMMDD-HHMMSS.tar.gz | head

# 2) 仅停止 api（切勿加 -v！）
docker compose -f docker-compose.prod.yml stop api

# 3) 备份当前现场以防误操作
mv data "data.before-restore.$(date +%Y%m%d-%H%M%S)"

# 4) 解压备份（归档顶层即为 data/）
tar -xzf backups/mini-muse-YYYYMMDD-HHMMSS.tar.gz -C .
chmod 700 data/db

# 5) 启动并观察健康检查
docker compose -f docker-compose.prod.yml up -d api
docker exec mini-muse-api python -c "import urllib.request; print(urllib.request.urlopen('http://127.0.0.1:8000/api/health', timeout=3).read().decode())"
```

### 6.3 代码回滚步骤

> **铁律：永远不要执行 `docker compose down -v` 或 `docker volume prune`！**

```bash
cd /opt/mini-muse
git log -n 5 --oneline
git checkout <previous-commit>
docker compose -f docker-compose.prod.yml up -d --build
```

若本次发布包含数据库结构不兼容变更，先按 **6.2** 恢复部署前自动生成的备份包，再启动旧版本镜像。

---

## 7. 安全与合规边界

- **严禁云端无头浏览器与反爬绕过**：生产容器不安装 Playwright/Chromium；`web_fetch` 遵守 SSRF 私网/元数据拦截（`100.100.100.200`、`169.254.169.254`、RFC1918 等），不破解/点击/等待任何验证码、Cloudflare Turnstile、滑块或登录墙，遇阻如实报告。
- **本机隔离浏览器边界**：PC Companion 仅使用独立目录 `~/.mini-muse/browser-profile`（绝不挂载日常浏览器配置）；本地调试仅限 `127.0.0.1` 回环；密码、OTP、Cookie 与支付操作均在用户本机人工完成，**云端不保存明文 Cookie 或密码**；敏感操作强制走 Mini Sentinel L2 审批。
- **面向公众/多用户开放前的国内合规评估**：当前架构定位为**单用户个人版**。若未来计划对外开放注册或面向多用户商用，上线前必须另行评估并完成：
  1. **ICP 备案**（及必要时的公安联网备案）；
  2. **个人信息保护法（PIPL）**：隐私政策、明示同意、数据导出与删除接口、跨境传输评估（若调用境外 LLM/OAuth API）；
  3. **网络安全等级保护 2.0（MLPS 2.0）**：多租户隔离、审计日志留存（≥ 6 个月）、非 root 容器、独立密钥托管（KMS）、定期漏洞扫描与渗透测试；
  4. **生成式 AI 服务与第三方 API 服务条款**：确认所接入的模型与搜索源符合业务地区及商业授权条款。
