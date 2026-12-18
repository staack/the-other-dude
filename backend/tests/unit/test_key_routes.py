"""Check key access against registered routes without contacting a device or database."""

import re
from pathlib import Path
from uuid import uuid4
from unittest.mock import AsyncMock
from collections import defaultdict

import pytest
from fastapi import HTTPException, Request
from fastapi.routing import iter_route_contexts
from fastapi.security import HTTPAuthorizationCredentials
from fastapi.testclient import TestClient

from app.main import app
from app.database import get_db
from app.middleware import tenant_context
from app.middleware.rbac import KeyScope, route_key_scopes
from app.routers import devices
from app.schemas.device import BulkAddWithProfileResult
from app.services import api_key_service

INDEX = Path(__file__).resolve().parents[3] / "docs/9.15/api-key-routes.md"


def routes():
    for route in iter_route_contexts(app.router.routes):
        if getattr(route, "dependant", None) is not None and route.methods:
            yield route


def scope_index():
    groups = defaultdict(list)
    for route in routes():
        for scope in route_key_scopes(route):
            for method in route.methods:
                groups[scope].append(f"- `{method} {route.path}`")
    lines = [
        "# API key permissions in TOD 9.15",
        "",
        "Use the [agent access guide](../API.md#ai-agent-access) before issuing a key. Only the operations below accept an API key as authorization. Supply the organization UUID of the key for `{tenant_id}`. Other identifiers must belong to that organization. Read and write scopes are independent. Some reads, including firmware status and restore previews, require additional care because of the data returned.",
        "",
    ]
    for scope, entries in sorted(groups.items()):
        lines.extend([f"## {scope}", "", *sorted(entries), ""])
    return "\n".join(lines)


def test_reviewed_key_routes_match_documentation():
    assert INDEX.read_text() == scope_index()


def test_documented_endpoint_examples_match_registered_routes():
    docs = INDEX.parents[1]
    manual = (
        (docs / "API.md").read_text().split("## Endpoint Groups")[1].split("## Health Checks")[0]
    )
    site = (
        (docs / "website/docs.html")
        .read_text()
        .split("<h3>Endpoint Groups</h3>")[1]
        .split("<h3>Health Checks</h3>")[0]
    )
    pattern = r"(GET|POST|PUT|DELETE|PATCH) (/api/[\w{}/.-]+)"
    examples = re.findall(pattern, manual)
    assert examples and examples == re.findall(pattern, site)
    registered = {(method, route.path) for route in routes() for method in route.methods}
    assert not set(examples) - registered


@pytest.fixture
def key(monkeypatch):
    data = {"tenant_id": uuid4(), "user_id": uuid4(), "key_id": uuid4(), "scopes": []}
    monkeypatch.setattr(api_key_service, "validate_api_key", AsyncMock(return_value=data))
    monkeypatch.setattr(tenant_context, "set_tenant_context", AsyncMock())
    return data


@pytest.mark.asyncio
async def test_entire_key_policy(key):
    credentials = HTTPAuthorizationCredentials(scheme="Bearer", credentials="mktp_fixture")
    for route in routes():
        required = route_key_scopes(route)
        params = {"tenant_id": str(key["tenant_id"])} if "{tenant_id}" in route.path else {}
        request = Request({"type": "http", "route": route, "path_params": params})

        async def authorize():
            return await tenant_context.get_current_user(request, credentials, None, AsyncMock())

        key["scopes"] = sorted(api_key_service.ALLOWED_SCOPES - required)
        with pytest.raises(HTTPException) as exc:
            await authorize()
        assert exc.value.status_code == 403, route.path
        if not required:
            continue
        key["scopes"] = sorted(required)
        user = await authorize()
        assert user.is_api_key and user.tenant_id == key["tenant_id"]
        # Exercise every role dependency too. A scope can pass while a second
        # dependency rejects the key, as happened with device enrollment.
        for dep in route.dependant.dependencies:
            if dep.call in (get_db, tenant_context.get_current_user):
                continue
            assert isinstance(dep.call, KeyScope) or dep.call.__module__ == "app.middleware.rbac", (
                route.path
            )
            await dep.call(current_user=user)
        if params:
            params["tenant_id"] = str(uuid4())
            with pytest.raises(HTTPException) as exc:
                await authorize()
            assert exc.value.status_code == 403


@pytest.fixture
def client():
    async def fake_db():
        yield AsyncMock()

    old = app.dependency_overrides.copy()
    app.dependency_overrides[get_db] = fake_db
    try:
        # Skip the real lifespan, including NATS and the scheduler.
        yield TestClient(app)
    finally:
        app.dependency_overrides.clear()
        app.dependency_overrides.update(old)


def test_bulk_enrollment_bearer_and_boundaries(client, key, monkeypatch):
    monkeypatch.setattr(devices.limiter, "enabled", False)
    result = BulkAddWithProfileResult(
        total=1, succeeded=1, failed=0, results=[dict(ip_address="192.0.2.3", success=True)]
    )
    enroll = AsyncMock(return_value=result)
    monkeypatch.setattr(devices.device_service, "bulk_add_with_profile", enroll)
    monkeypatch.setattr(devices, "log_action", AsyncMock())
    base = f"/api/tenants/{key['tenant_id']}"
    body = {
        "credential_profile_id": str(uuid4()),
        "devices": [{"ip_address": "192.0.2.3", "hostname": "demo"}],
    }
    headers = {"Authorization": "Bearer mktp_fixture"}

    def submit(org):
        return client.post(org + "/devices/bulk", headers=headers, json=body)

    key["scopes"] = ["devices:read"]
    assert submit(base).status_code == 403
    key["scopes"] = ["devices:write"]
    assert submit(f"/api/tenants/{uuid4()}").status_code == 403
    enroll.assert_not_awaited()
    response = submit(base)
    assert response.status_code == 200, response.text
    assert response.json()["succeeded"] == 1
    enroll.assert_awaited_once()
    assert enroll.await_args.kwargs["user_id"] == key["user_id"]
    assert client.get(base + "/devices", headers=headers).status_code == 403
    key["scopes"] = sorted(api_key_service.ALLOWED_SCOPES)
    assert client.delete(base + "/devices/" + str(uuid4()), headers=headers).status_code == 403
    assert client.get(base + "/api-keys", headers=headers).status_code == 403
    assert client.get(base + "/vpn", headers=headers).status_code == 403
    assert client.get(base + "/devices", headers={"X-API-Key": "mktp_fixture"}).status_code == 401
    monkeypatch.setattr(api_key_service, "validate_api_key", AsyncMock(return_value=None))
    assert client.get(base + "/devices", headers=headers).status_code == 401


if __name__ == "__main__":
    INDEX.write_text(scope_index())
