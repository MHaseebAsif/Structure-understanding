"""OTP verification (signup/login 2FA) and forgot/reset password flows."""

from __future__ import annotations

from contextlib import asynccontextmanager

import pytest
from fastapi.testclient import TestClient

from config.settings import get_settings
from tests.conftest import latest_otp_code


@pytest.fixture
def client(db):
    from main import app

    @asynccontextmanager
    async def _noop_lifespan(_app):
        yield

    original = app.router.lifespan_context
    app.router.lifespan_context = _noop_lifespan
    with TestClient(app) as test_client:
        yield test_client
    app.router.lifespan_context = original


def _signup(client, email, name="Otp Co", password="password123"):
    response = client.post(
        "/auth/signup",
        json={"name": name, "email": email, "password": password},
    )
    assert response.status_code == 200, response.text
    return response.json()


@pytest.mark.asyncio
async def test_wrong_code_increments_attempts_until_locked_out(
    client, db, _stub_otp_email
):
    email = "lockout@example.com"
    pending = _signup(client, email)

    max_attempts = get_settings().OTP_MAX_ATTEMPTS
    for _ in range(max_attempts):
        resp = client.post(
            "/auth/verify-otp",
            json={"pending_token": pending["pending_token"], "code": "111111"},
        )
        assert resp.status_code == 400
        assert resp.json()["error"]["code"] == "OTP_INVALID"

    locked = client.post(
        "/auth/verify-otp",
        json={"pending_token": pending["pending_token"], "code": "111111"},
    )
    assert locked.status_code == 429
    assert locked.json()["error"]["code"] == "OTP_MAX_ATTEMPTS"

    # Even the correct code is now rejected — a fresh OTP (resend) is required.
    correct = client.post(
        "/auth/verify-otp",
        json={
            "pending_token": pending["pending_token"],
            "code": latest_otp_code(email),
        },
    )
    assert correct.status_code == 429


@pytest.mark.asyncio
async def test_expired_code_rejected(client, db, _stub_otp_email, monkeypatch):
    email = "expired@example.com"
    monkeypatch.setenv("OTP_TTL_MINUTES", "0")
    get_settings.cache_clear()
    try:
        pending = _signup(client, email)
    finally:
        monkeypatch.delenv("OTP_TTL_MINUTES", raising=False)
        get_settings.cache_clear()

    resp = client.post(
        "/auth/verify-otp",
        json={
            "pending_token": pending["pending_token"],
            "code": latest_otp_code(email),
        },
    )
    assert resp.status_code == 400
    assert resp.json()["error"]["code"] == "OTP_EXPIRED"


@pytest.mark.asyncio
async def test_resend_otp_respects_cooldown(client, db, _stub_otp_email):
    email = "resend@example.com"
    pending = _signup(client, email)

    first = client.post(
        "/auth/resend-otp", json={"pending_token": pending["pending_token"]}
    )
    assert first.status_code == 200, first.text

    second = client.post(
        "/auth/resend-otp", json={"pending_token": pending["pending_token"]}
    )
    assert second.status_code == 429
    assert second.json()["error"]["code"] == "RATE_LIMIT_EXCEEDED"


@pytest.mark.asyncio
async def test_forgot_password_then_reset_then_login_with_new_password(
    client, db, _stub_otp_email
):
    email = "forgot@example.com"
    pending = _signup(client, email)
    verify = client.post(
        "/auth/verify-otp",
        json={
            "pending_token": pending["pending_token"],
            "code": latest_otp_code(email),
        },
    )
    assert verify.status_code == 200

    forgot = client.post("/auth/forgot-password", json={"email": email})
    assert forgot.status_code == 200, forgot.text
    forgot_body = forgot.json()
    assert forgot_body["purpose"] == "password_reset"

    reset = client.post(
        "/auth/reset-password",
        json={
            "pending_token": forgot_body["pending_token"],
            "code": latest_otp_code(email),
            "new_password": "brand-new-password-456",
        },
    )
    assert reset.status_code == 200, reset.text

    old_login = client.post(
        "/auth/login", json={"email": email, "password": "password123"}
    )
    assert old_login.status_code == 401

    new_login = client.post(
        "/auth/login",
        json={"email": email, "password": "brand-new-password-456"},
    )
    assert new_login.status_code == 200
    new_pending = new_login.json()
    final = client.post(
        "/auth/verify-otp",
        json={
            "pending_token": new_pending["pending_token"],
            "code": latest_otp_code(email),
        },
    )
    assert final.status_code == 200
    assert final.json()["access_token"]


@pytest.mark.asyncio
async def test_forgot_password_unknown_email_returns_404(client, db, _stub_otp_email):
    response = client.post(
        "/auth/forgot-password", json={"email": "nobody@example.com"}
    )
    assert response.status_code == 404
    assert response.json()["error"]["code"] == "NOT_FOUND"


@pytest.mark.asyncio
async def test_reset_password_pending_token_purpose_is_enforced(
    client, db, _stub_otp_email
):
    """A signup/login pending token must not work for reset-password."""
    email = "purpose-check@example.com"
    pending = _signup(client, email)

    resp = client.post(
        "/auth/reset-password",
        json={
            "pending_token": pending["pending_token"],
            "code": latest_otp_code(email),
            "new_password": "irrelevant-password",
        },
    )
    assert resp.status_code == 401
