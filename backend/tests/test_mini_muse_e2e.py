from __future__ import annotations

import base64
import hashlib
import hmac
import json
from datetime import timedelta
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from app import config
from app.db.database import get_conn, init_db, set_setting
from app.main import app
from app.services import agent_runner, llm_router, promoter, security
from app.services.scheduler import run_scheduler_tick
from app.services.web_research import SSRFBlockedError, validate_public_http_url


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
    monkeypatch.delenv("FERNET_KEY", raising=False)
    monkeypatch.delenv("JWT_SECRET", raising=False)
    security.reset_rate_limiter()
    init_db()
    with TestClient(app) as client:
        yield client, data_dir


def _login_headers(client: TestClient, pw: str = "test-secret-pw") -> dict[str, str]:
    resp = client.post("/api/auth/login", json={"password": pw})
    assert resp.status_code == 200, resp.text
    token = resp.json()["access_token"]
    return {"Authorization": f"Bearer {token}"}


def test_auth_rate_limit_and_fernet_masking(isolated_env):
    client, _ = isolated_env

    # 1. Unauthenticated rejected
    assert client.get("/api/settings").status_code == 401

    # 2. Brute force 5 failures -> 429
    for _ in range(5):
        r = client.post("/api/auth/login", json={"password": "wrong"})
        assert r.status_code == 401
    r_locked = client.post("/api/auth/login", json={"password": "test-secret-pw"})
    assert r_locked.status_code == 429

    security.reset_rate_limiter()
    headers = _login_headers(client)

    # 3. Save secret API key and confirm masked response (never raw plaintext)
    raw_key = "sk-test-secret-9876543210abcdef"
    put_res = client.put(
        "/api/settings/providers/prov_deepseek",
        headers=headers,
        json={"api_key": raw_key},
    )
    assert put_res.status_code == 200
    prov_json = put_res.json()
    assert prov_json["has_api_key"] is True
    assert raw_key not in json.dumps(prov_json)
    assert prov_json["api_key_masked"] == "sk-****cdef"

    # Confirm encrypted in SQLite
    with get_conn() as conn:
        enc = conn.execute(
            "SELECT api_key_enc FROM llm_providers WHERE id = 'prov_deepseek'"
        ).fetchone()["api_key_enc"]
    assert enc and raw_key not in enc
    assert security.decrypt_secret(enc) == raw_key


async def test_llm_router_three_protocols_and_budget_cap(isolated_env):
    _client, _ = isolated_env

    # 1. OpenAI Compatible streaming + tool_calls
    def openai_handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/v1/chat/completions"
        sse = "\n".join(
            [
                'data: {"choices":[{"delta":{"content":"你好 "}}]}',
                'data: {"choices":[{"delta":{"tool_calls":[{"index":0,"id":"tc_1","function":{"name":"create_reminder","arguments":"{\\"title\\":\\"喝水\\""}}]}}]}',
                'data: {"choices":[{"delta":{"tool_calls":[{"index":0,"function":{"arguments":",\\"trigger_at_cst\\":\\"2026-12-27T20:00:00+08:00\\"}"}}]}}]}',
                'data: {"usage":{"prompt_tokens":20,"completion_tokens":15},"choices":[]}',
                "data: [DONE]",
                "",
            ]
        )
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=sse.encode("utf-8"))

    deltas_oai: list[str] = []
    res_oai = await llm_router.stream_turn(
        messages=[{"role": "user", "content": "hi"}],
        provider_override={
            "id": "prov_deepseek",
            "name": "DeepSeek",
            "protocol": "openai",
            "base_url": "https://api.deepseek.com/v1",
            "api_key": "sk-dummy",
            "fast_model": "deepseek-chat",
            "strong_model": "deepseek-chat",
        },
        on_delta=lambda c: _append_async(deltas_oai, c),
        transport=httpx.MockTransport(openai_handler),
    )
    assert res_oai.content == "你好 "
    assert res_oai.tool_calls[0].name == "create_reminder"
    assert res_oai.tool_calls[0].arguments["title"] == "喝水"
    assert res_oai.input_tokens == 20 and res_oai.output_tokens == 15

    # 2. Anthropic Messages API streaming + tool_use
    def anthropic_handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/v1/messages"
        body = json.loads(request.content.decode("utf-8"))
        assert body.get("system") == "sys-rule"
        sse = "\n".join(
            [
                'data: {"type":"message_start","message":{"usage":{"input_tokens":30}}}',
                'data: {"type":"content_block_start","index":0,"content_block":{"type":"text","text":""}}',
                'data: {"type":"content_block_delta","index":0,"delta":{"type":"text_delta","text":"收到"}}',
                'data: {"type":"content_block_start","index":1,"content_block":{"type":"tool_use","id":"toolu_1","name":"web_search","input":{}}}',
                'data: {"type":"content_block_delta","index":1,"delta":{"type":"input_json_delta","partial_json":"{\\"query\\":\\"world model\\"}"}}',
                'data: {"type":"message_delta","usage":{"output_tokens":12}}',
                "",
            ]
        )
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=sse.encode("utf-8"))

    res_ant = await llm_router.stream_turn(
        messages=[
            {"role": "system", "content": "sys-rule"},
            {"role": "user", "content": "查世界模型"},
        ],
        provider_override={
            "id": "prov_claude",
            "name": "Claude",
            "protocol": "anthropic",
            "base_url": "https://api.anthropic.com",
            "api_key": "sk-ant-dummy",
            "fast_model": "claude-haiku",
            "strong_model": "claude-sonnet",
        },
        transport=httpx.MockTransport(anthropic_handler),
    )
    assert res_ant.content == "收到"
    assert res_ant.tool_calls[0].name == "web_search"
    assert res_ant.tool_calls[0].arguments["query"] == "world model"

    # 3. Ollama NDJSON streaming + tool_calls
    def ollama_handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/api/chat"
        ndjson = "\n".join(
            [
                json.dumps({"message": {"role": "assistant", "content": "本地"}}, ensure_ascii=False),
                json.dumps(
                    {
                        "message": {
                            "role": "assistant",
                            "content": "OK",
                            "tool_calls": [{"function": {"name": "read_artifact", "arguments": {"artifact_id": "art_1"}}}],
                        },
                        "prompt_eval_count": 10,
                        "eval_count": 5,
                        "done": True,
                    },
                    ensure_ascii=False,
                ),
                "",
            ]
        )
        return httpx.Response(200, content=ndjson.encode("utf-8"))

    res_ol = await llm_router.stream_turn(
        messages=[{"role": "user", "content": "ping"}],
        provider_override={
            "id": "prov_ollama",
            "name": "Ollama",
            "protocol": "ollama",
            "base_url": "http://ollama.example.com:11434",
            "api_key": "",
            "fast_model": "qwen2.5:7b",
            "strong_model": "qwen2.5:14b",
        },
        transport=httpx.MockTransport(ollama_handler),
    )
    assert res_ol.content == "本地OK"
    assert res_ol.tool_calls[0].name == "read_artifact"

    # 4. Daily budget cap blocks next call
    set_setting("daily_token_cap", "10")
    with pytest.raises(llm_router.BudgetExceededError):
        await llm_router.stream_turn(
            messages=[{"role": "user", "content": "should block"}],
            provider_override={
                "id": "prov_ollama",
                "name": "Ollama",
                "protocol": "ollama",
                "base_url": "http://ollama.example.com:11434",
                "api_key": "",
                "fast_model": "qwen2.5:7b",
                "strong_model": "qwen2.5:14b",
            },
            transport=httpx.MockTransport(ollama_handler),
        )


async def _append_async(target: list[str], item: str) -> None:
    target.append(item)


def test_ssrf_blocking_and_path_traversal(isolated_env):
    client, _ = isolated_env
    headers = _login_headers(client)

    for bad_url in (
        "http://127.0.0.1:8000/api/health",
        "http://192.168.1.1/admin",
        "http://169.254.169.254/latest/meta-data",
        "http://100.100.100.200/latest/meta-data",
        "file:///etc/passwd",
    ):
        with pytest.raises(SSRFBlockedError):
            validate_public_http_url(bad_url)

    # Path traversal safety on artifact store
    from app.services.artifacts_store import UnsafePathError, resolve_safe_path

    with pytest.raises(UnsafePathError):
        resolve_safe_path("../db/muse.sqlite")
    with pytest.raises(UnsafePathError):
        resolve_safe_path("/etc/passwd")

    # Upload + create + read works normally
    created = client.post(
        "/api/artifacts",
        headers=headers,
        json={"title": "测试笔记", "content": "# Hello\nMini-Muse"},
    )
    assert created.status_code == 200
    aid = created.json()["id"]
    fetched = client.get(f"/api/artifacts/{aid}", headers=headers)
    assert fetched.status_code == 200
    assert "Mini-Muse" in fetched.json()["content"]


async def test_reminder_scheduler_feishu_sign_misfire_and_cron(isolated_env):
    client, _ = isolated_env
    headers = _login_headers(client)

    feishu_secret = "my-feishu-hmac-secret"
    client.put(
        "/api/settings",
        headers=headers,
        json={
            "feishu_webhook_url": "https://open.feishu.cn/open-apis/bot/v2/hook/test",
            "feishu_secret": feishu_secret,
        },
    )

    now = config.now_cst()
    due_soon = (now - timedelta(seconds=10)).isoformat(timespec="seconds")
    overdue = (now - timedelta(hours=14)).isoformat(timespec="seconds")
    due_cron = (now - timedelta(minutes=1)).isoformat(timespec="seconds")

    r1 = client.post("/api/reminders", headers=headers, json={"title": "立刻提醒", "trigger_at": due_soon}).json()
    r2 = client.post("/api/reminders", headers=headers, json={"title": "超期提醒", "trigger_at": overdue}).json()
    r3 = client.post(
        "/api/reminders",
        headers=headers,
        json={"title": "每日晨间", "trigger_at": due_cron, "kind": "cron", "cron_expr": "0 9 * * *"},
    ).json()

    captured_payloads: list[dict] = []

    def feishu_mock(request: httpx.Request) -> httpx.Response:
        payload = json.loads(request.content.decode("utf-8"))
        captured_payloads.append(payload)
        ts = payload["timestamp"]
        expected_sign = base64.b64encode(
            hmac.new(f"{ts}\n{feishu_secret}".encode("utf-8"), b"", hashlib.sha256).digest()
        ).decode("utf-8")
        assert payload["sign"] == expected_sign
        return httpx.Response(200, json={"code": 0, "msg": "ok"})

    stats = await run_scheduler_tick(now=now, transport=httpx.MockTransport(feishu_mock))
    assert stats["sent"] == 2
    assert stats["expired"] == 1
    assert len(captured_payloads) == 2

    rems = {r["id"]: r for r in client.get("/api/reminders", headers=headers).json()["reminders"]}
    assert rems[r1["id"]]["status"] == "sent"
    assert rems[r2["id"]]["status"] == "expired"
    assert rems[r3["id"]]["status"] == "pending"
    assert config.parse_cst_iso(rems[r3["id"]]["trigger_at"]) > now

    msgs = client.get("/api/messages?space_id=main", headers=headers).json()["messages"]
    assert any(m["role"] == "system_card" and "立刻提醒" in m["content"] for m in msgs)


async def test_agent_loop_sentinel_l2_and_space_promotion(isolated_env):
    client, data_dir = isolated_env
    headers = _login_headers(client)

    client.put(
        "/api/settings/providers/prov_deepseek",
        headers=headers,
        json={"api_key": "sk-mock-key", "is_default": True},
    )

    # Seed user message & run agent task calling save_artifact + create_reminder
    with get_conn() as conn:
        conn.execute(
            "INSERT INTO messages (id, space_id, task_id, role, content, attachments_json, created_at) VALUES (?, NULL, 'tsk_a', 'user', ?, '[]', ?)",
            ("msg_u1", "调研世界模型评测基准并提醒我明晚8点看", config.now_cst_iso()),
        )
        conn.execute(
            "INSERT INTO tasks (id, space_id, title, kind, status, steps_json, created_at) VALUES ('tsk_a', NULL, 'world model', 'chat_agent', 'running', '[]', ?)",
            (config.now_cst_iso(),),
        )

    call_count = {"n": 0}

    def llm_mock_step1(_request: httpx.Request) -> httpx.Response:
        call_count["n"] += 1
        if call_count["n"] == 1:
            sse = "\n".join(
                [
                    'data: {"choices":[{"delta":{"tool_calls":[{"index":0,"id":"c1","function":{"name":"save_artifact","arguments":"{\\"title\\":\\"世界模型评测基准汇总\\",\\"content_md\\":\\"# 世界模型基准\\\\n内容\\"}"}}]}}]}',
                    'data: {"choices":[{"delta":{"tool_calls":[{"index":1,"id":"c2","function":{"name":"create_reminder","arguments":"{\\"title\\":\\"查看世界模型评测基准\\",\\"trigger_at_cst\\":\\"2026-12-27T20:00:00+08:00\\"}"}}]}}]}',
                    "data: [DONE]",
                    "",
                ]
            )
        else:
            sse = "\n".join(
                [
                    'data: {"choices":[{"delta":{"content":"已整理保存文档并创建明晚 8 点提醒。"}}]}',
                    "data: [DONE]",
                    "",
                ]
            )
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=sse.encode("utf-8"))

    done = await agent_runner.run_agent_task(
        task_id="tsk_a",
        space_id=None,
        user_msg_id="msg_u1",
        transport=httpx.MockTransport(llm_mock_step1),
    )
    assert done["status"] == "succeeded"

    arts = client.get("/api/artifacts?space_id=main", headers=headers).json()["artifacts"]
    assert len(arts) == 1
    art_id = arts[0]["id"]
    orig_rel = arts[0]["rel_path"]
    assert (data_dir / "files" / orig_rel).exists()

    # Now promote main chat topic into a dedicated Space (fallback heuristic works offline cleanly)
    promoted = await promoter.promote_from_main_thread(
        topic_hint="世界模型 评测基准",
        suggested_name="世界模型研究",
        source_msg_id="msg_u1",
        transport=httpx.MockTransport(lambda _r: httpx.Response(500, text="mock fallback")),
    )
    space_id = promoted["space"]["id"]
    slug = promoted["space"]["slug"]
    assert (data_dir / "files" / "spaces" / slug / "memory.md").exists()
    assert len(promoted["synced_artifacts"]) == 1
    assert len(promoted["synced_reminders"]) == 1

    # Single physical entity: old file path gone, new space path exists
    moved_art = client.get(f"/api/artifacts/{art_id}", headers=headers).json()
    assert moved_art["space_id"] == space_id
    assert not (data_dir / "files" / orig_rel).exists()
    assert (data_dir / "files" / moved_art["rel_path"]).exists()

    main_msgs = client.get("/api/messages?space_id=main", headers=headers).json()["messages"]
    assert any(
        any(att.get("card_type") == "space_created" for att in m["attachments"])
        for m in main_msgs
    )

    # Trigger Mini Sentinel L2 delete_artifact interception
    with get_conn() as conn:
        conn.execute(
            "INSERT INTO tasks (id, space_id, title, kind, status, steps_json, created_at) VALUES ('tsk_del', ?, 'delete', 'chat_agent', 'running', '[]', ?)",
            (space_id, config.now_cst_iso()),
        )

    del_calls = {"n": 0}

    def llm_mock_del(_request: httpx.Request) -> httpx.Response:
        del_calls["n"] += 1
        if del_calls["n"] == 1:
            sse = "\n".join(
                [
                    f'data: {{"choices":[{{"delta":{{"tool_calls":[{{"index":0,"id":"cd1","function":{{"name":"delete_artifact","arguments":"{{\\"artifact_id\\":\\"{art_id}\\",\\"reason\\":\\"测试拦截\\"}}"}}}}]}}}}]}}',
                    "data: [DONE]",
                    "",
                ]
            )
        else:
            sse = 'data: {"choices":[{"delta":{"content":"已提交审批，请确认。"}}]}\ndata: [DONE]\n\n'
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=sse.encode("utf-8"))

    del_res = await agent_runner.run_agent_task(
        task_id="tsk_del",
        space_id=space_id,
        user_msg_id="msg_u1",
        transport=httpx.MockTransport(llm_mock_del),
    )
    assert del_res["status"] == "waiting_approval"

    # File must STILL exist before approval!
    assert client.get(f"/api/artifacts/{art_id}", headers=headers).status_code == 200
    act = client.get("/api/activity", headers=headers).json()
    apr = next(a for a in act["approvals"] if a["status"] == "pending")

    # Approve via API -> physical file and DB row deleted
    res_apr = client.post(f"/api/approvals/{apr['id']}/resolve", headers=headers, json={"decision": "approve"})
    assert res_apr.status_code == 200
    assert client.get(f"/api/artifacts/{art_id}", headers=headers).status_code == 404
    assert not (data_dir / "files" / moved_art["rel_path"]).exists()


async def test_work_progress_tools_lessons_and_non_ascii_key_guard(isolated_env):
    client, _ = isolated_env
    headers = _login_headers(client)

    # 1. Non-ASCII API key returns friendly Chinese error instead of ASCII codec crash
    with pytest.raises(llm_router.ProviderNotConfiguredError, match="中文或非 ASCII"):
        await llm_router.stream_turn(
            messages=[{"role": "user", "content": "hi"}],
            provider_override={
                "id": "prov_deepseek",
                "name": "DeepSeek",
                "protocol": "openai",
                "base_url": "https://api.deepseek.com/v1",
                "api_key": "输入密钥测试",
                "fast_model": "deepseek-flash",
                "strong_model": "deepseek-flash",
            },
        )

    # 2. Agent calls progress_set_plan + progress_update_step (with mistake + lesson)
    client.put(
        "/api/settings/providers/prov_deepseek",
        headers=headers,
        json={"api_key": "sk-mock-key", "is_default": True},
    )
    with get_conn() as conn:
        conn.execute(
            "INSERT INTO messages (id, space_id, task_id, role, content, attachments_json, created_at) VALUES (?, NULL, 'tsk_prog', 'user', ?, '[]', ?)",
            ("msg_p1", "规划并完成调研", config.now_cst_iso()),
        )
        conn.execute(
            "INSERT INTO tasks (id, space_id, title, kind, status, steps_json, created_at) VALUES ('tsk_prog', NULL, 'progress', 'chat_agent', 'running', '[]', ?)",
            (config.now_cst_iso(),),
        )

    step_n = {"n": 0}

    def llm_prog_mock(_request: httpx.Request) -> httpx.Response:
        step_n["n"] += 1
        if step_n["n"] == 1:
            sse = "\n".join(
                [
                    'data: {"choices":[{"delta":{"tool_calls":[{"index":0,"id":"p1","function":{"name":"progress_set_plan","arguments":"{\\"title\\":\\"世界模型调研\\",\\"steps\\":[\\"检索资料\\",\\"汇总文档\\",\\"设置提醒\\"]}"}}]}}]}',
                    "data: [DONE]",
                    "",
                ]
            )
        elif step_n["n"] == 2:
            sse = "\n".join(
                [
                    'data: {"choices":[{"delta":{"tool_calls":[{"index":0,"id":"p2","function":{"name":"progress_update_step","arguments":"{\\"step\\":1,\\"status\\":\\"done\\",\\"summary\\":\\"已完成检索\\",\\"mistake\\":\\"旧模型名404\\",\\"lesson\\":\\"DeepSeek用deepseek-flash\\",\\"scope\\":\\"global\\"}"}}]}}]}',
                    "data: [DONE]",
                    "",
                ]
            )
        else:
            sse = 'data: {"choices":[{"delta":{"content":"进度看板已更新。"}}]}\ndata: [DONE]\n\n'
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=sse.encode("utf-8"))

    res = await agent_runner.run_agent_task(
        task_id="tsk_prog",
        space_id=None,
        user_msg_id="msg_p1",
        transport=httpx.MockTransport(llm_prog_mock),
    )
    assert res["status"] == "succeeded"

    snap = client.get("/api/progress", headers=headers).json()
    assert snap["active_task"]["title"] == "世界模型调研"
    assert snap["metrics"]["completed"] == 1
    assert snap["metrics"]["total"] == 3
    assert snap["lesson_stats"]["unresolved"] == 1
    lesson_id = snap["lessons"][0]["id"]
    assert snap["lessons"][0]["scope"] == "global"

    # Toggle resolved + clear resolved + archive plan
    snap2 = client.patch(f"/api/progress/lessons/{lesson_id}", headers=headers).json()
    assert snap2["lesson_stats"]["unresolved"] == 0
    snap3 = client.post("/api/progress/lessons/clear-resolved", headers=headers).json()
    assert snap3["lesson_stats"]["total"] == 0
    snap4 = client.post("/api/progress/archive", headers=headers).json()
    assert snap4["active_task"] is None
    assert len(snap4["history"]) == 1
