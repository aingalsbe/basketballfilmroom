"""Live Game Watcher & Automated XLSX BoxScore/PlayByPlay Exporter API endpoints."""

from __future__ import annotations

import asyncio
import datetime as dt
import logging
import shutil
import threading
from collections import defaultdict, deque
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException
from fastapi.responses import FileResponse
from sqlalchemy.orm import Session

from app.config import settings
from app.db import SessionLocal, get_db
from app.models import AppSetting, LiveGameSession, Player
from app.schemas import (
    LiveGameCreate,
    LiveGameDetailOut,
    LiveGameJerseysUpdateRequest,
    LiveGameListItem,
    LiveGamePhaseOverrideRequest,
    LivePbPEventMutation,
    LiveStreamInspectRequest,
    LiveStreamInspectResponse,
)
from app.services.google_workspace import GoogleWorkspacePublisher, extract_google_api_error
from app.services.live_game_watcher import LiveGameWatcherEngine
from app.services.live_game_xlsx import (
    build_live_game_box_score,
    build_live_game_xlsx_filenames,
    format_local_datetime,
    format_local_time_hm,
    format_player_label,
    generate_live_game_xlsx_files,
    sanitize_stream_title_prefix,
)
from app.services.job_claim import claim_live_game_retry, claim_scheduled_live_game_start
from app.services.live_stream_capture import inspect_live_stream_url
from app.services.opponent_scout_profiles import normalize_jersey_number

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api/live-games", tags=["live-games"])

# In-process override queues for actively running live watcher sessions
_PHASE_OVERRIDE_QUEUES: dict[str, deque[tuple[str, int | None]]] = defaultdict(deque)
_JERSEY_REMAP_QUEUES: dict[str, deque[dict[str, Any]]] = defaultdict(deque)
_ACTIVE_WATCHER_IDS: set[str] = set()
_WATCHER_START_LOCK = threading.Lock()


def _claim_watcher_slot(game_id: str) -> bool:
    with _WATCHER_START_LOCK:
        if game_id in _ACTIVE_WATCHER_IDS:
            return False
        _ACTIVE_WATCHER_IDS.add(game_id)
        return True


def _clear_live_game_queues(game_id: str) -> None:
    _PHASE_OVERRIDE_QUEUES.pop(game_id, None)
    _JERSEY_REMAP_QUEUES.pop(game_id, None)


def _live_game_dir(game_id: str) -> Path:
    d = settings.storage_path / "live_games" / game_id
    d.mkdir(parents=True, exist_ok=True)
    return d


def _get_setting(db: Session, key: str, default: str) -> str:
    row = db.get(AppSetting, key)
    return row.value.strip() if (row and row.value and row.value.strip()) else default


def _load_active_roster_dicts(db: Session) -> list[dict[str, Any]]:
    rows = db.query(Player).filter(Player.active == True).order_by(Player.game_jersey.asc()).all()  # noqa: E712
    return [
        {
            "id": p.id,
            "full_name": p.full_name,
            "game_jersey": p.game_jersey,
            "position": p.position,
            "visual_notes": p.visual_notes,
        }
        for p in rows
    ]


def _recompute_box_and_xlsx(game: LiveGameSession, db: Session) -> tuple[Path, Path, str, str]:
    roster_players = _load_active_roster_dicts(db)
    events = list(game.events_json or [])
    start_hm = format_local_time_hm(game.tip_off_at, game.timezone_name)
    end_hm = format_local_time_hm(game.ended_at, game.timezone_name)
    box = build_live_game_box_score(
        our_team_name=game.our_team_name,
        opponent_name=game.opponent_name,
        game_date=game.game_date,
        start_time_hm=start_hm,
        end_time_hm=end_hm,
        events=events,
        roster_players=roster_players,
        starting_five=list(game.starting_five_json or []),
        active_lineup=list(game.active_lineup_json or []),
        quarter_length_min=game.quarter_length_min or 8,
    )
    game.box_score_json = box
    game.our_score = int(box.get("our_score") or 0)
    game.opponent_score = int(box.get("opponent_score") or 0)

    box_path, pbp_path, box_name, pbp_name = generate_live_game_xlsx_files(
        output_dir=_live_game_dir(game.id) / "exports",
        file_prefix=game.file_prefix or game.title,
        game_date=game.game_date,
        our_team_name=game.our_team_name,
        opponent_name=game.opponent_name,
        events=events,
        box_score=box,
    )
    game.box_xlsx_filename = box_name
    game.pbp_xlsx_filename = pbp_name
    game.box_xlsx_path = str(box_path)
    game.pbp_xlsx_path = str(pbp_path)
    return box_path, pbp_path, box_name, pbp_name


async def _run_live_game_worker(game_id: str) -> None:
    if not _claim_watcher_slot(game_id):
        logger.warning("Refusing duplicate live-game worker for %s", game_id)
        return
    db = SessionLocal()
    resume: dict[str, Any] = {}
    try:
        game = db.get(LiveGameSession, game_id)
        if not game:
            return
        roster_players = _load_active_roster_dicts(db)
        work_dir = _live_game_dir(game_id)

        stream_url = game.stream_url
        source_kind = game.source_kind
        resolved_stream_url = game.resolved_stream_url
        is_live_stream = bool(game.is_live_stream)
        file_prefix = game.file_prefix or game.title
        game_date = game.game_date
        our_team_name = game.our_team_name
        our_color = game.our_jersey_color
        opponent_name = game.opponent_name
        opp_color = game.opponent_jersey_color
        quarter_length_min = game.quarter_length_min or 8
        timezone_name = game.timezone_name or settings.local_timezone
        starting_five = list(game.starting_five_json or [])
        auto_upload_drive = bool(game.auto_upload_drive)
        resume = {
            "events": list(game.events_json or []),
            "active_lineup": list(game.active_lineup_json or starting_five),
            "phase": game.phase,
            "current_period": game.current_period,
            "our_score": game.our_score,
            "opponent_score": game.opponent_score,
            "scoreboard_left_team": game.scoreboard_left_team,
            "chunks_processed": game.chunks_processed,
            "live_chunks_charted": game.live_chunks_charted,
            "ignored_warmup_chunks": game.ignored_warmup_chunks,
            "estimated_cost_usd": float(game.estimated_cost_usd or 0.0),
            "cost_incomplete": bool(getattr(game, "cost_incomplete", False)),
            "tip_off_at": game.tip_off_at,
            "ended_at": game.ended_at,
            "checkpoint": dict(game.checkpoint_json or {}),
        }
    finally:
        db.close()

    def _on_update(updates: dict[str, Any]) -> None:
        udb = SessionLocal()
        try:
            row = udb.get(LiveGameSession, game_id)
            if not row:
                return
            for k, v in updates.items():
                if hasattr(row, k):
                    setattr(row, k, v)
            udb.commit()
        finally:
            udb.close()

    def _pop_override() -> tuple[str, int | None] | None:
        q = _PHASE_OVERRIDE_QUEUES.get(game_id)
        if q:
            return q.popleft()
        return None

    def _pop_jersey_remap() -> dict[str, Any] | None:
        q = _JERSEY_REMAP_QUEUES.get(game_id)
        if q:
            return q.popleft()
        return None

    engine = LiveGameWatcherEngine()
    try:
        await engine.run_session(
            game_id=game_id,
            stream_url=stream_url,
            source_kind=source_kind,
            resolved_stream_url=resolved_stream_url,
            is_live_stream=is_live_stream,
            file_prefix=file_prefix,
            game_date=game_date,
            our_team_name=our_team_name,
            our_color=our_color,
            opponent_name=opponent_name,
            opp_color=opp_color,
            quarter_length_min=quarter_length_min,
            timezone_name=timezone_name,
            roster_players=roster_players,
            starting_five=starting_five,
            auto_upload_drive=auto_upload_drive,
            work_dir=work_dir,
            on_update=_on_update,
            pop_override=_pop_override,
            pop_jersey_remap=_pop_jersey_remap,
            resume=resume,
        )
    except Exception as exc:
        logger.exception("Live game watcher failed for %s", game_id)
        engine.gemini.log_job_usage("live_game", game_id)
        prior_cost = float(resume.get("estimated_cost_usd") or 0.0)
        _on_update(
            {
                "status": "failed",
                "status_message": "Live Game Watcher failed.",
                "error_message": f"{type(exc).__name__}: {exc}",
                "estimated_cost_usd": round(prior_cost + float(engine.gemini.total_cost_usd or 0.0), 4),
                "cost_incomplete": bool(resume.get("cost_incomplete") or engine.gemini.cost_incomplete),
            }
        )
    finally:
        _ACTIVE_WATCHER_IDS.discard(game_id)
        _PHASE_OVERRIDE_QUEUES.pop(game_id, None)
        _JERSEY_REMAP_QUEUES.pop(game_id, None)


def _as_utc(value: dt.datetime | None) -> dt.datetime | None:
    if value is None:
        return None
    if value.tzinfo is None:
        return value.replace(tzinfo=dt.timezone.utc)
    return value.astimezone(dt.timezone.utc)


def _parse_scheduled_start_utc(raw: str, tz_name: str = "America/Chicago") -> dt.datetime | None:
    """Parse an optional ISO scheduled tip-off string into a timezone-aware UTC datetime."""
    cleaned = (raw or "").strip()
    if not cleaned:
        return None
    iso = cleaned.replace("Z", "+00:00")
    try:
        parsed = dt.datetime.fromisoformat(iso)
    except ValueError as exc:
        raise HTTPException(
            status_code=400,
            detail=f"Invalid scheduled_start_at format '{cleaned}'. Expected ISO date/time like '2027-01-01T19:00'.",
        ) from exc
    if parsed.tzinfo is None:
        try:
            local_tz = ZoneInfo(tz_name or "America/Chicago")
        except Exception:
            local_tz = ZoneInfo("America/Chicago")
        parsed = parsed.replace(tzinfo=local_tz)
    return parsed.astimezone(dt.timezone.utc)


def _format_local_schedule_label(ts_utc: dt.datetime, tz_name: str) -> str:
    try:
        tz = ZoneInfo(tz_name or "America/Chicago")
    except Exception:
        tz = ZoneInfo("America/Chicago")
    local_dt = _as_utc(ts_utc).astimezone(tz)  # type: ignore[union-attr]
    return local_dt.strftime("%b %d, %Y %I:%M %p %Z")


def check_and_wake_scheduled_live_games(
    now_utc: dt.datetime | None = None,
    spawn_task: bool = True,
) -> list[str]:
    """Wake any scheduled LiveGameSession whose tip-off is within live_wake_lead_minutes.

    Safe across container restarts because schedule state lives in SQLite.
    Returns list of game IDs woken on this tick.
    """
    now = _as_utc(now_utc) or dt.datetime.now(dt.timezone.utc)
    lead = dt.timedelta(minutes=max(0, int(settings.live_wake_lead_minutes or 10)))
    wake_cutoff = now + lead
    woken_ids: list[str] = []

    db = SessionLocal()
    try:
        scheduled_games = (
            db.query(LiveGameSession)
            .filter(LiveGameSession.status == "scheduled")
            .all()
        )
        for game in scheduled_games:
            sched_utc = _as_utc(game.scheduled_start_at)
            if sched_utc is None or sched_utc <= wake_cutoff:
                if game.id in _ACTIVE_WATCHER_IDS:
                    continue
                game.status = "queued"
                game.phase = "WAITING_FOR_STREAM"
                game.status_message = "Scheduled wake time reached — connecting to broadcast stream…"
                woken_ids.append(game.id)
        if woken_ids:
            db.commit()
    finally:
        db.close()

    if spawn_task and woken_ids:
        try:
            loop = asyncio.get_running_loop()
            for gid in woken_ids:
                logger.info("Auto-waking scheduled LiveGameSession %s", gid)
                loop.create_task(_run_live_game_worker(gid))
        except RuntimeError:
            logger.debug("No running event loop to spawn woken live game workers: %s", woken_ids)

    return woken_ids


async def live_game_scheduler_loop(poll_interval_sec: float = 30.0) -> None:
    """Lightweight FastAPI lifespan loop that wakes scheduled live games 10 minutes before tip-off."""
    while True:
        try:
            check_and_wake_scheduled_live_games(spawn_task=True)
        except Exception:
            logger.exception("Live game scheduler tick failed")
        await asyncio.sleep(poll_interval_sec)


@router.post("/inspect", response_model=LiveStreamInspectResponse)
async def inspect_live_stream(payload: LiveStreamInspectRequest):
    try:
        return await asyncio.to_thread(inspect_live_stream_url, payload.stream_url)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"Could not inspect stream URL: {exc}") from exc


@router.get("", response_model=list[LiveGameListItem])
def list_live_games(db: Session = Depends(get_db)):
    return db.query(LiveGameSession).order_by(LiveGameSession.created_at.desc()).all()


@router.post("", response_model=LiveGameDetailOut, status_code=201)
async def create_and_start_live_game(
    payload: LiveGameCreate,
    background_tasks: BackgroundTasks,
    db: Session = Depends(get_db),
):
    # Inspect stream URL (non-fatal fallback so scheduled/custom links still start cleanly)
    inspected: LiveStreamInspectResponse | None = None
    try:
        inspected = await asyncio.to_thread(inspect_live_stream_url, payload.stream_url)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        logger.warning("Live stream pre-inspect warning for %s: %s", payload.stream_url, exc)

    tz_name = (payload.timezone_name or settings.local_timezone).strip() or "America/Chicago"
    try:
        today_local = dt.datetime.now(ZoneInfo(tz_name)).strftime("%Y-%m-%d")
    except Exception:
        today_local = dt.datetime.now(ZoneInfo("America/Chicago")).strftime("%Y-%m-%d")
        tz_name = "America/Chicago"

    scheduled_utc = _parse_scheduled_start_utc(payload.scheduled_start_at, tz_name)
    now_utc = dt.datetime.now(dt.timezone.utc)
    lead_min = max(0, int(settings.live_wake_lead_minutes or 10))
    should_sleep_until_schedule = bool(
        scheduled_utc is not None
        and scheduled_utc > (now_utc + dt.timedelta(minutes=lead_min))
    )

    game_date = (payload.game_date or (inspected.game_date if inspected else "") or today_local).strip()
    title = (
        payload.title.strip()
        or (inspected.title if inspected and inspected.title else "")
        or f"{payload.our_team_name.strip()} vs {payload.opponent_name.strip()}"
    )
    file_prefix = sanitize_stream_title_prefix(
        payload.file_prefix.strip() or (inspected.suggested_file_prefix if inspected else "") or title,
        payload.our_team_name.strip(),
        payload.opponent_name.strip(),
    )
    box_name, pbp_name = build_live_game_xlsx_filenames(
        file_prefix=file_prefix,
        game_date=game_date,
        our_team_name=payload.our_team_name.strip(),
        opponent_name=payload.opponent_name.strip(),
    )
    starters = [normalize_jersey_number(j) for j in payload.starting_five if normalize_jersey_number(j)][:5]

    if should_sleep_until_schedule and scheduled_utc is not None:
        wake_utc = scheduled_utc - dt.timedelta(minutes=lead_min)
        initial_status = "scheduled"
        initial_phase = "SCHEDULED"
        initial_msg = (
            f"Scheduled for {_format_local_schedule_label(scheduled_utc, tz_name)} — "
            f"sleeping at $0 cost until {_format_local_schedule_label(wake_utc, tz_name)} ({lead_min} min before tip-off)."
        )
    else:
        initial_status = "queued"
        initial_phase = "WAITING_FOR_STREAM"
        initial_msg = "Queued — launching Live Game Watcher…"

    game = LiveGameSession(
        title=title,
        file_prefix=file_prefix,
        game_date=game_date,
        scheduled_start_at=scheduled_utc,
        stream_url=payload.stream_url.strip(),
        source_kind=inspected.source_kind if inspected else "hudl_fan",
        resolved_stream_url=inspected.resolved_stream_url if inspected else "",
        is_live_stream=inspected.is_live if inspected else True,
        our_team_name=payload.our_team_name.strip(),
        our_jersey_color=payload.our_jersey_color.strip(),
        opponent_name=payload.opponent_name.strip(),
        opponent_jersey_color=payload.opponent_jersey_color.strip(),
        quarter_length_min=payload.quarter_length_min,
        timezone_name=tz_name,
        starting_five_json=starters,
        active_lineup_json=starters,
        auto_upload_drive=payload.auto_upload_drive,
        status=initial_status,
        phase=initial_phase,
        status_message=initial_msg,
        box_xlsx_filename=box_name,
        pbp_xlsx_filename=pbp_name,
        events_json=[],
    )
    db.add(game)
    db.commit()
    db.refresh(game)

    if not should_sleep_until_schedule:
        background_tasks.add_task(_run_live_game_worker, game.id)
    return game


@router.get("/{game_id}", response_model=LiveGameDetailOut)
def get_live_game(game_id: str, db: Session = Depends(get_db)):
    game = db.get(LiveGameSession, game_id)
    if not game:
        raise HTTPException(status_code=404, detail="Live game session not found.")
    return game


@router.post("/{game_id}/retry", response_model=LiveGameDetailOut)
def retry_interrupted_live_game(
    game_id: str,
    background_tasks: BackgroundTasks,
    db: Session = Depends(get_db),
):
    """Resume an interrupted or failed live watcher without wiping saved plays."""
    game = db.get(LiveGameSession, game_id)
    if not game:
        raise HTTPException(status_code=404, detail="Live game session not found.")
    if game_id in _ACTIVE_WATCHER_IDS:
        raise HTTPException(status_code=409, detail="Live game watcher is already running.")
    if game.status == "stopped":
        raise HTTPException(status_code=409, detail="Stopped games cannot be retried. Use End & Export or start a new watch.")
    if not claim_live_game_retry(db, game_id):
        db.refresh(game)
        raise HTTPException(
            status_code=409,
            detail=f"Live game is '{game.status}' and cannot be retried.",
        )
    _clear_live_game_queues(game_id)
    db.refresh(game)
    background_tasks.add_task(_run_live_game_worker, game.id)
    return game


@router.post("/{game_id}/start-now", response_model=LiveGameDetailOut)
def start_scheduled_live_game_now(
    game_id: str,
    background_tasks: BackgroundTasks,
    db: Session = Depends(get_db),
):
    """Immediately wake a scheduled game (e.g., if JV finishes early and Varsity tips ahead of schedule)."""
    game = db.get(LiveGameSession, game_id)
    if not game:
        raise HTTPException(status_code=404, detail="Live game session not found.")
    if game_id in _ACTIVE_WATCHER_IDS:
        raise HTTPException(status_code=409, detail="Live game watcher is already running.")
    if not claim_scheduled_live_game_start(db, game_id):
        db.refresh(game)
        raise HTTPException(
            status_code=409,
            detail=f"Live game is '{game.status}' and cannot be started now.",
        )
    _clear_live_game_queues(game_id)
    db.refresh(game)
    background_tasks.add_task(_run_live_game_worker, game.id)
    return game


@router.post("/{game_id}/phase", response_model=LiveGameDetailOut)
async def override_live_game_phase(
    game_id: str,
    payload: LiveGamePhaseOverrideRequest,
    background_tasks: BackgroundTasks,
    db: Session = Depends(get_db),
):
    game = db.get(LiveGameSession, game_id)
    if not game:
        raise HTTPException(status_code=404, detail="Live game session not found.")

    if payload.action == "start_now":
        return start_scheduled_live_game_now(game_id, background_tasks, db)

    if game_id in _ACTIVE_WATCHER_IDS:
        _PHASE_OVERRIDE_QUEUES[game_id].append((payload.action, payload.period))
        game.status_message = f"Coach override queued: {payload.action.replace('_', ' ')}…"
        db.commit()
        db.refresh(game)
        return game

    # If watcher is no longer actively running, handle end_and_export / stop directly
    now_utc = dt.datetime.now(dt.timezone.utc)
    if payload.action == "end_and_export":
        game.ended_at = game.ended_at or now_utc
        game.tip_off_at = game.tip_off_at or now_utc
        box_path, pbp_path, box_name, pbp_name = _recompute_box_and_xlsx(game, db)
        game.phase = "COMPLETED"
        game.status = "completed"
        if game.auto_upload_drive:
            root_folder = _get_setting(db, "drive_root_folder", settings.google_drive_root_folder)
            stats_folder = _get_setting(db, "drive_game_stats_folder", settings.google_drive_game_stats_folder)
            try:
                pub = GoogleWorkspacePublisher()
                res = await asyncio.to_thread(
                    pub.publish_live_game_xlsx_files,
                    box_path,
                    pbp_path,
                    box_name,
                    pbp_name,
                    root_folder,
                    stats_folder,
                )
                game.drive_folder_url = res.get("folder_url", "")
                game.drive_box_file_url = res.get("box_file_url", "")
                game.drive_pbp_file_url = res.get("pbp_file_url", "")
                game.drive_upload_error = "" if res.get("published_to_drive") else res.get("message", "")
            except Exception as exc:
                game.drive_upload_error = str(exc)
        game.status_message = f"Finalized & exported {box_name} and {pbp_name}."
    elif payload.action == "stop":
        game.phase = "STOPPED"
        game.status = "stopped"
        game.ended_at = game.ended_at or now_utc
        game.status_message = "Stopped by coach."
    db.commit()
    db.refresh(game)
    return game


def _normalize_event_mutation(payload: LivePbPEventMutation, game: LiveGameSession, db: Session) -> dict[str, Any]:
    roster_map = {
        normalize_jersey_number(p.game_jersey): p.full_name
        for p in db.query(Player).filter(Player.active == True).all()  # noqa: E712
        if p.game_jersey
    }
    if payload.team_side == "our_team":
        team_name = game.our_team_name
        nj = normalize_jersey_number(payload.player_jersey)
        if payload.player.strip():
            player_lbl = payload.player.strip()
        else:
            player_lbl = format_player_label(nj, roster_map.get(nj, ""), game.our_team_name)
    else:
        team_name = game.opponent_name
        nj = ""
        player_lbl = payload.player.strip() or f"[Team {game.opponent_name}]"

    dt_str = payload.date_time.strip() or format_local_datetime(dt.datetime.now(dt.timezone.utc), game.timezone_name)
    return {
        "event": payload.event,
        "player": player_lbl,
        "team": team_name,
        "team_side": payload.team_side,
        "player_jersey": nj,
        "period": payload.period,
        "game_time": payload.game_time.strip() or "0:00",
        "date_time": dt_str,
        "confidence": "high",
        "notes": payload.notes.strip(),
    }


@router.post("/{game_id}/events", response_model=LiveGameDetailOut)
def add_live_game_event(game_id: str, payload: LivePbPEventMutation, db: Session = Depends(get_db)):
    game = db.get(LiveGameSession, game_id)
    if not game:
        raise HTTPException(status_code=404, detail="Live game session not found.")
    events = list(game.events_json or [])
    events.append(_normalize_event_mutation(payload, game, db))
    game.events_json = events
    _recompute_box_and_xlsx(game, db)
    db.commit()
    db.refresh(game)
    return game


@router.put("/{game_id}/events/{event_idx}", response_model=LiveGameDetailOut)
def update_live_game_event(
    game_id: str,
    event_idx: int,
    payload: LivePbPEventMutation,
    db: Session = Depends(get_db),
):
    game = db.get(LiveGameSession, game_id)
    if not game:
        raise HTTPException(status_code=404, detail="Live game session not found.")
    events = list(game.events_json or [])
    if event_idx < 0 or event_idx >= len(events):
        raise HTTPException(status_code=404, detail="Event index out of range.")
    events[event_idx] = _normalize_event_mutation(payload, game, db)
    game.events_json = events
    _recompute_box_and_xlsx(game, db)
    db.commit()
    db.refresh(game)
    return game


@router.delete("/{game_id}/events/{event_idx}", response_model=LiveGameDetailOut)
def delete_live_game_event(game_id: str, event_idx: int, db: Session = Depends(get_db)):
    game = db.get(LiveGameSession, game_id)
    if not game:
        raise HTTPException(status_code=404, detail="Live game session not found.")
    events = list(game.events_json or [])
    if event_idx < 0 or event_idx >= len(events):
        raise HTTPException(status_code=404, detail="Event index out of range.")
    events.pop(event_idx)
    game.events_json = events
    _recompute_box_and_xlsx(game, db)
    db.commit()
    db.refresh(game)
    return game


@router.get("/{game_id}/download/{kind}")
def download_live_game_xlsx(game_id: str, kind: str, db: Session = Depends(get_db)):
    if kind not in ("box", "pbp"):
        raise HTTPException(status_code=400, detail="Download kind must be 'box' or 'pbp'.")
    game = db.get(LiveGameSession, game_id)
    if not game:
        raise HTTPException(status_code=404, detail="Live game session not found.")

    box_path, pbp_path, box_name, pbp_name = _recompute_box_and_xlsx(game, db)
    db.commit()
    target_path = box_path if kind == "box" else pbp_path
    target_name = box_name if kind == "box" else pbp_name
    return FileResponse(
        path=str(target_path),
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        filename=target_name,
    )


@router.post("/{game_id}/publish-drive")
async def publish_live_game_to_drive(game_id: str, db: Session = Depends(get_db)):
    game = db.get(LiveGameSession, game_id)
    if not game:
        raise HTTPException(status_code=404, detail="Live game session not found.")

    box_path, pbp_path, box_name, pbp_name = _recompute_box_and_xlsx(game, db)
    root_folder = _get_setting(db, "drive_root_folder", settings.google_drive_root_folder)
    stats_folder = _get_setting(db, "drive_game_stats_folder", settings.google_drive_game_stats_folder)

    pub = GoogleWorkspacePublisher()
    try:
        res = await asyncio.to_thread(
            pub.publish_live_game_xlsx_files,
            box_path,
            pbp_path,
            box_name,
            pbp_name,
            root_folder,
            stats_folder,
        )
    except Exception as exc:
        logger.exception("Live game Drive upload failed for %s", game_id)
        status_code, detail = extract_google_api_error(exc)
        game.drive_upload_error = detail
        db.commit()
        raise HTTPException(status_code=status_code, detail=detail) from exc

    game.drive_folder_url = res.get("folder_url", "")
    game.drive_box_file_url = res.get("box_file_url", "")
    game.drive_pbp_file_url = res.get("pbp_file_url", "")
    game.drive_upload_error = "" if res.get("published_to_drive") else res.get("message", "")
    db.commit()
    return res


@router.patch("/{game_id}/jerseys", response_model=LiveGameDetailOut)
def update_live_game_jerseys(
    game_id: str,
    payload: LiveGameJerseysUpdateRequest,
    db: Session = Depends(get_db),
):
    game = db.get(LiveGameSession, game_id)
    if not game:
        raise HTTPException(status_code=404, detail="Live game session not found.")

    remap: dict[str, str] = {}
    name_by_jersey: dict[str, str] = {}
    for item in payload.updates:
        player = db.get(Player, item.player_id)
        if not player:
            raise HTTPException(status_code=404, detail=f"Player {item.player_id} not found.")
        old_j = normalize_jersey_number(player.game_jersey)
        new_j = normalize_jersey_number(item.game_jersey.lstrip("#").strip())
        if not new_j:
            raise HTTPException(status_code=400, detail=f"Invalid jersey number for {player.full_name}.")
        if old_j and old_j != new_j:
            remap[old_j] = new_j
        player.game_jersey = new_j
        name_by_jersey[new_j] = player.full_name

    if remap:
        if game.starting_five_json:
            game.starting_five_json = [remap.get(normalize_jersey_number(j), j) for j in game.starting_five_json]
        if game.active_lineup_json:
            game.active_lineup_json = [remap.get(normalize_jersey_number(j), j) for j in game.active_lineup_json]

        updated_events = []
        for ev in list(game.events_json or []):
            ev_copy = dict(ev)
            if ev_copy.get("team_side") == "our_team":
                oj = normalize_jersey_number(str(ev_copy.get("player_jersey") or ""))
                if oj in remap:
                    nj = remap[oj]
                    ev_copy["player_jersey"] = nj
                    ev_copy["player"] = format_player_label(nj, name_by_jersey.get(nj, ""), game.our_team_name)
            updated_events.append(ev_copy)
        game.events_json = updated_events

    db.flush()
    _recompute_box_and_xlsx(game, db)
    db.commit()
    db.refresh(game)

    if game_id in _ACTIVE_WATCHER_IDS:
        _JERSEY_REMAP_QUEUES[game_id].append(
            {
                "remap": remap,
                "roster_players": _load_active_roster_dicts(db),
            }
        )

    return game


@router.delete("/{game_id}")
def delete_live_game(game_id: str, db: Session = Depends(get_db)):
    game = db.get(LiveGameSession, game_id)
    if not game:
        raise HTTPException(status_code=404, detail="Live game session not found.")
    if game_id in _ACTIVE_WATCHER_IDS:
        _PHASE_OVERRIDE_QUEUES[game_id].append(("stop", None))
    shutil.rmtree(_live_game_dir(game_id), ignore_errors=True)
    db.delete(game)
    db.commit()
    return {"deleted": True, "id": game_id}
