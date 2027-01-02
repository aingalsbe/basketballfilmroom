"""Redacted public view models for Opponent Scout reports and game box scores."""

from __future__ import annotations

import re
from typing import Any

from app.models import FilmSession, LiveGameSession, OpponentScout, Player

_SENSITIVE_KEY_RE = re.compile(
    r"(visual_notes|player_email|coach_email|email|settings|drive_|google_doc|"
    r"video_|stream_url|hudl_url|gcs_uri|resolved_stream|prompt|photo_path|"
    r"gemini_|estimated_cost|execution_mode|checkpoint)",
    re.IGNORECASE,
)
_EMAIL_RE = re.compile(
    r"(?<![A-Z0-9._%+-])[A-Z0-9._%+-]{1,64}@"
    r"[A-Z0-9](?:[A-Z0-9-]{0,61}[A-Z0-9])?"
    r"(?:\.[A-Z0-9](?:[A-Z0-9-]{0,61}[A-Z0-9])?){0,8}"
    r"\.[A-Z]{2,24}",
    re.IGNORECASE,
)
_COMMON_TLD = (
    "com|net|org|edu|gov|mil|int|io|co|us|uk|ca|au|de|fr|be|tv|me|info|app|dev|"
    "ai|gg|fm|ly|to|cc|xyz|online|site|live|cloud|pro|biz|name|mobi|asia|eu|"
    "nl|se|no|fi|dk|ch|at|es|it|pl|cz|ie|nz|za|in|jp|kr|cn|br|mx|ru|tr|il|ae|sg|hk|tw"
)
_URL_RE = re.compile(r"(?:https?://|gs://)[^\s\"'<>]+", re.IGNORECASE)
_ENCODED_URL_RE = re.compile(r"(?:https?|gs)%3A%2F%2F[^\s\"'<>]+", re.IGNORECASE)
_WWW_URL_RE = re.compile(
    rf"(?<![A-Z0-9.-])www\.(?:[A-Z0-9-]+\.)+(?:{_COMMON_TLD})(?:/[^\s\"'<>]*)?",
    re.IGNORECASE,
)
_BARE_DOMAIN_PATH_RE = re.compile(
    rf"(?<![A-Z0-9.-])(?:[A-Z0-9-]+\.)+(?:{_COMMON_TLD})/[^\s\"'<>]*",
    re.IGNORECASE,
)
_DATA_PATH_RE = re.compile(r"/app/data[^\s\"'<>]*")
_TRAILING_PUNCT = ".,;:!?)]}'\""
_DROP_KEYS = {
    "id",
    "scout_id",
    "session_id",
    "player_id",
    "broadcast_id",
    "events_json",
    "checkpoint_json",
    "report_cards",
    "segments",
    "custom_focus_notes",
}


def _scrub(value: Any) -> Any:
    if isinstance(value, dict):
        cleaned: dict[str, Any] = {}
        for key, item in value.items():
            key_str = str(key)
            if key_str in _DROP_KEYS or _SENSITIVE_KEY_RE.search(key_str):
                continue
            cleaned[key_str] = _scrub(item)
        return cleaned
    if isinstance(value, list):
        return [_scrub(item) for item in value]
    if isinstance(value, str):
        return _scrub_text(value)
    return value


def _redact_keep_punct(match: re.Match[str]) -> str:
    text = match.group(0)
    trail = ""
    while text and text[-1] in _TRAILING_PUNCT:
        trail = text[-1] + trail
        text = text[:-1]
    return f"[redacted]{trail}" if text else match.group(0)


def _scrub_text(value: str) -> str:
    scrubbed = value
    if "@" in scrubbed:
        scrubbed = _EMAIL_RE.sub("[redacted]", scrubbed)
    scrubbed = _URL_RE.sub(_redact_keep_punct, scrubbed)
    scrubbed = _ENCODED_URL_RE.sub(_redact_keep_punct, scrubbed)
    scrubbed = _WWW_URL_RE.sub(_redact_keep_punct, scrubbed)
    scrubbed = _BARE_DOMAIN_PATH_RE.sub(_redact_keep_punct, scrubbed)
    return _DATA_PATH_RE.sub(_redact_keep_punct, scrubbed)


def _player_line_from_scout(row: dict[str, Any]) -> dict[str, Any]:
    return {
        "jersey_number": str(row.get("jersey_number") or ""),
        "player_name": str(row.get("player_name") or ""),
        "points": row.get("points", 0),
        "fg_made": row.get("fg_made", 0),
        "fg_attempted": row.get("fg_attempted", 0),
        "two_pt_made": row.get("two_pt_made", 0),
        "two_pt_attempted": row.get("two_pt_attempted", 0),
        "three_pt_made": row.get("three_pt_made", 0),
        "three_pt_attempted": row.get("three_pt_attempted", 0),
        "ft_made": row.get("ft_made", 0),
        "ft_attempted": row.get("ft_attempted", 0),
        "rebounds": row.get("total_rebounds", row.get("rebounds", 0)),
        "off_rebounds": row.get("offensive_rebounds", row.get("off_rebounds", 0)),
        "def_rebounds": row.get("defensive_rebounds", row.get("def_rebounds", 0)),
        "assists": row.get("assists", 0),
        "steals": row.get("steals", 0),
        "turnovers": row.get("turnovers", 0),
    }


def _team_from_scout(team: dict[str, Any] | None) -> dict[str, Any]:
    team = team if isinstance(team, dict) else {}
    players = team.get("player_box_score") if isinstance(team.get("player_box_score"), list) else []
    return _scrub(
        {
            "name": team.get("team_name") or "",
            "jersey_color": team.get("jersey_color") or "",
            "points": team.get("points", 0),
            "totals": {
                "points": team.get("points", 0),
                "two_pt_made": team.get("two_pt_made", 0),
                "two_pt_attempted": team.get("two_pt_attempted", 0),
                "three_pt_made": team.get("three_pt_made", 0),
                "three_pt_attempted": team.get("three_pt_attempted", 0),
                "ft_made": team.get("ft_made", 0),
                "ft_attempted": team.get("ft_attempted", 0),
                "rebounds": team.get("total_rebounds", 0),
                "off_rebounds": team.get("offensive_rebounds", 0),
                "def_rebounds": team.get("defensive_rebounds", 0),
                "assists": team.get("assists", 0),
                "steals": team.get("steals", 0),
                "turnovers": team.get("turnovers", 0),
                "efg_pct": team.get("efg_pct"),
                "ts_pct": team.get("ts_pct"),
                "ppp": team.get("ppp"),
            },
            "players": [_player_line_from_scout(p) for p in players if isinstance(p, dict)],
            "top_scorers": team.get("top_scorers") or [],
            "top_rebounders": team.get("top_rebounders") or [],
            "three_pt_shooters": team.get("three_pt_shooters") or [],
            "defenses_run": team.get("defenses_run") or [],
            "shot_locations": {
                "rim_paint_made": team.get("rim_paint_made", 0),
                "rim_paint_attempted": team.get("rim_paint_attempted", 0),
                "rim_paint_pct": team.get("rim_paint_pct"),
                "mid_range_made": team.get("mid_range_made", 0),
                "mid_range_attempted": team.get("mid_range_attempted", 0),
                "mid_range_pct": team.get("mid_range_pct"),
            },
            "press_zone": {
                "transition_points": team.get("transition_points", 0),
                "second_chance_points": team.get("second_chance_points", 0),
                "blob_slob_points": team.get("blob_slob_points", 0),
                "defenses_run": team.get("defenses_run") or [],
            },
        }
    )


def redact_scout_view(scout: OpponentScout) -> dict[str, Any]:
    report = scout.report_json if isinstance(scout.report_json, dict) else {}
    brief = report.get("scouting_brief") if isinstance(report.get("scouting_brief"), dict) else {}
    team_a = _team_from_scout(report.get("team_a") if isinstance(report.get("team_a"), dict) else None)
    team_b = _team_from_scout(report.get("team_b") if isinstance(report.get("team_b"), dict) else None)
    return _scrub(
        {
            "kind": "scout",
            "title": scout.title,
            "game_date": scout.game_date,
            "team_a_name": scout.team_a_name,
            "team_b_name": scout.team_b_name,
            "quarter_scores": report.get("quarter_scores") or [],
            "team_a": team_a,
            "team_b": team_b,
            "report_sections": {
                "executive_summary": brief.get("executive_summary") or "",
                "tendencies": {
                    "team_a": brief.get("team_a_tendencies") or [],
                    "team_b": brief.get("team_b_tendencies") or [],
                },
                "sets": brief.get("focus_findings") or [],
                "who_to_key_on": brief.get("game_plan_keys") or [],
                "perimeter_threats": brief.get("perimeter_threat_notes") or [],
                "top_scorers": {
                    "team_a": team_a.get("top_scorers") or [],
                    "team_b": team_b.get("top_scorers") or [],
                },
                "shot_locations": {
                    "team_a": team_a.get("shot_locations") or {},
                    "team_b": team_b.get("shot_locations") or {},
                },
                "press_zone": {
                    "team_a": team_a.get("press_zone") or {},
                    "team_b": team_b.get("press_zone") or {},
                },
            },
            "scoreboard_verification": {
                "status": (report.get("scoreboard_verification") or {}).get("status")
                if isinstance(report.get("scoreboard_verification"), dict)
                else None,
                "summary": (report.get("scoreboard_verification") or {}).get("summary")
                if isinstance(report.get("scoreboard_verification"), dict)
                else "",
            },
        }
    )


def _stat_from_live_row(row: dict[str, Any]) -> dict[str, Any]:
    def _num(key: str) -> Any:
        raw = row.get(key, 0)
        try:
            return int(raw)
        except (TypeError, ValueError):
            try:
                return float(raw)
            except (TypeError, ValueError):
                return raw

    name = str(row.get("Playername") or row.get("player_name") or "")
    jersey = ""
    player_name = name
    match = re.match(r"^#(\d+)\s+(.*)$", name)
    if match:
        jersey = match.group(1)
        player_name = match.group(2)
    return {
        "jersey_number": jersey or str(row.get("jersey_number") or ""),
        "player_name": player_name,
        "stats": {
            "points": _num("PTS") if "PTS" in row else row.get("points", 0),
            "fg_made": _num("FGM") if "FGM" in row else row.get("fg_made", 0),
            "fg_attempted": _num("FGA") if "FGA" in row else row.get("fg_attempted", 0),
            "two_pt_made": _num("2FGM") if "2FGM" in row else row.get("two_pt_made", 0),
            "two_pt_attempted": _num("2FGA") if "2FGA" in row else row.get("two_pt_attempted", 0),
            "three_pt_made": _num("3FGM") if "3FGM" in row else row.get("three_pt_made", 0),
            "three_pt_attempted": _num("3FGA") if "3FGA" in row else row.get("three_pt_attempted", 0),
            "ft_made": _num("FTM") if "FTM" in row else row.get("ft_made", 0),
            "ft_attempted": _num("FTA") if "FTA" in row else row.get("ft_attempted", 0),
            "rebounds": _num("TReb") if "TReb" in row else row.get("rebounds", 0),
            "off_rebounds": _num("ORB") if "ORB" in row else row.get("off_rebounds", 0),
            "def_rebounds": _num("DRB") if "DRB" in row else row.get("def_rebounds", 0),
            "assists": _num("AST") if "AST" in row else row.get("assists", 0),
            "steals": _num("STL") if "STL" in row else row.get("steals", 0),
            "blocks": _num("BLK") if "BLK" in row else row.get("blocks", 0),
            "turnovers": _num("TO") if "TO" in row else row.get("turnovers", 0),
            "fouls": _num("FOL") if "FOL" in row else row.get("fouls"),
        },
    }


def _totals_from_live(row: dict[str, Any] | None) -> dict[str, Any]:
    line = _stat_from_live_row(row or {})
    return line["stats"]


def redact_live_game_view(game: LiveGameSession) -> dict[str, Any]:
    box = game.box_score_json if isinstance(game.box_score_json, dict) else {}
    players = box.get("our_players") if isinstance(box.get("our_players"), list) else []
    return _scrub(
        {
            "kind": "game",
            "schema_version": "1.0.0",
            "title": game.title,
            "game": {
                "date": game.game_date,
                "quarter_length_min": game.quarter_length_min,
                "final_score": {
                    "our_team": box.get("our_score", game.our_score),
                    "opponent": box.get("opponent_score", game.opponent_score),
                },
            },
            "teams": {
                "our_team": {
                    "name": game.our_team_name,
                    "players": [_stat_from_live_row(p) for p in players if isinstance(p, dict)],
                    "totals": _totals_from_live(box.get("our_totals") if isinstance(box.get("our_totals"), dict) else {}),
                },
                "opponent": {
                    "name": game.opponent_name,
                    "players": [],
                    "totals": _totals_from_live(
                        box.get("opponent_totals") if isinstance(box.get("opponent_totals"), dict) else {}
                    ),
                },
            },
        }
    )


def redact_film_session_view(session: FilmSession, roster: list[Player] | None = None) -> dict[str, Any]:
    official = session.official_stats_json if isinstance(session.official_stats_json, dict) else {}
    games = official.get("games") if isinstance(official.get("games"), list) else []
    game = games[0] if games and isinstance(games[0], dict) else official
    players_raw = game.get("players") if isinstance(game.get("players"), list) else []
    roster_by_name = {(p.full_name or "").strip().lower(): p for p in (roster or [])}

    players: list[dict[str, Any]] = []
    for row in players_raw:
        if not isinstance(row, dict):
            continue
        name = str(row.get("player_name") or row.get("full_name") or "")
        roster_player = roster_by_name.get(name.strip().lower())
        jersey = str(row.get("player_num") or row.get("jersey_number") or "")
        if not jersey and roster_player:
            jersey = roster_player.game_jersey
        players.append(
            {
                "jersey_number": jersey,
                "player_name": name,
                "stats": {
                    "points": row.get("points", 0),
                    "fg_made": row.get("fg_made", row.get("fgm", 0)),
                    "fg_attempted": row.get("fg_attempted", row.get("fga", 0)),
                    "three_pt_made": row.get("three_pt_made", row.get("threes_made", 0)),
                    "three_pt_attempted": row.get("three_pt_attempted", row.get("three_attempts", 0)),
                    "ft_made": row.get("ft_made", 0),
                    "ft_attempted": row.get("ft_attempted", 0),
                    "rebounds": row.get("rebounds", 0),
                    "assists": row.get("assists", 0),
                    "steals": row.get("steals", 0),
                    "blocks": row.get("blocks", 0),
                    "turnovers": row.get("turnovers", 0),
                    "fouls": row.get("fouls"),
                },
            }
        )

    summary = session.team_summary_json if isinstance(session.team_summary_json, dict) else {}
    return _scrub(
        {
            "kind": "game",
            "schema_version": "1.0.0",
            "title": session.title,
            "game": {
                "date": session.session_date,
                "final_score": {
                    "our_team": game.get("team_points"),
                    "opponent": None,
                },
            },
            "teams": {
                "our_team": {
                    "name": "Our Team",
                    "players": players,
                    "totals": {
                        "points": game.get("team_points"),
                        "rebounds": game.get("team_rebounds"),
                        "assists": game.get("team_assists"),
                        "steals": game.get("team_steals"),
                        "blocks": game.get("team_blocks"),
                        "turnovers": game.get("team_turnovers"),
                        "fouls": game.get("team_fouls"),
                    },
                },
                "opponent": {
                    "name": session.opponent or "Opponent",
                    "players": [],
                    "totals": {},
                },
            },
            "summary": {
                "overall_team_grade": summary.get("overall_team_grade") or "",
                "headline": summary.get("headline") or summary.get("executive_summary") or "",
            },
        }
    )
