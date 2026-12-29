from __future__ import annotations

import asyncio
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
import json
import logging
import re
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Awaitable, Callable, Mapping
from urllib.parse import urlparse

import httpx

from app import config
from app.db.database import get_conn, get_setting, new_id
from app.services import pc_bridge
from app.services.quota_pricing import (
    CostBreakdown,
    DEFAULT_USER_QUOTA_CNY,
    SHARED_WEB_SEARCH_COST_CNY,
    calculate_cost,
    calculate_web_search_cost,
)
from app.services.security import decrypt_secret

logger = logging.getLogger("mini-muse.llm")


class BudgetExceededError(RuntimeError):
    """Raised when daily token consumption hits configured cap."""


class QuotaExceededError(BudgetExceededError):
    """Raised when a user's CNY quota for shared API access is exhausted."""


class AccountExpiredError(QuotaExceededError):
    """Raised when a user's access expiration date has passed on shared quota paths."""


class ProviderNotConfiguredError(RuntimeError):
    """Raised when no usable LLM provider/API key is configured."""


class LLMUpstreamError(RuntimeError):
    """Structured upstream LLM error with friendly Chinese message and retry metadata."""

    def __init__(
        self,
        message: str,
        *,
        status_code: int | None = None,
        retryable: bool = False,
        retry_after: float | None = None,
        provider_name: str = "",
        protocol: str = "",
        error_code: str = "",
        raw_body: str = "",
        retries_performed: int = 0,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.retryable = retryable
        self.retry_after = retry_after
        self.provider_name = provider_name
        self.protocol = protocol
        self.error_code = error_code
        self.raw_body = raw_body
        self.retries_performed = retries_performed


@dataclass
class ToolSpec:
    name: str
    description: str
    parameters: dict[str, Any]
    category: str = ""
    permission_level: str = ""
    permission_note: str = ""


@dataclass
class ToolCallItem:
    id: str
    name: str
    arguments: dict[str, Any]


@dataclass
class LLMResponse:
    content: str = ""
    reasoning: str = ""
    tool_calls: list[ToolCallItem] = field(default_factory=list)
    input_tokens: int = 0
    output_tokens: int = 0
    cached_input_tokens: int = 0
    model: str = ""
    provider_id: str = ""


# ---------------------------------------------------------------------------
# Text-encoded tool-call fallback parser & real-time stream suppressor
# Handles DeepSeek DSML (<｜DSML｜...>, <|DSML|...>), <tool_call>, and fenced JSON
# ---------------------------------------------------------------------------

_THINK_BLOCK_RE = re.compile(r"<think>[\s\S]*?</think>", re.IGNORECASE)
_DSML_BAR = r"[｜|丨│┃¦]"
_DSML_START_RE = re.compile(rf"</?{_DSML_BAR}\s*DSML\s*{_DSML_BAR}", re.IGNORECASE)
_DSML_WRAPPER_OPEN_RE = re.compile(
    rf"<{_DSML_BAR}\s*DSML\s*{_DSML_BAR}\s*(?:function_calls?|tool_calls?|calls?)\b[^>]*>",
    re.IGNORECASE,
)
_DSML_WRAPPER_CLOSE_RE = re.compile(
    rf"</{_DSML_BAR}\s*DSML\s*{_DSML_BAR}\s*(?:function_calls?|tool_calls?|calls?)\s*>",
    re.IGNORECASE,
)
_DSML_WRAPPER_BLOCK_RE = re.compile(
    rf"<{_DSML_BAR}\s*DSML\s*{_DSML_BAR}\s*(?:function_calls?|tool_calls?|calls?)\b[^>]*>([\s\S]*?)"
    rf"(?:</{_DSML_BAR}\s*DSML\s*{_DSML_BAR}\s*(?:function_calls?|tool_calls?|calls?)\s*>|$)",
    re.IGNORECASE,
)
_DSML_INVOKE_RE = re.compile(
    rf"<{_DSML_BAR}\s*DSML\s*{_DSML_BAR}\s*invoke\b([^>]*?)(?:/>|>([\s\S]*?)"
    rf"(?:</{_DSML_BAR}\s*DSML\s*{_DSML_BAR}\s*invoke\s*>|</invoke\s*>|"
    rf"(?=<{_DSML_BAR}\s*DSML\s*{_DSML_BAR}\s*invoke\b)|"
    rf"(?=</{_DSML_BAR}\s*DSML\s*{_DSML_BAR}\s*(?:function_calls?|tool_calls?|calls?)\s*>)|$))",
    re.IGNORECASE,
)
_DSML_INVOKE_SELF_CLOSE_RE = re.compile(
    rf"<{_DSML_BAR}\s*DSML\s*{_DSML_BAR}\s*invoke\b[^>]*/>",
    re.IGNORECASE,
)
_DSML_INVOKE_CLOSE_RE = re.compile(
    rf"</{_DSML_BAR}\s*DSML\s*{_DSML_BAR}\s*invoke\s*>|</invoke\s*>",
    re.IGNORECASE,
)
_DSML_PARAM_OPEN_RE = re.compile(
    rf"<{_DSML_BAR}\s*DSML\s*{_DSML_BAR}\s*parameter\b",
    re.IGNORECASE,
)
_DSML_PARAM_RE = re.compile(
    rf"<{_DSML_BAR}\s*DSML\s*{_DSML_BAR}\s*parameter\b([^>]*)>([\s\S]*?)</{_DSML_BAR}\s*DSML\s*{_DSML_BAR}\s*parameter\s*>",
    re.IGNORECASE,
)
_DSML_DANGLING_TAG_RE = re.compile(
    rf"</?{_DSML_BAR}\s*DSML\s*{_DSML_BAR}\s*[^>\n]*>",
    re.IGNORECASE,
)
_DSML_TRUNCATED_TAIL_RE = re.compile(
    rf"</?{_DSML_BAR}\s*DSML\s*{_DSML_BAR}[\s\S]*$",
    re.IGNORECASE,
)
_DS_NATIVE_TC_START_RE = re.compile(
    rf"<{_DSML_BAR}\s*tool[▁_\s]+calls?[▁_\s]+begin\s*{_DSML_BAR}>",
    re.IGNORECASE,
)
_DS_NATIVE_TC_END_RE = re.compile(
    rf"<{_DSML_BAR}\s*tool[▁_\s]+calls?[▁_\s]+end\s*{_DSML_BAR}>",
    re.IGNORECASE,
)
_DS_NATIVE_TC_BLOCK_RE = re.compile(
    rf"<{_DSML_BAR}\s*tool[▁_\s]+calls?[▁_\s]+begin\s*{_DSML_BAR}>[\s\S]*?"
    rf"(?:<{_DSML_BAR}\s*tool[▁_\s]+calls?[▁_\s]+end\s*{_DSML_BAR}>|$)",
    re.IGNORECASE,
)
_ATTR_NAME_RE = re.compile(
    r"""\bname\s*=\s*(?:"([^"]+)"|'([^']+)'|([^\s"'/>]+))""",
    re.IGNORECASE,
)
_ATTR_STRING_RE = re.compile(
    r"""\bstring\s*=\s*(?:"(true|false)"|'(true|false)'|(true|false))""",
    re.IGNORECASE,
)
_XML_TOOL_CALL_RE = re.compile(
    r"<(tool_call|function_call)\b[^>]*>([\s\S]*?)</\1\s*>",
    re.IGNORECASE,
)
_XML_TOOL_CALL_OPEN_RE = re.compile(r"<(?:tool_call|function_call)\b[^>]*>", re.IGNORECASE)
_XML_TOOL_CALL_CLOSE_RE = re.compile(r"</(?:tool_call|function_call)\s*>", re.IGNORECASE)
_QWEN_XML_FN_RE = re.compile(
    r"<function\s*=\s*([^\s>\"']+)\s*>([\s\S]*?)</function\s*>",
    re.IGNORECASE,
)
_QWEN_XML_PARAM_RE = re.compile(
    r"<parameter\s*=\s*([^\s>\"']+)\s*>([\s\S]*?)</parameter\s*>",
    re.IGNORECASE,
)
_FENCED_TOOL_JSON_OPEN_RE = re.compile(r"```(?:json|tool_call)\b[^\n]*\n", re.IGNORECASE)
_FENCED_TOOL_JSON_RE = re.compile(r"```(?:json|tool_call)\b[^\n]*\n([\s\S]*?)```", re.IGNORECASE)
_FENCED_ANY_STRIP_RE = re.compile(r"^```(?:json|tool_call)?\b[^\n]*\n([\s\S]*?)```$", re.IGNORECASE)
_NUMBER_RE = re.compile(r"^-?\d+(?:\.\d+)?$")
_DSML_PARTIAL_PREFIX_RE = re.compile(
    rf"^</?(?:{_DSML_BAR}(?:\s*(?:d(?:s(?:m(?:l(?:\s*{_DSML_BAR}?)?)?)?)?)?)?)?$",
    re.IGNORECASE,
)
_DS_NATIVE_TC_PARTIAL_RE = re.compile(
    rf"^<{_DSML_BAR}\s*t[a-z▁_\s]*$",
    re.IGNORECASE,
)
_ALLOWED_TOOL_JSON_KEYS = frozenset({"id", "type", "name", "tool", "arguments", "parameters", "input", "function"})


def _extract_attr(pattern: re.Pattern[str], attrs: str) -> str | None:
    m = pattern.search(attrs or "")
    if not m:
        return None
    for grp in m.groups():
        if grp is not None:
            return grp.strip()
    return None


def _coerce_text_param_value(raw_val: str, string_flag: str | None) -> Any:
    if string_flag is not None:
        flag = string_flag.lower()
        if flag == "true":
            return raw_val
        if flag == "false":
            stripped = raw_val.strip()
            if not stripped:
                return ""
            try:
                return json.loads(stripped)
            except json.JSONDecodeError:
                low = stripped.lower()
                if low == "true":
                    return True
                if low == "false":
                    return False
                if low == "null":
                    return None
                return stripped

    stripped = raw_val.strip()
    if stripped in {"true", "false", "null"} or _NUMBER_RE.match(stripped) or (
        (stripped.startswith("{") and stripped.endswith("}"))
        or (stripped.startswith("[") and stripped.endswith("]"))
    ):
        try:
            return json.loads(stripped)
        except json.JSONDecodeError:
            pass
    return raw_val


def _parse_dsml_invokes(body: str) -> list[tuple[str, dict[str, Any]]]:
    parsed: list[tuple[str, dict[str, Any]]] = []
    for inv in _DSML_INVOKE_RE.finditer(body):
        attrs = inv.group(1) or ""
        inv_body = inv.group(2)
        name = _extract_attr(_ATTR_NAME_RE, attrs)
        if not name:
            continue
        # Self-closing <｜DSML｜invoke name="foo" />
        if inv_body is None:
            parsed.append((name, {}))
            continue
        args: dict[str, Any] = {}
        param_matches = list(_DSML_PARAM_RE.finditer(inv_body))
        param_open_count = len(_DSML_PARAM_OPEN_RE.findall(inv_body))
        # If a parameter tag was opened but truncated before closing (e.g. hit max_tokens),
        # do NOT execute a half-corrupted tool call; the leaked DSML will still be stripped from prose.
        if param_open_count > len(param_matches):
            continue
        for pm in param_matches:
            p_attrs = pm.group(1) or ""
            p_val = pm.group(2) or ""
            p_name = _extract_attr(_ATTR_NAME_RE, p_attrs)
            if not p_name:
                continue
            s_flag = _extract_attr(_ATTR_STRING_RE, p_attrs)
            args[p_name] = _coerce_text_param_value(p_val, s_flag)
        if not param_matches:
            trimmed = inv_body.strip()
            if trimmed.startswith("{") and trimmed.endswith("}"):
                args = _safe_parse_json(trimmed)
            elif _DSML_START_RE.search(inv_body):
                # Truncated malformed DSML body inside invoke
                continue
        parsed.append((name, args))
    return parsed


def _parse_tool_call_json_payload(
    raw_text: str,
    *,
    allowed_tool_names: set[str] | None,
    strict_fenced: bool,
) -> list[tuple[str, dict[str, Any]]]:
    cleaned = (raw_text or "").strip()
    if not cleaned:
        return []
    m_fence = _FENCED_ANY_STRIP_RE.match(cleaned)
    if m_fence:
        cleaned = m_fence.group(1).strip()
    try:
        data = json.loads(cleaned)
    except json.JSONDecodeError:
        return []

    items = data if isinstance(data, list) else ([data] if isinstance(data, dict) else [])
    if not items:
        return []

    results: list[tuple[str, dict[str, Any]]] = []
    for obj in items:
        if not isinstance(obj, dict):
            if strict_fenced:
                return []
            continue
        if strict_fenced and not set(obj.keys()).issubset(_ALLOWED_TOOL_JSON_KEYS):
            return []

        fn = obj.get("function") if isinstance(obj.get("function"), dict) else None
        raw_name = obj.get("name") or obj.get("tool") or (fn.get("name") if fn is not None else None)
        name = str(raw_name).strip() if isinstance(raw_name, str) else ""
        if not name:
            if strict_fenced:
                return []
            continue

        has_arg_key = any(k in obj for k in ("arguments", "parameters", "input")) or (
            fn is not None and any(k in fn for k in ("arguments", "parameters", "input"))
        )
        if strict_fenced:
            if allowed_tool_names is not None and name not in allowed_tool_names:
                return []
            if not has_arg_key and allowed_tool_names is None:
                return []
        elif not has_arg_key and allowed_tool_names is not None and name not in allowed_tool_names:
            continue

        raw_args: Any = {}
        if "arguments" in obj and obj["arguments"] is not None:
            raw_args = obj["arguments"]
        elif "parameters" in obj and obj["parameters"] is not None:
            raw_args = obj["parameters"]
        elif "input" in obj and obj["input"] is not None:
            raw_args = obj["input"]
        elif fn is not None:
            for k in ("arguments", "parameters", "input"):
                if k in fn and fn[k] is not None:
                    raw_args = fn[k]
                    break

        results.append((name, _safe_parse_json(raw_args)))
    return results


def _parse_qwen_xml_tool_calls(raw_text: str) -> list[tuple[str, dict[str, Any]]]:
    parsed: list[tuple[str, dict[str, Any]]] = []
    for fm in _QWEN_XML_FN_RE.finditer(raw_text or ""):
        name = fm.group(1).strip()
        body = fm.group(2) or ""
        if not name:
            continue
        args: dict[str, Any] = {}
        for pm in _QWEN_XML_PARAM_RE.finditer(body):
            k = pm.group(1).strip()
            v = pm.group(2) or ""
            if k:
                args[k] = _coerce_text_param_value(v, None)
        parsed.append((name, args))
    return parsed


def _strip_dsml_segment(segment: str) -> str:
    """Strip any leaked DSML or DeepSeek native tool-call blocks/tags (closed or truncated) from prose."""
    if not segment:
        return segment
    working = segment
    if _DSML_START_RE.search(working):
        working = _DSML_WRAPPER_BLOCK_RE.sub("", working)
        working = _DSML_INVOKE_RE.sub("", working)
        working = _DSML_DANGLING_TAG_RE.sub("", working)
        working = _DSML_TRUNCATED_TAIL_RE.sub("", working)
    if _DS_NATIVE_TC_START_RE.search(working):
        working = _DS_NATIVE_TC_BLOCK_RE.sub("", working)
    return working


def strip_leaked_dsml_markup(text: str) -> str:
    """Remove any residual DSML / DeepSeek native tool-call markup outside <think>...</think> blocks."""
    if not text:
        return text
    if not _DSML_START_RE.search(text) and not _DS_NATIVE_TC_START_RE.search(text):
        return text
    out_parts: list[str] = []
    pos = 0
    for m in _THINK_BLOCK_RE.finditer(text):
        out_parts.append(_strip_dsml_segment(text[pos : m.start()]))
        out_parts.append(m.group(0))
        pos = m.end()
    out_parts.append(_strip_dsml_segment(text[pos:]))
    cleaned = "".join(out_parts)
    if cleaned == text:
        return text
    return re.sub(r"\n{3,}", "\n\n", cleaned).strip()


def _extract_text_tool_calls_segment(
    segment: str,
    *,
    allowed_tool_names: set[str] | None,
) -> tuple[str, list[tuple[str, dict[str, Any]]]]:
    if not segment:
        return segment, []

    working = segment
    extracted: list[tuple[str, dict[str, Any]]] = []
    modified = False

    # 1a. DSML wrapped blocks (<｜DSML｜ calls> / <｜DSML｜function_calls> / <|DSML|...>)
    if _DSML_START_RE.search(working):
        def _replace_dsml_wrapper(match: re.Match[str]) -> str:
            nonlocal modified
            invokes = _parse_dsml_invokes(match.group(1) or "")
            if invokes:
                extracted.extend(invokes)
            modified = True
            return ""

        working = _DSML_WRAPPER_BLOCK_RE.sub(_replace_dsml_wrapper, working)

        # 1b. Bare DSML invokes without outer wrapper
        def _replace_dsml_invoke(match: re.Match[str]) -> str:
            nonlocal modified
            invokes = _parse_dsml_invokes(match.group(0))
            if invokes:
                extracted.extend(invokes)
            modified = True
            return ""

        working = _DSML_INVOKE_RE.sub(_replace_dsml_invoke, working)
        # 1c. Strip any remaining dangling or truncated DSML tags so raw markup never leaks into prose
        stripped = _DSML_DANGLING_TAG_RE.sub("", working)
        stripped = _DSML_TRUNCATED_TAIL_RE.sub("", stripped)
        if stripped != working:
            working = stripped
            modified = True

    # 1d. DeepSeek native <｜tool▁calls▁begin｜>...<｜tool▁calls▁end｜> blocks
    if _DS_NATIVE_TC_START_RE.search(working):
        working = _DS_NATIVE_TC_BLOCK_RE.sub("", working)
        modified = True

    # 2. <tool_call>...</tool_call> and <function_call>...</function_call>
    if "<tool_call" in working.lower() or "<function_call" in working.lower():
        def _replace_xml_tc(match: re.Match[str]) -> str:
            nonlocal modified
            body = match.group(2) or ""
            found = _parse_tool_call_json_payload(
                body,
                allowed_tool_names=allowed_tool_names,
                strict_fenced=False,
            )
            if not found:
                found = _parse_qwen_xml_tool_calls(body)
            if found:
                extracted.extend(found)
                modified = True
                return ""
            return match.group(0)

        working = _XML_TOOL_CALL_RE.sub(_replace_xml_tc, working)

    # 3. Fenced ```json {"name": ...}``` or ```tool_call ...``` blocks
    if "```" in working:
        def _replace_fenced_json(match: re.Match[str]) -> str:
            nonlocal modified
            body = match.group(1) or ""
            found = _parse_tool_call_json_payload(
                body,
                allowed_tool_names=allowed_tool_names,
                strict_fenced=True,
            )
            if found:
                extracted.extend(found)
                modified = True
                return ""
            return match.group(0)

        working = _FENCED_TOOL_JSON_RE.sub(_replace_fenced_json, working)

    if not modified:
        return segment, []
    return working, extracted


def extract_text_tool_calls(
    text: str,
    *,
    allowed_tool_names: set[str] | None = None,
    id_prefix: str = "txt_call",
    existing_ids: set[str] | None = None,
) -> tuple[str, list[ToolCallItem]]:
    """Extract leaked text-encoded tool calls (DSML, <tool_call>, fenced JSON) and strip them from prose.

    Preserves <think>...</think> blocks untouched so internal reasoning never triggers tool calls.
    Also strips dangling or truncated DSML markup even when no complete tool call could be parsed.
    """
    if not text:
        return text, []

    raw_calls: list[tuple[str, dict[str, Any]]] = []
    out_parts: list[str] = []
    pos = 0
    for m in _THINK_BLOCK_RE.finditer(text):
        before = text[pos : m.start()]
        cleaned_before, calls_before = _extract_text_tool_calls_segment(
            before,
            allowed_tool_names=allowed_tool_names,
        )
        out_parts.append(cleaned_before)
        raw_calls.extend(calls_before)
        out_parts.append(m.group(0))
        pos = m.end()

    tail = text[pos:]
    cleaned_tail, calls_tail = _extract_text_tool_calls_segment(
        tail,
        allowed_tool_names=allowed_tool_names,
    )
    out_parts.append(cleaned_tail)
    raw_calls.extend(calls_tail)

    merged = "".join(out_parts)
    if not raw_calls:
        if merged == text:
            return text, []
        return re.sub(r"\n{3,}", "\n\n", merged).strip(), []

    used = set(existing_ids or ())
    tool_calls: list[ToolCallItem] = []
    next_idx = 0
    for name, args in raw_calls:
        while f"{id_prefix}_{next_idx}" in used:
            next_idx += 1
        tc_id = f"{id_prefix}_{next_idx}"
        used.add(tc_id)
        next_idx += 1
        tool_calls.append(ToolCallItem(id=tc_id, name=name, arguments=args))

    cleaned = re.sub(r"\n{3,}", "\n\n", merged).strip()
    return cleaned, tool_calls


class TextToolCallStreamFilter:
    """Incrementally suppress leaked DSML / <tool_call> / tool-call fenced JSON during delta streaming."""

    def __init__(
        self,
        allowed_tool_names: set[str] | None = None,
        *,
        strip_only: bool = False,
    ) -> None:
        self._allowed = allowed_tool_names
        self._strip_only = strip_only
        self._mode: str = "normal"  # normal | suppress_dsml | suppress_native_tc | suppress_tool_call | buffer_fence
        self._dsml_wrapper: bool = False
        self._in_think: bool = False
        self._pending: str = ""
        self._buf: str = ""
        self._reported_tool: str = ""
        self._last_reported_bytes: int = -1

    def _find_partial_marker_hold_pos(self, text: str) -> int | None:
        """Return start index of a trailing substring that could begin a tool-call or <think> marker."""
        n = len(text)
        if n == 0:
            return None
        window_start = max(0, n - 32)
        hold_pos: int | None = None

        lt = text.rfind("<", window_start)
        if lt >= 0:
            tail = text[lt:]
            low = tail.lower()
            is_partial = (
                bool(_DSML_PARTIAL_PREFIX_RE.match(low))
                or (bool(_DS_NATIVE_TC_PARTIAL_RE.match(low)) and len(low) <= 24)
                or "<tool_call".startswith(low)
                or "<function_call".startswith(low)
                or "<think>".startswith(low)
                or (low.startswith(("<tool_call", "<function_call")) and ">" not in low)
            )
            if is_partial:
                hold_pos = lt

        if not self._strip_only:
            bt = text.rfind("`", window_start)
            if bt >= 0:
                # Walk back to start of contiguous backticks
                start_bt = bt
                while start_bt > 0 and text[start_bt - 1] == "`":
                    start_bt -= 1
                tail = text[start_bt:]
                low = tail.lower()
                is_fence_partial = (
                    low in {"`", "``", "```"}
                    or "```json".startswith(low)
                    or "```tool_call".startswith(low)
                    or (low.startswith(("```json", "```tool_call")) and "\n" not in low)
                )
                if is_fence_partial:
                    hold_pos = start_bt if hold_pos is None else min(hold_pos, start_bt)

        return hold_pos

    def _check_dsml_progress(self, progress_out: list[tuple[str, int]]) -> None:
        if self._strip_only:
            return
        last_match: re.Match[str] | None = None
        for m in re.finditer(rf"<{_DSML_BAR}\s*DSML\s*{_DSML_BAR}\s*invoke\b([^>]*)", self._buf, re.IGNORECASE):
            last_match = m
        if not last_match:
            return
        name = _extract_attr(_ATTR_NAME_RE, last_match.group(1) or "")
        if not name:
            return
        b_len = len(self._buf.encode("utf-8"))
        if name != self._reported_tool or self._last_reported_bytes < 0 or (b_len - self._last_reported_bytes >= 512):
            self._reported_tool = name
            self._last_reported_bytes = b_len
            progress_out.append((name, b_len))

    def _drain_pending(self, text_out: list[str], progress_out: list[tuple[str, int]]) -> None:
        while self._pending:
            if self._in_think:
                low = self._pending.lower()
                close_idx = low.find("</think>")
                if close_idx >= 0:
                    end_pos = close_idx + len("</think>")
                    text_out.append(self._pending[:end_pos])
                    self._pending = self._pending[end_pos:]
                    self._in_think = False
                    continue
                # Hold back possible partial </think> at tail
                keep = 0
                for k in range(min(len(low), len("</think>") - 1), 0, -1):
                    if "</think>".startswith(low[-k:]):
                        keep = k
                        break
                emit_len = len(self._pending) - keep
                if emit_len > 0:
                    text_out.append(self._pending[:emit_len])
                    self._pending = self._pending[emit_len:]
                return

            candidates: list[tuple[int, str, re.Match[str] | None]] = []
            m_think = re.search(r"<think>", self._pending, re.IGNORECASE)
            if m_think:
                candidates.append((m_think.start(), "think", m_think))
            m_dsml = _DSML_START_RE.search(self._pending)
            if m_dsml:
                candidates.append((m_dsml.start(), "suppress_dsml", m_dsml))
            m_native = _DS_NATIVE_TC_START_RE.search(self._pending)
            if m_native:
                candidates.append((m_native.start(), "suppress_native_tc", m_native))
            m_xml = _XML_TOOL_CALL_OPEN_RE.search(self._pending)
            if m_xml:
                candidates.append((m_xml.start(), "suppress_tool_call", m_xml))
            if not self._strip_only:
                m_fence = _FENCED_TOOL_JSON_OPEN_RE.search(self._pending)
                if m_fence:
                    candidates.append((m_fence.start(), "buffer_fence", m_fence))

            if candidates:
                candidates.sort(key=lambda item: item[0])
                pos, kind, match_obj = candidates[0]
                if kind == "think":
                    assert match_obj is not None
                    text_out.append(self._pending[: match_obj.end()])
                    self._pending = self._pending[match_obj.end() :]
                    self._in_think = True
                    continue

                if pos > 0:
                    text_out.append(self._pending[:pos])
                self._buf = self._pending[pos:]
                self._pending = ""
                self._mode = kind
                self._dsml_wrapper = bool(kind == "suppress_dsml" and _DSML_WRAPPER_OPEN_RE.match(self._buf))
                self._reported_tool = ""
                self._last_reported_bytes = -1
                self._process_buf(text_out, progress_out)
                continue

            hold_pos = self._find_partial_marker_hold_pos(self._pending)
            if hold_pos is not None:
                if hold_pos > 0:
                    text_out.append(self._pending[:hold_pos])
                    self._pending = self._pending[hold_pos:]
                return
            text_out.append(self._pending)
            self._pending = ""
            return

    def _process_buf(self, text_out: list[str], progress_out: list[tuple[str, int]]) -> None:
        if self._mode == "suppress_dsml":
            # Dangling closing tag like </｜DSML｜function_calls>: drop just the tag and resume streaming prose.
            if self._buf.startswith("</"):
                gt_idx = self._buf.find(">")
                if gt_idx >= 0:
                    trailing = self._buf[gt_idx + 1 :]
                    self._buf = ""
                    self._mode = "normal"
                    self._dsml_wrapper = False
                    self._reported_tool = ""
                    self._last_reported_bytes = -1
                    if trailing:
                        self._pending = trailing + self._pending
                return

            if not self._dsml_wrapper and _DSML_WRAPPER_OPEN_RE.match(self._buf):
                self._dsml_wrapper = True
            self._check_dsml_progress(progress_out)

            if not self._dsml_wrapper:
                m_self = _DSML_INVOKE_SELF_CLOSE_RE.match(self._buf)
                if m_self:
                    trailing = self._buf[m_self.end() :]
                    self._buf = ""
                    self._mode = "normal"
                    self._dsml_wrapper = False
                    self._reported_tool = ""
                    self._last_reported_bytes = -1
                    if trailing:
                        self._pending = trailing + self._pending
                    return

            close_re = _DSML_WRAPPER_CLOSE_RE if self._dsml_wrapper else _DSML_INVOKE_CLOSE_RE
            m_close = close_re.search(self._buf)
            if m_close:
                trailing = self._buf[m_close.end() :]
                self._buf = ""
                self._mode = "normal"
                self._dsml_wrapper = False
                self._reported_tool = ""
                self._last_reported_bytes = -1
                if trailing:
                    self._pending = trailing + self._pending
            return

        if self._mode == "suppress_native_tc":
            m_close = _DS_NATIVE_TC_END_RE.search(self._buf)
            if m_close:
                trailing = self._buf[m_close.end() :]
                self._buf = ""
                self._mode = "normal"
                if trailing:
                    self._pending = trailing + self._pending
            return

        if self._mode == "suppress_tool_call":
            m_close = _XML_TOOL_CALL_CLOSE_RE.search(self._buf)
            if m_close:
                block = self._buf[: m_close.end()]
                trailing = self._buf[m_close.end() :]
                self._buf = ""
                self._mode = "normal"
                if not self._strip_only:
                    _, found = extract_text_tool_calls(block, allowed_tool_names=self._allowed)
                    if not found:
                        text_out.append(block)
                if trailing:
                    self._pending = trailing + self._pending
            return

        if self._mode == "buffer_fence":
            # Mid-stream DSML appearing inside an unclosed ```json block MUST still be suppressed immediately.
            m_dsml_in_fence = _DSML_START_RE.search(self._buf)
            m_native_in_fence = _DS_NATIVE_TC_START_RE.search(self._buf)
            early_hits = [
                (m.start(), kind)
                for m, kind in ((m_dsml_in_fence, "suppress_dsml"), (m_native_in_fence, "suppress_native_tc"))
                if m is not None
            ]
            if early_hits:
                early_hits.sort(key=lambda x: x[0])
                hit_pos, hit_kind = early_hits[0]
                prefix = self._buf[:hit_pos]
                if prefix:
                    text_out.append(prefix)
                self._buf = self._buf[hit_pos:]
                self._mode = hit_kind
                self._dsml_wrapper = bool(hit_kind == "suppress_dsml" and _DSML_WRAPPER_OPEN_RE.match(self._buf))
                self._reported_tool = ""
                self._last_reported_bytes = -1
                self._process_buf(text_out, progress_out)
                return

            m_full = _FENCED_TOOL_JSON_RE.match(self._buf)
            if m_full:
                block = self._buf[: m_full.end()]
                trailing = self._buf[m_full.end() :]
                self._buf = ""
                self._mode = "normal"
                _, found = extract_text_tool_calls(block, allowed_tool_names=self._allowed)
                if not found:
                    text_out.append(block)
                if trailing:
                    self._pending = trailing + self._pending
                return

            # Release obviously non-tool-call long JSON blocks early so long outputs stream smoothly
            # and never trap subsequent mid-stream DSML inside buffer_fence.
            if len(self._buf) > 512:
                nl = self._buf.find("\n")
                head = self._buf[nl + 1 : nl + 320] if nl >= 0 else self._buf[:320]
                if not any(tok in head for tok in ('"name"', '"tool"', '"function"')):
                    hold_pos = self._find_partial_marker_hold_pos(self._buf)
                    if hold_pos is not None:
                        if hold_pos > 0:
                            text_out.append(self._buf[:hold_pos])
                        self._pending = self._buf[hold_pos:] + self._pending
                    else:
                        text_out.append(self._buf)
                    self._buf = ""
                    self._mode = "normal"
            return

    def feed(self, chunk: str) -> tuple[list[str], list[tuple[str, int]]]:
        if not chunk:
            return [], []
        text_out: list[str] = []
        progress_out: list[tuple[str, int]] = []
        if self._mode == "normal":
            self._pending += chunk
            self._drain_pending(text_out, progress_out)
        else:
            self._buf += chunk
            self._process_buf(text_out, progress_out)
            if self._mode == "normal" and self._pending:
                self._drain_pending(text_out, progress_out)
        return text_out, progress_out

    def flush(self) -> tuple[list[str], list[tuple[str, int]]]:
        text_out: list[str] = []
        progress_out: list[tuple[str, int]] = []
        if self._buf:
            if self._mode not in {"suppress_dsml", "suppress_native_tc"}:
                if self._strip_only:
                    cleaned = strip_leaked_dsml_markup(self._buf)
                    if cleaned and self._mode != "suppress_tool_call":
                        text_out.append(cleaned)
                else:
                    cleaned, found = extract_text_tool_calls(self._buf, allowed_tool_names=self._allowed)
                    cleaned = strip_leaked_dsml_markup(cleaned)
                    if found:
                        if cleaned:
                            text_out.append(cleaned)
                    elif cleaned:
                        text_out.append(cleaned)
            self._buf = ""
            self._mode = "normal"
        if self._pending:
            safe_pending = strip_leaked_dsml_markup(self._pending)
            if safe_pending:
                text_out.append(safe_pending)
            self._pending = ""
        return text_out, progress_out


DeltaCallback = Callable[[str], Awaitable[None]]
ReasoningCallback = Callable[[str], Awaitable[None]]
ToolProgressCallback = Callable[[str, int], Awaitable[None]]
RetryCallback = Callable[[int, int, float, str], Awaitable[None]]

# Upstream 429 / 5xx automatic backoff retry defaults (~5 retries / 1 minute budget)
LLM_RETRY_MAX_RETRIES = 5
LLM_RETRY_BASE_DELAY = 5.0
LLM_RETRY_MAX_SINGLE_DELAY = 30.0
LLM_RETRY_MAX_TOTAL_WAIT = 60.0

_RETRY_HINT_RE = re.compile(
    r"(?:retry|try\s+again|wait|after)\s+(?:in\s+|after\s+)?(\d+(?:\.\d+)?)\s*"
    r"(ms|milliseconds?|s|sec|secs|seconds?|m|min|mins|minutes?)\b",
    re.IGNORECASE,
)
_CONTEXT_HINT_RE = re.compile(
    r"(?:context_length_exceeded|maximum context length|context window|too many tokens|"
    r"prompt is too long|input is too long|exceeds the maximum|token limit|max_prompt_tokens|num_ctx)",
    re.IGNORECASE,
)


async def _async_sleep(seconds: float) -> None:
    await asyncio.sleep(seconds)


def _is_retryable_status(status_code: int | None) -> bool:
    if status_code is None:
        return False
    return status_code == 429 or (500 <= status_code < 600)


def _is_transient_httpx_error(exc: BaseException) -> bool:
    transient_names = ("TimeoutException", "NetworkError", "RemoteProtocolError")
    transient_types = tuple(
        t for name in transient_names if isinstance((t := getattr(httpx, name, None)), type)
    )
    return bool(transient_types and isinstance(exc, transient_types))


def _extract_error_fields(body_text: str) -> tuple[str, str]:
    """Extract (error_code, human_message) from upstream JSON/text body without leaking raw JSON."""
    raw = (body_text or "").strip()
    if not raw:
        return "", ""
    try:
        parsed = json.loads(raw)
    except (json.JSONDecodeError, TypeError):
        return "", raw[:240]
    if not isinstance(parsed, dict):
        return "", raw[:240]

    err_obj = parsed.get("error")
    if isinstance(err_obj, dict):
        code = str(err_obj.get("type") or err_obj.get("code") or parsed.get("type") or "").strip()
        msg = str(err_obj.get("message") or err_obj.get("detail") or "").strip()
        return code, msg
    if isinstance(err_obj, str):
        return str(parsed.get("type") or parsed.get("code") or "").strip(), err_obj.strip()
    code = str(parsed.get("code") or parsed.get("type") or "").strip()
    msg = str(parsed.get("message") or parsed.get("detail") or "").strip()
    return code, msg


def parse_retry_after_seconds(
    headers: Mapping[str, str] | None = None,
    body_text: str = "",
) -> float | None:
    """Parse retry delay in seconds from Retry-After header or upstream error body."""
    if headers:
        raw_hdr: str | None = None
        for k, v in headers.items():
            if str(k).lower() == "retry-after":
                raw_hdr = str(v).strip()
                break
        if raw_hdr:
            try:
                val = float(raw_hdr)
                if val > 0:
                    return val
            except ValueError:
                try:
                    dt = parsedate_to_datetime(raw_hdr)
                    if dt.tzinfo is None:
                        dt = dt.replace(tzinfo=timezone.utc)
                    delta = (dt - datetime.now(timezone.utc)).total_seconds()
                    if delta > 0:
                        return delta
                except (TypeError, ValueError, OverflowError):
                    pass

    raw = (body_text or "").strip()
    if raw:
        try:
            parsed = json.loads(raw)
            if isinstance(parsed, dict):
                candidates = [parsed.get("retry_after")]
                err_obj = parsed.get("error")
                if isinstance(err_obj, dict):
                    candidates.append(err_obj.get("retry_after"))
                for cand in candidates:
                    if isinstance(cand, (int, float)) and cand > 0:
                        return float(cand)
                    if isinstance(cand, str):
                        try:
                            val = float(cand.strip())
                            if val > 0:
                                return val
                        except ValueError:
                            pass
        except (json.JSONDecodeError, TypeError):
            pass

        match = _RETRY_HINT_RE.search(raw)
        if match:
            try:
                amount = float(match.group(1))
                unit = match.group(2).lower()
                if unit.startswith("ms") or unit.startswith("millisecond"):
                    sec = amount / 1000.0
                elif unit.startswith("m"):
                    sec = amount * 60.0
                else:
                    sec = amount
                if sec > 0:
                    return sec
            except ValueError:
                pass

    return None


def _format_upstream_error_message(
    *,
    status_code: int | None,
    error_code: str = "",
    error_message: str = "",
    retries_performed: int = 0,
    hint: str | None = None,
    is_network_error: bool = False,
) -> str:
    """Return a clean Chinese user-facing message that never dumps raw upstream JSON."""
    retry_suffix = (
        f"，已自动重试 {retries_performed} 次仍未恢复，请稍后再试。"
        if retries_performed > 0
        else "，请稍后再试。"
    )
    code_lower = (error_code or "").lower()
    msg_lower = (error_message or "").lower()

    if is_network_error:
        base = f"连接模型服务超时或网络中断{retry_suffix}"
    elif status_code == 429 or "rate_limit" in code_lower or "concurrency" in code_lower or "at capacity" in msg_lower:
        base = f"模型当前繁忙（请求并发或频率超限）{retry_suffix}"
    elif status_code is not None and 500 <= status_code < 600:
        if status_code == 529 or "overload" in code_lower or "overload" in msg_lower:
            base = f"模型服务当前负载过高{retry_suffix}"
        else:
            base = f"模型服务暂时不可用（上游异常 HTTP {status_code}）{retry_suffix}"
    elif status_code in {401, 403}:
        base = f"模型接口鉴权失败（HTTP {status_code}），请前往「系统设置」检查 API Key 或权限配置。"
    elif status_code == 402 or "insufficient" in code_lower or "insufficient balance" in msg_lower or "balance" in code_lower:
        base = "模型服务商账户余额不足或配额已用尽，请检查服务商账单或切换其他模型。"
    elif status_code == 404:
        base = "模型接口地址或模型名称不存在（HTTP 404），请前往「系统设置」核对配置。"
    elif _CONTEXT_HINT_RE.search(f"{error_code} {error_message}"):
        base = "对话内容超出当前模型上下文长度限制，请精简上下文或开启新对话后重试。"
    elif status_code is not None and 400 <= status_code < 500:
        base = f"模型请求参数异常（HTTP {status_code}），请稍后重试或检查模型配置。"
    else:
        base = f"模型服务调用失败{retry_suffix}"

    return f"{base} {hint}" if hint else base


def _build_upstream_error(
    *,
    protocol: str,
    status_code: int | None,
    headers: Mapping[str, str] | None,
    body_text: str,
    provider_name: str = "",
    hint: str | None = None,
) -> LLMUpstreamError:
    error_code, error_message = _extract_error_fields(body_text)
    retry_after = parse_retry_after_seconds(headers, body_text)
    code_lower = error_code.lower()
    msg_lower = error_message.lower()
    retryable = (
        _is_retryable_status(status_code)
        or "rate_limit" in code_lower
        or "overloaded" in code_lower
        or "at capacity" in msg_lower
    )
    friendly = _format_upstream_error_message(
        status_code=status_code,
        error_code=error_code,
        error_message=error_message,
        retries_performed=0,
        hint=hint,
    )
    return LLMUpstreamError(
        friendly,
        status_code=status_code,
        retryable=retryable,
        retry_after=retry_after,
        provider_name=provider_name,
        protocol=protocol,
        error_code=error_code,
        raw_body=(body_text or "")[:600],
    )


def format_friendly_llm_error(exc: BaseException) -> str:
    """Ensure any LLM error shown to the user is friendly Chinese with no raw JSON."""
    if isinstance(exc, LLMUpstreamError):
        return str(exc)
    raw = str(exc or "").strip()
    if not raw:
        return "模型调用失败，请稍后重试。"
    # Strip/convert raw upstream HTTP + JSON dumps if any ever bubble up
    if ("HTTP 429" in raw or "rate_limit" in raw.lower() or "at capacity" in raw.lower()):
        return _format_upstream_error_message(status_code=429)
    m_http = re.search(r"HTTP\s+(5\d\d)\b", raw)
    if m_http:
        return _format_upstream_error_message(status_code=int(m_http.group(1)))
    if raw.startswith("{") and raw.endswith("}"):
        code, msg = _extract_error_fields(raw)
        return _format_upstream_error_message(status_code=None, error_code=code, error_message=msg)
    return raw[:600]

# Multimodal screenshot assembly limits & placeholder labels
MAX_SCREENSHOTS_PER_REQUEST = 2
MAX_SCREENSHOT_BYTES = 600 * 1024  # Aligned with pc_companion SCREENSHOT_MAX_BYTES (600 KB)
MAX_SCREENSHOT_B64_CHARS = ((MAX_SCREENSHOT_BYTES + 2) // 3) * 4  # 819,200 base64 chars
IMAGE_FALLBACK_TOKEN_ESTIMATE = 1000

SCREENSHOT_OMITTED_UNSUPPORTED_VISION = "截图已省略（当前模型不支持图像输入）"
SCREENSHOT_OMITTED_HISTORY = "[截图已省略：历史轮次旧截图]"
SCREENSHOT_OMITTED_COUNT_LIMIT = "[截图已省略：超出单次上限]"
SCREENSHOT_OMITTED_SIZE_LIMIT = "[截图已省略：超出单张大小上限]"
SCREENSHOT_OMITTED_UNSUPPORTED_MIME = "[截图已省略：不支持的图片格式]"

_ALLOWED_IMAGE_MIME_TYPES = frozenset({"image/jpeg", "image/png", "image/webp", "image/gif"})

# Conservative vision capability heuristics (fail-closed: prefer text degradation over 400 errors)
_VISION_TEXT_ONLY_RE = re.compile(
    r"(?:"
    r"(?:^|[/:-])deepseek-(?:chat|reasoner|r1|v[234]|coder|flash)(?:$|[-_:/.\d])"
    r"|(?:^|[/:-])(?:gpt-3\.5|text-embedding|text-davinci|davinci|babbage|whisper|dall-e)(?:$|[-_:/.\d])"
    r"|(?:^|[/:-])(?:o1-mini|o1-preview|o3-mini)(?:$|[-_:/])"
    r"|(?:^|[/:-])(?:claude-2|claude-instant)(?:$|[-_:/.\d])"
    r"|(?:^|[/:-])gemma-?3[:\-]1b(?:$|[-_:/])"
    r"|(?:^|[/:-])gpt-4o-(?:audio|realtime|transcribe|tts)(?:$|[-_:/])"
    r"|(?:^|[-_/:])(?:audio|tts|realtime|transcribe|embedding|embed|rerank)(?:$|[-_/:.\d])"
    r")",
    re.IGNORECASE,
)
_CLAUDE_VISION_RE = re.compile(
    r"(?:^|[/:-])claude-(?:3(?:[.-]\d)?|4(?:[.-]\d)?|sonnet|opus|haiku)(?:$|[-_:/.\d])",
    re.IGNORECASE,
)
_OPENAI_VISION_RE = re.compile(
    r"(?:"
    r"(?:^|[/:-])(?:chatgpt-)?gpt-4o(?:$|[-_:/])"
    r"|(?:^|[/:-])gpt-4-(?:turbo|vision)(?:$|[-_:/])"
    r"|(?:^|[/:-])gpt-4\.[15](?:$|[-_:/])"
    r"|(?:^|[/:-])gpt-5(?:$|[-_:/.\d])"
    r"|(?:^|[/:-])(?:o1|o3|o4-mini)(?:$|[-_:/])"
    r"|(?:^|[/:-])claude-(?:3(?:[.-]\d)?|4(?:[.-]\d)?|sonnet|opus|haiku)(?:$|[-_:/.\d])"
    r"|(?:^|[/:-])gemini-(?:1\.5|2(?:\.\d)?|3(?:\.\d)?|pro-vision)(?:$|[-_:/])"
    r"|(?:^|[/:-])(?:qwen\d*(?:\.\d)?-?vl|qwen\d*(?:\.\d)?-?omni|qvq)(?:$|[-_:/.\d])"
    r"|(?:^|[/:-])glm-?4(?:\.\d+)?v(?:$|[-_:/.\d])"
    r"|(?:^|[/:-])deepseek-vl\d*(?:$|[-_:/])"
    r"|(?:^|[/:-])llama-?3\.2(?:[-_:/][a-z0-9.]+)*-vision(?:$|[-_:/])"
    r"|(?:^|[/:-])llama-?4(?:$|[-_:/])"
    r"|(?:^|[/:-])gemma-?3[:\-](?:4|12|27)b(?:$|[-_:/])"
    r"|(?:^|[/:-])(?:pixtral|internvl|minicpm-v|llava|bakllava|moondream|cogvlm|yi-vl|step-1v|step-1o|granite3\.2-vision)(?:$|[-_:/.\d])"
    r"|(?:^|[-_/:])(?:vl|vision)(?:$|[-_/:.\d])"
    r")",
    re.IGNORECASE,
)
_OLLAMA_VISION_RE = re.compile(
    r"(?:"
    r"(?:^|[/:-])(?:llava|bakllava|moondream|minicpm-v|pixtral|internvl|granite3\.2-vision|deepseek-vl\d*)(?:$|[-_:/.\d])"
    r"|(?:^|[/:-])llama-?3\.2(?:[-_:/][a-z0-9.]+)*-vision(?:$|[-_:/])"
    r"|(?:^|[/:-])qwen\d*(?:\.\d)?-?vl(?:$|[-_:/.\d])"
    r"|(?:^|[/:-])glm-?4(?:\.\d+)?v(?:$|[-_:/.\d])"
    r"|(?:^|[/:-])gemma-?3:(?:4|12|27)b(?:$|[-_:/])"
    r"|(?:^|[-_/:])(?:vl|vision)(?:$|[-_/:.\d])"
    r")",
    re.IGNORECASE,
)


def _parse_optional_bool(value: Any) -> bool | None:
    if value is None:
        return None
    if isinstance(value, bool):
        return value
    if isinstance(value, int):
        return bool(value)
    if isinstance(value, str):
        norm = value.strip().lower()
        if not norm or norm == "auto":
            return None
        if norm in {"1", "true", "yes", "on"}:
            return True
        if norm in {"0", "false", "no", "off"}:
            return False
    return None


def supports_vision_input(provider: dict[str, Any] | None, model: str) -> bool:
    """Pure conservative check for whether a provider+model supports multimodal image input.

    Priority:
    1. Explicit `provider["supports_vision"]` override (bool / int / "true"|"false").
    2. Fail-closed heuristic by (protocol, model): known text-only models are rejected,
       and only recognized vision-capable model families are enabled.
    """
    if isinstance(provider, dict):
        explicit = _parse_optional_bool(provider.get("supports_vision"))
        if explicit is not None:
            return explicit

    model_norm = str(model or "").strip().lower()
    if not model_norm:
        return False

    if _VISION_TEXT_ONLY_RE.search(model_norm):
        return False

    protocol = str((provider or {}).get("protocol") or "").strip().lower()
    if protocol == "anthropic":
        return bool(_CLAUDE_VISION_RE.search(model_norm))
    if protocol == "openai":
        return bool(_OPENAI_VISION_RE.search(model_norm))
    if protocol == "ollama":
        return bool(_OLLAMA_VISION_RE.search(model_norm))
    return False


@dataclass(frozen=True)
class _ExtractedScreenshot:
    media_type: str
    data_b64: str
    tool_call_id: str = ""
    url: str = ""
    title: str = ""


@dataclass(frozen=True)
class _PreparedToolMessage:
    text: str
    image: _ExtractedScreenshot | None = None


def _normalize_image_mime(raw_mime: Any) -> str | None:
    mime = str(raw_mime or "").strip().lower()
    if not mime:
        return "image/jpeg"
    if mime == "image/jpg":
        return "image/jpeg"
    return mime if mime in _ALLOWED_IMAGE_MIME_TYPES else None


def _find_latest_tool_round_indices(messages: list[dict[str, Any]]) -> set[int]:
    """Return indices of the active trailing tool-result round (no later assistant/user turn)."""
    idx = len(messages) - 1
    while idx >= 0 and messages[idx].get("role") == "system":
        idx -= 1
    latest: set[int] = set()
    while idx >= 0 and messages[idx].get("role") == "tool":
        latest.add(idx)
        idx -= 1
    return latest


def _serialize_stripped_snapshot(
    parsed: dict[str, Any],
    *,
    attached_as_image: bool,
    omitted_reason: str | None = None,
) -> str:
    cleaned = dict(parsed)
    shot = dict(parsed["screenshot"])
    shot.pop("data_b64", None)
    if attached_as_image:
        shot["attached_as_image"] = True
    elif omitted_reason:
        shot["omitted_reason"] = omitted_reason
    cleaned["screenshot"] = shot
    return json.dumps(cleaned, ensure_ascii=False)


def _prepare_multimodal_tool_messages(
    messages: list[dict[str, Any]],
    *,
    supports_vision: bool,
    max_images: int = MAX_SCREENSHOTS_PER_REQUEST,
    max_b64_chars: int = MAX_SCREENSHOT_B64_CHARS,
) -> dict[int, _PreparedToolMessage]:
    """Inspect tool messages non-destructively and decide which screenshots attach vs degrade.

    Returns a mapping only for tool message indices that contain a screenshot.data_b64 payload;
    all other messages are absent so callers preserve their exact original content.
    """
    latest_tool_indices = _find_latest_tool_round_indices(messages)
    prepared: dict[int, _PreparedToolMessage] = {}
    candidates: list[tuple[int, dict[str, Any], _ExtractedScreenshot]] = []

    for idx, msg in enumerate(messages):
        if msg.get("role") != "tool":
            continue
        raw_content = msg.get("content")
        if not isinstance(raw_content, str) or "data_b64" not in raw_content:
            continue
        try:
            parsed = json.loads(raw_content)
        except json.JSONDecodeError:
            continue
        if not isinstance(parsed, dict):
            continue
        shot = parsed.get("screenshot")
        if not isinstance(shot, dict):
            continue
        raw_b64 = shot.get("data_b64")
        if not isinstance(raw_b64, str):
            continue
        cleaned_b64 = "".join(raw_b64.split())
        if not cleaned_b64:
            continue

        if not supports_vision:
            prepared[idx] = _PreparedToolMessage(
                text=_serialize_stripped_snapshot(
                    parsed,
                    attached_as_image=False,
                    omitted_reason=SCREENSHOT_OMITTED_UNSUPPORTED_VISION,
                )
            )
            continue

        if idx not in latest_tool_indices:
            prepared[idx] = _PreparedToolMessage(
                text=_serialize_stripped_snapshot(
                    parsed,
                    attached_as_image=False,
                    omitted_reason=SCREENSHOT_OMITTED_HISTORY,
                )
            )
            continue

        media_type = _normalize_image_mime(shot.get("mime"))
        if media_type is None:
            prepared[idx] = _PreparedToolMessage(
                text=_serialize_stripped_snapshot(
                    parsed,
                    attached_as_image=False,
                    omitted_reason=SCREENSHOT_OMITTED_UNSUPPORTED_MIME,
                )
            )
            continue

        if len(cleaned_b64) > max_b64_chars:
            prepared[idx] = _PreparedToolMessage(
                text=_serialize_stripped_snapshot(
                    parsed,
                    attached_as_image=False,
                    omitted_reason=SCREENSHOT_OMITTED_SIZE_LIMIT,
                )
            )
            continue

        extracted = _ExtractedScreenshot(
            media_type=media_type,
            data_b64=cleaned_b64,
            tool_call_id=str(msg.get("tool_call_id") or ""),
            url=str(parsed.get("url") or "").strip(),
            title=str(parsed.get("title") or "").strip(),
        )
        candidates.append((idx, parsed, extracted))

    # Enforce per-request screenshot cap: keep newest N candidates, degrade older ones.
    cap = max(0, int(max_images))
    keep_start = max(0, len(candidates) - cap)
    for pos, (idx, parsed, extracted) in enumerate(candidates):
        if pos < keep_start:
            prepared[idx] = _PreparedToolMessage(
                text=_serialize_stripped_snapshot(
                    parsed,
                    attached_as_image=False,
                    omitted_reason=SCREENSHOT_OMITTED_COUNT_LIMIT,
                )
            )
        else:
            prepared[idx] = _PreparedToolMessage(
                text=_serialize_stripped_snapshot(parsed, attached_as_image=True),
                image=extracted,
            )

    return prepared


def _format_screenshot_caption(img: _ExtractedScreenshot, index: int | None = None) -> str:
    prefix = f"截图 {index}" if index is not None else "浏览器页面截图"
    meta_parts: list[str] = []
    if img.tool_call_id:
        meta_parts.append(f"tool_call_id={img.tool_call_id}")
    if img.title:
        meta_parts.append(f"标题={img.title[:80]}")
    if img.url:
        meta_parts.append(f"URL={img.url[:160]}")
    meta = f"（{'，'.join(meta_parts)}）" if meta_parts else ""
    return f"附带{prefix}{meta}，请结合上方工具返回的 DOM 文本与元素引用 ref 一起分析："


def _estimate_payload_tokens(obj: Any) -> int:
    """Estimate tokens for assembled protocol payloads without inflating on base64 image data."""
    if obj is None:
        return 0
    if isinstance(obj, str):
        return estimate_tokens(obj)
    if isinstance(obj, list):
        return sum(_estimate_payload_tokens(item) for item in obj)
    if isinstance(obj, dict):
        btype = obj.get("type")
        if btype == "image" and isinstance(obj.get("source"), dict):
            return IMAGE_FALLBACK_TOKEN_ESTIMATE
        if btype == "image_url":
            return IMAGE_FALLBACK_TOKEN_ESTIMATE
        total = 0
        images = obj.get("images")
        if isinstance(images, list) and images:
            total += len(images) * IMAGE_FALLBACK_TOKEN_ESTIMATE
        for k, v in obj.items():
            if k == "images" and isinstance(v, list):
                continue
            total += _estimate_payload_tokens(v)
        return total
    return estimate_tokens(str(obj))


def _streaming_timeout() -> httpx.Timeout:
    """Disable read timeout so large file/micro-app streams run until completion."""
    return httpx.Timeout(connect=30.0, read=None, write=60.0, pool=30.0)


def estimate_tokens(text: str) -> int:
    if not text:
        return 0
    return max(1, int(len(text) / 1.6))


def estimate_messages_tokens(
    messages: list[dict[str, Any]],
    tools: list[ToolSpec] | None = None,
) -> int:
    """Estimate total prompt tokens across messages + tool schemas without inflating on base64 images."""
    total = 0
    for msg in messages:
        total += 4  # per-message framing overhead
        role = msg.get("role")
        content = msg.get("content")
        if role == "tool" and isinstance(content, str) and "data_b64" in content:
            try:
                parsed = json.loads(content)
                if isinstance(parsed, dict) and isinstance(parsed.get("screenshot"), dict) and "data_b64" in parsed["screenshot"]:
                    stripped = dict(parsed)
                    shot = dict(parsed["screenshot"])
                    shot.pop("data_b64", None)
                    stripped["screenshot"] = shot
                    total += _estimate_payload_tokens(stripped) + IMAGE_FALLBACK_TOKEN_ESTIMATE
                    continue
            except json.JSONDecodeError:
                pass
        total += _estimate_payload_tokens(content)
        if msg.get("tool_calls"):
            total += _estimate_payload_tokens(msg["tool_calls"])
    if tools:
        for t in tools:
            total += estimate_tokens(t.name) + estimate_tokens(t.description) + _estimate_payload_tokens(t.parameters) + 12
    return total


def _safe_parse_json(raw: Any) -> dict[str, Any]:
    if isinstance(raw, dict):
        return raw
    if raw is None or raw == "":
        return {}
    if not isinstance(raw, str):
        return {"value": raw}
    try:
        parsed = json.loads(raw)
        return parsed if isinstance(parsed, dict) else {"value": parsed}
    except json.JSONDecodeError:
        match = re.search(r"\{.*\}", raw, re.DOTALL)
        if match:
            try:
                parsed = json.loads(match.group(0))
                return parsed if isinstance(parsed, dict) else {"value": parsed}
            except json.JSONDecodeError:
                pass
        return {}


def normalize_openai_url(base_url: str) -> str:
    base = base_url.strip().rstrip("/")
    if base.endswith("/chat/completions"):
        return base
    if re.search(r"/(v\d+|openai)$", base):
        return f"{base}/chat/completions"
    return f"{base}/v1/chat/completions"


def normalize_anthropic_url(base_url: str) -> str:
    base = base_url.strip().rstrip("/")
    if base.endswith("/messages"):
        return base
    if base.endswith("/v1"):
        return f"{base}/messages"
    return f"{base}/v1/messages"


def normalize_ollama_url(base_url: str) -> str:
    base = base_url.strip().rstrip("/")
    if base.endswith("/api/chat"):
        return base
    if base.endswith("/v1"):
        base = base[:-3].rstrip("/")
    return f"{base}/api/chat"


def is_local_or_lan_host(url: str) -> bool:
    try:
        host = (urlparse(url).hostname or "").lower()
    except ValueError:
        return False
    if host in {"localhost", "127.0.0.1", "::1", "0.0.0.0"}:
        return True
    if host.startswith(("192.168.", "10.")):
        return True
    if re.match(r"^172\.(1[6-9]|2\d|3[0-1])\.", host):
        return True
    return False


def running_in_docker() -> bool:
    return Path("/.dockerenv").exists()


def is_bridge_ollama_url(base_url: str) -> bool:
    lower = (base_url or "").strip().lower()
    return lower.startswith(("bridge://", "pc-companion://"))


def ollama_reachability_hint(base_url: str) -> str | None:
    if is_bridge_ollama_url(base_url):
        status = pc_bridge.get_bridge_status()
        if status.get("connected"):
            device = status.get("device_name") or "PC Companion"
            return f"已通过 PC 联动桥连接个人电脑「{device}」的本地 Ollama。"
        return (
            "当前配置为 PC 联动桥隧道模式，但个人电脑（PC Companion）当前离线。"
            "请在电脑端启动 companion.py 建立连接后再使用。"
        )
    if is_local_or_lan_host(base_url) and running_in_docker():
        return (
            "检测到当前后端运行在云服务器 Docker 容器内，无法直接访问本机/局域网地址。"
            "Phase 1 请填写云服务器可达的 Tailscale/FRP/公网鉴权反代地址；"
            "若要免组网穿透本地电脑 Ollama，请将地址设为 bridge://ollama 并在电脑端运行 PC Companion。"
        )
    return None


def get_today_cst() -> str:
    return config.now_cst().strftime("%Y-%m-%d")


def _resolve_uid(user_id: str | None = None) -> str:
    return config.validate_user_id(user_id) if user_id else config.get_current_user_id()


def get_today_usage_summary(user_id: str | None = None) -> dict[str, int]:
    uid = _resolve_uid(user_id)
    today = get_today_cst()
    with get_conn() as conn:
        row = conn.execute(
            """
            SELECT
                COALESCE(SUM(input_tokens), 0) AS input_tokens,
                COALESCE(SUM(output_tokens), 0) AS output_tokens,
                COALESCE(SUM(tool_steps), 0) AS tool_steps
            FROM token_usage_daily
            WHERE date_cst = ? AND user_id = ?
            """,
            (today, uid),
        ).fetchone()
    inp = int(row["input_tokens"]) if row else 0
    out = int(row["output_tokens"]) if row else 0
    steps = int(row["tool_steps"]) if row else 0
    cap = int(get_setting("daily_token_cap", "500000", user_id=uid) or 500000)
    return {
        "date_cst": today,
        "input_tokens": inp,
        "output_tokens": out,
        "total_tokens": inp + out,
        "tool_steps": steps,
        "daily_token_cap": cap,
    }


def check_daily_budget(user_id: str | None = None) -> None:
    usage = get_today_usage_summary(user_id=user_id)
    if usage["total_tokens"] >= usage["daily_token_cap"]:
        raise BudgetExceededError(
            f"已触及今日 Token 上限（{usage['total_tokens']} / {usage['daily_token_cap']}），"
            "将于明日 00:00（东八区）自动重置。"
        )


def record_token_usage(
    provider_id: str,
    input_tokens: int,
    output_tokens: int,
    tool_steps: int = 0,
    user_id: str | None = None,
) -> None:
    uid = _resolve_uid(user_id)
    today = get_today_cst()
    with get_conn() as conn:
        conn.execute(
            """
            INSERT INTO token_usage_daily (date_cst, user_id, provider_id, input_tokens, output_tokens, tool_steps)
            VALUES (?, ?, ?, ?, ?, ?)
            ON CONFLICT(date_cst, user_id, provider_id) DO UPDATE SET
                input_tokens = input_tokens + excluded.input_tokens,
                output_tokens = output_tokens + excluded.output_tokens,
                tool_steps = tool_steps + excluded.tool_steps
            """,
            (today, uid, provider_id, max(0, input_tokens), max(0, output_tokens), max(0, tool_steps)),
        )


def parse_shared_user_ids(raw: str | None) -> list[str]:
    if not raw:
        return []
    try:
        parsed = json.loads(raw)
    except (json.JSONDecodeError, TypeError):
        return []
    if not isinstance(parsed, list):
        return []
    out: list[str] = []
    seen: set[str] = set()
    for item in parsed:
        if not isinstance(item, str):
            continue
        cleaned = item.strip()
        if not cleaned or cleaned in seen:
            continue
        seen.add(cleaned)
        out.append(cleaned)
    return out


def get_user_quota_status(user_id: str | None = None) -> dict[str, Any]:
    uid = _resolve_uid(user_id)
    today = get_today_cst()
    with get_conn() as conn:
        user_row = conn.execute(
            "SELECT id, role, quota_cny, used_cny, quota_reset_at, access_expires_at FROM users WHERE id = ?",
            (uid,),
        ).fetchone()
        agg = conn.execute(
            """
            SELECT
                COUNT(*) AS total_calls,
                COALESCE(SUM(tokens), 0) AS total_tokens,
                COALESCE(SUM(cost_cny), 0.0) AS lifetime_cost_cny
            FROM usage_log
            WHERE user_id = ?
            """,
            (uid,),
        ).fetchone()
        today_agg = conn.execute(
            """
            SELECT COALESCE(SUM(cost_cny), 0.0) AS today_cost_cny
            FROM usage_log
            WHERE user_id = ? AND SUBSTR(created_at, 1, 10) = ?
            """,
            (uid, today),
        ).fetchone()

    role = user_row["role"] if user_row else ("admin" if uid == config.DEFAULT_ADMIN_USER_ID else "user")
    raw_quota = user_row["quota_cny"] if user_row else (None if role == "admin" else DEFAULT_USER_QUOTA_CNY)
    used_cny = float(user_row["used_cny"] or 0.0) if user_row else 0.0
    quota_reset_at = user_row["quota_reset_at"] if user_row else None
    expiry = config.evaluate_access_expiry(
        user_row["access_expires_at"] if user_row else None,
        role=role,
    )

    unlimited = role == "admin" or raw_quota is None
    quota_cny = None if unlimited else float(raw_quota)
    remaining_cny = None if unlimited else max(0.0, round(quota_cny - used_cny, 6))
    exceeded = (not unlimited) and (used_cny >= quota_cny)

    return {
        "quota_cny": None if quota_cny is None else round(quota_cny, 4),
        "used_cny": round(used_cny, 6),
        "remaining_cny": None if remaining_cny is None else round(remaining_cny, 6),
        "unlimited": unlimited,
        "exceeded": exceeded,
        "quota_reset_at": quota_reset_at,
        "access_expires_at": expiry["access_expires_at"],
        "access_expired": expiry["access_expired"],
        "access_remaining_days": expiry["access_remaining_days"],
        "total_calls": int(agg["total_calls"] or 0) if agg else 0,
        "total_tokens": int(agg["total_tokens"] or 0) if agg else 0,
        "lifetime_cost_cny": round(float(agg["lifetime_cost_cny"] or 0.0), 6) if agg else 0.0,
        "today_cost_cny": round(float(today_agg["today_cost_cny"] or 0.0), 6) if today_agg else 0.0,
    }


def check_user_quota(user_id: str | None = None) -> None:
    uid = _resolve_uid(user_id)
    with get_conn() as conn:
        row = conn.execute(
            "SELECT role, quota_cny, used_cny, access_expires_at FROM users WHERE id = ?",
            (uid,),
        ).fetchone()
    if not row:
        return
    if row["role"] == "admin":
        return
    expiry = config.evaluate_access_expiry(row["access_expires_at"], role=row["role"])
    if expiry["access_expired"]:
        raise AccountExpiredError("账号已到期，请联系管理员续期")
    if row["quota_cny"] is None:
        return
    quota_cny = float(row["quota_cny"])
    used_cny = float(row["used_cny"] or 0.0)
    if used_cny >= quota_cny:
        raise QuotaExceededError(
            f"额度已用完，请联系管理员（已用 ¥{used_cny:.4f} / 总额度 ¥{quota_cny:.2f}）。"
            "如需继续使用，请联系管理员调整额度或在「系统设置」配置自己的 API Key。"
        )


def record_usage_log(
    *,
    user_id: str | None = None,
    provider_id: str,
    model: str,
    prompt_tokens: int,
    completion_tokens: int,
    cached_input_tokens: int = 0,
    is_shared: bool = False,
    deduct_quota: bool = False,
) -> CostBreakdown:
    uid = _resolve_uid(user_id)
    now_dt = config.now_cst()
    now_iso = now_dt.isoformat(timespec="seconds")
    breakdown = calculate_cost(
        model=model,
        prompt_tokens=prompt_tokens,
        completion_tokens=completion_tokens,
        cached_input_tokens=cached_input_tokens,
        at=now_dt,
    )
    log_id = new_id("usg")
    with get_conn() as conn:
        conn.execute(
            """
            INSERT INTO usage_log
            (id, user_id, provider_id, is_shared, model, pricing_tier, fallback_used, is_peak,
             prompt_tokens, prompt_cache_hit_tokens, completion_tokens, tokens,
             cost_usd, cost_cny, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                log_id,
                uid,
                provider_id,
                1 if is_shared else 0,
                breakdown.model,
                breakdown.pricing_tier,
                1 if breakdown.fallback_used else 0,
                1 if breakdown.is_peak else 0,
                breakdown.prompt_tokens,
                breakdown.cached_input_tokens,
                breakdown.completion_tokens,
                breakdown.total_tokens,
                breakdown.cost_usd,
                breakdown.cost_cny,
                now_iso,
            ),
        )
        if deduct_quota and breakdown.cost_cny > 0:
            conn.execute(
                """
                UPDATE users
                SET used_cny = used_cny + ?, updated_at = ?
                WHERE id = ? AND role != 'admin'
                """,
                (breakdown.cost_cny, now_iso, uid),
            )
    return breakdown


def record_shared_search_usage(
    *,
    user_id: str | None = None,
    provider_id: str = "",
    search_provider: str = "deepseek",
    cost_cny: float = SHARED_WEB_SEARCH_COST_CNY,
    deduct_quota: bool = True,
) -> CostBreakdown:
    """Record a shared web_search call in usage_log and deduct per-call cost from non-admin quota."""
    uid = _resolve_uid(user_id)
    now_dt = config.now_cst()
    now_iso = now_dt.isoformat(timespec="seconds")
    breakdown = calculate_web_search_cost(
        provider=search_provider,
        cost_cny=cost_cny,
        at=now_dt,
    )
    log_id = new_id("usg")
    with get_conn() as conn:
        conn.execute(
            """
            INSERT INTO usage_log
            (id, user_id, provider_id, is_shared, model, pricing_tier, fallback_used, is_peak,
             prompt_tokens, prompt_cache_hit_tokens, completion_tokens, tokens,
             cost_usd, cost_cny, created_at)
            VALUES (?, ?, ?, 1, ?, ?, 0, ?, 0, 0, 0, 0, ?, ?, ?)
            """,
            (
                log_id,
                uid,
                provider_id,
                breakdown.model,
                breakdown.pricing_tier,
                1 if breakdown.is_peak else 0,
                breakdown.cost_usd,
                breakdown.cost_cny,
                now_iso,
            ),
        )
        if deduct_quota and breakdown.cost_cny > 0:
            conn.execute(
                """
                UPDATE users
                SET used_cny = used_cny + ?, updated_at = ?
                WHERE id = ? AND role != 'admin'
                """,
                (breakdown.cost_cny, now_iso, uid),
            )
    return breakdown


def find_shared_provider_for_user(user_id: str | None = None) -> dict[str, Any] | None:
    """Return an admin-shared usable provider available to `user_id`, or None."""
    uid = _resolve_uid(user_id)
    with get_conn() as conn:
        user_row = conn.execute("SELECT role FROM users WHERE id = ?", (uid,)).fetchone()
        if user_row and user_row["role"] == "admin":
            return None
        rows = conn.execute(
            """
            SELECT p.*
            FROM llm_providers p
            JOIN users u ON u.id = p.user_id
            WHERE u.role = 'admin'
              AND u.enabled = 1
              AND p.enabled = 1
              AND p.share_mode IN ('all', 'selected')
            ORDER BY p.is_default DESC, p.updated_at DESC
            """
        ).fetchall()

    selected_match: dict[str, Any] | None = None
    all_match: dict[str, Any] | None = None

    for row in rows:
        data = dict(row)
        api_key = decrypt_secret(data.get("api_key_enc", ""))
        if data["protocol"] in {"openai", "anthropic"} and not api_key:
            continue
        data["api_key"] = api_key
        data["is_shared"] = True
        data["owner_user_id"] = data["user_id"]

        mode = data.get("share_mode") or "none"
        if mode == "selected":
            allowed_ids = parse_shared_user_ids(data.get("shared_user_ids_json"))
            if uid in allowed_ids and selected_match is None:
                selected_match = data
        elif mode == "all" and all_match is None:
            all_match = data

    return selected_match or all_match


def _find_own_configured_provider(rows: list[Any]) -> dict[str, Any] | None:
    """Return the user's own usable provider if configured (default first, then any keyed provider)."""
    if not rows:
        return None

    first = dict(rows[0])
    first_key = decrypt_secret(first.get("api_key_enc", ""))
    if first["protocol"] == "ollama" and bool(first.get("is_default")):
        first["api_key"] = first_key
        first["is_shared"] = False
        first["owner_user_id"] = first["user_id"]
        return first
    if first["protocol"] in {"openai", "anthropic"} and first_key:
        first["api_key"] = first_key
        first["is_shared"] = False
        first["owner_user_id"] = first["user_id"]
        return first

    for row in rows[1:]:
        data = dict(row)
        api_key = decrypt_secret(data.get("api_key_enc", ""))
        if data["protocol"] in {"openai", "anthropic"} and api_key:
            data["api_key"] = api_key
            data["is_shared"] = False
            data["owner_user_id"] = data["user_id"]
            return data
    return None


def get_shared_provider_public_info(user_id: str | None = None) -> dict[str, Any]:
    """Return safe, key-free metadata describing whether a shared provider is available/active."""
    uid = _resolve_uid(user_id)
    shared = find_shared_provider_for_user(uid)
    if not shared:
        return {
            "available": False,
            "using_shared": False,
            "name": None,
            "protocol": None,
            "fast_model": None,
            "strong_model": None,
        }
    with get_conn() as conn:
        own_rows = conn.execute(
            "SELECT * FROM llm_providers WHERE enabled = 1 AND user_id = ? ORDER BY is_default DESC, created_at ASC",
            (uid,),
        ).fetchall()
    has_own = _find_own_configured_provider(own_rows) is not None
    return {
        "available": True,
        "using_shared": not has_own,
        "name": shared["name"],
        "protocol": shared["protocol"],
        "fast_model": shared["fast_model"],
        "strong_model": shared["strong_model"],
    }


def load_provider(provider_id: str | None = None, user_id: str | None = None) -> dict[str, Any]:
    uid = _resolve_uid(user_id)
    with get_conn() as conn:
        if provider_id:
            row = conn.execute(
                "SELECT * FROM llm_providers WHERE id = ? AND user_id = ?",
                (provider_id, uid),
            ).fetchone()
            if not row:
                raise ProviderNotConfiguredError("未找到可用的模型服务商配置，请先在「系统设置」中添加。")
            data = dict(row)
            data["api_key"] = decrypt_secret(data.get("api_key_enc", ""))
            data["is_shared"] = False
            data["owner_user_id"] = data["user_id"]
            return data

        own_rows = conn.execute(
            "SELECT * FROM llm_providers WHERE enabled = 1 AND user_id = ? ORDER BY is_default DESC, created_at ASC",
            (uid,),
        ).fetchall()

    # 1. User's own configured provider always takes priority.
    own_configured = _find_own_configured_provider(own_rows)
    if own_configured is not None:
        return own_configured

    # 2. Fall back to an admin-shared provider if available for this user.
    shared = find_shared_provider_for_user(uid)
    if shared is not None:
        return shared

    # 3. Preserve legacy error behavior by returning the unconfigured starter provider if present.
    if own_rows:
        data = dict(own_rows[0])
        data["api_key"] = decrypt_secret(data.get("api_key_enc", ""))
        data["is_shared"] = False
        data["owner_user_id"] = data["user_id"]
        return data

    raise ProviderNotConfiguredError("未找到可用的模型服务商配置，请先在「系统设置」中添加。")


def _normalize_tool_call(tc: Any, fallback_idx: int = 0) -> dict[str, Any] | None:
    """Normalize a tool_call item from flat, OpenAI function, or Anthropic tool_use shape.

    Returns ``{"id": str, "name": str, "arguments": dict}`` or ``None`` if malformed or missing ``name``.
    """
    if not isinstance(tc, dict):
        return None
    fn = tc.get("function") if isinstance(tc.get("function"), dict) else None
    raw_name = tc.get("name")
    if not raw_name and fn is not None:
        raw_name = fn.get("name")
    name = str(raw_name).strip() if raw_name is not None else ""
    if not name:
        return None

    raw_id = tc.get("id")
    if not raw_id and fn is not None:
        raw_id = fn.get("id")
    tc_id = str(raw_id).strip() if raw_id is not None else ""
    if not tc_id:
        tc_id = f"call_{fallback_idx}"

    if "arguments" in tc and tc.get("arguments") is not None:
        raw_args = tc.get("arguments")
    elif fn is not None and "arguments" in fn and fn.get("arguments") is not None:
        raw_args = fn.get("arguments")
    elif "input" in tc and tc.get("input") is not None:
        raw_args = tc.get("input")
    elif fn is not None and "input" in fn and fn.get("input") is not None:
        raw_args = fn.get("input")
    else:
        raw_args = {}

    return {
        "id": tc_id,
        "name": name,
        "arguments": _safe_parse_json(raw_args),
    }


def _normalize_tool_calls(raw_tcs: Any) -> list[dict[str, Any]]:
    if not isinstance(raw_tcs, list):
        return []
    used_ids: set[str] = set()
    for tc in raw_tcs:
        if isinstance(tc, dict):
            fn = tc.get("function") if isinstance(tc.get("function"), dict) else None
            raw_id = tc.get("id") or (fn.get("id") if fn is not None else None)
            if raw_id is not None and str(raw_id).strip():
                used_ids.add(str(raw_id).strip())

    out: list[dict[str, Any]] = []
    next_fallback = 0
    for tc in raw_tcs:
        while f"call_{next_fallback}" in used_ids:
            next_fallback += 1
        norm = _normalize_tool_call(tc, fallback_idx=next_fallback)
        if norm is None:
            continue
        if norm["id"] == f"call_{next_fallback}":
            used_ids.add(norm["id"])
            next_fallback += 1
        out.append(norm)
    return out


def _messages_to_openai(
    messages: list[dict[str, Any]],
    *,
    supports_vision: bool = True,
    max_images: int = MAX_SCREENSHOTS_PER_REQUEST,
    max_b64_chars: int = MAX_SCREENSHOT_B64_CHARS,
) -> list[dict[str, Any]]:
    prepared = _prepare_multimodal_tool_messages(
        messages,
        supports_vision=supports_vision,
        max_images=max_images,
        max_b64_chars=max_b64_chars,
    )
    converted: list[dict[str, Any]] = []
    pending_images: list[_ExtractedScreenshot] = []

    def _flush_pending_images() -> None:
        if not pending_images:
            return
        blocks: list[dict[str, Any]] = []
        multi = len(pending_images) > 1
        for i, img in enumerate(pending_images, start=1):
            blocks.append(
                {
                    "type": "text",
                    "text": _format_screenshot_caption(img, index=i if multi else None),
                }
            )
            blocks.append(
                {
                    "type": "image_url",
                    "image_url": {
                        "url": f"data:{img.media_type};base64,{img.data_b64}",
                    },
                }
            )
        converted.append({"role": "user", "content": blocks})
        pending_images.clear()

    for idx, msg in enumerate(messages):
        role = msg.get("role", "user")
        if role == "tool":
            item = prepared.get(idx)
            content_text = item.text if item is not None else str(msg.get("content", ""))
            converted.append(
                {
                    "role": "tool",
                    "tool_call_id": msg.get("tool_call_id", "call_0"),
                    "content": content_text,
                }
            )
            if item is not None and item.image is not None:
                pending_images.append(item.image)
            continue

        # Flush after the full contiguous tool batch so tool_calls/tool pairing remains valid.
        _flush_pending_images()

        if role == "assistant" and msg.get("tool_calls"):
            normalized_tcs = _normalize_tool_calls(msg["tool_calls"])
            if normalized_tcs:
                converted.append(
                    {
                        "role": "assistant",
                        "content": msg.get("content") or "",
                        "tool_calls": [
                            {
                                "id": norm["id"],
                                "type": "function",
                                "function": {
                                    "name": norm["name"],
                                    "arguments": json.dumps(norm["arguments"], ensure_ascii=False),
                                },
                            }
                            for norm in normalized_tcs
                        ],
                    }
                )
            else:
                converted.append({"role": "assistant", "content": str(msg.get("content") or "")})
        else:
            converted.append({"role": role, "content": str(msg.get("content", ""))})

    _flush_pending_images()
    return converted


def _tools_to_openai(tools: list[ToolSpec] | None) -> list[dict[str, Any]]:
    if not tools:
        return []
    return [
        {
            "type": "function",
            "function": {
                "name": t.name,
                "description": t.description,
                "parameters": t.parameters,
            },
        }
        for t in tools
    ]


def _messages_to_anthropic(
    messages: list[dict[str, Any]],
    *,
    supports_vision: bool = True,
    max_images: int = MAX_SCREENSHOTS_PER_REQUEST,
    max_b64_chars: int = MAX_SCREENSHOT_B64_CHARS,
) -> tuple[str, list[dict[str, Any]]]:
    prepared = _prepare_multimodal_tool_messages(
        messages,
        supports_vision=supports_vision,
        max_images=max_images,
        max_b64_chars=max_b64_chars,
    )
    system_parts: list[str] = []
    converted: list[dict[str, Any]] = []

    for idx, msg in enumerate(messages):
        role = msg.get("role", "user")
        if role == "system":
            if msg.get("content"):
                system_parts.append(str(msg["content"]))
            continue

        if role == "assistant" and msg.get("tool_calls"):
            blocks: list[dict[str, Any]] = []
            if msg.get("content"):
                blocks.append({"type": "text", "text": str(msg["content"])})
            for norm in _normalize_tool_calls(msg["tool_calls"]):
                blocks.append(
                    {
                        "type": "tool_use",
                        "id": norm["id"],
                        "name": norm["name"],
                        "input": norm["arguments"],
                    }
                )
            if blocks:
                converted.append({"role": "assistant", "content": blocks})
            continue

        if role == "tool":
            item = prepared.get(idx)
            if item is not None and item.image is not None:
                result_content: str | list[dict[str, Any]] = [
                    {"type": "text", "text": item.text},
                    {
                        "type": "image",
                        "source": {
                            "type": "base64",
                            "media_type": item.image.media_type,
                            "data": item.image.data_b64,
                        },
                    },
                ]
            elif item is not None:
                result_content = item.text
            else:
                result_content = str(msg.get("content", ""))

            tool_result_block = {
                "type": "tool_result",
                "tool_use_id": msg.get("tool_call_id", "call_0"),
                "content": result_content,
            }
            if converted and converted[-1]["role"] == "user" and isinstance(converted[-1]["content"], list):
                converted[-1]["content"].append(tool_result_block)
            else:
                converted.append({"role": "user", "content": [tool_result_block]})
            continue

        text = str(msg.get("content", ""))
        if converted and converted[-1]["role"] == role and isinstance(converted[-1]["content"], str):
            converted[-1]["content"] += "\n\n" + text
        else:
            converted.append({"role": role, "content": text})

    return "\n\n".join(system_parts), converted


def _tools_to_anthropic(tools: list[ToolSpec] | None) -> list[dict[str, Any]]:
    if not tools:
        return []
    return [
        {
            "name": t.name,
            "description": t.description,
            "input_schema": t.parameters,
        }
        for t in tools
    ]


class OpenAICompatibleAdapter:
    async def stream_turn(
        self,
        *,
        provider: dict[str, Any],
        model: str,
        messages: list[dict[str, Any]],
        tools: list[ToolSpec] | None = None,
        on_delta: DeltaCallback | None = None,
        on_reasoning: ReasoningCallback | None = None,
        on_tool_progress: ToolProgressCallback | None = None,
        temperature: float = 0.4,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> LLMResponse:
        url = normalize_openai_url(provider["base_url"])
        headers = {"Content-Type": "application/json"}
        if provider.get("api_key"):
            headers["Authorization"] = f"Bearer {provider['api_key']}"

        vision_enabled = supports_vision_input(provider, model)
        openai_msgs = _messages_to_openai(messages, supports_vision=vision_enabled)
        payload: dict[str, Any] = {
            "model": model,
            "messages": openai_msgs,
            "stream": True,
            "temperature": temperature,
        }
        host = (urlparse(url).hostname or "").lower()
        if host.endswith("deepseek.com") or host.endswith("openai.com"):
            payload["stream_options"] = {"include_usage": True}
        if tools:
            payload["tools"] = _tools_to_openai(tools)
            payload["tool_choice"] = "auto"

        content_parts: list[str] = []
        reasoning_parts: list[str] = []
        tool_buffers: dict[int, dict[str, str]] = {}
        tool_bytes: dict[int, int] = {}
        tool_last_reported: dict[int, int] = {}
        input_tokens = 0
        output_tokens = 0
        cached_input_tokens = 0

        async with httpx.AsyncClient(timeout=_streaming_timeout(), transport=transport) as client:
            async with client.stream("POST", url, headers=headers, json=payload) as resp:
                if resp.status_code >= 400:
                    err_body = (await resp.aread()).decode("utf-8", errors="replace")[:500]
                    raise _build_upstream_error(
                        protocol="openai",
                        status_code=resp.status_code,
                        headers=resp.headers,
                        body_text=err_body,
                        provider_name=str(provider.get("name") or ""),
                    )

                async for line in resp.aiter_lines():
                    raw = line.strip()
                    if not raw or raw.startswith(":"):
                        continue
                    if not raw.startswith("data:"):
                        continue
                    data_str = raw[5:].strip()
                    if data_str == "[DONE]":
                        break
                    try:
                        chunk = json.loads(data_str)
                    except json.JSONDecodeError:
                        continue

                    if isinstance(chunk.get("error"), dict):
                        err_obj = chunk["error"]
                        err_code = str(err_obj.get("type") or err_obj.get("code") or "").lower()
                        err_msg = str(err_obj.get("message") or "").lower()
                        inferred_status = (
                            429
                            if ("rate_limit" in err_code or "concurrency" in err_code or "at capacity" in err_msg)
                            else (503 if ("overload" in err_code or "server_error" in err_code) else 400)
                        )
                        raise _build_upstream_error(
                            protocol="openai",
                            status_code=inferred_status,
                            headers=resp.headers,
                            body_text=data_str,
                            provider_name=str(provider.get("name") or ""),
                        )

                    usage = chunk.get("usage")
                    if isinstance(usage, dict):
                        input_tokens = max(input_tokens, int(usage.get("prompt_tokens") or 0))
                        output_tokens = max(output_tokens, int(usage.get("completion_tokens") or 0))
                        raw_cache_hit = usage.get("prompt_cache_hit_tokens")
                        if raw_cache_hit is None:
                            details = usage.get("prompt_tokens_details")
                            if isinstance(details, dict):
                                raw_cache_hit = details.get("cached_tokens")
                        if raw_cache_hit is not None:
                            cached_input_tokens = max(cached_input_tokens, int(raw_cache_hit or 0))

                    choices = chunk.get("choices") or []
                    if not choices:
                        continue
                    delta = choices[0].get("delta") or {}

                    reasoning_delta = delta.get("reasoning_content")
                    if reasoning_delta:
                        reasoning_parts.append(reasoning_delta)
                        if on_reasoning:
                            await on_reasoning(reasoning_delta)

                    text_delta = delta.get("content")
                    if text_delta:
                        content_parts.append(text_delta)
                        if on_delta:
                            await on_delta(text_delta)

                    for tc in delta.get("tool_calls") or []:
                        if not isinstance(tc, dict):
                            continue
                        idx = int(tc.get("index", 0))
                        buf = tool_buffers.setdefault(idx, {"id": "", "name": "", "arguments": ""})
                        if tc.get("id"):
                            buf["id"] = str(tc["id"])
                        fn = tc.get("function") if isinstance(tc.get("function"), dict) else {}
                        if fn.get("name"):
                            buf["name"] += fn["name"]
                            if on_tool_progress and buf["name"] and tool_last_reported.get(idx, -1) < 0:
                                tool_last_reported[idx] = 0
                                await on_tool_progress(buf["name"], tool_bytes.get(idx, 0))
                        if fn.get("arguments"):
                            arg_chunk = str(fn["arguments"])
                            buf["arguments"] += arg_chunk
                            new_total = tool_bytes.get(idx, 0) + len(arg_chunk.encode("utf-8"))
                            tool_bytes[idx] = new_total
                            if on_tool_progress and buf["name"] and (new_total - tool_last_reported.get(idx, 0) >= 512):
                                tool_last_reported[idx] = new_total
                                await on_tool_progress(buf["name"], new_total)

        final_content = "".join(content_parts)
        final_reasoning = "".join(reasoning_parts)
        tool_calls = [
            ToolCallItem(
                id=buf["id"] or f"call_{idx}",
                name=buf["name"],
                arguments=_safe_parse_json(buf["arguments"]),
            )
            for idx, buf in sorted(tool_buffers.items())
            if buf["name"]
        ]
        if input_tokens == 0:
            input_tokens = _estimate_payload_tokens(openai_msgs)
        if output_tokens == 0:
            output_tokens = estimate_tokens(final_content + final_reasoning + json.dumps([t.arguments for t in tool_calls], ensure_ascii=False))

        return LLMResponse(
            content=final_content,
            reasoning=final_reasoning,
            tool_calls=tool_calls,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            cached_input_tokens=cached_input_tokens,
            model=model,
            provider_id=provider["id"],
        )


class AnthropicAdapter:
    async def stream_turn(
        self,
        *,
        provider: dict[str, Any],
        model: str,
        messages: list[dict[str, Any]],
        tools: list[ToolSpec] | None = None,
        on_delta: DeltaCallback | None = None,
        on_reasoning: ReasoningCallback | None = None,
        on_tool_progress: ToolProgressCallback | None = None,
        temperature: float = 0.4,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> LLMResponse:
        url = normalize_anthropic_url(provider["base_url"])
        headers = {
            "Content-Type": "application/json",
            "anthropic-version": "2023-06-01",
            "x-api-key": provider.get("api_key", ""),
        }
        vision_enabled = supports_vision_input(provider, model)
        system_prompt, anthropic_msgs = _messages_to_anthropic(
            messages,
            supports_vision=vision_enabled,
        )
        model_lower = (model or "").lower()
        anthropic_max_tokens = (
            8192
            if any(
                k in model_lower
                for k in ("3-5", "3.5", "3-7", "3.7", "claude-4", "sonnet-4", "opus-4", "haiku-4", "deepseek")
            )
            else 4096
        )
        payload: dict[str, Any] = {
            "model": model,
            "max_tokens": anthropic_max_tokens,
            "messages": anthropic_msgs,
            "stream": True,
            "temperature": temperature,
        }
        if system_prompt:
            payload["system"] = system_prompt
        if tools:
            payload["tools"] = _tools_to_anthropic(tools)

        content_parts: list[str] = []
        reasoning_parts: list[str] = []
        tool_blocks: dict[int, dict[str, str]] = {}
        tool_bytes: dict[int, int] = {}
        tool_last_reported: dict[int, int] = {}
        input_tokens = 0
        output_tokens = 0
        cached_input_tokens = 0

        async with httpx.AsyncClient(timeout=_streaming_timeout(), transport=transport) as client:
            async with client.stream("POST", url, headers=headers, json=payload) as resp:
                if resp.status_code >= 400:
                    err_body = (await resp.aread()).decode("utf-8", errors="replace")[:500]
                    raise _build_upstream_error(
                        protocol="anthropic",
                        status_code=resp.status_code,
                        headers=resp.headers,
                        body_text=err_body,
                        provider_name=str(provider.get("name") or ""),
                    )

                async for line in resp.aiter_lines():
                    raw = line.strip()
                    if not raw or not raw.startswith("data:"):
                        continue
                    data_str = raw[5:].strip()
                    if data_str == "[DONE]":
                        break
                    try:
                        evt = json.loads(data_str)
                    except json.JSONDecodeError:
                        continue

                    etype = evt.get("type")
                    if etype == "error":
                        err_obj = evt.get("error") if isinstance(evt.get("error"), dict) else {}
                        err_type = str(err_obj.get("type") or "").lower()
                        err_msg = str(err_obj.get("message") or "").lower()
                        inferred_status = (
                            429
                            if ("rate_limit" in err_type or "concurrency" in err_type or "at capacity" in err_msg)
                            else (
                                529
                                if "overload" in err_type
                                else (500 if err_type == "api_error" else 400)
                            )
                        )
                        raise _build_upstream_error(
                            protocol="anthropic",
                            status_code=inferred_status,
                            headers=resp.headers,
                            body_text=data_str,
                            provider_name=str(provider.get("name") or ""),
                        )
                    if etype == "message_start":
                        usage = (evt.get("message") or {}).get("usage") or {}
                        raw_in = int(usage.get("input_tokens") or 0)
                        raw_cache_read = int(usage.get("cache_read_input_tokens") or 0)
                        raw_cache_create = int(usage.get("cache_creation_input_tokens") or 0)
                        input_tokens = max(input_tokens, raw_in + raw_cache_read + raw_cache_create)
                        cached_input_tokens = max(cached_input_tokens, raw_cache_read)
                    elif etype == "message_delta":
                        usage = evt.get("usage") or {}
                        output_tokens = max(output_tokens, int(usage.get("output_tokens") or 0))
                    elif etype == "content_block_start":
                        idx = int(evt.get("index", 0))
                        block = evt.get("content_block") or {}
                        if block.get("type") == "tool_use":
                            initial_input = block.get("input")
                            arg_seed = (
                                json.dumps(initial_input, ensure_ascii=False)
                                if isinstance(initial_input, dict) and initial_input
                                else ""
                            )
                            tool_blocks[idx] = {
                                "id": block.get("id") or f"toolu_{idx}",
                                "name": block.get("name") or "",
                                "arguments": arg_seed,
                            }
                            tool_bytes[idx] = len(arg_seed.encode("utf-8"))
                            if on_tool_progress and tool_blocks[idx]["name"]:
                                tool_last_reported[idx] = tool_bytes[idx]
                                await on_tool_progress(tool_blocks[idx]["name"], tool_bytes[idx])
                    elif etype == "content_block_delta":
                        idx = int(evt.get("index", 0))
                        delta = evt.get("delta") or {}
                        dtype = delta.get("type")
                        if dtype == "text_delta" and delta.get("text"):
                            content_parts.append(delta["text"])
                            if on_delta:
                                await on_delta(delta["text"])
                        elif dtype == "thinking_delta" and delta.get("thinking"):
                            reasoning_parts.append(delta["thinking"])
                            if on_reasoning:
                                await on_reasoning(delta["thinking"])
                        elif dtype == "input_json_delta" and delta.get("partial_json"):
                            buf = tool_blocks.setdefault(idx, {"id": f"toolu_{idx}", "name": "", "arguments": ""})
                            p_json = str(delta["partial_json"])
                            buf["arguments"] += p_json
                            new_total = tool_bytes.get(idx, 0) + len(p_json.encode("utf-8"))
                            tool_bytes[idx] = new_total
                            if on_tool_progress and buf["name"] and (new_total - tool_last_reported.get(idx, 0) >= 512):
                                tool_last_reported[idx] = new_total
                                await on_tool_progress(buf["name"], new_total)

        final_content = "".join(content_parts)
        final_reasoning = "".join(reasoning_parts)
        tool_calls = [
            ToolCallItem(
                id=buf["id"],
                name=buf["name"],
                arguments=_safe_parse_json(buf["arguments"]),
            )
            for _idx, buf in sorted(tool_blocks.items())
            if buf["name"]
        ]
        if input_tokens == 0:
            input_tokens = _estimate_payload_tokens(system_prompt) + _estimate_payload_tokens(anthropic_msgs)
        if output_tokens == 0:
            output_tokens = estimate_tokens(final_content + final_reasoning)

        return LLMResponse(
            content=final_content,
            reasoning=final_reasoning,
            tool_calls=tool_calls,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            cached_input_tokens=cached_input_tokens,
            model=model,
            provider_id=provider["id"],
        )


def _build_ollama_chat_payload(
    model: str,
    messages: list[dict[str, Any]],
    tools: list[ToolSpec] | None,
    temperature: float,
    *,
    num_ctx: int | None = None,
    think: bool | None = None,
    supports_vision: bool = False,
    max_images: int = MAX_SCREENSHOTS_PER_REQUEST,
    max_b64_chars: int = MAX_SCREENSHOT_B64_CHARS,
) -> dict[str, Any]:
    prepared = _prepare_multimodal_tool_messages(
        messages,
        supports_vision=supports_vision,
        max_images=max_images,
        max_b64_chars=max_b64_chars,
    )
    ollama_msgs: list[dict[str, Any]] = []
    pending_images: list[_ExtractedScreenshot] = []

    def _flush_pending_images() -> None:
        if not pending_images:
            return
        multi = len(pending_images) > 1
        captions = [
            _format_screenshot_caption(img, index=i if multi else None)
            for i, img in enumerate(pending_images, start=1)
        ]
        ollama_msgs.append(
            {
                "role": "user",
                "content": "\n".join(captions),
                "images": [img.data_b64 for img in pending_images],
            }
        )
        pending_images.clear()

    for idx, msg in enumerate(messages):
        role = msg.get("role", "user")
        if role == "tool":
            item = prepared.get(idx)
            content_text = item.text if item is not None else str(msg.get("content", ""))
            ollama_msgs.append({"role": "tool", "content": content_text})
            if item is not None and item.image is not None:
                pending_images.append(item.image)
            continue

        _flush_pending_images()

        if role == "assistant" and msg.get("tool_calls"):
            normalized_tcs = _normalize_tool_calls(msg["tool_calls"])
            if normalized_tcs:
                ollama_msgs.append(
                    {
                        "role": "assistant",
                        "content": msg.get("content") or "",
                        "tool_calls": [
                            {"function": {"name": norm["name"], "arguments": norm["arguments"]}}
                            for norm in normalized_tcs
                        ],
                    }
                )
            else:
                ollama_msgs.append({"role": "assistant", "content": str(msg.get("content") or "")})
        else:
            ollama_msgs.append({"role": role, "content": str(msg.get("content", ""))})

    _flush_pending_images()

    payload: dict[str, Any] = {
        "model": model,
        "messages": ollama_msgs,
        "stream": True,
        "think": config.OLLAMA_THINK if think is None else think,
        "options": {
            "temperature": temperature,
            "num_ctx": num_ctx or config.OLLAMA_NUM_CTX,
        },
    }
    if tools:
        payload["tools"] = _tools_to_openai(tools)
    return payload


def _parse_ollama_tool_calls(
    raw_tool_calls: list[dict[str, Any]] | None,
    offset: int = 0,
) -> list[ToolCallItem]:
    parsed: list[ToolCallItem] = []
    for idx, tc in enumerate(raw_tool_calls or []):
        if not isinstance(tc, dict):
            continue
        fn = tc.get("function") if isinstance(tc.get("function"), dict) else tc
        name = str(fn.get("name") or "").strip()
        if not name:
            continue
        parsed.append(
            ToolCallItem(
                id=str(tc.get("id") or f"ollama_call_{offset + idx}"),
                name=name,
                arguments=_safe_parse_json(fn.get("arguments")),
            )
        )
    return parsed


class OllamaAdapter:
    async def _stream_via_bridge(
        self,
        *,
        provider: dict[str, Any],
        model: str,
        messages: list[dict[str, Any]],
        payload: dict[str, Any],
        on_delta: DeltaCallback | None,
        on_reasoning: ReasoningCallback | None,
    ) -> LLMResponse:
        streamed_parts: list[str] = []
        reasoning_parts: list[str] = []

        async def _on_stream(chunk: dict[str, Any]) -> None:
            msg_chunk = chunk.get("message") if isinstance(chunk.get("message"), dict) else {}
            r_delta = chunk.get("thinking")
            if r_delta is None:
                r_delta = msg_chunk.get("thinking")
            if r_delta:
                r_text = str(r_delta)
                reasoning_parts.append(r_text)
                if on_reasoning:
                    await on_reasoning(r_text)

            delta = chunk.get("delta")
            if delta is None:
                delta = msg_chunk.get("content")
            if delta:
                text = str(delta)
                streamed_parts.append(text)
                if on_delta:
                    await on_delta(text)

        rpc_params: dict[str, Any] = {
            "model": model,
            "messages": payload["messages"],
            "options": payload.get("options") or {},
            "stream": True,
        }
        if "think" in payload:
            rpc_params["think"] = payload["think"]
        if "tools" in payload:
            rpc_params["tools"] = payload["tools"]

        parsed_url = urlparse(provider["base_url"].strip())
        netloc = (parsed_url.netloc or "").strip()
        if netloc and (":" in netloc or "." in netloc):
            rpc_params["ollama_url"] = f"http://{netloc}"

        try:
            result = await pc_bridge.call_pc_rpc(
                "ollama_chat",
                rpc_params,
                timeout=config.OLLAMA_TIMEOUT_SECONDS,
                on_stream=_on_stream,
            )
        except pc_bridge.BridgeOfflineError as exc:
            raise RuntimeError(
                "PC Companion 当前离线，无法穿透调用个人电脑本地 Ollama。"
                "请先在电脑端启动 companion.py 守护进程后再试。"
            ) from exc
        except pc_bridge.BridgeRPCError as exc:
            raise RuntimeError(f"PC Companion 调用本地 Ollama 失败: {exc}") from exc

        res_dict = result if isinstance(result, dict) else {"content": str(result or "")}
        msg_obj = res_dict.get("message") if isinstance(res_dict.get("message"), dict) else {}
        final_content = str(
            res_dict.get("content")
            if res_dict.get("content") is not None
            else (msg_obj.get("content") or "".join(streamed_parts))
        )
        final_reasoning = str(
            res_dict.get("thinking")
            if res_dict.get("thinking") is not None
            else (msg_obj.get("thinking") or "".join(reasoning_parts))
        )

        if not streamed_parts and final_content and on_delta:
            chunk_size = 24
            for i in range(0, len(final_content), chunk_size):
                await on_delta(final_content[i : i + chunk_size])

        raw_tcs = res_dict.get("tool_calls")
        if raw_tcs is None:
            raw_tcs = msg_obj.get("tool_calls")
        tool_calls = _parse_ollama_tool_calls(raw_tcs)

        input_tokens = int(res_dict.get("input_tokens") or res_dict.get("prompt_eval_count") or 0)
        output_tokens = int(res_dict.get("output_tokens") or res_dict.get("eval_count") or 0)
        if input_tokens == 0:
            input_tokens = _estimate_payload_tokens(payload.get("messages") or [])
        if output_tokens == 0:
            output_tokens = estimate_tokens(final_content or final_reasoning)

        return LLMResponse(
            content=final_content,
            reasoning=final_reasoning,
            tool_calls=tool_calls,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            model=str(res_dict.get("model") or model),
            provider_id=provider["id"],
        )

    async def stream_turn(
        self,
        *,
        provider: dict[str, Any],
        model: str,
        messages: list[dict[str, Any]],
        tools: list[ToolSpec] | None = None,
        on_delta: DeltaCallback | None = None,
        on_reasoning: ReasoningCallback | None = None,
        on_tool_progress: ToolProgressCallback | None = None,
        temperature: float = 0.4,
        transport: httpx.AsyncBaseTransport | None = None,
        think: bool | None = None,
    ) -> LLMResponse:
        vision_enabled = supports_vision_input(provider, model)
        payload = _build_ollama_chat_payload(
            model,
            messages,
            tools,
            temperature,
            think=think,
            supports_vision=vision_enabled,
        )
        if is_bridge_ollama_url(provider["base_url"]):
            return await self._stream_via_bridge(
                provider=provider,
                model=model,
                messages=messages,
                payload=payload,
                on_delta=on_delta,
                on_reasoning=on_reasoning,
            )

        url = normalize_ollama_url(provider["base_url"])
        headers = {"Content-Type": "application/json"}
        if provider.get("api_key"):
            headers["Authorization"] = f"Bearer {provider['api_key']}"

        content_parts: list[str] = []
        reasoning_parts: list[str] = []
        tool_calls: list[ToolCallItem] = []
        input_tokens = 0
        output_tokens = 0

        async with httpx.AsyncClient(timeout=_streaming_timeout(), transport=transport) as client:
            async with client.stream("POST", url, headers=headers, json=payload) as resp:
                if resp.status_code >= 400:
                    err_body = (await resp.aread()).decode("utf-8", errors="replace")[:500]
                    hint = ollama_reachability_hint(provider["base_url"])
                    raise _build_upstream_error(
                        protocol="ollama",
                        status_code=resp.status_code,
                        headers=resp.headers,
                        body_text=err_body,
                        provider_name=str(provider.get("name") or ""),
                        hint=hint,
                    )

                async for line in resp.aiter_lines():
                    raw = line.strip()
                    if not raw:
                        continue
                    try:
                        chunk = json.loads(raw)
                    except json.JSONDecodeError:
                        continue

                    if chunk.get("error"):
                        hint = ollama_reachability_hint(provider["base_url"])
                        raise _build_upstream_error(
                            protocol="ollama",
                            status_code=500,
                            headers=resp.headers,
                            body_text=raw,
                            provider_name=str(provider.get("name") or ""),
                            hint=hint,
                        )

                    message = chunk.get("message") or {}
                    thinking_delta = message.get("thinking")
                    if thinking_delta:
                        reasoning_parts.append(thinking_delta)
                        if on_reasoning:
                            await on_reasoning(thinking_delta)

                    text_delta = message.get("content")
                    if text_delta:
                        content_parts.append(text_delta)
                        if on_delta:
                            await on_delta(text_delta)

                    parsed_tcs = _parse_ollama_tool_calls(message.get("tool_calls"), offset=len(tool_calls))
                    if parsed_tcs:
                        tool_calls.extend(parsed_tcs)
                        if on_tool_progress:
                            for tc in parsed_tcs:
                                b_len = len(json.dumps(tc.arguments, ensure_ascii=False).encode("utf-8"))
                                await on_tool_progress(tc.name, b_len)

                    if chunk.get("prompt_eval_count"):
                        input_tokens = max(input_tokens, int(chunk["prompt_eval_count"]))
                    if chunk.get("eval_count"):
                        output_tokens = max(output_tokens, int(chunk["eval_count"]))

        final_content = "".join(content_parts)
        final_reasoning = "".join(reasoning_parts)
        if input_tokens == 0:
            input_tokens = _estimate_payload_tokens(payload.get("messages") or [])
        if output_tokens == 0:
            output_tokens = estimate_tokens(final_content or final_reasoning)

        return LLMResponse(
            content=final_content,
            reasoning=final_reasoning,
            tool_calls=tool_calls,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            model=model,
            provider_id=provider["id"],
        )


ADAPTERS = {
    "openai": OpenAICompatibleAdapter(),
    "anthropic": AnthropicAdapter(),
    "ollama": OllamaAdapter(),
}


async def stream_turn(
    *,
    messages: list[dict[str, Any]],
    tools: list[ToolSpec] | None = None,
    tier: str = "strong",
    provider_id: str | None = None,
    provider_override: dict[str, Any] | None = None,
    on_delta: DeltaCallback | None = None,
    on_reasoning: ReasoningCallback | None = None,
    on_tool_progress: ToolProgressCallback | None = None,
    on_retry: RetryCallback | None = None,
    temperature: float = 0.4,
    tool_steps_delta: int = 0,
    transport: httpx.AsyncBaseTransport | None = None,
    skip_budget_check: bool = False,
    user_id: str | None = None,
    max_retries: int = LLM_RETRY_MAX_RETRIES,
    base_retry_delay: float = LLM_RETRY_BASE_DELAY,
    max_retry_wait: float = LLM_RETRY_MAX_TOTAL_WAIT,
) -> LLMResponse:
    uid = _resolve_uid(user_id)
    with config.user_scope(uid):
        if not skip_budget_check:
            check_daily_budget(user_id=uid)

        provider = provider_override if provider_override is not None else load_provider(provider_id, user_id=uid)
        is_shared_provider = bool(provider.get("is_shared"))
        if not skip_budget_check and is_shared_provider:
            check_user_quota(user_id=uid)

        protocol = provider["protocol"]
        if protocol not in ADAPTERS:
            raise RuntimeError(f"不支持的模型协议: {protocol}")
        if protocol in {"openai", "anthropic"} and not provider.get("api_key"):
            raise ProviderNotConfiguredError(
                f"模型服务商「{provider['name']}」尚未填写 API Key，请前往「系统设置」配置。"
            )
        if provider.get("api_key"):
            try:
                provider["api_key"].encode("ascii")
            except UnicodeEncodeError as exc:
                raise ProviderNotConfiguredError(
                    f"模型服务商「{provider['name']}」的 API Key 包含中文或非 ASCII 字符，请清空输入框后重新粘贴纯英文/数字密钥。"
                ) from exc

        model = provider["fast_model"] if tier == "fast" else provider["strong_model"]
        adapter = ADAPTERS[protocol]

        retries_allowed = max(0, int(max_retries))
        base_delay = max(0.5, float(base_retry_delay))
        total_budget = max(0.0, float(max_retry_wait))
        total_waited = 0.0
        retries_performed = 0
        response: LLMResponse | None = None

        allowed_tool_names = {t.name for t in tools} if tools else None

        while True:
            emitted_any_output = False
            stream_filter = TextToolCallStreamFilter(
                allowed_tool_names=allowed_tool_names,
                strip_only=(not tools),
            )

            async def _tracked_on_delta(chunk: str) -> None:
                nonlocal emitted_any_output
                if not chunk:
                    return
                if stream_filter is not None:
                    text_pieces, progress_events = stream_filter.feed(chunk)
                    for t_name, b_len in progress_events:
                        emitted_any_output = True
                        if on_tool_progress:
                            await on_tool_progress(t_name, b_len)
                    for piece in text_pieces:
                        if piece:
                            emitted_any_output = True
                            if on_delta:
                                await on_delta(piece)
                    return
                emitted_any_output = True
                if on_delta:
                    await on_delta(chunk)

            async def _tracked_on_reasoning(chunk: str) -> None:
                nonlocal emitted_any_output
                if chunk:
                    emitted_any_output = True
                if on_reasoning:
                    await on_reasoning(chunk)

            async def _tracked_on_tool_progress(tool_name: str, byte_count: int) -> None:
                nonlocal emitted_any_output
                emitted_any_output = True
                if on_tool_progress:
                    await on_tool_progress(tool_name, byte_count)

            adapter_kwargs: dict[str, Any] = {
                "provider": provider,
                "model": model,
                "messages": messages,
                "tools": tools,
                "on_delta": _tracked_on_delta,
                "on_reasoning": _tracked_on_reasoning,
                "on_tool_progress": _tracked_on_tool_progress,
                "temperature": temperature,
                "transport": transport,
            }
            if protocol == "ollama" and tier == "fast":
                adapter_kwargs["think"] = False

            try:
                response = await adapter.stream_turn(**adapter_kwargs)
                if stream_filter is not None:
                    flushed_texts, flushed_progress = stream_filter.flush()
                    for t_name, b_len in flushed_progress:
                        if on_tool_progress:
                            await on_tool_progress(t_name, b_len)
                    for piece in flushed_texts:
                        if piece and on_delta:
                            await on_delta(piece)
                break
            except LLMUpstreamError as exc:
                can_retry = (
                    exc.retryable
                    and not emitted_any_output
                    and retries_performed < retries_allowed
                )
                remaining_budget = total_budget - total_waited
                if can_retry and remaining_budget >= 0.5:
                    next_retry = retries_performed + 1
                    if exc.retry_after is not None and exc.retry_after > 0:
                        delay = min(max(exc.retry_after, 0.5), LLM_RETRY_MAX_SINGLE_DELAY)
                    else:
                        delay = min(base_delay * (2 ** (next_retry - 1)), LLM_RETRY_MAX_SINGLE_DELAY)
                    delay = min(delay, remaining_budget)
                    retries_performed = next_retry
                    total_waited += delay
                    logger.warning(
                        "Upstream LLM error (protocol=%s, model=%s, status=%s, code=%s); retrying %d/%d in %.1fs: %s",
                        protocol,
                        model,
                        exc.status_code,
                        exc.error_code,
                        retries_performed,
                        retries_allowed,
                        delay,
                        exc.raw_body[:200],
                    )
                    if on_retry:
                        wait_sec_label = max(1, int(round(delay)))
                        status_msg = (
                            f"模型繁忙，正在重试（第 {retries_performed}/{retries_allowed} 次，约 {wait_sec_label} 秒后）…"
                            if exc.status_code == 429 or "rate_limit" in exc.error_code.lower()
                            else f"模型服务繁忙，正在重试（第 {retries_performed}/{retries_allowed} 次，约 {wait_sec_label} 秒后）…"
                        )
                        await on_retry(retries_performed, retries_allowed, delay, status_msg)
                    await _async_sleep(delay)
                    continue

                if retries_performed > 0:
                    hint = ollama_reachability_hint(provider["base_url"]) if protocol == "ollama" else None
                    final_msg = _format_upstream_error_message(
                        status_code=exc.status_code,
                        error_code=exc.error_code,
                        error_message=exc.raw_body,
                        retries_performed=retries_performed,
                        hint=hint,
                    )
                    raise LLMUpstreamError(
                        final_msg,
                        status_code=exc.status_code,
                        retryable=exc.retryable,
                        retry_after=exc.retry_after,
                        provider_name=exc.provider_name,
                        protocol=exc.protocol,
                        error_code=exc.error_code,
                        raw_body=exc.raw_body,
                        retries_performed=retries_performed,
                    ) from exc
                raise
            except Exception as exc:
                if not _is_transient_httpx_error(exc):
                    raise
                can_retry = (not emitted_any_output) and retries_performed < retries_allowed
                remaining_budget = total_budget - total_waited
                if can_retry and remaining_budget >= 0.5:
                    next_retry = retries_performed + 1
                    delay = min(base_delay * (2 ** (next_retry - 1)), LLM_RETRY_MAX_SINGLE_DELAY, remaining_budget)
                    retries_performed = next_retry
                    total_waited += delay
                    logger.warning(
                        "Transient LLM transport error (protocol=%s, model=%s); retrying %d/%d in %.1fs: %s",
                        protocol,
                        model,
                        retries_performed,
                        retries_allowed,
                        delay,
                        exc,
                    )
                    if on_retry:
                        wait_sec_label = max(1, int(round(delay)))
                        await on_retry(
                            retries_performed,
                            retries_allowed,
                            delay,
                            f"模型连接波动，正在重试（第 {retries_performed}/{retries_allowed} 次，约 {wait_sec_label} 秒后）…",
                        )
                    await _async_sleep(delay)
                    continue

                hint = ollama_reachability_hint(provider["base_url"]) if protocol == "ollama" else None
                final_msg = _format_upstream_error_message(
                    status_code=None,
                    retries_performed=retries_performed,
                    hint=hint,
                    is_network_error=True,
                )
                raise LLMUpstreamError(
                    final_msg,
                    status_code=None,
                    retryable=True,
                    provider_name=str(provider.get("name") or ""),
                    protocol=protocol,
                    raw_body=str(exc)[:400],
                    retries_performed=retries_performed,
                ) from exc

        assert response is not None
        if response.content:
            if tools:
                cleaned_content, fallback_calls = extract_text_tool_calls(
                    response.content,
                    allowed_tool_names=allowed_tool_names,
                    existing_ids={tc.id for tc in response.tool_calls},
                )
                if fallback_calls:
                    logger.info(
                        "Recovered %d text-encoded tool call(s) from assistant content (model=%s, protocol=%s): %s",
                        len(fallback_calls),
                        model,
                        protocol,
                        [tc.name for tc in fallback_calls],
                    )
                    response.tool_calls = [*response.tool_calls, *fallback_calls]
                    response.content = cleaned_content
                elif cleaned_content != response.content:
                    response.content = cleaned_content
            else:
                cleaned_content = strip_leaked_dsml_markup(response.content)
                if cleaned_content != response.content:
                    response.content = cleaned_content

        record_token_usage(
            provider["id"],
            response.input_tokens,
            response.output_tokens,
            tool_steps=tool_steps_delta,
            user_id=uid,
        )
        record_usage_log(
            user_id=uid,
            provider_id=provider["id"],
            model=response.model or model,
            prompt_tokens=response.input_tokens,
            completion_tokens=response.output_tokens,
            cached_input_tokens=response.cached_input_tokens,
            is_shared=is_shared_provider,
            deduct_quota=is_shared_provider and not skip_budget_check,
        )
        return response


async def test_provider_connection(
    provider: dict[str, Any],
    transport: httpx.AsyncBaseTransport | None = None,
) -> dict[str, Any]:
    hint = ollama_reachability_hint(provider["base_url"]) if provider["protocol"] == "ollama" else None
    t0 = time.perf_counter()
    try:
        resp = await stream_turn(
            messages=[{"role": "user", "content": "请仅回复 OK"}],
            tier="fast",
            provider_override=provider,
            temperature=0.0,
            transport=transport,
            skip_budget_check=True,
            max_retries=1,
            max_retry_wait=6.0,
        )
        latency_ms = int((time.perf_counter() - t0) * 1000)
        return {
            "ok": True,
            "latency_ms": latency_ms,
            "model": resp.model,
            "reply_preview": (resp.content or "").strip()[:80],
            "hint": hint,
            "error_detail": None,
        }
    except Exception as exc:
        latency_ms = int((time.perf_counter() - t0) * 1000)
        return {
            "ok": False,
            "latency_ms": latency_ms,
            "model": provider.get("fast_model", ""),
            "reply_preview": "",
            "hint": hint,
            "error_detail": format_friendly_llm_error(exc),
        }
