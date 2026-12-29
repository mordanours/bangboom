from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app import config
from app.db.database import get_conn, init_db
from app.routers import activity, artifacts, auth, bridge, chat, connectors, jobs, progress, reminders, settings, spaces, tools, vault
from app.services import agent_runner
from app.services.scheduler import scheduler_loop


def _cleanup_stranded_tasks() -> None:
    now = config.now_cst_iso()
    with get_conn() as conn:
        conn.execute(
            """
            UPDATE tasks
            SET status = 'failed',
                error_text = '服务重启导致任务中断，已自动结束',
                finished_at = ?
            WHERE status = 'running'
            """,
            (now,),
        )
        conn.execute(
            """
            UPDATE tasks
            SET status = 'succeeded',
                finished_at = COALESCE(finished_at, ?)
            WHERE status = 'waiting_approval'
              AND NOT EXISTS (
                  SELECT 1 FROM approvals a
                  WHERE a.task_id = tasks.id
                    AND a.user_id = tasks.user_id
                    AND a.status = 'pending'
              )
            """,
            (now,),
        )


@asynccontextmanager
async def lifespan(_app: FastAPI):
    init_db()
    _cleanup_stranded_tasks()
    stop_event = asyncio.Event()
    sched_task = asyncio.create_task(scheduler_loop(stop_event, interval_seconds=15.0))
    try:
        yield
    finally:
        stop_event.set()
        sched_task.cancel()
        try:
            await sched_task
        except asyncio.CancelledError:
            pass
        await agent_runner.cancel_background_tasks()


app = FastAPI(
    title="BangBoom API",
    version="0.2.0",
    description="个人版 BangBoom Phase 1 & Phase 2 后端控制网关",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.get("/api/health")
async def health() -> dict:
    return {
        "ok": True,
        "service": "mini-muse-api",
        "timezone": "Asia/Shanghai",
        "now_cst": config.now_cst_iso(),
    }


app.include_router(auth.router)
app.include_router(settings.router)
app.include_router(chat.router)
app.include_router(spaces.router)
app.include_router(artifacts.router)
app.include_router(reminders.router)
app.include_router(activity.router)
app.include_router(progress.router)
app.include_router(vault.router)
app.include_router(bridge.router)
app.include_router(connectors.router)
app.include_router(jobs.router)
app.include_router(tools.router)
