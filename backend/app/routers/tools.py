from __future__ import annotations

from fastapi import APIRouter, Depends, Query

from app.services.security import require_auth
from app.services.tool_registry import get_tools_overview

router = APIRouter(prefix="/api/tools", tags=["tools"], dependencies=[Depends(require_auth)])


@router.get("")
async def list_tools(
    days: int = Query(default=7, ge=1, le=90),
    category: str | None = Query(default=None),
    permission_level: str | None = Query(default=None),
    q: str | None = Query(default=None),
    user: dict = Depends(require_auth),
) -> dict:
    return get_tools_overview(
        user_id=user["user_id"],
        is_admin=(user.get("role") == "admin"),
        days=days,
        category=category,
        permission_level=permission_level,
        q=q,
    )
