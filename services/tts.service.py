"""ElevenLabs TTS — Compass narrator voice (Step 25)."""

from __future__ import annotations

import logging

import httpx
import redis

from config.settings import get_settings
from exceptions.custom_exception import ExternalServiceError

logger = logging.getLogger("leadforge.tts")

ELEVENLABS_TTS_URL = "https://api.elevenlabs.io/v1/text-to-speech/{voice_id}"
DEFAULT_MODEL_ID = "eleven_multilingual_v2"
AUDIO_TTL_SECONDS = 60 * 60  # 1 hour — enough for the frontend to fetch/play
REDIS_AUDIO_PREFIX = "compass:tts:audio:"
REDIS_TEXT_PREFIX = "compass:tts:text:"

# Process-local fallback when Redis is unavailable (tests / degraded ops).
_LOCAL_AUDIO: dict[str, bytes] = {}
_LOCAL_TEXT: dict[str, str] = {}


def _audio_key(command_log_id: int | str) -> str:
    return f"{REDIS_AUDIO_PREFIX}{command_log_id}"


def _text_key(command_log_id: int | str) -> str:
    return f"{REDIS_TEXT_PREFIX}{command_log_id}"


class TtsService:
    """Synthesize speech via ElevenLabs; never log the API key."""

    def __init__(
        self,
        api_key: str,
        default_voice_id: str,
        *,
        http_client: httpx.AsyncClient | None = None,
        redis_url: str | None = None,
    ) -> None:
        self._api_key = api_key or ""
        self._default_voice_id = default_voice_id or ""
        self._http = http_client
        self._redis_url = redis_url
        self._owns_http = http_client is None

    @property
    def default_voice_id(self) -> str:
        return self._default_voice_id

    async def synthesize(
        self, text: str, voice_id: str | None = None
    ) -> bytes:
        """
        Call ElevenLabs and return raw audio bytes (mp3 by default).

        Raises ExternalServiceError on missing config or API failure.
        """
        cleaned = (text or "").strip()
        if not cleaned:
            raise ExternalServiceError("TTS text is empty")

        if not self._api_key:
            raise ExternalServiceError("ElevenLabs API key is not configured")

        voice = (voice_id or self._default_voice_id).strip()
        if not voice:
            raise ExternalServiceError("ElevenLabs voice id is not configured")

        url = ELEVENLABS_TTS_URL.format(voice_id=voice)
        headers = {
            "xi-api-key": self._api_key,
            "Content-Type": "application/json",
            "Accept": "audio/mpeg",
        }
        payload = {
            "text": cleaned,
            "model_id": DEFAULT_MODEL_ID,
        }

        owns_client = self._http is None
        client = self._http or httpx.AsyncClient(timeout=60.0)
        try:
            try:
                response = await client.post(url, headers=headers, json=payload)
            except httpx.HTTPError as exc:
                # Never include headers/api key in the raised message.
                logger.warning(
                    "tts request failed transport_error=%s",
                    type(exc).__name__,
                )
                raise ExternalServiceError(
                    "ElevenLabs TTS request failed"
                ) from exc
        finally:
            if owns_client:
                await client.aclose()

        if response.status_code >= 400:
            logger.warning(
                "tts request failed status=%s bytes=%s",
                response.status_code,
                len(response.content or b""),
            )
            raise ExternalServiceError(
                f"ElevenLabs TTS failed with status {response.status_code}"
            )

        audio = response.content or b""
        if not audio:
            raise ExternalServiceError("ElevenLabs TTS returned empty audio")

        logger.info("tts synthesize ok bytes=%s", len(audio))
        return audio

    def store_audio(
        self,
        command_log_id: int | str,
        audio: bytes,
        *,
        text: str | None = None,
    ) -> str:
        """
        Cache audio under the command log id for GET /voice/compass/audio/{id}.

        Only audio bytes + narration text are stored (short TTL). No API keys.
        """
        key = str(command_log_id)
        _LOCAL_AUDIO[key] = audio
        if text is not None:
            _LOCAL_TEXT[key] = text

        client = self._redis()
        if client is not None:
            try:
                client.set(_audio_key(key), audio, ex=AUDIO_TTL_SECONDS)
                if text is not None:
                    client.set(_text_key(key), text, ex=AUDIO_TTL_SECONDS)
            finally:
                client.close()
        return key

    def store_text(self, key: str, text: str) -> None:
        """
        Reserve a cache key for a specific reply's text, with no audio bytes
        yet — lets the audio GET route lazily synthesize on first fetch
        without making dispatch() itself wait on ElevenLabs.
        """
        _LOCAL_TEXT[key] = text
        client = self._redis()
        if client is not None:
            try:
                client.set(_text_key(key), text, ex=AUDIO_TTL_SECONDS)
            finally:
                client.close()

    def get_audio(self, command_log_id: int | str) -> bytes | None:
        key = str(command_log_id)
        client = self._redis()
        if client is not None:
            try:
                raw = client.get(_audio_key(key))
                if raw:
                    return raw if isinstance(raw, bytes) else bytes(raw)
            finally:
                client.close()
        return _LOCAL_AUDIO.get(key)

    def get_stored_text(self, command_log_id: int | str) -> str | None:
        key = str(command_log_id)
        client = self._redis()
        if client is not None:
            try:
                raw = client.get(_text_key(key))
                if raw:
                    return (
                        raw.decode("utf-8")
                        if isinstance(raw, bytes)
                        else str(raw)
                    )
            finally:
                client.close()
        return _LOCAL_TEXT.get(key)

    def _redis(self) -> redis.Redis | None:
        url = self._redis_url
        if not url:
            try:
                url = get_settings().REDIS_URL
            except Exception:  # noqa: BLE001
                return None
        try:
            return redis.Redis.from_url(url, decode_responses=False)
        except Exception:  # noqa: BLE001
            return None


def build_tts_service(
    *,
    api_key: str | None = None,
    default_voice_id: str | None = None,
    http_client: httpx.AsyncClient | None = None,
) -> TtsService:
    settings = get_settings()
    return TtsService(
        api_key=api_key if api_key is not None else settings.ELEVENLABS_API_KEY,
        default_voice_id=(
            default_voice_id
            if default_voice_id is not None
            else settings.ELEVENLABS_VOICE_ID
        ),
        http_client=http_client,
        redis_url=settings.REDIS_URL,
    )


def clear_tts_store() -> None:
    """Test helper — clear in-process audio cache."""
    _LOCAL_AUDIO.clear()
    _LOCAL_TEXT.clear()
