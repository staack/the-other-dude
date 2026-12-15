"""Site alert rule evaluator -- periodic evaluation of operator-defined alert rules.

Runs every 5 minutes (configurable via ALERT_EVALUATION_INTERVAL_SECONDS).
Evaluates each enabled site_alert_rule against current data and creates/resolves
site_alert_events with hysteresis (consecutive_hits >= 2 before confirming).

Supported rule types:
  - device_offline_percent: site-scoped, % of devices offline
  - device_offline_count: site-scoped, count of offline devices
  - sector_signal_avg: sector-scoped, average signal below threshold (dBm)
  - sector_client_drop: sector-scoped, client count drop % over 1 hour

Uses AdminAsyncSessionLocal (bypasses RLS -- evaluation is system-level).
"""

import asyncio

import structlog
from sqlalchemy import text

from app.config import settings
from app.database import AdminAsyncSessionLocal

logger = structlog.get_logger(__name__)


async def _evaluate_condition(session, rule) -> bool:  # noqa: ANN001
    """Evaluate a single rule and return True if the alert condition is met."""
    rule_type = rule.rule_type
    site_id = str(rule.site_id)
    sector_id = str(rule.sector_id) if rule.sector_id else None
    threshold = float(rule.threshold_value)

    location = {"tenant_id": rule.tenant_id, "site_id": site_id, "sector_id": sector_id}
    if rule_type in ("device_offline_percent", "device_offline_count"):
        result = await session.execute(
            text("""
            SELECT count(*) AS total, count(*) FILTER (WHERE status = 'offline') AS offline
            FROM devices WHERE tenant_id = :tenant_id AND site_id = :site_id
        """),
            location,
        )
        counts = result.one()
        if rule_type == "device_offline_count":
            return counts.offline > threshold
        return counts.total > 0 and (counts.offline * 100 / counts.total) > threshold

    elif rule_type == "sector_signal_avg":
        if not sector_id:
            return False
        avg_result = await session.execute(
            text("""
                SELECT avg(wr.signal_strength) AS avg_signal
                FROM wireless_registrations wr
                JOIN devices d ON d.id = wr.device_id AND d.tenant_id = wr.tenant_id
                WHERE d.sector_id = :sector_id AND d.site_id = :site_id AND d.tenant_id = :tenant_id
                  AND wr.time > now() - interval '10 minutes'
            """),
            location,
        )
        row = avg_result.fetchone()
        if row is None or row.avg_signal is None:
            return False
        # Threshold is negative dBm (e.g., -75). Condition met when avg is worse (lower).
        return float(row.avg_signal) < threshold

    elif rule_type == "sector_client_drop":
        if not sector_id:
            return False

        # Current client count (last 10 minutes)
        current_result = await session.execute(
            text("""
                SELECT count(DISTINCT wr.mac_address) AS cnt
                FROM wireless_registrations wr
                JOIN devices d ON d.id = wr.device_id AND d.tenant_id = wr.tenant_id
                WHERE d.sector_id = :sector_id AND d.site_id = :site_id AND d.tenant_id = :tenant_id
                  AND wr.time > now() - interval '10 minutes'
            """),
            location,
        )
        current = current_result.fetchone().cnt

        # Previous client count (60-70 minutes ago)
        previous_result = await session.execute(
            text("""
                SELECT count(DISTINCT wr.mac_address) AS cnt
                FROM wireless_registrations wr
                JOIN devices d ON d.id = wr.device_id AND d.tenant_id = wr.tenant_id
                WHERE d.sector_id = :sector_id AND d.site_id = :site_id AND d.tenant_id = :tenant_id
                  AND wr.time BETWEEN now() - interval '70 minutes'
                                         AND now() - interval '60 minutes'
            """),
            location,
        )
        previous = previous_result.fetchone().cnt

        if previous == 0:
            return False

        drop_pct = ((previous - current) / previous) * 100
        return drop_pct > threshold

    else:
        logger.warning("unknown rule type", rule_type=rule_type, rule_id=str(rule.id))
        return False


async def _evaluate_rule(session, rule_id, interval: int) -> None:
    # PostgreSQL rechecks the due predicate after a concurrent updater commits.
    # The claim and the resulting event commit or roll back together.
    result = await session.execute(
        text("""
        UPDATE site_alert_rules r SET next_evaluation_at =
            now() + make_interval(secs => CAST(:interval AS double precision))
        WHERE r.id = :id AND r.enabled
          AND (r.next_evaluation_at IS NULL OR r.next_evaluation_at <= now())
          AND EXISTS (SELECT 1 FROM sites s WHERE s.id = r.site_id AND s.tenant_id = r.tenant_id)
          AND (r.sector_id IS NULL OR EXISTS (
              SELECT 1 FROM sectors s WHERE s.id = r.sector_id
                AND s.tenant_id = r.tenant_id AND s.site_id = r.site_id
          ))
        RETURNING r.*
    """),
        {"id": rule_id, "interval": interval},
    )
    rule = result.fetchone()
    if rule is None:
        return
    condition_met = await _evaluate_condition(session, rule)

    # Check for existing active event for this rule
    existing_result = await session.execute(
        text("""
            SELECT id, consecutive_hits FROM site_alert_events
            WHERE tenant_id = :tenant_id AND rule_id = :rule_id
              AND state = 'active'
            ORDER BY triggered_at DESC
            LIMIT 1
        """),
        {"tenant_id": rule.tenant_id, "rule_id": rule_id},
    )
    active_event = existing_result.fetchone()

    if condition_met:
        if active_event:
            # Already active -- increment consecutive hits
            await session.execute(
                text("""
                    UPDATE site_alert_events
                    SET consecutive_hits = consecutive_hits + 1
                    WHERE id = :event_id AND tenant_id = :tenant_id AND state = 'active'
                """),
                {"tenant_id": rule.tenant_id, "event_id": str(active_event.id)},
            )
        else:
            # No active event -- create one with consecutive_hits=1.
            # Events with consecutive_hits < 2 are considered "pending"
            # (not yet confirmed). On next evaluation if still met,
            # consecutive_hits increments to 2 (confirmed alert).
            severity = (
                "critical"
                if rule.rule_type in ("device_offline_percent", "device_offline_count")
                else "warning"
            )

            await session.execute(
                text("""
                    INSERT INTO site_alert_events
                        (tenant_id, site_id, sector_id, rule_id,
                         severity, message, state, consecutive_hits, triggered_at)
                    VALUES
                        (:tenant_id, :site_id, :sector_id, :rule_id,
                         :severity, :message, 'active', 1, now())
                """),
                {
                    "tenant_id": str(rule.tenant_id),
                    "site_id": str(rule.site_id),
                    "sector_id": str(rule.sector_id) if rule.sector_id else None,
                    "rule_id": rule_id,
                    "severity": severity,
                    "message": f"Alert rule '{rule.name}' condition met",
                },
            )

    else:
        # Condition not met
        if active_event:
            # Auto-resolve: condition cleared
            await session.execute(
                text("""
                    UPDATE site_alert_events
                    SET state = 'resolved', resolved_at = now()
                    WHERE id = :event_id AND tenant_id = :tenant_id AND state = 'active'
                """),
                {"tenant_id": rule.tenant_id, "event_id": str(active_event.id)},
            )


async def _evaluate_rules(interval: int) -> None:
    async with AdminAsyncSessionLocal() as session:
        ids = (
            (
                await session.execute(
                    text("""
            SELECT id FROM site_alert_rules WHERE enabled
              AND (next_evaluation_at IS NULL OR next_evaluation_at <= now())
            ORDER BY id
        """)
                )
            )
            .scalars()
            .all()
        )
    for rule_id in ids:
        try:
            async with AdminAsyncSessionLocal.begin() as session:
                await _evaluate_rule(session, rule_id, interval)
        except Exception:
            logger.exception("site alert evaluation failed", rule_id=str(rule_id))


async def alert_evaluation_loop() -> None:
    """Run alert rule evaluation on a configurable interval (default: 5 minutes)."""
    interval = getattr(settings, "ALERT_EVALUATION_INTERVAL_SECONDS", 300)
    while True:
        try:
            await _evaluate_rules(interval)
        except asyncio.CancelledError:
            break
        except Exception as e:
            logger.error("alert evaluation error", error=str(e))
        await asyncio.sleep(interval)
