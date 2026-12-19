"""Certificate pinning against the real schema (revision 050, TOD-SEC-001).

Checks what the unit tests cannot: that the poller login may write the pin and
nothing else on the device row, that a pin is written once, that the status
subscriber's SQL does what its unit tests assume, and that the accept endpoint
changes the row and leaves an audit entry under row-level security.
"""

import uuid

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession

pytestmark = pytest.mark.integration

OLD = "aa" * 32
NEW = "bb" * 32
NEW_CERT = "cc" * 32

# The statement the poller runs (poller/internal/store/devices.go, RecordTLSPin).
RECORD_PIN = text("""
    WITH pinned AS (
        UPDATE devices
        SET tls_pin_fingerprint = :fp, tls_pin_first_seen = NOW()
        WHERE id = :id AND (tls_pin_fingerprint IS NULL OR tls_pin_fingerprint = '')
        RETURNING tls_pin_fingerprint
    )
    SELECT COALESCE(
        (SELECT tls_pin_fingerprint FROM pinned),
        (SELECT tls_pin_fingerprint FROM devices WHERE id = :id)
    )
""")


async def test_poller_may_write_the_pin_columns_and_no_others(admin_engine):
    async with admin_engine.connect() as db:
        row = (
            await db.execute(
                text("""
            SELECT
                has_column_privilege('poller_user', 'devices', 'tls_pin_fingerprint', 'UPDATE') AS pin,
                has_column_privilege('poller_user', 'devices', 'tls_pin_first_seen', 'UPDATE') AS seen,
                has_column_privilege('poller_user', 'devices', 'tls_observed_fingerprint', 'UPDATE') AS observed,
                has_column_privilege('poller_user', 'devices', 'tls_cert_changed_at', 'UPDATE') AS changed,
                has_column_privilege('poller_user', 'devices', 'tls_mode', 'UPDATE') AS mode,
                has_table_privilege('poller_user', 'devices', 'UPDATE') AS whole_table,
                has_table_privilege('poller_user', 'devices', 'SELECT') AS can_read
        """)
            )
        ).one()
    assert row.pin and row.seen and row.can_read
    assert not any((row.observed, row.changed, row.mode, row.whole_table))


async def test_poller_pins_once_and_cannot_mark_a_certificate_accepted(
    admin_engine, admin_session, create_test_tenant, create_test_device
):
    tenant = await create_test_tenant(admin_session)
    device = await create_test_device(admin_session, tenant.id)
    await admin_session.commit()

    async with AsyncSession(admin_engine) as session:
        await session.execute(text("SET LOCAL ROLE poller_user"))
        first = (await session.execute(RECORD_PIN, {"fp": OLD, "id": device.id})).scalar_one()
        second = (await session.execute(RECORD_PIN, {"fp": NEW, "id": device.id})).scalar_one()
        assert (first, second) == (OLD, OLD), "a second key must not replace the pin"
        await session.commit()

    async with AsyncSession(admin_engine) as session:
        await session.execute(text("SET LOCAL ROLE poller_user"))
        with pytest.raises(DBAPIError, match="permission denied"):
            await session.execute(
                text("UPDATE devices SET tls_observed_fingerprint = NULL WHERE id = :id"),
                {"id": device.id},
            )
        await session.rollback()


async def _mark_changed(admin_session, device_id):
    await admin_session.execute(
        text("""
            UPDATE devices SET status = 'offline', tls_pin_fingerprint = :old,
                tls_pin_first_seen = NOW() - interval '30 days',
                tls_observed_fingerprint = :new, tls_observed_cert_fingerprint = :cert,
                tls_cert_changed_at = NOW(), ssh_host_key_fingerprint = 'SHA256:old',
                ssh_host_key_observed_fingerprint = 'SHA256:new',
                ssh_host_key_changed_at = NOW()
            WHERE id = :id
        """),
        {"old": OLD, "new": NEW, "cert": NEW_CERT, "id": device_id},
    )
    await admin_session.commit()


async def test_operator_accepts_and_the_audit_log_has_the_entry(
    client, auth_headers_factory, admin_session, create_test_device
):
    auth = await auth_headers_factory(admin_session, role="operator")
    tenant_id = auth["tenant_id"]
    device = await create_test_device(admin_session, uuid.UUID(tenant_id))
    await _mark_changed(admin_session, device.id)
    base = f"/api/tenants/{tenant_id}/devices/{device.id}"

    shown = (await client.get(base, headers=auth["headers"])).json()
    assert shown["status"] == "offline"
    assert shown["poll_error_kind"] == "certificate_changed"
    assert shown["tls_pin_fingerprint"] == OLD
    assert shown["tls_observed_fingerprint"] == NEW
    assert shown["tls_observed_cert_fingerprint"] == NEW_CERT

    # Somebody accepting a fingerprint other than the one presented is refused.
    stale = await client.post(
        base + "/accept-identity",
        headers=auth["headers"],
        json={"expected_tls_fingerprint": "dd" * 32},
    )
    assert stale.status_code == 409, stale.text

    resp = await client.post(
        base + "/accept-identity",
        headers=auth["headers"],
        json={
            "tls_certificate": True,
            "ssh_host_key": True,
            "expected_tls_fingerprint": NEW,
            "expected_ssh_fingerprint": "SHA256:new",
        },
    )
    assert resp.status_code == 200, resp.text
    assert resp.json() == {
        "device_id": str(device.id),
        "tls_certificate": {"old": OLD, "new": NEW},
        "ssh_host_key": {"old": "SHA256:old", "new": "SHA256:new"},
    }

    row = (
        await admin_session.execute(
            text("""
                SELECT tls_pin_fingerprint, tls_observed_fingerprint,
                       tls_observed_cert_fingerprint, tls_cert_changed_at,
                       ssh_host_key_fingerprint
                FROM devices WHERE id = :id
            """),
            {"id": device.id},
        )
    ).one()
    # Both identities are pinned to what was shown; neither is left open.
    assert tuple(row) == (NEW, None, None, None, "SHA256:new")

    audit = (
        await admin_session.execute(
            text("""
                SELECT user_id::text, action, resource_type, resource_id, device_id::text,
                       details, encrypted_details
                FROM audit_logs WHERE tenant_id = :tenant AND action = 'device_identity_accept'
            """),
            {"tenant": tenant_id},
        )
    ).all()
    assert len(audit) == 1, "exactly one entry: the refused attempt changed nothing"
    entry = audit[0]
    assert entry[0] == auth["user_id"]
    assert (entry[2], entry[3], entry[4]) == ("device", str(device.id), str(device.id))
    # Details are stored encrypted when Transit is available; otherwise the
    # entry says they were omitted. Either way the event itself is recorded.
    assert entry[6] or entry[5] == {"details_omitted": "encryption_unavailable"}

    after = (await client.get(base, headers=auth["headers"])).json()
    assert after["poll_error_kind"] is None and after["tls_pin_fingerprint"] == NEW


async def test_viewer_and_other_organizations_cannot_accept(
    client, auth_headers_factory, admin_session, create_test_device
):
    owner = await auth_headers_factory(admin_session, role="operator")
    viewer = await auth_headers_factory(
        admin_session, role="viewer", existing_tenant_id=uuid.UUID(owner["tenant_id"])
    )
    outsider = await auth_headers_factory(admin_session, role="tenant_admin")
    device = await create_test_device(admin_session, uuid.UUID(owner["tenant_id"]))
    await _mark_changed(admin_session, device.id)

    own_path = f"/api/tenants/{owner['tenant_id']}/devices/{device.id}/accept-identity"
    assert (await client.post(own_path, headers=viewer["headers"], json={})).status_code == 403
    # Another organization's admin: refused on the owner's path, and the device
    # does not exist on their own.
    assert (await client.post(own_path, headers=outsider["headers"], json={})).status_code == 403
    foreign_path = f"/api/tenants/{outsider['tenant_id']}/devices/{device.id}/accept-identity"
    assert (
        await client.post(foreign_path, headers=outsider["headers"], json={})
    ).status_code == 404
    assert (await client.post(own_path, json={})).status_code == 401

    pin = (
        await admin_session.execute(
            text("SELECT tls_pin_fingerprint FROM devices WHERE id = :id"), {"id": device.id}
        )
    ).scalar_one()
    assert pin == OLD
    count = (
        await admin_session.execute(
            text("SELECT count(*) FROM audit_logs WHERE action = 'device_identity_accept'")
        )
    ).scalar_one()
    assert count == 0


# ---------------------------------------------------------------------------
# The status subscriber, with its real SQL
# ---------------------------------------------------------------------------


class _Msg:
    def __init__(self, payload):
        import json

        self.data = json.dumps(payload).encode()
        self.acked = False
        self.naked = False

    async def ack(self):
        self.acked = True

    async def nak(self):
        self.naked = True


async def _deliver(payload):
    from app.services import nats_subscriber

    msg = _Msg(payload)
    await nats_subscriber.on_device_status(msg)
    assert msg.acked and not msg.naked, "the status event was not processed"


async def _state(admin_session, device_id):
    row = (
        await admin_session.execute(
            text("""
                SELECT status, tls_pin_fingerprint, tls_observed_fingerprint,
                       tls_observed_cert_fingerprint, tls_cert_changed_at IS NOT NULL
                FROM devices WHERE id = :id
            """),
            {"id": device_id},
        )
    ).one()
    return tuple(row)


async def _alerts(admin_session, device_id):
    rows = await admin_session.execute(
        text("""
            SELECT metric, status, severity, message FROM alert_events
            WHERE device_id = :id ORDER BY fired_at
        """),
        {"id": device_id},
    )
    return [tuple(r) for r in rows.all()]


@pytest.fixture
async def pinned_device(
    admin_session, create_test_tenant, create_test_device, test_app, monkeypatch
):
    """A device pinned to OLD. test_app is requested for its teardown, which
    closes the application's own pooled sessions on this test's loop."""
    from unittest.mock import AsyncMock

    from app.services import alert_evaluator

    # The ordinary offline/online alerts are not under test here, and they
    # reach for Redis and the notification queue.
    monkeypatch.setattr(alert_evaluator, "evaluate_offline", AsyncMock())
    monkeypatch.setattr(alert_evaluator, "evaluate_online", AsyncMock())
    # No message bus in this test: capture what the alert would publish.
    published = AsyncMock()
    monkeypatch.setattr(alert_evaluator, "publish_event", published)
    tenant = await create_test_tenant(admin_session)
    device = await create_test_device(admin_session, tenant.id, hostname="r-pin")
    await admin_session.execute(
        text("UPDATE devices SET tls_pin_fingerprint = :pin WHERE id = :id"),
        {"pin": OLD, "id": device.id},
    )
    await admin_session.commit()
    return {
        "device_id": str(device.id),
        "tenant_id": str(tenant.id),
        "id": device.id,
        "published": published,
    }


async def test_status_events_drive_the_certificate_changed_state(admin_session, pinned_device):
    ids = {k: pinned_device[k] for k in ("device_id", "tenant_id")}
    device_id = pinned_device["id"]
    changed = {
        **ids,
        "status": "offline",
        "last_seen": "2026-12-19T07:00:00Z",
        "error_kind": "certificate_changed",
        "tls_pinned_fingerprint": OLD,
        "tls_observed_fingerprint": NEW,
        "tls_observed_cert_fingerprint": NEW_CERT,
    }

    # An ordinary online event changes nothing about the pin state.
    await _deliver({**ids, "status": "online", "last_seen": "2026-12-19T06:59:00Z"})
    assert await _state(admin_session, device_id) == ("online", OLD, None, None, False)

    # The poller refused a changed certificate, twice: one alert, not two.
    await _deliver(changed)
    await _deliver(changed)
    assert await _state(admin_session, device_id) == ("offline", OLD, NEW, NEW_CERT, True)
    alerts = await _alerts(admin_session, device_id)
    assert [(a[0], a[1], a[2]) for a in alerts] == [("certificate_changed", "firing", "critical")]
    assert "r-pin" in alerts[0][3] and NEW_CERT in alerts[0][3]
    # It went out on the same live-event subject every other alert uses.
    pinned_device["published"].assert_awaited_once()
    subject, event = pinned_device["published"].await_args.args
    assert subject == f"alert.fired.{ids['tenant_id']}"
    assert (event["metric"], event["severity"]) == ("certificate_changed", "critical")

    # The pinned certificate is back: the state clears and the alert resolves.
    await _deliver({**ids, "status": "online", "last_seen": "2026-12-19T07:05:00Z"})
    assert await _state(admin_session, device_id) == ("online", OLD, None, None, False)
    alerts = await _alerts(admin_session, device_id)
    assert [(a[0], a[1]) for a in alerts] == [("certificate_changed", "resolved")]


async def test_late_event_about_a_replaced_pin_is_ignored(admin_session, pinned_device):
    """An operator accepted NEW; an event still comparing against OLD arrives after."""
    device_id = pinned_device["id"]
    await admin_session.execute(
        text("UPDATE devices SET tls_pin_fingerprint = :pin WHERE id = :id"),
        {"pin": NEW, "id": device_id},
    )
    await admin_session.commit()

    await _deliver(
        {
            "device_id": pinned_device["device_id"],
            "tenant_id": pinned_device["tenant_id"],
            "status": "offline",
            "error_kind": "certificate_changed",
            "tls_pinned_fingerprint": OLD,
            "tls_observed_fingerprint": NEW,
            "tls_observed_cert_fingerprint": NEW_CERT,
        }
    )

    assert await _state(admin_session, device_id) == ("offline", NEW, None, None, False)
    assert await _alerts(admin_session, device_id) == []


async def test_first_use_pin_event_is_audited(admin_session, pinned_device):
    await _deliver(
        {
            "device_id": pinned_device["device_id"],
            "tenant_id": pinned_device["tenant_id"],
            "status": "online",
            "tls_new_pin_fingerprint": OLD,
            "tls_new_pin_cert_fingerprint": NEW_CERT,
        }
    )

    rows = (
        await admin_session.execute(
            text("""
                SELECT user_id, resource_id, device_id::text FROM audit_logs
                WHERE action = 'device_tls_pin_recorded'
            """)
        )
    ).all()
    assert [tuple(r) for r in rows] == [
        (None, pinned_device["device_id"], pinned_device["device_id"])
    ]
