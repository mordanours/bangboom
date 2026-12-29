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
        from app.services import agent_runner, context_builder, llm_router, space_app_store, tools

        return config, database, agent_runner, context_builder, llm_router, space_app_store, tools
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
        from app.services import agent_runner, context_builder, llm_router, space_app_store, tools

        return config, database, agent_runner, context_builder, llm_router, space_app_store, tools


config, database, agent_runner, context_builder, llm_router, space_app_store, tools = _ensure_imports()


def _setup_isolated_db(tmp_dir: Path) -> dict[str, Any]:
    saved = {
        "DATA_DIR": config.DATA_DIR,
        "DB_DIR": config.DB_DIR,
        "DB_PATH": config.DB_PATH,
        "MEMORY_DIR": config.MEMORY_DIR,
        "PROFILE_PATH": config.PROFILE_PATH,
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
    config.FILES_DIR = data_dir / "files"
    config.GENERAL_FILES_DIR = data_dir / "files" / "general"
    config.SPACES_FILES_DIR = data_dir / "files" / "spaces"
    database.init_db()
    return saved


def _restore_db(saved: dict[str, Any]) -> None:
    for k, v in saved.items():
        setattr(config, k, v)


def _create_space(name: str = "期末复习空间", slug_prefix: str = "exam") -> str:
    now = config.now_cst_iso()
    sid = database.new_id("spc")
    with database.get_conn() as conn:
        conn.execute(
            """
            INSERT INTO spaces (id, slug, name, icon, description, board_json, status, created_at, updated_at)
            VALUES (?, ?, ?, 'BookOpen', '期末刷题微应用', '{}', 'active', ?, ?)
            """,
            (sid, f"{slug_prefix}-{sid}", name, now, now),
        )
    return sid


def _build_large_quiz_app_html(extra_items: int = 240) -> str:
    repeated_divs = "\n".join(
        f'    <div id="chapter-card-{i}" class="card">第 {i} 章复习笔记与核心知识点内容填充' + ("示例" * 240) + "</div>"
        for i in range(1, extra_items + 1)
    )
    return (
        "<!DOCTYPE html>\n"
        "<html lang=\"zh-CN\">\n"
        "<head>\n"
        "  <meta charset=\"UTF-8\" />\n"
        "  <title>期末复习微应用</title>\n"
        "  <style>\n"
        "    body { background: #faf9f5; color: #141413; }\n"
        "  </style>\n"
        "</head>\n"
        "<body>\n"
        "  <main id=\"app-root\">\n"
        "    <h1>期末复习与刷题工作台</h1>\n"
        "    <section id=\"quiz-view\">\n"
        "      <h2>刷题视图</h2>\n"
        "      <div id=\"quiz-container\"></div>\n"
        "    </section>\n"
        f"{repeated_divs}\n"
        "  </main>\n"
        "  <script>\n"
        "    const QUESTION_BANK = [{ id: 1, stem: '示例题干', answer: 'A' }];\n"
        "    function renderQuiz(list) {\n"
        "      const box = document.getElementById('quiz-container');\n"
        "      if (box) box.textContent = '共 ' + list.length + ' 题';\n"
        "    }\n"
        "    const handleSubmitAnswer = (idx) => { return idx; };\n"
        "    renderQuiz(QUESTION_BANK);\n"
        "  </script>\n"
        "</body>\n"
        "</html>\n"
    )


def test_read_space_app_search_offset_index_and_dev_spec():
    async def _run():
        with tempfile.TemporaryDirectory() as td:
            saved = _setup_isolated_db(Path(td))
            try:
                # 1. ToolSpec schema & guidance check
                spec = next(t for t in tools.TOOL_SPECS if t.name == "read_space_app")
                props = spec.parameters["properties"]
                assert {"space_id", "search", "offset", "limit"}.issubset(props.keys())
                assert "search" in spec.description
                assert "offset" in spec.description
                assert "patch_space_app" in spec.description
                assert "target" in spec.description

                sid_small = _create_space("小文件空间", "small")
                small_html = (
                    "<!DOCTYPE html><html><head><title>Small</title></head>"
                    "<body><div id='app'>hello small</div><script>function initApp(){}</script></body></html>"
                )
                space_app_store.save_space_app(sid_small, small_html, verify=False)

                # 2. Small file without params -> full HTML + first-call dev_spec_compact preserved
                ctx_small = tools.ToolExecContext(task_id="tsk_small", current_space_id=sid_small)
                with config.user_scope("usr_admin"):
                    r_s1 = await tools.execute_tool("read_space_app", {}, ctx_small)
                    r_s2 = await tools.execute_tool("read_space_app", {}, ctx_small)
                assert r_s1["ok"] is True
                assert r_s1["mode"] == "full"
                assert r_s1["html"] == small_html
                assert "dev_spec_compact" in r_s1
                assert "dev_spec_compact" not in r_s2

                # 3. Large file (>30k chars) without params -> structure index only (no full html)
                sid_large = _create_space("大文件刷题空间", "large")
                large_html = _build_large_quiz_app_html(extra_items=300)
                assert len(large_html) > 150_000
                space_app_store.save_space_app(sid_large, large_html, verify=False)

                # get_space_app remains 100% backward compatible (returns full HTML for API/export)
                assert space_app_store.get_space_app(sid_large)["html"] == large_html

                ctx_large = tools.ToolExecContext(task_id="tsk_large", current_space_id=sid_large)
                with config.user_scope("usr_admin"):
                    r_idx = await tools.execute_tool("read_space_app", {}, ctx_large)
                assert r_idx["ok"] is True
                assert r_idx["mode"] == "index"
                assert r_idx["index_only"] is True
                assert "html" not in r_idx
                assert r_idx["total_chars"] == len(large_html)
                assert r_idx["total_lines"] == large_html.count("\n") + 1
                assert "dev_spec_compact" in r_idx
                assert len(r_idx["anchors"]) <= space_app_store.MAX_INDEX_ANCHORS
                assert r_idx["anchors_truncated"] is True
                anchor_names = {a["name"] for a in r_idx["anchors"]}
                assert "renderQuiz" in anchor_names
                assert "QUESTION_BANK" in anchor_names
                assert "handleSubmitAnswer" in anchor_names
                assert "<script>" in anchor_names
                assert "期末复习与刷题工作台" in anchor_names
                assert "search" in r_idx["hint"] and "offset" in r_idx["hint"]

                # Verify anchor offset & line accuracy
                rq_anchor = next(a for a in r_idx["anchors"] if a["name"] == "renderQuiz")
                assert large_html[rq_anchor["offset"] : rq_anchor["offset"] + len("renderQuiz")] == "renderQuiz"
                expected_line = large_html[: rq_anchor["offset"]].count("\n") + 1
                assert rq_anchor["line"] == expected_line

                # 4. search mode: exact hit with ~400-char surrounding context
                with config.user_scope("usr_admin"):
                    r_search = await tools.execute_tool("read_space_app", {"search": "renderQuiz"}, ctx_large)
                assert r_search["ok"] is True
                assert r_search["mode"] == "search"
                assert r_search["total_matches"] == 2
                assert r_search["truncated"] is False
                first_hit = r_search["matches"][0]
                assert first_hit["offset"] == rq_anchor["offset"]
                assert first_hit["line"] == expected_line
                assert "const QUESTION_BANK" in first_hit["context"]
                assert len(first_hit["context"]) >= 400
                assert "dev_spec_compact" not in r_search

                # 5. search mode: many matches -> truncated with accurate total_matches
                with config.user_scope("usr_admin"):
                    r_many = await tools.execute_tool("read_space_app", {"search": "chapter-card-"}, ctx_large)
                assert r_many["ok"] is True
                assert r_many["total_matches"] == 300
                assert r_many["returned_matches"] == space_app_store.SEARCH_MAX_MATCHES
                assert r_many["truncated"] is True
                assert "300" in r_many["message"]

                # 6. search mode: no matches -> explicit empty result
                with config.user_scope("usr_admin"):
                    r_miss = await tools.execute_tool("read_space_app", {"search": "NON_EXISTENT_SYMBOL_XYZ"}, ctx_large)
                assert r_miss["ok"] is True
                assert r_miss["total_matches"] == 0
                assert r_miss["matches"] == []
                assert "未在 app.html" in r_miss["message"]

                # 7. offset/limit slice mode: accurate slice, bounds clamping, has_more, EOF
                slice_start = rq_anchor["offset"] - 100
                with config.user_scope("usr_admin"):
                    r_slice = await tools.execute_tool(
                        "read_space_app",
                        {"offset": slice_start, "limit": 500},
                        ctx_large,
                    )
                assert r_slice["ok"] is True
                assert r_slice["mode"] == "slice"
                assert r_slice["offset"] == slice_start
                assert r_slice["returned_chars"] == len(large_html[slice_start : slice_start + 500])
                assert r_slice["html"] == large_html[slice_start : slice_start + 500]
                assert r_slice["total_chars"] == len(large_html)
                assert r_slice["has_more"] is False
                assert r_slice["next_offset"] is None

                with config.user_scope("usr_admin"):
                    r_head = await tools.execute_tool("read_space_app", {"offset": 0, "limit": 999_999}, ctx_large)
                assert r_head["ok"] is True
                assert r_head["limit"] == space_app_store.MAX_READ_APP_LIMIT
                assert r_head["returned_chars"] == space_app_store.MAX_READ_APP_LIMIT
                assert r_head["has_more"] is True
                assert r_head["next_offset"] == space_app_store.MAX_READ_APP_LIMIT

                # Invalid integer argument returns clean error
                with config.user_scope("usr_admin"):
                    r_bad = await tools.execute_tool("read_space_app", {"offset": "not_an_int"}, ctx_large)
                assert r_bad["ok"] is False
                assert "整数" in r_bad["error"]
            finally:
                _restore_db(saved)

    asyncio.run(_run())


def test_compact_tool_result_truncation_hints():
    # 1. read_space_app truncated payload gets specific search/offset hint
    huge_html_payload = {
        "ok": True,
        "space_id": "spc_demo",
        "has_app": True,
        "html": "<html><body>" + ("<p>测试内容段</p>" * 2500) + "</body></html>",
    }
    compacted_app = json.loads(
        context_builder.compact_tool_result_payload(
            huge_html_payload,
            max_tokens=600,
            tool_name="read_space_app",
        )
    )
    assert compacted_app.get("_truncated") is True
    assert "truncation_hint" in compacted_app
    assert "read_space_app" in compacted_app["truncation_hint"]
    assert "search" in compacted_app["truncation_hint"]
    assert "offset" in compacted_app["truncation_hint"]
    assert "请勿重复整份读取" in compacted_app["truncation_hint"]

    # 2. Other tool truncated payload gets generic guidance hint
    huge_web_payload = {
        "ok": True,
        "url": "https://example.com/long",
        "content": "前文摘要。" + ("正文段落数据。" * 2500) + "结尾说明。",
    }
    compacted_web = json.loads(
        context_builder.compact_tool_result_payload(
            huge_web_payload,
            max_tokens=600,
            tool_name="web_fetch",
        )
    )
    assert compacted_web.get("_truncated") is True
    assert "truncation_hint" in compacted_web
    assert "截断" in compacted_web["truncation_hint"]
    assert "请勿" in compacted_web["truncation_hint"]

    # 3. Very tight budget hitting Step 3 stub fallback STILL includes truncation_hint
    stub_app = json.loads(
        context_builder.compact_tool_result_payload(
            {
                "ok": True,
                "space_id": "spc_demo",
                "mode": "slice",
                "offset": 1000,
                "html": "X" * 30000,
                "extra": {f"k{i}": "V" * 200 for i in range(40)},
            },
            max_tokens=220,
            tool_name="read_space_app",
        )
    )
    assert stub_app.get("_truncated") is True
    assert "search" in stub_app.get("truncation_hint", "")
    assert stub_app.get("offset") == 1000


def test_duplicate_tool_call_breaker_polling_exemption_and_large_result_dedup():
    async def _run():
        with tempfile.TemporaryDirectory() as td:
            saved = _setup_isolated_db(Path(td))
            orig_stream = agent_runner.stream_turn
            orig_load = agent_runner.load_provider
            orig_exec = agent_runner.execute_tool
            try:
                now = config.now_cst_iso()
                sid = _create_space("熔断与去重空间", "dup")
                # 25k chars: > 20k LARGE_TOOL_RESULT_DEDUP_CHARS, <= 30k LARGE_APP_INDEX_THRESHOLD (returns full html)
                medium_large_html = (
                    "<!DOCTYPE html><html><head><title>25k App</title></head>"
                    "<body><div id='quiz'>INIT_QUIZ</div>"
                    + ("<!-- pad -->" * 2000)
                    + "<script>function renderQuiz(){ return 1; }</script></body></html>"
                )
                assert 20_000 < len(medium_large_html) <= 30_000
                space_app_store.save_space_app(sid, medium_large_html, verify=False)

                msg_id = database.new_id("msg")
                task_id = database.new_id("tsk")
                with database.get_conn() as conn:
                    conn.execute(
                        "INSERT INTO messages (id, space_id, task_id, role, content, attachments_json, created_at) "
                        "VALUES (?, ?, ?, 'user', '修改微应用刷题视图', '[]', ?)",
                        (msg_id, sid, task_id, now),
                    )
                    conn.execute(
                        "INSERT INTO tasks (id, space_id, title, kind, status, steps_json, created_at) "
                        "VALUES (?, ?, '重复调用熔断测试', 'chat_agent', 'running', '[]', ?)",
                        (task_id, sid, now),
                    )

                real_exec_counts: dict[str, int] = {}

                async def spy_execute_tool(name: str, args: dict[str, Any], ctx: tools.ToolExecContext):
                    real_exec_counts[name] = real_exec_counts.get(name, 0) + 1
                    return await orig_exec(name, args, ctx)

                agent_runner.execute_tool = spy_execute_tool
                agent_runner.load_provider = lambda *_a, **_kw: {
                    "id": "prov_deepseek",
                    "protocol": "openai",
                    "strong_model": "fake-strong",
                    "fast_model": "fake-fast",
                }

                captured_tool_msgs: list[dict[str, Any]] = []
                turn_idx = 0

                async def fake_stream(**kwargs):
                    nonlocal turn_idx
                    turn_idx += 1
                    # Capture latest tool message fed back to model
                    for m in kwargs["messages"]:
                        if m.get("role") == "tool" and m.get("tool_call_id") not in {
                            x["tool_call_id"] for x in captured_tool_msgs
                        }:
                            captured_tool_msgs.append(m)

                    # Turns 1..3: identical read_space_app({}) calls
                    #   - Turn 1 executes (returns 25k html + dev_spec_compact)
                    #   - Turn 2 executes (returns 25k html, deduplicated in messages!)
                    #   - Turn 3 hits duplicate breaker (blocked before execute_tool!)
                    if turn_idx in {1, 2, 3}:
                        return llm_router.LLMResponse(
                            content="",
                            tool_calls=[
                                llm_router.ToolCallItem(
                                    id=f"tc_read_dup_{turn_idx}",
                                    name="read_space_app",
                                    arguments={},
                                )
                            ],
                            input_tokens=60,
                            output_tokens=20,
                            model="fake-strong",
                            provider_id="prov_deepseek",
                        )
                    # Turn 4: pivot to search="renderQuiz" -> MUST execute normally
                    if turn_idx == 4:
                        return llm_router.LLMResponse(
                            content="",
                            tool_calls=[
                                llm_router.ToolCallItem(
                                    id="tc_read_search",
                                    name="read_space_app",
                                    arguments={"search": "renderQuiz"},
                                )
                            ],
                            input_tokens=60,
                            output_tokens=20,
                            model="fake-strong",
                            provider_id="prov_deepseek",
                        )
                    # Turn 5: patch_space_app succeeds -> resets read_space_app duplicate counter
                    if turn_idx == 5:
                        return llm_router.LLMResponse(
                            content="",
                            tool_calls=[
                                llm_router.ToolCallItem(
                                    id="tc_patch",
                                    name="patch_space_app",
                                    arguments={
                                        "edits": [{"target": "INIT_QUIZ", "replacement": "QUIZ_536_READY"}],
                                        "summary": "接入536题库",
                                    },
                                )
                            ],
                            input_tokens=60,
                            output_tokens=20,
                            model="fake-strong",
                            provider_id="prov_deepseek",
                        )
                    # Turn 6: read_space_app({}) after patch -> allowed again because app changed!
                    if turn_idx == 6:
                        return llm_router.LLMResponse(
                            content="",
                            tool_calls=[
                                llm_router.ToolCallItem(
                                    id="tc_read_after_patch",
                                    name="read_space_app",
                                    arguments={},
                                )
                            ],
                            input_tokens=60,
                            output_tokens=20,
                            model="fake-strong",
                            provider_id="prov_deepseek",
                        )
                    # Turns 7..12: polling tool pc_companion_status 6 times -> first 5 run, 6th blocked!
                    if 7 <= turn_idx <= 12:
                        return llm_router.LLMResponse(
                            content="",
                            tool_calls=[
                                llm_router.ToolCallItem(
                                    id=f"tc_poll_{turn_idx}",
                                    name="pc_companion_status",
                                    arguments={},
                                )
                            ],
                            input_tokens=40,
                            output_tokens=15,
                            model="fake-strong",
                            provider_id="prov_deepseek",
                        )
                    return llm_router.LLMResponse(
                        content="已完成微应用修改并保存。",
                        tool_calls=[],
                        input_tokens=50,
                        output_tokens=20,
                        model="fake-strong",
                        provider_id="prov_deepseek",
                    )

                agent_runner.stream_turn = fake_stream
                res = await agent_runner.run_agent_task(
                    task_id=task_id,
                    space_id=sid,
                    user_msg_id=msg_id,
                    provider_id="prov_deepseek",
                    transport=object(),  # type: ignore[arg-type]
                )
                assert res["status"] == "succeeded"

                by_tc = {m["tool_call_id"]: json.loads(m["content"]) for m in captured_tool_msgs}
                # Large result dedup: 2nd identical >20k read_space_app replaced by short reference!
                assert by_tc["tc_read_dup_2"].get("_deduplicated") is True
                assert by_tc["tc_read_dup_2"]["ref_tool_call_id"] == "tc_read_dup_1"
                assert by_tc["tc_read_dup_2"]["orig_chars"] > 20_000
                assert len(json.dumps(by_tc["tc_read_dup_2"], ensure_ascii=False)) < 600

                # Duplicate call breaker: 3rd identical read_space_app blocked without real execution
                assert by_tc["tc_read_dup_3"].get("duplicate_call_blocked") is True
                assert "search" in by_tc["tc_read_dup_3"]["error"]
                # Real executions of read_space_app: dup_1, dup_2, search, after_patch = 4 (dup_3 skipped!)
                assert real_exec_counts["read_space_app"] == 4

                # Pivot to search worked
                assert by_tc["tc_read_search"]["mode"] == "search"
                assert by_tc["tc_read_search"]["total_matches"] == 1

                # Post-patch read_space_app({}) worked & wasn't blocked or deduplicated (content changed!)
                assert by_tc["tc_read_after_patch"].get("duplicate_call_blocked") is not True
                assert by_tc["tc_read_after_patch"].get("_deduplicated") is not True

                # Polling tool allowed 5 times, blocked on 6th
                assert real_exec_counts["pc_companion_status"] == 5
                assert by_tc["tc_poll_11"].get("duplicate_call_blocked") is not True
                assert by_tc["tc_poll_12"].get("duplicate_call_blocked") is True
                assert by_tc["tc_poll_12"]["threshold"] == agent_runner.POLLING_DUPLICATE_TOOL_CALL_THRESHOLD
            finally:
                agent_runner.stream_turn = orig_stream
                agent_runner.load_provider = orig_load
                agent_runner.execute_tool = orig_exec
                _restore_db(saved)

    asyncio.run(_run())


def test_completion_gate_auto_retry_success_fail_and_qa_no_false_positive():
    async def _run():
        with tempfile.TemporaryDirectory() as td:
            saved = _setup_isolated_db(Path(td))
            orig_stream = agent_runner.stream_turn
            orig_load = agent_runner.load_provider
            try:
                now = config.now_cst_iso()
                sid = _create_space("完成门禁测试空间", "gate")
                base_html = (
                    "<!DOCTYPE html><html><head><title>Quiz</title></head>"
                    "<body><div id='quiz'>OLD_BANK</div><script>"
                    "const QUESTION_BANK = [];"
                    "function renderQuiz(){ document.getElementById('quiz').textContent = String(QUESTION_BANK.length); }"
                    "renderQuiz();"
                    "</script></body></html>"
                )
                space_app_store.save_space_app(sid, base_html, verify=False)

                agent_runner.load_provider = lambda *_a, **_kw: {
                    "id": "prov_deepseek",
                    "protocol": "openai",
                    "strong_model": "fake-strong",
                    "fast_model": "fake-fast",
                }

                # --- Case A: Progress narrative triggers 1 auto-retry -> model patches & succeeds ---
                msg_a = database.new_id("msg")
                task_a = database.new_id("tsk")
                with database.get_conn() as conn:
                    conn.execute(
                        "INSERT INTO messages (id, space_id, task_id, role, content, attachments_json, created_at) "
                        "VALUES (?, ?, ?, 'user', '请把 536 题题库接入期末复习微应用刷题视图', '[]', ?)",
                        (msg_a, sid, task_a, now),
                    )
                    conn.execute(
                        "INSERT INTO tasks (id, space_id, title, kind, status, steps_json, created_at) "
                        "VALUES (?, ?, '门禁续跑成功', 'chat_agent', 'running', '[]', ?)",
                        (task_a, sid, now),
                    )

                calls_a = 0
                saw_gate_prompt_a = False

                async def fake_stream_a(**kwargs):
                    nonlocal calls_a, saw_gate_prompt_a
                    calls_a += 1
                    if calls_a == 1:
                        return llm_router.LLMResponse(
                            content="",
                            tool_calls=[
                                llm_router.ToolCallItem(id="tc_a1", name="read_space_app", arguments={})
                            ],
                            input_tokens=50,
                            output_tokens=20,
                            model="fake-strong",
                            provider_id="prov_deepseek",
                        )
                    if calls_a == 2:
                        return llm_router.LLMResponse(
                            content="文件较长，我需要先定位关键函数的位置。",
                            tool_calls=[],
                            input_tokens=50,
                            output_tokens=25,
                            model="fake-strong",
                            provider_id="prov_deepseek",
                        )
                    if calls_a == 3:
                        last_user = kwargs["messages"][-1]
                        assert last_user["role"] == "user"
                        if "你尚未完成落盘" in last_user["content"] and "search/offset" in last_user["content"]:
                            saw_gate_prompt_a = True
                        return llm_router.LLMResponse(
                            content="",
                            tool_calls=[
                                llm_router.ToolCallItem(
                                    id="tc_a2",
                                    name="patch_space_app",
                                    arguments={
                                        "edits": [{"target": "OLD_BANK", "replacement": "BANK_536_WIRED"}],
                                        "summary": "接入 536 题库",
                                    },
                                )
                            ],
                            input_tokens=60,
                            output_tokens=30,
                            model="fake-strong",
                            provider_id="prov_deepseek",
                        )
                    return llm_router.LLMResponse(
                        content="已将 536 题题库接入刷题视图并保存。接下来你可以刷新左侧预览体验。",
                        tool_calls=[],
                        input_tokens=60,
                        output_tokens=30,
                        model="fake-strong",
                        provider_id="prov_deepseek",
                    )

                agent_runner.stream_turn = fake_stream_a
                res_a = await agent_runner.run_agent_task(
                    task_id=task_a,
                    space_id=sid,
                    user_msg_id=msg_a,
                    provider_id="prov_deepseek",
                    transport=object(),  # type: ignore[arg-type]
                )
                assert res_a["status"] == "succeeded"
                assert saw_gate_prompt_a is True
                assert calls_a == 4
                assert "BANK_536_WIRED" in space_app_store.get_space_app(sid)["html"]

                # --- Case B: Still no persistence & still progress narrative after retry -> failed ---
                msg_b = database.new_id("msg")
                task_b = database.new_id("tsk")
                with database.get_conn() as conn:
                    conn.execute(
                        "INSERT INTO messages (id, space_id, task_id, role, content, attachments_json, created_at) "
                        "VALUES (?, ?, ?, 'user', '把 536 题题库接入期末复习微应用刷题视图', '[]', ?)",
                        (msg_b, sid, task_b, now),
                    )
                    conn.execute(
                        "INSERT INTO tasks (id, space_id, title, kind, status, steps_json, created_at) "
                        "VALUES (?, ?, '门禁失败标记', 'chat_agent', 'running', '[]', ?)",
                        (task_b, sid, now),
                    )

                calls_b = 0

                async def fake_stream_b(**kwargs):
                    nonlocal calls_b
                    calls_b += 1
                    if calls_b == 1:
                        return llm_router.LLMResponse(
                            content="",
                            tool_calls=[
                                llm_router.ToolCallItem(id="tc_b1", name="read_space_app", arguments={})
                            ],
                            input_tokens=50,
                            output_tokens=20,
                            model="fake-strong",
                            provider_id="prov_deepseek",
                        )
                    if calls_b == 2:
                        return llm_router.LLMResponse(
                            content="源码内容被截断了，我需要先定位关键函数的位置。",
                            tool_calls=[],
                            input_tokens=50,
                            output_tokens=25,
                            model="fake-strong",
                            provider_id="prov_deepseek",
                        )
                    # Retry turn STILL gives only a progress narrative with no persistence tool!
                    return llm_router.LLMResponse(
                        content="接下来我准备继续定位 renderQuiz 函数的位置。",
                        tool_calls=[],
                        input_tokens=50,
                        output_tokens=25,
                        model="fake-strong",
                        provider_id="prov_deepseek",
                    )

                agent_runner.stream_turn = fake_stream_b
                res_b = await agent_runner.run_agent_task(
                    task_id=task_b,
                    space_id=sid,
                    user_msg_id=msg_b,
                    provider_id="prov_deepseek",
                    transport=object(),  # type: ignore[arg-type]
                )
                assert calls_b == 3, f"Expected 3 calls (tool + narrative + 1 bounded retry), got {calls_b}"
                assert res_b["status"] == "failed"
                assert "未完成落盘" in res_b.get("error", "")

                with database.get_conn() as conn:
                    row_b = conn.execute("SELECT status, error_text, finished_at FROM tasks WHERE id = ?", (task_b,)).fetchone()
                assert row_b["status"] == "failed"
                assert "未完成落盘" in (row_b["error_text"] or "")
                assert row_b["finished_at"] is not None

                bus_b = agent_runner.get_or_create_bus(task_b)
                ev_names_b = [ev for ev, _ in bus_b.history]
                assert "error" in ev_names_b
                assert "done" not in ev_names_b

                # --- Case C: Ordinary Q&A task must NOT trigger completion gate ---
                msg_c = database.new_id("msg")
                task_c = database.new_id("tsk")
                with database.get_conn() as conn:
                    conn.execute(
                        "INSERT INTO messages (id, space_id, task_id, role, content, attachments_json, created_at) "
                        "VALUES (?, NULL, ?, 'user', '为什么长文本有时会被截断？我平时写代码怎么排查？', '[]', ?)",
                        (msg_c, task_c, now),
                    )
                    conn.execute(
                        "INSERT INTO tasks (id, space_id, title, kind, status, steps_json, created_at) "
                        "VALUES (?, NULL, '普通问答不误伤', 'chat_agent', 'running', '[]', ?)",
                        (task_c, now),
                    )

                calls_c = 0

                async def fake_stream_c(**kwargs):
                    nonlocal calls_c
                    calls_c += 1
                    return llm_router.LLMResponse(
                        content="当输出超过上下文上限时内容会被截断。接下来你可以用分页参数分段查看。",
                        tool_calls=[],
                        input_tokens=40,
                        output_tokens=30,
                        model="fake-strong",
                        provider_id="prov_deepseek",
                    )

                agent_runner.stream_turn = fake_stream_c
                res_c = await agent_runner.run_agent_task(
                    task_id=task_c,
                    space_id=None,
                    user_msg_id=msg_c,
                    provider_id="prov_deepseek",
                    transport=object(),  # type: ignore[arg-type]
                )
                assert calls_c == 1
                assert res_c["status"] == "succeeded"

                # Direct heuristic sanity checks
                assert agent_runner._looks_like_incomplete_progress_narrative("我需要先定位关键函数的位置") is True
                assert agent_runner._looks_like_incomplete_progress_narrative("app.html 被截断了，目前看不到函数体。") is True
                assert agent_runner._looks_like_incomplete_progress_narrative("现在定位 renderQuiz 并准备替换数据") is True
                assert agent_runner._looks_like_incomplete_progress_narrative("已完成 536 题接入。接下来你可以刷新查看。") is False
                assert agent_runner._looks_like_incomplete_progress_narrative("续跑后已完成落盘并交付全部结果。") is False
            finally:
                agent_runner.stream_turn = orig_stream
                agent_runner.load_provider = orig_load
                _restore_db(saved)

    asyncio.run(_run())


if __name__ == "__main__":
    tests = [
        test_read_space_app_search_offset_index_and_dev_spec,
        test_compact_tool_result_truncation_hints,
        test_duplicate_tool_call_breaker_polling_exemption_and_large_result_dedup,
        test_completion_gate_auto_retry_success_fail_and_qa_no_false_positive,
    ]
    for fn in tests:
        fn()
        print(f"PASS: {fn.__name__}")
    print(f"All {len(tests)} tests passed.")
