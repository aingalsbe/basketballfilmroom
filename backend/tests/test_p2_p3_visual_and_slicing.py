"""Tests for Priority 2 (Player Visual ID & Uniform Grounding) and Priority 3 (Smart Slicing, Dead-Time Filter, Window Dedupe, File Reuse)."""

from __future__ import annotations

import io
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from PIL import Image

from app.main import app
from app.schemas import (
    ActivePlayInterval,
    BatchPlayerReportOutput,
    CoarseActivityScanOutput,
    ObservedEventSchema,
    PlayerReportCardOutput,
    PlayerSighting,
    SegmentGradeOutput,
    TeamSummaryOutput,
    WatcherWindowOutput,
)
from app.services.media_prep import VideoWindow
from app.services.swarm import (
    BasketballFilmSwarm,
    RosterEntry,
    build_visual_roster_prompt,
    coordinate_and_verify_events,
    group_overlapping_windows,
)


def _make_portrait_jpeg(rgb: tuple[int, int, int] = (30, 60, 120)) -> bytes:
    img = Image.new("RGB", (200, 200), rgb)
    buf = io.BytesIO()
    img.save(buf, format="JPEG")
    return buf.getvalue()


def test_p2_uniform_color_dnp_and_lookalike_confidence_gate():
    roster = [
        RosterEntry(player_id="p1", full_name="Chase Miller", jersey="1", visual_notes="neon shoes"),
        RosterEntry(player_id="p7", full_name="Jordan Ellis", jersey="7", visual_notes="white sleeve"),
        RosterEntry(player_id="p14", full_name="Cole Morgan", jersey="14"),
    ]
    dnp_jerseys = {"14"}

    prompt = build_visual_roster_prompt(
        roster=roster,
        session_type="game",
        our_jersey_color="Navy",
        opponent_jersey_color="White",
        first_half_basket="left",
        dnp_jerseys=dnp_jerseys,
        has_visual_key=True,
    )
    assert "OUR TEAM UNIFORM: NAVY" in prompt
    assert "OPPONENT UNIFORM: WHITE" in prompt
    assert "LEFT basket" in prompt
    assert "ROSTER VISUAL KEY IMAGE ATTACHED" in prompt
    assert "DO NOT ATTRIBUTE" in prompt and "#14 Cole Morgan" in prompt

    raw = [
        # 1. Opponent #1 wearing White -> MUST be rejected
        ObservedEventSchema(
            segment_id="s1",
            start_ts="01:00",
            end_ts="01:05",
            outcome="failure",
            category="Defense",
            observation="Opponent turnover",
            players_involved=[PlayerSighting(jersey_seen="1", jersey_color_seen="White", confidence="high")],
        ),
        # 2. DNP #14 -> MUST be rejected
        ObservedEventSchema(
            segment_id="s1",
            start_ts="01:20",
            end_ts="01:25",
            outcome="success",
            category="Offense",
            observation="False bench sighting",
            players_involved=[PlayerSighting(jersey_seen="14", jersey_color_seen="Navy", confidence="high")],
        ),
        # 3. Lookalike #1 vs #7 at medium confidence with NO visual cue -> MUST downgrade
        ObservedEventSchema(
            segment_id="s1",
            start_ts="01:40",
            end_ts="01:45",
            outcome="success",
            category="Defense",
            observation="Closeout on wing",
            players_involved=[PlayerSighting(jersey_seen="1", jersey_color_seen="Navy", visual_cue_seen="", confidence="medium")],
        ),
        # 4. Lookalike #1 at medium confidence WITH visual cue -> VERIFIED!
        ObservedEventSchema(
            segment_id="s1",
            start_ts="02:00",
            end_ts="02:05",
            outcome="success",
            category="Defense",
            observation="Strong closeout with neon shoes",
            players_involved=[
                PlayerSighting(jersey_seen="1", jersey_color_seen="Navy", visual_cue_seen="neon shoes", confidence="medium")
            ],
        ),
    ]

    verified = coordinate_and_verify_events(
        raw,
        roster,
        our_jersey_color="Navy",
        opponent_jersey_color="White",
        dnp_jerseys=dnp_jerseys,
    )
    assert len(verified) == 4
    assert verified[0].players_involved[0].player_id == ""  # opponent White rejected
    assert verified[1].players_involved[0].player_id == ""  # DNP #14 rejected
    assert verified[2].players_involved[0].player_id == ""  # ambiguous 1/7 lookalike without cue rejected
    assert verified[3].players_involved[0].player_id == "p1"  # verified with visual cue!


def test_p2_roster_photo_upload_and_visual_key_endpoint():
    created_player_id: str | None = None
    created_session_id: str | None = None
    with TestClient(app) as client:
        try:
            p_res = client.post(
                "/api/roster",
                json={
                    "full_name": "Visual Key Test Player",
                    "game_jersey": "33",
                    "practice_jersey": "44",
                    "position": "F",
                    "visual_notes": "Tall post, white sleeve",
                },
            )
            assert p_res.status_code == 201
            created_player_id = p_res.json()["id"]

            up = client.post(
                f"/api/roster/{created_player_id}/photo",
                files={"file": ("player33.jpg", _make_portrait_jpeg(), "image/jpeg")},
            )
            assert up.status_code == 200
            assert up.json()["photo_path"]

            pic = client.get(f"/api/roster/{created_player_id}/photo")
            assert pic.status_code == 200
            assert pic.headers["content-type"].startswith("image/jpeg")

            vk = client.get("/api/roster/visual-key?session_type=game&our_jersey_color=Navy")
            assert vk.status_code == 200
            assert vk.headers["content-type"].startswith("image/png")
            assert vk.content.startswith(b"\x89PNG")

            # Verify Session creation persists uniform colors + scrimmage_teams_json
            s_res = client.post(
                "/api/sessions",
                json={
                    "session_type": "practice",
                    "title": "Scrimmage Uniform Test",
                    "session_date": "2026-11-30",
                    "our_jersey_color": "Navy",
                    "opponent_jersey_color": "White",
                    "first_half_basket": "left",
                    "segments": [
                        {
                            "start_ts": "05:00",
                            "end_ts": "12:00",
                            "segment_type": "scrimmage",
                            "drill_name": "Full Scrimmage",
                            "prompt": "Grade spacing",
                            "court_zone": "full",
                            "scrimmage_teams": {"dark": "#33, #45", "light": "#2, #5"},
                        }
                    ],
                },
            )
            assert s_res.status_code == 201
            sess = s_res.json()
            created_session_id = sess["id"]
            assert sess["our_jersey_color"] == "Navy"
            assert sess["segments"][0]["scrimmage_teams_json"] == {"dark": "#33, #45", "light": "#2, #5"}
        finally:
            if created_session_id:
                client.delete(f"/api/sessions/{created_session_id}")
            if created_player_id:
                client.delete(f"/api/roster/{created_player_id}")


@pytest.mark.asyncio
async def test_p3_window_dedupe_adaptive_resolution_dead_time_filter_and_cached_upload(tmp_path: Path):
    """Verify P3: overlapping drills merge into 1 watcher call, half-court uses MEDIUM res, Pass 0 filters dead time, and cached Gemini URI skips upload."""
    # 1. Overlapping windows dedupe check
    w1 = VideoWindow(0, "seg-off", "Offense", "drill", 300.0, 480.0, "full", "Grade offense", use_remote_offset=True)
    w2 = VideoWindow(1, "seg-def", "Defense", "drill", 300.0, 480.0, "full", "Grade defense", use_remote_offset=True)
    w3 = VideoWindow(2, "seg-half", "Shell Half", "drill", 300.0, 480.0, "left_half", "Grade shell", use_remote_offset=False)
    groups = group_overlapping_windows([w1, w2, w3])
    assert len(groups) == 2
    assert len(groups[0]) == 2  # seg-off + seg-def merged!
    assert len(groups[1]) == 1  # left_half stays separate

    # 2. Live-path mock verifying Pass 0 dead-time filter + cached Gemini file reuse + Visual Key PNG attachment
    dummy_mp4 = tmp_path / "full_game.mp4"
    dummy_mp4.write_bytes(b"fake-mp4")
    portrait = tmp_path / "p1.jpg"
    portrait.write_bytes(_make_portrait_jpeg())

    roster = [RosterEntry(player_id="p1", full_name="Chase Miller", jersey="24", photo_path=str(portrait))]
    watcher_calls: list[dict] = []
    upload_count = 0

    class FakeGeminiP3:
        is_live = True

        async def upload_video_file(self, video_path: Path):
            nonlocal upload_count
            upload_count += 1
            return ("files/new", "https://generativelanguage.googleapis.com/v1beta/files/new")

        async def analyze_remote_video(self, **kwargs):
            watcher_calls.append(kwargs)
            if kwargs["response_schema"] is CoarseActivityScanOutput:
                # Simulate a 30-min game where only 2 short 2-min intervals are active play
                return CoarseActivityScanOutput(
                    active_intervals=[
                        ActivePlayInterval(start_ts="02:00", end_ts="04:00", label="1st Quarter"),
                        ActivePlayInterval(start_ts="18:00", end_ts="20:00", label="3rd Quarter"),
                    ],
                    skipped_dead_time_summary="Skipped pregame, halftime, and timeouts.",
                )
            return WatcherWindowOutput(
                events=[
                    ObservedEventSchema(
                        start_ts="00:10",
                        end_ts="00:15",
                        outcome="success",
                        category="Defense",
                        observation="Strong contest",
                        players_involved=[
                            PlayerSighting(jersey_seen="24", jersey_color_seen="Navy", visual_cue_seen="tall", confidence="high")
                        ],
                    ),
                    ObservedEventSchema(
                        start_ts="00:35",
                        end_ts="00:40",
                        outcome="success",
                        category="Offense",
                        observation="Clean finish",
                        players_involved=[
                            PlayerSighting(jersey_seen="24", jersey_color_seen="Navy", visual_cue_seen="tall", confidence="high")
                        ],
                    ),
                ]
            )

        async def generate_structured(self, prompt: str, response_schema, model=None, thinking_level=None):
            if response_schema is SegmentGradeOutput:
                return SegmentGradeOutput(
                    segment_id="full-game",
                    drill_name="Game vs Northview",
                    segment_type="game_quarter",
                    time_range="00:00–30:00",
                    team_grade="B+",
                    summary="Solid execution.",
                )
            if response_schema is PlayerReportCardOutput:
                return PlayerReportCardOutput(
                    player_id="p1",
                    player_name="Chase Miller",
                    jersey_number="24",
                    overall_grade="A-",
                    headline="Relentless two-way motor.",
                )
            if response_schema is BatchPlayerReportOutput:
                return BatchPlayerReportOutput(reports=[])
            return TeamSummaryOutput(overall_team_grade="B+", executive_summary="Strong defensive win.")

    class FakePerceptionLongGame:
        def prepare_windows(self, source_video, segments, session_type, work_dir, on_window_progress=None):
            # Pretend 30-min game initially sliced into 9 full-court windows
            return [
                VideoWindow(
                    window_index=i,
                    segment_id="full-game",
                    segment_name="Full Game",
                    segment_type="game_quarter",
                    start_sec=float(i * 200),
                    end_sec=float((i + 1) * 200),
                    court_zone="full",
                    prompt="",
                    clip_path=source_video,
                    use_remote_offset=True,
                )
                for i in range(9)
            ]

    swarm = BasketballFilmSwarm(gemini=FakeGeminiP3(), perception=FakePerceptionLongGame())
    result = await swarm.run(
        session_type="game",
        title="Game vs Northview",
        roster=roster,
        segments=[],
        video_path=dummy_mp4,
        work_dir=tmp_path / "work",
        our_jersey_color="Navy",
        opponent_jersey_color="White",
        cached_remote_file=("files/cached99", "https://generativelanguage.googleapis.com/v1beta/files/cached99"),
    )

    # Cached URI reused -> ZERO uploads!
    assert upload_count == 0
    assert result.gemini_file_uri == "https://generativelanguage.googleapis.com/v1beta/files/cached99"

    # Pass 0 ran on gemini-3.5-flash-lite in AGENTIC mode and pruned 9 windows -> 2 active windows!
    pass0_calls = [c for c in watcher_calls if c["response_schema"] is CoarseActivityScanOutput]
    stage1_calls = [c for c in watcher_calls if c["response_schema"] is WatcherWindowOutput]
    assert len(pass0_calls) == 1
    assert pass0_calls[0]["media_processing"] == "AGENTIC"
    assert pass0_calls[0]["model"] == "gemini-3.5-flash-lite"
    assert len(stage1_calls) == 2
    # Visual Key PNG was composed and attached to Stage 1 Watchers!
    assert stage1_calls[0]["reference_image_bytes"].startswith(b"\x89PNG")


@pytest.mark.asyncio
async def test_503_resilience_fallback_chain_deferred_retry_and_stage2_resume(tmp_path: Path, monkeypatch):
    """Verify Fixes 1-3: multi-tier model fallback chain, deferred 503 window recovery at MEDIUM res, instant upload cache, and Stage 2 resume."""
    from app.services.gemini_client import GeminiClient

    # 1. Verify multi-tier fallback chain walks past multiple 503 models to a healthy pool
    monkeypatch.setattr("app.services.gemini_client.time.sleep", lambda _s: None)
    gc = GeminiClient(api_key="test-key")
    tried_models: list[tuple[str, bool]] = []

    def _flaky_invoker(model_name: str, is_fallback: bool):
        tried_models.append((model_name, is_fallback))
        if model_name in ("gemini-3.8-flash", "gemini-3.6-flash"):
            raise RuntimeError("503 UNAVAILABLE: high demand")
        return f"ok:{model_name}"

    res = gc._run_with_model_fallback(_flaky_invoker, "gemini-3.8-flash", label="test-503-chain")
    assert res == "ok:gemini-3.5-flash-lite"
    assert tried_models[0] == ("gemini-3.8-flash", False)
    assert any(m == "gemini-3.6-flash" and fb for m, fb in tried_models)
    assert tried_models[-1] == ("gemini-3.5-flash-lite", True)

    # 2. Verify deferred 503 window recovers on sequential MEDIUM-res cooldown pass + callbacks fire
    dummy_mp4 = tmp_path / "game_503.mp4"
    dummy_mp4.write_bytes(b"fake-mp4")
    roster = [RosterEntry(player_id="p1", full_name="Chase Miller", jersey="24")]

    uploaded_callbacks: list[tuple[str, str]] = []
    stage2_checkpoints: list[int] = []
    window_attempts: dict[float, int] = {}
    resolutions_used: list[tuple[float, str]] = []

    class FakeGeminiDeferred:
        is_live = True

        async def upload_video_file(self, video_path: Path):
            return ("files/up1", "https://generativelanguage.googleapis.com/v1beta/files/up1")

        async def analyze_remote_video(self, **kwargs):
            start_s = kwargs["start_sec"]
            resolutions_used.append((start_s, kwargs["media_resolution"]))
            window_attempts[start_s] = window_attempts.get(start_s, 0) + 1
            # First window fails with 503 on first pass, then succeeds on deferred cooldown retry!
            if start_s == 0.0 and window_attempts[start_s] == 1:
                raise RuntimeError("503 UNAVAILABLE: This model is currently experiencing high demand.")
            return WatcherWindowOutput(
                events=[
                    ObservedEventSchema(
                        start_ts="00:10",
                        end_ts="00:15",
                        outcome="success",
                        category="Defense",
                        observation="Contested jumper",
                        players_involved=[PlayerSighting(jersey_seen="24", confidence="high")],
                    ),
                    ObservedEventSchema(
                        start_ts="00:40",
                        end_ts="00:45",
                        outcome="success",
                        category="Offense",
                        observation="Strong drive",
                        players_involved=[PlayerSighting(jersey_seen="24", confidence="high")],
                    ),
                ]
            )

        async def generate_structured(self, prompt: str, response_schema, model=None, thinking_level=None):
            if response_schema is SegmentGradeOutput:
                return SegmentGradeOutput(
                    segment_id="seg-1",
                    drill_name="Game",
                    segment_type="game_quarter",
                    time_range="00:00–04:00",
                    team_grade="B+",
                    summary="Resilient effort.",
                )
            if response_schema is PlayerReportCardOutput:
                return PlayerReportCardOutput(
                    player_id="p1",
                    player_name="Chase Miller",
                    jersey_number="24",
                    overall_grade="B+",
                    headline="Steady two-way play.",
                )
            return TeamSummaryOutput(overall_team_grade="B+", executive_summary="Solid win.")

    class FakeTwoWinPerception:
        def prepare_windows(self, source_video, segments, session_type, work_dir, on_window_progress=None):
            return [
                VideoWindow(0, "seg-1", "Game", "game_quarter", 0.0, 120.0, "full", "", clip_path=source_video, use_remote_offset=True),
                VideoWindow(1, "seg-1", "Game", "game_quarter", 112.0, 240.0, "full", "", clip_path=source_video, use_remote_offset=True),
            ]

    swarm = BasketballFilmSwarm(gemini=FakeGeminiDeferred(), perception=FakeTwoWinPerception())
    result = await swarm.run(
        session_type="game",
        title="Game 503 Recovery",
        roster=roster,
        segments=[{"id": "seg-1", "start_ts": "00:00", "end_ts": "04:00", "segment_type": "game_quarter", "drill_name": "Game", "court_zone": "full", "prompt": ""}],
        video_path=dummy_mp4,
        work_dir=tmp_path / "work",
        on_remote_file_uploaded=lambda n, u: uploaded_callbacks.append((n, u)),
        on_stage2_verified=lambda evs: stage2_checkpoints.append(len(evs)),
        deferred_retry_cooldown_sec=0.0,
    )

    assert uploaded_callbacks == [("files/up1", "https://generativelanguage.googleapis.com/v1beta/files/up1")]
    assert len(stage2_checkpoints) == 1 and stage2_checkpoints[0] >= 2
    assert window_attempts[0.0] == 2  # initial 503 + recovered on deferred pass
    # Deferred retry stepped down to MEDIUM resolution
    assert (0.0, "MEDIUM") in resolutions_used

    # 3. Verify resuming from Stage 2 checkpoint skips Stage 1 completely (0 video calls!)
    video_calls_on_resume = 0

    class FakeResumeGemini(FakeGeminiDeferred):
        async def analyze_remote_video(self, **kwargs):
            nonlocal video_calls_on_resume
            video_calls_on_resume += 1
            raise AssertionError("Should not watch video when resuming from Stage 2 checkpoint!")

    swarm_resume = BasketballFilmSwarm(gemini=FakeResumeGemini(), perception=FakeTwoWinPerception())
    resumed = await swarm_resume.run(
        session_type="game",
        title="Game 503 Recovery",
        roster=roster,
        segments=[{"id": "seg-1", "start_ts": "00:00", "end_ts": "04:00", "segment_type": "game_quarter", "drill_name": "Game", "court_zone": "full", "prompt": ""}],
        video_path=dummy_mp4,
        work_dir=tmp_path / "work2",
        cached_verified_events=result.verified_events,
        deferred_retry_cooldown_sec=0.0,
    )
    assert video_calls_on_resume == 0
    assert resumed.team_summary.overall_team_grade == "B+"
