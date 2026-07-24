import logging
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from exceptions import (
    AuthenticationError,
    AuthorizationError,
    CostCeilingExceededError,
    ExternalServiceError,
    NotFoundError,
    RateLimitError,
    ValidationError,
)


@pytest.fixture
def client(db):
    from contextlib import asynccontextmanager

    from main import app

    @asynccontextmanager
    async def _noop_lifespan(_app):
        yield

    original = app.router.lifespan_context
    app.router.lifespan_context = _noop_lifespan

    # Throwaway probe routes for each custom exception + unhandled error.
    @app.get("/_test/errors/authentication")
    async def _auth():
        raise AuthenticationError("auth probe")

    @app.get("/_test/errors/authorization")
    async def _authz():
        raise AuthorizationError("authz probe")

    @app.get("/_test/errors/validation")
    async def _validation():
        raise ValidationError("validation probe")

    @app.get("/_test/errors/not-found")
    async def _not_found():
        raise NotFoundError("not found probe")

    @app.get("/_test/errors/rate-limit")
    async def _rate_limit():
        raise RateLimitError("rate limit probe")

    @app.get("/_test/errors/cost-ceiling")
    async def _cost():
        raise CostCeilingExceededError("cost probe")

    @app.get("/_test/errors/external")
    async def _external():
        raise ExternalServiceError("external probe")

    @app.get("/_test/errors/unhandled")
    async def _unhandled():
        return 1 / 0

    with TestClient(app, raise_server_exceptions=False) as test_client:
        yield test_client

    app.router.lifespan_context = original


@pytest.mark.parametrize(
    ("path", "status_code", "code", "message"),
    [
        ("/_test/errors/authentication", 401, "AUTHENTICATION_ERROR", "auth probe"),
        ("/_test/errors/authorization", 403, "AUTHORIZATION_ERROR", "authz probe"),
        ("/_test/errors/validation", 422, "VALIDATION_ERROR", "validation probe"),
        ("/_test/errors/not-found", 404, "NOT_FOUND", "not found probe"),
        ("/_test/errors/rate-limit", 429, "RATE_LIMIT_EXCEEDED", "rate limit probe"),
        ("/_test/errors/cost-ceiling", 402, "COST_CEILING_EXCEEDED", "cost probe"),
        ("/_test/errors/external", 502, "EXTERNAL_SERVICE_ERROR", "external probe"),
    ],
)
def test_custom_exceptions_status_and_json_shape(client, path, status_code, code, message):
    response = client.get(path)
    assert response.status_code == status_code
    body = response.json()
    assert set(body.keys()) == {"error"}
    assert set(body["error"].keys()) == {"code", "message"}
    assert body["error"]["code"] == code
    assert body["error"]["message"] == message
    assert "Traceback" not in response.text


def test_unhandled_exception_logged_and_clean_500(client, caplog):
    with caplog.at_level(logging.ERROR, logger="leadforge.exceptions"):
        response = client.get("/_test/errors/unhandled")

    assert response.status_code == 500
    body = response.json()
    assert body == {
        "error": {
            "code": "INTERNAL_SERVER_ERROR",
            "message": "Internal server error",
        }
    }
    assert "Traceback" not in response.text
    assert "ZeroDivisionError" not in response.text
    assert any("Unhandled exception" in rec.message for rec in caplog.records)
    assert any(rec.exc_info is not None for rec in caplog.records)


def test_no_raw_http_exception_in_routes_or_services():
    root = Path(__file__).resolve().parents[1]
    offenders: list[str] = []
    for folder in ("routes", "services"):
        for path in (root / folder).rglob("*.py"):
            text = path.read_text(encoding="utf-8-sig")
            if "HTTPException" in text:
                offenders.append(str(path.relative_to(root)))
    assert offenders == [], f"Raw HTTPException found in: {offenders}"
