"""Unit tests for GameStats.csv multi-game parser & anomaly validator."""

from pathlib import Path

from app.services.gamestats_parser import parse_gamestats_csv

SAMPLE_CSV_PATH = Path(__file__).parent / "fixtures" / "sample_gamestats.csv"


def test_parse_real_gamestats_csv():
    csv_text = SAMPLE_CSV_PATH.read_text(encoding="utf-8")
    ledger = parse_gamestats_csv(csv_text)

    assert ledger.total_rows == 44
    assert len(ledger.games) == 4

    opponents = {g.opponent for g in ledger.games}
    assert opponents == {
        "Northview Academy",
        "Westside Eagles",
        "Oakridge Prep",
        "Central Panthers",
    }

    # All 12 varsity players extracted as roster candidates (including UTF-8 BOM header handling)
    names = {c["full_name"]: c["game_jersey"] for c in ledger.roster_candidates}
    assert names["Chase Miller"] == "24"
    assert names["Jordan Ellis"] == "2"
    assert len(names) == 12

    # Specific data hygiene issues must be flagged cleanly
    issue_codes = {(i.row_number, i.code) for i in ledger.issues}
    assert (9, "COLUMN_COUNT_MISMATCH") in issue_codes
    assert (19, "THREES_EXCEED_FG") in issue_codes
    assert (19, "POINTS_MISMATCH") in issue_codes
    assert (20, "THREES_EXCEED_FG") in issue_codes

    # Verify Chase's season averages across all 4 games (7 + 4 + 2 + 6 = 19 / 4 = 4.8 PPG)
    chase_avg = next(a for a in ledger.season_averages if a.player_name == "Chase Miller")
    assert chase_avg.games_played == 4
    assert chase_avg.ppg == 4.8

    # Verify Film Investigation Leads are generated for high-turnover / foul trouble games
    nv_game = next(g for g in ledger.games if g.opponent == "Northview Academy")
    assert len(nv_game.investigation_leads) > 0
    assert any(l.player_name == "Alex Carter" and "Ball Security" in l.focus_area for l in nv_game.investigation_leads)
