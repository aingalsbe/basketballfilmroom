"""Opponent Scout API router: Focus Library, Hudl stream inspection, async scouting pipeline, stat recalculation, and exports."""

from __future__ import annotations

import asyncio
import datetime as dt
import logging
import re
import shutil
import threading
import uuid
from pathlib import Path

from fastapi import APIRouter, BackgroundTasks, Depends, File, HTTPException, Query, Request, Response, UploadFile
from fastapi.responses import RedirectResponse, StreamingResponse
from sqlalchemy.orm import Session

from app.config import settings
from app.db import SessionLocal, get_db
from app.models import AppSetting, OpponentScout, ScoutFocusTemplate
from app.schemas import (
    DefenseSchemeObservation,
    DefenseSchemeSummary,
    FocusObservation,
    GcsUploadCompleteRequest,
    GcsUploadUrlRequest,
    GcsUploadUrlResponse,
    HudlStreamInspectRequest,
    HudlStreamInspectResponse,
    OpponentProfileDetailOut,
    OpponentProfileListItem,
    OpponentScoutCreate,
    OpponentScoutDetailOut,
    OpponentScoutEvent,
    OpponentScoutEventsUpdate,
    OpponentScoutFocusUpdate,
    OpponentScoutListItem,
    OpponentScoutOfficialScoreUpdate,
    OpponentScoutReportOutput,
    OpponentScoutingBriefOutput,
    ScoreboardWindowAudit,
    ScoutFocusTemplateCreate,
    ScoutFocusTemplateOut,
)
from app.services.gcs_storage import (
    delete_gcs_uri,
    gcs_blob_exists,
    generate_signed_read_url,
    generate_signed_upload_url,
    upload_local_file_to_gcs,
    validate_public_url,
)
from app.services.google_workspace import GoogleWorkspacePublisher, extract_google_api_error
from app.services.job_claim import claim_scout_run
from app.services.hudl_stream import capture_hudl_stream_to_mp4, inspect_hudl_stream
from app.services.media_prep import parse_timestamp_to_seconds, probe_video_metadata
from app.services.opponent_scout import (
    DEFAULT_CORE_FOCUSES,
    FocusSpec,
    OpponentScoutPipeline,
    ScoutCancelledError,
    build_opponent_scout_csv,
    build_opponent_scout_play_by_play_csv,
    build_scoreboard_verification,
    compute_quarter_scores,
    coordinate_and_calculate_opponent_stats,
    parse_opponent_roster_text,
)
from app.services.opponent_scout_profiles import (
    aggregate_opponent_profiles,
    build_opponent_profile_detail,
)

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api/opponent-scouts", tags=["opponent-scouts"])

_CANCELLED_SCOUT_IDS: set[str] = set()
_ACTIVE_SCOUT_IDS: set[str] = set()
_SCOUT_START_LOCK = threading.Lock()


def _to_scout_detail(scout: OpponentScout) -> OpponentScoutDetailOut:
    """Serialize OpponentScout with computed `has_playable_video` flag for inline clip playback."""
    detail = OpponentScoutDetailOut.model_validate(scout)
    has_local = bool(scout.video_path and Path(scout.video_path).exists())
    has_gcs = bool(scout.gcs_uri and scout.gcs_uri.startswith("gs://"))
    return detail.model_copy(update={"has_playable_video": has_local or has_gcs})


def _load_app_settings(db: Session) -> dict[str, str]:
    rows = db.query(AppSetting).all()
    data = {r.key: r.value for r in rows}
    data.setdefault("team_name", "Varsity Basketball")
    data.setdefault("drive_root_folder", settings.google_drive_root_folder)
    data.setdefault("auto_delete_video", "false")
    data.setdefault("report_style", "clipboard")
    return data


def _resolve_focus_specs(db: Session, selected_slugs: list[str] | None) -> list[FocusSpec]:
    """Resolve stored focus slugs against ScoutFocusTemplate rows cleanly."""
    if selected_slugs is None:
        slugs = list(DEFAULT_CORE_FOCUSES)
    else:
        slugs = [str(s).strip() for s in selected_slugs if str(s).strip()]

    if not slugs:
        return []

    templates = db.query(ScoutFocusTemplate).all()
    by_slug = {t.slug: t for t in templates}
    specs: list[FocusSpec] = []
    seen: set[str] = set()
    for slug in slugs:
        if slug in seen:
            continue
        seen.add(slug)
        tpl = by_slug.get(slug)
        if tpl:
            specs.append(
                FocusSpec(
                    slug=tpl.slug,
                    name=tpl.name,
                    prompt_instructions=tpl.prompt_instructions or tpl.description or tpl.name,
                    is_builtin=tpl.is_builtin,
                )
            )
        else:
            label = slug.replace("_", " ").strip().title()
            specs.append(FocusSpec(slug=slug, name=label, prompt_instructions=label, is_builtin=False))
    return specs


# ---------------------------------------------------------------------------
# Reusable Scout Focus Library Endpoints
# ---------------------------------------------------------------------------

@router.get("/focus-templates", response_model=list[ScoutFocusTemplateOut])
def list_focus_templates(db: Session = Depends(get_db)):
    return (
        db.query(ScoutFocusTemplate)
        .order_by(ScoutFocusTemplate.sort_order.asc(), ScoutFocusTemplate.created_at.asc())
        .all()
    )


@router.post("/focus-templates", response_model=ScoutFocusTemplateOut, status_code=201)
def create_focus_template(payload: ScoutFocusTemplateCreate, db: Session = Depends(get_db)):
    name = payload.name.strip()
    raw_slug = re.sub(r"[^a-z0-9]+", "_", name.lower()).strip("_")[:48] or "focus"
    base_slug = f"custom_{raw_slug}"
    slug = base_slug
    if db.query(ScoutFocusTemplate).filter(ScoutFocusTemplate.slug == slug).first():
        slug = f"{base_slug}_{uuid.uuid4().hex[:6]}"

    desc = payload.description.strip()
    instructions = payload.prompt_instructions.strip() or desc or f"Observe and document film evidence for: {name}"

    tpl = ScoutFocusTemplate(
        slug=slug,
        name=name,
        description=desc or instructions[:240],
        prompt_instructions=instructions,
        is_builtin=False,
        default_enabled=bool(payload.default_enabled),
        sort_order=200,
    )
    db.add(tpl)
    db.commit()
    db.refresh(tpl)
    return tpl


@router.delete("/focus-templates/{template_id}", status_code=204)
def delete_focus_template(template_id: str, db: Session = Depends(get_db)):
    tpl = db.get(ScoutFocusTemplate, template_id)
    if not tpl:
        raise HTTPException(status_code=404, detail="Scout focus template not found.")
    if tpl.is_builtin:
        raise HTTPException(status_code=400, detail="Built-in scout focuses cannot be deleted (you can uncheck them per scout).")
    db.delete(tpl)
    db.commit()


# ---------------------------------------------------------------------------
# Multi-Game Opponent Profiles Endpoints (must precede /{scout_id})
# ---------------------------------------------------------------------------

@router.get("/profiles", response_model=list[OpponentProfileListItem])
def list_opponent_profiles(db: Session = Depends(get_db)):
    """Aggregate completed Opponent Scouts into multi-game Opponent Profiles grouped by team name."""
    scouts = db.query(OpponentScout).filter(OpponentScout.status == "ready").all()
    return aggregate_opponent_profiles(scouts)


@router.get("/profiles/{team_name}", response_model=OpponentProfileDetailOut)
def get_opponent_profile(team_name: str, db: Session = Depends(get_db)):
    """Return rolled-up shooting splits, Four Factors, cumulative player box score, and game list for one team."""
    scouts = db.query(OpponentScout).filter(OpponentScout.status == "ready").all()
    detail = build_opponent_profile_detail(team_name, scouts)
    if not detail:
        raise HTTPException(status_code=404, detail=f"No completed Opponent Scouts found for '{team_name}'.")
    return detail


# ---------------------------------------------------------------------------
# Hudl Stream Inspection & Opponent Scout Lifecycle Endpoints
# ---------------------------------------------------------------------------

@router.post("/inspect-stream", response_model=HudlStreamInspectResponse)
async def inspect_stream_endpoint(payload: HudlStreamInspectRequest):
    """Inspect a Hudl Fan (fan.hudl.com), vCloud, HLS .m3u8, or direct Hudl URL and extract metadata + stream manifest."""
    try:
        return await asyncio.to_thread(inspect_hudl_stream, payload.hudl_url)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        logger.warning("Hudl stream inspect failed for %s: %s", payload.hudl_url, exc)
        raise HTTPException(status_code=400, detail=f"Could not inspect Hudl stream: {exc}") from exc


@router.get("", response_model=list[OpponentScoutListItem])
def list_opponent_scouts(db: Session = Depends(get_db)):
    rows = db.query(OpponentScout).order_by(OpponentScout.created_at.desc()).all()
    items: list[OpponentScoutListItem] = []
    for row in rows:
        rep = row.report_json if isinstance(row.report_json, dict) else {}
        ta = rep.get("team_a") or {}
        tb = rep.get("team_b") or {}
        shooters_count = len(ta.get("three_pt_shooters") or []) + len(tb.get("three_pt_shooters") or [])
        selected = (
            list(row.selected_focuses_json)
            if isinstance(row.selected_focuses_json, list)
            else ["three_pt_shooters"]
        )
        items.append(
            OpponentScoutListItem(
                id=row.id,
                title=row.title,
                game_date=row.game_date,
                hudl_url=row.hudl_url,
                team_a_name=row.team_a_name,
                team_b_name=row.team_b_name,
                status=row.status,
                progress_pct=row.progress_pct,
                execution_mode=row.execution_mode,
                duration_sec=row.duration_sec,
                focus_target_team=row.focus_target_team or "both",
                selected_focuses=selected,
                team_a_two_pt_pct=ta.get("two_pt_pct"),
                team_a_three_pt_pct=ta.get("three_pt_pct"),
                team_b_two_pt_pct=tb.get("two_pt_pct"),
                team_b_three_pt_pct=tb.get("three_pt_pct"),
                total_three_pt_shooters=shooters_count,
                created_at=row.created_at,
            )
        )
    return items


@router.post("", response_model=OpponentScoutDetailOut, status_code=201)
def create_opponent_scout(payload: OpponentScoutCreate, db: Session = Depends(get_db)):
    hudl_url = payload.hudl_url.strip()
    if hudl_url:
        try:
            validate_public_url(hudl_url)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    start_ts = payload.start_ts.strip()
    end_ts = payload.end_ts.strip()
    if start_ts or end_ts:
        try:
            s_sec = parse_timestamp_to_seconds(start_ts) if start_ts else 0.0
            e_sec = parse_timestamp_to_seconds(end_ts) if end_ts else 0.0
            if end_ts and e_sec <= s_sec:
                raise ValueError("End timestamp must be later than Start timestamp.")
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    # Default to Core 3 when omitted; preserve empty list [] if user explicitly chose General Stats Only
    selected_focuses = (
        list(DEFAULT_CORE_FOCUSES)
        if payload.selected_focuses is None
        else [str(s).strip() for s in payload.selected_focuses if str(s).strip()]
    )

    scout = OpponentScout(
        title=payload.title.strip(),
        game_date=payload.game_date.strip(),
        hudl_url=hudl_url,
        team_a_name=payload.team_a_name.strip(),
        team_a_color=payload.team_a_color.strip(),
        team_a_roster_text=payload.team_a_roster_text.strip(),
        team_b_name=payload.team_b_name.strip(),
        team_b_color=payload.team_b_color.strip(),
        team_b_roster_text=payload.team_b_roster_text.strip(),
        start_ts=start_ts,
        end_ts=end_ts,
        focus_target_team=payload.focus_target_team or "both",
        selected_focuses_json=selected_focuses,
        custom_focus_notes=payload.custom_focus_notes.strip(),
        official_score_team_a=payload.official_score_team_a,
        official_score_team_b=payload.official_score_team_b,
        status="draft",
        progress_pct=0,
        status_message="Ready to capture Hudl stream and run Opponent Scout.",
        execution_mode="live" if settings.has_gemini_key else "demo",
    )
    db.add(scout)
    db.commit()
    db.refresh(scout)
    return _to_scout_detail(scout)


def _rebuild_scoreboard_verification(
    scout: OpponentScout,
    existing_report: dict,
    charted_a: int,
    charted_b: int,
):
    prev_sb = existing_report.get("scoreboard_verification") if isinstance(existing_report, dict) else None
    prev_sb = prev_sb if isinstance(prev_sb, dict) else {}
    prev_source = prev_sb.get("source")
    video_a = prev_sb.get("scoreboard_team_a") if prev_source == "video_scoreboard" else None
    video_b = prev_sb.get("scoreboard_team_b") if prev_source == "video_scoreboard" else None
    unresolved_raw = prev_sb.get("unresolved_windows") or []
    unresolved = []
    for item in unresolved_raw:
        try:
            unresolved.append(ScoreboardWindowAudit.model_validate(item))
        except Exception:
            pass
    return build_scoreboard_verification(
        team_a_name=scout.team_a_name,
        team_b_name=scout.team_b_name,
        charted_team_a=charted_a,
        charted_team_b=charted_b,
        scoreboard_team_a=video_a,
        scoreboard_team_b=video_b,
        scoreboard_start_team_a=prev_sb.get("scoreboard_start_team_a"),
        scoreboard_start_team_b=prev_sb.get("scoreboard_start_team_b"),
        official_score_team_a=scout.official_score_team_a,
        official_score_team_b=scout.official_score_team_b,
        clip_started_midgame=bool((scout.start_ts or "").strip()),
        windows_checked=int(prev_sb.get("windows_checked", 0) or 0),
        windows_rewatched=int(prev_sb.get("windows_rewatched", 0) or 0),
        gaps_backfilled=int(prev_sb.get("gaps_backfilled", 0) or 0),
        failed_windows=int(prev_sb.get("failed_windows", 0) or 0),
        unresolved_windows=unresolved,
    )


@router.patch("/{scout_id}/official-score", response_model=OpponentScoutDetailOut)
def update_opponent_scout_official_score(
    scout_id: str,
    payload: OpponentScoutOfficialScoreUpdate,
    db: Session = Depends(get_db),
):
    """Set or clear the coach-confirmed official final score and immediately recalculate scoreboard verification."""
    scout = db.get(OpponentScout, scout_id)
    if not scout:
        raise HTTPException(status_code=404, detail="Opponent Scout not found.")

    scout.official_score_team_a = payload.official_score_team_a
    scout.official_score_team_b = payload.official_score_team_b

    if isinstance(scout.report_json, dict):
        rep = dict(scout.report_json)
        ta = rep.get("team_a") or {}
        tb = rep.get("team_b") or {}
        pts_a = ta.get("points")
        if pts_a is None:
            pts_a = int(ta.get("two_pt_made", 0)) * 2 + int(ta.get("three_pt_made", 0)) * 3 + int(ta.get("ft_made", 0))
        pts_b = tb.get("points")
        if pts_b is None:
            pts_b = int(tb.get("two_pt_made", 0)) * 2 + int(tb.get("three_pt_made", 0)) * 3 + int(tb.get("ft_made", 0))
        sb_ver = _rebuild_scoreboard_verification(scout, rep, int(pts_a), int(pts_b))
        rep["scoreboard_verification"] = sb_ver.model_dump()
        scout.report_json = rep

    db.commit()
    db.refresh(scout)
    return _to_scout_detail(scout)


@router.patch("/{scout_id}/focuses", response_model=OpponentScoutDetailOut)
def update_opponent_scout_focuses(
    scout_id: str,
    payload: OpponentScoutFocusUpdate,
    db: Session = Depends(get_db),
):
    """Update selected focuses / target team / custom notes / rosters on an existing scout and invalidate stale Stage 2 checkpoint for re-run."""
    scout = db.get(OpponentScout, scout_id)
    if not scout:
        raise HTTPException(status_code=404, detail="Opponent Scout not found.")

    scout.focus_target_team = payload.focus_target_team or "both"
    scout.selected_focuses_json = [str(s).strip() for s in payload.selected_focuses if str(s).strip()]
    scout.custom_focus_notes = payload.custom_focus_notes.strip()
    if payload.team_a_roster_text is not None:
        scout.team_a_roster_text = payload.team_a_roster_text.strip()
    if payload.team_b_roster_text is not None:
        scout.team_b_roster_text = payload.team_b_roster_text.strip()
    # Invalidate Stage 2 checkpoint so Re-Run actively re-watches film for the newly selected focuses
    # while keeping video_path, gcs_uri, and 48h gemini_file_uri cached!
    scout.events_json = None
    scout.checkpoint_json = None
    scout.report_json = None
    db.commit()
    db.refresh(scout)
    return _to_scout_detail(scout)


def _finalize_uploaded_scout_video(scout: OpponentScout, dest_path: Path, safe_name: str, db: Session) -> OpponentScoutDetailOut:
    meta = probe_video_metadata(dest_path)
    scout.video_filename = safe_name
    scout.video_path = str(dest_path)
    scout.duration_sec = float(meta.get("duration_sec", 0.0) or 0.0)
    # Clear any prior cloud/remote URI because a new local video file was uploaded;
    # GCS staging (if needed) runs asynchronously inside the background scout worker so upload-complete never hits HTTP 504.
    scout.gcs_uri = ""
    scout.gemini_file_name = ""
    scout.gemini_file_uri = ""
    scout.gemini_file_expires_at = None
    scout.status_message = f"Uploaded {safe_name} ({round(scout.duration_sec / 60.0, 1)} min)."
    db.commit()
    db.refresh(scout)
    return _to_scout_detail(scout)


@router.post("/{scout_id}/gcs-upload-url", response_model=GcsUploadUrlResponse)
def create_scout_gcs_upload_url(
    scout_id: str,
    payload: GcsUploadUrlRequest,
    db: Session = Depends(get_db),
):
    """Issue a V4 Signed PUT URL so the browser can upload a large MP4 directly to Google Cloud Storage."""
    scout = db.get(OpponentScout, scout_id)
    if not scout:
        raise HTTPException(status_code=404, detail="Opponent Scout not found.")
    if not settings.use_cloud_video_pipeline:
        raise HTTPException(
            status_code=400,
            detail="Direct GCS uploads require USE_VERTEX_AI=true, GCP_PROJECT_ID, and GCS_BUCKET_NAME.",
        )
    try:
        signed = generate_signed_upload_url(
            session_id=f"scout-{scout_id}",
            filename=payload.filename,
            content_type=payload.content_type or "video/mp4",
        )
    except Exception as exc:
        logger.exception("Failed generating GCS signed upload URL for opponent scout %s", scout_id)
        raise HTTPException(status_code=500, detail=f"Could not generate GCS signed upload URL: {exc}") from exc
    return GcsUploadUrlResponse(**signed)


@router.post("/{scout_id}/gcs-upload-complete", response_model=OpponentScoutDetailOut)
async def complete_scout_gcs_upload(
    scout_id: str,
    payload: GcsUploadCompleteRequest,
    db: Session = Depends(get_db),
):
    """Verify a direct Browser -> GCS upload, probe duration via signed URL ffprobe, and attach gs:// URI."""
    scout = db.get(OpponentScout, scout_id)
    if not scout:
        raise HTTPException(status_code=404, detail="Opponent Scout not found.")
    if not payload.gcs_uri.startswith("gs://"):
        raise HTTPException(status_code=400, detail="Invalid GCS URI.")

    def _verify_and_probe() -> float:
        if not gcs_blob_exists(payload.gcs_uri):
            raise FileNotFoundError(f"Uploaded video not found at {payload.gcs_uri}")
        signed_read = generate_signed_read_url(payload.gcs_uri, expires_sec=600)
        meta = probe_video_metadata(signed_read)
        return float(meta.get("duration_sec", 0.0) or 0.0)

    try:
        duration_sec = await asyncio.to_thread(_verify_and_probe)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except Exception as exc:
        logger.warning("GCS finalize probe warning for opponent scout %s: %s", scout_id, exc)
        duration_sec = 0.0

    scout.gcs_uri = payload.gcs_uri
    scout.video_filename = Path(payload.filename).name or "opponent_film.mp4"
    scout.video_path = ""
    scout.duration_sec = duration_sec
    scout.gemini_file_name = ""
    scout.gemini_file_uri = ""
    scout.gemini_file_expires_at = None
    scout.status_message = f"Uploaded {scout.video_filename} to Google Cloud Storage ({round(duration_sec / 60.0, 1)} min)."
    db.commit()
    db.refresh(scout)
    return _to_scout_detail(scout)


@router.post("/{scout_id}/upload-chunk")
async def upload_scout_video_chunk(
    scout_id: str,
    request: Request,
    filename: str = Query(..., min_length=1),
    chunk_index: int = Query(..., ge=0),
    offset: int = Query(..., ge=0),
    db: Session = Depends(get_db),
):
    """Accept raw binary video chunks (e.g. 16 MB) directly into /app/data — immune to proxy HTTP 413 limits."""
    scout = db.get(OpponentScout, scout_id)
    if not scout:
        raise HTTPException(status_code=404, detail="Opponent Scout not found.")

    dest_dir = settings.storage_path / "opponent_scouts" / scout_id
    dest_dir.mkdir(parents=True, exist_ok=True)
    safe_name = Path(filename).name or "opponent_film.mp4"
    dest_path = dest_dir / safe_name

    body = await request.body()
    if not body:
        raise HTTPException(status_code=400, detail="Empty upload chunk.")

    def _write_at_offset() -> int:
        mode = "wb" if chunk_index == 0 and offset == 0 else ("r+b" if dest_path.exists() else "wb")
        with dest_path.open(mode) as fh:
            fh.seek(offset)
            fh.write(body)
        return len(body)

    try:
        written = await asyncio.to_thread(_write_at_offset)
    except OSError as exc:
        raise HTTPException(status_code=500, detail=f"Disk write error on chunk {chunk_index}: {exc}") from exc

    return {"chunk_index": chunk_index, "bytes_written": written}


@router.post("/{scout_id}/upload-complete", response_model=OpponentScoutDetailOut)
async def complete_scout_video_upload(
    scout_id: str,
    filename: str = Query(..., min_length=1),
    db: Session = Depends(get_db),
):
    """Finalize a chunked Opponent Scout MP4 upload by probing metadata and mirroring to GCS if configured."""
    scout = db.get(OpponentScout, scout_id)
    if not scout:
        raise HTTPException(status_code=404, detail="Opponent Scout not found.")

    safe_name = Path(filename).name or "opponent_film.mp4"
    dest_path = settings.storage_path / "opponent_scouts" / scout_id / safe_name
    if not dest_path.exists():
        raise HTTPException(status_code=404, detail=f"Uploaded video file '{safe_name}' not found on disk.")

    return await asyncio.to_thread(_finalize_uploaded_scout_video, scout, dest_path, safe_name, db)


@router.post("/{scout_id}/upload-video", response_model=OpponentScoutDetailOut)
async def upload_scout_video(
    scout_id: str,
    file: UploadFile = File(...),
    db: Session = Depends(get_db),
):
    """Legacy single-request multipart MP4 upload (kept for small clips & direct API compatibility)."""
    scout = db.get(OpponentScout, scout_id)
    if not scout:
        raise HTTPException(status_code=404, detail="Opponent Scout not found.")

    dest_dir = settings.storage_path / "opponent_scouts" / scout_id
    dest_dir.mkdir(parents=True, exist_ok=True)
    safe_name = Path(file.filename or "opponent_film.mp4").name
    dest_path = dest_dir / safe_name

    chunk_size = 4 * 1024 * 1024
    try:
        with dest_path.open("wb") as out:
            while True:
                chunk = await file.read(chunk_size)
                if not chunk:
                    break
                out.write(chunk)
    except OSError as exc:
        raise HTTPException(status_code=500, detail=f"Failed saving uploaded video: {exc}") from exc
    finally:
        await file.close()

    return await asyncio.to_thread(_finalize_uploaded_scout_video, scout, dest_path, safe_name, db)


def _is_scout_cancelled(scout_id: str) -> bool:
    if scout_id in _CANCELLED_SCOUT_IDS:
        return True
    with SessionLocal() as c_db:
        row = c_db.get(OpponentScout, scout_id)
        return bool(row and row.status == "cancelled")


async def _execute_opponent_scout_job(scout_id: str) -> None:
    with _SCOUT_START_LOCK:
        if scout_id in _ACTIVE_SCOUT_IDS:
            logger.warning("Refusing duplicate opponent-scout worker for %s", scout_id)
            return
        _ACTIVE_SCOUT_IDS.add(scout_id)
    try:
        await _execute_opponent_scout_job_inner(scout_id)
    finally:
        with _SCOUT_START_LOCK:
            _ACTIVE_SCOUT_IDS.discard(scout_id)


async def _execute_opponent_scout_job_inner(scout_id: str) -> None:
    """Background worker: resolves & captures Hudl Fan stream if needed, then runs Stages 1–3 Opponent Scout."""
    with SessionLocal() as db:
        scout = db.get(OpponentScout, scout_id)
        if not scout:
            return

        pipeline_holder: dict[str, object] = {"pipeline": None}
        cost_baseline = float(scout.estimated_cost_usd or 0.0) if scout.has_billed_cost else 0.0

        def _on_progress(stage: str, pct: int, msg: str) -> None:
            if _is_scout_cancelled(scout_id):
                return
            with SessionLocal() as p_db:
                row = p_db.get(OpponentScout, scout_id)
                if row and row.status != "cancelled":
                    row.status = "synthesizing" if stage == "ready" else stage
                    row.progress_pct = 99 if stage == "ready" else pct
                    row.status_message = msg
                    active = pipeline_holder["pipeline"]
                    gemini = getattr(active, "gemini", None)
                    if gemini is not None and (gemini.usage_calls or gemini.cost_incomplete):
                        row.estimated_cost_usd = round(cost_baseline + float(gemini.total_cost_usd or 0.0), 4)
                        row.cost_incomplete = bool(row.cost_incomplete or gemini.cost_incomplete)
                        row.has_billed_cost = True
                    p_db.commit()

        try:
            if _is_scout_cancelled(scout_id):
                raise ScoutCancelledError("Opponent Scout cancelled by coach.")

            app_cfg = _load_app_settings(db)
            report_style = app_cfg.get("report_style", "clipboard")
            focus_specs = _resolve_focus_specs(db, scout.selected_focuses_json)
            focus_target_team = scout.focus_target_team if scout.focus_target_team in ("both", "team_a", "team_b") else "both"
            team_a_roster = parse_opponent_roster_text(scout.team_a_roster_text or "")
            team_b_roster = parse_opponent_roster_text(scout.team_b_roster_text or "")

            has_local = bool(scout.video_path and Path(scout.video_path).exists())
            has_gcs = bool(scout.gcs_uri and scout.gcs_uri.startswith("gs://"))
            captured_with_bounds = False

            parsed_start_sec = parse_timestamp_to_seconds(scout.start_ts) if (scout.start_ts or "").strip() else None
            parsed_end_sec = parse_timestamp_to_seconds(scout.end_ts) if (scout.end_ts or "").strip() else None

            if settings.has_gemini_key and scout.hudl_url and not has_local and not has_gcs:
                _on_progress("fetching_stream", 6, "Inspecting Hudl stream & resolving HLS manifest…")
                info = await asyncio.to_thread(inspect_hudl_stream, scout.hudl_url)
                if not info.resolved_stream_url:
                    raise RuntimeError(
                        info.warning or "Could not extract a playable stream URL from the provided Hudl link."
                    )

                scout.broadcast_id = info.broadcast_id
                scout.resolved_stream_url = info.resolved_stream_url
                if not scout.game_date and info.game_date:
                    scout.game_date = info.game_date
                db.commit()

                if _is_scout_cancelled(scout_id):
                    raise ScoutCancelledError("Opponent Scout cancelled by coach.")

                dest_dir = settings.storage_path / "opponent_scouts" / scout_id
                dest_mp4 = dest_dir / f"hudl_{info.broadcast_id or 'stream'}.mp4"

                def _capture_prog(pct: int, msg: str) -> None:
                    mapped = 8 + int((pct / 100.0) * 18)
                    _on_progress("fetching_stream", mapped, msg)

                captured = await asyncio.to_thread(
                    capture_hudl_stream_to_mp4,
                    info.resolved_stream_url,
                    dest_mp4,
                    parsed_start_sec,
                    parsed_end_sec,
                    info.duration_sec,
                    _capture_prog,
                )
                captured_with_bounds = True
                scout.video_path = captured["video_path"]
                scout.video_filename = captured["video_filename"]
                scout.duration_sec = captured["duration_sec"]
                has_local = bool(scout.video_path and Path(scout.video_path).exists())
                db.commit()
            elif not settings.has_gemini_key and scout.hudl_url and not scout.broadcast_id:
                try:
                    info = await asyncio.to_thread(inspect_hudl_stream, scout.hudl_url, False)
                    scout.broadcast_id = info.broadcast_id
                    scout.resolved_stream_url = info.resolved_stream_url
                    if not scout.game_date and info.game_date:
                        scout.game_date = info.game_date
                    db.commit()
                except Exception:
                    pass

            if _is_scout_cancelled(scout_id):
                raise ScoutCancelledError("Opponent Scout cancelled by coach.")

            # Stage local MP4s into GCS inside the background worker (never during HTTP upload-complete -> prevents 504).
            # Skip full-file GCS upload for oversized files (>1.5 GB or >90 min) because Vertex AI caps single gs:// files
            # and OpponentScoutPipeline will slice those locally at 2 FPS directly from disk.
            if settings.use_cloud_video_pipeline and has_local and not has_gcs and scout.video_path:
                local_path = Path(scout.video_path)
                file_size_mb = local_path.stat().st_size / (1024 * 1024)
                max_offset_mb = min(1500, settings.gemini_direct_upload_max_mb)
                if file_size_mb <= max_offset_mb and (scout.duration_sec or 0.0) <= 5400.0:
                    _on_progress(
                        "fetching_stream",
                        24,
                        f"Staging {scout.video_filename or local_path.name} ({file_size_mb:.0f} MB) into Google Cloud Storage…",
                    )
                    scout.gcs_uri = await asyncio.to_thread(
                        upload_local_file_to_gcs,
                        local_path,
                        f"scout-{scout_id}",
                    )
                    db.commit()
                else:
                    logger.info(
                        "Opponent scout %s local video is %.1f MB (%.0fs); skipping full-file GCS upload and using local 2 FPS window slices.",
                        scout_id,
                        file_size_mb,
                        scout.duration_sec or 0.0,
                    )

            def _on_remote_uploaded(file_name: str, file_uri: str) -> None:
                with SessionLocal() as u_db:
                    row = u_db.get(OpponentScout, scout_id)
                    if row:
                        row.gemini_file_name = file_name
                        row.gemini_file_uri = file_uri
                        row.gemini_file_expires_at = dt.datetime.now(dt.timezone.utc) + dt.timedelta(hours=47)
                        u_db.commit()

            def _on_stage2_verified(events: list[OpponentScoutEvent]) -> None:
                with SessionLocal() as v_db:
                    row = v_db.get(OpponentScout, scout_id)
                    if row:
                        row.events_json = [e.model_dump() for e in events]
                        v_db.commit()

            def _on_stage2_checkpoint(cp: dict) -> None:
                with SessionLocal() as cp_db:
                    row = cp_db.get(OpponentScout, scout_id)
                    if row:
                        row.checkpoint_json = cp
                        cp_db.commit()

            cached_remote: tuple[str, str] | None = None
            now_utc = dt.datetime.now(dt.timezone.utc)
            if scout.gemini_file_uri and scout.gemini_file_expires_at:
                exp = scout.gemini_file_expires_at
                if exp.tzinfo is None:
                    exp = exp.replace(tzinfo=dt.timezone.utc)
                if exp > now_utc:
                    cached_remote = (scout.gemini_file_name or "", scout.gemini_file_uri)

            cached_events = None
            if scout.events_json and not scout.report_json and isinstance(scout.events_json, list):
                try:
                    cached_events = [OpponentScoutEvent.model_validate(e) for e in scout.events_json]
                except Exception:
                    cached_events = None

            cached_checkpoint = scout.checkpoint_json if isinstance(scout.checkpoint_json, dict) else None

            pipeline = OpponentScoutPipeline()
            pipeline_holder["pipeline"] = pipeline
            work_dir = settings.storage_path / "opponent_scouts" / scout_id / "work"
            video_path = Path(scout.video_path) if scout.video_path else None

            # Pass start_sec / end_sec to pipeline whenever the video wasn't already pre-trimmed by Hudl stream capture
            pipeline_start_sec = None if captured_with_bounds else parsed_start_sec
            pipeline_end_sec = None if captured_with_bounds else parsed_end_sec

            result = await pipeline.run(
                title=scout.title,
                team_a_name=scout.team_a_name,
                team_b_name=scout.team_b_name,
                team_a_color=scout.team_a_color or "",
                team_b_color=scout.team_b_color or "",
                team_a_roster=team_a_roster,
                team_b_roster=team_b_roster,
                focus_specs=focus_specs,
                focus_target_team=focus_target_team,  # type: ignore[arg-type]
                custom_focus_notes=scout.custom_focus_notes or "",
                report_style=report_style,
                video_path=video_path,
                work_dir=work_dir,
                gcs_uri=scout.gcs_uri or "",
                video_duration_sec=scout.duration_sec or 0.0,
                start_sec=pipeline_start_sec,
                end_sec=pipeline_end_sec,
                cached_remote_file=cached_remote,
                cached_events=cached_events,
                cached_checkpoint=cached_checkpoint,
                official_score_team_a=scout.official_score_team_a,
                official_score_team_b=scout.official_score_team_b,
                clip_started_midgame=bool((scout.start_ts or "").strip()),
                on_remote_file_uploaded=_on_remote_uploaded,
                on_stage2_verified=_on_stage2_verified,
                on_stage2_checkpoint=_on_stage2_checkpoint,
                cancel_check=lambda: _is_scout_cancelled(scout_id),
                on_progress=_on_progress,
            )
            pipeline.gemini.log_job_usage("opponent_scout", scout_id)
            if pipeline.gemini.usage_calls or pipeline.gemini.cost_incomplete:
                scout.estimated_cost_usd = round(cost_baseline + float(pipeline.gemini.total_cost_usd or 0.0), 4)
                scout.cost_incomplete = bool(scout.cost_incomplete or pipeline.gemini.cost_incomplete)
                scout.has_billed_cost = True
            if pipeline.gemini.cost_incomplete:
                logger.warning("Opponent scout %s finished with incomplete Gemini cost metadata", scout_id)

            if (
                result.gemini_file_uri
                and not result.gemini_file_uri.startswith("gs://")
                and result.gemini_file_uri != scout.gemini_file_uri
            ):
                scout.gemini_file_name = result.gemini_file_name
                scout.gemini_file_uri = result.gemini_file_uri
                scout.gemini_file_expires_at = dt.datetime.now(dt.timezone.utc) + dt.timedelta(hours=47)

            scout.execution_mode = result.execution_mode
            scout.events_json = [e.model_dump() for e in result.verified_events]
            if result.checkpoint is not None:
                scout.checkpoint_json = result.checkpoint
            scout.report_json = result.report.model_dump()
            if not scout.team_a_color and result.report.team_a.jersey_color:
                scout.team_a_color = result.report.team_a.jersey_color
            if not scout.team_b_color and result.report.team_b.jersey_color:
                scout.team_b_color = result.report.team_b.jersey_color
            scout.status = "ready"
            scout.progress_pct = 100
            scout.error_message = ""
            if result.execution_mode == "live":
                scout.status_message = "Opponent Scout complete (Live Gemini Video Analysis)."
            else:
                scout.status_message = (
                    "Opponent Scout complete (Demo Mode — set GEMINI_API_KEY or Vertex AI to watch live Hudl streams)."
                )

            if app_cfg.get("auto_delete_video", "false").lower() == "true":
                if scout.video_path:
                    Path(scout.video_path).unlink(missing_ok=True)
                    scout.video_path = ""
                if scout.gcs_uri:
                    delete_gcs_uri(scout.gcs_uri)
                    scout.gcs_uri = ""
                scout.video_filename = ""

            db.commit()
        except ScoutCancelledError:
            logger.info("Opponent Scout %s cancelled by coach.", scout_id)
            scout.status = "cancelled"
            scout.error_message = ""
            scout.status_message = "Opponent Scout cancelled by coach."
            db.commit()
        except Exception as exc:
            logger.exception("Opponent Scout pipeline failed for %s", scout_id)
            if "pipeline" in locals():
                pipeline.gemini.log_job_usage("opponent_scout", scout_id)
                if pipeline.gemini.usage_calls or pipeline.gemini.cost_incomplete:
                    baseline = cost_baseline if "cost_baseline" in locals() else 0.0
                    scout.estimated_cost_usd = round(baseline + float(pipeline.gemini.total_cost_usd or 0.0), 4)
                    scout.cost_incomplete = bool(scout.cost_incomplete or pipeline.gemini.cost_incomplete)
                    scout.has_billed_cost = True
            scout.status = "failed"
            scout.error_message = f"{type(exc).__name__}: {exc}"
            scout.status_message = "Opponent Scout failed."
            db.commit()
        finally:
            _CANCELLED_SCOUT_IDS.discard(scout_id)
            shutil.rmtree(settings.storage_path / "opponent_scouts" / scout_id / "work", ignore_errors=True)


def _run_scout_sync_wrapper(scout_id: str) -> None:
    asyncio.run(_execute_opponent_scout_job(scout_id))


@router.post("/{scout_id}/run", response_model=OpponentScoutDetailOut)
def run_opponent_scout(
    scout_id: str,
    background_tasks: BackgroundTasks,
    db: Session = Depends(get_db),
):
    scout = db.get(OpponentScout, scout_id)
    if not scout:
        raise HTTPException(status_code=404, detail="Opponent Scout not found.")
    if scout_id in _ACTIVE_SCOUT_IDS or not claim_scout_run(db, scout_id):
        db.refresh(scout)
        raise HTTPException(status_code=409, detail=f"Opponent Scout is '{scout.status}' and cannot be started again yet.")
    _CANCELLED_SCOUT_IDS.discard(scout_id)
    db.refresh(scout)
    background_tasks.add_task(_run_scout_sync_wrapper, scout_id)
    return _to_scout_detail(scout)


@router.post("/{scout_id}/cancel", response_model=OpponentScoutDetailOut)
def cancel_opponent_scout(scout_id: str, db: Session = Depends(get_db)):
    """Cooperatively cancel an in-progress Opponent Scout job between film windows."""
    scout = db.get(OpponentScout, scout_id)
    if not scout:
        raise HTTPException(status_code=404, detail="Opponent Scout not found.")
    if scout.status in ("queued", "fetching_stream", "watching", "aggregating", "synthesizing"):
        _CANCELLED_SCOUT_IDS.add(scout_id)
        scout.status = "cancelled"
        scout.status_message = "Opponent Scout cancelled by coach."
        scout.error_message = ""
        db.commit()
        db.refresh(scout)
    return _to_scout_detail(scout)


@router.post("/{scout_id}/resynthesize", response_model=OpponentScoutDetailOut)
async def resynthesize_opponent_scout_brief(scout_id: str, db: Session = Depends(get_db)):
    """Refresh Stage 3 Scouting Brief from current Play-by-Play events & checkpointed focus observations (~5s, ~$0.01)."""
    scout = db.get(OpponentScout, scout_id)
    if not scout:
        raise HTTPException(status_code=404, detail="Opponent Scout not found.")
    if not scout.events_json and not scout.report_json:
        raise HTTPException(status_code=400, detail="Run the Opponent Scout before refreshing the Scouting Brief.")

    app_cfg = _load_app_settings(db)
    report_style = app_cfg.get("report_style", "clipboard")
    focus_specs = _resolve_focus_specs(db, scout.selected_focuses_json)
    selected_keys = [f.slug for f in focus_specs]
    selected_labels = [f.name for f in focus_specs]
    focus_target_team = scout.focus_target_team if scout.focus_target_team in ("both", "team_a", "team_b") else "both"
    team_a_roster = parse_opponent_roster_text(scout.team_a_roster_text or "")
    team_b_roster = parse_opponent_roster_text(scout.team_b_roster_text or "")

    raw_events: list[OpponentScoutEvent] = []
    for item in scout.events_json or []:
        try:
            raw_events.append(OpponentScoutEvent.model_validate(item))
        except Exception:
            pass

    cp = scout.checkpoint_json if isinstance(scout.checkpoint_json, dict) else {}
    defense_obs: list[DefenseSchemeObservation] = []
    for d in cp.get("defense_observations") or []:
        try:
            defense_obs.append(DefenseSchemeObservation.model_validate(d))
        except Exception:
            pass
    focus_obs: list[FocusObservation] = []
    for fo in cp.get("focus_observations") or []:
        try:
            focus_obs.append(FocusObservation.model_validate(fo))
        except Exception:
            pass

    verified, team_a_stats, team_b_stats = coordinate_and_calculate_opponent_stats(
        raw_events,
        team_a_name=scout.team_a_name,
        team_b_name=scout.team_b_name,
        team_a_color=scout.team_a_color or "",
        team_b_color=scout.team_b_color or "",
        selected_focus_keys=selected_keys,
        focus_target_team=focus_target_team,  # type: ignore[arg-type]
        defense_observations=defense_obs,
        team_a_roster=team_a_roster,
        team_b_roster=team_b_roster,
    )

    existing_report = scout.report_json if isinstance(scout.report_json, dict) else {}
    if not defense_obs and "defenses_run" in selected_keys:
        prev_def_a = (existing_report.get("team_a") or {}).get("defenses_run") or []
        prev_def_b = (existing_report.get("team_b") or {}).get("defenses_run") or []
        if prev_def_a:
            team_a_stats.defenses_run = [DefenseSchemeSummary.model_validate(d) for d in prev_def_a]
        if prev_def_b:
            team_b_stats.defenses_run = [DefenseSchemeSummary.model_validate(d) for d in prev_def_b]

    quarter_scores = compute_quarter_scores(verified)
    pipeline = OpponentScoutPipeline()
    brief = await pipeline.resynthesize_brief(
        title=scout.title,
        team_a=team_a_stats,
        team_b=team_b_stats,
        events=verified,
        focus_specs=focus_specs,
        focus_target_team=focus_target_team,  # type: ignore[arg-type]
        custom_focus_notes=scout.custom_focus_notes or "",
        focus_observations=focus_obs,
        report_style=report_style,
        quarter_scores=quarter_scores,
    )

    rebuilt_sb = _rebuild_scoreboard_verification(
        scout,
        existing_report,
        team_a_stats.points,
        team_b_stats.points,
    )
    rebuilt = OpponentScoutReportOutput(
        team_a=team_a_stats,
        team_b=team_b_stats,
        quarter_scores=quarter_scores,
        scouting_brief=brief,
        scoreboard_verification=rebuilt_sb,
        focus_target_team=focus_target_team,  # type: ignore[arg-type]
        selected_focus_keys=selected_keys,
        selected_focus_labels=selected_labels,
        custom_focus_notes=scout.custom_focus_notes or "",
        total_events_logged=len(verified),
        windows_analyzed=int(cp.get("windows_analyzed") or existing_report.get("windows_analyzed", 1) or 1),
    )

    scout.events_json = [e.model_dump() for e in verified]
    scout.report_json = rebuilt.model_dump()
    scout.status = "ready"
    scout.progress_pct = 100
    scout.status_message = "Scouting Brief refreshed from current play-by-play stats."
    db.commit()
    db.refresh(scout)
    return _to_scout_detail(scout)


@router.get("/{scout_id}/video-stream")
def stream_opponent_scout_video(scout_id: str, request: Request, db: Session = Depends(get_db)):
    """Stream local scout MP4 with HTTP Range (206 Partial Content) support, or redirect to short-lived GCS signed URL."""
    scout = db.get(OpponentScout, scout_id)
    if not scout:
        raise HTTPException(status_code=404, detail="Opponent Scout not found.")

    local_path = Path(scout.video_path) if scout.video_path else None
    if local_path and local_path.exists() and local_path.is_file():
        file_size = local_path.stat().st_size
        range_header = request.headers.get("range")
        if range_header:
            m = re.match(r"bytes=(\d*)-(\d*)", range_header.strip())
            if not m:
                raise HTTPException(status_code=416, detail="Invalid Range header.")
            start_str, end_str = m.group(1), m.group(2)
            start = int(start_str) if start_str else 0
            end = int(end_str) if end_str else min(start + 4 * 1024 * 1024 - 1, file_size - 1)
            if start >= file_size or end < start:
                raise HTTPException(status_code=416, detail="Requested Range Not Satisfiable.")
            end = min(end, file_size - 1)
            content_length = end - start + 1

            def _iter_range():
                with local_path.open("rb") as fh:
                    fh.seek(start)
                    remaining = content_length
                    while remaining > 0:
                        chunk = fh.read(min(65536, remaining))
                        if not chunk:
                            break
                        remaining -= len(chunk)
                        yield chunk

            return StreamingResponse(
                _iter_range(),
                status_code=206,
                media_type="video/mp4",
                headers={
                    "Content-Range": f"bytes {start}-{end}/{file_size}",
                    "Accept-Ranges": "bytes",
                    "Content-Length": str(content_length),
                },
            )

        def _iter_full():
            with local_path.open("rb") as fh:
                while True:
                    chunk = fh.read(65536)
                    if not chunk:
                        break
                    yield chunk

        return StreamingResponse(
            _iter_full(),
            media_type="video/mp4",
            headers={
                "Accept-Ranges": "bytes",
                "Content-Length": str(file_size),
            },
        )

    if scout.gcs_uri and scout.gcs_uri.startswith("gs://"):
        try:
            signed_url = generate_signed_read_url(scout.gcs_uri, expires_sec=3600)
        except Exception as exc:
            raise HTTPException(status_code=500, detail=f"Could not sign GCS video URL: {exc}") from exc
        return RedirectResponse(url=signed_url, status_code=307)

    raise HTTPException(status_code=404, detail="No playable film file is stored for this scout.")


@router.get("/{scout_id}", response_model=OpponentScoutDetailOut)
def get_opponent_scout(scout_id: str, db: Session = Depends(get_db)):
    scout = db.get(OpponentScout, scout_id)
    if not scout:
        raise HTTPException(status_code=404, detail="Opponent Scout not found.")
    return _to_scout_detail(scout)


@router.put("/{scout_id}/events", response_model=OpponentScoutDetailOut)
def update_opponent_scout_events(
    scout_id: str,
    payload: OpponentScoutEventsUpdate,
    db: Session = Depends(get_db),
):
    """Allow coaches to edit/correct charted play-by-play events and deterministically recalculate General Stats, Four Factors, Player Box Score & focus breakdowns."""
    scout = db.get(OpponentScout, scout_id)
    if not scout:
        raise HTTPException(status_code=404, detail="Opponent Scout not found.")

    focus_specs = _resolve_focus_specs(db, scout.selected_focuses_json)
    selected_keys = [f.slug for f in focus_specs]
    selected_labels = [f.name for f in focus_specs]
    focus_target_team = scout.focus_target_team if scout.focus_target_team in ("both", "team_a", "team_b") else "both"
    team_a_roster = parse_opponent_roster_text(scout.team_a_roster_text or "")
    team_b_roster = parse_opponent_roster_text(scout.team_b_roster_text or "")

    cp = scout.checkpoint_json if isinstance(scout.checkpoint_json, dict) else {}
    defense_obs: list[DefenseSchemeObservation] = []
    for d in cp.get("defense_observations") or []:
        try:
            defense_obs.append(DefenseSchemeObservation.model_validate(d))
        except Exception:
            pass

    verified, team_a_stats, team_b_stats = coordinate_and_calculate_opponent_stats(
        payload.events,
        team_a_name=scout.team_a_name,
        team_b_name=scout.team_b_name,
        team_a_color=scout.team_a_color or "",
        team_b_color=scout.team_b_color or "",
        selected_focus_keys=selected_keys,
        focus_target_team=focus_target_team,  # type: ignore[arg-type]
        defense_observations=defense_obs,
        team_a_roster=team_a_roster,
        team_b_roster=team_b_roster,
    )

    existing_report = scout.report_json if isinstance(scout.report_json, dict) else {}
    # Fallback: preserve previously charted defenses_run summaries from legacy reports without checkpoint_json
    if not defense_obs and "defenses_run" in selected_keys:
        prev_def_a = (existing_report.get("team_a") or {}).get("defenses_run") or []
        prev_def_b = (existing_report.get("team_b") or {}).get("defenses_run") or []
        if prev_def_a:
            team_a_stats.defenses_run = [DefenseSchemeSummary.model_validate(d) for d in prev_def_a]
        if prev_def_b:
            team_b_stats.defenses_run = [DefenseSchemeSummary.model_validate(d) for d in prev_def_b]

    existing_brief = existing_report.get("scouting_brief")
    if isinstance(existing_brief, dict):
        brief = OpponentScoutingBriefOutput.model_validate(existing_brief)
    else:
        brief = OpponentScoutingBriefOutput(
            executive_summary=f"Updated stat totals for {scout.team_a_name} vs {scout.team_b_name}.",
        )

    rebuilt_sb = _rebuild_scoreboard_verification(
        scout,
        existing_report,
        team_a_stats.points,
        team_b_stats.points,
    )
    quarter_scores = compute_quarter_scores(verified)

    rebuilt = OpponentScoutReportOutput(
        team_a=team_a_stats,
        team_b=team_b_stats,
        quarter_scores=quarter_scores,
        scouting_brief=brief,
        scoreboard_verification=rebuilt_sb,
        focus_target_team=focus_target_team,  # type: ignore[arg-type]
        selected_focus_keys=selected_keys,
        selected_focus_labels=selected_labels,
        custom_focus_notes=scout.custom_focus_notes or "",
        total_events_logged=len(verified),
        windows_analyzed=int(existing_report.get("windows_analyzed", 1) or 1),
    )

    scout.events_json = [e.model_dump() for e in verified]
    scout.report_json = rebuilt.model_dump()
    db.commit()
    db.refresh(scout)
    return _to_scout_detail(scout)


@router.get("/{scout_id}/export-csv")
def export_opponent_scout_csv(scout_id: str, db: Session = Depends(get_db)):
    scout = db.get(OpponentScout, scout_id)
    if not scout:
        raise HTTPException(status_code=404, detail="Opponent Scout not found.")
    if not scout.report_json:
        raise HTTPException(status_code=400, detail="Run the Opponent Scout before exporting CSV.")
    csv_text = build_opponent_scout_csv(scout.title, scout.game_date, scout.report_json)
    safe_name = "".join(c if c.isalnum() or c in ("-", "_") else "_" for c in scout.title)[:60] or "opponent_scout"
    return Response(
        content=csv_text,
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{safe_name}_box_score.csv"'},
    )


@router.get("/{scout_id}/export-play-by-play-csv")
def export_opponent_scout_play_by_play_csv(scout_id: str, db: Session = Depends(get_db)):
    scout = db.get(OpponentScout, scout_id)
    if not scout:
        raise HTTPException(status_code=404, detail="Opponent Scout not found.")
    if not scout.report_json and not scout.events_json:
        raise HTTPException(status_code=400, detail="Run the Opponent Scout before exporting Play-by-Play CSV.")
    events = scout.events_json if isinstance(scout.events_json, list) else []
    csv_text = build_opponent_scout_play_by_play_csv(
        title=scout.title,
        game_date=scout.game_date,
        team_a_name=scout.team_a_name,
        team_b_name=scout.team_b_name,
        events=events,
        team_a_roster_text=scout.team_a_roster_text or "",
        team_b_roster_text=scout.team_b_roster_text or "",
    )
    safe_name = "".join(c if c.isalnum() or c in ("-", "_") else "_" for c in scout.title)[:60] or "opponent_scout"
    return Response(
        content=csv_text,
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{safe_name}_play_by_play.csv"'},
    )


@router.post("/{scout_id}/publish-drive")
def publish_opponent_scout_drive(scout_id: str, db: Session = Depends(get_db)):
    scout = db.get(OpponentScout, scout_id)
    if not scout:
        raise HTTPException(status_code=404, detail="Opponent Scout not found.")
    if not scout.report_json:
        raise HTTPException(status_code=400, detail="Run the Opponent Scout before publishing to Drive.")

    app_cfg = _load_app_settings(db)
    publisher = GoogleWorkspacePublisher()
    export_dir = settings.storage_path / "exports" / f"scout-{scout.id}"

    try:
        pub = publisher.publish_opponent_scout_report(
            team_name=app_cfg["team_name"],
            scout_title=scout.title,
            game_date=scout.game_date,
            hudl_url=scout.hudl_url,
            report=scout.report_json,
            root_folder=app_cfg["drive_root_folder"],
            local_export_dir=export_dir,
        )
    except Exception as exc:
        logger.exception("Failed publishing Opponent Scout %s to Google Drive", scout_id)
        status_code, detail = extract_google_api_error(exc)
        raise HTTPException(status_code=status_code, detail=detail) from exc
    if pub.get("published_to_drive"):
        scout.drive_folder_url = pub.get("folder_url", "")
        scout.google_doc_url = pub.get("doc_url", "")
        db.commit()
    return pub


@router.delete("/{scout_id}/video", response_model=OpponentScoutDetailOut)
def delete_opponent_scout_video(scout_id: str, db: Session = Depends(get_db)):
    scout = db.get(OpponentScout, scout_id)
    if not scout:
        raise HTTPException(status_code=404, detail="Opponent Scout not found.")
    if scout.video_path:
        Path(scout.video_path).unlink(missing_ok=True)
    if scout.gcs_uri:
        delete_gcs_uri(scout.gcs_uri)
    if scout.gemini_file_name:
        from app.services.gemini_client import GeminiClient

        GeminiClient()._delete_remote_sync(scout.gemini_file_name)
    scout.video_path = ""
    scout.gcs_uri = ""
    scout.video_filename = ""
    scout.gemini_file_name = ""
    scout.gemini_file_uri = ""
    scout.gemini_file_expires_at = None
    db.commit()
    db.refresh(scout)
    return _to_scout_detail(scout)


@router.delete("/{scout_id}", status_code=204)
def delete_opponent_scout(scout_id: str, db: Session = Depends(get_db)):
    scout = db.get(OpponentScout, scout_id)
    if not scout:
        raise HTTPException(status_code=404, detail="Opponent Scout not found.")
    if scout.gcs_uri:
        delete_gcs_uri(scout.gcs_uri)
    if scout.gemini_file_name:
        from app.services.gemini_client import GeminiClient

        GeminiClient()._delete_remote_sync(scout.gemini_file_name)
    db.delete(scout)
    db.commit()
    shutil.rmtree(settings.storage_path / "opponent_scouts" / scout_id, ignore_errors=True)
    shutil.rmtree(settings.storage_path / "exports" / f"scout-{scout_id}", ignore_errors=True)
