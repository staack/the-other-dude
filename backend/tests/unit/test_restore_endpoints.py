"""What the restore and emergency rollback endpoints answer, and when they alert.

A refusal changes nothing on the router and is answered with 409 and the
reason. Emergency rollback also raises the critical alert when it is refused,
because it is called when a device is already in trouble. Any result other
than ``committed`` raises it for both.
"""

import uuid
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi.testclient import TestClient

from app.database import get_db
from app.main import app
from app.middleware.tenant_context import CurrentUser, get_current_user
from app.routers import config_backups
from app.services.restore_service import RestoreBusy, RestoreRefused

SHA = "0123abcd" + "e" * 32


@pytest.fixture
def api(monkeypatch):
    monkeypatch.setattr(config_backups.limiter, "enabled", False)
    tenant_id, device_id = uuid.uuid4(), uuid.uuid4()
    backup = SimpleNamespace(commit_sha=SHA, created_at=datetime(2026, 12, 19, tzinfo=timezone.utc))
    found = MagicMock()
    found.scalar_one_or_none.return_value = backup
    db = AsyncMock()
    db.execute = AsyncMock(return_value=found)

    async def fake_db():
        yield db

    env = SimpleNamespace(
        restore=AsyncMock(),
        rollback=AsyncMock(),
        alert=AsyncMock(),
        found=found,
        base=f"/api/tenants/{tenant_id}/devices/{device_id}/config",
        tenant_id=tenant_id,
        device_id=device_id,
    )
    monkeypatch.setattr(config_backups.restore_service, "restore_config", env.restore)
    monkeypatch.setattr(config_backups.restore_service, "rollback_to_pre_push", env.rollback)
    monkeypatch.setattr(config_backups.restore_service, "raise_restore_alert", env.alert)

    old = app.dependency_overrides.copy()
    app.dependency_overrides[get_db] = fake_db
    app.dependency_overrides[get_current_user] = lambda: CurrentUser(
        user_id=uuid.uuid4(), tenant_id=tenant_id, role="operator"
    )
    try:
        env.client = TestClient(app)  # no lifespan: no NATS, no scheduler
        yield env
    finally:
        app.dependency_overrides.clear()
        app.dependency_overrides.update(old)


def _result(status, message="what happened"):
    return {"status": status, "message": message, "pre_backup_sha": "f" * 40, "method": "reset"}


def test_restore_refusal_is_409_with_the_reason_and_no_alert(api):
    api.restore.side_effect = RestoreRefused("Restore refused: the backup disables SSH.")
    response = api.client.post(f"{api.base}/restore", json={"commit_sha": SHA})
    assert response.status_code == 409
    assert response.json()["detail"] == "Restore refused: the backup disables SSH."
    api.alert.assert_not_awaited()


def test_committed_restore_does_not_alert(api):
    api.restore.return_value = _result("committed")
    response = api.client.post(f"{api.base}/restore", json={"commit_sha": SHA})
    assert response.status_code == 200 and response.json()["status"] == "committed"
    api.alert.assert_not_awaited()


@pytest.mark.parametrize("status", ["failed", "reverted"])
def test_restore_that_does_not_commit_raises_the_critical_alert(api, status):
    api.restore.return_value = _result(status, "r-a did not report back")
    response = api.client.post(f"{api.base}/restore", json={"commit_sha": SHA})
    assert response.status_code == 200 and response.json()["status"] == status
    api.alert.assert_awaited_once()
    device_id, tenant_id, message = api.alert.await_args.args
    assert (device_id, tenant_id) == (str(api.device_id), str(api.tenant_id))
    assert "r-a did not report back" in message


def test_rollback_loads_the_most_recent_push_and_reports_it(api):
    api.rollback.return_value = _result("committed")
    response = api.client.post(f"{api.base}/emergency-rollback")
    assert response.status_code == 200
    assert response.json()["rolled_back_to"] == SHA
    assert api.rollback.await_args.kwargs["commit_sha"] == SHA
    api.alert.assert_not_awaited()


def test_rollback_without_a_recorded_push_is_404(api):
    api.found.scalar_one_or_none.return_value = None
    response = api.client.post(f"{api.base}/emergency-rollback")
    assert response.status_code == 404
    api.rollback.assert_not_awaited()


def test_rollback_refused_for_a_missing_backup_alerts_and_is_409(api):
    api.rollback.side_effect = RestoreRefused("The pre-push backup x is not on r-a.")
    response = api.client.post(f"{api.base}/emergency-rollback")
    assert response.status_code == 409
    assert "is not on r-a" in response.json()["detail"]
    api.alert.assert_awaited_once()
    assert "is not on r-a" in api.alert.await_args.args[2]


def test_rollback_while_another_runs_is_409_without_an_alert(api):
    api.rollback.side_effect = RestoreBusy("Another restore or rollback is already running")
    response = api.client.post(f"{api.base}/emergency-rollback")
    assert response.status_code == 409
    api.alert.assert_not_awaited()


def test_failed_rollback_raises_the_critical_alert(api):
    api.rollback.return_value = _result("failed", "did not come back")
    response = api.client.post(f"{api.base}/emergency-rollback")
    assert response.status_code == 200 and response.json()["status"] == "failed"
    api.alert.assert_awaited_once()


def test_a_failed_alert_write_does_not_hide_the_result(api):
    api.restore.return_value = _result("failed")
    api.alert.side_effect = RuntimeError("database down")
    response = api.client.post(f"{api.base}/restore", json={"commit_sha": SHA})
    assert response.status_code == 200 and response.json()["status"] == "failed"


def test_viewer_cannot_restore_or_roll_back(api):
    app.dependency_overrides[get_current_user] = lambda: CurrentUser(
        user_id=uuid.uuid4(), tenant_id=api.tenant_id, role="viewer"
    )
    assert api.client.post(f"{api.base}/restore", json={"commit_sha": SHA}).status_code == 403
    assert api.client.post(f"{api.base}/emergency-rollback").status_code == 403
    api.restore.assert_not_awaited()
    api.rollback.assert_not_awaited()


# ---------------------------------------------------------------------------
# A changed SSH host key (TOD-SEC-001): refused before any login, and the
# operator is told which key was pinned, which one answered, and where to
# accept it, instead of a bare "failed".
# ---------------------------------------------------------------------------

PINNED_KEY = "SHA256:0GU1Y99Lf6RZmw+eDmD8buZe6dZmPdGwa8wWfTDDPIo"
PRESENTED_KEY = "SHA256:k81TZ4zLKZG9y3bl5RFFFWZ/uZ1WaZGYPSQ0d8ulHao"


def _host_key_changed():
    from app.services.device_ssh import HostKeyChangedError

    return HostKeyChangedError("192.0.2.1", PINNED_KEY, PRESENTED_KEY)


def test_manual_backup_refused_for_a_changed_host_key_is_409_with_both_fingerprints(
    api, monkeypatch
):
    run_backup = AsyncMock(side_effect=_host_key_changed())
    monkeypatch.setattr(config_backups.backup_service, "run_backup", run_backup)

    response = api.client.post(f"{api.base}/backups")

    assert response.status_code == 409, response.text
    detail = response.json()["detail"]
    assert PINNED_KEY in detail and PRESENTED_KEY in detail
    assert "accept" in detail.lower()


def test_any_other_backup_failure_stays_a_bare_502(api, monkeypatch):
    run_backup = AsyncMock(side_effect=RuntimeError("password=hunter2 rejected"))
    monkeypatch.setattr(config_backups.backup_service, "run_backup", run_backup)

    response = api.client.post(f"{api.base}/backups")

    assert response.status_code == 502
    assert response.json() == {"detail": "Backup failed."}


def test_restore_and_rollback_refused_for_a_changed_host_key_are_409(api):
    api.restore.side_effect = _host_key_changed()
    response = api.client.post(f"{api.base}/restore", json={"commit_sha": SHA})
    assert response.status_code == 409 and PRESENTED_KEY in response.json()["detail"]
    api.alert.assert_not_awaited()

    api.rollback.side_effect = _host_key_changed()
    response = api.client.post(f"{api.base}/emergency-rollback")
    assert response.status_code == 409 and PRESENTED_KEY in response.json()["detail"]
    # Emergency rollback is called when a device is already in trouble.
    api.alert.assert_awaited_once()


@pytest.mark.parametrize("state", ["committed", "failed", "refused"])
def test_background_restore_job(api, monkeypatch, state):
    from contextlib import asynccontextmanager

    storage = {}
    redis = AsyncMock()

    async def save(key, value, ex):
        assert ex in (900, 86400)
        storage[key] = value

    redis.set.side_effect = save
    redis.get.side_effect = storage.get
    monkeypatch.setattr(config_backups, "get_redis", AsyncMock(return_value=redis))
    session = AsyncMock()

    @asynccontextmanager
    async def factory():
        yield session

    monkeypatch.setattr(config_backups, "AsyncSessionLocal", factory)
    context = AsyncMock()
    monkeypatch.setattr(config_backups, "set_tenant_context", context)
    if state == "refused":
        api.restore.side_effect = RestoreRefused("firewall differs")
    else:
        api.restore.return_value = _result(state)
    started = api.client.post(f"{api.base}/restore-jobs", json={"commit_sha": SHA})
    assert started.status_code == 202
    url = f"{api.base}/restore-jobs/{started.json()['job_id']}"
    assert api.client.get(url).json()["status"] == state
    assert api.client.get(url.replace(str(api.device_id), str(uuid.uuid4()))).status_code == 404
    assert api.client.get(url.replace(str(api.tenant_id), str(uuid.uuid4()))).status_code == 403
    context.assert_awaited_once_with(session, str(api.tenant_id))
    assert api.restore.await_count == 1
    assert api.alert.await_count == int(state == "failed")
