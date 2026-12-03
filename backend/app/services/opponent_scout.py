"""Opponent Scout AI Pipeline: watches Hudl game film for both teams, charts exact stats, and identifies 3PT shooters."""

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
    OpponentScoutEvent,
    OpponentScoutReportOutput,
    OpponentScoutingBriefOutput,
    OpponentWatcherWindowOutput,
    TeamBoxStats,
    TeamSide,
    ThreePointShooterStat,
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


def coordinate_and_calculate_opponent_stats(
    raw_events: list[OpponentScoutEvent],
    team_a_name: str,
    team_b_name: str,
    team_a_color: str = "",
    team_b_color: str = "",
) -> tuple[list[OpponentScoutEvent], TeamBoxStats, TeamBoxStats]:
    """Stage 2 Deterministic Coordinator: deduplicate overlapping windows & compute exact two-team box stats + 3PT shooters."""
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
        # Scan recent events within 6 seconds (windows overlap by 8s)
        for idx in range(len(deduped) - 1, -1, -1):
            prev = deduped[idx]
            dt_sec = ev.timestamp_sec - prev.timestamp_sec
            if dt_sec > 6.0:
                break
            if prev.team != ev.team or prev.event_type != ev.event_type:
                continue

            # For two distinct jerseys clearly observed > 2.5s apart, keep both (e.g., quick putback or second shot)
            both_have_distinct_jerseys = (
                bool(prev.player_jersey)
                and bool(ev.player_jersey)
                and prev.player_jersey != ev.player_jersey
            )
            if both_have_distinct_jerseys and dt_sec > 2.5:
                continue

            # Merge into single canonical event, preferring readable jersey & higher confidence
            prev_rank = _CONF_RANK.get(prev.confidence, 1)
            curr_rank = _CONF_RANK.get(ev.confidence, 1)
            best_jersey = prev.player_jersey or ev.player_jersey
            if prev.player_jersey and ev.player_jersey and curr_rank > prev_rank:
                best_jersey = ev.player_jersey
            best_desc = ev.description if (curr_rank > prev_rank and ev.description) else (prev.description or ev.description)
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

    def _compute_team(team_key: TeamSide, team_name: str, jersey_color: str) -> TeamBoxStats:
        two_m = 0
        two_a = 0
        three_m = 0
        three_a = 0
        oreb = 0
        dreb = 0
        tov = 0
        stl = 0
        ast = 0

        # Track per-jersey 3PT shooting across all attempts so 3PT% is mathematically exact
        shooter_map: dict[str, dict] = {}
        unattr_3m = 0
        unattr_3a = 0

        for ev in deduped:
            if ev.team != team_key:
                continue
            et = ev.event_type
            if et == "two_pt_make":
                two_m += 1
                two_a += 1
            elif et == "two_pt_miss":
                two_a += 1
            elif et == "three_pt_make":
                three_m += 1
                three_a += 1
                if ev.player_jersey:
                    rec = shooter_map.setdefault(
                        ev.player_jersey,
                        {"made": 0, "att": 0, "made_ts": [], "miss_ts": []},
                    )
                    rec["made"] += 1
                    rec["att"] += 1
                    rec["made_ts"].append(ev.timestamp)
                else:
                    unattr_3m += 1
                    unattr_3a += 1
            elif et == "three_pt_miss":
                three_a += 1
                if ev.player_jersey:
                    rec = shooter_map.setdefault(
                        ev.player_jersey,
                        {"made": 0, "att": 0, "made_ts": [], "miss_ts": []},
                    )
                    rec["att"] += 1
                    rec["miss_ts"].append(ev.timestamp)
                else:
                    unattr_3a += 1
            elif et == "offensive_rebound":
                oreb += 1
            elif et == "defensive_rebound":
                dreb += 1
            elif et == "turnover":
                tov += 1
            elif et == "steal":
                stl += 1
            elif et == "assist":
                ast += 1

        # Identify every player on this team who scored at least 1 three-point shot and their 3PT%
        shooters: list[ThreePointShooterStat] = []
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
            total_rebounds=oreb + dreb,
            offensive_rebounds=oreb,
            defensive_rebounds=dreb,
            turnovers=tov,
            steals=stl,
            assists=ast,
            three_pt_shooters=shooters,
            unattributed_three_pt_made=unattr_3m,
            unattributed_three_pt_attempted=unattr_3a,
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
    """Watches full game film (Hudl Fan stream MP4 or GCS URI) and computes two-team scouting stats + 3PT shooters."""

    def __init__(self, gemini: GeminiClient | None = None) -> None:
        self.gemini = gemini or GeminiClient()

    def _build_watcher_prompt(
        self,
        window: VideoWindow,
        team_a_name: str,
        team_b_name: str,
        team_a_color: str,
        team_b_color: str,
    ) -> str:
        color_a = team_a_color.strip().upper() if team_a_color.strip() else "HOME / LIGHTER / FIRST-LISTED UNIFORM"
        color_b = team_b_color.strip().upper() if team_b_color.strip() else "AWAY / DARKER / SECOND-LISTED UNIFORM"
        span = f"{format_seconds_to_ts(window.start_sec)} – {format_seconds_to_ts(window.end_sec)}"

        return f"""
You are a meticulous varsity basketball film statistician charting live play-by-play statistics for BOTH teams in a game film window ({span}).

TEAMS & UNIFORM GROUNDING (CRITICAL — NEVER SWAP TEAMS):
- team_a = "{team_a_name}" | Uniform: {color_a}
- team_b = "{team_b_name}" | Uniform: {color_b}
- Populate team_a_observed_color and team_b_observed_color with the actual jersey colors you observe on court.
- For EVERY logged event, fill jersey_color_seen with the visible jersey color of the player involved.

STATISTICAL CHARTING RULES (LOG EVERY LIVE PLAY CHRONOLOGICALLY):
1. two_pt_make / two_pt_miss:
   - Log EVERY field goal attempt taken INSIDE the 3-point arc (layups, dunks, runners, floaters, paint finishes, mid-range jumpers).
   - DO NOT log free throws as two_pt_make or two_pt_miss.
2. three_pt_make / three_pt_miss (TOP PRIORITY FOR JERSEY NUMBER ID):
   - Log EVERY field goal attempt taken with BOTH feet behind the 3-point arc.
   - CRITICAL: Read the shooter's jersey number carefully for BOTH MADE and MISSED 3-point shots! Watch before release, on follow-through, and as the player runs back on defense to read front/back digits clearly.
   - Put digits only in player_jersey (e.g., "14", "0", "00"). Only leave player_jersey empty "" if genuinely unreadable.
3. offensive_rebound / defensive_rebound:
   - After every missed 2PT or 3PT field goal that stays live, log who secures the rebound:
     * offensive_rebound (same team that missed grabs the board)
     * defensive_rebound (defending team grabs the board)
   - Do not log dead-ball out-of-bounds resets as rebounds unless a player clearly controlled the rebound first.
4. turnover:
   - Attribute to the offensive team that loses possession without a shot (bad pass, travel, double dribble, offensive foul, stepping out of bounds, 5s/10s violation, or getting stripped/picked).
5. steal:
   - Attribute to the DEFENSIVE team when a defender actively intercepts a pass or strips the ball handler (a live-ball steal creates BOTH a 'turnover' for the offense AND a 'steal' for the defense).
6. assist:
   - Attribute to the scoring team whenever a pass directly leads to a made 2PT or 3PT field goal (catch-and-shoot, backdoor cut, interior feed, transition pass to layup).

TIMESTAMP RULE:
- Report event timestamps relative to the start of this video clip (MM:SS) or absolute game time (MM:SS); be consistent and accurate to the second.
- If this window contains only halftime, timeout, or dead time, return an empty events list.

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
    ) -> OpponentScoutingBriefOutput:
        sample_3pt = [
            e.model_dump()
            for e in events
            if e.event_type in ("three_pt_make", "three_pt_miss")
        ][:40]
        prompt = f"""
You are an elite varsity basketball advance scout writing a concise, actionable Opponent Scouting Brief for "{title}".

EXACT COMPUTED STATS (DO NOT ALTER ANY NUMBERS OR PERCENTAGES):
Team A ({team_a.team_name}):
{json.dumps(team_a.model_dump(), indent=2)}

Team B ({team_b.team_name}):
{json.dumps(team_b.model_dump(), indent=2)}

3PT SHOT LOG SAMPLE:
{json.dumps(sample_3pt, indent=2)}

INSTRUCTIONS:
- Write crisp, zero-fluff coach clipboard bullets.
- In perimeter_threat_notes, explicitly call out EVERY identified 3PT shooter by team name, jersey # (e.g., "#{team_a.three_pt_shooters[0].jersey_number}" if present), and exact 3PM/3PA (3PT%) from the JSON above.
- Highlight rebounding battles (total vs offensive boards), ball security (turnovers vs steals), and ball movement (assists).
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
            )
        else:
            windows = build_analysis_windows(segments=[], session_type="game", total_duration_sec=effective_duration)
            use_offset_mode = use_gcs_direct
            if not use_offset_mode and has_local_video and video_path is not None:
                size_mb = video_path.stat().st_size / (1024 * 1024)
                use_offset_mode = size_mb <= settings.gemini_direct_upload_max_mb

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

                # Pass 0 dead-time filter on long films (>= 10 min)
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
            else:
                # Fallback local FFmpeg window slicing if > 1.8 GB and AI Studio mode
                out_dir = (work_dir or Path("./data/storage/_tmp_scout")) / "slices"
                for idx, w in enumerate(windows):
                    pct = 26 + int((idx / max(1, len(windows))) * 8)
                    report("watching", pct, f"Slicing local window {idx + 1}/{len(windows)} via FFmpeg…")
                    await asyncio.to_thread(slice_window_with_ffmpeg, video_path, w, out_dir)

            total_windows = len(windows)
            windows_done = 0
            report("watching", 36, f"Stage 1: Charting {total_windows} film window(s) for both teams…")
            sem = asyncio.Semaphore(settings.max_parallel_watchers)
            deferred: list[tuple[VideoWindow, Exception]] = []

            async def _watch_one(win: VideoWindow, force_resolution: str | None = None) -> OpponentWatcherWindowOutput:
                prompt = self._build_watcher_prompt(win, team_a_name, team_b_name, team_a_color, team_b_color)
                win_res = force_resolution or settings.gemini_video_resolution
                if win.use_remote_offset and shared_remote_uri:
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
                assert win.clip_path is not None
                return await self.gemini.analyze_video_window(
                    video_path=win.clip_path,
                    prompt=prompt,
                    response_schema=OpponentWatcherWindowOutput,
                    model=settings.gemini_flash_model,
                    fps=settings.gemini_video_fps,
                    media_resolution=win_res,
                    thinking_level=settings.gemini_watcher_thinking,
                )

            def _adjust_window_events(win: VideoWindow, out: OpponentWatcherWindowOutput) -> list[OpponentScoutEvent]:
                nonlocal observed_color_a, observed_color_b
                if not observed_color_a and out.team_a_observed_color:
                    observed_color_a = out.team_a_observed_color.strip()
                if not observed_color_b and out.team_b_observed_color:
                    observed_color_b = out.team_b_observed_color.strip()
                adjusted: list[OpponentScoutEvent] = []
                win_len = max(1.0, win.end_sec - win.start_sec)
                for ev in out.events:
                    try:
                        local_s = parse_timestamp_to_seconds(ev.timestamp)
                    except ValueError:
                        local_s = ev.timestamp_sec or 0.0
                    # Convert clip-relative timestamp to absolute video timestamp when within window span
                    abs_s = (win.start_sec + local_s) if local_s <= (win_len + 5.0) else local_s
                    adjusted.append(
                        ev.model_copy(
                            update={
                                "timestamp_sec": abs_s,
                                "timestamp": format_seconds_to_ts(abs_s),
                            }
                        )
                    )
                return adjusted

            async def _run_window(idx: int, win: VideoWindow) -> list[OpponentScoutEvent]:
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
                            return []
                        raise
                    windows_done += 1
                    pct = 36 + int((windows_done / max(1, total_windows)) * 36)  # 36% -> 72%
                    report(
                        "watching",
                        pct,
                        f"Stage 1: Charted {windows_done}/{total_windows} film windows ({format_seconds_to_ts(win.start_sec)}–{format_seconds_to_ts(win.end_sec)})…",
                    )
                    return _adjust_window_events(win, out)

            results = await asyncio.gather(*[_run_window(i, w) for i, w in enumerate(windows)])

            # Cooldown retry for any windows deferred on 503 spikes
            permanently_failed: list[tuple[VideoWindow, Exception]] = []
            if deferred:
                report("watching", 73, f"Cooling down {int(deferred_retry_cooldown_sec)}s before retrying {len(deferred)} window(s)…")
                if deferred_retry_cooldown_sec > 0:
                    await asyncio.sleep(deferred_retry_cooldown_sec)
                for win, _orig in deferred:
                    try:
                        out = await _watch_one(win, force_resolution="MEDIUM")
                        results.append(_adjust_window_events(win, out))
                        windows_done += 1
                    except Exception as retry_exc:
                        permanently_failed.append((win, retry_exc))

            if permanently_failed:
                fail_ratio = len(permanently_failed) / max(1, total_windows)
                if total_windows < 4 or fail_ratio > 0.25:
                    raise permanently_failed[0][1]

            windows_analyzed = windows_done
            raw_events = [ev for group in results for ev in group]

            # Stage 2: Deterministic Coordinator & Exact Two-Team Stat Calculator
            report("aggregating", 78, f"Stage 2: Deduplicating & calculating two-team stats from {len(raw_events)} events…")
            verified_events, team_a_stats, team_b_stats = coordinate_and_calculate_opponent_stats(
                raw_events,
                team_a_name=team_a_name,
                team_b_name=team_b_name,
                team_a_color=observed_color_a,
                team_b_color=observed_color_b,
            )
            if on_stage2_verified:
                on_stage2_verified(verified_events)

        # Stage 3: Scouting Brief Synthesizer
        report("synthesizing", 88, "Stage 3: Synthesizing Opponent Scouting Brief & perimeter shooter notes…")
        brief = await self._synthesize_brief(title, team_a_stats, team_b_stats, verified_events)

        final_report = OpponentScoutReportOutput(
            team_a=team_a_stats,
            team_b=team_b_stats,
            scouting_brief=brief,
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
        report: ScoutProgressCallback,
    ) -> OpponentScoutResult:
        """Deterministic Demo Mode showcasing exact two-team stats & 3PT shooter identification."""
        report("watching", 38, "Demo Mode: Charting sample two-team possessions & 3PT shooters…")
        ca = team_a_color or "Blue"
        cb = team_b_color or "White"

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
            OpponentScoutEvent(timestamp="17:22", team="team_a", event_type="two_pt_make", player_jersey="3", jersey_color_seen=ca, confidence="high", description="#3 floater in the lane."),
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

        report("aggregating", 75, "Demo Mode: Computing exact two-team stats & 3PT shooter splits…")
        verified, team_a_stats, team_b_stats = coordinate_and_calculate_opponent_stats(
            demo_events,
            team_a_name=team_a_name,
            team_b_name=team_b_name,
            team_a_color=ca,
            team_b_color=cb,
        )

        threat_notes: list[str] = []
        for ts in (team_a_stats, team_b_stats):
            for sh in ts.three_pt_shooters:
                threat_notes.append(
                    f"{ts.team_name} #{sh.jersey_number}: {sh.three_pt_made}/{sh.three_pt_attempted} 3PT ({sh.three_pt_pct}%) — makes at {', '.join(sh.made_timestamps)}."
                )

        brief = OpponentScoutingBriefOutput(
            executive_summary=(
                f"Demo Scout for {title}: {team_a_name} shot {team_a_stats.two_pt_pct}% on 2s and "
                f"{team_a_stats.three_pt_pct}% from 3 with {team_a_stats.assists} assists; "
                f"{team_b_name} countered with {team_b_stats.two_pt_pct}% on 2s, {team_b_stats.three_pt_pct}% from 3, "
                f"and {team_b_stats.total_rebounds} total rebounds. Add GEMINI_API_KEY or Vertex AI to analyze live Hudl video."
            ),
            team_a_tendencies=[
                f"Efficient inside the arc ({team_a_stats.two_pt_made}/{team_a_stats.two_pt_attempted}, {team_a_stats.two_pt_pct}%) with {team_a_stats.assists} assisted baskets.",
                f"Generates perimeter looks via drive-and-kick ({team_a_stats.three_pt_made}/{team_a_stats.three_pt_attempted}, {team_a_stats.three_pt_pct}% 3PT).",
            ],
            team_b_tendencies=[
                f"Controls defensive glass ({team_b_stats.total_rebounds} total rebounds, {team_b_stats.offensive_rebounds} offensive).",
                f"Turns defense into transition 3s ({team_b_stats.steals} steal, {team_b_stats.assists} assists).",
            ],
            perimeter_threat_notes=threat_notes,
            game_plan_keys=[
                f"Hard high-hand closeouts on {team_a_name} #14 (3/4 3PT) and {team_b_name} #2 (2/3 3PT) — run both off the arc.",
                "Prioritize weak-side box-outs to eliminate second-chance putbacks.",
                "Protect cross-court skip passes against aggressive wing gap defenders.",
            ],
        )

        final_report = OpponentScoutReportOutput(
            team_a=team_a_stats,
            team_b=team_b_stats,
            scouting_brief=brief,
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
    """Export the two-team box score and per-team 3PT shooters into a clean CSV spreadsheet."""
    buf = io.StringIO()
    writer = csv.writer(buf)
    team_a = report.get("team_a") or {}
    team_b = report.get("team_b") or {}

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

    def _fmt_split(m: int, a: int, pct) -> str:
        p = f"{pct:.1f}%" if isinstance(pct, (int, float)) else "N/A"
        return f"{m}/{a} ({p})"

    lines: list[tuple[str, str]] = [
        (f"Opponent Scout Report — {title}\n", "HEADING_1"),
        (f"{team_name}  |  Game Date: {game_date or 'N/A'}\n", "SUBTITLE"),
    ]
    if hudl_url:
        lines.append((f"Source Film: {hudl_url}\n", "NORMAL_TEXT"))

    if brief.get("executive_summary"):
        lines.append(("SCOUTING SUMMARY\n", "HEADING_2"))
        lines.append((f"{brief['executive_summary']}\n", "NORMAL_TEXT"))

    lines.append(("TEAM STATS COMPARISON\n", "HEADING_2"))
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

    lines.append(("IDENTIFIED 3-POINT SHOOTERS (1+ MADE 3PT)\n", "HEADING_2"))
    for t in (team_a, team_b):
        lines.append((f"{t.get('team_name', 'Team')} 3PT Shooters\n", "HEADING_3"))
        shooters = t.get("three_pt_shooters") or []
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

    if brief.get("perimeter_threat_notes"):
        lines.append(("PERIMETER THREAT NOTES\n", "HEADING_2"))
        for note in brief["perimeter_threat_notes"]:
            lines.append((f"• {note}\n", "NORMAL_TEXT"))

    if brief.get("game_plan_keys"):
        lines.append(("GAME PLAN KEYS\n", "HEADING_2"))
        for idx, key in enumerate(brief["game_plan_keys"], start=1):
            lines.append((f"{idx}. {key}\n", "NORMAL_TEXT"))

    return _compile_docs_requests(lines)
