from common.backend_common.custom_exceptions import WorkflowError
from common.backend_common.flow_log import warn

import os
import smtplib
import ssl
from email.message import EmailMessage
from datetime import datetime

async def send_admin_alert_email(subject: str, text_body: str) -> None:
    """Send alert email to admin (best-effort caller)."""
    try:
        email = os.getenv("GMAIL_EMAIL")
        password = os.getenv("GMAIL_PASS")
        smtp_host = os.getenv("SMTP_HOST", "smtp.gmail.com")
        smtp_port = int(os.getenv("SMTP_PORT", "587"))
        admin_email = os.getenv("ADMIN_EMAIL")
    except Exception as e:
        raise WorkflowError(
            error_message=f"Email service not configured: {str(e)}",
            error_code="EMAIL_SERVICE_NOT_CONFIGURED",
            error=e,
        )

    if not email or not password or not admin_email:
        raise WorkflowError(
            error_message="Email service not configured",
            error_code="EMAIL_SERVICE_NOT_CONFIGURED",
            error=None,
        )

    try:
        msg = EmailMessage()
        msg["Subject"] = subject
        msg["From"] = email
        msg["To"] = admin_email
        timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        text_body = f"Timestamp: {timestamp}\n\n{text_body}"
        msg.set_content(text_body)
    except Exception as e:
        raise WorkflowError(
            error_message=f"Failed to construct admin alert email: {str(e)}",
            error_code="EMAIL_FAILED_TO_CONSTRUCT_ADMIN_ALERT",
            error=e,
        )

    try:
        context = ssl.create_default_context()
        with smtplib.SMTP(smtp_host, smtp_port, timeout=30) as smtp:
            smtp.starttls(context=context)
            smtp.login(email, password)
            smtp.send_message(msg)
    except smtplib.SMTPAuthenticationError as e:
        raise WorkflowError(
            error_message="Failed to send admin alert email. Email service authentication failed.",
            error_code="EMAIL_FAILED_TO_SEND_ADMIN_ALERT_AUTHENTICATION_FAILED",
            error=e,
        )
    except Exception as e:
        raise WorkflowError(
            error_message=f"Failed to send admin alert email. {str(e)}",
            error_code="EMAIL_FAILED_TO_SEND_ADMIN_ALERT",
            error=e,
        )


async def send_admin_alert_email_best_effort(subject: str, text_body: str) -> None:
    """Send admin alert email and log if it fails."""
    try:
        await send_admin_alert_email(subject, text_body)
    except Exception as e:
        warn("EMAIL", "Failed to send admin alert email", error=str(e), subject=subject)


async def send_email_to_recipient_best_effort(to_email: str, subject: str, text_body: str) -> None:
    """Send email to a user (or any address). Uses the same SMTP account as admin alerts."""
    try:
        from_addr = os.getenv("GMAIL_EMAIL")
        password = os.getenv("GMAIL_PASS")
        smtp_host = os.getenv("SMTP_HOST", "smtp.gmail.com")
        smtp_port = int(os.getenv("SMTP_PORT", "587"))
    except Exception as e:
        warn("EMAIL", "Email service not configured", error=str(e), subject=subject)
        return

    if not from_addr or not password or not to_email:
        warn("EMAIL", "Missing GMAIL_EMAIL, GMAIL_PASS, or recipient", subject=subject)
        return

    try:
        msg = EmailMessage()
        msg["Subject"] = subject
        msg["From"] = from_addr
        msg["To"] = to_email
        timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        msg.set_content(f"Timestamp: {timestamp}\n\n{text_body}")
    except Exception as e:
        warn("EMAIL", "Failed to construct user email", error=str(e), subject=subject)
        return

    try:
        context = ssl.create_default_context()
        with smtplib.SMTP(smtp_host, smtp_port, timeout=30) as smtp:
            smtp.starttls(context=context)
            smtp.login(from_addr, password)
            smtp.send_message(msg)
    except Exception as e:
        warn("EMAIL", "Failed to send user email", error=str(e), subject=subject, to=to_email)
