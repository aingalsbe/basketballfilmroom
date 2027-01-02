"""Central Gemini model prices and video token rates for CourtIQ cost estimates.

Keep every pre-flight estimate and usage_metadata bill on this table so a price
change is a one-line edit. Rates below are USD per 1 million tokens as of
January 2027.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class ModelPrice:
    input_per_million: float
    output_per_million: float


# USD / 1M tokens. gemini-3.8-flash doubled from $0.75/$3.75 to $1.50/$7.50 on Jan 1, 2027.
MODEL_PRICES: dict[str, ModelPrice] = {
    "gemini-3.8-flash": ModelPrice(1.50, 7.50),
    "gemini-3.6-flash": ModelPrice(1.50, 7.50),
    "gemini-3.5-flash-lite": ModelPrice(0.30, 2.50),
    "gemini-4-hydrogen": ModelPrice(1.50, 7.50),
    "gemini-4-neon": ModelPrice(3.00, 15.00),
    "gemini-4-argon": ModelPrice(4.00, 20.00),
}

DEFAULT_MODEL_PRICE = MODEL_PRICES["gemini-3.8-flash"]

# Official Gemini video tokenization (ai.google.dev media-resolution):
# LOW / MEDIUM = 70 tokens/frame + 25 audio tokens/sec
# HIGH         = 280 tokens/frame + 25 audio tokens/sec
TOKENS_PER_FRAME: dict[str, int] = {
    "LOW": 70,
    "MEDIUM": 70,
    "HIGH": 280,
}
AUDIO_TOKENS_PER_SEC = 25

# Prompt / output token budgets used only for pre-flight estimates.
ESTIMATE_PROMPT_TOKENS_PER_WINDOW = 1400
ESTIMATE_OUTPUT_TOKENS_PER_WINDOW = 1200
ESTIMATE_LIVE_TIER_A_PROMPT_TOKENS = 800
ESTIMATE_LIVE_TIER_A_OUTPUT_TOKENS = 250
ESTIMATE_LIVE_TIER_B_PROMPT_TOKENS = 1400
ESTIMATE_LIVE_TIER_B_OUTPUT_TOKENS = 900


def price_for_model(model: str | None) -> ModelPrice:
    key = (model or "").strip()
    return MODEL_PRICES.get(key, DEFAULT_MODEL_PRICE)


def video_tokens_per_sec(resolution: str | None, fps: float | None) -> float:
    """Return estimated video+audio tokens per second for a resolution and FPS."""
    level = (resolution or "HIGH").strip().upper()
    per_frame = TOKENS_PER_FRAME.get(level, TOKENS_PER_FRAME["HIGH"])
    effective_fps = float(fps) if fps and fps > 0 else 2.0
    return effective_fps * per_frame + AUDIO_TOKENS_PER_SEC


def cost_usd(model: str | None, input_tokens: float, output_tokens: float) -> float:
    price = price_for_model(model)
    return (float(input_tokens) / 1_000_000.0) * price.input_per_million + (
        float(output_tokens) / 1_000_000.0
    ) * price.output_per_million


def estimate_video_call_usd(
    *,
    model: str | None,
    duration_sec: float,
    fps: float | None,
    resolution: str | None,
    prompt_tokens: int = ESTIMATE_PROMPT_TOKENS_PER_WINDOW,
    output_tokens: int = ESTIMATE_OUTPUT_TOKENS_PER_WINDOW,
) -> float:
    seconds = max(0.0, float(duration_sec))
    input_tokens = seconds * video_tokens_per_sec(resolution, fps) + max(0, int(prompt_tokens))
    return cost_usd(model, input_tokens, max(0, int(output_tokens)))


def extract_usage_metadata(response: Any) -> dict[str, int]:
    """Normalize Gemini usage_metadata from an SDK response object or dict."""
    meta = getattr(response, "usage_metadata", None)
    if meta is None and isinstance(response, dict):
        meta = response.get("usage_metadata")
    if meta is None:
        return {}

    def _as_int(value: Any) -> int:
        try:
            return max(0, int(value or 0))
        except (TypeError, ValueError):
            return 0

    if isinstance(meta, dict):
        getter = meta.get
    else:
        getter = lambda key, default=0: getattr(meta, key, default)  # noqa: E731

    prompt = _as_int(getter("prompt_token_count", 0))
    candidates = _as_int(getter("candidates_token_count", 0))
    thoughts = _as_int(getter("thoughts_token_count", 0))
    cached = _as_int(getter("cached_content_token_count", 0))
    total = _as_int(getter("total_token_count", 0))
    if prompt == 0 and candidates == 0 and thoughts == 0 and total == 0:
        return {}
    return {
        "prompt_token_count": prompt,
        "candidates_token_count": candidates,
        "thoughts_token_count": thoughts,
        "cached_content_token_count": cached,
        "total_token_count": total or (prompt + candidates + thoughts),
    }


def cost_from_usage_metadata(model: str | None, usage: dict[str, int] | None) -> float:
    """Bill a single Gemini call from usage_metadata. Thinking tokens use the output rate."""
    if not usage:
        return 0.0
    prompt = int(usage.get("prompt_token_count") or 0)
    cached = int(usage.get("cached_content_token_count") or 0)
    billable_input = max(0, prompt - cached) if cached and cached <= prompt else prompt
    output = int(usage.get("candidates_token_count") or 0) + int(usage.get("thoughts_token_count") or 0)
    return cost_usd(model, billable_input, output)
