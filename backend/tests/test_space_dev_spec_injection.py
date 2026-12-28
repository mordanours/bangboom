from __future__ import annotations

import re
from pathlib import Path

import pytest

from app import config
from app.db.database import get_conn, init_db, new_id
from app.prompts.space_dev_spec import (
    get_space_dev_spec_compact,
    get_space_dev_spec_lean,
    is_space_app_intent,
)
from app.services import agent_runner, context_builder, space_app_store, space_package
from app.services.tools import TOOL_SPECS, ToolExecContext, execute_tool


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
    init_db()
    return data_dir


def _create_space() -> str:
    now = config.now_cst_iso()
    sid = new_id("spc")
    with get_conn() as conn:
        conn.execute(
            """
            INSERT INTO spaces (id, slug, name, icon, description, board_json, status, created_at, updated_at)
            VALUES (?, ?, '期末复习空间', 'BookOpen', '高数与线代复习', '{}', 'active', ?, ?)
            """,
            (sid, f"exam-{sid}", now, now),
        )
    return sid


def test_compact_spec_size_and_mandatory_constraints():
    spec = get_space_dev_spec_compact()
    cjk_count = len(re.findall(r"[\u4e00-\u9fff]", spec))
    assert 300 <= cjk_count <= 3000

    for phrase in (
        "首屏",
        "内联 `<style>` 置顶",
        "禁阻塞外部 CSS",
        "3 秒降级",
        "20%",
        "横向溢出",
        "#faf9f5",
        "#f5f4ed",
        "#141413",
        "#dedcd1",
        "/oil-texture.jpg",
        "#f6e2b3",
        "#fdf3d8",
        "mini-muse-space-v1",
        "MuseSpace",
        "localStorage",
        "try/catch",
        "alert()",
        "交付必检",
    ):
        assert phrase in spec, f"精简规范缺少关键约束: {phrase}"


def test_space_app_intent_detection_precision():
    # Positive cases
    assert is_space_app_intent("请为当前空间生成专属交互式微应用页面（save_space_app）", in_space=True)
    assert is_space_app_intent("帮我修改 app.html，修复移动端横向溢出问题", in_space=True)
    assert is_space_app_intent("优化一下这个空间的排版和顶部导航栏高度", in_space=True)
    assert is_space_app_intent("帮我给期末复习空间做一个刷题网页", in_space=False)

    # Negative cases (ordinary chat should NOT inject spec)
    assert not is_space_app_intent("帮我加一条明天早上9点的提醒", in_space=True)
    assert not is_space_app_intent("总结一下这篇论文的核心结论", in_space=True)
    assert not is_space_app_intent("今天天气怎么样", in_space=False)
    assert not is_space_app_intent("把买牛奶加到待办里", in_space=True)


def test_build_agent_messages_injects_spec_only_on_space_app_intent(isolated_env):
    sid = _create_space()

    # 1. Ordinary chat in main thread & in space -> NO compact spec injected
    main_normal = context_builder.build_agent_messages(space_id=None, query_text="今天帮我安排一下日程")
    space_normal = context_builder.build_agent_messages(space_id=sid, query_text="帮我加一条明天早上9点的提醒")
    for msgs in (main_normal, space_normal):
        sys_text = "\n".join(m["content"] for m in msgs if m.get("role") == "system")
        assert "BangBoom 空间微应用开发规范（精简强制版）" not in sys_text

    # 2. Space micro-app generation/modification -> compact spec injected as leading system message
    space_gen = context_builder.build_agent_messages(
        space_id=sid,
        query_text="请为当前空间生成一个专属的交互式微应用页面（app.html）",
    )
    sys_msgs = [m["content"] for m in space_gen if m.get("role") == "system"]
    assert len(sys_msgs) >= 2
    injected = sys_msgs[1]
    assert "BangBoom 空间微应用开发规范（精简强制版）" in injected
    assert "首屏" in injected
    assert "横向溢出" in injected


def test_lean_ollama_prompt_and_tool_descriptions_and_external_template(isolated_env):
    sid = _create_space()

    # 1. Lean Ollama prompt includes key rules while staying < 1200 chars
    lean_msgs = agent_runner._build_lean_ollama_app_messages(sid, "生成微应用")
    lean_sys = lean_msgs[0]["content"]
    assert "首屏" in lean_sys
    assert "横向溢出" in lean_sys
    assert "20%" in lean_sys
    assert len(lean_sys) < 1200, f"Lean Ollama prompt too long: {len(lean_sys)}"
    assert len(get_space_dev_spec_lean()) < 900

    # 2. save_space_app tool description stays concise while referencing key guardrails
    save_spec = next(t for t in TOOL_SPECS if t.name == "save_space_app")
    assert "首屏" in save_spec.description
    assert "横向溢出" in save_spec.description
    assert len(save_spec.description) < 300

    # 3. External AI import template includes compact spec
    tpl = space_package.build_external_ai_prompt_template("每日单词打卡")
    assert "首屏" in tpl
    assert "横向溢出" in tpl
    assert "muse-space-manifest" in tpl
    assert "每日单词打卡" in tpl


async def test_read_space_app_returns_compact_spec_once_as_fallback(isolated_env):
    sid = _create_space()
    space_app_store.save_space_app(
        sid,
        "<!DOCTYPE html><html><head><title>v1</title></head><body><div>hi</div></body></html>",
    )

    # Fallback: when system prompt did not inject spec, first read_space_app attaches it once
    ctx_fallback = ToolExecContext(task_id="tsk_fb", current_space_id=sid)
    r1 = await execute_tool("read_space_app", {}, ctx_fallback)
    assert r1["ok"] is True
    assert "dev_spec_compact" in r1
    assert "首屏" in r1["dev_spec_compact"]
    assert "横向溢出" in r1["dev_spec_compact"]
    assert ctx_fallback.space_dev_spec_injected is True

    # Second read_space_app in same task does not repeat spec
    r2 = await execute_tool("read_space_app", {}, ctx_fallback)
    assert r2["ok"] is True
    assert "dev_spec_compact" not in r2

    # When already injected via system prompt, read_space_app skips attaching duplicate spec
    ctx_pre = ToolExecContext(task_id="tsk_pre", current_space_id=sid, space_dev_spec_injected=True)
    r3 = await execute_tool("read_space_app", {}, ctx_pre)
    assert r3["ok"] is True
    assert "dev_spec_compact" not in r3
