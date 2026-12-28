from __future__ import annotations

import re
import secrets
import sqlite3
from datetime import timedelta

from fastapi import APIRouter, Depends, HTTPException, Request, status

from app import config
from app.db.database import get_conn, new_id, provision_user_defaults
from app.models.schemas import (
    ChangePasswordRequest,
    InviteCreateRequest,
    LoginRequest,
    RegisterRequest,
    UserUpdateRequest,
)
from app.services.pc_bridge import disconnect_active_session
from app.services.security import (
    check_login_rate_limit,
    clear_login_failures,
    create_access_token,
    get_client_ip,
    get_user_by_id,
    get_user_by_username,
    hash_password,
    is_using_default_password,
    record_login_failure,
    require_admin,
    require_auth,
    set_admin_password,
    set_user_password,
    verify_admin_password,
    verify_password_hash,
)

router = APIRouter(prefix="/api/auth", tags=["auth"])

_USERNAME_RE = re.compile(r"^[a-zA-Z0-9_.-]{3,32}$")
_RESERVED_USERNAMES = {"admin", "administrator", "root", "system"}
_INVITE_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"


def _public_user(row: dict) -> dict:
    return {
        "id": row["id"],
        "username": row["username"],
        "display_name": row.get("display_name") or row["username"],
        "role": row["role"],
    }


def _generate_invite_code() -> str:
    part1 = "".join(secrets.choice(_INVITE_ALPHABET) for _ in range(4))
    part2 = "".join(secrets.choice(_INVITE_ALPHABET) for _ in range(4))
    return f"BB-{part1}-{part2}"


def _serialize_invite(row: sqlite3.Row) -> dict:
    return {
        "id": row["id"],
        "code": row["code"],
        "label": row["label"],
        "max_uses": int(row["max_uses"]),
        "used_count": int(row["used_count"]),
        "expires_at": row["expires_at"],
        "enabled": bool(row["enabled"]),
        "created_at": row["created_at"],
    }


def _serialize_managed_user(row: sqlite3.Row) -> dict:
    return {
        "id": row["id"],
        "username": row["username"],
        "display_name": row["display_name"],
        "role": row["role"],
        "enabled": bool(row["enabled"]),
        "created_at": row["created_at"],
        "last_login_at": row["last_login_at"],
        "today_tokens": int(row["today_tokens"] or 0),
    }


def _touch_last_login(user_id: str) -> None:
    with get_conn() as conn:
        conn.execute(
            "UPDATE users SET last_login_at = ?, updated_at = ? WHERE id = ?",
            (config.now_cst_iso(), config.now_cst_iso(), user_id),
        )


@router.get("/status")
async def auth_status() -> dict:
    return {
        "using_default_password": is_using_default_password(),
        "registration_mode": "invite_only",
    }


@router.post("/login")
async def login(body: LoginRequest, request: Request) -> dict:
    ip = get_client_ip(request)
    check_login_rate_limit(ip)

    raw_username = (body.username or "").strip()
    if not raw_username or raw_username.lower() == "admin":
        if not verify_admin_password(body.password):
            attempts = record_login_failure(ip)
            remaining = max(0, 5 - attempts)
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail=f"口令错误（剩余 {remaining} 次机会）",
            )
        admin_row = get_user_by_id(config.DEFAULT_ADMIN_USER_ID)
        if admin_row is None or not admin_row["enabled"]:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="管理员账户已被禁用",
            )
        clear_login_failures(ip)
        _touch_last_login(config.DEFAULT_ADMIN_USER_ID)
        token = create_access_token(
            config.DEFAULT_ADMIN_USER_ID,
            role="admin",
            username=admin_row["username"],
        )
        return {
            "access_token": token,
            "token_type": "bearer",
            "using_default_password": is_using_default_password(),
            "user": _public_user(admin_row),
        }

    user_row = get_user_by_username(raw_username)
    if user_row is None or not user_row["password_hash"] or not verify_password_hash(
        body.password, user_row["password_hash"]
    ):
        attempts = record_login_failure(ip)
        remaining = max(0, 5 - attempts)
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=f"用户名或口令错误（剩余 {remaining} 次机会）",
        )
    if not user_row["enabled"]:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="该账户已被禁用，请联系管理员",
        )

    clear_login_failures(ip)
    _touch_last_login(user_row["id"])
    token = create_access_token(
        user_row["id"],
        role=user_row["role"],
        username=user_row["username"],
    )
    return {
        "access_token": token,
        "token_type": "bearer",
        "using_default_password": False,
        "user": _public_user(user_row),
    }


@router.post("/register")
async def register(body: RegisterRequest, request: Request) -> dict:
    ip = get_client_ip(request)
    check_login_rate_limit(ip)

    username = body.username.strip()
    if not _USERNAME_RE.fullmatch(username):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="用户名仅支持 3-32 位字母、数字、点、下划线或短横线",
        )
    if username.lower() in _RESERVED_USERNAMES:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="该用户名已被系统保留",
        )
    if len(body.password) < 6:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="密码至少需要 6 位",
        )

    invite_code = body.invite_code.strip().upper()
    if not invite_code:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="请输入邀请码",
        )
    display_name = body.display_name.strip()[:64] or username
    now_dt = config.now_cst()
    now_iso = now_dt.isoformat(timespec="seconds")
    uid = new_id("usr")
    pw_hash = hash_password(body.password)

    with get_conn() as conn:
        conn.execute("BEGIN IMMEDIATE")
        invite_row = conn.execute(
            """
            SELECT id, max_uses, used_count, expires_at, enabled
            FROM invite_codes
            WHERE UPPER(code) = ?
            """,
            (invite_code,),
        ).fetchone()
        if invite_row is None or not invite_row["enabled"]:
            record_login_failure(ip)
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="邀请码无效或已停用",
            )
        if invite_row["expires_at"]:
            try:
                if config.parse_cst_iso(invite_row["expires_at"]) <= now_dt:
                    record_login_failure(ip)
                    raise HTTPException(
                        status_code=status.HTTP_400_BAD_REQUEST,
                        detail="邀请码已过期",
                    )
            except ValueError:
                record_login_failure(ip)
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="邀请码已失效",
                )
        dup = conn.execute(
            "SELECT 1 FROM users WHERE LOWER(username) = LOWER(?)",
            (username,),
        ).fetchone()
        if dup is not None:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="该用户名已被注册",
            )

        cur = conn.execute(
            """
            UPDATE invite_codes
            SET used_count = used_count + 1
            WHERE id = ? AND enabled = 1 AND used_count < max_uses
            """,
            (invite_row["id"],),
        )
        if cur.rowcount != 1:
            record_login_failure(ip)
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="邀请码使用次数已达上限",
            )
        try:
            conn.execute(
                """
                INSERT INTO users
                (id, username, display_name, password_hash, role, enabled,
                 created_at, updated_at, last_login_at)
                VALUES (?, ?, ?, ?, 'user', 1, ?, ?, ?)
                """,
                (uid, username, display_name, pw_hash, now_iso, now_iso, now_iso),
            )
        except sqlite3.IntegrityError as exc:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="该用户名已被注册",
            ) from exc

    provision_user_defaults(uid)
    clear_login_failures(ip)
    token = create_access_token(uid, role="user", username=username)
    return {
        "access_token": token,
        "token_type": "bearer",
        "using_default_password": False,
        "user": {
            "id": uid,
            "username": username,
            "display_name": display_name,
            "role": "user",
        },
    }


@router.get("/me")
async def me(user: dict = Depends(require_auth)) -> dict:
    return {
        "id": user["user_id"],
        "user_id": user["user_id"],
        "username": user["username"],
        "display_name": user["display_name"],
        "role": user["role"],
        "using_default_password": (
            is_using_default_password() if user["role"] == "admin" else False
        ),
    }


@router.post("/change-password")
async def change_password(
    body: ChangePasswordRequest,
    user: dict = Depends(require_auth),
) -> dict:
    uid = user["user_id"]
    if uid == config.DEFAULT_ADMIN_USER_ID:
        if not verify_admin_password(body.current_password):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="当前口令不正确",
            )
        set_admin_password(body.new_password)
        return {"ok": True, "using_default_password": False}

    db_user = get_user_by_id(uid)
    if db_user is None or not verify_password_hash(
        body.current_password, db_user["password_hash"]
    ):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="当前口令不正确",
        )
    set_user_password(uid, body.new_password)
    return {"ok": True, "using_default_password": False}


@router.get("/invites")
async def list_invites(_admin: dict = Depends(require_admin)) -> dict:
    with get_conn() as conn:
        rows = conn.execute(
            """
            SELECT id, code, label, max_uses, used_count, expires_at, enabled, created_at
            FROM invite_codes
            ORDER BY created_at DESC
            """
        ).fetchall()
    return {"invites": [_serialize_invite(row) for row in rows]}


@router.post("/invites")
async def create_invite(
    body: InviteCreateRequest,
    admin: dict = Depends(require_admin),
) -> dict:
    now_dt = config.now_cst()
    now_iso = now_dt.isoformat(timespec="seconds")
    expires_at = (
        (now_dt + timedelta(days=body.expires_days)).isoformat(timespec="seconds")
        if body.expires_days is not None
        else None
    )
    invite_id = new_id("inv")
    label = body.label.strip()[:80]
    with get_conn() as conn:
        code = ""
        for _ in range(8):
            candidate = _generate_invite_code()
            exists = conn.execute(
                "SELECT 1 FROM invite_codes WHERE code = ?",
                (candidate,),
            ).fetchone()
            if exists is None:
                code = candidate
                break
        if not code:
            raise HTTPException(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                detail="生成邀请码失败，请重试",
            )
        conn.execute(
            """
            INSERT INTO invite_codes
            (id, code, label, created_by, max_uses, used_count, expires_at, enabled, created_at)
            VALUES (?, ?, ?, ?, ?, 0, ?, 1, ?)
            """,
            (invite_id, code, label, admin["user_id"], body.max_uses, expires_at, now_iso),
        )
        row = conn.execute(
            """
            SELECT id, code, label, max_uses, used_count, expires_at, enabled, created_at
            FROM invite_codes
            WHERE id = ?
            """,
            (invite_id,),
        ).fetchone()
    return _serialize_invite(row)


@router.delete("/invites/{invite_id}")
async def delete_invite(
    invite_id: str,
    _admin: dict = Depends(require_admin),
) -> dict:
    with get_conn() as conn:
        cur = conn.execute(
            "UPDATE invite_codes SET enabled = 0 WHERE id = ?",
            (invite_id,),
        )
        if cur.rowcount == 0:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="邀请码不存在",
            )
    return {"ok": True}


@router.get("/users")
async def list_users(_admin: dict = Depends(require_admin)) -> dict:
    today = config.now_cst().strftime("%Y-%m-%d")
    with get_conn() as conn:
        rows = conn.execute(
            """
            SELECT u.id, u.username, u.display_name, u.role, u.enabled,
                   u.created_at, u.last_login_at,
                   COALESCE(t.today_tokens, 0) AS today_tokens
            FROM users u
            LEFT JOIN (
                SELECT user_id, SUM(input_tokens + output_tokens) AS today_tokens
                FROM token_usage_daily
                WHERE date_cst = ?
                GROUP BY user_id
            ) t ON t.user_id = u.id
            ORDER BY u.created_at ASC
            """,
            (today,),
        ).fetchall()
    return {"users": [_serialize_managed_user(row) for row in rows]}


@router.patch("/users/{target_user_id}")
async def update_user(
    target_user_id: str,
    body: UserUpdateRequest,
    admin: dict = Depends(require_admin),
) -> dict:
    try:
        uid = config.validate_user_id(target_user_id)
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="用户不存在",
        ) from exc
    if not body.enabled and (
        uid == admin["user_id"] or uid == config.DEFAULT_ADMIN_USER_ID
    ):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="不能禁用管理员或当前登录账户",
        )

    today = config.now_cst().strftime("%Y-%m-%d")
    with get_conn() as conn:
        cur = conn.execute(
            "UPDATE users SET enabled = ?, updated_at = ? WHERE id = ?",
            (1 if body.enabled else 0, config.now_cst_iso(), uid),
        )
        if cur.rowcount == 0:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="用户不存在",
            )
        row = conn.execute(
            """
            SELECT u.id, u.username, u.display_name, u.role, u.enabled,
                   u.created_at, u.last_login_at,
                   COALESCE(t.today_tokens, 0) AS today_tokens
            FROM users u
            LEFT JOIN (
                SELECT user_id, SUM(input_tokens + output_tokens) AS today_tokens
                FROM token_usage_daily
                WHERE date_cst = ?
                GROUP BY user_id
            ) t ON t.user_id = u.id
            WHERE u.id = ?
            """,
            (today, uid),
        ).fetchone()
    if not body.enabled:
        await disconnect_active_session(user_id=uid)
    return _serialize_managed_user(row)
