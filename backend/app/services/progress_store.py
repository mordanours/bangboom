from __future__ import annotations

import json
from typing import Any

from app import config
from app.db.database import get_conn, new_id

VALID_STATUSES = {"pending", "in_progress", "done", "failed", "skipped"}
MAX_HISTORY = 20
MAX_LESSONS = 200


def compute_metrics(plan: dict[str, Any] | None) -> dict[str, Any]:
    if not plan or not plan.get("steps"):
        return {
            "total": 0,
            "done": 0,
            "failed": 0,
            "skipped": 0,
            "in_progress": 0,
            "pending": 0,
            "completed": 0,
            "percent": 0,
            "elapsed_sec": 0,
        }
    steps = plan["steps"]
    counts = {k: 0 for k in VALID_STATUSES}
    for s in steps:
        st = str(s.get("status", "pending")).lower()
        if st not in counts:
            st = "pending"
        counts[st] += 1
    total = len(steps)
    completed = counts["done"] + counts["skipped"]
    percent = round((completed / total) * 100) if total > 0 else 0
    elapsed_sec = 0
    try:
        start = config.parse_cst_iso(plan["created_at"])
        end = config.parse_cst_iso(plan["finished_at"]) if plan.get("finished_at") else config.now_cst()
        elapsed_sec = max(0, int((end - start).total_seconds()))
    except Exception:
        pass
    return {
        "total": total,
        "done": counts["done"],
        "failed": counts["failed"],
        "skipped": counts["skipped"],
        "in_progress": counts["in_progress"],
        "pending": counts["pending"],
        "completed": completed,
        "percent": percent,
        "elapsed_sec": elapsed_sec,
    }


def _deserialize_plan(row: dict[str, Any]) -> dict[str, Any]:
    steps = json.loads(row.get("steps_json") or "[]")
    out = {
        "id": row["id"],
        "space_id": row.get("space_id"),
        "task_id": row.get("task_id"),
        "title": row["title"],
        "goal": row.get("goal") or "",
        "steps": steps,
        "status": row["status"],
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
        "finished_at": row.get("finished_at"),
    }
    out["metrics"] = compute_metrics(out)
    return out


def _deserialize_lesson(row: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": row["id"],
        "space_id": row.get("space_id"),
        "task_title": row.get("task_title") or "",
        "step_title": row.get("step_title") or "",
        "mistake": row["mistake"],
        "rule": row["rule"],
        "scope": row.get("scope") or "project",
        "resolved": bool(row.get("resolved")),
        "created_at": row["created_at"],
    }


def _normalize_step(item: Any, idx: int, now: str) -> dict[str, Any]:
    if isinstance(item, str):
        return {
            "id": idx,
            "title": item.strip(),
            "status": "pending",
            "summary": "",
            "mistake": "",
            "lesson": "",
            "started_at": None,
            "completed_at": None,
        }
    if isinstance(item, dict):
        st = str(item.get("status", "pending")).strip().lower()
        if st not in VALID_STATUSES:
            st = "pending"
        return {
            "id": idx,
            "title": str(item.get("title", f"步骤 {idx}")).strip(),
            "status": st,
            "summary": str(item.get("summary", "") or "").strip(),
            "mistake": str(item.get("mistake", "") or "").strip(),
            "lesson": str(item.get("lesson", "") or "").strip(),
            "started_at": now if st == "in_progress" else None,
            "completed_at": now if st in {"done", "failed", "skipped"} else None,
        }
    return {
        "id": idx,
        "title": str(item).strip(),
        "status": "pending",
        "summary": "",
        "mistake": "",
        "lesson": "",
        "started_at": None,
        "completed_at": None,
    }


def _find_step(steps: list[dict[str, Any]], selector: Any) -> dict[str, Any] | None:
    if isinstance(selector, int) or (isinstance(selector, str) and selector.strip().isdigit()):
        target_id = int(selector)
        for s in steps:
            if s.get("id") == target_id:
                return s
    needle = str(selector or "").strip().lower()
    if not needle:
        return None
    for s in steps:
        if s.get("title", "").strip().lower() == needle:
            return s
    for s in steps:
        if needle in s.get("title", "").strip().lower():
            return s
    return None


def _resolve_uid(user_id: str | None = None) -> str:
    return config.validate_user_id(user_id) if user_id else config.get_current_user_id()


def _append_lesson_tx(
    conn,
    *,
    mistake: str,
    rule: str,
    task_title: str = "",
    step_title: str = "",
    scope: str = "project",
    space_id: str | None = None,
    user_id: str | None = None,
) -> dict[str, Any]:
    uid = _resolve_uid(user_id)
    norm_scope = "global" if scope == "global" else "project"
    lid = new_id("les")
    now = config.now_cst_iso()
    conn.execute(
        """
        INSERT INTO progress_lessons
        (id, user_id, space_id, task_title, step_title, mistake, rule, scope, resolved, created_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, 0, ?)
        """,
        (
            lid,
            uid,
            space_id,
            task_title.strip(),
            step_title.strip(),
            (mistake or rule).strip(),
            (rule or mistake).strip(),
            norm_scope,
            now,
        ),
    )
    row = conn.execute(
        "SELECT * FROM progress_lessons WHERE id = ? AND user_id = ?",
        (lid, uid),
    ).fetchone()
    return _deserialize_lesson(dict(row))


def build_snapshot(user_id: str | None = None) -> dict[str, Any]:
    uid = _resolve_uid(user_id)
    with get_conn() as conn:
        active_row = conn.execute(
            "SELECT * FROM progress_plans WHERE status = 'active' AND user_id = ? ORDER BY updated_at DESC LIMIT 1",
            (uid,),
        ).fetchone()
        hist_rows = conn.execute(
            "SELECT * FROM progress_plans WHERE status = 'archived' AND user_id = ? ORDER BY updated_at DESC LIMIT ?",
            (uid, MAX_HISTORY),
        ).fetchall()
        lesson_rows = conn.execute(
            "SELECT * FROM progress_lessons WHERE user_id = ? ORDER BY created_at DESC LIMIT ?",
            (uid, MAX_LESSONS),
        ).fetchall()
        task_rows = conn.execute(
            """
            SELECT id, space_id, title, kind, status, steps_json, error_text, token_total, created_at, finished_at
            FROM tasks
            WHERE user_id = ? AND (status = 'running' OR steps_json != '[]')
            ORDER BY CASE status WHEN 'running' THEN 0 ELSE 1 END, created_at DESC
            LIMIT 5
            """,
            (uid,),
        ).fetchall()

    active_plan = _deserialize_plan(dict(active_row)) if active_row else None
    history = [_deserialize_plan(dict(r)) for r in hist_rows]
    lessons = [_deserialize_lesson(dict(r)) for r in lesson_rows]
    unresolved = sum(1 for x in lessons if not x["resolved"])

    runtime_tasks: list[dict[str, Any]] = []
    for tr in task_rows:
        td = dict(tr)
        try:
            raw_steps = json.loads(td.get("steps_json") or "[]")
            steps = [
                {
                    k: s[k]
                    for k in ("step", "tool", "status", "summary", "ts")
                    if k in s
                }
                for s in raw_steps
                if isinstance(s, dict)
            ] if isinstance(raw_steps, list) else []
        except json.JSONDecodeError:
            steps = []
        raw_title = str(td["title"] or "").strip()
        while raw_title.startswith("续跑：") or raw_title.startswith("续跑:"):
            raw_title = raw_title[3:].strip()
        runtime_tasks.append(
            {
                "id": td["id"],
                "space_id": td.get("space_id"),
                "title": raw_title or "后台任务",
                "kind": td["kind"],
                "status": td["status"],
                "steps": steps,
                "error_text": td.get("error_text"),
                "token_total": int(td.get("token_total") or 0),
                "created_at": td["created_at"],
                "finished_at": td.get("finished_at"),
            }
        )

    return {
        "active_task": active_plan,
        "metrics": compute_metrics(active_plan),
        "runtime_tasks": runtime_tasks,
        "history": history,
        "lessons": lessons,
        "lesson_stats": {
            "total": len(lessons),
            "unresolved": unresolved,
        },
        "server_time": config.now_cst_iso(),
    }


def set_plan(
    *,
    title: str,
    steps: list[Any],
    goal: str = "",
    archive_previous: bool = True,
    space_id: str | None = None,
    task_id: str | None = None,
    user_id: str | None = None,
) -> dict[str, Any]:
    if not isinstance(steps, list) or len(steps) == 0:
        raise ValueError("steps 必须为非空数组")
    uid = _resolve_uid(user_id)
    now = config.now_cst_iso()
    norm_steps = [_normalize_step(item, i + 1, now) for i, item in enumerate(steps)]
    pid = new_id("pln")

    with get_conn() as conn:
        if archive_previous:
            conn.execute(
                "UPDATE progress_plans SET status = 'archived', updated_at = ? WHERE status = 'active' AND user_id = ?",
                (now, uid),
            )
        else:
            conn.execute(
                "DELETE FROM progress_plans WHERE status = 'active' AND user_id = ?",
                (uid,),
            )
        conn.execute(
            """
            INSERT INTO progress_plans
            (id, user_id, space_id, task_id, title, goal, steps_json, status, created_at, updated_at, finished_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, 'active', ?, ?, NULL)
            """,
            (
                pid,
                uid,
                space_id,
                task_id,
                (title or "当前任务").strip()[:120],
                (goal or "").strip()[:400],
                json.dumps(norm_steps, ensure_ascii=False),
                now,
                now,
            ),
        )
    return build_snapshot(user_id=uid)


def update_step(
    *,
    step: Any,
    status: str,
    summary: str | None = None,
    mistake: str | None = None,
    lesson: str | None = None,
    scope: str = "project",
    space_id: str | None = None,
    user_id: str | None = None,
) -> dict[str, Any]:
    norm_status = str(status or "").strip().lower()
    if norm_status not in VALID_STATUSES:
        raise ValueError(f"无效状态 {status!r}，可选值：{sorted(VALID_STATUSES)}")
    uid = _resolve_uid(user_id)
    now = config.now_cst_iso()

    with get_conn() as conn:
        row = conn.execute(
            "SELECT * FROM progress_plans WHERE status = 'active' AND user_id = ? ORDER BY updated_at DESC LIMIT 1",
            (uid,),
        ).fetchone()
        if not row:
            raise ValueError("当前没有进行中的任务计划，请先调用 progress_set_plan")
        plan = dict(row)
        steps = json.loads(plan.get("steps_json") or "[]")
        target = _find_step(steps, step)
        if target is None:
            raise ValueError(f"未找到步骤：{step!r}")

        target["status"] = norm_status
        if norm_status == "in_progress" and not target.get("started_at"):
            target["started_at"] = now
        if norm_status in {"done", "failed", "skipped"}:
            if not target.get("started_at"):
                target["started_at"] = now
            target["completed_at"] = now
        if summary is not None:
            target["summary"] = str(summary).strip()

        m_text = str(mistake or "").strip()
        l_text = str(lesson or "").strip()
        if m_text:
            target["mistake"] = m_text
        if l_text:
            target["lesson"] = l_text
        if m_text or l_text:
            _append_lesson_tx(
                conn,
                mistake=m_text or f"步骤需改进：{target['title']}",
                rule=l_text or m_text,
                task_title=plan["title"],
                step_title=target["title"],
                scope=scope,
                space_id=space_id or plan.get("space_id"),
                user_id=uid,
            )

        all_done = all(s.get("status") in {"done", "skipped"} for s in steps)
        finished_at = now if all_done else None
        conn.execute(
            """
            UPDATE progress_plans
            SET steps_json = ?, updated_at = ?, finished_at = ?
            WHERE id = ? AND user_id = ?
            """,
            (json.dumps(steps, ensure_ascii=False), now, finished_at, plan["id"], uid),
        )
    return build_snapshot(user_id=uid)


def record_lesson(
    *,
    mistake: str,
    rule: str,
    task_title: str = "",
    step_title: str = "",
    scope: str = "project",
    space_id: str | None = None,
    user_id: str | None = None,
) -> dict[str, Any]:
    if not (mistake or "").strip() and not (rule or "").strip():
        raise ValueError("mistake 和 rule 至少填写一项")
    uid = _resolve_uid(user_id)
    with get_conn() as conn:
        active = conn.execute(
            "SELECT title, space_id FROM progress_plans WHERE status = 'active' AND user_id = ? ORDER BY updated_at DESC LIMIT 1",
            (uid,),
        ).fetchone()
        t_title = task_title or (active["title"] if active else "")
        sp_id = space_id or (active["space_id"] if active else None)
        entry = _append_lesson_tx(
            conn,
            mistake=mistake,
            rule=rule,
            task_title=t_title,
            step_title=step_title,
            scope=scope,
            space_id=sp_id,
            user_id=uid,
        )
    return {"lesson": entry, "snapshot": build_snapshot(user_id=uid)}


def get_lessons(include_resolved: bool = False, user_id: str | None = None) -> list[dict[str, Any]]:
    uid = _resolve_uid(user_id)
    with get_conn() as conn:
        if include_resolved:
            rows = conn.execute(
                "SELECT * FROM progress_lessons WHERE user_id = ? ORDER BY created_at DESC LIMIT ?",
                (uid, MAX_LESSONS),
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT * FROM progress_lessons WHERE user_id = ? AND resolved = 0 ORDER BY created_at DESC LIMIT ?",
                (uid, MAX_LESSONS),
            ).fetchall()
    return [_deserialize_lesson(dict(r)) for r in rows]


def toggle_lesson_resolved(lesson_id: str, user_id: str | None = None) -> dict[str, Any]:
    uid = _resolve_uid(user_id)
    with get_conn() as conn:
        row = conn.execute(
            "SELECT resolved FROM progress_lessons WHERE id = ? AND user_id = ?",
            (lesson_id, uid),
        ).fetchone()
        if row:
            conn.execute(
                "UPDATE progress_lessons SET resolved = ? WHERE id = ? AND user_id = ?",
                (0 if row["resolved"] else 1, lesson_id, uid),
            )
    return build_snapshot(user_id=uid)


def delete_lesson(lesson_id: str, user_id: str | None = None) -> dict[str, Any]:
    uid = _resolve_uid(user_id)
    with get_conn() as conn:
        conn.execute(
            "DELETE FROM progress_lessons WHERE id = ? AND user_id = ?",
            (lesson_id, uid),
        )
    return build_snapshot(user_id=uid)


def clear_resolved_lessons(user_id: str | None = None) -> dict[str, Any]:
    uid = _resolve_uid(user_id)
    with get_conn() as conn:
        conn.execute(
            "DELETE FROM progress_lessons WHERE resolved = 1 AND user_id = ?",
            (uid,),
        )
    return build_snapshot(user_id=uid)


def archive_active_plan(user_id: str | None = None) -> dict[str, Any]:
    uid = _resolve_uid(user_id)
    now = config.now_cst_iso()
    with get_conn() as conn:
        conn.execute(
            "UPDATE progress_plans SET status = 'archived', updated_at = ? WHERE status = 'active' AND user_id = ?",
            (now, uid),
        )
    return build_snapshot(user_id=uid)
