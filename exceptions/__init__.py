import importlib.util
import sys
from pathlib import Path

_DIR = Path(__file__).resolve().parent


def _load(filename: str, module_name: str):
    path = _DIR / filename
    spec = importlib.util.spec_from_file_location(module_name, path)
    if spec is None or spec.loader is None:
        raise ImportError(f"Cannot load exception module from {path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[module_name] = module
    spec.loader.exec_module(module)
    return module


_custom = _load("custom.exception.py", "exceptions.custom_exception")
_handler = _load("error.handler.py", "exceptions.error_handler")

AppException = _custom.AppException
AuthenticationError = _custom.AuthenticationError
AuthorizationError = _custom.AuthorizationError
CrmNotConnectedError = _custom.CrmNotConnectedError
ValidationError = _custom.ValidationError
NotFoundError = _custom.NotFoundError
RateLimitError = _custom.RateLimitError
CostCeilingExceededError = _custom.CostCeilingExceededError
ExternalServiceError = _custom.ExternalServiceError
OtpExpiredError = _custom.OtpExpiredError
OtpInvalidError = _custom.OtpInvalidError
OtpMaxAttemptsError = _custom.OtpMaxAttemptsError
register_exception_handlers = _handler.register_exception_handlers

__all__ = [
    "AppException",
    "AuthenticationError",
    "AuthorizationError",
    "CrmNotConnectedError",
    "ValidationError",
    "NotFoundError",
    "RateLimitError",
    "CostCeilingExceededError",
    "ExternalServiceError",
    "OtpExpiredError",
    "OtpInvalidError",
    "OtpMaxAttemptsError",
    "register_exception_handlers",
]
