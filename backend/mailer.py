"""Email sending via stdlib SMTP (env-configured).

If SMTP is not configured, messages are logged at WARNING level instead
of sent — acceptable for local development, never for production.
Set SMTP_HOST/SMTP_FROM to enable real delivery.
"""
import os
import smtplib
from email.message import EmailMessage

from flask import current_app


def send_email(to, subject, body):
    host = os.getenv("SMTP_HOST")
    sender = os.getenv("SMTP_FROM", "no-reply@nyumbaflow.local")
    if not host:
        current_app.logger.warning(
            "SMTP not configured; email to %s not sent. Subject: %s", to, subject
        )
        return False
    msg = EmailMessage()
    msg["From"] = sender
    msg["To"] = to
    msg["Subject"] = subject
    msg.set_content(body)
    port = int(os.getenv("SMTP_PORT", "587"))
    with smtplib.SMTP(host, port, timeout=10) as smtp:
        if os.getenv("SMTP_USER"):
            smtp.starttls()
            smtp.login(os.environ["SMTP_USER"], os.getenv("SMTP_PASSWORD", ""))
        smtp.send_message(msg)
    return True


def send_password_reset_email(user, raw_token):
    base = os.getenv("APP_BASE_URL", "http://localhost:5173").rstrip("/")
    link = f"{base}/reset-password?token={raw_token}"
    return send_email(
        user.email,
        "Reset your NyumbaFlow password",
        f"Hi {user.full_name},\n\n"
        "Use this link within 1 hour to reset your password:\n"
        f"{link}\n\n"
        "If you did not request this, ignore this email.\n",
    )
