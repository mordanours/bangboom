from __future__ import annotations

import asyncio
import json
import logging
from datetime import datetime, timedelta
from typing import Any

import httpx
from croniter import croniter

from app import config
from app.db.database import get_conn, new_id
from app.services.notifier import dispatch_notification

logger = logging.getLogger("mini-muse.scheduler")
_MISFIRE_LIMIT = timedelta(hours=12)
_LATE_BADGE_THRESHOLD = timedelta(minutes=5)


def _next_cron_iso(cron_expr: str, base_dt: datetime) -> str:
    itr = croniter(cron_expr, base_dt)
    nxt: datetime = itr.get_next(datetime)
    if nxt.tzinfo is None:
        nxt = nxt.replace(tzinfo=config.CST)
    return nxt.astimezone(config.CST).isoformat(timespec="seconds")


def _insert_system_card(
    conn,
    *,
    user_id: str,
    space_id: str | None,
    content: str,
    card_payload: dict[str, Any],
    now_iso: str,
) -> None:
    conn.execute(
        """
        INSERT INTO messages (id, user_id, space_id, task_id, role, content, attachments_json, created_at)
        VALUES (?, ?, ?, NULL, 'system_card', ?, ?, ?)
        """,
        (new_id("msg"), user_id, space_id, content, json.dumps([card_payload], ensure_ascii=False), now_iso),
    )


async def run_scheduler_tick(
    now: datetime | None = None,
    transport: httpx.AsyncBaseTransport | None = None,
) -> dict[str, int]:
    current = (now or config.now_cst()).astimezone(config.CST)
    now_iso = current.isoformat(timespec="seconds")

    with get_conn() as conn:
        rows = conn.execute(
            """
            SELECT r.* FROM reminders r
            JOIN users u ON u.id = r.user_id
            WHERE r.status = 'pending' AND u.enabled = 1
            ORDER BY r.trigger_at ASC
            """
        ).fetchall()

    due_rows = []
    for row in rows:
        try:
            trig_dt = config.parse_cst_iso(row["trigger_at"])
        except Exception:
            continue
        if trig_dt <= current:
            due_rows.append((dict(row), trig_dt))

    stats = {"sent": 0, "expired": 0, "retried": 0, "failed": 0}

    for rem, trig_dt in due_rows:
        try:
            owner_uid = config.validate_user_id(str(rem.get("user_id") or config.DEFAULT_ADMIN_USER_ID))
        except ValueError:
            logger.warning("Skipping reminder %s with invalid user_id=%r", rem.get("id"), rem.get("user_id"))
            stats["failed"] += 1
            continue

        age = current - trig_dt
        rem_id = rem["id"]
        space_id = rem.get("space_id")
        artifact_id = rem.get("artifact_id")

        with config.user_scope(owner_uid):
            if age > _MISFIRE_LIMIT:
                with get_conn() as conn:
                    if rem["kind"] == "cron" and rem.get("cron_expr"):
                        try:
                            next_iso = _next_cron_iso(rem["cron_expr"], current)
                            conn.execute(
                                "UPDATE reminders SET trigger_at = ?, last_error = ? WHERE id = ? AND user_id = ?",
                                (next_iso, "停机超过 12 小时，已跳过过期周期", rem_id, owner_uid),
                            )
                        except Exception as exc:
                            conn.execute(
                                "UPDATE reminders SET status = 'failed', last_error = ? WHERE id = ? AND user_id = ?",
                                (str(exc), rem_id, owner_uid),
                            )
                    else:
                        conn.execute(
                            "UPDATE reminders SET status = 'expired', last_error = ? WHERE id = ? AND user_id = ?",
                            ("错过提醒时间超过 12 小时，已自动标为过期（避免扰民）", rem_id, owner_uid),
                        )
                        _insert_system_card(
                            conn,
                            user_id=owner_uid,
                            space_id=space_id,
                            content=f"提醒已过期未补发：{rem['title']}",
                            card_payload={
                                "card_type": "reminder_expired",
                                "reminder_id": rem_id,
                                "title": rem["title"],
                                "trigger_at": rem["trigger_at"],
                            },
                            now_iso=now_iso,
                        )
                stats["expired"] += 1
                continue

            late_prefix = "[延迟补发] " if age > _LATE_BADGE_THRESHOLD else ""
            title = f"{late_prefix}⏰ {rem['title']}"
            link_url = config.APP_PUBLIC_URL
            if space_id:
                link_url = f"{config.APP_PUBLIC_URL}/?space={space_id}"
            elif artifact_id:
                link_url = f"{config.APP_PUBLIC_URL}/?artifact={artifact_id}"

            detail = rem.get("detail") or "请在 BangBoom 中查看详情。"
            channels = json.loads(rem.get("channels_json") or '["feishu","bark","web"]')
            if "bark" not in channels:
                channels.append("bark")

            dispatch_res = await dispatch_notification(
                title=title,
                markdown_body=f"**提醒时间**：{rem['trigger_at']}\n\n{detail}",
                plain_body=f"{detail} ({rem['trigger_at']})",
                channels=channels,
                link_url=link_url,
                color="orange" if late_prefix else "blue",
                transport=transport,
            )

            with get_conn() as conn:
                if dispatch_res["all_external_failed"]:
                    err_msg = "; ".join(dispatch_res["errors"])[:400]
                    retry_count = int(rem.get("retry_count") or 0) + 1
                    if retry_count < 3:
                        retry_at = (current + timedelta(minutes=2)).isoformat(timespec="seconds")
                        conn.execute(
                            """
                            UPDATE reminders SET retry_count = ?, trigger_at = ?, last_error = ?
                            WHERE id = ? AND user_id = ?
                            """,
                            (retry_count, retry_at, err_msg, rem_id, owner_uid),
                        )
                        stats["retried"] += 1
                    else:
                        conn.execute(
                            """
                            UPDATE reminders SET status = 'failed', retry_count = ?, last_error = ?
                            WHERE id = ? AND user_id = ?
                            """,
                            (retry_count, err_msg, rem_id, owner_uid),
                        )
                        stats["failed"] += 1
                else:
                    if rem["kind"] == "cron" and rem.get("cron_expr"):
                        next_iso = _next_cron_iso(rem["cron_expr"], current)
                        conn.execute(
                            """
                            UPDATE reminders
                            SET trigger_at = ?, last_triggered_at = ?, retry_count = 0, last_error = NULL
                            WHERE id = ? AND user_id = ?
                            """,
                            (next_iso, now_iso, rem_id, owner_uid),
                        )
                    else:
                        conn.execute(
                            """
                            UPDATE reminders
                            SET status = 'sent', last_triggered_at = ?, retry_count = 0, last_error = NULL
                            WHERE id = ? AND user_id = ?
                            """,
                            (now_iso, rem_id, owner_uid),
                        )
                    _insert_system_card(
                        conn,
                        user_id=owner_uid,
                        space_id=space_id,
                        content=f"{title}\n{detail}".strip(),
                        card_payload={
                            "card_type": "reminder_fired",
                            "reminder_id": rem_id,
                            "title": title,
                            "detail": detail,
                            "artifact_id": artifact_id,
                            "space_id": space_id,
                            "fired_at": now_iso,
                        },
                        now_iso=now_iso,
                    )
                    stats["sent"] += 1

    # Also execute any due 24h autonomous scheduled jobs (Phase C1).
    try:
        from app.services.scheduled_jobs import run_due_scheduled_jobs

        job_stats = await run_due_scheduled_jobs(now=current, transport=transport)
        stats["jobs_ran"] = job_stats.get("ran", 0)
        stats["jobs_unchanged"] = job_stats.get("unchanged", 0)
        stats["jobs_failed"] = job_stats.get("failed", 0)
        stats["jobs_budget_exceeded"] = job_stats.get("budget_exceeded", 0)
    except Exception as exc:
        logger.exception("Scheduled jobs tick failed: %s", exc)
        stats["jobs_failed"] = stats.get("jobs_failed", 0) + 1

    return stats


async def scheduler_loop(stop_event: asyncio.Event, interval_seconds: float = 15.0) -> None:
    logger.info("BangBoom reminder scheduler started (interval=%.1fs, tz=Asia/Shanghai)", interval_seconds)
    while not stop_event.is_set():
        try:
            await run_scheduler_tick()
        except Exception as exc:
            logger.exception("Scheduler tick failed: %s", exc)
        try:
            await asyncio.wait_for(stop_event.wait(), timeout=interval_seconds)
        except asyncio.TimeoutError:
            continue
