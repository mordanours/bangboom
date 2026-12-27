# Mini-Muse PC Companion（个人电脑联动守护进程）

`pc_companion` 是运行在你个人 **Windows PC** 或 **Mac mini** 上的轻量反向隧道守护进程。  
它主动通过加密 WebSocket（`wss://mordanours.site/api/bridge/ws`）连向云端 Mini-Muse 网关，无需家庭公网 IP、Tailscale 或 FRP 即可让云端安全地：

1. **穿透调用本机 Ollama**（在 Mini-Muse 设置中将 Ollama Provider 的 `Base URL` 设为 `bridge://ollama`）。
2. **受控工作区命令执行**（需显式开启 `--allow-shell`，并受 `--workspace` 目录沙箱与云端 Mini Sentinel L2 审批双重保护）。
3. **Tier-2 隔离浏览器协同与人工接管**（需显式开启 `--allow-browser`）：使用独立浏览器 Profile 运行可见 Chromium，支持网页打开、脱敏快照、受控操作与暂停/恢复人工接管；未安装 Playwright 时自动诚实回退为 `system_fallback`（仅用系统默认浏览器打开网址）。

---

## 第一步：在 Mini-Muse 网页端生成配对 Token

1. 登录你的 Mini-Muse（`https://mordanours.site` 或本地开发环境）。
2. 打开 **系统设置 → PC Companion 个人电脑联动桥**。
3. 点击 **生成 / 重置配对 Token**，复制生成的 `muse_pc_...` Token（仅在生成当次完整显示）。

---

## 第二步：安装依赖（Python >= 3.11）

### 基础安装（Ollama 穿透 + 工作区命令 + `system_fallback` 打开网页）

#### Windows（PowerShell）

```powershell
# 在仓库根目录执行
pip install -e ./pc_companion
```

#### macOS / Linux

```bash
# 在仓库根目录执行
pip install -e ./pc_companion
```

### 可选：安装 Tier-2 隔离浏览器依赖（Playwright + Chromium）

如需要完整的 `browser_isolated` / `browser_snapshot` / `browser_act` / `browser_takeover` 能力，请安装可选依赖 `[browser]` 并下载 Chromium：

#### Windows（PowerShell）

```powershell
pip install -e "./pc_companion[browser]"
playwright install chromium
```

#### macOS / Linux

```bash
pip install -e "./pc_companion[browser]"
playwright install chromium
```

> 也可以在 `pc_companion` 目录内使用 `uv sync`（或 `uv sync --extra browser && uv run playwright install chromium`）。

---

## 第三步：启动守护进程

### Windows（PowerShell）

连接线上云服务器（默认 `wss://mordanours.site/api/bridge/ws`）：

```powershell
muse-companion `
  --token "muse_pc_你的Token" `
  --workspace "E:\MyWorkspace" `
  --browser-profile-dir "$HOME\.mini-muse\browser-profile" `
  --allow-shell `
  --allow-browser
```

本地开发调试（连接本机后端 `127.0.0.1:8000`）：

```powershell
muse-companion `
  --server "ws://127.0.0.1:8000/api/bridge/ws" `
  --token "muse_pc_你的Token" `
  --workspace "E:\MyWorkspace" `
  --allow-shell `
  --allow-browser
```

### Mac mini（macOS Terminal）

```bash
muse-companion \
  --token "muse_pc_你的Token" \
  --device-name "Mac-mini" \
  --workspace "$HOME/MuseWorkspace" \
  --ollama-url "http://127.0.0.1:11434" \
  --browser-profile-dir "$HOME/.mini-muse/browser-profile" \
  --allow-shell \
  --allow-browser
```

> **提示（Mac mini 常驻后台）**：可将 Token 写入环境变量 `MUSE_BRIDGE_TOKEN`，搭配 `nohup`、`tmux` 或 `launchd` 后台保活；断网或休眠唤醒后会自动指数退避重连。

---

## 第四步：人工接管（Takeover）工作流

当网页遇到登录墙、扫码登录、短信验证码、2FA、Cloudflare Turnstile / CAPTCHA / 滑块验证或支付确认时：

1. Companion **不会**尝试自动破解、点击绕过或等待跳过验证，而是诚实返回 `needs_human_takeover: true` 与 `takeover_reason`。
2. 管家可调用 `browser_takeover(mode="pause")` 进入人工接管模式（此时 Companion 会拒绝**所有** `browser_act` 调用）。
3. 你在本机弹出的**独立隔离 Chromium 窗口**中手动完成登录、扫码、验证码或支付。
4. 完成后调用 `browser_takeover(mode="resume")` 恢复自动化控制，再执行后续快照与受控操作。

---

## 第五步：穿透使用本地 Ollama

1. 确保本机 Ollama 已启动（默认监听 `http://127.0.0.1:11434`）。
2. 在 Mini-Muse **系统设置 → 模型服务商（BYOK）** 中新增或编辑 Ollama Provider：
   - **协议**：`ollama`
   - **Base URL**：填写 `bridge://ollama`（或 `pc-companion://ollama`）
   - **Fast / Strong Model**：填写你本机已 `ollama pull` 的模型名（如 `qwen2.5:7b`、`qwen2.5:14b`）
3. 点击 **测试连通性**，请求会通过 WebSocket 隧道直达你的电脑并流式回传结果；若电脑关机，云端会给出明确的中文离线提示，主服务仍可正常使用云端模型。

---

## 安全与合规边界

- **独立隔离 Profile**：默认使用 `~/.mini-muse/browser-profile`（可通过 `--browser-profile-dir` / `MUSE_BROWSER_PROFILE_DIR` 修改），并显式拒绝挂载日常默认 Chrome / Edge / Brave / Chromium / Firefox / Safari 用户目录。
- **零公网/局域网调试端口**：Playwright 默认通过本地内部管道通信，不绑定 `0.0.0.0` 调试端口，避免局域网未授权接管风险（规避 CVE-2026-28458 同类暴露）。
- **零凭据上传**：Companion 永不读取或向云端回传 Cookie、明文密码、`Authorization` 请求头或 `storageState`；网页快照会自动脱敏 `input[type=password]`、OTP 验证码与银行卡字段值，并过滤常见内联敏感信息。
- **敏感操作审批门**：`browser_act` 在匹配到密码、OTP/验证码、支付/付款/结算、下单/提交订单、删除等敏感目标时，未显式传入 `approved=true` 会一律拒绝并要求审批；处于人工接管模式（`takeover_active=true`）时拒绝所有 `browser_act` 调用。
- **仅允许 `http://` / `https://`**：`open_browser_url`、`browser_open_url` 与 `browser_act(action="navigate")` 均拒绝 `file://`、`javascript:`、`chrome://` 等危险协议。
- **不绕过人机验证**：不包含任何验证码破解、Turnstile 绕过或反检测指纹伪装逻辑。

---

## 常用参数与能力说明

| 参数 | 环境变量 | 默认值 | 说明 |
| --- | --- | --- | --- |
| `--token` | `MUSE_BRIDGE_TOKEN` | 必填 | 配对密钥，建议定期在设置页轮换 |
| `--server` | `MUSE_BRIDGE_SERVER` | `wss://mordanours.site/api/bridge/ws` | 云端网关 WebSocket 地址 |
| `--ollama-url` | `MUSE_OLLAMA_URL` | `http://127.0.0.1:11434` | 本机 Ollama 地址（仅限回环地址） |
| `--workspace` | `MUSE_WORKSPACE` | 当前目录 | 命令执行沙箱目录，越界路径会被拒绝 |
| `--device-name` | `MUSE_DEVICE_NAME` | 本机主机名 | 网页端在线状态展示名 |
| `--browser-profile-dir` | `MUSE_BROWSER_PROFILE_DIR` | `~/.mini-muse/browser-profile` | 独立隔离浏览器 Profile 目录 |
| `--allow-shell` | — | 关闭 | 显式允许 `run_command` |
| `--allow-browser` | — | 关闭 | 显式允许 `open_browser_url` 及 `browser_isolated` / `browser_snapshot` / `browser_act` / `browser_takeover` |
| `--heartbeat-interval` | — | `20` | 心跳保活秒数 |

开启 `--allow-browser` 后向云端声明的 RPC 能力：

- `open_browser_url`（兼容旧版，使用系统默认浏览器打开 `http/https` 网址）
- `browser_open_url`（优先隔离 Playwright，未安装时诚实回退 `system_fallback`）
- `browser_status`（返回 `playwright` / `system_fallback` / `disabled` 与标签页、`takeover_active`）
- `browser_snapshot`（返回脱敏页面文本、最多 60 个可交互元素 ref 与人机验证检测结果）
- `browser_act`（支持 `click` / `fill` / `select` / `scroll` / `back` / `navigate`）
- `browser_takeover`（支持 `pause` / `resume` 人工接管状态切换）
