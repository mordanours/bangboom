from __future__ import annotations

import json
from datetime import timedelta
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from app import config
from app.db.database import get_conn, init_db
from app.main import app
from app.services import agent_runner, pc_bridge, security
from app.services.llm_router import ToolSpec
from app.services.tool_registry import build_tool_catalog, record_tool_call
from app.services.tools import TOOL_SPECS, ToolExecContext, execute_tool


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
    monkeypatch.setattr(agent_runner, "_RESUME_TRANSPORT_OVERRIDE", None)
    monkeypatch.setenv("ADMIN_PASSWORD", "test-secret-pw")
    monkeypatch.setenv("JWT_SECRET", "super-secret-jwt-value-for-testing-only-12345")
    monkeypatch.setenv("FERNET_KEY", "test-fernet-passphrase-for-tool-registry")
    security.reset_rate_limiter()
    pc_bridge.bridge_manager.reset_state()
    init_db()
    with TestClient(app) as client:
        yield client, data_dir
    pc_bridge.bridge_manager.reset_state()


def _login_headers(
    client: TestClient,
    pw: str = "test-secret-pw",
    username: str | None = None,
) -> dict[str, str]:
    payload: dict[str, str] = {"password": pw}
    if username:
        payload["username"] = username
    resp = client.post("/api/auth/login", json=payload)
    assert resp.status_code == 200, resp.text
    return {"Authorization": f"Bearer {resp.json()['access_token']}"}


def _register_user(
    client: TestClient,
    admin_headers: dict[str, str],
    username: str,
    password: str = "user-pass-123",
) -> tuple[str, dict[str, str]]:
    inv = client.post(
        "/api/auth/invites",
        headers=admin_headers,
        json={"label": f"invite-{username}", "max_uses": 1},
    )
    assert inv.status_code == 200, inv.text
    code = inv.json()["code"]
    reg = client.post(
        "/api/auth/register",
        json={
            "username": username,
            "password": password,
            "display_name": username,
            "invite_code": code,
        },
    )
    assert reg.status_code == 200, reg.text
    data = reg.json()
    return data["user"]["id"], {"Authorization": f"Bearer {data['access_token']}"}


def test_tools_catalog_endpoint_returns_all_specs_and_filters(isolated_env):
    client, _ = isolated_env

    # Requires auth
    unauth = client.get("/api/tools")
    assert unauth.status_code == 401

    headers = _login_headers(client)
    resp = client.get("/api/tools", headers=headers)
    assert resp.status_code == 200, resp.text
    body = resp.json()

    assert body["registered_total"] == len(TOOL_SPECS)
    assert body["total"] == len(TOOL_SPECS)
    assert body["stats"]["scope"] == "all"
    assert body["stats"]["window_days"] == 7

    for required_cat in ("文件", "空间", "沙箱", "搜索", "通知", "PC"):
        assert required_cat in body["categories"]

    tools_by_name = {item["name"]: item for item in body["tools"]}
    assert set(tools_by_name.keys()) == {spec.name for spec in TOOL_SPECS}

    for item in body["tools"]:
        assert item["description"]
        assert not item["description"].startswith("【")
        assert item["permission_level"] in {"L0", "L1", "L2"}
        assert item["category"]
        assert item["params_summary"]

    # Check representative tool details
    ws = tools_by_name["web_search"]
    assert ws["category"] == "搜索"
    assert ws["permission_level"] == "L0"
    assert "query* (string)" in ws["params_summary"]
    assert any(p["name"] == "query" and p["required"] is True for p in ws["parameters"])

    sbx = tools_by_name["run_cloud_sandbox"]
    assert sbx["category"] == "沙箱"
    assert sbx["permission_level"] == "L2"

    conn_call = tools_by_name["connector_call"]
    assert conn_call["permission_level"] == "L2"
    assert conn_call["permission_note"]

    pc_status = tools_by_name["pc_companion_status"]
    assert pc_status["category"] == "PC"
    assert pc_status["params_summary"] == "无参数"

    # Filter by category, permission_level, and search query
    res_pc = client.get("/api/tools", headers=headers, params={"category": "PC"})
    assert res_pc.status_code == 200
    assert res_pc.json()["total"] > 0
    assert all(t["category"] == "PC" for t in res_pc.json()["tools"])

    res_l2 = client.get("/api/tools", headers=headers, params={"permission_level": "L2"})
    assert res_l2.status_code == 200
    assert res_l2.json()["total"] > 0
    assert all(t["permission_level"] == "L2" for t in res_l2.json()["tools"])

    res_q = client.get("/api/tools", headers=headers, params={"q": "artifact"})
    assert res_q.status_code == 200
    q_names = {t["name"] for t in res_q.json()["tools"]}
    assert {"read_artifact", "save_artifact", "delete_artifact"}.issubset(q_names)


def test_tool_catalog_fallback_inference_for_minimal_tool_spec():
    specs = [
        ToolSpec(
            name="custom_web_lookup",
            description="【L0】查询自定义网页资料。",
            parameters={"type": "object", "properties": {"q": {"type": "string"}}, "required": ["q"]},
        ),
        ToolSpec(
            name="custom_hybrid_action",
            description="【L0 读 / L2 写拦截】混合读写测试工具。",
            parameters={"type": "object", "properties": {}},
        ),
    ]
    catalog = build_tool_catalog(specs)
    assert catalog[0]["category"] == "搜索"
    assert catalog[0]["permission_level"] == "L0"
    assert catalog[0]["params_summary"] == "q* (string)"

    assert catalog[1]["permission_level"] == "L2"
    assert "L0" in catalog[1]["permission_note"]
    assert catalog[1]["params_summary"] == "无参数"


async def test_execute_tool_records_success_failure_and_missing_tools(isolated_env):
    client, _ = isolated_env
    admin_headers = _login_headers(client)

    ctx = ToolExecContext(task_id="tsk_stats_1", current_space_id=None)
    with config.user_scope(config.DEFAULT_ADMIN_USER_ID):
        ok_res = await execute_tool("pc_companion_status", {}, ctx)
        assert ok_res["ok"] is True

        fail_res = await execute_tool(
            "update_profile_or_memory",
            {"target": "profile", "new_bullet": ""},
            ctx,
        )
        assert fail_res["ok"] is False

        miss_res1 = await execute_tool("send_email", {"to": "a@example.com"}, ctx)
        assert miss_res1["ok"] is False
        assert "未知工具" in miss_res1["error"]

        miss_res2 = await execute_tool("send_email", {"to": "b@example.com"}, ctx)
        assert miss_res2["ok"] is False

        miss_res3 = await execute_tool("export_pptx", {}, ctx)
        assert miss_res3["ok"] is False

    resp = client.get("/api/tools", headers=admin_headers)
    assert resp.status_code == 200
    data = resp.json()
    stats = data["stats"]

    assert stats["total_calls"] == 2
    assert stats["success_calls"] == 1
    assert stats["failed_calls"] == 1
    assert stats["missing_calls"] == 3

    top_map = {item["tool_name"]: item for item in stats["top_tools"]}
    assert top_map["pc_companion_status"]["total_calls"] == 1
    assert top_map["pc_companion_status"]["success_calls"] == 1
    assert top_map["pc_companion_status"]["failed_calls"] == 0
    assert top_map["update_profile_or_memory"]["total_calls"] == 1
    assert top_map["update_profile_or_memory"]["failed_calls"] == 1

    assert stats["missing_tools"][0]["tool_name"] == "send_email"
    assert stats["missing_tools"][0]["count"] == 2
    assert stats["missing_tools"][1]["tool_name"] == "export_pptx"
    assert stats["missing_tools"][1]["count"] == 1

    tools_map = {item["name"]: item for item in data["tools"]}
    assert tools_map["pc_companion_status"]["call_count_7d"] == 1
    assert tools_map["pc_companion_status"]["success_count_7d"] == 1
    assert tools_map["update_profile_or_memory"]["failed_count_7d"] == 1


def test_tool_stats_role_scope_and_7d_window(isolated_env):
    client, _ = isolated_env
    admin_headers = _login_headers(client)
    alice_id, alice_headers = _register_user(client, admin_headers, "alice_tools")
    bob_id, bob_headers = _register_user(client, admin_headers, "bob_tools")

    now = config.now_cst()
    recent_ts = (now - timedelta(hours=2)).isoformat(timespec="seconds")
    old_ts = (now - timedelta(days=10)).isoformat(timespec="seconds")

    # Admin recent calls + 1 expired (>7d) call
    record_tool_call(
        tool_name="web_search",
        success=True,
        user_id=config.DEFAULT_ADMIN_USER_ID,
        called_at=recent_ts,
    )
    record_tool_call(
        tool_name="web_search",
        success=True,
        user_id=config.DEFAULT_ADMIN_USER_ID,
        called_at=old_ts,
    )
    record_tool_call(
        tool_name="admin_missing_tool",
        success=False,
        is_missing=True,
        user_id=config.DEFAULT_ADMIN_USER_ID,
        called_at=recent_ts,
    )

    # Alice recent calls
    record_tool_call(tool_name="save_artifact", success=True, user_id=alice_id, called_at=recent_ts)
    record_tool_call(tool_name="save_artifact", success=True, user_id=alice_id, called_at=recent_ts)
    record_tool_call(tool_name="save_artifact", success=False, user_id=alice_id, called_at=recent_ts)
    record_tool_call(
        tool_name="alice_missing_tool",
        success=False,
        is_missing=True,
        user_id=alice_id,
        called_at=recent_ts,
    )

    # Bob recent missing tool
    record_tool_call(
        tool_name="bob_missing_tool",
        success=False,
        is_missing=True,
        user_id=bob_id,
        called_at=recent_ts,
    )

    # Admin sees all users within 7 days (excludes old_ts)
    admin_resp = client.get("/api/tools", headers=admin_headers).json()
    assert admin_resp["stats"]["scope"] == "all"
    assert admin_resp["stats"]["total_calls"] == 4
    assert admin_resp["stats"]["success_calls"] == 3
    assert admin_resp["stats"]["failed_calls"] == 1
    assert admin_resp["stats"]["missing_calls"] == 3
    assert admin_resp["stats"]["top_tools"][0]["tool_name"] == "save_artifact"
    assert admin_resp["stats"]["top_tools"][0]["total_calls"] == 3
    admin_missing_names = {m["tool_name"] for m in admin_resp["stats"]["missing_tools"]}
    assert admin_missing_names == {"admin_missing_tool", "alice_missing_tool", "bob_missing_tool"}

    # Admin with days=30 includes the 10-day-old call
    admin_30d = client.get("/api/tools", headers=admin_headers, params={"days": 30}).json()
    assert admin_30d["stats"]["total_calls"] == 5

    # Alice only sees her own stats
    alice_resp = client.get("/api/tools", headers=alice_headers).json()
    assert alice_resp["stats"]["scope"] == "self"
    assert alice_resp["stats"]["total_calls"] == 3
    assert alice_resp["stats"]["success_calls"] == 2
    assert alice_resp["stats"]["failed_calls"] == 1
    assert alice_resp["stats"]["missing_calls"] == 1
    assert [t["tool_name"] for t in alice_resp["stats"]["top_tools"]] == ["save_artifact"]
    assert [m["tool_name"] for m in alice_resp["stats"]["missing_tools"]] == ["alice_missing_tool"]

    alice_tools = {t["name"]: t for t in alice_resp["tools"]}
    assert alice_tools["save_artifact"]["call_count_7d"] == 3
    assert alice_tools["web_search"]["call_count_7d"] == 0

    # Bob only sees his own missing tool
    bob_resp = client.get("/api/tools", headers=bob_headers).json()
    assert bob_resp["stats"]["scope"] == "self"
    assert bob_resp["stats"]["total_calls"] == 0
    assert bob_resp["stats"]["missing_calls"] == 1
    assert [m["tool_name"] for m in bob_resp["stats"]["missing_tools"]] == ["bob_missing_tool"]


async def test_agent_runner_records_existing_and_missing_tool_calls(isolated_env):
    client, _ = isolated_env
    admin_headers = _login_headers(client)
    res = client.put(
        "/api/settings/providers/prov_deepseek",
        headers=admin_headers,
        json={"api_key": "sk-mock-key", "is_default": True},
    )
    assert res.status_code == 200

    now = config.now_cst_iso()
    with get_conn() as conn:
        conn.execute(
            "INSERT INTO messages (id, user_id, space_id, task_id, role, content, attachments_json, created_at) "
            "VALUES ('msg_tr_1', 'usr_admin', NULL, 'tsk_tr_1', 'user', '测试工具统计', '[]', ?)",
            (now,),
        )
        conn.execute(
            "INSERT INTO tasks (id, user_id, space_id, title, kind, status, steps_json, created_at) "
            "VALUES ('tsk_tr_1', 'usr_admin', NULL, '测试工具统计', 'chat_agent', 'running', '[]', ?)",
            (now,),
        )

    turn = {"n": 0}

    def mock_llm(request: httpx.Request) -> httpx.Response:
        turn["n"] += 1
        if turn["n"] == 1:
            chunks = [
                {
                    "choices": [
                        {
                            "delta": {
                                "tool_calls": [
                                    {
                                        "index": 0,
                                        "id": "call_ok_1",
                                        "function": {
                                            "name": "pc_companion_status",
                                            "arguments": "{}",
                                        },
                                    },
                                    {
                                        "index": 1,
                                        "id": "call_miss_1",
                                        "function": {
                                            "name": "create_calendar_event",
                                            "arguments": json.dumps({"title": "开会"}, ensure_ascii=False),
                                        },
                                    },
                                ]
                            }
                        }
                    ]
                }
            ]
            body = "".join(f"data: {json.dumps(c, ensure_ascii=False)}\n\n" for c in chunks) + "data: [DONE]\n\n"
            return httpx.Response(200, content=body.encode("utf-8"), headers={"content-type": "text/event-stream"})

        final_chunk = {"choices": [{"delta": {"content": "已检查完成，目前没有日历事件工具。"}}]}
        body = f"data: {json.dumps(final_chunk, ensure_ascii=False)}\n\ndata: [DONE]\n\n"
        return httpx.Response(200, content=body.encode("utf-8"), headers={"content-type": "text/event-stream"})

    transport = httpx.MockTransport(mock_llm)
    await agent_runner.run_agent_task(
        task_id="tsk_tr_1",
        space_id=None,
        user_msg_id="msg_tr_1",
        transport=transport,
        user_id=config.DEFAULT_ADMIN_USER_ID,
    )

    stats = client.get("/api/tools", headers=admin_headers).json()["stats"]
    assert stats["total_calls"] == 1
    assert stats["success_calls"] == 1
    assert stats["missing_calls"] == 1
    assert stats["top_tools"][0]["tool_name"] == "pc_companion_status"
    assert stats["missing_tools"][0]["tool_name"] == "create_calendar_event"
