from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from app import config
from app.db.database import get_conn, init_db
from app.main import app
from app.services import agent_runner, connectors, context_builder, pc_bridge, security
from app.services.tools import ToolExecContext, execute_tool

REPO_ROOT = Path(__file__).resolve().parents[2]
COMPANION_PATH = REPO_ROOT / "pc_companion" / "companion.py"


def _load_companion_module():
    mod_name = "pc_companion_phase_b_mod"
    if mod_name in sys.modules:
        return sys.modules[mod_name]
    spec = importlib.util.spec_from_file_location(mod_name, COMPANION_PATH)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[mod_name] = mod
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture()
def companion_mod():
    return _load_companion_module()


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
    monkeypatch.setenv("ADMIN_PASSWORD", "phase-b-comp-pw")
    monkeypatch.setenv("JWT_SECRET", "phase-b-comp-jwt-secret-value-for-testing-123456")
    monkeypatch.setenv("FERNET_KEY", "phase-b-comp-fernet-passphrase-for-testing")
    security.reset_rate_limiter()
    pc_bridge.bridge_manager.reset_state()
    init_db()
    with TestClient(app) as client:
        yield client, data_dir
    pc_bridge.bridge_manager.reset_state()


def _login_headers(client: TestClient) -> dict[str, str]:
    resp = client.post("/api/auth/login", json={"password": "phase-b-comp-pw"})
    assert resp.status_code == 200, resp.text
    return {"Authorization": f"Bearer {resp.json()['access_token']}"}


def _enable_mock_provider(client: TestClient, headers: dict[str, str]) -> None:
    res = client.put(
        "/api/settings/providers/prov_deepseek",
        headers=headers,
        json={"api_key": "sk-mock-deepseek-key", "is_default": True},
    )
    assert res.status_code == 200, res.text


def test_companion_pure_helpers_classification_gate_redaction_and_profile(companion_mod, tmp_path: Path):
    # Isolated profile default (never daily browser profile)
    assert ".mini-muse" in str(companion_mod.DEFAULT_BROWSER_PROFILE_DIR)
    assert companion_mod.is_default_daily_browser_profile(companion_mod.DEFAULT_BROWSER_PROFILE_DIR) is False
    safe_dir = companion_mod.resolve_isolated_profile_dir(tmp_path / "isolated-browser")
    assert safe_dir == (tmp_path / "isolated-browser").resolve()

    daily_paths = [
        Path("C:/Users/alice/AppData/Local/Google/Chrome/User Data"),
        Path("C:/Users/alice/AppData/Local/Microsoft/Edge/User Data/Default"),
        Path("/Users/alice/Library/Application Support/Google/Chrome"),
        Path("/home/alice/.config/google-chrome"),
        Path("/home/alice/.mozilla/firefox/profiles/abc.default"),
    ]
    for daily in daily_paths:
        assert companion_mod.is_default_daily_browser_profile(daily) is True, str(daily)
        with pytest.raises(ValueError):
            companion_mod.resolve_isolated_profile_dir(daily)

    # classify_sensitive_target
    assert companion_mod.classify_sensitive_target(input_type="password") is not None
    assert companion_mod.classify_sensitive_target(autocomplete="one-time-code") is not None
    assert companion_mod.classify_sensitive_target(autocomplete="cc-number") is not None
    assert companion_mod.classify_sensitive_target(label="请输入短信验证码") is not None
    assert companion_mod.classify_sensitive_target(label="提交订单") is not None
    assert companion_mod.classify_sensitive_target(label="Pay / Checkout") is not None
    assert companion_mod.classify_sensitive_target(text="删除账户") is not None
    assert companion_mod.classify_sensitive_target(action="navigate", url="https://shop.example.com/checkout") is not None
    assert companion_mod.classify_sensitive_target(label="搜索文章", input_type="text") is None

    # detect_human_takeover_gate
    assert companion_mod.detect_human_takeover_gate(has_captcha_frame=True) is not None
    assert companion_mod.detect_human_takeover_gate(url="https://example.com/cdn-cgi/challenge") is not None
    assert companion_mod.detect_human_takeover_gate(title="Just a moment...", text="Verify you are human") is not None
    assert companion_mod.detect_human_takeover_gate(text="请使用手机扫码登录") is not None
    assert companion_mod.detect_human_takeover_gate(text="请输入短信验证码") is not None
    assert companion_mod.detect_human_takeover_gate(has_password_input=True) is not None
    assert companion_mod.detect_human_takeover_gate(url="https://example.com/login") is not None
    assert companion_mod.detect_human_takeover_gate(
        url="https://docs.example.com/guide",
        title="Developer Guide",
        text="Welcome to the public documentation.",
    ) is None

    # redact_sensitive_fields
    raw_elements = [
        {
            "ref": "e1",
            "tag": "input",
            "input_type": "password",
            "label": "Password",
            "value": "MyPlainPassword!",
            "cookies": "sid=secret",
            "storage_state": {"origins": []},
        },
        {
            "ref": "e2",
            "tag": "input",
            "input_type": "text",
            "label": "验证码",
            "value": "123456",
            "authorization": "Bearer topsecret",
        },
        {
            "ref": "e3",
            "tag": "input",
            "input_type": "text",
            "label": "搜索关键词",
            "value": "world models",
        },
    ]
    sanitized_els, sanitized_text = companion_mod.redact_sensitive_fields(
        raw_elements,
        "password=TopSecret123\n验证码：654321\nCookie: sid=abc\nAuthorization: Bearer tok999\nAuthorization: Basic dXNlcjpwYXNz\nAuthorization: Token tok_raw_777\nAuthorization: Digest resp_raw_888\n4111 2222 3333 4444",
    )
    assert sanitized_els[0]["value"] == "[REDACTED]"
    assert "cookies" not in sanitized_els[0]
    assert "storage_state" not in sanitized_els[0]
    assert sanitized_els[1]["value"] == "[REDACTED]"
    assert "authorization" not in sanitized_els[1]
    assert sanitized_els[2]["value"] == "world models"
    for leaked in (
        "TopSecret123",
        "654321",
        "sid=abc",
        "tok999",
        "dXNlcjpwYXNz",
        "tok_raw_777",
        "resp_raw_888",
        "4111 2222 3333 4444",
    ):
        assert leaked not in sanitized_text


async def test_companion_browser_open_url_and_act_guards(companion_mod, tmp_path: Path, monkeypatch):
    mgr = companion_mod.IsolatedBrowserManager(tmp_path / "browser-profile")

    # Rejects dangerous schemes
    for bad_url in ("file:///etc/passwd", "javascript:alert(1)", "data:text/html,hi", "ftp://example.com"):
        with pytest.raises(ValueError):
            await mgr.open_url(bad_url)

    # Sensitive target refused without approved=True
    mgr._ref_map["e1"] = {
        "selector": '[data-muse-ref="e1"]',
        "tag": "button",
        "role": "button",
        "label": "提交订单",
        "name": "submit_order",
        "input_type": "",
        "autocomplete": "",
        "text": "提交订单",
        "disabled": False,
        "url": "https://shop.example.com/cart",
    }
    res_unapproved = await mgr.act({"action": "click", "ref": "e1"})
    assert res_unapproved["ok"] is False
    assert res_unapproved["requires_approval"] is True

    # Sensitive navigate URL refused without approved=True
    res_nav_sens = await mgr.act({"action": "navigate", "url": "https://shop.example.com/checkout"})
    assert res_nav_sens["ok"] is False
    assert res_nav_sens["requires_approval"] is True

    # Takeover active refuses ALL actions (even non-sensitive scroll/back/navigate)
    pause_res = mgr.takeover("pause")
    assert pause_res["ok"] is True and pause_res["takeover_active"] is True
    for params in (
        {"action": "scroll", "direction": "down"},
        {"action": "back"},
        {"action": "navigate", "url": "https://example.com"},
        {"action": "click", "ref": "e1", "approved": True},
    ):
        refused = await mgr.act(params)
        assert refused["ok"] is False
        assert refused["takeover_active"] is True
        assert refused["needs_human_takeover"] is True

    resume_res = mgr.takeover("resume")
    assert resume_res["ok"] is True and resume_res["takeover_active"] is False

    # system_fallback mode works honestly when Playwright unavailable
    monkeypatch.setattr(companion_mod, "is_playwright_available", lambda: False)
    opened_urls: list[str] = []
    monkeypatch.setattr(companion_mod.webbrowser, "open", lambda u: (opened_urls.append(u), True)[1])
    fallback_open = await mgr.open_url("https://example.com/docs")
    assert fallback_open["opened"] is True
    assert fallback_open["isolated"] is False
    assert fallback_open["mode"] == "system_fallback"
    assert opened_urls == ["https://example.com/docs"]


def test_pc_bridge_status_fields_and_disconnect_endpoint(isolated_env):
    client, _ = isolated_env

    # Auth enforced on /api/bridge/disconnect
    assert client.post("/api/bridge/disconnect").status_code == 401

    headers = _login_headers(client)
    rot = client.post("/api/bridge/token", headers=headers)
    assert rot.status_code == 200
    token = rot.json()["token"]

    st0 = client.get("/api/bridge/status", headers=headers).json()
    assert st0["connected"] is False
    assert st0["browser_ready"] is False
    assert st0["takeover_active"] is False

    with client.websocket_connect(
        f"/api/bridge/ws?token={token}&device_name=IsoPC&os=Windows"
        "&capabilities=ollama_chat,open_browser_url,browser_isolated,browser_snapshot,browser_act,browser_takeover"
    ) as ws:
        hello = ws.receive_json()
        assert hello["type"] == "auth_ok"

        st_live = client.get("/api/bridge/status", headers=headers).json()
        assert st_live["connected"] is True
        assert st_live["device_name"] == "IsoPC"
        assert st_live["browser_ready"] is True
        assert st_live["takeover_active"] is False

        pc_bridge.set_takeover_active(True)
        st_paused = client.get("/api/bridge/status", headers=headers).json()
        assert st_paused["takeover_active"] is True

        disc = client.post("/api/bridge/disconnect", headers=headers)
        assert disc.status_code == 200, disc.text
        dbody = disc.json()
        assert dbody["ok"] is True
        assert dbody["disconnected"] is True
        assert dbody["connected"] is False

    st_after = client.get("/api/bridge/status", headers=headers).json()
    assert st_after["connected"] is False
    assert st_after["browser_ready"] is False
    assert st_after["takeover_active"] is False


async def test_pc_browser_tools_and_l2_approval_resolution(isolated_env, monkeypatch):
    client, _ = isolated_env
    headers = _login_headers(client)
    _enable_mock_provider(client, headers)

    with get_conn() as conn:
        conn.execute(
            "INSERT INTO messages (id, space_id, task_id, role, content, attachments_json, created_at) VALUES ('msg_br_1', NULL, 'tsk_br', 'user', '操作隔离浏览器', '[]', ?)",
            (config.now_cst_iso(),),
        )
        conn.execute(
            "INSERT INTO tasks (id, space_id, title, kind, status, steps_json, created_at) VALUES ('tsk_br', NULL, 'browser act', 'chat_agent', 'running', '[]', ?)",
            (config.now_cst_iso(),),
        )

    rpc_log: list[tuple[str, dict]] = []
    takeover_state = {"active": False}

    async def fake_rpc(method: str, params: dict | None = None, **_kwargs):
        p = dict(params or {})
        rpc_log.append((method, p))
        if method == "browser_open_url":
            return {"opened": True, "url": p["url"], "isolated": True, "mode": "playwright", "title": "Example"}
        if method == "browser_status":
            return {
                "available": True,
                "mode": "playwright",
                "profile_dir": "~/.mini-muse/browser-profile",
                "takeover_active": takeover_state["active"],
                "tabs": [{"index": 0, "url": "https://example.com", "title": "Example"}],
            }
        if method == "browser_snapshot":
            return {
                "ok": True,
                "url": "https://example.com/login",
                "title": "Sign in",
                "text": "Please sign in Authorization: Bearer secret_should_mask",
                "elements": [{"ref": "e1", "tag": "input", "role": "textbox", "label": "密码", "input_type": "password"}],
                "needs_human_takeover": True,
                "takeover_reason": "检测到登录墙或密码输入页面",
                "takeover_active": takeover_state["active"],
            }
        if method == "browser_takeover":
            takeover_state["active"] = p.get("mode") == "pause"
            return {"ok": True, "takeover_active": takeover_state["active"], "message": "ok"}
        if method == "browser_act":
            return {
                "ok": True,
                "action": p.get("action"),
                "url": "https://example.com/done",
                "title": "Done",
                "message": "已在元素 e1 完成输入（敏感字段内容已脱敏）。",
                "takeover_active": takeover_state["active"],
            }
        return {}

    monkeypatch.setattr(pc_bridge, "call_pc_rpc", fake_rpc)

    ctx = ToolExecContext(task_id="tsk_br")

    # pc_browser_open blocks non-http(s) and opens valid https
    bad_open = await execute_tool("pc_browser_open", {"url": "javascript:alert(1)"}, ctx)
    assert bad_open["ok"] is False
    assert rpc_log == []

    good_open = await execute_tool("pc_browser_open", {"url": "https://example.com"}, ctx)
    assert good_open["ok"] is True and good_open["isolated"] is True

    # pc_browser_status & pc_browser_snapshot
    st = await execute_tool("pc_browser_status", {}, ctx)
    assert st["ok"] is True and st["mode"] == "playwright"

    snap = await execute_tool("pc_browser_snapshot", {"max_chars": 200}, ctx)
    assert snap["ok"] is True
    assert snap["needs_human_takeover"] is True
    assert "guidance" in snap
    assert "secret_should_mask" not in json.dumps(snap, ensure_ascii=False)
    assert rpc_log[-1] == ("browser_snapshot", {"max_chars": 500})  # Clamped >= 500

    # pc_browser_takeover
    paused = await execute_tool("pc_browser_takeover", {"mode": "pause"}, ctx)
    assert paused["ok"] is True and paused["takeover_active"] is True
    resumed = await execute_tool("pc_browser_takeover", {"mode": "resume"}, ctx)
    assert resumed["ok"] is True and resumed["takeover_active"] is False

    # pc_browser_act on sensitive target creates Sentinel L2 approval and hides secret value
    raw_secret_val = "MySuperSensitiveBankPwd#2026"
    act_before = len(rpc_log)
    esc = await execute_tool(
        "pc_browser_act",
        {"action": "fill", "ref": "e1", "target_label": "登录密码", "value": raw_secret_val},
        ctx,
    )
    assert esc["ok"] is True
    assert esc["intercepted_by_sentinel"] is True
    assert len(rpc_log) == act_before  # Must NOT have called browser_act RPC yet!
    assert raw_secret_val not in json.dumps(esc, ensure_ascii=False)

    act_resp = client.get("/api/activity", headers=headers).json()
    apr = next(a for a in act_resp["approvals"] if a["action_type"] == "pc_browser_act" and a["status"] == "pending")
    assert "payload_json" not in apr
    assert "value_enc" not in apr["payload"]
    assert apr["payload"]["value"] == "***"
    assert raw_secret_val not in json.dumps(apr, ensure_ascii=False)

    # Verify encrypted at rest while pending (zero plaintext password in SQLite)
    with get_conn() as conn:
        pending_payload_raw = conn.execute(
            "SELECT payload_json FROM approvals WHERE id = ?", (apr["id"],)
        ).fetchone()["payload_json"]
    pending_payload = json.loads(pending_payload_raw)
    assert raw_secret_val not in pending_payload_raw
    assert pending_payload["value"] == "***"
    assert pending_payload.get("value_enc")

    # Approve -> forwards approved=True & value to RPC, then removes value_enc from persisted payload.
    resolved = client.post(
        f"/api/approvals/{apr['id']}/resolve",
        headers=headers,
        json={"decision": "approve"},
    )
    assert resolved.status_code == 200, resolved.text
    rbody = resolved.json()
    assert rbody["approval"]["status"] == "approved"
    assert "payload_json" not in rbody["approval"]
    assert "value_enc" not in rbody["approval"]["payload"]
    assert rbody["result"]["executed"] is True
    assert rbody["result"]["ok"] is True
    assert raw_secret_val not in json.dumps(rbody, ensure_ascii=False)

    last_method, last_params = rpc_log[-1]
    assert last_method == "browser_act"
    assert last_params["approved"] is True
    assert last_params["ref"] == "e1"
    assert last_params["value"] == raw_secret_val

    with get_conn() as conn:
        saved_payload = json.loads(
            conn.execute("SELECT payload_json FROM approvals WHERE id = ?", (apr["id"],)).fetchone()["payload_json"]
        )
    assert saved_payload["value"] == "***"
    assert "value_enc" not in saved_payload
    assert raw_secret_val not in json.dumps(saved_payload, ensure_ascii=False)


async def test_context_builder_normal_vs_lean_ollama_app_mode(isolated_env):
    client, _ = isolated_env
    headers = _login_headers(client)

    raw_pat = "ghp_ContextBuilderSecretNeverLeak123456"
    connectors.create_connector("github", "Ctx GH", "api_token", api_token=raw_pat)

    # Normal main & space system prompts include connector/bridge summary without leaking secrets.
    space = client.post(
        "/api/spaces",
        headers=headers,
        json={"name": "测试空间", "description": "验证上下文注入"},
    ).json()
    space_id = space["id"]

    main_msgs = context_builder.build_agent_messages(None)
    main_sys = main_msgs[0]["content"]
    assert "外部连接器与个人电脑状态" in main_sys
    assert "PC Companion" in main_sys
    assert "Ctx GH" in main_sys
    assert raw_pat not in main_sys

    space_msgs = context_builder.build_agent_messages(space_id)
    space_sys = space_msgs[0]["content"]
    assert "外部连接器与个人电脑状态" in space_sys
    assert "Ctx GH" in space_sys
    assert raw_pat not in space_sys

    # Lean Ollama app mode stays compact and does NOT inject connector/bridge summary.
    lean_msgs = agent_runner._build_lean_ollama_app_messages(space_id, "帮我做一个番茄钟微应用")
    lean_sys = lean_msgs[0]["content"]
    assert "外部连接器与个人电脑状态" not in lean_sys
    assert "Ctx GH" not in lean_sys
    assert "PC Companion" not in lean_sys
    assert raw_pat not in lean_sys
    assert len(lean_sys) < 1500
