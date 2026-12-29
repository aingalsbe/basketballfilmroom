"""Opponent Scout Exporters: Box Score CSV, Play-by-Play CSV, and Google Docs report builders."""

from __future__ import annotations

import csv
import io

from app.services.media_prep import format_seconds_to_ts, parse_timestamp_to_seconds
from app.services.opponent_scout_profiles import normalize_jersey_number, parse_opponent_roster_text

_PLAY_BY_PLAY_EVENT_LABELS: dict[str, str] = {
    "two_pt_make": "2PT Made",
    "two_pt_miss": "2PT Missed",
    "three_pt_make": "3PT Made",
    "three_pt_miss": "3PT Missed",
    "ft_make": "Free Throw Made",
    "ft_miss": "Free Throw Missed",
    "offensive_rebound": "Offensive Rebound",
    "defensive_rebound": "Defensive Rebound",
    "turnover": "Turnover",
    "steal": "Steal",
    "assist": "Assist",
}

_PLAY_BY_PLAY_POINTS: dict[str, int] = {
    "two_pt_make": 2,
    "three_pt_make": 3,
    "ft_make": 1,
}


def _fmt_pct(val) -> str:
    if isinstance(val, (int, float)):
        return f"{val:.1f}%"
    try:
        if val is not None and str(val).strip() != "":
            return f"{float(val):.1f}%"
    except (TypeError, ValueError):
        pass
    return "N/A"


def _fmt_player(jersey: str, player_name: str = "") -> str:
    j = f"#{jersey}" if jersey else "#?"
    name = (player_name or "").strip()
    return f"{j} {name}" if name else j


def build_opponent_scout_csv(title: str, game_date: str, report: dict) -> str:
    """Export General Team Stats, Four Factors, Quarter Scores, Player Box Score, and enabled focus sections into CSV."""
    buf = io.StringIO()
    writer = csv.writer(buf)
    team_a = report.get("team_a") or {}
    team_b = report.get("team_b") or {}
    quarter_scores = report.get("quarter_scores") or []
    brief = report.get("scouting_brief") or {}
    sb = report.get("scoreboard_verification") or {}
    selected_keys = set(report.get("selected_focus_keys") or ["three_pt_shooters"])

    writer.writerow(["Opponent Scout Report", title, game_date])
    if sb.get("summary"):
        writer.writerow(["Scoreboard Verification", sb.get("status", ""), sb.get("summary", "")])
    writer.writerow([])
    writer.writerow(
        [
            "Team",
            "Jersey Color",
            "PTS",
            "2PM",
            "2PA",
            "2PT%",
            "3PM",
            "3PA",
            "3PT%",
            "FTM",
            "FTA",
            "FT%",
            "Total REB",
            "OFF REB",
            "DEF REB",
            "TOV",
            "STL",
            "AST",
            "eFG%",
            "TS%",
            "3PAr",
            "FTr",
            "OREB%",
            "TOV%",
            "AST%",
            "Est. Poss",
            "PPP",
            "Rim/Paint",
            "Mid-Range",
            "Trans PTS",
            "2nd Chance PTS",
            "BLOB/SLOB PTS",
        ]
    )
    for t in (team_a, team_b):
        pts = t.get("points")
        if pts is None:
            pts = int(t.get("two_pt_made", 0)) * 2 + int(t.get("three_pt_made", 0)) * 3 + int(t.get("ft_made", 0))
        rim_str = (
            f"{t.get('rim_paint_made', 0)}/{t.get('rim_paint_attempted', 0)} ({_fmt_pct(t.get('rim_paint_pct'))})"
            if int(t.get("rim_paint_attempted") or 0) > 0
            else "N/A"
        )
        mid_str = (
            f"{t.get('mid_range_made', 0)}/{t.get('mid_range_attempted', 0)} ({_fmt_pct(t.get('mid_range_pct'))})"
            if int(t.get("mid_range_attempted") or 0) > 0
            else "N/A"
        )
        writer.writerow(
            [
                t.get("team_name", ""),
                t.get("jersey_color", ""),
                pts,
                t.get("two_pt_made", 0),
                t.get("two_pt_attempted", 0),
                _fmt_pct(t.get("two_pt_pct")),
                t.get("three_pt_made", 0),
                t.get("three_pt_attempted", 0),
                _fmt_pct(t.get("three_pt_pct")),
                t.get("ft_made", 0),
                t.get("ft_attempted", 0),
                _fmt_pct(t.get("ft_pct")),
                t.get("total_rebounds", 0),
                t.get("offensive_rebounds", 0),
                t.get("defensive_rebounds", 0),
                t.get("turnovers", 0),
                t.get("steals", 0),
                t.get("assists", 0),
                _fmt_pct(t.get("efg_pct")),
                _fmt_pct(t.get("ts_pct")),
                _fmt_pct(t.get("three_pt_rate")),
                _fmt_pct(t.get("ft_rate")),
                _fmt_pct(t.get("oreb_pct")),
                _fmt_pct(t.get("tov_pct")),
                _fmt_pct(t.get("ast_pct")),
                t.get("est_possessions", 0),
                f"{t['ppp']:.2f}" if isinstance(t.get("ppp"), (int, float)) else "N/A",
                rim_str,
                mid_str,
                t.get("transition_points", 0),
                t.get("second_chance_points", 0),
                t.get("blob_slob_points", 0),
            ]
        )

    if quarter_scores:
        writer.writerow([])
        writer.writerow(["Quarter-by-Quarter Scoring"])
        writer.writerow(["Team"] + [str(q.get("period", "")) for q in quarter_scores] + ["Total"])
        writer.writerow(
            [team_a.get("team_name", "Team A")]
            + [int(q.get("team_a_points") or 0) for q in quarter_scores]
            + [sum(int(q.get("team_a_points") or 0) for q in quarter_scores)]
        )
        writer.writerow(
            [team_b.get("team_name", "Team B")]
            + [int(q.get("team_b_points") or 0) for q in quarter_scores]
            + [sum(int(q.get("team_b_points") or 0) for q in quarter_scores)]
        )

    has_player_box = any((t.get("player_box_score") or []) for t in (team_a, team_b))
    if has_player_box:
        writer.writerow([])
        writer.writerow(["Individual Player Box Score"])
        writer.writerow(
            [
                "Team",
                "Jersey #",
                "Player Name",
                "Pos",
                "PTS",
                "FG",
                "FG%",
                "2PT",
                "3PT",
                "3PT%",
                "FT",
                "eFG%",
                "REB",
                "OREB",
                "DREB",
                "AST",
                "STL",
                "TOV",
            ]
        )
        for t in (team_a, team_b):
            for p in t.get("player_box_score") or []:
                writer.writerow(
                    [
                        t.get("team_name", ""),
                        f"#{p.get('jersey_number', '')}",
                        p.get("player_name", ""),
                        p.get("position", ""),
                        p.get("points", 0),
                        f"{p.get('fg_made', 0)}/{p.get('fg_attempted', 0)}",
                        _fmt_pct(p.get("fg_pct")),
                        f"{p.get('two_pt_made', 0)}/{p.get('two_pt_attempted', 0)}",
                        f"{p.get('three_pt_made', 0)}/{p.get('three_pt_attempted', 0)}",
                        _fmt_pct(p.get("three_pt_pct")),
                        f"{p.get('ft_made', 0)}/{p.get('ft_attempted', 0)}",
                        _fmt_pct(p.get("efg_pct")),
                        p.get("total_rebounds", 0),
                        p.get("offensive_rebounds", 0),
                        p.get("defensive_rebounds", 0),
                        p.get("assists", 0),
                        p.get("steals", 0),
                        p.get("turnovers", 0),
                    ]
                )

    if "three_pt_shooters" in selected_keys:
        writer.writerow([])
        writer.writerow(["3-Point Shooters (At Least 1 Made 3PT)"])
        writer.writerow(["Team", "Jersey #", "Player Name", "3PM", "3PA", "3PT%", "Make Timestamps", "Miss Timestamps"])
        for t in (team_a, team_b):
            for sh in t.get("three_pt_shooters") or []:
                writer.writerow(
                    [
                        t.get("team_name", ""),
                        f"#{sh.get('jersey_number', '')}",
                        sh.get("player_name", ""),
                        sh.get("three_pt_made", 0),
                        sh.get("three_pt_attempted", 0),
                        _fmt_pct(sh.get("three_pt_pct")),
                        ", ".join(sh.get("made_timestamps") or []),
                        ", ".join(sh.get("miss_timestamps") or []),
                    ]
                )

    if "top_scorers" in selected_keys:
        writer.writerow([])
        writer.writerow(["Top 2 Scorers"])
        writer.writerow(["Team", "Jersey #", "Player Name", "PTS", "2PT", "3PT", "FT", "Scoring Timestamps"])
        for t in (team_a, team_b):
            for sc in t.get("top_scorers") or []:
                writer.writerow(
                    [
                        t.get("team_name", ""),
                        f"#{sc.get('jersey_number', '')}",
                        sc.get("player_name", ""),
                        sc.get("points", 0),
                        f"{sc.get('two_pt_made', 0)}/{sc.get('two_pt_attempted', 0)}",
                        f"{sc.get('three_pt_made', 0)}/{sc.get('three_pt_attempted', 0)}",
                        f"{sc.get('ft_made', 0)}/{sc.get('ft_attempted', 0)}",
                        ", ".join(sc.get("scoring_timestamps") or []),
                    ]
                )

    if "defenses_run" in selected_keys:
        writer.writerow([])
        writer.writerow(["Defenses Run"])
        writer.writerow(["Team", "Scheme", "Occurrences", "Est. Share %", "Notes", "Timestamps"])
        for t in (team_a, team_b):
            for df in t.get("defenses_run") or []:
                writer.writerow(
                    [
                        t.get("team_name", ""),
                        df.get("scheme_name", ""),
                        df.get("occurrences", 0),
                        _fmt_pct(df.get("estimated_share_pct")),
                        " | ".join(df.get("notes") or []),
                        ", ".join(df.get("timestamps") or []),
                    ]
                )

    if "top_rebounders" in selected_keys:
        writer.writerow([])
        writer.writerow(["Top Rebounders"])
        writer.writerow(["Team", "Jersey #", "Player Name", "Total REB", "OFF REB", "DEF REB", "Timestamps"])
        for t in (team_a, team_b):
            for rb in t.get("top_rebounders") or []:
                writer.writerow(
                    [
                        t.get("team_name", ""),
                        f"#{rb.get('jersey_number', '')}",
                        rb.get("player_name", ""),
                        rb.get("total_rebounds", 0),
                        rb.get("offensive_rebounds", 0),
                        rb.get("defensive_rebounds", 0),
                        ", ".join(rb.get("rebound_timestamps") or []),
                    ]
                )

    findings = brief.get("focus_findings") or []
    if findings:
        writer.writerow([])
        writer.writerow(["Additional & Custom Focus Findings"])
        writer.writerow(["Focus", "Summary", f"{team_a.get('team_name', 'Team A')} Notes", f"{team_b.get('team_name', 'Team B')} Notes"])
        for f in findings:
            writer.writerow(
                [
                    f.get("focus_title", ""),
                    f.get("summary", ""),
                    " | ".join(f.get("team_a_notes") or []),
                    " | ".join(f.get("team_b_notes") or []),
                ]
            )

    return buf.getvalue()


def build_opponent_scout_play_by_play_csv(
    title: str,
    game_date: str,
    team_a_name: str,
    team_b_name: str,
    events: list[dict],
    team_a_roster_text: str = "",
    team_b_roster_text: str = "",
) -> str:
    """Export the chronological charted Play-by-Play log with running score and tactical tags as a standalone CSV."""
    buf = io.StringIO()
    writer = csv.writer(buf)

    name_a = (team_a_name or "Team A").strip() or "Team A"
    name_b = (team_b_name or "Team B").strip() or "Team B"
    roster_a = parse_opponent_roster_text(team_a_roster_text)
    roster_b = parse_opponent_roster_text(team_b_roster_text)

    def _event_sort_key(item: tuple[int, dict]) -> tuple[float, int]:
        idx, ev = item
        sec = ev.get("timestamp_sec")
        if isinstance(sec, (int, float)) and sec > 0:
            return float(sec), idx
        ts = str(ev.get("timestamp") or "").strip()
        if ts:
            try:
                return parse_timestamp_to_seconds(ts), idx
            except ValueError:
                pass
        return float(sec or 0.0), idx

    ordered = [ev for _, ev in sorted(enumerate(events or []), key=_event_sort_key)]

    writer.writerow(["Opponent Scout Play-by-Play", title, game_date])
    writer.writerow([])
    writer.writerow(
        [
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
            f"{name_a} Score",
            f"{name_b} Score",
            "Confidence",
            "Description",
            "Player Name",
            "Period",
            "Shot Zone",
            "Play Context",
        ]
    )

    score_a = 0
    score_b = 0
    for play_num, ev in enumerate(ordered, start=1):
        side = str(ev.get("team") or "").strip()
        team_label = name_a if side == "team_a" else (name_b if side == "team_b" else side)
        ev_code = str(ev.get("event_type") or "").strip()
        ev_label = _PLAY_BY_PLAY_EVENT_LABELS.get(ev_code, ev_code.replace("_", " ").title())
        pts = _PLAY_BY_PLAY_POINTS.get(ev_code, 0)
        if side == "team_a":
            score_a += pts
        elif side == "team_b":
            score_b += pts

        raw_sec = ev.get("timestamp_sec")
        if isinstance(raw_sec, (int, float)):
            sec_val = round(float(raw_sec), 1)
        else:
            try:
                sec_val = round(parse_timestamp_to_seconds(str(ev.get("timestamp") or "0:00")), 1)
            except ValueError:
                sec_val = 0.0

        raw_jersey = str(ev.get("player_jersey") or "").strip()
        norm_j = normalize_jersey_number(raw_jersey)
        jersey_fmt = f"#{norm_j}" if norm_j else (f"#{raw_jersey}" if raw_jersey and not raw_jersey.startswith("#") else raw_jersey)
        roster_map = roster_a if side == "team_a" else (roster_b if side == "team_b" else {})
        player_name = roster_map.get(norm_j, {}).get("name", "") if norm_j else ""

        writer.writerow(
            [
                play_num,
                str(ev.get("timestamp") or format_seconds_to_ts(sec_val)),
                sec_val,
                team_label,
                side,
                jersey_fmt,
                str(ev.get("jersey_color_seen") or ""),
                ev_label,
                ev_code,
                pts,
                score_a,
                score_b,
                str(ev.get("confidence") or ""),
                str(ev.get("description") or ""),
                player_name,
                str(ev.get("period") or ""),
                str(ev.get("shot_zone") or ""),
                str(ev.get("play_context") or ""),
            ]
        )

    return buf.getvalue()


def build_opponent_scout_doc_requests(
    team_name: str,
    title: str,
    game_date: str,
    hudl_url: str,
    report: dict,
) -> tuple[str, list[dict]]:
    """Build Google Docs API batchUpdate requests + plain-text mirror for an Opponent Scout Report."""
    from app.services.google_workspace import _compile_docs_requests

    team_a = report.get("team_a") or {}
    team_b = report.get("team_b") or {}
    quarter_scores = report.get("quarter_scores") or []
    brief = report.get("scouting_brief") or {}
    sb = report.get("scoreboard_verification") or {}
    selected_keys = set(report.get("selected_focus_keys") or ["three_pt_shooters"])
    selected_labels = report.get("selected_focus_labels") or []

    def _fmt_split(m, a, pct) -> str:
        return f"{int(m or 0)}/{int(a or 0)} ({_fmt_pct(pct)})"

    lines: list[tuple[str, str]] = [
        (f"Opponent Scout Report — {title}\n", "HEADING_1"),
        (f"{team_name}  |  Game Date: {game_date or 'N/A'}\n", "SUBTITLE"),
    ]
    if sb.get("summary"):
        lines.append((f"Scoreboard Verification: {sb['summary']}\n", "NORMAL_TEXT"))
    if selected_labels:
        lines.append((f"Selected Focuses: General Stats, {', '.join(str(lbl) for lbl in selected_labels)}\n", "NORMAL_TEXT"))
    if hudl_url:
        lines.append((f"Source Film: {hudl_url}\n", "NORMAL_TEXT"))

    if brief.get("executive_summary"):
        lines.append(("SCOUTING SUMMARY\n", "HEADING_2"))
        lines.append((f"{brief['executive_summary']}\n", "NORMAL_TEXT"))

    if quarter_scores:
        q_header = "  |  ".join(str(q.get("period", "")) for q in quarter_scores)
        q_a = "  |  ".join(str(int(q.get("team_a_points") or 0)) for q in quarter_scores)
        q_b = "  |  ".join(str(int(q.get("team_b_points") or 0)) for q in quarter_scores)
        lines.append(("QUARTER-BY-QUARTER SCORING\n", "HEADING_2"))
        lines.append((f"Periods: {q_header}\n", "NORMAL_TEXT"))
        lines.append((f"{team_a.get('team_name') or 'Team A'}: {q_a}\n", "NORMAL_TEXT"))
        lines.append((f"{team_b.get('team_name') or 'Team B'}: {q_b}\n", "NORMAL_TEXT"))

    lines.append(("GENERAL TEAM STATS COMPARISON\n", "HEADING_2"))
    for t in (team_a, team_b):
        color_tag = f" ({t.get('jersey_color')})" if t.get("jersey_color") else ""
        pts = t.get("points")
        if pts is None:
            pts = int(t.get("two_pt_made") or 0) * 2 + int(t.get("three_pt_made") or 0) * 3 + int(t.get("ft_made") or 0)
        lines.append((f"{t.get('team_name') or 'Team'}{color_tag} — {int(pts or 0)} PTS\n", "HEADING_3"))
        lines.append(
            (
                f"2PT: {_fmt_split(t.get('two_pt_made'), t.get('two_pt_attempted'), t.get('two_pt_pct'))}  |  "
                f"3PT: {_fmt_split(t.get('three_pt_made'), t.get('three_pt_attempted'), t.get('three_pt_pct'))}  |  "
                f"FT: {_fmt_split(t.get('ft_made'), t.get('ft_attempted'), t.get('ft_pct'))}\n",
                "NORMAL_TEXT",
            )
        )
        lines.append(
            (
                f"Rebounds: {int(t.get('total_rebounds') or 0)} (OREB: {int(t.get('offensive_rebounds') or 0)}, DREB: {int(t.get('defensive_rebounds') or 0)})  |  "
                f"AST: {int(t.get('assists') or 0)}  |  STL: {int(t.get('steals') or 0)}  |  TOV: {int(t.get('turnovers') or 0)}\n",
                "NORMAL_TEXT",
            )
        )
        ppp_str = f"{t['ppp']:.2f}" if isinstance(t.get("ppp"), (int, float)) else "N/A"
        lines.append(
            (
                f"Four Factors: eFG% {_fmt_pct(t.get('efg_pct'))}  |  TS% {_fmt_pct(t.get('ts_pct'))}  |  "
                f"OREB% {_fmt_pct(t.get('oreb_pct'))}  |  TOV% {_fmt_pct(t.get('tov_pct'))}  |  "
                f"PPP {ppp_str} ({t.get('est_possessions', 0)} poss)\n",
                "NORMAL_TEXT",
            )
        )
        if int(t.get("rim_paint_attempted") or 0) > 0 or int(t.get("mid_range_attempted") or 0) > 0 or int(t.get("transition_points") or 0) > 0:
            lines.append(
                (
                    f"Shot Zones & Context: Rim/Paint {_fmt_split(t.get('rim_paint_made'), t.get('rim_paint_attempted'), t.get('rim_paint_pct'))}  |  "
                    f"Mid-Range {_fmt_split(t.get('mid_range_made'), t.get('mid_range_attempted'), t.get('mid_range_pct'))}  |  "
                    f"Transition {int(t.get('transition_points') or 0)} PTS  |  2nd Chance {int(t.get('second_chance_points') or 0)} PTS\n",
                    "NORMAL_TEXT",
                )
            )

    if any((t.get("player_box_score") or []) for t in (team_a, team_b)):
        lines.append(("INDIVIDUAL PLAYER BOX SCORE\n", "HEADING_2"))
        for t in (team_a, team_b):
            pbox = t.get("player_box_score") or []
            if not pbox:
                continue
            lines.append((f"{t.get('team_name') or 'Team'} Players\n", "HEADING_3"))
            for p in pbox:
                label = _fmt_player(str(p.get("jersey_number") or ""), str(p.get("player_name") or ""))
                lines.append(
                    (
                        f"• {label}: {int(p.get('points') or 0)} PTS, {int(p.get('total_rebounds') or 0)} REB, "
                        f"{int(p.get('assists') or 0)} AST, {int(p.get('steals') or 0)} STL, {int(p.get('turnovers') or 0)} TOV "
                        f"(2PT {int(p.get('two_pt_made') or 0)}/{int(p.get('two_pt_attempted') or 0)}, "
                        f"3PT {int(p.get('three_pt_made') or 0)}/{int(p.get('three_pt_attempted') or 0)}, "
                        f"FT {int(p.get('ft_made') or 0)}/{int(p.get('ft_attempted') or 0)})\n",
                        "NORMAL_TEXT",
                    )
                )

    if "three_pt_shooters" in selected_keys:
        lines.append(("IDENTIFIED 3-POINT SHOOTERS (1+ MADE 3PT)\n", "HEADING_2"))
        for t in (team_a, team_b):
            shooters = t.get("three_pt_shooters") or []
            if not shooters and report.get("focus_target_team") not in ("both", None, "", t.get("team_key")):
                continue
            lines.append((f"{t.get('team_name') or 'Team'} 3PT Shooters\n", "HEADING_3"))
            if shooters:
                for sh in shooters:
                    ts_list = ", ".join(str(x) for x in (sh.get("made_timestamps") or []))
                    ts_note = f"  [Makes: {ts_list}]" if ts_list else ""
                    label = _fmt_player(str(sh.get("jersey_number") or ""), str(sh.get("player_name") or ""))
                    lines.append(
                        (
                            f"• {label}: {int(sh.get('three_pt_made') or 0)}/{int(sh.get('three_pt_attempted') or 0)} "
                            f"({_fmt_pct(sh.get('three_pt_pct'))}){ts_note}\n",
                            "NORMAL_TEXT",
                        )
                    )
            else:
                lines.append(("• No players identified with a made 3-point shot.\n", "NORMAL_TEXT"))

    if "top_scorers" in selected_keys:
        lines.append(("TOP SCORERS\n", "HEADING_2"))
        for t in (team_a, team_b):
            scorers = t.get("top_scorers") or []
            if not scorers and report.get("focus_target_team") not in ("both", None, "", t.get("team_key")):
                continue
            lines.append((f"{t.get('team_name') or 'Team'} Top Scorers\n", "HEADING_3"))
            if scorers:
                for sc in scorers:
                    label = _fmt_player(str(sc.get("jersey_number") or ""), str(sc.get("player_name") or ""))
                    lines.append(
                        (
                            f"• {label}: {int(sc.get('points') or 0)} PTS "
                            f"(2PT {int(sc.get('two_pt_made') or 0)}/{int(sc.get('two_pt_attempted') or 0)}, "
                            f"3PT {int(sc.get('three_pt_made') or 0)}/{int(sc.get('three_pt_attempted') or 0)}, "
                            f"FT {int(sc.get('ft_made') or 0)}/{int(sc.get('ft_attempted') or 0)})\n",
                            "NORMAL_TEXT",
                        )
                    )
            else:
                lines.append(("• No top scorers attributed by jersey #.\n", "NORMAL_TEXT"))

    if "defenses_run" in selected_keys:
        lines.append(("DEFENSES RUN\n", "HEADING_2"))
        for t in (team_a, team_b):
            defs = t.get("defenses_run") or []
            if not defs and report.get("focus_target_team") not in ("both", None, "", t.get("team_key")):
                continue
            lines.append((f"{t.get('team_name') or 'Team'} Defensive Schemes\n", "HEADING_3"))
            if defs:
                for d in defs:
                    note_str = f" — {'; '.join(str(x) for x in (d.get('notes') or []))}" if d.get("notes") else ""
                    lines.append(
                        (
                            f"• {d.get('scheme_name') or 'Defense'}: {_fmt_pct(d.get('estimated_share_pct'))} "
                            f"({int(d.get('occurrences') or 0)} possessions){note_str}\n",
                            "NORMAL_TEXT",
                        )
                    )
            else:
                lines.append(("• No defensive schemes logged.\n", "NORMAL_TEXT"))

    if "top_rebounders" in selected_keys:
        lines.append(("TOP REBOUNDERS\n", "HEADING_2"))
        for t in (team_a, team_b):
            rebs = t.get("top_rebounders") or []
            if not rebs and report.get("focus_target_team") not in ("both", None, "", t.get("team_key")):
                continue
            lines.append((f"{t.get('team_name') or 'Team'} Top Rebounders\n", "HEADING_3"))
            if rebs:
                for rb in rebs:
                    label = _fmt_player(str(rb.get("jersey_number") or ""), str(rb.get("player_name") or ""))
                    lines.append(
                        (
                            f"• {label}: {int(rb.get('total_rebounds') or 0)} REB "
                            f"({int(rb.get('offensive_rebounds') or 0)} OFF, {int(rb.get('defensive_rebounds') or 0)} DEF)\n",
                            "NORMAL_TEXT",
                        )
                    )
            else:
                lines.append(("• No rebounders attributed by jersey #.\n", "NORMAL_TEXT"))

    findings = brief.get("focus_findings") or []
    if findings:
        lines.append(("TACTICAL & CUSTOM FOCUS FINDINGS\n", "HEADING_2"))
        for f in findings:
            lines.append((f"{f.get('focus_title') or 'Focus'}\n", "HEADING_3"))
            if f.get("summary"):
                lines.append((f"{f['summary']}\n", "NORMAL_TEXT"))
            for n in f.get("team_a_notes") or []:
                lines.append((f"• {team_a.get('team_name') or 'Team A'}: {n}\n", "NORMAL_TEXT"))
            for n in f.get("team_b_notes") or []:
                lines.append((f"• {team_b.get('team_name') or 'Team B'}: {n}\n", "NORMAL_TEXT"))

    if brief.get("game_plan_keys"):
        lines.append(("GAME PLAN KEYS\n", "HEADING_2"))
        for idx, key in enumerate(brief["game_plan_keys"], start=1):
            lines.append((f"{idx}. {key}\n", "NORMAL_TEXT"))

    return _compile_docs_requests(lines)
