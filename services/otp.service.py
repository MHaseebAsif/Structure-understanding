"""One-time codes for signup verification, login 2FA, and password reset."""

from __future__ import annotations

import secrets
from datetime import datetime, timedelta, timezone

from config.settings import get_settings
from exceptions.custom_exception import (
    NotFoundError,
    OtpExpiredError,
    OtpInvalidError,
    OtpMaxAttemptsError,
)
from repositories import OtpRepository, UserRepository
from security.password import hash_password, verify_password


def _generate_code() -> str:
    return "".join(str(secrets.randbelow(10)) for _ in range(6))


class OtpService:
    def __init__(
        self,
        otp_repo: OtpRepository,
        user_repo: UserRepository,
    ) -> None:
        self._otp_repo = otp_repo
        self._user_repo = user_repo

    async def issue(self, user_id: int, purpose: str) -> None:
        user = await self._user_repo.get_by_id(user_id)
        if user is None:
            raise NotFoundError("User not found")

        settings = get_settings()
        code = _generate_code()
        expires_at = datetime.now(timezone.utc) + timedelta(
            minutes=settings.OTP_TTL_MINUTES
        )
        await self._otp_repo.create(
            user_id=user_id,
            code_hash=hash_password(code),
            purpose=purpose,
            expires_at=expires_at,
        )

        # Lazy import avoids a hard Celery dependency for callers that don't need it.
        from tasks import send_otp_email

        send_otp_email.delay(user.email, code, purpose)

    async def verify(self, user_id: int, purpose: str, code: str) -> None:
        settings = get_settings()
        otp = await self._otp_repo.find_latest_active(user_id, purpose)
        if otp is None:
            raise OtpInvalidError("No active OTP for this request")

        expires_at = otp.expires_at
        if expires_at.tzinfo is None:
            expires_at = expires_at.replace(tzinfo=timezone.utc)
        if expires_at <= datetime.now(timezone.utc):
            raise OtpExpiredError()

        if otp.attempts >= settings.OTP_MAX_ATTEMPTS:
            raise OtpMaxAttemptsError()

        if not verify_password(code, otp.code_hash):
            await self._otp_repo.increment_attempts(otp)
            raise OtpInvalidError()

        await self._otp_repo.mark_consumed(otp)
