"""Tests for YouTube Drill Learning and Team Playbook Knowledge Base (PDF, Word .docx diagrams, YouTube, Manual)."""

from __future__ import annotations

import io
import struct
import zlib
import docx
import pytest
from docx.shared import Inches
from fastapi.testclient import TestClient

from app.main import app
from app.services.knowledge_extractor import (
    build_youtube_part,
    extract_docx_text_and_diagrams,
    format_playbook_context,
    normalize_youtube_url,
)
from app.services.media_prep import VideoWindow
from app.services.swarm import BasketballFilmSwarm, RosterEntry


def _make_synthetic_court_png(width: int = 80, height: int = 60) -> bytes:
    """Create a valid non-trivial RGB PNG (> 512 bytes) simulating an embedded court diagram."""
    rows = []
    for y in range(height):
        # Filter byte 0 + varying RGB pixels so zlib output exceeds 512 bytes cleanly
        row = bytearray([0])
        for x in range(width):
            r = (x * 7 + y * 3) % 256
            g = (x * 11 + y * 5) % 256
            b = (x * 13 + y * 17) % 256
            row.extend((r, g, b))
        rows.append(bytes(row))
    raw_scanlines = b"".join(rows)

    def _chunk(tag: bytes, data: bytes) -> bytes:
        crc = zlib.crc32(tag + data) & 0xFFFFFFFF
        return struct.pack("!I", len(data)) + tag + data + struct.pack("!I", crc)

    ihdr = struct.pack("!IIBBBBB", width, height, 8, 2, 0, 0, 0)
    idat = zlib.compress(raw_scanlines, level=1)
    return (
        b"\x89PNG\r\n\x1a\n"
        + _chunk(b"IHDR", ihdr)
        + _chunk(b"IDAT", idat)
        + _chunk(b"IEND", b"")
    )


def _build_sample_playbook_docx() -> bytes:
    """Create a real .docx playbook containing headings, play wording, a table, and an embedded PNG court diagram."""
    document = docx.Document()
    document.add_heading("Northview Varsity Offensive Playbook", level=1)
    document.add_paragraph("Horns Chin: 4 and 5 flash to the elbows. 1 dribbles off 4 and hits 5 at the high post.")
    document.add_heading("Spacing & Reads Table", level=2)
    table = document.add_table(rows=2, cols=3)
    table.rows[0].cells[0].text = "Play Call"
    table.rows[0].cells[1].text = "Primary Action"
    table.rows[0].cells[2].text = "Red Flag"
    table.rows[1].cells[0].text = "Horns Twist"
    table.rows[1].cells[1].text = "Double drag into slip or pop"
    table.rows[1].cells[2].text = "Guards bunching on strong-side wing"

    png_bytes = _make_synthetic_court_png()
    assert len(png_bytes) > 512
    document.add_picture(io.BytesIO(png_bytes), width=Inches(3.0))

    buf = io.BytesIO()
    document.save(buf)
    return buf.getvalue()


def test_normalize_youtube_url_and_build_part():
    assert normalize_youtube_url("https://www.youtube.com/watch?v=dQw4w9WgXcQ&t=42s") == (
        "https://www.youtube.com/watch?v=dQw4w9WgXcQ"
    )
    assert normalize_youtube_url("https://youtu.be/abcDEF_12-9?si=xyz") == (
        "https://www.youtube.com/watch?v=abcDEF_12-9"
    )
    assert normalize_youtube_url("https://www.youtube.com/shorts/1234567890a") == (
        "https://www.youtube.com/watch?v=1234567890a"
    )
    with pytest.raises(ValueError):
        normalize_youtube_url("https://vimeo.com/123456")

    part = build_youtube_part("https://youtu.be/abcDEF_12-9", start_ts="01:15", end_ts="04:30")
    dumped = part.model_dump(exclude_none=True)
    assert dumped["file_data"]["file_uri"] == "https://www.youtube.com/watch?v=abcDEF_12-9"
    assert dumped["file_data"]["mime_type"] == "video/mp4"
    assert dumped["video_metadata"]["start_offset"] == "75s"
    assert dumped["video_metadata"]["end_offset"] == "270s"
    assert str(dumped["media_processing"]).upper().endswith("STATIC")

    full_part = build_youtube_part("https://youtu.be/abcDEF_12-9")
    full_dumped = full_part.model_dump(exclude_none=True)
    assert str(full_dumped["media_processing"]).upper().endswith("AGENTIC")


def test_extract_docx_text_tables_and_embedded_diagrams():
    docx_bytes = _build_sample_playbook_docx()
    text, diagrams = extract_docx_text_and_diagrams(docx_bytes)

    assert "Northview Varsity Offensive Playbook" in text
    assert "Horns Chin" in text
    assert "Horns Twist | Double drag into slip or pop" in text
    assert len(diagrams) == 1
    filename, mime, raw = diagrams[0]
    assert mime == "image/png"
    assert raw.startswith(b"\x89PNG")
    assert filename.endswith(".png")


def test_format_playbook_context_and_swarm_prompt_injection():
    entries = [
        {
            "title": "Pack Line Shell Rules",
            "category": "Defense",
            "active": True,
            "grading_rules": "Keep one foot inside the 16-foot pack line on all weak-side gap coverage.",
            "key_principles_json": ["Jump to the ball on every pass", "No baseline drives"],
            "red_flag_breakdowns_json": ["Hugging the shooter on the weak-side wing"],
        },
        {
            "title": "Archived Zone Press",
            "category": "Press Break",
            "active": False,
            "grading_rules": "Paused rule that should NOT appear in active prompt.",
            "key_principles_json": [],
            "red_flag_breakdowns_json": [],
        },
    ]

    ctx = format_playbook_context(entries)
    assert "Pack Line Shell Rules" in ctx
    assert "Jump to the ball on every pass" in ctx
    assert "Hugging the shooter on the weak-side wing" in ctx
    assert "Archived Zone Press" not in ctx

    swarm = BasketballFilmSwarm()
    win = VideoWindow(
        window_index=0,
        segment_id="seg-1",
        segment_name="4-on-4 Shell",
        segment_type="drill",
        start_sec=0.0,
        end_sec=120.0,
        court_zone="left_half",
        prompt="Grade gap help.",
    )
    roster_entry = RosterEntry(player_id="p1", full_name="Chase Miller", jersey="45")
    watcher_prompt = swarm._build_watcher_prompt(win, "practice", "ROSTER", [], playbook_context=ctx)
    seg_prompt = swarm._build_segment_grader_prompt(
        {"id": "seg-1", "drill_name": "4-on-4 Shell", "start_ts": "00:00", "end_ts": "02:00"},
        [],
        "practice",
        playbook_context=ctx,
    )
    scout_prompt = swarm._build_player_scout_prompt(
        roster_entry, "practice", [], [], None, None, playbook_context=ctx
    )
    hc_prompt = swarm._build_head_coach_prompt(
        "practice", "Tuesday Practice", [], [], None, [], playbook_context=ctx
    )

    for prompt in (watcher_prompt, seg_prompt, scout_prompt, hc_prompt):
        assert "Pack Line Shell Rules" in prompt
        assert "No baseline drives" in prompt


def test_drill_youtube_learning_and_playbook_endpoints(monkeypatch):
    # Force deterministic Demo Mode so tests never hit live external APIs
    monkeypatch.setattr("app.services.gemini_client.settings.gemini_api_key", "")

    created_drill_id: str | None = None
    created_playbook_ids: list[str] = []

    with TestClient(app) as client:
        try:
            # 1. Create a drill, learn from YouTube, apply enhanced prompt + append reference
            res = client.post(
                "/api/drills",
                json={
                    "name": "Test Closeout Progression",
                    "category": "Defense",
                    "segment_type": "drill",
                    "default_prompt": "Grade closeout effort and high hands.",
                    "default_court_zone": "left_half",
                },
            )
            assert res.status_code == 201
            drill = res.json()
            created_drill_id = drill["id"]
            assert drill["version"] == 1

            yt_res = client.post(
                "/api/drills/learn-youtube",
                json={
                    "drill_id": created_drill_id,
                    "youtube_url": "https://youtu.be/abcDEF_12-9",
                    "start_ts": "01:00",
                    "end_ts": "04:00",
                    "focus_notes": "Emphasize chopping feet and vocal callout.",
                },
            )
            assert yt_res.status_code == 200
            enhanced = yt_res.json()
            assert enhanced["suggested_drill_name"] == "Test Closeout Progression"
            assert len(enhanced["teaching_cues"]) >= 1
            assert "chop" in enhanced["enhanced_prompt"].lower()

            bad_yt = client.post(
                "/api/drills/learn-youtube",
                json={"youtube_url": "https://example.com/not-youtube"},
            )
            assert bad_yt.status_code == 400

            patch_res = client.patch(
                f"/api/drills/{created_drill_id}",
                json={
                    "default_prompt": enhanced["enhanced_prompt"],
                    "append_reference": {
                        "source_type": "youtube",
                        "title": "Closeout Clinic",
                        "url": "https://www.youtube.com/watch?v=abcDEF_12-9",
                        "timestamp_range": "01:00–04:00",
                    },
                },
            )
            assert patch_res.status_code == 200
            updated = patch_res.json()
            assert updated["version"] == 2
            assert len(updated["source_references_json"]) == 1
            assert updated["source_references_json"][0]["url"] == "https://www.youtube.com/watch?v=abcDEF_12-9"

            # 2. Playbook Word (.docx) upload with embedded PNG diagram
            docx_bytes = _build_sample_playbook_docx()
            docx_res = client.post(
                "/api/playbook/upload-doc",
                files={
                    "file": (
                        "northview_offense.docx",
                        docx_bytes,
                        "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                    )
                },
                data={"title": "Northview Horns Offense", "category": "Offense", "focus_notes": "Check elbow flashes"},
            )
            assert docx_res.status_code == 201
            docx_entry = docx_res.json()
            created_playbook_ids.append(docx_entry["id"])
            assert docx_entry["source_type"] == "docx"
            assert docx_entry["diagram_count"] == 1
            assert docx_entry["active"] is True

            # 3. Playbook PDF upload
            pdf_res = client.post(
                "/api/playbook/upload-doc",
                files={"file": ("packline_defense.pdf", b"%PDF-1.4\n%fake-pdf-content\n%%EOF", "application/pdf")},
                data={"title": "Pack Line PDF", "category": "Defense"},
            )
            assert pdf_res.status_code == 201
            pdf_entry = pdf_res.json()
            created_playbook_ids.append(pdf_entry["id"])
            assert pdf_entry["source_type"] == "pdf"

            # Unsupported extension rejected cleanly
            bad_doc = client.post(
                "/api/playbook/upload-doc",
                files={"file": ("notes.txt", b"hello", "text/plain")},
            )
            assert bad_doc.status_code == 400

            # 4. Playbook YouTube ingestion
            pb_yt = client.post(
                "/api/playbook/learn-youtube",
                json={
                    "youtube_url": "https://www.youtube.com/watch?v=dQw4w9WgXcQ",
                    "title": "Press Break Clinic",
                    "category": "Press Break",
                    "start_ts": "00:30",
                    "end_ts": "05:00",
                },
            )
            assert pb_yt.status_code == 201
            yt_entry = pb_yt.json()
            created_playbook_ids.append(yt_entry["id"])
            assert yt_entry["source_type"] == "youtube"
            assert yt_entry["source_label"] == "https://www.youtube.com/watch?v=dQw4w9WgXcQ"

            # 5. Playbook Manual creation + PATCH toggle active
            pb_manual = client.post(
                "/api/playbook/manual",
                json={
                    "title": "Non-Negotiable Effort Standards",
                    "category": "Philosophy",
                    "grading_rules": "Sprint back on every change of possession; zero walking.",
                    "key_principles": ["Sprint back below the free throw line first"],
                    "red_flag_breakdowns": ["Jogging after a missed shot"],
                },
            )
            assert pb_manual.status_code == 201
            manual_entry = pb_manual.json()
            created_playbook_ids.append(manual_entry["id"])

            toggle_res = client.patch(
                f"/api/playbook/{manual_entry['id']}",
                json={"active": False, "grading_rules": "Updated sprint rule."},
            )
            assert toggle_res.status_code == 200
            assert toggle_res.json()["active"] is False
            assert toggle_res.json()["grading_rules"] == "Updated sprint rule."

            list_res = client.get("/api/playbook")
            assert list_res.status_code == 200
            ids = {e["id"] for e in list_res.json()}
            assert set(created_playbook_ids).issubset(ids)
        finally:
            if created_drill_id:
                client.delete(f"/api/drills/{created_drill_id}")
            for pb_id in created_playbook_ids:
                client.delete(f"/api/playbook/{pb_id}")


def test_async_knowledge_jobs_prevent_gateway_timeouts(monkeypatch):
    """Verify non-blocking 202 job endpoints for Drill YouTube, Playbook YouTube, and Playbook Doc uploads."""
    import time

    monkeypatch.setattr("app.services.gemini_client.settings.gemini_api_key", "")
    created_playbook_ids: list[str] = []

    def _poll_until_done(client: TestClient, url: str) -> dict:
        for _ in range(40):
            res = client.get(url)
            assert res.status_code == 200
            body = res.json()
            if body["status"] in ("ready", "failed"):
                return body
            time.sleep(0.05)
        raise AssertionError(f"Job at {url} did not finish in time")

    with TestClient(app) as client:
        try:
            # 1. Drill YouTube async job
            start_drill = client.post(
                "/api/drills/learn-youtube/jobs",
                json={
                    "youtube_url": "https://youtu.be/abcDEF_12-9",
                    "drill_name": "Async Closeout Drill",
                    "start_ts": "00:30",
                    "end_ts": "03:00",
                },
            )
            assert start_drill.status_code == 202
            job_id = start_drill.json()["job_id"]
            done_drill = _poll_until_done(client, f"/api/drills/learn-youtube/jobs/{job_id}")
            assert done_drill["status"] == "ready"
            assert done_drill["result"]["suggested_drill_name"] == "Async Closeout Drill"

            # 2. Playbook YouTube async job
            start_pb_yt = client.post(
                "/api/playbook/learn-youtube/jobs",
                json={
                    "youtube_url": "https://www.youtube.com/watch?v=dQw4w9WgXcQ",
                    "title": "Async YouTube Offense",
                    "category": "Offense",
                },
            )
            assert start_pb_yt.status_code == 202
            done_pb_yt = _poll_until_done(client, f"/api/playbook/jobs/{start_pb_yt.json()['job_id']}")
            assert done_pb_yt["status"] == "ready"
            created_playbook_ids.append(done_pb_yt["result"]["id"])
            assert done_pb_yt["result"]["source_type"] == "youtube"

            # 3. Playbook .docx upload async job
            docx_bytes = _build_sample_playbook_docx()
            start_pb_doc = client.post(
                "/api/playbook/upload-doc/jobs",
                files={
                    "file": (
                        "async_playbook.docx",
                        docx_bytes,
                        "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                    )
                },
                data={"title": "Async Docx Playbook", "category": "Offense"},
            )
            assert start_pb_doc.status_code == 202
            done_pb_doc = _poll_until_done(client, f"/api/playbook/jobs/{start_pb_doc.json()['job_id']}")
            assert done_pb_doc["status"] == "ready"
            created_playbook_ids.append(done_pb_doc["result"]["id"])
            assert done_pb_doc["result"]["diagram_count"] == 1
        finally:
            for pb_id in created_playbook_ids:
                client.delete(f"/api/playbook/{pb_id}")
