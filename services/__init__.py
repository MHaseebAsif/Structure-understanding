"""Load dotted *.service.py modules and export service classes."""

import importlib.util
import sys
from pathlib import Path

import exceptions  # noqa: F401
import repositories  # noqa: F401

_DIR = Path(__file__).resolve().parent


def _load(filename: str, module_name: str):
    path = _DIR / filename
    spec = importlib.util.spec_from_file_location(module_name, path)
    if spec is None or spec.loader is None:
        raise ImportError(f"Cannot load service from {path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[module_name] = module
    spec.loader.exec_module(module)
    return module


_email = _load("email.service.py", "services.email_service")
_otp = _load("otp.service.py", "services.otp_service")
_auth = _load("auth.service.py", "services.auth_service")
_pipeline = _load("pipeline.service.py", "services.pipeline_service")
_search = _load("search.service.py", "services.search_service")
_voice = _load("voice.service.py", "services.voice_service")
_export = _load("export.service.py", "services.export_service")
_crm = _load("crm.service.py", "services.crm_service")
_hubspot_oauth = _load(
    "hubspot_oauth.service.py", "services.hubspot_oauth_service"
)
_lead = _load("lead.service.py", "services.lead_service")
_tenant = _load("tenant.service.py", "services.tenant_service")
_capability = _load(
    "capability_registry.service.py", "services.capability_registry_service"
)
_tts = _load("tts.service.py", "services.tts_service")
_deepgram_stt = _load("deepgram_stt.service.py", "services.deepgram_stt_service")

AuthService = _auth.AuthService
PipelineService = _pipeline.PipelineService
build_pipeline_service = _pipeline.build_pipeline_service
SearchService = _search.SearchService
SearchResult = _search.SearchResult
build_search_service = _search.build_search_service
SerperSearchProvider = _search.SerperSearchProvider
SerpAPISearchProvider = _search.SerpAPISearchProvider  # back-compat alias
VoiceService = _voice.VoiceService
build_voice_service = _voice.build_voice_service
ExportService = _export.ExportService
CrmService = _crm.CrmService
SandboxCrmProvider = _crm.SandboxCrmProvider
HubSpotCrmProvider = _crm.HubSpotCrmProvider
build_crm_provider = _crm.build_crm_provider
HubSpotOAuthService = _hubspot_oauth.HubSpotOAuthService
build_hubspot_oauth_service = _hubspot_oauth.build_hubspot_oauth_service
LeadService = _lead.LeadService
TenantService = _tenant.TenantService
CapabilityRegistryService = _capability.CapabilityRegistryService
CapabilityMatch = _capability.CapabilityMatch
build_capability_registry_service = _capability.build_capability_registry_service
TtsService = _tts.TtsService
build_tts_service = _tts.build_tts_service
DeepgramSttService = _deepgram_stt.DeepgramSttService
build_deepgram_stt_service = _deepgram_stt.build_deepgram_stt_service
parse_deepgram_transcript = _deepgram_stt.parse_transcript_message
EmailService = _email.EmailService
build_email_service = _email.build_email_service
OtpService = _otp.OtpService

# Compass agent depends on the services above — load after they are registered.
from services.agents import (  # noqa: E402
    CompassAgent,
    build_compass_agent,
    narration_line,
)

__all__ = [
    "AuthService",
    "PipelineService",
    "build_pipeline_service",
    "SearchService",
    "SearchResult",
    "build_search_service",
    "SerperSearchProvider",
    "SerpAPISearchProvider",
    "VoiceService",
    "build_voice_service",
    "ExportService",
    "CrmService",
    "SandboxCrmProvider",
    "HubSpotCrmProvider",
    "build_crm_provider",
    "HubSpotOAuthService",
    "build_hubspot_oauth_service",
    "LeadService",
    "TenantService",
    "CapabilityRegistryService",
    "CapabilityMatch",
    "build_capability_registry_service",
    "TtsService",
    "build_tts_service",
    "DeepgramSttService",
    "build_deepgram_stt_service",
    "parse_deepgram_transcript",
    "EmailService",
    "build_email_service",
    "OtpService",
    "CompassAgent",
    "build_compass_agent",
    "narration_line",
]
