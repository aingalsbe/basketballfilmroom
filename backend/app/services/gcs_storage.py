"""Google Cloud Storage helpers, V4 signed URLs, and SSRF-safe Hudl export URL streaming."""

from __future__ import annotations

import datetime as dt
import ipaddress
import logging
import re
import socket
import zipfile
from pathlib import Path
from typing import Callable
from urllib.parse import parse_qs, unquote, urlparse

import httpx

from app.config import settings
from app.services.media_prep import probe_video_metadata

logger = logging.getLogger(__name__)

GCP_CLOUD_PLATFORM_SCOPES = ["https://www.googleapis.com/auth/cloud-platform"]
VIDEO_EXTENSIONS = {".mp4", ".mov", ".m4v", ".mkv", ".webm"}


def load_gcp_credentials():
    """Load explicit GCP service account credentials when GOOGLE_APPLICATION_CREDENTIALS is configured."""
    cred_path = (settings.google_application_credentials or "").strip()
    if cred_path:
        p = Path(cred_path)
        if not p.exists():
            raise FileNotFoundError(
                f"GCP service account key file not found at '{cred_path}'. "
                "Place your JSON key at ./data/gcp-service-account.json (mounted at /app/data inside Docker)."
            )
        from google.oauth2 import service_account

        return service_account.Credentials.from_service_account_file(
            str(p),
            scopes=GCP_CLOUD_PLATFORM_SCOPES,
        )
    return None


def get_gcs_client():
    """Return an authenticated google.cloud.storage.Client."""
    from google.cloud import storage

    creds = load_gcp_credentials()
    project = settings.gcp_project_id.strip() or None
    if creds is not None:
        return storage.Client(project=project or getattr(creds, "project_id", None), credentials=creds)
    return storage.Client(project=project)


def parse_gcs_uri(gcs_uri: str) -> tuple[str, str]:
    """Parse 'gs://bucket-name/path/to/blob.mp4' into (bucket_name, blob_name)."""
    cleaned = (gcs_uri or "").strip()
    if not cleaned.startswith("gs://"):
        raise ValueError(f"Invalid GCS URI (expected gs://...): {gcs_uri}")
    remainder = cleaned[5:]
    parts = remainder.split("/", 1)
    if len(parts) != 2 or not parts[0] or not parts[1]:
        raise ValueError(f"Malformed GCS URI: {gcs_uri}")
    return parts[0], parts[1]


def _sanitize_filename(name: str, fallback: str = "hudl_film.mp4") -> str:
    base = Path(unquote(name or "")).name.strip()
    base = re.sub(r"[^A-Za-z0-9._-]+", "_", base).strip("._")
    base = re.sub(r"_+\.", ".", base)
    if not base:
        return fallback
    if "." not in base:
        return f"{base}.mp4"
    return base


def build_session_blob_name(session_id: str, filename: str, subdir: str = "") -> str:
    prefix = (settings.gcs_prefix or "courtiq").strip("/")
    safe = _sanitize_filename(filename)
    clean_sub = subdir.strip("/")
    if clean_sub:
        return f"{prefix}/sessions/{session_id}/{clean_sub}/{safe}"
    return f"{prefix}/sessions/{session_id}/{safe}"


def generate_signed_upload_url(
    session_id: str,
    filename: str,
    content_type: str = "video/mp4",
    expires_sec: int = 3600,
) -> dict[str, str]:
    """Generate a V4 signed PUT URL so the browser can upload a local MP4 straight to GCS."""
    if not settings.has_gcs_storage:
        raise RuntimeError("GCS_BUCKET_NAME is not configured.")
    client = get_gcs_client()
    bucket_name = settings.gcs_bucket_name.strip()
    safe_name = _sanitize_filename(filename)
    blob_name = build_session_blob_name(session_id, safe_name)
    blob = client.bucket(bucket_name).blob(blob_name)
    signed_url = blob.generate_signed_url(
        version="v4",
        expiration=dt.timedelta(seconds=expires_sec),
        method="PUT",
        content_type=content_type or "video/mp4",
    )
    return {
        "upload_url": signed_url,
        "gcs_uri": f"gs://{bucket_name}/{blob_name}",
        "blob_name": blob_name,
        "filename": safe_name,
    }


def generate_signed_read_url(gcs_uri: str, expires_sec: int = 3600) -> str:
    """Generate a short-lived V4 signed GET URL so ffprobe/ffmpeg can seek & crop GCS videos over HTTP."""
    bucket_name, blob_name = parse_gcs_uri(gcs_uri)
    client = get_gcs_client()
    blob = client.bucket(bucket_name).blob(blob_name)
    return blob.generate_signed_url(
        version="v4",
        expiration=dt.timedelta(seconds=expires_sec),
        method="GET",
    )


def gcs_blob_exists(gcs_uri: str) -> bool:
    bucket_name, blob_name = parse_gcs_uri(gcs_uri)
    client = get_gcs_client()
    return bool(client.bucket(bucket_name).blob(blob_name).exists())


def get_gcs_blob_size(gcs_uri: str) -> int:
    """Return GCS object size in bytes (or 0 if unavailable)."""
    if not gcs_uri or not gcs_uri.startswith("gs://"):
        return 0
    try:
        bucket_name, blob_name = parse_gcs_uri(gcs_uri)
        client = get_gcs_client()
        blob = client.bucket(bucket_name).get_blob(blob_name)
        return int(blob.size or 0) if blob is not None else 0
    except Exception as exc:
        logger.debug("Could not read GCS blob size for %s: %s", gcs_uri, exc)
        return 0


def upload_local_file_to_gcs(
    local_path: Path,
    session_id: str,
    subdir: str = "",
    content_type: str = "video/mp4",
) -> str:
    """Upload a local file (e.g. a cropped half-court clip or fallback upload) to GCS and return gs:// URI."""
    if not settings.has_gcs_storage:
        raise RuntimeError("GCS_BUCKET_NAME is not configured.")
    client = get_gcs_client()
    bucket_name = settings.gcs_bucket_name.strip()
    blob_name = build_session_blob_name(session_id, local_path.name, subdir=subdir)
    blob = client.bucket(bucket_name).blob(blob_name)
    blob.chunk_size = 8 * 1024 * 1024
    blob.upload_from_filename(str(local_path), content_type=content_type)
    return f"gs://{bucket_name}/{blob_name}"


def delete_gcs_uri(gcs_uri: str) -> None:
    """Best-effort deletion of a single GCS object."""
    if not gcs_uri or not gcs_uri.startswith("gs://"):
        return
    try:
        bucket_name, blob_name = parse_gcs_uri(gcs_uri)
        client = get_gcs_client()
        client.bucket(bucket_name).blob(blob_name).delete()
    except Exception as exc:
        logger.debug("Ignoring GCS delete failure for %s: %s", gcs_uri, exc)


def delete_session_gcs_prefix(session_id: str) -> None:
    """Best-effort cleanup of all GCS blobs belonging to a FilmSession."""
    if not settings.has_gcs_storage:
        return
    try:
        client = get_gcs_client()
        bucket = client.bucket(settings.gcs_bucket_name.strip())
        prefix = f"{(settings.gcs_prefix or 'courtiq').strip('/')}/sessions/{session_id}/"
        for blob in bucket.list_blobs(prefix=prefix):
            try:
                blob.delete()
            except Exception:
                pass
    except Exception as exc:
        logger.debug("Ignoring GCS session prefix cleanup failure for %s: %s", session_id, exc)


def resolve_hudl_video_url(raw_url: str) -> str:
    """Normalize a Hudl export email link (unwrapping ?forward= tracking redirects) or direct MP4/ZIP URL."""
    cleaned = (raw_url or "").strip()
    parsed = urlparse(cleaned)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise ValueError("Please paste a valid https:// video download URL (such as the link from your Hudl Export Ready email).")

    host = (parsed.hostname or "").lower()
    # Unwrap Hudl email click-tracker links:
    # https://www.hudl.com/notifications-tracking/tracker/.../email/landing?forward=https%3a%2f%2fvtemp.hudl.com%2f...
    if host.endswith("hudl.com") and parsed.query:
        qs = parse_qs(parsed.query)
        forward_vals = qs.get("forward") or qs.get("url") or qs.get("target")
        if forward_vals and forward_vals[0]:
            unwrapped = unquote(forward_vals[0]).strip()
            unwrapped_parsed = urlparse(unwrapped)
            if unwrapped_parsed.scheme in ("http", "https") and unwrapped_parsed.netloc:
                return unwrapped

    return cleaned


def _is_disallowed_ip(ip_str: str) -> bool:
    ip_obj = ipaddress.ip_address(ip_str)
    return bool(
        ip_obj.is_private
        or ip_obj.is_loopback
        or ip_obj.is_link_local
        or ip_obj.is_multicast
        or ip_obj.is_reserved
        or ip_obj.is_unspecified
    )


def validate_public_url(url: str) -> None:
    """Prevent SSRF by ensuring the target hostname resolves exclusively to public internet IP addresses."""
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https"):
        raise ValueError("Only http:// and https:// URLs are supported.")
    host = (parsed.hostname or "").strip().lower()
    if not host or host in ("localhost", "metadata.google.internal"):
        raise ValueError("Private or local network URLs are not allowed.")

    # Direct IP literal check
    try:
        if _is_disallowed_ip(host):
            raise ValueError("Private or internal IP addresses are not allowed.")
        return
    except ValueError as exc:
        if "not allowed" in str(exc):
            raise

    try:
        infos = socket.getaddrinfo(host, parsed.port or (443 if parsed.scheme == "https" else 80), type=socket.SOCK_STREAM)
    except socket.gaierror as exc:
        raise ValueError(f"Could not resolve hostname '{host}'. Check the pasted URL.") from exc

    if not infos:
        raise ValueError(f"Could not resolve hostname '{host}'.")

    for info in infos:
        sockaddr = info[4]
        ip_str = sockaddr[0]
        if _is_disallowed_ip(ip_str):
            raise ValueError(f"Target host '{host}' resolves to a private or restricted IP address.")


def _extract_filename_from_response(resp: httpx.Response, fallback_url: str) -> str:
    cd = resp.headers.get("content-disposition", "")
    match = re.search(r'filename\*?=(?:UTF-8\'\')?"?([^";]+)"?', cd, flags=re.IGNORECASE)
    if match:
        return _sanitize_filename(match.group(1))
    path_name = Path(urlparse(str(resp.url)).path).name or Path(urlparse(fallback_url).path).name
    return _sanitize_filename(path_name, fallback="hudl_film.mp4")


ProgressHook = Callable[[int, int, int, str], None]


def stream_video_url_to_destination(
    raw_url: str,
    session_id: str,
    local_dest_dir: Path,
    use_gcs: bool,
    on_progress: ProgressHook | None = None,
) -> dict:
    """Stream a Hudl export URL (.mp4 or .zip) directly into GCS (or local session storage) and probe duration."""
    resolved_url = resolve_hudl_video_url(raw_url)
    validate_public_url(resolved_url)

    def _emit(pct: int, done_bytes: int, total_bytes: int, msg: str) -> None:
        if on_progress:
            on_progress(pct, done_bytes, total_bytes, msg)

    _emit(2, 0, 0, "Connecting to Hudl video CDN…")

    headers = {
        "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
        "Accept": "*/*",
    }
    timeout = httpx.Timeout(connect=25.0, read=180.0, write=180.0, pool=25.0)
    local_dest_dir.mkdir(parents=True, exist_ok=True)

    with httpx.Client(follow_redirects=True, timeout=timeout, headers=headers) as http_client:
        with http_client.stream("GET", resolved_url) as resp:
            validate_public_url(str(resp.url))
            if resp.status_code >= 400:
                raise RuntimeError(
                    f"Hudl download returned HTTP {resp.status_code}. "
                    "Make sure the Hudl export link has not expired (links expire after a few days)."
                )

            content_type = (resp.headers.get("content-type") or "").lower()
            if "text/html" in content_type or "application/xhtml" in content_type:
                raise RuntimeError(
                    "This link returned an HTML web page instead of a video file (it may require Hudl login or have expired). "
                    "Copy the direct download link from your Hudl 'Download Ready' email."
                )

            total_bytes = int(resp.headers.get("content-length") or 0)
            filename = _extract_filename_from_response(resp, resolved_url)
            is_zip = filename.lower().endswith(".zip") or "zip" in content_type

            bytes_transferred = 0
            last_report_bytes = 0
            chunk_size = 4 * 1024 * 1024

            if is_zip:
                # Download zip to temp file, extract largest MP4, then stream/move to destination
                zip_path = local_dest_dir / "_hudl_import.zip"
                try:
                    with zip_path.open("wb") as zf_out:
                        for chunk in resp.iter_bytes(chunk_size=chunk_size):
                            if not chunk:
                                continue
                            zf_out.write(chunk)
                            bytes_transferred += len(chunk)
                            if bytes_transferred - last_report_bytes >= chunk_size:
                                last_report_bytes = bytes_transferred
                                pct = min(75, int((bytes_transferred / max(1, total_bytes)) * 75)) if total_bytes else 40
                                mb_done = bytes_transferred / (1024 * 1024)
                                mb_tot = f" / {total_bytes / (1024 * 1024):.0f} MB" if total_bytes else ""
                                _emit(pct, bytes_transferred, total_bytes, f"Downloading Hudl ZIP ({mb_done:.0f}{mb_tot} MB)…")

                    _emit(78, bytes_transferred, total_bytes, "Extracting MP4 from Hudl ZIP archive…")
                    with zipfile.ZipFile(zip_path, "r") as zf:
                        video_members = [
                            m for m in zf.infolist()
                            if not m.is_dir() and Path(m.filename).suffix.lower() in VIDEO_EXTENSIONS
                        ]
                        if not video_members:
                            raise RuntimeError("No MP4 video file found inside the Hudl ZIP archive.")
                        largest = max(video_members, key=lambda m: m.file_size)
                        extracted_name = _sanitize_filename(Path(largest.filename).name)
                        if use_gcs and settings.has_gcs_storage:
                            client = get_gcs_client()
                            bucket_name = settings.gcs_bucket_name.strip()
                            blob_name = build_session_blob_name(session_id, extracted_name)
                            blob = client.bucket(bucket_name).blob(blob_name)
                            blob.chunk_size = 8 * 1024 * 1024
                            _emit(84, bytes_transferred, total_bytes, f"Streaming {extracted_name} into GCS…")
                            with zf.open(largest, "r") as src_stream, blob.open("wb", content_type="video/mp4") as dst_stream:
                                while True:
                                    buf = src_stream.read(chunk_size)
                                    if not buf:
                                        break
                                    dst_stream.write(buf)
                            gcs_uri = f"gs://{bucket_name}/{blob_name}"
                            local_video_path = ""
                            filename = extracted_name
                        else:
                            dest_path = local_dest_dir / extracted_name
                            with zf.open(largest, "r") as src_stream, dest_path.open("wb") as dst_stream:
                                while True:
                                    buf = src_stream.read(chunk_size)
                                    if not buf:
                                        break
                                    dst_stream.write(buf)
                            gcs_uri = ""
                            local_video_path = str(dest_path)
                            filename = extracted_name
                finally:
                    zip_path.unlink(missing_ok=True)
            elif use_gcs and settings.has_gcs_storage:
                # Direct zero-disk stream: Hudl CDN -> GCS bucket in 4 MB chunks!
                client = get_gcs_client()
                bucket_name = settings.gcs_bucket_name.strip()
                blob_name = build_session_blob_name(session_id, filename)
                blob = client.bucket(bucket_name).blob(blob_name)
                blob.chunk_size = 8 * 1024 * 1024
                with blob.open("wb", content_type="video/mp4") as gcs_out:
                    for chunk in resp.iter_bytes(chunk_size=chunk_size):
                        if not chunk:
                            continue
                        gcs_out.write(chunk)
                        bytes_transferred += len(chunk)
                        if bytes_transferred - last_report_bytes >= chunk_size:
                            last_report_bytes = bytes_transferred
                            pct = min(92, int((bytes_transferred / max(1, total_bytes)) * 90)) if total_bytes else 50
                            mb_done = bytes_transferred / (1024 * 1024)
                            mb_tot = f" / {total_bytes / (1024 * 1024):.0f} MB" if total_bytes else ""
                            _emit(pct, bytes_transferred, total_bytes, f"Streaming Hudl → GCS ({mb_done:.0f}{mb_tot} MB)…")
                gcs_uri = f"gs://{bucket_name}/{blob_name}"
                local_video_path = ""
            else:
                # Stream straight from Hudl CDN to local DigitalOcean storage (no laptop download needed!)
                dest_path = local_dest_dir / filename
                with dest_path.open("wb") as out_fh:
                    for chunk in resp.iter_bytes(chunk_size=chunk_size):
                        if not chunk:
                            continue
                        out_fh.write(chunk)
                        bytes_transferred += len(chunk)
                        if bytes_transferred - last_report_bytes >= chunk_size:
                            last_report_bytes = bytes_transferred
                            pct = min(92, int((bytes_transferred / max(1, total_bytes)) * 90)) if total_bytes else 50
                            mb_done = bytes_transferred / (1024 * 1024)
                            mb_tot = f" / {total_bytes / (1024 * 1024):.0f} MB" if total_bytes else ""
                            _emit(pct, bytes_transferred, total_bytes, f"Streaming Hudl → Server ({mb_done:.0f}{mb_tot} MB)…")
                gcs_uri = ""
                local_video_path = str(dest_path)

    if bytes_transferred == 0:
        raise RuntimeError("Downloaded 0 bytes from the Hudl link. Check that the export link is still valid.")

    _emit(95, bytes_transferred, total_bytes or bytes_transferred, "Reading video duration via ffprobe…")
    duration_sec = 0.0
    try:
        if gcs_uri:
            signed_read = generate_signed_read_url(gcs_uri, expires_sec=600)
            meta = probe_video_metadata(signed_read)
            duration_sec = float(meta.get("duration_sec", 0.0) or 0.0)
        elif local_video_path:
            meta = probe_video_metadata(Path(local_video_path))
            duration_sec = float(meta.get("duration_sec", 0.0) or 0.0)
    except Exception as exc:
        logger.warning("ffprobe metadata probe failed after Hudl import (%s); continuing with duration=0", exc)

    _emit(100, bytes_transferred, total_bytes or bytes_transferred, f"Imported {filename} ({round(duration_sec / 60.0, 1)} min).")
    return {
        "gcs_uri": gcs_uri,
        "video_path": local_video_path,
        "video_filename": filename,
        "duration_sec": duration_sec,
        "bytes_transferred": bytes_transferred,
    }
