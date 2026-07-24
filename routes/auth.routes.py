from typing import Annotated

from fastapi import APIRouter, Depends

from helpers import get_auth_service
from middleware import get_current_tenant, get_current_user
from models.tenant import Tenant
from models.user import User
from schemas.auth import (
    ForgotPasswordRequest,
    LoginRequest,
    PendingAuthResponse,
    ResendOtpRequest,
    ResetPasswordRequest,
    SignupRequest,
    TokenResponse,
    VerifyOtpRequest,
)
from services import AuthService

router = APIRouter(prefix="/auth", tags=["auth"])


@router.post("/signup", response_model=PendingAuthResponse)
async def signup(
    body: SignupRequest,
    auth_service: Annotated[AuthService, Depends(get_auth_service)],
) -> PendingAuthResponse:
    result = await auth_service.signup(
        name=body.name,
        email=body.email,
        password=body.password,
    )
    return PendingAuthResponse(**result)


@router.post("/login", response_model=PendingAuthResponse)
async def login(
    body: LoginRequest,
    auth_service: Annotated[AuthService, Depends(get_auth_service)],
) -> PendingAuthResponse:
    result = await auth_service.login(email=body.email, password=body.password)
    return PendingAuthResponse(**result)


@router.post("/verify-otp", response_model=TokenResponse)
async def verify_otp(
    body: VerifyOtpRequest,
    auth_service: Annotated[AuthService, Depends(get_auth_service)],
) -> TokenResponse:
    result = await auth_service.verify_otp(
        pending_token=body.pending_token, code=body.code
    )
    return TokenResponse(**result)


@router.post("/resend-otp", response_model=PendingAuthResponse)
async def resend_otp(
    body: ResendOtpRequest,
    auth_service: Annotated[AuthService, Depends(get_auth_service)],
) -> PendingAuthResponse:
    result = await auth_service.resend_otp(pending_token=body.pending_token)
    return PendingAuthResponse(**result)


@router.post("/forgot-password", response_model=PendingAuthResponse)
async def forgot_password(
    body: ForgotPasswordRequest,
    auth_service: Annotated[AuthService, Depends(get_auth_service)],
) -> PendingAuthResponse:
    result = await auth_service.forgot_password(email=body.email)
    return PendingAuthResponse(**result)


@router.post("/reset-password")
async def reset_password(
    body: ResetPasswordRequest,
    auth_service: Annotated[AuthService, Depends(get_auth_service)],
) -> dict:
    await auth_service.reset_password(
        pending_token=body.pending_token,
        code=body.code,
        new_password=body.new_password,
    )
    return {"message": "Password reset successful"}


@router.get("/me")
async def me(
    user: Annotated[User, Depends(get_current_user)],
    tenant: Annotated[Tenant, Depends(get_current_tenant)],
) -> dict:
    from services.hubspot_oauth_service import HubSpotOAuthService

    crm_connected = await HubSpotOAuthService().is_connected(tenant.id)
    return {
        "user_id": user.id,
        "email": user.email,
        "tenant_id": tenant.id,
        "tenant_name": tenant.name,
        "is_verified": user.is_verified,
        "crm_connected": crm_connected,
    }
