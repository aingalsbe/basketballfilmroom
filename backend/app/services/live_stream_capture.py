"""Live stream resolver & rolling FFmpeg chunk segmenter for Hudl Fan Live, Hudl Schedule links, YouTube Live/VOD, and HLS."""

from __future__ import annotations

import asyncio
import base64
import datetime as dt
import logging
import re
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import AsyncIterator, Callable
from urllib.parse import parse_qs, unquote, urlparse

import httpx

from app.config import settings
from app.schemas import LiveStreamInspectResponse
from app.services.gcs_storage import validate_public_url
from app.services.hudl_stream import (
    _DEFAULT_HEADERS,
    infer_teams_from_title,
    inspect_hudl_stream,
    parse_hudl_fan_broadcast_id,
)
from app.services.live_game_xlsx import sanitize_stream_title_prefix
from app.services.media_prep import probe_video_metadata

logger = logging.getLogger(__name__)

_GQL_GET_SCHEDULE_ENTRY = """
query Web_Fan_GetScheduleEntry($scheduleEntryId: ID!) {
  scheduleEntry(id: $scheduleEntryId) {
    id
    date
    title
    opponentName
    homeAway
    broadcasts {
      id
      broadcastId
      title
      status
    }
  }
}
""".strip()


@dataclass
class CapturedChunk:
    index: int
    path: Path
    started_at_utc: dt.datetime
    duration_sec: float
    stream_offset_sec: float


def is_youtube_url(raw_url: str) -> bool:
    host = (urlparse((raw_url or "").strip()).hostname or "").lower()
    return any(
        host == domain or host.endswith("." + domain)
        for domain in ("youtube.com", "youtu.be", "youtube-nocookie.com")
    )


def parse_hudl_schedule_entry_id(raw_url: str) -> tuple[str | None, str | None]:
    """Extract (encoded_s_id, numeric_schedule_id) from fan.hudl.com/.../schedule?...&s=<base64>."""
    cleaned = (raw_url or "").strip()
    parsed = urlparse(cleaned)
    host = (parsed.hostname or "").lower()
    if not host.endswith("hudl.com") or not parsed.query:
        return None, None
    qs = parse_qs(parsed.query)
    s_vals = qs.get("s") or qs.get("scheduleEntryId")
    if not s_vals or not s_vals[0]:
        return None, None
    raw_s = unquote(s_vals[0]).strip()
    if raw_s.isdigit():
        enc = base64.b64encode(f"ScheduleEntry{raw_s}".encode("utf-8")).decode("ascii")
        return enc, raw_s
    padded = raw_s + ("=" * ((-len(raw_s)) % 4))
    try:
        decoded = base64.b64decode(padded).decode("utf-8", errors="ignore")
        m = re.search(r"(\d+)", decoded)
        if m:
            return padded, m.group(1)
    except Exception:
        pass
    return None, None


def _is_hls_playlist_live(hls_url: str) -> bool:
    """Return True if an HLS media playlist does NOT contain #EXT-X-ENDLIST (sliding live window)."""
    if not hls_url or ".m3u8" not in hls_url.lower():
        return False
    try:
        with httpx.Client(follow_redirects=True, timeout=10.0, headers=_DEFAULT_HEADERS) as client:
            resp = client.get(hls_url)
            if resp.status_code == 200 and "#EXTM3U" in resp.text:
                text = resp.text
                # Master playlists list variants rather than segments; check first variant if master
                if "#EXT-X-STREAM-INF:" in text:
                    for line in text.splitlines():
                        ln = line.strip()
                        if ln and not ln.startswith("#"):
                            from urllib.parse import urljoin
                            sub_resp = client.get(urljoin(str(resp.url), ln))
                            if sub_resp.status_code == 200 and "#EXTM3U" in sub_resp.text:
                                return "#EXT-X-ENDLIST" not in sub_resp.text
                            break
                return "#EXT-X-ENDLIST" not in text
    except Exception:
        pass
    return False


def _inspect_hudl_schedule_url(raw_url: str) -> LiveStreamInspectResponse:
    """Resolve a Hudl Fan schedule entry link (e.g., ?s=U2NoZWR1bGVFbnRyeTM1ODU3MTUw) to its live/archived broadcast."""
    enc_s, num_s = parse_hudl_schedule_entry_id(raw_url)
    parsed = urlparse(raw_url)
    qs = parse_qs(parsed.query)
    date_hint = (qs.get("date") or [""])[0].strip()

    # Infer school name from path segment after /organization/<id>/<school-slug>/
    org_match = re.search(r"/organization/\d+/([^/]+)", parsed.path)
    org_name = org_match.group(1).replace("-", " ").title() if org_match else ""
    org_name = re.sub(r"\bHigh School\b", "", org_name, flags=re.IGNORECASE).strip()

    broadcast_encoded: str | None = None
    broadcast_numeric: str | None = None
    title = ""
    opponent = ""
    scheduled_start_iso = ""

    with httpx.Client(follow_redirects=True, timeout=15.0, headers=_DEFAULT_HEADERS) as client:
        # 1. Try Hudl public GraphQL scheduleEntry query
        if enc_s:
            try:
                gql = client.post(
                    "https://www.hudl.com/api/public/graphql/query",
                    json={
                        "operationName": "Web_Fan_GetScheduleEntry",
                        "variables": {"scheduleEntryId": enc_s},
                        "query": _GQL_GET_SCHEDULE_ENTRY,
                    },
                )
                if gql.status_code == 200:
                    se = (gql.json().get("data") or {}).get("scheduleEntry") or {}
                    title = str(se.get("title") or "").strip()
                    opponent = str(se.get("opponentName") or "").strip()
                    if se.get("date"):
                        raw_se_date = str(se["date"]).strip()
                        if "T" in raw_se_date:
                            scheduled_start_iso = raw_se_date
                        m_dt = re.search(r"(\d{4}-\d{2}-\d{2})", raw_se_date)
                        if m_dt:
                            date_hint = m_dt.group(1)
                    bcasts = se.get("broadcasts") or []
                    for b in bcasts:
                        bid = str(b.get("broadcastId") or b.get("id") or "").strip()
                        if bid:
                            if bid.isdigit():
                                broadcast_numeric = bid
                                broadcast_encoded = base64.b64encode(f"Broadcast{bid}".encode()).decode("ascii")
                            else:
                                broadcast_encoded = bid
                            break
            except Exception as exc:
                logger.debug("Hudl schedule GraphQL lookup failed for %s: %s", enc_s, exc)

        # 2. Fallback: scrape public schedule page HTML for embedded Broadcast ID / watch?b= link
        if not broadcast_encoded and not broadcast_numeric:
            try:
                page = client.get(raw_url)
                if page.status_code == 200:
                    html = page.text
                    # Look for watch?b=<base64> or "broadcastId":"<digits>"
                    m_b = re.search(r"watch\?b=([A-Za-z0-9%+/=]+)", html)
                    if m_b:
                        broadcast_encoded = unquote(m_b.group(1))
                    else:
                        m_bid = re.search(r'"broadcastId"\s*:\s*"?(\d{5,12})"?', html)
                        if m_bid:
                            broadcast_numeric = m_bid.group(1)
                    if not title:
                        m_t = re.search(r"<title>([^<]+)</title>", html, flags=re.IGNORECASE)
                        if m_t:
                            title = re.sub(r"\s*\|\s*Hudl.*$", "", m_t.group(1)).strip()
            except Exception as exc:
                logger.debug("Hudl schedule HTML lookup failed: %s", exc)

    # If we found an attached broadcast ID, resolve it through inspect_hudl_stream!
    if broadcast_encoded or broadcast_numeric:
        b_param = broadcast_encoded or base64.b64encode(f"Broadcast{broadcast_numeric}".encode()).decode("ascii")
        watch_url = f"https://fan.hudl.com/watch?b={b_param}"
        try:
            hudl = inspect_hudl_stream(watch_url, probe_duration=False)
            live_flag = (
                hudl.status.lower() in ("live", "in_progress", "streaming", "broadcasting")
                or _is_hls_playlist_live(hudl.resolved_stream_url)
            )
            upcoming_flag = (not hudl.resolved_stream_url) and (
                hudl.status.lower() in ("upcoming", "scheduled", "pending", "")
            )
            clean_title = hudl.title or title or f"{org_name} vs {opponent}".strip(" vs")
            our_s, opp_s = infer_teams_from_title(clean_title, site_name=org_name, opponent_hint=opponent)
            return LiveStreamInspectResponse(
                stream_url=raw_url,
                source_kind="hudl_schedule",
                title=clean_title,
                suggested_file_prefix=sanitize_stream_title_prefix(clean_title, our_s, opp_s),
                game_date=hudl.game_date or date_hint,
                scheduled_start_at=scheduled_start_iso,
                status="Live" if live_flag else (hudl.status or ("Scheduled" if upcoming_flag else "Available")),
                is_live=live_flag or upcoming_flag,
                is_upcoming=upcoming_flag,
                duration_sec=hudl.duration_sec,
                resolved_stream_url=hudl.resolved_stream_url,
                suggested_our_team=our_s or org_name,
                suggested_opponent=opp_s or opponent,
                warning=hudl.warning if not upcoming_flag else (
                    "Broadcast is scheduled on Hudl Fan and has not started streaming yet. "
                    "Set the Scheduled Tip-Off Time below — CourtIQ will sleep with zero cost and auto-wake 10 minutes before tip-off."
                ),
            )
        except Exception as exc:
            logger.warning("Failed resolving broadcast from Hudl schedule entry %s: %s", num_s, exc)

    # No broadcast attached yet (scheduled future game!) — allow coach to schedule days ahead
    fallback_title = title or (f"{org_name} vs {opponent}" if (org_name and opponent) else f"Hudl Game {num_s or ''}".strip())
    return LiveStreamInspectResponse(
        stream_url=raw_url,
        source_kind="hudl_schedule",
        title=fallback_title,
        suggested_file_prefix=sanitize_stream_title_prefix(fallback_title, org_name, opponent),
        game_date=date_hint,
        scheduled_start_at=scheduled_start_iso,
        status="Scheduled (Waiting for Broadcast)",
        is_live=True,
        is_upcoming=True,
        resolved_stream_url="",
        suggested_our_team=org_name or "Maranatha Christian Academy",
        suggested_opponent=opponent or "Opponent",
        warning=(
            "This Hudl Fan schedule entry does not have an active live broadcast feed yet. "
            "Enter the Scheduled Tip-Off Time below — CourtIQ will stay asleep until 10 minutes before tip-off, then connect automatically."
        ),
    )


_YOUTUBE_BOT_CHECK_MARKERS = (
    "confirm you're not a bot",
    "confirm you’re not a bot",
    "sign in to confirm",
    "cookies-from-browser",
    "use --cookies",
)
_YOUTUBE_FORMAT_ERR_MARKERS = (
    "requested format is not available",
    "no video formats found",
    "only images are available",
)
_YOUTUBE_FALLBACK_CLIENTS: tuple[list[str], ...] = (
    ["tv"],
    ["android_vr"],
    ["ios"],
    ["mweb"],
)


def _is_youtube_bot_error(exc: Exception) -> bool:
    msg = str(exc or "").lower()
    return any(marker in msg for marker in _YOUTUBE_BOT_CHECK_MARKERS)


def _is_youtube_format_error(exc: Exception) -> bool:
    msg = str(exc or "").lower()
    return any(marker in msg for marker in _YOUTUBE_FORMAT_ERR_MARKERS)


def _resolve_youtube_cookiefile() -> str | None:
    """Return path to a non-empty Netscape cookies.txt file for yt-dlp if configured/present."""
    candidates: list[Path] = []
    configured = (settings.youtube_cookies_file or "").strip()
    if configured:
        candidates.append(Path(configured))
    candidates.extend([Path("./data/youtube_cookies.txt"), Path("/app/data/youtube_cookies.txt")])

    seen: set[str] = set()
    for path in candidates:
        key = str(path)
        if key in seen:
            continue
        seen.add(key)
        try:
            if path.is_file() and path.stat().st_size > 0:
                return str(path)
        except OSError:
            continue
    return None


def _run_yt_dlp_with_fallback(base_opts: dict, action: Callable, *, context_label: str):
    """Run a yt-dlp operation with configured cookies, JS runtimes, and automatic player_client fallback."""
    import yt_dlp

    cookie_path = _resolve_youtube_cookiefile()
    attempts: list[tuple[str, dict]] = []

    def _make_opts(
        player_clients: list[str] | None = None,
        use_cookies: bool = True,
        drop_format: bool = False,
    ) -> dict:
        opts = dict(base_opts)
        opts.setdefault("js_runtimes", {"deno": {}, "node": {}})
        if drop_format:
            opts.pop("format", None)
            opts["ignore_no_formats_error"] = True
        if use_cookies and cookie_path:
            opts["cookiefile"] = cookie_path
        if player_clients:
            existing_args = dict(opts.get("extractor_args") or {})
            yt_args = dict(existing_args.get("youtube") or {})
            yt_args["player_client"] = player_clients
            existing_args["youtube"] = yt_args
            opts["extractor_args"] = existing_args
        return opts

    attempts.append(("default", _make_opts(None, use_cookies=True)))
    for clients in _YOUTUBE_FALLBACK_CLIENTS:
        attempts.append((",".join(clients), _make_opts(clients, use_cookies=True)))
    if cookie_path:
        attempts.append(("tv-no-cookies", _make_opts(["tv"], use_cookies=False)))
    if base_opts.get("skip_download") and "format" in base_opts:
        attempts.append(("metadata-no-format", _make_opts(None, use_cookies=True, drop_format=True)))

    last_bot_exc: Exception | None = None
    last_retryable_exc: Exception | None = None
    for label, opts in attempts:
        try:
            with yt_dlp.YoutubeDL(opts) as ydl:
                return action(ydl)
        except Exception as exc:
            if _is_youtube_bot_error(exc):
                logger.warning("yt-dlp hit YouTube bot check (%s, client=%s): %s", context_label, label, exc)
                last_bot_exc = exc
                last_retryable_exc = exc
                continue
            if _is_youtube_format_error(exc):
                logger.warning("yt-dlp format unavailable (%s, client=%s): %s", context_label, label, exc)
                last_retryable_exc = exc
                continue
            raise RuntimeError(f"{context_label}: {exc}") from exc

    if last_bot_exc is not None and last_retryable_exc is last_bot_exc:
        if cookie_path:
            raise RuntimeError(
                f"{context_label}: YouTube blocked this server with a bot-verification check even with the saved cookies file. "
                "Your YouTube cookies may have expired — export a fresh cookies.txt from a logged-in browser and update it in "
                "Settings → API & Workspace Connections."
            ) from last_bot_exc
        raise RuntimeError(
            f"{context_label}: YouTube blocked this server's IP with a bot-verification check ('Sign in to confirm you're not a bot'). "
            "Export your YouTube cookies.txt from a logged-in browser and paste or upload it in "
            "Settings → API & Workspace Connections (or save it to ./data/youtube_cookies.txt), then retry."
        ) from last_bot_exc

    raise RuntimeError(f"{context_label}: {last_retryable_exc}") from last_retryable_exc


def _inspect_youtube_url(raw_url: str) -> LiveStreamInspectResponse:
    """Resolve a YouTube Live stream or standard YouTube VOD video via yt-dlp."""
    ydl_opts = {
        "quiet": True,
        "no_warnings": True,
        "skip_download": True,
        "noplaylist": True,
        "format": "best[height<=720]/bestvideo[height<=720]+bestaudio/best/bestvideo+bestaudio",
        "socket_timeout": 15,
    }
    info = _run_yt_dlp_with_fallback(
        ydl_opts,
        lambda ydl: ydl.extract_info(raw_url, download=False),
        context_label="Could not inspect YouTube video/stream via yt-dlp",
    )

    if not isinstance(info, dict):
        raise RuntimeError("YouTube inspection returned empty metadata.")

    title = str(info.get("title") or "YouTube Basketball Stream").strip()
    is_live = bool(info.get("is_live")) or str(info.get("live_status") or "").lower() == "is_live"
    is_upcoming = str(info.get("live_status") or "").lower() == "is_upcoming"
    duration_sec = float(info.get("duration") or 0.0)
    resolved_url = str(info.get("manifest_url") or info.get("url") or "").strip()

    scheduled_start_iso = ""
    rel_ts = info.get("release_timestamp")
    if is_upcoming and isinstance(rel_ts, (int, float)) and rel_ts > 0:
        scheduled_start_iso = dt.datetime.fromtimestamp(rel_ts, tz=dt.timezone.utc).isoformat()

    # Format upload_date YYYYMMDD -> YYYY-MM-DD
    game_date = ""
    raw_ud = str(info.get("upload_date") or "").strip()
    if len(raw_ud) == 8 and raw_ud.isdigit():
        game_date = f"{raw_ud[:4]}-{raw_ud[4:6]}-{raw_ud[6:8]}"
    elif scheduled_start_iso:
        from zoneinfo import ZoneInfo
        game_date = dt.datetime.fromisoformat(scheduled_start_iso).astimezone(ZoneInfo("America/Chicago")).strftime("%Y-%m-%d")

    our_s, opp_s = infer_teams_from_title(title)
    source_kind = "youtube_live" if (is_live or is_upcoming) else "youtube_vod"
    status = "Live" if is_live else ("Upcoming" if is_upcoming else "Recorded YouTube Video")
    warning = ""
    if is_upcoming:
        warning = "This YouTube livestream is scheduled. CourtIQ will sleep until 10 minutes before the scheduled start time, then connect automatically."
    elif not resolved_url and not is_upcoming:
        warning = "YouTube metadata loaded, stream URL will be resolved directly by yt-dlp when watching begins."

    return LiveStreamInspectResponse(
        stream_url=raw_url,
        source_kind=source_kind,
        title=title,
        suggested_file_prefix=sanitize_stream_title_prefix(title, our_s, opp_s),
        game_date=game_date,
        scheduled_start_at=scheduled_start_iso,
        status=status,
        is_live=is_live or is_upcoming,
        is_upcoming=is_upcoming,
        duration_sec=duration_sec,
        resolved_stream_url=resolved_url,
        suggested_our_team=our_s,
        suggested_opponent=opp_s,
        warning=warning,
    )


def inspect_live_stream_url(raw_url: str) -> LiveStreamInspectResponse:
    """Unified inspector for Hudl Fan Live, Hudl Schedule entries, YouTube Live/VOD, HLS .m3u8, and direct MP4."""
    cleaned = (raw_url or "").strip()
    parsed = urlparse(cleaned)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise ValueError("Please enter a valid https:// Hudl Fan, YouTube, or HLS stream URL.")
    validate_public_url(cleaned)

    # 1. YouTube Live or YouTube VOD
    if is_youtube_url(cleaned):
        return _inspect_youtube_url(cleaned)

    # 2. Hudl Fan schedule link (?s=ScheduleEntry...)
    enc_s, num_s = parse_hudl_schedule_entry_id(cleaned)
    enc_b, num_b = parse_hudl_fan_broadcast_id(cleaned)
    if (enc_s or num_s) and not num_b:
        return _inspect_hudl_schedule_url(cleaned)

    # 3. Hudl Fan Watch / vCloud / Direct HLS / Direct MP4
    hudl = inspect_hudl_stream(cleaned, probe_duration=False)
    live_flag = (
        hudl.status.lower() in ("live", "in_progress", "streaming", "broadcasting")
        or _is_hls_playlist_live(hudl.resolved_stream_url)
    )
    upcoming_flag = (not hudl.resolved_stream_url) and hudl.status.lower() in ("upcoming", "scheduled")
    if not live_flag and hudl.resolved_stream_url and hudl.duration_sec <= 0:
        try:
            meta = probe_video_metadata(hudl.resolved_stream_url)
            hudl.duration_sec = float(meta.get("duration_sec") or 0.0)
        except Exception:
            pass

    return LiveStreamInspectResponse(
        stream_url=cleaned,
        source_kind=hudl.source_kind,
        title=hudl.title,
        suggested_file_prefix=sanitize_stream_title_prefix(hudl.title, hudl.suggested_team_a, hudl.suggested_team_b),
        game_date=hudl.game_date,
        status="Live" if live_flag else (hudl.status or "Available"),
        is_live=live_flag or upcoming_flag,
        is_upcoming=upcoming_flag,
        duration_sec=hudl.duration_sec,
        resolved_stream_url=hudl.resolved_stream_url,
        suggested_our_team=hudl.suggested_team_a,
        suggested_opponent=hudl.suggested_team_b,
        warning=hudl.warning,
    )


def download_vod_video(
    stream_url: str,
    source_kind: str,
    dest_mp4: Path,
    on_progress: Callable[[str], None] | None = None,
) -> Path:
    """Download a recorded YouTube VOD or Hudl/HLS VOD to a clean local MP4 for sequential chunk analysis."""
    dest_mp4.parent.mkdir(parents=True, exist_ok=True)

    if source_kind == "youtube_vod" or is_youtube_url(stream_url):
        import time

        out_tpl = str(dest_mp4.with_suffix(".%(ext)s"))
        last_emit = [0.0]

        def _progress_hook(d: dict) -> None:
            if not on_progress:
                return
            status = d.get("status")
            if status == "downloading":
                now = time.monotonic()
                if now - last_emit[0] < 2.0:
                    return
                last_emit[0] = now
                downloaded = float(d.get("downloaded_bytes") or 0)
                total = float(d.get("total_bytes") or d.get("total_bytes_estimate") or 0)
                speed = float(d.get("speed") or 0)
                dl_mb = downloaded / (1024 * 1024)
                if total > 0:
                    tot_mb = total / (1024 * 1024)
                    pct = min(100, int(round((downloaded / total) * 100)))
                    spd_str = f" @ {speed / (1024 * 1024):.1f} MB/s" if speed > 0 else ""
                    on_progress(f"Downloading recorded YouTube video… {pct}% ({dl_mb:.0f} / {tot_mb:.0f} MB{spd_str})")
                else:
                    on_progress(f"Downloading recorded YouTube video… {dl_mb:.1f} MB")
            elif status == "finished":
                on_progress("Download complete — finalizing MP4 before Tip-Off scan…")

        ydl_opts = {
            "quiet": True,
            "no_warnings": True,
            "noplaylist": True,
            "format": "bestvideo[height<=720]+bestaudio/best[height<=720]/bestvideo+bestaudio/best",
            "merge_output_format": "mp4",
            "outtmpl": out_tpl,
        }
        if on_progress:
            ydl_opts["progress_hooks"] = [_progress_hook]
        _run_yt_dlp_with_fallback(
            ydl_opts,
            lambda ydl: ydl.download([stream_url]),
            context_label="Could not download YouTube video via yt-dlp",
        )
        if dest_mp4.exists() and dest_mp4.stat().st_size > 0:
            return dest_mp4
        # Find whatever extension yt-dlp wrote and remux to mp4
        candidates = sorted(dest_mp4.parent.glob(f"{dest_mp4.stem}.*"))
        if candidates:
            return candidates[0]
        raise RuntimeError("yt-dlp finished without writing a playable video file.")

    # Hudl VOD / HLS VOD / direct MP4
    from app.services.hudl_stream import capture_hudl_stream_to_mp4

    capture_hudl_stream_to_mp4(stream_url=stream_url, dest_mp4=dest_mp4)
    return dest_mp4


def slice_vod_chunk(
    source_mp4: Path,
    chunk_idx: int,
    start_sec: float,
    duration_sec: float,
    out_dir: Path,
    fps: float = 2.0,
) -> Path:
    """Slice a clean, Gemini-ready 720p MP4 chunk from a local VOD file."""
    out_dir.mkdir(parents=True, exist_ok=True)
    out_path = out_dir / f"chunk_{chunk_idx:05d}.mp4"
    cmd = [
        "ffmpeg", "-y", "-loglevel", "error",
        "-ss", f"{max(0.0, start_sec):.2f}",
        "-i", str(source_mp4),
        "-t", f"{max(1.0, duration_sec):.2f}",
        "-vf", f"scale='min(1280,iw)':-2,fps={fps:.2f}",
        "-c:v", "libx264", "-profile:v", "main", "-preset", "ultrafast",
        "-crf", "24", "-pix_fmt", "yuv420p",
        "-c:a", "aac", "-b:a", "96k",
        "-movflags", "+faststart",
        str(out_path),
    ]
    res = subprocess.run(cmd, capture_output=True, text=True)
    if res.returncode != 0 or not out_path.exists() or out_path.stat().st_size == 0:
        raise RuntimeError(f"FFmpeg VOD chunk slice failed at {start_sec:.1f}s: {res.stderr[-300:]}")
    return out_path


class LiveStreamSegmenter:
    """Continuously records a live HLS/RTMP/YouTube stream into rolling 30s MP4 chunks with auto-reconnect."""

    def __init__(
        self,
        stream_url: str,
        chunks_dir: Path,
        chunk_seconds: int = 30,
        resolve_url_fn: Callable[[], str] | None = None,
        timeline_offset_sec: float = 0.0,
        start_index: int = 0,
    ) -> None:
        self.stream_url = stream_url
        self.chunks_dir = chunks_dir
        self.chunk_seconds = max(15, int(chunk_seconds or 30))
        self.resolve_url_fn = resolve_url_fn
        self.timeline_offset_sec = max(0.0, float(timeline_offset_sec or 0.0))
        self.start_index = max(0, int(start_index or 0))
        self._proc: subprocess.Popen | None = None
        self._stopped = False

    def stop(self) -> None:
        self._stopped = True
        proc = self._proc
        if proc is not None and proc.poll() is None:
            try:
                proc.terminate()
                proc.wait(timeout=5)
            except Exception:
                try:
                    proc.kill()
                except Exception:
                    pass

    def _spawn_ffmpeg(self, media_url: str, start_number: int) -> subprocess.Popen:
        self.chunks_dir.mkdir(parents=True, exist_ok=True)
        pattern = str(self.chunks_dir / "live_%05d.mp4")
        seg = str(self.chunk_seconds)
        cmd = [
            "ffmpeg", "-y", "-loglevel", "error",
            "-fflags", "+genpts",
            "-reconnect", "1",
            "-reconnect_streamed", "1",
            "-reconnect_at_eof", "1",
            "-reconnect_delay_max", "10",
            "-rw_timeout", "15000000",
            "-i", media_url,
            "-vf", "scale='min(1280,iw)':-2,fps=2.0",
            "-c:v", "libx264", "-profile:v", "main", "-preset", "ultrafast",
            "-crf", "24", "-pix_fmt", "yuv420p",
            "-force_key_frames", f"expr:gte(t,n_forced*{seg})",
            "-c:a", "aac", "-b:a", "96k",
            "-f", "segment",
            "-segment_time", seg,
            "-segment_start_number", str(start_number),
            "-reset_timestamps", "1",
            "-segment_format", "mp4",
            "-segment_format_options", "movflags=+faststart",
            pattern,
        ]
        return subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True)

    async def iter_chunks(
        self,
        max_reconnects: int = 12,
        should_stop: Callable[[], bool] | None = None,
    ) -> AsyncIterator[CapturedChunk]:
        """Yield finalized rolling MP4 chunks asynchronously until stream ends or stop() is called."""
        next_idx = self.start_index
        reconnects = 0
        cumulative_sec = self.timeline_offset_sec
        current_url = self.stream_url

        while not self._stopped and not (should_stop and should_stop()):
            if not current_url and self.resolve_url_fn:
                try:
                    current_url = await asyncio.to_thread(self.resolve_url_fn)
                except Exception as exc:
                    logger.debug("Live stream URL resolve retry failed: %s", exc)
                    current_url = ""
            if not current_url:
                await asyncio.sleep(15.0)
                continue

            validate_public_url(current_url)
            self._proc = self._spawn_ffmpeg(current_url, start_number=next_idx)
            chunk_wall_start = dt.datetime.now(dt.timezone.utc)

            while not self._stopped and not (should_stop and should_stop()):
                curr_path = self.chunks_dir / f"live_{next_idx:05d}.mp4"
                next_path = self.chunks_dir / f"live_{next_idx + 1:05d}.mp4"

                # A chunk is finalized on disk as soon as FFmpeg opens the next segment file
                if curr_path.exists() and next_path.exists() and curr_path.stat().st_size > 1024:
                    dur = float(self.chunk_seconds)
                    yield CapturedChunk(
                        index=next_idx,
                        path=curr_path,
                        started_at_utc=chunk_wall_start,
                        duration_sec=dur,
                        stream_offset_sec=cumulative_sec,
                    )
                    cumulative_sec += dur
                    chunk_wall_start = dt.datetime.now(dt.timezone.utc)
                    next_idx += 1
                    reconnects = 0
                    continue

                if self._proc.poll() is not None:
                    # Flush any final trailing segment written before FFmpeg exited
                    if curr_path.exists() and curr_path.stat().st_size > 1024:
                        meta = probe_video_metadata(curr_path)
                        dur = float(meta.get("duration_sec") or self.chunk_seconds)
                        if dur >= 3.0:
                            yield CapturedChunk(
                                index=next_idx,
                                path=curr_path,
                                started_at_utc=chunk_wall_start,
                                duration_sec=dur,
                                stream_offset_sec=cumulative_sec,
                            )
                            cumulative_sec += dur
                            next_idx += 1
                    break

                await asyncio.sleep(1.5)

            if self._stopped or (should_stop and should_stop()):
                break

            reconnects += 1
            if reconnects > max_reconnects:
                logger.info("LiveStreamSegmenter reached max reconnects (%d); ending stream capture.", max_reconnects)
                break

            logger.warning("Live stream FFmpeg exited; attempting reconnect %d/%d in 6s…", reconnects, max_reconnects)
            await asyncio.sleep(6.0)
            if self.resolve_url_fn:
                try:
                    refreshed = await asyncio.to_thread(self.resolve_url_fn)
                    if refreshed:
                        current_url = refreshed
                except Exception:
                    pass

        self.stop()
