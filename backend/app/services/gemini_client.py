"""Google Gemini API wrapper supporting native MP4 upload-once offsets, custom FPS, high media_resolution, thinking_level, jittered retries, and 503 fallback."""

from __future__ import annotations

import asyncio
import logging
import random
import threading
import time
import uuid
from pathlib import Path
from typing import TypeVar

from pydantic import BaseModel, ValidationError

from app.config import settings
from app.services.pricing import (
    cost_from_usage_metadata,
    extract_usage_metadata,
    gemini4_cache_write_unreported,
    price_for_model,
)

logger = logging.getLogger(__name__)
T = TypeVar("T", bound=BaseModel)


class GeminiMalformedOutputError(RuntimeError):
    """Raised when Gemini returns empty, truncated, or schema-invalid JSON (e.g. repetition loop hitting MAX_TOKENS)."""


def _extract_finish_reason(response) -> str:
    try:
        candidates = getattr(response, "candidates", None) or []
        if candidates:
            fr = getattr(candidates[0], "finish_reason", None)
            if fr is not None:
                return str(getattr(fr, "name", fr))
    except Exception:
        pass
    return "UNKNOWN"


def _parse_structured_response(response, response_schema: type[T], label: str) -> T:
    parsed = getattr(response, "parsed", None)
    if isinstance(parsed, response_schema):
        return parsed
    finish_reason = _extract_finish_reason(response)
    raw_text = getattr(response, "text", None) or ""
    if not raw_text.strip():
        raise GeminiMalformedOutputError(
            f"Gemini returned an empty response for {label} (finish_reason={finish_reason})"
        )
    try:
        return response_schema.model_validate_json(raw_text)
    except ValidationError as exc:
        head = raw_text[:140].replace("\n", " ")
        tail = raw_text[-140:].replace("\n", " ") if len(raw_text) > 200 else ""
        first_err = exc.errors()[0].get("msg", str(exc)) if exc.errors() else str(exc)
        logger.warning(
            "Gemini returned invalid/truncated JSON for %s (finish_reason=%s, chars=%d, head=%r, tail=%r): %s",
            label,
            finish_reason,
            len(raw_text),
            head,
            tail,
            first_err,
        )
        raise GeminiMalformedOutputError(
            f"Invalid or truncated JSON for {label} (finish_reason={finish_reason}, chars={len(raw_text)})"
        ) from exc


def _is_daily_quota_error(exc: Exception) -> bool:
    """Detect daily quota exhaustion (e.g. Free Tier 20 req/day) where sleeping 10s won't help."""
    msg = str(exc).lower()
    return any(
        token in msg
        for token in (
            "generaterequestsperday",
            "requests per day",
            "free_tier_requests",
            "perdayperproject",
        )
    )


def _is_retryable_gemini_error(exc: Exception) -> bool:
    if isinstance(exc, (GeminiMalformedOutputError, ValidationError)):
        return True
    msg = str(exc).lower()
    return any(
        token in msg
        for token in (
            "429",
            "resource_exhausted",
            "rate limit",
            "quota",
            "503",
            "500",
            "504",
            "unavailable",
            "high demand",
            "overloaded",
            "deadline",
            "timed out",
            "connection",
            "video ingestion failed",
            "json_invalid",
            "eof while parsing",
            "empty response",
            "invalid or truncated json",
            "max_tokens",
        )
    )


def _resolve_media_resolution(level: str | None):
    from google.genai import types

    key = f"MEDIA_RESOLUTION_{(level or settings.gemini_video_resolution or 'HIGH').strip().upper()}"
    return getattr(types.MediaResolution, key, types.MediaResolution.MEDIA_RESOLUTION_HIGH)


def _resolve_thinking_config(level: str | None):
    from google.genai import types

    cleaned = (level or "").strip().upper()
    if not cleaned:
        return None
    # Note: MINIMAL is rejected on gemini-3.8-flash; clamp safely to LOW
    if cleaned == "MINIMAL":
        cleaned = "LOW"
    enum_val = getattr(types.ThinkingLevel, cleaned, None)
    if enum_val is None:
        return None
    return types.ThinkingConfig(thinking_level=enum_val)


def build_video_part(
    file_uri: str,
    fps: float | None = None,
    start_sec: float | None = None,
    end_sec: float | None = None,
    media_processing: str | None = None,
):
    """Build a google.genai.types.Part carrying custom FPS, optional start/end offset, and optional AGENTIC/STATIC mode."""
    from google.genai import types

    meta_kwargs: dict = {}
    effective_fps = fps if fps is not None else settings.gemini_video_fps
    if effective_fps and effective_fps > 0 and (media_processing or "").upper() != "AGENTIC":
        meta_kwargs["fps"] = float(effective_fps)
    start_int: int | None = None
    if start_sec is not None:
        start_int = max(0, int(start_sec))
        meta_kwargs["start_offset"] = f"{start_int}s"
    if end_sec is not None:
        end_int = max(1, int(round(end_sec)))
        if start_int is not None and end_int <= start_int:
            end_int = start_int + 1
        meta_kwargs["end_offset"] = f"{end_int}s"

    part_kwargs: dict = {
        "file_data": types.FileData(file_uri=file_uri, mime_type="video/mp4"),
        "video_metadata": types.VideoMetadata(**meta_kwargs) if meta_kwargs else None,
    }
    if media_processing:
        mp_enum = getattr(types.MediaProcessing, media_processing.strip().upper(), None)
        if mp_enum is not None:
            part_kwargs["media_processing"] = mp_enum

    return types.Part(**part_kwargs)


class GeminiClient:
    """Thin async-friendly wrapper over the official google-genai SDK (AI Studio OR Vertex AI) with automatic backoff & fallback."""

    def __init__(self, api_key: str | None = None, use_vertex_ai: bool | None = None) -> None:
        self.api_key = (api_key if api_key is not None else settings.gemini_api_key).strip()
        self._use_vertex_override = use_vertex_ai
        self._client = None
        self.usage_calls = 0
        self.unmetered_calls = 0
        self.unknown_model_calls = 0
        self.cache_write_unreported_calls = 0
        self.total_prompt_tokens = 0
        self.total_output_tokens = 0
        self.total_thinking_tokens = 0
        self.total_cost_usd = 0.0
        self.last_call_cost_usd = 0.0
        self.last_call_had_usage = False
        self._usage_lock = threading.Lock()

    @property
    def cost_incomplete(self) -> bool:
        return self.unmetered_calls > 0 or self.unknown_model_calls > 0 or self.cache_write_unreported_calls > 0

    def _record_usage(self, response, model: str) -> None:
        usage = extract_usage_metadata(response)
        unknown = price_for_model(model) is None
        with self._usage_lock:
            self.last_call_had_usage = bool(usage)
            if unknown:
                self.unknown_model_calls += 1
            if usage and gemini4_cache_write_unreported(model, usage):
                self.cache_write_unreported_calls += 1
            if not usage:
                self.unmetered_calls += 1
                self.last_call_cost_usd = 0.0
                logger.warning(
                    "Gemini call model=%s returned no usage_metadata — job cost will be marked incomplete",
                    model,
                )
                return
            prompt = int(usage.get("prompt_token_count") or 0)
            output = int(usage.get("candidates_token_count") or 0)
            thinking = int(usage.get("thoughts_token_count") or 0)
            cost = 0.0 if unknown else cost_from_usage_metadata(model, usage)
            self.usage_calls += 1
            self.total_prompt_tokens += prompt
            self.total_output_tokens += output
            self.total_thinking_tokens += thinking
            self.last_call_cost_usd = cost
            self.total_cost_usd += cost
        logger.info(
            "Gemini usage model=%s prompt_tokens=%d output_tokens=%d thinking_tokens=%d cost_usd=%.6f incomplete=%s",
            model,
            prompt,
            output,
            thinking,
            cost,
            unknown or not usage,
        )

    def log_job_usage(self, job_kind: str, job_id: str) -> None:
        logger.info(
            "Job %s %s Gemini cost $%.4f across %d metered call(s) "
            "(prompt_tokens=%d output_tokens=%d thinking_tokens=%d unmetered=%d unknown_model=%d incomplete=%s)",
            job_kind,
            job_id,
            self.total_cost_usd,
            self.usage_calls,
            self.total_prompt_tokens,
            self.total_output_tokens,
            self.total_thinking_tokens,
            self.unmetered_calls,
            self.unknown_model_calls,
            self.cost_incomplete,
        )

    @property
    def is_vertex_ai(self) -> bool:
        if self._use_vertex_override is not None:
            return bool(self._use_vertex_override)
        return settings.has_vertex_ai

    @property
    def is_live(self) -> bool:
        return bool(self.is_vertex_ai or self.api_key)

    def _get_client(self):
        if self._client is None:
            from google import genai  # lazy import keeps startup crisp

            if self.is_vertex_ai:
                from app.services.gcs_storage import load_gcp_credentials

                creds = load_gcp_credentials()
                kwargs: dict = {
                    "vertexai": True,
                    "project": settings.gcp_project_id.strip(),
                    "location": (settings.gcp_location or "global").strip(),
                }
                if creds is not None:
                    kwargs["credentials"] = creds
                self._client = genai.Client(**kwargs)
            else:
                self._client = genai.Client(api_key=self.api_key)
        return self._client

    def _call_with_retry(self, fn, label: str, max_attempts: int = 5):
        last_exc: Exception | None = None
        malformed_attempts = 0
        for attempt in range(1, max_attempts + 1):
            try:
                return fn()
            except Exception as exc:
                last_exc = exc
                # Do NOT waste 30s retrying the same model if its daily quota (e.g. Free Tier 20/day) is exhausted
                if _is_daily_quota_error(exc):
                    logger.warning("Gemini %s hit daily quota limit — skipping retries on this model", label)
                    raise
                if isinstance(exc, GeminiMalformedOutputError):
                    malformed_attempts += 1
                    # Retry once on the same model (with anti-repetition config), then step to fallback model immediately
                    if attempt < max_attempts and malformed_attempts < 2:
                        delay = 1.0 + random.uniform(0.2, 0.8)
                        logger.warning(
                            "Gemini %s malformed/truncated output (attempt %d/%d): %s — retrying in %.1fs with anti-repetition config",
                            label,
                            attempt,
                            max_attempts,
                            exc,
                            delay,
                        )
                        time.sleep(delay)
                        continue
                    raise
                if attempt < max_attempts and _is_retryable_gemini_error(exc):
                    base_delay = min(40, 4 * (2 ** (attempt - 1)))
                    delay = base_delay + random.uniform(0.5, 2.5)
                    logger.warning(
                        "Gemini %s transient error (attempt %d/%d): %s — retrying in %.1fs",
                        label,
                        attempt,
                        max_attempts,
                        exc,
                        delay,
                    )
                    time.sleep(delay)
                    continue
                raise
        assert last_exc is not None
        raise last_exc

    def _run_with_model_fallback(self, invoker, primary_model: str, label: str):
        """Try primary model with retries; if 503/429/quota or malformed JSON, walk through the multi-tier fallback chain."""
        candidates = [primary_model] + [m for m in settings.fallback_model_chain if m != primary_model]
        last_exc: Exception | None = None

        for idx, target_model in enumerate(candidates):
            is_fallback = idx > 0
            attempts = 4 if idx == 0 else 3
            try:
                return self._call_with_retry(
                    lambda tm=target_model, fb=is_fallback: invoker(tm, fb),
                    label=f"{label}:{target_model}" + (":fallback" if is_fallback else ""),
                    max_attempts=attempts,
                )
            except Exception as exc:
                last_exc = exc
                can_step = _is_retryable_gemini_error(exc) or is_fallback
                if not can_step:
                    raise
                if idx + 1 < len(candidates):
                    logger.warning(
                        "Model %s failed for %s (%s); stepping to fallback %s",
                        target_model,
                        label,
                        exc,
                        candidates[idx + 1],
                    )
                    continue
                raise

        assert last_exc is not None
        raise last_exc

    def _upload_and_wait_sync(self, video_path: Path, max_upload_attempts: int = 3) -> tuple[str, str]:
        """Upload a video to GCS (Vertex AI mode — instant, zero ingestion wait) or Gemini Files API (AI Studio mode)."""
        if self.is_vertex_ai:
            if not settings.has_gcs_storage:
                raise RuntimeError(
                    "USE_VERTEX_AI=true requires GCS_BUCKET_NAME so CourtIQ can stage video clips at gs:// URIs."
                )
            from app.services.gcs_storage import upload_local_file_to_gcs

            clip_subdir = f"clips/{uuid.uuid4().hex[:8]}"
            gcs_uri = self._call_with_retry(
                lambda: upload_local_file_to_gcs(video_path, session_id="_tmp", subdir=clip_subdir),
                label=f"gcs.upload({video_path.name})",
                max_attempts=3,
            )
            return gcs_uri, gcs_uri

        client = self._get_client()
        last_err_detail = ""

        for upload_attempt in range(1, max_upload_attempts + 1):
            uploaded = self._call_with_retry(
                lambda: client.files.upload(file=str(video_path), config={"mime_type": "video/mp4"}),
                label=f"files.upload({video_path.name})",
            )
            deadline = time.time() + 420
            while getattr(uploaded.state, "name", str(uploaded.state)) == "PROCESSING":
                if time.time() > deadline:
                    raise TimeoutError(f"Gemini video processing timed out for {video_path.name}")
                time.sleep(3)
                uploaded = self._call_with_retry(
                    lambda: client.files.get(name=uploaded.name),
                    label=f"files.get({uploaded.name})",
                    max_attempts=5,
                )

            state_name = getattr(uploaded.state, "name", str(uploaded.state))
            if state_name != "FAILED":
                return str(uploaded.name), str(uploaded.uri)

            err_obj = getattr(uploaded, "error", None)
            last_err_detail = f" ({err_obj})" if err_obj else ""
            logger.warning(
                "Gemini Files API returned state=FAILED for %s%s (attempt %d/%d)",
                video_path.name,
                last_err_detail,
                upload_attempt,
                max_upload_attempts,
            )
            self._delete_remote_sync(str(uploaded.name))
            if upload_attempt < max_upload_attempts:
                time.sleep(4 * upload_attempt + random.uniform(0.5, 2.0))

        raise RuntimeError(f"Gemini video ingestion failed for {video_path.name}{last_err_detail}")

    def _delete_remote_sync(self, remote_name: str) -> None:
        if not remote_name:
            return
        if remote_name.startswith("gs://"):
            from app.services.gcs_storage import delete_gcs_uri

            delete_gcs_uri(remote_name)
            return
        try:
            self._get_client().files.delete(name=remote_name)
        except Exception:
            pass

    def _analyze_remote_video_sync(
        self,
        file_uri: str,
        prompt: str,
        response_schema: type[T],
        model: str,
        label: str,
        fps: float | None = None,
        start_sec: float | None = None,
        end_sec: float | None = None,
        media_resolution: str | None = None,
        thinking_level: str | None = None,
        media_processing: str | None = None,
        reference_image_bytes: bytes | None = None,
    ) -> T:
        from google.genai import types

        client = self._get_client()
        video_part = build_video_part(
            file_uri=file_uri,
            fps=fps,
            start_sec=start_sec,
            end_sec=end_sec,
            media_processing=media_processing,
        )
        base_cfg_kwargs: dict = {
            "response_mime_type": "application/json",
            "response_schema": response_schema,
            # Cap output tokens on 2-3 min video windows so repetition loops terminate fast instead of burning 65k tokens
            "max_output_tokens": 16384,
        }
        thinking_cfg = _resolve_thinking_config(thinking_level or settings.gemini_watcher_thinking)
        if thinking_cfg is not None:
            base_cfg_kwargs["thinking_config"] = thinking_cfg

        contents: list = [video_part]
        if reference_image_bytes:
            contents.append(types.Part.from_bytes(data=reference_image_bytes, mime_type="image/png"))
        contents.append(prompt)
        malformed_hits: dict[str, int] = {}

        def _invoke(target_model: str, is_fallback: bool) -> T:
            cfg = dict(base_cfg_kwargs)
            retries_after_malformed = malformed_hits.get(target_model, 0)
            if retries_after_malformed > 0:
                # Break deterministic token-repetition loops by stepping thinking to LOW and nudging temperature
                low_thinking = _resolve_thinking_config("LOW")
                if low_thinking is not None:
                    cfg["thinking_config"] = low_thinking
                cfg["temperature"] = 0.4
            if (media_processing or "").upper() != "AGENTIC":
                # On fallback after persistent 503/429 on HIGH res, step down to MEDIUM to ease serving load
                eff_res = (
                    "MEDIUM"
                    if is_fallback and (media_resolution or settings.gemini_video_resolution).upper() == "HIGH"
                    else media_resolution
                )
                cfg["media_resolution"] = _resolve_media_resolution(eff_res)
            try:
                response = client.models.generate_content(
                    model=target_model,
                    contents=contents,
                    config=types.GenerateContentConfig(**cfg),
                )
                self._record_usage(response, target_model)
            except Exception as exc:
                if "400" in str(exc) or "INVALID_ARGUMENT" in str(exc):
                    logger.warning(
                        "Gemini %s returned 400 INVALID_ARGUMENT (label=%s, file_uri=%s, start=%s, end=%s, fps=%s, res=%s, thinking=%s, schema=%s): %s",
                        target_model,
                        label,
                        file_uri,
                        start_sec,
                        end_sec,
                        fps,
                        media_resolution,
                        thinking_level,
                        response_schema.__name__,
                        exc,
                    )
                # Some fallback models reject optional thinking_config or media_resolution with HTTP 400; retry with minimal JSON config
                if is_fallback and "400" in str(exc):
                    logger.warning(
                        "Fallback model %s returned 400 with full config (%s); retrying with minimal config",
                        target_model,
                        exc,
                    )
                    minimal_cfg = {
                        "response_mime_type": "application/json",
                        "response_schema": response_schema,
                        "max_output_tokens": 16384,
                    }
                    response = client.models.generate_content(
                        model=target_model,
                        contents=contents,
                        config=types.GenerateContentConfig(**minimal_cfg),
                    )
                    self._record_usage(response, target_model)
                else:
                    raise

            try:
                return _parse_structured_response(response, response_schema, label)
            except GeminiMalformedOutputError:
                malformed_hits[target_model] = retries_after_malformed + 1
                raise

        return self._run_with_model_fallback(_invoke, model, label=label)

    def _generate_with_video_sync(
        self,
        video_path: Path,
        prompt: str,
        response_schema: type[T],
        model: str,
        fps: float | None = None,
        media_resolution: str | None = None,
        thinking_level: str | None = None,
        reference_image_bytes: bytes | None = None,
    ) -> T:
        remote_name, remote_uri = self._upload_and_wait_sync(video_path)
        try:
            return self._analyze_remote_video_sync(
                file_uri=remote_uri,
                prompt=prompt,
                response_schema=response_schema,
                model=model,
                label=f"video:{video_path.name}",
                fps=fps,
                media_resolution=media_resolution,
                thinking_level=thinking_level,
                reference_image_bytes=reference_image_bytes,
            )
        finally:
            self._delete_remote_sync(remote_name)

    def _generate_text_sync(
        self,
        prompt: str,
        response_schema: type[T],
        model: str,
        thinking_level: str | None = None,
    ) -> T:
        from google.genai import types

        client = self._get_client()
        base_cfg_kwargs: dict = {
            "response_mime_type": "application/json",
            "response_schema": response_schema,
            "max_output_tokens": 24576,
        }
        thinking_cfg = _resolve_thinking_config(thinking_level or settings.gemini_grader_thinking)
        if thinking_cfg is not None:
            base_cfg_kwargs["thinking_config"] = thinking_cfg
        label = f"text:{response_schema.__name__}"
        malformed_hits: dict[str, int] = {}

        def _invoke(target_model: str, _is_fallback: bool) -> T:
            cfg = dict(base_cfg_kwargs)
            retries_after_malformed = malformed_hits.get(target_model, 0)
            if retries_after_malformed > 0:
                low_thinking = _resolve_thinking_config("LOW")
                if low_thinking is not None:
                    cfg["thinking_config"] = low_thinking
                cfg["temperature"] = 0.4
            response = client.models.generate_content(
                model=target_model,
                contents=prompt,
                config=types.GenerateContentConfig(**cfg),
            )
            self._record_usage(response, target_model)
            try:
                return _parse_structured_response(response, response_schema, label)
            except GeminiMalformedOutputError:
                malformed_hits[target_model] = retries_after_malformed + 1
                raise

        return self._run_with_model_fallback(_invoke, model, label=label)

    def _analyze_multimodal_parts_sync(
        self,
        contents: list,
        response_schema: type[T],
        model: str,
        label: str,
        media_resolution: str | None = None,
        thinking_level: str | None = None,
    ) -> T:
        from google.genai import types

        client = self._get_client()
        base_cfg_kwargs: dict = {
            "response_mime_type": "application/json",
            "response_schema": response_schema,
            "max_output_tokens": 24576,
        }
        if media_resolution:
            base_cfg_kwargs["media_resolution"] = _resolve_media_resolution(media_resolution)
        thinking_cfg = _resolve_thinking_config(thinking_level or settings.gemini_grader_thinking)
        if thinking_cfg is not None:
            base_cfg_kwargs["thinking_config"] = thinking_cfg
        malformed_hits: dict[str, int] = {}

        def _invoke(target_model: str, _is_fallback: bool) -> T:
            cfg = dict(base_cfg_kwargs)
            retries_after_malformed = malformed_hits.get(target_model, 0)
            if retries_after_malformed > 0:
                low_thinking = _resolve_thinking_config("LOW")
                if low_thinking is not None:
                    cfg["thinking_config"] = low_thinking
                cfg["temperature"] = 0.4
            response = client.models.generate_content(
                model=target_model,
                contents=contents,
                config=types.GenerateContentConfig(**cfg),
            )
            self._record_usage(response, target_model)
            try:
                return _parse_structured_response(response, response_schema, label)
            except GeminiMalformedOutputError:
                malformed_hits[target_model] = retries_after_malformed + 1
                raise

        return self._run_with_model_fallback(_invoke, model, label=label)

    async def analyze_multimodal_parts(
        self,
        contents: list,
        response_schema: type[T],
        model: str | None = None,
        label: str = "multimodal",
        media_resolution: str | None = None,
        thinking_level: str | None = None,
    ) -> T:
        return await asyncio.to_thread(
            self._analyze_multimodal_parts_sync,
            contents,
            response_schema,
            model or settings.gemini_pro_model,
            label,
            media_resolution,
            thinking_level,
        )

    async def upload_video_file(self, video_path: Path) -> tuple[str, str]:
        return await asyncio.to_thread(self._upload_and_wait_sync, video_path)

    async def delete_remote_file(self, remote_name: str) -> None:
        await asyncio.to_thread(self._delete_remote_sync, remote_name)

    async def analyze_remote_video(
        self,
        file_uri: str,
        prompt: str,
        response_schema: type[T],
        model: str | None = None,
        label: str = "remote-video",
        fps: float | None = None,
        start_sec: float | None = None,
        end_sec: float | None = None,
        media_resolution: str | None = None,
        thinking_level: str | None = None,
        media_processing: str | None = None,
        reference_image_bytes: bytes | None = None,
    ) -> T:
        return await asyncio.to_thread(
            self._analyze_remote_video_sync,
            file_uri,
            prompt,
            response_schema,
            model or settings.gemini_flash_model,
            label,
            fps,
            start_sec,
            end_sec,
            media_resolution,
            thinking_level,
            media_processing,
            reference_image_bytes,
        )

    async def analyze_video_window(
        self,
        video_path: Path,
        prompt: str,
        response_schema: type[T],
        model: str | None = None,
        fps: float | None = None,
        media_resolution: str | None = None,
        thinking_level: str | None = None,
        reference_image_bytes: bytes | None = None,
    ) -> T:
        return await asyncio.to_thread(
            self._generate_with_video_sync,
            video_path,
            prompt,
            response_schema,
            model or settings.gemini_flash_model,
            fps,
            media_resolution,
            thinking_level,
            reference_image_bytes,
        )

    analyze_video_clip = analyze_video_window

    async def generate_structured(
        self,
        prompt: str,
        response_schema: type[T],
        model: str | None = None,
        thinking_level: str | None = None,
    ) -> T:
        return await asyncio.to_thread(
            self._generate_text_sync,
            prompt,
            response_schema,
            model or settings.gemini_pro_model,
            thinking_level,
        )
