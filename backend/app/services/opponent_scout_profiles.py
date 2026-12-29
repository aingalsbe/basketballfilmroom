"""Opponent Scout Analytics, Roster Parsing & Multi-Game Opponent Profile Aggregation."""

from __future__ import annotations

import re
from typing import Iterable

from app.schemas import (
    DefenseSchemeSummary,
    OpponentProfileDetailOut,
    OpponentProfileGameRow,
    OpponentProfileListItem,
    OpponentProfilePlayerStat,
)


def normalize_jersey_number(raw: str) -> str:
    """Normalize a basketball jersey number while preserving '0' vs '00'."""
    text = (raw or "").strip()
    if not text:
        return ""
    m = re.search(r"\b(\d{1,3})\b", text.replace("#", " "))
    if not m:
        return ""
    digits = m.group(1)
    if digits == "00":
        return "00"
    if set(digits) == {"0"}:
        return "0"
    return digits.lstrip("0") or "0"


def _pct(made: float, attempted: float) -> float | None:
    if attempted <= 0:
        return None
    return round((made / attempted) * 100.0, 1)


def parse_opponent_roster_text(raw: str) -> dict[str, dict[str, str]]:
    """Parse quick-pasted opponent rosters into `{jersey: {"name": ..., "position": ...}}`.

    Supports flexible coach formats:
      - `#4 Smith (G)`
      - `12 Jones - F`
      - `22, Davis, C` (line-by-line)
      - `2, 4, 10, 12, 14, 22` (comma-separated jersey numbers only)
      - `4 Smith (G), 12 Jones (F), 22 Davis (C)` (comma-separated entries)
    """
    text = (raw or "").strip()
    if not text:
        return {}

    roster: dict[str, dict[str, str]] = {}

    # Split on newlines or semicolons first; if a chunk contains multiple comma-separated jersey entries, split on commas too.
    raw_chunks = re.split(r"[\r\n;]+", text)
    entries: list[str] = []
    for chunk in raw_chunks:
        c = chunk.strip()
        if not c:
            continue
        # If splitting by comma produces parts that mostly start with a jersey number (e.g. "2, 4, 10" or "4 Smith (G), 12 Jones (F)")
        comma_parts = [p.strip() for p in c.split(",") if p.strip()]
        if len(comma_parts) > 1 and all(re.match(r"^#?\d{1,3}\b", p) for p in comma_parts):
            entries.extend(comma_parts)
        else:
            entries.append(c)

    for entry in entries:
        cleaned = entry.strip()
        if not cleaned:
            continue
        m = re.match(r"^#?(\d{1,3})(?:\s*[-–:,.\t ]+\s*(.*))?$", cleaned)
        if not m:
            continue
        jersey = normalize_jersey_number(m.group(1))
        if not jersey:
            continue
        rest = (m.group(2) or "").strip()
        position = ""
        name = rest

        # Extract parenthetical position like "(G)", "(PG)", "(F/C)"
        pos_paren = re.search(r"\(([^)]{1,12})\)\s*$", name)
        if pos_paren:
            position = pos_paren.group(1).strip().upper()
            name = name[: pos_paren.start()].strip(" -–,")
        else:
            # Extract trailing dash/comma position like "Jones - F" or "Davis, C"
            pos_trail = re.search(r"(?:\s*[-–,]\s*)(PG|SG|SF|PF|C|G|F|G/F|F/C)\s*$", name, re.IGNORECASE)
            if pos_trail:
                position = pos_trail.group(1).strip().upper()
                name = name[: pos_trail.start()].strip(" -–,")

        # Clean up stray delimiters
        name = re.sub(r"\s+", " ", name).strip(" -–,")
        if jersey not in roster or (name and not roster[jersey]["name"]):
            roster[jersey] = {"name": name, "position": position}

    return roster


def compute_four_factors(
    *,
    two_pt_made: int,
    two_pt_attempted: int,
    three_pt_made: int,
    three_pt_attempted: int,
    ft_made: int,
    ft_attempted: int,
    offensive_rebounds: int,
    opponent_defensive_rebounds: int,
    turnovers: int,
    assists: int,
) -> dict[str, float | None]:
    """Deterministically compute Dean Oliver Four Factors & efficiency metrics at $0 extra LLM cost."""
    fgm = max(0, int(two_pt_made)) + max(0, int(three_pt_made))
    fga = max(0, int(two_pt_attempted)) + max(0, int(three_pt_attempted))
    fta = max(0, int(ft_attempted))
    oreb = max(0, int(offensive_rebounds))
    opp_dreb = max(0, int(opponent_defensive_rebounds))
    tov = max(0, int(turnovers))
    ast = max(0, int(assists))
    pts = max(0, int(two_pt_made)) * 2 + max(0, int(three_pt_made)) * 3 + max(0, int(ft_made))

    efg_pct = round(((fgm + 0.5 * max(0, int(three_pt_made))) / fga) * 100.0, 1) if fga > 0 else None
    ts_denom = 2.0 * (fga + 0.44 * fta)
    ts_pct = round((pts / ts_denom) * 100.0, 1) if ts_denom > 0 else None
    three_pt_rate = round((max(0, int(three_pt_attempted)) / fga) * 100.0, 1) if fga > 0 else None
    ft_rate = round((fta / fga) * 100.0, 1) if fga > 0 else None
    oreb_denom = oreb + opp_dreb
    oreb_pct = round((oreb / oreb_denom) * 100.0, 1) if oreb_denom > 0 else None

    raw_poss = fga + 0.44 * fta - oreb + tov
    est_possessions = round(max(0.0, raw_poss), 1)
    # Standard Dean Oliver TOV% = TOV / (FGA + 0.44 * FTA + TOV)
    tov_denom = fga + 0.44 * fta + tov
    tov_pct = round((tov / tov_denom) * 100.0, 1) if tov_denom > 0 else None
    ast_pct = round((ast / fgm) * 100.0, 1) if fgm > 0 else None
    ppp = round(pts / est_possessions, 2) if est_possessions > 0 else None

    return {
        "efg_pct": efg_pct,
        "ts_pct": ts_pct,
        "three_pt_rate": three_pt_rate,
        "ft_rate": ft_rate,
        "oreb_pct": oreb_pct,
        "tov_pct": tov_pct,
        "ast_pct": ast_pct,
        "est_possessions": est_possessions,
        "ppp": ppp,
    }


def normalize_team_profile_key(name: str) -> str:
    """Normalize a team name for grouping across multiple scouted games."""
    cleaned = re.sub(r"[^a-z0-9]+", " ", (name or "").strip().lower()).strip()
    return cleaned


def _extract_team_appearances(scouts: Iterable) -> dict[str, list[dict]]:
    """Group all completed scout appearances by normalized team name."""
    grouped: dict[str, list[dict]] = {}
    for scout in scouts:
        if getattr(scout, "status", "") != "ready":
            continue
        rep = getattr(scout, "report_json", None)
        if not isinstance(rep, dict):
            continue
        ta = rep.get("team_a")
        tb = rep.get("team_b")
        if not isinstance(ta, dict) or not isinstance(tb, dict):
            continue

        for side_stats, opp_stats, fallback_name, opp_fallback_name in (
            (ta, tb, getattr(scout, "team_a_name", ""), getattr(scout, "team_b_name", "")),
            (tb, ta, getattr(scout, "team_b_name", ""), getattr(scout, "team_a_name", "")),
        ):
            display_name = str(side_stats.get("team_name") or fallback_name or "").strip()
            key = normalize_team_profile_key(display_name)
            if not key:
                continue
            opp_name = str(opp_stats.get("team_name") or opp_fallback_name or "").strip()
            grouped.setdefault(key, []).append(
                {
                    "scout_id": getattr(scout, "id", ""),
                    "title": getattr(scout, "title", ""),
                    "game_date": getattr(scout, "game_date", "") or "",
                    "created_at": getattr(scout, "created_at", None),
                    "display_name": display_name,
                    "opponent_name": opp_name,
                    "stats": side_stats,
                    "opp_stats": opp_stats,
                }
            )
    return grouped


def _build_profile_from_appearances(norm_key: str, appearances: list[dict]) -> OpponentProfileDetailOut:
    # Sort games newest-first (by game_date desc, then title)
    ordered = sorted(
        appearances,
        key=lambda a: (a["game_date"] or "", str(a.get("created_at") or "")),
        reverse=True,
    )
    display_name = ordered[0]["display_name"]
    games_count = len(ordered)

    tot_2m = tot_2a = tot_3m = tot_3a = tot_ftm = tot_fta = 0
    tot_oreb = tot_dreb = opp_dreb_sum = tot_ast = tot_stl = tot_tov = 0
    tot_rim_m = tot_rim_a = tot_mid_m = tot_mid_a = 0
    tot_trans = tot_2nd = tot_blob = 0

    defense_acc: dict[str, dict] = {}
    player_acc: dict[str, dict] = {}
    game_rows: list[OpponentProfileGameRow] = []

    for app in ordered:
        s = app["stats"]
        opp = app["opp_stats"]

        s_2m = int(s.get("two_pt_made") or 0)
        s_2a = int(s.get("two_pt_attempted") or 0)
        s_3m = int(s.get("three_pt_made") or 0)
        s_3a = int(s.get("three_pt_attempted") or 0)
        s_ftm = int(s.get("ft_made") or 0)
        s_fta = int(s.get("ft_attempted") or 0)
        s_oreb = int(s.get("offensive_rebounds") or 0)
        s_dreb = int(s.get("defensive_rebounds") or 0)
        s_ast = int(s.get("assists") or 0)
        s_stl = int(s.get("steals") or 0)
        s_tov = int(s.get("turnovers") or 0)
        opp_dreb = int(opp.get("defensive_rebounds") or 0)

        s_pts = s.get("points")
        if s_pts is None:
            s_pts = s_2m * 2 + s_3m * 3 + s_ftm
        opp_pts = opp.get("points")
        if opp_pts is None:
            opp_pts = int(opp.get("two_pt_made") or 0) * 2 + int(opp.get("three_pt_made") or 0) * 3 + int(opp.get("ft_made") or 0)

        tot_2m += s_2m
        tot_2a += s_2a
        tot_3m += s_3m
        tot_3a += s_3a
        tot_ftm += s_ftm
        tot_fta += s_fta
        tot_oreb += s_oreb
        tot_dreb += s_dreb
        opp_dreb_sum += opp_dreb
        tot_ast += s_ast
        tot_stl += s_stl
        tot_tov += s_tov

        tot_rim_m += int(s.get("rim_paint_made") or 0)
        tot_rim_a += int(s.get("rim_paint_attempted") or 0)
        tot_mid_m += int(s.get("mid_range_made") or 0)
        tot_mid_a += int(s.get("mid_range_attempted") or 0)
        tot_trans += int(s.get("transition_points") or 0)
        tot_2nd += int(s.get("second_chance_points") or 0)
        tot_blob += int(s.get("blob_slob_points") or 0)

        game_ff = compute_four_factors(
            two_pt_made=s_2m,
            two_pt_attempted=s_2a,
            three_pt_made=s_3m,
            three_pt_attempted=s_3a,
            ft_made=s_ftm,
            ft_attempted=s_fta,
            offensive_rebounds=s_oreb,
            opponent_defensive_rebounds=opp_dreb,
            turnovers=s_tov,
            assists=s_ast,
        )

        game_rows.append(
            OpponentProfileGameRow(
                scout_id=app["scout_id"],
                title=app["title"],
                game_date=app["game_date"],
                opponent_name=app["opponent_name"],
                team_points=int(s_pts),
                opponent_points=int(opp_pts),
                two_pt_pct=_pct(s_2m, s_2a),
                three_pt_pct=_pct(s_3m, s_3a),
                efg_pct=s.get("efg_pct") if s.get("efg_pct") is not None else game_ff["efg_pct"],
                ppp=s.get("ppp") if s.get("ppp") is not None else game_ff["ppp"],
            )
        )

        for d in s.get("defenses_run") or []:
            scheme = str(d.get("scheme_name") or "").strip()
            if not scheme:
                continue
            drec = defense_acc.setdefault(scheme, {"occ": 0, "notes": [], "timestamps": []})
            drec["occ"] += int(d.get("occurrences") or 0)
            for n in d.get("notes") or []:
                if n and n not in drec["notes"] and len(drec["notes"]) < 5:
                    drec["notes"].append(str(n))

        # Prefer full player_box_score if present; otherwise fall back to merging top_scorers + three_pt_shooters + top_rebounders
        pbox = s.get("player_box_score") or []
        seen_jerseys_in_game: set[str] = set()
        if pbox:
            for p in pbox:
                j = normalize_jersey_number(str(p.get("jersey_number") or ""))
                if not j:
                    continue
                seen_jerseys_in_game.add(j)
                prec = player_acc.setdefault(
                    j,
                    {
                        "name": "",
                        "games": 0,
                        "two_m": 0,
                        "two_a": 0,
                        "three_m": 0,
                        "three_a": 0,
                        "ft_m": 0,
                        "ft_a": 0,
                        "reb": 0,
                        "ast": 0,
                        "stl": 0,
                        "tov": 0,
                    },
                )
                if p.get("player_name") and not prec["name"]:
                    prec["name"] = str(p["player_name"])
                prec["two_m"] += int(p.get("two_pt_made") or 0)
                prec["two_a"] += int(p.get("two_pt_attempted") or 0)
                prec["three_m"] += int(p.get("three_pt_made") or 0)
                prec["three_a"] += int(p.get("three_pt_attempted") or 0)
                prec["ft_m"] += int(p.get("ft_made") or 0)
                prec["ft_a"] += int(p.get("ft_attempted") or 0)
                prec["reb"] += int(p.get("total_rebounds") or 0)
                prec["ast"] += int(p.get("assists") or 0)
                prec["stl"] += int(p.get("steals") or 0)
                prec["tov"] += int(p.get("turnovers") or 0)
        else:
            # Legacy report fallback
            for sc in s.get("top_scorers") or []:
                j = normalize_jersey_number(str(sc.get("jersey_number") or ""))
                if not j:
                    continue
                seen_jerseys_in_game.add(j)
                prec = player_acc.setdefault(
                    j,
                    {"name": "", "games": 0, "two_m": 0, "two_a": 0, "three_m": 0, "three_a": 0, "ft_m": 0, "ft_a": 0, "reb": 0, "ast": 0, "stl": 0, "tov": 0},
                )
                if sc.get("player_name") and not prec["name"]:
                    prec["name"] = str(sc["player_name"])
                prec["two_m"] += int(sc.get("two_pt_made") or 0)
                prec["two_a"] += int(sc.get("two_pt_attempted") or 0)
                prec["three_m"] += int(sc.get("three_pt_made") or 0)
                prec["three_a"] += int(sc.get("three_pt_attempted") or 0)
                prec["ft_m"] += int(sc.get("ft_made") or 0)
                prec["ft_a"] += int(sc.get("ft_attempted") or 0)
            for sh in s.get("three_pt_shooters") or []:
                j = normalize_jersey_number(str(sh.get("jersey_number") or ""))
                if not j or j in seen_jerseys_in_game:
                    continue
                seen_jerseys_in_game.add(j)
                prec = player_acc.setdefault(
                    j,
                    {"name": "", "games": 0, "two_m": 0, "two_a": 0, "three_m": 0, "three_a": 0, "ft_m": 0, "ft_a": 0, "reb": 0, "ast": 0, "stl": 0, "tov": 0},
                )
                if sh.get("player_name") and not prec["name"]:
                    prec["name"] = str(sh["player_name"])
                prec["three_m"] += int(sh.get("three_pt_made") or 0)
                prec["three_a"] += int(sh.get("three_pt_attempted") or 0)
            for rb in s.get("top_rebounders") or []:
                j = normalize_jersey_number(str(rb.get("jersey_number") or ""))
                if not j:
                    continue
                seen_jerseys_in_game.add(j)
                prec = player_acc.setdefault(
                    j,
                    {"name": "", "games": 0, "two_m": 0, "two_a": 0, "three_m": 0, "three_a": 0, "ft_m": 0, "ft_a": 0, "reb": 0, "ast": 0, "stl": 0, "tov": 0},
                )
                prec["reb"] += int(rb.get("total_rebounds") or 0)

        for j in seen_jerseys_in_game:
            player_acc[j]["games"] += 1

    total_points = tot_2m * 2 + tot_3m * 3 + tot_ftm
    ff = compute_four_factors(
        two_pt_made=tot_2m,
        two_pt_attempted=tot_2a,
        three_pt_made=tot_3m,
        three_pt_attempted=tot_3a,
        ft_made=tot_ftm,
        ft_attempted=tot_fta,
        offensive_rebounds=tot_oreb,
        opponent_defensive_rebounds=opp_dreb_sum,
        turnovers=tot_tov,
        assists=tot_ast,
    )

    total_def_occ = sum(d["occ"] for d in defense_acc.values())
    defenses_run = [
        DefenseSchemeSummary(
            scheme_name=scheme,
            occurrences=d["occ"],
            estimated_share_pct=round((d["occ"] / max(1, total_def_occ)) * 100.0, 1),
            timestamps=[],
            notes=d["notes"],
        )
        for scheme, d in defense_acc.items()
    ]
    defenses_run.sort(key=lambda d: (-d.occurrences, d.scheme_name))

    players: list[OpponentProfilePlayerStat] = []
    for jersey, p in player_acc.items():
        pts = p["two_m"] * 2 + p["three_m"] * 3 + p["ft_m"]
        gp = max(1, p["games"])
        players.append(
            OpponentProfilePlayerStat(
                jersey_number=jersey,
                player_name=p["name"],
                games_played=gp,
                total_points=pts,
                ppg=round(pts / gp, 1),
                two_pt_made=p["two_m"],
                two_pt_attempted=p["two_a"],
                three_pt_made=p["three_m"],
                three_pt_attempted=p["three_a"],
                three_pt_pct=_pct(p["three_m"], p["three_a"]),
                ft_made=p["ft_m"],
                ft_attempted=p["ft_a"],
                total_rebounds=p["reb"],
                rpg=round(p["reb"] / gp, 1),
                assists=p["ast"],
                steals=p["stl"],
                turnovers=p["tov"],
            )
        )

    players.sort(
        key=lambda p: (
            -p.total_points,
            -p.total_rebounds,
            -p.assists,
            int(p.jersey_number) if p.jersey_number.isdigit() else 999,
            p.jersey_number,
        )
    )

    shooters = [p for p in players if p.three_pt_made >= 1]
    shooters.sort(
        key=lambda p: (
            -p.three_pt_made,
            -(p.three_pt_pct or 0.0),
            -p.three_pt_attempted,
            int(p.jersey_number) if p.jersey_number.isdigit() else 999,
        )
    )

    return OpponentProfileDetailOut(
        team_name=display_name,
        normalized_name=norm_key,
        games_scouted=games_count,
        total_points=total_points,
        avg_points=round(total_points / max(1, games_count), 1),
        two_pt_made=tot_2m,
        two_pt_attempted=tot_2a,
        two_pt_pct=_pct(tot_2m, tot_2a),
        three_pt_made=tot_3m,
        three_pt_attempted=tot_3a,
        three_pt_pct=_pct(tot_3m, tot_3a),
        ft_made=tot_ftm,
        ft_attempted=tot_fta,
        ft_pct=_pct(tot_ftm, tot_fta),
        total_rebounds=tot_oreb + tot_dreb,
        offensive_rebounds=tot_oreb,
        defensive_rebounds=tot_dreb,
        assists=tot_ast,
        steals=tot_stl,
        turnovers=tot_tov,
        efg_pct=ff["efg_pct"],
        ts_pct=ff["ts_pct"],
        three_pt_rate=ff["three_pt_rate"],
        ft_rate=ff["ft_rate"],
        oreb_pct=ff["oreb_pct"],
        tov_pct=ff["tov_pct"],
        ast_pct=ff["ast_pct"],
        est_possessions=float(ff["est_possessions"] or 0.0),
        ppp=ff["ppp"],
        rim_paint_made=tot_rim_m,
        rim_paint_attempted=tot_rim_a,
        rim_paint_pct=_pct(tot_rim_m, tot_rim_a),
        mid_range_made=tot_mid_m,
        mid_range_attempted=tot_mid_a,
        mid_range_pct=_pct(tot_mid_m, tot_mid_a),
        transition_points=tot_trans,
        second_chance_points=tot_2nd,
        blob_slob_points=tot_blob,
        defenses_run=defenses_run,
        three_pt_shooters=shooters,
        player_box_score=players,
        games=game_rows,
    )


def aggregate_opponent_profiles(scouts: Iterable) -> list[OpponentProfileListItem]:
    """List all scouted teams grouped across completed Opponent Scouts."""
    grouped = _extract_team_appearances(scouts)
    items: list[OpponentProfileListItem] = []
    for key, appearances in grouped.items():
        detail = _build_profile_from_appearances(key, appearances)
        latest_date = max((g.game_date for g in detail.games if g.game_date), default="")
        top_def = detail.defenses_run[0].scheme_name if detail.defenses_run else ""
        items.append(
            OpponentProfileListItem(
                team_name=detail.team_name,
                normalized_name=detail.normalized_name,
                games_scouted=detail.games_scouted,
                latest_game_date=latest_date,
                avg_points=detail.avg_points,
                two_pt_pct=detail.two_pt_pct,
                three_pt_pct=detail.three_pt_pct,
                ft_pct=detail.ft_pct,
                efg_pct=detail.efg_pct,
                ppp=detail.ppp,
                top_defense=top_def,
            )
        )
    items.sort(key=lambda i: (-i.games_scouted, -(i.avg_points or 0.0), i.team_name.lower()))
    return items


def build_opponent_profile_detail(team_name_or_key: str, scouts: Iterable) -> OpponentProfileDetailOut | None:
    """Build a multi-game Opponent Profile rollup for one team name (case/punctuation-insensitive)."""
    target_key = normalize_team_profile_key(team_name_or_key)
    if not target_key:
        return None
    grouped = _extract_team_appearances(scouts)
    appearances = grouped.get(target_key)
    if not appearances:
        return None
    return _build_profile_from_appearances(target_key, appearances)
