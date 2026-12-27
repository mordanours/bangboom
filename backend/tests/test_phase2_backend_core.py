from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app import config
from app.db.database import get_conn, init_db
from app.main import app
from app.routers import auth as auth_router
from app.routers import vault as vault_router
from app.services import promoter, sandbox_runner, security, space_app_store, vault


@pytest.fixture()
def isolated_env(tmp_path: Path, monkeypatch):
    data_dir = tmp_path / "data"
    monkeypatch.setattr(config, "DATA_DIR", data_dir)
    monkeypatch.setattr(config, "DB_DIR", data_dir / "db")
    monkeypatch.setattr(config, "DB_PATH", data_dir / "db" / "muse.sqlite")
    monkeypatch.setattr(config, "MEMORY_DIR", data_dir / "memory")
    monkeypatch.setattr(config, "PROFILE_PATH", data_dir / "memory" / "profile.md")
    monkeypatch.setattr(config, "FILES_DIR", data_dir / "files")
    monkeypatch.setattr(config, "GENERAL_FILES_DIR", data_dir / "files" / "general")
    monkeypatch.setattr(config, "SPACES_FILES_DIR", data_dir / "files" / "spaces")
    monkeypatch.setenv("ADMIN_PASSWORD", "test-secret-pw")
    monkeypatch.setenv("JWT_SECRET", "super-secret-jwt-value-for-testing-only-12345")
    monkeypatch.setenv("FERNET_KEY", "test-fernet-passphrase-for-sandbox-check")
    security.reset_rate_limiter()
    init_db()
    with TestClient(app) as client:
        yield client, data_dir


def _login_headers(client: TestClient, pw: str = "test-secret-pw") -> dict[str, str]:
    resp = client.post("/api/auth/login", json={"password": pw})
    assert resp.status_code == 200, resp.text
    return {"Authorization": f"Bearer {resp.json()['access_token']}"}


def test_vault_crud_encryption_and_masking(isolated_env):
    _main_client, _ = isolated_env

    # Mount vault router alongside auth router so main.py remains untouched in this slice.
    vault_app = FastAPI()
    vault_app.include_router(auth_router.router)
    vault_app.include_router(vault_router.router)

    with TestClient(vault_app) as vclient:
        assert vclient.get("/api/vault").status_code == 401
        headers = _login_headers(vclient)

        raw_user = "alice.researcher@example.com"
        raw_secret = "TopSecret-Pass-987654"
        created = vclient.post(
            "/api/vault",
            headers=headers,
            json={
                "label": "学术数据库账号",
                "domain": "scholar.example.org",
                "username": raw_user,
                "secret": raw_secret,
                "notes": "仅用于文献下载",
            },
        )
        assert created.status_code == 200, created.text
        item = created.json()
        cred_id = item["id"]

        # Plaintext must never leak in API responses
        serialized = json.dumps(item, ensure_ascii=False)
        assert raw_user not in serialized
        assert raw_secret not in serialized
        assert item["has_secret"] is True
        assert item["username_masked"] == "ali****.com"
        assert item["secret_masked"] == "Top****7654"

        # Confirm encrypted in SQLite
        with get_conn() as conn:
            row = conn.execute(
                "SELECT username_enc, secret_enc FROM credential_vault WHERE id = ?",
                (cred_id,),
            ).fetchone()
        assert row["username_enc"] and raw_user not in row["username_enc"]
        assert row["secret_enc"] and raw_secret not in row["secret_enc"]

        # GET list returns masked entries only
        listed = vclient.get("/api/vault", headers=headers)
        assert listed.status_code == 200
        creds = listed.json()["credentials"]
        assert len(creds) == 1
        assert raw_secret not in json.dumps(creds)

        # Service helpers: masked vs Sentinel-only plain
        assert len(vault.list_vault_credentials_masked()) == 1
        plain = vault.get_vault_credential_plain(cred_id)
        assert plain is not None
        assert plain["username"] == raw_user
        assert plain["secret"] == raw_secret

        # Missing space rejected cleanly
        bad_space = vclient.post(
            "/api/vault",
            headers=headers,
            json={"label": "Bad", "space_id": "spc_missing"},
        )
        assert bad_space.status_code == 404

        # Delete credential
        deleted = vclient.delete(f"/api/vault/{cred_id}", headers=headers)
        assert deleted.status_code == 200
        assert deleted.json()["deleted_id"] == cred_id
        assert vclient.get("/api/vault", headers=headers).json()["credentials"] == []
        assert vclient.delete(f"/api/vault/{cred_id}", headers=headers).status_code == 404


def test_space_micro_app_endpoints_and_board_state_preservation(isolated_env):
    client, data_dir = isolated_env
    headers = _login_headers(client)

    created = client.post(
        "/api/spaces",
        headers=headers,
        json={"name": "微应用空间", "description": "测试微应用与状态保留"},
    )
    assert created.status_code == 200
    space = created.json()
    space_id = space["id"]
    slug = space["slug"]

    # Initially no app.html
    app_res = client.get(f"/api/spaces/{space_id}/app", headers=headers)
    assert app_res.status_code == 200
    assert app_res.json() == {"space_id": space_id, "has_app": False, "html": ""}

    # Save custom app.html
    custom_html = "<!DOCTYPE html><html><body><h1>Custom Space</h1></body></html>"
    put_res = client.put(
        f"/api/spaces/{space_id}/app",
        headers=headers,
        json={"html": custom_html},
    )
    assert put_res.status_code == 200
    assert put_res.json() == {"ok": True, "space_id": space_id, "has_app": True}
    assert (data_dir / "files" / "spaces" / slug / "app.html").read_text(encoding="utf-8") == custom_html

    app_res2 = client.get(f"/api/spaces/{space_id}/app", headers=headers)
    assert app_res2.status_code == 200
    assert app_res2.json()["has_app"] is True
    assert app_res2.json()["html"] == custom_html

    # PATCH board.app_state preserves checklist, and PATCH checklist preserves board.app_state
    p1 = client.patch(
        f"/api/spaces/{space_id}",
        headers=headers,
        json={"board": {"checklist": [{"id": "chk_1", "text": "完成初稿", "done": False}], "key_facts": ["事实A"]}},
    )
    assert p1.status_code == 200

    p2 = client.patch(
        f"/api/spaces/{space_id}",
        headers=headers,
        json={"board": {"app_state": {"scratchpad": "临时草稿", "tab": "overview"}}},
    )
    assert p2.status_code == 200
    b2 = p2.json()["board"]
    assert b2["checklist"] == [{"id": "chk_1", "text": "完成初稿", "done": False}]
    assert b2["key_facts"] == ["事实A"]
    assert b2["app_state"] == {"scratchpad": "临时草稿", "tab": "overview"}

    p3 = client.patch(
        f"/api/spaces/{space_id}",
        headers=headers,
        json={"board": {"checklist": [{"id": "chk_1", "text": "完成初稿", "done": True}]}},
    )
    assert p3.status_code == 200
    b3 = p3.json()["board"]
    assert b3["checklist"][0]["done"] is True
    assert b3["app_state"] == {"scratchpad": "临时草稿", "tab": "overview"}
    assert b3["key_facts"] == ["事实A"]

    # Default micro-app builder contains editorial palette, fonts, and MuseSpace bridge helpers
    default_html = space_app_store.build_default_space_app_html(
        space=p3.json(),
        artifacts=[{"id": "art_1", "title": "测试文档</script>", "summary": "摘要"}],
        reminders=[{"id": "rem_1", "title": "复盘", "trigger_at": "2026-12-28T20:00:00+08:00", "status": "pending"}],
    )
    for token in (
        "#faf9f5",
        "#f5f4ed",
        "#141413",
        "#dedcd1",
        "Source Serif 4",
        "Inter",
        "JetBrains Mono",
        "window.__MUSE_SPACE_DATA__",
        "window.MuseSpace",
        "toggleChecklist",
        "addChecklist",
        "openArtifact",
        "sendPromptToSpace",
        "saveAppState",
    ):
        assert token in default_html
    assert "</script>测试" not in default_html


async def test_promoter_generates_app_html(isolated_env):
    client, data_dir = isolated_env
    headers = _login_headers(client)
    client.put(
        "/api/settings/providers/prov_deepseek",
        headers=headers,
        json={"api_key": "sk-mock-key", "is_default": True},
    )

    # 1. Fallback heuristic promotion builds default app.html
    res_fallback = await promoter.promote_from_main_thread(
        topic_hint="量子计算文献综述",
        suggested_name="量子综述",
        transport=httpx.MockTransport(lambda _r: httpx.Response(500, text="offline")),
    )
    slug1 = res_fallback["space"]["slug"]
    app_path1 = data_dir / "files" / "spaces" / slug1 / "app.html"
    assert app_path1.exists()
    content1 = app_path1.read_text(encoding="utf-8")
    assert "window.__MUSE_SPACE_DATA__" in content1
    assert "window.MuseSpace" in content1

    # 2. LLM-provided valid app_html is preserved when returned
    custom_llm_html = "<!DOCTYPE html><html><body><div id='app'>LLM App</div></body></html>"
    llm_payload = json.dumps(
        {
            "name": "定制空间",
            "slug_en": "custom-ai-space",
            "icon": "Code2",
            "description": "LLM 生成的定制微应用",
            "memory_md": "# 定制空间\n",
            "checklist": ["验证微应用"],
            "key_facts": ["事实1"],
            "matched_artifact_ids": [],
            "matched_reminder_ids": [],
            "synced_message_count": 1,
            "app_html": custom_llm_html,
        },
        ensure_ascii=False,
    )
    sse = f"data: {json.dumps({'choices': [{'delta': {'content': llm_payload}}]}, ensure_ascii=False)}\ndata: [DONE]\n\n"
    res_llm = await promoter.promote_from_main_thread(
        topic_hint="定制空间",
        transport=httpx.MockTransport(
            lambda _r: httpx.Response(200, headers={"content-type": "text/event-stream"}, content=sse.encode("utf-8"))
        ),
    )
    slug2 = res_llm["space"]["slug"]
    app_path2 = data_dir / "files" / "spaces" / slug2 / "app.html"
    assert app_path2.read_text(encoding="utf-8") == custom_llm_html


async def test_sandbox_runner_isolation_env_stripping_and_timeout(isolated_env):
    _client, data_dir = isolated_env

    # 1. Basic Python execution + stripped sensitive env vars + isolated cwd + cleanup
    code = (
        "import os, pathlib\n"
        "print('CWD_OK:', 'sandbox_tmp' in os.getcwd())\n"
        "for k in ('JWT_SECRET', 'FERNET_KEY', 'ADMIN_PASSWORD'):\n"
        "    print(k, os.environ.get(k))\n"
    )
    res = await sandbox_runner.run_cloud_sandbox(code, language="python", timeout_sec=10, task_id="tsk_env_check")
    assert res["ok"] is True
    assert res["exit_code"] == 0
    assert res["timed_out"] is False
    assert "CWD_OK: True" in res["stdout"]
    assert "JWT_SECRET None" in res["stdout"]
    assert "FERNET_KEY None" in res["stdout"]
    assert "ADMIN_PASSWORD None" in res["stdout"]
    assert not (data_dir / "sandbox_tmp" / "tsk_env_check").exists()

    # 2. Timeout enforcement
    res_to = await sandbox_runner.run_cloud_sandbox(
        "import time\ntime.sleep(5)\nprint('never')\n",
        language="python",
        timeout_sec=1,
        task_id="tsk_timeout",
    )
    assert res_to["ok"] is False
    assert res_to["timed_out"] is True
    assert not (data_dir / "sandbox_tmp" / "tsk_timeout").exists()

    # 3. Output truncation
    res_trunc = await sandbox_runner.run_cloud_sandbox(
        "print('A' * 12000)\n",
        language="python",
        timeout_sec=10,
    )
    assert res_trunc["ok"] is True
    assert res_trunc["stdout_truncated"] is True
    assert len(res_trunc["stdout"]) < 8100

    # 4. Unsupported language & Playwright check
    res_bad = await sandbox_runner.run_cloud_sandbox("echo hi", language="bash")
    assert res_bad["ok"] is False
    assert isinstance(sandbox_runner.check_playwright_available(), bool)
