---
name: generic-saas-settings
domains:
  - github.com
  - notion.so
  - linear.app
  - vercel.com
  - cloudflare.com
  - feishu.cn
  - console.aliyun.com
description: SaaS 后台与控制台设置项定位、只读排查与高风险变更前核对通用步骤。
---

# SaaS 后台设置查找与安全变更步骤

1. **核对当前工作区与门禁状态**
   - 调用 `pc_browser_snapshot` 确认当前页面所在组织/工作区/项目名称，防止在错误的生产或个人空间内操作。
   - 若遇到 SSO 登录、密码输入、2FA / OTP 或安全验证页面，立即提示用户在本地隔离浏览器中人工接管完成登录。

2. **分层定位设置入口**
   - 优先从页面顶栏/侧边栏查找 `Settings`、`Admin`、`Workspace`、`Organization`、`Security`、`Integrations`、`Billing` 等导航节点。
   - 若后台大量使用折叠图标或仅图标导航导致 DOM 标签不明确，可按需使用 `pc_browser_snapshot(include_screenshot=true)` 确认视觉位置后再执行点击。

3. **先只读核对现状**
   - 进入目标配置页后，先记录当前开关状态、绑定域名、成员角色或配额信息，并与用户目标需求逐项比对。
   - 不要在未核对影响范围的情况下直接点击保存或重置按钮。

4. **高风险配置变更边界（Sentinel L2 / 人工接管）**
   - 涉及新建或轮换 API Token / Webhook Secret、修改访问权限、删除项目/成员、变更计费/订阅计划等高风险动作时，先向用户明确说明变更内容与影响范围。
   - 严禁绕过 Sentinel L2 审批执行敏感提交或删除操作，也绝不在对话或日志中回显明文密钥、Cookie 或密码。
