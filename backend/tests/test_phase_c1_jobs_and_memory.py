from __future__ import annotations

import json
import re
from datetime import datetime, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app import config
from app.db.database import get_conn, init_db, new_id, set_setting
from app.main import app
from app.services import memory_engine, scheduled_jobs, scheduler
from app.services.artifacts_store import create_markdown_artifact, delete_artifact_hard
from app.services.connectors import create_connector
from app.services.llm_router import LLMResponse, ToolCallItem
from app.services.tools import ToolExecContext, execute_tool


@pytest.fixture()
def isolated_env(tmp_path, monkeypatch):
    from app.services import security

    data_dir = tmp_path / "data"
    monkeypatch.setattr(config, "DATA_DIR", data_dir)
    monkeypatch.setattr(config, "DB_DIR", data_dir / "db")
    monkeypatch.setattr(config, "DB_PATH", data_dir / "db" / "muse.sqlite")
    monkeypatch.setattr(config, "FILES_DIR", data_dir / "files")
    monkeypatch.setattr(config, "GENERAL_FILES_DIR", data_dir / "files" / "general")
    monkeypatch.setattr(config, "SPACES_FILES_DIR", data_dir / "files" / "spaces")
    monkeypatch.setattr(config, "MEMORY_DIR", data_dir / "memory")
    monkeypatch.setattr(config, "PROFILE_PATH", data_dir / "memory" / "profile.md")
    monkeypatch.setattr(config, "PERSONA_PATH", data_dir / "memory" / "persona.md")
    monkeypatch.setattr(config, "GLOBAL_MEMORY_PATH", data_dir / "memory" / "memory.md")
    monkeypatch.setenv("ADMIN_PASSWORD", "phase-c1-test-pw")
    monkeypatch.setenv("JWT_SECRET", "phase-c1-jwt-secret-value-for-testing-1234567890")
    monkeypatch.setenv("FERNET_KEY", "phase-c1-fernet-passphrase-for-c1-tests")
    security.reset_rate_limiter()
    init_db()
    return data_dir


def _auth_headers(client: TestClient) -> dict[str, str]:
    resp = client.post("/api/auth/login", json={"password": "phase-c1-test-pw"})
    assert resp.status_code == 200, resp.text
    return {"Authorization": f"Bearer {resp.json()['access_token']}"}


def _seed_space(slug: str = "world-models", name: str = "世界模型研究") -> str:
    sp_id = new_id("spc")
    now = config.now_cst_iso()
    with get_conn() as conn:
        conn.execute(
            """
            INSERT INTO spaces (id, slug, name, icon, description, board_json, status, created_at, updated_at)
            VALUES (?, ?, ?, 'Sparkles', '世界模型与具身智能调研', '{}', 'active', ?, ?)
            """,
            (sp_id, slug, name, now, now),
        )
    return sp_id


def test_memory_fts_cjk_english_and_secret_scrub(isolated_env):
    sp_id = _seed_space()
    now = config.now_cst_iso()

    # Seed messages (including a secret that MUST be scrubbed before entering FTS5)
    with get_conn() as conn:
        conn.execute(
            """
            INSERT INTO messages (id, space_id, role, content, attachments_json, created_at)
            VALUES (?, NULL, 'user', ?, '[]', ?)
            """,
            ("msg_cjk1", "请记住我们决定了使用 DeepSeek 搜索，单价每千次5元，且明晚8点复盘世界模型调研。", now),
        )
        conn.execute(
            """
            INSERT INTO messages (id, space_id, role, content, attachments_json, created_at)
            VALUES (?, ?, 'assistant', ?, '[]', ?)
            """,
            ("msg_sec1", sp_id, "误贴了密钥 sk-SecretLiveKey1234567890abcd 和 ghp_SuperSecretToken9876543210 不要保存。", now),
        )
        conn.execute(
            """
            INSERT INTO progress_lessons (id, space_id, task_title, step_title, mistake, rule, scope, created_at)
            VALUES ('les_01', ?, '微应用构建', '校验弹窗', '调用了 confirm()', 'iframe 沙箱内严禁使用 confirm 弹窗', 'project', ?)
            """,
            (sp_id, now),
        )

    art = create_markdown_artifact(
        title="宽基指数定投纪律",
        content_md="# 纪律\n大跌加仓只适用于宽基指数，采用低成本吸筹策略。",
        summary="宽基定投策略",
        space_id=sp_id,
    )

    counts = memory_engine.rebuild_memory_index()
    assert counts["message"] == 2
    assert counts["artifact"] == 1
    assert counts["lesson"] == 1

    # CJK multi-char phrase search
    r_cjk = memory_engine.memory_search("世界模型")
    assert r_cjk["ok"] is True
    assert r_cjk["mode"] == "fts5"
    assert any(x["source_id"] == "msg_cjk1" for x in r_cjk["results"])

    # 2-char CJK word search
    r_2char = memory_engine.memory_search("复盘")
    assert any(x["source_id"] == "msg_cjk1" for x in r_2char["results"])

    # English search
    r_en = memory_engine.memory_search("DeepSeek")
    assert any(x["source_id"] == "msg_cjk1" for x in r_en["results"])

    # Artifact content search + space filter
    r_art = memory_engine.memory_search("低成本吸筹", space_id=sp_id, source_types=["artifact"])
    assert r_art["count"] == 1
    assert r_art["results"][0]["source_id"] == art["id"]

    # Lesson recall
    r_les = memory_engine.memory_search("沙箱 confirm", source_types=["lesson"])
    assert r_les["count"] == 1
    assert r_les["results"][0]["source_id"] == "les_01"

    # Special punctuation must not trigger FTS5 syntax error
    r_punct = memory_engine.memory_search('DeepSeek: "quoted" * (test) - bad')
    assert r_punct["ok"] is True

    # Secrets must be scrubbed inside memory_fts
    with get_conn() as conn:
        raw_rows = conn.execute("SELECT raw_body, search_tokens FROM memory_fts").fetchall()
    joined = "\n".join(f"{r['raw_body']} {r['search_tokens']}" for r in raw_rows)
    assert "SecretLiveKey1234567890abcd" not in joined
    assert "SuperSecretToken9876543210" not in joined

    # Deleting artifact removes it from FTS5
    delete_artifact_hard(art["id"])
    r_after_del = memory_engine.memory_search("低成本吸筹", source_types=["artifact"])
    assert r_after_del["count"] == 0


async def test_memory_auto_distillation_and_dedup(isolated_env, monkeypatch):
    sp_id = _seed_space(slug="study-plan", name="学习计划")
    mem_file = isolated_env / "memory" / "memory.md"
    mem_file.write_text("# 全局记忆\n- 偏好中文回答\n", encoding="utf-8")

    # Deterministic dedup + max_chars trimming
    added = memory_engine.append_deduped_memory_bullets(
        mem_file,
        ["偏好中文回答", "每天早上 8 点收 AI 晨报", "每天早上 8 点收 AI 晨报！", "使用东八区时间", "第3条唯一记忆", "第4条应被截断上限"],
        max_chars=400,
        date_tag="2026-12-28",
    )
    assert len(added) == 3  # 2 duplicates skipped; 4th unique capped by MAX_DISTILLED_BULLETS=3
    assert "第4条应被截断上限" not in added
    assert "每天早上 8 点收 AI 晨报" in mem_file.read_text(encoding="utf-8")

    # Trim oldest auto lines when max_chars exceeded
    long_added = memory_engine.append_deduped_memory_bullets(
        mem_file,
        ["A" * 180, "B" * 180],
        max_chars=300,
        date_tag="2026-12-28",
    )
    assert long_added
    assert len(mem_file.read_text(encoding="utf-8")) <= 300
    assert "# 全局记忆" in mem_file.read_text(encoding="utf-8")

    # LLM-driven batch distillation writes & indexes into FTS5
    async def fake_stream_turn(**_kwargs):
        return LLMResponse(
            content=json.dumps(
                [
                    {"target": "profile", "bullet": "主力云端主机为 4C 3.6GiB 国内节点"},
                    {"target": "space_memory", "bullet": "复习重点聚焦具身世界模型评测基准"},
                ],
                ensure_ascii=False,
            ),
            input_tokens=100,
            output_tokens=40,
            model="fake-fast",
            provider_id="prov_deepseek",
        )

    monkeypatch.setattr(memory_engine, "stream_turn", fake_stream_turn)
    written = await memory_engine.distill_memory_from_batch(
        [{"role": "user", "content": "我的服务器是 4C 3.6GiB，这个空间重点复习具身世界模型评测基准"}],
        space_id=sp_id,
    )
    assert len(written["profile"]) == 1
    assert len(written["space_memory"]) == 1

    # Immediately searchable via memory_search
    hit = memory_engine.memory_search("评测基准", space_id=sp_id, source_types=["space_memory"])
    assert hit["count"] == 1


def test_scheduled_jobs_crud_validation_and_rest_api(isolated_env):
    with TestClient(app) as client:
        # Unauthenticated blocked
        assert client.get("/api/jobs").status_code == 401
        headers = _auth_headers(client)

        # Reject invalid or <5min cron (anti-burn guard)
        r_bad = client.post(
            "/api/jobs",
            headers=headers,
            json={"name": "Too fast", "prompt": "hi", "cron_expr": "* * * * *"},
        )
        assert r_bad.status_code == 400
        assert "5 分钟" in r_bad.json()["detail"]

        r_bad2 = client.post(
            "/api/jobs",
            headers=headers,
            json={"name": "Bad", "prompt": "hi", "cron_expr": "not a cron"},
        )
        assert r_bad2.status_code == 400

        # Valid create
        r_ok = client.post(
            "/api/jobs",
            headers=headers,
            json={
                "name": "每日 AI 早报",
                "prompt": "汇总过去 24h 重要 AI 进展",
                "cron_expr": "0 8 * * *",
                "notify_on_change_only": True,
                "max_tokens_per_run": 15000,
            },
        )
        assert r_ok.status_code == 200, r_ok.text
        job = r_ok.json()
        assert job["enabled"] is True
        assert job["notify_on_change_only"] is True
        assert job["max_tokens_per_run"] == 15000

        # Activity endpoint exposes scheduled_jobs and active_jobs count
        act = client.get("/api/activity", headers=headers).json()
        assert act["counts"]["active_jobs"] == 1
        assert len(act["scheduled_jobs"]) == 1

        # Toggle pause via PATCH
        r_patch = client.patch(
            f"/api/jobs/{job['id']}",
            headers=headers,
            json={"enabled": False},
        )
        assert r_patch.status_code == 200
        assert r_patch.json()["enabled"] is False

        # Delete
        r_del = client.delete(f"/api/jobs/{job['id']}", headers=headers)
        assert r_del.status_code == 200
        assert client.get("/api/jobs", headers=headers).json()["jobs"] == []


async def test_scheduled_job_change_only_silent_mode_and_budget_cap(isolated_env, monkeypatch):
    job = scheduled_jobs.create_scheduled_job(
        name="仓库动态监控",
        prompt="检查目标仓库是否有新 Release",
        cron_expr="0 */6 * * *",
        notify_on_change_only=True,
        max_tokens_per_run=10000,
    )

    pushed: list[str] = []

    async def fake_notify(**kwargs):
        pushed.append(kwargs.get("title", ""))
        return {"all_external_failed": False, "succeeded_external": 1, "errors": [], "results": {}}

    monkeypatch.setattr(scheduled_jobs, "dispatch_notification", fake_notify)

    replies = iter(
        [
            "最新版本为 v1.2.0（巡检时间 2026-12-28 08:00:00+08:00），无新增 issue。",
            "最新版本为 v1.2.0（巡检时间 2026-12-28 14:00:00+08:00），无新增 issue。",
            "发现新版本 v1.3.0 发布（巡检时间 2026-12-28 20:00:00+08:00）！",
        ]
    )

    async def fake_stream(**_kwargs):
        return LLMResponse(
            content=next(replies),
            input_tokens=300,
            output_tokens=120,
            model="fake-fast",
            provider_id="prov_deepseek",
        )

    monkeypatch.setattr(scheduled_jobs, "stream_turn", fake_stream)

    # Run 1: first run -> notifies & writes system_card
    r1 = await scheduled_jobs.run_scheduled_job(job["id"])
    assert r1["ok"] is True
    assert r1["status"] == "succeeded"
    assert r1["notified"] is True
    assert len(pushed) == 1

    # Run 2: only timestamp changed -> silent unchanged, NO notification, NO duplicate card
    r2 = await scheduled_jobs.run_scheduled_job(job["id"])
    assert r2["ok"] is True
    assert r2["status"] == "unchanged"
    assert r2["unchanged"] is True
    assert r2["notified"] is False
    assert len(pushed) == 1

    # Run 3: real content change -> notifies again
    r3 = await scheduled_jobs.run_scheduled_job(job["id"])
    assert r3["ok"] is True
    assert r3["status"] == "succeeded"
    assert r3["notified"] is True
    assert len(pushed) == 2

    # Per-run token cap stops tool loop immediately after cap hit (no 2nd LLM call!)
    capped_job = scheduled_jobs.create_scheduled_job(
        name="高预算拦截测试",
        prompt="连续调研",
        cron_expr="0 9 * * *",
        max_tokens_per_run=2000,
        max_steps=5,
    )
    llm_calls = 0

    async def heavy_stream(**_kwargs):
        nonlocal llm_calls
        llm_calls += 1
        return LLMResponse(
            content="",
            tool_calls=[ToolCallItem(id="tc_1", name="memory_search", arguments={"query": "测试"})],
            input_tokens=1800,
            output_tokens=500,  # 2300 >= 2000 cap
            model="fake-fast",
            provider_id="prov_deepseek",
        )

    monkeypatch.setattr(scheduled_jobs, "stream_turn", heavy_stream)
    r_cap = await scheduled_jobs.run_scheduled_job(capped_job["id"])
    assert r_cap["ok"] is True
    assert r_cap["budget_capped"] is True
    assert llm_calls == 1

    # Global daily cap reached -> skips cleanly with zero LLM calls
    set_setting("daily_token_cap", "100")
    with get_conn() as conn:
        conn.execute(
            """
            INSERT INTO token_usage_daily (date_cst, provider_id, input_tokens, output_tokens, tool_steps)
            VALUES (?, 'prov_deepseek', 150, 50, 1)
            """,
            (config.now_cst().strftime("%Y-%m-%d"),),
        )
    llm_calls_before = llm_calls
    r_daily = await scheduled_jobs.run_scheduled_job(capped_job["id"])
    assert r_daily["ok"] is False
    assert r_daily["status"] == "budget_exceeded"
    assert llm_calls == llm_calls_before


async def test_scheduled_job_sentinel_l2_and_scheduler_tick(isolated_env, monkeypatch):
    # Create GitHub connector so job attempting write action hits Sentinel L2
    conn_rec = create_connector(
        provider="github",
        label="My GitHub",
        auth_kind="api_token",
        api_token="ghp_MockTokenForPhaseC1Test123456",
    )

    # Tool-level CRUD via execute_tool
    t_id = new_id("tsk")
    with get_conn() as conn:
        conn.execute(
            "INSERT INTO tasks (id, title, kind, status, created_at) VALUES (?, 't', 'chat_agent', 'running', ?)",
            (t_id, config.now_cst_iso()),
        )
    ctx = ToolExecContext(task_id=t_id)
    res_create = await execute_tool(
        "create_scheduled_job",
        {
            "name": "自动建 Issue 巡检",
            "prompt": "发现 bug 时提议创建 GitHub Issue",
            "cron_expr": "0 8 * * *",
            "notify_on_change_only": False,
        },
        ctx,
    )
    assert res_create["ok"] is True
    job_id = res_create["job"]["id"]

    res_list = await execute_tool("list_scheduled_jobs", {}, ctx)
    assert res_list["count"] == 1

    # Set next_run_at to past so scheduler tick picks it up
    past_iso = (config.now_cst() - timedelta(minutes=10)).isoformat(timespec="seconds")
    with get_conn() as conn:
        conn.execute("UPDATE scheduled_jobs SET next_run_at = ? WHERE id = ?", (past_iso, job_id))

    async def fake_notify(**_kwargs):
        return {"all_external_failed": False, "succeeded_external": 1, "errors": [], "results": {}}

    monkeypatch.setattr(scheduled_jobs, "dispatch_notification", fake_notify)
    monkeypatch.setattr("app.services.tools.dispatch_notification", fake_notify)

    step_num = 0

    async def l2_stream(**_kwargs):
        nonlocal step_num
        step_num += 1
        if step_num == 1:
            return LLMResponse(
                content="",
                tool_calls=[
                    ToolCallItem(
                        id="tc_w1",
                        name="connector_call",
                        arguments={
                            "connector_id": conn_rec["id"],
                            "action": "create_issue",
                            "params": {"owner": "acme", "repo": "demo", "title": "Nightly bug"},
                        },
                    )
                ],
                input_tokens=200,
                output_tokens=60,
                model="fake-fast",
                provider_id="prov_deepseek",
            )
        return LLMResponse(
            content="已检测到问题并向 Mini Sentinel 提交创建 GitHub Issue 的审批请求。",
            input_tokens=220,
            output_tokens=50,
            model="fake-fast",
            provider_id="prov_deepseek",
        )

    monkeypatch.setattr(scheduled_jobs, "stream_turn", l2_stream)

    tick_stats = await scheduler.run_scheduler_tick()
    assert tick_stats["jobs_ran"] == 1

    updated_job = scheduled_jobs.get_scheduled_job(job_id)
    assert updated_job is not None
    assert updated_job["last_status"] == "waiting_approval"

    with get_conn() as conn:
        apr = conn.execute("SELECT * FROM approvals WHERE action_type = 'connector_call'").fetchone()
    assert apr is not None
    assert apr["status"] == "pending"

    # Toggle disable via tool
    res_toggle = await execute_tool("toggle_scheduled_job", {"job_id": job_id, "enabled": False}, ctx)
    assert res_toggle["ok"] is True
    assert res_toggle["job"]["enabled"] is False


def test_nginx_conf_index_security_headers():
    nginx_text = (Path(__file__).resolve().parents[2] / "infra" / "nginx.conf").read_text(encoding="utf-8")
    for loc in ("location = /index.html", "location = /manifest.json"):
        m = re.search(re.escape(loc) + r"\s*\{([^}]+)\}", nginx_text)
        assert m, f"missing {loc}"
        block = m.group(1)
        assert "Strict-Transport-Security" in block
        assert "X-Content-Type-Options" in block
        assert "X-Frame-Options" in block
