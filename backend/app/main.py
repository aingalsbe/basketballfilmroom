"""FastAPI entrypoint for CourtIQ Basketball Film Room Agent Swarm."""

from __future__ import annotations

from contextlib import asynccontextmanager, suppress
import asyncio
import logging
import re
from fastapi import Depends, FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.auth import require_user
from app.config import settings
from app.db import init_db
from app.routers import drills, live_games, opponent_scouts, playbook, roster, sessions, settings as settings_router, stats
from app.routers.share import admin_router as share_admin_router
from app.routers.share import public_router as share_public_router
from app.secure_files import chmod_existing_secret_files

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s [%(name)s] %(message)s",
)

_SHARE_TOKEN_RE = re.compile(r"(/(?:api/)?share/)[^/\s?]+", re.IGNORECASE)


class _ShareTokenLogFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        try:
            message = record.getMessage()
        except Exception:
            return True
        redacted = _SHARE_TOKEN_RE.sub(r"\1[redacted]", message)
        if redacted != message:
            record.msg = redacted
            record.args = ()
        if isinstance(record.args, tuple):
            record.args = tuple(
                _SHARE_TOKEN_RE.sub(r"\1[redacted]", arg) if isinstance(arg, str) else arg for arg in record.args
            )
        return True


def _install_share_token_log_filter() -> None:
    token_filter = _ShareTokenLogFilter()
    root = logging.getLogger()
    root.addFilter(token_filter)
    for handler in root.handlers:
        handler.addFilter(token_filter)
    for name in (
        "uvicorn",
        "uvicorn.access",
        "uvicorn.error",
        "fastapi",
        "httpx",
        "httpx2",
        "httpcore",
    ):
        logging.getLogger(name).addFilter(token_filter)


_install_share_token_log_filter()


@asynccontextmanager
async def lifespan(_app: FastAPI):
    init_db()
    chmod_existing_secret_files()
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

_auth = [Depends(require_user)]
app.include_router(roster.router, dependencies=_auth)
app.include_router(drills.router, dependencies=_auth)
app.include_router(playbook.router, dependencies=_auth)
app.include_router(stats.router, dependencies=_auth)
app.include_router(sessions.router, dependencies=_auth)
app.include_router(opponent_scouts.router, dependencies=_auth)
app.include_router(live_games.router, dependencies=_auth)
app.include_router(settings_router.router, dependencies=_auth)
app.include_router(share_admin_router, dependencies=_auth)
app.include_router(share_public_router)


@app.get("/api/health")
def health():
    return {"status": "ok", "service": "courtiq-film-swarm"}
