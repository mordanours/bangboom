# Personal Mini-Muse 演进路线图（迈向 24h 贴身智慧 AI 管家与出海竞争 Muse）

> 当前基线：`v0.2`（Phase 1 + Phase 2 + Phase A + Phase B）已上线运行于 `https://mordanours.site`（`4 vCPU / 3.6 GiB RAM / 40 GB SSD`），完成主对话优先 + 派生空间微应用 + `profile/persona/memory` 三文档 + `search_provider=auto` + Tier-1 云端连接器（GitHub/Notion/飞书/OAuth 2.1 PKCE）+ Tier-2 本机隔离浏览器（PC Companion + Sentinel L2）。

---

## 总体阶段规划

| 阶段 | 核心跃迁 | 解决的核心痛点 | 资源 / 成本边界 |
| :--- | :--- | :--- | :--- |
| **Phase C1（当前执行）** | **24h 主动值守引擎 + 长期记忆大脑** | 只有静态闹钟无自主巡检；记忆静态截断、无法跨月全库召回 | **0 额外内存**（SQLite FTS5 + 现有 `1024m` `api` 容器） |
| **Phase C2** | **真实网页代办「最后一公里」打磨** | 电商/后台页多为图标/图片，纯 DOM 易误判；PC Companion 需手动起终端 | 本机算力，**0 云端浏览器开销** |
| **Phase C3** | **超越 Muse 的「活微应用」与移动端极速闭环** | 微应用静态单次生成、偶发小错；手机通知点入未直达审批/空间 | **0 额外内存**（后端自检微修 + PWA/iOS 捷径） |
| **Phase D（产品化/出海）** | **SFT 专属小模型飞轮 + 多租户商用 + 国际化** | 降低大众使用门槛与单用户成本，满足国内外合规与多用户云端浏览器 | 需独立 `>=8 GB` 节点 + ICP/PIPL/等保合规 |

---

## Phase C1：24h 主动值守与长期记忆大脑

1. **自主定时任务引擎（Autonomous Cron Jobs / Watchers）**
   - `scheduled_jobs` 数据表 + `backend/app/services/scheduled_jobs.py` + `/api/jobs` 接口 + 接入 `scheduler.py` 15 秒轮询。
   - 定时拉起受控 Agent 执行 `web_search` / `web_fetch` / `connector_call(read)` / `memory_search` / `save_artifact`；高风险写操作依旧强制走 Sentinel L2 审批。
   - **静默变化监控（`notify_on_change_only`）**：对输出做归一化哈希比对，无变化静默跳过不扰民，有变化才推飞书/Bark 并落盘系统卡片。
   - **单次任务硬性预算闸门**：默认 `max_tokens_per_run=20000`、`max_steps=6`，叠加每日 Token 上限保护，防夜间失控烧钱。
2. **SQLite FTS5 零内存全库记忆检索 + 自动记忆提炼**
   - `memory_fts` 虚拟表（`unicode61` 分词 + CJK 二元组兼容查询），零向量库内存开销，毫秒级检索历史对话、云盘文档、空间记忆与踩坑记录。
   - 暴露 `memory_search` 工具给主对话与空间 Agent。
   - 轻量自动提炼（对话历史压缩/触发时去重提取偏好、结论与规则写入 `memory.md` / 空间 `memory.md`，保留大小上限防膨胀）。
3. **活动中心极简管理 UI & Nginx 响应头补全**
   - 在现有 `ActivityHub.tsx` 增加「定时值守」视图（新建、启停、立即试跑、查看上次结果/Token、删除），不增加额外浮窗按钮。
   - 补齐 `infra/nginx.conf` 中 `location = /index.html` 的 HSTS / `X-Content-Type-Options` / `X-Frame-Options` 安全头。

---

## Phase C2：真实网页代办「最后一公里」打磨

1. **视觉 + DOM 双通道快照**：`browser_snapshot` 按需支持低分辨率压缩截图（严格跳过 `takeover_active` 与密码字段脱敏），大幅提升电商选品与 SaaS 设置定位精度。
2. **可复用站点技能卡（`data/skills/*.md`）**：沉淀高频网站的比价、选品、加购前确认与后台设置标准步骤，降低 Agent 试错与 Token 消耗。
3. **PC Companion 无感常驻**：Windows 一键后台自启 / 系统托盘守护，带在线状态灯与一键人工接管快捷键。

---

## Phase C3：超越 Muse 的「活微应用」与移动端极速闭环

1. **微应用自动验收与自愈**：保存前通过 `space_app_verifier.py` 自动检测禁用弹窗（`alert`/`confirm`/`prompt`）、语法错与 `MuseSpace` 桥接缺失，自动触发一轮微修保证零闪退。
2. **活数据微应用 + 模板生态**：空间微应用绑定 `scheduled_jobs` 自动刷新数据；沉淀可一键克隆的精品空间模板与脱敏只读分享页。
3. **移动端 1 秒批复与语音派活**：飞书/Bark 推送携带直达审批/空间的深链接；提供轻量 Webhook/Token 入口对接 iOS 捷径（Siri 锁屏派活）。

---

## Phase D：推广破圈、专属小模型与出海（深度自用 2–4 周后启动）

1. **SFT 数据飞轮**：开启线上 `sft_logger.py` 积累高质量真实管家轨迹 → `sync_sft_to_gdrive.py` 同步 Google Drive → Colab 微调 4B–9B 专属管家小模型（工具调用 + 微应用生成 + 零废话执行）。
2. **国内零门槛破圈 + 出海双线**：零 API 第三方导入模板市场、多租户隔离与计费、国内 ICP/PIPL/等保 2.0 合规评估、独立 `>=8 GB` 托管浏览器节点（Steel/KasmVNC + gVisor）、中英 `i18n` 与欧美 MCP/OAuth 生态。
