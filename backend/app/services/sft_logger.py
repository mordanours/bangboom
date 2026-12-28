from __future__ import annotations

import hashlib
import json
import logging
import re
import threading
from pathlib import Path
from typing import Any, Iterator

from app import config
from app.db.database import get_setting, new_id
from app.services.llm_router import ToolSpec

logger = logging.getLogger("mini-muse.sft")
_WRITE_LOCK = threading.Lock()

SCHEMA_VERSION = "mini-muse-sft-v1"

# Always scrubbed regardless of PII setting so credentials never land in training logs.
_SECRET_PATTERNS: list[tuple[re.Pattern[str], str]] = [
    (re.compile(r"(?i)\bBearer\s+[A-Za-z0-9._\-~+/=]{12,}"), "Bearer [REDACTED_TOKEN]"),
    (re.compile(r"\bsk-[A-Za-z0-9_\-]{16,}\b"), "[REDACTED_API_KEY]"),
    (re.compile(r"\bgh[pousr]_[A-Za-z0-9]{20,}\b"), "[REDACTED_GH_TOKEN]"),
    (re.compile(r"\bxox[baprs]-[A-Za-z0-9\-]{10,}\b"), "[REDACTED_SLACK_TOKEN]"),
    (
        re.compile(r"\beyJ[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{10,}\b"),
        "[REDACTED_JWT]",
    ),
    (
        re.compile(r"https://open\.feishu\.cn/open-apis/bot/v2/hook/[A-Za-z0-9_\-]+"),
        "https://open.feishu.cn/open-apis/bot/v2/hook/[REDACTED]",
    ),
    (
        re.compile(r"https://api\.day\.app/[A-Za-z0-9_\-]+"),
        "https://api.day.app/[REDACTED]",
    ),
]

# Optional PII scrubbing (enabled by default).
_PII_PATTERNS: list[tuple[re.Pattern[str], str]] = [
    (re.compile(r"\b[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}\b"), "[REDACTED_EMAIL]"),
    (re.compile(r"(?<!\d)1[3-9]\d{9}(?!\d)"), "[REDACTED_PHONE]"),
    (
        re.compile(r"(?<!\d)[1-9]\d{5}(?:19|20)\d{2}(?:0[1-9]|1[0-2])(?:0[1-9]|[12]\d|3[01])\d{3}[\dXx](?!\d)"),
        "[REDACTED_ID_CARD]",
    ),
]


def _parse_bool_setting(raw: str | None, fallback: bool) -> bool:
    if raw is None or not str(raw).strip():
        return fallback
    return str(raw).strip().lower() in {"1", "true", "yes", "on"}


def _resolve_uid(user_id: str | None = None) -> str:
    return config.validate_user_id(user_id) if user_id else config.get_current_user_id()


def get_sft_logs_dir(user_id: str | None = None) -> Path:
    uid = _resolve_uid(user_id)
    return config.get_user_paths(uid)["sft_dir"].resolve()


def is_sft_logging_enabled(user_id: str | None = None) -> bool:
    uid = _resolve_uid(user_id)
    raw = get_setting("sft_logging_enabled", "", user_id=uid)
    if raw.strip():
        return _parse_bool_setting(raw, config.SFT_LOGGING_ENABLED)
    return config.SFT_LOGGING_ENABLED


def is_sft_redact_pii_enabled(user_id: str | None = None) -> bool:
    uid = _resolve_uid(user_id)
    raw = get_setting("sft_redact_pii", "", user_id=uid)
    if raw.strip():
        return _parse_bool_setting(raw, config.SFT_REDACT_PII)
    return config.SFT_REDACT_PII


def redact_text(text: str, *, redact_pii: bool = True) -> str:
    if not text:
        return text
    out = text
    for pattern, repl in _SECRET_PATTERNS:
        out = pattern.sub(repl, out)
    if redact_pii:
        for pattern, repl in _PII_PATTERNS:
            out = pattern.sub(repl, out)
    return out


def redact_value(val: Any, *, redact_pii: bool = True) -> Any:
    if isinstance(val, str):
        return redact_text(val, redact_pii=redact_pii)
    if isinstance(val, list):
        return [redact_value(item, redact_pii=redact_pii) for item in val]
    if isinstance(val, dict):
        out: dict[str, Any] = {}
        for k, v in val.items():
            key_lower = str(k).lower()
            if key_lower == "data_b64" and isinstance(v, str) and v:
                out[k] = "[截图已省略：SFT 日志不保存图像数据]"
            elif key_lower in {"api_key", "secret", "password", "passcode", "access_token", "fernet_key"} and isinstance(
                v, str
            ) and v:
                out[k] = "[REDACTED_SECRET]"
            else:
                out[k] = redact_value(v, redact_pii=redact_pii)
        return out
    return val


def serialize_tools_openai(tools: list[ToolSpec] | None) -> list[dict[str, Any]]:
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


def serialize_messages_openai(
    messages: list[dict[str, Any]],
    *,
    redact_pii: bool = True,
) -> list[dict[str, Any]]:
    """Convert internal agent loop messages into canonical OpenAI tool-calling format."""
    call_id_to_name: dict[str, str] = {}
    out: list[dict[str, Any]] = []

    for msg in messages:
        role = str(msg.get("role") or "user")
        if role == "assistant":
            entry: dict[str, Any] = {
                "role": "assistant",
                "content": redact_text(str(msg.get("content") or ""), redact_pii=redact_pii),
            }
            reasoning = str(msg.get("reasoning_content") or msg.get("reasoning") or "").strip()
            if reasoning:
                entry["reasoning_content"] = redact_text(reasoning, redact_pii=redact_pii)

            raw_tcs = msg.get("tool_calls") or []
            if raw_tcs:
                norm_tcs: list[dict[str, Any]] = []
                for idx, tc in enumerate(raw_tcs):
                    if not isinstance(tc, dict):
                        continue
                    tc_id = str(tc.get("id") or f"call_{idx}")
                    fn = tc.get("function") if isinstance(tc.get("function"), dict) else tc
                    name = str(fn.get("name") or "").strip()
                    if not name:
                        continue
                    call_id_to_name[tc_id] = name
                    raw_args = fn.get("arguments", {})
                    if isinstance(raw_args, str):
                        try:
                            parsed_args = json.loads(raw_args)
                            cleaned_args = redact_value(parsed_args, redact_pii=redact_pii)
                            args_str = json.dumps(cleaned_args, ensure_ascii=False)
                        except json.JSONDecodeError:
                            args_str = redact_text(raw_args, redact_pii=redact_pii)
                    else:
                        cleaned_args = redact_value(raw_args, redact_pii=redact_pii)
                        args_str = json.dumps(cleaned_args, ensure_ascii=False)

                    norm_tcs.append(
                        {
                            "id": tc_id,
                            "type": "function",
                            "function": {
                                "name": name,
                                "arguments": args_str,
                            },
                        }
                    )
                if norm_tcs:
                    entry["tool_calls"] = norm_tcs
            out.append(entry)
        elif role == "tool":
            tc_id = str(msg.get("tool_call_id") or "")
            raw_content = str(msg.get("content") or "")
            try:
                parsed = json.loads(raw_content)
                content_str = json.dumps(redact_value(parsed, redact_pii=redact_pii), ensure_ascii=False)
            except json.JSONDecodeError:
                content_str = redact_text(raw_content, redact_pii=redact_pii)
            tool_entry: dict[str, Any] = {
                "role": "tool",
                "tool_call_id": tc_id,
                "content": content_str,
            }
            tool_name = str(msg.get("name") or call_id_to_name.get(tc_id) or "").strip()
            if tool_name:
                tool_entry["name"] = tool_name
            out.append(tool_entry)
        else:
            out.append(
                {
                    "role": role,
                    "content": redact_text(str(msg.get("content") or ""), redact_pii=redact_pii),
                }
            )

    return out


def record_sft_trajectory(
    *,
    task_id: str,
    space_id: str | None,
    provider_id: str,
    model: str,
    status: str,
    messages: list[dict[str, Any]],
    tools: list[ToolSpec] | None,
    input_tokens: int = 0,
    output_tokens: int = 0,
    error_text: str | None = None,
    force: bool = False,
    user_id: str | None = None,
) -> Path | None:
    """Append one standard SFT trajectory record under the active user's sft_dir."""
    uid = _resolve_uid(user_id)
    if not force and not is_sft_logging_enabled(user_id=uid):
        return None

    try:
        redact_pii = is_sft_redact_pii_enabled(user_id=uid)
        norm_messages = serialize_messages_openai(messages, redact_pii=redact_pii)
        tool_names: list[str] = []
        tool_call_count = 0
        for m in norm_messages:
            for tc in m.get("tool_calls") or []:
                tool_call_count += 1
                fn_name = (tc.get("function") or {}).get("name")
                if fn_name:
                    tool_names.append(str(fn_name))

        now_iso = config.now_cst_iso()
        day_str = config.now_cst().strftime("%Y-%m-%d")
        logs_dir = get_sft_logs_dir(user_id=uid)
        logs_dir.mkdir(parents=True, exist_ok=True)
        out_path = logs_dir / f"{day_str}.jsonl"

        record: dict[str, Any] = {
            "schema_version": SCHEMA_VERSION,
            "trajectory_id": new_id("trj"),
            "user_id": uid,
            "task_id": task_id,
            "recorded_at": now_iso,
            "space_id": space_id,
            "is_space_chat": bool(space_id),
            "provider_id": provider_id or "",
            "model": model or "",
            "status": status,
            "tool_call_count": tool_call_count,
            "tool_names": tool_names,
            "token_usage": {
                "input": int(input_tokens or 0),
                "output": int(output_tokens or 0),
            },
            "redacted_pii": redact_pii,
            "tools": serialize_tools_openai(tools),
            "messages": norm_messages,
        }
        if error_text:
            record["error_text"] = redact_text(error_text[:400], redact_pii=redact_pii)

        line = json.dumps(record, ensure_ascii=False) + "\n"
        with _WRITE_LOCK:
            with out_path.open("a", encoding="utf-8") as fh:
                fh.write(line)
        return out_path
    except Exception as exc:
        logger.warning("Failed to record SFT trajectory for task %s: %s", task_id, exc)
        return None


def iter_raw_trajectories(
    logs_dir: Path | None = None,
    user_id: str | None = None,
) -> Iterator[dict[str, Any]]:
    target_dir = logs_dir or get_sft_logs_dir(user_id=user_id)
    if not target_dir.exists() or not target_dir.is_dir():
        return
    for path in sorted(target_dir.glob("*.jsonl")):
        try:
            with path.open("r", encoding="utf-8") as fh:
                for raw_line in fh:
                    line = raw_line.strip()
                    if not line:
                        continue
                    try:
                        obj = json.loads(line)
                        if isinstance(obj, dict) and isinstance(obj.get("messages"), list):
                            yield obj
                    except json.JSONDecodeError:
                        continue
        except OSError:
            continue


def get_sft_stats(
    logs_dir: Path | None = None,
    user_id: str | None = None,
) -> dict[str, Any]:
    uid = _resolve_uid(user_id)
    target_dir = logs_dir or get_sft_logs_dir(user_id=uid)
    files = sorted(target_dir.glob("*.jsonl")) if target_dir.exists() else []
    total_bytes = sum(p.stat().st_size for p in files if p.is_file())
    total_records = 0
    succeeded_records = 0
    tool_records = 0
    models: dict[str, int] = {}
    tool_counts: dict[str, int] = {}

    for rec in iter_raw_trajectories(target_dir):
        total_records += 1
        if rec.get("status") == "succeeded":
            succeeded_records += 1
        if int(rec.get("tool_call_count") or 0) > 0:
            tool_records += 1
        m_name = str(rec.get("model") or "unknown")
        models[m_name] = models.get(m_name, 0) + 1
        for tn in rec.get("tool_names") or []:
            tool_counts[str(tn)] = tool_counts.get(str(tn), 0) + 1

    return {
        "enabled": is_sft_logging_enabled(user_id=uid),
        "redact_pii": is_sft_redact_pii_enabled(user_id=uid),
        "log_dir": str(target_dir),
        "file_count": len(files),
        "total_records": total_records,
        "succeeded_records": succeeded_records,
        "tool_records": tool_records,
        "total_bytes": total_bytes,
        "models": models,
        "tool_counts": tool_counts,
    }


def convert_to_openai_sft(
    record: dict[str, Any],
    *,
    include_reasoning: bool = False,
    include_metadata: bool = False,
) -> dict[str, Any]:
    messages: list[dict[str, Any]] = []
    for msg in record.get("messages") or []:
        if not isinstance(msg, dict):
            continue
        item = dict(msg)
        if not include_reasoning:
            item.pop("reasoning_content", None)
        messages.append(item)

    out: dict[str, Any] = {
        "messages": messages,
    }
    if record.get("tools"):
        out["tools"] = record["tools"]
    if include_metadata:
        out["metadata"] = {
            "trajectory_id": record.get("trajectory_id"),
            "task_id": record.get("task_id"),
            "recorded_at": record.get("recorded_at"),
            "model": record.get("model"),
            "status": record.get("status"),
            "tool_call_count": record.get("tool_call_count", 0),
        }
    return out


def convert_to_sharegpt_sft(
    record: dict[str, Any],
    *,
    include_reasoning: bool = False,
    include_metadata: bool = False,
) -> dict[str, Any]:
    """Convert one trajectory into LLaMA-Factory ShareGPT tool-calling format."""
    system_parts: list[str] = []
    conversations: list[dict[str, str]] = []

    for msg in record.get("messages") or []:
        if not isinstance(msg, dict):
            continue
        role = str(msg.get("role") or "")
        content = str(msg.get("content") or "")
        reasoning = str(msg.get("reasoning_content") or "").strip()

        if role == "system":
            if content.strip():
                system_parts.append(content)
        elif role == "user":
            conversations.append({"from": "human", "value": content})
        elif role == "assistant":
            tool_calls = msg.get("tool_calls") or []
            if include_reasoning and reasoning and not tool_calls:
                text_val = f"<think>\n{reasoning}\n</think>\n{content}".strip()
            else:
                text_val = content
            if text_val.strip() and tool_calls:
                conversations.append({"from": "gpt", "value": text_val})
            for tc in tool_calls:
                fn = tc.get("function") if isinstance(tc.get("function"), dict) else {}
                name = str(fn.get("name") or "").strip()
                raw_args = fn.get("arguments", "{}")
                try:
                    parsed_args = json.loads(raw_args) if isinstance(raw_args, str) else raw_args
                except json.JSONDecodeError:
                    parsed_args = {"raw": raw_args}
                conversations.append(
                    {
                        "from": "function_call",
                        "value": json.dumps({"name": name, "arguments": parsed_args}, ensure_ascii=False),
                    }
                )
            if not tool_calls:
                conversations.append({"from": "gpt", "value": text_val})
        elif role == "tool":
            conversations.append({"from": "observation", "value": content})

    out: dict[str, Any] = {
        "conversations": conversations,
    }
    if system_parts:
        out["system"] = "\n\n".join(system_parts)
    if record.get("tools"):
        out["tools"] = json.dumps(record["tools"], ensure_ascii=False)
    if include_metadata:
        out["metadata"] = {
            "trajectory_id": record.get("trajectory_id"),
            "task_id": record.get("task_id"),
            "recorded_at": record.get("recorded_at"),
            "model": record.get("model"),
            "status": record.get("status"),
            "tool_call_count": record.get("tool_call_count", 0),
        }
    return out


def _trajectory_fingerprint(record: dict[str, Any]) -> str:
    payload = json.dumps(record.get("messages") or [], ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def export_sft_records(
    *,
    logs_dir: Path | None = None,
    fmt: str = "openai",
    only_succeeded: bool = True,
    only_with_tools: bool = False,
    min_tool_calls: int = 0,
    include_models: set[str] | None = None,
    exclude_models: set[str] | None = None,
    include_reasoning: bool = False,
    include_metadata: bool = False,
    dedup: bool = True,
    user_id: str | None = None,
) -> list[dict[str, Any]]:
    norm_fmt = (fmt or "openai").strip().lower()
    if norm_fmt not in {"openai", "sharegpt"}:
        raise ValueError(f"不支持的导出格式: {fmt}（可选 openai / sharegpt）")

    seen: set[str] = set()
    exported: list[dict[str, Any]] = []

    for rec in iter_raw_trajectories(logs_dir, user_id=user_id):
        if only_succeeded and rec.get("status") != "succeeded":
            continue
        tc_count = int(rec.get("tool_call_count") or 0)
        if only_with_tools and tc_count <= 0:
            continue
        if min_tool_calls > 0 and tc_count < min_tool_calls:
            continue
        model_name = str(rec.get("model") or "")
        if include_models and model_name not in include_models:
            continue
        if exclude_models and model_name in exclude_models:
            continue
        if dedup:
            fp = _trajectory_fingerprint(rec)
            if fp in seen:
                continue
            seen.add(fp)

        if norm_fmt == "sharegpt":
            exported.append(
                convert_to_sharegpt_sft(
                    rec,
                    include_reasoning=include_reasoning,
                    include_metadata=include_metadata,
                )
            )
        else:
            exported.append(
                convert_to_openai_sft(
                    rec,
                    include_reasoning=include_reasoning,
                    include_metadata=include_metadata,
                )
            )

    return exported
