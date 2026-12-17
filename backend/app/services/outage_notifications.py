"""Optional short coalescing window for already authorized offline notifications."""

import asyncio
import logging

from sqlalchemy import text

from app.database import AdminAsyncSessionLocal
from app.services.notification_service import dispatch_notifications
from app.services.operations import group_incidents

logger = logging.getLogger(__name__)
_pending = {}
_tasks = set()


def enqueue(event, channels, hostname):
    tenant = event["tenant_id"]
    if tenant not in _pending:
        _pending[tenant] = []
        task = asyncio.create_task(_flush_after_window(tenant, _pending[tenant]))
        _tasks.add(task)
        task.add_done_callback(_tasks.discard)
    _pending[tenant].append((event, channels, hostname))


async def flush(tenant):
    batch = _pending.pop(tenant, [])
    if not batch:
        return
    try:
        async with asyncio.timeout(3), AdminAsyncSessionLocal() as session:
            result = await session.execute(
                text("""
                SELECT d.id::text AS id, d.upstream_id::text AS upstream_id, min(a.fired_at) AS offline_at
                FROM devices d JOIN alert_events a ON d.id=a.device_id AND d.tenant_id=a.tenant_id
                WHERE d.tenant_id=:tenant AND a.metric='offline' AND a.status='firing'
                    AND a.resolved_at IS NULL GROUP BY d.id,d.upstream_id
            """),
                {"tenant": tenant},
            )
            outages = result.mappings().all()
    except Exception:
        logger.warning("Dependency lookup unavailable, sending individual alerts")
        outages = []
    for event, channels, hostname in deliveries(batch, outages):
        await dispatch_notifications(event, channels, hostname)


def deliveries(batch, outages):
    # Group independently per destination. A channel cannot learn about any
    # device it wouldn't otherwise have received a notification for.
    channels = {}
    for event, targets, name in batch:
        for channel in targets:
            channels.setdefault(channel["id"], []).append((event, channel, name))
    for entries in channels.values():
        by_id = {event["device_id"]: (event, target, name) for event, target, name in entries}
        if len(entries) == len(by_id):
            for group in group_incidents([row for row in outages if row["id"] in by_id]):
                if len(group["members"]) < 2:
                    continue
                event, target, name = by_id[group["root"]]
                count = len(group["members"])
                yield (
                    {
                        **event,
                        "message": f"Probable upstream outage · {count} devices offline · See Fleet Health",
                        "value": count,
                    },
                    [target],
                    name,
                )
                for member in group["members"]:
                    del by_id[member]
        for event, target, name in entries:
            if event["device_id"] in by_id:
                yield event, [target], name


async def _flush_after_window(tenant, batch):
    await asyncio.sleep(15)
    if _pending.get(tenant) is batch:
        await flush(tenant)


async def drain():
    await asyncio.gather(*(flush(tenant) for tenant in list(_pending)), return_exceptions=True)
