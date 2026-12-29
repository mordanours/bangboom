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
        from app.services import agent_runner, artifacts_store, context_builder, llm_router, sandbox_runner, tools

        return config, database, agent_runner, artifacts_store, context_builder, llm_router, sandbox_runner, tools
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
        from app.services import agent_runner, artifacts_store, context_builder, llm_router, sandbox_runner, tools

        return config, database, agent_runner, artifacts_store, context_builder, llm_router, sandbox_runner, tools


config, database, agent_runner, artifacts_store, context_builder, llm_router, sandbox_runner, tools = _ensure_imports()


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
        f'data: {json.dumps({"type": "message_start", "message": {"usage": {"input_tokens": 80}}})}',
    ]
    for ch in chunks:
        lines.append("event: content_block_delta")
        lines.append(
            f'data: {json.dumps({"type": "content_block_delta", "index": 0, "delta": {"type": "text_delta", "text": ch}}, ensure_ascii=False)}'
        )
    lines.extend(
        [
            "event: message_delta",
            f'data: {json.dumps({"type": "message_delta", "usage": {"output_tokens": 40}})}',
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


def test_sandbox_out_dir_persists_large_artifacts_to_current_space():
    async def _run():
        with tempfile.TemporaryDirectory() as td:
            saved = _setup_isolated_db(Path(td))
            try:
                now = config.now_cst_iso()
                with database.get_conn() as conn:
                    conn.execute(
                        "INSERT INTO spaces (id, slug, name, icon, description, board_json, status, created_at, updated_at) "
                        "VALUES ('spc_bank', 'qbank', '536题库空间', 'BookOpen', '题库解析', '{}', 'active', ?, ?)",
                        (now, now),
                    )

                # Seed 3 existing artifacts to verify mounted_files does NOT crowd out output
                for i in range(3):
                    artifacts_store.save_uploaded_artifact(
                        filename=f"source_{i}.txt",
                        data=f"source content {i}".encode("utf-8"),
                        space_id="spc_bank",
                        user_id="usr_admin",
                    )

                # Simulate parsing a 536-question (~64KB+) bank and writing directly to ./out/
                code = (
                    "import json, os\n"
                    "assert os.path.isdir('./out'), './out must exist'\n"
                    "questions = [{'id': i, 'q': f'第{i}题：测试题目内容' + 'X'*80, 'ans': 'A'} for i in range(1, 537)]\n"
                    "with open('./out/questions_536.json', 'w', encoding='utf-8') as f:\n"
                    "    json.dump(questions, f, ensure_ascii=False)\n"
                    "os.makedirs('./out/reports', exist_ok=True)\n"
                    "with open('./out/reports/summary.md', 'w', encoding='utf-8') as f:\n"
                    "    f.write('# 536 题解析汇总\\n共 536 题\\n')\n"
                    "# Symlink inside ./out/ must be ignored for safety\n"
                    "try:\n"
                    "    os.symlink('/etc/hosts', './out/evil_link.txt')\n"
                    "except OSError:\n"
                    "    pass\n"
                    "print('DONE_COUNT=536')\n"
                )
                res = await sandbox_runner.run_cloud_sandbox(
                    code=code,
                    timeout_sec=15,
                    task_id="tsk_out_536",
                    user_id="usr_admin",
                    space_id="spc_bank",
                )
                assert res["ok"] is True, res
                assert "DONE_COUNT=536" in res["stdout"]
                assert "mounted_files" not in res
                assert res["mounted_files_count"] == 3

                saved_arts = res.get("saved_artifacts") or []
                assert len(saved_arts) == 2, f"Expected 2 saved artifacts (symlink skipped), got {saved_arts}"
                by_path = {a["out_path"]: a for a in saved_arts}
                assert "./out/questions_536.json" in by_path
                assert "./out/reports/summary.md" in by_path

                q_art = by_path["./out/questions_536.json"]
                assert q_art["artifact_id"].startswith("art_")
                assert q_art["title"] == "questions_536"
                assert q_art["size_bytes"] > 60_000
                assert q_art["space_id"] == "spc_bank"

                # Verify persisted in DB & readable on disk even after sandbox_tmp cleanup
                assert not (config.DATA_DIR / "sandbox_tmp" / "tsk_out_536").exists()
                rec = artifacts_store.get_artifact_record(q_art["artifact_id"], user_id="usr_admin")
                assert rec is not None
                assert rec["space_id"] == "spc_bank"
                assert rec["source_type"] == "agent_generated"
                abs_p = artifacts_store.resolve_safe_path(rec["rel_path"], user_id="usr_admin")
                loaded = json.loads(abs_p.read_text(encoding="utf-8"))
                assert len(loaded) == 536
                assert loaded[-1]["id"] == 536

                # Non-zero exit must NOT persist partial files from ./out/
                fail_code = (
                    "open('./out/partial_broken.txt', 'w').write('broken')\n"
                    "raise RuntimeError('boom')\n"
                )
                res_fail = await sandbox_runner.run_cloud_sandbox(
                    code=fail_code,
                    timeout_sec=10,
                    task_id="tsk_out_fail",
                    user_id="usr_admin",
                    space_id="spc_bank",
                )
                assert res_fail["ok"] is False
                assert res_fail["saved_artifacts"] == []

                # Auto-authorized tool execution attaches artifact_created cards and omits mounted_files
                tools.grant_space_action(space_id="spc_bank", action_type="run_cloud_sandbox", user_id="usr_admin")
                ctx = tools.ToolExecContext(task_id="tsk_tool_out", current_space_id="spc_bank")
                with config.user_scope("usr_admin"):
                    tool_res = await tools.execute_tool(
                        "run_cloud_sandbox",
                        {
                            "code": "open('./out/tool_note.md', 'w', encoding='utf-8').write('# Hello Out')\nprint('ok')",
                            "reason": "test tool out channel",
                        },
                        ctx,
                    )
                assert tool_res["ok"] is True
                assert "mounted_files" not in tool_res
                assert len(tool_res["saved_artifacts"]) == 1
                assert any(c.get("card_type") == "artifact_created" and c.get("title") == "tool_note" for c in ctx.attachments)
                assert any(ev == "artifact_created" for ev, _ in ctx.events)

                # Tool description clearly guides ./out/ persistence
                sbx_spec = next(t for t in tools.TOOL_SPECS if t.name == "run_cloud_sandbox")
                assert "./out/" in sbx_spec.description
                assert "saved_artifacts" in sbx_spec.description
                assert "不要" in sbx_spec.parameters["properties"]["code"]["description"] or "stdout" in sbx_spec.description
            finally:
                _restore_db(saved)

    asyncio.run(_run())


def test_stdout_limit_truncation_hint_and_mounted_files_excluded_from_compaction():
    async def _run():
        with tempfile.TemporaryDirectory() as td:
            saved = _setup_isolated_db(Path(td))
            try:
                assert sandbox_runner._MAX_OUTPUT_CHARS == 20000

                # 1. 15,000 chars fits cleanly without truncation
                res_15k = await sandbox_runner.run_cloud_sandbox(
                    code="print('A' * 15000)",
                    timeout_sec=10,
                    task_id="tsk_15k",
                    user_id="usr_admin",
                )
                assert res_15k["ok"] is True
                assert res_15k["stdout_truncated"] is False
                assert len(res_15k["stdout"].strip()) == 15000

                # 2. 25,000 chars truncates at 20,000 with explicit ./out/ guidance
                res_25k = await sandbox_runner.run_cloud_sandbox(
                    code="print('B' * 25000)",
                    timeout_sec=10,
                    task_id="tsk_25k",
                    user_id="usr_admin",
                )
                assert res_25k["ok"] is True
                assert res_25k["stdout_truncated"] is True
                assert "./out/" in res_25k["stdout"]
                assert "./out/" in res_25k.get("truncation_hint", "")
                assert "mounted_files" not in res_25k

                # 3. compact_tool_result_payload excludes mounted_files, preserves saved_artifacts, and keeps ./out/ hint
                bloated_payload = {
                    "ok": True,
                    "stdout": "X" * 18000,
                    "stdout_truncated": False,
                    "mounted_files": [
                        {"artifact_id": f"art_{i}", "filename": f"file_{i}.docx", "path": f"./files/file_{i}.docx", "size_bytes": 12345}
                        for i in range(30)
                    ],
                    "mounted_files_count": 30,
                    "saved_artifacts": [
                        {"artifact_id": "art_saved_1", "title": "questions_536", "size_bytes": 65432}
                    ],
                }
                compacted = json.loads(
                    context_builder.compact_tool_result_payload(bloated_payload, max_tokens=800)
                )
                assert "mounted_files" not in compacted
                assert compacted["saved_artifacts"] == bloated_payload["saved_artifacts"]
                assert compacted.get("stdout_truncated") is True
                assert "./out/" in compacted.get("truncation_hint", "")
                if "stdout" in compacted:
                    assert "./out/" in compacted["stdout"]

                # 4. Medium stdout + huge mounted_files: stripping mounted_files prevents unnecessary stdout truncation!
                medium_payload = {
                    "ok": True,
                    "stdout": "KEEP_ALL_" + ("Y" * 1000) + "_END",
                    "mounted_files": [
                        {"artifact_id": f"art_{i}", "title": "长标题" * 20, "path": f"./files/long_{i}.docx"}
                        for i in range(30)
                    ],
                }
                compacted_med = json.loads(
                    context_builder.compact_tool_result_payload(medium_payload, max_tokens=1200)
                )
                assert "mounted_files" not in compacted_med
                assert compacted_med["stdout"] == medium_payload["stdout"]
                assert compacted_med.get("_truncated") is not True
            finally:
                _restore_db(saved)

    asyncio.run(_run())


def test_sandbox_circuit_breaker_consecutive_limit_and_duplicate_code():
    async def _run():
        with tempfile.TemporaryDirectory() as td:
            saved = _setup_isolated_db(Path(td))
            orig_stream = agent_runner.stream_turn
            orig_load = agent_runner.load_provider
            orig_max_cb = agent_runner.SANDBOX_MAX_CONSECUTIVE_CALLS
            try:
                now = config.now_cst_iso()
                tools.grant_space_action(space_id=None, action_type="run_cloud_sandbox", user_id="usr_admin")
                agent_runner.load_provider = lambda *_a, **_kw: {
                    "id": "prov_deepseek",
                    "protocol": "openai",
                    "strong_model": "fake-strong",
                    "fast_model": "fake-fast",
                }

                # Case A: Consecutive limit (> 8 calls, tested with default 8 -> trips on 9th)
                assert orig_max_cb == 8
                msg_a = database.new_id("msg")
                task_a = database.new_id("tsk")
                with database.get_conn() as conn:
                    conn.execute(
                        "INSERT INTO messages (id, space_id, task_id, role, content, attachments_json, created_at) "
                        "VALUES (?, NULL, ?, 'user', '分段读取题库', '[]', ?)",
                        (msg_a, task_a, now),
                    )
                    conn.execute(
                        "INSERT INTO tasks (id, space_id, title, kind, status, steps_json, created_at) "
                        "VALUES (?, NULL, '熔断-连续次数', 'chat_agent', 'running', '[]', ?)",
                        (task_a, now),
                    )

                call_a = 0
                saw_cb_wrap_a = False

                async def fake_stream_consecutive(**kwargs):
                    nonlocal call_a, saw_cb_wrap_a
                    call_a += 1
                    if kwargs.get("tools") is None:
                        sys_txt = "\n".join(str(m.get("content") or "") for m in kwargs["messages"] if m.get("role") == "system")
                        saw_cb_wrap_a = "沙箱熔断" in sys_txt
                        return llm_router.LLMResponse(
                            content="已触发沙箱连续调用熔断，卡点在于分段打印 stdout，建议改用 ./out/ 落盘。",
                            tool_calls=[],
                            input_tokens=50,
                            output_tokens=30,
                            model="fake-strong",
                            provider_id="prov_deepseek",
                        )
                    return llm_router.LLMResponse(
                        content="",
                        tool_calls=[
                            llm_router.ToolCallItem(
                                id=f"tc_sbx_{call_a}",
                                name="run_cloud_sandbox",
                                arguments={"code": f"print('chunk_{call_a}')", "reason": f"取第{call_a}段"},
                            )
                        ],
                        input_tokens=50,
                        output_tokens=20,
                        model="fake-strong",
                        provider_id="prov_deepseek",
                    )

                agent_runner.stream_turn = fake_stream_consecutive
                res_a = await agent_runner.run_agent_task(
                    task_id=task_a,
                    space_id=None,
                    user_msg_id=msg_a,
                    provider_id="prov_deepseek",
                    transport=object(),  # type: ignore[arg-type]
                )
                assert res_a["status"] == "succeeded"
                # 8 executed + 1 tripped on 9th + 1 wrap-up = 10 LLM calls total
                assert call_a == 10, f"Expected 10 calls (8 ok + 9th tripped + wrap-up), got {call_a}"
                assert saw_cb_wrap_a is True
                done_sbx = [s for s in res_a["steps"] if s["tool"] == "run_cloud_sandbox" and s["status"] == "done"]
                err_sbx = [s for s in res_a["steps"] if s["tool"] == "run_cloud_sandbox" and s["status"] == "error"]
                assert len(done_sbx) == 8
                assert len(err_sbx) == 1
                assert "熔断" in err_sbx[0]["summary"]
                assert "卡点" in res_a["message"]["content"]

                # Case B: Duplicate identical code (whitespace/CRLF normalized) trips immediately on 2nd call
                msg_b = database.new_id("msg")
                task_b = database.new_id("tsk")
                with database.get_conn() as conn:
                    conn.execute(
                        "INSERT INTO messages (id, space_id, task_id, role, content, attachments_json, created_at) "
                        "VALUES (?, NULL, ?, 'user', '重复脚本测试', '[]', ?)",
                        (msg_b, task_b, now),
                    )
                    conn.execute(
                        "INSERT INTO tasks (id, space_id, title, kind, status, steps_json, created_at) "
                        "VALUES (?, NULL, '熔断-重复代码', 'chat_agent', 'running', '[]', ?)",
                        (task_b, now),
                    )

                call_b = 0

                async def fake_stream_duplicate(**kwargs):
                    nonlocal call_b
                    call_b += 1
                    if kwargs.get("tools") is None:
                        # Simulate wrap-up failure to verify deterministic fallback blocker report!
                        raise RuntimeError("wrap-up unavailable")
                    code_variant = "print('same_script')\n" if call_b == 1 else "  print('same_script')\r\n  "
                    return llm_router.LLMResponse(
                        content="",
                        tool_calls=[
                            llm_router.ToolCallItem(
                                id=f"tc_dup_{call_b}",
                                name="run_cloud_sandbox",
                                arguments={"code": code_variant, "reason": "重复执行"},
                            )
                        ],
                        input_tokens=40,
                        output_tokens=20,
                        model="fake-strong",
                        provider_id="prov_deepseek",
                    )

                agent_runner.stream_turn = fake_stream_duplicate
                res_b = await agent_runner.run_agent_task(
                    task_id=task_b,
                    space_id=None,
                    user_msg_id=msg_b,
                    provider_id="prov_deepseek",
                    transport=object(),  # type: ignore[arg-type]
                )
                assert res_b["status"] == "succeeded"
                assert call_b == 3, f"Expected 3 calls (1 ok + 2nd dup tripped + wrap-up attempt), got {call_b}"
                assert len(res_b["steps"]) == 2
                assert res_b["steps"][0]["status"] == "done"
                assert res_b["steps"][1]["status"] == "error"
                assert "重复执行" in res_b["steps"][1]["summary"]
                assert "已自动停止执行" in res_b["message"]["content"]
                assert "./out/" in res_b["message"]["content"]
            finally:
                agent_runner.stream_turn = orig_stream
                agent_runner.load_provider = orig_load
                agent_runner.SANDBOX_MAX_CONSECUTIVE_CALLS = orig_max_cb
                _restore_db(saved)

    asyncio.run(_run())


def test_dsml_mid_stream_leak_after_long_output_and_truncated_or_no_tools():
    async def _run():
        # 1. Long prose (> 4000 chars) + normal ```json block + mid-stream DSML + trailing prose in tiny chunks
        long_prose = "以下是题库分析说明：\n" + ("这是详细的背景分析段落与校验摘要。" * 240) + "\n"
        normal_json_block = '```json\n{"total_questions": 536, "chapters": ["第一章", "第二章"]}\n```\n'
        mid_dsml = (
            '<｜DSML｜ function_calls>'
            '<｜DSML｜ invoke name="save_artifact">'
            '<｜DSML｜ parameter name="title" string="true">536题总结</｜DSML｜ parameter>'
            '<｜DSML｜ parameter name="content_md" string="true"># 536题</｜DSML｜ parameter>'
            '</｜DSML｜ invoke>'
            '</｜DSML｜ function_calls>'
        )
        trailing_prose = "\n以上为最终说明。"
        full_stream = long_prose + normal_json_block + mid_dsml + trailing_prose
        tiny_chunks = [full_stream[i : i + 5] for i in range(0, len(full_stream), 5)]

        fake_resp = _FakeStreamResponse(200, _anthropic_text_chunks(tiny_chunks))
        orig_client = llm_router.httpx.AsyncClient
        orig_record_tok = llm_router.record_token_usage
        orig_record_usg = llm_router.record_usage_log
        llm_router.httpx.AsyncClient = lambda *a, **kw: _ScriptedAsyncClient([fake_resp])  # type: ignore[assignment]
        llm_router.record_token_usage = lambda *a, **kw: None
        llm_router.record_usage_log = lambda *a, **kw: None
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
        try:
            deltas: list[str] = []

            async def _on_delta(c: str) -> None:
                deltas.append(c)

            resp = await llm_router.stream_turn(
                messages=[{"role": "user", "content": "整理536题"}],
                tools=[t for t in tools.TOOL_SPECS if t.name in {"save_artifact", "run_cloud_sandbox"}],
                provider_override=provider,
                on_delta=_on_delta,
                skip_budget_check=True,
            )
            streamed = "".join(deltas)
            assert "DSML" not in streamed, f"DSML leaked mid-stream: {streamed[-300:]!r}"
            assert "DSML" not in resp.content
            assert "total_questions" in streamed
            assert "以上为最终说明。" in streamed
            assert len(resp.tool_calls) == 1
            assert resp.tool_calls[0].name == "save_artifact"
            assert resp.tool_calls[0].arguments["title"] == "536题总结"

            # 2. Truncated DSML at EOF after long output (unclosed parameter due to max_tokens cutoff)
            trunc_stream = (
                long_prose
                + '<｜DSML｜function_calls><｜DSML｜invoke name="save_artifact">'
                + '<｜DSML｜parameter name="content_md" string="true">被截断的长内容没有闭合标签...'
            )
            trunc_chunks = [trunc_stream[i : i + 7] for i in range(0, len(trunc_stream), 7)]
            fake_trunc = _FakeStreamResponse(200, _anthropic_text_chunks(trunc_chunks))
            llm_router.httpx.AsyncClient = lambda *a, **kw: _ScriptedAsyncClient([fake_trunc])  # type: ignore[assignment]
            deltas_trunc: list[str] = []

            async def _on_delta_trunc(c: str) -> None:
                deltas_trunc.append(c)

            resp_trunc = await llm_router.stream_turn(
                messages=[{"role": "user", "content": "输出长文"}],
                tools=[t for t in tools.TOOL_SPECS if t.name in {"save_artifact"}],
                provider_override=provider,
                on_delta=_on_delta_trunc,
                skip_budget_check=True,
            )
            assert "DSML" not in "".join(deltas_trunc)
            assert "DSML" not in resp_trunc.content
            assert "被截断的长内容" not in "".join(deltas_trunc)
            # Must NOT execute a corrupted empty-args tool call from truncated parameter
            assert resp_trunc.tool_calls == []

            # 3. tools=None wrap-up turn leaking DSML after long output must STILL strip DSML mid-stream!
            wrap_leak = (
                "汇总如下：" + ("条目数据正常。" * 150)
                + '<｜DSML｜calls><｜DSML｜invoke name="run_cloud_sandbox">'
                + '<｜DSML｜parameter name="code" string="true">print(1)</｜DSML｜parameter>'
                + "</｜DSML｜invoke></｜DSML｜calls>"
                + "\n汇报结束。"
            )
            wrap_chunks = [wrap_leak[i : i + 6] for i in range(0, len(wrap_leak), 6)]
            fake_wrap = _FakeStreamResponse(200, _anthropic_text_chunks(wrap_chunks))
            llm_router.httpx.AsyncClient = lambda *a, **kw: _ScriptedAsyncClient([fake_wrap])  # type: ignore[assignment]
            deltas_wrap: list[str] = []

            async def _on_delta_wrap(c: str) -> None:
                deltas_wrap.append(c)

            resp_wrap = await llm_router.stream_turn(
                messages=[{"role": "user", "content": "汇总"}],
                tools=None,
                provider_override=provider,
                on_delta=_on_delta_wrap,
                skip_budget_check=True,
            )
            assert "DSML" not in "".join(deltas_wrap)
            assert "DSML" not in resp_wrap.content
            assert "汇报结束。" in "".join(deltas_wrap)
            assert resp_wrap.tool_calls == []
        finally:
            llm_router.httpx.AsyncClient = orig_client  # type: ignore[assignment]
            llm_router.record_token_usage = orig_record_tok
            llm_router.record_usage_log = orig_record_usg

        # 4. Unclosed ```json fence followed directly by mid-stream DSML + dangling closing tags
        flt = llm_router.TextToolCallStreamFilter(allowed_tool_names={"save_artifact"})
        tricky = (
            '示例：\n```json\n{"a": 1}\n'
            '<｜DSML｜function_calls><｜DSML｜invoke name="save_artifact">'
            '<｜DSML｜parameter name="title" string="true">T</｜DSML｜parameter>'
            "</｜DSML｜invoke></｜DSML｜function_calls>"
            "</｜DSML｜calls>后续正文。"
        )
        out_parts: list[str] = []
        for i in range(0, len(tricky), 4):
            texts, _ = flt.feed(tricky[i : i + 4])
            out_parts.extend(texts)
        tail_texts, _ = flt.flush()
        out_parts.extend(tail_texts)
        joined = "".join(out_parts)
        assert "DSML" not in joined, f"DSML leaked from unclosed fence / dangling tag: {joined!r}"
        assert "后续正文。" in joined

    asyncio.run(_run())


if __name__ == "__main__":
    tests = [
        test_sandbox_out_dir_persists_large_artifacts_to_current_space,
        test_stdout_limit_truncation_hint_and_mounted_files_excluded_from_compaction,
        test_sandbox_circuit_breaker_consecutive_limit_and_duplicate_code,
        test_dsml_mid_stream_leak_after_long_output_and_truncated_or_no_tools,
    ]
    for fn in tests:
        fn()
        print(f"PASS: {fn.__name__}")
    print(f"All {len(tests)} tests passed.")
