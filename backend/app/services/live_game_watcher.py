"""Live Game Watcher state machine & two-tier Gemini agent pipeline.

Watches a live broadcast stream (Hudl Fan Live, Hudl Schedule, YouTube Live, HLS) or VOD (YouTube/Hudl)
chunk-by-chunk, detects Tip-Off, strictly ignores Pre-Game & Halftime warmups/shootaround, tracks full
Play-by-Play + Box Score stats for Our Team (individual roster) and Opponent (team-level), detects End of Game,
generates exact-format <StreamTitle>-Box-<Date>.xlsx & <StreamTitle>-PbP-<Date>.xlsx files, and uploads them
directly to My Drive -> Basketball -> Game Statistics.
"""

from __future__ import annotations

import asyncio
import datetime as dt
import logging
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from app.config import settings
from app.schemas import LiveChunkStatOutput, LivePbPEvent, LiveStateCheckOutput
from app.services.gemini_client import GeminiClient
from app.services.google_workspace import GoogleWorkspacePublisher
from app.services.live_game_xlsx import (
    build_live_game_box_score,
    build_live_game_xlsx_filenames,
    format_local_datetime,
    format_local_time_hm,
    format_player_label,
    format_sec_to_mmss,
    generate_live_game_xlsx_files,
)
from app.services.live_stream_capture import (
    CapturedChunk,
    LiveStreamSegmenter,
    download_vod_video,
    inspect_live_stream_url,
    slice_vod_chunk,
)
from app.services.media_prep import probe_video_metadata
from app.services.pricing import (
    ESTIMATE_LIVE_TIER_A_OUTPUT_TOKENS,
    ESTIMATE_LIVE_TIER_A_PROMPT_TOKENS,
    ESTIMATE_LIVE_TIER_B_OUTPUT_TOKENS,
    ESTIMATE_LIVE_TIER_B_PROMPT_TOKENS,
    estimate_video_call_usd,
)
from app.services.opponent_scout_profiles import normalize_jersey_number

logger = logging.getLogger(__name__)

LIVE_PHASES = {"LIVE_Q1", "LIVE_Q2", "LIVE_Q3", "LIVE_Q4", "LIVE_OT"}
BREAK_OR_WARMUP_PHASES = {"WAITING_FOR_STREAM", "PRE_GAME_WARMUP", "BREAK_Q1_Q2", "HALFTIME", "BREAK_Q3_Q4", "BREAK_OT"}


def _period_to_live_phase(period: int) -> str:
    if period <= 1:
        return "LIVE_Q1"
    if period == 2:
        return "LIVE_Q2"
    if period == 3:
        return "LIVE_Q3"
    if period == 4:
        return "LIVE_Q4"
    return "LIVE_OT"


def _parse_scoreboard_clock_remaining(raw: str, quarter_len_sec: int) -> int | None:
    """Parse an on-screen countdown clock like '7:42' or '0:15' into remaining seconds."""
    text = (raw or "").strip()
    m = re.match(r"^(\d{1,2}):(\d{2})(?:\.\d+)?$", text)
    if not m:
        return None
    mins, secs = int(m.group(1)), int(m.group(2))
    total = mins * 60 + secs
    if total > quarter_len_sec + 120:
        # Likely pre-game or halftime countdown (e.g. 15:00 or 10:00)
        return None
    return min(quarter_len_sec, total)


def _compute_elapsed_game_time(
    clock_remaining_raw: str,
    quarter_len_sec: int,
    fallback_elapsed_sec: int,
) -> str:
    rem = _parse_scoreboard_clock_remaining(clock_remaining_raw, quarter_len_sec)
    if rem is not None:
        elapsed = max(0, quarter_len_sec - rem)
    else:
        elapsed = max(0, min(quarter_len_sec, fallback_elapsed_sec))
    return format_sec_to_mmss(elapsed, pad_minutes=False)


def _extract_period_hint(raw: str) -> int | None:
    s = (raw or "").strip().upper()
    if not s:
        return None
    if "OT" in s:
        return 5
    if "HALF" in s or s == "HT":
        return 0  # sentinel for halftime
    if "FINAL" in s or s == "END":
        return 99  # sentinel for final
    m = re.search(r"([1-5])", s)
    return int(m.group(1)) if m else None


@dataclass
class LiveGameStateMachine:
    """Deterministic basketball game lifecycle state machine with anti-warmup and end-of-game hysteresis."""

    our_team_name: str
    opponent_name: str
    quarter_length_min: int = 8
    min_halftime_chunks: int = 4  # ~2 min minimum halftime lockout unless scoreboard explicitly shows Q3

    phase: str = "PRE_GAME_WARMUP"
    current_period: int = 1
    our_score: int = 0
    opponent_score: int = 0
    scoreboard_left_team: str = ""
    tip_off_at: dt.datetime | None = None
    ended_at: dt.datetime | None = None
    chunks_processed: int = 0
    live_chunks_charted: int = 0
    ignored_warmup_chunks: int = 0
    halftime_chunks_seen: int = 0
    final_confirm_chunks: int = 0
    quarter_elapsed_sec: int = 0
    status_message: str = "Watching stream — waiting for Tip-Off…"

    def is_live_phase(self) -> bool:
        return self.phase in LIVE_PHASES

    def is_terminal(self) -> bool:
        return self.phase in {"FINALIZING", "COMPLETED", "STOPPED"}

    def apply_coach_override(self, action: str, period: int | None = None, now_utc: dt.datetime | None = None) -> str:
        now = now_utc or dt.datetime.now(dt.timezone.utc)
        if action == "mark_tipoff":
            self.phase = "LIVE_Q1"
            self.current_period = 1
            self.quarter_elapsed_sec = 0
            if self.tip_off_at is None:
                self.tip_off_at = now
            self.status_message = "Coach marked Tip-Off — live Q1 stat tracking active."
        elif action == "mark_halftime":
            self.phase = "HALFTIME"
            self.current_period = 3
            self.halftime_chunks_seen = 0
            self.quarter_elapsed_sec = 0
            self.status_message = "Halftime (coach override) — ignoring shootaround & warmups."
        elif action == "resume_play":
            target_p = period or (3 if self.phase == "HALFTIME" else self.current_period)
            self.current_period = max(1, min(6, target_p))
            self.phase = _period_to_live_phase(self.current_period)
            if self.tip_off_at is None:
                self.tip_off_at = now
            self.final_confirm_chunks = 0
            self.status_message = f"Live stat tracking resumed (Period {self.current_period})."
        elif action == "end_and_export":
            self.phase = "FINALIZING"
            self.ended_at = self.ended_at or now
            self.status_message = "Coach ended game — finalizing BoxScore & PlayByPlay XLSX…"
        elif action == "stop":
            self.phase = "STOPPED"
            self.ended_at = self.ended_at or now
            self.status_message = "Live watcher stopped by coach."
        return self.phase

    def process_state_check(self, check: LiveStateCheckOutput, chunk_start_utc: dt.datetime, chunk_dur_sec: float) -> bool:
        """Process Tier A classification during PRE_GAME_WARMUP, QUARTER_BREAK, or HALFTIME.

        Returns True if the chunk just transitioned into active LIVE play (and should immediately run Tier B).
        """
        self.chunks_processed += 1
        if check.scoreboard_left_team and not self.scoreboard_left_team:
            self.scoreboard_left_team = check.scoreboard_left_team
        if check.scoreboard_our_score is not None:
            self.our_score = check.scoreboard_our_score
        if check.scoreboard_opp_score is not None:
            self.opponent_score = check.scoreboard_opp_score

        period_hint = _extract_period_hint(check.scoreboard_period)

        # ---- HARD GUARDRAIL: Never count warmups / shootaround / layup lines ----
        if check.multiple_balls_or_shootaround or not check.referees_officiating_5v5:
            if self.phase == "HALFTIME":
                self.halftime_chunks_seen += 1
                self.ignored_warmup_chunks += 1
                self.status_message = (
                    f"Halftime — ignoring warmup/shootaround ({self.ignored_warmup_chunks} non-game chunks skipped)…"
                )
                return False
            if self.phase == "PRE_GAME_WARMUP":
                self.ignored_warmup_chunks += 1
                self.status_message = (
                    f"Pre-game warmups — waiting for Tip-Off ({self.ignored_warmup_chunks} warmup chunks ignored)…"
                )
                return False
            # During short quarter breaks or OT break, stay paused until 5v5 officiated play returns
            if self.phase in ("BREAK_Q1_Q2", "BREAK_Q3_Q4", "BREAK_OT"):
                self.ignored_warmup_chunks += 1
                self.status_message = f"Quarter break before Period {self.current_period} — waiting for play to resume…"
                return False

        # ---- PRE_GAME_WARMUP -> LIVE_Q1 (Tip-Off detected!) ----
        if self.phase == "PRE_GAME_WARMUP":
            if check.game_state in ("tip_off_started", "live_play") and check.referees_officiating_5v5:
                offset = max(0.0, min(chunk_dur_sec, check.transition_offset_sec))
                self.tip_off_at = chunk_start_utc + dt.timedelta(seconds=offset)
                self.current_period = period_hint if (period_hint and 1 <= period_hint <= 5) else 1
                self.phase = _period_to_live_phase(self.current_period)
                self.quarter_elapsed_sec = 0
                self.status_message = f"Tip-Off detected! Tracking live Period {self.current_period}…"
                return True
            self.ignored_warmup_chunks += 1
            self.status_message = "Pre-game — waiting for Tip-Off…"
            return False

        # ---- HALFTIME -> LIVE_Q3 (2nd Half confirmed!) ----
        if self.phase == "HALFTIME":
            self.halftime_chunks_seen += 1
            explicit_q3 = period_hint == 3
            lockout_cleared = (self.halftime_chunks_seen >= self.min_halftime_chunks) or explicit_q3
            if (
                lockout_cleared
                and check.game_state in ("second_half_started", "live_play")
                and check.referees_officiating_5v5
                and not check.multiple_balls_or_shootaround
            ):
                self.current_period = 3
                self.phase = "LIVE_Q3"
                self.quarter_elapsed_sec = 0
                self.status_message = "2nd Half started! Resuming live Q3 stat tracking…"
                return True
            self.ignored_warmup_chunks += 1
            self.status_message = (
                f"Halftime — waiting for 2nd Half tip/inbound ({self.halftime_chunks_seen} halftime chunks watched)…"
            )
            return False

        # ---- BREAK_Q1_Q2 / BREAK_Q3_Q4 / BREAK_OT -> next LIVE period ----
        if self.phase in ("BREAK_Q1_Q2", "BREAK_Q3_Q4", "BREAK_OT"):
            if check.game_state in ("live_play", "second_half_started", "tip_off_started") and check.referees_officiating_5v5:
                if period_hint and 1 <= period_hint <= 5 and period_hint >= self.current_period:
                    self.current_period = period_hint
                self.phase = _period_to_live_phase(self.current_period)
                self.quarter_elapsed_sec = 0
                self.status_message = f"Period {self.current_period} live — charting Play-by-Play…"
                return True
            if self.phase == "BREAK_OT" and check.game_state == "game_ended_final":
                self.phase = "FINALIZING"
                self.ended_at = chunk_start_utc
                self.status_message = "Game Final detected — generating XLSX files…"
                return False
            self.ignored_warmup_chunks += 1
            return False

        return False

    def process_live_chunk_signals(
        self,
        out: LiveChunkStatOutput,
        chunk_start_utc: dt.datetime,
        chunk_dur_sec: float,
        charted_our_score: int,
        charted_opp_score: int,
    ) -> None:
        """Update phase, period, scores, and end-of-game hysteresis from Tier B Live Stat Tracker output."""
        self.live_chunks_charted += 1
        q_sec = self.quarter_length_min * 60
        self.quarter_elapsed_sec = min(q_sec, self.quarter_elapsed_sec + int(round(chunk_dur_sec)))

        if out.scoreboard_left_team and not self.scoreboard_left_team:
            self.scoreboard_left_team = out.scoreboard_left_team

        if out.scoreboard_visible and out.scoreboard_end_our is not None and out.scoreboard_end_opp is not None:
            self.our_score = out.scoreboard_end_our
            self.opponent_score = out.scoreboard_end_opp
        else:
            self.our_score = max(self.our_score, charted_our_score)
            self.opponent_score = max(self.opponent_score, charted_opp_score)

        # Advance period if scoreboard clearly moved forward (never regress)
        if out.current_period > self.current_period and out.current_period <= 5:
            # Handle skipping straight into Q3 after a fast halftime if needed
            self.current_period = out.current_period
            self.phase = _period_to_live_phase(self.current_period)
            self.quarter_elapsed_sec = 0

        sig = out.phase_signal

        # Q1 -> BREAK_Q1_Q2
        if self.phase == "LIVE_Q1" and sig == "quarter_end":
            self.phase = "BREAK_Q1_Q2"
            self.current_period = 2
            self.quarter_elapsed_sec = 0
            self.status_message = "End of Q1 — short break before Q2…"
            return

        # Q2 -> HALFTIME (strictly suspends stat counting!)
        if self.phase == "LIVE_Q2" and sig in ("halftime_start", "quarter_end"):
            self.phase = "HALFTIME"
            self.current_period = 3
            self.halftime_chunks_seen = 0
            self.quarter_elapsed_sec = 0
            self.status_message = "Halftime detected — pausing stats & ignoring warmups…"
            return

        # Also honor explicit halftime_start from any first-half period
        if self.phase in ("LIVE_Q1", "LIVE_Q2") and sig == "halftime_start":
            self.phase = "HALFTIME"
            self.current_period = 3
            self.halftime_chunks_seen = 0
            self.quarter_elapsed_sec = 0
            self.status_message = "Halftime detected — pausing stats & ignoring warmups…"
            return

        # Q3 -> BREAK_Q3_Q4
        if self.phase == "LIVE_Q3" and sig == "quarter_end":
            self.phase = "BREAK_Q3_Q4"
            self.current_period = 4
            self.quarter_elapsed_sec = 0
            self.status_message = "End of Q3 — short break before Q4…"
            return

        # Q4 / OT -> Overtime or Game Final (with hysteresis!)
        if self.phase in ("LIVE_Q4", "LIVE_OT"):
            tied = self.our_score == self.opponent_score
            if sig == "game_end_tied" or (sig == "game_end_final" and tied and not out.handshake_or_exit_visible):
                self.phase = "BREAK_OT"
                self.current_period = max(5, self.current_period + 1)
                self.quarter_elapsed_sec = 0
                self.final_confirm_chunks = 0
                self.status_message = f"Tied at regulation end ({self.our_score}-{self.opponent_score}) — waiting for OT…"
                return

            if sig == "game_end_final":
                self.final_confirm_chunks += 1
                if (out.handshake_or_exit_visible and not tied) or self.final_confirm_chunks >= 2:
                    self.phase = "FINALIZING"
                    self.ended_at = chunk_start_utc + dt.timedelta(seconds=chunk_dur_sec)
                    self.status_message = "End of Game confirmed — generating BoxScore & PlayByPlay XLSX…"
                    return
                self.status_message = "Final buzzer seen — confirming end of game on next chunk…"
                return
            else:
                self.final_confirm_chunks = 0

        self.status_message = (
            f"Live Period {self.current_period} | {self.our_team_name} {self.our_score} – "
            f"{self.opponent_score} {self.opponent_name} ({self.live_chunks_charted} live chunks)"
        )


def _format_roster_block(roster_players: list[dict[str, Any]], our_team_name: str, our_color: str) -> str:
    if not roster_players:
        return f"- {our_team_name} ({our_color}): No roster preloaded — read jersey numbers carefully."
    lines = [f"OUR TEAM ROSTER — {our_team_name} (Wearing {our_color}):"]
    for p in roster_players:
        j = normalize_jersey_number(str(p.get("game_jersey") or ""))
        name = str(p.get("full_name") or "").strip()
        pos = str(p.get("position") or "").strip()
        notes = str(p.get("visual_notes") or "").strip()
        extra = " — ".join(x for x in (pos, notes) if x)
        lines.append(f"  * #{j} {name}" + (f" ({extra})" if extra else ""))
    lines.append("Constrain our_team jersey numbers to the active roster above whenever readable.")
    return "\n".join(lines)


def build_tier_a_state_prompt(
    *,
    phase: str,
    current_period: int,
    our_team_name: str,
    our_color: str,
    opponent_name: str,
    opp_color: str,
    scoreboard_left_team: str,
) -> str:
    slot_note = ""
    if scoreboard_left_team == "our_team":
        slot_note = f"\nSCOREBOARD ORIENTATION: LEFT/TOP = {our_team_name} (our_team), RIGHT/BOTTOM = {opponent_name} (opponent)."
    elif scoreboard_left_team == "opponent":
        slot_note = f"\nSCOREBOARD ORIENTATION: LEFT/TOP = {opponent_name} (opponent), RIGHT/BOTTOM = {our_team_name} (our_team)."

    return (
        f"You are a live basketball broadcast state detector.\n"
        f"Teams: OUR TEAM = {our_team_name} (Jersey: {our_color}) vs OPPONENT = {opponent_name} (Jersey: {opp_color}).\n"
        f"Current watcher phase: {phase} (expected period: {current_period}).{slot_note}\n\n"
        "TASK: Classify whether live 5v5 officiated game play has started, is paused, is in halftime, or has ended.\n"
        "CRITICAL ANTI-WARMUP RULES:\n"
        "1. During PRE-GAME or HALFTIME, boys frequently shoot layups, free throws, and 3-pointers to warm up. "
        "NEVER classify shootaround or warmups as 'live_play', 'tip_off_started', or 'second_half_started'!\n"
        "2. Set multiple_balls_or_shootaround=true if you see >1 basketball on the court, layup lines, uncontested shooting, "
        "players in shooting shirts/warmups, or players casually rebounding for each other.\n"
        "3. Set referees_officiating_5v5=true ONLY when black-and-white striped referees are actively officiating a 5v5 live "
        "game possession with ONE basketball and contrasting defenders.\n"
        "4. Tip-Off ('tip_off_started'): striped referee at center circle tossing jump ball with 5v5 players lined up around circle.\n"
        "5. 2nd Half Start ('second_half_started'): referees checking ball inbounds to begin Q3 with 5v5 live defense (or Q3 scoreboard active).\n"
        "6. End of Game ('game_ended_final'): Q4/OT final buzzer with handshake line, teams exiting floor, or scoreboard reading FINAL."
    )


def build_tier_b_stat_prompt(
    *,
    current_period: int,
    quarter_length_min: int,
    our_team_name: str,
    our_color: str,
    opponent_name: str,
    opp_color: str,
    roster_players: list[dict[str, Any]],
    active_lineup: list[str],
    our_score: int,
    opponent_score: int,
    scoreboard_left_team: str,
    recent_events: list[dict[str, Any]],
) -> str:
    roster_block = _format_roster_block(roster_players, our_team_name, our_color)
    lineup_str = ", ".join(f"#{j}" for j in active_lineup) if active_lineup else "Unknown — identify all 5 players on court"
    recent_lines = []
    for ev in recent_events[-5:]:
        recent_lines.append(f"  - P{ev.get('period', 1)} {ev.get('game_time', '0:00')}: {ev.get('event')} — {ev.get('player')}")
    recent_block = "\n".join(recent_lines) if recent_lines else "  (None yet)"

    slot_note = ""
    if scoreboard_left_team == "our_team":
        slot_note = f"LOCKED SCOREBOARD: LEFT/TOP = {our_team_name} (our_team), RIGHT/BOTTOM = {opponent_name} (opponent)."
    elif scoreboard_left_team == "opponent":
        slot_note = f"LOCKED SCOREBOARD: LEFT/TOP = {opponent_name} (opponent), RIGHT/BOTTOM = {our_team_name} (our_team)."

    return (
        f"You are CourtIQ's live basketball play-by-play stat tracker.\n"
        f"OUR TEAM ('our_team'): {our_team_name} — wearing {our_color} jerseys (track INDIVIDUAL jersey numbers).\n"
        f"OPPONENT ('opponent'): {opponent_name} — wearing {opp_color} jerseys (track at TEAM level; leave player_jersey empty '').\n"
        f"Current state: Period {current_period} ({quarter_length_min}-min quarters) | Score: {our_team_name} {our_score} – {opponent_score} {opponent_name}.\n"
        f"Our current 5 on court: {lineup_str}.\n"
        f"{slot_note}\n\n"
        f"{roster_block}\n\n"
        f"LAST 5 LOGGED EVENTS (do NOT re-log events that already happened before this clip):\n{recent_block}\n\n"
        "STRICT EVENT TAXONOMY (use exact labels):\n"
        "- 'Score 2' = made 2PT field goal; 'Attempt 2' = MISSED 2PT field goal ONLY.\n"
        "- 'Score 3' = made 3PT field goal; 'Attempt 3' = MISSED 3PT field goal ONLY.\n"
        "- 'Score FT' = made free throw; 'Free throw' = MISSED free throw ONLY.\n"
        "- 'Offensive Rebound', 'Defensive Rebound', 'Assist', 'Steal', 'Block', 'Turnover', 'Foul', 'Timeout'.\n"
        "- 'Coming in' / 'Going out' = substitutions for our_team when players check in/out at scorer's table.\n"
        "- Also list active_lineup_jerseys (up to 5 our_team jersey numbers visibly on court at END of clip).\n\n"
        "PHASE & SCOREBOARD RULES:\n"
        "- Read on-screen scoreboard start/end scores and game_clock_remaining (M:SS) on events whenever visible.\n"
        "- Set phase_signal='quarter_end' if Q1 or Q3 horn sounds; 'halftime_start' if Q2 ends / halftime starts;\n"
        "  'game_end_tied' if Q4/OT ends tied; 'game_end_final' if Q4/OT ends with unequal score / handshake line / FINAL.\n"
        "- Do NOT log warmup/dead-ball practice shots after a whistle or buzzer!"
    )


def deduplicate_live_events(
    existing_events: list[dict[str, Any]],
    incoming_events: list[dict[str, Any]],
    window_sec: float = 4.0,
) -> list[dict[str, Any]]:
    """Append incoming events while collapsing boundary overlap duplicates (same event or 2PT/3PT cross-type)."""
    merged = list(existing_events)
    cross_make = {"Score 2", "Score 3"}
    cross_miss = {"Attempt 2", "Attempt 3"}

    for ev in incoming_events:
        abs_t = float(ev.get("stream_sec") or 0.0)
        ev_type = str(ev.get("event") or "")
        side = str(ev.get("team_side") or "")
        jersey = str(ev.get("player_jersey") or "")
        is_dup = False

        for prev in reversed(merged[-25:]):
            prev_t = float(prev.get("stream_sec") or 0.0)
            dt_sec = abs(abs_t - prev_t)
            if dt_sec > window_sec:
                continue
            if prev.get("team_side") != side:
                continue
            prev_type = str(prev.get("event") or "")
            same_player = (not jersey) or (not prev.get("player_jersey")) or (jersey == prev.get("player_jersey"))
            if prev_type == ev_type and same_player:
                is_dup = True
                break
            if dt_sec <= 3.0 and same_player and (
                (prev_type in cross_make and ev_type in cross_make)
                or (prev_type in cross_miss and ev_type in cross_miss)
            ):
                is_dup = True
                break

        if not is_dup:
            merged.append(ev)

    return merged


class LiveGameWatcherEngine:
    """Orchestrates live/VOD stream capture, Tier A/B Gemini agents, XLSX export, and Google Drive upload."""

    def __init__(self, gemini: GeminiClient | None = None) -> None:
        self.gemini = gemini or GeminiClient()

    def _chunk_call_cost(
        self,
        *,
        model: str,
        duration_sec: float,
        fps: float,
        resolution: str,
        prompt_tokens: int,
        output_tokens: int,
    ) -> float:
        if getattr(self.gemini, "last_call_had_usage", False):
            return float(getattr(self.gemini, "last_call_cost_usd", 0.0) or 0.0)
        return estimate_video_call_usd(
            model=model,
            duration_sec=duration_sec,
            fps=fps,
            resolution=resolution,
            prompt_tokens=prompt_tokens,
            output_tokens=output_tokens,
        )

    def _build_canonical_events_from_chunk(
        self,
        *,
        out: LiveChunkStatOutput,
        chunk: CapturedChunk,
        sm: LiveGameStateMachine,
        our_team_name: str,
        opponent_name: str,
        roster_by_jersey: dict[str, str],
        timezone_name: str,
        current_lineup: list[str],
    ) -> tuple[list[dict[str, Any]], list[str]]:
        """Convert raw Tier B LivePbPEvent objects into canonical PlayByPlay dicts and update lineup."""
        q_sec = sm.quarter_length_min * 60
        out_events: list[dict[str, Any]] = []
        lineup = list(current_lineup)

        for raw_ev in sorted(out.events, key=lambda e: e.offset_sec):
            offset = max(0.0, min(chunk.duration_sec, float(raw_ev.offset_sec or 0.0)))
            ev_wall_utc = chunk.started_at_utc + dt.timedelta(seconds=offset)
            period = raw_ev.period if (1 <= raw_ev.period <= 6) else sm.current_period
            fallback_elapsed = max(0, sm.quarter_elapsed_sec - int(round(chunk.duration_sec)) + int(round(offset)))
            game_time = _compute_elapsed_game_time(raw_ev.game_clock_remaining, q_sec, fallback_elapsed)

            if raw_ev.team_side == "our_team":
                team_name = our_team_name
                nj = normalize_jersey_number(raw_ev.player_jersey)
                full_name = roster_by_jersey.get(nj, "") if nj else ""
                player_lbl = format_player_label(nj, full_name, our_team_name)
                if raw_ev.event == "Coming in" and nj and nj not in lineup:
                    lineup.append(nj)
                elif raw_ev.event == "Going out" and nj and nj in lineup:
                    lineup.remove(nj)
            else:
                # Opponent tracked strictly at team level per user spec
                team_name = opponent_name
                nj = ""
                player_lbl = f"[Team {opponent_name}]"

            out_events.append(
                {
                    "event": raw_ev.event,
                    "player": player_lbl,
                    "team": team_name,
                    "team_side": raw_ev.team_side,
                    "player_jersey": nj,
                    "period": period,
                    "game_time": game_time,
                    "date_time": format_local_datetime(ev_wall_utc, timezone_name),
                    "stream_sec": round(chunk.stream_offset_sec + offset, 2),
                    "confidence": raw_ev.confidence,
                    "notes": raw_ev.notes,
                }
            )

        # Auto-reconcile visible end-of-chunk lineup if substitutions happened off-camera
        seen_lineup = [
            nj
            for raw_j in (out.active_lineup_jerseys or [])
            if (nj := normalize_jersey_number(raw_j)) and (not roster_by_jersey or nj in roster_by_jersey)
        ][:5]
        if len(seen_lineup) == 5 and set(seen_lineup) != set(lineup):
            end_wall_utc = chunk.started_at_utc + dt.timedelta(seconds=chunk.duration_sec)
            end_gt = _compute_elapsed_game_time(out.game_clock_end, q_sec, sm.quarter_elapsed_sec)
            end_dt_str = format_local_datetime(end_wall_utc, timezone_name)
            for out_j in [j for j in lineup if j not in seen_lineup]:
                out_events.append(
                    {
                        "event": "Going out",
                        "player": format_player_label(out_j, roster_by_jersey.get(out_j, ""), our_team_name),
                        "team": our_team_name,
                        "team_side": "our_team",
                        "player_jersey": out_j,
                        "period": sm.current_period,
                        "game_time": end_gt,
                        "date_time": end_dt_str,
                        "stream_sec": round(chunk.stream_offset_sec + chunk.duration_sec, 2),
                        "confidence": "medium",
                        "notes": "Lineup sync",
                    }
                )
            for in_j in [j for j in seen_lineup if j not in lineup]:
                out_events.append(
                    {
                        "event": "Coming in",
                        "player": format_player_label(in_j, roster_by_jersey.get(in_j, ""), our_team_name),
                        "team": our_team_name,
                        "team_side": "our_team",
                        "player_jersey": in_j,
                        "period": sm.current_period,
                        "game_time": end_gt,
                        "date_time": end_dt_str,
                        "stream_sec": round(chunk.stream_offset_sec + chunk.duration_sec, 2),
                        "confidence": "medium",
                        "notes": "Lineup sync",
                    }
                )
            lineup = seen_lineup

        return out_events, lineup

    async def process_single_chunk(
        self,
        *,
        chunk: CapturedChunk,
        sm: LiveGameStateMachine,
        our_team_name: str,
        our_color: str,
        opponent_name: str,
        opp_color: str,
        roster_players: list[dict[str, Any]],
        roster_by_jersey: dict[str, str],
        events: list[dict[str, Any]],
        active_lineup: list[str],
        timezone_name: str,
    ) -> tuple[list[dict[str, Any]], list[str], float]:
        """Run either Tier A (state check) or Tier B (stat tracker) on a single 30s chunk.

        Returns (updated_events, updated_lineup, added_cost_usd).
        """
        added_cost = 0.0
        should_run_tier_b = sm.is_live_phase()

        if not should_run_tier_b:
            prompt_a = build_tier_a_state_prompt(
                phase=sm.phase,
                current_period=sm.current_period,
                our_team_name=our_team_name,
                our_color=our_color,
                opponent_name=opponent_name,
                opp_color=opp_color,
                scoreboard_left_team=sm.scoreboard_left_team,
            )
            check: LiveStateCheckOutput = await self.gemini.analyze_video_window(
                video_path=chunk.path,
                prompt=prompt_a,
                response_schema=LiveStateCheckOutput,
                model=settings.gemini_lite_model,
                fps=1.0,
                media_resolution="LOW",
                thinking_level="LOW",
            )
            added_cost += self._chunk_call_cost(
                model=settings.gemini_lite_model,
                duration_sec=chunk.duration_sec,
                fps=1.0,
                resolution="LOW",
                prompt_tokens=ESTIMATE_LIVE_TIER_A_PROMPT_TOKENS,
                output_tokens=ESTIMATE_LIVE_TIER_A_OUTPUT_TOKENS,
            )
            just_went_live = sm.process_state_check(check, chunk.started_at_utc, chunk.duration_sec)
            if just_went_live:
                should_run_tier_b = True

        if should_run_tier_b and not sm.is_terminal():
            prompt_b = build_tier_b_stat_prompt(
                current_period=sm.current_period,
                quarter_length_min=sm.quarter_length_min,
                our_team_name=our_team_name,
                our_color=our_color,
                opponent_name=opponent_name,
                opp_color=opp_color,
                roster_players=roster_players,
                active_lineup=active_lineup,
                our_score=sm.our_score,
                opponent_score=sm.opponent_score,
                scoreboard_left_team=sm.scoreboard_left_team,
                recent_events=events,
            )
            stat_out: LiveChunkStatOutput = await self.gemini.analyze_video_window(
                video_path=chunk.path,
                prompt=prompt_b,
                response_schema=LiveChunkStatOutput,
                model=settings.gemini_flash_model,
                fps=settings.gemini_video_fps,
                media_resolution=settings.gemini_video_resolution,
                thinking_level=settings.gemini_watcher_thinking,
            )
            added_cost += self._chunk_call_cost(
                model=settings.gemini_flash_model,
                duration_sec=chunk.duration_sec,
                fps=settings.gemini_video_fps,
                resolution=settings.gemini_video_resolution,
                prompt_tokens=ESTIMATE_LIVE_TIER_B_PROMPT_TOKENS,
                output_tokens=ESTIMATE_LIVE_TIER_B_OUTPUT_TOKENS,
            )
            new_events, active_lineup = self._build_canonical_events_from_chunk(
                out=stat_out,
                chunk=chunk,
                sm=sm,
                our_team_name=our_team_name,
                opponent_name=opponent_name,
                roster_by_jersey=roster_by_jersey,
                timezone_name=timezone_name,
                current_lineup=active_lineup,
            )
            events = deduplicate_live_events(events, new_events)

            # Calculate live charted scores to pass to state machine
            our_pts = sum(
                2 if e["event"] == "Score 2" else (3 if e["event"] == "Score 3" else (1 if e["event"] == "Score FT" else 0))
                for e in events
                if e.get("team_side") == "our_team"
            )
            opp_pts = sum(
                2 if e["event"] == "Score 2" else (3 if e["event"] == "Score 3" else (1 if e["event"] == "Score FT" else 0))
                for e in events
                if e.get("team_side") == "opponent"
            )
            sm.process_live_chunk_signals(
                out=stat_out,
                chunk_start_utc=chunk.started_at_utc,
                chunk_dur_sec=chunk.duration_sec,
                charted_our_score=our_pts,
                charted_opp_score=opp_pts,
            )

        return events, active_lineup, added_cost

    async def run_session(
        self,
        *,
        game_id: str,
        stream_url: str,
        source_kind: str,
        resolved_stream_url: str,
        is_live_stream: bool,
        file_prefix: str,
        game_date: str,
        our_team_name: str,
        our_color: str,
        opponent_name: str,
        opp_color: str,
        quarter_length_min: int,
        timezone_name: str,
        roster_players: list[dict[str, Any]],
        starting_five: list[str],
        auto_upload_drive: bool,
        work_dir: Path,
        on_update: Callable[[dict[str, Any]], None],
        pop_override: Callable[[], tuple[str, int | None] | None],
        pop_jersey_remap: Callable[[], dict[str, Any] | None] | None = None,
        resume: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Full end-to-end live (or VOD) watch session lifecycle."""
        def _build_roster_map(players_list: list[dict[str, Any]]) -> dict[str, str]:
            return {
                normalize_jersey_number(str(p.get("game_jersey") or "")): str(p.get("full_name") or "").strip()
                for p in players_list
                if p.get("game_jersey")
            }

        roster_by_jersey = _build_roster_map(roster_players)
        resume = resume or {}
        sm = LiveGameStateMachine(
            our_team_name=our_team_name,
            opponent_name=opponent_name,
            quarter_length_min=quarter_length_min,
        )
        events: list[dict[str, Any]] = list(resume.get("events") or [])
        saved_lineup = [normalize_jersey_number(j) for j in (resume.get("active_lineup") or []) if normalize_jersey_number(j)]
        active_lineup: list[str] = saved_lineup[:5] or [
            normalize_jersey_number(j) for j in starting_five if normalize_jersey_number(j)
        ][:5]
        estimated_cost = float(resume.get("estimated_cost_usd") or 0.0)
        prior_cost = estimated_cost
        cost_incomplete = bool(resume.get("cost_incomplete"))
        resume_phase = str(resume.get("phase") or "").strip()
        if resume_phase and resume_phase not in {"INTERRUPTED", "WAITING_FOR_STREAM", ""}:
            sm.phase = resume_phase
        if resume.get("current_period"):
            sm.current_period = int(resume.get("current_period") or 1)
        sm.our_score = int(resume.get("our_score") or 0)
        sm.opponent_score = int(resume.get("opponent_score") or 0)
        sm.scoreboard_left_team = str(resume.get("scoreboard_left_team") or "")
        sm.chunks_processed = int(resume.get("chunks_processed") or 0)
        sm.live_chunks_charted = int(resume.get("live_chunks_charted") or 0)
        sm.ignored_warmup_chunks = int(resume.get("ignored_warmup_chunks") or 0)
        sm.tip_off_at = resume.get("tip_off_at")
        sm.ended_at = resume.get("ended_at")
        checkpoint = resume.get("checkpoint") if isinstance(resume.get("checkpoint"), dict) else {}
        sm.halftime_chunks_seen = int(checkpoint.get("halftime_chunks_seen") or 0)
        sm.final_confirm_chunks = int(checkpoint.get("final_confirm_chunks") or 0)
        sm.quarter_elapsed_sec = int(checkpoint.get("quarter_elapsed_sec") or 0)
        saved_phase = resume_phase if resume_phase and resume_phase != "INTERRUPTED" else ""
        vod_cursor_sec = float(checkpoint.get("vod_cursor_sec") or 0.0)
        vod_chunk_index = int(checkpoint.get("vod_chunk_index") or 0)
        live_timeline_offset_sec = float(checkpoint.get("live_timeline_offset_sec") or 0.0)
        if not live_timeline_offset_sec and events:
            live_timeline_offset_sec = max(float(ev.get("stream_sec") or 0.0) for ev in events)
        if not vod_cursor_sec and events and not is_live_stream:
            step = float(max(20, settings.live_chunk_seconds))
            last_event_sec = max(float(ev.get("stream_sec") or 0.0) for ev in events)
            vod_cursor_sec = (int(last_event_sec // step) + 1) * step
            vod_chunk_index = max(vod_chunk_index, int(vod_cursor_sec // step))
        if events or sm.chunks_processed:
            sm.status_message = "Resuming from saved plays after interruption…"

        def _sync_db(status: str = "watching", extra: dict[str, Any] | None = None) -> dict[str, Any]:
            start_hm = format_local_time_hm(sm.tip_off_at, timezone_name)
            end_hm = format_local_time_hm(sm.ended_at, timezone_name)
            box = build_live_game_box_score(
                our_team_name=our_team_name,
                opponent_name=opponent_name,
                game_date=game_date,
                start_time_hm=start_hm,
                end_time_hm=end_hm,
                events=events,
                roster_players=roster_players,
                starting_five=starting_five,
                active_lineup=active_lineup,
                quarter_length_min=quarter_length_min,
            )
            payload: dict[str, Any] = {
                "status": status,
                "phase": sm.phase,
                "current_period": sm.current_period,
                "our_score": box["our_score"] or sm.our_score,
                "opponent_score": box["opponent_score"] or sm.opponent_score,
                "scoreboard_left_team": sm.scoreboard_left_team,
                "chunks_processed": sm.chunks_processed,
                "live_chunks_charted": sm.live_chunks_charted,
                "ignored_warmup_chunks": sm.ignored_warmup_chunks,
                "estimated_cost_usd": round(estimated_cost, 4),
                "cost_incomplete": cost_incomplete or bool(getattr(self.gemini, "cost_incomplete", False)),
                "checkpoint_json": {
                    "halftime_chunks_seen": sm.halftime_chunks_seen,
                    "final_confirm_chunks": sm.final_confirm_chunks,
                    "quarter_elapsed_sec": sm.quarter_elapsed_sec,
                    "vod_cursor_sec": vod_cursor_sec,
                    "vod_chunk_index": vod_chunk_index,
                    "live_timeline_offset_sec": live_timeline_offset_sec,
                    "saved_phase": sm.phase,
                },
                "tip_off_at": sm.tip_off_at,
                "ended_at": sm.ended_at,
                "status_message": sm.status_message,
                "events_json": events,
                "active_lineup_json": active_lineup,
                "box_score_json": box,
            }
            if extra:
                payload.update(extra)
            on_update(payload)
            return payload

        def _apply_pending_overrides() -> bool:
            """Apply any queued coach override or jersey remap. Returns True if session should exit main loop."""
            nonlocal roster_by_jersey
            while pop_jersey_remap is not None:
                jr = pop_jersey_remap()
                if not jr:
                    break
                remap = jr.get("remap") or {}
                new_roster = jr.get("roster_players")
                if isinstance(new_roster, list):
                    roster_players[:] = new_roster
                    roster_by_jersey = _build_roster_map(roster_players)
                if remap:
                    starting_five[:] = [remap.get(j, j) for j in starting_five]
                    active_lineup[:] = [remap.get(j, j) for j in active_lineup]
                    for ev in events:
                        if ev.get("team_side") == "our_team":
                            oj = normalize_jersey_number(str(ev.get("player_jersey") or ""))
                            if oj in remap:
                                nj = remap[oj]
                                ev["player_jersey"] = nj
                                ev["player"] = format_player_label(nj, roster_by_jersey.get(nj, ""), our_team_name)
                _sync_db(status="finalizing" if sm.phase == "FINALIZING" else ("stopped" if sm.phase == "STOPPED" else "watching"))

            while True:
                ov = pop_override()
                if not ov:
                    break
                action, period = ov
                sm.apply_coach_override(action, period)
                _sync_db(status="finalizing" if sm.phase == "FINALIZING" else ("stopped" if sm.phase == "STOPPED" else "watching"))
            return sm.is_terminal()

        # ---- Demo Mode when Gemini API / Vertex AI is not configured ----
        if not self.gemini.is_live:
            self.gemini.log_job_usage("live_game", game_id)
            if events:
                sm.status_message = "Resumed saved demo/partial plays after interruption."
                if sm.phase in {"", "INTERRUPTED", "WAITING_FOR_STREAM", "PRE_GAME_WARMUP"} and sm.live_chunks_charted:
                    sm.phase = "FINALIZING"
                return await self._finalize_and_export(
                    sm=sm,
                    our_team_name=our_team_name,
                    opponent_name=opponent_name,
                    file_prefix=file_prefix,
                    game_date=game_date,
                    quarter_length_min=quarter_length_min,
                    timezone_name=timezone_name,
                    roster_players=roster_players,
                    starting_five=starting_five,
                    active_lineup=active_lineup,
                    events=events,
                    estimated_cost=estimated_cost,
                    cost_incomplete=cost_incomplete,
                    auto_upload_drive=auto_upload_drive,
                    work_dir=work_dir,
                    on_update=on_update,
                )
            return await self._run_demo_session(
                sm=sm,
                our_team_name=our_team_name,
                opponent_name=opponent_name,
                file_prefix=file_prefix,
                game_date=game_date,
                quarter_length_min=quarter_length_min,
                timezone_name=timezone_name,
                roster_players=roster_players,
                starting_five=starting_five,
                auto_upload_drive=auto_upload_drive,
                work_dir=work_dir,
                on_update=on_update,
            )

        # ---- Live / VOD Stream Capture ----
        chunks_dir = work_dir / "chunks"
        chunks_dir.mkdir(parents=True, exist_ok=True)
        started_wall = dt.datetime.now(dt.timezone.utc)
        max_runtime_sec = max(30, settings.live_max_runtime_minutes) * 60

        if not (events or sm.chunks_processed):
            sm.phase = "WAITING_FOR_STREAM"
            sm.status_message = "Connecting to broadcast stream…"
        else:
            sm.status_message = "Resuming saved plays — reconnecting to the broadcast from the current moment…"
        _sync_db(status="watching", extra={"execution_mode": "live"})

        def _refresh_url() -> str:
            info = inspect_live_stream_url(stream_url)
            return info.resolved_stream_url or ""

        if is_live_stream:
            # Wait for scheduled Hudl Fan / YouTube Live stream to come online if upcoming
            active_media_url = resolved_stream_url
            while not active_media_url:
                if _apply_pending_overrides():
                    break
                if (dt.datetime.now(dt.timezone.utc) - started_wall).total_seconds() > max_runtime_sec:
                    sm.phase = "STOPPED"
                    sm.status_message = "Timed out waiting for scheduled broadcast to start."
                    break
                sm.status_message = "Broadcast scheduled — waiting for live stream to come online (checking every 20s)…"
                _sync_db(status="watching")
                await asyncio.sleep(20.0)
                try:
                    active_media_url = await asyncio.to_thread(_refresh_url)
                except Exception as exc:
                    logger.debug("Scheduled stream poll failed: %s", exc)

            if active_media_url and not sm.is_terminal():
                if not sm.is_live_phase() and sm.phase not in BREAK_OR_WARMUP_PHASES:
                    sm.phase = "PRE_GAME_WARMUP"
                if sm.is_live_phase() or events:
                    sm.status_message = "Reconnected — continuing from saved plays. Footage during the outage may be missing."
                else:
                    sm.phase = "PRE_GAME_WARMUP"
                    sm.status_message = "Connected to live stream — watching for Tip-Off (ignoring pre-game warmups)…"
                _sync_db(status="watching", extra={"resolved_stream_url": active_media_url})

                segmenter = LiveStreamSegmenter(
                    stream_url=active_media_url,
                    chunks_dir=chunks_dir,
                    chunk_seconds=settings.live_chunk_seconds,
                    resolve_url_fn=_refresh_url,
                    timeline_offset_sec=live_timeline_offset_sec,
                    start_index=int(sm.chunks_processed or sm.live_chunks_charted or 0),
                )
                try:
                    async for chunk in segmenter.iter_chunks(should_stop=_apply_pending_overrides):
                        if _apply_pending_overrides():
                            break
                        if (dt.datetime.now(dt.timezone.utc) - started_wall).total_seconds() > max_runtime_sec:
                            sm.phase = "FINALIZING"
                            sm.ended_at = dt.datetime.now(dt.timezone.utc)
                            sm.status_message = "Reached max watch time — finalizing game export…"
                            break
                        try:
                            events, active_lineup, cost = await self.process_single_chunk(
                                chunk=chunk,
                                sm=sm,
                                our_team_name=our_team_name,
                                our_color=our_color,
                                opponent_name=opponent_name,
                                opp_color=opp_color,
                                roster_players=roster_players,
                                roster_by_jersey=roster_by_jersey,
                                events=events,
                                active_lineup=active_lineup,
                                timezone_name=timezone_name,
                            )
                            estimated_cost += cost
                            live_timeline_offset_sec = max(
                                live_timeline_offset_sec,
                                float(chunk.stream_offset_sec) + float(chunk.duration_sec),
                            )
                        except Exception as exc:
                            logger.warning("Chunk %d analysis failed (continuing stream): %s", chunk.index, exc)
                            sm.status_message = f"Temporary AI hiccup on chunk {chunk.index + 1} — continuing stream…"
                        finally:
                            # Clean up non-live warmup chunks to keep disk lean
                            if not sm.is_live_phase():
                                chunk.path.unlink(missing_ok=True)

                        _sync_db(status="finalizing" if sm.phase == "FINALIZING" else "watching")
                        if sm.is_terminal():
                            break
                finally:
                    segmenter.stop()

                # If live stream ended naturally after live play without explicit handshake, finalize cleanly
                if sm.phase not in ("FINALIZING", "COMPLETED", "STOPPED") and sm.live_chunks_charted > 0:
                    sm.phase = "FINALIZING"
                    sm.ended_at = dt.datetime.now(dt.timezone.utc)
                    sm.status_message = "Broadcast stream ended — finalizing BoxScore & PlayByPlay XLSX…"
        else:
            # Recorded VOD mode (YouTube video or archived Hudl broadcast) through the exact same state machine!
            resume_vod = bool(vod_cursor_sec or vod_chunk_index or events)
            sm.phase = "DOWNLOADING_VOD"
            sm.status_message = "Downloading recorded video for automated Tip-Off → Final analysis…"
            _sync_db(status="watching")

            def _on_dl_progress(msg: str) -> None:
                sm.status_message = msg
                _sync_db(status="watching")

            vod_mp4 = await asyncio.to_thread(
                download_vod_video,
                resolved_stream_url if source_kind not in ("youtube_vod",) else stream_url,
                source_kind,
                work_dir / "source_vod.mp4",
                _on_dl_progress,
            )
            meta = await asyncio.to_thread(probe_video_metadata, vod_mp4)
            total_dur = float(meta.get("duration_sec") or 0.0)
            if total_dur <= 0:
                raise RuntimeError("Could not determine duration of downloaded video.")

            step_sec = float(max(20, settings.live_chunk_seconds))
            overlap_sec = 4.0
            cursor = min(total_dur, max(0.0, vod_cursor_sec))
            chunk_idx = max(0, vod_chunk_index)
            if resume_vod:
                if saved_phase and saved_phase not in {"DOWNLOADING_VOD", "INTERRUPTED", ""}:
                    sm.phase = saved_phase
                elif sm.live_chunks_charted or events:
                    sm.phase = "LIVE_Q1" if sm.current_period <= 1 else sm.phase
                sm.status_message = (
                    f"Video ready ({round(total_dur / 60.0, 1)} min) — resuming from {cursor:.0f}s / chunk {chunk_idx}…"
                )
            else:
                sm.phase = "PRE_GAME_WARMUP"
                sm.status_message = f"Video ready ({round(total_dur / 60.0, 1)} min) — scanning for Tip-Off…"
            _sync_db(status="watching")
            vod_base_utc = dt.datetime.now(dt.timezone.utc) - dt.timedelta(seconds=total_dur)

            consecutive_failures = 0
            while cursor < total_dur:
                if _apply_pending_overrides():
                    break
                slice_start = max(0.0, cursor - (overlap_sec if (chunk_idx > 0 and sm.is_live_phase()) else 0.0))
                slice_dur = min(step_sec + (cursor - slice_start), total_dur - slice_start)
                if slice_dur < 3.0:
                    break

                chunk_path = await asyncio.to_thread(
                    slice_vod_chunk,
                    vod_mp4,
                    chunk_idx,
                    slice_start,
                    slice_dur,
                    chunks_dir,
                    settings.gemini_video_fps if sm.is_live_phase() else 1.0,
                )
                chunk = CapturedChunk(
                    index=chunk_idx,
                    path=chunk_path,
                    started_at_utc=vod_base_utc + dt.timedelta(seconds=slice_start),
                    duration_sec=slice_dur,
                    stream_offset_sec=slice_start,
                )
                try:
                    events, active_lineup, cost = await self.process_single_chunk(
                        chunk=chunk,
                        sm=sm,
                        our_team_name=our_team_name,
                        our_color=our_color,
                        opponent_name=opponent_name,
                        opp_color=opp_color,
                        roster_players=roster_players,
                        roster_by_jersey=roster_by_jersey,
                        events=events,
                        active_lineup=active_lineup,
                        timezone_name=timezone_name,
                    )
                    estimated_cost += cost
                    consecutive_failures = 0
                    vod_cursor_sec = cursor + step_sec
                    vod_chunk_index = chunk_idx + 1
                except Exception as exc:
                    consecutive_failures += 1
                    logger.warning("VOD chunk %d failed (continuing): %s", chunk_idx, exc)
                    sm.status_message = f"Chunk {chunk_idx + 1} AI error ({type(exc).__name__}: {str(exc)[:120]}) — retrying…"
                    if sm.chunks_processed == 0 and consecutive_failures >= 5:
                        raise RuntimeError(
                            f"Aborted VOD analysis after {consecutive_failures} consecutive chunk failures: {type(exc).__name__}: {exc}"
                        ) from exc
                finally:
                    chunk_path.unlink(missing_ok=True)

                _sync_db(status="finalizing" if sm.phase == "FINALIZING" else "watching")
                if sm.is_terminal():
                    break
                cursor += step_sec
                chunk_idx += 1

            vod_mp4.unlink(missing_ok=True)
            if sm.phase not in ("FINALIZING", "COMPLETED", "STOPPED"):
                sm.phase = "FINALIZING"
                sm.ended_at = dt.datetime.now(dt.timezone.utc)
                sm.status_message = "Finished video — finalizing BoxScore & PlayByPlay XLSX…"

        # ---- Finalization: Export XLSX & Auto-Upload to My Drive -> Basketball -> Game Statistics ----
        if getattr(self.gemini, "usage_calls", 0) or getattr(self.gemini, "cost_incomplete", False):
            estimated_cost = prior_cost + float(self.gemini.total_cost_usd)
            cost_incomplete = cost_incomplete or bool(self.gemini.cost_incomplete)
        self.gemini.log_job_usage("live_game", game_id)
        if sm.phase == "STOPPED":
            return _sync_db(status="stopped")

        return await self._finalize_and_export(
            sm=sm,
            our_team_name=our_team_name,
            opponent_name=opponent_name,
            file_prefix=file_prefix,
            game_date=game_date,
            quarter_length_min=quarter_length_min,
            timezone_name=timezone_name,
            roster_players=roster_players,
            starting_five=starting_five,
            active_lineup=active_lineup,
            events=events,
            estimated_cost=estimated_cost,
            cost_incomplete=cost_incomplete,
            auto_upload_drive=auto_upload_drive,
            work_dir=work_dir,
            on_update=on_update,
        )

    async def _finalize_and_export(
        self,
        *,
        sm: LiveGameStateMachine,
        our_team_name: str,
        opponent_name: str,
        file_prefix: str,
        game_date: str,
        quarter_length_min: int,
        timezone_name: str,
        roster_players: list[dict[str, Any]],
        starting_five: list[str],
        active_lineup: list[str],
        events: list[dict[str, Any]],
        estimated_cost: float,
        auto_upload_drive: bool,
        work_dir: Path,
        on_update: Callable[[dict[str, Any]], None],
        cost_incomplete: bool = False,
    ) -> dict[str, Any]:
        now_utc = dt.datetime.now(dt.timezone.utc)
        sm.tip_off_at = sm.tip_off_at or now_utc
        sm.ended_at = sm.ended_at or now_utc

        start_hm = format_local_time_hm(sm.tip_off_at, timezone_name)
        end_hm = format_local_time_hm(sm.ended_at, timezone_name)

        box = build_live_game_box_score(
            our_team_name=our_team_name,
            opponent_name=opponent_name,
            game_date=game_date,
            start_time_hm=start_hm,
            end_time_hm=end_hm,
            events=events,
            roster_players=roster_players,
            starting_five=starting_five,
            active_lineup=active_lineup,
            quarter_length_min=quarter_length_min,
        )

        box_path, pbp_path, box_name, pbp_name = await asyncio.to_thread(
            generate_live_game_xlsx_files,
            output_dir=work_dir / "exports",
            file_prefix=file_prefix,
            game_date=game_date,
            our_team_name=our_team_name,
            opponent_name=opponent_name,
            events=events,
            box_score=box,
        )

        drive_folder_url = ""
        drive_box_url = ""
        drive_pbp_url = ""
        drive_err = ""

        if auto_upload_drive:
            try:
                pub = GoogleWorkspacePublisher()
                res = await asyncio.to_thread(
                    pub.publish_live_game_xlsx_files,
                    box_path,
                    pbp_path,
                    box_name,
                    pbp_name,
                )
                drive_folder_url = res.get("folder_url", "")
                drive_box_url = res.get("box_file_url", "")
                drive_pbp_url = res.get("pbp_file_url", "")
                if not res.get("published_to_drive"):
                    drive_err = res.get("message", "")
            except Exception as exc:
                logger.exception("Auto-upload of live game XLSX files to Drive failed")
                drive_err = f"Auto-upload failed ({type(exc).__name__}: {exc}). Files saved locally — click Upload to Drive to retry."

        sm.phase = "COMPLETED"
        sm.status_message = (
            f"Final ({our_team_name} {box['our_score']} – {box['opponent_score']} {opponent_name}). "
            + (
                f"Uploaded {box_name} & {pbp_name} to My Drive → Basketball → Game Statistics."
                if drive_box_url
                else f"Generated {box_name} & {pbp_name} locally."
            )
        )

        final_payload = {
            "status": "completed",
            "phase": "COMPLETED",
            "current_period": sm.current_period,
            "our_score": box["our_score"],
            "opponent_score": box["opponent_score"],
            "scoreboard_left_team": sm.scoreboard_left_team,
            "chunks_processed": sm.chunks_processed,
            "live_chunks_charted": sm.live_chunks_charted,
            "ignored_warmup_chunks": sm.ignored_warmup_chunks,
            "estimated_cost_usd": round(estimated_cost, 4),
            "cost_incomplete": bool(cost_incomplete or getattr(self.gemini, "cost_incomplete", False)),
            "tip_off_at": sm.tip_off_at,
            "ended_at": sm.ended_at,
            "status_message": sm.status_message,
            "events_json": events,
            "active_lineup_json": active_lineup,
            "box_score_json": box,
            "box_xlsx_filename": box_name,
            "pbp_xlsx_filename": pbp_name,
            "box_xlsx_path": str(box_path),
            "pbp_xlsx_path": str(pbp_path),
            "drive_folder_url": drive_folder_url,
            "drive_box_file_url": drive_box_url,
            "drive_pbp_file_url": drive_pbp_url,
            "drive_upload_error": drive_err,
        }
        on_update(final_payload)
        return final_payload

    async def _run_demo_session(
        self,
        *,
        sm: LiveGameStateMachine,
        our_team_name: str,
        opponent_name: str,
        file_prefix: str,
        game_date: str,
        quarter_length_min: int,
        timezone_name: str,
        roster_players: list[dict[str, Any]],
        starting_five: list[str],
        auto_upload_drive: bool,
        work_dir: Path,
        on_update: Callable[[dict[str, Any]], None],
    ) -> dict[str, Any]:
        """Deterministic demo simulation walking through Pre-Game -> Tip-Off -> Halftime (ignored) -> Final -> XLSX."""
        base_utc = dt.datetime.now(dt.timezone.utc) - dt.timedelta(minutes=75)
        sm.tip_off_at = base_utc
        sm.ended_at = base_utc + dt.timedelta(minutes=72)
        sm.chunks_processed = 14
        sm.live_chunks_charted = 8
        sm.ignored_warmup_chunks = 6

        p_list = [
            (normalize_jersey_number(str(p.get("game_jersey") or "")), str(p.get("full_name") or "").strip())
            for p in roster_players[:5]
            if p.get("game_jersey")
        ]
        if not p_list:
            p_list = [("24", "Chase Ingalsbe"), ("2", "Pennbrook Shaver"), ("14", "Auden Smail"), ("22", "Ryder Robinette"), ("11", "Hank Warren")]

        def _p_lbl(idx: int) -> tuple[str, str]:
            j, nm = p_list[idx % len(p_list)]
            return j, format_player_label(j, nm, our_team_name)

        j0, p0 = _p_lbl(0)
        j1, p1 = _p_lbl(1)
        j2, p2 = _p_lbl(2)
        j3, p3 = _p_lbl(3)
        opp_lbl = f"[Team {opponent_name}]"

        demo_rows = [
            (1, "0:22", 22, "Score 2", p0, our_team_name, "our_team", j0),
            (1, "0:24", 24, "Assist", p1, our_team_name, "our_team", j1),
            (1, "0:48", 48, "Score 3", opp_lbl, opponent_name, "opponent", ""),
            (1, "1:15", 75, "Attempt 3", p2, our_team_name, "our_team", j2),
            (1, "1:17", 77, "Offensive Rebound", p3, our_team_name, "our_team", j3),
            (1, "1:20", 80, "Score 2", p3, our_team_name, "our_team", j3),
            (2, "2:10", 610, "Score 3", p2, our_team_name, "our_team", j2),
            (2, "3:40", 700, "Turnover", opp_lbl, opponent_name, "opponent", ""),
            (2, "3:41", 701, "Steal", p0, our_team_name, "our_team", j0),
            (3, "1:05", 1805, "Score 2", opp_lbl, opponent_name, "opponent", ""),
            (3, "2:30", 1890, "Foul", opp_lbl, opponent_name, "opponent", ""),
            (3, "2:30", 1900, "Score FT", p0, our_team_name, "our_team", j0),
            (3, "2:30", 1915, "Free throw", p0, our_team_name, "our_team", j0),
            (4, "5:12", 2712, "Block", p3, our_team_name, "our_team", j3),
            (4, "5:14", 2714, "Defensive Rebound", p1, our_team_name, "our_team", j1),
            (4, "7:40", 2860, "Score 3", p1, our_team_name, "our_team", j1),
            (4, "7:50", 2870, "Timeout", opp_lbl, opponent_name, "opponent", ""),
        ]
        events = [
            {
                "event": ev,
                "player": pl,
                "team": tm,
                "team_side": side,
                "player_jersey": j,
                "period": per,
                "game_time": gt,
                "date_time": format_local_datetime(base_utc + dt.timedelta(seconds=off), timezone_name),
                "stream_sec": float(off),
                "confidence": "high",
                "notes": "Demo simulation",
            }
            for per, gt, off, ev, pl, tm, side, j in demo_rows
        ]
        sm.current_period = 4
        active_lineup = [j for j, _ in p_list[:5]]
        on_update({"execution_mode": "demo"})
        return await self._finalize_and_export(
            sm=sm,
            our_team_name=our_team_name,
            opponent_name=opponent_name,
            file_prefix=file_prefix,
            game_date=game_date,
            quarter_length_min=quarter_length_min,
            timezone_name=timezone_name,
            roster_players=roster_players,
            starting_five=starting_five or active_lineup,
            active_lineup=active_lineup,
            events=events,
            estimated_cost=0.0,
            auto_upload_drive=auto_upload_drive,
            work_dir=work_dir,
            on_update=on_update,
        )
