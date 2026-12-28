from __future__ import annotations

import json
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, status

from app import config
from app.db.database import get_conn, new_id
from app.models.schemas import ApprovalResolveRequest
from app.services import agent_runner, pc_bridge, sandbox_runner
from app.services.artifacts_store import delete_artifact_hard
from app.services.llm_router import ProviderNotConfiguredError, QuotaExceededError, check_user_quota, load_provider
from app.services.security import decrypt_secret, require_auth
from app.services.tools import _validate_http_url, scrub_sensitive_data, scrub_sensitive_text
from app.services.vault import get_vault_credential_masked

router = APIRouter(prefix="/api", tags=["activity"], dependencies=[Depends(require_auth)])


def _preview_text(raw: Any, limit: int = 500) -> str:
    text = str(raw or "").strip()
    if len(text) <= limit:
        return text
    return text[:limit] + "...(已截断)"


async def _execute_approved_action(
    apr: dict[str, Any],
    payload: dict[str, Any],
    now: str,
) -> tuple[dict[str, Any], str]:
    action_type = apr["action_type"]

    if action_type == "delete_artifact":
        art_id = payload.get("artifact_id")
        deleted = delete_artifact_hard(art_id) if art_id else None
        title = payload.get("title") or art_id or "未知文档"
        exec_result = {
            "executed": True,
            "action_type": "delete_artifact",
            "deleted_artifact_id": art_id,
            "existed": bool(deleted),
        }
        summary = (
            f"🛡️ Sentinel 已批准并删除文档「{title}」"
            if deleted
            else f"🛡️ Sentinel 已批准删除文档「{title}」（文件已不存在）"
        )
        return exec_result, summary

    if action_type == "run_cloud_sandbox":
        code = str(payload.get("code") or "")
        language = str(payload.get("language") or "python")
        timeout_sec = int(payload.get("timeout_sec") or 20)
        task_id = payload.get("task_id") or apr.get("task_id")
        owner_uid = apr.get("user_id") or config.get_current_user_id()
        target_space = apr.get("space_id") or payload.get("space_id") or None
        if target_space == "main":
            target_space = None
        sbx_res = await sandbox_runner.run_cloud_sandbox(
            code=code,
            language=language,
            timeout_sec=timeout_sec,
            task_id=task_id,
            user_id=owner_uid,
            space_id=target_space,
        )
        exec_result = {"executed": True, "action_type": "run_cloud_sandbox", **sbx_res}
        status_label = "成功" if sbx_res.get("ok") else ("超时" if sbx_res.get("timed_out") else "失败")
        parts = [
            f"🧪 云端沙箱执行{status_label}（exit={sbx_res.get('exit_code')}，耗时 {sbx_res.get('duration_ms', 0)}ms）"
        ]
        if sbx_res.get("stdout"):
            parts.append(f"标准输出：\n```\n{_preview_text(sbx_res['stdout'])}\n```")
        if sbx_res.get("stderr"):
            parts.append(f"错误输出：\n```\n{_preview_text(sbx_res['stderr'])}\n```")
        if sbx_res.get("error"):
            parts.append(f"说明：{sbx_res['error']}")
        return exec_result, "\n".join(parts)

    if action_type == "pc_run_command":
        command = str(payload.get("command") or "").strip()
        cwd = str(payload.get("cwd") or "").strip()
        rpc_params: dict[str, Any] = {"command": command}
        if cwd:
            rpc_params["cwd"] = cwd
        owner_uid = apr.get("user_id") or config.get_current_user_id()
        try:
            rpc_res = await pc_bridge.call_pc_rpc("run_command", rpc_params, timeout=60.0, user_id=owner_uid)
            rc = rpc_res.get("returncode", 0) if isinstance(rpc_res, dict) else 0
            exec_result = {
                "executed": True,
                "action_type": "pc_run_command",
                "ok": rc == 0,
                "rpc_result": rpc_res,
            }
            parts = [f"💻 PC Companion 已执行命令 `{command}`（returncode={rc}）"]
            if isinstance(rpc_res, dict):
                if rpc_res.get("stdout"):
                    parts.append(f"标准输出：\n```\n{_preview_text(rpc_res['stdout'])}\n```")
                if rpc_res.get("stderr"):
                    parts.append(f"错误输出：\n```\n{_preview_text(rpc_res['stderr'])}\n```")
            return exec_result, "\n".join(parts)
        except (pc_bridge.BridgeOfflineError, pc_bridge.BridgeRPCError) as exc:
            exec_result = {
                "executed": False,
                "action_type": "pc_run_command",
                "ok": False,
                "error": str(exc),
            }
            return exec_result, f"⚠️ PC Companion 执行命令 `{command}` 失败：{exc}"

    if action_type == "use_vault_credential":
        cred_id = str(payload.get("credential_id") or "").strip()
        cred = get_vault_credential_masked(cred_id) if cred_id else None
        label = (cred or {}).get("label") or payload.get("label") or cred_id
        domain = (cred or {}).get("domain") or payload.get("domain") or "未指定域名"
        purpose = payload.get("purpose") or apr.get("risk_reason") or ""
        exec_result = {
            "executed": True,
            "action_type": "use_vault_credential",
            "authorized": True,
            "credential_id": cred_id,
            "label": label,
            "domain": domain,
            "exists": bool(cred),
            "authorized_at": now,
        }
        summary = f"🔐 已授权使用凭据「{label}」（{domain}）· 用途：{purpose}"
        return exec_result, summary

    if action_type == "connector_call":
        from app.services import connectors as connectors_service

        connector_id = str(payload.get("connector_id") or "").strip()
        provider = str(payload.get("provider") or "").strip()
        label = str(payload.get("label") or provider or connector_id).strip()
        action = str(payload.get("action") or "").strip()
        raw_params = payload.get("params")
        params = raw_params if isinstance(raw_params, dict) else {}
        if not connector_id or not action:
            exec_result = {
                "executed": False,
                "action_type": "connector_call",
                "ok": False,
                "error": "审批单缺少 connector_id 或 action",
            }
            return exec_result, "⚠️ 连接器写操作执行失败：审批单参数不完整"
        try:
            conn_res = await connectors_service.execute_connector_action(connector_id, action, params)
            safe_res = scrub_sensitive_data(conn_res)
            ok = bool(safe_res.get("ok", True)) if isinstance(safe_res, dict) else True
            exec_result = {
                "executed": True,
                "action_type": "connector_call",
                "ok": ok,
                "connector_id": connector_id,
                "provider": provider,
                "action": action,
                "result": safe_res,
            }
            if ok:
                summary = f"🔌 已批准并执行连接器「{label}」操作 `{action}`"
                if isinstance(safe_res, dict) and safe_res.get("message"):
                    summary += f"：{_preview_text(safe_res['message'], 200)}"
                elif isinstance(safe_res, dict) and isinstance(safe_res.get("data"), dict):
                    d = safe_res["data"]
                    inner = d.get("data") if isinstance(d.get("data"), dict) else d
                    receipt = inner.get("message_id") or inner.get("html_url") or inner.get("url") or inner.get("id")
                    if receipt:
                        summary += f"（回执：{_preview_text(receipt, 120)}）"
            else:
                err_msg = safe_res.get("error") if isinstance(safe_res, dict) else safe_res
                summary = f"⚠️ 连接器「{label}」操作 `{action}` 执行失败：{_preview_text(err_msg, 240)}"
            return exec_result, summary
        except Exception as exc:
            err_clean = scrub_sensitive_text(str(exc))
            exec_result = {
                "executed": False,
                "action_type": "connector_call",
                "ok": False,
                "connector_id": connector_id,
                "provider": provider,
                "action": action,
                "error": err_clean[:400],
            }
            return exec_result, f"⚠️ 连接器「{label}」操作 `{action}` 执行失败：{_preview_text(err_clean, 240)}"

    if action_type == "pc_browser_act":
        action = str(payload.get("action") or "").strip().lower()
        ref = str(payload.get("ref") or "").strip()
        url = str(payload.get("url") or "").strip()
        direction = str(payload.get("direction") or "").strip().lower()
        target_label = str(payload.get("target_label") or ref or url or action).strip()
        if action == "navigate" and not _validate_http_url(url):
            exec_result = {
                "executed": False,
                "action_type": "pc_browser_act",
                "ok": False,
                "error": "安全拦截：navigate 仅允许 http/https 网址",
            }
            return exec_result, "⚠️ 隔离浏览器操作已拦截：navigate 仅允许 http/https 网址"
        rpc_params: dict[str, Any] = {"action": action, "approved": True}
        if ref:
            rpc_params["ref"] = ref
        if payload.get("value_enc"):
            decrypted_val = decrypt_secret(str(payload["value_enc"]))
            if not decrypted_val:
                exec_result = {
                    "executed": False,
                    "action_type": "pc_browser_act",
                    "ok": False,
                    "action": action,
                    "error": "无法解密审批单中暂存的输入值",
                }
                return exec_result, "⚠️ 隔离浏览器操作执行失败：无法解密暂存的输入值"
            rpc_params["value"] = decrypted_val
        elif "value" in payload and payload.get("value") is not None and payload.get("value") != "***":
            rpc_params["value"] = str(payload.get("value"))
        if url:
            rpc_params["url"] = url
        if direction:
            rpc_params["direction"] = direction
        owner_uid = apr.get("user_id") or config.get_current_user_id()
        try:
            rpc_res = await pc_bridge.call_pc_rpc("browser_act", rpc_params, timeout=45.0, user_id=owner_uid)
            safe_res = scrub_sensitive_data(rpc_res)
            ok = bool(safe_res.get("ok", True)) if isinstance(safe_res, dict) else True
            needs_takeover = bool(safe_res.get("needs_human_takeover")) if isinstance(safe_res, dict) else False
            exec_result = {
                "executed": True,
                "action_type": "pc_browser_act",
                "ok": ok and not needs_takeover,
                "action": action,
                "rpc_result": safe_res,
            }
            if needs_takeover:
                reason = str(safe_res.get("takeover_reason") or safe_res.get("message") or "需要人工接管")
                summary = f"🧑‍💻 隔离浏览器 `{action}`（{target_label[:60]}）遇到人工接管节点：{reason}"
            elif ok:
                detail = str(safe_res.get("message") or "") if isinstance(safe_res, dict) else ""
                summary = f"🌐 已批准并在隔离浏览器执行 `{action}`（{target_label[:60]}）" + (f"：{_preview_text(detail, 180)}" if detail else "")
            else:
                detail = str(safe_res.get("message") or safe_res.get("error") or "执行未成功") if isinstance(safe_res, dict) else str(safe_res)
                summary = f"⚠️ 隔离浏览器 `{action}`（{target_label[:60]}）未成功：{_preview_text(detail, 200)}"
            return exec_result, summary
        except (pc_bridge.BridgeOfflineError, pc_bridge.BridgeRPCError) as exc:
            err_clean = scrub_sensitive_text(str(exc))
            exec_result = {
                "executed": False,
                "action_type": "pc_browser_act",
                "ok": False,
                "action": action,
                "error": err_clean,
            }
            return exec_result, f"⚠️ 隔离浏览器执行 `{action}` 失败：{_preview_text(err_clean, 240)}"

    exec_result = {"executed": True, "action_type": action_type}
    return exec_result, f"🛡️ Sentinel 已批准操作：{apr.get('risk_reason') or action_type}"


def _mask_approval_payload_for_view(action_type: str, payload: dict[str, Any]) -> dict[str, Any]:
    view = scrub_sensitive_data(payload)
    if isinstance(view, dict):
        has_val_enc = bool(view.pop("value_enc", None))
        if action_type == "pc_browser_act" and (has_val_enc or view.get("value")):
            view["value"] = "***"
    return view


def _serialize_approval_row(row: Any) -> dict[str, Any]:
    item = dict(row)
    raw_json = item.pop("payload_json", "{}")
    payload = json.loads(raw_json or "{}")
    item["payload"] = _mask_approval_payload_for_view(item["action_type"], payload)
    return item


@router.get("/activity/badge")
async def get_activity_badge(user: dict = Depends(require_auth)) -> dict:
    uid = user["user_id"]
    with get_conn() as conn:
        pending_approvals = conn.execute(
            "SELECT COUNT(*) AS c FROM approvals WHERE user_id = ? AND status = 'pending'",
            (uid,),
        ).fetchone()["c"]
        running_tasks = conn.execute(
            "SELECT COUNT(*) AS c FROM tasks WHERE user_id = ? AND status = 'running'",
            (uid,),
        ).fetchone()["c"]
        waiting_approval_tasks = conn.execute(
            "SELECT COUNT(*) AS c FROM tasks WHERE user_id = ? AND status = 'waiting_approval'",
            (uid,),
        ).fetchone()["c"]
    return {
        "pending_approvals": int(pending_approvals),
        "running_tasks": int(running_tasks),
        "waiting_approval_tasks": int(waiting_approval_tasks),
    }


@router.get("/activity")
async def get_activity(user: dict = Depends(require_auth)) -> dict:
    uid = user["user_id"]
    with get_conn() as conn:
        approvals = [
            _serialize_approval_row(r)
            for r in conn.execute(
                "SELECT * FROM approvals WHERE user_id = ? ORDER BY CASE status WHEN 'pending' THEN 0 ELSE 1 END, created_at DESC LIMIT 50",
                (uid,),
            ).fetchall()
        ]
        tasks = [
            {**dict(r), "steps": json.loads(r["steps_json"] or "[]")}
            for r in conn.execute(
                "SELECT * FROM tasks WHERE user_id = ? ORDER BY created_at DESC LIMIT 40",
                (uid,),
            ).fetchall()
        ]
        reminders = [
            {**dict(r), "channels": json.loads(r["channels_json"] or "[]")}
            for r in conn.execute(
                "SELECT * FROM reminders WHERE user_id = ? ORDER BY CASE status WHEN 'pending' THEN 0 WHEN 'expired' THEN 1 ELSE 2 END, trigger_at ASC LIMIT 60",
                (uid,),
            ).fetchall()
        ]
    from app.services.scheduled_jobs import list_scheduled_jobs

    scheduled_jobs = list_scheduled_jobs()
    pending_approvals_count = sum(1 for a in approvals if a["status"] == "pending")
    pending_reminders_count = sum(1 for r in reminders if r["status"] == "pending")
    active_jobs_count = sum(1 for j in scheduled_jobs if j["enabled"])
    return {
        "approvals": approvals,
        "tasks": tasks,
        "reminders": reminders,
        "scheduled_jobs": scheduled_jobs,
        "counts": {
            "pending_approvals": pending_approvals_count,
            "pending_reminders": pending_reminders_count,
            "running_tasks": sum(1 for t in tasks if t["status"] == "running"),
            "active_jobs": active_jobs_count,
        },
    }


@router.post("/approvals/{approval_id}/resolve")
async def resolve_approval(
    approval_id: str,
    body: ApprovalResolveRequest,
    user: dict = Depends(require_auth),
) -> dict:
    uid = user["user_id"]
    now = config.now_cst_iso()
    with get_conn() as conn:
        row = conn.execute(
            "SELECT * FROM approvals WHERE id = ? AND user_id = ?",
            (approval_id, uid),
        ).fetchone()
        if not row:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="审批单不存在")
        apr = dict(row)
        if apr["status"] != "pending":
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=f"该审批单已处理（{apr['status']}）")
        payload = json.loads(apr["payload_json"] or "{}")

    if body.decision == "approve":
        exec_result, summary_text = await _execute_approved_action(apr, payload, now)
        new_status = "approved"
    else:
        exec_result = {
            "executed": False,
            "rejected": True,
            "action_type": apr["action_type"],
            "rejected_at": now,
        }
        summary_text = f"🛡️ 已拒绝 Mini Sentinel 审批：{apr.get('risk_reason') or apr['action_type']}"
        new_status = "rejected"

    persisted_payload = {**payload, "execution_result": exec_result}
    if apr["action_type"] == "pc_browser_act":
        had_val = bool(persisted_payload.pop("value_enc", None)) or bool(persisted_payload.get("value"))
        if had_val:
            persisted_payload["value"] = "***"
    updated_payload = _mask_approval_payload_for_view(apr["action_type"], persisted_payload)
    target_space_id = apr.get("space_id") or payload.get("space_id") or None
    if target_space_id == "main":
        target_space_id = None

    resumed_task_id: str | None = None
    resume_skipped_reason: str | None = None
    resume_source_msg_id = str(payload.get("source_msg_id") or "").strip()
    resume_provider_id = (str(payload.get("provider_id") or "").strip()) or None
    prev_resume_depth = int(payload.get("resume_depth") or 0)
    should_check_resume = (
        body.decision == "approve"
        and bool(body.auto_resume)
        and apr["action_type"] in agent_runner.AUTO_RESUME_ACTION_TYPES
    )
    if should_check_resume and prev_resume_depth >= agent_runner.MAX_APPROVAL_RESUME_DEPTH:
        resume_skipped_reason = "max_resume_depth_reached"
        summary_text = (
            f"{summary_text}\n\n"
            f"⚠️ 已达到审批自动续跑次数上限（{agent_runner.MAX_APPROVAL_RESUME_DEPTH} 次），"
            "已停止自动重试；请检查执行结果后在对话中告知下一步。"
        )
        should_check_resume = False

    with get_conn() as conn:
        if target_space_id:
            owns_space = conn.execute(
                "SELECT id FROM spaces WHERE id = ? AND user_id = ?",
                (target_space_id, uid),
            ).fetchone()
            if not owns_space:
                target_space_id = None
        conn.execute(
            "UPDATE approvals SET status = ?, payload_json = ?, resolved_at = ? WHERE id = ? AND user_id = ?",
            (new_status, json.dumps(persisted_payload, ensure_ascii=False), now, approval_id, uid),
        )
        conn.execute(
            """
            INSERT INTO messages (id, user_id, space_id, task_id, role, content, attachments_json, created_at)
            VALUES (?, ?, ?, ?, 'system_card', ?, '[]', ?)
            """,
            (new_id("msg"), uid, target_space_id, apr["task_id"], summary_text, now),
        )
        remaining_pending = conn.execute(
            "SELECT COUNT(*) AS c FROM approvals WHERE task_id = ? AND user_id = ? AND status = 'pending'",
            (apr["task_id"], uid),
        ).fetchone()["c"]
        if remaining_pending == 0:
            conn.execute(
                "UPDATE tasks SET status = 'succeeded', finished_at = ? WHERE id = ? AND user_id = ? AND status = 'waiting_approval'",
                (now, apr["task_id"], uid),
            )
            if should_check_resume:
                provider_ready = False
                try:
                    resolved_provider = load_provider(resume_provider_id, user_id=uid)
                    if resolved_provider and resolved_provider.get("is_shared"):
                        check_user_quota(user_id=uid)
                    provider_ready = True
                except ProviderNotConfiguredError:
                    resume_skipped_reason = "provider_not_configured"
                except QuotaExceededError:
                    resume_skipped_reason = "quota_exceeded"
                except Exception:
                    resume_skipped_reason = "provider_unavailable"

                if provider_ready:
                    if not resume_source_msg_id:
                        orig_user_row = conn.execute(
                            """
                            SELECT id FROM messages
                            WHERE task_id = ? AND user_id = ? AND role = 'user'
                            ORDER BY created_at DESC LIMIT 1
                            """,
                            (apr["task_id"], uid),
                        ).fetchone()
                        if not orig_user_row:
                            if target_space_id is None:
                                orig_user_row = conn.execute(
                                    """
                                    SELECT id FROM messages
                                    WHERE space_id IS NULL AND user_id = ? AND role = 'user'
                                    ORDER BY created_at DESC LIMIT 1
                                    """,
                                    (uid,),
                                ).fetchone()
                            else:
                                orig_user_row = conn.execute(
                                    """
                                    SELECT id FROM messages
                                    WHERE space_id = ? AND user_id = ? AND role = 'user'
                                    ORDER BY created_at DESC LIMIT 1
                                    """,
                                    (target_space_id, uid),
                                ).fetchone()
                        if orig_user_row:
                            resume_source_msg_id = str(orig_user_row["id"])

                    orig_task_row = conn.execute(
                        "SELECT title FROM tasks WHERE id = ? AND user_id = ?",
                        (apr["task_id"], uid),
                    ).fetchone()
                    raw_title = str((orig_task_row["title"] if orig_task_row else "") or apr.get("risk_reason") or "审批续跑").strip()
                    clean_title = raw_title[3:].strip() if raw_title.startswith("续跑：") else raw_title
                    resumed_task_id = new_id("tsk")
                    conn.execute(
                        """
                        INSERT INTO tasks (id, user_id, space_id, title, kind, status, steps_json, created_at)
                        VALUES (?, ?, ?, ?, 'chat_agent', 'running', '[]', ?)
                        """,
                        (resumed_task_id, uid, target_space_id, f"续跑：{clean_title[:52]}", now),
                    )

        updated = conn.execute(
            "SELECT * FROM approvals WHERE id = ? AND user_id = ?",
            (approval_id, uid),
        ).fetchone()

    if resumed_task_id:
        agent_runner.spawn_approval_resume_task(
            task_id=resumed_task_id,
            space_id=target_space_id,
            user_msg_id=resume_source_msg_id,
            provider_id=resume_provider_id,
            user_id=uid,
            resume_context={
                "approval_id": approval_id,
                "action_type": apr["action_type"],
                "payload": updated_payload,
                "execution_result": exec_result,
                "resume_depth": prev_resume_depth + 1,
            },
        )

    approval_out = {k: v for k, v in dict(updated).items() if k != "payload_json"}
    approval_out["payload"] = updated_payload

    return {
        "ok": True,
        "approval": approval_out,
        "result": exec_result,
        "resumed_task_id": resumed_task_id,
        "resume_skipped_reason": resume_skipped_reason,
    }
