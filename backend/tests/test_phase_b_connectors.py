from __future__ import annotations

import base64
import hashlib
import json
from datetime import timedelta
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import httpx
import pytest
from fastapi.testclient import TestClient

from app import config
from app.db.database import get_conn, init_db
from app.main import app
from app.services import agent_runner, connectors, security
from app.services.tools import ToolExecContext, execute_tool
from app.services.web_research import SSRFBlockedError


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
    monkeypatch.setenv("ADMIN_PASSWORD", "phase-b-test-pw")
    monkeypatch.setenv("JWT_SECRET", "phase-b-jwt-secret-value-for-testing-1234567890")
    monkeypatch.setenv("FERNET_KEY", "phase-b-fernet-passphrase-for-connector-tests")
    security.reset_rate_limiter()
    init_db()
    with TestClient(app) as client:
        yield client, data_dir


def _login_headers(client: TestClient) -> dict[str, str]:
    resp = client.post("/api/auth/login", json={"password": "phase-b-test-pw"})
    assert resp.status_code == 200, resp.text
    return {"Authorization": f"Bearer {resp.json()['access_token']}"}


def _enable_mock_provider(client: TestClient, headers: dict[str, str]) -> None:
    res = client.put(
        "/api/settings/providers/prov_deepseek",
        headers=headers,
        json={"api_key": "sk-mock-deepseek-key", "is_default": True},
    )
    assert res.status_code == 200, res.text


def test_connectors_schema_idempotency_and_crud_masking(isolated_env):
    client, _ = isolated_env

    # Calling init_db() a second time must be strictly idempotent.
    init_db()
    with get_conn() as conn:
        tables = {
            r["name"]
            for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
        }
    assert {"connectors", "oauth_states"}.issubset(tables)

    # Auth required on every connector management endpoint.
    assert client.get("/api/connectors").status_code == 401
    assert client.post("/api/connectors", json={}).status_code == 401
    assert client.post("/api/connectors/conn_missing/test").status_code == 401
    assert client.post("/api/connectors/conn_missing/oauth/start").status_code == 401
    assert client.delete("/api/connectors/conn_missing").status_code == 401

    headers = _login_headers(client)
    raw_pat = "ghp_VerySecretPhaseBToken1234567890"
    raw_client_secret = "ClientSecret_PhaseB_NeverLeak_987654"

    created = client.post(
        "/api/connectors",
        headers=headers,
        json={
            "provider": "github",
            "label": "主力 GitHub",
            "auth_kind": "api_token",
            "api_token": raw_pat,
            "client_secret": raw_client_secret,
            "account_meta": {"login": "octocat", "access_token": raw_pat},
        },
    )
    assert created.status_code == 200, created.text
    c_body = created.json()
    conn_id = c_body["id"]

    # Raw secret NEVER appears in POST response, GET list, DB plaintext columns, or prompt summary.
    assert raw_pat not in json.dumps(c_body, ensure_ascii=False)
    assert raw_client_secret not in json.dumps(c_body, ensure_ascii=False)
    assert c_body["has_access_token"] is True
    assert c_body["token_masked"] == security.mask_secret(raw_pat)
    assert "access_token" not in c_body["account_meta"]

    with get_conn() as conn:
        row = conn.execute("SELECT * FROM connectors WHERE id = ?", (conn_id,)).fetchone()
    assert raw_pat not in (row["access_token_enc"] or "")
    assert raw_client_secret not in (row["client_secret_enc"] or "")
    assert security.decrypt_secret(row["access_token_enc"]) == raw_pat

    listed = client.get("/api/connectors", headers=headers)
    assert listed.status_code == 200, listed.text
    listed_json = json.dumps(listed.json(), ensure_ascii=False)
    assert raw_pat not in listed_json
    assert raw_client_secret not in listed_json
    assert {c["provider"] for c in listed.json()["catalog"]} >= {
        "github",
        "notion",
        "feishu",
        "generic_oauth2",
    }

    single = connectors.get_connector_masked(conn_id)
    assert single is not None
    assert raw_pat not in json.dumps(single, ensure_ascii=False)

    summary = connectors.build_connectors_prompt_summary()
    assert conn_id in summary
    assert "主力 GitHub" in summary
    assert raw_pat not in summary
    assert raw_client_secret not in summary

    # Errors from invalid test call must not leak raw tokens.
    async def boom_transport(_req: httpx.Request) -> httpx.Response:
        return httpx.Response(500, text=f"Upstream rejected token {raw_pat} Bearer {raw_pat}")

    err_res = connectors.scrub_secrets(
        f"error with {raw_pat} and Bearer {raw_client_secret}",
        extra_secrets=[raw_pat, raw_client_secret],
    )
    assert raw_pat not in err_res
    assert raw_client_secret not in err_res

    import asyncio

    test_err = asyncio.run(
        connectors.test_connector(conn_id, transport=httpx.MockTransport(boom_transport))
    )
    assert test_err["ok"] is False
    assert raw_pat not in json.dumps(test_err, ensure_ascii=False)

    # Delete removes record and cascades.
    deleted = client.delete(f"/api/connectors/{conn_id}", headers=headers)
    assert deleted.status_code == 200
    assert deleted.json() == {"ok": True, "deleted_id": conn_id}
    assert client.get("/api/connectors", headers=headers).json()["connectors"] == []
    assert client.delete(f"/api/connectors/{conn_id}", headers=headers).status_code == 404


def test_connectors_ssrf_blocking(isolated_env):
    client, _ = isolated_env
    headers = _login_headers(client)

    blocked_urls = [
        "http://127.0.0.1:8080",
        "http://169.254.169.254/latest/meta-data/",
        "http://100.100.100.200/latest/meta-data/",
        "http://10.0.0.1/internal",
        "http://[::1]:8000",
        "file:///etc/passwd",
        "https://api.github.com@127.0.0.1",
        "https://api.github.com.evil.example.com",
    ]
    for bad_url in blocked_urls:
        if bad_url == "https://api.github.com.evil.example.com":
            # Verify host-allowlist does not treat prefix-spoofed domain as built-in.
            assert connectors._is_builtin_https_url("github", bad_url) is False
            continue
        resp = client.post(
            "/api/connectors",
            headers=headers,
            json={
                "provider": "github",
                "label": "SSRF Test",
                "auth_kind": "api_token",
                "api_token": "ghp_1234567890abcdef",
                "base_url": bad_url,
            },
        )
        assert resp.status_code == 400, f"Expected 400 for {bad_url}, got {resp.status_code}: {resp.text}"

    # Direct service-level check on metadata URL & generic_oauth2 URLs.
    with pytest.raises(SSRFBlockedError):
        connectors.create_connector(
            "generic_oauth2",
            "Bad OAuth",
            "oauth2_pkce",
            client_id="cid",
            account_meta={
                "authorize_url": "http://169.254.169.254/auth",
                "token_url": "http://127.0.0.1/token",
            },
        )


async def test_connectors_redirect_ssrf_blocked(isolated_env):
    connectors.create_connector(
        "github",
        "Redirect GH",
        "api_token",
        api_token="ghp_RedirectSecretToken12345",
    )
    conn_id = connectors.list_connectors_masked()[0]["id"]

    def redirect_to_loopback(_req: httpx.Request) -> httpx.Response:
        return httpx.Response(302, headers={"Location": "http://127.0.0.1/admin"})

    with pytest.raises(SSRFBlockedError):
        await connectors.execute_connector_action(
            conn_id,
            "whoami",
            {},
            transport=httpx.MockTransport(redirect_to_loopback),
        )


async def test_oauth_pkce_s256_replay_expiry_and_safe_callback_html(isolated_env, monkeypatch):
    client, _ = isolated_env
    headers = _login_headers(client)

    created = client.post(
        "/api/connectors",
        headers=headers,
        json={
            "provider": "github",
            "label": "OAuth GitHub",
            "auth_kind": "oauth2_pkce",
            "client_id": "Iv1.testclientid123",
            "client_secret": "oauth-client-secret-should-not-leak",
            "scopes": ["read:user", "repo"],
        },
    )
    assert created.status_code == 200, created.text
    conn_id = created.json()["id"]
    assert created.json()["status"] == "pending_oauth"

    started = client.post(
        f"/api/connectors/{conn_id}/oauth/start",
        headers=headers,
        json={"redirect_uri": "https://mordanours.site/api/connectors/oauth/callback"},
    )
    assert started.status_code == 200, started.text
    start_data = started.json()
    assert start_data["ok"] is True

    parsed = urlparse(start_data["authorize_url"])
    qs = parse_qs(parsed.query)
    assert qs["code_challenge_method"] == ["S256"]
    assert qs["state"] == [start_data["state"]]
    assert qs["client_id"] == ["Iv1.testclientid123"]
    challenge = qs["code_challenge"][0]

    # Stored code_verifier must be encrypted in SQLite and match SHA-256 S256 challenge.
    with get_conn() as conn:
        st_row = conn.execute(
            "SELECT * FROM oauth_states WHERE state = ?",
            (start_data["state"],),
        ).fetchone()
    verifier = security.decrypt_secret(st_row["code_verifier_enc"])
    assert verifier != st_row["code_verifier_enc"]
    expected_challenge = (
        base64.urlsafe_b64encode(hashlib.sha256(verifier.encode("ascii")).digest())
        .rstrip(b"=")
        .decode("ascii")
    )
    assert challenge == expected_challenge

    # Successful callback via router (NO bearer auth header) exchanges token and returns clean HTML.
    exchanged_access = "gho_SuperSecretOAuthAccessToken99999"
    exchanged_refresh = "ghr_SuperSecretOAuthRefreshToken88888"
    seen_verifiers: list[str] = []

    orig_complete = connectors.complete_oauth_pkce

    async def mocked_complete(state: str, code: str, transport=None):
        def token_handler(request: httpx.Request) -> httpx.Response:
            body_params = parse_qs(request.content.decode("utf-8"))
            seen_verifiers.extend(body_params.get("code_verifier", []))
            return httpx.Response(
                200,
                json={
                    "access_token": exchanged_access,
                    "refresh_token": exchanged_refresh,
                    "token_type": "bearer",
                    "scope": "read:user repo",
                    "expires_in": 3600,
                },
            )

        return await orig_complete(
            state=state,
            code=code,
            transport=httpx.MockTransport(token_handler),
        )

    from app.routers import connectors as connectors_router

    monkeypatch.setattr(connectors_router, "complete_oauth_pkce", mocked_complete)

    cb_ok = client.get(
        "/api/connectors/oauth/callback",
        params={"code": "auth-code-123", "state": start_data["state"]},
    )
    assert cb_ok.status_code == 200
    assert cb_ok.headers["cache-control"] == "no-store"
    assert cb_ok.headers["referrer-policy"] == "no-referrer"
    assert cb_ok.headers["x-content-type-options"] == "nosniff"
    assert seen_verifiers == [verifier]
    assert exchanged_access not in cb_ok.text
    assert exchanged_refresh not in cb_ok.text
    assert verifier not in cb_ok.text
    assert "oauth-client-secret-should-not-leak" not in cb_ok.text
    assert "window.close()" in cb_ok.text

    # Replaying the exact same state MUST be rejected (single-use CSRF/replay guard).
    cb_replay = client.get(
        "/api/connectors/oauth/callback",
        params={"code": "auth-code-123", "state": start_data["state"]},
    )
    assert cb_replay.status_code == 400
    assert "防重放" in cb_replay.text or "已被使用" in cb_replay.text
    assert exchanged_access not in cb_replay.text

    # Connector now connected & masked.
    listed = client.get("/api/connectors", headers=headers).json()["connectors"]
    rec = next(c for c in listed if c["id"] == conn_id)
    assert rec["status"] == "connected"
    assert rec["has_access_token"] is True
    assert rec["has_refresh_token"] is True
    assert rec["token_masked"] == security.mask_secret(exchanged_access)
    assert exchanged_access not in json.dumps(rec, ensure_ascii=False)

    # Expired state MUST be rejected.
    started_exp = client.post(f"/api/connectors/{conn_id}/oauth/start", headers=headers)
    exp_state = started_exp.json()["state"]
    past_iso = (config.now_cst() - timedelta(minutes=15)).isoformat(timespec="seconds")
    with get_conn() as conn:
        conn.execute("UPDATE oauth_states SET expires_at = ? WHERE state = ?", (past_iso, exp_state))

    cb_exp = client.get(
        "/api/connectors/oauth/callback",
        params={"code": "late-code", "state": exp_state},
    )
    assert cb_exp.status_code == 400
    assert "过期" in cb_exp.text
    assert exchanged_access not in cb_exp.text


def test_is_write_action_fail_closed():
    # Known read actions -> False
    assert connectors.is_write_action("github", "whoami") is False
    assert connectors.is_write_action("github", "list_repos") is False
    assert connectors.is_write_action("notion", "search") is False
    assert connectors.is_write_action("notion", "read_page") is False
    assert connectors.is_write_action("feishu", "whoami") is False
    assert connectors.is_write_action("feishu", "list_tasks") is False

    # Known write actions -> True
    assert connectors.is_write_action("github", "create_issue") is True
    assert connectors.is_write_action("notion", "create_page") is True
    assert connectors.is_write_action("feishu", "send_message") is True

    # Prefix-based write verbs & unknown/empty actions/providers -> True (fail-closed)
    for verb in (
        "create_foo",
        "update_bar",
        "delete_baz",
        "send_alert",
        "post_comment",
        "write_file",
        "put_item",
        "patch_row",
        "remove_member",
        "archive_repo",
        "close_issue",
        "merge_pr",
        "mystery_action",
        "",
    ):
        assert connectors.is_write_action("github", verb) is True, verb
    assert connectors.is_write_action("unknown_provider", "whoami") is True


async def test_connector_call_read_immediate_and_write_requires_l2_approval(isolated_env, monkeypatch):
    client, _ = isolated_env
    headers = _login_headers(client)
    _enable_mock_provider(client, headers)

    raw_pat = "ghp_ConnectorCallSecretToken12345678"
    conn = connectors.create_connector(
        "github",
        "Work GH",
        "api_token",
        api_token=raw_pat,
    )
    conn_id = conn["id"]

    with get_conn() as conn_db:
        conn_db.execute(
            "INSERT INTO messages (id, space_id, task_id, role, content, attachments_json, created_at) VALUES ('msg_conn_1', NULL, 'tsk_conn', 'user', '查看仓库并提 Issue', '[]', ?)",
            (config.now_cst_iso(),),
        )
        conn_db.execute(
            "INSERT INTO tasks (id, space_id, title, kind, status, steps_json, created_at) VALUES ('tsk_conn', NULL, 'connector call', 'chat_agent', 'running', '[]', ?)",
            (config.now_cst_iso(),),
        )

    calls: list[tuple[str, str, dict]] = []

    def gh_handler(request: httpx.Request) -> httpx.Response:
        assert request.headers["Authorization"] == f"Bearer {raw_pat}"
        if request.method == "GET" and request.url.path == "/user/repos":
            calls.append(("GET", request.url.path, {}))
            return httpx.Response(200, json=[{"name": "mini-muse", "private": True}])
        if request.method == "POST" and request.url.path == "/repos/alice/mini-muse/issues":
            body = json.loads(request.content.decode("utf-8"))
            calls.append(("POST", request.url.path, body))
            return httpx.Response(
                201,
                json={"number": 42, "title": body["title"], "html_url": "https://github.com/alice/mini-muse/issues/42"},
            )
        return httpx.Response(404, json={"message": "not found"})

    mock_transport = httpx.MockTransport(gh_handler)

    # Read action runs immediately via agent tool execution.
    read_res = await execute_tool(
        "connector_call",
        {"connector_id": conn_id, "action": "list_repos", "params": {"per_page": 5}},
        ToolExecContext(task_id="tsk_conn", transport=mock_transport),
    )
    assert read_res["ok"] is True
    assert read_res["data"][0]["name"] == "mini-muse"
    assert calls == [("GET", "/user/repos", {})]
    assert raw_pat not in json.dumps(read_res, ensure_ascii=False)

    # Write action via run_agent_task creates Sentinel L2 approval and does NOT execute POST yet.
    turn = {"n": 0}

    def llm_mock(request: httpx.Request) -> httpx.Response:
        assert raw_pat not in request.content.decode("utf-8", errors="replace")
        turn["n"] += 1
        if turn["n"] == 1:
            args = json.dumps(
                {
                    "connector_id": conn_id,
                    "action": "create_issue",
                    "params": {
                        "owner": "alice",
                        "repo": "mini-muse",
                        "title": "Phase B 核查问题",
                        "body": "测试审批门控",
                        "api_token": "should-be-stripped",
                    },
                },
                ensure_ascii=False,
            )
            sse = (
                f'data: {json.dumps({"choices": [{"delta": {"tool_calls": [{"index": 0, "id": "cc1", "function": {"name": "connector_call", "arguments": args}}]}}]}, ensure_ascii=False)}\n'
                "data: [DONE]\n\n"
            )
        else:
            sse = 'data: {"choices":[{"delta":{"content":"创建 Issue 已提交 Sentinel 审批。"}}]}\ndata: [DONE]\n\n'
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=sse.encode("utf-8"))

    run_res = await agent_runner.run_agent_task(
        task_id="tsk_conn",
        space_id=None,
        user_msg_id="msg_conn_1",
        transport=httpx.MockTransport(llm_mock),
    )
    assert run_res["status"] == "waiting_approval"
    assert len(calls) == 1  # POST has NOT fired yet!

    act = client.get("/api/activity", headers=headers).json()
    apr = next(a for a in act["approvals"] if a["action_type"] == "connector_call" and a["status"] == "pending")
    assert "api_token" not in apr["payload"].get("params", {})
    assert raw_pat not in json.dumps(apr, ensure_ascii=False)

    # Wire MockTransport into execute_connector_action for approval resolution.
    orig_exec = connectors.execute_connector_action

    async def exec_with_mock(cid: str, act_name: str, params=None, transport=None):
        return await orig_exec(cid, act_name, params, transport=transport or mock_transport)

    monkeypatch.setattr(connectors, "execute_connector_action", exec_with_mock)

    resolved = client.post(
        f"/api/approvals/{apr['id']}/resolve",
        headers=headers,
        json={"decision": "approve"},
    )
    assert resolved.status_code == 200, resolved.text
    rbody = resolved.json()
    assert rbody["approval"]["status"] == "approved"
    assert rbody["result"]["executed"] is True
    assert rbody["result"]["ok"] is True
    assert rbody["result"]["result"]["data"]["number"] == 42
    assert raw_pat not in json.dumps(rbody, ensure_ascii=False)
    assert len(calls) == 2
    assert calls[1][0] == "POST"
    assert calls[1][1] == "/repos/alice/mini-muse/issues"
    assert calls[1][2]["title"] == "Phase B 核查问题"


async def test_mock_transport_github_notion_feishu_actions(isolated_env):
    # 1. GitHub: whoami, list_repos, create_issue
    gh_token = "ghp_MockGitHubTokenABCDE123456"
    gh = connectors.create_connector("github", "GH", "api_token", api_token=gh_token)

    def gh_handler(request: httpx.Request) -> httpx.Response:
        assert request.headers["Authorization"] == f"Bearer {gh_token}"
        assert request.headers["Accept"] == "application/vnd.github+json"
        if request.url.path == "/user":
            return httpx.Response(200, json={"login": "muse-user", "id": 1})
        if request.url.path == "/user/repos":
            return httpx.Response(200, json=[{"name": "repo-a"}])
        if request.method == "POST" and request.url.path == "/repos/muse-user/repo-a/issues":
            payload = json.loads(request.content.decode("utf-8"))
            assert payload["title"] == "Bug report"
            return httpx.Response(201, json={"number": 7, "title": "Bug report"})
        return httpx.Response(404)

    gh_t = httpx.MockTransport(gh_handler)
    assert (await connectors.execute_connector_action(gh["id"], "whoami", {}, transport=gh_t))["data"]["login"] == "muse-user"
    assert (await connectors.execute_connector_action(gh["id"], "list_repos", {}, transport=gh_t))["data"][0]["name"] == "repo-a"
    assert (
        await connectors.execute_connector_action(
            gh["id"],
            "create_issue",
            {"owner": "muse-user", "repo": "repo-a", "title": "Bug report"},
            transport=gh_t,
        )
    )["data"]["number"] == 7

    # 2. Notion: search, create_page (checks Notion-Version: 2022-06-28)
    nt_token = "ntn_MockNotionTokenABCDE123456"
    nt = connectors.create_connector("notion", "Notion", "api_token", api_token=nt_token)

    def nt_handler(request: httpx.Request) -> httpx.Response:
        assert request.headers["Authorization"] == f"Bearer {nt_token}"
        assert request.headers["Notion-Version"] == "2022-06-28"
        if request.method == "POST" and request.url.path == "/v1/search":
            body = json.loads(request.content.decode("utf-8"))
            assert body["query"] == "World Model"
            return httpx.Response(200, json={"results": [{"id": "pg-1"}]})
        if request.method == "POST" and request.url.path == "/v1/pages":
            body = json.loads(request.content.decode("utf-8"))
            assert body["parent"] == {"page_id": "11111111-1111-1111-1111-111111111111"}
            return httpx.Response(200, json={"id": "pg-new"})
        return httpx.Response(404)

    nt_t = httpx.MockTransport(nt_handler)
    assert (await connectors.execute_connector_action(nt["id"], "search", {"query": "World Model"}, transport=nt_t))["data"]["results"][0]["id"] == "pg-1"
    assert (
        await connectors.execute_connector_action(
            nt["id"],
            "create_page",
            {"parent_page_id": "11111111-1111-1111-1111-111111111111", "title": "研究笔记"},
            transport=nt_t,
        )
    )["data"]["id"] == "pg-new"

    # 3. Feishu: app_id/app_secret auto tenant_access_token exchange, whoami, send_message
    fs_secret = "feishu-app-secret-never-leak-999"
    fs_tenant_token = "t-tenant-secret-token-888888"
    fs = connectors.create_connector(
        "feishu",
        "飞书机器人",
        "api_token",
        app_id="cli_test123",
        app_secret=fs_secret,
    )
    token_exchanges = 0

    def fs_handler(request: httpx.Request) -> httpx.Response:
        nonlocal token_exchanges
        if request.url.path == "/open-apis/auth/v3/tenant_access_token/internal":
            token_exchanges += 1
            body = json.loads(request.content.decode("utf-8"))
            assert body == {"app_id": "cli_test123", "app_secret": fs_secret}
            return httpx.Response(200, json={"code": 0, "tenant_access_token": fs_tenant_token, "expire": 7200})
        assert request.headers["Authorization"] == f"Bearer {fs_tenant_token}"
        if request.method == "GET" and request.url.path == "/open-apis/bot/v3/info":
            return httpx.Response(200, json={"code": 0, "bot": {"app_name": "MiniMuseBot", "open_id": "ou_bot"}})
        if request.method == "POST" and request.url.path == "/open-apis/im/v1/messages":
            assert request.url.params["receive_id_type"] == "open_id"
            body = json.loads(request.content.decode("utf-8"))
            assert body["receive_id"] == "ou_user"
            assert json.loads(body["content"]) == {"text": "你好，世界"}
            return httpx.Response(200, json={"code": 0, "data": {"message_id": "om_123"}})
        return httpx.Response(404)

    fs_t = httpx.MockTransport(fs_handler)
    fs_who = await connectors.execute_connector_action(fs["id"], "whoami", {}, transport=fs_t)
    assert fs_who["ok"] is True
    assert fs_who["data"]["bot"]["app_name"] == "MiniMuseBot"
    assert fs_secret not in json.dumps(fs_who, ensure_ascii=False)
    assert fs_tenant_token not in json.dumps(fs_who, ensure_ascii=False)

    fs_send = await connectors.execute_connector_action(
        fs["id"],
        "send_message",
        {"receive_id": "ou_user", "text": "你好，世界"},
        transport=fs_t,
    )
    assert fs_send["ok"] is True
    assert fs_send["data"]["data"]["message_id"] == "om_123"
    assert token_exchanges == 1  # Cached encrypted token reused!


async def test_feishu_text_autowrap_230001_and_sentinel_context_receipts(isolated_env, monkeypatch):
    from app.db.database import new_id
    from app.services import context_builder, tools

    client, _ = isolated_env
    headers = _login_headers(client)

    fs = connectors.create_connector(
        "feishu",
        "飞书提醒助手",
        "api_token",
        api_token="t-feishu-mock-token-secret-xyz",
    )

    seen_contents: list[str] = []
    mode = {"fail_230001": False}

    def fs_handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/open-apis/im/v1/messages"
        body = json.loads(request.content.decode("utf-8"))
        seen_contents.append(body["content"])
        if mode["fail_230001"]:
            return httpx.Response(200, json={"code": 230001, "msg": "param invalid"})
        return httpx.Response(200, json={"code": 0, "data": {"message_id": "om_wrap_ok"}})

    fs_t = httpx.MockTransport(fs_handler)

    # 1. Plain string `content` with msg_type="text" is auto-wrapped to {"text": ...}
    r_plain = await connectors.execute_connector_action(
        fs["id"],
        "send_message",
        {"receive_id": "ou_user", "msg_type": "text", "content": "纯文本容错测试"},
        transport=fs_t,
    )
    assert r_plain["ok"] is True
    assert json.loads(seen_contents[-1]) == {"text": "纯文本容错测试"}

    # 2. Pre-formatted JSON string is NOT double-wrapped
    r_json = await connectors.execute_connector_action(
        fs["id"],
        "send_message",
        {"receive_id": "ou_user", "msg_type": "text", "content": '{"text": "已格式化的消息"}'},
        transport=fs_t,
    )
    assert r_json["ok"] is True
    assert json.loads(seen_contents[-1]) == {"text": "已格式化的消息"}

    # 3. JSON-quoted string literal is cleanly wrapped once
    r_q = await connectors.execute_connector_action(
        fs["id"],
        "send_message",
        {"receive_id": "ou_user", "content": '"带引号的纯文本"'},
        transport=fs_t,
    )
    assert r_q["ok"] is True
    assert json.loads(seen_contents[-1]) == {"text": "带引号的纯文本"}

    # 4. Feishu business error code != 0 even on HTTP 200 -> ok=False with feishu_code
    mode["fail_230001"] = True
    r_err = await connectors.execute_connector_action(
        fs["id"],
        "send_message",
        {"receive_id": "ou_user", "content": "会触发模拟230001"},
        transport=fs_t,
    )
    assert r_err["ok"] is False
    assert r_err["feishu_code"] == 230001
    assert "230001" in r_err["error"]

    # 5. Deduplicate identical pending Sentinel L2 approvals (prevents opening 5 identical cards)
    notify_calls = 0

    async def fake_notify(**_kwargs):
        nonlocal notify_calls
        notify_calls += 1
        return {"succeeded_external": 0, "errors": [], "all_external_failed": False}

    monkeypatch.setattr(tools, "dispatch_notification", fake_notify)

    tsk_id = new_id("tsk")
    with get_conn() as conn:
        conn.execute(
            "INSERT INTO tasks (id, title, kind, status, created_at) VALUES (?, 'feishu', 'chat_agent', 'running', ?)",
            (tsk_id, config.now_cst_iso()),
        )
    ctx = ToolExecContext(task_id=tsk_id)
    call_args = {
        "connector_id": fs["id"],
        "action": "send_message",
        "params": {"receive_id": "ou_user", "msg_type": "text", "content": "早报送达"},
    }
    res1 = await execute_tool("connector_call", call_args, ctx)
    res2 = await execute_tool("connector_call", call_args, ctx)
    assert res1["intercepted_by_sentinel"] is True
    assert res2["intercepted_by_sentinel"] is True
    assert res2["deduplicated"] is True
    assert res2["approval_id"] == res1["approval_id"]
    assert notify_calls == 1

    with get_conn() as conn:
        pend_cnt = conn.execute("SELECT COUNT(*) FROM approvals WHERE status = 'pending'").fetchone()[0]
    assert pend_cnt == 1

    # Context prompt clearly shows PENDING before resolution
    msgs_pending = context_builder.build_agent_messages()
    sys_pending = msgs_pending[0]["content"]
    assert res1["approval_id"] in sys_pending
    assert "status=PENDING" in sys_pending

    # 6. Resolve approval -> simulate upstream execution failure (e.g. 230001) and verify AI context sees APPROVED_FAILED
    orig_exec = connectors.execute_connector_action

    async def mocked_resolve_fail(connector_id, action, params=None, transport=None):
        return await orig_exec(connector_id, action, params, transport=fs_t)

    monkeypatch.setattr(connectors, "execute_connector_action", mocked_resolve_fail)
    r_resolve_fail = client.post(
        f"/api/approvals/{res1['approval_id']}/resolve",
        headers=headers,
        json={"decision": "approve"},
    )
    assert r_resolve_fail.status_code == 200
    assert r_resolve_fail.json()["result"]["ok"] is False

    msgs_after_fail = context_builder.build_agent_messages()
    sys_fail = msgs_after_fail[0]["content"]
    assert res1["approval_id"] in sys_fail
    assert "APPROVED_FAILED" in sys_fail
    assert "230001" in sys_fail
    assert "t-feishu-mock-token-secret-xyz" not in sys_fail

    # 7. Create another approval after previous was resolved -> succeeds and context shows APPROVED_SUCCEEDED + receipt
    mode["fail_230001"] = False
    res3 = await execute_tool(
        "connector_call",
        {
            "connector_id": fs["id"],
            "action": "send_message",
            "params": {"receive_id": "ou_user", "msg_type": "text", "content": "第二次发送"},
        },
        ctx,
    )
    assert res3["approval_id"] != res1["approval_id"]
    r_resolve_ok = client.post(
        f"/api/approvals/{res3['approval_id']}/resolve",
        headers=headers,
        json={"decision": "approve"},
    )
    assert r_resolve_ok.status_code == 200
    assert r_resolve_ok.json()["result"]["ok"] is True

    msgs_after_ok = context_builder.build_agent_messages()
    sys_ok = msgs_after_ok[0]["content"]
    assert res3["approval_id"] in sys_ok
    assert "APPROVED_SUCCEEDED" in sys_ok
    assert "om_wrap_ok" in sys_ok
    assert "t-feishu-mock-token-secret-xyz" not in sys_ok
