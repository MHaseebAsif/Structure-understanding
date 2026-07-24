"""Celery task — send OTP / password-reset emails via SMTP."""

from tasks.celery_app import celery_app

_SUBJECTS = {
    "signup": "Verify your LeadForge account",
    "login": "Your LeadForge login code",
    "password_reset": "Reset your LeadForge password",
}


def _render(purpose: str, code: str) -> tuple[str, str]:
    subject = _SUBJECTS.get(purpose, "Your LeadForge verification code")
    body = (
        f"Your LeadForge verification code is: {code}\n\n"
        "This code expires shortly. If you didn't request this, you can "
        "safely ignore this email."
    )
    return subject, body


@celery_app.task(name="email.send_otp_email", bind=True, max_retries=2)
def send_otp_email(self, to: str, code: str, purpose: str) -> dict[str, str]:
    # Lazy import keeps Celery worker startup free of circular service deps.
    from services.email_service import build_email_service

    subject, body = _render(purpose, code)
    build_email_service().send(to, subject, body)
    return {"to": to, "purpose": purpose}
