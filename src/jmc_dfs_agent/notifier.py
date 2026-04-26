from __future__ import annotations

from email.message import EmailMessage
import os
import smtplib

from .config import NotificationConfig
from .models import AnalysisReport
from .reporting import build_subject, render_text_report


class NotificationError(RuntimeError):
    """Raised when notification delivery fails."""


def send_notification(report: AnalysisReport, notify: NotificationConfig) -> str:
    subject = build_subject(report, notify)
    body = render_text_report(report)

    if notify.mode == "stdout":
        print(subject)
        print(body)
        return "stdout"

    if notify.mode != "smtp":
        raise NotificationError(f"Unsupported notification mode: {notify.mode}")

    if not notify.smtp_host:
        raise NotificationError("smtp_host is required when notify.mode = 'smtp'")

    message = EmailMessage()
    message["Subject"] = subject
    message["From"] = notify.from_email
    message["To"] = report.owner_email
    message.set_content(body)

    password = None
    if notify.smtp_password_env:
        password = os.getenv(notify.smtp_password_env)

    try:
        with smtplib.SMTP(notify.smtp_host, notify.smtp_port, timeout=30) as server:
            if notify.smtp_username:
                server.login(notify.smtp_username, password or "")
            server.send_message(message)
    except (OSError, smtplib.SMTPException) as exc:
        raise NotificationError(f"SMTP delivery failed: {exc}") from exc
    return "smtp"
