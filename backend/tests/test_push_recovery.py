"""Tests for stale push operation recovery on API startup."""

import pytest
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, patch, MagicMock
from uuid import uuid4

from app.services.restore_service import recover_stale_push_operations


@pytest.mark.asyncio
async def test_recovery_commits_reachable_device_with_scheduler():
    """If device is reachable and panic-revert scheduler exists, delete it and commit."""
    push_op = MagicMock()
    push_op.id = uuid4()
    push_op.device_id = uuid4()
    push_op.tenant_id = uuid4()
    push_op.status = "pending_verification"
    push_op.scheduler_name = "the-other-dude-panic-revert"
    push_op.started_at = datetime.now(timezone.utc) - timedelta(minutes=10)

    device = MagicMock()
    device.ip_address = "192.168.1.1"
    device.credential_profile_id = None  # own credentials, no profile lookup
    device.api_port = 8729
    device.ssh_port = 22

    mock_session = AsyncMock()
    # Return stale ops query
    mock_result = MagicMock()
    mock_result.scalars.return_value.all.return_value = [push_op]
    mock_session.execute = AsyncMock(side_effect=[mock_result, MagicMock()])

    # Mock device query result (second execute call)
    dev_result = MagicMock()
    dev_result.scalar_one_or_none.return_value = device
    mock_session.execute = AsyncMock(side_effect=[mock_result, dev_result])

    with (
        patch(
            "app.services.restore_service._check_reachability",
            new_callable=AsyncMock,
            return_value=True,
        ) as mock_reachable,
        patch(
            "app.services.restore_service._remove_panic_scheduler",
            new_callable=AsyncMock,
            return_value=True,
        ),
        patch(
            "app.services.restore_service._update_push_op_status",
            new_callable=AsyncMock,
        ) as mock_update,
        patch(
            "app.services.restore_service._publish_push_progress",
            new_callable=AsyncMock,
        ),
        patch(
            "app.services.backup_service.decrypt_credentials_hybrid",
            new_callable=AsyncMock,
            return_value='{"username": "admin", "password": "test123"}',
        ),
        patch(
            "app.services.restore_service.settings",
        ),
    ):
        await recover_stale_push_operations(mock_session)

    mock_reachable.assert_awaited_once()
    mock_update.assert_called_once()
    call_args = mock_update.call_args
    assert call_args[0][1] == "committed" or call_args[1].get("new_status") == "committed"


@pytest.mark.asyncio
async def test_recovery_marks_unreachable_device_failed():
    """If device is unreachable, mark operation as failed."""
    push_op = MagicMock()
    push_op.id = uuid4()
    push_op.device_id = uuid4()
    push_op.tenant_id = uuid4()
    push_op.status = "pending_verification"
    push_op.scheduler_name = "the-other-dude-panic-revert"
    push_op.started_at = datetime.now(timezone.utc) - timedelta(minutes=10)

    device = MagicMock()
    device.ip_address = "192.168.1.1"
    device.credential_profile_id = None  # own credentials, no profile lookup

    mock_session = AsyncMock()
    mock_result = MagicMock()
    mock_result.scalars.return_value.all.return_value = [push_op]
    dev_result = MagicMock()
    dev_result.scalar_one_or_none.return_value = device
    mock_session.execute = AsyncMock(side_effect=[mock_result, dev_result])

    with (
        patch(
            "app.services.restore_service._check_reachability",
            new_callable=AsyncMock,
            return_value=False,
        ) as mock_reachable,
        patch(
            "app.services.restore_service._update_push_op_status",
            new_callable=AsyncMock,
        ) as mock_update,
        patch(
            "app.services.restore_service._publish_push_progress",
            new_callable=AsyncMock,
        ),
        patch(
            "app.services.backup_service.decrypt_credentials_hybrid",
            new_callable=AsyncMock,
            return_value='{"username": "admin", "password": "test123"}',
        ),
        patch(
            "app.services.restore_service.settings",
        ),
    ):
        await recover_stale_push_operations(mock_session)

    mock_reachable.assert_awaited_once()
    mock_update.assert_called_once()
    call_args = mock_update.call_args
    assert call_args[0][1] == "failed" or call_args[1].get("new_status") == "failed"


@pytest.mark.asyncio
async def test_recovery_skips_recent_ops():
    """Operations less than 5 minutes old should not be recovered (still in progress)."""
    mock_session = AsyncMock()
    mock_result = MagicMock()
    mock_result.scalars.return_value.all.return_value = []  # Query filters by age
    mock_session.execute = AsyncMock(return_value=mock_result)

    await recover_stale_push_operations(mock_session)
    # No errors, no updates — just returns cleanly


@pytest.mark.asyncio
async def test_recovery_marks_safe_mode_op_reverted_not_committed():
    """A safe-mode-era op interrupted before commit was reverted by the device.

    Under safe mode a push only becomes permanent when the session explicitly
    releases it. If the API died mid-push, the session died with it and
    RouterOS undid the change — so the device being reachable now means it is
    reachable on its ORIGINAL config. Reporting 'committed' here would tell the
    operator their change is live when it is not.
    """
    push_op = MagicMock()
    push_op.id = uuid4()
    push_op.device_id = uuid4()
    push_op.tenant_id = uuid4()
    push_op.status = "pending_verification"
    push_op.scheduler_name = ""  # safe-mode operations have no legacy timer
    push_op.started_at = datetime.now(timezone.utc) - timedelta(minutes=10)

    device = MagicMock()
    device.ip_address = "192.168.1.1"
    device.credential_profile_id = None  # own credentials, no profile lookup

    mock_result = MagicMock()
    mock_result.scalars.return_value.all.return_value = [push_op]
    dev_result = MagicMock()
    dev_result.scalar_one_or_none.return_value = device
    mock_session = AsyncMock()
    mock_session.execute = AsyncMock(side_effect=[mock_result, dev_result])

    with (
        patch(
            "app.services.restore_service._check_reachability",
            new_callable=AsyncMock,
            return_value=True,
        ) as mock_reachable,
        patch(
            "app.services.restore_service._remove_panic_scheduler",
            new_callable=AsyncMock,
        ) as mock_remove,
        patch(
            "app.services.restore_service._update_push_op_status",
            new_callable=AsyncMock,
        ) as mock_update,
        patch(
            "app.services.restore_service._publish_push_progress",
            new_callable=AsyncMock,
        ),
        patch(
            "app.services.backup_service.decrypt_credentials_hybrid",
            new_callable=AsyncMock,
            return_value='{"username": "admin", "password": "test123"}',
        ),
        patch("app.services.restore_service.settings"),
    ):
        await recover_stale_push_operations(mock_session)

    mock_reachable.assert_awaited_once()
    assert mock_update.call_args[0][1] == "reverted"
    # Nothing to disarm: no scheduler was ever installed.
    mock_remove.assert_not_called()


@pytest.mark.asyncio
async def test_restore_records_a_scheduler_name_the_schema_accepts():
    """config_push_operations.scheduler_name is NOT NULL (revision 004).

    Safe-mode restores install no scheduler, so the operation row carries an
    empty name. A NULL here fails the insert before anything is pushed.
    """
    from app.models.config_backup import ConfigPushOperation
    from app.services import restore_service

    assert ConfigPushOperation.__table__.c.scheduler_name.nullable is False

    device = MagicMock()
    device.id = uuid4()
    device.tenant_id = uuid4()
    device.ip_address = "192.168.1.1"
    device.hostname = "test-router"
    device.ssh_port = 22
    dev_result = MagicMock()
    dev_result.scalar_one_or_none.return_value = device

    class StopAfterInsert(Exception):
        pass

    session = AsyncMock()
    session.execute = AsyncMock(return_value=dev_result)
    session.add = MagicMock()
    session.flush = AsyncMock(side_effect=StopAfterInsert)

    credentials = {"username": "admin", "password": "test123"}
    with (
        patch.object(
            restore_service.backup_service,
            "_backup_credentials",
            AsyncMock(return_value=credentials),
        ),
        patch(
            "app.services.crypto.decrypt_credentials_hybrid",
            new_callable=AsyncMock,
            return_value='{"username": "admin", "password": "test123"}',
        ),
        patch.object(
            restore_service.backup_service,
            "read_backup_file",
            AsyncMock(return_value=b"/system identity set name=test\n"),
        ),
        patch.object(
            restore_service.backup_service,
            "run_backup",
            AsyncMock(return_value={"commit_sha": "a" * 40}),
        ),
        patch("app.services.restore_service._publish_push_progress", new_callable=AsyncMock),
        pytest.raises(StopAfterInsert),
    ):
        await restore_service.restore_config(
            str(device.id), str(device.tenant_id), "b" * 40, session
        )

    push_op = session.add.call_args[0][0]
    assert isinstance(push_op, ConfigPushOperation)
    assert push_op.scheduler_name == ""
    assert push_op.status == "pending_verification"
