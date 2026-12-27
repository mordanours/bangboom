from __future__ import annotations

import asyncio
import json
import time
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from app import config
from app.db.database import get_conn, init_db, new_id
from app.main import app
from app.services import connectors, feishu_bot, security


@pytest.fixture()
def isolated_env(tmp_path: Path, monkeypatch):
    data_dir = tmp_path / "data"
    monkeypatch.setattr(config, "DATA_DIR", data_dir)
    monkeypatch.setattr(config, "DB_DIR", data_dir / "db")
    monkeypatch.setattr(config, "DB_PATH", data_dir / "db" / "muse.sqlite")
    monkeypatch.setattr(config, "MEMORY_DIR", data_dir / "memory")
    monkeypatch.setattr(config, "PROFILE_PATH", data_dir / "memory" / "profile.md")
    monkeypatch.setattr(config, "PERSONA_PATH", data_dir / "memory" / "persona.md")
    monkeypatch.setattr(config, "GLOBAL_MEMORY_PATH", data_dir / "memory" / "memory.md")
    monkeypatch.setattr(config, "FILES_DIR", data_dir / "files")
    monkeypatch.setattr(config, "GENERAL_FILES_DIR", data_dir / "files" / "general")
    monkeypatch.setattr(config, "SPACES_FILES_DIR", data_dir / "files" / "spaces")
    monkeypatch.setenv("ADMIN_PASSWORD", "feishu-bot-test-pw")
    monkeypatch.setenv("JWT_SECRET", "feishu-bot-jwt-secret-value-for-testing-123456")
    monkeypatch.setenv("FERNET_KEY", "feishu-bot-fernet-passphrase-for-unit-tests")
    security.reset_rate_limiter()
    init_db()
    with TestClient(app) as client:
        yield client, data_dir


def _auth_headers(client: TestClient) -> dict[str, str]:
    resp = client.post("/api/auth/login", json={"password": "feishu-bot-test-pw"})
    assert resp.status_code == 200, resp.text
    return {"Authorization": f"Bearer {resp.json()['access_token']}"}


def _signed_encrypted_request(payload: dict, *, encrypt_key: str, ts: str | None = None, nonce: str = "nonce123") -> tuple[bytes, dict[str, str]]:
    cipher_b64 = feishu_bot.encrypt_lark_event(payload, encrypt_key, iv=b"0123456789abcdef")
    raw_body = json.dumps({"encrypt": cipher_b64}).encode("utf-8")
    timestamp = ts or str(int(time.time()))
    sig = feishu_bot.compute_lark_signature(timestamp, nonce, encrypt_key, raw_body)
    headers = {
        "X-Lark-Request-Timestamp": timestamp,
        "X-Lark-Request-Nonce": nonce,
        "X-Lark-Signature": sig,
        "Content-Type": "application/json",
    }
    return raw_body, headers


def test_feishu_bot_config_encryption_and_url_verification(isolated_env):
    client, _ = isolated_env

    # Unconfigured callback -> fail-closed 401
    r_unconf = client.post(
        "/api/connectors/feishu/events",
        json={"type": "url_verification", "token": "any", "challenge": "c1"},
    )
    assert r_unconf.status_code == 401

    # Config endpoints require JWT auth
    assert client.get("/api/connectors/feishu/bot-config").status_code == 401
    headers = _auth_headers(client)

    # Reject malformed open_id
    r_bad_id = client.put(
        "/api/connectors/feishu/bot-config",
        headers=headers,
        json={"allowed_open_ids": ["ou_bad id with space"]},
    )
    assert r_bad_id.status_code == 400

    ver_token = "v-lark-secret-verify-token-999"
    enc_key = "lark-aes-encrypt-secret-key-888"
    r_put = client.put(
        "/api/connectors/feishu/bot-config",
        headers=headers,
        json={
            "verification_token": ver_token,
            "encrypt_key": enc_key,
            "allowed_open_ids": ["ou_owner_001"],
        },
    )
    assert r_put.status_code == 200, r_put.text
    cfg = r_put.json()
    assert cfg["configured"] is True
    assert cfg["has_verification_token"] is True
    assert cfg["has_encrypt_key"] is True
    assert ver_token not in json.dumps(cfg)
    assert enc_key not in json.dumps(cfg)
    assert cfg["allowed_open_ids"] == ["ou_owner_001"]
    assert cfg["callback_url_hint"].endswith("/api/connectors/feishu/events")

    # Plaintext url_verification: wrong token -> 401; valid token -> challenge echoed
    r_wrong = client.post(
        "/api/connectors/feishu/events",
        json={"type": "url_verification", "token": "wrong", "challenge": "c-bad"},
    )
    assert r_wrong.status_code == 401

    r_ok = client.post(
        "/api/connectors/feishu/events",
        json={"type": "url_verification", "token": ver_token, "challenge": "chal_plain_123"},
    )
    assert r_ok.status_code == 200
    assert r_ok.json() == {"challenge": "chal_plain_123"}

    # Encrypted url_verification with valid X-Lark-Signature -> 200 challenge
    raw_enc, sig_headers = _signed_encrypted_request(
        {"type": "url_verification", "token": ver_token, "challenge": "chal_aes_456"},
        encrypt_key=enc_key,
    )
    r_enc_ok = client.post("/api/connectors/feishu/events", content=raw_enc, headers=sig_headers)
    assert r_enc_ok.status_code == 200
    assert r_enc_ok.json() == {"challenge": "chal_aes_456"}

    # Tampered signature -> 401
    bad_headers = {**sig_headers, "X-Lark-Signature": "0" * 64}
    assert client.post("/api/connectors/feishu/events", content=raw_enc, headers=bad_headers).status_code == 401

    # Stale timestamp (>300s) -> 401
    raw_stale, stale_headers = _signed_encrypted_request(
        {"type": "url_verification", "token": ver_token, "challenge": "chal_stale"},
        encrypt_key=enc_key,
        ts=str(int(time.time()) - 600),
    )
    assert client.post("/api/connectors/feishu/events", content=raw_stale, headers=stale_headers).status_code == 401


async def test_feishu_event_whitelist_dedup_and_agent_dm_reply(isolated_env, monkeypatch):
    client, _ = isolated_env
    headers = _auth_headers(client)

    ver_token = "v-lark-token-2026"
    enc_key = "lark-enc-key-2026"
    feishu_secret = "feishu-app-secret-topsecret"

    fs_conn = connectors.create_connector(
        "feishu",
        "我的飞书管家",
        "api_token",
        app_id="cli_bot_001",
        app_secret=feishu_secret,
    )
    feishu_bot.update_feishu_bot_config(
        verification_token=ver_token,
        encrypt_key=enc_key,
        allowed_open_ids=["ou_owner_main"],
        connector_id=fs_conn["id"],
    )

    sent_dms: list[dict] = []

    def feishu_api_handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/open-apis/auth/v3/tenant_access_token/internal":
            return httpx.Response(200, json={"code": 0, "tenant_access_token": "t-dm-tok-abc", "expire": 7200})
        if request.url.path == "/open-apis/im/v1/messages":
            body = json.loads(request.content.decode("utf-8"))
            sent_dms.append(body)
            return httpx.Response(200, json={"code": 0, "data": {"message_id": f"om_reply_{len(sent_dms)}"}})
        return httpx.Response(404)

    fs_transport = httpx.MockTransport(feishu_api_handler)

    agent_runs: list[dict] = []
    next_agent_reply = {
        "status": "succeeded",
        "content": "已为你查好今日 AI 论文要点并记入主对话。",
        "attachments": [],
    }

    async def fake_run_agent_task(*, task_id, space_id, user_msg_id, attachment_ids=None, provider_id=None, transport=None):
        with get_conn() as conn:
            u_row = conn.execute("SELECT content FROM messages WHERE id = ?", (user_msg_id,)).fetchone()
        agent_runs.append({"task_id": task_id, "space_id": space_id, "user_text": u_row["content"] if u_row else ""})
        return {
            "task_id": task_id,
            "status": next_agent_reply["status"],
            "message": {
                "id": new_id("msg"),
                "space_id": space_id,
                "task_id": task_id,
                "role": "assistant",
                "content": next_agent_reply["content"],
                "attachments": list(next_agent_reply["attachments"]),
            },
        }

    monkeypatch.setattr(feishu_bot, "run_agent_task", fake_run_agent_task)

    def make_dm_event(event_id: str, open_id: str, text: str, *, chat_type: str = "p2p", sender_type: str = "user") -> tuple[bytes, dict[str, str]]:
        ev = {
            "schema": "2.0",
            "header": {
                "event_id": event_id,
                "event_type": "im.message.receive_v1",
                "token": ver_token,
            },
            "event": {
                "sender": {
                    "sender_id": {"open_id": open_id},
                    "sender_type": sender_type,
                },
                "message": {
                    "message_id": f"msg_{event_id}",
                    "chat_type": chat_type,
                    "message_type": "text",
                    "content": json.dumps({"text": text}, ensure_ascii=False),
                },
            },
        }
        return _signed_encrypted_request(ev, encrypt_key=enc_key)

    # 1. Stranger open_id -> ignored (no agent run, no dedup row written)
    raw_stranger, hdr_stranger = make_dm_event("ev_stranger_1", "ou_stranger_999", "帮我查 GitHub")
    st, res, task = await feishu_bot.handle_feishu_event_request(
        raw_body=raw_stranger, headers=hdr_stranger, transport=fs_transport, background=True
    )
    assert st == 200
    assert res["ignored"] == "sender_not_whitelisted"
    assert task is None
    assert agent_runs == []

    # 2. Group chat from owner -> ignored (strict p2p only)
    raw_grp, hdr_grp = make_dm_event("ev_grp_1", "ou_owner_main", "@bot hello", chat_type="group")
    st, res, task = await feishu_bot.handle_feishu_event_request(
        raw_body=raw_grp, headers=hdr_grp, transport=fs_transport, background=True
    )
    assert st == 200
    assert res["ignored"] == "non_p2p_chat:group"
    assert task is None
    assert agent_runs == []

    # 3. Bot self-message -> ignored
    raw_bot, hdr_bot = make_dm_event("ev_bot_1", "ou_owner_main", "echo", sender_type="app")
    st, res, task = await feishu_bot.handle_feishu_event_request(
        raw_body=raw_bot, headers=hdr_bot, transport=fs_transport, background=True
    )
    assert st == 200
    assert res["ignored"] == "non_user_sender"
    assert task is None

    # 4. Authorized owner DM -> immediate 200 ACK + background agent run + Feishu reply
    raw_ok, hdr_ok = make_dm_event("ev_owner_1", "ou_owner_main", "@_user_1 帮我总结今天新闻")
    st, res, bg_task = await feishu_bot.handle_feishu_event_request(
        raw_body=raw_ok, headers=hdr_ok, transport=fs_transport, background=True
    )
    assert st == 200
    assert res == {"code": 0, "accepted": True}
    assert bg_task is not None
    await bg_task

    assert len(agent_runs) == 1
    assert agent_runs[0]["space_id"] is None
    assert agent_runs[0]["user_text"] == "帮我总结今天新闻"
    assert len(sent_dms) == 1
    assert sent_dms[0]["receive_id"] == "ou_owner_main"
    assert sent_dms[0]["msg_type"] == "text"
    assert json.loads(sent_dms[0]["content"]) == {"text": "已为你查好今日 AI 论文要点并记入主对话。"}

    # 5. Duplicate retry with same event_id -> immediate 200 deduplicated=True, no 2nd run
    st_dup, res_dup, task_dup = await feishu_bot.handle_feishu_event_request(
        raw_body=raw_ok, headers=hdr_ok, transport=fs_transport, background=True
    )
    assert st_dup == 200
    assert res_dup == {"code": 0, "deduplicated": True}
    assert task_dup is None
    assert len(agent_runs) == 1

    # 6. Sentinel L2 approval triggered during Feishu DM -> reply includes approval ID and activity jump URL
    next_agent_reply["status"] = "waiting_approval"
    next_agent_reply["content"] = "已起草 GitHub Issue，正等待你审批。"
    next_agent_reply["attachments"] = [
        {
            "card_type": "approval_created",
            "approval_id": "apr_l2_test88",
            "action_type": "connector_call",
            "reason": "创建 GitHub Issue",
        }
    ]
    raw_l2, hdr_l2 = make_dm_event("ev_owner_l2", "ou_owner_main", "去 GitHub 提一个 issue")
    st_l2, res_l2, bg_l2 = await feishu_bot.handle_feishu_event_request(
        raw_body=raw_l2, headers=hdr_l2, transport=fs_transport, background=True
    )
    assert st_l2 == 200 and res_l2["accepted"] is True and bg_l2 is not None
    await bg_l2

    assert len(sent_dms) == 2
    reply_l2_text = json.loads(sent_dms[1]["content"])["text"]
    assert "Mini Sentinel L2" in reply_l2_text
    assert "apr_l2_test88" in reply_l2_text
    assert "/?tab=activity" in reply_l2_text
    assert feishu_secret not in reply_l2_text
    assert ver_token not in reply_l2_text
    assert enc_key not in reply_l2_text
