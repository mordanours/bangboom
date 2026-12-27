from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest

from app import config
from app.db.database import get_conn, init_db, new_id
from app.services import agent_runner, space_app_store
from app.services.space_app_verifier import verify_space_app_html
from app.services.tools import ToolExecContext, execute_tool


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


def _create_space() -> str:
    now = config.now_cst_iso()
    sid = new_id("spc")
    with get_conn() as conn:
        conn.execute(
            """
            INSERT INTO spaces (id, slug, name, icon, description, board_json, status, created_at, updated_at)
            VALUES (?, ?, '校验测试空间', 'Code2', '测试', '{}', 'active', ?, ?)
            """,
            (sid, f"verify-{sid}", now, now),
        )
    return sid


def test_verifier_catches_sandbox_crashes_and_allows_safe_apps():
    # 1. Unguarded localStorage + confirm() -> MUST fail
    bad_html = """<!DOCTYPE html><html><head><title>bad</title></head><body><script>
      const raw = localStorage.getItem('k');
      function reset() { if (confirm('sure?')) {} }
    </script></body></html>"""
    res_bad = verify_space_app_html(bad_html)
    assert res_bad["ok"] is False
    joined = "\n".join(res_bad["errors"])
    assert "SecurityError" in joined
    assert "confirm()" in joined

    # 2. JS SyntaxError -> MUST fail
    syntax_bad = "<!DOCTYPE html><html><body><script>function broken( {</script></body></html>"
    res_syn = verify_space_app_html(syntax_bad)
    assert res_syn["ok"] is False
    assert any("语法" in e for e in res_syn["errors"])

    # 3. Invalid embedded manifest JSON -> MUST fail
    manifest_bad = """<!DOCTYPE html><html><head>
      <script type="application/json" id="muse-space-manifest">{bad json}</script>
    </head><body>ok</body></html>"""
    assert verify_space_app_html(manifest_bad)["ok"] is False

    # 4. Safe HTML (try/catch localStorage, string literal mentioning confirm()) -> MUST pass
    good_html = """<!DOCTYPE html><html><head><title>ok</title></head><body><div id="app"></div><script>
      let val = null;
      try { val = localStorage.getItem('k'); } catch (e) {}
      const tip = "不要使用 confirm() 弹窗";
      document.getElementById('app').textContent = val || tip;
      if (window.MuseSpace && window.MuseSpace.saveAppState) window.MuseSpace.saveAppState({ ok: true });
    </script></body></html>"""
    res_good = verify_space_app_html(good_html)
    assert res_good["ok"] is True, res_good


async def test_save_and_patch_tools_protect_existing_app(isolated_env):
    sid = _create_space()
    ctx = ToolExecContext(task_id="tsk_p", current_space_id=sid, source_msg_id="msg_p")

    v1 = (
        "<!DOCTYPE html><html><head><title>v1</title></head>"
        "<body><div id='msg'>hello v1</div><script>"
        "let x = 'ok'; try { x = localStorage.getItem('a') || 'ok'; } catch(e) {}"
        "document.getElementById('msg').textContent = x;"
        "</script></body></html>"
    )
    r1 = await execute_tool("save_space_app", {"html": v1, "summary": "初始版本"}, ctx)
    assert r1["ok"] is True
    assert space_app_store.get_space_app(sid)["html"] == v1

    # Attempt broken overwrite via save_space_app -> blocked, original preserved
    broken = "<!DOCTYPE html><html><body><script>localStorage.getItem('boom');</script></body></html>"
    r_block = await execute_tool("save_space_app", {"html": broken}, ctx)
    assert r_block["ok"] is False
    assert r_block.get("verification_failed") is True
    assert space_app_store.get_space_app(sid)["html"] == v1

    # Attempt broken patch via patch_space_app -> blocked, original preserved
    r_bad_patch = await execute_tool(
        "patch_space_app",
        {"edits": [{"target": "let x = 'ok';", "replacement": "let x = confirm('no');"}]},
        ctx,
    )
    assert r_bad_patch["ok"] is False
    assert r_bad_patch.get("verification_failed") is True
    assert space_app_store.get_space_app(sid)["html"] == v1

    # Attempt non-matching target -> returns clean error
    r_miss = await execute_tool(
        "patch_space_app",
        {"edits": [{"target": "DOES_NOT_EXIST", "replacement": "abc"}]},
        ctx,
    )
    assert r_miss["ok"] is False
    assert "未在 app.html 中找到" in r_miss["error"]

    # Valid targeted patch -> succeeds and emits space_app_updated
    ctx.events.clear()
    r_ok = await execute_tool(
        "patch_space_app",
        {
            "edits": [{"target": "hello v1", "replacement": "hello v2 patched"}],
            "summary": "更新文案",
        },
        ctx,
    )
    assert r_ok["ok"] is True
    assert r_ok["applied_edits"] == 1
    assert "hello v2 patched" in space_app_store.get_space_app(sid)["html"]
    assert any(ev == "space_app_updated" for ev, _ in ctx.events)


async def test_ollama_stream_auto_repair_after_verifier_rejection(isolated_env):
    now = config.now_cst_iso()
    sid = _create_space()
    msg_id = new_id("msg")
    task_id = new_id("tsk")
    with get_conn() as conn:
        conn.execute(
            "INSERT INTO messages (id, space_id, task_id, role, content, attachments_json, created_at) VALUES (?, ?, ?, 'user', '生成交互式微应用页面', '[]', ?)",
            (msg_id, sid, task_id, now),
        )
        conn.execute(
            "INSERT INTO tasks (id, space_id, title, kind, status, steps_json, token_total, created_at) VALUES (?, ?, '自修测试', 'chat_agent', 'running', '[]', 0, ?)",
            (task_id, sid, now),
        )

    bad_html = (
        "<!DOCTYPE html><html><head><title>阅读追踪</title></head><body><div id='app'></div>"
        "<script>const d = localStorage.getItem('x'); if (confirm('reset?')) {} "
        "document.getElementById('app').textContent = d || 'empty';</script></body></html>"
    )
    fixed_html = (
        "<!DOCTYPE html><html><head><title>阅读追踪</title></head><body><div id='app'></div>"
        "<script>let d = null; try { d = localStorage.getItem('x'); } catch(e) {} "
        "document.getElementById('app').textContent = d || 'repaired ok';</script></body></html>"
    )

    calls = {"n": 0}
    second_prompt = []

    def mock_ollama(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        body = json.loads(request.content.decode("utf-8"))
        if calls["n"] == 1:
            txt = f"```html\n{bad_html}\n```"
        else:
            second_prompt.append(body["messages"][-1]["content"])
            txt = f"已修复：\n```html\n{fixed_html}\n```"
        chunk = json.dumps({"message": {"role": "assistant", "content": txt}, "done": True}, ensure_ascii=False) + "\n"
        return httpx.Response(200, content=chunk.encode("utf-8"))

    res = await agent_runner.run_agent_task(
        task_id=task_id,
        space_id=sid,
        user_msg_id=msg_id,
        provider_id="prov_ollama",
        transport=httpx.MockTransport(mock_ollama),
    )
    assert res["status"] == "succeeded"
    assert calls["n"] == 2
    assert "SecurityError" in second_prompt[0]
    assert "confirm()" in second_prompt[0]

    saved = space_app_store.get_space_app(sid)
    assert saved["has_app"] is True
    assert "repaired ok" in saved["html"]
    assert "confirm(" not in saved["html"]
    assert any(s["tool"] == "verify_space_app" and s["status"] == "error" for s in res["steps"])
    assert any(s["tool"] == "save_space_app" and s["status"] == "done" for s in res["steps"])
