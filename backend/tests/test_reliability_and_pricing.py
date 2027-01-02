"""WAL/busy_timeout, startup job recovery, and central Gemini pricing/cost math."""

from __future__ import annotations

from types import SimpleNamespace

from fastapi.testclient import TestClient
from sqlalchemy import text

from app.db import SessionLocal, engine, init_db
from app.main import app
from app.models import FilmSession, LiveGameSession, OpponentScout
from app.services.job_recovery import INTERRUPTED_STATUS, recover_interrupted_jobs
from app.services.media_prep import estimate_tier1_cost
from app.services.pricing import (
    MODEL_PRICES,
    cost_from_usage_metadata,
    cost_usd,
    estimate_video_call_usd,
    extract_usage_metadata,
    video_tokens_per_sec,
)


def test_sqlite_connect_enables_wal_and_busy_timeout():
    init_db()
    with engine.connect() as conn:
        journal = conn.execute(text("PRAGMA journal_mode")).scalar()
        busy = conn.execute(text("PRAGMA busy_timeout")).scalar()
    assert str(journal).lower() == "wal"
    assert int(busy) == 30000


def test_startup_recovery_marks_in_flight_jobs_interrupted():
    init_db()
    with SessionLocal() as db:
        session = FilmSession(
            session_type="game",
            title="Stuck Swarm",
            session_date="2027-01-02",
            status="watching",
            status_message="Watching film…",
        )
        scout = OpponentScout(
            title="Stuck Scout",
            team_a_name="A",
            team_b_name="B",
            status="WATCHING",
            status_message="Watching film…",
        )
        live = LiveGameSession(
            title="Stuck Live Game",
            our_team_name="MCA",
            opponent_name="Opponent",
            status="processing",
            phase="LIVE_Q2",
            status_message="Watching stream…",
        )
        scheduled = LiveGameSession(
            title="Still Scheduled",
            our_team_name="MCA",
            opponent_name="Opponent",
            status="scheduled",
            phase="SCHEDULED",
            status_message="Sleeping until tip-off",
        )
        ready = FilmSession(
            session_type="practice",
            title="Already Ready",
            session_date="2027-01-02",
            status="ready",
        )
        db.add_all([session, scout, live, scheduled, ready])
        db.commit()
        session_id, scout_id, live_id, scheduled_id, ready_id = (
            session.id,
            scout.id,
            live.id,
            scheduled.id,
            ready.id,
        )

        counts = recover_interrupted_jobs(db)
        assert counts["sessions"] >= 1
        assert counts["scouts"] >= 1
        assert counts["live_games"] >= 1

        db.refresh(session)
        db.refresh(scout)
        db.refresh(live)
        db.refresh(scheduled)
        db.refresh(ready)
        assert session.status == INTERRUPTED_STATUS
        assert scout.status == INTERRUPTED_STATUS
        assert live.status == INTERRUPTED_STATUS
        assert live.phase == "INTERRUPTED"
        assert scheduled.status == "scheduled"
        assert ready.status == "ready"
        assert "restart" in (session.status_message or "").lower()

        db.delete(session)
        db.delete(scout)
        db.delete(live)
        db.delete(scheduled)
        db.delete(ready)
        db.commit()

    # Keep ids referenced so a failed assertion still names the rows we created.
    assert session_id and scout_id and live_id and scheduled_id and ready_id


def test_lifespan_recovery_and_live_game_retry(monkeypatch):
    from app.config import settings

    monkeypatch.setattr(settings, "gemini_api_key", "")
    monkeypatch.setattr(settings, "use_vertex_ai", False)
    init_db()
    with SessionLocal() as db:
        live = LiveGameSession(
            title="Restarted Live Game",
            our_team_name="MCA",
            opponent_name="Opponent",
            stream_url="https://example.com/live.m3u8",
            status="watching",
            phase="LIVE_Q1",
            auto_upload_drive=False,
        )
        db.add(live)
        db.commit()
        game_id = live.id

    with TestClient(app) as client:
        detail = client.get(f"/api/live-games/{game_id}").json()
        assert detail["status"] == "interrupted"
        assert detail["phase"] == "INTERRUPTED"

        retry = client.post(f"/api/live-games/{game_id}/retry")
        assert retry.status_code == 200, retry.text
        # Demo mode (no Gemini key) finishes the restarted watcher.
        after = client.get(f"/api/live-games/{game_id}").json()
        assert after["status"] in ("queued", "watching", "completed")
        assert client.delete(f"/api/live-games/{game_id}").status_code == 200


def test_pricing_table_uses_jan_2027_flash_rates():
    flash = MODEL_PRICES["gemini-3.8-flash"]
    assert flash.input_per_million == 1.50
    assert flash.output_per_million == 7.50
    assert video_tokens_per_sec("HIGH", 2.0) == 585
    assert video_tokens_per_sec("MEDIUM", 2.0) == 165
    assert video_tokens_per_sec("LOW", 1.0) == 95


def test_cost_from_usage_metadata_includes_thinking_tokens():
    usage = extract_usage_metadata(
        SimpleNamespace(
            usage_metadata=SimpleNamespace(
                prompt_token_count=1_000_000,
                candidates_token_count=100_000,
                thoughts_token_count=50_000,
                cached_content_token_count=0,
                total_token_count=1_150_000,
            )
        )
    )
    # $1.50 input + 0.15M output/thinking * $7.50 = $1.50 + $1.125 = $2.625
    cost = cost_from_usage_metadata("gemini-3.8-flash", usage)
    assert cost == cost_usd("gemini-3.8-flash", 1_000_000, 150_000)
    assert abs(cost - 2.625) < 1e-9


def test_tier1_and_live_chunk_estimates_no_longer_use_stale_constants():
    game = estimate_tier1_cost("game", 50.0, 12)
    practice = estimate_tier1_cost("practice", 30.0, 12)
    assert game["estimated_total_usd"] > 0
    assert practice["estimated_total_usd"] > 0
    # Old hard-coded 980 tok/s and $0.75/$3.75 under-counted HIGH 2 FPS flash after the Jan 2027 price double.
    stale_game_flash = ((50.0 * 0.68 * 60.0) * 980 / 1_000_000) * 0.75
    assert game["estimated_flash_usd"] != round(stale_game_flash, 2)

    live_tier_b = estimate_video_call_usd(
        model="gemini-3.8-flash",
        duration_sec=30.0,
        fps=2.0,
        resolution="HIGH",
    )
    assert live_tier_b > 0
    assert abs(live_tier_b - 0.022) > 0.001
