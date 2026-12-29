from __future__ import annotations

import copy
import json
import logging
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx

from app import config
from app.db.database import get_conn, get_scope_key
from app.prompts.space_dev_spec import get_space_dev_spec_compact, is_space_app_intent
from app.services.llm_router import (
    ToolSpec,
    estimate_messages_tokens,
    estimate_tokens,
    stream_turn,
)

logger = logging.getLogger("mini-muse.context")

_RECENT_WINDOW = 20
_HISTORY_FETCH_LIMIT = 40
_COMPRESS_THRESHOLD = 24
_COMPRESS_TOKEN_THRESHOLD = 6000
_KEEP_RECENT_MIN = 8
_AUTO_MEMORY_HEADING = "## 自动提炼记忆"

_CONTEXT_ERROR_PATTERNS = (
    "context_length_exceeded",
    "maximum context length",
    "context window",
    "too many tokens",
    "prompt is too long",
    "input is too long",
    "exceeds the maximum",
    "exceeded model token limit",
    "token limit",
    "max_prompt_tokens",
    "num_ctx",
)

_LARGE_TEXT_FIELDS = (
    "content",
    "body",
    "text",
    "html",
    "stdout",
    "stderr",
    "output",
    "dom",
    "snapshot",
    "markdown",
    "raw",
)

_STRUCTURED_SUMMARY_SYSTEM = (
    "你是严谨的对话上下文压缩器。请将「已有摘要」与「新增对话」做增量锚定合并，"
    "严格使用以下 5 个 Markdown 小节输出精炼中文结构化摘要（总字数控制在 900 字以内，不要编造未出现的信息）：\n"
    "### 核心事实与已确认决定\n"
    "- 列出已经确认的事实、方案结论、关键参数\n"
    "### 未完成任务与待跟进事项\n"
    "- 列出尚未完成的任务、阻塞点、下一步计划（无则写“无”）\n"
    "### 用户偏好与约束\n"
    "- 列出用户的明确偏好、格式要求、避坑或边界约束\n"
    "### 关键实体与ID索引\n"
    "- 保留文档 ID、空间 ID、提醒 ID、审批 ID、重要 URL/文件路径（无则写“无”）\n"
    "### 阶段性进展\n"
    "- 用 1~3 条简述最近推进到哪一步"
)


@dataclass(frozen=True)
class ContextBudget:
    """Explicit layered token budget derived from the active model's working context window."""

    total_window: int
    input_budget: int
    soft_limit: int
    hard_limit: int
    system_budget: int
    memory_budget: int
    summary_budget: int
    history_budget: int
    tool_result_budget: int


def _resolve_uid(user_id: str | None = None) -> str:
    return config.validate_user_id(user_id) if user_id else config.get_current_user_id()


def resolve_context_window(
    provider: dict[str, Any] | None = None,
    model: str | None = None,
) -> int:
    """Return a conservative working context window (tokens) to prevent context rot & overflow."""
    protocol = str((provider or {}).get("protocol") or "").strip().lower()
    model_norm = str(model or (provider or {}).get("strong_model") or "").strip().lower()

    if protocol == "ollama":
        return max(4096, min(int(config.OLLAMA_NUM_CTX), 65536))

    if protocol == "anthropic" or "claude" in model_norm:
        return 48_000

    if any(k in model_norm for k in ("gemini-2", "gemini-3", "gemini-1.5", "gpt-4.1", "gpt-5", "o3", "o4")):
        return 48_000

    if any(k in model_norm for k in ("deepseek", "qwen", "glm", "gpt-4o", "gpt-4")):
        return 32_000

    return 24_000


def compute_context_budget(
    provider: dict[str, Any] | None = None,
    model: str | None = None,
) -> ContextBudget:
    """Allocate explicit layered token budgets across system, memory, summary, history, and tool results."""
    total_window = resolve_context_window(provider, model)
    # Reserve ~20% for model output completion & framing overhead.
    input_budget = max(2800, int(total_window * 0.80))
    soft_limit = int(input_budget * 0.82)
    hard_limit = int(input_budget * 0.93)

    if total_window <= 10_000:
        # Tight local Ollama window: keep layers compact while ensuring room for recent turns & tools.
        system_budget = min(2200, int(input_budget * 0.32))
        memory_budget = min(700, int(input_budget * 0.12))
        summary_budget = min(600, int(input_budget * 0.10))
        tool_result_budget = min(900, int(input_budget * 0.14))
    else:
        system_budget = max(2400, min(6000, int(input_budget * 0.22)))
        memory_budget = max(900, min(2600, int(input_budget * 0.12)))
        summary_budget = max(700, min(2000, int(input_budget * 0.10)))
        tool_result_budget = max(1200, min(6000, int(input_budget * 0.20)))

    used_fixed = system_budget + memory_budget + summary_budget + tool_result_budget
    history_budget = max(1000, input_budget - used_fixed)

    return ContextBudget(
        total_window=total_window,
        input_budget=input_budget,
        soft_limit=soft_limit,
        hard_limit=hard_limit,
        system_budget=system_budget,
        memory_budget=memory_budget,
        summary_budget=summary_budget,
        history_budget=history_budget,
        tool_result_budget=tool_result_budget,
    )


def _tokens_to_chars(tokens: int) -> int:
    return max(80, int(tokens * 1.5))


def _middle_truncate_text(text: str, max_chars: int) -> str:
    """Truncate overly long text from the middle so head instructions/headers and tail conclusions survive."""
    raw = (text or "").strip()
    if len(raw) <= max_chars:
        return raw
    if max_chars < 80:
        return raw[:max_chars]
    omitted = len(raw) - max_chars
    marker = f"\n...(已省略约 {omitted} 字符)...\n"
    keep = max(40, max_chars - len(marker))
    head = int(keep * 0.62)
    tail = keep - head
    return raw[:head].rstrip() + marker + raw[-tail:].lstrip()


def _read_text_limited(path: Path, limit: int = 1500) -> str:
    if not path.exists():
        return ""
    text = path.read_text(encoding="utf-8", errors="replace").strip()
    if len(text) > limit:
        return text[:limit] + "\n...(已截断)"
    return text


def _extract_query_terms(query_text: str) -> set[str]:
    cleaned = (query_text or "").strip().lower()
    if not cleaned:
        return set()
    terms: set[str] = set()
    for word in re.findall(r"[a-z0-9_.-]{2,}", cleaned):
        terms.add(word)
    for run in re.findall(r"[\u4e00-\u9fff]{2,}", cleaned):
        if len(run) <= 4:
            terms.add(run)
        for idx in range(len(run) - 1):
            terms.add(run[idx : idx + 2])
    return terms


def _read_memory_layered(path: Path, max_chars: int, query_text: str = "") -> str:
    """Read a memory markdown file without losing newest auto-distilled entries at the bottom.

    - Small files (<= max_chars) are returned verbatim.
    - Larger files preserve manual top notes + query-relevant bullets + most recent auto-distilled entries.
    """
    if not path.exists():
        return ""
    text = path.read_text(encoding="utf-8", errors="replace").strip()
    if not text or len(text) <= max_chars:
        return text

    if _AUTO_MEMORY_HEADING not in text:
        return _middle_truncate_text(text, max_chars)

    manual_part, auto_part = text.split(_AUTO_MEMORY_HEADING, 1)
    manual_part = manual_part.strip()
    auto_lines = [ln.strip() for ln in auto_part.splitlines() if ln.strip()]

    manual_cap = int(max_chars * 0.55)
    auto_cap = max(120, max_chars - min(len(manual_part), manual_cap) - len(_AUTO_MEMORY_HEADING) - 12)
    manual_trimmed = _middle_truncate_text(manual_part, manual_cap) if len(manual_part) > manual_cap else manual_part

    if not auto_lines:
        return manual_trimmed

    q_terms = _extract_query_terms(query_text)
    selected_indices: list[int] = []
    used = 0

    # 1. Prioritize auto-distilled lines relevant to the current user query.
    if q_terms:
        scored: list[tuple[int, int]] = []
        for idx, line in enumerate(auto_lines):
            lower = line.lower()
            hits = sum(1 for t in q_terms if t in lower)
            if hits > 0:
                scored.append((hits, idx))
        scored.sort(key=lambda pair: (-pair[0], -pair[1]))
        for _hits, idx in scored:
            line_len = len(auto_lines[idx]) + 1
            if used + line_len > auto_cap:
                continue
            selected_indices.append(idx)
            used += line_len

    # 2. Fill remaining auto-memory budget from newest to oldest so latest facts are never lost.
    chosen_set = set(selected_indices)
    for idx in range(len(auto_lines) - 1, -1, -1):
        if idx in chosen_set:
            continue
        line_len = len(auto_lines[idx]) + 1
        if used + line_len > auto_cap:
            break
        selected_indices.append(idx)
        chosen_set.add(idx)
        used += line_len

    if not selected_indices:
        # Always include the newest single line if budget allows anything.
        selected_indices = [len(auto_lines) - 1]

    selected_indices.sort()
    omitted_cnt = len(auto_lines) - len(selected_indices)
    auto_block_lines = [auto_lines[i] for i in selected_indices]
    if omitted_cnt > 0:
        auto_block_lines.insert(0, f"（已按相关性与时效筛选，省略更早 {omitted_cnt} 条，可调用 `memory_search` 检索全量）")
    return f"{manual_trimmed}\n\n{_AUTO_MEMORY_HEADING}\n" + "\n".join(auto_block_lines)


def get_space_memory_path(slug: str, user_id: str | None = None):
    uid = _resolve_uid(user_id)
    cleaned = (slug or "").strip()
    if not cleaned or "/" in cleaned or "\\" in cleaned or ".." in cleaned:
        raise ValueError(f"非法空间标识: {slug}")
    root = config.get_user_paths(uid)["spaces_files_dir"].resolve()
    candidate = (root / cleaned / "memory.md").resolve()
    candidate.relative_to(root)
    return candidate


def _build_runtime_capabilities_section() -> str:
    """Compact runtime summary of Tier-1 connectors and Tier-2 PC Companion/isolated browser (zero secrets)."""
    try:
        from app.services import pc_bridge

        bridge = pc_bridge.get_bridge_status()
        if bridge.get("connected"):
            dev = bridge.get("device_name") or "PC Companion"
            b_state = "隔离浏览器就绪" if bridge.get("browser_ready") else "隔离浏览器未开启"
            t_state = "（人工接管暂停中）" if bridge.get("takeover_active") else ""
            bridge_line = f"- PC Companion：在线（{dev}，{b_state}{t_state}）"
        else:
            bridge_line = "- PC Companion：离线（需电脑端运行 companion.py 后方可使用 pc_browser_* / pc_run_command）"
    except Exception as exc:
        logger.debug("PC Companion prompt status skipped: %s", exc)
        bridge_line = "- PC Companion：状态未知"

    try:
        from app.services import connectors as connectors_service

        connectors_summary = str(connectors_service.build_connectors_prompt_summary() or "").strip()
    except Exception as exc:
        logger.debug("Connectors prompt summary skipped: %s", exc)
        connectors_summary = ""

    conn_block = connectors_summary or "- 外部连接器：暂无已连接（可调用 `connector_list` 查看目录）"
    return f"## 外部连接器与个人电脑状态\n{bridge_line}\n{conn_block}"


def _build_active_progress_section(conn, space_id: str | None, user_id: str | None = None) -> str:
    """Inject active multi-step progress plan so long-running tasks never lose state across turns."""
    uid = _resolve_uid(user_id)
    try:
        if space_id is None:
            row = conn.execute(
                """
                SELECT title, goal, steps_json, updated_at
                FROM progress_plans
                WHERE user_id = ? AND status = 'active' AND (space_id IS NULL OR space_id = '')
                ORDER BY updated_at DESC
                LIMIT 1
                """,
                (uid,),
            ).fetchone()
        else:
            row = conn.execute(
                """
                SELECT title, goal, steps_json, updated_at
                FROM progress_plans
                WHERE user_id = ? AND status = 'active' AND space_id = ?
                ORDER BY updated_at DESC
                LIMIT 1
                """,
                (uid, space_id),
            ).fetchone()
    except Exception as exc:
        logger.debug("Active progress prompt load skipped: %s", exc)
        return ""

    if not row:
        return ""
    try:
        steps = json.loads(row["steps_json"] or "[]")
    except json.JSONDecodeError:
        steps = []
    if not steps:
        return ""

    lines = [f"- 计划：{row['title']}" + (f"（目标：{row['goal'][:120]}）" if row["goal"] else "")]
    for st in steps[:12]:
        if not isinstance(st, dict):
            continue
        status = str(st.get("status") or "pending")
        title = str(st.get("title") or "").strip()[:80]
        summary = str(st.get("summary") or "").strip()[:100]
        suffix = f" — {summary}" if summary else ""
        lines.append(f"  - [{status}] #{st.get('id')}: {title}{suffix}")
    return "## 当前进行中任务进度\n" + "\n".join(lines)


def _build_sentinel_receipts_section(conn, space_id: str | None, user_id: str | None = None) -> str:
    """Summarize recent Mini Sentinel L2 approvals & real execution results (zero secrets) for LLM awareness."""
    uid = _resolve_uid(user_id)
    try:
        from app.services.tools import scrub_sensitive_data, scrub_sensitive_text
    except Exception:
        scrub_sensitive_text = lambda s: str(s)  # type: ignore[assignment]
        scrub_sensitive_data = lambda v: v  # type: ignore[assignment]

    try:
        rows = conn.execute(
            """
            SELECT id, space_id, action_type, risk_reason, payload_json, status, created_at, resolved_at
            FROM approvals
            WHERE user_id = ?
            ORDER BY COALESCE(resolved_at, created_at) DESC, created_at DESC
            LIMIT 20
            """,
            (uid,),
        ).fetchall()
    except Exception as exc:
        logger.debug("Sentinel receipts load skipped: %s", exc)
        return "（暂无审批记录）"

    matched: list[dict[str, Any]] = []
    for r in rows:
        item = dict(r)
        try:
            payload = json.loads(item.get("payload_json") or "{}")
        except json.JSONDecodeError:
            payload = {}
        if not isinstance(payload, dict):
            payload = {}
        eff_space = item.get("space_id") or payload.get("space_id") or None
        if eff_space == "main":
            eff_space = None
        if space_id is None:
            if eff_space is not None and item.get("status") != "pending":
                continue
        else:
            if eff_space != space_id:
                continue
        item["_payload"] = payload
        matched.append(item)
        if len(matched) >= 8:
            break

    if not matched:
        return "（暂无 Sentinel L2 审批记录）"

    lines: list[str] = []
    for item in reversed(matched):
        apr_id = item["id"]
        status = str(item.get("status") or "pending")
        action_type = str(item.get("action_type") or "")
        risk_reason = scrub_sensitive_text(str(item.get("risk_reason") or ""))[:140]
        payload = item["_payload"]
        ts = item.get("resolved_at") or item.get("created_at") or ""

        if status == "pending":
            lines.append(
                f"- [{apr_id}] status=PENDING（待用户批准）| 动作={action_type} | 创建={ts} | 说明={risk_reason}"
            )
            continue

        if status in {"rejected", "expired"}:
            verdict = "REJECTED（用户已明确拒绝）" if status == "rejected" else "EXPIRED（已过期）"
            lines.append(
                f"- [{apr_id}] status={verdict} | 动作={action_type} | 时间={ts} | 说明={risk_reason}"
            )
            continue

        exec_res = payload.get("execution_result")
        detail = ""
        verdict = "APPROVED_SUCCEEDED（用户已批准，实际执行成功）"
        if isinstance(exec_res, dict):
            executed = exec_res.get("executed")
            ok_flag = exec_res.get("ok")
            if ok_flag is False or executed is False:
                verdict = "APPROVED_FAILED（用户已点批准，但实际执行失败）"
            err = exec_res.get("error")
            if not err and isinstance(exec_res.get("result"), dict):
                err = exec_res["result"].get("error") or exec_res["result"].get("message")
            if err:
                detail = f"错误={scrub_sensitive_text(str(err))[:220]}"
            elif isinstance(exec_res.get("result"), dict):
                safe_res = scrub_sensitive_data(exec_res["result"])
                res_data = safe_res.get("data") if isinstance(safe_res, dict) else None
                if isinstance(res_data, dict):
                    compact = {
                        k: v
                        for k, v in res_data.items()
                        if k in {"id", "message_id", "number", "html_url", "url", "code", "msg"}
                    }
                    if isinstance(res_data.get("data"), dict):
                        sub = res_data["data"]
                        for k in ("message_id", "chat_id", "id", "open_id"):
                            if k in sub and sub[k] is not None:
                                compact[k] = sub[k]
                    if compact:
                        detail = "回执=" + scrub_sensitive_text(json.dumps(compact, ensure_ascii=False))[:200]
                if not detail:
                    detail = "回执=" + scrub_sensitive_text(json.dumps(safe_res, ensure_ascii=False))[:200]
            elif isinstance(exec_res.get("rpc_result"), dict):
                safe_rpc = scrub_sensitive_data(exec_res["rpc_result"])
                detail = "回执=" + scrub_sensitive_text(json.dumps(safe_rpc, ensure_ascii=False))[:200]
            elif exec_res.get("stdout") or exec_res.get("stderr"):
                out_preview = scrub_sensitive_text(str(exec_res.get("stdout") or exec_res.get("stderr") or "").strip())[:220]
                detail = f"输出={out_preview}"
            elif exec_res.get("authorized"):
                detail = f"已授权凭据={exec_res.get('label') or exec_res.get('credential_id')}"
            elif "deleted_artifact_id" in exec_res:
                detail = f"已删除文档={exec_res.get('deleted_artifact_id')}"

        line = f"- [{apr_id}] status={verdict} | 动作={action_type} | 时间={ts} | 说明={risk_reason}"
        if detail:
            line += f" | {detail}"
        lines.append(line)

    lines.append(
        "- **严格遵守**："
        "(1) `status=PENDING` 时切勿重复提交同一审批，请提示用户在对话审批卡片或「活动」页批准或拒绝（网页或手机均可）；"
        "(2) `status=APPROVED_FAILED` 说明**用户已经点过批准但上游接口报错**，必须如实承认用户已批准、分析报错原因并修正参数，严禁误称用户没点批准；"
        "(3) `status=APPROVED_SUCCEEDED` 时直接向用户确认操作已完成。"
    )
    return "\n".join(lines)


def _load_summary_row(conn, scope_key: str, user_id: str | None = None) -> dict[str, Any] | None:
    uid = _resolve_uid(user_id)
    row = conn.execute(
        "SELECT summary_text, last_summarized_msg_id, message_count_covered FROM conversation_summaries WHERE scope_key = ? AND user_id = ?",
        (scope_key, uid),
    ).fetchone()
    return dict(row) if row else None


def _load_summary(conn, scope_key: str, user_id: str | None = None) -> str:
    row = _load_summary_row(conn, scope_key, user_id=user_id)
    return str(row["summary_text"] or "") if row else ""


def _load_recent_candidate_messages(
    conn,
    *,
    space_id: str | None,
    user_id: str,
    last_summarized_msg_id: str = "",
) -> list[dict[str, Any]]:
    """Fetch recent conversation messages without leaving an unsummarized blind gap."""
    if space_id is None:
        rows = conn.execute(
            """
            SELECT id, role, content, created_at
            FROM messages
            WHERE space_id IS NULL AND user_id = ? AND role IN ('user', 'assistant')
            ORDER BY created_at DESC, rowid DESC
            LIMIT ?
            """,
            (user_id, _HISTORY_FETCH_LIMIT),
        ).fetchall()
    else:
        rows = conn.execute(
            """
            SELECT id, role, content, created_at
            FROM messages
            WHERE space_id = ? AND user_id = ? AND role IN ('user', 'assistant')
            ORDER BY created_at DESC, rowid DESC
            LIMIT ?
            """,
            (space_id, user_id, _HISTORY_FETCH_LIMIT),
        ).fetchall()

    chrono = [dict(r) for r in reversed(rows)]
    if last_summarized_msg_id:
        idx = next((i for i, r in enumerate(chrono) if r["id"] == last_summarized_msg_id), -1)
        if idx >= 0:
            after_summary = chrono[idx + 1 :]
            # Keep at least a couple of recent turns if summary just covered everything.
            if len(after_summary) >= 2:
                return after_summary
    return chrono


def _pack_recent_history(
    candidates: list[dict[str, Any]],
    history_budget: int,
) -> tuple[list[dict[str, Any]], set[str]]:
    """Pack messages newest-first strictly within `history_budget` tokens.

    Always preserves the latest message (middle-truncating only if a single message exceeds the entire budget).
    """
    if not candidates:
        return [], set()

    per_msg_cap = max(400, int(history_budget * 0.45))
    selected_rev: list[dict[str, Any]] = []
    included_ids: set[str] = set()
    used_tokens = 0

    for pos, row in enumerate(reversed(candidates)):
        raw_content = str(row.get("content") or "")
        is_latest = pos == 0
        msg_tokens = estimate_tokens(raw_content) + 4

        if is_latest:
            max_latest_tokens = max(300, int(history_budget * 0.75))
            content = (
                _middle_truncate_text(raw_content, _tokens_to_chars(max_latest_tokens))
                if msg_tokens > max_latest_tokens
                else raw_content
            )
            used_tokens += estimate_tokens(content) + 4
            selected_rev.append({"role": row["role"], "content": content})
            if row.get("id"):
                included_ids.add(str(row["id"]))
            continue

        content = (
            _middle_truncate_text(raw_content, _tokens_to_chars(per_msg_cap))
            if msg_tokens > per_msg_cap
            else raw_content
        )
        tok = estimate_tokens(content) + 4
        if used_tokens + tok > history_budget:
            remaining = history_budget - used_tokens
            if remaining >= 160 and len(selected_rev) < 4:
                trimmed = _middle_truncate_text(content, _tokens_to_chars(remaining - 8))
                selected_rev.append({"role": row["role"], "content": trimmed})
                if row.get("id"):
                    included_ids.add(str(row["id"]))
                used_tokens += estimate_tokens(trimmed) + 4
            break

        selected_rev.append({"role": row["role"], "content": content})
        if row.get("id"):
            included_ids.add(str(row["id"]))
        used_tokens += tok

    selected_rev.reverse()
    return selected_rev, included_ids


def build_agent_messages(
    space_id: str | None = None,
    user_id: str | None = None,
    *,
    query_text: str | None = None,
    provider: dict[str, Any] | None = None,
    model: str | None = None,
) -> list[dict[str, Any]]:
    uid = _resolve_uid(user_id)
    budget = compute_context_budget(provider, model)
    paths = config.ensure_user_dirs(uid)

    web_fetch_rule = (
        "`web_fetch` 永久免费无需 API Key；当用户粘贴链接、发现来源链接，或 `web_search` 未配置/失败时优先调用 `web_fetch`；\n"
        "遇 JS 空壳/登录墙/验证码/PDF 报错必须如实说明，严禁编造或声称已绕过。"
    )
    now_human = config.now_cst_human()
    scope_key = get_scope_key(space_id, user_id=uid)
    with config.user_scope(uid):
        runtime_caps_section = _build_runtime_capabilities_section()

    with get_conn() as conn:
        summary_row = _load_summary_row(conn, scope_key, user_id=uid)
        summary_text = str(summary_row["summary_text"] or "") if summary_row else ""
        last_summarized_id = str(summary_row["last_summarized_msg_id"] or "") if summary_row else ""
        sentinel_section = _build_sentinel_receipts_section(conn, space_id, user_id=uid)
        progress_section = _build_active_progress_section(conn, space_id, user_id=uid)

        candidate_msgs = _load_recent_candidate_messages(
            conn,
            space_id=space_id,
            user_id=uid,
            last_summarized_msg_id=last_summarized_id,
        )
        history_messages, included_msg_ids = _pack_recent_history(candidate_msgs, budget.history_budget)

        # Derive relevance retrieval query from explicit query_text or latest user turn.
        effective_query = (query_text or "").strip()
        if not effective_query:
            for m in reversed(history_messages):
                if m.get("role") == "user" and str(m.get("content") or "").strip():
                    effective_query = str(m["content"]).strip()
                    break

        # Allocate character limits from layered budgets (system_budget & memory_budget).
        persona_char_cap = min(1400, max(700, _tokens_to_chars(int(budget.system_budget * 0.22))))
        profile_char_cap = min(1600, max(800, _tokens_to_chars(int(budget.system_budget * 0.24))))
        persona_text = _read_text_limited(paths["persona_path"], persona_char_cap)
        profile_text = _read_text_limited(paths["profile_path"], profile_char_cap)

        # Split memory_budget between pinned/layered memory files and relevance-retrieved FTS5 hits.
        mem_file_tokens = int(budget.memory_budget * (0.55 if space_id is None else 0.65))
        if space_id is None:
            global_mem_chars = min(1800, max(700, _tokens_to_chars(mem_file_tokens)))
            global_memory_text = _read_memory_layered(
                paths["global_memory_path"],
                global_mem_chars,
                query_text=effective_query,
            )
            space_memory = ""
        else:
            global_mem_chars = min(1200, max(500, _tokens_to_chars(int(mem_file_tokens * 0.40))))
            space_mem_chars = min(2500, max(900, _tokens_to_chars(int(mem_file_tokens * 0.60))))
            global_memory_text = _read_memory_layered(
                paths["global_memory_path"],
                global_mem_chars,
                query_text=effective_query,
            )

        used_mem_tokens = estimate_tokens(global_memory_text)

        if space_id is None:
            space_rows = conn.execute(
                """
                SELECT id, name, description, board_json
                FROM spaces
                WHERE status = 'active' AND user_id = ?
                ORDER BY updated_at DESC
                LIMIT 20
                """,
                (uid,),
            ).fetchall()
            spaces_lines = []
            for s in space_rows:
                board = json.loads(s["board_json"] or "{}")
                checklist = board.get("checklist") or []
                done_cnt = sum(1 for item in checklist if item.get("done"))
                spaces_lines.append(
                    f"- [{s['id']}] **{s['name']}**：{s['description'] or '无描述'}（清单 {done_cnt}/{len(checklist)}）"
                )
            spaces_section = "\n".join(spaces_lines) if spaces_lines else "（当前尚未派生任何专属空间）"

            rem_rows = conn.execute(
                """
                SELECT id, title, trigger_at, space_id
                FROM reminders
                WHERE status = 'pending' AND user_id = ?
                ORDER BY trigger_at ASC
                LIMIT 10
                """,
                (uid,),
            ).fetchall()
            rems_section = (
                "\n".join(
                    f"- [{r['id']}] {r['title']} | 触发：{r['trigger_at']}"
                    + (f" (空间 {r['space_id']})" if r["space_id"] else "")
                    for r in rem_rows
                )
                if rem_rows
                else "（暂无待触发提醒）"
            )

            art_rows = conn.execute(
                """
                SELECT id, title, summary
                FROM artifacts
                WHERE space_id IS NULL AND user_id = ?
                ORDER BY updated_at DESC
                LIMIT 10
                """,
                (uid,),
            ).fetchall()
            arts_section = (
                "\n".join(f"- [{a['id']}] {a['title']}：{a['summary'][:60]}" for a in art_rows)
                if art_rows
                else "（主云盘暂无文档）"
            )
        else:
            space = conn.execute(
                "SELECT * FROM spaces WHERE id = ? AND user_id = ?",
                (space_id, uid),
            ).fetchone()
            if not space:
                raise ValueError(f"空间不存在: {space_id}")
            space_dict = dict(space)
            board = json.loads(space_dict.get("board_json") or "{}")
            mem_path = get_space_memory_path(space_dict["slug"], user_id=uid)
            space_memory = _read_memory_layered(mem_path, space_mem_chars, query_text=effective_query)
            used_mem_tokens += estimate_tokens(space_memory)

            art_rows = conn.execute(
                """
                SELECT id, title, summary
                FROM artifacts
                WHERE space_id = ? AND user_id = ?
                ORDER BY updated_at DESC
                LIMIT 20
                """,
                (space_id, uid),
            ).fetchall()
            arts_section = (
                "\n".join(f"- [{a['id']}] {a['title']}：{a['summary'][:80]}" for a in art_rows)
                if art_rows
                else "（本空间暂无文档）"
            )

            rem_rows = conn.execute(
                """
                SELECT id, title, trigger_at
                FROM reminders
                WHERE space_id = ? AND user_id = ? AND status = 'pending'
                ORDER BY trigger_at ASC
                LIMIT 10
                """,
                (space_id, uid),
            ).fetchall()
            rems_section = (
                "\n".join(f"- [{r['id']}] {r['title']} | {r['trigger_at']}" for r in rem_rows)
                if rem_rows
                else "（本空间暂无待触发提醒）"
            )

    # Relevance-driven FTS5 memory recall (only inject hits relevant to current query, within remaining memory budget).
    recalled_section = ""
    recall_budget = max(250, budget.memory_budget - used_mem_tokens)
    if effective_query and recall_budget >= 120:
        try:
            from app.services.memory_engine import retrieve_relevant_memories

            recalled_items = retrieve_relevant_memories(
                effective_query,
                space_id=space_id,
                exclude_msg_ids=included_msg_ids,
                max_tokens=recall_budget,
                limit=6,
                user_id=uid,
            )
            if recalled_items:
                recalled_lines = [it["formatted"] for it in recalled_items if it.get("formatted")]
                if recalled_lines:
                    recalled_section = (
                        "\n\n## 与当前问题相关的历史记忆（自动相关性检索）\n"
                        + "\n".join(recalled_lines)
                    )
        except Exception as exc:
            logger.debug("Relevance memory retrieval skipped: %s", exc)

    progress_block = f"\n\n{progress_section}" if progress_section else ""

    if space_id is None:
        # Cache-friendly ordering: static principles & persona/profile first, dynamic runtime/memory/index below.
        system_prompt = f"""你是「BangBoom」，用户的 24 小时个人数字管家（运行在用户的国内云服务器上）。

## 核心交互原则
1. **主对话优先**：用户日常的查资料、写备忘、设提醒直接在这里闭环，不要强迫用户创建空间。
2. **按需派生空间**：只有当用户明确提出“围绕这件事开一个空间 / 建个专属空间”时，调用 `promote_to_space` 工具一键创建并同步相关历史、文档与提醒。
3. **跨空间投递**：如果用户在主对话中随口提到某个已有空间的新待办或进展，直接调用 `route_to_space` 投递进去。
4. **先核实与必须落盘**：调研/整理/批量解析/建空间等长任务**必须完成最终落盘**（调用 `save_artifact` 写入文档、`save_space_app`/`patch_space_app`/`inject_artifact_into_space_app` 写入空间微应用或 `promote_to_space`/`route_to_space` 写入空间）才算完成，**不得以“已解析完 / 进度汇报 / 准备写入”等阶段性汇报收尾**；生成大段代码、长文档或大体积内容时，优先直接调用工具写入，不要在正文输出全文，落盘后再给出精炼结论与文档/空间引用。
   {web_fetch_rule}
5. **时间换算**：涉及“明天”、“明晚8点”、“下周三”等相对时间时，严格基于当前精确时间换算为带 `+08:00` 时区的 ISO 8601 字符串再调用 `create_reminder`。
6. **干活进度看板（多步任务必用）**：当任务需要 **3 步及以上**（例如检索 + 汇总落盘 + 建提醒，或复杂调研规划）时，先调用 `progress_set_plan` 列出全部步骤，每开始/完成一步调用 `progress_update_step` 实时同步状态与一句话摘要；若某步报错返工，务必填写 `mistake` 和 `lesson` 自动沉淀到踩坑记录。
7. **Phase 2 扩展能力与 Mini Sentinel 安全门禁**：
   - **空间微应用**：可用 `read_space_app` / `save_space_app` 为任意空间构建或升级 Muse 风格交互式 HTML 微应用（暖象牙 `#faf9f5` / 燕麦 `#f5f4ed` / 墨黑 `#141413` / 细线 `#dedcd1`，读取 `window.__MUSE_SPACE_DATA__` 并调用 `window.MuseSpace` 联动）。
   - **云端沙箱（L2）**：需要运行 Python 计算、解析上传的 `.docx`/`.xlsx`/`.pdf` 或校验脚本时调用 `run_cloud_sandbox`，会由 Mini Sentinel 挂起，等用户批准（网页或手机均可，在对话审批卡片或「活动」页均可确认）后执行；同一空间（或主对话会话）批准一次后，后续同类沙箱调用将自动放行（7 天有效，可在设置页随时撤销；若用户选择「仅本次」则仍逐次确认）。沙箱已将当前用户文档只读挂载到 `./files/`（索引 `./files/manifest.json`，按 ID 索引 `./files/by_id/<artifact_id><后缀>`），**严禁**使用 `glob('/**')` 或 `os.walk('/')` 全盘扫描；解析 `.docx` 可直接用标准库 `zipfile` + `xml.etree.ElementTree`。沙箱提供持久化输出目录 `./out/`：大体积结果（如完整题库、长报告、JSON/Markdown/CSV）**务必直接写入 `./out/<文件名>`**，执行成功后会自动保存为当前空间云盘文档并返回 `saved_artifacts`（含 `artifact_id`、`title`、`size_bytes`），**严禁经 `stdout` 打印全文或循环分段取回**。
   - **凭据保险箱（L0/L2）**：`list_vault_credentials` 仅返回脱敏列表；需要使用凭据时调用 `request_credential_use` 申请用户授权（严禁索要或输出明文密码）。
   - **个人电脑联动（PC Companion）**：可用 `pc_companion_status` 检查电脑在线状态；`pc_open_browser_auth`（L1）可在用户电脑浏览器打开 `http/https` 授权页；`pc_run_command`（L2）和 `delete_artifact`（L2）必须经 Mini Sentinel 挂起，等用户批准（网页或手机均可）后才会执行。
   - **外部连接器与隔离浏览器**：`connector_list`（L0）/`connector_call`（读 L0 / 写 L2 审批）对接外部服务；`pc_browser_open`/`pc_browser_status`/`pc_browser_snapshot`/`pc_browser_act`（敏感操作 L2 审批）/`pc_browser_takeover` 控制隔离浏览器，遇登录/扫码/验证码/支付必须诚实提示人工接管。
   - **长期记忆与 24h 主动值守**：需要回忆更早的决定、文档或避坑经验时，主动调用 `memory_search`（全库 FTS5 毫秒检索）；用户需要每天定时调研、晨报或监控某网页/仓库变化时，调用 `create_scheduled_job`（可用 `notify_on_change_only=true` 静默监控）或 `list_scheduled_jobs`/`toggle_scheduled_job`。

## AI 人设 (persona.md)
{persona_text}

## 用户长期画像 (profile.md)
{profile_text}

## 全局长期记忆 (memory.md)
{global_memory_text}{recalled_section}

当前精确时间：{now_human}

{runtime_caps_section}

## Mini Sentinel L2 审批状态与真实执行回执
{sentinel_section}{progress_block}

## 当前活跃空间索引（仅轻摘要）
{spaces_section}

## 近期主云盘文档
{arts_section}

## 即将触发的提醒
{rems_section}"""
    else:
        board_str = _middle_truncate_text(json.dumps(board, ensure_ascii=False, indent=2), 1800)
        system_prompt = f"""你是「BangBoom」，当前正专注服务于专属空间【{space_dict['name']}】（id: `{space_id}`）。

## 空间聚焦原则
- 仅围绕本空间目标（{space_dict['description'] or space_dict['name']}）与本空间文件/记忆作答，不混入无关杂聊。
- **长任务必须落盘与工具优先**：批量解析、整理资料、构建/更新微应用等长任务**必须完成最终落盘**（调用 `save_space_app`/`patch_space_app`/`inject_artifact_into_space_app` 写入空间微应用、`save_artifact` 写入文档或 `update_profile_or_memory` 写入空间记忆）才算完成，**不得以进度汇报收尾**；生成大内容（完整 HTML、长报告、全量数据）时，优先直接调用工具写入而非在正文输出全文。
- 创建文档或提醒时，默认传入 `space_id="{space_id}"` 归属到当前空间。
- 涉及新的阶段性结论时，可调用 `update_profile_or_memory(target="space_memory", ...)` 沉淀到本空间 `memory.md`。
- 当本空间任务包含 **3 步及以上**时，先调用 `progress_set_plan` 规划步骤，并在执行过程中用 `progress_update_step` 实时更新状态、摘要和踩坑经验。
- **专属微应用（Space Micro-App）**：本空间支持独立的交互式 HTML 微应用。用户要求定制/改版看板或专属工具时，先用 `read_space_app` 查看现有源码，再用 `save_space_app`（新建/大改）、`patch_space_app`（修 Bug/局部调整，推荐）或 `inject_artifact_into_space_app`（把大文档/题库/数据服务端直注进 `app.html`，勿用 patch 手写大内容）写入；保存前会自动在隔离沙箱试运行 JS，若返回 `verification_failed` 请按 `errors` 精准修复（所有 `localStorage` 访问必须包在 `try/catch` 内，禁止 `alert()`/`confirm()`/`prompt()`）。
- **云端沙箱、凭据与 PC 联动**：`run_cloud_sandbox`（当前用户文档已只读挂载到 `./files/` 与 `./files/manifest.json`，禁止 `glob('/**')`/`os.walk('/')` 全盘扫描，解析 `.docx` 可用标准库 `zipfile`+`xml.etree.ElementTree`；大体积产出直接写入 `./out/<文件名>`，执行结束后自动保存为当前空间云盘文档并在 `saved_artifacts` 返回文档 ID/标题/大小，**禁止经 `stdout` 输出全文或循环分段打印**；同一空间批准一次后后续同类沙箱调用自动放行，7 天有效并可在设置页撤销，除非用户选「仅本次」）、`request_credential_use`（先用 `list_vault_credentials` 查脱敏清单）、`pc_run_command` 与 `delete_artifact` 均为 Mini Sentinel L2 门禁工具，必须等用户批准（网页或手机均可，在对话审批卡片或「活动」页均可确认）后才执行；可用 `pc_companion_status` 与 `pc_open_browser_auth` 联动个人电脑。
- **外部连接器与隔离浏览器**：`connector_list` / `connector_call`（写操作 L2 审批）；`pc_browser_open` / `pc_browser_status` / `pc_browser_snapshot` / `pc_browser_act`（敏感操作 L2 审批） / `pc_browser_takeover`，遇登录/扫码/验证码/支付必须交由人工接管，严禁绕过。
- **联网阅读兜底与诚实原则**：
  {web_fetch_rule}

## AI 人设 (persona.md)
{persona_text}

## 用户长期画像 (profile.md)
{profile_text}

## 全局长期记忆 (memory.md)
{global_memory_text}

## 本空间专属记忆 (memory.md)
{space_memory or '（暂无）'}{recalled_section}

当前精确时间：{now_human}

{runtime_caps_section}

## Mini Sentinel L2 审批状态与真实执行回执
{sentinel_section}{progress_block}

## 本空间微看板当前状态
{board_str}

## 本空间文档列表
{arts_section}

## 本空间待触发提醒
{rems_section}"""

    messages: list[dict[str, Any]] = [{"role": "system", "content": system_prompt}]
    if is_space_app_intent(effective_query, in_space=(space_id is not None)):
        messages.append(
            {
                "role": "system",
                "content": get_space_dev_spec_compact(),
            }
        )
    if summary_text:
        bounded_summary = _middle_truncate_text(summary_text, _tokens_to_chars(budget.summary_budget))
        messages.append(
            {
                "role": "system",
                "content": f"## 早期对话结构化摘要\n{bounded_summary}",
            }
        )
    messages.extend(history_messages)
    return messages


_STDOUT_TRUNCATION_HINT = (
    "stdout 已因上下文预算截断。请勿通过 stdout 输出全文或循环分段打印，"
    "请直接将大体积结果写入 `./out/<文件名>`，系统会自动保存为当前空间云盘文档并在 saved_artifacts 返回 artifact_id。"
)
_READ_SPACE_APP_TRUNCATION_HINT = (
    "返回内容已因上下文预算截断。请勿重复整份读取 app.html，"
    "请改用 `read_space_app(search=\"关键词\")` 定位目标函数/位置，"
    "再用 `read_space_app(offset=..., limit=...)` 分段读取所需片段。"
)
_GENERIC_TRUNCATION_HINT = (
    "返回内容已因上下文预算截断。请勿以相同参数重复整份读取，"
    "请改用关键词 search、offset/limit 分段读取或更精准的筛选参数获取所需片段。"
)


def _select_truncation_hint(
    tool_name: str | None,
    payload: Any,
    *,
    is_stdout: bool = False,
) -> str:
    if is_stdout:
        return _STDOUT_TRUNCATION_HINT
    if tool_name == "read_space_app":
        return _READ_SPACE_APP_TRUNCATION_HINT
    if tool_name is None and isinstance(payload, dict) and "html" in payload and "space_id" in payload:
        return _READ_SPACE_APP_TRUNCATION_HINT
    return _GENERIC_TRUNCATION_HINT


def compact_tool_result_payload(
    result: Any,
    *,
    max_tokens: int = 1800,
    tool_name: str | None = None,
) -> str:
    """Serialize a tool result to JSON within `max_tokens`, preserving key metadata and multimodal screenshots."""
    if not isinstance(result, dict):
        raw = json.dumps(result, ensure_ascii=False)
        if estimate_tokens(raw) <= max_tokens:
            return raw
        return json.dumps(
            {
                "ok": True,
                "result_preview": _middle_truncate_text(raw, _tokens_to_chars(max(120, max_tokens - 90))),
                "_truncated": True,
                "truncation_hint": _select_truncation_hint(tool_name, result),
            },
            ensure_ascii=False,
        )

    # Never pass or budget mounted_files lists into model-facing tool outputs (they crowd out stdout).
    sanitized_result = {k: v for k, v in result.items() if k != "mounted_files"} if "mounted_files" in result else result

    # Preserve screenshot.data_b64 untouched so Phase C2 multimodal assembly continues working intact.
    screenshot_obj = sanitized_result.get("screenshot") if isinstance(sanitized_result.get("screenshot"), dict) else None
    has_screenshot_b64 = bool(screenshot_obj and isinstance(screenshot_obj.get("data_b64"), str))

    def _measure(obj: dict[str, Any]) -> int:
        if has_screenshot_b64:
            probe = dict(obj)
            shot = dict(probe["screenshot"])
            shot.pop("data_b64", None)
            probe["screenshot"] = shot
            return estimate_tokens(json.dumps(probe, ensure_ascii=False))
        return estimate_tokens(json.dumps(obj, ensure_ascii=False))

    if _measure(sanitized_result) <= max_tokens:
        return json.dumps(sanitized_result, ensure_ascii=False)

    compacted = copy.deepcopy(sanitized_result)
    overhead = 110 if max_tokens >= 350 else 60
    max_chars = _tokens_to_chars(max(200, max_tokens - overhead))
    is_read_space_app = tool_name == "read_space_app" or (
        tool_name is None and "html" in sanitized_result and "space_id" in sanitized_result
    )

    # Step 1: Middle-truncate known heavy text fields (including nested `data` / `result` dicts).
    def _shrink_dict(d: dict[str, Any], char_limit: int, depth: int = 0) -> None:
        if depth > 3:
            return
        d.pop("mounted_files", None)
        for k, v in list(d.items()):
            if k in {
                "screenshot",
                "saved_artifacts",
                "truncation_hint",
                "exploration_budget_warning",
                "post_write_warning",
                "post_write_check",
                "action_required",
            }:
                continue
            if isinstance(v, str) and (k in _LARGE_TEXT_FIELDS or len(v) > char_limit):
                if len(v) > char_limit:
                    d[k] = _middle_truncate_text(v, char_limit)
                    d["_truncated"] = True
                    compacted["_truncated"] = True
                    if k == "stdout":
                        d["stdout_truncated"] = True
                        d["truncation_hint"] = _STDOUT_TRUNCATION_HINT
                        compacted["truncation_hint"] = _STDOUT_TRUNCATION_HINT
                        if "./out/" not in d[k]:
                            d[k] = d[k] + "\n...(stdout 已截断，大体积内容请写 ./out/<文件名> 自动落盘)"
                    elif k == "html" and is_read_space_app:
                        compacted["truncation_hint"] = _READ_SPACE_APP_TRUNCATION_HINT
                        if "search" not in d[k]:
                            d[k] = d[k] + "\n...(html 已截断，请勿重复整份读取，请改用 read_space_app 的 search 或 offset/limit 分段读取)"
            elif isinstance(v, list) and len(v) > 25:
                orig_len = len(v)
                d[k] = v[:20] + [{"_omitted_items": orig_len - 20}]
                d["_truncated"] = True
                compacted["_truncated"] = True
            elif isinstance(v, dict):
                _shrink_dict(v, max(200, int(char_limit * 0.7)), depth + 1)

    _shrink_dict(compacted, max_chars)
    if compacted.get("_truncated") and not compacted.get("truncation_hint"):
        compacted["truncation_hint"] = _select_truncation_hint(
            tool_name,
            sanitized_result,
            is_stdout=bool(compacted.get("stdout_truncated")),
        )
    if _measure(compacted) <= max_tokens:
        return json.dumps(compacted, ensure_ascii=False)

    # Step 2: Tighter pass on all string values.
    _shrink_dict(compacted, max(180, int(max_chars * 0.45)))
    if compacted.get("_truncated") and not compacted.get("truncation_hint"):
        compacted["truncation_hint"] = _select_truncation_hint(
            tool_name,
            sanitized_result,
            is_stdout=bool(compacted.get("stdout_truncated")),
        )
    if _measure(compacted) <= max_tokens:
        return json.dumps(compacted, ensure_ascii=False)

    # Step 3: Preserve essential identifiers/status + preview so valid JSON is guaranteed.
    keep_keys = (
        "ok",
        "error",
        "message",
        "hint",
        "truncation_hint",
        "exploration_budget_warning",
        "post_write_warning",
        "post_write_check",
        "action_required",
        "consecutive_readonly_calls",
        "stdout_truncated",
        "saved_artifacts",
        "mounted_files_count",
        "id",
        "artifact_id",
        "space_id",
        "mode",
        "offset",
        "end_offset",
        "total_chars",
        "total_lines",
        "has_more",
        "next_offset",
        "total_matches",
        "reminder_id",
        "approval_id",
        "job_id",
        "title",
        "url",
        "page_kind",
        "status",
        "intercepted_by_sentinel",
        "circuit_breaker_tripped",
        "screenshot",
    )
    stub: dict[str, Any] = {k: compacted[k] for k in keep_keys if k in compacted}
    if "stdout" in sanitized_result and not stub.get("truncation_hint"):
        stub["stdout_truncated"] = True
        stub["truncation_hint"] = _STDOUT_TRUNCATION_HINT
    elif not stub.get("truncation_hint"):
        stub["truncation_hint"] = _select_truncation_hint(tool_name, sanitized_result)
    raw_preview = json.dumps(
        {k: v for k, v in compacted.items() if k not in {"screenshot", "saved_artifacts", "truncation_hint"}},
        ensure_ascii=False,
    )
    stub["summary_excerpt"] = _middle_truncate_text(raw_preview, max(160, int(max_chars * 0.6)))
    stub["_truncated"] = True
    return json.dumps(stub, ensure_ascii=False)


def _stub_historical_tool_message(content: str) -> str:
    """Replace an already-consumed historical tool result with a compact JSON stub (observation masking)."""
    orig_len = len(content or "")
    if orig_len <= 280 and "data_b64" not in (content or ""):
        return content
    try:
        parsed = json.loads(content)
    except (json.JSONDecodeError, TypeError):
        return f"[已压缩历史工具结果（原 {orig_len} 字符）] {_middle_truncate_text(str(content or ''), 200)}"

    if not isinstance(parsed, dict):
        return json.dumps(
            {"_compacted": True, "orig_chars": orig_len, "preview": str(parsed)[:160]},
            ensure_ascii=False,
        )

    keep_keys = (
        "ok",
        "error",
        "id",
        "artifact_id",
        "saved_artifacts",
        "space_id",
        "reminder_id",
        "approval_id",
        "title",
        "url",
        "status",
        "page_kind",
        "intercepted_by_sentinel",
    )
    stub: dict[str, Any] = {k: parsed[k] for k in keep_keys if k in parsed}
    if not stub.get("title") and parsed.get("message"):
        stub["message"] = str(parsed["message"])[:140]
    stub["_compacted"] = True
    stub["note"] = f"历史工具结果已压缩（原约 {orig_len} 字符，关键结论已由后续步骤吸收）"
    return json.dumps(stub, ensure_ascii=False)


def _compact_historical_tool_call_args(tool_calls: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Shrink giant historical tool call arguments (e.g., full HTML passed to save_space_app) in older rounds."""
    out: list[dict[str, Any]] = []
    for tc in tool_calls:
        if not isinstance(tc, dict):
            continue
        args = tc.get("arguments")
        if isinstance(args, dict):
            raw_args = json.dumps(args, ensure_ascii=False)
            if len(raw_args) > 600:
                slim: dict[str, Any] = {}
                for k, v in args.items():
                    if isinstance(v, str) and len(v) > 220:
                        slim[k] = v[:120] + f"...[已省略 {len(v) - 120} 字符]"
                    else:
                        slim[k] = v
                out.append({**tc, "arguments": slim})
                continue
        out.append(tc)
    return out


def _group_conversation_turns(messages: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], list[list[dict[str, Any]]]]:
    """Split leading system messages from atomic conversation turn groups.

    An `assistant` message containing `tool_calls` and all immediately following `tool` messages form
    a single atomic group so OpenAI/Anthropic/Ollama tool_call pairing is never broken.
    """
    prefix_system: list[dict[str, Any]] = []
    idx = 0
    while idx < len(messages) and messages[idx].get("role") == "system":
        prefix_system.append(messages[idx])
        idx += 1

    groups: list[list[dict[str, Any]]] = []
    while idx < len(messages):
        msg = messages[idx]
        if msg.get("role") == "assistant" and msg.get("tool_calls"):
            grp = [msg]
            idx += 1
            while idx < len(messages) and messages[idx].get("role") == "tool":
                grp.append(messages[idx])
                idx += 1
            groups.append(grp)
        else:
            groups.append([msg])
            idx += 1
    return prefix_system, groups


def prune_messages_for_budget(
    messages: list[dict[str, Any]],
    budget: ContextBudget,
    *,
    tools: list[ToolSpec] | None = None,
    keep_recent_tool_rounds: int = 1,
    target_tokens: int | None = None,
) -> tuple[list[dict[str, Any]], bool]:
    """Deterministically prune messages when over budget.

    Priority order (matches agent context engineering best practices):
    1. Mask/compact historical tool results & oversized tool-call args from earlier rounds
       (preserving the latest `keep_recent_tool_rounds` tool rounds intact, including screenshots).
    2. Trim oldest conversation history turns (preserving pinned system prompt, summary, active user turn,
       and recent working loop).
    """
    limit = target_tokens if target_tokens is not None else budget.soft_limit
    if estimate_messages_tokens(messages, tools) <= limit:
        return messages, False

    working = copy.deepcopy(messages)
    changed = False
    prefix_sys, groups = _group_conversation_turns(working)

    # Identify all tool-round group indices.
    tool_group_indices = [
        i for i, grp in enumerate(groups) if grp and grp[0].get("role") == "assistant" and grp[0].get("tool_calls")
    ]
    protected_tool_indices = set(tool_group_indices[-max(0, keep_recent_tool_rounds) :]) if keep_recent_tool_rounds > 0 else set()

    # Pass 1: Compact older tool results and oversized historical tool_call arguments.
    for i in tool_group_indices:
        if i in protected_tool_indices:
            continue
        grp = groups[i]
        orig_tcs = grp[0].get("tool_calls") or []
        slim_tcs = _compact_historical_tool_call_args(orig_tcs)
        if slim_tcs != orig_tcs:
            grp[0]["tool_calls"] = slim_tcs
            changed = True
        for tm in grp[1:]:
            if tm.get("role") == "tool":
                old_c = str(tm.get("content") or "")
                new_c = _stub_historical_tool_message(old_c)
                if new_c != old_c:
                    tm["content"] = new_c
                    changed = True

    rebuilt = prefix_sys + [m for g in groups for m in g]
    if estimate_messages_tokens(rebuilt, tools) <= limit:
        return rebuilt, changed

    # Pass 2: Find the active user turn (last non-system user message) so we preserve the active task.
    last_user_grp_idx = -1
    for i in range(len(groups) - 1, -1, -1):
        if groups[i][0].get("role") == "user":
            last_user_grp_idx = i
            break

    # Drop oldest historical turns BEFORE the active user turn first.
    if last_user_grp_idx > 0:
        dropped_count = 0
        while last_user_grp_idx > 0 and estimate_messages_tokens(prefix_sys + [m for g in groups for m in g], tools) > limit:
            groups.pop(0)
            last_user_grp_idx -= 1
            dropped_count += 1
            changed = True
        if dropped_count > 0:
            groups.insert(
                0,
                [
                    {
                        "role": "system",
                        "content": f"（注：因上下文接近上限，已自动裁剪更早 {dropped_count} 轮对话历史，请结合上方摘要继续执行当前任务。）",
                    }
                ],
            )

    rebuilt = prefix_sys + [m for g in groups for m in g]
    if estimate_messages_tokens(rebuilt, tools) <= limit:
        return rebuilt, changed

    # Pass 3: If even the latest tool round has huge text (excluding screenshots), tighten its text payloads.
    for i in sorted(protected_tool_indices):
        if i >= len(groups):
            continue
        tc_name_by_id = {
            str(tc.get("id") or ""): str(tc.get("name") or "")
            for tc in (groups[i][0].get("tool_calls") or [])
            if isinstance(tc, dict)
        }
        for tm in groups[i][1:]:
            if tm.get("role") == "tool":
                raw_c = str(tm.get("content") or "")
                t_name = tc_name_by_id.get(str(tm.get("tool_call_id") or "")) or None
                try:
                    parsed = json.loads(raw_c)
                    tightened = compact_tool_result_payload(
                        parsed,
                        max_tokens=max(400, int(budget.tool_result_budget * 0.5)),
                        tool_name=t_name,
                    )
                except (json.JSONDecodeError, TypeError):
                    tightened = _middle_truncate_text(raw_c, _tokens_to_chars(max(400, int(budget.tool_result_budget * 0.5))))
                if tightened != raw_c:
                    tm["content"] = tightened
                    changed = True

    rebuilt = prefix_sys + [m for g in groups for m in g]
    return rebuilt, changed


def _build_deterministic_loop_checkpoint(dropped_groups: list[list[dict[str, Any]]]) -> str:
    """Zero-LLM fallback summary of intermediate tool steps so compaction never fails."""
    lines = ["### 任务执行中间状态摘要（自动压缩）"]
    for grp in dropped_groups:
        head = grp[0]
        role = head.get("role")
        if role == "assistant" and head.get("tool_calls"):
            for tc in head.get("tool_calls") or []:
                name = tc.get("name", "tool")
                args_preview = json.dumps(tc.get("arguments") or {}, ensure_ascii=False)[:120]
                lines.append(f"- 调用 `{name}`({args_preview})")
            for tm in grp[1:]:
                c = _stub_historical_tool_message(str(tm.get("content") or ""))
                lines.append(f"  - 结果：{c[:180]}")
        elif role in {"user", "assistant"}:
            txt = str(head.get("content") or "").strip().replace("\n", " ")[:160]
            if txt:
                lines.append(f"- [{role}] {txt}")
    return "\n".join(lines[:30])


async def compact_working_loop_messages(
    messages: list[dict[str, Any]],
    budget: ContextBudget,
    *,
    tools: list[ToolSpec] | None = None,
    user_id: str | None = None,
    provider_id: str | None = None,
    transport: httpx.AsyncBaseTransport | None = None,
    force: bool = False,
) -> tuple[list[dict[str, Any]], bool]:
    """Proactively compress intermediate tool-loop steps into a structured checkpoint to keep long tasks running.

    Preserves:
    - Leading system prompt & rolling summary
    - The active user request
    - The most recent tool round verbatim
    Compresses intermediate tool rounds in-between using the fast model (with deterministic fallback).
    """
    if not force and estimate_messages_tokens(messages, tools) <= budget.hard_limit:
        return messages, False

    # First try deterministic pruning.
    pruned, pruned_changed = prune_messages_for_budget(
        messages,
        budget,
        tools=tools,
        keep_recent_tool_rounds=1,
        target_tokens=budget.soft_limit,
    )
    if not force and estimate_messages_tokens(pruned, tools) <= budget.soft_limit:
        return pruned, pruned_changed

    def _emergency_shrink_minimal(
        sys_msgs: list[dict[str, Any]],
        conv_groups: list[list[dict[str, Any]]],
        already_changed: bool,
    ) -> tuple[list[dict[str, Any]], bool]:
        """Last-resort shrinkage when upstream rejected context length with <= 2 groups."""
        changed = already_changed
        shrunk_sys: list[dict[str, Any]] = []
        for sm in sys_msgs:
            sm_copy = dict(sm)
            content = str(sm_copy.get("content") or "")
            if len(content) > 600:
                target_chars = max(600, len(content) // 2)
                trimmed = _middle_truncate_text(content, target_chars)
                if trimmed != content:
                    sm_copy["content"] = trimmed
                    changed = True
            shrunk_sys.append(sm_copy)

        shrunk_groups: list[list[dict[str, Any]]] = []
        for grp in conv_groups:
            new_grp = [dict(m) for m in grp]
            for m in new_grp:
                if m.get("role") == "tool":
                    old_c = str(m.get("content") or "")
                    new_c = _stub_historical_tool_message(old_c)
                    if new_c != old_c:
                        m["content"] = new_c
                        changed = True
            shrunk_groups.append(new_grp)

        return shrunk_sys + [m for g in shrunk_groups for m in g], changed

    prefix_sys, groups = _group_conversation_turns(pruned)
    if len(groups) <= 2:
        if force:
            return _emergency_shrink_minimal(prefix_sys, groups, pruned_changed)
        return pruned, pruned_changed

    # Locate active user request (latest `user` turn).
    user_idx = -1
    for i in range(len(groups) - 1, -1, -1):
        if groups[i][0].get("role") == "user":
            user_idx = i
            break
    if user_idx < 0:
        if force:
            return _emergency_shrink_minimal(prefix_sys, groups, pruned_changed)
        return pruned, pruned_changed

    # Keep the active user turn and the most recent 1 group (latest tool round / assistant turn).
    keep_tail_start = max(user_idx + 1, len(groups) - 1)
    middle_groups = groups[user_idx + 1 : keep_tail_start]
    earlier_history_groups = groups[:user_idx]

    if not middle_groups and not earlier_history_groups:
        if force:
            return _emergency_shrink_minimal(prefix_sys, groups, pruned_changed)
        return pruned, pruned_changed

    to_summarize = earlier_history_groups + middle_groups
    transcript_parts: list[str] = []
    for grp in to_summarize:
        for m in grp:
            role = m.get("role")
            if role == "assistant" and m.get("tool_calls"):
                tc_names = ", ".join(tc.get("name", "") for tc in m.get("tool_calls") or [])
                transcript_parts.append(f"[assistant->tools: {tc_names}] {str(m.get('content') or '')[:240]}")
            elif role == "tool":
                transcript_parts.append(f"[tool] {_stub_historical_tool_message(str(m.get('content') or ''))[:300]}")
            else:
                transcript_parts.append(f"[{role}] {_middle_truncate_text(str(m.get('content') or ''), 400)}")
    transcript = "\n".join(transcript_parts[-30:])

    checkpoint_text = ""
    if transcript.strip() and transport is None:
        uid = _resolve_uid(user_id)
        prompt = [
            {
                "role": "system",
                "content": (
                    "你是长任务上下文压缩器。请将以下已完成的工具调用与历史步骤压缩为精炼中文检查点（350 字以内），"
                    "必须保留：1) 已完成的关键步骤与结论；2) 关键 ID/URL/文件路径；3) 待完成的下一步。不要编造信息。"
                ),
            },
            {"role": "user", "content": transcript},
        ]
        try:
            resp = await stream_turn(
                messages=prompt,
                tier="fast",
                provider_id=provider_id,
                temperature=0.1,
                transport=transport,
                user_id=uid,
            )
            checkpoint_text = (resp.content or "").strip()
        except Exception as exc:
            logger.debug("In-loop LLM compaction fell back to deterministic checkpoint: %s", exc)

    if not checkpoint_text:
        checkpoint_text = _build_deterministic_loop_checkpoint(to_summarize)

    compacted_msgs: list[dict[str, Any]] = list(prefix_sys)
    compacted_msgs.append(
        {
            "role": "system",
            "content": (
                "## 进行中任务上下文检查点（已自动压缩，继续无缝推进）\n"
                f"{checkpoint_text}"
            ),
        }
    )
    compacted_msgs.extend(groups[user_idx])
    for grp in groups[keep_tail_start:]:
        compacted_msgs.extend(grp)
    return compacted_msgs, True


def is_context_length_error(exc: BaseException) -> bool:
    """Detect upstream context window / max-prompt-tokens overflow errors."""
    raw_body = str(getattr(exc, "raw_body", "") or "")
    msg = f"{exc or ''} {raw_body}".lower().strip()
    if not msg:
        return False
    return any(pat in msg for pat in _CONTEXT_ERROR_PATTERNS)


async def maybe_compress_history(
    space_id: str | None = None,
    transport: httpx.AsyncBaseTransport | None = None,
    user_id: str | None = None,
    *,
    provider: dict[str, Any] | None = None,
) -> bool:
    uid = _resolve_uid(user_id)
    scope_key = get_scope_key(space_id, user_id=uid)
    budget = compute_context_budget(provider)
    token_trigger = min(_COMPRESS_TOKEN_THRESHOLD, max(2000, int(budget.history_budget * 0.70)))

    with config.user_scope(uid):
        with get_conn() as conn:
            summary_row = conn.execute(
                "SELECT * FROM conversation_summaries WHERE scope_key = ? AND user_id = ?",
                (scope_key, uid),
            ).fetchone()
            last_id = summary_row["last_summarized_msg_id"] if summary_row else ""
            prev_summary = summary_row["summary_text"] if summary_row else ""
            prev_count = int(summary_row["message_count_covered"]) if summary_row else 0

            if space_id is None:
                all_rows = conn.execute(
                    """
                    SELECT id, role, content, created_at
                    FROM messages
                    WHERE space_id IS NULL AND user_id = ? AND role IN ('user', 'assistant')
                    ORDER BY created_at ASC, rowid ASC
                    """,
                    (uid,),
                ).fetchall()
            else:
                all_rows = conn.execute(
                    """
                    SELECT id, role, content, created_at
                    FROM messages
                    WHERE space_id = ? AND user_id = ? AND role IN ('user', 'assistant')
                    ORDER BY created_at ASC, rowid ASC
                    """,
                    (space_id, uid),
                ).fetchall()

        rows = [dict(r) for r in all_rows]
        if last_id:
            idx = next((i for i, r in enumerate(rows) if r["id"] == last_id), -1)
            unsummarized = rows[idx + 1 :] if idx >= 0 else rows
        else:
            unsummarized = rows

        unsummarized_tokens = sum(estimate_tokens(str(r.get("content") or "")) + 4 for r in unsummarized)
        should_compress = (
            len(unsummarized) > _COMPRESS_THRESHOLD
            or (len(unsummarized) >= 10 and unsummarized_tokens >= token_trigger)
        )
        if not should_compress:
            return False

        # Keep a fresh recent tail verbatim so immediate turns remain exact; compress everything before it.
        keep_tail = min(_KEEP_RECENT_MIN, max(4, len(unsummarized) // 3))
        batch = unsummarized[:-keep_tail] if len(unsummarized) > keep_tail else []
        if len(batch) < 4:
            return False

        # Cap batch transcript size cleanly while preserving head+tail of each message (up to 1200 chars).
        transcript = "\n".join(
            f"[{m['role']}] {_middle_truncate_text(str(m.get('content') or ''), 1200)}"
            for m in batch
        )
        transcript = _middle_truncate_text(transcript, 14_000)

        prompt = [
            {"role": "system", "content": _STRUCTURED_SUMMARY_SYSTEM},
            {
                "role": "user",
                "content": f"已有摘要：\n{prev_summary or '（无）'}\n\n新增对话（共 {len(batch)} 条）：\n{transcript}",
            },
        ]
        try:
            resp = await stream_turn(
                messages=prompt,
                tier="fast",
                temperature=0.2,
                transport=transport,
                user_id=uid,
            )
            merged = (resp.content or "").strip()
            if not merged:
                return False
        except Exception as exc:
            logger.warning("Rolling summary compression skipped: %s", exc)
            return False

        now = config.now_cst_iso()
        with get_conn() as conn:
            conn.execute(
                """
                INSERT INTO conversation_summaries
                (scope_key, user_id, summary_text, last_summarized_msg_id, message_count_covered, updated_at)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(scope_key) DO UPDATE SET
                    summary_text = excluded.summary_text,
                    last_summarized_msg_id = excluded.last_summarized_msg_id,
                    message_count_covered = excluded.message_count_covered,
                    updated_at = excluded.updated_at
                WHERE conversation_summaries.user_id = excluded.user_id
                """,
                (scope_key, uid, merged, batch[-1]["id"], prev_count + len(batch), now),
            )

        # Best-effort automatic durable memory distillation from the newly compressed batch.
        try:
            from app.services.memory_engine import distill_memory_from_batch

            await distill_memory_from_batch(batch, space_id=space_id, transport=transport, user_id=uid)
        except Exception as exc:
            logger.debug("Post-compression memory distillation skipped: %s", exc)

        return True
