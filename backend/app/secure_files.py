"""Restrict credential files to owner-only permissions."""

from __future__ import annotations

import os
from pathlib import Path

from app.config import settings

SECRET_FILE_MODE = 0o600


def restrict_secret_file(path: str | Path) -> None:
    target = Path(path)
    if target.is_file():
        os.chmod(target, SECRET_FILE_MODE)


def write_secret_text(path: str | Path, contents: str) -> None:
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(contents, encoding="utf-8")
    restrict_secret_file(target)


def chmod_existing_secret_files() -> None:
    """One-time startup fix for credential files written before 0600 enforcement."""
    candidates = [
        Path(settings.google_token_file),
        Path(settings.youtube_cookies_file),
        Path("./data/google_token.json"),
        Path("./data/youtube_cookies.txt"),
        Path("/app/data/google_token.json"),
        Path("/app/data/youtube_cookies.txt"),
    ]
    seen: set[Path] = set()
    for candidate in candidates:
        resolved = candidate if candidate.is_absolute() else candidate
        if resolved in seen:
            continue
        seen.add(resolved)
        restrict_secret_file(resolved)
