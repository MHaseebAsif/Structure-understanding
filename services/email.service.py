"""SMTP transactional email — OTP codes and password-reset codes."""

from __future__ import annotations

import logging
import smtplib
from email.message import EmailMessage

from config.settings import get_settings
from exceptions.custom_exception import ExternalServiceError

logger = logging.getLogger("leadforge.email")


class EmailService:
    """Send plain-text email via SMTP; never log credentials."""

    def __init__(
        self,
        *,
        host: str,
        port: int,
        username: str,
        password: str,
        from_email: str,
        from_name: str = "",
        use_tls: bool = True,
        use_ssl: bool = False,
    ) -> None:
        self._host = host
        self._port = port
        self._username = username
        self._password = password
        self._from_email = from_email
        self._from_name = from_name
        self._use_tls = use_tls
        self._use_ssl = use_ssl

    def send(self, to: str, subject: str, body: str) -> None:
        if not self._host:
            raise ExternalServiceError("SMTP host is not configured")

        message = EmailMessage()
        from_header = (
            f"{self._from_name} <{self._from_email}>"
            if self._from_name
            else self._from_email
        )
        message["From"] = from_header
        message["To"] = to
        message["Subject"] = subject
        message.set_content(body)

        try:
            smtp_cls = smtplib.SMTP_SSL if self._use_ssl else smtplib.SMTP
            with smtp_cls(self._host, self._port, timeout=30) as server:
                if self._use_tls and not self._use_ssl:
                    server.starttls()
                if self._username:
                    server.login(self._username, self._password)
                server.send_message(message)
        except (smtplib.SMTPException, OSError) as exc:
            logger.warning("smtp send failed error=%s", type(exc).__name__)
            raise ExternalServiceError("Failed to send email") from exc

        logger.info("email sent to=%s subject=%s", to, subject)


def build_email_service() -> EmailService:
    settings = get_settings()
    return EmailService(
        host=settings.SMTP_HOST,
        port=settings.SMTP_PORT,
        username=settings.SMTP_USER,
        password=settings.SMTP_PASSWORD,
        from_email=settings.SMTP_FROM_EMAIL,
        from_name=settings.SMTP_FROM_NAME,
        use_tls=settings.SMTP_USE_TLS,
        use_ssl=settings.SMTP_USE_SSL,
    )
