from __future__ import annotations

from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from app import config
from app.db.database import get_conn, init_db, set_setting
from app.main import app
from app.services import llm_router, web_research
from app.services.quota_pricing import SHARED_WEB_SEARCH_COST_CNY
from app.services.security import encrypt_secret


@pytest.fixture()
def isolated_search_env(tmp_path: Path, monkeypatch):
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
    monkeypatch.setenv("ADMIN_PASSWORD", "admin-test-pass-123")
    init_db()
    with TestClient(app) as client:
        yield client


def _bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def _login_admin(client: TestClient) -> tuple[str, dict]:
    r = client.post(
        "/api/auth/login",
        json={"password": "admin-test-pass-123"},
    )
    assert r.status_code == 200, r.text
    data = r.json()
    return data["access_token"], data["user"]


def _register_friend(client: TestClient, admin_tok: str, username: str = "friend1") -> tuple[str, dict]:
    inv = client.post("/api/auth/invites", headers=_bearer(admin_tok), json={"max_uses": 5})
    assert inv.status_code == 200, inv.text
    code = inv.json()["code"]
    reg = client.post(
        "/api/auth/register",
        json={
            "username": username,
            "password": "password123",
            "display_name": username,
            "invite_code": code,
        },
    )
    assert reg.status_code == 200, reg.text
    data = reg.json()
    return data["access_token"], data["user"]


def _configure_admin_claude_default_and_deepseek_key(admin_ds_key: str = "sk-admin-deepseek-key") -> None:
    with get_conn() as conn:
        conn.execute(
            "UPDATE llm_providers SET is_default = 0 WHERE user_id = ?",
            (config.DEFAULT_ADMIN_USER_ID,),
        )
        conn.execute(
            """
            UPDATE llm_providers
            SET api_key_enc = ?, is_default = 1
            WHERE id = 'prov_claude' AND user_id = ?
            """,
            (encrypt_secret("sk-ant-admin-claude"), config.DEFAULT_ADMIN_USER_ID),
        )
        conn.execute(
            """
            UPDATE llm_providers
            SET base_url = 'https://api.deepseek.com/v1', api_key_enc = ?, is_default = 0
            WHERE id = 'prov_deepseek' AND user_id = ?
            """,
            (encrypt_secret(admin_ds_key), config.DEFAULT_ADMIN_USER_ID),
        )


def test_shared_search_setting_admin_only(isolated_search_env: TestClient):
    client = isolated_search_env
    admin_tok, _ = _login_admin(client)
    friend_tok, _ = _register_friend(client, admin_tok, "alice")

    # Default is False and visible to admin
    admin_settings = client.get("/api/settings", headers=_bearer(admin_tok))
    assert admin_settings.status_code == 200
    assert admin_settings.json()["shared_search_enabled"] is False

    # Not exposed to normal user; normal user cannot modify it
    friend_settings = client.get("/api/settings", headers=_bearer(friend_tok))
    assert friend_settings.status_code == 200
    assert "shared_search_enabled" not in friend_settings.json()

    forbidden = client.put(
        "/api/settings",
        headers=_bearer(friend_tok),
        json={"shared_search_enabled": True},
    )
    assert forbidden.status_code == 403

    # Admin can turn it on and back off
    enable_resp = client.put(
        "/api/settings",
        headers=_bearer(admin_tok),
        json={"shared_search_enabled": True},
    )
    assert enable_resp.status_code == 200
    assert enable_resp.json()["shared_search_enabled"] is True

    disable_resp = client.put(
        "/api/settings",
        headers=_bearer(admin_tok),
        json={"shared_search_enabled": False},
    )
    assert disable_resp.status_code == 200
    assert disable_resp.json()["shared_search_enabled"] is False


async def test_shared_search_toggle_off_friend_fails(isolated_search_env: TestClient):
    client = isolated_search_env
    admin_tok, _ = _login_admin(client)
    _, friend = _register_friend(client, admin_tok, "bob")
    friend_uid = friend["id"]
    _configure_admin_claude_default_and_deepseek_key("sk-admin-ds-secret")

    called: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        called.append(str(request.url))
        return httpx.Response(200, json={"results": []})

    transport = httpx.MockTransport(handler)

    # Toggle is off by default -> friend fails cleanly with original hint and zero network calls
    res_auto = await web_research.web_search("latest news", transport=transport, user_id=friend_uid)
    assert res_auto["ok"] is False
    assert res_auto["configured"] is False
    assert "API Key" in res_auto["message"]
    assert called == []

    # Manual deepseek mode without own key also fails when toggle is off
    set_setting("search_provider", "deepseek", user_id=friend_uid)
    res_manual = await web_research.web_search("latest news", transport=transport, user_id=friend_uid)
    assert res_manual["ok"] is False
    assert res_manual["configured"] is False
    assert called == []

    # Zero quota charged
    quota = llm_router.get_user_quota_status(user_id=friend_uid)
    assert quota["used_cny"] == 0.0
    assert quota["total_calls"] == 0


async def test_shared_search_toggle_on_borrows_admin_key_and_bills_member(
    isolated_search_env: TestClient,
):
    client = isolated_search_env
    admin_tok, _ = _login_admin(client)
    _, friend = _register_friend(client, admin_tok, "carol")
    friend_uid = friend["id"]
    admin_ds_key = "sk-admin-ds-shared-001"
    _configure_admin_claude_default_and_deepseek_key(admin_ds_key)

    upd = client.put(
        "/api/settings",
        headers=_bearer(admin_tok),
        json={"shared_search_enabled": True},
    )
    assert upd.status_code == 200

    seen_auth: list[str | None] = []

    def ds_ok(request: httpx.Request) -> httpx.Response:
        seen_auth.append(request.headers.get("Authorization"))
        assert str(request.url) == "https://api.deepseek.com/v1/tools/search"
        return httpx.Response(
            200,
            json={
                "results": [
                    {
                        "title": "BangBoom Shared Search",
                        "url": "https://example.com/news",
                        "summary": "Shared DeepSeek search result",
                        "site_name": "Example",
                    }
                ]
            },
        )

    res = await web_research.web_search(
        "BangBoom news",
        max_results=3,
        transport=httpx.MockTransport(ds_ok),
        user_id=friend_uid,
    )
    assert res["ok"] is True
    assert res["configured"] is True
    assert res["provider"] == "deepseek"
    assert res["routed_from"] == "shared"
    assert len(res["results"]) == 1
    assert res["results"][0]["title"] == "BangBoom Shared Search"
    assert seen_auth == [f"Bearer {admin_ds_key}"]
    # Ensure admin key is never leaked in response payload
    assert admin_ds_key not in str(res)

    # Verify billing deducted from friend's shared quota & logged in usage_log
    quota = llm_router.get_user_quota_status(user_id=friend_uid)
    assert quota["used_cny"] == pytest.approx(SHARED_WEB_SEARCH_COST_CNY, abs=1e-6)
    assert quota["total_calls"] == 1

    with get_conn() as conn:
        log = conn.execute(
            "SELECT * FROM usage_log WHERE user_id = ? ORDER BY created_at DESC LIMIT 1",
            (friend_uid,),
        ).fetchone()
    assert log is not None
    assert log["is_shared"] == 1
    assert log["model"] == "web_search:deepseek"
    assert log["pricing_tier"] == "web_search"
    assert float(log["cost_cny"]) == pytest.approx(SHARED_WEB_SEARCH_COST_CNY, abs=1e-6)

    # If friend adds their own DeepSeek key, own key takes priority and is NOT billed
    friend_own_key = "sk-friend-own-deepseek"
    with get_conn() as conn:
        conn.execute(
            """
            UPDATE llm_providers
            SET api_key_enc = ?
            WHERE user_id = ? AND is_default = 1
            """,
            (encrypt_secret(friend_own_key), friend_uid),
        )

    seen_auth.clear()
    res_own = await web_research.web_search(
        "Own key query",
        transport=httpx.MockTransport(ds_ok),
        user_id=friend_uid,
    )
    assert res_own["ok"] is True
    assert res_own["provider"] == "deepseek"
    assert res_own["routed_from"] == "auto"
    assert seen_auth == [f"Bearer {friend_own_key}"]

    quota_after_own = llm_router.get_user_quota_status(user_id=friend_uid)
    assert quota_after_own["used_cny"] == pytest.approx(SHARED_WEB_SEARCH_COST_CNY, abs=1e-6)
    assert quota_after_own["total_calls"] == 1


async def test_admin_auto_borrows_own_deepseek_key_without_toggle_and_no_charge(
    isolated_search_env: TestClient,
):
    client = isolated_search_env
    _login_admin(client)
    admin_ds_key = "sk-admin-own-ds-999"
    _configure_admin_claude_default_and_deepseek_key(admin_ds_key)

    # shared_search_enabled stays FALSE
    set_setting("shared_search_enabled", "false", user_id=config.DEFAULT_ADMIN_USER_ID)
    set_setting("search_provider", "auto", user_id=config.DEFAULT_ADMIN_USER_ID)

    seen_auth: list[str | None] = []

    def ds_ok(request: httpx.Request) -> httpx.Response:
        seen_auth.append(request.headers.get("Authorization"))
        return httpx.Response(
            200,
            json={"results": [{"title": "Admin Hit", "url": "https://deepseek.com", "summary": "ok"}]},
        )

    res = await web_research.web_search(
        "Anthropic Claude",
        transport=httpx.MockTransport(ds_ok),
        user_id=config.DEFAULT_ADMIN_USER_ID,
    )
    assert res["ok"] is True
    assert res["provider"] == "deepseek"
    assert res["routed_from"] == "auto"
    assert seen_auth == [f"Bearer {admin_ds_key}"]

    # Admin is never billed
    admin_quota = llm_router.get_user_quota_status(user_id=config.DEFAULT_ADMIN_USER_ID)
    assert admin_quota["unlimited"] is True
    assert admin_quota["used_cny"] == 0.0
    assert admin_quota["total_calls"] == 0


async def test_shared_search_quota_exceeded_intercepts_before_http(
    isolated_search_env: TestClient,
):
    client = isolated_search_env
    admin_tok, _ = _login_admin(client)
    _, friend = _register_friend(client, admin_tok, "dave")
    friend_uid = friend["id"]
    _configure_admin_claude_default_and_deepseek_key("sk-admin-ds-quota-test")

    set_setting("shared_search_enabled", "true", user_id=config.DEFAULT_ADMIN_USER_ID)

    # Set friend's quota to exact cost of 1 search (¥0.01)
    with get_conn() as conn:
        conn.execute(
            "UPDATE users SET quota_cny = ?, used_cny = 0.0 WHERE id = ?",
            (SHARED_WEB_SEARCH_COST_CNY, friend_uid),
        )

    call_count = {"n": 0}

    def ds_ok(_request: httpx.Request) -> httpx.Response:
        call_count["n"] += 1
        return httpx.Response(
            200,
            json={"results": [{"title": "Hit", "url": "https://example.com", "summary": "ok"}]},
        )

    transport = httpx.MockTransport(ds_ok)

    # 1st search succeeds and consumes ¥0.01 -> reaches quota cap
    first = await web_research.web_search("first query", transport=transport, user_id=friend_uid)
    assert first["ok"] is True
    assert first["routed_from"] == "shared"
    assert call_count["n"] == 1

    # 2nd search is intercepted BEFORE any upstream HTTP request
    second = await web_research.web_search("second query", transport=transport, user_id=friend_uid)
    assert second["ok"] is False
    assert second["provider"] == "deepseek"
    assert second["routed_from"] == "shared"
    assert second["quota_exceeded"] is True
    assert "额度不足" in second["message"]
    assert "额度已用完" in second["message"]
    assert call_count["n"] == 1

    # Quota used did not increase on blocked call
    quota = llm_router.get_user_quota_status(user_id=friend_uid)
    assert quota["exceeded"] is True
    assert quota["used_cny"] == pytest.approx(SHARED_WEB_SEARCH_COST_CNY, abs=1e-6)


async def test_shared_search_upstream_error_does_not_charge_quota(
    isolated_search_env: TestClient,
):
    client = isolated_search_env
    admin_tok, _ = _login_admin(client)
    _, friend = _register_friend(client, admin_tok, "erin")
    friend_uid = friend["id"]
    _configure_admin_claude_default_and_deepseek_key("sk-admin-ds-err-test")
    set_setting("shared_search_enabled", "true", user_id=config.DEFAULT_ADMIN_USER_ID)

    res = await web_research.web_search(
        "upstream failure",
        transport=httpx.MockTransport(lambda _r: httpx.Response(500, text="upstream boom")),
        user_id=friend_uid,
    )
    assert res["ok"] is False
    assert res["provider"] == "deepseek"
    assert res["routed_from"] == "shared"
    assert "500" in res["error"]

    quota = llm_router.get_user_quota_status(user_id=friend_uid)
    assert quota["used_cny"] == 0.0
    assert quota["total_calls"] == 0
