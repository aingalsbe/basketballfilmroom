"""Database engine, session factory, and initial seed data for CourtIQ."""

from __future__ import annotations

from pathlib import Path
from typing import Generator
from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker

from app.config import settings
from app.models import AppSetting, Base, DrillTemplate


def _ensure_sqlite_dir(db_url: str) -> None:
    if db_url.startswith("sqlite:///"):
        raw = db_url.replace("sqlite:///", "", 1)
        if raw and raw != ":memory:":
            Path(raw).parent.mkdir(parents=True, exist_ok=True)


_ensure_sqlite_dir(settings.database_url)
connect_args = {"check_same_thread": False} if settings.database_url.startswith("sqlite") else {}
engine = create_engine(settings.database_url, connect_args=connect_args, future=True)
SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False, expire_on_commit=False)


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
