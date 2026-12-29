from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import re
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, AsyncIterator

import httpx

from app import config
from app.db.database import get_conn, get_setting, new_id
from app.prompts.space_dev_spec import get_space_dev_spec_lean, is_space_app_intent
from app.services.context_builder import (
    build_agent_messages,
    compact_tool_result_payload,
    compact_working_loop_messages,
    compute_context_budget,
    is_context_length_error,
    maybe_compress_history,
    prune_messages_for_budget,
)
from app.services.llm_router import (
    estimate_messages_tokens,
    extract_text_tool_calls,
    format_friendly_llm_error,
    load_provider,
    stream_turn,
    strip_leaked_dsml_markup,
)
from app.services.progress_store import build_snapshot as build_progress_snapshot
from app.services.sft_logger import record_sft_trajectory
from app.services.space_app_store import get_space_app, save_space_app
from app.services.tools import (
    TOOL_SPECS,
    ToolExecContext,
    execute_tool,
    resolve_task_chain_id,
    scrub_sensitive_data,
)
from app.services.tool_registry import record_tool_call
from app.services.web_research import web_fetch

logger = logging.getLogger("mini-muse.agent")

_HTML_FENCE_RE = re.compile(r"```(?:html|htm)\s*\n([\s\S]*?)```", re.IGNORECASE)
_URL_RE = re.compile(r"https?://[^\s<>\"'\]\)）}，。；：、]+", re.IGNORECASE)
_OPEN_THINK = "<think>"
_CLOSE_THINK = "</think>"

_APP_STRONG_KEYWORDS = (
    "save_space_app",
    "app.html",
    "微应用",
    "交互式页面",
    "交互空间",
    "单文件html",
    "单文件 html",
    "专属页面",
)
_APP_ACTION_KEYWORDS = ("生成", "设计", "制作", "创建", "改版", "重写", "构建", "开发", "修改", "优化", "升级")
_APP_TARGET_KEYWORDS = ("html", "网页", "页面", "前端", "追踪器", "仪表盘", "小工具")
_APP_EDIT_KEYWORDS = ("修改", "改版", "升级", "修复", "优化", "调整", "新增", "添加", "增加")


def _is_space_app_generation_request(user_text: str) -> bool:
    t = (user_text or "").strip().lower()
    if not t:
        return False
    if any(k in t for k in _APP_STRONG_KEYWORDS):
        return True
    if any(a in t for a in _APP_ACTION_KEYWORDS) and any(g in t for g in _APP_TARGET_KEYWORDS):
        return True
    return False


def _resolve_uid(user_id: str | None = None) -> str:
    return config.validate_user_id(user_id) if user_id else config.get_current_user_id()


def _load_user_message_text(user_msg_id: str, user_id: str | None = None) -> str:
    uid = _resolve_uid(user_id)
    with get_conn() as conn:
        row = conn.execute(
            "SELECT content FROM messages WHERE id = ? AND user_id = ?",
            (user_msg_id, uid),
        ).fetchone()
    return str(row["content"] or "") if row else ""


def _extract_urls_from_text(text: str, limit: int = 2) -> list[str]:
    urls: list[str] = []
    seen: set[str] = set()
    for match in _URL_RE.finditer(text or ""):
        cleaned = match.group(0).rstrip(".,;:!?`'\"")
        if not cleaned or cleaned in seen:
            continue
        seen.add(cleaned)
        urls.append(cleaned)
        if len(urls) >= limit:
            break
    return urls


async def _prefetch_urls_for_lean_mode(
    user_text: str,
    transport: httpx.AsyncBaseTransport | None = None,
) -> list[dict[str, Any]]:
    urls = _extract_urls_from_text(user_text, limit=2)
    if not urls:
        return []
    results: list[dict[str, Any]] = []
    for url in urls:
        try:
            res = await web_fetch(url=url, max_chars=2500, transport=transport)
            if isinstance(res, dict) and res.get("ok"):
                results.append(
                    {
                        "url": str(res.get("url") or url),
                        "ok": True,
                        "title": str(res.get("title") or "").strip(),
                        "page_kind": str(res.get("page_kind") or "").strip(),
                        "hint": str(res.get("hint") or "").strip(),
                        "content": str(res.get("content") or "")[:2500],
                    }
                )
            else:
                err_msg = ""
                hint_msg = ""
                if isinstance(res, dict):
                    err_msg = str(res.get("error") or res.get("hint") or "抓取未成功").strip()
                    hint_msg = str(res.get("hint") or "").strip()
                results.append(
                    {
                        "url": url,
                        "ok": False,
                        "error": err_msg[:200] or "抓取未成功",
                        "hint": hint_msg[:200],
                    }
                )
        except Exception as exc:
            logger.warning("Lean-mode URL pre-fetch skipped for %s: %s", url, exc)
            results.append({"url": url, "ok": False, "error": str(exc)[:200], "hint": ""})
    return results


def _build_lean_ollama_app_messages(
    space_id: str,
    user_text: str,
    prefetched_pages: list[dict[str, Any]] | None = None,
    user_id: str | None = None,
) -> list[dict[str, Any]]:
    """Build a compact prompt without 20+ tool schemas so small local models get ~5K extra context."""
    uid = _resolve_uid(user_id)
    with get_conn() as conn:
        row = conn.execute(
            "SELECT name, description, board_json FROM spaces WHERE id = ? AND user_id = ?",
            (space_id, uid),
        ).fetchone()
    if not row:
        return [{"role": "user", "content": user_text}]

    space_name = str(row["name"] or "专属空间")
    space_desc = str(row["description"] or "").strip()
    try:
        board = json.loads(row["board_json"] or "{}")
    except json.JSONDecodeError:
        board = {}
    key_facts = [str(x)[:80] for x in (board.get("key_facts") or [])[:6] if str(x).strip()]
    checklist = [
        f"- [{'x' if c.get('done') else ' '}] {str(c.get('text') or '')[:60]}"
        for c in (board.get("checklist") or [])[:6]
        if isinstance(c, dict) and str(c.get("text") or "").strip()
    ]

    meta_lines = [f"空间名：{space_name}"]
    if space_desc:
        meta_lines.append(f"简介：{space_desc[:120]}")
    if key_facts:
        meta_lines.append("核心约束：" + "；".join(key_facts))
    if checklist:
        meta_lines.append("当前待办：\n" + "\n".join(checklist))

    existing_section = ""
    if any(k in user_text for k in _APP_EDIT_KEYWORDS):
        try:
            cur_app = get_space_app(space_id)
            cur_html = str(cur_app.get("html") or "").strip()
            if cur_html and len(cur_html) <= 10_000:
                existing_section = f"\n\n## 当前已有 app.html（在此基础上按需修改）\n```html\n{cur_html}\n```"
        except Exception:
            pass

    prefetch_section = ""
    if prefetched_pages:
        blocks: list[str] = []
        for idx, page in enumerate(prefetched_pages, start=1):
            p_url = str(page.get("url") or "")
            if page.get("ok"):
                title = str(page.get("title") or "无标题")
                kind = str(page.get("page_kind") or "")
                hint = str(page.get("hint") or "")
                excerpt = str(page.get("content") or "")[:2500]
                header = f"### 参考网页 {idx}：{title}\nURL：{p_url}"
                if kind:
                    header += f"（类型：{kind}）"
                if hint:
                    header += f"\n提示：{hint}"
                blocks.append(f"{header}\n内容摘录：\n{excerpt or '（正文为空）'}")
            else:
                err = str(page.get("error") or "抓取失败")
                hint = str(page.get("hint") or "")
                line = f"### 参考网页 {idx}（抓取失败）\nURL：{p_url}\n原因：{err}"
                if hint and hint != err:
                    line += f"\n提示：{hint}"
                blocks.append(line)
        prefetch_section = (
            "\n\n## 参考网页摘录（服务端已预抓取；抓取失败或受限页面请如实说明，严禁编造）\n"
            + "\n\n".join(blocks)
        )

    system_prompt = (
        "你是单文件前端微应用开发助手。请直接生成一个完整、简洁、立即可用的单文件 HTML，"
        "放入唯一一个 ```html ... ``` 代码块中（必须从 `<!DOCTYPE html>` 写到 `</html>`，"
        "不要省略代码，不要输出 `<|im_start|>` 等控制符）。\n\n"
        + get_space_dev_spec_lean()
        + "\n\n## 当前空间信息\n"
        + "\n".join(meta_lines)
        + existing_section
        + prefetch_section
    )
    return [
        {"role": "system", "content": system_prompt},
        {"role": "user", "content": user_text},
    ]


class ThinkTagSplitter:
    """Incrementally split inline <think>...</think> blocks from streaming text."""

    def __init__(self) -> None:
        self._in_think = False
        self._buf = ""

    def feed(self, chunk: str) -> list[tuple[str, str]]:
        if not chunk:
            return []
        self._buf += chunk
        out: list[tuple[str, str]] = []
        while self._buf:
            tag = _CLOSE_THINK if self._in_think else _OPEN_THINK
            idx = self._buf.lower().find(tag)
            if idx >= 0:
                if idx > 0:
                    out.append(("reasoning" if self._in_think else "text", self._buf[:idx]))
                self._buf = self._buf[idx + len(tag) :]
                self._in_think = not self._in_think
                continue

            # Hold back any suffix that might be the start of <think> or </think>.
            keep = 0
            lower_buf = self._buf.lower()
            max_check = min(len(lower_buf), len(tag) - 1)
            for k in range(max_check, 0, -1):
                if tag.startswith(lower_buf[-k:]):
                    keep = k
                    break
            emit_len = len(self._buf) - keep
            if emit_len > 0:
                out.append(("reasoning" if self._in_think else "text", self._buf[:emit_len]))
                self._buf = self._buf[emit_len:]
            break
        return out

    def flush(self) -> list[tuple[str, str]]:
        if not self._buf:
            return []
        rem = self._buf
        self._buf = ""
        return [("reasoning" if self._in_think else "text", rem)]


def _extract_standalone_html_block(text: str) -> str | None:
    """Extract the largest complete HTML document from fenced ```html blocks."""
    best = ""
    for match in _HTML_FENCE_RE.finditer(text or ""):
        body = match.group(1).strip()
        lower = body.lower()
        if ("<!doctype" in lower or "<html" in lower) and "</html>" in lower and len(body) >= 120:
            if len(body) > len(best):
                best = body
    return best or None


_BUS_FINISHED_TTL_SEC = 1800.0
_BUS_PRUNE_THRESHOLD = 100
SSE_HEARTBEAT_INTERVAL_SEC = 15.0
SSE_REPLAY_TOOL_MAX_TOKENS = 220
SSE_REPLAY_FIELD_MAX_CHARS = 600
SSE_REPLAY_EVENT_MAX_CHARS = 1800


@dataclass
class TaskStreamBus:
    user_id: str = config.DEFAULT_ADMIN_USER_ID
    history: list[tuple[str, dict[str, Any]]] = field(default_factory=list)
    subscribers: list[asyncio.Event] = field(default_factory=list)
    finished: bool = False
    finished_at: float | None = None
    active_retry: dict[str, Any] | None = None

    def publish(self, event: str, data: dict[str, Any]) -> None:
        self.history.append((event, data))
        if event == "retry":
            self.active_retry = dict(data) if isinstance(data, dict) else {"message": str(data)}
        elif event in {"delta", "reasoning", "tool_start", "tool_end", "continuing", "done", "error"}:
            self.active_retry = None
        if event in {"done", "error"}:
            self.finished = True
            self.finished_at = time.monotonic()
        for waiter in list(self.subscribers):
            waiter.set()


_BUSES: dict[str, TaskStreamBus] = {}
_BG_TASKS: set[asyncio.Task] = set()
DEFAULT_MAX_TOOL_STEPS = 30
MAX_TOOL_STEPS_CAP = 60
MAX_STEP_CONTINUATIONS = 2
MAX_APPROVAL_RESUME_DEPTH = 3
SANDBOX_MAX_CONSECUTIVE_CALLS = 8
DUPLICATE_TOOL_CALL_THRESHOLD = 3
POLLING_DUPLICATE_TOOL_CALL_THRESHOLD = 6
LARGE_TOOL_RESULT_DEDUP_CHARS = 20_000
MAX_COMPLETION_GATE_RETRIES = 1
MAX_COMPLETION_GATE_TOTAL_RETRIES = 2
READ_ONLY_EXPLORATION_SOFT_LIMIT = 10
READ_ONLY_EXPLORATION_HARD_LIMIT = 16
COMPLETION_GATE_RETRY_PROMPT = (
    "你尚未完成落盘，请继续完成，不要以进度汇报收尾；"
    "大文件用 read_space_app 的 search/offset 定位，"
    "大文档/题库/数据接入微应用优先调用 inject_artifact_into_space_app 服务端直注（勿用 patch 手写大内容）；"
    f"注意只读探索预算（连续只读达 {READ_ONLY_EXPLORATION_SOFT_LIMIT} 次提醒、达 {READ_ONLY_EXPLORATION_HARD_LIMIT} 次拦截），"
    "请尽快写入落盘或汇报明确卡点。"
)


def _build_last_write_failed_retry_prompt(tool_name: str, error_text: str) -> str:
    err_detail = (error_text or "写入返回错误").strip()[:240]
    return (
        f"最后一次写入类工具 `{tool_name}` 执行失败（原因：{err_detail}），且之后尚未有成功的写入修复，"
        "当前不能标记为完成！请立即定位原因并修复失败的写入"
        "（大文件先用 read_space_app(search=...) 或 offset/limit 确认精确原文后再调用 patch_space_app，"
        "大文档/题库数据优先用 inject_artifact_into_space_app 服务端直注）；"
        "修复成功后再给出清晰的完成总结，不要以进度叙述收尾，也不要在写入未修复前声称已完成。"
    )


def _build_incomplete_narrative_after_write_retry_prompt() -> str:
    return (
        "虽然此前已有落盘操作，但你的回复仍以未完成的进度叙述收尾（如“接下来/准备/先定位…”），"
        "当前不能直接判定任务完成。如仍有未完成的修补或验证步骤，请立即执行完毕；"
        "如全部落盘均已就绪，请直接输出清晰、完整的最终完成总结（或明确说明卡点原因），不要以进度汇报收尾。"
    )
_POLLING_TOOL_NAMES = frozenset(
    {
        "pc_companion_status",
        "pc_browser_status",
        "pc_browser_snapshot",
    }
)
READ_ONLY_EXPLORATION_TOOL_NAMES = frozenset(
    {
        "read_space_app",
        "read_artifact",
        "web_search",
        "web_fetch",
        "memory_search",
        "list_vault_credentials",
        "list_scheduled_jobs",
        "connector_list",
        "progress_get_lessons",
        "pc_companion_status",
        "pc_browser_status",
        "pc_browser_snapshot",
    }
)
PERSISTENCE_TOOL_NAMES = frozenset(
    {
        "save_artifact",
        "save_space_app",
        "patch_space_app",
        "inject_artifact_into_space_app",
        "promote_to_space",
        "route_to_space",
        "update_profile_or_memory",
        "create_reminder",
        "create_scheduled_job",
    }
)
_SANDBOX_STREAK_NEUTRAL_TOOLS = frozenset(
    {
        "progress_set_plan",
        "progress_update_step",
        "progress_record_lesson",
        "progress_get_lessons",
    }
)
_PERSISTENCE_STRONG_KEYWORDS = (
    "落盘",
    "写入",
    "保存为文档",
    "保存到云盘",
    "存成文档",
    "导出为",
    "接入",
    "改版",
    "修补",
    "更新微应用",
    "新建空间",
    "建一个空间",
    "开一个空间",
    "派生空间",
    "同步到空间",
    "写进",
    "刷题视图",
    "app.html",
    "save_artifact",
    "save_space_app",
    "patch_space_app",
    "inject_artifact_into_space_app",
    "promote_to_space",
    "route_to_space",
)
_PERSISTENCE_ACTION_KEYWORDS = (
    "整理",
    "汇总",
    "解析",
    "导入",
    "生成",
    "制作",
    "创建",
    "构建",
    "修改",
    "更新",
    "修复",
    "优化",
    "重构",
    "完善",
    "添加",
    "增加",
    "集成",
    "保存",
)
_PERSISTENCE_TARGET_KEYWORDS = (
    "题库",
    "微应用",
    "页面",
    "视图",
    "文档",
    "报告",
    "简报",
    "清单",
    "空间",
    "卡片",
    "看板",
    "数据",
    "文件",
    "笔记",
)
_USER_ADVICE_TAIL_RE = re.compile(
    r"^(?:接下来|后续|然后|现在|之后|你可以|您可以|请)?[，,、\s]*(?:你|您)(?:可以|可|需要|只需|直接|随时)"
)
_INCOMPLETE_TAIL_RE = re.compile(
    r"(?:"
    r"^(?:(?:好的|好|明白|了解|现在|接下来|下面|下一步|随后|目前|看来|由于[^，。！？\n]{0,36})[，,：:\s]*)?"
    r"(?:我(?:先|需要|要|将|会|准备|打算|正在|马上|继续|再|来)"
    r"|让我(?:先|来|继续|再)"
    r"|现在(?:开始|先|需要|去|来|定位|查看|读取|检查|修改|写入|处理|重新)"
    r"|接下来(?:我|先|需要|将|准备|开始|去|来|定位|查看|读取|修改|写入|落盘|接入|处理|继续)"
    r"|下面(?:我|先|开始|来|定位|查看|修改|写入)"
    r"|下一步(?:我|先|需要|将|准备|开始|定位|查看|修改|写入)"
    r"|准备(?:开始|先|定位|查看|读取|修改|写入|落盘|接入|替换)"
    r"|正在(?:定位|查看|读取|检查|解析|处理|准备|写入)"
    r"|马上(?:定位|查看|读取|修改|写入|落盘|接入|开始))"
    r"|(?:我需要先|我需要定位|我接下来|接下来我(?:将|会|要|需要|先|准备)|现在(?:先)?定位|准备(?:进行|开始|写入|修改|替换|落盘|接入)|让我先(?:定位|查看|读取|检查|搜索)|先(?:定位|查找|读取|检查)[^。！？\n]{0,30}(?:位置|函数|代码|结构|片段|入口))"
    r")"
)
_TRUNCATION_COMPLAINT_RE = re.compile(
    r"(?:被截断|内容截断|输出截断|源码截断|中间被省略|未完整返回|没有完整返回|看不到完整|截断了)"
)
_CONCLUSION_MARKER_RE = re.compile(
    r"(?:已完成|已保存|已落盘|已更新|已写入|已修补|已接入|总结如下|结论如下|处理完成|最终结果|最终结论|建议如下|解决方案|无法完成|失败原因|卡点如下|原因如下)"
)


def _normalize_sandbox_code_hash(code: str) -> str:
    norm = str(code or "").replace("\r\n", "\n").strip()
    if not norm:
        return ""
    return hashlib.sha256(norm.encode("utf-8")).hexdigest()


def _stable_tool_args_hash(tool_name: str, arguments: Any) -> str:
    payload = arguments if arguments is not None else {}
    serialized = json.dumps(
        payload,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        default=str,
    )
    return hashlib.sha256(f"{tool_name}:{serialized}".encode("utf-8")).hexdigest()


def _build_duplicate_tool_error(tool_name: str, attempt: int, threshold: int) -> str:
    if tool_name == "read_space_app":
        return (
            f"重复调用熔断：同一任务内已以完全相同的参数重复调用 read_space_app 第 {attempt} 次（阈值 {threshold}），"
            "已阻止再次执行。请勿重复整份读取或重复相同查询，请改用 read_space_app(search=\"关键词\") 定位目标函数/位置，"
            "或用 read_space_app(offset=..., limit=...) 分段读取后调用 patch_space_app 完成修改。"
        )
    if tool_name == "read_artifact":
        return (
            f"重复调用熔断：同一任务内已以完全相同的参数重复调用 read_artifact 第 {attempt} 次（阈值 {threshold}），"
            "已阻止再次执行。请直接复用前文已读取内容，或改用 run_cloud_sandbox 从 ./files/ 读取处理。"
        )
    if tool_name == "web_fetch":
        return (
            f"重复调用熔断：同一任务内已以完全相同的参数重复调用 web_fetch 第 {attempt} 次（阈值 {threshold}），"
            "已阻止再次执行。如需继续阅读后续内容，请调整 offset 参数分段续读或更换链接。"
        )
    return (
        f"重复调用熔断：同一任务内已以完全相同的参数重复调用 {tool_name} 第 {attempt} 次（阈值 {threshold}），"
        "已阻止再次执行。请更换参数、换用其他工具或直接推进下一步落盘操作。"
    )


def _build_exploration_soft_warning(consecutive_count: int) -> str:
    remaining = max(0, READ_ONLY_EXPLORATION_HARD_LIMIT - 1 - consecutive_count)
    return (
        f"只读探索预算提醒：当前已连续执行 {consecutive_count} 次只读探索且尚未成功写入"
        f"（软阈值 {READ_ONLY_EXPLORATION_SOFT_LIMIT}，达 {READ_ONLY_EXPLORATION_HARD_LIMIT} 次将阻止继续只读，剩余 {remaining} 次缓冲）。"
        "下一步必须立即执行写入落盘（大文档/题库/数据接入微应用优先调用 inject_artifact_into_space_app 服务端直注，"
        "局部修改用 patch_space_app，新建用 save_space_app，文档用 save_artifact），"
        "或直接向用户清晰汇报阻塞卡点，不要继续反复探索。"
    )


def _build_exploration_hard_error(tool_name: str, attempt_count: int) -> str:
    return (
        f"只读探索预算耗尽：本任务已连续发起 {attempt_count} 次只读探索（硬上限 {READ_ONLY_EXPLORATION_HARD_LIMIT}）"
        f"且仍未完成写入，已阻止继续调用只读工具 `{tool_name}`。"
        "请立即执行写入落盘（大文档/题库/数据接入微应用优先调用 inject_artifact_into_space_app 服务端直注，"
        "局部改动用 patch_space_app，新建用 save_space_app，保存文档用 save_artifact），"
        "或停止调用工具直接向用户说明卡点原因与缺失信息。"
    )


def _canonical_large_result_fingerprint(result: Any) -> tuple[str, int]:
    """Compute a stable content hash and character length for large-result deduplication."""
    if isinstance(result, dict):
        canonical = {
            k: v
            for k, v in result.items()
            if k not in {"dev_spec_compact", "mounted_files", "exploration_budget_warning", "consecutive_readonly_calls"}
        }
    else:
        canonical = result
    raw = json.dumps(
        canonical,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        default=str,
    )
    return hashlib.sha256(raw.encode("utf-8")).hexdigest(), len(raw)


def _is_tool_message_intact_in_context(messages: list[dict[str, Any]], tool_call_id: str) -> bool:
    for msg in messages:
        if msg.get("role") == "tool" and msg.get("tool_call_id") == tool_call_id:
            content = str(msg.get("content") or "")
            return '"_compacted":true' not in content.replace(" ", "") and '"_deduplicated":true' not in content.replace(" ", "")
    return False


def _build_deduplicated_tool_reference(
    result: Any,
    *,
    prev: dict[str, Any],
    orig_chars: int,
    tool_name: str,
) -> str:
    ref_payload: dict[str, Any] = {
        "ok": bool(result.get("ok", True)) if isinstance(result, dict) else True,
        "_deduplicated": True,
        "ref_step": prev["step"],
        "ref_tool_call_id": prev["tool_call_id"],
        "ref_tool": prev["tool"],
        "orig_chars": orig_chars,
    }
    if isinstance(result, dict):
        for k in (
            "space_id",
            "artifact_id",
            "title",
            "url",
            "mode",
            "total_chars",
            "total_lines",
            "saved_artifacts",
            "consecutive_readonly_calls",
            "exploration_budget_warning",
        ):
            if k in result:
                ref_payload[k] = result[k]
    extra_tip = (
        "如需定位或查看局部片段，请改用 read_space_app(search=...) 或 offset/limit。"
        if tool_name == "read_space_app"
        else "请直接复用前文结果或更换查询参数，勿重复获取相同大体积内容。"
    )
    ref_payload["message"] = (
        f"本工具返回内容（约 {orig_chars} 字符）与第 {prev['step']} 步 `{prev['tool']}` 结果完全相同，"
        f"上下文已保留先前结果，此处以简短引用替代以防塞爆上下文。{extra_tip}"
    )
    return json.dumps(ref_payload, ensure_ascii=False)


def _is_persistence_expected_task(
    *,
    user_prompt_text: str,
    space_id: str | None,
    attachment_ids: list[str] | None,
    steps_log: list[dict[str, Any]],
    resume_context: dict[str, Any] | None,
) -> bool:
    """Return True when the task clearly expects a persisted deliverable (space app/artifact/space update),
    avoiding false positives on ordinary Q&A tasks."""
    prompt = (user_prompt_text or "").strip()
    lower = prompt.lower()

    if prompt:
        if is_space_app_intent(prompt, in_space=bool(space_id)) or _is_space_app_generation_request(prompt):
            return True
        if any(k in lower for k in _PERSISTENCE_STRONG_KEYWORDS):
            return True
        if any(a in prompt for a in _PERSISTENCE_ACTION_KEYWORDS) and any(
            t in prompt for t in _PERSISTENCE_TARGET_KEYWORDS
        ):
            return True
        if attachment_ids and any(a in prompt for a in _PERSISTENCE_ACTION_KEYWORDS):
            return True

    if resume_context is not None:
        return True

    sandbox_steps = 0
    for step in steps_log:
        tname = str(step.get("tool") or "")
        if tname in {"read_space_app", "progress_set_plan"}:
            return True
        if tname == "run_cloud_sandbox":
            sandbox_steps += 1
    if sandbox_steps >= 2:
        return True

    return False


def _looks_like_incomplete_progress_narrative(text: str) -> bool:
    """Detect final assistant text that ends with an unfinished progress/next-step statement
    or complains about truncation without delivering a conclusion."""
    raw = (text or "").strip()
    if not raw:
        return False

    non_empty_lines = [ln.strip() for ln in raw.splitlines() if ln.strip()]
    last_line = non_empty_lines[-1] if non_empty_lines else raw
    tail = raw[-180:].strip()
    sentences = [
        seg.strip(" \t\r\n*`~—-•·：:….")
        for seg in re.split(r"[。！？!?\n]+", tail)
        if seg.strip(" \t\r\n*`~—-•·：:….")
    ]
    last_sentence = sentences[-1] if sentences else last_line.strip(" \t\r\n*`~—-•·：:….")

    for candidate in (last_sentence, last_line.strip(" \t\r\n*`~—-•·")):
        if not candidate:
            continue
        if _USER_ADVICE_TAIL_RE.search(candidate):
            continue
        if _INCOMPLETE_TAIL_RE.search(candidate):
            return True

    if _TRUNCATION_COMPLAINT_RE.search(raw) and not _CONCLUSION_MARKER_RE.search(raw):
        return True

    return False
AUTO_RESUME_ACTION_TYPES = frozenset(
    {
        "run_cloud_sandbox",
        "pc_run_command",
        "connector_call",
        "pc_browser_act",
        "use_vault_credential",
    }
)
_RESUME_TRANSPORT_OVERRIDE: httpx.AsyncBaseTransport | None = None

_ACTION_TO_TOOL_NAME = {
    "run_cloud_sandbox": "run_cloud_sandbox",
    "pc_run_command": "pc_run_command",
    "connector_call": "connector_call",
    "pc_browser_act": "pc_browser_act",
    "use_vault_credential": "request_credential_use",
    "delete_artifact": "delete_artifact",
}


def _format_attachment_hint(attachment_ids: list[str], user_id: str) -> str:
    """Describe attached cloud artifacts, including sandbox ./files/ paths for binary docs."""
    cleaned = [str(aid).strip() for aid in attachment_ids if str(aid).strip()]
    if not cleaned:
        return ""
    rows_by_id: dict[str, dict[str, Any]] = {}
    try:
        placeholders = ",".join("?" for _ in cleaned)
        with get_conn() as conn:
            rows = conn.execute(
                f"SELECT id, title, rel_path, mime_type FROM artifacts WHERE user_id = ? AND id IN ({placeholders})",
                (user_id, *cleaned),
            ).fetchall()
        rows_by_id = {str(r["id"]): dict(r) for r in rows}
    except Exception:
        rows_by_id = {}

    parts: list[str] = []
    has_binary = False
    text_exts = {".md", ".txt", ".json", ".csv", ".py", ".js", ".ts", ".yaml", ".yml"}
    for aid in cleaned:
        rec = rows_by_id.get(aid)
        if not rec:
            parts.append(aid)
            continue
        rel_path = str(rec.get("rel_path") or "")
        fname = Path(rel_path.replace("\\", "/")).name
        ext = Path(fname).suffix.lower()
        mime = str(rec.get("mime_type") or "")
        is_text = mime.startswith("text/") or ext in text_exts
        if is_text:
            parts.append(f"{aid}（{fname or rec.get('title') or aid}，文本可直接用 read_artifact 读取）")
        else:
            has_binary = True
            sbx_path = f"./files/{fname}" if fname else f"./files/by_id/{aid}{ext}"
            parts.append(f"{aid}（{fname or rec.get('title') or aid}，沙箱路径 `{sbx_path}` 或 `./files/by_id/{aid}{ext}`）")

    hint = "用户在本条消息中附带了云盘文档：" + "；".join(parts) + "。"
    if has_binary:
        hint += (
            "二进制/富文档（如 .docx/.xlsx/.pdf）无法通过 read_artifact 直接读全文，"
            "可调用 run_cloud_sandbox 直接读取 `./files/` 下的对应文件（索引见 `./files/manifest.json`；"
            "解析 `.docx` 可直接使用 Python 标准库 `zipfile` + `xml.etree.ElementTree` 读取 `word/document.xml`，严禁全盘 glob 扫描）。"
            "大体积解析结果请直接写入 `./out/<文件名>` 自动保存为当前空间云盘文档，不要通过 stdout 打印全文。"
        )
    else:
        hint += "如需查看请调用 read_artifact。"
    return hint


def _build_approval_resume_turn(
    resume_context: dict[str, Any],
    *,
    existing_messages: list[dict[str, Any]],
    tool_result_budget: int,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Build protocol-valid messages feeding an approved L2 execution result back as a tool result."""
    approval_id = str(resume_context.get("approval_id") or "")
    action_type = str(resume_context.get("action_type") or "")
    payload = resume_context.get("payload") if isinstance(resume_context.get("payload"), dict) else {}
    exec_result = (
        resume_context.get("execution_result")
        if isinstance(resume_context.get("execution_result"), dict)
        else {}
    )
    resume_depth = max(1, int(resume_context.get("resume_depth") or 1))
    tool_name = _ACTION_TO_TOOL_NAME.get(action_type, action_type or "run_cloud_sandbox")

    if action_type == "run_cloud_sandbox":
        raw_args: dict[str, Any] = {
            "code": str(payload.get("code") or ""),
            "language": str(payload.get("language") or "python"),
            "timeout_sec": int(payload.get("timeout_sec") or 20),
            "reason": str(payload.get("reason") or ""),
        }
    elif action_type == "pc_run_command":
        raw_args = {
            "command": str(payload.get("command") or ""),
            "cwd": str(payload.get("cwd") or ""),
            "reason": str(payload.get("reason") or ""),
        }
    elif action_type == "connector_call":
        raw_args = {
            "connector_id": str(payload.get("connector_id") or ""),
            "action": str(payload.get("action") or ""),
            "params": payload.get("params") if isinstance(payload.get("params"), dict) else {},
        }
    elif action_type == "pc_browser_act":
        raw_args = {
            k: payload[k]
            for k in ("action", "ref", "url", "direction", "target_label")
            if payload.get(k)
        }
        if payload.get("value") or payload.get("value_enc"):
            raw_args["value"] = "***"
    elif action_type == "use_vault_credential":
        raw_args = {
            "credential_id": str(payload.get("credential_id") or ""),
            "purpose": str(payload.get("purpose") or ""),
        }
    else:
        raw_args = {
            k: v
            for k, v in payload.items()
            if k not in {"value_enc", "execution_result", "source_msg_id", "provider_id", "resume_depth", "task_id"}
        }

    safe_args = scrub_sensitive_data(
        raw_args,
        mask_keys={"value"} if action_type == "pc_browser_act" else None,
    )
    safe_exec = scrub_sensitive_data(exec_result)
    if isinstance(safe_exec, dict):
        safe_exec.pop("mounted_files", None)
    exec_ok = bool(safe_exec.get("ok", safe_exec.get("executed", False)))

    if exec_ok:
        continuation_instruction = (
            "审批已通过且执行成功。请直接基于上述真实执行输出继续完成用户的原始请求"
            "（若已通过 `./out/` 自动保存了文档，可直接引用 `saved_artifacts` 中的 `artifact_id`；"
            "或继续整理结构化要点、调用 `save_artifact` 落盘文档、调用 `save_space_app`/`patch_space_app` 写入空间微应用或给出最终回复），"
            "长任务必须完成最终落盘才算完成，不得以进度汇报收尾，无需重复提交相同的审批。"
        )
    elif resume_depth < MAX_APPROVAL_RESUME_DEPTH:
        continuation_instruction = (
            f"审批已通过，但本次执行失败或超时（第 {resume_depth}/{MAX_APPROVAL_RESUME_DEPTH} 次自动续跑）。"
            "请仔细检查 `error` / `stderr` 定位原因，修正脚本或换用更稳妥的方法重试"
            "（用户云盘文档位于 `./files/`，索引见 `./files/manifest.json`，大体积产出直接写 `./out/<文件名>` 自动落盘，解析 `.docx` 可用标准库 `zipfile` + `xml.etree.ElementTree`，严禁全盘扫描）；"
            "若无需重试或无法通过工具解决，请向用户如实说明原因和建议。"
        )
    else:
        continuation_instruction = (
            f"审批已通过，但本次执行仍失败或超时，且已达到自动续跑上限（{MAX_APPROVAL_RESUME_DEPTH} 次）。"
            "请勿再提交同类高危审批重试，请直接向用户清晰汇总报错原因、已尝试步骤与建议的手动处理方式。"
        )

    tool_result_obj: dict[str, Any] = {
        "approval_id": approval_id,
        "status": "approved",
        "action_type": action_type,
        "resume_attempt": resume_depth,
        "max_resume_attempts": MAX_APPROVAL_RESUME_DEPTH,
        **(safe_exec if isinstance(safe_exec, dict) else {"result": safe_exec}),
        "continuation_instruction": continuation_instruction,
    }

    suffix = re.sub(r"[^a-zA-Z0-9_-]", "", approval_id)[-12:] or "0"
    tool_call_id = f"apr_resume_{suffix}"

    injected: list[dict[str, Any]] = []
    last_role = existing_messages[-1].get("role") if existing_messages else ""
    if last_role != "user":
        status_zh = "执行成功" if exec_ok else ("执行超时" if safe_exec.get("timed_out") else "执行失败")
        injected.append(
            {
                "role": "user",
                "content": (
                    f"[系统回传 · 审批已{status_zh}] 用户已批准审批单 `{approval_id}`（`{tool_name}`），"
                    "以下是审批通过后的真实工具执行结果，请据此继续完成刚才的任务。"
                ),
            }
        )
    injected.append(
        {
            "role": "assistant",
            "content": "",
            "tool_calls": [
                {
                    "id": tool_call_id,
                    "name": tool_name,
                    "arguments": safe_args,
                }
            ],
        }
    )
    injected.append(
        {
            "role": "tool",
            "tool_call_id": tool_call_id,
            "content": compact_tool_result_payload(
                tool_result_obj,
                max_tokens=tool_result_budget,
                tool_name=tool_name,
            ),
        }
    )

    if exec_ok:
        summary = f"审批已通过并执行成功（{approval_id}）"
    elif safe_exec.get("timed_out"):
        summary = f"审批已通过但执行超时，已回传错误尝试修复（{approval_id}）"
    else:
        err_short = str(safe_exec.get("error") or safe_exec.get("stderr") or "执行失败").strip()[:80]
        summary = f"审批执行失败（{err_short}），已回传分析"

    step_entry = {
        "step": 1,
        "tool": tool_name,
        "args": safe_args,
        "status": "done" if exec_ok else "error",
        "summary": summary[:140],
        "ts": config.now_cst_iso(),
    }
    return injected, step_entry


def _prune_finished_buses() -> None:
    if len(_BUSES) <= _BUS_PRUNE_THRESHOLD:
        return
    now_mono = time.monotonic()
    stale_ids = [
        tid
        for tid, b in list(_BUSES.items())
        if b.finished
        and not b.subscribers
        and b.finished_at is not None
        and (now_mono - b.finished_at) >= _BUS_FINISHED_TTL_SEC
    ]
    for tid in stale_ids:
        _BUSES.pop(tid, None)


def get_or_create_bus(task_id: str, user_id: str | None = None) -> TaskStreamBus:
    uid = _resolve_uid(user_id)
    _prune_finished_buses()
    bus = _BUSES.get(task_id)
    if bus is None:
        bus = TaskStreamBus(user_id=uid)
        _BUSES[task_id] = bus
    elif bus.user_id != uid:
        raise PermissionError(f"任务 {task_id} 不属于当前用户")
    return bus


def is_task_bus_live(task_id: str, user_id: str | None = None) -> bool:
    """Return True if task_id currently has an unfinished in-memory stream bus owned by user_id."""
    uid = _resolve_uid(user_id)
    bus = _BUSES.get(task_id)
    return bool(bus is not None and bus.user_id == uid and not bus.finished)


def can_access_task(task_id: str, user_id: str) -> bool:
    """Return True iff task_id is owned by user_id (checked against live bus or DB)."""
    try:
        uid = config.validate_user_id(user_id)
    except ValueError:
        return False
    bus = _BUSES.get(task_id)
    if bus is not None:
        return bus.user_id == uid
    with get_conn() as conn:
        row = conn.execute(
            "SELECT user_id FROM tasks WHERE id = ?",
            (task_id,),
        ).fetchone()
    return bool(row and row["user_id"] == uid)


def _compact_json_value_for_stream(
    value: Any,
    *,
    tool_name: str | None = None,
    max_tokens: int = SSE_REPLAY_TOOL_MAX_TOKENS,
    max_chars: int = SSE_REPLAY_FIELD_MAX_CHARS,
) -> Any:
    """Compact a large dict/list/string payload using compact_tool_result_payload conventions."""
    try:
        serialized = json.dumps(value, ensure_ascii=False, default=str)
    except Exception:
        serialized = str(value)
    if len(serialized) <= max_chars:
        return value
    compacted_str = compact_tool_result_payload(
        value,
        max_tokens=max_tokens,
        tool_name=tool_name,
    )
    try:
        parsed = json.loads(compacted_str)
        if isinstance(parsed, dict):
            parsed.setdefault("_compacted_for_replay", True)
            parsed.setdefault("orig_chars", len(serialized))
        return parsed
    except (json.JSONDecodeError, TypeError):
        return compacted_str


def _slim_step_dict(step: dict[str, Any], *, max_tokens: int = SSE_REPLAY_TOOL_MAX_TOKENS) -> dict[str, Any]:
    """Keep step UI metadata intact while compacting oversized args/result/output payloads."""
    if not isinstance(step, dict):
        return {}
    tool_name = str(step.get("tool") or "") or None
    out: dict[str, Any] = {}
    for k, v in step.items():
        if k in {"step", "tool", "status", "summary", "ts"}:
            out[k] = v
        elif k in {"args", "result", "output", "data", "payload", "html", "content", "stdout", "stderr"}:
            out[k] = _compact_json_value_for_stream(
                v,
                tool_name=tool_name,
                max_tokens=max_tokens,
                max_chars=SSE_REPLAY_FIELD_MAX_CHARS,
            )
        else:
            out[k] = _compact_json_value_for_stream(
                v,
                tool_name=tool_name,
                max_tokens=max_tokens,
                max_chars=SSE_REPLAY_FIELD_MAX_CHARS,
            )
    try:
        total_len = len(json.dumps(out, ensure_ascii=False, default=str))
    except Exception:
        total_len = 0
    if total_len > SSE_REPLAY_EVENT_MAX_CHARS:
        compact_str = compact_tool_result_payload(out, max_tokens=max_tokens, tool_name=tool_name)
        try:
            compact_obj = json.loads(compact_str)
            if isinstance(compact_obj, dict):
                for keep in ("step", "tool", "status", "summary", "ts"):
                    if keep in step:
                        compact_obj[keep] = step[keep]
                compact_obj["_compacted_for_replay"] = True
                return compact_obj
        except (json.JSONDecodeError, TypeError):
            pass
    return out


def _slim_progress_snapshot(snapshot: dict[str, Any]) -> dict[str, Any]:
    """Ensure runtime task steps inside a progress_updated snapshot carry compact step summaries."""
    if not isinstance(snapshot, dict):
        return {}
    out = dict(snapshot)
    rt = snapshot.get("runtime_tasks")
    if isinstance(rt, list):
        slim_rt: list[dict[str, Any]] = []
        for item in rt:
            if not isinstance(item, dict):
                continue
            item_copy = dict(item)
            raw_steps = item.get("steps")
            if isinstance(raw_steps, list):
                item_copy["steps"] = [
                    {
                        k: s[k]
                        for k in ("step", "tool", "status", "summary", "ts")
                        if isinstance(s, dict) and k in s
                    }
                    for s in raw_steps
                ]
            slim_rt.append(item_copy)
        out["runtime_tasks"] = slim_rt
    return out


def _slim_event_for_replay(event: str, payload: dict[str, Any]) -> dict[str, Any]:
    """Slim an SSE event payload for reconnect replay while preserving all UI semantics."""
    if not isinstance(payload, dict):
        return {}
    if event in {"tool_start", "tool_end"}:
        return _slim_step_dict(payload)
    if event == "progress_updated":
        return _slim_progress_snapshot(payload)
    if event == "done" and isinstance(payload.get("steps"), list):
        out = dict(payload)
        out["steps"] = [
            _slim_step_dict(s) if isinstance(s, dict) else s
            for s in payload["steps"]
        ]
        return out
    return payload


def _build_replay_events(history: list[tuple[str, dict[str, Any]]]) -> list[tuple[str, dict[str, Any]]]:
    """Build a slimmed replay sequence from bus.history without dropping delta/reasoning/approvals."""
    if not history:
        return []

    completed_steps: set[Any] = set()
    last_progress_idx = -1
    last_tool_progress_idx = -1
    last_after_tool_progress_idx = -1

    for idx, (ev, payload) in enumerate(history):
        if ev == "tool_end" and isinstance(payload, dict) and "step" in payload:
            completed_steps.add(payload["step"])
            last_after_tool_progress_idx = idx
        elif ev == "progress_updated":
            last_progress_idx = idx
        elif ev == "tool_progress":
            last_tool_progress_idx = idx
        elif ev in {"delta", "done", "error"}:
            last_after_tool_progress_idx = idx

    keep_tool_progress_idx = (
        last_tool_progress_idx if last_tool_progress_idx > last_after_tool_progress_idx else -1
    )

    out: list[tuple[str, dict[str, Any]]] = []
    for idx, (ev, payload) in enumerate(history):
        if ev == "progress_updated" and idx != last_progress_idx:
            continue
        if ev == "tool_progress" and idx != keep_tool_progress_idx:
            continue
        if (
            ev == "tool_start"
            and isinstance(payload, dict)
            and "step" in payload
            and payload["step"] in completed_steps
        ):
            continue
        out.append((ev, _slim_event_for_replay(ev, payload)))
    return out


def format_sse(event: str, data: dict[str, Any]) -> str:
    return f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"


def _format_heartbeat_sse(bus: TaskStreamBus | None = None) -> str:
    active_retry = bus.active_retry if bus is not None else None
    ping_payload: dict[str, Any] = {
        "ts": config.now_cst_iso(),
        "status": "retrying" if active_retry else "alive",
    }
    if active_retry:
        ping_payload["retry"] = dict(active_retry)
    return ": heartbeat\n" + format_sse("ping", ping_payload)


async def subscribe_task_sse(task_id: str, user_id: str | None = None) -> AsyncIterator[str]:
    uid = _resolve_uid(user_id)
    bus = _BUSES.get(task_id)
    if bus is not None and bus.user_id != uid:
        yield format_sse("error", {"message": "任务不存在"})
        return
    if bus is None:
        # Fallback to DB state if server restarted or task finished earlier.
        with get_conn() as conn:
            row = conn.execute(
                "SELECT * FROM tasks WHERE id = ? AND user_id = ?",
                (task_id, uid),
            ).fetchone()
            if not row:
                yield format_sse("error", {"message": "任务不存在"})
                return
            task = dict(row)
            msg_row = conn.execute(
                """
                SELECT * FROM messages
                WHERE task_id = ? AND user_id = ? AND role = 'assistant'
                ORDER BY created_at DESC LIMIT 1
                """,
                (task_id, uid),
            ).fetchone()
        steps = json.loads(task.get("steps_json") or "[]")
        for s in steps:
            yield format_sse("tool_end", _slim_event_for_replay("tool_end", s))
        if task["status"] in {"succeeded", "waiting_approval"}:
            done_payload: dict[str, Any] = {"task_id": task_id, "status": task["status"]}
            if msg_row:
                m = dict(msg_row)
                done_payload["message"] = {
                    "id": m["id"],
                    "space_id": m["space_id"],
                    "task_id": m["task_id"],
                    "role": m["role"],
                    "content": m["content"],
                    "attachments": json.loads(m.get("attachments_json") or "[]"),
                    "model_used": m.get("model_used"),
                    "input_tokens": int(m.get("input_tokens") or 0),
                    "output_tokens": int(m.get("output_tokens") or 0),
                    "created_at": m["created_at"],
                }
            yield format_sse("done", done_payload)
        else:
            err_msg = task.get("error_text") or (
                "任务连接已失效，请刷新查看最新状态" if task["status"] == "running" else task["status"]
            )
            yield format_sse("error", {"task_id": task_id, "message": err_msg})
        return

    # Register waiter BEFORE reading history and advance via cursor so replay-vs-live
    # never loses events and high-volume streams never drop chunks on a bounded queue.
    waiter = asyncio.Event()
    bus.subscribers.append(waiter)
    cursor = 0
    try:
        # Phase 1: Slimmed replay of history prefix already present at subscribe/reconnect time.
        replay_end = len(bus.history)
        if replay_end > 0:
            replay_events = _build_replay_events(bus.history[:replay_end])
            cursor = replay_end
            for ev, payload in replay_events:
                yield format_sse(ev, payload)
                if ev in {"done", "error"}:
                    return

        # Phase 2: Live stream tail + periodic keepalive heartbeat.
        while True:
            while cursor < len(bus.history):
                ev, payload = bus.history[cursor]
                cursor += 1
                yield format_sse(ev, _slim_event_for_replay(ev, payload))
                if ev in {"done", "error"}:
                    return
            if bus.finished:
                return
            waiter.clear()
            if cursor < len(bus.history) or bus.finished:
                continue
            try:
                await asyncio.wait_for(waiter.wait(), timeout=SSE_HEARTBEAT_INTERVAL_SEC)
            except asyncio.TimeoutError:
                yield _format_heartbeat_sse(bus)
    finally:
        if waiter in bus.subscribers:
            bus.subscribers.remove(waiter)


def _update_task_steps(
    task_id: str,
    steps: list[dict[str, Any]],
    token_total: int,
    status: str | None = None,
    user_id: str | None = None,
) -> None:
    uid = _resolve_uid(user_id)
    with get_conn() as conn:
        if status:
            conn.execute(
                "UPDATE tasks SET steps_json = ?, token_total = ?, status = ? WHERE id = ? AND user_id = ?",
                (json.dumps(steps, ensure_ascii=False), token_total, status, task_id, uid),
            )
        else:
            conn.execute(
                "UPDATE tasks SET steps_json = ?, token_total = ? WHERE id = ? AND user_id = ?",
                (json.dumps(steps, ensure_ascii=False), token_total, task_id, uid),
            )


async def run_agent_task(
    *,
    task_id: str,
    space_id: str | None,
    user_msg_id: str,
    attachment_ids: list[str] | None = None,
    provider_id: str | None = None,
    transport: httpx.AsyncBaseTransport | None = None,
    user_id: str | None = None,
    resume_context: dict[str, Any] | None = None,
) -> dict[str, Any]:
    effective_uid = _resolve_uid(user_id)
    with config.user_scope(effective_uid):
        return await _run_agent_task_scoped(
            task_id=task_id,
            space_id=space_id,
            user_msg_id=user_msg_id,
            attachment_ids=attachment_ids,
            provider_id=provider_id,
            transport=transport,
            effective_uid=effective_uid,
            resume_context=resume_context,
        )


_CONTINUATION_MARKER = "## 自动续跑进度摘要"


def _build_step_continuation_summary(
    steps_log: list[dict[str, Any]],
    *,
    continuation_idx: int,
    max_continuations: int,
) -> str:
    recent = steps_log[-10:]
    lines = [
        f"{_CONTINUATION_MARKER}（第 {continuation_idx}/{max_continuations} 次续跑，累计已执行 {len(steps_log)} 步）",
        "近期已完成步骤：",
    ]
    for s in recent:
        tool_name = str(s.get("tool") or "tool")
        status = str(s.get("status") or "done")
        summary = str(s.get("summary") or "").strip()[:120]
        lines.append(f"- 第 {s.get('step', '?')} 步 `{tool_name}` [{status}]：{summary or '完成'}")
    lines.append(
        "请基于已有上下文与上述进度无缝继续执行剩余步骤，直到真正完成最终落盘（如用 inject_artifact_into_space_app 服务端直注大文档进微应用、patch_space_app/save_space_app 写入微应用或 save_artifact 保存文档）并交付最终结果；"
        f"注意只读探索预算（连续只读达 {READ_ONLY_EXPLORATION_SOFT_LIMIT} 次提醒、达 {READ_ONLY_EXPLORATION_HARD_LIMIT} 次拦截），不要重复已完成步骤，也不要仅以进度汇报收尾。"
    )
    return "\n".join(lines)


def _inject_continuation_summary(
    messages: list[dict[str, Any]],
    summary_text: str,
) -> list[dict[str, Any]]:
    """Insert/replace the auto-continuation summary among leading system messages for protocol safety."""
    leading_sys: list[dict[str, Any]] = []
    rest: list[dict[str, Any]] = []
    in_prefix = True
    for msg in messages:
        if in_prefix and msg.get("role") == "system":
            if _CONTINUATION_MARKER in str(msg.get("content") or ""):
                continue
            leading_sys.append(msg)
        else:
            in_prefix = False
            rest.append(msg)
    leading_sys.append({"role": "system", "content": summary_text})
    return leading_sys + rest


async def _run_agent_task_scoped(
    *,
    task_id: str,
    space_id: str | None,
    user_msg_id: str,
    attachment_ids: list[str] | None = None,
    provider_id: str | None = None,
    transport: httpx.AsyncBaseTransport | None = None,
    effective_uid: str,
    resume_context: dict[str, Any] | None = None,
) -> dict[str, Any]:
    bus = get_or_create_bus(task_id, user_id=effective_uid)
    max_steps = max(
        1,
        min(
            int(get_setting("max_tool_steps", str(DEFAULT_MAX_TOOL_STEPS), user_id=effective_uid) or DEFAULT_MAX_TOOL_STEPS),
            MAX_TOOL_STEPS_CAP,
        ),
    )
    resume_depth = int((resume_context or {}).get("resume_depth") or 0)
    task_chain_id = str((resume_context or {}).get("task_chain_id") or "").strip() or resolve_task_chain_id(
        task_id, user_id=effective_uid
    )
    ctx = ToolExecContext(
        task_id=task_id,
        current_space_id=space_id,
        source_msg_id=user_msg_id or None,
        provider_id=provider_id,
        transport=transport,
        resume_depth=resume_depth,
        task_chain_id=task_chain_id,
    )

    steps_log: list[dict[str, Any]] = []
    total_input_tokens = 0
    total_output_tokens = 0
    final_text_parts: list[str] = []
    last_model = ""
    last_provider_id = provider_id or ""
    waiting_approval = False
    messages: list[dict[str, Any]] = []
    final_turn_reasoning = ""
    saved_space_app_via_tool = False
    has_persistence_tool_success = False
    last_persistence_tool_failed = False
    last_persistence_tool_name = ""
    last_persistence_tool_error = ""
    is_ollama_space = False
    lean_ollama_app_mode = False
    active_prov: dict[str, Any] | None = None
    ended_with_tool_calls = False
    consecutive_sandbox_calls = 0
    executed_sandbox_code_hashes: set[str] = set()
    sandbox_circuit_broken = False
    sandbox_circuit_reason = ""
    tool_call_sig_counts: dict[tuple[str, str], int] = {}
    large_result_registry: dict[str, dict[str, Any]] = {}
    consecutive_readonly_calls = 0
    completion_gate_retries = 0
    completion_gate_reason_counts: dict[str, int] = {}
    completion_gate_failed = False
    completion_gate_reason = ""
    completion_gate_error = ""
    if resume_context and str(resume_context.get("action_type") or "") == "run_cloud_sandbox":
        consecutive_sandbox_calls = 1
        resumed_payload = resume_context.get("payload") if isinstance(resume_context.get("payload"), dict) else {}
        resumed_hash = _normalize_sandbox_code_hash(str(resumed_payload.get("code") or ""))
        if resumed_hash:
            executed_sandbox_code_hashes.add(resumed_hash)

    try:
        try:
            active_prov = load_provider(provider_id, user_id=effective_uid)
            is_ollama_space = bool(space_id) and active_prov.get("protocol") == "ollama"
        except Exception:
            active_prov = None
            is_ollama_space = False

        ctx_budget = compute_context_budget(
            active_prov,
            active_prov.get("strong_model") if active_prov else None,
        )

        user_prompt_text = _load_user_message_text(user_msg_id, user_id=effective_uid) if user_msg_id else ""
        initial_resume_step: dict[str, Any] | None = None
        if not resume_context and is_ollama_space and space_id and _is_space_app_generation_request(user_prompt_text):
            lean_ollama_app_mode = True
            prefetched_pages = await _prefetch_urls_for_lean_mode(user_prompt_text, transport=transport)
            messages = _build_lean_ollama_app_messages(
                space_id,
                user_prompt_text,
                prefetched_pages=prefetched_pages,
                user_id=effective_uid,
            )
        else:
            messages = build_agent_messages(
                space_id,
                user_id=effective_uid,
                query_text=user_prompt_text,
                provider=active_prov,
                model=active_prov.get("strong_model") if active_prov else None,
            )
            if is_space_app_intent(user_prompt_text, in_space=bool(space_id)):
                ctx.space_dev_spec_injected = True
            if attachment_ids:
                att_hint = _format_attachment_hint(attachment_ids, user_id=effective_uid)
                if att_hint:
                    messages.append({"role": "system", "content": att_hint})
            if is_ollama_space:
                messages.append(
                    {
                        "role": "system",
                        "content": (
                            "## 本地 Ollama 实时流式微应用模式\n"
                            "当用户要求创建、改版或更新当前空间的交互式微应用 HTML 页面时，请**不要**把整份 HTML 放进 "
                            "`save_space_app` 工具参数里（Ollama 会缓冲整段工具参数，导致界面长时间空白）。"
                            "请直接在回复正文中使用一个完整的 ```html ... ``` 代码块输出单文件 HTML"
                            "（包含 `<!DOCTYPE html>` 到 `</html>`，且避免省略代码），系统会实时展示生成进度并在输出结束后自动保存到当前空间微应用。"
                        ),
                    }
                )
            if resume_context:
                injected_msgs, initial_resume_step = _build_approval_resume_turn(
                    resume_context,
                    existing_messages=messages,
                    tool_result_budget=ctx_budget.tool_result_budget,
                )
                messages.extend(injected_msgs)

        turn_tools = None if lean_ollama_app_mode else TOOL_SPECS
        turn_max_steps = 1 if lean_ollama_app_mode else max_steps
        max_continuations = 0 if lean_ollama_app_mode else max(0, int(MAX_STEP_CONTINUATIONS))
        allowed_tool_names = {t.name for t in turn_tools} if turn_tools else None

        bus.publish("start", {"task_id": task_id, "space_id": space_id})
        if initial_resume_step is not None:
            steps_log.append(initial_resume_step)
            bus.publish("tool_end", initial_resume_step)
            _update_task_steps(task_id, steps_log, 0, user_id=effective_uid)
            if resume_context:
                resumed_exec = (
                    resume_context.get("execution_result")
                    if isinstance(resume_context.get("execution_result"), dict)
                    else {}
                )
                for sa in list(resumed_exec.get("saved_artifacts") or []):
                    art_id = str(sa.get("artifact_id") or "").strip()
                    if not art_id:
                        continue
                    card = {
                        "card_type": "artifact_created",
                        "artifact_id": art_id,
                        "title": str(sa.get("title") or art_id),
                        "summary": str(sa.get("summary") or f"沙箱 ./out/ 自动落盘（{sa.get('size_bytes', 0)} 字节）"),
                        "space_id": sa.get("space_id"),
                        "size_bytes": int(sa.get("size_bytes") or 0),
                    }
                    ctx.attachments.append(card)
                    bus.publish("artifact_created", card)
        bus.publish("progress_updated", build_progress_snapshot())

        global_step_idx = 0
        for continuation_idx in range(0, max_continuations + 1):
            if continuation_idx > 0:
                est_before = estimate_messages_tokens(messages, turn_tools)
                messages, _ = await compact_working_loop_messages(
                    messages,
                    ctx_budget,
                    tools=turn_tools,
                    user_id=effective_uid,
                    provider_id=provider_id,
                    transport=transport,
                    force=True,
                )
                cont_summary = _build_step_continuation_summary(
                    steps_log,
                    continuation_idx=continuation_idx,
                    max_continuations=max_continuations,
                )
                messages = _inject_continuation_summary(messages, cont_summary)
                est_after = estimate_messages_tokens(messages, turn_tools)
                logger.info(
                    "Task %s auto-continuing round %d/%d after %d tool steps (context %d -> %d tokens)",
                    task_id,
                    continuation_idx,
                    max_continuations,
                    len(steps_log),
                    est_before,
                    est_after,
                )
                bus.publish(
                    "continuing",
                    {
                        "task_id": task_id,
                        "continuation": continuation_idx,
                        "max_continuations": max_continuations,
                        "steps_completed": len(steps_log),
                        "message": "继续执行中",
                    },
                )

            round_step_idx = 0
            round_step_limit = turn_max_steps
            while round_step_idx < round_step_limit:
                round_step_idx += 1
                global_step_idx += 1
                step_idx = global_step_idx
                # Proactive pre-step context guard: prune old tool outputs / history or compact working state before overflow.
                est_tokens = estimate_messages_tokens(messages, turn_tools)
                if est_tokens > ctx_budget.soft_limit:
                    messages, did_prune = prune_messages_for_budget(
                        messages,
                        ctx_budget,
                        tools=turn_tools,
                        keep_recent_tool_rounds=1,
                    )
                    est_after = estimate_messages_tokens(messages, turn_tools)
                    did_compact = False
                    if est_after > ctx_budget.hard_limit:
                        messages, did_compact = await compact_working_loop_messages(
                            messages,
                            ctx_budget,
                            tools=turn_tools,
                            user_id=effective_uid,
                            provider_id=provider_id,
                            transport=transport,
                        )
                        est_after = estimate_messages_tokens(messages, turn_tools)
                    if did_prune or did_compact:
                        logger.info(
                            "Task %s step %d context compacted: %d -> %d tokens (limit=%d)",
                            task_id,
                            step_idx,
                            est_tokens,
                            est_after,
                            ctx_budget.input_budget,
                        )
                        bus.publish(
                            "context_compacted",
                            {
                                "step": step_idx,
                                "before_tokens": est_tokens,
                                "after_tokens": est_after,
                                "mode": "checkpoint" if did_compact else "prune",
                            },
                        )

                turn_deltas: list[str] = []
                inline_reasoning_parts: list[str] = []
                splitter = ThinkTagSplitter()
                stream_html_state = {"started": False, "start_idx": -1, "last_bytes": -1}

                async def _emit_split_items(items: list[tuple[str, str]]) -> None:
                    for kind, text_piece in items:
                        if not text_piece:
                            continue
                        if kind == "reasoning":
                            inline_reasoning_parts.append(text_piece)
                            bus.publish("reasoning", {"text": text_piece})
                        else:
                            turn_deltas.append(text_piece)
                            bus.publish("delta", {"text": text_piece})
                            if is_ollama_space:
                                joined = "".join(turn_deltas)
                                if not stream_html_state["started"]:
                                    m_open = re.search(r"```(?:html|htm)\s*\n", joined, re.IGNORECASE)
                                    if m_open:
                                        stream_html_state["started"] = True
                                        stream_html_state["start_idx"] = m_open.end()
                                        stream_html_state["last_bytes"] = 0
                                        bus.publish(
                                            "tool_progress",
                                            {"step": step_idx, "tool": "save_space_app", "bytes": 0},
                                        )
                                if stream_html_state["started"]:
                                    body_so_far = joined[stream_html_state["start_idx"] :]
                                    b_len = len(body_so_far.encode("utf-8"))
                                    if b_len - stream_html_state["last_bytes"] >= 512:
                                        stream_html_state["last_bytes"] = b_len
                                        bus.publish(
                                            "tool_progress",
                                            {"step": step_idx, "tool": "save_space_app", "bytes": b_len},
                                        )

                async def _on_delta(chunk: str) -> None:
                    await _emit_split_items(splitter.feed(chunk))

                async def _on_reasoning(chunk: str) -> None:
                    bus.publish("reasoning", {"text": chunk})

                async def _on_tool_progress(tool_name: str, byte_count: int) -> None:
                    bus.publish(
                        "tool_progress",
                        {"step": step_idx, "tool": tool_name, "bytes": byte_count},
                    )

                async def _on_retry(attempt: int, max_attempts: int, delay: float, reason: str) -> None:
                    bus.publish(
                        "retry",
                        {
                            "step": step_idx,
                            "attempt": attempt,
                            "max_attempts": max_attempts,
                            "delay_sec": round(delay, 2),
                            "message": reason,
                        },
                    )

                try:
                    resp = await stream_turn(
                        messages=messages,
                        tools=turn_tools,
                        tier="strong",
                        provider_id=provider_id,
                        on_delta=_on_delta,
                        on_reasoning=_on_reasoning,
                        on_tool_progress=_on_tool_progress,
                        on_retry=_on_retry,
                        tool_steps_delta=1 if step_idx > 1 else 0,
                        transport=transport,
                    )
                except Exception as step_exc:
                    if not is_context_length_error(step_exc):
                        raise
                    # Reactive recovery: aggressively compact messages and retry once instead of aborting.
                    before_tok = estimate_messages_tokens(messages, turn_tools)
                    messages, did_recover = await compact_working_loop_messages(
                        messages,
                        ctx_budget,
                        tools=turn_tools,
                        user_id=effective_uid,
                        provider_id=provider_id,
                        transport=transport,
                        force=True,
                    )
                    if not did_recover:
                        raise
                    after_tok = estimate_messages_tokens(messages, turn_tools)
                    logger.warning(
                        "Task %s step %d hit context limit; emergency compacted %d -> %d tokens and retrying",
                        task_id,
                        step_idx,
                        before_tok,
                        after_tok,
                    )
                    bus.publish(
                        "context_compacted",
                        {
                            "step": step_idx,
                            "before_tokens": before_tok,
                            "after_tokens": after_tok,
                            "mode": "emergency_retry",
                        },
                    )
                    turn_deltas.clear()
                    inline_reasoning_parts.clear()
                    splitter = ThinkTagSplitter()
                    stream_html_state = {"started": False, "start_idx": -1, "last_bytes": -1}
                    resp = await stream_turn(
                        messages=messages,
                        tools=turn_tools,
                        tier="strong",
                        provider_id=provider_id,
                        on_delta=_on_delta,
                        on_reasoning=_on_reasoning,
                        on_tool_progress=_on_tool_progress,
                        on_retry=_on_retry,
                        tool_steps_delta=1 if step_idx > 1 else 0,
                        transport=transport,
                    )
                await _emit_split_items(splitter.flush())

                last_model = resp.model
                last_provider_id = resp.provider_id or last_provider_id
                total_input_tokens += resp.input_tokens
                total_output_tokens += resp.output_tokens

                # Fallback when stream_turn returned content without invoking on_delta (e.g. non-streaming/mocked)
                emitted_via_delta = bool(turn_deltas or inline_reasoning_parts)
                if not emitted_via_delta and resp.content:
                    fb_splitter = ThinkTagSplitter()
                    fb_items = fb_splitter.feed(resp.content) + fb_splitter.flush()
                    fb_text_parts: list[str] = []
                    for kind, piece in fb_items:
                        if not piece:
                            continue
                        if kind == "reasoning":
                            inline_reasoning_parts.append(piece)
                            bus.publish("reasoning", {"text": piece})
                        else:
                            fb_text_parts.append(piece)
                    raw_turn_text = "".join(fb_text_parts)
                else:
                    raw_turn_text = "".join(turn_deltas)

                # Defensive text-encoded tool-call recovery (covers DSML / <tool_call> / fenced JSON)
                clean_content = raw_turn_text
                if turn_tools and raw_turn_text:
                    cleaned_txt, fallback_tcs = extract_text_tool_calls(
                        raw_turn_text,
                        allowed_tool_names=allowed_tool_names,
                        existing_ids={tc.id for tc in resp.tool_calls},
                    )
                    if fallback_tcs:
                        logger.info(
                            "Task %s step %d recovered %d text tool call(s) in agent_runner: %s",
                            task_id,
                            step_idx,
                            len(fallback_tcs),
                            [tc.name for tc in fallback_tcs],
                        )
                        resp.tool_calls = [*resp.tool_calls, *fallback_tcs]
                        clean_content = cleaned_txt
                    elif cleaned_txt != raw_turn_text:
                        clean_content = cleaned_txt
                if clean_content:
                    clean_content = strip_leaked_dsml_markup(clean_content)

                if not emitted_via_delta and clean_content:
                    bus.publish("delta", {"text": clean_content})

                merged_reasoning = (resp.reasoning or "") + "".join(inline_reasoning_parts)

                if clean_content.strip():
                    final_text_parts.append(clean_content)

                if not resp.tool_calls:
                    ended_with_tool_calls = False
                    final_turn_reasoning = merged_reasoning
                    candidate_final = clean_content.strip() or "\n\n".join(
                        p.strip() for p in final_text_parts if p.strip()
                    ).strip()
                    persistence_expected_final = (
                        not lean_ollama_app_mode
                        and not waiting_approval
                        and not sandbox_circuit_broken
                        and _is_persistence_expected_task(
                            user_prompt_text=user_prompt_text,
                            space_id=space_id,
                            attachment_ids=attachment_ids,
                            steps_log=steps_log,
                            resume_context=resume_context,
                        )
                    )
                    gate_reason = ""
                    if persistence_expected_final:
                        is_progress_narrative = _looks_like_incomplete_progress_narrative(candidate_final)
                        if last_persistence_tool_failed:
                            gate_reason = "last_write_failed"
                        elif is_progress_narrative:
                            gate_reason = (
                                "incomplete_narrative_after_write"
                                if has_persistence_tool_success
                                else "no_persistence_narrative"
                            )

                    if gate_reason:
                        reason_retries = completion_gate_reason_counts.get(gate_reason, 0)
                        can_retry_gate = (
                            completion_gate_retries < MAX_COMPLETION_GATE_TOTAL_RETRIES
                            and reason_retries < MAX_COMPLETION_GATE_RETRIES
                        )
                        if can_retry_gate:
                            completion_gate_retries += 1
                            completion_gate_reason_counts[gate_reason] = reason_retries + 1
                            if gate_reason == "last_write_failed":
                                retry_prompt = _build_last_write_failed_retry_prompt(
                                    last_persistence_tool_name,
                                    last_persistence_tool_error,
                                )
                                continuing_msg = f"检测到写入工具 {last_persistence_tool_name} 失败未修复，自动续跑修复"
                            elif gate_reason == "incomplete_narrative_after_write":
                                retry_prompt = _build_incomplete_narrative_after_write_retry_prompt()
                                continuing_msg = "检测到回复仍为进度叙述，自动续跑完成收尾"
                            else:
                                retry_prompt = COMPLETION_GATE_RETRY_PROMPT
                                continuing_msg = "检测到未完成落盘，自动续跑继续执行"

                            assistant_gate_msg: dict[str, Any] = {
                                "role": "assistant",
                                "content": clean_content or "（进度汇报）",
                            }
                            if merged_reasoning:
                                assistant_gate_msg["reasoning_content"] = merged_reasoning
                            messages.append(assistant_gate_msg)
                            messages.append(
                                {
                                    "role": "user",
                                    "content": retry_prompt,
                                }
                            )
                            logger.info(
                                "Task %s completion gate (%s) triggered auto-retry %d/%d (reason %d/%d)",
                                task_id,
                                gate_reason,
                                completion_gate_retries,
                                MAX_COMPLETION_GATE_TOTAL_RETRIES,
                                reason_retries + 1,
                                MAX_COMPLETION_GATE_RETRIES,
                            )
                            bus.publish(
                                "continuing",
                                {
                                    "task_id": task_id,
                                    "reason": "completion_gate",
                                    "gate_reason": gate_reason,
                                    "retry": completion_gate_retries,
                                    "max_retries": MAX_COMPLETION_GATE_TOTAL_RETRIES,
                                    "message": continuing_msg,
                                },
                            )
                            if clean_content.strip():
                                bus.publish("delta", {"text": "\n\n"})
                            if round_step_idx >= round_step_limit:
                                round_step_limit = round_step_idx + min(8, max(2, turn_max_steps))
                            continue

                        completion_gate_failed = True
                        completion_gate_reason = gate_reason
                        if gate_reason == "last_write_failed":
                            err_brief = (last_persistence_tool_error or "执行失败").strip()[:220]
                            completion_gate_error = (
                                f"写入修复未完成：最后一次写入工具 `{last_persistence_tool_name}` 失败（{err_brief}），"
                                "自动续跑后仍未通过成功写入修复"
                            )
                        elif gate_reason == "incomplete_narrative_after_write":
                            completion_gate_error = (
                                "未完成收尾：虽已有部分落盘，但模型在自动续跑后仍以进度叙述收尾，未给出明确完成总结"
                            )
                        else:
                            completion_gate_error = (
                                "未完成落盘：模型在自动续跑后仍仅输出进度叙述，未成功调用任何落盘工具"
                            )
                        logger.warning(
                            "Task %s failed completion gate (%s) after %d total retry(s)",
                            task_id,
                            gate_reason,
                            completion_gate_retries,
                        )
                    break

                ended_with_tool_calls = True
                assistant_turn: dict[str, Any] = {
                    "role": "assistant",
                    "content": clean_content,
                    "tool_calls": [
                        {"id": tc.id, "name": tc.name, "arguments": tc.arguments}
                        for tc in resp.tool_calls
                    ],
                }
                if merged_reasoning:
                    assistant_turn["reasoning_content"] = merged_reasoning
                messages.append(assistant_turn)

                for tc_idx, tc in enumerate(resp.tool_calls):
                    safe_args = scrub_sensitive_data(
                        tc.arguments,
                        mask_keys={"value"} if tc.name == "pc_browser_act" else None,
                    )
                    if tc.name == "run_cloud_sandbox":
                        code_str = str(tc.arguments.get("code") or "")
                        code_hash = _normalize_sandbox_code_hash(code_str)
                        trip_code = ""
                        trip_msg = ""
                        if code_hash and code_hash in executed_sandbox_code_hashes:
                            trip_code = "duplicate_code"
                            trip_msg = (
                                "触发沙箱熔断：检测到同一任务内重复执行完全相同的 Python 代码，已自动停止防止无限循环。"
                                "若需导出大体积结果，请写入 `./out/<文件名>` 自动落盘为云盘文档。"
                            )
                        elif consecutive_sandbox_calls >= SANDBOX_MAX_CONSECUTIVE_CALLS:
                            trip_code = "consecutive_limit"
                            trip_msg = (
                                f"触发沙箱熔断：同一任务内已连续调用云端沙箱超过 {SANDBOX_MAX_CONSECUTIVE_CALLS} 次，"
                                "已自动停止并准备向用户汇报卡点。若因 stdout 截断在分段取回数据，请改用 `./out/<文件名>` 一次性落盘。"
                            )
                        if trip_code:
                            sandbox_circuit_broken = True
                            sandbox_circuit_reason = trip_msg
                            record_tool_call(
                                tool_name=tc.name,
                                success=False,
                                is_missing=False,
                                user_id=effective_uid,
                                error_text=trip_msg,
                                task_id=task_id,
                                space_id=space_id,
                            )
                            cb_step = {
                                "step": len(steps_log) + 1,
                                "tool": tc.name,
                                "args": safe_args,
                                "status": "error",
                                "summary": trip_msg[:140],
                                "ts": config.now_cst_iso(),
                            }
                            steps_log.append(cb_step)
                            bus.publish("tool_start", cb_step)
                            bus.publish("tool_end", cb_step)
                            _update_task_steps(
                                task_id,
                                steps_log,
                                total_input_tokens + total_output_tokens,
                                user_id=effective_uid,
                            )
                            bus.publish("progress_updated", build_progress_snapshot(user_id=effective_uid))
                            cb_payload = {
                                "ok": False,
                                "circuit_breaker_tripped": True,
                                "reason": trip_code,
                                "consecutive_calls": consecutive_sandbox_calls,
                                "max_consecutive_calls": SANDBOX_MAX_CONSECUTIVE_CALLS,
                                "error": trip_msg,
                            }
                            messages.append(
                                {
                                    "role": "tool",
                                    "tool_call_id": tc.id,
                                    "content": json.dumps(cb_payload, ensure_ascii=False),
                                }
                            )
                            # Keep tool_call_id pairing valid for any remaining unexecuted calls in this turn.
                            for rem_tc in resp.tool_calls[tc_idx + 1 :]:
                                messages.append(
                                    {
                                        "role": "tool",
                                        "tool_call_id": rem_tc.id,
                                        "content": json.dumps(
                                            {
                                                "ok": False,
                                                "circuit_breaker_tripped": True,
                                                "error": "已触发沙箱熔断，跳过本轮后续工具调用",
                                            },
                                            ensure_ascii=False,
                                        ),
                                    }
                                )
                            logger.warning(
                                "Task %s sandbox circuit breaker tripped (%s, consecutive=%d)",
                                task_id,
                                trip_code,
                                consecutive_sandbox_calls,
                            )
                            break
                    else:
                        is_readonly_tool = tc.name in READ_ONLY_EXPLORATION_TOOL_NAMES
                        persistence_expected_now = (
                            not lean_ollama_app_mode
                            and _is_persistence_expected_task(
                                user_prompt_text=user_prompt_text,
                                space_id=space_id,
                                attachment_ids=attachment_ids,
                                steps_log=steps_log,
                                resume_context=resume_context,
                            )
                        )
                        if is_readonly_tool and persistence_expected_now:
                            next_readonly = consecutive_readonly_calls + 1
                            if next_readonly >= READ_ONLY_EXPLORATION_HARD_LIMIT:
                                consecutive_readonly_calls = next_readonly
                                hard_msg = _build_exploration_hard_error(tc.name, next_readonly)
                                record_tool_call(
                                    tool_name=tc.name,
                                    success=False,
                                    is_missing=False,
                                    user_id=effective_uid,
                                    error_text=hard_msg,
                                    task_id=task_id,
                                    space_id=space_id,
                                )
                                ro_step = {
                                    "step": len(steps_log) + 1,
                                    "tool": tc.name,
                                    "args": safe_args,
                                    "status": "error",
                                    "summary": hard_msg[:140],
                                    "ts": config.now_cst_iso(),
                                }
                                steps_log.append(ro_step)
                                bus.publish("tool_start", ro_step)
                                bus.publish("tool_end", ro_step)
                                _update_task_steps(
                                    task_id,
                                    steps_log,
                                    total_input_tokens + total_output_tokens,
                                    user_id=effective_uid,
                                )
                                bus.publish("progress_updated", build_progress_snapshot(user_id=effective_uid))
                                messages.append(
                                    {
                                        "role": "tool",
                                        "tool_call_id": tc.id,
                                        "content": json.dumps(
                                            {
                                                "ok": False,
                                                "exploration_budget_exceeded": True,
                                                "tool": tc.name,
                                                "consecutive_readonly_calls": next_readonly,
                                                "soft_limit": READ_ONLY_EXPLORATION_SOFT_LIMIT,
                                                "hard_limit": READ_ONLY_EXPLORATION_HARD_LIMIT,
                                                "error": hard_msg,
                                            },
                                            ensure_ascii=False,
                                        ),
                                    }
                                )
                                logger.warning(
                                    "Task %s blocked read-only tool %s (consecutive=%d/%d)",
                                    task_id,
                                    tc.name,
                                    next_readonly,
                                    READ_ONLY_EXPLORATION_HARD_LIMIT,
                                )
                                continue

                        call_sig = (tc.name, _stable_tool_args_hash(tc.name, tc.arguments))
                        dup_threshold = (
                            POLLING_DUPLICATE_TOOL_CALL_THRESHOLD
                            if tc.name in _POLLING_TOOL_NAMES
                            else DUPLICATE_TOOL_CALL_THRESHOLD
                        )
                        next_repeat = tool_call_sig_counts.get(call_sig, 0) + 1
                        tool_call_sig_counts[call_sig] = next_repeat
                        if next_repeat >= dup_threshold:
                            if is_readonly_tool and persistence_expected_now:
                                consecutive_readonly_calls += 1
                            dup_msg = _build_duplicate_tool_error(tc.name, next_repeat, dup_threshold)
                            if tc.name in PERSISTENCE_TOOL_NAMES:
                                last_persistence_tool_failed = True
                                last_persistence_tool_name = tc.name
                                last_persistence_tool_error = dup_msg[:240]
                            record_tool_call(
                                tool_name=tc.name,
                                success=False,
                                is_missing=False,
                                user_id=effective_uid,
                                error_text=dup_msg,
                                task_id=task_id,
                                space_id=space_id,
                            )
                            dup_step = {
                                "step": len(steps_log) + 1,
                                "tool": tc.name,
                                "args": _compact_json_value_for_stream(safe_args, tool_name=tc.name),
                                "status": "error",
                                "summary": dup_msg[:140],
                                "ts": config.now_cst_iso(),
                            }
                            steps_log.append(dup_step)
                            bus.publish("tool_start", dict(dup_step))
                            bus.publish("tool_end", dict(dup_step))
                            _update_task_steps(
                                task_id,
                                steps_log,
                                total_input_tokens + total_output_tokens,
                                user_id=effective_uid,
                            )
                            bus.publish("progress_updated", build_progress_snapshot(user_id=effective_uid))
                            dup_payload: dict[str, Any] = {
                                "ok": False,
                                "duplicate_call_blocked": True,
                                "tool": tc.name,
                                "repeat_count": next_repeat,
                                "threshold": dup_threshold,
                                "error": dup_msg,
                            }
                            if (
                                is_readonly_tool
                                and persistence_expected_now
                                and consecutive_readonly_calls >= READ_ONLY_EXPLORATION_SOFT_LIMIT
                            ):
                                dup_payload["consecutive_readonly_calls"] = consecutive_readonly_calls
                                dup_payload["exploration_budget_warning"] = _build_exploration_soft_warning(
                                    consecutive_readonly_calls
                                )
                            messages.append(
                                {
                                    "role": "tool",
                                    "tool_call_id": tc.id,
                                    "content": json.dumps(dup_payload, ensure_ascii=False),
                                }
                            )
                            logger.warning(
                                "Task %s blocked duplicate tool call %s (repeat=%d/%d)",
                                task_id,
                                tc.name,
                                next_repeat,
                                dup_threshold,
                            )
                            continue

                    compact_step_args = _compact_json_value_for_stream(safe_args, tool_name=tc.name)
                    step_entry = {
                        "step": len(steps_log) + 1,
                        "tool": tc.name,
                        "args": compact_step_args,
                        "status": "running",
                        "ts": config.now_cst_iso(),
                    }
                    steps_log.append(step_entry)
                    bus.publish("tool_start", dict(step_entry))
                    _update_task_steps(task_id, steps_log, total_input_tokens + total_output_tokens, user_id=effective_uid)
                    bus.publish("progress_updated", build_progress_snapshot(user_id=effective_uid))

                    try:
                        result = await execute_tool(tc.name, tc.arguments, ctx)
                        step_entry["status"] = "waiting_approval" if result.get("intercepted_by_sentinel") else ("done" if result.get("ok", True) else "error")
                        step_entry["summary"] = str(result.get("message") or result.get("title") or result.get("error") or "完成")[:140]
                        tool_succeeded = bool(result.get("ok", True)) and not result.get("intercepted_by_sentinel")
                        if tc.name in {"save_space_app", "patch_space_app", "inject_artifact_into_space_app"} and tool_succeeded:
                            saved_space_app_via_tool = True
                            # Reset read_space_app duplicate/dedup caches after app.html is legitimately edited.
                            for k_sig in [k for k in tool_call_sig_counts if k[0] == "read_space_app"]:
                                tool_call_sig_counts.pop(k_sig, None)
                            for k_hash in [k for k, v in large_result_registry.items() if v.get("tool") == "read_space_app"]:
                                large_result_registry.pop(k_hash, None)
                        if tc.name in PERSISTENCE_TOOL_NAMES:
                            if tool_succeeded:
                                has_persistence_tool_success = True
                                last_persistence_tool_failed = False
                                last_persistence_tool_name = tc.name
                                last_persistence_tool_error = ""
                                consecutive_readonly_calls = 0
                            elif not result.get("intercepted_by_sentinel"):
                                last_persistence_tool_failed = True
                                last_persistence_tool_name = tc.name
                                last_persistence_tool_error = str(
                                    result.get("error") or result.get("message") or "写入失败"
                                ).strip()[:240]
                        elif tc.name in READ_ONLY_EXPLORATION_TOOL_NAMES and not lean_ollama_app_mode:
                            if _is_persistence_expected_task(
                                user_prompt_text=user_prompt_text,
                                space_id=space_id,
                                attachment_ids=attachment_ids,
                                steps_log=steps_log,
                                resume_context=resume_context,
                            ):
                                consecutive_readonly_calls += 1
                                if consecutive_readonly_calls >= READ_ONLY_EXPLORATION_SOFT_LIMIT and isinstance(result, dict):
                                    result = {
                                        **result,
                                        "consecutive_readonly_calls": consecutive_readonly_calls,
                                        "exploration_budget_warning": _build_exploration_soft_warning(
                                            consecutive_readonly_calls
                                        ),
                                    }
                        if result.get("intercepted_by_sentinel") and not result.get("deduplicated"):
                            waiting_approval = True
                        if tc.name == "run_cloud_sandbox":
                            if not result.get("intercepted_by_sentinel"):
                                consecutive_sandbox_calls += 1
                                c_hash = _normalize_sandbox_code_hash(str(tc.arguments.get("code") or ""))
                                if c_hash:
                                    executed_sandbox_code_hashes.add(c_hash)
                        elif tc.name not in _SANDBOX_STREAK_NEUTRAL_TOOLS:
                            consecutive_sandbox_calls = 0
                    except Exception as exc:
                        result = {"ok": False, "error": str(exc)}
                        step_entry["status"] = "error"
                        step_entry["summary"] = str(exc)[:140]
                        if tc.name in PERSISTENCE_TOOL_NAMES:
                            last_persistence_tool_failed = True
                            last_persistence_tool_name = tc.name
                            last_persistence_tool_error = str(exc).strip()[:240]
                        if tc.name == "run_cloud_sandbox":
                            consecutive_sandbox_calls += 1
                        elif tc.name in READ_ONLY_EXPLORATION_TOOL_NAMES and not lean_ollama_app_mode:
                            if _is_persistence_expected_task(
                                user_prompt_text=user_prompt_text,
                                space_id=space_id,
                                attachment_ids=attachment_ids,
                                steps_log=steps_log,
                                resume_context=resume_context,
                            ):
                                consecutive_readonly_calls += 1
                                if consecutive_readonly_calls >= READ_ONLY_EXPLORATION_SOFT_LIMIT:
                                    result["consecutive_readonly_calls"] = consecutive_readonly_calls
                                    result["exploration_budget_warning"] = _build_exploration_soft_warning(
                                        consecutive_readonly_calls
                                    )

                    bus.publish("tool_end", dict(step_entry))
                    while ctx.events:
                        ev_name, ev_payload = ctx.events.pop(0)
                        bus.publish(ev_name, ev_payload)

                    _update_task_steps(task_id, steps_log, total_input_tokens + total_output_tokens, user_id=effective_uid)
                    bus.publish("progress_updated", build_progress_snapshot(user_id=effective_uid))

                    res_hash, raw_res_len = _canonical_large_result_fingerprint(result)
                    prev_large = large_result_registry.get(res_hash) if raw_res_len > LARGE_TOOL_RESULT_DEDUP_CHARS else None
                    if prev_large is not None and _is_tool_message_intact_in_context(
                        messages, str(prev_large.get("tool_call_id") or "")
                    ):
                        tool_msg_content = _build_deduplicated_tool_reference(
                            result,
                            prev=prev_large,
                            orig_chars=raw_res_len,
                            tool_name=tc.name,
                        )
                    else:
                        if raw_res_len > LARGE_TOOL_RESULT_DEDUP_CHARS:
                            large_result_registry[res_hash] = {
                                "step": step_entry["step"],
                                "tool_call_id": tc.id,
                                "tool": tc.name,
                                "orig_chars": raw_res_len,
                            }
                        tool_msg_content = compact_tool_result_payload(
                            result,
                            max_tokens=ctx_budget.tool_result_budget,
                            tool_name=tc.name,
                        )
                    messages.append(
                        {
                            "role": "tool",
                            "tool_call_id": tc.id,
                            "content": tool_msg_content,
                        }
                    )

                if sandbox_circuit_broken:
                    break

                # Separate assistant commentary across multi-tool turns cleanly.
                if round_step_idx < round_step_limit and clean_content.strip():
                    bus.publish("delta", {"text": "\n\n"})

            if not ended_with_tool_calls or waiting_approval or sandbox_circuit_broken:
                break

        # Graceful continuous-output wrap-up when tool steps are exhausted or sandbox circuit breaker tripped.
        if (ended_with_tool_calls or sandbox_circuit_broken) and not lean_ollama_app_mode:
            wrap_messages, _ = prune_messages_for_budget(
                messages,
                ctx_budget,
                tools=None,
                keep_recent_tool_rounds=1,
            )
            wrap_sys_prompt = (
                (
                    f"沙箱熔断保护已触发并自动停止继续执行（原因：{sandbox_circuit_reason}）。\n"
                    "请立即向用户清晰汇报：\n"
                    "1) 当前已完成的工作及已落盘文档（含文档 ID/标题，如有）；\n"
                    "2) 具体卡点是什么（为何连续重试或重复执行同一代码）；\n"
                    "3) 建议的下一步方案（例如改为将大体积结果一次性写入 `./out/<文件名>` 落盘，或需用户补充/确认的信息）。\n"
                    "不要再调用任何工具，也不要输出任何 DSML/工具调用标签。"
                )
                if sandbox_circuit_broken
                else (
                    "本轮连续工具调用已达步数上限。请基于目前已经获得的全部工具结果，"
                    "直接向用户输出清晰、完整的阶段性汇总（包括已完成结果、关键数据/文档ID、尚未完成的步骤以及下一步建议），"
                    "不要再调用工具，也不要输出任何 DSML/工具调用标签。"
                )
            )
            wrap_messages = [
                *wrap_messages,
                {
                    "role": "system",
                    "content": wrap_sys_prompt,
                },
            ]
            wrap_deltas: list[str] = []
            wrap_reasoning_parts: list[str] = []
            wrap_splitter = ThinkTagSplitter()

            async def _emit_wrap(items: list[tuple[str, str]]) -> None:
                for kind, piece in items:
                    if not piece:
                        continue
                    if kind == "reasoning":
                        wrap_reasoning_parts.append(piece)
                        bus.publish("reasoning", {"text": piece})
                    else:
                        wrap_deltas.append(piece)
                        bus.publish("delta", {"text": piece})

            async def _on_wrap_delta(chunk: str) -> None:
                await _emit_wrap(wrap_splitter.feed(chunk))

            async def _on_wrap_reasoning(chunk: str) -> None:
                bus.publish("reasoning", {"text": chunk})

            async def _on_wrap_retry(attempt: int, max_attempts: int, delay: float, reason: str) -> None:
                bus.publish(
                    "retry",
                    {
                        "attempt": attempt,
                        "max_attempts": max_attempts,
                        "delay_sec": round(delay, 2),
                        "message": reason,
                    },
                )

            wrap_produced = False
            try:
                if final_text_parts:
                    bus.publish("delta", {"text": "\n\n"})
                wrap_resp = await stream_turn(
                    messages=wrap_messages,
                    tools=None,
                    tier="strong",
                    provider_id=provider_id,
                    on_delta=_on_wrap_delta,
                    on_reasoning=_on_wrap_reasoning,
                    on_retry=_on_wrap_retry,
                    tool_steps_delta=1,
                    transport=transport,
                )
                await _emit_wrap(wrap_splitter.flush())
                last_model = wrap_resp.model or last_model
                last_provider_id = wrap_resp.provider_id or last_provider_id
                total_input_tokens += wrap_resp.input_tokens
                total_output_tokens += wrap_resp.output_tokens
                wrap_text = strip_leaked_dsml_markup(("".join(wrap_deltas) or wrap_resp.content or "").strip())
                if wrap_text:
                    if not wrap_deltas:
                        bus.publish("delta", {"text": wrap_text})
                    final_text_parts.append(wrap_text)
                    wrap_produced = True
                final_turn_reasoning = (wrap_resp.reasoning or "") + "".join(wrap_reasoning_parts)
            except Exception as wrap_exc:
                logger.warning("Final wrap-up synthesis turn skipped for task %s: %s", task_id, wrap_exc)

            if sandbox_circuit_broken and not wrap_produced:
                fallback_report = (
                    f"⚠️ 已自动停止执行（{sandbox_circuit_reason}）。\n\n"
                    "请查看上方步骤日志确认当前卡点；如需处理大体积数据，建议让脚本直接将结果写入 `./out/<文件名>` 自动保存为空间文档后再继续。"
                )
                bus.publish("delta", {"text": fallback_report})
                final_text_parts.append(fallback_report)

        # Completion gate for step exhaustion: persistence-expected tasks that exhaust steps without
        # any successful persistence tool OR with an unfixed last write error MUST be marked failed.
        steps_exhausted = ended_with_tool_calls and not waiting_approval and not sandbox_circuit_broken
        if (
            steps_exhausted
            and not lean_ollama_app_mode
            and not completion_gate_failed
            and (not has_persistence_tool_success or last_persistence_tool_failed)
            and _is_persistence_expected_task(
                user_prompt_text=user_prompt_text,
                space_id=space_id,
                attachment_ids=attachment_ids,
                steps_log=steps_log,
                resume_context=resume_context,
            )
        ):
            completion_gate_failed = True
            if not has_persistence_tool_success:
                completion_gate_reason = "steps_exhausted"
                completion_gate_error = "未完成落盘：步数耗尽仍未写入"
            else:
                completion_gate_reason = "steps_exhausted_write_failed"
                err_brief = (last_persistence_tool_error or "执行失败").strip()[:220]
                completion_gate_error = (
                    f"未完成修复：步数耗尽时最后一次写入工具 `{last_persistence_tool_name}` 仍处于失败状态（{err_brief}）"
                )
            logger.warning(
                "Task %s failed completion gate due to step exhaustion (%s, steps=%d)",
                task_id,
                completion_gate_reason,
                len(steps_log),
            )

        final_content = strip_leaked_dsml_markup(
            "\n\n".join(p.strip() for p in final_text_parts if p.strip()).strip()
        )
        if is_ollama_space and not saved_space_app_via_tool and space_id and final_content:
            extracted_html = _extract_standalone_html_block(final_content)
            if extracted_html:
                try:
                    save_res = save_space_app(space_id, extracted_html, verify=True)
                    if not save_res.get("ok"):
                        first_errs = list(save_res.get("errors") or [])
                        err_text_block = "\n".join(f"- {e}" for e in first_errs)
                        verify_fail_step = {
                            "step": len(steps_log) + 1,
                            "tool": "verify_space_app",
                            "args": {"space_id": space_id, "errors": first_errs},
                            "status": "error",
                            "ts": config.now_cst_iso(),
                            "summary": f"沙箱试运行未通过（{len(first_errs)} 项），已触发自动修复重试",
                        }
                        steps_log.append(verify_fail_step)
                        bus.publish("tool_end", verify_fail_step)
                        _update_task_steps(task_id, steps_log, total_input_tokens + total_output_tokens, user_id=effective_uid)
                        bus.publish("progress_updated", build_progress_snapshot(user_id=effective_uid))

                        # One bounded automatic self-repair turn feeding exact verifier errors back.
                        repair_note = (
                            f"\n\n> ⚠️ 首次沙箱试运行未通过，正在将报错回传给模型自动修复（共 {len(first_errs)} 项）...\n\n"
                        )
                        bus.publish("delta", {"text": repair_note})
                        repair_messages = [
                            *messages,
                            {"role": "assistant", "content": final_content},
                            {
                                "role": "user",
                                "content": (
                                    "落盘前沙箱试运行检测到以下错误，原文件未保存：\n"
                                    f"{err_text_block}\n\n"
                                    "请逐条修复上述全部错误，重新输出唯一一个完整可运行的 ```html ... ``` 代码块"
                                    "（所有 localStorage 访问必须包裹 try/catch，禁止 alert/confirm/prompt，动态元素用事件委托或在 render() 后绑定，完整闭合 </html>）。"
                                ),
                            },
                        ]
                        repair_parts: list[str] = []
                        repair_splitter = ThinkTagSplitter()

                        async def _emit_repair(items: list[tuple[str, str]]) -> None:
                            for kind, piece in items:
                                if not piece:
                                    continue
                                if kind == "reasoning":
                                    bus.publish("reasoning", {"text": piece})
                                else:
                                    repair_parts.append(piece)
                                    bus.publish("delta", {"text": piece})

                        async def _on_repair_delta(chunk: str) -> None:
                            await _emit_repair(repair_splitter.feed(chunk))

                        async def _on_repair_reasoning(chunk: str) -> None:
                            bus.publish("reasoning", {"text": chunk})

                        async def _on_repair_retry(attempt: int, max_attempts: int, delay: float, reason: str) -> None:
                            bus.publish(
                                "retry",
                                {
                                    "attempt": attempt,
                                    "max_attempts": max_attempts,
                                    "delay_sec": round(delay, 2),
                                    "message": reason,
                                },
                            )

                        repair_resp = await stream_turn(
                            messages=repair_messages,
                            tools=None,
                            tier="strong",
                            provider_id=provider_id,
                            on_delta=_on_repair_delta,
                            on_reasoning=_on_repair_reasoning,
                            on_retry=_on_repair_retry,
                            tool_steps_delta=1,
                            transport=transport,
                        )
                        await _emit_repair(repair_splitter.flush())
                        total_input_tokens += repair_resp.input_tokens
                        total_output_tokens += repair_resp.output_tokens
                        repaired_text = "".join(repair_parts).strip()
                        repaired_html = _extract_standalone_html_block(repaired_text) if repaired_text else None
                        if repaired_html:
                            save_res = save_space_app(space_id, repaired_html, verify=True)
                            extracted_html = repaired_html
                            final_content = f"{final_content}{repair_note}{repaired_text}"
                        else:
                            save_res = {
                                "ok": False,
                                "errors": first_errs + ["自动修复轮次未能输出完整闭合的 </html> 代码块"],
                            }

                    if save_res.get("ok"):
                        size_kb = len(extracted_html.encode("utf-8")) / 1024
                        engine = (save_res.get("verification") or {}).get("engine", "unknown")
                        auto_step = {
                            "step": len(steps_log) + 1,
                            "tool": "save_space_app",
                            "args": {"space_id": space_id, "source": "ollama_stream_fence", "verifier": engine},
                            "status": "done",
                            "ts": config.now_cst_iso(),
                            "summary": f"沙箱试运行通过并自动保存 app.html（{size_kb:.1f} KB）",
                        }
                        steps_log.append(auto_step)
                        bus.publish("tool_end", auto_step)
                        bus.publish("space_app_updated", {"space_id": space_id, "has_app": True})
                        final_content = (
                            f"{final_content}\n\n"
                            f"> ✅ 已通过沙箱试运行校验（`{engine}`）并自动保存至当前空间微应用 `app.html`（{size_kb:.1f} KB），左侧预览已刷新。"
                        )
                    else:
                        rem_errs = list(save_res.get("errors") or [])
                        fail_step = {
                            "step": len(steps_log) + 1,
                            "tool": "save_space_app",
                            "args": {"space_id": space_id, "source": "ollama_stream_fence", "errors": rem_errs},
                            "status": "error",
                            "ts": config.now_cst_iso(),
                            "summary": f"自动修复后仍未通过沙箱校验（{len(rem_errs)} 项），已阻止落盘",
                        }
                        steps_log.append(fail_step)
                        bus.publish("tool_end", fail_step)
                        err_md = "\n".join(f"- {e}" for e in rem_errs)
                        final_content = (
                            f"{final_content}\n\n"
                            f"> ⚠️ 落盘前沙箱试运行未通过（自动修复 1 次后仍存在错误，未覆盖原有 `app.html`）：\n{err_md}"
                        )
                except Exception as save_exc:
                    logger.warning("Auto-save streamed HTML failed for space %s: %s", space_id, save_exc)
            elif (
                re.search(r"```(?:html|htm)\b", final_content, re.IGNORECASE)
                or "<!doctype html" in final_content.lower()
                or "<html" in final_content.lower()
            ):
                trunc_step = {
                    "step": len(steps_log) + 1,
                    "tool": "save_space_app",
                    "args": {"space_id": space_id, "source": "ollama_stream_fence"},
                    "status": "error",
                    "ts": config.now_cst_iso(),
                    "summary": "HTML 输出未闭合（缺少 </html>），已跳过保存",
                }
                steps_log.append(trunc_step)
                bus.publish("tool_end", trunc_step)
                final_content = (
                    f"{final_content}\n\n"
                    "> ⚠️ 检测到 HTML 输出未完整闭合（缺少 `</html>`），可能是模型触及了上下文上限或提前停止。"
                    "已跳过覆盖原文件；可确认 `.env` 中 `OLLAMA_NUM_CTX=16384`、开启 `OLLAMA_KV_CACHE_TYPE=q8_0`，"
                    "或改用 `qwen3.5:4b` / `qwen2.5-coder:7b` 重试。"
                )

        if not final_content:
            final_content = "已处理完成，请查看相关卡片或活动中心。"

        if completion_gate_failed:
            if completion_gate_reason == "steps_exhausted":
                gate_warning = (
                    "\n\n> ⚠️ 未完成落盘：工具步数与自动续跑已耗尽，仍未成功写入目标文档或空间微应用，任务已标记为失败。"
                )
            elif completion_gate_reason in {"last_write_failed", "steps_exhausted_write_failed"}:
                gate_warning = (
                    f"\n\n> ⚠️ 写入修复未完成：{completion_gate_error}，任务已标记为失败。"
                )
            elif completion_gate_reason == "incomplete_narrative_after_write":
                gate_warning = (
                    "\n\n> ⚠️ 未完成收尾：自动续跑后仍仅输出进度叙述而未给出明确完成总结，任务已标记为失败。"
                )
            else:
                gate_warning = (
                    "\n\n> ⚠️ 未完成落盘：已自动续跑一次，但仍仅输出进度叙述、未执行实际落盘操作，任务已标记为失败。"
                )
            bus.publish("delta", {"text": gate_warning})
            final_content = f"{final_content}{gate_warning}"

        now = config.now_cst_iso()
        assistant_msg_id = new_id("msg")

        with get_conn() as conn:
            if completion_gate_failed:
                final_status = "failed"
            elif waiting_approval:
                still_pending = conn.execute(
                    "SELECT COUNT(*) AS c FROM approvals WHERE task_id = ? AND user_id = ? AND status = 'pending'",
                    (task_id, effective_uid),
                ).fetchone()["c"]
                final_status = "waiting_approval" if still_pending > 0 else "succeeded"
            else:
                final_status = "succeeded"
            conn.execute(
                """
                INSERT INTO messages
                (id, user_id, space_id, task_id, role, content, attachments_json, model_used, input_tokens, output_tokens, created_at)
                VALUES (?, ?, ?, ?, 'assistant', ?, ?, ?, ?, ?, ?)
                """,
                (
                    assistant_msg_id,
                    effective_uid,
                    space_id,
                    task_id,
                    final_content,
                    json.dumps(ctx.attachments, ensure_ascii=False),
                    last_model,
                    total_input_tokens,
                    total_output_tokens,
                    now,
                ),
            )
            conn.execute(
                """
                UPDATE tasks
                SET status = ?, steps_json = ?, error_text = ?, token_total = ?, finished_at = ?
                WHERE id = ? AND user_id = ?
                """,
                (
                    final_status,
                    json.dumps(steps_log, ensure_ascii=False),
                    completion_gate_error if completion_gate_failed else None,
                    total_input_tokens + total_output_tokens,
                    now if final_status in {"succeeded", "failed"} else None,
                    task_id,
                    effective_uid,
                ),
            )
            if space_id:
                conn.execute(
                    "UPDATE spaces SET updated_at = ? WHERE id = ? AND user_id = ?",
                    (now, space_id, effective_uid),
                )

        # Best-effort real-time FTS5 memory indexing for user + assistant turn.
        try:
            from app.services.memory_engine import index_message_row

            if not resume_context and user_msg_id and user_prompt_text:
                index_message_row(
                    msg_id=user_msg_id,
                    role="user",
                    content=user_prompt_text,
                    space_id=space_id,
                    created_at=now,
                    user_id=effective_uid,
                )
            index_message_row(
                msg_id=assistant_msg_id,
                role="assistant",
                content=final_content,
                space_id=space_id,
                created_at=now,
                user_id=effective_uid,
            )
        except Exception:
            pass

        done_payload: dict[str, Any] = {
            "task_id": task_id,
            "status": final_status,
            "message": {
                "id": assistant_msg_id,
                "space_id": space_id,
                "task_id": task_id,
                "role": "assistant",
                "content": final_content,
                "attachments": ctx.attachments,
                "model_used": last_model,
                "input_tokens": total_input_tokens,
                "output_tokens": total_output_tokens,
                "created_at": now,
            },
            "steps": steps_log,
        }
        if completion_gate_failed:
            done_payload["error"] = completion_gate_error
            bus.publish(
                "error",
                {
                    "task_id": task_id,
                    "status": "failed",
                    "message": completion_gate_error,
                    "assistant_message": done_payload["message"],
                },
            )
        else:
            bus.publish("done", done_payload)
        bus.publish("progress_updated", build_progress_snapshot(user_id=effective_uid))

        # Best-effort SFT trajectory logging (no-op unless sft_logging_enabled is on).
        trajectory_messages = list(messages)
        if not trajectory_messages or trajectory_messages[-1].get("role") != "assistant":
            final_assistant_msg: dict[str, Any] = {
                "role": "assistant",
                "content": final_content,
            }
            if final_turn_reasoning:
                final_assistant_msg["reasoning_content"] = final_turn_reasoning
            trajectory_messages.append(final_assistant_msg)
        record_sft_trajectory(
            task_id=task_id,
            space_id=space_id,
            provider_id=last_provider_id,
            model=last_model,
            status=final_status,
            messages=trajectory_messages,
            tools=TOOL_SPECS,
            input_tokens=total_input_tokens,
            output_tokens=total_output_tokens,
            error_text=completion_gate_error if completion_gate_failed else None,
            user_id=effective_uid,
        )

        # Best-effort rolling history compression in background.
        if transport is None:
            asyncio.create_task(
                maybe_compress_history(space_id, user_id=effective_uid, provider=active_prov)
            )

        return done_payload

    except Exception as exc:
        logger.exception("Agent task %s failed: %s", task_id, exc)
        now = config.now_cst_iso()
        err_text = format_friendly_llm_error(exc)[:600]
        if messages:
            record_sft_trajectory(
                task_id=task_id,
                space_id=space_id,
                provider_id=last_provider_id,
                model=last_model,
                status="failed",
                messages=messages,
                tools=TOOL_SPECS,
                input_tokens=total_input_tokens,
                output_tokens=total_output_tokens,
                error_text=err_text,
                user_id=effective_uid,
            )
        approval_cards = [
            att
            for att in ctx.attachments
            if isinstance(att, dict) and att.get("card_type") == "approval_created" and att.get("approval_id")
        ]
        with get_conn() as conn:
            if approval_cards:
                conn.execute(
                    """
                    INSERT INTO messages
                    (id, user_id, space_id, task_id, role, content, attachments_json, created_at)
                    VALUES (?, ?, ?, ?, 'system_card', ?, ?, ?)
                    """,
                    (
                        new_id("msg"),
                        effective_uid,
                        space_id,
                        task_id,
                        "已提交待审批操作，请直接点击下方卡片处理。",
                        json.dumps(approval_cards, ensure_ascii=False),
                        now,
                    ),
                )
            conn.execute(
                """
                UPDATE tasks
                SET status = 'failed', steps_json = ?, error_text = ?, token_total = ?, finished_at = ?
                WHERE id = ? AND user_id = ?
                """,
                (
                    json.dumps(steps_log, ensure_ascii=False),
                    err_text,
                    total_input_tokens + total_output_tokens,
                    now,
                    task_id,
                    effective_uid,
                ),
            )
        bus.publish("error", {"task_id": task_id, "message": err_text})
        bus.publish("progress_updated", build_progress_snapshot(user_id=effective_uid))
        return {"task_id": task_id, "status": "failed", "error": err_text}


def spawn_agent_task(*, user_id: str | None = None, **kwargs) -> asyncio.Task:
    effective_uid = _resolve_uid(user_id)
    if "task_id" in kwargs and kwargs["task_id"]:
        get_or_create_bus(str(kwargs["task_id"]), user_id=effective_uid)
    task = asyncio.create_task(run_agent_task(user_id=effective_uid, **kwargs))
    _BG_TASKS.add(task)
    task.add_done_callback(_BG_TASKS.discard)
    return task


def spawn_approval_resume_task(
    *,
    task_id: str,
    space_id: str | None,
    user_msg_id: str,
    provider_id: str | None = None,
    user_id: str | None = None,
    resume_context: dict[str, Any],
    transport: httpx.AsyncBaseTransport | None = None,
) -> asyncio.Task:
    eff_transport = transport if transport is not None else _RESUME_TRANSPORT_OVERRIDE
    return spawn_agent_task(
        task_id=task_id,
        space_id=space_id,
        user_msg_id=user_msg_id,
        provider_id=provider_id,
        user_id=user_id,
        resume_context=resume_context,
        transport=eff_transport,
    )


async def cancel_background_tasks() -> None:
    pending = [t for t in list(_BG_TASKS) if not t.done()]
    for t in pending:
        t.cancel()
    if pending:
        await asyncio.gather(*pending, return_exceptions=True)
