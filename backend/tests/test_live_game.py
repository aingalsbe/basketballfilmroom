"""Tests for Live Game Watcher: Vertex AI schemas, XLSX exact format, state machine, Hudl schedule parsing, and API E2E."""

from __future__ import annotations

import datetime as dt
from pathlib import Path
from unittest.mock import MagicMock

import openpyxl
import pytest
from fastapi.testclient import TestClient

from app.main import app
from app.schemas import LiveChunkStatOutput, LivePbPEvent, LiveStateCheckOutput
from app.services.live_game_watcher import LiveGameStateMachine, deduplicate_live_events
from app.services.live_game_xlsx import (
    BOX_SCORE_HEADERS,
    PBP_HEADERS,
    build_live_game_box_score,
    build_live_game_xlsx_filenames,
    generate_live_game_xlsx_files,
    sanitize_stream_title_prefix,
)
from app.services.live_stream_capture import is_youtube_url, parse_hudl_schedule_entry_id


def test_live_game_gemini_schemas_are_vertex_ai_safe():
    """Verify LiveStateCheckOutput and LiveChunkStatOutput emit zero empty OBJECTs and zero empty/null enum values."""
    from google.genai import _transformers as genai_transformers

    def _assert_safe(node, path="root"):
        if isinstance(node, dict):
            if str(node.get("type") or "").lower() == "object" and not node.get("properties"):
                raise AssertionError(f"Empty OBJECT at {path}: {node}")
            if "enum" in node:
                for idx, val in enumerate(node["enum"]):
                    if val == "" or val is None:
                        raise AssertionError(f"Empty/null enum at {path}.enum[{idx}]: {node['enum']}")
            for k, v in node.items():
                _assert_safe(v, f"{path}.{k}")
        elif isinstance(node, list):
            for idx, item in enumerate(node):
                _assert_safe(item, f"{path}[{idx}]")

    for cls in (LiveStateCheckOutput, LiveChunkStatOutput):
        _assert_safe(cls.model_json_schema(), cls.__name__)
        genai_schema = genai_transformers.t_schema(None, cls).model_dump(exclude_none=True)
        _assert_safe(genai_schema, f"genai:{cls.__name__}")

    # Verify optional normalizers accept aliases/unknown cleanly
    st = LiveStateCheckOutput(game_state="halftime_break", scoreboard_left_team="unknown")
    assert st.scoreboard_left_team == ""
    ev = LivePbPEvent(event="Score 2", team_side="our_team", period="OT")
    assert ev.period == 5


def test_hudl_schedule_url_youtube_url_and_filename_prefix():
    sched_url = (
        "https://fan.hudl.com/usa/ks/shawnee/organization/31228/maranatha-christian-high-school/"
        "team/146040/boys-varsity-basketball/schedule?date=2027-01-01&range=Month"
        "&s=U2NoZWR1bGVFbnRyeTM1ODU3MTUw&ss=2026&shared=true"
    )
    enc, num = parse_hudl_schedule_entry_id(sched_url)
    assert enc == "U2NoZWR1bGVFbnRyeTM1ODU3MTUw"
    assert num == "35857150"

    assert is_youtube_url("https://www.youtube.com/watch?v=dQw4w9WgXcQ")
    assert is_youtube_url("https://www.youtube.com/live/abc123XYZ")
    assert is_youtube_url("https://youtu.be/abc123XYZ")
    assert not is_youtube_url(sched_url)

    assert sanitize_stream_title_prefix("Bishop Ward vs Heritage") == "BishopWardvsHeritage"
    assert sanitize_stream_title_prefix("Bishop Ward vs. Heritage 2026-12-17") == "BishopWardvsHeritage"

    box_name, pbp_name = build_live_game_xlsx_filenames("Bishop Ward vs Heritage", "2026-12-17")
    assert box_name == "BishopWardvsHeritage-Box-2026-12-17.xlsx"
    assert pbp_name == "BishopWardvsHeritage-PbP-2026-12-17.xlsx"


def test_xlsx_box_score_and_pbp_exact_schema_and_formulas(tmp_path: Path):
    roster = [
        {"game_jersey": "24", "full_name": "Chase Ingalsbe"},
        {"game_jersey": "2", "full_name": "Pennbrook Shaver"},
        {"game_jersey": "14", "full_name": "Auden Smail"},
        {"game_jersey": "22", "full_name": "Ryder Robinette"},
        {"game_jersey": "11", "full_name": "Hank Warren"},
    ]
    events = [
        {"event": "Score 2", "player": "#24 Chase Ingalsbe", "team": "Maranatha Christian Academy", "team_side": "our_team", "player_jersey": "24", "period": 1, "game_time": "0:18", "date_time": "2026-12-17 19:10:55"},
        {"event": "Assist", "player": "#2 Pennbrook Shaver", "team": "Maranatha Christian Academy", "team_side": "our_team", "player_jersey": "2", "period": 1, "game_time": "0:20", "date_time": "2026-12-17 19:10:57"},
        {"event": "Score 3", "player": "[Team Doniphan West Varsity]", "team": "Doniphan West Varsity", "team_side": "opponent", "player_jersey": "", "period": 1, "game_time": "0:40", "date_time": "2026-12-17 19:11:17"},
        {"event": "Attempt 3", "player": "#14 Auden Smail", "team": "Maranatha Christian Academy", "team_side": "our_team", "player_jersey": "14", "period": 1, "game_time": "1:00", "date_time": "2026-12-17 19:11:37"},
        {"event": "Offensive Rebound", "player": "#22 Ryder Robinette", "team": "Maranatha Christian Academy", "team_side": "our_team", "player_jersey": "22", "period": 1, "game_time": "1:02", "date_time": "2026-12-17 19:11:39"},
        {"event": "Score 3", "player": "#14 Auden Smail", "team": "Maranatha Christian Academy", "team_side": "our_team", "player_jersey": "14", "period": 2, "game_time": "3:15", "date_time": "2026-12-17 19:25:10"},
        {"event": "Score FT", "player": "#24 Chase Ingalsbe", "team": "Maranatha Christian Academy", "team_side": "our_team", "player_jersey": "24", "period": 3, "game_time": "4:00", "date_time": "2026-12-17 19:50:00"},
        {"event": "Free throw", "player": "#24 Chase Ingalsbe", "team": "Maranatha Christian Academy", "team_side": "our_team", "player_jersey": "24", "period": 3, "game_time": "4:00", "date_time": "2026-12-17 19:50:12"},
        {"event": "Foul", "player": "#11 Hank Warren", "team": "Maranatha Christian Academy", "team_side": "our_team", "player_jersey": "11", "period": 4, "game_time": "6:30", "date_time": "2026-12-17 20:18:00"},
        {"event": "Timeout", "player": "[Team Doniphan West Varsity]", "team": "Doniphan West Varsity", "team_side": "opponent", "player_jersey": "", "period": 4, "game_time": "7:45", "date_time": "2026-12-17 20:22:00"},
    ]

    box = build_live_game_box_score(
        our_team_name="Maranatha Christian Academy",
        opponent_name="Doniphan West Varsity",
        game_date="2026-12-17",
        start_time_hm="19:10",
        end_time_hm="20:24",
        events=events,
        roster_players=roster,
        starting_five=["24", "2", "14", "22", "11"],
    )
    assert box["our_score"] == 6
    assert box["opponent_score"] == 3

    box_path, pbp_path, box_name, pbp_name = generate_live_game_xlsx_files(
        output_dir=tmp_path,
        file_prefix="Bishop Ward vs Heritage",
        game_date="2026-12-17",
        our_team_name="Maranatha Christian Academy",
        opponent_name="Doniphan West Varsity",
        events=events,
        box_score=box,
    )
    assert box_name == "BishopWardvsHeritage-Box-2026-12-17.xlsx"
    assert pbp_name == "BishopWardvsHeritage-PbP-2026-12-17.xlsx"

    wb_box = openpyxl.load_workbook(box_path)
    ws_box = wb_box["Sheet1"]
    assert ws_box["A1"].value == "Game date: 2026-12-17"
    assert ws_box["A2"].value == "Start time: 19:10"
    assert ws_box["A3"].value == "End time: 20:24"
    assert [ws_box.cell(4, c).value for c in range(1, 43)] == BOX_SCORE_HEADERS
    assert ws_box.cell(5, 1).value == "[Team Doniphan West Varsity]"
    assert ws_box.cell(6, 1).value == "Doniphan West Varsity"
    assert ws_box.cell(6, 4).value == "3"  # PTS
    assert ws_box.cell(6, 38).value == "1"  # T/O (timeout)
    assert ws_box.cell(7, 1).value == "#24 Chase Ingalsbe"
    assert ws_box.cell(7, 4).value == "3"  # 2PT + 1 FT
    assert ws_box.cell(7, 22).value == "1"  # FTM
    assert ws_box.cell(7, 23).value == "2"  # FTA

    wb_pbp = openpyxl.load_workbook(pbp_path)
    ws_pbp = wb_pbp["Sheet1"]
    assert [ws_pbp.cell(1, c).value for c in range(1, 7)] == PBP_HEADERS
    assert ws_pbp.max_row == 1 + len(events)
    assert ws_pbp.cell(2, 1).value == "Score 2"
    assert ws_pbp.cell(2, 2).value == "#24 Chase Ingalsbe"
    assert ws_pbp.cell(2, 5).value == "0:18"


def test_state_machine_tipoff_halftime_warmup_suppression_ot_and_final():
    """Verify warmups and halftime shooting are strictly ignored, OT continues on tie, and final uses hysteresis."""
    sm = LiveGameStateMachine(our_team_name="MCA", opponent_name="Bishop Ward", quarter_length_min=8, min_halftime_chunks=3)
    t0 = dt.datetime(2026, 12, 17, 19, 0, 0, tzinfo=dt.timezone.utc)

    # 1. Pre-game warmups (multiple balls & boys shooting) -> MUST stay PRE_GAME_WARMUP
    for i in range(3):
        went_live = sm.process_state_check(
            LiveStateCheckOutput(
                game_state="pre_game_warmup",
                multiple_balls_or_shootaround=True,
                referees_officiating_5v5=False,
                reason="Boys shooting layups in warmups",
            ),
            t0 + dt.timedelta(seconds=30 * i),
            30.0,
        )
        assert not went_live
        assert sm.phase == "PRE_GAME_WARMUP"
    assert sm.ignored_warmup_chunks == 3

    # 2. Tip-Off detected -> transitions to LIVE_Q1 and records tip_off_at
    went_live = sm.process_state_check(
        LiveStateCheckOutput(
            game_state="tip_off_started",
            transition_offset_sec=12.0,
            multiple_balls_or_shootaround=False,
            referees_officiating_5v5=True,
            scoreboard_period="Q1",
            scoreboard_left_team="our_team",
        ),
        t0 + dt.timedelta(seconds=90),
        30.0,
    )
    assert went_live
    assert sm.phase == "LIVE_Q1"
    assert sm.tip_off_at == t0 + dt.timedelta(seconds=102)

    # 3. Q1 ends -> BREAK_Q1_Q2 -> Q2 -> Halftime
    sm.process_live_chunk_signals(
        LiveChunkStatOutput(phase_signal="quarter_end", current_period=1, scoreboard_visible=True, scoreboard_end_our=14, scoreboard_end_opp=12),
        t0 + dt.timedelta(minutes=12),
        30.0,
        14,
        12,
    )
    assert sm.phase == "BREAK_Q1_Q2"
    assert sm.current_period == 2

    assert sm.process_state_check(
        LiveStateCheckOutput(game_state="live_play", referees_officiating_5v5=True, multiple_balls_or_shootaround=False, scoreboard_period="Q2"),
        t0 + dt.timedelta(minutes=14),
        30.0,
    )
    assert sm.phase == "LIVE_Q2"

    sm.process_live_chunk_signals(
        LiveChunkStatOutput(phase_signal="halftime_start", current_period=2, scoreboard_visible=True, scoreboard_end_our=28, scoreboard_end_opp=26),
        t0 + dt.timedelta(minutes=26),
        30.0,
        28,
        26,
    )
    assert sm.phase == "HALFTIME"

    # 4. Halftime warmups: boys shooting layups & 3s -> MUST be strictly ignored!
    for i in range(4):
        # Even if model mistakenly says live_play, multiple_balls_or_shootaround=True HARD BLOCKS transition!
        went_live = sm.process_state_check(
            LiveStateCheckOutput(
                game_state="live_play" if i == 3 else "halftime_break",
                multiple_balls_or_shootaround=True,
                referees_officiating_5v5=False,
                scoreboard_period="HALF",
            ),
            t0 + dt.timedelta(minutes=27 + i),
            30.0,
        )
        assert not went_live
        assert sm.phase == "HALFTIME"

    # 5. Second half confirmed -> LIVE_Q3
    assert sm.process_state_check(
        LiveStateCheckOutput(
            game_state="second_half_started",
            multiple_balls_or_shootaround=False,
            referees_officiating_5v5=True,
            scoreboard_period="Q3",
        ),
        t0 + dt.timedelta(minutes=38),
        30.0,
    )
    assert sm.phase == "LIVE_Q3"

    # 6. Fast-forward to Q4 tied -> MUST enter BREAK_OT, NOT FINALIZING
    sm.phase = "LIVE_Q4"
    sm.current_period = 4
    sm.process_live_chunk_signals(
        LiveChunkStatOutput(phase_signal="game_end_tied", current_period=4, scoreboard_visible=True, scoreboard_end_our=52, scoreboard_end_opp=52),
        t0 + dt.timedelta(minutes=65),
        30.0,
        52,
        52,
    )
    assert sm.phase == "BREAK_OT"
    assert sm.current_period == 5

    # 7. OT live -> first game_end_final without handshake waits (hysteresis); second chunk with handshake finalizes!
    sm.phase = "LIVE_OT"
    sm.process_live_chunk_signals(
        LiveChunkStatOutput(phase_signal="game_end_final", current_period=5, scoreboard_visible=True, scoreboard_end_our=60, scoreboard_end_opp=56, handshake_or_exit_visible=False),
        t0 + dt.timedelta(minutes=72),
        30.0,
        60,
        56,
    )
    assert sm.phase == "LIVE_OT"
    assert sm.final_confirm_chunks == 1

    sm.process_live_chunk_signals(
        LiveChunkStatOutput(phase_signal="game_end_final", current_period=5, scoreboard_visible=True, scoreboard_end_our=60, scoreboard_end_opp=56, handshake_or_exit_visible=True),
        t0 + dt.timedelta(minutes=72, seconds=30),
        30.0,
        60,
        56,
    )
    assert sm.phase == "FINALIZING"
    assert sm.ended_at is not None


def test_live_event_boundary_dedupe_collapses_same_and_cross_type_shots():
    existing = [
        {"event": "Score 2", "team_side": "our_team", "player_jersey": "24", "stream_sec": 30.0},
    ]
    incoming = [
        {"event": "Score 3", "team_side": "our_team", "player_jersey": "24", "stream_sec": 31.5},  # dup cross-type within 3s
        {"event": "Defensive Rebound", "team_side": "opponent", "player_jersey": "", "stream_sec": 45.0},
    ]
    merged = deduplicate_live_events(existing, incoming)
    assert len(merged) == 2
    assert merged[0]["event"] == "Score 2"
    assert merged[1]["event"] == "Defensive Rebound"


def test_live_game_api_e2e_demo_edit_download_and_drive_upload(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    from app.config import settings
    from app.routers import live_games as live_router

    monkeypatch.setattr(settings, "gemini_api_key", "")
    monkeypatch.setattr(settings, "use_vertex_ai", False)
    monkeypatch.setattr(settings, "storage_dir", str(tmp_path))

    # Avoid outbound network in pre-inspect
    monkeypatch.setattr(
        live_router,
        "inspect_live_stream_url",
        lambda url: live_router.LiveStreamInspectResponse(
            stream_url=url,
            source_kind="hudl_schedule",
            title="Bishop Ward vs Heritage",
            suggested_file_prefix="BishopWardvsHeritage",
            game_date="2026-12-17",
            status="Live",
            is_live=True,
            resolved_stream_url="https://example.com/live.m3u8",
            suggested_our_team="Maranatha Christian Academy",
            suggested_opponent="Bishop Ward",
        ),
    )

    uploaded_calls: list[dict] = []

    def _fake_publish(self, box_path, pbp_path, box_name, pbp_name, root_folder=None, stats_folder=None):
        uploaded_calls.append(
            {
                "box_name": box_name,
                "pbp_name": pbp_name,
                "root": root_folder,
                "stats": stats_folder,
                "box_exists": Path(box_path).exists(),
                "pbp_exists": Path(pbp_path).exists(),
            }
        )
        return {
            "published_to_drive": True,
            "target_path": f"{root_folder or 'Basketball'}/{stats_folder or 'Game Statistics'}",
            "folder_url": "https://drive.google.com/drive/folders/game-stats-id",
            "box_file_url": "https://drive.google.com/file/d/box-id/view",
            "pbp_file_url": "https://drive.google.com/file/d/pbp-id/view",
            "message": f"Uploaded {box_name} and {pbp_name}",
        }

    monkeypatch.setattr(live_router.GoogleWorkspacePublisher, "publish_live_game_xlsx_files", _fake_publish)

    with TestClient(app) as client:
        resp = client.post(
            "/api/live-games",
            json={
                "stream_url": "https://fan.hudl.com/usa/ks/shawnee/organization/31228/maranatha-christian-high-school/schedule?s=U2NoZWR1bGVFbnRyeTM1ODU3MTUw",
                "file_prefix": "BishopWardvsHeritage",
                "game_date": "2026-12-17",
                "our_team_name": "Maranatha Christian Academy",
                "our_jersey_color": "White",
                "opponent_name": "Bishop Ward",
                "opponent_jersey_color": "Navy",
                "quarter_length_min": 8,
                "timezone_name": "America/Chicago",
                "auto_upload_drive": True,
            },
        )
        assert resp.status_code == 201, resp.text
        game_id = resp.json()["id"]

        # Background task runs synchronously in Starlette TestClient
        detail = client.get(f"/api/live-games/{game_id}").json()
        assert detail["status"] == "completed"
        assert detail["phase"] == "COMPLETED"
        assert detail["box_xlsx_filename"] == "BishopWardvsHeritage-Box-2026-12-17.xlsx"
        assert detail["pbp_xlsx_filename"] == "BishopWardvsHeritage-PbP-2026-12-17.xlsx"
        assert detail["drive_box_file_url"] == "https://drive.google.com/file/d/box-id/view"
        assert detail["drive_pbp_file_url"] == "https://drive.google.com/file/d/pbp-id/view"
        assert len(uploaded_calls) == 1
        assert uploaded_calls[0]["box_exists"] and uploaded_calls[0]["pbp_exists"]

        # Add a manual 3PT make and verify score recalculates + XLSX downloads cleanly
        orig_score = detail["our_score"]
        add_resp = client.post(
            f"/api/live-games/{game_id}/events",
            json={
                "event": "Score 3",
                "team_side": "our_team",
                "player_jersey": "24",
                "period": 4,
                "game_time": "7:55",
            },
        )
        assert add_resp.status_code == 200
        assert add_resp.json()["our_score"] == orig_score + 3

        box_dl = client.get(f"/api/live-games/{game_id}/download/box")
        assert box_dl.status_code == 200
        assert "spreadsheetml" in box_dl.headers["content-type"]

        pbp_dl = client.get(f"/api/live-games/{game_id}/download/pbp")
        assert pbp_dl.status_code == 200
        assert "spreadsheetml" in pbp_dl.headers["content-type"]

        # Manual re-upload to Drive
        pub_resp = client.post(f"/api/live-games/{game_id}/publish-drive")
        assert pub_resp.status_code == 200
        assert pub_resp.json()["published_to_drive"] is True
        assert uploaded_calls[-1]["stats"] == "Game Statistics"

        # Clean up
        del_resp = client.delete(f"/api/live-games/{game_id}")
        assert del_resp.status_code == 200


def test_scheduled_live_game_sleeps_until_wake_window_and_supports_start_now(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    from app.config import settings
    from app.routers import live_games as live_router

    monkeypatch.setattr(settings, "gemini_api_key", "")
    monkeypatch.setattr(settings, "use_vertex_ai", False)
    monkeypatch.setattr(settings, "storage_dir", str(tmp_path))
    monkeypatch.setattr(settings, "live_wake_lead_minutes", 10)
    monkeypatch.setattr(
        live_router,
        "inspect_live_stream_url",
        lambda url: live_router.LiveStreamInspectResponse(
            stream_url=url,
            source_kind="hudl_schedule",
            title="Bishop Ward vs Heritage",
            suggested_file_prefix="BishopWardvsHeritage",
            game_date="2027-01-01",
            status="Scheduled (Waiting for Broadcast)",
            is_live=True,
            is_upcoming=True,
            resolved_stream_url="",
            suggested_our_team="Maranatha Christian Academy",
            suggested_opponent="Bishop Ward",
        ),
    )

    future_tip = (dt.datetime.now(dt.timezone.utc) + dt.timedelta(days=2)).replace(microsecond=0)

    with TestClient(app) as client:
        # 1. Schedule a game 2 days from now -> MUST stay sleeping (status='scheduled', phase='SCHEDULED')
        resp = client.post(
            "/api/live-games",
            json={
                "stream_url": "https://fan.hudl.com/usa/ks/shawnee/organization/31228/maranatha-christian-high-school/schedule?s=U2NoZWR1bGVFbnRyeTM1ODU3MTUw",
                "file_prefix": "BishopWardvsHeritage",
                "game_date": "2027-01-01",
                "scheduled_start_at": future_tip.isoformat(),
                "our_team_name": "Maranatha Christian Academy",
                "our_jersey_color": "White",
                "opponent_name": "Bishop Ward",
                "opponent_jersey_color": "Navy",
                "auto_upload_drive": False,
            },
        )
        assert resp.status_code == 201, resp.text
        created = resp.json()
        gid = created["id"]
        assert created["status"] == "scheduled"
        assert created["phase"] == "SCHEDULED"
        assert created["scheduled_start_at"] is not None
        assert created["chunks_processed"] == 0

        # 2. Scheduler tick 1 hour before tip -> MUST NOT wake yet
        woken_early = live_router.check_and_wake_scheduled_live_games(
            now_utc=future_tip - dt.timedelta(minutes=60),
            spawn_task=False,
        )
        assert gid not in woken_early

        # 3. Scheduler tick 8 minutes before tip (within 10-min wake lead!) -> WAKES cleanly!
        woken_on_time = live_router.check_and_wake_scheduled_live_games(
            now_utc=future_tip - dt.timedelta(minutes=8),
            spawn_task=False,
        )
        assert gid in woken_on_time
        after_wake = client.get(f"/api/live-games/{gid}").json()
        assert after_wake["status"] == "queued"
        assert after_wake["phase"] == "WAITING_FOR_STREAM"

        # 4. Schedule a second game and verify manual POST /start-now wakes & runs immediately
        resp2 = client.post(
            "/api/live-games",
            json={
                "stream_url": "https://fan.hudl.com/usa/ks/shawnee/organization/31228/maranatha-christian-high-school/schedule?s=U2NoZWR1bGVFbnRyeTM1ODU3MTUw",
                "file_prefix": "EarlyTipGame",
                "game_date": "2027-01-01",
                "scheduled_start_at": future_tip.isoformat(),
                "our_team_name": "Maranatha Christian Academy",
                "our_jersey_color": "White",
                "opponent_name": "Bishop Ward",
                "opponent_jersey_color": "Navy",
                "auto_upload_drive": False,
            },
        )
        gid2 = resp2.json()["id"]
        assert resp2.json()["status"] == "scheduled"

        start_resp = client.post(f"/api/live-games/{gid2}/start-now")
        assert start_resp.status_code == 200
        # Demo background task ran synchronously in TestClient
        after_start = client.get(f"/api/live-games/{gid2}").json()
        assert after_start["status"] == "completed"

        # Clean up both games
        assert client.delete(f"/api/live-games/{gid}").status_code == 200
        assert client.delete(f"/api/live-games/{gid2}").status_code == 200


def test_youtube_inspect_falls_back_on_bot_check(monkeypatch, tmp_path):
    """When default YouTube client hits bot-check, _inspect_youtube_url retries with fallback player_client."""
    import yt_dlp
    from app.config import settings
    from app.services.live_stream_capture import inspect_live_stream_url

    monkeypatch.setattr(settings, "youtube_cookies_file", str(tmp_path / "missing_cookies.txt"))
    seen_opts = []

    class FakeYDL:
        def __init__(self, opts):
            self.opts = opts
            seen_opts.append(opts)

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def extract_info(self, url, download=False):
            if "extractor_args" not in self.opts:
                raise Exception("ERROR: [youtube] FZ8dYp9Tqtk: Sign in to confirm you’re not a bot.")
            return {
                "title": "Maranatha vs Heritage Christian Basketball",
                "is_live": False,
                "live_status": "was_live",
                "duration": 5400,
                "upload_date": "20261229",
                "url": "https://cdn.example.com/stream.mp4",
            }

    monkeypatch.setattr(yt_dlp, "YoutubeDL", FakeYDL)
    res = inspect_live_stream_url("https://www.youtube.com/watch?v=FZ8dYp9Tqtk")
    assert res.source_kind == "youtube_vod"
    assert res.title == "Maranatha vs Heritage Christian Basketball"
    assert len(seen_opts) == 2
    assert seen_opts[1]["extractor_args"]["youtube"]["player_client"] == ["tv"]


def test_youtube_inspect_uses_cookiefile_and_reports_actionable_error(monkeypatch, tmp_path):
    """Configured youtube_cookies.txt is passed to yt-dlp, and total bot-check failure gives actionable guidance."""
    import yt_dlp
    from app.config import settings
    from app.services.live_stream_capture import _inspect_youtube_url

    cookies_file = tmp_path / "youtube_cookies.txt"
    cookies_file.write_text("# Netscape HTTP Cookie File\n.youtube.com\tTRUE\t/\tTRUE\t0\tPREF\t123\n", encoding="utf-8")
    monkeypatch.setattr(settings, "youtube_cookies_file", str(cookies_file))

    seen_cookiefiles = []

    class AlwaysBotFailYDL:
        def __init__(self, opts):
            seen_cookiefiles.append(opts.get("cookiefile"))

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def extract_info(self, url, download=False):
            raise Exception("Sign in to confirm you're not a bot")

    monkeypatch.setattr(yt_dlp, "YoutubeDL", AlwaysBotFailYDL)
    try:
        _inspect_youtube_url("https://www.youtube.com/watch?v=FZ8dYp9Tqtk")
        assert False, "Expected RuntimeError"
    except RuntimeError as exc:
        assert "Settings" in str(exc)
        assert "cookies" in str(exc).lower()
    assert str(cookies_file) in seen_cookiefiles


def test_settings_youtube_cookies_endpoints(monkeypatch, tmp_path):
    from fastapi.testclient import TestClient
    from app.config import settings
    from app.main import app

    cookies_file = tmp_path / "youtube_cookies.txt"
    monkeypatch.setattr(settings, "youtube_cookies_file", str(cookies_file))

    with TestClient(app) as client:
        # Invalid payload rejected
        bad = client.post("/api/settings/youtube-cookies", json={"cookies_txt": "not-a-cookie-file"})
        assert bad.status_code == 400

        # Valid Netscape cookies saved
        ok = client.post(
            "/api/settings/youtube-cookies",
            json={"cookies_txt": "# Netscape HTTP Cookie File\n.youtube.com\tTRUE\t/\tTRUE\t0\tSID\tabc123\n"},
        )
        assert ok.status_code == 200
        assert ok.json()["youtube_cookies_configured"] is True
        assert ok.json()["youtube_cookies_count"] == 1
        assert cookies_file.exists()

        # GET /api/settings reflects configured cookies
        st = client.get("/api/settings")
        assert st.status_code == 200
        assert st.json()["youtube_cookies_configured"] is True

        # DELETE clears cookies
        cleared = client.delete("/api/settings/youtube-cookies")
        assert cleared.status_code == 200
        assert cleared.json()["youtube_cookies_configured"] is False
        assert not cookies_file.exists()


def test_live_game_adjust_jerseys():
    from fastapi.testclient import TestClient
    from app.main import app

    with TestClient(app) as client:
        p = client.post(
            "/api/roster",
            json={"full_name": "Jordan Tester", "game_jersey": "12", "position": "G"},
        )
        assert p.status_code == 201
        player_id = p.json()["id"]

        try:
            g = client.post(
                "/api/live-games",
                json={
                    "stream_url": "https://example.com/live.m3u8",
                    "our_team_name": "Maranatha",
                    "our_jersey_color": "White",
                    "opponent_name": "Heritage",
                    "opponent_jersey_color": "Navy",
                    "scheduled_start_at": "2027-02-01T19:00",
                    "starting_five": ["12"],
                    "auto_upload_drive": False,
                },
            )
            assert g.status_code == 201
            gid = g.json()["id"]

            ev = client.post(
                f"/api/live-games/{gid}/events",
                json={
                    "event": "Score 3",
                    "team_side": "our_team",
                    "player_jersey": "12",
                    "period": 1,
                    "game_time": "6:30",
                },
            )
            assert ev.status_code == 200

            upd = client.patch(
                f"/api/live-games/{gid}/jerseys",
                json={"updates": [{"player_id": player_id, "game_jersey": "24"}]},
            )
            assert upd.status_code == 200
            data = upd.json()
            assert data["starting_five_json"] == ["24"]
            assert data["events_json"][0]["player_jersey"] == "24"
            assert "24" in data["events_json"][0]["player"]

            roster = client.get("/api/roster").json()
            matched = [r for r in roster if r["id"] == player_id]
            assert matched and matched[0]["game_jersey"] == "24"
            assert client.delete(f"/api/live-games/{gid}").status_code == 200
        finally:
            client.delete(f"/api/roster/{player_id}")


def test_youtube_inspect_falls_back_on_format_unavailable(monkeypatch, tmp_path):
    """When default YouTube client raises Requested format is not available, fallback retries and succeeds."""
    import yt_dlp
    from app.config import settings
    from app.services.live_stream_capture import inspect_live_stream_url

    monkeypatch.setattr(settings, "youtube_cookies_file", str(tmp_path / "missing_cookies.txt"))
    seen_opts = []

    class FakeFormatYDL:
        def __init__(self, opts):
            self.opts = opts
            seen_opts.append(opts)

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def extract_info(self, url, download=False):
            if "extractor_args" not in self.opts:
                raise Exception("ERROR: [youtube] FZ8dYp9Tqtk: Requested format is not available. Use --list-formats for a list of available formats")
            return {
                "title": "Maranatha Basketball Replay",
                "is_live": False,
                "live_status": "was_live",
                "duration": 3600,
                "upload_date": "20261229",
                "url": "https://cdn.example.com/replay.mp4",
            }

    monkeypatch.setattr(yt_dlp, "YoutubeDL", FakeFormatYDL)
    res = inspect_live_stream_url("https://www.youtube.com/watch?v=FZ8dYp9Tqtk")
    assert res.source_kind == "youtube_vod"
    assert res.title == "Maranatha Basketball Replay"
    assert seen_opts[0].get("js_runtimes") == {"deno": {}, "node": {}}
    assert len(seen_opts) == 2


async def test_process_single_chunk_calls_analyze_video_window(monkeypatch, tmp_path):
    """Verify LiveGameWatcherEngine.process_single_chunk calls GeminiClient.analyze_video_window without AttributeError."""
    import datetime as dt
    from app.schemas import LiveChunkStatOutput, LivePbPEvent, LiveStateCheckOutput
    from app.services.gemini_client import GeminiClient
    from app.services.live_game_watcher import LiveGameStateMachine, LiveGameWatcherEngine
    from app.services.live_stream_capture import CapturedChunk

    client = GeminiClient()
    calls = []

    def fake_sync(video_path, prompt, response_schema, model, fps, media_resolution, thinking_level, reference_image_bytes):
        calls.append(response_schema.__name__)
        if response_schema is LiveStateCheckOutput:
            return LiveStateCheckOutput(
                game_state="tip_off_started",
                referees_officiating_5v5=True,
                multiple_balls_or_shootaround=False,
                transition_offset_sec=2.0,
            )
        return LiveChunkStatOutput(
            current_period=1,
            events=[
                LivePbPEvent(
                    event="Score 2",
                    team_side="our_team",
                    player_jersey="12",
                    offset_sec=10.0,
                    game_clock_remaining="7:45",
                )
            ],
            active_lineup_jerseys=["12"],
        )

    monkeypatch.setattr(client, "_generate_with_video_sync", fake_sync)
    engine = LiveGameWatcherEngine(gemini=client)
    sm = LiveGameStateMachine(our_team_name="Maranatha", opponent_name="Heritage")
    chunk_file = tmp_path / "chunk_00000.mp4"
    chunk_file.write_bytes(b"fake")
    chunk = CapturedChunk(
        index=0,
        path=chunk_file,
        started_at_utc=dt.datetime.now(dt.timezone.utc),
        duration_sec=30.0,
        stream_offset_sec=0.0,
    )

    events, lineup, cost = await engine.process_single_chunk(
        chunk=chunk,
        sm=sm,
        our_team_name="Maranatha",
        our_color="White",
        opponent_name="Heritage",
        opp_color="Navy",
        roster_players=[{"game_jersey": "12", "full_name": "Jordan"}],
        roster_by_jersey={"12": "Jordan"},
        events=[],
        active_lineup=["12"],
        timezone_name="America/Chicago",
    )
    assert calls == ["LiveStateCheckOutput", "LiveChunkStatOutput"]
    assert len(events) == 1
    assert events[0]["player_jersey"] == "12"
    assert cost > 0





