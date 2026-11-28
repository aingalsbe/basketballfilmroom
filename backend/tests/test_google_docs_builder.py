"""Tests for Google Drive folder routing (Game Film Reports vs Practice Film Reports) and Docs API payload."""

from pathlib import Path

from app.services.google_workspace import (
    GoogleWorkspacePublisher,
    build_player_report_doc_requests,
    build_team_summary_doc_requests,
    resolve_drive_destination,
    resolve_session_folder_name,
)


def test_drive_folder_routing_matches_basketball_structure():
    assert resolve_drive_destination("game") == ["Basketball", "Game Film Reports"]
    assert resolve_drive_destination("practice") == ["Basketball", "Practice Film Reports"]

    assert (
        resolve_session_folder_name("game", "2026-02-13", "Varsity Game", "Northview Academy")
        == "2026-02-13 - Game vs Northview Academy"
    )
    assert (
        resolve_session_folder_name("practice", "2026-02-14", "Saturday Practice", "")
        == "2026-02-14 - Saturday Practice"
    )


def test_google_docs_requests_include_coach_notes_box_and_timestamps():
    report = {
        "player_name": "Chase Miller",
        "jersey_number": "45",
        "overall_grade": "B+",
        "headline": "High-energy closeouts and loud defensive talk.",
        "category_grades": [{"category": "Defense", "grade": "A-", "rationale": "Consistent help-side positioning."}],
        "strengths": [{"timestamp": "04:12", "segment": "Shell Drill", "note": "Loud help call on baseline drive."}],
        "growth_areas": [{"timestamp": "11:05", "segment": "Shell Drill", "note": "Late boxing out weak-side cutter."}],
        "stat_summary": {"Verified Reps Logged": 10},
        "next_step_focus": "Seal shooter on every shot.",
    }
    text, requests = build_player_report_doc_requests(
        team_name="Varsity Basketball",
        session_title="Tuesday Practice",
        session_date="2026-02-14",
        session_type="practice",
        report=report,
        coach_notes="Great leadership today Chase!",
    )
    assert "#45 Chase Miller" in text
    assert "Great leadership today Chase!" in text
    assert "[04:12]" in text
    # Verify shaded Coach's Notes paragraph style request is emitted
    assert any(
        "updateParagraphStyle" in r and "shading" in r["updateParagraphStyle"].get("fields", "")
        for r in requests
    )


def test_offline_mirror_export_uses_exact_folder_hierarchy(tmp_path: Path):
    pub = GoogleWorkspacePublisher(token_file=str(tmp_path / "nonexistent_token.json"))
    res = pub.publish_session_packet(
        team_name="Varsity Basketball",
        session_type="game",
        session_date="2026-02-13",
        session_title="Game vs Northview Academy",
        opponent="Northview Academy",
        team_summary={"overall_team_grade": "C+", "executive_summary": "Hard-fought game."},
        player_cards=[
            {
                "id": "rc-1",
                "player_name": "Chase Miller",
                "jersey_number": "24",
                "report_json": {"player_name": "Chase Miller", "jersey_number": "24", "overall_grade": "B"},
                "coach_notes": "",
            }
        ],
        local_export_dir=tmp_path / "exports",
    )
    assert res["published_to_drive"] is False
    assert res["target_path"] == "Basketball/Game Film Reports/2026-02-13 - Game vs Northview Academy"
    summary_file = tmp_path / "exports" / "Basketball" / "Game Film Reports" / "2026-02-13 - Game vs Northview Academy" / "00 - Head Coach Team Summary.txt"
    player_file = tmp_path / "exports" / "Basketball" / "Game Film Reports" / "2026-02-13 - Game vs Northview Academy" / "#24 Chase Miller - Report Card.txt"
    assert summary_file.exists()
    assert player_file.exists()
