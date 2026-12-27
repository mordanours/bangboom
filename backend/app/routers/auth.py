from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Request, status

from app.models.schemas import ChangePasswordRequest, LoginRequest
from app.services.security import (
    check_login_rate_limit,
    clear_login_failures,
    create_access_token,
    get_client_ip,
    is_using_default_password,
    record_login_failure,
    require_auth,
    set_admin_password,
    verify_admin_password,
)

router = APIRouter(prefix="/api/auth", tags=["auth"])


@router.get("/status")
async def auth_status() -> dict:
    return {"using_default_password": is_using_default_password()}


@router.post("/login")
async def login(body: LoginRequest, request: Request) -> dict:
    ip = get_client_ip(request)
    check_login_rate_limit(ip)

    if not verify_admin_password(body.password):
        attempts = record_login_failure(ip)
        remaining = max(0, 5 - attempts)
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=f"口令错误（剩余 {remaining} 次机会）",
        )

    clear_login_failures(ip)
    token = create_access_token("admin")
    return {
        "access_token": token,
        "token_type": "bearer",
        "using_default_password": is_using_default_password(),
    }


@router.get("/me")
async def me(_user: dict = Depends(require_auth)) -> dict:
    return {
        "role": "admin",
        "using_default_password": is_using_default_password(),
    }


@router.post("/change-password")
async def change_password(
    body: ChangePasswordRequest,
    _user: dict = Depends(require_auth),
) -> dict:
    if not verify_admin_password(body.current_password):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="当前口令不正确",
        )
    set_admin_password(body.new_password)
    return {"ok": True, "using_default_password": False}
