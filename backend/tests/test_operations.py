import io
import json
import zipfile
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock

import pytest

from app.services import system_checks
from app.services.operations import backup_state, coverage, group_incidents
from app.services.outage_notifications import deliveries

NOW = datetime(2026, 12, 17, 2, 20, tzinfo=timezone.utc)


def test_coverage_and_backup_reasons():
    row = dict(
        device_type="routeros",
        enabled=True,
        backup_at=NOW - timedelta(hours=22),
        cron="0 2 * * *",
        schedule_start=NOW - timedelta(days=10),
        backup_failed_at=None,
    )
    assert backup_state(row, NOW) == "Overdue"
    missed = dict(row, backup_at=NOW - timedelta(hours=25))
    assert backup_state(missed, NOW - timedelta(minutes=10)) == "Overdue"
    assert backup_state(row, NOW - timedelta(minutes=10)) == "Current"
    assert backup_state(dict(row, cron="0 3 * * *"), NOW) == "Current"
    assert backup_state(dict(row, enabled=False), NOW) == "Disabled"
    assert backup_state(dict(row, device_type="snmp"), NOW) == "Not applicable"
    assert backup_state(dict(row, backup_failed_at=NOW), NOW) == "Failed"
    assert backup_state(dict(row, backup_at=None), NOW) == "Never backed up"
    r = dict(last_seen=NOW, sample_at=NOW, gap=False)
    cutoff = NOW - timedelta(minutes=5)
    assert coverage(r, cutoff) == "Current"
    assert coverage(dict(r, gap=True), cutoff) == "Delivery gap"
    assert coverage(dict(r, sample_at=None), cutoff) == "No samples in 24h"
    assert coverage(dict(r, sample_at=cutoff - timedelta(minutes=1)), cutoff) == "Stale metrics"
    assert coverage(dict(r, last_seen=cutoff - timedelta(minutes=1)), cutoff) == "Poll interrupted"


def test_grouping_follows_confirmed_paths_and_channel_boundaries():
    rows = [
        dict(id="leaf", upstream_id="mid", offline_at=NOW),
        dict(id="mid", upstream_id="root", offline_at=NOW),
        dict(id="root", upstream_id=None, offline_at=NOW),
        dict(id="late", upstream_id="root", offline_at=NOW + timedelta(minutes=6)),
    ]
    assert group_incidents(rows) == [
        {"root": "root", "members": ["root", "mid", "leaf"]},
        {"root": "late", "members": ["late"]},
    ]
    a, b = {"id": "a"}, {"id": "b"}
    batch = [({"device_id": r["id"]}, [a, b] if r["id"] == "leaf" else [a], r["id"]) for r in rows]
    notices = list(deliveries(batch, rows))
    assert len(notices) == 3
    assert notices[0][0]["value"] == 3
    assert notices[0][1] == [a] and notices[0][2] == "root"
    assert notices[-1] == ({"device_id": "leaf"}, [b], "leaf")
    assert len(list(deliveries(batch, []))) == 5


@pytest.mark.asyncio
async def test_system_mail_debounce_recovery_and_retries(monkeypatch):
    send = AsyncMock()
    monkeypatch.setattr(system_checks, "send_email", send)
    monitor = system_checks.HealthMonitor()

    def snapshot(ok):
        return {"checks": [{"name": "Redis", "ok": ok, "error": "private"}]}

    for ok in (False, True, False):
        await monitor.observe(snapshot(ok))
    send.assert_not_called()
    send.side_effect = RuntimeError()
    with pytest.raises(RuntimeError):
        await monitor.observe(snapshot(False))
    send.reset_mock(side_effect=True)
    for ok in (False, False, True, True):
        await monitor.observe(snapshot(ok))
    assert send.await_count == 2
    assert "Failing" in send.await_args_list[0].args[3]
    assert "Recovered" in send.await_args_list[1].args[3]
    assert "private" not in str(send.await_args_list)


def test_bundle_is_an_allowlist():
    data = {
        "checked_at": "now",
        "version": "test",
        "passed": False,
        "private": "SECRET",
        "checks": [
            {
                "name": "NATS",
                "ok": False,
                "detail": "Unavailable",
                "exception": "SECRET",
                "url": "SECRET",
            }
        ],
    }
    with zipfile.ZipFile(io.BytesIO(system_checks.bundle(data))) as z:
        assert set(z.namelist()) == {"README.txt", "system-checks.json"}
        assert all(b"SECRET" not in z.read(name) for name in z.namelist())
        assert not json.loads(z.read("system-checks.json"))["passed"]


@pytest.mark.asyncio
async def test_report_does_not_leak_probe_errors(monkeypatch, tmp_path):
    monkeypatch.setattr(system_checks.settings, "GIT_STORE_PATH", str(tmp_path))
    monkeypatch.setattr(system_checks.settings, "PROMETHEUS_URL", "")
    failure = AsyncMock(return_value={"status": "down", "error": "sensitive"})
    for name in ("_check_postgres", "_check_nats", "_check_redis", "_http_probe"):
        monkeypatch.setattr(system_checks, name, failure)
    monkeypatch.setattr(
        system_checks, "database_summary", AsyncMock(side_effect=ValueError("sensitive"))
    )
    data = await system_checks.report()
    assert not data["passed"]
    assert "sensitive" not in json.dumps(data)
    assert {c["name"] for c in data["checks"]} == {
        "NATS",
        "Redis",
        "PostgreSQL",
        "OpenBao",
        "Database inspection",
        "Backup storage",
    }


@pytest.mark.asyncio
async def test_checks_and_zip_require_no_prometheus(monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from app.routers.system_health import router
    from app.middleware.rbac import require_super_admin

    app = FastAPI()
    app.include_router(router)
    app.dependency_overrides[require_super_admin] = lambda: None
    client = TestClient(app)
    data = {"version": "test", "passed": True, "checked_at": "UTC", "checks": []}
    monkeypatch.setattr(system_checks, "report", AsyncMock(return_value=data))
    assert client.get("/system-health/checks").json() == data
    response = client.get("/system-health/diagnostics")
    assert response.headers["cache-control"] == "no-store"
    assert response.headers["content-type"] == "application/zip"
    assert zipfile.is_zipfile(io.BytesIO(response.content))
