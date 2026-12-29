from __future__ import annotations

import asyncio
import json
import shutil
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
        from app.services import (
            agent_runner,
            artifacts_store,
            context_builder,
            llm_router,
            progress_store,
            space_app_store,
            space_app_verifier,
            tools,
        )

        return (
            config,
            database,
            agent_runner,
            artifacts_store,
            context_builder,
            llm_router,
            progress_store,
            space_app_store,
            space_app_verifier,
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
        from app.services import (
            agent_runner,
            artifacts_store,
            context_builder,
            llm_router,
            progress_store,
            space_app_store,
            space_app_verifier,
            tools,
        )

        return (
            config,
            database,
            agent_runner,
            artifacts_store,
            context_builder,
            llm_router,
            progress_store,
            space_app_store,
            space_app_verifier,
            tools,
        )


(
    config,
    database,
    agent_runner,
    artifacts_store,
    context_builder,
    llm_router,
    progress_store,
    space_app_store,
    space_app_verifier,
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
    agent_runner._BUSES.clear()
    return saved


def _restore_db(saved: dict[str, Any]) -> None:
    agent_runner._BUSES.clear()
    for k, v in saved.items():
        setattr(config, k, v)


def _create_space(name: str = "习思想复习空间", slug_prefix: str = "quiz") -> str:
    now = config.now_cst_iso()
    sid = database.new_id("spc")
    with database.get_conn() as conn:
        conn.execute(
            """
            INSERT INTO spaces (id, slug, name, icon, description, board_json, status, created_at, updated_at)
            VALUES (?, ?, ?, 'BookOpen', '刷题空间', '{}', 'active', ?, ?)
            """,
            (sid, f"{slug_prefix}-{sid}", name, now, now),
        )
    return sid


def _base_quiz_html() -> str:
    return (
        "<!DOCTYPE html>\n"
        "<html lang=\"zh-CN\">\n"
        "<head><meta charset=\"UTF-8\"><title>习思想刷题</title></head>\n"
        "<body>\n"
        "  <div id=\"quiz-root\"></div>\n"
        "  <script>\n"
        "    const RAW_BANK = \"__BANK_PLACEHOLDER__\";\n"
        "    function renderQuiz(list) {\n"
        "      const box = document.getElementById('quiz-root');\n"
        "      if (box) box.innerHTML = '<span>ready</span>';\n"
        "    }\n"
        "    renderQuiz([]);\n"
        "  </script>\n"
        "</body>\n"
        "</html>\n"
    )


def _parse_sse_frames(chunks: list[str]) -> list[tuple[str, dict[str, Any] | None, list[str]]]:
    frames: list[tuple[str, dict[str, Any] | None, list[str]]] = []
    for raw in chunks:
        ev = "message"
        comments: list[str] = []
        data_lines: list[str] = []
        for line in raw.splitlines():
            if line.startswith(":"):
                comments.append(line)
            elif line.startswith("event:"):
                ev = line[6:].strip()
            elif line.startswith("data:"):
                data_lines.append(line[5:].strip())
        parsed = json.loads("\n".join(data_lines)) if data_lines else None
        frames.append((ev, parsed, comments))
    return frames


def test_completion_gate_last_write_failed_retry_repair_and_fail():
    async def _run():
        with tempfile.TemporaryDirectory() as td:
            saved = _setup_isolated_db(Path(td))
            orig_stream = agent_runner.stream_turn
            orig_load = agent_runner.load_provider
            try:
                now = config.now_cst_iso()
                sid = _create_space("最后写入失败门禁", "lastfail")
                space_app_store.save_space_app(sid, _base_quiz_html(), verify=False)
                art = artifacts_store.create_markdown_artifact(
                    title="习思想考题",
                    content_md="第1题：测试题干",
                    space_id=sid,
                    user_id="usr_admin",
                )
                agent_runner.load_provider = lambda *_a, **_kw: {
                    "id": "prov_deepseek",
                    "protocol": "openai",
                    "strong_model": "fake-strong",
                    "fast_model": "fake-fast",
                }

                # --- Case 1: inject succeeds, then last patch_space_app fails -> auto-retry fixes it -> succeeded ---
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
                        "VALUES (?, ?, '最后写入失败续跑修复', 'chat_agent', 'running', '[]', ?)",
                        (task1, sid, now),
                    )

                calls1 = 0
                saw_repair_prompt = False

                async def fake_stream_repair(**kwargs):
                    nonlocal calls1, saw_repair_prompt
                    calls1 += 1
                    if calls1 == 1:
                        return llm_router.LLMResponse(
                            content="",
                            tool_calls=[
                                llm_router.ToolCallItem(
                                    id="tc_inj1",
                                    name="inject_artifact_into_space_app",
                                    arguments={
                                        "artifact_id": art["id"],
                                        "target": '"__BANK_PLACEHOLDER__"',
                                        "format": "json_string",
                                    },
                                )
                            ],
                            input_tokens=40,
                            output_tokens=15,
                            model="fake-strong",
                            provider_id="prov_deepseek",
                        )
                    if calls1 == 2:
                        # Last write fails (exact target mismatch, mimicking tsk_f233162222)
                        return llm_router.LLMResponse(
                            content="",
                            tool_calls=[
                                llm_router.ToolCallItem(
                                    id="tc_patch_bad",
                                    name="patch_space_app",
                                    arguments={
                                        "edits": [{"target": "NON_EXISTENT_ANCHOR", "replacement": "function szTypeLabel(){}"}],
                                    },
                                )
                            ],
                            input_tokens=40,
                            output_tokens=15,
                            model="fake-strong",
                            provider_id="prov_deepseek",
                        )
                    if calls1 == 3:
                        # Model prematurely stops right after failed patch!
                        return llm_router.LLMResponse(
                            content="我先继续定位一下 szTypeLabel 的插入位置。",
                            tool_calls=[],
                            input_tokens=40,
                            output_tokens=20,
                            model="fake-strong",
                            provider_id="prov_deepseek",
                        )
                    if calls1 == 4:
                        last_user = kwargs["messages"][-1]
                        assert last_user["role"] == "user"
                        if "patch_space_app" in last_user["content"] and "修复" in last_user["content"]:
                            saw_repair_prompt = True
                        # Retry succeeds in patching!
                        return llm_router.LLMResponse(
                            content="",
                            tool_calls=[
                                llm_router.ToolCallItem(
                                    id="tc_patch_fix",
                                    name="patch_space_app",
                                    arguments={
                                        "edits": [
                                            {
                                                "target": "function renderQuiz(list) {",
                                                "replacement": "function szTypeLabel(t){ return t || '单选'; }\n    function renderQuiz(list) {",
                                            }
                                        ],
                                        "summary": "补齐 szTypeLabel 函数",
                                    },
                                )
                            ],
                            input_tokens=50,
                            output_tokens=25,
                            model="fake-strong",
                            provider_id="prov_deepseek",
                        )
                    return llm_router.LLMResponse(
                        content="已完成习思想考题接入，并修复补齐了 szTypeLabel 函数，刷题视图可正常使用。",
                        tool_calls=[],
                        input_tokens=50,
                        output_tokens=25,
                        model="fake-strong",
                        provider_id="prov_deepseek",
                    )

                agent_runner.stream_turn = fake_stream_repair
                res1 = await agent_runner.run_agent_task(
                    task_id=task1,
                    space_id=sid,
                    user_msg_id=msg1,
                    provider_id="prov_deepseek",
                    transport=object(),  # type: ignore[arg-type]
                )
                assert res1["status"] == "succeeded", res1
                assert saw_repair_prompt is True
                assert calls1 == 5
                assert "function szTypeLabel" in space_app_store.get_space_app(sid)["html"]

                # --- Case 2: inject succeeds, last patch fails, retry STILL does not fix -> MUST fail ---
                msg2 = database.new_id("msg")
                task2 = database.new_id("tsk")
                with database.get_conn() as conn:
                    conn.execute(
                        "INSERT INTO messages (id, space_id, task_id, role, content, attachments_json, created_at) "
                        "VALUES (?, ?, ?, 'user', '把习思想考题接入刷题视图', '[]', ?)",
                        (msg2, sid, task2, now),
                    )
                    conn.execute(
                        "INSERT INTO tasks (id, space_id, title, kind, status, steps_json, created_at) "
                        "VALUES (?, ?, '最后写入失败仍未修', 'chat_agent', 'running', '[]', ?)",
                        (task2, sid, now),
                    )

                calls2 = 0

                async def fake_stream_unfixed(**kwargs):
                    nonlocal calls2
                    calls2 += 1
                    if calls2 == 1:
                        return llm_router.LLMResponse(
                            content="",
                            tool_calls=[
                                llm_router.ToolCallItem(
                                    id="tc_ok_write",
                                    name="patch_space_app",
                                    arguments={
                                        "edits": [{"target": "<span>ready</span>", "replacement": "<span>mounted</span>"}]
                                    },
                                )
                            ],
                            input_tokens=40,
                            output_tokens=15,
                            model="fake-strong",
                            provider_id="prov_deepseek",
                        )
                    if calls2 == 2:
                        return llm_router.LLMResponse(
                            content="",
                            tool_calls=[
                                llm_router.ToolCallItem(
                                    id="tc_fail_write",
                                    name="patch_space_app",
                                    arguments={"edits": [{"target": "MISSING_TARGET_XYZ", "replacement": "x"}]},
                                )
                            ],
                            input_tokens=40,
                            output_tokens=15,
                            model="fake-strong",
                            provider_id="prov_deepseek",
                        )
                    # Both initial stop (call 3) AND retry stop (call 4) pretend it's done without fixing!
                    return llm_router.LLMResponse(
                        content="已全部处理完毕。",
                        tool_calls=[],
                        input_tokens=40,
                        output_tokens=15,
                        model="fake-strong",
                        provider_id="prov_deepseek",
                    )

                agent_runner.stream_turn = fake_stream_unfixed
                res2 = await agent_runner.run_agent_task(
                    task_id=task2,
                    space_id=sid,
                    user_msg_id=msg2,
                    provider_id="prov_deepseek",
                    transport=object(),  # type: ignore[arg-type]
                )
                assert calls2 == 4, f"Expected bounded 1 retry (4 calls total), got {calls2}"
                assert res2["status"] == "failed"
                assert "patch_space_app" in res2.get("error", "")
                with database.get_conn() as conn:
                    row2 = conn.execute("SELECT status, error_text, finished_at FROM tasks WHERE id = ?", (task2,)).fetchone()
                assert row2["status"] == "failed"
                assert "patch_space_app" in (row2["error_text"] or "")
                assert row2["finished_at"] is not None
            finally:
                agent_runner.stream_turn = orig_stream
                agent_runner.load_provider = orig_load
                _restore_db(saved)

    asyncio.run(_run())


def test_completion_gate_narrative_after_successful_write_and_qa_safe():
    async def _run():
        with tempfile.TemporaryDirectory() as td:
            saved = _setup_isolated_db(Path(td))
            orig_stream = agent_runner.stream_turn
            orig_load = agent_runner.load_provider
            try:
                now = config.now_cst_iso()
                sid = _create_space("落盘后叙述收尾门禁", "narr")
                space_app_store.save_space_app(sid, _base_quiz_html(), verify=False)
                agent_runner.load_provider = lambda *_a, **_kw: {
                    "id": "prov_deepseek",
                    "protocol": "openai",
                    "strong_model": "fake-strong",
                    "fast_model": "fake-fast",
                }

                # --- Case A: Write succeeded, then model ends with progress narrative -> retries -> gives summary -> succeeded ---
                msg_a = database.new_id("msg")
                task_a = database.new_id("tsk")
                with database.get_conn() as conn:
                    conn.execute(
                        "INSERT INTO messages (id, space_id, task_id, role, content, attachments_json, created_at) "
                        "VALUES (?, ?, ?, 'user', '更新刷题微应用页面', '[]', ?)",
                        (msg_a, sid, task_a, now),
                    )
                    conn.execute(
                        "INSERT INTO tasks (id, space_id, title, kind, status, steps_json, created_at) "
                        "VALUES (?, ?, '叙述收尾续跑成功', 'chat_agent', 'running', '[]', ?)",
                        (task_a, sid, now),
                    )

                calls_a = 0

                async def fake_stream_narr_ok(**kwargs):
                    nonlocal calls_a
                    calls_a += 1
                    if calls_a == 1:
                        return llm_router.LLMResponse(
                            content="",
                            tool_calls=[
                                llm_router.ToolCallItem(
                                    id="tc_ok_1",
                                    name="patch_space_app",
                                    arguments={"edits": [{"target": "<span>ready</span>", "replacement": "<span>v2</span>"}]},
                                )
                            ],
                            input_tokens=40,
                            output_tokens=15,
                            model="fake-strong",
                            provider_id="prov_deepseek",
                        )
                    if calls_a == 2:
                        return llm_router.LLMResponse(
                            content="已先更新文案，接下来我准备继续检查刷题逻辑。",
                            tool_calls=[],
                            input_tokens=40,
                            output_tokens=20,
                            model="fake-strong",
                            provider_id="prov_deepseek",
                        )
                    return llm_router.LLMResponse(
                        content="已完成刷题微应用页面更新并验证通过，当前可直接刷新左侧预览使用。",
                        tool_calls=[],
                        input_tokens=40,
                        output_tokens=20,
                        model="fake-strong",
                        provider_id="prov_deepseek",
                    )

                agent_runner.stream_turn = fake_stream_narr_ok
                res_a = await agent_runner.run_agent_task(
                    task_id=task_a,
                    space_id=sid,
                    user_msg_id=msg_a,
                    provider_id="prov_deepseek",
                    transport=object(),  # type: ignore[arg-type]
                )
                assert calls_a == 3
                assert res_a["status"] == "succeeded"

                # --- Case B: Write succeeded, ends with progress narrative EVEN AFTER retry -> failed ---
                msg_b = database.new_id("msg")
                task_b = database.new_id("tsk")
                with database.get_conn() as conn:
                    conn.execute(
                        "INSERT INTO messages (id, space_id, task_id, role, content, attachments_json, created_at) "
                        "VALUES (?, ?, ?, 'user', '更新刷题微应用页面', '[]', ?)",
                        (msg_b, sid, task_b, now),
                    )
                    conn.execute(
                        "INSERT INTO tasks (id, space_id, title, kind, status, steps_json, created_at) "
                        "VALUES (?, ?, '叙述收尾仍未收尾标失败', 'chat_agent', 'running', '[]', ?)",
                        (task_b, sid, now),
                    )

                calls_b = 0

                async def fake_stream_narr_fail(**kwargs):
                    nonlocal calls_b
                    calls_b += 1
                    if calls_b == 1:
                        return llm_router.LLMResponse(
                            content="",
                            tool_calls=[
                                llm_router.ToolCallItem(
                                    id="tc_ok_2",
                                    name="patch_space_app",
                                    arguments={"edits": [{"target": "<span>v2</span>", "replacement": "<span>v3</span>"}]},
                                )
                            ],
                            input_tokens=40,
                            output_tokens=15,
                            model="fake-strong",
                            provider_id="prov_deepseek",
                        )
                    return llm_router.LLMResponse(
                        content="接下来我需要先定位更多代码片段。",
                        tool_calls=[],
                        input_tokens=40,
                        output_tokens=20,
                        model="fake-strong",
                        provider_id="prov_deepseek",
                    )

                agent_runner.stream_turn = fake_stream_narr_fail
                res_b = await agent_runner.run_agent_task(
                    task_id=task_b,
                    space_id=sid,
                    user_msg_id=msg_b,
                    provider_id="prov_deepseek",
                    transport=object(),  # type: ignore[arg-type]
                )
                assert calls_b == 3
                assert res_b["status"] == "failed"
                assert "进度叙述" in res_b.get("error", "")

                # --- Case C: Pure Q&A with progress-like phrasing must NOT be harmed ---
                msg_c = database.new_id("msg")
                task_c = database.new_id("tsk")
                with database.get_conn() as conn:
                    conn.execute(
                        "INSERT INTO messages (id, space_id, task_id, role, content, attachments_json, created_at) "
                        "VALUES (?, NULL, ?, 'user', '解释一下什么是 SSE 心跳保活？', '[]', ?)",
                        (msg_c, task_c, now),
                    )
                    conn.execute(
                        "INSERT INTO tasks (id, space_id, title, kind, status, steps_json, created_at) "
                        "VALUES (?, NULL, '纯问答不误伤', 'chat_agent', 'running', '[]', ?)",
                        (task_c, now),
                    )

                calls_c = 0

                async def fake_stream_qa(**kwargs):
                    nonlocal calls_c
                    calls_c += 1
                    return llm_router.LLMResponse(
                        content="SSE 心跳通过定期发送注释或 ping 维持长连接。我先举例说明原理。",
                        tool_calls=[],
                        input_tokens=30,
                        output_tokens=20,
                        model="fake-strong",
                        provider_id="prov_deepseek",
                    )

                agent_runner.stream_turn = fake_stream_qa
                res_c = await agent_runner.run_agent_task(
                    task_id=task_c,
                    space_id=None,
                    user_msg_id=msg_c,
                    provider_id="prov_deepseek",
                    transport=object(),  # type: ignore[arg-type]
                )
                assert calls_c == 1
                assert res_c["status"] == "succeeded"
            finally:
                agent_runner.stream_turn = orig_stream
                agent_runner.load_provider = orig_load
                _restore_db(saved)

    asyncio.run(_run())


def test_post_write_static_check_undefined_functions_syntax_and_degradation():
    with tempfile.TemporaryDirectory() as td:
        saved = _setup_isolated_db(Path(td))
        orig_which = shutil.which
        orig_checker = space_app_store.post_write_static_check_space_app_html
        try:
            sid = _create_space("落盘后静态检查空间", "static")
            base_html = _base_quiz_html()
            r_save = space_app_store.save_space_app(sid, base_html, verify=True)
            assert r_save["ok"] is True
            assert r_save["post_write_check"]["ok"] is True
            assert r_save["post_write_check"]["undefined_functions"] == []

            # 1. Patch adding call to undefined `szTypeLabel(q.type)` inside template literal (real tsk_f233162222 pattern!)
            r_undef = space_app_store.patch_space_app(
                sid,
                [
                    {
                        "target": "if (box) box.innerHTML = '<span>ready</span>';",
                        "replacement": "if (box) box.innerHTML = list.map(q => `<span>${szTypeLabel(q.type)}</span>`).join('');",
                    }
                ],
                verify=True,
            )
            # Write itself succeeds (does not block), and post_write_check explicitly catches szTypeLabel!
            assert r_undef["ok"] is True
            pwc = r_undef["post_write_check"]
            assert pwc["ok"] is False
            assert "szTypeLabel" in pwc["undefined_functions"]
            assert "patch_space_app" in pwc["action_required"]
            assert "不得假装已完成" in pwc["action_required"]
            assert "szTypeLabel" in r_undef.get("post_write_warning", "")

            # 2. Patch adding `function szTypeLabel(t)` resolves the undefined function cleanly
            r_fixed = space_app_store.patch_space_app(
                sid,
                [
                    {
                        "target": "function renderQuiz(list) {",
                        "replacement": "function szTypeLabel(t) { return t === 'multi' ? '多选' : '单选'; }\n    function renderQuiz(list) {",
                    }
                ],
                verify=True,
            )
            assert r_fixed["ok"] is True
            assert r_fixed["post_write_check"]["ok"] is True
            assert r_fixed["post_write_check"]["undefined_functions"] == []

            # 3. No false positives on builtins, globals, method calls, params, destructuring, arrows, typeof-guards, comments/strings, new CDN()
            rich_clean_html = """<!DOCTYPE html>
<html lang="zh-CN">
<head><meta charset="UTF-8"><title>Clean Rich App</title></head>
<body>
  <div id="app"></div>
  <script>
    function helperOne(x) { return String(x); }
  </script>
  <script>
    const arrowHelper = (v) => encodeURIComponent(v);
    const { destructA, destructB: aliasedB } = { destructA: () => 1, destructB: () => 2 };
    const [arrFn] = [() => 3];
    const svc = {
      renderItem(item, formatCallback) {
        return formatCallback(item);
      }
    };
    function runAll(items, customFormatter) {
      const n = parseInt("42", 10);
      const safe = Math.max(n, Number("10"));
      setTimeout(() => requestAnimationFrame(() => {}), 0);
      const el = document.getElementById('app');
      el?.focus();
      if (typeof optionalExternalCdn === 'function') optionalExternalCdn(el);
      const chart = typeof FakeExternalChart === 'function' ? new FakeExternalChart(el) : null;
      const re = /foo(bar)/g;
      const fakeInStr = "nonExistentInString()";
      const fakeInTpl = `plain text nonExistentInTpl() and ${helperOne(arrowHelper("ok"))}`;
      // nonExistentInComment()
      /* nonExistentInBlockComment() */
      return [
        destructA(),
        aliasedB(),
        arrFn(),
        customFormatter(safe),
        svc.renderItem(items[0], x => x),
        re.test(fakeInStr + fakeInTpl),
        chart,
      ];
    }
    try { localStorage.getItem('k'); } catch (e) {}
    runAll([1], v => v);
  </script>
</body>
</html>"""
            r_clean = space_app_store.save_space_app(sid, rich_clean_html, verify=True)
            assert r_clean["ok"] is True
            assert r_clean["post_write_check"]["ok"] is True, r_clean["post_write_check"]
            assert r_clean["post_write_check"]["undefined_functions"] == []

            # 4. inject_artifact_into_space_app: json_string data with fake calls produces 0 false positives,
            #    while raw JS injection calling an undefined helper IS detected!
            sid_inj = _create_space("注入静态检查空间", "injchk")
            space_app_store.save_space_app(sid_inj, _base_quiz_html(), verify=False)
            data_art = artifacts_store.create_markdown_artifact(
                title="题库文本含括号",
                content_md="第1题：请解释 fakeFuncInData(123) 的作用。",
                space_id=sid_inj,
                user_id="usr_admin",
            )
            r_inj_data = space_app_store.inject_artifact_into_space_app(
                sid_inj,
                artifact_id=data_art["id"],
                target='"__BANK_PLACEHOLDER__"',
                fmt="json_string",
                verify=True,
                user_id="usr_admin",
            )
            assert r_inj_data["ok"] is True
            assert r_inj_data["post_write_check"]["ok"] is True
            assert r_inj_data["post_write_check"]["undefined_functions"] == []

            js_art = artifacts_store.create_markdown_artifact(
                title="注入片段",
                content_md="function renderExtra(x){ return missingHelperCall(x); }\n",
                space_id=sid_inj,
                user_id="usr_admin",
            )
            r_inj_raw = space_app_store.inject_artifact_into_space_app(
                sid_inj,
                artifact_id=js_art["id"],
                anchor="function renderQuiz(list) {",
                position="before",
                fmt="raw",
                verify=True,
                user_id="usr_admin",
            )
            assert r_inj_raw["ok"] is True
            assert r_inj_raw["post_write_check"]["ok"] is False
            assert "missingHelperCall" in r_inj_raw["post_write_check"]["undefined_functions"]

            # 5. Pure-Python fallback when Node.js is unavailable catches syntax/bracket/tag issues + undefined calls
            shutil.which = lambda _name, *_a, **_kw: None  # type: ignore[assignment]
            broken_syntax_html = (
                "<!DOCTYPE html><html><body><script>"
                "function broken( { const x = missingNoNodeFn(); "
                "</script></body></html>"
            )
            chk_no_node = space_app_verifier.post_write_static_check_space_app_html(broken_syntax_html)
            assert chk_no_node["ok"] is False
            assert chk_no_node["engine"] == "static_scanner"
            assert chk_no_node["syntax_ok"] is False
            assert len(chk_no_node["syntax_issues"]) >= 1
            assert "missingNoNodeFn" in chk_no_node["undefined_functions"]
            assert any("Node.js" in w for w in chk_no_node["warnings"])

            unclosed_script_html = "<!DOCTYPE html><html><body><script>const a = 1;</body></html>"
            chk_unclosed = space_app_verifier.post_write_static_check_space_app_html(unclosed_script_html)
            assert chk_unclosed["ok"] is False
            assert any("<script>" in e for e in chk_unclosed["syntax_issues"])
            shutil.which = orig_which

            # 6. If post-write checker itself raises an unexpected error, write MUST still succeed (degraded to warning)
            def _boom(*_a, **_kw):
                raise RuntimeError("simulated checker crash")

            space_app_store.post_write_static_check_space_app_html = _boom
            r_degraded = space_app_store.save_space_app(sid, base_html, verify=False)
            assert r_degraded["ok"] is True
            assert space_app_store.get_space_app(sid)["html"] == base_html
            assert r_degraded["post_write_check"]["ok"] is True
            assert r_degraded["post_write_check"]["engine"] == "error_fallback"
            assert any("降级为警告" in w for w in r_degraded["post_write_check"]["warnings"])
        finally:
            shutil.which = orig_which
            space_app_store.post_write_static_check_space_app_html = orig_checker
            _restore_db(saved)


def test_sse_heartbeat_idle_and_during_429_retry_wait():
    async def _run():
        with tempfile.TemporaryDirectory() as td:
            saved = _setup_isolated_db(Path(td))
            orig_hb = agent_runner.SSE_HEARTBEAT_INTERVAL_SEC
            try:
                agent_runner.SSE_HEARTBEAT_INTERVAL_SEC = 0.05
                task_id = "tsk_hb_test"
                bus = agent_runner.get_or_create_bus(task_id, user_id="usr_admin")
                bus.publish("start", {"task_id": task_id})

                chunks: list[str] = []

                async def _consumer():
                    async for raw in agent_runner.subscribe_task_sse(task_id, user_id="usr_admin"):
                        chunks.append(raw)

                consumer = asyncio.create_task(_consumer())

                # 1. Idle period -> should emit alive heartbeat ping
                await asyncio.sleep(0.13)

                # 2. Simulate upstream 429 retry backoff wait -> should emit retry event + retrying heartbeat ping!
                bus.publish(
                    "retry",
                    {
                        "step": 2,
                        "attempt": 1,
                        "max_attempts": 5,
                        "delay_sec": 15.0,
                        "message": "模型繁忙，正在重试（第 1/5 次，约 15 秒后）…",
                    },
                )
                await asyncio.sleep(0.13)

                # 3. Model resumes & finishes
                bus.publish("delta", {"text": "重试成功后的回复"})
                bus.publish("done", {"task_id": task_id, "status": "succeeded"})
                await asyncio.wait_for(consumer, timeout=3.0)

                frames = _parse_sse_frames(chunks)
                ping_frames = [(d, c) for ev, d, c in frames if ev == "ping"]
                assert len(ping_frames) >= 2, f"Expected >=2 heartbeat pings, got {frames}"
                assert any(
                    isinstance(d, dict) and d.get("status") == "alive" and any("heartbeat" in cm for cm in c)
                    for d, c in ping_frames
                )
                assert any(
                    isinstance(d, dict)
                    and d.get("status") == "retrying"
                    and isinstance(d.get("retry"), dict)
                    and d["retry"].get("attempt") == 1
                    for d, _c in ping_frames
                )
                assert any(ev == "done" for ev, _, _ in frames)
            finally:
                agent_runner.SSE_HEARTBEAT_INTERVAL_SEC = orig_hb
                _restore_db(saved)

    asyncio.run(_run())


def test_sse_reconnect_replay_slimming_size_and_fidelity():
    async def _run():
        with tempfile.TemporaryDirectory() as td:
            saved = _setup_isolated_db(Path(td))
            try:
                task_id = "tsk_replay_slim"
                bus = agent_runner.get_or_create_bus(task_id, user_id="usr_admin")
                bus.publish("start", {"task_id": task_id, "space_id": "spc_demo"})

                # Simulate a realistic heavy 20-step task (like tsk_f233162222) with:
                # - 20 steps whose args/results are 60KB-120KB each
                # - 40 progress_updated snapshots each carrying ~80KB of runtime_tasks steps
                # - 60 intermediate tool_progress ticks
                # - approval_created, space_app_updated, delta, reasoning, and done
                huge_html_blob = "<div>" + ("习思想考点题库数据内容" * 4000) + "</div>"
                assert len(huge_html_blob) > 40_000

                steps_full: list[dict[str, Any]] = []
                for step_i in range(1, 21):
                    step_obj = {
                        "step": step_i,
                        "tool": "patch_space_app" if step_i % 3 == 0 else "read_space_app",
                        "args": {"html": huge_html_blob, "edits": [{"target": "A", "replacement": huge_html_blob}]},
                        "result": {"ok": True, "html": huge_html_blob, "stdout": "line\n" * 6000},
                        "status": "done",
                        "summary": f"第 {step_i} 步完成",
                        "ts": config.now_cst_iso(),
                    }
                    steps_full.append(step_obj)
                    bus.publish("tool_start", {**step_obj, "status": "running"})
                    for b in (512, 1024, 4096):
                        bus.publish("tool_progress", {"step": step_i, "tool": step_obj["tool"], "bytes": b})
                    bus.publish("tool_end", step_obj)
                    # Publish heavy progress_updated snapshot (2 per step = 40 total)
                    heavy_snap = {
                        "active_task": None,
                        "metrics": {"total": 0, "completed": 0, "percent": 0, "in_progress": 0},
                        "runtime_tasks": [
                            {
                                "id": f"tsk_hist_{k}",
                                "title": f"任务 {k}",
                                "status": "running" if k == 0 else "succeeded",
                                "steps": [
                                    {
                                        "step": s["step"],
                                        "tool": s["tool"],
                                        "status": s["status"],
                                        "summary": s["summary"],
                                        "args": {"html": huge_html_blob[:12_000]},
                                    }
                                    for s in steps_full[-4:]
                                ],
                            }
                            for k in range(3)
                        ],
                        "history": [],
                        "lessons": [],
                        "lesson_stats": {"total": 0, "unresolved": 0},
                        "server_time": config.now_cst_iso(),
                    }
                    bus.publish("progress_updated", heavy_snap)
                    bus.publish("progress_updated", heavy_snap)

                # Critical UI events that MUST be preserved intact on reconnect replay
                bus.publish(
                    "approval_created",
                    {
                        "card_type": "approval_created",
                        "approval_id": "apr_live_1",
                        "action_type": "run_cloud_sandbox",
                        "title": "执行沙箱脚本",
                        "status": "pending",
                    },
                )
                bus.publish("space_app_updated", {"space_id": "spc_demo", "summary": "已更新微应用"})
                bus.publish("reasoning", {"text": "分析题库结构。"})
                bus.publish("delta", {"text": "已完成全部 536 题接入与校验。"})
                bus.publish(
                    "done",
                    {
                        "task_id": task_id,
                        "status": "succeeded",
                        "message": {"id": "msg_done_1", "role": "assistant", "content": "已完成全部 536 题接入与校验。"},
                        "steps": steps_full,
                    },
                )

                # Measure raw uncompacted history byte size (multi-MB, reproducing 3.7MB/4.3MB!)
                raw_bytes = sum(len(agent_runner.format_sse(ev, p).encode("utf-8")) for ev, p in bus.history)
                assert raw_bytes > 3_500_000, f"Expected raw history > 3.5MB, got {raw_bytes}"

                # Subscribe (reconnect replay) and measure actual SSE payload bytes
                replayed_chunks: list[str] = []
                async for raw in agent_runner.subscribe_task_sse(task_id, user_id="usr_admin"):
                    replayed_chunks.append(raw)

                replay_bytes = sum(len(c.encode("utf-8")) for c in replayed_chunks)
                assert replay_bytes < 100_000, (
                    f"Expected slimmed replay < 100KB (dropped from {raw_bytes:,}B), got {replay_bytes:,}B"
                )
                assert replay_bytes * 30 < raw_bytes, f"Expected >30x reduction ({raw_bytes} -> {replay_bytes})"

                # Verify UI fidelity: approvals, space_app_updated, delta, reasoning, 20 tool_end, 1 progress_updated, done!
                frames = _parse_sse_frames(replayed_chunks)
                ev_names = [ev for ev, _, _ in frames]
                assert ev_names.count("progress_updated") == 1
                assert ev_names.count("tool_start") == 0  # all 20 steps already have tool_end
                assert ev_names.count("tool_progress") == 0  # obsolete after tool_end/done
                assert ev_names.count("tool_end") == 20
                assert any(ev == "approval_created" and d and d.get("approval_id") == "apr_live_1" for ev, d, _ in frames)
                assert any(ev == "space_app_updated" for ev, _, _ in frames)
                assert "".join(d.get("text", "") for ev, d, _ in frames if ev == "delta" and d) == "已完成全部 536 题接入与校验。"
                assert "".join(d.get("text", "") for ev, d, _ in frames if ev == "reasoning" and d) == "分析题库结构。"
                assert ev_names[-1] == "done"

                # Every replayed tool_end must have its huge payload compacted
                for ev, d, _ in frames:
                    if ev == "tool_end":
                        assert d is not None
                        assert len(json.dumps(d, ensure_ascii=False)) < 2500
                        assert d["summary"].startswith("第 ")
            finally:
                _restore_db(saved)

    asyncio.run(_run())


if __name__ == "__main__":
    tests = [
        test_completion_gate_last_write_failed_retry_repair_and_fail,
        test_completion_gate_narrative_after_successful_write_and_qa_safe,
        test_post_write_static_check_undefined_functions_syntax_and_degradation,
        test_sse_heartbeat_idle_and_during_429_retry_wait,
        test_sse_reconnect_replay_slimming_size_and_fidelity,
    ]
    for fn in tests:
        fn()
        print(f"PASS: {fn.__name__}")
    print(f"All {len(tests)} tests passed.")
