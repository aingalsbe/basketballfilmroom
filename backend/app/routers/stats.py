"""Official GameStats CSV and Google Sheets parsing/validation endpoints."""

from __future__ import annotations

from fastapi import APIRouter, File, HTTPException, UploadFile
from pydantic import BaseModel

from app.schemas import ParsedStatsLedger
from app.services.gamestats_parser import parse_gamestats_csv
from app.services.google_workspace import GoogleWorkspacePublisher

router = APIRouter(prefix="/api/stats", tags=["stats"])


class SheetImportRequest(BaseModel):
    sheet_url_or_id: str


@router.post("/parse-csv", response_model=ParsedStatsLedger)
async def parse_uploaded_csv(file: UploadFile = File(...)):
    raw = await file.read()
    text = raw.decode("utf-8-sig", errors="replace")
    return parse_gamestats_csv(text)


@router.post("/parse-sheet", response_model=ParsedStatsLedger)
def parse_google_sheet(payload: SheetImportRequest):
    publisher = GoogleWorkspacePublisher()
    try:
        csv_text = publisher.fetch_google_sheet_as_csv(payload.sheet_url_or_id)
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return parse_gamestats_csv(csv_text)
