from __future__ import annotations

import json

from fastapi import APIRouter, Depends, HTTPException, Query, status
from fastapi.responses import StreamingResponse

from app import config
from app.db.database import get_conn, new_id
from app.models.schemas import ChatSendRequest
from app.services.agent_runner import (
    can_access_task,
    get_or_create_bus,
    spawn_agent_task,
    subscribe_task_sse,
)
from app.services.llm_router import (
    ProviderNotConfiguredError,
    QuotaExceededError,
    check_user_quota,
    load_provider,
)
from app.services.security import require_auth

router = APIRouter(prefix="/api", tags=["chat"], dependencies=[Depends(require_auth)])


def _serialize_message(row: dict) -> dict:
    return {
        "id": row["id"],
        "space_id": row["space_id"],
        "task_id": row["task_id"],
        "role": row["role"],
        "content": row["content"],
        "attachments": json.loads(row.get("attachments_json") or "[]"),
        "model_used": row.get("model_used"),
        "input_tokens": int(row.get("input_tokens") or 0),
        "output_tokens": int(row.get("output_tokens") or 0),
        "created_at": row["created_at"],
    }


@router.get("/messages")
async def list_messages(
    space_id: str | None = Query(default=None),
    limit: int = Query(default=100, ge=1, le=500),
    user: dict = Depends(require_auth),
) -> dict:
    uid = user["user_id"]
    with get_conn() as conn:
        if not space_id or space_id == "main":
            rows = conn.execute(
                """
                SELECT * FROM messages
                WHERE user_id = ? AND space_id IS NULL
                ORDER BY created_at DESC
                LIMIT ?
                """,
                (uid, limit),
            ).fetchall()
        else:
            exists = conn.execute(
                "SELECT id FROM spaces WHERE id = ? AND user_id = ?",
                (space_id, uid),
            ).fetchone()
            if not exists:
                raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="目标空间不存在")
            rows = conn.execute(
                """
                SELECT * FROM messages
                WHERE user_id = ? AND space_id = ?
                ORDER BY created_at DESC
                LIMIT ?
                """,
                (uid, space_id, limit),
            ).fetchall()
    return {"messages": [_serialize_message(dict(r)) for r in reversed(rows)]}


@router.post("/chat/send")
async def send_chat_message(
    body: ChatSendRequest,
    user: dict = Depends(require_auth),
) -> dict:
    uid = user["user_id"]
    space_id = (body.space_id or "").strip() or None
    if space_id == "main":
        space_id = None

    try:
        resolved_provider = load_provider(body.provider_id, user_id=uid)
    except ProviderNotConfiguredError:
        resolved_provider = None
    if resolved_provider and resolved_provider.get("is_shared"):
        try:
            check_user_quota(user_id=uid)
        except QuotaExceededError as exc:
            raise HTTPException(
                status_code=status.HTTP_402_PAYMENT_REQUIRED,
                detail=str(exc),
            ) from exc

    with get_conn() as conn:
        if space_id:
            exists = conn.execute(
                "SELECT id FROM spaces WHERE id = ? AND user_id = ?",
                (space_id, uid),
            ).fetchone()
            if not exists:
                raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="目标空间不存在")

        now = config.now_cst_iso()
        user_msg_id = new_id("msg")
        task_id = new_id("tsk")
        user_attachments = [
            {"card_type": "artifact_ref", "artifact_id": aid}
            for aid in body.attachment_ids
        ]

        conn.execute(
            """
            INSERT INTO messages
            (id, user_id, space_id, task_id, role, content, attachments_json, created_at)
            VALUES (?, ?, ?, ?, 'user', ?, ?, ?)
            """,
            (user_msg_id, uid, space_id, task_id, body.content.strip(), json.dumps(user_attachments, ensure_ascii=False), now),
        )
        conn.execute(
            """
            INSERT INTO tasks (id, user_id, space_id, title, kind, status, steps_json, created_at)
            VALUES (?, ?, ?, ?, 'chat_agent', 'running', '[]', ?)
            """,
            (task_id, uid, space_id, body.content.strip()[:60], now),
        )
        row = conn.execute(
            "SELECT * FROM messages WHERE id = ? AND user_id = ?",
            (user_msg_id, uid),
        ).fetchone()

    get_or_create_bus(task_id)
    spawn_agent_task(
        task_id=task_id,
        space_id=space_id,
        user_msg_id=user_msg_id,
        attachment_ids=body.attachment_ids,
        provider_id=body.provider_id,
        user_id=uid,
    )

    return {
        "task_id": task_id,
        "message": _serialize_message(dict(row)),
    }


@router.get("/tasks/{task_id}/stream")
async def stream_task_events(
    task_id: str,
    user: dict = Depends(require_auth),
):
    uid = user["user_id"]
    if not can_access_task(task_id, uid):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="任务不存在")
    return StreamingResponse(
        subscribe_task_sse(task_id),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )
