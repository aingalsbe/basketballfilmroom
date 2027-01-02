"""Stage 0 deterministic FFmpeg video preprocessing, window slicing, half-court cropping, and cost estimation."""

from __future__ import annotations

import json
import math
import subprocess
from dataclasses import dataclass
from pathlib import Path

from app.config import settings
from app.services.pricing import (
    ESTIMATE_OUTPUT_TOKENS_PER_WINDOW,
    ESTIMATE_PROMPT_TOKENS_PER_WINDOW,
    cost_usd,
    estimate_video_call_usd,
    price_for_model,
    video_tokens_per_sec,
)


def parse_timestamp_to_seconds(ts: str) -> float:
    """Parse MM:SS or HH:MM:SS (or raw seconds) into float seconds."""
    cleaned = ts.strip()
    if not cleaned:
        return 0.0
    parts = cleaned.split(":")
    try:
        if len(parts) == 1:
            return max(0.0, float(parts[0]))
        if len(parts) == 2:
            return max(0.0, int(parts[0]) * 60 + float(parts[1]))
        if len(parts) == 3:
            return max(0.0, int(parts[0]) * 3600 + int(parts[1]) * 60 + float(parts[2]))
    except ValueError as exc:
        raise ValueError(f"Invalid timestamp format: '{ts}'. Use MM:SS or HH:MM:SS.") from exc
    raise ValueError(f"Invalid timestamp format: '{ts}'. Use MM:SS or HH:MM:SS.")


def format_seconds_to_ts(seconds: float) -> str:
    """Format seconds cleanly as MM:SS (or H:MM:SS if >= 1 hour)."""
    total = max(0, int(round(seconds)))
    hrs, rem = divmod(total, 3600)
    mins, secs = divmod(rem, 60)
    if hrs > 0:
        return f"{hrs}:{mins:02d}:{secs:02d}"
    return f"{mins:02d}:{secs:02d}"


@dataclass
class VideoWindow:
    window_index: int
    segment_id: str
    segment_name: str
    segment_type: str
    start_sec: float
    end_sec: float
    court_zone: str
    prompt: str
    scrimmage_teams: dict | None = None
    clip_path: Path | None = None
    use_remote_offset: bool = False


def probe_video_metadata(video_path: Path | str) -> dict:
    """Probe MP4 duration, resolution, fps, and audio stream presence via ffprobe (local Path or HTTPS signed URL)."""
    is_url = isinstance(video_path, str) and video_path.startswith(("http://", "https://"))
    if not is_url:
        p = Path(video_path)
        if not p.exists():
            return {"duration_sec": 0.0, "width": 0, "height": 0, "has_audio": False}
        source_arg = str(p)
    else:
        source_arg = video_path

    cmd = [
        "ffprobe",
        "-v",
        "quiet",
        "-print_format",
        "json",
        "-show_format",
        "-show_streams",
        source_arg,
    ]
    result = subprocess.run(cmd, capture_output=True, text=True, check=False)
    if result.returncode != 0 or not result.stdout.strip():
        return {"duration_sec": 0.0, "width": 0, "height": 0, "has_audio": False}

    data = json.loads(result.stdout)
    duration = float(data.get("format", {}).get("duration", 0.0) or 0.0)
    width = 0
    height = 0
    has_audio = False
    for stream in data.get("streams", []):
        if stream.get("codec_type") == "video" and width == 0:
            width = int(stream.get("width", 0) or 0)
            height = int(stream.get("height", 0) or 0)
        elif stream.get("codec_type") == "audio":
            has_audio = True
    return {"duration_sec": duration, "width": width, "height": height, "has_audio": has_audio}


def build_analysis_windows(
    segments: list[dict],
    session_type: str,
    total_duration_sec: float = 0.0,
) -> list[VideoWindow]:
    """Subdivide coach segments (or full game video) into overlapping windows for parallel Flash watchers."""
    max_win = (
        settings.game_window_seconds
        if session_type == "game"
        else settings.practice_window_seconds
    )
    overlap = settings.window_overlap_seconds
    step = max(30, max_win - overlap)

    effective_segments = list(segments)
    if not effective_segments:
        end_sec = total_duration_sec if total_duration_sec > 0 else 1800.0
        effective_segments = [
            {
                "id": "full-game",
                "drill_name": "Full Game Film" if session_type == "game" else "Full Practice",
                "segment_type": "game_quarter" if session_type == "game" else "scrimmage",
                "start_ts": "00:00",
                "end_ts": format_seconds_to_ts(end_sec),
                "court_zone": "full",
                "prompt": "",
                "scrimmage_teams": None,
            }
        ]

    windows: list[VideoWindow] = []
    w_idx = 0
    for seg in effective_segments:
        start_s = parse_timestamp_to_seconds(seg["start_ts"])
        end_s = parse_timestamp_to_seconds(seg["end_ts"])
        if total_duration_sec > 0:
            safe_max = float(max(1, int(math.floor(total_duration_sec))))
            end_s = min(end_s, safe_max)
            start_s = min(start_s, max(0.0, safe_max - 1.0))
        if end_s <= start_s:
            end_s = start_s + 60.0

        cursor = start_s
        while cursor < end_s:
            win_end = min(end_s, cursor + max_win)
            if windows and (win_end - cursor) < 2.0:
                break
            windows.append(
                VideoWindow(
                    window_index=w_idx,
                    segment_id=str(seg["id"]),
                    segment_name=seg["drill_name"],
                    segment_type=seg.get("segment_type", "drill"),
                    start_sec=cursor,
                    end_sec=win_end,
                    court_zone=seg.get("court_zone", "full"),
                    prompt=seg.get("prompt", ""),
                    scrimmage_teams=seg.get("scrimmage_teams"),
                )
            )
            w_idx += 1
            if win_end >= end_s:
                break
            cursor += step

    return windows


def build_windows_from_active_intervals(
    intervals: list[dict],
    session_type: str,
    total_duration_sec: float,
    source_video: Path | None,
    base_segment: dict,
) -> list[VideoWindow]:
    """Convert Pass 0 active-play intervals (skipping halftime/timeouts/water breaks) into remote-offset VideoWindows."""
    synthetic_segments: list[dict] = []
    for item in intervals:
        try:
            s_sec = parse_timestamp_to_seconds(str(item.get("start_ts", "00:00")))
            e_sec = parse_timestamp_to_seconds(str(item.get("end_ts", "00:00")))
        except ValueError:
            continue
        if total_duration_sec > 0:
            s_sec = max(0.0, min(s_sec, total_duration_sec))
            e_sec = max(0.0, min(e_sec, total_duration_sec))
        if e_sec - s_sec < 15.0:
            continue
        synthetic_segments.append(
            {
                "id": str(base_segment.get("id", "full-game")),
                "drill_name": str(base_segment.get("drill_name") or item.get("label") or "Active Play"),
                "segment_type": str(base_segment.get("segment_type") or item.get("suggested_segment_type") or "game_quarter"),
                "start_ts": format_seconds_to_ts(s_sec),
                "end_ts": format_seconds_to_ts(e_sec),
                "court_zone": "full",
                "prompt": str(base_segment.get("prompt", "")),
                "scrimmage_teams": base_segment.get("scrimmage_teams"),
            }
        )
    if not synthetic_segments:
        return []
    wins = build_analysis_windows(synthetic_segments, session_type, total_duration_sec=total_duration_sec)
    for w in wins:
        w.use_remote_offset = True
        w.clip_path = source_video
    return wins


def slice_window_with_ffmpeg(
    source_video: Path | str,
    window: VideoWindow,
    output_dir: Path,
    fps: float | None = None,
) -> Path:
    """Slice a specific time window from Hudl MP4 (local Path or signed HTTPS URL), preserving audio and optional half-court crop.

    Static half-court crop (`left_half` / `right_half`) uses 58% of frame width so the paint/midcourt
    seam stays visible while effectively boosting jersey pixel resolution for the VLM.
    """
    output_dir.mkdir(parents=True, exist_ok=True)
    fps_val = float(fps) if (fps is not None and fps > 0) else float(settings.gemini_video_fps or 2.0)
    fps_tag = f"_{int(round(fps_val * 10))}dfps" if fps is not None else ""
    out_path = output_dir / f"win_{window.window_index:03d}_{window.segment_id[:8]}{fps_tag}.mp4"
    duration = max(1.0, window.end_sec - window.start_sec)
    is_http = isinstance(source_video, str) and source_video.startswith(("http://", "https://"))

    vf_filters: list[str] = []
    if window.court_zone == "left_half":
        vf_filters.append("crop=iw*0.58:ih:0:0")
    elif window.court_zone == "right_half":
        vf_filters.append("crop=iw*0.58:ih:iw*0.42:0")

    # Gemini samples video at 1-3 FPS; encoding at target FPS + 960px wide with ultrafast preset is ~15x faster
    # on CPU-only droplets and 10x smaller to upload while keeping crisp jersey edges and full audio.
    fps_str = f"{fps_val:.1f}".rstrip("0").rstrip(".")
    vf_filters.append(f"fps={fps_str}")
    vf_filters.append("scale='min(960,iw)':-2")

    cmd = ["ffmpeg", "-y"]
    if is_http:
        cmd.extend(["-reconnect", "1", "-reconnect_streamed", "1", "-reconnect_delay_max", "5"])
    cmd.extend([
        "-ss",
        f"{window.start_sec:.2f}",
        "-i",
        str(source_video),
        "-t",
        f"{duration:.2f}",
        "-map",
        "0:v:0",
        "-map",
        "0:a:0?",
        "-vf",
        ",".join(vf_filters),
        "-c:v",
        "libx264",
        "-profile:v",
        "main",
        "-pix_fmt",
        "yuv420p",
        "-preset",
        "ultrafast",
        "-crf",
        "26",
        "-c:a",
        "aac",
        "-b:a",
        "64k",
        "-ac",
        "1",
        "-movflags",
        "+faststart",
        str(out_path),
    ])
    res = subprocess.run(cmd, capture_output=True, text=True, check=False)
    if res.returncode != 0:
        raise RuntimeError(f"FFmpeg slice failed for window {window.window_index}: {res.stderr[-400:]}")
    window.clip_path = out_path
    return out_path


def estimate_tier1_cost(
    session_type: str,
    total_active_minutes: float,
    active_player_count: int = 12,
) -> dict:
    """Pre-flight Gemini Tier 1 token cost estimator using the central pricing table.

    Accounts for:
    - Pass 0 dead-time filter on full-game film (~35% dead time skipped via gemini-3.5-flash-lite AGENTIC mode)
    - Stage 1 Watchers at 2 FPS (adaptive MEDIUM for half-court practice crops, HIGH for full-court games)
    - Stage 3 batched player scouting (4 players/batch, Clipboard concise outputs) + Stage 4 Head Coach Synthesizer
    """
    minutes = max(1.0, float(total_active_minutes))
    effective_minutes = minutes * (0.68 if session_type == "game" and settings.enable_dead_time_filter else 1.0)
    seconds = effective_minutes * 60.0
    max_win = (
        settings.game_window_seconds
        if session_type == "game"
        else settings.practice_window_seconds
    )
    window_count = max(1, math.ceil(seconds / max(30, max_win - settings.window_overlap_seconds)))

    flash_model = settings.gemini_flash_model
    resolution = settings.gemini_video_resolution if session_type == "game" else settings.gemini_half_court_resolution
    tokens_per_sec = video_tokens_per_sec(resolution, settings.gemini_video_fps)
    flash_input_tokens = seconds * tokens_per_sec + window_count * ESTIMATE_PROMPT_TOKENS_PER_WINDOW
    flash_output_tokens = window_count * ESTIMATE_OUTPUT_TOKENS_PER_WINDOW
    flash_usd = cost_usd(flash_model, flash_input_tokens, flash_output_tokens)
    if session_type == "game" and settings.enable_dead_time_filter:
        # Pass 0 coarse AGENTIC scan on the lite model over the raw (pre-filter) duration at 1 FPS LOW.
        flash_usd += estimate_video_call_usd(
            model=settings.gemini_lite_model,
            duration_sec=minutes * 60.0,
            fps=1.0,
            resolution="LOW",
            prompt_tokens=800,
            output_tokens=400,
        )

    # Stage 3 & 4: Batched player scouting (4/batch) + segment graders + Head Coach Synthesizer
    batch_calls = max(1, math.ceil(max(1, active_player_count) / max(1, settings.player_scout_batch_size)))
    scout_calls = batch_calls + max(1, window_count // 3) + 1
    pro_input_tokens = scout_calls * 5500
    pro_output_tokens = scout_calls * 950  # Clipboard concise outputs
    pro_usd = cost_usd(settings.gemini_pro_model, pro_input_tokens, pro_output_tokens)

    unknown_models = [
        name
        for name in (settings.gemini_flash_model, settings.gemini_pro_model, settings.gemini_lite_model)
        if price_for_model(name) is None
    ]
    total_usd = round(flash_usd + pro_usd, 2)
    notes = (
        f"Tier 1 VLM estimate ({window_count} windows via {settings.gemini_flash_model} + "
        f"{scout_calls} batched grading passes; $0 GPU idle)."
    )
    if unknown_models:
        notes += " Unknown model price: " + ", ".join(unknown_models) + ". Estimate is incomplete."
    return {
        "active_minutes": round(effective_minutes, 1),
        "estimated_flash_usd": round(flash_usd, 2),
        "estimated_pro_usd": round(pro_usd, 2),
        "estimated_total_usd": total_usd,
        "window_count": window_count,
        "cost_incomplete": bool(unknown_models),
        "unknown_models": unknown_models,
        "notes": notes,
    }
