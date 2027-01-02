"""Central Gemini model prices and video token rates for CourtIQ cost estimates.

Keep every pre-flight estimate and usage_metadata bill on this table so a price
change is a one-line edit. Rates below are USD per 1 million tokens as of
January 2027.
"""

from __future__ import annotations

import datetime as dt
import logging
from dataclasses import dataclass
from typing import Any

logger = logging.getLogger(__name__)

CACHE_WRITE_SURCHARGE_START = dt.date(2027, 1, 12)
GEMINI4_CACHE_WRITE_MULTIPLIER = 1.25


@dataclass(frozen=True)
class ModelPrice:
    input_per_million: float
    output_per_million: float
    cached_read_per_million: float
    cache_write_per_million: float | None = None


# USD / 1M tokens. gemini-3.8-flash doubled from $0.75/$3.75 to $1.50/$7.50 on Jan 1, 2027.
MODEL_PRICES: dict[str, ModelPrice] = {
    "gemini-3.8-flash": ModelPrice(1.50, 7.50, 0.15),
    "gemini-3.6-flash": ModelPrice(1.50, 7.50, 0.15),
    "gemini-3.5-flash-lite": ModelPrice(0.30, 2.50, 0.03),
    "gemini-4-hydrogen": ModelPrice(1.50, 7.50, 0.075),
    "gemini-4-neon": ModelPrice(3.00, 15.00, 0.15),
    "gemini-4-carbon": ModelPrice(4.00, 20.00, 0.20),
    # Argon was deprecated Dec 1, 2026 and routed to Carbon from Dec 15, 2026.
    "gemini-4-argon": ModelPrice(4.00, 20.00, 0.20),
}

MODEL_ALIASES = {
    "gemini-4-argon": "gemini-4-carbon",
}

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
SCOUT_FIXED_OVERHEAD_USD = 0.18


def normalize_model_name(model: str | None) -> str:
    key = (model or "").strip()
    if key.startswith("models/"):
        key = key[len("models/") :]
    return MODEL_ALIASES.get(key, key)


def price_for_model(model: str | None) -> ModelPrice | None:
    key = normalize_model_name(model)
    price = MODEL_PRICES.get(key)
    if price is None:
        logger.warning("Unknown Gemini model %r — cost will be marked incomplete instead of guessed", model)
    return price


def cache_write_rate(model: str | None, as_of: dt.date | None = None) -> float | None:
    price = price_for_model(model)
    if price is None:
        return None
    if price.cache_write_per_million is not None:
        return price.cache_write_per_million
    key = normalize_model_name(model)
    day = as_of or dt.datetime.now(dt.timezone.utc).date()
    if key.startswith("gemini-4-") and day >= CACHE_WRITE_SURCHARGE_START:
        return price.input_per_million * GEMINI4_CACHE_WRITE_MULTIPLIER
    return price.input_per_million


def video_tokens_per_sec(resolution: str | None, fps: float | None) -> float:
    """Return estimated video+audio tokens per second for a resolution and FPS."""
    level = (resolution or "HIGH").strip().upper()
    per_frame = TOKENS_PER_FRAME.get(level, TOKENS_PER_FRAME["HIGH"])
    effective_fps = float(fps) if fps and fps > 0 else 2.0
    return effective_fps * per_frame + AUDIO_TOKENS_PER_SEC


def cost_usd(model: str | None, input_tokens: float, output_tokens: float) -> float:
    price = price_for_model(model)
    if price is None:
        return 0.0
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


def _as_int(value: Any) -> int:
    try:
        return max(0, int(value or 0))
    except (TypeError, ValueError):
        return 0


def extract_usage_metadata(response: Any) -> dict[str, int]:
    """Normalize Gemini usage_metadata from an SDK response object or dict."""
    meta = getattr(response, "usage_metadata", None)
    if meta is None and isinstance(response, dict):
        meta = response.get("usage_metadata")
    if meta is None:
        return {}

    if isinstance(meta, dict):
        getter = meta.get
    else:
        getter = lambda key, default=0: getattr(meta, key, default)  # noqa: E731

    prompt = _as_int(getter("prompt_token_count", 0))
    candidates = _as_int(getter("candidates_token_count", 0))
    thoughts = _as_int(getter("thoughts_token_count", 0))
    cached = _as_int(getter("cached_content_token_count", 0))
    raw_write = None
    if isinstance(meta, dict):
        for key in ("cache_write_token_count", "cache_creation_token_count", "cached_content_write_token_count"):
            if key in meta and meta.get(key) is not None:
                raw_write = meta.get(key)
                break
    else:
        for key in ("cache_write_token_count", "cache_creation_token_count", "cached_content_write_token_count"):
            if hasattr(meta, key) and getattr(meta, key) is not None:
                raw_write = getattr(meta, key)
                break
    cache_write = _as_int(raw_write)
    cache_write_reported = raw_write is not None
    total = _as_int(getter("total_token_count", 0))
    if prompt == 0 and candidates == 0 and thoughts == 0 and total == 0 and cached == 0 and cache_write == 0:
        return {}
    return {
        "prompt_token_count": prompt,
        "candidates_token_count": candidates,
        "thoughts_token_count": thoughts,
        "cached_content_token_count": cached,
        "cache_write_token_count": cache_write,
        "cache_write_reported": cache_write_reported,
        "total_token_count": total or (prompt + candidates + thoughts),
    }


def cache_write_tokens_reported(usage: dict[str, int] | None) -> bool:
    return bool(usage) and "cache_write_token_count" in usage and usage.get("cache_write_token_count") is not None


def gemini4_cache_write_unreported(model: str | None, usage: dict[str, int] | None, as_of: dt.date | None = None) -> bool:
    """True when Gemini 4 cache-write tokens are not exposed, so the surcharge cannot be applied."""
    key = normalize_model_name(model)
    day = as_of or dt.datetime.now(dt.timezone.utc).date()
    if not key.startswith("gemini-4-") or day < CACHE_WRITE_SURCHARGE_START:
        return False
    if not usage:
        return True
    # The installed SDK reports cached reads only. Write counts are absent, not zero.
    return int(usage.get("cache_write_token_count") or 0) == 0 and not usage.get("cache_write_reported")


def cost_from_usage_metadata(
    model: str | None,
    usage: dict[str, int] | None,
    as_of: dt.date | None = None,
) -> float:
    """Bill a single Gemini call from usage_metadata. Thinking tokens use the output rate.

    prompt_token_count already includes cached reads, so cached tokens are subtracted
    and billed at the cached-read rate. Cache-write tokens are billed only when the
    API reports them separately; they are not inferred from prompt tokens.
    """
    if not usage:
        return 0.0
    price = price_for_model(model)
    if price is None:
        return 0.0
    prompt = int(usage.get("prompt_token_count") or 0)
    cached = int(usage.get("cached_content_token_count") or 0)
    cache_write = int(usage.get("cache_write_token_count") or 0)
    billable_input = max(0, prompt - cached) if cached and cached <= prompt else prompt
    output = int(usage.get("candidates_token_count") or 0) + int(usage.get("thoughts_token_count") or 0)
    write_rate = cache_write_rate(model, as_of=as_of) or price.input_per_million
    return (
        (billable_input / 1_000_000.0) * price.input_per_million
        + (cached / 1_000_000.0) * price.cached_read_per_million
        + (cache_write / 1_000_000.0) * write_rate
        + (output / 1_000_000.0) * price.output_per_million
    )


def pricing_table_payload() -> dict[str, Any]:
    models = {}
    for name, price in MODEL_PRICES.items():
        models[name] = {
            "input_per_million": price.input_per_million,
            "output_per_million": price.output_per_million,
            "cached_read_per_million": price.cached_read_per_million,
            "cache_write_per_million": cache_write_rate(name),
        }
    return {
        "models": models,
        "aliases": MODEL_ALIASES,
        "tokens_per_frame": TOKENS_PER_FRAME,
        "audio_tokens_per_sec": AUDIO_TOKENS_PER_SEC,
        "video_tokens_per_sec": {
            "HIGH_2FPS": video_tokens_per_sec("HIGH", 2.0),
            "MEDIUM_2FPS": video_tokens_per_sec("MEDIUM", 2.0),
            "LOW_1FPS": video_tokens_per_sec("LOW", 1.0),
        },
        "scout_fixed_overhead_usd": SCOUT_FIXED_OVERHEAD_USD,
        "cache_write_surcharge_start": CACHE_WRITE_SURCHARGE_START.isoformat(),
        "gemini4_cache_write_multiplier": GEMINI4_CACHE_WRITE_MULTIPLIER,
    }
