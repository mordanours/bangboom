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


def _assert_space_owned(space_id: str, uid: str) -> None:
    with get_conn() as conn:
        exists = conn.execute(
            "SELECT id FROM spaces WHERE id = ? AND user_id = ?",
            (space_id, uid),
        ).fetchone()
    if not exists:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="目标空间不存在")


def _assert_artifact_owned(artifact_id: str, uid: str) -> dict:
    with get_conn() as conn:
        row = conn.execute(
            "SELECT * FROM artifacts WHERE id = ? AND user_id = ?",
            (artifact_id, uid),
        ).fetchone()
    if not row:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="文档不存在")
    return dict(row)


@router.get("")
async def list_artifacts(
    space_id: str | None = Query(default=None),
    user: dict = Depends(require_auth),
) -> dict:
    uid = user["user_id"]
    with get_conn() as conn:
        if space_id == "main":
            rows = conn.execute(
                "SELECT * FROM artifacts WHERE user_id = ? AND space_id IS NULL ORDER BY updated_at DESC",
                (uid,),
            ).fetchall()
        elif space_id:
            exists = conn.execute(
                "SELECT id FROM spaces WHERE id = ? AND user_id = ?",
                (space_id, uid),
            ).fetchone()
            if not exists:
                raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="目标空间不存在")
            rows = conn.execute(
                "SELECT * FROM artifacts WHERE user_id = ? AND space_id = ? ORDER BY updated_at DESC",
                (uid, space_id),
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT * FROM artifacts WHERE user_id = ? ORDER BY updated_at DESC",
                (uid,),
            ).fetchall()
    return {"artifacts": [dict(r) for r in rows]}


@router.post("")
async def create_artifact(
    body: ArtifactCreateRequest,
    user: dict = Depends(require_auth),
) -> dict:
    uid = user["user_id"]
    clean_space = (body.space_id or "").strip() or None
    if clean_space == "main":
        clean_space = None
    if clean_space:
        _assert_space_owned(clean_space, uid)
    try:
        return create_markdown_artifact(
            title=body.title,
            content_md=body.content,
            summary=body.summary,
            space_id=clean_space,
            source_type=body.source_type,
        )
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc


@router.post("/upload")
async def upload_artifact(
    file: UploadFile = File(...),
    space_id: str | None = Form(default=None),
    title: str | None = Form(default=None),
    user: dict = Depends(require_auth),
) -> dict:
    uid = user["user_id"]
    clean_space = (space_id or "").strip() or None
    if clean_space == "main":
        clean_space = None
    if clean_space:
        _assert_space_owned(clean_space, uid)
    data = await file.read()
    if len(data) > _MAX_UPLOAD_BYTES:
        raise HTTPException(status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE, detail="单文件最大支持 50MB")
    try:
        return save_uploaded_artifact(
            filename=file.filename or "upload.bin",
            data=data,
            content_type=file.content_type,
            space_id=clean_space,
            title=title or None,
        )
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc


@router.get("/{artifact_id}")
async def get_artifact(artifact_id: str, user: dict = Depends(require_auth)) -> dict:
    _assert_artifact_owned(artifact_id, user["user_id"])
    try:
        return read_artifact_text(artifact_id, max_chars=200_000)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except UnsafePathError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc


@router.get("/{artifact_id}/download")
async def download_artifact(artifact_id: str, user: dict = Depends(require_auth)):
    uid = user["user_id"]
    rec = _assert_artifact_owned(artifact_id, uid)
    try:
        abs_path = resolve_safe_path(rec["rel_path"], user_id=uid)
    except UnsafePathError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    if not abs_path.exists():
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="底层文件缺失")
    return FileResponse(path=abs_path, filename=abs_path.name, media_type=rec["mime_type"])


@router.put("/{artifact_id}")
async def update_artifact(
    artifact_id: str,
    body: ArtifactUpdateRequest,
    user: dict = Depends(require_auth),
) -> dict:
    uid = user["user_id"]
    now = config.now_cst_iso()
    with get_conn() as conn:
        row = conn.execute(
            "SELECT * FROM artifacts WHERE id = ? AND user_id = ?",
            (artifact_id, uid),
        ).fetchone()
        if not row:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="文档不存在")
        rec = dict(row)

        if body.move_to_main:
            rec = move_artifact_to_space_tx(conn, artifact_id, None) or rec
        elif body.space_id is not None:
            target_space = (body.space_id or "").strip() or None
            if target_space == "main":
                target_space = None
            if target_space != rec["space_id"]:
                if target_space:
                    exists = conn.execute(
                        "SELECT id FROM spaces WHERE id = ? AND user_id = ?",
                        (target_space, uid),
                    ).fetchone()
                    if not exists:
                        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="目标空间不存在")
                rec = move_artifact_to_space_tx(conn, artifact_id, target_space) or rec

        new_title = body.title.strip() if body.title is not None else rec["title"]
        new_summary = body.summary.strip() if body.summary is not None else rec["summary"]
        new_size = rec["size_bytes"]

        if body.content is not None:
            abs_path = resolve_safe_path(rec["rel_path"], user_id=uid)
            encoded = body.content.encode("utf-8")
            abs_path.write_bytes(encoded)
            new_size = len(encoded)
            if body.summary is None:
                new_summary = body.content.replace("\n", " ").strip()[:160]

        conn.execute(
            """
            UPDATE artifacts SET title = ?, summary = ?, size_bytes = ?, updated_at = ?
            WHERE id = ? AND user_id = ?
            """,
            (new_title, new_summary, new_size, now, artifact_id, uid),
        )
    return read_artifact_text(artifact_id, max_chars=200_000)


@router.delete("/{artifact_id}")
async def delete_artifact(artifact_id: str, user: dict = Depends(require_auth)) -> dict:
    _assert_artifact_owned(artifact_id, user["user_id"])
    deleted = delete_artifact_hard(artifact_id)
    if not deleted:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="文档不存在")
    return {"ok": True, "deleted_id": artifact_id}
