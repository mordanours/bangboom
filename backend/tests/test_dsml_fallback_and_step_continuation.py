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
        from app.services import agent_runner, context_builder, llm_router, sandbox_runner, tools

        return config, database, agent_runner, context_builder, llm_router, sandbox_runner, tools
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
        from app.services import agent_runner, context_builder, llm_router, sandbox_runner, tools

        return config, database, agent_runner, context_builder, llm_router, sandbox_runner, tools


config, database, agent_runner, context_builder, llm_router, sandbox_runner, tools = _ensure_imports()


class _FakeStreamResponse:
    def __init__(self, status_code: int, lines: list[str]) -> None:
        self.status_code = status_code
        self._lines = lines
        self.headers: dict[str, str] = {}

    async def aread(self) -> bytes:
        return "\n".join(self._lines).encode("utf-8")

    async def aiter_lines(self):
        for line in self._lines:
            yield line

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, tb):
        return False


class _ScriptedAsyncClient:
    def __init__(self, responses: list[_FakeStreamResponse]) -> None:
        self._responses = list(responses)

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, tb):
        return False

    def stream(self, method: str, url: str, headers: dict | None = None, json: dict | None = None):
        assert self._responses, "No scripted HTTP responses remaining"
        return self._responses.pop(0)


def _anthropic_text_chunks(chunks: list[str]) -> list[str]:
    lines = [
        "event: message_start",
        f'data: {json.dumps({"type": "message_start", "message": {"usage": {"input_tokens": 50}}})}',
    ]
    for ch in chunks:
        lines.append("event: content_block_delta")
        lines.append(
            f'data: {json.dumps({"type": "content_block_delta", "index": 0, "delta": {"type": "text_delta", "text": ch}}, ensure_ascii=False)}'
        )
    lines.extend(
        [
            "event: message_delta",
            f'data: {json.dumps({"type": "message_delta", "usage": {"output_tokens": 25}})}',
            "data: [DONE]",
        ]
    )
    return lines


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


def test_extract_dsml_fullwidth_halfwidth_and_types():
    # 1. Exact production leak format: full-width ｜ with spaces (<｜DSML｜ calls><｜DSML｜ invoke ...>)
    raw_full = (
        "已解析完 536 题，马上生成空间数据。\n"
        '<｜DSML｜ calls><｜DSML｜ invoke name="run_cloud_sandbox">'
        '<｜DSML｜ parameter name="code" string="true">print("536题")\nval = 123</｜DSML｜ parameter>'
        '<｜DSML｜ parameter name="timeout_sec" string="false">45</｜DSML｜ parameter>'
        '<｜DSML｜ parameter name="reason" string="true">写入题库</｜DSML｜ parameter>'
        "</｜DSML｜ invoke></｜DSML｜ calls>"
    )
    cleaned, calls = llm_router.extract_text_tool_calls(
        raw_full,
        allowed_tool_names={"run_cloud_sandbox", "save_artifact"},
    )
    assert cleaned == "已解析完 536 题，马上生成空间数据。"
    assert "DSML" not in cleaned
    assert len(calls) == 1
    assert calls[0].name == "run_cloud_sandbox"
    assert calls[0].arguments == {
        "code": 'print("536题")\nval = 123',
        "timeout_sec": 45,
        "reason": "写入题库",
    }
    assert isinstance(calls[0].arguments["timeout_sec"], int)

    # 2. Half-width | + standard function_calls + multiple invokes + JSON array with string="false"
    raw_half = (
        "<|DSML|function_calls>"
        '<|DSML|invoke name="patch_space_app">'
        '<|DSML|parameter name="edits" string="false">[{"target": "old", "replacement": "new"}]</|DSML|parameter>'
        '<|DSML|parameter name="summary" string="true">123</|DSML|parameter>'
        "</|DSML|invoke>"
        '<|DSML|invoke name="pc_companion_status" />'
        "</|DSML|function_calls>"
    )
    cleaned2, calls2 = llm_router.extract_text_tool_calls(raw_half)
    assert cleaned2 == ""
    assert len(calls2) == 2
    assert calls2[0].name == "patch_space_app"
    assert calls2[0].arguments == {
        "edits": [{"target": "old", "replacement": "new"}],
        "summary": "123",  # string="true" must preserve str even for numeric text
    }
    assert isinstance(calls2[0].arguments["summary"], str)
    assert calls2[1].name == "pc_companion_status"
    assert calls2[1].arguments == {}

    # 3. Mixed full-width ｜ and half-width | without outer wrapper
    raw_mixed = (
        '准备保存。<｜DSML| invoke name="save_artifact">'
        '<|DSML｜ parameter name="title" string="true">536题库</|DSML｜ parameter>'
        '<｜DSML| parameter name="content" string="true"># 题目</｜DSML| parameter>'
        "</|DSML｜ invoke>"
    )
    cleaned3, calls3 = llm_router.extract_text_tool_calls(raw_mixed)
    assert cleaned3 == "准备保存。"
    assert len(calls3) == 1
    assert calls3[0].name == "save_artifact"
    assert calls3[0].arguments == {"title": "536题库", "content": "# 题目"}


def test_extract_tool_call_xml_fenced_json_and_think_protection():
    # 1. <tool_call> JSON variant
    raw_xml = (
        "我先检索记忆。\n"
        '<tool_call>\n{"name": "memory_search", "arguments": {"query": "题库", "limit": 5}}\n</tool_call>'
    )
    cleaned, calls = llm_router.extract_text_tool_calls(raw_xml, allowed_tool_names={"memory_search"})
    assert cleaned == "我先检索记忆。"
    assert len(calls) == 1
    assert calls[0].name == "memory_search"
    assert calls[0].arguments == {"query": "题库", "limit": 5}

    # 2. Fenced ```json {"name": ...}``` matching allowed tool
    raw_fence = (
        "正在落盘。\n"
        '```json\n{"name": "save_artifact", "arguments": {"title": "报告", "content": "全文"}}\n```'
    )
    cleaned2, calls2 = llm_router.extract_text_tool_calls(raw_fence, allowed_tool_names={"save_artifact"})
    assert cleaned2 == "正在落盘。"
    assert len(calls2) == 1
    assert calls2[0].name == "save_artifact"
    assert calls2[0].arguments == {"title": "报告", "content": "全文"}

    # 3. Ordinary fenced JSON (package.json / unrelated object) MUST NOT be hijacked
    raw_normal_json = (
        "示例配置：\n"
        '```json\n{"name": "my-app", "version": "1.0.0", "scripts": {"build": "vite build"}}\n```'
    )
    cleaned3, calls3 = llm_router.extract_text_tool_calls(
        raw_normal_json,
        allowed_tool_names={"save_artifact", "run_cloud_sandbox"},
    )
    assert calls3 == []
    assert cleaned3 == raw_normal_json

    # 4. DSML inside <think>...</think> must be ignored; DSML after </think> must be parsed
    raw_think = (
        '<think>不要输出 <｜DSML｜ invoke name="fake"></｜DSML｜ invoke></think>'
        '开始写入。<｜DSML｜ invoke name="save_artifact">'
        '<｜DSML｜ parameter name="title" string="true">T</｜DSML｜ parameter>'
        '<｜DSML｜ parameter name="content" string="true">C</｜DSML｜ parameter>'
        "</｜DSML｜ invoke>"
    )
    cleaned4, calls4 = llm_router.extract_text_tool_calls(raw_think, allowed_tool_names={"save_artifact"})
    assert len(calls4) == 1
    assert calls4[0].name == "save_artifact"
    assert "<think>" in cleaned4 and "开始写入。" in cleaned4
    assert 'name="save_artifact"' not in cleaned4


def test_stream_filter_suppresses_dsml_and_passes_normal_json():
    async def _run():
        # Stream DSML split into tiny 3-char chunks through real AnthropicAdapter + llm_router.stream_turn
        full_text = (
            "正在准备写入空间。"
            '<｜DSML｜ calls><｜DSML｜ invoke name="run_cloud_sandbox">'
            '<｜DSML｜ parameter name="code" string="true">print("ok")</｜DSML｜ parameter>'
            '<｜DSML｜ parameter name="timeout_sec" string="false">55</｜DSML｜ parameter>'
            '<｜DSML｜ parameter name="reason" string="true">执行校验</｜DSML｜ parameter>'
            "</｜DSML｜ invoke></｜DSML｜ calls>"
        )
        tiny_chunks = [full_text[i : i + 3] for i in range(0, len(full_text), 3)]
        fake_resp = _FakeStreamResponse(200, _anthropic_text_chunks(tiny_chunks))

        orig_client = llm_router.httpx.AsyncClient
        orig_record_tok = llm_router.record_token_usage
        orig_record_usg = llm_router.record_usage_log
        llm_router.httpx.AsyncClient = lambda *a, **kw: _ScriptedAsyncClient([fake_resp])  # type: ignore[assignment]
        llm_router.record_token_usage = lambda *a, **kw: None
        llm_router.record_usage_log = lambda *a, **kw: None
        try:
            deltas: list[str] = []
            progresses: list[tuple[str, int]] = []

            async def _on_delta(c: str) -> None:
                deltas.append(c)

            async def _on_progress(name: str, b: int) -> None:
                progresses.append((name, b))

            provider = {
                "id": "prov_amd_ds",
                "name": "AMD DeepSeek",
                "protocol": "anthropic",
                "base_url": "https://amd.example.com",
                "api_key": "sk-test",
                "fast_model": "DeepSeek-V4.1-Flash",
                "strong_model": "DeepSeek-V4.1-Flash",
                "is_shared": False,
            }
            resp = await llm_router.stream_turn(
                messages=[{"role": "user", "content": "写空间"}],
                tools=[t for t in tools.TOOL_SPECS if t.name in {"run_cloud_sandbox", "save_artifact"}],
                provider_override=provider,
                on_delta=_on_delta,
                on_tool_progress=_on_progress,
                skip_budget_check=True,
            )
            streamed = "".join(deltas)
            assert streamed == "正在准备写入空间。", f"Leaked DSML in stream: {streamed!r}"
            assert "DSML" not in streamed
            assert resp.content == "正在准备写入空间。"
            assert len(resp.tool_calls) == 1
            assert resp.tool_calls[0].name == "run_cloud_sandbox"
            assert resp.tool_calls[0].arguments == {
                "code": 'print("ok")',
                "timeout_sec": 55,
                "reason": "执行校验",
            }
            assert any(p[0] == "run_cloud_sandbox" for p in progresses)
        finally:
            llm_router.httpx.AsyncClient = orig_client  # type: ignore[assignment]
            llm_router.record_token_usage = orig_record_tok
            llm_router.record_usage_log = orig_record_usg

        # Also verify normal JSON code fence is NOT suppressed by TextToolCallStreamFilter
        flt = llm_router.TextToolCallStreamFilter(allowed_tool_names={"save_artifact"})
        normal = '说明：\n```json\n{"name": "demo", "count": 2}\n```\n完成。'
        emitted: list[str] = []
        for i in range(0, len(normal), 4):
            texts, _ = flt.feed(normal[i : i + 4])
            emitted.extend(texts)
        tail_texts, _ = flt.flush()
        emitted.extend(tail_texts)
        assert "".join(emitted) == normal

    asyncio.run(_run())


def test_agent_runner_executes_dsml_leaked_tool_call_and_hides_leak():
    async def _run():
        with tempfile.TemporaryDirectory() as td:
            saved = _setup_isolated_db(Path(td))
            orig_stream = agent_runner.stream_turn
            orig_load = agent_runner.load_provider
            try:
                now = config.now_cst_iso()
                msg_id = database.new_id("msg")
                task_id = database.new_id("tsk")
                with database.get_conn() as conn:
                    conn.execute(
                        "INSERT INTO messages (id, space_id, task_id, role, content, attachments_json, created_at) "
                        "VALUES (?, NULL, ?, 'user', '把 536 题整理落盘成文档', '[]', ?)",
                        (msg_id, task_id, now),
                    )
                    conn.execute(
                        "INSERT INTO tasks (id, space_id, title, kind, status, steps_json, created_at) "
                        "VALUES (?, NULL, '536题落盘', 'chat_agent', 'running', '[]', ?)",
                        (task_id, now),
                    )

                turn_no = 0
                seen_tool_result: dict[str, Any] = {}

                async def fake_stream_turn(**kwargs):
                    nonlocal turn_no
                    turn_no += 1
                    if turn_no == 1:
                        # Simulate AMD DeepSeek-V4.1-Flash leaking DSML as plain text with empty tool_calls
                        leaked = (
                            "已解析完 536 题，开始落盘文档。\n"
                            '<｜DSML｜ calls><｜DSML｜ invoke name="save_artifact">'
                            '<｜DSML｜ parameter name="title" string="true">536题库汇总</｜DSML｜ parameter>'
                            '<｜DSML｜ parameter name="content" string="true"># 536题库\n第1题：测试</｜DSML｜ parameter>'
                            '<｜DSML｜ parameter name="summary" string="true">全部536题整理版</｜DSML｜ parameter>'
                            "</｜DSML｜ invoke></｜DSML｜ calls>"
                        )
                        return llm_router.LLMResponse(
                            content=leaked,
                            tool_calls=[],
                            input_tokens=100,
                            output_tokens=60,
                            model="DeepSeek-V4.1-Flash",
                            provider_id="prov_deepseek",
                        )
                    # Turn 2: verify the recovered save_artifact tool actually ran and returned ok=True
                    tool_msgs = [m for m in kwargs["messages"] if m.get("role") == "tool"]
                    assert tool_msgs, "Expected save_artifact tool result in messages"
                    seen_tool_result.update(json.loads(tool_msgs[-1]["content"]))
                    return llm_router.LLMResponse(
                        content="已将 536 题完整落盘为云盘文档《536题库汇总》。",
                        tool_calls=[],
                        input_tokens=120,
                        output_tokens=30,
                        model="DeepSeek-V4.1-Flash",
                        provider_id="prov_deepseek",
                    )

                agent_runner.stream_turn = fake_stream_turn
                agent_runner.load_provider = lambda *_a, **_kw: {
                    "id": "prov_deepseek",
                    "protocol": "anthropic",
                    "strong_model": "DeepSeek-V4.1-Flash",
                    "fast_model": "DeepSeek-V4.1-Flash",
                }

                res = await agent_runner.run_agent_task(
                    task_id=task_id,
                    space_id=None,
                    user_msg_id=msg_id,
                    provider_id="prov_deepseek",
                    transport=object(),  # type: ignore[arg-type]
                )
                assert res["status"] == "succeeded"
                assert turn_no == 2
                assert seen_tool_result.get("ok") is True
                assert seen_tool_result.get("title") == "536题库汇总"

                # Artifact must actually exist in DB
                with database.get_conn() as conn:
                    art_row = conn.execute("SELECT title FROM artifacts WHERE title = '536题库汇总'").fetchone()
                assert art_row is not None

                # Final message & SSE deltas must NEVER contain leaked DSML text
                final_content = res["message"]["content"]
                assert "DSML" not in final_content
                assert "536题库汇总" in final_content

                bus = agent_runner.get_or_create_bus(task_id)
                delta_text = "".join(str(p.get("text") or "") for ev, p in bus.history if ev == "delta")
                assert "DSML" not in delta_text
                assert any(ev == "tool_end" and p.get("tool") == "save_artifact" and p.get("status") == "done" for ev, p in bus.history)
            finally:
                agent_runner.stream_turn = orig_stream
                agent_runner.load_provider = orig_load
                _restore_db(saved)

    asyncio.run(_run())


def test_step_auto_continuation_with_summary_and_max_2_cap():
    async def _run():
        with tempfile.TemporaryDirectory() as td:
            saved = _setup_isolated_db(Path(td))
            orig_stream = agent_runner.stream_turn
            orig_load = agent_runner.load_provider
            try:
                # Verify default max_tool_steps is 30 and legacy '12' upgrades to '30' on init_db
                assert database.get_setting("max_tool_steps") == "30"
                database.set_setting("max_tool_steps", "12")
                database.init_db()
                assert database.get_setting("max_tool_steps") == "30"

                # Case A: max_tool_steps=2, task finishes during continuation round 1
                database.set_setting("max_tool_steps", "2")
                now = config.now_cst_iso()
                msg_a = database.new_id("msg")
                task_a = database.new_id("tsk")
                with database.get_conn() as conn:
                    conn.execute(
                        "INSERT INTO messages (id, space_id, task_id, role, content, attachments_json, created_at) "
                        "VALUES (?, NULL, ?, 'user', '执行长任务并落盘', '[]', ?)",
                        (msg_a, task_a, now),
                    )
                    conn.execute(
                        "INSERT INTO tasks (id, space_id, title, kind, status, steps_json, created_at) "
                        "VALUES (?, NULL, '长任务A', 'chat_agent', 'running', '[]', ?)",
                        (task_a, now),
                    )

                calls_a = 0
                saw_continuation_summary_a = False

                async def fake_stream_a(**kwargs):
                    nonlocal calls_a, saw_continuation_summary_a
                    calls_a += 1
                    if calls_a <= 2:
                        return llm_router.LLMResponse(
                            content="",
                            tool_calls=[
                                llm_router.ToolCallItem(
                                    id=f"tc_a_{calls_a}",
                                    name="memory_search",
                                    arguments={"query": f"第{calls_a}步"},
                                )
                            ],
                            input_tokens=80,
                            output_tokens=20,
                            model="fake-strong",
                            provider_id="prov_deepseek",
                        )
                    # Call 3 is step 1 of continuation 1 -> must receive continuation summary in system prompt!
                    sys_blob = "\n".join(str(m.get("content") or "") for m in kwargs["messages"] if m.get("role") == "system")
                    if "自动续跑进度摘要" in sys_blob and "第 1/2 次续跑" in sys_blob:
                        saw_continuation_summary_a = True
                    assert kwargs.get("tools") is not None
                    return llm_router.LLMResponse(
                        content="续跑后已完成落盘并交付全部结果。",
                        tool_calls=[],
                        input_tokens=90,
                        output_tokens=30,
                        model="fake-strong",
                        provider_id="prov_deepseek",
                    )

                agent_runner.stream_turn = fake_stream_a
                agent_runner.load_provider = lambda *_a, **_kw: {
                    "id": "prov_deepseek",
                    "protocol": "openai",
                    "strong_model": "fake-strong",
                    "fast_model": "fake-fast",
                }
                res_a = await agent_runner.run_agent_task(
                    task_id=task_a,
                    space_id=None,
                    user_msg_id=msg_a,
                    provider_id="prov_deepseek",
                    transport=object(),  # type: ignore[arg-type]
                )
                assert res_a["status"] == "succeeded"
                assert calls_a == 3
                assert saw_continuation_summary_a is True
                bus_a = agent_runner.get_or_create_bus(task_a)
                cont_events_a = [p for ev, p in bus_a.history if ev == "continuing"]
                assert len(cont_events_a) == 1
                assert cont_events_a[0]["continuation"] == 1
                assert cont_events_a[0]["max_continuations"] == 2
                assert "继续执行中" in cont_events_a[0]["message"]

                # Case B: task never finishes -> auto-continues at most 2 times (2 + 2 + 2 = 6 tool steps), then wrap-up
                msg_b = database.new_id("msg")
                task_b = database.new_id("tsk")
                with database.get_conn() as conn:
                    conn.execute(
                        "INSERT INTO messages (id, space_id, task_id, role, content, attachments_json, created_at) "
                        "VALUES (?, NULL, ?, 'user', '超长任务测试上限', '[]', ?)",
                        (msg_b, task_b, now),
                    )
                    conn.execute(
                        "INSERT INTO tasks (id, space_id, title, kind, status, steps_json, created_at) "
                        "VALUES (?, NULL, '超长任务B', 'chat_agent', 'running', '[]', ?)",
                        (task_b, now),
                    )

                calls_b = 0

                async def fake_stream_b(**kwargs):
                    nonlocal calls_b
                    calls_b += 1
                    if kwargs.get("tools") is not None:
                        return llm_router.LLMResponse(
                            content="",
                            tool_calls=[
                                llm_router.ToolCallItem(
                                    id=f"tc_b_{calls_b}",
                                    name="memory_search",
                                    arguments={"query": f"step_{calls_b}"},
                                )
                            ],
                            input_tokens=60,
                            output_tokens=15,
                            model="fake-strong",
                            provider_id="prov_deepseek",
                        )
                    return llm_router.LLMResponse(
                        content="已达最大续跑次数，汇总全部阶段结果。",
                        tool_calls=[],
                        input_tokens=70,
                        output_tokens=25,
                        model="fake-strong",
                        provider_id="prov_deepseek",
                    )

                agent_runner.stream_turn = fake_stream_b
                res_b = await agent_runner.run_agent_task(
                    task_id=task_b,
                    space_id=None,
                    user_msg_id=msg_b,
                    provider_id="prov_deepseek",
                    transport=object(),  # type: ignore[arg-type]
                )
                assert res_b["status"] == "succeeded"
                # 2 initial + 2 cont#1 + 2 cont#2 + 1 final wrap-up = 7 calls
                assert calls_b == 7, f"Expected 7 calls (2+2+2+wrap), got {calls_b}"
                assert len(res_b["steps"]) == 6
                bus_b = agent_runner.get_or_create_bus(task_b)
                cont_events_b = [p for ev, p in bus_b.history if ev == "continuing"]
                assert [e["continuation"] for e in cont_events_b] == [1, 2]
                assert "汇总全部阶段结果" in res_b["message"]["content"]
            finally:
                agent_runner.stream_turn = orig_stream
                agent_runner.load_provider = orig_load
                _restore_db(saved)

    asyncio.run(_run())


def test_step_cap_60_sandbox_cap_60_and_prompt_rules():
    assert agent_runner.DEFAULT_MAX_TOOL_STEPS == 30
    assert agent_runner.MAX_TOOL_STEPS_CAP == 60
    assert agent_runner.MAX_STEP_CONTINUATIONS == 2

    # Sandbox timeout cap 60s and synchronized tool description
    assert sandbox_runner._MAX_TIMEOUT_SEC == 60
    sbx_spec = next(t for t in tools.TOOL_SPECS if t.name == "run_cloud_sandbox")
    assert "60s" in sbx_spec.description
    assert "1-60" in sbx_spec.parameters["properties"]["timeout_sec"]["description"]

    # System prompt rules for both main chat and space chat
    with tempfile.TemporaryDirectory() as td:
        saved = _setup_isolated_db(Path(td))
        try:
            main_msgs = context_builder.build_agent_messages(None)
            main_sys = main_msgs[0]["content"]
            assert "必须完成最终落盘" in main_sys
            assert "优先直接调用工具写入" in main_sys

            now = config.now_cst_iso()
            with database.get_conn() as conn:
                conn.execute(
                    "INSERT INTO spaces (id, slug, name, icon, description, board_json, status, created_at, updated_at) "
                    "VALUES ('spc_test', 'test', '题库空间', 'Sparkles', '整理536题', '{}', 'active', ?, ?)",
                    (now, now),
                )
            space_msgs = context_builder.build_agent_messages("spc_test")
            space_sys = space_msgs[0]["content"]
            assert "必须完成最终落盘" in space_sys
            assert "不得以进度汇报收尾" in space_sys
            assert "优先直接调用工具写入" in space_sys
        finally:
            _restore_db(saved)


if __name__ == "__main__":
    tests = [
        test_extract_dsml_fullwidth_halfwidth_and_types,
        test_extract_tool_call_xml_fenced_json_and_think_protection,
        test_stream_filter_suppresses_dsml_and_passes_normal_json,
        test_agent_runner_executes_dsml_leaked_tool_call_and_hides_leak,
        test_step_auto_continuation_with_summary_and_max_2_cap,
        test_step_cap_60_sandbox_cap_60_and_prompt_rules,
    ]
    for fn in tests:
        fn()
        print(f"PASS: {fn.__name__}")
    print(f"All {len(tests)} tests passed.")
