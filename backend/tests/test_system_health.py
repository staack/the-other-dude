"""Offline access, fixed query and dashboard consistency checks."""

import json
from pathlib import Path
from uuid import uuid4

import httpx
import pytest
import yaml
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.middleware.tenant_context import CurrentUser, get_current_user
from app.routers import system_health as health


@pytest.fixture
def client(monkeypatch):
    app = FastAPI()
    app.include_router(health.router, prefix="/api")
    app.dependency_overrides[get_current_user] = lambda: CurrentUser(uuid4(), None, "super_admin")
    monkeypatch.setattr(health.settings, "PROMETHEUS_URL", "")
    from unittest.mock import AsyncMock

    monkeypatch.setattr("app.services.tunnel_health.tunnels", AsyncMock(return_value=[]))
    return TestClient(app)


@pytest.mark.parametrize("role", ["tenant_admin", "operator", "viewer"])
def test_system_health_is_global_admin_only(client, role):
    client.app.dependency_overrides[get_current_user] = lambda: CurrentUser(uuid4(), uuid4(), role)
    for path in ("", "/checks", "/diagnostics"):
        assert client.get("/api/system-health" + path).status_code == 403


def test_optional_and_fixed_inputs(client):
    response = client.get("/api/system-health")
    assert response.json() == {"status": "disabled"}
    assert response.headers["cache-control"] == "no-store"
    for arg in ["view=up", "window=30d"]:
        assert client.get("/api/system-health?" + arg).status_code == 422


def test_partial_data(client, monkeypatch):
    calls = []

    async def get(self, url, params):
        calls.append(params["query"])
        assert str(self.base_url) == "http://prometheus:9090/api/v1/"
        if params["query"] == health.REQUESTS:
            raise httpx.ConnectError("private error")
        if url == "query":
            series = {"metric": {"handler": "/api/test"}, "value": [10, "42"]}
        else:
            assert params["end"] - params["start"] == 86400
            assert params["step"] == 720
            series = {"metric": {}, "values": [[10, "0"], [20, "NaN"], [30, "+Inf"]]}
        return httpx.Response(
            200,
            request=httpx.Request("GET", self.base_url),
            json={"status": "success", "data": {"result": [series]}},
        )

    monkeypatch.setattr(health.settings, "PROMETHEUS_URL", "http://prometheus:9090")
    monkeypatch.setattr(httpx.AsyncClient, "get", get)
    result = client.get("/api/system-health?view=api&window=24h&query=arbitrary").json()
    assert set(calls) == set(health.QUERIES["api"].values())
    assert result["status"] == "ready"
    panels = result["panels"]
    assert panels["requests"] is None
    assert panels["p99"][0]["points"] == [[10, 0], [20, None], [30, None]]
    assert panels["endpoints"] == [{"name": "/api/test", "points": [[10, 42]]}]


def test_offline(client, monkeypatch):
    async def get(*args, **kwargs):
        raise httpx.ReadTimeout("private error")

    monkeypatch.setattr(health.settings, "PROMETHEUS_URL", "http://prometheus:9090")
    monkeypatch.setattr(httpx.AsyncClient, "get", get)
    response = client.get("/api/system-health")
    assert response.json()["status"] == "unavailable"
    assert "private error" not in response.text


def test_external_dashboards_agree_with_native_and_scrape_config():
    root = Path(__file__).resolve().parents[2]
    base = root / "infrastructure/observability"
    dashboards = base / "grafana/dashboards"
    jobs = {
        job["job_name"]
        for job in yaml.safe_load((base / "prometheus.yml").read_text())["scrape_configs"]
    }
    infrastructure = json.loads((dashboards / "infrastructure.json").read_text())
    for key, job in [("apiUp", "tod-api"), ("pollerUp", "tod-poller")]:
        expr = 'up{job="' + job + '"}'
        assert job in jobs
        assert any(t["expr"] == expr for p in infrastructure["panels"] for t in p["targets"])
        assert expr in health.QUERIES["services"][key]
    poller = json.loads((dashboards / "poller-status.json").read_text())
    success = next(p for p in poller["panels"] if p["title"] == "Poll Success Rate %")
    assert success["targets"][0]["expr"] == health.POLL_SUCCESS
    overlay = yaml.safe_load((root / "docker-compose.observability.yml").read_text())
    assert set(overlay["services"]) == {"api", "prometheus"}
    assert overlay["services"]["api"]["environment"]["PROMETHEUS_URL"] == "http://prometheus:9090"


def test_tunnels_without_prometheus(client, monkeypatch):
    from unittest.mock import AsyncMock

    peers = [{"name": "West", "state": "starting", "age": None, "attempts": 1}]
    monkeypatch.setattr("app.services.tunnel_health.tunnels", AsyncMock(return_value=peers))
    assert client.get("/api/system-health").json() == {"status": "disabled", "tunnels": peers}
    assert "tunnels" not in client.get("/api/system-health?view=poller").json()


def test_wireguard_freshness():
    from app.services.tunnel_health import describe, _starting

    row = {"started_at": 910, "observed_at": 999, "last_handshake": 820, "attempts": 2}
    assert _starting(row, 999)
    assert not _starting(row, 1000)
    assert describe(row, 1000) == {"state": "stale", "age": 180, "attempts": 2}
    assert describe(row, 999)["state"] == "connected"
    assert describe(row, 1020)["state"] == "unavailable"
    assert describe({}, 1000)["state"] == "unavailable"
    row["last_handshake"] = 0
    assert describe(row, 999)["state"] == "starting"
    assert describe(row, 1000)["state"] == "waiting"


@pytest.mark.asyncio
async def test_grace_is_peer_scoped_and_expires(monkeypatch):
    from unittest.mock import AsyncMock, MagicMock
    from app.services import tunnel_health as wg

    session = AsyncMock()
    factory = MagicMock()
    factory.return_value.__aenter__.return_value = session
    monkeypatch.setattr(wg, "AdminAsyncSessionLocal", factory)
    row = {"started_at": 950, "observed_at": 1000}
    monkeypatch.setattr(wg, "read_wg_status", lambda: {"peer": row})
    monkeypatch.setattr(wg.time, "time", lambda: 1000)
    session.scalar.return_value = "peer"
    assert await wg.in_startup_grace("device", "tenant")
    session.scalar.return_value = "other"
    assert not await wg.in_startup_grace("other", "tenant")
    session.scalar.side_effect = RuntimeError()
    assert not await wg.in_startup_grace("device", "tenant")
    row["started_at"] = 910
    assert not await wg.in_startup_grace("device", "tenant")
    assert session.scalar.await_count == 3
