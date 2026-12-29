"""Opponent Scout AI Pipeline: watches Hudl game film for both teams with always-on General Stats & configurable focuses."""

from __future__ import annotations

import asyncio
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
    PlayerBoxStat,
    QuarterScoreRow,
    ScoreboardVerification,
    ScoreboardWindowAudit,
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
from app.services.opponent_scout_exporters import (
    build_opponent_scout_csv,
    build_opponent_scout_doc_requests,
    build_opponent_scout_play_by_play_csv,
)
from app.services.opponent_scout_profiles import (
    compute_four_factors,
    normalize_jersey_number,
    parse_opponent_roster_text,
)

logger = logging.getLogger(__name__)

ScoutProgressCallback = Callable[[str, int, str], None]

_CONF_RANK = {"high": 3, "medium": 2, "low": 1}

DEFAULT_CORE_FOCUSES: tuple[str, ...] = ("three_pt_shooters", "top_scorers", "defenses_run")
STAT_COMPUTED_FOCUSES: frozenset[str] = frozenset(
    {"three_pt_shooters", "top_scorers", "defenses_run", "top_rebounders"}
)

# Re-exported for backwards compatibility
__all__ = [
    "DEFAULT_CORE_FOCUSES",
    "STAT_COMPUTED_FOCUSES",
    "FocusSpec",
    "OpponentScoutPipeline",
    "OpponentScoutResult",
    "ScoutCancelledError",
    "WindowChartRecord",
    "aggregate_defense_observations",
    "audit_scoreboard_windows",
    "build_opponent_scout_csv",
    "build_opponent_scout_doc_requests",
    "build_opponent_scout_play_by_play_csv",
    "build_scoreboard_verification",
    "canonicalize_defense_scheme",
    "compute_four_factors",
    "compute_quarter_scores",
    "coordinate_and_calculate_opponent_stats",
    "deduplicate_focus_observations",
    "detect_scoreboard_gaps",
    "normalize_jersey_number",
    "parse_opponent_roster_text",
    "target_sides_for_scope",
]


class ScoutCancelledError(Exception):
    """Raised when a running Opponent Scout job is cooperatively cancelled by the coach."""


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


def _event_points(event_type: str) -> int:
    if event_type == "two_pt_make":
        return 2
    if event_type == "three_pt_make":
        return 3
    if event_type == "ft_make":
        return 1
    return 0


@dataclass
class WindowChartRecord:
    """Holds one Stage 1 (or Stage 1.5 re-watched) window's charted outputs and scoreboard readings."""

    window: VideoWindow
    events: list[OpponentScoutEvent]
    defense_observations: list[DefenseSchemeObservation]
    focus_observations: list[FocusObservation]
    scoreboard_visible: bool = False
    scoreboard_left_team: str = ""
    scoreboard_start_a: int | None = None
    scoreboard_start_b: int | None = None
    scoreboard_end_a: int | None = None
    scoreboard_end_b: int | None = None
    scoreboard_period_end: str = ""
    rewatched: bool = False


def _infer_scoreboard_left_team(records: list[WindowChartRecord]) -> str:
    """Return majority-vote scoreboard left-slot orientation ('team_a' or 'team_b') across readable windows."""
    votes_a = sum(1 for r in records if r.scoreboard_visible and r.scoreboard_left_team == "team_a")
    votes_b = sum(1 for r in records if r.scoreboard_visible and r.scoreboard_left_team == "team_b")
    if votes_a == 0 and votes_b == 0:
        return ""
    return "team_a" if votes_a >= votes_b else "team_b"


def _sanitize_score_val(val: int | None) -> int | None:
    if val is None:
        return None
    if val < 0 or val > 220:
        return None
    return int(val)


def _clean_single_team_scores(pairs: list[tuple[int | None, int | None]]) -> list[tuple[int | None, int | None]]:
    """Filter single-frame OCR spikes while preserving true monotonic basketball score progressions."""
    flat: list[int | None] = []
    for s, e in pairs:
        flat.append(_sanitize_score_val(s))
        flat.append(_sanitize_score_val(e))

    # Pass 1: Reject isolated readings that contradict BOTH nearest valid neighbors (e.g. 14 -> 44 -> 18)
    n = len(flat)
    cleaned = list(flat)
    for i in range(n):
        val = cleaned[i]
        if val is None:
            continue
        prev_v = next((cleaned[j] for j in range(i - 1, -1, -1) if cleaned[j] is not None), None)
        next_v = next((cleaned[j] for j in range(i + 1, n) if cleaned[j] is not None), None)
        if prev_v is not None and next_v is not None and prev_v <= next_v + 3:
            if val > next_v + 3 or val < prev_v - 3:
                cleaned[i] = None
                continue
        if prev_v is None and next_v is not None and val > next_v + 25:
            cleaned[i] = None
        elif next_v is None and prev_v is not None and (val < prev_v - 3 or val > prev_v + 28):
            cleaned[i] = None

    # Pass 2: Reject impossible single-window deltas (> 28 pts or < -3 pts in ~2.25 min)
    result: list[tuple[int | None, int | None]] = []
    for idx in range(0, n, 2):
        s_val = cleaned[idx]
        e_val = cleaned[idx + 1]
        if s_val is not None and e_val is not None:
            delta = e_val - s_val
            if delta > 28 or delta < -3:
                prev_v = next((cleaned[j] for j in range(idx - 1, -1, -1) if cleaned[j] is not None), None)
                next_v = next((cleaned[j] for j in range(idx + 2, n) if cleaned[j] is not None), None)
                s_ok = (prev_v is None or (prev_v - 3 <= s_val <= prev_v + 20))
                e_ok = (next_v is None or (next_v - 20 <= e_val <= next_v + 3))
                if s_ok and not e_ok:
                    e_val = None
                elif e_ok and not s_ok:
                    s_val = None
                else:
                    s_val, e_val = None, None
        result.append((s_val, e_val))
    return result


def _clean_scoreboard_sequence(
    records: list[WindowChartRecord],
) -> list[tuple[int | None, int | None, int | None, int | None]]:
    """Return OCR-filtered (start_a, end_a, start_b, end_b) tuples aligned with chronological records."""
    pairs_a = [(r.scoreboard_start_a, r.scoreboard_end_a) if r.scoreboard_visible else (None, None) for r in records]
    pairs_b = [(r.scoreboard_start_b, r.scoreboard_end_b) if r.scoreboard_visible else (None, None) for r in records]
    clean_a = _clean_single_team_scores(pairs_a)
    clean_b = _clean_single_team_scores(pairs_b)
    return [(sa, ea, sb, eb) for (sa, ea), (sb, eb) in zip(clean_a, clean_b)]


def detect_scoreboard_gaps(
    records: list[WindowChartRecord],
    cleaned_scores: list[tuple[int | None, int | None, int | None, int | None]],
) -> list[tuple[float, float, int, int]]:
    """Detect Pass 0 skipped intervals where the scoreboard incremented between consecutive watched windows."""
    gaps: list[tuple[float, float, int, int]] = []
    for i in range(len(records) - 1):
        curr_rec = records[i]
        next_rec = records[i + 1]
        if next_rec.window.start_sec <= curr_rec.window.end_sec + 5.0:
            continue
        _, prev_end_a, _, prev_end_b = cleaned_scores[i]
        next_start_a, _, next_start_b, _ = cleaned_scores[i + 1]
        gap_a = (next_start_a - prev_end_a) if (prev_end_a is not None and next_start_a is not None) else 0
        gap_b = (next_start_b - prev_end_b) if (prev_end_b is not None and next_start_b is not None) else 0
        if gap_a > 0 or gap_b > 0:
            gap_start = max(0.0, curr_rec.window.end_sec - 4.0)
            gap_end = next_rec.window.start_sec + 4.0
            gaps.append((gap_start, gap_end, max(0, gap_a), max(0, gap_b)))
    return gaps


def _window_charted_points(
    events: list[OpponentScoutEvent],
    team_a_color: str = "",
    team_b_color: str = "",
) -> tuple[int, int]:
    pts_a = 0
    pts_b = 0
    for ev in events:
        pts = _event_points(ev.event_type)
        if pts <= 0:
            continue
        side = _reconcile_team_by_color(ev.team, ev.jersey_color_seen, team_a_color, team_b_color)
        if side == "team_a":
            pts_a += pts
        else:
            pts_b += pts
    return pts_a, pts_b


def audit_scoreboard_windows(
    records: list[WindowChartRecord],
    team_a_color: str = "",
    team_b_color: str = "",
) -> tuple[list[ScoreboardWindowAudit], list[int], dict]:
    """Deterministically compare each window's charted points against its cleaned on-screen scoreboard delta.

    Returns (all_audits, mismatched_record_indices_sorted_by_severity, summary_meta).
    """
    if not records:
        return [], [], {"visible": False, "start_a": None, "start_b": None, "end_a": None, "end_b": None, "windows_checked": 0}

    cleaned = _clean_scoreboard_sequence(records)
    any_valid = any(any(v is not None for v in quad) for quad in cleaned)
    if not any_valid:
        return [], [], {"visible": False, "start_a": None, "start_b": None, "end_a": None, "end_b": None, "windows_checked": 0}

    raw_audits: list[ScoreboardWindowAudit | None] = []
    eff_diff_a: list[int] = [0] * len(records)
    eff_diff_b: list[int] = [0] * len(records)
    checked_flags: list[bool] = [False] * len(records)

    first_a: int | None = None
    first_b: int | None = None
    last_a: int | None = None
    last_b: int | None = None

    for idx, (rec, (sa, ea, sb, eb)) in enumerate(zip(records, cleaned)):
        for val in (sa, ea):
            if val is not None:
                if first_a is None:
                    first_a = val
                last_a = val
        for val in (sb, eb):
            if val is not None:
                if first_b is None:
                    first_b = val
                last_b = val

        charted_a, charted_b = _window_charted_points(rec.events, team_a_color, team_b_color)
        has_a = sa is not None and ea is not None
        has_b = sb is not None and eb is not None
        if not has_a and not has_b:
            raw_audits.append(None)
            continue

        checked_flags[idx] = True
        exp_a = max(0, (ea - sa)) if has_a else 0  # type: ignore[operator]
        exp_b = max(0, (eb - sb)) if has_b else 0  # type: ignore[operator]
        da = (charted_a - exp_a) if has_a else 0
        db_val = (charted_b - exp_b) if has_b else 0
        eff_diff_a[idx] = da
        eff_diff_b[idx] = db_val
        raw_audits.append(
            ScoreboardWindowAudit(
                window_index=rec.window.window_index,
                start_ts=format_seconds_to_ts(rec.window.start_sec),
                end_ts=format_seconds_to_ts(rec.window.end_sec),
                start_sec=rec.window.start_sec,
                end_sec=rec.window.end_sec,
                scoreboard_start_a=sa,
                scoreboard_end_a=ea,
                scoreboard_start_b=sb,
                scoreboard_end_b=eb,
                expected_delta_a=exp_a,
                expected_delta_b=exp_b,
                charted_delta_a=charted_a,
                charted_delta_b=charted_b,
                diff_a=da,
                diff_b=db_val,
                rewatched=rec.rewatched,
            )
        )

    # Cancel adjacent-window scoreboard-operator lag (e.g., basket scored 2s before window cut, score bug clicks +3 in next window)
    for i in range(len(records) - 1):
        if not (checked_flags[i] and checked_flags[i + 1]):
            continue
        if records[i + 1].window.start_sec > records[i].window.end_sec + 5.0:
            continue
        if eff_diff_a[i] != 0 and eff_diff_a[i + 1] != 0 and (eff_diff_a[i] + eff_diff_a[i + 1]) == 0 and abs(eff_diff_a[i]) <= 6:
            eff_diff_a[i] = 0
            eff_diff_a[i + 1] = 0
        if eff_diff_b[i] != 0 and eff_diff_b[i + 1] != 0 and (eff_diff_b[i] + eff_diff_b[i + 1]) == 0 and abs(eff_diff_b[i]) <= 6:
            eff_diff_b[i] = 0
            eff_diff_b[i + 1] = 0

    all_audits: list[ScoreboardWindowAudit] = []
    mismatched: list[tuple[int, int]] = []
    for idx, aud in enumerate(raw_audits):
        if aud is None:
            continue
        updated = aud.model_copy(update={"diff_a": eff_diff_a[idx], "diff_b": eff_diff_b[idx]})
        err = abs(updated.diff_a) + abs(updated.diff_b)
        if err > 0:
            notes: list[str] = []
            if updated.diff_a != 0:
                notes.append(f"Team A scoreboard +{updated.expected_delta_a} vs charted +{updated.charted_delta_a}")
            if updated.diff_b != 0:
                notes.append(f"Team B scoreboard +{updated.expected_delta_b} vs charted +{updated.charted_delta_b}")
            updated = updated.model_copy(update={"note": "; ".join(notes)})
            mismatched.append((err, idx))
        all_audits.append(updated)

    mismatched.sort(key=lambda pair: (-pair[0], pair[1]))
    mismatched_indices = [idx for _, idx in mismatched]

    meta = {
        "visible": True,
        "start_a": first_a,
        "start_b": first_b,
        "end_a": last_a,
        "end_b": last_b,
        "windows_checked": sum(1 for f in checked_flags if f),
        "cleaned_scores": cleaned,
    }
    return all_audits, mismatched_indices, meta


def build_scoreboard_verification(
    *,
    team_a_name: str,
    team_b_name: str,
    charted_team_a: int,
    charted_team_b: int,
    scoreboard_team_a: int | None = None,
    scoreboard_team_b: int | None = None,
    scoreboard_start_team_a: int | None = None,
    scoreboard_start_team_b: int | None = None,
    official_score_team_a: int | None = None,
    official_score_team_b: int | None = None,
    clip_started_midgame: bool = False,
    windows_checked: int = 0,
    windows_rewatched: int = 0,
    gaps_backfilled: int = 0,
    failed_windows: int = 0,
    unresolved_windows: list[ScoreboardWindowAudit] | None = None,
) -> ScoreboardVerification:
    """Build a crisp ScoreboardVerification summary from video scoreboard readings or coach final-score override."""
    unresolved = [w for w in (unresolved_windows or []) if (abs(w.diff_a) + abs(w.diff_b)) > 0]

    if official_score_team_a is not None and official_score_team_b is not None:
        target_a = int(official_score_team_a)
        target_b = int(official_score_team_b)
        delta_a = charted_team_a - target_a
        delta_b = charted_team_b - target_b
        max_err = max(abs(delta_a), abs(delta_b))
        status = "verified" if max_err == 0 else ("close" if max_err <= 3 else "mismatch")
        if status == "verified":
            summary = f"Charted box score matches official final score ({target_a}–{target_b})."
        else:
            parts = []
            if delta_a != 0:
                parts.append(f"{team_a_name} {delta_a:+d} pts")
            if delta_b != 0:
                parts.append(f"{team_b_name} {delta_b:+d} pts")
            summary = f"Official score {target_a}–{target_b} vs. charted {charted_team_a}–{charted_team_b} ({', '.join(parts)})."
        return ScoreboardVerification(
            status=status,
            source="coach_override",
            scoreboard_team_a=target_a,
            scoreboard_team_b=target_b,
            scoreboard_start_team_a=scoreboard_start_team_a,
            scoreboard_start_team_b=scoreboard_start_team_b,
            charted_team_a=charted_team_a,
            charted_team_b=charted_team_b,
            delta_team_a=delta_a,
            delta_team_b=delta_b,
            windows_checked=windows_checked,
            windows_rewatched=windows_rewatched,
            gaps_backfilled=gaps_backfilled,
            failed_windows=failed_windows,
            summary=summary,
            unresolved_windows=unresolved,
        )

    if scoreboard_team_a is not None and scoreboard_team_b is not None:
        base_a = (scoreboard_start_team_a or 0) if clip_started_midgame else 0
        base_b = (scoreboard_start_team_b or 0) if clip_started_midgame else 0
        expected_a = max(0, int(scoreboard_team_a) - base_a)
        expected_b = max(0, int(scoreboard_team_b) - base_b)
        delta_a = charted_team_a - expected_a
        delta_b = charted_team_b - expected_b
        max_err = max(abs(delta_a), abs(delta_b))
        status = "verified" if max_err == 0 else ("close" if max_err <= 3 else "mismatch")

        audit_bits: list[str] = []
        if windows_rewatched > 0:
            audit_bits.append(f"{windows_rewatched} window(s) auto-reconciled")
        if gaps_backfilled > 0:
            audit_bits.append(f"{gaps_backfilled} skipped gap(s) backfilled")
        if failed_windows > 0:
            audit_bits.append(f"{failed_windows} window(s) failed during analysis")
        audit_suffix = f" ({', '.join(audit_bits)})" if audit_bits else ""

        if status == "verified":
            summary = f"Scoreboard Verified: {scoreboard_team_a}–{scoreboard_team_b}{audit_suffix}."
        else:
            parts = []
            if delta_a != 0:
                parts.append(f"{team_a_name} {delta_a:+d} pts")
            if delta_b != 0:
                parts.append(f"{team_b_name} {delta_b:+d} pts")
            summary = (
                f"Scoreboard {scoreboard_team_a}–{scoreboard_team_b} vs. charted {charted_team_a}–{charted_team_b} "
                f"({', '.join(parts)}){audit_suffix}."
            )
        return ScoreboardVerification(
            status=status,
            source="video_scoreboard",
            scoreboard_team_a=int(scoreboard_team_a),
            scoreboard_team_b=int(scoreboard_team_b),
            scoreboard_start_team_a=scoreboard_start_team_a,
            scoreboard_start_team_b=scoreboard_start_team_b,
            charted_team_a=charted_team_a,
            charted_team_b=charted_team_b,
            delta_team_a=delta_a,
            delta_team_b=delta_b,
            windows_checked=windows_checked,
            windows_rewatched=windows_rewatched,
            gaps_backfilled=gaps_backfilled,
            failed_windows=failed_windows,
            summary=summary,
            unresolved_windows=unresolved,
        )

    fail_note = f" ({failed_windows} window(s) failed during analysis.)" if failed_windows > 0 else ""
    return ScoreboardVerification(
        status="no_scoreboard",
        source="none",
        charted_team_a=charted_team_a,
        charted_team_b=charted_team_b,
        windows_checked=windows_checked,
        windows_rewatched=windows_rewatched,
        gaps_backfilled=gaps_backfilled,
        failed_windows=failed_windows,
        summary=f"No on-screen scoreboard detected in feed. Enter an official final score below to verify.{fail_note}",
        unresolved_windows=[],
    )


_PERIOD_ORDER: dict[str, int] = {"Q1": 1, "Q2": 2, "Q3": 3, "Q4": 4, "OT": 5}


def compute_quarter_scores(events: list[OpponentScoutEvent]) -> list[QuarterScoreRow]:
    """Deterministically tally points per period ('Q1'..'Q4','OT') whenever events carry period labels."""
    totals: dict[str, list[int]] = {}
    for ev in events:
        period = (ev.period or "").strip().upper()
        if period not in _PERIOD_ORDER:
            continue
        pts = _event_points(ev.event_type)
        bucket = totals.setdefault(period, [0, 0])
        if pts > 0:
            if ev.team == "team_a":
                bucket[0] += pts
            else:
                bucket[1] += pts
    if not totals:
        return []
    ordered_periods = sorted(totals.keys(), key=lambda p: _PERIOD_ORDER.get(p, 99))
    return [
        QuarterScoreRow(period=p, team_a_points=totals[p][0], team_b_points=totals[p][1])
        for p in ordered_periods
    ]


def _is_cross_type_shot_pair(et_a: str, et_b: str) -> bool:
    pair = {et_a, et_b}
    return pair == {"two_pt_make", "three_pt_make"} or pair == {"two_pt_miss", "three_pt_miss"}


def coordinate_and_calculate_opponent_stats(
    raw_events: list[OpponentScoutEvent],
    team_a_name: str,
    team_b_name: str,
    team_a_color: str = "",
    team_b_color: str = "",
    selected_focus_keys: list[str] | None = None,
    focus_target_team: FocusTargetTeam = "both",
    defense_observations: list[DefenseSchemeObservation] | None = None,
    event_window_indices: list[int] | None = None,
    team_a_roster: dict[str, dict[str, str]] | None = None,
    team_b_roster: dict[str, dict[str, str]] | None = None,
) -> tuple[list[OpponentScoutEvent], TeamBoxStats, TeamBoxStats]:
    """Stage 2 Deterministic Coordinator: deduplicate overlapping windows & compute General Stats, Four Factors, Player Box Score & focus stats."""
    active_focuses = set(selected_focus_keys) if selected_focus_keys is not None else {"three_pt_shooters"}
    target_sides = target_sides_for_scope(focus_target_team)
    rosters_by_side: dict[TeamSide, dict[str, dict[str, str]]] = {
        "team_a": team_a_roster or {},
        "team_b": team_b_roster or {},
    }

    has_window_ids = event_window_indices is not None and len(event_window_indices) == len(raw_events)
    normalized_pairs: list[tuple[OpponentScoutEvent, int | None]] = []
    for idx_ev, ev in enumerate(raw_events):
        try:
            ts_sec = ev.timestamp_sec if ev.timestamp_sec > 0 else parse_timestamp_to_seconds(ev.timestamp)
        except ValueError:
            ts_sec = max(0.0, float(ev.timestamp_sec or 0.0))

        team = _reconcile_team_by_color(ev.team, ev.jersey_color_seen, team_a_color, team_b_color)
        jersey = normalize_jersey_number(ev.player_jersey)
        shot_zone = ev.shot_zone
        if not shot_zone and ev.event_type in ("three_pt_make", "three_pt_miss"):
            shot_zone = "three_pt"
        norm_ev = ev.model_copy(
            update={
                "timestamp_sec": ts_sec,
                "timestamp": format_seconds_to_ts(ts_sec),
                "team": team,
                "player_jersey": jersey,
                "shot_zone": shot_zone,
            }
        )
        win_id = event_window_indices[idx_ev] if has_window_ids else None
        normalized_pairs.append((norm_ev, win_id))

    normalized_pairs.sort(key=lambda pair: (pair[0].timestamp_sec, pair[0].team, pair[0].event_type))

    # Deduplicate overlapping window boundary duplicates (same event_type within 6s OR cross-type 2PT/3PT boundary duplicate within 3s)
    deduped_pairs: list[tuple[OpponentScoutEvent, int | None]] = []
    for ev, curr_win in normalized_pairs:
        merged = False
        for idx in range(len(deduped_pairs) - 1, -1, -1):
            prev, prev_win = deduped_pairs[idx]
            dt_sec = ev.timestamp_sec - prev.timestamp_sec
            if dt_sec > 6.0:
                break
            if prev.team != ev.team:
                continue

            # Never merge two distinct plays charted inside the exact same video window
            if prev_win is not None and curr_win is not None and prev_win == curr_win:
                continue

            same_type = prev.event_type == ev.event_type
            cross_type = (not same_type) and dt_sec <= 3.0 and _is_cross_type_shot_pair(prev.event_type, ev.event_type)
            if not same_type and not cross_type:
                continue

            # Keep consecutive free throws by the same shooter (e.g. 2-shot foul ~4s apart) distinct if >= 3s apart
            if same_type and ev.event_type in ("ft_make", "ft_miss") and dt_sec >= 3.0:
                continue

            both_have_distinct_jerseys = (
                bool(prev.player_jersey)
                and bool(ev.player_jersey)
                and prev.player_jersey != ev.player_jersey
            )
            if both_have_distinct_jerseys and (cross_type or dt_sec > 2.5):
                continue

            prev_rank = _CONF_RANK.get(prev.confidence, 1)
            curr_rank = _CONF_RANK.get(ev.confidence, 1)
            prefer_curr = curr_rank > prev_rank

            best_event_type = ev.event_type if (cross_type and prefer_curr) else prev.event_type
            best_shot_zone = (
                ev.shot_zone if (cross_type and prefer_curr) else (prev.shot_zone or ev.shot_zone)
            )
            if best_event_type in ("three_pt_make", "three_pt_miss"):
                best_shot_zone = "three_pt"
            elif best_event_type in ("two_pt_make", "two_pt_miss") and best_shot_zone == "three_pt":
                best_shot_zone = ""

            best_jersey = prev.player_jersey or ev.player_jersey
            if prev.player_jersey and ev.player_jersey and prefer_curr:
                best_jersey = ev.player_jersey
            best_desc = (
                ev.description if (prefer_curr and ev.description) else (prev.description or ev.description)
            )
            best_conf = ev.confidence if prefer_curr else prev.confidence
            best_color = prev.jersey_color_seen or ev.jersey_color_seen
            best_period = prev.period or ev.period
            best_context = prev.play_context or ev.play_context
            deduped_pairs[idx] = (
                prev.model_copy(
                    update={
                        "event_type": best_event_type,
                        "shot_zone": best_shot_zone,
                        "player_jersey": best_jersey,
                        "description": best_desc,
                        "confidence": best_conf,
                        "jersey_color_seen": best_color,
                        "period": best_period,
                        "play_context": best_context,
                    }
                ),
                prev_win,
            )
            merged = True
            break

        if not merged:
            deduped_pairs.append((ev, curr_win))

    deduped = [ev for ev, _ in deduped_pairs]

    def_a, def_b = aggregate_defense_observations(defense_observations or [])
    def_by_side: dict[TeamSide, list[DefenseSchemeSummary]] = {"team_a": def_a, "team_b": def_b}

    def _compute_team(team_key: TeamSide, team_name: str, jersey_color: str) -> TeamBoxStats:
        roster_map = rosters_by_side[team_key]

        def _player_name(jersey: str) -> str:
            return roster_map.get(jersey, {}).get("name", "") if jersey else ""

        def _player_pos(jersey: str) -> str:
            return roster_map.get(jersey, {}).get("position", "") if jersey else ""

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

        rim_m = 0
        rim_a = 0
        mid_m = 0
        mid_a = 0
        trans_pts = 0
        second_chance_pts = 0
        blob_slob_pts = 0
        unattr_pts = 0

        shooter_map: dict[str, dict] = {}
        player_map: dict[str, dict] = {}
        rebounder_map: dict[str, dict] = {}
        unattr_3m = 0
        unattr_3a = 0

        def _player(jersey: str) -> dict:
            return player_map.setdefault(
                jersey,
                {
                    "two_m": 0,
                    "two_a": 0,
                    "three_m": 0,
                    "three_a": 0,
                    "ft_m": 0,
                    "ft_a": 0,
                    "oreb": 0,
                    "dreb": 0,
                    "ast": 0,
                    "stl": 0,
                    "tov": 0,
                    "events": 0,
                    "scoring_ts": [],
                    "key_ts": [],
                },
            )

        def _reb(jersey: str) -> dict:
            return rebounder_map.setdefault(jersey, {"oreb": 0, "dreb": 0, "ts": []})

        for ev in deduped:
            if ev.team != team_key:
                continue
            et = ev.event_type
            j = ev.player_jersey
            pts = _event_points(et)
            if pts > 0:
                if not j:
                    unattr_pts += pts
                if ev.play_context == "transition":
                    trans_pts += pts
                elif ev.play_context == "second_chance":
                    second_chance_pts += pts
                elif ev.play_context == "blob_slob":
                    blob_slob_pts += pts

            if et == "two_pt_make":
                two_m += 1
                two_a += 1
                if ev.shot_zone == "rim_paint":
                    rim_m += 1
                    rim_a += 1
                elif ev.shot_zone == "mid_range":
                    mid_m += 1
                    mid_a += 1
                if j:
                    p = _player(j)
                    p["two_m"] += 1
                    p["two_a"] += 1
                    p["events"] += 1
                    p["scoring_ts"].append(ev.timestamp)
                    p["key_ts"].append(ev.timestamp)
            elif et == "two_pt_miss":
                two_a += 1
                if ev.shot_zone == "rim_paint":
                    rim_a += 1
                elif ev.shot_zone == "mid_range":
                    mid_a += 1
                if j:
                    p = _player(j)
                    p["two_a"] += 1
                    p["events"] += 1
            elif et == "three_pt_make":
                three_m += 1
                three_a += 1
                if j:
                    rec = shooter_map.setdefault(j, {"made": 0, "att": 0, "made_ts": [], "miss_ts": []})
                    rec["made"] += 1
                    rec["att"] += 1
                    rec["made_ts"].append(ev.timestamp)
                    p = _player(j)
                    p["three_m"] += 1
                    p["three_a"] += 1
                    p["events"] += 1
                    p["scoring_ts"].append(ev.timestamp)
                    p["key_ts"].append(ev.timestamp)
                else:
                    unattr_3m += 1
                    unattr_3a += 1
            elif et == "three_pt_miss":
                three_a += 1
                if j:
                    rec = shooter_map.setdefault(j, {"made": 0, "att": 0, "made_ts": [], "miss_ts": []})
                    rec["att"] += 1
                    rec["miss_ts"].append(ev.timestamp)
                    p = _player(j)
                    p["three_a"] += 1
                    p["events"] += 1
                else:
                    unattr_3a += 1
            elif et == "ft_make":
                ft_m += 1
                ft_a += 1
                if j:
                    p = _player(j)
                    p["ft_m"] += 1
                    p["ft_a"] += 1
                    p["events"] += 1
                    p["scoring_ts"].append(ev.timestamp)
                    p["key_ts"].append(ev.timestamp)
            elif et == "ft_miss":
                ft_a += 1
                if j:
                    p = _player(j)
                    p["ft_a"] += 1
                    p["events"] += 1
            elif et == "offensive_rebound":
                oreb += 1
                if j:
                    rb = _reb(j)
                    rb["oreb"] += 1
                    rb["ts"].append(ev.timestamp)
                    p = _player(j)
                    p["oreb"] += 1
                    p["events"] += 1
                    p["key_ts"].append(ev.timestamp)
            elif et == "defensive_rebound":
                dreb += 1
                if j:
                    rb = _reb(j)
                    rb["dreb"] += 1
                    rb["ts"].append(ev.timestamp)
                    p = _player(j)
                    p["dreb"] += 1
                    p["events"] += 1
                    p["key_ts"].append(ev.timestamp)
            elif et == "turnover":
                tov += 1
                if j:
                    p = _player(j)
                    p["tov"] += 1
                    p["events"] += 1
            elif et == "steal":
                stl += 1
                if j:
                    p = _player(j)
                    p["stl"] += 1
                    p["events"] += 1
                    p["key_ts"].append(ev.timestamp)
            elif et == "assist":
                ast += 1
                if j:
                    p = _player(j)
                    p["ast"] += 1
                    p["events"] += 1
                    p["key_ts"].append(ev.timestamp)

        in_focus_scope = team_key in target_sides

        # Full Individual Player Box Score (always computed whenever any player jersey is charted)
        player_box_score: list[PlayerBoxStat] = []
        for jersey, p in player_map.items():
            pts = p["two_m"] * 2 + p["three_m"] * 3 + p["ft_m"]
            fgm = p["two_m"] + p["three_m"]
            fga = p["two_a"] + p["three_a"]
            tot_r = p["oreb"] + p["dreb"]
            p_efg = round(((fgm + 0.5 * p["three_m"]) / fga) * 100.0, 1) if fga > 0 else None
            warning = ""
            if roster_map and jersey not in roster_map:
                warning = "Not on pasted roster (verify jersey #)"
            player_box_score.append(
                PlayerBoxStat(
                    jersey_number=jersey,
                    player_name=_player_name(jersey),
                    position=_player_pos(jersey),
                    points=pts,
                    two_pt_made=p["two_m"],
                    two_pt_attempted=p["two_a"],
                    three_pt_made=p["three_m"],
                    three_pt_attempted=p["three_a"],
                    fg_made=fgm,
                    fg_attempted=fga,
                    fg_pct=_pct(fgm, fga),
                    three_pt_pct=_pct(p["three_m"], p["three_a"]),
                    ft_made=p["ft_m"],
                    ft_attempted=p["ft_a"],
                    ft_pct=_pct(p["ft_m"], p["ft_a"]),
                    total_rebounds=tot_r,
                    offensive_rebounds=p["oreb"],
                    defensive_rebounds=p["dreb"],
                    assists=p["ast"],
                    steals=p["stl"],
                    turnovers=p["tov"],
                    efg_pct=p_efg,
                    key_timestamps=p["key_ts"][:10],
                    roster_warning=warning,
                )
            )
        player_box_score.sort(
            key=lambda p: (
                -p.points,
                -p.total_rebounds,
                -p.assists,
                -p.fg_attempted,
                int(p.jersey_number) if p.jersey_number.isdigit() else 999,
                p.jersey_number,
            )
        )

        # 1. Identify 3PT Shooters (1+ made 3PT) when enabled for this team
        shooters: list[ThreePointShooterStat] = []
        if in_focus_scope and "three_pt_shooters" in active_focuses:
            for jersey, rec in shooter_map.items():
                if rec["made"] >= 1:
                    pct_val = round((rec["made"] / max(1, rec["att"])) * 100.0, 1)
                    shooters.append(
                        ThreePointShooterStat(
                            jersey_number=jersey,
                            player_name=_player_name(jersey),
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

        # 2. Top Scorers (2*2PM + 3*3PM + FTM) when enabled for this team (up to top 3 spotlight)
        top_scorers: list[TopScorerStat] = []
        if in_focus_scope and "top_scorers" in active_focuses:
            candidates: list[TopScorerStat] = []
            for jersey, p in player_map.items():
                pts = p["two_m"] * 2 + p["three_m"] * 3 + p["ft_m"]
                if pts > 0:
                    candidates.append(
                        TopScorerStat(
                            jersey_number=jersey,
                            player_name=_player_name(jersey),
                            points=pts,
                            two_pt_made=p["two_m"],
                            two_pt_attempted=p["two_a"],
                            three_pt_made=p["three_m"],
                            three_pt_attempted=p["three_a"],
                            ft_made=p["ft_m"],
                            ft_attempted=p["ft_a"],
                            scoring_timestamps=p["scoring_ts"][:12],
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
                            player_name=_player_name(jersey),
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
            points=two_m * 2 + three_m * 3 + ft_m,
            two_pt_made=two_m,
            two_pt_attempted=two_a,
            two_pt_pct=_pct(two_m, two_a),
            three_pt_made=three_m,
            three_pt_attempted=three_a,
            three_pt_pct=_pct(three_m, three_a),
            ft_made=ft_m,
            ft_attempted=ft_a,
            ft_pct=_pct(ft_m, ft_a),
            total_rebounds=oreb + dreb,
            offensive_rebounds=oreb,
            defensive_rebounds=dreb,
            turnovers=tov,
            steals=stl,
            assists=ast,
            rim_paint_made=rim_m,
            rim_paint_attempted=rim_a,
            rim_paint_pct=_pct(rim_m, rim_a),
            mid_range_made=mid_m,
            mid_range_attempted=mid_a,
            mid_range_pct=_pct(mid_m, mid_a),
            transition_points=trans_pts,
            second_chance_points=second_chance_pts,
            blob_slob_points=blob_slob_pts,
            unattributed_points=unattr_pts,
            player_box_score=player_box_score,
            three_pt_shooters=shooters,
            unattributed_three_pt_made=unattr_3m if (in_focus_scope and "three_pt_shooters" in active_focuses) else 0,
            unattributed_three_pt_attempted=unattr_3a if (in_focus_scope and "three_pt_shooters" in active_focuses) else 0,
            top_scorers=top_scorers,
            top_rebounders=top_rebounders,
            defenses_run=defenses_run,
        )

    team_a_stats = _compute_team("team_a", team_a_name, team_a_color)
    team_b_stats = _compute_team("team_b", team_b_name, team_b_color)

    # Populate deterministic Four Factors for both teams (needs opponent DREB for OREB%)
    ff_a = compute_four_factors(
        two_pt_made=team_a_stats.two_pt_made,
        two_pt_attempted=team_a_stats.two_pt_attempted,
        three_pt_made=team_a_stats.three_pt_made,
        three_pt_attempted=team_a_stats.three_pt_attempted,
        ft_made=team_a_stats.ft_made,
        ft_attempted=team_a_stats.ft_attempted,
        offensive_rebounds=team_a_stats.offensive_rebounds,
        opponent_defensive_rebounds=team_b_stats.defensive_rebounds,
        turnovers=team_a_stats.turnovers,
        assists=team_a_stats.assists,
    )
    ff_b = compute_four_factors(
        two_pt_made=team_b_stats.two_pt_made,
        two_pt_attempted=team_b_stats.two_pt_attempted,
        three_pt_made=team_b_stats.three_pt_made,
        three_pt_attempted=team_b_stats.three_pt_attempted,
        ft_made=team_b_stats.ft_made,
        ft_attempted=team_b_stats.ft_attempted,
        offensive_rebounds=team_b_stats.offensive_rebounds,
        opponent_defensive_rebounds=team_a_stats.defensive_rebounds,
        turnovers=team_b_stats.turnovers,
        assists=team_b_stats.assists,
    )
    team_a_stats = team_a_stats.model_copy(update=ff_a)
    team_b_stats = team_b_stats.model_copy(update=ff_b)

    return deduped, team_a_stats, team_b_stats


@dataclass
class OpponentScoutResult:
    execution_mode: str
    verified_events: list[OpponentScoutEvent]
    report: OpponentScoutReportOutput
    gemini_file_name: str = ""
    gemini_file_uri: str = ""
    checkpoint: dict | None = None


class OpponentScoutPipeline:
    """Watches full game film (Hudl Fan stream MP4 or GCS URI) with always-on General Stats and configurable focuses."""

    def __init__(self, gemini: GeminiClient | None = None) -> None:
        self.gemini = gemini or GeminiClient()

    @staticmethod
    def _format_roster_prompt_block(
        team_label: str,
        team_name: str,
        roster: dict[str, dict[str, str]] | None,
    ) -> str:
        if not roster:
            return ""
        ordered = sorted(
            roster.items(),
            key=lambda kv: (int(kv[0]) if kv[0].isdigit() else 999, kv[0]),
        )
        entries: list[str] = []
        for jersey, info in ordered[:30]:
            name = (info.get("name") or "").strip()
            pos = (info.get("position") or "").strip()
            if name and pos:
                entries.append(f"#{jersey} {name} ({pos})")
            elif name:
                entries.append(f"#{jersey} {name}")
            else:
                entries.append(f"#{jersey}")
        return (
            f"- {team_label} ({team_name}) ROSTER GROUNDING: {', '.join(entries)}. "
            "Prefer jersey numbers from this roster when reading digits; only output a different number if unmistakably clear."
        )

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
        team_a_roster: dict[str, dict[str, str]] | None = None,
        team_b_roster: dict[str, dict[str, str]] | None = None,
        scoreboard_left_team: str = "",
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

        roster_lines = [
            line
            for line in (
                self._format_roster_prompt_block("team_a", team_a_name, team_a_roster),
                self._format_roster_prompt_block("team_b", team_b_name, team_b_roster),
            )
            if line
        ]
        roster_section = ("\n" + "\n".join(roster_lines)) if roster_lines else ""

        slot_lock_line = ""
        if scoreboard_left_team == "team_a":
            slot_lock_line = (
                f"\n  * SCOREBOARD SLOT LOCK: On this broadcast, team_a (\"{team_a_name}\") is the LEFT/TOP slot "
                f"and team_b (\"{team_b_name}\") is the RIGHT/BOTTOM slot — DO NOT flip them."
            )
        elif scoreboard_left_team == "team_b":
            slot_lock_line = (
                f"\n  * SCOREBOARD SLOT LOCK: On this broadcast, team_b (\"{team_b_name}\") is the LEFT/TOP slot "
                f"and team_a (\"{team_a_name}\") is the RIGHT/BOTTOM slot — DO NOT flip them."
            )

        extra_blocks: list[str] = []

        if "three_pt_shooters" in active_slugs:
            extra_blocks.append(
                "- [FOCUS: three_pt_shooters] CRITICAL: Read the shooter's jersey number on EVERY 3-point attempt (both made AND missed) "
                "for the target team(s). Watch before release, follow-through, and jogging back on defense. Put digits only in player_jersey."
            )

        if "top_scorers" in active_slugs:
            extra_blocks.append(
                "- [FOCUS: top_scorers] CRITICAL: Read the shooter's jersey number on ALL 2-point shots, 3-point shots, AND Free Throws "
                "for the target team(s) so exact individual point totals can be calculated."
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

        focus_section = (
            f"\nADDITIONAL SELECTED SCOUTING FOCUSES (Target Scope: {target_desc}):\n" + "\n".join(extra_blocks)
            if extra_blocks
            else "\nADDITIONAL FOCUSES: None selected (General Stats only — leave defense_observations and focus_observations empty)."
        )

        return f"""
You are a meticulous varsity basketball film statistician charting live play-by-play statistics for BOTH teams in a game film window ({span}).

TEAMS & UNIFORM GROUNDING (CRITICAL — NEVER SWAP TEAMS):
- team_a = "{team_a_name}" | Uniform: {color_a}
- team_b = "{team_b_name}" | Uniform: {color_b}{roster_section}
- Populate team_a_observed_color and team_b_observed_color with the actual jersey colors you observe on court.
- For EVERY logged event, fill jersey_color_seen with the visible jersey color of the player involved, and populate player_jersey (digits only) whenever readable on shots, rebounds, assists, steals, and turnovers.

ON-SCREEN SCOREBOARD READING & SELF-CHECK (CRITICAL FOR ACCURACY):
- Check if an on-screen scoreboard / score bug is visible in the video overlay or gym scoreboard.
- If readable, set scoreboard_visible=true and record:
  * scoreboard_left_team = 'team_a' or 'team_b' indicating which team occupies the LEFT (or TOP) slot on the scoreboard.{slot_lock_line}
  * scoreboard_start_team_a & scoreboard_start_team_b = scores at the START of this clip (first readable frame).
  * scoreboard_end_team_a & scoreboard_end_team_b = scores at the END of this clip (last readable frame).
  * Match each scoreboard slot carefully to team_a ("{team_a_name}", {color_a}) vs team_b ("{team_b_name}", {color_b}) by name/abbreviation/color — NEVER swap them.
- USE THE SCOREBOARD TO VERIFY EVERY MADE SHOT:
  * When the scoreboard increments by +1 -> log ft_make; +2 -> log two_pt_make; +3 -> log three_pt_make.
  * Before returning JSON, verify that your charted made points for each team (2*two_pt_make + 3*three_pt_make + 1*ft_make) match (scoreboard_end - scoreboard_start)!
- If no scoreboard is visible/readable in this clip, set scoreboard_visible=false and leave scoreboard start/end fields null.

ALWAYS-ON GENERAL STATS CHARTING RULES (BOTH TEAMS — LOG EVERY LIVE PLAY CHRONOLOGICALLY):
1. two_pt_make / two_pt_miss:
   - Log EVERY field goal attempt taken INSIDE the 3-point arc (layups, dunks, runners, floaters, paint finishes, mid-range jumpers).
   - Set shot_zone='rim_paint' for layups/dunks/paint finishes/floaters in the lane, or shot_zone='mid_range' for pull-ups/elbow/baseline 2PT jumpers outside the paint.
   - NEVER log free throws as two_pt_make or two_pt_miss.
2. three_pt_make / three_pt_miss:
   - Log EVERY field goal attempt taken with BOTH feet behind the 3-point arc and set shot_zone='three_pt'.
   - Put digits only in player_jersey (e.g., "14", "0", "00") whenever readable; leave "" only if occluded.
3. ft_make / ft_miss (ALWAYS CHART FREE THROWS FOR BOTH TEAMS):
   - Log EVERY free throw attempt separately as ft_make (1 pt) or ft_miss (0 pts) so total team points reconcile with the scoreboard (free throws stay strictly separate from 2PT% and 3PT%).
   - On a 2-shot or 3-shot foul trip, log EACH free throw attempt as its own event with its own timestamp.
4. offensive_rebound / defensive_rebound:
   - After every missed field goal (or final missed FT) that stays live, log who secures the board:
     * offensive_rebound (same team that missed)
     * defensive_rebound (defending team)
5. turnover:
   - Offensive team loses possession without a shot (bad pass, travel, double dribble, offensive foul, out of bounds, violation, or stripped/picked). Include player_jersey when visible.
6. steal:
   - DEFENSIVE team actively intercepts a pass or strips the ball handler (live-ball steal produces BOTH a 'turnover' for offense AND a 'steal' for defense). Include player_jersey when visible.
7. assist:
   - Scoring team's pass directly leading to a made 2PT or 3PT field goal. Include passer's player_jersey when visible.
8. TACTICAL CONTEXT TAGS (LIGHTWEIGHT — POPULATE WHEN CLEAR, ELSE ''):
   - period: 'Q1', 'Q2', 'Q3', 'Q4', or 'OT' when readable on the scoreboard.
   - play_context: 'transition' (fast break/early offense), 'second_chance' (putback/after OREB), 'blob_slob' (out-of-bounds set), 'press_break', or 'half_court'.
{focus_section}

TIMESTAMP & OUTPUT RULES:
- Report event timestamps relative to the start of this video clip (MM:SS) or absolute game time (MM:SS); be consistent and accurate to the second.
- If this window contains only halftime, timeout, or dead time, return empty lists (still record scoreboard start/end if visible).
- Keep team_a_observed_color and team_b_observed_color to 1-2 words (e.g., "White", "Blue"). Keep every description, note, and observation concise (<= 12 words) with zero repeated text.

Return strict JSON matching OpponentWatcherWindowOutput.
""".strip()

    def _build_reconciliation_prompt(
        self,
        window: VideoWindow,
        team_a_name: str,
        team_b_name: str,
        team_a_color: str,
        team_b_color: str,
        audit: ScoreboardWindowAudit,
        prev_events: list[OpponentScoutEvent],
        focus_specs: list[FocusSpec] | None = None,
        focus_target_team: FocusTargetTeam = "both",
        custom_focus_notes: str = "",
        team_a_roster: dict[str, dict[str, str]] | None = None,
        team_b_roster: dict[str, dict[str, str]] | None = None,
        scoreboard_left_team: str = "",
    ) -> str:
        """Build a laser-focused Stage 1.5 re-watch prompt anchored to exact scoreboard point deltas."""
        base_prompt = self._build_watcher_prompt(
            window,
            team_a_name,
            team_b_name,
            team_a_color,
            team_b_color,
            focus_specs=focus_specs,
            focus_target_team=focus_target_team,
            custom_focus_notes=custom_focus_notes,
            team_a_roster=team_a_roster,
            team_b_roster=team_b_roster,
            scoreboard_left_team=scoreboard_left_team,
        )
        scoring_summary = [
            f"  - [{ev.timestamp}] {team_a_name if ev.team == 'team_a' else team_b_name} {ev.event_type} #{ev.player_jersey or '?'}: {ev.description}"
            for ev in prev_events
            if _event_points(ev.event_type) > 0
        ]
        prev_block = "\n".join(scoring_summary) if scoring_summary else "  - (None charted in first pass)"

        discrepancy_lines: list[str] = []
        if audit.scoreboard_start_a is not None and audit.scoreboard_end_a is not None:
            status_a = (
                f"MISSING +{audit.expected_delta_a - audit.charted_delta_a} pts"
                if audit.diff_a < 0
                else (f"OVER-COUNTED by +{audit.diff_a} pts" if audit.diff_a > 0 else "EXACT MATCH")
            )
            discrepancy_lines.append(
                f"- team_a ({team_a_name}): Scoreboard went {audit.scoreboard_start_a} -> {audit.scoreboard_end_a} "
                f"(+{audit.expected_delta_a} pts). First pass charted +{audit.charted_delta_a} pts ({status_a})."
            )
        if audit.scoreboard_start_b is not None and audit.scoreboard_end_b is not None:
            status_b = (
                f"MISSING +{audit.expected_delta_b - audit.charted_delta_b} pts"
                if audit.diff_b < 0
                else (f"OVER-COUNTED by +{audit.diff_b} pts" if audit.diff_b > 0 else "EXACT MATCH")
            )
            discrepancy_lines.append(
                f"- team_b ({team_b_name}): Scoreboard went {audit.scoreboard_start_b} -> {audit.scoreboard_end_b} "
                f"(+{audit.expected_delta_b} pts). First pass charted +{audit.charted_delta_b} pts ({status_b})."
            )

        reconcile_header = (
            "SCOREBOARD AUDIT RE-WATCH AT 3.0 FPS (CRITICAL CORRECTION PASS):\n"
            "Our first pass on this window did NOT match the on-screen scoreboard delta:\n"
            + "\n".join(discrepancy_lines)
            + "\n\nFirst-pass scoring plays found:\n"
            + prev_block
            + "\n\nYOUR MANDATE ON THIS HIGH-FPS RE-WATCH:\n"
            "- Watch EVERY SINGLE TIME the on-screen scoreboard increments (+1 FT, +2 2PT, +3 3PT) for both teams.\n"
            "- Find any missed free throws, fast-break layups, putbacks, or 2PT-vs-3PT misclassifications (or remove any false make where the scoreboard did not change).\n"
            "- Return the COMPLETE corrected list of ALL events (makes, misses, FTs, rebounds, turnovers, steals, assists, plus focus observations) for this entire window so scored points match the scoreboard delta EXACTLY.\n\n"
        )
        return reconcile_header + base_prompt

    async def _run_dead_time_scan(self, remote_uri: str, total_duration_sec: float) -> CoarseActivityScanOutput | None:
        prompt = f"""
You are scanning a basketball game film ({format_seconds_to_ts(total_duration_sec)} total) to locate ACTIVE BASKETBALL PLAY intervals so we only skip extended dead time.

Identify contiguous [start_ts, end_ts] intervals of live game play (quarters, live possessions, free throws).
ONLY SKIP extended dead time (>= 90 seconds): pre-game warmups, halftime, long delays, or post-game empty court.
DO NOT skip short timeouts, free throws, or between-quarter breaks (< 90s) — when in doubt, INCLUDE the interval so no baskets are missed.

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
        quarter_scores: list[QuarterScoreRow] | None = None,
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
                "Executive summary <= 55 words; tendencies & focus bullets <= 16 words each with [MM:SS] citations."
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
        q_payload = [q.model_dump() for q in (quarter_scores or [])]

        prompt = f"""
You are an elite varsity basketball advance scout writing an actionable Opponent Scouting Brief for "{title}".

{style_guide}

FOCUS TARGET SCOPE FOR EXTRA FOCUSES: {target_label}
SELECTED FOCUS MODULES: {[f.name for f in focus_specs]}

EXACT COMPUTED STATS & FOUR FACTORS (DO NOT ALTER ANY NUMBERS OR PERCENTAGES):
Team A ({team_a.team_name}):
{json.dumps(team_a.model_dump(), indent=2)}

Team B ({team_b.team_name}):
{json.dumps(team_b.model_dump(), indent=2)}

QUARTER-BY-QUARTER SCORING (if captured):
{json.dumps(q_payload, indent=2)}

3PT SHOT LOG SAMPLE (if enabled):
{json.dumps(sample_3pt, indent=2)}

CHARTED FOCUS OBSERVATIONS FROM FILM:
{json.dumps(obs_payload, indent=2)}

REQUIRED `focus_findings` TOPICS (generate exactly 1 FocusFinding entry per item below; leave focus_findings=[] if empty):
{json.dumps(required_finding_topics, indent=2)}

INSTRUCTIONS:
- Highlight shooting splits (2PT%, 3PT%, eFG%, PPP), shot-zone profile (rim/paint vs mid-range), transition/second-chance points, rebounding battles (OREB%), turnovers/steals, and assists.
- Whenever a player has a player_name on the roster, cite them as `#Jersey Name` (e.g., `#14 Smith`).
- If "three_pt_shooters" is selected, populate perimeter_threat_notes calling out identified 3PT shooters by team, #jersey (and name if known), and exact 3PM/3PA (3PT%). Otherwise leave perimeter_threat_notes empty.
- If "top_scorers" or "defenses_run" or "top_rebounders" are selected, weave those exact findings (including key scorer tendencies when observed) into executive_summary, tendencies, and game_plan_keys.
- For each topic in REQUIRED `focus_findings`, ground team_a_notes / team_b_notes strictly in the charted film observations with [MM:SS] timestamps (if focus_target_team is team_a, leave team_b_notes empty; if team_b, leave team_a_notes empty).
- Return strict JSON matching OpponentScoutingBriefOutput.
""".strip()
        return await self.gemini.generate_structured(
            prompt=prompt,
            response_schema=OpponentScoutingBriefOutput,
            model=settings.gemini_pro_model,
            thinking_level=settings.gemini_stage3_thinking,
        )

    async def resynthesize_brief(
        self,
        *,
        title: str,
        team_a: TeamBoxStats,
        team_b: TeamBoxStats,
        events: list[OpponentScoutEvent],
        focus_specs: list[FocusSpec],
        focus_target_team: FocusTargetTeam,
        custom_focus_notes: str,
        focus_observations: list[FocusObservation],
        report_style: str = "clipboard",
        quarter_scores: list[QuarterScoreRow] | None = None,
    ) -> OpponentScoutingBriefOutput:
        """Fast Stage-3-only brief refresh from edited Play-by-Play stats & checkpointed focus observations."""
        if not self.gemini.is_live:
            return self._build_deterministic_brief(
                title=title,
                team_a_stats=team_a,
                team_b_stats=team_b,
                focus_specs=focus_specs,
                focus_target_team=focus_target_team,
                custom_focus_notes=custom_focus_notes,
                focus_observations=focus_observations,
            )
        return await self._synthesize_brief(
            title=title,
            team_a=team_a,
            team_b=team_b,
            events=events,
            focus_specs=focus_specs,
            focus_target_team=focus_target_team,
            custom_focus_notes=custom_focus_notes,
            focus_observations=focus_observations,
            report_style=report_style,
            quarter_scores=quarter_scores,
        )

    async def run(
        self,
        title: str,
        team_a_name: str,
        team_b_name: str,
        team_a_color: str = "",
        team_b_color: str = "",
        team_a_roster: dict[str, dict[str, str]] | None = None,
        team_b_roster: dict[str, dict[str, str]] | None = None,
        focus_specs: list[FocusSpec] | None = None,
        focus_target_team: FocusTargetTeam = "both",
        custom_focus_notes: str = "",
        report_style: str = "clipboard",
        video_path: Path | None = None,
        work_dir: Path | None = None,
        gcs_uri: str = "",
        video_duration_sec: float = 0.0,
        start_sec: float | None = None,
        end_sec: float | None = None,
        cached_remote_file: tuple[str, str] | None = None,
        cached_events: list[OpponentScoutEvent] | None = None,
        cached_checkpoint: dict | None = None,
        official_score_team_a: int | None = None,
        official_score_team_b: int | None = None,
        clip_started_midgame: bool = False,
        max_audit_rewatches: int = 6,
        on_remote_file_uploaded: Callable[[str, str], None] | None = None,
        on_stage2_verified: Callable[[list[OpponentScoutEvent]], None] | None = None,
        on_stage2_checkpoint: Callable[[dict], None] | None = None,
        cancel_check: Callable[[], bool] | None = None,
        deferred_retry_cooldown_sec: float = 20.0,
        on_progress: ScoutProgressCallback | None = None,
    ) -> OpponentScoutResult:
        def report(stage: str, pct: int, msg: str) -> None:
            if on_progress:
                on_progress(stage, pct, msg)

        def _check_cancelled() -> None:
            if cancel_check and cancel_check():
                raise ScoutCancelledError("Opponent Scout cancelled by coach.")

        if focus_specs is None:
            focus_specs = [FocusSpec(slug="three_pt_shooters", name="Identify 3PT Shooters", is_builtin=True)]
        selected_keys = [f.slug for f in focus_specs]
        selected_labels = [f.name for f in focus_specs]

        has_local_video = video_path is not None and video_path.exists()
        has_gcs_video = bool(gcs_uri and gcs_uri.startswith("gs://"))
        is_vertex = bool(getattr(self.gemini, "is_vertex_ai", False))
        use_gcs_direct = has_gcs_video and is_vertex
        use_live = self.gemini.is_live and (has_local_video or use_gcs_direct)

        _check_cancelled()

        if not use_live:
            return self._run_demo_mode(
                title=title,
                team_a_name=team_a_name,
                team_b_name=team_b_name,
                team_a_color=team_a_color,
                team_b_color=team_b_color,
                team_a_roster=team_a_roster,
                team_b_roster=team_b_roster,
                focus_specs=focus_specs,
                focus_target_team=focus_target_team,
                custom_focus_notes=custom_focus_notes,
                official_score_team_a=official_score_team_a,
                official_score_team_b=official_score_team_b,
                report=report,
            )

        effective_duration = float(video_duration_sec or 0.0)
        if effective_duration <= 0 and has_local_video and video_path is not None:
            meta = await asyncio.to_thread(probe_video_metadata, video_path)
            effective_duration = float(meta.get("duration_sec", 0.0) or 0.0)
        if effective_duration <= 0:
            effective_duration = 1800.0

        # Resolve optional [start_sec, end_sec] bounds for local MP4 & GCS uploads
        clip_start = max(0.0, float(start_sec)) if (start_sec is not None and start_sec > 0) else 0.0
        clip_end = (
            min(effective_duration, float(end_sec))
            if (end_sec is not None and end_sec > clip_start)
            else effective_duration
        )
        if clip_end <= clip_start:
            clip_start = 0.0
            clip_end = effective_duration
        has_custom_bounds = clip_start > 0.0 or (end_sec is not None and clip_end < effective_duration - 1.0)
        analyzed_span_sec = max(1.0, clip_end - clip_start)

        shared_remote_name = gcs_uri if use_gcs_direct else (cached_remote_file[0] if cached_remote_file else "")
        shared_remote_uri = gcs_uri if use_gcs_direct else (cached_remote_file[1] if cached_remote_file else "")
        windows_analyzed = 0
        observed_color_a = team_a_color
        observed_color_b = team_b_color
        all_defense_obs: list[DefenseSchemeObservation] = []
        all_focus_obs: list[FocusObservation] = []
        scoreboard_verification: ScoreboardVerification | None = None
        checkpoint_payload: dict | None = None

        if cached_events:
            verified_events = list(cached_events)
            cp = cached_checkpoint if isinstance(cached_checkpoint, dict) else {}
            if not observed_color_a and cp.get("observed_color_a"):
                observed_color_a = str(cp["observed_color_a"])
            if not observed_color_b and cp.get("observed_color_b"):
                observed_color_b = str(cp["observed_color_b"])
            for raw_d in cp.get("defense_observations") or []:
                try:
                    all_defense_obs.append(DefenseSchemeObservation.model_validate(raw_d))
                except Exception:
                    pass
            for raw_f in cp.get("focus_observations") or []:
                try:
                    all_focus_obs.append(FocusObservation.model_validate(raw_f))
                except Exception:
                    pass
            windows_analyzed = int(cp.get("windows_analyzed") or 0)
            sb_meta = cp.get("scoreboard_meta") if isinstance(cp.get("scoreboard_meta"), dict) else {}
            audits_restored: list[ScoreboardWindowAudit] = []
            for raw_a in sb_meta.get("unresolved_windows") or []:
                try:
                    audits_restored.append(ScoreboardWindowAudit.model_validate(raw_a))
                except Exception:
                    pass

            report(
                "aggregating",
                78,
                f"Resuming from Stage 2 checkpoint ({len(verified_events)} charted events)…",
            )
            verified_events, team_a_stats, team_b_stats = coordinate_and_calculate_opponent_stats(
                verified_events,
                team_a_name=team_a_name,
                team_b_name=team_b_name,
                team_a_color=observed_color_a,
                team_b_color=observed_color_b,
                selected_focus_keys=selected_keys,
                focus_target_team=focus_target_team,
                defense_observations=all_defense_obs,
                team_a_roster=team_a_roster,
                team_b_roster=team_b_roster,
            )
            scoreboard_verification = build_scoreboard_verification(
                team_a_name=team_a_name,
                team_b_name=team_b_name,
                charted_team_a=team_a_stats.points,
                charted_team_b=team_b_stats.points,
                scoreboard_team_a=sb_meta.get("end_a") if sb_meta.get("visible") else None,
                scoreboard_team_b=sb_meta.get("end_b") if sb_meta.get("visible") else None,
                scoreboard_start_team_a=sb_meta.get("start_a") if sb_meta.get("visible") else None,
                scoreboard_start_team_b=sb_meta.get("start_b") if sb_meta.get("visible") else None,
                official_score_team_a=official_score_team_a,
                official_score_team_b=official_score_team_b,
                clip_started_midgame=clip_started_midgame or clip_start > 0.0,
                windows_checked=int(sb_meta.get("windows_checked", 0) or 0),
                windows_rewatched=int(sb_meta.get("windows_rewatched", 0) or 0),
                gaps_backfilled=int(sb_meta.get("gaps_backfilled", 0) or 0),
                failed_windows=int(sb_meta.get("failed_windows", 0) or 0),
                unresolved_windows=audits_restored,
            )
            checkpoint_payload = cp or None
        else:
            initial_segments = (
                [
                    {
                        "id": "opponent-bounds",
                        "drill_name": title,
                        "segment_type": "game_quarter",
                        "start_ts": format_seconds_to_ts(clip_start),
                        "end_ts": format_seconds_to_ts(clip_end),
                        "court_zone": "full",
                        "prompt": "",
                    }
                ]
                if has_custom_bounds
                else []
            )
            windows = build_analysis_windows(
                segments=initial_segments,
                session_type="game",
                total_duration_sec=effective_duration,
            )

            # Vertex AI enforces a hard 2 GiB per-file gs:// cap and long/HLS-remuxed files (>1.5 GB or >90 min)
            # can trigger 400 INVALID_ARGUMENT; automatically route oversized streams to clean 2 FPS yuv420p slices.
            file_size_mb = 0.0
            if has_local_video and video_path is not None:
                file_size_mb = video_path.stat().st_size / (1024 * 1024)
            elif use_gcs_direct and gcs_uri:
                from app.services.gcs_storage import get_gcs_blob_size

                file_size_mb = (await asyncio.to_thread(get_gcs_blob_size, gcs_uri)) / (1024 * 1024)

            max_offset_mb = min(1500, settings.gemini_direct_upload_max_mb) if (use_gcs_direct or is_vertex) else settings.gemini_direct_upload_max_mb
            oversized_for_offset = (file_size_mb > max_offset_mb) or ((use_gcs_direct or is_vertex) and effective_duration > 5400.0)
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
                    report("watching", 30, "Reading film natively from GCS (Vertex AI — zero upload wait)…")
                elif shared_remote_uri:
                    report("watching", 30, "Reusing cached Gemini video upload (instant start)…")
                elif video_path is not None and video_path.exists():
                    report("watching", 28, f"Uploading {video_path.name} once for zero-CPU offset scouting…")
                    shared_remote_name, shared_remote_uri = await self.gemini.upload_video_file(video_path)
                    if on_remote_file_uploaded and shared_remote_uri:
                        on_remote_file_uploaded(shared_remote_name, shared_remote_uri)

                _check_cancelled()

                if settings.enable_dead_time_filter and analyzed_span_sec >= 600.0 and shared_remote_uri:
                    report("watching", 33, f"Pass 0: Scanning with {settings.gemini_lite_model} to skip extended dead time…")
                    scan = await self._run_dead_time_scan(shared_remote_uri, effective_duration)
                    if scan and scan.active_intervals:
                        # Pad Pass 0 active intervals by ±10s and strictly clamp inside [clip_start, clip_end]
                        padded_intervals: list[dict] = []
                        for item in scan.active_intervals:
                            d = item.model_dump()
                            try:
                                raw_s = parse_timestamp_to_seconds(str(d.get("start_ts", "00:00")))
                                raw_e = parse_timestamp_to_seconds(str(d.get("end_ts", "00:00")))
                                s_sec = max(clip_start, raw_s - 10.0)
                                e_sec = min(clip_end, raw_e + 10.0)
                                if e_sec - s_sec < 15.0:
                                    continue
                                d["start_ts"] = format_seconds_to_ts(s_sec)
                                d["end_ts"] = format_seconds_to_ts(e_sec)
                            except ValueError:
                                continue
                            padded_intervals.append(d)
                        filtered = build_windows_from_active_intervals(
                            intervals=padded_intervals,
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
            bounds_note = (
                f" [{format_seconds_to_ts(clip_start)}–{format_seconds_to_ts(clip_end)}]"
                if has_custom_bounds
                else ""
            )
            report("watching", 36, f"Stage 1: Charting {total_windows} film window(s){bounds_note}{focus_summary}{mode_note}…")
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
                fps_val: float,
            ) -> OpponentWatcherWindowOutput:
                src = await _resolve_slice_source()
                if abs(fps_val - float(settings.gemini_video_fps)) > 0.05:
                    clip_path = await asyncio.to_thread(slice_window_with_ffmpeg, src, win, slice_dir, fps_val)
                else:
                    clip_path = await asyncio.to_thread(slice_window_with_ffmpeg, src, win, slice_dir)
                try:
                    return await self.gemini.analyze_video_window(
                        video_path=clip_path,
                        prompt=prompt,
                        response_schema=OpponentWatcherWindowOutput,
                        model=settings.gemini_flash_model,
                        fps=fps_val,
                        media_resolution=win_res,
                        thinking_level=settings.gemini_watcher_thinking,
                    )
                finally:
                    clip_path.unlink(missing_ok=True)

            async def _watch_one(
                win: VideoWindow,
                force_resolution: str | None = None,
                prompt_override: str | None = None,
                label_prefix: str = "scout",
                fps_override: float | None = None,
            ) -> OpponentWatcherWindowOutput:
                nonlocal force_clean_slices
                _check_cancelled()
                prompt = prompt_override or self._build_watcher_prompt(
                    win,
                    team_a_name,
                    team_b_name,
                    team_a_color,
                    team_b_color,
                    focus_specs=focus_specs,
                    focus_target_team=focus_target_team,
                    custom_focus_notes=custom_focus_notes,
                    team_a_roster=team_a_roster,
                    team_b_roster=team_b_roster,
                )
                win_res = force_resolution or settings.gemini_video_resolution
                fps_val = float(fps_override) if (fps_override is not None and fps_override > 0) else float(settings.gemini_video_fps)
                if win.use_remote_offset and shared_remote_uri and not force_clean_slices:
                    try:
                        return await self.gemini.analyze_remote_video(
                            file_uri=shared_remote_uri,
                            prompt=prompt,
                            response_schema=OpponentWatcherWindowOutput,
                            model=settings.gemini_flash_model,
                            label=f"{label_prefix}:{int(win.start_sec)}-{int(win.end_sec)}s",
                            fps=fps_val,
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
                                "switching to clean %.1f FPS yuv420p FFmpeg window slices.",
                                format_seconds_to_ts(win.start_sec),
                                format_seconds_to_ts(win.end_sec),
                                exc,
                                fps_val,
                            )
                            force_clean_slices = True
                            return await _analyze_via_clean_slice(win, prompt, win_res, fps_val)
                        raise

                return await _analyze_via_clean_slice(win, prompt, win_res, fps_val)

            def _to_abs_sec(win: VideoWindow, ts_str: str, fallback_sec: float) -> float:
                win_len = max(1.0, win.end_sec - win.start_sec)
                try:
                    local_s = parse_timestamp_to_seconds(ts_str)
                except ValueError:
                    local_s = fallback_sec or 0.0
                return (win.start_sec + local_s) if local_s <= (win_len + 5.0) else local_s

            def _adjust_window_output(
                win: VideoWindow,
                out: OpponentWatcherWindowOutput,
                rewatched: bool = False,
            ) -> WindowChartRecord:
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

                return WindowChartRecord(
                    window=win,
                    events=adj_events,
                    defense_observations=adj_defs,
                    focus_observations=adj_focus,
                    scoreboard_visible=bool(out.scoreboard_visible),
                    scoreboard_left_team=out.scoreboard_left_team or "",
                    scoreboard_start_a=out.scoreboard_start_team_a,
                    scoreboard_start_b=out.scoreboard_start_team_b,
                    scoreboard_end_a=out.scoreboard_end_team_a,
                    scoreboard_end_b=out.scoreboard_end_team_b,
                    scoreboard_period_end=out.scoreboard_period_end or "",
                    rewatched=rewatched,
                )

            async def _run_window(idx: int, win: VideoWindow) -> WindowChartRecord | None:
                nonlocal windows_done
                if idx > 0 and settings.watcher_launch_stagger_sec > 0 and deferred_retry_cooldown_sec > 0:
                    await asyncio.sleep(min(settings.watcher_launch_stagger_sec * min(idx, 2), 4.0))
                async with sem:
                    _check_cancelled()
                    try:
                        out = await _watch_one(win)
                    except ScoutCancelledError:
                        raise
                    except Exception as exc:
                        if _is_retryable_gemini_error(exc):
                            logger.warning("Opponent scout window %d deferred on transient error: %s", idx, exc)
                            deferred.append((win, exc))
                            return None
                        raise
                    windows_done += 1
                    pct = 36 + int((windows_done / max(1, total_windows)) * 32)
                    report(
                        "watching",
                        pct,
                        f"Stage 1: Charted {windows_done}/{total_windows} film windows ({format_seconds_to_ts(win.start_sec)}–{format_seconds_to_ts(win.end_sec)})…",
                    )
                    return _adjust_window_output(win, out)

            raw_records = list(await asyncio.gather(*[_run_window(i, w) for i, w in enumerate(windows)]))
            records: list[WindowChartRecord] = [r for r in raw_records if r is not None]

            _check_cancelled()

            permanently_failed: list[tuple[VideoWindow, Exception]] = []
            if deferred:
                report("watching", 70, f"Cooling down {int(deferred_retry_cooldown_sec)}s before retrying {len(deferred)} window(s)…")
                if deferred_retry_cooldown_sec > 0:
                    await asyncio.sleep(deferred_retry_cooldown_sec)
                for win, _orig in deferred:
                    _check_cancelled()
                    try:
                        out = await _watch_one(win, force_resolution="MEDIUM")
                        records.append(_adjust_window_output(win, out))
                        windows_done += 1
                    except ScoutCancelledError:
                        raise
                    except Exception as retry_exc:
                        permanently_failed.append((win, retry_exc))

            if permanently_failed:
                fail_ratio = len(permanently_failed) / max(1, total_windows)
                if total_windows < 4 or fail_ratio > 0.25:
                    raise permanently_failed[0][1]

            records.sort(key=lambda r: (r.window.start_sec, r.window.window_index))
            locked_left_team = _infer_scoreboard_left_team(records)

            # ------------------------------------------------------------------
            # Stage 1.5: Deterministic Scoreboard Audit, Gap Backfill & 3.0 FPS Re-Watch
            # ------------------------------------------------------------------
            gaps_backfilled = 0
            windows_rewatched = 0
            next_win_idx = max((r.window.window_index for r in records), default=-1) + 1

            audits, mismatched_indices, audit_meta = audit_scoreboard_windows(records, observed_color_a, observed_color_b)

            # Stage 1.5A: Backfill any Pass 0 skipped time gaps where scoreboard jumped
            if audit_meta.get("visible"):
                gaps = detect_scoreboard_gaps(records, audit_meta.get("cleaned_scores") or [])
                if gaps:
                    _check_cancelled()
                    report(
                        "watching",
                        72,
                        f"Stage 1.5: Scoreboard jumped across {len(gaps)} skipped gap(s) — backfilling missed play…",
                    )
                    for gap_start, gap_end, _ga, _gb in gaps[:3]:
                        _check_cancelled()
                        gap_wins = build_analysis_windows(
                            segments=[
                                {
                                    "id": "gap-backfill",
                                    "drill_name": title,
                                    "segment_type": "game_quarter",
                                    "start_ts": format_seconds_to_ts(max(clip_start, gap_start)),
                                    "end_ts": format_seconds_to_ts(min(clip_end, gap_end)),
                                    "court_zone": "full",
                                    "prompt": "",
                                }
                            ],
                            session_type="game",
                            total_duration_sec=effective_duration,
                        )
                        for gw in gap_wins:
                            gw.window_index = next_win_idx
                            next_win_idx += 1
                            gw.use_remote_offset = use_offset_mode
                            gw.clip_path = video_path if has_local_video else None
                            try:
                                async with sem:
                                    g_out = await _watch_one(gw, label_prefix="scout-gap")
                                records.append(_adjust_window_output(gw, g_out))
                                gaps_backfilled += 1
                                windows_done += 1
                            except ScoutCancelledError:
                                raise
                            except Exception as gap_exc:
                                logger.warning("Stage 1.5 gap backfill failed (%s–%s): %s", format_seconds_to_ts(gw.start_sec), format_seconds_to_ts(gw.end_sec), gap_exc)
                    if gaps_backfilled > 0:
                        records.sort(key=lambda r: (r.window.start_sec, r.window.window_index))
                        locked_left_team = _infer_scoreboard_left_team(records) or locked_left_team
                        audits, mismatched_indices, audit_meta = audit_scoreboard_windows(
                            records, observed_color_a, observed_color_b
                        )

            # Stage 1.5B: Targeted 3.0 FPS re-watch of up to max_audit_rewatches mismatched windows
            if audit_meta.get("visible") and mismatched_indices and max_audit_rewatches > 0:
                _check_cancelled()
                audit_by_win_idx = {a.window_index: a for a in audits}
                target_rec_indices = mismatched_indices[:max_audit_rewatches]
                report(
                    "watching",
                    74,
                    f"Stage 1.5: Scoreboard audit re-watching {len(target_rec_indices)} mismatched window(s) at 3.0 FPS…",
                )

                async def _rewatch_record(rec_idx: int) -> None:
                    nonlocal windows_rewatched
                    _check_cancelled()
                    rec = records[rec_idx]
                    aud = audit_by_win_idx.get(rec.window.window_index)
                    if aud is None:
                        return
                    old_err = abs(aud.diff_a) + abs(aud.diff_b)
                    padded_end = min(clip_end, rec.window.end_sec + 6.0)
                    padded_win = VideoWindow(
                        window_index=rec.window.window_index,
                        segment_id=rec.window.segment_id,
                        segment_name=rec.window.segment_name,
                        segment_type=rec.window.segment_type,
                        start_sec=rec.window.start_sec,
                        end_sec=padded_end,
                        court_zone=rec.window.court_zone,
                        prompt=rec.window.prompt,
                        clip_path=rec.window.clip_path,
                        use_remote_offset=rec.window.use_remote_offset,
                    )
                    reconcile_prompt = self._build_reconciliation_prompt(
                        window=padded_win,
                        team_a_name=team_a_name,
                        team_b_name=team_b_name,
                        team_a_color=observed_color_a,
                        team_b_color=observed_color_b,
                        audit=aud,
                        prev_events=rec.events,
                        focus_specs=focus_specs,
                        focus_target_team=focus_target_team,
                        custom_focus_notes=custom_focus_notes,
                        team_a_roster=team_a_roster,
                        team_b_roster=team_b_roster,
                        scoreboard_left_team=locked_left_team,
                    )
                    try:
                        async with sem:
                            new_out = await _watch_one(
                                padded_win,
                                prompt_override=reconcile_prompt,
                                label_prefix="scout-audit",
                                fps_override=3.0,
                            )
                    except ScoutCancelledError:
                        raise
                    except Exception as rw_exc:
                        logger.warning(
                            "Stage 1.5 scoreboard re-watch failed for window %s–%s: %s",
                            aud.start_ts,
                            aud.end_ts,
                            rw_exc,
                        )
                        return

                    new_rec = _adjust_window_output(padded_win, new_out, rewatched=True)
                    new_rec.window = rec.window
                    if not new_rec.scoreboard_visible and rec.scoreboard_visible:
                        new_rec.scoreboard_visible = True
                        new_rec.scoreboard_start_a = rec.scoreboard_start_a
                        new_rec.scoreboard_start_b = rec.scoreboard_start_b
                        new_rec.scoreboard_end_a = rec.scoreboard_end_a
                        new_rec.scoreboard_end_b = rec.scoreboard_end_b

                    # Monotonic improvement guard: only replace Pass 1 if error strictly drops
                    new_pts_a, new_pts_b = _window_charted_points(new_rec.events, observed_color_a, observed_color_b)
                    new_diff_a = (
                        (new_pts_a - aud.expected_delta_a)
                        if (aud.scoreboard_start_a is not None and aud.scoreboard_end_a is not None)
                        else 0
                    )
                    new_diff_b = (
                        (new_pts_b - aud.expected_delta_b)
                        if (aud.scoreboard_start_b is not None and aud.scoreboard_end_b is not None)
                        else 0
                    )
                    new_err = abs(new_diff_a) + abs(new_diff_b)
                    if new_err < old_err:
                        logger.info(
                            "Stage 1.5 3.0 FPS re-watch improved window %s–%s error from %d pts -> %d pts",
                            aud.start_ts,
                            aud.end_ts,
                            old_err,
                            new_err,
                        )
                        records[rec_idx] = new_rec
                        windows_rewatched += 1
                    else:
                        logger.info(
                            "Stage 1.5 3.0 FPS re-watch did not improve window %s–%s (old_err=%d, new_err=%d); keeping Pass 1",
                            aud.start_ts,
                            aud.end_ts,
                            old_err,
                            new_err,
                        )

                await asyncio.gather(*[_rewatch_record(ri) for ri in target_rec_indices])
                audits, _, audit_meta = audit_scoreboard_windows(records, observed_color_a, observed_color_b)

            windows_analyzed = windows_done
            raw_events: list[OpponentScoutEvent] = []
            event_window_indices: list[int] = []
            for rec in records:
                for ev in rec.events:
                    raw_events.append(ev)
                    event_window_indices.append(rec.window.window_index)
            all_defense_obs = [d for rec in records for d in rec.defense_observations]
            all_focus_obs = deduplicate_focus_observations([fo for rec in records for fo in rec.focus_observations])

            report("aggregating", 80, f"Stage 2: Deduplicating & verifying stats from {len(raw_events)} events…")
            verified_events, team_a_stats, team_b_stats = coordinate_and_calculate_opponent_stats(
                raw_events,
                team_a_name=team_a_name,
                team_b_name=team_b_name,
                team_a_color=observed_color_a,
                team_b_color=observed_color_b,
                selected_focus_keys=selected_keys,
                focus_target_team=focus_target_team,
                defense_observations=all_defense_obs,
                event_window_indices=event_window_indices,
                team_a_roster=team_a_roster,
                team_b_roster=team_b_roster,
            )
            scoreboard_verification = build_scoreboard_verification(
                team_a_name=team_a_name,
                team_b_name=team_b_name,
                charted_team_a=team_a_stats.points,
                charted_team_b=team_b_stats.points,
                scoreboard_team_a=audit_meta.get("end_a") if audit_meta.get("visible") else None,
                scoreboard_team_b=audit_meta.get("end_b") if audit_meta.get("visible") else None,
                scoreboard_start_team_a=audit_meta.get("start_a") if audit_meta.get("visible") else None,
                scoreboard_start_team_b=audit_meta.get("start_b") if audit_meta.get("visible") else None,
                official_score_team_a=official_score_team_a,
                official_score_team_b=official_score_team_b,
                clip_started_midgame=clip_started_midgame or clip_start > 0.0,
                windows_checked=int(audit_meta.get("windows_checked", 0) or 0),
                windows_rewatched=windows_rewatched,
                gaps_backfilled=gaps_backfilled,
                failed_windows=len(permanently_failed),
                unresolved_windows=audits,
            )

            checkpoint_payload = {
                "observed_color_a": observed_color_a,
                "observed_color_b": observed_color_b,
                "scoreboard_left_team": locked_left_team,
                "windows_analyzed": windows_analyzed,
                "defense_observations": [d.model_dump() for d in all_defense_obs],
                "focus_observations": [f.model_dump() for f in all_focus_obs],
                "scoreboard_meta": {
                    "visible": bool(audit_meta.get("visible")),
                    "start_a": audit_meta.get("start_a"),
                    "start_b": audit_meta.get("start_b"),
                    "end_a": audit_meta.get("end_a"),
                    "end_b": audit_meta.get("end_b"),
                    "windows_checked": int(audit_meta.get("windows_checked", 0) or 0),
                    "windows_rewatched": windows_rewatched,
                    "gaps_backfilled": gaps_backfilled,
                    "failed_windows": len(permanently_failed),
                    "unresolved_windows": [a.model_dump() for a in audits],
                },
            }
            if on_stage2_verified:
                on_stage2_verified(verified_events)
            if on_stage2_checkpoint:
                on_stage2_checkpoint(checkpoint_payload)

        _check_cancelled()
        quarter_scores = compute_quarter_scores(verified_events)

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
            quarter_scores=quarter_scores,
        )

        final_report = OpponentScoutReportOutput(
            team_a=team_a_stats,
            team_b=team_b_stats,
            quarter_scores=quarter_scores,
            scouting_brief=brief,
            scoreboard_verification=scoreboard_verification,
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
            checkpoint=checkpoint_payload,
        )

    def _build_deterministic_brief(
        self,
        *,
        title: str,
        team_a_stats: TeamBoxStats,
        team_b_stats: TeamBoxStats,
        focus_specs: list[FocusSpec],
        focus_target_team: FocusTargetTeam,
        custom_focus_notes: str,
        focus_observations: list[FocusObservation] | None = None,
    ) -> OpponentScoutingBriefOutput:
        active_set = {f.slug for f in focus_specs}
        target_sides = target_sides_for_scope(focus_target_team)

        def _fmt_tag(jersey: str, name: str) -> str:
            return f"#{jersey} {name}" if name else f"#{jersey}"

        threat_notes: list[str] = []
        if "three_pt_shooters" in active_set:
            for ts in (team_a_stats, team_b_stats):
                for sh in ts.three_pt_shooters:
                    threat_notes.append(
                        f"{ts.team_name} {_fmt_tag(sh.jersey_number, sh.player_name)}: {sh.three_pt_made}/{sh.three_pt_attempted} 3PT ({sh.three_pt_pct}%) — makes at {', '.join(sh.made_timestamps)}."
                    )

        obs_by_key: dict[str, list[FocusObservation]] = {}
        for o in focus_observations or []:
            obs_by_key.setdefault(o.focus_key, []).append(o)

        findings: list[FocusFinding] = []
        for spec in focus_specs:
            if spec.slug in STAT_COMPUTED_FOCUSES:
                continue
            saved_obs = obs_by_key.get(spec.slug) or []
            if saved_obs:
                a_notes = [f"[{o.timestamp}] {o.observation}" for o in saved_obs if o.team == "team_a" and "team_a" in target_sides][:6]
                b_notes = [f"[{o.timestamp}] {o.observation}" for o in saved_obs if o.team == "team_b" and "team_b" in target_sides][:6]
                findings.append(
                    FocusFinding(
                        focus_key=spec.slug,
                        focus_title=spec.name,
                        summary=f"Refreshed film observations for {spec.name} ({len(saved_obs)} logged sightings).",
                        team_a_notes=a_notes,
                        team_b_notes=b_notes,
                        timestamps=[o.timestamp for o in saved_obs[:8]],
                    )
                )
            elif spec.slug == "offensive_sets":
                findings.append(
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
                findings.append(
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
                findings.append(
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
            elif spec.slug == "blob_slob_sets":
                findings.append(
                    FocusFinding(
                        focus_key=spec.slug,
                        focus_title=spec.name,
                        summary="Box-set BLOB screens target strong-side corner shooter and opposite block lob.",
                        team_a_notes=[
                            "[17:22] Box BLOB — #22 seals low block off cross-screen for baseline spin layup.",
                        ] if "team_a" in target_sides else [],
                        team_b_notes=[
                            "[10:12] Stack SLOB — #15 slips backdoor off elbow catch by #21.",
                        ] if "team_b" in target_sides else [],
                        timestamps=["10:12", "17:22"],
                    )
                )
            elif spec.slug == "press_packages":
                findings.append(
                    FocusFinding(
                        focus_key=spec.slug,
                        focus_title=spec.name,
                        summary="2-2-1 and 1-2-2 delay presses deploy after made FTs/baskets; vulnerable to middle flasher.",
                        team_a_notes=[
                            "[07:00] 2-2-1 Press after made FT traps first sideline pass then retreats to Man.",
                        ] if "team_a" in target_sides else [],
                        team_b_notes=[
                            "[06:35] 1-2-2 3/4-court delay press forces sideline dribble before dropping into 3-2 Zone.",
                        ] if "team_b" in target_sides else [],
                        timestamps=["06:35", "07:00"],
                    )
                )
            elif spec.slug == "key_player_tendencies":
                findings.append(
                    FocusFinding(
                        focus_key=spec.slug,
                        focus_title=spec.name,
                        summary="Top perimeter threats prefer catch-and-shoot right wing 3s and strong-hand rim attacks.",
                        team_a_notes=[
                            "[01:12] #14 elite catch-and-shoot threat on right wing/slot; run off line with high hand.",
                            "[02:35] #22 prefers right-block drop step and baseline spin finish.",
                        ] if "team_a" in target_sides else [],
                        team_b_notes=[
                            "[03:05] #2 comfortable pulling up going left off ball screens; force into help.",
                        ] if "team_b" in target_sides else [],
                        timestamps=["01:12", "02:35", "03:05"],
                    )
                )
            else:
                findings.append(
                    FocusFinding(
                        focus_key=spec.slug,
                        focus_title=spec.name,
                        summary=f"Film observations for custom focus '{spec.name}'.",
                        team_a_notes=[f"[06:44] {team_a_stats.team_name} film checkpoint noted for {spec.name}."] if "team_a" in target_sides else [],
                        team_b_notes=[f"[10:12] {team_b_stats.team_name} film checkpoint noted for {spec.name}."] if "team_b" in target_sides else [],
                        timestamps=["06:44", "10:12"],
                    )
                )

        if custom_focus_notes.strip():
            custom_obs = obs_by_key.get("custom_notes") or []
            findings.append(
                FocusFinding(
                    focus_key="custom_notes",
                    focus_title="Coach Custom Focus",
                    summary=f"Response to your focus note: \"{custom_focus_notes.strip()[:140]}\"",
                    team_a_notes=(
                        [f"[{o.timestamp}] {o.observation}" for o in custom_obs if o.team == "team_a"][:5]
                        or [f"[09:40] {team_a_stats.team_name}: Observed key sequence relevant to your custom focus."]
                    ) if "team_a" in target_sides else [],
                    team_b_notes=(
                        [f"[{o.timestamp}] {o.observation}" for o in custom_obs if o.team == "team_b"][:5]
                        or [f"[17:50] {team_b_stats.team_name}: Observed key sequence relevant to your custom focus."]
                    ) if "team_b" in target_sides else [],
                    timestamps=[o.timestamp for o in custom_obs[:6]] or ["09:40", "17:50"],
                )
            )

        keys = [
            "Prioritize weak-side box-outs to eliminate second-chance putbacks.",
            "Protect cross-court skip passes against aggressive wing gap defenders.",
        ]
        if "three_pt_shooters" in active_set and team_a_stats.three_pt_shooters:
            sh0 = team_a_stats.three_pt_shooters[0]
            keys.insert(0, f"Run {team_a_stats.team_name} {_fmt_tag(sh0.jersey_number, sh0.player_name)} ({sh0.three_pt_made}/{sh0.three_pt_attempted} 3PT) off the arc with high-hand closeouts.")
        elif "defenses_run" in active_set and team_b_stats.defenses_run:
            d0 = team_b_stats.defenses_run[0]
            keys.insert(0, f"Prepare high-post flashes and short-corner skips to attack {team_b_stats.team_name}'s {d0.scheme_name}.")

        return OpponentScoutingBriefOutput(
            executive_summary=(
                f"Scout for {title}: {team_a_stats.team_name} scored {team_a_stats.points} PTS "
                f"({team_a_stats.two_pt_pct}% 2PT, {team_a_stats.three_pt_pct}% 3PT, {team_a_stats.efg_pct}% eFG%, {team_a_stats.ppp} PPP); "
                f"{team_b_stats.team_name} finished with {team_b_stats.points} PTS "
                f"({team_b_stats.two_pt_pct}% 2PT, {team_b_stats.three_pt_pct}% 3PT, {team_b_stats.total_rebounds} REB)."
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
            focus_findings=findings,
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
        team_a_roster: dict[str, dict[str, str]] | None = None,
        team_b_roster: dict[str, dict[str, str]] | None = None,
        official_score_team_a: int | None = None,
        official_score_team_b: int | None = None,
    ) -> OpponentScoutResult:
        """Deterministic Demo Mode adapting dynamically to selected focuses, custom notes, rosters, and target team."""
        report("watching", 38, "Demo Mode: Charting sample two-team possessions & selected focuses…")
        ca = team_a_color or "Blue"
        cb = team_b_color or "White"
        selected_keys = [f.slug for f in focus_specs]
        selected_labels = [f.name for f in focus_specs]
        active_set = set(selected_keys)

        demo_events = [
            # Team A possessions (Q1–Q4 with shot zones & play contexts)
            OpponentScoutEvent(timestamp="01:12", period="Q1", shot_zone="three_pt", play_context="half_court", team="team_a", event_type="three_pt_make", player_jersey="14", jersey_color_seen=ca, confidence="high", description="#14 drains catch-and-shoot 3 from right wing."),
            OpponentScoutEvent(timestamp="01:12", period="Q1", play_context="half_court", team="team_a", event_type="assist", player_jersey="3", jersey_color_seen=ca, confidence="high", description="#3 drive-and-kick assist to #14."),
            OpponentScoutEvent(timestamp="02:35", period="Q1", shot_zone="rim_paint", play_context="half_court", team="team_a", event_type="two_pt_make", player_jersey="22", jersey_color_seen=ca, confidence="high", description="#22 finishes right-block post layup."),
            OpponentScoutEvent(timestamp="03:50", period="Q1", shot_zone="three_pt", play_context="half_court", team="team_a", event_type="three_pt_miss", player_jersey="14", jersey_color_seen=ca, confidence="high", description="#14 contested top-of-key 3 rattles out."),
            OpponentScoutEvent(timestamp="03:53", period="Q1", play_context="second_chance", team="team_a", event_type="offensive_rebound", player_jersey="34", jersey_color_seen=ca, confidence="high", description="#34 crashes weak-side glass for offensive board."),
            OpponentScoutEvent(timestamp="03:55", period="Q1", shot_zone="rim_paint", play_context="second_chance", team="team_a", event_type="two_pt_make", player_jersey="34", jersey_color_seen=ca, confidence="high", description="#34 putback finish through contact."),
            OpponentScoutEvent(timestamp="05:18", period="Q1", play_context="half_court", team="team_a", event_type="turnover", player_jersey="3", jersey_color_seen=ca, confidence="medium", description="#3 cross-court skip pass intercepted."),
            OpponentScoutEvent(timestamp="06:44", period="Q2", shot_zone="three_pt", play_context="transition", team="team_a", event_type="three_pt_make", player_jersey="5", jersey_color_seen=ca, confidence="high", description="#5 knocks down left-corner 3 in transition."),
            OpponentScoutEvent(timestamp="06:44", period="Q2", play_context="transition", team="team_a", event_type="assist", player_jersey="10", jersey_color_seen=ca, confidence="high", description="#10 pitch-ahead assist."),
            OpponentScoutEvent(timestamp="08:15", period="Q2", shot_zone="mid_range", play_context="half_court", team="team_a", event_type="two_pt_miss", player_jersey="22", jersey_color_seen=ca, confidence="medium", description="#22 turnaround jumper short."),
            OpponentScoutEvent(timestamp="09:40", period="Q2", shot_zone="three_pt", play_context="half_court", team="team_a", event_type="three_pt_make", player_jersey="14", jersey_color_seen=ca, confidence="high", description="#14 relocation 3 from left wing."),
            OpponentScoutEvent(timestamp="09:40", period="Q2", play_context="half_court", team="team_a", event_type="assist", player_jersey="5", jersey_color_seen=ca, confidence="medium", description="#5 extra pass swing assist."),
            OpponentScoutEvent(timestamp="11:20", period="Q2", play_context="transition", team="team_a", event_type="steal", player_jersey="10", jersey_color_seen=ca, confidence="high", description="#10 jumps passing lane at top of key."),
            OpponentScoutEvent(timestamp="11:24", period="Q2", shot_zone="rim_paint", play_context="transition", team="team_a", event_type="two_pt_make", player_jersey="10", jersey_color_seen=ca, confidence="high", description="#10 transition layup off steal."),
            OpponentScoutEvent(timestamp="13:05", period="Q3", shot_zone="three_pt", play_context="half_court", team="team_a", event_type="three_pt_miss", player_jersey="5", jersey_color_seen=ca, confidence="high", description="#5 pull-up 3 off ball screen misses long."),
            OpponentScoutEvent(timestamp="14:30", period="Q3", play_context="half_court", team="team_a", event_type="defensive_rebound", player_jersey="34", jersey_color_seen=ca, confidence="high", description="#34 secures defensive rebound in paint."),
            OpponentScoutEvent(timestamp="15:48", period="Q3", shot_zone="three_pt", play_context="half_court", team="team_a", event_type="three_pt_miss", player_jersey="11", jersey_color_seen=ca, confidence="high", description="#11 corner 3 misses off back rim (0/1)."),
            OpponentScoutEvent(timestamp="17:22", period="Q3", shot_zone="rim_paint", play_context="blob_slob", team="team_a", event_type="two_pt_make", player_jersey="22", jersey_color_seen=ca, confidence="high", description="#22 baseline spin finish off BLOB."),
            OpponentScoutEvent(timestamp="18:45", period="Q4", shot_zone="three_pt", play_context="half_court", team="team_a", event_type="three_pt_make", player_jersey="14", jersey_color_seen=ca, confidence="high", description="#14 deep catch-and-shoot 3 from right slot."),
            OpponentScoutEvent(timestamp="18:45", period="Q4", play_context="half_court", team="team_a", event_type="assist", player_jersey="3", jersey_color_seen=ca, confidence="high", description="#3 pocket kick-out assist."),
            OpponentScoutEvent(timestamp="20:10", period="Q4", play_context="half_court", team="team_a", event_type="defensive_rebound", player_jersey="22", jersey_color_seen=ca, confidence="medium", description="#22 defensive board."),
            OpponentScoutEvent(timestamp="21:30", period="Q4", shot_zone="rim_paint", play_context="half_court", team="team_a", event_type="two_pt_miss", player_jersey="34", jersey_color_seen=ca, confidence="medium", description="#34 contested hook misses."),
            OpponentScoutEvent(timestamp="22:55", period="Q4", play_context="half_court", team="team_a", event_type="turnover", player_jersey="10", jersey_color_seen=ca, confidence="high", description="#10 traveling violation on baseline drive."),

            # Team B possessions (Q1–Q4)
            OpponentScoutEvent(timestamp="01:40", period="Q1", shot_zone="rim_paint", play_context="half_court", team="team_b", event_type="two_pt_make", player_jersey="21", jersey_color_seen=cb, confidence="high", description="#21 attacks closeout for rim finish."),
            OpponentScoutEvent(timestamp="03:05", period="Q1", shot_zone="three_pt", play_context="half_court", team="team_b", event_type="three_pt_make", player_jersey="2", jersey_color_seen=cb, confidence="high", description="#2 hits step-back 3 from top of arc."),
            OpponentScoutEvent(timestamp="04:20", period="Q1", shot_zone="mid_range", play_context="half_court", team="team_b", event_type="two_pt_miss", player_jersey="15", jersey_color_seen=cb, confidence="medium", description="#15 elbow jumper misses."),
            OpponentScoutEvent(timestamp="04:23", period="Q1", play_context="second_chance", team="team_b", event_type="offensive_rebound", player_jersey="33", jersey_color_seen=cb, confidence="high", description="#33 tips in offensive rebound."),
            OpponentScoutEvent(timestamp="04:24", period="Q1", shot_zone="rim_paint", play_context="second_chance", team="team_b", event_type="two_pt_make", player_jersey="33", jersey_color_seen=cb, confidence="high", description="#33 putback layup."),
            OpponentScoutEvent(timestamp="05:18", period="Q1", play_context="transition", team="team_b", event_type="steal", player_jersey="2", jersey_color_seen=cb, confidence="high", description="#2 steals skip pass."),
            OpponentScoutEvent(timestamp="05:25", period="Q1", shot_zone="three_pt", play_context="transition", team="team_b", event_type="three_pt_make", player_jersey="23", jersey_color_seen=cb, confidence="high", description="#23 transition trail 3 from right wing."),
            OpponentScoutEvent(timestamp="05:25", period="Q1", play_context="transition", team="team_b", event_type="assist", player_jersey="2", jersey_color_seen=cb, confidence="high", description="#2 hit-ahead assist to #23."),
            OpponentScoutEvent(timestamp="07:10", period="Q2", shot_zone="three_pt", play_context="half_court", team="team_b", event_type="three_pt_miss", player_jersey="2", jersey_color_seen=cb, confidence="high", description="#2 deep 3 off screen hits front iron."),
            OpponentScoutEvent(timestamp="08:18", period="Q2", play_context="half_court", team="team_b", event_type="defensive_rebound", player_jersey="33", jersey_color_seen=cb, confidence="high", description="#33 pulls down defensive board."),
            OpponentScoutEvent(timestamp="10:12", period="Q2", shot_zone="rim_paint", play_context="blob_slob", team="team_b", event_type="two_pt_make", player_jersey="15", jersey_color_seen=cb, confidence="high", description="#15 backdoor cut layup off SLOB."),
            OpponentScoutEvent(timestamp="10:12", period="Q2", play_context="blob_slob", team="team_b", event_type="assist", player_jersey="21", jersey_color_seen=cb, confidence="high", description="#21 high-post bounce pass assist."),
            OpponentScoutEvent(timestamp="11:20", period="Q2", play_context="half_court", team="team_b", event_type="turnover", player_jersey="21", jersey_color_seen=cb, confidence="high", description="#21 telegraph pass stolen by #10."),
            OpponentScoutEvent(timestamp="13:08", period="Q3", play_context="half_court", team="team_b", event_type="defensive_rebound", player_jersey="23", jersey_color_seen=cb, confidence="high", description="#23 long rebound on missed 3."),
            OpponentScoutEvent(timestamp="14:27", period="Q3", shot_zone="three_pt", play_context="half_court", team="team_b", event_type="three_pt_miss", player_jersey="23", jersey_color_seen=cb, confidence="high", description="#23 catch-and-shoot corner 3 short."),
            OpponentScoutEvent(timestamp="16:15", period="Q3", shot_zone="rim_paint", play_context="half_court", team="team_b", event_type="two_pt_miss", player_jersey="33", jersey_color_seen=cb, confidence="medium", description="#33 contested layup misses."),
            OpponentScoutEvent(timestamp="17:50", period="Q3", shot_zone="three_pt", play_context="half_court", team="team_b", event_type="three_pt_make", player_jersey="2", jersey_color_seen=cb, confidence="high", description="#2 quick-trigger 3 from left wing."),
            OpponentScoutEvent(timestamp="17:50", period="Q3", play_context="half_court", team="team_b", event_type="assist", player_jersey="15", jersey_color_seen=cb, confidence="medium", description="#15 flare screen pass assist."),
            OpponentScoutEvent(timestamp="19:15", period="Q4", play_context="half_court", team="team_b", event_type="turnover", player_jersey="33", jersey_color_seen=cb, confidence="medium", description="#33 offensive 3-second violation."),
            OpponentScoutEvent(timestamp="20:07", period="Q4", shot_zone="mid_range", play_context="half_court", team="team_b", event_type="two_pt_miss", player_jersey="2", jersey_color_seen=cb, confidence="medium", description="#2 runner misses off glass."),
            OpponentScoutEvent(timestamp="21:33", period="Q4", play_context="half_court", team="team_b", event_type="defensive_rebound", player_jersey="21", jersey_color_seen=cb, confidence="high", description="#21 clears defensive rebound."),
            OpponentScoutEvent(timestamp="22:10", period="Q4", shot_zone="three_pt", play_context="half_court", team="team_b", event_type="three_pt_miss", player_jersey="23", jersey_color_seen=cb, confidence="high", description="#23 right-wing 3 misses wide."),
        ]

        # Always include Free Throws (part of General Stats for scoreboard reconciliation)
        demo_events.extend(
            [
                OpponentScoutEvent(timestamp="06:10", period="Q2", team="team_a", event_type="ft_make", player_jersey="14", jersey_color_seen=ca, confidence="high", description="#14 makes 1st free throw."),
                OpponentScoutEvent(timestamp="06:14", period="Q2", team="team_a", event_type="ft_make", player_jersey="14", jersey_color_seen=ca, confidence="high", description="#14 makes 2nd free throw."),
                OpponentScoutEvent(timestamp="12:40", period="Q3", team="team_a", event_type="ft_make", player_jersey="22", jersey_color_seen=ca, confidence="high", description="#22 converts and-1 free throw."),
                OpponentScoutEvent(timestamp="09:05", period="Q2", team="team_b", event_type="ft_make", player_jersey="2", jersey_color_seen=cb, confidence="high", description="#2 makes free throw."),
                OpponentScoutEvent(timestamp="09:09", period="Q2", team="team_b", event_type="ft_miss", player_jersey="2", jersey_color_seen=cb, confidence="high", description="#2 misses 2nd free throw."),
                OpponentScoutEvent(timestamp="15:02", period="Q3", team="team_b", event_type="ft_make", player_jersey="21", jersey_color_seen=cb, confidence="high", description="#21 hits 1st free throw."),
                OpponentScoutEvent(timestamp="15:06", period="Q3", team="team_b", event_type="ft_make", player_jersey="21", jersey_color_seen=cb, confidence="high", description="#21 hits 2nd free throw."),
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

        report("aggregating", 75, "Demo Mode: Computing exact General Stats, Four Factors & focus breakdowns…")
        verified, team_a_stats, team_b_stats = coordinate_and_calculate_opponent_stats(
            demo_events,
            team_a_name=team_a_name,
            team_b_name=team_b_name,
            team_a_color=ca,
            team_b_color=cb,
            selected_focus_keys=selected_keys,
            focus_target_team=focus_target_team,
            defense_observations=demo_defenses,
            team_a_roster=team_a_roster,
            team_b_roster=team_b_roster,
        )
        quarter_scores = compute_quarter_scores(verified)

        brief = self._build_deterministic_brief(
            title=title,
            team_a_stats=team_a_stats,
            team_b_stats=team_b_stats,
            focus_specs=focus_specs,
            focus_target_team=focus_target_team,
            custom_focus_notes=custom_focus_notes,
        )
        brief = brief.model_copy(
            update={
                "executive_summary": (
                    f"Demo Scout for {title}: {team_a_name} shot {team_a_stats.two_pt_pct}% on 2s, "
                    f"{team_a_stats.three_pt_pct}% from 3 ({team_a_stats.efg_pct}% eFG%, {team_a_stats.assists} AST); "
                    f"{team_b_name} countered with {team_b_stats.two_pt_pct}% on 2s, {team_b_stats.three_pt_pct}% from 3, "
                    f"and {team_b_stats.total_rebounds} REB. Add GEMINI_API_KEY or Vertex AI to scout live film."
                )
            }
        )

        demo_sb = build_scoreboard_verification(
            team_a_name=team_a_name,
            team_b_name=team_b_name,
            charted_team_a=team_a_stats.points,
            charted_team_b=team_b_stats.points,
            scoreboard_team_a=team_a_stats.points,
            scoreboard_team_b=team_b_stats.points,
            scoreboard_start_team_a=0,
            scoreboard_start_team_b=0,
            official_score_team_a=official_score_team_a,
            official_score_team_b=official_score_team_b,
            windows_checked=1,
        )

        checkpoint_payload = {
            "observed_color_a": ca,
            "observed_color_b": cb,
            "windows_analyzed": 1,
            "defense_observations": [d.model_dump() for d in demo_defenses],
            "focus_observations": [],
            "scoreboard_meta": {
                "visible": True,
                "start_a": 0,
                "start_b": 0,
                "end_a": team_a_stats.points,
                "end_b": team_b_stats.points,
                "windows_checked": 1,
                "windows_rewatched": 0,
                "gaps_backfilled": 0,
                "failed_windows": 0,
                "unresolved_windows": [],
            },
        }

        final_report = OpponentScoutReportOutput(
            team_a=team_a_stats,
            team_b=team_b_stats,
            quarter_scores=quarter_scores,
            scouting_brief=brief,
            scoreboard_verification=demo_sb,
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
            checkpoint=checkpoint_payload,
        )

