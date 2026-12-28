from __future__ import annotations

import asyncio
import json

from fastapi import APIRouter, Depends, WebSocket, WebSocketDisconnect

from app import config
from app.services.pc_bridge import (
    bridge_manager,
    disconnect_active_session,
    get_bridge_status,
    get_ws_url_hint,
    resolve_bridge_token,
    rotate_bridge_token,
)
from app.services.security import mask_secret, require_auth

router = APIRouter(prefix="/api/bridge", tags=["bridge"])


@router.get("/status")
async def bridge_status(user: dict = Depends(require_auth)) -> dict:
    return get_bridge_status(user_id=user["user_id"])


@router.post("/token")
async def bridge_rotate_token(user: dict = Depends(require_auth)) -> dict:
    token = rotate_bridge_token(user_id=user["user_id"])
    return {
        "token": token,
        "token_masked": mask_secret(token),
        "ws_url_hint": get_ws_url_hint(),
    }


@router.post("/disconnect")
async def bridge_disconnect(user: dict = Depends(require_auth)) -> dict:
    return await disconnect_active_session(user_id=user["user_id"])


def _extract_ws_token(websocket: WebSocket) -> str:
    q_token = (websocket.query_params.get("token") or "").strip()
    if q_token:
        return q_token
    auth_header = (websocket.headers.get("authorization") or "").strip()
    if auth_header.lower().startswith("bearer "):
        return auth_header[7:].strip()
    return ""


@router.websocket("/ws")
async def bridge_websocket(websocket: WebSocket) -> None:
    await websocket.accept()

    token = _extract_ws_token(websocket)
    device_name = (websocket.query_params.get("device_name") or "").strip() or "PC Companion"
    os_name = (websocket.query_params.get("os") or "").strip() or "unknown"
    capabilities: object = websocket.query_params.get("capabilities")

    if not token:
        try:
            raw_auth = await asyncio.wait_for(websocket.receive_text(), timeout=10.0)
            auth_msg = json.loads(raw_auth)
            if not isinstance(auth_msg, dict) or auth_msg.get("type") not in {"auth", "hello", "register"}:
                raise ValueError("Invalid auth frame")
            token = str(auth_msg.get("token") or "").strip()
            device_name = str(auth_msg.get("device_name") or device_name).strip()
            os_name = str(auth_msg.get("os") or os_name).strip()
            if "capabilities" in auth_msg:
                capabilities = auth_msg.get("capabilities")
        except Exception:
            try:
                await websocket.send_json({"type": "error", "detail": "Bridge authentication required"})
            except Exception:
                pass
            await websocket.close(code=4001, reason="Unauthorized")
            return

    owner_uid = resolve_bridge_token(token)
    if not owner_uid:
        try:
            await websocket.send_json({"type": "error", "detail": "Invalid bridge token"})
        except Exception:
            pass
        await websocket.close(code=4001, reason="Invalid bridge token")
        return

    with config.user_scope(owner_uid):
        session = await bridge_manager.register_connection(
            websocket,
            device_name=device_name,
            os_name=os_name,
            capabilities=capabilities,
            user_id=owner_uid,
        )

        try:
            await websocket.send_json(
                {
                    "type": "auth_ok",
                    "session_id": session.session_id,
                    "ts": config.now_cst_iso(),
                }
            )
            while True:
                raw_text = await websocket.receive_text()
                try:
                    payload = json.loads(raw_text)
                except json.JSONDecodeError:
                    continue
                if not isinstance(payload, dict):
                    continue
                reply = await bridge_manager.handle_incoming_message(
                    session.session_id,
                    payload,
                    user_id=owner_uid,
                )
                if reply is not None:
                    await websocket.send_json(reply)
        except (WebSocketDisconnect, asyncio.CancelledError):
            pass
        finally:
            await bridge_manager.unregister_connection(session.session_id, user_id=owner_uid)
