from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import AsyncIterator

import httpx
import pytest
from fastapi.testclient import TestClient

from app import config
from app.db.database import get_conn, init_db
from app.main import app
from app.services import agent_runner, security


@pytest.fixture()
def isolated_env(tmp_path: Path, monkeypatch):
    data_dir = tmp_path / "data"
    monkeypatch.setattr(config, "DATA_DIR", data_dir)
    monkeypatch.setattr(config, "DB_DIR", data_dir / "db")
    monkeypatch.setattr(config, "DB_PATH", data_dir / "db" / "muse.sqlite")
    monkeypatch.setattr(config, "MEMORY_DIR", data_dir / "memory")
    monkeypatch.setattr(config, "PROFILE_PATH", data_dir / "memory" / "profile.md")
    monkeypatch.setattr(config, "FILES_DIR", data_dir / "files")
    monkeypatch.setattr(config, "GENERAL_FILES_DIR", data_dir / "files" / "general")
    monkeypatch.setattr(config, "SPACES_FILES_DIR", data_dir / "files" / "spaces")
    monkeypatch.setenv("ADMIN_PASSWORD", "test-secret-pw")
    monkeypatch.setenv("JWT_SECRET", "super-secret-jwt-value-for-stream-reconnect-tests")
    monkeypatch.setenv("FERNET_KEY", "test-fernet-passphrase-for-stream-reconnect-tests")
    security.reset_rate_limiter()
    agent_runner._BUSES.clear()
    init_db()
    with TestClient(app) as client:
        yield client, data_dir
    agent_runner._BUSES.clear()


def _login_headers(client: TestClient, pw: str = "test-secret-pw", username: str | None = None) -> dict[str, str]:
    payload = {"password": pw}
    if username:
        payload["username"] = username
    resp = client.post("/api/auth/login", json=payload)
    assert resp.status_code == 200, resp.text
    return {"Authorization": f"Bearer {resp.json()['access_token']}"}


def _enable_mock_provider(client: TestClient, headers: dict[str, str]) -> None:
    res = client.put(
        "/api/settings/providers/prov_deepseek",
        headers=headers,
        json={"api_key": "sk-mock-key", "is_default": True},
    )
    assert res.status_code == 200, res.text


def _parse_sse_chunk(chunk: str) -> tuple[str, dict] | None:
    event = "message"
    data_lines: list[str] = []
    for line in chunk.splitlines():
        if line.startswith(":") or not line.strip():
            continue
        if line.startswith("event:"):
            event = line[6:].strip()
        elif line.startswith("data:"):
            data_lines.append(line[5:].strip())
    if not data_lines:
        return None
    return event, json.loads("\n".join(data_lines))


class _GatedStreamBody(httpx.AsyncByteStream):
    """Yields part 1, waits on gate_mid, yields part 2, waits on gate_end, yields [DONE]."""

    def __init__(self, first_sent: asyncio.Event, gate_mid: asyncio.Event, mid_sent: asyncio.Event, gate_end: asyncio.Event):
        self._first_sent = first_sent
        self._gate_mid = gate_mid
        self._mid_sent = mid_sent
        self._gate_end = gate_end

    async def __aiter__(self) -> AsyncIterator[bytes]:
        yield (
            'data: {"choices":[{"delta":{"reasoning_content":"先分析问题，"}}]}\n\n'
            'data: {"choices":[{"delta":{"content":"第一段输出，"}}]}\n\n'
        ).encode("utf-8")
        self._first_sent.set()
        await self._gate_mid.wait()
        yield (
            'data: {"choices":[{"delta":{"reasoning_content":"再整理结论。"}}]}\n\n'
            'data: {"choices":[{"delta":{"content":"第二段输出，"}}]}\n\n'
        ).encode("utf-8")
        self._mid_sent.set()
        await self._gate_end.wait()
        yield (
            'data: {"choices":[{"delta":{"content":"最终完整收尾。"}}]}\n\n'
            "data: [DONE]\n\n"
        ).encode("utf-8")


class _GatedTransport(httpx.AsyncBaseTransport):
    def __init__(self, first_sent: asyncio.Event, gate_mid: asyncio.Event, mid_sent: asyncio.Event, gate_end: asyncio.Event):
        self._first_sent = first_sent
        self._gate_mid = gate_mid
        self._mid_sent = mid_sent
        self._gate_end = gate_end

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            headers={"content-type": "text/event-stream"},
            stream=_GatedStreamBody(self._first_sent, self._gate_mid, self._mid_sent, self._gate_end),
        )


async def test_task_survives_client_disconnect_and_reconnect_catches_up(isolated_env):
    client, _ = isolated_env
    headers = _login_headers(client)
    _enable_mock_provider(client, headers)

    space = client.post(
        "/api/spaces",
        headers=headers,
        json={"name": "断流重连测试空间", "description": "验证切走再切回不断流"},
    ).json()
    space_id = space["id"]

    task_id = "tsk_disconnect_survive"
    user_msg_id = "msg_disconnect_u1"
    now = config.now_cst_iso()
    with get_conn() as conn:
        conn.execute(
            """
            INSERT INTO messages (id, user_id, space_id, task_id, role, content, attachments_json, created_at)
            VALUES (?, ?, ?, ?, 'user', ?, '[]', ?)
            """,
            (user_msg_id, config.DEFAULT_ADMIN_USER_ID, space_id, task_id, "请完整回答", now),
        )
        conn.execute(
            """
            INSERT INTO tasks (id, user_id, space_id, title, kind, status, steps_json, created_at)
            VALUES (?, ?, ?, ?, 'chat_agent', 'running', '[]', ?)
            """,
            (task_id, config.DEFAULT_ADMIN_USER_ID, space_id, "请完整回答", now),
        )

    first_sent = asyncio.Event()
    gate_mid = asyncio.Event()
    mid_sent = asyncio.Event()
    gate_end = asyncio.Event()

    bg_task = agent_runner.spawn_agent_task(
        task_id=task_id,
        space_id=space_id,
        user_msg_id=user_msg_id,
        transport=_GatedTransport(first_sent, gate_mid, mid_sent, gate_end),
        user_id=config.DEFAULT_ADMIN_USER_ID,
    )

    # 1) Subscriber #1 connects, receives initial reasoning + delta, then disconnects (simulating leaving space for Activity).
    sub1 = agent_runner.subscribe_task_sse(task_id, user_id=config.DEFAULT_ADMIN_USER_ID)
    seen_sub1: list[tuple[str, dict]] = []
    async for raw in sub1:
        parsed = _parse_sse_chunk(raw)
        if parsed:
            seen_sub1.append(parsed)
            if parsed[0] == "delta":
                break
    await sub1.aclose()

    assert any(ev == "reasoning" and "先分析问题" in d.get("text", "") for ev, d in seen_sub1)
    assert any(ev == "delta" and "第一段输出" in d.get("text", "") for ev, d in seen_sub1)

    # 2) While NO frontend subscriber is connected, backend task keeps running and GET /api/messages exposes active_task.
    assert not bg_task.done()
    msg_resp_running = client.get(f"/api/messages?space_id={space_id}", headers=headers)
    assert msg_resp_running.status_code == 200
    body_running = msg_resp_running.json()
    assert body_running["active_task"] is not None
    assert body_running["active_task"]["id"] == task_id
    assert body_running["active_task"]["status"] == "running"
    assert body_running["active_task"]["live"] is True

    # Advance generation while disconnected
    gate_mid.set()
    await asyncio.wait_for(mid_sent.wait(), timeout=5.0)
    assert not bg_task.done()

    # 3) Subscriber #2 reconnects (user returned to Space): must replay earlier reasoning/delta AND receive remaining live chunks.
    sub2_events: list[tuple[str, dict]] = []

    async def _consume_sub2():
        async for raw in agent_runner.subscribe_task_sse(task_id, user_id=config.DEFAULT_ADMIN_USER_ID):
            parsed = _parse_sse_chunk(raw)
            if parsed:
                sub2_events.append(parsed)

    consumer = asyncio.create_task(_consume_sub2())
    await asyncio.sleep(0.05)
    gate_end.set()
    await asyncio.wait_for(asyncio.gather(bg_task, consumer), timeout=5.0)

    full_reasoning = "".join(d.get("text", "") for ev, d in sub2_events if ev == "reasoning")
    full_delta = "".join(d.get("text", "") for ev, d in sub2_events if ev == "delta")
    done_events = [d for ev, d in sub2_events if ev == "done"]

    assert full_reasoning == "先分析问题，再整理结论。"
    assert full_delta == "第一段输出，第二段输出，最终完整收尾。"
    assert len(done_events) == 1
    assert done_events[0]["message"]["content"] == "第一段输出，第二段输出，最终完整收尾。"

    # 4) After completion: GET /api/messages returns active_task=None + persisted full assistant message, and GET /api/tasks/{id} agrees.
    msg_resp_done = client.get(f"/api/messages?space_id={space_id}", headers=headers)
    assert msg_resp_done.status_code == 200
    body_done = msg_resp_done.json()
    assert body_done["active_task"] is None
    assistant_msgs = [m for m in body_done["messages"] if m["role"] == "assistant"]
    assert len(assistant_msgs) == 1
    assert assistant_msgs[0]["content"] == "第一段输出，第二段输出，最终完整收尾。"

    task_resp = client.get(f"/api/tasks/{task_id}", headers=headers)
    assert task_resp.status_code == 200
    task_body = task_resp.json()
    assert task_body["status"] == "succeeded"
    assert task_body["live"] is False
    assert task_body["message"]["content"] == "第一段输出，第二段输出，最终完整收尾。"

    # 5) DB-fallback replay after bus eviction still emits done with persisted message.
    agent_runner._BUSES.pop(task_id, None)
    fallback_events = []
    async for raw in agent_runner.subscribe_task_sse(task_id, user_id=config.DEFAULT_ADMIN_USER_ID):
        parsed = _parse_sse_chunk(raw)
        if parsed:
            fallback_events.append(parsed)
    fallback_done = [d for ev, d in fallback_events if ev == "done"]
    assert len(fallback_done) == 1
    assert fallback_done[0]["message"]["content"] == "第一段输出，第二段输出，最终完整收尾。"


async def test_high_volume_bus_never_drops_chunks_or_done(isolated_env):
    _client, _ = isolated_env
    task_id = "tsk_high_vol"
    bus = agent_runner.get_or_create_bus(task_id, user_id=config.DEFAULT_ADMIN_USER_ID)

    # Publish 300 chunks before subscriber attaches, then 350 chunks concurrently while subscriber is reading.
    for i in range(300):
        bus.publish("delta", {"text": f"[{i}]"})

    received: list[tuple[str, dict]] = []

    async def _reader():
        async for raw in agent_runner.subscribe_task_sse(task_id, user_id=config.DEFAULT_ADMIN_USER_ID):
            parsed = _parse_sse_chunk(raw)
            if parsed:
                received.append(parsed)
            if len(received) % 50 == 0:
                await asyncio.sleep(0)

    async def _writer():
        for i in range(300, 650):
            bus.publish("delta", {"text": f"[{i}]"})
            if i % 40 == 0:
                await asyncio.sleep(0)
        bus.publish("done", {"task_id": task_id, "status": "succeeded"})

    await asyncio.wait_for(asyncio.gather(_reader(), _writer()), timeout=5.0)

    deltas = [d["text"] for ev, d in received if ev == "delta"]
    assert len(deltas) == 650
    assert deltas == [f"[{i}]" for i in range(650)]
    assert any(ev == "done" for ev, _ in received)


def test_non_admin_user_stream_and_task_status_isolation(isolated_env):
    client, _ = isolated_env
    admin_headers = _login_headers(client)

    inv = client.post(
        "/api/auth/invites",
        headers=admin_headers,
        json={"label": "member-stream-test", "max_uses": 2},
    )
    assert inv.status_code == 200, inv.text
    code = inv.json()["code"]

    reg = client.post(
        "/api/auth/register",
        json={
            "username": "alice_stream",
            "password": "alice-password-123",
            "display_name": "Alice",
            "invite_code": code,
        },
    )
    assert reg.status_code == 200, reg.text
    alice_token = reg.json()["access_token"]
    alice_uid = reg.json()["user"]["id"]
    alice_headers = {"Authorization": f"Bearer {alice_token}"}

    # Create a finished bus + task row owned by Alice
    task_id = "tsk_alice_stream"
    now = config.now_cst_iso()
    with get_conn() as conn:
        conn.execute(
            """
            INSERT INTO tasks (id, user_id, space_id, title, kind, status, steps_json, created_at)
            VALUES (?, ?, NULL, 'alice task', 'chat_agent', 'running', '[]', ?)
            """,
            (task_id, alice_uid, now),
        )
    bus = agent_runner.get_or_create_bus(task_id, user_id=alice_uid)
    bus.publish("reasoning", {"text": "Alice 思考中"})
    bus.publish("delta", {"text": "Alice 回复"})
    bus.publish("done", {"task_id": task_id, "status": "succeeded"})

    # Alice can stream her own task (explicit user_id passed to subscribe_task_sse)
    resp = client.get(f"/api/tasks/{task_id}/stream", headers=alice_headers)
    assert resp.status_code == 200
    assert "Alice 思考中" in resp.text
    assert "Alice 回复" in resp.text
    assert "event: done" in resp.text
    assert "任务不存在" not in resp.text

    # Admin cannot access Alice's task stream or task status
    assert client.get(f"/api/tasks/{task_id}/stream", headers=admin_headers).status_code == 404
    assert client.get(f"/api/tasks/{task_id}", headers=admin_headers).status_code == 404
