"""NATS subscribers for push rollback (auto) and push alert (manual).

- config.push.rollback.> -> load the pre-push binary backup after a template push
- config.push.alert.>    -> create alert for editor pushes
"""

import json
import logging
from typing import Any, Optional

from app.config import settings
from app.database import AdminAsyncSessionLocal
from app.models.alert import AlertEvent
from app.services import push_tracker, restore_service

logger = logging.getLogger(__name__)

_nc: Optional[Any] = None


async def _create_push_alert(
    device_id: str, tenant_id: str, push_type: str, detail: str | None = None
) -> None:
    """Create a high-priority alert for device offline after config push."""
    message = f"Device went offline after config {push_type} — rollback available"
    if detail:
        message = f"Device went offline after config {push_type}: {detail}"
    async with AdminAsyncSessionLocal() as session:
        alert = AlertEvent(
            device_id=device_id,
            tenant_id=tenant_id,
            status="firing",
            severity="critical",
            message=message[:1000],
        )
        session.add(alert)
        await session.commit()
    logger.info("Created push alert for device %s (type=%s)", device_id, push_type)


# A rollback reboots the router, and one push must cause at most one. The
# poller publishes a rollback event on every poll while the push is recent, and
# JetStream redelivers an event whose handler outlives the ack wait, so each
# push is claimed in Redis before anything is done. The claim also remembers a
# failed rollback whose alert has not been written yet, so a redelivery writes
# the alert without rolling back again.
_CLAIM_TTL_SECONDS = 3600
_ALERT_PENDING = "alert-pending:"


def _claim_key(event: dict) -> str:
    push = event.get("push_operation_id") or event.get("pre_push_commit_sha")
    return f"rollback:claim:{event.get('device_id')}:{push}"


async def handle_push_rollback(event: dict) -> None:
    """Auto-rollback: load the binary backup saved on the router before the push."""
    device_id = event.get("device_id")
    tenant_id = event.get("tenant_id")
    commit_sha = event.get("pre_push_commit_sha")

    if not all([device_id, tenant_id, commit_sha]):
        logger.warning("Push rollback event missing fields: %s", event)
        return

    redis = await push_tracker._get_redis()
    key = _claim_key(event)
    if not await redis.set(key, "running", nx=True, ex=_CLAIM_TTL_SECONDS):
        state = await redis.get(key)
        state = state.decode() if isinstance(state, bytes) else (state or "")
        if not state.startswith(_ALERT_PENDING):
            logger.info("Rollback for device %s already handled (%s)", device_id, state or "gone")
            return
        failure = state[len(_ALERT_PENDING) :]
    else:
        logger.warning(
            "AUTO-ROLLBACK: Device %s offline after template push, restoring to %s",
            device_id,
            commit_sha,
        )
        failure = None
        try:
            async with AdminAsyncSessionLocal() as session:
                result = await restore_service.rollback_to_pre_push(
                    device_id=device_id,
                    tenant_id=tenant_id,
                    commit_sha=commit_sha,
                    db_session=session,
                    automatic=True,
                )
                await session.commit()
            if result.get("status") == "committed":
                logger.info("Auto-rollback committed for device %s", device_id)
                await redis.set(key, "committed", ex=_CLAIM_TTL_SECONDS)
                return
            logger.warning("Auto-rollback did not commit for device %s", device_id)
            failure = str(result.get("message") or "the rollback did not commit")
        except restore_service.RestoreRefused as exc:
            logger.error("Auto-rollback refused for device %s: %s", device_id, exc)
            failure = str(exc)
        except Exception as exc:
            logger.error("Auto-rollback failed for device %s (%s)", device_id, type(exc).__name__)
            failure = f"the rollback stopped with {type(exc).__name__}"
        await redis.set(key, _ALERT_PENDING + failure[:500], ex=_CLAIM_TTL_SECONDS)

    # Keep the alert write outside the restore catch. Its failure must reach the callback.
    await _create_push_alert(
        device_id,
        tenant_id,
        "template (auto-rollback failed)",
        f"automatic rollback failed: {failure}",
    )
    await redis.set(key, "failed", ex=_CLAIM_TTL_SECONDS)


async def handle_push_alert(event: dict) -> None:
    """Alert: create notification for device offline after editor push."""
    device_id = event.get("device_id")
    tenant_id = event.get("tenant_id")
    push_type = event.get("push_type", "editor")

    if not device_id or not tenant_id:
        logger.warning("Push alert event missing fields: %s", event)
        return

    await _create_push_alert(device_id, tenant_id, push_type)


async def _on_rollback_message(msg) -> None:
    """NATS message handler for config.push.rollback.> subjects."""
    try:
        event = json.loads(msg.data.decode())
        await handle_push_rollback(event)
        await msg.ack()
    except Exception as e:
        logger.error("Error handling rollback message: %s", e)
        await msg.nak()


async def _on_alert_message(msg) -> None:
    """NATS message handler for config.push.alert.> subjects."""
    try:
        event = json.loads(msg.data.decode())
        await handle_push_alert(event)
        await msg.ack()
    except Exception as e:
        logger.error("Error handling push alert message: %s", e)
        await msg.nak()


async def start_push_rollback_subscriber() -> Optional[Any]:
    """Connect to NATS and subscribe to push rollback/alert events."""
    import nats

    global _nc
    try:
        logger.info("NATS push-rollback: connecting")
        _nc = await nats.connect(settings.NATS_URL)
        js = _nc.jetstream()
        await js.subscribe(
            "config.push.rollback.>",
            cb=_on_rollback_message,
            durable="api-push-rollback-consumer",
            stream="DEVICE_EVENTS",
            manual_ack=True,
        )
        await js.subscribe(
            "config.push.alert.>",
            cb=_on_alert_message,
            durable="api-push-alert-consumer",
            stream="DEVICE_EVENTS",
            manual_ack=True,
        )
        logger.info("Push rollback/alert subscriber started")
        return _nc
    except Exception as e:
        logger.error("Failed to start push rollback subscriber: %s", e)
        return None


async def stop_push_rollback_subscriber() -> None:
    """Gracefully close the NATS connection."""
    global _nc
    if _nc:
        await _nc.drain()
        _nc = None
