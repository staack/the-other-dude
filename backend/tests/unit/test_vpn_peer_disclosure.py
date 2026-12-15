"""Exercise the peer key disclosure boundary with in-memory authorized role fixtures."""

import uuid
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from app.middleware.tenant_context import CurrentUser, get_current_user
from app.models.audit_log import AuditLog
from app.routers import vpn
from app.services import vpn_service


@pytest.fixture
def fixture(monkeypatch):
    tenant = uuid.uuid4()
    actor = CurrentUser(uuid.uuid4(), tenant, "operator")
    db = MagicMock()
    db.commit, db.flush, db.execute = AsyncMock(), AsyncMock(), AsyncMock()
    db.add.side_effect = lambda model: setattr(model, "id", uuid.uuid4())
    pub = "fixture-public"
    config = SimpleNamespace(
        endpoint="router.invalid:51820", server_public_key=pub, subnet="10.10.1.0/24"
    )
    monkeypatch.setattr(vpn.limiter, "enabled", False)
    monkeypatch.setattr(vpn, "set_tenant_context", AsyncMock())
    monkeypatch.setattr(vpn_service, "get_vpn_config", AsyncMock(return_value=config))
    monkeypatch.setattr(vpn_service, "_next_available_ip", AsyncMock(return_value="10.10.1.2/32"))
    monkeypatch.setattr(vpn_service, "_commit_and_sync", db.commit)
    monkeypatch.setattr(
        vpn_service, "encrypt_credentials_transit", AsyncMock(return_value="fixture")
    )
    monkeypatch.setattr(vpn_service, "encrypt_credentials", lambda *args: "fixture-ciphertext")
    monkeypatch.setattr(
        type(vpn_service.settings), "get_encryption_key_bytes", lambda self: b"x" * 32
    )
    private = "fixture-private"
    monkeypatch.setattr(vpn_service, "generate_wireguard_keypair", lambda: (private, pub))
    monkeypatch.setattr(vpn_service, "generate_preshared_key", lambda: "fixture-psk")
    peer = uuid.uuid4()
    export = AsyncMock(
        return_value={
            "peer_private_key": private,
            "peer_public_key": pub,
            "assigned_ip": "10.10.1.2/32",
            "server_public_key": pub,
            "server_endpoint": config.endpoint,
            "allowed_ips": "10.10.1.0/24",
            "routeros_commands": ["fixture-secret-commands"],
        }
    )
    monkeypatch.setattr(vpn_service, "get_peer_config", export)
    app = FastAPI()
    app.include_router(vpn.router)
    app.dependency_overrides[get_current_user] = lambda: actor
    app.dependency_overrides[vpn.get_db] = lambda: db
    client = AsyncClient(transport=ASGITransport(app=app), base_url="http://test")
    return client, tenant, peer, actor, db, export


@pytest.mark.asyncio
@pytest.mark.parametrize("role", ["viewer", "operator", "tenant_admin", "super_admin", "api_key"])
async def test_key_export_role_and_audit(fixture, role):
    client, tenant, peer, actor, db, export = fixture
    actor.role = role
    async with client:
        response = await client.get(f"/tenants/{tenant}/vpn/peers/{peer}/config")
    if role not in {"tenant_admin", "super_admin"}:
        assert response.status_code == 403
        export.assert_not_awaited()
        db.add.assert_not_called()
        return
    assert response.status_code == 200 and response.headers["cache-control"] == "no-store"
    assert response.json()["peer_private_key"] == "fixture-private"
    event = db.add.call_args.args[0]
    assert isinstance(event, AuditLog)
    assert (event.action, event.user_id, event.tenant_id, event.resource_id) == (
        "vpn_peer_key_disclosed",
        actor.user_id,
        tenant,
        str(peer),
    )
    assert event.details is None and event.encrypted_details is None
    db.commit.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize("role", ["operator", "tenant_admin"])
async def test_onboarding_returns_commands_only_with_recorded_entitlement(fixture, role):
    client, tenant, _, actor, db, _ = fixture
    actor.role = role
    async with client:
        response = await client.post(
            f"/tenants/{tenant}/vpn/peers/onboard",
            json={
                "hostname": "fixture-router",
                "username": "fixture",
                "password": "fixture",
            },
        )
    assert response.status_code == 201
    assert response.headers["cache-control"] == "no-store"
    body = response.json()
    events = [call.args[0] for call in db.add.call_args_list if isinstance(call.args[0], AuditLog)]
    if role == "operator":
        assert body["routeros_commands"] == []
        assert "fixture-private" not in response.text and "fixture-psk" not in response.text
        assert events == []
    else:
        assert "fixture-private" in body["routeros_commands"][0]
        assert "fixture-psk" in body["routeros_commands"][1]
        assert len(events) == 1 and events[0].resource_id == body["peer_id"]
    assert body["peer_id"] and body["device_id"]


@pytest.mark.asyncio
async def test_missing_audit_commit_prevents_export(fixture):
    client, tenant, peer, actor, db, _ = fixture
    actor.role = "tenant_admin"
    db.commit.side_effect = RuntimeError("fixture commit failed")
    async with client:
        with pytest.raises(RuntimeError, match="fixture commit failed"):
            await client.get(f"/tenants/{tenant}/vpn/peers/{peer}/config")


def test_public_peer_schema_excludes_credential_fields():
    from app.schemas.vpn import VpnConfigResponse, VpnPeerResponse

    sensitive = {"peer_private_key", "preshared_key", "server_private_key", "routeros_commands"}
    assert sensitive.isdisjoint(VpnConfigResponse.model_fields)
    assert sensitive.isdisjoint(VpnPeerResponse.model_fields)
