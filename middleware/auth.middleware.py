from typing import Annotated

from fastapi import Depends
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from exceptions.custom_exception import AuthenticationError
from helpers.deps_helper import get_user_repository
from models.user import User
from repositories import UserRepository
from security.jwt import TokenException, verify_token

_bearer = HTTPBearer(auto_error=False)


async def get_current_user(
    credentials: Annotated[
        HTTPAuthorizationCredentials | None, Depends(_bearer)
    ],
    user_repo: Annotated[UserRepository, Depends(get_user_repository)],
) -> User:
    if credentials is None or not credentials.credentials:
        raise AuthenticationError("Not authenticated")

    try:
        payload = verify_token(credentials.credentials)
    except TokenException as exc:
        raise AuthenticationError("Invalid or expired token") from exc

    user_id = payload.get("user_id")
    tenant_id = payload.get("tenant_id")
    if user_id is None or tenant_id is None:
        raise AuthenticationError("Invalid or expired token")

    # Pending OTP tokens (issued mid-signup/login/reset) must never reach
    # protected routes — only a fully verified session token may pass here.
    if payload.get("stage") != "full":
        raise AuthenticationError("OTP verification required")

    user = await user_repo.get_by_id(int(user_id))
    if user is None or user.tenant_id != int(tenant_id):
        raise AuthenticationError("Invalid or expired token")

    return user
