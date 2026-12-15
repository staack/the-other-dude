"""Rendering leaves the event loop available and keeps at most one report in flight."""

import asyncio
import threading
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from app.services import report_service as reports


@pytest.fixture
def report_data(monkeypatch):
    tenant = AsyncMock(return_value="Example")
    inventory = AsyncMock(return_value={"devices": []})
    monkeypatch.setattr(reports, "_report_slot", asyncio.Lock())
    monkeypatch.setattr(reports, "_get_tenant_name", tenant)
    monkeypatch.setattr(reports, "_device_inventory", inventory)
    return tenant, inventory


@pytest.mark.parametrize(
    "fmt,media", [("pdf", "application/pdf"), ("csv", "text/csv; charset=utf-8")]
)
async def test_renderer_releases_event_loop_and_keeps_data_on_request(
    report_data, monkeypatch, fmt, media
):
    tenant, inventory = report_data
    db, tenant_id = object(), uuid4()
    loop_thread = threading.get_ident()

    def render(report_type, data):
        assert threading.get_ident() != loop_thread
        assert report_type == "device_inventory"
        assert data["devices"] == []
        if fmt == "pdf":
            assert data["tenant_name"] == "Example"
        return b"rendered"

    monkeypatch.setattr(reports, f"_render_{fmt}", render)
    contents, content_type, filename = await reports.generate_report(
        db, tenant_id, "device_inventory", None, None, fmt
    )
    tenant.assert_awaited_once_with(db, tenant_id)
    inventory.assert_awaited_once_with(db, tenant_id, None, None)
    assert (contents, content_type) == (b"rendered", media)
    assert filename.startswith("device_inventory_") and filename.endswith(f".{fmt}")


async def test_cancelled_request_retains_its_slot_until_render_finishes(monkeypatch, report_data):
    tenant, _ = report_data
    loop = asyncio.get_running_loop()
    started = asyncio.Event()
    release = threading.Event()

    def render(_kind, _data):
        loop.call_soon_threadsafe(started.set)
        assert release.wait(timeout=5)
        return b"done"

    monkeypatch.setattr(reports, "_render_pdf", render)

    def submit():
        return asyncio.create_task(
            reports.generate_report(object(), uuid4(), "device_inventory", None, None)
        )

    first = submit()
    try:
        await asyncio.wait_for(started.wait(), timeout=3)
        first.cancel()
        with pytest.raises(asyncio.CancelledError):
            await first
        with pytest.raises(reports.ReportBusyError):
            await asyncio.wait_for(submit(), timeout=1)
        assert tenant.await_count == 1
    finally:
        release.set()

    async def wait_for_release():
        while reports._report_slot.locked():
            await asyncio.sleep(0.001)

    await asyncio.wait_for(wait_for_release(), timeout=3)
    assert (await asyncio.wait_for(submit(), timeout=3))[0] == b"done"
    assert tenant.await_count == 2


async def test_failed_query_or_render_releases_slot(monkeypatch, report_data):
    tenant, _ = report_data
    tenant.side_effect = [RuntimeError("database"), "Example", "Example"]

    def render(_kind, _data):
        raise ValueError("renderer")

    monkeypatch.setattr(reports, "_render_pdf", render)
    for failure in (RuntimeError, ValueError):
        with pytest.raises(failure):
            await asyncio.wait_for(
                reports.generate_report(object(), uuid4(), "device_inventory", None, None),
                timeout=3,
            )
    result = await asyncio.wait_for(
        reports.generate_report(object(), uuid4(), "device_inventory", None, None, "csv"), timeout=3
    )
    assert result[0].startswith(b"Hostname,")


async def test_busy_report_route_returns_retry_after_and_checks_access_first(report_data):
    from fastapi import HTTPException

    from app.middleware.tenant_context import CurrentUser
    from app.routers.reports import ReportRequest, generate_report_endpoint

    tenant, _ = report_data
    tenant_id = uuid4()
    user = CurrentUser(user_id=uuid4(), role="operator", tenant_id=tenant_id)
    body = ReportRequest(type="device_inventory")

    async with reports._report_slot:
        with pytest.raises(HTTPException) as busy:
            await generate_report_endpoint(tenant_id, body, user, object())
        assert busy.value.status_code == 503
        assert busy.value.headers["Retry-After"] == "5"

        with pytest.raises(HTTPException) as forbidden:
            await generate_report_endpoint(uuid4(), body, user, object())
        assert forbidden.value.status_code == 403
    tenant.assert_not_awaited()
