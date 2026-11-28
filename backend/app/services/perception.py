"""Perception abstraction seam so Tier 1 (Pure VLM + FFmpeg) can cleanly upgrade to Tier 2 (Serverless CV) later."""

from __future__ import annotations

from abc import ABC, abstractmethod
from pathlib import Path

from app.services.media_prep import (
    VideoWindow,
    build_analysis_windows,
    probe_video_metadata,
    slice_window_with_ffmpeg,
)


class PerceptionPipeline(ABC):
    """Abstract perception layer turning a Hudl MP4 + segment definitions into analyzable VideoWindows."""

    @abstractmethod
    def prepare_windows(
        self,
        source_video: Path | None,
        segments: list[dict],
        session_type: str,
        work_dir: Path,
    ) -> list[VideoWindow]:
        """Return prepared windows ready for Stage 1 Watcher Agents."""


class Tier1FFmpegVLMPipeline(PerceptionPipeline):
    """Tier 1: Zero-GPU FFmpeg time-slicing + optional static left/right half-court cropping."""

    def prepare_windows(
        self,
        source_video: Path | None,
        segments: list[dict],
        session_type: str,
        work_dir: Path,
    ) -> list[VideoWindow]:
        meta = probe_video_metadata(source_video) if source_video and source_video.exists() else {"duration_sec": 0.0}
        windows = build_analysis_windows(
            segments=segments,
            session_type=session_type,
            total_duration_sec=meta["duration_sec"],
        )
        if source_video and source_video.exists():
            clips_dir = work_dir / "windows"
            for win in windows:
                slice_window_with_ffmpeg(source_video, win, clips_dir)
        return windows


# Future Tier 2 seam (Phase 3):
# class Tier2ServerlessCVPipeline(PerceptionPipeline):
#     """Runs burst Modal/RunPod L4 YOLO+ByteTrack to drop dead time, dynamically crop active half-court,
#     and attach zoomed player-jersey crops before handing VideoWindows to Stage 1."""
