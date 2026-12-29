"""Tests for Opponent Scout: Hudl Fan stream parsing, two-team stat calculation, 3PT shooter ID, live pipeline, and API E2E."""

from __future__ import annotations

import time
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
from fastapi.testclient import TestClient

from app.config import settings
from app.main import app
from app.schemas import (
    OpponentScoutEvent,
    OpponentScoutingBriefOutput,
    OpponentWatcherWindowOutput,
)
from app.services.hudl_stream import (
    _parse_vmap_xml,
    infer_teams_from_title,
    parse_hls_master_variants,
    parse_hudl_fan_broadcast_id,
    select_optimal_hls_variant,
)
from app.services.opponent_scout import (
    OpponentScoutPipeline,
    build_opponent_scout_csv,
    coordinate_and_calculate_opponent_stats,
    normalize_jersey_number,
)


def test_parse_hudl_fan_and_vcloud_broadcast_ids():
    example = (
        "https://fan.hudl.com/usa/ks/perry/organization/2545/perry-lecompton-high-school/"
        "watch?b=QnJvYWRjYXN0NDk3NTc3Mg%3D%3D&shared=true"
    )
    encoded, num_id = parse_hudl_fan_broadcast_id(example)
    assert encoded == "QnJvYWRjYXN0NDk3NTc3Mg=="
    assert num_id == "4975772"

    enc2, num2 = parse_hudl_fan_broadcast_id("https://vcloud.hudl.com/broadcast/embed/4975772?autoplay=0")
    assert num2 == "4975772"
    assert enc2 == "QnJvYWRjYXN0NDk3NTc3Mg=="

    assert parse_hudl_fan_broadcast_id("https://vtemp.hudl.com/123/456/game.mp4") == (None, None)


def test_infer_teams_from_hudl_title():
    ta, tb = infer_teams_from_title(
        "Perry Lecompton HS Basketball vs Doniphan West Main Gym 12/1/2026",
        site_name="Perry-Lecompton High School",
    )
    assert ta == "Perry Lecompton"
    assert tb == "Doniphan West"

    ta2, tb2 = infer_teams_from_title("Boys Varsity Basketball: Lincoln @ Oakridge", site_name="Oakridge")
    assert ta2 == "Lincoln"
    assert tb2 == "Oakridge"


def test_hls_variant_parsing_prefers_720p():
    master = """#EXTM3U
#EXT-X-VERSION:6
#EXT-X-STREAM-INF:BANDWIDTH=6042877,CODECS="avc1.4d0028,mp4a.40.2",RESOLUTION=1920x1080
4ea6_thd.live.m3u8?v=0
#EXT-X-STREAM-INF:BANDWIDTH=540000,CODECS="avc1.4d401f,mp4a.40.2",RESOLUTION=960x540
4ea6_115.ondemand.live.m3u8?v=0
#EXT-X-STREAM-INF:BANDWIDTH=1296000,CODECS="avc1.4d401f,mp4a.40.2",RESOLUTION=1280x720
4ea6_125.ondemand.live.m3u8?v=0
"""
    base = "https://vf.hudl.com/5452/11169/ea6/6b0f/video.live.m3u8"
    variants = parse_hls_master_variants(master, base)
    assert len(variants) == 3
    chosen_url, w, h = select_optimal_hls_variant(variants, base)
    assert (w, h) == (1280, 720)
    assert chosen_url == "https://vf.hudl.com/5452/11169/ea6/6b0f/4ea6_125.ondemand.live.m3u8?v=0"


def test_parse_vmap_xml_extracts_metadata_and_hls_url():
    sample_xml = """<?xml version="1.0"?>
<VMAP><Extensions><Extension type="VolarVMAPExtension">
  <Site id="10912" name="Perry-Lecompton High School" slug="perrylecomptonkaws"/>
  <Broadcast id="4975772" title="Perry Lecompton HS Basketball vs Doniphan West Main Gym 12/1/2026" date="2026-12-01T22:25:00+00:00" status="Archived"/>
  <Content geoblocked="false" type="archive" streaming="true"><![CDATA[https://vf.hudl.com/5452/video.live.m3u8?hfr=1]]></Content>
  <Poster><![CDATA[https://d3erbgikz6mtmj.cloudfront.net/image/poster.png]]></Poster>
</Extension></Extensions></VMAP>"""
    parsed = _parse_vmap_xml(sample_xml)
    assert parsed["site_name"] == "Perry-Lecompton High School"
    assert parsed["status"] == "Archived"
    assert parsed["stream_url"] == "https://vf.hudl.com/5452/video.live.m3u8?hfr=1"
    assert parsed["geoblocked"] is False


def test_normalize_jersey_preserves_zero_and_double_zero():
    assert normalize_jersey_number("#14") == "14"
    assert normalize_jersey_number("No. 04") == "4"
    assert normalize_jersey_number("#0") == "0"
    assert normalize_jersey_number("#00") == "00"
    assert normalize_jersey_number("Unknown") == ""


def test_deterministic_stat_calculation_dedupe_color_reconcile_and_3pt_shooters():
    raw_events = [
        # Team A: 2PT = 2/3 (66.7%), 3PT = 3/6 (50.0%)
        # Shooters on Team A:
        #   #14 -> 2/3 (66.7%) [qualifies]
        #   #00 -> 1/2 (50.0%) [qualifies]
        #   #11 -> 0/1 (0.0%)  [counted in team 3PT%, excluded from 1+ made shooters list]
        OpponentScoutEvent(timestamp="01:00", team="team_a", event_type="two_pt_make", player_jersey="22", jersey_color_seen="Blue"),
        OpponentScoutEvent(timestamp="01:03", team="team_a", event_type="two_pt_make", player_jersey="22", jersey_color_seen="Blue", confidence="high"),  # overlap dup!
        OpponentScoutEvent(timestamp="02:00", team="team_a", event_type="two_pt_make", player_jersey="34", jersey_color_seen="Blue"),
        OpponentScoutEvent(timestamp="03:00", team="team_a", event_type="two_pt_miss", player_jersey="22", jersey_color_seen="Blue"),
        OpponentScoutEvent(timestamp="03:02", team="team_a", event_type="offensive_rebound", player_jersey="34", jersey_color_seen="Blue"),
        OpponentScoutEvent(timestamp="04:00", team="team_a", event_type="three_pt_make", player_jersey="", jersey_color_seen="Blue", confidence="medium"),
        OpponentScoutEvent(timestamp="04:02", team="team_a", event_type="three_pt_make", player_jersey="#14", jersey_color_seen="Blue", confidence="high"),  # overlap dup enriches jersey #14!
        OpponentScoutEvent(timestamp="04:02", team="team_a", event_type="assist", player_jersey="3", jersey_color_seen="Blue"),
        OpponentScoutEvent(timestamp="05:10", team="team_a", event_type="three_pt_miss", player_jersey="14", jersey_color_seen="Blue"),
        OpponentScoutEvent(timestamp="06:20", team="team_a", event_type="three_pt_make", player_jersey="14", jersey_color_seen="Blue"),
        OpponentScoutEvent(timestamp="07:00", team="team_a", event_type="three_pt_make", player_jersey="00", jersey_color_seen="Blue"),
        OpponentScoutEvent(timestamp="08:00", team="team_a", event_type="three_pt_miss", player_jersey="00", jersey_color_seen="Blue"),
        OpponentScoutEvent(timestamp="09:00", team="team_a", event_type="three_pt_miss", player_jersey="11", jersey_color_seen="Blue"),
        OpponentScoutEvent(timestamp="10:00", team="team_a", event_type="defensive_rebound", player_jersey="22", jersey_color_seen="Blue"),
        OpponentScoutEvent(timestamp="10:30", team="team_a", event_type="turnover", player_jersey="3", jersey_color_seen="Blue"),
        OpponentScoutEvent(timestamp="11:00", team="team_a", event_type="steal", player_jersey="5", jersey_color_seen="Blue"),

        # Team B: include a mis-assigned event wearing White that gets auto-reconciled to team_b!
        OpponentScoutEvent(timestamp="01:30", team="team_a", event_type="three_pt_make", player_jersey="7", jersey_color_seen="White"),  # color fixes -> team_b!
        OpponentScoutEvent(timestamp="03:30", team="team_b", event_type="three_pt_miss", player_jersey="7", jersey_color_seen="White"),
        OpponentScoutEvent(timestamp="04:30", team="team_b", event_type="two_pt_make", player_jersey="21", jersey_color_seen="White"),
        OpponentScoutEvent(timestamp="04:30", team="team_b", event_type="assist", player_jersey="7", jersey_color_seen="White"),
        OpponentScoutEvent(timestamp="05:30", team="team_b", event_type="two_pt_miss", player_jersey="21", jersey_color_seen="White"),
        OpponentScoutEvent(timestamp="05:32", team="team_b", event_type="offensive_rebound", player_jersey="33", jersey_color_seen="White"),
        OpponentScoutEvent(timestamp="06:30", team="team_b", event_type="defensive_rebound", player_jersey="33", jersey_color_seen="White"),
        OpponentScoutEvent(timestamp="07:30", team="team_b", event_type="defensive_rebound", player_jersey="21", jersey_color_seen="White"),
        OpponentScoutEvent(timestamp="10:30", team="team_b", event_type="steal", player_jersey="7", jersey_color_seen="White"),
        OpponentScoutEvent(timestamp="11:00", team="team_b", event_type="turnover", player_jersey="21", jersey_color_seen="White"),
        OpponentScoutEvent(timestamp="12:00", team="team_b", event_type="turnover", player_jersey="33", jersey_color_seen="White"),
    ]

    verified, ta, tb = coordinate_and_calculate_opponent_stats(
        raw_events,
        team_a_name="Perry Lecompton",
        team_b_name="Doniphan West",
        team_a_color="Blue",
        team_b_color="White",
    )

    # Team A exact stats
    assert (ta.two_pt_made, ta.two_pt_attempted, ta.two_pt_pct) == (2, 3, 66.7)
    assert (ta.three_pt_made, ta.three_pt_attempted, ta.three_pt_pct) == (3, 6, 50.0)
    assert (ta.total_rebounds, ta.offensive_rebounds, ta.defensive_rebounds) == (2, 1, 1)
    assert (ta.turnovers, ta.steals, ta.assists) == (1, 1, 1)
    assert [(s.jersey_number, s.three_pt_made, s.three_pt_attempted, s.three_pt_pct) for s in ta.three_pt_shooters] == [
        ("14", 2, 3, 66.7),
        ("00", 1, 2, 50.0),
    ]

    # Team B exact stats (including color-reconciled #7 3PT make!)
    assert (tb.two_pt_made, tb.two_pt_attempted, tb.two_pt_pct) == (1, 2, 50.0)
    assert (tb.three_pt_made, tb.three_pt_attempted, tb.three_pt_pct) == (1, 2, 50.0)
    assert (tb.total_rebounds, tb.offensive_rebounds, tb.defensive_rebounds) == (3, 1, 2)
    assert (tb.turnovers, tb.steals, tb.assists) == (2, 1, 1)
    assert [(s.jersey_number, s.three_pt_made, s.three_pt_attempted, s.three_pt_pct) for s in tb.three_pt_shooters] == [
        ("7", 1, 2, 50.0),
    ]

    # Overlap duplicates were collapsed cleanly
    assert len(verified) == len(raw_events) - 2


def test_opponent_scout_gemini_schemas_have_zero_empty_objects():
    from google.genai import _transformers as genai_transformers
    from app.schemas import CoarseActivityScanOutput

    def _assert_vertex_safe(node, path="root"):
        if isinstance(node, dict):
            node_type = str(node.get("type") or "").lower()
            if node_type == "object" and not node.get("properties"):
                raise AssertionError(f"Empty object schema at {path}: {node}")
            if "enum" in node:
                for idx, val in enumerate(node["enum"]):
                    if val == "" or val is None:
                        raise AssertionError(
                            f"Vertex AI forbids empty/null enum value at {path}.enum[{idx}]: {node['enum']}"
                        )
            for k, v in node.items():
                _assert_vertex_safe(v, f"{path}.{k}")
        elif isinstance(node, list):
            for idx, item in enumerate(node):
                _assert_vertex_safe(item, f"{path}[{idx}]")

    for schema_cls in (
        OpponentWatcherWindowOutput,
        OpponentScoutingBriefOutput,
        CoarseActivityScanOutput,
    ):
        _assert_vertex_safe(schema_cls.model_json_schema(), schema_cls.__name__)
        genai_schema = genai_transformers.t_schema(None, schema_cls).model_dump(exclude_none=True)
        _assert_vertex_safe(genai_schema, f"genai:{schema_cls.__name__}")

    # Verify optional tactical/scoreboard string normalizers accept aliases & unknown/null cleanly
    ev = OpponentScoutEvent(
        timestamp="01:10",
        team="team_a",
        event_type="two_pt_make",
        period="1st",
        shot_zone="paint",
        play_context="fast break",
    )
    assert ev.period == "Q1"
    assert ev.shot_zone == "rim_paint"
    assert ev.play_context == "transition"

    ev_blank = OpponentScoutEvent(
        timestamp="01:12",
        team="team_b",
        event_type="steal",
        period="unknown",
        shot_zone="N/A",
        play_context="none",
    )
    assert ev_blank.period == ""
    assert ev_blank.shot_zone == ""
    assert ev_blank.play_context == ""

    win_out = OpponentWatcherWindowOutput(scoreboard_left_team="unknown")
    assert win_out.scoreboard_left_team == ""
    assert OpponentWatcherWindowOutput(scoreboard_left_team="TEAM_B").scoreboard_left_team == "team_b"


@pytest.mark.asyncio
async def test_opponent_scout_live_pipeline_with_vertex_gcs_uri(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(settings, "use_vertex_ai", True)
    monkeypatch.setattr(settings, "gcp_project_id", "test-gcp")
    monkeypatch.setattr(settings, "gcs_bucket_name", "test-bucket")
    monkeypatch.setattr(settings, "enable_dead_time_filter", False)

    fake_gemini = MagicMock()
    fake_gemini.is_vertex_ai = True
    fake_gemini.is_live = True

    async def _fake_remote_video(**kwargs):
        return OpponentWatcherWindowOutput(
            team_a_observed_color="Blue",
            team_b_observed_color="White",
            events=[
                OpponentScoutEvent(timestamp="00:20", team="team_a", event_type="three_pt_make", player_jersey="12", jersey_color_seen="Blue", confidence="high"),
                OpponentScoutEvent(timestamp="00:20", team="team_a", event_type="assist", player_jersey="4", jersey_color_seen="Blue", confidence="high"),
                OpponentScoutEvent(timestamp="00:55", team="team_b", event_type="two_pt_miss", player_jersey="24", jersey_color_seen="White", confidence="high"),
                OpponentScoutEvent(timestamp="00:57", team="team_b", event_type="offensive_rebound", player_jersey="30", jersey_color_seen="White", confidence="high"),
                OpponentScoutEvent(timestamp="01:10", team="team_b", event_type="three_pt_make", player_jersey="10", jersey_color_seen="White", confidence="high"),
                OpponentScoutEvent(timestamp="01:40", team="team_b", event_type="three_pt_miss", player_jersey="10", jersey_color_seen="White", confidence="high"),
            ],
        )

    async def _fake_structured(**kwargs):
        return OpponentScoutingBriefOutput(
            executive_summary="Perry Lecompton hit early 3s via #12; Doniphan West attacked the offensive glass.",
            team_a_tendencies=["Sharp catch-and-shoot perimeter spacing."],
            team_b_tendencies=["Active offensive glass crashing."],
            perimeter_threat_notes=["Perry Lecompton #12 (1/1, 100.0%)", "Doniphan West #10 (1/2, 50.0%)"],
            game_plan_keys=["Close out high on #12 and #10."],
        )

    fake_gemini.analyze_remote_video = _fake_remote_video
    fake_gemini.generate_structured = _fake_structured

    pipeline = OpponentScoutPipeline(gemini=fake_gemini)
    res = await pipeline.run(
        title="Perry Lecompton vs Doniphan West",
        team_a_name="Perry Lecompton",
        team_b_name="Doniphan West",
        gcs_uri="gs://test-bucket/courtiq/sessions/scout-1/game.mp4",
        video_duration_sec=120.0,
        work_dir=tmp_path / "work",
        deferred_retry_cooldown_sec=0.0,
    )

    assert res.execution_mode == "live"
    assert res.report.team_a.three_pt_made == 1
    assert res.report.team_a.three_pt_pct == 100.0
    assert res.report.team_a.assists == 1
    assert res.report.team_a.three_pt_shooters[0].jersey_number == "12"
    assert res.report.team_b.offensive_rebounds == 1
    assert res.report.team_b.total_rebounds == 1
    assert res.report.team_b.three_pt_shooters[0].jersey_number == "10"
    assert res.report.team_b.three_pt_shooters[0].three_pt_pct == 50.0


def test_opponent_scout_api_e2e_demo_edit_csv_and_publish(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(settings, "gemini_api_key", "")
    monkeypatch.setattr(settings, "use_vertex_ai", False)

    with TestClient(app) as client:
        # SSRF protection on inspect-stream
        bad = client.post("/api/opponent-scouts/inspect-stream", json={"hudl_url": "http://127.0.0.1/stream.m3u8"})
        assert bad.status_code == 400

        # Create Opponent Scout
        create_res = client.post(
            "/api/opponent-scouts",
            json={
                "title": "Perry Lecompton vs Doniphan West",
                "game_date": "2026-12-01",
                "hudl_url": "",
                "team_a_name": "Perry Lecompton",
                "team_a_color": "Blue",
                "team_b_name": "Doniphan West",
                "team_b_color": "White",
                "start_ts": "02:15:00",
                "end_ts": "03:30:00",
            },
        )
        assert create_res.status_code == 201
        scout_id = create_res.json()["id"]

        # Run in Demo Mode
        run_res = client.post(f"/api/opponent-scouts/{scout_id}/run")
        assert run_res.status_code == 200

        detail = None
        for _ in range(30):
            r = client.get(f"/api/opponent-scouts/{scout_id}")
            assert r.status_code == 200
            detail = r.json()
            if detail["status"] == "ready":
                break
            time.sleep(0.05)

        assert detail is not None and detail["status"] == "ready"
        rep = detail["report_json"]
        assert rep["team_a"]["team_name"] == "Perry Lecompton"
        assert rep["team_b"]["team_name"] == "Doniphan West"
        assert rep["team_a"]["two_pt_pct"] is not None
        assert rep["team_a"]["three_pt_pct"] is not None
        assert rep["team_a"]["total_rebounds"] >= rep["team_a"]["offensive_rebounds"]
        assert len(rep["team_a"]["three_pt_shooters"]) >= 1
        assert len(rep["team_b"]["three_pt_shooters"]) >= 1

        # List includes our scout
        list_res = client.get("/api/opponent-scouts")
        assert list_res.status_code == 200
        assert any(item["id"] == scout_id for item in list_res.json())

        # Coach edits events (adds a new 3PT shooter #44 going 1/1) -> stats recalculate deterministically
        updated_events = list(detail["events_json"]) + [
            {
                "timestamp": "23:10",
                "timestamp_sec": 0.0,
                "team": "team_a",
                "event_type": "three_pt_make",
                "player_jersey": "44",
                "jersey_color_seen": "Blue",
                "confidence": "high",
                "description": "Corner 3 by #44",
            }
        ]
        edit_res = client.put(f"/api/opponent-scouts/{scout_id}/events", json={"events": updated_events})
        assert edit_res.status_code == 200
        shooters_a = edit_res.json()["report_json"]["team_a"]["three_pt_shooters"]
        assert any(s["jersey_number"] == "44" and s["three_pt_pct"] == 100.0 for s in shooters_a)

        # CSV export works and includes 3PT shooters
        csv_res = client.get(f"/api/opponent-scouts/{scout_id}/export-csv")
        assert csv_res.status_code == 200
        assert "Perry Lecompton" in csv_res.text
        assert "#44" in csv_res.text

        # Publish Drive falls back cleanly to local mirror when OAuth isn't connected
        pub_res = client.post(f"/api/opponent-scouts/{scout_id}/publish-drive")
        assert pub_res.status_code == 200
        assert "Opponent Scout Reports" in pub_res.json()["target_path"]

        # Delete cleans up cleanly
        del_res = client.delete(f"/api/opponent-scouts/{scout_id}")
        assert del_res.status_code == 204


def test_top_scorers_ft_isolation_top_rebounders_defenses_run_and_target_scope():
    from app.schemas import DefenseSchemeObservation
    from app.services.opponent_scout import aggregate_defense_observations, canonicalize_defense_scheme

    assert canonicalize_defense_scheme("2-3") == "2-3 Zone"
    assert canonicalize_defense_scheme("2-2-1 press") == "2-2-1 Press"
    assert canonicalize_defense_scheme("man to man") == "Man-to-Man"

    events = [
        # Team A: #14 -> 2pt(1/1)=2 + 3pt(2/3)=6 + ft(2/2)=2 => 10 PTS
        #         #22 -> 2pt(3/4)=6 + ft(1/2)=1 => 7 PTS
        #         #5  -> 3pt(1/2)=3 => 3 PTS (3rd place -> excluded from Top 2!)
        OpponentScoutEvent(timestamp="01:00", team="team_a", event_type="two_pt_make", player_jersey="14"),
        OpponentScoutEvent(timestamp="02:00", team="team_a", event_type="three_pt_make", player_jersey="14"),
        OpponentScoutEvent(timestamp="03:00", team="team_a", event_type="three_pt_make", player_jersey="14"),
        OpponentScoutEvent(timestamp="04:00", team="team_a", event_type="three_pt_miss", player_jersey="14"),
        # Consecutive free throws 4 seconds apart MUST both be kept (not deduped!)
        OpponentScoutEvent(timestamp="05:00", team="team_a", event_type="ft_make", player_jersey="14"),
        OpponentScoutEvent(timestamp="05:04", team="team_a", event_type="ft_make", player_jersey="14"),
        OpponentScoutEvent(timestamp="06:00", team="team_a", event_type="two_pt_make", player_jersey="22"),
        OpponentScoutEvent(timestamp="07:00", team="team_a", event_type="two_pt_make", player_jersey="22"),
        OpponentScoutEvent(timestamp="08:00", team="team_a", event_type="two_pt_make", player_jersey="22"),
        OpponentScoutEvent(timestamp="09:00", team="team_a", event_type="two_pt_miss", player_jersey="22"),
        OpponentScoutEvent(timestamp="09:30", team="team_a", event_type="ft_make", player_jersey="22"),
        OpponentScoutEvent(timestamp="09:34", team="team_a", event_type="ft_miss", player_jersey="22"),
        OpponentScoutEvent(timestamp="10:00", team="team_a", event_type="three_pt_make", player_jersey="5"),
        OpponentScoutEvent(timestamp="11:00", team="team_a", event_type="three_pt_miss", player_jersey="5"),
        # Rebounds for Team A
        OpponentScoutEvent(timestamp="04:03", team="team_a", event_type="offensive_rebound", player_jersey="34"),
        OpponentScoutEvent(timestamp="09:03", team="team_a", event_type="offensive_rebound", player_jersey="34"),
        OpponentScoutEvent(timestamp="12:00", team="team_a", event_type="defensive_rebound", player_jersey="34"),
        OpponentScoutEvent(timestamp="13:00", team="team_a", event_type="defensive_rebound", player_jersey="22"),
        # Team B scoring & rebounding
        OpponentScoutEvent(timestamp="01:30", team="team_b", event_type="three_pt_make", player_jersey="2"),
        OpponentScoutEvent(timestamp="02:30", team="team_b", event_type="two_pt_make", player_jersey="2"),
        OpponentScoutEvent(timestamp="03:30", team="team_b", event_type="defensive_rebound", player_jersey="33"),
    ]

    defenses = [
        DefenseSchemeObservation(timestamp="01:10", team="team_a", scheme_name="man to man", trigger_or_context="Base"),
        DefenseSchemeObservation(timestamp="01:15", team="team_a", scheme_name="Man-to-Man", trigger_or_context="Base"),  # dup within 12s!
        DefenseSchemeObservation(timestamp="03:10", team="team_a", scheme_name="Man-to-Man", trigger_or_context="Base"),
        DefenseSchemeObservation(timestamp="06:10", team="team_a", scheme_name="2-2-1 press", trigger_or_context="After FT"),
        DefenseSchemeObservation(timestamp="01:40", team="team_b", scheme_name="3-2 zone", trigger_or_context="Base"),
    ]

    # Verify defense aggregation directly
    da, db = aggregate_defense_observations(defenses)
    assert [(d.scheme_name, d.occurrences, d.estimated_share_pct) for d in da] == [
        ("Man-to-Man", 2, 66.7),
        ("2-2-1 Press", 1, 33.3),
    ]
    assert [(d.scheme_name, d.occurrences, d.estimated_share_pct) for d in db] == [("3-2 Zone", 1, 100.0)]

    # Test with focus_target_team="team_a": General Stats for BOTH teams, extra focuses ONLY for team_a!
    _, ta, tb = coordinate_and_calculate_opponent_stats(
        events,
        team_a_name="Perry Lecompton",
        team_b_name="Doniphan West",
        selected_focus_keys=["three_pt_shooters", "top_scorers", "defenses_run", "top_rebounders"],
        focus_target_team="team_a",
        defense_observations=defenses,
    )

    # Free throws did NOT pollute 2PT% or 3PT%
    assert (ta.two_pt_made, ta.two_pt_attempted, ta.two_pt_pct) == (4, 5, 80.0)
    assert (ta.three_pt_made, ta.three_pt_attempted, ta.three_pt_pct) == (3, 5, 60.0)
    assert (ta.ft_made, ta.ft_attempted) == (3, 4)

    # Top 2 Scorers for Team A: #14 (10 PTS), #22 (7 PTS)
    assert [(s.jersey_number, s.points, s.ft_made) for s in ta.top_scorers] == [("14", 10, 2), ("22", 7, 1)]
    # Top Rebounders for Team A: #34 (3 REB, 2 OREB), #22 (1 REB)
    assert [(r.jersey_number, r.total_rebounds, r.offensive_rebounds) for r in ta.top_rebounders] == [("34", 3, 2), ("22", 1, 0)]
    assert len(ta.defenses_run) == 2

    # Team B STILL gets General Stats, but optional focuses are scoped to team_a only
    assert (tb.two_pt_made, tb.three_pt_made, tb.total_rebounds) == (1, 1, 1)
    assert tb.three_pt_shooters == []
    assert tb.top_scorers == []
    assert tb.defenses_run == []
    assert tb.top_rebounders == []

    # General Stats Only (selected_focus_keys=[]): both teams get General Stats, zero optional breakdowns
    _, ta_gen, tb_gen = coordinate_and_calculate_opponent_stats(
        events,
        team_a_name="Perry Lecompton",
        team_b_name="Doniphan West",
        selected_focus_keys=[],
        focus_target_team="both",
        defense_observations=defenses,
    )
    assert ta_gen.two_pt_pct == 80.0
    assert tb_gen.three_pt_pct == 100.0
    assert ta_gen.three_pt_shooters == []
    assert ta_gen.top_scorers == []
    assert ta_gen.defenses_run == []


def test_dynamic_watcher_prompt_respects_selected_focuses_and_custom_notes():
    from app.services.media_prep import VideoWindow
    from app.services.opponent_scout import FocusSpec

    pipeline = OpponentScoutPipeline()
    win = VideoWindow(
        window_index=0,
        segment_id="game",
        segment_name="Game",
        segment_type="game_quarter",
        start_sec=0.0,
        end_sec=120.0,
        court_zone="full",
        prompt="",
    )

    # General stats only -> always logs Free Throws + scoreboard self-check, no defense_observations
    prompt_gen = pipeline._build_watcher_prompt(
        win, "Team A", "Team B", "Blue", "White", focus_specs=[], focus_target_team="both", custom_focus_notes=""
    )
    assert "ft_make / ft_miss (ALWAYS CHART FREE THROWS" in prompt_gen
    assert "ON-SCREEN SCOREBOARD READING & SELF-CHECK" in prompt_gen
    assert "[FOCUS: defenses_run]" not in prompt_gen

    # With top_scorers, defenses_run, custom saved focus, and general focus notes scoped to team_a
    prompt_rich = pipeline._build_watcher_prompt(
        win,
        "Perry Lecompton",
        "Doniphan West",
        "Blue",
        "White",
        focus_specs=[
            FocusSpec(slug="top_scorers", name="Top 2 Scorers", is_builtin=True),
            FocusSpec(slug="defenses_run", name="Defenses Run", is_builtin=True),
            FocusSpec(slug="custom_blob", name="BLOB Plays", prompt_instructions="Chart baseline out of bounds sets."),
        ],
        focus_target_team="team_a",
        custom_focus_notes="Watch whether #14 drives left.",
    )
    assert "ft_make" in prompt_rich
    assert "[FOCUS: defenses_run]" in prompt_rich
    assert "custom_blob" in prompt_rich
    assert "Watch whether #14 drives left." in prompt_rich
    assert 'ONLY "Perry Lecompton" (team_a)' in prompt_rich


def test_focus_library_crud_and_configurable_scout_rerun_e2e(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(settings, "gemini_api_key", "")
    monkeypatch.setattr(settings, "use_vertex_ai", False)

    with TestClient(app) as client:
        # 1. All 7 built-in focuses are pre-seeded, with Core 3 enabled by default
        tpl_res = client.get("/api/opponent-scouts/focus-templates")
        assert tpl_res.status_code == 200
        templates = tpl_res.json()
        slugs = {t["slug"] for t in templates}
        assert {
            "three_pt_shooters",
            "top_scorers",
            "defenses_run",
            "offensive_sets",
            "transition_tendencies",
            "top_rebounders",
            "ball_handlers",
        }.issubset(slugs)
        default_on = {t["slug"] for t in templates if t["default_enabled"] and t["is_builtin"]}
        assert default_on == {"three_pt_shooters", "top_scorers", "defenses_run"}

        # Built-in focus cannot be deleted
        builtin_id = next(t["id"] for t in templates if t["slug"] == "defenses_run")
        assert client.delete(f"/api/opponent-scouts/focus-templates/{builtin_id}").status_code == 400

        # 2. Save a reusable custom focus into the Focus Library
        new_tpl = client.post(
            "/api/opponent-scouts/focus-templates",
            json={
                "name": "BLOB & SLOB Plays",
                "description": "Track baseline and sideline inbound actions.",
                "prompt_instructions": "Identify inbounder, screener, and primary scoring option on BLOBs.",
            },
        )
        assert new_tpl.status_code == 201
        custom_tpl_id = new_tpl.json()["id"]
        custom_slug = new_tpl.json()["slug"]
        assert custom_slug.startswith("custom_")

        # 3. Create Opponent Scout using Core 3 + custom saved focus + general text box
        create_res = client.post(
            "/api/opponent-scouts",
            json={
                "title": "Configurable Scout Test",
                "game_date": "2026-12-03",
                "hudl_url": "",
                "team_a_name": "Perry Lecompton",
                "team_a_color": "Blue",
                "team_b_name": "Doniphan West",
                "team_b_color": "White",
                "focus_target_team": "both",
                "selected_focuses": ["three_pt_shooters", "top_scorers", "defenses_run", custom_slug],
                "custom_focus_notes": "Check how they defend high ball screens.",
            },
        )
        assert create_res.status_code == 201
        scout_id = create_res.json()["id"]

        client.post(f"/api/opponent-scouts/{scout_id}/run")
        detail = None
        for _ in range(30):
            r = client.get(f"/api/opponent-scouts/{scout_id}")
            detail = r.json()
            if detail["status"] == "ready":
                break
            time.sleep(0.05)

        assert detail is not None and detail["status"] == "ready"
        rep = detail["report_json"]
        assert len(rep["team_a"]["top_scorers"]) == 2
        assert len(rep["team_a"]["defenses_run"]) >= 1
        assert len(rep["team_b"]["defenses_run"]) >= 1
        finding_keys = {f["focus_key"] for f in rep["scouting_brief"]["focus_findings"]}
        assert custom_slug in finding_keys
        assert "custom_notes" in finding_keys

        # CSV includes Top 2 Scorers & Defenses Run sections
        csv_res = client.get(f"/api/opponent-scouts/{scout_id}/export-csv")
        assert csv_res.status_code == 200
        assert "Top 2 Scorers" in csv_res.text
        assert "Defenses Run" in csv_res.text

        # 4. Edit Focuses & Re-Run (switch to General Stats Only + target team_a) -> invalidates stale checkpoint cleanly
        patch_res = client.patch(
            f"/api/opponent-scouts/{scout_id}/focuses",
            json={
                "focus_target_team": "team_a",
                "selected_focuses": ["top_rebounders"],
                "custom_focus_notes": "",
            },
        )
        assert patch_res.status_code == 200
        assert patch_res.json()["events_json"] is None
        assert patch_res.json()["report_json"] is None

        client.post(f"/api/opponent-scouts/{scout_id}/run")
        for _ in range(30):
            r = client.get(f"/api/opponent-scouts/{scout_id}")
            detail = r.json()
            if detail["status"] == "ready":
                break
            time.sleep(0.05)

        rep2 = detail["report_json"]
        assert len(rep2["team_a"]["top_rebounders"]) >= 1
        assert rep2["team_b"]["top_rebounders"] == []
        assert rep2["team_a"]["three_pt_shooters"] == []

        # Clean up test scout & custom focus template
        assert client.delete(f"/api/opponent-scouts/{scout_id}").status_code == 204
        assert client.delete(f"/api/opponent-scouts/focus-templates/{custom_tpl_id}").status_code == 204


@pytest.mark.asyncio
async def test_opponent_scout_self_heals_on_vertex_400_with_clean_ffmpeg_slices(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """If Vertex AI returns 400 INVALID_ARGUMENT on a gs:// offset call, Opponent Scout auto-falls back to clean FFmpeg slices."""
    monkeypatch.setattr(settings, "use_vertex_ai", True)
    monkeypatch.setattr(settings, "gcp_project_id", "test-gcp")
    monkeypatch.setattr(settings, "gcs_bucket_name", "test-bucket")
    monkeypatch.setattr(settings, "enable_dead_time_filter", False)

    fake_gemini = MagicMock()
    fake_gemini.is_vertex_ai = True
    fake_gemini.is_live = True

    remote_calls = 0
    slice_calls = 0

    async def _failing_remote(**kwargs):
        nonlocal remote_calls
        remote_calls += 1
        raise RuntimeError("400 INVALID_ARGUMENT. {'error': {'code': 400, 'message': 'Request contains an invalid argument.'}}")

    async def _working_window_clip(**kwargs):
        nonlocal slice_calls
        slice_calls += 1
        return OpponentWatcherWindowOutput(
            events=[
                OpponentScoutEvent(
                    timestamp="00:15",
                    team="team_a",
                    event_type="three_pt_make",
                    player_jersey="14",
                    confidence="high",
                )
            ]
        )

    async def _fake_structured(**kwargs):
        return OpponentScoutingBriefOutput(
            executive_summary="Recovered cleanly via 2 FPS FFmpeg window slices.",
            game_plan_keys=["Close out high on #14."],
        )

    def _fake_slice(src, window, out_dir: Path) -> Path:
        out_dir.mkdir(parents=True, exist_ok=True)
        clip = out_dir / f"win_{window.window_index:03d}.mp4"
        clip.write_bytes(b"clean-yuv420p-mp4")
        return clip

    fake_gemini.analyze_remote_video = _failing_remote
    fake_gemini.analyze_video_window = _working_window_clip
    fake_gemini.generate_structured = _fake_structured

    local_mp4 = tmp_path / "hudl_4975772.mp4"
    local_mp4.write_bytes(b"fake-hls-remux-mp4")

    with patch("app.services.opponent_scout.slice_window_with_ffmpeg", side_effect=_fake_slice):
        pipeline = OpponentScoutPipeline(gemini=fake_gemini)
        res = await pipeline.run(
            title="Perry Lecompton vs Doniphan West",
            team_a_name="Perry Lecompton",
            team_b_name="Doniphan West",
            video_path=local_mp4,
            gcs_uri="gs://test-bucket/courtiq/sessions/scout-1/hudl_4975772.mp4",
            video_duration_sec=240.0,  # 2 windows
            work_dir=tmp_path / "work",
            deferred_retry_cooldown_sec=0.0,
        )

    assert res.execution_mode == "live"
    assert remote_calls >= 1
    assert slice_calls == 2
    assert res.report.team_a.three_pt_made == 2
    assert res.report.team_a.three_pt_shooters[0].jersey_number == "14"


def test_gemini_client_retries_and_recovers_from_truncated_json_loop(monkeypatch: pytest.MonkeyPatch):
    """Truncated MAX_TOKENS JSON loops retry with anti-repetition config (temperature + LOW thinking) and recover cleanly."""
    from types import SimpleNamespace
    from app.services.gemini_client import GeminiClient, GeminiMalformedOutputError, _is_retryable_gemini_error

    assert "window_notes" not in OpponentWatcherWindowOutput.model_fields
    assert _is_retryable_gemini_error(GeminiMalformedOutputError("truncated"))

    monkeypatch.setattr("app.services.gemini_client.time.sleep", lambda _s: None)
    client = GeminiClient(api_key="test-key", use_vertex_ai=False)

    calls: list[dict] = []

    class _FakeModels:
        def generate_content(self, *, model, contents, config):
            calls.append({"model": model, "config": config})
            if len(calls) == 1:
                # Simulate exact production MAX_TOKENS repetition truncation
                return SimpleNamespace(
                    parsed=None,
                    text='{\n "team_a_observed_color": "Blue",\n "team_b_observed_color": "White",\n "events": [{"timestamp": "00:10", "team": "team_a", "event_type": "two_pt_make", "description": "remaining context period 3',
                    candidates=[SimpleNamespace(finish_reason="MAX_TOKENS")],
                )
            return SimpleNamespace(
                parsed=None,
                text=OpponentWatcherWindowOutput(
                    team_a_observed_color="Blue",
                    team_b_observed_color="White",
                    events=[
                        OpponentScoutEvent(
                            timestamp="00:10",
                            team="team_a",
                            event_type="two_pt_make",
                            player_jersey="12",
                        )
                    ],
                ).model_dump_json(),
                candidates=[SimpleNamespace(finish_reason="STOP")],
            )

    client._client = SimpleNamespace(models=_FakeModels())
    out = client._analyze_remote_video_sync(
        file_uri="gs://test-bucket/clip.mp4",
        prompt="Chart game",
        response_schema=OpponentWatcherWindowOutput,
        model="gemini-3.8-flash",
        label="scout:0-135s",
        fps=2.0,
        start_sec=0.0,
        end_sec=135.0,
    )

    assert len(calls) == 2
    assert calls[0]["config"].max_output_tokens == 16384
    assert calls[0]["config"].temperature is None
    # Retry 2 applies anti-repetition config
    assert calls[1]["config"].temperature == 0.4
    assert out.team_a_observed_color == "Blue"
    assert len(out.events) == 1
    assert out.events[0].player_jersey == "12"


def test_gemini_client_falls_back_after_repeated_malformed_json(monkeypatch: pytest.MonkeyPatch):
    """If the primary model produces truncated JSON twice, GeminiClient steps immediately to the fallback model."""
    from types import SimpleNamespace
    from app.services.gemini_client import GeminiClient

    monkeypatch.setattr("app.services.gemini_client.time.sleep", lambda _s: None)
    monkeypatch.setattr(settings, "gemini_fallback_model", "gemini-3.6-flash")
    monkeypatch.setattr(settings, "gemini_fallback_models", "gemini-3.6-flash")
    client = GeminiClient(api_key="test-key", use_vertex_ai=False)

    models_called: list[str] = []

    class _FakeModels:
        def generate_content(self, *, model, contents, config):
            models_called.append(model)
            if model == "gemini-3.8-flash":
                return SimpleNamespace(
                    parsed=None,
                    text='{\n "team_a_observed_color": "Blue",\n "events": [',
                    candidates=[SimpleNamespace(finish_reason="MAX_TOKENS")],
                )
            return SimpleNamespace(
                parsed=None,
                text=OpponentWatcherWindowOutput(
                    team_a_observed_color="Blue",
                    team_b_observed_color="White",
                    events=[],
                ).model_dump_json(),
                candidates=[SimpleNamespace(finish_reason="STOP")],
            )

    client._client = SimpleNamespace(models=_FakeModels())
    out = client._analyze_remote_video_sync(
        file_uri="gs://test-bucket/clip.mp4",
        prompt="Chart game",
        response_schema=OpponentWatcherWindowOutput,
        model="gemini-3.8-flash",
        label="scout:135-270s",
    )

    assert models_called == ["gemini-3.8-flash", "gemini-3.8-flash", "gemini-3.6-flash"]
    assert out.team_b_observed_color == "White"


def test_window_aware_dedupe_preserves_rapid_same_window_baskets_while_merging_cross_window():
    """Back-to-back baskets 4s apart in the SAME window stay distinct; duplicates across overlapping windows merge."""
    events = [
        # Same window (win 0): made layup + steal + another layup 4s later -> MUST keep both (4 PTS)!
        OpponentScoutEvent(timestamp="01:10", team="team_a", event_type="two_pt_make", player_jersey="5"),
        OpponentScoutEvent(timestamp="01:14", team="team_a", event_type="two_pt_make", player_jersey="5"),
        # Overlapping window boundary (win 0 vs win 1, 2s apart) -> MUST merge into 1 (3 PTS)!
        OpponentScoutEvent(timestamp="02:11", team="team_b", event_type="three_pt_make", player_jersey="12", confidence="medium"),
        OpponentScoutEvent(timestamp="02:13", team="team_b", event_type="three_pt_make", player_jersey="12", confidence="high"),
    ]
    deduped, ta, tb = coordinate_and_calculate_opponent_stats(
        events,
        team_a_name="Blue",
        team_b_name="White",
        event_window_indices=[0, 0, 0, 1],
    )
    assert ta.two_pt_made == 2
    assert ta.points == 4
    assert tb.three_pt_made == 1
    assert tb.points == 3
    assert len(deduped) == 3


def test_scoreboard_audit_filters_ocr_outliers_and_cancels_boundary_lag():
    """OCR spikes (e.g. 14 -> 44 -> 18) are discarded and adjacent-window scoreboard lag (+3 / -3) cancels cleanly."""
    from app.services.media_prep import VideoWindow
    from app.services.opponent_scout import WindowChartRecord, audit_scoreboard_windows, detect_scoreboard_gaps

    def _w(idx: int, s: float, e: float) -> VideoWindow:
        return VideoWindow(idx, "g", "Game", "game_quarter", s, e, "full", "")

    records = [
        # Window 0: Team A scores 3 right before cut (charted +3), scoreboard hasn't clicked yet (0 -> 0 => diff +3)
        WindowChartRecord(
            window=_w(0, 0.0, 135.0),
            events=[OpponentScoutEvent(timestamp="02:13", team="team_a", event_type="three_pt_make", player_jersey="4")],
            defense_observations=[],
            focus_observations=[],
            scoreboard_visible=True,
            scoreboard_start_a=0,
            scoreboard_end_a=0,
            scoreboard_start_b=0,
            scoreboard_end_b=4,
        ),
        # Window 1: Scoreboard clicks +3 from previous window's shot (0 -> 3 => charted 0, diff -3 -> cancels with Window 0!)
        # Team B has OCR spike on start (44 instead of 4), end is 8 -> spike filtered out cleanly
        WindowChartRecord(
            window=_w(1, 127.0, 262.0),
            events=[OpponentScoutEvent(timestamp="03:10", team="team_b", event_type="two_pt_make", player_jersey="7")],
            defense_observations=[],
            focus_observations=[],
            scoreboard_visible=True,
            scoreboard_start_a=0,
            scoreboard_end_a=3,
            scoreboard_start_b=44,  # OCR glitch
            scoreboard_end_b=8,
        ),
        # Window 2 after a skipped gap (360..495) where Team A jumped 3 -> 7 (+4 in gap!)
        WindowChartRecord(
            window=_w(2, 360.0, 495.0),
            events=[OpponentScoutEvent(timestamp="06:30", team="team_a", event_type="two_pt_make", player_jersey="4")],
            defense_observations=[],
            focus_observations=[],
            scoreboard_visible=True,
            scoreboard_start_a=7,
            scoreboard_end_a=9,
            scoreboard_start_b=8,
            scoreboard_end_b=8,
        ),
    ]

    audits, mismatched, meta = audit_scoreboard_windows(records)
    assert meta["visible"] is True
    assert meta["end_a"] == 9
    assert meta["end_b"] == 8
    # Window 0 & 1 Team A lag (+3 / -3) canceled to 0; Window 0 still has Team B missing +4 -> only Window 0 mismatched
    assert mismatched == [0]
    aud0 = next(a for a in audits if a.window_index == 0)
    aud1 = next(a for a in audits if a.window_index == 1)
    assert aud0.diff_a == 0
    assert aud1.diff_a == 0
    assert aud0.diff_b == -4

    # Gap detector catches the skipped interval between 262s and 360s where Team A jumped 3 -> 7
    gaps = detect_scoreboard_gaps(records, meta["cleaned_scores"])
    assert len(gaps) == 1
    assert gaps[0][2] == 4  # Team A missing 4 pts in gap


@pytest.mark.asyncio
async def test_stage1_5_targeted_rewatch_reconciles_missed_points_to_verified(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """When Pass 1 misses 3 points in Window 1, Stage 1.5 re-watches ONLY Window 1 with exact delta and reaches Verified."""
    monkeypatch.setattr(settings, "use_vertex_ai", True)
    monkeypatch.setattr(settings, "gcp_project_id", "test-gcp")
    monkeypatch.setattr(settings, "gcs_bucket_name", "test-bucket")
    monkeypatch.setattr(settings, "enable_dead_time_filter", False)

    fake_gemini = MagicMock()
    fake_gemini.is_vertex_ai = True
    fake_gemini.is_live = True

    calls: list[dict] = []

    async def _fake_remote(**kwargs):
        label = kwargs.get("label", "")
        prompt = kwargs.get("prompt", "")
        calls.append({"label": label, "prompt": prompt})
        # Window 0 (0-135s): exact match (Team A +2, Team B +4)
        if label.startswith("scout:0-"):
            return OpponentWatcherWindowOutput(
                team_a_observed_color="Blue",
                team_b_observed_color="White",
                scoreboard_visible=True,
                scoreboard_start_team_a=0,
                scoreboard_end_team_a=2,
                scoreboard_start_team_b=0,
                scoreboard_end_team_b=4,
                events=[
                    OpponentScoutEvent(timestamp="00:30", team="team_a", event_type="two_pt_make", player_jersey="10"),
                    OpponentScoutEvent(timestamp="00:50", team="team_b", event_type="two_pt_make", player_jersey="2"),
                    OpponentScoutEvent(timestamp="01:20", team="team_b", event_type="two_pt_make", player_jersey="2"),
                ],
            )
        # Window 1 Pass 1 (127-240s): misses White's 3-pointer! Scoreboard says White 4 -> 9 (+5), Pass 1 only logs +2 (missing 3)
        if label.startswith("scout:127-"):
            return OpponentWatcherWindowOutput(
                team_a_observed_color="Blue",
                team_b_observed_color="White",
                scoreboard_visible=True,
                scoreboard_start_team_a=2,
                scoreboard_end_team_a=5,
                scoreboard_start_team_b=4,
                scoreboard_end_team_b=9,
                events=[
                    OpponentScoutEvent(timestamp="00:25", team="team_a", event_type="three_pt_make", player_jersey="14"),
                    OpponentScoutEvent(timestamp="00:45", team="team_b", event_type="two_pt_make", player_jersey="2"),
                ],
            )
        # Stage 1.5 Re-Watch of Window 1: finds the missing White 3-pointer!
        assert label.startswith("scout-audit:127-")
        assert "MISSING +3 pts" in prompt
        return OpponentWatcherWindowOutput(
            team_a_observed_color="Blue",
            team_b_observed_color="White",
            scoreboard_visible=True,
            scoreboard_start_team_a=2,
            scoreboard_end_team_a=5,
            scoreboard_start_team_b=4,
            scoreboard_end_team_b=9,
            events=[
                OpponentScoutEvent(timestamp="00:25", team="team_a", event_type="three_pt_make", player_jersey="14"),
                OpponentScoutEvent(timestamp="00:45", team="team_b", event_type="two_pt_make", player_jersey="2"),
                OpponentScoutEvent(timestamp="01:15", team="team_b", event_type="three_pt_make", player_jersey="23"),
            ],
        )

    async def _fake_structured(**kwargs):
        return OpponentScoutingBriefOutput(executive_summary="Scoreboard verified 5-9.")

    fake_gemini.analyze_remote_video = _fake_remote
    fake_gemini.generate_structured = _fake_structured

    with patch("app.services.gcs_storage.get_gcs_blob_size", return_value=25 * 1024 * 1024):
        pipeline = OpponentScoutPipeline(gemini=fake_gemini)
        res = await pipeline.run(
            title="Scoreboard Audit Test",
            team_a_name="Blue",
            team_b_name="White",
            gcs_uri="gs://test-bucket/courtiq/sessions/s1/game.mp4",
            video_duration_sec=240.0,
            work_dir=tmp_path / "work",
            deferred_retry_cooldown_sec=0.0,
        )

    assert len(calls) == 3  # 2 Pass-1 windows + 1 targeted Stage 1.5 re-watch
    assert res.report.team_a.points == 5
    assert res.report.team_b.points == 9
    sb = res.report.scoreboard_verification
    assert sb is not None
    assert sb.status == "verified"
    assert sb.windows_rewatched == 1
    assert sb.delta_team_a == 0
    assert sb.delta_team_b == 0
    assert sb.unresolved_windows == []


def test_official_score_override_and_event_edit_live_verification_e2e(monkeypatch: pytest.MonkeyPatch):
    """Coach can set official score and edit Play-by-Play to bring verification from mismatch -> verified live."""
    monkeypatch.setattr(settings, "gemini_api_key", "")
    monkeypatch.setattr(settings, "use_vertex_ai", False)

    with TestClient(app) as client:
        create_res = client.post(
            "/api/opponent-scouts",
            json={
                "title": "SMW Verification Test",
                "game_date": "2026-12-03",
                "team_a_name": "Blue",
                "team_b_name": "Shawnee Mission West",
            },
        )
        assert create_res.status_code == 201
        scout_id = create_res.json()["id"]

        client.post(f"/api/opponent-scouts/{scout_id}/run")
        detail = None
        for _ in range(30):
            detail = client.get(f"/api/opponent-scouts/{scout_id}").json()
            if detail["status"] == "ready":
                break
            time.sleep(0.05)

        assert detail is not None and detail["status"] == "ready"
        ta_pts = detail["report_json"]["team_a"]["points"]
        tb_pts = detail["report_json"]["team_b"]["points"]
        assert detail["report_json"]["team_a"]["ft_made"] == 3
        assert detail["report_json"]["team_b"]["ft_made"] == 3
        assert detail["report_json"]["scoreboard_verification"]["status"] == "verified"

        # Set official final score 2 pts higher for Team B -> immediately flags close (-2 pts)
        patch_res = client.patch(
            f"/api/opponent-scouts/{scout_id}/official-score",
            json={"official_score_team_a": ta_pts, "official_score_team_b": tb_pts + 2},
        )
        assert patch_res.status_code == 200
        sb1 = patch_res.json()["report_json"]["scoreboard_verification"]
        assert sb1["source"] == "coach_override"
        assert sb1["status"] == "close"
        assert sb1["delta_team_b"] == -2

        # Coach adds the missing 2PT make in Play-by-Play -> verification flips back to verified!
        updated_events = list(detail["events_json"])
        updated_events.append(
            {
                "timestamp": "23:10",
                "timestamp_sec": 1390.0,
                "team": "team_b",
                "event_type": "two_pt_make",
                "player_jersey": "21",
                "jersey_color_seen": "White",
                "confidence": "high",
                "description": "Added missing late layup",
            }
        )
        edit_res = client.put(f"/api/opponent-scouts/{scout_id}/events", json={"events": updated_events})
        assert edit_res.status_code == 200
        sb2 = edit_res.json()["report_json"]["scoreboard_verification"]
        assert sb2["status"] == "verified"
        assert sb2["delta_team_b"] == 0

        # CSV includes PTS, FT%, and Scoreboard Verification
        csv_res = client.get(f"/api/opponent-scouts/{scout_id}/export-csv")
        assert csv_res.status_code == 200
        assert "PTS" in csv_res.text
        assert "FT%" in csv_res.text
        assert "Scoreboard Verification" in csv_res.text

        assert client.delete(f"/api/opponent-scouts/{scout_id}").status_code == 204


def test_opponent_scout_chunked_and_gcs_video_upload_endpoints(monkeypatch: pytest.MonkeyPatch):
    """Opponent Scout supports both 8 MB chunked binary uploads and Direct Browser -> GCS uploads (preventing HTTP 413)."""
    monkeypatch.setattr(settings, "use_vertex_ai", False)
    monkeypatch.setattr(settings, "gcs_bucket_name", "")

    with TestClient(app) as client:
        created = client.post(
            "/api/opponent-scouts",
            json={
                "title": "Large MP4 Upload Test",
                "game_date": "2026-12-09",
                "team_a_name": "Team A",
                "team_b_name": "Team B",
            },
        )
        assert created.status_code == 201
        scout_id = created.json()["id"]

        # 1. Chunked binary upload across 2 chunks (idempotent offset writes) — even with Vertex AI + GCS enabled,
        # upload-complete must return immediately without blocking on a synchronous GCS upload (prevents HTTP 504).
        monkeypatch.setattr(settings, "use_vertex_ai", True)
        monkeypatch.setattr(settings, "gcp_project_id", "test-proj")
        monkeypatch.setattr(settings, "gcs_bucket_name", "test-bucket")

        payload_bytes = b"0123456789ABCDEF" * 64  # 1024 bytes
        mid = len(payload_bytes) // 2
        c0 = client.post(
            f"/api/opponent-scouts/{scout_id}/upload-chunk?filename=game_full.mp4&chunk_index=0&offset=0",
            content=payload_bytes[:mid],
            headers={"Content-Type": "application/octet-stream"},
        )
        assert c0.status_code == 200
        assert c0.json()["bytes_written"] == mid

        c1 = client.post(
            f"/api/opponent-scouts/{scout_id}/upload-chunk?filename=game_full.mp4&chunk_index=1&offset={mid}",
            content=payload_bytes[mid:],
            headers={"Content-Type": "application/octet-stream"},
        )
        assert c1.status_code == 200
        assert c1.json()["bytes_written"] == len(payload_bytes) - mid

        with patch(
            "app.routers.opponent_scouts.probe_video_metadata",
            return_value={"duration_sec": 3600.0, "width": 1280, "height": 720, "has_audio": True},
        ), patch(
            "app.routers.opponent_scouts.upload_local_file_to_gcs",
            side_effect=AssertionError("upload-complete must not block on synchronous GCS upload"),
        ):
            done = client.post(f"/api/opponent-scouts/{scout_id}/upload-complete?filename=game_full.mp4")
        assert done.status_code == 200
        assert done.json()["video_filename"] == "game_full.mp4"
        assert done.json()["duration_sec"] == 3600.0
        assert done.json()["gcs_uri"] == ""

        # 2. Direct GCS V4 Signed PUT endpoints when Vertex AI + GCS are enabled

        with patch(
            "app.routers.opponent_scouts.generate_signed_upload_url",
            return_value={
                "upload_url": "https://storage.googleapis.com/signed-put-url",
                "gcs_uri": f"gs://test-bucket/courtiq/sessions/scout-{scout_id}/nfhs_game.mp4",
                "blob_name": f"courtiq/sessions/scout-{scout_id}/nfhs_game.mp4",
                "filename": "nfhs_game.mp4",
            },
        ):
            signed = client.post(
                f"/api/opponent-scouts/{scout_id}/gcs-upload-url",
                json={"filename": "nfhs_game.mp4", "content_type": "video/mp4"},
            )
        assert signed.status_code == 200
        gcs_uri = signed.json()["gcs_uri"]
        assert gcs_uri.startswith("gs://test-bucket/")

        with patch("app.routers.opponent_scouts.gcs_blob_exists", return_value=True), patch(
            "app.routers.opponent_scouts.generate_signed_read_url",
            return_value="https://storage.googleapis.com/signed-get-url",
        ), patch(
            "app.routers.opponent_scouts.probe_video_metadata",
            return_value={"duration_sec": 4200.0, "width": 1920, "height": 1080, "has_audio": True},
        ):
            gcs_done = client.post(
                f"/api/opponent-scouts/{scout_id}/gcs-upload-complete",
                json={"gcs_uri": gcs_uri, "filename": "nfhs_game.mp4"},
            )
        assert gcs_done.status_code == 200
        assert gcs_done.json()["gcs_uri"] == gcs_uri
        assert gcs_done.json()["duration_sec"] == 4200.0

        with patch("app.routers.opponent_scouts.delete_gcs_uri", return_value=None):
            assert client.delete(f"/api/opponent-scouts/{scout_id}").status_code == 204


def test_private_app_hudl_url_rejected_with_actionable_warning():
    """Private app.hudl.com coach library links must be caught cleanly instead of being passed to FFmpeg."""
    from app.services.hudl_stream import inspect_hudl_stream

    url = "https://app.hudl.com/watch/team146040//analyze?v=VmlkZW82YjE3ZWY1MWExMjgyYjYyY2U3Y2U1ZWU=&team=146040&cx=tm&l=liil0-vdpm0-tlbb0"
    with patch("app.services.hudl_stream.validate_public_url", return_value=None):
        info = inspect_hudl_stream(url, probe_duration=False)
    assert info.requires_login is True
    assert info.resolved_stream_url == ""
    assert info.status == "Login Required"
    assert "app.hudl.com" in info.warning
    assert "fan.hudl.com" in info.warning


def test_opponent_scout_doc_builder_handles_emojis_crlf_and_none_pcts():
    """Doc builder must tolerate None pcts, normalize CRLF, and compute UTF-16 indices for non-BMP emojis."""
    from app.services.opponent_scout import build_opponent_scout_doc_requests

    report = {
        "selected_focus_keys": ["three_pt_shooters", "defenses_run"],
        "selected_focus_labels": ["Identify 3PT Shooters", "Defenses Run"],
        "scouting_brief": {
            "executive_summary": "🏀 High-tempo game!\r\n🎯 Watch #12 in transition.",
            "focus_findings": [],
            "game_plan_keys": ["🔥 Close out hard on #12."],
        },
        "team_a": {
            "team_key": "team_a",
            "team_name": "Waverly",
            "jersey_color": "White",
            "points": 50,
            "two_pt_made": 16,
            "two_pt_attempted": 30,
            "two_pt_pct": 53.3,
            "three_pt_made": 4,
            "three_pt_attempted": 10,
            "three_pt_pct": 40.0,
            "ft_made": 6,
            "ft_attempted": 8,
            "ft_pct": 75.0,
            "total_rebounds": 25,
            "offensive_rebounds": 8,
            "defensive_rebounds": 17,
            "assists": 10,
            "steals": 6,
            "turnovers": 9,
            "three_pt_shooters": [
                {"jersey_number": "12", "three_pt_made": 2, "three_pt_attempted": 4, "three_pt_pct": None, "made_timestamps": ["04:12"]}
            ],
            "defenses_run": [
                {"scheme_name": "2-3 Zone", "occurrences": 6, "estimated_share_pct": None, "notes": ["Collapsed paint"]}
            ],
        },
        "team_b": {"team_key": "team_b", "team_name": "Opponents", "three_pt_shooters": [], "defenses_run": []},
    }

    full_text, reqs = build_opponent_scout_doc_requests(
        team_name="Varsity",
        title="Waverly Scout",
        game_date="2026-12-12",
        hudl_url="",
        report=report,
    )
    assert "\r" not in full_text
    assert "(N/A)" in full_text
    assert "2-3 Zone: N/A" in full_text

    # Every updateParagraphStyle endIndex must match UTF-16 code-unit bounds (never exceed 1 + utf16_len(full_text))
    total_utf16 = len(full_text.encode("utf-16-le")) // 2
    heading_reqs = [r["updateParagraphStyle"] for r in reqs if "updateParagraphStyle" in r]
    assert len(heading_reqs) >= 5
    for hr in heading_reqs:
        rng = hr["range"]
        assert 1 <= rng["startIndex"] < rng["endIndex"] <= 1 + total_utf16
    # Verify the heading AFTER the emoji executive_summary starts at the exact UTF-16 offset (2 code units per emoji)
    target_heading = "GENERAL TEAM STATS COMPARISON\n"
    expected_utf16_start = 1 + (len(full_text[: full_text.index(target_heading)].encode("utf-16-le")) // 2)
    assert any(hr["range"]["startIndex"] == expected_utf16_start for hr in heading_reqs)


def test_publish_drive_surfaces_google_auth_errors():
    """Expired/revoked Google OAuth tokens return 401 with actionable detail instead of bare HTTP 500."""
    from app.services.google_workspace import GoogleAuthExpiredError

    with TestClient(app) as client:
        created = client.post(
            "/api/opponent-scouts",
            json={"title": "Auth Error Test", "game_date": "2026-12-12", "team_a_name": "A", "team_b_name": "B"},
        )
        assert created.status_code == 201
        scout_id = created.json()["id"]

        # Run in demo mode so report_json is populated
        with patch.object(settings, "gemini_api_key", ""), patch.object(settings, "use_vertex_ai", False):
            run_resp = client.post(f"/api/opponent-scouts/{scout_id}/run")
            assert run_resp.status_code == 200
            for _ in range(40):
                detail = client.get(f"/api/opponent-scouts/{scout_id}").json()
                if detail["status"] == "ready":
                    break
                time.sleep(0.05)

        with patch(
            "app.services.google_workspace.GoogleWorkspacePublisher.publish_opponent_scout_report",
            side_effect=GoogleAuthExpiredError("Google OAuth session expired — reconnect Google in Settings."),
        ):
            pub = client.post(f"/api/opponent-scouts/{scout_id}/publish-drive")
        assert pub.status_code == 401
        assert "reconnect Google" in pub.json()["detail"]

        assert client.delete(f"/api/opponent-scouts/{scout_id}").status_code == 204


def test_export_box_score_and_play_by_play_csv_are_separate_files():
    """Box score and Play-by-Play export as two distinct CSV files with chronological ordering and running scores."""
    import csv
    import io

    with TestClient(app) as client:
        created = client.post(
            "/api/opponent-scouts",
            json={
                "title": "Waverly vs Perry",
                "game_date": "2026-12-12",
                "team_a_name": "Waverly",
                "team_b_name": "Perry",
            },
        )
        assert created.status_code == 201
        scout_id = created.json()["id"]

        # Seed out-of-order events via PUT /events to verify sorting + running score
        put_resp = client.put(
            f"/api/opponent-scouts/{scout_id}/events",
            json={
                "events": [
                    {
                        "timestamp": "02:30",
                        "timestamp_sec": 150.0,
                        "team": "team_b",
                        "event_type": "two_pt_make",
                        "player_jersey": "5",
                        "jersey_color_seen": "Blue",
                        "confidence": "high",
                        "description": "Fast break layup",
                    },
                    {
                        "timestamp": "01:05",
                        "timestamp_sec": 65.0,
                        "team": "team_a",
                        "event_type": "three_pt_make",
                        "player_jersey": "12",
                        "jersey_color_seen": "White",
                        "confidence": "high",
                        "description": "Wing 3PT catch and shoot",
                    },
                    {
                        "timestamp": "02:45",
                        "timestamp_sec": 165.0,
                        "team": "team_a",
                        "event_type": "ft_make",
                        "player_jersey": "12",
                        "jersey_color_seen": "White",
                        "confidence": "high",
                        "description": "Made free throw",
                    },
                ]
            },
        )
        assert put_resp.status_code == 200

        box_resp = client.get(f"/api/opponent-scouts/{scout_id}/export-csv")
        assert box_resp.status_code == 200
        assert "_box_score.csv" in box_resp.headers.get("content-disposition", "")
        assert "Opponent Scout Report" in box_resp.text

        pbp_resp = client.get(f"/api/opponent-scouts/{scout_id}/export-play-by-play-csv")
        assert pbp_resp.status_code == 200
        assert "_play_by_play.csv" in pbp_resp.headers.get("content-disposition", "")

        rows = list(csv.reader(io.StringIO(pbp_resp.text)))
        assert rows[0][0] == "Opponent Scout Play-by-Play"
        header = rows[2]
        assert header == [
            "Play #",
            "Timestamp",
            "Timestamp (sec)",
            "Team",
            "Team Side",
            "Jersey #",
            "Jersey Color",
            "Event Type",
            "Event Code",
            "Points",
            "Waverly Score",
            "Perry Score",
            "Confidence",
            "Description",
            "Player Name",
            "Period",
            "Shot Zone",
            "Play Context",
        ]
        play_rows = rows[3:]
        assert len(play_rows) == 3
        # Play 1 (01:05): Waverly #12 3PT Made -> 3-0
        assert play_rows[0][1] == "01:05"
        assert play_rows[0][3] == "Waverly"
        assert play_rows[0][5] == "#12"
        assert play_rows[0][7] == "3PT Made"
        assert play_rows[0][9:12] == ["3", "3", "0"]
        # Play 2 (02:30): Perry #5 2PT Made -> 3-2
        assert play_rows[1][1] == "02:30"
        assert play_rows[1][3] == "Perry"
        assert play_rows[1][9:12] == ["2", "3", "2"]
        # Play 3 (02:45): Waverly #12 FT Made -> 4-2
        assert play_rows[2][1] == "02:45"
        assert play_rows[2][7] == "Free Throw Made"
        assert play_rows[2][9:12] == ["1", "4", "2"]

        assert client.delete(f"/api/opponent-scouts/{scout_id}").status_code == 204


# ---------------------------------------------------------------------------
# Chunk 2 (P0–P3) Enhancement Tests
# ---------------------------------------------------------------------------

def test_cross_type_boundary_dedupe_collapses_2pt_and_3pt_within_3s():
    """Adjacent-window boundary duplicate logged as 2PT in Win 0 and 3PT in Win 1 within <=3s collapses cleanly."""
    events = [
        OpponentScoutEvent(
            timestamp="02:11",
            timestamp_sec=131.0,
            team="team_a",
            event_type="two_pt_make",
            player_jersey="14",
            confidence="low",
            shot_zone="mid_range",
            description="Long jumper",
        ),
        OpponentScoutEvent(
            timestamp="02:12",
            timestamp_sec=132.0,
            team="team_a",
            event_type="three_pt_make",
            player_jersey="14",
            confidence="high",
            shot_zone="three_pt",
            description="Deep wing 3PT",
        ),
        # Distinct genuine 2PT inside the SAME window 1 should NOT collapse with the 3PT
        OpponentScoutEvent(
            timestamp="02:14",
            timestamp_sec=134.0,
            team="team_a",
            event_type="two_pt_make",
            player_jersey="22",
            confidence="high",
            shot_zone="rim_paint",
            description="Putback layup",
        ),
    ]
    deduped, team_a, _ = coordinate_and_calculate_opponent_stats(
        events,
        team_a_name="Waverly",
        team_b_name="Perry",
        event_window_indices=[0, 1, 1],
    )
    assert len(deduped) == 2
    assert team_a.three_pt_made == 1
    assert team_a.two_pt_made == 1
    assert team_a.points == 5


def test_roster_quick_paste_parsing_four_factors_player_box_and_quarter_splits():
    """Roster parser, deterministic Four Factors, full individual Player Box Score, shot zones & quarter splits."""
    from app.services.opponent_scout import (
        build_opponent_scout_csv,
        build_opponent_scout_doc_requests,
        compute_quarter_scores,
        parse_opponent_roster_text,
    )

    roster_a = parse_opponent_roster_text("#14 Alex Smith (G)\n22 Jordan Davis - C\n3, 10")
    assert roster_a["14"] == {"name": "Alex Smith", "position": "G"}
    assert roster_a["22"] == {"name": "Jordan Davis", "position": "C"}
    assert "3" in roster_a and "10" in roster_a

    roster_b = parse_opponent_roster_text("#2 Sam Miller (PG), #23 Chris Brooks (G)")
    assert roster_b["2"]["name"] == "Sam Miller"
    assert roster_b["23"]["position"] == "G"

    events = [
        OpponentScoutEvent(timestamp="01:10", period="Q1", shot_zone="three_pt", play_context="transition", team="team_a", event_type="three_pt_make", player_jersey="14", confidence="high"),
        OpponentScoutEvent(timestamp="01:10", period="Q1", play_context="transition", team="team_a", event_type="assist", player_jersey="3", confidence="high"),
        OpponentScoutEvent(timestamp="02:00", period="Q1", shot_zone="rim_paint", play_context="second_chance", team="team_a", event_type="two_pt_make", player_jersey="22", confidence="high"),
        OpponentScoutEvent(timestamp="02:30", period="Q1", play_context="half_court", team="team_a", event_type="offensive_rebound", player_jersey="22", confidence="high"),
        OpponentScoutEvent(timestamp="03:10", period="Q2", shot_zone="mid_range", play_context="blob_slob", team="team_a", event_type="two_pt_make", player_jersey="", confidence="medium"),
        OpponentScoutEvent(timestamp="03:40", period="Q2", play_context="half_court", team="team_a", event_type="turnover", player_jersey="99", confidence="low"),
        OpponentScoutEvent(timestamp="04:00", period="Q1", shot_zone="rim_paint", play_context="half_court", team="team_b", event_type="two_pt_make", player_jersey="2", confidence="high"),
        OpponentScoutEvent(timestamp="04:20", period="Q2", play_context="half_court", team="team_b", event_type="defensive_rebound", player_jersey="23", confidence="high"),
        OpponentScoutEvent(timestamp="04:25", period="Q2", play_context="transition", team="team_b", event_type="steal", player_jersey="2", confidence="high"),
    ]
    deduped, ta, tb = coordinate_and_calculate_opponent_stats(
        events,
        team_a_name="Waverly",
        team_b_name="Perry",
        selected_focus_keys=["three_pt_shooters", "top_scorers"],
        team_a_roster=roster_a,
        team_b_roster=roster_b,
    )
    q_scores = compute_quarter_scores(deduped)
    assert [(q.period, q.team_a_points, q.team_b_points) for q in q_scores] == [("Q1", 5, 2), ("Q2", 2, 0)]

    # Four Factors & Tactical splits
    assert ta.points == 7
    assert ta.efg_pct == round(((3 + 0.5 * 1) / 3) * 100.0, 1)
    assert ta.oreb_pct == 50.0  # 1 OREB / (1 OREB + 1 opp DREB)
    assert ta.rim_paint_made == 1 and ta.rim_paint_attempted == 1
    assert ta.mid_range_made == 1 and ta.mid_range_attempted == 1
    assert ta.transition_points == 3
    assert ta.second_chance_points == 2
    assert ta.blob_slob_points == 2
    assert ta.unattributed_points == 2

    # Full Individual Player Box Score (including AST/STL/TOV + roster names + roster warning on #99)
    pbox_a = {p.jersey_number: p for p in ta.player_box_score}
    assert pbox_a["14"].player_name == "Alex Smith"
    assert pbox_a["14"].position == "G"
    assert pbox_a["3"].assists == 1
    assert pbox_a["99"].turnovers == 1
    assert "Not on pasted roster" in pbox_a["99"].roster_warning

    pbox_b = {p.jersey_number: p for p in tb.player_box_score}
    assert pbox_b["2"].steals == 1
    assert pbox_b["2"].player_name == "Sam Miller"

    # Prompt grounding includes roster entries
    pipeline = OpponentScoutPipeline()
    from app.services.media_prep import VideoWindow
    prompt = pipeline._build_watcher_prompt(
        VideoWindow(0, "s1", "Game", "game_quarter", 0, 120, "full", ""),
        "Waverly",
        "Perry",
        "White",
        "Blue",
        team_a_roster=roster_a,
        team_b_roster=roster_b,
        scoreboard_left_team="team_a",
    )
    assert "#14 Alex Smith (G)" in prompt
    assert "SCOREBOARD SLOT LOCK" in prompt

    # CSV & Google Doc include Four Factors, Quarter Scores, and Player Names
    rep_dict = {
        "team_a": ta.model_dump(),
        "team_b": tb.model_dump(),
        "quarter_scores": [q.model_dump() for q in q_scores],
        "selected_focus_keys": ["three_pt_shooters", "top_scorers"],
        "scouting_brief": {"executive_summary": "Summary", "focus_findings": [], "game_plan_keys": []},
    }
    csv_text = build_opponent_scout_csv("Waverly vs Perry", "2026-12-12", rep_dict)
    assert "eFG%" in csv_text
    assert "Quarter-by-Quarter Scoring" in csv_text
    assert "Individual Player Box Score" in csv_text
    assert "Alex Smith" in csv_text

    doc_text, _ = build_opponent_scout_doc_requests("Varsity", "Waverly vs Perry", "2026-12-12", "", rep_dict)
    assert "QUARTER-BY-QUARTER SCORING" in doc_text
    assert "INDIVIDUAL PLAYER BOX SCORE" in doc_text
    assert "#14 Alex Smith" in doc_text


@pytest.mark.asyncio
async def test_start_end_ts_honored_on_local_mp4_and_stage1_5_runs_at_3fps(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """start_sec/end_sec strictly bound watched windows on local/GCS uploads, and Stage 1.5 re-watches at 3.0 FPS with slot lock."""
    monkeypatch.setattr(settings, "use_vertex_ai", True)
    monkeypatch.setattr(settings, "gcp_project_id", "test-gcp")
    monkeypatch.setattr(settings, "gcs_bucket_name", "test-bucket")
    monkeypatch.setattr(settings, "enable_dead_time_filter", False)

    fake_gemini = MagicMock()
    fake_gemini.is_vertex_ai = True
    fake_gemini.is_live = True

    calls: list[dict] = []

    async def _fake_remote(**kwargs):
        calls.append(kwargs)
        label = kwargs.get("label", "")
        if label.startswith("scout-audit:"):
            assert kwargs.get("fps") == 3.0
            assert "SCOREBOARD SLOT LOCK" in kwargs.get("prompt", "")
            return OpponentWatcherWindowOutput(
                scoreboard_visible=True,
                scoreboard_left_team="team_a",
                scoreboard_start_team_a=10,
                scoreboard_end_team_a=15,
                scoreboard_start_team_b=8,
                scoreboard_end_team_b=10,
                events=[
                    OpponentScoutEvent(timestamp="00:20", period="Q2", team="team_a", event_type="three_pt_make", player_jersey="14"),
                    OpponentScoutEvent(timestamp="00:45", period="Q2", team="team_a", event_type="two_pt_make", player_jersey="22"),
                    OpponentScoutEvent(timestamp="01:00", period="Q2", team="team_b", event_type="two_pt_make", player_jersey="2"),
                ],
            )
        # First pass misses Team A's 3-pointer (10->15 expected +5, charted +2)
        return OpponentWatcherWindowOutput(
            scoreboard_visible=True,
            scoreboard_left_team="team_a",
            scoreboard_start_team_a=10,
            scoreboard_end_team_a=15,
            scoreboard_start_team_b=8,
            scoreboard_end_team_b=10,
            events=[
                OpponentScoutEvent(timestamp="00:45", period="Q2", team="team_a", event_type="two_pt_make", player_jersey="22"),
                OpponentScoutEvent(timestamp="01:00", period="Q2", team="team_b", event_type="two_pt_make", player_jersey="2"),
            ],
        )

    async def _fake_structured(**kwargs):
        return OpponentScoutingBriefOutput(executive_summary="Bounded clip analyzed.")

    fake_gemini.analyze_remote_video = _fake_remote
    fake_gemini.generate_structured = _fake_structured

    with patch("app.services.gcs_storage.get_gcs_blob_size", return_value=20 * 1024 * 1024):
        pipeline = OpponentScoutPipeline(gemini=fake_gemini)
        res = await pipeline.run(
            title="Bounded MP4 Test",
            team_a_name="Waverly",
            team_b_name="Perry",
            gcs_uri="gs://test-bucket/courtiq/sessions/s2/multi_game.mp4",
            video_duration_sec=3600.0,  # 60 min multi-game file
            start_sec=600.0,  # 10:00
            end_sec=720.0,  # 12:00 (2-min slice -> 1 window!)
            work_dir=tmp_path / "work",
            deferred_retry_cooldown_sec=0.0,
        )

    assert len(calls) == 2  # 1 Pass-1 window inside [600, 720] + 1 Stage 1.5 3.0 FPS re-watch
    assert calls[0]["start_sec"] == 600.0
    assert calls[0]["end_sec"] == 720.0
    assert calls[1]["fps"] == 3.0
    assert res.report.team_a.points == 5
    assert res.report.scoreboard_verification is not None
    assert res.report.scoreboard_verification.status == "verified"
    assert res.checkpoint is not None
    assert res.checkpoint["scoreboard_left_team"] == "team_a"


def test_cancel_resynthesize_multi_game_profiles_and_video_stream_range(tmp_path: Path):
    """End-to-end API checks for /cancel, /resynthesize, /profiles multi-game rollups, and /video-stream Range + GCS redirect."""
    from app.db import SessionLocal
    from app.models import OpponentScout

    with TestClient(app) as client:
        # 1. Verify 3 new built-in P2 focus presets are seeded
        tpls = client.get("/api/opponent-scouts/focus-templates").json()
        slugs = {t["slug"] for t in tpls}
        assert {"blob_slob_sets", "press_packages", "key_player_tendencies"}.issubset(slugs)

        # 2. Create 2 scouts featuring "Waverly High" (different casing) and run them in Demo mode
        s1 = client.post(
            "/api/opponent-scouts",
            json={
                "title": "Waverly vs Perry",
                "game_date": "2026-12-10",
                "team_a_name": "Waverly High",
                "team_a_color": "White",
                "team_a_roster_text": "#14 Alex Smith (G), #22 Jordan Davis (C)",
                "team_b_name": "Perry",
                "team_b_color": "Blue",
                "selected_focuses": ["three_pt_shooters", "top_scorers", "defenses_run"],
            },
        ).json()
        s2 = client.post(
            "/api/opponent-scouts",
            json={
                "title": "Shawnee vs Waverly",
                "game_date": "2026-12-14",
                "team_a_name": "Shawnee",
                "team_a_color": "Red",
                "team_b_name": "waverly high",
                "team_b_color": "White",
                "selected_focuses": ["three_pt_shooters", "top_scorers", "defenses_run"],
            },
        ).json()

        for sid in (s1["id"], s2["id"]):
            client.post(f"/api/opponent-scouts/{sid}/run")
            for _ in range(40):
                d = client.get(f"/api/opponent-scouts/{sid}").json()
                if d["status"] == "ready":
                    break
                time.sleep(0.05)

        # 3. Verify Multi-Game Opponent Profile rolls up both games cleanly
        profiles = client.get("/api/opponent-scouts/profiles").json()
        waverly_item = next((p for p in profiles if p["normalized_name"] == "waverly high"), None)
        assert waverly_item is not None
        assert waverly_item["games_scouted"] == 2

        prof_detail = client.get("/api/opponent-scouts/profiles/Waverly%20High").json()
        assert prof_detail["games_scouted"] == 2
        assert len(prof_detail["games"]) == 2
        assert prof_detail["total_points"] > 30
        assert prof_detail["efg_pct"] is not None
        assert len(prof_detail["defenses_run"]) >= 1
        assert len(prof_detail["player_box_score"]) >= 1

        # 4. Verify /resynthesize refreshes Scouting Brief after event edit while keeping defenses
        resyn = client.post(f"/api/opponent-scouts/{s1['id']}/resynthesize")
        assert resyn.status_code == 200
        resyn_data = resyn.json()
        assert resyn_data["status"] == "ready"
        assert len(resyn_data["report_json"]["team_a"]["defenses_run"]) >= 1
        assert len(resyn_data["report_json"]["quarter_scores"]) == 4
        assert any(p["player_name"] == "Alex Smith" for p in resyn_data["report_json"]["team_a"]["player_box_score"])

        # 5. Verify /cancel marks an active scout cancelled
        with SessionLocal() as db:
            row = db.get(OpponentScout, s2["id"])
            assert row is not None
            row.status = "watching"
            db.commit()
        cancel_res = client.post(f"/api/opponent-scouts/{s2['id']}/cancel")
        assert cancel_res.status_code == 200
        assert cancel_res.json()["status"] == "cancelled"

        # 6. Verify /video-stream HTTP Range (206) for local MP4 & 307 redirect for GCS URI
        fake_mp4 = tmp_path / "game_clip.mp4"
        fake_mp4.write_bytes(b"0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ")
        with SessionLocal() as db:
            row = db.get(OpponentScout, s1["id"])
            assert row is not None
            row.video_path = str(fake_mp4)
            db.commit()

        d1 = client.get(f"/api/opponent-scouts/{s1['id']}").json()
        assert d1["has_playable_video"] is True

        range_res = client.get(
            f"/api/opponent-scouts/{s1['id']}/video-stream",
            headers={"Range": "bytes=0-9"},
        )
        assert range_res.status_code == 206
        assert range_res.content == b"0123456789"
        assert range_res.headers["content-range"] == "bytes 0-9/36"

        with SessionLocal() as db:
            row = db.get(OpponentScout, s2["id"])
            assert row is not None
            row.video_path = ""
            row.gcs_uri = "gs://test-bucket/courtiq/sessions/scout-2/clip.mp4"
            db.commit()

        with patch(
            "app.routers.opponent_scouts.generate_signed_read_url",
            return_value="https://storage.googleapis.com/signed-clip.mp4?sig=abc",
        ):
            redir = client.get(f"/api/opponent-scouts/{s2['id']}/video-stream", follow_redirects=False)
            assert redir.status_code == 307
            assert redir.headers["location"] == "https://storage.googleapis.com/signed-clip.mp4?sig=abc"

        assert client.delete(f"/api/opponent-scouts/{s1['id']}").status_code == 204
        assert client.delete(f"/api/opponent-scouts/{s2['id']}").status_code == 204






