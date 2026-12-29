from __future__ import annotations

import bisect
import difflib
import html as html_mod
import json
import logging
import re
from pathlib import Path
from typing import Any

from app import config
from app.db.database import get_conn
from app.services.artifacts_store import _is_text_artifact, resolve_safe_path
from app.services.space_app_verifier import (
    post_write_static_check_space_app_html,
    verify_space_app_html,
)

logger = logging.getLogger("mini-muse.space_app_store")

_MAX_APP_HTML_BYTES = 1_000_000
INJECT_ARTIFACT_FORMATS = frozenset({"raw", "json_string", "json_raw", "html_escaped"})
LARGE_APP_INDEX_THRESHOLD = 30_000
DEFAULT_READ_APP_LIMIT = 6_000
MIN_READ_APP_LIMIT = 200
MAX_READ_APP_LIMIT = 30_000
SEARCH_CONTEXT_CHARS = 400
SEARCH_MAX_MATCHES = 8
MAX_INDEX_ANCHORS = 80

_ANCHOR_TAG_RE = re.compile(r"<(style|script)\b([^>]*)>", re.IGNORECASE)
_ANCHOR_HEADING_RE = re.compile(r"<(h[1-4])\b[^>]*>([\s\S]{1,160}?)</\1>", re.IGNORECASE)
_ANCHOR_ID_RE = re.compile(
    r"<(div|section|main|header|nav|form|aside|article|template|button|input|textarea|ul|table|canvas|dialog)\b[^>]*\bid=[\"']([^\"']{1,80})[\"']",
    re.IGNORECASE,
)
_ANCHOR_JS_FUNC_RE = re.compile(
    r"(?:^|[\n;{}])\s*(?:async\s+)?function\s+([A-Za-z_$][\w$]*)\s*\(",
)
_ANCHOR_JS_ASSIGN_FUNC_RE = re.compile(
    r"(?:^|[\n;{}])\s*(?:const|let|var)\s+([A-Za-z_$][\w$]*)\s*=\s*(?:async\s+)?(?:function\b|\([^)]*\)\s*=>|[A-Za-z_$][\w$]*\s*=>)",
)
_ANCHOR_JS_CONST_RE = re.compile(
    r"(?:^|[\n;{}])\s*(?:const|let|var)\s+([A-Z][A-Z0-9_]{2,40})\s*=",
)
_ANCHOR_JS_CLASS_RE = re.compile(
    r"(?:^|[\n;{}])\s*class\s+([A-Za-z_$][\w$]*)\b",
)
_HTML_STRIP_RE = re.compile(r"<[^>]+>")


def _build_line_offsets(text: str) -> list[int]:
    offsets = [0]
    idx = text.find("\n")
    while idx != -1:
        offsets.append(idx + 1)
        idx = text.find("\n", idx + 1)
    return offsets


def _offset_to_line(line_offsets: list[int], offset: int) -> int:
    return bisect.bisect_right(line_offsets, max(0, offset))


def _extract_space_app_anchors(
    html: str,
    *,
    line_offsets: list[int] | None = None,
    max_anchors: int = MAX_INDEX_ANCHORS,
) -> tuple[list[dict[str, Any]], int, bool]:
    """Extract structural anchors (tags, headings, JS functions/constants, key IDs) with offset & line."""
    offsets = line_offsets if line_offsets is not None else _build_line_offsets(html)
    primary: list[dict[str, Any]] = []
    dom_ids: list[dict[str, Any]] = []
    seen: set[tuple[int, str, str]] = set()

    def _add(bucket: list[dict[str, Any]], kind: str, name: str, pos: int) -> None:
        clean_name = re.sub(r"\s+", " ", (name or "").strip())[:80]
        if not clean_name:
            return
        key = (pos, kind, clean_name)
        if key in seen:
            return
        seen.add(key)
        bucket.append(
            {
                "kind": kind,
                "name": clean_name,
                "offset": pos,
                "line": _offset_to_line(offsets, pos),
            }
        )

    for m in _ANCHOR_TAG_RE.finditer(html):
        tag = m.group(1).lower()
        attrs = (m.group(2) or "").strip()
        id_m = re.search(r"\bid=[\"']([^\"']+)[\"']", attrs, re.IGNORECASE)
        label = f"<{tag}#{id_m.group(1)}>" if id_m else f"<{tag}>"
        _add(primary, tag, label, m.start())

    for m in _ANCHOR_HEADING_RE.finditer(html):
        tag = m.group(1).lower()
        inner = _HTML_STRIP_RE.sub("", m.group(2) or "").strip()
        if inner:
            _add(primary, tag, inner[:60], m.start())

    for m in _ANCHOR_JS_FUNC_RE.finditer(html):
        _add(primary, "function", m.group(1), m.start(1))

    for m in _ANCHOR_JS_ASSIGN_FUNC_RE.finditer(html):
        _add(primary, "function", m.group(1), m.start(1))

    for m in _ANCHOR_JS_CONST_RE.finditer(html):
        _add(primary, "const", m.group(1), m.start(1))

    for m in _ANCHOR_JS_CLASS_RE.finditer(html):
        _add(primary, "class", m.group(1), m.start(1))

    for m in _ANCHOR_ID_RE.finditer(html):
        _add(dom_ids, "id", f"#{m.group(2)} ({m.group(1).lower()})", m.start())

    primary.sort(key=lambda item: item["offset"])
    dom_ids.sort(key=lambda item: item["offset"])
    total_anchors = len(primary) + len(dom_ids)

    cap = max(1, int(max_anchors))
    if len(primary) >= cap:
        kept = primary[:cap]
    else:
        kept = primary + dom_ids[: cap - len(primary)]
    kept.sort(key=lambda item: item["offset"])
    return kept, total_anchors, total_anchors > len(kept)


def _resolve_uid(user_id: str | None = None) -> str:
    return config.validate_user_id(user_id) if user_id else config.get_current_user_id()


def _safe_slug(slug: str) -> str:
    cleaned = (slug or "").strip()
    if not cleaned or "/" in cleaned or "\\" in cleaned or ".." in cleaned:
        raise ValueError(f"非法空间标识: {slug}")
    return cleaned


def get_space_app_path(slug: str, user_id: str | None = None) -> Path:
    """Return the path to the current user's spaces/<slug>/app.html."""
    uid = _resolve_uid(user_id)
    safe = _safe_slug(slug)
    root = config.get_user_paths(uid)["spaces_files_dir"].resolve()
    candidate = (root / safe / "app.html").resolve()
    candidate.relative_to(root)
    return candidate


def _load_space_row(space_id: str, user_id: str | None = None) -> dict[str, Any]:
    uid = _resolve_uid(user_id)
    with get_conn() as conn:
        row = conn.execute(
            "SELECT * FROM spaces WHERE id = ? AND user_id = ?",
            (space_id, uid),
        ).fetchone()
    if not row:
        raise FileNotFoundError(f"空间不存在: {space_id}")
    return dict(row)


def get_space_app(space_id: str, user_id: str | None = None) -> dict[str, Any]:
    """Load the saved micro-app HTML for a Space."""
    uid = _resolve_uid(user_id)
    space = _load_space_row(space_id, user_id=uid)
    app_path = get_space_app_path(space["slug"], user_id=uid)
    if not app_path.exists():
        return {"space_id": space_id, "has_app": False, "html": ""}
    html = app_path.read_text(encoding="utf-8")
    return {
        "space_id": space_id,
        "has_app": bool(html.strip()),
        "html": html,
    }


def read_space_app_for_tool(
    space_id: str,
    *,
    search: str | None = None,
    offset: int | None = None,
    limit: int | None = None,
    user_id: str | None = None,
) -> dict[str, Any]:
    """Read app.html for LLM tool calls with search, offset/limit slicing, and large-file index mode."""
    base = get_space_app(space_id, user_id=user_id)
    html = str(base.get("html") or "")
    has_app = bool(base.get("has_app"))
    total_chars = len(html)
    total_lines = (html.count("\n") + 1) if html else 0

    if not has_app:
        out: dict[str, Any] = {
            "space_id": space_id,
            "has_app": False,
            "html": "",
            "total_chars": 0,
            "total_lines": 0,
        }
        if search is not None and str(search).strip():
            out["mode"] = "search"
            out["search"] = str(search).strip()
            out["total_matches"] = 0
            out["matches"] = []
            out["truncated"] = False
            out["message"] = "当前空间尚无 app.html，无法检索；请先用 save_space_app 创建页面。"
        return out

    needle = str(search).strip() if search is not None else ""
    line_offsets = _build_line_offsets(html)

    # Mode 1: Keyword search with ~400 chars context around each match.
    if needle:
        hay_lower = html.lower()
        needle_lower = needle.lower()
        search_start = 0
        if offset is not None:
            search_start = max(0, min(int(offset), total_chars))

        matches: list[dict[str, Any]] = []
        total_matches = 0
        pos = hay_lower.find(needle_lower, search_start)
        step = max(1, len(needle_lower))
        while pos != -1:
            total_matches += 1
            if len(matches) < SEARCH_MAX_MATCHES:
                ctx_start = max(0, pos - SEARCH_CONTEXT_CHARS)
                ctx_end = min(total_chars, pos + len(needle) + SEARCH_CONTEXT_CHARS)
                matches.append(
                    {
                        "offset": pos,
                        "line": _offset_to_line(line_offsets, pos),
                        "matched_text": html[pos : pos + len(needle)],
                        "context_start": ctx_start,
                        "context_end": ctx_end,
                        "context": html[ctx_start:ctx_end],
                    }
                )
            pos = hay_lower.find(needle_lower, pos + step)

        truncated = total_matches > len(matches)
        if total_matches == 0:
            msg = (
                f"未在 app.html（共 {total_chars} 字符、{total_lines} 行）中找到关键词「{needle}」。"
                "请更换更短/更通用的关键词重试，或不带参数调用 read_space_app 查看结构索引。"
            )
        elif truncated:
            msg = (
                f"共找到 {total_matches} 处命中，已截断仅展示前 {len(matches)} 处（每处含前后约 {SEARCH_CONTEXT_CHARS} 字符上下文）。"
                "可缩小关键词范围，或直接根据 offset 调用 read_space_app(offset=..., limit=...) 精确读取目标区间。"
            )
        else:
            msg = (
                f"共找到 {total_matches} 处命中（每处含前后约 {SEARCH_CONTEXT_CHARS} 字符上下文）。"
                "如需更多上下文可用 offset/limit 分段读取，调用 patch_space_app 时请使用读到的精确原文作为 target。"
            )
        return {
            "space_id": space_id,
            "has_app": True,
            "mode": "search",
            "search": needle,
            "total_chars": total_chars,
            "total_lines": total_lines,
            "total_matches": total_matches,
            "returned_matches": len(matches),
            "truncated": truncated,
            "matches": matches,
            "message": msg,
        }

    # Mode 2: Explicit offset/limit range slice.
    if offset is not None or limit is not None:
        start = max(0, min(int(offset or 0), total_chars))
        raw_limit = DEFAULT_READ_APP_LIMIT if limit is None else int(limit)
        eff_limit = max(MIN_READ_APP_LIMIT, min(raw_limit, MAX_READ_APP_LIMIT))
        end = min(total_chars, start + eff_limit)
        chunk = html[start:end]
        has_more = end < total_chars
        start_line = _offset_to_line(line_offsets, start) if total_chars else 0
        end_line = _offset_to_line(line_offsets, max(start, end - 1)) if chunk else start_line
        return {
            "space_id": space_id,
            "has_app": True,
            "mode": "slice",
            "html": chunk,
            "offset": start,
            "end_offset": end,
            "limit": eff_limit,
            "returned_chars": len(chunk),
            "total_chars": total_chars,
            "total_lines": total_lines,
            "start_line": start_line,
            "end_line": end_line,
            "has_more": has_more,
            "next_offset": end if has_more else None,
            "message": (
                f"已返回字符区间 [{start}, {end})（共 {len(chunk)} / {total_chars} 字符，第 {start_line}-{end_line} 行）"
                + (f"，后续还有 {total_chars - end} 字符，可传 offset={end} 继续分段读。" if has_more else "，已到达文件末尾。")
            ),
        }

    # Mode 3: No search/offset/limit -> index-only for large files, full HTML for small files.
    if total_chars > LARGE_APP_INDEX_THRESHOLD:
        anchors, total_anchors, anchors_truncated = _extract_space_app_anchors(
            html,
            line_offsets=line_offsets,
            max_anchors=MAX_INDEX_ANCHORS,
        )
        return {
            "space_id": space_id,
            "has_app": True,
            "mode": "index",
            "index_only": True,
            "total_chars": total_chars,
            "total_lines": total_lines,
            "anchors": anchors,
            "total_anchors": total_anchors,
            "anchors_truncated": anchors_truncated,
            "hint": (
                f"当前 app.html 体积较大（共 {total_chars} 字符、{total_lines} 行，超过 {LARGE_APP_INDEX_THRESHOLD} 字符阈值），"
                "为防止上下文截断默认仅返回结构索引，未返回整份源码。请勿重复无参调用 read_space_app！"
                "请先用 read_space_app(search=\"关键词\") 定位函数/变量/DOM 位置，再用 read_space_app(offset=..., limit=...) 分段读取，"
                "最后用 patch_space_app 以读到的精确片段作为 target 完成局部修改。"
            ),
            "message": (
                f"文件较大（{total_chars} 字符 / {total_lines} 行），已返回结构索引（展示 {len(anchors)}/{total_anchors} 个锚点）。"
                "请改用 search 或 offset/limit 分段读取。"
            ),
        }

    return {
        "space_id": space_id,
        "has_app": True,
        "mode": "full",
        "html": html,
        "total_chars": total_chars,
        "total_lines": total_lines,
    }


def _apply_edit_with_spans(
    text: str,
    target: str,
    replacement: str,
    spans: list[tuple[int, int]],
) -> tuple[str, int, list[tuple[int, int]]]:
    """Replace all occurrences of target with replacement while maintaining exact changed spans."""
    t_len = len(target)
    r_len = len(replacement)
    delta = r_len - t_len
    parts: list[str] = []
    new_spans: list[tuple[int, int]] = list(spans)
    pos = 0
    count = 0
    shift_acc = 0

    while True:
        idx = text.find(target, pos)
        if idx == -1:
            parts.append(text[pos:])
            break
        parts.append(text[pos:idx])
        parts.append(replacement)
        adj_idx = idx + shift_acc
        adj_end = adj_idx + t_len
        updated_spans: list[tuple[int, int]] = []
        for s_start, s_end in new_spans:
            if s_end <= adj_idx:
                updated_spans.append((s_start, s_end))
            elif s_start >= adj_end:
                updated_spans.append((s_start + delta, s_end + delta))
            else:
                # Overlaps replaced range: merge conservatively
                ns = min(s_start, adj_idx)
                ne = max(s_end + delta, adj_idx + r_len)
                updated_spans.append((ns, ne))
        updated_spans.append((adj_idx, adj_idx + r_len))
        new_spans = updated_spans
        shift_acc += delta
        pos = idx + t_len
        count += 1

    return "".join(parts), count, new_spans


def _compute_added_spans_for_save(previous_html: str, new_html: str) -> list[tuple[int, int]] | None:
    """Return changed character spans when overwriting an existing app.html, or None for brand-new files."""
    if not previous_html or not previous_html.strip():
        return None
    if previous_html == new_html:
        return []
    if len(new_html) > 400_000:
        return None
    prev_lines = previous_html.splitlines(keepends=True)
    new_lines = new_html.splitlines(keepends=True)
    offsets: list[int] = [0]
    acc = 0
    for ln in new_lines:
        acc += len(ln)
        offsets.append(acc)
    spans: list[tuple[int, int]] = []
    matcher = difflib.SequenceMatcher(None, prev_lines, new_lines, autojunk=False)
    for tag, _i1, _i2, j1, j2 in matcher.get_opcodes():
        if tag in {"replace", "insert"} and j2 > j1:
            spans.append((offsets[j1], offsets[j2]))
    return spans


def _run_post_write_check_safe(
    html: str,
    *,
    changed_spans: list[tuple[int, int]] | None = None,
    pre_verification: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Run post-write lightweight static check; never raises or blocks an already-succeeded write."""
    try:
        return post_write_static_check_space_app_html(
            html,
            changed_spans=changed_spans,
            pre_verification=pre_verification,
        )
    except Exception as exc:
        logger.warning("Post-write static check degraded to warning: %s", exc)
        return {
            "ok": True,
            "engine": "error_fallback",
            "scripts_checked": 0,
            "syntax_ok": True,
            "syntax_issues": [],
            "undefined_functions": [],
            "undefined_function_details": [],
            "issues": [],
            "warnings": [f"落盘后静态检查执行异常，已降级为警告（写入已生效）：{exc}"],
        }


def _attach_post_write_check(
    result: dict[str, Any],
    post_write_check: dict[str, Any],
) -> dict[str, Any]:
    """Attach post_write_check diagnostics to a write tool response and surface fix instructions."""
    result["post_write_check"] = post_write_check
    if not post_write_check.get("ok", True):
        action_msg = str(post_write_check.get("action_required") or "").strip()
        if action_msg:
            result["post_write_warning"] = action_msg
            result["action_required"] = action_msg
            existing_msg = str(result.get("message") or "").strip()
            result["message"] = f"{existing_msg} {action_msg}".strip() if existing_msg else action_msg
    return result


def save_space_app(
    space_id: str,
    html: str,
    *,
    verify: bool = False,
    user_id: str | None = None,
) -> dict[str, Any]:
    """Persist custom micro-app HTML to the current user's spaces/<slug>/app.html.

    When verify=True (used by LLM tool calls), refuses to overwrite the existing file
    if sandboxed pre-save verification reports errors.
    """
    uid = _resolve_uid(user_id)
    space = _load_space_row(space_id, user_id=uid)
    content = html if isinstance(html, str) else str(html)
    if len(content.encode("utf-8")) > _MAX_APP_HTML_BYTES:
        raise ValueError("微应用 HTML 体积超过 1MB 上限")

    app_path = get_space_app_path(space["slug"], user_id=uid)
    previous_html = app_path.read_text(encoding="utf-8") if app_path.exists() else ""
    verification = verify_space_app_html(content)
    if verify and not verification["ok"]:
        return {
            "ok": False,
            "space_id": space_id,
            "has_app": app_path.exists(),
            "verification_failed": True,
            "verification": verification,
            "errors": verification["errors"],
            "warnings": verification["warnings"],
            "hint": "落盘前沙箱试运行未通过，原 app.html 未被覆盖。请根据 errors 精准修复（大文件优先使用 patch_space_app 局部替换，避免整页重写引入新 Bug）。",
        }

    app_path.parent.mkdir(parents=True, exist_ok=True)
    app_path.write_text(content, encoding="utf-8")

    now = config.now_cst_iso()
    with get_conn() as conn:
        conn.execute(
            "UPDATE spaces SET updated_at = ? WHERE id = ? AND user_id = ?",
            (now, space_id, uid),
        )

    changed_spans = _compute_added_spans_for_save(previous_html, content)
    post_write_check = _run_post_write_check_safe(
        content,
        changed_spans=changed_spans,
        pre_verification=verification if verify else None,
    )

    result: dict[str, Any] = {
        "ok": True,
        "space_id": space_id,
        "has_app": bool(content.strip()),
    }
    if verify:
        result["verification"] = verification
    return _attach_post_write_check(result, post_write_check)


def patch_space_app(
    space_id: str,
    edits: list[dict[str, str]],
    *,
    verify: bool = True,
    user_id: str | None = None,
) -> dict[str, Any]:
    """Apply exact targeted search/replace patches to an existing Space app.html atomically."""
    uid = _resolve_uid(user_id)
    space = _load_space_row(space_id, user_id=uid)
    app_path = get_space_app_path(space["slug"], user_id=uid)
    if not app_path.exists():
        raise FileNotFoundError("当前空间尚无 app.html，请先调用 save_space_app 创建基础页面")
    if not isinstance(edits, list) or len(edits) == 0:
        raise ValueError("edits 必须为非空数组，每项包含 target 与 replacement")

    original = app_path.read_text(encoding="utf-8")
    updated = original
    applied = 0
    changed_spans: list[tuple[int, int]] = []
    for idx, item in enumerate(edits, start=1):
        if not isinstance(item, dict):
            raise ValueError(f"第 {idx} 条 edit 必须是对象（包含 target 与 replacement）")
        target = str(item.get("target") or "")
        replacement = str(item.get("replacement") if item.get("replacement") is not None else "")
        if not target:
            raise ValueError(f"第 {idx} 条 edit 的 target 不能为空")
        updated, count, changed_spans = _apply_edit_with_spans(updated, target, replacement, changed_spans)
        if count == 0:
            snippet = target.replace("\n", "\\n")[:120]
            raise ValueError(f"第 {idx} 条 edit 未在 app.html 中找到精确匹配的 target：{snippet}")
        applied += count

    if len(updated.encode("utf-8")) > _MAX_APP_HTML_BYTES:
        raise ValueError("修补后的 app.html 体积超过 1MB 上限")

    verification = verify_space_app_html(updated)
    if verify and not verification["ok"]:
        return {
            "ok": False,
            "space_id": space_id,
            "has_app": True,
            "verification_failed": True,
            "verification": verification,
            "errors": verification["errors"],
            "warnings": verification["warnings"],
            "hint": "局部 patch 后的沙箱试运行未通过，原 app.html 未被修改。请检查 errors 并继续用 patch_space_app 修复。",
        }

    app_path.write_text(updated, encoding="utf-8")
    now = config.now_cst_iso()
    with get_conn() as conn:
        conn.execute(
            "UPDATE spaces SET updated_at = ? WHERE id = ? AND user_id = ?",
            (now, space_id, uid),
        )

    post_write_check = _run_post_write_check_safe(
        updated,
        changed_spans=changed_spans,
        pre_verification=verification if verify else None,
    )

    result: dict[str, Any] = {
        "ok": True,
        "space_id": space_id,
        "has_app": bool(updated.strip()),
        "applied_edits": len(edits),
        "replacements": applied,
        "verification": verification,
    }
    return _attach_post_write_check(result, post_write_check)


def _resolve_injectable_artifact(
    *,
    uid: str,
    space_id: str,
    artifact_id: str | None = None,
    artifact_title: str | None = None,
) -> dict[str, Any]:
    """Resolve an artifact owned by uid via exact artifact_id (preferred) or unambiguous title match."""
    clean_id = str(artifact_id or "").strip()
    clean_title = str(artifact_title or "").strip()
    if not clean_id and not clean_title:
        raise ValueError("必须提供 artifact_id（优先）或 artifact_title")

    with get_conn() as conn:
        if clean_id:
            row = conn.execute(
                "SELECT * FROM artifacts WHERE id = ? AND user_id = ?",
                (clean_id, uid),
            ).fetchone()
            if not row:
                raise FileNotFoundError(f"文档不存在或无权访问：{clean_id}")
            return dict(row)

        rows = conn.execute(
            "SELECT * FROM artifacts WHERE user_id = ? ORDER BY updated_at DESC",
            (uid,),
        ).fetchall()

    all_recs = [dict(r) for r in rows]
    target_lower = clean_title.lower()

    def _scope_label(rec: dict[str, Any]) -> str:
        sid = rec.get("space_id")
        if sid == space_id:
            return "当前空间"
        if not sid:
            return "主云盘"
        return f"空间 {sid}"

    def _format_candidates(candidates: list[dict[str, Any]]) -> str:
        items = [
            f"`{c['id']}`《{c['title']}》（{_scope_label(c)}，{int(c.get('size_bytes') or 0)} 字节）"
            for c in candidates[:10]
        ]
        suffix = f" 等共 {len(candidates)} 份" if len(candidates) > 10 else ""
        return "；".join(items) + suffix

    tiers = [
        [r for r in all_recs if r.get("space_id") == space_id and str(r.get("title") or "").strip().lower() == target_lower],
        [r for r in all_recs if str(r.get("title") or "").strip().lower() == target_lower],
        [r for r in all_recs if r.get("space_id") == space_id and target_lower in str(r.get("title") or "").strip().lower()],
        [r for r in all_recs if target_lower in str(r.get("title") or "").strip().lower()],
    ]
    for matches in tiers:
        if len(matches) == 1:
            return matches[0]
        if len(matches) > 1:
            raise ValueError(
                f"标题「{clean_title}」匹配到多个候选文档，存在歧义，请改用精确的 artifact_id 指定："
                + _format_candidates(matches)
            )

    available_hint = (
        f" 当前可用文档：{_format_candidates(all_recs[:6])}"
        if all_recs
        else " 当前用户云盘暂无文档。"
    )
    raise FileNotFoundError(f"未找到标题匹配「{clean_title}」的文档。{available_hint}")


def _format_artifact_for_injection(raw_text: str, fmt: str) -> str:
    if fmt == "raw":
        return raw_text
    if fmt == "json_string":
        return json.dumps(raw_text, ensure_ascii=False).replace("</", "<\\/")
    if fmt == "json_raw":
        try:
            parsed = json.loads(raw_text)
        except json.JSONDecodeError as exc:
            raise ValueError(
                f"format='json_raw' 要求文档内容是合法 JSON，解析失败：{exc}。"
                "若文档为 Markdown/纯文本，请改用 format='json_string' 或 'raw'。"
            ) from exc
        return json.dumps(parsed, ensure_ascii=False, separators=(",", ":")).replace("</", "<\\/")
    if fmt == "html_escaped":
        return html_mod.escape(raw_text, quote=False)
    raise ValueError(
        f"不支持的 format: {fmt!r}，可选值：{', '.join(sorted(INJECT_ARTIFACT_FORMATS))}"
    )


def inject_artifact_into_space_app(
    space_id: str,
    *,
    artifact_id: str | None = None,
    artifact_title: str | None = None,
    target: str | None = None,
    anchor: str | None = None,
    position: str | None = None,
    fmt: str = "raw",
    verify: bool = True,
    user_id: str | None = None,
) -> dict[str, Any]:
    """Read an artifact server-side and inject its full content directly into a Space's app.html."""
    uid = _resolve_uid(user_id)
    space = _load_space_row(space_id, user_id=uid)
    app_path = get_space_app_path(space["slug"], user_id=uid)
    if not app_path.exists():
        raise FileNotFoundError("当前空间尚无 app.html，请先调用 save_space_app 创建基础页面")

    fmt_clean = str(fmt or "raw").strip().lower()
    if fmt_clean not in INJECT_ARTIFACT_FORMATS:
        raise ValueError(
            f"不支持的 format: {fmt!r}，可选值：{', '.join(sorted(INJECT_ARTIFACT_FORMATS))}"
        )

    target_str = str(target) if target is not None else ""
    anchor_str = str(anchor) if anchor is not None else ""
    pos_str = str(position).strip().lower() if position is not None else ""

    if target_str and anchor_str:
        raise ValueError("target 与 anchor+position 只能二选一，请不要同时传入")
    if not target_str and not anchor_str:
        raise ValueError("必须提供 target（要替换的精确占位字符串）或 anchor + position（before/after）")
    if target_str and pos_str:
        raise ValueError("使用 target 精确替换时请勿同时传 position；若需在锚点前后插入请改用 anchor + position")
    if anchor_str and pos_str not in {"before", "after"}:
        raise ValueError("使用 anchor 注入时，position 必须为 'before' 或 'after'")

    rec = _resolve_injectable_artifact(
        uid=uid,
        space_id=space_id,
        artifact_id=artifact_id,
        artifact_title=artifact_title,
    )
    abs_path = resolve_safe_path(rec["rel_path"], user_id=uid)
    if not abs_path.exists():
        raise FileNotFoundError(f"文档底层文件缺失：{rec['rel_path']}")
    if not _is_text_artifact(abs_path.name, rec["mime_type"]):
        raise ValueError(
            f"文档「{rec['title']}」（{rec['id']}）为非纯文本格式（{rec['mime_type']}），无法直接注入 app.html；"
            "请先用 run_cloud_sandbox 解析并写入 ./out/<文件名>（如 .json/.md/.txt）后再调用本工具注入。"
        )
    raw_bytes = abs_path.read_bytes()
    if len(raw_bytes) > _MAX_APP_HTML_BYTES:
        raise ValueError(
            f"文档「{rec['title']}」体积过大（{len(raw_bytes)} 字节），已超过微应用 1MB（{_MAX_APP_HTML_BYTES} 字节）上限。"
        )
    raw_text = raw_bytes.decode("utf-8", errors="replace")
    formatted = _format_artifact_for_injection(raw_text, fmt_clean)

    original = app_path.read_text(encoding="utf-8")
    needle = target_str if target_str else anchor_str
    needle_label = "target 占位符" if target_str else "anchor 锚点"
    count = original.count(needle)
    snippet = needle.replace("\n", "\\n")[:100]
    if count == 0:
        raise ValueError(
            f"{needle_label}在 app.html 中命中 0 次（未找到：「{snippet}」）。"
            "请先调用 read_space_app(search=\"关键词\") 确认 app.html 中的精确原文后重试。"
        )
    if count > 1:
        raise ValueError(
            f"{needle_label}在 app.html 中命中 {count} 次（要求恰好命中 1 次：「{snippet}」）。"
            "请先调用 read_space_app(search=\"关键词\") 查看各处上下文，包含更多前后文或改用唯一占位符后重试。"
        )

    if target_str:
        insert_start = original.find(target_str)
        updated = original[:insert_start] + formatted + original[insert_start + len(target_str) :]
        mode = "replace_target"
    elif pos_str == "before":
        insert_start = original.find(anchor_str)
        updated = original[:insert_start] + formatted + original[insert_start:]
        mode = "insert_before"
    else:
        idx = original.find(anchor_str)
        insert_start = idx + len(anchor_str)
        updated = original[:insert_start] + formatted + original[insert_start:]
        mode = "insert_after"
    injected_spans = [(insert_start, insert_start + len(formatted))]

    before_bytes = len(original.encode("utf-8"))
    after_bytes = len(updated.encode("utf-8"))
    if after_bytes > _MAX_APP_HTML_BYTES:
        raise ValueError(
            f"注入后的 app.html 体积（{after_bytes} 字节）超过 1MB（{_MAX_APP_HTML_BYTES} 字节）上限，原文件未修改。"
        )

    verification = verify_space_app_html(updated)
    if verify and not verification["ok"]:
        return {
            "ok": False,
            "space_id": space_id,
            "has_app": True,
            "artifact_id": rec["id"],
            "artifact_title": rec["title"],
            "format": fmt_clean,
            "verification_failed": True,
            "verification": verification,
            "errors": verification["errors"],
            "warnings": verification["warnings"],
            "hint": (
                "服务端注入后的沙箱试运行未通过，原 app.html 未被修改。"
                "若将 Markdown/纯文本注入 JS 变量，请改用 format='json_string'；"
                "若注入 JSON 数组/对象，请改用 format='json_raw'。"
            ),
        }

    app_path.write_text(updated, encoding="utf-8")
    now = config.now_cst_iso()
    with get_conn() as conn:
        conn.execute(
            "UPDATE spaces SET updated_at = ? WHERE id = ? AND user_id = ?",
            (now, space_id, uid),
        )

    post_write_check = _run_post_write_check_safe(
        updated,
        changed_spans=injected_spans,
        pre_verification=verification if verify else None,
    )

    placeholder_removed = (target_str not in updated) if target_str else None
    anchor_preserved = (anchor_str in updated) if anchor_str else None
    verify_note = (
        "原占位符已验证消失"
        if placeholder_removed is True
        else (f"锚点已保留（{mode}）" if anchor_preserved else "已完成写入")
    )
    result: dict[str, Any] = {
        "ok": True,
        "space_id": space_id,
        "has_app": bool(updated.strip()),
        "artifact_id": rec["id"],
        "artifact_title": rec["title"],
        "format": fmt_clean,
        "mode": mode,
        "before_chars": len(original),
        "after_chars": len(updated),
        "before_bytes": before_bytes,
        "after_bytes": after_bytes,
        "artifact_chars": len(raw_text),
        "injected_chars": len(formatted),
        "placeholder_removed": placeholder_removed,
        "anchor_preserved": anchor_preserved,
        "verification": verification,
        "message": (
            f"已将文档「{rec['title']}」（{rec['id']}，{len(raw_text)} 字符）按 {fmt_clean} 格式服务端注入 app.html："
            f"{len(original)} -> {len(updated)} 字符（{verify_note}）。"
        ),
    }
    return _attach_post_write_check(result, post_write_check)


def _normalize_board(space: dict[str, Any]) -> dict[str, Any]:
    board = space.get("board")
    if isinstance(board, dict):
        return board
    raw = space.get("board_json")
    if isinstance(raw, str) and raw.strip():
        try:
            parsed = json.loads(raw)
            if isinstance(parsed, dict):
                return parsed
        except json.JSONDecodeError:
            pass
    return {}


def build_default_space_app_html(
    space: dict[str, Any],
    artifacts: list[dict[str, Any]] | None = None,
    reminders: list[dict[str, Any]] | None = None,
) -> str:
    """Generate an Anthropic-editorial interactive Space micro-app HTML page."""
    board = _normalize_board(space)
    fallback_payload = {
        "space": {
            "id": space.get("id", ""),
            "slug": space.get("slug", ""),
            "name": space.get("name", "专题空间"),
            "icon": space.get("icon", "Sparkles"),
            "description": space.get("description", ""),
            "board": {
                "checklist": board.get("checklist") or [],
                "key_facts": board.get("key_facts") or [],
                "app_state": board.get("app_state") or {},
            },
        },
        "artifacts": [
            {
                "id": a.get("id", ""),
                "title": a.get("title", "未命名文档"),
                "summary": a.get("summary", ""),
                "mime_type": a.get("mime_type", "text/markdown"),
                "updated_at": a.get("updated_at", ""),
            }
            for a in (artifacts or [])
        ],
        "reminders": [
            {
                "id": r.get("id", ""),
                "title": r.get("title", "提醒"),
                "detail": r.get("detail", ""),
                "trigger_at": r.get("trigger_at", ""),
                "status": r.get("status", "pending"),
            }
            for r in (reminders or [])
        ],
    }
    safe_json = json.dumps(fallback_payload, ensure_ascii=False).replace("</", "<\\/")
    page_title = str(space.get("name") or "BangBoom Space").replace("<", "&lt;").replace(">", "&gt;")

    return f"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>{page_title} · Space Micro-App</title>
  <link rel="preconnect" href="https://fonts.googleapis.com" />
  <link rel="preconnect" href="https://fonts.gstatic.com" crossorigin />
  <link href="https://fonts.googleapis.com/css2?family=Inter:wght@400;600;700&family=JetBrains+Mono:wght@400;500&family=Source+Serif+4:ital,wght@0,400;0,500;1,400&display=swap" rel="stylesheet" />
  <style>
    :root {{
      --canvas: #faf9f5;
      --oat: #f5f4ed;
      --oat-strong: #e8e6dc;
      --ink: #141413;
      --charcoal: #30302e;
      --muted: #5e5d59;
      --subtle: #87867f;
      --hairline: #dedcd1;
      --hairline-strong: #c2c0b6;
      --sans: "Inter", -apple-system, BlinkMacSystemFont, "PingFang SC", "Microsoft YaHei", sans-serif;
      --serif: "Source Serif 4", "Noto Serif SC", Georgia, serif;
      --mono: "JetBrains Mono", ui-monospace, SFMono-Regular, monospace;
    }}
    * {{ box-sizing: border-box; }}
    html, body {{
      margin: 0;
      padding: 0;
      background: var(--canvas);
      color: var(--ink);
      font-family: var(--sans);
      font-size: 15px;
      line-height: 1.55;
      -webkit-font-smoothing: antialiased;
    }}
    .shell {{
      max-width: 1080px;
      margin: 0 auto;
      padding: 28px 24px 48px;
    }}
    .index-bar {{
      display: flex;
      flex-wrap: wrap;
      align-items: center;
      justify-content: space-between;
      gap: 12px;
      padding-bottom: 14px;
      border-bottom: 1px solid var(--hairline);
      font-family: var(--mono);
      font-size: 11px;
      letter-spacing: 0.08em;
      text-transform: uppercase;
      color: var(--subtle);
    }}
    .index-counts {{
      display: flex;
      flex-wrap: wrap;
      gap: 14px;
      color: var(--ink);
    }}
    .index-counts span b {{ font-weight: 500; }}
    .hero {{
      padding: 28px 0 24px;
      border-bottom: 1px solid var(--hairline);
    }}
    .hero-statement {{
      margin: 0;
      font-size: clamp(24px, 3.4vw, 34px);
      line-height: 1.28;
      letter-spacing: -0.015em;
    }}
    .hero-lead {{
      font-family: var(--sans);
      font-weight: 700;
      color: var(--ink);
    }}
    .hero-desc {{
      font-family: var(--serif);
      font-weight: 400;
      color: var(--charcoal);
    }}
    .prompt-strip {{
      margin-top: 20px;
      display: flex;
      flex-direction: column;
      gap: 10px;
    }}
    .prompt-form {{
      display: flex;
      gap: 8px;
      align-items: center;
    }}
    .prompt-input {{
      flex: 1;
      height: 36px;
      padding: 0 14px;
      background: var(--oat);
      border: 1px solid var(--hairline);
      border-radius: 8px;
      color: var(--ink);
      font-family: var(--sans);
      font-size: 14px;
      outline: none;
    }}
    .prompt-input:focus {{ border-color: var(--hairline-strong); }}
    .btn-primary {{
      height: 36px;
      padding: 0 18px;
      background: var(--ink);
      color: var(--canvas);
      border: 1px solid var(--ink);
      border-radius: 10px;
      font-family: var(--sans);
      font-size: 13px;
      font-weight: 600;
      cursor: pointer;
      white-space: nowrap;
    }}
    .btn-primary:hover {{ background: var(--charcoal); }}
    .pill-row {{
      display: flex;
      flex-wrap: wrap;
      gap: 8px;
    }}
    .nav-pill {{
      height: 28px;
      padding: 0 13px;
      background: var(--oat);
      color: var(--charcoal);
      border: 1px solid var(--oat-strong);
      border-radius: 9999px;
      font-family: var(--sans);
      font-size: 13px;
      cursor: pointer;
      display: inline-flex;
      align-items: center;
      gap: 6px;
    }}
    .nav-pill:hover {{ background: var(--oat-strong); }}
    .grid {{
      display: grid;
      grid-template-columns: 1.15fr 0.85fr;
      gap: 28px;
      margin-top: 28px;
    }}
    @media (max-width: 820px) {{
      .grid {{ grid-template-columns: 1fr; }}
      .shell {{ padding: 20px 16px 36px; }}
    }}
    .section {{
      background: var(--oat);
      border: 1px solid var(--hairline);
      border-radius: 12px;
      padding: 20px 22px;
      margin-bottom: 20px;
    }}
    .section-flat {{
      padding: 4px 0 20px;
    }}
    .section-head {{
      display: flex;
      align-items: baseline;
      justify-content: space-between;
      gap: 10px;
      padding-bottom: 10px;
      border-bottom: 1px solid var(--hairline);
      margin-bottom: 12px;
    }}
    .section-title {{
      margin: 0;
      font-size: 16px;
      font-weight: 700;
      color: var(--ink);
    }}
    .mono-tag {{
      font-family: var(--mono);
      font-size: 11px;
      text-transform: uppercase;
      letter-spacing: 0.06em;
      color: var(--subtle);
    }}
    .rule-list {{
      list-style: none;
      margin: 0;
      padding: 0;
    }}
    .rule-item {{
      border-bottom: 1px solid var(--hairline);
      padding: 10px 2px;
    }}
    .rule-item:last-child {{ border-bottom: none; }}
    .check-row {{
      display: flex;
      align-items: flex-start;
      gap: 10px;
      cursor: pointer;
    }}
    .check-box {{
      width: 16px;
      height: 16px;
      margin-top: 3px;
      border-radius: 4px;
      border: 1px solid var(--hairline-strong);
      background: var(--canvas);
      display: inline-flex;
      align-items: center;
      justify-content: center;
      flex-shrink: 0;
      font-size: 11px;
      color: var(--canvas);
    }}
    .check-box.done {{
      background: var(--ink);
      border-color: var(--ink);
    }}
    .check-text {{
      font-size: 14px;
      color: var(--ink);
    }}
    .check-text.done {{
      color: var(--subtle);
      text-decoration: line-through;
    }}
    .add-row {{
      display: flex;
      gap: 8px;
      margin-top: 12px;
      padding-top: 12px;
      border-top: 1px solid var(--hairline);
    }}
    .small-input {{
      flex: 1;
      height: 30px;
      padding: 0 10px;
      border-radius: 8px;
      border: 1px solid var(--hairline);
      background: var(--canvas);
      color: var(--ink);
      font-size: 13px;
      outline: none;
    }}
    .btn-small {{
      height: 30px;
      padding: 0 12px;
      border-radius: 8px;
      border: 1px solid var(--hairline);
      background: var(--oat-strong);
      color: var(--charcoal);
      font-size: 13px;
      cursor: pointer;
    }}
    .btn-small:hover {{ background: var(--hairline); }}
    .fact-text {{
      font-family: var(--serif);
      font-size: 15px;
      color: var(--charcoal);
      margin: 0;
    }}
    .artifact-btn {{
      width: 100%;
      text-align: left;
      background: transparent;
      border: none;
      padding: 0;
      cursor: pointer;
      color: inherit;
      font-family: inherit;
    }}
    .artifact-btn:hover .artifact-title {{ text-decoration: underline; }}
    .artifact-title {{
      font-size: 14px;
      font-weight: 600;
      color: var(--ink);
      display: flex;
      justify-content: space-between;
      gap: 8px;
    }}
    .artifact-summary {{
      margin-top: 3px;
      font-size: 13px;
      color: var(--muted);
    }}
    .reminder-meta {{
      font-family: var(--mono);
      font-size: 11px;
      color: var(--subtle);
      margin-top: 3px;
    }}
    .scratchpad {{
      width: 100%;
      min-height: 92px;
      padding: 10px 12px;
      background: var(--canvas);
      border: 1px solid var(--hairline);
      border-radius: 8px;
      color: var(--ink);
      font-family: var(--serif);
      font-size: 14px;
      line-height: 1.55;
      resize: vertical;
      outline: none;
    }}
    .scratchpad:focus {{ border-color: var(--hairline-strong); }}
    .status-note {{
      font-family: var(--mono);
      font-size: 11px;
      color: var(--subtle);
      margin-top: 6px;
    }}
    .empty {{
      color: var(--subtle);
      font-size: 13px;
      padding: 8px 0;
      margin: 0;
    }}
  </style>
</head>
<body>
  <main class="shell">
    <header class="index-bar">
      <span>MINI-MUSE · SPACE WORKBENCH</span>
      <div class="index-counts" id="index-counts"></div>
    </header>

    <section class="hero">
      <h1 class="hero-statement">
        <span class="hero-lead" id="space-name"></span>
        <span class="hero-desc" id="space-desc"></span>
      </h1>
      <div class="prompt-strip">
        <form class="prompt-form" id="prompt-form">
          <input class="prompt-input" id="prompt-input" type="text" placeholder="向本空间 AI 助手下达指令，或要求重写本空间微应用..." />
          <button class="btn-primary" type="submit">发送指令</button>
        </form>
        <div class="pill-row">
          <button class="nav-pill" type="button" data-prompt="请基于当前空间记忆、文档和清单，帮我梳理下一步最优先的 3 项行动。">梳理下一步 →</button>
          <button class="nav-pill" type="button" data-prompt="请汇总本空间已有文档与进展，生成一份阶段性研究简报。">生成阶段简报 →</button>
          <button class="nav-pill" type="button" data-prompt="请为当前空间定制升级一个更贴合本主题的交互式 HTML 微应用（app.html），保留 window.MuseSpace 联动能力。">定制专属微应用 →</button>
        </div>
      </div>
    </section>

    <div class="grid">
      <div>
        <section class="section">
          <div class="section-head">
            <h2 class="section-title">行动清单</h2>
            <span class="mono-tag" id="checklist-ratio">0 / 0</span>
          </div>
          <ul class="rule-list" id="checklist-list"></ul>
          <form class="add-row" id="add-checklist-form">
            <input class="small-input" id="new-checklist-input" type="text" placeholder="新增一条空间待办..." />
            <button class="btn-small" type="submit">添加</button>
          </form>
        </section>

        <section class="section">
          <div class="section-head">
            <h2 class="section-title">空间随手记</h2>
            <span class="mono-tag">APP STATE</span>
          </div>
          <textarea class="scratchpad" id="scratchpad" placeholder="记录临时想法、参数或草稿（自动保存至空间状态）..."></textarea>
          <div class="status-note" id="scratchpad-status">READY</div>
        </section>
      </div>

      <div>
        <section class="section-flat">
          <div class="section-head">
            <h2 class="section-title">关键结论</h2>
            <span class="mono-tag" id="facts-count">0 FACTS</span>
          </div>
          <ul class="rule-list" id="facts-list"></ul>
        </section>

        <section class="section-flat">
          <div class="section-head">
            <h2 class="section-title">空间文档</h2>
            <span class="mono-tag" id="artifacts-count">0 FILES</span>
          </div>
          <ul class="rule-list" id="artifacts-list"></ul>
        </section>

        <section class="section-flat">
          <div class="section-head">
            <h2 class="section-title">定时提醒</h2>
            <span class="mono-tag" id="reminders-count">0 ITEMS</span>
          </div>
          <ul class="rule-list" id="reminders-list"></ul>
        </section>
      </div>
    </div>
  </main>

  <script>
    (function () {{
      const FALLBACK_DATA = {safe_json};

      function getNormalizedData(incoming) {{
        const raw = incoming || window.__MUSE_SPACE_DATA__ || FALLBACK_DATA;
        const space = raw.space || raw || {{}};
        const board = space.board || raw.board || {{}};
        const checklist = Array.isArray(raw.checklist)
          ? raw.checklist
          : (Array.isArray(board.checklist) ? board.checklist : []);
        const keyFacts = Array.isArray(raw.key_facts)
          ? raw.key_facts
          : (Array.isArray(board.key_facts) ? board.key_facts : []);
        const appState = raw.app_state || board.app_state || {{}};
        const artifacts = Array.isArray(raw.artifacts)
          ? raw.artifacts
          : (Array.isArray(space.artifacts) ? space.artifacts : []);
        const reminders = Array.isArray(raw.reminders)
          ? raw.reminders
          : (Array.isArray(space.reminders) ? space.reminders : []);
        return {{ space, checklist, keyFacts, appState, artifacts, reminders }};
      }}

      let state = getNormalizedData();

      function esc(str) {{
        return String(str == null ? "" : str)
          .replace(/&/g, "&amp;")
          .replace(/</g, "&lt;")
          .replace(/>/g, "&gt;")
          .replace(/"/g, "&quot;");
      }}

      function bridge() {{
        return window.MuseSpace || null;
      }}

      function render() {{
        const name = state.space.name || "专题空间";
        const desc = state.space.description || "围绕该主题沉淀文档、清单、记忆与专属交互工具。";
        document.getElementById("space-name").textContent = name + " ";
        document.getElementById("space-desc").textContent = "— " + desc;

        const doneCount = state.checklist.filter((c) => !!c.done).length;
        const totalChecklist = state.checklist.length;
        const pendingRems = state.reminders.filter((r) => r.status === "pending").length;

        document.getElementById("index-counts").innerHTML =
          "<span><b>" + totalChecklist + "</b> TASKS</span>" +
          "<span><b>" + state.artifacts.length + "</b> ARTIFACTS</span>" +
          "<span><b>" + pendingRems + "</b> REMINDERS</span>";

        document.getElementById("checklist-ratio").textContent = doneCount + " / " + totalChecklist;
        const clEl = document.getElementById("checklist-list");
        if (totalChecklist === 0) {{
          clEl.innerHTML = '<li class="empty">暂无待办项，可在下方新增或让 AI 生成。</li>';
        }} else {{
          clEl.innerHTML = state.checklist.map((item) => {{
            const done = !!item.done;
            return '<li class="rule-item">' +
              '<div class="check-row" data-check-id="' + esc(item.id) + '">' +
              '<span class="check-box ' + (done ? 'done' : '') + '">' + (done ? '✓' : '') + '</span>' +
              '<span class="check-text ' + (done ? 'done' : '') + '">' + esc(item.text) + '</span>' +
              '</div></li>';
          }}).join("");
        }}

        document.getElementById("facts-count").textContent = state.keyFacts.length + " FACTS";
        const factsEl = document.getElementById("facts-list");
        factsEl.innerHTML = state.keyFacts.length
          ? state.keyFacts.map((f) => '<li class="rule-item"><p class="fact-text">' + esc(f) + '</p></li>').join("")
          : '<li class="empty">暂无已固化的关键结论。</li>';

        document.getElementById("artifacts-count").textContent = state.artifacts.length + " FILES";
        const artEl = document.getElementById("artifacts-list");
        artEl.innerHTML = state.artifacts.length
          ? state.artifacts.map((a) =>
              '<li class="rule-item"><button class="artifact-btn" type="button" data-artifact-id="' + esc(a.id) + '">' +
              '<div class="artifact-title"><span>' + esc(a.title) + '</span><span class="mono-tag">OPEN →</span></div>' +
              (a.summary ? '<div class="artifact-summary">' + esc(a.summary) + '</div>' : '') +
              '</button></li>'
            ).join("")
          : '<li class="empty">本空间暂未关联云盘文档。</li>';

        document.getElementById("reminders-count").textContent = state.reminders.length + " ITEMS";
        const remEl = document.getElementById("reminders-list");
        remEl.innerHTML = state.reminders.length
          ? state.reminders.map((r) =>
              '<li class="rule-item">' +
              '<div class="artifact-title"><span>' + esc(r.title) + '</span><span class="mono-tag">' + esc((r.status || 'pending').toUpperCase()) + '</span></div>' +
              '<div class="reminder-meta">' + esc(r.trigger_at || '') + '</div>' +
              '</li>'
            ).join("")
          : '<li class="empty">暂无定时提醒。</li>';

        const pad = document.getElementById("scratchpad");
        if (document.activeElement !== pad) {{
          pad.value = typeof state.appState.scratchpad === "string" ? state.appState.scratchpad : "";
        }}
      }}

      document.getElementById("checklist-list").addEventListener("click", function (ev) {{
        const row = ev.target.closest("[data-check-id]");
        if (!row) return;
        const id = row.getAttribute("data-check-id");
        state.checklist = state.checklist.map((item) =>
          String(item.id) === String(id) ? Object.assign({{}}, item, {{ done: !item.done }}) : item
        );
        render();
        const api = bridge();
        if (api && typeof api.toggleChecklist === "function") {{
          api.toggleChecklist(id);
        }}
      }});

      document.getElementById("add-checklist-form").addEventListener("submit", function (ev) {{
        ev.preventDefault();
        const input = document.getElementById("new-checklist-input");
        const text = (input.value || "").trim();
        if (!text) return;
        input.value = "";
        state.checklist = state.checklist.concat([{{ id: "local_" + Date.now(), text: text, done: false }}]);
        render();
        const api = bridge();
        if (api && typeof api.addChecklist === "function") {{
          api.addChecklist(text);
        }}
      }});

      document.getElementById("artifacts-list").addEventListener("click", function (ev) {{
        const btn = ev.target.closest("[data-artifact-id]");
        if (!btn) return;
        const id = btn.getAttribute("data-artifact-id");
        const api = bridge();
        if (api && typeof api.openArtifact === "function") {{
          api.openArtifact(id);
        }}
      }});

      document.getElementById("prompt-form").addEventListener("submit", function (ev) {{
        ev.preventDefault();
        const input = document.getElementById("prompt-input");
        const prompt = (input.value || "").trim();
        if (!prompt) return;
        input.value = "";
        const api = bridge();
        if (api && typeof api.sendPromptToSpace === "function") {{
          api.sendPromptToSpace(prompt);
        }}
      }});

      document.querySelectorAll("[data-prompt]").forEach(function (btn) {{
        btn.addEventListener("click", function () {{
          const prompt = btn.getAttribute("data-prompt");
          const api = bridge();
          if (prompt && api && typeof api.sendPromptToSpace === "function") {{
            api.sendPromptToSpace(prompt);
          }}
        }});
      }});

      let padTimer = null;
      const padEl = document.getElementById("scratchpad");
      const padStatus = document.getElementById("scratchpad-status");
      padEl.addEventListener("input", function () {{
        const value = padEl.value;
        state.appState = Object.assign({{}}, state.appState, {{ scratchpad: value }});
        padStatus.textContent = "SAVING...";
        clearTimeout(padTimer);
        padTimer = setTimeout(function () {{
          const api = bridge();
          if (api && typeof api.saveAppState === "function") {{
            api.saveAppState("scratchpad", value);
            padStatus.textContent = "SYNCED";
          }} else {{
            padStatus.textContent = "LOCAL";
          }}
        }}, 450);
      }});

      window.addEventListener("message", function (ev) {{
        const msg = ev && ev.data;
        if (msg && msg.type === "muse:space_data" && msg.payload) {{
          state = getNormalizedData(msg.payload);
          render();
        }}
      }});

      render();
    }})();
  </script>
</body>
</html>
"""
