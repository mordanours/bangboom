from __future__ import annotations

import json
import shutil

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, Response, UploadFile, status
from pydantic import BaseModel, Field

from app import config
from app.db.database import get_conn, new_id
from app.models.schemas import SpaceCreateRequest, SpacePromoteRequest, SpaceUpdateRequest
from app.services.context_builder import get_space_memory_path
from app.services.promoter import _ensure_unique_slug, promote_from_main_thread
from app.services.security import require_auth
from app.services.space_app_store import get_space_app, save_space_app
from app.services.space_package import (
    SPACE_PACKAGE_SCHEMA_VERSION,
    build_external_ai_prompt_template,
    export_space_package,
    import_space_package,
)

router = APIRouter(prefix="/api/spaces", tags=["spaces"], dependencies=[Depends(require_auth)])


class SpaceAppUpdateRequest(BaseModel):
    html: str = Field(...)


class SpaceImportRequest(BaseModel):
    content: str = Field(..., min_length=1)
    filename: str | None = None
    space_name: str | None = Field(default=None, max_length=40)
    target_space_id: str | None = None


def _serialize_space(conn, row: dict, include_details: bool = False) -> dict:
    sid = row["id"]
    board = json.loads(row.get("board_json") or "{}")
    art_count = conn.execute("SELECT COUNT(*) AS c FROM artifacts WHERE space_id = ?", (sid,)).fetchone()["c"]
    rem_count = conn.execute(
        "SELECT COUNT(*) AS c FROM reminders WHERE space_id = ? AND status = 'pending'",
        (sid,),
    ).fetchone()["c"]
    base = {
        "id": sid,
        "slug": row["slug"],
        "name": row["name"],
        "icon": row["icon"],
        "description": row["description"],
        "board": board,
        "status": row["status"],
        "source_msg_id": row.get("source_msg_id"),
        "artifact_count": art_count,
        "pending_reminder_count": rem_count,
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
    }
    if include_details:
        mem_path = get_space_memory_path(row["slug"])
        base["memory_md"] = mem_path.read_text(encoding="utf-8") if mem_path.exists() else ""
        base["artifacts"] = [
            dict(r)
            for r in conn.execute(
                "SELECT * FROM artifacts WHERE space_id = ? ORDER BY updated_at DESC",
                (sid,),
            ).fetchall()
        ]
        base["reminders"] = [
            {**dict(r), "channels": json.loads(r["channels_json"] or "[]")}
            for r in conn.execute(
                "SELECT * FROM reminders WHERE space_id = ? ORDER BY trigger_at ASC",
                (sid,),
            ).fetchall()
        ]
    return base


@router.get("")
async def list_spaces() -> dict:
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT * FROM spaces ORDER BY CASE status WHEN 'active' THEN 0 ELSE 1 END, updated_at DESC"
        ).fetchall()
        spaces = [_serialize_space(conn, dict(r), include_details=False) for r in rows]
    return {"spaces": spaces}


@router.post("")
async def create_space(body: SpaceCreateRequest) -> dict:
    now = config.now_cst_iso()
    sid = new_id("spc")
    board = {"checklist": [], "key_facts": []}
    with get_conn() as conn:
        slug = _ensure_unique_slug(conn, body.name)
        space_dir = config.SPACES_FILES_DIR / slug
        (space_dir / "artifacts").mkdir(parents=True, exist_ok=True)
        mem_text = body.memory_md or f"# {body.name.strip()}\n\n{body.description.strip()}\n"
        (space_dir / "memory.md").write_text(mem_text, encoding="utf-8")
        conn.execute(
            """
            INSERT INTO spaces (id, slug, name, icon, description, board_json, status, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, 'active', ?, ?)
            """,
            (sid, slug, body.name.strip(), body.icon.strip() or "Sparkles", body.description.strip(), json.dumps(board, ensure_ascii=False), now, now),
        )
        row = conn.execute("SELECT * FROM spaces WHERE id = ?", (sid,)).fetchone()
        return _serialize_space(conn, dict(row), include_details=True)


@router.post("/promote")
async def promote_space(body: SpacePromoteRequest) -> dict:
    return await promote_from_main_thread(
        topic_hint=body.topic_hint.strip(),
        suggested_name=(body.suggested_name or "").strip() or None,
        source_msg_id=body.source_msg_id,
    )


@router.get("/import-template")
async def get_space_import_template(requirement: str = Query(default="")) -> dict:
    return {
        "schema_version": SPACE_PACKAGE_SCHEMA_VERSION,
        "supported_formats": ["html_manifest", "html_plain", "json_package"],
        "prompt_template": build_external_ai_prompt_template(requirement),
    }


def _finalize_import_response(result: dict) -> dict:
    with get_conn() as conn:
        row = conn.execute("SELECT * FROM spaces WHERE id = ?", (result["space_id"],)).fetchone()
        space_detail = _serialize_space(conn, dict(row), include_details=True)
    return {
        "space": space_detail,
        "mode": result["mode"],
        "imported_format": result["imported_format"],
        "created_artifacts": result["created_artifacts"],
        "created_reminders": result["created_reminders"],
        "has_app": result["has_app"],
        "warnings": result["warnings"],
    }


@router.post("/import")
async def import_space_from_text(body: SpaceImportRequest) -> dict:
    try:
        res = import_space_package(
            raw_content=body.content,
            filename=body.filename,
            override_name=body.space_name,
            target_space_id=(body.target_space_id or "").strip() or None,
        )
    except FileNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    return _finalize_import_response(res)


@router.post("/import-file")
async def import_space_from_file(
    file: UploadFile = File(...),
    space_name: str | None = Form(default=None),
    target_space_id: str | None = Form(default=None),
) -> dict:
    raw_bytes = await file.read()
    try:
        raw_text = raw_bytes.decode("utf-8")
    except UnicodeDecodeError:
        try:
            raw_text = raw_bytes.decode("gb18030")
        except UnicodeDecodeError as exc:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="无法解码文件内容，请上传 UTF-8 编码的 .html 或 .json 文件",
            ) from exc
    try:
        res = import_space_package(
            raw_content=raw_text,
            filename=file.filename,
            override_name=space_name,
            target_space_id=(target_space_id or "").strip() or None,
        )
    except FileNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    return _finalize_import_response(res)


@router.get("/{space_id}")
async def get_space(space_id: str) -> dict:
    with get_conn() as conn:
        row = conn.execute("SELECT * FROM spaces WHERE id = ?", (space_id,)).fetchone()
        if not row:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="空间不存在")
        return _serialize_space(conn, dict(row), include_details=True)


@router.patch("/{space_id}")
async def update_space(space_id: str, body: SpaceUpdateRequest) -> dict:
    now = config.now_cst_iso()
    with get_conn() as conn:
        existing = conn.execute("SELECT * FROM spaces WHERE id = ?", (space_id,)).fetchone()
        if not existing:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="空间不存在")
        cur = dict(existing)
        if body.board is not None:
            existing_board = json.loads(cur.get("board_json") or "{}")
            if not isinstance(existing_board, dict):
                existing_board = {}
            merged_board = dict(existing_board)
            for key, val in body.board.items():
                if key == "app_state" and isinstance(val, dict) and isinstance(merged_board.get("app_state"), dict):
                    merged_board["app_state"] = {**merged_board["app_state"], **val}
                else:
                    merged_board[key] = val
            new_board_json = json.dumps(merged_board, ensure_ascii=False)
        else:
            new_board_json = cur["board_json"]
        conn.execute(
            """
            UPDATE spaces SET
                name = ?,
                description = ?,
                icon = ?,
                status = ?,
                board_json = ?,
                updated_at = ?
            WHERE id = ?
            """,
            (
                body.name.strip() if body.name is not None else cur["name"],
                body.description.strip() if body.description is not None else cur["description"],
                body.icon.strip() if body.icon is not None else cur["icon"],
                body.status if body.status is not None else cur["status"],
                new_board_json,
                now,
                space_id,
            ),
        )
        if body.memory_md is not None:
            mem_path = get_space_memory_path(cur["slug"])
            mem_path.parent.mkdir(parents=True, exist_ok=True)
            mem_path.write_text(body.memory_md, encoding="utf-8")
        updated = conn.execute("SELECT * FROM spaces WHERE id = ?", (space_id,)).fetchone()
        return _serialize_space(conn, dict(updated), include_details=True)


@router.delete("/{space_id}")
async def delete_space(space_id: str) -> dict:
    with get_conn() as conn:
        existing = conn.execute("SELECT * FROM spaces WHERE id = ?", (space_id,)).fetchone()
        if not existing:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="空间不存在")
        slug = existing["slug"]
        # Move any remaining artifacts in this space back to general before removing folder.
        from app.services.artifacts_store import move_artifact_to_space_tx

        art_rows = conn.execute("SELECT id FROM artifacts WHERE space_id = ?", (space_id,)).fetchall()
        for a in art_rows:
            move_artifact_to_space_tx(conn, a["id"], None)
        conn.execute("DELETE FROM conversation_summaries WHERE scope_key = ?", (f"space:{space_id}",))
        conn.execute("DELETE FROM spaces WHERE id = ?", (space_id,))
    space_dir = config.SPACES_FILES_DIR / slug
    if space_dir.exists():
        shutil.rmtree(space_dir, ignore_errors=True)
    return {"ok": True, "deleted_id": space_id}


@router.get("/{space_id}/app")
async def read_space_micro_app(space_id: str) -> dict:
    try:
        return get_space_app(space_id)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc


@router.put("/{space_id}/app")
async def write_space_micro_app(space_id: str, body: SpaceAppUpdateRequest) -> dict:
    try:
        return save_space_app(space_id, body.html)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc


@router.get("/{space_id}/export")
async def export_space_endpoint(
    space_id: str,
    format: str = Query(default="html", pattern="^(html|json)$"),
) -> Response:
    try:
        filename, media_type, content = export_space_package(space_id, fmt=format)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    return Response(
        content=content.encode("utf-8"),
        media_type=media_type,
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )
