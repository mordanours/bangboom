# BangBoom 朋友 5 分钟上手指南 & 避坑宝典

欢迎尝鲜 **BangBoom**（原 Personal Mini-Muse）！这份文档汇总了我们从本地到云服务器完整实测踩过的**每一个真坑**，按步骤走就能一次跑通，不用反复排查。

> **重要提醒（先看这一条）**  
> 当前版本是 **单人自部署版**——**每个人请跑自己独立的一份**（电脑本机或自己的小云服务器），这样你的对话、记忆文档、API Key、飞书机器人和审批队列都完全归你自己，彼此绝对隔离，不会互看隐私或互烧额度。

---

## 先选适合你的玩法

| 玩法 | 适合谁 | 需要什么 | 花费 |
| :--- | :--- | :--- | :--- |
| **玩法 A：Windows 本机一键跑**（最推荐试水） | 想 5 分钟体验全部功能 | Windows 电脑 + DeepSeek Key（或本地 Ollama） | 几乎免费（DeepSeek 测试 < ¥0.1） |
| **玩法 B：零 API 玩空间微应用** | 不懂 API / 不想充钱 | 豆包 / Kimi 免费网页版额度 | **¥0** |
| **玩法 C：个人云服务器 24h 常驻** | 想用手机飞书随时指挥、跑 24h 晨报 | 2C4G / 4C4G Linux 云服务器 + 域名 | 云服务器成本 + 按量 API |

---

## 玩法 A：Windows 本机一键启动（约 5 分钟）

### 第 1 步：克隆仓库并安装环境

准备 **Python 3.11+**、**Node.js 20+**（建议同时有 `npm` 或 `pnpm`），然后：

```powershell
git clone https://github.com/mordanours/dynamic-cognitive-loop.git
cd dynamic-cognitive-loop
```

初次运行需安装依赖（仅一次）：

```powershell
# 后端虚拟环境
cd backend
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e .
cd ..

# 前端依赖
cd frontend
npm install
cd ..
```

### 第 2 步：双击启动

直接双击项目根目录的 **`启动 BangBoom.bat`**（或在 PowerShell 运行 `.\start_dev.ps1`），等几秒会自动打开 `http://localhost:5173`。

- 本地默认登录口令：**`muse123456`**（登录后可在「系统设置」修改）。

### 第 3 步：填入你的模型与搜索

登录后进入左侧 **「系统设置」**：

1. **BYOK 模型服务商**：推荐先填 **DeepSeek**（OpenAI 兼容，Base URL：`https://api.deepseek.com/v1`，模型可填 `deepseek-flash` / `deepseek-chat`），填入你自己的 API Key 后点 **「测试连接」** 并设为默认。
2. **联网搜索（`search_provider`）**：保持默认的 **`auto` 自动跟随当前模型** 即可——
   - DeepSeek 官方搜索仅 **¥5 / 千次成功请求**（失败、超时、无结果不计费），比博查（约 ¥36 / 千次）便宜约 7 倍；
   - 智谱 GLM `search_std` 约 **¥10 / 千次**；
   - 用本地 **Ollama**（如 `qwen3.5:4b`）时，`auto` 模式**不会**自动借用你保存的其他厂商 Key，如需联网搜索可手动切到 `deepseek` 或直接把网页链接丢进聊天框让常驻免费的 `web_fetch` 去读。
3. **每日 Token 预算**：默认 `500,000`，你可以在 `DAILY BUDGET` 卡片里按需调高或调低并点「保存预算」。

---

## 玩法 B：零 API 体验空间微应用（不充钱也能玩）

如果暂时不想申请 API Key，打开 Mini-Muse 后点「导入空间 / 生成规范」，把提示词模板丢给豆包、Kimi 等厂商自带免费额度的模型，让它按 [space-package-spec.md](./space-package-spec.md) 生成单文件 `.html` 或 `.zip` 空间包，再一键拖回 Mini-Muse 即可拥有交互式微应用（支持本地和云端持久化）。

---

## 玩法 C：部署到你自己的 Linux 云服务器（24h 在线 + 飞书私聊）

> 最低推荐规格：**2 vCPU / 4 GiB RAM（或 3.6 GiB）/ 40 GB SSD**，Ubuntu 22.04/24.04，开放 TCP `80` / `443`（**不要开放 `8000`**）。  
> 详细运维、恢复与回滚命令见 [deploy-phase-b.md](./deploy-phase-b.md)。

### 1. 先加 2 GB Swap（防前端构建 OOM）

```bash
sudo fallocate -l 2G /swapfile && sudo chmod 600 /swapfile && sudo mkswap /swapfile && sudo swapon /swapfile
echo '/swapfile none swap sw 0 0' | sudo tee -a /etc/fstab
```

### 2. 拉取代码并改成你自己的域名

```bash
git clone https://github.com/mordanours/dynamic-cognitive-loop.git /opt/mini-muse
cd /opt/mini-muse
# 把 infra/nginx.conf 中的 mordanours.site 替换为你自己的已解析域名！
sed -i 's/mordanours.site/your-domain.example.com/g' infra/nginx.conf
```

### 3. 生成 `.env.production`（权限必须 `600`）

```bash
cp .env.production.example .env.production && chmod 600 .env.production
python3 -c 'import secrets; print("JWT_SECRET=" + secrets.token_hex(32))'
python3 -c 'from cryptography.fernet import Fernet; print("FERNET_KEY=" + Fernet.generate_key().decode())'
# 如宿主机未装 cryptography：
# docker run --rm python:3.12-slim sh -c "pip install -q cryptography && python -c 'from cryptography.fernet import Fernet; print(\"FERNET_KEY=\" + Fernet.generate_key().decode())'"
nano .env.production
```

填入：
- `ADMIN_PASSWORD`：强登录口令
- `JWT_SECRET`：上面生成的 64 位 hex
- `FERNET_KEY`：上面生成的 Fernet 密钥（**务必另外离线备份！丢了就解不开库里加密的 API Key**）
- `APP_PUBLIC_URL=https://your-domain.example.com`

### 4. 签发 SSL 证书 + 一键部署

```bash
sudo mkdir -p /var/www/certbot
sudo certbot certonly --standalone -d your-domain.example.com --agree-tos --no-eff-email -m your-email@example.com
bash -n infra/deploy.sh infra/backup.sh
sudo bash infra/deploy.sh
```

看到 `Personal Mini-Muse Deploy Complete` 和 `HTTPS probe: OK` 就成功上线了！

### 5. 必加两条定时任务（自动续期证书 + 每日安全备份）

```bash
sudo crontab -e
# 每天 03:17 自动续期 TLS 证书并平滑重载 Nginx
17 3 * * * certbot renew --quiet --webroot -w /var/www/certbot --deploy-hook "docker exec mini-muse-web nginx -s reload"
# 每天 03:30 在线备份 SQLite WAL 数据库与文档（自动清理 >14 天旧包，保护 40 GB 磁盘）
30 3 * * * cd /opt/mini-muse && KEEP_DAYS=14 bash infra/backup.sh >> /var/log/mini-muse-backup.log 2>&1
```

---

## 进阶：接入飞书双向私聊机器人（在手机飞书直接指挥管家）

> **顺序非常重要！** 按下面 1 → 2 → 3 走，一次成功。

1. **先在 Mini-Muse 配置连接器**：
   - 登录你的 Mini-Muse →「系统设置 → 云端连接器」→ 添加飞书连接器（填入飞书应用的 `App ID` 与 `App Secret`）并点击「测试」。
2. **再在 Mini-Muse 保存回调鉴权参数**（不先保存的话，飞书校验 URL 会收到 `401`）：
   - 在同一个标签页底部点开 **`FEISHU TWO-WAY DM BOT`**；
   - 填入飞书开放平台后台「事件与回调 → 加密策略」里的 **`Verification Token`**、可选 **`Encrypt Key`**（强烈建议开启），以及**你本人的 `open_id`**（形如 `ou_xxxxxxxxxxxx`）；
   - 点击 **「保存回调配置」**。
3. **最后在飞书开放平台 (`open.feishu.cn`) 完成订阅与发布**：
   - **事件配置** → 请求方式选 **「将事件发送至开发者服务器」** → 请求网址填 `https://your-domain.example.com/api/connectors/feishu/events` 并保存（此时应提示校验成功）；
   - 点击 **「添加事件」** → 添加 **`接收消息`（`im.message.receive_v1`）**；
   - **权限管理** → 申请并确认已生效 **`im:message.p2p_msg:readonly`**（读取单聊消息）和发送消息权限；
   - **版本管理与发布** → **「创建版本并申请线上发布」**（自建应用通常秒过）！

> **怎么知道自己的真实 `open_id`？**  
> 先随便填个占位值保存并发布应用后，去飞书给机器人发一句 `hi`，然后在服务器跑：  
> `sudo docker logs --since 10m mini-muse-api 2>&1 | grep "Rejected Feishu DM"`  
> 日志里打印出的 `ou_...` 就是**你本人的真实 `open_id`**（注意：**不是**机器人自己的 `open_id`，也不是 `user_id`！）。填回去保存即可秒回，不用重启容器。

---

## 进阶：接入本机隔离浏览器（PC Companion）

想让云端管家在你需要时安全查看或操作需登录的网页（支持 DOM + 按需低分辨率视觉截图双通道与 `data/skills/` 站点技能卡，不会上传明文 Cookie、绝不绕过验证码/付款）：

```powershell
pip install -e "./pc_companion[browser]"
playwright install chromium
# 然后去「系统设置 → 本机隔离浏览器（PC Companion）」复制生成的一行启动命令执行即可
```

详见 [pc_companion/README.md](../../pc_companion/README.md)。

---

## 实测避坑清单（今晚全部踩过并已修好）

| 报错 / 现象 | 真正原因 | 一秒解决方法 |
| :--- | :--- | :--- |
| 前端镜像构建卡死 / OOM | 3.6 GiB 内存无 Swap，Vite 构建峰值触顶 | 先按上文开 **2 GB Swap** 再构建 |
| 服务器 `git pull` 超时（`curl 28 github.com:443`） | 国内云节点直连 GitHub HTTP/2 抖动 | 用 `git -c http.version=HTTP/1.1 pull origin main`；仍不通时在本地打 `git bundle` 用 `scp` 传上去再 `git pull ./xxx.bundle main` |
| `bash infra/deploy.sh` 报找不到 `/etc/letsencrypt/...` 或备份 `Permission denied` | 普通用户 `ubuntu` 读不到 `root` 属主的证书目录、`data/db/muse.sqlite` 和 Docker socket | 直接用 **`sudo bash infra/deploy.sh`** |
| 旧版 `backup.sh` 备份完静默退出、容器没重建 | `tar -tzf \| grep -qx` 在 `pipefail` 下触发 `SIGPIPE (141)` | 已在 `df6de08` 彻底修复（先落盘清单再 `grep`），拉最新代码即可 |
| 浏览器提示 `SEC_E_CERT_EXPIRED` | Let's Encrypt 证书 90 天到期未自动续期 | `sudo certbot renew --standalone`（停用 80 端口后）并务必加上文 `03:17` cron |
| 飞书 `url_verification` 过了但发消息没反应 | 漏了 **① 添加 `im.message.receive_v1`、② 开通 `im:message.p2p_msg:readonly`、③ 发布新版本** | 三项补齐并在「版本管理与发布」点发布新版本 |
| 飞书日志提示 `Rejected Feishu DM from non-whitelisted open_id=ou_...` | 白名单留空或填成了机器人的 ID / `user_id` | 把日志里你本人的 `ou_...` 填回 `FEISHU TWO-WAY DM BOT` 保存即可 |
| 飞书发送报 `230001` 参数错，或 AI 以为你没点批准连开多张单 | 纯文本未包 JSON `{"text":...}`、旧版回执未进上下文 | 已在 `7bbf147` 修复（自动包装 + 回执注入 + 同操作 pending 去重），更新到最新代码即可 |
| 飞书里发 `hi`，管家还提之前测试失败的旧事 | 飞书私聊和网页端共用主对话最近 20 条窗口 | 先去网页端「活动与提醒」确认无 pending 审批，再对它说一句“旧测试已解决，翻篇吧” |

---

## 日常一键升级 & 问题反馈

### 以后每发新版本，服务器只需一行：

```bash
cd /opt/mini-muse && git -c http.version=HTTP/1.1 pull origin main && sudo bash infra/deploy.sh
```

> 切记：**永远不要执行 `docker compose down -v` 或 `docker volume prune`**，否则会丢失数据卷。

### 遇到 Bug 或有好点子？

请直接到仓库 **Issues** 点击新建，选择对应的 **Bug 反馈** 或 **功能建议 / 体验对比** 模板填写（**提交前务必删掉任何 API Key、Token、密码和个人 `open_id`**）。
