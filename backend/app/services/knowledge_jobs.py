"""Lightweight async background job runner for long-running YouTube & Playbook document extractions.

Prevents reverse proxies (e.g. Nginx 60s gateway timeouts) from returning HTTP 504 while
Gemini watches long YouTube coaching videos or inspects multi-diagram PDF/Word playbooks.
"""

from __future__ import annotations

import asyncio
import time
import uuid
from typing import Any, Awaitable, Callable

_JOBS: dict[str, dict[str, Any]] = {}
_JOB_TTL_SECONDS = 3600


def _prune_old_jobs() -> None:
    cutoff = time.time() - _JOB_TTL_SECONDS
    stale = [jid for jid, info in _JOBS.items() if info.get("created_at", 0) < cutoff]
    for jid in stale:
        _JOBS.pop(jid, None)


def start_knowledge_job(
    coro_factory: Callable[[], Awaitable[Any]],
    initial_message: str = "Analyzing with Gemini...",
) -> dict[str, Any]:
    """Schedule an async extraction job in the background and return its job metadata immediately."""
    _prune_old_jobs()
    job_id = str(uuid.uuid4())
    record: dict[str, Any] = {
        "job_id": job_id,
        "status": "running",
        "message": initial_message,
        "result": None,
        "error": None,
        "created_at": time.time(),
    }
    _JOBS[job_id] = record

    async def _runner() -> None:
        try:
            result = await coro_factory()
            record["result"] = result
            record["status"] = "ready"
            record["message"] = "Complete"
        except Exception as exc:
            record["status"] = "failed"
            record["error"] = str(exc)
            record["message"] = f"Failed: {exc}"

    asyncio.create_task(_runner())
    return {
        "job_id": job_id,
        "status": record["status"],
        "message": record["message"],
    }


def get_knowledge_job(job_id: str) -> dict[str, Any] | None:
    info = _JOBS.get(job_id)
    if not info:
        return None
    return {
        "job_id": info["job_id"],
        "status": info["status"],
        "message": info["message"],
        "result": info["result"],
        "error": info["error"],
    }
