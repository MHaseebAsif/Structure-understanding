import secrets
from datetime import timedelta

from config.settings import get_settings
from exceptions.custom_exception import (
    AppException,
    AuthenticationError,
    NotFoundError,
)
from repositories import TenantRepository, UserRepository
from security.jwt import TokenException, generate_token, verify_token
from security.password import hash_password, verify_password
from services.otp_service import OtpService

_PENDING_PURPOSES = {"signup", "login", "password_reset"}


class AuthService:
    def __init__(
        self,
        user_repo: UserRepository,
        tenant_repo: TenantRepository,
        otp_service: OtpService,
    ) -> None:
        self._user_repo = user_repo
        self._tenant_repo = tenant_repo
        self._otp_service = otp_service

    def _otp_ttl(self) -> timedelta:
        return timedelta(minutes=get_settings().OTP_TTL_MINUTES)

    async def _issue_pending(self, user_id: int, tenant_id: int, purpose: str) -> dict:
        await self._otp_service.issue(user_id, purpose)
        ttl = self._otp_ttl()
        token = generate_token(
            user_id=user_id,
            tenant_id=tenant_id,
            expires_delta=ttl,
            stage="otp_pending",
            extra_claims={"purpose": purpose},
        )
        return {
            "pending_token": token,
            "purpose": purpose,
            "expires_in_seconds": int(ttl.total_seconds()),
        }

    def _decode_pending(self, pending_token: str, expected_purpose: str | None = None) -> dict:
        try:
            payload = verify_token(pending_token)
        except TokenException as exc:
            raise AuthenticationError("Invalid or expired pending token") from exc

        if payload.get("stage") != "otp_pending":
            raise AuthenticationError("Invalid or expired pending token")

        purpose = payload.get("purpose")
        if purpose not in _PENDING_PURPOSES:
            raise AuthenticationError("Invalid or expired pending token")
        if expected_purpose is not None and purpose != expected_purpose:
            raise AuthenticationError("Invalid or expired pending token")

        return payload

    async def signup(self, name: str, email: str, password: str) -> dict:
        existing = await self._user_repo.find_by_email_global(email)
        if existing is not None:
            raise AppException(409, "Email already registered", code="CONFLICT")

        tenant = await self._tenant_repo.create(
            name=name,
            api_key=secrets.token_urlsafe(32),
        )
        user = await self._user_repo.create(
            tenant_id=tenant.id,
            email=email,
            hashed_password=hash_password(password),
        )
        return await self._issue_pending(user.id, tenant.id, "signup")

    async def login(self, email: str, password: str) -> dict:
        user = await self._user_repo.find_by_email_global(email)
        if user is None or not verify_password(password, user.hashed_password):
            raise AuthenticationError("Invalid email or password")

        return await self._issue_pending(user.id, user.tenant_id, "login")

    async def verify_otp(self, pending_token: str, code: str) -> dict:
        payload = self._decode_pending(pending_token)
        user_id = int(payload["user_id"])
        tenant_id = int(payload["tenant_id"])
        purpose = payload["purpose"]

        await self._otp_service.verify(user_id, purpose, code)

        if purpose == "signup":
            user = await self._user_repo.get_by_id(user_id)
            if user is not None and not user.is_verified:
                user.is_verified = True
                await user.save()

        token = generate_token(user_id=user_id, tenant_id=tenant_id, stage="full")
        return {"access_token": token, "token_type": "bearer"}

    async def resend_otp(self, pending_token: str) -> dict:
        payload = self._decode_pending(pending_token)
        user_id = int(payload["user_id"])
        purpose = payload["purpose"]

        # Lazy import avoids a services <-> middleware <-> helpers import cycle.
        from middleware.otp_rate_limit_middleware import get_otp_rate_limiter

        get_otp_rate_limiter().check_and_set_cooldown(user_id, purpose)

        return await self._issue_pending(
            user_id, int(payload["tenant_id"]), purpose
        )

    async def forgot_password(self, email: str) -> dict:
        user = await self._user_repo.find_by_email_global(email)
        if user is None:
            raise NotFoundError("No account found for this email")

        return await self._issue_pending(user.id, user.tenant_id, "password_reset")

    async def reset_password(
        self, pending_token: str, code: str, new_password: str
    ) -> None:
        payload = self._decode_pending(pending_token, expected_purpose="password_reset")
        user_id = int(payload["user_id"])

        await self._otp_service.verify(user_id, "password_reset", code)

        user = await self._user_repo.get_by_id(user_id)
        if user is None:
            raise NotFoundError("User not found")
        user.hashed_password = hash_password(new_password)
        await user.save()
