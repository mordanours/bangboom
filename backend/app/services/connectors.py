from __future__ import annotations

import base64
import copy
import hashlib
import json
import re
import secrets
from datetime import timedelta
from typing import Any, Iterable
from urllib.parse import quote, urlencode, urljoin, urlparse

import httpx

from app import config
from app.db.database import get_conn, new_id
from app.services.security import decrypt_secret, encrypt_secret, mask_secret
from app.services.web_research import (
    SSRFBlockedError,
    validate_public_http_url,
    validate_public_http_url_async,
)

NOTION_VERSION = "2022-06-28"
GITHUB_API_VERSION = "2022-11-28"
OAUTH_STATE_TTL_MINUTES = 10
MAX_ACTION_RESPONSE_CHARS = 8000
MAX_REDIRECTS = 3

_WRITE_ACTION_PREFIXES = (
    "create_",
    "update_",
    "delete_",
    "send_",
    "post_",
    "write_",
    "put_",
    "patch_",
    "remove_",
    "archive_",
    "close_",
    "merge_",
)

_FORBIDDEN_META_KEYS = {
    "access_token",
    "refresh_token",
    "client_secret",
    "app_secret",
    "api_token",
    "code_verifier",
    "token",
    "authorization",
    "password",
}

_SAFE_PATH_SEGMENT_RE = re.compile(r"^[A-Za-z0-9._-]+$")
_SAFE_UUID_RE = re.compile(r"^[A-Za-z0-9-]+$")
_TOKEN_SCRUB_PATTERNS = (
    re.compile(r"\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9_]{8,}\b"),
    re.compile(r"\bgithub_pat_[A-Za-z0-9_]{8,}\b"),
    re.compile(r"\b(?:ntn|secret)_[A-Za-z0-9_-]{8,}\b"),
    re.compile(r"(?i)\bBearer\s+[A-Za-z0-9._~+/=-]{8,}"),
)

_CONNECTOR_CATALOG: list[dict[str, Any]] = [
    {
        "provider": "github",
        "name": "GitHub",
        "auth_kinds": ["api_token", "oauth2_pkce"],
        "description": "访问仓库、搜索 Issue、查看通知与创建 Issue（支持 PAT 或 OAuth 2.1 PKCE）",
        "default_base_url": "https://api.github.com",
        "default_scopes": ["read:user", "repo", "notifications"],
        "read_actions": ["whoami", "list_repos", "search_issues", "list_notifications"],
        "write_actions": ["create_issue"],
        "token_help_url": "https://github.com/settings/tokens",
    },
    {
        "provider": "notion",
        "name": "Notion",
        "auth_kinds": ["api_token", "oauth2_pkce"],
        "description": "搜索与阅读 Notion 页面、创建新页面（支持 Internal Integration Token 或 OAuth）",
        "default_base_url": "https://api.notion.com",
        "default_scopes": [],
        "read_actions": ["whoami", "search", "read_page"],
        "write_actions": ["create_page"],
        "token_help_url": "https://www.notion.so/profile/integrations",
    },
    {
        "provider": "feishu",
        "name": "飞书 / Feishu",
        "auth_kinds": ["api_token"],
        "description": "读取任务清单与发送消息（支持 App ID / App Secret 自动换取 tenant_access_token 或直接填入 Bearer Token）",
        "default_base_url": "https://open.feishu.cn",
        "default_scopes": [],
        "read_actions": ["whoami", "list_tasks"],
        "write_actions": ["send_message"],
        "token_help_url": "https://open.feishu.cn/app",
    },
    {
        "provider": "generic_oauth2",
        "name": "通用 OAuth 2.1 (PKCE)",
        "auth_kinds": ["oauth2_pkce"],
        "description": "面向未来 SaaS / MCP 服务的通用 OAuth 2.1 PKCE (S256) + RFC 8707 resource 连接器",
        "default_base_url": "",
        "default_scopes": [],
        "read_actions": ["whoami"],
        "write_actions": [],
        "token_help_url": "https://datatracker.ietf.org/doc/html/rfc7636",
    },
]

_CATALOG_BY_PROVIDER: dict[str, dict[str, Any]] = {
    item["provider"]: item for item in _CONNECTOR_CATALOG
}

_BUILTIN_OAUTH_ENDPOINTS: dict[str, dict[str, str]] = {
    "github": {
        "authorize_url": "https://github.com/login/oauth/authorize",
        "token_url": "https://github.com/login/oauth/access_token",
    },
    "notion": {
        "authorize_url": "https://api.notion.com/v1/oauth/authorize",
        "token_url": "https://api.notion.com/v1/oauth/token",
    },
}

_BUILTIN_TRUSTED_HOSTS: dict[str, set[str]] = {
    "github": {"api.github.com", "github.com"},
    "notion": {"api.notion.com"},
    "feishu": {"open.feishu.cn"},
    "generic_oauth2": set(),
}


def get_connector_catalog() -> list[dict[str, Any]]:
    """Return a deep copy of the built-in cloud connector catalog."""
    return copy.deepcopy(_CONNECTOR_CATALOG)


def _is_builtin_https_url(provider: str, url: str) -> bool:
    allowed_hosts = _BUILTIN_TRUSTED_HOSTS.get(provider, set())
    if not allowed_hosts or not url:
        return False
    parsed = urlparse(url.strip())
    if parsed.scheme != "https":
        return False
    if parsed.username or parsed.password:
        return False
    if parsed.port not in (None, 443):
        return False
    hostname = (parsed.hostname or "").lower()
    return hostname in allowed_hosts


def _validate_target_url_sync(provider: str, url: str) -> str:
    cleaned = (url or "").strip().rstrip("/")
    if not cleaned:
        raise ValueError("URL 不能为空")
    if _is_builtin_https_url(provider, cleaned):
        return cleaned
    return validate_public_http_url(cleaned).rstrip("/")


async def validate_connector_url_async(provider: str, url: str) -> str:
    """Validate a connector endpoint URL against SSRF (skips DNS only for exact built-in HTTPS hosts)."""
    cleaned = (url or "").strip()
    if not cleaned:
        raise ValueError("URL 不能为空")
    if _is_builtin_https_url(provider, cleaned):
        return cleaned
    return await validate_public_http_url_async(cleaned)


def _validate_redirect_uri(redirect_uri: str) -> str:
    cleaned = (redirect_uri or "").strip()
    parsed = urlparse(cleaned)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise ValueError("OAuth redirect_uri 必须是有效的 http/https 地址")
    return cleaned


def _parse_json_list(raw: str | None) -> list[str]:
    if not raw:
        return []
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError:
        return []
    if not isinstance(parsed, list):
        return []
    return [str(item).strip() for item in parsed if str(item).strip()]


def _parse_json_dict(raw: str | None) -> dict[str, Any]:
    if not raw:
        return {}
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError:
        return {}
    return parsed if isinstance(parsed, dict) else {}


def _sanitize_meta(meta: dict[str, Any] | None) -> dict[str, Any]:
    if not isinstance(meta, dict):
        return {}
    cleaned: dict[str, Any] = {}
    for key, value in meta.items():
        key_str = str(key).strip()
        if not key_str or key_str.lower() in _FORBIDDEN_META_KEYS:
            continue
        cleaned[key_str] = value
    return cleaned


def scrub_secrets(text: str, extra_secrets: Iterable[str] = ()) -> str:
    """Scrub raw tokens, client secrets, and bearer headers from error/log strings."""
    if not text:
        return ""
    scrubbed = str(text)
    for sec in extra_secrets:
        if not sec or len(sec) < 4:
            continue
        scrubbed = scrubbed.replace(sec, "[REDACTED]")
        encoded = quote(sec, safe="")
        if encoded and encoded != sec:
            scrubbed = scrubbed.replace(encoded, "[REDACTED]")
    for pattern in _TOKEN_SCRUB_PATTERNS:
        scrubbed = pattern.sub("[REDACTED]", scrubbed)
    return scrubbed


def _truncate_payload(data: Any, max_chars: int = MAX_ACTION_RESPONSE_CHARS) -> tuple[Any, bool, int]:
    try:
        serialized = json.dumps(data, ensure_ascii=False)
    except TypeError:
        serialized = str(data)
        data = serialized
    total = len(serialized)
    if total <= max_chars:
        return data, False, total
    return (
        {
            "preview": serialized[:max_chars],
            "truncated": True,
            "total_chars": total,
        },
        True,
        total,
    )


def _serialize_masked(row: dict[str, Any]) -> dict[str, Any]:
    access_plain = decrypt_secret(row.get("access_token_enc", ""))
    refresh_plain = decrypt_secret(row.get("refresh_token_enc", ""))
    client_secret_plain = decrypt_secret(row.get("client_secret_enc", ""))
    account_meta = _sanitize_meta(_parse_json_dict(row.get("account_meta_json")))
    return {
        "id": row["id"],
        "provider": row["provider"],
        "label": row["label"],
        "auth_kind": row["auth_kind"],
        "base_url": row.get("base_url", ""),
        "client_id": row.get("client_id", ""),
        "token_expires_at": row.get("token_expires_at"),
        "scopes": _parse_json_list(row.get("scopes_json")),
        "status": row["status"],
        "account_meta": account_meta,
        "space_id": row.get("space_id"),
        "has_access_token": bool(access_plain),
        "token_masked": mask_secret(access_plain),
        "has_refresh_token": bool(refresh_plain),
        "has_client_secret": bool(client_secret_plain),
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
    }


def _resolve_uid(user_id: str | None = None) -> str:
    return config.validate_user_id(user_id) if user_id else config.get_current_user_id()


def _get_connector_row(connector_id: str, user_id: str | None = None) -> dict[str, Any] | None:
    uid = _resolve_uid(user_id)
    with get_conn() as conn:
        row = conn.execute(
            "SELECT * FROM connectors WHERE id = ? AND user_id = ?",
            (connector_id, uid),
        ).fetchone()
    return dict(row) if row else None


def list_connectors_masked(
    space_id: str | None = None,
    *,
    user_id: str | None = None,
) -> list[dict[str, Any]]:
    """List connectors scoped strictly to the owning user with all tokens and secrets masked."""
    uid = _resolve_uid(user_id)
    clean_space = (space_id or "").strip() or None
    if clean_space == "main":
        clean_space = None
    with get_conn() as conn:
        if clean_space is not None:
            rows = conn.execute(
                """
                SELECT * FROM connectors
                WHERE user_id = ? AND space_id = ?
                ORDER BY updated_at DESC, created_at DESC
                """,
                (uid, clean_space),
            ).fetchall()
        else:
            rows = conn.execute(
                """
                SELECT * FROM connectors
                WHERE user_id = ?
                ORDER BY updated_at DESC, created_at DESC
                """,
                (uid,),
            ).fetchall()
    return [_serialize_masked(dict(r)) for r in rows]


def get_connector_masked(connector_id: str, *, user_id: str | None = None) -> dict[str, Any] | None:
    """Return a single masked connector record owned by the user, or None if not found."""
    row = _get_connector_row(connector_id, user_id=user_id)
    return _serialize_masked(row) if row else None


def is_write_action(provider: str, action: str) -> bool:
    """Return True for mutating or unknown connector actions (fail-closed)."""
    act = (action or "").strip().lower()
    if not act:
        return True
    if act.startswith(_WRITE_ACTION_PREFIXES):
        return True
    prov = (provider or "").strip().lower()
    spec = _CATALOG_BY_PROVIDER.get(prov)
    if not spec:
        return True
    if act in {item.lower() for item in spec.get("write_actions", [])}:
        return True
    if act in {item.lower() for item in spec.get("read_actions", [])}:
        return False
    return True


def create_connector(
    provider: str,
    label: str,
    auth_kind: str,
    *,
    base_url: str = "",
    api_token: str = "",
    app_id: str = "",
    app_secret: str = "",
    client_id: str = "",
    client_secret: str = "",
    scopes: list[str] | None = None,
    space_id: str | None = None,
    account_meta: dict[str, Any] | None = None,
    user_id: str | None = None,
    _urls_validated: bool = False,
) -> dict[str, Any]:
    """Create a cloud connector with encrypted secrets and return only masked fields."""
    clean_provider = (provider or "").strip().lower()
    spec = _CATALOG_BY_PROVIDER.get(clean_provider)
    if not spec:
        raise ValueError(f"不支持的连接器类型: {provider}")

    clean_label = (label or "").strip()
    if not clean_label:
        raise ValueError("连接器名称（label）不能为空")
    if len(clean_label) > 120:
        raise ValueError("连接器名称过长（最多 120 字符）")

    clean_auth_kind = (auth_kind or "").strip().lower()
    if clean_auth_kind not in spec["auth_kinds"]:
        raise ValueError(f"{clean_provider} 不支持认证方式: {clean_auth_kind}")

    clean_base = (base_url or "").strip().rstrip("/") or spec["default_base_url"]
    if clean_base and not _urls_validated:
        clean_base = _validate_target_url_sync(clean_provider, clean_base)

    clean_meta = _sanitize_meta(account_meta)
    for meta_url_key in ("authorize_url", "token_url", "userinfo_url", "resource"):
        raw_url = str(clean_meta.get(meta_url_key) or "").strip()
        if raw_url:
            if not _urls_validated:
                clean_meta[meta_url_key] = _validate_target_url_sync(clean_provider, raw_url)
            else:
                clean_meta[meta_url_key] = raw_url

    clean_api_token = (api_token or "").strip()
    clean_client_id = (client_id or "").strip() or (app_id or "").strip()
    clean_client_secret = (client_secret or "").strip() or (app_secret or "").strip()

    if clean_auth_kind == "api_token":
        if clean_provider == "feishu":
            if not clean_api_token and not (clean_client_id and clean_client_secret):
                raise ValueError("飞书连接器需要填写 Bearer Token 或 App ID + App Secret")
        else:
            if not clean_api_token:
                raise ValueError("API Token 不能为空")
        status = "connected"
    else:
        if clean_api_token:
            status = "connected"
        else:
            status = "pending_oauth"
            if not clean_client_id:
                raise ValueError("OAuth 2.1 PKCE 连接器需要填写 client_id")

    clean_scopes = (
        [str(s).strip() for s in scopes if str(s).strip()]
        if scopes is not None
        else list(spec["default_scopes"])
    )

    target_space = (space_id or "").strip() or None
    if target_space == "main":
        target_space = None

    now = config.now_cst_iso()
    connector_id = new_id("conn")

    access_token_enc = encrypt_secret(clean_api_token) if clean_api_token else ""
    client_secret_enc = encrypt_secret(clean_client_secret) if clean_client_secret else ""

    uid = _resolve_uid(user_id)
    with get_conn() as conn:
        if target_space is not None:
            exists = conn.execute(
                "SELECT id FROM spaces WHERE id = ? AND user_id = ?",
                (target_space, uid),
            ).fetchone()
            if not exists:
                raise LookupError(f"目标空间不存在: {target_space}")

        conn.execute(
            """
            INSERT INTO connectors
            (id, user_id, provider, label, auth_kind, base_url, access_token_enc, refresh_token_enc,
             client_id, client_secret_enc, token_expires_at, scopes_json, status,
             account_meta_json, space_id, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, '', ?, ?, NULL, ?, ?, ?, ?, ?, ?)
            """,
            (
                connector_id,
                uid,
                clean_provider,
                clean_label,
                clean_auth_kind,
                clean_base,
                access_token_enc,
                clean_client_id,
                client_secret_enc,
                json.dumps(clean_scopes, ensure_ascii=False),
                status,
                json.dumps(clean_meta, ensure_ascii=False),
                target_space,
                now,
                now,
            ),
        )
        row = conn.execute(
            "SELECT * FROM connectors WHERE id = ? AND user_id = ?",
            (connector_id, uid),
        ).fetchone()
    return _serialize_masked(dict(row))


def delete_connector(connector_id: str, *, user_id: str | None = None) -> dict[str, Any] | None:
    """Delete a connector owned by the user (and cascade-delete its oauth_states), returning None if missing."""
    uid = _resolve_uid(user_id)
    with get_conn() as conn:
        existing = conn.execute(
            "SELECT id FROM connectors WHERE id = ? AND user_id = ?",
            (connector_id, uid),
        ).fetchone()
        if not existing:
            return None
        conn.execute("DELETE FROM connectors WHERE id = ? AND user_id = ?", (connector_id, uid))
    return {"ok": True, "deleted_id": connector_id}


def _resolve_oauth_endpoints(provider: str, account_meta: dict[str, Any]) -> tuple[str, str]:
    defaults = _BUILTIN_OAUTH_ENDPOINTS.get(provider, {})
    authorize_url = str(account_meta.get("authorize_url") or defaults.get("authorize_url") or "").strip()
    token_url = str(account_meta.get("token_url") or defaults.get("token_url") or "").strip()
    if not authorize_url or not token_url:
        raise ValueError(f"{provider} 缺少 OAuth authorize_url 或 token_url 配置")
    return authorize_url, token_url


def _generate_pkce_pair() -> tuple[str, str]:
    code_verifier = secrets.token_urlsafe(64)[:96]
    digest = hashlib.sha256(code_verifier.encode("ascii")).digest()
    code_challenge = base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")
    return code_verifier, code_challenge


async def start_oauth_pkce(
    connector_id: str,
    redirect_uri: str | None = None,
    *,
    user_id: str | None = None,
) -> dict[str, Any]:
    """Start an RFC 7636 PKCE (S256) OAuth 2.1 authorization flow with single-use encrypted state."""
    uid = _resolve_uid(user_id)
    row = _get_connector_row(connector_id, user_id=uid)
    if not row:
        raise LookupError(f"连接器不存在: {connector_id}")
    if row["auth_kind"] != "oauth2_pkce":
        raise ValueError("该连接器不是 OAuth 2.1 PKCE 类型")

    provider = row["provider"]
    client_id = (row.get("client_id") or "").strip()
    if not client_id:
        raise ValueError("连接器缺少 client_id，无法发起 OAuth 授权")

    account_meta = _parse_json_dict(row.get("account_meta_json"))
    authorize_url, token_url = _resolve_oauth_endpoints(provider, account_meta)
    authorize_url = await validate_connector_url_async(provider, authorize_url)
    await validate_connector_url_async(provider, token_url)

    resource = str(account_meta.get("resource") or "").strip()
    if resource:
        resource = await validate_connector_url_async(provider, resource)

    default_redirect = f"{config.APP_PUBLIC_URL}/api/connectors/oauth/callback"
    final_redirect = _validate_redirect_uri(redirect_uri or default_redirect)

    state = secrets.token_urlsafe(32)
    code_verifier, code_challenge = _generate_pkce_pair()
    now_dt = config.now_cst()
    created_at = now_dt.isoformat(timespec="seconds")
    expires_at = (now_dt + timedelta(minutes=OAUTH_STATE_TTL_MINUTES)).isoformat(timespec="seconds")

    with get_conn() as conn:
        conn.execute(
            """
            INSERT INTO oauth_states
            (state, user_id, connector_id, provider, code_verifier_enc, redirect_uri, created_at, expires_at, used)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, 0)
            """,
            (
                state,
                uid,
                connector_id,
                provider,
                encrypt_secret(code_verifier),
                final_redirect,
                created_at,
                expires_at,
            ),
        )
        conn.execute(
            "UPDATE connectors SET status = 'pending_oauth', updated_at = ? WHERE id = ? AND user_id = ?",
            (created_at, connector_id, uid),
        )

    scopes = _parse_json_list(row.get("scopes_json"))
    params: dict[str, str] = {
        "response_type": "code",
        "client_id": client_id,
        "redirect_uri": final_redirect,
        "state": state,
        "code_challenge": code_challenge,
        "code_challenge_method": "S256",
    }
    if scopes:
        params["scope"] = " ".join(scopes)
    if provider == "notion":
        params.setdefault("owner", "user")
    if resource:
        params["resource"] = resource

    separator = "&" if "?" in authorize_url else "?"
    full_authorize_url = f"{authorize_url}{separator}{urlencode(params)}"
    return {
        "ok": True,
        "authorize_url": full_authorize_url,
        "state": state,
        "expires_at": expires_at,
    }


def consume_oauth_state(state: str, *, user_id: str | None = None) -> dict[str, Any]:
    """Atomically mark an OAuth state as used (single-use CSRF/replay protection)."""
    clean_state = (state or "").strip()
    if not clean_state:
        return {"ok": False, "error": "缺少 OAuth state 参数"}

    expected_uid = config.validate_user_id(user_id) if user_id else None
    with get_conn() as conn:
        if expected_uid:
            row = conn.execute(
                "SELECT * FROM oauth_states WHERE state = ? AND user_id = ?",
                (clean_state, expected_uid),
            ).fetchone()
        else:
            row = conn.execute(
                "SELECT * FROM oauth_states WHERE state = ?",
                (clean_state,),
            ).fetchone()
        if not row:
            return {"ok": False, "error": "无效的 OAuth state（可能已失效或伪造）"}
        if int(row["used"] or 0) != 0:
            return {"ok": False, "error": "该 OAuth state 已被使用（防重放已拦截）"}
        cursor = conn.execute(
            "UPDATE oauth_states SET used = 1 WHERE state = ? AND used = 0",
            (clean_state,),
        )
        if cursor.rowcount != 1:
            return {"ok": False, "error": "该 OAuth state 已被并发消费"}
        state_data = dict(row)

    try:
        owner_uid = config.validate_user_id(str(state_data.get("user_id") or config.DEFAULT_ADMIN_USER_ID))
    except ValueError:
        return {"ok": False, "error": "OAuth state 归属用户无效"}
    state_data["user_id"] = owner_uid

    with config.user_scope(owner_uid):
        try:
            expires_dt = config.parse_cst_iso(state_data["expires_at"])
        except Exception:
            return {"ok": False, "error": "OAuth state 过期时间无效"}
        if config.now_cst() > expires_dt:
            return {"ok": False, "error": "OAuth 授权请求已过期（超过 10 分钟），请重新发起授权"}

    return {"ok": True, "state_row": state_data}


async def _post_no_ssrf_redirect(
    client: httpx.AsyncClient,
    provider: str,
    url: str,
    *,
    headers: dict[str, str] | None = None,
    json_body: dict[str, Any] | None = None,
    data_body: dict[str, Any] | None = None,
    auth: tuple[str, str] | None = None,
) -> httpx.Response:
    current_url = await validate_connector_url_async(provider, url)
    for _ in range(MAX_REDIRECTS):
        resp = await client.post(
            current_url,
            headers=headers,
            json=json_body,
            data=data_body,
            auth=auth,
        )
        if resp.status_code in {301, 302, 303, 307, 308}:
            location = resp.headers.get("Location")
            if not location:
                return resp
            current_url = await validate_public_http_url_async(urljoin(current_url, location))
            continue
        return resp
    raise ValueError("上游重定向次数过多")


async def _request_no_ssrf_redirect(
    client: httpx.AsyncClient,
    provider: str,
    method: str,
    url: str,
    *,
    headers: dict[str, str] | None = None,
    params: dict[str, Any] | None = None,
    json_body: dict[str, Any] | None = None,
) -> httpx.Response:
    current_url = await validate_connector_url_async(provider, url)
    req_method = method.upper()
    req_params = params
    req_json = json_body
    for _ in range(MAX_REDIRECTS):
        resp = await client.request(
            req_method,
            current_url,
            headers=headers,
            params=req_params,
            json=req_json,
        )
        if resp.status_code in {301, 302, 303, 307, 308}:
            location = resp.headers.get("Location")
            if not location:
                return resp
            current_url = await validate_public_http_url_async(urljoin(current_url, location))
            if resp.status_code == 303 or (resp.status_code in {301, 302} and req_method == "POST"):
                req_method = "GET"
                req_params = None
                req_json = None
            continue
        return resp
    raise ValueError("上游重定向次数过多")


async def complete_oauth_pkce(
    state: str,
    code: str,
    transport: httpx.AsyncBaseTransport | None = None,
) -> dict[str, Any]:
    """Validate single-use PKCE state, exchange code for token, encrypt & persist."""
    clean_code = (code or "").strip()
    consumed = consume_oauth_state(state)
    if not consumed["ok"]:
        return {"ok": False, "error": consumed["error"]}
    if not clean_code:
        return {"ok": False, "error": "缺少 OAuth authorization code"}

    state_row = consumed["state_row"]
    owner_uid = config.validate_user_id(str(state_row.get("user_id") or config.DEFAULT_ADMIN_USER_ID))
    connector_id = state_row["connector_id"]
    with config.user_scope(owner_uid):
        return await _complete_oauth_pkce_scoped(
            owner_uid=owner_uid,
            connector_id=connector_id,
            state_row=state_row,
            clean_code=clean_code,
            transport=transport,
        )


async def _complete_oauth_pkce_scoped(
    *,
    owner_uid: str,
    connector_id: str,
    state_row: dict[str, Any],
    clean_code: str,
    transport: httpx.AsyncBaseTransport | None = None,
) -> dict[str, Any]:
    conn_row = _get_connector_row(connector_id, user_id=owner_uid)
    if not conn_row:
        return {"ok": False, "error": "对应的连接器记录不存在"}

    provider = conn_row["provider"]
    client_id = (conn_row.get("client_id") or "").strip()
    client_secret = decrypt_secret(conn_row.get("client_secret_enc", ""))
    code_verifier = decrypt_secret(state_row.get("code_verifier_enc", ""))
    redirect_uri = state_row["redirect_uri"]
    secrets_to_hide = [clean_code, code_verifier, client_secret]

    if not code_verifier:
        return {"ok": False, "error": "OAuth PKCE 校验信息已损坏，请重新发起授权"}

    account_meta = _parse_json_dict(conn_row.get("account_meta_json"))
    try:
        _, token_url = _resolve_oauth_endpoints(provider, account_meta)
        token_url = await validate_connector_url_async(provider, token_url)
    except SSRFBlockedError:
        raise
    except ValueError as exc:
        return {"ok": False, "error": scrub_secrets(str(exc), secrets_to_hide)}

    resource = str(account_meta.get("resource") or "").strip()
    try:
        async with httpx.AsyncClient(timeout=15.0, follow_redirects=False, transport=transport) as client:
            if provider == "notion":
                body = {
                    "grant_type": "authorization_code",
                    "code": clean_code,
                    "redirect_uri": redirect_uri,
                    "code_verifier": code_verifier,
                }
                auth_pair = None
                if client_secret:
                    auth_pair = (client_id, client_secret)
                else:
                    body["client_id"] = client_id
                resp = await _post_no_ssrf_redirect(
                    client,
                    provider,
                    token_url,
                    headers={"Accept": "application/json", "Notion-Version": NOTION_VERSION},
                    json_body=body,
                    auth=auth_pair,
                )
            else:
                form_data: dict[str, Any] = {
                    "grant_type": "authorization_code",
                    "code": clean_code,
                    "redirect_uri": redirect_uri,
                    "client_id": client_id,
                    "code_verifier": code_verifier,
                }
                if client_secret:
                    form_data["client_secret"] = client_secret
                if resource:
                    form_data["resource"] = resource
                resp = await _post_no_ssrf_redirect(
                    client,
                    provider,
                    token_url,
                    headers={"Accept": "application/json"},
                    data_body=form_data,
                )
    except SSRFBlockedError:
        raise
    except httpx.HTTPError as exc:
        return {
            "ok": False,
            "error": scrub_secrets(f"OAuth 令牌交换请求失败: {exc}", secrets_to_hide),
        }

    try:
        payload = resp.json()
    except ValueError:
        return {
            "ok": False,
            "error": scrub_secrets(
                f"OAuth 令牌端点返回非 JSON 响应（HTTP {resp.status_code}）",
                secrets_to_hide,
            ),
        }

    if not isinstance(payload, dict):
        return {"ok": False, "error": f"OAuth 令牌端点返回格式异常（HTTP {resp.status_code}）"}

    access_token = str(payload.get("access_token") or "").strip()
    refresh_token = str(payload.get("refresh_token") or "").strip()
    if access_token:
        secrets_to_hide.append(access_token)
    if refresh_token:
        secrets_to_hide.append(refresh_token)

    if resp.status_code >= 400 or payload.get("error") or not access_token:
        err_detail = payload.get("error_description") or payload.get("error") or f"HTTP {resp.status_code}"
        return {
            "ok": False,
            "error": scrub_secrets(f"OAuth 授权失败: {err_detail}", secrets_to_hide),
        }

    now_dt = config.now_cst()
    now_iso = now_dt.isoformat(timespec="seconds")
    token_expires_at: str | None = None
    expires_in = payload.get("expires_in")
    if expires_in is not None:
        try:
            ttl = int(expires_in)
            if ttl > 0:
                token_expires_at = (now_dt + timedelta(seconds=ttl)).isoformat(timespec="seconds")
        except (TypeError, ValueError):
            pass

    merged_meta = dict(account_meta)
    for key in ("workspace_name", "workspace_id", "bot_id", "owner", "token_type"):
        if key in payload and payload[key] is not None and key.lower() not in _FORBIDDEN_META_KEYS:
            if isinstance(payload[key], (str, int, float, bool)):
                merged_meta[key] = payload[key]
    merged_meta = _sanitize_meta(merged_meta)

    raw_scope = payload.get("scope")
    if isinstance(raw_scope, str) and raw_scope.strip():
        scopes_list = [s for s in re.split(r"[\s,]+", raw_scope.strip()) if s]
    else:
        scopes_list = _parse_json_list(conn_row.get("scopes_json"))

    with get_conn() as conn:
        conn.execute(
            """
            UPDATE connectors
            SET access_token_enc = ?,
                refresh_token_enc = ?,
                token_expires_at = ?,
                scopes_json = ?,
                status = 'connected',
                account_meta_json = ?,
                updated_at = ?
            WHERE id = ? AND user_id = ?
            """,
            (
                encrypt_secret(access_token),
                encrypt_secret(refresh_token) if refresh_token else conn_row.get("refresh_token_enc", ""),
                token_expires_at,
                json.dumps(scopes_list, ensure_ascii=False),
                json.dumps(merged_meta, ensure_ascii=False),
                now_iso,
                connector_id,
                owner_uid,
            ),
        )
        updated_row = conn.execute(
            "SELECT * FROM connectors WHERE id = ? AND user_id = ?",
            (connector_id, owner_uid),
        ).fetchone()

    return {
        "ok": True,
        "connector_id": connector_id,
        "provider": provider,
        "label": conn_row["label"],
        "status": "connected",
        "connector": _serialize_masked(dict(updated_row)),
    }


def _token_still_valid(token_expires_at: str | None) -> bool:
    if not token_expires_at:
        return True
    try:
        expires_dt = config.parse_cst_iso(token_expires_at)
    except Exception:
        return True
    return config.now_cst() + timedelta(seconds=60) < expires_dt


async def _ensure_access_token(
    conn_row: dict[str, Any],
    client: httpx.AsyncClient,
) -> tuple[str | None, list[str], str | None]:
    """Return (access_token, secrets_to_hide, error_message)."""
    provider = conn_row["provider"]
    access_token = decrypt_secret(conn_row.get("access_token_enc", ""))
    client_secret = decrypt_secret(conn_row.get("client_secret_enc", ""))
    secrets_to_hide = [s for s in (access_token, client_secret) if s]

    if access_token and (provider != "feishu" or _token_still_valid(conn_row.get("token_expires_at"))):
        return access_token, secrets_to_hide, None

    if provider == "feishu":
        app_id = (conn_row.get("client_id") or "").strip()
        if not (app_id and client_secret):
            return None, secrets_to_hide, "飞书连接器缺少可用 Token 或 App ID / App Secret"
        base_url = (conn_row.get("base_url") or _CATALOG_BY_PROVIDER["feishu"]["default_base_url"]).rstrip("/")
        token_url = f"{base_url}/open-apis/auth/v3/tenant_access_token/internal"
        resp = await _post_no_ssrf_redirect(
            client,
            provider,
            token_url,
            headers={"Content-Type": "application/json; charset=utf-8"},
            json_body={"app_id": app_id, "app_secret": client_secret},
        )
        try:
            payload = resp.json()
        except ValueError:
            return None, secrets_to_hide, f"飞书 token 接口返回非 JSON 响应（HTTP {resp.status_code}）"

        new_token = str((payload or {}).get("tenant_access_token") or "").strip()
        if new_token:
            secrets_to_hide.append(new_token)
        if resp.status_code >= 400 or (payload or {}).get("code", -1) != 0 or not new_token:
            msg = (payload or {}).get("msg") or f"HTTP {resp.status_code}"
            return None, secrets_to_hide, scrub_secrets(f"飞书 tenant_access_token 获取失败: {msg}", secrets_to_hide)

        now_dt = config.now_cst()
        expire_seconds = int((payload or {}).get("expire") or 7200)
        expires_at = (now_dt + timedelta(seconds=max(60, expire_seconds))).isoformat(timespec="seconds")
        owner_uid = conn_row.get("user_id") or config.get_current_user_id()
        with get_conn() as conn:
            conn.execute(
                """
                UPDATE connectors
                SET access_token_enc = ?, token_expires_at = ?, status = 'connected', updated_at = ?
                WHERE id = ? AND user_id = ?
                """,
                (encrypt_secret(new_token), expires_at, now_dt.isoformat(timespec="seconds"), conn_row["id"], owner_uid),
            )
        return new_token, secrets_to_hide, None

    return None, secrets_to_hide, "连接器尚未授权或缺少有效访问令牌"


def _build_action_request(
    conn_row: dict[str, Any],
    action: str,
    params: dict[str, Any],
    token: str,
) -> tuple[str, str, dict[str, str], dict[str, Any] | None, dict[str, Any] | None]:
    provider = conn_row["provider"]
    spec = _CATALOG_BY_PROVIDER.get(provider)
    base_url = (conn_row.get("base_url") or (spec["default_base_url"] if spec else "")).rstrip("/")
    account_meta = _parse_json_dict(conn_row.get("account_meta_json"))

    if provider == "github":
        headers = {
            "Authorization": f"Bearer {token}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": GITHUB_API_VERSION,
            "User-Agent": "MiniMuse/1.0",
        }
        if action == "whoami":
            return "GET", f"{base_url}/user", headers, None, None
        if action == "list_repos":
            q: dict[str, Any] = {
                "per_page": max(1, min(int(params.get("per_page", 20)), 100)),
                "sort": str(params.get("sort") or "updated"),
            }
            if params.get("type"):
                q["type"] = str(params["type"])
            return "GET", f"{base_url}/user/repos", headers, q, None
        if action == "search_issues":
            query = str(params.get("q") or params.get("query") or "").strip()
            if not query:
                raise ValueError("search_issues 需要提供 q 参数")
            q = {"q": query, "per_page": max(1, min(int(params.get("per_page", 20)), 100))}
            return "GET", f"{base_url}/search/issues", headers, q, None
        if action == "list_notifications":
            q = {
                "all": "true" if params.get("all") else "false",
                "per_page": max(1, min(int(params.get("per_page", 20)), 100)),
            }
            return "GET", f"{base_url}/notifications", headers, q, None
        if action == "create_issue":
            full_name = str(params.get("full_name") or "").strip()
            owner = str(params.get("owner") or "").strip()
            repo = str(params.get("repo") or "").strip()
            if full_name and "/" in full_name and not (owner and repo):
                owner, repo = full_name.split("/", 1)
            owner = owner.strip()
            repo = repo.strip()
            if not _SAFE_PATH_SEGMENT_RE.match(owner) or not _SAFE_PATH_SEGMENT_RE.match(repo):
                raise ValueError("create_issue 需要合法的 owner 和 repo 参数")
            title = str(params.get("title") or "").strip()
            if not title:
                raise ValueError("create_issue 需要提供 title 参数")
            body_json: dict[str, Any] = {"title": title}
            if params.get("body") is not None:
                body_json["body"] = str(params["body"])
            if isinstance(params.get("labels"), list):
                body_json["labels"] = [str(lbl) for lbl in params["labels"]]
            return "POST", f"{base_url}/repos/{owner}/{repo}/issues", headers, None, body_json
        raise ValueError(f"GitHub 不支持操作: {action}")

    if provider == "notion":
        headers = {
            "Authorization": f"Bearer {token}",
            "Notion-Version": NOTION_VERSION,
            "Content-Type": "application/json",
            "User-Agent": "MiniMuse/1.0",
        }
        if action == "whoami":
            return "GET", f"{base_url}/v1/users/me", headers, None, None
        if action == "search":
            body_json = {}
            if params.get("query") is not None:
                body_json["query"] = str(params["query"])
            if params.get("page_size") is not None:
                body_json["page_size"] = max(1, min(int(params["page_size"]), 100))
            if isinstance(params.get("filter"), dict):
                body_json["filter"] = params["filter"]
            return "POST", f"{base_url}/v1/search", headers, None, body_json
        if action == "read_page":
            page_id = str(params.get("page_id") or "").strip()
            if not _SAFE_UUID_RE.match(page_id):
                raise ValueError("read_page 需要合法的 page_id")
            return "GET", f"{base_url}/v1/pages/{page_id}", headers, None, None
        if action == "create_page":
            parent = params.get("parent")
            if not isinstance(parent, dict):
                parent_page_id = str(params.get("parent_page_id") or "").strip()
                database_id = str(params.get("database_id") or "").strip()
                if database_id:
                    parent = {"database_id": database_id}
                elif parent_page_id:
                    parent = {"page_id": parent_page_id}
                else:
                    raise ValueError("create_page 需要提供 parent（或 parent_page_id / database_id）")
            properties = params.get("properties")
            if not isinstance(properties, dict):
                title = str(params.get("title") or "").strip()
                if not title:
                    raise ValueError("create_page 需要提供 properties 或 title")
                properties = {
                    "title": {
                        "title": [{"type": "text", "text": {"content": title}}],
                    }
                }
            body_json = {"parent": parent, "properties": properties}
            if isinstance(params.get("children"), list):
                body_json["children"] = params["children"]
            return "POST", f"{base_url}/v1/pages", headers, None, body_json
        raise ValueError(f"Notion 不支持操作: {action}")

    if provider == "feishu":
        headers = {
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json; charset=utf-8",
            "User-Agent": "MiniMuse/1.0",
        }
        if action == "whoami":
            return "GET", f"{base_url}/open-apis/bot/v3/info", headers, None, None
        if action == "list_tasks":
            q = {"page_size": max(1, min(int(params.get("page_size", 20)), 100))}
            if params.get("page_token"):
                q["page_token"] = str(params["page_token"])
            if params.get("completed") is not None:
                q["completed"] = "true" if params["completed"] else "false"
            return "GET", f"{base_url}/open-apis/task/v2/tasks", headers, q, None
        if action == "send_message":
            receive_id = str(params.get("receive_id") or "").strip()
            if not receive_id:
                raise ValueError("send_message 需要提供 receive_id")
            receive_id_type = str(params.get("receive_id_type") or "open_id").strip()
            msg_type = str(params.get("msg_type") or "text").strip()
            raw_content = _normalize_feishu_message_content(msg_type, params)
            return (
                "POST",
                f"{base_url}/open-apis/im/v1/messages",
                headers,
                {"receive_id_type": receive_id_type},
                {"receive_id": receive_id, "msg_type": msg_type, "content": raw_content},
            )
        raise ValueError(f"Feishu 不支持操作: {action}")

    if provider == "generic_oauth2":
        headers = {
            "Authorization": f"Bearer {token}",
            "Accept": "application/json",
            "User-Agent": "MiniMuse/1.0",
        }
        if action == "whoami":
            userinfo_url = str(account_meta.get("userinfo_url") or "").strip()
            if not userinfo_url:
                if not base_url:
                    raise ValueError("generic_oauth2 需要配置 base_url 或 account_meta.userinfo_url")
                userinfo_url = f"{base_url}/userinfo"
            return "GET", userinfo_url, headers, None, None
        raise ValueError(f"generic_oauth2 不支持操作: {action}")

    raise ValueError(f"不支持的连接器类型: {provider}")


def _mark_connector_status(connector_id: str, status: str, *, user_id: str | None = None) -> None:
    uid = _resolve_uid(user_id)
    with get_conn() as conn:
        conn.execute(
            "UPDATE connectors SET status = ?, updated_at = ? WHERE id = ? AND user_id = ?",
            (status, config.now_cst_iso(), connector_id, uid),
        )


def _normalize_feishu_message_content(msg_type: str, params: dict[str, Any]) -> str:
    """Wrap plain-text Feishu `text` content into JSON `{"text": ...}` without double-wrapping."""
    raw_content = params.get("content")
    if (
        raw_content is None or (isinstance(raw_content, str) and not raw_content.strip())
    ) and params.get("text") is not None:
        text_val = str(params["text"]).strip()
        if not text_val:
            raise ValueError("send_message 需要提供非空 content 或 text")
        return json.dumps({"text": text_val}, ensure_ascii=False) if msg_type == "text" else text_val

    if isinstance(raw_content, dict):
        if not raw_content:
            raise ValueError("send_message 的 content 不能为空对象")
        if msg_type == "text" and "text" not in raw_content and isinstance(raw_content.get("content"), str):
            return json.dumps({"text": raw_content["content"]}, ensure_ascii=False)
        return json.dumps(raw_content, ensure_ascii=False)

    content_str = str(raw_content or "").strip()
    if not content_str:
        raise ValueError("send_message 需要提供 content 或 text")

    if msg_type == "text":
        try:
            parsed = json.loads(content_str)
        except (ValueError, TypeError):
            parsed = None
        if isinstance(parsed, dict) and "text" in parsed:
            return json.dumps(parsed, ensure_ascii=False)
        if isinstance(parsed, str):
            return json.dumps({"text": parsed}, ensure_ascii=False)
        return json.dumps({"text": content_str}, ensure_ascii=False)

    return content_str


def _extract_account_meta(provider: str, data: Any) -> dict[str, Any]:
    if not isinstance(data, dict):
        return {}
    if provider == "github":
        return _sanitize_meta(
            {
                "login": data.get("login"),
                "name": data.get("name"),
                "id": data.get("id"),
                "html_url": data.get("html_url"),
            }
        )
    if provider == "notion":
        bot = data.get("bot") if isinstance(data.get("bot"), dict) else {}
        return _sanitize_meta(
            {
                "id": data.get("id"),
                "name": data.get("name"),
                "type": data.get("type"),
                "workspace_name": bot.get("workspace_name"),
            }
        )
    if provider == "feishu":
        bot = data.get("bot") if isinstance(data.get("bot"), dict) else {}
        return _sanitize_meta(
            {
                "app_name": bot.get("app_name"),
                "open_id": bot.get("open_id"),
            }
        )
    summary: dict[str, Any] = {}
    for key in ("sub", "id", "name", "email", "preferred_username", "login"):
        if data.get(key) is not None and isinstance(data.get(key), (str, int, float, bool)):
            summary[key] = data[key]
    return _sanitize_meta(summary)


async def execute_connector_action(
    connector_id: str,
    action: str,
    params: dict[str, Any] | None = None,
    transport: httpx.AsyncBaseTransport | None = None,
    *,
    user_id: str | None = None,
) -> dict[str, Any]:
    """Execute a connector API action with encrypted token lookup, SSRF guard, scrubbing, and truncation."""
    uid = _resolve_uid(user_id)
    conn_row = _get_connector_row(connector_id, user_id=uid)
    if not conn_row:
        return {"ok": False, "connector_id": connector_id, "action": action, "error": "连接器不存在"}

    provider = conn_row["provider"]
    clean_action = (action or "").strip().lower()
    safe_params = params if isinstance(params, dict) else {}
    secrets_to_hide: list[str] = []

    try:
        async with httpx.AsyncClient(timeout=15.0, follow_redirects=False, transport=transport) as client:
            token, secrets_to_hide, token_err = await _ensure_access_token(conn_row, client)
            if token_err or not token:
                return {
                    "ok": False,
                    "connector_id": connector_id,
                    "provider": provider,
                    "action": clean_action,
                    "error": scrub_secrets(token_err or "缺少访问令牌", secrets_to_hide),
                }

            method, url, headers, query_params, body_json = _build_action_request(
                conn_row, clean_action, safe_params, token
            )
            resp = await _request_no_ssrf_redirect(
                client,
                provider,
                method,
                url,
                headers=headers,
                params=query_params,
                json_body=body_json,
            )
    except SSRFBlockedError:
        raise
    except ValueError as exc:
        return {
            "ok": False,
            "connector_id": connector_id,
            "provider": provider,
            "action": clean_action,
            "error": scrub_secrets(str(exc), secrets_to_hide),
        }
    except httpx.TimeoutException:
        return {
            "ok": False,
            "connector_id": connector_id,
            "provider": provider,
            "action": clean_action,
            "error": f"连接器请求超时（{provider}.{clean_action}）",
        }
    except httpx.HTTPError as exc:
        return {
            "ok": False,
            "connector_id": connector_id,
            "provider": provider,
            "action": clean_action,
            "error": scrub_secrets(f"连接器请求失败: {exc}", secrets_to_hide),
        }

    if resp.status_code == 401:
        _mark_connector_status(connector_id, "expired", user_id=uid)
        return {
            "ok": False,
            "connector_id": connector_id,
            "provider": provider,
            "action": clean_action,
            "status_code": 401,
            "error": "凭据无效或已过期（HTTP 401），请在设置页重新授权或更新 Token",
        }

    if resp.status_code >= 400:
        snippet = scrub_secrets((resp.text or "")[:300], secrets_to_hide)
        return {
            "ok": False,
            "connector_id": connector_id,
            "provider": provider,
            "action": clean_action,
            "status_code": resp.status_code,
            "error": f"上游 API 错误（HTTP {resp.status_code}）: {snippet}" if snippet else f"上游 API 错误（HTTP {resp.status_code}）",
        }

    try:
        raw_data = resp.json()
    except ValueError:
        raw_data = scrub_secrets(resp.text or "", secrets_to_hide)

    if isinstance(raw_data, (dict, list)):
        serialized_check = json.dumps(raw_data, ensure_ascii=False)
        scrubbed_check = scrub_secrets(serialized_check, secrets_to_hide)
        if scrubbed_check != serialized_check:
            try:
                raw_data = json.loads(scrubbed_check)
            except ValueError:
                raw_data = scrubbed_check
    elif isinstance(raw_data, str):
        raw_data = scrub_secrets(raw_data, secrets_to_hide)

    if provider == "feishu" and isinstance(raw_data, dict):
        f_code = raw_data.get("code")
        if f_code not in (None, 0):
            err_msg = scrub_secrets(
                f"飞书接口返回错误 (code={f_code}): {raw_data.get('msg') or raw_data}",
                secrets_to_hide,
            )
            return {
                "ok": False,
                "connector_id": connector_id,
                "provider": provider,
                "action": clean_action,
                "status_code": resp.status_code,
                "feishu_code": f_code,
                "data": raw_data,
                "error": err_msg[:400],
            }

    truncated_data, was_truncated, total_chars = _truncate_payload(raw_data, MAX_ACTION_RESPONSE_CHARS)
    result: dict[str, Any] = {
        "ok": True,
        "connector_id": connector_id,
        "provider": provider,
        "action": clean_action,
        "status_code": resp.status_code,
        "data": truncated_data,
        "truncated": was_truncated,
    }
    if was_truncated:
        result["total_chars"] = total_chars
    return result


async def test_connector(
    connector_id: str,
    transport: httpx.AsyncBaseTransport | None = None,
    *,
    user_id: str | None = None,
) -> dict[str, Any]:
    """Verify connector credentials by calling its read-only whoami action."""
    uid = _resolve_uid(user_id)
    conn_row = _get_connector_row(connector_id, user_id=uid)
    if not conn_row:
        return {
            "ok": False,
            "status": "not_found",
            "account_meta": {},
            "message": "连接器不存在",
        }

    provider = conn_row["provider"]
    existing_meta = _sanitize_meta(_parse_json_dict(conn_row.get("account_meta_json")))
    res = await execute_connector_action(connector_id, "whoami", {}, transport=transport, user_id=uid)
    if not res.get("ok"):
        new_status = "expired" if res.get("status_code") == 401 else conn_row["status"]
        return {
            "ok": False,
            "status": new_status,
            "account_meta": existing_meta,
            "message": res.get("error") or "连接测试失败",
        }

    data = res.get("data")
    if provider == "feishu" and isinstance(data, dict):
        code = data.get("code")
        if code not in (None, 0):
            return {
                "ok": False,
                "status": conn_row["status"],
                "account_meta": existing_meta,
                "message": scrub_secrets(f"飞书接口返回错误: {data.get('msg') or code}"),
            }

    discovered = _extract_account_meta(provider, data)
    merged_meta = dict(existing_meta)
    for k, v in discovered.items():
        if v is not None:
            merged_meta[k] = v
    merged_meta = _sanitize_meta(merged_meta)

    with get_conn() as conn:
        conn.execute(
            """
            UPDATE connectors
            SET status = 'connected', account_meta_json = ?, updated_at = ?
            WHERE id = ? AND user_id = ?
            """,
            (json.dumps(merged_meta, ensure_ascii=False), config.now_cst_iso(), connector_id, uid),
        )

    return {
        "ok": True,
        "status": "connected",
        "account_meta": merged_meta,
        "message": "连接测试成功",
    }


def build_connectors_prompt_summary(*, user_id: str | None = None) -> str:
    """Build a compact prompt summary of the current user's connected connectors with zero secret leakage."""
    connected = [item for item in list_connectors_masked(user_id=user_id) if item.get("status") == "connected"]
    if not connected:
        return ""
    lines = ["已连接的云端连接器（只读动作可直接调用 `connector_call`；写动作必须经 Sentinel 审批）："]
    for item in connected:
        spec = _CATALOG_BY_PROVIDER.get(item["provider"], {})
        read_actions = ", ".join(spec.get("read_actions", [])) or "无"
        write_actions = ", ".join(spec.get("write_actions", [])) or "无"
        lines.append(
            f"- `{item['id']}` | {item['provider']} | {item['label']} | 只读: {read_actions} | 写(需审批): {write_actions}"
        )
    return "\n".join(lines)
