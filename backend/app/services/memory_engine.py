from __future__ import annotations

import json
import logging
import re
from pathlib import Path
from typing import Any

import httpx

from app import config
from app.db.database import get_conn
from app.services.llm_router import stream_turn

logger = logging.getLogger("mini-muse.memory_engine")

VALID_SOURCE_TYPES = (
    "message",
    "artifact",
    "space_memory",
    "global_memory",
    "profile",
    "lesson",
)

MAX_INDEXED_BODY_CHARS = 12_000
MAX_MEMORY_FILE_CHARS = 8_000
MAX_DISTILLED_BULLETS = 3
_AUTO_HEADING = "## 自动提炼记忆"

_ASCII_WORD_RE = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9_.-]{0,63}")
_CJK_RUN_RE = re.compile(r"[\u4e00-\u9fff]+")
_NORM_DEDUP_RE = re.compile(r"[\s\-*•·`\"'‘’“”()（）【】\[\],，.。:：;；!！?？/\\]+")
_SECRET_SCRUB_PATTERNS = (
    (re.compile(r"\bsk-[A-Za-z0-9_-]{12,}\b"), "sk-***"),
    (re.compile(r"\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9_]{12,}\b"), "gh_***"),
    (re.compile(r"\bgithub_pat_[A-Za-z0-9_]{16,}\b"), "github_pat_***"),
    (re.compile(r"\b(?:ntn|secret)_[A-Za-z0-9_-]{12,}\b"), "tok_***"),
    (re.compile(r"\bmuse_pc_[A-Za-z0-9_-]{10,}\b"), "muse_pc_***"),
    (re.compile(r"(?i)(authorization\s*:\s*)(?:(?:bearer|basic|token)\s+)?[^\s,;\"']+"), r"\1[REDACTED]"),
    (re.compile(r"(?i)(bearer\s+)[A-Za-z0-9._~+/=-]{12,}"), r"\1[REDACTED]"),
)


def scrub_memory_text(text: str) -> str:
    out = str(text or "")
    for pat, repl in _SECRET_SCRUB_PATTERNS:
        out = pat.sub(repl, out)
    return out


def tokenize_for_fts(text: str, *, max_tokens: int = 1200) -> str:
    """Emit space-separated lowercase ASCII words and CJK bigrams for zero-dep SQLite FTS5."""
    cleaned = scrub_memory_text(text).strip()
    if not cleaned:
        return ""
    tokens: list[str] = []

    for m in _ASCII_WORD_RE.finditer(cleaned):
        tok = m.group(0).strip("._-").lower()
        if tok:
            tokens.append(tok)
            if len(tokens) >= max_tokens:
                return " ".join(tokens)

    for m in _CJK_RUN_RE.finditer(cleaned):
        run = m.group(0)
        if len(run) == 1:
            tokens.append(run)
        else:
            for idx in range(len(run) - 1):
                tokens.append(run[idx : idx + 2])
                if len(tokens) >= max_tokens:
                    return " ".join(tokens)
        if len(tokens) >= max_tokens:
            return " ".join(tokens)

    return " ".join(tokens)


def _build_fts_match_expr(query: str) -> str:
    """Convert raw user query into a safe FTS5 MATCH expression (never throws syntax errors)."""
    raw_tokens = tokenize_for_fts(query, max_tokens=24).split()
    seen: set[str] = set()
    uniq: list[str] = []
    for tok in raw_tokens:
        safe = tok.replace('"', "").strip()
        if not safe or safe in seen:
            continue
        seen.add(safe)
        uniq.append(f'"{safe}"')
        if len(uniq) >= 12:
            break
    if not uniq:
        return ""
    # OR across extracted bigrams/words lets BM25 rank full-phrase hits highest while still recalling partial matches.
    return " OR ".join(uniq)


def _make_snippet(body: str, query: str, max_len: int = 240) -> str:
    text = re.sub(r"\s+", " ", (body or "").strip())
    if len(text) <= max_len:
        return text
    q_clean = (query or "").strip().lower()
    lower = text.lower()
    hit_pos = -1
    if q_clean:
        hit_pos = lower.find(q_clean)
        if hit_pos < 0:
            for part in re.findall(r"[\u4e00-\u9fff]{2,}|[a-zA-Z0-9_]{2,}", q_clean):
                pos = lower.find(part)
                if pos >= 0:
                    hit_pos = pos
                    break
    if hit_pos < 0:
        return text[:max_len] + "…"
    start = max(0, hit_pos - 60)
    end = min(len(text), start + max_len)
    prefix = "…" if start > 0 else ""
    suffix = "…" if end < len(text) else ""
    return f"{prefix}{text[start:end]}{suffix}"


def _resolve_uid(user_id: str | None = None) -> str:
    return config.validate_user_id(user_id) if user_id else config.get_current_user_id()


def _safe_space_memory_path(spaces_files_dir: Path, slug: str) -> Path | None:
    cleaned = (slug or "").strip()
    if not cleaned or "/" in cleaned or "\\" in cleaned or ".." in cleaned:
        return None
    root = spaces_files_dir.resolve()
    candidate = (root / cleaned / "memory.md").resolve()
    try:
        candidate.relative_to(root)
    except ValueError:
        return None
    return candidate


def upsert_memory_entry(
    *,
    source_type: str,
    source_id: str,
    title: str,
    body: str,
    space_id: str | None = None,
    updated_at: str | None = None,
    conn=None,
    user_id: str | None = None,
) -> None:
    if source_type not in VALID_SOURCE_TYPES:
        return
    uid = _resolve_uid(user_id)
    clean_title = scrub_memory_text(title).strip()[:200]
    clean_body = scrub_memory_text(body).strip()[:MAX_INDEXED_BODY_CHARS]
    if not clean_title and not clean_body:
        return
    search_tokens = tokenize_for_fts(f"{clean_title}\n{clean_body}")
    if not search_tokens:
        return
    ts = updated_at or config.now_cst_iso()
    sp = str(space_id or "")

    def _write(c) -> None:
        c.execute(
            "DELETE FROM memory_fts WHERE user_id = ? AND source_type = ? AND source_id = ?",
            (uid, source_type, source_id),
        )
        c.execute(
            """
            INSERT INTO memory_fts
            (user_id, source_type, source_id, space_id, title, raw_body, updated_at, search_tokens)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (uid, source_type, source_id, sp, clean_title, clean_body, ts, search_tokens),
        )

    if conn is not None:
        _write(conn)
    else:
        with get_conn() as c:
            _write(c)


def delete_memory_entry(
    source_type: str,
    source_id: str,
    *,
    conn=None,
    user_id: str | None = None,
) -> None:
    uid = _resolve_uid(user_id)

    def _delete(c) -> None:
        c.execute(
            "DELETE FROM memory_fts WHERE user_id = ? AND source_type = ? AND source_id = ?",
            (uid, source_type, source_id),
        )

    if conn is not None:
        _delete(conn)
    else:
        with get_conn() as c:
            _delete(c)


def index_message_row(
    *,
    msg_id: str,
    role: str,
    content: str,
    space_id: str | None = None,
    created_at: str | None = None,
    user_id: str | None = None,
) -> None:
    if role not in {"user", "assistant"}:
        return
    text = (content or "").strip()
    if len(text) < 4:
        return
    label = "用户消息" if role == "user" else "管家回复"
    try:
        upsert_memory_entry(
            source_type="message",
            source_id=msg_id,
            space_id=space_id,
            title=f"{label} ({msg_id})",
            body=text,
            updated_at=created_at,
            user_id=user_id,
        )
    except Exception as exc:
        logger.debug("index_message_row skipped for %s: %s", msg_id, exc)


def index_artifact_row(
    *,
    artifact_id: str,
    title: str,
    summary: str,
    body: str = "",
    space_id: str | None = None,
    updated_at: str | None = None,
    user_id: str | None = None,
) -> None:
    combined = "\n".join(part for part in [summary.strip(), body.strip()] if part)
    try:
        upsert_memory_entry(
            source_type="artifact",
            source_id=artifact_id,
            space_id=space_id,
            title=title or artifact_id,
            body=combined,
            updated_at=updated_at,
            user_id=user_id,
        )
    except Exception as exc:
        logger.debug("index_artifact_row skipped for %s: %s", artifact_id, exc)


def index_memory_doc(
    *,
    source_type: str,
    source_id: str,
    title: str,
    path: Path,
    space_id: str | None = None,
    user_id: str | None = None,
) -> None:
    try:
        if not path.exists():
            delete_memory_entry(source_type, source_id, user_id=user_id)
            return
        text = path.read_text(encoding="utf-8", errors="replace").strip()
        if not text:
            delete_memory_entry(source_type, source_id, user_id=user_id)
            return
        upsert_memory_entry(
            source_type=source_type,
            source_id=source_id,
            space_id=space_id,
            title=title,
            body=text,
            user_id=user_id,
        )
    except Exception as exc:
        logger.debug("index_memory_doc skipped for %s: %s", source_id, exc)


def rebuild_memory_index(user_id: str | None = None) -> dict[str, int]:
    """Full idempotent backfill of memory_fts from current user's messages, artifacts, docs, and lessons."""
    uid = _resolve_uid(user_id)
    paths = config.ensure_user_dirs(uid)
    files_root = paths["files_dir"].resolve()
    counts = {k: 0 for k in VALID_SOURCE_TYPES}

    with get_conn() as conn:
        conn.execute("DELETE FROM memory_fts WHERE user_id = ?", (uid,))

        # 1. Messages (user + assistant)
        msg_rows = conn.execute(
            """
            SELECT id, space_id, role, content, created_at
            FROM messages
            WHERE user_id = ? AND role IN ('user', 'assistant')
            ORDER BY created_at DESC
            LIMIT 2000
            """,
            (uid,),
        ).fetchall()
        for r in msg_rows:
            body = (r["content"] or "").strip()
            if len(body) < 4:
                continue
            label = "用户消息" if r["role"] == "user" else "管家回复"
            upsert_memory_entry(
                source_type="message",
                source_id=r["id"],
                space_id=r["space_id"],
                title=f"{label} ({r['id']})",
                body=body,
                updated_at=r["created_at"],
                conn=conn,
                user_id=uid,
            )
            counts["message"] += 1

        # 2. Artifacts (title + summary + text file contents when readable)
        art_rows = conn.execute(
            """
            SELECT id, space_id, title, rel_path, mime_type, summary, updated_at
            FROM artifacts
            WHERE user_id = ?
            ORDER BY updated_at DESC
            LIMIT 1000
            """,
            (uid,),
        ).fetchall()
        for r in art_rows:
            body_parts = [str(r["summary"] or "").strip()]
            mime = str(r["mime_type"] or "")
            if mime.startswith("text/") or mime in {"application/json", "application/xml"}:
                try:
                    file_path = (files_root / r["rel_path"]).resolve()
                    file_path.relative_to(files_root)
                except ValueError:
                    file_path = None
                if file_path is not None and file_path.exists() and file_path.is_file():
                    try:
                        body_parts.append(file_path.read_text(encoding="utf-8", errors="replace")[:MAX_INDEXED_BODY_CHARS])
                    except Exception:
                        pass
            upsert_memory_entry(
                source_type="artifact",
                source_id=r["id"],
                space_id=r["space_id"],
                title=r["title"] or r["id"],
                body="\n".join(p for p in body_parts if p),
                updated_at=r["updated_at"],
                conn=conn,
                user_id=uid,
            )
            counts["artifact"] += 1

        # 3. Profile & Global Memory markdown docs
        for stype, sid, title, fpath in (
            ("profile", "profile", "用户画像 (profile.md)", paths["profile_path"]),
            ("global_memory", "global_memory", "全局长期记忆 (memory.md)", paths["global_memory_path"]),
        ):
            if fpath.exists():
                txt = fpath.read_text(encoding="utf-8", errors="replace").strip()
                if txt:
                    upsert_memory_entry(
                        source_type=stype,
                        source_id=sid,
                        space_id=None,
                        title=title,
                        body=txt,
                        conn=conn,
                        user_id=uid,
                    )
                    counts[stype] += 1

        # 4. Space memories
        sp_rows = conn.execute(
            "SELECT id, slug, name, updated_at FROM spaces WHERE status = 'active' AND user_id = ?",
            (uid,),
        ).fetchall()
        for r in sp_rows:
            mem_path = _safe_space_memory_path(paths["spaces_files_dir"], r["slug"])
            if mem_path is not None and mem_path.exists():
                txt = mem_path.read_text(encoding="utf-8", errors="replace").strip()
                if txt:
                    upsert_memory_entry(
                        source_type="space_memory",
                        source_id=f"space_mem:{r['id']}",
                        space_id=r["id"],
                        title=f"空间记忆：{r['name']}",
                        body=txt,
                        updated_at=r["updated_at"],
                        conn=conn,
                        user_id=uid,
                    )
                    counts["space_memory"] += 1

        # 5. Progress lessons
        les_rows = conn.execute(
            """
            SELECT id, space_id, task_title, step_title, mistake, rule, scope, created_at
            FROM progress_lessons
            WHERE user_id = ?
            ORDER BY created_at DESC
            LIMIT 500
            """,
            (uid,),
        ).fetchall()
        for r in les_rows:
            body = f"任务：{r['task_title']}\n步骤：{r['step_title']}\n踩坑：{r['mistake']}\n规则：{r['rule']}"
            upsert_memory_entry(
                source_type="lesson",
                source_id=r["id"],
                space_id=r["space_id"],
                title=f"避坑经验：{r['rule'][:60]}",
                body=body,
                updated_at=r["created_at"],
                conn=conn,
                user_id=uid,
            )
            counts["lesson"] += 1

    return counts


def _ensure_index_populated(user_id: str | None = None) -> None:
    uid = _resolve_uid(user_id)
    with get_conn() as conn:
        fts_cnt = conn.execute("SELECT COUNT(*) FROM memory_fts WHERE user_id = ?", (uid,)).fetchone()[0]
        if fts_cnt > 0:
            return
        msg_cnt = conn.execute(
            "SELECT COUNT(*) FROM messages WHERE user_id = ? AND role IN ('user', 'assistant')",
            (uid,),
        ).fetchone()[0]
        art_cnt = conn.execute("SELECT COUNT(*) FROM artifacts WHERE user_id = ?", (uid,)).fetchone()[0]
        les_cnt = conn.execute("SELECT COUNT(*) FROM progress_lessons WHERE user_id = ?", (uid,)).fetchone()[0]
    paths = config.get_user_paths(uid)
    has_docs = any(p.exists() and p.stat().st_size > 0 for p in (paths["profile_path"], paths["global_memory_path"]))
    if msg_cnt or art_cnt or les_cnt or has_docs:
        rebuild_memory_index(user_id=uid)


def memory_search(
    query: str,
    *,
    space_id: str | None = None,
    source_types: list[str] | None = None,
    limit: int = 8,
    user_id: str | None = None,
) -> dict[str, Any]:
    """Search across current user's messages, artifacts, memories, and lessons using SQLite FTS5 (+ LIKE fallback)."""
    q = (query or "").strip()
    if not q:
        return {"ok": False, "error": "query 不能为空", "results": []}

    uid = _resolve_uid(user_id)
    cap = max(1, min(int(limit or 8), 20))
    _ensure_index_populated(user_id=uid)

    valid_types = [t for t in (source_types or []) if t in VALID_SOURCE_TYPES]
    match_expr = _build_fts_match_expr(q)

    clauses: list[str] = ["user_id = ?"]
    params: list[Any] = [uid]

    if space_id == "main":
        clauses.append("space_id = ''")
    elif space_id:
        clauses.append("space_id = ?")
        params.append(space_id)

    if valid_types:
        placeholders = ",".join("?" for _ in valid_types)
        clauses.append(f"source_type IN ({placeholders})")
        params.extend(valid_types)

    rows: list[dict[str, Any]] = []
    mode = "fts5"

    with get_conn() as conn:
        if match_expr:
            where_parts = ["memory_fts MATCH ?", *clauses]
            sql = f"""
                SELECT source_type, source_id, space_id, title, raw_body, updated_at,
                       bm25(memory_fts) AS rank
                FROM memory_fts
                WHERE {' AND '.join(where_parts)}
                ORDER BY rank ASC, updated_at DESC
                LIMIT ?
            """
            try:
                fetched = conn.execute(sql, [match_expr, *params, cap]).fetchall()
                rows = [dict(r) for r in fetched]
            except Exception as exc:
                logger.warning("FTS5 query failed (%s), falling back to LIKE", exc)
                rows = []

        if not rows:
            mode = "like_fallback"
            like_val = f"%{q}%"
            where_parts = ["(title LIKE ? OR raw_body LIKE ?)", *clauses]
            sql = f"""
                SELECT source_type, source_id, space_id, title, raw_body, updated_at, 0.0 AS rank
                FROM memory_fts
                WHERE {' AND '.join(where_parts)}
                ORDER BY updated_at DESC
                LIMIT ?
            """
            fetched = conn.execute(sql, [like_val, like_val, *params, cap]).fetchall()
            rows = [dict(r) for r in fetched]

    results = [
        {
            "source_type": r["source_type"],
            "source_id": r["source_id"],
            "space_id": r["space_id"] or None,
            "title": r["title"],
            "snippet": _make_snippet(r["raw_body"], q),
            "updated_at": r["updated_at"],
        }
        for r in rows
    ]
    return {
        "ok": True,
        "query": q,
        "mode": mode,
        "count": len(results),
        "results": results,
    }


_SOURCE_TYPE_LABEL: dict[str, str] = {
    "lesson": "避坑经验",
    "space_memory": "空间记忆",
    "global_memory": "全局记忆",
    "artifact": "历史文档",
    "message": "历史对话",
    "profile": "用户画像",
}

_SOURCE_TYPE_PRIORITY: dict[str, int] = {
    "lesson": 0,
    "space_memory": 1,
    "global_memory": 2,
    "artifact": 3,
    "message": 4,
    "profile": 5,
}


def retrieve_relevant_memories(
    query: str,
    *,
    space_id: str | None = None,
    exclude_msg_ids: set[str] | None = None,
    max_tokens: int = 800,
    limit: int = 6,
    user_id: str | None = None,
) -> list[dict[str, Any]]:
    """Relevance-driven recall from FTS5 index for automatic context injection.

    Excludes messages already present in the recent conversation window and skips `profile`
    (which is always pinned in the system prompt). Respects a strict token ceiling.
    """
    q = (query or "").strip()
    if len(q) < 2 or max_tokens <= 40:
        return []

    uid = _resolve_uid(user_id)
    exclude = exclude_msg_ids or set()
    # Keep retrieval focused on durable + historical sources (profile is already pinned).
    candidate_types = ["lesson", "space_memory", "global_memory", "artifact", "message"]
    fetch_cap = max(8, min(limit * 3, 20))

    raw_hits: list[dict[str, Any]] = []
    seen_keys: set[tuple[str, str]] = set()

    def _collect(res: dict[str, Any]) -> None:
        if not res.get("ok"):
            return
        for item in res.get("results") or []:
            st = str(item.get("source_type") or "")
            sid = str(item.get("source_id") or "")
            if st == "message" and sid in exclude:
                continue
            key = (st, sid)
            if key in seen_keys:
                continue
            seen_keys.add(key)
            raw_hits.append(item)

    if space_id:
        # Inside a space: prioritize space-scoped memories/artifacts/messages plus global lessons & global memory.
        _collect(
            memory_search(
                q,
                space_id=space_id,
                source_types=candidate_types,
                limit=fetch_cap,
                user_id=uid,
            )
        )
        _collect(
            memory_search(
                q,
                space_id="main",
                source_types=["lesson", "global_memory"],
                limit=6,
                user_id=uid,
            )
        )
    else:
        _collect(
            memory_search(
                q,
                space_id=None,
                source_types=candidate_types,
                limit=fetch_cap,
                user_id=uid,
            )
        )

    if not raw_hits:
        return []

    # Preserve FTS5 BM25 relevance while breaking ties in favor of high-signal durable sources.
    scored: list[tuple[int, int, dict[str, Any]]] = []
    for rank_idx, item in enumerate(raw_hits):
        st = str(item.get("source_type") or "message")
        prio = _SOURCE_TYPE_PRIORITY.get(st, 5)
        # Keep top BM25 matches near the top while nudging durable lessons/memories ahead of raw messages.
        composite = rank_idx * 2 + prio
        scored.append((composite, rank_idx, item))
    scored.sort(key=lambda t: (t[0], t[1]))

    selected: list[dict[str, Any]] = []
    used_tokens = 0
    for _comp, _idx, item in scored:
        st = str(item.get("source_type") or "message")
        label = _SOURCE_TYPE_LABEL.get(st, st)
        title = str(item.get("title") or "").strip()[:80]
        snippet = str(item.get("snippet") or "").strip()[:220]
        sid = str(item.get("source_id") or "")
        if not snippet:
            continue
        formatted = f"- [{label} | {sid}] {title}：{snippet}"
        tok = max(1, int(len(formatted) / 1.6))
        if used_tokens + tok > max_tokens:
            if not selected and max_tokens >= 60:
                avail_chars = max(40, int((max_tokens - used_tokens) * 1.4))
                formatted = formatted[:avail_chars] + "…"
                selected.append({**item, "formatted": formatted})
            break
        selected.append({**item, "formatted": formatted})
        used_tokens += tok
        if len(selected) >= limit:
            break

    return selected


def _norm_for_dedup(text: str) -> str:
    return _NORM_DEDUP_RE.sub("", (text or "").lower())


def append_deduped_memory_bullets(
    path: Path,
    bullets: list[str],
    *,
    heading: str = _AUTO_HEADING,
    max_chars: int = MAX_MEMORY_FILE_CHARS,
    date_tag: str | None = None,
) -> list[str]:
    """Deterministically deduplicate and append durable memory bullets with a hard file-size ceiling."""
    cleaned_in = [scrub_memory_text(b).strip().lstrip("-*• ").strip() for b in bullets if str(b or "").strip()]
    if not cleaned_in:
        return []

    path.parent.mkdir(parents=True, exist_ok=True)
    existing = path.read_text(encoding="utf-8", errors="replace") if path.exists() else ""
    existing_norm_lines = {
        _norm_for_dedup(line)
        for line in existing.splitlines()
        if line.strip() and not line.strip().startswith("#")
    }
    existing_whole_norm = _norm_for_dedup(existing)

    added: list[str] = []
    stamp = date_tag or config.now_cst().strftime("%Y-%m-%d")
    for item in cleaned_in:
        item_short = item[:220]
        norm = _norm_for_dedup(item_short)
        if len(norm) < 4:
            continue
        if norm in existing_norm_lines or norm in existing_whole_norm:
            continue
        existing_norm_lines.add(norm)
        added.append(item_short)
        if len(added) >= MAX_DISTILLED_BULLETS:
            break

    if not added:
        return []

    new_lines = "\n".join(f"- [{stamp}] {b}" for b in added)
    if heading in existing:
        updated = existing.rstrip() + "\n" + new_lines + "\n"
    else:
        sep = "\n\n" if existing.strip() else ""
        updated = existing.rstrip() + f"{sep}{heading}\n{new_lines}\n"

    if len(updated) > max_chars:
        # Preserve the top manual notes and trim oldest auto-distilled lines first.
        if heading in updated:
            head_part, auto_part = updated.split(heading, 1)
            auto_lines = [ln for ln in auto_part.splitlines() if ln.strip()]
            while auto_lines and len(head_part) + len(heading) + 2 + sum(len(x) + 1 for x in auto_lines) > max_chars:
                auto_lines.pop(0)
            updated = head_part.rstrip() + f"\n\n{heading}\n" + "\n".join(auto_lines) + "\n"
        if len(updated) > max_chars:
            updated = updated[:max_chars]

    path.write_text(updated, encoding="utf-8")
    return added


def _parse_distilled_json(raw_text: str) -> list[dict[str, str]]:
    text = (raw_text or "").strip()
    if not text:
        return []
    fence = re.search(r"```(?:json)?\s*([\s\S]*?)```", text, re.IGNORECASE)
    if fence:
        text = fence.group(1).strip()
    start = text.find("[")
    end = text.rfind("]")
    if start >= 0 and end > start:
        text = text[start : end + 1]
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        return []
    if not isinstance(data, list):
        return []
    out: list[dict[str, str]] = []
    for item in data:
        if isinstance(item, dict):
            target = str(item.get("target") or "").strip()
            bullet = str(item.get("bullet") or "").strip()
            if target in {"profile", "global_memory", "space_memory"} and bullet:
                out.append({"target": target, "bullet": bullet})
        elif isinstance(item, str) and item.strip():
            out.append({"target": "global_memory", "bullet": item.strip()})
    return out[:MAX_DISTILLED_BULLETS]


async def distill_memory_from_batch(
    batch: list[dict[str, Any]],
    *,
    space_id: str | None = None,
    transport: httpx.AsyncBaseTransport | None = None,
    user_id: str | None = None,
) -> dict[str, list[str]]:
    """Extract at most 3 durable non-duplicate memory facts from a conversation batch."""
    if not batch:
        return {"profile": [], "global_memory": [], "space_memory": []}

    uid = _resolve_uid(user_id)
    paths = config.ensure_user_dirs(uid)
    profile_path = paths["profile_path"]
    global_path = paths["global_memory_path"]

    space_slug = ""
    space_name = ""
    space_mem_path: Path | None = None
    if space_id:
        with get_conn() as conn:
            row = conn.execute(
                "SELECT slug, name FROM spaces WHERE id = ? AND user_id = ?",
                (space_id, uid),
            ).fetchone()
        if row:
            space_slug = str(row["slug"])
            space_name = str(row["name"])
            space_mem_path = _safe_space_memory_path(paths["spaces_files_dir"], space_slug)

    existing_global = global_path.read_text(encoding="utf-8", errors="replace")[:1200] if global_path.exists() else ""
    existing_profile = profile_path.read_text(encoding="utf-8", errors="replace")[:1000] if profile_path.exists() else ""
    existing_space = (
        space_mem_path.read_text(encoding="utf-8", errors="replace")[:1200]
        if space_mem_path and space_mem_path.exists()
        else ""
    )

    transcript = "\n".join(
        f"[{m.get('role')}] {scrub_memory_text(str(m.get('content') or ''))[:400]}"
        for m in batch
        if m.get("role") in {"user", "assistant"}
    )
    if not transcript.strip():
        return {"profile": [], "global_memory": [], "space_memory": []}

    allowed_targets = "profile / global_memory / space_memory" if space_mem_path else "profile / global_memory"
    prompt = [
        {
            "role": "system",
            "content": (
                "你是长期记忆提炼器。只从新增对话中提炼**长期有效**的新事实、用户明确偏好、重要决定或固定约束"
                "（忽略寒暄、一次性问答、临时调试报错，严禁记录任何密码/Token/API Key）。\n"
                f"最多输出 3 条，严格输出 JSON 数组，每项格式：{{\"target\": \"{allowed_targets}\", \"bullet\": \"一句简洁中文\"}}。"
                "若无值得沉淀的新长期记忆，输出 `[]`。"
            ),
        },
        {
            "role": "user",
            "content": (
                f"已有画像摘要：\n{existing_profile or '（无）'}\n\n"
                f"已有全局记忆：\n{existing_global or '（无）'}\n\n"
                + (f"已有空间记忆（{space_name}）：\n{existing_space or '（无）'}\n\n" if space_mem_path else "")
                + f"新增对话片段：\n{transcript}"
            ),
        },
    ]

    try:
        with config.user_scope(uid):
            resp = await stream_turn(
                messages=prompt,
                tier="fast",
                temperature=0.1,
                transport=transport,
                user_id=uid,
            )
        items = _parse_distilled_json(resp.content or "")
    except Exception as exc:
        logger.warning("Auto memory distillation skipped: %s", exc)
        return {"profile": [], "global_memory": [], "space_memory": []}

    grouped: dict[str, list[str]] = {"profile": [], "global_memory": [], "space_memory": []}
    for it in items:
        t = it["target"]
        if t == "space_memory" and not space_mem_path:
            t = "global_memory"
        grouped[t].append(it["bullet"])

    written: dict[str, list[str]] = {"profile": [], "global_memory": [], "space_memory": []}
    if grouped["profile"]:
        written["profile"] = append_deduped_memory_bullets(profile_path, grouped["profile"])
        if written["profile"]:
            index_memory_doc(
                source_type="profile",
                source_id="profile",
                title="用户画像 (profile.md)",
                path=profile_path,
                user_id=uid,
            )
    if grouped["global_memory"]:
        written["global_memory"] = append_deduped_memory_bullets(global_path, grouped["global_memory"])
        if written["global_memory"]:
            index_memory_doc(
                source_type="global_memory",
                source_id="global_memory",
                title="全局长期记忆 (memory.md)",
                path=global_path,
                user_id=uid,
            )
    if grouped["space_memory"] and space_mem_path and space_id:
        written["space_memory"] = append_deduped_memory_bullets(space_mem_path, grouped["space_memory"])
        if written["space_memory"]:
            index_memory_doc(
                source_type="space_memory",
                source_id=f"space_mem:{space_id}",
                title=f"空间记忆：{space_name or space_slug}",
                path=space_mem_path,
                space_id=space_id,
                user_id=uid,
            )

    return written
