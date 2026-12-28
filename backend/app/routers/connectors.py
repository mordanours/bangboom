from __future__ import annotations

import html
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from fastapi.responses import HTMLResponse, JSONResponse
from pydantic import BaseModel, Field

from app import config
from app.db.database import get_conn
from app.services.connectors import (
    complete_oauth_pkce,
    consume_oauth_state,
    create_connector,
    delete_connector,
    get_connector_catalog,
    get_connector_masked,
    list_connectors_masked,
    scrub_secrets,
    start_oauth_pkce,
    test_connector,
    validate_connector_url_async,
)
from app.services.feishu_bot import (
    get_feishu_bot_config_masked,
    handle_feishu_event_request,
    update_feishu_bot_config,
)
from app.services.security import require_auth
from app.services.web_research import SSRFBlockedError

router = APIRouter(prefix="/api/connectors", tags=["connectors"])


class ConnectorCreateRequest(BaseModel):
    provider: str = Field(..., min_length=1, max_length=60)
    label: str = Field(..., min_length=1, max_length=120)
    auth_kind: str = Field(..., min_length=1, max_length=32)
    base_url: str = Field(default="", max_length=400)
    api_token: str = Field(default="", max_length=4000)
    app_id: str = Field(default="", max_length=200)
    app_secret: str = Field(default="", max_length=2000)
    client_id: str = Field(default="", max_length=300)
    client_secret: str = Field(default="", max_length=2000)
    scopes: list[str] | None = None
    space_id: str | None = None
    account_meta: dict[str, Any] | None = None


class OAuthStartRequest(BaseModel):
    redirect_uri: str | None = Field(default=None, max_length=500)


class FeishuBotConfigRequest(BaseModel):
    verification_token: str | None = Field(default=None, max_length=500)
    clear_verification_token: bool = False
    encrypt_key: str | None = Field(default=None, max_length=500)
    clear_encrypt_key: bool = False
    allowed_open_ids: list[str] | str | None = None
    connector_id: str | None = None


def _oauth_html_page(ok: bool, title: str, message: str) -> HTMLResponse:
    safe_title = html.escape(title)
    safe_msg = html.escape(scrub_secrets(message))
    badge_bg = "#2d6a4f" if ok else "#9b2226"
    badge_text = "已授权" if ok else "授权未完成"
    body = f"""<!doctype html>
<html lang="zh-CN">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <title>{safe_title}</title>
  <style>
    body {{
      margin: 0; min-height: 100vh; display: flex; align-items: center; justify-content: center;
      background: #f5f4ed; color: #141413; font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif;
      padding: 24px;
    }}
    .card {{
      max-width: 440px; width: 100%; background: #ffffff; border: 1px solid #dedcd1;
      border-radius: 12px; padding: 28px; box-shadow: 0 2px 8px rgba(20, 20, 19, 0.04);
    }}
    .badge {{
      display: inline-block; font-size: 12px; font-weight: 600; color: #ffffff;
      background: {badge_bg}; padding: 3px 10px; border-radius: 999px; margin-bottom: 12px;
    }}
    h1 {{ font-size: 18px; margin: 0 0 10px; font-weight: 600; }}
    p {{ font-size: 14px; line-height: 1.6; color: #4a4a46; margin: 0 0 18px; word-break: break-word; }}
    button {{
      background: #141413; color: #f5f4ed; border: none; border-radius: 8px;
      padding: 9px 16px; font-size: 13px; cursor: pointer;
    }}
  </style>
</head>
<body>
  <div class="card">
    <span class="badge">{badge_text}</span>
    <h1>{safe_title}</h1>
    <p>{safe_msg}</p>
    <p style="font-size:12px;color:#73726c;">提示：你可以直接关闭此窗口并返回 BangBoom 设置页刷新状态。</p>
    <button type="button" onclick="window.close()">关闭窗口</button>
  </div>
</body>
</html>"""
    return HTMLResponse(
        content=body,
        status_code=200 if ok else 400,
        headers={
            "Cache-Control": "no-store",
            "Referrer-Policy": "no-referrer",
            "X-Content-Type-Options": "nosniff",
        },
    )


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


def _assert_connector_owned(connector_id: str, uid: str) -> None:
    with get_conn() as conn:
        exists = conn.execute(
            "SELECT id FROM connectors WHERE id = ? AND user_id = ?",
            (connector_id, uid),
        ).fetchone()
    if not exists:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="连接器不存在")


@router.get("")
async def list_connectors(
    space_id: str | None = Query(default=None),
    user: dict = Depends(require_auth),
) -> dict:
    clean_space = _assert_space_owned(space_id, user["user_id"])
    return {
        "connectors": list_connectors_masked(space_id=clean_space),
        "catalog": get_connector_catalog(),
    }


@router.post("")
async def create_connector_endpoint(
    body: ConnectorCreateRequest,
    user: dict = Depends(require_auth),
) -> dict:
    uid = user["user_id"]
    clean_space = _assert_space_owned(body.space_id, uid)
    clean_provider = (body.provider or "").strip().lower()
    clean_base = (body.base_url or "").strip().rstrip("/")
    clean_meta = dict(body.account_meta) if isinstance(body.account_meta, dict) else None
    try:
        if clean_base:
            clean_base = (await validate_connector_url_async(clean_provider, clean_base)).rstrip("/")
        if clean_meta:
            for meta_url_key in ("authorize_url", "token_url", "userinfo_url", "resource"):
                raw_url = str(clean_meta.get(meta_url_key) or "").strip()
                if raw_url:
                    clean_meta[meta_url_key] = await validate_connector_url_async(clean_provider, raw_url)
        return create_connector(
            body.provider,
            body.label,
            body.auth_kind,
            base_url=clean_base,
            api_token=body.api_token,
            app_id=body.app_id,
            app_secret=body.app_secret,
            client_id=body.client_id,
            client_secret=body.client_secret,
            scopes=body.scopes,
            space_id=clean_space,
            account_meta=clean_meta,
            _urls_validated=True,
        )
    except LookupError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except (SSRFBlockedError, ValueError) as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=scrub_secrets(str(exc))) from exc


@router.post("/{connector_id}/test")
async def test_connector_endpoint(
    connector_id: str,
    user: dict = Depends(require_auth),
) -> dict:
    _assert_connector_owned(connector_id, user["user_id"])
    if not get_connector_masked(connector_id):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="连接器不存在")
    try:
        return await test_connector(connector_id)
    except SSRFBlockedError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc


@router.post("/{connector_id}/oauth/start")
async def start_oauth_endpoint(
    connector_id: str,
    body: OAuthStartRequest | None = None,
    user: dict = Depends(require_auth),
) -> dict:
    _assert_connector_owned(connector_id, user["user_id"])
    try:
        redirect_uri = body.redirect_uri if body is not None else None
        return await start_oauth_pkce(connector_id, redirect_uri=redirect_uri)
    except LookupError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except (SSRFBlockedError, ValueError) as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=scrub_secrets(str(exc))) from exc


@router.get("/oauth/callback", response_class=HTMLResponse)
async def oauth_callback_endpoint(
    code: str = Query(default=""),
    state: str = Query(default=""),
    error: str = Query(default=""),
    error_description: str = Query(default=""),
) -> HTMLResponse:
    # Intentionally NO bearer auth: protected by single-use expiring CSRF state validation.
    if error:
        if state:
            consume_oauth_state(state)
        detail = error_description or error
        return _oauth_html_page(False, "OAuth 授权已取消或失败", f"提供方返回错误：{detail}")

    try:
        res = await complete_oauth_pkce(state=state, code=code)
    except SSRFBlockedError as exc:
        return _oauth_html_page(False, "OAuth 回调安全拦截", str(exc))
    except Exception:
        return _oauth_html_page(False, "OAuth 授权失败", "令牌交换过程中发生内部错误，请稍后重试。")

    if not res.get("ok"):
        return _oauth_html_page(False, "OAuth 授权失败", str(res.get("error") or "未知错误"))

    label = str(res.get("label") or res.get("provider") or "连接器")
    return _oauth_html_page(True, "连接器授权成功", f"已成功加密保存「{label}」的访问凭据（未在页面暴露任何令牌）。")


@router.get("/feishu/bot-config")
async def get_feishu_bot_config_endpoint(
    user: dict = Depends(require_auth),
) -> dict:
    return get_feishu_bot_config_masked(user_id=user["user_id"])


@router.put("/feishu/bot-config")
async def update_feishu_bot_config_endpoint(
    body: FeishuBotConfigRequest,
    user: dict = Depends(require_auth),
) -> dict:
    uid = user["user_id"]
    fields = body.model_fields_set
    if "connector_id" in fields and body.connector_id:
        _assert_connector_owned(body.connector_id, uid)
    try:
        return update_feishu_bot_config(
            verification_token=body.verification_token,
            clear_verification_token=body.clear_verification_token,
            encrypt_key=body.encrypt_key,
            clear_encrypt_key=body.clear_encrypt_key,
            allowed_open_ids=body.allowed_open_ids,
            connector_id=body.connector_id if "connector_id" in fields else ...,  # type: ignore[arg-type]
            user_id=uid,
        )
    except LookupError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc


@router.post("/feishu/events")
async def feishu_events_endpoint(request: Request) -> JSONResponse:
    # Intentionally NO Bearer JWT auth: verified by Feishu Verification Token,
    # optional X-Lark-Signature + AES-256-CBC decryption, and single-owner open_id whitelist.
    raw_body = await request.body()
    status_code, payload, _bg_task = await handle_feishu_event_request(
        raw_body=raw_body,
        headers=request.headers,
        background=True,
        user_id=config.DEFAULT_ADMIN_USER_ID,
    )
    return JSONResponse(status_code=status_code, content=payload)


@router.post("/feishu/{target_user_id}/events")
async def feishu_user_events_endpoint(target_user_id: str, request: Request) -> JSONResponse:
    try:
        uid = config.validate_user_id(target_user_id)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="用户不存在") from exc
    with get_conn() as conn:
        row = conn.execute(
            "SELECT id FROM users WHERE id = ? AND enabled = 1",
            (uid,),
        ).fetchone()
    if not row:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="用户不存在")
    raw_body = await request.body()
    status_code, payload, _bg_task = await handle_feishu_event_request(
        raw_body=raw_body,
        headers=request.headers,
        background=True,
        user_id=uid,
    )
    return JSONResponse(status_code=status_code, content=payload)


@router.delete("/{connector_id}")
async def delete_connector_endpoint(
    connector_id: str,
    user: dict = Depends(require_auth),
) -> dict:
    _assert_connector_owned(connector_id, user["user_id"])
    deleted = delete_connector(connector_id)
    if not deleted:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="连接器不存在")
    return deleted
