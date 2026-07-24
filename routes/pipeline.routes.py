from typing import Annotated

from fastapi import APIRouter, Depends, Query, status
from fastapi.responses import StreamingResponse

from helpers import (
    TERMINAL_PIPELINE_STATUSES,
    get_pipeline_service,
    get_tts_service,
    stream_pipeline_events,
)
from middleware import get_current_user, require_crm_connected
from models.tenant import Tenant
from models.user import User
from schemas.pipeline import (
    PipelineCreateRequest,
    PipelineDetailResponse,
    PipelineResponse,
)
from services import PipelineService, TtsService

router = APIRouter(prefix="/pipelines", tags=["pipeline"])


@router.post("", status_code=status.HTTP_201_CREATED, response_model=PipelineResponse)
async def create_pipeline(
    body: PipelineCreateRequest,
    tenant: Annotated[Tenant, Depends(require_crm_connected)],
    user: Annotated[User, Depends(get_current_user)],
    pipeline_service: Annotated[PipelineService, Depends(get_pipeline_service)],
) -> PipelineResponse:
    return await pipeline_service.create_pipeline(
        tenant_id=tenant.id,
        user_id=user.id,
        request=body,
    )


@router.get("", response_model=list[PipelineResponse])
async def list_pipelines(
    tenant: Annotated[Tenant, Depends(require_crm_connected)],
    pipeline_service: Annotated[PipelineService, Depends(get_pipeline_service)],
    offset: int = Query(default=0, ge=0),
    limit: int = Query(default=20, ge=1, le=100),
) -> list[PipelineResponse]:
    return await pipeline_service.list_pipelines(
        tenant.id, offset=offset, limit=limit
    )


@router.post("/{pipeline_id}/cancel", response_model=PipelineResponse)
async def cancel_pipeline(
    pipeline_id: int,
    tenant: Annotated[Tenant, Depends(require_crm_connected)],
    pipeline_service: Annotated[PipelineService, Depends(get_pipeline_service)],
) -> PipelineResponse:
    return await pipeline_service.cancel_pipeline(
        pipeline_run_id=pipeline_id,
        tenant_id=tenant.id,
    )


@router.get("/{pipeline_id}", response_model=PipelineDetailResponse)
async def get_pipeline(
    pipeline_id: int,
    tenant: Annotated[Tenant, Depends(require_crm_connected)],
    pipeline_service: Annotated[PipelineService, Depends(get_pipeline_service)],
) -> PipelineDetailResponse:
    return await pipeline_service.get_pipeline_detail(
        pipeline_run_id=pipeline_id,
        tenant_id=tenant.id,
    )


@router.get("/{pipeline_id}/stream")
async def stream_pipeline(
    pipeline_id: int,
    tenant: Annotated[Tenant, Depends(require_crm_connected)],
    pipeline_service: Annotated[PipelineService, Depends(get_pipeline_service)],
    tts_service: Annotated[TtsService, Depends(get_tts_service)],
) -> StreamingResponse:
    """
    SSE progress stream — tenant-scoped; closes on completed/failed.

    Pipelines often finish before a client's SSE connection completes, and
    live Redis pub/sub has no backlog — so a run that's already terminal is
    replayed from AgentStepLog (with fresh TTS narration) instead of the
    client seeing an empty, silent stream.
    """
    # Verifies the run exists and belongs to this tenant (404 otherwise).
    detail = await pipeline_service.get_pipeline_detail(
        pipeline_run_id=pipeline_id,
        tenant_id=tenant.id,
    )

    return StreamingResponse(
        stream_pipeline_events(
            pipeline_id,
            is_terminal=str(detail.status) in TERMINAL_PIPELINE_STATUSES,
            tts_service=tts_service,
        ),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


@router.get("/{pipeline_id}/cost")
async def get_pipeline_cost(
    pipeline_id: int,
    tenant: Annotated[Tenant, Depends(require_crm_connected)],
    pipeline_service: Annotated[PipelineService, Depends(get_pipeline_service)],
) -> dict:
    return await pipeline_service.get_cost(
        pipeline_run_id=pipeline_id,
        tenant_id=tenant.id,
    )
