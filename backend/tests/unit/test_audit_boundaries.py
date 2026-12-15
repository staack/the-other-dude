"""Regression checks for personal identities, fresh proofs and routing boundaries."""

import hashlib
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from fastapi import HTTPException

from app.config import settings
from app.middleware.rbac import require_human
from app.middleware.tenant_context import CurrentUser
from app.routers import auth, vpn
from app.services.notification_service import _check_destination
from app.services.vpn_service import _approved_peer_routes


async def test_personal_routes_require_human_when_using_privileged_sessions():
    machine = CurrentUser(uuid4(), uuid4(), "api_key", scopes=["devices:read"])
    with pytest.raises(HTTPException, match="403"):
        await require_human(machine)
    human = CurrentUser(uuid4(), machine.tenant_id, "viewer")
    assert await require_human(human) is human
    for route in [*auth.router.routes, *vpn.router.routes]:
        if "current_user" in route.endpoint.__annotations__:
            assert require_human in {d.call for d in route.dependant.dependencies}, route.path


async def test_srp_proof_is_single_use_and_bound_to_account_action_and_verifier():
    user = SimpleNamespace(id=uuid4(), srp_verifier=b"fixture")
    valid_key = f"reauth:{user.id}:change-password:nonce"
    store = {valid_key: hashlib.sha256(user.srp_verifier).hexdigest()}
    redis = AsyncMock()
    redis.getdel.side_effect = lambda key: store.pop(key, None)
    with pytest.raises(HTTPException):
        await auth._require_account_proof(user, "delete-account", "nonce", None, redis)
    await auth._require_account_proof(user, "change-password", "nonce", None, redis)
    with pytest.raises(HTTPException):
        await auth._require_account_proof(user, "change-password", "nonce", None, redis)
    store[valid_key] = hashlib.sha256(b"previous").hexdigest()
    with pytest.raises(HTTPException):
        await auth._require_account_proof(user, "change-password", "nonce", None, redis)


def test_site_routes_are_canonical_and_tenant_owned(monkeypatch):
    tenant, other = uuid4(), uuid4()
    monkeypatch.setenv("TOD_VPN_SITE_ROUTES", json.dumps({str(tenant): ["192.0.2.0/24"]}))
    assert _approved_peer_routes("192.0.2.30/28", tenant) == ["192.0.2.16/28"]
    with pytest.raises(ValueError):
        _approved_peer_routes("192.0.2.30/28", other)
    with pytest.raises(ValueError):
        _approved_peer_routes("invalid", tenant)


def test_notification_allowlist_is_exact_per_tenant(monkeypatch):
    tenant = str(uuid4())
    monkeypatch.setattr(
        settings, "NOTIFICATION_DESTINATIONS", {tenant: ["https://receiver.example"]}
    )
    channel = {
        "tenant_id": tenant,
        "channel_type": "webhook",
        "webhook_url": "https://receiver.example/event",
    }
    _check_destination(channel)
    for change in [
        {"tenant_id": str(uuid4())},
        {"webhook_url": "https://receiver.example:444/event"},
    ]:
        with pytest.raises(ValueError):
            _check_destination({**channel, **change})
