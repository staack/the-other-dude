"""Certificate pinning state in the API (TOD-SEC-001).

The poller decides whether a router's certificate matches its pin; the API
only hears about it through the device status event. These tests cover what
the API does with that event: the changed-certificate state on the device, its
own alert instead of the offline one, and the audit entry for a first-use pin.
"""

import json
import uuid
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from app.models.device import Device
from app.services import alert_evaluator, nats_subscriber
from app.services import device as device_service

OLD = "aa" * 32
NEW = "bb" * 32
NEW_CERT = "cc" * 32
SSH = "SHA256:5K3fOrK0examplehostkeyfingerprint"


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
    )
    values.update(overrides)
    return Device(**values)


def test_device_response_carries_the_state_the_device_page_shows():
    device = _device(
        status="offline",
        api_port=8728,
        api_ssl_port=8729,
        tls_mode="auto",
        device_type="routeros",
        created_at=datetime(2026, 1, 1, tzinfo=timezone.utc),
    )
    device.tag_assignments = []
    device.group_memberships = []
    device.site = None
    device.sector = None

    response = device_service._build_device_response(device)

    assert response.status == "offline"
    assert response.poll_error_kind == "certificate_changed"
    assert response.tls_pin_fingerprint == OLD
    assert response.tls_observed_fingerprint == NEW
    assert response.tls_observed_cert_fingerprint == NEW_CERT
    assert response.ssh_host_key_fingerprint == SSH


class _Session:
    """Stands in for the admin session of the status subscriber."""

    def __init__(self, row):
        self.row = row
        self.statements = []

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    async def execute(self, statement, params=None):
        self.statements.append((str(statement), params))
        result = MagicMock()
        result.fetchone.return_value = self.row
        return result

    async def commit(self):
        pass


@pytest.fixture
def status_event(monkeypatch):
    calls = SimpleNamespace(
        offline=AsyncMock(),
        online=AsyncMock(),
        changed=AsyncMock(),
        resolved=AsyncMock(),
        audit=AsyncMock(),
        session=None,
    )
    monkeypatch.setattr(alert_evaluator, "evaluate_offline", calls.offline)
    monkeypatch.setattr(alert_evaluator, "evaluate_online", calls.online)
    monkeypatch.setattr(alert_evaluator, "evaluate_certificate_changed", calls.changed)
    monkeypatch.setattr(alert_evaluator, "resolve_certificate_changed", calls.resolved)
    from app.services import audit_service

    monkeypatch.setattr(audit_service, "log_action", calls.audit)

    async def deliver(payload, row):
        calls.session = _Session(row)
        monkeypatch.setattr(nats_subscriber, "AdminAsyncSessionLocal", lambda: calls.session)
        msg = MagicMock()
        msg.data = json.dumps(payload).encode()
        msg.ack = AsyncMock()
        msg.nak = AsyncMock()
        await nats_subscriber.on_device_status(msg)
        msg.ack.assert_awaited_once()
        return calls

    return deliver


def _event(**fields):
    return {
        "device_id": str(uuid.uuid4()),
        "tenant_id": str(uuid.uuid4()),
        "last_seen": "2026-12-19T07:00:00Z",
        **fields,
    }


async def test_certificate_changed_event_raises_its_own_alert(status_event):
    now = datetime.now(timezone.utc)
    payload = _event(
        status="offline",
        error_kind="certificate_changed",
        tls_pinned_fingerprint=OLD,
        tls_observed_fingerprint=NEW,
        tls_observed_cert_fingerprint=NEW_CERT,
    )

    calls = await status_event(payload, (None, now))

    params = calls.session.statements[0][1]
    assert params["status"] == "offline"
    assert params["cert_changed"] is True
    assert (params["tls_pinned"], params["tls_observed"]) == (OLD, NEW)
    calls.changed.assert_awaited_once_with(payload["device_id"], payload["tenant_id"], NEW_CERT)
    # Not an outage: the offline alert is not raised for it.
    calls.offline.assert_not_awaited()


async def test_late_event_about_a_replaced_pin_raises_nothing(status_event):
    """The UPDATE leaves the row unmarked when the event's pin is no longer the pin."""
    payload = _event(
        status="offline",
        error_kind="certificate_changed",
        tls_pinned_fingerprint=OLD,
        tls_observed_fingerprint=NEW,
    )

    calls = await status_event(payload, (None, None))

    calls.changed.assert_not_awaited()
    calls.offline.assert_not_awaited()


async def test_plain_offline_event_is_unchanged(status_event):
    calls = await status_event(_event(status="offline"), (None, None))

    assert calls.session.statements[0][1]["cert_changed"] is False
    calls.offline.assert_awaited_once()
    calls.changed.assert_not_awaited()


async def test_certificate_changed_without_fingerprints_is_treated_as_offline(status_event):
    calls = await status_event(
        _event(status="offline", error_kind="certificate_changed"), (None, None)
    )

    assert calls.session.statements[0][1]["cert_changed"] is False
    calls.offline.assert_awaited_once()


async def test_online_after_a_certificate_change_resolves_the_alert(status_event):
    payload = _event(status="online")

    calls = await status_event(payload, (datetime.now(timezone.utc), None))

    calls.resolved.assert_awaited_once_with(payload["device_id"])
    calls.online.assert_awaited_once()
    calls.audit.assert_not_awaited()


async def test_first_use_pin_is_written_to_the_audit_log(status_event):
    payload = _event(
        status="online", tls_new_pin_fingerprint=NEW, tls_new_pin_cert_fingerprint=NEW_CERT
    )

    calls = await status_event(payload, (None, None))

    calls.resolved.assert_not_awaited()
    calls.audit.assert_awaited_once()
    call = calls.audit.await_args
    assert call.args[1] == payload["tenant_id"]
    assert call.args[2] is None  # written by the system, not a user
    assert call.args[3] == "device_tls_pin_recorded"
    assert call.kwargs["details"] == {
        "source": "first_use",
        "fingerprint": NEW,
        "certificate_sha256": NEW_CERT,
    }


async def test_certificate_alert_is_critical_and_raised_once(monkeypatch):
    created = AsyncMock(return_value={"id": "1"})
    monkeypatch.setattr(alert_evaluator, "_create_alert_event", created)
    monkeypatch.setattr(alert_evaluator, "_get_device_hostname", AsyncMock(return_value="r-a"))
    monkeypatch.setattr(alert_evaluator, "_get_channels_for_tenant", AsyncMock(return_value=[]))
    open_alert = AsyncMock(return_value=False)
    monkeypatch.setattr(alert_evaluator, "_has_open_alert", open_alert)

    await alert_evaluator.evaluate_certificate_changed("dev", "tenant", NEW_CERT)

    kwargs = created.await_args.kwargs
    assert kwargs["severity"] == "critical" and kwargs["status"] == "firing"
    assert kwargs["metric"] == "certificate_changed" and kwargs["rule_id"] is None
    assert "r-a" in kwargs["message"] and NEW_CERT in kwargs["message"]
    assert "No login was sent" in kwargs["message"]

    open_alert.return_value = True
    await alert_evaluator.evaluate_certificate_changed("dev", "tenant", NEW_CERT)
    assert created.await_count == 1
