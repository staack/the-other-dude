"""
Remote WinBox (Browser) endpoints — Xpra-based in-browser WinBox sessions.

All routes are tenant-scoped under /api/tenants/{tenant_id}/devices/{device_id}.
RBAC: operator+ required for all endpoints.
"""

import asyncio
import json
import logging
import uuid
from urllib.parse import quote
from datetime import datetime, timezone
from typing import Optional

import httpx
import nats
import redis.asyncio as aioredis
from fastapi import (
    APIRouter,
    Depends,
    HTTPException,
    Request,
    WebSocket,
    WebSocketDisconnect,
    status,
)
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.database import get_db
from app.middleware.rbac import require_operator_or_above
from app.middleware.rate_limit import limiter
from app.middleware.tenant_context import CurrentUser, get_current_user
from app.models.device import Device
from app.schemas.winbox_remote import (
    RemoteWinboxCreateRequest,
    RemoteWinboxSessionResponse,
    RemoteWinboxState,
    RemoteWinboxStatusResponse,
    RemoteWinboxTerminateResponse,
)
from app.services.audit_service import log_action
from app.services.winbox_remote import (
    WorkerCapacityError,
    WorkerLaunchError,
    create_session as worker_create_session,
    get_session as worker_get_session,
    terminate_session as worker_terminate_session,
)

logger = logging.getLogger(__name__)

router = APIRouter(tags=["winbox-remote"])

REDIS_PREFIX = "winbox-remote:"
# A new namespace avoids inheriting the old five-minute counters during upgrades.
RATE_PREFIX = "winbox-remote-rate:v2:"
SESSION_CREATE_LIMIT = 10
SESSION_CREATE_WINDOW_SECONDS = 60
_SESSION_RATE_SCRIPT = """
local count = tonumber(redis.call('GET', KEYS[1]) or '0')
local ttl = redis.call('TTL', KEYS[1])
if count >= tonumber(ARGV[1]) then
    if ttl < 0 then
        redis.call('EXPIRE', KEYS[1], ARGV[2])
        ttl = tonumber(ARGV[2])
    end
    return {0, ttl}
end
redis.call('INCR', KEYS[1])
if ttl < 0 then
    redis.call('EXPIRE', KEYS[1], ARGV[2])
end
return {1, 0}
"""

# ---------------------------------------------------------------------------
# Lazy NATS and Redis clients (same pattern as remote_access.py)
# ---------------------------------------------------------------------------

_nc: Optional[nats.aio.client.Client] = None
_redis: Optional[aioredis.Redis] = None


async def _get_nats() -> nats.aio.client.Client:
    """Get or create a shared NATS client."""
    global _nc
    if _nc is None or _nc.is_closed:
        _nc = await nats.connect(settings.NATS_URL)
    return _nc


async def _get_redis() -> aioredis.Redis:
    """Get or create a shared Redis client."""
    global _redis
    if _redis is None:
        _redis = aioredis.from_url(settings.REDIS_URL, decode_responses=True)
    return _redis


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _source_ip(request: Request) -> Optional[str]:
    return request.headers.get("x-real-ip") or (request.client.host if request.client else None)


async def _get_device(db: AsyncSession, tenant_id: uuid.UUID, device_id: uuid.UUID) -> Device:
    result = await db.execute(
        select(Device).where(Device.id == device_id, Device.tenant_id == tenant_id)
    )
    device = result.scalar_one_or_none()
    if not device:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Device not found")
    return device


async def _check_tenant_access(
    current_user: CurrentUser, tenant_id: uuid.UUID, db: AsyncSession
) -> None:
    if current_user.is_super_admin:
        from app.database import set_tenant_context

        await set_tenant_context(db, str(tenant_id))
        return
    if current_user.tenant_id != tenant_id:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Access denied: you do not belong to this tenant.",
        )


async def _check_rate_limit(user_id: uuid.UUID) -> None:
    """Allow ten create attempts per minute per user, across API workers."""
    rd = await _get_redis()
    key = f"{RATE_PREFIX}{user_id}"
    allowed, retry_after = await rd.eval(
        _SESSION_RATE_SCRIPT, 1, key, SESSION_CREATE_LIMIT, SESSION_CREATE_WINDOW_SECONDS
    )
    if not allowed:
        retry_after = max(1, int(retry_after))
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail=f"Too many Remote WinBox session requests. Try again in {retry_after} seconds.",
            headers={"Retry-After": str(retry_after)},
        )


def _valid_xpra_port(port: object) -> bool:
    # Worker pool in winbox-worker/cmd/worker/main.go.
    return type(port) is int and 10100 <= port <= 10119


async def _live_xpra_port(session_id: uuid.UUID, sess: dict) -> Optional[int]:
    """A Redis record can outlive the worker's assignment of a port."""
    try:
        info = await worker_get_session(str(session_id))
        if not info or info.get("worker_session_id") != str(session_id):
            return None
        if info.get("status") not in ("active", "grace"):
            return None
        port = info.get("ws_port")
        if _valid_xpra_port(port) and sess.get("xpra_ws_port") in (None, port):
            return port
    except Exception as exc:
        logger.warning("Cannot confirm desktop binding (%s)", type(exc).__name__)
    return None


async def _get_session_from_redis(session_id: str) -> Optional[dict]:
    rd = await _get_redis()
    raw = await rd.get(f"{REDIS_PREFIX}{session_id}")
    if raw is None:
        return None
    return json.loads(raw)


async def _save_session_to_redis(session_id: str, data: dict, ttl: int = 14400) -> None:
    rd = await _get_redis()
    await rd.setex(f"{REDIS_PREFIX}{session_id}", ttl, json.dumps(data, default=str))


async def _delete_session_from_redis(session_id: str) -> None:
    rd = await _get_redis()
    await rd.delete(f"{REDIS_PREFIX}{session_id}")


async def _open_tunnel(device_id: uuid.UUID, tenant_id: uuid.UUID, user_id: uuid.UUID) -> dict:
    """Open a TCP tunnel to device port 8291 via NATS request-reply."""
    payload = json.dumps(
        {
            "device_id": str(device_id),
            "tenant_id": str(tenant_id),
            "user_id": str(user_id),
            "target_port": 8291,
        }
    ).encode()

    try:
        nc = await _get_nats()
        msg = await nc.request("tunnel.open", payload, timeout=10)
    except Exception as exc:
        logger.error("NATS tunnel.open failed: %s", type(exc).__name__)
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Tunnel service unavailable",
        )

    try:
        data = json.loads(msg.data)
    except Exception:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Invalid response from tunnel service",
        )

    if "error" in data:
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=data["error"])

    return data


async def _close_tunnel(tunnel_id: str, tenant_id: uuid.UUID, device_id: uuid.UUID) -> bool:
    """Confirm closure or absence for this tenant and device."""
    try:
        nc = await _get_nats()
        payload = json.dumps(
            {"tunnel_id": tunnel_id, "device_id": str(device_id), "tenant_id": str(tenant_id)}
        ).encode()
        msg = await nc.request("tunnel.close", payload, timeout=10)
        reply = json.loads(msg.data)
        if reply == {"error": "tunnel not found"}:
            return True
        if isinstance(reply, dict) and reply.get("ok") is True and "error" not in reply:
            return True
        logger.warning(
            "Tunnel close rejected for %s", tunnel_id.replace("\r", "").replace("\n", "")
        )
    except Exception as exc:
        logger.warning(
            "Unconfirmed tunnel close for %s (%s)",
            tunnel_id.replace("\r", "").replace("\n", ""),
            type(exc).__name__,
        )
    return False


async def _rollback_worker_session(session_id: str) -> None:
    """Terminate a worker session during create rollback — never raises.

    A rollback runs while another exception is in flight, so this must not throw
    and mask the error that triggered it. A failure here is logged loudly rather
    than swallowed, because the cost is real: the session keeps a display, a WS
    port, one of ten concurrency slots and an authenticated connection to the
    device until the reconciliation sweep picks it up.

    Call this BEFORE closing the tunnel. The worker session holds the TCP
    connection that runs through the tunnel, and the poller only reaps a tunnel
    once ActiveConns() reaches zero — killing the session first is what lets that
    happen, whereas closing the tunnel first leaves the connection to be torn
    down from the far end.
    """
    try:
        await worker_terminate_session(session_id)
    except Exception as exc:
        logger.error(
            "rollback: could not terminate worker session %s (%s) — it will hold a "
            "slot until the reconciler sweeps it",
            session_id,
            exc,
        )


# ---------------------------------------------------------------------------
# POST — Create a Remote WinBox (Browser) session
# ---------------------------------------------------------------------------


@router.post(
    "/tenants/{tenant_id}/devices/{device_id}/winbox-remote-sessions",
    response_model=RemoteWinboxSessionResponse,
    summary="Create a Remote WinBox browser session",
    dependencies=[Depends(require_operator_or_above)],
)
@limiter.limit("30/minute")
async def create_winbox_remote_session(
    tenant_id: uuid.UUID,
    device_id: uuid.UUID,
    request: Request,
    body: RemoteWinboxCreateRequest = RemoteWinboxCreateRequest(),
    current_user: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> RemoteWinboxSessionResponse:
    """
    Create an Xpra-based WinBox session accessible via WebSocket in the browser.

    Flow: auth -> tenant check -> device exists -> duplicate check -> rate limit ->
    credential decrypt -> tunnel open -> worker create -> Redis save -> audit log.
    Full rollback on failure.
    """
    await _check_tenant_access(current_user, tenant_id, db)
    device = await _get_device(db, tenant_id, device_id)
    source_ip = _source_ip(request)

    # Check for duplicate active session for this user+device
    rd = await _get_redis()
    cursor = "0"
    while True:
        cursor, keys = await rd.scan(cursor=cursor, match=f"{REDIS_PREFIX}*", count=100)
        for key in keys:
            raw = await rd.get(key)
            if raw is None:
                continue
            try:
                sess = json.loads(raw)
            except Exception as exc:
                logger.debug("WinBox cached session decode failed (%s)", type(exc).__name__)
                continue
            if (
                sess.get("device_id") == str(device_id)
                and sess.get("user_id") == str(current_user.user_id)
                and sess.get("status") in ("creating", "active", "grace")
            ):
                # Verify the worker actually has this session — if not, clean up
                # the stale Redis entry instead of blocking the user.
                stale_sid = sess.get("session_id", "")
                try:
                    worker_info = await worker_get_session(stale_sid)
                except Exception:
                    worker_info = None
                if worker_info is None:
                    logger.warning("Cleaning stale Redis session %s (worker 404)", stale_sid)
                    tunnel_id = sess.get("tunnel_id")
                    if tunnel_id:
                        await _close_tunnel(tunnel_id, tenant_id, device_id)
                    await _delete_session_from_redis(stale_sid)
                    continue
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail="Active session already exists for this device",
                )
        if cursor == "0" or cursor == 0:
            break

    # Rate limit
    await _check_rate_limit(current_user.user_id)

    # Decrypt device credentials
    try:
        from app.services.crypto import decrypt_credentials_hybrid

        if device.encrypted_credentials_transit or device.encrypted_credentials:
            creds_json = await decrypt_credentials_hybrid(
                transit_ciphertext=device.encrypted_credentials_transit,
                legacy_ciphertext=device.encrypted_credentials,
                tenant_id=str(tenant_id),
                legacy_key=settings.get_encryption_key_bytes(),
            )
            creds = json.loads(creds_json)
            username = creds.get("username", "")
            password = creds.get("password", "")
        else:
            # Enrolled with a credential profile only: resolve it as the poller does.
            from app.services.device import _decrypt_profile_credentials

            resolved = (
                await _decrypt_profile_credentials(db, tenant_id, device.credential_profile_id)
                if device.credential_profile_id
                else None
            )
            if resolved is None:
                raise ValueError("no RouterOS credentials on the device or its profile")
            username, password = resolved
    except Exception as exc:
        logger.error("WinBox credential decryption failed (%s)", type(exc).__name__)
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Unable to retrieve device credentials",
        )

    # Open tunnel to device
    tunnel_data = None
    session_id = str(uuid.uuid4())
    now = datetime.now(timezone.utc)
    # Set once the worker may be holding a session for session_id. Everything after
    # the worker create — the Redis write above all — can fail, and until this flag
    # is consulted on the way out, such a failure strands a live session with no
    # record anywhere. That is the leak.
    worker_launched = False

    try:
        tunnel_data = await _open_tunnel(device_id, tenant_id, current_user.user_id)
        tunnel_id = tunnel_data.get("tunnel_id", "")
        tunnel_port = tunnel_data.get("local_port")

        if not isinstance(tunnel_port, int) or not (49000 <= tunnel_port <= 49100):
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Invalid port allocation from tunnel service",
            )

        # Create session on worker
        # Tunnel listener runs on the poller container, reachable via Docker DNS
        try:
            worker_resp = await worker_create_session(
                session_id=session_id,
                device_ip="tod_poller",
                device_port=tunnel_port,
                username=username,
                password=password,
                idle_timeout_seconds=body.idle_timeout_seconds,
                max_lifetime_seconds=body.max_lifetime_seconds,
            )
            worker_launched = True
        except WorkerCapacityError:
            # The worker refused before launching anything, so there is nothing to
            # terminate — this is the one failure mode that is unambiguously clean.
            await _close_tunnel(tunnel_id, tenant_id, device_id)
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="No capacity for new sessions",
            )
        except WorkerLaunchError as exc:
            # The worker attempted a launch and reported failure. Its own cleanup
            # should have run, but "should have" is not a guarantee worth a leaked
            # slot, and DELETE /sessions is idempotent, so ask anyway.
            await _rollback_worker_session(session_id)
            await _close_tunnel(tunnel_id, tenant_id, device_id)
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail=f"Session launch failed: {exc}",
            )
        except httpx.TransportError as exc:
            # AMBIGUOUS: we never got a response, but the worker may have completed
            # the launch. Assume it did. Broader than TimeoutException on purpose —
            # a dropped connection or protocol error mid-response is ambiguous in
            # exactly the same way. Over-terminating costs one idempotent request
            # that 404s; under-terminating costs a slot and a live connection to a
            # customer's router for up to max_lifetime.
            logger.error("Worker create did not respond for %s: %s", session_id, type(exc).__name__)
            await _rollback_worker_session(session_id)
            await _close_tunnel(tunnel_id, tenant_id, device_id)
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Session launch did not complete",
            )
        finally:
            # Zero credentials
            username = ""  # noqa: F841
            password = ""  # noqa: F841

        expires_at = datetime.fromisoformat(worker_resp.get("expires_at", now.isoformat()))
        max_expires_at = datetime.fromisoformat(worker_resp.get("max_expires_at", now.isoformat()))

        # Save session to Redis
        session_data = {
            "session_id": session_id,
            "tenant_id": str(tenant_id),
            "device_id": str(device_id),
            "user_id": str(current_user.user_id),
            "tunnel_id": tunnel_id,
            "tunnel_port": tunnel_port,
            "status": RemoteWinboxState.active.value,
            "created_at": now.isoformat(),
            "expires_at": expires_at.isoformat(),
            "max_expires_at": max_expires_at.isoformat(),
            "idle_timeout_seconds": body.idle_timeout_seconds,
            "max_lifetime_seconds": body.max_lifetime_seconds,
            "xpra_ws_port": worker_resp.get("xpra_ws_port"),
        }
        await _save_session_to_redis(session_id, session_data, ttl=body.max_lifetime_seconds + 60)

        # Audit log (fire-and-forget)
        try:
            await log_action(
                db,
                tenant_id,
                current_user.user_id,
                "winbox_remote_session_create",
                resource_type="device",
                resource_id=str(device_id),
                device_id=device_id,
                details={"session_id": session_id, "source_ip": source_ip},
                ip_address=source_ip,
            )
        except Exception as exc:
            logger.warning("Audit operation failed (%s)", type(exc).__name__)

        ws_path = (
            f"/api/tenants/{tenant_id}/devices/{device_id}/winbox-remote-sessions/{session_id}/ws"
        )

        return RemoteWinboxSessionResponse(
            session_id=uuid.UUID(session_id),
            websocket_path=ws_path,
            expires_at=expires_at,
            max_expires_at=max_expires_at,
            idle_timeout_seconds=body.idle_timeout_seconds,
            max_lifetime_seconds=body.max_lifetime_seconds,
            xpra_ws_port=worker_resp.get("xpra_ws_port"),
        )

    except HTTPException:
        raise
    except Exception as exc:
        # Full rollback. The worker session goes first: it holds the connection
        # running through the tunnel, and the tunnel is only reapable once that
        # connection is gone.
        logger.error("Unexpected error creating winbox remote session: %s", type(exc).__name__)
        if worker_launched:
            await _rollback_worker_session(session_id)
        if tunnel_data and tunnel_data.get("tunnel_id"):
            await _close_tunnel(tunnel_data["tunnel_id"], tenant_id, device_id)
        await _delete_session_from_redis(session_id)
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Session creation failed",
        )


# ---------------------------------------------------------------------------
# GET — Session status
# ---------------------------------------------------------------------------


@router.get(
    "/tenants/{tenant_id}/devices/{device_id}/winbox-remote-sessions/{session_id}",
    response_model=RemoteWinboxStatusResponse,
    summary="Get Remote WinBox session status",
    dependencies=[Depends(require_operator_or_above)],
)
async def get_winbox_remote_session(
    tenant_id: uuid.UUID,
    device_id: uuid.UUID,
    session_id: uuid.UUID,
    current_user: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> RemoteWinboxStatusResponse:
    await _check_tenant_access(current_user, tenant_id, db)

    sess = await _get_session_from_redis(str(session_id))
    if sess is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Session not found")

    if sess.get("tenant_id") != str(tenant_id) or sess.get("device_id") != str(device_id):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Session not found")

    return RemoteWinboxStatusResponse(
        session_id=uuid.UUID(sess["session_id"]),
        status=RemoteWinboxState(sess.get("status", "active")),
        created_at=datetime.fromisoformat(sess["created_at"]),
        expires_at=datetime.fromisoformat(sess["expires_at"]),
        max_expires_at=datetime.fromisoformat(sess["max_expires_at"]),
        idle_timeout_seconds=sess.get("idle_timeout_seconds", 600),
        max_lifetime_seconds=sess.get("max_lifetime_seconds", 7200),
        xpra_ws_port=sess.get("xpra_ws_port"),
    )


# ---------------------------------------------------------------------------
# GET — List sessions for a device
# ---------------------------------------------------------------------------


@router.get(
    "/tenants/{tenant_id}/devices/{device_id}/winbox-remote-sessions",
    response_model=list[RemoteWinboxStatusResponse],
    summary="List Remote WinBox sessions for a device",
    dependencies=[Depends(require_operator_or_above)],
)
async def list_winbox_remote_sessions(
    tenant_id: uuid.UUID,
    device_id: uuid.UUID,
    current_user: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> list[RemoteWinboxStatusResponse]:
    await _check_tenant_access(current_user, tenant_id, db)

    sessions = []
    rd = await _get_redis()
    cursor = "0"
    while True:
        cursor, keys = await rd.scan(cursor=cursor, match=f"{REDIS_PREFIX}*", count=100)
        for key in keys:
            raw = await rd.get(key)
            if raw is None:
                continue
            try:
                sess = json.loads(raw)
            except Exception as exc:
                logger.debug("WinBox cached session decode failed (%s)", type(exc).__name__)
                continue
            if sess.get("tenant_id") == str(tenant_id) and sess.get("device_id") == str(device_id):
                sessions.append(
                    RemoteWinboxStatusResponse(
                        session_id=uuid.UUID(sess["session_id"]),
                        status=RemoteWinboxState(sess.get("status", "active")),
                        created_at=datetime.fromisoformat(sess["created_at"]),
                        expires_at=datetime.fromisoformat(sess["expires_at"]),
                        max_expires_at=datetime.fromisoformat(sess["max_expires_at"]),
                        idle_timeout_seconds=sess.get("idle_timeout_seconds", 600),
                        max_lifetime_seconds=sess.get("max_lifetime_seconds", 7200),
                        xpra_ws_port=sess.get("xpra_ws_port"),
                    )
                )
        if cursor == "0" or cursor == 0:
            break

    return sessions


# ---------------------------------------------------------------------------
# DELETE — Terminate session (idempotent)
# ---------------------------------------------------------------------------


@router.delete(
    "/tenants/{tenant_id}/devices/{device_id}/winbox-remote-sessions/{session_id}",
    response_model=RemoteWinboxTerminateResponse,
    summary="Terminate a Remote WinBox session",
    dependencies=[Depends(require_operator_or_above)],
)
async def terminate_winbox_remote_session(
    tenant_id: uuid.UUID,
    device_id: uuid.UUID,
    session_id: uuid.UUID,
    request: Request,
    current_user: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> RemoteWinboxTerminateResponse:
    await _check_tenant_access(current_user, tenant_id, db)
    source_ip = _source_ip(request)

    sess = await _get_session_from_redis(str(session_id))

    # Idempotent — if already gone, return terminated
    if sess is None:
        return RemoteWinboxTerminateResponse(
            session_id=session_id,
            status=RemoteWinboxState.terminated,
            reason="Session already terminated or not found",
        )

    if sess.get("tenant_id") != str(tenant_id) or sess.get("device_id") != str(device_id):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Session not found")

    # Rollback order: worker -> tunnel -> redis -> audit
    await worker_terminate_session(str(session_id))

    tunnel_id = sess.get("tunnel_id")
    if tunnel_id and not await _close_tunnel(tunnel_id, tenant_id, device_id):
        # Keep the scoped ID for a repeated DELETE without reopening the desktop.
        sess.update(status=RemoteWinboxState.terminating.value, xpra_ws_port=None)
        rd = await _get_redis()
        await rd.set(f"{REDIS_PREFIX}{session_id}", json.dumps(sess), xx=True, keepttl=True)
        raise HTTPException(503, "Tunnel close unconfirmed. Retry termination.")

    await _delete_session_from_redis(str(session_id))

    try:
        await log_action(
            db,
            tenant_id,
            current_user.user_id,
            "winbox_remote_session_terminate",
            resource_type="device",
            resource_id=str(device_id),
            device_id=device_id,
            details={"session_id": str(session_id), "source_ip": source_ip},
            ip_address=source_ip,
        )
    except Exception as exc:
        logger.warning("Audit operation failed (%s)", type(exc).__name__)

    return RemoteWinboxTerminateResponse(
        session_id=session_id,
        status=RemoteWinboxState.terminated,
        reason="Terminated by user",
    )


# ---------------------------------------------------------------------------
# HTTP Proxy — Serve Xpra HTML5 client files from worker
# ---------------------------------------------------------------------------


@router.get(
    "/tenants/{tenant_id}/devices/{device_id}/winbox-remote-sessions/{session_id}/xpra/{path:path}",
    summary="Proxy Xpra HTML5 client files",
    dependencies=[Depends(require_operator_or_above)],
)
@router.get(
    "/tenants/{tenant_id}/devices/{device_id}/winbox-remote-sessions/{session_id}/xpra",
    summary="Proxy Xpra HTML5 client (root)",
    dependencies=[Depends(require_operator_or_above)],
)
async def proxy_xpra_html(
    tenant_id: uuid.UUID,
    device_id: uuid.UUID,
    session_id: uuid.UUID,
    request: Request,
    path: str = "",
    current_user: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> None:
    """Reverse-proxy HTTP requests to the Xpra HTML5 server inside the worker."""
    from starlette.responses import Response

    await _check_tenant_access(current_user, tenant_id, db)

    sess = await _get_session_from_redis(str(session_id))
    if sess is None:
        raise HTTPException(status_code=404, detail="Session not found")
    if sess.get("tenant_id") != str(tenant_id) or sess.get("device_id") != str(device_id):
        raise HTTPException(status_code=404, detail="Session not found")

    if not current_user.is_super_admin and sess.get("user_id") != str(current_user.user_id):
        raise HTTPException(403, "Not your session")
    if sess.get("status") not in ("active", "grace") or (
        datetime.now(timezone.utc) >= datetime.fromisoformat(sess["max_expires_at"])
    ):
        raise HTTPException(404, "Session not active")
    xpra_ws_port = await _live_xpra_port(session_id, sess)
    if xpra_ws_port is None:
        raise HTTPException(503, "Xpra port unavailable")

    # Proxy the request to Xpra's built-in HTTP server
    if any(part in {".", ".."} for part in path.split("/")) or "\\" in path:
        raise HTTPException(400, "Invalid Xpra asset path")
    target_url = httpx.URL(
        scheme="http", host="tod_winbox_worker", port=xpra_ws_port, path="/" + quote(path, safe="/")
    )
    try:
        async with httpx.AsyncClient(
            timeout=httpx.Timeout(10.0), trust_env=False, follow_redirects=False
        ) as client:
            proxy_resp = await client.get(
                target_url,
                params=dict(request.query_params),
            )
    except Exception as exc:
        logger.error("Xpra HTTP proxy error: %s", type(exc).__name__)
        raise HTTPException(status_code=502, detail="Xpra server unreachable")

    # The worker may have recycled the port while the request was in flight.
    if await _live_xpra_port(session_id, sess) != xpra_ws_port:
        raise HTTPException(503, "Desktop assignment changed")
    # httpx hands back the decoded body, so only type and caching are forwarded.
    return Response(
        content=proxy_resp.content,
        status_code=proxy_resp.status_code,
        headers=_proxied_response_headers(proxy_resp.headers),
    )


def _proxied_response_headers(upstream) -> dict[str, str]:
    """Headers to forward from xpra's HTTP server.  The body is already
    decoded by httpx, so Content-Encoding and Content-Length must not be."""
    return {
        k.lower(): v for k, v in upstream.items() if k.lower() in ("content-type", "cache-control")
    }


# ---------------------------------------------------------------------------
# WebSocket — Proxy browser <-> Xpra worker
# ---------------------------------------------------------------------------


def _requested_subprotocols(header: str | None) -> list[str]:
    """Parse a Sec-WebSocket-Protocol header into the list the client offered."""
    if not header:
        return []
    return [p.strip() for p in header.split(",") if p.strip()]


@router.websocket("/tenants/{tenant_id}/devices/{device_id}/winbox-remote-sessions/{session_id}/ws")
async def winbox_remote_ws_proxy(
    websocket: WebSocket,
    tenant_id: uuid.UUID,
    device_id: uuid.UUID,
    session_id: uuid.UUID,
) -> None:
    """
    Bidirectional WebSocket proxy between the browser and the worker's Xpra
    WebSocket. Authentication via access_token cookie or query param.

    1. Authenticate via cookie/query param token
    2. Validate session in Redis (ownership, status, expiry)
    3. Resolve Xpra WebSocket port from worker
    4. Accept browser WebSocket upgrade
    5. Proxy bidirectionally until close
    """
    # --- Auth: extract token from cookie or query param ---
    token = websocket.cookies.get(
        settings.COOKIE_PREFIX + "access_token"
    ) or websocket.query_params.get("token")
    if not token:
        await websocket.close(code=4001, reason="Authentication required")
        return

    from app.services.auth import get_redis, is_token_revoked, verify_token

    try:
        payload = verify_token(token, expected_type="access")
        if await is_token_revoked(await get_redis(), payload["sub"], float(payload["iat"])):
            await websocket.close(code=1008)
            return
    except Exception:
        await websocket.close(code=4001, reason="Invalid token")
        return

    user_id_str = payload.get("sub")
    user_tenant_str = payload.get("tenant_id")
    role = payload.get("role")

    if not user_id_str or not role:
        await websocket.close(code=4001, reason="Invalid token payload")
        return

    if role not in ("operator", "tenant_admin", "super_admin"):
        await websocket.close(code=4003, reason="Operator role required")
        return

    # Tenant access check
    if role != "super_admin":
        if user_tenant_str != str(tenant_id):
            await websocket.close(code=4003, reason="Tenant access denied")
            return

    # --- Session validation ---
    sess = await _get_session_from_redis(str(session_id))
    if sess is None:
        await websocket.close(code=4004, reason="Session not found")
        return

    if sess.get("tenant_id") != str(tenant_id) or sess.get("device_id") != str(device_id):
        await websocket.close(code=4004, reason="Session not found")
        return

    # Ownership check: user must own the session (or be super_admin)
    if role != "super_admin" and sess.get("user_id") != user_id_str:
        await websocket.close(code=4003, reason="Not your session")
        return

    sess_status = sess.get("status")
    if sess_status not in ("active", "grace"):
        await websocket.close(code=4004, reason=f"Session not active (status={sess_status})")
        return

    # Check max expiry
    max_expires = datetime.fromisoformat(sess["max_expires_at"])
    if datetime.now(timezone.utc) > max_expires:
        await websocket.close(code=4004, reason="Session expired")
        return

    xpra_ws_port = await _live_xpra_port(session_id, sess)
    if xpra_ws_port is None:
        await websocket.close(code=4004, reason="Xpra port unavailable")
        return

    # Connect to worker Xpra WebSocket, carrying the browser's requested
    # subprotocol (the xpra HTML5 client speaks "binary"), then accept the
    # browser with whatever xpra negotiated.
    import websockets

    worker_ws_url = f"ws://tod_winbox_worker:{xpra_ws_port}"
    requested = _requested_subprotocols(websocket.headers.get("sec-websocket-protocol"))

    try:
        async with websockets.connect(
            worker_ws_url, subprotocols=requested or None, max_size=None
        ) as worker_ws:
            # Check again with the upstream socket pinned, before relaying any frames.
            if await _live_xpra_port(session_id, sess) != xpra_ws_port:
                return
            await websocket.accept(subprotocol=worker_ws.subprotocol)

            async def browser_to_worker() -> None:
                try:
                    while True:
                        data = await websocket.receive_bytes()
                        await worker_ws.send(data)
                except WebSocketDisconnect:
                    pass
                except Exception as exc:
                    logger.debug("WinBox browser relay failed (%s)", type(exc).__name__)

            async def worker_to_browser() -> None:
                try:
                    async for message in worker_ws:
                        if isinstance(message, bytes):
                            await websocket.send_bytes(message)
                        else:
                            await websocket.send_text(message)
                except Exception as exc:
                    logger.debug("WinBox worker relay failed (%s)", type(exc).__name__)

            # Run both directions concurrently
            done, pending = await asyncio.wait(
                [
                    asyncio.create_task(browser_to_worker()),
                    asyncio.create_task(worker_to_browser()),
                ],
                return_when=asyncio.FIRST_COMPLETED,
            )
            for task in pending:
                task.cancel()

    except Exception as exc:
        logger.warning("WinBox WebSocket proxy error (%s)", type(exc).__name__)
    finally:
        try:
            await websocket.close()
        except Exception:
            pass
