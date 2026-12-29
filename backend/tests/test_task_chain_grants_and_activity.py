from __future__ import annotations

import json
from datetime import datetime, timedelta
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from app import config
from app.db.database import get_conn, init_db
from app.main import app
from app.services import agent_runner, pc_bridge, security, vault
from app.services.artifacts_store import create_markdown_artifact
from app.services.context_builder import build_agent_messages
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
    monkeypatch.setenv("FERNET_KEY", "test-fernet-passphrase-for-task-grants")
    security.reset_rate_limiter()
    pc_bridge.bridge_manager.reset_state()
    init_db()
    with TestClient(app) as client:
        yield client, data_dir
    pc_bridge.bridge_manager.reset_state()


def _login_headers(client: TestClient, pw: str = "test-secret-pw", username: str | None = None) -> dict[str, str]:
    payload = {"password": pw}
    if username:
        payload["username"] = username
    resp = client.post("/api/auth/login", json=payload)
    assert resp.status_code == 200, resp.text
    return {"Authorization": f"Bearer {resp.json()['access_token']}"}


def _enable_mock_provider(client: TestClient, headers: dict[str, str]) -> None:
    res = client.put(
        "/api/settings/providers/prov_deepseek",
        headers=headers,
        json={"api_key": "sk-mock-key", "is_default": True},
    )
    assert res.status_code == 200, res.text


def _create_space(client: TestClient, headers: dict[str, str], name: str) -> dict:
    resp = client.post("/api/spaces", headers=headers, json={"name": name, "description": f"{name}描述"})
    assert resp.status_code == 200, resp.text
    return resp.json()


def _sse_tool_call(tc_id: str, name: str, args: dict) -> bytes:
    payload = {
        "choices": [
            {
                "delta": {
                    "tool_calls": [
                        {
                            "index": 0,
                            "id": tc_id,
                            "function": {
                                "name": name,
                                "arguments": json.dumps(args, ensure_ascii=False),
                            },
                        }
                    ]
                }
            }
        ]
    }
    return f"data: {json.dumps(payload, ensure_ascii=False)}\ndata: [DONE]\n\n".encode("utf-8")


def _sse_text(text: str) -> bytes:
    payload = {"choices": [{"delta": {"content": text}}]}
    return f"data: {json.dumps(payload, ensure_ascii=False)}\ndata: [DONE]\n\n".encode("utf-8")


async def test_space_level_sandbox_grant_auto_authorizes_new_tasks_and_isolates_other_spaces(
    isolated_env, monkeypatch
):
    """Approving run_cloud_sandbox once (default grant_scope='space') auto-authorizes:
    1) subsequent calls in the same resumed task chain, AND
    2) brand-new tasks (e.g. user sending '继续') in the SAME space,
    while DIFFERENT spaces and main chat MUST still require approval,
    and revoking the grant in Settings immediately re-enables approval."""
    client, _ = isolated_env
    headers = _login_headers(client)
    _enable_mock_provider(client, headers)

    space_a = _create_space(client, headers, "空间A-论文解析")
    space_b = _create_space(client, headers, "空间B-财务核对")

    now = config.now_cst_iso()
    with get_conn() as conn:
        conn.execute(
            "INSERT INTO messages (id, user_id, space_id, task_id, role, content, attachments_json, created_at) "
            "VALUES ('msg_chain_1', 'usr_admin', ?, 'tsk_chain_root', 'user', '分析数据并分两步跑沙箱', '[]', ?)",
            (space_a["id"], now),
        )
        conn.execute(
            "INSERT INTO tasks (id, user_id, space_id, title, kind, status, steps_json, created_at) "
            "VALUES ('tsk_chain_root', 'usr_admin', ?, '分析数据并分两步跑沙箱', 'chat_agent', 'waiting_approval', '[]', ?)",
            (space_a["id"], now),
        )
        conn.execute(
            """
            INSERT INTO approvals (id, user_id, task_id, space_id, action_type, risk_reason, payload_json, status, created_at)
            VALUES ('apr_chain_1', 'usr_admin', 'tsk_chain_root', ?, 'run_cloud_sandbox', '第一步统计', ?, 'pending', ?)
            """,
            (
                space_a["id"],
                json.dumps(
                    {
                        "code": "print('STEP_1_DONE')",
                        "language": "python",
                        "timeout_sec": 10,
                        "reason": "第一步统计",
                        "space_id": space_a["id"],
                        "source_msg_id": "msg_chain_1",
                        "task_chain_id": "tsk_chain_root",
                        "resume_depth": 0,
                    },
                    ensure_ascii=False,
                ),
                now,
            ),
        )

    resume_round = {"n": 0, "auto_outputs": []}

    def llm_resume_multi_sandbox(request: httpx.Request) -> httpx.Response:
        resume_round["n"] += 1
        body = json.loads(request.content.decode("utf-8"))
        tool_msgs = [m for m in body["messages"] if m.get("role") == "tool"]
        assert tool_msgs
        last_tool = json.loads(tool_msgs[-1]["content"])

        if resume_round["n"] == 1:
            assert last_tool["ok"] is True
            assert "STEP_1_DONE" in last_tool["stdout"]
            return httpx.Response(
                200,
                headers={"content-type": "text/event-stream"},
                content=_sse_tool_call(
                    "tc_sbx_2",
                    "run_cloud_sandbox",
                    {"code": "print('STEP_2_AUTO_OK')", "reason": "第二步计算"},
                ),
            )
        if resume_round["n"] == 2:
            assert last_tool.get("auto_authorized") is True
            assert last_tool.get("authorized_scope") == "space"
            assert last_tool.get("space_id") == space_a["id"]
            assert "STEP_2_AUTO_OK" in last_tool.get("stdout", "")
            resume_round["auto_outputs"].append(last_tool["stdout"].strip())
            return httpx.Response(
                200,
                headers={"content-type": "text/event-stream"},
                content=_sse_tool_call(
                    "tc_sbx_3",
                    "run_cloud_sandbox",
                    {"code": "print('STEP_3_AUTO_OK')", "reason": "第三步校验"},
                ),
            )
        assert last_tool.get("auto_authorized") is True
        assert "STEP_3_AUTO_OK" in last_tool.get("stdout", "")
        resume_round["auto_outputs"].append(last_tool["stdout"].strip())
        return httpx.Response(
            200,
            headers={"content-type": "text/event-stream"},
            content=_sse_text("三步沙箱均已自动完成：STEP_1_DONE / STEP_2_AUTO_OK / STEP_3_AUTO_OK"),
        )

    monkeypatch.setattr(agent_runner, "_RESUME_TRANSPORT_OVERRIDE", httpx.MockTransport(llm_resume_multi_sandbox))

    # 1) Resolve with default grant_scope ('space')
    res = client.post(
        "/api/approvals/apr_chain_1/resolve",
        headers=headers,
        json={"decision": "approve"},
    )
    assert res.status_code == 200, res.text
    rbody = res.json()
    assert rbody["grant_scope"] == "space"
    assert rbody["grant_space_id"] == space_a["id"]
    assert rbody["grant"]["action_type"] == "run_cloud_sandbox"
    assert rbody["grant"]["granted_at"]
    assert rbody["grant"]["expires_at"]
    assert rbody["approval"]["supports_space_grant"] is True
    assert rbody["approval"]["supports_task_grant"] is True
    resumed_id = rbody["resumed_task_id"]
    assert resumed_id

    stream_resp = client.get(f"/api/tasks/{resumed_id}/stream", headers=headers)
    assert stream_resp.status_code == 200
    assert "STEP_3_AUTO_OK" in stream_resp.text
    assert resume_round["auto_outputs"] == ["STEP_2_AUTO_OK", "STEP_3_AUTO_OK"]

    # Activity API: 0 pending approvals, resumed task merged under tsk_chain_root
    act = client.get("/api/activity", headers=headers).json()
    assert act["counts"]["pending_approvals"] == 0
    assert act["counts"]["waiting_approval_tasks"] == 0
    assert len(act["approvals"]) == 1
    assert len(act["tasks"]) == 1
    root_entry = act["tasks"][0]
    assert root_entry["id"] == "tsk_chain_root"
    assert not root_entry["title"].startswith("续跑：")
    assert root_entry["status"] == "succeeded"
    assert len(root_entry["resumed_tasks"]) == 1

    # 2) Brand-new task in SAME space A (simulating user sending "继续") MUST auto-authorize!
    with get_conn() as conn:
        conn.execute(
            "INSERT INTO tasks (id, user_id, space_id, title, kind, status, steps_json, created_at) "
            "VALUES ('tsk_space_a_continue', 'usr_admin', ?, '继续', 'chat_agent', 'running', '[]', ?)",
            (space_a["id"], config.now_cst_iso()),
        )
    same_space_ctx = ToolExecContext(task_id="tsk_space_a_continue", current_space_id=space_a["id"])
    same_space_res = await execute_tool(
        "run_cloud_sandbox",
        {"code": "print('CONTINUE_SAME_SPACE_OK')", "reason": "继续分析"},
        same_space_ctx,
    )
    assert same_space_res.get("ok") is True
    assert same_space_res.get("auto_authorized") is True
    assert same_space_res.get("authorized_scope") == "space"
    assert same_space_res.get("intercepted_by_sentinel") is not True
    assert "CONTINUE_SAME_SPACE_OK" in same_space_res.get("stdout", "")

    # 3) Brand-new task in DIFFERENT space B MUST still require approval!
    with get_conn() as conn:
        conn.execute(
            "INSERT INTO tasks (id, user_id, space_id, title, kind, status, steps_json, created_at) "
            "VALUES ('tsk_space_b_new', 'usr_admin', ?, '空间B任务', 'chat_agent', 'running', '[]', ?)",
            (space_b["id"], config.now_cst_iso()),
        )
    diff_space_ctx = ToolExecContext(task_id="tsk_space_b_new", current_space_id=space_b["id"])
    diff_space_res = await execute_tool(
        "run_cloud_sandbox",
        {"code": "print('SPACE_B_BLOCKED')", "reason": "空间B脚本"},
        diff_space_ctx,
    )
    assert diff_space_res.get("intercepted_by_sentinel") is True
    assert diff_space_res.get("auto_authorized") is not True

    # 4) Brand-new task in main chat (no space) MUST also still require approval!
    with get_conn() as conn:
        conn.execute(
            "INSERT INTO tasks (id, user_id, space_id, title, kind, status, steps_json, created_at) "
            "VALUES ('tsk_main_new', 'usr_admin', NULL, '主对话任务', 'chat_agent', 'running', '[]', ?)",
            (config.now_cst_iso(),),
        )
    main_ctx = ToolExecContext(task_id="tsk_main_new", current_space_id=None)
    main_res = await execute_tool(
        "run_cloud_sandbox",
        {"code": "print('MAIN_BLOCKED')", "reason": "主对话脚本"},
        main_ctx,
    )
    assert main_res.get("intercepted_by_sentinel") is True
    assert main_res.get("auto_authorized") is not True

    # 5) Settings grant list returns space A grant; revoking it forces re-approval in space A!
    grants_resp = client.get("/api/approvals/grants", headers=headers)
    assert grants_resp.status_code == 200, grants_resp.text
    grants_data = grants_resp.json()
    assert grants_data["ttl_days"] == 7
    assert len(grants_data["grants"]) == 1
    g = grants_data["grants"][0]
    assert g["space_id"] == space_a["id"]
    assert g["space_name"] == "空间A-论文解析"
    assert g["scope_type"] == "space"
    assert g["action_type"] == "run_cloud_sandbox"
    assert g["user_id"] == "usr_admin"
    assert g["granted_at"]
    assert g["expires_at"]

    del_resp = client.delete(f"/api/approvals/grants/{g['id']}", headers=headers)
    assert del_resp.status_code == 200, del_resp.text
    assert del_resp.json() == {"ok": True, "revoked_id": g["id"]}

    grants_after = client.get("/api/approvals/grants", headers=headers).json()["grants"]
    assert grants_after == []

    # After revocation, space A MUST require approval again!
    with get_conn() as conn:
        conn.execute(
            "INSERT INTO tasks (id, user_id, space_id, title, kind, status, steps_json, created_at) "
            "VALUES ('tsk_space_a_after_revoke', 'usr_admin', ?, '撤销后再执行', 'chat_agent', 'running', '[]', ?)",
            (space_a["id"], config.now_cst_iso()),
        )
    after_revoke_ctx = ToolExecContext(task_id="tsk_space_a_after_revoke", current_space_id=space_a["id"])
    after_revoke_res = await execute_tool(
        "run_cloud_sandbox",
        {"code": "print('SHOULD_ASK_AGAIN')", "reason": "撤销后再次调用"},
        after_revoke_ctx,
    )
    assert after_revoke_res.get("intercepted_by_sentinel") is True
    assert after_revoke_res.get("auto_authorized") is not True


async def test_main_chat_sandbox_grant_auto_authorizes_new_tasks_and_revokes_cleanly(isolated_env):
    """Main conversation (space_id=None) grants auto-authorize new main-chat tasks for the same user,
    do NOT leak into named spaces, and require approval again after revocation."""
    client, _ = isolated_env
    headers = _login_headers(client)
    space_c = _create_space(client, headers, "空间C-独立空间")

    now = config.now_cst_iso()
    with get_conn() as conn:
        conn.execute(
            "INSERT INTO tasks (id, user_id, space_id, title, kind, status, steps_json, created_at) "
            "VALUES ('tsk_main_1', 'usr_admin', NULL, '主对话首次跑沙箱', 'chat_agent', 'running', '[]', ?)",
            (now,),
        )

    ctx1 = ToolExecContext(task_id="tsk_main_1", current_space_id=None)
    r1 = await execute_tool(
        "run_cloud_sandbox",
        {"code": "print('MAIN_FIRST')", "reason": "主对话首次"},
        ctx1,
    )
    assert r1.get("intercepted_by_sentinel") is True

    resolve_resp = client.post(
        f"/api/approvals/{r1['approval_id']}/resolve",
        headers=headers,
        json={"decision": "approve", "grant_scope": "space", "auto_resume": False},
    )
    assert resolve_resp.status_code == 200, resolve_resp.text
    assert resolve_resp.json()["grant_scope"] == "space"
    assert resolve_resp.json()["grant_space_id"] is None

    # New task in main chat ("继续") auto-authorizes!
    with get_conn() as conn:
        conn.execute(
            "INSERT INTO tasks (id, user_id, space_id, title, kind, status, steps_json, created_at) "
            "VALUES ('tsk_main_2', 'usr_admin', NULL, '继续', 'chat_agent', 'running', '[]', ?)",
            (config.now_cst_iso(),),
        )
    ctx2 = ToolExecContext(task_id="tsk_main_2", current_space_id=None)
    r2 = await execute_tool(
        "run_cloud_sandbox",
        {"code": "print('MAIN_CONTINUE_OK')", "reason": "主对话继续"},
        ctx2,
    )
    assert r2.get("ok") is True
    assert r2.get("auto_authorized") is True
    assert r2.get("authorized_scope") == "main"
    assert "MAIN_CONTINUE_OK" in r2.get("stdout", "")

    # Named space C MUST still require approval!
    with get_conn() as conn:
        conn.execute(
            "INSERT INTO tasks (id, user_id, space_id, title, kind, status, steps_json, created_at) "
            "VALUES ('tsk_space_c', 'usr_admin', ?, '空间C执行', 'chat_agent', 'running', '[]', ?)",
            (space_c["id"], config.now_cst_iso()),
        )
    ctx_c = ToolExecContext(task_id="tsk_space_c", current_space_id=space_c["id"])
    r_c = await execute_tool(
        "run_cloud_sandbox",
        {"code": "print('SPACE_C_MUST_ASK')", "reason": "空间C脚本"},
        ctx_c,
    )
    assert r_c.get("intercepted_by_sentinel") is True

    # Check grant entry in Settings API and revoke it
    grants = client.get("/api/approvals/grants", headers=headers).json()["grants"]
    assert len(grants) == 1
    assert grants[0]["scope_type"] == "main"
    assert grants[0]["space_id"] is None
    assert grants[0]["space_name"] == "主对话"

    del_resp = client.delete(f"/api/approvals/grants/{grants[0]['id']}", headers=headers)
    assert del_resp.status_code == 200

    with get_conn() as conn:
        conn.execute(
            "INSERT INTO tasks (id, user_id, space_id, title, kind, status, steps_json, created_at) "
            "VALUES ('tsk_main_3', 'usr_admin', NULL, '撤销后继续', 'chat_agent', 'running', '[]', ?)",
            (config.now_cst_iso(),),
        )
    ctx3 = ToolExecContext(task_id="tsk_main_3", current_space_id=None)
    r3 = await execute_tool(
        "run_cloud_sandbox",
        {"code": "print('MAIN_AFTER_REVOKE')", "reason": "撤销后再次调用"},
        ctx3,
    )
    assert r3.get("intercepted_by_sentinel") is True


async def test_expired_space_grant_requires_reapproval_and_renews_on_reapprove(isolated_env):
    """Expired grants (>7 days) do NOT auto-authorize, are hidden from active grants list,
    and approving again renews the grant for another 7 days."""
    client, _ = isolated_env
    headers = _login_headers(client)
    space_exp = _create_space(client, headers, "过期测试空间")

    now = config.now_cst_iso()
    with get_conn() as conn:
        conn.execute(
            "INSERT INTO tasks (id, user_id, space_id, title, kind, status, steps_json, created_at) "
            "VALUES ('tsk_exp_1', 'usr_admin', ?, '过期前执行', 'chat_agent', 'running', '[]', ?)",
            (space_exp["id"], now),
        )

    ctx1 = ToolExecContext(task_id="tsk_exp_1", current_space_id=space_exp["id"])
    r1 = await execute_tool("run_cloud_sandbox", {"code": "print('BEFORE_EXP')", "reason": "首次"}, ctx1)
    assert r1.get("intercepted_by_sentinel") is True
    res1 = client.post(
        f"/api/approvals/{r1['approval_id']}/resolve",
        headers=headers,
        json={"decision": "approve", "grant_scope": "space", "auto_resume": False},
    )
    assert res1.status_code == 200
    grant_id = res1.json()["grant"]["id"]

    # Force expires_at into the past
    past_iso = (datetime.now(config.CST) - timedelta(hours=1)).isoformat(timespec="seconds")
    with get_conn() as conn:
        conn.execute("UPDATE space_action_grants SET expires_at = ? WHERE id = ?", (past_iso, grant_id))

    # Active grants list should NOT show expired grant
    assert client.get("/api/approvals/grants", headers=headers).json()["grants"] == []

    # Sandbox call in same space MUST be intercepted again
    with get_conn() as conn:
        conn.execute(
            "INSERT INTO tasks (id, user_id, space_id, title, kind, status, steps_json, created_at) "
            "VALUES ('tsk_exp_2', 'usr_admin', ?, '过期后执行', 'chat_agent', 'running', '[]', ?)",
            (space_exp["id"], config.now_cst_iso()),
        )
    ctx2 = ToolExecContext(task_id="tsk_exp_2", current_space_id=space_exp["id"])
    r2 = await execute_tool("run_cloud_sandbox", {"code": "print('AFTER_EXP')", "reason": "过期后"}, ctx2)
    assert r2.get("intercepted_by_sentinel") is True

    # Re-approving renews the grant!
    res2 = client.post(
        f"/api/approvals/{r2['approval_id']}/resolve",
        headers=headers,
        json={"decision": "approve", "grant_scope": "space", "auto_resume": False},
    )
    assert res2.status_code == 200
    active_grants = client.get("/api/approvals/grants", headers=headers).json()["grants"]
    assert len(active_grants) == 1
    assert active_grants[0]["space_id"] == space_exp["id"]

    with get_conn() as conn:
        conn.execute(
            "INSERT INTO tasks (id, user_id, space_id, title, kind, status, steps_json, created_at) "
            "VALUES ('tsk_exp_3', 'usr_admin', ?, '续期后执行', 'chat_agent', 'running', '[]', ?)",
            (space_exp["id"], config.now_cst_iso()),
        )
    ctx3 = ToolExecContext(task_id="tsk_exp_3", current_space_id=space_exp["id"])
    r3 = await execute_tool("run_cloud_sandbox", {"code": "print('RENEWED_OK')", "reason": "续期后"}, ctx3)
    assert r3.get("auto_authorized") is True
    assert "RENEWED_OK" in r3.get("stdout", "")


async def test_grant_scope_once_does_not_auto_authorize_subsequent_sandbox(isolated_env):
    """Selecting grant_scope='once' (仅本次) approves only that call; subsequent
    run_cloud_sandbox in the same task chain OR same space still requires approval."""
    client, _ = isolated_env
    headers = _login_headers(client)
    sp = _create_space(client, headers, "仅本次空间")

    now = config.now_cst_iso()
    with get_conn() as conn:
        conn.execute(
            "INSERT INTO tasks (id, user_id, space_id, title, kind, status, steps_json, created_at) "
            "VALUES ('tsk_once_1', 'usr_admin', ?, '仅本次测试', 'chat_agent', 'waiting_approval', '[]', ?)",
            (sp["id"], now),
        )
        conn.execute(
            """
            INSERT INTO approvals (id, user_id, task_id, space_id, action_type, risk_reason, payload_json, status, created_at)
            VALUES ('apr_once_1', 'usr_admin', 'tsk_once_1', ?, 'run_cloud_sandbox', '单次执行', ?, 'pending', ?)
            """,
            (
                sp["id"],
                json.dumps(
                    {
                        "code": "print('ONCE_ONLY')",
                        "language": "python",
                        "timeout_sec": 10,
                        "reason": "单次执行",
                        "space_id": sp["id"],
                        "task_chain_id": "tsk_once_1",
                    },
                    ensure_ascii=False,
                ),
                now,
            ),
        )

    res = client.post(
        "/api/approvals/apr_once_1/resolve",
        headers=headers,
        json={"decision": "approve", "grant_scope": "once", "auto_resume": False},
    )
    assert res.status_code == 200, res.text
    assert res.json()["grant_scope"] == "once"
    assert res.json()["grant"] is None
    assert client.get("/api/approvals/grants", headers=headers).json()["grants"] == []

    # Subsequent sandbox call in the SAME task chain and space must still be intercepted!
    ctx = ToolExecContext(task_id="tsk_once_1", current_space_id=sp["id"], task_chain_id="tsk_once_1")
    next_res = await execute_tool(
        "run_cloud_sandbox",
        {"code": "print('SECOND_CALL')", "reason": "第二次沙箱调用"},
        ctx,
    )
    assert next_res.get("intercepted_by_sentinel") is True
    assert next_res.get("auto_authorized") is not True


async def test_other_l2_tools_never_auto_authorize_even_in_granted_space(isolated_env):
    """Security boundary: credentials, PC commands, delete_artifact, etc. MUST ALWAYS
    require per-call approval even inside a space with sandbox auto-approval enabled
    and even if grant_scope='space' or 'task' is submitted."""
    client, _ = isolated_env
    headers = _login_headers(client)
    sp = _create_space(client, headers, "安全边界空间")

    now = config.now_cst_iso()
    cred = vault.create_vault_credential(
        label="测试凭据",
        domain="example.com",
        username="alice",
        secret="top-secret-password",
        space_id=sp["id"],
    )
    art1 = create_markdown_artifact(title="待删文档一", content_md="a", space_id=sp["id"])
    art2 = create_markdown_artifact(title="待删文档二", content_md="b", space_id=sp["id"])

    with get_conn() as conn:
        conn.execute(
            "INSERT INTO tasks (id, user_id, space_id, title, kind, status, steps_json, created_at) "
            "VALUES ('tsk_sec_1', 'usr_admin', ?, '安全边界测试', 'chat_agent', 'running', '[]', ?)",
            (sp["id"], now),
        )

    ctx = ToolExecContext(task_id="tsk_sec_1", current_space_id=sp["id"], task_chain_id="tsk_sec_1")

    # 1) Approve run_cloud_sandbox for sp (grants space-level sandbox ONLY)
    sbx1 = await execute_tool(
        "run_cloud_sandbox",
        {"code": "print('SBX_1')", "reason": "首次沙箱"},
        ctx,
    )
    assert sbx1["intercepted_by_sentinel"] is True
    r_sbx = client.post(
        f"/api/approvals/{sbx1['approval_id']}/resolve",
        headers=headers,
        json={"decision": "approve", "grant_scope": "space", "auto_resume": False},
    )
    assert r_sbx.status_code == 200
    assert r_sbx.json()["grant_scope"] == "space"

    # 2) request_credential_use MUST still require approval, AND approving it with grant_scope='space'
    #    must be downgraded to 'once' so a second credential call ALSO requires approval!
    cred1 = await execute_tool(
        "request_credential_use",
        {"credential_id": cred["id"], "purpose": "首次登录"},
        ctx,
    )
    assert cred1["intercepted_by_sentinel"] is True
    r_cred1 = client.post(
        f"/api/approvals/{cred1['approval_id']}/resolve",
        headers=headers,
        json={"decision": "approve", "grant_scope": "space", "auto_resume": False},
    )
    assert r_cred1.status_code == 200
    assert r_cred1.json()["grant_scope"] == "once"
    assert r_cred1.json()["approval"]["supports_space_grant"] is False
    assert r_cred1.json()["approval"]["supports_task_grant"] is False

    cred2 = await execute_tool(
        "request_credential_use",
        {"credential_id": cred["id"], "purpose": "二次登录"},
        ctx,
    )
    assert cred2["intercepted_by_sentinel"] is True
    assert cred2["approval_id"] != cred1["approval_id"]

    # 3) pc_run_command MUST require approval every time (even with grant_scope='space')
    pc1 = await execute_tool(
        "pc_run_command",
        {"command": "echo first", "reason": "第一次命令"},
        ctx,
    )
    assert pc1["intercepted_by_sentinel"] is True
    r_pc1 = client.post(
        f"/api/approvals/{pc1['approval_id']}/resolve",
        headers=headers,
        json={"decision": "approve", "grant_scope": "space", "auto_resume": False},
    )
    assert r_pc1.status_code == 200
    assert r_pc1.json()["grant_scope"] == "once"

    pc2 = await execute_tool(
        "pc_run_command",
        {"command": "echo second", "reason": "第二次命令"},
        ctx,
    )
    assert pc2["intercepted_by_sentinel"] is True

    # 4) delete_artifact MUST require approval every time (even with grant_scope='space')
    del1 = await execute_tool(
        "delete_artifact",
        {"artifact_id": art1["id"], "reason": "删文档1"},
        ctx,
    )
    assert del1["intercepted_by_sentinel"] is True
    r_del1 = client.post(
        f"/api/approvals/{del1['approval_id']}/resolve",
        headers=headers,
        json={"decision": "approve", "grant_scope": "space", "auto_resume": False},
    )
    assert r_del1.status_code == 200
    assert r_del1.json()["grant_scope"] == "once"

    del2 = await execute_tool(
        "delete_artifact",
        {"artifact_id": art2["id"], "reason": "删文档2"},
        ctx,
    )
    assert del2["intercepted_by_sentinel"] is True

    # Confirm space_action_grants ONLY recorded run_cloud_sandbox
    with get_conn() as conn:
        grant_types = [
            r["action_type"]
            for r in conn.execute(
                "SELECT action_type FROM space_action_grants WHERE space_id = ?",
                (sp["id"],),
            ).fetchall()
        ]
    assert grant_types == ["run_cloud_sandbox"]


async def test_multi_tenant_isolation_and_space_delete_cleanup_for_grants(isolated_env):
    """Grants are strictly isolated per user_id, and deleting a space removes its grants."""
    client, _ = isolated_env
    admin_headers = _login_headers(client)

    # Create a second user via invite code
    inv = client.post("/api/auth/invites", headers=admin_headers, json={"label": "peer"}).json()
    reg = client.post(
        "/api/auth/register",
        json={"username": "bob_grant", "password": "bob-password-123", "display_name": "Bob", "invite_code": inv["code"]},
    )
    assert reg.status_code == 200, reg.text
    bob_token = reg.json()["access_token"]
    bob_uid = reg.json()["user"]["id"]
    bob_headers = {"Authorization": f"Bearer {bob_token}"}

    # Admin gets main-chat grant
    with get_conn() as conn:
        conn.execute(
            "INSERT INTO tasks (id, user_id, space_id, title, kind, status, steps_json, created_at) "
            "VALUES ('tsk_adm_main', 'usr_admin', NULL, '管理员主对话', 'chat_agent', 'running', '[]', ?)",
            (config.now_cst_iso(),),
        )
    r_adm = await execute_tool(
        "run_cloud_sandbox",
        {"code": "print('ADM')", "reason": "admin"},
        ToolExecContext(task_id="tsk_adm_main", current_space_id=None),
    )
    res_adm = client.post(
        f"/api/approvals/{r_adm['approval_id']}/resolve",
        headers=admin_headers,
        json={"decision": "approve", "grant_scope": "space", "auto_resume": False},
    )
    assert res_adm.status_code == 200
    adm_grant_id = res_adm.json()["grant"]["id"]

    # Bob cannot see or revoke admin's grant, and Bob's main-chat sandbox still requires approval
    assert client.get("/api/approvals/grants", headers=bob_headers).json()["grants"] == []
    assert client.delete(f"/api/approvals/grants/{adm_grant_id}", headers=bob_headers).status_code == 404

    with get_conn() as conn:
        conn.execute(
            "INSERT INTO tasks (id, user_id, space_id, title, kind, status, steps_json, created_at) "
            "VALUES ('tsk_bob_main', ?, NULL, 'Bob主对话', 'chat_agent', 'running', '[]', ?)",
            (bob_uid, config.now_cst_iso()),
        )
    with config.user_scope(bob_uid):
        r_bob = await execute_tool(
            "run_cloud_sandbox",
            {"code": "print('BOB')", "reason": "bob"},
            ToolExecContext(task_id="tsk_bob_main", current_space_id=None),
        )
    assert r_bob.get("intercepted_by_sentinel") is True

    # Deleting a space cleans up its space_action_grants row
    sp_del = _create_space(client, admin_headers, "待删空间")
    with get_conn() as conn:
        conn.execute(
            "INSERT INTO tasks (id, user_id, space_id, title, kind, status, steps_json, created_at) "
            "VALUES ('tsk_sp_del', 'usr_admin', ?, '待删空间任务', 'chat_agent', 'running', '[]', ?)",
            (sp_del["id"], config.now_cst_iso()),
        )
    r_sp = await execute_tool(
        "run_cloud_sandbox",
        {"code": "print('SP_DEL')", "reason": "temp"},
        ToolExecContext(task_id="tsk_sp_del", current_space_id=sp_del["id"]),
    )
    client.post(
        f"/api/approvals/{r_sp['approval_id']}/resolve",
        headers=admin_headers,
        json={"decision": "approve", "grant_scope": "space", "auto_resume": False},
    )
    assert len(client.get("/api/approvals/grants", headers=admin_headers).json()["grants"]) == 2
    assert client.delete(f"/api/spaces/{sp_del['id']}", headers=admin_headers).status_code == 200
    remaining = client.get("/api/approvals/grants", headers=admin_headers).json()["grants"]
    assert len(remaining) == 1
    assert remaining[0]["scope_type"] == "main"


def test_orphan_waiting_approval_reconciliation_and_legacy_resume_merging(isolated_env):
    """Orphaned waiting_approval tasks (with 0 pending approvals) are automatically reconciled,
    and legacy '续跑：...' rows merge cleanly under their root task without spam."""
    client, _ = isolated_env
    headers = _login_headers(client)

    with get_conn() as conn:
        # 1) Legacy root + two "续跑：" rows, plus an orphaned waiting_approval status with 0 pending approvals
        conn.execute(
            "INSERT INTO tasks (id, user_id, space_id, title, kind, status, steps_json, token_total, created_at, finished_at) "
            "VALUES ('tsk_leg_root', 'usr_admin', NULL, '帮我核对财报附件数据', 'chat_agent', 'succeeded', '[]', 100, '2026-12-28T20:00:00+08:00', '2026-12-28T20:01:00+08:00')"
        )
        conn.execute(
            "INSERT INTO tasks (id, user_id, space_id, title, kind, status, steps_json, token_total, created_at, finished_at) "
            "VALUES ('tsk_leg_r1', 'usr_admin', NULL, '续跑：帮我核对财报附件数据', 'chat_agent', 'succeeded', '[]', 150, '2026-12-28T20:02:00+08:00', '2026-12-28T20:03:00+08:00')"
        )
        conn.execute(
            "INSERT INTO tasks (id, user_id, space_id, title, kind, status, steps_json, token_total, created_at) "
            "VALUES ('tsk_orphan', 'usr_admin', NULL, '遗留孤立任务', 'chat_agent', 'waiting_approval', '[]', 50, '2026-12-28T20:05:00+08:00')"
        )
        # 2) Same-second root & child where child ID sorts lexicographically before root ID
        conn.execute(
            "INSERT INTO tasks (id, user_id, space_id, title, kind, status, steps_json, token_total, created_at, finished_at) "
            "VALUES ('tsk_zzz_root', 'usr_admin', NULL, '同秒续跑合并测试', 'chat_agent', 'succeeded', '[]', 10, '2026-12-28T20:06:00+08:00', '2026-12-28T20:06:00+08:00')"
        )
        conn.execute(
            "INSERT INTO tasks (id, user_id, space_id, parent_task_id, root_task_id, title, kind, status, steps_json, token_total, created_at, finished_at) "
            "VALUES ('tsk_000_child', 'usr_admin', NULL, 'tsk_zzz_root', 'tsk_zzz_root', '同秒续跑合并测试', 'chat_agent', 'succeeded', '[]', 20, '2026-12-28T20:06:00+08:00', '2026-12-28T20:06:00+08:00')"
        )

    badge = client.get("/api/activity/badge", headers=headers).json()
    assert badge["pending_approvals"] == 0
    assert badge["waiting_approval_tasks"] == 0

    act = client.get("/api/activity", headers=headers).json()
    assert act["counts"]["pending_approvals"] == 0
    assert act["counts"]["waiting_approval_tasks"] == 0
    titles = [t["title"] for t in act["tasks"]]
    assert not any(title.startswith("续跑：") for title in titles)
    assert len(act["tasks"]) == 3  # tsk_leg_root (merged) + tsk_orphan + tsk_zzz_root (merged with tsk_000_child)

    merged_same_sec = next(t for t in act["tasks"] if t["id"] == "tsk_zzz_root")
    assert merged_same_sec["token_total"] == 30
    assert [r["id"] for r in merged_same_sec["resumed_tasks"]] == ["tsk_000_child"]

    merged_root = next(t for t in act["tasks"] if t["id"] == "tsk_leg_root")
    assert merged_root["token_total"] == 250
    assert len(merged_root["resumed_tasks"]) == 1
    assert merged_root["resumed_tasks"][0]["id"] == "tsk_leg_r1"

    orphan = next(t for t in act["tasks"] if t["id"] == "tsk_orphan")
    assert orphan["status"] == "succeeded"


def test_tool_descriptions_and_system_prompt_mention_web_or_phone(isolated_env):
    """Tool specs and system prompt must NOT say phone-only approval; must mention web or phone."""
    for spec in TOOL_SPECS:
        assert "在手机上批准" not in spec.description, spec.name
        assert "手机端" not in spec.description, spec.name

    sbx_spec = next(s for s in TOOL_SPECS if s.name == "run_cloud_sandbox")
    del_spec = next(s for s in TOOL_SPECS if s.name == "delete_artifact")
    assert "等用户批准（网页或手机均可）" in sbx_spec.description
    assert "等用户批准（网页或手机均可）" in del_spec.description

    msgs = build_agent_messages(None, user_id="usr_admin")
    sys_prompt = msgs[0]["content"]
    assert "在手机上批准" not in sys_prompt
    assert "等用户批准（网页或手机均可）" in sys_prompt
