"""Load dotted voice DTO modules and export request/response models."""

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


_voice = _load("voice.dto.py", "schemas.voice.voice_dto")
_compass = _load("compass.dto.py", "schemas.voice.compass_dto")

VoiceIntentRequest = _voice.VoiceIntentRequest
VoiceIntentResponse = _voice.VoiceIntentResponse
SpeakRequest = _voice.SpeakRequest
CompassCommandRequest = _compass.CompassCommandRequest
CompassCommandResponse = _compass.CompassCommandResponse
CompassCommandLogItem = _compass.CompassCommandLogItem
CompassCommandListResponse = _compass.CompassCommandListResponse
CompassIntentDecision = _compass.CompassIntentDecision
AgentProgressItem = _compass.AgentProgressItem
PipelineProgressItem = _compass.PipelineProgressItem
CompassProgressResponse = _compass.CompassProgressResponse
OutreachSendDecision = _compass.OutreachSendDecision
YesNoDecision = _compass.YesNoDecision

__all__ = [
    "VoiceIntentRequest",
    "VoiceIntentResponse",
    "SpeakRequest",
    "CompassCommandRequest",
    "CompassCommandResponse",
    "CompassCommandLogItem",
    "CompassCommandListResponse",
    "CompassIntentDecision",
    "AgentProgressItem",
    "PipelineProgressItem",
    "CompassProgressResponse",
    "OutreachSendDecision",
    "YesNoDecision",
]
