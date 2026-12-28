from __future__ import annotations

import base64
import hashlib
import hmac
import time
from typing import Any

import httpx

from app import config
from app.db.database import get_setting
from app.services.security import decrypt_secret


def _resolve_uid(user_id: str | None = None) -> str:
    return config.validate_user_id(user_id) if user_id else config.get_current_user_id()


def compute_feishu_sign(timestamp: str, secret: str) -> str:
    string_to_sign = f"{timestamp}\n{secret}"
    hmac_code = hmac.new(string_to_sign.encode("utf-8"), b"", digestmod=hashlib.sha256).digest()
    return base64.b64encode(hmac_code).decode("utf-8")


async def send_feishu_card(
    *,
    title: str,
    markdown_body: str,
    link_url: str | None = None,
    link_label: str = "打开 BangBoom 查看",
    color: str = "blue",
    transport: httpx.AsyncBaseTransport | None = None,
    user_id: str | None = None,
) -> dict[str, Any]:
    uid = _resolve_uid(user_id)
    webhook = (get_setting("feishu_webhook_url", "", user_id=uid) or "").strip()
    if not webhook:
        return {"ok": False, "skipped": True, "reason": "未配置飞书 Webhook"}

    secret = decrypt_secret(get_setting("feishu_secret_enc", "", user_id=uid))
    elements: list[dict[str, Any]] = [
        {"tag": "markdown", "content": markdown_body},
    ]
    if link_url:
        elements.append(
            {
                "tag": "action",
                "actions": [
                    {
                        "tag": "button",
                        "text": {"tag": "plain_text", "content": link_label},
                        "type": "primary",
                        "url": link_url,
                    }
                ],
            }
        )

    payload: dict[str, Any] = {
        "msg_type": "interactive",
        "card": {
            "header": {
                "title": {"tag": "plain_text", "content": title},
                "template": color,
            },
            "elements": elements,
        },
    }
    if secret:
        ts = str(int(time.time()))
        payload["timestamp"] = ts
        payload["sign"] = compute_feishu_sign(ts, secret)

    async with httpx.AsyncClient(timeout=15.0, transport=transport) as client:
        resp = await client.post(webhook, json=payload)
        if resp.status_code >= 400:
            raise RuntimeError(f"飞书推送返回 HTTP {resp.status_code}: {resp.text[:300]}")
        body = resp.json() if resp.headers.get("content-type", "").startswith("application/json") else {}
        if isinstance(body, dict) and body.get("code", 0) not in (0, None):
            raise RuntimeError(f"飞书接口错误 code={body.get('code')}: {body.get('msg', '')}")
    return {"ok": True, "skipped": False}


async def send_bark_push(
    *,
    title: str,
    body: str,
    link_url: str | None = None,
    transport: httpx.AsyncBaseTransport | None = None,
    user_id: str | None = None,
) -> dict[str, Any]:
    uid = _resolve_uid(user_id)
    bark_url = decrypt_secret(get_setting("bark_url_enc", "", user_id=uid)).strip()
    if not bark_url:
        return {"ok": False, "skipped": True, "reason": "未配置 Bark 推送地址"}

    payload: dict[str, Any] = {
        "title": title,
        "body": body[:500],
        "group": "BangBoom",
    }
    if link_url:
        payload["url"] = link_url

    endpoint = bark_url.rstrip("/")
    async with httpx.AsyncClient(timeout=15.0, transport=transport) as client:
        resp = await client.post(endpoint, json=payload)
        if resp.status_code >= 400:
            raise RuntimeError(f"Bark 推送返回 HTTP {resp.status_code}: {resp.text[:300]}")
    return {"ok": True, "skipped": False}


async def dispatch_notification(
    *,
    title: str,
    markdown_body: str,
    plain_body: str,
    channels: list[str] | None = None,
    link_url: str | None = None,
    color: str = "blue",
    transport: httpx.AsyncBaseTransport | None = None,
    user_id: str | None = None,
) -> dict[str, Any]:
    uid = _resolve_uid(user_id)
    enabled = set(channels or ["feishu", "bark", "web"])
    target_url = link_url or config.APP_PUBLIC_URL
    results: dict[str, Any] = {}
    errors: list[str] = []
    attempted_external = 0
    succeeded_external = 0

    if "feishu" in enabled and (get_setting("feishu_webhook_url", "", user_id=uid) or "").strip():
        attempted_external += 1
        try:
            results["feishu"] = await send_feishu_card(
                title=title,
                markdown_body=markdown_body,
                link_url=target_url,
                color=color,
                transport=transport,
                user_id=uid,
            )
            if results["feishu"].get("ok"):
                succeeded_external += 1
        except Exception as exc:
            results["feishu"] = {"ok": False, "error": str(exc)}
            errors.append(f"飞书: {exc}")

    if "bark" in enabled and decrypt_secret(get_setting("bark_url_enc", "", user_id=uid)).strip():
        attempted_external += 1
        try:
            results["bark"] = await send_bark_push(
                title=title,
                body=plain_body,
                link_url=target_url,
                transport=transport,
                user_id=uid,
            )
            if results["bark"].get("ok"):
                succeeded_external += 1
        except Exception as exc:
            results["bark"] = {"ok": False, "error": str(exc)}
            errors.append(f"Bark: {exc}")

    return {
        "results": results,
        "errors": errors,
        "attempted_external": attempted_external,
        "succeeded_external": succeeded_external,
        "all_external_failed": attempted_external > 0 and succeeded_external == 0,
    }
