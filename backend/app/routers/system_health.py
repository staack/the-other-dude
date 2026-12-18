"""Bounded, read-only Prometheus views for system administrators."""

import asyncio
import math
import time
from typing import Literal

import httpx
from fastapi import APIRouter, Depends, Response

from app.config import settings
from app.middleware.rbac import require_super_admin

router = APIRouter(dependencies=[Depends(require_super_admin)])

# A counter series may not exist until its first event. An error-only window
# is 0% success, while an idle window has no denominator and no percentage.
SUCCESS = '(sum(rate(mikrotik_poll_total{status="success"}[5m])) or vector(0))'
ATTEMPTS = 'sum(rate(mikrotik_poll_total{status=~"success|error"}[5m]))'
POLL_SUCCESS = f"100 * {SUCCESS} / ({ATTEMPTS} > 0)"
REQUESTS = "sum(rate(http_requests_total[5m]))"
POLLS = "sum(rate(mikrotik_poll_total[5m]))"
LATENCY = "sum by (le) (rate(http_request_duration_seconds_bucket[5m]))"
QUERIES = {
    "services": {
        "apiUp": 'min(up{job="tod-api"})',
        "pollerUp": 'min(up{job="tod-poller"})',
        "requests": REQUESTS,
        "polls": POLLS,
        "availability": 'min by (job) (up{job=~"tod-api|tod-poller"})',
        "serverErrors": 'sum(rate(http_requests_total{status=~"5.."}[5m]))',
    },
    "api": {
        "requests": REQUESTS,
        "inFlight": "sum(http_requests_in_progress)",
        "errors": 'sum by (status) (rate(http_requests_total{status=~"[45].."}[5m]))',
        **{f"p{q}": f"histogram_quantile(0.{q}, {LATENCY})" for q in (50, 95, 99)},
        "codes": "sum by (status) (increase(http_requests_total[1h]))",
        "endpoints": "topk(10, sum by (handler) (increase(http_requests_total[1h])))",
    },
    "poller": {
        "devices": "sum(mikrotik_devices_active)",
        "success": POLL_SUCCESS,
        "polls": POLLS,
        "connections": "sum(rate(mikrotik_device_connection_errors_total[5m]))",
        "duration": "sum(rate(mikrotik_poll_duration_seconds_sum[5m])) / (sum(rate(mikrotik_poll_duration_seconds_count[5m])) > 0)",
        "distribution": "sum by (le) (increase(mikrotik_poll_duration_seconds_bucket[5m]))",
        "outcomes": "sum by (status) (rate(mikrotik_poll_total[5m]))",
        "publications": "sum by (subject,status) (rate(mikrotik_nats_publish_total[5m]))",
        "locks": "sum by (status) (rate(mikrotik_redis_lock_total[5m]))",
    },
}
WINDOWS = {"1h": 3600, "6h": 21600, "24h": 86400, "7d": 604800}


async def read_panel(client: httpx.AsyncClient, key: str, expression: str, end: int, window: int):
    instant = key in {"codes", "endpoints"}
    params = {"query": expression, "timeout": "4s", "limit": 24}
    if instant:
        params["time"] = end
    else:
        params.update(start=end - window, end=end, step=window // 120)
    try:
        response = await client.get("query" if instant else "query_range", params=params)
        response.raise_for_status()
        payload = response.json()
        if payload["status"] != "success":
            return None
        series = []
        for item in payload["data"]["result"]:
            labels = item["metric"]
            name = " · ".join(
                str(labels[k]) for k in ("job", "handler", "subject", "status", "le") if k in labels
            )
            points = []
            for ts, raw in [item["value"]] if instant else item["values"]:
                value = float(raw)
                points.append([int(ts), value if math.isfinite(value) else None])
            series.append({"name": name, "points": points})
        return series
    except (httpx.HTTPError, ValueError, TypeError, KeyError, OverflowError):
        return None


@router.get("/system-health")
async def system_health(
    response: Response,
    view: Literal["services", "api", "poller"] = "services",
    window: Literal["1h", "6h", "24h", "7d"] = "1h",
):
    response.headers["Cache-Control"] = "no-store"
    extra = {}
    if view == "services":
        from app.services.tunnel_health import tunnels

        peers = await tunnels()
        if peers != []:
            extra["tunnels"] = peers
    if not settings.PROMETHEUS_URL:
        return {"status": "disabled", **extra}
    queries = QUERIES[view]
    end = int(time.time())
    async with httpx.AsyncClient(
        base_url=settings.PROMETHEUS_URL.rstrip("/") + "/api/v1/", timeout=5, trust_env=False
    ) as client:
        panels = await asyncio.gather(
            *(read_panel(client, key, expr, end, WINDOWS[window]) for key, expr in queries.items())
        )
    return {
        "status": "unavailable" if all(p is None for p in panels) else "ready",
        **extra,
        "end": end,
        "step": WINDOWS[window] // 120,
        "panels": dict(zip(queries, panels, strict=True)),
    }


@router.get("/system-health/checks")
async def checks(response: Response):
    from app.services.system_checks import report

    response.headers["Cache-Control"] = "no-store"
    return await report()


@router.get("/system-health/diagnostics")
async def diagnostics():
    from app.services.system_checks import bundle, report

    return Response(
        content=bundle(await report()),
        media_type="application/zip",
        headers={
            "Cache-Control": "no-store",
            "Content-Disposition": 'attachment; filename="tod-diagnostics.zip"',
        },
    )
