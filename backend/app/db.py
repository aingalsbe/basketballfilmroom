"""Database engine, session factory, and initial seed data for CourtIQ."""

from __future__ import annotations

from pathlib import Path
from typing import Generator
from sqlalchemy import create_engine, event
from sqlalchemy.orm import Session, sessionmaker

from app.config import settings
from app.models import AppSetting, Base, DrillTemplate, ScoutFocusTemplate


def _ensure_sqlite_dir(db_url: str) -> None:
    if db_url.startswith("sqlite:///"):
        raw = db_url.replace("sqlite:///", "", 1)
        if raw and raw != ":memory:":
            Path(raw).parent.mkdir(parents=True, exist_ok=True)


_ensure_sqlite_dir(settings.database_url)
connect_args = {"check_same_thread": False, "timeout": 30.0} if settings.database_url.startswith("sqlite") else {}
engine = create_engine(settings.database_url, connect_args=connect_args, future=True)
SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False, expire_on_commit=False)


def _apply_sqlite_pragmas(dbapi_connection, _connection_record) -> None:
    """Enable WAL and a 30s busy timeout so concurrent jobs don't hit 'database is locked'."""
    if not settings.database_url.startswith("sqlite"):
        return
    cursor = dbapi_connection.cursor()
    try:
        cursor.execute("PRAGMA journal_mode=WAL")
        cursor.execute("PRAGMA busy_timeout=30000")
    finally:
        cursor.close()


event.listen(engine, "connect", _apply_sqlite_pragmas)


DEFAULT_SCOUT_FOCUSES = [
    {
        "slug": "three_pt_shooters",
        "name": "Identify 3PT Shooters",
        "description": "Every player by jersey # with 1+ made 3PT shot, their 3PM/3PA, 3PT%, and timestamps.",
        "prompt_instructions": (
            "Read the shooter's jersey number carefully on EVERY 3-point attempt (both made and missed) "
            "so we can identify every player who makes at least one 3PT shot and calculate their exact 3PT%."
        ),
        "is_builtin": True,
        "default_enabled": True,
        "sort_order": 10,
    },
    {
        "slug": "top_scorers",
        "name": "Top 2 Scorers",
        "description": "Top 2 scorers by jersey # with total points (2PT, 3PT & Free Throws) and scoring splits.",
        "prompt_instructions": (
            "Read the shooter's jersey number on ALL scoring attempts: 2-point shots, 3-point shots, and "
            "Free Throws (log ft_make and ft_miss for free throws) so we can compute exact total points per jersey #."
        ),
        "is_builtin": True,
        "default_enabled": True,
        "sort_order": 20,
    },
    {
        "slug": "defenses_run",
        "name": "Defenses Run",
        "description": "Half-court & full-court schemes (Man, 2-3 / 3-2 / 1-3-1 Zone, 2-2-1 / 1-2-2 Press), triggers & % usage.",
        "prompt_instructions": (
            "Chart the defensive scheme played on possessions (Man-to-Man, 2-3 Zone, 3-2 Zone, 1-3-1 Zone, "
            "1-2-2 Press, 2-2-1 Press, Full-Court Man Press, Box-and-1, etc.), noting triggers (e.g., after made FTs, "
            "BLOBs, or switching ball screens) and timestamps in defense_observations."
        ),
        "is_builtin": True,
        "default_enabled": True,
        "sort_order": 30,
    },
    {
        "slug": "offensive_sets",
        "name": "Offensive Sets & Actions",
        "description": "Recurring half-court sets (5-Out, Horns, Flex, Ball-Screen / DHO, BLOB/SLOB) with timestamps.",
        "prompt_instructions": (
            "Identify recurring half-court offensive formations, set plays, ball-screen/DHO actions, post touches, "
            "and baseline/sideline out-of-bounds (BLOB/SLOB) plays with timestamps in focus_observations."
        ),
        "is_builtin": True,
        "default_enabled": False,
        "sort_order": 40,
    },
    {
        "slug": "transition_tendencies",
        "name": "Transition & Pace Tendencies",
        "description": "Fast break habits, outlet targets, secondary break threats, and transition defense gaps.",
        "prompt_instructions": (
            "Observe pace off makes and misses, primary outlet receivers, wing runners, secondary break actions, "
            "and transition defense sprint-back vulnerabilities with timestamps in focus_observations."
        ),
        "is_builtin": True,
        "default_enabled": False,
        "sort_order": 50,
    },
    {
        "slug": "top_rebounders",
        "name": "Top Rebounders",
        "description": "Top offensive & defensive glass crashers by jersey # with rebound counts and timestamps.",
        "prompt_instructions": (
            "Read the rebounder's jersey number on offensive_rebound and defensive_rebound events whenever visible, "
            "and note aggressive offensive glass crashers or box-out vulnerabilities."
        ),
        "is_builtin": True,
        "default_enabled": False,
        "sort_order": 60,
    },
    {
        "slug": "ball_handlers",
        "name": "Ball Handlers & Press Breakers",
        "description": "Primary initiators by jersey #, dominant hand tendencies, and pressure vulnerabilities.",
        "prompt_instructions": (
            "Identify primary ball handlers and press-break initiators by jersey #, note dominant hand preferences, "
            "how they respond to traps or full-court pressure, and turnover triggers in focus_observations."
        ),
        "is_builtin": True,
        "default_enabled": False,
        "sort_order": 70,
    },
    {
        "slug": "blob_slob_sets",
        "name": "BLOB / SLOB Set Plays",
        "description": "Baseline & sideline out-of-bounds alignments (Box, Stack, Line), primary cutters, and inbounders.",
        "prompt_instructions": (
            "Chart every baseline out-of-bounds (BLOB) and sideline out-of-bounds (SLOB) formation (e.g., Box, Stack, 4-Low), "
            "the inbounder's jersey #, primary screening action, and target shooter/cutter with timestamps in focus_observations."
        ),
        "is_builtin": True,
        "default_enabled": False,
        "sort_order": 80,
    },
    {
        "slug": "press_packages",
        "name": "Press & Press-Break Packages",
        "description": "Full-court press triggers, trap zones (corners/half-court), and press-break alignments.",
        "prompt_instructions": (
            "Document when full-court or 3/4-court pressure is deployed (after made FT, after made FG, timeout), "
            "exact trap zones, and how they attack or break opposing presses (middle flasher, sideline outlets) in focus_observations."
        ),
        "is_builtin": True,
        "default_enabled": False,
        "sort_order": 90,
    },
    {
        "slug": "key_player_tendencies",
        "name": "Key Player Tendencies (Hand & Spots)",
        "description": "Dominant driving hand, favorite shooting spots, and counter moves of top offensive players.",
        "prompt_instructions": (
            "For the top offensive threats (by jersey #), record dominant driving hand (right vs left), preferred shot spots "
            "(corner 3, wing pull-up, rim finisher), screen preferences, and weak-hand vulnerabilities in focus_observations."
        ),
        "is_builtin": True,
        "default_enabled": False,
        "sort_order": 100,
    },
]


DEFAULT_DRILLS = [
    {
        "name": "4-on-4 Shell Drill",
        "category": "Defense",
        "segment_type": "drill",
        "default_court_zone": "left_half",
        "default_prompt": (
            "Grade defensive positioning on ball, one pass away (deny/gap), and weak-side help "
            "(foot in the paint / midline). Look for high-hand closeouts under control without "
            "giving up middle drives, active vocal communication on every pass and cut, and "
            "physical box-outs on every shot."
        ),
    },
    {
        "name": "3-on-2 / 2-on-1 Continuous Transition",
        "category": "Transition",
        "segment_type": "drill",
        "default_court_zone": "full",
        "default_prompt": (
            "Evaluate offensive lane spacing (wings wide, ball handler attacking middle elbow), "
            "passing ahead instead of over-dribbling, and finishing through contact. On defense, "
            "look for immediate sprint back to protect the rim, stacked tandem coverage (top stops "
            "ball, bottom protects basket), and vocal match-up calls."
        ),
    },
    {
        "name": "Full-Court Press Break",
        "category": "Offense",
        "segment_type": "drill",
        "default_court_zone": "full",
        "default_prompt": (
            "Check inbounder composure, sharp V-cuts to get open against pressure, flashing to "
            "the middle of the press, keeping eyes up rather than dribbling into sideline traps, "
            "and attacking the 2-on-1 advantage once crossing half court."
        ),
    },
    {
        "name": "Closeout & Box-Out Competition",
        "category": "Defense",
        "segment_type": "drill",
        "default_court_zone": "right_half",
        "default_prompt": (
            "Grade sprint-two-thirds / chop-feet-one-third closeout mechanics, high contest hand "
            "without fouling, immediate forearm/hip contact on the shot to seal the shooter, and "
            "two-hand rebound chinning with crisp outlet pass."
        ),
    },
    {
        "name": "Game-Speed Catch & Shoot / Relocate",
        "category": "Shooting",
        "segment_type": "drill",
        "default_court_zone": "left_half",
        "default_prompt": (
            "Look for shot-ready feet and hands before the catch (no dipping or slow gather), "
            "crisp chest-high passes on target, balanced follow-through, and purposeful relocation "
            "cuts after passing rather than standing flat-footed."
        ),
    },
    {
        "name": "Scrimmage (Game Simulation)",
        "category": "Scrimmage",
        "segment_type": "scrimmage",
        "default_court_zone": "full",
        "default_prompt": (
            "Simulate full game evaluation: grade offensive shot selection, spacing, ball security, "
            "screening/cutting, defensive help rotations, transition sprint back, rebounding effort, "
            "and vocal leadership. Flag recurring team breakdowns and standout hustle plays with timestamps."
        ),
    },
]


def _run_lightweight_migrations() -> None:
    """Safely add new columns to existing SQLite tables on deployed droplets without losing data."""
    if not settings.database_url.startswith("sqlite"):
        return
    from sqlalchemy import text

    migrations: dict[str, list[tuple[str, str]]] = {
        "drill_templates": [
            ("source_references_json", "JSON"),
        ],
        "players": [
            ("photo_path", "TEXT DEFAULT ''"),
        ],
        "film_sessions": [
            ("our_jersey_color", "VARCHAR(48) DEFAULT ''"),
            ("opponent_jersey_color", "VARCHAR(48) DEFAULT ''"),
            ("first_half_basket", "VARCHAR(24) DEFAULT ''"),
            ("gcs_uri", "TEXT DEFAULT ''"),
            ("gemini_file_name", "VARCHAR(200) DEFAULT ''"),
            ("gemini_file_uri", "TEXT DEFAULT ''"),
            ("gemini_file_expires_at", "DATETIME"),
            ("cost_incomplete", "BOOLEAN DEFAULT 0"),
            ("has_billed_cost", "BOOLEAN DEFAULT 0"),
        ],
        "opponent_scouts": [
            ("focus_target_team", "VARCHAR(16) DEFAULT 'both'"),
            ("selected_focuses_json", "JSON"),
            ("custom_focus_notes", "TEXT DEFAULT ''"),
            ("official_score_team_a", "INTEGER"),
            ("official_score_team_b", "INTEGER"),
            ("team_a_roster_text", "TEXT DEFAULT ''"),
            ("team_b_roster_text", "TEXT DEFAULT ''"),
            ("checkpoint_json", "JSON"),
            ("estimated_cost_usd", "FLOAT DEFAULT 0"),
            ("cost_incomplete", "BOOLEAN DEFAULT 0"),
            ("has_billed_cost", "BOOLEAN DEFAULT 0"),
        ],
        "live_game_sessions": [
            ("scheduled_start_at", "DATETIME"),
            ("cost_incomplete", "BOOLEAN DEFAULT 0"),
        ],
    }

    with engine.begin() as conn:
        for table, columns in migrations.items():
            existing_cols = {row[1] for row in conn.execute(text(f"PRAGMA table_info({table})")).fetchall()}
            if not existing_cols:
                continue
            for col_name, col_ddl in columns:
                if col_name not in existing_cols:
                    conn.execute(text(f"ALTER TABLE {table} ADD COLUMN {col_name} {col_ddl}"))


def init_db() -> None:
    Base.metadata.create_all(bind=engine)
    _run_lightweight_migrations()
    with SessionLocal() as db:
        if db.query(DrillTemplate).count() == 0:
            for item in DEFAULT_DRILLS:
                db.add(DrillTemplate(**item))
        existing_slugs = {row.slug for row in db.query(ScoutFocusTemplate.slug).all()}
        for focus in DEFAULT_SCOUT_FOCUSES:
            if focus["slug"] not in existing_slugs:
                db.add(ScoutFocusTemplate(**focus))
        defaults = {
            "team_name": "Varsity Basketball",
            "coach_email": settings.coach_default_email,
            "drive_root_folder": settings.google_drive_root_folder,
            "drive_game_folder": settings.google_drive_game_reports_folder,
            "drive_practice_folder": settings.google_drive_practice_reports_folder,
            "email_provider": settings.email_provider,
            "auto_delete_video": "false",
            "report_style": "clipboard",
        }
        for key, value in defaults.items():
            if not db.get(AppSetting, key):
                db.add(AppSetting(key=key, value=value))
        db.commit()


def get_db() -> Generator[Session, None, None]:
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
