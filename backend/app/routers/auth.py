from __future__ import annotations

import re
import secrets
import sqlite3
from datetime import datetime, timedelta

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status

from app import config
from app.db.database import get_conn, new_id, provision_user_defaults
from app.models.schemas import (
    ChangePasswordRequest,
    InviteCreateRequest,
    LoginRequest,
    RegisterRequest,
    UserUpdateRequest,
)
from app.services.llm_router import get_user_quota_status
from app.services.pc_bridge import disconnect_active_session
from app.services.quota_pricing import DEFAULT_USER_QUOTA_CNY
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
    expiry = config.evaluate_access_expiry(
        row.get("access_expires_at"),
        role=row["role"],
    )
    return {
        "id": row["id"],
        "username": row["username"],
        "display_name": row.get("display_name") or row["username"],
        "role": row["role"],
        "access_expires_at": expiry["access_expires_at"],
        "access_expired": expiry["access_expired"],
        "access_remaining_days": expiry["access_remaining_days"],
    }


def _generate_invite_code() -> str:
    part1 = "".join(secrets.choice(_INVITE_ALPHABET) for _ in range(4))
    part2 = "".join(secrets.choice(_INVITE_ALPHABET) for _ in range(4))
    return f"BB-{part1}-{part2}"


def _serialize_invite(row: sqlite3.Row) -> dict:
    raw_access_days = row["access_days"]
    return {
        "id": row["id"],
        "code": row["code"],
        "label": row["label"],
        "max_uses": int(row["max_uses"]),
        "used_count": int(row["used_count"]),
        "expires_at": row["expires_at"],
        "access_days": int(raw_access_days) if raw_access_days is not None else None,
        "enabled": bool(row["enabled"]),
        "created_at": row["created_at"],
    }


def _compute_initial_access_expires_at(
    invite_row: sqlite3.Row,
    now_dt: datetime,
) -> str | None:
    """Compute initial users.access_expires_at on registration (Beijing calendar-day semantics).

    1) Invite has access_days -> Beijing registration date + access_days days (valid through that day).
    2) access_days is NULL but invite has expires_at (e.g. legacy invite) -> inherit expires_at date.
    3) Both NULL -> None (permanent).
    """
    raw_access_days = invite_row["access_days"]
    if raw_access_days is not None:
        days = int(raw_access_days)
        if days > 0:
            reg_date = now_dt.astimezone(config.CST).date()
            target_date = reg_date + timedelta(days=days)
            return config.normalize_access_expires_at(target_date.isoformat())
    raw_expires_at = invite_row["expires_at"]
    if raw_expires_at and str(raw_expires_at).strip():
        return config.normalize_access_expires_at(str(raw_expires_at))
    return None


def _serialize_managed_user(row: sqlite3.Row) -> dict:
    role = row["role"]
    raw_quota = row["quota_cny"]
    unlimited = role == "admin" or raw_quota is None
    quota_cny = None if unlimited else round(float(raw_quota), 4)
    used_cny = round(float(row["used_cny"] or 0.0), 6)
    remaining_cny = None if unlimited else max(0.0, round(quota_cny - used_cny, 6))
    exceeded = (not unlimited) and (used_cny >= quota_cny)
    expiry = config.evaluate_access_expiry(row["access_expires_at"], role=role)
    return {
        "id": row["id"],
        "username": row["username"],
        "display_name": row["display_name"],
        "role": role,
        "enabled": bool(row["enabled"]),
        "created_at": row["created_at"],
        "last_login_at": row["last_login_at"],
        "today_tokens": int(row["today_tokens"] or 0),
        "quota_cny": quota_cny,
        "used_cny": used_cny,
        "remaining_cny": remaining_cny,
        "unlimited": unlimited,
        "exceeded": exceeded,
        "quota_reset_at": row["quota_reset_at"],
        "access_expires_at": expiry["access_expires_at"],
        "access_expired": expiry["access_expired"],
        "access_remaining_days": expiry["access_remaining_days"],
        "total_calls": int(row["total_calls"] or 0),
        "total_tokens": int(row["total_tokens"] or 0),
        "today_cost_cny": round(float(row["today_cost_cny"] or 0.0), 6),
        "lifetime_cost_cny": round(float(row["lifetime_cost_cny"] or 0.0), 6),
        "has_own_api_key": bool(row["own_key_count"] or 0),
    }


def _query_managed_users(
    conn: sqlite3.Connection,
    today: str,
    target_user_id: str | None = None,
) -> list[sqlite3.Row]:
    where_clause = "WHERE u.id = ?" if target_user_id else ""
    params: tuple = (today, today, target_user_id) if target_user_id else (today, today)
    return conn.execute(
        f"""
        SELECT u.id, u.username, u.display_name, u.role, u.enabled,
               u.quota_cny, u.used_cny, u.quota_reset_at, u.access_expires_at,
               u.created_at, u.last_login_at,
               COALESCE(t.today_tokens, 0) AS today_tokens,
               COALESCE(ul.total_calls, 0) AS total_calls,
               COALESCE(ul.total_tokens, 0) AS total_tokens,
               COALESCE(ul.lifetime_cost_cny, 0.0) AS lifetime_cost_cny,
               COALESCE(ul_today.today_cost_cny, 0.0) AS today_cost_cny,
               COALESCE(pk.own_key_count, 0) AS own_key_count
        FROM users u
        LEFT JOIN (
            SELECT user_id, SUM(input_tokens + output_tokens) AS today_tokens
            FROM token_usage_daily
            WHERE date_cst = ?
            GROUP BY user_id
        ) t ON t.user_id = u.id
        LEFT JOIN (
            SELECT user_id,
                   COUNT(*) AS total_calls,
                   SUM(tokens) AS total_tokens,
                   SUM(cost_cny) AS lifetime_cost_cny
            FROM usage_log
            GROUP BY user_id
        ) ul ON ul.user_id = u.id
        LEFT JOIN (
            SELECT user_id, SUM(cost_cny) AS today_cost_cny
            FROM usage_log
            WHERE SUBSTR(created_at, 1, 10) = ?
            GROUP BY user_id
        ) ul_today ON ul_today.user_id = u.id
        LEFT JOIN (
            SELECT user_id, COUNT(*) AS own_key_count
            FROM llm_providers
            WHERE enabled = 1 AND api_key_enc != ''
            GROUP BY user_id
        ) pk ON pk.user_id = u.id
        {where_clause}
        ORDER BY u.created_at ASC
        """,
        params,
    ).fetchall()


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
            SELECT id, max_uses, used_count, expires_at, access_days, enabled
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

        initial_access_expires_at = _compute_initial_access_expires_at(invite_row, now_dt)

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
                 quota_cny, used_cny, access_expires_at, created_at, updated_at, last_login_at)
                VALUES (?, ?, ?, ?, 'user', 1, ?, 0.0, ?, ?, ?, ?)
                """,
                (
                    uid,
                    username,
                    display_name,
                    pw_hash,
                    DEFAULT_USER_QUOTA_CNY,
                    initial_access_expires_at,
                    now_iso,
                    now_iso,
                    now_iso,
                ),
            )
        except sqlite3.IntegrityError as exc:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="该用户名已被注册",
            ) from exc

    provision_user_defaults(uid)
    clear_login_failures(ip)
    token = create_access_token(uid, role="user", username=username)
    expiry = config.evaluate_access_expiry(initial_access_expires_at, role="user", now=now_dt)
    return {
        "access_token": token,
        "token_type": "bearer",
        "using_default_password": False,
        "user": {
            "id": uid,
            "username": username,
            "display_name": display_name,
            "role": "user",
            "access_expires_at": expiry["access_expires_at"],
            "access_expired": expiry["access_expired"],
            "access_remaining_days": expiry["access_remaining_days"],
        },
    }


@router.get("/me")
async def me(user: dict = Depends(require_auth)) -> dict:
    expiry = config.evaluate_access_expiry(
        user.get("access_expires_at"),
        role=user["role"],
    )
    return {
        "id": user["user_id"],
        "user_id": user["user_id"],
        "username": user["username"],
        "display_name": user["display_name"],
        "role": user["role"],
        "using_default_password": (
            is_using_default_password() if user["role"] == "admin" else False
        ),
        "access_expires_at": expiry["access_expires_at"],
        "access_expired": expiry["access_expired"],
        "access_remaining_days": expiry["access_remaining_days"],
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
            SELECT id, code, label, max_uses, used_count, expires_at, access_days, enabled, created_at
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
    access_days = int(body.access_days) if body.access_days is not None else None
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
            (id, code, label, created_by, max_uses, used_count, expires_at, access_days, enabled, created_at)
            VALUES (?, ?, ?, ?, ?, 0, ?, ?, 1, ?)
            """,
            (invite_id, code, label, admin["user_id"], body.max_uses, expires_at, access_days, now_iso),
        )
        row = conn.execute(
            """
            SELECT id, code, label, max_uses, used_count, expires_at, access_days, enabled, created_at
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
        rows = _query_managed_users(conn, today)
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
    if body.enabled is False and (
        uid == admin["user_id"] or uid == config.DEFAULT_ADMIN_USER_ID
    ):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="不能禁用管理员或当前登录账户",
        )

    today = config.now_cst().strftime("%Y-%m-%d")
    now_iso = config.now_cst_iso()
    fields = getattr(body, "model_fields_set", getattr(body, "__fields_set__", set()))
    with get_conn() as conn:
        existing = conn.execute(
            """
            SELECT id, role, enabled, quota_cny, used_cny, quota_reset_at, access_expires_at
            FROM users
            WHERE id = ?
            """,
            (uid,),
        ).fetchone()
        if existing is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="用户不存在",
            )

        next_enabled = int(existing["enabled"]) if body.enabled is None else (1 if body.enabled else 0)
        next_quota = existing["quota_cny"]
        if existing["role"] == "admin":
            next_quota = None
        elif body.unlimited_quota is True:
            next_quota = None
        elif body.quota_cny is not None:
            next_quota = round(float(body.quota_cny), 4)
        elif body.unlimited_quota is False and next_quota is None:
            next_quota = DEFAULT_USER_QUOTA_CNY

        next_used = 0.0 if body.reset_usage else float(existing["used_cny"] or 0.0)
        next_reset_at = now_iso if body.reset_usage else existing["quota_reset_at"]

        next_access_expires_at = existing["access_expires_at"]
        if existing["role"] == "admin" or uid == config.DEFAULT_ADMIN_USER_ID:
            if "access_expires_at" in fields:
                raw_exp = body.access_expires_at
                if raw_exp is not None and str(raw_exp).strip():
                    raise HTTPException(
                        status_code=status.HTTP_400_BAD_REQUEST,
                        detail="管理员账号不允许设置到期日",
                    )
            next_access_expires_at = None
        elif "access_expires_at" in fields:
            try:
                next_access_expires_at = config.normalize_access_expires_at(body.access_expires_at)
            except ValueError as exc:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="到期日期格式无效，请使用 YYYY-MM-DD 格式",
                ) from exc

        conn.execute(
            """
            UPDATE users
            SET enabled = ?, quota_cny = ?, used_cny = ?, quota_reset_at = ?,
                access_expires_at = ?, updated_at = ?
            WHERE id = ?
            """,
            (
                next_enabled,
                next_quota,
                next_used,
                next_reset_at,
                next_access_expires_at,
                now_iso,
                uid,
            ),
        )
        rows = _query_managed_users(conn, today, target_user_id=uid)
    if body.enabled is False:
        await disconnect_active_session(user_id=uid)
    return _serialize_managed_user(rows[0])


@router.post("/users/{target_user_id}/reset-usage")
async def reset_user_usage(
    target_user_id: str,
    _admin: dict = Depends(require_admin),
) -> dict:
    try:
        uid = config.validate_user_id(target_user_id)
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="用户不存在",
        ) from exc

    today = config.now_cst().strftime("%Y-%m-%d")
    now_iso = config.now_cst_iso()
    with get_conn() as conn:
        cur = conn.execute(
            "UPDATE users SET used_cny = 0.0, quota_reset_at = ?, updated_at = ? WHERE id = ?",
            (now_iso, now_iso, uid),
        )
        if cur.rowcount == 0:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="用户不存在",
            )
        rows = _query_managed_users(conn, today, target_user_id=uid)
    return _serialize_managed_user(rows[0])


@router.get("/users/{target_user_id}/usage")
async def get_user_usage_logs(
    target_user_id: str,
    limit: int = Query(default=50, ge=1, le=200),
    _admin: dict = Depends(require_admin),
) -> dict:
    try:
        uid = config.validate_user_id(target_user_id)
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="用户不存在",
        ) from exc
    with get_conn() as conn:
        user_exists = conn.execute("SELECT id FROM users WHERE id = ?", (uid,)).fetchone()
        if not user_exists:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="用户不存在",
            )
        rows = conn.execute(
            """
            SELECT id, user_id, provider_id, is_shared, model, pricing_tier, fallback_used,
                   is_peak, prompt_tokens, prompt_cache_hit_tokens, completion_tokens,
                   tokens, cost_usd, cost_cny, created_at
            FROM usage_log
            WHERE user_id = ?
            ORDER BY created_at DESC
            LIMIT ?
            """,
            (uid, limit),
        ).fetchall()
    return {
        "user_id": uid,
        "quota": get_user_quota_status(user_id=uid),
        "logs": [
            {
                "id": r["id"],
                "user_id": r["user_id"],
                "provider_id": r["provider_id"],
                "is_shared": bool(r["is_shared"]),
                "model": r["model"],
                "pricing_tier": r["pricing_tier"],
                "fallback_used": bool(r["fallback_used"]),
                "is_peak": bool(r["is_peak"]),
                "prompt_tokens": int(r["prompt_tokens"] or 0),
                "prompt_cache_hit_tokens": int(r["prompt_cache_hit_tokens"] or 0),
                "completion_tokens": int(r["completion_tokens"] or 0),
                "tokens": int(r["tokens"] or 0),
                "cost_usd": round(float(r["cost_usd"] or 0.0), 8),
                "cost_cny": round(float(r["cost_cny"] or 0.0), 6),
                "created_at": r["created_at"],
            }
            for r in rows
        ],
    }
