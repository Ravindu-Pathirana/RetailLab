"""E-mail alerts: failed run, missing expected file, low data-quality score.

For local testing run smtp4dev or Papercut and point SMTP_HOST/SMTP_PORT at it.
"""

from __future__ import annotations

import smtplib
from email.message import EmailMessage

from brightmart.config import Settings


def send_alert(settings: Settings, subject: str, body: str) -> None:
    msg = EmailMessage()
    msg["From"] = settings.alert_from
    msg["To"] = settings.alert_to
    msg["Subject"] = f"[BrightMart pipeline] {subject}"
    msg.set_content(body)
    with smtplib.SMTP(settings.smtp_host, settings.smtp_port, timeout=30) as smtp:
        if settings.smtp_user:  # smtp4dev / Papercut need no login; a real server does
            smtp.starttls()
            smtp.login(settings.smtp_user, settings.smtp_password or "")
        smtp.send_message(msg)
