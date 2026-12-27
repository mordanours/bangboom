from __future__ import annotations

import asyncio
import hmac
import inspect
import json
import secrets
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable
from urllib.parse import urlparse

from fastapi import WebSocket

from app import config
from app.db.database import get_setting, new_id, set_setting
from app.services.security import decrypt_secret, encrypt_secret, mask_secret

PC_BRIDGE_TOKEN_KEY = "pc_bridge_token_enc"

StreamCallback = Callable[[dict[str, Any]], Awaitable[None] | None]


class BridgeOfflineError(RuntimeError):
    """Raised when no PC Companion daemon is connected to the bridge."""


class BridgeRPCError(RuntimeError):
    """Raised when the connected PC Companion returns an RPC error."""


@dataclass
class BridgeSession:
    session_id: str
    websocket: WebSocket
    device_name: str = "PC Companion"
    os: str = "unknown"
    capabilities: list[str] = field(default_factory=list)
    connected_at: str = field(default_factory=config.now_cst_iso)
    last_heartbeat_at: str = field(default_factory=config.now_cst_iso)
    pending: dict[str, asyncio.Future[Any]] = field(default_factory=dict)
    stream_callbacks: dict[str, StreamCallback] = field(default_factory=dict)


def _normalize_capabilities(raw: Any) -> list[str]:
    if isinstance(raw, list):
        return [str(item).strip() for item in raw if str(item).strip()]
    if isinstance(raw, dict):
        return [str(k).strip() for k, v in raw.items() if v and str(k).strip()]
    if isinstance(raw, str):
        return [part.strip() for part in raw.split(",") if part.strip()]
    return []


def get_ws_url_hint() -> str:
    """Derive the WebSocket endpoint URL hint from APP_PUBLIC_URL."""
    base = config.APP_PUBLIC_URL.strip().rstrip("/")
    parsed = urlparse(base)
    scheme = "ws" if parsed.scheme == "http" else "wss"
    host = parsed.netloc or "mordanours.site"
    path_prefix = parsed.path.rstrip("/")
    return f"{scheme}://{host}{path_prefix}/api/bridge/ws"


def rotate_bridge_token() -> str:
    """Generate a new PC Companion pairing token and persist it encrypted in system_settings."""
    token = f"muse_pc_{secrets.token_urlsafe(24)}"
    set_setting(PC_BRIDGE_TOKEN_KEY, encrypt_secret(token))
    return token


def _load_plain_bridge_token() -> str:
    enc = get_setting(PC_BRIDGE_TOKEN_KEY, "")
    return decrypt_secret(enc) if enc else ""


def verify_bridge_token(token: str | None) -> bool:
    """Constant-time verification of a PC Companion pairing token."""
    candidate = (token or "").strip()
    if not candidate:
        return False
    expected = _load_plain_bridge_token()
    if not expected:
        return False
    return hmac.compare_digest(candidate.encode("utf-8"), expected.encode("utf-8"))


class PCBridgeManager:
    """Single-user WebSocket hub & JSON-RPC session registry for PC Companion."""

    def __init__(self) -> None:
        self._session: BridgeSession | None = None
        self._send_lock = asyncio.Lock()
        self._takeover_active: bool = False

    @property
    def active_session(self) -> BridgeSession | None:
        return self._session

    async def register_connection(
        self,
        websocket: WebSocket,
        *,
        device_name: str = "PC Companion",
        os_name: str = "unknown",
        capabilities: Any = None,
    ) -> BridgeSession:
        now = config.now_cst_iso()
        session = BridgeSession(
            session_id=new_id("pcb"),
            websocket=websocket,
            device_name=(device_name or "PC Companion").strip()[:120],
            os=(os_name or "unknown").strip()[:60],
            capabilities=_normalize_capabilities(capabilities),
            connected_at=now,
            last_heartbeat_at=now,
        )
        old = self._session
        self._session = session
        self._takeover_active = False
        if old is not None:
            self._fail_pending(old, BridgeOfflineError("PC Companion 连接已被新会话接管"))
            try:
                await old.websocket.close(code=4000, reason="Superseded by new connection")
            except Exception:
                pass
        return session

    def update_device_info(
        self,
        session_id: str,
        *,
        device_name: str | None = None,
        os_name: str | None = None,
        capabilities: Any = None,
    ) -> None:
        session = self._session
        if session is None or session.session_id != session_id:
            return
        if device_name:
            session.device_name = str(device_name).strip()[:120]
        if os_name:
            session.os = str(os_name).strip()[:60]
        if capabilities is not None:
            session.capabilities = _normalize_capabilities(capabilities)
        session.last_heartbeat_at = config.now_cst_iso()

    def touch_heartbeat(self, session_id: str) -> None:
        session = self._session
        if session is not None and session.session_id == session_id:
            session.last_heartbeat_at = config.now_cst_iso()

    async def unregister_connection(self, session_id: str) -> None:
        session = self._session
        if session is None or session.session_id != session_id:
            return
        self._session = None
        self._takeover_active = False
        self._fail_pending(session, BridgeOfflineError("PC Companion 连接已断开"))

    async def disconnect_active_session(self) -> dict[str, Any]:
        session = self._session
        self._takeover_active = False
        if session is None:
            return {
                "ok": True,
                "disconnected": False,
                "connected": False,
                "session_id": None,
                "device_name": None,
                "message": "当前无在线 PC Companion 会话",
            }
        self._session = None
        session_id = session.session_id
        device_name = session.device_name
        self._fail_pending(session, BridgeOfflineError("PC Companion 连接已被手动断开"))
        try:
            await session.websocket.close(code=1000, reason="Disconnected by user")
        except Exception:
            pass
        return {
            "ok": True,
            "disconnected": True,
            "connected": False,
            "session_id": session_id,
            "device_name": device_name,
            "message": f"已断开 PC Companion「{device_name}」",
        }

    def set_takeover_active(self, active: bool) -> None:
        if self._session is not None:
            self._takeover_active = bool(active)
        else:
            self._takeover_active = False

    @staticmethod
    def _fail_pending(session: BridgeSession, exc: Exception) -> None:
        for req_id, fut in list(session.pending.items()):
            session.stream_callbacks.pop(req_id, None)
            if not fut.done():
                fut.set_exception(exc)
        session.pending.clear()

    async def handle_incoming_message(
        self,
        session_id: str,
        payload: dict[str, Any],
    ) -> dict[str, Any] | None:
        session = self._session
        if session is None or session.session_id != session_id:
            return None

        session.last_heartbeat_at = config.now_cst_iso()
        msg_type = str(payload.get("type") or "").strip().lower()

        if msg_type == "ping":
            return {"type": "pong", "ts": session.last_heartbeat_at}
        if msg_type == "pong":
            return None

        if msg_type in {"hello", "register", "auth"}:
            self.update_device_info(
                session_id,
                device_name=payload.get("device_name"),
                os_name=payload.get("os"),
                capabilities=payload.get("capabilities"),
            )
            return None

        req_id = str(payload.get("id") or "").strip()
        if not req_id:
            return None

        if msg_type == "rpc_stream":
            cb = session.stream_callbacks.get(req_id)
            if cb is not None:
                chunk = payload.get("chunk")
                chunk_data = chunk if isinstance(chunk, dict) else {"delta": chunk}
                try:
                    res = cb(chunk_data)
                    if inspect.isawaitable(res):
                        await res
                except Exception:
                    pass
            return None

        if msg_type == "rpc_response" or "result" in payload or "error" in payload:
            fut = session.pending.pop(req_id, None)
            session.stream_callbacks.pop(req_id, None)
            if fut is None or fut.done():
                return None
            if payload.get("ok") is False or payload.get("error"):
                err_msg = str(payload.get("error") or "PC Companion 执行 RPC 失败")
                fut.set_exception(BridgeRPCError(err_msg))
            else:
                result = payload.get("result")
                fut.set_result(result if result is not None else {})
            return None

        return None

    async def call_pc_rpc(
        self,
        method: str,
        params: dict[str, Any] | None = None,
        timeout: float = 30.0,
        on_stream: StreamCallback | None = None,
    ) -> Any:
        session = self._session
        if session is None:
            raise BridgeOfflineError(
                "PC Companion 个人电脑节点未连接或当前离线，请先在电脑端启动 companion.py。"
            )

        req_id = new_id("rpc")
        loop = asyncio.get_running_loop()
        fut: asyncio.Future[Any] = loop.create_future()
        session.pending[req_id] = fut
        if on_stream is not None:
            session.stream_callbacks[req_id] = on_stream

        envelope = {
            "type": "rpc_request",
            "id": req_id,
            "method": method,
            "params": params or {},
        }
        try:
            async with self._send_lock:
                await session.websocket.send_text(json.dumps(envelope, ensure_ascii=False))
        except Exception as exc:
            session.pending.pop(req_id, None)
            session.stream_callbacks.pop(req_id, None)
            raise BridgeOfflineError(f"向 PC Companion 发送请求失败（连接可能已断开）: {exc}") from exc

        try:
            result = await asyncio.wait_for(fut, timeout=timeout)
            if (
                self._session is session
                and isinstance(result, dict)
                and isinstance(result.get("takeover_active"), bool)
                and method in {"browser_status", "browser_snapshot", "browser_act", "browser_takeover"}
            ):
                self._takeover_active = result["takeover_active"]
            return result
        except asyncio.TimeoutError as exc:
            raise BridgeRPCError(f"PC Companion 执行「{method}」超时（>{timeout:g}s）") from exc
        finally:
            session.pending.pop(req_id, None)
            session.stream_callbacks.pop(req_id, None)

    def get_bridge_status(self) -> dict[str, Any]:
        plain_token = _load_plain_bridge_token()
        session = self._session
        caps = list(session.capabilities) if session else []
        browser_caps = {"browser_isolated", "browser_snapshot", "browser_act", "browser_takeover"}
        browser_ready = bool(session is not None and any(c in browser_caps for c in caps))
        return {
            "connected": session is not None,
            "device_name": session.device_name if session else None,
            "os": session.os if session else None,
            "capabilities": caps,
            "browser_ready": browser_ready,
            "takeover_active": bool(self._takeover_active) if session is not None else False,
            "connected_at": session.connected_at if session else None,
            "last_heartbeat_at": session.last_heartbeat_at if session else None,
            "has_token": bool(plain_token),
            "token_masked": mask_secret(plain_token),
            "ws_url_hint": get_ws_url_hint(),
        }

    def reset_state(self) -> None:
        """Clear in-memory session state (primarily for tests)."""
        self._takeover_active = False
        if self._session is not None:
            self._fail_pending(self._session, BridgeOfflineError("Bridge state reset"))
            self._session = None


bridge_manager = PCBridgeManager()


def get_bridge_status() -> dict[str, Any]:
    return bridge_manager.get_bridge_status()


def set_takeover_active(active: bool) -> None:
    bridge_manager.set_takeover_active(active)


async def disconnect_active_session() -> dict[str, Any]:
    return await bridge_manager.disconnect_active_session()


async def call_pc_rpc(
    method: str,
    params: dict[str, Any] | None = None,
    timeout: float = 30.0,
    on_stream: StreamCallback | None = None,
) -> Any:
    return await bridge_manager.call_pc_rpc(
        method,
        params=params,
        timeout=timeout,
        on_stream=on_stream,
    )
