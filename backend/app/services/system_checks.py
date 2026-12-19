"""Read-only operator checks. Only allowlisted aggregate fields leave the service."""

import asyncio
import io
import json
import logging
import shutil
import time
import zipfile
from datetime import datetime, timezone

import httpx
from sqlalchemy import text

from app.config import settings
from app.database import AdminAsyncSessionLocal
from app.observability import _check_nats, _check_postgres, _check_redis
from app.services.email_service import SMTPConfig, send_email
from app.services.email_templates import render_email

logger = logging.getLogger(__name__)
GIB = 1024**3


async def _http_probe(url):
    async with httpx.AsyncClient(timeout=4, trust_env=False) as client:
        response = await client.get(url)
        return {"status": "up" if response.status_code == 200 else "down"}


async def _timed(name, request):
    started = time.monotonic()
    try:
        result = await asyncio.wait_for(request, timeout=6)
        up = result["status"] == "up"
    except Exception:
        up = False
    return {
        "name": name,
        "ok": up,
        "detail": "Reachable" if up else "Unavailable",
        "latency_ms": round((time.monotonic() - started) * 1000, 1),
    }


async def dependencies():
    probes = {
        "PostgreSQL": _check_postgres(),
        "Redis": _check_redis(settings.REDIS_URL),
        "NATS": _check_nats(settings.NATS_URL),
        "OpenBao": _http_probe(settings.OPENBAO_ADDR.rstrip("/") + "/v1/sys/health?standbyok=true"),
    }
    if settings.PROMETHEUS_URL:
        probes["Prometheus"] = _http_probe(settings.PROMETHEUS_URL.rstrip("/") + "/-/ready")
    return list(await asyncio.gather(*(_timed(k, v) for k, v in probes.items())))


async def database_summary():
    async with AdminAsyncSessionLocal() as session:
        result = await session.execute(
            text("""
        SELECT current_setting('server_version_num')::int / 10000 AS major,
         (SELECT extversion FROM pg_extension WHERE extname='timescaledb') AS timescale,
         (SELECT version_num FROM alembic_version LIMIT 1) AS revision,
         (SELECT extract(epoch FROM now()-max(last_seen_at))::int FROM poller_heartbeats) AS age,
         pg_database_size(current_database()) AS db_bytes,
         count(*) AS routers,
         count(*) FILTER (WHERE b.created_at >= now()-interval '48 hours' AND b.encryption_tier=2
                 AND (b.commit_sha IS DISTINCT FROM d.verified_backup_sha OR d.backup_verified_at IS NOT NULL)
                 AND (d.backup_failed_at IS NULL OR d.backup_failed_at < b.created_at)) AS protected,
         count(*) FILTER (WHERE b.commit_sha=d.verified_backup_sha AND d.backup_verified_at IS NOT NULL) AS verified
        FROM devices d LEFT JOIN LATERAL (
          SELECT created_at,encryption_tier,commit_sha FROM config_backup_runs
          WHERE device_id=d.id AND tenant_id=d.tenant_id ORDER BY created_at DESC LIMIT 1
        ) b ON true WHERE d.device_type='routeros'
        """)
        )
        return result.mappings().one()


def storage():
    try:
        usage = shutil.disk_usage(settings.GIT_STORE_PATH)
        return {
            "name": "Backup storage",
            "ok": usage.free >= 2 * GIB and usage.free >= usage.total * 0.1,
            "detail": f"{usage.free / GIB:.1f} GiB free of {usage.total / GIB:.1f} GiB",
        }
    except OSError:
        return {"name": "Backup storage", "ok": False, "detail": "Backup path unavailable"}


async def report():
    checks = await dependencies()
    checks.append(await asyncio.to_thread(storage))
    try:
        row = await asyncio.wait_for(database_summary(), timeout=6)
        age = row["age"]
        checks.extend(
            [
                {
                    "name": "Poller heartbeat",
                    "ok": age is not None and 0 <= age <= 180,
                    "detail": f"{age}s ago" if age is not None else "No heartbeat",
                },
                {
                    "name": "Database compatibility",
                    "ok": row["major"] == 17
                    and row["timescale"] == "2.32.3"
                    and row["revision"] == "051",
                    "detail": f"PostgreSQL {row['major']} · TimescaleDB {row['timescale']} · schema {row['revision']} · {row['db_bytes'] / GIB:.2f} GiB",
                },
                {
                    "name": "Router backups",
                    "ok": row["routers"] == row["protected"],
                    "detail": f"{row['protected']} of {row['routers']} protected within 48h · {row['verified']} latest revisions verified",
                },
            ]
        )
    except Exception:
        checks.append(
            {
                "name": "Database inspection",
                "ok": False,
                "detail": "Could not check schema, heartbeat or backups",
            }
        )
    return {
        "checked_at": datetime.now(timezone.utc).isoformat(),
        "version": settings.APP_VERSION,
        "email_enabled": bool(settings.SYSTEM_ALERT_EMAIL),
        "checks": checks,
        "passed": all(c["ok"] for c in checks),
    }


def bundle(snapshot):
    # Never archive arbitrary exception text, raw metrics, logs, hostnames or settings.
    safe = {k: snapshot[k] for k in ("checked_at", "version", "passed")}
    safe["checks"] = [
        {k: c[k] for k in ("name", "ok", "detail", "latency_ms") if k in c}
        for c in snapshot["checks"]
    ]
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("system-checks.json", json.dumps(safe, indent=2))
        archive.writestr(
            "README.txt",
            "Point-in-time TOD system checks. Review before sharing. No router configuration, logs or credentials are included. This file is not a backup.\n",
        )
    return out.getvalue()


class HealthMonitor:
    """Notify only after a persistent failure and once on recovery."""

    def __init__(self):
        self.previous = set()
        self.reported = set()

    async def observe(self, snapshot):
        failing = {c["name"] for c in snapshot["checks"] if not c["ok"]}
        tested = {c["name"] for c in snapshot["checks"]}
        if "Database compatibility" in tested:
            tested.add("Database inspection")
        opened = (self.previous & failing) - self.reported
        recovered = (self.reported & tested) - failing
        self.previous = failing
        if not opened and not recovered:
            return
        title = "TOD system health · " + ("Attention needed" if opened else "Recovery")
        rows = tuple(
            (k, ", ".join(sorted(v)))
            for k, v in (
                ("Failing", opened),
                ("Recovered", recovered),
                ("Still failing", self.reported & failing),
            )
            if v
        )
        html = render_email(
            title,
            "The Other Dude · System Health",
            rows=rows,
            tone="critical" if opened else "resolved",
        )
        await send_email(
            settings.SYSTEM_ALERT_EMAIL,
            title,
            html,
            "\n".join(f"{name} · {value}" for name, value in rows),
            SMTPConfig(
                settings.SMTP_HOST,
                settings.SMTP_PORT,
                settings.SMTP_USER,
                settings.SMTP_PASSWORD,
                settings.SMTP_USE_TLS,
                settings.SMTP_FROM_ADDRESS,
            ),
        )
        self.reported = (self.reported - recovered) | opened


async def monitor():
    watcher = HealthMonitor()
    while True:
        try:
            await watcher.observe(await report())
        except Exception:
            logger.warning("System health notification check failed")
        await asyncio.sleep(60)
