"""Team settings, Google Workspace OAuth, Drive folder paths, and Pre-Flight Cost Estimator."""

from __future__ import annotations

import logging
from pathlib import Path
from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import RedirectResponse
from pydantic import BaseModel
from sqlalchemy.orm import Session

from app.config import settings
from app.db import get_db
from app.models import AppSetting
from app.schemas import CostEstimateRequest, CostEstimateResponse
from app.secure_files import write_secret_text
from app.services.google_workspace import GOOGLE_SCOPES, GoogleWorkspacePublisher
from app.services.media_prep import estimate_tier1_cost

logger = logging.getLogger(__name__)
_OAUTH_GENERIC_ERROR = "Google Workspace connection failed. Please retry Connect Google Workspace from Settings."

router = APIRouter(prefix="/api/settings", tags=["settings"])


class SettingsUpdate(BaseModel):
    team_name: str | None = None
    coach_email: str | None = None
    drive_root_folder: str | None = None
    drive_game_folder: str | None = None
    drive_practice_folder: str | None = None
    email_provider: str | None = None
    auto_delete_video: bool | None = None
    report_style: str | None = None


def _get_all_settings(db: Session) -> dict[str, str]:
    rows = db.query(AppSetting).all()
    data = {r.key: r.value for r in rows if not r.key.startswith("oauth_pkce:")}
    data.setdefault("team_name", "Varsity Basketball")
    data.setdefault("coach_email", settings.coach_default_email)
    data.setdefault("drive_root_folder", settings.google_drive_root_folder)
    data.setdefault("drive_game_folder", settings.google_drive_game_reports_folder)
    data.setdefault("drive_practice_folder", settings.google_drive_practice_reports_folder)
    data.setdefault("email_provider", settings.email_provider)
    data.setdefault("auto_delete_video", "false")
    data.setdefault("report_style", "clipboard")
    return data


class YouTubeCookiesPayload(BaseModel):
    cookies_txt: str


def _youtube_cookies_status() -> tuple[bool, int]:
    from app.services.live_stream_capture import _resolve_youtube_cookiefile

    cookie_path = _resolve_youtube_cookiefile()
    if not cookie_path:
        return False, 0
    try:
        lines = [
            ln.strip()
            for ln in Path(cookie_path).read_text(encoding="utf-8", errors="ignore").splitlines()
            if ln.strip() and not ln.strip().startswith("#")
        ]
        return len(lines) > 0, len(lines)
    except OSError:
        return False, 0


@router.get("")
def get_settings(db: Session = Depends(get_db)):
    data = _get_all_settings(db)
    pub = GoogleWorkspacePublisher()
    style = data.get("report_style", "clipboard").strip().lower()
    if style not in ("clipboard", "detailed"):
        style = "clipboard"
    yt_cookies_ok, yt_cookies_count = _youtube_cookies_status()
    return {
        **data,
        "report_style": style,
        "auto_delete_video": data.get("auto_delete_video", "false").lower() == "true",
        "gemini_configured": settings.has_gemini_key,
        "gemini_flash_model": settings.gemini_flash_model,
        "gemini_pro_model": settings.gemini_pro_model,
        "vertex_ai_enabled": settings.has_vertex_ai,
        "gcp_project_id": settings.gcp_project_id.strip(),
        "gcp_location": settings.gcp_location.strip() or "global",
        "gcs_enabled": settings.use_cloud_video_pipeline,
        "gcs_bucket_name": settings.gcs_bucket_name.strip(),
        "google_oauth_configured": bool(settings.google_client_id and settings.google_client_secret),
        "google_connected": pub.is_connected(),
        "youtube_cookies_configured": yt_cookies_ok,
        "youtube_cookies_count": yt_cookies_count,
    }


@router.patch("")
def update_settings(payload: SettingsUpdate, db: Session = Depends(get_db)):
    updates = payload.model_dump(exclude_unset=True)
    for k, v in updates.items():
        if v is None:
            continue
        str_val = ("true" if v else "false") if isinstance(v, bool) else str(v).strip()
        row = db.get(AppSetting, k)
        if row:
            row.value = str_val
        else:
            db.add(AppSetting(key=k, value=str_val))
    db.commit()
    return get_settings(db)


@router.post("/estimate-cost", response_model=CostEstimateResponse)
def estimate_cost(payload: CostEstimateRequest):
    return estimate_tier1_cost(
        session_type=payload.session_type,
        total_active_minutes=payload.total_active_minutes,
        active_player_count=payload.active_player_count,
    )


def _google_client_config() -> dict:
    return {
        "web": {
            "client_id": settings.google_client_id,
            "client_secret": settings.google_client_secret,
            "auth_uri": "https://accounts.google.com/o/oauth2/auth",
            "token_uri": "https://oauth2.googleapis.com/token",
            "redirect_uris": [settings.google_redirect_uri],
        }
    }


@router.get("/google/auth-url")
def get_google_auth_url(db: Session = Depends(get_db)):
    if not settings.google_client_id or not settings.google_client_secret:
        raise HTTPException(
            status_code=400,
            detail="Set GOOGLE_CLIENT_ID and GOOGLE_CLIENT_SECRET in .env to enable Google Workspace OAuth.",
        )
    from google_auth_oauthlib.flow import Flow

    flow = Flow.from_client_config(
        _google_client_config(),
        scopes=GOOGLE_SCOPES,
        redirect_uri=settings.google_redirect_uri,
        autogenerate_code_verifier=True,
    )
    auth_url, state = flow.authorization_url(
        access_type="offline",
        include_granted_scopes="true",
        prompt="consent",
    )

    # Persist PKCE code_verifier keyed by OAuth state so /google/callback can exchange the code cleanly
    import json
    import time

    state_key = f"oauth_pkce:{state}"
    existing = db.get(AppSetting, state_key)
    stored = json.dumps({"code_verifier": flow.code_verifier or "", "created_at": time.time()})
    if existing:
        existing.value = stored
    else:
        db.add(AppSetting(key=state_key, value=stored))
    db.commit()

    return {"auth_url": auth_url}


def _load_oauth_state(db: Session, state: str) -> tuple[AppSetting | None, str | None]:
    import json
    import time

    if not state:
        return None, None
    row = db.get(AppSetting, f"oauth_pkce:{state}")
    if not row:
        return None, None
    try:
        payload = json.loads(row.value)
    except (TypeError, ValueError, json.JSONDecodeError):
        return row, None
    if not isinstance(payload, dict):
        return row, None
    created_at = float(payload.get("created_at") or 0)
    ttl = max(60, int(settings.oauth_state_ttl_seconds or 600))
    if created_at <= 0 or (time.time() - created_at) > ttl:
        return row, None
    verifier = str(payload.get("code_verifier") or "")
    return row, verifier or None


@router.get("/google/callback")
def google_oauth_callback(
    code: str = Query(...),
    state: str = Query(default=""),
    db: Session = Depends(get_db),
):
    import os
    from google_auth_oauthlib.flow import Flow

    # Google frequently returns granted scopes in a different order than requested
    os.environ["OAUTHLIB_RELAX_TOKEN_SCOPE"] = "1"
    if settings.google_redirect_uri.startswith("http://localhost") or settings.google_redirect_uri.startswith("http://127.0.0.1"):
        os.environ["OAUTHLIB_INSECURE_TRANSPORT"] = "1"

    verifier_row, code_verifier = _load_oauth_state(db, state)
    if not state or not code_verifier:
        if verifier_row:
            db.delete(verifier_row)
            db.commit()
        raise HTTPException(status_code=400, detail=_OAUTH_GENERIC_ERROR)

    try:
        flow = Flow.from_client_config(
            _google_client_config(),
            scopes=GOOGLE_SCOPES,
            redirect_uri=settings.google_redirect_uri,
            code_verifier=code_verifier,
            autogenerate_code_verifier=False,
        )
        flow.fetch_token(code=code)
        write_secret_text(settings.google_token_file, flow.credentials.to_json())

        if verifier_row:
            db.delete(verifier_row)
            db.commit()
    except HTTPException:
        raise
    except Exception:
        logger.exception("Google OAuth token exchange failed")
        raise HTTPException(status_code=400, detail=_OAUTH_GENERIC_ERROR) from None

    target = settings.frontend_url.rstrip("/")
    return RedirectResponse(url=f"{target}/?google=connected")


@router.post("/youtube-cookies")
def save_youtube_cookies(payload: YouTubeCookiesPayload):
    raw = (payload.cookies_txt or "").replace("\r\n", "\n").strip()
    if not raw:
        raise HTTPException(status_code=400, detail="Paste or upload a non-empty Netscape cookies.txt file.")

    max_bytes = max(1024, int(settings.youtube_cookies_max_bytes or 262144))
    if len(raw.encode("utf-8")) > max_bytes:
        raise HTTPException(status_code=400, detail="Cookies file is too large.")

    first_line = next((ln.strip() for ln in raw.splitlines() if ln.strip()), "")
    if first_line != "# Netscape HTTP Cookie File":
        raise HTTPException(
            status_code=400,
            detail="Invalid cookies.txt format. The file must start with the Netscape HTTP Cookie File header.",
        )

    cookie_lines = [
        ln.strip()
        for ln in raw.splitlines()
        if ln.strip() and not ln.strip().startswith("#")
    ]
    if not cookie_lines or not any("\t" in ln for ln in cookie_lines):
        raise HTTPException(
            status_code=400,
            detail="Invalid cookies.txt format. Export Netscape HTTP Cookie File format (tab-separated columns) from your browser.",
        )

    cookie_path = Path((settings.youtube_cookies_file or "./data/youtube_cookies.txt").strip())
    write_secret_text(cookie_path, f"{raw}\n")
    return {
        "youtube_cookies_configured": True,
        "youtube_cookies_count": len(cookie_lines),
    }


@router.delete("/youtube-cookies")
def delete_youtube_cookies():
    from app.services.live_stream_capture import _resolve_youtube_cookiefile

    for p in [
        Path((settings.youtube_cookies_file or "./data/youtube_cookies.txt").strip()),
        Path("./data/youtube_cookies.txt"),
        Path("/app/data/youtube_cookies.txt"),
    ]:
        try:
            p.unlink(missing_ok=True)
        except OSError:
            pass
    still_ok, count = _youtube_cookies_status()
    return {
        "youtube_cookies_configured": still_ok,
        "youtube_cookies_count": count,
    }
