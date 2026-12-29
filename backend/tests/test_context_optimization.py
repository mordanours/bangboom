from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from app import config
from app.db.database import get_conn, init_db, new_id, set_setting
from app.main import app
from app.services import agent_runner, context_builder, memory_engine, security
from app.services.llm_router import LLMResponse, ToolCallItem, estimate_messages_tokens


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
    monkeypatch.setenv("ADMIN_PASSWORD", "ctx-opt-test-pw")
    monkeypatch.delenv("FERNET_KEY", raising=False)
    monkeypatch.delenv("JWT_SECRET", raising=False)
    security.reset_rate_limiter()
    init_db()
    return data_dir


def test_compute_context_budget_layers_and_ollama_scaling():
    ollama_budget = context_builder.compute_context_budget({"protocol": "ollama", "strong_model": "qwen3.5:4b"})
    cloud_budget = context_builder.compute_context_budget({"protocol": "openai", "strong_model": "deepseek-v4-pro"})
    claude_budget = context_builder.compute_context_budget({"protocol": "anthropic", "strong_model": "claude-sonnet-4-20250514"})

    assert ollama_budget.total_window == config.OLLAMA_NUM_CTX
    assert cloud_budget.total_window == 32_000
    assert claude_budget.total_window == 48_000

    for b in (ollama_budget, cloud_budget, claude_budget):
        assert b.soft_limit < b.hard_limit < b.input_budget < b.total_window
        assert b.system_budget + b.memory_budget + b.summary_budget + b.history_budget + b.tool_result_budget == b.input_budget


def test_read_memory_layered_preserves_newest_and_relevant_auto_entries(tmp_path: Path):
    mem_file = tmp_path / "memory.md"
    manual = "# 全局记忆\n- 核心规则：东八区时间\n" + ("- 普通备忘条目内容填充。\n" * 20)
    auto_lines = [f"- [2026-10-{i:02d}] 早期自动条目 {i}：日常杂项记录" for i in range(1, 25)]
    auto_lines.append("- [2026-11-15] 部署约定：Kubernetes 集群使用国内镜像仓库 mirror.example.cn")
    auto_lines.append("- [2026-12-28] 最新决策：优先使用 SQLite FTS5 做本地记忆检索")
    mem_file.write_text(manual + "\n## 自动提炼记忆\n" + "\n".join(auto_lines) + "\n", encoding="utf-8")

    sliced = context_builder._read_memory_layered(mem_file, max_chars=750, query_text="Kubernetes 镜像仓库配置")
    assert "核心规则：东八区时间" in sliced
    assert "Kubernetes 集群使用国内镜像仓库" in sliced
    assert "最新决策：优先使用 SQLite FTS5" in sliced


def test_compact_tool_result_preserves_metadata_and_multimodal_screenshot():
    huge_payload = {
        "ok": True,
        "url": "https://example.com/article",
        "title": "长文标题",
        "content": "前文核心定义。" + ("冗余正文内容。" * 1500) + "文末最终结论。",
        "screenshot": {
            "mime": "image/jpeg",
            "data_b64": "A" * 50_000,
        },
    }
    compacted_json = context_builder.compact_tool_result_payload(huge_payload, max_tokens=600)
    parsed = json.loads(compacted_json)
    assert parsed["ok"] is True
    assert parsed["url"] == "https://example.com/article"
    assert parsed["title"] == "长文标题"
    assert parsed["screenshot"]["data_b64"] == "A" * 50_000
    assert parsed.get("_truncated") is True
    assert "前文核心定义" in parsed["content"]
    assert "文末最终结论" in parsed["content"]
    assert len(parsed["content"]) < 3000


def test_prune_messages_prioritizes_older_tool_results_and_keeps_pairing():
    budget = context_builder.compute_context_budget({"protocol": "ollama"})
    big_tool_body = json.dumps({"ok": True, "url": "https://a.test", "content": "数据" * 6000}, ensure_ascii=False)
    latest_tool_body = json.dumps({"ok": True, "url": "https://latest.test", "content": "最新结果关键内容"}, ensure_ascii=False)

    msgs = [
        {"role": "system", "content": "系统提示词"},
        {"role": "user", "content": "帮我调研两个网页"},
        {
            "role": "assistant",
            "content": "先抓取第一个网页",
            "tool_calls": [{"id": "tc_1", "name": "web_fetch", "arguments": {"url": "https://a.test"}}],
        },
        {"role": "tool", "tool_call_id": "tc_1", "content": big_tool_body},
        {
            "role": "assistant",
            "content": "再抓取最新网页",
            "tool_calls": [{"id": "tc_2", "name": "web_fetch", "arguments": {"url": "https://latest.test"}}],
        },
        {"role": "tool", "tool_call_id": "tc_2", "content": latest_tool_body},
    ]

    pruned, changed = context_builder.prune_messages_for_budget(msgs, budget, keep_recent_tool_rounds=1)
    assert changed is True
    assert estimate_messages_tokens(pruned) <= budget.soft_limit

    # Older tool result compressed, latest tool result preserved verbatim, pairing intact.
    t1 = next(m for m in pruned if m.get("tool_call_id") == "tc_1")
    t2 = next(m for m in pruned if m.get("tool_call_id") == "tc_2")
    assert json.loads(t1["content"]).get("_compacted") is True
    assert "最新结果关键内容" in t2["content"]
    assert any(m.get("role") == "assistant" and m.get("tool_calls") for m in pruned)


def test_relevance_memory_retrieval_excludes_recent_messages(isolated_env):
    now = config.now_cst_iso()
    with get_conn() as conn:
        conn.execute(
            """
            INSERT INTO messages (id, space_id, role, content, attachments_json, created_at)
            VALUES ('msg_old', NULL, 'user', '我们在南京部署了私有模型网关，端口是 18080。', '[]', ?)
            """,
            (now,),
        )
        conn.execute(
            """
            INSERT INTO messages (id, space_id, role, content, attachments_json, created_at)
            VALUES ('msg_recent', NULL, 'user', '南京私有模型网关的端口是多少？', '[]', ?)
            """,
            (now,),
        )
    memory_engine.rebuild_memory_index()

    hits = memory_engine.retrieve_relevant_memories(
        "南京私有模型网关端口",
        exclude_msg_ids={"msg_recent"},
        max_tokens=400,
    )
    hit_ids = {h["source_id"] for h in hits}
    assert "msg_old" in hit_ids
    assert "msg_recent" not in hit_ids


async def test_maybe_compress_history_token_trigger_and_structured_summary(isolated_env, monkeypatch):
    now = config.now_cst_iso()
    with get_conn() as conn:
        # Insert 12 long messages (< 24 count threshold, but > token trigger).
        for idx in range(12):
            role = "user" if idx % 2 == 0 else "assistant"
            body = f"第 {idx} 轮核心讨论：项目代号 Alpha-{idx}。" + ("详细技术论证与实验数据记录。" * 60)
            conn.execute(
                """
                INSERT INTO messages (id, space_id, role, content, attachments_json, created_at)
                VALUES (?, NULL, ?, ?, '[]', ?)
                """,
                (f"msg_tok_{idx:02d}", role, body, now),
            )

    captured_prompts: list[list[dict]] = []

    async def fake_stream_turn(**kwargs):
        captured_prompts.append(kwargs["messages"])
        return LLMResponse(
            content=(
                "### 核心事实与已确认决定\n- 项目代号 Alpha\n"
                "### 未完成任务与待跟进事项\n- 完成压测\n"
                "### 用户偏好与约束\n- 简洁中文\n"
                "### 关键实体与ID索引\n- 无\n"
                "### 阶段性进展\n- 完成初版验证"
            ),
            input_tokens=500,
            output_tokens=120,
            model="fake-fast",
            provider_id="prov_deepseek",
        )

    monkeypatch.setattr(context_builder, "stream_turn", fake_stream_turn)
    monkeypatch.setattr(memory_engine, "stream_turn", fake_stream_turn)

    compressed = await context_builder.maybe_compress_history(
        space_id=None,
        provider={"protocol": "ollama", "strong_model": "qwen3.5:4b"},
    )
    assert compressed is True
    assert "核心事实与已确认决定" in captured_prompts[0][0]["content"]
    assert "未完成任务与待跟进事项" in captured_prompts[0][0]["content"]


async def test_agent_runner_recovers_from_context_overflow_and_wraps_up_step_limit(isolated_env, monkeypatch):
    now = config.now_cst_iso()
    set_setting("max_tool_steps", "2")
    msg_id = new_id("msg")
    task_id = new_id("tsk")
    with get_conn() as conn:
        conn.execute(
            "INSERT INTO messages (id, space_id, task_id, role, content, attachments_json, created_at) VALUES (?, NULL, ?, 'user', '执行多步调研', '[]', ?)",
            (msg_id, task_id, now),
        )
        conn.execute(
            "INSERT INTO tasks (id, space_id, title, kind, status, steps_json, created_at) VALUES (?, NULL, '多步调研', 'chat_agent', 'running', '[]', ?)",
            (task_id, now),
        )

    call_idx = 0

    async def fake_stream_turn(**kwargs):
        nonlocal call_idx
        call_idx += 1
        if call_idx == 1:
            return LLMResponse(
                content="",
                tool_calls=[ToolCallItem(id="tc_1", name="memory_search", arguments={"query": "调研"})],
                input_tokens=100,
                output_tokens=30,
                model="fake-strong",
                provider_id="prov_deepseek",
            )
        if call_idx == 2:
            # Step 2 first attempt hits context overflow -> runner compacts & retries!
            raise RuntimeError("OpenAI 兼容接口返回 HTTP 400: maximum context length exceeded")
        if call_idx == 3:
            # Retry of step 2 succeeds with another tool call -> exhausts max_tool_steps=2
            return LLMResponse(
                content="",
                tool_calls=[ToolCallItem(id="tc_2", name="memory_search", arguments={"query": "复盘"})],
                input_tokens=80,
                output_tokens=30,
                model="fake-strong",
                provider_id="prov_deepseek",
            )
        # Call 4 is the graceful wrap-up synthesis turn (tools=None)!
        assert kwargs.get("tools") is None
        return LLMResponse(
            content="已完成两轮检索，整理出阶段性结论与后续建议。",
            input_tokens=90,
            output_tokens=50,
            model="fake-strong",
            provider_id="prov_deepseek",
        )

    monkeypatch.setattr(agent_runner, "stream_turn", fake_stream_turn)
    monkeypatch.setattr(agent_runner, "MAX_STEP_CONTINUATIONS", 0)
    res = await agent_runner.run_agent_task(
        task_id=task_id,
        space_id=None,
        user_msg_id=msg_id,
        provider_id="prov_deepseek",
        transport=httpx.MockTransport(lambda _req: httpx.Response(200)),
    )
    assert res["status"] == "succeeded"
    assert "阶段性结论与后续建议" in res["message"]["content"]
    assert call_idx == 4


def test_settings_api_drops_removed_budget_fields_but_keeps_other_settings(isolated_env):
    with TestClient(app) as client:
        tok = client.post("/api/auth/login", json={"password": "ctx-opt-test-pw"}).json()["access_token"]
        headers = {"Authorization": f"Bearer {tok}"}

        res = client.get("/api/settings", headers=headers)
        assert res.status_code == 200
        body = res.json()
        assert "daily_token_cap" not in body
        assert "max_tool_steps" not in body
        assert "profile_md" in body
        assert "providers" in body

        upd = client.put("/api/settings", headers=headers, json={"search_provider": "deepseek"})
        assert upd.status_code == 200
        assert upd.json()["search_provider"] == "deepseek"
