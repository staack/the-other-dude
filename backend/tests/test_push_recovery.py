"""Tests for stale push operation recovery on API startup."""

from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import uuid4

import pytest

from app.services import restore_service
from app.services.restore_service import recover_stale_push_operations


def _stale_op(scheduler_name: str):
    push_op = MagicMock()
    push_op.id = uuid4()
    push_op.device_id = uuid4()
    push_op.tenant_id = uuid4()
    push_op.status = "pending_verification"
    push_op.scheduler_name = scheduler_name
    push_op.started_at = datetime.now(timezone.utc) - timedelta(minutes=20)

    device = MagicMock()
    device.ip_address = "192.168.1.1"
    device.hostname = "edge-1"
    device.ssh_port = 22

    ops = MagicMock()
    ops.scalars.return_value.all.return_value = [push_op]
    dev_result = MagicMock()
    dev_result.scalar_one_or_none.return_value = device
    session = AsyncMock()
    session.execute = AsyncMock(side_effect=[ops, dev_result])
    return push_op, session


async def _recover(session, *, reachable=True, outcome=("committed", "ok")):
    mocks = {
        "reachable": AsyncMock(return_value=reachable),
        "remove": AsyncMock(return_value=True),
        "update": AsyncMock(),
        "outcome": AsyncMock(return_value=outcome),
        "alert": AsyncMock(),
    }
    with (
        patch.object(restore_service, "_check_reachability", mocks["reachable"]),
        patch.object(restore_service, "_remove_panic_scheduler", mocks["remove"]),
        patch.object(restore_service, "_update_push_op_status", mocks["update"]),
        patch.object(restore_service, "_recover_outcome", mocks["outcome"]),
        patch.object(restore_service, "raise_restore_alert", mocks["alert"]),
        patch.object(restore_service, "_publish_push_progress", AsyncMock()),
        patch.object(
            restore_service.backup_service,
            "_backup_credentials",
            AsyncMock(return_value={"username": "admin", "password": "test123"}),
        ),
    ):
        await recover_stale_push_operations(session)
    return mocks


@pytest.mark.asyncio
async def test_recovery_commits_reachable_device_with_scheduler():
    """If device is reachable and panic-revert scheduler exists, delete it and commit."""
    push_op, session = _stale_op("the-other-dude-panic-revert")
    mocks = await _recover(session, reachable=True)

    mocks["remove"].assert_awaited_once()
    mocks["update"].assert_called_once()
    assert mocks["update"].call_args[0][1] == "committed"
    mocks["outcome"].assert_not_awaited()
    mocks["alert"].assert_not_awaited()


@pytest.mark.asyncio
async def test_recovery_marks_unreachable_device_failed():
    """If a legacy op's device is unreachable, mark it failed and say so."""
    push_op, session = _stale_op("the-other-dude-panic-revert")
    mocks = await _recover(session, reachable=False)

    mocks["remove"].assert_not_awaited()
    assert mocks["update"].call_args[0][1] == "failed"
    mocks["alert"].assert_awaited_once()


@pytest.mark.asyncio
async def test_recovery_skips_recent_ops():
    """Operations still inside the longest possible run are left alone."""
    assert restore_service._STALE_AFTER > timedelta(
        seconds=restore_service.settings.CONFIG_RESTORE_REBOOT_TIMEOUT_SECONDS + 120
    )
    mock_session = AsyncMock()
    mock_result = MagicMock()
    mock_result.scalars.return_value.all.return_value = []  # Query filters by age
    mock_session.execute = AsyncMock(return_value=mock_result)

    await recover_stale_push_operations(mock_session)
    # No errors, no updates — just returns cleanly


@pytest.mark.asyncio
@pytest.mark.parametrize("status", ["committed", "reverted", "failed"])
async def test_recovery_records_what_the_router_reports(status):
    """A restore or rollback finishes on the router whether or not the API survived.

    The operation has no scheduler, so its outcome is read from the router.
    Anything but committed raises the alert, because nobody was watching.
    """
    push_op, session = _stale_op("")
    mocks = await _recover(session, outcome=(status, "what the router said"))

    mocks["outcome"].assert_awaited_once()
    mocks["remove"].assert_not_awaited()
    assert mocks["update"].call_args[0][:2] == (push_op.id, status)
    assert mocks["alert"].await_count == (0 if status == "committed" else 1)
    session.commit.assert_awaited_once()


@pytest.mark.asyncio
async def test_operation_row_is_committed_before_the_router_is_touched(monkeypatch):
    """config_push_operations.scheduler_name is NOT NULL (revision 004).

    Reboot-based operations install no scheduler, so the row carries an empty
    name. It is written and committed on its own connection: a row that only
    lived in the request's transaction would vanish with the process, and
    recovery would have nothing to resolve.
    """
    from app.models.config_backup import ConfigPushOperation

    assert ConfigPushOperation.__table__.c.scheduler_name.nullable is False

    session = AsyncMock()
    session.add = MagicMock()
    factory = MagicMock()
    factory.return_value.__aenter__ = AsyncMock(return_value=session)
    factory.return_value.__aexit__ = AsyncMock(return_value=False)
    monkeypatch.setattr(restore_service, "AdminAsyncSessionLocal", factory)

    device = MagicMock()
    device.id = uuid4()
    device.tenant_id = uuid4()
    await restore_service._open_push_op(device, "a" * 40)

    push_op = session.add.call_args[0][0]
    assert isinstance(push_op, ConfigPushOperation)
    assert push_op.scheduler_name == ""
    assert push_op.status == "pending_verification"
    assert push_op.pre_push_commit_sha == "a" * 40
    session.commit.assert_awaited_once()
