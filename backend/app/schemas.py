"""Pydantic v2 schemas for API endpoints, GameStats validation, and Gemini Swarm structured outputs."""

from __future__ import annotations

import datetime as dt
from typing import Literal
from pydantic import BaseModel, Field, field_validator

LetterGrade = Literal["A+", "A", "A-", "B+", "B", "B-", "C+", "C", "C-", "D+", "D", "D-", "F", "N/A"]
SessionType = Literal["game", "practice"]
SegmentType = Literal["drill", "scrimmage", "game_quarter"]
CourtZone = Literal["full", "left_half", "right_half"]
ConfidenceLevel = Literal["high", "medium", "low"]


# ---------------------------------------------------------------------------
# Roster Schemas
# ---------------------------------------------------------------------------

class PlayerCreate(BaseModel):
    full_name: str = Field(..., min_length=1, max_length=120)
    position: str = ""
    grad_year: str = ""
    game_jersey: str = Field(..., min_length=1, max_length=12)
    practice_jersey: str = ""
    visual_notes: str = ""
    player_email: str = ""
    active: bool = True


class PlayerUpdate(BaseModel):
    full_name: str | None = None
    position: str | None = None
    grad_year: str | None = None
    game_jersey: str | None = None
    practice_jersey: str | None = None
    visual_notes: str | None = None
    player_email: str | None = None
    active: bool | None = None


class PlayerOut(BaseModel):
    id: str
    full_name: str
    position: str
    grad_year: str
    game_jersey: str
    practice_jersey: str
    visual_notes: str
    photo_path: str = ""
    player_email: str
    active: bool

    model_config = {"from_attributes": True}


# ---------------------------------------------------------------------------
# Drill Library Schemas
# ---------------------------------------------------------------------------

class DrillReference(BaseModel):
    source_type: str = "youtube"
    url: str = ""
    title: str = ""
    notes: str = ""


class DrillCreate(BaseModel):
    name: str = Field(..., min_length=1, max_length=140)
    category: str = "Defense"
    segment_type: Literal["drill", "scrimmage"] = "drill"
    default_prompt: str = Field(..., min_length=1)
    default_court_zone: CourtZone = "full"
    source_references: list[DrillReference] = Field(default_factory=list)


class DrillUpdate(BaseModel):
    name: str | None = None
    category: str | None = None
    segment_type: Literal["drill", "scrimmage"] | None = None
    default_prompt: str | None = None
    default_court_zone: CourtZone | None = None
    append_reference: DrillReference | None = None


class DrillOut(BaseModel):
    id: str
    name: str
    category: str
    segment_type: str
    default_prompt: str
    default_court_zone: str
    source_references_json: list[dict] | None = None
    version: int
    usage_count: int
    updated_at: dt.datetime

    model_config = {"from_attributes": True}


class TeachingCue(BaseModel):
    timestamp: str
    cue: str
    why_it_matters: str


class DrillEnhancementOutput(BaseModel):
    suggested_drill_name: str
    video_summary: str
    teaching_cues: list[TeachingCue] = Field(default_factory=list)
    a_grade_indicators: list[str] = Field(default_factory=list)
    red_flag_breakdowns: list[str] = Field(default_factory=list)
    enhanced_prompt: str


class DrillLearnYouTubeRequest(BaseModel):
    youtube_url: str = Field(..., min_length=8)
    drill_id: str | None = None
    drill_name: str = ""
    existing_prompt: str = ""
    start_ts: str = ""
    end_ts: str = ""
    focus_notes: str = ""


# ---------------------------------------------------------------------------
# Team Playbook Knowledge Base Schemas
# ---------------------------------------------------------------------------

class PlaybookExtractionOutput(BaseModel):
    suggested_title: str
    summary: str
    key_principles: list[str] = Field(default_factory=list)
    a_grade_indicators: list[str] = Field(default_factory=list)
    red_flag_breakdowns: list[str] = Field(default_factory=list)
    grading_rules: str


class PlaybookManualCreate(BaseModel):
    title: str = Field(..., min_length=1, max_length=180)
    category: str = "Philosophy"
    summary: str = ""
    key_principles: list[str] = Field(default_factory=list)
    a_grade_indicators: list[str] = Field(default_factory=list)
    red_flag_breakdowns: list[str] = Field(default_factory=list)
    grading_rules: str = Field(..., min_length=1)
    active: bool = True


class PlaybookYouTubeRequest(BaseModel):
    youtube_url: str = Field(..., min_length=8)
    title: str = ""
    category: str = "Philosophy"
    start_ts: str = ""
    end_ts: str = ""
    focus_notes: str = ""


class PlaybookUpdate(BaseModel):
    title: str | None = None
    category: str | None = None
    summary: str | None = None
    key_principles_json: list[str] | None = None
    a_grade_indicators_json: list[str] | None = None
    red_flag_breakdowns_json: list[str] | None = None
    grading_rules: str | None = None
    active: bool | None = None


class PlaybookEntryOut(BaseModel):
    id: str
    title: str
    category: str
    source_type: str
    source_label: str
    summary: str
    key_principles_json: list[str]
    a_grade_indicators_json: list[str]
    red_flag_breakdowns_json: list[str]
    grading_rules: str
    diagram_count: int
    active: bool
    created_at: dt.datetime
    updated_at: dt.datetime

    model_config = {"from_attributes": True}


# ---------------------------------------------------------------------------
# Official GameStats CSV / Sheet Schemas
# ---------------------------------------------------------------------------

class StatValidationIssue(BaseModel):
    row_number: int
    player_name: str
    game_key: str
    severity: Literal["warning", "error"]
    code: str
    message: str


class PlayerGameStatRow(BaseModel):
    player_num: str
    player_name: str
    minutes: int = 0
    points: int = 0
    fouls: int = 0
    fg_made: int = 0
    fg_attempts: int = 0
    threes_made: int = 0
    three_attempts: int = 0
    ft_made: int = 0
    ft_attempts: int = 0
    turnovers: int = 0
    off_rebounds: int = 0
    def_rebounds: int = 0
    rebounds: int = 0
    assists: int = 0
    steals: int = 0
    blocks: int = 0
    plus_minus: int = 0
    date: str = ""
    opponent: str = ""
    raw_row_number: int = 0
    has_anomaly: bool = False
    anomaly_notes: list[str] = Field(default_factory=list)


class PlayerSeasonAverage(BaseModel):
    player_num: str
    player_name: str
    games_played: int
    ppg: float
    rpg: float
    apg: float
    topg: float
    spg: float
    bpg: float
    fpg: float
    fg_pct: float | None = None
    three_pct: float | None = None
    ft_pct: float | None = None
    avg_plus_minus: float


class FilmInvestigationLead(BaseModel):
    player_num: str
    player_name: str
    focus_area: str
    reason: str


class GameLedgerEntry(BaseModel):
    game_key: str
    date: str
    opponent: str
    player_count: int
    team_points: int
    team_fg: str
    team_threes: str
    team_ft: str
    team_rebounds: int
    team_off_rebounds: int
    team_turnovers: int
    team_assists: int
    team_steals: int
    team_blocks: int
    team_fouls: int
    players: list[PlayerGameStatRow]
    investigation_leads: list[FilmInvestigationLead]
    issues: list[StatValidationIssue]


class ParsedStatsLedger(BaseModel):
    total_rows: int
    games: list[GameLedgerEntry]
    season_averages: list[PlayerSeasonAverage]
    roster_candidates: list[dict[str, str]]
    issues: list[StatValidationIssue]


# ---------------------------------------------------------------------------
# Swarm Internal Structured Output Schemas (Stages 1–4)
# ---------------------------------------------------------------------------

class KeyValueMetric(BaseModel):
    label: str
    value: str


class DrillBreakdownItem(BaseModel):
    drill: str
    time: str
    team_grade: LetterGrade
    notes: str = ""


class PlayerSighting(BaseModel):
    player_id: str = ""
    player_name: str = "Unconfirmed"
    jersey_seen: str = ""
    jersey_color_seen: str = Field(default="", description="Visible jersey/penny color on this player (e.g., Navy, White, Dark).")
    visual_cue_seen: str = Field(default="", description="Visible tie-breaker cue matched (e.g., white sleeve, neon shoes, tall post).")
    confidence: ConfidenceLevel = "medium"


class ObservedEventSchema(BaseModel):
    segment_id: str = ""
    segment_name: str = ""
    start_ts: str
    end_ts: str
    start_sec: float = 0.0
    end_sec: float = 0.0
    court_side: str = Field(default="", description="left_basket | right_basket | transition | midcourt")
    outcome: Literal["success", "failure", "mixed", "neutral"] = "neutral"
    category: str = "Execution"
    observation: str
    rubric_hits: list[str] = Field(default_factory=list)
    rubric_misses: list[str] = Field(default_factory=list)
    players_involved: list[PlayerSighting] = Field(default_factory=list)
    audio_note: str = ""


class WatcherWindowOutput(BaseModel):
    events: list[ObservedEventSchema] = Field(default_factory=list)
    tempo_notes: str = ""
    communication_notes: str = ""
    recurring_breakdowns: list[str] = Field(default_factory=list)


class ActivePlayInterval(BaseModel):
    start_ts: str = Field(..., description="Start timestamp MM:SS of live basketball action.")
    end_ts: str = Field(..., description="End timestamp MM:SS of live basketball action.")
    label: str = Field(default="Active Play", description="Short segment label (e.g., 1st Quarter, Shell Drill, Scrimmage).")
    suggested_segment_type: Literal["drill", "scrimmage", "game_quarter"] = "game_quarter"


class CoarseActivityScanOutput(BaseModel):
    active_intervals: list[ActivePlayInterval] = Field(default_factory=list)
    skipped_dead_time_summary: str = Field(default="", description="Brief note of skipped dead time (halftime, timeouts, water breaks).")


class TimestampedNote(BaseModel):
    timestamp: str  # e.g. "04:12" or "04:12-04:26"
    note: str
    segment: str = ""
    sentiment: Literal["positive", "growth", "neutral"] = "neutral"


class CategoryGrade(BaseModel):
    category: str
    grade: LetterGrade
    rationale: str = Field(..., description="Crisp coaching rationale (<= 10 words in Clipboard mode).")


class SegmentGradeOutput(BaseModel):
    segment_id: str
    drill_name: str
    segment_type: str
    time_range: str
    team_grade: LetterGrade
    estimated_reps: int = 0
    success_rate_pct: int = -1  # -1 means N/A (e.g. game quarter or scrimmage)
    summary: str = Field(..., description="1-sentence takeaway (<= 18 words in Clipboard mode).")
    strengths: list[TimestampedNote] = Field(default_factory=list, description="Max 2-3 crisp timestamped bullets.")
    weak_points: list[TimestampedNote] = Field(default_factory=list, description="Max 2 crisp timestamped weak points.")
    coaching_adjustments: list[str] = Field(default_factory=list, description="Max 2 concrete coaching adjustments.")


class PlayerReportCardOutput(BaseModel):
    player_id: str
    player_name: str
    jersey_number: str
    overall_grade: LetterGrade
    headline: str = Field(..., description="1 punchy coaching sentence (<= 14 words in Clipboard mode).")
    visibility_confidence: Literal["high", "medium", "low", "insufficient"] = "medium"
    category_grades: list[CategoryGrade] = Field(default_factory=list, description="3 categories max in Clipboard mode.")
    strengths: list[TimestampedNote] = Field(default_factory=list, description="2-3 bullets max, <= 15 words each with [MM:SS].")
    growth_areas: list[TimestampedNote] = Field(default_factory=list, description="2-3 bullets max, <= 15 words each with [MM:SS].")
    stat_summary: list[KeyValueMetric] = Field(default_factory=list)
    drill_breakdown: list[DrillBreakdownItem] = Field(default_factory=list)
    next_step_focus: str = Field(default="", description="1 actionable next-practice cue (<= 18 words).")


class BatchPlayerReportOutput(BaseModel):
    reports: list[PlayerReportCardOutput] = Field(default_factory=list)


class RosterGradeRollup(BaseModel):
    player_id: str
    player_name: str
    jersey_number: str
    overall_grade: LetterGrade
    headline: str = Field(..., description="Short scannable tag (<= 8 words in Clipboard mode).")


class TeamSummaryOutput(BaseModel):
    overall_team_grade: LetterGrade
    executive_summary: str = Field(..., description="2-3 crisp sentences max (<= 55 words in Clipboard mode).")
    segment_grades: list[SegmentGradeOutput] = Field(default_factory=list)
    team_stats_breakdown: list[KeyValueMetric] = Field(default_factory=list)
    top_strengths: list[TimestampedNote] = Field(default_factory=list, description="Exactly 3 crisp bullets with [MM:SS].")
    top_weak_points: list[TimestampedNote] = Field(default_factory=list, description="Exactly 3 crisp bullets with [MM:SS].")
    roster_rollup: list[RosterGradeRollup] = Field(default_factory=list)
    next_practice_plan: list[str] = Field(default_factory=list, description="3 concrete bullets: 'Drill Name (Time) — Exact Fix'.")
    calibration_notes: str = Field(default="", description="1 short sentence confirming grade calibration.")


# ---------------------------------------------------------------------------
# Session & Segment API Schemas
# ---------------------------------------------------------------------------

class SegmentInput(BaseModel):
    start_ts: str
    end_ts: str
    segment_type: SegmentType = "drill"
    drill_template_id: str | None = None
    drill_name: str
    prompt: str = ""
    court_zone: CourtZone = "full"
    save_to_library: bool = False
    drill_category: str = "Defense"
    scrimmage_teams: dict | None = None


class SessionCreate(BaseModel):
    session_type: SessionType
    title: str
    session_date: str
    opponent: str = ""
    coach_email: str = ""
    our_jersey_color: str = ""
    opponent_jersey_color: str = ""
    first_half_basket: str = ""
    segments: list[SegmentInput] = Field(default_factory=list)
    official_stats: dict | None = None


class SegmentOut(BaseModel):
    id: str
    sort_order: int
    start_ts: str
    end_ts: str
    segment_type: str
    drill_template_id: str | None
    drill_name: str
    prompt: str
    court_zone: str
    scrimmage_teams_json: dict | None = None
    grade_json: dict | None

    model_config = {"from_attributes": True}


class ReportCardOut(BaseModel):
    id: str
    player_id: str
    player_name: str
    jersey_number: str
    overall_grade: str
    report_json: dict
    coach_notes: str
    google_doc_id: str
    google_doc_url: str

    model_config = {"from_attributes": True}


class SessionListItem(BaseModel):
    id: str
    session_type: str
    title: str
    session_date: str
    opponent: str
    status: str
    progress_pct: int
    execution_mode: str
    estimated_cost_usd: float
    cost_incomplete: bool = False
    overall_team_grade: str = ""
    drive_folder_url: str = ""
    created_at: dt.datetime


class SessionDetailOut(BaseModel):
    id: str
    session_type: str
    title: str
    session_date: str
    opponent: str
    coach_email: str
    our_jersey_color: str = ""
    opponent_jersey_color: str = ""
    first_half_basket: str = ""
    video_filename: str
    gcs_uri: str = ""
    duration_sec: float
    status: str
    progress_pct: int
    status_message: str
    error_message: str
    execution_mode: str
    estimated_cost_usd: float
    cost_incomplete: bool = False
    official_stats_json: dict | None
    team_summary_json: dict | None
    drive_folder_id: str
    drive_folder_url: str
    team_summary_doc_url: str
    email_sent_at: dt.datetime | None
    created_at: dt.datetime
    segments: list[SegmentOut] = Field(default_factory=list)
    report_cards: list[ReportCardOut] = Field(default_factory=list)

    model_config = {"from_attributes": True}


class VideoUrlImportRequest(BaseModel):
    video_url: str = Field(..., min_length=8)


class VideoImportJobStatus(BaseModel):
    job_id: str
    session_id: str
    status: Literal["running", "ready", "failed"]
    progress_pct: int = 0
    bytes_transferred: int = 0
    total_bytes: int = 0
    message: str = ""
    error: str | None = None
    gcs_uri: str = ""
    video_filename: str = ""
    duration_sec: float = 0.0


class GcsUploadUrlRequest(BaseModel):
    filename: str = Field(..., min_length=1, max_length=255)
    content_type: str = "video/mp4"


class GcsUploadUrlResponse(BaseModel):
    upload_url: str
    gcs_uri: str
    blob_name: str
    filename: str


class GcsUploadCompleteRequest(BaseModel):
    gcs_uri: str = Field(..., min_length=6)
    filename: str = Field(..., min_length=1, max_length=255)


class CoachNotesUpdate(BaseModel):
    coach_notes: str
    overall_grade: LetterGrade | None = None


class CostEstimateRequest(BaseModel):
    session_type: SessionType
    total_active_minutes: float
    active_player_count: int = 12


class CostEstimateResponse(BaseModel):
    active_minutes: float
    estimated_flash_usd: float
    estimated_pro_usd: float
    estimated_total_usd: float
    window_count: int
    notes: str
    cost_incomplete: bool = False
    unknown_models: list[str] = []


# ---------------------------------------------------------------------------
# Opponent Scout Schemas (Hudl Fan Stream Ingestion & Configurable Scouting)
# ---------------------------------------------------------------------------

ScoutEventType = Literal[
    "two_pt_make",
    "two_pt_miss",
    "three_pt_make",
    "three_pt_miss",
    "ft_make",
    "ft_miss",
    "offensive_rebound",
    "defensive_rebound",
    "turnover",
    "steal",
    "assist",
]
TeamSide = Literal["team_a", "team_b"]
FocusTargetTeam = Literal["both", "team_a", "team_b"]


class ScoutFocusTemplateCreate(BaseModel):
    name: str = Field(..., min_length=1, max_length=140)
    description: str = Field(default="", max_length=260)
    prompt_instructions: str = Field(default="", max_length=1200)
    default_enabled: bool = False


class ScoutFocusTemplateOut(BaseModel):
    id: str
    slug: str
    name: str
    description: str
    prompt_instructions: str
    is_builtin: bool
    default_enabled: bool
    sort_order: int

    model_config = {"from_attributes": True}


class HudlStreamVariant(BaseModel):
    width: int = 0
    height: int = 0
    bandwidth: int = 0
    url: str


class HudlStreamInspectRequest(BaseModel):
    hudl_url: str = Field(..., min_length=8)


class HudlStreamInspectResponse(BaseModel):
    hudl_url: str
    source_kind: Literal["hudl_fan", "vcloud", "hls", "direct_mp4"] = "hudl_fan"
    broadcast_id: str = ""
    title: str = ""
    site_name: str = ""
    game_date: str = ""
    status: str = ""
    duration_sec: float = 0.0
    width: int = 0
    height: int = 0
    resolved_stream_url: str = ""
    poster_url: str = ""
    suggested_team_a: str = ""
    suggested_team_b: str = ""
    requires_login: bool = False
    is_paywalled: bool = False
    geoblocked: bool = False
    warning: str = ""
    variants: list[HudlStreamVariant] = Field(default_factory=list)


VALID_SCOUT_PERIODS = {"Q1", "Q2", "Q3", "Q4", "OT"}
VALID_SHOT_ZONES = {"rim_paint", "mid_range", "three_pt"}
VALID_PLAY_CONTEXTS = {"transition", "half_court", "second_chance", "blob_slob", "press_break"}
VALID_SCOREBOARD_SIDES = {"team_a", "team_b"}


class OpponentScoutEvent(BaseModel):
    timestamp: str = Field(..., description="Timestamp MM:SS or H:MM:SS within the analyzed video.")
    timestamp_sec: float = 0.0
    team: TeamSide = Field(..., description="team_a or team_b")
    event_type: ScoutEventType
    player_jersey: str = Field(
        default="",
        description="Digits-only jersey number (e.g. '14', '0', '00'). Populate whenever readable on shots, rebounds, assists, steals, and turnovers.",
    )
    jersey_color_seen: str = Field(
        default="",
        description="Uniform jersey color visibly worn by this player (e.g. 'White', 'Blue', 'Red').",
    )
    period: str = Field(
        default="",
        description="Game period if readable on scoreboard ('Q1', 'Q2', 'Q3', 'Q4', or 'OT'), otherwise empty string ''.",
    )
    shot_zone: str = Field(
        default="",
        description="For field goal attempts: 'rim_paint' (layup/dunk/paint), 'mid_range' (2PT outside paint), or 'three_pt' (3PT attempt); otherwise empty string ''.",
    )
    play_context: str = Field(
        default="",
        description="Possession context when clear: 'transition', 'half_court', 'second_chance', 'blob_slob', or 'press_break'; otherwise empty string ''.",
    )
    confidence: ConfidenceLevel = "medium"
    description: str = Field(default="", description="Concise play description (<= 12 words, no repetition).")

    @field_validator("period", mode="before")
    @classmethod
    def _normalize_period(cls, v: object) -> str:
        s = str(v or "").strip().upper()
        if not s or s in {"UNKNOWN", "NONE", "N/A", "NA"}:
            return ""
        aliases = {
            "1": "Q1", "1ST": "Q1", "1Q": "Q1", "QTR1": "Q1", "QTR 1": "Q1",
            "2": "Q2", "2ND": "Q2", "2Q": "Q2", "QTR2": "Q2", "QTR 2": "Q2",
            "3": "Q3", "3RD": "Q3", "3Q": "Q3", "QTR3": "Q3", "QTR 3": "Q3",
            "4": "Q4", "4TH": "Q4", "4Q": "Q4", "QTR4": "Q4", "QTR 4": "Q4",
            "OVERTIME": "OT", "OT1": "OT", "OT2": "OT", "2OT": "OT",
        }
        s = aliases.get(s, s)
        return s if s in VALID_SCOUT_PERIODS else ""

    @field_validator("shot_zone", mode="before")
    @classmethod
    def _normalize_shot_zone(cls, v: object) -> str:
        s = str(v or "").strip().lower().replace("-", "_").replace(" ", "_")
        if not s or s in {"unknown", "none", "n/a", "na"}:
            return ""
        aliases = {
            "rim": "rim_paint", "paint": "rim_paint", "layup": "rim_paint", "dunk": "rim_paint",
            "midrange": "mid_range", "mid": "mid_range", "two_pt": "mid_range",
            "3pt": "three_pt", "three": "three_pt", "three_pointer": "three_pt",
        }
        s = aliases.get(s, s)
        return s if s in VALID_SHOT_ZONES else ""

    @field_validator("play_context", mode="before")
    @classmethod
    def _normalize_play_context(cls, v: object) -> str:
        s = str(v or "").strip().lower().replace("-", "_").replace(" ", "_")
        if not s or s in {"unknown", "none", "n/a", "na"}:
            return ""
        aliases = {
            "fast_break": "transition", "fastbreak": "transition",
            "halfcourt": "half_court", "set": "half_court",
            "putback": "second_chance", "2nd_chance": "second_chance",
            "blob": "blob_slob", "slob": "blob_slob", "inbound": "blob_slob",
            "press": "press_break",
        }
        s = aliases.get(s, s)
        return s if s in VALID_PLAY_CONTEXTS else ""


class DefenseSchemeObservation(BaseModel):
    timestamp: str = Field(..., description="Timestamp MM:SS when defensive alignment/press is observed.")
    timestamp_sec: float = 0.0
    team: TeamSide = Field(..., description="Defending team running this scheme (team_a or team_b).")
    scheme_name: str = Field(
        ...,
        description="Canonical defense name (e.g., 'Man-to-Man', '2-3 Zone', '3-2 Zone', '1-3-1 Zone', '2-2-1 Press', '1-2-2 Press', 'Full-Court Man Press', 'Box-and-1').",
    )
    trigger_or_context: str = Field(
        default="",
        description="Short context or trigger (<= 8 words, e.g., 'After made free throw', 'Half-court base').",
    )
    notes: str = Field(default="", description="Brief tactical detail (<= 12 words).")


class FocusObservation(BaseModel):
    timestamp: str = Field(..., description="Timestamp MM:SS of the observed action.")
    timestamp_sec: float = 0.0
    team: TeamSide = Field(..., description="team_a or team_b")
    focus_key: str = Field(..., description="Focus slug or 'custom_notes' matching the requested focus topic.")
    observation: str = Field(..., description="Concise film-backed observation (<= 15 words) including jersey #s when visible.")


class OpponentWatcherWindowOutput(BaseModel):
    events: list[OpponentScoutEvent] = Field(default_factory=list)
    defense_observations: list[DefenseSchemeObservation] = Field(default_factory=list)
    focus_observations: list[FocusObservation] = Field(default_factory=list)
    team_a_observed_color: str = Field(default="", description="1-2 word jersey color (e.g., 'White', 'Navy').")
    team_b_observed_color: str = Field(default="", description="1-2 word jersey color (e.g., 'Red', 'Black').")
    scoreboard_visible: bool = Field(
        default=False,
        description="True if an on-screen scoreboard or score bug showing both teams' scores is readable in this clip.",
    )
    scoreboard_left_team: str = Field(
        default="",
        description="Which team occupies the LEFT (or TOP) slot on the on-screen scoreboard ('team_a' or 'team_b'), or empty string '' if unreadable.",
    )
    scoreboard_start_team_a: int | None = Field(
        default=None,
        description="Team A score on the scoreboard at the START of this clip (first readable frame), or null if unreadable.",
    )
    scoreboard_start_team_b: int | None = Field(
        default=None,
        description="Team B score on the scoreboard at the START of this clip (first readable frame), or null if unreadable.",
    )
    scoreboard_end_team_a: int | None = Field(
        default=None,
        description="Team A score on the scoreboard at the END of this clip (last readable frame), or null if unreadable.",
    )
    scoreboard_end_team_b: int | None = Field(
        default=None,
        description="Team B score on the scoreboard at the END of this clip (last readable frame), or null if unreadable.",
    )
    scoreboard_period_end: str = Field(
        default="",
        description="Short period/quarter label at end of clip if shown on scoreboard (e.g., 'Q1', 'Q2', 'Q4', 'OT', 'Final').",
    )

    @field_validator("scoreboard_left_team", mode="before")
    @classmethod
    def _normalize_scoreboard_left_team(cls, v: object) -> str:
        s = str(v or "").strip().lower()
        return s if s in VALID_SCOREBOARD_SIDES else ""


class ThreePointShooterStat(BaseModel):
    jersey_number: str
    player_name: str = ""
    three_pt_made: int
    three_pt_attempted: int
    three_pt_pct: float
    made_timestamps: list[str] = Field(default_factory=list)
    miss_timestamps: list[str] = Field(default_factory=list)


class TopScorerStat(BaseModel):
    jersey_number: str
    player_name: str = ""
    points: int
    two_pt_made: int = 0
    two_pt_attempted: int = 0
    three_pt_made: int = 0
    three_pt_attempted: int = 0
    ft_made: int = 0
    ft_attempted: int = 0
    scoring_timestamps: list[str] = Field(default_factory=list)


class TopRebounderStat(BaseModel):
    jersey_number: str
    player_name: str = ""
    total_rebounds: int
    offensive_rebounds: int = 0
    defensive_rebounds: int = 0
    rebound_timestamps: list[str] = Field(default_factory=list)


class PlayerBoxStat(BaseModel):
    jersey_number: str
    player_name: str = ""
    position: str = ""
    points: int = 0
    two_pt_made: int = 0
    two_pt_attempted: int = 0
    three_pt_made: int = 0
    three_pt_attempted: int = 0
    fg_made: int = 0
    fg_attempted: int = 0
    fg_pct: float | None = None
    three_pt_pct: float | None = None
    ft_made: int = 0
    ft_attempted: int = 0
    ft_pct: float | None = None
    total_rebounds: int = 0
    offensive_rebounds: int = 0
    defensive_rebounds: int = 0
    assists: int = 0
    steals: int = 0
    turnovers: int = 0
    efg_pct: float | None = None
    key_timestamps: list[str] = Field(default_factory=list)
    roster_warning: str = ""


class QuarterScoreRow(BaseModel):
    period: str
    team_a_points: int = 0
    team_b_points: int = 0


class DefenseSchemeSummary(BaseModel):
    scheme_name: str
    occurrences: int
    estimated_share_pct: float
    timestamps: list[str] = Field(default_factory=list)
    notes: list[str] = Field(default_factory=list)


class FocusFinding(BaseModel):
    focus_key: str = Field(..., description="Slug of the focus module or 'custom_notes'.")
    focus_title: str = Field(..., description="Human-readable heading for this focus.")
    summary: str = Field(..., description="Concise coaching takeaway for this focus.")
    team_a_notes: list[str] = Field(default_factory=list, description="Film-backed bullets for Team A with [MM:SS] timestamps.")
    team_b_notes: list[str] = Field(default_factory=list, description="Film-backed bullets for Team B with [MM:SS] timestamps.")
    timestamps: list[str] = Field(default_factory=list, description="Key [MM:SS] timestamps for this focus.")


class TeamBoxStats(BaseModel):
    team_key: TeamSide
    team_name: str
    jersey_color: str = ""
    points: int = 0
    two_pt_made: int = 0
    two_pt_attempted: int = 0
    two_pt_pct: float | None = None
    three_pt_made: int = 0
    three_pt_attempted: int = 0
    three_pt_pct: float | None = None
    ft_made: int = 0
    ft_attempted: int = 0
    ft_pct: float | None = None
    total_rebounds: int = 0
    offensive_rebounds: int = 0
    defensive_rebounds: int = 0
    turnovers: int = 0
    steals: int = 0
    assists: int = 0
    # Deterministic Four Factors & Efficiency
    efg_pct: float | None = None
    ts_pct: float | None = None
    three_pt_rate: float | None = None
    ft_rate: float | None = None
    oreb_pct: float | None = None
    tov_pct: float | None = None
    ast_pct: float | None = None
    est_possessions: float = 0.0
    ppp: float | None = None
    # Shot zone & play context splits
    rim_paint_made: int = 0
    rim_paint_attempted: int = 0
    rim_paint_pct: float | None = None
    mid_range_made: int = 0
    mid_range_attempted: int = 0
    mid_range_pct: float | None = None
    transition_points: int = 0
    second_chance_points: int = 0
    blob_slob_points: int = 0
    # Individual player breakdowns
    unattributed_points: int = 0
    player_box_score: list[PlayerBoxStat] = Field(default_factory=list)
    three_pt_shooters: list[ThreePointShooterStat] = Field(default_factory=list)
    unattributed_three_pt_made: int = 0
    unattributed_three_pt_attempted: int = 0
    top_scorers: list[TopScorerStat] = Field(default_factory=list)
    top_rebounders: list[TopRebounderStat] = Field(default_factory=list)
    defenses_run: list[DefenseSchemeSummary] = Field(default_factory=list)


class ScoreboardWindowAudit(BaseModel):
    window_index: int
    start_ts: str
    end_ts: str
    start_sec: float = 0.0
    end_sec: float = 0.0
    scoreboard_start_a: int | None = None
    scoreboard_end_a: int | None = None
    scoreboard_start_b: int | None = None
    scoreboard_end_b: int | None = None
    expected_delta_a: int = 0
    expected_delta_b: int = 0
    charted_delta_a: int = 0
    charted_delta_b: int = 0
    diff_a: int = 0
    diff_b: int = 0
    rewatched: bool = False
    note: str = ""


class ScoreboardVerification(BaseModel):
    status: Literal["verified", "close", "mismatch", "no_scoreboard"] = "no_scoreboard"
    source: Literal["video_scoreboard", "coach_override", "none"] = "none"
    scoreboard_team_a: int | None = None
    scoreboard_team_b: int | None = None
    scoreboard_start_team_a: int | None = None
    scoreboard_start_team_b: int | None = None
    charted_team_a: int = 0
    charted_team_b: int = 0
    delta_team_a: int = 0
    delta_team_b: int = 0
    windows_checked: int = 0
    windows_rewatched: int = 0
    gaps_backfilled: int = 0
    failed_windows: int = 0
    summary: str = ""
    unresolved_windows: list[ScoreboardWindowAudit] = Field(default_factory=list)


class OpponentScoutingBriefOutput(BaseModel):
    executive_summary: str = Field(..., description="2-3 concise sentences summarizing the matchup and stat drivers.")
    team_a_tendencies: list[str] = Field(default_factory=list, description="2-4 concise observations on Team A.")
    team_b_tendencies: list[str] = Field(default_factory=list, description="2-4 concise observations on Team B.")
    perimeter_threat_notes: list[str] = Field(
        default_factory=list,
        description="Specific closeout/scouting notes calling out identified 3PT shooters by jersey # and team (when 3PT Shooters focus is enabled).",
    )
    game_plan_keys: list[str] = Field(default_factory=list, description="3 concrete defensive/offensive keys for facing the scouted team(s).")
    focus_findings: list[FocusFinding] = Field(
        default_factory=list,
        description="Dedicated film-backed answers for each selected tactical/custom focus and general focus notes.",
    )


class OpponentScoutReportOutput(BaseModel):
    team_a: TeamBoxStats
    team_b: TeamBoxStats
    quarter_scores: list[QuarterScoreRow] = Field(default_factory=list)
    scouting_brief: OpponentScoutingBriefOutput
    scoreboard_verification: ScoreboardVerification | None = None
    focus_target_team: FocusTargetTeam = "both"
    selected_focus_keys: list[str] = Field(default_factory=list)
    selected_focus_labels: list[str] = Field(default_factory=list)
    custom_focus_notes: str = ""
    total_events_logged: int = 0
    windows_analyzed: int = 0


class OpponentScoutCreate(BaseModel):
    title: str = Field(..., min_length=1, max_length=240)
    game_date: str = ""
    hudl_url: str = ""
    team_a_name: str = Field(..., min_length=1, max_length=140)
    team_a_color: str = ""
    team_a_roster_text: str = ""
    team_b_name: str = Field(..., min_length=1, max_length=140)
    team_b_color: str = ""
    team_b_roster_text: str = ""
    start_ts: str = ""
    end_ts: str = ""
    focus_target_team: FocusTargetTeam = "both"
    selected_focuses: list[str] | None = None
    custom_focus_notes: str = ""
    official_score_team_a: int | None = None
    official_score_team_b: int | None = None


class OpponentScoutFocusUpdate(BaseModel):
    focus_target_team: FocusTargetTeam = "both"
    selected_focuses: list[str] = Field(default_factory=list)
    custom_focus_notes: str = ""
    team_a_roster_text: str | None = None
    team_b_roster_text: str | None = None


class OpponentScoutOfficialScoreUpdate(BaseModel):
    official_score_team_a: int | None = Field(default=None, ge=0, le=250)
    official_score_team_b: int | None = Field(default=None, ge=0, le=250)


class OpponentScoutEventsUpdate(BaseModel):
    events: list[OpponentScoutEvent] = Field(default_factory=list)


class OpponentScoutListItem(BaseModel):
    id: str
    title: str
    game_date: str
    hudl_url: str
    team_a_name: str
    team_b_name: str
    status: str
    progress_pct: int
    execution_mode: str
    duration_sec: float
    focus_target_team: str = "both"
    selected_focuses: list[str] = Field(default_factory=list)
    team_a_two_pt_pct: float | None = None
    team_a_three_pt_pct: float | None = None
    team_b_two_pt_pct: float | None = None
    team_b_three_pt_pct: float | None = None
    total_three_pt_shooters: int = 0
    created_at: dt.datetime


class OpponentScoutDetailOut(BaseModel):
    id: str
    title: str
    game_date: str
    hudl_url: str
    resolved_stream_url: str
    broadcast_id: str
    team_a_name: str
    team_a_color: str
    team_a_roster_text: str = ""
    team_b_name: str
    team_b_color: str
    team_b_roster_text: str = ""
    start_ts: str
    end_ts: str
    focus_target_team: str = "both"
    selected_focuses_json: list[str] | None = None
    custom_focus_notes: str = ""
    official_score_team_a: int | None = None
    official_score_team_b: int | None = None
    video_filename: str
    gcs_uri: str
    has_playable_video: bool = False
    duration_sec: float
    status: str
    progress_pct: int
    status_message: str
    error_message: str
    execution_mode: str
    estimated_cost_usd: float = 0.0
    cost_incomplete: bool = False
    events_json: list[dict] | None = None
    report_json: dict | None = None
    drive_folder_url: str
    google_doc_url: str
    created_at: dt.datetime
    updated_at: dt.datetime

    model_config = {"from_attributes": True}


class OpponentProfileListItem(BaseModel):
    team_name: str
    normalized_name: str
    games_scouted: int
    latest_game_date: str = ""
    avg_points: float = 0.0
    two_pt_pct: float | None = None
    three_pt_pct: float | None = None
    ft_pct: float | None = None
    efg_pct: float | None = None
    ppp: float | None = None
    top_defense: str = ""


class OpponentProfileGameRow(BaseModel):
    scout_id: str
    title: str
    game_date: str = ""
    opponent_name: str = ""
    team_points: int = 0
    opponent_points: int = 0
    two_pt_pct: float | None = None
    three_pt_pct: float | None = None
    efg_pct: float | None = None
    ppp: float | None = None


class OpponentProfilePlayerStat(BaseModel):
    jersey_number: str
    player_name: str = ""
    games_played: int = 0
    total_points: int = 0
    ppg: float = 0.0
    two_pt_made: int = 0
    two_pt_attempted: int = 0
    three_pt_made: int = 0
    three_pt_attempted: int = 0
    three_pt_pct: float | None = None
    ft_made: int = 0
    ft_attempted: int = 0
    total_rebounds: int = 0
    rpg: float = 0.0
    assists: int = 0
    steals: int = 0
    turnovers: int = 0


class OpponentProfileDetailOut(BaseModel):
    team_name: str
    normalized_name: str
    games_scouted: int
    total_points: int = 0
    avg_points: float = 0.0
    two_pt_made: int = 0
    two_pt_attempted: int = 0
    two_pt_pct: float | None = None
    three_pt_made: int = 0
    three_pt_attempted: int = 0
    three_pt_pct: float | None = None
    ft_made: int = 0
    ft_attempted: int = 0
    ft_pct: float | None = None
    total_rebounds: int = 0
    offensive_rebounds: int = 0
    defensive_rebounds: int = 0
    assists: int = 0
    steals: int = 0
    turnovers: int = 0
    efg_pct: float | None = None
    ts_pct: float | None = None
    three_pt_rate: float | None = None
    ft_rate: float | None = None
    oreb_pct: float | None = None
    tov_pct: float | None = None
    ast_pct: float | None = None
    est_possessions: float = 0.0
    ppp: float | None = None
    rim_paint_made: int = 0
    rim_paint_attempted: int = 0
    rim_paint_pct: float | None = None
    mid_range_made: int = 0
    mid_range_attempted: int = 0
    mid_range_pct: float | None = None
    transition_points: int = 0
    second_chance_points: int = 0
    blob_slob_points: int = 0
    defenses_run: list[DefenseSchemeSummary] = Field(default_factory=list)
    three_pt_shooters: list[OpponentProfilePlayerStat] = Field(default_factory=list)
    player_box_score: list[OpponentProfilePlayerStat] = Field(default_factory=list)
    games: list[OpponentProfileGameRow] = Field(default_factory=list)


# ---------------------------------------------------------------------------
# Live Game Watcher & Automated XLSX Stat Exporter Schemas
# ---------------------------------------------------------------------------

LivePbPEventName = Literal[
    "Score 2",
    "Attempt 2",
    "Score 3",
    "Attempt 3",
    "Score FT",
    "Free throw",
    "Offensive Rebound",
    "Defensive Rebound",
    "Assist",
    "Steal",
    "Block",
    "Turnover",
    "Foul",
    "Timeout",
    "Coming in",
    "Going out",
]

LiveTeamSide = Literal["our_team", "opponent"]

LiveStateLabel = Literal[
    "pre_game_warmup",
    "tip_off_started",
    "live_play",
    "quarter_break",
    "halftime_break",
    "second_half_started",
    "game_ended_final",
    "stream_idle",
]

LiveChunkPhaseSignal = Literal[
    "live_play",
    "quarter_end",
    "halftime_start",
    "game_end_tied",
    "game_end_final",
]

VALID_LIVE_SCOREBOARD_SIDES = {"our_team", "opponent"}


class LiveStateCheckOutput(BaseModel):
    """Tier A lightweight state-detector output (gemini_lite_model, 1 FPS) during warmups & halftime."""

    game_state: LiveStateLabel = Field(
        ...,
        description=(
            "Visual classification of this clip: 'pre_game_warmup' (shootaround/warmups/anthem/empty court before tip), "
            "'tip_off_started' (referees in stripes at center circle tossing jump ball or immediate opening 5v5 possession), "
            "'live_play' (active 5v5 officiated game play with 1 ball and refs), "
            "'quarter_break' (short 1-min break between Q1-Q2 or Q3-Q4), "
            "'halftime_break' (Q2 buzzer/halftime — INCLUDING boys shooting around, layup lines, or multiple basketballs on court!), "
            "'second_half_started' (referees checking ball inbounds & 5v5 officiated Q3/2nd-half possession begins), "
            "'game_ended_final' (Q4/OT final buzzer with handshake line, teams exiting floor, or scoreboard reading FINAL), "
            "'stream_idle' (static graphic, black screen, or broadcast splash)."
        ),
    )
    confidence: ConfidenceLevel = "medium"
    transition_offset_sec: float = Field(
        default=0.0,
        description="Seconds from start of this clip when tip-off, 2nd-half start, or final buzzer occurs (0.0 if none).",
    )
    multiple_balls_or_shootaround: bool = Field(
        default=False,
        description="True if multiple basketballs, layup lines, or uncontested warmup shooting is visible.",
    )
    referees_officiating_5v5: bool = Field(
        default=False,
        description="True ONLY if striped referees are actively officiating a 5v5 live game possession with one ball.",
    )
    scoreboard_period: str = Field(
        default="",
        description="Readable period on scoreboard (e.g., '1', 'Q1', '2', 'HALF', '3', 'Q3', '4', 'OT', 'FINAL'), or empty string ''.",
    )
    scoreboard_clock: str = Field(
        default="",
        description="Readable game clock on scoreboard (e.g., '7:42', '0:00', '10:00'), or empty string ''.",
    )
    scoreboard_our_score: int | None = Field(default=None, description="Our team's visible score on scoreboard, or null.")
    scoreboard_opp_score: int | None = Field(default=None, description="Opponent's visible score on scoreboard, or null.")
    scoreboard_left_team: str = Field(
        default="",
        description="Which team is on the LEFT (or TOP) of scoreboard: 'our_team' or 'opponent', or empty string '' if unreadable.",
    )
    reason: str = Field(default="", description="Brief visual rationale (<= 18 words).")

    @field_validator("scoreboard_left_team", mode="before")
    @classmethod
    def _normalize_left_team(cls, v: object) -> str:
        s = str(v or "").strip().lower()
        return s if s in VALID_LIVE_SCOREBOARD_SIDES else ""


class LivePbPEvent(BaseModel):
    """Single play-by-play event charted by Tier B Live Stat Tracker."""

    offset_sec: float = Field(
        default=0.0,
        description="Seconds from the start of THIS clip when the event occurs.",
    )
    event: LivePbPEventName = Field(
        ...,
        description=(
            "Exact PlayByPlay event label: 'Score 2' (made 2PT), 'Attempt 2' (MISSED 2PT), "
            "'Score 3' (made 3PT), 'Attempt 3' (MISSED 3PT), 'Score FT' (made FT), 'Free throw' (MISSED FT), "
            "'Offensive Rebound', 'Defensive Rebound', 'Assist', 'Steal', 'Block', 'Turnover', 'Foul', "
            "'Timeout', 'Coming in', or 'Going out'."
        ),
    )
    team_side: LiveTeamSide = Field(..., description="'our_team' or 'opponent'")
    player_jersey: str = Field(
        default="",
        description=(
            "Digits-only jersey number (e.g., '24', '2', '14') for our_team events whenever readable. "
            "Leave empty '' for opponent team-level events or team rebounds/timeouts."
        ),
    )
    jersey_color_seen: str = Field(default="", description="Observed jersey color of the player involved.")
    period: int = Field(default=1, description="Quarter number: 1, 2, 3, 4, or 5 for OT.")
    game_clock_remaining: str = Field(
        default="",
        description="On-screen countdown game clock M:SS when this event happened (e.g., '7:42'), or empty string '' if unreadable.",
    )
    confidence: ConfidenceLevel = "medium"
    notes: str = Field(default="", description="Short play note (<= 10 words).")

    @field_validator("period", mode="before")
    @classmethod
    def _normalize_period(cls, v: object) -> int:
        if isinstance(v, int):
            return max(1, min(6, v))
        s = str(v or "1").strip().upper()
        if "OT" in s:
            return 5
        digits = "".join(ch for ch in s if ch.isdigit())
        if digits:
            return max(1, min(6, int(digits[0])))
        return 1


class LiveChunkStatOutput(BaseModel):
    """Tier B live stat-tracker output (gemini_flash_model, 2 FPS, HIGH res) for active game chunks."""

    events: list[LivePbPEvent] = Field(default_factory=list)
    active_lineup_jerseys: list[str] = Field(
        default_factory=list,
        description="Up to 5 digits-only jersey numbers of our_team players visibly on the court at the END of this clip.",
    )
    phase_signal: LiveChunkPhaseSignal = Field(
        default="live_play",
        description=(
            "'live_play' during active game, 'quarter_end' if Q1 or Q3 ended, "
            "'halftime_start' if Q2 ended / halftime began, "
            "'game_end_tied' if Q4/OT buzzer sounded with tied score (going to OT), "
            "'game_end_final' if Q4/OT ended with uneven score / handshake line / FINAL."
        ),
    )
    current_period: int = Field(default=1, description="Current quarter at end of clip (1, 2, 3, 4, or 5 for OT).")
    scoreboard_visible: bool = Field(default=False)
    scoreboard_left_team: str = Field(
        default="",
        description="Which team is on the LEFT (or TOP) of scoreboard: 'our_team' or 'opponent', or empty string ''.",
    )
    scoreboard_start_our: int | None = Field(default=None)
    scoreboard_start_opp: int | None = Field(default=None)
    scoreboard_end_our: int | None = Field(default=None)
    scoreboard_end_opp: int | None = Field(default=None)
    game_clock_end: str = Field(
        default="",
        description="On-screen game clock remaining at END of clip (e.g. '4:15', '0:00'), or empty string ''.",
    )
    handshake_or_exit_visible: bool = Field(
        default=False,
        description="True ONLY if post-game handshake line or teams leaving court after final buzzer is clearly visible.",
    )

    @field_validator("scoreboard_left_team", mode="before")
    @classmethod
    def _normalize_left_team(cls, v: object) -> str:
        s = str(v or "").strip().lower()
        return s if s in VALID_LIVE_SCOREBOARD_SIDES else ""

    @field_validator("current_period", mode="before")
    @classmethod
    def _normalize_period(cls, v: object) -> int:
        if isinstance(v, int):
            return max(1, min(6, v))
        s = str(v or "1").strip().upper()
        if "OT" in s:
            return 5
        digits = "".join(ch for ch in s if ch.isdigit())
        if digits:
            return max(1, min(6, int(digits[0])))
        return 1


class LiveStreamInspectRequest(BaseModel):
    stream_url: str = Field(..., min_length=8)


class LiveStreamInspectResponse(BaseModel):
    stream_url: str
    source_kind: str = "hudl_fan"  # hudl_fan | hudl_schedule | youtube_live | youtube_vod | hls | direct_mp4
    title: str = ""
    suggested_file_prefix: str = ""
    game_date: str = ""
    scheduled_start_at: str = ""  # ISO datetime if stream has a scheduled broadcast start time
    status: str = ""
    is_live: bool = False
    is_upcoming: bool = False
    duration_sec: float = 0.0
    resolved_stream_url: str = ""
    suggested_our_team: str = ""
    suggested_opponent: str = ""
    warning: str = ""


class LiveGameCreate(BaseModel):
    stream_url: str = Field(..., min_length=8)
    title: str = Field(default="", max_length=240)
    file_prefix: str = Field(default="", max_length=120)
    game_date: str = Field(default="", max_length=32)
    scheduled_start_at: str = Field(
        default="",
        max_length=64,
        description="Optional scheduled tip-off datetime (ISO 'YYYY-MM-DDTHH:MM' in timezone_name, or ISO UTC with Z/offset). Leave blank to start immediately.",
    )
    our_team_name: str = Field(..., min_length=1, max_length=140)
    our_jersey_color: str = Field(..., min_length=1, max_length=48)
    opponent_name: str = Field(..., min_length=1, max_length=140)
    opponent_jersey_color: str = Field(..., min_length=1, max_length=48)
    quarter_length_min: int = Field(default=8, ge=4, le=20)
    timezone_name: str = Field(default="America/Chicago", max_length=64)
    starting_five: list[str] = Field(default_factory=list)
    auto_upload_drive: bool = True


class LiveGamePhaseOverrideRequest(BaseModel):
    action: Literal["start_now", "mark_tipoff", "mark_halftime", "resume_play", "end_and_export", "stop"]
    period: int | None = Field(default=None, ge=1, le=6)


class LiveGameJerseyUpdateItem(BaseModel):
    player_id: str
    game_jersey: str = Field(..., min_length=1, max_length=12)


class LiveGameJerseysUpdateRequest(BaseModel):
    updates: list[LiveGameJerseyUpdateItem] = Field(..., min_length=1)


class LivePbPEventMutation(BaseModel):
    event: LivePbPEventName
    player: str = Field(default="", max_length=140)
    team_side: LiveTeamSide = "our_team"
    player_jersey: str = Field(default="", max_length=12)
    period: int = Field(default=1, ge=1, le=6)
    game_time: str = Field(default="0:00", max_length=16)
    date_time: str = Field(default="", max_length=32)
    notes: str = Field(default="", max_length=240)


class LiveGameListItem(BaseModel):
    id: str
    title: str
    file_prefix: str
    game_date: str
    scheduled_start_at: dt.datetime | None = None
    source_kind: str
    is_live_stream: bool
    our_team_name: str
    our_jersey_color: str
    opponent_name: str
    opponent_jersey_color: str
    status: str
    phase: str
    current_period: int
    our_score: int
    opponent_score: int
    chunks_processed: int
    live_chunks_charted: int
    ignored_warmup_chunks: int
    estimated_cost_usd: float
    cost_incomplete: bool = False
    execution_mode: str
    box_xlsx_filename: str
    pbp_xlsx_filename: str
    drive_box_file_url: str
    drive_pbp_file_url: str
    created_at: dt.datetime

    model_config = {"from_attributes": True}


class LiveGameDetailOut(BaseModel):
    id: str
    title: str
    file_prefix: str
    game_date: str
    scheduled_start_at: dt.datetime | None = None
    stream_url: str
    source_kind: str
    resolved_stream_url: str
    is_live_stream: bool
    our_team_name: str
    our_jersey_color: str
    opponent_name: str
    opponent_jersey_color: str
    quarter_length_min: int
    timezone_name: str
    starting_five_json: list[str] | None = None
    auto_upload_drive: bool
    status: str
    phase: str
    current_period: int
    our_score: int
    opponent_score: int
    scoreboard_left_team: str
    chunks_processed: int
    live_chunks_charted: int
    ignored_warmup_chunks: int
    estimated_cost_usd: float
    cost_incomplete: bool = False
    execution_mode: str
    tip_off_at: dt.datetime | None = None
    ended_at: dt.datetime | None = None
    status_message: str
    error_message: str
    events_json: list[dict] | None = None
    active_lineup_json: list[str] | None = None
    box_score_json: dict | None = None
    box_xlsx_filename: str
    pbp_xlsx_filename: str
    drive_folder_url: str
    drive_box_file_url: str
    drive_pbp_file_url: str
    drive_upload_error: str
    created_at: dt.datetime
    updated_at: dt.datetime

    model_config = {"from_attributes": True}



