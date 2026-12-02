"""Perception abstraction seam so Tier 1 (Pure VLM + FFmpeg) can cleanly upgrade to Tier 2 (Serverless CV) later."""

from __future__ import annotations

from abc import ABC, abstractmethod
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Callable

from app.config import settings
from app.services.media_prep import (
    VideoWindow,
    build_analysis_windows,
    format_seconds_to_ts,
    probe_video_metadata,
    slice_window_with_ffmpeg,
)

WindowProgressCallback = Callable[[int, int, str], None]


class PerceptionPipeline(ABC):
    """Abstract perception layer turning a Hudl MP4 (local or GCS gs://) + segment definitions into analyzable VideoWindows."""

    @abstractmethod
    def prepare_windows(
        self,
        source_video: Path | None,
        segments: list[dict],
        session_type: str,
        work_dir: Path,
        on_window_progress: WindowProgressCallback | None = None,
        remote_gcs_uri: str = "",
        total_duration_hint: float = 0.0,
    ) -> list[VideoWindow]:
        """Return prepared windows ready for Stage 1 Watcher Agents."""


class Tier1FFmpegVLMPipeline(PerceptionPipeline):
    """Tier 1: Zero-CPU remote offsets for GCS/Vertex AI (no 2 GB cap) & local full-court MP4s <= 1.8 GB; parallel FFmpeg for half-court crops."""

    def prepare_windows(
        self,
        source_video: Path | None,
        segments: list[dict],
        session_type: str,
        work_dir: Path,
        on_window_progress: WindowProgressCallback | None = None,
        remote_gcs_uri: str = "",
        total_duration_hint: float = 0.0,
    ) -> list[VideoWindow]:
        has_local = bool(source_video and source_video.exists())
        has_gcs = bool(remote_gcs_uri and remote_gcs_uri.startswith("gs://"))

        duration_sec = float(total_duration_hint or 0.0)
        signed_read_url = ""

        if duration_sec <= 0.0:
            if has_local and source_video is not None:
                duration_sec = probe_video_metadata(source_video).get("duration_sec", 0.0)
            elif has_gcs:
                from app.services.gcs_storage import generate_signed_read_url

                signed_read_url = generate_signed_read_url(remote_gcs_uri, expires_sec=3600)
                duration_sec = probe_video_metadata(signed_read_url).get("duration_sec", 0.0)

        windows = build_analysis_windows(
            segments=segments,
            session_type=session_type,
            total_duration_sec=duration_sec,
        )

        if has_local or has_gcs:
            # Vertex AI + GCS removes the 2 GB Files API cap completely for all full-court windows!
            if has_gcs and settings.has_vertex_ai:
                can_use_direct_offset = True
            elif has_local and source_video is not None:
                file_size_mb = source_video.stat().st_size / (1024 * 1024)
                can_use_direct_offset = file_size_mb <= settings.gemini_direct_upload_max_mb
            else:
                can_use_direct_offset = False

            clips_dir = work_dir / "windows"
            total = len(windows)
            done = 0
            to_slice: list[VideoWindow] = []

            for win in windows:
                if can_use_direct_offset and win.court_zone == "full":
                    # Zero-CPU path: read source MP4 directly from GCS (Vertex AI) or Files API via start_offset/end_offset
                    win.use_remote_offset = True
                    win.clip_path = source_video if has_local else None
                    done += 1
                    if on_window_progress:
                        backend_label = "GCS/Vertex AI" if (has_gcs and settings.has_vertex_ai) else "Gemini"
                        on_window_progress(
                            done,
                            total,
                            f"Mapped window {done}/{total} via zero-CPU {backend_label} offset ({format_seconds_to_ts(win.start_sec)}–{format_seconds_to_ts(win.end_sec)})...",
                        )
                else:
                    to_slice.append(win)

            if to_slice:
                # For half-court practice crops when source is only in GCS, seek directly via a signed HTTPS URL (range reads)
                ffmpeg_source: Path | str
                if has_local and source_video is not None:
                    ffmpeg_source = source_video
                else:
                    if not signed_read_url:
                        from app.services.gcs_storage import generate_signed_read_url

                        signed_read_url = generate_signed_read_url(remote_gcs_uri, expires_sec=3600)
                    ffmpeg_source = signed_read_url

                if len(to_slice) == 1:
                    win = to_slice[0]
                    if on_window_progress:
                        on_window_progress(
                            done,
                            total,
                            f"Cropping window {done + 1}/{total} ({win.court_zone.replace('_', ' ')}): {win.segment_name}...",
                        )
                    slice_window_with_ffmpeg(ffmpeg_source, win, clips_dir)
                    done += 1
                    if on_window_progress:
                        on_window_progress(done, total, f"Cropped {done}/{total} video windows...")
                else:
                    # Parallelize FFmpeg half-court cropping (2 workers) for 2x faster Stage 0 on multi-core droplets
                    with ThreadPoolExecutor(max_workers=2) as pool:
                        futures = {
                            pool.submit(slice_window_with_ffmpeg, ffmpeg_source, win, clips_dir): win
                            for win in to_slice
                        }
                        for fut in as_completed(futures):
                            fut.result()
                            done += 1
                            if on_window_progress:
                                on_window_progress(done, total, f"Cropped {done}/{total} video windows (parallel FFmpeg)...")
        return windows
