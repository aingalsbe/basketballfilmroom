"""SQLAlchemy ORM models for Roster, Drill Library, Sessions, Segments, and Reports."""

from __future__ import annotations

import datetime as dt
import uuid
from sqlalchemy import (
    Boolean,
    DateTime,
    Float,
    ForeignKey,
    Integer,
    JSON,
    String,
    Text,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship


def _uuid() -> str:
    return str(uuid.uuid4())


def _utcnow() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc)


class Base(DeclarativeBase):
    pass


class AppSetting(Base):
    """Key-value team/app settings editable from the Settings UI."""

    __tablename__ = "app_settings"

    key: Mapped[str] = mapped_column(String(100), primary_key=True)
    value: Mapped[str] = mapped_column(Text, default="")
    updated_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), default=_utcnow, onupdate=_utcnow)


class Player(Base):
    """Canonical player profile supporting separate game vs. practice jersey numbers."""

    __tablename__ = "players"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    full_name: Mapped[str] = mapped_column(String(120), nullable=False)
    position: Mapped[str] = mapped_column(String(32), default="")
    grad_year: Mapped[str] = mapped_column(String(16), default="")
    game_jersey: Mapped[str] = mapped_column(String(12), nullable=False)
    practice_jersey: Mapped[str] = mapped_column(String(12), default="")
    visual_notes: Mapped[str] = mapped_column(Text, default="")
    photo_path: Mapped[str] = mapped_column(Text, default="")
    player_email: Mapped[str] = mapped_column(String(160), default="")
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)
    updated_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), default=_utcnow, onupdate=_utcnow)

    def jersey_for_session(self, session_type: str) -> str:
        if session_type == "practice" and self.practice_jersey.strip():
            return self.practice_jersey.strip()
        return self.game_jersey.strip()


class DrillTemplate(Base):
    """Reusable, versioned Drill Library entry for practices and scrimmages."""

    __tablename__ = "drill_templates"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    name: Mapped[str] = mapped_column(String(140), nullable=False)
    category: Mapped[str] = mapped_column(String(40), default="Defense")  # Defense | Offense | Transition | Shooting | Scrimmage | Special
    segment_type: Mapped[str] = mapped_column(String(24), default="drill")  # drill | scrimmage
    default_prompt: Mapped[str] = mapped_column(Text, nullable=False)
    default_court_zone: Mapped[str] = mapped_column(String(24), default="full")  # full | left_half | right_half
    source_references_json: Mapped[list | None] = mapped_column(JSON, nullable=True)
    version: Mapped[int] = mapped_column(Integer, default=1)
    usage_count: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)
    updated_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), default=_utcnow, onupdate=_utcnow)


class PlaybookEntry(Base):
    """Team-level Playbook / System Knowledge entry learned from YouTube, PDF, Word (.docx), or manual notes."""

    __tablename__ = "playbook_entries"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    title: Mapped[str] = mapped_column(String(180), nullable=False)
    category: Mapped[str] = mapped_column(String(40), default="Philosophy")  # Defense | Offense | Press Break | Transition | Special Situations | Philosophy
    source_type: Mapped[str] = mapped_column(String(24), default="manual")  # youtube | pdf | docx | manual
    source_label: Mapped[str] = mapped_column(Text, default="")
    summary: Mapped[str] = mapped_column(Text, default="")
    key_principles_json: Mapped[list] = mapped_column(JSON, default=list)
    a_grade_indicators_json: Mapped[list] = mapped_column(JSON, default=list)
    red_flag_breakdowns_json: Mapped[list] = mapped_column(JSON, default=list)
    grading_rules: Mapped[str] = mapped_column(Text, default="")
    diagram_count: Mapped[int] = mapped_column(Integer, default=0)
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)
    updated_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), default=_utcnow, onupdate=_utcnow)


class FilmSession(Base):
    """A single Hudl game or practice video analysis session."""

    __tablename__ = "film_sessions"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    session_type: Mapped[str] = mapped_column(String(24), nullable=False)  # game | practice
    title: Mapped[str] = mapped_column(String(200), nullable=False)
    session_date: Mapped[str] = mapped_column(String(32), nullable=False)
    opponent: Mapped[str] = mapped_column(String(160), default="")
    coach_email: Mapped[str] = mapped_column(String(160), default="")

    # Uniform & court orientation grounding (Priority 2)
    our_jersey_color: Mapped[str] = mapped_column(String(48), default="")
    opponent_jersey_color: Mapped[str] = mapped_column(String(48), default="")
    first_half_basket: Mapped[str] = mapped_column(String(24), default="")  # "" | left | right

    # Media metadata + GCS URI + 48h Gemini Files API reuse cache
    video_filename: Mapped[str] = mapped_column(String(255), default="")
    video_path: Mapped[str] = mapped_column(Text, default="")
    gcs_uri: Mapped[str] = mapped_column(Text, default="")
    duration_sec: Mapped[float] = mapped_column(Float, default=0.0)
    gemini_file_name: Mapped[str] = mapped_column(String(200), default="")
    gemini_file_uri: Mapped[str] = mapped_column(Text, default="")
    gemini_file_expires_at: Mapped[dt.datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    # Game official stats snapshot (parsed from GameStats.csv / Sheet)
    official_stats_json: Mapped[dict | None] = mapped_column(JSON, nullable=True)

    # Swarm execution status
    status: Mapped[str] = mapped_column(String(32), default="draft")  # draft | queued | slicing | watching | verifying | grading | synthesizing | ready | failed
    progress_pct: Mapped[int] = mapped_column(Integer, default=0)
    status_message: Mapped[str] = mapped_column(Text, default="")
    error_message: Mapped[str] = mapped_column(Text, default="")
    execution_mode: Mapped[str] = mapped_column(String(24), default="live")  # live | demo
    estimated_cost_usd: Mapped[float] = mapped_column(Float, default=0.0)

    # Stage 2/4 artifacts
    verified_events_json: Mapped[list | None] = mapped_column(JSON, nullable=True)
    team_summary_json: Mapped[dict | None] = mapped_column(JSON, nullable=True)

    # Stage 5 Google Drive delivery links
    drive_folder_id: Mapped[str] = mapped_column(String(120), default="")
    drive_folder_url: Mapped[str] = mapped_column(Text, default="")
    team_summary_doc_url: Mapped[str] = mapped_column(Text, default="")
    email_sent_at: Mapped[dt.datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    created_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)
    updated_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), default=_utcnow, onupdate=_utcnow)

    segments: Mapped[list[SessionSegment]] = relationship(
        "SessionSegment", back_populates="session", cascade="all, delete-orphan", order_by="SessionSegment.sort_order"
    )
    report_cards: Mapped[list[PlayerReportCard]] = relationship(
        "PlayerReportCard", back_populates="session", cascade="all, delete-orphan"
    )


class SessionSegment(Base):
    """Timestamped drill, scrimmage, or quarter block within a session."""

    __tablename__ = "session_segments"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    session_id: Mapped[str] = mapped_column(ForeignKey("film_sessions.id", ondelete="CASCADE"), nullable=False)
    sort_order: Mapped[int] = mapped_column(Integer, default=0)
    start_ts: Mapped[str] = mapped_column(String(16), nullable=False)  # e.g. "01:30" or "00:01:30"
    end_ts: Mapped[str] = mapped_column(String(16), nullable=False)    # e.g. "15:30"
    segment_type: Mapped[str] = mapped_column(String(24), default="drill")  # drill | scrimmage | game_quarter
    drill_template_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    drill_name: Mapped[str] = mapped_column(String(160), nullable=False)
    prompt: Mapped[str] = mapped_column(Text, default="")
    court_zone: Mapped[str] = mapped_column(String(24), default="full")  # full | left_half | right_half
    scrimmage_teams_json: Mapped[dict | None] = mapped_column(JSON, nullable=True)

    # Stage 3 Segment Grader output
    grade_json: Mapped[dict | None] = mapped_column(JSON, nullable=True)

    session: Mapped[FilmSession] = relationship("FilmSession", back_populates="segments")


class PlayerReportCard(Base):
    """Individual player report card with A–F grades, timestamps, stats, and Coach's Notes."""

    __tablename__ = "player_report_cards"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    session_id: Mapped[str] = mapped_column(ForeignKey("film_sessions.id", ondelete="CASCADE"), nullable=False)
    player_id: Mapped[str] = mapped_column(String(36), nullable=False)
    player_name: Mapped[str] = mapped_column(String(120), nullable=False)
    jersey_number: Mapped[str] = mapped_column(String(12), nullable=False)
    overall_grade: Mapped[str] = mapped_column(String(16), default="N/A")

    report_json: Mapped[dict] = mapped_column(JSON, default=dict)
    coach_notes: Mapped[str] = mapped_column(Text, default="")

    # Stage 5 Google Doc reference
    google_doc_id: Mapped[str] = mapped_column(String(120), default="")
    google_doc_url: Mapped[str] = mapped_column(Text, default="")

    updated_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), default=_utcnow, onupdate=_utcnow)

    session: Mapped[FilmSession] = relationship("FilmSession", back_populates="report_cards")


class OpponentScout(Base):
    """Opponent scouting analysis watching a Hudl stream (or MP4) to calculate two-team stats and 3PT shooters."""

    __tablename__ = "opponent_scouts"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    title: Mapped[str] = mapped_column(String(240), nullable=False)
    game_date: Mapped[str] = mapped_column(String(32), default="")

    # Source Hudl stream / broadcast metadata
    hudl_url: Mapped[str] = mapped_column(Text, default="")
    resolved_stream_url: Mapped[str] = mapped_column(Text, default="")
    broadcast_id: Mapped[str] = mapped_column(String(64), default="")

    # Both teams being charted
    team_a_name: Mapped[str] = mapped_column(String(140), nullable=False, default="Team A")
    team_a_color: Mapped[str] = mapped_column(String(48), default="")
    team_a_roster_text: Mapped[str] = mapped_column(Text, default="")
    team_b_name: Mapped[str] = mapped_column(String(140), nullable=False, default="Team B")
    team_b_color: Mapped[str] = mapped_column(String(48), default="")
    team_b_roster_text: Mapped[str] = mapped_column(Text, default="")

    # Optional clip bounds (crucial for multi-game Hudl gym broadcasts & multi-game MP4 uploads)
    start_ts: Mapped[str] = mapped_column(String(16), default="")
    end_ts: Mapped[str] = mapped_column(String(16), default="")

    # Configurable scouting focuses (General Stats are always charted for both teams)
    focus_target_team: Mapped[str] = mapped_column(String(16), default="both")  # both | team_a | team_b
    selected_focuses_json: Mapped[list | None] = mapped_column(JSON, nullable=True)  # list of ScoutFocusTemplate slugs
    custom_focus_notes: Mapped[str] = mapped_column(Text, default="")

    # Optional coach-entered official final score for verification (works even without on-screen scoreboard)
    official_score_team_a: Mapped[int | None] = mapped_column(Integer, nullable=True)
    official_score_team_b: Mapped[int | None] = mapped_column(Integer, nullable=True)

    # Captured media & Gemini / GCS cache
    video_filename: Mapped[str] = mapped_column(String(255), default="")
    video_path: Mapped[str] = mapped_column(Text, default="")
    gcs_uri: Mapped[str] = mapped_column(Text, default="")
    duration_sec: Mapped[float] = mapped_column(Float, default=0.0)
    gemini_file_name: Mapped[str] = mapped_column(String(200), default="")
    gemini_file_uri: Mapped[str] = mapped_column(Text, default="")
    gemini_file_expires_at: Mapped[dt.datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    # Pipeline execution state
    status: Mapped[str] = mapped_column(String(32), default="draft")  # draft | queued | fetching_stream | watching | aggregating | synthesizing | ready | failed | cancelled
    progress_pct: Mapped[int] = mapped_column(Integer, default=0)
    status_message: Mapped[str] = mapped_column(Text, default="")
    error_message: Mapped[str] = mapped_column(Text, default="")
    execution_mode: Mapped[str] = mapped_column(String(24), default="live")  # live | demo

    # Checkpointed play-by-play events, Stage 1.5/2 observations checkpoint & computed two-team report
    events_json: Mapped[list | None] = mapped_column(JSON, nullable=True)
    checkpoint_json: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    report_json: Mapped[dict | None] = mapped_column(JSON, nullable=True)

    # Optional Google Drive publish links
    drive_folder_url: Mapped[str] = mapped_column(Text, default="")
    google_doc_url: Mapped[str] = mapped_column(Text, default="")

    created_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)
    updated_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), default=_utcnow, onupdate=_utcnow)


class ScoutFocusTemplate(Base):
    """Reusable Opponent Scout focus item (7 built-in focuses + coach-saved custom focuses)."""

    __tablename__ = "scout_focus_templates"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    slug: Mapped[str] = mapped_column(String(80), unique=True, nullable=False)
    name: Mapped[str] = mapped_column(String(140), nullable=False)
    description: Mapped[str] = mapped_column(String(260), default="")
    prompt_instructions: Mapped[str] = mapped_column(Text, default="")
    is_builtin: Mapped[bool] = mapped_column(Boolean, default=False)
    default_enabled: Mapped[bool] = mapped_column(Boolean, default=False)
    sort_order: Mapped[int] = mapped_column(Integer, default=100)
    created_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)
    updated_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), default=_utcnow, onupdate=_utcnow)


class LiveGameSession(Base):
    """Real-time (or VOD) basketball game watcher generating exact BoxScore & PlayByPlay XLSX files."""

    __tablename__ = "live_game_sessions"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    title: Mapped[str] = mapped_column(String(240), nullable=False)
    file_prefix: Mapped[str] = mapped_column(String(120), default="")  # e.g. BishopWardvsHeritage
    game_date: Mapped[str] = mapped_column(String(32), default="")     # YYYY-MM-DD

    # Stream / video source metadata
    stream_url: Mapped[str] = mapped_column(Text, default="")
    source_kind: Mapped[str] = mapped_column(String(32), default="hudl_fan")  # hudl_fan | hudl_schedule | youtube_live | youtube_vod | hls | direct_mp4
    resolved_stream_url: Mapped[str] = mapped_column(Text, default="")
    is_live_stream: Mapped[bool] = mapped_column(Boolean, default=True)

    # Teams & uniform colors (Our Team = individual roster players; Opponent = team-level)
    our_team_name: Mapped[str] = mapped_column(String(140), nullable=False, default="Maranatha Christian Academy")
    our_jersey_color: Mapped[str] = mapped_column(String(48), default="")
    opponent_name: Mapped[str] = mapped_column(String(140), nullable=False, default="Opponent")
    opponent_jersey_color: Mapped[str] = mapped_column(String(48), default="")

    # Game rules & lineup initialization
    quarter_length_min: Mapped[int] = mapped_column(Integer, default=8)
    timezone_name: Mapped[str] = mapped_column(String(64), default="America/Chicago")
    starting_five_json: Mapped[list | None] = mapped_column(JSON, nullable=True)  # list of jersey numbers
    auto_upload_drive: Mapped[bool] = mapped_column(Boolean, default=True)

    # Live state machine & telemetry
    status: Mapped[str] = mapped_column(String(32), default="queued")  # queued | watching | finalizing | completed | stopped | failed
    phase: Mapped[str] = mapped_column(String(32), default="WAITING_FOR_STREAM")
    current_period: Mapped[int] = mapped_column(Integer, default=1)
    our_score: Mapped[int] = mapped_column(Integer, default=0)
    opponent_score: Mapped[int] = mapped_column(Integer, default=0)
    scoreboard_left_team: Mapped[str] = mapped_column(String(16), default="")  # our_team | opponent | ""
    chunks_processed: Mapped[int] = mapped_column(Integer, default=0)
    live_chunks_charted: Mapped[int] = mapped_column(Integer, default=0)
    ignored_warmup_chunks: Mapped[int] = mapped_column(Integer, default=0)
    estimated_cost_usd: Mapped[float] = mapped_column(Float, default=0.0)
    execution_mode: Mapped[str] = mapped_column(String(24), default="live")  # live | demo

    # Wall-clock Scheduled Tip-Off, actual Tip-Off, and Final Buzzer timestamps (UTC stored, formatted in timezone_name)
    scheduled_start_at: Mapped[dt.datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    tip_off_at: Mapped[dt.datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    ended_at: Mapped[dt.datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    status_message: Mapped[str] = mapped_column(Text, default="")
    error_message: Mapped[str] = mapped_column(Text, default="")

    # Live & reconciled game state
    events_json: Mapped[list | None] = mapped_column(JSON, nullable=True)
    active_lineup_json: Mapped[list | None] = mapped_column(JSON, nullable=True)  # current 5 jersey numbers on court
    box_score_json: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    checkpoint_json: Mapped[dict | None] = mapped_column(JSON, nullable=True)

    # Generated XLSX files & Google Drive publish links
    box_xlsx_filename: Mapped[str] = mapped_column(String(240), default="")
    pbp_xlsx_filename: Mapped[str] = mapped_column(String(240), default="")
    box_xlsx_path: Mapped[str] = mapped_column(Text, default="")
    pbp_xlsx_path: Mapped[str] = mapped_column(Text, default="")
    drive_folder_url: Mapped[str] = mapped_column(Text, default="")
    drive_box_file_url: Mapped[str] = mapped_column(Text, default="")
    drive_pbp_file_url: Mapped[str] = mapped_column(Text, default="")
    drive_upload_error: Mapped[str] = mapped_column(Text, default="")

    created_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)
    updated_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), default=_utcnow, onupdate=_utcnow)


class ShareLink(Base):
    """Read-only public share link. Only the SHA-256 hash of the token is stored."""

    __tablename__ = "share_links"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    token_hash: Mapped[str] = mapped_column(String(64), unique=True, nullable=False, index=True)
    kind: Mapped[str] = mapped_column(String(16), nullable=False)  # scout | game
    target_type: Mapped[str] = mapped_column(String(24), default="")  # scout | live_game | film_session
    target_id: Mapped[str] = mapped_column(String(36), nullable=False, index=True)
    created_by: Mapped[str] = mapped_column(String(160), default="")
    created_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)
    expires_at: Mapped[dt.datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    revoked_at: Mapped[dt.datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    view_count: Mapped[int] = mapped_column(Integer, default=0)


