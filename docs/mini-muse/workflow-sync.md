# 工作流同步备忘：AI 24小时云端工作流 → NotebookMyBuild

> **同步来源**：Antigravity 会话「AI 24小时云端工作流」（`8c53a556-dc59-4bc5-9b98-7a961cae9961`，已按要求删除）  
> **服务器信息来源**：本工作区历史会话「Deploying Grok Bot on Rental Server」（`ccd4f0f6-964b-42f8-88cb-4c33db457da6`，2026-12-20）  
> **同步时间**：2026-12-26  
> **当前工作区**：`e:\NotebookMyBuild`（projectId: `5b8f49c1-1217-4232-9e2a-eda1f91b891c`）

---

## 1. 缘起与核心目标

原会话围绕“如何把 **Muse + Antigravity** 式的 24 小时个人云端工作流，低成本复刻打包成适合国内个人使用的 Mini 版应用（**Personal Mini-Muse**）”展开讨论，最终收敛为将项目**归并至 `NotebookMyBuild`** 并部署到已租用的 1 年云服务器上跑通闭环。

核心价值闭环：
1. **随时输入**：在 iOS 手机 / 华为平板上随口发送生活、学业或科研想法；
2. **24h 云端执行**：云服务器后台持续检索资料、沉淀文档、调度定时任务；
3. **有效闭环与触达**：结果落入持久化云盘，到点通过推送（如飞书）准确触达，跑完一轮即产生真实收益；
4. **按需成长**：需要长期跟进的主题才从主对话中一键派生为独立“空间（Space）”，自动同步上下文。

---

## 2. 已拍板的 4 项核心决策

| 决策项 | 已确认结论 |
| :--- | :--- |
| **1. 部署形态与三端分工** | • **前端交互壳**：iOS 手机 + 华为平板（一期 PWA 网页全屏版，后期用 Capacitor 打包原生 App）<br>• **24h 后台本体**：部署在已租用的 1 年云服务器上（FastAPI + SQLite + 持久化目录 + 调度器 + Sentinel）<br>• **PC 联动节点（二期）**：个人电脑运行轻量联动客户端，开机时可接管本地开发、本地 Ollama 与桌面浏览器登录授权；关机时云服务器继续 24h 兜底 |
| **2. 推送与端形态演进** | • Phase 1 先接入 **飞书** 机器人作为主要锁屏提醒/审批通知通道（可预留 iOS Bark 开关）<br>• 长远目标仍是打包成独立 App，因此前端保持与 Web API 解耦以方便后续 Capacitor 封装 |
| **3. 模型接入协议（BYOK）** | 必须支持三大通用协议适配器，让用户填入自有密钥或本地地址即可使用：<br>1. **OpenAI Compatible**（覆盖 OpenAI / DeepSeek / 通义 / 豆包 / 智谱 / Kimi / 中转站等）<br>2. **Anthropic (Claude)** 协议<br>3. **Local Ollama**（兼容本地 PC / Mac mini / Mac Studio 自部署模型） |
| **4. “主对话”与“空间”交互关系** | **主对话优先 + 空间按需派生（Context Promotion）**：<br>• 日常对话、查资料、设提醒直接在主对话完成，不强制归属空间；<br>• 只有用户明确说要针对某件事开空间时，才创建空间，并把主对话中与该需求相关的历史讨论、资料与提醒一键同步进去。 |

---

## 3. 现有 `NotebookMyBuild` 仓库资产与清理状态

已按确认删除原 `Dynamic Cognitive Loop` 业务代码及本地依赖缓存（`frontend/`、`backend/` 源码与 `.venv`、`README.md`、`start_dev.ps1`），仅保留可直接复用的生产部署底座与被 `.gitignore` 忽略的个人本地数据：

- **保留的服务器与 HTTPS 部署底座（供 Mini-Muse 直接复用）**：
  - `docker-compose.prod.yml`：已定义 `api`（内部 8000 端口）与 `web`（80/443 端口，Let's Encrypt 证书挂载）
  - `infra/nginx.conf`：已配好域名 `mordanours.site` / `www.mordanours.site` 的 HTTPS、`/api/` 反代与前端静态资源缓存规则
  - `.env.production.example`：已有 `JWT_SECRET`、`FERNET_KEY`、`INVITE_CODE` 模板
- **暂留的个人本地数据（未纳入 Git，体积 < 0.25 MB）**：
  - `backend/data/`（旧 SQLite 库与 `llm_settings.json`）及 `vault/`（`investing` 笔记镜像）

---

## 4. 已核实的 1 年云服务器规格（自 2026-12-20 会话找回）

- **CPU**：4 vCPU（`nproc = 4`）
- **内存**：3.6 GiB 物理内存（空载约占用 917 MiB，可用约 2.7 GiB）+ 1.9 GiB Swap
- **磁盘**：`/dev/vda2` 总量 40 GB（当时已用 17 GB / 剩余 21 GB，使用率 45%）
- **机房位置**：国内服务器（直连飞书 / DeepSeek / 通义 / 豆包等接口延迟极低）
- **环境与域名**：Docker / Docker Compose 已就绪，已绑定域名 `mordanours.site` 及 Let's Encrypt HTTPS 证书

> **部署约束提示**：4C4G + 21 GB 剩余磁盘非常适合跑 Mini-Muse 的「FastAPI 网关 + SQLite + 轻量前端 + 飞书推送 + 定时提醒」；在服务器上更新部署时，先执行 `docker compose down` 并清理旧 `cognitive-loop` 容器与镜像，即可直接把服务器内存与磁盘让给 Mini-Muse（Phase 2 若接入无头浏览器沙盒需严格限制单容器内存上限并开启 Docker 日志轮转）。

---

## 5. 下一步开工

已完成 v2 → v3 架构排雷（修正前端选型冲突、公网鉴权缺失、国内联网搜索源、Nginx SSE 缓冲、云端连局域网 Ollama 误区、空间派生后单文件归属、SQLite 单一事实来源、时区与停机补发等 10 项隐患），并将开发工作细化为 10 张 SQLite 表 DDL、9 个分级工具、完整前后端目录契约与 7 步 WBS 开发计划。

> 详细系统排雷清单、完整表结构、接口契约与 7 步开发手册见：[architecture.md](./architecture.md)
