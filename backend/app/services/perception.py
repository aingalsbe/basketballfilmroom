"""Perception abstraction seam so Tier 1 (Pure VLM + FFmpeg) can cleanly upgrade to Tier 2 (Serverless CV) later."""

from __future__ import annotations

from abc import ABC, abstractmethod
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
    """Tier 1: Zero-CPU Gemini video_metadata offsets for full-court MP4s <= 1.8 GB; FFmpeg for half-court crops or >1.8 GB files."""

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

            for idx, win in enumerate(windows, start=1):
                if can_use_direct_offset and win.court_zone == "full":
                    # Zero-CPU path: upload source MP4 once to Gemini Files API and clip via start_offset/end_offset
                    win.use_remote_offset = True
                    win.clip_path = source_video
                    if on_window_progress:
                        on_window_progress(
                            idx,
                            total,
                            f"Mapped window {idx}/{total} via zero-CPU Gemini offset ({format_seconds_to_ts(win.start_sec)}–{format_seconds_to_ts(win.end_sec)})...",
                        )
                    continue

                if on_window_progress:
                    on_window_progress(
                        idx - 1,
                        total,
                        f"Slicing window {idx}/{total} ({win.court_zone.replace('_', ' ')}): {win.segment_name} ({format_seconds_to_ts(win.start_sec)}–{format_seconds_to_ts(win.end_sec)})...",
                    )
                slice_window_with_ffmpeg(source_video, win, clips_dir)
                if on_window_progress:
                    on_window_progress(
                        idx,
                        total,
                        f"Sliced {idx}/{total} video windows...",
                    )
        return windows
