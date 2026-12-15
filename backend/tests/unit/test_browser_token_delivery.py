"""Exercise the serialized auth responses with synthetic users and no external services."""

import json
import uuid
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, Mock

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from app.config import settings
from app.routers import auth
from app.services.auth import create_refresh_token

USER_ID = uuid.uuid4()
LOGIN = {"email": "test@example.org", "password": "synthetic"}
SRP = {
    "email": LOGIN["email"],
    "session_id": "test",
    "client_public": "01",
    "client_proof": "02",
}


@pytest.fixture
async def client(monkeypatch, request):
    user = SimpleNamespace(
        id=USER_ID,
        tenant_id=uuid.uuid4(),
        email=LOGIN["email"],
        role="admin",
        is_active=True,
        srp_verifier=None,
        hashed_password="test-hash",
        must_upgrade_auth=getattr(request, "param", False),
    )
    result = Mock()
    result.scalar_one_or_none.return_value = user
    if (
        getattr(request.node, "callspec", None)
        and request.node.callspec.params.get("route") == "srp/verify"
    ):
        user.srp_verifier = bytes.fromhex("01")
    db = AsyncMock()
    db.execute.return_value = result
    redis = AsyncMock()
    redis.get.return_value = None
    redis.getdel.return_value = json.dumps(
        {
            "user_id": str(user.id),
            "email": user.email,
            "srp_verifier_hex": "01",
            "server_private": "02",
            "srp_salt_hex": "03",
        }
    )

    app = FastAPI()
    app.include_router(auth.router, prefix="/api")
    app.dependency_overrides[auth.get_admin_db] = lambda: db
    app.dependency_overrides[auth.get_redis] = lambda: redis
    monkeypatch.setattr(settings, "CORS_ORIGINS", "https://test.example")
    monkeypatch.setattr(auth.limiter, "enabled", False)
    monkeypatch.setattr(auth, "verify_password", lambda *args: True)
    monkeypatch.setattr(auth, "get_redis", AsyncMock(return_value=redis))
    monkeypatch.setattr(auth, "srp_verify", AsyncMock(return_value=(True, "proof")))
    monkeypatch.setattr(auth, "get_user_key_set", AsyncMock(return_value=None))
    monkeypatch.setattr(auth, "AdminAsyncSessionLocal", MagicMock())
    monkeypatch.setattr(auth, "log_action", AsyncMock())

    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="https://test.example"
    ) as http:
        yield http


@pytest.mark.parametrize("route,body", [("login", LOGIN), ("srp/verify", SRP)])
@pytest.mark.parametrize(
    "query,headers",
    [
        ("?cookie_only=true", {}),
        ("", {"Origin": "https://test.example"}),
        ("", {"Sec-Fetch-Mode": "cors"}),
    ],
)
async def test_browser_session_keeps_refresh_in_cookie(client, route, body, query, headers):
    login = await client.post(f"/api/auth/{route}{query}", json=body, headers=headers)
    # Refresh with no browser metadata must still keep the cookie out of JSON.
    refresh = await client.post("/api/auth/refresh")
    for response in [login, refresh]:
        assert response.status_code == 200
        assert response.headers["cache-control"] == "no-store"
        assert response.json()["access_token"]
        assert "refresh_token" not in response.json()
        token = response.cookies["refresh_token"]
        assert token and token not in response.text
        header = next(
            h for h in response.headers.get_list("set-cookie") if h.startswith("refresh_token=")
        )
        assert "HttpOnly" in header and "Secure" in header and "Path=/api/auth/refresh" in header


@pytest.mark.parametrize("route,body", [("login", LOGIN), ("srp/verify", SRP)])
async def test_non_browser_api_client_retains_explicit_json_flow(client, route, body):
    login = await client.post(f"/api/auth/{route}", json=body)
    assert login.status_code == 200
    token = login.json()["refresh_token"]
    assert token
    client.cookies.clear()
    refresh = await client.post("/api/auth/refresh", json={"refresh_token": token})
    assert refresh.status_code == 200
    assert refresh.json()["refresh_token"]


async def test_browser_metadata_disables_json_even_on_explicit_refresh(client):
    refresh = await client.post(
        "/api/auth/refresh",
        headers={"Origin": "https://test.example"},
        json={"refresh_token": create_refresh_token(USER_ID)},
    )
    assert refresh.status_code == 200
    assert "refresh_token" not in refresh.json()


@pytest.mark.parametrize("client", [True], indirect=True)
async def test_upgrade_session_has_no_refresh_cookie_or_usable_json_token(client):
    login = await client.post("/api/auth/login", json=LOGIN)
    assert login.status_code == 200
    assert login.json()["auth_upgrade_required"]
    assert not login.json().get("refresh_token")
    assert "refresh_token" not in login.cookies
