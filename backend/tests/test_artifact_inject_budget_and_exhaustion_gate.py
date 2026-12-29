from __future__ import annotations

import asyncio
import json
import sys
import tempfile
import types
from pathlib import Path
from typing import Any


def _ensure_imports():
    backend_dir = str(Path(__file__).resolve().parents[1])
    if backend_dir not in sys.path:
        sys.path.insert(0, backend_dir)
    try:
        from app import config
        from app.db import database
        from app.prompts import space_dev_spec
        from app.services import (
            agent_runner,
            artifacts_store,
            context_builder,
            llm_router,
            space_app_store,
            tools,
        )

        return (
            config,
            database,
            space_dev_spec,
            agent_runner,
            artifacts_store,
            context_builder,
            llm_router,
            space_app_store,
            tools,
        )
    except ModuleNotFoundError as exc:
        if exc.name not in {"httpx", "fastapi", "cryptography", "jwt", "pydantic", "croniter", "bs4"}:
            raise

        if "croniter" not in sys.modules:
            cron_stub = types.ModuleType("croniter")
            cron_stub.croniter = object  # type: ignore[attr-defined]
            sys.modules["croniter"] = cron_stub

        if "bs4" not in sys.modules:
            bs4_stub = types.ModuleType("bs4")
            bs4_stub.BeautifulSoup = object  # type: ignore[attr-defined]
            bs4_stub.Tag = object  # type: ignore[attr-defined]
            bs4_stub.UnicodeDammit = object  # type: ignore[attr-defined]
            sys.modules["bs4"] = bs4_stub

        if "httpx" not in sys.modules:
            httpx_stub = types.ModuleType("httpx")
            httpx_stub.AsyncBaseTransport = object  # type: ignore[attr-defined]
            httpx_stub.AsyncClient = object  # type: ignore[attr-defined]
            httpx_stub.Timeout = lambda *a, **kw: None  # type: ignore[attr-defined]

            class _TimeoutException(Exception):
                pass

            class _NetworkError(Exception):
                pass

            class _RemoteProtocolError(Exception):
                pass

            httpx_stub.TimeoutException = _TimeoutException  # type: ignore[attr-defined]
            httpx_stub.NetworkError = _NetworkError  # type: ignore[attr-defined]
            httpx_stub.RemoteProtocolError = _RemoteProtocolError  # type: ignore[attr-defined]
            sys.modules["httpx"] = httpx_stub

        if "app.services.security" not in sys.modules:
            sec_stub = types.ModuleType("app.services.security")
            sec_stub.decrypt_secret = lambda s: s  # type: ignore[attr-defined]
            sec_stub.encrypt_secret = lambda s: s  # type: ignore[attr-defined]
            sec_stub.mask_secret = lambda s: "***" if s else ""  # type: ignore[attr-defined]
            sys.modules["app.services.security"] = sec_stub

        if "app.services.pc_bridge" not in sys.modules:
            pb_stub = types.ModuleType("app.services.pc_bridge")
            pb_stub.get_bridge_status = lambda **kw: {"connected": False}  # type: ignore[attr-defined]
            pb_stub.BridgeOfflineError = RuntimeError  # type: ignore[attr-defined]
            pb_stub.BridgeRPCError = RuntimeError  # type: ignore[attr-defined]
            sys.modules["app.services.pc_bridge"] = pb_stub

        from app import config
        from app.db import database
        from app.prompts import space_dev_spec
        from app.services import (
            agent_runner,
            artifacts_store,
            context_builder,
            llm_router,
            space_app_store,
            tools,
        )

        return (
            config,
            database,
            space_dev_spec,
            agent_runner,
            artifacts_store,
            context_builder,
            llm_router,
            space_app_store,
            tools,
        )


(
    config,
    database,
    space_dev_spec,
    agent_runner,
    artifacts_store,
    context_builder,
    llm_router,
    space_app_store,
    tools,
) = _ensure_imports()


def _setup_isolated_db(tmp_dir: Path) -> dict[str, Any]:
    saved = {
        "DATA_DIR": config.DATA_DIR,
        "DB_DIR": config.DB_DIR,
        "DB_PATH": config.DB_PATH,
        "MEMORY_DIR": config.MEMORY_DIR,
        "PROFILE_PATH": config.PROFILE_PATH,
        "PERSONA_PATH": config.PERSONA_PATH,
        "GLOBAL_MEMORY_PATH": config.GLOBAL_MEMORY_PATH,
        "FILES_DIR": config.FILES_DIR,
        "GENERAL_FILES_DIR": config.GENERAL_FILES_DIR,
        "SPACES_FILES_DIR": config.SPACES_FILES_DIR,
    }
    data_dir = tmp_dir / "data"
    config.DATA_DIR = data_dir
    config.DB_DIR = data_dir / "db"
    config.DB_PATH = data_dir / "db" / "muse.sqlite"
    config.MEMORY_DIR = data_dir / "memory"
    config.PROFILE_PATH = data_dir / "memory" / "profile.md"
    config.PERSONA_PATH = data_dir / "memory" / "persona.md"
    config.GLOBAL_MEMORY_PATH = data_dir / "memory" / "memory.md"
    config.FILES_DIR = data_dir / "files"
    config.GENERAL_FILES_DIR = data_dir / "files" / "general"
    config.SPACES_FILES_DIR = data_dir / "files" / "spaces"
    database.init_db()
    return saved


def _restore_db(saved: dict[str, Any]) -> None:
    for k, v in saved.items():
        setattr(config, k, v)


def _create_space(name: str = "习思想复习空间", slug_prefix: str = "quiz", user_id: str = "usr_admin") -> str:
    now = config.now_cst_iso()
    sid = database.new_id("spc")
    with database.get_conn() as conn:
        conn.execute(
            """
            INSERT INTO spaces (id, user_id, slug, name, icon, description, board_json, status, created_at, updated_at)
            VALUES (?, ?, ?, ?, 'BookOpen', '刷题微应用', '{}', 'active', ?, ?)
            """,
            (sid, user_id, f"{slug_prefix}-{sid}", name, now, now),
        )
    return sid


def _base_quiz_app_html() -> str:
    return (
        "<!DOCTYPE html>\n"
        "<html lang=\"zh-CN\">\n"
        "<head><meta charset=\"UTF-8\"><title>刷题微应用</title></head>\n"
        "<body>\n"
        "  <main id=\"app\">\n"
        "    <div id=\"quiz-stats\">0</div>\n"
        "    <!-- EXTRA_SECTION_ANCHOR -->\n"
        "    <pre id=\"notes-box\">/*__NOTES_HTML__*/</pre>\n"
        "    <div class=\"dup\">DUP_TOKEN</div>\n"
        "    <div class=\"dup\">DUP_TOKEN</div>\n"
        "  </main>\n"
        "  <script>\n"
        "    const RAW_MARKDOWN_BANK = \"__RAW_MD_PLACEHOLDER__\";\n"
        "    const STRUCTURED_BANK = /*__JSON_BANK__*/[];\n"
        "    function render() {\n"
        "      const el = document.getElementById('quiz-stats');\n"
        "      if (el) el.textContent = String(RAW_MARKDOWN_BANK.length + STRUCTURED_BANK.length);\n"
        "    }\n"
        "    render();\n"
        "  </script>\n"
        "</body>\n"
        "</html>\n"
    )


def test_inject_artifact_tool_spec_and_compact_spec():
    spec = next(t for t in tools.TOOL_SPECS if t.name == "inject_artifact_into_space_app")
    assert spec.permission_level == "L1"
    assert spec.category == "空间"
    assert "优先用本工具" in spec.description
    assert "patch_space_app" in spec.description
    props = spec.parameters["properties"]
    assert {"space_id", "artifact_id", "artifact_title", "target", "anchor", "position", "format"}.issubset(
        props.keys()
    )

    compact_spec = space_dev_spec.get_space_dev_spec_compact()
    assert "inject_artifact_into_space_app" in compact_spec
    assert "inject_artifact_into_space_app" in agent_runner.PERSISTENCE_TOOL_NAMES
    assert "inject_artifact_into_space_app" in agent_runner.COMPLETION_GATE_RETRY_PROMPT
    assert "只读探索预算" in agent_runner.COMPLETION_GATE_RETRY_PROMPT


def test_inject_artifact_success_errors_and_permissions():
    async def _run():
        with tempfile.TemporaryDirectory() as td:
            saved = _setup_isolated_db(Path(td))
            try:
                sid = _create_space()
                space_app_store.save_space_app(sid, _base_quiz_app_html(), verify=False)

                # Create a 55KB+ Markdown question bank artifact (including tricky </script> & quotes)
                big_md = "\n".join(
                    f"## 第 {i} 题\n题干：包含 \"双引号\" 与 </script> 的测试题目内容。" + ("考点" * 35)
                    for i in range(1, 540)
                )
                assert len(big_md) > 53_000
                md_art = artifacts_store.create_markdown_artifact(
                    title="习思想536题完整题库",
                    content_md=big_md,
                    space_id=sid,
                    user_id="usr_admin",
                )

                # Create a JSON artifact
                json_items = [{"id": i, "q": f"第{i}题", "a": "A"} for i in range(1, 21)]
                json_art = artifacts_store.save_file_artifact(
                    filename="quiz_structured.json",
                    data=json.dumps(json_items, ensure_ascii=False).encode("utf-8"),
                    title="结构化题库JSON",
                    space_id=sid,
                    user_id="usr_admin",
                )

                # Create a small note with HTML chars
                html_note_art = artifacts_store.create_markdown_artifact(
                    title="注意事项说明",
                    content_md="<script>alert('x')</script> & 注意要点",
                    space_id=sid,
                    user_id="usr_admin",
                )

                # Create two ambiguous-title artifacts
                artifacts_store.create_markdown_artifact(
                    title="重名题库A",
                    content_md="a",
                    space_id=sid,
                    user_id="usr_admin",
                )
                artifacts_store.create_markdown_artifact(
                    title="重名题库B",
                    content_md="b",
                    space_id=sid,
                    user_id="usr_admin",
                )

                # Create another user's artifact to verify ownership isolation
                now = config.now_cst_iso()
                with database.get_conn() as conn:
                    conn.execute(
                        "INSERT INTO users (id, username, display_name, password_hash, role, enabled, created_at, updated_at) "
                        "VALUES ('usr_other1', 'other1', 'Other', 'hash', 'user', 1, ?, ?)",
                        (now, now),
                    )
                database.provision_user_defaults("usr_other1")
                other_art = artifacts_store.create_markdown_artifact(
                    title="他人私密文档",
                    content_md="secret",
                    space_id=None,
                    user_id="usr_other1",
                )

                ctx = tools.ToolExecContext(task_id="tsk_inj", current_space_id=sid)
                with config.user_scope("usr_admin"):
                    # 1. Success: inject 55KB+ Markdown as json_string replacing exact placeholder
                    r_md = await tools.execute_tool(
                        "inject_artifact_into_space_app",
                        {
                            "artifact_id": md_art["id"],
                            "target": '"__RAW_MD_PLACEHOLDER__"',
                            "format": "json_string",
                            "summary": "注入 536 题完整 Markdown 题库",
                        },
                        ctx,
                    )
                    assert r_md["ok"] is True, r_md
                    assert r_md["artifact_id"] == md_art["id"]
                    assert r_md["mode"] == "replace_target"
                    assert r_md["placeholder_removed"] is True
                    assert r_md["before_chars"] < 1500
                    assert r_md["after_chars"] > 53_000
                    assert r_md["artifact_chars"] == len(big_md)
                    saved_html = space_app_store.get_space_app(sid)["html"]
                    assert '"__RAW_MD_PLACEHOLDER__"' not in saved_html
                    assert "第 539 题" in saved_html
                    assert "<\\/script>" in saved_html  # safely escaped for inline <script>
                    assert any(ev == "space_app_updated" for ev, _ in ctx.events)

                    # 2. Success: inject JSON via artifact_title + format=json_raw
                    r_json = await tools.execute_tool(
                        "inject_artifact_into_space_app",
                        {
                            "artifact_title": "结构化题库JSON",
                            "target": "/*__JSON_BANK__*/[]",
                            "format": "json_raw",
                        },
                        ctx,
                    )
                    assert r_json["ok"] is True, r_json
                    assert r_json["artifact_id"] == json_art["id"]
                    assert r_json["placeholder_removed"] is True
                    saved_html2 = space_app_store.get_space_app(sid)["html"]
                    assert "/*__JSON_BANK__*/[]" not in saved_html2
                    assert '"第20题"' in saved_html2

                    # 3. Success: inject via anchor + position=after with html_escaped
                    r_anchor = await tools.execute_tool(
                        "inject_artifact_into_space_app",
                        {
                            "artifact_id": html_note_art["id"],
                            "anchor": "<!-- EXTRA_SECTION_ANCHOR -->",
                            "position": "after",
                            "format": "html_escaped",
                        },
                        ctx,
                    )
                    assert r_anchor["ok"] is True, r_anchor
                    assert r_anchor["mode"] == "insert_after"
                    assert r_anchor["anchor_preserved"] is True
                    saved_html3 = space_app_store.get_space_app(sid)["html"]
                    assert "<!-- EXTRA_SECTION_ANCHOR -->&lt;script&gt;alert('x')&lt;/script&gt; &amp; 注意要点" in saved_html3

                    # 4. Error: placeholder matches 0 times -> clear error + search guidance
                    before_err = space_app_store.get_space_app(sid)["html"]
                    r_zero = await tools.execute_tool(
                        "inject_artifact_into_space_app",
                        {
                            "artifact_id": html_note_art["id"],
                            "target": "__NO_SUCH_PLACEHOLDER__",
                        },
                        ctx,
                    )
                    assert r_zero["ok"] is False
                    assert "命中 0 次" in r_zero["error"]
                    assert "read_space_app(search=" in r_zero["error"]
                    assert space_app_store.get_space_app(sid)["html"] == before_err

                    # 5. Error: placeholder matches multiple times (2 times) -> clear error + search guidance
                    r_multi = await tools.execute_tool(
                        "inject_artifact_into_space_app",
                        {
                            "artifact_id": html_note_art["id"],
                            "target": "DUP_TOKEN",
                        },
                        ctx,
                    )
                    assert r_multi["ok"] is False
                    assert "命中 2 次" in r_multi["error"]
                    assert "read_space_app(search=" in r_multi["error"]
                    assert space_app_store.get_space_app(sid)["html"] == before_err

                    # 6. Error: ambiguous artifact_title lists candidates
                    r_ambig = await tools.execute_tool(
                        "inject_artifact_into_space_app",
                        {
                            "artifact_title": "重名题库",
                            "target": "/*__NOTES_HTML__*/",
                        },
                        ctx,
                    )
                    assert r_ambig["ok"] is False
                    assert "歧义" in r_ambig["error"]
                    assert "重名题库A" in r_ambig["error"]
                    assert "重名题库B" in r_ambig["error"]

                    # 7. Error: artifact does not exist or belongs to another user
                    r_missing = await tools.execute_tool(
                        "inject_artifact_into_space_app",
                        {
                            "artifact_id": "art_nonexistent99",
                            "target": "/*__NOTES_HTML__*/",
                        },
                        ctx,
                    )
                    assert r_missing["ok"] is False
                    assert "不存在" in r_missing["error"]

                    r_other = await tools.execute_tool(
                        "inject_artifact_into_space_app",
                        {
                            "artifact_id": other_art["id"],
                            "target": "/*__NOTES_HTML__*/",
                        },
                        ctx,
                    )
                    assert r_other["ok"] is False
                    assert "不存在或无权访问" in r_other["error"]

                    # 8. Error: oversized injection (> 1MB) rejected cleanly
                    huge_art = artifacts_store.create_markdown_artifact(
                        title="超大文档",
                        content_md="A" * 980_000,
                        space_id=sid,
                        user_id="usr_admin",
                    )
                    r_huge = await tools.execute_tool(
                        "inject_artifact_into_space_app",
                        {
                            "artifact_id": huge_art["id"],
                            "target": "/*__NOTES_HTML__*/",
                        },
                        ctx,
                    )
                    assert r_huge["ok"] is False
                    assert "1MB" in r_huge["error"]
                    assert space_app_store.get_space_app(sid)["html"] == before_err
            finally:
                _restore_db(saved)

    asyncio.run(_run())


def test_readonly_exploration_budget_soft_hard_and_reset_on_write():
    async def _run():
        with tempfile.TemporaryDirectory() as td:
            saved = _setup_isolated_db(Path(td))
            orig_stream = agent_runner.stream_turn
            orig_load = agent_runner.load_provider
            orig_exec = agent_runner.execute_tool
            try:
                now = config.now_cst_iso()
                sid = _create_space("预算测试空间", "budget")
                space_app_store.save_space_app(sid, _base_quiz_app_html(), verify=False)
                art = artifacts_store.create_markdown_artifact(
                    title="习思想考题",
                    content_md="# 题库\n第1题：测试题",
                    space_id=sid,
                    user_id="usr_admin",
                )

                # --- Scenario 1: Persistence-expected task hits soft limit (10), hard limit (16), then injects & resets ---
                msg1 = database.new_id("msg")
                task1 = database.new_id("tsk")
                with database.get_conn() as conn:
                    conn.execute(
                        "INSERT INTO messages (id, space_id, task_id, role, content, attachments_json, created_at) "
                        "VALUES (?, ?, ?, 'user', '把习思想考题接入刷题视图', '[]', ?)",
                        (msg1, sid, task1, now),
                    )
                    conn.execute(
                        "INSERT INTO tasks (id, space_id, title, kind, status, steps_json, created_at) "
                        "VALUES (?, ?, '只读预算测试', 'chat_agent', 'running', '[]', ?)",
                        (task1, sid, now),
                    )

                real_read_execs = 0

                async def spy_exec(name: str, args: dict[str, Any], ctx: tools.ToolExecContext):
                    nonlocal real_read_execs
                    if name == "read_space_app":
                        real_read_execs += 1
                    return await orig_exec(name, args, ctx)

                agent_runner.execute_tool = spy_exec
                agent_runner.load_provider = lambda *_a, **_kw: {
                    "id": "prov_deepseek",
                    "protocol": "openai",
                    "strong_model": "fake-strong",
                    "fast_model": "fake-fast",
                }

                captured_tool_msgs: dict[str, dict[str, Any]] = {}
                turn = 0

                async def fake_stream_budget(**kwargs):
                    nonlocal turn
                    turn += 1
                    for m in kwargs["messages"]:
                        if m.get("role") == "tool" and m["tool_call_id"] not in captured_tool_msgs:
                            captured_tool_msgs[m["tool_call_id"]] = json.loads(m["content"])

                    # Turns 1..16: 16 distinct read_space_app calls (different search terms to avoid duplicate breaker)
                    #   - Calls 1..9: no soft warning
                    #   - Calls 10..15: soft warning attached!
                    #   - Call 16: HARD BLOCKED before execute_tool!
                    if 1 <= turn <= 16:
                        return llm_router.LLMResponse(
                            content="",
                            tool_calls=[
                                llm_router.ToolCallItem(
                                    id=f"tc_ro_{turn}",
                                    name="read_space_app",
                                    arguments={"search": f"token_{turn}"},
                                )
                            ],
                            input_tokens=40,
                            output_tokens=15,
                            model="fake-strong",
                            provider_id="prov_deepseek",
                        )
                    # Turn 17: heed hard block and call inject_artifact_into_space_app -> resets counter to 0!
                    if turn == 17:
                        return llm_router.LLMResponse(
                            content="",
                            tool_calls=[
                                llm_router.ToolCallItem(
                                    id="tc_inject_ok",
                                    name="inject_artifact_into_space_app",
                                    arguments={
                                        "artifact_id": art["id"],
                                        "target": '"__RAW_MD_PLACEHOLDER__"',
                                        "format": "json_string",
                                        "summary": "接入习思想考题",
                                    },
                                )
                            ],
                            input_tokens=50,
                            output_tokens=20,
                            model="fake-strong",
                            provider_id="prov_deepseek",
                        )
                    # Turn 18: verification read after write -> allowed cleanly with NO warning and NO block!
                    if turn == 18:
                        return llm_router.LLMResponse(
                            content="",
                            tool_calls=[
                                llm_router.ToolCallItem(
                                    id="tc_ro_after_write",
                                    name="read_space_app",
                                    arguments={"search": "RAW_MARKDOWN_BANK"},
                                )
                            ],
                            input_tokens=40,
                            output_tokens=15,
                            model="fake-strong",
                            provider_id="prov_deepseek",
                        )
                    return llm_router.LLMResponse(
                        content="已通过服务端注入完成习思想考题接入。",
                        tool_calls=[],
                        input_tokens=40,
                        output_tokens=20,
                        model="fake-strong",
                        provider_id="prov_deepseek",
                    )

                agent_runner.stream_turn = fake_stream_budget
                res1 = await agent_runner.run_agent_task(
                    task_id=task1,
                    space_id=sid,
                    user_msg_id=msg1,
                    provider_id="prov_deepseek",
                    transport=object(),  # type: ignore[arg-type]
                )
                assert res1["status"] == "succeeded"

                # Calls 1..9 have NO exploration_budget_warning
                for i in range(1, agent_runner.READ_ONLY_EXPLORATION_SOFT_LIMIT):
                    assert "exploration_budget_warning" not in captured_tool_msgs[f"tc_ro_{i}"]

                # Call 10 (soft limit) HAS exploration_budget_warning mentioning inject_artifact_into_space_app
                msg10 = captured_tool_msgs["tc_ro_10"]
                assert msg10["ok"] is True
                assert msg10["consecutive_readonly_calls"] == 10
                assert "exploration_budget_warning" in msg10
                assert "inject_artifact_into_space_app" in msg10["exploration_budget_warning"]

                # Call 16 (hard limit) was BLOCKED without executing read_space_app
                msg16 = captured_tool_msgs["tc_ro_16"]
                assert msg16["ok"] is False
                assert msg16["exploration_budget_exceeded"] is True
                assert msg16["hard_limit"] == agent_runner.READ_ONLY_EXPLORATION_HARD_LIMIT
                assert "inject_artifact_into_space_app" in msg16["error"]

                # Injection succeeded and reset counter -> Turn 18 read has NO warning and NO block
                assert captured_tool_msgs["tc_inject_ok"]["ok"] is True
                post_write = captured_tool_msgs["tc_ro_after_write"]
                assert post_write["ok"] is True
                assert post_write.get("exploration_budget_exceeded") is not True
                assert "exploration_budget_warning" not in post_write
                # Real read executions: 15 (calls 1..15) + 1 (post-write call 18) = 16 (call 16 skipped!)
                assert real_read_execs == 16
            finally:
                agent_runner.stream_turn = orig_stream
                agent_runner.load_provider = orig_load
                agent_runner.execute_tool = orig_exec
                _restore_db(saved)

    asyncio.run(_run())


def test_step_exhaustion_completion_gate_and_pure_qa_unharmed():
    async def _run():
        with tempfile.TemporaryDirectory() as td:
            saved = _setup_isolated_db(Path(td))
            orig_stream = agent_runner.stream_turn
            orig_load = agent_runner.load_provider
            try:
                now = config.now_cst_iso()
                sid = _create_space("步数耗尽门禁空间", "exhaust")
                space_app_store.save_space_app(sid, _base_quiz_app_html(), verify=False)
                database.set_setting("max_tool_steps", "2")

                agent_runner.load_provider = lambda *_a, **_kw: {
                    "id": "prov_deepseek",
                    "protocol": "openai",
                    "strong_model": "fake-strong",
                    "fast_model": "fake-fast",
                }

                # --- Case A: Persistence-expected task exhausts steps (2+2+2=6) with 0 writes -> MUST fail ---
                msg_a = database.new_id("msg")
                task_a = database.new_id("tsk")
                with database.get_conn() as conn:
                    conn.execute(
                        "INSERT INTO messages (id, space_id, task_id, role, content, attachments_json, created_at) "
                        "VALUES (?, ?, ?, 'user', '把习思想考题接入刷题视图', '[]', ?)",
                        (msg_a, sid, task_a, now),
                    )
                    conn.execute(
                        "INSERT INTO tasks (id, space_id, title, kind, status, steps_json, created_at) "
                        "VALUES (?, ?, '步数耗尽未落盘', 'chat_agent', 'running', '[]', ?)",
                        (task_a, sid, now),
                    )

                calls_a = 0
                saw_inject_hint_in_cont = False

                async def fake_stream_exhaust(**kwargs):
                    nonlocal calls_a, saw_inject_hint_in_cont
                    calls_a += 1
                    sys_blob = "\n".join(
                        str(m.get("content") or "") for m in kwargs["messages"] if m.get("role") == "system"
                    )
                    if "inject_artifact_into_space_app" in sys_blob and "只读探索预算" in sys_blob:
                        saw_inject_hint_in_cont = True
                    if kwargs.get("tools") is not None:
                        return llm_router.LLMResponse(
                            content="",
                            tool_calls=[
                                llm_router.ToolCallItem(
                                    id=f"tc_ex_{calls_a}",
                                    name="read_space_app",
                                    arguments={"search": f"sym_{calls_a}"},
                                )
                            ],
                            input_tokens=40,
                            output_tokens=15,
                            model="fake-strong",
                            provider_id="prov_deepseek",
                        )
                    return llm_router.LLMResponse(
                        content="本轮步数已达上限，以上是已定位的代码位置。",
                        tool_calls=[],
                        input_tokens=50,
                        output_tokens=20,
                        model="fake-strong",
                        provider_id="prov_deepseek",
                    )

                agent_runner.stream_turn = fake_stream_exhaust
                res_a = await agent_runner.run_agent_task(
                    task_id=task_a,
                    space_id=sid,
                    user_msg_id=msg_a,
                    provider_id="prov_deepseek",
                    transport=object(),  # type: ignore[arg-type]
                )
                assert res_a["status"] == "failed"
                assert res_a["error"] == "未完成落盘：步数耗尽仍未写入"
                assert "未完成落盘" in res_a["message"]["content"]
                assert saw_inject_hint_in_cont is True

                with database.get_conn() as conn:
                    row_a = conn.execute(
                        "SELECT status, error_text, finished_at FROM tasks WHERE id = ?",
                        (task_a,),
                    ).fetchone()
                assert row_a["status"] == "failed"
                assert row_a["error_text"] == "未完成落盘：步数耗尽仍未写入"
                assert row_a["finished_at"] is not None

                bus_a = agent_runner.get_or_create_bus(task_a)
                ev_names_a = [ev for ev, _ in bus_a.history]
                assert "error" in ev_names_a
                assert "done" not in ev_names_a

                # --- Case B: Pure Q&A / research task doing 18 read-only searches -> NO budget block & succeeds ---
                database.set_setting("max_tool_steps", "25")
                msg_b = database.new_id("msg")
                task_b = database.new_id("tsk")
                with database.get_conn() as conn:
                    conn.execute(
                        "INSERT INTO messages (id, space_id, task_id, role, content, attachments_json, created_at) "
                        "VALUES (?, NULL, ?, 'user', '帮我深度调研并对比常见本地大模型推理引擎的优缺点', '[]', ?)",
                        (msg_b, task_b, now),
                    )
                    conn.execute(
                        "INSERT INTO tasks (id, space_id, title, kind, status, steps_json, created_at) "
                        "VALUES (?, NULL, '纯调研问答不误伤', 'chat_agent', 'running', '[]', ?)",
                        (task_b, now),
                    )

                qa_tool_msgs: list[dict[str, Any]] = []
                calls_b = 0

                async def fake_stream_qa(**kwargs):
                    nonlocal calls_b
                    calls_b += 1
                    for m in kwargs["messages"]:
                        if m.get("role") == "tool" and m["tool_call_id"] not in {
                            x["id"] for x in qa_tool_msgs
                        }:
                            qa_tool_msgs.append({"id": m["tool_call_id"], "payload": json.loads(m["content"])})
                    if calls_b <= 18:
                        return llm_router.LLMResponse(
                            content="",
                            tool_calls=[
                                llm_router.ToolCallItem(
                                    id=f"tc_qa_{calls_b}",
                                    name="memory_search",
                                    arguments={"query": f"推理引擎对比_{calls_b}"},
                                )
                            ],
                            input_tokens=30,
                            output_tokens=12,
                            model="fake-strong",
                            provider_id="prov_deepseek",
                        )
                    return llm_router.LLMResponse(
                        content="综合 18 次检索结果，llama.cpp 与 vLLM 的主要差异如下。",
                        tool_calls=[],
                        input_tokens=40,
                        output_tokens=25,
                        model="fake-strong",
                        provider_id="prov_deepseek",
                    )

                agent_runner.stream_turn = fake_stream_qa
                res_b = await agent_runner.run_agent_task(
                    task_id=task_b,
                    space_id=None,
                    user_msg_id=msg_b,
                    provider_id="prov_deepseek",
                    transport=object(),  # type: ignore[arg-type]
                )
                assert res_b["status"] == "succeeded"
                assert len(qa_tool_msgs) == 18
                assert all("exploration_budget_warning" not in item["payload"] for item in qa_tool_msgs)
                assert all(item["payload"].get("exploration_budget_exceeded") is not True for item in qa_tool_msgs)
            finally:
                agent_runner.stream_turn = orig_stream
                agent_runner.load_provider = orig_load
                _restore_db(saved)

    asyncio.run(_run())


if __name__ == "__main__":
    tests = [
        test_inject_artifact_tool_spec_and_compact_spec,
        test_inject_artifact_success_errors_and_permissions,
        test_readonly_exploration_budget_soft_hard_and_reset_on_write,
        test_step_exhaustion_completion_gate_and_pure_qa_unharmed,
    ]
    for fn in tests:
        fn()
        print(f"PASS: {fn.__name__}")
    print(f"All {len(tests)} tests passed.")
