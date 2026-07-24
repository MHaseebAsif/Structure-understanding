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


_lead = _load("lead.dto.py", "schemas.lead.lead_dto")

LeadDetailResponse = _lead.LeadDetailResponse
LeadListItem = _lead.LeadListItem

__all__ = ["LeadDetailResponse", "LeadListItem"]
