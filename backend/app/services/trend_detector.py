"""Signal trend detection -- hourly scan for signal degradation across active wireless links.

Compares 7-day rolling average vs 14-day baseline average per active link.
If the recent average has degraded beyond the configured threshold, creates
a site_alert_event with rule_type 'signal_degradation'.  Auto-resolves when
the condition clears.

Runs as an asyncio background task wired into the FastAPI lifespan.
Uses AdminAsyncSessionLocal (bypasses RLS -- trend detection is system-level).
"""

import asyncio

import structlog
from sqlalchemy import text

from app.config import settings
from app.database import AdminAsyncSessionLocal

logger = structlog.get_logger(__name__)


async def _detect_trends() -> None:
    """Scan all active/degraded wireless links for signal degradation trends."""
    async with AdminAsyncSessionLocal() as session:
        # Other worker lifespans also start the loop. Skip overlapping scans.
        if not await session.scalar(
            text("SELECT pg_try_advisory_xact_lock(hashtext('tod.trend_detector'))")
        ):
            return
        result = await session.execute(
            text("""
                SELECT wl.id, wl.tenant_id, d.site_id,
                       avg(wr.signal_strength) FILTER (
                           WHERE wr.time > now() - interval '7 days'
                       ) AS avg_7d,
                       avg(wr.signal_strength) AS avg_14d
                FROM wireless_links wl
                JOIN devices d ON d.id = wl.ap_device_id AND d.tenant_id = wl.tenant_id
                LEFT JOIN wireless_registrations wr
                  ON wr.tenant_id = wl.tenant_id AND wr.device_id = wl.ap_device_id
                 AND wr.mac_address = wl.client_mac
                 AND wr.time > now() - interval '14 days'
                WHERE wl.state IN ('active', 'degraded')
                  AND d.site_id IS NOT NULL
                GROUP BY wl.id, wl.tenant_id, d.site_id
            """)
        )
        links = result.fetchall()
        active = {}
        if links:
            events = await session.execute(
                text("""
                    SELECT tenant_id, link_id, id FROM site_alert_events
                    WHERE link_id IS NOT NULL AND rule_id IS NULL AND state = 'active'
                    ORDER BY id
                """)
            )
            for event in events:
                active.setdefault((event.tenant_id, event.link_id), event)

        degradations_found = 0
        resolved_count = 0

        for link in links:
            link_id = link.id
            tenant_id = link.tenant_id
            site_id = link.site_id
            avg_7d, avg_14d = link.avg_7d, link.avg_14d
            if avg_7d is None or avg_14d is None:
                continue

            # Signal values are negative dBm -- a more negative 7d avg means degradation.
            # delta = 14d_avg - 7d_avg: positive delta means 7d is worse (more negative).
            delta = float(avg_14d) - float(avg_7d)
            threshold = getattr(settings, "SIGNAL_DEGRADATION_THRESHOLD_DB", 5)
            condition_met = delta >= threshold

            active_event = active.get((tenant_id, link_id))

            if condition_met and not active_event:
                # Create new degradation alert event
                msg = (
                    f"Signal degraded {delta:.1f}dB over 2 weeks "
                    f"(from {float(avg_14d):.0f}dBm to {float(avg_7d):.0f}dBm)"
                )
                await session.execute(
                    text("""
                        INSERT INTO site_alert_events
                            (tenant_id, site_id, link_id, severity, message, state,
                             consecutive_hits, triggered_at)
                        VALUES
                            (:tenant_id, :site_id, :link_id, 'warning',
                             :message, 'active', 1, now())
                    """),
                    {
                        "tenant_id": str(tenant_id),
                        "site_id": str(site_id),
                        "link_id": str(link_id),
                        "message": msg,
                    },
                )
                degradations_found += 1

            elif not condition_met and active_event:
                # Auto-resolve: condition cleared
                await session.execute(
                    text("""
                        UPDATE site_alert_events
                        SET state = 'resolved', resolved_at = now()
                        WHERE id = :event_id
                    """),
                    {"event_id": str(active_event.id)},
                )
                resolved_count += 1

        await session.commit()

        logger.info(
            "trend detection complete",
            links_checked=len(links),
            degradations_found=degradations_found,
            resolved=resolved_count,
        )


async def trend_detection_loop() -> None:
    """Run trend detection on a configurable interval (default: hourly)."""
    interval = getattr(settings, "TREND_DETECTION_INTERVAL_SECONDS", 3600)
    while True:
        try:
            await _detect_trends()
        except asyncio.CancelledError:
            break
        except Exception as e:
            logger.error("trend detection error", error=str(e))
        await asyncio.sleep(interval)
