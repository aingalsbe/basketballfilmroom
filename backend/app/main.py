"""FastAPI entrypoint for CourtIQ Basketball Film Room Agent Swarm."""

from __future__ import annotations

from contextlib import asynccontextmanager, suppress
import asyncio
import logging
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.config import settings
from app.db import SessionLocal, init_db
from app.routers import drills, live_games, opponent_scouts, playbook, roster, sessions, settings as settings_router, stats
from app.services.job_recovery import recover_interrupted_jobs

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s [%(name)s] %(message)s",
)


@asynccontextmanager
async def lifespan(_app: FastAPI):
    init_db()
    with SessionLocal() as db:
        recover_interrupted_jobs(db)
    scheduler_task = asyncio.create_task(live_games.live_game_scheduler_loop(30.0))
    try:
        yield
    finally:
        scheduler_task.cancel()
        with suppress(asyncio.CancelledError):
            await scheduler_task


app = FastAPI(
    title="CourtIQ — Basketball Film Room Agent Swarm",
    version="0.1.0",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origin_list,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(roster.router)
app.include_router(drills.router)
app.include_router(playbook.router)
app.include_router(stats.router)
app.include_router(sessions.router)
app.include_router(opponent_scouts.router)
app.include_router(live_games.router)
app.include_router(settings_router.router)


@app.get("/api/health")
def health():
    return {"status": "ok", "service": "courtiq-film-swarm"}
