"""Official multi-game GameStats.csv / Google Sheets parser, validator, and trend analyzer.

Built around the team's 21-column multi-game box-score ledger:
PlayerNum,PlayerName,Minutes,Points,Fouls,FGMade,FGAttempts,ThreesMade,ThreeAttempts,
FTMade,FTAttempts,Turnovers,OffRebounds,DefRebounds,Rebounds,Assists,Steals,Blocks,
PlusMinus,Date,Opponent
"""

from __future__ import annotations

import csv
import io
from collections import defaultdict

from app.schemas import (
    FilmInvestigationLead,
    GameLedgerEntry,
    ParsedStatsLedger,
    PlayerGameStatRow,
    PlayerSeasonAverage,
    StatValidationIssue,
)

EXPECTED_COLUMNS = [
    "PlayerNum",
    "PlayerName",
    "Minutes",
    "Points",
    "Fouls",
    "FGMade",
    "FGAttempts",
    "ThreesMade",
    "ThreeAttempts",
    "FTMade",
    "FTAttempts",
    "Turnovers",
    "OffRebounds",
    "DefRebounds",
    "Rebounds",
    "Assists",
    "Steals",
    "Blocks",
    "PlusMinus",
    "Date",
    "Opponent",
]


def _safe_int(value: str, default: int = 0) -> int:
    try:
        return int(float(str(value).strip()))
    except (ValueError, TypeError):
        return default


def _pct(made: int, attempts: int) -> float | None:
    if attempts <= 0:
        return None
    return round((made / attempts) * 100.0, 1)


def _format_split(made: int, attempts: int) -> str:
    pct = _pct(made, attempts)
    return f"{made}/{attempts} ({pct:.1f}%)" if pct is not None else f"{made}/{attempts}"


def _normalize_header(name: str) -> str:
    return "".join(ch for ch in name.lstrip("\ufeff").strip().lower() if ch.isalnum() or ch == "#")


def parse_gamestats_csv(csv_text: str) -> ParsedStatsLedger:
    """Parse a multi-game GameStats CSV (or roster CSV) with defensive hygiene and flexible header aliases."""
    cleaned_text = csv_text.lstrip("\ufeff").strip()
    if not cleaned_text:
        return ParsedStatsLedger(
            total_rows=0,
            games=[],
            season_averages=[],
            roster_candidates=[],
            issues=[
                StatValidationIssue(
                    row_number=1,
                    player_name="File",
                    game_key="N/A",
                    severity="error",
                    code="EMPTY_FILE",
                    message="CSV file is empty.",
                )
            ],
        )

    # Support standard comma CSV and tab-separated exports (e.g. copy-paste from Google Sheets)
    first_line = cleaned_text.splitlines()[0]
    delimiter = "\t" if ("\t" in first_line and "," not in first_line) else ","
    reader = csv.reader(io.StringIO(cleaned_text), delimiter=delimiter)
    rows = [r for r in reader if any(cell.strip() for cell in r)]
    if not rows:
        return ParsedStatsLedger(
            total_rows=0,
            games=[],
            season_averages=[],
            roster_candidates=[],
            issues=[
                StatValidationIssue(
                    row_number=1,
                    player_name="File",
                    game_key="N/A",
                    severity="error",
                    code="EMPTY_FILE",
                    message="CSV file is empty.",
                )
            ],
        )

    header = [h.lstrip("\ufeff").strip() for h in rows[0]]
    expected_len = len(header)
    col_idx = {_normalize_header(name): idx for idx, name in enumerate(header)}

    all_issues: list[StatValidationIssue] = []
    parsed_rows: list[PlayerGameStatRow] = []

    for row_num, raw in enumerate(rows[1:], start=2):
        row_anomalies: list[str] = []
        working = [c.strip() for c in raw]

        # Defensive recovery when a manual scorebook row has an extra/missing column
        # (e.g., row 9 in sample CSV had 22 fields instead of 21)
        if len(working) != expected_len:
            date_val = working[-2] if len(working) >= 2 else ""
            opp_val = working[-1] if len(working) >= 1 else ""
            p_name = working[1] if len(working) > 1 else "Unknown"
            g_key = f"{date_val} | {opp_val}" if date_val or opp_val else "Unknown Game"
            msg = (
                f"Expected {expected_len} columns but found {len(working)}. "
                "Date/Opponent were recovered from trailing fields; please verify this player's box score."
            )
            all_issues.append(
                StatValidationIssue(
                    row_number=row_num,
                    player_name=p_name,
                    game_key=g_key,
                    severity="warning",
                    code="COLUMN_COUNT_MISMATCH",
                    message=msg,
                )
            )
            row_anomalies.append(msg)
            if len(working) > expected_len:
                # Preserve leading IDs and trailing Date/Opponent so game grouping stays intact
                working = working[: expected_len - 2] + working[-2:]
            else:
                working = working + ["0"] * (expected_len - len(working))

        def get(name: str, default: str = "0", aliases: tuple[str, ...] = ()) -> str:
            for candidate in (name, *aliases):
                idx = col_idx.get(_normalize_header(candidate))
                if idx is not None and idx < len(working):
                    return working[idx]
            return default

        p_num = get("PlayerNum", "", aliases=("Number", "Num", "Jersey", "GameJersey", "Game#", "#")).lstrip("#")
        p_name = get("PlayerName", "", aliases=("Name", "Player", "FullName")) or "Unknown"
        date_val = get("Date", "")
        opp_val = get("Opponent", "Unknown Opponent")
        game_key = f"{date_val} | {opp_val}"

        minutes = _safe_int(get("Minutes"))
        points = _safe_int(get("Points"))
        fouls = _safe_int(get("Fouls"))
        fg_made = _safe_int(get("FGMade"))
        fg_att = _safe_int(get("FGAttempts"))
        threes_made = _safe_int(get("ThreesMade"))
        three_att = _safe_int(get("ThreeAttempts"))
        ft_made = _safe_int(get("FTMade"))
        ft_att = _safe_int(get("FTAttempts"))
        turnovers = _safe_int(get("Turnovers"))
        off_reb = _safe_int(get("OffRebounds"))
        def_reb = _safe_int(get("DefRebounds"))
        rebounds = _safe_int(get("Rebounds"))
        assists = _safe_int(get("Assists"))
        steals = _safe_int(get("Steals"))
        blocks = _safe_int(get("Blocks"))
        plus_minus = _safe_int(get("PlusMinus"))

        # Math & consistency checks (flag rather than silently corrupt)
        if three_att > fg_att:
            msg = f"ThreeAttempts ({three_att}) exceeds FGAttempts ({fg_att})."
            all_issues.append(
                StatValidationIssue(
                    row_number=row_num,
                    player_name=p_name,
                    game_key=game_key,
                    severity="warning",
                    code="THREES_EXCEED_FG",
                    message=msg,
                )
            )
            row_anomalies.append(msg)

        if threes_made > fg_made:
            msg = f"ThreesMade ({threes_made}) exceeds FGMade ({fg_made})."
            all_issues.append(
                StatValidationIssue(
                    row_number=row_num,
                    player_name=p_name,
                    game_key=game_key,
                    severity="warning",
                    code="THREES_MADE_EXCEED_FG",
                    message=msg,
                )
            )
            row_anomalies.append(msg)

        if fg_made >= threes_made:
            expected_pts = 2 * (fg_made - threes_made) + 3 * threes_made + ft_made
            if expected_pts != points:
                msg = (
                    f"Reported Points ({points}) does not match shooting splits "
                    f"(2P/3P/FT implies {expected_pts} pts)."
                )
                all_issues.append(
                    StatValidationIssue(
                        row_number=row_num,
                        player_name=p_name,
                        game_key=game_key,
                        severity="warning",
                        code="POINTS_MISMATCH",
                        message=msg,
                    )
                )
                row_anomalies.append(msg)

        if off_reb + def_reb != rebounds:
            msg = f"OffReb ({off_reb}) + DefReb ({def_reb}) != Rebounds ({rebounds})."
            all_issues.append(
                StatValidationIssue(
                    row_number=row_num,
                    player_name=p_name,
                    game_key=game_key,
                    severity="warning",
                    code="REBOUND_MISMATCH",
                    message=msg,
                )
            )
            row_anomalies.append(msg)

        parsed_rows.append(
            PlayerGameStatRow(
                player_num=p_num,
                player_name=p_name,
                minutes=minutes,
                points=points,
                fouls=fouls,
                fg_made=fg_made,
                fg_attempts=fg_att,
                threes_made=threes_made,
                three_attempts=three_att,
                ft_made=ft_made,
                ft_attempts=ft_att,
                turnovers=turnovers,
                off_rebounds=off_reb,
                def_rebounds=def_reb,
                rebounds=rebounds,
                assists=assists,
                steals=steals,
                blocks=blocks,
                plus_minus=plus_minus,
                date=date_val,
                opponent=opp_val,
                raw_row_number=row_num,
                has_anomaly=bool(row_anomalies),
                anomaly_notes=row_anomalies,
            )
        )

    # Group by (Date, Opponent)
    games_map: dict[str, list[PlayerGameStatRow]] = defaultdict(list)
    for r in parsed_rows:
        games_map[f"{r.date} | {r.opponent}"].append(r)

    games: list[GameLedgerEntry] = []
    for g_key, g_rows in sorted(games_map.items(), key=lambda kv: kv[1][0].date, reverse=True):
        date_val = g_rows[0].date
        opp_val = g_rows[0].opponent
        t_pts = sum(r.points for r in g_rows)
        t_fgm = sum(r.fg_made for r in g_rows)
        t_fga = sum(r.fg_attempts for r in g_rows)
        t_3pm = sum(r.threes_made for r in g_rows)
        t_3pa = sum(r.three_attempts for r in g_rows)
        t_ftm = sum(r.ft_made for r in g_rows)
        t_fta = sum(r.ft_attempts for r in g_rows)
        t_reb = sum(r.rebounds for r in g_rows)
        t_oreb = sum(r.off_rebounds for r in g_rows)
        t_to = sum(r.turnovers for r in g_rows)
        t_ast = sum(r.assists for r in g_rows)
        t_stl = sum(r.steals for r in g_rows)
        t_blk = sum(r.blocks for r in g_rows)
        t_pf = sum(r.fouls for r in g_rows)

        leads = _build_investigation_leads(g_rows)
        g_issues = [i for i in all_issues if i.game_key == g_key]

        games.append(
            GameLedgerEntry(
                game_key=g_key,
                date=date_val,
                opponent=opp_val,
                player_count=len(g_rows),
                team_points=t_pts,
                team_fg=_format_split(t_fgm, t_fga),
                team_threes=_format_split(t_3pm, t_3pa),
                team_ft=_format_split(t_ftm, t_fta),
                team_rebounds=t_reb,
                team_off_rebounds=t_oreb,
                team_turnovers=t_to,
                team_assists=t_ast,
                team_steals=t_stl,
                team_blocks=t_blk,
                team_fouls=t_pf,
                players=g_rows,
                investigation_leads=leads,
                issues=g_issues,
            )
        )

    # Compute season averages & unique roster candidates
    player_groups: dict[str, list[PlayerGameStatRow]] = defaultdict(list)
    for r in parsed_rows:
        player_groups[f"{r.player_num}::{r.player_name}"].append(r)

    season_averages: list[PlayerSeasonAverage] = []
    roster_candidates: list[dict[str, str]] = []
    for key, p_rows in sorted(
        player_groups.items(),
        key=lambda kv: _safe_int(kv[1][0].player_num, 999),
    ):
        gp = len(p_rows)
        sample = p_rows[0]
        roster_candidates.append(
            {
                "game_jersey": sample.player_num,
                "full_name": sample.player_name,
            }
        )
        fgm = sum(r.fg_made for r in p_rows)
        fga = sum(r.fg_attempts for r in p_rows)
        tpm = sum(r.threes_made for r in p_rows)
        tpa = sum(r.three_attempts for r in p_rows)
        ftm = sum(r.ft_made for r in p_rows)
        fta = sum(r.ft_attempts for r in p_rows)

        season_averages.append(
            PlayerSeasonAverage(
                player_num=sample.player_num,
                player_name=sample.player_name,
                games_played=gp,
                ppg=round(sum(r.points for r in p_rows) / gp, 1),
                rpg=round(sum(r.rebounds for r in p_rows) / gp, 1),
                apg=round(sum(r.assists for r in p_rows) / gp, 1),
                topg=round(sum(r.turnovers for r in p_rows) / gp, 1),
                spg=round(sum(r.steals for r in p_rows) / gp, 1),
                bpg=round(sum(r.blocks for r in p_rows) / gp, 1),
                fpg=round(sum(r.fouls for r in p_rows) / gp, 1),
                fg_pct=_pct(fgm, fga),
                three_pct=_pct(tpm, tpa),
                ft_pct=_pct(ftm, fta),
                avg_plus_minus=round(sum(r.plus_minus for r in p_rows) / gp, 1),
            )
        )

    return ParsedStatsLedger(
        total_rows=len(parsed_rows),
        games=games,
        season_averages=season_averages,
        roster_candidates=roster_candidates,
        issues=all_issues,
    )


def _build_investigation_leads(rows: list[PlayerGameStatRow]) -> list[FilmInvestigationLead]:
    """Generate targeted coaching leads from official stats so Stage 1 Watchers know what to inspect."""
    leads: list[FilmInvestigationLead] = []
    for r in rows:
        if r.turnovers >= 3:
            leads.append(
                FilmInvestigationLead(
                    player_num=r.player_num,
                    player_name=r.player_name,
                    focus_area="Ball Security & Decision-Making",
                    reason=f"{r.turnovers} turnovers — inspect pressure handling, passing reads, and live-ball giveaways.",
                )
            )
        if r.fouls >= 3:
            leads.append(
                FilmInvestigationLead(
                    player_num=r.player_num,
                    player_name=r.player_name,
                    focus_area="Defensive Discipline / Foul Trouble",
                    reason=f"{r.fouls} fouls — check reaching, late rotations, and closeout balance.",
                )
            )
        if r.fg_attempts >= 6 and r.fg_made / max(r.fg_attempts, 1) <= 0.25:
            leads.append(
                FilmInvestigationLead(
                    player_num=r.player_num,
                    player_name=r.player_name,
                    focus_area="Shot Selection & Rhythm",
                    reason=f"{r.fg_made}/{r.fg_attempts} FG — evaluate contested vs. open looks and rushing off the catch.",
                )
            )
        if r.off_rebounds >= 3:
            leads.append(
                FilmInvestigationLead(
                    player_num=r.player_num,
                    player_name=r.player_name,
                    focus_area="Offensive Glass & Hustle",
                    reason=f"{r.off_rebounds} offensive rebounds — highlight motor and positioning on the glass.",
                )
            )
        if r.steals >= 2 or r.blocks >= 2:
            leads.append(
                FilmInvestigationLead(
                    player_num=r.player_num,
                    player_name=r.player_name,
                    focus_area="Defensive Playmaking",
                    reason=f"{r.steals} steals, {r.blocks} blocks — capture anticipation and rim protection clips.",
                )
            )
    return leads[:14]
