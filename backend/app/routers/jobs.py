from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel, Field

from app.db.database import get_conn
from app.services.scheduled_jobs import (
    DEFAULT_MAX_STEPS,
    DEFAULT_MAX_TOKENS_PER_RUN,
    create_scheduled_job,
    delete_scheduled_job,
    get_scheduled_job,
    list_scheduled_jobs,
    run_scheduled_job,
    update_scheduled_job,
)
from app.services.security import require_auth

router = APIRouter(prefix="/api/jobs", tags=["jobs"], dependencies=[Depends(require_auth)])


class ScheduledJobCreateRequest(BaseModel):
    name: str = Field(..., min_length=1, max_length=120)
    prompt: str = Field(..., min_length=1, max_length=4000)
    cron_expr: str = Field(..., min_length=5, max_length=80)
    space_id: str | None = None
    enabled: bool = True
    notify_channels: list[Literal["feishu", "bark", "web"]] = Field(
        default_factory=lambda: ["feishu", "bark", "web"]
    )
    notify_on_change_only: bool = False
    max_tokens_per_run: int = Field(default=DEFAULT_MAX_TOKENS_PER_RUN, ge=2000, le=100000)
    max_steps: int = Field(default=DEFAULT_MAX_STEPS, ge=1, le=12)


class ScheduledJobUpdateRequest(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=120)
    prompt: str | None = Field(default=None, min_length=1, max_length=4000)
    cron_expr: str | None = Field(default=None, min_length=5, max_length=80)
    space_id: str | None = None
    enabled: bool | None = None
    notify_channels: list[Literal["feishu", "bark", "web"]] | None = None
    notify_on_change_only: bool | None = None
    max_tokens_per_run: int | None = Field(default=None, ge=2000, le=100000)
    max_steps: int | None = Field(default=None, ge=1, le=12)


def _assert_space_owned(space_id: str | None, uid: str) -> str | None:
    clean = (space_id or "").strip() or None
    if clean == "main":
        return None
    if clean:
        with get_conn() as conn:
            exists = conn.execute(
                "SELECT id FROM spaces WHERE id = ? AND user_id = ?",
                (clean, uid),
            ).fetchone()
        if not exists:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="目标空间不存在")
    return clean


def _assert_job_owned(job_id: str, uid: str) -> None:
    with get_conn() as conn:
        exists = conn.execute(
            "SELECT id FROM scheduled_jobs WHERE id = ? AND user_id = ?",
            (job_id, uid),
        ).fetchone()
    if not exists:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="定时任务不存在")


@router.get("")
async def api_list_jobs(
    space_id: str | None = Query(default=None),
    enabled_only: bool = Query(default=False),
    user: dict = Depends(require_auth),
) -> dict:
    clean_space = _assert_space_owned(space_id, user["user_id"])
    return {"jobs": list_scheduled_jobs(space_id=clean_space, enabled_only=enabled_only)}


@router.post("")
async def api_create_job(
    body: ScheduledJobCreateRequest,
    user: dict = Depends(require_auth),
) -> dict:
    clean_space = _assert_space_owned(body.space_id, user["user_id"])
    try:
        return create_scheduled_job(
            name=body.name,
            prompt=body.prompt,
            cron_expr=body.cron_expr,
            space_id=clean_space,
            enabled=body.enabled,
            notify_channels=list(body.notify_channels),
            notify_on_change_only=body.notify_on_change_only,
            max_tokens_per_run=body.max_tokens_per_run,
            max_steps=body.max_steps,
        )
    except LookupError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc


@router.patch("/{job_id}")
async def api_update_job(
    job_id: str,
    body: ScheduledJobUpdateRequest,
    user: dict = Depends(require_auth),
) -> dict:
    uid = user["user_id"]
    _assert_job_owned(job_id, uid)
    fields = body.model_fields_set
    target_space: str | None = ...  # type: ignore[assignment]
    if "space_id" in fields:
        target_space = _assert_space_owned(body.space_id, uid)
    try:
        return update_scheduled_job(
            job_id,
            name=body.name if "name" in fields else None,
            prompt=body.prompt if "prompt" in fields else None,
            cron_expr=body.cron_expr if "cron_expr" in fields else None,
            space_id=target_space,  # type: ignore[arg-type]
            enabled=body.enabled if "enabled" in fields else None,
            notify_channels=list(body.notify_channels) if ("notify_channels" in fields and body.notify_channels is not None) else None,
            notify_on_change_only=body.notify_on_change_only if "notify_on_change_only" in fields else None,
            max_tokens_per_run=body.max_tokens_per_run if "max_tokens_per_run" in fields else None,
            max_steps=body.max_steps if "max_steps" in fields else None,
        )
    except LookupError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc


@router.post("/{job_id}/run")
async def api_run_job_now(job_id: str, user: dict = Depends(require_auth)) -> dict:
    _assert_job_owned(job_id, user["user_id"])
    try:
        run_res = await run_scheduled_job(job_id, force_notify=True)
    except LookupError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    return {"job": get_scheduled_job(job_id), "run": run_res}


@router.delete("/{job_id}")
async def api_delete_job(job_id: str, user: dict = Depends(require_auth)) -> dict:
    _assert_job_owned(job_id, user["user_id"])
    deleted = delete_scheduled_job(job_id)
    if not deleted:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="定时任务不存在")
    return deleted
