# Phase D-Lite 线上部署交接清单（`mordanours.site`）

> 适用仓库：`https://github.com/mordanours/bangboom.git`（原 `dynamic-cognitive-loop.git` 自动跳转）  
> 目标服务器：`ubuntu@VM-4-17-ubuntu:/srv/cognitive-loop`（4 vCPU / 3.6 GiB RAM / 40 GB SSD）  
> 当前版本变更：**PR #1（Phase C2 视觉快照 + 站点技能卡 + 品牌更名 BangBoom）** + **文档与反馈模板（`4db5319`）** + **Phase D-Lite 邀请码制多租户账号系统（8 层隔离）**

---

## 1. 部署前红线与兼容性说明

- **严禁**执行 `docker compose down -v` 或 `docker volume prune`。
- **现有数据 100% 兼容**：`init_db()` 会在启动时幂等迁移旧库，把所有既有记录归属到 `usr_admin`；管理员仍可留空用户名、仅用 `.env.production` 中的 `ADMIN_PASSWORD` 登录。
- **磁盘布局**：
  - `usr_admin`：`data/{memory,files,sft_logs}`（保持不变）
  - 邀请注册的好友：`data/users/<uid>/{memory,files,sft}`（`infra/deploy.sh` 与 `infra/backup.sh` 已同步覆盖 `data/users`）
- **飞书双向机器人**：管理员原回调地址 `POST /api/connectors/feishu/events` 与环境变量兜底保持不变（仅限 `usr_admin`）；其他用户使用独立回调 `POST /api/connectors/feishu/{target_user_id}/events`，不会继承管理员环境变量。

---

## 2. 服务器部署命令（一步执行）

```bash
cd /srv/cognitive-loop
git rev-parse --short HEAD   # 记录回滚 commit
git -c http.version=HTTP/1.1 pull origin main
bash -n infra/deploy.sh infra/backup.sh
sudo bash infra/deploy.sh
```

> 说明：
> - 若服务器直连 GitHub 超时，保持使用 `-c http.version=HTTP/1.1`。
> - `infra/deploy.sh` 需要 `sudo` 读取 root 权限的 Let's Encrypt 证书与 `data/db/muse.sqlite`，它会自动先调用 `infra/backup.sh` 做 SQLite 在线 WAL 备份（含 `integrity_check`）与 `data/{memory,files,users}` 打包，再执行 `docker compose -f docker-compose.prod.yml up -d --build` 并探测健康状态。

---

## 3. 部署后冒烟检查清单

```bash
# 1) 基础健康与鉴权接口
curl -fsS https://mordanours.site/api/health
curl -fsS https://mordanours.site/api/auth/status

# 2) 未登录访问受保护接口必须返回 401
for path in /api/spaces /api/jobs /api/activity /api/connectors /api/auth/me /api/auth/invites /api/auth/users; do
  code=$(curl -s -o /dev/null -w "%{http_code}" "https://mordanours.site${path}")
  echo "$path -> $code"
done

# 3) 查看迁移与启动日志（确认无 traceback / ForeignKey error）
sudo docker logs --since 5m mini-muse-api | tail -n 50
```

人工网页验收（浏览器打开 `https://mordanours.site`）：
1. 用原管理员密码登录（用户名留空），确认历史主对话、空间、微应用、提醒、设置、连接器全部完好。
2. 打开「系统设置」→ **INVITE CODES & USERS**：确认仅管理员可见，生成 1 个一次性测试邀请码，复制 `?invite=` 链接在无痕窗口注册测试账号并确认看不到管理员任何空间/文档/设置/连接器。
3. 管理员在后台禁用该测试账号，确认其无法继续调用接口或登录（若连着 PC Companion WS 会立即断连）；验收后保持禁用即可。

---

## 4. 回滚方式

1. **代码回滚**：`git checkout <previous-commit> && sudo docker compose -f docker-compose.prod.yml up -d --build`
2. **数据恢复**：`sudo docker compose -f docker-compose.prod.yml stop api` → 从 `backups/mini-muse-*.tar.gz` 恢复 `./data`（详见 [deploy-phase-b.md](./deploy-phase-b.md)）→ 启动 `api`。

---

## 5. 可选后续整理

- 本地仓库 `origin` 建议指向 `https://github.com/mordanours/bangboom.git`（服务器上如需也可执行 `git remote set-url origin https://github.com/mordanours/bangboom.git`）。
- 已知轻微非阻塞文案：`frontend/src/components/SettingsPanel.tsx` 的 SFT 说明仍写着 `data/sft_logs/YYYY-MM-DD.jsonl`（非管理员实际路径为 `data/users/<uid>/sft/`）。
