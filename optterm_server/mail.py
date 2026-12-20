"""Outgoing email. With EMAIL_LIVE=0 (the default) messages are written to DATA_DIR/outbox/ and nothing is sent."""
from __future__ import annotations

import logging
import smtplib
import ssl
import time
from email.message import EmailMessage
from email.utils import formatdate, make_msgid

from .config import Settings

log = logging.getLogger("optterm_server.mail")


def build(s: Settings, to: str, subject: str, body: str, reply_to: str | None = None) -> EmailMessage:
    m = EmailMessage()
    m["From"] = s.mail_from or "optterm <no-reply@localhost>"
    m["To"] = to
    m["Subject"] = subject
    m["Date"] = formatdate(localtime=False)
    m["Message-ID"] = make_msgid(domain="optterm")
    if reply_to:
        m["Reply-To"] = reply_to
    m.set_content(body)
    return m


def send(s: Settings, to: str, subject: str, body: str, reply_to: str | None = None) -> None:
    """Never raises: a mail failure must not change what the API answers (forgot-password relies on that)."""
    msg = build(s, to, subject, body, reply_to)
    try:
        if not s.email_live:
            s.outbox.mkdir(parents=True, exist_ok=True)
            path = s.outbox / f"{time.time_ns()}.eml"
            path.write_bytes(bytes(msg))
            log.info("email dry-run: wrote %s", path.name)
            return
        if not (s.smtp_host and s.mail_from):
            log.error("EMAIL_LIVE=1 but SMTP_HOST or MAIL_FROM is not set; email not sent")
            return
        ctx = ssl.create_default_context()
        if s.smtp_port == 465:
            server = smtplib.SMTP_SSL(s.smtp_host, s.smtp_port, timeout=20, context=ctx)
        else:
            server = smtplib.SMTP(s.smtp_host, s.smtp_port, timeout=20)
            server.starttls(context=ctx)
        with server:
            if s.smtp_user:
                server.login(s.smtp_user, s.smtp_password)
            server.send_message(msg)
        log.info("email sent: %s", subject)
    except Exception:  # noqa: BLE001 - logged, never shown to the caller
        log.exception("email failed: %s", subject)


def reset_email(s: Settings, username: str, link: str) -> tuple[str, str]:
    return ("Reset your optterm password",
            f"Hi {username},\n\nSomeone asked to reset the password for your optterm account. "
            f"If it was you, open this link within {s.reset_minutes} minutes:\n\n{link}\n\n"
            "If it wasn't you, ignore this email; your password stays the same.\n")
