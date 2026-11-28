"""Roster management endpoints supporting separate game vs. practice jersey numbers + CSV import."""

from __future__ import annotations

from fastapi import APIRouter, Depends, File, HTTPException, UploadFile
from sqlalchemy.orm import Session

from app.db import get_db
from app.models import Player
from app.schemas import PlayerCreate, PlayerOut, PlayerUpdate
from app.services.gamestats_parser import parse_gamestats_csv

router = APIRouter(prefix="/api/roster", tags=["roster"])


@router.get("", response_model=list[PlayerOut])
def list_players(db: Session = Depends(get_db)):
    players = db.query(Player).order_by(Player.active.desc(), Player.full_name.asc()).all()
    # Sort numerically by game_jersey where possible
    def _sort_key(p: Player):
        try:
            return (0 if p.active else 1, int(p.game_jersey), p.full_name)
        except ValueError:
            return (0 if p.active else 1, 999, p.full_name)

    return sorted(players, key=_sort_key)


@router.post("", response_model=PlayerOut, status_code=201)
def create_player(payload: PlayerCreate, db: Session = Depends(get_db)):
    player = Player(
        full_name=payload.full_name.strip(),
        position=payload.position.strip(),
        grad_year=payload.grad_year.strip(),
        game_jersey=payload.game_jersey.lstrip("#").strip(),
        practice_jersey=payload.practice_jersey.lstrip("#").strip(),
        visual_notes=payload.visual_notes.strip(),
        player_email=payload.player_email.strip(),
        active=payload.active,
    )
    db.add(player)
    db.commit()
    db.refresh(player)
    return player


@router.patch("/{player_id}", response_model=PlayerOut)
def update_player(player_id: str, payload: PlayerUpdate, db: Session = Depends(get_db)):
    player = db.get(Player, player_id)
    if not player:
        raise HTTPException(status_code=404, detail="Player not found.")
    updates = payload.model_dump(exclude_unset=True)
    for field, val in updates.items():
        if field in ("game_jersey", "practice_jersey") and isinstance(val, str):
            val = val.lstrip("#").strip()
        elif isinstance(val, str):
            val = val.strip()
        setattr(player, field, val)
    db.commit()
    db.refresh(player)
    return player


@router.delete("/{player_id}", status_code=204)
def delete_player(player_id: str, db: Session = Depends(get_db)):
    player = db.get(Player, player_id)
    if not player:
        raise HTTPException(status_code=404, detail="Player not found.")
    db.delete(player)
    db.commit()


@router.post("/import-csv")
async def import_roster_from_csv(file: UploadFile = File(...), db: Session = Depends(get_db)):
    """One-click roster seeding from GameStats.csv (preserves existing practice jersey numbers)."""
    raw = await file.read()
    text = raw.decode("utf-8-sig", errors="replace")
    ledger = parse_gamestats_csv(text)
    if not ledger.roster_candidates or all(c["full_name"] == "Unknown" for c in ledger.roster_candidates):
        first_line = text.strip().splitlines()[0] if text.strip() else "(empty file)"
        raise HTTPException(
            status_code=400,
            detail=(
                f"Could not find PlayerName / PlayerNum columns in '{file.filename}'. "
                f"Detected header: {first_line[:180]}"
            ),
        )

    existing = {p.full_name.lower(): p for p in db.query(Player).all()}

    created = 0
    updated = 0
    for cand in ledger.roster_candidates:
        name = cand["full_name"].strip()
        g_num = cand["game_jersey"].lstrip("#").strip()
        if not name or name == "Unknown":
            continue
        if name.lower() in existing:
            p = existing[name.lower()]
            if p.game_jersey != g_num and g_num:
                p.game_jersey = g_num
                updated += 1
        else:
            db.add(
                Player(
                    full_name=name,
                    game_jersey=g_num,
                    practice_jersey="",
                    active=True,
                )
            )
            created += 1
    db.commit()
    return {
        "imported": created,
        "updated": updated,
        "total_candidates": len(ledger.roster_candidates),
    }
