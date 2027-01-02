"""Cloudflare Access JWT validation and allow-list enforcement."""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass
from typing import Any

import httpx
import jwt
from fastapi import HTTPException, Request
from jwt import PyJWK

from app.config import settings

logger = logging.getLogger(__name__)

_CERTS_CACHE: dict[str, Any] = {
    "url": "",
    "payload": None,
    "fetched_at": 0.0,
    "last_kid_refresh_at": 0.0,
    "failed_at": 0.0,
}
_CERTS_TTL_SECONDS = 3600
_KID_REFRESH_MIN_INTERVAL = 60
_FETCH_FAILURE_BACKOFF = 30


@dataclass(frozen=True)
class AuthUser:
    email: str
    subject: str = ""


def reset_certs_cache() -> None:
    _CERTS_CACHE["url"] = ""
    _CERTS_CACHE["payload"] = None
    _CERTS_CACHE["fetched_at"] = 0.0
    _CERTS_CACHE["last_kid_refresh_at"] = 0.0
    _CERTS_CACHE["failed_at"] = 0.0


def fetch_access_certs(certs_url: str) -> dict[str, Any]:
    """Fetch Cloudflare Access JWKS. Isolated so tests can mock the network call."""
    with httpx.Client(timeout=10.0) as client:
        response = client.get(certs_url)
        response.raise_for_status()
        payload = response.json()
    if not isinstance(payload, dict) or "keys" not in payload:
        raise ValueError("Access certs response missing keys")
    return payload


def _store_certs(certs_url: str, payload: dict[str, Any], now: float) -> dict[str, Any]:
    _CERTS_CACHE["url"] = certs_url
    _CERTS_CACHE["payload"] = payload
    _CERTS_CACHE["fetched_at"] = now
    _CERTS_CACHE["failed_at"] = 0.0
    return payload


def _fetch_and_store(certs_url: str) -> dict[str, Any]:
    now = time.time()
    try:
        payload = fetch_access_certs(certs_url)
    except Exception:
        logger.info("Cloudflare Access certs fetch failed")
        _CERTS_CACHE["failed_at"] = now
        raise HTTPException(status_code=401, detail="Unauthorized") from None
    return _store_certs(certs_url, payload, now)


def _cached_certs(*, force_refresh: bool = False) -> dict[str, Any]:
    certs_url = settings.cf_access_certs_url
    if not certs_url:
        raise HTTPException(status_code=401, detail="Unauthorized")
    now = time.time()
    cached = _CERTS_CACHE.get("payload")
    cache_ok = (
        isinstance(cached, dict)
        and _CERTS_CACHE.get("url") == certs_url
        and now - float(_CERTS_CACHE.get("fetched_at") or 0) < _CERTS_TTL_SECONDS
    )
    failed_at = float(_CERTS_CACHE.get("failed_at") or 0)
    in_backoff = failed_at > 0 and now - failed_at < _FETCH_FAILURE_BACKOFF

    if force_refresh:
        last_kid_refresh = float(_CERTS_CACHE.get("last_kid_refresh_at") or 0)
        if last_kid_refresh and now - last_kid_refresh < _KID_REFRESH_MIN_INTERVAL:
            if cache_ok:
                return cached
            raise HTTPException(status_code=401, detail="Unauthorized")
        _CERTS_CACHE["last_kid_refresh_at"] = now
        return _fetch_and_store(certs_url)

    if cache_ok:
        return cached
    if in_backoff:
        if isinstance(cached, dict) and _CERTS_CACHE.get("url") == certs_url:
            return cached
        raise HTTPException(status_code=401, detail="Unauthorized")
    return _fetch_and_store(certs_url)


def _find_jwk(payload: dict[str, Any], kid: str) -> dict[str, Any] | None:
    keys = payload.get("keys") or []
    for jwk in keys:
        if not isinstance(jwk, dict):
            continue
        if kid and str(jwk.get("kid") or "") != kid:
            continue
        return jwk
    return None


def _jwk_for_token(token: str) -> dict[str, Any]:
    header = jwt.get_unverified_header(token)
    kid = str(header.get("kid") or "")
    found = _find_jwk(_cached_certs(), kid)
    if found is not None:
        return found
    found = _find_jwk(_cached_certs(force_refresh=True), kid)
    if found is not None:
        return found
    raise HTTPException(status_code=401, detail="Unauthorized")


def _decode_access_jwt(token: str) -> dict[str, Any]:
    audience = settings.cf_access_aud.strip()
    issuer = settings.cf_access_issuer
    if not audience or not issuer:
        raise HTTPException(status_code=401, detail="Unauthorized")
    try:
        return jwt.decode(
            token,
            PyJWK.from_dict(_jwk_for_token(token)),
            algorithms=["RS256"],
            audience=audience,
            issuer=issuer,
            options={"require": ["exp", "iat", "aud", "iss"]},
        )
    except HTTPException:
        raise
    except Exception:
        logger.info("Cloudflare Access JWT rejected")
        raise HTTPException(status_code=401, detail="Unauthorized") from None


def _email_allowed(email: str) -> bool:
    allowed = settings.allowed_email_set
    if not allowed:
        return False
    return email.strip().lower() in allowed


def require_user(request: Request) -> AuthUser:
    """Require a valid Cloudflare Access identity. Fail closed unless AUTH_MODE=dev."""
    if settings.auth_dev_bypass:
        return AuthUser(email="dev@localhost", subject="dev")

    token = (request.headers.get("Cf-Access-Jwt-Assertion") or "").strip()
    if not token:
        raise HTTPException(status_code=401, detail="Unauthorized")

    claims = _decode_access_jwt(token)
    email = str(claims.get("email") or "").strip()
    if not email:
        raise HTTPException(status_code=401, detail="Unauthorized")
    if not _email_allowed(email):
        raise HTTPException(status_code=403, detail="Forbidden")
    return AuthUser(email=email, subject=str(claims.get("sub") or ""))
