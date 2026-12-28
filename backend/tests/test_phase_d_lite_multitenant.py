from __future__ import annotations

import asyncio
import json
import shutil
import sqlite3
from datetime import datetime, timedelta
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from app import config
from app.db.database import (
    get_conn,
    get_scope_key,
    get_setting,
    init_db,
    new_id,
    set_setting,
)
from app.main import app
from app.services import (
    agent_runner,
    artifacts_store,
    connectors,
    feishu_bot,
    llm_router,
    memory_engine,
    pc_bridge,
    progress_store,
    scheduled_jobs,
    scheduler,
    security,
    sft_logger,
    site_skills,
    web_research,
)


def _patch_data_dir(monkeypatch: pytest.MonkeyPatch, data_dir: Path) -> None:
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


@pytest.fixture()
def mt_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    data_dir = tmp_path / "data"
    _patch_data_dir(monkeypatch, data_dir)
    monkeypatch.setenv("ADMIN_PASSWORD", "admin-legacy-pass-123")
    monkeypatch.setenv("JWT_SECRET", "phase-d-lite-jwt-secret-key-for-tests-987654")
    monkeypatch.setenv("FERNET_KEY", "phase-d-lite-fernet-passphrase-for-tests")
    monkeypatch.delenv("FEISHU_VERIFICATION_TOKEN", raising=False)
    monkeypatch.delenv("FEISHU_ENCRYPT_KEY", raising=False)
    monkeypatch.delenv("FEISHU_ALLOWED_OPEN_IDS", raising=False)
    monkeypatch.setenv("SITE_SKILLS_DIR", str(tmp_path / "shared_skills"))
    security.reset_rate_limiter()
    pc_bridge.bridge_manager.reset_state()
    agent_runner._BUSES.clear()
    scheduled_jobs._RUNNING_JOB_IDS.clear()
    init_db()
    with TestClient(app) as client:
        yield client, data_dir
    pc_bridge.bridge_manager.reset_state()
    agent_runner._BUSES.clear()
    scheduled_jobs._RUNNING_JOB_IDS.clear()


def _bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def _login_admin(client: TestClient, pw: str = "admin-legacy-pass-123", username: str | None = None) -> tuple[str, dict]:
    payload: dict = {"password": pw}
    if username is not None:
        payload["username"] = username
    r = client.post("/api/auth/login", json=payload)
    assert r.status_code == 200, r.text
    data = r.json()
    return data["access_token"], data["user"]


def _register_user(
    client: TestClient,
    admin_token: str,
    username: str,
    password: str = "friend-pass-123",
    display_name: str = "",
) -> tuple[str, dict]:
    inv = client.post(
        "/api/auth/invites",
        headers=_bearer(admin_token),
        json={"label": f"invite-{username}", "max_uses": 1, "expires_days": 7},
    )
    assert inv.status_code == 200, inv.text
    code = inv.json()["code"]
    reg = client.post(
        "/api/auth/register",
        json={
            "username": username,
            "password": password,
            "display_name": display_name or username,
            "invite_code": code,
        },
    )
    assert reg.status_code == 200, reg.text
    data = reg.json()
    return data["access_token"], data["user"]


def _create_legacy_db(db_path: Path, admin_pw_hash: str) -> dict[str, int]:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(db_path)
    conn.executescript(
        """
        PRAGMA foreign_keys = ON;
        CREATE TABLE system_settings (
            key TEXT PRIMARY KEY,
            value_text TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );
        CREATE TABLE llm_providers (
            id TEXT PRIMARY KEY,
            name TEXT NOT NULL,
            protocol TEXT NOT NULL,
            base_url TEXT NOT NULL,
            api_key_enc TEXT NOT NULL DEFAULT '',
            fast_model TEXT NOT NULL,
            strong_model TEXT NOT NULL,
            is_default INTEGER NOT NULL DEFAULT 0,
            enabled INTEGER NOT NULL DEFAULT 1,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );
        CREATE TABLE spaces (
            id TEXT PRIMARY KEY,
            slug TEXT NOT NULL UNIQUE,
            name TEXT NOT NULL,
            icon TEXT NOT NULL DEFAULT 'Sparkles',
            description TEXT NOT NULL,
            board_json TEXT NOT NULL DEFAULT '{}',
            status TEXT NOT NULL DEFAULT 'active',
            source_msg_id TEXT,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );
        CREATE TABLE messages (
            id TEXT PRIMARY KEY,
            space_id TEXT REFERENCES spaces(id) ON DELETE CASCADE,
            task_id TEXT,
            role TEXT NOT NULL,
            content TEXT NOT NULL,
            attachments_json TEXT NOT NULL DEFAULT '[]',
            model_used TEXT,
            input_tokens INTEGER NOT NULL DEFAULT 0,
            output_tokens INTEGER NOT NULL DEFAULT 0,
            created_at TEXT NOT NULL
        );
        CREATE TABLE conversation_summaries (
            scope_key TEXT PRIMARY KEY,
            summary_text TEXT NOT NULL,
            last_summarized_msg_id TEXT NOT NULL,
            message_count_covered INTEGER NOT NULL DEFAULT 0,
            updated_at TEXT NOT NULL
        );
        CREATE TABLE artifacts (
            id TEXT PRIMARY KEY,
            space_id TEXT REFERENCES spaces(id) ON DELETE SET NULL,
            title TEXT NOT NULL,
            rel_path TEXT NOT NULL UNIQUE,
            mime_type TEXT NOT NULL DEFAULT 'text/markdown',
            size_bytes INTEGER NOT NULL DEFAULT 0,
            summary TEXT NOT NULL DEFAULT '',
            source_type TEXT NOT NULL,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );
        CREATE TABLE reminders (
            id TEXT PRIMARY KEY,
            space_id TEXT REFERENCES spaces(id) ON DELETE SET NULL,
            artifact_id TEXT REFERENCES artifacts(id) ON DELETE SET NULL,
            title TEXT NOT NULL,
            detail TEXT NOT NULL DEFAULT '',
            kind TEXT NOT NULL DEFAULT 'once',
            trigger_at TEXT NOT NULL,
            cron_expr TEXT,
            channels_json TEXT NOT NULL DEFAULT '["feishu","web"]',
            status TEXT NOT NULL DEFAULT 'pending',
            retry_count INTEGER NOT NULL DEFAULT 0,
            last_triggered_at TEXT,
            last_error TEXT,
            created_at TEXT NOT NULL
        );
        CREATE TABLE tasks (
            id TEXT PRIMARY KEY,
            space_id TEXT REFERENCES spaces(id) ON DELETE SET NULL,
            title TEXT NOT NULL,
            kind TEXT NOT NULL,
            status TEXT NOT NULL,
            steps_json TEXT NOT NULL DEFAULT '[]',
            error_text TEXT,
            token_total INTEGER NOT NULL DEFAULT 0,
            created_at TEXT NOT NULL,
            finished_at TEXT
        );
        CREATE TABLE approvals (
            id TEXT PRIMARY KEY,
            task_id TEXT NOT NULL REFERENCES tasks(id) ON DELETE CASCADE,
            space_id TEXT,
            action_type TEXT NOT NULL,
            risk_reason TEXT NOT NULL,
            payload_json TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'pending',
            created_at TEXT NOT NULL,
            resolved_at TEXT
        );
        CREATE TABLE token_usage_daily (
            date_cst TEXT NOT NULL,
            provider_id TEXT NOT NULL,
            input_tokens INTEGER NOT NULL DEFAULT 0,
            output_tokens INTEGER NOT NULL DEFAULT 0,
            tool_steps INTEGER NOT NULL DEFAULT 0,
            PRIMARY KEY (date_cst, provider_id)
        );
        CREATE TABLE progress_plans (
            id TEXT PRIMARY KEY,
            space_id TEXT REFERENCES spaces(id) ON DELETE SET NULL,
            task_id TEXT,
            title TEXT NOT NULL,
            goal TEXT NOT NULL DEFAULT '',
            steps_json TEXT NOT NULL DEFAULT '[]',
            status TEXT NOT NULL DEFAULT 'active',
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            finished_at TEXT
        );
        CREATE TABLE progress_lessons (
            id TEXT PRIMARY KEY,
            space_id TEXT REFERENCES spaces(id) ON DELETE SET NULL,
            task_title TEXT NOT NULL DEFAULT '',
            step_title TEXT NOT NULL DEFAULT '',
            mistake TEXT NOT NULL,
            rule TEXT NOT NULL,
            scope TEXT NOT NULL DEFAULT 'project',
            resolved INTEGER NOT NULL DEFAULT 0,
            created_at TEXT NOT NULL
        );
        CREATE TABLE credential_vault (
            id TEXT PRIMARY KEY,
            label TEXT NOT NULL,
            domain TEXT NOT NULL DEFAULT '',
            username_enc TEXT NOT NULL DEFAULT '',
            secret_enc TEXT NOT NULL DEFAULT '',
            notes TEXT NOT NULL DEFAULT '',
            space_id TEXT REFERENCES spaces(id) ON DELETE SET NULL,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );
        CREATE TABLE scheduled_jobs (
            id TEXT PRIMARY KEY,
            space_id TEXT REFERENCES spaces(id) ON DELETE SET NULL,
            name TEXT NOT NULL,
            prompt TEXT NOT NULL,
            cron_expr TEXT NOT NULL,
            next_run_at TEXT NOT NULL,
            enabled INTEGER NOT NULL DEFAULT 1,
            notify_channels_json TEXT NOT NULL DEFAULT '["feishu","bark","web"]',
            notify_on_change_only INTEGER NOT NULL DEFAULT 0,
            max_tokens_per_run INTEGER NOT NULL DEFAULT 20000,
            max_steps INTEGER NOT NULL DEFAULT 6,
            last_run_at TEXT,
            last_status TEXT,
            last_summary TEXT,
            last_error TEXT,
            last_result_hash TEXT,
            last_task_id TEXT,
            last_tokens INTEGER NOT NULL DEFAULT 0,
            run_count INTEGER NOT NULL DEFAULT 0,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );
        CREATE VIRTUAL TABLE memory_fts USING fts5(
            source_type UNINDEXED,
            source_id UNINDEXED,
            space_id UNINDEXED,
            title UNINDEXED,
            raw_body UNINDEXED,
            updated_at UNINDEXED,
            search_tokens,
            tokenize='unicode61'
        );
        CREATE TABLE connectors (
            id TEXT PRIMARY KEY,
            provider TEXT NOT NULL,
            label TEXT NOT NULL,
            auth_kind TEXT NOT NULL,
            base_url TEXT NOT NULL DEFAULT '',
            access_token_enc TEXT NOT NULL DEFAULT '',
            refresh_token_enc TEXT NOT NULL DEFAULT '',
            client_id TEXT NOT NULL DEFAULT '',
            client_secret_enc TEXT NOT NULL DEFAULT '',
            token_expires_at TEXT,
            scopes_json TEXT NOT NULL DEFAULT '[]',
            status TEXT NOT NULL DEFAULT 'pending_oauth',
            account_meta_json TEXT NOT NULL DEFAULT '{}',
            space_id TEXT REFERENCES spaces(id) ON DELETE SET NULL,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );
        CREATE TABLE oauth_states (
            state TEXT PRIMARY KEY,
            connector_id TEXT NOT NULL REFERENCES connectors(id) ON DELETE CASCADE,
            provider TEXT NOT NULL,
            code_verifier_enc TEXT NOT NULL,
            redirect_uri TEXT NOT NULL,
            created_at TEXT NOT NULL,
            expires_at TEXT NOT NULL,
            used INTEGER NOT NULL DEFAULT 0
        );
        CREATE TABLE feishu_event_dedup (
            event_id TEXT PRIMARY KEY,
            event_type TEXT NOT NULL DEFAULT '',
            sender_id TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL
        );
        """
    )
    now = "2026-12-01T10:00:00+08:00"
    conn.execute("INSERT INTO system_settings VALUES ('admin_password_hash', ?, ?)", (admin_pw_hash, now))
    conn.execute("INSERT INTO llm_providers VALUES ('prov_old','Old','openai','https://api.deepseek.com/v1','', 'm1','m2',1,1,?,?)", (now, now))
    conn.execute("INSERT INTO spaces VALUES ('spc_legacy','study-legacy','学习','BookOpen','desc','{}','active',NULL,?,?)", (now, now))
    conn.execute("INSERT INTO messages VALUES ('msg_legacy','spc_legacy','tsk_legacy','user','legacy hello','[]',NULL,1,2,?)", (now,))
    conn.execute("INSERT INTO conversation_summaries VALUES ('space:spc_legacy','legacy sum','msg_legacy',1,?)", (now,))
    conn.execute("INSERT INTO artifacts VALUES ('art_legacy','spc_legacy','legacy doc','general/legacy.md','text/markdown',10,'sum','agent_generated',?,?)", (now, now))
    conn.execute("INSERT INTO reminders VALUES ('rem_legacy','spc_legacy','art_legacy','legacy rem','','once','2026-12-30T10:00:00+08:00',NULL,'[\"web\"]','pending',0,NULL,NULL,?)", (now,))
    conn.execute("INSERT INTO tasks VALUES ('tsk_legacy','spc_legacy','legacy task','chat_agent','succeeded','[]',NULL,3,?,?)", (now, now))
    conn.execute("INSERT INTO approvals VALUES ('apr_legacy','tsk_legacy','spc_legacy','delete_artifact','why','{}','pending',?,NULL)", (now,))
    conn.execute("INSERT INTO token_usage_daily VALUES ('2026-12-01','prov_old',100,200,1)")
    conn.execute("INSERT INTO progress_plans VALUES ('pln_legacy','spc_legacy','tsk_legacy','plan','goal','[]','active',?,?,NULL)", (now, now))
    conn.execute("INSERT INTO progress_lessons VALUES ('les_legacy','spc_legacy','t','s','m','r','project',0,?)", (now,))
    conn.execute("INSERT INTO credential_vault VALUES ('cred_legacy','legacy','ex.com','','','','spc_legacy',?,?)", (now, now))
    conn.execute("INSERT INTO scheduled_jobs VALUES ('job_legacy','spc_legacy','j','p','0 9 * * *','2026-12-30T09:00:00+08:00',1,'[\"web\"]',0,20000,6,NULL,NULL,NULL,NULL,NULL,NULL,0,0,?,?)", (now, now))
    conn.execute("INSERT INTO memory_fts VALUES ('message','msg_legacy','spc_legacy','t','legacy hello',?,'legacy hello')", (now,))
    conn.execute("INSERT INTO connectors VALUES ('con_legacy','github','gh','api_token','https://api.github.com','','','','',NULL,'[]','connected','{}','spc_legacy',?,?)", (now, now))
    conn.execute("INSERT INTO oauth_states VALUES ('st_legacy','con_legacy','github','v','https://ex.com/cb',?,?,0)", (now, now))
    conn.execute("INSERT INTO feishu_event_dedup VALUES ('evt_shared','im.message.receive_v1','ou_1',?)", (now,))
    conn.commit()
    counts = {
        tbl: conn.execute(f'SELECT COUNT(*) FROM "{tbl}"').fetchone()[0]
        for tbl in (
            "llm_providers",
            "spaces",
            "messages",
            "conversation_summaries",
            "artifacts",
            "reminders",
            "tasks",
            "approvals",
            "token_usage_daily",
            "progress_plans",
            "progress_lessons",
            "credential_vault",
            "scheduled_jobs",
            "connectors",
            "oauth_states",
            "feishu_event_dedup",
        )
    }
    conn.close()
    return counts


# ---------------------------------------------------------------------------
# 1. Legacy DB upgrade & idempotent double init_db()
# ---------------------------------------------------------------------------
def test_layer1_legacy_db_upgrade_and_same_slug_across_users(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    data_dir = tmp_path / "legacy_data"
    _patch_data_dir(monkeypatch, data_dir)
    monkeypatch.setenv("JWT_SECRET", "legacy-upgrade-jwt-secret-value-123456789")
    monkeypatch.setenv("FERNET_KEY", "legacy-upgrade-fernet-key-for-testing")
    security.reset_rate_limiter()

    old_pw = "MyLegacyPass!2026"
    old_hash = security.hash_password(old_pw)
    before_counts = _create_legacy_db(data_dir / "db" / "muse.sqlite", old_hash)

    # Idempotent double init_db()
    init_db()
    init_db()

    with get_conn() as conn:
        assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
        for tbl, old_cnt in before_counts.items():
            new_cnt = conn.execute(f'SELECT COUNT(*) FROM "{tbl}"').fetchone()[0]
            assert new_cnt >= old_cnt, f"Row loss in {tbl}: {new_cnt} < {old_cnt}"
            non_admin = conn.execute(
                f'SELECT COUNT(*) FROM "{tbl}" WHERE user_id != ?',
                (config.DEFAULT_ADMIN_USER_ID,),
            ).fetchone()[0]
            assert non_admin == 0, f"Unexpected non-admin row in {tbl}"
        fts_cols = {r["name"] for r in conn.execute("PRAGMA table_info('memory_fts')").fetchall()}
        assert "user_id" in fts_cols

    with TestClient(app) as client:
        # Old password still logs in (blank username & "admin")
        tok_blank, u1 = _login_admin(client, pw=old_pw)
        assert u1["id"] == config.DEFAULT_ADMIN_USER_ID
        tok_named, u2 = _login_admin(client, pw=old_pw, username="admin")
        assert u2["id"] == config.DEFAULT_ADMIN_USER_ID

        # Legacy JWT with sub="admin" still works
        legacy_jwt = security.create_access_token("admin", role="admin", username="admin")
        assert client.get("/api/auth/me", headers=_bearer(legacy_jwt)).status_code == 200

        tok_a, user_a = _register_user(client, tok_blank, "alice")
        uid_a = user_a["id"]

        # Both Admin and User A can create spaces named "学习" with identical slug
        sp_admin = client.post(
            "/api/spaces",
            headers=_bearer(tok_named),
            json={"name": "学习", "description": "admin study"},
        )
        sp_a = client.post(
            "/api/spaces",
            headers=_bearer(tok_a),
            json={"name": "学习", "description": "alice study"},
        )
        assert sp_admin.status_code == 200, sp_admin.text
        assert sp_a.status_code == 200, sp_a.text
        assert sp_admin.json()["id"] != sp_a.json()["id"]

        # Duplicate unique keys across users allowed; same user duplicate rejected
        now = config.now_cst_iso()
        with get_conn() as conn:
            conn.execute(
                "INSERT INTO spaces (id, user_id, slug, name, description, created_at, updated_at) VALUES (?, ?, 'same-slug', '学习', 'd', ?, ?)",
                (new_id("spc"), config.DEFAULT_ADMIN_USER_ID, now, now),
            )
            conn.execute(
                "INSERT INTO spaces (id, user_id, slug, name, description, created_at, updated_at) VALUES (?, ?, 'same-slug', '学习', 'd', ?, ?)",
                (new_id("spc"), uid_a, now, now),
            )
            with pytest.raises(sqlite3.IntegrityError):
                conn.execute(
                    "INSERT INTO spaces (id, user_id, slug, name, description, created_at, updated_at) VALUES (?, ?, 'same-slug', '学习2', 'd', ?, ?)",
                    (new_id("spc"), uid_a, now, now),
                )
            conn.execute(
                "INSERT INTO artifacts (id, user_id, title, rel_path, source_type, created_at, updated_at) VALUES (?, ?, 'dup', 'general/dup.md', 'agent_generated', ?, ?)",
                (new_id("art"), config.DEFAULT_ADMIN_USER_ID, now, now),
            )
            conn.execute(
                "INSERT INTO artifacts (id, user_id, title, rel_path, source_type, created_at, updated_at) VALUES (?, ?, 'dup', 'general/dup.md', 'agent_generated', ?, ?)",
                (new_id("art"), uid_a, now, now),
            )
            with pytest.raises(sqlite3.IntegrityError):
                conn.execute(
                    "INSERT INTO artifacts (id, user_id, title, rel_path, source_type, created_at, updated_at) VALUES (?, ?, 'dup2', 'general/dup.md', 'agent_generated', ?, ?)",
                    (new_id("art"), uid_a, now, now),
                )
            conn.execute(
                "INSERT INTO token_usage_daily (date_cst, user_id, provider_id, input_tokens, output_tokens, tool_steps) VALUES ('2026-12-01', ?, 'prov_old', 50, 60, 2)",
                (uid_a,),
            )
            conn.execute(
                "INSERT INTO feishu_event_dedup (user_id, event_id, event_type, sender_id, created_at) VALUES (?, 'evt_shared', 'im.message.receive_v1', 'ou_a', ?)",
                (uid_a, now),
            )
            with pytest.raises(sqlite3.IntegrityError):
                conn.execute(
                    "INSERT INTO feishu_event_dedup (user_id, event_id, event_type, sender_id, created_at) VALUES (?, 'evt_shared', 'im.message.receive_v1', 'ou_a', ?)",
                    (uid_a, now),
                )


def test_layer1_scratch_copy_of_real_db_if_present(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    real_db = config.PROJECT_ROOT / "data" / "db" / "muse.sqlite"
    if not real_db.is_file():
        pytest.skip("No real local muse.sqlite present")

    data_dir = tmp_path / "real_copy_data"
    (data_dir / "db").mkdir(parents=True, exist_ok=True)
    dst_db = data_dir / "db" / "muse.sqlite"
    shutil.copy2(real_db, dst_db)

    src_conn = sqlite3.connect(dst_db)
    existing_tables = {
        r[0]
        for r in src_conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
        ).fetchall()
    }
    tracked = [
        t
        for t in (
            "llm_providers",
            "spaces",
            "messages",
            "conversation_summaries",
            "artifacts",
            "reminders",
            "tasks",
            "approvals",
            "token_usage_daily",
            "progress_plans",
            "progress_lessons",
            "credential_vault",
            "scheduled_jobs",
            "connectors",
            "oauth_states",
            "feishu_event_dedup",
        )
        if t in existing_tables
    ]
    before = {t: src_conn.execute(f'SELECT COUNT(*) FROM "{t}"').fetchone()[0] for t in tracked}
    src_conn.close()

    _patch_data_dir(monkeypatch, data_dir)
    init_db()
    init_db()

    with get_conn() as conn:
        assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
        for t, cnt in before.items():
            assert conn.execute(f'SELECT COUNT(*) FROM "{t}"').fetchone()[0] >= cnt


# ---------------------------------------------------------------------------
# 2. Invite code & auth security
# ---------------------------------------------------------------------------
def test_layer2_invite_codes_auth_and_disabled_user(mt_env):
    client, _ = mt_env
    admin_tok, admin_user = _login_admin(client)
    assert admin_user["role"] == "admin"

    assert client.get("/api/auth/status").json()["registration_mode"] == "invite_only"

    # Valid invites register User A & User B
    tok_a, user_a = _register_user(client, admin_tok, "alice", "alice-pass-123", "Alice")
    tok_b, user_b = _register_user(client, admin_tok, "bob", "bob-pass-456", "Bob")
    assert user_a["id"] != user_b["id"]
    assert user_a["role"] == "user"
    assert client.get("/api/auth/me", headers=_bearer(tok_a)).json()["username"] == "alice"
    assert client.get("/api/auth/me", headers=_bearer(tok_b)).json()["username"] == "bob"

    # Non-admin gets 403 on ALL admin endpoints
    for method, url, body in (
        ("GET", "/api/auth/invites", None),
        ("POST", "/api/auth/invites", {"label": "x", "max_uses": 1, "expires_days": 7}),
        ("DELETE", "/api/auth/invites/inv_fake", None),
        ("GET", "/api/auth/users", None),
        ("PATCH", f"/api/auth/users/{user_b['id']}", {"enabled": False}),
    ):
        resp = client.request(method, url, headers=_bearer(tok_a), json=body)
        assert resp.status_code == 403, f"Expected 403 for {method} {url}, got {resp.status_code}"

    # Wrong password isolation
    assert client.post("/api/auth/login", json={"username": "alice", "password": "bob-pass-456"}).status_code == 401
    assert client.post("/api/auth/login", json={"username": "alice", "password": "alice-pass-123"}).status_code == 200
    security.reset_rate_limiter()

    # Reserved usernames rejected
    valid_inv = client.post("/api/auth/invites", headers=_bearer(admin_tok), json={"max_uses": 2, "expires_days": 7}).json()
    for bad_name in ("admin", "ADMIN", "root", "system"):
        r = client.post(
            "/api/auth/register",
            json={"username": bad_name, "password": "password123", "invite_code": valid_inv["code"]},
        )
        assert r.status_code == 400, f"Reserved username {bad_name} should be rejected"

    # Duplicate username (case-insensitive) rejected with 409
    r_dup = client.post(
        "/api/auth/register",
        json={"username": "ALICE", "password": "password123", "invite_code": valid_inv["code"]},
    )
    assert r_dup.status_code == 409

    # Exhausted invite rejected
    one_inv = client.post("/api/auth/invites", headers=_bearer(admin_tok), json={"max_uses": 1, "expires_days": 7}).json()
    assert client.post(
        "/api/auth/register",
        json={"username": "charlie", "password": "password123", "invite_code": one_inv["code"]},
    ).status_code == 200
    security.reset_rate_limiter()
    assert client.post(
        "/api/auth/register",
        json={"username": "dave", "password": "password123", "invite_code": one_inv["code"]},
    ).status_code in {400, 403}

    # Revoked invite rejected
    rev_inv = client.post("/api/auth/invites", headers=_bearer(admin_tok), json={"max_uses": 2, "expires_days": 7}).json()
    assert client.delete(f"/api/auth/invites/{rev_inv['id']}", headers=_bearer(admin_tok)).status_code == 200
    security.reset_rate_limiter()
    assert client.post(
        "/api/auth/register",
        json={"username": "eve", "password": "password123", "invite_code": rev_inv["code"]},
    ).status_code in {400, 403}

    # Expired invite rejected
    exp_inv = client.post("/api/auth/invites", headers=_bearer(admin_tok), json={"max_uses": 2, "expires_days": 1}).json()
    past_iso = (config.now_cst() - timedelta(hours=2)).isoformat(timespec="seconds")
    with get_conn() as conn:
        conn.execute("UPDATE invite_codes SET expires_at = ? WHERE id = ?", (past_iso, exp_inv["id"]))
    security.reset_rate_limiter()
    assert client.post(
        "/api/auth/register",
        json={"username": "frank", "password": "password123", "invite_code": exp_inv["code"]},
    ).status_code in {400, 403}

    # Admin cannot disable self / usr_admin
    assert client.patch(
        f"/api/auth/users/{config.DEFAULT_ADMIN_USER_ID}",
        headers=_bearer(admin_tok),
        json={"enabled": False},
    ).status_code == 400

    # Disabling User B blocks BOTH existing JWT AND login immediately
    dis = client.patch(
        f"/api/auth/users/{user_b['id']}",
        headers=_bearer(admin_tok),
        json={"enabled": False},
    )
    assert dis.status_code == 200
    assert dis.json()["enabled"] is False
    assert client.get("/api/auth/me", headers=_bearer(tok_b)).status_code in {401, 403}
    assert client.get("/api/spaces", headers=_bearer(tok_b)).status_code in {401, 403}
    security.reset_rate_limiter()
    assert client.post("/api/auth/login", json={"username": "bob", "password": "bob-pass-456"}).status_code in {401, 403}

    # Verify /api/auth/users exposes no password hashes
    users_list = client.get("/api/auth/users", headers=_bearer(admin_tok)).json()["users"]
    assert "password_hash" not in json.dumps(users_list)


# ---------------------------------------------------------------------------
# 3. Full data & disk isolation (User A vs User B vs Admin)
# ---------------------------------------------------------------------------
def test_layer3_full_data_disk_idor_and_memory_isolation(mt_env, monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    client, data_dir = mt_env
    admin_tok, _ = _login_admin(client)
    tok_a, user_a = _register_user(client, admin_tok, "alice")
    tok_b, user_b = _register_user(client, admin_tok, "bob")
    uid_a, uid_b = user_a["id"], user_b["id"]

    # Scope keys differ across users
    assert get_scope_key(None, user_id=config.DEFAULT_ADMIN_USER_ID) != get_scope_key(None, user_id=uid_a)
    assert get_scope_key("spc_1", user_id=uid_a) != get_scope_key("spc_1", user_id=uid_b)

    # Spaces isolation + IDOR
    sp_a = client.post("/api/spaces", headers=_bearer(tok_a), json={"name": "学习", "description": "Alice secret"}).json()
    sp_b = client.post("/api/spaces", headers=_bearer(tok_b), json={"name": "学习", "description": "Bob secret"}).json()
    assert [s["id"] for s in client.get("/api/spaces", headers=_bearer(tok_a)).json()["spaces"]] == [sp_a["id"]]
    assert client.get(f"/api/spaces/{sp_a['id']}", headers=_bearer(tok_b)).status_code == 404
    assert client.patch(f"/api/spaces/{sp_a['id']}", headers=_bearer(tok_b), json={"name": "hacked"}).status_code == 404
    assert client.delete(f"/api/spaces/{sp_a['id']}", headers=_bearer(tok_b)).status_code == 404
    assert client.get(f"/api/spaces/{sp_a['id']}/app", headers=_bearer(tok_b)).status_code == 404
    assert client.put(f"/api/spaces/{sp_a['id']}/app", headers=_bearer(tok_b), json={"html": "<html></html>"}).status_code == 404
    assert client.get(f"/api/spaces/{sp_a['id']}/export", headers=_bearer(tok_b)).status_code == 404
    assert client.get(f"/api/spaces/{sp_a['id']}", headers=_bearer(admin_tok)).status_code == 404

    # Messages & cross-space chat/send IDOR
    assert client.get(f"/api/messages?space_id={sp_a['id']}", headers=_bearer(tok_b)).status_code == 404
    assert client.post("/api/chat/send", headers=_bearer(tok_b), json={"space_id": sp_a["id"], "content": "hi"}).status_code == 404

    # Insert isolated messages & conversation_summaries
    now = config.now_cst_iso()
    with get_conn() as conn:
        conn.execute(
            "INSERT INTO messages (id, user_id, space_id, role, content, created_at) VALUES (?, ?, ?, 'user', ?, ?)",
            ("msg_a_secret", uid_a, sp_a["id"], "ALICE_QUOKKA_TOKEN_7788", now),
        )
        conn.execute(
            "INSERT INTO messages (id, user_id, space_id, role, content, created_at) VALUES (?, ?, ?, 'user', ?, ?)",
            ("msg_b_secret", uid_b, sp_b["id"], "BOB_NARWHAL_TOKEN_9900", now),
        )
        conn.execute(
            "INSERT INTO conversation_summaries (scope_key, user_id, summary_text, last_summarized_msg_id, message_count_covered, updated_at) VALUES (?, ?, 'alice sum', 'msg_a_secret', 1, ?)",
            (get_scope_key(sp_a["id"], user_id=uid_a), uid_a, now),
        )
    assert len(client.get(f"/api/messages?space_id={sp_a['id']}", headers=_bearer(tok_a)).json()["messages"]) == 1
    assert len(client.get(f"/api/messages?space_id={sp_b['id']}", headers=_bearer(tok_b)).json()["messages"]) == 1

    # Artifacts: metadata + disk path + download IDOR + path traversal
    art_admin = client.post(
        "/api/artifacts",
        headers=_bearer(admin_tok),
        json={"title": "admin_secret", "content": "TOP_ADMIN_FILE_CONTENT"},
    ).json()
    art_a = client.post(
        "/api/artifacts",
        headers=_bearer(tok_a),
        json={"title": "alice_secret", "content": "ALICE_DOC_CONTENT_XYZ", "space_id": sp_a["id"]},
    ).json()
    assert (data_dir / "files" / art_admin["rel_path"]).is_file()
    assert (data_dir / "users" / uid_a / "files" / art_a["rel_path"]).is_file()
    assert not (data_dir / "files" / art_a["rel_path"]).exists()

    assert client.get(f"/api/artifacts/{art_a['id']}", headers=_bearer(tok_b)).status_code == 404
    assert client.get(f"/api/artifacts/{art_a['id']}/download", headers=_bearer(tok_b)).status_code == 404
    assert client.put(f"/api/artifacts/{art_a['id']}", headers=_bearer(tok_b), json={"content": "pwn"}).status_code == 404
    assert client.delete(f"/api/artifacts/{art_a['id']}", headers=_bearer(tok_b)).status_code == 404
    assert client.get(f"/api/artifacts/{art_admin['id']}/download", headers=_bearer(tok_a)).status_code == 404
    assert client.post(
        "/api/artifacts",
        headers=_bearer(tok_b),
        json={"title": "bad", "content": "x", "space_id": sp_a["id"]},
    ).status_code == 404

    with pytest.raises(artifacts_store.UnsafePathError):
        artifacts_store.resolve_safe_path(f"../../files/{art_admin['rel_path']}", user_id=uid_a)
    with pytest.raises(artifacts_store.UnsafePathError):
        artifacts_store.resolve_safe_path(f"../usr_admin/files/{art_admin['rel_path']}", user_id=uid_a)
    with pytest.raises(artifacts_store.UnsafePathError):
        artifacts_store.resolve_safe_path(str(data_dir / "files" / art_admin["rel_path"]), user_id=uid_a)

    # Reminders isolation & IDOR
    trig = (config.now_cst() + timedelta(hours=3)).isoformat(timespec="seconds")
    rem_a = client.post(
        "/api/reminders",
        headers=_bearer(tok_a),
        json={"title": "Alice rem", "trigger_at": trig, "space_id": sp_a["id"], "artifact_id": art_a["id"]},
    ).json()
    assert client.post(
        "/api/reminders",
        headers=_bearer(tok_b),
        json={"title": "Bad", "trigger_at": trig, "space_id": sp_a["id"]},
    ).status_code == 404
    assert client.post(
        "/api/reminders",
        headers=_bearer(tok_b),
        json={"title": "Bad2", "trigger_at": trig, "artifact_id": art_a["id"]},
    ).status_code == 404
    assert client.patch(f"/api/reminders/{rem_a['id']}", headers=_bearer(tok_b), json={"title": "x"}).status_code == 404
    assert client.delete(f"/api/reminders/{rem_a['id']}", headers=_bearer(tok_b)).status_code == 404
    assert client.get("/api/reminders", headers=_bearer(tok_b)).json()["reminders"] == []

    # Tasks, SSE stream ownership & Approvals IDOR
    tsk_a = new_id("tsk")
    apr_a = new_id("apr")
    with get_conn() as conn:
        conn.execute(
            "INSERT INTO tasks (id, user_id, space_id, title, kind, status, steps_json, created_at) VALUES (?, ?, ?, 'alice tsk', 'chat_agent', 'waiting_approval', '[]', ?)",
            (tsk_a, uid_a, sp_a["id"], now),
        )
        conn.execute(
            "INSERT INTO approvals (id, user_id, task_id, space_id, action_type, risk_reason, payload_json, status, created_at) VALUES (?, ?, ?, ?, 'delete_artifact', 'del', ?, 'pending', ?)",
            (apr_a, uid_a, tsk_a, sp_a["id"], json.dumps({"artifact_id": art_a["id"]}), now),
        )
    # Live bus ownership
    bus_a = agent_runner.get_or_create_bus(tsk_a, user_id=uid_a)
    bus_a.publish("done", {"task_id": tsk_a, "status": "succeeded"})
    assert client.get(f"/api/tasks/{tsk_a}/stream", headers=_bearer(tok_b)).status_code == 404
    assert client.get(f"/api/tasks/{tsk_a}/stream", headers=_bearer(admin_tok)).status_code == 404
    assert client.get(f"/api/tasks/{tsk_a}/stream", headers=_bearer(tok_a)).status_code == 200
    # DB fallback ownership (without live bus)
    agent_runner._BUSES.pop(tsk_a, None)
    assert client.get(f"/api/tasks/{tsk_a}/stream", headers=_bearer(tok_b)).status_code == 404
    assert client.get(f"/api/tasks/{tsk_a}/stream", headers=_bearer(tok_a)).status_code == 200

    # Approvals IDOR
    assert client.get("/api/activity", headers=_bearer(tok_b)).json()["approvals"] == []
    assert client.post(
        f"/api/approvals/{apr_a}/resolve",
        headers=_bearer(tok_b),
        json={"decision": "approve"},
    ).status_code == 404
    assert client.post(
        f"/api/approvals/{apr_a}/resolve",
        headers=_bearer(admin_tok),
        json={"decision": "approve"},
    ).status_code == 404
    with get_conn() as conn:
        assert conn.execute("SELECT status FROM approvals WHERE id = ?", (apr_a,)).fetchone()["status"] == "pending"

    # Progress plans & lessons isolation
    assert client.post(
        "/api/progress/plan",
        headers=_bearer(tok_b),
        json={"title": "hijack", "steps": ["s1"], "space_id": sp_a["id"]},
    ).status_code == 404
    snap_a = client.post(
        "/api/progress/lessons",
        headers=_bearer(tok_a),
        json={"mistake": "alice mistake", "rule": "alice rule", "space_id": sp_a["id"]},
    ).json()
    les_a_id = snap_a["lessons"][0]["id"]
    assert client.get("/api/progress", headers=_bearer(tok_b)).json()["lessons"] == []
    client.patch(f"/api/progress/lessons/{les_a_id}", headers=_bearer(tok_b))
    client.delete(f"/api/progress/lessons/{les_a_id}", headers=_bearer(tok_b))
    assert any(l["id"] == les_a_id and not l["resolved"] for l in client.get("/api/progress", headers=_bearer(tok_a)).json()["lessons"])

    # Scheduled jobs IDOR
    job_a = client.post(
        "/api/jobs",
        headers=_bearer(tok_a),
        json={"name": "alice job", "prompt": "check", "cron_expr": "0 9 * * *", "space_id": sp_a["id"]},
    ).json()
    assert client.post(
        "/api/jobs",
        headers=_bearer(tok_b),
        json={"name": "bad", "prompt": "check", "cron_expr": "0 9 * * *", "space_id": sp_a["id"]},
    ).status_code == 404
    assert client.get("/api/jobs", headers=_bearer(tok_b)).json()["jobs"] == []
    assert client.patch(f"/api/jobs/{job_a['id']}", headers=_bearer(tok_b), json={"enabled": False}).status_code == 404
    assert client.post(f"/api/jobs/{job_a['id']}/run", headers=_bearer(tok_b)).status_code == 404
    assert client.delete(f"/api/jobs/{job_a['id']}", headers=_bearer(tok_b)).status_code == 404

    # Credential vault IDOR
    cred_a = client.post(
        "/api/vault",
        headers=_bearer(tok_a),
        json={"label": "alice cred", "secret": "s3cr3t", "space_id": sp_a["id"]},
    ).json()
    assert client.post(
        "/api/vault",
        headers=_bearer(tok_b),
        json={"label": "bad", "secret": "x", "space_id": sp_a["id"]},
    ).status_code == 404
    assert client.get("/api/vault", headers=_bearer(tok_b)).json()["credentials"] == []
    assert client.delete(f"/api/vault/{cred_a['id']}", headers=_bearer(tok_b)).status_code == 404

    # Connectors IDOR
    con_a = client.post(
        "/api/connectors",
        headers=_bearer(tok_a),
        json={"provider": "github", "label": "alice gh", "auth_kind": "api_token", "api_token": "ghp_1234567890abcdef1234", "space_id": sp_a["id"]},
    ).json()
    assert client.get("/api/connectors", headers=_bearer(tok_b)).json()["connectors"] == []
    assert client.post(f"/api/connectors/{con_a['id']}/test", headers=_bearer(tok_b)).status_code == 404
    assert client.post(f"/api/connectors/{con_a['id']}/oauth/start", headers=_bearer(tok_b)).status_code == 404
    assert client.delete(f"/api/connectors/{con_a['id']}", headers=_bearer(tok_b)).status_code == 404

    # Memory FTS5 MATCH + LIKE fallback + rebuild isolation
    memory_engine.rebuild_memory_index(user_id=uid_a)
    memory_engine.rebuild_memory_index(user_id=uid_b)
    res_a = memory_engine.memory_search("ALICE_QUOKKA_TOKEN_7788", user_id=uid_a)
    assert res_a["count"] >= 1
    assert memory_engine.memory_search("ALICE_QUOKKA_TOKEN_7788", user_id=uid_b)["count"] == 0
    assert memory_engine.memory_search("BOB_NARWHAL_TOKEN_9900", user_id=uid_a)["count"] == 0
    # LIKE fallback check (single special-char substring)
    like_b = memory_engine.memory_search("QUOKKA_TOKEN_7788", user_id=uid_b)
    assert like_b["count"] == 0

    # Profile / Persona / Memory markdown disk isolation
    client.put("/api/settings/profile", headers=_bearer(tok_a), json={"content": "ALICE_PROFILE_ONLY"})
    client.put("/api/settings/persona", headers=_bearer(tok_a), json={"content": "ALICE_PERSONA_ONLY"})
    client.put("/api/settings/memory", headers=_bearer(tok_a), json={"content": "ALICE_GLOBAL_MEM_ONLY"})
    set_b = client.get("/api/settings", headers=_bearer(tok_b)).json()
    assert "ALICE_PROFILE_ONLY" not in set_b["profile_md"]
    assert "ALICE_PERSONA_ONLY" not in set_b["persona_md"]
    assert "ALICE_GLOBAL_MEM_ONLY" not in set_b["global_memory_md"]
    assert (data_dir / "users" / uid_a / "memory" / "profile.md").read_text(encoding="utf-8") == "ALICE_PROFILE_ONLY"

    # LLM Providers CRUD & /test IDOR + default flag isolation
    prov_a = client.post(
        "/api/settings/providers",
        headers=_bearer(tok_a),
        json={
            "name": "Alice Priv",
            "protocol": "openai",
            "base_url": "https://api.deepseek.com/v1",
            "api_key": "sk-alice-only-111122223333",
            "fast_model": "deepseek-chat",
            "strong_model": "deepseek-chat",
            "is_default": True,
        },
    ).json()
    assert client.put(f"/api/settings/providers/{prov_a['id']}", headers=_bearer(tok_b), json={"name": "pwn"}).status_code == 404
    assert client.delete(f"/api/settings/providers/{prov_a['id']}", headers=_bearer(tok_b)).status_code == 404
    assert client.post(f"/api/settings/providers/{prov_a['id']}/test", headers=_bearer(tok_b)).status_code == 404
    assert any(p["is_default"] for p in client.get("/api/settings", headers=_bearer(tok_b)).json()["providers"])
    assert any(p["is_default"] for p in client.get("/api/settings", headers=_bearer(admin_tok)).json()["providers"])

    # sft_dir isolation
    assert sft_logger.get_sft_logs_dir(config.DEFAULT_ADMIN_USER_ID) == (data_dir / "sft_logs").resolve()
    assert sft_logger.get_sft_logs_dir(uid_a) == (data_dir / "users" / uid_a / "sft").resolve()
    sft_logger.record_sft_trajectory(
        task_id="tsk_sft_admin",
        space_id=None,
        provider_id="prov_deepseek",
        model="m",
        status="succeeded",
        messages=[{"role": "user", "content": "ADMIN_SFT_SECRET"}],
        tools=[],
        force=True,
        user_id=config.DEFAULT_ADMIN_USER_ID,
    )
    sft_logger.record_sft_trajectory(
        task_id="tsk_sft_a",
        space_id=None,
        provider_id=prov_a["id"],
        model="m",
        status="succeeded",
        messages=[{"role": "user", "content": "ALICE_SFT_SECRET"}],
        tools=[],
        force=True,
        user_id=uid_a,
    )
    exp_a = client.get("/api/settings/sft-export?format=openai", headers=_bearer(tok_a)).text
    exp_b = client.get("/api/settings/sft-export?format=openai", headers=_bearer(tok_b)).text
    assert "ALICE_SFT_SECRET" in exp_a and "ADMIN_SFT_SECRET" not in exp_a
    assert "ALICE_SFT_SECRET" not in exp_b and "ADMIN_SFT_SECRET" not in exp_b

    # site_skills per-user isolation + symlink/traversal guard
    shared_dir = tmp_path / "shared_skills"
    shared_dir.mkdir(parents=True, exist_ok=True)
    user_a_skills = config.get_user_paths(uid_a)["data_dir"] / "skills"
    user_a_skills.mkdir(parents=True, exist_ok=True)
    (user_a_skills / "custom.md").write_text(
        "---\nname: alice-only\ndescription: alice skill\ndomains: [example.org]\n---\nbody\n",
        encoding="utf-8",
    )
    outside = tmp_path / "outside_skill.md"
    outside.write_text("---\nname: evil\ndescription: evil\ndomains: [evil.org]\n---\nsecret\n", encoding="utf-8")
    try:
        (user_a_skills / "escape.md").symlink_to(outside)
    except OSError:
        pass
    assert any(s["name"] == "alice-only" for s in site_skills.list_skills(user_id=uid_a))
    assert not any(s["name"] == "alice-only" for s in site_skills.list_skills(user_id=uid_b))
    assert not any(s["name"] == "evil" for s in site_skills.list_skills(user_id=uid_a))


# ---------------------------------------------------------------------------
# 4. Search key & settings isolation
# ---------------------------------------------------------------------------
async def test_layer4_search_key_and_settings_isolation(mt_env):
    client, _ = mt_env
    admin_tok, _ = _login_admin(client)
    tok_a, user_a = _register_user(client, admin_tok, "alice")
    uid_a = user_a["id"]

    admin_ds_key = "sk-admin-deepseek-SECRET-999999"
    admin_search_key = "sk-admin-search-SECRET-888888"
    admin_webhook = "https://open.feishu.cn/open-apis/bot/v2/hook/admin-secret-hook"
    admin_bark = "https://api.day.app/admin-secret-bark/"

    # Admin configures DeepSeek key + search_provider=auto + webhook + Bark
    r_upd = client.put(
        "/api/settings",
        headers=_bearer(admin_tok),
        json={
            "search_provider": "auto",
            "search_api_key": admin_search_key,
            "feishu_webhook_url": admin_webhook,
            "feishu_secret": "admin-feishu-sign-secret",
            "bark_url": admin_bark,
        },
    )
    assert r_upd.status_code == 200
    admin_ds = client.post(
        "/api/settings/providers",
        headers=_bearer(admin_tok),
        json={
            "name": "Admin DS",
            "protocol": "openai",
            "base_url": "https://api.deepseek.com/v1",
            "api_key": admin_ds_key,
            "fast_model": "deepseek-chat",
            "strong_model": "deepseek-chat",
            "is_default": True,
        },
    )
    assert admin_ds.status_code == 200

    # User A inspects settings -> ZERO access to Admin keys/webhooks/bark
    a_settings = client.get("/api/settings", headers=_bearer(tok_a)).json()
    serialized = json.dumps(a_settings, ensure_ascii=False)
    for secret in (admin_ds_key, admin_search_key, admin_webhook, admin_bark, "admin-feishu-sign-secret"):
        assert secret not in serialized
    assert a_settings["has_search_key"] is False
    assert a_settings["feishu_webhook_url"] == ""
    assert a_settings["has_feishu_secret"] is False
    assert a_settings["has_bark_url"] is False
    assert all(not p["has_api_key"] for p in a_settings["providers"])

    # User A calls web_search in auto AND manual deepseek modes -> must NOT call upstream or borrow Admin key
    called_headers: list[str] = []

    def _handler(request: httpx.Request) -> httpx.Response:
        called_headers.append(request.headers.get("authorization", ""))
        return httpx.Response(200, json={"results": []})

    transport = httpx.MockTransport(_handler)
    res_auto = await web_research.web_search("latest news", transport=transport, user_id=uid_a)
    assert res_auto["ok"] is False
    assert res_auto["configured"] is False
    assert called_headers == []

    set_setting("search_provider", "deepseek", user_id=uid_a)
    res_manual = await web_research.web_search("latest news", transport=transport, user_id=uid_a)
    assert res_manual["ok"] is False
    assert res_manual["configured"] is False
    assert called_headers == []

    # Admin's system_settings remain untouched when User A changes settings
    assert get_setting("search_provider", user_id=config.DEFAULT_ADMIN_USER_ID) == "auto"


# ---------------------------------------------------------------------------
# 5. PC Companion Bridge isolation
# ---------------------------------------------------------------------------
def test_layer5_pc_bridge_isolation(mt_env):
    client, _ = mt_env
    admin_tok, admin_user = _login_admin(client)
    tok_a, user_a = _register_user(client, admin_tok, "alice")
    uid_admin, uid_a = admin_user["id"], user_a["id"]

    t_admin = client.post("/api/bridge/token", headers=_bearer(admin_tok)).json()["token"]
    t_a = client.post("/api/bridge/token", headers=_bearer(tok_a)).json()["token"]
    assert t_admin != t_a
    assert pc_bridge.resolve_bridge_token(t_admin) == uid_admin
    assert pc_bridge.resolve_bridge_token(t_a) == uid_a
    assert pc_bridge.resolve_bridge_token("muse_pc_invalid_token") is None

    # Invalid token rejected with 4001
    with client.websocket_connect("/api/bridge/ws?token=invalid_tok") as ws:
        err = ws.receive_json()
        assert err["type"] == "error"
        with pytest.raises(WebSocketDisconnect) as exc_info:
            ws.receive_text()
        assert exc_info.value.code == 4001

    # Simultaneous sessions: disconnecting User A does NOT affect Admin
    with client.websocket_connect(f"/api/bridge/ws?token={t_admin}&device_name=AdminPC") as ws_admin:
        assert ws_admin.receive_json()["type"] == "auth_ok"
        with client.websocket_connect(f"/api/bridge/ws?token={t_a}&device_name=AlicePC") as ws_a:
            assert ws_a.receive_json()["type"] == "auth_ok"
            assert client.get("/api/bridge/status", headers=_bearer(admin_tok)).json()["device_name"] == "AdminPC"
            assert client.get("/api/bridge/status", headers=_bearer(tok_a)).json()["device_name"] == "AlicePC"

            # User A disconnects own bridge -> Admin stays connected!
            disc = client.post("/api/bridge/disconnect", headers=_bearer(tok_a)).json()
            assert disc["disconnected"] is True
            assert client.get("/api/bridge/status", headers=_bearer(tok_a)).json()["connected"] is False
            assert client.get("/api/bridge/status", headers=_bearer(admin_tok)).json()["connected"] is True
            assert client.get("/api/bridge/status", headers=_bearer(admin_tok)).json()["device_name"] == "AdminPC"

    # Disabling User A immediately disconnects any live PC Companion WS session AND leaves Admin connected
    with client.websocket_connect(f"/api/bridge/ws?token={t_admin}&device_name=AdminPC2") as ws_admin:
        assert ws_admin.receive_json()["type"] == "auth_ok"
        with client.websocket_connect(f"/api/bridge/ws?token={t_a}&device_name=AlicePC2") as ws_a:
            assert ws_a.receive_json()["type"] == "auth_ok"
            assert client.get("/api/bridge/status", headers=_bearer(tok_a)).json()["connected"] is True
            client.patch(f"/api/auth/users/{uid_a}", headers=_bearer(admin_tok), json={"enabled": False})
            assert pc_bridge.bridge_manager._sessions.get(uid_a) is None
            assert pc_bridge.bridge_manager._sessions.get(uid_admin) is not None
            assert client.get("/api/bridge/status", headers=_bearer(admin_tok)).json()["device_name"] == "AdminPC2"

    # Disabled user's pairing token no longer resolves
    assert pc_bridge.resolve_bridge_token(t_a) is None


async def test_layer5_pc_bridge_rpc_isolation():
    pc_bridge.bridge_manager.reset_state()

    class _FakeWS:
        def __init__(self, label: str):
            self.label = label
            self.sent: list[dict] = []
            self.closed = False

        async def send_text(self, text: str) -> None:
            self.sent.append(json.loads(text))

        async def close(self, code: int = 1000, reason: str = "") -> None:
            self.closed = True

    ws_admin = _FakeWS("admin")
    ws_a = _FakeWS("alice")
    s_admin = await pc_bridge.bridge_manager.register_connection(ws_admin, device_name="AdminPC", user_id="usr_admin")
    s_a = await pc_bridge.bridge_manager.register_connection(ws_a, device_name="AlicePC", user_id="usr_alice123")

    rpc_task = asyncio.create_task(pc_bridge.call_pc_rpc("ping_info", {"x": 1}, timeout=2.0, user_id="usr_admin"))
    await asyncio.sleep(0.02)
    assert len(ws_admin.sent) == 1 and len(ws_a.sent) == 0
    req_id = ws_admin.sent[0]["id"]

    # User A attempting to spoof RPC response for Admin's req_id is ignored!
    await pc_bridge.bridge_manager.handle_incoming_message(
        s_a.session_id,
        {"type": "rpc_response", "id": req_id, "ok": True, "result": {"spoof": True}},
        user_id="usr_alice123",
    )
    assert not rpc_task.done()

    # Admin's own session resolves it cleanly
    await pc_bridge.bridge_manager.handle_incoming_message(
        s_admin.session_id,
        {"type": "rpc_response", "id": req_id, "ok": True, "result": {"owner": "admin"}},
        user_id="usr_admin",
    )
    assert await rpc_task == {"owner": "admin"}
    pc_bridge.bridge_manager.reset_state()


# ---------------------------------------------------------------------------
# 6. OAuth & Feishu Bot multi-tenant routing
# ---------------------------------------------------------------------------
async def test_layer6_oauth_state_and_feishu_bot_isolation(mt_env, monkeypatch: pytest.MonkeyPatch):
    client, _ = mt_env
    monkeypatch.setenv("FEISHU_VERIFICATION_TOKEN", "env-admin-ver-token")
    monkeypatch.setenv("FEISHU_ENCRYPT_KEY", "env-admin-enc-key")
    monkeypatch.setenv("FEISHU_ALLOWED_OPEN_IDS", "ou_env_admin")

    admin_tok, _ = _login_admin(client)
    tok_a, user_a = _register_user(client, admin_tok, "alice")
    uid_a = user_a["id"]

    # OAuth state strictly bound to initiating user
    con_admin = client.post(
        "/api/connectors",
        headers=_bearer(admin_tok),
        json={
            "provider": "github",
            "label": "admin oauth",
            "auth_kind": "oauth2_pkce",
            "client_id": "cid_admin",
        },
    ).json()
    con_a = client.post(
        "/api/connectors",
        headers=_bearer(tok_a),
        json={
            "provider": "github",
            "label": "alice oauth",
            "auth_kind": "oauth2_pkce",
            "client_id": "cid_alice",
        },
    ).json()

    start_a = await connectors.start_oauth_pkce(con_a["id"], user_id=uid_a)
    state_a = start_a["state"]
    assert connectors.consume_oauth_state(state_a, user_id=config.DEFAULT_ADMIN_USER_ID)["ok"] is False

    token_transport = httpx.MockTransport(
        lambda req: httpx.Response(200, json={"access_token": "gho_alice_oauth_tok_123456", "token_type": "bearer"})
    )
    comp = await connectors.complete_oauth_pkce(state_a, "code_alice_123", transport=token_transport)
    assert comp["ok"] is True
    assert comp["connector_id"] == con_a["id"]
    # Replay rejected
    assert (await connectors.complete_oauth_pkce(state_a, "code_alice_123", transport=token_transport))["ok"] is False
    # Admin's connector remains pending_oauth
    assert connectors.get_connector_masked(con_admin["id"], user_id=config.DEFAULT_ADMIN_USER_ID)["status"] == "pending_oauth"

    # Feishu bot: User A does NOT inherit Admin env secrets!
    admin_fb = client.get("/api/connectors/feishu/bot-config", headers=_bearer(admin_tok)).json()
    a_fb = client.get("/api/connectors/feishu/bot-config", headers=_bearer(tok_a)).json()
    assert admin_fb["configured"] is True
    assert admin_fb["callback_url_hint"].endswith("/api/connectors/feishu/events")
    assert a_fb["configured"] is False
    assert a_fb["has_verification_token"] is False
    assert a_fb["has_encrypt_key"] is False
    assert a_fb["allowed_open_ids"] == []
    assert a_fb["callback_url_hint"].endswith(f"/api/connectors/feishu/{uid_a}/events")

    # Configure User A's own Feishu bot token & open_id whitelist
    client.put(
        "/api/connectors/feishu/bot-config",
        headers=_bearer(tok_a),
        json={"verification_token": "alice-ver-tok-999", "allowed_open_ids": ["ou_alice_only"]},
    )
    # Invalid / unknown user_id endpoint -> 404
    assert client.post("/api/connectors/feishu/not-a-valid-uid/events", json={}).status_code == 404
    assert client.post("/api/connectors/feishu/usr_nonexistent99/events", json={}).status_code == 404
    # Admin's token rejected on User A's endpoint -> 401
    r_wrong = client.post(
        f"/api/connectors/feishu/{uid_a}/events",
        json={"type": "url_verification", "token": "env-admin-ver-token", "challenge": "bad"},
    )
    assert r_wrong.status_code == 401
    # User A's token succeeds on User A's endpoint
    r_ok = client.post(
        f"/api/connectors/feishu/{uid_a}/events",
        json={"type": "url_verification", "token": "alice-ver-tok-999", "challenge": "good"},
    )
    assert r_ok.status_code == 200 and r_ok.json() == {"challenge": "good"}

    # Admin's open_id is rejected by User A's whitelist
    evt_admin_oid = {
        "schema": "2.0",
        "header": {"event_id": "ev_wl_test", "event_type": "im.message.receive_v1", "token": "alice-ver-tok-999"},
        "event": {
            "sender": {"sender_type": "user", "sender_id": {"open_id": "ou_env_admin"}},
            "message": {"message_id": "m1", "chat_type": "p2p", "message_type": "text", "content": json.dumps({"text": "hi"})},
        },
    }
    r_wl = client.post(f"/api/connectors/feishu/{uid_a}/events", json=evt_admin_oid)
    assert r_wl.status_code == 200 and r_wl.json().get("ignored") == "sender_not_whitelisted"

    # Disabled user's Feishu events endpoint -> 404
    client.patch(f"/api/auth/users/{uid_a}", headers=_bearer(admin_tok), json={"enabled": False})
    assert client.post(
        f"/api/connectors/feishu/{uid_a}/events",
        json={"type": "url_verification", "token": "alice-ver-tok-999", "challenge": "x"},
    ).status_code == 404


# ---------------------------------------------------------------------------
# 7. Scheduler & scheduled_jobs isolation
# ---------------------------------------------------------------------------
async def test_layer7_scheduler_and_jobs_isolation(mt_env):
    client, _ = mt_env
    admin_tok, _ = _login_admin(client)
    tok_a, user_a = _register_user(client, admin_tok, "alice")
    tok_b, user_b = _register_user(client, admin_tok, "bob")
    uid_a, uid_b = user_a["id"], user_b["id"]

    # Admin has Feishu webhook; User A has none; User B is disabled
    set_setting("feishu_webhook_url", "https://open.feishu.cn/open-apis/bot/v2/hook/admin-hook", user_id=config.DEFAULT_ADMIN_USER_ID)
    client.patch(f"/api/auth/users/{uid_b}", headers=_bearer(admin_tok), json={"enabled": False})

    due_dt = config.now_cst() - timedelta(minutes=1)
    due_iso = due_dt.isoformat(timespec="seconds")
    with get_conn() as conn:
        conn.execute(
            "INSERT INTO reminders (id, user_id, title, detail, kind, trigger_at, channels_json, status, created_at) VALUES ('rem_sched_a', ?, 'Alice Due', 'd', 'once', ?, '[\"feishu\",\"web\"]', 'pending', ?)",
            (uid_a, due_iso, due_iso),
        )
        conn.execute(
            "INSERT INTO reminders (id, user_id, title, detail, kind, trigger_at, channels_json, status, created_at) VALUES ('rem_sched_b', ?, 'Bob Disabled Due', 'd', 'once', ?, '[\"feishu\",\"web\"]', 'pending', ?)",
            (uid_b, due_iso, due_iso),
        )

    webhook_hits: list[str] = []

    def _mock_http(request: httpx.Request) -> httpx.Response:
        webhook_hits.append(str(request.url))
        return httpx.Response(200, json={"code": 0})

    stats = await scheduler.run_scheduler_tick(
        now=config.now_cst(),
        transport=httpx.MockTransport(_mock_http),
    )
    assert stats["sent"] == 1
    # User A's reminder MUST NOT have used Admin's webhook!
    assert webhook_hits == []

    with get_conn() as conn:
        assert conn.execute("SELECT status FROM reminders WHERE id = 'rem_sched_a'").fetchone()["status"] == "sent"
        assert conn.execute("SELECT status FROM reminders WHERE id = 'rem_sched_b'").fetchone()["status"] == "pending"
        # System card written ONLY to User A's messages, never Admin's or User B's
        admin_cards = conn.execute(
            "SELECT COUNT(*) FROM messages WHERE user_id = ? AND content LIKE '%Alice Due%'",
            (config.DEFAULT_ADMIN_USER_ID,),
        ).fetchone()[0]
        a_cards = conn.execute(
            "SELECT COUNT(*) FROM messages WHERE user_id = ? AND content LIKE '%Alice Due%'",
            (uid_a,),
        ).fetchone()[0]
        assert admin_cards == 0
        assert a_cards == 1

    # Due scheduled_jobs: disabled User B skipped, User A runs inside User A's scope
    with get_conn() as conn:
        conn.execute(
            "INSERT INTO scheduled_jobs (id, user_id, name, prompt, cron_expr, next_run_at, enabled, created_at, updated_at) VALUES ('job_due_b', ?, 'BobJob', 'p', '0 9 * * *', ?, 1, ?, ?)",
            (uid_b, due_iso, due_iso, due_iso),
        )
        conn.execute(
            "INSERT INTO scheduled_jobs (id, user_id, name, prompt, cron_expr, next_run_at, enabled, created_at, updated_at) VALUES ('job_due_a', ?, 'AliceJob', 'p', '0 9 * * *', ?, 1, ?, ?)",
            (uid_a, due_iso, due_iso, due_iso),
        )
    # Configure mock OpenAI provider ONLY for User A (Admin has no key leak risk)
    client.post(
        "/api/settings/providers",
        headers=_bearer(tok_a),
        json={
            "name": "Alice Mock LLM",
            "protocol": "openai",
            "base_url": "https://mock.alice.example/v1",
            "api_key": "sk-alice-mock-key-123456",
            "fast_model": "mock-fast",
            "strong_model": "mock-strong",
            "is_default": True,
        },
    )

    seen_llm_auths: list[str] = []

    def _mock_job_http(request: httpx.Request) -> httpx.Response:
        seen_llm_auths.append(request.headers.get("authorization", ""))
        sse = (
            'data: {"choices":[{"delta":{"content":"ALICE_JOB_DONE"}}],"usage":{"prompt_tokens":10,"completion_tokens":5}}\n\n'
            "data: [DONE]\n\n"
        )
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=sse.encode("utf-8"))

    j_stats = await scheduled_jobs.run_due_scheduled_jobs(
        now=config.now_cst(),
        transport=httpx.MockTransport(_mock_job_http),
    )
    assert j_stats["ran"] == 1
    assert seen_llm_auths == ["Bearer sk-alice-mock-key-123456"]

    with get_conn() as conn:
        assert conn.execute("SELECT run_count FROM scheduled_jobs WHERE id = 'job_due_a'").fetchone()["run_count"] == 1
        assert conn.execute("SELECT run_count FROM scheduled_jobs WHERE id = 'job_due_b'").fetchone()["run_count"] == 0
        assert conn.execute(
            "SELECT COUNT(*) FROM messages WHERE user_id = ? AND content LIKE '%ALICE_JOB_DONE%'",
            (uid_a,),
        ).fetchone()[0] == 1
        assert conn.execute(
            "SELECT COUNT(*) FROM messages WHERE user_id = ? AND content LIKE '%ALICE_JOB_DONE%'",
            (config.DEFAULT_ADMIN_USER_ID,),
        ).fetchone()[0] == 0
