"""FastAPI entrypoint for CourtIQ Basketball Film Room Agent Swarm."""

from __future__ import annotations

from contextlib import asynccontextmanager, suppress
import asyncio
import logging
import re
from fastapi import Depends, FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from starlette.responses import Response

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


def _redact_share_tokens(value: str) -> str:
    return _SHARE_TOKEN_RE.sub(r"\1[redacted]", value)


def _redact_log_arg(arg: object) -> object:
    if isinstance(arg, str):
        return _redact_share_tokens(arg)
    text = str(arg)
    redacted = _redact_share_tokens(text)
    return redacted if redacted != text else arg


class _ShareTokenLogFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        if isinstance(record.msg, str):
            record.msg = _redact_share_tokens(record.msg)
        if isinstance(record.args, tuple):
            record.args = tuple(_redact_log_arg(arg) for arg in record.args)
        elif isinstance(record.args, dict):
            record.args = {key: _redact_log_arg(arg) for key, arg in record.args.items()}
        try:
            message = record.getMessage()
        except Exception:
            return True
        redacted = _redact_share_tokens(message)
        # Keep uvicorn access-record args intact so AccessFormatter can still unpack them.
        if redacted != message and not (isinstance(record.args, tuple) and len(record.args) == 5):
            record.msg = redacted
            record.args = ()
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


_docs_enabled = settings.api_docs_enabled
app = FastAPI(
    title="CourtIQ — Basketball Film Room Agent Swarm",
    version="0.1.0",
    lifespan=lifespan,
    docs_url="/docs" if _docs_enabled else None,
    redoc_url="/redoc" if _docs_enabled else None,
    openapi_url="/openapi.json" if _docs_enabled else None,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origin_list,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.middleware("http")
async def share_security_headers(request: Request, call_next) -> Response:
    response = await call_next(request)
    if request.url.path.startswith("/api/share/"):
        response.headers["X-Robots-Tag"] = "noindex"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["Cache-Control"] = "no-store"
    return response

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
