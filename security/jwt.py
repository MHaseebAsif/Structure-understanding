from datetime import datetime, timedelta, timezone
from typing import Any

from jose import JWTError, jwt

from config.settings import get_settings

ALGORITHM = "HS256"
DEFAULT_TOKEN_TTL = timedelta(hours=24)


class TokenException(Exception):
    """Raised when a JWT is invalid or expired."""

    def __init__(self, message: str = "Invalid or expired token") -> None:
        self.message = message
        super().__init__(message)


def generate_token(
    user_id: int,
    tenant_id: int,
    *,
    expires_delta: timedelta | None = None,
    extra_claims: dict[str, Any] | None = None,
    stage: str = "full",
) -> str:
    expire = datetime.now(timezone.utc) + (expires_delta or DEFAULT_TOKEN_TTL)
    payload: dict[str, Any] = {
        "user_id": user_id,
        "tenant_id": tenant_id,
        "exp": expire,
        "stage": stage,
    }
    if extra_claims:
        payload.update(extra_claims)
    return jwt.encode(payload, get_settings().JWT_SECRET, algorithm=ALGORITHM)


def verify_token(token: str) -> dict[str, Any]:
    try:
        return jwt.decode(
            token,
            get_settings().JWT_SECRET,
            algorithms=[ALGORITHM],
        )
    except JWTError as exc:
        raise TokenException("Invalid or expired token") from exc
