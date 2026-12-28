from __future__ import annotations

import json
import sys
import types
from pathlib import Path
from typing import Any


def _import_llm_router():
    backend_dir = str(Path(__file__).resolve().parents[1])
    if backend_dir not in sys.path:
        sys.path.insert(0, backend_dir)
    try:
        from app.services import llm_router

        return llm_router
    except ModuleNotFoundError as exc:
        # Allow running as a standalone script in minimal stdlib-only environments
        # where optional runtime deps (httpx / fastapi / cryptography / jwt) are absent.
        if exc.name not in {"httpx", "fastapi", "cryptography", "jwt"}:
            raise

        if "httpx" not in sys.modules:
            httpx_stub = types.ModuleType("httpx")
            httpx_stub.AsyncBaseTransport = object  # type: ignore[attr-defined]
            httpx_stub.AsyncClient = object  # type: ignore[attr-defined]
            httpx_stub.Timeout = lambda *a, **kw: None  # type: ignore[attr-defined]
            sys.modules["httpx"] = httpx_stub

        if "app.services.security" not in sys.modules:
            sec_stub = types.ModuleType("app.services.security")
            sec_stub.decrypt_secret = lambda s: s  # type: ignore[attr-defined]
            sys.modules["app.services.security"] = sec_stub

        if "app.services.pc_bridge" not in sys.modules:
            sys.modules["app.services.pc_bridge"] = types.ModuleType("app.services.pc_bridge")

        from app.services import llm_router

        return llm_router


llm_router = _import_llm_router()
_normalize_tool_call = llm_router._normalize_tool_call
_messages_to_anthropic = llm_router._messages_to_anthropic
_messages_to_openai = llm_router._messages_to_openai
_build_ollama_chat_payload = llm_router._build_ollama_chat_payload


def test_messages_to_anthropic_openai_function_format():
    """OpenAI nested function format (as produced by scheduled_jobs / OpenAI logs) must convert cleanly."""
    messages: list[dict[str, Any]] = [
        {"role": "system", "content": "You are a helpful scheduler."},
        {"role": "user", "content": "Check today's AI news."},
        {
            "role": "assistant",
            "content": "Let me search.",
            "tool_calls": [
                {
                    "id": "call_oai_1",
                    "type": "function",
                    "function": {
                        "name": "web_search",
                        "arguments": '{"query": "DeepSeek V4", "limit": 5}',
                    },
                }
            ],
        },
        {
            "role": "tool",
            "tool_call_id": "call_oai_1",
            "name": "web_search",
            "content": '{"ok": true, "items": []}',
        },
    ]

    sys_prompt, converted = _messages_to_anthropic(messages, supports_vision=False)
    assert sys_prompt == "You are a helpful scheduler."
    assert len(converted) == 3

    assistant_msg = converted[1]
    assert assistant_msg["role"] == "assistant"
    blocks = assistant_msg["content"]
    assert blocks[0] == {"type": "text", "text": "Let me search."}
    assert blocks[1] == {
        "type": "tool_use",
        "id": "call_oai_1",
        "name": "web_search",
        "input": {"query": "DeepSeek V4", "limit": 5},
    }
    assert isinstance(blocks[1]["input"], dict)

    tool_msg = converted[2]
    assert tool_msg["role"] == "user"
    assert tool_msg["content"][0]["type"] == "tool_result"
    assert tool_msg["content"][0]["tool_use_id"] == "call_oai_1"


def test_messages_to_anthropic_flat_and_mixed_formats():
    """Flat dict/string arguments, Anthropic tool_use input, and OpenAI dict arguments all work."""
    messages: list[dict[str, Any]] = [
        {"role": "user", "content": "Run multiple tools"},
        {
            "role": "assistant",
            "content": "",
            "tool_calls": [
                {"id": "tc_flat", "name": "memory_search", "arguments": {"query": "复盘"}},
                {"id": "tc_str", "name": "web_fetch", "arguments": '{"url": "https://example.com"}'},
                {"id": "toolu_1", "type": "tool_use", "name": "save_artifact", "input": {"title": "报告"}},
                {
                    "id": "call_dict",
                    "type": "function",
                    "function": {"name": "read_artifact", "arguments": {"artifact_id": "art_1"}},
                },
            ],
        },
    ]

    _, converted = _messages_to_anthropic(messages, supports_vision=False)
    blocks = converted[1]["content"]
    assert blocks == [
        {"type": "tool_use", "id": "tc_flat", "name": "memory_search", "input": {"query": "复盘"}},
        {"type": "tool_use", "id": "tc_str", "name": "web_fetch", "input": {"url": "https://example.com"}},
        {"type": "tool_use", "id": "toolu_1", "name": "save_artifact", "input": {"title": "报告"}},
        {"type": "tool_use", "id": "call_dict", "name": "read_artifact", "input": {"artifact_id": "art_1"}},
    ]


def test_messages_to_anthropic_missing_fields_and_malformed():
    """Missing name/id, invalid JSON arguments, and non-dict entries must never raise."""
    messages: list[dict[str, Any]] = [
        {"role": "user", "content": "Edge cases"},
        # Mix of missing id, missing name, invalid json, and garbage entries
        {
            "role": "assistant",
            "content": "Trying tools",
            "tool_calls": [
                None,
                "invalid",
                {"id": "no_name_flat", "arguments": {"a": 1}},
                {"id": "no_name_oai", "type": "function", "function": {"arguments": "{}"}},
                {"id": "blank_name", "name": "   ", "arguments": {}},
                {"type": "function", "function": {"name": "web_search", "arguments": '{"q": "hi"}'}},
                {"name": "ping", "arguments": "not-json-at-all"},
                {"id": "tc_list", "name": "batch", "arguments": "[1, 2, 3]"},
            ],
        },
        # Assistant with empty content and ONLY invalid tool_calls -> should not emit empty content list
        {
            "role": "assistant",
            "content": "",
            "tool_calls": [{"id": "orphan_only"}],
        },
        # Assistant with text content and ONLY invalid tool_calls -> preserves text block
        {
            "role": "assistant",
            "content": "Fallback text",
            "tool_calls": [{}],
        },
    ]

    _, converted = _messages_to_anthropic(messages, supports_vision=False)
    assert len(converted) == 3  # user + 1st assistant + 3rd assistant (2nd empty assistant skipped)

    first_blocks = converted[1]["content"]
    assert first_blocks[0] == {"type": "text", "text": "Trying tools"}
    tool_blocks = [b for b in first_blocks if b["type"] == "tool_use"]
    assert len(tool_blocks) == 3

    assert tool_blocks[0]["name"] == "web_search"
    assert tool_blocks[0]["id"]  # placeholder assigned
    assert tool_blocks[0]["input"] == {"q": "hi"}

    assert tool_blocks[1]["name"] == "ping"
    assert tool_blocks[1]["id"]  # placeholder assigned
    assert tool_blocks[1]["input"] == {}

    assert tool_blocks[2]["name"] == "batch"
    assert tool_blocks[2]["id"] == "tc_list"
    assert tool_blocks[2]["input"] == {"value": [1, 2, 3]}

    third_blocks = converted[2]["content"]
    assert third_blocks == [{"type": "text", "text": "Fallback text"}]


def test_messages_to_openai_compat_and_missing_fields():
    """_messages_to_openai must also accept OpenAI nested format without KeyError or double-encoding."""
    messages: list[dict[str, Any]] = [
        {"role": "user", "content": "Search"},
        {
            "role": "assistant",
            "content": "",
            "tool_calls": [
                {
                    "id": "call_1",
                    "type": "function",
                    "function": {"name": "web_search", "arguments": '{"query": "AI"}'},
                },
                {"name": "memory_search", "arguments": {"query": "notes"}},
                {"id": "missing_name"},
            ],
        },
        {
            "role": "assistant",
            "content": "Only invalid calls",
            "tool_calls": [{}],
        },
    ]

    converted = _messages_to_openai(messages, supports_vision=False)
    assert len(converted) == 3

    tcs = converted[1]["tool_calls"]
    assert len(tcs) == 2
    assert tcs[0]["id"] == "call_1"
    assert tcs[0]["function"]["name"] == "web_search"
    # Must NOT double-encode arguments string
    assert json.loads(tcs[0]["function"]["arguments"]) == {"query": "AI"}

    assert tcs[1]["id"] != tcs[0]["id"]
    assert tcs[1]["id"].startswith("call_")
    assert tcs[1]["function"]["name"] == "memory_search"
    assert json.loads(tcs[1]["function"]["arguments"]) == {"query": "notes"}

    # All invalid tool_calls -> omit "tool_calls" key instead of emitting empty list
    assert "tool_calls" not in converted[2]
    assert converted[2]["content"] == "Only invalid calls"


def test_ollama_payload_compat_and_missing_fields():
    """_build_ollama_chat_payload must accept OpenAI nested format and parse string arguments to dict."""
    messages: list[dict[str, Any]] = [
        {"role": "user", "content": "Hi"},
        {
            "role": "assistant",
            "content": "",
            "tool_calls": [
                {
                    "id": "call_oai",
                    "type": "function",
                    "function": {"name": "web_search", "arguments": '{"query": "ollama"}'},
                },
                {"id": "flat_tc", "name": "ping", "arguments": {"n": 1}},
                {"id": "broken"},
            ],
        },
        {
            "role": "assistant",
            "content": "No valid tools",
            "tool_calls": [{}],
        },
    ]

    payload = _build_ollama_chat_payload("qwen3:8b", messages, tools=None, temperature=0.2)
    ollama_msgs = payload["messages"]
    assert len(ollama_msgs) == 3

    tcs = ollama_msgs[1]["tool_calls"]
    assert tcs == [
        {"function": {"name": "web_search", "arguments": {"query": "ollama"}}},
        {"function": {"name": "ping", "arguments": {"n": 1}}},
    ]
    assert "tool_calls" not in ollama_msgs[2]
    assert ollama_msgs[2]["content"] == "No valid tools"


def test_normalize_tool_call_edge_cases():
    assert _normalize_tool_call(None) is None
    assert _normalize_tool_call("str") is None
    assert _normalize_tool_call({}) is None
    assert _normalize_tool_call({"function": {"name": ""}}) is None

    norm = _normalize_tool_call({"function": {"name": "foo", "arguments": [1, 2]}}, fallback_idx=3)
    assert norm == {"id": "call_3", "name": "foo", "arguments": {"value": [1, 2]}}

    norm2 = _normalize_tool_call({"id": "x1", "name": "bar", "arguments": None})
    assert norm2 == {"id": "x1", "name": "bar", "arguments": {}}


if __name__ == "__main__":
    tests = [
        test_messages_to_anthropic_openai_function_format,
        test_messages_to_anthropic_flat_and_mixed_formats,
        test_messages_to_anthropic_missing_fields_and_malformed,
        test_messages_to_openai_compat_and_missing_fields,
        test_ollama_payload_compat_and_missing_fields,
        test_normalize_tool_call_edge_cases,
    ]
    for fn in tests:
        fn()
        print(f"PASS: {fn.__name__}")
    print(f"All {len(tests)} tests passed.")
