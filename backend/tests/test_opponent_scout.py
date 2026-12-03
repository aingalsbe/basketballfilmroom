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
    def _assert_no_empty_obj(node, path="root"):
        if isinstance(node, dict):
            if node.get("type") == "object" and not node.get("properties"):
                raise AssertionError(f"Empty object schema at {path}: {node}")
            for k, v in node.items():
                _assert_no_empty_obj(v, f"{path}.{k}")
        elif isinstance(node, list):
            for idx, item in enumerate(node):
                _assert_no_empty_obj(item, f"{path}[{idx}]")

    for schema_cls in (OpponentWatcherWindowOutput, OpponentScoutingBriefOutput):
        _assert_no_empty_obj(schema_cls.model_json_schema(), schema_cls.__name__)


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
