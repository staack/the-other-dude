"""The SSH host key pin against the real schema (revision 051, TOD-SEC-001).

Checks what the unit tests cannot: the poller's grants on the two new columns,
the statements the poller and the API run to record and clear a refused host
key (run with the real driver, as the role that runs them), and that the accept
endpoint pins exactly the recorded key under row-level security.
"""

import uuid

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.services import device_ssh

pytestmark = pytest.mark.integration

PINNED = "SHA256:0GU1Y99Lf6RZmw+eDmD8buZe6dZmPdGwa8wWfTDDPIo"
REFUSED = "SHA256:k81TZ4zLKZG9y3bl5RFFFWZ/uZ1WaZGYPSQ0d8ulHao"
THIRD = "SHA256:5K3fOrK0VFg3o0nuGA9Obe5eNyLpstYvLgHScmqYsOE"

# The statements the poller runs (poller/internal/store/devices.go).
POLLER_RECORD = text("""
    UPDATE devices
    SET ssh_host_key_changed_at = CASE
            WHEN ssh_host_key_observed_fingerprint = CAST(:observed AS text)
                THEN COALESCE(ssh_host_key_changed_at, NOW())
            ELSE NOW() END,
        ssh_host_key_observed_fingerprint = CAST(:observed AS text)
    WHERE id = :id
      AND ssh_host_key_fingerprint = CAST(:pinned AS text)
      AND CAST(:observed AS text) <> CAST(:pinned AS text)
""")
POLLER_CLEAR = text("""
    UPDATE devices
    SET ssh_host_key_observed_fingerprint = NULL,
        ssh_host_key_changed_at = NULL,
        ssh_host_key_last_verified = NOW()
    WHERE id = :id
      AND ssh_host_key_fingerprint = CAST(:pinned AS text)
      AND ssh_host_key_changed_at IS NOT NULL
""")


async def _state(admin_session, device_id):
    row = (
        await admin_session.execute(
            text("""
                SELECT ssh_host_key_fingerprint, ssh_host_key_observed_fingerprint,
                       ssh_host_key_changed_at
                FROM devices WHERE id = :id
            """),
            {"id": device_id},
        )
    ).one()
    await admin_session.commit()
    return row


async def _pin(admin_session, device_id, fingerprint=PINNED):
    await admin_session.execute(
        text("""
            UPDATE devices SET ssh_host_key_fingerprint = :fp,
                ssh_host_key_first_seen = NOW() - interval '30 days'
            WHERE id = :id
        """),
        {"fp": fingerprint, "id": device_id},
    )
    await admin_session.commit()


async def test_poller_may_write_the_host_key_columns_and_no_others(admin_engine):
    async with admin_engine.connect() as db:
        row = (
            await db.execute(
                text("""
            SELECT
                has_column_privilege('poller_user', 'devices', 'ssh_host_key_fingerprint', 'UPDATE') AS pin,
                has_column_privilege('poller_user', 'devices', 'ssh_host_key_last_verified', 'UPDATE') AS verified,
                has_column_privilege('poller_user', 'devices', 'ssh_host_key_observed_fingerprint', 'UPDATE') AS observed,
                has_column_privilege('poller_user', 'devices', 'ssh_host_key_changed_at', 'UPDATE') AS changed,
                has_column_privilege('poller_user', 'devices', 'tls_observed_fingerprint', 'UPDATE') AS tls_observed,
                has_column_privilege('poller_user', 'devices', 'ip_address', 'UPDATE') AS address,
                has_table_privilege('poller_user', 'devices', 'UPDATE') AS whole_table,
                has_table_privilege('tod_service', 'devices', 'UPDATE') AS service_table,
                has_table_privilege('app_user', 'devices', 'UPDATE') AS app_table
        """)
            )
        ).one()
    assert row.pin and row.verified and row.observed and row.changed
    assert not any((row.tls_observed, row.address, row.whole_table))
    # The API records refused keys as well (device_ssh) and accepts them.
    assert row.service_table and row.app_table


async def test_poller_records_a_refused_key_against_the_pin_it_compared(
    admin_engine, admin_session, create_test_tenant, create_test_device
):
    tenant = await create_test_tenant(admin_session)
    device = await create_test_device(admin_session, tenant.id)
    await admin_session.commit()

    async def as_poller(statement, **params):
        async with AsyncSession(admin_engine) as session:
            await session.execute(text("SET LOCAL ROLE poller_user"))
            result = await session.execute(statement, {"id": device.id, **params})
            await session.commit()
            return result.rowcount

    # No pin yet: there is nothing a key could differ from.
    assert await as_poller(POLLER_RECORD, pinned=PINNED, observed=REFUSED) == 0
    await _pin(admin_session, device.id)

    # Refused against a pin that is no longer the stored one: dropped.
    assert await as_poller(POLLER_RECORD, pinned=THIRD, observed=REFUSED) == 0
    # The pinned key itself is never recorded as a change.
    assert await as_poller(POLLER_RECORD, pinned=PINNED, observed=PINNED) == 0
    assert (await _state(admin_session, device.id))[1:] == (None, None)

    assert await as_poller(POLLER_RECORD, pinned=PINNED, observed=REFUSED) == 1
    pin, observed, first_seen = await _state(admin_session, device.id)
    assert (pin, observed) == (PINNED, REFUSED) and first_seen is not None

    # The same key again keeps the time; a different one resets it.
    assert await as_poller(POLLER_RECORD, pinned=PINNED, observed=REFUSED) == 1
    assert (await _state(admin_session, device.id))[2] == first_seen
    assert await as_poller(POLLER_RECORD, pinned=PINNED, observed=THIRD) == 1
    pin, observed, later = await _state(admin_session, device.id)
    assert (pin, observed) == (PINNED, THIRD) and later > first_seen

    # Seeing the pinned key again clears the record, for that pin only.
    assert await as_poller(POLLER_CLEAR, pinned=THIRD) == 0
    assert await as_poller(POLLER_CLEAR, pinned=PINNED) == 1
    assert tuple(await _state(admin_session, device.id)) == (PINNED, None, None)
    assert await as_poller(POLLER_CLEAR, pinned=PINNED) == 0, "nothing recorded, nothing written"

    # The poller cannot touch anything else on the row.
    async with AsyncSession(admin_engine) as session:
        await session.execute(text("SET LOCAL ROLE poller_user"))
        with pytest.raises(DBAPIError, match="permission denied"):
            await session.execute(
                text("UPDATE devices SET ip_address = '192.0.2.99' WHERE id = :id"),
                {"id": device.id},
            )
        await session.rollback()


async def test_api_trust_store_statements_run_on_the_real_driver(
    admin_engine, admin_session, create_test_tenant, create_test_device, monkeypatch
):
    """device_ssh's SQL with asyncpg: a statement that the driver cannot type
    fails here and nowhere in the unit tests."""
    tenant = await create_test_tenant(admin_session)
    device = await create_test_device(admin_session, tenant.id)
    await admin_session.commit()
    monkeypatch.setattr(
        device_ssh, "AdminAsyncSessionLocal", async_sessionmaker(admin_engine, class_=AsyncSession)
    )
    device_id = str(device.id)

    assert await device_ssh._read_pin(device_id) is None
    with pytest.raises(LookupError):
        await device_ssh._read_pin(str(uuid.uuid4()))

    # First use pins once; a second key does not replace the pin.
    assert await device_ssh._pin_first_use(device_id, PINNED) is True
    assert await device_ssh._pin_first_use(device_id, REFUSED) is False
    assert await device_ssh._pin_first_use(device_id, PINNED) is True
    assert await device_ssh._read_pin(device_id) == PINNED

    await device_ssh._record_mismatch(device_id, THIRD, REFUSED)  # stale pin: dropped
    assert (await _state(admin_session, device.id))[1] is None
    await device_ssh._record_mismatch(device_id, PINNED, REFUSED)
    pin, observed, changed_at = await _state(admin_session, device.id)
    assert (pin, observed) == (PINNED, REFUSED) and changed_at is not None

    await device_ssh._clear_mismatch(device_id, PINNED)
    assert tuple(await _state(admin_session, device.id)) == (PINNED, None, None)


async def test_operator_accepts_exactly_the_recorded_host_key(
    client, auth_headers_factory, admin_session, create_test_device
):
    auth = await auth_headers_factory(admin_session, role="operator")
    tenant_id = auth["tenant_id"]
    device = await create_test_device(admin_session, uuid.UUID(tenant_id))
    await _pin(admin_session, device.id)
    base = f"/api/tenants/{tenant_id}/devices/{device.id}"
    accept = base + "/accept-identity"
    body = {"tls_certificate": False, "ssh_host_key": True}

    # Nothing was refused yet: nothing to accept, and the pin is not cleared.
    nothing = await client.post(
        accept, headers=auth["headers"], json={**body, "expected_ssh_fingerprint": REFUSED}
    )
    assert nothing.status_code == 409, nothing.text
    assert (await _state(admin_session, device.id))[0] == PINNED

    await admin_session.execute(
        POLLER_RECORD, {"id": device.id, "pinned": PINNED, "observed": REFUSED}
    )
    await admin_session.commit()

    shown = (await client.get(base, headers=auth["headers"])).json()
    assert shown["ssh_host_key_fingerprint"] == PINNED
    assert shown["ssh_host_key_observed_fingerprint"] == REFUSED
    assert shown["ssh_host_key_changed_at"] is not None
    # A changed SSH host key does not stop polling.
    assert shown["poll_error_kind"] is None

    # Without naming the key, and naming another key: refused, nothing changes.
    assert (await client.post(accept, headers=auth["headers"], json=body)).status_code == 422
    other = await client.post(
        accept, headers=auth["headers"], json={**body, "expected_ssh_fingerprint": THIRD}
    )
    assert other.status_code == 409, other.text
    assert tuple(await _state(admin_session, device.id))[:2] == (PINNED, REFUSED)

    resp = await client.post(
        accept, headers=auth["headers"], json={**body, "expected_ssh_fingerprint": REFUSED}
    )
    assert resp.status_code == 200, resp.text
    assert resp.json() == {
        "device_id": str(device.id),
        "tls_certificate": None,
        "ssh_host_key": {"old": PINNED, "new": REFUSED},
    }
    assert tuple(await _state(admin_session, device.id)) == (REFUSED, None, None)

    # A different key after the accept is a mismatch against the new pin.
    await admin_session.execute(
        POLLER_RECORD, {"id": device.id, "pinned": REFUSED, "observed": THIRD}
    )
    await admin_session.commit()
    again = (await client.get(base, headers=auth["headers"])).json()
    assert again["ssh_host_key_fingerprint"] == REFUSED
    assert again["ssh_host_key_observed_fingerprint"] == THIRD
    # ... and a refusal that was still on its way about the old pin is not.
    await admin_session.execute(
        POLLER_RECORD, {"id": device.id, "pinned": PINNED, "observed": PINNED}
    )
    await admin_session.commit()
    assert tuple(await _state(admin_session, device.id))[:2] == (REFUSED, THIRD)

    audit = (
        await admin_session.execute(
            text("""
                SELECT user_id::text, device_id::text, details, encrypted_details
                FROM audit_logs WHERE tenant_id = :tenant AND action = 'device_identity_accept'
            """),
            {"tenant": tenant_id},
        )
    ).all()
    assert len(audit) == 1, "exactly one entry: the refused attempts changed nothing"
    assert audit[0][0] == auth["user_id"] and audit[0][1] == str(device.id)
    assert audit[0][3] or audit[0][2] == {"details_omitted": "encryption_unavailable"}


async def test_viewer_cannot_accept_a_host_key(
    client, auth_headers_factory, admin_session, create_test_device
):
    owner = await auth_headers_factory(admin_session, role="operator")
    viewer = await auth_headers_factory(
        admin_session, role="viewer", existing_tenant_id=uuid.UUID(owner["tenant_id"])
    )
    device = await create_test_device(admin_session, uuid.UUID(owner["tenant_id"]))
    await _pin(admin_session, device.id)
    await admin_session.execute(
        POLLER_RECORD, {"id": device.id, "pinned": PINNED, "observed": REFUSED}
    )
    await admin_session.commit()

    path = f"/api/tenants/{owner['tenant_id']}/devices/{device.id}/accept-identity"
    body = {"tls_certificate": False, "ssh_host_key": True, "expected_ssh_fingerprint": REFUSED}
    assert (await client.post(path, headers=viewer["headers"], json=body)).status_code == 403
    assert (await client.post(path, json=body)).status_code == 401
    assert tuple(await _state(admin_session, device.id))[:2] == (PINNED, REFUSED)
