import asyncio
import json
import logging
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query, WebSocket, WebSocketDisconnect
from fastapi.responses import Response
from websockets.exceptions import ConnectionClosed

from exceptions.custom_exception import ExternalServiceError
from helpers import (
    get_capability_registry_service,
    get_compass_agent,
    get_deepgram_stt_service,
    get_voice_service,
)
from middleware import get_current_user, require_crm_connected
from models.tenant import Tenant
from models.user import User
from repositories import UserRepository
from schemas.voice import (
    CompassCommandListResponse,
    CompassCommandRequest,
    CompassCommandResponse,
    CompassProgressResponse,
    SpeakRequest,
    VoiceIntentRequest,
    VoiceIntentResponse,
)
from security.jwt import TokenException, verify_token
from services import (
    CapabilityRegistryService,
    CompassAgent,
    DeepgramSttService,
    VoiceService,
    parse_deepgram_transcript,
)

logger = logging.getLogger("leadforge.voice")

router = APIRouter(prefix="/voice", tags=["voice"])


@router.post("/intent", response_model=VoiceIntentResponse)
async def extract_voice_intent(
    body: VoiceIntentRequest,
    _tenant: Annotated[Tenant, Depends(require_crm_connected)],
    voice_service: Annotated[VoiceService, Depends(get_voice_service)],
) -> VoiceIntentResponse:
    """
    Extract ICP fields from a voice transcript.

    Decoupled from pipeline creation — the client confirms and calls
    POST /pipelines separately.
    """
    return await voice_service.extract_intent(body.transcript)


@router.get("/capabilities")
async def list_voice_capabilities(
    _tenant: Annotated[Tenant, Depends(require_crm_connected)],
    registry: Annotated[
        CapabilityRegistryService, Depends(get_capability_registry_service)
    ],
) -> dict[str, Any]:
    """Live capability registry — backing for 'what can you do, Compass?'."""
    return {
        "capabilities": registry.list_descriptions(),
        "spoken": registry.describe_for_speech(),
    }


@router.get("/commands", response_model=CompassCommandListResponse)
async def list_voice_commands(
    tenant: Annotated[Tenant, Depends(require_crm_connected)],
    voice_service: Annotated[VoiceService, Depends(get_voice_service)],
    offset: int = Query(default=0, ge=0),
    limit: int = Query(default=20, ge=1, le=100),
) -> CompassCommandListResponse:
    """
    Paginated Compass command audit trail (tenant-scoped, newest first).

    Portfolio/demo review surface: who said what, what Compass matched,
    what was dispatched, and final status.
    """
    return await voice_service.list_commands(
        tenant.id, offset=offset, limit=limit
    )


@router.post("/compass/command", response_model=CompassCommandResponse)
async def compass_command(
    body: CompassCommandRequest,
    tenant: Annotated[Tenant, Depends(require_crm_connected)],
    user: Annotated[User, Depends(get_current_user)],
    compass: Annotated[CompassAgent, Depends(get_compass_agent)],
) -> CompassCommandResponse:
    """
    Compass entrypoint — acknowledges immediately; pipeline narration follows
    on GET /pipelines/{id}/stream as ``event: narration`` frames.
    """
    return await compass.dispatch(body.transcript, tenant, user)


@router.get("/compass/progress", response_model=CompassProgressResponse)
async def get_compass_progress(
    tenant: Annotated[Tenant, Depends(require_crm_connected)],
    voice_service: Annotated[VoiceService, Depends(get_voice_service)],
) -> CompassProgressResponse:
    """
    Global view of everything Compass has assigned across all agents
    (Scout/Atlas/Relay/Sage/Muse/Echo) across the tenant's recent pipelines —
    real per-agent status and lead/outreach counts, not a per-pipeline slice.
    """
    return await voice_service.get_progress(tenant.id)


@router.post("/compass/speak")
async def synthesize_speech(
    body: SpeakRequest,
    _tenant: Annotated[Tenant, Depends(require_crm_connected)],
    voice_service: Annotated[VoiceService, Depends(get_voice_service)],
) -> Response:
    """
    Ad-hoc ElevenLabs synthesis for text with no command/pipeline context
    yet — e.g. Compass's opening greeting. Every other spoken phrase in the
    app is tied to a command or narration line; this covers the one that isn't.
    """
    audio = await voice_service.synthesize_speech(body.text)
    return Response(
        content=audio,
        media_type="audio/mpeg",
        headers={"Cache-Control": "no-store"},
    )


@router.get("/compass/audio/{audio_key}")
async def get_compass_audio(
    audio_key: str,
    tenant: Annotated[Tenant, Depends(require_crm_connected)],
    voice_service: Annotated[VoiceService, Depends(get_voice_service)],
) -> Response:
    """
    Stream synthesized audio for one specific Compass reply or narration
    line. ``audio_key`` is ``"{command_log_id}"`` or ``"{command_log_id}:
    {suffix}"`` — the leading id is what's tenant-scoped via CompassCommandLog;
    the full key is what's actually cached, so distinct replies/lines under
    the same (now potentially multi-turn) command never collide with each
    other. Synthesizes on demand from cached text when audio bytes expired;
    404 if the command is unknown to this tenant.
    """
    audio = await voice_service.get_command_audio(tenant.id, audio_key)
    return Response(
        content=audio,
        media_type="audio/mpeg",
        headers={
            "Content-Disposition": (
                f'inline; filename="compass-{audio_key.replace(":", "-")}.mp3"'
            ),
            "Cache-Control": "private, max-age=300",
        },
    )


@router.get("/compass/pipeline/{pipeline_run_id}/replay-audio/{index}")
async def get_pipeline_replay_audio(
    pipeline_run_id: int,
    index: int,
    tenant: Annotated[Tenant, Depends(require_crm_connected)],
    voice_service: Annotated[VoiceService, Depends(get_voice_service)],
) -> Response:
    """
    Audio for a replayed narration line (GET /pipelines/{id}/stream backfill).

    These lines never had a CompassCommandLog row — tenant-scoped via the
    pipeline run instead; 404 if the pipeline is unknown to this tenant.
    """
    audio = await voice_service.get_pipeline_replay_audio(
        tenant.id, pipeline_run_id, index
    )
    return Response(
        content=audio,
        media_type="audio/mpeg",
        headers={
            "Content-Disposition": (
                f'inline; filename="compass-replay-{pipeline_run_id}-{index}.mp3"'
            ),
            "Cache-Control": "private, max-age=300",
        },
    )


async def _authenticate_ws(websocket: WebSocket) -> User | None:
    """
    Browser WebSocket clients can't set an Authorization header, so the
    access token travels as a query param instead (?token=...). Mirrors
    get_current_user's checks (full-stage token, user must exist).
    """
    token = websocket.query_params.get("token")
    if not token:
        return None
    try:
        payload = verify_token(token)
    except TokenException:
        return None
    if payload.get("stage") != "full":
        return None
    user_id = payload.get("user_id")
    if user_id is None:
        return None
    return await UserRepository().get_by_id(int(user_id))


@router.websocket("/compass/listen")
async def compass_listen(
    websocket: WebSocket,
    deepgram: Annotated[DeepgramSttService, Depends(get_deepgram_stt_service)],
) -> None:
    """
    Real-time STT proxy: browser mic audio (webm/opus chunks) in, Deepgram
    Nova 3 transcripts out — powers Compass's always-listening wake word.

    Auth via ?token=<access_token> query param (WebSocket can't send custom
    headers from the browser). Closes with 4401 if unauthenticated, 4402 if
    the tenant has no CRM connected (same gate as every other voice route).
    """
    # The browser can tear its socket down (component unmount, rapid
    # speaking-state toggles) at any point during this handshake — before
    # accept() completes, uvicorn surfaces that as a RuntimeError rather
    # than a catchable WebSocketDisconnect, since the ASGI connection isn't
    # "open" yet from the server's point of view. None of these are real
    # failures; just a client that changed its mind early.
    try:
        user = await _authenticate_ws(websocket)
        if user is None:
            await websocket.close(code=4401, reason="Unauthenticated")
            return

        from services.hubspot_oauth_service import HubSpotOAuthService

        if not await HubSpotOAuthService().is_connected(user.tenant_id):
            await websocket.close(code=4402, reason="CRM not connected")
            return

        await websocket.accept()
    except (WebSocketDisconnect, RuntimeError):
        return

    try:
        deepgram_ws = await deepgram.connect()
    except ExternalServiceError as exc:
        try:
            await websocket.send_json({"type": "error", "message": exc.message})
            await websocket.close(code=4500, reason="STT unavailable")
        except (WebSocketDisconnect, RuntimeError):
            pass
        return

    async def relay_browser_audio_to_deepgram() -> None:
        try:
            while True:
                chunk = await websocket.receive_bytes()
                await deepgram_ws.send(chunk)
        except (WebSocketDisconnect, ConnectionClosed):
            pass
        finally:
            try:
                await deepgram_ws.send(json.dumps({"type": "CloseStream"}))
            except (ConnectionClosed, RuntimeError):
                pass

    async def relay_deepgram_transcripts_to_browser() -> None:
        try:
            async for raw in deepgram_ws:
                parsed = parse_deepgram_transcript(raw)
                if parsed is None:
                    continue
                await websocket.send_json({"type": "transcript", **parsed})
        except (ConnectionClosed, WebSocketDisconnect):
            pass

    uplink = asyncio.create_task(relay_browser_audio_to_deepgram())
    downlink = asyncio.create_task(relay_deepgram_transcripts_to_browser())
    try:
        await asyncio.wait(
            {uplink, downlink}, return_when=asyncio.FIRST_COMPLETED
        )
    finally:
        uplink.cancel()
        downlink.cancel()
        try:
            await deepgram_ws.close()
        except ConnectionClosed:
            pass
        try:
            await websocket.close()
        except RuntimeError:
            pass
