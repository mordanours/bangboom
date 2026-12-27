from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from app import config
from app.db.database import get_conn, init_db
from app.main import app
from app.services import agent_runner, pc_bridge, security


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
    monkeypatch.setenv("FERNET_KEY", "test-fernet-passphrase-for-phase2-integration")
    security.reset_rate_limiter()
    pc_bridge.bridge_manager.reset_state()
    init_db()
    with TestClient(app) as client:
        yield client, data_dir
    pc_bridge.bridge_manager.reset_state()


def _login_headers(client: TestClient, pw: str = "test-secret-pw") -> dict[str, str]:
    resp = client.post("/api/auth/login", json={"password": pw})
    assert resp.status_code == 200, resp.text
    return {"Authorization": f"Bearer {resp.json()['access_token']}"}


def _enable_mock_provider(client: TestClient, headers: dict[str, str]) -> None:
    res = client.put(
        "/api/settings/providers/prov_deepseek",
        headers=headers,
        json={"api_key": "sk-mock-key", "is_default": True},
    )
    assert res.status_code == 200, res.text


def test_mounted_vault_and_bridge_routes(isolated_env):
    client, _ = isolated_env

    # Both Phase 2 routers must be mounted and protected by require_auth
    assert client.get("/api/vault").status_code == 401
    assert client.get("/api/bridge/status").status_code == 401
    assert client.post("/api/bridge/token").status_code == 401

    headers = _login_headers(client)

    # /api/vault CRUD & strict masking
    raw_secret = "VaultSecret-Phase2-9988"
    created = client.post(
        "/api/vault",
        headers=headers,
        json={
            "label": "校园算力平台",
            "domain": "hpc.example.edu",
            "username": "researcher@example.edu",
            "secret": raw_secret,
            "notes": "Phase2 集成测试",
        },
    )
    assert created.status_code == 200, created.text
    cred_id = created.json()["id"]
    assert raw_secret not in json.dumps(created.json(), ensure_ascii=False)

    listed = client.get("/api/vault", headers=headers)
    assert listed.status_code == 200
    assert len(listed.json()["credentials"]) == 1
    assert raw_secret not in json.dumps(listed.json(), ensure_ascii=False)

    deleted = client.delete(f"/api/vault/{cred_id}", headers=headers)
    assert deleted.status_code == 200
    assert client.get("/api/vault", headers=headers).json()["credentials"] == []

    # /api/bridge/status, /api/bridge/token, and /api/bridge/ws
    st0 = client.get("/api/bridge/status", headers=headers)
    assert st0.status_code == 200
    assert st0.json()["connected"] is False

    rot = client.post("/api/bridge/token", headers=headers)
    assert rot.status_code == 200
    token = rot.json()["token"]
    assert token.startswith("muse_pc_")

    st1 = client.get("/api/bridge/status", headers=headers)
    assert st1.status_code == 200
    assert st1.json()["has_token"] is True
    assert token not in json.dumps(st1.json())

    with client.websocket_connect(f"/api/bridge/ws?token={token}&device_name=LabPC&os=Windows") as ws:
        hello = ws.receive_json()
        assert hello["type"] == "auth_ok"
        st_live = client.get("/api/bridge/status", headers=headers).json()
        assert st_live["connected"] is True
        assert st_live["device_name"] == "LabPC"


async def test_save_and_read_space_app_tools_emit_sse(isolated_env):
    client, data_dir = isolated_env
    headers = _login_headers(client)
    _enable_mock_provider(client, headers)

    space = client.post(
        "/api/spaces",
        headers=headers,
        json={"name": "微应用联调空间", "description": "验证 save_space_app 与 SSE"},
    ).json()
    space_id = space["id"]
    slug = space["slug"]

    custom_html = "<!DOCTYPE html><html><body><h1>Muse Space App v2</h1></body></html>"

    with get_conn() as conn:
        conn.execute(
            "INSERT INTO messages (id, space_id, task_id, role, content, attachments_json, created_at) VALUES (?, ?, 'tsk_app', 'user', ?, '[]', ?)",
            ("msg_app_1", space_id, "帮我生成并检查微应用", config.now_cst_iso()),
        )
        conn.execute(
            "INSERT INTO tasks (id, space_id, title, kind, status, steps_json, created_at) VALUES ('tsk_app', ?, 'space app', 'chat_agent', 'running', '[]', ?)",
            (space_id, config.now_cst_iso()),
        )

    turn = {"n": 0}

    def llm_mock(_request: httpx.Request) -> httpx.Response:
        turn["n"] += 1
        if turn["n"] == 1:
            args = json.dumps({"html": custom_html, "summary": "生成极简交互面板"}, ensure_ascii=False)
            sse = "\n".join(
                [
                    f'data: {json.dumps({"choices": [{"delta": {"tool_calls": [{"index": 0, "id": "t_save", "function": {"name": "save_space_app", "arguments": args}}]}}]}, ensure_ascii=False)}',
                    "data: [DONE]",
                    "",
                ]
            )
        elif turn["n"] == 2:
            sse = "\n".join(
                [
                    f'data: {json.dumps({"choices": [{"delta": {"tool_calls": [{"index": 0, "id": "t_read", "function": {"name": "read_space_app", "arguments": "{}"}}]}}]}, ensure_ascii=False)}',
                    "data: [DONE]",
                    "",
                ]
            )
        else:
            sse = 'data: {"choices":[{"delta":{"content":"微应用已构建并回读确认。"}}]}\ndata: [DONE]\n\n'
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=sse.encode("utf-8"))

    res = await agent_runner.run_agent_task(
        task_id="tsk_app",
        space_id=space_id,
        user_msg_id="msg_app_1",
        transport=httpx.MockTransport(llm_mock),
    )
    assert res["status"] == "succeeded"

    # Verify space_app_updated SSE event was recorded on the task stream bus
    sse_chunks: list[str] = []
    async for chunk in agent_runner.subscribe_task_sse("tsk_app"):
        sse_chunks.append(chunk)
    full_sse = "".join(sse_chunks)
    assert "event: space_app_updated" in full_sse
    assert "生成极简交互面板" in full_sse

    # Verify app.html persisted and exposed via HTTP API
    assert (data_dir / "files" / "spaces" / slug / "app.html").read_text(encoding="utf-8") == custom_html
    got = client.get(f"/api/spaces/{space_id}/app", headers=headers)
    assert got.status_code == 200
    assert got.json()["has_app"] is True
    assert got.json()["html"] == custom_html


async def test_run_cloud_sandbox_l2_approval_and_execution(isolated_env):
    client, _ = isolated_env
    headers = _login_headers(client)
    _enable_mock_provider(client, headers)

    with get_conn() as conn:
        conn.execute(
            "INSERT INTO messages (id, space_id, task_id, role, content, attachments_json, created_at) VALUES (?, NULL, 'tsk_sbx', 'user', ?, '[]', ?)",
            ("msg_sbx_1", "在沙盒里计算 6 * 7", config.now_cst_iso()),
        )
        conn.execute(
            "INSERT INTO tasks (id, space_id, title, kind, status, steps_json, created_at) VALUES ('tsk_sbx', NULL, 'sandbox', 'chat_agent', 'running', '[]', ?)",
            (config.now_cst_iso(),),
        )

    turn = {"n": 0}

    def llm_mock(_request: httpx.Request) -> httpx.Response:
        turn["n"] += 1
        if turn["n"] == 1:
            args = json.dumps(
                {
                    "code": "print('SANDBOX_RESULT:', 6 * 7)",
                    "language": "python",
                    "timeout_sec": 10,
                    "reason": "计算 6 * 7 并输出结果",
                },
                ensure_ascii=False,
            )
            sse = "\n".join(
                [
                    f'data: {json.dumps({"choices": [{"delta": {"tool_calls": [{"index": 0, "id": "t_sbx", "function": {"name": "run_cloud_sandbox", "arguments": args}}]}}]}, ensure_ascii=False)}',
                    "data: [DONE]",
                    "",
                ]
            )
        else:
            sse = 'data: {"choices":[{"delta":{"content":"沙盒执行已提交审批，请确认。"}}]}\ndata: [DONE]\n\n'
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=sse.encode("utf-8"))

    res = await agent_runner.run_agent_task(
        task_id="tsk_sbx",
        space_id=None,
        user_msg_id="msg_sbx_1",
        transport=httpx.MockTransport(llm_mock),
    )
    assert res["status"] == "waiting_approval"

    act = client.get("/api/activity", headers=headers).json()
    apr = next(a for a in act["approvals"] if a["action_type"] == "run_cloud_sandbox" and a["status"] == "pending")
    assert "execution_result" not in apr["payload"]

    # Approve -> actually executes in isolated sandbox and writes execution_result + system_card
    resolved = client.post(
        f"/api/approvals/{apr['id']}/resolve",
        headers=headers,
        json={"decision": "approve"},
    )
    assert resolved.status_code == 200, resolved.text
    body = resolved.json()
    assert body["approval"]["status"] == "approved"
    assert body["result"]["executed"] is True
    assert body["result"]["ok"] is True
    assert "SANDBOX_RESULT: 42" in body["result"]["stdout"]
    assert body["approval"]["payload"]["execution_result"]["ok"] is True

    msgs = client.get("/api/messages?space_id=main", headers=headers).json()["messages"]
    assert any(
        m["role"] == "system_card" and "SANDBOX_RESULT: 42" in m["content"]
        for m in msgs
    )


async def test_pc_tools_l2_command_and_browser_auth(isolated_env, monkeypatch):
    client, _ = isolated_env
    headers = _login_headers(client)
    _enable_mock_provider(client, headers)

    rpc_calls: list[tuple[str, dict]] = []

    async def fake_call_pc_rpc(method: str, params: dict | None = None, **_kwargs):
        rpc_calls.append((method, params or {}))
        if method == "open_browser_url":
            return {"opened": True, "url": (params or {}).get("url")}
        if method == "run_command":
            return {"returncode": 0, "stdout": "PC_BRIDGE_CMD_OK", "stderr": "", "cwd": "D:/workspace"}
        return {}

    with get_conn() as conn:
        conn.execute(
            "INSERT INTO messages (id, space_id, task_id, role, content, attachments_json, created_at) VALUES (?, NULL, 'tsk_pc', 'user', ?, '[]', ?)",
            ("msg_pc_1", "检查电脑状态、拦截非法协议并申请运行命令", config.now_cst_iso()),
        )
        conn.execute(
            "INSERT INTO tasks (id, space_id, title, kind, status, steps_json, created_at) VALUES ('tsk_pc', NULL, 'pc bridge', 'chat_agent', 'running', '[]', ?)",
            (config.now_cst_iso(),),
        )

    turn = {"n": 0}

    def llm_mock(_request: httpx.Request) -> httpx.Response:
        turn["n"] += 1
        if turn["n"] == 1:
            tc0 = {"index": 0, "id": "pc0", "function": {"name": "pc_companion_status", "arguments": "{}"}}
            tc1 = {
                "index": 1,
                "id": "pc1",
                "function": {"name": "pc_open_browser_auth", "arguments": '{"url":"javascript:alert(1)"}'},
            }
            tc2 = {
                "index": 2,
                "id": "pc2",
                "function": {"name": "pc_open_browser_auth", "arguments": '{"url":"https://example.com/oauth"}'},
            }
            tc3 = {
                "index": 3,
                "id": "pc3",
                "function": {
                    "name": "pc_run_command",
                    "arguments": json.dumps({"command": "echo hi", "cwd": "proj", "reason": "验证本地工作区"}, ensure_ascii=False),
                },
            }
            sse = (
                f'data: {json.dumps({"choices": [{"delta": {"tool_calls": [tc0, tc1, tc2, tc3]}}]}, ensure_ascii=False)}\n'
                "data: [DONE]\n\n"
            )
        else:
            sse = 'data: {"choices":[{"delta":{"content":"已检查状态，命令已提交审批。"}}]}\ndata: [DONE]\n\n'
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=sse.encode("utf-8"))

    # First run with PC offline -> pc_open_browser_auth returns friendly offline message; pc_run_command queues L2 approval
    res = await agent_runner.run_agent_task(
        task_id="tsk_pc",
        space_id=None,
        user_msg_id="msg_pc_1",
        transport=httpx.MockTransport(llm_mock),
    )
    assert res["status"] == "waiting_approval"
    assert rpc_calls == []

    # Verify dangerous scheme rejected and offline message returned cleanly via tool execution
    from app.services.tools import ToolExecContext, execute_tool

    bad_scheme = await execute_tool("pc_open_browser_auth", {"url": "file:///etc/passwd"}, ToolExecContext(task_id="tsk_pc"))
    assert bad_scheme["ok"] is False
    offline_res = await execute_tool("pc_open_browser_auth", {"url": "https://example.com/login"}, ToolExecContext(task_id="tsk_pc"))
    assert offline_res["ok"] is False and offline_res["offline"] is True

    # Now patch pc_bridge.call_pc_rpc and test both L1 browser auth and L2 pc_run_command approval execution
    monkeypatch.setattr(pc_bridge, "call_pc_rpc", fake_call_pc_rpc)

    ok_browser = await execute_tool("pc_open_browser_auth", {"url": "https://example.com/login"}, ToolExecContext(task_id="tsk_pc"))
    assert ok_browser["ok"] is True
    assert ok_browser["rpc_result"]["opened"] is True

    act = client.get("/api/activity", headers=headers).json()
    apr = next(a for a in act["approvals"] if a["action_type"] == "pc_run_command" and a["status"] == "pending")
    resolved = client.post(f"/api/approvals/{apr['id']}/resolve", headers=headers, json={"decision": "approve"})
    assert resolved.status_code == 200, resolved.text
    rbody = resolved.json()
    assert rbody["result"]["executed"] is True
    assert rbody["result"]["rpc_result"]["stdout"] == "PC_BRIDGE_CMD_OK"
    assert ("run_command", {"command": "echo hi", "cwd": "proj"}) in rpc_calls

    msgs = client.get("/api/messages?space_id=main", headers=headers).json()["messages"]
    assert any(m["role"] == "system_card" and "PC_BRIDGE_CMD_OK" in m["content"] for m in msgs)


async def test_vault_tools_and_l2_credential_gating(isolated_env):
    client, _ = isolated_env
    headers = _login_headers(client)
    _enable_mock_provider(client, headers)

    raw_user = "alice.secret@example.com"
    raw_secret = "NeverExposeThisPassword#2026"
    cred = client.post(
        "/api/vault",
        headers=headers,
        json={
            "label": "科研论文库",
            "domain": "papers.example.org",
            "username": raw_user,
            "secret": raw_secret,
            "notes": "需审批才可使用",
        },
    ).json()
    cred_id = cred["id"]

    with get_conn() as conn:
        conn.execute(
            "INSERT INTO messages (id, space_id, task_id, role, content, attachments_json, created_at) VALUES (?, NULL, 'tsk_vlt', 'user', ?, '[]', ?)",
            ("msg_vlt_1", "查看可用凭据并申请使用科研论文库凭据", config.now_cst_iso()),
        )
        conn.execute(
            "INSERT INTO tasks (id, space_id, title, kind, status, steps_json, created_at) VALUES ('tsk_vlt', NULL, 'vault gate', 'chat_agent', 'running', '[]', ?)",
            (config.now_cst_iso(),),
        )

    turn = {"n": 0}

    def llm_mock(request: httpx.Request) -> httpx.Response:
        # Ensure tool outputs sent back to LLM never contain raw secret or username
        req_text = request.content.decode("utf-8", errors="replace")
        assert raw_secret not in req_text
        assert raw_user not in req_text

        turn["n"] += 1
        if turn["n"] == 1:
            sse = "\n".join(
                [
                    'data: {"choices":[{"delta":{"tool_calls":[{"index":0,"id":"v1","function":{"name":"list_vault_credentials","arguments":"{}"}}]}}]}',
                    "data: [DONE]",
                    "",
                ]
            )
        elif turn["n"] == 2:
            args = json.dumps({"credential_id": cred_id, "purpose": "自动登录下载参考文献"}, ensure_ascii=False)
            sse = "\n".join(
                [
                    f'data: {json.dumps({"choices": [{"delta": {"tool_calls": [{"index": 0, "id": "v2", "function": {"name": "request_credential_use", "arguments": args}}]}}]}, ensure_ascii=False)}',
                    "data: [DONE]",
                    "",
                ]
            )
        else:
            sse = 'data: {"choices":[{"delta":{"content":"已提交凭据使用审批，请确认。"}}]}\ndata: [DONE]\n\n'
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=sse.encode("utf-8"))

    res = await agent_runner.run_agent_task(
        task_id="tsk_vlt",
        space_id=None,
        user_msg_id="msg_vlt_1",
        transport=httpx.MockTransport(llm_mock),
    )
    assert res["status"] == "waiting_approval"

    act = client.get("/api/activity", headers=headers).json()
    apr = next(a for a in act["approvals"] if a["action_type"] == "use_vault_credential" and a["status"] == "pending")
    assert raw_secret not in json.dumps(apr, ensure_ascii=False)

    resolved = client.post(f"/api/approvals/{apr['id']}/resolve", headers=headers, json={"decision": "approve"})
    assert resolved.status_code == 200, resolved.text
    rbody = resolved.json()
    assert rbody["approval"]["status"] == "approved"
    assert rbody["result"]["authorized"] is True
    assert rbody["result"]["credential_id"] == cred_id
    assert raw_secret not in json.dumps(rbody, ensure_ascii=False)

    msgs = client.get("/api/messages?space_id=main", headers=headers).json()["messages"]
    assert any(
        m["role"] == "system_card" and "已授权使用凭据" in m["content"] and raw_secret not in m["content"]
        for m in msgs
    )
