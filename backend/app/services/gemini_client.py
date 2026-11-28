"""Google Gemini API wrapper supporting native MP4 video+audio upload and structured Pydantic outputs.

When GEMINI_API_KEY is not configured, exposes clear mode detection so the orchestrator can run
in deterministic Demo/Dry-Run mode for local UI and pipeline validation.
"""

from __future__ import annotations

import asyncio
import time
from pathlib import Path
from typing import TypeVar

from pydantic import BaseModel

from app.config import settings

T = TypeVar("T", bound=BaseModel)


class GeminiClient:
    """Thin async-friendly wrapper over the official google-genai SDK."""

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

    def _generate_with_video_sync(
        self,
        video_path: Path,
        prompt: str,
        response_schema: type[T],
        model: str,
    ) -> T:
        from google.genai import types

        client = self._get_client()
        uploaded = client.files.upload(file=str(video_path))
        try:
            # Wait until Gemini finishes ingesting video + audio frames
            deadline = time.time() + 240
            while getattr(uploaded.state, "name", str(uploaded.state)) == "PROCESSING":
                if time.time() > deadline:
                    raise TimeoutError(f"Gemini video processing timed out for {video_path.name}")
                time.sleep(2)
                uploaded = client.files.get(name=uploaded.name)

            state_name = getattr(uploaded.state, "name", str(uploaded.state))
            if state_name == "FAILED":
                raise RuntimeError(f"Gemini video ingestion failed for {video_path.name}")

            response = client.models.generate_content(
                model=model,
                contents=[uploaded, prompt],
                config=types.GenerateContentConfig(
                    response_mime_type="application/json",
                    response_schema=response_schema,
                    temperature=0.2,
                ),
            )
            if getattr(response, "parsed", None) is not None:
                return response.parsed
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
        response = client.models.generate_content(
            model=model,
            contents=prompt,
            config=types.GenerateContentConfig(
                response_mime_type="application/json",
                response_schema=response_schema,
                temperature=0.25,
            ),
        )
        if getattr(response, "parsed", None) is not None:
            return response.parsed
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
