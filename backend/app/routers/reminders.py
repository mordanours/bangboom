from __future__ import annotations

import json

from croniter import croniter
from fastapi import APIRouter, Depends, HTTPException, Query, status

from app import config
from app.db.database import get_conn, new_id
from app.models.schemas import ReminderCreateRequest, ReminderUpdateRequest
from app.services.security import require_auth

router = APIRouter(prefix="/api/reminders", tags=["reminders"], dependencies=[Depends(require_auth)])


def _serialize_reminder(row: dict) -> dict:
    return {
        **row,
        "channels": json.loads(row.get("channels_json") or '["feishu","web"]'),
    }


def _normalize_trigger_iso(raw: str) -> str:
    try:
        dt = config.parse_cst_iso(raw)
        return dt.isoformat(timespec="seconds")
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"提醒时间格式无效，请使用 ISO 8601（东八区），例如 2026-12-27T20:00:00+08:00: {exc}",
        ) from exc


@router.get("")
async def list_reminders(
    status_filter: str | None = Query(default=None, alias="status"),
    space_id: str | None = Query(default=None),
) -> dict:
    clauses: list[str] = []
    params: list = []
    if status_filter:
        clauses.append("status = ?")
        params.append(status_filter)
    if space_id == "main":
        clauses.append("space_id IS NULL")
    elif space_id:
        clauses.append("space_id = ?")
        params.append(space_id)

    where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    with get_conn() as conn:
        rows = conn.execute(
            f"SELECT * FROM reminders {where_sql} ORDER BY CASE status WHEN 'pending' THEN 0 ELSE 1 END, trigger_at ASC",
            params,
        ).fetchall()
    return {"reminders": [_serialize_reminder(dict(r)) for r in rows]}


@router.post("")
async def create_reminder(body: ReminderCreateRequest) -> dict:
    trigger_iso = _normalize_trigger_iso(body.trigger_at)
    if body.kind == "cron":
        if not body.cron_expr or not croniter.is_valid(body.cron_expr):
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="周期提醒的 cron_expr 无效")
    rem_id = new_id("rem")
    now = config.now_cst_iso()
    with get_conn() as conn:
        conn.execute(
            """
            INSERT INTO reminders
            (id, space_id, artifact_id, title, detail, kind, trigger_at, cron_expr, channels_json, status, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'pending', ?)
            """,
            (
                rem_id,
                body.space_id or None,
                body.artifact_id or None,
                body.title.strip(),
                body.detail.strip(),
                body.kind,
                trigger_iso,
                body.cron_expr.strip() if body.cron_expr else None,
                json.dumps(body.channels, ensure_ascii=False),
                now,
            ),
        )
        row = conn.execute("SELECT * FROM reminders WHERE id = ?", (rem_id,)).fetchone()
    return _serialize_reminder(dict(row))


@router.patch("/{reminder_id}")
async def update_reminder(reminder_id: str, body: ReminderUpdateRequest) -> dict:
    with get_conn() as conn:
        existing = conn.execute("SELECT * FROM reminders WHERE id = ?", (reminder_id,)).fetchone()
        if not existing:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="提醒不存在")
        cur = dict(existing)
        new_trigger = _normalize_trigger_iso(body.trigger_at) if body.trigger_at is not None else cur["trigger_at"]
        new_kind = body.kind if body.kind is not None else cur["kind"]
        new_cron = body.cron_expr if body.cron_expr is not None else cur["cron_expr"]
        if new_kind == "cron" and (not new_cron or not croniter.is_valid(new_cron)):
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="周期提醒的 cron_expr 无效")

        conn.execute(
            """
            UPDATE reminders SET
                title = ?,
                detail = ?,
                trigger_at = ?,
                kind = ?,
                cron_expr = ?,
                status = ?,
                space_id = ?
            WHERE id = ?
            """,
            (
                body.title.strip() if body.title is not None else cur["title"],
                body.detail.strip() if body.detail is not None else cur["detail"],
                new_trigger,
                new_kind,
                new_cron,
                body.status if body.status is not None else cur["status"],
                (body.space_id or None) if body.space_id is not None else cur["space_id"],
                reminder_id,
            ),
        )
        row = conn.execute("SELECT * FROM reminders WHERE id = ?", (reminder_id,)).fetchone()
    return _serialize_reminder(dict(row))


@router.delete("/{reminder_id}")
async def delete_reminder(reminder_id: str) -> dict:
    with get_conn() as conn:
        cur = conn.execute("DELETE FROM reminders WHERE id = ?", (reminder_id,))
        if cur.rowcount == 0:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="提醒不存在")
    return {"ok": True, "deleted_id": reminder_id}
