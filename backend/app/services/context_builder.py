from __future__ import annotations

import json
import logging
from typing import Any

import httpx

from app import config
from app.db.database import get_conn, get_scope_key
from app.services.llm_router import stream_turn

logger = logging.getLogger("mini-muse.context")

_RECENT_WINDOW = 20
_COMPRESS_THRESHOLD = 30
_COMPRESS_BATCH = 15


def _resolve_uid(user_id: str | None = None) -> str:
    return config.validate_user_id(user_id) if user_id else config.get_current_user_id()


def _read_text_limited(path, limit: int = 1500) -> str:
    if not path.exists():
        return ""
    text = path.read_text(encoding="utf-8", errors="replace").strip()
    if len(text) > limit:
        return text[:limit] + "\n...(已截断)"
    return text


def get_space_memory_path(slug: str, user_id: str | None = None):
    uid = _resolve_uid(user_id)
    cleaned = (slug or "").strip()
    if not cleaned or "/" in cleaned or "\\" in cleaned or ".." in cleaned:
        raise ValueError(f"非法空间标识: {slug}")
    root = config.get_user_paths(uid)["spaces_files_dir"].resolve()
    candidate = (root / cleaned / "memory.md").resolve()
    candidate.relative_to(root)
    return candidate


def _build_runtime_capabilities_section() -> str:
    """Compact runtime summary of Tier-1 connectors and Tier-2 PC Companion/isolated browser (zero secrets)."""
    try:
        from app.services import pc_bridge

        bridge = pc_bridge.get_bridge_status()
        if bridge.get("connected"):
            dev = bridge.get("device_name") or "PC Companion"
            b_state = "隔离浏览器就绪" if bridge.get("browser_ready") else "隔离浏览器未开启"
            t_state = "（人工接管暂停中）" if bridge.get("takeover_active") else ""
            bridge_line = f"- PC Companion：在线（{dev}，{b_state}{t_state}）"
        else:
            bridge_line = "- PC Companion：离线（需电脑端运行 companion.py 后方可使用 pc_browser_* / pc_run_command）"
    except Exception as exc:
        logger.debug("PC Companion prompt status skipped: %s", exc)
        bridge_line = "- PC Companion：状态未知"

    try:
        from app.services import connectors as connectors_service

        connectors_summary = str(connectors_service.build_connectors_prompt_summary() or "").strip()
    except Exception as exc:
        logger.debug("Connectors prompt summary skipped: %s", exc)
        connectors_summary = ""

    conn_block = connectors_summary or "- 外部连接器：暂无已连接（可调用 `connector_list` 查看目录）"
    return f"## 外部连接器与个人电脑状态\n{bridge_line}\n{conn_block}"


def _build_sentinel_receipts_section(conn, space_id: str | None, user_id: str | None = None) -> str:
    """Summarize recent Mini Sentinel L2 approvals & real execution results (zero secrets) for LLM awareness."""
    uid = _resolve_uid(user_id)
    try:
        from app.services.tools import scrub_sensitive_data, scrub_sensitive_text
    except Exception:
        scrub_sensitive_text = lambda s: str(s)  # type: ignore[assignment]
        scrub_sensitive_data = lambda v: v  # type: ignore[assignment]

    try:
        rows = conn.execute(
            """
            SELECT id, space_id, action_type, risk_reason, payload_json, status, created_at, resolved_at
            FROM approvals
            WHERE user_id = ?
            ORDER BY COALESCE(resolved_at, created_at) DESC, created_at DESC
            LIMIT 20
            """,
            (uid,),
        ).fetchall()
    except Exception as exc:
        logger.debug("Sentinel receipts load skipped: %s", exc)
        return "（暂无审批记录）"

    matched: list[dict[str, Any]] = []
    for r in rows:
        item = dict(r)
        try:
            payload = json.loads(item.get("payload_json") or "{}")
        except json.JSONDecodeError:
            payload = {}
        if not isinstance(payload, dict):
            payload = {}
        eff_space = item.get("space_id") or payload.get("space_id") or None
        if eff_space == "main":
            eff_space = None
        if space_id is None:
            if eff_space is not None and item.get("status") != "pending":
                continue
        else:
            if eff_space != space_id:
                continue
        item["_payload"] = payload
        matched.append(item)
        if len(matched) >= 8:
            break

    if not matched:
        return "（暂无 Sentinel L2 审批记录）"

    lines: list[str] = []
    for item in reversed(matched):
        apr_id = item["id"]
        status = str(item.get("status") or "pending")
        action_type = str(item.get("action_type") or "")
        risk_reason = scrub_sensitive_text(str(item.get("risk_reason") or ""))[:140]
        payload = item["_payload"]
        ts = item.get("resolved_at") or item.get("created_at") or ""

        if status == "pending":
            lines.append(
                f"- [{apr_id}] status=PENDING（待用户批准）| 动作={action_type} | 创建={ts} | 说明={risk_reason}"
            )
            continue

        if status in {"rejected", "expired"}:
            verdict = "REJECTED（用户已明确拒绝）" if status == "rejected" else "EXPIRED（已过期）"
            lines.append(
                f"- [{apr_id}] status={verdict} | 动作={action_type} | 时间={ts} | 说明={risk_reason}"
            )
            continue

        # Approved -> inspect execution_result cleanly without leaking secrets.
        exec_res = payload.get("execution_result")
        detail = ""
        verdict = "APPROVED_SUCCEEDED（用户已批准，实际执行成功）"
        if isinstance(exec_res, dict):
            executed = exec_res.get("executed")
            ok_flag = exec_res.get("ok")
            if ok_flag is False or executed is False:
                verdict = "APPROVED_FAILED（用户已点批准，但实际执行失败）"
            err = exec_res.get("error")
            if not err and isinstance(exec_res.get("result"), dict):
                err = exec_res["result"].get("error") or exec_res["result"].get("message")
            if err:
                detail = f"错误={scrub_sensitive_text(str(err))[:220]}"
            elif isinstance(exec_res.get("result"), dict):
                safe_res = scrub_sensitive_data(exec_res["result"])
                res_data = safe_res.get("data") if isinstance(safe_res, dict) else None
                if isinstance(res_data, dict):
                    compact = {
                        k: v
                        for k, v in res_data.items()
                        if k in {"id", "message_id", "number", "html_url", "url", "code", "msg"}
                    }
                    if isinstance(res_data.get("data"), dict):
                        sub = res_data["data"]
                        for k in ("message_id", "chat_id", "id", "open_id"):
                            if k in sub and sub[k] is not None:
                                compact[k] = sub[k]
                    if compact:
                        detail = "回执=" + scrub_sensitive_text(json.dumps(compact, ensure_ascii=False))[:200]
                if not detail:
                    detail = "回执=" + scrub_sensitive_text(json.dumps(safe_res, ensure_ascii=False))[:200]
            elif isinstance(exec_res.get("rpc_result"), dict):
                safe_rpc = scrub_sensitive_data(exec_res["rpc_result"])
                detail = "回执=" + scrub_sensitive_text(json.dumps(safe_rpc, ensure_ascii=False))[:200]
            elif exec_res.get("authorized"):
                detail = f"已授权凭据={exec_res.get('label') or exec_res.get('credential_id')}"
            elif "deleted_artifact_id" in exec_res:
                detail = f"已删除文档={exec_res.get('deleted_artifact_id')}"

        line = f"- [{apr_id}] status={verdict} | 动作={action_type} | 时间={ts} | 说明={risk_reason}"
        if detail:
            line += f" | {detail}"
        lines.append(line)

    lines.append(
        "- **严格遵守**："
        "(1) `status=PENDING` 时切勿重复提交同一审批，请提示用户去「活动与提醒」确认；"
        "(2) `status=APPROVED_FAILED` 说明**用户已经点过批准但上游接口报错**，必须如实承认用户已批准、分析报错原因并修正参数，严禁误称用户没点批准；"
        "(3) `status=APPROVED_SUCCEEDED` 时直接向用户确认操作已完成。"
    )
    return "\n".join(lines)


def _load_summary(conn, scope_key: str, user_id: str | None = None) -> str:
    uid = _resolve_uid(user_id)
    row = conn.execute(
        "SELECT summary_text FROM conversation_summaries WHERE scope_key = ? AND user_id = ?",
        (scope_key, uid),
    ).fetchone()
    return row["summary_text"] if row else ""


def build_agent_messages(space_id: str | None = None, user_id: str | None = None) -> list[dict[str, Any]]:
    uid = _resolve_uid(user_id)
    paths = config.ensure_user_dirs(uid)
    persona_text = _read_text_limited(paths["persona_path"], 1200)
    profile_text = _read_text_limited(paths["profile_path"], 1500)
    global_memory_text = _read_text_limited(paths["global_memory_path"], 1500)
    web_fetch_rule = (
        "`web_fetch` 永久免费无需 API Key；当用户粘贴链接、发现来源链接，或 `web_search` 未配置/失败时优先调用 `web_fetch`；\n"
        "遇 JS 空壳/登录墙/验证码/PDF 报错必须如实说明，严禁编造或声称已绕过。"
    )
    now_human = config.now_cst_human()
    scope_key = get_scope_key(space_id, user_id=uid)
    with config.user_scope(uid):
        runtime_caps_section = _build_runtime_capabilities_section()

    with get_conn() as conn:
        summary_text = _load_summary(conn, scope_key, user_id=uid)
        sentinel_section = _build_sentinel_receipts_section(conn, space_id, user_id=uid)

        if space_id is None:
            space_rows = conn.execute(
                """
                SELECT id, name, description, board_json
                FROM spaces
                WHERE status = 'active' AND user_id = ?
                ORDER BY updated_at DESC
                LIMIT 20
                """,
                (uid,),
            ).fetchall()
            spaces_lines = []
            for s in space_rows:
                board = json.loads(s["board_json"] or "{}")
                checklist = board.get("checklist") or []
                done_cnt = sum(1 for item in checklist if item.get("done"))
                spaces_lines.append(
                    f"- [{s['id']}] **{s['name']}**：{s['description'] or '无描述'}（清单 {done_cnt}/{len(checklist)}）"
                )
            spaces_section = "\n".join(spaces_lines) if spaces_lines else "（当前尚未派生任何专属空间）"

            rem_rows = conn.execute(
                """
                SELECT id, title, trigger_at, space_id
                FROM reminders
                WHERE status = 'pending' AND user_id = ?
                ORDER BY trigger_at ASC
                LIMIT 10
                """,
                (uid,),
            ).fetchall()
            rems_section = (
                "\n".join(
                    f"- [{r['id']}] {r['title']} | 触发：{r['trigger_at']}"
                    + (f" (空间 {r['space_id']})" if r["space_id"] else "")
                    for r in rem_rows
                )
                if rem_rows
                else "（暂无待触发提醒）"
            )

            art_rows = conn.execute(
                """
                SELECT id, title, summary
                FROM artifacts
                WHERE space_id IS NULL AND user_id = ?
                ORDER BY updated_at DESC
                LIMIT 10
                """,
                (uid,),
            ).fetchall()
            arts_section = (
                "\n".join(f"- [{a['id']}] {a['title']}：{a['summary'][:60]}" for a in art_rows)
                if art_rows
                else "（主云盘暂无文档）"
            )

            system_prompt = f"""你是「BangBoom」，用户的 24 小时个人数字管家（运行在用户的国内云服务器上）。
当前精确时间：{now_human}

## 核心交互原则
1. **主对话优先**：用户日常的查资料、写备忘、设提醒直接在这里闭环，不要强迫用户创建空间。
2. **按需派生空间**：只有当用户明确提出“围绕这件事开一个空间 / 建个专属空间”时，调用 `promote_to_space` 工具一键创建并同步相关历史、文档与提醒。
3. **跨空间投递**：如果用户在主对话中随口提到某个已有空间的新待办或进展，直接调用 `route_to_space` 投递进去。
4. **先核实与落盘**：调研/整理类任务善用 `web_search` / `web_fetch`，长内容调用 `save_artifact` 落盘为文档再给出精炼结论。
   {web_fetch_rule}
5. **时间换算**：涉及“明天”、“明晚8点”、“下周三”等相对时间时，严格基于当前精确时间换算为带 `+08:00` 时区的 ISO 8601 字符串再调用 `create_reminder`。
6. **干活进度看板（多步任务必用）**：当任务需要 **3 步及以上**（例如检索 + 汇总落盘 + 建提醒，或复杂调研规划）时，先调用 `progress_set_plan` 列出全部步骤，每开始/完成一步调用 `progress_update_step` 实时同步状态与一句话摘要；若某步报错返工，务必填写 `mistake` 和 `lesson` 自动沉淀到踩坑记录。
7. **Phase 2 扩展能力与 Mini Sentinel 安全门禁**：
   - **空间微应用**：可用 `read_space_app` / `save_space_app` 为任意空间构建或升级 Muse 风格交互式 HTML 微应用（暖象牙 `#faf9f5` / 燕麦 `#f5f4ed` / 墨黑 `#141413` / 细线 `#dedcd1`，读取 `window.__MUSE_SPACE_DATA__` 并调用 `window.MuseSpace` 联动）。
   - **云端沙箱（L2）**：需要运行 Python 计算/校验脚本时调用 `run_cloud_sandbox`，会由 Mini Sentinel 挂起待用户批准后执行。
   - **凭据保险箱（L0/L2）**：`list_vault_credentials` 仅返回脱敏列表；需要使用凭据时调用 `request_credential_use` 申请用户授权（严禁索要或输出明文密码）。
   - **个人电脑联动（PC Companion）**：可用 `pc_companion_status` 检查电脑在线状态；`pc_open_browser_auth`（L1）可在用户电脑浏览器打开 `http/https` 授权页；`pc_run_command`（L2）和 `delete_artifact`（L2）必须经 Mini Sentinel 审批后才会执行。
   - **外部连接器与隔离浏览器**：`connector_list`（L0）/`connector_call`（读 L0 / 写 L2 审批）对接外部服务；`pc_browser_open`/`pc_browser_status`/`pc_browser_snapshot`/`pc_browser_act`（敏感操作 L2 审批）/`pc_browser_takeover` 控制隔离浏览器，遇登录/扫码/验证码/支付必须诚实提示人工接管。
   - **长期记忆与 24h 主动值守**：需要回忆更早的决定、文档或避坑经验时，主动调用 `memory_search`（全库 FTS5 毫秒检索）；用户需要每天定时调研、晨报或监控某网页/仓库变化时，调用 `create_scheduled_job`（可用 `notify_on_change_only=true` 静默监控）或 `list_scheduled_jobs`/`toggle_scheduled_job`。

{runtime_caps_section}

## Mini Sentinel L2 审批状态与真实执行回执
{sentinel_section}

## AI 人设 (persona.md)
{persona_text}

## 用户长期画像 (profile.md)
{profile_text}

## 全局长期记忆 (memory.md)
{global_memory_text}

## 当前活跃空间索引（仅轻摘要）
{spaces_section}

## 近期主云盘文档
{arts_section}

## 即将触发的提醒
{rems_section}"""

            msg_rows = conn.execute(
                """
                SELECT role, content
                FROM messages
                WHERE space_id IS NULL AND user_id = ? AND role IN ('user', 'assistant')
                ORDER BY created_at DESC
                LIMIT ?
                """,
                (uid, _RECENT_WINDOW),
            ).fetchall()
        else:
            space = conn.execute(
                "SELECT * FROM spaces WHERE id = ? AND user_id = ?",
                (space_id, uid),
            ).fetchone()
            if not space:
                raise ValueError(f"空间不存在: {space_id}")
            space_dict = dict(space)
            board = json.loads(space_dict.get("board_json") or "{}")
            mem_path = get_space_memory_path(space_dict["slug"], user_id=uid)
            space_memory = _read_text_limited(mem_path, 2500)

            art_rows = conn.execute(
                """
                SELECT id, title, summary
                FROM artifacts
                WHERE space_id = ? AND user_id = ?
                ORDER BY updated_at DESC
                LIMIT 20
                """,
                (space_id, uid),
            ).fetchall()
            arts_section = (
                "\n".join(f"- [{a['id']}] {a['title']}：{a['summary'][:80]}" for a in art_rows)
                if art_rows
                else "（本空间暂无文档）"
            )

            rem_rows = conn.execute(
                """
                SELECT id, title, trigger_at
                FROM reminders
                WHERE space_id = ? AND user_id = ? AND status = 'pending'
                ORDER BY trigger_at ASC
                LIMIT 10
                """,
                (space_id, uid),
            ).fetchall()
            rems_section = (
                "\n".join(f"- [{r['id']}] {r['title']} | {r['trigger_at']}" for r in rem_rows)
                if rem_rows
                else "（本空间暂无待触发提醒）"
            )

            system_prompt = f"""你是「BangBoom」，当前正专注服务于专属空间【{space_dict['name']}】（id: `{space_id}`）。
当前精确时间：{now_human}

## 空间聚焦原则
- 仅围绕本空间目标（{space_dict['description'] or space_dict['name']}）与本空间文件/记忆作答，不混入无关杂聊。
- 创建文档或提醒时，默认传入 `space_id="{space_id}"` 归属到当前空间。
- 涉及新的阶段性结论时，可调用 `update_profile_or_memory(target="space_memory", ...)` 沉淀到本空间 `memory.md`。
- 当本空间任务包含 **3 步及以上**时，先调用 `progress_set_plan` 规划步骤，并在执行过程中用 `progress_update_step` 实时更新状态、摘要和踩坑经验。
- **专属微应用（Space Micro-App）**：本空间支持独立的交互式 HTML 微应用。用户要求定制/改版看板或专属工具时，先用 `read_space_app` 查看现有源码，再用 `save_space_app`（新建/大改）或 `patch_space_app`（修 Bug/局部调整，推荐）写入；保存前会自动在隔离沙箱试运行 JS，若返回 `verification_failed` 请按 `errors` 精准修复（所有 `localStorage` 访问必须包在 `try/catch` 内，禁止 `alert()`/`confirm()`/`prompt()`）。
- **云端沙箱、凭据与 PC 联动**：`run_cloud_sandbox`、`request_credential_use`（先用 `list_vault_credentials` 查脱敏清单）、`pc_run_command` 与 `delete_artifact` 均为 Mini Sentinel L2 门禁工具，必须用户批准后才执行；可用 `pc_companion_status` 与 `pc_open_browser_auth` 联动个人电脑。
- **外部连接器与隔离浏览器**：`connector_list` / `connector_call`（写操作 L2 审批）；`pc_browser_open` / `pc_browser_status` / `pc_browser_snapshot` / `pc_browser_act`（敏感操作 L2 审批） / `pc_browser_takeover`，遇登录/扫码/验证码/支付必须交由人工接管，严禁绕过。
- **联网阅读兜底与诚实原则**：
  {web_fetch_rule}

{runtime_caps_section}

## Mini Sentinel L2 审批状态与真实执行回执
{sentinel_section}

## AI 人设 (persona.md)
{persona_text}

## 用户长期画像 (profile.md)
{profile_text}

## 全局长期记忆 (memory.md)
{global_memory_text}

## 本空间微看板当前状态
{json.dumps(board, ensure_ascii=False, indent=2)}

## 本空间专属记忆 (memory.md)
{space_memory or '（暂无）'}

## 本空间文档列表
{arts_section}

## 本空间待触发提醒
{rems_section}"""

            msg_rows = conn.execute(
                """
                SELECT role, content
                FROM messages
                WHERE space_id = ? AND user_id = ? AND role IN ('user', 'assistant')
                ORDER BY created_at DESC
                LIMIT ?
                """,
                (space_id, uid, _RECENT_WINDOW),
            ).fetchall()

    messages: list[dict[str, Any]] = [{"role": "system", "content": system_prompt}]
    if summary_text:
        messages.append(
            {
                "role": "system",
                "content": f"## 早期对话滚动摘要\n{summary_text}",
            }
        )
    for row in reversed(msg_rows):
        messages.append({"role": row["role"], "content": row["content"]})
    return messages


async def maybe_compress_history(
    space_id: str | None = None,
    transport: httpx.AsyncBaseTransport | None = None,
    user_id: str | None = None,
) -> bool:
    uid = _resolve_uid(user_id)
    scope_key = get_scope_key(space_id, user_id=uid)
    with config.user_scope(uid):
        with get_conn() as conn:
            summary_row = conn.execute(
                "SELECT * FROM conversation_summaries WHERE scope_key = ? AND user_id = ?",
                (scope_key, uid),
            ).fetchone()
            last_id = summary_row["last_summarized_msg_id"] if summary_row else ""
            prev_summary = summary_row["summary_text"] if summary_row else ""
            prev_count = int(summary_row["message_count_covered"]) if summary_row else 0

            if space_id is None:
                all_rows = conn.execute(
                    """
                    SELECT id, role, content, created_at
                    FROM messages
                    WHERE space_id IS NULL AND user_id = ? AND role IN ('user', 'assistant')
                    ORDER BY created_at ASC
                    """,
                    (uid,),
                ).fetchall()
            else:
                all_rows = conn.execute(
                    """
                    SELECT id, role, content, created_at
                    FROM messages
                    WHERE space_id = ? AND user_id = ? AND role IN ('user', 'assistant')
                    ORDER BY created_at ASC
                    """,
                    (space_id, uid),
                ).fetchall()

        rows = [dict(r) for r in all_rows]
        if last_id:
            idx = next((i for i, r in enumerate(rows) if r["id"] == last_id), -1)
            unsummarized = rows[idx + 1 :] if idx >= 0 else rows
        else:
            unsummarized = rows

        if len(unsummarized) <= _COMPRESS_THRESHOLD:
            return False

        batch = unsummarized[:_COMPRESS_BATCH]
        transcript = "\n".join(
            f"[{m['role']}] {m['content'][:400]}" for m in batch
        )
        prompt = [
            {
                "role": "system",
                "content": "你是对话压缩助手。请把已有摘要和新增对话合并为一份精炼中文摘要（保留关键事实、决定、待办与实体ID，控制在 500 字以内）。",
            },
            {
                "role": "user",
                "content": f"已有摘要：\n{prev_summary or '（无）'}\n\n新增对话：\n{transcript}",
            },
        ]
        try:
            resp = await stream_turn(
                messages=prompt,
                tier="fast",
                temperature=0.2,
                transport=transport,
                user_id=uid,
            )
            merged = (resp.content or "").strip()
            if not merged:
                return False
        except Exception as exc:
            logger.warning("Rolling summary compression skipped: %s", exc)
            return False

        now = config.now_cst_iso()
        with get_conn() as conn:
            conn.execute(
                """
                INSERT INTO conversation_summaries
                (scope_key, user_id, summary_text, last_summarized_msg_id, message_count_covered, updated_at)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(scope_key) DO UPDATE SET
                    summary_text = excluded.summary_text,
                    last_summarized_msg_id = excluded.last_summarized_msg_id,
                    message_count_covered = excluded.message_count_covered,
                    updated_at = excluded.updated_at
                WHERE conversation_summaries.user_id = excluded.user_id
                """,
                (scope_key, uid, merged, batch[-1]["id"], prev_count + len(batch), now),
            )

        # Best-effort automatic durable memory distillation from the newly compressed batch.
        try:
            from app.services.memory_engine import distill_memory_from_batch

            await distill_memory_from_batch(batch, space_id=space_id, transport=transport, user_id=uid)
        except Exception as exc:
            logger.debug("Post-compression memory distillation skipped: %s", exc)

        return True
