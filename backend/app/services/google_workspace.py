"""Stage 5 Google Drive Folder Router & Native Google Docs Report Card Publisher.

Routes generated session folders cleanly into the user's Drive structure:
  - Games     -> Basketball / Game Film Reports / <YYYY-MM-DD - Game vs Opponent>
  - Practices -> Basketball / Practice Film Reports / <YYYY-MM-DD - Practice Title>

Inside each session folder, creates formatted native Google Docs:
  - 00 - Head Coach Team Summary
  - #<jersey> <PlayerName> - Report Card  (with a prominent editable "Coach's Notes" box)
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from app.config import settings

GOOGLE_SCOPES = [
    "https://www.googleapis.com/auth/drive.file",
    "https://www.googleapis.com/auth/drive.readonly",
    "https://www.googleapis.com/auth/documents",
    "https://www.googleapis.com/auth/spreadsheets.readonly",
    "https://www.googleapis.com/auth/gmail.send",
]


def resolve_session_folder_name(session_type: str, session_date: str, title: str, opponent: str) -> str:
    """Build a clean, chronologically sortable Drive folder name."""
    safe_date = (session_date or "Undated").strip()
    if session_type == "game" and opponent.strip():
        raw = f"{safe_date} - Game vs {opponent.strip()}"
    else:
        raw = f"{safe_date} - {title.strip() or session_type.title()}"
    return re.sub(r'[\\/:*?"<>|]+', "-", raw).strip()


def resolve_drive_destination(
    session_type: str,
    root_folder: str | None = None,
    game_folder: str | None = None,
    practice_folder: str | None = None,
) -> list[str]:
    """Return exact parent folder chain: ['Basketball', 'Game Film Reports'] or ['Basketball', 'Practice Film Reports']."""
    root = (root_folder or settings.google_drive_root_folder).strip() or "Basketball"
    sub = (
        (game_folder or settings.google_drive_game_reports_folder).strip()
        if session_type == "game"
        else (practice_folder or settings.google_drive_practice_reports_folder).strip()
    )
    return [root, sub]


def _normalize_metrics(raw: Any) -> list[tuple[str, str]]:
    if isinstance(raw, dict):
        return [(str(k), str(v)) for k, v in raw.items()]
    if isinstance(raw, list):
        out: list[tuple[str, str]] = []
        for item in raw:
            if isinstance(item, dict) and "label" in item:
                out.append((str(item["label"]), str(item.get("value", ""))))
        return out
    return []


def build_player_report_doc_requests(
    team_name: str,
    session_title: str,
    session_date: str,
    session_type: str,
    report: dict[str, Any],
    coach_notes: str = "",
) -> tuple[str, list[dict]]:
    """Build deterministic Google Docs API batchUpdate requests + plain-text mirror for a Player Report Card."""
    player_name = report.get("player_name", "Player")
    jersey = report.get("jersey_number", "?")
    grade = report.get("overall_grade", "N/A")
    headline = report.get("headline", "")
    next_focus = report.get("next_step_focus", "")

    lines: list[tuple[str, str]] = [
        (f"#{jersey} {player_name} — Player Report Card\n", "HEADING_1"),
        (f"{team_name}  |  {session_title} ({session_type.upper()})  |  {session_date}\n", "SUBTITLE"),
        (f"OVERALL GRADE: {grade}  —  {headline}\n", "HEADING_2"),
        ("COACH'S NOTES (Edit before sharing with player)\n", "HEADING_3"),
        (
            f"{coach_notes.strip() if coach_notes.strip() else '[ Coach: type your personal observations, encouragement, and next-practice goals here... ]'}\n",
            "COACH_BOX",
        ),
    ]

    stat_pairs_list = _normalize_metrics(report.get("stat_summary"))
    if stat_pairs_list:
        header = "OFFICIAL GAME STATS\n" if session_type == "game" else "PRACTICE REP SUMMARY\n"
        lines.append((header, "HEADING_3"))
        stat_pairs = [f"{k}: {v}" for k, v in stat_pairs_list]
        lines.append(("  |  ".join(stat_pairs) + "\n", "NORMAL_TEXT"))

    cat_grades = report.get("category_grades") or []
    if cat_grades:
        lines.append(("CATEGORY GRADES\n", "HEADING_3"))
        for cg in cat_grades:
            lines.append((f"• {cg.get('category', 'Category')}: {cg.get('grade', 'N/A')} — {cg.get('rationale', '')}\n", "NORMAL_TEXT"))

    strengths = report.get("strengths") or []
    lines.append(("FILM-BACKED STRENGTHS\n", "HEADING_3"))
    if strengths:
        for item in strengths:
            seg_tag = f" ({item.get('segment')})" if item.get("segment") else ""
            lines.append((f"• [{item.get('timestamp', '00:00')}]{seg_tag} {item.get('note', '')}\n", "NORMAL_TEXT"))
    else:
        lines.append(("• No highlighted positive reps verified on film.\n", "NORMAL_TEXT"))

    growth = report.get("growth_areas") or []
    lines.append(("PRIORITY GROWTH AREAS\n", "HEADING_3"))
    if growth:
        for item in growth:
            seg_tag = f" ({item.get('segment')})" if item.get("segment") else ""
            lines.append((f"• [{item.get('timestamp', '00:00')}]{seg_tag} {item.get('note', '')}\n", "NORMAL_TEXT"))
    else:
        lines.append(("• No major breakdowns flagged.\n", "NORMAL_TEXT"))

    if next_focus:
        lines.append(("NEXT-STEP FOCUS\n", "HEADING_3"))
        lines.append((f"{next_focus}\n", "NORMAL_TEXT"))

    return _compile_docs_requests(lines)


def build_team_summary_doc_requests(
    team_name: str,
    session_title: str,
    session_date: str,
    session_type: str,
    summary: dict[str, Any],
) -> tuple[str, list[dict]]:
    """Build Google Docs API batchUpdate requests + plain-text mirror for 00 - Head Coach Team Summary."""
    grade = summary.get("overall_team_grade", "N/A")
    exec_sum = summary.get("executive_summary", "")

    lines: list[tuple[str, str]] = [
        (f"Head Coach Team Summary — {session_title}\n", "HEADING_1"),
        (f"{team_name}  |  {session_type.upper()}  |  {session_date}\n", "SUBTITLE"),
        (f"OVERALL TEAM GRADE: {grade}\n", "HEADING_2"),
        (f"{exec_sum}\n", "NORMAL_TEXT"),
    ]

    stats = _normalize_metrics(summary.get("team_stats_breakdown"))
    if stats:
        lines.append(("TEAM STATS\n", "HEADING_2"))
        lines.append(("  |  ".join(f"{k}: {v}" for k, v in stats) + "\n", "NORMAL_TEXT"))

    strengths = summary.get("top_strengths") or []
    if strengths:
        lines.append(("TOP 3 TEAM STRENGTHS\n", "HEADING_2"))
        for s in strengths:
            lines.append((f"• [{s.get('timestamp', '00:00')}] {s.get('note', '')}\n", "NORMAL_TEXT"))

    weak_pts = summary.get("top_weak_points") or []
    if weak_pts:
        lines.append(("TOP 3 PRIORITY FIXES\n", "HEADING_2"))
        for w in weak_pts:
            lines.append((f"• [{w.get('timestamp', '00:00')}] {w.get('note', '')}\n", "NORMAL_TEXT"))

    segments = summary.get("segment_grades") or []
    if segments:
        lines.append(("SEGMENT / DRILL BREAKDOWN\n", "HEADING_2"))
        for seg in segments:
            sr = seg.get("success_rate_pct")
            rate = f" | Est. Success: {sr}%" if isinstance(sr, int) and sr >= 0 else ""
            lines.append(
                (f"{seg.get('drill_name', 'Segment')} ({seg.get('time_range', '')}) — Grade: {seg.get('team_grade', 'N/A')}{rate}\n", "HEADING_3")
            )
            lines.append((f"{seg.get('summary', '')}\n", "NORMAL_TEXT"))
            for wp in seg.get("weak_points") or []:
                lines.append((f"  - Fix [{wp.get('timestamp', '00:00')}]: {wp.get('note', '')}\n", "NORMAL_TEXT"))

    rollup = summary.get("roster_rollup") or []
    if rollup:
        lines.append(("ROSTER GRADE ROLLUP\n", "HEADING_2"))
        for r in rollup:
            lines.append(
                (f"• #{r.get('jersey_number', '?')} {r.get('player_name', '')} — [{r.get('overall_grade', 'N/A')}] {r.get('headline', '')}\n", "NORMAL_TEXT")
            )

    next_plan = summary.get("next_practice_plan") or []
    if next_plan:
        lines.append(("NEXT-PRACTICE PLAN\n", "HEADING_2"))
        for idx, item in enumerate(next_plan, start=1):
            lines.append((f"{idx}. {item}\n", "NORMAL_TEXT"))

    return _compile_docs_requests(lines)


class GoogleAuthExpiredError(RuntimeError):
    """Raised when the stored Google OAuth token is expired or revoked and must be reconnected."""


def _utf16_len(text: str) -> int:
    """Google Docs API indices count UTF-16 code units (non-BMP emojis count as 2, not 1)."""
    return len(text.encode("utf-16-le")) // 2


def _compile_docs_requests(lines: list[tuple[str, str]]) -> tuple[str, list[dict]]:
    """Compile styled segments into Google Docs API batchUpdate requests with shaded Coach's Notes callout."""
    normalized_lines: list[tuple[str, str]] = []
    for raw_text, style in lines:
        if not raw_text:
            continue
        # Google Docs normalizes CRLF/CR line endings to LF; normalize upfront so indices stay exact.
        clean_text = str(raw_text).replace("\r\n", "\n").replace("\r", "\n")
        if clean_text:
            normalized_lines.append((clean_text, style))

    full_text = "".join(text for text, _ in normalized_lines)
    if not full_text:
        return "", []

    requests: list[dict] = [{"insertText": {"location": {"index": 1}, "text": full_text}}]

    cursor = 1
    for text, style in normalized_lines:
        seg_len = _utf16_len(text)
        end_idx = cursor + seg_len
        style_end = max(cursor + 1, end_idx - 1) if (text.endswith("\n") and seg_len > 1) else end_idx
        if style in ("HEADING_1", "HEADING_2", "HEADING_3", "SUBTITLE"):
            requests.append(
                {
                    "updateParagraphStyle": {
                        "range": {"startIndex": cursor, "endIndex": style_end},
                        "paragraphStyle": {"namedStyleType": style},
                        "fields": "namedStyleType",
                    }
                }
            )
        elif style == "COACH_BOX":
            requests.append(
                {
                    "updateParagraphStyle": {
                        "range": {"startIndex": cursor, "endIndex": style_end},
                        "paragraphStyle": {
                            "shading": {"backgroundColor": {"color": {"rgbColor": {"red": 0.99, "green": 0.96, "blue": 0.91}}}},
                            "indentStart": {"magnitude": 14, "unit": "PT"},
                            "indentEnd": {"magnitude": 14, "unit": "PT"},
                            "borderLeft": {
                                "color": {"color": {"rgbColor": {"red": 0.85, "green": 0.42, "blue": 0.12}}},
                                "width": {"magnitude": 3, "unit": "PT"},
                                "padding": {"magnitude": 10, "unit": "PT"},
                                "dashStyle": "SOLID",
                            },
                        },
                        "fields": "shading,indentStart,indentEnd,borderLeft",
                    }
                }
            )
        cursor = end_idx

    return full_text, requests


class GoogleWorkspacePublisher:
    """Publishes Head Coach Summary + Player Report Cards as native Google Docs inside Basketball/<Game|Practice> Film Reports."""

    def __init__(self, token_file: str | None = None) -> None:
        self.token_path = Path(token_file or settings.google_token_file)

    def is_connected(self) -> bool:
        return self.token_path.exists()

    def _load_credentials(self):
        from google.auth.exceptions import RefreshError
        from google.auth.transport.requests import Request
        from google.oauth2.credentials import Credentials

        if not self.token_path.exists():
            return None
        try:
            creds = Credentials.from_authorized_user_file(str(self.token_path), GOOGLE_SCOPES)
        except Exception as exc:
            raise GoogleAuthExpiredError(
                f"Saved Google OAuth token could not be read ({exc}). Please reconnect Google Workspace in Settings."
            ) from exc

        if creds and creds.expired:
            if not creds.refresh_token:
                raise GoogleAuthExpiredError(
                    "Google OAuth access token expired and has no refresh token. Please reconnect Google Workspace in Settings."
                )
            try:
                creds.refresh(Request())
                from app.secure_files import write_secret_text

                write_secret_text(self.token_path, creds.to_json())
            except RefreshError as exc:
                raise GoogleAuthExpiredError(
                    "Google OAuth session expired or was revoked (invalid_grant). Please reconnect Google Workspace in Settings and try again."
                ) from exc
        return creds

    def _find_or_create_folder(self, drive_svc, name: str, parent_id: str | None = None) -> dict:
        safe_name = name.replace("\\", "\\\\").replace("'", "\\'")
        q = f"mimeType='application/vnd.google-apps.folder' and name='{safe_name}' and trashed=false"
        if parent_id:
            q += f" and '{parent_id}' in parents"
        resp = drive_svc.files().list(q=q, spaces="drive", fields="files(id, name, webViewLink)", pageSize=5).execute()
        files = resp.get("files", [])
        if files:
            return files[0]
        body: dict[str, Any] = {"name": name, "mimeType": "application/vnd.google-apps.folder"}
        if parent_id:
            body["parents"] = [parent_id]
        return drive_svc.files().create(body=body, fields="id, name, webViewLink").execute()

    def _create_google_doc(self, drive_svc, docs_svc, title: str, parent_id: str, requests: list[dict]) -> dict:
        doc_file = (
            drive_svc.files()
            .create(
                body={
                    "name": title,
                    "mimeType": "application/vnd.google-apps.document",
                    "parents": [parent_id],
                },
                fields="id, name, webViewLink",
            )
            .execute()
        )
        if requests:
            try:
                docs_svc.documents().batchUpdate(
                    documentId=doc_file["id"],
                    body={"requests": requests},
                ).execute()
            except Exception:
                # Best-effort cleanup so failed batchUpdate doesn't leave blank orphan Google Docs in Drive
                try:
                    drive_svc.files().delete(fileId=doc_file["id"]).execute()
                except Exception:
                    pass
                raise
        return doc_file

    def publish_session_packet(
        self,
        team_name: str,
        session_type: str,
        session_date: str,
        session_title: str,
        opponent: str,
        team_summary: dict[str, Any],
        player_cards: list[dict[str, Any]],
        root_folder: str | None = None,
        game_folder: str | None = None,
        practice_folder: str | None = None,
        local_export_dir: Path | None = None,
    ) -> dict[str, Any]:
        """Create the session folder under Basketball/<Game|Practice> Film Reports and populate Google Docs.

        If Google OAuth is not yet connected locally, cleanly writes formatted Markdown/text mirrors into
        local_export_dir matching the exact Drive folder layout and returns preview metadata.
        """
        parent_chain = resolve_drive_destination(session_type, root_folder, game_folder, practice_folder)
        session_folder_name = resolve_session_folder_name(session_type, session_date, session_title, opponent)
        summary_text, summary_reqs = build_team_summary_doc_requests(
            team_name=team_name,
            session_title=session_title,
            session_date=session_date,
            session_type=session_type,
            summary=team_summary,
        )

        # Always save a local readable mirror for audit/offline preview
        if local_export_dir:
            mirror_dir = local_export_dir / parent_chain[0] / parent_chain[1] / session_folder_name
            mirror_dir.mkdir(parents=True, exist_ok=True)
            (mirror_dir / "00 - Head Coach Team Summary.txt").write_text(summary_text, encoding="utf-8")

        creds = self._load_credentials()
        if creds is None:
            player_links = []
            for card in player_cards:
                rep = card["report_json"]
                p_text, _ = build_player_report_doc_requests(
                    team_name=team_name,
                    session_title=session_title,
                    session_date=session_date,
                    session_type=session_type,
                    report=rep,
                    coach_notes=card.get("coach_notes", ""),
                )
                doc_name = f"#{card['jersey_number'].zfill(2)} {card['player_name']} - Report Card"
                if local_export_dir:
                    (local_export_dir / parent_chain[0] / parent_chain[1] / session_folder_name / f"{doc_name}.txt").write_text(
                        p_text, encoding="utf-8"
                    )
                player_links.append(
                    {
                        "report_card_id": card["id"],
                        "player_name": card["player_name"],
                        "doc_name": doc_name,
                        "doc_id": "",
                        "doc_url": "",
                    }
                )
            return {
                "published_to_drive": False,
                "target_path": f"{parent_chain[0]}/{parent_chain[1]}/{session_folder_name}",
                "folder_id": "",
                "folder_url": "",
                "team_summary_doc_url": "",
                "player_docs": player_links,
                "message": (
                    f"Google OAuth not connected yet — saved formatted document mirrors locally under "
                    f"'{parent_chain[0]}/{parent_chain[1]}/{session_folder_name}'. Connect Google in Settings to create live Google Docs."
                ),
            }

        from googleapiclient.discovery import build

        drive_svc = build("drive", "v3", credentials=creds)
        docs_svc = build("docs", "v1", credentials=creds)

        # Navigate/create: Basketball -> (Game Film Reports | Practice Film Reports) -> <Session Folder>
        parent_id = None
        for folder_name in parent_chain:
            folder_obj = self._find_or_create_folder(drive_svc, folder_name, parent_id=parent_id)
            parent_id = folder_obj["id"]

        session_folder = self._find_or_create_folder(drive_svc, session_folder_name, parent_id=parent_id)
        summary_doc = self._create_google_doc(
            drive_svc, docs_svc, "00 - Head Coach Team Summary", session_folder["id"], summary_reqs
        )

        player_links = []
        for card in player_cards:
            rep = card["report_json"]
            _, p_reqs = build_player_report_doc_requests(
                team_name=team_name,
                session_title=session_title,
                session_date=session_date,
                session_type=session_type,
                report=rep,
                coach_notes=card.get("coach_notes", ""),
            )
            doc_name = f"#{card['jersey_number'].zfill(2)} {card['player_name']} - Report Card"
            p_doc = self._create_google_doc(drive_svc, docs_svc, doc_name, session_folder["id"], p_reqs)
            player_links.append(
                {
                    "report_card_id": card["id"],
                    "player_name": card["player_name"],
                    "doc_name": doc_name,
                    "doc_id": p_doc["id"],
                    "doc_url": p_doc.get("webViewLink", f"https://docs.google.com/document/d/{p_doc['id']}/edit"),
                }
            )

        return {
            "published_to_drive": True,
            "target_path": f"{parent_chain[0]}/{parent_chain[1]}/{session_folder_name}",
            "folder_id": session_folder["id"],
            "folder_url": session_folder.get("webViewLink", f"https://drive.google.com/drive/folders/{session_folder['id']}"),
            "team_summary_doc_url": summary_doc.get("webViewLink", f"https://docs.google.com/document/d/{summary_doc['id']}/edit"),
            "player_docs": player_links,
            "message": f"Published {len(player_links) + 1} Google Docs to {parent_chain[0]}/{parent_chain[1]}/{session_folder_name}.",
        }

    def fetch_google_sheet_as_csv(self, sheet_url_or_id: str) -> str:
        """Fetch a Google Sheet by URL or ID as CSV text via authenticated Drive export."""
        match = re.search(r"/spreadsheets/d/([a-zA-Z0-9-_]+)", sheet_url_or_id)
        file_id = match.group(1) if match else sheet_url_or_id.strip()
        creds = self._load_credentials()
        if creds is None:
            raise RuntimeError("Connect Google Workspace in Settings before importing directly from a Google Sheet URL.")
        from googleapiclient.discovery import build

        drive_svc = build("drive", "v3", credentials=creds)
        raw = drive_svc.files().export(fileId=file_id, mimeType="text/csv").execute()
        return raw.decode("utf-8") if isinstance(raw, bytes) else str(raw)

    def publish_opponent_scout_report(
        self,
        team_name: str,
        scout_title: str,
        game_date: str,
        hudl_url: str,
        report: dict[str, Any],
        root_folder: str | None = None,
        scout_folder: str | None = None,
        local_export_dir: Path | None = None,
    ) -> dict[str, Any]:
        """Publish an Opponent Scout Report to Basketball / Opponent Scout Reports / (or local text mirror)."""
        from app.services.opponent_scout import build_opponent_scout_doc_requests

        root = (root_folder or settings.google_drive_root_folder).strip() or "Basketball"
        sub = (scout_folder or settings.google_drive_opponent_scout_folder).strip() or "Opponent Scout Reports"
        safe_date = (game_date or "Undated").strip()
        doc_title = re.sub(r'[\\/:*?"<>|]+', "-", f"{safe_date} - Opponent Scout - {scout_title}").strip()

        full_text, doc_reqs = build_opponent_scout_doc_requests(
            team_name=team_name,
            title=scout_title,
            game_date=game_date,
            hudl_url=hudl_url,
            report=report,
        )

        if local_export_dir:
            mirror_dir = local_export_dir / root / sub
            mirror_dir.mkdir(parents=True, exist_ok=True)
            safe_stem = doc_title[:180].strip(" .") or "Opponent Scout Report"
            (mirror_dir / f"{safe_stem}.txt").write_text(full_text, encoding="utf-8")

        creds = self._load_credentials()
        if creds is None:
            return {
                "published_to_drive": False,
                "target_path": f"{root}/{sub}/{doc_title}",
                "folder_url": "",
                "doc_url": "",
                "message": (
                    f"Google OAuth not connected yet — saved formatted Opponent Scout mirror locally under "
                    f"'{root}/{sub}/{doc_title}.txt'. Connect Google in Settings to publish live Google Docs."
                ),
            }

        from googleapiclient.discovery import build

        drive_svc = build("drive", "v3", credentials=creds)
        docs_svc = build("docs", "v1", credentials=creds)

        root_obj = self._find_or_create_folder(drive_svc, root, parent_id=None)
        sub_obj = self._find_or_create_folder(drive_svc, sub, parent_id=root_obj["id"])
        doc_obj = self._create_google_doc(drive_svc, docs_svc, doc_title, sub_obj["id"], doc_reqs)

        return {
            "published_to_drive": True,
            "target_path": f"{root}/{sub}/{doc_title}",
            "folder_url": sub_obj.get("webViewLink", f"https://drive.google.com/drive/folders/{sub_obj['id']}"),
            "doc_url": doc_obj.get("webViewLink", f"https://docs.google.com/document/d/{doc_obj['id']}/edit"),
            "message": f"Published Opponent Scout Google Doc to {root}/{sub}/{doc_title}.",
        }

    def _upload_or_update_xlsx(self, drive_svc, local_path: Path, filename: str, parent_id: str) -> dict:
        """Upload an .xlsx workbook into parent_id, updating in-place if the exact filename already exists."""
        from googleapiclient.http import MediaFileUpload

        xlsx_mime = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
        safe_name = filename.replace("\\", "\\\\").replace("'", "\\'")
        q = f"name='{safe_name}' and '{parent_id}' in parents and trashed=false"
        existing = (
            drive_svc.files()
            .list(q=q, spaces="drive", fields="files(id, name, webViewLink)", pageSize=3)
            .execute()
            .get("files", [])
        )
        media = MediaFileUpload(str(local_path), mimetype=xlsx_mime, resumable=False)
        if existing:
            file_id = existing[0]["id"]
            return (
                drive_svc.files()
                .update(fileId=file_id, media_body=media, fields="id, name, webViewLink")
                .execute()
            )
        return (
            drive_svc.files()
            .create(
                body={"name": filename, "mimeType": xlsx_mime, "parents": [parent_id]},
                media_body=media,
                fields="id, name, webViewLink",
            )
            .execute()
        )

    def publish_live_game_xlsx_files(
        self,
        box_xlsx_path: Path,
        pbp_xlsx_path: Path,
        box_filename: str,
        pbp_filename: str,
        root_folder: str | None = None,
        stats_folder: str | None = None,
    ) -> dict[str, Any]:
        """Upload <Prefix>-Box-<Date>.xlsx and <Prefix>-PbP-<Date>.xlsx directly into Basketball / Game Statistics."""
        root = (root_folder or settings.google_drive_root_folder).strip() or "Basketball"
        sub = (stats_folder or settings.google_drive_game_stats_folder).strip() or "Game Statistics"

        creds = self._load_credentials()
        if creds is None:
            return {
                "published_to_drive": False,
                "target_path": f"{root}/{sub}",
                "folder_url": "",
                "box_file_url": "",
                "pbp_file_url": "",
                "message": (
                    f"Google OAuth not connected yet — saved '{box_filename}' and '{pbp_filename}' locally. "
                    f"Connect Google in Settings and click Upload to Drive to push them into {root}/{sub}."
                ),
            }

        from googleapiclient.discovery import build

        drive_svc = build("drive", "v3", credentials=creds)
        root_obj = self._find_or_create_folder(drive_svc, root, parent_id=None)
        sub_obj = self._find_or_create_folder(drive_svc, sub, parent_id=root_obj["id"])

        box_obj = self._upload_or_update_xlsx(drive_svc, box_xlsx_path, box_filename, sub_obj["id"])
        pbp_obj = self._upload_or_update_xlsx(drive_svc, pbp_xlsx_path, pbp_filename, sub_obj["id"])

        folder_url = sub_obj.get("webViewLink", f"https://drive.google.com/drive/folders/{sub_obj['id']}")
        box_url = box_obj.get("webViewLink", f"https://drive.google.com/file/d/{box_obj['id']}/view")
        pbp_url = pbp_obj.get("webViewLink", f"https://drive.google.com/file/d/{pbp_obj['id']}/view")

        return {
            "published_to_drive": True,
            "target_path": f"{root}/{sub}",
            "folder_url": folder_url,
            "box_file_url": box_url,
            "pbp_file_url": pbp_url,
            "message": f"Uploaded {box_filename} and {pbp_filename} to My Drive -> {root} -> {sub}.",
        }


def extract_google_api_error(exc: Exception) -> tuple[int, str]:
    """Map Google OAuth / Drive / Docs API exceptions into an actionable (http_status, detail_message)."""
    if isinstance(exc, GoogleAuthExpiredError):
        return 401, str(exc)

    status_code = getattr(getattr(exc, "resp", None), "status", None)
    raw_content = getattr(exc, "content", None)
    if status_code is not None:
        api_msg = ""
        if raw_content:
            try:
                decoded = raw_content.decode("utf-8", errors="ignore") if isinstance(raw_content, bytes) else str(raw_content)
                parsed = json.loads(decoded)
                err_obj = parsed.get("error") if isinstance(parsed, dict) else None
                if isinstance(err_obj, dict):
                    api_msg = str(err_obj.get("message") or "").strip()
                elif isinstance(err_obj, str):
                    api_msg = err_obj.strip()
            except Exception:
                api_msg = ""
        api_msg = api_msg or str(exc)
        if int(status_code) == 401:
            return 401, f"Google Workspace authorization failed ({api_msg}). Please reconnect Google in Settings."
        if int(status_code) == 403:
            return 502, (
                f"Google Drive/Docs API rejected the request (HTTP 403: {api_msg}). "
                "Verify Google Docs API & Google Drive API are enabled in your GCP project and reconnect Google in Settings if scopes changed."
            )
        return 502, f"Google Drive/Docs API error (HTTP {status_code}): {api_msg}"

    return 500, f"Google Doc publish failed ({type(exc).__name__}: {exc})"


