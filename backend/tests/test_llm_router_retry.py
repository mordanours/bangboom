from __future__ import annotations

import asyncio
import json
import sys
import types
from pathlib import Path
from typing import Any, Callable


def _import_llm_router():
    backend_dir = str(Path(__file__).resolve().parents[1])
    if backend_dir not in sys.path:
        sys.path.insert(0, backend_dir)
    try:
        from app.services import llm_router

        return llm_router
    except ModuleNotFoundError as exc:
        if exc.name not in {"httpx", "fastapi", "cryptography", "jwt"}:
            raise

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
            sys.modules["app.services.security"] = sec_stub

        if "app.services.pc_bridge" not in sys.modules:
            sys.modules["app.services.pc_bridge"] = types.ModuleType("app.services.pc_bridge")

        from app.services import llm_router

        return llm_router


llm_router = _import_llm_router()


class _FakeStreamResponse:
    def __init__(
        self,
        status_code: int,
        *,
        body: str = "",
        lines: list[str] | None = None,
        headers: dict[str, str] | None = None,
    ) -> None:
        self.status_code = status_code
        self._body = body
        self._lines = lines if lines is not None else body.splitlines()
        self.headers = headers or {}

    async def aread(self) -> bytes:
        return self._body.encode("utf-8")

    async def aiter_lines(self):
        for line in self._lines:
            yield line

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, tb):
        return False


class _ScriptedAsyncClient:
    def __init__(self, responses_factory: Callable[[int], _FakeStreamResponse], call_counter: list[int]) -> None:
        self._responses_factory = responses_factory
        self._call_counter = call_counter

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, tb):
        return False

    def stream(self, method: str, url: str, headers: dict | None = None, json: dict | None = None):
        self._call_counter[0] += 1
        return self._responses_factory(self._call_counter[0])


def _anthropic_ok_lines(text: str) -> list[str]:
    return [
        "event: message_start",
        f'data: {json.dumps({"type": "message_start", "message": {"usage": {"input_tokens": 12}}})}',
        "event: content_block_delta",
        f'data: {json.dumps({"type": "content_block_delta", "index": 0, "delta": {"type": "text_delta", "text": text}}, ensure_ascii=False)}',
        "event: message_delta",
        f'data: {json.dumps({"type": "message_delta", "usage": {"output_tokens": 6}})}',
        "data: [DONE]",
    ]


def _openai_ok_lines(text: str) -> list[str]:
    return [
        f'data: {json.dumps({"choices": [{"delta": {"content": text}}]}, ensure_ascii=False)}',
        "data: [DONE]",
    ]


class _PatchContext:
    """Minimal monkeypatch context that works both with pytest and standalone python3."""

    def __init__(self) -> None:
        self._saved: list[tuple[Any, str, Any]] = []

    def setattr(self, obj: Any, name: str, value: Any) -> None:
        self._saved.append((obj, name, getattr(obj, name)))
        setattr(obj, name, value)

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        for obj, name, orig in reversed(self._saved):
            setattr(obj, name, orig)
        return False


def _anthropic_provider() -> dict[str, Any]:
    return {
        "id": "prov_test_anth",
        "name": "DeepSeek-Anthropic",
        "protocol": "anthropic",
        "base_url": "https://api.example.com",
        "api_key": "sk-test-key",
        "fast_model": "DeepSeek-V4.1-Flash",
        "strong_model": "DeepSeek-V4.1-Flash",
        "is_shared": False,
    }


def _openai_provider() -> dict[str, Any]:
    return {
        "id": "prov_test_oai",
        "name": "OpenAI-Compat",
        "protocol": "openai",
        "base_url": "https://api.example.com/v1",
        "api_key": "sk-test-key",
        "fast_model": "gpt-4o-mini",
        "strong_model": "gpt-4o",
        "is_shared": False,
    }


def test_parse_retry_after_seconds():
    # Anthropic/DeepSeek body hint
    body_429 = json.dumps(
        {
            "type": "error",
            "error": {
                "type": "model_concurrency_rate_limit_exceeded",
                "message": "DeepSeek-V4.1-Flash at capacity, retry in 5 seconds",
            },
        }
    )
    assert llm_router.parse_retry_after_seconds({}, body_429) == 5.0
    # Header takes precedence
    assert llm_router.parse_retry_after_seconds({"Retry-After": "12"}, body_429) == 12.0
    # Milliseconds
    assert llm_router.parse_retry_after_seconds({}, "please try again in 1500ms") == 1.5
    # JSON retry_after field
    assert llm_router.parse_retry_after_seconds({}, '{"error": {"retry_after": 7.5}}') == 7.5
    # No hint
    assert llm_router.parse_retry_after_seconds({}, '{"error": {"message": "overloaded"}}') is None


async def test_429_retry_succeeds_with_hint_and_status_callback():
    body_429 = json.dumps(
        {
            "type": "error",
            "error": {
                "type": "model_concurrency_rate_limit_exceeded",
                "message": "DeepSeek-V4.1-Flash at capacity, retry in 5 seconds",
            },
        }
    )
    calls = [0]
    sleeps: list[float] = []
    retry_events: list[tuple[int, int, float, str]] = []
    deltas: list[str] = []

    def factory(attempt: int) -> _FakeStreamResponse:
        if attempt <= 2:
            return _FakeStreamResponse(429, body=body_429)
        return _FakeStreamResponse(200, lines=_anthropic_ok_lines("重试后成功回复"))

    async def fake_sleep(sec: float) -> None:
        sleeps.append(sec)

    async def on_retry(attempt: int, max_attempts: int, delay: float, reason: str) -> None:
        retry_events.append((attempt, max_attempts, delay, reason))

    async def on_delta(chunk: str) -> None:
        deltas.append(chunk)

    with _PatchContext() as patch:
        patch.setattr(llm_router.httpx, "AsyncClient", lambda **kw: _ScriptedAsyncClient(factory, calls))
        patch.setattr(llm_router, "_async_sleep", fake_sleep)
        patch.setattr(llm_router, "record_token_usage", lambda *a, **kw: None)
        patch.setattr(llm_router, "record_usage_log", lambda *a, **kw: None)

        resp = await llm_router.stream_turn(
            messages=[{"role": "user", "content": "你好"}],
            provider_override=_anthropic_provider(),
            on_delta=on_delta,
            on_retry=on_retry,
            skip_budget_check=True,
        )

    assert calls[0] == 3
    assert sleeps == [5.0, 5.0]
    assert len(retry_events) == 2
    assert retry_events[0][0] == 1 and retry_events[0][1] == 5 and retry_events[0][2] == 5.0
    assert "模型繁忙，正在重试" in retry_events[0][3]
    assert resp.content == "重试后成功回复"
    assert "".join(deltas) == "重试后成功回复"


async def test_429_retry_exhausted_returns_friendly_chinese_error_no_raw_json():
    body_429 = json.dumps(
        {
            "type": "error",
            "error": {
                "type": "model_concurrency_rate_limit_exceeded",
                "message": "DeepSeek-V4.1-Flash at capacity, retry in 5 seconds",
            },
        }
    )
    calls = [0]
    sleeps: list[float] = []
    retry_events: list[tuple[int, int, float, str]] = []

    def factory(_attempt: int) -> _FakeStreamResponse:
        return _FakeStreamResponse(429, body=body_429)

    async def fake_sleep(sec: float) -> None:
        sleeps.append(sec)

    async def on_retry(attempt: int, max_attempts: int, delay: float, reason: str) -> None:
        retry_events.append((attempt, max_attempts, delay, reason))

    with _PatchContext() as patch:
        patch.setattr(llm_router.httpx, "AsyncClient", lambda **kw: _ScriptedAsyncClient(factory, calls))
        patch.setattr(llm_router, "_async_sleep", fake_sleep)
        patch.setattr(llm_router, "record_token_usage", lambda *a, **kw: None)
        patch.setattr(llm_router, "record_usage_log", lambda *a, **kw: None)

        raised: Exception | None = None
        try:
            await llm_router.stream_turn(
                messages=[{"role": "user", "content": "你好"}],
                provider_override=_anthropic_provider(),
                on_retry=on_retry,
                skip_budget_check=True,
            )
        except llm_router.LLMUpstreamError as exc:
            raised = exc

    assert raised is not None
    assert calls[0] == 6  # initial + 5 retries
    assert sleeps == [5.0, 5.0, 5.0, 5.0, 5.0]
    assert len(retry_events) == 5
    msg = str(raised)
    assert "模型当前繁忙" in msg
    assert "已自动重试 5 次" in msg
    # Must NEVER expose raw JSON or raw upstream error code to the user
    assert "{" not in msg
    assert "}" not in msg
    assert "model_concurrency_rate_limit_exceeded" not in msg
    assert "DeepSeek-V4.1-Flash" not in msg


async def test_5xx_exponential_backoff_and_budget_cap():
    calls = [0]
    sleeps: list[float] = []

    def factory(_attempt: int) -> _FakeStreamResponse:
        return _FakeStreamResponse(503, body='{"error": {"message": "service unavailable"}}')

    async def fake_sleep(sec: float) -> None:
        sleeps.append(sec)

    with _PatchContext() as patch:
        patch.setattr(llm_router.httpx, "AsyncClient", lambda **kw: _ScriptedAsyncClient(factory, calls))
        patch.setattr(llm_router, "_async_sleep", fake_sleep)
        patch.setattr(llm_router, "record_token_usage", lambda *a, **kw: None)
        patch.setattr(llm_router, "record_usage_log", lambda *a, **kw: None)

        raised: Exception | None = None
        try:
            await llm_router.stream_turn(
                messages=[{"role": "user", "content": "你好"}],
                provider_override=_openai_provider(),
                skip_budget_check=True,
            )
        except llm_router.LLMUpstreamError as exc:
            raised = exc

    assert raised is not None
    # Exponential backoff starting at 5s capped at 60s total budget: 5 + 10 + 20 + 25 = 60
    assert sleeps == [5.0, 10.0, 20.0, 25.0]
    assert sum(sleeps) <= 60.0
    assert calls[0] == 5  # initial + 4 retries within 60s budget
    msg = str(raised)
    assert "暂时不可用" in msg
    assert "已自动重试 4 次" in msg
    assert "{" not in msg


async def test_no_retry_after_partial_stream_output():
    """Once the first token has been emitted to on_delta, a mid-stream error must NOT retry (no duplicate output)."""
    calls = [0]
    sleeps: list[float] = []
    deltas: list[str] = []

    def factory(_attempt: int) -> _FakeStreamResponse:
        lines = [
            f'data: {json.dumps({"type": "content_block_delta", "index": 0, "delta": {"type": "text_delta", "text": "前半段输出"}}, ensure_ascii=False)}',
            f'data: {json.dumps({"type": "error", "error": {"type": "overloaded_error", "message": "overloaded"}})}',
        ]
        return _FakeStreamResponse(200, lines=lines)

    async def fake_sleep(sec: float) -> None:
        sleeps.append(sec)

    async def on_delta(chunk: str) -> None:
        deltas.append(chunk)

    with _PatchContext() as patch:
        patch.setattr(llm_router.httpx, "AsyncClient", lambda **kw: _ScriptedAsyncClient(factory, calls))
        patch.setattr(llm_router, "_async_sleep", fake_sleep)
        patch.setattr(llm_router, "record_token_usage", lambda *a, **kw: None)
        patch.setattr(llm_router, "record_usage_log", lambda *a, **kw: None)

        raised: Exception | None = None
        try:
            await llm_router.stream_turn(
                messages=[{"role": "user", "content": "写一段话"}],
                provider_override=_anthropic_provider(),
                on_delta=on_delta,
                skip_budget_check=True,
            )
        except llm_router.LLMUpstreamError as exc:
            raised = exc

    assert raised is not None
    assert calls[0] == 1  # MUST NOT retry after output already started
    assert sleeps == []
    assert deltas == ["前半段输出"]  # No duplicate emission!
    assert "{" not in str(raised)


async def test_non_retryable_401_fails_immediately_with_friendly_message():
    calls = [0]
    sleeps: list[float] = []

    def factory(_attempt: int) -> _FakeStreamResponse:
        return _FakeStreamResponse(401, body='{"error": {"type": "authentication_error", "message": "invalid x-api-key"}}')

    async def fake_sleep(sec: float) -> None:
        sleeps.append(sec)

    with _PatchContext() as patch:
        patch.setattr(llm_router.httpx, "AsyncClient", lambda **kw: _ScriptedAsyncClient(factory, calls))
        patch.setattr(llm_router, "_async_sleep", fake_sleep)

        raised: Exception | None = None
        try:
            await llm_router.stream_turn(
                messages=[{"role": "user", "content": "hi"}],
                provider_override=_anthropic_provider(),
                skip_budget_check=True,
            )
        except llm_router.LLMUpstreamError as exc:
            raised = exc

    assert raised is not None
    assert calls[0] == 1
    assert sleeps == []
    assert "鉴权失败" in str(raised)
    assert "{" not in str(raised)


async def test_5xx_retry_recovers_on_second_attempt():
    calls = [0]
    sleeps: list[float] = []

    def factory(attempt: int) -> _FakeStreamResponse:
        if attempt == 1:
            return _FakeStreamResponse(502, body="Bad Gateway")
        return _FakeStreamResponse(200, lines=_openai_ok_lines("恢复成功"))

    async def fake_sleep(sec: float) -> None:
        sleeps.append(sec)

    with _PatchContext() as patch:
        patch.setattr(llm_router.httpx, "AsyncClient", lambda **kw: _ScriptedAsyncClient(factory, calls))
        patch.setattr(llm_router, "_async_sleep", fake_sleep)
        patch.setattr(llm_router, "record_token_usage", lambda *a, **kw: None)
        patch.setattr(llm_router, "record_usage_log", lambda *a, **kw: None)

        resp = await llm_router.stream_turn(
            messages=[{"role": "user", "content": "test"}],
            provider_override=_openai_provider(),
            skip_budget_check=True,
        )

    assert calls[0] == 2
    assert sleeps == [5.0]
    assert resp.content == "恢复成功"


async def _run_all() -> None:
    test_parse_retry_after_seconds()
    print("PASS: test_parse_retry_after_seconds")
    for fn in (
        test_429_retry_succeeds_with_hint_and_status_callback,
        test_429_retry_exhausted_returns_friendly_chinese_error_no_raw_json,
        test_5xx_exponential_backoff_and_budget_cap,
        test_no_retry_after_partial_stream_output,
        test_non_retryable_401_fails_immediately_with_friendly_message,
        test_5xx_retry_recovers_on_second_attempt,
    ):
        await fn()
        print(f"PASS: {fn.__name__}")
    print("All 7 retry tests passed.")


if __name__ == "__main__":
    asyncio.run(_run_all())
