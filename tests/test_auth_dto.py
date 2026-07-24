import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import ValidationError

from schemas.auth import LoginRequest, SignupRequest, TokenResponse


def test_signup_rejects_invalid_email_before_handler():
    with pytest.raises(ValidationError) as exc_info:
        SignupRequest(
            name="Ada",
            email="not-an-email",
            password="password123",
        )
    assert any(err["type"] == "value_error" for err in exc_info.value.errors()) or any(
        "email" in err.get("loc", ()) for err in exc_info.value.errors()
    )


def test_login_rejects_invalid_email():
    with pytest.raises(ValidationError):
        LoginRequest(email="bad@", password="password123")


def test_missing_password_returns_422_not_500():
    """FastAPI must surface Pydantic validation as 422 (never 500)."""
    app = FastAPI()

    @app.post("/_probe/login")
    async def login(body: LoginRequest) -> dict[str, str]:
        return {"email": body.email}

    client = TestClient(app)
    response = client.post("/_probe/login", json={"email": "user@example.com"})

    assert response.status_code == 422
    assert response.status_code != 500
    detail = response.json()["detail"]
    assert any("password" in err.get("loc", ()) for err in detail)


def test_missing_password_on_signup_returns_422():
    app = FastAPI()

    @app.post("/_probe/signup")
    async def signup(body: SignupRequest) -> dict[str, str]:
        return {"ok": "true"}

    client = TestClient(app)
    response = client.post(
        "/_probe/signup",
        json={"name": "Ada", "email": "ada@example.com"},
    )
    assert response.status_code == 422


def test_invalid_email_via_http_is_422_not_500():
    app = FastAPI()

    @app.post("/_probe/signup")
    async def signup(body: SignupRequest) -> dict[str, str]:
        raise AssertionError("handler must not run for invalid email")

    client = TestClient(app)
    response = client.post(
        "/_probe/signup",
        json={
            "name": "Ada",
            "email": "not-an-email",
            "password": "password123",
        },
    )
    assert response.status_code == 422


def test_token_response_defaults_token_type():
    token = TokenResponse(access_token="abc.def.ghi")
    assert token.access_token == "abc.def.ghi"
    assert token.token_type == "bearer"


def test_valid_signup_and_login_payloads_accepted():
    signup = SignupRequest(
        name="Ada Lovelace",
        email="ada@example.com",
        password="password123",
    )
    login = LoginRequest(email="ada@example.com", password="password123")
    assert signup.email == "ada@example.com"
    assert login.password == "password123"
