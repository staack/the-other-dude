"""Regression checks for batching TimescaleDB writes within a single NATS message."""

import json
from datetime import datetime, timezone
from unittest.mock import AsyncMock, MagicMock

import pytest

from app.services import metrics_subscriber as metrics
from app.services import wireless_registration_subscriber as wireless
from app.services.metric_ingestion import BATCH_SIZE

EVENT = {"tenant_id": "tenant", "device_id": "device", "collected_at": "2026-10-05T12:00:00Z"}


@pytest.mark.parametrize(
    "handler,field,table,source,target",
    [
        (metrics._insert_interface_metrics, "interfaces", "interface_metrics", "name", "interface"),
        (
            metrics._insert_wireless_metrics,
            "wireless",
            "wireless_metrics",
            "interface",
            "interface",
        ),
        (
            metrics._insert_snmp_custom_metrics,
            "metrics",
            "snmp_metrics",
            "metric_name",
            "metric_name",
        ),
        (
            wireless._insert_registrations,
            "registrations",
            "wireless_registrations",
            "mac_address",
            "mac_address",
        ),
        (wireless._insert_rf_stats, "rf_stats", "rf_monitor_stats", "interface", "interface"),
    ],
)
async def test_batched_rows_preserve_identity_order_and_bindings(
    handler, field, table, source, target
):
    session = AsyncMock()
    await handler(session, {**EVENT, field: []})
    session.execute.assert_not_awaited()

    names = [str(i) for i in range(2 * BATCH_SIZE + 1)]
    # Only the envelope supplies device and tenant identity.
    rows = [{source: name, "tenant_id": "other", "device_id": "other"} for name in names]
    await handler(session, {**EVENT, field: rows})
    assert session.execute.await_count == 3
    actual = []
    for call, size in zip(
        session.execute.await_args_list, (BATCH_SIZE, BATCH_SIZE, 1), strict=True
    ):
        statement, params = call.args
        assert f"INSERT INTO {table}" in str(statement)
        batch = [params] if size == 1 else params
        assert len(batch) == size
        expected_keys = statement.compile().params.keys()
        for row in batch:
            assert row.keys() == expected_keys
            assert row["tenant_id"] == "tenant" and row["device_id"] == "device"
            assert row["time"] == datetime(2026, 10, 5, 12, tzinfo=timezone.utc)
            actual.append(row[target])
    assert actual == names
    session.commit.assert_not_awaited()


async def test_failed_later_batch_does_not_commit_or_ack(monkeypatch):
    session = AsyncMock()
    session.execute.side_effect = [None, RuntimeError("database write failed")]
    factory = MagicMock()
    factory.return_value.__aenter__.return_value = session
    monkeypatch.setattr(metrics, "AdminAsyncSessionLocal", factory)
    msg = AsyncMock()
    msg.data = json.dumps(
        {**EVENT, "type": "interfaces", "interfaces": [{"name": "eth"}] * (BATCH_SIZE + 1)}
    )
    await metrics.on_device_metrics(msg)
    assert session.execute.await_count == 2
    session.commit.assert_not_awaited()
    msg.ack.assert_not_awaited()
    msg.nak.assert_awaited_once()
