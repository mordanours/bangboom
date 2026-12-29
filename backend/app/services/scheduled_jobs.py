from __future__ import annotations

import hashlib
import json
import logging
import re
from datetime import datetime, timedelta
from typing import Any

import httpx
from croniter import croniter

from app import config
from app.db.database import get_conn, new_id
from app.services.llm_router import BudgetExceededError, check_daily_budget, stream_turn
from app.services.memory_engine import index_message_row, scrub_memory_text
from app.services.notifier import dispatch_notification
from app.services.tools import (
    KNOWN_TOOL_NAMES,
    TOOL_SPECS,
    ToolExecContext,
    execute_tool,
    scrub_sensitive_data,
)
from app.services.tool_registry import record_tool_call

logger = logging.getLogger("mini-muse.jobs")

_RUNNING_JOB_IDS: set[str] = set()

MIN_CRON_INTERVAL_SECONDS = 300  # Minimum 5 minutes between consecutive runs to prevent runaway token burn.
DEFAULT_MAX_TOKENS_PER_RUN = 20_000
MIN_MAX_TOKENS_PER_RUN = 2_000
MAX_MAX_TOKENS_PER_RUN = 100_000
DEFAULT_MAX_STEPS = 6
MIN_MAX_STEPS = 1
MAX_MAX_STEPS = 12

# Strict background-job tool whitelist: read/research/memory/artifact/reminder/connector
# (connector writes still hit Sentinel L2 approval automatically!).
# Excludes destructive local tools & recursive job creation.
JOB_ALLOWED_TOOL_NAMES = {
    "web_search",
    "web_fetch",
    "memory_search",
    "read_artifact",
    "save_artifact",
    "create_reminder",
    "update_profile_or_memory",
    "connector_list",
    "connector_call",
    "pc_companion_status",
    "progress_get_lessons",
}

_TIMESTAMP_STRIP_RES = (
    re.compile(r"\d{4}[-/年]\d{1,2}[-/月]\d{1,2}日?(?:[T\s]\d{1,2}:\d{2}(?::\d{2})?(?:\s*(?:\+08:00|CST|UTC|Z))?)?"),
    re.compile(r"\b\d{1,2}:\d{2}(?::\d{2})?\b"),
    re.compile(r"\s+"),
)


def validate_cron_expr(cron_expr: str) -> str:
    expr = (cron_expr or "").strip()
    if not expr:
        raise ValueError("执行规则（cron_expr）不能为空，请填写 5 位 Cron 表达式，例如 `0 8 * * *`（每天早 8 点）")
    if len(expr) > 80:
        raise ValueError("执行规则（cron_expr）不能超过 80 个字符，请填写标准 5 位 Cron 表达式，例如 `0 8 * * *`")
    if not expr.isascii():
        raise ValueError("执行规则（cron_expr）仅支持英文半角 5 位 Cron 表达式（不含中文或全角字符），例如 `0 8 * * *`")
    parts = expr.split()
    norm = " ".join(parts)
    if len(parts) != 5 or len(norm) < 5 or not croniter.is_valid(norm):
        raise ValueError("执行规则（cron_expr）必须是有效的 5 位 Cron 表达式，例如 `0 8 * * *`（每天早 8 点）或 `0 */6 * * *`")
    base = datetime(2026, 1, 1, 0, 0, tzinfo=config.CST)
    itr = croniter(norm, base)
    first = itr.get_next(datetime)
    second = itr.get_next(datetime)
    if (second - first).total_seconds() < MIN_CRON_INTERVAL_SECONDS:
        raise ValueError("出于防烧钱保护，自主定时任务间隔至少为 5 分钟（例如 `*/5 * * * *` 或 `0 */6 * * *`）")
    return norm


def compute_next_run_iso(cron_expr: str, base_dt: datetime | None = None) -> str:
    ref = (base_dt or config.now_cst()).astimezone(config.CST)
    itr = croniter(cron_expr, ref)
    nxt: datetime = itr.get_next(datetime)
    if nxt.tzinfo is None:
        nxt = nxt.replace(tzinfo=config.CST)
    return nxt.astimezone(config.CST).isoformat(timespec="seconds")


def normalize_for_change_hash(text: str) -> str:
    """Normalize report text by stripping volatile dates/timestamps/whitespace for change detection."""
    out = scrub_memory_text(text or "").strip().lower()
    for pat in _TIMESTAMP_STRIP_RES[:-1]:
        out = pat.sub("", out)
    out = _TIMESTAMP_STRIP_RES[-1].sub(" ", out).strip()
    return out


def compute_change_hash(text: str) -> str:
    norm = normalize_for_change_hash(text)
    if not norm:
        return ""
    return hashlib.sha256(norm.encode("utf-8")).hexdigest()


def _clamp_tokens(val: Any) -> int:
    try:
        n = int(val)
    except (TypeError, ValueError):
        n = DEFAULT_MAX_TOKENS_PER_RUN
    return max(MIN_MAX_TOKENS_PER_RUN, min(n, MAX_MAX_TOKENS_PER_RUN))


def _clamp_steps(val: Any) -> int:
    try:
        n = int(val)
    except (TypeError, ValueError):
        n = DEFAULT_MAX_STEPS
    return max(MIN_MAX_STEPS, min(n, MAX_MAX_STEPS))


def _normalize_channels(raw: Any) -> list[str]:
    allowed = {"feishu", "bark", "web"}
    if isinstance(raw, list):
        cleaned = [str(c).strip().lower() for c in raw if str(c).strip().lower() in allowed]
        if cleaned:
            return list(dict.fromkeys(cleaned))
    return ["feishu", "bark", "web"]


def _serialize_job(row: dict[str, Any]) -> dict[str, Any]:
    try:
        channels = json.loads(row.get("notify_channels_json") or '["feishu","bark","web"]')
    except json.JSONDecodeError:
        channels = ["feishu", "bark", "web"]
    return {
        "id": row["id"],
        "space_id": row.get("space_id"),
        "name": row["name"],
        "prompt": row["prompt"],
        "cron_expr": row["cron_expr"],
        "next_run_at": row["next_run_at"],
        "enabled": bool(row.get("enabled", 1)),
        "notify_channels": channels,
        "notify_on_change_only": bool(row.get("notify_on_change_only", 0)),
        "max_tokens_per_run": int(row.get("max_tokens_per_run") or DEFAULT_MAX_TOKENS_PER_RUN),
        "max_steps": int(row.get("max_steps") or DEFAULT_MAX_STEPS),
        "last_run_at": row.get("last_run_at"),
        "last_status": row.get("last_status"),
        "last_summary": row.get("last_summary"),
        "last_error": row.get("last_error"),
        "last_task_id": row.get("last_task_id"),
        "last_tokens": int(row.get("last_tokens") or 0),
        "run_count": int(row.get("run_count") or 0),
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
    }


def _resolve_uid(user_id: str | None = None) -> str:
    return config.validate_user_id(user_id) if user_id else config.get_current_user_id()


def list_scheduled_jobs(
    *,
    space_id: str | None = None,
    enabled_only: bool = False,
    user_id: str | None = None,
) -> list[dict[str, Any]]:
    uid = _resolve_uid(user_id)
    clauses: list[str] = ["user_id = ?"]
    params: list[Any] = [uid]
    if space_id == "main":
        clauses.append("space_id IS NULL")
    elif space_id:
        clauses.append("space_id = ?")
        params.append(space_id)
    if enabled_only:
        clauses.append("enabled = 1")
    where_sql = f"WHERE {' AND '.join(clauses)}"
    with get_conn() as conn:
        rows = conn.execute(
            f"SELECT * FROM scheduled_jobs {where_sql} ORDER BY enabled DESC, next_run_at ASC",
            params,
        ).fetchall()
    return [_serialize_job(dict(r)) for r in rows]


def get_scheduled_job(job_id: str, *, user_id: str | None = None) -> dict[str, Any] | None:
    uid = _resolve_uid(user_id)
    with get_conn() as conn:
        row = conn.execute(
            "SELECT * FROM scheduled_jobs WHERE id = ? AND user_id = ?",
            (job_id, uid),
        ).fetchone()
    return _serialize_job(dict(row)) if row else None


def create_scheduled_job(
    *,
    name: str,
    prompt: str,
    cron_expr: str,
    space_id: str | None = None,
    enabled: bool = True,
    notify_channels: list[str] | None = None,
    notify_on_change_only: bool = False,
    max_tokens_per_run: int = DEFAULT_MAX_TOKENS_PER_RUN,
    max_steps: int = DEFAULT_MAX_STEPS,
    user_id: str | None = None,
) -> dict[str, Any]:
    uid = _resolve_uid(user_id)
    clean_name = (name or "").strip()[:120]
    clean_prompt = (prompt or "").strip()[:4000]
    if not clean_name:
        raise ValueError("任务名称不能为空")
    if not clean_prompt:
        raise ValueError("执行指令 prompt 不能为空")
    valid_cron = validate_cron_expr(cron_expr)
    clean_space = (space_id or "").strip() or None
    if clean_space == "main":
        clean_space = None

    now_dt = config.now_cst()
    now_iso = now_dt.isoformat(timespec="seconds")
    next_iso = compute_next_run_iso(valid_cron, now_dt)
    channels = _normalize_channels(notify_channels)
    tokens_cap = _clamp_tokens(max_tokens_per_run)
    steps_cap = _clamp_steps(max_steps)
    job_id = new_id("job")

    with get_conn() as conn:
        if clean_space:
            sp = conn.execute(
                "SELECT id FROM spaces WHERE id = ? AND user_id = ?",
                (clean_space, uid),
            ).fetchone()
            if not sp:
                raise LookupError(f"空间不存在: {clean_space}")
        conn.execute(
            """
            INSERT INTO scheduled_jobs (
                id, user_id, space_id, name, prompt, cron_expr, next_run_at, enabled,
                notify_channels_json, notify_on_change_only, max_tokens_per_run, max_steps,
                created_at, updated_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                job_id,
                uid,
                clean_space,
                clean_name,
                clean_prompt,
                valid_cron,
                next_iso,
                1 if enabled else 0,
                json.dumps(channels, ensure_ascii=False),
                1 if notify_on_change_only else 0,
                tokens_cap,
                steps_cap,
                now_iso,
                now_iso,
            ),
        )
        row = conn.execute(
            "SELECT * FROM scheduled_jobs WHERE id = ? AND user_id = ?",
            (job_id, uid),
        ).fetchone()
    return _serialize_job(dict(row))


def update_scheduled_job(
    job_id: str,
    *,
    name: str | None = None,
    prompt: str | None = None,
    cron_expr: str | None = None,
    space_id: str | None = ...,  # type: ignore[assignment]
    enabled: bool | None = None,
    notify_channels: list[str] | None = None,
    notify_on_change_only: bool | None = None,
    max_tokens_per_run: int | None = None,
    max_steps: int | None = None,
    user_id: str | None = None,
) -> dict[str, Any]:
    uid = _resolve_uid(user_id)
    with get_conn() as conn:
        row = conn.execute(
            "SELECT * FROM scheduled_jobs WHERE id = ? AND user_id = ?",
            (job_id, uid),
        ).fetchone()
        if not row:
            raise LookupError(f"定时任务不存在: {job_id}")
        cur = dict(row)

        new_name = cur["name"] if name is None else name.strip()[:120]
        new_prompt = cur["prompt"] if prompt is None else prompt.strip()[:4000]
        if not new_name:
            raise ValueError("任务名称不能为空")
        if not new_prompt:
            raise ValueError("执行指令 prompt 不能为空")

        now_dt = config.now_cst()
        now_iso = now_dt.isoformat(timespec="seconds")

        if cron_expr is not None:
            new_cron = validate_cron_expr(cron_expr)
            new_next = compute_next_run_iso(new_cron, now_dt)
        else:
            new_cron = cur["cron_expr"]
            new_next = cur["next_run_at"]

        new_enabled = cur["enabled"] if enabled is None else (1 if enabled else 0)
        if new_enabled == 1 and cur["enabled"] == 0:
            # Refresh next_run_at when re-enabling a previously paused job so it doesn't fire stale immediately.
            try:
                if config.parse_cst_iso(new_next) <= now_dt:
                    new_next = compute_next_run_iso(new_cron, now_dt)
            except Exception:
                new_next = compute_next_run_iso(new_cron, now_dt)

        if space_id is ...:
            new_space = cur["space_id"]
        else:
            cleaned_sp = (space_id or "").strip() or None
            new_space = None if cleaned_sp == "main" else cleaned_sp
            if new_space:
                sp = conn.execute(
                    "SELECT id FROM spaces WHERE id = ? AND user_id = ?",
                    (new_space, uid),
                ).fetchone()
                if not sp:
                    raise LookupError(f"空间不存在: {new_space}")

        new_channels = (
            cur["notify_channels_json"]
            if notify_channels is None
            else json.dumps(_normalize_channels(notify_channels), ensure_ascii=False)
        )
        new_change_only = (
            cur["notify_on_change_only"]
            if notify_on_change_only is None
            else (1 if notify_on_change_only else 0)
        )
        new_tokens = (
            cur["max_tokens_per_run"]
            if max_tokens_per_run is None
            else _clamp_tokens(max_tokens_per_run)
        )
        new_steps = cur["max_steps"] if max_steps is None else _clamp_steps(max_steps)

        conn.execute(
            """
            UPDATE scheduled_jobs
            SET name = ?, prompt = ?, cron_expr = ?, next_run_at = ?, space_id = ?,
                enabled = ?, notify_channels_json = ?, notify_on_change_only = ?,
                max_tokens_per_run = ?, max_steps = ?, updated_at = ?
            WHERE id = ? AND user_id = ?
            """,
            (
                new_name,
                new_prompt,
                new_cron,
                new_next,
                new_space,
                new_enabled,
                new_channels,
                new_change_only,
                new_tokens,
                new_steps,
                now_iso,
                job_id,
                uid,
            ),
        )
        updated = conn.execute(
            "SELECT * FROM scheduled_jobs WHERE id = ? AND user_id = ?",
            (job_id, uid),
        ).fetchone()
    return _serialize_job(dict(updated))


def delete_scheduled_job(job_id: str, *, user_id: str | None = None) -> dict[str, Any] | None:
    uid = _resolve_uid(user_id)
    with get_conn() as conn:
        cur = conn.execute(
            "DELETE FROM scheduled_jobs WHERE id = ? AND user_id = ?",
            (job_id, uid),
        )
        if cur.rowcount == 0:
            return None
    return {"ok": True, "deleted_id": job_id}


def _build_job_messages(
    job: dict[str, Any],
    now_dt: datetime,
    *,
    user_id: str | None = None,
) -> list[dict[str, Any]]:
    uid = _resolve_uid(user_id)
    paths = config.get_user_paths(uid)
    profile_brief = ""
    if paths["profile_path"].exists():
        profile_brief = paths["profile_path"].read_text(encoding="utf-8", errors="replace").strip()[:800]

    space_ctx = ""
    if job.get("space_id"):
        with get_conn() as conn:
            sp = conn.execute(
                "SELECT name, slug, description FROM spaces WHERE id = ? AND user_id = ?",
                (job["space_id"], uid),
            ).fetchone()
        if sp:
            spaces_dir = paths["spaces_files_dir"].resolve()
            mem_file = (spaces_dir / sp["slug"] / "memory.md").resolve()
            mem_excerpt = (
                mem_file.read_text(encoding="utf-8", errors="replace").strip()[:1000]
                if mem_file.is_relative_to(spaces_dir) and mem_file.is_file()
                else ""
            )
            space_ctx = (
                f"\n## 绑定空间\n- 名称：{sp['name']}（id: {job['space_id']}）\n"
                f"- 简介：{sp['description'] or '无'}\n"
                + (f"- 空间记忆：\n{mem_excerpt}\n" if mem_excerpt else "")
            )

    prev_note = ""
    if job.get("notify_on_change_only") and job.get("last_summary"):
        prev_note = (
            "\n## 静默监控说明\n"
            "- 本任务开启了「仅在结果有变化时通知」。请输出稳定、结构化的结论，避免无意义的随机寒暄词。\n"
            f"- 上次汇报摘要：{str(job['last_summary'])[:400]}\n"
        )

    system_prompt = (
        "你是 BangBoom 的「24 小时自主定时值守引擎」。\n"
        f"当前东八区时间：{now_dt.strftime('%Y-%m-%d %H:%M:%S')} (Asia/Shanghai)\n"
        f"当前任务：{job['name']}（Cron: `{job['cron_expr']}`）\n\n"
        "## 执行规范\n"
        "1. 优先用 `web_search` / `web_fetch` / `connector_call`（只读） / `memory_search` 核实事实；长报告可调用 `save_artifact` 落盘。\n"
        "2. `web_fetch` 永久免费无需 Key；遇受限/登录墙/验证码必须如实说明，严禁编造。\n"
        "3. 如需执行外部写入操作，调用 `connector_call` 会自动由 Mini Sentinel 挂起人工审批，请如实汇报已提交审批。\n"
        "4. 输出简洁、结构化、高密度的中文汇报（300–800 字内），便于直接推送到飞书/Bark 与聊天卡片。\n"
        + (f"\n## 用户画像参考\n{profile_brief}\n" if profile_brief else "")
        + space_ctx
        + prev_note
    )
    return [
        {"role": "system", "content": system_prompt},
        {"role": "user", "content": job["prompt"]},
    ]


def _insert_job_card(
    *,
    user_id: str,
    space_id: str | None,
    task_id: str,
    job: dict[str, Any],
    summary: str,
    attachments: list[dict[str, Any]],
    now_iso: str,
    tokens_used: int,
    status_label: str,
) -> str:
    msg_id = new_id("msg")
    card = {
        "card_type": "scheduled_job_ran",
        "job_id": job["id"],
        "task_id": task_id,
        "title": f"🤖 24h 值守 · {job['name']}",
        "summary": summary[:400],
        "status": status_label,
        "tokens_used": tokens_used,
        "ran_at": now_iso,
    }
    all_attachments = [card, *attachments]
    content = f"🤖 **24h 值守汇报 · {job['name']}**\n\n{summary}"
    with get_conn() as conn:
        conn.execute(
            """
            INSERT INTO messages (id, user_id, space_id, task_id, role, content, attachments_json, created_at)
            VALUES (?, ?, ?, ?, 'system_card', ?, ?, ?)
            """,
            (msg_id, user_id, space_id, task_id, content, json.dumps(all_attachments, ensure_ascii=False), now_iso),
        )
        if space_id:
            conn.execute("UPDATE spaces SET updated_at = ? WHERE id = ? AND user_id = ?", (now_iso, space_id, user_id))
    index_message_row(msg_id=msg_id, role="assistant", content=content, space_id=space_id, created_at=now_iso)
    return msg_id


async def run_scheduled_job(
    job_id: str,
    *,
    now: datetime | None = None,
    force_notify: bool = False,
    transport: httpx.AsyncBaseTransport | None = None,
    user_id: str | None = None,
) -> dict[str, Any]:
    """Execute one autonomous scheduled job inside its owner's user_scope."""
    if job_id in _RUNNING_JOB_IDS:
        return {"ok": False, "status": "already_running", "job_id": job_id, "message": "该定时任务正在运行中"}

    with get_conn() as conn:
        if user_id:
            expected_uid = config.validate_user_id(user_id)
            raw_row = conn.execute(
                "SELECT * FROM scheduled_jobs WHERE id = ? AND user_id = ?",
                (job_id, expected_uid),
            ).fetchone()
        else:
            raw_row = conn.execute("SELECT * FROM scheduled_jobs WHERE id = ?", (job_id,)).fetchone()
    if not raw_row:
        raise LookupError(f"定时任务不存在: {job_id}")
    job_raw = dict(raw_row)
    job_owner_uid = config.validate_user_id(str(job_raw.get("user_id") or config.DEFAULT_ADMIN_USER_ID))
    job = _serialize_job(job_raw)
    prev_hash = str(job_raw.get("last_result_hash") or "")

    current = (now or config.now_cst()).astimezone(config.CST)
    now_iso = current.isoformat(timespec="seconds")
    next_iso = compute_next_run_iso(job["cron_expr"], current)
    task_id = new_id("tsk")
    space_id = job["space_id"]

    _RUNNING_JOB_IDS.add(job_id)
    try:
        with config.user_scope(job_owner_uid):
            with get_conn() as conn:
                conn.execute(
                    """
                    INSERT INTO tasks (id, user_id, space_id, title, kind, status, steps_json, created_at)
                    VALUES (?, ?, ?, ?, 'scheduled_job', 'running', '[]', ?)
                    """,
                    (task_id, job_owner_uid, space_id, f"[24h值守] {job['name']}"[:80], now_iso),
                )
                # Advance next_run_at immediately so a crash cannot trigger tight-loop retries.
                conn.execute(
                    "UPDATE scheduled_jobs SET next_run_at = ?, updated_at = ? WHERE id = ? AND user_id = ?",
                    (next_iso, now_iso, job_id, job_owner_uid),
                )

            # Global daily token budget guard before invoking any LLM.
            try:
                check_daily_budget()
            except BudgetExceededError as exc:
                err_msg = str(exc)
                with get_conn() as conn:
                    conn.execute(
                        "UPDATE tasks SET status = 'failed', error_text = ?, finished_at = ? WHERE id = ? AND user_id = ?",
                        (err_msg, now_iso, task_id, job_owner_uid),
                    )
                    conn.execute(
                        """
                        UPDATE scheduled_jobs
                        SET last_run_at = ?, last_status = 'budget_exceeded', last_error = ?,
                            last_task_id = ?, last_tokens = 0, updated_at = ?
                        WHERE id = ? AND user_id = ?
                        """,
                        (now_iso, err_msg, task_id, now_iso, job_id, job_owner_uid),
                    )
                return {
                    "ok": False,
                    "status": "budget_exceeded",
                    "job_id": job_id,
                    "task_id": task_id,
                    "error": err_msg,
                    "notified": False,
                }

            allowed_tools = [spec for spec in TOOL_SPECS if spec.name in JOB_ALLOWED_TOOL_NAMES]
            messages = _build_job_messages(job, current, user_id=job_owner_uid)
            ctx = ToolExecContext(task_id=task_id, current_space_id=space_id, transport=transport)

            max_steps = _clamp_steps(job["max_steps"])
            max_tokens = _clamp_tokens(job["max_tokens_per_run"])
            steps_log: list[dict[str, Any]] = []
            total_tokens = 0
            final_content = ""
            waiting_approval = False
            budget_capped = False

            for step_idx in range(1, max_steps + 1):
                if total_tokens >= max_tokens:
                    budget_capped = True
                    break

                resp = await stream_turn(
                    messages=messages,
                    tools=allowed_tools,
                    tier="fast",
                    temperature=0.2,
                    transport=transport,
                )
                step_tokens = int(resp.input_tokens or 0) + int(resp.output_tokens or 0)
                total_tokens += step_tokens

                if resp.tool_calls:
                    assistant_tc_payload = [
                        {"id": tc.id, "name": tc.name, "arguments": tc.arguments}
                        for tc in resp.tool_calls
                    ]
                    messages.append(
                        {
                            "role": "assistant",
                            "content": resp.content or "",
                            "tool_calls": assistant_tc_payload,
                        }
                    )
                    for tc in resp.tool_calls:
                        if tc.name not in JOB_ALLOWED_TOOL_NAMES:
                            is_missing_tool = tc.name not in KNOWN_TOOL_NAMES
                            err_msg = (
                                f"未知工具: {tc.name}"
                                if is_missing_tool
                                else f"后台定时任务未授权调用工具 `{tc.name}`"
                            )
                            record_tool_call(
                                tool_name=tc.name,
                                success=False,
                                is_missing=is_missing_tool,
                                user_id=job_owner_uid,
                                error_text=err_msg,
                                task_id=task_id,
                                space_id=space_id,
                            )
                            tool_res: dict[str, Any] = {
                                "ok": False,
                                "error": err_msg,
                            }
                        else:
                            tool_res = await execute_tool(tc.name, tc.arguments, ctx)
                        step_entry = {
                            "step": len(steps_log) + 1,
                            "tool": tc.name,
                            "args": scrub_sensitive_data(tc.arguments),
                            "status": "done" if tool_res.get("ok") else "error",
                            "ts": config.now_cst_iso(),
                            "summary": str(tool_res.get("message") or tool_res.get("error") or "完成")[:140],
                        }
                        steps_log.append(step_entry)
                        if tool_res.get("intercepted_by_sentinel") and not tool_res.get("deduplicated"):
                            waiting_approval = True
                        messages.append(
                            {
                                "role": "tool",
                                "tool_call_id": tc.id,
                                "name": tc.name,
                                "content": json.dumps(scrub_sensitive_data(tool_res), ensure_ascii=False)[:6000],
                            }
                        )
                    if total_tokens >= max_tokens:
                        budget_capped = True
                        break
                    continue

                final_content = (resp.content or "").strip()
                break

            if not final_content:
                if budget_capped:
                    final_content = f"本次值守已触及单次 Token 上限（{total_tokens} / {max_tokens}），已安全中止并保留已完成步骤。"
                elif waiting_approval:
                    final_content = "本次值守已提交需要人工审批的高风险操作，请前往活动中心确认放行或拒绝。"
                else:
                    final_content = "本次值守已完成巡检，无额外输出。"
            elif budget_capped:
                final_content = (
                    f"{final_content}\n\n> ⚠️ 已触及单次值守 Token 上限（{total_tokens} / {max_tokens}），后续步骤已自动截停。"
                )

            clean_summary = scrub_memory_text(final_content).strip()
            new_hash = compute_change_hash(clean_summary)
            unchanged = (
                bool(job["notify_on_change_only"])
                and not force_notify
                and not waiting_approval
                and bool(prev_hash)
                and bool(new_hash)
                and new_hash == prev_hash
            )

            fin_iso = config.now_cst_iso()
            if waiting_approval:
                job_status = "waiting_approval"
                task_status = "waiting_approval"
            elif unchanged:
                job_status = "unchanged"
                task_status = "succeeded"
            else:
                job_status = "succeeded"
                task_status = "succeeded"

            notified = False
            msg_id: str | None = None
            if not unchanged:
                msg_id = _insert_job_card(
                    user_id=job_owner_uid,
                    space_id=space_id,
                    task_id=task_id,
                    job=job,
                    summary=clean_summary,
                    attachments=ctx.attachments,
                    now_iso=fin_iso,
                    tokens_used=total_tokens,
                    status_label=job_status,
                )
                link_url = (
                    f"{config.APP_PUBLIC_URL}/?space={space_id}"
                    if space_id
                    else f"{config.APP_PUBLIC_URL}/?tab=activity"
                )
                await dispatch_notification(
                    title=f"🤖 24h 值守 · {job['name']}",
                    markdown_body=clean_summary[:1800],
                    plain_body=clean_summary[:260],
                    channels=job["notify_channels"],
                    link_url=link_url,
                    color="orange" if waiting_approval else "blue",
                    transport=transport,
                )
                notified = True

            with get_conn() as conn:
                if task_status == "waiting_approval":
                    still_pending = conn.execute(
                        "SELECT COUNT(*) AS c FROM approvals WHERE task_id = ? AND user_id = ? AND status = 'pending'",
                        (task_id, job_owner_uid),
                    ).fetchone()["c"]
                    if still_pending == 0:
                        task_status = "succeeded"
                        job_status = "succeeded"
                conn.execute(
                    """
                    UPDATE tasks
                    SET status = ?, steps_json = ?, token_total = ?, finished_at = ?
                    WHERE id = ? AND user_id = ?
                    """,
                    (
                        task_status,
                        json.dumps(steps_log, ensure_ascii=False),
                        total_tokens,
                        fin_iso if task_status == "succeeded" else None,
                        task_id,
                        job_owner_uid,
                    ),
                )
                conn.execute(
                    """
                    UPDATE scheduled_jobs
                    SET last_run_at = ?, last_status = ?, last_summary = ?, last_error = NULL,
                        last_result_hash = ?, last_task_id = ?, last_tokens = ?,
                        run_count = run_count + 1, updated_at = ?
                    WHERE id = ? AND user_id = ?
                    """,
                    (
                        fin_iso,
                        job_status,
                        clean_summary[:1000],
                        new_hash or prev_hash,
                        task_id,
                        total_tokens,
                        fin_iso,
                        job_id,
                        job_owner_uid,
                    ),
                )

            return {
                "ok": True,
                "status": job_status,
                "job_id": job_id,
                "task_id": task_id,
                "message_id": msg_id,
                "summary": clean_summary,
                "tokens_used": total_tokens,
                "budget_capped": budget_capped,
                "unchanged": unchanged,
                "notified": notified,
                "waiting_approval": waiting_approval,
            }
    except Exception as exc:
        logger.exception("Scheduled job %s failed: %s", job_id, exc)
        err_text = scrub_memory_text(str(exc))[:500]
        fin_iso = config.now_cst_iso()
        with get_conn() as conn:
            conn.execute(
                "UPDATE tasks SET status = 'failed', error_text = ?, finished_at = ? WHERE id = ? AND user_id = ?",
                (err_text, fin_iso, task_id, job_owner_uid),
            )
            conn.execute(
                """
                UPDATE scheduled_jobs
                SET last_run_at = ?, last_status = 'failed', last_error = ?,
                    last_task_id = ?, updated_at = ?
                WHERE id = ? AND user_id = ?
                """,
                (fin_iso, err_text, task_id, fin_iso, job_id, job_owner_uid),
            )
        return {
            "ok": False,
            "status": "failed",
            "job_id": job_id,
            "task_id": task_id,
            "error": err_text,
            "notified": False,
        }
    finally:
        _RUNNING_JOB_IDS.discard(job_id)


async def run_due_scheduled_jobs(
    now: datetime | None = None,
    transport: httpx.AsyncBaseTransport | None = None,
) -> dict[str, int]:
    current = (now or config.now_cst()).astimezone(config.CST)
    with get_conn() as conn:
        rows = conn.execute(
            """
            SELECT j.id, j.user_id, j.next_run_at
            FROM scheduled_jobs j
            JOIN users u ON u.id = j.user_id
            WHERE j.enabled = 1 AND u.enabled = 1
            ORDER BY j.next_run_at ASC
            """
        ).fetchall()

    stats = {"ran": 0, "unchanged": 0, "failed": 0, "budget_exceeded": 0}
    for row in rows:
        job_id = row["id"]
        if job_id in _RUNNING_JOB_IDS:
            continue
        try:
            owner_uid = config.validate_user_id(str(row["user_id"] or config.DEFAULT_ADMIN_USER_ID))
        except ValueError:
            logger.warning("Skipping scheduled job %s with invalid user_id=%r", job_id, row["user_id"])
            stats["failed"] += 1
            continue
        try:
            due_dt = config.parse_cst_iso(row["next_run_at"])
        except Exception:
            continue
        if due_dt > current:
            continue

        with config.user_scope(owner_uid):
            res = await run_scheduled_job(
                job_id,
                now=current,
                force_notify=False,
                transport=transport,
                user_id=owner_uid,
            )
        st = res.get("status")
        if st == "unchanged":
            stats["unchanged"] += 1
            stats["ran"] += 1
        elif st == "budget_exceeded":
            stats["budget_exceeded"] += 1
        elif res.get("ok"):
            stats["ran"] += 1
        else:
            stats["failed"] += 1
    return stats
