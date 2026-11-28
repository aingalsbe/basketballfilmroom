"""Coach Email Digest builder & dispatcher (Gmail API, Resend, SMTP, or Console/Preview)."""

from __future__ import annotations

import base64
import smtplib
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from typing import Any

import httpx

from app.config import settings


def build_coach_email_html(
    team_name: str,
    session_title: str,
    session_date: str,
    session_type: str,
    team_summary: dict[str, Any],
    drive_folder_url: str,
    summary_doc_url: str,
    target_path: str,
) -> tuple[str, str]:
    """Return (subject, html_body) for the Head Coach review notification email."""
    grade = team_summary.get("overall_team_grade", "N/A")
    subject = f"[{team_name}] {session_type.title()} Film Ready ({grade}) — {session_title} ({session_date})"

    rollup_rows = ""
    for row in team_summary.get("roster_rollup") or []:
        rollup_rows += (
            f"<tr>"
            f"<td style='padding:8px 12px;border-bottom:1px solid #e5e2dc;font-family:monospace;'>#{row.get('jersey_number','?')}</td>"
            f"<td style='padding:8px 12px;border-bottom:1px solid #e5e2dc;font-weight:600;'>{row.get('player_name','')}</td>"
            f"<td style='padding:8px 12px;border-bottom:1px solid #e5e2dc;font-weight:700;color:#c25216;'>{row.get('overall_grade','N/A')}</td>"
            f"<td style='padding:8px 12px;border-bottom:1px solid #e5e2dc;color:#4a515d;'>{row.get('headline','')}</td>"
            f"</tr>"
        )

    weak_items = "".join(
        f"<li style='margin-bottom:6px;'><strong>[{w.get('timestamp','00:00')}]</strong> {w.get('note','')}</li>"
        for w in (team_summary.get("top_weak_points") or [])
    )

    folder_cta = (
        f"<a href='{drive_folder_url}' style='display:inline-block;background:#c25216;color:#ffffff;padding:12px 20px;border-radius:6px;text-decoration:none;font-weight:600;margin-right:10px;'>Open Google Drive Report Folder</a>"
        if drive_folder_url
        else f"<span style='display:inline-block;background:#f3efe8;color:#574b3e;padding:10px 14px;border-radius:6px;font-size:13px;'>Drive Path: {target_path}</span>"
    )
    summary_cta = (
        f"<a href='{summary_doc_url}' style='display:inline-block;background:#1a2230;color:#ffffff;padding:12px 20px;border-radius:6px;text-decoration:none;font-weight:600;'>Open Head Coach Summary Doc</a>"
        if summary_doc_url
        else ""
    )

    html = f"""
    <div style="font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',sans-serif;max-width:680px;margin:0 auto;color:#18202c;background:#faf8f5;padding:28px;">
      <div style="background:#ffffff;border:1px solid #e6e1d9;border-radius:10px;padding:28px;">
        <p style="margin:0 0 6px;font-size:12px;letter-spacing:0.08em;text-transform:uppercase;color:#c25216;font-weight:700;">{team_name} Film Room</p>
        <h1 style="margin:0 0 8px;font-size:22px;">{session_title}</h1>
        <p style="margin:0 0 20px;color:#5a6475;font-size:14px;">{session_type.title()} Analysis &bull; {session_date} &bull; Overall Team Grade: <strong style="color:#c25216;font-size:16px;">{grade}</strong></p>
        <p style="line-height:1.6;margin:0 0 20px;">{team_summary.get('executive_summary', '')}</p>
        <div style="margin:20px 0 26px;">{folder_cta}{summary_cta}</div>
        <h2 style="font-size:15px;margin:0 0 10px;border-bottom:1px solid #ece8e0;padding-bottom:6px;">Priority Weak Points</h2>
        <ul style="padding-left:20px;margin:0 0 22px;color:#333c4a;font-size:14px;">{weak_items or '<li>See full summary doc for details.</li>'}</ul>
        <h2 style="font-size:15px;margin:0 0 10px;border-bottom:1px solid #ece8e0;padding-bottom:6px;">Player Grade Rollup</h2>
        <table style="width:100%;border-collapse:collapse;font-size:13px;margin-bottom:20px;">
          <thead>
            <tr style="background:#f6f3ee;text-align:left;">
              <th style="padding:8px 12px;">#</th>
              <th style="padding:8px 12px;">Player</th>
              <th style="padding:8px 12px;">Grade</th>
              <th style="padding:8px 12px;">Headline</th>
            </tr>
          </thead>
          <tbody>{rollup_rows}</tbody>
        </table>
        <p style="font-size:12px;color:#6d7685;margin:0;">Each player has an editable Google Doc inside <strong>{target_path}</strong> with a Coach's Notes callout ready for your personal feedback before distribution.</p>
      </div>
    </div>
    """.strip()
    return subject, html


def send_coach_email(
    to_email: str,
    subject: str,
    html_body: str,
    provider: str | None = None,
    gmail_credentials: Any = None,
) -> dict[str, Any]:
    """Send coach notification email via Gmail API, Resend, SMTP, or Console preview."""
    active_provider = (provider or settings.email_provider or "console").lower()

    if active_provider == "gmail" and gmail_credentials is not None:
        from googleapiclient.discovery import build

        msg = MIMEMultipart("alternative")
        msg["To"] = to_email
        msg["Subject"] = subject
        msg.attach(MIMEText(html_body, "html"))
        raw = base64.urlsafe_b64encode(msg.as_bytes()).decode("utf-8")
        gmail_svc = build("gmail", "v1", credentials=gmail_credentials)
        gmail_svc.users().messages().send(userId="me", body={"raw": raw}).execute()
        return {"sent": True, "provider": "gmail", "to": to_email, "subject": subject}

    if active_provider == "resend" and settings.resend_api_key:
        resp = httpx.post(
            "https://api.resend.com/emails",
            headers={"Authorization": f"Bearer {settings.resend_api_key}"},
            json={
                "from": settings.smtp_from,
                "to": [to_email],
                "subject": subject,
                "html": html_body,
            },
            timeout=15,
        )
        resp.raise_for_status()
        return {"sent": True, "provider": "resend", "to": to_email, "subject": subject}

    if active_provider == "smtp" and settings.smtp_host:
        msg = MIMEMultipart("alternative")
        msg["From"] = settings.smtp_from
        msg["To"] = to_email
        msg["Subject"] = subject
        msg.attach(MIMEText(html_body, "html"))
        with smtplib.SMTP(settings.smtp_host, settings.smtp_port, timeout=15) as server:
            server.starttls()
            if settings.smtp_user:
                server.login(settings.smtp_user, settings.smtp_password)
            server.sendmail(settings.smtp_from, [to_email], msg.as_string())
        return {"sent": True, "provider": "smtp", "to": to_email, "subject": subject}

    return {
        "sent": False,
        "provider": "console",
        "to": to_email,
        "subject": subject,
        "message": "Email preview generated (configure Gmail OAuth, SMTP, or Resend in Settings/.env to send live emails).",
        "html_preview": html_body,
    }
