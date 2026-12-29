from __future__ import annotations

import json
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, status

from app import config
from app.db.database import get_conn, new_id
from app.models.schemas import ApprovalResolveRequest
from app.services import agent_runner, pc_bridge, sandbox_runner
from app.services.artifacts_store import delete_artifact_hard
from app.services.llm_router import (
    AccountExpiredError,
    ProviderNotConfiguredError,
    QuotaExceededError,
    check_user_quota,
    load_provider,
)
from app.services.security import decrypt_secret, require_auth
from app.services.tools import (
    SPACE_GRANTABLE_ACTION_TYPES,
    SPACE_GRANT_TTL_DAYS,
    _validate_http_url,
    grant_space_action,
    list_space_action_grants,
    resolve_task_chain_id,
    revoke_space_action_grant,
    scrub_sensitive_data,
    scrub_sensitive_text,
)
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
        sbx_res.pop("mounted_files", None)
        saved_artifacts = list(sbx_res.get("saved_artifacts") or [])
        exec_result = {"executed": True, "action_type": "run_cloud_sandbox", **sbx_res}
        status_label = "成功" if sbx_res.get("ok") else ("超时" if sbx_res.get("timed_out") else "失败")
        parts = [
            f"🧪 云端沙箱执行{status_label}（exit={sbx_res.get('exit_code')}，耗时 {sbx_res.get('duration_ms', 0)}ms）"
        ]
        if saved_artifacts:
            saved_desc = "、".join(
                f"《{a.get('title') or a.get('artifact_id')}》（{a.get('artifact_id')}，{a.get('size_bytes', 0)} 字节）"
                for a in saved_artifacts
            )
            parts.append(f"已自动落盘文档：{saved_desc}")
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
    can_space_grant = item["action_type"] in SPACE_GRANTABLE_ACTION_TYPES
    item["supports_task_grant"] = can_space_grant
    item["supports_space_grant"] = can_space_grant
    return item


def _strip_resume_prefix(title: Any) -> str:
    text = str(title or "").strip()
    while text.startswith("续跑：") or text.startswith("续跑:"):
        text = text[3:].strip()
    return text


def _reconcile_orphaned_waiting_tasks(conn, uid: str) -> None:
    """Close waiting_approval tasks that no longer have any pending approvals."""
    orphans = conn.execute(
        """
        SELECT id FROM tasks
        WHERE user_id = ?
          AND status = 'waiting_approval'
          AND NOT EXISTS (
              SELECT 1 FROM approvals a
              WHERE a.task_id = tasks.id
                AND a.user_id = tasks.user_id
                AND a.status = 'pending'
          )
        """,
        (uid,),
    ).fetchall()
    if not orphans:
        return
    now = config.now_cst_iso()
    orphan_ids = [r["id"] for r in orphans]
    placeholders = ",".join("?" for _ in orphan_ids)
    conn.execute(
        f"""
        UPDATE tasks
        SET status = 'succeeded', finished_at = COALESCE(finished_at, ?)
        WHERE user_id = ? AND id IN ({placeholders})
        """,
        (now, uid, *orphan_ids),
    )


def _deserialize_task_row(row: Any) -> dict[str, Any]:
    item = dict(row)
    item["steps"] = json.loads(item.get("steps_json") or "[]")
    return item


def _group_tasks_by_chain(
    raw_tasks: list[dict[str, Any]],
    pending_by_task: dict[str, list[dict[str, Any]]],
) -> list[dict[str, Any]]:
    """Merge approval-resumed child tasks into their root task chain so the log stays clean."""
    chronological = sorted(raw_tasks, key=lambda t: (t.get("created_at") or "", t.get("id") or ""))
    roots_by_id: dict[str, dict[str, Any]] = {}
    root_order: list[str] = []
    children_by_root: dict[str, list[dict[str, Any]]] = {}
    deferred_children: list[dict[str, Any]] = []

    # Pass 1: register all explicit root tasks first so same-second child IDs never precede their root.
    for t in chronological:
        tid = str(t["id"])
        raw_root = str(t.get("root_task_id") or "").strip()
        raw_title = str(t.get("title") or "").strip()
        is_explicit_child = bool(raw_root and raw_root != tid)
        is_legacy_child = not raw_root and (raw_title.startswith("续跑：") or raw_title.startswith("续跑:"))
        if is_explicit_child or is_legacy_child:
            deferred_children.append(t)
            continue
        roots_by_id[tid] = t
        root_order.append(tid)
        children_by_root[tid] = []

    # Pass 2: attach explicit children and legacy "续跑：" rows to their root task.
    for t in deferred_children:
        tid = str(t["id"])
        raw_root = str(t.get("root_task_id") or "").strip()
        raw_title = str(t.get("title") or "").strip()

        if raw_root and raw_root != tid:
            if raw_root in roots_by_id:
                children_by_root[raw_root].append(t)
                continue
            # Missing root (e.g. older than window or deleted): promote as standalone chain root with clean title.
            roots_by_id[tid] = t
            root_order.append(tid)
            children_by_root[tid] = []
            continue

        # Legacy resumed rows created before root_task_id existed: title starts with "续跑："
        base_title = _strip_resume_prefix(raw_title)
        matched_root_id: str | None = None
        if base_title:
            for cand_id in reversed(root_order):
                cand = roots_by_id[cand_id]
                if cand.get("space_id") != t.get("space_id"):
                    continue
                if (cand.get("created_at") or "") > (t.get("created_at") or ""):
                    continue
                cand_title = _strip_resume_prefix(cand.get("title"))
                if cand_title == base_title or cand_title.startswith(base_title) or base_title.startswith(cand_title[:48]):
                    matched_root_id = cand_id
                    break
        if matched_root_id:
            children_by_root[matched_root_id].append(t)
            continue

        roots_by_id[tid] = t
        root_order.append(tid)
        children_by_root[tid] = []

    merged: list[dict[str, Any]] = []
    for root_id in root_order:
        root = roots_by_id[root_id]
        children = children_by_root.get(root_id, [])
        all_members = [root, *children]
        chain_task_ids = [str(m["id"]) for m in all_members]
        pending_ids = [
            str(a["id"])
            for member_id in chain_task_ids
            for a in pending_by_task.get(member_id, [])
        ]

        latest = all_members[-1]
        if any(m.get("status") == "running" for m in all_members):
            agg_status = "running"
        elif pending_ids:
            agg_status = "waiting_approval"
        else:
            agg_status = str(latest.get("status") or "succeeded")
            if agg_status == "waiting_approval":
                agg_status = "succeeded"

        total_tokens = sum(int(m.get("token_total") or 0) for m in all_members)
        latest_activity_at = max(str(m.get("created_at") or "") for m in all_members)
        finished_at = None if agg_status in {"running", "waiting_approval"} else latest.get("finished_at")
        error_text = latest.get("error_text") or root.get("error_text")

        resumed_items = [
            {
                "id": str(c["id"]),
                "parent_task_id": c.get("parent_task_id") or root_id,
                "root_task_id": root_id,
                "status": "succeeded"
                if (c.get("status") == "waiting_approval" and not pending_by_task.get(str(c["id"])))
                else c.get("status"),
                "steps": c.get("steps") or [],
                "error_text": c.get("error_text"),
                "token_total": int(c.get("token_total") or 0),
                "created_at": c.get("created_at"),
                "finished_at": c.get("finished_at"),
                "resume_index": idx,
            }
            for idx, c in enumerate(children, start=1)
        ]

        clean_root_title = _strip_resume_prefix(root.get("title")) or "后台任务"
        entry = {
            **root,
            "title": clean_root_title,
            "parent_task_id": None,
            "root_task_id": root_id,
            "chain_id": root_id,
            "chain_task_ids": chain_task_ids,
            "pending_approval_ids": pending_ids,
            "status": agg_status,
            "error_text": error_text,
            "token_total": total_tokens,
            "finished_at": finished_at,
            "resumed_tasks": resumed_items,
            "latest_activity_at": latest_activity_at,
        }
        merged.append(entry)

    merged.sort(key=lambda item: (item.get("latest_activity_at") or "", item.get("id") or ""), reverse=True)
    return merged[:40]


@router.get("/activity/badge")
async def get_activity_badge(user: dict = Depends(require_auth)) -> dict:
    uid = user["user_id"]
    with get_conn() as conn:
        _reconcile_orphaned_waiting_tasks(conn, uid)
        pending_approvals = conn.execute(
            "SELECT COUNT(*) AS c FROM approvals WHERE user_id = ? AND status = 'pending'",
            (uid,),
        ).fetchone()["c"]
        running_tasks = conn.execute(
            "SELECT COUNT(DISTINCT COALESCE(root_task_id, id)) AS c FROM tasks WHERE user_id = ? AND status = 'running'",
            (uid,),
        ).fetchone()["c"]
        waiting_approval_tasks = conn.execute(
            "SELECT COUNT(DISTINCT COALESCE(root_task_id, id)) AS c FROM tasks WHERE user_id = ? AND status = 'waiting_approval'",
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
        _reconcile_orphaned_waiting_tasks(conn, uid)
        approvals = [
            _serialize_approval_row(r)
            for r in conn.execute(
                "SELECT * FROM approvals WHERE user_id = ? ORDER BY CASE status WHEN 'pending' THEN 0 ELSE 1 END, created_at DESC LIMIT 50",
                (uid,),
            ).fetchall()
        ]
        pending_approvals_total = conn.execute(
            "SELECT COUNT(*) AS c FROM approvals WHERE user_id = ? AND status = 'pending'",
            (uid,),
        ).fetchone()["c"]
        raw_task_rows = conn.execute(
            "SELECT * FROM tasks WHERE user_id = ? ORDER BY created_at DESC LIMIT 80",
            (uid,),
        ).fetchall()
        raw_tasks = [_deserialize_task_row(r) for r in raw_task_rows]
        fetched_ids = {str(t["id"]) for t in raw_tasks}
        missing_roots = sorted(
            {
                str(t["root_task_id"])
                for t in raw_tasks
                if t.get("root_task_id") and str(t["root_task_id"]) not in fetched_ids
            }
        )
        if missing_roots:
            placeholders = ",".join("?" for _ in missing_roots)
            extra_rows = conn.execute(
                f"SELECT * FROM tasks WHERE user_id = ? AND id IN ({placeholders})",
                (uid, *missing_roots),
            ).fetchall()
            raw_tasks.extend(_deserialize_task_row(r) for r in extra_rows)

        reminders = [
            {**dict(r), "channels": json.loads(r["channels_json"] or "[]")}
            for r in conn.execute(
                "SELECT * FROM reminders WHERE user_id = ? ORDER BY CASE status WHEN 'pending' THEN 0 WHEN 'expired' THEN 1 ELSE 2 END, trigger_at ASC LIMIT 60",
                (uid,),
            ).fetchall()
        ]
    pending_by_task: dict[str, list[dict[str, Any]]] = {}
    for apr in approvals:
        if apr["status"] == "pending":
            pending_by_task.setdefault(str(apr["task_id"]), []).append(apr)
    tasks = _group_tasks_by_chain(raw_tasks, pending_by_task)

    from app.services.scheduled_jobs import list_scheduled_jobs

    scheduled_jobs = list_scheduled_jobs()
    pending_reminders_count = sum(1 for r in reminders if r["status"] == "pending")
    active_jobs_count = sum(1 for j in scheduled_jobs if j["enabled"])
    return {
        "approvals": approvals,
        "tasks": tasks,
        "reminders": reminders,
        "scheduled_jobs": scheduled_jobs,
        "counts": {
            "pending_approvals": int(pending_approvals_total),
            "pending_reminders": pending_reminders_count,
            "running_tasks": sum(1 for t in tasks if t["status"] == "running"),
            "waiting_approval_tasks": sum(1 for t in tasks if t["status"] == "waiting_approval"),
            "active_jobs": active_jobs_count,
        },
    }


@router.get("/approvals/grants")
async def get_approval_grants(user: dict = Depends(require_auth)) -> dict:
    uid = user["user_id"]
    grants = list_space_action_grants(user_id=uid)
    return {"grants": grants, "ttl_days": SPACE_GRANT_TTL_DAYS}


@router.delete("/approvals/grants/{grant_id}")
async def delete_approval_grant(
    grant_id: str,
    user: dict = Depends(require_auth),
) -> dict:
    uid = user["user_id"]
    revoked = revoke_space_action_grant(grant_id, user_id=uid)
    if not revoked:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="授权记录不存在")
    return {"ok": True, "revoked_id": grant_id}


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
    effective_grant_scope: str | None = None
    if body.decision == "approve":
        if body.grant_scope in ("space", "task") and apr["action_type"] in SPACE_GRANTABLE_ACTION_TYPES:
            effective_grant_scope = "space"
        else:
            effective_grant_scope = "once"
        persisted_payload["grant_scope"] = effective_grant_scope
    updated_payload = _mask_approval_payload_for_view(apr["action_type"], persisted_payload)
    target_space_id = apr.get("space_id") or payload.get("space_id") or None
    if target_space_id == "main":
        target_space_id = None

    resumed_task_id: str | None = None
    resume_skipped_reason: str | None = None
    task_chain_id = str(payload.get("task_chain_id") or "").strip()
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

    created_grant: dict[str, Any] | None = None
    with get_conn() as conn:
        if not task_chain_id:
            task_chain_id = resolve_task_chain_id(apr["task_id"], user_id=uid, conn=conn)
        if target_space_id:
            owns_space = conn.execute(
                "SELECT id FROM spaces WHERE id = ? AND user_id = ?",
                (target_space_id, uid),
            ).fetchone()
            if not owns_space:
                target_space_id = None
        if effective_grant_scope == "space":
            created_grant = grant_space_action(
                space_id=target_space_id,
                action_type=apr["action_type"],
                source_approval_id=approval_id,
                user_id=uid,
                conn=conn,
            )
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
                except AccountExpiredError:
                    resume_skipped_reason = "account_expired"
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

                    root_task_row = conn.execute(
                        "SELECT title FROM tasks WHERE id = ? AND user_id = ?",
                        (task_chain_id, uid),
                    ).fetchone()
                    orig_task_row = (
                        root_task_row
                        if root_task_row
                        else conn.execute(
                            "SELECT title FROM tasks WHERE id = ? AND user_id = ?",
                            (apr["task_id"], uid),
                        ).fetchone()
                    )
                    raw_title = str((orig_task_row["title"] if orig_task_row else "") or apr.get("risk_reason") or "后台任务").strip()
                    clean_title = _strip_resume_prefix(raw_title) or "后台任务"
                    resumed_task_id = new_id("tsk")
                    conn.execute(
                        """
                        INSERT INTO tasks
                        (id, user_id, space_id, parent_task_id, root_task_id, title, kind, status, steps_json, created_at)
                        VALUES (?, ?, ?, ?, ?, ?, 'chat_agent', 'running', '[]', ?)
                        """,
                        (resumed_task_id, uid, target_space_id, apr["task_id"], task_chain_id, clean_title[:60], now),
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
                "task_chain_id": task_chain_id,
            },
        )

    approval_out = {k: v for k, v in dict(updated).items() if k != "payload_json"}
    approval_out["payload"] = updated_payload
    can_space_grant = approval_out["action_type"] in SPACE_GRANTABLE_ACTION_TYPES
    approval_out["supports_task_grant"] = can_space_grant
    approval_out["supports_space_grant"] = can_space_grant

    return {
        "ok": True,
        "approval": approval_out,
        "result": exec_result,
        "grant_scope": effective_grant_scope,
        "grant_space_id": target_space_id,
        "grant": created_grant,
        "task_chain_id": task_chain_id,
        "resumed_task_id": resumed_task_id,
        "resume_skipped_reason": resume_skipped_reason,
    }
