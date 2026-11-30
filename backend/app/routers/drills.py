"""Reusable, versioned Drill Library API endpoints including YouTube video-to-prompt learning."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.orm import Session

from app.db import get_db
from app.models import DrillTemplate
from app.schemas import (
    DrillCreate,
    DrillEnhancementOutput,
    DrillLearnYouTubeRequest,
    DrillOut,
    DrillUpdate,
)
from app.services.knowledge_extractor import KnowledgeExtractor, normalize_youtube_url
from app.services.knowledge_jobs import get_knowledge_job, start_knowledge_job

router = APIRouter(prefix="/api/drills", tags=["drills"])


@router.get("", response_model=list[DrillOut])
def list_drills(
    category: str | None = Query(default=None),
    q: str | None = Query(default=None),
    db: Session = Depends(get_db),
):
    query = db.query(DrillTemplate)
    if category and category.lower() != "all":
        query = query.filter(DrillTemplate.category == category)
    drills = query.order_by(DrillTemplate.usage_count.desc(), DrillTemplate.name.asc()).all()
    if q and q.strip():
        needle = q.strip().lower()
        drills = [
            d for d in drills
            if needle in d.name.lower() or needle in d.default_prompt.lower() or needle in d.category.lower()
        ]
    return drills


@router.post("", response_model=DrillOut, status_code=201)
def create_drill(payload: DrillCreate, db: Session = Depends(get_db)):
    drill = DrillTemplate(
        name=payload.name.strip(),
        category=payload.category.strip() or "Defense",
        segment_type=payload.segment_type,
        default_prompt=payload.default_prompt.strip(),
        default_court_zone=payload.default_court_zone,
        source_references_json=[r.model_dump() for r in payload.source_references] if payload.source_references else [],
        version=1,
    )
    db.add(drill)
    db.commit()
    db.refresh(drill)
    return drill


@router.post("/learn-youtube", response_model=DrillEnhancementOutput)
async def learn_drill_from_youtube(payload: DrillLearnYouTubeRequest, db: Session = Depends(get_db)):
    """Watch & listen to a public YouTube coaching clip via Gemini and propose an enhanced drill grading prompt."""
    drill_name = payload.drill_name.strip()
    existing_prompt = payload.existing_prompt.strip()
    if payload.drill_id:
        existing = db.get(DrillTemplate, payload.drill_id)
        if not existing:
            raise HTTPException(status_code=404, detail="Target drill not found.")
        drill_name = drill_name or existing.name
        existing_prompt = existing_prompt or existing.default_prompt

    extractor = KnowledgeExtractor()
    try:
        return await extractor.learn_drill_from_youtube(
            youtube_url=payload.youtube_url,
            drill_name=drill_name,
            existing_prompt=existing_prompt,
            start_ts=payload.start_ts,
            end_ts=payload.end_ts,
            focus_notes=payload.focus_notes,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"YouTube analysis failed: {exc}") from exc


@router.post("/learn-youtube/jobs", status_code=202)
async def start_learn_drill_youtube_job(payload: DrillLearnYouTubeRequest, db: Session = Depends(get_db)):
    """Start YouTube drill analysis asynchronously so reverse proxies never time out (HTTP 504)."""
    try:
        canonical_url = normalize_youtube_url(payload.youtube_url)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    drill_name = payload.drill_name.strip()
    existing_prompt = payload.existing_prompt.strip()
    if payload.drill_id:
        existing = db.get(DrillTemplate, payload.drill_id)
        if not existing:
            raise HTTPException(status_code=404, detail="Target drill not found.")
        drill_name = drill_name or existing.name
        existing_prompt = existing_prompt or existing.default_prompt

    async def _run():
        extractor = KnowledgeExtractor()
        out = await extractor.learn_drill_from_youtube(
            youtube_url=canonical_url,
            drill_name=drill_name,
            existing_prompt=existing_prompt,
            start_ts=payload.start_ts,
            end_ts=payload.end_ts,
            focus_notes=payload.focus_notes,
        )
        return out.model_dump(mode="json")

    return start_knowledge_job(_run, initial_message="Watching & listening to YouTube coaching video...")


@router.get("/learn-youtube/jobs/{job_id}")
def get_learn_drill_youtube_job(job_id: str):
    job = get_knowledge_job(job_id)
    if not job:
        raise HTTPException(status_code=404, detail="YouTube analysis job not found.")
    return job


@router.patch("/{drill_id}", response_model=DrillOut)
def update_drill(drill_id: str, payload: DrillUpdate, db: Session = Depends(get_db)):
    drill = db.get(DrillTemplate, drill_id)
    if not drill:
        raise HTTPException(status_code=404, detail="Drill not found.")
    updates = payload.model_dump(exclude_unset=True)
    append_ref = updates.pop("append_reference", None)
    prompt_changed = "default_prompt" in updates and updates["default_prompt"] != drill.default_prompt

    for field, val in updates.items():
        setattr(drill, field, val.strip() if isinstance(val, str) else val)

    if append_ref:
        refs = list(drill.source_references_json or [])
        if not any(r.get("url") == append_ref.get("url") and append_ref.get("url") for r in refs):
            refs.append(append_ref)
        drill.source_references_json = refs

    if prompt_changed:
        drill.version += 1
    db.commit()
    db.refresh(drill)
    return drill


@router.delete("/{drill_id}", status_code=204)
def delete_drill(drill_id: str, db: Session = Depends(get_db)):
    drill = db.get(DrillTemplate, drill_id)
    if not drill:
        raise HTTPException(status_code=404, detail="Drill not found.")
    db.delete(drill)
    db.commit()
