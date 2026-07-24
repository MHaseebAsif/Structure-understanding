from pydantic import BaseModel, EmailStr, Field


class PendingAuthResponse(BaseModel):
    pending_token: str
    purpose: str
    expires_in_seconds: int


class VerifyOtpRequest(BaseModel):
    pending_token: str
    code: str = Field(min_length=6, max_length=6)


class ResendOtpRequest(BaseModel):
    pending_token: str


class ForgotPasswordRequest(BaseModel):
    email: EmailStr


class ResetPasswordRequest(BaseModel):
    pending_token: str
    code: str = Field(min_length=6, max_length=6)
    new_password: str = Field(min_length=8, max_length=128)
