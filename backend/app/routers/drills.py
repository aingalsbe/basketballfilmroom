"""Reusable, versioned Drill Library API endpoints."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.orm import Session

from app.db import get_db
from app.models import DrillTemplate
from app.schemas import DrillCreate, DrillOut, DrillUpdate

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
        version=1,
    )
    db.add(drill)
    db.commit()
    db.refresh(drill)
    return drill


@router.patch("/{drill_id}", response_model=DrillOut)
def update_drill(drill_id: str, payload: DrillUpdate, db: Session = Depends(get_db)):
    drill = db.get(DrillTemplate, drill_id)
    if not drill:
        raise HTTPException(status_code=404, detail="Drill not found.")
    updates = payload.model_dump(exclude_unset=True)
    prompt_changed = "default_prompt" in updates and updates["default_prompt"] != drill.default_prompt
    for field, val in updates.items():
        setattr(drill, field, val.strip() if isinstance(val, str) else val)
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
