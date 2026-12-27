from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from app import config
from app.db.database import get_conn, init_db, new_id, set_setting
from app.main import app
from app.services import agent_runner, sft_logger


@pytest.fixture()
def isolated_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    data_dir = tmp_path / "data"
    monkeypatch.setattr(config, "DATA_DIR", data_dir)
    monkeypatch.setattr(config, "DB_DIR", data_dir / "db")
    monkeypatch.setattr(config, "DB_PATH", data_dir / "db" / "muse.sqlite")
    monkeypatch.setattr(config, "MEMORY_DIR", data_dir / "memory")
    monkeypatch.setattr(config, "PROFILE_PATH", data_dir / "memory" / "profile.md")
    monkeypatch.setattr(config, "FILES_DIR", data_dir / "files")
    monkeypatch.setattr(config, "GENERAL_FILES_DIR", data_dir / "files" / "general")
    monkeypatch.setattr(config, "SPACES_FILES_DIR", data_dir / "files" / "spaces")
    monkeypatch.setattr(config, "SFT_LOGGING_ENABLED", False)
    monkeypatch.setattr(config, "SFT_REDACT_PII", True)
    init_db()
    with TestClient(app) as client:
        yield client, data_dir


def _auth_headers(client: TestClient) -> dict[str, str]:
    resp = client.post("/api/auth/login", json={"password": config.DEFAULT_DEV_PASSWORD})
    assert resp.status_code == 200
    token = resp.json()["access_token"]
    return {"Authorization": f"Bearer {token}"}


def test_sft_redaction_and_default_disabled(isolated_env):
    client, data_dir = isolated_env
    headers = _auth_headers(client)

    settings = client.get("/api/settings", headers=headers).json()
    assert settings["sft_logging_enabled"] is False
    assert settings["sft_redact_pii"] is True
    assert settings["sft_stats"]["total_records"] == 0

    # Secret + PII scrubbing check
    sample = (
        "我的邮箱是 alice@example.com，手机 13812345678，"
        "密钥 sk-1234567890abcdefghijklmnop，Bearer abcdef1234567890xyz，"
        "飞书 https://open.feishu.cn/open-apis/bot/v2/hook/secret12345"
    )
    scrubbed = sft_logger.redact_text(sample, redact_pii=True)
    assert "alice@example.com" not in scrubbed
    assert "13812345678" not in scrubbed
    assert "sk-1234567890" not in scrubbed
    assert "abcdef1234567890xyz" not in scrubbed
    assert "secret12345" not in scrubbed
    assert "[REDACTED_EMAIL]" in scrubbed
    assert "[REDACTED_PHONE]" in scrubbed
    assert "[REDACTED_API_KEY]" in scrubbed

    # Even with redact_pii=False, secrets remain scrubbed
    scrubbed_no_pii = sft_logger.redact_text(sample, redact_pii=False)
    assert "alice@example.com" in scrubbed_no_pii
    assert "sk-1234567890" not in scrubbed_no_pii
    assert not (data_dir / "sft_logs").exists()


async def test_sft_logging_toggle_agent_capture_and_exports(isolated_env, tmp_path: Path):
    client, data_dir = isolated_env
    headers = _auth_headers(client)

    # Enable SFT logging via Settings API
    upd = client.put(
        "/api/settings",
        headers=headers,
        json={"sft_logging_enabled": True, "sft_redact_pii": True},
    )
    assert upd.status_code == 200
    assert upd.json()["sft_logging_enabled"] is True

    # Configure mock OpenAI provider in DB
    with get_conn() as conn:
        conn.execute("UPDATE llm_providers SET is_default = 0")
        conn.execute(
            """
            UPDATE llm_providers
            SET base_url = 'https://mock.example.com/v1',
                api_key_enc = ?,
                fast_model = 'teacher-model',
                strong_model = 'teacher-model',
                is_default = 1
            WHERE id = 'prov_deepseek'
            """,
            (
                __import__("app.services.security", fromlist=["encrypt_secret"]).encrypt_secret(
                    "sk-test-1234567890abcdef"
                ),
            ),
        )

    # Insert user message + task row
    msg_id = new_id("msg")
    task_id = new_id("tsk")
    now = config.now_cst_iso()
    with get_conn() as conn:
        conn.execute(
            """
            INSERT INTO messages (id, space_id, task_id, role, content, attachments_json, created_at)
            VALUES (?, NULL, ?, 'user', ?, '[]', ?)
            """,
            (msg_id, task_id, "联系我 13900001111，并帮我记一条提醒明天早上9点开会", now),
        )
        conn.execute(
            """
            INSERT INTO tasks (id, space_id, title, kind, status, steps_json, token_total, created_at)
            VALUES (?, NULL, 'SFT test task', 'chat_agent', 'running', '[]', 0, ?)
            """,
            (task_id, now),
        )

    # Mock two-turn OpenAI SSE: turn 1 calls create_reminder, turn 2 returns final reply
    turn_counter = {"n": 0}

    def mock_openai_handler(request: httpx.Request) -> httpx.Response:
        turn_counter["n"] += 1
        if turn_counter["n"] == 1:
            args_str = json.dumps(
                {
                    "title": "早9点开会",
                    "detail": "通知 13900001111",
                    "trigger_at": "2026-12-28T09:00:00+08:00",
                },
                ensure_ascii=False,
            )
            sse = "\n".join(
                [
                    "data: "
                    + json.dumps(
                        {
                            "choices": [
                                {
                                    "delta": {
                                        "reasoning_content": "用户要设提醒，先调用 create_reminder。",
                                        "tool_calls": [
                                            {
                                                "index": 0,
                                                "id": "call_rem_1",
                                                "function": {
                                                    "name": "create_reminder",
                                                    "arguments": args_str,
                                                },
                                            }
                                        ],
                                    }
                                }
                            ]
                        },
                        ensure_ascii=False,
                    ),
                    "data: [DONE]",
                    "",
                ]
            )
            return httpx.Response(200, content=sse.encode("utf-8"))

        sse2 = "\n".join(
            [
                "data: "
                + json.dumps(
                    {
                        "choices": [{"delta": {"content": "已为你安排明天早上 9 点的开会提醒。"}}],
                        "usage": {"prompt_tokens": 120, "completion_tokens": 25},
                    },
                    ensure_ascii=False,
                ),
                "data: [DONE]",
                "",
            ]
        )
        return httpx.Response(200, content=sse2.encode("utf-8"))

    res = await agent_runner.run_agent_task(
        task_id=task_id,
        space_id=None,
        user_msg_id=msg_id,
        transport=httpx.MockTransport(mock_openai_handler),
    )
    assert res["status"] == "succeeded"

    # Verify JSONL written & PII redacted
    logs_dir = data_dir / "sft_logs"
    files = list(logs_dir.glob("*.jsonl"))
    assert len(files) == 1
    lines = [json.loads(line) for line in files[0].read_text(encoding="utf-8").splitlines() if line.strip()]
    assert len(lines) == 1
    rec = lines[0]
    assert rec["schema_version"] == sft_logger.SCHEMA_VERSION
    assert rec["model"] == "teacher-model"
    assert rec["tool_call_count"] == 1
    assert rec["tool_names"] == ["create_reminder"]
    assert "13900001111" not in json.dumps(rec, ensure_ascii=False)
    assert "[REDACTED_PHONE]" in json.dumps(rec, ensure_ascii=False)
    assert rec["messages"][-1]["role"] == "assistant"
    assert "开会提醒" in rec["messages"][-1]["content"]

    # Verify Settings stats and HTTP export endpoints (OpenAI & ShareGPT)
    st = client.get("/api/settings", headers=headers).json()["sft_stats"]
    assert st["total_records"] == 1
    assert st["succeeded_records"] == 1
    assert st["tool_records"] == 1

    exp_openai = client.get(
        "/api/settings/sft-export?format=openai&only_with_tools=true", headers=headers
    )
    assert exp_openai.status_code == 200
    openai_rows = [json.loads(l) for l in exp_openai.text.splitlines() if l.strip()]
    assert len(openai_rows) == 1
    assert "tools" in openai_rows[0]
    assert any(m.get("role") == "tool" and m.get("name") == "create_reminder" for m in openai_rows[0]["messages"])

    exp_sharegpt = client.get(
        "/api/settings/sft-export?format=sharegpt&include_reasoning=true", headers=headers
    )
    assert exp_sharegpt.status_code == 200
    sg_rows = [json.loads(l) for l in exp_sharegpt.text.splitlines() if l.strip()]
    assert len(sg_rows) == 1
    roles = [c["from"] for c in sg_rows[0]["conversations"]]
    assert "human" in roles
    assert "function_call" in roles
    assert "observation" in roles
    assert roles[-1] == "gpt"

    # Verify standalone CLI export script
    cli_out = tmp_path / "exported_sharegpt.jsonl"
    script_path = Path(__file__).resolve().parents[1] / "scripts" / "export_sft_dataset.py"
    proc = subprocess.run(
        [
            sys.executable,
            str(script_path),
            "--logs-dir",
            str(logs_dir),
            "--format",
            "sharegpt",
            "--only-with-tools",
            "--out",
            str(cli_out),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    assert cli_out.exists()
    cli_rows = [json.loads(l) for l in cli_out.read_text(encoding="utf-8").splitlines() if l.strip()]
    assert len(cli_rows) == 1

    # Turn switch off and ensure new tasks do not write
    set_setting("sft_logging_enabled", "false")
    assert sft_logger.record_sft_trajectory(
        task_id="tsk_off",
        space_id=None,
        provider_id="prov_deepseek",
        model="teacher-model",
        status="succeeded",
        messages=[{"role": "user", "content": "hi"}, {"role": "assistant", "content": "hello"}],
        tools=[],
    ) is None
