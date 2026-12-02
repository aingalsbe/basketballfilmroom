"""Basketball Film Room Agent Swarm Orchestrator (Stages 0–4).

Topology:
  Stage 0 — Deterministic Prep (Tier1FFmpegVLMPipeline + active jersey roster + official GameStats leads)
  Stage 1 — Parallel Video Watcher Agents (Gemini 2.5 Flash) per window
  Stage 2 — Film Coordinator (overlap dedupe, strict roster Jersey & Confidence Gate, stat join)
  Stage 3 — Parallel Specialist Grader Agents (Gemini 2.5 Pro): Segment Graders + Player Scouts
  Stage 4 — Head Coach Synthesizer Agent (Gemini 2.5 Pro): cross-player calibration & Team Summary
"""

from __future__ import annotations

import asyncio
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from app.config import settings
from app.schemas import (
    BatchPlayerReportOutput,
    CategoryGrade,
    CoarseActivityScanOutput,
    DrillBreakdownItem,
    KeyValueMetric,
    LetterGrade,
    ObservedEventSchema,
    PlayerReportCardOutput,
    PlayerSighting,
    RosterGradeRollup,
    SegmentGradeOutput,
    TeamSummaryOutput,
    TimestampedNote,
    WatcherWindowOutput,
)
from app.services.gemini_client import GeminiClient
from app.services.media_prep import (
    VideoWindow,
    build_windows_from_active_intervals,
    format_seconds_to_ts,
    parse_timestamp_to_seconds,
)
from app.services.perception import PerceptionPipeline, Tier1FFmpegVLMPipeline
from app.services.visual_roster import compose_roster_visual_key

CALIBRATED_RUBRIC_PROMPT = """
CALIBRATED A-F COACHING GRADING RUBRIC (DO NOT INFLATE GRADES):
- A+ / A / A-: Standout film. Consistently executes coach criteria, strong motor, loud communication, elevates teammates.
- B+ / B / B-: Solid varsity execution with only minor or isolated lapses; consistent effort and discipline.
- C+ / C / C-: Baseline / inconsistent. Mix of good reps and clear recurring technical, spacing, or effort breakdowns.
- D+ / D / D-: Below standard. Repeated breakdowns on core prompt criteria, slow reactions, or low engagement.
- F: Severe, persistent breakdown or lack of effort across the film.
- N/A: Insufficient verified reps or clear visibility on film to grade fairly. NEVER guess a grade without film evidence.

EVIDENCE-FIRST RULE:
- Every strength and growth area MUST cite exact video timestamps like [04:12].
- Only attribute actions to players explicitly verified in the provided timeline.
""".strip()

CLIPBOARD_STYLE_PROMPT = """
WRITING STYLE — COACH'S CLIPBOARD (STRICT BREVITY, ZERO FLUFF, NO REPETITION):
- Write like a sharp varsity basketball coach's clipboard — punchy, scannable, concrete hoops terms only.
- NEVER pad with filler ("Overall, the player demonstrated...", "It is worth noting that...").
- NEVER repeat the same play or timestamp across multiple sections (headline, category grades, strengths/growth, drill breakdown).
- Strict word & bullet caps:
  * Player headline: 1 crisp sentence (<= 14 words).
  * Player category_grades: max 3 categories; rationale <= 10 words (fragment style, e.g., "Active gap help, loud closeout calls.").
  * Player strengths & growth_areas: 2-3 bullets max each, <= 15 words per bullet with [MM:SS].
  * Player next_step_focus: 1 concrete action cue (<= 18 words).
  * Target <= 180 words total per Player Report Card so it fits cleanly on 1 printed page.
  * Team executive_summary: 2-3 crisp sentences max (<= 55 words).
  * Segment summary: 1 takeaway sentence (<= 18 words); max 2 weak points (<= 12 words each).
  * Team top_strengths & top_weak_points: exactly 3 bullets each, <= 15 words per bullet with [MM:SS].
  * Roster rollup headline: <= 8 words per player.
  * Next-practice plan: 3 concrete items (<= 18 words each) as "Drill Name (Time) — Exact Fix".
""".strip()

DETAILED_STYLE_PROMPT = """
WRITING STYLE — DETAILED SCOUTING REPORT:
- Provide thorough, evidence-backed coaching analysis with concrete basketball terminology and exact [MM:SS] timestamps.
- Avoid repeating identical observations across sections; keep every bullet actionable and grounded in film evidence.
""".strip()


def _style_prompt(report_style: str) -> str:
    return DETAILED_STYLE_PROMPT if (report_style or "").strip().lower() == "detailed" else CLIPBOARD_STYLE_PROMPT


def _has_meaningful_box_stats(box_score: dict | None) -> bool:
    if not isinstance(box_score, dict):
        return False
    stat_keys = (
        "minutes",
        "points",
        "fg_attempts",
        "three_attempts",
        "ft_attempts",
        "rebounds",
        "assists",
        "steals",
        "blocks",
        "turnovers",
        "fouls",
    )
    return any(float(box_score.get(k, 0) or 0) > 0 for k in stat_keys)


def build_dnp_player_report(
    player: RosterEntry,
    session_type: str,
    box_score: dict | None = None,
    season_avg: dict | None = None,
) -> PlayerReportCardOutput:
    """Deterministic $0 / 0ms N/A report card for DNP or unverified players with < 2 verified film events."""
    stat_summary: list[KeyValueMetric] = []
    if session_type == "game" and box_score:
        stat_summary.append(KeyValueMetric(label="MIN", value=str(box_score.get("minutes", 0))))
        stat_summary.append(KeyValueMetric(label="PTS", value=str(box_score.get("points", 0))))
        if season_avg:
            stat_summary.append(KeyValueMetric(label="Season Avg", value=f"{season_avg.get('ppg', 0)} PPG"))
    else:
        stat_summary.append(KeyValueMetric(label="Verified Film Reps", value="0–1 (Insufficient Visibility)"))

    return PlayerReportCardOutput(
        player_id=player.player_id,
        player_name=player.full_name,
        jersey_number=player.jersey,
        overall_grade="N/A",
        headline="Insufficient verified film reps or DNP — grade withheld to avoid guessing.",
        visibility_confidence="insufficient",
        category_grades=[],
        strengths=[],
        growth_areas=[],
        stat_summary=stat_summary,
        drill_breakdown=[],
        next_step_focus="No film grade recorded; confirm active jersey visibility or playing time on next session.",
    )


@dataclass
class RosterEntry:
    player_id: str
    full_name: str
    jersey: str
    position: str = ""
    visual_notes: str = ""
    photo_path: str = ""


@dataclass
class SwarmResult:
    execution_mode: str
    verified_events: list[ObservedEventSchema]
    segment_grades: list[SegmentGradeOutput]
    player_reports: list[PlayerReportCardOutput]
    team_summary: TeamSummaryOutput
    gemini_file_name: str = ""
    gemini_file_uri: str = ""


ProgressCallback = Callable[[str, int, str], None]

OCR_LOOKALIKE_PAIRS: tuple[tuple[str, str], ...] = (
    ("1", "7"),
    ("3", "8"),
    ("5", "6"),
    ("12", "21"),
    ("4", "14"),
    ("2", "12"),
    ("13", "31"),
    ("23", "32"),
)


def _extract_dnp_jerseys(official_stats: dict | None, session_type: str) -> set[str]:
    """Identify players with 0 minutes and 0 across all box-score categories in official GameStats.csv."""
    if session_type != "game" or not isinstance(official_stats, dict):
        return set()
    dnp: set[str] = set()
    for row in official_stats.get("players", []):
        num = str(row.get("player_num", "")).lstrip("#").strip()
        if num and not _has_meaningful_box_stats(row):
            dnp.add(num)
    return dnp


def build_visual_roster_prompt(
    roster: list[RosterEntry],
    session_type: str,
    our_jersey_color: str = "",
    opponent_jersey_color: str = "",
    first_half_basket: str = "",
    dnp_jerseys: set[str] | None = None,
    has_visual_key: bool = False,
) -> str:
    label = "PRACTICE" if session_type == "practice" else "GAME"
    dnp_set = dnp_jerseys or set()
    lines: list[str] = []

    if our_jersey_color or opponent_jersey_color or first_half_basket:
        lines.append("UNIFORM & COURT ORIENTATION GROUNDING (CRITICAL FOR PLAYER ID):")
        if our_jersey_color:
            lines.append(f"- OUR TEAM UNIFORM: {our_jersey_color.upper()} jerseys. ONLY grade players wearing {our_jersey_color.upper()}.")
        if opponent_jersey_color:
            lines.append(
                f"- OPPONENT UNIFORM: {opponent_jersey_color.upper()} jerseys. NEVER attribute an opponent player's jersey number to our roster!"
            )
        if first_half_basket:
            lines.append(f"- 1ST HALF ATTACK BASKET: Our team attacks the {first_half_basket.upper()} basket in the 1st half (switches in 2nd half).")

    if has_visual_key:
        lines.append(
            "ROSTER VISUAL KEY IMAGE ATTACHED: Use the attached labeled player portrait grid to match faces, hair, "
            "height/build, sleeves, and shoes whenever jersey numbers are angled away from the Hudl camera."
        )

    lines.append(f"ACTIVE {label} ROSTER (Map visible jersey numbers strictly to these players):")
    active_roster = [p for p in roster if p.jersey.lstrip("#").strip() not in dnp_set]
    dnp_roster = [p for p in roster if p.jersey.lstrip("#").strip() in dnp_set]

    for p in active_roster:
        extra = f" | {p.position}" if p.position else ""
        notes = f" | Visual cues: {p.visual_notes}" if p.visual_notes else ""
        lines.append(f"- #{p.jersey}: {p.full_name} (player_id={p.player_id}){extra}{notes}")

    if dnp_roster:
        dnp_list = ", ".join(f"#{p.jersey} {p.full_name}" for p in dnp_roster)
        lines.append(f"DO NOT ATTRIBUTE (Official box score confirms DNP / 0 MIN in this game): {dnp_list}")

    lines.append(
        "EVIDENCE-REQUIRED ATTRIBUTION RULE: For every player sighting, populate jersey_color_seen AND visual_cue_seen "
        "(e.g., shoe color, arm sleeve, height, hair). Only set confidence='high' when jersey number + uniform color are clearly readable. "
        "If occluded on the far sideline, set confidence='low' and do NOT guess a player name."
    )
    return "\n".join(lines)


def _has_lookalike_collision(jersey: str, active_jerseys: set[str]) -> bool:
    for a, b in OCR_LOOKALIKE_PAIRS:
        if jersey == a and b in active_jerseys:
            return True
        if jersey == b and a in active_jerseys:
            return True
    return False


def coordinate_and_verify_events(
    raw_events: list[ObservedEventSchema],
    roster: list[RosterEntry],
    our_jersey_color: str = "",
    opponent_jersey_color: str = "",
    dnp_jerseys: set[str] | None = None,
) -> list[ObservedEventSchema]:
    """Stage 2 Film Coordinator: deduplicate overlap windows & enforce Jersey + Color + DNP + Lookalike Confidence Gate."""
    by_jersey = {p.jersey.lstrip("#").strip(): p for p in roster}
    by_id = {p.player_id: p for p in roster}
    dnp_set = dnp_jerseys or set()
    active_jerseys = set(by_jersey.keys()) - dnp_set
    opp_color_low = opponent_jersey_color.strip().lower()
    our_color_low = our_jersey_color.strip().lower()

    gated: list[ObservedEventSchema] = []
    for ev in raw_events:
        try:
            start_s = parse_timestamp_to_seconds(ev.start_ts) if ev.start_sec <= 0 else ev.start_sec
            end_s = parse_timestamp_to_seconds(ev.end_ts) if ev.end_sec <= 0 else ev.end_sec
        except ValueError:
            start_s, end_s = ev.start_sec, ev.end_sec

        verified_sightings: list[PlayerSighting] = []
        for s in ev.players_involved:
            cleaned_jersey = s.jersey_seen.lstrip("#").strip()
            seen_color = (s.jersey_color_seen or "").strip().lower()
            seen_cue = (s.visual_cue_seen or "").strip()

            # Uniform Color Gate: reject explicit opponent jersey color sightings
            color_is_opponent = bool(
                opp_color_low
                and seen_color
                and opp_color_low in seen_color
                and (not our_color_low or our_color_low not in seen_color)
            )

            matched: RosterEntry | None = None
            if not color_is_opponent:
                if s.player_id and s.player_id in by_id:
                    matched = by_id[s.player_id]
                elif cleaned_jersey in by_jersey:
                    matched = by_jersey[cleaned_jersey]

            is_dnp = matched is not None and matched.jersey.lstrip("#").strip() in dnp_set
            # OCR Lookalike Gate: if medium confidence & lookalike exists on roster with no visual tie-breaker cue, downgrade
            is_ambiguous_lookalike = (
                matched is not None
                and s.confidence == "medium"
                and not seen_cue
                and _has_lookalike_collision(matched.jersey.lstrip("#").strip(), active_jerseys)
            )

            if matched is None or s.confidence == "low" or color_is_opponent or is_dnp or is_ambiguous_lookalike:
                verified_sightings.append(
                    PlayerSighting(
                        player_id="",
                        player_name="Team / Unconfirmed Player",
                        jersey_seen=cleaned_jersey,
                        jersey_color_seen=s.jersey_color_seen,
                        visual_cue_seen=s.visual_cue_seen,
                        confidence="low",
                    )
                )
            else:
                verified_sightings.append(
                    PlayerSighting(
                        player_id=matched.player_id,
                        player_name=matched.full_name,
                        jersey_seen=matched.jersey,
                        jersey_color_seen=s.jersey_color_seen,
                        visual_cue_seen=s.visual_cue_seen,
                        confidence=s.confidence,
                    )
                )

        ev_copy = ev.model_copy(
            update={
                "start_sec": start_s,
                "end_sec": max(start_s, end_s),
                "start_ts": format_seconds_to_ts(start_s),
                "end_ts": format_seconds_to_ts(max(start_s, end_s)),
                "players_involved": verified_sightings,
            }
        )
        gated.append(ev_copy)

    # Sort chronologically and deduplicate events inside overlap windows
    gated.sort(key=lambda e: (e.segment_id, e.start_sec))
    deduped: list[ObservedEventSchema] = []
    for ev in gated:
        if deduped:
            prev = deduped[-1]
            same_seg = prev.segment_id == ev.segment_id
            near_time = abs(ev.start_sec - prev.start_sec) <= 5.0
            same_outcome = prev.outcome == ev.outcome and prev.category.lower() == ev.category.lower()
            prev_words = set(prev.observation.lower().split())
            curr_words = set(ev.observation.lower().split())
            overlap_ratio = len(prev_words & curr_words) / max(1, len(prev_words | curr_words))
            if same_seg and near_time and (same_outcome or overlap_ratio >= 0.45):
                continue
        deduped.append(ev)

    return deduped


def group_overlapping_windows(windows: list[VideoWindow]) -> list[list[VideoWindow]]:
    """Group windows sharing the exact same (start_sec, end_sec, court_zone) so dual-focus drills watch video ONCE."""
    groups: dict[tuple[int, int, str], list[VideoWindow]] = {}
    ordered_keys: list[tuple[int, int, str]] = []
    for win in windows:
        key = (int(round(win.start_sec)), int(round(win.end_sec)), win.court_zone)
        if key not in groups:
            groups[key] = []
            ordered_keys.append(key)
        groups[key].append(win)
    return [groups[k] for k in ordered_keys]


class BasketballFilmSwarm:
    """Orchestrates Stages 0–4 for both Game and Practice (including Scrimmage) sessions."""

    def __init__(
        self,
        gemini: GeminiClient | None = None,
        perception: PerceptionPipeline | None = None,
    ) -> None:
        self.gemini = gemini or GeminiClient()
        self.perception = perception or Tier1FFmpegVLMPipeline()

    async def _run_coarse_activity_scan(
        self,
        remote_uri: str,
        session_type: str,
        total_duration_sec: float,
    ) -> CoarseActivityScanOutput | None:
        """Pass 0: Cheap gemini-3.5-flash-lite AGENTIC scan to skip halftime, timeouts, and water breaks."""
        prompt = f"""
You are scanning a raw {session_type.upper()} basketball film ({format_seconds_to_ts(total_duration_sec)} total) to locate ACTIVE BASKETBALL PLAY intervals so we do not waste compute analyzing dead time.

TASK:
Identify contiguous [start_ts, end_ts] intervals of active basketball play (live possessions, drills, scrimmages).
SKIP long dead time (>= 45 seconds): halftime, timeouts, water breaks, bench huddles, coach whiteboard talks, pre-game warmups, and post-game handshakes.

Return strict JSON matching CoarseActivityScanOutput with active_intervals (MM:SS) and skipped_dead_time_summary.
""".strip()
        try:
            return await self.gemini.analyze_remote_video(
                file_uri=remote_uri,
                prompt=prompt,
                response_schema=CoarseActivityScanOutput,
                model=settings.gemini_lite_model,
                label="pass0-dead-time-scan",
                media_processing="AGENTIC",
                thinking_level="LOW",
            )
        except Exception:
            return None

    async def run(
        self,
        session_type: str,
        title: str,
        roster: list[RosterEntry],
        segments: list[dict],
        video_path: Path | None,
        work_dir: Path,
        official_stats: dict | None = None,
        drill_library_names: list[str] | None = None,
        playbook_context: str = "",
        report_style: str = "clipboard",
        our_jersey_color: str = "",
        opponent_jersey_color: str = "",
        first_half_basket: str = "",
        gcs_uri: str = "",
        video_duration_sec: float = 0.0,
        cached_remote_file: tuple[str, str] | None = None,
        cached_verified_events: list[ObservedEventSchema] | None = None,
        on_remote_file_uploaded: Callable[[str, str], None] | None = None,
        on_stage2_verified: Callable[[list[ObservedEventSchema]], None] | None = None,
        deferred_retry_cooldown_sec: float = 20.0,
        on_progress: ProgressCallback | None = None,
    ) -> SwarmResult:
        import logging
        from app.services.gemini_client import _is_retryable_gemini_error

        logger = logging.getLogger(__name__)

        def report(stage: str, pct: int, msg: str) -> None:
            if on_progress:
                on_progress(stage, pct, msg)

        has_local_video = video_path is not None and video_path.exists()
        has_gcs_video = bool(gcs_uri and gcs_uri.startswith("gs://"))
        is_vertex = bool(getattr(self.gemini, "is_vertex_ai", False))
        use_gcs_direct = has_gcs_video and is_vertex
        use_live = self.gemini.is_live and (has_local_video or use_gcs_direct)
        mode = "live" if use_live else "demo"

        # Stage 0 — Deterministic Media & Context Prep
        report("slicing", 12, "Preparing video windows and resolving active roster jersey map...")

        def _on_slice_progress(done: int, total: int, msg: str) -> None:
            pct = 12 + int((done / max(1, total)) * 14)  # 12% -> 26%
            report("slicing", pct, msg)

        if use_gcs_direct:
            windows = await asyncio.to_thread(
                self.perception.prepare_windows,
                video_path if (use_live and has_local_video) else None,
                segments,
                session_type,
                work_dir,
                _on_slice_progress,
                remote_gcs_uri=gcs_uri,
                total_duration_hint=video_duration_sec,
            )
        else:
            windows = await asyncio.to_thread(
                self.perception.prepare_windows,
                video_path if (use_live and has_local_video) else None,
                segments,
                session_type,
                work_dir,
                _on_slice_progress,
            )

        if not use_live:
            return await self._run_demo_mode(
                session_type=session_type,
                title=title,
                roster=roster,
                segments=segments,
                windows=windows,
                official_stats=official_stats,
                drill_library_names=drill_library_names or [],
                report=report,
            )

        dnp_jerseys = _extract_dnp_jerseys(official_stats, session_type)
        shared_remote_name = gcs_uri if use_gcs_direct else (cached_remote_file[0] if cached_remote_file else "")
        shared_remote_uri = gcs_uri if use_gcs_direct else (cached_remote_file[1] if cached_remote_file else "")

        # Resume directly at Stage 3 if Stage 2 already checkpointed verified events on an interrupted run!
        if cached_verified_events:
            verified_events = list(cached_verified_events)
            report(
                "grading",
                58,
                f"Resuming from Stage 2 checkpoint ({len(verified_events)} verified events; skipping video re-watch)...",
            )
        else:
            # Compose optional 1-image Roster Visual Key PNG (~258 tokens) if any active player has a reference photo
            visual_key_png = await asyncio.to_thread(
                compose_roster_visual_key,
                [
                    {
                        "full_name": p.full_name,
                        "jersey": p.jersey,
                        "position": p.position,
                        "visual_notes": p.visual_notes,
                        "photo_path": p.photo_path,
                    }
                    for p in roster
                    if p.jersey.lstrip("#").strip() not in dnp_jerseys
                ],
                session_type,
                our_jersey_color,
            )

            roster_prompt = build_visual_roster_prompt(
                roster=roster,
                session_type=session_type,
                our_jersey_color=our_jersey_color,
                opponent_jersey_color=opponent_jersey_color,
                first_half_basket=first_half_basket,
                dnp_jerseys=dnp_jerseys,
                has_visual_key=bool(visual_key_png),
            )
            leads = (official_stats or {}).get("investigation_leads", [])

            # Stage 1 — Use native gs:// URI (Vertex AI) OR Upload Once / reuse 48h cached Gemini File URI + Optional Pass 0 Dead-Time Filter
            needs_shared_upload = any(w.use_remote_offset for w in windows)
            if needs_shared_upload:
                if use_gcs_direct and shared_remote_uri:
                    report("watching", 27, "Reading Hudl film natively from Google Cloud Storage (Vertex AI — zero upload wait)...")
                elif shared_remote_uri:
                    file_label = video_path.name if video_path is not None else "session video"
                    report("watching", 27, f"Reusing cached Gemini upload for {file_label} (instant start)...")
                elif video_path is not None and video_path.exists():
                    report(
                        "watching",
                        26,
                        f"Uploading {video_path.name} once to {'GCS' if is_vertex else 'Gemini Files API'} for zero-CPU offset analysis...",
                    )
                    shared_remote_name, shared_remote_uri = await self.gemini.upload_video_file(video_path)
                    # Persist uploaded URI immediately so retries NEVER have to re-upload the MP4!
                    if on_remote_file_uploaded and shared_remote_uri:
                        on_remote_file_uploaded(shared_remote_name, shared_remote_uri)

                # Pass 0: On long unsegmented full-court film (> 10 min), skip halftime/timeouts via gemini-3.5-flash-lite AGENTIC
                total_span_sec = max((w.end_sec for w in windows), default=0.0)
                if (
                    settings.enable_dead_time_filter
                    and not segments
                    and total_span_sec >= 600.0
                    and shared_remote_uri
                ):
                    report(
                        "watching",
                        28,
                        f"Pass 0: Scanning with {settings.gemini_lite_model} (Agentic) to skip dead time & breaks...",
                    )
                    scan = await self._run_coarse_activity_scan(shared_remote_uri, session_type, total_span_sec)
                    if scan and scan.active_intervals:
                        filtered_windows = build_windows_from_active_intervals(
                            intervals=[i.model_dump() for i in scan.active_intervals],
                            session_type=session_type,
                            total_duration_sec=total_span_sec,
                            source_video=video_path if has_local_video else None,
                            base_segment={
                                "id": "full-game",
                                "drill_name": title,
                                "segment_type": "game_quarter" if session_type == "game" else "scrimmage",
                                "prompt": "",
                            },
                        )
                        if filtered_windows and len(filtered_windows) < len(windows):
                            windows = filtered_windows

            # Deduplicate identical (start_sec, end_sec, court_zone) windows (e.g., 2 drills on same clip -> 1 Watcher call!)
            window_groups = group_overlapping_windows(windows)
            total_groups = len(window_groups)
            groups_done = 0
            dedupe_note = f" (merged from {len(windows)} overlapping slots)" if len(window_groups) < len(windows) else ""
            report(
                "watching",
                30,
                f"Stage 1: Running {total_groups} {settings.gemini_flash_model} watcher(s){dedupe_note}...",
            )
            sem = asyncio.Semaphore(settings.max_parallel_watchers)

            async def _execute_group_call(
                group: list[VideoWindow],
                force_resolution: str | None = None,
            ) -> list[ObservedEventSchema]:
                primary = group[0]
                if len(group) == 1:
                    prompt = self._build_watcher_prompt(primary, session_type, roster_prompt, leads, playbook_context)
                else:
                    prompt = self._build_multi_segment_watcher_prompt(group, session_type, roster_prompt, leads, playbook_context)

                # Adaptive resolution: half-court cropped clips zoom 1.72x closer -> MEDIUM resolution saves ~45% tokens
                win_resolution = force_resolution or (
                    settings.gemini_half_court_resolution
                    if primary.court_zone in ("left_half", "right_half")
                    else settings.gemini_video_resolution
                )

                if primary.use_remote_offset and shared_remote_uri:
                    out = await self.gemini.analyze_remote_video(
                        file_uri=shared_remote_uri,
                        prompt=prompt,
                        response_schema=WatcherWindowOutput,
                        model=settings.gemini_flash_model,
                        label=f"offset:{primary.segment_name}:{int(primary.start_sec)}-{int(primary.end_sec)}s",
                        fps=settings.gemini_video_fps,
                        start_sec=primary.start_sec,
                        end_sec=primary.end_sec,
                        media_resolution=win_resolution,
                        thinking_level=settings.gemini_watcher_thinking,
                        reference_image_bytes=visual_key_png,
                    )
                else:
                    out = await self.gemini.analyze_video_window(
                        video_path=primary.clip_path,
                        prompt=prompt,
                        response_schema=WatcherWindowOutput,
                        model=settings.gemini_flash_model,
                        fps=settings.gemini_video_fps,
                        media_resolution=win_resolution,
                        thinking_level=settings.gemini_watcher_thinking,
                        reference_image_bytes=visual_key_png,
                    )

                seg_by_id = {w.segment_id: w for w in group}
                adjusted: list[ObservedEventSchema] = []
                for ev in out.events:
                    target_win = seg_by_id.get(ev.segment_id, primary) if len(group) > 1 else primary
                    local_start = parse_timestamp_to_seconds(ev.start_ts)
                    local_end = parse_timestamp_to_seconds(ev.end_ts)
                    abs_start = target_win.start_sec + local_start if local_start < (target_win.end_sec - target_win.start_sec + 5) else local_start
                    abs_end = target_win.start_sec + local_end if local_end < (target_win.end_sec - target_win.start_sec + 5) else local_end
                    adjusted.append(
                        ev.model_copy(
                            update={
                                "segment_id": target_win.segment_id,
                                "segment_name": target_win.segment_name,
                                "start_sec": abs_start,
                                "end_sec": max(abs_start, abs_end),
                                "start_ts": format_seconds_to_ts(abs_start),
                                "end_ts": format_seconds_to_ts(max(abs_start, abs_end)),
                            }
                        )
                    )
                return adjusted

            deferred_groups: list[tuple[list[VideoWindow], Exception]] = []

            async def _watch_group(group_idx: int, group: list[VideoWindow]) -> list[ObservedEventSchema]:
                nonlocal groups_done
                # Gentle launch stagger prevents simultaneous burst spikes on Gemini's video serving pool
                if group_idx > 0 and settings.watcher_launch_stagger_sec > 0 and deferred_retry_cooldown_sec > 0:
                    await asyncio.sleep(min(settings.watcher_launch_stagger_sec * min(group_idx, 2), 4.0))
                async with sem:
                    try:
                        adjusted = await _execute_group_call(group)
                    except Exception as exc:
                        if _is_retryable_gemini_error(exc):
                            logger.warning(
                                "Stage 1 window %d (%s) hit transient error after inline fallbacks (%s); deferring for end-of-stage cooldown retry",
                                group_idx,
                                group[0].segment_name,
                                exc,
                            )
                            deferred_groups.append((group, exc))
                            return []
                        raise
                    groups_done += 1
                    pct = 30 + int((groups_done / max(1, total_groups)) * 22)  # 30% -> 52%
                    label_names = " + ".join(w.segment_name for w in group)
                    report(
                        "watching",
                        pct,
                        f"Stage 1: Analyzed {groups_done}/{total_groups} video windows ({label_names})...",
                    )
                    return adjusted

            watcher_results = await asyncio.gather(
                *[_watch_group(idx, g) for idx, g in enumerate(window_groups)]
            )

            # End-of-stage cooldown retry for any windows deferred due to temporary 503 demand spikes
            permanently_failed: list[tuple[list[VideoWindow], Exception]] = []
            if deferred_groups:
                report(
                    "watching",
                    53,
                    f"Stage 1: Cooling down {int(deferred_retry_cooldown_sec)}s before retrying {len(deferred_groups)} high-demand window(s)...",
                )
                if deferred_retry_cooldown_sec > 0:
                    await asyncio.sleep(deferred_retry_cooldown_sec)

                for group, _orig_exc in deferred_groups:
                    try:
                        # Retry sequentially at MEDIUM resolution so payload schedules smoothly
                        recovered = await _execute_group_call(group, force_resolution="MEDIUM")
                        watcher_results.append(recovered)
                        groups_done += 1
                        report(
                            "watching",
                            54,
                            f"Stage 1: Recovered deferred window ({groups_done}/{total_groups} complete)...",
                        )
                    except Exception as retry_exc:
                        logger.warning(
                            "Stage 1 deferred window (%s %s–%s) still failed after cooldown: %s",
                            group[0].segment_name,
                            format_seconds_to_ts(group[0].start_sec),
                            format_seconds_to_ts(group[0].end_sec),
                            retry_exc,
                        )
                        permanently_failed.append((group, retry_exc))

            # If > 25% of windows failed (or all windows failed on short runs), surface the error cleanly
            if permanently_failed:
                fail_ratio = len(permanently_failed) / max(1, total_groups)
                if total_groups < 4 or fail_ratio > 0.25:
                    raise permanently_failed[0][1]
                logger.warning(
                    "Proceeding with %d/%d completed Stage 1 windows (%d isolated window(s) skipped due to persistent 503)",
                    groups_done,
                    total_groups,
                    len(permanently_failed),
                )

            raw_events = [ev for group in watcher_results for ev in group]

            # Stage 2 — Film Coordinator (Dedupe & Jersey + Uniform Color + DNP + Lookalike Confidence Gate)
            report("verifying", 56, f"Stage 2: Film Coordinator verifying {len(raw_events)} observed events...")
            verified_events = coordinate_and_verify_events(
                raw_events,
                roster,
                our_jersey_color=our_jersey_color,
                opponent_jersey_color=opponent_jersey_color,
                dnp_jerseys=dnp_jerseys,
            )
            if on_stage2_verified:
                on_stage2_verified(verified_events)

        # Stage 3 — Parallel Specialist Graders (MEDIUM thinking + DNP fast-path + batched player scouting)
        scout_sem = asyncio.Semaphore(settings.max_parallel_scouts)

        seg_defs = segments or [
            {
                "id": "full-game",
                "drill_name": title,
                "segment_type": "game_quarter" if session_type == "game" else "scrimmage",
                "start_ts": "00:00",
                "end_ts": format_seconds_to_ts(windows[-1].end_sec if windows else 1800),
                "prompt": "",
            }
        ]

        stats_by_num = {
            str(r.get("player_num", "")).lstrip("#"): r
            for r in (official_stats or {}).get("players", [])
        }
        season_by_num = {
            str(r.get("player_num", "")).lstrip("#"): r
            for r in (official_stats or {}).get("season_averages", [])
        }

        # Partition roster into deterministic DNP/unverified players ($0/0ms) vs. active players to scout
        player_reports_by_id: dict[str, PlayerReportCardOutput] = {}
        active_player_bundles: list[dict] = []
        for player in roster:
            p_events = [
                e.model_dump()
                for e in verified_events
                if any(s.player_id == player.player_id for s in e.players_involved)
            ]
            p_box = stats_by_num.get(player.jersey)
            p_season = season_by_num.get(player.jersey)
            if len(p_events) < 2 and not _has_meaningful_box_stats(p_box):
                player_reports_by_id[player.player_id] = build_dnp_player_report(
                    player=player,
                    session_type=session_type,
                    box_score=p_box,
                    season_avg=p_season,
                )
            else:
                active_player_bundles.append(
                    {
                        "player": player,
                        "events": p_events,
                        "box_score": p_box,
                        "season_avg": p_season,
                    }
                )

        batch_size = max(1, settings.player_scout_batch_size)
        player_batches = [
            active_player_bundles[i : i + batch_size]
            for i in range(0, len(active_player_bundles), batch_size)
        ]

        total_units = len(seg_defs) + len(player_batches)
        units_done = 0
        dnp_skipped = len(roster) - len(active_player_bundles)
        skip_note = f" ({dnp_skipped} DNP/unverified instant N/A)" if dnp_skipped else ""
        report(
            "grading",
            60,
            f"Stage 3: Grading {len(seg_defs)} segments & {len(active_player_bundles)} active players in {len(player_batches)} batch(es){skip_note}...",
        )

        async def _grade_segment(seg: dict) -> SegmentGradeOutput:
            nonlocal units_done
            async with scout_sem:
                seg_events = [e.model_dump() for e in verified_events if e.segment_id == str(seg["id"])]
                prompt = self._build_segment_grader_prompt(
                    seg, seg_events, session_type, playbook_context, report_style=report_style
                )
                res = await self.gemini.generate_structured(
                    prompt,
                    SegmentGradeOutput,
                    settings.gemini_pro_model,
                    thinking_level=settings.gemini_stage3_thinking,
                )
                units_done += 1
                pct = 60 + int((units_done / max(1, total_units)) * 29)  # 60% -> 89%
                report("grading", pct, f"Stage 3: Completed {units_done}/{total_units} grading tasks ({seg['drill_name']})...")
                return res

        async def _grade_single_player(bundle: dict) -> PlayerReportCardOutput:
            player: RosterEntry = bundle["player"]
            prompt = self._build_player_scout_prompt(
                player=player,
                session_type=session_type,
                segments=seg_defs,
                player_events=bundle["events"],
                box_score=bundle["box_score"],
                season_avg=bundle["season_avg"],
                playbook_context=playbook_context,
                report_style=report_style,
            )
            return await self.gemini.generate_structured(
                prompt,
                PlayerReportCardOutput,
                settings.gemini_pro_model,
                thinking_level=settings.gemini_stage3_thinking,
            )

        async def _grade_player_batch(batch: list[dict]) -> list[PlayerReportCardOutput]:
            nonlocal units_done
            async with scout_sem:
                if len(batch) == 1:
                    cards = [await _grade_single_player(batch[0])]
                else:
                    prompt = self._build_batch_player_scout_prompt(
                        player_bundles=batch,
                        session_type=session_type,
                        segments=seg_defs,
                        playbook_context=playbook_context,
                        report_style=report_style,
                    )
                    batch_out = await self.gemini.generate_structured(
                        prompt,
                        BatchPlayerReportOutput,
                        settings.gemini_pro_model,
                        thinking_level=settings.gemini_stage3_thinking,
                    )
                    by_id = {c.player_id: c for c in batch_out.reports}
                    cards = []
                    for bundle in batch:
                        p: RosterEntry = bundle["player"]
                        card = by_id.get(p.player_id)
                        if card is None:
                            # Defensive fallback if model omitted a player from the batch
                            card = await _grade_single_player(bundle)
                        cards.append(card)
                units_done += 1
                pct = 60 + int((units_done / max(1, total_units)) * 29)
                jerseys = ", ".join(f"#{b['player'].jersey}" for b in batch)
                report("grading", pct, f"Stage 3: Completed {units_done}/{total_units} grading tasks (Players {jerseys})...")
                return cards

        segment_grades, batched_player_cards = await asyncio.gather(
            asyncio.gather(*[_grade_segment(s) for s in seg_defs]),
            asyncio.gather(*[_grade_player_batch(b) for b in player_batches]),
        )
        for group in batched_player_cards:
            for card in group:
                player_reports_by_id[card.player_id] = card

        # Preserve exact roster ordering
        player_reports = [player_reports_by_id[p.player_id] for p in roster if p.player_id in player_reports_by_id]

        # Stage 4 — Head Coach Synthesizer (HIGH thinking for final cross-player calibration & Team Summary)
        report("synthesizing", 91, "Stage 4: Head Coach Synthesizer calibrating grades & building Team Summary...")
        hc_prompt = self._build_head_coach_prompt(
            session_type=session_type,
            title=title,
            segment_grades=list(segment_grades),
            player_reports=list(player_reports),
            official_stats=official_stats,
            drill_library_names=drill_library_names or [],
            playbook_context=playbook_context,
            report_style=report_style,
        )
        team_summary = await self.gemini.generate_structured(
            hc_prompt,
            TeamSummaryOutput,
            settings.gemini_pro_model,
            thinking_level=settings.gemini_grader_thinking,
        )

        report("ready", 100, "Swarm analysis complete.")
        return SwarmResult(
            execution_mode=mode,
            verified_events=verified_events,
            segment_grades=list(segment_grades),
            player_reports=list(player_reports),
            team_summary=team_summary,
            gemini_file_name=shared_remote_name,
            gemini_file_uri=shared_remote_uri,
        )

    def _format_scrimmage_teams_block(self, scrimmage_teams: dict | None) -> str:
        if not isinstance(scrimmage_teams, dict):
            return ""
        dark = str(scrimmage_teams.get("dark") or "").strip()
        light = str(scrimmage_teams.get("light") or "").strip()
        if not dark and not light:
            return ""
        parts = ["SCRIMMAGE PENNY / JERSEY TEAMS:"]
        if dark:
            parts.append(f"- DARK jerseys/pennies: {dark}")
        if light:
            parts.append(f"- LIGHT/WHITE jerseys/pennies: {light}")
        return "\n" + "\n".join(parts) + "\n"

    def _build_watcher_prompt(
        self,
        win: VideoWindow,
        session_type: str,
        roster_prompt: str,
        leads: list[dict],
        playbook_context: str = "",
    ) -> str:
        is_game_like = session_type == "game" or win.segment_type == "scrimmage"
        mode_instruction = (
            "Analyze this basketball game/scrimmage window possession by possession. Focus on shot quality, "
            "defensive help rotations, box-outs, transition sprint-back, ball security, and vocal communication heard in audio."
            if is_game_like
            else (
                f"Analyze this practice drill window for '{win.segment_name}'. Strictly evaluate every rep against "
                f"the coach's grading prompt below, plus listen to audio for whistles, coach corrections, and player talk."
            )
        )
        lead_block = ""
        if leads and session_type == "game":
            lead_lines = [f"- #{l.get('player_num')} {l.get('player_name')}: {l.get('focus_area')} ({l.get('reason')})" for l in leads]
            lead_block = "\nOFFICIAL BOX-SCORE INVESTIGATION LEADS (look specifically for film showing WHY):\n" + "\n".join(lead_lines)
        playbook_block = f"\n{playbook_context}\n" if playbook_context else ""
        scrimmage_block = self._format_scrimmage_teams_block(win.scrimmage_teams)

        return f"""
You are a high-school varsity basketball film analyst watching a Hudl sideline video clip.
Clip window covers absolute video timestamps {format_seconds_to_ts(win.start_sec)} to {format_seconds_to_ts(win.end_sec)}.
Report event timestamps relative to the start of THIS clip (00:00 to {format_seconds_to_ts(win.end_sec - win.start_sec)}).

{mode_instruction}

COACH PROMPT / WHAT TO LOOK FOR:
{win.prompt or "Evaluate execution, defensive positioning, spacing, ball security, rebounding, and effort."}
{scrimmage_block}{playbook_block}
{roster_prompt}
{lead_block}

Return structured JSON matching WatcherWindowOutput. Populate jersey_color_seen, visual_cue_seen, and court_side for each event. Be honest and concise; do not invent plays that are not clearly visible.
""".strip()

    def _build_multi_segment_watcher_prompt(
        self,
        group: list[VideoWindow],
        session_type: str,
        roster_prompt: str,
        leads: list[dict],
        playbook_context: str = "",
    ) -> str:
        """Single Watcher pass for 2+ drills sharing the exact same video window & court zone (cuts video tokens 50%+)."""
        primary = group[0]
        rubric_lines = []
        scrimmage_blocks: list[str] = []
        for idx, win in enumerate(group, start=1):
            rubric_lines.append(
                f"{idx}. segment_id='{win.segment_id}' | Drill: '{win.segment_name}' ({win.segment_type})\n"
                f"   Prompt: {win.prompt or 'Evaluate execution, positioning, spacing, and effort.'}"
            )
            sb = self._format_scrimmage_teams_block(win.scrimmage_teams)
            if sb and sb not in scrimmage_blocks:
                scrimmage_blocks.append(sb)
        playbook_block = f"\n{playbook_context}\n" if playbook_context else ""
        lead_block = ""
        if leads and session_type == "game":
            lead_lines = [f"- #{l.get('player_num')} {l.get('player_name')}: {l.get('focus_area')} ({l.get('reason')})" for l in leads]
            lead_block = "\nOFFICIAL BOX-SCORE INVESTIGATION LEADS:\n" + "\n".join(lead_lines)

        return f"""
You are a high-school varsity basketball film analyst watching a Hudl sideline video clip covering {format_seconds_to_ts(primary.start_sec)} to {format_seconds_to_ts(primary.end_sec)}.
Report event timestamps relative to the start of THIS clip (00:00 to {format_seconds_to_ts(primary.end_sec - primary.start_sec)}).

MULTI-DRILL FOCUS: The coach wants to evaluate {len(group)} overlapping rubrics on this SAME clip.
For every observed event you emit, set `segment_id` to the exact segment_id below that the event belongs to:
{chr(10).join(rubric_lines)}
{"".join(scrimmage_blocks)}{playbook_block}
{roster_prompt}
{lead_block}

Return structured JSON matching WatcherWindowOutput. Populate segment_id, jersey_color_seen, visual_cue_seen, and court_side for each event.
""".strip()

    def _build_segment_grader_prompt(
        self,
        seg: dict,
        seg_events: list[dict],
        session_type: str,
        playbook_context: str = "",
        report_style: str = "clipboard",
    ) -> str:
        playbook_block = f"\n{playbook_context}\n" if playbook_context else ""
        return f"""
You are a Basketball Segment Grader Agent evaluating '{seg['drill_name']}' ({seg['start_ts']} - {seg['end_ts']}, type={seg.get('segment_type', 'drill')}, session={session_type}).
Coach's rubric prompt: {seg.get('prompt') or 'Standard varsity execution, defense, spacing, and effort.'}
{playbook_block}
{CALIBRATED_RUBRIC_PROMPT}

{_style_prompt(report_style)}

VERIFIED FILM EVENTS FOR THIS SEGMENT:
{json.dumps(seg_events, separators=(",", ":"))}

Return SegmentGradeOutput with segment_id='{seg['id']}', drill_name='{seg['drill_name']}', segment_type='{seg.get('segment_type', 'drill')}', time_range='{seg['start_ts']}–{seg['end_ts']}', calibrated team_grade (A+ through F), estimated success_rate_pct (for drills, or -1 if N/A), crisp summary, timestamped strengths, timestamped weak_points, and concrete coaching_adjustments.
""".strip()

    def _build_player_scout_prompt(
        self,
        player: RosterEntry,
        session_type: str,
        segments: list[dict],
        player_events: list[dict],
        box_score: dict | None,
        season_avg: dict | None,
        playbook_context: str = "",
        report_style: str = "clipboard",
    ) -> str:
        playbook_block = f"\n{playbook_context}\n" if playbook_context else ""
        seg_compact = [{'name': s['drill_name'], 'time': f"{s['start_ts']}-{s['end_ts']}", 'prompt': s.get('prompt', '')} for s in segments]
        return f"""
You are an Individual Basketball Player Scout Agent grading #{player.jersey} {player.full_name} (player_id={player.player_id}) for a {session_type.upper()} session.

{CALIBRATED_RUBRIC_PROMPT}

{_style_prompt(report_style)}
{playbook_block}
If verified film events for this player are fewer than 2 AND official stats show all zeros (possible DNP), set overall_grade='N/A' and visibility_confidence='insufficient'.

SESSION SEGMENTS & COACH PROMPTS:
{json.dumps(seg_compact, separators=(",", ":"))}

OFFICIAL BOX SCORE FOR THIS GAME (Ground Truth — do NOT contradict):
{json.dumps(box_score, separators=(",", ":")) if box_score else "N/A (Practice session — evaluate drill execution and habits rather than exact box score)."}

SEASON AVERAGES FOR COMPARISON:
{json.dumps(season_avg, separators=(",", ":")) if season_avg else "N/A"}

VERIFIED FILM TIMELINE FOR #{player.jersey} {player.full_name}:
{json.dumps(player_events, separators=(",", ":"))}

Return PlayerReportCardOutput with player_id='{player.player_id}', player_name='{player.full_name}', jersey_number='{player.jersey}', calibrated A-F overall_grade, category_grades, timestamped strengths & growth_areas, stat_summary, drill_breakdown, and one clear next_step_focus.
""".strip()

    def _build_batch_player_scout_prompt(
        self,
        player_bundles: list[dict],
        session_type: str,
        segments: list[dict],
        playbook_context: str = "",
        report_style: str = "clipboard",
    ) -> str:
        """Grade a small cohort (e.g. 4 players) in one call for 60%+ faster Stage 3 and better side-by-side calibration."""
        playbook_block = f"\n{playbook_context}\n" if playbook_context else ""
        seg_compact = [{'name': s['drill_name'], 'time': f"{s['start_ts']}-{s['end_ts']}", 'prompt': s.get('prompt', '')} for s in segments]
        players_payload = [
            {
                "player_id": b["player"].player_id,
                "player_name": b["player"].full_name,
                "jersey_number": b["player"].jersey,
                "position": b["player"].position,
                "box_score": b["box_score"] or "N/A (Practice)",
                "season_avg": b["season_avg"] or "N/A",
                "verified_events": b["events"],
            }
            for b in player_bundles
        ]
        return f"""
You are a Varsity Basketball Player Scout Panel grading {len(player_bundles)} players side-by-side for a {session_type.upper()} session.
Grading them together ensures consistent, fairly calibrated relative grades across the roster.

{CALIBRATED_RUBRIC_PROMPT}

{_style_prompt(report_style)}
{playbook_block}
SESSION SEGMENTS & COACH PROMPTS:
{json.dumps(seg_compact, separators=(",", ":"))}

PLAYERS TO GRADE (return EXACTLY one PlayerReportCardOutput per player, preserving exact player_id, player_name, and jersey_number):
{json.dumps(players_payload, separators=(",", ":"))}

Return BatchPlayerReportOutput with a `reports` array containing one crisp, evidence-backed PlayerReportCardOutput for every player listed above.
""".strip()

    def _build_head_coach_prompt(
        self,
        session_type: str,
        title: str,
        segment_grades: list[SegmentGradeOutput],
        player_reports: list[PlayerReportCardOutput],
        official_stats: dict | None,
        drill_library_names: list[str],
        playbook_context: str = "",
        report_style: str = "clipboard",
    ) -> str:
        playbook_block = f"\n{playbook_context}\n" if playbook_context else ""
        team_stats = {k: v for k, v in (official_stats or {}).items() if k not in ('players', 'season_averages')} if official_stats else "N/A (Practice)"
        return f"""
You are the Head Coach Synthesizer Agent finalizing the '{title}' ({session_type.upper()}) Team Summary.

{CALIBRATED_RUBRIC_PROMPT}

{_style_prompt(report_style)}
{playbook_block}
TASK:
1. Perform a cross-player calibration check so the team grade and individual player grades are internally consistent.
2. Produce an executive summary, top 3 team strengths, top 3 priority weak points (all with exact timestamps), team statistical summary, compact roster grade rollup, and 3 concrete Next-Practice Recommendations referencing drills from the coach's Drill Library where relevant.
3. Preserve each segment's grade cleanly without repeating segment weak points verbatim in top_weak_points.

AVAILABLE DRILL LIBRARY:
{json.dumps(drill_library_names)}

OFFICIAL GAME TEAM STATS (if Game):
{json.dumps(team_stats, separators=(",", ":")) if isinstance(team_stats, dict) else team_stats}

SEGMENT GRADES:
{json.dumps([s.model_dump() for s in segment_grades], separators=(",", ":"))}

PLAYER REPORT CARDS:
{json.dumps([p.model_dump() for p in player_reports], separators=(",", ":"))}

Return TeamSummaryOutput.
""".strip()

    async def _run_demo_mode(
        self,
        session_type: str,
        title: str,
        roster: list[RosterEntry],
        segments: list[dict],
        windows: list[VideoWindow],
        official_stats: dict | None,
        drill_library_names: list[str],
        report: ProgressCallback,
    ) -> SwarmResult:
        """Deterministic high-fidelity simulation when GEMINI_API_KEY is unset or no MP4 is attached.

        Uses the user's real roster, real drill prompts, and real official GameStats.csv box scores
        so coaches can validate the entire workflow, UI, and Google Docs output immediately.
        """
        report("watching", 32, "Demo Mode (no Gemini API key / video): simulating Stage 1 Flash video+audio watchers...")
        await asyncio.sleep(0.25)

        seg_defs = segments or [
            {
                "id": "full-game",
                "drill_name": title,
                "segment_type": "game_quarter" if session_type == "game" else "scrimmage",
                "start_ts": "00:00",
                "end_ts": "32:00",
                "prompt": "Evaluate shot selection, defensive rotations, ball security, and rebounding effort.",
            }
        ]

        stats_by_num = {
            str(r.get("player_num", "")).lstrip("#"): r
            for r in (official_stats or {}).get("players", [])
        }
        season_by_num = {
            str(r.get("player_num", "")).lstrip("#"): r
            for r in (official_stats or {}).get("season_averages", [])
        }

        raw_events: list[ObservedEventSchema] = []
        for s_idx, seg in enumerate(seg_defs):
            start_s = parse_timestamp_to_seconds(seg["start_ts"])
            end_s = max(start_s + 120.0, parse_timestamp_to_seconds(seg["end_ts"]))
            span = end_s - start_s
            for p_idx, player in enumerate(roster):
                t1 = start_s + span * ((p_idx * 0.07 + 0.12) % 0.78)
                t2 = start_s + span * ((p_idx * 0.09 + 0.45) % 0.85)
                box = stats_by_num.get(player.jersey)

                if session_type == "game" and box:
                    # Anchor realistic coaching observations directly to the real GameStats.csv row
                    if box.get("points", 0) == 0 and box.get("fg_attempts", 0) == 0 and box.get("rebounds", 0) == 0 and box.get("turnovers", 0) == 0 and box.get("fouls", 0) == 0:
                        continue  # Possible DNP -> will test N/A grade rule!
                    if box.get("off_rebounds", 0) >= 2 or box.get("steals", 0) >= 2:
                        raw_events.append(
                            ObservedEventSchema(
                                segment_id=str(seg["id"]),
                                segment_name=seg["drill_name"],
                                start_ts=format_seconds_to_ts(t1),
                                end_ts=format_seconds_to_ts(t1 + 12),
                                outcome="success",
                                category="Hustle & Defense",
                                observation=f"#{player.jersey} {player.full_name} crashed the glass / jumped passing lane with high motor and immediate transition push.",
                                rubric_hits=["High motor", "Active hands"],
                                players_involved=[PlayerSighting(player_id=player.player_id, player_name=player.full_name, jersey_seen=player.jersey, confidence="high")],
                            )
                        )
                    if box.get("turnovers", 0) >= 2 or box.get("fouls", 0) >= 3:
                        raw_events.append(
                            ObservedEventSchema(
                                segment_id=str(seg["id"]),
                                segment_name=seg["drill_name"],
                                start_ts=format_seconds_to_ts(t2),
                                end_ts=format_seconds_to_ts(t2 + 14),
                                outcome="failure",
                                category="Decision-Making & Discipline",
                                observation=f"#{player.jersey} {player.full_name} picked up dribble early against pressure / reached late on recovery rotation.",
                                rubric_misses=["Ball security under pressure", "Disciplined closeout"],
                                players_involved=[PlayerSighting(player_id=player.player_id, player_name=player.full_name, jersey_seen=player.jersey, confidence="high")],
                            )
                        )
                    else:
                        raw_events.append(
                            ObservedEventSchema(
                                segment_id=str(seg["id"]),
                                segment_name=seg["drill_name"],
                                start_ts=format_seconds_to_ts(t1 + 20),
                                end_ts=format_seconds_to_ts(t1 + 32),
                                outcome="mixed",
                                category="Half-Court Execution",
                                observation=f"#{player.jersey} {player.full_name} maintained floor spacing on the weak side and made the simple swing pass.",
                                rubric_hits=["Floor spacing"],
                                players_involved=[PlayerSighting(player_id=player.player_id, player_name=player.full_name, jersey_seen=player.jersey, confidence="medium")],
                            )
                        )
                else:
                    # Practice drill / Scrimmage observations anchored to the coach's prompt
                    prompt_snippet = (seg.get("prompt") or "drill execution and communication").strip()
                    short_focus = prompt_snippet[:90].rstrip(".")
                    raw_events.append(
                        ObservedEventSchema(
                            segment_id=str(seg["id"]),
                            segment_name=seg["drill_name"],
                            start_ts=format_seconds_to_ts(t1),
                            end_ts=format_seconds_to_ts(t1 + 11),
                            outcome="success" if (p_idx + s_idx) % 3 != 0 else "mixed",
                            category=seg["drill_name"],
                            observation=f"#{player.jersey} {player.full_name} executed clean rep aligned with coach focus ({short_focus}); vocal on rotation.",
                            rubric_hits=["Followed coach cue", "Active communication"],
                            players_involved=[PlayerSighting(player_id=player.player_id, player_name=player.full_name, jersey_seen=player.jersey, confidence="high")],
                            audio_note="Clear defensive callout heard before pass.",
                        )
                    )
                    raw_events.append(
                        ObservedEventSchema(
                            segment_id=str(seg["id"]),
                            segment_name=seg["drill_name"],
                            start_ts=format_seconds_to_ts(t2),
                            end_ts=format_seconds_to_ts(t2 + 13),
                            outcome="failure" if (p_idx + s_idx) % 2 == 0 else "mixed",
                            category=seg["drill_name"],
                            observation=f"#{player.jersey} {player.full_name} late arriving on help-side / flat-footed on closeout during {seg['drill_name']}.",
                            rubric_misses=["Late rotation", "High-hand closeout"],
                            players_involved=[PlayerSighting(player_id=player.player_id, player_name=player.full_name, jersey_seen=player.jersey, confidence="high")],
                        )
                    )

        report("verifying", 58, "Stage 2: Running Film Coordinator (deduplication & jersey confidence gate)...")
        verified_events = coordinate_and_verify_events(raw_events, roster)

        report("grading", 76, "Stage 3: Grading segments and generating calibrated A–F player report cards...")
        await asyncio.sleep(0.2)

        segment_grades: list[SegmentGradeOutput] = []
        for idx, seg in enumerate(seg_defs):
            seg_evs = [e for e in verified_events if e.segment_id == str(seg["id"])]
            successes = sum(1 for e in seg_evs if e.outcome == "success")
            total = max(1, len(seg_evs))
            rate = int(round((successes / total) * 100))
            seg_grade: LetterGrade = "B+" if rate >= 68 else "B-" if rate >= 50 else "C+" if rate >= 35 else "C"
            segment_grades.append(
                SegmentGradeOutput(
                    segment_id=str(seg["id"]),
                    drill_name=seg["drill_name"],
                    segment_type=seg.get("segment_type", "drill"),
                    time_range=f"{seg['start_ts']}–{seg['end_ts']}",
                    team_grade=seg_grade,
                    estimated_reps=max(8, len(seg_evs) * 2),
                    success_rate_pct=rate if seg.get("segment_type") == "drill" else -1,
                    summary=(
                        f"Team showed strong stretches early in {seg['drill_name']} with disciplined intent, "
                        f"but execution slipped on late-window fatigue reps against coach criteria."
                    ),
                    strengths=[
                        TimestampedNote(
                            timestamp=e.start_ts,
                            note=e.observation,
                            segment=seg["drill_name"],
                            sentiment="positive",
                        )
                        for e in seg_evs
                        if e.outcome == "success"
                    ][:3],
                    weak_points=[
                        TimestampedNote(
                            timestamp=e.start_ts,
                            note=e.observation,
                            segment=seg["drill_name"],
                            sentiment="growth",
                        )
                        for e in seg_evs
                        if e.outcome == "failure"
                    ][:3],
                    coaching_adjustments=[
                        f"Demand loud early callouts before the ball crosses midline in {seg['drill_name']}.",
                        "Reset reps immediately when closeouts arrive upright or without a box-out seal.",
                    ],
                )
            )

        player_reports: list[PlayerReportCardOutput] = []
        for p_idx, player in enumerate(roster):
            p_evs = [e for e in verified_events if any(s.player_id == player.player_id for s in e.players_involved)]
            box = stats_by_num.get(player.jersey)
            season = season_by_num.get(player.jersey)

            if not p_evs and (not box or (box.get("points", 0) == 0 and box.get("fg_attempts", 0) == 0 and box.get("rebounds", 0) == 0)):
                player_reports.append(
                    PlayerReportCardOutput(
                        player_id=player.player_id,
                        player_name=player.full_name,
                        jersey_number=player.jersey,
                        overall_grade="N/A",
                        headline="Insufficient verified film reps / possible DNP.",
                        visibility_confidence="insufficient",
                        category_grades=[],
                        strengths=[],
                        growth_areas=[],
                        stat_summary=[],
                        next_step_focus="Verify playing time and capture live practice reps next session.",
                    )
                )
                continue

            grade = _compute_demo_player_grade(box, p_evs, p_idx)
            strengths = [
                TimestampedNote(timestamp=e.start_ts, note=e.observation, segment=e.segment_name, sentiment="positive")
                for e in p_evs
                if e.outcome in ("success", "mixed")
            ][:3]
            growth = [
                TimestampedNote(timestamp=e.start_ts, note=e.observation, segment=e.segment_name, sentiment="growth")
                for e in p_evs
                if e.outcome == "failure"
            ][:3]
            if not growth and p_evs:
                growth = [
                    TimestampedNote(
                        timestamp=p_evs[-1].start_ts,
                        note="Maintain consistent defensive stance and vocal talk through full possession.",
                        segment=p_evs[-1].segment_name,
                        sentiment="growth",
                    )
                ]

            stat_items: list[KeyValueMetric] = []
            if box:
                raw_stats = {
                    "PTS": str(box.get("points", 0)),
                    "FG": f"{box.get('fg_made', 0)}/{box.get('fg_attempts', 0)}",
                    "3PT": f"{box.get('threes_made', 0)}/{box.get('three_attempts', 0)}",
                    "FT": f"{box.get('ft_made', 0)}/{box.get('ft_attempts', 0)}",
                    "REB": f"{box.get('rebounds', 0)} ({box.get('off_rebounds', 0)} OREB)",
                    "AST": str(box.get("assists", 0)),
                    "STL": str(box.get("steals", 0)),
                    "BLK": str(box.get("blocks", 0)),
                    "TO": str(box.get("turnovers", 0)),
                    "PF": str(box.get("fouls", 0)),
                    "+/-": str(box.get("plus_minus", 0)),
                }
                if season:
                    raw_stats["Season Avg"] = f"{season.get('ppg', 0)} PPG / {season.get('rpg', 0)} RPG / {season.get('topg', 0)} TO"
                stat_items = [KeyValueMetric(label=k, value=v) for k, v in raw_stats.items()]
            else:
                stat_items = [
                    KeyValueMetric(label="Verified Reps Logged", value=str(len(p_evs))),
                    KeyValueMetric(label="Positive / Clean Reps", value=str(sum(1 for e in p_evs if e.outcome == "success"))),
                    KeyValueMetric(label="Breakdown Reps", value=str(sum(1 for e in p_evs if e.outcome == "failure"))),
                ]

            cat_grades = [
                CategoryGrade(
                    category="Execution & Coach Criteria" if session_type == "practice" else "Offensive Decision-Making",
                    grade=grade,
                    rationale="Anchored to verified reps and official stat line." if box else "Evaluated directly against coach drill prompts.",
                ),
                CategoryGrade(
                    category="Defensive Positioning & Discipline",
                    grade="C+" if (box and box.get("fouls", 0) >= 3) else "B",
                    rationale="Avoid reaching on recovery; maintain verticality and strong box-out contact.",
                ),
                CategoryGrade(
                    category="Effort, Motor & Communication",
                    grade="A-" if (box and (box.get("off_rebounds", 0) >= 3 or box.get("steals", 0) >= 2)) else "B+",
                    rationale="Consistent sprint effort and active engagement across segments.",
                ),
            ]

            headline = _build_demo_headline(player.full_name, box, session_type, grade)
            player_reports.append(
                PlayerReportCardOutput(
                    player_id=player.player_id,
                    player_name=player.full_name,
                    jersey_number=player.jersey,
                    overall_grade=grade,
                    headline=headline,
                    visibility_confidence="high",
                    category_grades=cat_grades,
                    strengths=strengths,
                    growth_areas=growth,
                    stat_summary=stat_items,
                    drill_breakdown=[
                        DrillBreakdownItem(
                            drill=s.drill_name,
                            time=s.time_range,
                            team_grade=s.team_grade,
                        )
                        for s in segment_grades
                    ],
                    next_step_focus=(
                        "Prioritize two-hand ball security and clean shot selection under pressure."
                        if (box and box.get("turnovers", 0) >= 3)
                        else "Arrive early to help-side spots with vocal calls and finish every possession with a box-out."
                    ),
                )
            )

        report("synthesizing", 92, "Stage 4: Head Coach Synthesizer calibrating team & player grades...")
        await asyncio.sleep(0.15)

        team_grade: LetterGrade = "C+" if session_type == "game" else (segment_grades[0].team_grade if segment_grades else "B-")
        if official_stats:
            team_stats_breakdown = [
                KeyValueMetric(label="Points", value=str(official_stats.get("team_points", 0))),
                KeyValueMetric(label="FG", value=str(official_stats.get("team_fg", "0/0"))),
                KeyValueMetric(label="3PT", value=str(official_stats.get("team_threes", "0/0"))),
                KeyValueMetric(label="FT", value=str(official_stats.get("team_ft", "0/0"))),
                KeyValueMetric(label="Rebounds", value=f"{official_stats.get('team_rebounds', 0)} ({official_stats.get('team_off_rebounds', 0)} OREB)"),
                KeyValueMetric(label="Assists", value=str(official_stats.get("team_assists", 0))),
                KeyValueMetric(label="Turnovers", value=str(official_stats.get("team_turnovers", 0))),
                KeyValueMetric(label="Steals / Blocks", value=f"{official_stats.get('team_steals', 0)} STL / {official_stats.get('team_blocks', 0)} BLK"),
                KeyValueMetric(label="Team Fouls", value=str(official_stats.get("team_fouls", 0))),
            ]
        else:
            valid_rates = [s.success_rate_pct for s in segment_grades if s.success_rate_pct >= 0]
            avg_rate = int(sum(valid_rates) / len(valid_rates)) if valid_rates else 60
            team_stats_breakdown = [
                KeyValueMetric(label="Segments Graded", value=str(len(segment_grades))),
                KeyValueMetric(label="Verified Events Logged", value=str(len(verified_events))),
                KeyValueMetric(label="Avg Drill Success Rate", value=f"{avg_rate}%"),
            ]

        rec_drills = drill_library_names[:3] or ["4-on-4 Shell Drill", "Full-Court Press Break", "Closeout & Box-Out Competition"]
        team_summary = TeamSummaryOutput(
            overall_team_grade=team_grade,
            executive_summary=(
                f"Film & stat synthesis for {title} ({session_type.upper()}). "
                + (
                    f"Team recorded {official_stats.get('team_points', 0)} pts ({official_stats.get('team_fg', '')} FG, "
                    f"{official_stats.get('team_turnovers', 0)} TO, {official_stats.get('team_off_rebounds', 0)} OREB). "
                    "Competitive glass effort created second-chance opportunities, while live-ball turnovers and foul trouble "
                    "limited half-court rhythm."
                    if official_stats
                    else f"Evaluated {len(segment_grades)} timestamped practice segments against coach criteria. "
                    "Initial reps showed strong energy and attention to detail, with late-segment fatigue exposing help-side rotation and closeout consistency."
                )
            ),
            segment_grades=segment_grades,
            team_stats_breakdown=team_stats_breakdown,
            top_strengths=[n for s in segment_grades for n in s.strengths][:3],
            top_weak_points=[n for s in segment_grades for n in s.weak_points][:3],
            roster_rollup=[
                RosterGradeRollup(
                    player_id=p.player_id,
                    player_name=p.player_name,
                    jersey_number=p.jersey_number,
                    overall_grade=p.overall_grade,
                    headline=p.headline,
                )
                for p in player_reports
            ],
            next_practice_plan=[
                f"Run {rec_drills[0]} (12 min): emphasize early help-side positioning and loud talk before the pass arrives.",
                f"Run {rec_drills[min(1, len(rec_drills)-1)]} (10 min): stress ball security vs. traps and eyes-up middle flashes.",
                f"Finish with {rec_drills[min(2, len(rec_drills)-1)]} (8 min): require physical box-out contact on every shot.",
            ],
            calibration_notes=(
                "Demo mode simulation calibrated against active roster & real GameStats.csv box scores. "
                "Add GEMINI_API_KEY in .env and attach a Hudl MP4 to run live native video+audio grading."
            ),
        )

        report("ready", 100, "Swarm analysis complete (Demo Mode).")
        return SwarmResult(
            execution_mode="demo",
            verified_events=verified_events,
            segment_grades=segment_grades,
            player_reports=player_reports,
            team_summary=team_summary,
        )


def _compute_demo_player_grade(box: dict | None, events: list[ObservedEventSchema], idx: int) -> LetterGrade:
    if box:
        score = 78
        score += min(12, box.get("points", 0) * 1.1)
        score += box.get("off_rebounds", 0) * 2.5 + box.get("steals", 0) * 3 + box.get("assists", 0) * 2.5 + box.get("blocks", 0) * 2
        score -= box.get("turnovers", 0) * 4.5 + max(0, box.get("fouls", 0) - 2) * 3.5
        if box.get("fg_attempts", 0) >= 6 and (box.get("fg_made", 0) / box["fg_attempts"]) <= 0.25:
            score -= 8
        if score >= 93:
            return "A"
        if score >= 89:
            return "A-"
        if score >= 85:
            return "B+"
        if score >= 81:
            return "B"
        if score >= 77:
            return "B-"
        if score >= 73:
            return "C+"
        if score >= 68:
            return "C"
        return "C-"
    ladder: list[LetterGrade] = ["B+", "B", "A-", "B-", "C+", "B"]
    return ladder[idx % len(ladder)]


def _build_demo_headline(name: str, box: dict | None, session_type: str, grade: str) -> str:
    if box:
        pts = box.get("points", 0)
        reb = box.get("rebounds", 0)
        to = box.get("turnovers", 0)
        pf = box.get("fouls", 0)
        if pts >= 10:
            return f"Attacked offensively ({pts} pts, {reb} reb); tighten shot discipline to elevate efficiency."
        if to >= 3:
            return f"Active effort ({pts} pts, {reb} reb), but {to} turnovers slowed possessions."
        if pf >= 4:
            return f"Physical presence ({pts} pts, {reb} reb); {pf} fouls limited defensive aggressiveness."
        return f"Steady minutes ({pts} pts, {reb} reb, {to} TO); continue sharpening defensive rotations."
    return f"Graded {grade} across practice segments; strong initial tempo with room to tighten late-rep discipline."
