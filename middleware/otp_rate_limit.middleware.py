"""Redis cooldown for OTP resend requests, per user+purpose."""

from __future__ import annotations

import redis

from config.settings import get_settings
from exceptions.custom_exception import RateLimitError


def _client() -> redis.Redis:
    return redis.Redis.from_url(get_settings().REDIS_URL, decode_responses=True)


def _cooldown_key(user_id: int, purpose: str) -> str:
    return f"user:{user_id}:otp:cooldown:{purpose}"


class OtpRateLimiter:
    """Prevents rapid-fire OTP resend requests for the same user+purpose."""

    def check_and_set_cooldown(self, user_id: int, purpose: str) -> None:
        settings = get_settings()
        cooldown_seconds = int(settings.OTP_RESEND_COOLDOWN_SECONDS)
        client = _client()
        try:
            key = _cooldown_key(user_id, purpose)
            if not client.set(key, "1", nx=True, ex=cooldown_seconds):
                raise RateLimitError(
                    f"Please wait before requesting another code "
                    f"({cooldown_seconds}s cooldown)"
                )
        finally:
            client.close()

    def reset(self, user_id: int, purpose: str) -> None:
        """Test helper — clear the cooldown for a user+purpose."""
        client = _client()
        try:
            client.delete(_cooldown_key(user_id, purpose))
        finally:
            client.close()


def get_otp_rate_limiter() -> OtpRateLimiter:
    return OtpRateLimiter()
