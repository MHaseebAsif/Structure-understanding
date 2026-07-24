from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    DATABASE_URL: str
    REDIS_URL: str
    # LLM — OpenAI gpt-4o-mini (replaces Anthropic).
    OPENAI_API_KEY: str
    OPENAI_MODEL: str = "gpt-4o-mini"
    # Web search — Serper (google.serper.dev); SEARCH_API_KEY holds the Serper key.
    SEARCH_API_KEY: str
    JWT_SECRET: str
    ENVIRONMENT: str = "development"

    # Rate limits (Step 19) — 6th concurrent run rejected when max is 5.
    MAX_CONCURRENT_PIPELINE_RUNS: int = 5
    MAX_PIPELINE_RUNS_PER_DAY: int = 100

    # Cost controls (Step 19) — defaults approximate gpt-4o-mini list prices.
    COST_CEILING_USD: float = 25.0
    LLM_INPUT_USD_PER_MTOK: float = 0.15
    LLM_OUTPUT_USD_PER_MTOK: float = 0.60

    # CRM — sandbox (tests/local) | hubspot (OAuth per tenant)
    CRM_PROVIDER: str = "sandbox"
    # Legacy private-app token (optional fallback only when no OAuth connection).
    HUBSPOT_ACCESS_TOKEN: str = ""

    # HubSpot OAuth app (created in your HubSpot developer account).
    HUBSPOT_CLIENT_ID: str = ""
    HUBSPOT_CLIENT_SECRET: str = ""
    HUBSPOT_REDIRECT_URI: str = "http://localhost:8000/crm/hubspot/callback"
    HUBSPOT_SCOPES: str = (
        "crm.objects.contacts.read crm.objects.contacts.write oauth"
    )
    HUBSPOT_WEBHOOK_SECRET: str = ""

    # Frontend URL for post-OAuth browser redirect.
    FRONTEND_URL: str = "http://localhost:3000"

    # ElevenLabs TTS (Step 25) — Compass narrator voice.
    ELEVENLABS_API_KEY: str = ""
    ELEVENLABS_VOICE_ID: str = ""

    # Deepgram real-time STT — Compass wake-word / voice command listening.
    DEEPGRAM_API_KEY: str = ""
    DEEPGRAM_STT_MODEL: str = "nova-3"

    # SMTP — transactional email (signup/login OTP, password reset).
    SMTP_HOST: str = ""
    SMTP_PORT: int = 587
    SMTP_USER: str = ""
    SMTP_PASSWORD: str = ""
    SMTP_FROM_EMAIL: str = "no-reply@leadforge.example"
    SMTP_FROM_NAME: str = "LeadForge"
    SMTP_USE_TLS: bool = True
    SMTP_USE_SSL: bool = False

    # OTP verification / 2FA.
    OTP_TTL_MINUTES: int = 10
    OTP_MAX_ATTEMPTS: int = 5
    OTP_RESEND_COOLDOWN_SECONDS: int = 60


@lru_cache
def get_settings() -> Settings:
    return Settings()
