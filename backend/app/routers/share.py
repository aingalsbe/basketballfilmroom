"""Authenticated share-link management and public redacted share views."""

from __future__ import annotations

import datetime as dt
import hashlib
import logging
import secrets
import time
from collections import defaultdict, deque
from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.auth import AuthUser, require_user
from app.config import settings
from app.db import get_db
from app.models import FilmSession, LiveGameSession, OpponentScout, Player, ShareLink
from app.services.share_views import redact_film_session_view, redact_live_game_view, redact_scout_view

logger = logging.getLogger(__name__)

admin_router = APIRouter(prefix="/api/share-links", tags=["share-links"])
public_router = APIRouter(prefix="/api/share", tags=["share-public"])

_NOT_FOUND = HTTPException(status_code=404, detail="Not found")
_RATE_HITS: dict[str, deque[float]] = defaultdict(deque)
_RATE_MAP_MAX = 4096


class ShareLinkCreate(BaseModel):
    kind: Literal["scout", "game"]
    target_id: str = Field(..., min_length=1, max_length=36)
    expires_in_days: int | None = Field(default=30, ge=1, le=365)


class ShareLinkOut(BaseModel):
    id: str
    kind: str
    target_id: str
    created_by: str
    created_at: dt.datetime
    expires_at: dt.datetime | None
    revoked_at: dt.datetime | None
    view_count: int


class ShareLinkCreated(ShareLinkOut):
    url: str


def hash_share_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def _utcnow() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc)


def _as_aware(value: dt.datetime | None) -> dt.datetime | None:
    if value is None:
        return None
    if value.tzinfo is None:
        return value.replace(tzinfo=dt.timezone.utc)
    return value


def reset_share_rate_limit() -> None:
    _RATE_HITS.clear()


def _client_ip(request: Request) -> str:
    real_ip = (request.headers.get("X-Real-IP") or "").strip()
    if real_ip:
        return real_ip
    if request.client and request.client.host:
        return request.client.host
    return "unknown"


def _evict_rate_map(now: float) -> None:
    stale = [ip for ip, hits in _RATE_HITS.items() if not hits or hits[-1] < now - 60.0]
    for ip in stale:
        _RATE_HITS.pop(ip, None)
    overflow = len(_RATE_HITS) - _RATE_MAP_MAX
    if overflow <= 0:
        return
    oldest = sorted(_RATE_HITS.items(), key=lambda item: item[1][-1] if item[1] else 0.0)
    for ip, _hits in oldest[:overflow]:
        _RATE_HITS.pop(ip, None)


def _enforce_rate_limit(request: Request) -> None:
    limit = max(1, int(settings.share_rate_limit_per_minute or 30))
    now = time.time()
    window_start = now - 60.0
    ip = _client_ip(request)
    _evict_rate_map(now)
    if ip not in _RATE_HITS and len(_RATE_HITS) >= _RATE_MAP_MAX:
        oldest = min(_RATE_HITS.items(), key=lambda item: item[1][-1] if item[1] else 0.0)
        _RATE_HITS.pop(oldest[0], None)
    hits = _RATE_HITS[ip]
    while hits and hits[0] < window_start:
        hits.popleft()
    if len(hits) >= limit:
        raise HTTPException(status_code=429, detail="Too many requests")
    hits.append(now)


def _share_headers(response: Response) -> None:
    response.headers["X-Robots-Tag"] = "noindex"
    response.headers["Referrer-Policy"] = "no-referrer"
    response.headers["Cache-Control"] = "no-store"


def _resolve_target_type(db: Session, kind: str, target_id: str) -> str | None:
    if kind == "scout":
        return "scout" if db.get(OpponentScout, target_id) is not None else None
    live = db.get(LiveGameSession, target_id)
    session = db.get(FilmSession, target_id)
    film_ok = session is not None and session.session_type == "game"
    if live is not None and film_ok:
        return None
    if live is not None:
        return "live_game"
    if film_ok:
        return "film_session"
    return None


def _public_url(token: str) -> str:
    base = (settings.frontend_url or "").rstrip("/")
    return f"{base}/share/{token}"


def _to_out(row: ShareLink) -> ShareLinkOut:
    return ShareLinkOut(
        id=row.id,
        kind=row.kind,
        target_id=row.target_id,
        created_by=row.created_by,
        created_at=row.created_at,
        expires_at=row.expires_at,
        revoked_at=row.revoked_at,
        view_count=row.view_count,
    )


@admin_router.post("", response_model=ShareLinkCreated, status_code=201)
def create_share_link(
    payload: ShareLinkCreate,
    db: Session = Depends(get_db),
    user: AuthUser = Depends(require_user),
):
    target_type = _resolve_target_type(db, payload.kind, payload.target_id)
    if not target_type:
        raise HTTPException(status_code=404, detail="Share target not found")
    token = secrets.token_urlsafe(32)
    expires_at = None
    days = 30 if payload.expires_in_days is None else payload.expires_in_days
    if days:
        expires_at = _utcnow() + dt.timedelta(days=days)
    row = ShareLink(
        token_hash=hash_share_token(token),
        kind=payload.kind,
        target_type=target_type,
        target_id=payload.target_id,
        created_by=user.email,
        expires_at=expires_at,
        view_count=0,
    )
    db.add(row)
    db.commit()
    db.refresh(row)
    logger.info("Created share link id=%s kind=%s", row.id, row.kind)
    out = _to_out(row)
    return ShareLinkCreated(**out.model_dump(), url=_public_url(token))


@admin_router.get("", response_model=list[ShareLinkOut])
def list_share_links(
    kind: str | None = Query(default=None),
    target_id: str | None = Query(default=None),
    db: Session = Depends(get_db),
):
    query = db.query(ShareLink).order_by(ShareLink.created_at.desc())
    if kind:
        query = query.filter(ShareLink.kind == kind)
    if target_id:
        query = query.filter(ShareLink.target_id == target_id)
    return [_to_out(row) for row in query.all()]


@admin_router.delete("/{link_id}", status_code=204)
def revoke_share_link(link_id: str, db: Session = Depends(get_db)):
    row = db.get(ShareLink, link_id)
    if not row:
        raise HTTPException(status_code=404, detail="Share link not found")
    if row.revoked_at is None:
        row.revoked_at = _utcnow()
        db.commit()
    return Response(status_code=204)


def _render_share_payload(db: Session, row: ShareLink) -> dict[str, Any]:
    target_type = (row.target_type or "").strip()
    if row.kind == "scout" or target_type == "scout":
        scout = db.get(OpponentScout, row.target_id)
        if scout is None:
            raise _NOT_FOUND
        return redact_scout_view(scout)

    if target_type == "live_game":
        live = db.get(LiveGameSession, row.target_id)
        if live is None:
            raise _NOT_FOUND
        return redact_live_game_view(live)

    if target_type == "film_session":
        session = db.get(FilmSession, row.target_id)
        if session is None or session.session_type != "game":
            raise _NOT_FOUND
        return redact_film_session_view(session, db.query(Player).all())

    # Legacy rows created before target_type existed: keep the previous lookup order.
    if row.kind == "game":
        live = db.get(LiveGameSession, row.target_id)
        if live is not None:
            return redact_live_game_view(live)
        session = db.get(FilmSession, row.target_id)
        if session is None or session.session_type != "game":
            raise _NOT_FOUND
        return redact_film_session_view(session, db.query(Player).all())
    raise _NOT_FOUND


def _load_active_link(db: Session, token: str) -> ShareLink:
    if not token or len(token) > 128:
        raise _NOT_FOUND
    row = db.query(ShareLink).filter(ShareLink.token_hash == hash_share_token(token)).first()
    if row is None or row.revoked_at is not None:
        raise _NOT_FOUND
    expires_at = _as_aware(row.expires_at)
    if expires_at is not None and expires_at <= _utcnow():
        raise _NOT_FOUND
    return row


@public_router.get("/{token}")
def get_shared_view(token: str, request: Request, response: Response, db: Session = Depends(get_db)):
    _share_headers(response)
    _enforce_rate_limit(request)
    row = _load_active_link(db, token)
    payload = _render_share_payload(db, row)
    row.view_count = int(row.view_count or 0) + 1
    db.commit()
    return payload
