"""Auth, share-link, OAuth state, and credential-file security tests."""

from __future__ import annotations

import datetime as dt
import json
import logging
import os
import time
from collections import deque
from pathlib import Path

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.hazmat.primitives.serialization import Encoding, NoEncryption, PrivateFormat
from fastapi.testclient import TestClient
from jwt.algorithms import RSAAlgorithm

from app.auth import reset_certs_cache
from app.config import settings
from app.db import SessionLocal, init_db
from app.main import _ShareTokenLogFilter, app
from app.models import AppSetting, FilmSession, LiveGameSession, OpponentScout, Player, ShareLink
from app.routers.share import (
    _RATE_HITS,
    _RATE_MAP_MAX,
    _enforce_rate_limit,
    hash_share_token,
    reset_share_rate_limit,
)
from app.secure_files import chmod_existing_secret_files, restrict_secret_file, write_secret_text
from app.services.share_views import _scrub

TEAM_DOMAIN = "courtiq-test.cloudflareaccess.com"
AUD = "test-aud-tag"
ALLOWED = "coach@example.com"
KID = "test-kid-1"


@pytest.fixture(scope="module")
def rsa_keys():
    private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    public_key = private_key.public_key()
    jwk = json.loads(RSAAlgorithm.to_jwk(public_key))
    jwk.update({"kid": KID, "use": "sig", "alg": "RS256"})
    return private_key, {"keys": [jwk]}


def _make_token(private_key, *, email: str = ALLOWED, exp_delta: int = 3600, aud: str = AUD, kid: str = KID) -> str:
    now = int(time.time())
    payload = {
        "email": email,
        "aud": aud,
        "iss": f"https://{TEAM_DOMAIN}",
        "iat": now,
        "exp": now + exp_delta,
        "sub": "user-1",
    }
    pem = private_key.private_bytes(Encoding.PEM, PrivateFormat.PKCS8, NoEncryption())
    return jwt.encode(payload, pem, algorithm="RS256", headers={"kid": kid})


@pytest.fixture
def locked_auth(monkeypatch, rsa_keys):
    _private, jwks = rsa_keys
    monkeypatch.setattr(settings, "auth_mode", "")
    monkeypatch.setattr(settings, "cf_access_team_domain", TEAM_DOMAIN)
    monkeypatch.setattr(settings, "cf_access_aud", AUD)
    monkeypatch.setattr(settings, "courtiq_allowed_emails", ALLOWED)
    reset_certs_cache()
    monkeypatch.setattr("app.auth.fetch_access_certs", lambda _url: jwks)
    yield
    reset_certs_cache()


@pytest.fixture
def client():
    init_db()
    with TestClient(app) as test_client:
        yield test_client


PROTECTED_SAMPLES = [
    ("GET", "/api/roster"),
    ("GET", "/api/drills"),
    ("GET", "/api/playbook"),
    ("POST", "/api/stats/parse-csv"),
    ("GET", "/api/sessions"),
    ("GET", "/api/opponent-scouts"),
    ("GET", "/api/live-games"),
    ("GET", "/api/settings"),
    ("GET", "/api/share-links"),
]


def test_health_stays_open_without_auth(locked_auth, client):
    res = client.get("/api/health")
    assert res.status_code == 200
    assert res.json()["status"] == "ok"
    assert "email" not in res.json()


@pytest.mark.parametrize("method,path", PROTECTED_SAMPLES)
def test_unauthenticated_routes_return_401(locked_auth, client, method, path):
    res = client.request(method, path)
    assert res.status_code == 401


def test_bad_jwt_returns_401(locked_auth, client):
    res = client.get("/api/roster", headers={"Cf-Access-Jwt-Assertion": "not-a-jwt"})
    assert res.status_code == 401


def test_expired_jwt_returns_401(locked_auth, client, rsa_keys):
    private_key, _jwks = rsa_keys
    token = _make_token(private_key, exp_delta=-30)
    res = client.get("/api/roster", headers={"Cf-Access-Jwt-Assertion": token})
    assert res.status_code == 401


def test_non_allow_listed_email_returns_403(locked_auth, client, rsa_keys):
    private_key, _jwks = rsa_keys
    token = _make_token(private_key, email="intruder@example.com")
    res = client.get("/api/settings", headers={"Cf-Access-Jwt-Assertion": token})
    assert res.status_code == 403


def test_allow_list_is_case_insensitive_exact_match(locked_auth, client, rsa_keys):
    private_key, _jwks = rsa_keys
    token = _make_token(private_key, email="Coach@Example.COM")
    res = client.get("/api/roster", headers={"Cf-Access-Jwt-Assertion": token})
    assert res.status_code == 200

    substring = _make_token(private_key, email="coach@example.com.evil")
    denied = client.get("/api/roster", headers={"Cf-Access-Jwt-Assertion": substring})
    assert denied.status_code == 403


def test_auth_mode_dev_bypass_only_when_explicit(client, monkeypatch):
    monkeypatch.setattr(settings, "auth_mode", "dev")
    assert client.get("/api/roster").status_code == 200
    monkeypatch.setattr(settings, "auth_mode", "")
    monkeypatch.setattr(settings, "cf_access_team_domain", "")
    monkeypatch.setattr(settings, "cf_access_aud", "")
    assert client.get("/api/roster").status_code == 401


def _seed_scout_and_game():
    init_db()
    with SessionLocal() as db:
        scout = OpponentScout(
            title="Scout vs Waverly",
            game_date="2026-12-11",
            team_a_name="MCA",
            team_b_name="Waverly",
            hudl_url="https://www.hudl.com/video/secret",
            resolved_stream_url="https://cdn.example.com/secret.m3u8",
            drive_folder_url="https://drive.google.com/secret",
            google_doc_url="https://docs.google.com/secret",
            report_json={
                "team_a": {
                    "team_name": "MCA",
                    "points": 54,
                    "player_box_score": [
                        {
                            "jersey_number": "13",
                            "player_name": "Ben Baumler",
                            "points": 12,
                            "visual_notes": "black headband",
                            "player_email": "ben@example.com",
                        }
                    ],
                    "top_scorers": [{"jersey_number": "13", "player_name": "Ben Baumler", "points": 12}],
                    "defenses_run": [{"scheme_name": "2-3 Zone", "occurrences": 4, "estimated_share_pct": 40}],
                    "rim_paint_made": 8,
                    "rim_paint_attempted": 14,
                },
                "team_b": {"team_name": "Waverly", "points": 47, "player_box_score": []},
                "scouting_brief": {
                    "executive_summary": "Waverly scores in transition. Film: https://cdn.example.com/secret.m3u8 and gs://bucket/game.mp4 stored at /app/data/storage/game.mp4",
                    "team_a_tendencies": ["Horns entries"],
                    "team_b_tendencies": ["Press after makes"],
                    "game_plan_keys": ["Deny #13 the left wing"],
                    "focus_findings": [{"focus_key": "offensive_sets", "focus_title": "Sets", "summary": "Horns"}],
                    "perimeter_threat_notes": ["#13 corner 3"],
                },
                "custom_focus_notes": "internal prompt notes",
            },
        )
        db.add(scout)
        game = LiveGameSession(
            title="MCA vs Waverly",
            game_date="2026-12-11",
            our_team_name="MCA",
            opponent_name="Waverly",
            stream_url="https://youtube.com/secret",
            drive_folder_url="https://drive.google.com/game-secret",
            box_score_json={
                "our_score": 54,
                "opponent_score": 47,
                "our_players": [
                    {
                        "Playername": "#13 Ben Baumler",
                        "PTS": "12",
                        "FGM": "5",
                        "FGA": "9",
                        "3FGM": "2",
                        "3FGA": "4",
                        "2FGM": "3",
                        "2FGA": "5",
                        "FTM": "0",
                        "FTA": "0",
                        "TReb": "3",
                        "AST": "2",
                        "STL": "1",
                        "TO": "1",
                        "visual_notes": "black headband",
                        "player_email": "ben@example.com",
                    }
                ],
                "our_totals": {"PTS": "54", "TReb": "30", "AST": "12", "TO": "11"},
                "opponent_totals": {"PTS": "47", "TReb": "28", "AST": "9", "TO": "14"},
                "settings": {"coach_email": "coach@example.com"},
            },
        )
        db.add(game)
        player = Player(
            full_name="Ben Baumler",
            game_jersey="13",
            visual_notes="black headband",
            player_email="ben@example.com",
        )
        db.add(player)
        db.commit()
        db.refresh(scout)
        db.refresh(game)
        return scout.id, game.id


def _auth_header(rsa_keys):
    private_key, _jwks = rsa_keys
    return {"Cf-Access-Jwt-Assertion": _make_token(private_key)}


def test_share_token_cannot_reach_other_routes(locked_auth, client, rsa_keys):
    scout_id, _game_id = _seed_scout_and_game()
    created = client.post(
        "/api/share-links",
        json={"kind": "scout", "target_id": scout_id, "expires_in_days": 30},
        headers=_auth_header(rsa_keys),
    )
    assert created.status_code == 201
    token = created.json()["url"].rstrip("/").split("/")[-1]

    public = client.get(f"/api/share/{token}")
    assert public.status_code == 200
    assert public.headers.get("X-Robots-Tag") == "noindex"
    assert public.headers.get("Referrer-Policy") == "no-referrer"

    assert client.get("/api/roster").status_code == 401
    assert client.get("/api/settings").status_code == 401
    assert client.get(f"/api/opponent-scouts/{scout_id}").status_code == 401
    assert client.get("/api/share-links").status_code == 401
    assert client.post(f"/api/share/{token}").status_code in (401, 405)


def test_redacted_share_output_hides_sensitive_fields(locked_auth, client, rsa_keys):
    scout_id, game_id = _seed_scout_and_game()
    headers = _auth_header(rsa_keys)
    scout_link = client.post(
        "/api/share-links",
        json={"kind": "scout", "target_id": scout_id},
        headers=headers,
    ).json()
    game_link = client.post(
        "/api/share-links",
        json={"kind": "game", "target_id": game_id},
        headers=headers,
    ).json()
    scout_token = scout_link["url"].rstrip("/").split("/")[-1]
    game_token = game_link["url"].rstrip("/").split("/")[-1]

    scout_view = client.get(f"/api/share/{scout_token}")
    game_view = client.get(f"/api/share/{game_token}")
    assert scout_view.status_code == 200
    assert game_view.status_code == 200
    blob = json.dumps(scout_view.json()) + json.dumps(game_view.json())
    for forbidden in (
        "visual_notes",
        "black headband",
        "ben@example.com",
        "coach@example.com",
        "settings",
        "drive.google.com",
        "hudl.com",
        "cdn.example.com",
        "gs://bucket/game.mp4",
        "/app/data/storage/game.mp4",
        "internal prompt",
    ):
        assert forbidden not in blob
    assert "Ben Baumler" in blob
    assert scout_view.json()["kind"] == "scout"
    assert game_view.json()["kind"] == "game"
    assert game_view.json()["teams"]["our_team"]["players"][0]["jersey_number"] == "13"


def test_expired_and_revoked_share_links_return_404(locked_auth, client, rsa_keys):
    scout_id, _game_id = _seed_scout_and_game()
    headers = _auth_header(rsa_keys)
    created = client.post(
        "/api/share-links",
        json={"kind": "scout", "target_id": scout_id, "expires_in_days": 30},
        headers=headers,
    ).json()
    token = created["url"].rstrip("/").split("/")[-1]
    link_id = created["id"]

    with SessionLocal() as db:
        row = db.get(ShareLink, link_id)
        row.expires_at = dt.datetime.now(dt.timezone.utc) - dt.timedelta(minutes=1)
        db.commit()
    expired = client.get(f"/api/share/{token}")
    unknown = client.get("/api/share/this-token-does-not-exist")
    assert expired.status_code == 404
    assert unknown.status_code == 404
    assert expired.json() == unknown.json()

    created2 = client.post(
        "/api/share-links",
        json={"kind": "scout", "target_id": scout_id},
        headers=headers,
    ).json()
    token2 = created2["url"].rstrip("/").split("/")[-1]
    revoked = client.delete(f"/api/share-links/{created2['id']}", headers=headers)
    assert revoked.status_code == 204
    revoked_view = client.get(f"/api/share/{token2}")
    assert revoked_view.status_code == 404
    assert revoked_view.json() == unknown.json()


def test_share_token_is_not_logged(locked_auth, client, rsa_keys, caplog):
    scout_id, _game_id = _seed_scout_and_game()
    created = client.post(
        "/api/share-links",
        json={"kind": "scout", "target_id": scout_id},
        headers=_auth_header(rsa_keys),
    ).json()
    token = created["url"].rstrip("/").split("/")[-1]
    with caplog.at_level(logging.INFO):
        res = client.get(f"/api/share/{token}")
    assert res.status_code == 200
    combined = " ".join(record.getMessage() for record in caplog.records)
    assert token not in combined

    record = logging.LogRecord(
        name="uvicorn.access",
        level=logging.INFO,
        pathname=__file__,
        lineno=1,
        msg='%s - "%s %s HTTP/%s" %d',
        args=("127.0.0.1:1234", "GET", f"/api/share/{token}", "1.1", 200),
        exc_info=None,
    )
    _ShareTokenLogFilter().filter(record)
    rendered = record.getMessage()
    assert token not in rendered
    assert "/api/share/[redacted]" in rendered
    assert rendered == '127.0.0.1:1234 - "GET /api/share/[redacted] HTTP/1.1" 200'
    assert isinstance(record.args, tuple) and len(record.args) == 5

    with SessionLocal() as db:
        stored = db.query(ShareLink).filter(ShareLink.id == created["id"]).one()
        assert stored.token_hash == hash_share_token(token)
        assert token not in stored.token_hash


def test_oauth_callback_rejects_missing_and_mismatched_state(client, monkeypatch, tmp_path):
    monkeypatch.setattr(settings, "google_client_id", "client-id")
    monkeypatch.setattr(settings, "google_client_secret", "client-secret")
    monkeypatch.setattr(settings, "google_token_file", str(tmp_path / "google_token.json"))

    missing = client.get("/api/settings/google/callback", params={"code": "abc"}, follow_redirects=False)
    assert missing.status_code == 400
    assert missing.json()["detail"] == "Google Workspace connection failed. Please retry Connect Google Workspace from Settings."
    assert "abc" not in missing.text

    mismatched = client.get(
        "/api/settings/google/callback",
        params={"code": "abc", "state": "no-such-state"},
        follow_redirects=False,
    )
    assert mismatched.status_code == 400
    assert "no-such-state" not in mismatched.text


def test_oauth_callback_rejects_expired_state(client, monkeypatch, tmp_path):
    monkeypatch.setattr(settings, "google_client_id", "client-id")
    monkeypatch.setattr(settings, "google_client_secret", "client-secret")
    monkeypatch.setattr(settings, "oauth_state_ttl_seconds", 600)
    init_db()
    with SessionLocal() as db:
        existing = db.get(AppSetting, "oauth_pkce:expired-state")
        if existing:
            db.delete(existing)
            db.commit()
        db.add(
            AppSetting(
                key="oauth_pkce:expired-state",
                value=json.dumps({"code_verifier": "verifier", "created_at": time.time() - 3600}),
            )
        )
        db.commit()
    res = client.get(
        "/api/settings/google/callback",
        params={"code": "abc", "state": "expired-state"},
        follow_redirects=False,
    )
    assert res.status_code == 400
    assert "verifier" not in res.text


def test_oauth_callback_generic_error_on_token_exchange(client, monkeypatch, tmp_path):
    monkeypatch.setattr(settings, "google_client_id", "client-id")
    monkeypatch.setattr(settings, "google_client_secret", "client-secret")
    monkeypatch.setattr(settings, "google_token_file", str(tmp_path / "google_token.json"))
    init_db()
    with SessionLocal() as db:
        existing = db.get(AppSetting, "oauth_pkce:good-state")
        if existing:
            db.delete(existing)
            db.commit()
        db.add(
            AppSetting(
                key="oauth_pkce:good-state",
                value=json.dumps({"code_verifier": "verifier", "created_at": time.time()}),
            )
        )
        db.commit()

    class BoomFlow:
        @classmethod
        def from_client_config(cls, *args, **kwargs):
            return cls()

        def fetch_token(self, code):
            raise RuntimeError("raw-google-secret-error")

    monkeypatch.setattr("google_auth_oauthlib.flow.Flow", BoomFlow)
    res = client.get(
        "/api/settings/google/callback",
        params={"code": "abc", "state": "good-state"},
        follow_redirects=False,
    )
    assert res.status_code == 400
    assert "raw-google-secret-error" not in res.text
    assert "RuntimeError" not in res.text
    with SessionLocal() as db:
        assert db.get(AppSetting, "oauth_pkce:good-state") is None
    replay = client.get(
        "/api/settings/google/callback",
        params={"code": "abc", "state": "good-state"},
        follow_redirects=False,
    )
    assert replay.status_code == 400


def test_youtube_cookies_require_netscape_header_and_size_cap(client, monkeypatch, tmp_path):
    cookies_file = tmp_path / "youtube_cookies.txt"
    monkeypatch.setattr(settings, "youtube_cookies_file", str(cookies_file))
    monkeypatch.setattr(settings, "youtube_cookies_max_bytes", 2048)

    missing_header = client.post(
        "/api/settings/youtube-cookies",
        json={"cookies_txt": ".youtube.com\tTRUE\t/\tTRUE\t0\tSID\tabc123\n"},
    )
    assert missing_header.status_code == 400

    too_big = client.post(
        "/api/settings/youtube-cookies",
        json={"cookies_txt": "# Netscape HTTP Cookie File\n" + ("x" * 3000)},
    )
    assert too_big.status_code == 400

    ok = client.post(
        "/api/settings/youtube-cookies",
        json={"cookies_txt": "# Netscape HTTP Cookie File\n.youtube.com\tTRUE\t/\tTRUE\t0\tSID\tabc123\n"},
    )
    assert ok.status_code == 200
    assert cookies_file.exists()
    assert oct(cookies_file.stat().st_mode & 0o777) == "0o600"

    curl_ok = client.post(
        "/api/settings/youtube-cookies",
        json={"cookies_txt": "# HTTP Cookie File\n.youtube.com\tTRUE\t/\tTRUE\t0\tSID\tabc123\n"},
    )
    assert curl_ok.status_code == 200


def test_startup_chmod_fixes_existing_secret_files(monkeypatch, tmp_path):
    token = tmp_path / "google_token.json"
    cookies = tmp_path / "youtube_cookies.txt"
    token.write_text("{}", encoding="utf-8")
    cookies.write_text("# Netscape HTTP Cookie File\n", encoding="utf-8")
    os.chmod(token, 0o644)
    os.chmod(cookies, 0o644)
    monkeypatch.setattr(settings, "google_token_file", str(token))
    monkeypatch.setattr(settings, "youtube_cookies_file", str(cookies))
    chmod_existing_secret_files()
    restrict_secret_file(token)
    assert oct(token.stat().st_mode & 0o777) == "0o600"
    assert oct(cookies.stat().st_mode & 0o777) == "0o600"


def test_film_session_game_share_omits_coach_email(locked_auth, client, rsa_keys):
    init_db()
    with SessionLocal() as db:
        session = FilmSession(
            session_type="game",
            title="Game vs Waverly",
            session_date="2026-12-11",
            opponent="Waverly",
            coach_email="coach@example.com",
            drive_folder_url="https://drive.google.com/secret",
            official_stats_json={
                "games": [
                    {
                        "team_points": 54,
                        "players": [{"player_name": "Ben Baumler", "player_num": "13", "points": 12}],
                    }
                ]
            },
        )
        db.add(session)
        db.commit()
        db.refresh(session)
        session_id = session.id
    created = client.post(
        "/api/share-links",
        json={"kind": "game", "target_id": session_id},
        headers=_auth_header(rsa_keys),
    )
    assert created.status_code == 201
    token = created.json()["url"].rstrip("/").split("/")[-1]
    view = client.get(f"/api/share/{token}")
    assert view.status_code == 200
    blob = json.dumps(view.json())
    assert "coach@example.com" not in blob
    assert "drive.google.com" not in blob
    assert "visual_notes" not in blob


def _assert_share_headers(response) -> None:
    assert response.headers.get("X-Robots-Tag") == "noindex"
    assert response.headers.get("Referrer-Policy") == "no-referrer"
    assert response.headers.get("Cache-Control") == "no-store"


def test_share_error_responses_keep_security_headers(locked_auth, client, rsa_keys, monkeypatch):
    reset_share_rate_limit()
    missing = client.get("/api/share/this-token-does-not-exist")
    assert missing.status_code == 404
    _assert_share_headers(missing)

    scout_id, _game_id = _seed_scout_and_game()
    created = client.post(
        "/api/share-links",
        json={"kind": "scout", "target_id": scout_id},
        headers=_auth_header(rsa_keys),
    ).json()
    token = created["url"].rstrip("/").split("/")[-1]
    monkeypatch.setattr(settings, "share_rate_limit_per_minute", 2)
    headers = {"X-Real-IP": "203.0.113.10", "X-Forwarded-For": "198.51.100.1"}
    assert client.get(f"/api/share/{token}", headers=headers).status_code == 200
    headers["X-Forwarded-For"] = "198.51.100.2"
    assert client.get(f"/api/share/{token}", headers=headers).status_code == 200
    limited = client.get(f"/api/share/{token}", headers=headers)
    assert limited.status_code == 429
    _assert_share_headers(limited)
    reset_share_rate_limit()


def test_share_rate_limit_ignores_spoofed_forwarded_for(locked_auth, client, rsa_keys, monkeypatch):
    reset_share_rate_limit()
    scout_id, _game_id = _seed_scout_and_game()
    created = client.post(
        "/api/share-links",
        json={"kind": "scout", "target_id": scout_id},
        headers=_auth_header(rsa_keys),
    ).json()
    token = created["url"].rstrip("/").split("/")[-1]
    monkeypatch.setattr(settings, "share_rate_limit_per_minute", 2)
    for idx in range(2):
        res = client.get(
            f"/api/share/{token}",
            headers={"X-Real-IP": "203.0.113.20", "X-Forwarded-For": f"198.51.100.{idx}"},
        )
        assert res.status_code == 200
    blocked = client.get(
        f"/api/share/{token}",
        headers={"X-Real-IP": "203.0.113.20", "X-Forwarded-For": "198.51.100.99"},
    )
    assert blocked.status_code == 429
    reset_share_rate_limit()


def test_unknown_kid_refetches_jwks_once(locked_auth, client, rsa_keys, monkeypatch):
    private_key, jwks = rsa_keys
    fetches = {"count": 0}

    def _fetch(_url):
        fetches["count"] += 1
        return jwks

    monkeypatch.setattr("app.auth.fetch_access_certs", _fetch)
    reset_certs_cache()
    token = _make_token(private_key)
    assert client.get("/api/roster", headers={"Cf-Access-Jwt-Assertion": token}).status_code == 200
    assert fetches["count"] == 1

    rotated_private = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    rotated_jwk = json.loads(RSAAlgorithm.to_jwk(rotated_private.public_key()))
    rotated_jwk.update({"kid": "rotated-kid", "use": "sig", "alg": "RS256"})
    rotated_jwks = {"keys": [jwks["keys"][0], rotated_jwk]}

    def _fetch_rotated(_url):
        fetches["count"] += 1
        return rotated_jwks

    monkeypatch.setattr("app.auth.fetch_access_certs", _fetch_rotated)
    rotated_token = _make_token(rotated_private, kid="rotated-kid")
    assert client.get("/api/roster", headers={"Cf-Access-Jwt-Assertion": rotated_token}).status_code == 200
    assert fetches["count"] == 2

    unknown = _make_token(rotated_private, kid="still-unknown")
    assert client.get("/api/roster", headers={"Cf-Access-Jwt-Assertion": unknown}).status_code == 401
    assert fetches["count"] == 2


def test_jwks_fetch_failure_backs_off(locked_auth, client, rsa_keys, monkeypatch):
    fetches = {"count": 0}

    def _fail(_url):
        fetches["count"] += 1
        raise RuntimeError("certs unavailable")

    monkeypatch.setattr("app.auth.fetch_access_certs", _fail)
    reset_certs_cache()
    token = _make_token(rsa_keys[0])
    assert client.get("/api/roster", headers={"Cf-Access-Jwt-Assertion": token}).status_code == 401
    assert client.get("/api/roster", headers={"Cf-Access-Jwt-Assertion": token}).status_code == 401
    assert fetches["count"] == 1


def test_share_link_stores_target_type_and_avoids_id_collision(locked_auth, client, rsa_keys):
    _scout_id, game_id = _seed_scout_and_game()
    created = client.post(
        "/api/share-links",
        json={"kind": "game", "target_id": game_id},
        headers=_auth_header(rsa_keys),
    )
    assert created.status_code == 201
    with SessionLocal() as db:
        row = db.get(ShareLink, created.json()["id"])
        assert row is not None
        assert row.target_type == "live_game"
        db.add(
            FilmSession(
                id=game_id,
                session_type="game",
                title="Colliding film session",
                session_date="2026-12-11",
                opponent="Waverly",
                coach_email="coach@example.com",
            )
        )
        db.commit()
    token = created.json()["url"].rstrip("/").split("/")[-1]
    view = client.get(f"/api/share/{token}")
    assert view.status_code == 200
    assert view.json()["title"] == "MCA vs Waverly"
    assert "Colliding film session" not in json.dumps(view.json())


def test_api_docs_follow_auth_mode_and_flag(monkeypatch):
    monkeypatch.setattr(settings, "auth_mode", "dev")
    monkeypatch.setattr(settings, "enable_api_docs", False)
    assert settings.api_docs_enabled is True
    monkeypatch.setattr(settings, "auth_mode", "")
    monkeypatch.setattr(settings, "enable_api_docs", False)
    assert settings.api_docs_enabled is False
    monkeypatch.setattr(settings, "enable_api_docs", True)
    assert settings.api_docs_enabled is True
    assert app.docs_url == "/docs"


def test_write_secret_text_creates_owner_only_file(tmp_path):
    path = tmp_path / "google_token.json"
    write_secret_text(path, '{"ok": true}')
    assert path.read_text(encoding="utf-8") == '{"ok": true}'
    assert oct(path.stat().st_mode & 0o777) == "0o600"


def test_nginx_masks_share_tokens_in_referer_and_sets_policy():
    nginx_conf = Path(__file__).resolve().parents[2] / "frontend" / "nginx.conf"
    text = nginx_conf.read_text(encoding="utf-8")
    assert 'add_header Referrer-Policy "no-referrer" always;' in text
    assert "map $http_referer $safe_http_referer" in text
    log_format = text.split("log_format redacted", 1)[1].split("server {", 1)[0]
    assert "$safe_http_referer" in log_format
    assert "$http_referer" not in log_format
    assert "$safe_request_uri" in log_format


def test_share_scrub_redacts_bare_and_encoded_links_but_keeps_prose():
    prose = "Waverly scores in transition after made free throws. Deny #13 the left wing."
    assert _scrub(prose) == prose

    samples = [
        "See www.youtube.com/watch?v=abc123 for the clip.",
        "Replay at youtu.be/abc123XYZ.",
        "Notes live at drive.google.com/file/d/secret.",
        "Encoded https%3A%2F%2Fcdn.example.com%2Fsecret.m3u8 stream.",
        "Bucket gs%3A%2F%2Fbucket%2Fgame.mp4 copy.",
    ]
    for sample in samples:
        scrubbed = _scrub(sample)
        assert "[redacted]" in scrubbed
        for leaked in (
            "www.youtube.com",
            "youtu.be/abc123XYZ",
            "drive.google.com/file",
            "https%3A%2F%2Fcdn.example.com",
            "gs%3A%2F%2Fbucket",
        ):
            assert leaked not in scrubbed

    assert _scrub("Watch youtu.be/abc123XYZ.") == "Watch [redacted]."
    assert _scrub("Film vs.MCA/Heritage tonight.") == "Film vs.MCA/Heritage tonight."
    assert _scrub("Contact coach@example.com.") == "Contact [redacted]."


def test_share_scrub_email_regex_is_linear_on_long_text_without_at():
    payload = ("MCA/Heritage transition " * 2500)[:50_000]
    assert "@" not in payload
    started = time.perf_counter()
    scrubbed = _scrub(payload)
    elapsed_ms = (time.perf_counter() - started) * 1000
    assert scrubbed == payload
    assert elapsed_ms < 100
    assert _scrub("Email ben@example.com after the game.") == "Email [redacted] after the game."


def test_share_rate_limit_map_cap_is_exact(monkeypatch):
    reset_share_rate_limit()
    now = time.time()
    for idx in range(_RATE_MAP_MAX):
        _RATE_HITS[f"198.51.100.{idx}"] = deque([now])
    assert len(_RATE_HITS) == _RATE_MAP_MAX

    class _Client:
        host = "203.0.113.50"

    class _Req:
        headers = {"X-Real-IP": "203.0.113.50"}
        client = _Client()

    monkeypatch.setattr("app.routers.share.settings.share_rate_limit_per_minute", 30)
    _enforce_rate_limit(_Req())
    assert len(_RATE_HITS) == _RATE_MAP_MAX
    assert "203.0.113.50" in _RATE_HITS
    reset_share_rate_limit()
