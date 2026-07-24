"""Application dependency providers — repositories injected into services."""

from typing import Annotated

from fastapi import Depends

from repositories import (
    AgentStepLogRepository,
    CompassCommandLogRepository,
    CrmConnectionRepository,
    CrmContactRepository,
    LeadRepository,
    OtpRepository,
    PipelineRunRepository,
    TenantRepository,
    UserRepository,
)
from services import (
    AuthService,
    CapabilityRegistryService,
    CompassAgent,
    CrmService,
    DeepgramSttService,
    ExportService,
    HubSpotOAuthService,
    LeadService,
    OtpService,
    PipelineService,
    TenantService,
    TtsService,
    VoiceService,
    build_capability_registry_service,
    build_compass_agent,
    build_deepgram_stt_service,
    build_tts_service,
    build_voice_service,
)


def get_user_repository() -> UserRepository:
    return UserRepository()


def get_tenant_repository() -> TenantRepository:
    return TenantRepository()


def get_pipeline_run_repository() -> PipelineRunRepository:
    return PipelineRunRepository()


def get_agent_step_log_repository() -> AgentStepLogRepository:
    return AgentStepLogRepository()


def get_lead_repository() -> LeadRepository:
    return LeadRepository()


def get_otp_repository() -> OtpRepository:
    return OtpRepository()


def get_otp_service(
    otp_repo: Annotated[OtpRepository, Depends(get_otp_repository)],
    user_repo: Annotated[UserRepository, Depends(get_user_repository)],
) -> OtpService:
    return OtpService(otp_repo=otp_repo, user_repo=user_repo)


def get_auth_service(
    user_repo: Annotated[UserRepository, Depends(get_user_repository)],
    tenant_repo: Annotated[TenantRepository, Depends(get_tenant_repository)],
    otp_service: Annotated[OtpService, Depends(get_otp_service)],
) -> AuthService:
    return AuthService(
        user_repo=user_repo, tenant_repo=tenant_repo, otp_service=otp_service
    )


def get_pipeline_service(
    pipeline_repo: Annotated[
        PipelineRunRepository, Depends(get_pipeline_run_repository)
    ],
    step_log_repo: Annotated[
        AgentStepLogRepository, Depends(get_agent_step_log_repository)
    ],
) -> PipelineService:
    return PipelineService(
        pipeline_repo=pipeline_repo,
        step_log_repo=step_log_repo,
    )


def get_voice_service() -> VoiceService:
    return build_voice_service()


def get_export_service(
    lead_repo: Annotated[LeadRepository, Depends(get_lead_repository)],
    pipeline_repo: Annotated[
        PipelineRunRepository, Depends(get_pipeline_run_repository)
    ],
) -> ExportService:
    return ExportService(lead_repo=lead_repo, pipeline_repo=pipeline_repo)


def get_crm_service(
    lead_repo: Annotated[LeadRepository, Depends(get_lead_repository)],
    pipeline_repo: Annotated[
        PipelineRunRepository, Depends(get_pipeline_run_repository)
    ],
) -> CrmService:
    return CrmService(lead_repo=lead_repo, pipeline_repo=pipeline_repo)


def get_crm_connection_repository() -> CrmConnectionRepository:
    return CrmConnectionRepository()


def get_crm_contact_repository() -> CrmContactRepository:
    return CrmContactRepository()


def get_hubspot_oauth_service(
    connection_repo: Annotated[
        CrmConnectionRepository, Depends(get_crm_connection_repository)
    ],
    contact_repo: Annotated[
        CrmContactRepository, Depends(get_crm_contact_repository)
    ],
) -> HubSpotOAuthService:
    return HubSpotOAuthService(
        connection_repo=connection_repo,
        contact_repo=contact_repo,
    )


def get_lead_service(
    lead_repo: Annotated[LeadRepository, Depends(get_lead_repository)],
    pipeline_repo: Annotated[
        PipelineRunRepository, Depends(get_pipeline_run_repository)
    ],
) -> LeadService:
    return LeadService(lead_repo=lead_repo, pipeline_repo=pipeline_repo)


def get_tenant_service() -> TenantService:
    return TenantService()


def get_capability_registry_service() -> CapabilityRegistryService:
    return build_capability_registry_service()


def get_compass_command_log_repository() -> CompassCommandLogRepository:
    return CompassCommandLogRepository()


def get_tts_service() -> TtsService:
    return build_tts_service()


def get_deepgram_stt_service() -> DeepgramSttService:
    return build_deepgram_stt_service()


def get_compass_agent(
    voice_service: Annotated[VoiceService, Depends(get_voice_service)],
    capability_registry: Annotated[
        CapabilityRegistryService, Depends(get_capability_registry_service)
    ],
    pipeline_service: Annotated[PipelineService, Depends(get_pipeline_service)],
    lead_service: Annotated[LeadService, Depends(get_lead_service)],
    export_service: Annotated[ExportService, Depends(get_export_service)],
    crm_service: Annotated[CrmService, Depends(get_crm_service)],
    tenant_service: Annotated[TenantService, Depends(get_tenant_service)],
    tts_service: Annotated[TtsService, Depends(get_tts_service)],
    command_log_repo: Annotated[
        CompassCommandLogRepository, Depends(get_compass_command_log_repository)
    ],
) -> CompassAgent:
    return build_compass_agent(
        voice_service=voice_service,
        capability_registry=capability_registry,
        pipeline_service=pipeline_service,
        lead_service=lead_service,
        export_service=export_service,
        crm_service=crm_service,
        tenant_service=tenant_service,
        tts_service=tts_service,
        command_log_repo=command_log_repo,
    )
