from unittest.mock import AsyncMock

from app.services import alert_evaluator as alerts


async def test_changed_then_restored_ssh_key(monkeypatch):
    create = AsyncMock()
    resolve = AsyncMock()
    monkeypatch.setattr(alerts, "_create_alert_event", create)
    monkeypatch.setattr(alerts, "_resolve_alert", resolve)
    monkeypatch.setattr(alerts, "_get_channels_for_tenant", AsyncMock(return_value=[]))
    await alerts._ssh_identity_transition("dev", "org", "router", True)
    assert create.await_args.kwargs["metric"] == "ssh_host_key_changed"
    assert create.await_args.kwargs["severity"] == "critical"
    assert create.await_args.kwargs["tenant_id"] == "org"
    await alerts._ssh_identity_transition("dev", "org", "router", False)
    resolve.assert_awaited_once_with("dev", None, "ssh_host_key_changed")
    create.assert_awaited_once()
