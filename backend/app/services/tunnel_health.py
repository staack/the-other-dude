"""WireGuard activity for System Health and bounded startup alert grace."""

import logging
import time

from sqlalchemy import text

from app.database import AdminAsyncSessionLocal
from app.services.vpn_service import read_wg_status

logger = logging.getLogger(__name__)


def _fresh(row: dict, now: int) -> bool:
    observed = row.get("observed_at")
    return type(observed) is int and 0 <= now - observed <= 20


def _starting(row: dict, now: int) -> bool:
    start = row.get("started_at")
    return type(start) is int and 0 <= now - start < 90 and _fresh(row, now)


def describe(row: dict, now: int) -> dict:
    stamp = row.get("last_handshake")
    age = now - stamp if type(stamp) is int and 0 < stamp <= now else None
    if not _fresh(row, now):
        state = "unavailable"
    elif age is not None and age < 180:
        state = "connected"
    elif _starting(row, now):
        state = "starting"
    else:
        state = "stale" if age is not None else "waiting"
    attempts = row.get("attempts")
    return {"state": state, "age": age, "attempts": attempts if type(attempts) is int else None}


async def tunnels() -> list[dict] | None:
    try:
        async with AdminAsyncSessionLocal() as db:
            result = await db.execute(
                text("""
                SELECT d.hostname, p.peer_public_key FROM vpn_peers p
                JOIN devices d ON d.id=p.device_id AND d.tenant_id=p.tenant_id
                WHERE p.is_enabled ORDER BY d.hostname, p.id
            """)
            )
            peers = result.all()
        status = read_wg_status()
        now = int(time.time())
        return [{"name": name, **describe(status.get(key, {}), now)} for name, key in peers]
    except Exception:
        logger.warning("WireGuard health unavailable")
        return None


async def in_startup_grace(device_id: str, tenant_id: str) -> bool:
    """Only defer offline alerts for recently observed targets of a restarting peer."""
    try:
        now = int(time.time())
        status = read_wg_status()
        if not any(_starting(row, now) for row in status.values()):
            return False
        async with AdminAsyncSessionLocal() as db:
            key = await db.scalar(
                text("""
                SELECT p.peer_public_key FROM vpn_targets t
                JOIN vpn_peers p ON p.id=t.peer_id AND p.tenant_id=t.tenant_id
                JOIN devices d ON d.id=t.device_id AND d.tenant_id=t.tenant_id
                WHERE t.device_id=:device AND t.tenant_id=:tenant AND p.is_enabled
                  AND d.upstream_id=p.device_id AND d.device_type='snmp'
                  AND d.last_seen > NOW() - INTERVAL '120 seconds'
            """),
                {"device": device_id, "tenant": tenant_id},
            )
        return _starting(status.get(key, {}), now)
    except Exception:
        logger.warning("Unable to verify WireGuard startup, evaluating offline alert normally")
        return False
