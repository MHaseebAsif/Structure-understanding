"""Environment helpers for distinguishing dev / test / prod behavior."""

from config.settings import get_settings

_PRODUCTION = "production"
_STAGING = "staging"
_DEVELOPMENT = "development"
_TEST = "test"


def current_environment() -> str:
    return get_settings().ENVIRONMENT.strip().lower()


def is_production() -> bool:
    return current_environment() == _PRODUCTION


def is_staging() -> bool:
    return current_environment() == _STAGING


def is_development() -> bool:
    return current_environment() in {_DEVELOPMENT, "dev", "local"}


def is_test() -> bool:
    return current_environment() in {_TEST, "testing"}


def is_debug() -> bool:
    """Verbose logging / auto-reload style behavior — off in production."""
    return not is_production()
