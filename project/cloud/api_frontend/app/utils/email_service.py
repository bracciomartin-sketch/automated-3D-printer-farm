# COMMON LIBS
from common.backend_common.custom_exceptions import WorkflowError
from config import PUBLIC_FRONTEND_WEBAPP_URL
# APP LIBS

# PIP LIBS
import os
import smtplib
import ssl
from email.message import EmailMessage
from fastapi import HTTPException



# ============================================================================
# BEGIN V1_2 REVIEWED 
# ============================================================================

# ============================================================================
# END V1_2 REVIEWED 
# ============================================================================

async def send_verification_email(to_email: str, verification_code: str):
    """Send verification email with code to user"""
    try:
        email = os.getenv("GMAIL_EMAIL")
        password = os.getenv("GMAIL_PASS")
        smtp_host = os.getenv("SMTP_HOST", "smtp.gmail.com")
        smtp_port = int(os.getenv("SMTP_PORT", "587"))
    except Exception as e:
        raise WorkflowError(error_message=f"Email service not configured: {str(e)}", 
                            error_code="EMAIL_SERVICE_NOT_CONFIGURED", 
                            error=e)
            
    if not email or not password:
        raise WorkflowError(error_message="Email service not configured", 
                            error_code="EMAIL_SERVICE_NOT_CONFIGURED", 
                            error=None)
    
    # Construct verification URL
    try:
        verification_url = f"{PUBLIC_FRONTEND_WEBAPP_URL}/auth/verify?email={to_email}"
        subject = "Email Verification Code"
        text_body = f"Your verification code is: {verification_code}\n\nPlease enter this code to verify your email address.\n\nYou can verify your email by clicking this link:\n{verification_url}\n\nOr visit the verification page directly and enter the code manually."
        msg = EmailMessage()
        msg["Subject"] = subject
        msg["From"] = email
        msg["To"] = to_email
        msg.set_content(text_body)
    except Exception as e:
        raise WorkflowError(error_message=f"Failed to construct verification URL: {str(e)}", 
                            error_code="EMAIL_FAILED_TO_CONSTRUCT_VERIFICATION_URL", 
                            error=e)
    
    try:
        context = ssl.create_default_context()
        with smtplib.SMTP(smtp_host, smtp_port, timeout=30) as smtp:
            smtp.starttls(context=context)
            smtp.login(email, password)
            smtp.send_message(msg)
    except smtplib.SMTPAuthenticationError as e:
        raise WorkflowError(error_message="Failed to send verification email. Email service authentication failed.", 
                            error_code="EMAIL_FAILED_TO_SEND_VERIFICATION_EMAIL_AUTHENTICATION_FAILED", 
                            error=e)
    except Exception as e:
        raise WorkflowError(error_message=f"Failed to send verification email. {str(e)}", 
                            error_code="EMAIL_FAILED_TO_SEND_VERIFICATION_EMAIL", 
                            error=e)

