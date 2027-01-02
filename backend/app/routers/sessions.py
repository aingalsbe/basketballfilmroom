"""Film Session lifecycle, Hudl MP4 upload, async Swarm runner, Coach's Notes editing, and Google Drive publisher."""

from __future__ import annotations

import asyncio
import datetime as dt
import logging
import shutil
import threading
import uuid
from pathlib import Path

from fastapi import APIRouter, BackgroundTasks, Depends, File, HTTPException, Query, Request, UploadFile
from sqlalchemy.orm import Session

from app.config import settings
from app.db import SessionLocal, get_db
from app.models import AppSetting, DrillTemplate, FilmSession, PlaybookEntry, Player, PlayerReportCard, SessionSegment
from app.schemas import (
    CoachNotesUpdate,
    GcsUploadCompleteRequest,
    GcsUploadUrlRequest,
    GcsUploadUrlResponse,
    ReportCardOut,
    SessionCreate,
    SessionDetailOut,
    SessionListItem,
    VideoImportJobStatus,
    VideoUrlImportRequest,
)
from app.services.gcs_storage import (
    delete_gcs_uri,
    delete_session_gcs_prefix,
    gcs_blob_exists,
    generate_signed_read_url,
    generate_signed_upload_url,
    resolve_hudl_video_url,
    stream_video_url_to_destination,
    upload_local_file_to_gcs,
    validate_public_url,
)
from app.services.google_workspace import GoogleWorkspacePublisher, extract_google_api_error
from app.services.knowledge_extractor import format_playbook_context
from app.services.mailer import build_coach_email_html, send_coach_email
from app.services.job_claim import claim_session_run
from app.services.media_prep import estimate_tier1_cost, parse_timestamp_to_seconds, probe_video_metadata
from app.services.swarm import BasketballFilmSwarm, RosterEntry

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api/sessions", tags=["sessions"])
_ACTIVE_SESSION_IDS: set[str] = set()
_SESSION_START_LOCK = threading.Lock()

_video_import_lock = threading.Lock()
_video_import_jobs: dict[str, dict] = {}


def _load_app_settings(db: Session) -> dict[str, str]:
    rows = db.query(AppSetting).all()
    data = {r.key: r.value for r in rows}
    data.setdefault("team_name", "Varsity Basketball")
    data.setdefault("coach_email", settings.coach_default_email)
    data.setdefault("drive_root_folder", settings.google_drive_root_folder)
    data.setdefault("drive_game_folder", settings.google_drive_game_reports_folder)
    data.setdefault("drive_practice_folder", settings.google_drive_practice_reports_folder)
    data.setdefault("email_provider", settings.email_provider)
    return data


@router.get("", response_model=list[SessionListItem])
def list_sessions(db: Session = Depends(get_db)):
    rows = db.query(FilmSession).order_by(FilmSession.created_at.desc()).all()
    result: list[SessionListItem] = []
    for s in rows:
        grade = ""
        if isinstance(s.team_summary_json, dict):
            grade = str(s.team_summary_json.get("overall_team_grade", ""))
        result.append(
            SessionListItem(
                id=s.id,
                session_type=s.session_type,
                title=s.title,
                session_date=s.session_date,
                opponent=s.opponent,
                status=s.status,
                progress_pct=s.progress_pct,
                execution_mode=s.execution_mode,
                estimated_cost_usd=s.estimated_cost_usd,
                overall_team_grade=grade,
                drive_folder_url=s.drive_folder_url,
                created_at=s.created_at,
            )
        )
    return result


@router.post("", response_model=SessionDetailOut, status_code=201)
def create_session(payload: SessionCreate, db: Session = Depends(get_db)):
    app_cfg = _load_app_settings(db)
    active_players = db.query(Player).filter(Player.active == True).count() or 12  # noqa: E712

    # Compute total active minutes for pre-flight cost estimate
    total_sec = 0.0
    for seg in payload.segments:
        try:
            s_sec = parse_timestamp_to_seconds(seg.start_ts)
            e_sec = parse_timestamp_to_seconds(seg.end_ts)
            if e_sec > s_sec:
                total_sec += e_sec - s_sec
        except ValueError:
            pass
    active_min = (total_sec / 60.0) if total_sec > 0 else (45.0 if payload.session_type == "game" else 30.0)
    est = estimate_tier1_cost(payload.session_type, active_min, active_players)

    session = FilmSession(
        session_type=payload.session_type,
        title=payload.title.strip(),
        session_date=payload.session_date.strip(),
        opponent=payload.opponent.strip(),
        coach_email=(payload.coach_email.strip() or app_cfg["coach_email"]),
        our_jersey_color=payload.our_jersey_color.strip(),
        opponent_jersey_color=payload.opponent_jersey_color.strip(),
        first_half_basket=payload.first_half_basket.strip(),
        official_stats_json=payload.official_stats,
        status="draft",
        progress_pct=0,
        status_message="Ready for Hudl MP4 upload or Swarm analysis.",
        estimated_cost_usd=est["estimated_total_usd"],
        execution_mode="live" if settings.has_gemini_key else "demo",
    )
    db.add(session)
    db.flush()

    for idx, seg in enumerate(payload.segments):
        tpl_id = seg.drill_template_id
        # Save or refine prompt into the reusable Drill Library if requested
        if seg.save_to_library and seg.prompt.strip():
            if tpl_id:
                existing = db.get(DrillTemplate, tpl_id)
                if existing:
                    if existing.default_prompt != seg.prompt.strip():
                        existing.default_prompt = seg.prompt.strip()
                        existing.version += 1
                    existing.default_court_zone = seg.court_zone
                    existing.usage_count += 1
            else:
                new_tpl = DrillTemplate(
                    name=seg.drill_name.strip(),
                    category=seg.drill_category or ("Scrimmage" if seg.segment_type == "scrimmage" else "Defense"),
                    segment_type="scrimmage" if seg.segment_type == "scrimmage" else "drill",
                    default_prompt=seg.prompt.strip(),
                    default_court_zone=seg.court_zone,
                    version=1,
                    usage_count=1,
                )
                db.add(new_tpl)
                db.flush()
                tpl_id = new_tpl.id
        elif tpl_id:
            existing = db.get(DrillTemplate, tpl_id)
            if existing:
                existing.usage_count += 1

        db.add(
            SessionSegment(
                session_id=session.id,
                sort_order=idx,
                start_ts=seg.start_ts.strip(),
                end_ts=seg.end_ts.strip(),
                segment_type=seg.segment_type,
                drill_template_id=tpl_id,
                drill_name=seg.drill_name.strip(),
                prompt=seg.prompt.strip(),
                court_zone=seg.court_zone,
                scrimmage_teams_json=seg.scrimmage_teams,
            )
        )

    db.commit()
    db.refresh(session)
    return session


def _finalize_uploaded_video(session: FilmSession, dest_path: Path, safe_name: str, db: Session) -> FilmSession:
    meta = probe_video_metadata(dest_path)
    session.video_filename = safe_name
    session.video_path = str(dest_path)
    session.duration_sec = meta.get("duration_sec", 0.0)
    # Invalidate any previously cached cloud/remote URIs since the local video file changed;
    # GCS staging (when enabled) runs asynchronously inside the background Swarm worker so upload-complete never hits HTTP 504.
    session.gcs_uri = ""
    session.gemini_file_name = ""
    session.gemini_file_uri = ""
    session.gemini_file_expires_at = None

    if session.duration_sec > 0 and session.session_type == "game":
        est = estimate_tier1_cost("game", session.duration_sec / 60.0)
        session.estimated_cost_usd = est["estimated_total_usd"]
    session.status_message = f"Uploaded {safe_name} ({round(session.duration_sec / 60.0, 1)} min)."
    db.commit()
    db.refresh(session)
    return session


@router.post("/{session_id}/gcs-upload-url", response_model=GcsUploadUrlResponse)
def create_gcs_upload_url(
    session_id: str,
    payload: GcsUploadUrlRequest,
    db: Session = Depends(get_db),
):
    """Issue a V4 Signed PUT URL so the browser can upload an MP4 directly to Google Cloud Storage."""
    session = db.get(FilmSession, session_id)
    if not session:
        raise HTTPException(status_code=404, detail="Session not found.")
    if not settings.use_cloud_video_pipeline:
        raise HTTPException(
            status_code=400,
            detail="Direct GCS uploads require USE_VERTEX_AI=true, GCP_PROJECT_ID, and GCS_BUCKET_NAME.",
        )
    try:
        signed = generate_signed_upload_url(
            session_id=session_id,
            filename=payload.filename,
            content_type=payload.content_type or "video/mp4",
        )
    except Exception as exc:
        logger.exception("Failed generating GCS signed upload URL for session %s", session_id)
        raise HTTPException(status_code=500, detail=f"Could not generate GCS signed upload URL: {exc}") from exc
    return GcsUploadUrlResponse(**signed)


@router.post("/{session_id}/gcs-upload-complete", response_model=SessionDetailOut)
async def complete_gcs_upload(
    session_id: str,
    payload: GcsUploadCompleteRequest,
    db: Session = Depends(get_db),
):
    """Verify a direct Browser -> GCS upload, probe duration via signed URL ffprobe, and attach gs:// URI."""
    session = db.get(FilmSession, session_id)
    if not session:
        raise HTTPException(status_code=404, detail="Session not found.")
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
        logger.warning("GCS finalize probe warning for %s: %s", session_id, exc)
        duration_sec = 0.0

    session.gcs_uri = payload.gcs_uri
    session.video_filename = Path(payload.filename).name or "hudl_film.mp4"
    session.video_path = ""
    session.duration_sec = duration_sec
    session.gemini_file_name = ""
    session.gemini_file_uri = ""
    session.gemini_file_expires_at = None
    if session.duration_sec > 0 and session.session_type == "game":
        est = estimate_tier1_cost("game", session.duration_sec / 60.0)
        session.estimated_cost_usd = est["estimated_total_usd"]
    session.status_message = f"Uploaded {session.video_filename} to GCS ({round(duration_sec / 60.0, 1)} min)."
    db.commit()
    db.refresh(session)
    return session


def _run_video_url_import_worker(job_id: str, session_id: str, raw_url: str, use_gcs: bool) -> None:
    dest_dir = settings.storage_path / "sessions" / session_id

    def _on_progress(pct: int, done_bytes: int, total_bytes: int, msg: str) -> None:
        with _video_import_lock:
            job = _video_import_jobs.get(job_id)
            if job:
                job["progress_pct"] = pct
                job["bytes_transferred"] = done_bytes
                job["total_bytes"] = total_bytes
                job["message"] = msg

    try:
        result = stream_video_url_to_destination(
            raw_url=raw_url,
            session_id=session_id,
            local_dest_dir=dest_dir,
            use_gcs=use_gcs,
            on_progress=_on_progress,
        )
        with SessionLocal() as db:
            session = db.get(FilmSession, session_id)
            if session:
                session.gcs_uri = result["gcs_uri"]
                session.video_path = result["video_path"]
                session.video_filename = result["video_filename"]
                session.duration_sec = result["duration_sec"]
                session.gemini_file_name = ""
                session.gemini_file_uri = ""
                session.gemini_file_expires_at = None
                if session.duration_sec > 0 and session.session_type == "game":
                    est = estimate_tier1_cost("game", session.duration_sec / 60.0)
                    session.estimated_cost_usd = est["estimated_total_usd"]
                target_label = "GCS" if result["gcs_uri"] else "Server"
                session.status_message = (
                    f"Imported {result['video_filename']} from Hudl → {target_label} "
                    f"({round(result['duration_sec'] / 60.0, 1)} min)."
                )
                db.commit()

        with _video_import_lock:
            job = _video_import_jobs.get(job_id)
            if job:
                job["status"] = "ready"
                job["progress_pct"] = 100
                job["bytes_transferred"] = result["bytes_transferred"]
                job["gcs_uri"] = result["gcs_uri"]
                job["video_filename"] = result["video_filename"]
                job["duration_sec"] = result["duration_sec"]
                job["message"] = f"Imported {result['video_filename']} ({round(result['duration_sec'] / 60.0, 1)} min)."
    except Exception as exc:
        logger.exception("Hudl URL import failed for session %s (job %s)", session_id, job_id)
        with _video_import_lock:
            job = _video_import_jobs.get(job_id)
            if job:
                job["status"] = "failed"
                job["error"] = str(exc)
                job["message"] = "Hudl video import failed."


@router.post("/{session_id}/import-video-url", response_model=VideoImportJobStatus, status_code=202)
def start_video_url_import(
    session_id: str,
    payload: VideoUrlImportRequest,
    db: Session = Depends(get_db),
):
    """Stream a Hudl export link (email tracker or direct vtemp.hudl.com MP4/ZIP) straight to GCS or server storage."""
    session = db.get(FilmSession, session_id)
    if not session:
        raise HTTPException(status_code=404, detail="Session not found.")

    try:
        resolved = resolve_hudl_video_url(payload.video_url)
        validate_public_url(resolved)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    job_id = str(uuid.uuid4())
    use_gcs = settings.use_cloud_video_pipeline
    initial = {
        "job_id": job_id,
        "session_id": session_id,
        "status": "running",
        "progress_pct": 1,
        "bytes_transferred": 0,
        "total_bytes": 0,
        "message": "Starting direct Hudl → GCS stream…" if use_gcs else "Starting direct Hudl → Server stream…",
        "error": None,
        "gcs_uri": "",
        "video_filename": "",
        "duration_sec": 0.0,
    }
    with _video_import_lock:
        _video_import_jobs[job_id] = initial

    t = threading.Thread(
        target=_run_video_url_import_worker,
        args=(job_id, session_id, payload.video_url, use_gcs),
        daemon=True,
    )
    t.start()
    return VideoImportJobStatus(**initial)


@router.get("/{session_id}/import-video-url/{job_id}", response_model=VideoImportJobStatus)
def get_video_url_import_status(session_id: str, job_id: str):
    """Poll live transfer progress for an async Hudl URL video import job."""
    with _video_import_lock:
        job = _video_import_jobs.get(job_id)
        if not job or job["session_id"] != session_id:
            raise HTTPException(status_code=404, detail="Video import job not found.")
        return VideoImportJobStatus(**job)


@router.post("/{session_id}/upload-chunk")
async def upload_video_chunk(
    session_id: str,
    request: Request,
    filename: str = Query(..., min_length=1),
    chunk_index: int = Query(..., ge=0),
    offset: int = Query(..., ge=0),
    db: Session = Depends(get_db),
):
    """Accept raw binary video chunks (e.g. 16 MB) directly into /app/data with zero /tmp spooling.

    Writing at explicit byte offset makes automatic chunk retries 100% idempotent.
    """
    session = db.get(FilmSession, session_id)
    if not session:
        raise HTTPException(status_code=404, detail="Session not found.")

    dest_dir = settings.storage_path / "sessions" / session_id
    dest_dir.mkdir(parents=True, exist_ok=True)
    safe_name = Path(filename).name or "hudl_film.mp4"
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


@router.post("/{session_id}/upload-complete", response_model=SessionDetailOut)
async def complete_video_upload(
    session_id: str,
    filename: str = Query(..., min_length=1),
    db: Session = Depends(get_db),
):
    """Finalize a chunked video upload by probing duration/audio metadata via ffprobe."""
    session = db.get(FilmSession, session_id)
    if not session:
        raise HTTPException(status_code=404, detail="Session not found.")

    safe_name = Path(filename).name or "hudl_film.mp4"
    dest_path = settings.storage_path / "sessions" / session_id / safe_name
    if not dest_path.exists():
        raise HTTPException(status_code=404, detail=f"Uploaded video file '{safe_name}' not found on disk.")

    return await asyncio.to_thread(_finalize_uploaded_video, session, dest_path, safe_name, db)


@router.post("/{session_id}/upload-video", response_model=SessionDetailOut)
async def upload_session_video(
    session_id: str,
    file: UploadFile = File(...),
    db: Session = Depends(get_db),
):
    """Legacy single-request multipart upload endpoint (kept for small clips & curl compatibility)."""
    session = db.get(FilmSession, session_id)
    if not session:
        raise HTTPException(status_code=404, detail="Session not found.")

    dest_dir = settings.storage_path / "sessions" / session_id
    dest_dir.mkdir(parents=True, exist_ok=True)
    safe_name = Path(file.filename or "hudl_film.mp4").name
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
        raise HTTPException(status_code=500, detail=f"Failed saving uploaded video to disk: {exc}") from exc
    finally:
        await file.close()

    return await asyncio.to_thread(_finalize_uploaded_video, session, dest_path, safe_name, db)


@router.delete("/{session_id}/video", response_model=SessionDetailOut)
def delete_session_video(session_id: str, db: Session = Depends(get_db)):
    """Delete the stored source MP4 (local & GCS) to free storage while preserving grades, notes, and Google Docs."""
    session = db.get(FilmSession, session_id)
    if not session:
        raise HTTPException(status_code=404, detail="Session not found.")
    if session.video_path:
        p = Path(session.video_path)
        if p.exists():
            try:
                p.unlink()
            except OSError:
                pass
    if session.gcs_uri:
        delete_gcs_uri(session.gcs_uri)
    if session.gemini_file_name:
        from app.services.gemini_client import GeminiClient

        GeminiClient()._delete_remote_sync(session.gemini_file_name)
    work_dir = settings.storage_path / "sessions" / session_id / "work"
    shutil.rmtree(work_dir, ignore_errors=True)
    session.video_path = ""
    session.gcs_uri = ""
    session.video_filename = ""
    session.gemini_file_name = ""
    session.gemini_file_uri = ""
    session.gemini_file_expires_at = None
    db.commit()
    db.refresh(session)
    return session


async def _execute_swarm_job(session_id: str) -> None:
    with _SESSION_START_LOCK:
        if session_id in _ACTIVE_SESSION_IDS:
            logger.warning("Refusing duplicate swarm worker for session %s", session_id)
            return
        _ACTIVE_SESSION_IDS.add(session_id)
    try:
        await _execute_swarm_job_inner(session_id)
    finally:
        with _SESSION_START_LOCK:
            _ACTIVE_SESSION_IDS.discard(session_id)


async def _execute_swarm_job_inner(session_id: str) -> None:
    """Background worker executing Stages 0–4 and persisting grades/report cards."""
    with SessionLocal() as db:
        session = db.get(FilmSession, session_id)
        if not session:
            return
        try:
            players = db.query(Player).filter(Player.active == True).all()  # noqa: E712
            roster = [
                RosterEntry(
                    player_id=p.id,
                    full_name=p.full_name,
                    jersey=p.jersey_for_session(session.session_type),
                    position=p.position,
                    visual_notes=p.visual_notes,
                    photo_path=p.photo_path or "",
                )
                for p in players
            ]
            # If roster table is still empty on a game run, auto-derive roster from official_stats_json
            if not roster and isinstance(session.official_stats_json, dict):
                for row in session.official_stats_json.get("players", []):
                    roster.append(
                        RosterEntry(
                            player_id=f"csv-{row.get('player_num', '0')}",
                            full_name=row.get("player_name", "Player"),
                            jersey=str(row.get("player_num", "0")),
                        )
                    )

            segments = [
                {
                    "id": seg.id,
                    "start_ts": seg.start_ts,
                    "end_ts": seg.end_ts,
                    "segment_type": seg.segment_type,
                    "drill_name": seg.drill_name,
                    "prompt": seg.prompt,
                    "court_zone": seg.court_zone,
                    "scrimmage_teams": seg.scrimmage_teams_json,
                }
                for seg in session.segments
            ]
            drill_names = [d.name for d in db.query(DrillTemplate).all()]
            active_playbook_rows = (
                db.query(PlaybookEntry)
                .filter(PlaybookEntry.active == True)  # noqa: E712
                .all()
            )
            playbook_context = format_playbook_context(
                [
                    {
                        "title": pe.title,
                        "category": pe.category,
                        "grading_rules": pe.grading_rules,
                        "key_principles_json": pe.key_principles_json,
                        "red_flag_breakdowns_json": pe.red_flag_breakdowns_json,
                        "active": pe.active,
                    }
                    for pe in active_playbook_rows
                ]
            )

            swarm_holder: dict[str, BasketballFilmSwarm | None] = {"swarm": None}
            cost_baseline = float(session.estimated_cost_usd or 0.0) if session.has_billed_cost else 0.0

            def _on_progress(stage: str, pct: int, msg: str) -> None:
                with SessionLocal() as p_db:
                    s_row = p_db.get(FilmSession, session_id)
                    if s_row:
                        # Keep synthesizing until the router persists the final artifacts.
                        s_row.status = "synthesizing" if stage == "ready" else stage
                        s_row.progress_pct = 99 if stage == "ready" else pct
                        s_row.status_message = msg
                        active = swarm_holder["swarm"]
                        if active is not None and (active.gemini.usage_calls or active.gemini.cost_incomplete):
                            s_row.estimated_cost_usd = round(cost_baseline + float(active.gemini.total_cost_usd or 0.0), 4)
                            s_row.cost_incomplete = bool(s_row.cost_incomplete or active.gemini.cost_incomplete)
                            s_row.has_billed_cost = True
                        p_db.commit()

            app_cfg = _load_app_settings(db)
            report_style = app_cfg.get("report_style", "clipboard")

            def _on_remote_file_uploaded(file_name: str, file_uri: str) -> None:
                with SessionLocal() as u_db:
                    s_row = u_db.get(FilmSession, session_id)
                    if s_row:
                        s_row.gemini_file_name = file_name
                        s_row.gemini_file_uri = file_uri
                        s_row.gemini_file_expires_at = dt.datetime.now(dt.timezone.utc) + dt.timedelta(hours=47)
                        u_db.commit()

            def _on_stage2_verified(events) -> None:
                with SessionLocal() as v_db:
                    s_row = v_db.get(FilmSession, session_id)
                    if s_row:
                        s_row.verified_events_json = [e.model_dump() for e in events]
                        v_db.commit()

            # Check for non-expired 48h Gemini Files API upload cache (enables instant Re-Run Swarm!)
            cached_remote: tuple[str, str] | None = None
            now_utc = dt.datetime.now(dt.timezone.utc)
            if session.gemini_file_uri and session.gemini_file_expires_at:
                exp = session.gemini_file_expires_at
                if exp.tzinfo is None:
                    exp = exp.replace(tzinfo=dt.timezone.utc)
                if exp > now_utc:
                    cached_remote = (session.gemini_file_name or "", session.gemini_file_uri)

            # If a previous run failed in Stage 3/4 after Stage 2 already checkpointed events, resume at Stage 3 ($0 video re-spend)
            cached_verified = None
            if (
                session.verified_events_json
                and not session.team_summary_json
                and isinstance(session.verified_events_json, list)
            ):
                from app.schemas import ObservedEventSchema

                try:
                    cached_verified = [ObservedEventSchema.model_validate(e) for e in session.verified_events_json]
                except Exception:
                    cached_verified = None

            swarm = BasketballFilmSwarm()
            swarm_holder["swarm"] = swarm
            work_dir = settings.storage_path / "sessions" / session_id / "work"
            video_path = Path(session.video_path) if session.video_path else None

            if (
                settings.use_cloud_video_pipeline
                and video_path is not None
                and video_path.exists()
                and not (session.gcs_uri and session.gcs_uri.startswith("gs://"))
            ):
                file_size_mb = video_path.stat().st_size / (1024 * 1024)
                max_offset_mb = min(1500, settings.gemini_direct_upload_max_mb)
                if file_size_mb <= max_offset_mb:
                    _on_progress(
                        "slicing",
                        4,
                        f"Staging {session.video_filename or video_path.name} ({file_size_mb:.0f} MB) into Google Cloud Storage…",
                    )
                    session.gcs_uri = await asyncio.to_thread(
                        upload_local_file_to_gcs,
                        video_path,
                        session_id,
                    )
                    db.commit()

            result = await swarm.run(
                session_type=session.session_type,
                title=session.title,
                roster=roster,
                segments=segments,
                video_path=video_path,
                work_dir=work_dir,
                official_stats=session.official_stats_json,
                drill_library_names=drill_names,
                playbook_context=playbook_context,
                report_style=report_style,
                our_jersey_color=session.our_jersey_color or "",
                opponent_jersey_color=session.opponent_jersey_color or "",
                first_half_basket=session.first_half_basket or "",
                gcs_uri=session.gcs_uri or "",
                video_duration_sec=session.duration_sec or 0.0,
                cached_remote_file=cached_remote,
                cached_verified_events=cached_verified,
                on_remote_file_uploaded=_on_remote_file_uploaded,
                on_stage2_verified=_on_stage2_verified,
                on_progress=_on_progress,
            )
            swarm.gemini.log_job_usage("film_session", session_id)
            if swarm.gemini.usage_calls or swarm.gemini.cost_incomplete:
                session.estimated_cost_usd = round(cost_baseline + float(swarm.gemini.total_cost_usd or 0.0), 4)
                session.cost_incomplete = bool(session.cost_incomplete or swarm.gemini.cost_incomplete)
                session.has_billed_cost = True

            # Persist 47-hour Gemini Files API cache if a non-GCS remote file was uploaded
            if (
                result.gemini_file_uri
                and not result.gemini_file_uri.startswith("gs://")
                and result.gemini_file_uri != session.gemini_file_uri
            ):
                session.gemini_file_name = result.gemini_file_name
                session.gemini_file_uri = result.gemini_file_uri
                session.gemini_file_expires_at = dt.datetime.now(dt.timezone.utc) + dt.timedelta(hours=47)

            # Persist segment grades, verified events, team summary, and player report cards
            seg_grade_map = {sg.segment_id: sg.model_dump() for sg in result.segment_grades}
            for seg in session.segments:
                if seg.id in seg_grade_map:
                    seg.grade_json = seg_grade_map[seg.id]

            # Clear old report cards on re-run
            db.query(PlayerReportCard).filter(PlayerReportCard.session_id == session.id).delete()
            for pr in result.player_reports:
                db.add(
                    PlayerReportCard(
                        session_id=session.id,
                        player_id=pr.player_id,
                        player_name=pr.player_name,
                        jersey_number=pr.jersey_number,
                        overall_grade=pr.overall_grade,
                        report_json=pr.model_dump(),
                        coach_notes="",
                    )
                )

            session.execution_mode = result.execution_mode
            session.verified_events_json = [e.model_dump() for e in result.verified_events]
            session.team_summary_json = result.team_summary.model_dump()
            session.status = "ready"
            session.progress_pct = 100
            if result.execution_mode == "live":
                live_label = "Live Vertex AI + GCS" if (settings.use_cloud_video_pipeline and session.gcs_uri) else "Live Gemini"
                session.status_message = f"Swarm analysis complete ({live_label})."
            else:
                session.status_message = (
                    "Swarm analysis complete (Demo Mode — add GEMINI_API_KEY or Vertex AI + MP4 for live video grading)."
                )
            session.error_message = ""

            # Optional storage-saver: auto-delete source MP4 (local & GCS) after successful analysis if enabled in Settings
            if app_cfg.get("auto_delete_video", "false").lower() == "true":
                deleted_any = False
                if session.video_path:
                    src = Path(session.video_path)
                    if src.exists():
                        try:
                            src.unlink()
                            session.video_path = ""
                            deleted_any = True
                        except OSError:
                            pass
                if session.gcs_uri:
                    delete_gcs_uri(session.gcs_uri)
                    session.gcs_uri = ""
                    deleted_any = True
                if deleted_any:
                    session.video_filename = ""
                    session.status_message += " Source MP4 auto-deleted to save storage."

            db.commit()
        except Exception as exc:
            logger.exception("Swarm pipeline failed for session %s", session_id)
            if "swarm" in locals():
                swarm.gemini.log_job_usage("film_session", session_id)
                baseline = float(session.estimated_cost_usd or 0.0) if session.has_billed_cost else 0.0
                # If progress already persisted this attempt, baseline may already include it.
                # Recompute from the attempt start when the holder is available.
                if "cost_baseline" in locals():
                    baseline = cost_baseline
                session.estimated_cost_usd = round(baseline + float(swarm.gemini.total_cost_usd or 0.0), 4)
                session.cost_incomplete = bool(session.cost_incomplete or swarm.gemini.cost_incomplete)
                session.has_billed_cost = True
            session.status = "failed"
            session.error_message = f"{type(exc).__name__}: {exc}"
            session.status_message = "Swarm pipeline failed."
            db.commit()
        finally:
            # Always clean up temporary FFmpeg sliced chunks to keep disk usage lean
            shutil.rmtree(settings.storage_path / "sessions" / session_id / "work", ignore_errors=True)


def _run_swarm_sync_wrapper(session_id: str) -> None:
    asyncio.run(_execute_swarm_job(session_id))


@router.post("/{session_id}/run", response_model=SessionDetailOut)
def run_session_swarm(
    session_id: str,
    background_tasks: BackgroundTasks,
    db: Session = Depends(get_db),
):
    session = db.get(FilmSession, session_id)
    if not session:
        raise HTTPException(status_code=404, detail="Session not found.")
    if session_id in _ACTIVE_SESSION_IDS or not claim_session_run(db, session_id):
        db.refresh(session)
        raise HTTPException(status_code=409, detail=f"Session is '{session.status}' and cannot be started again yet.")
    db.refresh(session)
    background_tasks.add_task(_run_swarm_sync_wrapper, session_id)
    return session


@router.get("/{session_id}", response_model=SessionDetailOut)
def get_session_detail(session_id: str, db: Session = Depends(get_db)):
    session = db.get(FilmSession, session_id)
    if not session:
        raise HTTPException(status_code=404, detail="Session not found.")
    return session


@router.patch("/{session_id}/reports/{report_id}", response_model=ReportCardOut)
def update_coach_notes(
    session_id: str,
    report_id: str,
    payload: CoachNotesUpdate,
    db: Session = Depends(get_db),
):
    card = db.get(PlayerReportCard, report_id)
    if not card or card.session_id != session_id:
        raise HTTPException(status_code=404, detail="Player report card not found.")
    card.coach_notes = payload.coach_notes
    if payload.overall_grade:
        card.overall_grade = payload.overall_grade
        rep = dict(card.report_json or {})
        rep["overall_grade"] = payload.overall_grade
        card.report_json = rep
    db.commit()
    db.refresh(card)
    return card


@router.post("/{session_id}/publish-drive")
def publish_to_google_drive_and_email(
    session_id: str,
    send_email: bool = True,
    db: Session = Depends(get_db),
):
    """Stage 5: Publish formatted Google Docs into Basketball/<Game|Practice> Film Reports & email Coach."""
    session = db.get(FilmSession, session_id)
    if not session:
        raise HTTPException(status_code=404, detail="Session not found.")
    if not session.team_summary_json:
        raise HTTPException(status_code=400, detail="Run the Swarm analysis before publishing reports.")

    app_cfg = _load_app_settings(db)
    publisher = GoogleWorkspacePublisher()
    export_dir = settings.storage_path / "exports" / session.id

    cards_payload = [
        {
            "id": c.id,
            "player_name": c.player_name,
            "jersey_number": c.jersey_number,
            "report_json": c.report_json,
            "coach_notes": c.coach_notes,
        }
        for c in session.report_cards
    ]

    try:
        pub_result = publisher.publish_session_packet(
            team_name=app_cfg["team_name"],
            session_type=session.session_type,
            session_date=session.session_date,
            session_title=session.title,
            opponent=session.opponent,
            team_summary=session.team_summary_json,
            player_cards=cards_payload,
            root_folder=app_cfg["drive_root_folder"],
            game_folder=app_cfg["drive_game_folder"],
            practice_folder=app_cfg["drive_practice_folder"],
            local_export_dir=export_dir,
        )
    except Exception as exc:
        logger.exception("Failed publishing Film Session %s to Google Drive", session_id)
        status_code, detail = extract_google_api_error(exc)
        raise HTTPException(status_code=status_code, detail=detail) from exc

    if pub_result.get("published_to_drive"):
        session.drive_folder_id = pub_result["folder_id"]
        session.drive_folder_url = pub_result["folder_url"]
        session.team_summary_doc_url = pub_result["team_summary_doc_url"]
        doc_map = {d["report_card_id"]: d for d in pub_result["player_docs"]}
        for card in session.report_cards:
            if card.id in doc_map:
                card.google_doc_id = doc_map[card.id]["doc_id"]
                card.google_doc_url = doc_map[card.id]["doc_url"]

    email_result = None
    if send_email:
        to_addr = session.coach_email or app_cfg["coach_email"]
        subject, html_body = build_coach_email_html(
            team_name=app_cfg["team_name"],
            session_title=session.title,
            session_date=session.session_date,
            session_type=session.session_type,
            team_summary=session.team_summary_json,
            drive_folder_url=pub_result.get("folder_url", ""),
            summary_doc_url=pub_result.get("team_summary_doc_url", ""),
            target_path=pub_result["target_path"],
        )
        creds = publisher._load_credentials() if app_cfg.get("email_provider") == "gmail" else None
        email_result = send_coach_email(
            to_email=to_addr,
            subject=subject,
            html_body=html_body,
            provider=app_cfg.get("email_provider"),
            gmail_credentials=creds,
        )
        if email_result.get("sent"):
            session.email_sent_at = dt.datetime.now(dt.timezone.utc)

    db.commit()
    return {
        "drive": pub_result,
        "email": email_result,
    }


@router.delete("/{session_id}", status_code=204)
def delete_session(session_id: str, db: Session = Depends(get_db)):
    session = db.get(FilmSession, session_id)
    if not session:
        raise HTTPException(status_code=404, detail="Session not found.")
    if session.gcs_uri:
        delete_session_gcs_prefix(session_id)
    if session.gemini_file_name:
        from app.services.gemini_client import GeminiClient

        GeminiClient()._delete_remote_sync(session.gemini_file_name)
    db.delete(session)
    db.commit()
    shutil.rmtree(settings.storage_path / "sessions" / session_id, ignore_errors=True)
    shutil.rmtree(settings.storage_path / "exports" / session_id, ignore_errors=True)
