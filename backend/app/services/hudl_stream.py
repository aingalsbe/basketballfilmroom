"""Hudl Fan (fan.hudl.com / vcloud.hudl.com) stream resolver, metadata inspector, and FFmpeg HLS capture."""

from __future__ import annotations

import base64
import logging
import re
import subprocess
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Callable
from urllib.parse import parse_qs, unquote, urljoin, urlparse

import httpx

from app.schemas import HudlStreamInspectResponse, HudlStreamVariant
from app.services.gcs_storage import resolve_hudl_video_url, validate_public_url
from app.services.media_prep import format_seconds_to_ts, probe_video_metadata

logger = logging.getLogger(__name__)

_DEFAULT_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
    ),
    "Accept": "application/json, application/xml, text/html, */*",
    "Origin": "https://fan.hudl.com",
    "Referer": "https://fan.hudl.com/",
}

_GQL_GET_BROADCAST = """
query Web_Fan_GetBroadcast_r1($broadcastId: ID, $internalBroadcastId: String) {
  broadcast(broadcastId: $broadcastId, internalBroadcastId: $internalBroadcastId) {
    id
    broadcastId
    internalId
    title
    description
    broadcastDateUtc
    duration
    downloadUrl
    embedCodeSrc
    available
    requireLogin
    accessPassIds
    siteTitle
    status
    largeThumbnail
    scheduleEntrySummary {
      gameType
      score1
      score2
      opponentDetails {
        name
        shortName
        primaryColor
        secondaryColor
      }
    }
  }
}
""".strip()

StreamProgressHook = Callable[[int, str], None]


def parse_hudl_fan_broadcast_id(raw_url: str) -> tuple[str | None, str | None]:
    """Extract (encoded_b_id, numeric_broadcast_id) from fan.hudl.com or vcloud.hudl.com URLs.

    Examples:
      - https://fan.hudl.com/.../watch?b=QnJvYWRjYXN0NDk3NTc3Mg%3D%3D&shared=true
        -> ("QnJvYWRjYXN0NDk3NTc3Mg==", "4975772")
      - https://vcloud.hudl.com/broadcast/embed/4975772?autoplay=0
        -> (None, "4975772")
    """
    cleaned = (raw_url or "").strip()
    parsed = urlparse(cleaned)
    host = (parsed.hostname or "").lower()

    # Pattern 1: fan.hudl.com/.../watch?b=<base64>
    if host.endswith("hudl.com") and parsed.query:
        qs = parse_qs(parsed.query)
        b_vals = qs.get("b") or qs.get("broadcastId")
        if b_vals and b_vals[0]:
            raw_b = unquote(b_vals[0]).strip()
            if raw_b.isdigit():
                encoded = base64.b64encode(f"Broadcast{raw_b}".encode("utf-8")).decode("ascii")
                return encoded, raw_b
            padded = raw_b + ("=" * ((-len(raw_b)) % 4))
            try:
                decoded = base64.b64decode(padded).decode("utf-8", errors="ignore")
                m = re.search(r"(\d+)", decoded)
                if m:
                    return padded, m.group(1)
            except Exception:
                pass

    # Pattern 2: vcloud.hudl.com/broadcast/embed/4975772 or vcloud.blueframetech.com/.../4975772
    if host.endswith("hudl.com") or host.endswith("blueframetech.com"):
        m = re.search(r"/(?:broadcast/(?:embed|vmap|info)|file/broadcast)/(\d+)", parsed.path)
        if m:
            num_id = m.group(1)
            encoded = base64.b64encode(f"Broadcast{num_id}".encode("utf-8")).decode("ascii")
            return encoded, num_id

    return None, None


def _clean_team_label(raw: str) -> str:
    """Strip common gym/date/sport noise from a Hudl broadcast team fragment."""
    text = (raw or "").strip()
    # Remove trailing dates like 12/1/2026 or 2026-12-01
    text = re.sub(r"\b\d{1,2}/\d{1,2}/\d{2,4}\b", "", text)
    text = re.sub(r"\b\d{4}-\d{2}-\d{2}\b", "", text)
    # Remove gym/location suffixes
    text = re.sub(
        r"\b(?:main\s+gym|aux(?:iliary)?\s+gym|fieldhouse|gymnasium|arena|court\s*\d*|varsity|jv|junior\s+varsity|freshman|boys|girls|hs|high\s+school|basketball)\b",
        "",
        text,
        flags=re.IGNORECASE,
    )
    text = re.sub(r"[-:|•–—]+", " ", text)
    text = re.sub(r"\s+", " ", text).strip(" .,")
    return text


def infer_teams_from_title(title: str, site_name: str = "", opponent_hint: str = "") -> tuple[str, str]:
    """Infer (team_a_name, team_b_name) cleanly from a Hudl Fan broadcast title."""
    cleaned_title = (title or "").strip()
    if cleaned_title:
        # Match "Team A vs Team B", "Team A vs. Team B", "Team A @ Team B", "Team A at Team B"
        m = re.split(r"\s+(?:vs\.?|v\.?|@|at)\s+", cleaned_title, maxsplit=1, flags=re.IGNORECASE)
        if len(m) == 2:
            left = _clean_team_label(m[0])
            right = _clean_team_label(m[1])
            if left and right:
                return left, right

    team_a = _clean_team_label(site_name) or (site_name.strip() if site_name else "") or "Home Team"
    team_b = _clean_team_label(opponent_hint) or (opponent_hint.strip() if opponent_hint else "") or "Away Team"
    return team_a, team_b


def parse_hls_master_variants(master_text: str, master_url: str) -> list[HudlStreamVariant]:
    """Parse an HLS #EXTM3U master playlist into concrete variant streams."""
    lines = [line.strip() for line in (master_text or "").splitlines() if line.strip()]
    variants: list[HudlStreamVariant] = []
    for idx, line in enumerate(lines):
        if line.startswith("#EXT-X-STREAM-INF:") and idx + 1 < len(lines):
            next_line = lines[idx + 1]
            if next_line.startswith("#"):
                continue
            res_m = re.search(r"RESOLUTION=(\d+)x(\d+)", line)
            bw_m = re.search(r"BANDWIDTH=(\d+)", line)
            width, height = (int(res_m.group(1)), int(res_m.group(2))) if res_m else (0, 0)
            bw = int(bw_m.group(1)) if bw_m else 0
            variants.append(
                HudlStreamVariant(
                    width=width,
                    height=height,
                    bandwidth=bw,
                    url=urljoin(master_url, next_line),
                )
            )
    variants.sort(key=lambda v: (v.height, v.bandwidth), reverse=True)
    return variants


def select_optimal_hls_variant(variants: list[HudlStreamVariant], fallback_url: str) -> tuple[str, int, int]:
    """Pick the best variant for basketball film scouting: prefer 720p (sharp jerseys, 4x faster than 1080p)."""
    if not variants:
        return fallback_url, 0, 0
    # Prefer closest to 720p (between 540p and 1080p) so jersey numbers remain legible while download stays lean
    ranked = sorted(
        variants,
        key=lambda v: (
            abs((v.height or 720) - 720),
            0 if (v.height or 0) <= 1080 else 1,
            -v.bandwidth,
        ),
    )
    chosen = ranked[0]
    return chosen.url, chosen.width, chosen.height


def _extract_iso_date(raw: str) -> str:
    m = re.search(r"(\d{4}-\d{2}-\d{2})", raw or "")
    if m:
        return m.group(1)
    m2 = re.search(r"(\d{1,2})/(\d{1,2})/(\d{4})", raw or "")
    if m2:
        month, day, year = int(m2.group(1)), int(m2.group(2)), int(m2.group(3))
        return f"{year:04d}-{month:02d}-{day:02d}"
    return ""


def _parse_vmap_xml(xml_text: str) -> dict:
    """Parse vcloud.hudl.com VMAP XML to extract stream URL, title, site, date, status, and geoblock state."""
    root = ET.fromstring(xml_text)
    info: dict = {
        "title": "",
        "site_name": "",
        "date": "",
        "status": "",
        "stream_url": "",
        "poster_url": "",
        "geoblocked": False,
        "content_type": "",
    }
    site_el = root.find(".//Site")
    if site_el is not None:
        info["site_name"] = (site_el.attrib.get("name") or "").strip()
    b_el = root.find(".//Broadcast")
    if b_el is not None:
        info["title"] = (b_el.attrib.get("title") or "").strip()
        info["date"] = (b_el.attrib.get("date") or "").strip()
        info["status"] = (b_el.attrib.get("status") or "").strip()
    c_el = root.find(".//Content")
    if c_el is not None:
        info["stream_url"] = (c_el.text or "").strip()
        info["geoblocked"] = (c_el.attrib.get("geoblocked") or "").lower() == "true"
        info["content_type"] = (c_el.attrib.get("type") or "").strip()
    p_el = root.find(".//Poster")
    if p_el is not None:
        info["poster_url"] = (p_el.text or "").strip()
    return info


def inspect_hudl_stream(raw_url: str, probe_duration: bool = True) -> HudlStreamInspectResponse:
    """Resolve any Hudl Fan watch URL, vCloud embed URL, direct HLS .m3u8, or Hudl export URL into metadata & stream URL."""
    cleaned = (raw_url or "").strip()
    parsed = urlparse(cleaned)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise ValueError("Please enter a valid https:// Hudl stream or video URL.")

    validate_public_url(cleaned)
    encoded_b, numeric_id = parse_hudl_fan_broadcast_id(cleaned)

    # Case 1: Direct HLS .m3u8 URL
    if ".m3u8" in parsed.path.lower():
        variants: list[HudlStreamVariant] = []
        chosen_url, width, height = cleaned, 0, 0
        with httpx.Client(follow_redirects=True, timeout=15.0, headers=_DEFAULT_HEADERS) as client:
            resp = client.get(cleaned)
            validate_public_url(str(resp.url))
            if resp.status_code >= 400:
                raise RuntimeError(f"HLS stream returned HTTP {resp.status_code}.")
            variants = parse_hls_master_variants(resp.text, str(resp.url))
            chosen_url, width, height = select_optimal_hls_variant(variants, str(resp.url))
        duration_sec = 0.0
        if probe_duration:
            meta = probe_video_metadata(chosen_url)
            duration_sec = float(meta.get("duration_sec", 0.0) or 0.0)
            width = width or int(meta.get("width", 0) or 0)
            height = height or int(meta.get("height", 0) or 0)
        return HudlStreamInspectResponse(
            hudl_url=cleaned,
            source_kind="hls",
            title="Hudl HLS Stream",
            status="Available",
            duration_sec=duration_sec,
            width=width,
            height=height,
            resolved_stream_url=chosen_url,
            suggested_team_a="Home Team",
            suggested_team_b="Away Team",
            variants=variants,
        )

    # Case 2: Hudl Fan watch URL or vCloud embed URL
    if numeric_id:
        source_kind = "hudl_fan" if "fan.hudl.com" in (parsed.hostname or "").lower() else "vcloud"
        title = ""
        site_name = ""
        raw_date = ""
        status = ""
        poster_url = ""
        stream_url = ""
        opponent_hint = ""
        requires_login = False
        is_paywalled = False
        geoblocked = False

        with httpx.Client(follow_redirects=True, timeout=20.0, headers=_DEFAULT_HEADERS) as client:
            # 2a. Query vcloud.hudl.com VMAP (primary source of the HLS m3u8 manifest!)
            vmap_url = f"https://vcloud.hudl.com/api/broadcast/vmap/{numeric_id}"
            try:
                vmap_resp = client.get(vmap_url)
                if vmap_resp.status_code == 200 and "<VMAP" in vmap_resp.text:
                    vmap = _parse_vmap_xml(vmap_resp.text)
                    title = vmap["title"] or title
                    site_name = vmap["site_name"] or site_name
                    raw_date = vmap["date"] or raw_date
                    status = vmap["status"] or status
                    poster_url = vmap["poster_url"] or poster_url
                    stream_url = vmap["stream_url"] or stream_url
                    geoblocked = bool(vmap["geoblocked"])
            except Exception as exc:
                logger.warning("Hudl vCloud VMAP lookup failed for broadcast %s: %s", numeric_id, exc)

            # 2b. Query Hudl public GraphQL for schedule metadata, login/paywall flags, or direct downloadUrl
            if encoded_b:
                try:
                    gql_resp = client.post(
                        "https://www.hudl.com/api/public/graphql/query",
                        json={
                            "operationName": "Web_Fan_GetBroadcast_r1",
                            "variables": {"broadcastId": encoded_b, "internalBroadcastId": None},
                            "query": _GQL_GET_BROADCAST,
                        },
                    )
                    if gql_resp.status_code == 200:
                        bdata = (gql_resp.json().get("data") or {}).get("broadcast") or {}
                        title = title or (bdata.get("title") or "")
                        site_name = site_name or (bdata.get("siteTitle") or "")
                        raw_date = raw_date or (bdata.get("broadcastDateUtc") or "")
                        status = status or (bdata.get("status") or "")
                        poster_url = poster_url or (bdata.get("largeThumbnail") or "")
                        req_login_raw = str(bdata.get("requireLogin") or "no").lower()
                        requires_login = req_login_raw not in ("no", "false", "none", "")
                        access_passes = bdata.get("accessPassIds")
                        is_paywalled = bool(access_passes)
                        if not stream_url and bdata.get("downloadUrl"):
                            stream_url = str(bdata["downloadUrl"]).strip()
                        sched = bdata.get("scheduleEntrySummary") or {}
                        opp_details = sched.get("opponentDetails") or {}
                        if opp_details.get("name"):
                            opponent_hint = str(opp_details["name"]).strip()
                except Exception as exc:
                    logger.warning("Hudl GraphQL lookup failed for broadcast %s: %s", numeric_id, exc)

            # 2c. Legacy BlueFrame fallback if VMAP didn't return a stream URL
            if not stream_url:
                for legacy_url in (
                    f"https://vcloud.hudl.com/file/broadcast/{numeric_id}.m3u8?hfr=1",
                    f"https://vcloud.blueframetech.com/file/broadcast/{numeric_id}.m3u8?hfr=1",
                ):
                    try:
                        lresp = client.get(legacy_url)
                        if lresp.status_code == 200 and "#EXTM3U" in lresp.text:
                            stream_url = str(lresp.url)
                            break
                    except Exception:
                        continue

            variants: list[HudlStreamVariant] = []
            chosen_url = stream_url
            width = 0
            height = 0

            if stream_url:
                validate_public_url(stream_url)
                if ".m3u8" in stream_url.lower():
                    try:
                        mresp = client.get(stream_url)
                        validate_public_url(str(mresp.url))
                        if mresp.status_code == 200 and "#EXTM3U" in mresp.text:
                            variants = parse_hls_master_variants(mresp.text, str(mresp.url))
                            chosen_url, width, height = select_optimal_hls_variant(variants, str(mresp.url))
                    except Exception as exc:
                        logger.warning("Master m3u8 variant inspection failed for %s: %s", numeric_id, exc)

        duration_sec = 0.0
        if probe_duration and chosen_url:
            try:
                meta = probe_video_metadata(chosen_url)
                duration_sec = float(meta.get("duration_sec", 0.0) or 0.0)
                width = width or int(meta.get("width", 0) or 0)
                height = height or int(meta.get("height", 0) or 0)
            except Exception as exc:
                logger.warning("ffprobe failed on Hudl stream %s: %s", numeric_id, exc)

        team_a, team_b = infer_teams_from_title(title, site_name=site_name, opponent_hint=opponent_hint)
        game_date = _extract_iso_date(raw_date) or _extract_iso_date(title)

        warning_parts: list[str] = []
        if not chosen_url:
            if is_paywalled or requires_login:
                warning_parts.append(
                    "This Hudl Fan broadcast appears to require a pass or login. Download the MP4 or upload a local film file instead."
                )
            elif geoblocked:
                warning_parts.append("This Hudl broadcast is geo-blocked for the server region.")
            elif status.lower() in ("upcoming", "scheduled"):
                warning_parts.append("This Hudl broadcast has not started or finished archiving yet.")
            else:
                warning_parts.append("Could not resolve a playable HLS stream URL from this Hudl link.")
        elif duration_sec > 5400:  # > 90 minutes (typical multi-game Main Gym broadcast!)
            warning_parts.append(
                f"Long broadcast detected ({format_seconds_to_ts(duration_sec)} — likely multiple games in one gym stream). "
                "Enter Start & End timestamps (e.g., 02:15:00 – 03:30:00) to scout only the target game."
            )

        return HudlStreamInspectResponse(
            hudl_url=cleaned,
            source_kind=source_kind,
            broadcast_id=numeric_id,
            title=title or f"Hudl Broadcast {numeric_id}",
            site_name=site_name,
            game_date=game_date,
            status=status or "Available",
            duration_sec=duration_sec,
            width=width,
            height=height,
            resolved_stream_url=chosen_url,
            poster_url=poster_url,
            suggested_team_a=team_a,
            suggested_team_b=team_b,
            requires_login=requires_login,
            is_paywalled=is_paywalled,
            geoblocked=geoblocked,
            warning=" ".join(warning_parts),
            variants=variants,
        )

    # Case 2.5: Private Hudl coach/team library pages (app.hudl.com/watch/... or hudl.com/video/...)
    host_lower = (parsed.hostname or "").lower()
    is_hudl_export_tracker = "notifications-tracking" in parsed.path.lower() or "forward=" in (parsed.query or "").lower()
    if (
        not is_hudl_export_tracker
        and (
            host_lower == "app.hudl.com"
            or (
                host_lower in ("hudl.com", "www.hudl.com")
                and any(seg in parsed.path.lower() for seg in ("/watch/", "/video/", "/library/", "/team/"))
            )
        )
    ):
        return HudlStreamInspectResponse(
            hudl_url=cleaned,
            source_kind="hudl_fan",
            title="Private Hudl Team Film (Login Required)",
            status="Login Required",
            resolved_stream_url="",
            requires_login=True,
            warning=(
                "This is a private Hudl team library URL (app.hudl.com) that requires a coach login and cannot be streamed directly. "
                "Either export the game from Hudl and paste the 'Export Ready' email download link, download & upload the MP4 below, "
                "or paste a public fan.hudl.com broadcast link."
            ),
        )

    # Case 3: Hudl export email tracker or direct MP4 URL
    resolved_direct = resolve_hudl_video_url(cleaned)
    validate_public_url(resolved_direct)
    duration_sec = 0.0
    width = 0
    height = 0
    probe_ok = False
    if probe_duration:
        try:
            meta = probe_video_metadata(resolved_direct)
            duration_sec = float(meta.get("duration_sec", 0.0) or 0.0)
            width = int(meta.get("width", 0) or 0)
            height = int(meta.get("height", 0) or 0)
            probe_ok = duration_sec > 0 or width > 0
        except Exception:
            probe_ok = False

    if probe_duration and not probe_ok:
        # Check if the URL actually returned an HTML webpage / login redirect instead of a video stream
        try:
            with httpx.Client(follow_redirects=True, timeout=10.0, headers=_DEFAULT_HEADERS) as client:
                head = client.head(resolved_direct)
                ctype = (head.headers.get("content-type") or "").lower()
                if "text/html" in ctype or head.status_code in (401, 403):
                    return HudlStreamInspectResponse(
                        hudl_url=cleaned,
                        source_kind="direct_mp4",
                        title="Unsupported Webpage URL",
                        status="Login Required" if head.status_code in (401, 403) else "Unsupported URL",
                        resolved_stream_url="",
                        requires_login=head.status_code in (401, 403),
                        warning=(
                            "This URL returned an HTML webpage instead of a playable video stream (it may require a login or be expired). "
                            "Use a public fan.hudl.com broadcast link, a direct Hudl Export MP4 link, or upload the MP4 file directly."
                        ),
                    )
        except Exception:
            pass

    return HudlStreamInspectResponse(
        hudl_url=cleaned,
        source_kind="direct_mp4",
        title=Path(urlparse(resolved_direct).path).stem.replace("_", " ") or "Hudl Game Video",
        status="Available",
        duration_sec=duration_sec,
        width=width,
        height=height,
        resolved_stream_url=resolved_direct,
        suggested_team_a="Home Team",
        suggested_team_b="Away Team",
    )


def _run_ffmpeg_capture(
    cmd: list[str],
    expected_duration_sec: float,
    on_progress: StreamProgressHook | None,
    label: str,
) -> tuple[int, str]:
    """Run FFmpeg with -progress pipe:1 so the UI shows real-time capture progress."""
    proc = subprocess.Popen(
        cmd,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        bufsize=1,
    )
    last_pct = 0
    assert proc.stdout is not None
    for line in proc.stdout:
        line = line.strip()
        if line.startswith("out_time_us=") and expected_duration_sec > 0:
            try:
                us = int(line.split("=", 1)[1])
                elapsed_sec = us / 1_000_000.0
                pct = min(98, max(2, int((elapsed_sec / expected_duration_sec) * 95)))
                if pct >= last_pct + 3 or pct == 98:
                    last_pct = pct
                    if on_progress:
                        on_progress(
                            pct,
                            f"{label} ({format_seconds_to_ts(elapsed_sec)} / {format_seconds_to_ts(expected_duration_sec)})…",
                        )
            except ValueError:
                pass
    stderr_text = proc.stderr.read() if proc.stderr else ""
    rc = proc.wait()
    return rc, stderr_text


def capture_hudl_stream_to_mp4(
    stream_url: str,
    dest_mp4: Path,
    start_sec: float | None = None,
    end_sec: float | None = None,
    total_duration_sec: float = 0.0,
    on_progress: StreamProgressHook | None = None,
) -> dict:
    """Capture an HLS (.m3u8) or direct MP4 Hudl stream into a clean local MP4 file using FFmpeg.

    Supports fast segment-level seeking via start_sec/end_sec so coaches can extract a single game
    from a 4-hour multi-game gym livestream in seconds.
    """
    validate_public_url(stream_url)
    dest_mp4.parent.mkdir(parents=True, exist_ok=True)

    clip_duration: float | None = None
    if start_sec is not None and end_sec is not None and end_sec > start_sec:
        clip_duration = end_sec - start_sec
    elif end_sec is not None and end_sec > 0:
        clip_duration = end_sec

    expected_sec = clip_duration or (
        max(1.0, total_duration_sec - (start_sec or 0.0)) if total_duration_sec > 0 else 0.0
    )

    if on_progress:
        on_progress(3, "Connecting to Hudl video stream via FFmpeg…")

    def _build_cmd(transcode: bool) -> list[str]:
        cmd = [
            "ffmpeg",
            "-y",
            "-loglevel",
            "error",
            "-progress",
            "pipe:1",
            "-fflags",
            "+genpts",
            "-reconnect",
            "1",
            "-reconnect_streamed",
            "1",
            "-reconnect_delay_max",
            "5",
        ]
        if start_sec is not None and start_sec > 0:
            cmd.extend(["-ss", f"{start_sec:.2f}"])
        cmd.extend(["-i", stream_url])
        if clip_duration is not None and clip_duration > 0:
            cmd.extend(["-t", f"{clip_duration:.2f}"])
        if transcode:
            cmd.extend(
                [
                    "-c:v",
                    "libx264",
                    "-profile:v",
                    "main",
                    "-preset",
                    "ultrafast",
                    "-crf",
                    "24",
                    "-pix_fmt",
                    "yuv420p",
                    "-c:a",
                    "aac",
                    "-b:a",
                    "96k",
                    "-avoid_negative_ts",
                    "make_zero",
                    "-movflags",
                    "+faststart",
                ]
            )
        else:
            cmd.extend(
                [
                    "-c",
                    "copy",
                    "-bsf:a",
                    "aac_adtstoasc",
                    "-avoid_negative_ts",
                    "make_zero",
                    "-movflags",
                    "+faststart",
                ]
            )
        cmd.append(str(dest_mp4))
        return cmd

    rc, stderr = _run_ffmpeg_capture(
        _build_cmd(transcode=False),
        expected_duration_sec=expected_sec,
        on_progress=on_progress,
        label="Capturing Hudl stream",
    )
    if rc != 0 or not dest_mp4.exists() or dest_mp4.stat().st_size == 0:
        logger.warning("FFmpeg stream copy failed (rc=%s), retrying with fast transcode: %s", rc, stderr[-300:])
        dest_mp4.unlink(missing_ok=True)
        rc2, stderr2 = _run_ffmpeg_capture(
            _build_cmd(transcode=True),
            expected_duration_sec=expected_sec,
            on_progress=on_progress,
            label="Transcoding Hudl stream",
        )
        if rc2 != 0 or not dest_mp4.exists() or dest_mp4.stat().st_size == 0:
            raise RuntimeError(f"Failed to capture Hudl stream with FFmpeg: {stderr2[-400:] or stderr[-400:]}")

    meta = probe_video_metadata(dest_mp4)
    duration_sec = float(meta.get("duration_sec", 0.0) or 0.0)
    if on_progress:
        on_progress(100, f"Captured Hudl film ({round(duration_sec / 60.0, 1)} min).")
    return {
        "video_path": str(dest_mp4),
        "video_filename": dest_mp4.name,
        "duration_sec": duration_sec,
        "width": int(meta.get("width", 0) or 0),
        "height": int(meta.get("height", 0) or 0),
        "bytes_size": dest_mp4.stat().st_size,
    }
