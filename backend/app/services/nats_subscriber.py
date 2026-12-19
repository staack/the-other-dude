"""NATS JetStream subscriber for device status events from the Go poller.

Subscribes to device.status.> and updates device records in PostgreSQL.
This is a system-level process that needs to update devices across all tenants,
so it uses the admin engine (bypasses RLS).
"""

import asyncio
import json
import logging
import re
from datetime import datetime, timezone
from typing import Optional

import nats
from nats.js import JetStreamContext
from nats.aio.client import Client as NATSClient
from sqlalchemy import text

from app.config import settings
from app.database import AdminAsyncSessionLocal

logger = logging.getLogger(__name__)

_nats_client: Optional[NATSClient] = None

# Regex for RouterOS uptime strings like "42d14h23m15s", "14h23m15s", "23m15s", "3w2d"
_UPTIME_RE = re.compile(r"(?:(\d+)w)?(?:(\d+)d)?(?:(\d+)h)?(?:(\d+)m)?(?:(\d+)s)?")


def _parse_uptime(raw: str) -> int | None:
    """Parse a RouterOS uptime string into total seconds."""
    if not raw:
        return None
    m = _UPTIME_RE.fullmatch(raw)
    if not m:
        return None
    weeks = int(m.group(1) or 0)
    days = int(m.group(2) or 0)
    hours = int(m.group(3) or 0)
    minutes = int(m.group(4) or 0)
    seconds = int(m.group(5) or 0)
    total = weeks * 604800 + days * 86400 + hours * 3600 + minutes * 60 + seconds
    return total if total > 0 else None


async def on_device_status(msg) -> None:
    """Handle a device.status event published by the Go poller.

    Payload (JSON):
        device_id    (str)  — UUID of the device
        tenant_id    (str)  — UUID of the owning tenant
        status       (str)  — "online" or "offline"
        routeros_version (str | None) — e.g. "7.16.2"
        major_version    (int | None) — e.g. 7
        board_name       (str | None) — e.g. "RB4011iGS+5HacQ2HnD"
        last_seen        (str | None) — ISO-8601 timestamp
        error_kind       (str | None) — "certificate_changed" on an offline
            event when the poller refused a changed RouterOS API certificate,
            with tls_pinned_fingerprint, tls_observed_fingerprint and
            tls_observed_cert_fingerprint
        tls_new_pin_fingerprint (str | None) — set on the online event of the
            poll that pinned the certificate on first use
    """
    try:
        data = json.loads(msg.data)
        device_id = data.get("device_id")
        status = data.get("status")
        routeros_version = data.get("routeros_version")
        major_version = data.get("major_version")
        board_name = data.get("board_name")
        last_seen_raw = data.get("last_seen")
        serial_number = data.get("serial_number") or None
        firmware_version = data.get("firmware_version") or None
        uptime_seconds = _parse_uptime(data.get("uptime", ""))

        if not device_id or not status:
            logger.warning(
                "Received device.status event with missing device_id or status — skipping"
            )
            await msg.ack()
            return

        # Parse timestamp in Python — asyncpg needs datetime objects, not strings
        last_seen_dt = None
        if last_seen_raw:
            try:
                last_seen_dt = datetime.fromisoformat(last_seen_raw.replace("Z", "+00:00"))
            except (ValueError, AttributeError):
                last_seen_dt = datetime.now(timezone.utc)

        # A device that answered with a certificate other than its pinned one
        # is reported as offline with this error kind. The poller sent it no
        # login. See TOD-SEC-001 and poller/internal/device/pin.go.
        cert_changed = status == "offline" and data.get("error_kind") == "certificate_changed"
        tls_pinned = data.get("tls_pinned_fingerprint") or None
        tls_observed = data.get("tls_observed_fingerprint") or None
        tls_observed_cert = data.get("tls_observed_cert_fingerprint") or None
        if cert_changed and not (tls_pinned and tls_observed):
            cert_changed = False

        async with AdminAsyncSessionLocal() as session:
            # The certificate columns: set while the device presents another
            # certificate than the pin the poller compared against (a late
            # event about a pin that has since been replaced is ignored),
            # cleared when the device is online again, otherwise left alone.
            result = await session.execute(
                text(
                    """
                    WITH prev AS (
                        SELECT id, tls_cert_changed_at
                        FROM devices WHERE id = CAST(:device_id AS uuid)
                        FOR UPDATE
                    )
                    UPDATE devices d SET
                        status = :status,
                        routeros_version = COALESCE(:routeros_version, d.routeros_version),
                        routeros_major_version = COALESCE(:major_version, d.routeros_major_version),
                        model = COALESCE(:board_name, d.model),
                        serial_number = COALESCE(:serial_number, d.serial_number),
                        firmware_version = COALESCE(:firmware_version, d.firmware_version),
                        uptime_seconds = COALESCE(:uptime_seconds, d.uptime_seconds),
                        last_seen = COALESCE(:last_seen, d.last_seen),
                        tls_observed_fingerprint = CASE
                            WHEN CAST(:cert_changed AS boolean)
                                 AND d.tls_pin_fingerprint = CAST(:tls_pinned AS text)
                                THEN CAST(:tls_observed AS text)
                            WHEN CAST(:is_online AS boolean) THEN NULL
                            ELSE d.tls_observed_fingerprint END,
                        tls_observed_cert_fingerprint = CASE
                            WHEN CAST(:cert_changed AS boolean)
                                 AND d.tls_pin_fingerprint = CAST(:tls_pinned AS text)
                                THEN CAST(:tls_observed_cert AS text)
                            WHEN CAST(:is_online AS boolean) THEN NULL
                            ELSE d.tls_observed_cert_fingerprint END,
                        tls_cert_changed_at = CASE
                            WHEN CAST(:cert_changed AS boolean)
                                 AND d.tls_pin_fingerprint = CAST(:tls_pinned AS text)
                                THEN CASE
                                    WHEN d.tls_observed_fingerprint = CAST(:tls_observed AS text)
                                        THEN COALESCE(d.tls_cert_changed_at, NOW())
                                    ELSE NOW() END
                            WHEN CAST(:is_online AS boolean) THEN NULL
                            ELSE d.tls_cert_changed_at END,
                        updated_at = NOW()
                    FROM prev
                    WHERE d.id = prev.id
                    RETURNING prev.tls_cert_changed_at, d.tls_cert_changed_at
                    """
                ),
                {
                    "status": status,
                    "routeros_version": routeros_version,
                    "major_version": major_version,
                    "board_name": board_name,
                    "serial_number": serial_number,
                    "firmware_version": firmware_version,
                    "uptime_seconds": uptime_seconds,
                    "last_seen": last_seen_dt,
                    "device_id": device_id,
                    # Separate from :status: asyncpg cannot type one parameter
                    # that is both assigned to a varchar and compared as text.
                    "is_online": status == "online",
                    "cert_changed": cert_changed,
                    "tls_pinned": tls_pinned,
                    "tls_observed": tls_observed,
                    "tls_observed_cert": tls_observed_cert,
                },
            )
            row = result.fetchone()
            await session.commit()

            was_cert_changed = bool(row and row[0] is not None)
            is_cert_changed = bool(row and row[1] is not None)

            # The poll that pinned a certificate on first use says so once.
            new_pin = data.get("tls_new_pin_fingerprint") or None
            if row and status == "online" and new_pin and data.get("tenant_id"):
                from app.services.audit_service import log_action

                await log_action(
                    session,
                    data["tenant_id"],
                    None,
                    "device_tls_pin_recorded",
                    resource_type="device",
                    resource_id=str(device_id),
                    device_id=device_id,
                    details={
                        "source": "first_use",
                        "fingerprint": new_pin,
                        "certificate_sha256": data.get("tls_new_pin_cert_fingerprint") or None,
                    },
                )

        # Alert evaluation for offline/online status changes — non-fatal
        try:
            from app.services import alert_evaluator

            tenant_id = data.get("tenant_id", "")
            if cert_changed:
                # Its own alert instead of the offline one: the device is
                # reachable, and "offline" would send the operator to look
                # for an outage.
                if is_cert_changed:
                    await alert_evaluator.evaluate_certificate_changed(
                        device_id, tenant_id, tls_observed_cert
                    )
            elif status == "offline":
                await alert_evaluator.evaluate_offline(device_id, tenant_id)
            elif status == "online":
                if was_cert_changed:
                    await alert_evaluator.resolve_certificate_changed(device_id)
                await alert_evaluator.evaluate_online(device_id, tenant_id)
        except Exception as e:
            logger.warning(
                "Alert evaluation failed for device %s status=%s: %s", device_id, status, e
            )

        logger.info(
            "Device status updated",
            extra={
                "device_id": device_id,
                "status": status,
                "routeros_version": routeros_version,
            },
        )
        await msg.ack()

    except Exception as exc:
        logger.error(
            "Failed to process device.status event: %s",
            exc,
            exc_info=True,
        )
        try:
            await msg.nak()
        except Exception:
            pass  # If NAK also fails, NATS will redeliver after ack_wait


async def _subscribe_with_retry(js: JetStreamContext) -> None:
    """Subscribe to device.status.> with durable consumer, retrying if stream not ready."""
    max_attempts = 6  # ~30 seconds at 5s intervals
    for attempt in range(1, max_attempts + 1):
        try:
            await js.subscribe(
                "device.status.>",
                cb=on_device_status,
                durable="api-status-consumer",
                stream="DEVICE_EVENTS",
            )
            logger.info("NATS: subscribed to device.status.> (durable: api-status-consumer)")
            return
        except Exception as exc:
            if attempt < max_attempts:
                logger.warning(
                    "NATS: stream DEVICE_EVENTS not ready (attempt %d/%d): %s — retrying in 5s",
                    attempt,
                    max_attempts,
                    exc,
                )
                await asyncio.sleep(5)
            else:
                logger.warning(
                    "NATS: giving up on device.status.> after %d attempts: %s — API will run without real-time status updates",
                    max_attempts,
                    exc,
                )
                return


async def start_nats_subscriber() -> Optional[NATSClient]:
    """Connect to NATS and start the device.status.> subscription.

    Returns the NATS connection (must be passed to stop_nats_subscriber on shutdown).
    Raises on fatal connection errors after retry exhaustion.
    """
    global _nats_client

    logger.info("NATS: connecting")

    nc = await nats.connect(
        settings.NATS_URL,
        max_reconnect_attempts=-1,  # reconnect forever (pod-to-pod transient failures)
        reconnect_time_wait=2,
        error_cb=_on_error,
        reconnected_cb=_on_reconnected,
        disconnected_cb=_on_disconnected,
    )

    logger.info("NATS: connected")

    js = nc.jetstream()
    await _subscribe_with_retry(js)

    _nats_client = nc
    return nc


async def stop_nats_subscriber(nc: Optional[NATSClient]) -> None:
    """Drain and close the NATS connection gracefully."""
    if nc is None:
        return
    try:
        logger.info("NATS: draining connection...")
        await nc.drain()
        logger.info("NATS: connection closed")
    except Exception as exc:
        logger.warning("NATS: error during drain: %s", exc)
        try:
            await nc.close()
        except Exception:
            pass


async def _on_error(exc: Exception) -> None:
    logger.error("NATS error: %s", exc)


async def _on_reconnected() -> None:
    logger.info("NATS: reconnected")


async def _on_disconnected() -> None:
    logger.warning("NATS: disconnected")
