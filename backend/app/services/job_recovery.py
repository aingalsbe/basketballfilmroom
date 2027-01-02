"""Mark in-flight jobs interrupted after a process restart.

Background swarm / scout / live-watcher tasks live in memory. After a container
restart those workers are gone, but SQLite rows can still say watching or
processing, which leaves the UI spinning forever. Recovery flips those rows to
``interrupted`` so the coach can Retry.
"""

from __future__ import annotations

import logging

from sqlalchemy.orm import Session

from app.models import FilmSession, LiveGameSession, OpponentScout

logger = logging.getLogger(__name__)

INTERRUPTED_STATUS = "interrupted"
INTERRUPTED_MESSAGE = "Interrupted by a server restart."

# Lower-case status values actually stored by the pipelines, plus the uppercase
# names mentioned in the reliability plan.
SESSION_IN_FLIGHT = {
    "queued",
    "slicing",
    "watching",
    "processing",
    "verifying",
    "grading",
    "synthesizing",
}
SCOUT_IN_FLIGHT = {
    "queued",
    "fetching_stream",
    "watching",
    "processing",
    "aggregating",
    "synthesizing",
}
LIVE_GAME_IN_FLIGHT = {
    "queued",
    "watching",
    "processing",
    "finalizing",
}


def _normalized(status: str | None) -> str:
    return (status or "").strip().lower()


def recover_interrupted_jobs(db: Session) -> dict[str, int]:
    """Flip stuck in-flight rows to interrupted. Scheduled live games stay scheduled."""
    counts = {"sessions": 0, "scouts": 0, "live_games": 0}

    for session in db.query(FilmSession).all():
        if _normalized(session.status) in SESSION_IN_FLIGHT:
            session.status = INTERRUPTED_STATUS
            session.status_message = INTERRUPTED_MESSAGE
            session.error_message = INTERRUPTED_MESSAGE
            counts["sessions"] += 1

    for scout in db.query(OpponentScout).all():
        if _normalized(scout.status) in SCOUT_IN_FLIGHT:
            scout.status = INTERRUPTED_STATUS
            scout.status_message = INTERRUPTED_MESSAGE
            scout.error_message = INTERRUPTED_MESSAGE
            counts["scouts"] += 1

    for game in db.query(LiveGameSession).all():
        if _normalized(game.status) in LIVE_GAME_IN_FLIGHT:
            game.status = INTERRUPTED_STATUS
            # Keep the last live phase so Retry can resume the state machine.
            game.status_message = INTERRUPTED_MESSAGE
            game.error_message = INTERRUPTED_MESSAGE
            counts["live_games"] += 1

    if any(counts.values()):
        db.commit()
        logger.warning(
            "Startup recovery marked interrupted jobs: sessions=%d scouts=%d live_games=%d. "
            "Safe for the current single-worker uvicorn deployment; leases are required before adding workers or replicas.",
            counts["sessions"],
            counts["scouts"],
            counts["live_games"],
        )
    return counts
