from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import json
import logging
import os
import re
import time
from datetime import timedelta
from typing import Any, Mapping

import httpx
from cryptography.hazmat.primitives import padding as sym_padding
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

from app import config
from app.db.database import get_conn, get_setting, new_id, set_setting
from app.services.agent_runner import get_or_create_bus, run_agent_task
from app.services.connectors import execute_connector_action, scrub_secrets
from app.services.security import decrypt_secret, encrypt_secret, mask_secret

logger = logging.getLogger("mini-muse.feishu_bot")

FEISHU_VERIFICATION_TOKEN_KEY = "feishu_bot_verification_token_enc"
FEISHU_ENCRYPT_KEY_KEY = "feishu_bot_encrypt_key_enc"
FEISHU_ALLOWED_OPEN_IDS_KEY = "feishu_bot_allowed_open_ids"
FEISHU_BOT_CONNECTOR_ID_KEY = "feishu_bot_connector_id"

_MAX_SIGNATURE_DRIFT_SECONDS = 300
_MAX_REPLY_CHARS = 3500
_DEDUP_RETENTION_DAYS = 7
_MENTION_PREFIX_RE = re.compile(r"(?:^|\s)@_user_\d+\s*")
_BG_EVENT_TASKS: set[asyncio.Task] = set()


def parse_allowed_open_ids(raw: str) -> list[str]:
    seen: set[str] = set()
    out: list[str] = []
    for part in re.split(r"[\s,;]+", (raw or "").strip()):
        val = part.strip()
        if not val or val in seen:
            continue
        seen.add(val)
        out.append(val)
    return out


def _resolve_uid(user_id: str | None = None) -> str:
    return config.validate_user_id(user_id) if user_id else config.get_current_user_id()


def _load_feishu_bot_secrets(user_id: str | None = None) -> dict[str, Any]:
    uid = _resolve_uid(user_id)
    is_admin = uid == config.DEFAULT_ADMIN_USER_ID
    ver_tok = decrypt_secret(get_setting(FEISHU_VERIFICATION_TOKEN_KEY, "", user_id=uid)) or (
        os.getenv("FEISHU_VERIFICATION_TOKEN", "").strip() if is_admin else ""
    )
    enc_key = decrypt_secret(get_setting(FEISHU_ENCRYPT_KEY_KEY, "", user_id=uid)) or (
        os.getenv("FEISHU_ENCRYPT_KEY", "").strip() if is_admin else ""
    )
    raw_open_ids = get_setting(FEISHU_ALLOWED_OPEN_IDS_KEY, "", user_id=uid) or (
        os.getenv("FEISHU_ALLOWED_OPEN_IDS", "").strip() if is_admin else ""
    )
    connector_id = (get_setting(FEISHU_BOT_CONNECTOR_ID_KEY, "", user_id=uid) or "").strip()
    return {
        "verification_token": ver_tok.strip(),
        "encrypt_key": enc_key.strip(),
        "allowed_open_ids": parse_allowed_open_ids(raw_open_ids),
        "connector_id": connector_id,
    }


def get_feishu_bot_config_masked(user_id: str | None = None) -> dict[str, Any]:
    uid = _resolve_uid(user_id)
    cfg = _load_feishu_bot_secrets(user_id=uid)
    ver_tok = cfg["verification_token"]
    enc_key = cfg["encrypt_key"]
    callback_base = (config.APP_PUBLIC_URL or "https://mordanours.site").strip().rstrip("/")
    callback_path = (
        "/api/connectors/feishu/events"
        if uid == config.DEFAULT_ADMIN_USER_ID
        else f"/api/connectors/feishu/{uid}/events"
    )
    return {
        "configured": bool(ver_tok) and bool(cfg["allowed_open_ids"]),
        "has_verification_token": bool(ver_tok),
        "verification_token_masked": mask_secret(ver_tok),
        "has_encrypt_key": bool(enc_key),
        "encrypt_key_masked": mask_secret(enc_key),
        "allowed_open_ids": cfg["allowed_open_ids"],
        "connector_id": cfg["connector_id"] or None,
        "callback_url_hint": f"{callback_base}{callback_path}",
    }


def update_feishu_bot_config(
    *,
    verification_token: str | None = None,
    clear_verification_token: bool = False,
    encrypt_key: str | None = None,
    clear_encrypt_key: bool = False,
    allowed_open_ids: list[str] | str | None = None,
    connector_id: str | None = ...,  # type: ignore[assignment]
    user_id: str | None = None,
) -> dict[str, Any]:
    uid = _resolve_uid(user_id)
    if clear_verification_token:
        set_setting(FEISHU_VERIFICATION_TOKEN_KEY, "", user_id=uid)
    elif verification_token is not None and verification_token.strip():
        set_setting(FEISHU_VERIFICATION_TOKEN_KEY, encrypt_secret(verification_token.strip()), user_id=uid)

    if clear_encrypt_key:
        set_setting(FEISHU_ENCRYPT_KEY_KEY, "", user_id=uid)
    elif encrypt_key is not None and encrypt_key.strip():
        set_setting(FEISHU_ENCRYPT_KEY_KEY, encrypt_secret(encrypt_key.strip()), user_id=uid)

    if allowed_open_ids is not None:
        if isinstance(allowed_open_ids, list):
            clean_ids = parse_allowed_open_ids(",".join(str(x) for x in allowed_open_ids))
        else:
            clean_ids = parse_allowed_open_ids(str(allowed_open_ids))
        for oid in clean_ids:
            if not re.fullmatch(r"[a-zA-Z0-9_-]{4,128}", oid):
                raise ValueError(f"open_id 格式无效: {oid}")
        set_setting(FEISHU_ALLOWED_OPEN_IDS_KEY, ",".join(clean_ids), user_id=uid)

    if connector_id is not ...:
        clean_cid = (connector_id or "").strip()
        if clean_cid:
            with get_conn() as conn:
                row = conn.execute(
                    "SELECT id, provider FROM connectors WHERE id = ? AND user_id = ?",
                    (clean_cid, uid),
                ).fetchone()
            if not row or row["provider"] != "feishu":
                raise LookupError(f"飞书连接器不存在: {clean_cid}")
        set_setting(FEISHU_BOT_CONNECTOR_ID_KEY, clean_cid, user_id=uid)

    return get_feishu_bot_config_masked(user_id=uid)


def compute_lark_signature(timestamp: str, nonce: str, encrypt_key: str, raw_body: bytes) -> str:
    prefix = (timestamp + nonce + encrypt_key).encode("utf-8")
    return hashlib.sha256(prefix + raw_body).hexdigest()


def verify_lark_signature(
    *,
    timestamp: str,
    nonce: str,
    encrypt_key: str,
    raw_body: bytes,
    signature: str,
    now_epoch: float | None = None,
) -> bool:
    if not encrypt_key or not signature or not timestamp or not nonce:
        return False
    try:
        ts_val = float(timestamp.strip())
    except ValueError:
        return False
    ref_now = time.time() if now_epoch is None else float(now_epoch)
    if abs(ref_now - ts_val) > _MAX_SIGNATURE_DRIFT_SECONDS:
        return False
    expected = compute_lark_signature(timestamp.strip(), nonce.strip(), encrypt_key, raw_body)
    return hmac.compare_digest(expected.lower(), signature.strip().lower())


def encrypt_lark_event(plain_json: dict[str, Any] | str, encrypt_key: str, iv: bytes | None = None) -> str:
    """Encrypt a payload using Feishu/Lark AES-256-CBC (useful for unit tests)."""
    raw_bytes = (
        plain_json.encode("utf-8")
        if isinstance(plain_json, str)
        else json.dumps(plain_json, ensure_ascii=False).encode("utf-8")
    )
    key = hashlib.sha256(encrypt_key.encode("utf-8")).digest()
    iv_bytes = iv if (iv is not None and len(iv) == 16) else os.urandom(16)
    padder = sym_padding.PKCS7(128).padder()
    padded = padder.update(raw_bytes) + padder.finalize()
    cipher = Cipher(algorithms.AES(key), modes.CBC(iv_bytes))
    encryptor = cipher.encryptor()
    ct = encryptor.update(padded) + encryptor.finalize()
    return base64.b64encode(iv_bytes + ct).decode("ascii")


def decrypt_lark_event(cipher_b64: str, encrypt_key: str) -> dict[str, Any]:
    if not encrypt_key:
        raise ValueError("未配置 Encrypt Key，无法解密飞书加密事件")
    raw = base64.b64decode(cipher_b64.strip())
    if len(raw) <= 16:
        raise ValueError("加密事件密文长度无效")
    iv = raw[:16]
    ciphertext = raw[16:]
    key = hashlib.sha256(encrypt_key.encode("utf-8")).digest()
    cipher = Cipher(algorithms.AES(key), modes.CBC(iv))
    decryptor = cipher.decryptor()
    padded = decryptor.update(ciphertext) + decryptor.finalize()
    unpadder = sym_padding.PKCS7(128).unpadder()
    plain_bytes = unpadder.update(padded) + unpadder.finalize()
    parsed = json.loads(plain_bytes.decode("utf-8"))
    if not isinstance(parsed, dict):
        raise ValueError("解密后的飞书事件必须是 JSON 对象")
    return parsed


def verify_lark_token(payload: dict[str, Any], expected_token: str) -> bool:
    if not expected_token:
        return False
    header = payload.get("header") if isinstance(payload.get("header"), dict) else {}
    incoming = str(header.get("token") or payload.get("token") or "").strip()
    if not incoming:
        return False
    return hmac.compare_digest(incoming.encode("utf-8"), expected_token.encode("utf-8"))


def record_feishu_event_if_new(
    event_id: str,
    event_type: str = "",
    sender_id: str = "",
    *,
    user_id: str | None = None,
) -> bool:
    """Atomically record (user_id, event_id) for idempotent dedup. Returns True if newly seen."""
    uid = _resolve_uid(user_id)
    clean_id = (event_id or "").strip()
    if not clean_id:
        return True
    now_dt = config.now_cst()
    now_iso = now_dt.isoformat(timespec="seconds")
    cutoff_iso = (now_dt - timedelta(days=_DEDUP_RETENTION_DAYS)).isoformat(timespec="seconds")
    with get_conn() as conn:
        conn.execute(
            "DELETE FROM feishu_event_dedup WHERE user_id = ? AND created_at < ?",
            (uid, cutoff_iso),
        )
        cur = conn.execute(
            """
            INSERT OR IGNORE INTO feishu_event_dedup (user_id, event_id, event_type, sender_id, created_at)
            VALUES (?, ?, ?, ?, ?)
            """,
            (uid, clean_id[:160], event_type[:80], sender_id[:128], now_iso),
        )
        return cur.rowcount == 1


def extract_feishu_text_message(event_body: dict[str, Any]) -> str:
    msg = event_body.get("message") if isinstance(event_body.get("message"), dict) else {}
    if not msg:
        return ""
    msg_type = str(msg.get("message_type") or msg.get("msg_type") or "").strip().lower()
    raw_content = msg.get("content")
    text = ""
    if msg_type == "text":
        if isinstance(raw_content, dict):
            text = str(raw_content.get("text") or "")
        elif isinstance(raw_content, str):
            try:
                parsed = json.loads(raw_content)
                text = str(parsed.get("text") or "") if isinstance(parsed, dict) else raw_content
            except ValueError:
                text = raw_content
    elif msg_type == "post":
        parsed_post: Any = raw_content
        if isinstance(raw_content, str):
            try:
                parsed_post = json.loads(raw_content)
            except ValueError:
                parsed_post = None
        if isinstance(parsed_post, dict):
            post_body = parsed_post.get("zh_cn") or parsed_post.get("en_us") or parsed_post
            if isinstance(post_body, dict):
                pieces: list[str] = []
                title_part = str(post_body.get("title") or "").strip()
                if title_part:
                    pieces.append(title_part)
                for line in post_body.get("content") or []:
                    if isinstance(line, list):
                        row_txt = "".join(
                            str(seg.get("text") or "")
                            for seg in line
                            if isinstance(seg, dict) and seg.get("tag") in {"text", "a"}
                        ).strip()
                        if row_txt:
                            pieces.append(row_txt)
                text = "\n".join(pieces)
    return _MENTION_PREFIX_RE.sub(" ", text).strip()


def _resolve_reply_connector_id(preferred_id: str = "", *, user_id: str | None = None) -> str | None:
    uid = _resolve_uid(user_id)
    with get_conn() as conn:
        if preferred_id:
            row = conn.execute(
                "SELECT id FROM connectors WHERE id = ? AND user_id = ? AND provider = 'feishu' AND status != 'revoked'",
                (preferred_id, uid),
            ).fetchone()
            if row:
                return str(row["id"])
        row = conn.execute(
            """
            SELECT id FROM connectors
            WHERE user_id = ? AND provider = 'feishu' AND status != 'revoked'
            ORDER BY CASE WHEN status = 'connected' THEN 0 ELSE 1 END, updated_at DESC
            LIMIT 1
            """,
            (uid,),
        ).fetchone()
        return str(row["id"]) if row else None


def _format_feishu_reply_text(done_payload: dict[str, Any]) -> str:
    status = str(done_payload.get("status") or "")
    public_url = (config.APP_PUBLIC_URL or "https://mordanours.site").strip().rstrip("/")
    if status == "failed":
        err = scrub_secrets(str(done_payload.get("error") or "内部处理失败"))
        return f"⚠️ 处理你的飞书指令时遇到问题：{err[:300]}"

    msg_obj = done_payload.get("message") if isinstance(done_payload.get("message"), dict) else {}
    content = scrub_secrets(str(msg_obj.get("content") or "").strip())
    if not content:
        content = "已处理完成。"

    attachments = msg_obj.get("attachments") if isinstance(msg_obj.get("attachments"), list) else []
    approval_cards = [
        a for a in attachments if isinstance(a, dict) and a.get("card_type") == "approval_created"
    ]

    if len(content) > _MAX_REPLY_CHARS:
        content = (
            content[: _MAX_REPLY_CHARS - 80].rstrip()
            + f"\n\n...（完整回复较长，请打开 {public_url} 查看）"
        )

    if status == "waiting_approval" or approval_cards:
        lines = []
        for card in approval_cards[:3]:
            apr_id = str(card.get("approval_id") or "")
            reason = str(card.get("reason") or card.get("title") or card.get("action_type") or "高风险操作")
            lines.append(f"- [{apr_id}] {reason[:120]}" if apr_id else f"- {reason[:120]}")
        detail_block = ("\n" + "\n".join(lines)) if lines else ""
        content += (
            f"\n\n---\n🛡️ Mini Sentinel L2 已挂起敏感/写入操作，需本人确认后执行：{detail_block}"
            f"\n请点击前往批准或拒绝：{public_url}/?tab=activity"
        )

    return content


async def process_feishu_dm_turn(
    *,
    sender_open_id: str,
    user_text: str,
    feishu_msg_id: str = "",
    connector_id: str | None = None,
    transport: httpx.AsyncBaseTransport | None = None,
    user_id: str | None = None,
) -> dict[str, Any]:
    """Run main agent_runner for an authorized owner DM and reply back via Feishu bot."""
    uid = _resolve_uid(user_id)
    with config.user_scope(uid):
        reply_conn_id = _resolve_reply_connector_id(connector_id or "", user_id=uid)
        if not user_text:
            if reply_conn_id:
                await execute_connector_action(
                    reply_conn_id,
                    "send_message",
                    {
                        "receive_id": sender_open_id,
                        "receive_id_type": "open_id",
                        "msg_type": "text",
                        "text": "目前仅支持文本消息指令，请直接发送文字告诉我你需要做什么。",
                    },
                    transport=transport,
                    user_id=uid,
                )
            return {"ok": True, "skipped": "empty_or_unsupported_type"}

        now = config.now_cst_iso()
        user_msg_id = new_id("msg")
        task_id = new_id("tsk")
        dm_meta = [{"card_type": "feishu_dm_in", "open_id": sender_open_id, "message_id": feishu_msg_id}]

        with get_conn() as conn:
            conn.execute(
                """
                INSERT INTO messages
                (id, user_id, space_id, task_id, role, content, attachments_json, created_at)
                VALUES (?, ?, NULL, ?, 'user', ?, ?, ?)
                """,
                (user_msg_id, uid, task_id, user_text, json.dumps(dm_meta, ensure_ascii=False), now),
            )
            conn.execute(
                """
                INSERT INTO tasks (id, user_id, space_id, title, kind, status, steps_json, created_at)
                VALUES (?, ?, NULL, ?, 'chat_agent', 'running', '[]', ?)
                """,
                (task_id, uid, f"[飞书私聊] {user_text[:48]}", now),
            )

        get_or_create_bus(task_id)
        done_payload = await run_agent_task(
            task_id=task_id,
            space_id=None,
            user_msg_id=user_msg_id,
            attachment_ids=[],
            provider_id=None,
            transport=transport,
        )

        reply_text = _format_feishu_reply_text(done_payload)
        send_res: dict[str, Any] | None = None
        if reply_conn_id:
            send_res = await execute_connector_action(
                reply_conn_id,
                "send_message",
                {
                    "receive_id": sender_open_id,
                    "receive_id_type": "open_id",
                    "msg_type": "text",
                    "text": reply_text,
                },
                transport=transport,
                user_id=uid,
            )
            if not send_res.get("ok"):
                logger.warning("Failed to send Feishu DM reply for task %s: %s", task_id, send_res.get("error"))
        else:
            logger.warning("No connected Feishu connector available to send reply for task %s", task_id)

        return {
            "ok": True,
            "task_id": task_id,
            "connector_id": reply_conn_id,
            "reply_sent": bool(send_res and send_res.get("ok")),
            "done_status": done_payload.get("status"),
        }


def _spawn_feishu_dm_task(**kwargs: Any) -> asyncio.Task:
    task = asyncio.create_task(process_feishu_dm_turn(**kwargs))
    _BG_EVENT_TASKS.add(task)
    task.add_done_callback(_BG_EVENT_TASKS.discard)
    return task


async def handle_feishu_event_request(
    *,
    raw_body: bytes,
    headers: Mapping[str, str],
    transport: httpx.AsyncBaseTransport | None = None,
    now_epoch: float | None = None,
    background: bool = True,
    user_id: str | None = None,
) -> tuple[int, dict[str, Any], asyncio.Task | None]:
    """Authenticate, decrypt, deduplicate, whitelist-filter, and dispatch a Feishu event callback."""
    uid = _resolve_uid(user_id)
    with config.user_scope(uid):
        cfg = _load_feishu_bot_secrets(user_id=uid)
        expected_token = cfg["verification_token"]
        encrypt_key = cfg["encrypt_key"]
        allowed_open_ids = set(cfg["allowed_open_ids"])

        if not expected_token and not encrypt_key:
            return 401, {"ok": False, "error": "飞书机器人回调尚未配置 Verification Token"}, None

        try:
            envelope = json.loads(raw_body.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            return 400, {"ok": False, "error": "Invalid JSON body"}, None
        if not isinstance(envelope, dict):
            return 400, {"ok": False, "error": "Payload must be a JSON object"}, None

        norm_headers = {str(k).lower(): str(v) for k, v in headers.items()}
        sig_header = norm_headers.get("x-lark-signature", "").strip()
        ts_header = norm_headers.get("x-lark-request-timestamp", "").strip()
        nonce_header = norm_headers.get("x-lark-request-nonce", "").strip()

        is_encrypted = isinstance(envelope.get("encrypt"), str)
        if is_encrypted:
            if not encrypt_key:
                return 401, {"ok": False, "error": "收到加密事件但未配置 Encrypt Key"}, None
            if sig_header or encrypt_key:
                if not verify_lark_signature(
                    timestamp=ts_header,
                    nonce=nonce_header,
                    encrypt_key=encrypt_key,
                    raw_body=raw_body,
                    signature=sig_header,
                    now_epoch=now_epoch,
                ):
                    return 401, {"ok": False, "error": "Invalid X-Lark-Signature"}, None
            try:
                payload = decrypt_lark_event(envelope["encrypt"], encrypt_key)
            except Exception as exc:
                logger.warning("Feishu event decrypt failed: %s", exc)
                return 400, {"ok": False, "error": "Failed to decrypt Feishu event"}, None
        else:
            payload = envelope
            if sig_header and encrypt_key:
                if not verify_lark_signature(
                    timestamp=ts_header,
                    nonce=nonce_header,
                    encrypt_key=encrypt_key,
                    raw_body=raw_body,
                    signature=sig_header,
                    now_epoch=now_epoch,
                ):
                    return 401, {"ok": False, "error": "Invalid X-Lark-Signature"}, None

        if expected_token:
            if not verify_lark_token(payload, expected_token):
                return 401, {"ok": False, "error": "Invalid verification token"}, None
        elif not is_encrypted:
            # Without verification_token, plaintext callbacks cannot be trusted.
            return 401, {"ok": False, "error": "Verification token required"}, None

        # 1. Lark URL Verification handshake
        if str(payload.get("type") or "").strip().lower() == "url_verification":
            challenge = str(payload.get("challenge") or "")
            return 200, {"challenge": challenge}, None

        # 2. Extract event metadata (Schema 2.0 preferred, with clean 1.0 compatibility)
        header = payload.get("header") if isinstance(payload.get("header"), dict) else {}
        event_body = payload.get("event") if isinstance(payload.get("event"), dict) else {}
        event_type = str(header.get("event_type") or event_body.get("type") or payload.get("type") or "").strip()
        event_id = str(header.get("event_id") or payload.get("uuid") or "").strip()

        msg_obj = event_body.get("message") if isinstance(event_body.get("message"), dict) else {}
        msg_id = str(msg_obj.get("message_id") or "").strip()
        if not event_id and msg_id:
            event_id = f"msg:{msg_id}"

        sender = event_body.get("sender") if isinstance(event_body.get("sender"), dict) else {}
        sender_type = str(sender.get("sender_type") or "").strip().lower()
        sender_id_obj = sender.get("sender_id") if isinstance(sender.get("sender_id"), dict) else {}
        sender_open_id = str(sender_id_obj.get("open_id") or "").strip()

        if event_type != "im.message.receive_v1":
            return 200, {"code": 0, "ignored": f"unsupported_event:{event_type or 'unknown'}"}, None

        if sender_type and sender_type != "user":
            return 200, {"code": 0, "ignored": "non_user_sender"}, None

        chat_type = str(msg_obj.get("chat_type") or "").strip().lower()
        if chat_type != "p2p":
            return 200, {"code": 0, "ignored": f"non_p2p_chat:{chat_type or 'unknown'}"}, None

        # 3. Strict per-user open_id whitelist BEFORE writing dedup DB (prevents unauthorized flood bloat)
        if not allowed_open_ids or not sender_open_id or sender_open_id not in allowed_open_ids:
            logger.warning("Rejected Feishu DM from non-whitelisted open_id=%s", sender_open_id or "<empty>")
            return 200, {"code": 0, "ignored": "sender_not_whitelisted"}, None

        # 4. Event deduplication (returns immediate 200 ACK on retries)
        if not record_feishu_event_if_new(event_id, event_type=event_type, sender_id=sender_open_id, user_id=uid):
            return 200, {"code": 0, "deduplicated": True}, None

        user_text = extract_feishu_text_message(event_body)
        if background:
            bg_task = _spawn_feishu_dm_task(
                sender_open_id=sender_open_id,
                user_text=user_text,
                feishu_msg_id=msg_id,
                connector_id=cfg["connector_id"] or None,
                transport=transport,
                user_id=uid,
            )
            return 200, {"code": 0, "accepted": True}, bg_task

        await process_feishu_dm_turn(
            sender_open_id=sender_open_id,
            user_text=user_text,
            feishu_msg_id=msg_id,
            connector_id=cfg["connector_id"] or None,
            transport=transport,
            user_id=uid,
        )
        return 200, {"code": 0, "accepted": True}, None
