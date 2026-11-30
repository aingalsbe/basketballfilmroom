"""Team Playbook Knowledge Base API — ingest YouTube clinics, PDF playbooks, Word (.docx) playbooks with diagrams, or manual rules."""

from __future__ import annotations

from pathlib import Path
from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile
from sqlalchemy.orm import Session

from app.db import SessionLocal, get_db
from app.models import PlaybookEntry
from app.schemas import (
    PlaybookEntryOut,
    PlaybookManualCreate,
    PlaybookUpdate,
    PlaybookYouTubeRequest,
)
from app.services.knowledge_extractor import KnowledgeExtractor, normalize_youtube_url
from app.services.knowledge_jobs import get_knowledge_job, start_knowledge_job

router = APIRouter(prefix="/api/playbook", tags=["playbook"])


@router.get("", response_model=list[PlaybookEntryOut])
def list_playbook_entries(db: Session = Depends(get_db)):
    return (
        db.query(PlaybookEntry)
        .order_by(PlaybookEntry.active.desc(), PlaybookEntry.updated_at.desc())
        .all()
    )


@router.post("/manual", response_model=PlaybookEntryOut, status_code=201)
def create_manual_playbook_entry(payload: PlaybookManualCreate, db: Session = Depends(get_db)):
    entry = PlaybookEntry(
        title=payload.title.strip(),
        category=payload.category.strip() or "Philosophy",
        source_type="manual",
        source_label="Coach Manual Entry",
        summary=payload.summary.strip(),
        key_principles_json=payload.key_principles,
        a_grade_indicators_json=payload.a_grade_indicators,
        red_flag_breakdowns_json=payload.red_flag_breakdowns,
        grading_rules=payload.grading_rules.strip(),
        diagram_count=0,
        active=payload.active,
    )
    db.add(entry)
    db.commit()
    db.refresh(entry)
    return entry


@router.post("/learn-youtube", response_model=PlaybookEntryOut, status_code=201)
async def learn_playbook_from_youtube(payload: PlaybookYouTubeRequest, db: Session = Depends(get_db)):
    """Watch & listen to a public YouTube coaching video and save extracted system rules to Team Playbook."""
    extractor = KnowledgeExtractor()
    try:
        canonical = normalize_youtube_url(payload.youtube_url)
        extracted = await extractor.extract_playbook_from_youtube(
            youtube_url=canonical,
            title=payload.title,
            category=payload.category,
            start_ts=payload.start_ts,
            end_ts=payload.end_ts,
            focus_notes=payload.focus_notes,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"YouTube playbook extraction failed: {exc}") from exc

    entry = PlaybookEntry(
        title=(payload.title.strip() or extracted.suggested_title),
        category=payload.category.strip() or "Philosophy",
        source_type="youtube",
        source_label=canonical,
        summary=extracted.summary,
        key_principles_json=extracted.key_principles,
        a_grade_indicators_json=extracted.a_grade_indicators,
        red_flag_breakdowns_json=extracted.red_flag_breakdowns,
        grading_rules=extracted.grading_rules,
        diagram_count=0,
        active=True,
    )
    db.add(entry)
    db.commit()
    db.refresh(entry)
    return entry


@router.post("/learn-youtube/jobs", status_code=202)
async def start_learn_playbook_youtube_job(payload: PlaybookYouTubeRequest):
    """Start YouTube playbook extraction asynchronously so reverse proxies never time out (HTTP 504)."""
    try:
        canonical = normalize_youtube_url(payload.youtube_url)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    async def _run():
        extractor = KnowledgeExtractor()
        extracted = await extractor.extract_playbook_from_youtube(
            youtube_url=canonical,
            title=payload.title,
            category=payload.category,
            start_ts=payload.start_ts,
            end_ts=payload.end_ts,
            focus_notes=payload.focus_notes,
        )
        with SessionLocal() as db:
            entry = PlaybookEntry(
                title=(payload.title.strip() or extracted.suggested_title),
                category=payload.category.strip() or "Philosophy",
                source_type="youtube",
                source_label=canonical,
                summary=extracted.summary,
                key_principles_json=extracted.key_principles,
                a_grade_indicators_json=extracted.a_grade_indicators,
                red_flag_breakdowns_json=extracted.red_flag_breakdowns,
                grading_rules=extracted.grading_rules,
                diagram_count=0,
                active=True,
            )
            db.add(entry)
            db.commit()
            db.refresh(entry)
            return PlaybookEntryOut.model_validate(entry).model_dump(mode="json")

    return start_knowledge_job(_run, initial_message="Watching YouTube video & extracting playbook rules...")


@router.post("/upload-doc", response_model=PlaybookEntryOut, status_code=201)
async def upload_playbook_document(
    file: UploadFile = File(...),
    title: str = Form(default=""),
    category: str = Form(default="Offense"),
    focus_notes: str = Form(default=""),
    db: Session = Depends(get_db),
):
    """Ingest a PDF or Word (.docx) playbook including court diagrams and wording into Team Playbook."""
    filename = Path(file.filename or "playbook").name
    ext = Path(filename).suffix.lower()
    if ext not in (".pdf", ".docx"):
        raise HTTPException(
            status_code=400,
            detail="Unsupported playbook file format. Please upload a .pdf or .docx Word document.",
        )

    raw = await file.read()
    if not raw:
        raise HTTPException(status_code=400, detail="Uploaded playbook file is empty.")

    extractor = KnowledgeExtractor()
    try:
        if ext == ".pdf":
            extracted, diagram_count = await extractor.extract_playbook_from_pdf(
                pdf_bytes=raw,
                filename=filename,
                title=title,
                category=category,
                focus_notes=focus_notes,
            )
            source_type = "pdf"
        else:
            extracted, diagram_count = await extractor.extract_playbook_from_docx(
                docx_bytes=raw,
                filename=filename,
                title=title,
                category=category,
                focus_notes=focus_notes,
            )
            source_type = "docx"
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Playbook document extraction failed: {exc}") from exc

    entry = PlaybookEntry(
        title=(title.strip() or extracted.suggested_title or Path(filename).stem),
        category=category.strip() or "Offense",
        source_type=source_type,
        source_label=filename,
        summary=extracted.summary,
        key_principles_json=extracted.key_principles,
        a_grade_indicators_json=extracted.a_grade_indicators,
        red_flag_breakdowns_json=extracted.red_flag_breakdowns,
        grading_rules=extracted.grading_rules,
        diagram_count=diagram_count,
        active=True,
    )
    db.add(entry)
    db.commit()
    db.refresh(entry)
    return entry


@router.post("/upload-doc/jobs", status_code=202)
async def start_upload_playbook_doc_job(
    file: UploadFile = File(...),
    title: str = Form(default=""),
    category: str = Form(default="Offense"),
    focus_notes: str = Form(default=""),
):
    """Start PDF/Word (.docx) playbook extraction asynchronously so large playbooks never hit HTTP 504."""
    filename = Path(file.filename or "playbook").name
    ext = Path(filename).suffix.lower()
    if ext not in (".pdf", ".docx"):
        raise HTTPException(
            status_code=400,
            detail="Unsupported playbook file format. Please upload a .pdf or .docx Word document.",
        )

    raw = await file.read()
    if not raw:
        raise HTTPException(status_code=400, detail="Uploaded playbook file is empty.")

    async def _run():
        extractor = KnowledgeExtractor()
        if ext == ".pdf":
            extracted, diagram_count = await extractor.extract_playbook_from_pdf(
                pdf_bytes=raw,
                filename=filename,
                title=title,
                category=category,
                focus_notes=focus_notes,
            )
            source_type = "pdf"
        else:
            extracted, diagram_count = await extractor.extract_playbook_from_docx(
                docx_bytes=raw,
                filename=filename,
                title=title,
                category=category,
                focus_notes=focus_notes,
            )
            source_type = "docx"

        with SessionLocal() as db:
            entry = PlaybookEntry(
                title=(title.strip() or extracted.suggested_title or Path(filename).stem),
                category=category.strip() or "Offense",
                source_type=source_type,
                source_label=filename,
                summary=extracted.summary,
                key_principles_json=extracted.key_principles,
                a_grade_indicators_json=extracted.a_grade_indicators,
                red_flag_breakdowns_json=extracted.red_flag_breakdowns,
                grading_rules=extracted.grading_rules,
                diagram_count=diagram_count,
                active=True,
            )
            db.add(entry)
            db.commit()
            db.refresh(entry)
            return PlaybookEntryOut.model_validate(entry).model_dump(mode="json")

    return start_knowledge_job(_run, initial_message=f"Inspecting diagrams & wording in {filename}...")


@router.get("/jobs/{job_id}")
def get_playbook_job(job_id: str):
    job = get_knowledge_job(job_id)
    if not job:
        raise HTTPException(status_code=404, detail="Playbook extraction job not found.")
    return job


@router.patch("/{entry_id}", response_model=PlaybookEntryOut)
def update_playbook_entry(entry_id: str, payload: PlaybookUpdate, db: Session = Depends(get_db)):
    entry = db.get(PlaybookEntry, entry_id)
    if not entry:
        raise HTTPException(status_code=404, detail="Playbook entry not found.")
    updates = payload.model_dump(exclude_unset=True)
    for field, val in updates.items():
        setattr(entry, field, val.strip() if isinstance(val, str) else val)
    db.commit()
    db.refresh(entry)
    return entry


@router.delete("/{entry_id}", status_code=204)
def delete_playbook_entry(entry_id: str, db: Session = Depends(get_db)):
    entry = db.get(PlaybookEntry, entry_id)
    if not entry:
        raise HTTPException(status_code=404, detail="Playbook entry not found.")
    db.delete(entry)
    db.commit()
