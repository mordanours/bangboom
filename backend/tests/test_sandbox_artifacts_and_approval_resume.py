from __future__ import annotations

import asyncio
import io
import json
import zipfile
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from app import config
from app.db.database import get_conn, init_db
from app.main import app
from app.services import agent_runner, pc_bridge, sandbox_runner, security
from app.services.artifacts_store import save_uploaded_artifact


def _make_docx_bytes(paragraphs: list[str]) -> bytes:
    """Build a minimal valid .docx archive in memory (no third-party docx dependency required)."""
    buf = io.BytesIO()
    body_xml = "".join(
        f"<w:p><w:r><w:t>{p}</w:t></w:r></w:p>"
        for p in paragraphs
    )
    doc_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
        f"<w:body>{body_xml}</w:body>"
        "</w:document>"
    )
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(
            "[Content_Types].xml",
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
            '<Default Extension="xml" ContentType="application/xml"/>'
            '<Override PartName="/word/document.xml" '
            'ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>'
            "</Types>",
        )
        zf.writestr("word/document.xml", doc_xml)
    return buf.getvalue()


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
    monkeypatch.setenv("FERNET_KEY", "test-fernet-passphrase-for-sandbox-resume")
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


async def test_sandbox_mounts_only_current_user_artifacts_and_blocks_root_scan(isolated_env):
    _client, data_dir = isolated_env

    # Create a docx artifact for usr_admin and a separate secret artifact for usr_other
    docx_bytes = _make_docx_bytes(["Q4 交付重点：沙箱文件挂载", "里程碑：审批通过自动续跑"])
    art_admin = save_uploaded_artifact(
        filename="roadmap.docx",
        data=docx_bytes,
        content_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        user_id="usr_admin",
    )
    save_uploaded_artifact(
        filename="other_tenant_secret.docx",
        data=_make_docx_bytes(["OTHER_TENANT_TOP_SECRET"]),
        content_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        user_id="usr_other",
    )

    # Also plant a malicious traversal row in DB to ensure staging rejects it safely
    with get_conn() as conn:
        conn.execute(
            """
            INSERT INTO artifacts
            (id, user_id, space_id, title, rel_path, mime_type, size_bytes, summary, source_type, created_at, updated_at)
            VALUES ('art_evil', 'usr_admin', NULL, 'evil', '../../etc/passwd', 'text/plain', 10, '', 'user_upload', ?, ?)
            """,
            (config.now_cst_iso(), config.now_cst_iso()),
        )

    # 1. Sandbox script reads ./files/manifest.json and parses the docx via stdlib zipfile + xml
    parse_code = (
        "import json, os, zipfile, xml.etree.ElementTree as ET\n"
        "manifest = json.load(open('./files/manifest.json', encoding='utf-8'))\n"
        "print('MANIFEST_IDS:', [m['artifact_id'] for m in manifest])\n"
        "entry = next(m for m in manifest if m['filename'] == 'roadmap.docx')\n"
        "with zipfile.ZipFile(entry['id_path']) as zf:\n"
        "    root = ET.fromstring(zf.read('word/document.xml'))\n"
        "texts = [el.text for el in root.iter() if el.tag.endswith('}t') and el.text]\n"
        "print('EXTRACTED:', ' | '.join(texts))\n"
    )
    res = await sandbox_runner.run_cloud_sandbox(
        parse_code,
        language="python",
        timeout_sec=10,
        task_id="tsk_mount_ok",
        user_id="usr_admin",
    )
    assert res["ok"] is True, res
    assert art_admin["id"] in res["stdout"]
    assert "art_evil" not in res["stdout"]
    assert "other_tenant_secret" not in res["stdout"]
    assert "Q4 交付重点：沙箱文件挂载 | 里程碑：审批通过自动续跑" in res["stdout"]
    assert any(m["artifact_id"] == art_admin["id"] for m in res.get("mounted_files") or [])
    assert not any(m["filename"] == "other_tenant_secret.docx" for m in res.get("mounted_files") or [])
    # Temp work_dir must be cleaned up cleanly even with chmod 0o555/0o444 staged files
    assert not (data_dir / "sandbox_tmp" / "tsk_mount_ok").exists()

    # 2. Full-disk glob scan is intercepted immediately with mounted_files guidance (no 25s hang!)
    bad_code = "import glob\nprint(glob.glob('/**/art_*', recursive=True))\n"
    res_bad = await sandbox_runner.run_cloud_sandbox(
        bad_code,
        language="python",
        timeout_sec=20,
        task_id="tsk_root_glob",
        user_id="usr_admin",
    )
    assert res_bad["ok"] is False
    assert res_bad["timed_out"] is False
    assert res_bad["exit_code"] == -2
    assert res_bad["duration_ms"] < 3000
    assert "./files/" in res_bad["error"]
    assert any(m["artifact_id"] == art_admin["id"] for m in res_bad.get("mounted_files") or [])


async def test_docx_upload_sandbox_approval_auto_resume_full_chain(isolated_env, monkeypatch):
    client, _data_dir = isolated_env
    headers = _login_headers(client)
    _enable_mock_provider(client, headers)

    # Step 1: Upload a real .docx via HTTP API
    docx_bytes = _make_docx_bytes(
        [
            "项目复盘报告",
            "核心结论一：沙箱只读挂载 ./files/ 后无需全盘扫描。",
            "核心结论二：审批通过后自动回流执行结果给 AI 续跑。",
        ]
    )
    up = client.post(
        "/api/artifacts/upload",
        headers=headers,
        files={
            "file": (
                "review_notes.docx",
                docx_bytes,
                "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            )
        },
    )
    assert up.status_code == 200, up.text
    art = up.json()
    art_id = art["id"]

    # Step 2: Initial user message + task -> AI calls read_artifact then run_cloud_sandbox
    with get_conn() as conn:
        conn.execute(
            "INSERT INTO messages (id, user_id, space_id, task_id, role, content, attachments_json, created_at) VALUES (?, 'usr_admin', NULL, 'tsk_docx_1', 'user', ?, '[]', ?)",
            ("msg_docx_u1", "请解析我上传的 review_notes.docx 并整理成一份结构化复盘文档落盘。", config.now_cst_iso()),
        )
        conn.execute(
            "INSERT INTO tasks (id, user_id, space_id, title, kind, status, steps_json, created_at) VALUES ('tsk_docx_1', 'usr_admin', NULL, '解析 docx 并整理文档', 'chat_agent', 'running', '[]', ?)",
            (config.now_cst_iso(),),
        )

    round1 = {"n": 0}
    seen_read_artifact_hint = {"ok": False}

    def llm_round1(request: httpx.Request) -> httpx.Response:
        round1["n"] += 1
        body = json.loads(request.content.decode("utf-8"))
        if round1["n"] == 1:
            return httpx.Response(
                200,
                headers={"content-type": "text/event-stream"},
                content=_sse_tool_call("tc_read", "read_artifact", {"artifact_id": art_id}),
            )
        if round1["n"] == 2:
            # Verify read_artifact gave AI the ./files/ sandbox hint for the binary docx
            tool_msgs = [m for m in body["messages"] if m.get("role") == "tool"]
            assert tool_msgs
            tool_payload = json.loads(tool_msgs[-1]["content"])
            assert tool_payload["is_text"] is False
            assert "./files/" in tool_payload.get("hint", "")
            seen_read_artifact_hint["ok"] = True

            code = (
                "import zipfile, xml.etree.ElementTree as ET\n"
                f"with zipfile.ZipFile('./files/by_id/{art_id}.docx') as zf:\n"
                "    root = ET.fromstring(zf.read('word/document.xml'))\n"
                "for el in root.iter():\n"
                "    if el.tag.endswith('}t') and el.text:\n"
                "        print(el.text)\n"
            )
            return httpx.Response(
                200,
                headers={"content-type": "text/event-stream"},
                content=_sse_tool_call(
                    "tc_sbx",
                    "run_cloud_sandbox",
                    {"code": code, "language": "python", "timeout_sec": 15, "reason": "解析 review_notes.docx 文本"},
                ),
            )
        return httpx.Response(
            200,
            headers={"content-type": "text/event-stream"},
            content=_sse_text("已提交云端沙箱解析脚本，请在卡片上点击允许后我会自动继续整理文档。"),
        )

    r1 = await agent_runner.run_agent_task(
        task_id="tsk_docx_1",
        space_id=None,
        user_msg_id="msg_docx_u1",
        attachment_ids=[art_id],
        transport=httpx.MockTransport(llm_round1),
    )
    assert r1["status"] == "waiting_approval"
    assert seen_read_artifact_hint["ok"] is True

    act = client.get("/api/activity", headers=headers).json()
    apr = next(a for a in act["approvals"] if a["action_type"] == "run_cloud_sandbox" and a["status"] == "pending")

    # Step 3: Wire mock LLM for the auto-resumed task, then approve via HTTP API
    resume_turns = {"n": 0, "received_stdout": ""}

    def llm_resume(request: httpx.Request) -> httpx.Response:
        resume_turns["n"] += 1
        body = json.loads(request.content.decode("utf-8"))
        if resume_turns["n"] == 1:
            # Verify the sandbox stdout was fed back as a tool result with matching tool_call
            tool_msgs = [m for m in body["messages"] if m.get("role") == "tool"]
            assert tool_msgs, f"expected tool message in resume turn, got roles={[m.get('role') for m in body['messages']]}"
            tool_data = json.loads(tool_msgs[-1]["content"])
            assert tool_data["ok"] is True
            assert "项目复盘报告" in tool_data["stdout"]
            assert "核心结论二：审批通过后自动回流执行结果给 AI 续跑。" in tool_data["stdout"]
            resume_turns["received_stdout"] = tool_data["stdout"]

            # AI continues automatically: saves organized Markdown artifact!
            return httpx.Response(
                200,
                headers={"content-type": "text/event-stream"},
                content=_sse_tool_call(
                    "tc_save",
                    "save_artifact",
                    {
                        "title": "项目复盘结构化整理",
                        "summary": "基于 review_notes.docx 解析结果整理的核心结论",
                        "content_md": f"# 项目复盘结构化整理\n\n## 原文提取\n{tool_data['stdout']}",
                    },
                ),
            )
        return httpx.Response(
            200,
            headers={"content-type": "text/event-stream"},
            content=_sse_text("已完成 `review_notes.docx` 的解析与结构化整理，并保存为《项目复盘结构化整理》。"),
        )

    monkeypatch.setattr(agent_runner, "_RESUME_TRANSPORT_OVERRIDE", httpx.MockTransport(llm_resume))

    resolved = client.post(
        f"/api/approvals/{apr['id']}/resolve",
        headers=headers,
        json={"decision": "approve"},
    )
    assert resolved.status_code == 200, resolved.text
    rbody = resolved.json()
    assert rbody["approval"]["status"] == "approved"
    assert rbody["result"]["ok"] is True
    assert "项目复盘报告" in rbody["result"]["stdout"]
    resumed_task_id = rbody.get("resumed_task_id")
    assert resumed_task_id, f"expected resumed_task_id, got {rbody}"

    # Consume SSE stream of the auto-resumed task until completion
    stream_resp = client.get(f"/api/tasks/{resumed_task_id}/stream", headers=headers)
    assert stream_resp.status_code == 200
    assert "event: done" in stream_resp.text
    assert "项目复盘结构化整理" in stream_resp.text

    # Verify DB state: resumed task succeeded, organized artifact saved, assistant reply written
    with get_conn() as conn:
        t_row = conn.execute("SELECT status FROM tasks WHERE id = ?", (resumed_task_id,)).fetchone()
        assert t_row["status"] == "succeeded"

    arts = client.get("/api/artifacts", headers=headers).json()["artifacts"]
    organized = next((a for a in arts if a["title"] == "项目复盘结构化整理"), None)
    assert organized is not None
    art_detail = client.get(f"/api/artifacts/{organized['id']}", headers=headers).json()
    assert "核心结论一：沙箱只读挂载 ./files/ 后无需全盘扫描。" in art_detail["content"]

    msgs = client.get("/api/messages?space_id=main", headers=headers).json()["messages"]
    assert any(m["role"] == "assistant" and "项目复盘结构化整理" in m["content"] for m in msgs)


async def test_sandbox_error_feeds_back_for_retry_and_respects_loop_limit(isolated_env, monkeypatch):
    client, _ = isolated_env
    headers = _login_headers(client)
    _enable_mock_provider(client, headers)

    docx_bytes = _make_docx_bytes(["RETRY_DOCX_OK"])
    art = save_uploaded_artifact(
        filename="retry_target.docx",
        data=docx_bytes,
        content_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        user_id="usr_admin",
    )

    with get_conn() as conn:
        conn.execute(
            "INSERT INTO messages (id, user_id, space_id, task_id, role, content, attachments_json, created_at) VALUES ('msg_retry_u', 'usr_admin', NULL, 'tsk_retry_0', 'user', '读取 retry_target.docx', '[]', ?)",
            (config.now_cst_iso(),),
        )
        conn.execute(
            "INSERT INTO tasks (id, user_id, space_id, title, kind, status, steps_json, created_at) VALUES ('tsk_retry_0', 'usr_admin', NULL, '重试测试', 'chat_agent', 'waiting_approval', '[]', ?)",
            (config.now_cst_iso(),),
        )
        conn.execute(
            """
            INSERT INTO approvals (id, user_id, task_id, space_id, action_type, risk_reason, payload_json, status, created_at)
            VALUES ('apr_retry_bad', 'usr_admin', 'tsk_retry_0', NULL, 'run_cloud_sandbox', '错误全盘扫描脚本', ?, 'pending', ?)
            """,
            (
                json.dumps(
                    {
                        "code": "import glob\nprint(glob.glob('/**/retry_target*', recursive=True))\n",
                        "language": "python",
                        "timeout_sec": 10,
                        "reason": "找文件",
                        "source_msg_id": "msg_retry_u",
                        "resume_depth": 0,
                    },
                    ensure_ascii=False,
                ),
                config.now_cst_iso(),
            ),
        )

    # Resume round 1 receives the root-scan error + mounted_files, then submits a fixed sandbox script!
    retry_step = {"n": 0}

    def llm_fix_script(request: httpx.Request) -> httpx.Response:
        retry_step["n"] += 1
        body = json.loads(request.content.decode("utf-8"))
        if retry_step["n"] == 1:
            tool_msgs = [m for m in body["messages"] if m.get("role") == "tool"]
            tool_data = json.loads(tool_msgs[-1]["content"])
            assert tool_data["ok"] is False
            assert "./files/" in tool_data.get("error", "")
            assert any(m["filename"] == "retry_target.docx" for m in tool_data.get("mounted_files", []))

            fixed_code = (
                "import zipfile, xml.etree.ElementTree as ET\n"
                f"with zipfile.ZipFile('./files/by_id/{art['id']}.docx') as zf:\n"
                "    root = ET.fromstring(zf.read('word/document.xml'))\n"
                "print(''.join(el.text for el in root.iter() if el.tag.endswith('}t') and el.text))\n"
            )
            return httpx.Response(
                200,
                headers={"content-type": "text/event-stream"},
                content=_sse_tool_call(
                    "tc_fix",
                    "run_cloud_sandbox",
                    {"code": fixed_code, "language": "python", "timeout_sec": 10, "reason": "改用 ./files/ 路径重试解析"},
                ),
            )
        return httpx.Response(
            200,
            headers={"content-type": "text/event-stream"},
            content=_sse_text("上次扫描根目录失败，已改为直接读取 ./files/ 并提交新审批。"),
        )

    monkeypatch.setattr(agent_runner, "_RESUME_TRANSPORT_OVERRIDE", httpx.MockTransport(llm_fix_script))

    r_bad = client.post(
        "/api/approvals/apr_retry_bad/resolve",
        headers=headers,
        json={"decision": "approve", "grant_scope": "once"},
    )
    assert r_bad.status_code == 200, r_bad.text
    bad_body = r_bad.json()
    assert bad_body["grant_scope"] == "once"
    assert bad_body["result"]["ok"] is False
    resumed_1 = bad_body["resumed_task_id"]
    assert resumed_1

    # Wait for resumed_1 to finish submitting the fixed approval
    s1 = client.get(f"/api/tasks/{resumed_1}/stream", headers=headers)
    assert "event: done" in s1.text

    act2 = client.get("/api/activity", headers=headers).json()
    apr2 = next(a for a in act2["approvals"] if a["status"] == "pending" and a["action_type"] == "run_cloud_sandbox")
    assert apr2["payload"]["resume_depth"] == 1

    # Approve the fixed script -> succeeds and auto-resumes with final answer!
    def llm_final(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        tool_msgs = [m for m in body["messages"] if m.get("role") == "tool"]
        tool_data = json.loads(tool_msgs[-1]["content"])
        assert tool_data["ok"] is True
        assert "RETRY_DOCX_OK" in tool_data["stdout"]
        return httpx.Response(
            200,
            headers={"content-type": "text/event-stream"},
            content=_sse_text("重试成功，文档内容为：RETRY_DOCX_OK"),
        )

    monkeypatch.setattr(agent_runner, "_RESUME_TRANSPORT_OVERRIDE", httpx.MockTransport(llm_final))
    r_ok = client.post(f"/api/approvals/{apr2['id']}/resolve", headers=headers, json={"decision": "approve"})
    assert r_ok.status_code == 200, r_ok.text
    resumed_2 = r_ok.json()["resumed_task_id"]
    assert resumed_2
    s2 = client.get(f"/api/tasks/{resumed_2}/stream", headers=headers)
    assert "RETRY_DOCX_OK" in s2.text

    # Loop-limit check: approval at MAX_APPROVAL_RESUME_DEPTH must NOT auto-resume again
    with get_conn() as conn:
        conn.execute(
            "INSERT INTO tasks (id, user_id, space_id, title, kind, status, steps_json, created_at) VALUES ('tsk_limit', 'usr_admin', NULL, '限次测试', 'chat_agent', 'waiting_approval', '[]', ?)",
            (config.now_cst_iso(),),
        )
        conn.execute(
            """
            INSERT INTO approvals (id, user_id, task_id, space_id, action_type, risk_reason, payload_json, status, created_at)
            VALUES ('apr_limit', 'usr_admin', 'tsk_limit', NULL, 'run_cloud_sandbox', '到达上限', ?, 'pending', ?)
            """,
            (
                json.dumps(
                    {
                        "code": "print('AT_LIMIT')",
                        "language": "python",
                        "timeout_sec": 10,
                        "reason": "limit test",
                        "resume_depth": agent_runner.MAX_APPROVAL_RESUME_DEPTH,
                    },
                    ensure_ascii=False,
                ),
                config.now_cst_iso(),
            ),
        )

    r_lim = client.post("/api/approvals/apr_limit/resolve", headers=headers, json={"decision": "approve"})
    assert r_lim.status_code == 200, r_lim.text
    lim_body = r_lim.json()
    assert lim_body["result"]["ok"] is True
    assert lim_body["resumed_task_id"] is None
    assert lim_body["resume_skipped_reason"] == "max_resume_depth_reached"
    msgs = client.get("/api/messages?space_id=main", headers=headers).json()["messages"]
    assert any(m["role"] == "system_card" and "已达到审批自动续跑次数上限" in m["content"] for m in msgs)


async def test_sandbox_timeout_feeds_back_for_auto_resume(isolated_env, monkeypatch):
    client, _ = isolated_env
    headers = _login_headers(client)
    _enable_mock_provider(client, headers)

    with get_conn() as conn:
        conn.execute(
            "INSERT INTO messages (id, user_id, space_id, task_id, role, content, attachments_json, created_at) VALUES ('msg_to_u', 'usr_admin', NULL, 'tsk_to_0', 'user', '运行脚本', '[]', ?)",
            (config.now_cst_iso(),),
        )
        conn.execute(
            "INSERT INTO tasks (id, user_id, space_id, title, kind, status, steps_json, created_at) VALUES ('tsk_to_0', 'usr_admin', NULL, '超时测试', 'chat_agent', 'waiting_approval', '[]', ?)",
            (config.now_cst_iso(),),
        )
        conn.execute(
            """
            INSERT INTO approvals (id, user_id, task_id, space_id, action_type, risk_reason, payload_json, status, created_at)
            VALUES ('apr_to_1', 'usr_admin', 'tsk_to_0', NULL, 'run_cloud_sandbox', '超时脚本', ?, 'pending', ?)
            """,
            (
                json.dumps(
                    {
                        "code": "import time\ntime.sleep(3)\nprint('late')\n",
                        "language": "python",
                        "timeout_sec": 1,
                        "reason": "模拟超时",
                        "source_msg_id": "msg_to_u",
                        "resume_depth": 0,
                    },
                    ensure_ascii=False,
                ),
                config.now_cst_iso(),
            ),
        )

    saw_timeout = {"ok": False}

    def llm_on_timeout(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        tool_msgs = [m for m in body["messages"] if m.get("role") == "tool"]
        assert tool_msgs
        tool_data = json.loads(tool_msgs[-1]["content"])
        assert tool_data["ok"] is False
        assert tool_data["timed_out"] is True
        assert tool_data["exit_code"] == -9
        saw_timeout["ok"] = True
        return httpx.Response(
            200,
            headers={"content-type": "text/event-stream"},
            content=_sse_text("检测到上次沙箱执行超时（exit=-9），已停止盲目等待并换用轻量方案处理。"),
        )

    monkeypatch.setattr(agent_runner, "_RESUME_TRANSPORT_OVERRIDE", httpx.MockTransport(llm_on_timeout))
    r_to = client.post("/api/approvals/apr_to_1/resolve", headers=headers, json={"decision": "approve"})
    assert r_to.status_code == 200, r_to.text
    to_body = r_to.json()
    assert to_body["result"]["timed_out"] is True
    assert to_body["result"]["exit_code"] == -9
    resumed_id = to_body["resumed_task_id"]
    assert resumed_id

    stream_resp = client.get(f"/api/tasks/{resumed_id}/stream", headers=headers)
    assert "event: done" in stream_resp.text
    assert saw_timeout["ok"] is True
    assert "超时" in stream_resp.text

