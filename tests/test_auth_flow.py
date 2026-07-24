import ast
import inspect
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from jose import jwt

from config.settings import get_settings
from models import Tenant, User
from security.jwt import ALGORITHM
from tests.conftest import latest_otp_code


@pytest.fixture
def client(db):
    """HTTP client against the real app; DB already initialized by `db` fixture."""
    from main import app
    from tortoise import Tortoise

    # Prevent lifespan from double-initing Tortoise; connection already open.
    original_lifespan = app.router.lifespan_context

    from contextlib import asynccontextmanager

    @asynccontextmanager
    async def _noop_lifespan(_app):
        yield

    app.router.lifespan_context = _noop_lifespan
    with TestClient(app) as test_client:
        yield test_client
    app.router.lifespan_context = original_lifespan
    # Keep db fixture teardown responsible for close; re-bind if needed.
    assert Tortoise._inited


def _signup(client, email, name="Acme Corp", password="password123"):
    response = client.post(
        "/auth/signup",
        json={"name": name, "email": email, "password": password},
    )
    assert response.status_code == 200, response.text
    return response.json()


def _verify(client, pending_token, code):
    response = client.post(
        "/auth/verify-otp",
        json={"pending_token": pending_token, "code": code},
    )
    assert response.status_code == 200, response.text
    return response.json()


def _full_signup_and_verify(client, email, **kwargs):
    pending = _signup(client, email, **kwargs)
    code = latest_otp_code(email)
    return _verify(client, pending["pending_token"], code)


@pytest.mark.asyncio
async def test_signup_returns_pending_token_and_sends_otp(
    client, db, _stub_otp_email
):
    response = client.post(
        "/auth/signup",
        json={
            "name": "Acme Corp",
            "email": "owner@acme.example",
            "password": "password123",
        },
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["purpose"] == "signup"
    assert body["pending_token"]
    assert body["expires_in_seconds"] > 0

    assert len(_stub_otp_email) == 1
    assert _stub_otp_email[0]["to"] == "owner@acme.example"
    assert _stub_otp_email[0]["purpose"] == "signup"

    payload = jwt.decode(
        body["pending_token"],
        get_settings().JWT_SECRET,
        algorithms=[ALGORITHM],
    )
    assert payload["stage"] == "otp_pending"


@pytest.mark.asyncio
async def test_verify_otp_completes_signup_and_issues_full_token(
    client, db, _stub_otp_email
):
    token = _full_signup_and_verify(client, "verify@acme.example")
    assert token["token_type"] == "bearer"
    assert token["access_token"]

    payload = jwt.decode(
        token["access_token"],
        get_settings().JWT_SECRET,
        algorithms=[ALGORITHM],
    )
    assert payload["stage"] == "full"

    user = await User.get(id=payload["user_id"])
    tenant = await Tenant.get(id=payload["tenant_id"])
    assert user.email == "verify@acme.example"
    assert user.tenant_id == tenant.id
    assert user.is_verified is True
    assert user.hashed_password != "password123"


@pytest.mark.asyncio
async def test_wrong_otp_code_rejected_and_pending_token_blocks_protected_routes(
    client, db, _stub_otp_email
):
    pending = _signup(client, "wrongcode@acme.example")

    bad = client.post(
        "/auth/verify-otp",
        json={"pending_token": pending["pending_token"], "code": "000000"},
    )
    assert bad.status_code == 400
    assert bad.json()["error"]["code"] == "OTP_INVALID"

    # A pending token must never work as a bearer token on protected routes.
    protected = client.get(
        "/auth/me", headers={"Authorization": f"Bearer {pending['pending_token']}"}
    )
    assert protected.status_code == 401


@pytest.mark.asyncio
async def test_login_requires_otp_every_time(client, db, _stub_otp_email):
    _full_signup_and_verify(client, "login@beta.example")

    login = client.post(
        "/auth/login",
        json={"email": "login@beta.example", "password": "password123"},
    )
    assert login.status_code == 200
    body = login.json()
    assert body["purpose"] == "login"
    assert "access_token" not in body

    code = latest_otp_code("login@beta.example")
    token = _verify(client, body["pending_token"], code)
    assert token["access_token"]

    bad = client.post(
        "/auth/login",
        json={"email": "login@beta.example", "password": "wrong-password"},
    )
    assert bad.status_code == 401
    assert bad.json()["error"]["code"] == "AUTHENTICATION_ERROR"
    assert bad.json()["error"]["message"] == "Invalid email or password"
    assert "Traceback" not in bad.text


@pytest.mark.asyncio
async def test_protected_route_requires_token(client, db):
    response = client.get("/auth/me")
    assert response.status_code == 401
    assert response.json()["error"]["code"] == "AUTHENTICATION_ERROR"
    assert response.json()["error"]["message"] == "Not authenticated"


@pytest.mark.asyncio
async def test_protected_route_with_valid_token_resolves_user_and_tenant(
    client, db, _stub_otp_email
):
    token = _full_signup_and_verify(client, "me@gamma.example", name="Gamma LLC")

    response = client.get(
        "/auth/me",
        headers={"Authorization": f"Bearer {token['access_token']}"},
    )
    assert response.status_code == 200, response.text
    data = response.json()
    assert data["email"] == "me@gamma.example"
    assert data["tenant_name"] == "Gamma LLC"
    assert data["is_verified"] is True
    assert data["user_id"]
    assert data["tenant_id"]


def test_auth_service_wired_via_injected_repos_not_ad_hoc_in_routes():
    from helpers.deps_helper import get_auth_service
    from main import dependency_wiring

    # main.py owns the dependency wiring map with the DI providers.
    assert dependency_wiring["get_auth_service"] is get_auth_service
    assert "get_user_repository" in dependency_wiring
    assert "get_tenant_repository" in dependency_wiring

    source = inspect.getsource(get_auth_service)
    assert "AuthService(" in source
    assert "user_repo=" in source
    assert "tenant_repo=" in source

    routes_path = Path(__file__).resolve().parents[1] / "routes" / "auth.routes.py"
    tree = ast.parse(routes_path.read_text(encoding="utf-8-sig"))
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            func = node.func
            name = None
            if isinstance(func, ast.Name):
                name = func.id
            elif isinstance(func, ast.Attribute):
                name = func.attr
            assert name not in {
                "AuthService",
                "UserRepository",
                "TenantRepository",
            }, "routes must not instantiate service/repos ad hoc"

    # Constructor requires injected repos (no defaulted repo construction).
    import services

    params = inspect.signature(services.AuthService.__init__).parameters
    assert "user_repo" in params
    assert "tenant_repo" in params
