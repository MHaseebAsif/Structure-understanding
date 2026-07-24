"""Load dotted *.repository.py modules and export repository classes."""

import importlib.util
import sys
from pathlib import Path

_DIR = Path(__file__).resolve().parent


def _load(filename: str, module_name: str):
    path = _DIR / filename
    spec = importlib.util.spec_from_file_location(module_name, path)
    if spec is None or spec.loader is None:
        raise ImportError(f"Cannot load repository from {path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[module_name] = module
    spec.loader.exec_module(module)
    return module


_load("base.repository.py", "repositories.base_repository")
_tenant = _load("tenant.repository.py", "repositories.tenant_repository")
_user = _load("user.repository.py", "repositories.user_repository")
_pipeline_run = _load("pipeline_run.repository.py", "repositories.pipeline_run_repository")
_agent_step_log = _load(
    "agent_step_log.repository.py", "repositories.agent_step_log_repository"
)
_lead = _load("lead.repository.py", "repositories.lead_repository")
_enrichment_cache = _load(
    "enrichment_cache.repository.py", "repositories.enrichment_cache_repository"
)
_compass_command = _load(
    "compass_command_log.repository.py",
    "repositories.compass_command_log_repository",
)
_crm_connection = _load(
    "crm_connection.repository.py",
    "repositories.crm_connection_repository",
)
_crm_contact = _load(
    "crm_contact.repository.py",
    "repositories.crm_contact_repository",
)
_otp = _load("otp.repository.py", "repositories.otp_repository")

BaseRepository = sys.modules["repositories.base_repository"].BaseRepository
TenantRepository = _tenant.TenantRepository
UserRepository = _user.UserRepository
PipelineRunRepository = _pipeline_run.PipelineRunRepository
AgentStepLogRepository = _agent_step_log.AgentStepLogRepository
LeadRepository = _lead.LeadRepository
EnrichmentCacheRepository = _enrichment_cache.EnrichmentCacheRepository
CompassCommandLogRepository = _compass_command.CompassCommandLogRepository
CrmConnectionRepository = _crm_connection.CrmConnectionRepository
CrmContactRepository = _crm_contact.CrmContactRepository
OtpRepository = _otp.OtpRepository

__all__ = [
    "BaseRepository",
    "TenantRepository",
    "UserRepository",
    "PipelineRunRepository",
    "AgentStepLogRepository",
    "LeadRepository",
    "EnrichmentCacheRepository",
    "CompassCommandLogRepository",
    "CrmConnectionRepository",
    "CrmContactRepository",
    "OtpRepository",
]
