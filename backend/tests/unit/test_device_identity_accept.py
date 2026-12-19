"""Accepting a device's new identity (TOD-SEC-001).

TOD pins a router's RouterOS API certificate and SSH host key on first use
and refuses to send credentials to a different one. The accept endpoint is
the only way to replace a pin, so who may call it matters as much as what it
does: an operator of the owning organization, signed in, never an API key.
"""

import uuid
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import HTTPException
from fastapi.routing import iter_route_contexts
from fastapi.testclient import TestClient

from app.database import get_db
from app.main import app
from app.middleware import tenant_context
from app.middleware.rbac import route_key_scopes
from app.middleware.tenant_context import CurrentUser, get_current_user
from app.models.device import Device
from app.routers import devices
from app.schemas.device import DeviceIdentityAccept
from app.services import alert_evaluator, api_key_service
from app.services import device as device_service

OLD = "aa" * 32
NEW = "bb" * 32
NEW_CERT = "cc" * 32
SSH = "SHA256:5K3fOrK0examplehostkeyfingerprint"
SSH_NEW = "SHA256:k81TZ4zLexamplechangedhostkeyprint"


def _path(tenant_id, device_id=None):
    return f"/api/tenants/{tenant_id}/devices/{device_id or uuid.uuid4()}/accept-identity"


@pytest.fixture
def accept(monkeypatch):
    """The endpoint with the service, audit and alert calls replaced."""
    monkeypatch.setattr(devices.limiter, "enabled", False)
    service = AsyncMock(
        return_value={
            "tls_certificate": {"old": OLD, "new": NEW},
            "ssh_host_key": None,
        }
    )
    audit = AsyncMock()
    resolve = AsyncMock()
    monkeypatch.setattr(devices.device_service, "accept_device_identity", service)
    monkeypatch.setattr(devices, "log_action", audit)
    monkeypatch.setattr(alert_evaluator, "resolve_certificate_changed", resolve)
    return SimpleNamespace(service=service, audit=audit, resolve=resolve)


@pytest.fixture
def client():
    db = AsyncMock()

    async def fake_db():
        yield db

    old = app.dependency_overrides.copy()
    app.dependency_overrides[get_db] = fake_db
    try:
        # No lifespan: no NATS, no scheduler.
        test_client = TestClient(app)
        test_client.db = db
        yield test_client
    finally:
        app.dependency_overrides.clear()
        app.dependency_overrides.update(old)


def _sign_in(role, tenant_id):
    user = CurrentUser(user_id=uuid.uuid4(), tenant_id=tenant_id, role=role)
    app.dependency_overrides[get_current_user] = lambda: user
    return user


# ---------------------------------------------------------------------------
# Who may call it
# ---------------------------------------------------------------------------


def test_viewer_is_refused(client, accept):
    tenant_id = uuid.uuid4()
    _sign_in("viewer", tenant_id)

    response = client.post(_path(tenant_id), json={})

    assert response.status_code == 403
    accept.service.assert_not_awaited()
    accept.audit.assert_not_awaited()


@pytest.mark.parametrize("role", ["operator", "tenant_admin"])
def test_operator_and_above_of_the_organization_may_accept(client, accept, role):
    tenant_id = uuid.uuid4()
    device_id = uuid.uuid4()
    _sign_in(role, tenant_id)

    response = client.post(_path(tenant_id, device_id), json={})

    assert response.status_code == 200, response.text
    assert response.json() == {
        "device_id": str(device_id),
        "tls_certificate": {"old": OLD, "new": NEW},
        "ssh_host_key": None,
    }
    kwargs = accept.service.await_args.kwargs
    assert kwargs["tenant_id"] == tenant_id and kwargs["device_id"] == device_id
    # The body's defaults: the certificate, not the host key.
    assert kwargs["tls_certificate"] is True and kwargs["ssh_host_key"] is False


def test_operator_of_another_organization_is_refused(client, accept):
    _sign_in("operator", uuid.uuid4())

    response = client.post(_path(uuid.uuid4()), json={})

    assert response.status_code == 403
    accept.service.assert_not_awaited()
    accept.audit.assert_not_awaited()


def test_request_without_credentials_is_refused(client, accept):
    response = client.post(_path(uuid.uuid4()), json={})

    assert response.status_code == 401
    accept.service.assert_not_awaited()


def _accept_route():
    for route in iter_route_contexts(app.router.routes):
        if getattr(route, "path", "").endswith("/accept-identity"):
            return route
    raise AssertionError("accept-identity route is not registered")


def test_route_declares_no_api_key_scope():
    """A route without a KeyScope is closed to every API key."""
    assert route_key_scopes(_accept_route()) == set()


def test_api_key_is_refused_whatever_its_scopes(client, accept, monkeypatch):
    tenant_id = uuid.uuid4()
    key = {
        "tenant_id": tenant_id,
        "user_id": uuid.uuid4(),
        "key_id": uuid.uuid4(),
        "scopes": sorted(api_key_service.ALLOWED_SCOPES),
    }
    monkeypatch.setattr(api_key_service, "validate_api_key", AsyncMock(return_value=key))
    monkeypatch.setattr(tenant_context, "set_tenant_context", AsyncMock())
    headers = {"Authorization": "Bearer mktp_fixture"}

    response = client.post(_path(tenant_id), headers=headers, json={})

    assert response.status_code == 403, response.text
    assert "user session" in response.json()["detail"]
    accept.service.assert_not_awaited()
    accept.audit.assert_not_awaited()

    # An unknown key does not get as far as the scope check.
    monkeypatch.setattr(api_key_service, "validate_api_key", AsyncMock(return_value=None))
    assert client.post(_path(tenant_id), headers=headers, json={}).status_code == 401
    accept.service.assert_not_awaited()


# ---------------------------------------------------------------------------
# What it records
# ---------------------------------------------------------------------------


def test_accept_writes_an_audit_entry_with_old_and_new_fingerprints(client, accept):
    tenant_id = uuid.uuid4()
    device_id = uuid.uuid4()
    user = _sign_in("operator", tenant_id)
    accept.service.return_value = {
        "tls_certificate": {"old": OLD, "new": NEW},
        "ssh_host_key": {"old": SSH, "new": SSH_NEW},
    }

    response = client.post(
        _path(tenant_id, device_id),
        json={
            "tls_certificate": True,
            "ssh_host_key": True,
            "expected_tls_fingerprint": NEW,
            "expected_ssh_fingerprint": SSH_NEW,
        },
    )

    assert response.status_code == 200, response.text
    assert response.json()["ssh_host_key"] == {"old": SSH, "new": SSH_NEW}
    assert accept.service.await_args.kwargs["expected_tls_fingerprint"] == NEW
    assert accept.service.await_args.kwargs["expected_ssh_fingerprint"] == SSH_NEW
    accept.audit.assert_awaited_once()
    call = accept.audit.await_args
    assert call.args[1] == tenant_id
    assert call.args[2] == user.user_id
    assert call.args[3] == "device_identity_accept"
    assert call.kwargs["device_id"] == device_id
    assert call.kwargs["resource_id"] == str(device_id)
    # Written in the transaction that changes the pin, before it commits.
    assert call.kwargs["transactional"] is True
    assert call.kwargs["details"] == {
        "tls_certificate": {"old_fingerprint": OLD, "new_fingerprint": NEW},
        "ssh_host_key": {"old_fingerprint": SSH, "new_fingerprint": SSH_NEW},
    }
    client.db.commit.assert_awaited()
    accept.resolve.assert_awaited_once_with(str(device_id))


def test_host_key_only_leaves_the_certificate_alert_alone(client, accept):
    tenant_id = uuid.uuid4()
    _sign_in("operator", tenant_id)
    accept.service.return_value = {
        "tls_certificate": None,
        "ssh_host_key": {"old": SSH, "new": SSH_NEW},
    }

    response = client.post(
        _path(tenant_id),
        json={"tls_certificate": False, "ssh_host_key": True, "expected_ssh_fingerprint": SSH_NEW},
    )

    assert response.status_code == 200, response.text
    assert accept.audit.await_args.kwargs["details"] == {
        "ssh_host_key": {"old_fingerprint": SSH, "new_fingerprint": SSH_NEW}
    }
    accept.resolve.assert_not_awaited()


def test_a_host_key_cannot_be_accepted_without_naming_it(client, accept):
    """ "Accept whatever is there" is the hole this closes: the request has to
    carry the fingerprint the operator compared."""
    tenant_id = uuid.uuid4()
    _sign_in("operator", tenant_id)

    for body in (
        {"tls_certificate": False, "ssh_host_key": True},
        {"tls_certificate": False, "ssh_host_key": True, "expected_ssh_fingerprint": ""},
        {"tls_certificate": True, "ssh_host_key": True, "expected_tls_fingerprint": NEW},
    ):
        response = client.post(_path(tenant_id), json=body)
        assert response.status_code == 422, (body, response.text)

    accept.service.assert_not_awaited()
    accept.audit.assert_not_awaited()


def test_nothing_selected_is_a_validation_error(client, accept):
    tenant_id = uuid.uuid4()
    _sign_in("operator", tenant_id)

    response = client.post(_path(tenant_id), json={"tls_certificate": False, "ssh_host_key": False})

    assert response.status_code == 422
    accept.service.assert_not_awaited()
    with pytest.raises(ValueError):
        DeviceIdentityAccept(tls_certificate=False, ssh_host_key=False)


# ---------------------------------------------------------------------------
# What it changes
# ---------------------------------------------------------------------------


def _db_returning(device):
    result = MagicMock()
    result.scalar_one_or_none.return_value = device
    db = AsyncMock()
    db.execute.return_value = result
    return db


def _device(**overrides):
    values = dict(
        id=uuid.uuid4(),
        tenant_id=uuid.uuid4(),
        hostname="r-a",
        ip_address="192.0.2.1",
        tls_pin_fingerprint=OLD,
        tls_pin_first_seen=datetime(2026, 1, 1, tzinfo=timezone.utc),
        tls_observed_fingerprint=NEW,
        tls_observed_cert_fingerprint=NEW_CERT,
        tls_cert_changed_at=datetime(2026, 12, 19, tzinfo=timezone.utc),
        ssh_host_key_fingerprint=SSH,
        ssh_host_key_first_seen=datetime(2026, 1, 1, tzinfo=timezone.utc),
        ssh_host_key_last_verified=datetime(2026, 12, 1, tzinfo=timezone.utc),
        ssh_host_key_observed_fingerprint=SSH_NEW,
        ssh_host_key_changed_at=datetime(2026, 12, 19, tzinfo=timezone.utc),
    )
    values.update(overrides)
    return Device(**values)


async def test_accepting_the_certificate_pins_what_the_device_presents():
    device = _device()
    assert device.poll_error_kind == "certificate_changed"

    changed = await device_service.accept_device_identity(
        _db_returning(device),
        device.tenant_id,
        device.id,
        tls_certificate=True,
        ssh_host_key=False,
        expected_tls_fingerprint=NEW,
    )

    assert changed == {"tls_certificate": {"old": OLD, "new": NEW}, "ssh_host_key": None}
    assert device.tls_pin_fingerprint == NEW
    assert device.tls_pin_first_seen > datetime(2026, 12, 1, tzinfo=timezone.utc)
    assert device.tls_observed_fingerprint is None
    assert device.tls_observed_cert_fingerprint is None
    assert device.tls_cert_changed_at is None
    assert device.poll_error_kind is None
    # Not asked for, not touched.
    assert device.ssh_host_key_fingerprint == SSH


async def test_a_certificate_other_than_the_one_shown_is_not_accepted():
    device = _device(tls_observed_fingerprint="dd" * 32)

    with pytest.raises(HTTPException) as exc:
        await device_service.accept_device_identity(
            _db_returning(device),
            device.tenant_id,
            device.id,
            tls_certificate=True,
            ssh_host_key=True,
            expected_tls_fingerprint=NEW,
            expected_ssh_fingerprint=SSH_NEW,
        )

    assert exc.value.status_code == 409
    assert device.tls_pin_fingerprint == OLD
    assert device.tls_cert_changed_at is not None
    assert device.ssh_host_key_fingerprint == SSH
    assert device.ssh_host_key_observed_fingerprint == SSH_NEW


async def test_without_an_observed_certificate_the_pin_is_cleared():
    device = _device(
        tls_observed_fingerprint=None, tls_observed_cert_fingerprint=None, tls_cert_changed_at=None
    )

    changed = await device_service.accept_device_identity(
        _db_returning(device), device.tenant_id, device.id, tls_certificate=True, ssh_host_key=False
    )

    assert changed["tls_certificate"] == {"old": OLD, "new": None}
    assert device.tls_pin_fingerprint is None
    assert device.tls_pin_first_seen is None


async def test_accepting_the_host_key_pins_the_key_that_was_shown():
    device = _device()

    changed = await device_service.accept_device_identity(
        _db_returning(device),
        device.tenant_id,
        device.id,
        tls_certificate=False,
        ssh_host_key=True,
        expected_ssh_fingerprint=SSH_NEW,
    )

    assert changed == {"tls_certificate": None, "ssh_host_key": {"old": SSH, "new": SSH_NEW}}
    # Pinned, not cleared: the next connection is checked against this key
    # instead of trusting whatever it sees.
    assert device.ssh_host_key_fingerprint == SSH_NEW
    assert device.ssh_host_key_first_seen is not None
    assert device.ssh_host_key_first_seen.year == datetime.now(timezone.utc).year
    assert device.ssh_host_key_last_verified is None
    assert device.ssh_host_key_observed_fingerprint is None
    assert device.ssh_host_key_changed_at is None
    assert device.tls_pin_fingerprint == OLD
    assert device.tls_cert_changed_at is not None


async def test_a_host_key_other_than_the_one_shown_is_not_accepted():
    """The device presented yet another key after the page was loaded."""
    device = _device(ssh_host_key_observed_fingerprint="SHA256:athirdkeynobodylookedat")

    for tls_certificate in (False, True):
        with pytest.raises(HTTPException) as exc:
            await device_service.accept_device_identity(
                _db_returning(device),
                device.tenant_id,
                device.id,
                tls_certificate=tls_certificate,
                ssh_host_key=True,
                expected_tls_fingerprint=NEW,
                expected_ssh_fingerprint=SSH_NEW,
            )
        assert exc.value.status_code == 409

    assert device.ssh_host_key_fingerprint == SSH
    assert device.ssh_host_key_observed_fingerprint == "SHA256:athirdkeynobodylookedat"
    # Refused as a whole: the certificate half of the request changed nothing.
    assert device.tls_pin_fingerprint == OLD
    assert device.tls_observed_fingerprint == NEW


async def test_without_a_recorded_host_key_there_is_nothing_to_accept():
    """The pin is never cleared: that would trust whatever answers next."""
    device = _device(ssh_host_key_observed_fingerprint=None, ssh_host_key_changed_at=None)

    for expected in (SSH_NEW, SSH, None):
        with pytest.raises(HTTPException) as exc:
            await device_service.accept_device_identity(
                _db_returning(device),
                device.tenant_id,
                device.id,
                tls_certificate=False,
                ssh_host_key=True,
                expected_ssh_fingerprint=expected,
            )
        assert exc.value.status_code == 409

    assert device.ssh_host_key_fingerprint == SSH


async def test_unknown_device_is_not_found_and_the_query_is_tenant_scoped():
    db = _db_returning(None)
    tenant_id = uuid.uuid4()

    with pytest.raises(HTTPException) as exc:
        await device_service.accept_device_identity(
            db, tenant_id, uuid.uuid4(), tls_certificate=True, ssh_host_key=False
        )

    assert exc.value.status_code == 404
    statement = str(db.execute.await_args.args[0])
    assert "devices.tenant_id" in statement and "FOR UPDATE" in statement
