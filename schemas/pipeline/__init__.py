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


_req = _load("pipeline.dto.py", "schemas.pipeline.pipeline_dto")
_resp = _load("pipeline_response.dto.py", "schemas.pipeline.pipeline_response_dto")

PipelineCreateRequest = _req.PipelineCreateRequest
PipelineResponse = _resp.PipelineResponse
PipelineDetailResponse = _resp.PipelineDetailResponse
AgentStepLogSummary = _resp.AgentStepLogSummary
LeadSummary = _resp.LeadSummary

__all__ = [
    "PipelineCreateRequest",
    "PipelineResponse",
    "PipelineDetailResponse",
    "AgentStepLogSummary",
    "LeadSummary",
]
