from __future__ import annotations

import json

from fastapi import APIRouter, Depends, HTTPException, Query, Response, status

from app import config
from app.db.database import get_all_settings, get_conn, get_setting, new_id, set_setting
from app.models.schemas import (
    ProfileUpdateRequest,
    ProviderCreateRequest,
    ProviderUpdateRequest,
    SettingsUpdateRequest,
)
from app.services.llm_router import (
    get_shared_provider_public_info,
    get_today_usage_summary,
    get_user_quota_status,
    load_provider,
    ollama_reachability_hint,
    parse_shared_user_ids,
    test_provider_connection,
)
from app.services.security import decrypt_secret, encrypt_secret, mask_secret, require_auth
from app.services.sft_logger import (
    export_sft_records,
    get_sft_stats,
    is_sft_logging_enabled,
    is_sft_redact_pii_enabled,
)

router = APIRouter(prefix="/api/settings", tags=["settings"], dependencies=[Depends(require_auth)])


def _normalize_share_config(
    *,
    is_admin: bool,
    share_mode: str | None,
    shared_user_ids: list[str] | None,
    default_mode: str = "none",
    default_user_ids: list[str] | None = None,
) -> tuple[str, list[str]]:
    if not is_admin:
        if (share_mode is not None and share_mode != "none") or (
            shared_user_ids is not None and len(shared_user_ids) > 0
        ):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="仅管理员可配置共享 API",
            )
        return "none", []

    mode = share_mode if share_mode is not None else default_mode
    if mode not in {"none", "all", "selected"}:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="无效的共享模式",
        )

    raw_ids = shared_user_ids if shared_user_ids is not None else (default_user_ids or [])
    cleaned_ids: list[str] = []
    seen: set[str] = set()
    for raw_uid in raw_ids:
        try:
            valid_uid = config.validate_user_id(str(raw_uid).strip())
        except ValueError as exc:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"无效的共享目标用户 ID: {raw_uid}",
            ) from exc
        if valid_uid == config.DEFAULT_ADMIN_USER_ID or valid_uid in seen:
            continue
        seen.add(valid_uid)
        cleaned_ids.append(valid_uid)

    if mode == "none":
        cleaned_ids = []
    return mode, cleaned_ids


def _serialize_provider(row: dict, *, is_admin: bool = False) -> dict:
    plain_key = decrypt_secret(row.get("api_key_enc", ""))
    raw_vision = row.get("supports_vision")
    share_mode = (row.get("share_mode") or "none") if is_admin else "none"
    shared_user_ids = (
        parse_shared_user_ids(row.get("shared_user_ids_json")) if is_admin else []
    )
    return {
        "id": row["id"],
        "name": row["name"],
        "protocol": row["protocol"],
        "base_url": row["base_url"],
        "fast_model": row["fast_model"],
        "strong_model": row["strong_model"],
        "is_default": bool(row["is_default"]),
        "enabled": bool(row["enabled"]),
        "supports_vision": None if raw_vision is None else bool(raw_vision),
        "share_mode": share_mode,
        "shared_user_ids": shared_user_ids,
        "has_api_key": bool(plain_key),
        "api_key_masked": mask_secret(plain_key),
        "reachability_hint": ollama_reachability_hint(row["base_url"]) if row["protocol"] == "ollama" else None,
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
    }


def _parse_bool_setting(raw: str | None, fallback: bool = False) -> bool:
    if raw is None or not str(raw).strip():
        return fallback
    return str(raw).strip().lower() in {"1", "true", "yes", "on"}


def _read_memory_doc(path, user_id: str | None = None) -> str:
    config.ensure_user_dirs(user_id)
    return path.read_text(encoding="utf-8")


def _read_profile_md(user_id: str | None = None) -> str:
    return _read_memory_doc(config.get_user_paths(user_id)["profile_path"], user_id=user_id)


@router.get("")
async def get_settings(user: dict = Depends(require_auth)) -> dict:
    uid = user["user_id"]
    is_admin = user.get("role") == "admin"
    raw = get_all_settings(user_id=uid)
    search_key = decrypt_secret(raw.get("search_api_key_enc", ""))
    feishu_secret = decrypt_secret(raw.get("feishu_secret_enc", ""))
    bark_url = decrypt_secret(raw.get("bark_url_enc", ""))
    paths = config.get_user_paths(uid)

    with get_conn() as conn:
        provider_rows = conn.execute(
            "SELECT * FROM llm_providers WHERE user_id = ? ORDER BY is_default DESC, created_at ASC",
            (uid,),
        ).fetchall()

    resp: dict = {
        "search_provider": raw.get("search_provider", "auto"),
        "has_search_key": bool(search_key),
        "search_key_masked": mask_secret(search_key),
        "searxng_base_url": raw.get("searxng_base_url", ""),
        "feishu_webhook_url": raw.get("feishu_webhook_url", ""),
        "has_feishu_secret": bool(feishu_secret),
        "feishu_secret_masked": mask_secret(feishu_secret),
        "has_bark_url": bool(bark_url),
        "bark_url_masked": mask_secret(bark_url),
        "timezone": raw.get("timezone", "Asia/Shanghai"),
        "today_usage": get_today_usage_summary(user_id=uid),
        "quota": get_user_quota_status(user_id=uid),
        "shared_provider": get_shared_provider_public_info(user_id=uid),
        "sft_logging_enabled": is_sft_logging_enabled(),
        "sft_redact_pii": is_sft_redact_pii_enabled(),
        "sft_stats": get_sft_stats(),
        "providers": [_serialize_provider(dict(r), is_admin=is_admin) for r in provider_rows],
        "profile_md": _read_memory_doc(paths["profile_path"], user_id=uid),
        "persona_md": _read_memory_doc(paths["persona_path"], user_id=uid),
        "global_memory_md": _read_memory_doc(paths["global_memory_path"], user_id=uid),
        "memory_files_dir": str(paths["memory_dir"]),
    }
    if is_admin:
        resp["shared_search_enabled"] = _parse_bool_setting(
            get_setting("shared_search_enabled", "false", user_id=config.DEFAULT_ADMIN_USER_ID),
            False,
        )
    return resp


@router.put("")
async def update_settings(
    body: SettingsUpdateRequest,
    user: dict = Depends(require_auth),
) -> dict:
    uid = user["user_id"]
    is_admin = user.get("role") == "admin"
    if body.shared_search_enabled is not None:
        if not is_admin:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="仅管理员可修改共享搜索设置",
            )
        set_setting(
            "shared_search_enabled",
            "true" if body.shared_search_enabled else "false",
            user_id=config.DEFAULT_ADMIN_USER_ID,
        )
    if body.search_provider is not None:
        set_setting("search_provider", body.search_provider, user_id=uid)
    if body.searxng_base_url is not None:
        set_setting("searxng_base_url", body.searxng_base_url.strip(), user_id=uid)
    if body.feishu_webhook_url is not None:
        set_setting("feishu_webhook_url", body.feishu_webhook_url.strip(), user_id=uid)

    if body.clear_search_api_key:
        set_setting("search_api_key_enc", "", user_id=uid)
    elif body.search_api_key is not None and body.search_api_key.strip():
        set_setting("search_api_key_enc", encrypt_secret(body.search_api_key.strip()), user_id=uid)

    if body.clear_feishu_secret:
        set_setting("feishu_secret_enc", "", user_id=uid)
    elif body.feishu_secret is not None and body.feishu_secret.strip():
        set_setting("feishu_secret_enc", encrypt_secret(body.feishu_secret.strip()), user_id=uid)

    if body.clear_bark_url:
        set_setting("bark_url_enc", "", user_id=uid)
    elif body.bark_url is not None and body.bark_url.strip():
        set_setting("bark_url_enc", encrypt_secret(body.bark_url.strip()), user_id=uid)

    if body.sft_logging_enabled is not None:
        set_setting("sft_logging_enabled", "true" if body.sft_logging_enabled else "false", user_id=uid)
    if body.sft_redact_pii is not None:
        set_setting("sft_redact_pii", "true" if body.sft_redact_pii else "false", user_id=uid)

    return await get_settings(user=user)


@router.get("/sft-export")
async def export_sft_dataset_endpoint(
    format: str = Query(default="openai", pattern="^(openai|sharegpt)$"),
    only_succeeded: bool = Query(default=True),
    only_with_tools: bool = Query(default=False),
    include_reasoning: bool = Query(default=False),
    include_metadata: bool = Query(default=False),
) -> Response:
    import json

    records = export_sft_records(
        fmt=format,
        only_succeeded=only_succeeded,
        only_with_tools=only_with_tools,
        include_reasoning=include_reasoning,
        include_metadata=include_metadata,
        dedup=True,
    )
    body = "\n".join(json.dumps(r, ensure_ascii=False) for r in records)
    if body:
        body += "\n"
    day_str = config.now_cst().strftime("%Y%m%d")
    filename = f"mini-muse-sft-{format}-{day_str}.jsonl"
    return Response(
        content=body.encode("utf-8"),
        media_type="application/x-ndjson; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@router.put("/profile")
async def update_profile(body: ProfileUpdateRequest, user: dict = Depends(require_auth)) -> dict:
    uid = user["user_id"]
    target_path = config.ensure_user_dirs(uid)["profile_path"]
    target_path.parent.mkdir(parents=True, exist_ok=True)
    target_path.write_text(body.content, encoding="utf-8")
    try:
        from app.services.memory_engine import index_memory_doc

        index_memory_doc(source_type="profile", source_id="profile", title="用户画像 (profile.md)", path=target_path)
    except Exception:
        pass
    return {"ok": True, "profile_md": body.content}


@router.put("/persona")
async def update_persona(body: ProfileUpdateRequest, user: dict = Depends(require_auth)) -> dict:
    uid = user["user_id"]
    target_path = config.ensure_user_dirs(uid)["persona_path"]
    target_path.parent.mkdir(parents=True, exist_ok=True)
    target_path.write_text(body.content, encoding="utf-8")
    return {"ok": True, "persona_md": body.content}


@router.put("/memory")
async def update_global_memory(body: ProfileUpdateRequest, user: dict = Depends(require_auth)) -> dict:
    uid = user["user_id"]
    target_path = config.ensure_user_dirs(uid)["global_memory_path"]
    target_path.parent.mkdir(parents=True, exist_ok=True)
    target_path.write_text(body.content, encoding="utf-8")
    try:
        from app.services.memory_engine import index_memory_doc

        index_memory_doc(
            source_type="global_memory",
            source_id="global_memory",
            title="全局长期记忆 (memory.md)",
            path=target_path,
        )
    except Exception:
        pass
    return {"ok": True, "global_memory_md": body.content}


@router.post("/providers")
async def create_provider(body: ProviderCreateRequest, user: dict = Depends(require_auth)) -> dict:
    uid = user["user_id"]
    is_admin = user.get("role") == "admin"
    share_mode, shared_user_ids = _normalize_share_config(
        is_admin=is_admin,
        share_mode=body.share_mode,
        shared_user_ids=body.shared_user_ids,
    )
    now = config.now_cst_iso()
    pid = new_id("prov")
    api_key_enc = encrypt_secret(body.api_key.strip()) if body.api_key.strip() else ""
    with get_conn() as conn:
        if body.is_default:
            conn.execute("UPDATE llm_providers SET is_default = 0 WHERE user_id = ?", (uid,))
        supports_vision_db = None if body.supports_vision is None else (1 if body.supports_vision else 0)
        conn.execute(
            """
            INSERT INTO llm_providers
            (id, user_id, name, protocol, base_url, api_key_enc, fast_model, strong_model,
             is_default, enabled, supports_vision, share_mode, shared_user_ids_json, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                pid,
                uid,
                body.name.strip(),
                body.protocol,
                body.base_url.strip(),
                api_key_enc,
                body.fast_model.strip(),
                body.strong_model.strip(),
                1 if body.is_default else 0,
                1 if body.enabled else 0,
                supports_vision_db,
                share_mode,
                json.dumps(shared_user_ids, ensure_ascii=False),
                now,
                now,
            ),
        )
        row = conn.execute(
            "SELECT * FROM llm_providers WHERE id = ? AND user_id = ?",
            (pid, uid),
        ).fetchone()
    return _serialize_provider(dict(row), is_admin=is_admin)


@router.put("/providers/{provider_id}")
async def update_provider(
    provider_id: str,
    body: ProviderUpdateRequest,
    user: dict = Depends(require_auth),
) -> dict:
    uid = user["user_id"]
    is_admin = user.get("role") == "admin"
    now = config.now_cst_iso()
    with get_conn() as conn:
        existing = conn.execute(
            "SELECT * FROM llm_providers WHERE id = ? AND user_id = ?",
            (provider_id, uid),
        ).fetchone()
        if not existing:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="模型服务商不存在")

        current = dict(existing)
        share_mode, shared_user_ids = _normalize_share_config(
            is_admin=is_admin,
            share_mode=body.share_mode,
            shared_user_ids=body.shared_user_ids,
            default_mode=current.get("share_mode") or "none",
            default_user_ids=parse_shared_user_ids(current.get("shared_user_ids_json")),
        )
        api_key_enc = current["api_key_enc"]
        if body.clear_api_key:
            api_key_enc = ""
        elif body.api_key is not None and body.api_key.strip():
            api_key_enc = encrypt_secret(body.api_key.strip())

        is_default = int(body.is_default) if body.is_default is not None else current["is_default"]
        if is_default:
            conn.execute("UPDATE llm_providers SET is_default = 0 WHERE user_id = ?", (uid,))

        if "supports_vision" in body.model_fields_set:
            supports_vision_db = None if body.supports_vision is None else (1 if body.supports_vision else 0)
        else:
            supports_vision_db = current.get("supports_vision")

        conn.execute(
            """
            UPDATE llm_providers SET
                name = ?,
                protocol = ?,
                base_url = ?,
                api_key_enc = ?,
                fast_model = ?,
                strong_model = ?,
                is_default = ?,
                enabled = ?,
                supports_vision = ?,
                share_mode = ?,
                shared_user_ids_json = ?,
                updated_at = ?
            WHERE id = ? AND user_id = ?
            """,
            (
                body.name.strip() if body.name is not None else current["name"],
                body.protocol if body.protocol is not None else current["protocol"],
                body.base_url.strip() if body.base_url is not None else current["base_url"],
                api_key_enc,
                body.fast_model.strip() if body.fast_model is not None else current["fast_model"],
                body.strong_model.strip() if body.strong_model is not None else current["strong_model"],
                is_default,
                int(body.enabled) if body.enabled is not None else current["enabled"],
                supports_vision_db,
                share_mode,
                json.dumps(shared_user_ids, ensure_ascii=False),
                now,
                provider_id,
                uid,
            ),
        )
        row = conn.execute(
            "SELECT * FROM llm_providers WHERE id = ? AND user_id = ?",
            (provider_id, uid),
        ).fetchone()
    return _serialize_provider(dict(row), is_admin=is_admin)


@router.delete("/providers/{provider_id}")
async def delete_provider(provider_id: str, user: dict = Depends(require_auth)) -> dict:
    uid = user["user_id"]
    with get_conn() as conn:
        existing = conn.execute(
            "SELECT id, is_default FROM llm_providers WHERE id = ? AND user_id = ?",
            (provider_id, uid),
        ).fetchone()
        if not existing:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="模型服务商不存在")
        count = conn.execute(
            "SELECT COUNT(*) AS c FROM llm_providers WHERE user_id = ?",
            (uid,),
        ).fetchone()["c"]
        if count <= 1:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="至少保留一个模型服务商配置")
        conn.execute("DELETE FROM llm_providers WHERE id = ? AND user_id = ?", (provider_id, uid))
        if existing["is_default"]:
            conn.execute(
                """
                UPDATE llm_providers SET is_default = 1
                WHERE id = (
                    SELECT id FROM llm_providers WHERE user_id = ? ORDER BY created_at ASC LIMIT 1
                ) AND user_id = ?
                """,
                (uid, uid),
            )
    return {"ok": True}


from app.services.notifier import dispatch_notification


@router.post("/providers/{provider_id}/test")
async def test_provider(provider_id: str, user: dict = Depends(require_auth)) -> dict:
    uid = user["user_id"]
    with get_conn() as conn:
        exists = conn.execute(
            "SELECT id FROM llm_providers WHERE id = ? AND user_id = ?",
            (provider_id, uid),
        ).fetchone()
    if not exists:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="模型服务商不存在")
    try:
        provider = load_provider(provider_id)
    except Exception as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    return await test_provider_connection(provider)


@router.post("/notifications/test")
async def test_notifications() -> dict:
    now_human = config.now_cst_human()
    res = await dispatch_notification(
        title="BangBoom 通知连通性测试",
        markdown_body=f"恭喜！你的 **BangBoom** 推送通道已成功连通。\n\n测试时间：`{now_human}`",
        plain_body=f"BangBoom 推送通道测试成功（{now_human}）",
        channels=["feishu", "bark"],
        link_url=config.APP_PUBLIC_URL,
        color="green",
    )
    return {
        "ok": res["succeeded_external"] > 0,
        **res,
    }
