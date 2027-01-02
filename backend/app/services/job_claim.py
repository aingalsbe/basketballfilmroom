"""Atomic job claims so two Retry clicks cannot start the same paid worker twice."""

from __future__ import annotations

from sqlalchemy import update
from sqlalchemy.orm import Session

from app.models import FilmSession, LiveGameSession, OpponentScout
from app.services.job_recovery import LIVE_GAME_IN_FLIGHT, SCOUT_IN_FLIGHT, SESSION_IN_FLIGHT

LIVE_RETRY_FROM = ("interrupted", "failed")
SESSION_RERUN_BLOCKED = tuple(SESSION_IN_FLIGHT)
SCOUT_RERUN_BLOCKED = tuple(SCOUT_IN_FLIGHT)


def claim_live_game_retry(db: Session, game_id: str) -> bool:
    """Move one interrupted/failed live game to queued. Returns True if this caller won."""
    result = db.execute(
        update(LiveGameSession)
        .where(
            LiveGameSession.id == game_id,
            LiveGameSession.status.in_(LIVE_RETRY_FROM),
        )
        .values(
            status="queued",
            status_message="Retrying Live Game Watcher from saved progress…",
            error_message="",
        )
    )
    db.commit()
    return int(result.rowcount or 0) == 1


def claim_scheduled_live_game_start(db: Session, game_id: str) -> bool:
    result = db.execute(
        update(LiveGameSession)
        .where(
            LiveGameSession.id == game_id,
            LiveGameSession.status == "scheduled",
        )
        .values(
            status="queued",
            phase="WAITING_FOR_STREAM",
            status_message="Coach started watch early — connecting to broadcast stream…",
            error_message="",
        )
    )
    db.commit()
    return int(result.rowcount or 0) == 1


def claim_session_run(db: Session, session_id: str) -> bool:
    result = db.execute(
        update(FilmSession)
        .where(
            FilmSession.id == session_id,
            FilmSession.status.notin_(SESSION_RERUN_BLOCKED),
        )
        .values(
            status="queued",
            progress_pct=5,
            status_message="Queued for Basketball Film Room Swarm...",
            error_message="",
        )
    )
    db.commit()
    return int(result.rowcount or 0) == 1


def claim_scout_run(db: Session, scout_id: str) -> bool:
    result = db.execute(
        update(OpponentScout)
        .where(
            OpponentScout.id == scout_id,
            OpponentScout.status.notin_(SCOUT_RERUN_BLOCKED),
        )
        .values(
            status="queued",
            progress_pct=3,
            status_message="Queued for Opponent Scout film analysis…",
            error_message="",
        )
    )
    db.commit()
    return int(result.rowcount or 0) == 1
