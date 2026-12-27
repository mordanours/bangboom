from __future__ import annotations

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, UploadFile, status
from fastapi.responses import FileResponse

from app import config
from app.db.database import get_conn
from app.models.schemas import ArtifactCreateRequest, ArtifactUpdateRequest
from app.services.artifacts_store import (
    UnsafePathError,
    create_markdown_artifact,
    delete_artifact_hard,
    get_artifact_record,
    move_artifact_to_space_tx,
    read_artifact_text,
    resolve_safe_path,
    save_uploaded_artifact,
)
from app.services.security import require_auth

router = APIRouter(prefix="/api/artifacts", tags=["artifacts"], dependencies=[Depends(require_auth)])
_MAX_UPLOAD_BYTES = 50 * 1024 * 1024


@router.get("")
async def list_artifacts(space_id: str | None = Query(default=None)) -> dict:
    with get_conn() as conn:
        if space_id == "main":
            rows = conn.execute(
                "SELECT * FROM artifacts WHERE space_id IS NULL ORDER BY updated_at DESC"
            ).fetchall()
        elif space_id:
            rows = conn.execute(
                "SELECT * FROM artifacts WHERE space_id = ? ORDER BY updated_at DESC",
                (space_id,),
            ).fetchall()
        else:
            rows = conn.execute("SELECT * FROM artifacts ORDER BY updated_at DESC").fetchall()
    return {"artifacts": [dict(r) for r in rows]}


@router.post("")
async def create_artifact(body: ArtifactCreateRequest) -> dict:
    try:
        return create_markdown_artifact(
            title=body.title,
            content_md=body.content,
            summary=body.summary,
            space_id=body.space_id or None,
            source_type=body.source_type,
        )
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc


@router.post("/upload")
async def upload_artifact(
    file: UploadFile = File(...),
    space_id: str | None = Form(default=None),
    title: str | None = Form(default=None),
) -> dict:
    data = await file.read()
    if len(data) > _MAX_UPLOAD_BYTES:
        raise HTTPException(status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE, detail="单文件最大支持 50MB")
    try:
        return save_uploaded_artifact(
            filename=file.filename or "upload.bin",
            data=data,
            content_type=file.content_type,
            space_id=space_id or None,
            title=title or None,
        )
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc


@router.get("/{artifact_id}")
async def get_artifact(artifact_id: str) -> dict:
    try:
        return read_artifact_text(artifact_id, max_chars=200_000)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except UnsafePathError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc


@router.get("/{artifact_id}/download")
async def download_artifact(artifact_id: str):
    rec = get_artifact_record(artifact_id)
    if not rec:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="文档不存在")
    try:
        abs_path = resolve_safe_path(rec["rel_path"])
    except UnsafePathError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    if not abs_path.exists():
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="底层文件缺失")
    return FileResponse(path=abs_path, filename=abs_path.name, media_type=rec["mime_type"])


@router.put("/{artifact_id}")
async def update_artifact(artifact_id: str, body: ArtifactUpdateRequest) -> dict:
    now = config.now_cst_iso()
    with get_conn() as conn:
        row = conn.execute("SELECT * FROM artifacts WHERE id = ?", (artifact_id,)).fetchone()
        if not row:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="文档不存在")
        rec = dict(row)

        if body.move_to_main:
            rec = move_artifact_to_space_tx(conn, artifact_id, None) or rec
        elif body.space_id is not None and body.space_id != rec["space_id"]:
            rec = move_artifact_to_space_tx(conn, artifact_id, body.space_id or None) or rec

        new_title = body.title.strip() if body.title is not None else rec["title"]
        new_summary = body.summary.strip() if body.summary is not None else rec["summary"]
        new_size = rec["size_bytes"]

        if body.content is not None:
            abs_path = resolve_safe_path(rec["rel_path"])
            encoded = body.content.encode("utf-8")
            abs_path.write_bytes(encoded)
            new_size = len(encoded)
            if body.summary is None:
                new_summary = body.content.replace("\n", " ").strip()[:160]

        conn.execute(
            """
            UPDATE artifacts SET title = ?, summary = ?, size_bytes = ?, updated_at = ?
            WHERE id = ?
            """,
            (new_title, new_summary, new_size, now, artifact_id),
        )
    return read_artifact_text(artifact_id, max_chars=200_000)


@router.delete("/{artifact_id}")
async def delete_artifact(artifact_id: str) -> dict:
    deleted = delete_artifact_hard(artifact_id)
    if not deleted:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="文档不存在")
    return {"ok": True, "deleted_id": artifact_id}
