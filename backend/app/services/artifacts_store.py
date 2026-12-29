from __future__ import annotations

import mimetypes
import re
import shutil
from pathlib import Path
from typing import Any

from app import config
from app.db.database import get_conn, new_id


class UnsafePathError(ValueError):
    """Raised on attempted path traversal outside user files_dir."""


def _resolve_uid(user_id: str | None = None) -> str:
    return config.validate_user_id(user_id) if user_id else config.get_current_user_id()


def sanitize_filename(raw: str, default_ext: str = ".md") -> str:
    # Strip any directory segments before sanitizing.
    name = Path(raw.replace("\\", "/")).name.strip()
    name = re.sub(r'[\\/:*?"<>|\x00-\x1f]+', "_", name)
    name = re.sub(r"\s+", "_", name).strip("._ ")
    if not name:
        name = f"note{default_ext}"
    if "." not in name and default_ext:
        name += default_ext
    return name[:120]


def resolve_safe_path(rel_path: str, user_id: str | None = None) -> Path:
    uid = _resolve_uid(user_id)
    if (
        not rel_path
        or rel_path.startswith(("/", "\\"))
        or Path(rel_path).is_absolute()
        or ".." in Path(rel_path).parts
    ):
        raise UnsafePathError(f"非法相对路径: {rel_path}")
    files_root = config.get_user_paths(uid)["files_dir"].resolve()
    candidate = (files_root / rel_path).resolve()
    try:
        candidate.relative_to(files_root)
    except ValueError as exc:
        raise UnsafePathError(f"路径越界被拒绝: {rel_path}") from exc
    return candidate


def _get_space_slug(conn, space_id: str | None, user_id: str | None = None) -> str | None:
    if not space_id:
        return None
    uid = _resolve_uid(user_id)
    row = conn.execute(
        "SELECT slug FROM spaces WHERE id = ? AND user_id = ?",
        (space_id, uid),
    ).fetchone()
    return row["slug"] if row else None


def _target_dir_for_space(space_slug: str | None, user_id: str | None = None) -> Path:
    uid = _resolve_uid(user_id)
    paths = config.ensure_user_dirs(uid)
    files_root = paths["files_dir"].resolve()
    if space_slug:
        cleaned = (space_slug or "").strip()
        if not cleaned or "/" in cleaned or "\\" in cleaned or ".." in cleaned:
            raise UnsafePathError(f"非法空间标识: {space_slug}")
        d = (paths["spaces_files_dir"] / cleaned / "artifacts").resolve()
    else:
        d = paths["general_files_dir"].resolve()
    try:
        d.relative_to(files_root)
    except ValueError as exc:
        raise UnsafePathError(f"目标目录越界被拒绝: {space_slug}") from exc
    d.mkdir(parents=True, exist_ok=True)
    return d


def _unique_rel_path(target_dir: Path, filename: str, user_id: str | None = None) -> tuple[str, Path]:
    uid = _resolve_uid(user_id)
    files_root = config.get_user_paths(uid)["files_dir"].resolve()
    stem = Path(filename).stem
    suffix = Path(filename).suffix
    candidate = target_dir / filename
    counter = 1
    while candidate.exists():
        candidate = target_dir / f"{stem}_{counter}{suffix}"
        counter += 1
    rel = candidate.resolve().relative_to(files_root).as_posix()
    return rel, candidate


def create_markdown_artifact(
    *,
    title: str,
    content_md: str,
    summary: str = "",
    space_id: str | None = None,
    source_type: str = "agent_generated",
    user_id: str | None = None,
) -> dict[str, Any]:
    uid = _resolve_uid(user_id)
    now = config.now_cst_iso()
    art_id = new_id("art")
    prefix = config.now_cst().strftime("%Y-%m")
    safe_name = sanitize_filename(f"{prefix}_{title}.md", default_ext=".md")
    encoded = content_md.encode("utf-8")

    with get_conn() as conn:
        space_slug = _get_space_slug(conn, space_id, user_id=uid)
        if space_id and not space_slug:
            raise ValueError(f"目标空间不存在: {space_id}")
        target_dir = _target_dir_for_space(space_slug, user_id=uid)
        rel_path, abs_path = _unique_rel_path(target_dir, safe_name, user_id=uid)
        abs_path.write_bytes(encoded)
        clean_summary = (summary or content_md[:120]).replace("\n", " ").strip()[:160]
        conn.execute(
            """
            INSERT INTO artifacts
            (id, user_id, space_id, title, rel_path, mime_type, size_bytes, summary, source_type, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, 'text/markdown', ?, ?, ?, ?, ?)
            """,
            (art_id, uid, space_id, title.strip(), rel_path, len(encoded), clean_summary, source_type, now, now),
        )
        row = conn.execute(
            "SELECT * FROM artifacts WHERE id = ? AND user_id = ?",
            (art_id, uid),
        ).fetchone()
    rec = dict(row)
    try:
        from app.services.memory_engine import index_artifact_row

        index_artifact_row(
            artifact_id=art_id,
            title=rec["title"],
            summary=rec["summary"],
            body=content_md,
            space_id=space_id,
            updated_at=now,
            user_id=uid,
        )
    except Exception:
        pass
    return rec


_VALID_SOURCE_TYPES = frozenset({"agent_generated", "user_upload", "web_clip"})
_EXTRA_MIME_MAP = {
    ".md": "text/markdown",
    ".markdown": "text/markdown",
    ".json": "application/json",
    ".jsonl": "application/x-ndjson",
    ".csv": "text/csv",
    ".tsv": "text/tab-separated-values",
    ".txt": "text/plain",
    ".html": "text/html",
    ".htm": "text/html",
    ".xml": "application/xml",
    ".yaml": "text/yaml",
    ".yml": "text/yaml",
    ".py": "text/x-python",
    ".js": "text/javascript",
    ".ts": "text/typescript",
    ".svg": "image/svg+xml",
}
_TEXT_EXTS = frozenset(
    {
        ".md",
        ".markdown",
        ".txt",
        ".json",
        ".jsonl",
        ".csv",
        ".tsv",
        ".py",
        ".js",
        ".ts",
        ".yaml",
        ".yml",
        ".html",
        ".htm",
        ".xml",
        ".svg",
    }
)
_TEXT_MIME_EXACT = frozenset({"application/json", "application/xml", "application/x-ndjson"})


def _guess_mime_type(filename: str, content_type: str | None = None) -> str:
    if content_type:
        return content_type
    ext = Path(filename).suffix.lower()
    if ext in _EXTRA_MIME_MAP:
        return _EXTRA_MIME_MAP[ext]
    return mimetypes.guess_type(filename)[0] or "application/octet-stream"


def _is_text_artifact(filename: str, mime_type: str) -> bool:
    mime = (mime_type or "").lower()
    return mime.startswith("text/") or mime in _TEXT_MIME_EXACT or Path(filename).suffix.lower() in _TEXT_EXTS


def save_file_artifact(
    *,
    filename: str,
    data: bytes,
    content_type: str | None = None,
    space_id: str | None = None,
    title: str | None = None,
    summary: str | None = None,
    source_type: str = "agent_generated",
    user_id: str | None = None,
) -> dict[str, Any]:
    uid = _resolve_uid(user_id)
    now = config.now_cst_iso()
    art_id = new_id("art")
    safe_name = sanitize_filename(filename, default_ext=".bin")
    mime = _guess_mime_type(safe_name, content_type)
    is_text = _is_text_artifact(safe_name, mime)
    clean_source_type = source_type if source_type in _VALID_SOURCE_TYPES else "agent_generated"
    if summary is not None and str(summary).strip():
        clean_summary = str(summary).replace("\n", " ").strip()[:160]
    elif is_text:
        clean_summary = data[:400].decode("utf-8", errors="ignore").replace("\n", " ").strip()[:160]
    else:
        clean_summary = ""

    with get_conn() as conn:
        space_slug = _get_space_slug(conn, space_id, user_id=uid)
        if space_id and not space_slug:
            raise ValueError(f"目标空间不存在: {space_id}")
        target_dir = _target_dir_for_space(space_slug, user_id=uid)
        rel_path, abs_path = _unique_rel_path(target_dir, safe_name, user_id=uid)
        abs_path.write_bytes(data)
        conn.execute(
            """
            INSERT INTO artifacts
            (id, user_id, space_id, title, rel_path, mime_type, size_bytes, summary, source_type, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                art_id,
                uid,
                space_id,
                (title or Path(safe_name).stem).strip()[:160],
                rel_path,
                mime,
                len(data),
                clean_summary,
                clean_source_type,
                now,
                now,
            ),
        )
        row = conn.execute(
            "SELECT * FROM artifacts WHERE id = ? AND user_id = ?",
            (art_id, uid),
        ).fetchone()
    rec = dict(row)
    try:
        from app.services.memory_engine import index_artifact_row

        text_body = data[:12000].decode("utf-8", errors="ignore") if is_text else ""
        index_artifact_row(
            artifact_id=art_id,
            title=rec["title"],
            summary=rec["summary"],
            body=text_body,
            space_id=space_id,
            updated_at=now,
            user_id=uid,
        )
    except Exception:
        pass
    return rec


def save_uploaded_artifact(
    *,
    filename: str,
    data: bytes,
    content_type: str | None = None,
    space_id: str | None = None,
    title: str | None = None,
    source_type: str = "user_upload",
    user_id: str | None = None,
) -> dict[str, Any]:
    return save_file_artifact(
        filename=filename,
        data=data,
        content_type=content_type,
        space_id=space_id,
        title=title,
        source_type=source_type,
        user_id=user_id,
    )


def get_artifact_record(artifact_id: str, user_id: str | None = None) -> dict[str, Any] | None:
    uid = _resolve_uid(user_id)
    with get_conn() as conn:
        row = conn.execute(
            "SELECT * FROM artifacts WHERE id = ? AND user_id = ?",
            (artifact_id, uid),
        ).fetchone()
    return dict(row) if row else None


def read_artifact_text(artifact_id: str, max_chars: int = 12000, user_id: str | None = None) -> dict[str, Any]:
    uid = _resolve_uid(user_id)
    rec = get_artifact_record(artifact_id, user_id=uid)
    if not rec:
        raise FileNotFoundError(f"文档不存在: {artifact_id}")
    abs_path = resolve_safe_path(rec["rel_path"], user_id=uid)
    if not abs_path.exists():
        raise FileNotFoundError(f"底层文件缺失: {rec['rel_path']}")

    is_text = _is_text_artifact(abs_path.name, rec["mime_type"])
    if not is_text:
        return {**rec, "is_text": False, "content": None}

    raw = abs_path.read_bytes()
    if len(raw) > 512 * 1024:
        text = raw[: 512 * 1024].decode("utf-8", errors="replace")
    else:
        text = raw.decode("utf-8", errors="replace")
    truncated = len(text) > max_chars
    return {
        **rec,
        "is_text": True,
        "content": text[:max_chars] + ("\n...(内容过长已截断)" if truncated else ""),
        "truncated": truncated,
    }


def move_artifact_to_space_tx(
    conn,
    artifact_id: str,
    target_space_id: str | None,
    user_id: str | None = None,
) -> dict[str, Any] | None:
    """Move a single physical artifact file without duplicating it and update DB."""
    uid = _resolve_uid(user_id)
    row = conn.execute(
        "SELECT * FROM artifacts WHERE id = ? AND user_id = ?",
        (artifact_id, uid),
    ).fetchone()
    if not row:
        return None
    rec = dict(row)
    if rec["space_id"] == target_space_id:
        return rec

    target_slug = _get_space_slug(conn, target_space_id, user_id=uid)
    if target_space_id and not target_slug:
        raise ValueError(f"目标空间不存在: {target_space_id}")

    old_abs = resolve_safe_path(rec["rel_path"], user_id=uid)
    target_dir = _target_dir_for_space(target_slug, user_id=uid)
    new_rel, new_abs = _unique_rel_path(target_dir, old_abs.name, user_id=uid)
    if old_abs.exists():
        shutil.move(str(old_abs), str(new_abs))

    now = config.now_cst_iso()
    conn.execute(
        "UPDATE artifacts SET space_id = ?, rel_path = ?, updated_at = ? WHERE id = ? AND user_id = ?",
        (target_space_id, new_rel, now, artifact_id, uid),
    )
    updated = conn.execute(
        "SELECT * FROM artifacts WHERE id = ? AND user_id = ?",
        (artifact_id, uid),
    ).fetchone()
    return dict(updated)


def delete_artifact_hard(artifact_id: str, user_id: str | None = None) -> dict[str, Any] | None:
    uid = _resolve_uid(user_id)
    with get_conn() as conn:
        row = conn.execute(
            "SELECT * FROM artifacts WHERE id = ? AND user_id = ?",
            (artifact_id, uid),
        ).fetchone()
        if not row:
            return None
        rec = dict(row)
        conn.execute(
            "DELETE FROM artifacts WHERE id = ? AND user_id = ?",
            (artifact_id, uid),
        )
    abs_path = resolve_safe_path(rec["rel_path"], user_id=uid)
    if abs_path.exists():
        abs_path.unlink(missing_ok=True)
    try:
        from app.services.memory_engine import delete_memory_entry

        delete_memory_entry("artifact", artifact_id, user_id=uid)
    except Exception:
        pass
    return rec
