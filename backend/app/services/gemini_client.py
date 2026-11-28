"""Google Gemini API wrapper supporting native MP4 video+audio upload, retries, and structured Pydantic outputs."""

from __future__ import annotations

import asyncio
import logging
import time
from pathlib import Path
from typing import TypeVar

from pydantic import BaseModel

from app.config import settings

logger = logging.getLogger(__name__)
T = TypeVar("T", bound=BaseModel)


def _is_retryable_gemini_error(exc: Exception) -> bool:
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
            "unavailable",
            "deadline",
            "timed out",
            "connection",
        )
    )


class GeminiClient:
    """Thin async-friendly wrapper over the official google-genai SDK with automatic backoff."""

    def __init__(self, api_key: str | None = None) -> None:
        self.api_key = (api_key if api_key is not None else settings.gemini_api_key).strip()
        self._client = None

    @property
    def is_live(self) -> bool:
        return bool(self.api_key)

    def _get_client(self):
        if self._client is None:
            from google import genai  # lazy import keeps startup crisp

            self._client = genai.Client(api_key=self.api_key)
        return self._client

    def _call_with_retry(self, fn, label: str, max_attempts: int = 4):
        last_exc: Exception | None = None
        for attempt in range(1, max_attempts + 1):
            try:
                return fn()
            except Exception as exc:
                last_exc = exc
                if attempt < max_attempts and _is_retryable_gemini_error(exc):
                    delay = min(30, 3 * (2 ** (attempt - 1)))
                    logger.warning("Gemini %s transient error (attempt %d/%d): %s — retrying in %ds", label, attempt, max_attempts, exc, delay)
                    time.sleep(delay)
                    continue
                raise
        assert last_exc is not None
        raise last_exc

    def _generate_with_video_sync(
        self,
        video_path: Path,
        prompt: str,
        response_schema: type[T],
        model: str,
    ) -> T:
        from google.genai import types

        client = self._get_client()
        uploaded = self._call_with_retry(
            lambda: client.files.upload(file=str(video_path), config={"mime_type": "video/mp4"}),
            label=f"files.upload({video_path.name})",
        )
        try:
            deadline = time.time() + 300
            while getattr(uploaded.state, "name", str(uploaded.state)) == "PROCESSING":
                if time.time() > deadline:
                    raise TimeoutError(f"Gemini video processing timed out for {video_path.name}")
                time.sleep(2)
                uploaded = client.files.get(name=uploaded.name)

            state_name = getattr(uploaded.state, "name", str(uploaded.state))
            if state_name == "FAILED":
                raise RuntimeError(f"Gemini video ingestion failed for {video_path.name}")

            def _invoke():
                return client.models.generate_content(
                    model=model,
                    contents=[uploaded, prompt],
                    config=types.GenerateContentConfig(
                        response_mime_type="application/json",
                        response_schema=response_schema,
                        temperature=0.2,
                    ),
                )

            response = self._call_with_retry(_invoke, label=f"video:{model}:{video_path.name}")
            if getattr(response, "parsed", None) is not None:
                return response.parsed
            if not response.text:
                raise RuntimeError(f"Gemini returned an empty response for {video_path.name}")
            return response_schema.model_validate_json(response.text)
        finally:
            try:
                client.files.delete(name=uploaded.name)
            except Exception:
                pass

    def _generate_text_sync(
        self,
        prompt: str,
        response_schema: type[T],
        model: str,
    ) -> T:
        from google.genai import types

        client = self._get_client()

        def _invoke():
            return client.models.generate_content(
                model=model,
                contents=prompt,
                config=types.GenerateContentConfig(
                    response_mime_type="application/json",
                    response_schema=response_schema,
                    temperature=0.25,
                ),
            )

        response = self._call_with_retry(_invoke, label=f"text:{model}:{response_schema.__name__}")
        if getattr(response, "parsed", None) is not None:
            return response.parsed
        if not response.text:
            raise RuntimeError(f"Gemini returned an empty response for {response_schema.__name__}")
        return response_schema.model_validate_json(response.text)

    async def analyze_video_window(
        self,
        video_path: Path,
        prompt: str,
        response_schema: type[T],
        model: str | None = None,
    ) -> T:
        return await asyncio.to_thread(
            self._generate_with_video_sync,
            video_path,
            prompt,
            response_schema,
            model or settings.gemini_flash_model,
        )

    async def generate_structured(
        self,
        prompt: str,
        response_schema: type[T],
        model: str | None = None,
    ) -> T:
        return await asyncio.to_thread(
            self._generate_text_sync,
            prompt,
            response_schema,
            model or settings.gemini_pro_model,
        )
