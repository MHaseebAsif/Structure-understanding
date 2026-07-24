"""Route package: load dotted *.routes.py modules and export their routers."""

import importlib.util
import sys
from pathlib import Path

from fastapi import APIRouter

_DIR = Path(__file__).resolve().parent


def _load_router(filename: str) -> APIRouter:
    path = _DIR / filename
    name = filename.replace(".", "_").removesuffix("_py")
    module_name = f"routes.{name}"
    spec = importlib.util.spec_from_file_location(module_name, path)
    if spec is None or spec.loader is None:
        raise ImportError(f"Cannot load router from {path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[module_name] = module
    spec.loader.exec_module(module)
    return module.router


auth_router = _load_router("auth.routes.py")
pipeline_router = _load_router("pipeline.routes.py")
voice_router = _load_router("voice.routes.py")
export_router = _load_router("export.routes.py")
lead_router = _load_router("lead.routes.py")
tenant_router = _load_router("tenant.routes.py")
crm_router = _load_router("crm.routes.py")

routers = (
    auth_router,
    pipeline_router,
    lead_router,
    tenant_router,
    voice_router,
    export_router,
    crm_router,
)

__all__ = [
    "routers",
    "auth_router",
    "pipeline_router",
    "lead_router",
    "tenant_router",
    "voice_router",
    "export_router",
    "crm_router",
]
