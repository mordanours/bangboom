from __future__ import annotations

from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel, Field

from app.db.database import get_conn
from app.services import progress_store
from app.services.security import require_auth

router = APIRouter(prefix="/api/progress", tags=["progress"], dependencies=[Depends(require_auth)])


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


class PlanCreateBody(BaseModel):
    title: str = Field(..., min_length=1, max_length=120)
    goal: str = ""
    steps: list[Any] = Field(..., min_length=1)
    archive_previous: bool = True
    space_id: str | None = None


class StepUpdateBody(BaseModel):
    step: int | str
    status: Literal["pending", "in_progress", "done", "failed", "skipped"]
    summary: str | None = None
    mistake: str | None = None
    lesson: str | None = None
    scope: Literal["project", "global"] = "project"


class LessonCreateBody(BaseModel):
    mistake: str = ""
    rule: str = ""
    task_title: str = ""
    step_title: str = ""
    scope: Literal["project", "global"] = "project"
    space_id: str | None = None


@router.get("")
async def get_progress() -> dict:
    return progress_store.build_snapshot()


@router.post("/plan")
async def create_plan(body: PlanCreateBody, user: dict = Depends(require_auth)) -> dict:
    clean_space = _assert_space_owned(body.space_id, user["user_id"])
    try:
        return progress_store.set_plan(
            title=body.title,
            goal=body.goal,
            steps=body.steps,
            archive_previous=body.archive_previous,
            space_id=clean_space,
        )
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc


@router.patch("/step")
async def update_step(body: StepUpdateBody) -> dict:
    try:
        return progress_store.update_step(
            step=body.step,
            status=body.status,
            summary=body.summary,
            mistake=body.mistake,
            lesson=body.lesson,
            scope=body.scope,
        )
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc


@router.post("/archive")
async def archive_active() -> dict:
    return progress_store.archive_active_plan()


@router.get("/lessons")
async def list_lessons(include_resolved: bool = Query(default=False)) -> dict:
    return {"lessons": progress_store.get_lessons(include_resolved=include_resolved)}


@router.post("/lessons")
async def add_lesson(body: LessonCreateBody, user: dict = Depends(require_auth)) -> dict:
    clean_space = _assert_space_owned(body.space_id, user["user_id"])
    try:
        res = progress_store.record_lesson(
            mistake=body.mistake,
            rule=body.rule,
            task_title=body.task_title,
            step_title=body.step_title,
            scope=body.scope,
            space_id=clean_space,
        )
        return res["snapshot"]
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc


@router.patch("/lessons/{lesson_id}")
async def toggle_lesson(lesson_id: str) -> dict:
    return progress_store.toggle_lesson_resolved(lesson_id)


@router.delete("/lessons/{lesson_id}")
async def remove_lesson(lesson_id: str) -> dict:
    return progress_store.delete_lesson(lesson_id)


@router.post("/lessons/clear-resolved")
async def clear_resolved() -> dict:
    return progress_store.clear_resolved_lessons()
