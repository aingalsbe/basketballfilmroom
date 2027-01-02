"""Tests for Swarm Stages 0–4: FFmpeg slicing, Jersey Gate, Overlap Dedupe, Practice & Game runs."""

from pathlib import Path
import subprocess
import pytest

from app.schemas import ObservedEventSchema, PlayerSighting
from app.services.gamestats_parser import parse_gamestats_csv
from app.services.media_prep import VideoWindow, build_analysis_windows, slice_window_with_ffmpeg
from app.services.swarm import BasketballFilmSwarm, RosterEntry, coordinate_and_verify_events

SAMPLE_CSV_PATH = Path(__file__).parent / "fixtures" / "sample_gamestats.csv"


def test_jersey_confidence_gate_and_overlap_dedupe():
    roster = [
        RosterEntry(player_id="p-chase", full_name="Chase Miller", jersey="45"),
        RosterEntry(player_id="p-jordan", full_name="Jordan Ellis", jersey="2"),
    ]
    raw = [
        ObservedEventSchema(
            segment_id="seg-1",
            segment_name="4-on-4 Shell Drill",
            start_ts="02:15",
            end_ts="02:27",
            outcome="success",
            category="Defense",
            observation="Strong closeout with high hand and vocal callout",
            players_involved=[PlayerSighting(jersey_seen="45", confidence="high")],
        ),
        ObservedEventSchema(
            segment_id="seg-1",
            segment_name="4-on-4 Shell Drill",
            start_ts="02:18",
            end_ts="02:29",
            outcome="success",
            category="Defense",
            observation="Strong closeout with high hand and vocal callout",
            players_involved=[PlayerSighting(jersey_seen="45", confidence="high")],
        ),
        ObservedEventSchema(
            segment_id="seg-1",
            segment_name="4-on-4 Shell Drill",
            start_ts="04:10",
            end_ts="04:20",
            outcome="failure",
            category="Defense",
            observation="Late weak-side rotation on baseline drive",
            players_involved=[
                PlayerSighting(jersey_seen="99", confidence="high"),
                PlayerSighting(jersey_seen="2", confidence="low"),
            ],
        ),
    ]

    verified = coordinate_and_verify_events(raw, roster)
    assert len(verified) == 2
    assert verified[0].players_involved[0].player_id == "p-chase"
    assert verified[0].players_involved[0].player_name == "Chase Miller"
    assert all(s.player_id == "" and s.player_name == "Team / Unconfirmed Player" for s in verified[1].players_involved)


def test_all_gemini_response_schemas_have_zero_empty_objects():
    """Regression guard: Gemini API rejects OBJECT schemas without explicit properties (HTTP 400)."""
    from google.genai import _transformers
    from app.schemas import (
        BatchPlayerReportOutput,
        CoarseActivityScanOutput,
        DrillEnhancementOutput,
        PlaybookExtractionOutput,
        PlayerReportCardOutput,
        SegmentGradeOutput,
        TeamSummaryOutput,
        WatcherWindowOutput,
    )

    def _assert_no_empty_objects(node, path="root"):
        if isinstance(node, dict):
            if node.get("type") == "OBJECT" and not node.get("properties"):
                raise AssertionError(f"Empty OBJECT schema at {path}: {node}")
            for k, v in node.items():
                _assert_no_empty_objects(v, f"{path}.{k}")
        elif isinstance(node, list):
            for i, v in enumerate(node):
                _assert_no_empty_objects(v, f"{path}[{i}]")

    for cls in [
        WatcherWindowOutput,
        CoarseActivityScanOutput,
        SegmentGradeOutput,
        PlayerReportCardOutput,
        BatchPlayerReportOutput,
        TeamSummaryOutput,
        DrillEnhancementOutput,
        PlaybookExtractionOutput,
    ]:
        dumped = _transformers.t_schema(None, cls).model_dump(exclude_none=True)
        _assert_no_empty_objects(dumped, cls.__name__)


@pytest.mark.asyncio
async def test_practice_swarm_with_drill_and_scrimmage(tmp_path: Path):
    roster = [
        RosterEntry(player_id="p1", full_name="Chase Miller", jersey="45", position="F"),
        RosterEntry(player_id="p2", full_name="Jordan Ellis", jersey="2", position="G"),
    ]
    segments = [
        {
            "id": "seg-shell",
            "start_ts": "01:30",
            "end_ts": "15:30",
            "segment_type": "drill",
            "drill_name": "4-on-4 Shell Drill",
            "court_zone": "left_half",
            "prompt": "Grade help-side positioning, loud communication, and high-hand closeouts.",
        },
        {
            "id": "seg-scrim",
            "start_ts": "16:00",
            "end_ts": "28:00",
            "segment_type": "scrimmage",
            "drill_name": "Scrimmage (Game Simulation)",
            "court_zone": "full",
            "prompt": "Simulate game evaluation: transition sprint back and half-court spacing.",
        },
    ]

    swarm = BasketballFilmSwarm()
    result = await swarm.run(
        session_type="practice",
        title="Tuesday Varsity Practice",
        roster=roster,
        segments=segments,
        video_path=None,
        work_dir=tmp_path,
        drill_library_names=["4-on-4 Shell Drill", "Full-Court Press Break"],
    )

    assert result.execution_mode == "demo"
    assert len(result.segment_grades) == 2
    assert len(result.player_reports) == 2
    chase_card = next(r for r in result.player_reports if r.player_name == "Chase Miller")
    assert chase_card.jersey_number == "45"
    assert chase_card.overall_grade != "N/A"
    assert len(chase_card.strengths) > 0
    assert result.team_summary.overall_team_grade != "N/A"


@pytest.mark.asyncio
async def test_game_swarm_uses_official_gamestats_and_detects_dnp(tmp_path: Path):
    ledger = parse_gamestats_csv(SAMPLE_CSV_PATH.read_text(encoding="utf-8"))
    panthers_game = next(g for g in ledger.games if "Central Panthers" in g.opponent)
    roster = [
        RosterEntry(player_id=f"p-{r.player_num}", full_name=r.player_name, jersey=r.player_num)
        for r in panthers_game.players
    ]
    official_payload = {
        **panthers_game.model_dump(),
        "season_averages": [a.model_dump() for a in ledger.season_averages],
    }

    swarm = BasketballFilmSwarm()
    result = await swarm.run(
        session_type="game",
        title="Varsity vs Central Panthers",
        roster=roster,
        segments=[],
        video_path=None,
        work_dir=tmp_path,
        official_stats=official_payload,
    )

    dnp_card = next(r for r in result.player_reports if r.player_name == "Cole Morgan")
    assert dnp_card.overall_grade == "N/A"

    scorer_card = next(r for r in result.player_reports if r.player_name == "Jordan Ellis")
    stat_map = {m.label: m.value for m in scorer_card.stat_summary}
    assert stat_map["PTS"] == "16"
    assert "Season Avg" in stat_map


@pytest.mark.ffmpeg
def test_ffmpeg_half_court_slice(tmp_path: Path):
    sample_mp4 = tmp_path / "synthetic_hudl.mp4"
    cmd = [
        "ffmpeg", "-y",
        "-f", "lavfi", "-i", "testsrc=duration=4:size=1280x720:rate=15",
        "-f", "lavfi", "-i", "sine=frequency=440:duration=4",
        "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac",
        str(sample_mp4),
    ]
    res = subprocess.run(cmd, capture_output=True, text=True)
    assert res.returncode == 0

    win = VideoWindow(
        window_index=0,
        segment_id="seg-1",
        segment_name="Half-Court Shell",
        segment_type="drill",
        start_sec=0.5,
        end_sec=2.5,
        court_zone="left_half",
        prompt="Shell drill",
    )
    out = slice_window_with_ffmpeg(sample_mp4, win, tmp_path / "out")
    assert out.exists() and out.stat().st_size > 1000
    assert len(build_analysis_windows([], "practice", total_duration_sec=360.0)) >= 2


@pytest.mark.ffmpeg
def test_zero_cpu_offset_vs_half_court_ffmpeg_routing(tmp_path: Path):
    from app.services.gemini_client import build_video_part
    from app.services.perception import Tier1FFmpegVLMPipeline

    sample_mp4 = tmp_path / "small_practice.mp4"
    res = subprocess.run(
        [
            "ffmpeg", "-y",
            "-f", "lavfi", "-i", "testsrc=duration=4:size=640x360:rate=10",
            "-c:v", "libx264", "-pix_fmt", "yuv420p",
            str(sample_mp4),
        ],
        capture_output=True,
        text=True,
    )
    assert res.returncode == 0

    pipe = Tier1FFmpegVLMPipeline()
    windows = pipe.prepare_windows(
        source_video=sample_mp4,
        segments=[
            {"id": "s-full", "start_ts": "00:00", "end_ts": "00:03", "segment_type": "scrimmage", "drill_name": "Scrimmage", "court_zone": "full", "prompt": ""},
            {"id": "s-half", "start_ts": "00:00", "end_ts": "00:03", "segment_type": "drill", "drill_name": "Shell", "court_zone": "left_half", "prompt": ""},
        ],
        session_type="practice",
        work_dir=tmp_path / "work",
    )
    assert len(windows) == 2
    assert windows[0].use_remote_offset is True
    assert windows[0].clip_path == sample_mp4
    assert windows[1].use_remote_offset is False
    assert windows[1].clip_path != sample_mp4 and windows[1].clip_path.exists()

    part = build_video_part("https://generativelanguage.googleapis.com/v1beta/files/xyz", fps=2.0, start_sec=90, end_sec=240)
    dumped = part.model_dump(exclude_none=True)
    assert dumped["video_metadata"] == {"fps": 2.0, "start_offset": "90s", "end_offset": "240s"}


@pytest.mark.asyncio
async def test_priority1_dnp_fast_path_batched_scouting_and_clipboard_style(tmp_path: Path):
    """Verify P1: DNP players skip Gemini ($0/0ms), active players batch at MEDIUM thinking, Stage 4 uses HIGH, and Clipboard rules apply."""
    from fastapi.testclient import TestClient
    from app.main import app
    from app.schemas import (
        BatchPlayerReportOutput,
        PlayerReportCardOutput,
        SegmentGradeOutput,
        TeamSummaryOutput,
        WatcherWindowOutput,
    )

    dummy_mp4 = tmp_path / "clip.mp4"
    dummy_mp4.write_bytes(b"fake-mp4-bytes")

    roster = [
        RosterEntry(player_id=f"p{i}", full_name=f"Player {i}", jersey=str(10 + i))
        for i in range(1, 7)  # p1..p5 active, p6 DNP
    ]

    recorded_calls: list[dict] = []

    class FakeGemini:
        is_live = True

        async def upload_video_file(self, video_path: Path):
            return ("files/fake123", "https://generativelanguage.googleapis.com/v1beta/files/fake123")

        async def delete_remote_file(self, remote_name: str):
            return None

        async def analyze_remote_video(self, **kwargs):
            # Emit 2 well-spaced events (>10s apart) for p1..p5, 0 events for p6 (DNP)
            from app.services.media_prep import format_seconds_to_ts

            events = []
            sec_cursor = 5
            for idx in range(1, 6):
                for rep in range(2):
                    events.append(
                        ObservedEventSchema(
                            start_ts=format_seconds_to_ts(sec_cursor),
                            end_ts=format_seconds_to_ts(sec_cursor + 4),
                            outcome="success",
                            category="Defense",
                            observation=f"Active closeout rep {rep} by #{10 + idx}",
                            players_involved=[PlayerSighting(jersey_seen=str(10 + idx), confidence="high")],
                        )
                    )
                    sec_cursor += 10
            return WatcherWindowOutput(events=events)

        async def generate_structured(self, prompt: str, response_schema, model: str | None = None, thinking_level: str | None = None):
            recorded_calls.append(
                {
                    "schema": response_schema.__name__,
                    "thinking_level": thinking_level,
                    "prompt": prompt,
                }
            )
            if response_schema is SegmentGradeOutput:
                return SegmentGradeOutput(
                    segment_id="seg-1",
                    drill_name="Shell Drill",
                    segment_type="drill",
                    time_range="00:00–02:00",
                    team_grade="B+",
                    summary="Active help rotations with minor weak-side delays.",
                )
            if response_schema is BatchPlayerReportOutput:
                # Return cards for every player_id found in the batch prompt
                cards = []
                for p in roster:
                    if f'"player_id":"{p.player_id}"' in prompt:
                        cards.append(
                            PlayerReportCardOutput(
                                player_id=p.player_id,
                                player_name=p.full_name,
                                jersey_number=p.jersey,
                                overall_grade="B+",
                                headline="Strong gap help and vocal closeouts.",
                                next_step_focus="Hold screens one beat longer.",
                            )
                        )
                return BatchPlayerReportOutput(reports=cards)
            if response_schema is PlayerReportCardOutput:
                # Single-player batch (remainder of 5 active players with batch_size=4 -> 4 + 1)
                for p in roster:
                    if f"player_id={p.player_id}" in prompt:
                        return PlayerReportCardOutput(
                            player_id=p.player_id,
                            player_name=p.full_name,
                            jersey_number=p.jersey,
                            overall_grade="B",
                            headline="Consistent effort across shell reps.",
                            next_step_focus="Sprint to midline on weak-side skips.",
                        )
            if response_schema is TeamSummaryOutput:
                return TeamSummaryOutput(
                    overall_team_grade="B+",
                    executive_summary="Sharp shell defense; clean up late weak-side closeouts.",
                )
            raise AssertionError(f"Unexpected schema {response_schema}")

    class FakePerception:
        def prepare_windows(self, source_video, segments, session_type, work_dir, on_window_progress=None):
            return [
                VideoWindow(
                    window_index=0,
                    segment_id="seg-1",
                    segment_name="Shell Drill",
                    segment_type="drill",
                    start_sec=0.0,
                    end_sec=120.0,
                    court_zone="full",
                    prompt="Grade closeouts.",
                    clip_path=source_video,
                    use_remote_offset=True,
                )
            ]

    swarm = BasketballFilmSwarm(gemini=FakeGemini(), perception=FakePerception())
    result = await swarm.run(
        session_type="practice",
        title="Concise P1 Practice",
        roster=roster,
        segments=[
            {
                "id": "seg-1",
                "start_ts": "00:00",
                "end_ts": "02:00",
                "segment_type": "drill",
                "drill_name": "Shell Drill",
                "court_zone": "full",
                "prompt": "Grade closeouts.",
            }
        ],
        video_path=dummy_mp4,
        work_dir=tmp_path / "work",
        report_style="clipboard",
    )

    assert len(result.player_reports) == 6
    # Preserves original roster order
    assert [r.player_id for r in result.player_reports] == [p.player_id for p in roster]
    # p6 got deterministic DNP N/A without any Gemini call
    p6_card = result.player_reports[-1]
    assert p6_card.overall_grade == "N/A"
    assert p6_card.visibility_confidence == "insufficient"

    # 5 active players with batch_size=4 -> 1 BatchPlayerReportOutput (4 players) + 1 single PlayerReportCardOutput (1 player)
    batch_calls = [c for c in recorded_calls if c["schema"] == "BatchPlayerReportOutput"]
    single_calls = [c for c in recorded_calls if c["schema"] == "PlayerReportCardOutput"]
    seg_calls = [c for c in recorded_calls if c["schema"] == "SegmentGradeOutput"]
    hc_calls = [c for c in recorded_calls if c["schema"] == "TeamSummaryOutput"]

    assert len(batch_calls) == 1
    assert len(single_calls) == 1
    assert len(seg_calls) == 1
    assert len(hc_calls) == 1

    # Stage 3 uses MEDIUM thinking; Stage 4 uses HIGH thinking
    assert batch_calls[0]["thinking_level"] == "MEDIUM"
    assert single_calls[0]["thinking_level"] == "MEDIUM"
    assert seg_calls[0]["thinking_level"] == "MEDIUM"
    assert hc_calls[0]["thinking_level"] == "HIGH"

    # Clipboard brevity prompt is injected into Stage 3 and Stage 4
    assert "COACH'S CLIPBOARD" in batch_calls[0]["prompt"]
    assert "COACH'S CLIPBOARD" in hc_calls[0]["prompt"]

    # Settings API persists report_style cleanly
    with TestClient(app) as client:
        orig = client.get("/api/settings").json()["report_style"]
        try:
            res = client.patch("/api/settings", json={"report_style": "detailed"})
            assert res.status_code == 200
            assert res.json()["report_style"] == "detailed"
            res2 = client.patch("/api/settings", json={"report_style": "clipboard"})
            assert res2.status_code == 200
            assert res2.json()["report_style"] == "clipboard"
        finally:
            client.patch("/api/settings", json={"report_style": orig})
