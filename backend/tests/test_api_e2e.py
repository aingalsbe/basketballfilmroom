"""End-to-end FastAPI API integration test using the portable sample_gamestats.csv fixture."""

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.db import init_db
from app.main import app

SAMPLE_CSV_PATH = Path(__file__).parent / "fixtures" / "sample_gamestats.csv"


def test_full_coach_workflow_e2e():
    init_db()
    with TestClient(app) as client:
        assert client.get("/api/health").status_code == 200
        drills = client.get("/api/drills").json()
        assert len(drills) >= 6
        assert any(d["segment_type"] == "scrimmage" for d in drills)

        cfg = client.get("/api/settings").json()
        assert cfg["drive_root_folder"] == "Basketball"
        assert cfg["drive_game_folder"] == "Game Film Reports"
        assert cfg["drive_practice_folder"] == "Practice Film Reports"

        csv_bytes = SAMPLE_CSV_PATH.read_bytes()
        imp = client.post("/api/roster/import-csv", files={"file": ("sample_gamestats.csv", csv_bytes, "text/csv")})
        assert imp.status_code == 200
        roster = client.get("/api/roster").json()
        chase = next(p for p in roster if p["full_name"] == "Chase Miller")
        assert chase["game_jersey"] == "24"

        upd = client.patch(f"/api/roster/{chase['id']}", json={"practice_jersey": "45"})
        assert upd.status_code == 200
        assert upd.json()["practice_jersey"] == "45"

        prac_resp = client.post(
            "/api/sessions",
            json={
                "session_type": "practice",
                "title": "Wednesday Defensive Focus",
                "session_date": "2026-02-18",
                "opponent": "",
                "coach_email": "coach@example.com",
                "segments": [
                    {
                        "start_ts": "01:30",
                        "end_ts": "15:30",
                        "segment_type": "drill",
                        "drill_name": "Baseline Help & Recover",
                        "prompt": "Grade help-side tag on baseline drive, loud talk, and closeout under control.",
                        "court_zone": "left_half",
                        "save_to_library": True,
                        "drill_category": "Defense",
                    },
                    {
                        "start_ts": "16:00",
                        "end_ts": "30:00",
                        "segment_type": "scrimmage",
                        "drill_name": "Scrimmage (Game Simulation)",
                        "prompt": "Full-court game simulation: evaluate spacing, transition defense, and box-outs.",
                        "court_zone": "full",
                        "save_to_library": False,
                        "drill_category": "Scrimmage",
                    },
                ],
                "official_stats": None,
            },
        )
        assert prac_resp.status_code == 201
        prac_id = prac_resp.json()["id"]

        drills_after = client.get("/api/drills").json()
        assert any(d["name"] == "Baseline Help & Recover" for d in drills_after)

        run_resp = client.post(f"/api/sessions/{prac_id}/run")
        assert run_resp.status_code == 200
        detail = client.get(f"/api/sessions/{prac_id}").json()
        assert detail["status"] == "ready"
        assert detail["team_summary_json"]["overall_team_grade"] != ""
        chase_card = next(c for c in detail["report_cards"] if c["player_name"] == "Chase Miller")
        assert chase_card["jersey_number"] == "45"

        note_resp = client.patch(
            f"/api/sessions/{prac_id}/reports/{chase_card['id']}",
            json={"coach_notes": "Loved your defensive voice in the 01:30-15:30 block, Chase!"},
        )
        assert note_resp.status_code == 200
        pub_resp = client.post(f"/api/sessions/{prac_id}/publish-drive?send_email=true")
        assert pub_resp.status_code == 200
        assert pub_resp.json()["drive"]["target_path"].startswith("Basketball/Practice Film Reports/")
        assert "Coach" in pub_resp.json()["email"]["html_preview"]

        # Cleanup created test records
        client.delete(f"/api/sessions/{prac_id}")
        custom_drill = next(d for d in drills_after if d["name"] == "Baseline Help & Recover")
        client.delete(f"/api/drills/{custom_drill['id']}")


@pytest.mark.ffmpeg
def test_chunked_binary_video_upload_and_delete(tmp_path: Path):
    import subprocess

    sample_mp4 = tmp_path / "chunk_test.mp4"
    res = subprocess.run(
        [
            "ffmpeg", "-y",
            "-f", "lavfi", "-i", "testsrc=duration=2:size=320x240:rate=10",
            "-c:v", "libx264", "-pix_fmt", "yuv420p",
            str(sample_mp4),
        ],
        capture_output=True,
        text=True,
    )
    assert res.returncode == 0
    raw_bytes = sample_mp4.read_bytes()
    mid = len(raw_bytes) // 2

    init_db()
    with TestClient(app) as client:
        s_resp = client.post(
            "/api/sessions",
            json={
                "session_type": "practice",
                "title": "Chunk Upload Smoke Test",
                "session_date": "2026-02-20",
                "opponent": "",
                "coach_email": "coach@example.com",
                "segments": [],
                "official_stats": None,
            },
        )
        assert s_resp.status_code == 201
        sid = s_resp.json()["id"]

        # Upload in two raw binary chunks + idempotent retry of chunk 1
        r0 = client.post(
            f"/api/sessions/{sid}/upload-chunk?filename=Nov_20_2026.mp4&chunk_index=0&offset=0",
            content=raw_bytes[:mid],
            headers={"Content-Type": "application/octet-stream"},
        )
        assert r0.status_code == 200
        for _ in range(2):
            r1 = client.post(
                f"/api/sessions/{sid}/upload-chunk?filename=Nov_20_2026.mp4&chunk_index=1&offset={mid}",
                content=raw_bytes[mid:],
                headers={"Content-Type": "application/octet-stream"},
            )
            assert r1.status_code == 200

        done = client.post(f"/api/sessions/{sid}/upload-complete?filename=Nov_20_2026.mp4")
        assert done.status_code == 200
        assert done.json()["video_filename"] == "Nov_20_2026.mp4"
        assert done.json()["duration_sec"] >= 1.5

        # Delete source MP4 and verify metadata cleared
        del_v = client.delete(f"/api/sessions/{sid}/video")
        assert del_v.status_code == 200
        assert del_v.json()["video_filename"] == ""

        client.delete(f"/api/sessions/{sid}")
