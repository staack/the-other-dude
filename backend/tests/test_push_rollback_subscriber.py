"""Tests for push rollback NATS subscriber."""

import pytest
from unittest.mock import AsyncMock, patch
from uuid import uuid4

from app.services.push_rollback_subscriber import (
    handle_push_rollback,
    handle_push_alert,
)


class FakeRedis:
    """Just enough of Redis for the rollback claim."""

    def __init__(self):
        self.values = {}

    async def set(self, key, value, nx=False, ex=None):
        if nx and key in self.values:
            return None
        self.values[key] = value
        return True

    async def get(self, key):
        return self.values.get(key)


def _event():
    return {
        "device_id": str(uuid4()),
        "tenant_id": str(uuid4()),
        "push_operation_id": str(uuid4()),
        "pre_push_commit_sha": "abc1234",
    }


@pytest.fixture
def rollback(monkeypatch):
    """handle_push_rollback with the rollback, the alert and Redis replaced."""
    from types import SimpleNamespace

    from app.services import push_rollback_subscriber as subscriber

    session = AsyncMock()
    cm = AsyncMock()
    cm.__aenter__ = AsyncMock(return_value=session)
    cm.__aexit__ = AsyncMock(return_value=False)
    redis = FakeRedis()
    env = SimpleNamespace(
        session=session,
        redis=redis,
        restore=AsyncMock(return_value={"status": "committed"}),
        alert=AsyncMock(),
    )
    monkeypatch.setattr(subscriber, "AdminAsyncSessionLocal", lambda: cm)
    monkeypatch.setattr(subscriber.restore_service, "rollback_to_pre_push", env.restore)
    monkeypatch.setattr(subscriber, "_create_push_alert", env.alert)
    monkeypatch.setattr(subscriber.push_tracker, "_get_redis", AsyncMock(return_value=redis))
    return env


@pytest.mark.asyncio
async def test_rollback_loads_the_pre_push_backup(rollback):
    """Push rollback loads the binary backup of the pre-push commit."""
    event = _event()
    await handle_push_rollback(event)

    rollback.restore.assert_called_once()
    call_kwargs = rollback.restore.call_args[1]
    assert call_kwargs["device_id"] == event["device_id"]
    assert call_kwargs["tenant_id"] == event["tenant_id"]
    assert call_kwargs["commit_sha"] == "abc1234"
    assert call_kwargs["db_session"] is rollback.session
    assert call_kwargs["automatic"] is True
    rollback.alert.assert_not_called()


@pytest.mark.asyncio
async def test_one_push_causes_one_rollback(rollback):
    """The poller repeats the event every poll and JetStream redelivers it.

    A rollback reboots the router, so a repeat must do nothing.
    """
    event = _event()
    await handle_push_rollback(event)
    await handle_push_rollback(event)
    await handle_push_rollback(dict(event))
    rollback.restore.assert_called_once()

    # Another push on the same device is its own rollback.
    await handle_push_rollback({**event, "push_operation_id": str(uuid4())})
    assert rollback.restore.call_count == 2


@pytest.mark.asyncio
async def test_rollback_missing_fields_skips(rollback):
    """Rollback with missing fields should log warning and return."""
    await handle_push_rollback({"device_id": str(uuid4())})
    rollback.restore.assert_not_called()


@pytest.mark.asyncio
async def test_rollback_failure_creates_alert(rollback):
    """When the rollback raises, an alert should be created."""
    event = _event()
    rollback.restore.side_effect = RuntimeError("SSH failed")
    await handle_push_rollback(event)

    rollback.alert.assert_called_once()
    args = rollback.alert.call_args[0]
    assert args[:3] == (event["device_id"], event["tenant_id"], "template (auto-rollback failed)")
    assert "RuntimeError" in args[3] and "SSH failed" not in args[3]


@pytest.mark.asyncio
async def test_rollback_that_does_not_commit_creates_alert_with_the_reason(rollback):
    """TOD-CLEAN-009: a returned failure is a failure."""
    rollback.restore.return_value = {"status": "failed", "message": "r-a did not come back"}
    await handle_push_rollback(_event())
    assert "r-a did not come back" in rollback.alert.call_args[0][3]


@pytest.mark.asyncio
async def test_missing_backup_creates_alert_with_the_reason(rollback):
    from app.services.restore_service import RestoreRefused

    rollback.restore.side_effect = RestoreRefused("The pre-push backup x is not on r-a.")
    await handle_push_rollback(_event())
    assert "is not on r-a" in rollback.alert.call_args[0][3]


@pytest.mark.asyncio
async def test_redelivery_after_a_failed_alert_write_alerts_without_rolling_back(rollback):
    """The alert write is retried by redelivery; the reboot is not."""
    event = _event()
    rollback.restore.return_value = {"status": "failed", "message": "did not come back"}
    rollback.alert.side_effect = [RuntimeError("database down"), None]

    with pytest.raises(RuntimeError):
        await handle_push_rollback(event)  # the callback naks this
    await handle_push_rollback(event)  # redelivered

    rollback.restore.assert_called_once()
    assert rollback.alert.call_count == 2
    assert "did not come back" in rollback.alert.call_args[0][3]

    await handle_push_rollback(event)
    assert rollback.alert.call_count == 2


@pytest.mark.asyncio
async def test_alert_creates_alert_record():
    """Editor push alert should create a high-priority alert."""
    event = {
        "device_id": str(uuid4()),
        "tenant_id": str(uuid4()),
        "push_type": "editor",
    }

    with patch(
        "app.services.push_rollback_subscriber._create_push_alert",
        new_callable=AsyncMock,
    ) as mock_alert:
        await handle_push_alert(event)

    mock_alert.assert_called_once_with(
        event["device_id"],
        event["tenant_id"],
        "editor",
    )


@pytest.mark.asyncio
async def test_alert_missing_fields_skips():
    """Alert with missing fields should skip."""
    event = {"device_id": str(uuid4())}  # missing tenant_id

    with patch(
        "app.services.push_rollback_subscriber._create_push_alert",
        new_callable=AsyncMock,
    ) as mock_alert:
        await handle_push_alert(event)

    mock_alert.assert_not_called()


@pytest.mark.asyncio
async def test_alert_defaults_to_editor_push_type():
    """Alert without push_type should default to 'editor'."""
    event = {
        "device_id": str(uuid4()),
        "tenant_id": str(uuid4()),
        # no push_type
    }

    with patch(
        "app.services.push_rollback_subscriber._create_push_alert",
        new_callable=AsyncMock,
    ) as mock_alert:
        await handle_push_alert(event)

    mock_alert.assert_called_once_with(
        event["device_id"],
        event["tenant_id"],
        "editor",
    )
