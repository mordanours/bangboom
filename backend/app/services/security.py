from __future__ import annotations

import base64
import hashlib
import hmac
import os
import secrets
import time
from collections import defaultdict, deque
from datetime import datetime, timedelta, timezone
from pathlib import Path

import jwt
from cryptography.fernet import Fernet, InvalidToken
from fastapi import Depends, HTTPException, Request, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from app import config
from app.db.database import get_setting, set_setting

_bearer = HTTPBearer(auto_error=False)
_failed_attempts: dict[str, deque[float]] = defaultdict(deque)
_RATE_WINDOW_SECONDS = 15 * 60
_MAX_FAILED_ATTEMPTS = 5
_JWT_EXPIRE_DAYS = 30


def _is_placeholder(val: str | None) -> bool:
    if not val:
        return True
    upper = val.strip().upper()
    return upper == "" or upper.startswith("CHANGE_ME")


def _try_write_secret_file(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass


def get_fernet() -> Fernet:
    env_key = os.getenv("FERNET_KEY", "").strip()
    if not _is_placeholder(env_key):
        try:
            return Fernet(env_key.encode("utf-8"))
        except Exception:
            # Derive a valid Fernet key deterministically if user provided arbitrary passphrase.
            digest = hashlib.sha256(env_key.encode("utf-8")).digest()
            return Fernet(base64.urlsafe_b64encode(digest))

    key_file = config.DB_DIR / ".fernet_key"
    if key_file.exists():
        stored = key_file.read_text(encoding="utf-8").strip()
        if stored:
            return Fernet(stored.encode("utf-8"))

    generated = Fernet.generate_key().decode("utf-8")
    _try_write_secret_file(key_file, generated)
    return Fernet(generated.encode("utf-8"))


def encrypt_secret(plain: str) -> str:
    if not plain:
        return ""
    return get_fernet().encrypt(plain.encode("utf-8")).decode("utf-8")


def decrypt_secret(token: str) -> str:
    if not token:
        return ""
    try:
        return get_fernet().decrypt(token.encode("utf-8")).decode("utf-8")
    except InvalidToken:
        return ""


def mask_secret(plain: str) -> str:
    if not plain:
        return ""
    if len(plain) <= 8:
        return "****"
    return f"{plain[:3]}****{plain[-4:]}"


def get_jwt_secret() -> str:
    env_secret = os.getenv("JWT_SECRET", "").strip()
    if not _is_placeholder(env_secret):
        return env_secret

    secret_file = config.DB_DIR / ".jwt_secret"
    if secret_file.exists():
        stored = secret_file.read_text(encoding="utf-8").strip()
        if len(stored) >= 32:
            return stored

    generated = secrets.token_hex(32)
    _try_write_secret_file(secret_file, generated)
    return generated


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, 120_000)
    return f"{salt.hex()}${dk.hex()}"


def verify_password_hash(password: str, stored_hash: str) -> bool:
    try:
        salt_hex, hash_hex = stored_hash.split("$", 1)
        salt = bytes.fromhex(salt_hex)
        expected = bytes.fromhex(hash_hex)
    except ValueError:
        return False
    actual = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, 120_000)
    return hmac.compare_digest(actual, expected)


def is_using_default_password() -> bool:
    if get_setting("admin_password_hash", ""):
        return False
    env_pw = os.getenv("ADMIN_PASSWORD", "").strip() or os.getenv("INVITE_CODE", "").strip()
    return _is_placeholder(env_pw)


def verify_admin_password(password: str) -> bool:
    if not password:
        return False
    stored_hash = get_setting("admin_password_hash", "")
    if stored_hash:
        return verify_password_hash(password, stored_hash)
    env_pw = os.getenv("ADMIN_PASSWORD", "").strip() or os.getenv("INVITE_CODE", "").strip()
    target = env_pw if not _is_placeholder(env_pw) else config.DEFAULT_DEV_PASSWORD
    return hmac.compare_digest(password.encode("utf-8"), target.encode("utf-8"))


def set_admin_password(new_password: str) -> None:
    set_setting("admin_password_hash", hash_password(new_password))


def create_access_token(subject: str = "admin") -> str:
    now = datetime.now(timezone.utc)
    payload = {
        "sub": subject,
        "iat": int(now.timestamp()),
        "exp": int((now + timedelta(days=_JWT_EXPIRE_DAYS)).timestamp()),
    }
    return jwt.encode(payload, get_jwt_secret(), algorithm="HS256")


def decode_access_token(token: str) -> dict:
    try:
        return jwt.decode(token, get_jwt_secret(), algorithms=["HS256"])
    except jwt.PyJWTError as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="登录已过期或无效，请重新登录",
        ) from exc


def get_client_ip(request: Request) -> str:
    forwarded = request.headers.get("X-Real-IP") or request.headers.get("X-Forwarded-For", "")
    if forwarded:
        return forwarded.split(",")[0].strip()
    return request.client.host if request.client else "unknown"


def _prune_attempts(ip: str, now_ts: float) -> deque[float]:
    dq = _failed_attempts[ip]
    cutoff = now_ts - _RATE_WINDOW_SECONDS
    while dq and dq[0] < cutoff:
        dq.popleft()
    return dq


def check_login_rate_limit(ip: str) -> None:
    now_ts = time.monotonic()
    dq = _prune_attempts(ip, now_ts)
    if len(dq) >= _MAX_FAILED_ATTEMPTS:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="失败次数过多，该 IP 已被临时锁定 15 分钟",
        )


def record_login_failure(ip: str) -> int:
    now_ts = time.monotonic()
    dq = _prune_attempts(ip, now_ts)
    dq.append(now_ts)
    return len(dq)


def clear_login_failures(ip: str) -> None:
    _failed_attempts.pop(ip, None)


def reset_rate_limiter() -> None:
    _failed_attempts.clear()


async def require_auth(
    credentials: HTTPAuthorizationCredentials | None = Depends(_bearer),
) -> dict:
    if credentials is None or credentials.scheme.lower() != "bearer":
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="需要管理员登录认证",
        )
    return decode_access_token(credentials.credentials)
