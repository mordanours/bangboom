from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest

from app import config
from app.db.database import get_conn, init_db, new_id
from app.main import _cleanup_stranded_tasks
from app.services import agent_runner, space_app_store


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
    init_db()
    return data_dir


def test_think_tag_splitter_across_boundaries():
    splitter = agent_runner.ThinkTagSplitter()
    chunks = ["前文<thi", "nk>思考第", "一步</thi", "nk>正文A<THINK>二段</THINK>尾巴"]
    reasoning = []
    text = []
    for ch in chunks:
        for kind, piece in splitter.feed(ch):
            if kind == "reasoning":
                reasoning.append(piece)
            else:
                text.append(piece)
    for kind, piece in splitter.flush():
        if kind == "reasoning":
            reasoning.append(piece)
        else:
            text.append(piece)
    assert "".join(reasoning) == "思考第一步二段"
    assert "".join(text) == "前文正文A尾巴"


def test_cleanup_stranded_tasks(isolated_env):
    now = config.now_cst_iso()
    with get_conn() as conn:
        conn.execute(
            """
            INSERT INTO tasks (id, space_id, title, kind, status, steps_json, token_total, created_at)
            VALUES ('tsk_zombie', NULL, 'stuck', 'chat_agent', 'running', '[]', 0, ?)
            """,
            (now,),
        )
        conn.execute(
            """
            INSERT INTO tasks (id, space_id, title, kind, status, steps_json, token_total, created_at, finished_at)
            VALUES ('tsk_ok', NULL, 'ok', 'chat_agent', 'succeeded', '[]', 10, ?, ?)
            """,
            (now, now),
        )
    _cleanup_stranded_tasks()
    with get_conn() as conn:
        z = conn.execute("SELECT status, error_text, finished_at FROM tasks WHERE id='tsk_zombie'").fetchone()
        ok = conn.execute("SELECT status FROM tasks WHERE id='tsk_ok'").fetchone()
    assert z["status"] == "failed"
    assert "重启" in z["error_text"]
    assert z["finished_at"] is not None
    assert ok["status"] == "succeeded"


async def test_ollama_streamed_html_autosave_and_reasoning_sse(isolated_env):
    now = config.now_cst_iso()
    space_id = new_id("spc")
    msg_id = new_id("msg")
    task_id = new_id("tsk")
    html_doc = (
        "<!DOCTYPE html><html lang='zh-CN'><head><title>阅读追踪</title></head>"
        "<body><h1>个人阅读进度追踪器</h1><p>测试内容区域用于满足最小长度校验与结构完整性检测。</p>"
        "<script>window.MuseSpace && window.MuseSpace.getData();</script></body></html>"
    )
    with get_conn() as conn:
        conn.execute(
            """
            INSERT INTO spaces (id, slug, name, icon, description, board_json, status, created_at, updated_at)
            VALUES (?, 'reading-test', '阅读追踪', 'BookOpen', '测试', '{}', 'active', ?, ?)
            """,
            (space_id, now, now),
        )
        conn.execute(
            """
            INSERT INTO messages (id, space_id, task_id, role, content, attachments_json, created_at)
            VALUES (?, ?, ?, 'user', '生成微应用', '[]', ?)
            """,
            (msg_id, space_id, task_id, now),
        )
        conn.execute(
            """
            INSERT INTO tasks (id, space_id, title, kind, status, steps_json, token_total, created_at)
            VALUES (?, ?, '生成微应用', 'chat_agent', 'running', '[]', 0, ?)
            """,
            (task_id, space_id, now),
        )

    captured_bodies: list[dict] = []

    def mock_ollama(request: httpx.Request) -> httpx.Response:
        captured_bodies.append(json.loads(request.content.decode("utf-8")))
        chunks = [
            {"message": {"role": "assistant", "content": "", "thinking": "先规划结构。"}},
            {"message": {"role": "assistant", "content": "<think>内联思考</think>好的，代码：\n```html\n"}},
            {"message": {"role": "assistant", "content": html_doc[:120]}},
            {"message": {"role": "assistant", "content": html_doc[120:] + "\n```\n已完成。"}, "eval_count": 50, "prompt_eval_count": 30, "done": True},
        ]
        ndjson = "\n".join(json.dumps(c, ensure_ascii=False) for c in chunks) + "\n"
        return httpx.Response(200, content=ndjson.encode("utf-8"))

    res = await agent_runner.run_agent_task(
        task_id=task_id,
        space_id=space_id,
        user_msg_id=msg_id,
        provider_id="prov_ollama",
        transport=httpx.MockTransport(mock_ollama),
    )
    assert res["status"] == "succeeded"

    # Lean mode strips all 21 tool schemas when generating Space micro-app HTML
    assert len(captured_bodies) == 1
    assert "tools" not in captured_bodies[0]
    assert len(captured_bodies[0]["messages"][0]["content"]) < 1200

    app_data = space_app_store.get_space_app(space_id)
    assert app_data["has_app"] is True
    assert "个人阅读进度追踪器" in app_data["html"]

    bus = agent_runner.get_or_create_bus(task_id)
    event_names = [ev for ev, _ in bus.history]
    assert "reasoning" in event_names
    assert "tool_progress" in event_names
    assert "space_app_updated" in event_names
    assert "progress_updated" in event_names
    assert "<think>" not in res["message"]["content"]
    assert "内联思考" not in res["message"]["content"]


async def test_ollama_keeps_tools_for_non_app_chat_and_warns_on_truncated_html(isolated_env):
    now = config.now_cst_iso()
    space_id = new_id("spc")
    with get_conn() as conn:
        conn.execute(
            """
            INSERT INTO spaces (id, slug, name, icon, description, board_json, status, created_at, updated_at)
            VALUES (?, 'lean-check', '测试空间', 'Sparkles', '测试', '{}', 'active', ?, ?)
            """,
            (space_id, now, now),
        )

    # 1. Normal reminder request must keep tools enabled
    msg1 = new_id("msg")
    tsk1 = new_id("tsk")
    with get_conn() as conn:
        conn.execute(
            "INSERT INTO messages (id, space_id, task_id, role, content, attachments_json, created_at) VALUES (?, ?, ?, 'user', '帮我加一条明天早上9点的提醒', '[]', ?)",
            (msg1, space_id, tsk1, now),
        )
        conn.execute(
            "INSERT INTO tasks (id, space_id, title, kind, status, steps_json, token_total, created_at) VALUES (?, ?, '提醒', 'chat_agent', 'running', '[]', 0, ?)",
            (tsk1, space_id, now),
        )
    bodies1: list[dict] = []

    def mock_normal(request: httpx.Request) -> httpx.Response:
        bodies1.append(json.loads(request.content.decode("utf-8")))
        return httpx.Response(200, content=(json.dumps({"message": {"role": "assistant", "content": "好的"}, "done": True}) + "\n").encode("utf-8"))

    res1 = await agent_runner.run_agent_task(
        task_id=tsk1, space_id=space_id, user_msg_id=msg1, provider_id="prov_ollama", transport=httpx.MockTransport(mock_normal)
    )
    assert res1["status"] == "succeeded"
    assert "tools" in bodies1[0] and len(bodies1[0]["tools"]) > 5

    # 2. Truncated HTML without </html> must NOT save app.html and must append a clear warning
    msg2 = new_id("msg")
    tsk2 = new_id("tsk")
    with get_conn() as conn:
        conn.execute(
            "INSERT INTO messages (id, space_id, task_id, role, content, attachments_json, created_at) VALUES (?, ?, ?, 'user', '请帮我生成微应用页面', '[]', ?)",
            (msg2, space_id, tsk2, now),
        )
        conn.execute(
            "INSERT INTO tasks (id, space_id, title, kind, status, steps_json, token_total, created_at) VALUES (?, ?, '微应用', 'chat_agent', 'running', '[]', 0, ?)",
            (tsk2, space_id, now),
        )

    def mock_trunc(_request: httpx.Request) -> httpx.Response:
        truncated = "```html\n<!DOCTYPE html><html><body><div>half written"
        return httpx.Response(200, content=(json.dumps({"message": {"role": "assistant", "content": truncated}, "done": True}) + "\n").encode("utf-8"))

    res2 = await agent_runner.run_agent_task(
        task_id=tsk2, space_id=space_id, user_msg_id=msg2, provider_id="prov_ollama", transport=httpx.MockTransport(mock_trunc)
    )
    assert res2["status"] == "succeeded"
    assert space_app_store.get_space_app(space_id)["has_app"] is False
    assert "缺少 `</html>`" in res2["message"]["content"]
    assert any(s.get("status") == "error" and s.get("tool") == "save_space_app" for s in res2["steps"])
