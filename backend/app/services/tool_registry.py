from __future__ import annotations

import logging
import re
from datetime import timedelta
from typing import Any, Sequence

from app import config
from app.db.database import get_conn, new_id
from app.services.llm_router import ToolSpec

logger = logging.getLogger("mini-muse.tool_registry")

CATEGORY_ORDER: tuple[str, ...] = (
    "文件",
    "空间",
    "沙箱",
    "搜索",
    "通知",
    "PC",
    "连接与安全",
    "记忆与进度",
)

VALID_PERMISSION_LEVELS = frozenset({"L0", "L1", "L2"})

_LEADING_TAG_RE = re.compile(r"^\s*【([^】]+)】\s*")
_LEVEL_TOKEN_RE = re.compile(r"\bL([012])\b", re.IGNORECASE)

# Fallback classification when a ToolSpec omits explicit category metadata.
_FALLBACK_CATEGORY_RULES: tuple[tuple[tuple[str, ...], str], ...] = (
    (("artifact", "file", "doc"), "文件"),
    (("space",), "空间"),
    (("sandbox",), "沙箱"),
    (("web_", "search", "fetch"), "搜索"),
    (("reminder", "scheduled_job", "notify"), "通知"),
    (("pc_", "browser"), "PC"),
    (("connector", "vault", "credential"), "连接与安全"),
    (("progress_", "memory", "profile", "persona"), "记忆与进度"),
)


def infer_permission_level(spec: ToolSpec) -> tuple[str, str]:
    """Resolve canonical permission level (L0/L1/L2) and optional note from a ToolSpec."""
    explicit_level = str(spec.permission_level or "").strip().upper()
    explicit_note = str(spec.permission_note or "").strip()
    if explicit_level in VALID_PERMISSION_LEVELS:
        return explicit_level, explicit_note

    match = _LEADING_TAG_RE.match(spec.description or "")
    tag_text = match.group(1).strip() if match else ""
    found = sorted({f"L{m.group(1)}" for m in _LEVEL_TOKEN_RE.finditer(tag_text)})
    if not found:
        return "L1", explicit_note
    # Hybrid tools (e.g. L0 read / L2 write) use the strictest level as canonical.
    canonical = found[-1]
    note = explicit_note or (tag_text if len(found) > 1 else "")
    return canonical, note


def infer_category(spec: ToolSpec) -> str:
    """Resolve Chinese tool category from explicit metadata or tool name prefix."""
    explicit = str(spec.category or "").strip()
    if explicit:
        return explicit
    lower_name = (spec.name or "").strip().lower()
    for tokens, category in _FALLBACK_CATEGORY_RULES:
        if any(tok in lower_name for tok in tokens):
            return category
    return "其他"


def clean_tool_description(raw_description: str) -> str:
    """Strip the leading 【L0/L1/L2...】 badge while preserving full Chinese description."""
    text = str(raw_description or "").strip()
    return _LEADING_TAG_RE.sub("", text, count=1).strip() or text


def build_short_summary(description: str, max_chars: int = 96) -> str:
    """Extract a concise one-line Chinese summary from a cleaned tool description."""
    first_line = str(description or "").strip().splitlines()[0].strip() if description else ""
    if not first_line:
        return ""
    for sep in ("。", "；"):
        idx = first_line.find(sep)
        if 8 <= idx < max_chars:
            return first_line[: idx + 1]
    if len(first_line) <= max_chars:
        return first_line
    return first_line[: max_chars - 1].rstrip() + "…"


def _format_param_type(schema: dict[str, Any]) -> str:
    raw_type = schema.get("type")
    if isinstance(raw_type, str) and raw_type:
        if raw_type == "array":
            items = schema.get("items")
            if isinstance(items, dict) and isinstance(items.get("type"), str):
                return f"{items['type']}[]"
            return "array"
        return raw_type
    if isinstance(schema.get("oneOf"), list):
        types = [
            str(opt.get("type"))
            for opt in schema["oneOf"]
            if isinstance(opt, dict) and isinstance(opt.get("type"), str)
        ]
        if types:
            return " | ".join(types)
    return "any"


def extract_parameter_items(parameters: dict[str, Any] | None) -> list[dict[str, Any]]:
    """Build structured parameter summaries from a JSON Schema object."""
    if not isinstance(parameters, dict):
        return []
    props = parameters.get("properties")
    if not isinstance(props, dict) or not props:
        return []
    required_set = {
        str(name)
        for name in (parameters.get("required") or [])
        if isinstance(name, str)
    }

    items: list[dict[str, Any]] = []
    for prop_name, raw_schema in props.items():
        schema = raw_schema if isinstance(raw_schema, dict) else {}
        enum_vals = schema.get("enum")
        items.append(
            {
                "name": str(prop_name),
                "type": _format_param_type(schema),
                "required": str(prop_name) in required_set,
                "description": str(schema.get("description") or "").strip(),
                "default": schema.get("default") if "default" in schema else None,
                "enum": [str(v) for v in enum_vals] if isinstance(enum_vals, list) else None,
            }
        )
    # Keep required params first while preserving declaration order within each group.
    items.sort(key=lambda item: (0 if item["required"] else 1))
    return items


def format_params_summary(param_items: list[dict[str, Any]]) -> str:
    """Format a compact one-line parameter overview, e.g. 'query* (string), max_results (integer)'."""
    if not param_items:
        return "无参数"
    parts = [
        f"{p['name']}{'*' if p['required'] else ''} ({p['type']})"
        for p in param_items
    ]
    return ", ".join(parts)


def get_registered_tool_specs() -> list[ToolSpec]:
    from app.services.tools import TOOL_SPECS

    return list(TOOL_SPECS)


def get_known_tool_names() -> frozenset[str]:
    return frozenset(spec.name for spec in get_registered_tool_specs())


def build_tool_catalog(specs: Sequence[ToolSpec] | None = None) -> list[dict[str, Any]]:
    """Aggregate structured tool registry entries from ToolSpec definitions."""
    source_specs = list(specs) if specs is not None else get_registered_tool_specs()
    catalog: list[dict[str, Any]] = []
    for spec in source_specs:
        level, note = infer_permission_level(spec)
        category = infer_category(spec)
        cleaned_desc = clean_tool_description(spec.description)
        param_items = extract_parameter_items(spec.parameters)
        catalog.append(
            {
                "name": spec.name,
                "description": cleaned_desc,
                "summary": build_short_summary(cleaned_desc),
                "raw_description": spec.description,
                "category": category,
                "permission_level": level,
                "permission_note": note,
                "params_summary": format_params_summary(param_items),
                "parameters": param_items,
            }
        )
    return catalog


def ordered_categories(catalog: Sequence[dict[str, Any]]) -> list[str]:
    """Return categories present in catalog ordered by canonical CATEGORY_ORDER."""
    present = {str(item.get("category") or "其他") for item in catalog}
    ordered = [cat for cat in CATEGORY_ORDER if cat in present]
    extras = sorted(cat for cat in present if cat not in CATEGORY_ORDER)
    return ordered + extras


def record_tool_call(
    *,
    tool_name: str,
    success: bool,
    is_missing: bool = False,
    user_id: str | None = None,
    error_text: str = "",
    task_id: str | None = None,
    space_id: str | None = None,
    called_at: str | None = None,
) -> str | None:
    """Persist a single tool invocation or missing-tool attempt to SQLite.

    Never raises: telemetry failures must not disrupt tool execution.
    """
    clean_name = (str(tool_name or "").strip() or "(empty)")[:120]
    try:
        uid = config.validate_user_id(user_id) if user_id else config.get_current_user_id()
    except Exception:
        uid = config.DEFAULT_ADMIN_USER_ID
    ts = str(called_at or config.now_cst_iso()).strip()
    err = str(error_text or "").strip()[:300]
    row_id = new_id("tcl")
    try:
        with get_conn() as conn:
            conn.execute(
                """
                INSERT INTO tool_call_logs
                    (id, user_id, tool_name, success, is_missing, error_text, task_id, space_id, called_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    row_id,
                    uid,
                    clean_name,
                    1 if (success and not is_missing) else 0,
                    1 if is_missing else 0,
                    err,
                    (str(task_id).strip() or None) if task_id else None,
                    (str(space_id).strip() or None) if space_id else None,
                    ts,
                ),
            )
        return row_id
    except Exception as exc:
        logger.warning("Failed to record tool call stat for %s: %s", clean_name, exc)
        return None


def get_tool_call_stats(
    *,
    days: int = 7,
    user_id: str | None = None,
    include_all_users: bool = False,
    top_limit: int = 10,
    missing_limit: int = 10,
    catalog_by_name: dict[str, dict[str, Any]] | None = None,
) -> tuple[dict[str, Any], dict[str, dict[str, int]]]:
    """Aggregate recent tool invocation and missing-tool statistics.

    Returns (stats_dict, per_tool_counts_map).
    """
    window_days = max(1, min(int(days or 7), 90))
    cutoff_iso = (config.now_cst() - timedelta(days=window_days)).isoformat(timespec="seconds")
    where_sql = "called_at >= ?"
    params: list[Any] = [cutoff_iso]
    if not include_all_users:
        uid = config.validate_user_id(user_id) if user_id else config.get_current_user_id()
        where_sql += " AND user_id = ?"
        params.append(uid)

    with get_conn() as conn:
        totals_row = conn.execute(
            f"""
            SELECT
                SUM(CASE WHEN is_missing = 0 THEN 1 ELSE 0 END) AS total_calls,
                SUM(CASE WHEN is_missing = 0 AND success = 1 THEN 1 ELSE 0 END) AS success_calls,
                SUM(CASE WHEN is_missing = 0 AND success = 0 THEN 1 ELSE 0 END) AS failed_calls,
                SUM(CASE WHEN is_missing = 1 THEN 1 ELSE 0 END) AS missing_calls
            FROM tool_call_logs
            WHERE {where_sql}
            """,
            params,
        ).fetchone()

        known_rows = conn.execute(
            f"""
            SELECT
                tool_name,
                COUNT(*) AS total_calls,
                SUM(CASE WHEN success = 1 THEN 1 ELSE 0 END) AS success_calls,
                SUM(CASE WHEN success = 0 THEN 1 ELSE 0 END) AS failed_calls,
                MAX(called_at) AS last_called_at
            FROM tool_call_logs
            WHERE {where_sql} AND is_missing = 0
            GROUP BY tool_name
            ORDER BY total_calls DESC, last_called_at DESC, tool_name ASC
            """,
            params,
        ).fetchall()

        missing_rows = conn.execute(
            f"""
            SELECT
                tool_name,
                COUNT(*) AS count,
                MAX(called_at) AS last_called_at
            FROM tool_call_logs
            WHERE {where_sql} AND is_missing = 1
            GROUP BY tool_name
            ORDER BY count DESC, last_called_at DESC, tool_name ASC
            LIMIT ?
            """,
            [*params, max(1, int(missing_limit))],
        ).fetchall()

    meta_map = catalog_by_name or {}
    per_tool_counts: dict[str, dict[str, int]] = {}
    top_tools: list[dict[str, Any]] = []
    for idx, row in enumerate(known_rows):
        t_name = str(row["tool_name"])
        total = int(row["total_calls"] or 0)
        succ = int(row["success_calls"] or 0)
        fail = int(row["failed_calls"] or 0)
        per_tool_counts[t_name] = {
            "call_count": total,
            "success_count": succ,
            "failed_count": fail,
        }
        if idx < max(1, int(top_limit)):
            meta = meta_map.get(t_name) or {}
            top_tools.append(
                {
                    "tool_name": t_name,
                    "category": str(meta.get("category") or "其他"),
                    "permission_level": str(meta.get("permission_level") or "L1"),
                    "total_calls": total,
                    "success_calls": succ,
                    "failed_calls": fail,
                    "success_rate": round(succ / total, 4) if total > 0 else 0.0,
                    "last_called_at": str(row["last_called_at"] or ""),
                }
            )

    missing_tools = [
        {
            "tool_name": str(row["tool_name"]),
            "count": int(row["count"] or 0),
            "last_called_at": str(row["last_called_at"] or ""),
        }
        for row in missing_rows
    ]

    stats = {
        "window_days": window_days,
        "scope": "all" if include_all_users else "self",
        "total_calls": int(totals_row["total_calls"] or 0) if totals_row else 0,
        "success_calls": int(totals_row["success_calls"] or 0) if totals_row else 0,
        "failed_calls": int(totals_row["failed_calls"] or 0) if totals_row else 0,
        "missing_calls": int(totals_row["missing_calls"] or 0) if totals_row else 0,
        "top_tools": top_tools,
        "missing_tools": missing_tools,
    }
    return stats, per_tool_counts


def get_tools_overview(
    *,
    user_id: str,
    is_admin: bool,
    days: int = 7,
    category: str | None = None,
    permission_level: str | None = None,
    q: str | None = None,
) -> dict[str, Any]:
    """Build complete response payload for GET /api/tools."""
    full_catalog = build_tool_catalog()
    categories = ordered_categories(full_catalog)
    catalog_by_name = {item["name"]: item for item in full_catalog}

    stats, per_tool_counts = get_tool_call_stats(
        days=days,
        user_id=user_id,
        include_all_users=is_admin,
        catalog_by_name=catalog_by_name,
    )

    cat_filter = str(category or "").strip()
    level_filter = str(permission_level or "").strip().upper()
    query_lower = str(q or "").strip().lower()

    enriched: list[dict[str, Any]] = []
    for item in full_catalog:
        if cat_filter and item["category"] != cat_filter:
            continue
        if level_filter and item["permission_level"] != level_filter:
            continue
        if query_lower:
            param_blob = " ".join(
                f"{p['name']} {p['description']}" for p in item.get("parameters", [])
            )
            haystack = " ".join(
                (
                    item["name"],
                    item["description"],
                    item["category"],
                    item["permission_level"],
                    item["params_summary"],
                    param_blob,
                )
            ).lower()
            if query_lower not in haystack:
                continue

        counts = per_tool_counts.get(item["name"], {})
        enriched.append(
            {
                **item,
                "call_count_7d": int(counts.get("call_count", 0)),
                "success_count_7d": int(counts.get("success_count", 0)),
                "failed_count_7d": int(counts.get("failed_count", 0)),
            }
        )

    return {
        "total": len(enriched),
        "registered_total": len(full_catalog),
        "categories": categories,
        "tools": enriched,
        "stats": stats,
    }
