"""
Static voice-capability registry for Compass.

Voice-EXCLUDED (intentional — not a coverage gap):
  - POST /auth/signup
  - POST /auth/login
Spoken credentials via STT are a security risk; auth stays UI/API-only.

Also excluded from voice parity (infrastructure / Compass plumbing):
  - GET /health
  - GET /auth/me
  - POST /voice/intent
  - POST /voice/compass/command  (Step 24+)
  - GET /voice/compass/audio/{id} (Step 24+)
  - HubSpot OAuth / CRM connect routes under /crm/*
"""

from __future__ import annotations

from typing import Any, TypedDict


class CapabilityEntry(TypedDict):
    key: str
    description: str
    trigger_examples: list[str]
    required_fields: list[str]
    handler: str
    maps_to_route: str


CAPABILITIES: list[CapabilityEntry] = [
    {
        "key": "run_pipeline",
        "description": "Starts a new lead-gen pipeline run for a given ICP",
        "trigger_examples": [
            "find me leads",
            "search for companies",
            "run a new pipeline",
        ],
        "required_fields": ["industry", "location", "target_count"],
        "handler": "pipeline.service.PipelineService.create_pipeline",
        "maps_to_route": "POST /pipelines",
    },
    {
        "key": "check_pipeline_status",
        "description": "Checks the status and details of a pipeline run",
        "trigger_examples": [
            "how's my pipeline",
            "check pipeline status",
            "what's the status of my run",
        ],
        "required_fields": ["pipeline_id"],
        "handler": "pipeline.service.PipelineService.get_pipeline_detail",
        "maps_to_route": "GET /pipelines/{id}",
    },
    {
        "key": "list_recent_pipelines",
        "description": "Lists recent pipeline runs for the tenant",
        "trigger_examples": [
            "list my pipelines",
            "show recent runs",
            "what pipelines have I run",
        ],
        "required_fields": [],
        "handler": "pipeline.service.PipelineService.list_pipelines",
        "maps_to_route": "GET /pipelines",
    },
    {
        "key": "cancel_pipeline",
        "description": "Cancels an in-progress pipeline run",
        "trigger_examples": [
            "cancel my pipeline",
            "stop the current run",
            "abort pipeline",
        ],
        "required_fields": ["pipeline_id"],
        "handler": "pipeline.service.PipelineService.cancel_pipeline",
        "maps_to_route": "POST /pipelines/{id}/cancel",
    },
    {
        "key": "delete_pipeline",
        "description": (
            "Permanently deletes one pipeline run and its leads — always "
            "asks for confirmation before actually deleting anything"
        ),
        "trigger_examples": [
            "delete this pipeline",
            "remove pipeline 12",
            "get rid of that run",
        ],
        "required_fields": ["pipeline_id"],
        "handler": "pipeline.service.PipelineService.delete_pipelines",
        "maps_to_route": "N/A — voice-only, no direct REST equivalent",
    },
    {
        "key": "delete_all_pipelines",
        "description": (
            "Permanently deletes every pipeline run and lead for the tenant "
            "— always asks for confirmation before actually deleting anything"
        ),
        "trigger_examples": [
            "delete all the pipelines",
            "remove all my pipeline runs",
            "clear out all pipelines",
            "delete everything",
        ],
        "required_fields": [],
        "handler": "pipeline.service.PipelineService.delete_pipelines",
        "maps_to_route": "N/A — voice-only, no direct REST equivalent",
    },
    {
        "key": "stream_pipeline_progress",
        "description": "Opens a live progress stream for a pipeline run",
        "trigger_examples": [
            "stream pipeline progress",
            "watch the run live",
            "follow pipeline updates",
        ],
        "required_fields": ["pipeline_id"],
        "handler": "pipeline.routes.stream_pipeline",
        "maps_to_route": "GET /pipelines/{id}/stream",
    },
    {
        "key": "read_top_leads",
        "description": "Reads top leads for a pipeline sorted by fit score",
        "trigger_examples": [
            "read my top leads",
            "who are the best leads",
            "list leads by score",
            "what are the names of those leads",
            "tell me about the leads",
            "who did we find",
            "what companies came back",
        ],
        "required_fields": ["pipeline_id"],
        "handler": "lead.service.LeadService.list_pipeline_leads",
        "maps_to_route": "GET /pipelines/{id}/leads",
    },
    {
        "key": "filter_leads_by_flag",
        "description": "Filters pipeline leads by green, yellow, or red flag",
        "trigger_examples": [
            "show green leads",
            "filter yellow leads",
            "only red flags",
        ],
        "required_fields": ["pipeline_id", "flag"],
        "handler": "lead.service.LeadService.list_pipeline_leads",
        "maps_to_route": "GET /pipelines/{id}/leads",
    },
    {
        "key": "get_lead_detail",
        "description": "Gets full detail for a single lead",
        "trigger_examples": [
            "tell me about this lead",
            "lead details",
            "open lead",
        ],
        "required_fields": ["lead_id"],
        "handler": "lead.service.LeadService.get_lead_detail",
        "maps_to_route": "GET /leads/{id}",
    },
    {
        "key": "reenrich_lead",
        "description": "Re-runs enrichment for a single lead",
        "trigger_examples": [
            "reenrich this lead",
            "refresh enrichment",
            "run atlas again on this company",
        ],
        "required_fields": ["lead_id"],
        "handler": "lead.service.LeadService.reenrich_lead",
        "maps_to_route": "POST /leads/{id}/reenrich",
    },
    {
        "key": "export_csv",
        "description": "Exports pipeline leads as a CSV file",
        "trigger_examples": [
            "export to csv",
            "download leads spreadsheet",
            "give me a csv",
        ],
        "required_fields": ["pipeline_id"],
        "handler": "export.service.ExportService.export_csv",
        "maps_to_route": "GET /pipelines/{id}/export/csv",
    },
    {
        "key": "export_to_crm",
        "description": "Pushes completed pipeline leads into the CRM",
        "trigger_examples": [
            "export to crm",
            "push leads to hubspot",
            "send leads to crm",
        ],
        "required_fields": ["pipeline_id"],
        "handler": "crm.service.CrmService.push_to_crm",
        "maps_to_route": "POST /pipelines/{id}/export/crm",
    },
    {
        "key": "send_outreach",
        "description": (
            "Sends Echo's drafted outreach emails to qualified leads from a "
            "pipeline via the operator's configured SMTP account — either "
            "all of them or a named subset"
        ),
        "trigger_examples": [
            "send them the outreach mail",
            "send the outreach emails",
            "mail the leads",
            "send outreach to the green leads",
            "go ahead and send it",
            "send it to Acme but not Beta",
        ],
        "required_fields": ["pipeline_id"],
        "handler": "send_outreach_service.OutreachSendService.send_touch_one",
        "maps_to_route": "N/A — voice-only, no direct REST equivalent",
    },
    {
        "key": "get_pipeline_cost",
        "description": "Reports LLM/token cost for a pipeline run",
        "trigger_examples": [
            "how much did this run cost",
            "pipeline cost",
            "token spend",
        ],
        "required_fields": ["pipeline_id"],
        "handler": "pipeline.service.PipelineService.get_cost",
        "maps_to_route": "GET /pipelines/{id}/cost",
    },
    {
        "key": "check_quota_status",
        "description": "Reports tenant pipeline quota usage against rate limits",
        "trigger_examples": [
            "how's my quota",
            "how many runs do I have left",
            "rate limit status",
        ],
        "required_fields": [],
        "handler": "tenant.service.TenantService.get_quota",
        "maps_to_route": "GET /tenant/quota",
    },
    {
        "key": "list_command_history",
        "description": "Lists recent Compass voice commands for this tenant",
        "trigger_examples": [
            "what did I ask before",
            "command history",
            "show past voice commands",
        ],
        "required_fields": [],
        "handler": "voice.service.VoiceService.list_commands",
        "maps_to_route": "GET /voice/commands",
    },
    {
        "key": "list_capabilities",
        "description": "Lists what Compass can do from the live capability registry",
        "trigger_examples": [
            "what can you do",
            "what can you do compass",
            "list your capabilities",
            "help",
        ],
        "required_fields": [],
        "handler": "capability_registry.service.CapabilityRegistryService.list_descriptions",
        "maps_to_route": "GET /voice/capabilities",
    },
    {
        "key": "get_all_progress",
        "description": (
            "Reports Compass's current assignments and progress across all "
            "agents (Scout, Atlas, Relay, Sage, Muse, Echo) and all pipelines"
        ),
        "trigger_examples": [
            "what's everyone working on",
            "give me a full progress report",
            "what has compass assigned",
            "what's the progress of muse",
            "how's scout doing",
            "is atlas done yet",
            "status of echo",
        ],
        "required_fields": [],
        "handler": "voice.service.VoiceService.get_progress",
        "maps_to_route": "GET /voice/compass/progress",
    },
]


# Routes the coverage test deliberately ignores (auth + Compass plumbing + health).
VOICE_EXCLUDED_ROUTES: frozenset[str] = frozenset(
    {
        "GET /health",
        "POST /auth/signup",
        "POST /auth/login",
        "POST /auth/verify-otp",
        "POST /auth/resend-otp",
        "POST /auth/forgot-password",
        "POST /auth/reset-password",
        "GET /auth/me",
        "POST /voice/intent",
        "POST /voice/compass/command",
        "POST /voice/compass/speak",
        "GET /voice/compass/audio/{id}",
        "GET /voice/compass/pipeline/{id}/replay-audio/{id}",
        "GET /crm/hubspot/authorize",
        "GET /crm/hubspot/callback",
        "POST /crm/hubspot/webhook",
        "GET /crm/status",
        "POST /crm/disconnect",
        "GET /crm/contacts",
    }
)


def get_capability(key: str) -> CapabilityEntry | None:
    for entry in CAPABILITIES:
        if entry["key"] == key:
            return entry
    return None


def capability_route_keys() -> set[str]:
    """Normalized METHOD + path patterns covered by the registry."""
    covered: set[str] = set()
    for entry in CAPABILITIES:
        covered.add(_normalize_maps_to(entry["maps_to_route"]))
    return covered


def _normalize_maps_to(maps_to: str) -> str:
    method, _, path = maps_to.partition(" ")
    return f"{method.upper()} {_normalize_path(path.strip())}"


def _normalize_path(path: str) -> str:
    parts: list[str] = []
    for segment in path.split("/"):
        if not segment:
            continue
        if segment.startswith("{") and segment.endswith("}"):
            parts.append("{id}")
        else:
            parts.append(segment)
    return "/" + "/".join(parts)


def normalize_fastapi_route(method: str, path: str) -> str:
    return f"{method.upper()} {_normalize_path(path)}"


def public_capability_summaries(
    capabilities: list[CapabilityEntry] | None = None,
) -> list[dict[str, Any]]:
    """Descriptions + trigger examples for spoken / API answers (live registry)."""
    source = capabilities if capabilities is not None else CAPABILITIES
    return [
        {
            "key": c["key"],
            "description": c["description"],
            "trigger_examples": list(c["trigger_examples"]),
        }
        for c in source
    ]
