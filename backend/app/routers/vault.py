from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel, Field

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


@router.get("")
async def list_vault(space_id: str | None = Query(default=None)) -> dict:
    clean_space = (space_id or "").strip() or None
    if clean_space == "main":
        clean_space = None
    return {"credentials": list_vault_credentials_masked(space_id=clean_space)}


@router.post("")
async def create_vault_entry(body: VaultCreateRequest) -> dict:
    try:
        return create_vault_credential(
            label=body.label,
            domain=body.domain,
            username=body.username,
            secret=body.secret,
            notes=body.notes,
            space_id=body.space_id,
        )
    except LookupError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc


@router.delete("/{cred_id}")
async def delete_vault_entry(cred_id: str) -> dict:
    deleted = delete_vault_credential(cred_id)
    if not deleted:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="凭据不存在")
    return deleted
