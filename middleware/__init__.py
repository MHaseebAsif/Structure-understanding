import importlib.util
import sys
from pathlib import Path

import helpers  # noqa: F401 — register deps.helper
import repositories  # noqa: F401

_DIR = Path(__file__).resolve().parent


def _load(filename: str, module_name: str):
    path = _DIR / filename
    spec = importlib.util.spec_from_file_location(module_name, path)
    if spec is None or spec.loader is None:
        raise ImportError(f"Cannot load middleware from {path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[module_name] = module
    spec.loader.exec_module(module)
    return module


_auth = _load("auth.middleware.py", "middleware.auth_middleware")
_tenant = _load("tenant.middleware.py", "middleware.tenant_middleware")
_rate = _load("rate_limit.middleware.py", "middleware.rate_limit_middleware")
_crm = _load("crm.middleware.py", "middleware.crm_middleware")
_otp_rate = _load(
    "otp_rate_limit.middleware.py", "middleware.otp_rate_limit_middleware"
)

get_current_user = _auth.get_current_user
get_current_tenant = _tenant.get_current_tenant
PipelineRateLimiter = _rate.PipelineRateLimiter
get_pipeline_rate_limiter = _rate.get_pipeline_rate_limiter
require_crm_connected = _crm.require_crm_connected
OtpRateLimiter = _otp_rate.OtpRateLimiter
get_otp_rate_limiter = _otp_rate.get_otp_rate_limiter

__all__ = [
    "get_current_user",
    "get_current_tenant",
    "PipelineRateLimiter",
    "get_pipeline_rate_limiter",
    "require_crm_connected",
    "OtpRateLimiter",
    "get_otp_rate_limiter",
]
