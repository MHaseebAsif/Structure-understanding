import importlib.util
import sys
from pathlib import Path

from services.agents.graph import (
    PipelineState,
    build_pipeline_graph,
    invoke_pipeline_graph,
    route_after_qualification,
    run_agent_graph,
)

_DIR = Path(__file__).resolve().parent


def _load(filename: str, module_name: str):
    path = _DIR / filename
    spec = importlib.util.spec_from_file_location(module_name, path)
    if spec is None or spec.loader is None:
        raise ImportError(f"Cannot load agent module from {path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[module_name] = module
    spec.loader.exec_module(module)
    return module


_discovery = _load("discovery.agent.py", "services.agents.discovery_agent")
_enrichment = _load("enrichment.agent.py", "services.agents.enrichment_agent")
_relay = _load("relay.agent.py", "services.agents.relay_agent")
_qualification = _load(
    "qualification.agent.py", "services.agents.qualification_agent"
)
_personalization = _load(
    "personalization.agent.py", "services.agents.personalization_agent"
)
_outreach = _load("outreach.agent.py", "services.agents.outreach_agent")
_send_outreach = _load(
    "send_outreach.service.py", "services.agents.send_outreach_service"
)
_compass = _load("compass.agent.py", "services.agents.compass_agent")

discover_candidates = _discovery.discover_candidates
build_query_variations = _discovery.build_query_variations
enrich_candidates = _enrichment.enrich_candidates
detect_tech_signals = _enrichment.detect_tech_signals
max_observed_concurrency = _enrichment.max_observed_concurrency
find_contact_emails = _relay.find_contact_emails
extract_emails = _relay.extract_emails
qualify_leads = _qualification.qualify_leads
parse_score_response = _qualification.parse_score_response
personalize_leads = _personalization.personalize_leads
validate_opener = _personalization.validate_opener
template_opener = _personalization.template_opener
PersonalizationStats = _personalization.PersonalizationStats
generate_outreach_sequences = _outreach.generate_outreach_sequences
parse_sequence_response = _outreach.parse_sequence_response
template_sequence = _outreach.template_sequence
OutreachSendService = _send_outreach.OutreachSendService
SendResult = _send_outreach.SendResult
build_outreach_send_service = _send_outreach.build_outreach_send_service
CompassAgent = _compass.CompassAgent
build_compass_agent = _compass.build_compass_agent
narration_line = _compass.narration_line

__all__ = [
    "PipelineState",
    "build_pipeline_graph",
    "invoke_pipeline_graph",
    "route_after_qualification",
    "run_agent_graph",
    "discover_candidates",
    "build_query_variations",
    "enrich_candidates",
    "detect_tech_signals",
    "max_observed_concurrency",
    "find_contact_emails",
    "extract_emails",
    "qualify_leads",
    "parse_score_response",
    "personalize_leads",
    "validate_opener",
    "template_opener",
    "PersonalizationStats",
    "generate_outreach_sequences",
    "parse_sequence_response",
    "template_sequence",
    "OutreachSendService",
    "SendResult",
    "build_outreach_send_service",
    "CompassAgent",
    "build_compass_agent",
    "narration_line",
]
