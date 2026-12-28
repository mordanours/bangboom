from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel, Field

from app.db.database import get_conn
from app.services.security import require_auth
from app.services.vault import (
    create_vault_credential,
    delete_vault_credential,
    list_vault_credentials_masked,
)

router = APIRouter(prefix="/api/vault", tags=["vault"], dependencies=[Depends(require_auth)])


class VaultCreateRequest(BaseModel):
    label: str = Field(..., min_length=1, max_length=120)
    domain: str = Field(default="", max_length=240)
    username: str = Field(default="", max_length=240)
    secret: str = Field(default="", max_length=2000)
    notes: str = Field(default="", max_length=2000)
    space_id: str | None = None


def _assert_space_owned(space_id: str | None, uid: str) -> str | None:
    clean = (space_id or "").strip() or None
    if clean == "main":
        return None
    if clean:
        with get_conn() as conn:
            exists = conn.execute(
                "SELECT id FROM spaces WHERE id = ? AND user_id = ?",
                (clean, uid),
            ).fetchone()
        if not exists:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="目标空间不存在")
    return clean


@router.get("")
async def list_vault(
    space_id: str | None = Query(default=None),
    user: dict = Depends(require_auth),
) -> dict:
    clean_space = _assert_space_owned(space_id, user["user_id"])
    return {"credentials": list_vault_credentials_masked(space_id=clean_space)}


@router.post("")
async def create_vault_entry(
    body: VaultCreateRequest,
    user: dict = Depends(require_auth),
) -> dict:
    clean_space = _assert_space_owned(body.space_id, user["user_id"])
    try:
        return create_vault_credential(
            label=body.label,
            domain=body.domain,
            username=body.username,
            secret=body.secret,
            notes=body.notes,
            space_id=clean_space,
        )
    except LookupError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc


@router.delete("/{cred_id}")
async def delete_vault_entry(
    cred_id: str,
    user: dict = Depends(require_auth),
) -> dict:
    uid = user["user_id"]
    with get_conn() as conn:
        exists = conn.execute(
            "SELECT id FROM credential_vault WHERE id = ? AND user_id = ?",
            (cred_id, uid),
        ).fetchone()
    if not exists:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="凭据不存在")
    deleted = delete_vault_credential(cred_id)
    if not deleted:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="凭据不存在")
    return deleted
