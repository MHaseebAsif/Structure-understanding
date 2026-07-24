"""Deepgram Nova 3 real-time STT — proxies browser mic audio to Deepgram's live API."""

from __future__ import annotations

import json
import logging
from urllib.parse import urlencode

import websockets
from websockets.exceptions import ConnectionClosed

from config.settings import get_settings
from exceptions.custom_exception import ExternalServiceError

logger = logging.getLogger("leadforge.deepgram")

DEEPGRAM_LIVE_URL = "wss://api.deepgram.com/v1/listen"


class DeepgramSttService:
    """Opens one Deepgram live-transcription socket per caller; never logs the API key."""

    def __init__(self, api_key: str, model: str) -> None:
        self._api_key = api_key or ""
        self._model = model or "nova-3"

    async def connect(self) -> "websockets.WebSocketClientProtocol":
        """
        Opens a live-transcription connection to Deepgram.

        Caller owns the connection's lifecycle (send audio bytes, iterate
        transcripts, close when done). Raises ExternalServiceError on
        missing config or a failed handshake.
        """
        if not self._api_key:
            raise ExternalServiceError("Deepgram API key is not configured")

        # container=webm is self-describing (Opus codec + sample rate + channel
        # count are all in the container headers MediaRecorder writes) — passing
        # encoding/sample_rate/channels alongside it makes Deepgram treat the
        # stream as headerless raw audio in that format instead of demuxing the
        # webm container, so it silently never transcribes anything real.
        params = {
            "model": self._model,
            "container": "webm",
            "punctuate": "true",
            "interim_results": "true",
            # 1000ms — 300ms was finalizing on the natural pause right after
            # saying the wake word ("Compass, [pause] find me leads..."),
            # which stripped down to an empty command every time.
            "endpointing": "1000",
        }
        url = f"{DEEPGRAM_LIVE_URL}?{urlencode(params)}"

        try:
            return await websockets.connect(
                url,
                additional_headers={"Authorization": f"Token {self._api_key}"},
                ping_interval=20,
                ping_timeout=20,
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning("deepgram connect failed transport_error=%s", type(exc).__name__)
            raise ExternalServiceError("Deepgram STT connection failed") from exc


def parse_transcript_message(raw: str) -> dict | None:
    """
    Extracts {transcript, is_final} from a Deepgram Results message.

    Returns None for non-Results messages (Metadata, UtteranceEnd, etc.)
    or empty transcripts.
    """
    try:
        data = json.loads(raw)
    except json.JSONDecodeError:
        return None

    if data.get("type") != "Results":
        return None

    channel = data.get("channel") or {}
    alternatives = channel.get("alternatives") or []
    if not alternatives:
        return None

    transcript = str(alternatives[0].get("transcript") or "").strip()
    if not transcript:
        return None

    return {
        "transcript": transcript,
        "is_final": bool(data.get("is_final", False)),
        "speech_final": bool(data.get("speech_final", False)),
    }


def build_deepgram_stt_service() -> DeepgramSttService:
    settings = get_settings()
    return DeepgramSttService(
        api_key=settings.DEEPGRAM_API_KEY,
        model=settings.DEEPGRAM_STT_MODEL,
    )
