"""Tests for GCS + Vertex AI native gs:// ingestion, Practice Segments on GCS, and SSRF-safe Hudl URL streaming."""

from __future__ import annotations

import time
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
from fastapi.testclient import TestClient

from app.config import settings
from app.main import app
from app.schemas import (
    BatchPlayerReportOutput,
    ObservedEventSchema,
    PlayerReportCardOutput,
    PlayerSighting,
    RosterGradeRollup,
    SegmentGradeOutput,
    TeamSummaryOutput,
    WatcherWindowOutput,
)
from app.services.gcs_storage import (
    build_session_blob_name,
    parse_gcs_uri,
    resolve_hudl_video_url,
    validate_public_url,
)
from app.services.perception import Tier1FFmpegVLMPipeline
from app.services.swarm import BasketballFilmSwarm, RosterEntry


def test_resolve_hudl_email_tracking_url_unwraps_forward_param():
    tracker_url = (
        "https://www.hudl.com/notifications-tracking/tracker/"
        "BulkDownloadReady-000000000000000000000001-11111111-2222-3333-4444-555555555555-999999/"
        "email/landing?forward=https%3a%2f%2fvtemp.hudl.com%2f10001%2f20002%2fabc%2f"
        "deadbeef0000000000000001%2fdeadbeef0000000000000001.mp4%3fv%3d1234567890"
    )
    resolved = resolve_hudl_video_url(tracker_url)
    assert resolved == (
        "https://vtemp.hudl.com/10001/20002/abc/"
        "deadbeef0000000000000001/deadbeef0000000000000001.mp4?v=1234567890"
    )


def test_resolve_hudl_direct_url_passthrough_and_invalid_scheme_rejected():
    direct = "https://vtemp.hudl.com/10001/20002/clip.mp4?v=1"
    assert resolve_hudl_video_url(direct) == direct

    with pytest.raises(ValueError):
        resolve_hudl_video_url("file:///etc/passwd")


@pytest.mark.parametrize(
    "bad_url",
    [
        "http://127.0.0.1/secret.mp4",
        "http://localhost:8000/api/health",
        "http://169.254.169.254/latest/meta-data/",
        "http://10.0.0.5/internal.mp4",
        "http://192.168.1.10/video.mp4",
        "http://metadata.google.internal/computeMetadata/v1/",
    ],
)
def test_validate_public_url_blocks_ssrf_targets(bad_url: str):
    with pytest.raises(ValueError):
        validate_public_url(bad_url)


def test_validate_public_url_blocks_hostname_resolving_to_private_ip():
    with pytest.raises(ValueError, match="private or restricted"):
        validate_public_url("https://internal.courtiq.test/secret.mp4")
    with pytest.raises(ValueError, match="private or restricted"):
        validate_public_url("https://metadata.internal.test/latest/meta-data/")


def test_gcs_uri_helpers():
    bucket, blob = parse_gcs_uri("gs://my-team-bucket/courtiq/sessions/abc/game.mp4")
    assert bucket == "my-team-bucket"
    assert blob == "courtiq/sessions/abc/game.mp4"

    name = build_session_blob_name("sess-123", "Game Film #1 (Final).mp4")
    assert name.endswith("/sessions/sess-123/Game_Film_1_Final.mp4")

    with pytest.raises(ValueError):
        parse_gcs_uri("https://storage.googleapis.com/bucket/file.mp4")


def test_perception_pipeline_handles_gcs_game_and_practice_segments(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Full-court segments use zero-CPU gs:// offsets; half-court practice segments seek & crop via signed URL."""
    monkeypatch.setattr(settings, "use_vertex_ai", True)
    monkeypatch.setattr(settings, "gcp_project_id", "test-gcp-project")
    monkeypatch.setattr(settings, "gcs_bucket_name", "test-courtiq-bucket")

    signed_url_calls: list[str] = []
    sliced_sources: list[tuple[str, str]] = []

    def _fake_signed_read(gcs_uri: str, expires_sec: int = 3600) -> str:
        signed_url_calls.append(gcs_uri)
        return "https://storage.googleapis.com/test-courtiq-bucket/signed-practice.mp4?sig=abc"

    def _fake_slice(source_video, window, output_dir: Path) -> Path:
        sliced_sources.append((str(source_video), window.court_zone))
        out = output_dir / f"win_{window.window_index:03d}.mp4"
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_bytes(b"fake-cropped-mp4")
        window.clip_path = out
        return out

    pipeline = Tier1FFmpegVLMPipeline()
    segments = [
        {
            "id": "seg-shell",
            "drill_name": "4-on-4 Shell Drill",
            "segment_type": "drill",
            "start_ts": "01:00",
            "end_ts": "03:00",
            "court_zone": "left_half",
            "prompt": "Grade help-side positioning.",
        },
        {
            "id": "seg-scrim",
            "drill_name": "Full-Court Scrimmage",
            "segment_type": "scrimmage",
            "start_ts": "05:00",
            "end_ts": "07:00",
            "court_zone": "full",
            "prompt": "Grade transition & spacing.",
        },
    ]

    with (
        patch("app.services.gcs_storage.generate_signed_read_url", side_effect=_fake_signed_read),
        patch("app.services.perception.slice_window_with_ffmpeg", side_effect=_fake_slice),
    ):
        windows = pipeline.prepare_windows(
            source_video=None,
            segments=segments,
            session_type="practice",
            work_dir=tmp_path / "work",
            remote_gcs_uri="gs://test-courtiq-bucket/courtiq/sessions/p1/practice.mp4",
            total_duration_hint=600.0,
        )

    assert len(windows) == 2
    half_win = next(w for w in windows if w.segment_id == "seg-shell")
    full_win = next(w for w in windows if w.segment_id == "seg-scrim")

    # Full-court practice segment runs zero-CPU via GCS offset!
    assert full_win.use_remote_offset is True
    assert full_win.clip_path is None

    # Half-court practice segment crops directly via GCS Signed GET URL (no full-file download!)
    assert half_win.use_remote_offset is False
    assert half_win.clip_path is not None and half_win.clip_path.exists()
    assert len(signed_url_calls) == 1
    assert sliced_sources == [("https://storage.googleapis.com/test-courtiq-bucket/signed-practice.mp4?sig=abc", "left_half")]


@pytest.mark.asyncio
async def test_swarm_runs_live_directly_from_gcs_uri_in_vertex_mode(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """When Vertex AI + gs:// URI is present, Swarm runs live with ZERO local file and ZERO upload_video_file calls."""
    monkeypatch.setattr(settings, "use_vertex_ai", True)
    monkeypatch.setattr(settings, "gcp_project_id", "test-gcp-project")
    monkeypatch.setattr(settings, "gcs_bucket_name", "test-courtiq-bucket")
    monkeypatch.setattr(settings, "enable_dead_time_filter", False)

    fake_gemini = MagicMock()
    fake_gemini.is_vertex_ai = True
    fake_gemini.is_live = True

    seen_uris: list[str] = []

    async def _fake_remote_video(**kwargs):
        seen_uris.append(kwargs["file_uri"])
        return WatcherWindowOutput(
            events=[
                ObservedEventSchema(
                    segment_id="full-game",
                    segment_name="Full Game",
                    start_ts="00:15",
                    end_ts="00:25",
                    outcome="success",
                    category="Defense",
                    observation="Strong weak-side help rotation.",
                    players_involved=[
                        PlayerSighting(
                            player_id="p1",
                            player_name="Alex Sample",
                            jersey_seen="10",
                            jersey_color_seen="Navy",
                            visual_cue_seen="white sleeve",
                            confidence="high",
                        )
                    ],
                ),
                ObservedEventSchema(
                    segment_id="full-game",
                    segment_name="Full Game",
                    start_ts="00:45",
                    end_ts="00:55",
                    outcome="success",
                    category="Offense",
                    observation="Crisp skip pass to corner shooter.",
                    players_involved=[
                        PlayerSighting(
                            player_id="p1",
                            player_name="Alex Sample",
                            jersey_seen="10",
                            jersey_color_seen="Navy",
                            visual_cue_seen="white sleeve",
                            confidence="high",
                        )
                    ],
                ),
            ]
        )

    async def _fake_generate_structured(prompt, response_schema, model=None, **kwargs):
        if response_schema is SegmentGradeOutput:
            return SegmentGradeOutput(
                segment_id="full-game",
                drill_name="Full Game",
                segment_type="game_quarter",
                time_range="00:00–02:00",
                team_grade="B+",
                summary="Solid defensive rotations.",
            )
        if response_schema is PlayerReportCardOutput:
            return PlayerReportCardOutput(
                player_id="p1",
                player_name="Alex Sample",
                jersey_number="10",
                overall_grade="A-",
                headline="Active help defender and sharp passer.",
            )
        if response_schema is BatchPlayerReportOutput:
            return BatchPlayerReportOutput(
                reports=[
                    PlayerReportCardOutput(
                        player_id="p1",
                        player_name="Alex Sample",
                        jersey_number="10",
                        overall_grade="A-",
                        headline="Active help defender and sharp passer.",
                    )
                ]
            )
        return TeamSummaryOutput(
            overall_team_grade="B+",
            executive_summary="Crisp execution.",
            roster_rollup=[
                RosterGradeRollup(
                    player_id="p1",
                    player_name="Alex Sample",
                    jersey_number="10",
                    overall_grade="A-",
                    headline="Active help defender",
                )
            ],
        )

    fake_gemini.analyze_remote_video = _fake_remote_video
    fake_gemini.generate_structured = _fake_generate_structured
    fake_gemini.upload_video_file = MagicMock(side_effect=AssertionError("Should NOT call upload_video_file for gs://"))

    swarm = BasketballFilmSwarm(gemini=fake_gemini)
    result = await swarm.run(
        session_type="game",
        title="Game vs Sample High",
        roster=[RosterEntry(player_id="p1", full_name="Alex Sample", jersey="10")],
        segments=[],
        video_path=None,
        work_dir=tmp_path / "work",
        gcs_uri="gs://test-courtiq-bucket/courtiq/sessions/g1/game.mp4",
        video_duration_sec=120.0,
        deferred_retry_cooldown_sec=0.0,
    )

    assert result.execution_mode == "live"
    assert seen_uris == ["gs://test-courtiq-bucket/courtiq/sessions/g1/game.mp4"]
    fake_gemini.upload_video_file.assert_not_called()


def test_session_hudl_url_import_endpoints_and_settings():
    with TestClient(app) as client:
        # Settings exposes Vertex AI & GCS status fields
        cfg_res = client.get("/api/settings")
        assert cfg_res.status_code == 200
        cfg = cfg_res.json()
        assert "vertex_ai_enabled" in cfg
        assert "gcs_enabled" in cfg
        assert "gcs_bucket_name" in cfg

        # Create a session
        create_res = client.post(
            "/api/sessions",
            json={
                "session_type": "practice",
                "title": "Test Hudl Link Practice",
                "session_date": "2026-12-02",
                "opponent": "",
                "coach_email": "coach@example.com",
                "segments": [
                    {
                        "start_ts": "01:00",
                        "end_ts": "10:00",
                        "segment_type": "drill",
                        "drill_name": "4-on-4 Shell Drill",
                        "prompt": "Grade help-side positioning.",
                        "court_zone": "left_half",
                    }
                ],
            },
        )
        assert create_res.status_code == 201
        session_id = create_res.json()["id"]

        # Reject private SSRF URL synchronously with HTTP 400
        bad_res = client.post(
            f"/api/sessions/{session_id}/import-video-url",
            json={"video_url": "http://127.0.0.1/private.mp4"},
        )
        assert bad_res.status_code == 400

        # Valid Hudl URL starts async 202 job and populates session metadata
        fake_stream_result = {
            "gcs_uri": "gs://test-bucket/courtiq/sessions/x/practice.mp4",
            "video_path": "",
            "video_filename": "practice.mp4",
            "duration_sec": 2400.0,
            "bytes_transferred": 500_000_000,
        }
        with (
            patch("app.routers.sessions.validate_public_url", return_value=None),
            patch("app.routers.sessions.stream_video_url_to_destination", return_value=fake_stream_result),
        ):
            start_res = client.post(
                f"/api/sessions/{session_id}/import-video-url",
                json={"video_url": "https://vtemp.hudl.com/10001/20002/practice.mp4?v=1"},
            )
            assert start_res.status_code == 202
            job_id = start_res.json()["job_id"]

            # Poll until ready
            final_job = None
            for _ in range(30):
                poll = client.get(f"/api/sessions/{session_id}/import-video-url/{job_id}")
                assert poll.status_code == 200
                final_job = poll.json()
                if final_job["status"] == "ready":
                    break
                time.sleep(0.05)

            assert final_job is not None
            assert final_job["status"] == "ready"
            assert final_job["gcs_uri"] == fake_stream_result["gcs_uri"]

        detail = client.get(f"/api/sessions/{session_id}").json()
        assert detail["gcs_uri"] == fake_stream_result["gcs_uri"]
        assert detail["video_filename"] == "practice.mp4"
        assert detail["duration_sec"] == 2400.0

        # Clean up test session
        with patch("app.routers.sessions.delete_session_gcs_prefix"):
            del_res = client.delete(f"/api/sessions/{session_id}")
            assert del_res.status_code == 204
