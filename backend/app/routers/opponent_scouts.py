"""Opponent Scout API router: Hudl Fan stream inspection, async scouting pipeline, stat recalculation, and exports."""

from __future__ import annotations

import asyncio
import datetime as dt
import logging
import shutil
from pathlib import Path

from fastapi import APIRouter, BackgroundTasks, Depends, File, HTTPException, Response, UploadFile
from sqlalchemy.orm import Session

from app.config import settings
from app.db import SessionLocal, get_db
from app.models import AppSetting, OpponentScout
from app.schemas import (
    HudlStreamInspectRequest,
    HudlStreamInspectResponse,
    OpponentScoutCreate,
    OpponentScoutDetailOut,
    OpponentScoutEvent,
    OpponentScoutEventsUpdate,
    OpponentScoutListItem,
    OpponentScoutReportOutput,
    OpponentScoutingBriefOutput,
)
from app.services.gcs_storage import (
    delete_gcs_uri,
    upload_local_file_to_gcs,
    validate_public_url,
)
from app.services.google_workspace import GoogleWorkspacePublisher
from app.services.hudl_stream import capture_hudl_stream_to_mp4, inspect_hudl_stream
from app.services.media_prep import parse_timestamp_to_seconds, probe_video_metadata
from app.services.opponent_scout import (
    OpponentScoutPipeline,
    build_opponent_scout_csv,
    coordinate_and_calculate_opponent_stats,
)

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api/opponent-scouts", tags=["opponent-scouts"])


def _load_app_settings(db: Session) -> dict[str, str]:
    rows = db.query(AppSetting).all()
    data = {r.key: r.value for r in rows}
    data.setdefault("team_name", "Varsity Basketball")
    data.setdefault("drive_root_folder", settings.google_drive_root_folder)
    data.setdefault("auto_delete_video", "false")
    return data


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

    # Validate optional start/end timestamps cleanly before saving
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

    scout = OpponentScout(
        title=payload.title.strip(),
        game_date=payload.game_date.strip(),
        hudl_url=hudl_url,
        team_a_name=payload.team_a_name.strip(),
        team_a_color=payload.team_a_color.strip(),
        team_b_name=payload.team_b_name.strip(),
        team_b_color=payload.team_b_color.strip(),
        start_ts=start_ts,
        end_ts=end_ts,
        status="draft",
        progress_pct=0,
        status_message="Ready to capture Hudl stream and run Opponent Scout.",
        execution_mode="live" if settings.has_gemini_key else "demo",
    )
    db.add(scout)
    db.commit()
    db.refresh(scout)
    return scout


@router.post("/{scout_id}/upload-video", response_model=OpponentScoutDetailOut)
async def upload_scout_video(
    scout_id: str,
    file: UploadFile = File(...),
    db: Session = Depends(get_db),
):
    """Optional local MP4 upload for Opponent Scout (e.g., for login-gated or downloaded Hudl games)."""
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

    def _finalize() -> None:
        meta = probe_video_metadata(dest_path)
        scout.video_filename = safe_name
        scout.video_path = str(dest_path)
        scout.duration_sec = float(meta.get("duration_sec", 0.0) or 0.0)
        scout.gemini_file_name = ""
        scout.gemini_file_uri = ""
        scout.gemini_file_expires_at = None
        if settings.use_cloud_video_pipeline:
            scout.gcs_uri = upload_local_file_to_gcs(dest_path, session_id=f"scout-{scout_id}")
        scout.status_message = f"Uploaded {safe_name} ({round(scout.duration_sec / 60.0, 1)} min)."

    await asyncio.to_thread(_finalize)
    db.commit()
    db.refresh(scout)
    return scout


async def _execute_opponent_scout_job(scout_id: str) -> None:
    """Background worker: resolves & captures Hudl Fan stream if needed, then runs Stages 1–3 Opponent Scout."""
    with SessionLocal() as db:
        scout = db.get(OpponentScout, scout_id)
        if not scout:
            return

        def _on_progress(stage: str, pct: int, msg: str) -> None:
            with SessionLocal() as p_db:
                row = p_db.get(OpponentScout, scout_id)
                if row:
                    row.status = stage
                    row.progress_pct = pct
                    row.status_message = msg
                    p_db.commit()

        try:
            app_cfg = _load_app_settings(db)
            has_local = bool(scout.video_path and Path(scout.video_path).exists())
            has_gcs = bool(scout.gcs_uri and scout.gcs_uri.startswith("gs://"))

            # Stage 0: Capture Hudl Fan / HLS stream when live Gemini is active and video isn't staged yet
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

                start_sec = parse_timestamp_to_seconds(scout.start_ts) if scout.start_ts else None
                end_sec = parse_timestamp_to_seconds(scout.end_ts) if scout.end_ts else None
                dest_dir = settings.storage_path / "opponent_scouts" / scout_id
                dest_mp4 = dest_dir / f"hudl_{info.broadcast_id or 'stream'}.mp4"

                def _capture_prog(pct: int, msg: str) -> None:
                    mapped = 8 + int((pct / 100.0) * 18)  # 8% -> 26%
                    _on_progress("fetching_stream", mapped, msg)

                captured = await asyncio.to_thread(
                    capture_hudl_stream_to_mp4,
                    info.resolved_stream_url,
                    dest_mp4,
                    start_sec,
                    end_sec,
                    info.duration_sec,
                    _capture_prog,
                )
                scout.video_path = captured["video_path"]
                scout.video_filename = captured["video_filename"]
                scout.duration_sec = captured["duration_sec"]

                if settings.use_cloud_video_pipeline:
                    _on_progress("fetching_stream", 27, "Staging captured Hudl film into Google Cloud Storage…")
                    scout.gcs_uri = await asyncio.to_thread(
                        upload_local_file_to_gcs,
                        dest_mp4,
                        f"scout-{scout_id}",
                    )
                db.commit()
            elif not settings.has_gemini_key and scout.hudl_url and not scout.broadcast_id:
                # Best-effort metadata inspection in Demo Mode without failing if offline
                try:
                    info = await asyncio.to_thread(inspect_hudl_stream, scout.hudl_url, False)
                    scout.broadcast_id = info.broadcast_id
                    scout.resolved_stream_url = info.resolved_stream_url
                    if not scout.game_date and info.game_date:
                        scout.game_date = info.game_date
                    db.commit()
                except Exception:
                    pass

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

            # Reuse non-expired 48h Gemini Files API upload cache
            cached_remote: tuple[str, str] | None = None
            now_utc = dt.datetime.now(dt.timezone.utc)
            if scout.gemini_file_uri and scout.gemini_file_expires_at:
                exp = scout.gemini_file_expires_at
                if exp.tzinfo is None:
                    exp = exp.replace(tzinfo=dt.timezone.utc)
                if exp > now_utc:
                    cached_remote = (scout.gemini_file_name or "", scout.gemini_file_uri)

            # Resume from Stage 2 checkpoint if Stage 3 failed previously
            cached_events = None
            if scout.events_json and not scout.report_json and isinstance(scout.events_json, list):
                try:
                    cached_events = [OpponentScoutEvent.model_validate(e) for e in scout.events_json]
                except Exception:
                    cached_events = None

            pipeline = OpponentScoutPipeline()
            work_dir = settings.storage_path / "opponent_scouts" / scout_id / "work"
            video_path = Path(scout.video_path) if scout.video_path else None

            result = await pipeline.run(
                title=scout.title,
                team_a_name=scout.team_a_name,
                team_b_name=scout.team_b_name,
                team_a_color=scout.team_a_color or "",
                team_b_color=scout.team_b_color or "",
                video_path=video_path,
                work_dir=work_dir,
                gcs_uri=scout.gcs_uri or "",
                video_duration_sec=scout.duration_sec or 0.0,
                cached_remote_file=cached_remote,
                cached_events=cached_events,
                on_remote_file_uploaded=_on_remote_uploaded,
                on_stage2_verified=_on_stage2_verified,
                on_progress=_on_progress,
            )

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
            scout.report_json = result.report.model_dump()
            # Persist observed team colors if they were empty initially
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

            # Optional storage-saver: auto-delete captured MP4 after successful analysis if enabled in Settings
            if app_cfg.get("auto_delete_video", "false").lower() == "true":
                if scout.video_path:
                    Path(scout.video_path).unlink(missing_ok=True)
                    scout.video_path = ""
                if scout.gcs_uri:
                    delete_gcs_uri(scout.gcs_uri)
                    scout.gcs_uri = ""
                scout.video_filename = ""

            db.commit()
        except Exception as exc:
            logger.exception("Opponent Scout pipeline failed for %s", scout_id)
            scout.status = "failed"
            scout.error_message = f"{type(exc).__name__}: {exc}"
            scout.status_message = "Opponent Scout failed."
            db.commit()
        finally:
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
    scout.status = "queued"
    scout.progress_pct = 3
    scout.status_message = "Queued for Opponent Scout film analysis…"
    scout.error_message = ""
    db.commit()
    db.refresh(scout)
    background_tasks.add_task(_run_scout_sync_wrapper, scout_id)
    return scout


@router.get("/{scout_id}", response_model=OpponentScoutDetailOut)
def get_opponent_scout(scout_id: str, db: Session = Depends(get_db)):
    scout = db.get(OpponentScout, scout_id)
    if not scout:
        raise HTTPException(status_code=404, detail="Opponent Scout not found.")
    return scout


@router.put("/{scout_id}/events", response_model=OpponentScoutDetailOut)
def update_opponent_scout_events(
    scout_id: str,
    payload: OpponentScoutEventsUpdate,
    db: Session = Depends(get_db),
):
    """Allow coaches to edit/correct charted play-by-play events and deterministically recalculate both teams' stats & 3PT shooters."""
    scout = db.get(OpponentScout, scout_id)
    if not scout:
        raise HTTPException(status_code=404, detail="Opponent Scout not found.")

    verified, team_a_stats, team_b_stats = coordinate_and_calculate_opponent_stats(
        payload.events,
        team_a_name=scout.team_a_name,
        team_b_name=scout.team_b_name,
        team_a_color=scout.team_a_color or "",
        team_b_color=scout.team_b_color or "",
    )

    existing_report = scout.report_json if isinstance(scout.report_json, dict) else {}
    existing_brief = existing_report.get("scouting_brief")
    if isinstance(existing_brief, dict):
        brief = OpponentScoutingBriefOutput.model_validate(existing_brief)
    else:
        brief = OpponentScoutingBriefOutput(
            executive_summary=f"Updated stat totals for {scout.team_a_name} vs {scout.team_b_name}.",
        )

    rebuilt = OpponentScoutReportOutput(
        team_a=team_a_stats,
        team_b=team_b_stats,
        scouting_brief=brief,
        total_events_logged=len(verified),
        windows_analyzed=int(existing_report.get("windows_analyzed", 1) or 1),
    )

    scout.events_json = [e.model_dump() for e in verified]
    scout.report_json = rebuilt.model_dump()
    db.commit()
    db.refresh(scout)
    return scout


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
        headers={"Content-Disposition": f'attachment; filename="{safe_name}.csv"'},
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

    pub = publisher.publish_opponent_scout_report(
        team_name=app_cfg["team_name"],
        scout_title=scout.title,
        game_date=scout.game_date,
        hudl_url=scout.hudl_url,
        report=scout.report_json,
        root_folder=app_cfg["drive_root_folder"],
        local_export_dir=export_dir,
    )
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
    return scout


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
