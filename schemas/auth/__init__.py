"""Load dotted auth DTO modules and export request/response models."""

import importlib.util
import sys
from pathlib import Path

_DIR = Path(__file__).resolve().parent


def _load(filename: str, module_name: str):
    path = _DIR / filename
    spec = importlib.util.spec_from_file_location(module_name, path)
    if spec is None or spec.loader is None:
        raise ImportError(f"Cannot load schema from {path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[module_name] = module
    spec.loader.exec_module(module)
    return module


_auth = _load("auth.dto.py", "schemas.auth.auth_dto")
_token = _load("token.dto.py", "schemas.auth.token_dto")
_otp = _load("otp.dto.py", "schemas.auth.otp_dto")

SignupRequest = _auth.SignupRequest
LoginRequest = _auth.LoginRequest
TokenResponse = _token.TokenResponse
PendingAuthResponse = _otp.PendingAuthResponse
VerifyOtpRequest = _otp.VerifyOtpRequest
ResendOtpRequest = _otp.ResendOtpRequest
ForgotPasswordRequest = _otp.ForgotPasswordRequest
ResetPasswordRequest = _otp.ResetPasswordRequest

__all__ = [
    "SignupRequest",
    "LoginRequest",
    "TokenResponse",
    "PendingAuthResponse",
    "VerifyOtpRequest",
    "ResendOtpRequest",
    "ForgotPasswordRequest",
    "ResetPasswordRequest",
]
