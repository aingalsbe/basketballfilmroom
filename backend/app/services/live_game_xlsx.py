"""Exact-format BoxScore & PlayByPlay XLSX calculator and generator for Live Game Watcher.

Produces workbooks matching the team's canonical Basketball Statistics XLSX schema:
  - <StreamTitle>-Box-<YYYY-MM-DD>.xlsx  (42 columns, 3 metadata rows, Sheet1)
  - <StreamTitle>-PbP-<YYYY-MM-DD>.xlsx  (6 columns: Event, Player, Team, Period, Game Time, Date and Time, Sheet1)
"""

from __future__ import annotations

import datetime as dt
import re
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import openpyxl
from openpyxl.styles import Alignment, Font, PatternFill

from app.services.opponent_scout_profiles import normalize_jersey_number

BOX_SCORE_HEADERS = [
    "Playername", "ACT", "TIM", "PTS", "TReb", "AST", "STL", "TO",
    "TFO", "TFU", "BLK", "BLR", "FGM", "FGA", "FG%", "3FGM", "3FGA", "3FG%",
    "2FGM", "2FGA", "2FG%", "FTM", "FTA", "FT%", "TS%", "ORB", "DRB", "DDR",
    "FOL", "TR", "TF", "UF", "FLR", "A!", "EFF", "PIR", "+/-", "T/O",
    "POSS", "USG%", "VIR", "PPPP",
]

PBP_HEADERS = ["Event", "Player", "Team", "Period", "Game Time", "Date and Time"]


def sanitize_stream_title_prefix(
    raw_title: str,
    our_team_name: str = "",
    opponent_name: str = "",
) -> str:
    """Turn a stream or matchup title into a clean filename prefix like 'BishopWardvsHeritage'."""
    candidate = (raw_title or "").strip()
    if not candidate and (our_team_name or opponent_name):
        candidate = f"{our_team_name} vs {opponent_name}".strip()
    # Normalize "vs." / "v." / "@" to "vs"
    candidate = re.sub(r"\s+(?:vs\.?|v\.?|@|at)\s+", " vs ", candidate, flags=re.IGNORECASE)
    # Remove dates like 2026-12-17 or 12/17/2026 from prefix so date isn't duplicated
    candidate = re.sub(r"\b\d{4}-\d{2}-\d{2}\b", "", candidate)
    candidate = re.sub(r"\b\d{1,2}/\d{1,2}/\d{2,4}\b", "", candidate)
    # Tokenize alphanumerics and concatenate cleanly (keeping 'vs' lowercase)
    tokens = re.findall(r"[A-Za-z0-9]+", candidate)
    cleaned_parts: list[str] = []
    for tok in tokens:
        if tok.lower() == "vs":
            cleaned_parts.append("vs")
        elif tok[0].islower():
            cleaned_parts.append(tok.capitalize())
        else:
            cleaned_parts.append(tok)
    prefix = "".join(cleaned_parts)[:64]
    return prefix or "BasketballGame"


def build_live_game_xlsx_filenames(
    file_prefix: str,
    game_date: str,
    our_team_name: str = "",
    opponent_name: str = "",
) -> tuple[str, str]:
    """Return (box_filename, pbp_filename) formatted as <Prefix>-Box-<Date>.xlsx and <Prefix>-PbP-<Date>.xlsx."""
    prefix = sanitize_stream_title_prefix(file_prefix, our_team_name, opponent_name)
    safe_date = re.sub(r"[^0-9A-Za-z_-]+", "-", (game_date or "").strip()).strip("-")
    if not safe_date:
        safe_date = dt.datetime.now(ZoneInfo("America/Chicago")).strftime("%Y-%m-%d")
    return f"{prefix}-Box-{safe_date}.xlsx", f"{prefix}-PbP-{safe_date}.xlsx"


def parse_game_time_to_sec(raw: str) -> int:
    """Parse 'M:SS' or 'MM:SS' elapsed quarter time into integer seconds."""
    text = (raw or "").strip()
    m = re.match(r"^(\d+):(\d{1,2})$", text)
    if not m:
        return 0
    return int(m.group(1)) * 60 + int(m.group(2))


def format_sec_to_mmss(total_sec: int, pad_minutes: bool = False) -> str:
    sec = max(0, int(round(total_sec)))
    mins, rem = divmod(sec, 60)
    if pad_minutes:
        return f"{mins:02d}:{rem:02d}"
    return f"{mins}:{rem:02d}"


def format_local_time_hm(ts: dt.datetime | None, tz_name: str = "America/Chicago", fallback: str = "") -> str:
    if ts is None:
        return fallback
    try:
        tz = ZoneInfo(tz_name or "America/Chicago")
    except Exception:
        tz = ZoneInfo("America/Chicago")
    if ts.tzinfo is None:
        ts = ts.replace(tzinfo=dt.timezone.utc)
    return ts.astimezone(tz).strftime("%H:%M")


def format_local_datetime(ts: dt.datetime, tz_name: str = "America/Chicago") -> str:
    try:
        tz = ZoneInfo(tz_name or "America/Chicago")
    except Exception:
        tz = ZoneInfo("America/Chicago")
    if ts.tzinfo is None:
        ts = ts.replace(tzinfo=dt.timezone.utc)
    return ts.astimezone(tz).strftime("%Y-%m-%d %H:%M:%S")


def format_player_label(jersey: str, full_name: str = "", team_name: str = "") -> str:
    """Format player cell matching PlayByPlay.xlsx / BoxScore.xlsx conventions."""
    j = normalize_jersey_number(jersey)
    name = (full_name or "").strip()
    if j and name:
        return f"#{j} {name}"
    if j:
        return f"#{j}"
    if name:
        return name
    return f"[Team {team_name}]"


def _pct_str(made: int, att: int) -> str:
    if att <= 0:
        return "0%"
    return f"{round((made / att) * 100)}%"


def _empty_stat_bucket(label: str) -> dict[str, Any]:
    return {
        "playername": label,
        "act": "",
        "tim_sec": 0,
        "pts": 0,
        "treb": 0,
        "ast": 0,
        "stl": 0,
        "to": 0,
        "blk": 0,
        "fgm": 0,
        "fga": 0,
        "fg3m": 0,
        "fg3a": 0,
        "fg2m": 0,
        "fg2a": 0,
        "ftm": 0,
        "fta": 0,
        "orb": 0,
        "drb": 0,
        "fol": 0,
        "plus_minus": 0,
        "timeouts": 0,
    }


def _apply_event_to_bucket(b: dict[str, Any], event_name: str) -> int:
    """Apply a single canonical PlayByPlay event to a stat bucket and return points scored (0, 1, 2, or 3)."""
    if event_name == "Score 2":
        b["pts"] += 2
        b["fgm"] += 1
        b["fga"] += 1
        b["fg2m"] += 1
        b["fg2a"] += 1
        return 2
    if event_name == "Attempt 2":
        b["fga"] += 1
        b["fg2a"] += 1
        return 0
    if event_name == "Score 3":
        b["pts"] += 3
        b["fgm"] += 1
        b["fga"] += 1
        b["fg3m"] += 1
        b["fg3a"] += 1
        return 3
    if event_name == "Attempt 3":
        b["fga"] += 1
        b["fg3a"] += 1
        return 0
    if event_name == "Score FT":
        b["pts"] += 1
        b["ftm"] += 1
        b["fta"] += 1
        return 1
    if event_name == "Free throw":
        b["fta"] += 1
        return 0
    if event_name == "Offensive Rebound":
        b["orb"] += 1
        b["treb"] += 1
        return 0
    if event_name == "Defensive Rebound":
        b["drb"] += 1
        b["treb"] += 1
        return 0
    if event_name == "Assist":
        b["ast"] += 1
        return 0
    if event_name == "Steal":
        b["stl"] += 1
        return 0
    if event_name == "Block":
        b["blk"] += 1
        return 0
    if event_name == "Turnover":
        b["to"] += 1
        return 0
    if event_name == "Foul":
        b["fol"] += 1
        return 0
    if event_name == "Timeout":
        b["timeouts"] += 1
        return 0
    return 0


def _finalize_box_row(
    b: dict[str, Any],
    *,
    is_team_total: bool = False,
    is_team_bucket: bool = False,
    team_total_poss: float = 0.0,
    total_game_sec: int = 1920,
    show_tim: bool = True,
) -> list[str]:
    """Convert a stat bucket into the exact 42-element string row matching BoxScore.xlsx."""
    pts = b["pts"]
    treb = b["treb"]
    ast = b["ast"]
    stl = b["stl"]
    to = b["to"]
    blk = b["blk"]
    fgm = b["fgm"]
    fga = b["fga"]
    fg3m = b["fg3m"]
    fg3a = b["fg3a"]
    fg2m = b["fg2m"]
    fg2a = b["fg2a"]
    ftm = b["ftm"]
    fta = b["fta"]
    orb = b["orb"]
    drb = b["drb"]
    fol = b["fol"]

    eff = pts + treb + ast + stl + blk - (fga - fgm) - (fta - ftm) - to
    pir = eff - fol
    ts_denom = 2.0 * (fga + 0.44 * fta)
    ts_pct = f"{round((pts / ts_denom) * 100)}%" if ts_denom > 0 else "0%"

    poss_val = round(fga - orb + to + 0.44 * fta, 1)
    poss_str = f"{poss_val:.1f}" if is_team_total else ""

    pppp_denom = fga + 0.44 * fta + to
    pppp_val = (pts / pppp_denom) if pppp_denom > 0 else 0.0
    pppp_str = f"{pppp_val:.2f}"

    if is_team_total:
        usg_str = ""
        pm_str = ""
    elif is_team_bucket:
        usg_str = "0%"
        pm_str = "0"
    else:
        pm_str = str(b["plus_minus"])
        if b["tim_sec"] > 0 and team_total_poss > 0 and total_game_sec > 0:
            # BasketStats USG% estimate relative to player share of team possessions
            raw_usg = ((fga + 0.44 * fta + to) * (total_game_sec / max(1, b["tim_sec"])) / team_total_poss) * 100.0
            usg_str = f"{round(raw_usg)}%"
        else:
            usg_str = "0%"

    # VIR (Value Index Rating — approximated cleanly when positive EFF/min)
    vir_val = max(0, round(pir / 4)) if (not is_team_total and not is_team_bucket and pir >= 8) else 0
    if is_team_total:
        vir_val = b.get("vir_override", 0)

    tim_str = ""
    if show_tim and not is_team_total and not is_team_bucket and b["tim_sec"] > 0:
        tim_str = format_sec_to_mmss(b["tim_sec"], pad_minutes=False)

    return [
        b["playername"],
        b["act"] if (not is_team_total and not is_team_bucket) else "",
        tim_str,
        str(pts),
        str(treb),
        str(ast),
        str(stl),
        str(to),
        "0",  # TFO
        "0",  # TFU
        str(blk),
        "0",  # BLR
        str(fgm),
        str(fga),
        _pct_str(fgm, fga),
        str(fg3m),
        str(fg3a),
        _pct_str(fg3m, fg3a),
        str(fg2m),
        str(fg2a),
        _pct_str(fg2m, fg2a),
        str(ftm),
        str(fta),
        _pct_str(ftm, fta),
        ts_pct,
        str(orb),
        str(drb),
        "0",  # DDR
        str(fol),
        "0",  # TR
        "0",  # TF
        "0",  # UF
        "0",  # FLR
        "0",  # A!
        str(eff),
        str(pir),
        pm_str,
        str(b["timeouts"]),
        poss_str,
        usg_str,
        str(vir_val),
        pppp_str,
    ]


def build_live_game_box_score(
    *,
    our_team_name: str,
    opponent_name: str,
    game_date: str,
    start_time_hm: str,
    end_time_hm: str,
    events: list[dict[str, Any]],
    roster_players: list[dict[str, Any]],
    starting_five: list[str] | None = None,
    active_lineup: list[str] | None = None,
    quarter_length_min: int = 8,
) -> dict[str, Any]:
    """Deterministically compute the full 42-column BoxScore structure from canonical PlayByPlay events.

    Matches BoxScore.xlsx layout:
      - Opponent: [Team <Opponent>] + <Opponent> Total
      - Our Team: each roster player (#<num> <Name>) + [Team <Our Team>] + <Our Team> Total
    """
    q_sec = max(60, int(quarter_length_min or 8) * 60)
    ot_sec = 4 * 60  # Standard HS 4-min OT period

    def _period_start_abs(period: int) -> int:
        if period <= 4:
            return (period - 1) * q_sec
        return 4 * q_sec + (period - 5) * ot_sec

    def _period_len(period: int) -> int:
        return q_sec if period <= 4 else ot_sec

    # Build canonical roster lookup keyed by normalized jersey AND full display label
    roster_order: list[str] = []
    jersey_to_label: dict[str, str] = {}
    label_to_bucket: dict[str, dict[str, Any]] = {}

    for p in roster_players:
        j = normalize_jersey_number(str(p.get("game_jersey") or p.get("jersey") or ""))
        name = str(p.get("full_name") or p.get("name") or "").strip()
        if not j and not name:
            continue
        label = format_player_label(j, name, our_team_name)
        if label not in label_to_bucket:
            roster_order.append(label)
            label_to_bucket[label] = _empty_stat_bucket(label)
        if j:
            jersey_to_label[j] = label

    our_team_bucket_label = f"[Team {our_team_name}]"
    opp_team_bucket_label = f"[Team {opponent_name}]"
    our_team_bucket = _empty_stat_bucket(our_team_bucket_label)
    opp_team_bucket = _empty_stat_bucket(opp_team_bucket_label)
    our_total = _empty_stat_bucket(our_team_name)
    opp_total = _empty_stat_bucket(opponent_name)

    # Determine total game elapsed seconds from max period observed
    max_period = 4
    for ev in events:
        try:
            p_num = int(str(ev.get("period") or "1").strip())
            if p_num > max_period:
                max_period = p_num
        except ValueError:
            pass
    total_game_sec = _period_start_abs(max_period) + _period_len(max_period)

    # Initialize on-court lineup for TIM and +/- computation
    on_court: set[str] = set()
    for raw_j in (starting_five or []):
        nj = normalize_jersey_number(str(raw_j))
        if nj and nj in jersey_to_label:
            on_court.add(jersey_to_label[nj])
    # Fallback: if no starting five supplied, infer up to first 5 distinct our_team players seen in events
    if not on_court:
        for ev in events:
            if ev.get("team") == our_team_name or ev.get("team_side") == "our_team":
                lbl = _resolve_our_player_label(ev, jersey_to_label, our_team_name, label_to_bucket, roster_order)
                if lbl != our_team_bucket_label:
                    on_court.add(lbl)
                    if len(on_court) >= 5:
                        break

    last_abs_sec = 0

    def _advance_clock(new_abs_sec: int) -> None:
        nonlocal last_abs_sec
        clamped = max(last_abs_sec, min(total_game_sec, new_abs_sec))
        delta = clamped - last_abs_sec
        if delta > 0:
            for lbl in on_court:
                if lbl in label_to_bucket:
                    label_to_bucket[lbl]["tim_sec"] += delta
        last_abs_sec = clamped

    # Process events in chronological order
    for ev in events:
        ev_name = str(ev.get("event") or "").strip()
        try:
            period = max(1, int(str(ev.get("period") or "1").strip()))
        except ValueError:
            period = 1
        gt_sec = min(_period_len(period), parse_game_time_to_sec(str(ev.get("game_time") or "0:00")))
        abs_sec = _period_start_abs(period) + gt_sec
        _advance_clock(abs_sec)

        is_ours = (
            ev.get("team_side") == "our_team"
            or str(ev.get("team") or "").strip().lower() == our_team_name.strip().lower()
        )

        if is_ours:
            lbl = _resolve_our_player_label(ev, jersey_to_label, our_team_name, label_to_bucket, roster_order)
            if ev_name == "Coming in":
                if lbl != our_team_bucket_label:
                    on_court.add(lbl)
                continue
            if ev_name == "Going out":
                on_court.discard(lbl)
                continue

            target_bucket = our_team_bucket if lbl == our_team_bucket_label else label_to_bucket[lbl]
            pts = _apply_event_to_bucket(target_bucket, ev_name)
            _apply_event_to_bucket(our_total, ev_name)
            if pts > 0:
                for p_lbl in on_court:
                    if p_lbl in label_to_bucket:
                        label_to_bucket[p_lbl]["plus_minus"] += pts
        else:
            pts = _apply_event_to_bucket(opp_team_bucket, ev_name)
            _apply_event_to_bucket(opp_total, ev_name)
            if pts > 0:
                for p_lbl in on_court:
                    if p_lbl in label_to_bucket:
                        label_to_bucket[p_lbl]["plus_minus"] -= pts

    # Advance remaining clock to end of game if game has events
    if events:
        _advance_clock(total_game_sec)

    # Mark active players at game end with "•"
    ending_labels: set[str] = set()
    if active_lineup:
        for raw_j in active_lineup:
            nj = normalize_jersey_number(str(raw_j))
            if nj and nj in jersey_to_label:
                ending_labels.add(jersey_to_label[nj])
    if not ending_labels:
        ending_labels = set(on_court)
    for lbl in ending_labels:
        if lbl in label_to_bucket:
            label_to_bucket[lbl]["act"] = "•"

    # Compute team totals POSS for player USG% and sum VIR
    our_team_poss = round(our_total["fga"] - our_total["orb"] + our_total["to"] + 0.44 * our_total["fta"], 1)
    opp_team_poss = round(opp_total["fga"] - opp_total["orb"] + opp_total["to"] + 0.44 * opp_total["fta"], 1)

    rows_42: list[list[str]] = []
    # 1. Opponent team bucket + Opponent Total (matches BoxScore.xlsx rows 5 & 6)
    rows_42.append(
        _finalize_box_row(
            opp_team_bucket,
            is_team_bucket=True,
            team_total_poss=opp_team_poss,
            total_game_sec=total_game_sec,
            show_tim=False,
        )
    )
    rows_42.append(
        _finalize_box_row(
            opp_total,
            is_team_total=True,
            team_total_poss=opp_team_poss,
            total_game_sec=total_game_sec,
            show_tim=False,
        )
    )

    # 2. Our Team individual roster rows
    sum_vir = 0
    player_summaries: list[dict[str, Any]] = []
    for lbl in roster_order:
        b = label_to_bucket[lbl]
        row = _finalize_box_row(
            b,
            team_total_poss=our_team_poss,
            total_game_sec=total_game_sec,
            show_tim=True,
        )
        rows_42.append(row)
        sum_vir += int(row[40])
        player_summaries.append(dict(zip(BOX_SCORE_HEADERS, row)))

    # 3. Our Team [Team ...] bucket + Our Team Total
    rows_42.append(
        _finalize_box_row(
            our_team_bucket,
            is_team_bucket=True,
            team_total_poss=our_team_poss,
            total_game_sec=total_game_sec,
            show_tim=False,
        )
    )
    our_total["vir_override"] = sum_vir
    our_total_row = _finalize_box_row(
        our_total,
        is_team_total=True,
        team_total_poss=our_team_poss,
        total_game_sec=total_game_sec,
        show_tim=False,
    )
    rows_42.append(our_total_row)

    opp_total_dict = dict(zip(BOX_SCORE_HEADERS, rows_42[1]))
    our_total_dict = dict(zip(BOX_SCORE_HEADERS, our_total_row))

    return {
        "game_date": game_date,
        "start_time": start_time_hm,
        "end_time": end_time_hm,
        "our_team_name": our_team_name,
        "opponent_name": opponent_name,
        "our_score": our_total["pts"],
        "opponent_score": opp_total["pts"],
        "headers": list(BOX_SCORE_HEADERS),
        "rows": rows_42,
        "opponent_totals": opp_total_dict,
        "our_totals": our_total_dict,
        "our_players": player_summaries,
    }


def _resolve_our_player_label(
    ev: dict[str, Any],
    jersey_to_label: dict[str, str],
    our_team_name: str,
    label_to_bucket: dict[str, dict[str, Any]],
    roster_order: list[str],
) -> str:
    team_bucket_lbl = f"[Team {our_team_name}]"
    raw_player = str(ev.get("player") or "").strip()
    if raw_player.startswith("[Team"):
        return team_bucket_lbl

    # Try exact normalized jersey lookup first
    raw_jersey = str(ev.get("player_jersey") or "").strip()
    if not raw_jersey and raw_player.startswith("#"):
        m = re.match(r"^#(\d+)", raw_player)
        if m:
            raw_jersey = m.group(1)
    nj = normalize_jersey_number(raw_jersey)
    if nj and nj in jersey_to_label:
        return jersey_to_label[nj]

    # Try matching existing label directly (e.g. from imported PlayByPlay.xlsx)
    if raw_player:
        clean_player = raw_player.rstrip("ᶜ").strip()
        for existing in roster_order:
            if existing.rstrip("ᶜ").strip().lower() == clean_player.lower():
                return existing
        # Unrostered player seen on film — add dynamically so points still reconcile cleanly
        if raw_player not in label_to_bucket:
            roster_order.append(raw_player)
            label_to_bucket[raw_player] = _empty_stat_bucket(raw_player)
        if nj:
            jersey_to_label[nj] = raw_player
        return raw_player

    if nj:
        dyn_lbl = f"#{nj}"
        if dyn_lbl not in label_to_bucket:
            roster_order.append(dyn_lbl)
            label_to_bucket[dyn_lbl] = _empty_stat_bucket(dyn_lbl)
        jersey_to_label[nj] = dyn_lbl
        return dyn_lbl

    return team_bucket_lbl


def generate_live_game_xlsx_files(
    *,
    output_dir: Path,
    file_prefix: str,
    game_date: str,
    our_team_name: str,
    opponent_name: str,
    events: list[dict[str, Any]],
    box_score: dict[str, Any],
) -> tuple[Path, Path, str, str]:
    """Write exact-format BoxScore & PlayByPlay .xlsx workbooks to disk and return (box_path, pbp_path, box_name, pbp_name)."""
    output_dir.mkdir(parents=True, exist_ok=True)
    box_name, pbp_name = build_live_game_xlsx_filenames(
        file_prefix=file_prefix,
        game_date=game_date,
        our_team_name=our_team_name,
        opponent_name=opponent_name,
    )
    box_path = output_dir / box_name
    pbp_path = output_dir / pbp_name

    # ---- 1. BoxScore XLSX (Sheet1, exact 3 metadata rows + 42-column header + rows) ----
    wb_box = openpyxl.Workbook()
    ws_box = wb_box.active
    ws_box.title = "Sheet1"

    ws_box.cell(row=1, column=1, value=f"Game date: {box_score.get('game_date') or game_date}")
    ws_box.cell(row=2, column=1, value=f"Start time: {box_score.get('start_time') or ''}")
    ws_box.cell(row=3, column=1, value=f"End time: {box_score.get('end_time') or ''}")

    header_fill = PatternFill(start_color="1E3A8A", end_color="1E3A8A", fill_type="solid")
    header_font = Font(color="FFFFFF", bold=True)
    total_fill = PatternFill(start_color="E2E8F0", end_color="E2E8F0", fill_type="solid")
    total_font = Font(bold=True)

    for col_idx, h in enumerate(BOX_SCORE_HEADERS, start=1):
        cell = ws_box.cell(row=4, column=col_idx, value=h)
        cell.fill = header_fill
        cell.font = header_font
        cell.alignment = Alignment(horizontal="center" if col_idx > 1 else "left")

    rows = box_score.get("rows") or []
    for r_offset, row_vals in enumerate(rows):
        r_num = 5 + r_offset
        is_total_row = row_vals and row_vals[0] in (opponent_name, our_team_name)
        for col_idx, val in enumerate(row_vals, start=1):
            cell = ws_box.cell(row=r_num, column=col_idx, value=str(val) if val is not None else "")
            if is_total_row:
                cell.fill = total_fill
                cell.font = total_font

    ws_box.column_dimensions["A"].width = 34
    for col_idx in range(2, len(BOX_SCORE_HEADERS) + 1):
        col_letter = openpyxl.utils.get_column_letter(col_idx)
        ws_box.column_dimensions[col_letter].width = 8

    wb_box.save(str(box_path))

    # ---- 2. PlayByPlay XLSX (Sheet1, exact 6 columns) ----
    wb_pbp = openpyxl.Workbook()
    ws_pbp = wb_pbp.active
    ws_pbp.title = "Sheet1"

    for col_idx, h in enumerate(PBP_HEADERS, start=1):
        cell = ws_pbp.cell(row=1, column=col_idx, value=h)
        cell.fill = header_fill
        cell.font = header_font

    for r_idx, ev in enumerate(events, start=2):
        team_name = str(ev.get("team") or (our_team_name if ev.get("team_side") == "our_team" else opponent_name))
        player_lbl = str(ev.get("player") or f"[Team {team_name}]")
        period_str = str(ev.get("period") or "1")
        game_time_str = str(ev.get("game_time") or "0:00")
        date_time_str = str(ev.get("date_time") or "")
        row_vals = [
            str(ev.get("event") or ""),
            player_lbl,
            team_name,
            period_str,
            game_time_str,
            date_time_str,
        ]
        for col_idx, val in enumerate(row_vals, start=1):
            ws_pbp.cell(row=r_idx, column=col_idx, value=val)

    pbp_widths = {"A": 20, "B": 32, "C": 30, "D": 10, "E": 12, "F": 22}
    for col_letter, width in pbp_widths.items():
        ws_pbp.column_dimensions[col_letter].width = width

    wb_pbp.save(str(pbp_path))

    return box_path, pbp_path, box_name, pbp_name
