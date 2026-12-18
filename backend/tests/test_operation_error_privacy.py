"""Errors from transports may include device credentials or request payloads."""

from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from fastapi import HTTPException

from app.routers import config_backups
from app.services import (
    device_probe,
    event_publisher,
    routeros_proxy,
    snmp_proxy,
    template_service,
    upgrade_service,
)

CANARY = "sensitive-test-marker"


@pytest.mark.asyncio
@pytest.mark.parametrize("connect_failure", [True, False])
async def test_bus_errors_are_private(monkeypatch, caplog, connect_failure):
    for module in (routeros_proxy, snmp_proxy, device_probe, event_publisher):
        connect = AsyncMock()
        if connect_failure:
            connect.side_effect = RuntimeError(CANARY)
        else:
            connect.return_value.request.side_effect = RuntimeError(CANARY)
            connect.return_value.jetstream = lambda: connect.return_value
            connect.return_value.publish.side_effect = RuntimeError(CANARY)
        monkeypatch.setattr(module, "_get_nats", connect)

    command = await routeros_proxy.execute_command("device", "/system/resource/print")
    discovery = await snmp_proxy.snmp_discover("192.0.2.1")
    probe = await device_probe._request("device.probe", {}, 1)
    await event_publisher.publish_event("test.event", {})
    assert command["error"] and discovery["error"] and probe.message
    assert CANARY not in repr((command, discovery, probe))
    assert CANARY not in caplog.text


@pytest.mark.asyncio
async def test_upgrade_does_not_persist_exception(monkeypatch, caplog):
    update = AsyncMock()
    monkeypatch.setattr(upgrade_service, "_update_job", update)
    monkeypatch.setattr(
        upgrade_service, "_run_upgrade", AsyncMock(side_effect=RuntimeError(CANARY))
    )
    await upgrade_service.start_upgrade("job")
    assert update.await_args.kwargs["status"] == "failed"
    assert CANARY not in repr(update.await_args)
    assert CANARY not in caplog.text


@pytest.mark.asyncio
@pytest.mark.parametrize("error", [RuntimeError, ValueError])
async def test_backup_failure_is_private(monkeypatch, caplog, error):
    monkeypatch.setattr(config_backups, "_check_tenant_access", AsyncMock())
    monkeypatch.setattr(
        config_backups.backup_service, "run_backup", AsyncMock(side_effect=error(CANARY))
    )
    with pytest.raises(HTTPException) as failure:
        await config_backups.trigger_backup.__wrapped__(None, uuid4(), uuid4(), None, None, None)
    assert failure.value.status_code == 502
    assert CANARY not in failure.value.detail
    assert CANARY not in caplog.text


def test_untrusted_firmware_diagnostics_are_not_forwarded():
    for exc in (ValueError(CANARY), RuntimeError(CANARY), OSError(CANARY)):
        assert CANARY not in upgrade_service._upgrade_reason(exc)


@pytest.mark.asyncio
@pytest.mark.parametrize("service", [template_service, upgrade_service])
async def test_background_job_columns_are_restricted(service):
    with pytest.raises(ValueError, match="Unsupported job update field"):
        await service._update_job("job", tenant_id="other")


@pytest.mark.asyncio
async def test_template_job_failure_is_private(monkeypatch, caplog):
    update = AsyncMock()
    monkeypatch.setattr(template_service, "_update_job", update)
    monkeypatch.setattr(
        template_service, "_run_single_push", AsyncMock(side_effect=RuntimeError(CANARY))
    )
    await template_service.push_single_device("job")
    assert update.await_args.kwargs["status"] == "failed"
    assert CANARY not in repr(update.await_args)
    assert CANARY not in caplog.text
