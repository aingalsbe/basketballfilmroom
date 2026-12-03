"""Opponent Scout AI Pipeline: watches Hudl game film for both teams with always-on General Stats & configurable focuses."""

from __future__ import annotations

import asyncio
import csv
import io
import json
import logging
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from app.config import settings
from app.schemas import (
    CoarseActivityScanOutput,
    DefenseSchemeObservation,
    DefenseSchemeSummary,
    FocusFinding,
    FocusObservation,
    FocusTargetTeam,
    OpponentScoutEvent,
    OpponentScoutReportOutput,
    OpponentScoutingBriefOutput,
    OpponentWatcherWindowOutput,
    TeamBoxStats,
    TeamSide,
    ThreePointShooterStat,
    TopRebounderStat,
    TopScorerStat,
)
from app.services.gemini_client import GeminiClient, _is_retryable_gemini_error
from app.services.media_prep import (
    VideoWindow,
    build_analysis_windows,
    build_windows_from_active_intervals,
    format_seconds_to_ts,
    parse_timestamp_to_seconds,
    probe_video_metadata,
    slice_window_with_ffmpeg,
)

logger = logging.getLogger(__name__)

ScoutProgressCallback = Callable[[str, int, str], None]

_CONF_RANK = {"high": 3, "medium": 2, "low": 1}

DEFAULT_CORE_FOCUSES: tuple[str, ...] = ("three_pt_shooters", "top_scorers", "defenses_run")
STAT_COMPUTED_FOCUSES: frozenset[str] = frozenset(
    {"three_pt_shooters", "top_scorers", "defenses_run", "top_rebounders"}
)


@dataclass
class FocusSpec:
    slug: str
    name: str
    prompt_instructions: str = ""
    is_builtin: bool = False


def target_sides_for_scope(focus_target_team: str) -> set[TeamSide]:
    cleaned = (focus_target_team or "both").strip().lower()
    if cleaned == "team_a":
        return {"team_a"}
    if cleaned == "team_b":
        return {"team_b"}
    return {"team_a", "team_b"}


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


def canonicalize_defense_scheme(raw: str) -> str:
    """Normalize defensive scheme names so '2-3', '2-3 zone', and '2-3 Zone' aggregate cleanly."""
    cleaned = re.sub(r"\s+", " ", (raw or "").strip())
    if not cleaned:
        return "Other Defense"
    low = cleaned.lower().replace("–", "-").replace("—", "-")

    patterns: list[tuple[str, str]] = [
        (r"\b(full[\s-]*court[\s-]*man|man[\s-]*press)\b", "Full-Court Man Press"),
        (r"\b2[\s-]*2[\s-]*1\b", "2-2-1 Press"),
        (r"\b1[\s-]*2[\s-]*2\b", "1-2-2 Press"),
        (r"\b1[\s-]*2[\s-]*1[\s-]*1\b|diamond[\s-]*press", "1-2-1-1 Diamond Press"),
        (r"\b2[\s-]*3\b", "2-3 Zone"),
        (r"\b3[\s-]*2\b", "3-2 Zone"),
        (r"\b1[\s-]*3[\s-]*1\b", "1-3-1 Zone"),
        (r"\b1[\s-]*2[\s-]*2\s*zone\b", "1-2-2 Zone"),
        (r"\bbox[\s-]*(?:and|&|\+)[\s-]*1\b", "Box-and-1"),
        (r"\btriangle[\s-]*(?:and|&|\+)[\s-]*2\b", "Triangle-and-2"),
        (r"\bmatch[\s-]*up\s*zone\b", "Matchup Zone"),
        (r"\b(man[\s-]*to[\s-]*man|m2m|\bman\b)\b", "Man-to-Man"),
    ]
    for pat, label in patterns:
        if re.search(pat, low):
            return label
    return cleaned.title() if cleaned.islower() else cleaned


def _pct(made: int, attempted: int) -> float | None:
    if attempted <= 0:
        return None
    return round((made / attempted) * 100.0, 1)


def _reconcile_team_by_color(
    assigned: TeamSide,
    jersey_color_seen: str,
    team_a_color: str,
    team_b_color: str,
) -> TeamSide:
    """If both team jersey colors are known and the observed uniform unambiguously matches the other team, fix attribution."""
    seen = (jersey_color_seen or "").strip().lower()
    ca = (team_a_color or "").strip().lower()
    cb = (team_b_color or "").strip().lower()
    if not seen or not ca or not cb or ca == cb:
        return assigned

    def _color_tokens(val: str) -> set[str]:
        return {tok for tok in re.split(r"[^a-z]+", val) if len(tok) >= 3}

    seen_toks = _color_tokens(seen)
    a_toks = _color_tokens(ca)
    b_toks = _color_tokens(cb)
    matches_a = bool(seen_toks & a_toks) or (ca in seen)
    matches_b = bool(seen_toks & b_toks) or (cb in seen)

    if matches_a and not matches_b:
        return "team_a"
    if matches_b and not matches_a:
        return "team_b"
    return assigned


def aggregate_defense_observations(
    raw_observations: list[DefenseSchemeObservation],
) -> tuple[list[DefenseSchemeSummary], list[DefenseSchemeSummary]]:
    """Deduplicate overlapping defensive scheme sightings and compute usage % & timestamps per team."""
    normalized: list[DefenseSchemeObservation] = []
    for obs in raw_observations:
        try:
            ts_sec = obs.timestamp_sec if obs.timestamp_sec > 0 else parse_timestamp_to_seconds(obs.timestamp)
        except ValueError:
            ts_sec = max(0.0, float(obs.timestamp_sec or 0.0))
        scheme = canonicalize_defense_scheme(obs.scheme_name)
        normalized.append(
            obs.model_copy(
                update={
                    "timestamp_sec": ts_sec,
                    "timestamp": format_seconds_to_ts(ts_sec),
                    "scheme_name": scheme,
                }
            )
        )

    normalized.sort(key=lambda o: (o.team, o.timestamp_sec, o.scheme_name))
    deduped: list[DefenseSchemeObservation] = []
    for obs in normalized:
        is_dup = False
        for prev in reversed(deduped):
            if prev.team != obs.team:
                break
            if obs.timestamp_sec - prev.timestamp_sec > 12.0:
                break
            if prev.scheme_name == obs.scheme_name:
                is_dup = True
                break
        if not is_dup:
            deduped.append(obs)

    def _summarize(team_key: TeamSide) -> list[DefenseSchemeSummary]:
        team_obs = [o for o in deduped if o.team == team_key]
        total = len(team_obs)
        if total == 0:
            return []
        grouped: dict[str, dict] = {}
        for o in team_obs:
            rec = grouped.setdefault(o.scheme_name, {"count": 0, "timestamps": [], "notes": []})
            rec["count"] += 1
            if o.timestamp not in rec["timestamps"]:
                rec["timestamps"].append(o.timestamp)
            note_bits = [b.strip() for b in (o.trigger_or_context, o.notes) if b and b.strip()]
            combined_note = " — ".join(note_bits)
            if combined_note and combined_note not in rec["notes"] and len(rec["notes"]) < 4:
                rec["notes"].append(combined_note)

        summaries = [
            DefenseSchemeSummary(
                scheme_name=scheme,
                occurrences=rec["count"],
                estimated_share_pct=round((rec["count"] / total) * 100.0, 1),
                timestamps=rec["timestamps"][:10],
                notes=rec["notes"],
            )
            for scheme, rec in grouped.items()
        ]
        summaries.sort(key=lambda s: (-s.occurrences, s.scheme_name))
        return summaries

    return _summarize("team_a"), _summarize("team_b")


def deduplicate_focus_observations(raw_observations: list[FocusObservation]) -> list[FocusObservation]:
    """Deduplicate overlapping window observations for custom & tactical focuses."""
    normalized: list[FocusObservation] = []
    for obs in raw_observations:
        if not (obs.observation or "").strip():
            continue
        try:
            ts_sec = obs.timestamp_sec if obs.timestamp_sec > 0 else parse_timestamp_to_seconds(obs.timestamp)
        except ValueError:
            ts_sec = max(0.0, float(obs.timestamp_sec or 0.0))
        normalized.append(
            obs.model_copy(
                update={
                    "timestamp_sec": ts_sec,
                    "timestamp": format_seconds_to_ts(ts_sec),
                    "focus_key": (obs.focus_key or "custom_notes").strip(),
                    "observation": obs.observation.strip(),
                }
            )
        )

    normalized.sort(key=lambda o: (o.focus_key, o.team, o.timestamp_sec))
    deduped: list[FocusObservation] = []
    for obs in normalized:
        is_dup = False
        obs_words = set(obs.observation.lower().split())
        for prev in reversed(deduped):
            if prev.focus_key != obs.focus_key or prev.team != obs.team:
                break
            if obs.timestamp_sec - prev.timestamp_sec > 10.0:
                break
            prev_words = set(prev.observation.lower().split())
            overlap = len(obs_words & prev_words) / max(1, len(obs_words | prev_words))
            if overlap >= 0.45:
                is_dup = True
                break
        if not is_dup:
            deduped.append(obs)
    return deduped


def coordinate_and_calculate_opponent_stats(
    raw_events: list[OpponentScoutEvent],
    team_a_name: str,
    team_b_name: str,
    team_a_color: str = "",
    team_b_color: str = "",
    selected_focus_keys: list[str] | None = None,
    focus_target_team: FocusTargetTeam = "both",
    defense_observations: list[DefenseSchemeObservation] | None = None,
) -> tuple[list[OpponentScoutEvent], TeamBoxStats, TeamBoxStats]:
    """Stage 2 Deterministic Coordinator: deduplicate overlapping windows & compute General Stats + enabled focus stats."""
    active_focuses = set(selected_focus_keys) if selected_focus_keys is not None else {"three_pt_shooters"}
    target_sides = target_sides_for_scope(focus_target_team)

    normalized: list[OpponentScoutEvent] = []
    for ev in raw_events:
        try:
            ts_sec = ev.timestamp_sec if ev.timestamp_sec > 0 else parse_timestamp_to_seconds(ev.timestamp)
        except ValueError:
            ts_sec = max(0.0, float(ev.timestamp_sec or 0.0))

        team = _reconcile_team_by_color(ev.team, ev.jersey_color_seen, team_a_color, team_b_color)
        jersey = normalize_jersey_number(ev.player_jersey)
        normalized.append(
            ev.model_copy(
                update={
                    "timestamp_sec": ts_sec,
                    "timestamp": format_seconds_to_ts(ts_sec),
                    "team": team,
                    "player_jersey": jersey,
                }
            )
        )

    normalized.sort(key=lambda e: (e.timestamp_sec, e.team, e.event_type))

    # Deduplicate overlapping 8-second window boundary duplicates
    deduped: list[OpponentScoutEvent] = []
    for ev in normalized:
        merged = False
        for idx in range(len(deduped) - 1, -1, -1):
            prev = deduped[idx]
            dt_sec = ev.timestamp_sec - prev.timestamp_sec
            if dt_sec > 6.0:
                break
            if prev.team != ev.team or prev.event_type != ev.event_type:
                continue

            # Keep consecutive free throws by the same shooter (e.g. 2-shot foul ~4s apart) distinct if >= 3s apart
            if ev.event_type in ("ft_make", "ft_miss") and dt_sec >= 3.0:
                continue

            both_have_distinct_jerseys = (
                bool(prev.player_jersey)
                and bool(ev.player_jersey)
                and prev.player_jersey != ev.player_jersey
            )
            if both_have_distinct_jerseys and dt_sec > 2.5:
                continue

            prev_rank = _CONF_RANK.get(prev.confidence, 1)
            curr_rank = _CONF_RANK.get(ev.confidence, 1)
            best_jersey = prev.player_jersey or ev.player_jersey
            if prev.player_jersey and ev.player_jersey and curr_rank > prev_rank:
                best_jersey = ev.player_jersey
            best_desc = (
                ev.description if (curr_rank > prev_rank and ev.description) else (prev.description or ev.description)
            )
            best_conf = ev.confidence if curr_rank > prev_rank else prev.confidence
            best_color = prev.jersey_color_seen or ev.jersey_color_seen
            deduped[idx] = prev.model_copy(
                update={
                    "player_jersey": best_jersey,
                    "description": best_desc,
                    "confidence": best_conf,
                    "jersey_color_seen": best_color,
                }
            )
            merged = True
            break

        if not merged:
            deduped.append(ev)

    def_a, def_b = aggregate_defense_observations(defense_observations or [])
    def_by_side: dict[TeamSide, list[DefenseSchemeSummary]] = {"team_a": def_a, "team_b": def_b}

    def _compute_team(team_key: TeamSide, team_name: str, jersey_color: str) -> TeamBoxStats:
        two_m = 0
        two_a = 0
        three_m = 0
        three_a = 0
        ft_m = 0
        ft_a = 0
        oreb = 0
        dreb = 0
        tov = 0
        stl = 0
        ast = 0

        shooter_map: dict[str, dict] = {}
        scorer_map: dict[str, dict] = {}
        rebounder_map: dict[str, dict] = {}
        unattr_3m = 0
        unattr_3a = 0

        def _scorer(jersey: str) -> dict:
            return scorer_map.setdefault(
                jersey,
                {"two_m": 0, "two_a": 0, "three_m": 0, "three_a": 0, "ft_m": 0, "ft_a": 0, "ts": []},
            )

        def _reb(jersey: str) -> dict:
            return rebounder_map.setdefault(jersey, {"oreb": 0, "dreb": 0, "ts": []})

        for ev in deduped:
            if ev.team != team_key:
                continue
            et = ev.event_type
            j = ev.player_jersey
            if et == "two_pt_make":
                two_m += 1
                two_a += 1
                if j:
                    sc = _scorer(j)
                    sc["two_m"] += 1
                    sc["two_a"] += 1
                    sc["ts"].append(ev.timestamp)
            elif et == "two_pt_miss":
                two_a += 1
                if j:
                    _scorer(j)["two_a"] += 1
            elif et == "three_pt_make":
                three_m += 1
                three_a += 1
                if j:
                    rec = shooter_map.setdefault(j, {"made": 0, "att": 0, "made_ts": [], "miss_ts": []})
                    rec["made"] += 1
                    rec["att"] += 1
                    rec["made_ts"].append(ev.timestamp)
                    sc = _scorer(j)
                    sc["three_m"] += 1
                    sc["three_a"] += 1
                    sc["ts"].append(ev.timestamp)
                else:
                    unattr_3m += 1
                    unattr_3a += 1
            elif et == "three_pt_miss":
                three_a += 1
                if j:
                    rec = shooter_map.setdefault(j, {"made": 0, "att": 0, "made_ts": [], "miss_ts": []})
                    rec["att"] += 1
                    rec["miss_ts"].append(ev.timestamp)
                    _scorer(j)["three_a"] += 1
                else:
                    unattr_3a += 1
            elif et == "ft_make":
                ft_m += 1
                ft_a += 1
                if j:
                    sc = _scorer(j)
                    sc["ft_m"] += 1
                    sc["ft_a"] += 1
                    sc["ts"].append(ev.timestamp)
            elif et == "ft_miss":
                ft_a += 1
                if j:
                    _scorer(j)["ft_a"] += 1
            elif et == "offensive_rebound":
                oreb += 1
                if j:
                    rb = _reb(j)
                    rb["oreb"] += 1
                    rb["ts"].append(ev.timestamp)
            elif et == "defensive_rebound":
                dreb += 1
                if j:
                    rb = _reb(j)
                    rb["dreb"] += 1
                    rb["ts"].append(ev.timestamp)
            elif et == "turnover":
                tov += 1
            elif et == "steal":
                stl += 1
            elif et == "assist":
                ast += 1

        in_focus_scope = team_key in target_sides

        # 1. Identify 3PT Shooters (1+ made 3PT) when enabled for this team
        shooters: list[ThreePointShooterStat] = []
        if in_focus_scope and "three_pt_shooters" in active_focuses:
            for jersey, rec in shooter_map.items():
                if rec["made"] >= 1:
                    pct_val = round((rec["made"] / max(1, rec["att"])) * 100.0, 1)
                    shooters.append(
                        ThreePointShooterStat(
                            jersey_number=jersey,
                            three_pt_made=rec["made"],
                            three_pt_attempted=rec["att"],
                            three_pt_pct=pct_val,
                            made_timestamps=rec["made_ts"],
                            miss_timestamps=rec["miss_ts"],
                        )
                    )
            shooters.sort(
                key=lambda s: (
                    -s.three_pt_made,
                    -s.three_pt_pct,
                    -s.three_pt_attempted,
                    int(s.jersey_number) if s.jersey_number.isdigit() else 999,
                    s.jersey_number,
                )
            )

        # 2. Top 2 Scorers (2*2PM + 3*3PM + FTM) when enabled for this team
        top_scorers: list[TopScorerStat] = []
        if in_focus_scope and "top_scorers" in active_focuses:
            candidates: list[TopScorerStat] = []
            for jersey, sc in scorer_map.items():
                pts = sc["two_m"] * 2 + sc["three_m"] * 3 + sc["ft_m"]
                if pts > 0:
                    candidates.append(
                        TopScorerStat(
                            jersey_number=jersey,
                            points=pts,
                            two_pt_made=sc["two_m"],
                            two_pt_attempted=sc["two_a"],
                            three_pt_made=sc["three_m"],
                            three_pt_attempted=sc["three_a"],
                            ft_made=sc["ft_m"],
                            ft_attempted=sc["ft_a"],
                            scoring_timestamps=sc["ts"][:12],
                        )
                    )
            candidates.sort(
                key=lambda c: (
                    -c.points,
                    -(c.two_pt_made + c.three_pt_made),
                    -c.three_pt_made,
                    int(c.jersey_number) if c.jersey_number.isdigit() else 999,
                    c.jersey_number,
                )
            )
            top_scorers = candidates[:2]

        # 3. Top Rebounders when enabled for this team
        top_rebounders: list[TopRebounderStat] = []
        if in_focus_scope and "top_rebounders" in active_focuses:
            reb_candidates: list[TopRebounderStat] = []
            for jersey, rb in rebounder_map.items():
                tot_r = rb["oreb"] + rb["dreb"]
                if tot_r > 0:
                    reb_candidates.append(
                        TopRebounderStat(
                            jersey_number=jersey,
                            total_rebounds=tot_r,
                            offensive_rebounds=rb["oreb"],
                            defensive_rebounds=rb["dreb"],
                            rebound_timestamps=rb["ts"][:10],
                        )
                    )
            reb_candidates.sort(
                key=lambda r: (
                    -r.total_rebounds,
                    -r.offensive_rebounds,
                    int(r.jersey_number) if r.jersey_number.isdigit() else 999,
                    r.jersey_number,
                )
            )
            top_rebounders = reb_candidates[:3]

        # 4. Defenses Run when enabled for this team
        defenses_run = def_by_side[team_key] if (in_focus_scope and "defenses_run" in active_focuses) else []

        return TeamBoxStats(
            team_key=team_key,
            team_name=team_name,
            jersey_color=jersey_color,
            two_pt_made=two_m,
            two_pt_attempted=two_a,
            two_pt_pct=_pct(two_m, two_a),
            three_pt_made=three_m,
            three_pt_attempted=three_a,
            three_pt_pct=_pct(three_m, three_a),
            ft_made=ft_m,
            ft_attempted=ft_a,
            total_rebounds=oreb + dreb,
            offensive_rebounds=oreb,
            defensive_rebounds=dreb,
            turnovers=tov,
            steals=stl,
            assists=ast,
            three_pt_shooters=shooters,
            unattributed_three_pt_made=unattr_3m if (in_focus_scope and "three_pt_shooters" in active_focuses) else 0,
            unattributed_three_pt_attempted=unattr_3a if (in_focus_scope and "three_pt_shooters" in active_focuses) else 0,
            top_scorers=top_scorers,
            top_rebounders=top_rebounders,
            defenses_run=defenses_run,
        )

    team_a_stats = _compute_team("team_a", team_a_name, team_a_color)
    team_b_stats = _compute_team("team_b", team_b_name, team_b_color)
    return deduped, team_a_stats, team_b_stats


@dataclass
class OpponentScoutResult:
    execution_mode: str
    verified_events: list[OpponentScoutEvent]
    report: OpponentScoutReportOutput
    gemini_file_name: str = ""
    gemini_file_uri: str = ""


class OpponentScoutPipeline:
    """Watches full game film (Hudl Fan stream MP4 or GCS URI) with always-on General Stats and configurable focuses."""

    def __init__(self, gemini: GeminiClient | None = None) -> None:
        self.gemini = gemini or GeminiClient()

    def _build_watcher_prompt(
        self,
        window: VideoWindow,
        team_a_name: str,
        team_b_name: str,
        team_a_color: str,
        team_b_color: str,
        focus_specs: list[FocusSpec] | None = None,
        focus_target_team: FocusTargetTeam = "both",
        custom_focus_notes: str = "",
    ) -> str:
        specs = focus_specs or []
        active_slugs = {f.slug for f in specs}
        color_a = team_a_color.strip().upper() if team_a_color.strip() else "HOME / LIGHTER / FIRST-LISTED UNIFORM"
        color_b = team_b_color.strip().upper() if team_b_color.strip() else "AWAY / DARKER / SECOND-LISTED UNIFORM"
        span = f"{format_seconds_to_ts(window.start_sec)} – {format_seconds_to_ts(window.end_sec)}"

        if focus_target_team == "team_a":
            target_desc = f'ONLY "{team_a_name}" (team_a) for optional focuses below (still chart General Stats for BOTH teams!)'
        elif focus_target_team == "team_b":
            target_desc = f'ONLY "{team_b_name}" (team_b) for optional focuses below (still chart General Stats for BOTH teams!)'
        else:
            target_desc = f'BOTH "{team_a_name}" (team_a) AND "{team_b_name}" (team_b)'

        extra_blocks: list[str] = []

        if "three_pt_shooters" in active_slugs:
            extra_blocks.append(
                "- [FOCUS: three_pt_shooters] CRITICAL: Read the shooter's jersey number on EVERY 3-point attempt (both made AND missed) "
                "for the target team(s). Watch before release, follow-through, and jogging back on defense. Put digits only in player_jersey."
            )

        if "top_scorers" in active_slugs:
            extra_blocks.append(
                "- [FOCUS: top_scorers] CRITICAL: Read the shooter's jersey number on ALL 2-point shots, 3-point shots, AND Free Throws "
                "for the target team(s). Log free throws strictly as event_type='ft_make' or 'ft_miss' (NEVER as two_pt_make/miss) so exact total points can be calculated."
            )

        if "top_rebounders" in active_slugs:
            extra_blocks.append(
                "- [FOCUS: top_rebounders] Read the rebounder's jersey number on offensive_rebound and defensive_rebound events whenever visible."
            )

        if "defenses_run" in active_slugs:
            extra_blocks.append(
                "- [FOCUS: defenses_run] Log defensive schemes deployed by the target team(s) in `defense_observations` "
                "(e.g., 'Man-to-Man', '2-3 Zone', '3-2 Zone', '1-3-1 Zone', '2-2-1 Press', '1-2-2 Press', 'Full-Court Man Press', 'Box-and-1'). "
                "Include timestamp, defending team, trigger_or_context (e.g., 'After made FT', 'Half-court base', 'Switches ball screens'), and tactical notes."
            )

        narrative_specs = [f for f in specs if f.slug not in STAT_COMPUTED_FOCUSES]
        for spec in narrative_specs:
            instr = spec.prompt_instructions.strip() or f"Observe and document key film evidence for {spec.name}."
            extra_blocks.append(
                f"- [FOCUS: {spec.slug} — {spec.name}] Log timestamped observations in `focus_observations` using focus_key='{spec.slug}': {instr}"
            )

        if custom_focus_notes.strip():
            extra_blocks.append(
                f"- [FOCUS: custom_notes — Coach Custom Focus] Log timestamped observations in `focus_observations` using focus_key='custom_notes' "
                f"answering: {custom_focus_notes.strip()}"
            )

        ft_rule = (
            "Log Free Throws strictly as 'ft_make' or 'ft_miss' (NEVER as two_pt_make/miss)."
            if "top_scorers" in active_slugs
            else "DO NOT log free throws as two_pt_make or two_pt_miss (leave free throws out unless Top 2 Scorers is enabled)."
        )

        focus_section = (
            f"\nADDITIONAL SELECTED SCOUTING FOCUSES (Target Scope: {target_desc}):\n" + "\n".join(extra_blocks)
            if extra_blocks
            else "\nADDITIONAL FOCUSES: None selected (General Stats only — leave defense_observations and focus_observations empty)."
        )

        return f"""
You are a meticulous varsity basketball film statistician charting live play-by-play statistics for BOTH teams in a game film window ({span}).

TEAMS & UNIFORM GROUNDING (CRITICAL — NEVER SWAP TEAMS):
- team_a = "{team_a_name}" | Uniform: {color_a}
- team_b = "{team_b_name}" | Uniform: {color_b}
- Populate team_a_observed_color and team_b_observed_color with the actual jersey colors you observe on court.
- For EVERY logged event, fill jersey_color_seen with the visible jersey color of the player involved.

ALWAYS-ON GENERAL STATS CHARTING RULES (BOTH TEAMS — LOG EVERY LIVE PLAY CHRONOLOGICALLY):
1. two_pt_make / two_pt_miss:
   - Log EVERY field goal attempt taken INSIDE the 3-point arc (layups, dunks, runners, floaters, paint finishes, mid-range jumpers).
   - {ft_rule}
2. three_pt_make / three_pt_miss:
   - Log EVERY field goal attempt taken with BOTH feet behind the 3-point arc.
   - Put digits only in player_jersey (e.g., "14", "0", "00") whenever readable; leave "" only if occluded.
3. offensive_rebound / defensive_rebound:
   - After every missed field goal that stays live, log who secures the board:
     * offensive_rebound (same team that missed)
     * defensive_rebound (defending team)
4. turnover:
   - Offensive team loses possession without a shot (bad pass, travel, double dribble, offensive foul, out of bounds, violation, or stripped/picked).
5. steal:
   - DEFENSIVE team actively intercepts a pass or strips the ball handler (live-ball steal produces BOTH a 'turnover' for offense AND a 'steal' for defense).
6. assist:
   - Scoring team's pass directly leading to a made 2PT or 3PT field goal.
{focus_section}

TIMESTAMP & OUTPUT RULES:
- Report event timestamps relative to the start of this video clip (MM:SS) or absolute game time (MM:SS); be consistent and accurate to the second.
- If this window contains only halftime, timeout, or dead time, return empty lists.
- Keep team_a_observed_color and team_b_observed_color to 1-2 words (e.g., "White", "Blue"). Keep every description, note, and observation concise (<= 12 words) with zero repeated text.

Return strict JSON matching OpponentWatcherWindowOutput.
""".strip()

    async def _run_dead_time_scan(self, remote_uri: str, total_duration_sec: float) -> CoarseActivityScanOutput | None:
        prompt = f"""
You are scanning a basketball game film ({format_seconds_to_ts(total_duration_sec)} total) to locate ACTIVE BASKETBALL PLAY intervals so we skip dead time.

Identify contiguous [start_ts, end_ts] intervals of live game play (quarters, live possessions).
SKIP long dead time (>= 45 seconds): pre-game warmups, halftime, timeouts, between-quarter breaks, post-game handshakes, or empty court.

Return strict JSON matching CoarseActivityScanOutput.
""".strip()
        try:
            return await self.gemini.analyze_remote_video(
                file_uri=remote_uri,
                prompt=prompt,
                response_schema=CoarseActivityScanOutput,
                model=settings.gemini_lite_model,
                label="opponent-scout-pass0",
                media_processing="AGENTIC",
                thinking_level="LOW",
            )
        except Exception:
            return None

    async def _synthesize_brief(
        self,
        title: str,
        team_a: TeamBoxStats,
        team_b: TeamBoxStats,
        events: list[OpponentScoutEvent],
        focus_specs: list[FocusSpec],
        focus_target_team: FocusTargetTeam,
        custom_focus_notes: str,
        focus_observations: list[FocusObservation],
        report_style: str = "clipboard",
    ) -> OpponentScoutingBriefOutput:
        active_slugs = {f.slug for f in focus_specs}
        narrative_specs = [f for f in focus_specs if f.slug not in STAT_COMPUTED_FOCUSES]
        required_finding_topics: list[dict[str, str]] = [
            {"focus_key": s.slug, "focus_title": s.name, "instructions": s.prompt_instructions}
            for s in narrative_specs
        ]
        if custom_focus_notes.strip():
            required_finding_topics.append(
                {
                    "focus_key": "custom_notes",
                    "focus_title": "Coach Custom Focus",
                    "instructions": custom_focus_notes.strip(),
                }
            )

        style_guide = (
            "WRITING STYLE — DETAILED SCOUTING REPORT: Thorough, evidence-backed coaching notes with exact [MM:SS] timestamps."
            if (report_style or "").strip().lower() == "detailed"
            else (
                "WRITING STYLE — COACH'S CLIPBOARD (CONCISE 1-PAGE): Punchy, scannable hoops bullets, zero fluff. "
                "Executive summary <= 50 words; tendencies & focus bullets <= 16 words each with [MM:SS] citations."
            )
        )

        target_label = (
            f"Team A ({team_a.team_name}) ONLY"
            if focus_target_team == "team_a"
            else (f"Team B ({team_b.team_name}) ONLY" if focus_target_team == "team_b" else "BOTH Teams")
        )

        sample_3pt = (
            [e.model_dump() for e in events if e.event_type in ("three_pt_make", "three_pt_miss")][:35]
            if "three_pt_shooters" in active_slugs
            else []
        )
        obs_payload = [o.model_dump() for o in focus_observations][:60]

        prompt = f"""
You are an elite varsity basketball advance scout writing an actionable Opponent Scouting Brief for "{title}".

{style_guide}

FOCUS TARGET SCOPE FOR EXTRA FOCUSES: {target_label}
SELECTED FOCUS MODULES: {[f.name for f in focus_specs]}

EXACT COMPUTED STATS (DO NOT ALTER ANY NUMBERS OR PERCENTAGES):
Team A ({team_a.team_name}):
{json.dumps(team_a.model_dump(), indent=2)}

Team B ({team_b.team_name}):
{json.dumps(team_b.model_dump(), indent=2)}

3PT SHOT LOG SAMPLE (if enabled):
{json.dumps(sample_3pt, indent=2)}

CHARTED FOCUS OBSERVATIONS FROM FILM:
{json.dumps(obs_payload, indent=2)}

REQUIRED `focus_findings` TOPICS (generate exactly 1 FocusFinding entry per item below; leave focus_findings=[] if empty):
{json.dumps(required_finding_topics, indent=2)}

INSTRUCTIONS:
- Highlight shooting splits (2PT% & 3PT%), rebounding battles (total vs offensive), turnovers/steals, and assists.
- If "three_pt_shooters" is selected, populate perimeter_threat_notes calling out identified 3PT shooters by team, #jersey, and exact 3PM/3PA (3PT%). Otherwise leave perimeter_threat_notes empty.
- If "top_scorers" or "defenses_run" or "top_rebounders" are selected, weave those exact findings into executive_summary, tendencies, and game_plan_keys.
- For each topic in REQUIRED `focus_findings`, ground team_a_notes / team_b_notes strictly in the charted film observations with [MM:SS] timestamps (if focus_target_team is team_a, leave team_b_notes empty; if team_b, leave team_a_notes empty).
- Return strict JSON matching OpponentScoutingBriefOutput.
""".strip()
        return await self.gemini.generate_structured(
            prompt=prompt,
            response_schema=OpponentScoutingBriefOutput,
            model=settings.gemini_pro_model,
            thinking_level=settings.gemini_stage3_thinking,
        )

    async def run(
        self,
        title: str,
        team_a_name: str,
        team_b_name: str,
        team_a_color: str = "",
        team_b_color: str = "",
        focus_specs: list[FocusSpec] | None = None,
        focus_target_team: FocusTargetTeam = "both",
        custom_focus_notes: str = "",
        report_style: str = "clipboard",
        video_path: Path | None = None,
        work_dir: Path | None = None,
        gcs_uri: str = "",
        video_duration_sec: float = 0.0,
        cached_remote_file: tuple[str, str] | None = None,
        cached_events: list[OpponentScoutEvent] | None = None,
        on_remote_file_uploaded: Callable[[str, str], None] | None = None,
        on_stage2_verified: Callable[[list[OpponentScoutEvent]], None] | None = None,
        deferred_retry_cooldown_sec: float = 20.0,
        on_progress: ScoutProgressCallback | None = None,
    ) -> OpponentScoutResult:
        def report(stage: str, pct: int, msg: str) -> None:
            if on_progress:
                on_progress(stage, pct, msg)

        if focus_specs is None:
            focus_specs = [FocusSpec(slug="three_pt_shooters", name="Identify 3PT Shooters", is_builtin=True)]
        selected_keys = [f.slug for f in focus_specs]
        selected_labels = [f.name for f in focus_specs]

        has_local_video = video_path is not None and video_path.exists()
        has_gcs_video = bool(gcs_uri and gcs_uri.startswith("gs://"))
        is_vertex = bool(getattr(self.gemini, "is_vertex_ai", False))
        use_gcs_direct = has_gcs_video and is_vertex
        use_live = self.gemini.is_live and (has_local_video or use_gcs_direct)

        if not use_live:
            return self._run_demo_mode(
                title=title,
                team_a_name=team_a_name,
                team_b_name=team_b_name,
                team_a_color=team_a_color,
                team_b_color=team_b_color,
                focus_specs=focus_specs,
                focus_target_team=focus_target_team,
                custom_focus_notes=custom_focus_notes,
                report=report,
            )

        effective_duration = float(video_duration_sec or 0.0)
        if effective_duration <= 0 and has_local_video and video_path is not None:
            meta = await asyncio.to_thread(probe_video_metadata, video_path)
            effective_duration = float(meta.get("duration_sec", 0.0) or 0.0)
        if effective_duration <= 0:
            effective_duration = 1800.0

        shared_remote_name = gcs_uri if use_gcs_direct else (cached_remote_file[0] if cached_remote_file else "")
        shared_remote_uri = gcs_uri if use_gcs_direct else (cached_remote_file[1] if cached_remote_file else "")
        windows_analyzed = 0
        observed_color_a = team_a_color
        observed_color_b = team_b_color
        all_defense_obs: list[DefenseSchemeObservation] = []
        all_focus_obs: list[FocusObservation] = []

        if cached_events:
            verified_events = list(cached_events)
            report(
                "aggregating",
                78,
                f"Resuming from Stage 2 checkpoint ({len(verified_events)} charted events)…",
            )
            verified_events, team_a_stats, team_b_stats = coordinate_and_calculate_opponent_stats(
                verified_events,
                team_a_name=team_a_name,
                team_b_name=team_b_name,
                team_a_color=team_a_color,
                team_b_color=team_b_color,
                selected_focus_keys=selected_keys,
                focus_target_team=focus_target_team,
            )
        else:
            windows = build_analysis_windows(segments=[], session_type="game", total_duration_sec=effective_duration)

            # Vertex AI enforces a hard 2 GiB per-file gs:// cap and long/HLS-remuxed files (>1.5 GB or >90 min)
            # can trigger 400 INVALID_ARGUMENT; automatically route oversized streams to clean 2 FPS yuv420p slices.
            file_size_mb = 0.0
            if has_local_video and video_path is not None:
                file_size_mb = video_path.stat().st_size / (1024 * 1024)
            elif use_gcs_direct and gcs_uri:
                from app.services.gcs_storage import get_gcs_blob_size

                file_size_mb = (await asyncio.to_thread(get_gcs_blob_size, gcs_uri)) / (1024 * 1024)

            max_offset_mb = min(1500, settings.gemini_direct_upload_max_mb) if use_gcs_direct else settings.gemini_direct_upload_max_mb
            oversized_for_offset = (file_size_mb > max_offset_mb) or (use_gcs_direct and effective_duration > 5400.0)
            use_offset_mode = (use_gcs_direct or (has_local_video and file_size_mb <= max_offset_mb)) and not oversized_for_offset
            force_clean_slices = not use_offset_mode
            slice_dir = (work_dir or Path("./data/storage/_tmp_scout")) / "slices"
            cached_signed_read_url: str | None = None

            if oversized_for_offset:
                logger.info(
                    "Opponent scout video (%.1f MB, %.0fs) exceeds safe single-file offset cap; using clean 2 FPS FFmpeg window slices.",
                    file_size_mb,
                    effective_duration,
                )

            if use_offset_mode:
                for w in windows:
                    w.use_remote_offset = True
                    w.clip_path = video_path if has_local_video else None

                if use_gcs_direct and shared_remote_uri:
                    report("watching", 30, "Reading Hudl film natively from GCS (Vertex AI — zero upload wait)…")
                elif shared_remote_uri:
                    report("watching", 30, "Reusing cached Gemini video upload (instant start)…")
                elif video_path is not None and video_path.exists():
                    report("watching", 28, f"Uploading {video_path.name} once for zero-CPU offset scouting…")
                    shared_remote_name, shared_remote_uri = await self.gemini.upload_video_file(video_path)
                    if on_remote_file_uploaded and shared_remote_uri:
                        on_remote_file_uploaded(shared_remote_name, shared_remote_uri)

                if settings.enable_dead_time_filter and effective_duration >= 600.0 and shared_remote_uri:
                    report("watching", 33, f"Pass 0: Scanning with {settings.gemini_lite_model} to skip dead time & halftime…")
                    scan = await self._run_dead_time_scan(shared_remote_uri, effective_duration)
                    if scan and scan.active_intervals:
                        filtered = build_windows_from_active_intervals(
                            intervals=[i.model_dump() for i in scan.active_intervals],
                            session_type="game",
                            total_duration_sec=effective_duration,
                            source_video=video_path if has_local_video else None,
                            base_segment={
                                "id": "opponent-game",
                                "drill_name": title,
                                "segment_type": "game_quarter",
                                "prompt": "",
                            },
                        )
                        if filtered and len(filtered) < len(windows):
                            windows = filtered

            total_windows = len(windows)
            windows_done = 0
            focus_summary = f" + {len(focus_specs)} focus(es)" if focus_specs else " (General Stats)"
            mode_note = " (clean 2 FPS slices)" if force_clean_slices else ""
            report("watching", 36, f"Stage 1: Charting {total_windows} film window(s){focus_summary}{mode_note}…")
            sem = asyncio.Semaphore(settings.max_parallel_watchers)
            deferred: list[tuple[VideoWindow, Exception]] = []

            async def _resolve_slice_source() -> Path | str:
                nonlocal cached_signed_read_url
                if has_local_video and video_path is not None and video_path.exists():
                    return video_path
                if has_gcs_video and gcs_uri:
                    if not cached_signed_read_url:
                        from app.services.gcs_storage import generate_signed_read_url

                        cached_signed_read_url = await asyncio.to_thread(generate_signed_read_url, gcs_uri, 7200)
                    return cached_signed_read_url
                raise RuntimeError("No local video or GCS source available for FFmpeg window slicing.")

            async def _analyze_via_clean_slice(
                win: VideoWindow,
                prompt: str,
                win_res: str,
            ) -> OpponentWatcherWindowOutput:
                src = await _resolve_slice_source()
                clip_path = await asyncio.to_thread(slice_window_with_ffmpeg, src, win, slice_dir)
                try:
                    return await self.gemini.analyze_video_window(
                        video_path=clip_path,
                        prompt=prompt,
                        response_schema=OpponentWatcherWindowOutput,
                        model=settings.gemini_flash_model,
                        fps=settings.gemini_video_fps,
                        media_resolution=win_res,
                        thinking_level=settings.gemini_watcher_thinking,
                    )
                finally:
                    clip_path.unlink(missing_ok=True)

            async def _watch_one(win: VideoWindow, force_resolution: str | None = None) -> OpponentWatcherWindowOutput:
                nonlocal force_clean_slices
                prompt = self._build_watcher_prompt(
                    win,
                    team_a_name,
                    team_b_name,
                    team_a_color,
                    team_b_color,
                    focus_specs=focus_specs,
                    focus_target_team=focus_target_team,
                    custom_focus_notes=custom_focus_notes,
                )
                win_res = force_resolution or settings.gemini_video_resolution
                if win.use_remote_offset and shared_remote_uri and not force_clean_slices:
                    try:
                        return await self.gemini.analyze_remote_video(
                            file_uri=shared_remote_uri,
                            prompt=prompt,
                            response_schema=OpponentWatcherWindowOutput,
                            model=settings.gemini_flash_model,
                            label=f"scout:{int(win.start_sec)}-{int(win.end_sec)}s",
                            fps=settings.gemini_video_fps,
                            start_sec=win.start_sec,
                            end_sec=win.end_sec,
                            media_resolution=win_res,
                            thinking_level=settings.gemini_watcher_thinking,
                        )
                    except Exception as exc:
                        err_text = str(exc)
                        can_slice = has_local_video or has_gcs_video
                        if can_slice and ("400" in err_text or "INVALID_ARGUMENT" in err_text):
                            logger.warning(
                                "Remote offset call returned 400 INVALID_ARGUMENT for window %s–%s (%s); "
                                "switching to clean 2 FPS yuv420p FFmpeg window slices.",
                                format_seconds_to_ts(win.start_sec),
                                format_seconds_to_ts(win.end_sec),
                                exc,
                            )
                            force_clean_slices = True
                            return await _analyze_via_clean_slice(win, prompt, win_res)
                        raise

                return await _analyze_via_clean_slice(win, prompt, win_res)

            def _to_abs_sec(win: VideoWindow, ts_str: str, fallback_sec: float) -> float:
                win_len = max(1.0, win.end_sec - win.start_sec)
                try:
                    local_s = parse_timestamp_to_seconds(ts_str)
                except ValueError:
                    local_s = fallback_sec or 0.0
                return (win.start_sec + local_s) if local_s <= (win_len + 5.0) else local_s

            def _adjust_window_output(
                win: VideoWindow, out: OpponentWatcherWindowOutput
            ) -> tuple[list[OpponentScoutEvent], list[DefenseSchemeObservation], list[FocusObservation]]:
                nonlocal observed_color_a, observed_color_b
                if not observed_color_a and out.team_a_observed_color:
                    observed_color_a = out.team_a_observed_color.strip()
                if not observed_color_b and out.team_b_observed_color:
                    observed_color_b = out.team_b_observed_color.strip()

                adj_events: list[OpponentScoutEvent] = []
                for ev in out.events:
                    abs_s = _to_abs_sec(win, ev.timestamp, ev.timestamp_sec)
                    adj_events.append(
                        ev.model_copy(update={"timestamp_sec": abs_s, "timestamp": format_seconds_to_ts(abs_s)})
                    )

                adj_defs: list[DefenseSchemeObservation] = []
                for d in out.defense_observations:
                    abs_s = _to_abs_sec(win, d.timestamp, d.timestamp_sec)
                    adj_defs.append(
                        d.model_copy(update={"timestamp_sec": abs_s, "timestamp": format_seconds_to_ts(abs_s)})
                    )

                adj_focus: list[FocusObservation] = []
                for fo in out.focus_observations:
                    abs_s = _to_abs_sec(win, fo.timestamp, fo.timestamp_sec)
                    adj_focus.append(
                        fo.model_copy(update={"timestamp_sec": abs_s, "timestamp": format_seconds_to_ts(abs_s)})
                    )

                return adj_events, adj_defs, adj_focus

            async def _run_window(
                idx: int, win: VideoWindow
            ) -> tuple[list[OpponentScoutEvent], list[DefenseSchemeObservation], list[FocusObservation]]:
                nonlocal windows_done
                if idx > 0 and settings.watcher_launch_stagger_sec > 0 and deferred_retry_cooldown_sec > 0:
                    await asyncio.sleep(min(settings.watcher_launch_stagger_sec * min(idx, 2), 4.0))
                async with sem:
                    try:
                        out = await _watch_one(win)
                    except Exception as exc:
                        if _is_retryable_gemini_error(exc):
                            logger.warning("Opponent scout window %d deferred on transient error: %s", idx, exc)
                            deferred.append((win, exc))
                            return [], [], []
                        raise
                    windows_done += 1
                    pct = 36 + int((windows_done / max(1, total_windows)) * 36)
                    report(
                        "watching",
                        pct,
                        f"Stage 1: Charted {windows_done}/{total_windows} film windows ({format_seconds_to_ts(win.start_sec)}–{format_seconds_to_ts(win.end_sec)})…",
                    )
                    return _adjust_window_output(win, out)

            results = list(await asyncio.gather(*[_run_window(i, w) for i, w in enumerate(windows)]))

            permanently_failed: list[tuple[VideoWindow, Exception]] = []
            if deferred:
                report("watching", 73, f"Cooling down {int(deferred_retry_cooldown_sec)}s before retrying {len(deferred)} window(s)…")
                if deferred_retry_cooldown_sec > 0:
                    await asyncio.sleep(deferred_retry_cooldown_sec)
                for win, _orig in deferred:
                    try:
                        out = await _watch_one(win, force_resolution="MEDIUM")
                        results.append(_adjust_window_output(win, out))
                        windows_done += 1
                    except Exception as retry_exc:
                        permanently_failed.append((win, retry_exc))

            if permanently_failed:
                fail_ratio = len(permanently_failed) / max(1, total_windows)
                if total_windows < 4 or fail_ratio > 0.25:
                    raise permanently_failed[0][1]

            windows_analyzed = windows_done
            raw_events = [ev for evs, _, _ in results for ev in evs]
            all_defense_obs = [d for _, defs, _ in results for d in defs]
            all_focus_obs = deduplicate_focus_observations([fo for _, _, fos in results for fo in fos])

            report("aggregating", 78, f"Stage 2: Deduplicating & calculating stats from {len(raw_events)} events…")
            verified_events, team_a_stats, team_b_stats = coordinate_and_calculate_opponent_stats(
                raw_events,
                team_a_name=team_a_name,
                team_b_name=team_b_name,
                team_a_color=observed_color_a,
                team_b_color=observed_color_b,
                selected_focus_keys=selected_keys,
                focus_target_team=focus_target_team,
                defense_observations=all_defense_obs,
            )
            if on_stage2_verified:
                on_stage2_verified(verified_events)

        report("synthesizing", 88, "Stage 3: Synthesizing Opponent Scouting Brief & selected focus findings…")
        brief = await self._synthesize_brief(
            title=title,
            team_a=team_a_stats,
            team_b=team_b_stats,
            events=verified_events,
            focus_specs=focus_specs,
            focus_target_team=focus_target_team,
            custom_focus_notes=custom_focus_notes,
            focus_observations=all_focus_obs,
            report_style=report_style,
        )

        final_report = OpponentScoutReportOutput(
            team_a=team_a_stats,
            team_b=team_b_stats,
            scouting_brief=brief,
            focus_target_team=focus_target_team,
            selected_focus_keys=selected_keys,
            selected_focus_labels=selected_labels,
            custom_focus_notes=custom_focus_notes.strip(),
            total_events_logged=len(verified_events),
            windows_analyzed=windows_analyzed,
        )
        report("ready", 100, "Opponent Scout analysis complete.")
        return OpponentScoutResult(
            execution_mode="live",
            verified_events=verified_events,
            report=final_report,
            gemini_file_name=shared_remote_name,
            gemini_file_uri=shared_remote_uri,
        )

    def _run_demo_mode(
        self,
        title: str,
        team_a_name: str,
        team_b_name: str,
        team_a_color: str,
        team_b_color: str,
        focus_specs: list[FocusSpec],
        focus_target_team: FocusTargetTeam,
        custom_focus_notes: str,
        report: ScoutProgressCallback,
    ) -> OpponentScoutResult:
        """Deterministic Demo Mode adapting dynamically to selected focuses, custom notes, and target team."""
        report("watching", 38, "Demo Mode: Charting sample two-team possessions & selected focuses…")
        ca = team_a_color or "Blue"
        cb = team_b_color or "White"
        selected_keys = [f.slug for f in focus_specs]
        selected_labels = [f.name for f in focus_specs]
        active_set = set(selected_keys)
        target_sides = target_sides_for_scope(focus_target_team)

        demo_events = [
            # Team A possessions
            OpponentScoutEvent(timestamp="01:12", team="team_a", event_type="three_pt_make", player_jersey="14", jersey_color_seen=ca, confidence="high", description="#14 drains catch-and-shoot 3 from right wing."),
            OpponentScoutEvent(timestamp="01:12", team="team_a", event_type="assist", player_jersey="3", jersey_color_seen=ca, confidence="high", description="#3 drive-and-kick assist to #14."),
            OpponentScoutEvent(timestamp="02:35", team="team_a", event_type="two_pt_make", player_jersey="22", jersey_color_seen=ca, confidence="high", description="#22 finishes right-block post layup."),
            OpponentScoutEvent(timestamp="03:50", team="team_a", event_type="three_pt_miss", player_jersey="14", jersey_color_seen=ca, confidence="high", description="#14 contested top-of-key 3 rattles out."),
            OpponentScoutEvent(timestamp="03:53", team="team_a", event_type="offensive_rebound", player_jersey="34", jersey_color_seen=ca, confidence="high", description="#34 crashes weak-side glass for offensive board."),
            OpponentScoutEvent(timestamp="03:55", team="team_a", event_type="two_pt_make", player_jersey="34", jersey_color_seen=ca, confidence="high", description="#34 putback finish through contact."),
            OpponentScoutEvent(timestamp="05:18", team="team_a", event_type="turnover", player_jersey="3", jersey_color_seen=ca, confidence="medium", description="#3 cross-court skip pass intercepted."),
            OpponentScoutEvent(timestamp="06:44", team="team_a", event_type="three_pt_make", player_jersey="5", jersey_color_seen=ca, confidence="high", description="#5 knocks down left-corner 3 in transition."),
            OpponentScoutEvent(timestamp="06:44", team="team_a", event_type="assist", player_jersey="10", jersey_color_seen=ca, confidence="high", description="#10 pitch-ahead assist."),
            OpponentScoutEvent(timestamp="08:15", team="team_a", event_type="two_pt_miss", player_jersey="22", jersey_color_seen=ca, confidence="medium", description="#22 turnaround jumper short."),
            OpponentScoutEvent(timestamp="09:40", team="team_a", event_type="three_pt_make", player_jersey="14", jersey_color_seen=ca, confidence="high", description="#14 relocation 3 from left wing."),
            OpponentScoutEvent(timestamp="09:40", team="team_a", event_type="assist", player_jersey="5", jersey_color_seen=ca, confidence="medium", description="#5 extra pass swing assist."),
            OpponentScoutEvent(timestamp="11:20", team="team_a", event_type="steal", player_jersey="10", jersey_color_seen=ca, confidence="high", description="#10 jumps passing lane at top of key."),
            OpponentScoutEvent(timestamp="11:24", team="team_a", event_type="two_pt_make", player_jersey="10", jersey_color_seen=ca, confidence="high", description="#10 transition layup off steal."),
            OpponentScoutEvent(timestamp="13:05", team="team_a", event_type="three_pt_miss", player_jersey="5", jersey_color_seen=ca, confidence="high", description="#5 pull-up 3 off ball screen misses long."),
            OpponentScoutEvent(timestamp="14:30", team="team_a", event_type="defensive_rebound", player_jersey="34", jersey_color_seen=ca, confidence="high", description="#34 secures defensive rebound in paint."),
            OpponentScoutEvent(timestamp="15:48", team="team_a", event_type="three_pt_miss", player_jersey="11", jersey_color_seen=ca, confidence="high", description="#11 corner 3 misses off back rim (0/1)."),
            OpponentScoutEvent(timestamp="17:22", team="team_a", event_type="two_pt_make", player_jersey="22", jersey_color_seen=ca, confidence="high", description="#22 baseline spin finish."),
            OpponentScoutEvent(timestamp="18:45", team="team_a", event_type="three_pt_make", player_jersey="14", jersey_color_seen=ca, confidence="high", description="#14 deep catch-and-shoot 3 from right slot."),
            OpponentScoutEvent(timestamp="18:45", team="team_a", event_type="assist", player_jersey="3", jersey_color_seen=ca, confidence="high", description="#3 pocket kick-out assist."),
            OpponentScoutEvent(timestamp="20:10", team="team_a", event_type="defensive_rebound", player_jersey="22", jersey_color_seen=ca, confidence="medium", description="#22 defensive board."),
            OpponentScoutEvent(timestamp="21:30", team="team_a", event_type="two_pt_miss", player_jersey="34", jersey_color_seen=ca, confidence="medium", description="#34 contested hook misses."),
            OpponentScoutEvent(timestamp="22:55", team="team_a", event_type="turnover", player_jersey="10", jersey_color_seen=ca, confidence="high", description="#10 traveling violation on baseline drive."),

            # Team B possessions
            OpponentScoutEvent(timestamp="01:40", team="team_b", event_type="two_pt_make", player_jersey="21", jersey_color_seen=cb, confidence="high", description="#21 attacks closeout for rim finish."),
            OpponentScoutEvent(timestamp="03:05", team="team_b", event_type="three_pt_make", player_jersey="2", jersey_color_seen=cb, confidence="high", description="#2 hits step-back 3 from top of arc."),
            OpponentScoutEvent(timestamp="04:20", team="team_b", event_type="two_pt_miss", player_jersey="15", jersey_color_seen=cb, confidence="medium", description="#15 elbow jumper misses."),
            OpponentScoutEvent(timestamp="04:23", team="team_b", event_type="offensive_rebound", player_jersey="33", jersey_color_seen=cb, confidence="high", description="#33 tips in offensive rebound."),
            OpponentScoutEvent(timestamp="04:24", team="team_b", event_type="two_pt_make", player_jersey="33", jersey_color_seen=cb, confidence="high", description="#33 putback layup."),
            OpponentScoutEvent(timestamp="05:18", team="team_b", event_type="steal", player_jersey="2", jersey_color_seen=cb, confidence="high", description="#2 steals skip pass."),
            OpponentScoutEvent(timestamp="05:25", team="team_b", event_type="three_pt_make", player_jersey="23", jersey_color_seen=cb, confidence="high", description="#23 transition trail 3 from right wing."),
            OpponentScoutEvent(timestamp="05:25", team="team_b", event_type="assist", player_jersey="2", jersey_color_seen=cb, confidence="high", description="#2 hit-ahead assist to #23."),
            OpponentScoutEvent(timestamp="07:10", team="team_b", event_type="three_pt_miss", player_jersey="2", jersey_color_seen=cb, confidence="high", description="#2 deep 3 off screen hits front iron."),
            OpponentScoutEvent(timestamp="08:18", team="team_b", event_type="defensive_rebound", player_jersey="33", jersey_color_seen=cb, confidence="high", description="#33 pulls down defensive board."),
            OpponentScoutEvent(timestamp="10:12", team="team_b", event_type="two_pt_make", player_jersey="15", jersey_color_seen=cb, confidence="high", description="#15 backdoor cut layup."),
            OpponentScoutEvent(timestamp="10:12", team="team_b", event_type="assist", player_jersey="21", jersey_color_seen=cb, confidence="high", description="#21 high-post bounce pass assist."),
            OpponentScoutEvent(timestamp="11:20", team="team_b", event_type="turnover", player_jersey="21", jersey_color_seen=cb, confidence="high", description="#21 telegraph pass stolen by #10."),
            OpponentScoutEvent(timestamp="13:08", team="team_b", event_type="defensive_rebound", player_jersey="23", jersey_color_seen=cb, confidence="high", description="#23 long rebound on missed 3."),
            OpponentScoutEvent(timestamp="14:27", team="team_b", event_type="three_pt_miss", player_jersey="23", jersey_color_seen=cb, confidence="high", description="#23 catch-and-shoot corner 3 short."),
            OpponentScoutEvent(timestamp="16:15", team="team_b", event_type="two_pt_miss", player_jersey="33", jersey_color_seen=cb, confidence="medium", description="#33 contested layup misses."),
            OpponentScoutEvent(timestamp="17:50", team="team_b", event_type="three_pt_make", player_jersey="2", jersey_color_seen=cb, confidence="high", description="#2 quick-trigger 3 from left wing."),
            OpponentScoutEvent(timestamp="17:50", team="team_b", event_type="assist", player_jersey="15", jersey_color_seen=cb, confidence="medium", description="#15 flare screen pass assist."),
            OpponentScoutEvent(timestamp="19:15", team="team_b", event_type="turnover", player_jersey="33", jersey_color_seen=cb, confidence="medium", description="#33 offensive 3-second violation."),
            OpponentScoutEvent(timestamp="20:07", team="team_b", event_type="two_pt_miss", player_jersey="2", jersey_color_seen=cb, confidence="medium", description="#2 runner misses off glass."),
            OpponentScoutEvent(timestamp="21:33", team="team_b", event_type="defensive_rebound", player_jersey="21", jersey_color_seen=cb, confidence="high", description="#21 clears defensive rebound."),
            OpponentScoutEvent(timestamp="22:10", team="team_b", event_type="three_pt_miss", player_jersey="23", jersey_color_seen=cb, confidence="high", description="#23 right-wing 3 misses wide."),
        ]

        if "top_scorers" in active_set:
            demo_events.extend(
                [
                    OpponentScoutEvent(timestamp="06:10", team="team_a", event_type="ft_make", player_jersey="14", jersey_color_seen=ca, confidence="high", description="#14 makes 1st free throw."),
                    OpponentScoutEvent(timestamp="06:14", team="team_a", event_type="ft_make", player_jersey="14", jersey_color_seen=ca, confidence="high", description="#14 makes 2nd free throw."),
                    OpponentScoutEvent(timestamp="12:40", team="team_a", event_type="ft_make", player_jersey="22", jersey_color_seen=ca, confidence="high", description="#22 converts and-1 free throw."),
                    OpponentScoutEvent(timestamp="09:05", team="team_b", event_type="ft_make", player_jersey="2", jersey_color_seen=cb, confidence="high", description="#2 makes free throw."),
                    OpponentScoutEvent(timestamp="09:09", team="team_b", event_type="ft_miss", player_jersey="2", jersey_color_seen=cb, confidence="high", description="#2 misses 2nd free throw."),
                    OpponentScoutEvent(timestamp="15:02", team="team_b", event_type="ft_make", player_jersey="21", jersey_color_seen=cb, confidence="high", description="#21 hits 1st free throw."),
                    OpponentScoutEvent(timestamp="15:06", team="team_b", event_type="ft_make", player_jersey="21", jersey_color_seen=cb, confidence="high", description="#21 hits 2nd free throw."),
                ]
            )

        demo_defenses: list[DefenseSchemeObservation] = []
        if "defenses_run" in active_set:
            demo_defenses = [
                DefenseSchemeObservation(timestamp="01:30", team="team_a", scheme_name="Man-to-Man", trigger_or_context="Half-court base", notes="Packs paint one pass away, fights over top ball screens."),
                DefenseSchemeObservation(timestamp="04:15", team="team_a", scheme_name="Man-to-Man", trigger_or_context="Half-court base", notes="Switches 1-4 guard screens cleanly."),
                DefenseSchemeObservation(timestamp="07:00", team="team_a", scheme_name="2-2-1 Press", trigger_or_context="After made free throws", notes="Traps first sideline pass then drops back to Man."),
                DefenseSchemeObservation(timestamp="10:00", team="team_a", scheme_name="Man-to-Man", trigger_or_context="Half-court base", notes="Hard hedge on top pick-and-roll."),
                DefenseSchemeObservation(timestamp="14:10", team="team_a", scheme_name="2-3 Zone", trigger_or_context="After timeout / BLOB", notes="Extended wings to contest corner 3s."),
                DefenseSchemeObservation(timestamp="01:05", team="team_b", scheme_name="3-2 Zone", trigger_or_context="Half-court base", notes="Active top chaser contesting wing 3PT looks."),
                DefenseSchemeObservation(timestamp="03:40", team="team_b", scheme_name="3-2 Zone", trigger_or_context="Half-court base", notes="Vulnerable to high-post flash and short-corner skip."),
                DefenseSchemeObservation(timestamp="06:35", team="team_b", scheme_name="1-2-2 Press", trigger_or_context="After made baskets", notes="Soft three-quarter court delay press into 3-2 Zone."),
                DefenseSchemeObservation(timestamp="11:05", team="team_b", scheme_name="Man-to-Man", trigger_or_context="End of half / late game", notes="Denies #14 catch on right wing."),
            ]

        report("aggregating", 75, "Demo Mode: Computing exact General Stats & selected focus breakdowns…")
        verified, team_a_stats, team_b_stats = coordinate_and_calculate_opponent_stats(
            demo_events,
            team_a_name=team_a_name,
            team_b_name=team_b_name,
            team_a_color=ca,
            team_b_color=cb,
            selected_focus_keys=selected_keys,
            focus_target_team=focus_target_team,
            defense_observations=demo_defenses,
        )

        threat_notes: list[str] = []
        if "three_pt_shooters" in active_set:
            for ts in (team_a_stats, team_b_stats):
                for sh in ts.three_pt_shooters:
                    threat_notes.append(
                        f"{ts.team_name} #{sh.jersey_number}: {sh.three_pt_made}/{sh.three_pt_attempted} 3PT ({sh.three_pt_pct}%) — makes at {', '.join(sh.made_timestamps)}."
                    )

        demo_findings: list[FocusFinding] = []
        for spec in focus_specs:
            if spec.slug in STAT_COMPUTED_FOCUSES:
                continue
            if spec.slug == "offensive_sets":
                demo_findings.append(
                    FocusFinding(
                        focus_key=spec.slug,
                        focus_title=spec.name,
                        summary="Both teams favor 5-out motion / ball-screen spacing with frequent kick-outs to corner shooters.",
                        team_a_notes=[
                            "[01:12] 5-Out Drive-and-Kick — #3 attacks middle gap and kicks to #14 on right wing.",
                            "[18:45] High Ball-Screen / Pocket Kick — #22 rolls to draw help, opening #14 for slot 3.",
                        ] if "team_a" in target_sides else [],
                        team_b_notes=[
                            "[10:12] Horns High-Post Split — #21 catches at elbow and hits #15 on backdoor cut.",
                            "[17:50] Flare Screen — #15 sets weak-side flare to spring #2 for left-wing 3.",
                        ] if "team_b" in target_sides else [],
                        timestamps=["01:12", "10:12", "17:50", "18:45"],
                    )
                )
            elif spec.slug == "transition_tendencies":
                demo_findings.append(
                    FocusFinding(
                        focus_key=spec.slug,
                        focus_title=spec.name,
                        summary="Fast-tempo transition pushes off live turnovers and defensive rebounds; trailer 3s are primary secondary break threat.",
                        team_a_notes=[
                            "[06:44] Pitch-ahead off rebound to #5 sprinting directly to the left corner.",
                            "[11:24] Immediate rim sprint off #10 passing-lane steal.",
                        ] if "team_a" in target_sides else [],
                        team_b_notes=[
                            "[05:25] #2 pushes middle off steal and hits trailing #23 for right-wing 3.",
                        ] if "team_b" in target_sides else [],
                        timestamps=["05:25", "06:44", "11:24"],
                    )
                )
            elif spec.slug == "ball_handlers":
                demo_findings.append(
                    FocusFinding(
                        focus_key=spec.slug,
                        focus_title=spec.name,
                        summary="Primary guard initiators strongly favor right-hand attacks and can be rushed on cross-court skips.",
                        team_a_notes=[
                            "[05:18] #3 primary PG favors right lane; telegraphed cross-court skip led to turnover.",
                            "[11:20] #10 secondary handler strong in open floor, susceptible to baseline trap.",
                        ] if "team_a" in target_sides else [],
                        team_b_notes=[
                            "[03:05] #2 primary creator comfortably handles pressure and shoots step-back 3 going left.",
                            "[11:20] #21 initiates from high post; pressured entry passes created turnover.",
                        ] if "team_b" in target_sides else [],
                        timestamps=["03:05", "05:18", "11:20"],
                    )
                )
            else:
                demo_findings.append(
                    FocusFinding(
                        focus_key=spec.slug,
                        focus_title=spec.name,
                        summary=f"Demo film observations for custom focus '{spec.name}' (connect Gemini API / Vertex AI for live video scouting).",
                        team_a_notes=[f"[06:44] {team_a_name} film checkpoint noted for {spec.name}."] if "team_a" in target_sides else [],
                        team_b_notes=[f"[10:12] {team_b_name} film checkpoint noted for {spec.name}."] if "team_b" in target_sides else [],
                        timestamps=["06:44", "10:12"],
                    )
                )

        if custom_focus_notes.strip():
            demo_findings.append(
                FocusFinding(
                    focus_key="custom_notes",
                    focus_title="Coach Custom Focus",
                    summary=f"Demo Mode response to your focus note: \"{custom_focus_notes.strip()[:140]}\"",
                    team_a_notes=[f"[09:40] {team_a_name}: Observed key sequence relevant to your custom focus."] if "team_a" in target_sides else [],
                    team_b_notes=[f"[17:50] {team_b_name}: Observed key sequence relevant to your custom focus."] if "team_b" in target_sides else [],
                    timestamps=["09:40", "17:50"],
                )
            )

        keys = [
            "Prioritize weak-side box-outs to eliminate second-chance putbacks.",
            "Protect cross-court skip passes against aggressive wing gap defenders.",
        ]
        if "three_pt_shooters" in active_set and team_a_stats.three_pt_shooters:
            sh0 = team_a_stats.three_pt_shooters[0]
            keys.insert(0, f"Run {team_a_name} #{sh0.jersey_number} ({sh0.three_pt_made}/{sh0.three_pt_attempted} 3PT) off the arc with high-hand closeouts.")
        elif "defenses_run" in active_set and team_b_stats.defenses_run:
            d0 = team_b_stats.defenses_run[0]
            keys.insert(0, f"Prepare high-post flashes and short-corner skips to attack {team_b_name}'s {d0.scheme_name}.")

        brief = OpponentScoutingBriefOutput(
            executive_summary=(
                f"Demo Scout for {title}: {team_a_name} shot {team_a_stats.two_pt_pct}% on 2s and "
                f"{team_a_stats.three_pt_pct}% from 3 ({team_a_stats.assists} AST); "
                f"{team_b_name} countered with {team_b_stats.two_pt_pct}% on 2s, {team_b_stats.three_pt_pct}% from 3, "
                f"and {team_b_stats.total_rebounds} REB. Add GEMINI_API_KEY or Vertex AI to scout live Hudl video."
            ),
            team_a_tendencies=[
                f"Efficient inside the arc ({team_a_stats.two_pt_made}/{team_a_stats.two_pt_attempted}, {team_a_stats.two_pt_pct}%) with {team_a_stats.assists} assists.",
                f"Generates perimeter looks via drive-and-kick ({team_a_stats.three_pt_made}/{team_a_stats.three_pt_attempted}, {team_a_stats.three_pt_pct}% 3PT).",
            ],
            team_b_tendencies=[
                f"Controls defensive glass ({team_b_stats.total_rebounds} total REB, {team_b_stats.offensive_rebounds} OREB).",
                f"Converts stops into quick offense ({team_b_stats.steals} STL, {team_b_stats.assists} AST).",
            ],
            perimeter_threat_notes=threat_notes,
            game_plan_keys=keys[:3],
            focus_findings=demo_findings,
        )

        final_report = OpponentScoutReportOutput(
            team_a=team_a_stats,
            team_b=team_b_stats,
            scouting_brief=brief,
            focus_target_team=focus_target_team,
            selected_focus_keys=selected_keys,
            selected_focus_labels=selected_labels,
            custom_focus_notes=custom_focus_notes.strip(),
            total_events_logged=len(verified),
            windows_analyzed=1,
        )
        report("ready", 100, "Opponent Scout complete (Demo Mode — connect Gemini API / Vertex AI for live video analysis).")
        return OpponentScoutResult(
            execution_mode="demo",
            verified_events=verified,
            report=final_report,
        )


def build_opponent_scout_csv(title: str, game_date: str, report: dict) -> str:
    """Export General Team Stats plus any enabled focus sections into a clean CSV spreadsheet."""
    buf = io.StringIO()
    writer = csv.writer(buf)
    team_a = report.get("team_a") or {}
    team_b = report.get("team_b") or {}
    brief = report.get("scouting_brief") or {}
    selected_keys = set(report.get("selected_focus_keys") or ["three_pt_shooters"])

    def _fmt_pct(val) -> str:
        return f"{val:.1f}%" if isinstance(val, (int, float)) else "N/A"

    writer.writerow(["Opponent Scout Report", title, game_date])
    writer.writerow([])
    writer.writerow(
        [
            "Team",
            "Jersey Color",
            "2PM",
            "2PA",
            "2PT%",
            "3PM",
            "3PA",
            "3PT%",
            "Total REB",
            "OFF REB",
            "DEF REB",
            "TOV",
            "STL",
            "AST",
        ]
    )
    for t in (team_a, team_b):
        writer.writerow(
            [
                t.get("team_name", ""),
                t.get("jersey_color", ""),
                t.get("two_pt_made", 0),
                t.get("two_pt_attempted", 0),
                _fmt_pct(t.get("two_pt_pct")),
                t.get("three_pt_made", 0),
                t.get("three_pt_attempted", 0),
                _fmt_pct(t.get("three_pt_pct")),
                t.get("total_rebounds", 0),
                t.get("offensive_rebounds", 0),
                t.get("defensive_rebounds", 0),
                t.get("turnovers", 0),
                t.get("steals", 0),
                t.get("assists", 0),
            ]
        )

    if "three_pt_shooters" in selected_keys:
        writer.writerow([])
        writer.writerow(["3-Point Shooters (At Least 1 Made 3PT)"])
        writer.writerow(["Team", "Jersey #", "3PM", "3PA", "3PT%", "Make Timestamps", "Miss Timestamps"])
        for t in (team_a, team_b):
            for sh in t.get("three_pt_shooters") or []:
                writer.writerow(
                    [
                        t.get("team_name", ""),
                        f"#{sh.get('jersey_number', '')}",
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
        writer.writerow(["Team", "Jersey #", "PTS", "2PT", "3PT", "FT", "Scoring Timestamps"])
        for t in (team_a, team_b):
            for sc in t.get("top_scorers") or []:
                writer.writerow(
                    [
                        t.get("team_name", ""),
                        f"#{sc.get('jersey_number', '')}",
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
        writer.writerow(["Team", "Jersey #", "Total REB", "OFF REB", "DEF REB", "Timestamps"])
        for t in (team_a, team_b):
            for rb in t.get("top_rebounders") or []:
                writer.writerow(
                    [
                        t.get("team_name", ""),
                        f"#{rb.get('jersey_number', '')}",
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
    brief = report.get("scouting_brief") or {}
    selected_keys = set(report.get("selected_focus_keys") or ["three_pt_shooters"])
    selected_labels = report.get("selected_focus_labels") or []

    def _fmt_split(m: int, a: int, pct) -> str:
        p = f"{pct:.1f}%" if isinstance(pct, (int, float)) else "N/A"
        return f"{m}/{a} ({p})"

    lines: list[tuple[str, str]] = [
        (f"Opponent Scout Report — {title}\n", "HEADING_1"),
        (f"{team_name}  |  Game Date: {game_date or 'N/A'}\n", "SUBTITLE"),
    ]
    if selected_labels:
        lines.append((f"Selected Focuses: General Stats, {', '.join(selected_labels)}\n", "NORMAL_TEXT"))
    if hudl_url:
        lines.append((f"Source Film: {hudl_url}\n", "NORMAL_TEXT"))

    if brief.get("executive_summary"):
        lines.append(("SCOUTING SUMMARY\n", "HEADING_2"))
        lines.append((f"{brief['executive_summary']}\n", "NORMAL_TEXT"))

    lines.append(("GENERAL TEAM STATS COMPARISON\n", "HEADING_2"))
    for t in (team_a, team_b):
        color_tag = f" ({t.get('jersey_color')})" if t.get("jersey_color") else ""
        lines.append((f"{t.get('team_name', 'Team')}{color_tag}\n", "HEADING_3"))
        lines.append(
            (
                f"2PT: {_fmt_split(t.get('two_pt_made', 0), t.get('two_pt_attempted', 0), t.get('two_pt_pct'))}  |  "
                f"3PT: {_fmt_split(t.get('three_pt_made', 0), t.get('three_pt_attempted', 0), t.get('three_pt_pct'))}\n",
                "NORMAL_TEXT",
            )
        )
        lines.append(
            (
                f"Rebounds: {t.get('total_rebounds', 0)} (OREB: {t.get('offensive_rebounds', 0)}, DREB: {t.get('defensive_rebounds', 0)})  |  "
                f"AST: {t.get('assists', 0)}  |  STL: {t.get('steals', 0)}  |  TOV: {t.get('turnovers', 0)}\n",
                "NORMAL_TEXT",
            )
        )

    if "three_pt_shooters" in selected_keys:
        lines.append(("IDENTIFIED 3-POINT SHOOTERS (1+ MADE 3PT)\n", "HEADING_2"))
        for t in (team_a, team_b):
            shooters = t.get("three_pt_shooters") or []
            if not shooters and report.get("focus_target_team") not in ("both", None, "", t.get("team_key")):
                continue
            lines.append((f"{t.get('team_name', 'Team')} 3PT Shooters\n", "HEADING_3"))
            if shooters:
                for sh in shooters:
                    ts_list = ", ".join(sh.get("made_timestamps") or [])
                    ts_note = f"  [Makes: {ts_list}]" if ts_list else ""
                    lines.append(
                        (
                            f"• #{sh.get('jersey_number', '?')}: {sh.get('three_pt_made', 0)}/{sh.get('three_pt_attempted', 0)} "
                            f"({sh.get('three_pt_pct', 0.0):.1f}%){ts_note}\n",
                            "NORMAL_TEXT",
                        )
                    )
            else:
                lines.append(("• No players identified with a made 3-point shot.\n", "NORMAL_TEXT"))

    if "top_scorers" in selected_keys:
        lines.append(("TOP 2 SCORERS\n", "HEADING_2"))
        for t in (team_a, team_b):
            scorers = t.get("top_scorers") or []
            if not scorers and report.get("focus_target_team") not in ("both", None, "", t.get("team_key")):
                continue
            lines.append((f"{t.get('team_name', 'Team')} Top Scorers\n", "HEADING_3"))
            if scorers:
                for sc in scorers:
                    lines.append(
                        (
                            f"• #{sc.get('jersey_number', '?')}: {sc.get('points', 0)} PTS "
                            f"(2PT {sc.get('two_pt_made', 0)}/{sc.get('two_pt_attempted', 0)}, "
                            f"3PT {sc.get('three_pt_made', 0)}/{sc.get('three_pt_attempted', 0)}, "
                            f"FT {sc.get('ft_made', 0)}/{sc.get('ft_attempted', 0)})\n",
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
            lines.append((f"{t.get('team_name', 'Team')} Defensive Schemes\n", "HEADING_3"))
            if defs:
                for d in defs:
                    note_str = f" — {'; '.join(d.get('notes') or [])}" if d.get("notes") else ""
                    lines.append(
                        (
                            f"• {d.get('scheme_name', 'Defense')}: {d.get('estimated_share_pct', 0.0):.1f}% "
                            f"({d.get('occurrences', 0)} possessions){note_str}\n",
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
            lines.append((f"{t.get('team_name', 'Team')} Top Rebounders\n", "HEADING_3"))
            if rebs:
                for rb in rebs:
                    lines.append(
                        (
                            f"• #{rb.get('jersey_number', '?')}: {rb.get('total_rebounds', 0)} REB "
                            f"({rb.get('offensive_rebounds', 0)} OFF, {rb.get('defensive_rebounds', 0)} DEF)\n",
                            "NORMAL_TEXT",
                        )
                    )
            else:
                lines.append(("• No rebounders attributed by jersey #.\n", "NORMAL_TEXT"))

    findings = brief.get("focus_findings") or []
    if findings:
        lines.append(("TACTICAL & CUSTOM FOCUS FINDINGS\n", "HEADING_2"))
        for f in findings:
            lines.append((f"{f.get('focus_title', 'Focus')}\n", "HEADING_3"))
            if f.get("summary"):
                lines.append((f"{f['summary']}\n", "NORMAL_TEXT"))
            for n in f.get("team_a_notes") or []:
                lines.append((f"• {team_a.get('team_name', 'Team A')}: {n}\n", "NORMAL_TEXT"))
            for n in f.get("team_b_notes") or []:
                lines.append((f"• {team_b.get('team_name', 'Team B')}: {n}\n", "NORMAL_TEXT"))

    if brief.get("game_plan_keys"):
        lines.append(("GAME PLAN KEYS\n", "HEADING_2"))
        for idx, key in enumerate(brief["game_plan_keys"], start=1):
            lines.append((f"{idx}. {key}\n", "NORMAL_TEXT"))

    return _compile_docs_requests(lines)
