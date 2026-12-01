"""Roster Visual Key generator — composes active player reference photos into 1 labeled contact-sheet PNG (~258 tokens)."""

from __future__ import annotations

import io
import math
from pathlib import Path
from typing import Iterable

from PIL import Image, ImageDraw, ImageOps

from app.config import settings


def save_player_photo(player_id: str, raw_bytes: bytes) -> Path:
    """Validate, orient, resize (max 480px), and store a player reference photo as JPEG."""
    img = Image.open(io.BytesIO(raw_bytes))
    img = ImageOps.exif_transpose(img).convert("RGB")
    img.thumbnail((480, 480))

    dest_dir = settings.storage_path / "roster_photos"
    dest_dir.mkdir(parents=True, exist_ok=True)
    dest = dest_dir / f"{player_id}.jpg"
    img.save(dest, format="JPEG", quality=86, optimize=True)
    return dest


def compose_roster_visual_key(
    players: Iterable[dict],
    session_type: str = "game",
    our_jersey_color: str = "",
) -> bytes | None:
    """Compose active players with reference photos into 1 compact labeled contact-sheet PNG.

    Each card shows the player's portrait + bold '#Jersey Name' + visual cues so Gemini 3.8 Flash
    can visually match faces, hair, sleeves, height, and shoes across sideline Hudl clips for ~258 tokens.
    Returns None if no players have photos on disk.
    """
    entries: list[tuple[dict, Path]] = []
    for p in players:
        raw_path = (p.get("photo_path") or "").strip()
        if not raw_path:
            continue
        path = Path(raw_path)
        if path.exists():
            entries.append((p, path))

    if not entries:
        return None

    cols = min(4, len(entries))
    rows = math.ceil(len(entries) / cols)
    card_w = 220
    card_h = 270
    photo_box = 188
    pad = 14
    header_h = 42

    canvas_w = cols * card_w + (cols + 1) * pad
    canvas_h = header_h + rows * card_h + (rows + 1) * pad

    canvas = Image.new("RGB", (canvas_w, canvas_h), (247, 245, 240))
    draw = ImageDraw.Draw(canvas)

    # Top banner
    draw.rectangle([(0, 0), (canvas_w, header_h)], fill=(20, 22, 26))
    banner = f"ROSTER VISUAL KEY — {session_type.upper()} JERSEYS"
    if our_jersey_color:
        banner += f"  |  OUR TEAM: {our_jersey_color.upper()}"
    draw.text((16, 14), banner, fill=(255, 255, 255))

    for idx, (player, img_path) in enumerate(entries):
        r, c = divmod(idx, cols)
        x0 = pad + c * (card_w + pad)
        y0 = header_h + pad + r * (card_h + pad)

        # Card surface
        draw.rectangle([(x0, y0), (x0 + card_w, y0 + card_h)], fill=(255, 255, 255), outline=(218, 214, 206), width=2)

        try:
            with Image.open(img_path) as im:
                thumb = ImageOps.fit(im.convert("RGB"), (photo_box, photo_box), method=Image.Resampling.LANCZOS)
            canvas.paste(thumb, (x0 + (card_w - photo_box) // 2, y0 + 10))
        except Exception:
            draw.rectangle([(x0 + 16, y0 + 10), (x0 + card_w - 16, y0 + 10 + photo_box)], fill=(230, 228, 222))

        jersey = str(player.get("jersey") or player.get("game_jersey") or "?").lstrip("#")
        name = str(player.get("full_name") or "Player")[:22]
        pos = str(player.get("position") or "").strip()
        notes = str(player.get("visual_notes") or "").strip()[:30]

        label_y = y0 + 10 + photo_box + 8
        title_line = f"#{jersey} {name}" + (f" ({pos})" if pos else "")
        draw.text((x0 + 12, label_y), title_line[:30], fill=(20, 22, 26))
        if notes:
            draw.text((x0 + 12, label_y + 18), notes, fill=(95, 92, 86))

    buf = io.BytesIO()
    canvas.save(buf, format="PNG", optimize=True)
    return buf.getvalue()
