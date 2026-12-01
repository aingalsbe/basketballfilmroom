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
    """Abstract perception layer turning a Hudl MP4 + segment definitions into analyzable VideoWindows."""

    @abstractmethod
    def prepare_windows(
        self,
        source_video: Path | None,
        segments: list[dict],
        session_type: str,
        work_dir: Path,
        on_window_progress: WindowProgressCallback | None = None,
    ) -> list[VideoWindow]:
        """Return prepared windows ready for Stage 1 Watcher Agents."""


class Tier1FFmpegVLMPipeline(PerceptionPipeline):
    """Tier 1: Zero-CPU Gemini video_metadata offsets for full-court MP4s <= 1.8 GB; parallel FFmpeg for half-court crops or >1.8 GB files."""

    def prepare_windows(
        self,
        source_video: Path | None,
        segments: list[dict],
        session_type: str,
        work_dir: Path,
        on_window_progress: WindowProgressCallback | None = None,
    ) -> list[VideoWindow]:
        meta = probe_video_metadata(source_video) if source_video and source_video.exists() else {"duration_sec": 0.0}
        windows = build_analysis_windows(
            segments=segments,
            session_type=session_type,
            total_duration_sec=meta["duration_sec"],
        )
        if source_video and source_video.exists():
            file_size_mb = source_video.stat().st_size / (1024 * 1024)
            can_use_direct_offset = file_size_mb <= settings.gemini_direct_upload_max_mb
            clips_dir = work_dir / "windows"
            total = len(windows)
            done = 0
            to_slice: list[VideoWindow] = []

            for win in windows:
                if can_use_direct_offset and win.court_zone == "full":
                    # Zero-CPU path: upload source MP4 once to Gemini Files API and clip via start_offset/end_offset
                    win.use_remote_offset = True
                    win.clip_path = source_video
                    done += 1
                    if on_window_progress:
                        on_window_progress(
                            done,
                            total,
                            f"Mapped window {done}/{total} via zero-CPU Gemini offset ({format_seconds_to_ts(win.start_sec)}–{format_seconds_to_ts(win.end_sec)})...",
                        )
                else:
                    to_slice.append(win)

            if to_slice:
                if len(to_slice) == 1:
                    win = to_slice[0]
                    if on_window_progress:
                        on_window_progress(
                            done,
                            total,
                            f"Slicing window {done + 1}/{total} ({win.court_zone.replace('_', ' ')}): {win.segment_name}...",
                        )
                    slice_window_with_ffmpeg(source_video, win, clips_dir)
                    done += 1
                    if on_window_progress:
                        on_window_progress(done, total, f"Sliced {done}/{total} video windows...")
                else:
                    # Parallelize FFmpeg half-court slicing (2 workers) for 2x faster Stage 0 on multi-core droplets
                    with ThreadPoolExecutor(max_workers=2) as pool:
                        futures = {
                            pool.submit(slice_window_with_ffmpeg, source_video, win, clips_dir): win
                            for win in to_slice
                        }
                        for fut in as_completed(futures):
                            fut.result()
                            done += 1
                            if on_window_progress:
                                on_window_progress(done, total, f"Sliced {done}/{total} video windows (parallel FFmpeg)...")
        return windows
