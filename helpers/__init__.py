import importlib.util
import sys
from pathlib import Path

_DIR = Path(__file__).resolve().parent


def _load(filename: str, module_name: str):
    path = _DIR / filename
    spec = importlib.util.spec_from_file_location(module_name, path)
    if spec is None or spec.loader is None:
        raise ImportError(f"Cannot load helper from {path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[module_name] = module
    spec.loader.exec_module(module)
    return module


# Load leaf helpers before deps (deps → services may import these modules).
_csv = _load("csv.helper.py", "helpers.csv_helper")
_cost = _load("cost_tracker.helper.py", "helpers.cost_tracker_helper")
_llm = _load("llm.helper.py", "helpers.llm_helper")
_llm_cost = _load("llm_cost.helper.py", "helpers.llm_cost_helper")
_persona = _load("persona.helper.py", "helpers.persona_helper")
_sse = _load("sse.helper.py", "helpers.sse_helper")
_pipeline_replay = _load("pipeline_replay.helper.py", "helpers.pipeline_replay_helper")
_deps = _load("deps.helper.py", "helpers.deps_helper")

get_user_repository = _deps.get_user_repository
get_tenant_repository = _deps.get_tenant_repository
get_pipeline_run_repository = _deps.get_pipeline_run_repository
get_agent_step_log_repository = _deps.get_agent_step_log_repository
get_otp_repository = _deps.get_otp_repository
get_otp_service = _deps.get_otp_service
get_auth_service = _deps.get_auth_service
get_pipeline_service = _deps.get_pipeline_service
get_voice_service = _deps.get_voice_service
get_export_service = _deps.get_export_service
get_crm_service = _deps.get_crm_service
get_hubspot_oauth_service = _deps.get_hubspot_oauth_service
get_lead_service = _deps.get_lead_service
get_tenant_service = _deps.get_tenant_service
get_capability_registry_service = _deps.get_capability_registry_service
get_compass_command_log_repository = _deps.get_compass_command_log_repository
get_tts_service = _deps.get_tts_service
get_deepgram_stt_service = _deps.get_deepgram_stt_service
get_compass_agent = _deps.get_compass_agent

with_persona = _persona.with_persona
progress_event = _persona.progress_event

publish = _sse.publish
pipeline_channel = _sse.pipeline_channel
subscribe = _sse.subscribe
format_sse = _sse.format_sse
count_sse_redis_clients = _sse.count_sse_redis_clients
SSE_CLIENT_NAME_PREFIX = _sse.SSE_CLIENT_NAME_PREFIX

replay_pipeline_narration = _pipeline_replay.replay_pipeline_narration
stream_pipeline_events = _pipeline_replay.stream_pipeline_events
replay_audio_key = _pipeline_replay.replay_audio_key
TERMINAL_PIPELINE_STATUSES = _pipeline_replay.TERMINAL_PIPELINE_STATUSES

leads_to_csv = _csv.leads_to_csv
CSV_COLUMNS = _csv.CSV_COLUMNS

record_token_usage = _cost.record_token_usage
get_cost_summary = _cost.get_cost_summary
cost_exceeds_ceiling = _cost.cost_exceeds_ceiling
clear_cost = _cost.clear_cost

make_cost_aware_llm_invoke = _llm_cost.make_cost_aware_llm_invoke

get_chat_llm = _llm.get_chat_llm
invoke_llm_text = _llm.invoke_llm_text
invoke_llm_structured = _llm.invoke_llm_structured

__all__ = [
    "get_user_repository",
    "get_tenant_repository",
    "get_pipeline_run_repository",
    "get_agent_step_log_repository",
    "get_otp_repository",
    "get_otp_service",
    "get_auth_service",
    "get_pipeline_service",
    "get_voice_service",
    "get_export_service",
    "get_crm_service",
    "get_hubspot_oauth_service",
    "get_lead_service",
    "get_tenant_service",
    "get_capability_registry_service",
    "get_compass_command_log_repository",
    "get_tts_service",
    "get_deepgram_stt_service",
    "get_compass_agent",
    "with_persona",
    "progress_event",
    "publish",
    "pipeline_channel",
    "subscribe",
    "format_sse",
    "count_sse_redis_clients",
    "SSE_CLIENT_NAME_PREFIX",
    "replay_pipeline_narration",
    "stream_pipeline_events",
    "replay_audio_key",
    "TERMINAL_PIPELINE_STATUSES",
    "leads_to_csv",
    "CSV_COLUMNS",
    "record_token_usage",
    "get_cost_summary",
    "cost_exceeds_ceiling",
    "clear_cost",
    "make_cost_aware_llm_invoke",
    "get_chat_llm",
    "invoke_llm_text",
    "invoke_llm_structured",
]
