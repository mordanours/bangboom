from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from app import config
from app.db.database import get_conn, init_db, new_id
from app.main import app
from app.services import agent_runner, context_builder, security, tools
from app.services.tools import TOOL_SPECS, ToolExecContext
from app.services.web_research import SSRFBlockedError


@pytest.fixture()
def isolated_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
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
    return {"Authorization": f"Bearer {resp.json()['access_token']}"}


def test_ensure_data_dirs_creates_all_three_without_overwriting(isolated_env):
    _client, data_dir = isolated_env
    paths = config.get_runtime_paths()
    assert paths["profile_path"] == data_dir / "memory" / "profile.md"
    assert paths["persona_path"] == data_dir / "memory" / "persona.md"
    assert paths["global_memory_path"] == data_dir / "memory" / "memory.md"

    # init_db() already triggered ensure_data_dirs()
    assert paths["profile_path"].is_file()
    assert paths["persona_path"].is_file()
    assert paths["global_memory_path"].is_file()

    assert "个人长期画像" in paths["profile_path"].read_text(encoding="utf-8")
    assert "AI 人设" in paths["persona_path"].read_text(encoding="utf-8")
    assert "全局长期记忆" in paths["global_memory_path"].read_text(encoding="utf-8")

    # Existing edits must NEVER be overwritten on subsequent ensure_data_dirs()
    custom_profile = "# 自定义画像\n- 称呼：阿明"
    custom_persona = "# 自定义人设\n- 风格：极简直答"
    custom_memory = "# 自定义记忆\n- 已确认：使用 Python 3.12"
    paths["profile_path"].write_text(custom_profile, encoding="utf-8")
    paths["persona_path"].write_text(custom_persona, encoding="utf-8")
    paths["global_memory_path"].write_text(custom_memory, encoding="utf-8")

    config.ensure_data_dirs()

    assert paths["profile_path"].read_text(encoding="utf-8") == custom_profile
    assert paths["persona_path"].read_text(encoding="utf-8") == custom_persona
    assert paths["global_memory_path"].read_text(encoding="utf-8") == custom_memory


def test_memory_docs_and_web_fetch_rule_injected_in_main_and_space_prompts(isolated_env):
    _client, _data_dir = isolated_env
    paths = config.get_runtime_paths()
    paths["persona_path"].write_text("# 人设测试\n- 独特人设标记_PERSONA_OK", encoding="utf-8")
    paths["profile_path"].write_text("# 画像测试\n- 独特画像标记_PROFILE_OK", encoding="utf-8")
    paths["global_memory_path"].write_text("# 全局记忆测试\n- 独特记忆标记_GLOBAL_OK", encoding="utf-8")

    # 1. Main prompt
    main_msgs = context_builder.build_agent_messages(space_id=None)
    main_sys = main_msgs[0]["content"]
    assert "独特人设标记_PERSONA_OK" in main_sys
    assert "独特画像标记_PROFILE_OK" in main_sys
    assert "独特记忆标记_GLOBAL_OK" in main_sys
    assert "永久免费无需 API Key" in main_sys
    assert "严禁编造或声称已绕过" in main_sys

    # 2. Space prompt
    now = config.now_cst_iso()
    space_id = new_id("spc")
    with get_conn() as conn:
        conn.execute(
            """
            INSERT INTO spaces (id, slug, name, icon, description, board_json, status, created_at, updated_at)
            VALUES (?, 'mem-test', '记忆测试空间', 'BookOpen', '测试注入', '{}', 'active', ?, ?)
            """,
            (space_id, now, now),
        )
    space_mem = context_builder.get_space_memory_path("mem-test")
    space_mem.parent.mkdir(parents=True, exist_ok=True)
    space_mem.write_text("- 空间专属标记_SPACE_OK\n", encoding="utf-8")

    space_msgs = context_builder.build_agent_messages(space_id=space_id)
    space_sys = space_msgs[0]["content"]
    assert "独特人设标记_PERSONA_OK" in space_sys
    assert "独特画像标记_PROFILE_OK" in space_sys
    assert "独特记忆标记_GLOBAL_OK" in space_sys
    assert "空间专属标记_SPACE_OK" in space_sys
    assert "永久免费无需 API Key" in space_sys
    assert "严禁编造或声称已绕过" in space_sys


def test_ensure_data_dirs_isolates_when_only_memory_dir_monkeypatched(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    mem_dir = tmp_path / "alt_mem"
    monkeypatch.setattr(config, "MEMORY_DIR", mem_dir)
    monkeypatch.setattr(config, "PROFILE_PATH", mem_dir / "profile.md")
    paths = config.get_runtime_paths()
    assert paths["persona_path"] == mem_dir / "persona.md"
    assert paths["global_memory_path"] == mem_dir / "memory.md"
    config.ensure_data_dirs()
    assert (mem_dir / "persona.md").is_file()
    assert (mem_dir / "memory.md").is_file()


async def test_update_profile_or_memory_supports_persona_and_global_memory(isolated_env):
    _client, _data_dir = isolated_env
    spec = next(s for s in TOOL_SPECS if s.name == "update_profile_or_memory")
    assert spec.parameters["properties"]["target"]["enum"] == [
        "profile",
        "persona",
        "global_memory",
        "space_memory",
    ]

    ctx = ToolExecContext(task_id="tsk_mem_test")
    r_persona = await tools.execute_tool(
        "update_profile_or_memory",
        {"target": "persona", "new_bullet": "汇报进度时先给百分比"},
        ctx,
    )
    assert r_persona["ok"] is True
    assert r_persona["target"] == "persona.md"
    assert "- 汇报进度时先给百分比" in config.get_runtime_paths()["persona_path"].read_text(encoding="utf-8")

    r_global = await tools.execute_tool(
        "update_profile_or_memory",
        {"target": "global_memory", "new_bullet": "- 已确认主力机为 Windows"},
        ctx,
    )
    assert r_global["ok"] is True
    assert r_global["target"] == "memory.md"
    assert "- 已确认主力机为 Windows" in config.get_runtime_paths()["global_memory_path"].read_text(encoding="utf-8")

    r_profile = await tools.execute_tool(
        "update_profile_or_memory",
        {"target": "profile", "new_bullet": "喜欢用表格对比选项"},
        ctx,
    )
    assert r_profile["ok"] is True
    assert r_profile["target"] == "profile.md"
    assert "- 喜欢用表格对比选项" in config.get_runtime_paths()["profile_path"].read_text(encoding="utf-8")

    # space_memory without active space stays rejected cleanly
    r_space_err = await tools.execute_tool(
        "update_profile_or_memory",
        {"target": "space_memory", "new_bullet": "should fail outside space"},
        ctx,
    )
    assert r_space_err["ok"] is False


async def test_web_fetch_tool_args_and_error_mapping(isolated_env, monkeypatch: pytest.MonkeyPatch):
    spec = next(s for s in TOOL_SPECS if s.name == "web_fetch")
    assert spec.parameters["required"] == ["url"]
    assert {"url", "max_chars", "offset", "include_links"} <= set(spec.parameters["properties"].keys())
    assert "免费" in spec.description

    captured: dict = {}

    async def fake_ok(**kwargs):
        captured.update(kwargs)
        return {"ok": True, "url": kwargs["url"], "content": "ok", "page_kind": "article"}

    monkeypatch.setattr(tools, "web_fetch", fake_ok)
    ctx = ToolExecContext(task_id="tsk_wf")
    res = await tools.execute_tool(
        "web_fetch",
        {"url": "https://example.com/a", "max_chars": 99999, "offset": 120, "include_links": False},
        ctx,
    )
    assert res["ok"] is True
    assert captured["max_chars"] == 20000
    assert captured["offset"] == 120
    assert captured["include_links"] is False

    async def fake_ssrf(**_kwargs):
        raise SSRFBlockedError("内网地址已拦截: 127.0.0.1")

    monkeypatch.setattr(tools, "web_fetch", fake_ssrf)
    blocked = await tools.execute_tool("web_fetch", {"url": "http://127.0.0.1/admin"}, ctx)
    assert blocked["ok"] is False
    assert blocked["page_kind"] == "blocked"
    assert "127.0.0.1" in blocked["error"]
    assert blocked["hint"]

    async def fake_timeout(**_kwargs):
        raise httpx.ReadTimeout("read timed out")

    monkeypatch.setattr(tools, "web_fetch", fake_timeout)
    timed_out = await tools.execute_tool("web_fetch", {"url": "https://slow.example.com"}, ctx)
    assert timed_out["ok"] is False
    assert timed_out["page_kind"] == "timeout"
    assert "超时" in timed_out["error"]
    assert timed_out["hint"]


def test_settings_api_reads_and_updates_all_three_memory_docs(isolated_env):
    client, data_dir = isolated_env
    headers = _login_headers(client)

    get_res = client.get("/api/settings", headers=headers)
    assert get_res.status_code == 200
    payload = get_res.json()
    assert "profile_md" in payload
    assert "persona_md" in payload
    assert "global_memory_md" in payload
    assert payload["memory_files_dir"] == str(data_dir / "memory")

    new_persona = "# 新人设\n- 冷静客观、多给反例"
    put_p = client.put("/api/settings/persona", headers=headers, json={"content": new_persona})
    assert put_p.status_code == 200
    assert put_p.json() == {"ok": True, "persona_md": new_persona}

    new_memory = "# 新记忆\n- 项目部署在阿里云国内节点"
    put_m = client.put("/api/settings/memory", headers=headers, json={"content": new_memory})
    assert put_m.status_code == 200
    assert put_m.json() == {"ok": True, "global_memory_md": new_memory}

    after = client.get("/api/settings", headers=headers).json()
    assert after["persona_md"] == new_persona
    assert after["global_memory_md"] == new_memory
    assert (data_dir / "memory" / "persona.md").read_text(encoding="utf-8") == new_persona
    assert (data_dir / "memory" / "memory.md").read_text(encoding="utf-8") == new_memory


async def test_lean_ollama_app_mode_prefetches_up_to_two_urls_safely(isolated_env, monkeypatch: pytest.MonkeyPatch):
    now = config.now_cst_iso()
    space_id = new_id("spc")
    msg_id = new_id("msg")
    task_id = new_id("tsk")
    user_prompt = (
        "请参考 https://example.com/one、https://example.com/two "
        "和 https://example.com/three 以及 https://example.com/one 生成一个微应用页面"
    )
    with get_conn() as conn:
        conn.execute(
            """
            INSERT INTO spaces (id, slug, name, icon, description, board_json, status, created_at, updated_at)
            VALUES (?, 'lean-url', '链接参考空间', 'Globe', '测试预抓取', '{}', 'active', ?, ?)
            """,
            (space_id, now, now),
        )
        conn.execute(
            """
            INSERT INTO messages (id, space_id, task_id, role, content, attachments_json, created_at)
            VALUES (?, ?, ?, 'user', ?, '[]', ?)
            """,
            (msg_id, space_id, task_id, user_prompt, now),
        )
        conn.execute(
            """
            INSERT INTO tasks (id, space_id, title, kind, status, steps_json, token_total, created_at)
            VALUES (?, ?, '微应用', 'chat_agent', 'running', '[]', 0, ?)
            """,
            (task_id, space_id, now),
        )

    fetched_calls: list[dict] = []

    async def fake_fetch(url: str, max_chars: int = 8000, transport=None):
        fetched_calls.append({"url": url, "max_chars": max_chars})
        if url.endswith("/one"):
            return {
                "ok": True,
                "url": url,
                "title": "页面一标题",
                "page_kind": "article",
                "content": "这是页面一的核心内容摘录_EXCERPT_ONE。",
            }
        raise SSRFBlockedError("模拟拦截")

    monkeypatch.setattr(agent_runner, "web_fetch", fake_fetch)

    captured_bodies: list[dict] = []

    def mock_ollama(request: httpx.Request) -> httpx.Response:
        captured_bodies.append(json.loads(request.content.decode("utf-8")))
        return httpx.Response(
            200,
            content=(json.dumps({"message": {"role": "assistant", "content": "已收到参考资料。"}, "done": True}) + "\n").encode("utf-8"),
        )

    res = await agent_runner.run_agent_task(
        task_id=task_id,
        space_id=space_id,
        user_msg_id=msg_id,
        provider_id="prov_ollama",
        transport=httpx.MockTransport(mock_ollama),
    )
    assert res["status"] == "succeeded"
    assert fetched_calls == [
        {"url": "https://example.com/one", "max_chars": 2500},
        {"url": "https://example.com/two", "max_chars": 2500},
    ]
    sys_prompt = captured_bodies[0]["messages"][0]["content"]
    assert "页面一标题" in sys_prompt
    assert "EXCERPT_ONE" in sys_prompt
    assert "https://example.com/two" in sys_prompt
    assert "抓取失败" in sys_prompt
    assert "模拟拦截" in sys_prompt
    assert "https://example.com/three" not in sys_prompt
