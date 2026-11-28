"""Team settings, Google Workspace OAuth, Drive folder paths, and Pre-Flight Cost Estimator."""

from __future__ import annotations

from pathlib import Path
from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import RedirectResponse
from pydantic import BaseModel
from sqlalchemy.orm import Session

from app.config import settings
from app.db import get_db
from app.models import AppSetting
from app.schemas import CostEstimateRequest, CostEstimateResponse
from app.services.google_workspace import GOOGLE_SCOPES, GoogleWorkspacePublisher
from app.services.media_prep import estimate_tier1_cost

router = APIRouter(prefix="/api/settings", tags=["settings"])


class SettingsUpdate(BaseModel):
    team_name: str | None = None
    coach_email: str | None = None
    drive_root_folder: str | None = None
    drive_game_folder: str | None = None
    drive_practice_folder: str | None = None
    email_provider: str | None = None


def _get_all_settings(db: Session) -> dict[str, str]:
    rows = db.query(AppSetting).all()
    data = {r.key: r.value for r in rows}
    data.setdefault("team_name", "Varsity Basketball")
    data.setdefault("coach_email", settings.coach_default_email)
    data.setdefault("drive_root_folder", settings.google_drive_root_folder)
    data.setdefault("drive_game_folder", settings.google_drive_game_reports_folder)
    data.setdefault("drive_practice_folder", settings.google_drive_practice_reports_folder)
    data.setdefault("email_provider", settings.email_provider)
    return data


@router.get("")
def get_settings(db: Session = Depends(get_db)):
    data = _get_all_settings(db)
    pub = GoogleWorkspacePublisher()
    return {
        **data,
        "gemini_configured": settings.has_gemini_key,
        "gemini_flash_model": settings.gemini_flash_model,
        "gemini_pro_model": settings.gemini_pro_model,
        "google_oauth_configured": bool(settings.google_client_id and settings.google_client_secret),
        "google_connected": pub.is_connected(),
    }


@router.patch("")
def update_settings(payload: SettingsUpdate, db: Session = Depends(get_db)):
    updates = payload.model_dump(exclude_unset=True)
    for k, v in updates.items():
        if v is None:
            continue
        row = db.get(AppSetting, k)
        if row:
            row.value = v.strip()
        else:
            db.add(AppSetting(key=k, value=v.strip()))
    db.commit()
    return get_settings(db)


@router.post("/estimate-cost", response_model=CostEstimateResponse)
def estimate_cost(payload: CostEstimateRequest):
    return estimate_tier1_cost(
        session_type=payload.session_type,
        total_active_minutes=payload.total_active_minutes,
        active_player_count=payload.active_player_count,
    )


@router.get("/google/auth-url")
def get_google_auth_url():
    if not settings.google_client_id or not settings.google_client_secret:
        raise HTTPException(
            status_code=400,
            detail="Set GOOGLE_CLIENT_ID and GOOGLE_CLIENT_SECRET in .env to enable Google Workspace OAuth.",
        )
    from google_auth_oauthlib.flow import Flow

    client_config = {
        "web": {
            "client_id": settings.google_client_id,
            "client_secret": settings.google_client_secret,
            "auth_uri": "https://accounts.google.com/o/oauth2/auth",
            "token_uri": "https://oauth2.googleapis.com/token",
            "redirect_uris": [settings.google_redirect_uri],
        }
    }
    flow = Flow.from_client_config(client_config, scopes=GOOGLE_SCOPES, redirect_uri=settings.google_redirect_uri)
    auth_url, _ = flow.authorization_url(access_type="offline", include_granted_scopes="true", prompt="consent")
    return {"auth_url": auth_url}


@router.get("/google/callback")
def google_oauth_callback(code: str = Query(...)):
    from google_auth_oauthlib.flow import Flow

    client_config = {
        "web": {
            "client_id": settings.google_client_id,
            "client_secret": settings.google_client_secret,
            "auth_uri": "https://accounts.google.com/o/oauth2/auth",
            "token_uri": "https://oauth2.googleapis.com/token",
            "redirect_uris": [settings.google_redirect_uri],
        }
    }
    flow = Flow.from_client_config(client_config, scopes=GOOGLE_SCOPES, redirect_uri=settings.google_redirect_uri)
    flow.fetch_token(code=code)
    token_path = Path(settings.google_token_file)
    token_path.parent.mkdir(parents=True, exist_ok=True)
    token_path.write_text(flow.credentials.to_json(), encoding="utf-8")
    target = settings.frontend_url.rstrip("/")
    return RedirectResponse(url=f"{target}/?google=connected")
