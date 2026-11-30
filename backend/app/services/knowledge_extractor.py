"""Coaching Knowledge Extractor: learns drill rubrics & team playbooks from YouTube videos, PDFs, and Word (.docx) documents with diagrams."""

from __future__ import annotations

import io
import re
import tempfile
import zipfile
from pathlib import Path

from app.config import settings
from app.schemas import DrillEnhancementOutput, PlaybookExtractionOutput, TeachingCue
from app.services.gemini_client import GeminiClient
from app.services.media_prep import parse_timestamp_to_seconds

YOUTUBE_PATTERNS = (
    re.compile(r"(?:https?://)?(?:www\.|m\.)?youtube\.com/watch\?.*v=([A-Za-z0-9_-]{11})"),
    re.compile(r"(?:https?://)?youtu\.be/([A-Za-z0-9_-]{11})"),
    re.compile(r"(?:https?://)?(?:www\.)?youtube\.com/shorts/([A-Za-z0-9_-]{11})"),
)

IMAGE_MIME_BY_EXT = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
    ".gif": "image/gif",
}


def normalize_youtube_url(url: str) -> str:
    """Validate and canonicalize a public YouTube URL."""
    cleaned = url.strip()
    for pat in YOUTUBE_PATTERNS:
        m = pat.search(cleaned)
        if m:
            return f"https://www.youtube.com/watch?v={m.group(1)}"
    raise ValueError(
        "Please provide a valid public YouTube URL (e.g., https://www.youtube.com/watch?v=... or https://youtu.be/...)."
    )


def build_youtube_part(youtube_url: str, start_ts: str = "", end_ts: str = ""):
    """Create a Gemini native YouTube file_data Part with optional start/end offset.

    Uses Agentic Video Understanding (`media_processing="AGENTIC"`) for full/long YouTube videos
    so Gemini navigates transcripts & key frames on demand (up to 88% fewer tokens & much faster),
    and `STATIC` mode when the coach specifies a short clipped interval (<= 5 min).
    """
    from google.genai import types

    canonical = normalize_youtube_url(youtube_url)
    meta_kwargs: dict = {}
    start_s: float | None = None
    end_s: float | None = None
    if start_ts.strip():
        start_s = parse_timestamp_to_seconds(start_ts)
        meta_kwargs["start_offset"] = f"{int(round(start_s))}s"
    if end_ts.strip():
        end_s = parse_timestamp_to_seconds(end_ts)
        meta_kwargs["end_offset"] = f"{int(round(end_s))}s"

    is_short_clip = start_s is not None and end_s is not None and 0 < (end_s - start_s) <= 300
    processing_mode = (
        types.MediaProcessing.STATIC if is_short_clip else types.MediaProcessing.AGENTIC
    )

    return types.Part(
        file_data=types.FileData(file_uri=canonical, mime_type="video/mp4"),
        video_metadata=types.VideoMetadata(**meta_kwargs) if meta_kwargs else None,
        media_processing=processing_mode,
    )


def extract_docx_text_and_diagrams(docx_bytes: bytes, max_images: int = 24) -> tuple[str, list[tuple[str, str, bytes]]]:
    """Extract structured wording (headings, paragraphs, tables) AND embedded court diagram images from a .docx file."""
    import docx

    doc = docx.Document(io.BytesIO(docx_bytes))
    blocks: list[str] = []

    for para in doc.paragraphs:
        txt = para.text.strip()
        if not txt:
            continue
        style_name = (para.style.name or "").lower() if para.style else ""
        if "heading" in style_name or "title" in style_name:
            blocks.append(f"\n## {txt}")
        else:
            blocks.append(txt)

    for t_idx, table in enumerate(doc.tables, start=1):
        table_lines = [f"\n[Table {t_idx}]"]
        for row in table.rows:
            cells = [c.text.strip().replace("\n", " ") for c in row.cells]
            if any(cells):
                table_lines.append(" | ".join(cells))
        if len(table_lines) > 1:
            blocks.append("\n".join(table_lines))

    # Extract embedded images (court diagrams, play frames, spacing graphics) from word/media/*
    diagrams: list[tuple[str, str, bytes]] = []
    total_img_bytes = 0
    max_total_bytes = 32 * 1024 * 1024

    with zipfile.ZipFile(io.BytesIO(docx_bytes)) as zf:
        media_names = sorted(n for n in zf.namelist() if n.startswith("word/media/"))
        for name in media_names:
            if len(diagrams) >= max_images:
                break
            ext = Path(name).suffix.lower()
            mime = IMAGE_MIME_BY_EXT.get(ext)
            if not mime:
                continue
            data = zf.read(name)
            if not data or len(data) < 512:
                continue
            if total_img_bytes + len(data) > max_total_bytes:
                break
            total_img_bytes += len(data)
            diagrams.append((Path(name).name, mime, data))

    return "\n".join(blocks).strip(), diagrams


def format_playbook_context(entries: list[dict]) -> str:
    """Render active Team Playbook entries into a concise system block injected into Swarm prompts."""
    active = [e for e in entries if e.get("active", True)]
    if not active:
        return ""

    lines = [
        "TEAM PLAYBOOK & COACHING SYSTEM RULES (Grade players specifically against THESE team principles & terminology):"
    ]
    for entry in active:
        title = entry.get("title", "Playbook Rule")
        cat = entry.get("category", "Philosophy")
        rules = (entry.get("grading_rules") or "").strip()
        principles = entry.get("key_principles_json") or []
        red_flags = entry.get("red_flag_breakdowns_json") or []

        lines.append(f"\n### [{cat}] {title}")
        if rules:
            lines.append(f"System Rules: {rules}")
        if principles:
            lines.append("Key Principles: " + "; ".join(str(p) for p in principles[:6]))
        if red_flags:
            lines.append("Penalize These Breakdowns: " + "; ".join(str(r) for r in red_flags[:5]))

    return "\n".join(lines).strip()


class KnowledgeExtractor:
    """Watches YouTube clinics and reads PDF/Word playbooks to generate coaching rubrics."""

    def __init__(self, gemini: GeminiClient | None = None) -> None:
        self.gemini = gemini or GeminiClient()

    async def learn_drill_from_youtube(
        self,
        youtube_url: str,
        drill_name: str = "",
        existing_prompt: str = "",
        start_ts: str = "",
        end_ts: str = "",
        focus_notes: str = "",
    ) -> DrillEnhancementOutput:
        canonical_url = normalize_youtube_url(youtube_url)

        if not self.gemini.is_live:
            base_name = drill_name.strip() or "Clinic-Enhanced Drill"
            merged = (
                f"{existing_prompt.strip()}\n\n"
                f"[Demo Mode — YouTube enhancement preview for {canonical_url}]: "
                f"Check footwork balance on the catch/closeout, early vocal communication before the pass, "
                f"and disciplined weak-side help positioning. {focus_notes.strip()}"
            ).strip()
            return DrillEnhancementOutput(
                suggested_drill_name=base_name,
                video_summary=f"Demo preview for {canonical_url}. Add GEMINI_API_KEY in .env to watch & listen to the live YouTube video.",
                teaching_cues=[
                    TeachingCue(
                        timestamp=start_ts or "01:15",
                        cue="Sprint two-thirds, chop feet one-third with high contest hand",
                        why_it_matters="Prevents fly-by blowbys while still challenging the catch-and-shoot.",
                    ),
                    TeachingCue(
                        timestamp="03:40",
                        cue="Communicate 'Ball / Gap / Help' early before the pass arrives",
                        why_it_matters="Synchronizes weak-side rotations and prevents late tagging.",
                    ),
                ],
                a_grade_indicators=[
                    "Arrives on balance with active high hands before shooter catches",
                    "Audible early defensive callouts heard throughout the rep",
                ],
                red_flag_breakdowns=[
                    "Flying past the shooter out of control or closing out with hands down",
                    "Standing upright ball-watching on the weak side instead of jumping to the ball",
                ],
                enhanced_prompt=merged,
            )

        yt_part = build_youtube_part(canonical_url, start_ts=start_ts, end_ts=end_ts)
        prompt = f"""
You are an expert high-school & college basketball coaching assistant watching and listening to a YouTube coaching video.

TASK:
Watch the on-court demonstrations / whiteboard diagrams AND listen carefully to everything the coach explains and critiques in the video.
Convert those exact coaching concepts into a sharp, observable, film-grading prompt for our basketball AI video analysis swarm.

TARGET DRILL NAME: {drill_name or "(Suggest a clear drill name from the video)"}
EXISTING DRILL PROMPT (preserve the coach's existing intent and terminology while seamlessly enhancing it with the video's teaching points):
{existing_prompt or "(None — creating a brand-new drill prompt from this video)"}

COACH'S EXTRA FOCUS NOTES:
{focus_notes or "Extract the core mechanics, reads, communication expectations, and common mistakes taught in the video."}

OUTPUT REQUIREMENTS (strict JSON matching DrillEnhancementOutput):
- suggested_drill_name: crisp drill name
- video_summary: 2-3 sentence summary of what the video teaches
- teaching_cues: 4-8 concrete observable cues with YouTube [MM:SS] timestamps
- a_grade_indicators: 3-5 clear visual/audio indicators of A-level execution
- red_flag_breakdowns: 3-5 specific mistakes that should lower a player's grade
- enhanced_prompt: a single, cohesive, ready-to-use grading prompt (1-2 tight paragraphs) that blends the existing prompt with the video's exact observable mechanics so our video-watching agents know precisely what to look for and grade on Hudl practice film.
""".strip()

        return await self.gemini.analyze_multimodal_parts(
            contents=[yt_part, prompt],
            response_schema=DrillEnhancementOutput,
            model=settings.gemini_flash_model,
            label="drill-learn-youtube",
            media_resolution="MEDIUM",
            thinking_level="LOW",
        )

    async def extract_playbook_from_youtube(
        self,
        youtube_url: str,
        title: str = "",
        category: str = "Philosophy",
        start_ts: str = "",
        end_ts: str = "",
        focus_notes: str = "",
    ) -> PlaybookExtractionOutput:
        canonical_url = normalize_youtube_url(youtube_url)
        if not self.gemini.is_live:
            return self._demo_playbook_output(
                title or "YouTube System Concepts",
                category,
                f"Demo extraction for {canonical_url}. Set GEMINI_API_KEY to analyze the live YouTube video.",
                focus_notes,
            )

        yt_part = build_youtube_part(canonical_url, start_ts=start_ts, end_ts=end_ts)
        prompt = self._build_playbook_prompt(
            title=title,
            category=category,
            source_desc=f"YouTube coaching video ({canonical_url})",
            focus_notes=focus_notes,
            extra_text="",
        )
        return await self.gemini.analyze_multimodal_parts(
            contents=[yt_part, prompt],
            response_schema=PlaybookExtractionOutput,
            model=settings.gemini_flash_model,
            label="playbook-youtube",
            media_resolution="MEDIUM",
            thinking_level="LOW",
        )

    async def extract_playbook_from_pdf(
        self,
        pdf_bytes: bytes,
        filename: str,
        title: str = "",
        category: str = "Philosophy",
        focus_notes: str = "",
    ) -> tuple[PlaybookExtractionOutput, int]:
        """Visually & textually inspect a PDF basketball playbook (including court diagrams & arrows)."""
        if not self.gemini.is_live:
            return (
                self._demo_playbook_output(
                    title or Path(filename).stem,
                    category,
                    f"Demo extraction for PDF '{filename}' ({round(len(pdf_bytes) / 1024, 1)} KB). Set GEMINI_API_KEY to inspect diagrams & pages live.",
                    focus_notes,
                ),
                0,
            )

        from google.genai import types

        prompt = self._build_playbook_prompt(
            title=title or Path(filename).stem,
            category=category,
            source_desc=f"PDF Basketball Playbook '{filename}' (inspect BOTH court diagrams/arrows/spacing spots AND all text wording)",
            focus_notes=focus_notes,
            extra_text="",
        )

        # Inline bytes up to 14 MB; larger PDFs upload cleanly via Gemini Files API
        if len(pdf_bytes) <= 14 * 1024 * 1024:
            pdf_part = types.Part.from_bytes(data=pdf_bytes, mime_type="application/pdf")
            out = await self.gemini.analyze_multimodal_parts(
                contents=[pdf_part, prompt],
                response_schema=PlaybookExtractionOutput,
                model=settings.gemini_pro_model,
                label=f"playbook-pdf:{filename}",
                media_resolution="HIGH",
                thinking_level=settings.gemini_grader_thinking,
            )
            return out, 1

        # Large PDF path via Files API
        with tempfile.NamedTemporaryFile(suffix=".pdf", delete=False) as tmp:
            tmp.write(pdf_bytes)
            tmp_path = Path(tmp.name)
        try:
            client = self.gemini._get_client()
            uploaded = client.files.upload(file=str(tmp_path), config={"mime_type": "application/pdf"})
            try:
                out = await self.gemini.analyze_multimodal_parts(
                    contents=[uploaded, prompt],
                    response_schema=PlaybookExtractionOutput,
                    model=settings.gemini_pro_model,
                    label=f"playbook-pdf-large:{filename}",
                    media_resolution="HIGH",
                    thinking_level=settings.gemini_grader_thinking,
                )
                return out, 1
            finally:
                await self.gemini.delete_remote_file(str(uploaded.name))
        finally:
            tmp_path.unlink(missing_ok=True)

    async def extract_playbook_from_docx(
        self,
        docx_bytes: bytes,
        filename: str,
        title: str = "",
        category: str = "Philosophy",
        focus_notes: str = "",
    ) -> tuple[PlaybookExtractionOutput, int]:
        """Extract all wording, tables, AND embedded court diagram images from a Word (.docx) playbook."""
        doc_text, diagrams = extract_docx_text_and_diagrams(docx_bytes)
        diagram_count = len(diagrams)

        if not self.gemini.is_live:
            return (
                self._demo_playbook_output(
                    title or Path(filename).stem,
                    category,
                    (
                        f"Demo extraction for Word playbook '{filename}' "
                        f"({len(doc_text)} chars of text, {diagram_count} embedded diagram image(s) extracted). "
                        "Set GEMINI_API_KEY to synthesize diagrams & wording live."
                    ),
                    focus_notes or doc_text[:240],
                ),
                diagram_count,
            )

        from google.genai import types

        parts: list = []
        for img_name, mime, img_bytes in diagrams:
            parts.append(types.Part.from_bytes(data=img_bytes, mime_type=mime))

        prompt = self._build_playbook_prompt(
            title=title or Path(filename).stem,
            category=category,
            source_desc=(
                f"Word (.docx) Basketball Playbook '{filename}' containing {diagram_count} embedded court diagram image(s) "
                "attached above plus the extracted wording below"
            ),
            focus_notes=focus_notes,
            extra_text=doc_text[:60000],
        )
        parts.append(prompt)

        out = await self.gemini.analyze_multimodal_parts(
            contents=parts,
            response_schema=PlaybookExtractionOutput,
            model=settings.gemini_pro_model,
            label=f"playbook-docx:{filename}",
            media_resolution="HIGH",
            thinking_level=settings.gemini_grader_thinking,
        )
        return out, diagram_count

    def _build_playbook_prompt(
        self,
        title: str,
        category: str,
        source_desc: str,
        focus_notes: str,
        extra_text: str,
    ) -> str:
        text_section = f"\nEXTRACTED PLAYBOOK TEXT / TABLES:\n{extra_text}\n" if extra_text else ""
        return f"""
You are an elite basketball X's and O's coaching assistant studying a team's playbook / coaching resource to teach our AI Film Room grading swarm how THIS specific team plays.

SOURCE: {source_desc}
CATEGORY: {category}
SUGGESTED TITLE: {title or "(Generate a clear playbook title)"}
COACH'S FOCUS NOTES: {focus_notes or "Capture all plays, spacing spots, screening angles, defensive rotations, terminology, and non-negotiable rules."}
{text_section}
INSTRUCTIONS:
1. Study BOTH any court diagrams/visuals (player numbers 1-5, screening arrows, cuts, spacing spots, defensive shell positions) AND all spoken/written terminology.
2. Preserve the coach's exact play names and terminology (e.g., "Horns", "Pack Line", "Blue", "Tag the roller", "Fill behind").
3. Translate the playbook into clear, observable rules that our video-watching & grading agents can evaluate on Hudl game and practice film.

Return strict JSON matching PlaybookExtractionOutput:
- suggested_title: concise name for this playbook module
- summary: 2-4 sentence overview of the system / plays covered
- key_principles: 5-10 crisp bullet rules & play reads (referencing exact play names & spacing)
- a_grade_indicators: 3-6 observable behaviors that earn A-level grades in this system
- red_flag_breakdowns: 3-6 specific spacing, timing, or rotation mistakes to penalize
- grading_rules: a tight, dense paragraph (120-250 words) written as direct instructions to our film-grading agents on how to evaluate players running this system.
""".strip()

    def _demo_playbook_output(
        self,
        title: str,
        category: str,
        summary: str,
        focus_notes: str,
    ) -> PlaybookExtractionOutput:
        return PlaybookExtractionOutput(
            suggested_title=title,
            summary=summary,
            key_principles=[
                "Maintain 15–18 ft perimeter spacing; cut or fill immediately after every pass.",
                "Set solid screen angles with hips square and hold until defender makes contact.",
                "Weak-side help keeps one foot in the paint and tags the roller on ball screens.",
            ],
            a_grade_indicators=[
                "Crisp play-call recognition and immediate alignment into spacing spots",
                "Purposeful cuts, screen-and-roll timing, and loud defensive help calls",
            ],
            red_flag_breakdowns=[
                "Bunching within 8 feet of the ball handler, killing driving lanes",
                "Slipping screens early without contact or missing weak-side help tags",
            ],
            grading_rules=(
                f"Evaluate {category} execution against {title}: reward spacing discipline, screening angles, "
                f"early defensive help rotations, and vocal terminology. {focus_notes}".strip()
            ),
        )
