from __future__ import annotations

import base64
import copy
import json
import struct
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient

from app import config
from app.db.database import get_conn, init_db
from app.main import app
from app.services import llm_router, security


def _make_jpeg_b64(extra_bytes: int = 0) -> str:
    sof0_payload = struct.pack(">BHHBBBB", 8, 360, 640, 1, 1, 0x11, 0)
    sof0_seg = b"\xff\xc0" + struct.pack(">H", len(sof0_payload) + 2) + sof0_payload
    raw = b"\xff\xd8" + sof0_seg + (b"\x00" * extra_bytes) + b"\xff\xd9"
    return base64.b64encode(raw).decode("ascii")


def _make_snapshot_content(
    *,
    url: str = "https://shop.example.com/item/42",
    title: str = "商品详情页",
    text: str = "无线鼠标 价格 199 元",
    data_b64: str | None = None,
    mime: str = "image/jpeg",
    screenshot_skipped_reason: str | None = None,
) -> str:
    payload: dict[str, Any] = {
        "ok": True,
        "url": url,
        "title": title,
        "text": text,
        "elements": [{"ref": "e1", "tag": "button", "role": "button", "label": "加入购物车"}],
        "needs_human_takeover": False,
        "takeover_active": False,
        "matched_skills": [{"name": "generic-ecommerce-compare", "description": "电商比价"}],
    }
    if data_b64 is not None:
        payload["screenshot"] = {
            "mime": mime,
            "data_b64": data_b64,
            "bytes": len(base64.b64decode(data_b64)) if _is_valid_b64(data_b64) else len(data_b64),
            "width": 640,
            "height": 360,
        }
    if screenshot_skipped_reason is not None:
        payload["screenshot_skipped_reason"] = screenshot_skipped_reason
    return json.dumps(payload, ensure_ascii=False)


def _is_valid_b64(val: str) -> bool:
    try:
        base64.b64decode(val, validate=True)
        return True
    except Exception:
        return False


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
    monkeypatch.setenv("ADMIN_PASSWORD", "c2-multimodal-pw")
    monkeypatch.setenv("JWT_SECRET", "c2-multimodal-jwt-secret-key-1234567890")
    monkeypatch.setenv("FERNET_KEY", "c2-multimodal-fernet-passphrase")
    security.reset_rate_limiter()
    init_db()
    return data_dir


# ---------------------------------------------------------------------------
# 1. Pure vision capability detection tests
# ---------------------------------------------------------------------------


def test_supports_vision_input_explicit_override_and_conservative_heuristics():
    # Explicit provider overrides always take priority
    assert llm_router.supports_vision_input({"protocol": "openai", "supports_vision": True}, "unknown-text-model") is True
    assert llm_router.supports_vision_input({"protocol": "openai", "supports_vision": 1}, "deepseek-chat") is True
    assert llm_router.supports_vision_input({"protocol": "openai", "supports_vision": "true"}, "custom-vlm") is True
    assert llm_router.supports_vision_input({"protocol": "anthropic", "supports_vision": False}, "claude-sonnet-4-20250514") is False
    assert llm_router.supports_vision_input({"protocol": "anthropic", "supports_vision": 0}, "claude-3-5-haiku-latest") is False
    assert llm_router.supports_vision_input({"protocol": "ollama", "supports_vision": "false"}, "qwen2.5vl:7b") is False
    assert llm_router.supports_vision_input({"protocol": "ollama", "supports_vision": "auto"}, "qwen2.5vl:7b") is True

    # Anthropic protocol
    ant = {"protocol": "anthropic", "supports_vision": None}
    assert llm_router.supports_vision_input(ant, "claude-sonnet-4-20250514") is True
    assert llm_router.supports_vision_input(ant, "claude-3-5-haiku-latest") is True
    assert llm_router.supports_vision_input(ant, "claude-3-opus-20240229") is True
    assert llm_router.supports_vision_input(ant, "claude-2.1") is False
    assert llm_router.supports_vision_input(ant, "claude-instant-1.2") is False
    assert llm_router.supports_vision_input(ant, "deepseek-chat") is False

    # OpenAI compatible protocol (fail-closed for DeepSeek text & unknown models)
    oai = {"protocol": "openai"}
    assert llm_router.supports_vision_input(oai, "gpt-4o") is True
    assert llm_router.supports_vision_input(oai, "gpt-4o-mini") is True
    assert llm_router.supports_vision_input(oai, "openai/gpt-4.1-mini") is True
    assert llm_router.supports_vision_input(oai, "gpt-5") is True
    assert llm_router.supports_vision_input(oai, "o4-mini") is True
    assert llm_router.supports_vision_input(oai, "anthropic/claude-3.5-sonnet") is True
    assert llm_router.supports_vision_input(oai, "google/gemini-2.5-pro") is True
    assert llm_router.supports_vision_input(oai, "qwen2.5-vl-72b-instruct") is True
    assert llm_router.supports_vision_input(oai, "glm-4v-plus") is True
    assert llm_router.supports_vision_input(oai, "deepseek-vl2") is True

    assert llm_router.supports_vision_input(oai, "deepseek-chat") is False
    assert llm_router.supports_vision_input(oai, "deepseek-reasoner") is False
    assert llm_router.supports_vision_input(oai, "deepseek-v4-pro") is False
    assert llm_router.supports_vision_input(oai, "deepseek-flash") is False
    assert llm_router.supports_vision_input(oai, "gpt-3.5-turbo") is False
    assert llm_router.supports_vision_input(oai, "o1-mini") is False
    assert llm_router.supports_vision_input(oai, "o3-mini") is False
    assert llm_router.supports_vision_input(oai, "gpt-4o-audio-preview") is False
    assert llm_router.supports_vision_input(oai, "qwen-max") is False
    assert llm_router.supports_vision_input(oai, "some-unknown-enterprise-model") is False

    # Ollama protocol (very conservative: default qwen3.5:4b / text models degrade safely)
    ol = {"protocol": "ollama"}
    assert llm_router.supports_vision_input(ol, "qwen3.5:4b") is False
    assert llm_router.supports_vision_input(ol, "qwen2.5:7b") is False
    assert llm_router.supports_vision_input(ol, "qwen2.5-coder:7b") is False
    assert llm_router.supports_vision_input(ol, "deepseek-r1:8b") is False
    assert llm_router.supports_vision_input(ol, "gemma3:1b") is False

    assert llm_router.supports_vision_input(ol, "qwen2.5vl:7b") is True
    assert llm_router.supports_vision_input(ol, "qwen2.5-vl:7b") is True
    assert llm_router.supports_vision_input(ol, "llama3.2-vision:11b") is True
    assert llm_router.supports_vision_input(ol, "llava:7b") is True
    assert llm_router.supports_vision_input(ol, "gemma3:4b") is True

    # Edge cases: empty model or unknown protocol -> False
    assert llm_router.supports_vision_input(oai, "") is False
    assert llm_router.supports_vision_input({"protocol": "unknown"}, "gpt-4o") is False


# ---------------------------------------------------------------------------
# 2. Anthropic multimodal tool_result assembly
# ---------------------------------------------------------------------------


def test_anthropic_tool_result_multimodal_blocks():
    b64 = _make_jpeg_b64()
    messages = [
        {"role": "system", "content": "sys"},
        {"role": "user", "content": "帮我看下当前商品页"},
        {
            "role": "assistant",
            "content": "",
            "tool_calls": [{"id": "toolu_snap1", "name": "pc_browser_snapshot", "arguments": {"include_screenshot": True}}],
        },
        {"role": "tool", "tool_call_id": "toolu_snap1", "content": _make_snapshot_content(data_b64=b64)},
    ]

    sys_prompt, ant_msgs = llm_router._messages_to_anthropic(messages, supports_vision=True)
    assert sys_prompt == "sys"
    assert ant_msgs[-1]["role"] == "user"
    tool_result = ant_msgs[-1]["content"][0]
    assert tool_result["type"] == "tool_result"
    assert tool_result["tool_use_id"] == "toolu_snap1"
    assert isinstance(tool_result["content"], list)
    assert len(tool_result["content"]) == 2

    text_block, img_block = tool_result["content"]
    assert text_block["type"] == "text"
    assert b64 not in text_block["text"]
    assert "data_b64" not in text_block["text"]
    parsed_text = json.loads(text_block["text"])
    assert parsed_text["url"] == "https://shop.example.com/item/42"
    assert parsed_text["screenshot"]["attached_as_image"] is True
    assert "data_b64" not in parsed_text["screenshot"]

    assert img_block == {
        "type": "image",
        "source": {
            "type": "base64",
            "media_type": "image/jpeg",
            "data": b64,
        },
    }


# ---------------------------------------------------------------------------
# 3. OpenAI multimodal user-message assembly & tool_calls/tool pairing order
# ---------------------------------------------------------------------------


def test_openai_multimodal_user_message_order_after_all_tool_messages():
    b64 = _make_jpeg_b64()
    messages = [
        {"role": "user", "content": "同时看网页和状态"},
        {
            "role": "assistant",
            "content": "",
            "tool_calls": [
                {"id": "call_snap", "name": "pc_browser_snapshot", "arguments": {"include_screenshot": True}},
                {"id": "call_status", "name": "pc_browser_status", "arguments": {}},
            ],
        },
        {"role": "tool", "tool_call_id": "call_snap", "content": _make_snapshot_content(data_b64=b64)},
        {"role": "tool", "tool_call_id": "call_status", "content": json.dumps({"ok": True, "takeover_active": False})},
    ]

    oai_msgs = llm_router._messages_to_openai(messages, supports_vision=True)
    # Order MUST be: user -> assistant(tool_calls) -> tool(call_snap) -> tool(call_status) -> user([text, image_url])
    assert [m["role"] for m in oai_msgs] == ["user", "assistant", "tool", "tool", "user"]
    assert oai_msgs[2]["tool_call_id"] == "call_snap"
    assert "data_b64" not in oai_msgs[2]["content"]
    assert b64 not in oai_msgs[2]["content"]
    assert json.loads(oai_msgs[2]["content"])["screenshot"]["attached_as_image"] is True

    assert oai_msgs[3]["tool_call_id"] == "call_status"
    assert oai_msgs[3]["content"] == json.dumps({"ok": True, "takeover_active": False})

    img_user = oai_msgs[4]
    assert img_user["role"] == "user"
    assert isinstance(img_user["content"], list)
    assert len(img_user["content"]) == 2
    assert img_user["content"][0]["type"] == "text"
    assert "call_snap" in img_user["content"][0]["text"]
    assert img_user["content"][1] == {
        "type": "image_url",
        "image_url": {"url": f"data:image/jpeg;base64,{b64}"},
    }


# ---------------------------------------------------------------------------
# 4. Ollama native images=[base64,...] assembly & non-vision degradation
# ---------------------------------------------------------------------------


def test_ollama_native_images_when_vision_enabled_and_degrades_when_disabled():
    b64 = _make_jpeg_b64()
    messages = [
        {"role": "user", "content": "看下页面"},
        {
            "role": "assistant",
            "content": "",
            "tool_calls": [
                {"id": "call_1", "name": "pc_browser_snapshot", "arguments": {"include_screenshot": True}},
                {"id": "call_2", "name": "pc_browser_status", "arguments": {}},
            ],
        },
        {"role": "tool", "tool_call_id": "call_1", "content": _make_snapshot_content(data_b64=b64)},
        {"role": "tool", "tool_call_id": "call_2", "content": '{"ok": true}'},
    ]

    # Vision enabled -> native Ollama message.images=[raw_b64] placed in user message after all tool messages
    payload_vis = llm_router._build_ollama_chat_payload(
        "qwen2.5vl:7b", messages, None, 0.2, supports_vision=True
    )
    ol_msgs = payload_vis["messages"]
    assert [m["role"] for m in ol_msgs] == ["user", "assistant", "tool", "tool", "user"]
    assert "data_b64" not in ol_msgs[2]["content"]
    assert ol_msgs[4]["images"] == [b64]
    assert not ol_msgs[4]["images"][0].startswith("data:")

    # Vision disabled (default) -> NO extra user message, NO images field, text notes omission
    payload_text = llm_router._build_ollama_chat_payload(
        "qwen3.5:4b", messages, None, 0.2, supports_vision=False
    )
    ol_msgs_text = payload_text["messages"]
    assert [m["role"] for m in ol_msgs_text] == ["user", "assistant", "tool", "tool"]
    assert "data_b64" not in ol_msgs_text[2]["content"]
    assert llm_router.SCREENSHOT_OMITTED_UNSUPPORTED_VISION in ol_msgs_text[2]["content"]
    assert all("images" not in m for m in ol_msgs_text)


# ---------------------------------------------------------------------------
# 5. Capability degradation across all 3 protocols + end-to-end stream_turn
# ---------------------------------------------------------------------------


async def test_stream_turn_end_to_end_multimodal_and_degradation(isolated_env):
    b64 = _make_jpeg_b64()
    messages = [
        {"role": "user", "content": "分析页面"},
        {
            "role": "assistant",
            "content": "",
            "tool_calls": [{"id": "tc_1", "name": "pc_browser_snapshot", "arguments": {"include_screenshot": True}}],
        },
        {"role": "tool", "tool_call_id": "tc_1", "content": _make_snapshot_content(data_b64=b64)},
    ]

    # A. Anthropic Claude -> attaches image block
    ant_bodies: list[dict[str, Any]] = []

    def ant_handler(request: httpx.Request) -> httpx.Response:
        ant_bodies.append(json.loads(request.content.decode("utf-8")))
        sse = "\n".join(
            [
                'data: {"type":"message_start","message":{"usage":{"input_tokens":0}}}',
                'data: {"type":"content_block_delta","index":0,"delta":{"type":"text_delta","text":"看到商品页"}}',
                'data: {"type":"message_delta","usage":{"output_tokens":10}}',
                "",
            ]
        )
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=sse.encode("utf-8"))

    res_ant = await llm_router.stream_turn(
        messages=messages,
        provider_override={
            "id": "prov_claude",
            "name": "Claude",
            "protocol": "anthropic",
            "base_url": "https://api.anthropic.com",
            "api_key": "sk-ant-test",
            "fast_model": "claude-3-5-haiku-latest",
            "strong_model": "claude-sonnet-4-20250514",
        },
        transport=httpx.MockTransport(ant_handler),
    )
    assert res_ant.content == "看到商品页"
    ant_tr = ant_bodies[0]["messages"][-1]["content"][0]
    assert ant_tr["content"][1]["type"] == "image"
    assert ant_tr["content"][1]["source"]["data"] == b64
    # Fallback input_tokens should not blow up even when server reports 0
    assert 1000 <= res_ant.input_tokens < 5000

    # B. OpenAI DeepSeek (text-only) -> degrades cleanly with Chinese note & no image_url
    ds_bodies: list[dict[str, Any]] = []

    def oai_handler_factory(bucket: list[dict[str, Any]]):
        def _handler(request: httpx.Request) -> httpx.Response:
            bucket.append(json.loads(request.content.decode("utf-8")))
            sse = 'data: {"choices":[{"delta":{"content":"已根据DOM分析"}}]}\ndata: [DONE]\n'
            return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=sse.encode("utf-8"))
        return _handler

    await llm_router.stream_turn(
        messages=messages,
        provider_override={
            "id": "prov_deepseek",
            "name": "DeepSeek",
            "protocol": "openai",
            "base_url": "https://api.deepseek.com/v1",
            "api_key": "sk-ds-test",
            "fast_model": "deepseek-flash",
            "strong_model": "deepseek-v4-pro",
        },
        transport=httpx.MockTransport(oai_handler_factory(ds_bodies)),
    )
    assert [m["role"] for m in ds_bodies[0]["messages"]] == ["user", "assistant", "tool"]
    tool_content_ds = ds_bodies[0]["messages"][-1]["content"]
    assert b64 not in tool_content_ds
    assert "截图已省略（当前模型不支持图像输入）" in tool_content_ds

    # C. OpenAI GPT-4o -> attaches image_url in follow-up user message
    gpt_bodies: list[dict[str, Any]] = []
    await llm_router.stream_turn(
        messages=messages,
        provider_override={
            "id": "prov_gpt4o",
            "name": "OpenAI",
            "protocol": "openai",
            "base_url": "https://api.openai.com/v1",
            "api_key": "sk-oai-test",
            "fast_model": "gpt-4o-mini",
            "strong_model": "gpt-4o",
        },
        transport=httpx.MockTransport(oai_handler_factory(gpt_bodies)),
    )
    assert [m["role"] for m in gpt_bodies[0]["messages"]] == ["user", "assistant", "tool", "user"]
    assert gpt_bodies[0]["messages"][-1]["content"][1]["image_url"]["url"] == f"data:image/jpeg;base64,{b64}"

    # D. Ollama: default qwen3.5:4b degrades, while qwen2.5vl:7b attaches images
    ol_bodies: list[dict[str, Any]] = []

    def ol_handler(request: httpx.Request) -> httpx.Response:
        ol_bodies.append(json.loads(request.content.decode("utf-8")))
        return httpx.Response(200, content=(json.dumps({"message": {"role": "assistant", "content": "OK"}, "done": True}) + "\n").encode("utf-8"))

    await llm_router.stream_turn(
        messages=messages,
        provider_override={
            "id": "prov_ollama",
            "name": "Ollama Text",
            "protocol": "ollama",
            "base_url": "http://127.0.0.1:11434",
            "api_key": "",
            "fast_model": "qwen3.5:4b",
            "strong_model": "qwen3.5:4b",
        },
        transport=httpx.MockTransport(ol_handler),
    )
    assert [m["role"] for m in ol_bodies[-1]["messages"]] == ["user", "assistant", "tool"]
    assert "截图已省略（当前模型不支持图像输入）" in ol_bodies[-1]["messages"][-1]["content"]

    await llm_router.stream_turn(
        messages=messages,
        provider_override={
            "id": "prov_ollama_vl",
            "name": "Ollama VL",
            "protocol": "ollama",
            "base_url": "http://127.0.0.1:11434",
            "api_key": "",
            "fast_model": "qwen2.5vl:7b",
            "strong_model": "qwen2.5vl:7b",
        },
        transport=httpx.MockTransport(ol_handler),
    )
    assert [m["role"] for m in ol_bodies[-1]["messages"]] == ["user", "assistant", "tool", "user"]
    assert ol_bodies[-1]["messages"][-1]["images"] == [b64]


# ---------------------------------------------------------------------------
# 6. Historical turn degradation, idempotency, and non-mutation
# ---------------------------------------------------------------------------


def test_history_screenshots_replaced_with_placeholder_and_idempotent():
    b64_old = _make_jpeg_b64(extra_bytes=16)
    b64_new = _make_jpeg_b64(extra_bytes=32)

    messages = [
        {"role": "user", "content": "打开首页并点进去看商品"},
        {
            "role": "assistant",
            "content": "先抓首页",
            "tool_calls": [{"id": "tc_old", "name": "pc_browser_snapshot", "arguments": {"include_screenshot": True}}],
        },
        {"role": "tool", "tool_call_id": "tc_old", "content": _make_snapshot_content(url="https://shop.example.com/", title="首页", data_b64=b64_old)},
        {
            "role": "assistant",
            "content": "再抓详情页",
            "tool_calls": [{"id": "tc_new", "name": "pc_browser_snapshot", "arguments": {"include_screenshot": True}}],
        },
        {"role": "tool", "tool_call_id": "tc_new", "content": _make_snapshot_content(url="https://shop.example.com/item/1", title="详情", data_b64=b64_new)},
    ]
    original_snapshot = copy.deepcopy(messages)

    # Anthropic: old tool_result degraded to string placeholder; new tool_result keeps image block
    _, ant1 = llm_router._messages_to_anthropic(messages, supports_vision=True)
    _, ant2 = llm_router._messages_to_anthropic(messages, supports_vision=True)
    assert ant1 == ant2  # Repeated assembly is completely deterministic
    assert messages == original_snapshot  # Input messages are never mutated

    old_ant_tr = ant1[2]["content"][0]
    new_ant_tr = ant1[4]["content"][0]
    assert isinstance(old_ant_tr["content"], str)
    assert b64_old not in old_ant_tr["content"]
    assert llm_router.SCREENSHOT_OMITTED_HISTORY in old_ant_tr["content"]
    assert isinstance(new_ant_tr["content"], list)
    assert new_ant_tr["content"][1]["source"]["data"] == b64_new

    # OpenAI: NO synthetic user message wedged after old tool; ONLY one user image message at the end
    oai1 = llm_router._messages_to_openai(messages, supports_vision=True)
    oai2 = llm_router._messages_to_openai(messages, supports_vision=True)
    assert oai1 == oai2
    assert [m["role"] for m in oai1] == ["user", "assistant", "tool", "assistant", "tool", "user"]
    assert llm_router.SCREENSHOT_OMITTED_HISTORY in oai1[2]["content"]
    assert b64_old not in oai1[2]["content"]
    assert oai1[5]["content"][1]["image_url"]["url"] == f"data:image/jpeg;base64,{b64_new}"

    # Scenario B: latest tool round has NO screenshot (e.g. pc_browser_act) -> older screenshot is NOT kept
    messages_after_act = [
        *messages[:3],
        {"role": "assistant", "content": "点击按钮", "tool_calls": [{"id": "tc_act", "name": "pc_browser_act", "arguments": {"action": "click", "ref": "e1"}}]},
        {"role": "tool", "tool_call_id": "tc_act", "content": '{"ok": true}'},
    ]
    oai_act = llm_router._messages_to_openai(messages_after_act, supports_vision=True)
    assert [m["role"] for m in oai_act] == ["user", "assistant", "tool", "assistant", "tool"]
    assert llm_router.SCREENSHOT_OMITTED_HISTORY in oai_act[2]["content"]
    assert b64_old not in json.dumps(oai_act, ensure_ascii=False)

    # Scenario C: assistant already replied and user asked next question -> old screenshot is degraded
    messages_next_turn = [
        *messages[:3],
        {"role": "assistant", "content": "我看到首页了。"},
        {"role": "user", "content": "帮我记一下价格"},
    ]
    oai_next = llm_router._messages_to_openai(messages_next_turn, supports_vision=True)
    assert [m["role"] for m in oai_next] == ["user", "assistant", "tool", "assistant", "user"]
    assert llm_router.SCREENSHOT_OMITTED_HISTORY in oai_next[2]["content"]
    assert b64_old not in json.dumps(oai_next, ensure_ascii=False)


# ---------------------------------------------------------------------------
# 7. Per-request count limit (N=2) & single-image 600KB base64 size limit
# ---------------------------------------------------------------------------


def test_max_images_per_request_keeps_newest_and_degrades_oldest():
    assert llm_router.MAX_SCREENSHOTS_PER_REQUEST == 2
    b1 = _make_jpeg_b64(extra_bytes=10)
    b2 = _make_jpeg_b64(extra_bytes=20)
    b3 = _make_jpeg_b64(extra_bytes=30)

    messages = [
        {"role": "user", "content": "对比三个页面"},
        {
            "role": "assistant",
            "content": "",
            "tool_calls": [
                {"id": "tc_1", "name": "pc_browser_snapshot", "arguments": {"include_screenshot": True}},
                {"id": "tc_2", "name": "pc_browser_snapshot", "arguments": {"include_screenshot": True}},
                {"id": "tc_3", "name": "pc_browser_snapshot", "arguments": {"include_screenshot": True}},
            ],
        },
        {"role": "tool", "tool_call_id": "tc_1", "content": _make_snapshot_content(title="页1", data_b64=b1)},
        {"role": "tool", "tool_call_id": "tc_2", "content": _make_snapshot_content(title="页2", data_b64=b2)},
        {"role": "tool", "tool_call_id": "tc_3", "content": _make_snapshot_content(title="页3", data_b64=b3)},
    ]

    # Anthropic
    _, ant = llm_router._messages_to_anthropic(messages, supports_vision=True)
    tr1, tr2, tr3 = ant[-1]["content"]
    assert isinstance(tr1["content"], str)
    assert llm_router.SCREENSHOT_OMITTED_COUNT_LIMIT in tr1["content"]
    assert b1 not in tr1["content"]
    assert isinstance(tr2["content"], list) and tr2["content"][1]["source"]["data"] == b2
    assert isinstance(tr3["content"], list) and tr3["content"][1]["source"]["data"] == b3

    # OpenAI
    oai = llm_router._messages_to_openai(messages, supports_vision=True)
    assert [m["role"] for m in oai] == ["user", "assistant", "tool", "tool", "tool", "user"]
    assert llm_router.SCREENSHOT_OMITTED_COUNT_LIMIT in oai[2]["content"]
    img_blocks = [b for b in oai[5]["content"] if b.get("type") == "image_url"]
    assert [b["image_url"]["url"] for b in img_blocks] == [
        f"data:image/jpeg;base64,{b2}",
        f"data:image/jpeg;base64,{b3}",
    ]

    # Ollama
    ol = llm_router._build_ollama_chat_payload("qwen2.5vl:7b", messages, None, 0.2, supports_vision=True)["messages"]
    assert [m["role"] for m in ol] == ["user", "assistant", "tool", "tool", "tool", "user"]
    assert llm_router.SCREENSHOT_OMITTED_COUNT_LIMIT in ol[2]["content"]
    assert ol[5]["images"] == [b2, b3]


def test_single_image_base64_size_limit_aligned_with_600kb():
    assert llm_router.MAX_SCREENSHOT_BYTES == 600 * 1024
    assert llm_router.MAX_SCREENSHOT_B64_CHARS == 819_200

    # Exact 600KB raw bytes -> 819,200 base64 chars -> ALLOWED
    exact_600kb_b64 = base64.b64encode(b"\xff\xd8" + (b"\x00" * (600 * 1024 - 4)) + b"\xff\xd9").decode("ascii")
    assert len(exact_600kb_b64) == llm_router.MAX_SCREENSHOT_B64_CHARS

    # 600KB + 1 byte -> 819,204 base64 chars -> REJECTED & degraded
    over_600kb_b64 = base64.b64encode(b"\xff\xd8" + (b"\x00" * (600 * 1024 - 3)) + b"\xff\xd9").decode("ascii")
    assert len(over_600kb_b64) > llm_router.MAX_SCREENSHOT_B64_CHARS

    msg_ok = [
        {"role": "assistant", "content": "", "tool_calls": [{"id": "tc_ok", "name": "pc_browser_snapshot", "arguments": {}}]},
        {"role": "tool", "tool_call_id": "tc_ok", "content": _make_snapshot_content(data_b64=exact_600kb_b64)},
    ]
    _, ant_ok = llm_router._messages_to_anthropic(msg_ok, supports_vision=True)
    assert isinstance(ant_ok[-1]["content"][0]["content"], list)
    assert ant_ok[-1]["content"][0]["content"][1]["source"]["data"] == exact_600kb_b64

    msg_over = [
        {"role": "assistant", "content": "", "tool_calls": [{"id": "tc_over", "name": "pc_browser_snapshot", "arguments": {}}]},
        {"role": "tool", "tool_call_id": "tc_over", "content": _make_snapshot_content(data_b64=over_600kb_b64)},
    ]
    _, ant_over = llm_router._messages_to_anthropic(msg_over, supports_vision=True)
    tr_over = ant_over[-1]["content"][0]
    assert isinstance(tr_over["content"], str)
    assert llm_router.SCREENSHOT_OMITTED_SIZE_LIMIT in tr_over["content"]
    assert "data_b64" not in tr_over["content"]
    assert len(tr_over["content"]) < 2000

    oai_over = llm_router._messages_to_openai(msg_over, supports_vision=True)
    assert [m["role"] for m in oai_over] == ["assistant", "tool"]
    assert llm_router.SCREENSHOT_OMITTED_SIZE_LIMIT in oai_over[-1]["content"]

    # Unsupported MIME type also degrades safely without leaking base64
    small_b64 = _make_jpeg_b64()
    msg_bad_mime = [
        {"role": "assistant", "content": "", "tool_calls": [{"id": "tc_mime", "name": "pc_browser_snapshot", "arguments": {}}]},
        {"role": "tool", "tool_call_id": "tc_mime", "content": _make_snapshot_content(data_b64=small_b64, mime="image/svg+xml")},
    ]
    oai_mime = llm_router._messages_to_openai(msg_bad_mime, supports_vision=True)
    assert [m["role"] for m in oai_mime] == ["assistant", "tool"]
    assert llm_router.SCREENSHOT_OMITTED_UNSUPPORTED_MIME in oai_mime[-1]["content"]
    assert small_b64 not in oai_mime[-1]["content"]


# ---------------------------------------------------------------------------
# 8. No-screenshot regression & screenshot_skipped_reason passthrough
# ---------------------------------------------------------------------------


def test_no_screenshot_and_skipped_reason_behavior_unchanged():
    skipped_raw = _make_snapshot_content(
        url="https://github.com/login",
        title="Sign in",
        text="Please sign in",
        data_b64=None,
        screenshot_skipped_reason="takeover_active",
    )
    plain_raw = json.dumps({"ok": True, "results": [{"title": "Doc"}]}, ensure_ascii=False)
    messages = [
        {"role": "system", "content": "sys prompt"},
        {"role": "user", "content": "检查登录页"},
        {
            "role": "assistant",
            "content": "调用快照和搜索",
            "tool_calls": [
                {"id": "tc_1", "name": "pc_browser_snapshot", "arguments": {"include_screenshot": True}},
                {"id": "tc_2", "name": "web_search", "arguments": {"query": "test"}},
            ],
        },
        {"role": "tool", "tool_call_id": "tc_1", "content": skipped_raw},
        {"role": "tool", "tool_call_id": "tc_2", "content": plain_raw},
    ]

    # OpenAI: exact original structure & exact tool content strings
    oai = llm_router._messages_to_openai(messages, supports_vision=True)
    assert [m["role"] for m in oai] == ["system", "user", "assistant", "tool", "tool"]
    assert oai[3]["content"] == skipped_raw
    assert oai[4]["content"] == plain_raw
    assert json.loads(oai[3]["content"])["screenshot_skipped_reason"] == "takeover_active"

    # Anthropic: plain string tool_result content (NOT block list)
    sys_p, ant = llm_router._messages_to_anthropic(messages, supports_vision=True)
    assert sys_p == "sys prompt"
    assert [m["role"] for m in ant] == ["user", "assistant", "user"]
    assert ant[2]["content"] == [
        {"type": "tool_result", "tool_use_id": "tc_1", "content": skipped_raw},
        {"type": "tool_result", "tool_use_id": "tc_2", "content": plain_raw},
    ]

    # Ollama: exact original messages
    ol = llm_router._build_ollama_chat_payload("qwen2.5vl:7b", messages, None, 0.4, supports_vision=True)["messages"]
    assert [m["role"] for m in ol] == ["system", "user", "assistant", "tool", "tool"]
    assert ol[3] == {"role": "tool", "content": skipped_raw}
    assert ol[4] == {"role": "tool", "content": plain_raw}


# ---------------------------------------------------------------------------
# 9. Provider supports_vision optional DB column & Settings API persistence
# ---------------------------------------------------------------------------


def test_provider_supports_vision_db_migration_and_settings_api(isolated_env):
    # Verify legacy table without supports_vision upgrades cleanly via init_db()
    with get_conn() as conn:
        cols = {r["name"] for r in conn.execute("PRAGMA table_info(llm_providers)").fetchall()}
    assert "supports_vision" in cols

    with TestClient(app) as client:
        login = client.post("/api/auth/login", json={"password": "c2-multimodal-pw"})
        assert login.status_code == 200
        headers = {"Authorization": f"Bearer {login.json()['access_token']}"}

        # Create provider with explicit supports_vision=True
        created = client.post(
            "/api/settings/providers",
            headers=headers,
            json={
                "name": "Custom VLM",
                "protocol": "openai",
                "base_url": "https://vlm.example.com/v1",
                "api_key": "sk-vlm-1234",
                "fast_model": "custom-model",
                "strong_model": "custom-model",
                "supports_vision": True,
            },
        )
        assert created.status_code == 200, created.text
        pid = created.json()["id"]
        assert created.json()["supports_vision"] is True

        loaded = llm_router.load_provider(pid)
        assert llm_router.supports_vision_input(loaded, loaded["strong_model"]) is True

        # Updating another field without supports_vision must preserve supports_vision=True
        upd_name = client.put(
            f"/api/settings/providers/{pid}",
            headers=headers,
            json={"name": "Custom VLM Renamed"},
        )
        assert upd_name.status_code == 200
        assert upd_name.json()["supports_vision"] is True

        # Explicitly setting supports_vision=False overrides heuristic
        upd_false = client.put(
            f"/api/settings/providers/{pid}",
            headers=headers,
            json={"supports_vision": False},
        )
        assert upd_false.status_code == 200
        assert upd_false.json()["supports_vision"] is False
        loaded_false = llm_router.load_provider(pid)
        assert llm_router.supports_vision_input(loaded_false, "gpt-4o") is False

        # Explicitly resetting supports_vision=None restores auto heuristic
        upd_null = client.put(
            f"/api/settings/providers/{pid}",
            headers=headers,
            json={"supports_vision": None},
        )
        assert upd_null.status_code == 200
        assert upd_null.json()["supports_vision"] is None
