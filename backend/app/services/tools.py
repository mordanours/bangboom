from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import httpx
from croniter import croniter

logger = logging.getLogger(__name__)

from app import config
from app.db.database import get_conn, new_id
from app.services import pc_bridge, progress_store, sandbox_runner, space_app_store, vault
from app.services.artifacts_store import (
    create_markdown_artifact,
    get_artifact_record,
    read_artifact_text,
)
from app.services.context_builder import get_space_memory_path
from app.services.llm_router import ToolSpec
from app.services.notifier import dispatch_notification
from app.services.promoter import promote_from_main_thread
from app.services.security import encrypt_secret
from app.services.tool_registry import record_tool_call
from app.services.web_research import SSRFBlockedError, web_fetch, web_search


_SENSITIVE_KEY_RE = re.compile(
    r"(?:^|_)(?:token|access_token|refresh_token|client_secret|secret|password|passwd|pwd|api_key|apikey|authorization|cookie|cookies|code_verifier|private_key)(?:$|_)",
    re.IGNORECASE,
)
_SAFE_KEY_SUFFIXES = ("_masked", "_id", "_expires_at", "_type", "_url", "_count")
_SECRET_VALUE_PATTERNS = (
    re.compile(r"(Bearer\s+)[A-Za-z0-9\-._~+/=]{8,}", re.IGNORECASE),
    re.compile(r"\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{16,}\b"),
    re.compile(r"\bgithub_pat_[A-Za-z0-9_]{16,}\b"),
    re.compile(r"\b(?:ntn|secret)_[A-Za-z0-9]{16,}\b"),
    re.compile(r"\bmuse_pc_[A-Za-z0-9_\-]{12,}\b"),
    re.compile(r"\bsk-[A-Za-z0-9_\-]{16,}\b"),
    re.compile(
        r"((?:access_token|refresh_token|client_secret|api_key|password|token)['\"]?\s*[:=]\s*['\"]?)([^\s'\"&,;}{]+)",
        re.IGNORECASE,
    ),
)
_BROWSER_SENSITIVE_TERMS = (
    "password",
    "passwd",
    "pwd",
    "otp",
    "验证码",
    "支付",
    "付款",
    "结算",
    "下单",
    "提交订单",
    "删除",
    "checkout",
    "pay",
    "buy now",
    "delete",
    "transfer",
    "confirm",
)
_BROWSER_ALLOWED_ACTIONS = {"click", "fill", "select", "scroll", "back", "navigate"}


def scrub_sensitive_text(text: str) -> str:
    """Redact common bearer tokens, PATs, and secret key=value pairs from text."""
    out = str(text or "")
    out = _SECRET_VALUE_PATTERNS[0].sub(r"\1***", out)
    for pat in _SECRET_VALUE_PATTERNS[1:-1]:
        out = pat.sub("***", out)
    out = _SECRET_VALUE_PATTERNS[-1].sub(r"\1***", out)
    return out


def scrub_sensitive_data(
    obj: Any,
    *,
    mask_keys: set[str] | None = None,
    depth: int = 0,
    _in_screenshot: bool = False,
) -> Any:
    """Recursively mask secret-like keys and token strings without altering boolean flags."""
    if depth > 8:
        return "[truncated]"
    if isinstance(obj, dict):
        cleaned: dict[str, Any] = {}
        for k, v in obj.items():
            key_s = str(k)
            lower_k = key_s.lower()
            if _in_screenshot and lower_k == "data_b64" and isinstance(v, str):
                cleaned[key_s] = v
                continue
            is_flag = (
                lower_k.startswith(("has_", "is_"))
                or lower_k.endswith(_SAFE_KEY_SUFFIXES)
                or isinstance(v, bool)
            )
            if (mask_keys and lower_k in mask_keys) or (not is_flag and _SENSITIVE_KEY_RE.search(key_s)):
                cleaned[key_s] = "***" if v not in (None, "") else v
            else:
                cleaned[key_s] = scrub_sensitive_data(
                    v,
                    mask_keys=mask_keys,
                    depth=depth + 1,
                    _in_screenshot=(lower_k == "screenshot" and isinstance(v, dict)),
                )
        return cleaned
    if isinstance(obj, list):
        return [scrub_sensitive_data(item, mask_keys=mask_keys, depth=depth + 1) for item in obj]
    if isinstance(obj, str):
        return scrub_sensitive_text(obj)
    return obj


def _strip_secret_params(params: dict[str, Any]) -> dict[str, Any]:
    """Drop accidental token/secret keys from user/model-supplied connector params."""
    out: dict[str, Any] = {}
    for k, v in params.items():
        key_s = str(k)
        lower_k = key_s.lower()
        is_safe = lower_k.startswith(("has_", "is_")) or lower_k.endswith(_SAFE_KEY_SUFFIXES) or isinstance(v, bool)
        if not is_safe and _SENSITIVE_KEY_RE.search(key_s):
            continue
        out[key_s] = v
    return out


def _validate_http_url(url: str) -> bool:
    parsed = urlparse((url or "").strip())
    return parsed.scheme.lower() in {"http", "https"} and bool(parsed.netloc)


def _match_sensitive_browser_target(*, action: str, ref: str, value: str, target_label: str) -> str | None:
    haystack = " ".join(part for part in (target_label, ref, action, value) if part).lower()
    if not haystack:
        return None
    for term in _BROWSER_SENSITIVE_TERMS:
        if term in haystack:
            return term
    return None


def _takeover_guidance(reason: str = "") -> str:
    prefix = f"检测到人工接管节点（{reason}）。" if reason else "当前页面需要人工接管或处于接管暂停状态。"
    return (
        f"{prefix}请在本地电脑打开的隔离 Chrome 窗口中手动完成登录/扫码/验证码/二次验证或支付操作，"
        "完成后调用 `pc_browser_takeover(mode=\"resume\")` 恢复自动操作（系统绝不会尝试绕过验证码或登录墙）。"
    )


SPACE_GRANTABLE_ACTION_TYPES = frozenset({"run_cloud_sandbox"})
TASK_GRANTABLE_ACTION_TYPES = SPACE_GRANTABLE_ACTION_TYPES
SPACE_GRANT_TTL_DAYS = 7


def normalize_grant_space_id(space_id: str | None) -> str:
    """Normalize space_id for space_action_grants: '' represents main conversation (user session scope)."""
    raw = str(space_id or "").strip()
    if not raw or raw == "main":
        return ""
    return raw


def _parse_iso_dt(raw: str | None) -> datetime | None:
    if not raw or not str(raw).strip():
        return None
    try:
        dt = datetime.fromisoformat(str(raw).strip())
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=config.CST)
    return dt


def _is_grant_expired(expires_at: str | None, *, now: datetime | None = None) -> bool:
    exp_dt = _parse_iso_dt(expires_at)
    if exp_dt is None:
        return False
    cur = now or datetime.now(config.CST)
    return cur >= exp_dt


def has_space_action_grant(
    *,
    space_id: str | None,
    action_type: str,
    user_id: str | None = None,
    conn=None,
) -> bool:
    """Return True iff action_type is allowlisted and has an active (non-expired) grant
    for (user_id, normalized_space_id). Only run_cloud_sandbox is allowlisted."""
    if action_type not in SPACE_GRANTABLE_ACTION_TYPES:
        return False
    uid = config.validate_user_id(user_id) if user_id else config.get_current_user_id()
    sid = normalize_grant_space_id(space_id)
    sql = """
        SELECT id, expires_at FROM space_action_grants
        WHERE user_id = ? AND space_id = ? AND action_type = ?
        LIMIT 1
    """
    if conn is not None:
        row = conn.execute(sql, (uid, sid, action_type)).fetchone()
    else:
        with get_conn() as local_conn:
            row = local_conn.execute(sql, (uid, sid, action_type)).fetchone()
    if row is None:
        return False
    return not _is_grant_expired(row["expires_at"])


def grant_space_action(
    *,
    space_id: str | None,
    action_type: str,
    source_approval_id: str | None = None,
    user_id: str | None = None,
    ttl_days: int | None = SPACE_GRANT_TTL_DAYS,
    conn=None,
) -> dict[str, Any] | None:
    """Persist or renew a space/main-session grant for allowlisted action types only (e.g. run_cloud_sandbox)."""
    if action_type not in SPACE_GRANTABLE_ACTION_TYPES:
        return None
    uid = config.validate_user_id(user_id) if user_id else config.get_current_user_id()
    sid = normalize_grant_space_id(space_id)
    now_dt = datetime.now(config.CST)
    granted_at = now_dt.isoformat(timespec="seconds")
    expires_at = (
        (now_dt + timedelta(days=int(ttl_days))).isoformat(timespec="seconds")
        if ttl_days is not None and int(ttl_days) > 0
        else None
    )
    gid = new_id("sgr")
    sql = """
        INSERT INTO space_action_grants
            (id, user_id, space_id, action_type, source_approval_id, granted_at, expires_at)
        VALUES (?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(user_id, space_id, action_type) DO UPDATE SET
            source_approval_id = excluded.source_approval_id,
            granted_at = excluded.granted_at,
            expires_at = excluded.expires_at
    """
    params = (gid, uid, sid, action_type, source_approval_id, granted_at, expires_at)
    select_sql = """
        SELECT id, user_id, space_id, action_type, source_approval_id, granted_at, expires_at
        FROM space_action_grants
        WHERE user_id = ? AND space_id = ? AND action_type = ?
        LIMIT 1
    """
    if conn is not None:
        conn.execute(sql, params)
        row = conn.execute(select_sql, (uid, sid, action_type)).fetchone()
    else:
        with get_conn() as local_conn:
            local_conn.execute(sql, params)
            row = local_conn.execute(select_sql, (uid, sid, action_type)).fetchone()
    if not row:
        return None
    return {
        "id": str(row["id"]),
        "user_id": str(row["user_id"]),
        "space_id": str(row["space_id"]) or None,
        "scope_type": "space" if row["space_id"] else "main",
        "action_type": str(row["action_type"]),
        "source_approval_id": row["source_approval_id"],
        "granted_at": str(row["granted_at"]),
        "expires_at": row["expires_at"],
    }


def list_space_action_grants(
    *,
    user_id: str | None = None,
    include_expired: bool = False,
    conn=None,
) -> list[dict[str, Any]]:
    """List space/main-session grants for a user, enriched with space name."""
    uid = config.validate_user_id(user_id) if user_id else config.get_current_user_id()
    sql = """
        SELECT g.id, g.user_id, g.space_id, g.action_type, g.source_approval_id,
               g.granted_at, g.expires_at, s.name AS space_name, s.icon AS space_icon
        FROM space_action_grants g
        LEFT JOIN spaces s ON s.id = g.space_id AND s.user_id = g.user_id
        WHERE g.user_id = ?
        ORDER BY g.granted_at DESC
    """
    if conn is not None:
        rows = conn.execute(sql, (uid,)).fetchall()
    else:
        with get_conn() as local_conn:
            rows = local_conn.execute(sql, (uid,)).fetchall()
    now_dt = datetime.now(config.CST)
    items: list[dict[str, Any]] = []
    for row in rows:
        expired = _is_grant_expired(row["expires_at"], now=now_dt)
        if expired and not include_expired:
            continue
        raw_sid = str(row["space_id"] or "")
        is_space = bool(raw_sid)
        space_name = (
            (str(row["space_name"]).strip() if row["space_name"] else f"已删除空间 ({raw_sid})")
            if is_space
            else "主对话"
        )
        items.append(
            {
                "id": str(row["id"]),
                "user_id": str(row["user_id"]),
                "space_id": raw_sid or None,
                "scope_type": "space" if is_space else "main",
                "space_name": space_name,
                "space_icon": row["space_icon"] if is_space else None,
                "action_type": str(row["action_type"]),
                "source_approval_id": row["source_approval_id"],
                "granted_at": str(row["granted_at"]),
                "expires_at": row["expires_at"],
                "expired": expired,
            }
        )
    return items


def revoke_space_action_grant(
    grant_id: str,
    *,
    user_id: str | None = None,
    conn=None,
) -> bool:
    """Revoke a space/main-session grant owned by user_id."""
    gid = str(grant_id or "").strip()
    if not gid:
        return False
    uid = config.validate_user_id(user_id) if user_id else config.get_current_user_id()
    sql = "DELETE FROM space_action_grants WHERE id = ? AND user_id = ?"
    if conn is not None:
        cur = conn.execute(sql, (gid, uid))
        return cur.rowcount > 0
    with get_conn() as local_conn:
        cur = local_conn.execute(sql, (gid, uid))
        return cur.rowcount > 0


def resolve_task_chain_id(task_id: str, user_id: str | None = None, conn=None) -> str:
    """Resolve the canonical task chain root ID for a task (or task_id itself if root)."""
    tid = str(task_id or "").strip()
    if not tid:
        return ""
    uid = config.validate_user_id(user_id) if user_id else config.get_current_user_id()
    if conn is not None:
        row = conn.execute(
            "SELECT root_task_id FROM tasks WHERE id = ? AND user_id = ?",
            (tid, uid),
        ).fetchone()
    else:
        with get_conn() as local_conn:
            row = local_conn.execute(
                "SELECT root_task_id FROM tasks WHERE id = ? AND user_id = ?",
                (tid, uid),
            ).fetchone()
    if row and row["root_task_id"]:
        return str(row["root_task_id"])
    return tid


def has_task_chain_grant(
    *,
    chain_id: str,
    action_type: str,
    user_id: str | None = None,
    conn=None,
) -> bool:
    """Return True iff action_type is allowlisted and already granted for (user_id, chain_id)."""
    if action_type not in TASK_GRANTABLE_ACTION_TYPES:
        return False
    cid = str(chain_id or "").strip()
    if not cid:
        return False
    uid = config.validate_user_id(user_id) if user_id else config.get_current_user_id()
    if conn is not None:
        row = conn.execute(
            "SELECT 1 FROM task_chain_grants WHERE user_id = ? AND chain_id = ? AND action_type = ? LIMIT 1",
            (uid, cid, action_type),
        ).fetchone()
    else:
        with get_conn() as local_conn:
            row = local_conn.execute(
                "SELECT 1 FROM task_chain_grants WHERE user_id = ? AND chain_id = ? AND action_type = ? LIMIT 1",
                (uid, cid, action_type),
            ).fetchone()
    return row is not None


def grant_task_chain_action(
    *,
    chain_id: str,
    action_type: str,
    source_approval_id: str | None = None,
    user_id: str | None = None,
    conn=None,
) -> bool:
    """Persist a task-chain grant for allowlisted action types only (e.g. run_cloud_sandbox)."""
    if action_type not in TASK_GRANTABLE_ACTION_TYPES:
        return False
    cid = str(chain_id or "").strip()
    if not cid:
        return False
    uid = config.validate_user_id(user_id) if user_id else config.get_current_user_id()
    now = config.now_cst_iso()
    gid = new_id("grt")
    sql = """
        INSERT INTO task_chain_grants (id, user_id, chain_id, action_type, source_approval_id, created_at)
        VALUES (?, ?, ?, ?, ?, ?)
        ON CONFLICT(user_id, chain_id, action_type) DO NOTHING
    """
    params = (gid, uid, cid, action_type, source_approval_id, now)
    if conn is not None:
        conn.execute(sql, params)
    else:
        with get_conn() as local_conn:
            local_conn.execute(sql, params)
    return True


@dataclass
class ToolExecContext:
    task_id: str
    current_space_id: str | None = None
    source_msg_id: str | None = None
    provider_id: str | None = None
    transport: httpx.AsyncBaseTransport | None = None
    attachments: list[dict[str, Any]] = field(default_factory=list)
    events: list[tuple[str, dict[str, Any]]] = field(default_factory=list)
    space_dev_spec_injected: bool = False
    resume_depth: int = 0
    task_chain_id: str | None = None


TOOL_SPECS: list[ToolSpec] = [
    ToolSpec(
        name="web_search",
        category="搜索",
        permission_level="L0",
        description="【L0】联网检索公开资料（国内直连 Bocha / Tavily / SearXNG）。用于查最新文献、资讯、技术资料。",
        parameters={
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "检索关键词"},
                "max_results": {"type": "integer", "description": "返回条数（1-10）", "default": 5},
            },
            "required": ["query"],
        },
    ),
    ToolSpec(
        name="web_fetch",
        category="搜索",
        permission_level="L0",
        description="【L0 永久免费免Key】抓取并提取指定公开网页的正文文本（已内置防 SSRF 安全拦截）。当用户粘贴链接、发现来源链接，或 web_search 未配置/失败时优先调用；支持 max_chars / offset 分段续读与链接提取。",
        parameters={
            "type": "object",
            "properties": {
                "url": {"type": "string", "description": "要读取的 http/https 网址"},
                "max_chars": {"type": "integer", "description": "最大返回字符数（500-20000，默认 8000）", "default": 8000},
                "offset": {"type": "integer", "description": "分页起始字符偏移量（默认 0）", "default": 0},
                "include_links": {"type": "boolean", "description": "是否提取页面中的公开 http/https 链接（默认 true）", "default": True},
            },
            "required": ["url"],
        },
    ),
    ToolSpec(
        name="read_artifact",
        category="文件",
        permission_level="L0",
        description="【L0】读取云盘中已有文档（artifact_id）的内容，用于基于既有资料继续分析。",
        parameters={
            "type": "object",
            "properties": {
                "artifact_id": {"type": "string", "description": "文档 ID，如 art_xxx"},
            },
            "required": ["artifact_id"],
        },
    ),
    ToolSpec(
        name="save_artifact",
        category="文件",
        permission_level="L1",
        description="【L1】将调研汇总、方案草稿或笔记保存为 Markdown 文档落盘到云盘，并在对话中展示文档预览卡。",
        parameters={
            "type": "object",
            "properties": {
                "title": {"type": "string", "description": "文档标题"},
                "content_md": {"type": "string", "description": "完整 Markdown 正文"},
                "summary": {"type": "string", "description": "100 字以内摘要"},
                "space_id": {"type": "string", "description": "可选：归属空间 ID；主对话可留空"},
            },
            "required": ["title", "content_md"],
        },
    ),
    ToolSpec(
        name="create_reminder",
        category="通知",
        permission_level="L1",
        description="【L1】创建东八区定时提醒（支持单次或 5 位 cron 周期提醒），到点推送到飞书/Bark 与前端。",
        parameters={
            "type": "object",
            "properties": {
                "title": {"type": "string", "description": "提醒标题"},
                "trigger_at_cst": {"type": "string", "description": "ISO 8601 东八区触发时间，例如 2026-12-27T20:00:00+08:00"},
                "detail": {"type": "string", "description": "提醒备注或执行建议"},
                "cron_expr": {"type": "string", "description": "可选：标准 5 位 cron 表达式（如 0 9 * * *）"},
                "artifact_id": {"type": "string", "description": "可选：关联文档 ID"},
                "space_id": {"type": "string", "description": "可选：关联空间 ID"},
            },
            "required": ["title", "trigger_at_cst"],
        },
    ),
    ToolSpec(
        name="update_profile_or_memory",
        category="记忆与进度",
        permission_level="L1",
        description="【L1】向用户个人长期画像 profile.md、AI 人设 persona.md、全局长期记忆 memory.md 或当前空间专属 memory.md 追加一条重要偏好/结论。",
        parameters={
            "type": "object",
            "properties": {
                "target": {"type": "string", "enum": ["profile", "persona", "global_memory", "space_memory"]},
                "new_bullet": {"type": "string", "description": "要追加的一条简洁要点"},
            },
            "required": ["target", "new_bullet"],
        },
    ),
    ToolSpec(
        name="route_to_space",
        category="空间",
        permission_level="L1",
        description="【L1】从主对话向已有的某个空间投递一条笔记或待办清单项，无需切换页面。",
        parameters={
            "type": "object",
            "properties": {
                "space_id": {"type": "string", "description": "目标空间 ID"},
                "note": {"type": "string", "description": "可选：追加到该空间 memory.md 的内容"},
                "checklist_item": {"type": "string", "description": "可选：新增到该空间微看板清单的待办"},
            },
            "required": ["space_id"],
        },
    ),
    ToolSpec(
        name="promote_to_space",
        category="空间",
        permission_level="L1",
        description="【L1】仅在用户明确要求围绕某个主题开一个新空间时调用：自动筛选主对话相关记录、文档与提醒并同步进新空间。",
        parameters={
            "type": "object",
            "properties": {
                "suggested_name": {"type": "string", "description": "建议的中文空间名称"},
                "topic_keywords": {"type": "string", "description": "主题描述与关键词"},
                "description": {"type": "string", "description": "一句话空间职责"},
            },
            "required": ["topic_keywords"],
        },
    ),
    ToolSpec(
        name="delete_artifact",
        category="文件",
        permission_level="L2",
        description="【L2 高危拦截】请求删除云盘中的某个文档。由 Mini Sentinel 强制挂起，必须等用户批准（网页或手机均可）后才会真正执行。",
        parameters={
            "type": "object",
            "properties": {
                "artifact_id": {"type": "string", "description": "目标文档 ID"},
                "reason": {"type": "string", "description": "删除原因"},
            },
            "required": ["artifact_id", "reason"],
        },
    ),
    ToolSpec(
        name="progress_set_plan",
        category="记忆与进度",
        permission_level="L1",
        description="【L1 干活进度】在执行多步骤任务（≥3步或调研+落盘+提醒组合任务）前，先规划全部步骤展示到「干活进度看板」。",
        parameters={
            "type": "object",
            "properties": {
                "title": {"type": "string", "description": "简短的任务标题"},
                "goal": {"type": "string", "description": "总体目标说明（可选）"},
                "archive_previous": {"type": "boolean", "default": True},
                "steps": {
                    "type": "array",
                    "description": "按执行顺序排列的步骤数组（每项为简短字符串或含 title/status/summary 的对象）",
                    "items": {
                        "oneOf": [
                            {"type": "string"},
                            {
                                "type": "object",
                                "properties": {
                                    "title": {"type": "string"},
                                    "status": {
                                        "type": "string",
                                        "enum": ["pending", "in_progress", "done", "failed", "skipped"],
                                    },
                                    "summary": {"type": "string"},
                                },
                                "required": ["title"],
                            },
                        ]
                    },
                },
            },
            "required": ["title", "steps"],
        },
    ),
    ToolSpec(
        name="progress_update_step",
        category="记忆与进度",
        permission_level="L1",
        description="【L1 干活进度】实时更新当前计划中某一步的状态与一句话摘要；出错返工时填写 mistake 与 lesson 自动沉淀踩坑记录。",
        parameters={
            "type": "object",
            "properties": {
                "step": {"description": "步骤序号（从 1 开始）或步骤标题关键字"},
                "status": {
                    "type": "string",
                    "enum": ["pending", "in_progress", "done", "failed", "skipped"],
                },
                "summary": {"type": "string", "description": "一句话写清这一步具体干了什么/产出了什么"},
                "mistake": {"type": "string", "description": "可选：犯了什么错/踩了什么坑"},
                "lesson": {"type": "string", "description": "可选：≤30字的可复用避坑细则"},
                "scope": {"type": "string", "enum": ["project", "global"], "default": "project"},
            },
            "required": ["step", "status"],
        },
    ),
    ToolSpec(
        name="progress_record_lesson",
        category="记忆与进度",
        permission_level="L1",
        description="【L1 干活进度】单独记录一条踩坑经验与避坑细则，方便用户审阅或导出为开发规则。",
        parameters={
            "type": "object",
            "properties": {
                "mistake": {"type": "string", "description": "做错了什么/踩了什么坑"},
                "rule": {"type": "string", "description": "下次应遵守的避坑细则"},
                "task_title": {"type": "string"},
                "step_title": {"type": "string"},
                "scope": {"type": "string", "enum": ["project", "global"], "default": "project"},
            },
            "required": ["mistake", "rule"],
        },
    ),
    ToolSpec(
        name="progress_get_lessons",
        category="记忆与进度",
        permission_level="L0",
        description="【L0 干活进度】读取历史踩坑与避坑细则，用于开工前自查避免重蹈覆辙。",
        parameters={
            "type": "object",
            "properties": {
                "include_resolved": {"type": "boolean", "default": False},
            },
        },
    ),
    ToolSpec(
        name="read_space_app",
        category="空间",
        permission_level="L0",
        description=(
            "【L0】读取指定空间当前的 Muse 风格交互式 HTML 微应用源码（app.html）。"
            "支持按关键词定位（search）与按字符偏移分段读取（offset/limit）："
            "文件较大（>30000 字符）时不传参数默认仅返回结构索引（总字符数、行数及函数/常量/DOM id/标题锚点），不会整份返回；"
            "修改大文件请务必先用 search 定位目标位置、再用 offset/limit 分段读取，调用 patch_space_app 时用读到的精确原文片段作为 target。"
            "若本轮尚未注入规范，首次调用会自动附带《空间微应用开发规范》精简版。"
        ),
        parameters={
            "type": "object",
            "properties": {
                "space_id": {"type": "string", "description": "可选：目标空间 ID；在专属空间内可留空"},
                "search": {"type": "string", "description": "可选：关键词检索（不区分大小写），返回命中 offset、行号及前后各约 400 字符上下文"},
                "offset": {"type": "integer", "description": "可选：分段读取起始字符偏移（从 0 开始）"},
                "limit": {"type": "integer", "description": "可选：分段读取返回字符数上限（默认 6000，范围 200-30000）"},
            },
        },
    ),
    ToolSpec(
        name="save_space_app",
        category="空间",
        permission_level="L1",
        description="【L1】创建或更新指定空间的 Muse 风格交互式 HTML 微应用（app.html）。须遵循《空间微应用开发规范》（首屏内联样式置顶、禁阻塞外部 CSS、头部 ≤20%、禁横向溢出、暖纸配色与 CSS 近似油画主按钮、localStorage 必包 try/catch、禁 alert/confirm/prompt；修改已有页面前建议先调 read_space_app）。保存前自动在隔离沙箱试运行 JS，未通过时返回 errors 且不会覆盖原文件。",
        parameters={
            "type": "object",
            "properties": {
                "html": {"type": "string", "description": "完整的单页 HTML 文档源码"},
                "summary": {"type": "string", "description": "本次微应用构建或改动的简短说明"},
                "space_id": {"type": "string", "description": "可选：目标空间 ID；在专属空间内可留空"},
            },
            "required": ["html"],
        },
    ),
    ToolSpec(
        name="patch_space_app",
        category="空间",
        permission_level="L1",
        description="【L1】对已有 app.html 做原子级局部字符串替换（推荐用于修 Bug 或小改动，避免整页重写破坏其他功能；改动须遵循《空间微应用开发规范》）。落盘前同样会执行沙箱试运行校验；任一 target 未匹配或校验未通过均不会改动原文件。",
        parameters={
            "type": "object",
            "properties": {
                "edits": {
                    "type": "array",
                    "description": "替换列表，按顺序执行，每项含精确匹配的 target 与 replacement",
                    "items": {
                        "type": "object",
                        "properties": {
                            "target": {"type": "string", "description": "原 app.html 中精确匹配的片段（建议包含足够上下文确保唯一）"},
                            "replacement": {"type": "string", "description": "替换后的新片段"},
                        },
                        "required": ["target", "replacement"],
                    },
                },
                "summary": {"type": "string", "description": "本次局部修补说明"},
                "space_id": {"type": "string", "description": "可选：目标空间 ID；在专属空间内可留空"},
            },
            "required": ["edits"],
        },
    ),
    ToolSpec(
        name="inject_artifact_into_space_app",
        category="空间",
        permission_level="L1",
        description=(
            "【L1】服务端直接读取云盘纯文本文档并注入空间微应用 app.html，大内容不经模型上下文。"
            "大文档/题库/数据接入微应用优先用本工具，不要用 patch_space_app 手写大内容！"
            "支持两种定位（二选一，且在 app.html 中必须恰好命中 1 次）："
            "1) target 精确替换占位字符串；2) anchor + position('before'/'after') 在锚点前后插入。"
            "format 支持：raw（默认原文直填）、json_string（编码为 JS/JSON 双引号字符串并转义 </，最适合把 Markdown/纯文本题库注入 JS 变量）、"
            "json_raw（校验并压缩内嵌合法 JSON 对象/数组并转义 </）、html_escaped（HTML 实体转义）。"
            "落盘前自动校验体积上限（<1MB）并执行沙箱试运行，返回注入前后字符数及占位已消失验证结果。"
        ),
        parameters={
            "type": "object",
            "properties": {
                "space_id": {"type": "string", "description": "可选：目标空间 ID；在专属空间内可留空"},
                "artifact_id": {"type": "string", "description": "优先：要注入的云盘文档 ID，如 art_xxx"},
                "artifact_title": {"type": "string", "description": "备选：按文档标题匹配（未传 artifact_id 时生效；歧义时会报错并列出候选）"},
                "target": {"type": "string", "description": "与 anchor 二选一：app.html 中要替换的精确占位字符串（必须恰好命中 1 次）"},
                "anchor": {"type": "string", "description": "与 target 二选一：app.html 中的精确锚点字符串（必须恰好命中 1 次），需配合 position 使用"},
                "position": {
                    "type": "string",
                    "enum": ["before", "after"],
                    "description": "配合 anchor 使用：在锚点之前（before）或之后（after）插入文档内容",
                },
                "format": {
                    "type": "string",
                    "enum": ["raw", "json_string", "json_raw", "html_escaped"],
                    "default": "raw",
                    "description": "注入格式：raw（默认直填）/ json_string（JS/JSON 字符串转义）/ json_raw（合法 JSON 字面量内嵌）/ html_escaped（HTML 实体转义）",
                },
                "summary": {"type": "string", "description": "本次注入说明"},
            },
        },
    ),
    ToolSpec(
        name="run_cloud_sandbox",
        category="沙箱",
        permission_level="L2",
        permission_note="首次审批后可按空间 7 天自动放行",
        description=(
            "【L2 高危拦截】请求在云服务器隔离沙盒中执行 Python 代码（仅支持 python，上限 60s）。"
            "【输入目录 ./files/】执行前会自动将当前用户/当前空间的云盘文档（artifacts）以只读方式挂载到 `./files/` 下，"
            "并生成索引 `./files/manifest.json`（含 `artifact_id`、`title`、`filename`、`path`、`id_path`）与 `./files/by_id/<artifact_id><后缀>`。"
            "读取上传的 `.docx`/`.xlsx`/`.pdf` 等文件时请直接从 `./files/` 读取（解析 `.docx` 可直接使用 Python 标准库 `zipfile` + `xml.etree.ElementTree` 读取 `word/document.xml`）；"
            "**严禁全盘扫描**（禁止 `glob.glob('/**', recursive=True)`、`os.walk('/')`、`Path('/').rglob(...)` 等根目录扫描）。"
            "【输出落盘通道 ./out/】沙箱工作目录提供可写目录 `./out/`：大体积内容（完整题库、长文档、JSON/CSV/Markdown 数据、清洗结果或图表）"
            "**请直接写入 `./out/<文件名>`**，脚本正常退出后系统会自动将 `./out/` 中的文件保存为当前空间云盘文档（artifact），并在工具结果 `saved_artifacts` 中返回文档 `artifact_id`、`title`、`size_bytes`。"
            "**严禁通过 `stdout` 输出全文或循环分段 print 取回**（`stdout` 仅用于打印精炼统计/状态摘要，超长会截断）。"
            "由 Mini Sentinel 强制挂起，必须等用户批准（网页或手机均可）后才会执行；批准后系统会自动回传输出继续当前任务，同一空间（或主对话会话）内后续沙箱执行将自动放行（7 天有效，可在设置页随时撤销；用户选「仅本次」则仍需逐次确认）。"
        ),
        parameters={
            "type": "object",
            "properties": {
                "code": {"type": "string", "description": "要执行的 Python 代码（读文件用 ./files/，大体积产出直接写 ./out/<文件名> 自动落盘，不要用 stdout 输出全文，禁止全盘 glob）"},
                "language": {"type": "string", "default": "python", "description": "执行语言（当前仅支持 python）"},
                "timeout_sec": {"type": "integer", "default": 20, "description": "超时秒数（1-60）"},
                "reason": {"type": "string", "description": "执行目的与预期结果说明"},
            },
            "required": ["code", "reason"],
        },
    ),
    ToolSpec(
        name="list_vault_credentials",
        category="连接与安全",
        permission_level="L0",
        description="【L0】查看凭据保险箱中的脱敏条目列表（仅返回 label、domain、掩码用户名与备注，绝不返回明文密码）。",
        parameters={
            "type": "object",
            "properties": {
                "space_id": {"type": "string", "description": "可选：仅查看指定空间关联凭据；留空返回全部"},
            },
        },
    ),
    ToolSpec(
        name="request_credential_use",
        category="连接与安全",
        permission_level="L2",
        description="【L2 高危拦截】向用户申请授权使用凭据保险箱中的某条凭据（不会向模型暴露明文密码）。由 Mini Sentinel 挂起，等用户批准（网页或手机均可）后才可使用。",
        parameters={
            "type": "object",
            "properties": {
                "credential_id": {"type": "string", "description": "目标凭据 ID，如 cred_xxx"},
                "purpose": {"type": "string", "description": "申请使用该凭据的具体用途"},
            },
            "required": ["credential_id", "purpose"],
        },
    ),
    ToolSpec(
        name="pc_companion_status",
        category="PC",
        permission_level="L0",
        description="【L0】查询个人电脑 PC Companion 联动桥的在线状态、设备名称、系统与已开启的能力。",
        parameters={
            "type": "object",
            "properties": {},
        },
    ),
    ToolSpec(
        name="pc_run_command",
        category="PC",
        permission_level="L2",
        description="【L2 高危拦截】请求在已连接的个人电脑（PC Companion）工作区内执行终端命令。由 Mini Sentinel 强制挂起，必须等用户批准（网页或手机均可）后才会下发执行。",
        parameters={
            "type": "object",
            "properties": {
                "command": {"type": "string", "description": "要在个人电脑执行的命令"},
                "cwd": {"type": "string", "description": "可选：相对于 PC Companion 工作区的子目录"},
                "reason": {"type": "string", "description": "执行原因与影响说明"},
            },
            "required": ["command", "reason"],
        },
    ),
    ToolSpec(
        name="pc_open_browser_auth",
        category="PC",
        permission_level="L1",
        description="【L1】在已连接的个人电脑桌面默认浏览器中打开指定 http/https 网址（如 SSO 登录/OAuth 授权页）。",
        parameters={
            "type": "object",
            "properties": {
                "url": {"type": "string", "description": "仅支持 http:// 或 https:// 网址"},
            },
            "required": ["url"],
        },
    ),
    ToolSpec(
        name="connector_list",
        category="连接与安全",
        permission_level="L0",
        description="【L0】列出已配置的外部连接器（仅脱敏状态与权限，不含任何密钥）以及内置连接器目录。",
        parameters={
            "type": "object",
            "properties": {},
        },
    ),
    ToolSpec(
        name="connector_call",
        category="连接与安全",
        permission_level="L2",
        permission_note="读操作 L0 / 写操作 L2 审批",
        description=(
            "【L0 读 / L2 写拦截】调用已连接的外部服务（如 GitHub / Notion / Feishu）动作。读操作立即执行；写操作或未知动作由 Mini Sentinel 强制挂起，等用户批准（网页或手机均可）后才执行。\n"
            "注意：飞书 `send_message` 的 `params` 只需传 `receive_id` 与 `text`（或 `content`），系统会自动将纯文本包装为 JSON `{\"text\":...}`。"
            "若返回 `intercepted_by_sentinel: true`，说明审批单已生成，请勿在当前轮或用户未处理前重复发起同一操作。"
        ),
        parameters={
            "type": "object",
            "properties": {
                "connector_id": {"type": "string", "description": "已连接器 ID"},
                "action": {"type": "string", "description": "动作名（如 whoami, list_repos, create_issue, search, create_page, send_message）"},
                "params": {"type": "object", "description": "可选：动作参数对象（严禁传入明文 token 或密码）"},
            },
            "required": ["connector_id", "action"],
        },
    ),
    ToolSpec(
        name="pc_browser_open",
        category="PC",
        permission_level="L1",
        description="【L1】在个人电脑 PC Companion 的隔离浏览器中打开指定 http/https 网址（严禁非 http/https 协议）。",
        parameters={
            "type": "object",
            "properties": {
                "url": {"type": "string", "description": "仅支持 http:// 或 https:// 网址"},
            },
            "required": ["url"],
        },
    ),
    ToolSpec(
        name="pc_browser_status",
        category="PC",
        permission_level="L0",
        description="【L0】查看个人电脑隔离浏览器的可用性、运行模式、打开标签页及人工接管（takeover_active）状态。",
        parameters={
            "type": "object",
            "properties": {},
        },
    ),
    ToolSpec(
        name="pc_browser_snapshot",
        category="PC",
        permission_level="L0",
        description=(
            "【L0】抓取个人电脑隔离浏览器当前页面的视觉 + DOM 双通道脱敏快照与可交互元素引用（ref），"
            "并自动返回当前域名匹配的站点技能卡摘要（matched_skills）。"
            "默认仅返回 DOM 文本与元素；按需设 include_screenshot=true 可附带当前视口低分辨率 JPEG 截图（截图前自动遮蔽密码与敏感输入框）。"
            "安全跳过规则：当处于人工接管（takeover_active）、命中登录/密码/验证码/支付门禁，或截图压缩后仍超过 600KB 时，自动跳过截图并返回 screenshot_skipped_reason。"
        ),
        parameters={
            "type": "object",
            "properties": {
                "max_chars": {"type": "integer", "description": "最大返回字符数（500-12000，默认 6000）", "default": 6000},
                "include_screenshot": {
                    "type": "boolean",
                    "description": "可选：是否附加当前视口低分辨率 JPEG 截图（默认 false）；处于人工接管或命中敏感门禁时自动跳过",
                    "default": False,
                },
                "screenshot_quality": {
                    "type": "integer",
                    "description": "可选：JPEG 压缩质量（30-80，默认 55；仅在 include_screenshot=true 时生效）",
                    "default": 55,
                },
            },
        },
    ),
    ToolSpec(
        name="pc_browser_act",
        category="PC",
        permission_level="L2",
        permission_note="常规交互 L1 / 敏感操作 L2 审批",
        description="【L1 常规 / L2 敏感拦截】在个人电脑隔离浏览器中执行交互（click/fill/select/scroll/back/navigate）。涉及密码、验证码、OTP、支付、结算、下单、删除、转账、确认等敏感操作时由 Mini Sentinel 强制挂起，等用户批准（网页或手机均可）后执行；遇人工接管门禁会停止并提示用户接管。",
        parameters={
            "type": "object",
            "properties": {
                "action": {
                    "type": "string",
                    "enum": ["click", "fill", "select", "scroll", "back", "navigate"],
                    "description": "操作类型",
                },
                "ref": {"type": "string", "description": "可选：来自 pc_browser_snapshot 的元素引用，如 e1"},
                "value": {"type": "string", "description": "可选：fill/select 时填入或选择的值"},
                "url": {"type": "string", "description": "可选：navigate 时的目标 http/https 网址"},
                "direction": {"type": "string", "enum": ["up", "down"], "description": "可选：scroll 方向"},
                "target_label": {"type": "string", "description": "可选：目标元素可读标签，用于敏感操作安全校验"},
            },
            "required": ["action"],
        },
    ),
    ToolSpec(
        name="pc_browser_takeover",
        category="PC",
        permission_level="L1",
        description="【L1】暂停（pause）或恢复（resume）个人电脑隔离浏览器的自动化操作，便于用户在本地 Chrome 中人工完成登录、扫码、验证码或支付。",
        parameters={
            "type": "object",
            "properties": {
                "mode": {"type": "string", "enum": ["pause", "resume"], "description": "pause 暂停并交由人工接管，resume 恢复自动操作"},
            },
            "required": ["mode"],
        },
    ),
    ToolSpec(
        name="memory_search",
        category="搜索",
        permission_level="L0",
        description="【L0】使用零内存 SQLite FTS5 全库检索历史对话、云盘文档、用户画像、全局/空间记忆与避坑经验，用于回忆很久以前的决定或资料。",
        parameters={
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "中文或英文检索关键词/短语"},
                "space_id": {"type": "string", "description": "可选：限定检索范围（空间 ID 或 'main'）；留空检索全库"},
                "source_types": {
                    "type": "array",
                    "items": {"type": "string", "enum": ["message", "artifact", "space_memory", "global_memory", "profile", "lesson"]},
                    "description": "可选：限定检索来源类型",
                },
                "limit": {"type": "integer", "description": "最多返回条数（1-20，默认 8）"},
            },
            "required": ["query"],
        },
    ),
    ToolSpec(
        name="create_scheduled_job",
        category="通知",
        permission_level="L1",
        description="【L1】创建 24 小时自主定时值守任务（如每日早报、定期上网巡检、仓库动态监控）。支持仅在结果有变化时通知与单次 Token 预算上限，高风险写操作仍走 Sentinel L2 审批。",
        parameters={
            "type": "object",
            "properties": {
                "name": {"type": "string", "description": "简短任务名称，如：AI 每日晨报 / GitHub 竞品巡检"},
                "prompt": {"type": "string", "description": "每次触发时自主管家要执行的具体指令（可含网址、检索主题、落盘或汇总要求）"},
                "cron_expr": {"type": "string", "description": "东八区 5 位 Cron 表达式（间隔至少 5 分钟），如 0 8 * * * 或 0 */6 * * *"},
                "space_id": {"type": "string", "description": "可选：绑定到指定空间；留空则汇报到主对话"},
                "notify_on_change_only": {"type": "boolean", "description": "设为 true 时仅当巡检结果较上次有实质变化才推送通知与发卡片（防打扰）"},
                "max_tokens_per_run": {"type": "integer", "description": "单次执行硬性 Token 上限（2000-100000，默认 20000）"},
            },
            "required": ["name", "prompt", "cron_expr"],
        },
    ),
    ToolSpec(
        name="list_scheduled_jobs",
        category="通知",
        permission_level="L0",
        description="【L0】列出已配置的 24 小时自主定时值守任务及其上次运行状态、耗时 Token 与下次触发时间。",
        parameters={
            "type": "object",
            "properties": {
                "space_id": {"type": "string", "description": "可选：仅查看指定空间的任务"},
                "enabled_only": {"type": "boolean", "description": "可选：仅返回启用的任务"},
            },
        },
    ),
    ToolSpec(
        name="toggle_scheduled_job",
        category="通知",
        permission_level="L1",
        description="【L1】启用或暂停指定的 24 小时自主定时值守任务。",
        parameters={
            "type": "object",
            "properties": {
                "job_id": {"type": "string", "description": "任务 ID，如 job_xxx"},
                "enabled": {"type": "boolean", "description": "true 启用，false 暂停"},
            },
            "required": ["job_id", "enabled"],
        },
    ),
]

KNOWN_TOOL_NAMES: frozenset[str] = frozenset(spec.name for spec in TOOL_SPECS)


def _approval_dedup_fingerprint(action_type: str, payload: dict[str, Any]) -> str:
    """Build a canonical fingerprint for pending Sentinel L2 approvals (ignores randomized Fernet value_enc)."""
    ignored = {
        "value_enc",
        "execution_result",
        "reason",
        "resume_depth",
        "provider_id",
        "source_msg_id",
        "task_id",
        "task_chain_id",
        "grant_scope",
    }
    normalized = {k: v for k, v in (payload or {}).items() if k not in ignored}
    if action_type == "pc_browser_act" and "value_enc" in (payload or {}):
        normalized["has_enc_value"] = True
    return json.dumps(normalized, ensure_ascii=False, sort_keys=True)


def _find_pending_duplicate_approval(
    conn,
    *,
    action_type: str,
    space_id: str | None,
    payload: dict[str, Any],
    user_id: str | None = None,
) -> str | None:
    uid = config.validate_user_id(user_id) if user_id else config.get_current_user_id()
    target_fp = _approval_dedup_fingerprint(action_type, payload)
    rows = conn.execute(
        """
        SELECT id, payload_json
        FROM approvals
        WHERE user_id = ? AND status = 'pending' AND action_type = ? AND space_id IS ?
        ORDER BY created_at DESC
        LIMIT 20
        """,
        (uid, action_type, space_id),
    ).fetchall()
    for row in rows:
        try:
            existing_payload = json.loads(row["payload_json"] or "{}")
        except json.JSONDecodeError:
            continue
        if isinstance(existing_payload, dict) and _approval_dedup_fingerprint(action_type, existing_payload) == target_fp:
            return str(row["id"])
    return None


async def _create_l2_approval(
    *,
    ctx: ToolExecContext,
    action_type: str,
    space_id: str | None,
    risk_reason: str,
    payload: dict[str, Any],
    notify_title: str,
    notify_markdown: str,
    notify_plain: str,
    card_extra: dict[str, Any],
    intercept_message: str,
) -> dict[str, Any]:
    """Create a pending Mini Sentinel L2 approval row, pause the task, notify user, and emit SSE card."""
    uid = config.get_current_user_id()
    apr_id = new_id("apr")
    now = config.now_cst_iso()
    enriched_payload = dict(payload)
    if ctx.source_msg_id and not enriched_payload.get("source_msg_id"):
        enriched_payload["source_msg_id"] = ctx.source_msg_id
    if ctx.provider_id and not enriched_payload.get("provider_id"):
        enriched_payload["provider_id"] = ctx.provider_id
    if "resume_depth" not in enriched_payload:
        enriched_payload["resume_depth"] = int(ctx.resume_depth or 0)
    with get_conn() as conn:
        dup_id = _find_pending_duplicate_approval(
            conn,
            action_type=action_type,
            space_id=space_id,
            payload=enriched_payload,
            user_id=uid,
        )
        if dup_id:
            dup_card = {
                "card_type": "approval_created",
                "approval_id": dup_id,
                "action_type": action_type,
                "status": "pending",
                "supports_task_grant": action_type in SPACE_GRANTABLE_ACTION_TYPES,
                "supports_space_grant": action_type in SPACE_GRANTABLE_ACTION_TYPES,
                "space_id": space_id,
                **card_extra,
            }
            if not any(
                isinstance(a, dict) and a.get("approval_id") == dup_id
                for a in ctx.attachments
            ):
                ctx.attachments.append(dup_card)
            ctx.events.append(("approval_created", dup_card))
            return {
                "ok": True,
                "intercepted_by_sentinel": True,
                "deduplicated": True,
                "approval_id": dup_id,
                "message": (
                    f"相同操作已有一条待审批单（{dup_id}，等待用户批准中），请勿重复提交；"
                    "请直接提醒用户在对话审批卡片或「活动」页批准或拒绝即可（网页或手机均可）。"
                ),
            }
        conn.execute(
            """
            INSERT INTO approvals (id, user_id, task_id, space_id, action_type, risk_reason, payload_json, status, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, 'pending', ?)
            """,
            (apr_id, uid, ctx.task_id, space_id, action_type, risk_reason, json.dumps(enriched_payload, ensure_ascii=False), now),
        )
        conn.execute(
            "UPDATE tasks SET status = 'waiting_approval' WHERE id = ? AND user_id = ?",
            (ctx.task_id, uid),
        )

    await dispatch_notification(
        title=notify_title,
        markdown_body=notify_markdown,
        plain_body=notify_plain,
        channels=["feishu", "bark"],
        link_url=f"{config.APP_PUBLIC_URL}/?tab=activity",
        color="red",
        transport=ctx.transport,
    )

    card = {
        "card_type": "approval_created",
        "approval_id": apr_id,
        "action_type": action_type,
        "status": "pending",
        "supports_task_grant": action_type in SPACE_GRANTABLE_ACTION_TYPES,
        "supports_space_grant": action_type in SPACE_GRANTABLE_ACTION_TYPES,
        "space_id": space_id,
        "created_at": now,
        **card_extra,
    }
    ctx.attachments.append(card)
    ctx.events.append(("approval_created", card))
    return {
        "ok": True,
        "intercepted_by_sentinel": True,
        "approval_id": apr_id,
        "message": intercept_message,
    }


async def execute_tool(name: str, args: dict[str, Any], ctx: ToolExecContext) -> dict[str, Any]:
    uid = config.get_current_user_id()
    tool_name = str(name or "").strip()
    is_missing = tool_name not in KNOWN_TOOL_NAMES
    if is_missing:
        err_msg = f"未知工具: {tool_name}"
        record_tool_call(
            tool_name=tool_name,
            success=False,
            is_missing=True,
            user_id=uid,
            error_text=err_msg,
            task_id=ctx.task_id,
            space_id=ctx.current_space_id,
        )
        return {"ok": False, "error": err_msg}

    try:
        result = await _execute_tool_impl(tool_name, args, ctx, uid)
    except Exception as exc:
        record_tool_call(
            tool_name=tool_name,
            success=False,
            is_missing=False,
            user_id=uid,
            error_text=scrub_sensitive_text(str(exc)),
            task_id=ctx.task_id,
            space_id=ctx.current_space_id,
        )
        raise

    ok_flag = bool(result.get("ok", True)) if isinstance(result, dict) else True
    err_text = ""
    if not ok_flag and isinstance(result, dict):
        err_text = scrub_sensitive_text(str(result.get("error") or result.get("message") or ""))
    record_tool_call(
        tool_name=tool_name,
        success=ok_flag,
        is_missing=False,
        user_id=uid,
        error_text=err_text,
        task_id=ctx.task_id,
        space_id=ctx.current_space_id,
    )
    return result


async def _execute_tool_impl(
    name: str,
    args: dict[str, Any],
    ctx: ToolExecContext,
    uid: str,
) -> dict[str, Any]:
    if name == "web_search":
        return await web_search(
            query=str(args.get("query", "")).strip(),
            max_results=int(args.get("max_results") or 5),
            transport=ctx.transport,
        )

    if name == "web_fetch":
        raw_max_chars = args.get("max_chars")
        try:
            max_chars = 8000 if raw_max_chars is None else max(500, min(int(raw_max_chars), 20000))
        except (TypeError, ValueError):
            max_chars = 8000
        raw_offset = args.get("offset")
        try:
            offset = 0 if raw_offset is None else max(0, int(raw_offset))
        except (TypeError, ValueError):
            offset = 0
        raw_links = args.get("include_links")
        include_links = True if raw_links is None else bool(raw_links)
        try:
            return await web_fetch(
                url=str(args.get("url", "")).strip(),
                max_chars=max_chars,
                offset=offset,
                include_links=include_links,
                transport=ctx.transport,
            )
        except SSRFBlockedError as exc:
            return {
                "ok": False,
                "page_kind": "blocked",
                "error": str(exc),
                "hint": "出于安全（防 SSRF）已拦截内网、本机或元数据地址，请改用公开可访问的 http/https 链接。",
            }
        except httpx.TimeoutException as exc:
            return {
                "ok": False,
                "page_kind": "timeout",
                "error": f"网页抓取超时：{exc}",
                "hint": "目标网页响应超时或当前网络不可达，请如实告知用户，可建议稍后重试或用浏览器直接打开。",
            }

    if name == "read_artifact":
        art_id = str(args.get("artifact_id", "")).strip()
        res = read_artifact_text(art_id, max_chars=12000)
        if not res.get("is_text"):
            rel_path = str(res.get("rel_path") or "")
            fname = Path(rel_path.replace("\\", "/")).name
            ext = Path(fname).suffix.lower()
            res["filename"] = fname
            res["sandbox_path"] = f"./files/{fname}" if fname else "./files/manifest.json"
            res["sandbox_id_path"] = f"./files/by_id/{art_id}{ext}"
            res["hint"] = (
                "该文档为二进制/富文档格式，无法直接按纯文本读取。"
                f"如需解析内容，请调用 run_cloud_sandbox，直接读取 `{res['sandbox_path']}` 或 `{res['sandbox_id_path']}`"
                "（当前用户云盘文档已只读挂载在 `./files/`，完整索引见 `./files/manifest.json`；"
                "解析 `.docx` 可直接使用 Python 标准库 `zipfile` + `xml.etree.ElementTree` 读取 `word/document.xml`，严禁全盘 glob 扫描）。"
            )
        return res

    if name == "save_artifact":
        target_space = args.get("space_id") or ctx.current_space_id
        rec = create_markdown_artifact(
            title=str(args.get("title", "未命名笔记")).strip(),
            content_md=str(args.get("content_md", "")),
            summary=str(args.get("summary", "")),
            space_id=target_space or None,
            source_type="agent_generated",
        )
        card = {
            "card_type": "artifact_created",
            "artifact_id": rec["id"],
            "title": rec["title"],
            "summary": rec["summary"],
            "space_id": rec["space_id"],
            "size_bytes": rec["size_bytes"],
        }
        ctx.attachments.append(card)
        ctx.events.append(("artifact_created", card))
        return {"ok": True, "artifact_id": rec["id"], "title": rec["title"], "rel_path": rec["rel_path"]}

    if name == "create_reminder":
        raw_trigger = str(args.get("trigger_at_cst", "")).strip()
        trigger_dt = config.parse_cst_iso(raw_trigger)
        trigger_iso = trigger_dt.isoformat(timespec="seconds")
        cron_expr = (args.get("cron_expr") or "").strip() or None
        kind = "cron" if cron_expr else "once"
        if kind == "cron" and not croniter.is_valid(cron_expr):
            return {"ok": False, "error": f"cron_expr 无效: {cron_expr}"}

        target_space = (args.get("space_id") or ctx.current_space_id or "").strip() or None
        if target_space == "main":
            target_space = None
        target_artifact = (args.get("artifact_id") or "").strip() or None
        rem_id = new_id("rem")
        now = config.now_cst_iso()
        with get_conn() as conn:
            if target_space:
                sp_row = conn.execute(
                    "SELECT id FROM spaces WHERE id = ? AND user_id = ?",
                    (target_space, uid),
                ).fetchone()
                if not sp_row:
                    return {"ok": False, "error": f"目标空间不存在: {target_space}"}
            if target_artifact:
                art_row = conn.execute(
                    "SELECT id FROM artifacts WHERE id = ? AND user_id = ?",
                    (target_artifact, uid),
                ).fetchone()
                if not art_row:
                    return {"ok": False, "error": f"关联文档不存在: {target_artifact}"}
            conn.execute(
                """
                INSERT INTO reminders
                (id, user_id, space_id, artifact_id, title, detail, kind, trigger_at, cron_expr, channels_json, status, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'pending', ?)
                """,
                (
                    rem_id,
                    uid,
                    target_space,
                    target_artifact,
                    str(args.get("title", "提醒事项")).strip(),
                    str(args.get("detail", "")).strip(),
                    kind,
                    trigger_iso,
                    cron_expr,
                    json.dumps(["feishu", "bark", "web"], ensure_ascii=False),
                    now,
                ),
            )
        card = {
            "card_type": "reminder_created",
            "reminder_id": rem_id,
            "title": str(args.get("title", "提醒事项")).strip(),
            "trigger_at": trigger_iso,
            "kind": kind,
            "space_id": target_space,
        }
        ctx.attachments.append(card)
        ctx.events.append(("reminder_created", card))
        return {"ok": True, **card}

    if name == "update_profile_or_memory":
        bullet = str(args.get("new_bullet", "")).strip()
        if not bullet:
            return {"ok": False, "error": "new_bullet 不能为空"}
        line = bullet if bullet.startswith("- ") else f"- {bullet}"
        target = args.get("target")
        if target == "profile":
            target_path = config.ensure_user_dirs(uid)["profile_path"]
            target_path.parent.mkdir(parents=True, exist_ok=True)
            existing = target_path.read_text(encoding="utf-8") if target_path.exists() else ""
            target_path.write_text(existing.rstrip() + f"\n{line}\n", encoding="utf-8")
            from app.services.memory_engine import index_memory_doc

            index_memory_doc(source_type="profile", source_id="profile", title="用户画像 (profile.md)", path=target_path)
            return {"ok": True, "target": "profile.md", "added": line}
        if target == "persona":
            target_path = config.ensure_user_dirs(uid)["persona_path"]
            target_path.parent.mkdir(parents=True, exist_ok=True)
            existing = target_path.read_text(encoding="utf-8") if target_path.exists() else ""
            target_path.write_text(existing.rstrip() + f"\n{line}\n", encoding="utf-8")
            return {"ok": True, "target": "persona.md", "added": line}
        if target == "global_memory":
            target_path = config.ensure_user_dirs(uid)["global_memory_path"]
            target_path.parent.mkdir(parents=True, exist_ok=True)
            existing = target_path.read_text(encoding="utf-8") if target_path.exists() else ""
            target_path.write_text(existing.rstrip() + f"\n{line}\n", encoding="utf-8")
            from app.services.memory_engine import index_memory_doc

            index_memory_doc(source_type="global_memory", source_id="global_memory", title="全局长期记忆 (memory.md)", path=target_path)
            return {"ok": True, "target": "memory.md", "added": line}
        if target == "space_memory":
            if not ctx.current_space_id:
                return {"ok": False, "error": "当前不在专属空间内，请改用 route_to_space 或 target='profile'"}
            with get_conn() as conn:
                row = conn.execute(
                    "SELECT slug, name FROM spaces WHERE id = ? AND user_id = ?",
                    (ctx.current_space_id, uid),
                ).fetchone()
            if not row:
                return {"ok": False, "error": "空间不存在"}
            mem_path = get_space_memory_path(row["slug"], user_id=uid)
            mem_path.parent.mkdir(parents=True, exist_ok=True)
            existing = mem_path.read_text(encoding="utf-8") if mem_path.exists() else ""
            mem_path.write_text(existing.rstrip() + f"\n{line}\n", encoding="utf-8")
            from app.services.memory_engine import index_memory_doc

            index_memory_doc(
                source_type="space_memory",
                source_id=f"space_mem:{ctx.current_space_id}",
                title=f"空间记忆：{row['name']}",
                path=mem_path,
                space_id=ctx.current_space_id,
            )
            return {"ok": True, "target": f"spaces/{row['slug']}/memory.md", "added": line}
        return {"ok": False, "error": f"不支持的 target: {target}"}

    if name == "route_to_space":
        target_space_id = str(args.get("space_id", "")).strip()
        note = str(args.get("note", "") or "").strip()
        checklist_item = str(args.get("checklist_item", "") or "").strip()
        with get_conn() as conn:
            row = conn.execute(
                "SELECT * FROM spaces WHERE id = ? AND user_id = ?",
                (target_space_id, uid),
            ).fetchone()
            if not row:
                return {"ok": False, "error": f"目标空间不存在: {target_space_id}"}
            space = dict(row)
            board = json.loads(space.get("board_json") or "{}")
            if checklist_item:
                cl = list(board.get("checklist") or [])
                cl.append({"id": new_id("chk"), "text": checklist_item, "done": False})
                board["checklist"] = cl
                conn.execute(
                    "UPDATE spaces SET board_json = ?, updated_at = ? WHERE id = ? AND user_id = ?",
                    (json.dumps(board, ensure_ascii=False), config.now_cst_iso(), target_space_id, uid),
                )
        if note:
            mem_path = get_space_memory_path(space["slug"], user_id=uid)
            mem_path.parent.mkdir(parents=True, exist_ok=True)
            existing = mem_path.read_text(encoding="utf-8") if mem_path.exists() else ""
            mem_path.write_text(existing.rstrip() + f"\n- [{config.now_cst().strftime('%m-%d %H:%M')}] {note}\n", encoding="utf-8")
        return {
            "ok": True,
            "space_id": target_space_id,
            "space_name": space["name"],
            "added_note": bool(note),
            "added_checklist": bool(checklist_item),
        }

    if name == "promote_to_space":
        res = await promote_from_main_thread(
            topic_hint=str(args.get("topic_keywords") or args.get("description") or "").strip(),
            suggested_name=(args.get("suggested_name") or "").strip() or None,
            source_msg_id=ctx.source_msg_id,
            provider_id=ctx.provider_id,
            transport=ctx.transport,
        )
        ctx.attachments.append(res["card"])
        ctx.events.append(("space_created", res["card"]))
        return {
            "ok": True,
            "space_id": res["space"]["id"],
            "name": res["space"]["name"],
            "synced_artifacts": len(res["synced_artifacts"]),
            "synced_reminders": len(res["synced_reminders"]),
        }

    if name == "delete_artifact":
        # Mini Sentinel L2 hard gate: NEVER delete directly inside LLM tool execution.
        art_id = str(args.get("artifact_id", "")).strip()
        reason = str(args.get("reason", "模型提议删除")).strip()
        rec = get_artifact_record(art_id)
        if not rec:
            return {"ok": False, "error": f"文档不存在: {art_id}"}

        return await _create_l2_approval(
            ctx=ctx,
            action_type="delete_artifact",
            space_id=rec.get("space_id"),
            risk_reason=f"删除文档「{rec['title']}」：{reason}",
            payload={"artifact_id": art_id, "title": rec["title"], "rel_path": rec["rel_path"], "reason": reason},
            notify_title="🛡️ Mini Sentinel 待审批：删除文档",
            notify_markdown=f"**操作**：删除文档「{rec['title']}」（`{art_id}`）\n\n**原因**：{reason}\n\n请打开 BangBoom「活动与审批」确认放行或拒绝。",
            notify_plain=f"待审批删除文档「{rec['title']}」：{reason}",
            card_extra={"title": rec["title"], "artifact_id": art_id, "reason": reason},
            intercept_message="已由 Mini Sentinel 拦截并挂起，等用户批准（网页或手机均可，可在对话卡片或「活动」页确认）后才会真正删除。",
        )

    if name == "read_space_app":
        target_space = (str(args.get("space_id") or "").strip() or ctx.current_space_id or "").strip()
        if not target_space or target_space == "main":
            return {"ok": False, "error": "请提供有效的 space_id，或在专属空间内调用 read_space_app"}
        raw_search = args.get("search")
        search_val = str(raw_search).strip() if raw_search is not None and str(raw_search).strip() else None
        offset_val: int | None = None
        if args.get("offset") is not None and str(args.get("offset")).strip() != "":
            try:
                offset_val = int(args.get("offset"))
            except (TypeError, ValueError):
                return {"ok": False, "error": f"offset 必须是整数，收到: {args.get('offset')!r}"}
        limit_val: int | None = None
        if args.get("limit") is not None and str(args.get("limit")).strip() != "":
            try:
                limit_val = int(args.get("limit"))
            except (TypeError, ValueError):
                return {"ok": False, "error": f"limit 必须是整数，收到: {args.get('limit')!r}"}
        try:
            res = space_app_store.read_space_app_for_tool(
                target_space,
                search=search_val,
                offset=offset_val,
                limit=limit_val,
            )
            payload: dict[str, Any] = {"ok": True, **res}
            if not ctx.space_dev_spec_injected:
                from app.prompts.space_dev_spec import get_space_dev_spec_compact

                payload["dev_spec_compact"] = get_space_dev_spec_compact()
                ctx.space_dev_spec_injected = True
            return payload
        except (FileNotFoundError, ValueError) as exc:
            return {"ok": False, "error": str(exc)}

    if name == "save_space_app":
        target_space = (str(args.get("space_id") or "").strip() or ctx.current_space_id or "").strip()
        if not target_space or target_space == "main":
            return {"ok": False, "error": "请提供有效的 space_id，或在专属空间内调用 save_space_app"}
        html = str(args.get("html") or "")
        summary = str(args.get("summary") or "已更新空间专属微应用").strip()
        try:
            res = space_app_store.save_space_app(target_space, html, verify=True)
        except (FileNotFoundError, ValueError) as exc:
            return {"ok": False, "error": str(exc)}
        if not res.get("ok"):
            err_preview = "；".join(res.get("errors") or [])[:180]
            return {**res, "error": f"沙箱试运行未通过：{err_preview}"}
        ctx.events.append(("space_app_updated", {"space_id": target_space, "summary": summary}))
        return {**res, "summary": summary}

    if name == "patch_space_app":
        target_space = (str(args.get("space_id") or "").strip() or ctx.current_space_id or "").strip()
        if not target_space or target_space == "main":
            return {"ok": False, "error": "请提供有效的 space_id，或在专属空间内调用 patch_space_app"}
        edits = args.get("edits")
        summary = str(args.get("summary") or "已局部修补空间微应用").strip()
        try:
            res = space_app_store.patch_space_app(target_space, edits, verify=True)
        except (FileNotFoundError, ValueError) as exc:
            return {"ok": False, "error": str(exc)}
        if not res.get("ok"):
            err_preview = "；".join(res.get("errors") or [])[:180]
            return {**res, "error": f"局部 patch 沙箱试运行未通过：{err_preview}"}
        ctx.events.append(("space_app_updated", {"space_id": target_space, "summary": summary}))
        return {**res, "summary": summary}

    if name == "inject_artifact_into_space_app":
        target_space = (str(args.get("space_id") or "").strip() or ctx.current_space_id or "").strip()
        if not target_space or target_space == "main":
            return {"ok": False, "error": "请提供有效的 space_id，或在专属空间内调用 inject_artifact_into_space_app"}
        artifact_id = (str(args.get("artifact_id") or "").strip()) or None
        artifact_title = (str(args.get("artifact_title") or "").strip()) or None
        target_val = args.get("target")
        anchor_val = args.get("anchor")
        position_val = args.get("position")
        fmt_val = str(args.get("format") or "raw").strip() or "raw"
        summary = str(args.get("summary") or "已将文档内容服务端注入空间微应用").strip()
        try:
            res = space_app_store.inject_artifact_into_space_app(
                target_space,
                artifact_id=artifact_id,
                artifact_title=artifact_title,
                target=str(target_val) if target_val is not None else None,
                anchor=str(anchor_val) if anchor_val is not None else None,
                position=str(position_val) if position_val is not None else None,
                fmt=fmt_val,
                verify=True,
                user_id=uid,
            )
        except (FileNotFoundError, ValueError) as exc:
            return {"ok": False, "error": str(exc)}
        if not res.get("ok"):
            err_preview = "；".join(res.get("errors") or [])[:180]
            return {**res, "error": f"服务端注入沙箱试运行未通过：{err_preview}"}
        ctx.events.append(("space_app_updated", {"space_id": target_space, "summary": summary}))
        return {**res, "summary": summary}

    if name == "run_cloud_sandbox":
        code = str(args.get("code") or "")
        if not code.strip():
            return {"ok": False, "error": "执行代码不能为空"}
        language = str(args.get("language") or "python").strip() or "python"
        try:
            timeout_sec = max(1, min(int(args.get("timeout_sec") or 20), 60))
        except (TypeError, ValueError):
            timeout_sec = 20
        reason = str(args.get("reason") or "执行云端沙箱代码").strip()
        target_space = ctx.current_space_id
        if target_space == "main":
            target_space = None
        chain_id = ctx.task_chain_id or resolve_task_chain_id(ctx.task_id, user_id=uid)
        if has_space_action_grant(space_id=target_space, action_type="run_cloud_sandbox", user_id=uid):
            sbx_res = await sandbox_runner.run_cloud_sandbox(
                code=code,
                language=language,
                timeout_sec=timeout_sec,
                task_id=ctx.task_id,
                user_id=uid,
                space_id=target_space,
            )
            sbx_res.pop("mounted_files", None)
            saved_artifacts = list(sbx_res.get("saved_artifacts") or [])
            for sa in saved_artifacts:
                art_id = str(sa.get("artifact_id") or "").strip()
                if not art_id:
                    continue
                card = {
                    "card_type": "artifact_created",
                    "artifact_id": art_id,
                    "title": str(sa.get("title") or art_id),
                    "summary": str(sa.get("summary") or f"沙箱 ./out/ 自动落盘（{sa.get('size_bytes', 0)} 字节）"),
                    "space_id": sa.get("space_id"),
                    "size_bytes": int(sa.get("size_bytes") or 0),
                }
                ctx.attachments.append(card)
                ctx.events.append(("artifact_created", card))
            status_label = "成功" if sbx_res.get("ok") else ("超时" if sbx_res.get("timed_out") else "失败")
            scope_label = "本空间" if target_space else "主对话会话"
            saved_suffix = f"，已自动落盘 {len(saved_artifacts)} 份文档" if saved_artifacts else ""
            return {
                **sbx_res,
                "auto_authorized": True,
                "authorized_scope": "space" if target_space else "main",
                "space_id": target_space,
                "task_chain_id": chain_id,
                "message": (
                    f"已按{scope_label}授权自动放行云端沙箱并执行{status_label}"
                    f"（exit={sbx_res.get('exit_code')}，耗时 {sbx_res.get('duration_ms', 0)}ms{saved_suffix}）"
                ),
            }
        payload = {
            "code": code,
            "language": language,
            "timeout_sec": timeout_sec,
            "reason": reason,
            "space_id": target_space,
            "task_id": ctx.task_id,
            "task_chain_id": chain_id,
        }
        return await _create_l2_approval(
            ctx=ctx,
            action_type="run_cloud_sandbox",
            space_id=target_space,
            risk_reason=f"云端沙箱执行 {language}（{timeout_sec}s）：{reason}",
            payload=payload,
            notify_title="🛡️ Mini Sentinel 待审批：云端沙箱执行",
            notify_markdown=f"**操作**：云端沙箱执行 `{language}` 代码（超时 {timeout_sec}s）\n\n**原因**：{reason}\n\n请打开 BangBoom 对话卡片或「活动」页确认放行或拒绝（网页或手机均可）。",
            notify_plain=f"待审批云端沙箱执行（{language}）：{reason}",
            card_extra={"title": f"{language} 沙箱代码（{timeout_sec}s）", "reason": reason},
            intercept_message="已由 Mini Sentinel 拦截并挂起，等用户批准（网页或手机均可，可在对话卡片或「活动」页确认）后才会在隔离云端沙盒中执行。",
        )

    if name == "list_vault_credentials":
        raw_space = (str(args.get("space_id") or "").strip()) or None
        if raw_space == "main":
            raw_space = None
        creds = vault.list_vault_credentials_masked(space_id=raw_space)
        return {"ok": True, "count": len(creds), "credentials": creds}

    if name == "request_credential_use":
        cred_id = str(args.get("credential_id") or "").strip()
        purpose = str(args.get("purpose") or args.get("reason") or "执行需要登录鉴权的任务").strip()
        cred = vault.get_vault_credential_masked(cred_id)
        if not cred:
            return {"ok": False, "error": f"凭据不存在: {cred_id}"}
        target_space = ctx.current_space_id or cred.get("space_id")
        payload = {
            "credential_id": cred["id"],
            "label": cred["label"],
            "domain": cred.get("domain", ""),
            "purpose": purpose,
            "space_id": target_space,
        }
        return await _create_l2_approval(
            ctx=ctx,
            action_type="use_vault_credential",
            space_id=target_space,
            risk_reason=f"使用凭据「{cred['label']}」（{cred.get('domain') or '未指定域名'}）：{purpose}",
            payload=payload,
            notify_title="🛡️ Mini Sentinel 待审批：调用凭据",
            notify_markdown=f"**操作**：授权使用凭据「{cred['label']}」（`{cred.get('domain') or '-'}`）\n\n**用途**：{purpose}\n\n请打开 BangBoom「活动与审批」确认授权或拒绝。",
            notify_plain=f"待审批使用凭据「{cred['label']}」：{purpose}",
            card_extra={"title": cred["label"], "reason": purpose},
            intercept_message="已由 Mini Sentinel 拦截并挂起（明文密码不会暴露给模型），等用户批准（网页或手机均可，可在对话卡片或「活动」页确认）授权。",
        )

    if name == "pc_companion_status":
        status_info = pc_bridge.get_bridge_status(user_id=uid)
        return {"ok": True, **status_info}

    if name == "pc_run_command":
        command = str(args.get("command") or "").strip()
        if not command:
            return {"ok": False, "error": "command 不能为空"}
        cwd = str(args.get("cwd") or "").strip()
        reason = str(args.get("reason") or "在个人电脑工作区执行命令").strip()
        payload = {
            "command": command,
            "cwd": cwd,
            "reason": reason,
            "space_id": ctx.current_space_id,
        }
        return await _create_l2_approval(
            ctx=ctx,
            action_type="pc_run_command",
            space_id=ctx.current_space_id,
            risk_reason=f"个人电脑执行命令 `{command[:80]}`：{reason}",
            payload=payload,
            notify_title="🛡️ Mini Sentinel 待审批：个人电脑执行命令",
            notify_markdown=f"**操作**：PC Companion 执行 `{command[:120]}`" + (f"（目录 `{cwd}`）" if cwd else "") + f"\n\n**原因**：{reason}\n\n请打开 BangBoom「活动与审批」确认放行或拒绝。",
            notify_plain=f"待审批本机命令 `{command[:60]}`：{reason}",
            card_extra={"title": command[:80], "reason": reason},
            intercept_message="已由 Mini Sentinel 拦截并挂起，等用户批准（网页或手机均可，可在对话卡片或「活动」页确认）后才会下发至 PC Companion 执行。",
        )

    if name == "pc_open_browser_auth":
        url = str(args.get("url") or "").strip()
        if not _validate_http_url(url):
            return {"ok": False, "error": "安全拦截：仅允许打开有效的 http:// 或 https:// 网址"}
        try:
            res = await pc_bridge.call_pc_rpc("open_browser_url", {"url": url}, user_id=uid)
            return {"ok": True, "url": url, "rpc_result": res}
        except pc_bridge.BridgeOfflineError as exc:
            return {"ok": False, "offline": True, "error": str(exc)}
        except pc_bridge.BridgeRPCError as exc:
            return {"ok": False, "error": str(exc)}

    if name == "connector_list":
        from app.services import connectors as connectors_service

        items = connectors_service.list_connectors_masked(user_id=uid)
        catalog = connectors_service.get_connector_catalog()
        return {
            "ok": True,
            "count": len(items),
            "connectors": scrub_sensitive_data(items),
            "catalog": scrub_sensitive_data(catalog),
        }

    if name == "connector_call":
        from app.services import connectors as connectors_service

        connector_id = str(args.get("connector_id") or "").strip()
        action = str(args.get("action") or "").strip()
        raw_params = args.get("params")
        if not connector_id or not action:
            return {"ok": False, "error": "connector_id 和 action 均不能为空"}
        if raw_params is None:
            safe_params: dict[str, Any] = {}
        elif isinstance(raw_params, dict):
            safe_params = _strip_secret_params(raw_params)
        else:
            return {"ok": False, "error": "params 必须是 JSON 对象"}

        conn_info = connectors_service.get_connector_masked(connector_id, user_id=uid)
        if not conn_info:
            return {"ok": False, "error": f"连接器不存在: {connector_id}"}

        provider = str(conn_info.get("provider") or "").strip()
        label = str(conn_info.get("label") or provider or connector_id).strip()
        if connectors_service.is_write_action(provider, action):
            target_space = ctx.current_space_id or conn_info.get("space_id")
            risk_reason = f"调用连接器「{label}」（{provider}）执行写操作 `{action}`"
            payload = {
                "connector_id": connector_id,
                "provider": provider,
                "label": label,
                "action": action,
                "params": safe_params,
                "space_id": target_space,
            }
            params_keys = ", ".join(str(k) for k in safe_params.keys()) or "无"
            return await _create_l2_approval(
                ctx=ctx,
                action_type="connector_call",
                space_id=target_space,
                risk_reason=risk_reason,
                payload=payload,
                notify_title="🛡️ Mini Sentinel 待审批：连接器写操作",
                notify_markdown=(
                    f"**连接器**：「{label}」（`{provider}`）\n\n"
                    f"**动作**：`{action}`\n\n"
                    f"**参数字段**：`{params_keys}`\n\n"
                    "请打开 BangBoom「活动与审批」确认放行或拒绝。"
                ),
                notify_plain=f"待审批连接器写操作：{label} · {action}",
                card_extra={
                    "title": f"{label} · {action}",
                    "connector_id": connector_id,
                    "provider": provider,
                    "action": action,
                    "reason": risk_reason,
                },
                intercept_message="该连接器动作属于写操作（或未在只读白名单中），已由 Mini Sentinel 拦截并挂起，等用户批准（网页或手机均可，可在对话卡片或「活动」页确认）后才会执行。",
            )

        try:
            res = await connectors_service.execute_connector_action(
                connector_id,
                action,
                safe_params,
                transport=ctx.transport,
                user_id=uid,
            )
            cleaned = scrub_sensitive_data(res) if isinstance(res, dict) else {"result": scrub_sensitive_data(res)}
            return {"ok": bool(cleaned.get("ok", True)), "connector_id": connector_id, "provider": provider, "action": action, **cleaned}
        except Exception as exc:
            return {"ok": False, "error": scrub_sensitive_text(str(exc))[:400]}

    if name == "pc_browser_open":
        url = str(args.get("url") or "").strip()
        if not _validate_http_url(url):
            return {"ok": False, "error": "安全拦截：仅允许在隔离浏览器中打开有效的 http:// 或 https:// 网址"}
        try:
            res = await pc_bridge.call_pc_rpc("browser_open_url", {"url": url}, user_id=uid)
            cleaned = scrub_sensitive_data(res) if isinstance(res, dict) else {"rpc_result": scrub_sensitive_data(res)}
            return {"ok": bool(cleaned.get("ok", cleaned.get("opened", True))), "url": url, **cleaned}
        except pc_bridge.BridgeOfflineError as exc:
            return {"ok": False, "offline": True, "error": str(exc)}
        except pc_bridge.BridgeRPCError as exc:
            return {"ok": False, "error": scrub_sensitive_text(str(exc))}

    if name == "pc_browser_status":
        try:
            res = await pc_bridge.call_pc_rpc("browser_status", {}, user_id=uid)
            cleaned = scrub_sensitive_data(res) if isinstance(res, dict) else {"rpc_result": scrub_sensitive_data(res)}
            if isinstance(res, dict) and isinstance(res.get("takeover_active"), bool):
                pc_bridge.set_takeover_active(res["takeover_active"], user_id=uid)
            return {"ok": True, **cleaned}
        except pc_bridge.BridgeOfflineError as exc:
            return {"ok": False, "offline": True, "error": str(exc)}
        except pc_bridge.BridgeRPCError as exc:
            return {"ok": False, "error": scrub_sensitive_text(str(exc))}

    if name == "pc_browser_snapshot":
        raw_max_chars = args.get("max_chars")
        try:
            max_chars = 6000 if raw_max_chars is None else max(500, min(int(raw_max_chars), 12000))
        except (TypeError, ValueError):
            max_chars = 6000
        rpc_params: dict[str, Any] = {"max_chars": max_chars}
        if "include_screenshot" in args and args.get("include_screenshot") is not None:
            raw_inc = args.get("include_screenshot")
            rpc_params["include_screenshot"] = raw_inc if isinstance(raw_inc, bool) else False
        if "screenshot_quality" in args and args.get("screenshot_quality") is not None:
            raw_q = args.get("screenshot_quality")
            if isinstance(raw_q, bool):
                sq = 55
            elif isinstance(raw_q, float):
                sq = max(30, min(int(raw_q), 80)) if raw_q.is_integer() else 55
            else:
                try:
                    sq = max(30, min(int(raw_q), 80))
                except (TypeError, ValueError):
                    sq = 55
            rpc_params["screenshot_quality"] = sq
        try:
            res = await pc_bridge.call_pc_rpc("browser_snapshot", rpc_params, user_id=uid)
            if not isinstance(res, dict):
                return {
                    "ok": True,
                    "needs_human_takeover": False,
                    "matched_skills": [],
                    "rpc_result": scrub_sensitive_data(res),
                }
            if isinstance(res.get("takeover_active"), bool):
                pc_bridge.set_takeover_active(res["takeover_active"], user_id=uid)
            cleaned = scrub_sensitive_data(res)
            needs_takeover = bool(cleaned.get("needs_human_takeover"))
            takeover_active = bool(cleaned.get("takeover_active"))
            cleaned["needs_human_takeover"] = needs_takeover
            if needs_takeover or takeover_active:
                reason = str(cleaned.get("takeover_reason") or ("人工接管暂停中" if takeover_active else ""))
                cleaned["guidance"] = _takeover_guidance(reason)
            current_url = str(cleaned.get("url") or "").strip()
            matched_skills: list[dict[str, str]] = []
            if current_url:
                try:
                    from app.services import site_skills

                    matched_skills = [
                        {"name": s["name"], "description": s["description"]}
                        for s in site_skills.match_skills(current_url, user_id=uid)
                    ]
                except Exception:
                    logger.warning("Failed to match site skills for URL %s", current_url, exc_info=True)
                    matched_skills = []
            cleaned["matched_skills"] = matched_skills
            return {"ok": bool(cleaned.get("ok", True)), **cleaned}
        except pc_bridge.BridgeOfflineError as exc:
            return {"ok": False, "offline": True, "error": str(exc)}
        except pc_bridge.BridgeRPCError as exc:
            return {"ok": False, "error": scrub_sensitive_text(str(exc))}

    if name == "pc_browser_act":
        action = str(args.get("action") or "").strip().lower()
        if action not in _BROWSER_ALLOWED_ACTIONS:
            return {"ok": False, "error": f"不支持的浏览器动作: {action}（仅允许 click/fill/select/scroll/back/navigate）"}
        ref = str(args.get("ref") or "").strip()
        value = "" if args.get("value") is None else str(args.get("value"))
        url = str(args.get("url") or "").strip()
        direction = str(args.get("direction") or "").strip().lower()
        target_label = str(args.get("target_label") or "").strip()

        if action == "navigate":
            if not _validate_http_url(url):
                return {"ok": False, "error": "安全拦截：navigate 仅允许有效的 http:// 或 https:// 网址"}
        if action == "scroll" and direction and direction not in {"up", "down"}:
            return {"ok": False, "error": "direction 仅支持 up 或 down"}

        rpc_params: dict[str, Any] = {"action": action}
        if ref:
            rpc_params["ref"] = ref
        if args.get("value") is not None:
            rpc_params["value"] = value
        if url:
            rpc_params["url"] = url
        if direction:
            rpc_params["direction"] = direction

        matched_term = _match_sensitive_browser_target(
            action=action,
            ref=ref,
            value=value,
            target_label=target_label,
        )

        async def _escalate_browser_approval(reason_detail: str) -> dict[str, Any]:
            target_desc = target_label or ref or url or action
            payload: dict[str, Any] = {k: v for k, v in rpc_params.items() if k != "value"}
            payload["space_id"] = ctx.current_space_id
            if target_label:
                payload["target_label"] = target_label
            has_val = args.get("value") is not None and value != ""
            if has_val:
                payload["value_enc"] = encrypt_secret(value)
                payload["value"] = "***"
            elif args.get("value") is not None:
                payload["value"] = ""
            val_note = "（已隐藏输入值）" if has_val else ""
            risk_reason = f"隔离浏览器敏感操作 `{action}`（目标：{target_desc[:80]}）{val_note}：{reason_detail}"
            return await _create_l2_approval(
                ctx=ctx,
                action_type="pc_browser_act",
                space_id=ctx.current_space_id,
                risk_reason=risk_reason,
                payload=payload,
                notify_title="🛡️ Mini Sentinel 待审批：隔离浏览器敏感操作",
                notify_markdown=(
                    f"**操作**：隔离浏览器 `{action}`（目标 `{target_desc[:80]}`）{val_note}\n\n"
                    f"**触发原因**：{reason_detail}\n\n"
                    "请打开 BangBoom「活动与审批」确认放行或拒绝。"
                ),
                notify_plain=f"待审批浏览器敏感操作 {action}（{target_desc[:40]}）：{reason_detail}",
                card_extra={
                    "title": f"浏览器 {action} · {target_desc[:60]}",
                    "action": action,
                    "ref": ref or None,
                    "reason": reason_detail,
                },
                intercept_message="检测到敏感浏览器操作（如密码/OTP/支付/结算/提交订单/删除等），已由 Mini Sentinel 拦截并挂起，等用户批准（网页或手机均可，可在对话卡片或「活动」页确认）后才会下发执行。",
            )

        if matched_term:
            return await _escalate_browser_approval(f"命中敏感词「{matched_term}」")

        try:
            res = await pc_bridge.call_pc_rpc("browser_act", rpc_params, user_id=uid)
            if not isinstance(res, dict):
                return {"ok": True, "action": action, "rpc_result": scrub_sensitive_data(res)}
            if isinstance(res.get("takeover_active"), bool):
                pc_bridge.set_takeover_active(res["takeover_active"], user_id=uid)
            if res.get("requires_approval") is True:
                return await _escalate_browser_approval(
                    scrub_sensitive_text(str(res.get("message") or res.get("reason") or "PC Companion 判定为敏感目标"))[:140]
                )
            cleaned = scrub_sensitive_data(res)
            if cleaned.get("needs_human_takeover") is True or cleaned.get("takeover_active") is True:
                reason = str(cleaned.get("takeover_reason") or cleaned.get("message") or "")
                return {
                    **cleaned,
                    "ok": False,
                    "needs_human_takeover": bool(cleaned.get("needs_human_takeover")),
                    "takeover_active": bool(cleaned.get("takeover_active")),
                    "guidance": _takeover_guidance(reason),
                }
            return {"ok": bool(cleaned.get("ok", True)), **cleaned}
        except pc_bridge.BridgeOfflineError as exc:
            return {"ok": False, "offline": True, "error": str(exc)}
        except pc_bridge.BridgeRPCError as exc:
            return {"ok": False, "error": scrub_sensitive_text(str(exc))}

    if name == "pc_browser_takeover":
        mode = str(args.get("mode") or "").strip().lower()
        if mode not in {"pause", "resume"}:
            return {"ok": False, "error": "mode 仅支持 pause 或 resume"}
        try:
            res = await pc_bridge.call_pc_rpc("browser_takeover", {"mode": mode}, user_id=uid)
            cleaned = scrub_sensitive_data(res) if isinstance(res, dict) else {}
            if isinstance(res, dict) and isinstance(res.get("takeover_active"), bool):
                active = res["takeover_active"]
            else:
                active = mode == "pause"
            pc_bridge.set_takeover_active(active, user_id=uid)
            default_msg = "已暂停自动操作，请在本地隔离 Chrome 中人工接管。" if active else "已退出人工接管并恢复自动操作。"
            return {
                "ok": bool(cleaned.get("ok", True)),
                "mode": mode,
                "takeover_active": active,
                "message": str(cleaned.get("message") or default_msg),
            }
        except pc_bridge.BridgeOfflineError as exc:
            return {"ok": False, "offline": True, "error": str(exc)}
        except pc_bridge.BridgeRPCError as exc:
            return {"ok": False, "error": scrub_sensitive_text(str(exc))}

    if name == "progress_set_plan":
        snap = progress_store.set_plan(
            title=str(args.get("title", "当前任务")),
            goal=str(args.get("goal", "") or ""),
            steps=args.get("steps") or [],
            archive_previous=bool(args.get("archive_previous", True)),
            space_id=ctx.current_space_id,
            task_id=ctx.task_id,
        )
        ctx.events.append(("progress_updated", snap))
        return {
            "ok": True,
            "plan_id": snap["active_task"]["id"] if snap.get("active_task") else None,
            "total_steps": snap["metrics"]["total"],
            "message": f"已设定计划「{snap['active_task']['title']}」，共 {snap['metrics']['total']} 步。",
        }

    if name == "progress_update_step":
        snap = progress_store.update_step(
            step=args.get("step"),
            status=str(args.get("status", "in_progress")),
            summary=args.get("summary"),
            mistake=args.get("mistake"),
            lesson=args.get("lesson"),
            scope=str(args.get("scope", "project") or "project"),
            space_id=ctx.current_space_id,
        )
        ctx.events.append(("progress_updated", snap))
        m = snap["metrics"]
        return {
            "ok": True,
            "completed": m["completed"],
            "total": m["total"],
            "percent": m["percent"],
            "message": f"进度已更新：{m['completed']}/{m['total']} ({m['percent']}%)",
        }

    if name == "progress_record_lesson":
        res = progress_store.record_lesson(
            mistake=str(args.get("mistake", "") or ""),
            rule=str(args.get("rule", "") or ""),
            task_title=str(args.get("task_title", "") or ""),
            step_title=str(args.get("step_title", "") or ""),
            scope=str(args.get("scope", "project") or "project"),
            space_id=ctx.current_space_id,
        )
        ctx.events.append(("progress_updated", res["snapshot"]))
        return {"ok": True, "lesson_id": res["lesson"]["id"], "message": "已记录踩坑与避坑细则"}

    if name == "progress_get_lessons":
        lessons = progress_store.get_lessons(include_resolved=bool(args.get("include_resolved", False)))
        return {"ok": True, "count": len(lessons), "lessons": lessons[:20]}

    if name == "memory_search":
        from app.services.memory_engine import memory_search

        raw_types = args.get("source_types")
        source_types = [str(t) for t in raw_types] if isinstance(raw_types, list) else None
        res = memory_search(
            query=str(args.get("query") or "").strip(),
            space_id=(str(args.get("space_id") or "").strip() or None),
            source_types=source_types,
            limit=int(args.get("limit") or 8),
        )
        return scrub_sensitive_data(res)

    if name == "create_scheduled_job":
        from app.services.scheduled_jobs import DEFAULT_MAX_TOKENS_PER_RUN, create_scheduled_job

        target_space = (str(args.get("space_id") or "").strip() or ctx.current_space_id or None)
        if target_space == "main":
            target_space = None
        try:
            job = create_scheduled_job(
                name=str(args.get("name") or "").strip(),
                prompt=str(args.get("prompt") or "").strip(),
                cron_expr=str(args.get("cron_expr") or "").strip(),
                space_id=target_space,
                notify_on_change_only=bool(args.get("notify_on_change_only", False)),
                max_tokens_per_run=int(args.get("max_tokens_per_run") or DEFAULT_MAX_TOKENS_PER_RUN),
                user_id=uid,
            )
        except (LookupError, ValueError) as exc:
            return {"ok": False, "error": str(exc)}
        card = {
            "card_type": "scheduled_job_created",
            "job_id": job["id"],
            "title": job["name"],
            "detail": f"Cron `{job['cron_expr']}` · 下次执行 {job['next_run_at']}",
            "space_id": job["space_id"],
        }
        ctx.attachments.append(card)
        ctx.events.append(("scheduled_job_created", card))
        return {"ok": True, "job": job, "message": f"已创建 24h 值守任务「{job['name']}」，下次执行：{job['next_run_at']}"}

    if name == "list_scheduled_jobs":
        from app.services.scheduled_jobs import list_scheduled_jobs

        jobs_list = list_scheduled_jobs(
            space_id=(str(args.get("space_id") or "").strip() or None),
            enabled_only=bool(args.get("enabled_only", False)),
            user_id=uid,
        )
        return {"ok": True, "count": len(jobs_list), "jobs": jobs_list}

    if name == "toggle_scheduled_job":
        from app.services.scheduled_jobs import update_scheduled_job

        job_id = str(args.get("job_id") or "").strip()
        if not job_id:
            return {"ok": False, "error": "job_id 不能为空"}
        try:
            job = update_scheduled_job(job_id, enabled=bool(args.get("enabled", True)), user_id=uid)
        except (LookupError, ValueError) as exc:
            return {"ok": False, "error": str(exc)}
        state_str = "已启用" if job["enabled"] else "已暂停"
        return {"ok": True, "job": job, "message": f"24h 值守任务「{job['name']}」{state_str}"}

    return {"ok": False, "error": f"未知工具: {name}"}
