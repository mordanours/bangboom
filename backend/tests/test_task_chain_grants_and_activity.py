from __future__ import annotations

import json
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


async def test_task_level_sandbox_grant_auto_authorizes_within_chain_and_merges_resumed_task(
    isolated_env, monkeypatch
):
    """Approving run_cloud_sandbox once (default grant_scope='task') auto-authorizes
    subsequent run_cloud_sandbox calls in the same task chain (including resumed tasks),
    while a brand-new task must still require approval, and resumed tasks merge under root."""
    client, _ = isolated_env
    headers = _login_headers(client)
    _enable_mock_provider(client, headers)

    now = config.now_cst_iso()
    with get_conn() as conn:
        conn.execute(
            "INSERT INTO messages (id, user_id, space_id, task_id, role, content, attachments_json, created_at) "
            "VALUES ('msg_chain_1', 'usr_admin', NULL, 'tsk_chain_root', 'user', '分析数据并分两步跑沙箱', '[]', ?)",
            (now,),
        )
        conn.execute(
            "INSERT INTO tasks (id, user_id, space_id, title, kind, status, steps_json, created_at) "
            "VALUES ('tsk_chain_root', 'usr_admin', NULL, '分析数据并分两步跑沙箱', 'chat_agent', 'waiting_approval', '[]', ?)",
            (now,),
        )
        conn.execute(
            """
            INSERT INTO approvals (id, user_id, task_id, space_id, action_type, risk_reason, payload_json, status, created_at)
            VALUES ('apr_chain_1', 'usr_admin', 'tsk_chain_root', NULL, 'run_cloud_sandbox', '第一步统计', ?, 'pending', ?)
            """,
            (
                json.dumps(
                    {
                        "code": "print('STEP_1_DONE')",
                        "language": "python",
                        "timeout_sec": 10,
                        "reason": "第一步统计",
                        "source_msg_id": "msg_chain_1",
                        "task_chain_id": "tsk_chain_root",
                        "resume_depth": 0,
                    },
                    ensure_ascii=False,
                ),
                now,
            ),
        )

    # In the resumed run, LLM calls run_cloud_sandbox TWO more times.
    # Because user approved apr_chain_1 with default grant_scope='task', BOTH must execute
    # immediately with auto_authorized=True and ZERO extra approval rows!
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
            assert last_tool.get("task_chain_id") == "tsk_chain_root"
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

    # Resolve with default grant_scope ('task')
    res = client.post(
        "/api/approvals/apr_chain_1/resolve",
        headers=headers,
        json={"decision": "approve"},
    )
    assert res.status_code == 200, res.text
    rbody = res.json()
    assert rbody["grant_scope"] == "task"
    assert rbody["task_chain_id"] == "tsk_chain_root"
    assert rbody["approval"]["supports_task_grant"] is True
    resumed_id = rbody["resumed_task_id"]
    assert resumed_id

    stream_resp = client.get(f"/api/tasks/{resumed_id}/stream", headers=headers)
    assert stream_resp.status_code == 200
    assert "STEP_3_AUTO_OK" in stream_resp.text
    assert resume_round["auto_outputs"] == ["STEP_2_AUTO_OK", "STEP_3_AUTO_OK"]

    # Activity API: 0 pending approvals, resumed task merged under tsk_chain_root (no standalone "续跑：..." row!)
    act = client.get("/api/activity", headers=headers).json()
    assert act["counts"]["pending_approvals"] == 0
    assert act["counts"]["waiting_approval_tasks"] == 0
    assert len(act["approvals"]) == 1  # NO second or third approval created!
    assert len(act["tasks"]) == 1
    root_entry = act["tasks"][0]
    assert root_entry["id"] == "tsk_chain_root"
    assert root_entry["title"] == "分析数据并分两步跑沙箱"
    assert not root_entry["title"].startswith("续跑：")
    assert root_entry["status"] == "succeeded"
    assert len(root_entry["resumed_tasks"]) == 1
    assert root_entry["resumed_tasks"][0]["id"] == resumed_id
    assert root_entry["resumed_tasks"][0]["status"] == "succeeded"

    # A brand-new task (different task chain) MUST still require approval for run_cloud_sandbox!
    with get_conn() as conn:
        conn.execute(
            "INSERT INTO tasks (id, user_id, space_id, title, kind, status, steps_json, created_at) "
            "VALUES ('tsk_new_brand', 'usr_admin', NULL, '全新独立任务', 'chat_agent', 'running', '[]', ?)",
            (config.now_cst_iso(),),
        )
    new_ctx = ToolExecContext(task_id="tsk_new_brand", current_space_id=None)
    new_res = await execute_tool(
        "run_cloud_sandbox",
        {"code": "print('NEW_TASK')", "reason": "全新任务沙箱"},
        new_ctx,
    )
    assert new_res.get("intercepted_by_sentinel") is True
    assert new_res.get("auto_authorized") is not True

    badge = client.get("/api/activity/badge", headers=headers).json()
    assert badge["pending_approvals"] == 1
    assert badge["waiting_approval_tasks"] == 1


async def test_grant_scope_once_does_not_auto_authorize_subsequent_sandbox(isolated_env):
    """Selecting grant_scope='once' (仅本次) approves only that call; subsequent
    run_cloud_sandbox in the same task chain still requires approval."""
    client, _ = isolated_env
    headers = _login_headers(client)

    now = config.now_cst_iso()
    with get_conn() as conn:
        conn.execute(
            "INSERT INTO tasks (id, user_id, space_id, title, kind, status, steps_json, created_at) "
            "VALUES ('tsk_once_1', 'usr_admin', NULL, '仅本次测试', 'chat_agent', 'waiting_approval', '[]', ?)",
            (now,),
        )
        conn.execute(
            """
            INSERT INTO approvals (id, user_id, task_id, space_id, action_type, risk_reason, payload_json, status, created_at)
            VALUES ('apr_once_1', 'usr_admin', 'tsk_once_1', NULL, 'run_cloud_sandbox', '单次执行', ?, 'pending', ?)
            """,
            (
                json.dumps(
                    {
                        "code": "print('ONCE_ONLY')",
                        "language": "python",
                        "timeout_sec": 10,
                        "reason": "单次执行",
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

    # Subsequent sandbox call in the SAME task chain must still be intercepted!
    ctx = ToolExecContext(task_id="tsk_once_1", task_chain_id="tsk_once_1")
    next_res = await execute_tool(
        "run_cloud_sandbox",
        {"code": "print('SECOND_CALL')", "reason": "第二次沙箱调用"},
        ctx,
    )
    assert next_res.get("intercepted_by_sentinel") is True
    assert next_res.get("auto_authorized") is not True


async def test_other_l2_tools_never_auto_authorize_even_in_same_task_chain(isolated_env):
    """Security boundary: credentials, PC commands, delete_artifact, etc. MUST ALWAYS
    require per-call approval even within the same task chain and even if grant_scope='task'."""
    client, _ = isolated_env
    headers = _login_headers(client)

    now = config.now_cst_iso()
    cred = vault.create_vault_credential(
        label="测试凭据",
        domain="example.com",
        username="alice",
        secret="top-secret-password",
    )
    art1 = create_markdown_artifact(title="待删文档一", content_md="a")
    art2 = create_markdown_artifact(title="待删文档二", content_md="b")

    with get_conn() as conn:
        conn.execute(
            "INSERT INTO tasks (id, user_id, space_id, title, kind, status, steps_json, created_at) "
            "VALUES ('tsk_sec_1', 'usr_admin', NULL, '安全边界测试', 'chat_agent', 'running', '[]', ?)",
            (now,),
        )

    ctx = ToolExecContext(task_id="tsk_sec_1", task_chain_id="tsk_sec_1")

    # 1) Approve run_cloud_sandbox for tsk_sec_1 (grants task-level sandbox ONLY)
    sbx1 = await execute_tool(
        "run_cloud_sandbox",
        {"code": "print('SBX_1')", "reason": "首次沙箱"},
        ctx,
    )
    assert sbx1["intercepted_by_sentinel"] is True
    r_sbx = client.post(
        f"/api/approvals/{sbx1['approval_id']}/resolve",
        headers=headers,
        json={"decision": "approve", "grant_scope": "task", "auto_resume": False},
    )
    assert r_sbx.status_code == 200
    assert r_sbx.json()["grant_scope"] == "task"

    # 2) request_credential_use MUST still require approval, AND approving it with grant_scope='task'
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
        json={"decision": "approve", "grant_scope": "task", "auto_resume": False},
    )
    assert r_cred1.status_code == 200
    assert r_cred1.json()["grant_scope"] == "once"
    assert r_cred1.json()["approval"]["supports_task_grant"] is False

    cred2 = await execute_tool(
        "request_credential_use",
        {"credential_id": cred["id"], "purpose": "二次登录"},
        ctx,
    )
    assert cred2["intercepted_by_sentinel"] is True
    assert cred2["approval_id"] != cred1["approval_id"]

    # 3) pc_run_command MUST require approval every time (even with grant_scope='task')
    pc1 = await execute_tool(
        "pc_run_command",
        {"command": "echo first", "reason": "第一次命令"},
        ctx,
    )
    assert pc1["intercepted_by_sentinel"] is True
    r_pc1 = client.post(
        f"/api/approvals/{pc1['approval_id']}/resolve",
        headers=headers,
        json={"decision": "approve", "grant_scope": "task", "auto_resume": False},
    )
    assert r_pc1.status_code == 200
    assert r_pc1.json()["grant_scope"] == "once"

    pc2 = await execute_tool(
        "pc_run_command",
        {"command": "echo second", "reason": "第二次命令"},
        ctx,
    )
    assert pc2["intercepted_by_sentinel"] is True

    # 4) delete_artifact MUST require approval every time (even with grant_scope='task')
    del1 = await execute_tool(
        "delete_artifact",
        {"artifact_id": art1["id"], "reason": "删文档1"},
        ctx,
    )
    assert del1["intercepted_by_sentinel"] is True
    r_del1 = client.post(
        f"/api/approvals/{del1['approval_id']}/resolve",
        headers=headers,
        json={"decision": "approve", "grant_scope": "task", "auto_resume": False},
    )
    assert r_del1.status_code == 200
    assert r_del1.json()["grant_scope"] == "once"

    del2 = await execute_tool(
        "delete_artifact",
        {"artifact_id": art2["id"], "reason": "删文档2"},
        ctx,
    )
    assert del2["intercepted_by_sentinel"] is True

    # Confirm task_chain_grants ONLY recorded run_cloud_sandbox
    with get_conn() as conn:
        grant_types = [
            r["action_type"]
            for r in conn.execute(
                "SELECT action_type FROM task_chain_grants WHERE chain_id = 'tsk_sec_1'"
            ).fetchall()
        ]
    assert grant_types == ["run_cloud_sandbox"]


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
