"""System settings router — global SMTP configuration.

Super-admin only. Stores SMTP settings in system_settings table with
Transit encryption for passwords. Falls back to .env values.
"""

import logging
from typing import Optional

import httpx
import redis.asyncio as aioredis
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy import text

from app.config import settings
from app.database import AdminAsyncSessionLocal
from app.license import LicenseError, verify_license_key
from app.middleware.rbac import require_role
from app.services import winbox_remote
from app.services.email_service import SMTPConfig, send_test_email, test_smtp_connection

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/settings", tags=["settings"])

SMTP_KEYS = [
    "smtp_host",
    "smtp_port",
    "smtp_user",
    "smtp_password",
    "smtp_use_tls",
    "smtp_from_address",
    "smtp_provider",
]


class SMTPSettingsUpdate(BaseModel):
    smtp_host: str
    smtp_port: int = 587
    smtp_user: Optional[str] = None
    smtp_password: Optional[str] = None
    smtp_use_tls: bool = False
    smtp_from_address: str = "noreply@example.com"
    smtp_provider: str = "custom"


class SMTPTestRequest(BaseModel):
    to: str
    smtp_host: Optional[str] = None
    smtp_port: Optional[int] = None
    smtp_user: Optional[str] = None
    smtp_password: Optional[str] = None
    smtp_use_tls: Optional[bool] = None
    smtp_from_address: Optional[str] = None


async def _get_system_settings(keys: list[str]) -> dict:
    """Read settings from system_settings table."""
    async with AdminAsyncSessionLocal() as session:
        result = await session.execute(
            text("SELECT key, value FROM system_settings WHERE key = ANY(:keys)"),
            {"keys": keys},
        )
        return {row[0]: row[1] for row in result.fetchall()}


async def _set_system_settings(updates: dict, user_id: str) -> None:
    """Upsert settings into system_settings table."""
    async with AdminAsyncSessionLocal() as session:
        for key, value in updates.items():
            await session.execute(
                text("""
                    INSERT INTO system_settings (key, value, updated_by, updated_at)
                    VALUES (:key, :value, CAST(:user_id AS uuid), now())
                    ON CONFLICT (key) DO UPDATE
                    SET value = :value, updated_by = CAST(:user_id AS uuid), updated_at = now()
                """),
                {
                    "key": key,
                    "value": str(value) if value is not None else None,
                    "user_id": user_id,
                },
            )
        await session.commit()


async def get_smtp_config() -> SMTPConfig:
    """Get SMTP config from system_settings, falling back to .env."""
    db_settings = await _get_system_settings(SMTP_KEYS)

    return SMTPConfig(
        host=db_settings.get("smtp_host") or settings.SMTP_HOST,
        port=int(db_settings.get("smtp_port") or settings.SMTP_PORT),
        user=db_settings.get("smtp_user") or settings.SMTP_USER,
        password=db_settings.get("smtp_password") or settings.SMTP_PASSWORD,
        use_tls=(db_settings.get("smtp_use_tls") or str(settings.SMTP_USE_TLS)).lower() == "true",
        from_address=db_settings.get("smtp_from_address") or settings.SMTP_FROM_ADDRESS,
    )


@router.get("/smtp")
async def get_smtp_settings(user=Depends(require_role("super_admin"))):
    """Get current global SMTP configuration. Password is redacted."""
    db_settings = await _get_system_settings(SMTP_KEYS)

    return {
        "smtp_host": db_settings.get("smtp_host") or settings.SMTP_HOST,
        "smtp_port": int(db_settings.get("smtp_port") or settings.SMTP_PORT),
        "smtp_user": db_settings.get("smtp_user") or settings.SMTP_USER or "",
        "smtp_use_tls": (db_settings.get("smtp_use_tls") or str(settings.SMTP_USE_TLS)).lower()
        == "true",
        "smtp_from_address": db_settings.get("smtp_from_address") or settings.SMTP_FROM_ADDRESS,
        "smtp_provider": db_settings.get("smtp_provider") or "custom",
        "smtp_password_set": bool(db_settings.get("smtp_password") or settings.SMTP_PASSWORD),
        "source": "database" if db_settings.get("smtp_host") else "environment",
    }


@router.put("/smtp")
async def update_smtp_settings(
    data: SMTPSettingsUpdate,
    user=Depends(require_role("super_admin")),
):
    """Update global SMTP configuration."""
    updates = {
        "smtp_host": data.smtp_host,
        "smtp_port": str(data.smtp_port),
        "smtp_user": data.smtp_user,
        "smtp_use_tls": str(data.smtp_use_tls).lower(),
        "smtp_from_address": data.smtp_from_address,
        "smtp_provider": data.smtp_provider,
    }
    if data.smtp_password is not None:
        updates["smtp_password"] = data.smtp_password

    await _set_system_settings(updates, str(user.user_id))
    return {"status": "ok"}


@router.post("/smtp/test")
async def test_smtp(
    data: SMTPTestRequest,
    user=Depends(require_role("super_admin")),
):
    """Test SMTP connection and optionally send a test email."""
    # Use provided values or fall back to saved config
    saved = await get_smtp_config()
    config = SMTPConfig(
        host=data.smtp_host or saved.host,
        port=data.smtp_port if data.smtp_port is not None else saved.port,
        user=data.smtp_user if data.smtp_user is not None else saved.user,
        password=data.smtp_password if data.smtp_password is not None else saved.password,
        use_tls=data.smtp_use_tls if data.smtp_use_tls is not None else saved.use_tls,
        from_address=data.smtp_from_address or saved.from_address,
    )

    conn_result = await test_smtp_connection(config)
    if not conn_result["success"]:
        return conn_result

    if data.to:
        return await send_test_email(data.to, config)

    return conn_result


@router.delete("/winbox-sessions")
async def clear_winbox_sessions(user=Depends(require_role("super_admin"))):
    """Clear all WinBox remote session and rate-limit keys from Redis, first
    terminating the live worker sessions those keys refer to.

    Terminations come first deliberately: if this crashes mid-way, Redis
    still knows about the sessions and the background reconciliation can
    finish the job. Deleting the keys first used to return "ok, deleted N"
    while N sessions stayed live on customers' routers — holding worker
    slots and authenticated connections — until the reconciler's grace
    window expired.
    """
    terminated = 0
    terminate_failed = 0
    worker_unreachable = False
    try:
        sessions = await winbox_remote.list_sessions()
    except httpx.HTTPError:
        logger.warning("winbox worker unreachable; clearing Redis keys only", exc_info=True)
        worker_unreachable = True
        sessions = []
    for sess in sessions:
        session_id = sess.get("worker_session_id")
        if not session_id:
            continue
        try:
            await winbox_remote.terminate_session(session_id)
            terminated += 1
        except httpx.HTTPError:
            logger.warning("failed to terminate worker session %s", session_id, exc_info=True)
            terminate_failed += 1

    rd = aioredis.from_url(settings.REDIS_URL, decode_responses=True)
    try:
        deleted = 0
        for pattern in ["winbox-remote:*", "winbox-remote-rate:*"]:
            keys = []
            async for key in rd.scan_iter(match=pattern):
                keys.append(key)
            if keys:
                deleted += await rd.delete(*keys)
        return {
            "status": "ok",
            "deleted": deleted,
            "worker_terminated": terminated,
            "worker_terminate_failed": terminate_failed,
            "worker_unreachable": worker_unreachable,
        }
    finally:
        await rd.aclose()


# ---------------------------------------------------------------------------
# License status (any authenticated user)
# ---------------------------------------------------------------------------


LICENSE_KEY_SETTING = "license_key"


class LicenseKeyActivate(BaseModel):
    license_key: str


async def _active_license():
    """Return the verified stored license, or None.

    A stored key that no longer verifies (public key rotated, database edited)
    is reported rather than raising, so the UI can say so plainly instead of
    silently dropping the customer back to the free tier with no explanation.
    """
    stored = await _get_system_settings([LICENSE_KEY_SETTING])
    raw = (stored.get(LICENSE_KEY_SETTING) or "").strip()
    if not raw:
        return None, False
    try:
        return verify_license_key(raw, settings.LICENSE_PUBLIC_KEY), False
    except LicenseError as exc:
        logger.warning("Stored license key failed verification: %s", exc)
        return None, True


@router.get(
    "/license",
    summary="Get license status",
    dependencies=[Depends(require_role("viewer", "operator", "tenant_admin", "super_admin"))],
)
async def get_license_status():
    """Return current license tier, device limit, and actual device count.

    Signed-in users only: the count covers every organization on the install.
    """
    async with AdminAsyncSessionLocal() as session:
        result = await session.execute(text("SELECT count(*)::int FROM devices"))
        device_count = result.scalar() or 0

    active, key_invalid = await _active_license()

    if active:
        limit = active.devices  # None means unlimited
        tier = "commercial"
        licensee = active.licensee
    else:
        limit = settings.LICENSE_DEVICES
        tier = "commercial" if limit > 250 else "free"
        licensee = None

    return {
        "licensed_devices": limit,
        "actual_devices": device_count,
        "over_limit": False if limit is None else device_count > limit,
        "unlimited": limit is None,
        "tier": tier,
        "licensee": licensee,
        "key_invalid": key_invalid,
    }


@router.post("/license", summary="Activate a commercial license key")
async def activate_license(
    body: LicenseKeyActivate,
    user=Depends(require_role("super_admin")),
):
    """Verify and store a pasted license key.

    Verification is entirely local: the key is an Ed25519-signed blob checked
    against the public key shipped with the application. No network call is
    made, and nothing about the installation is reported anywhere.
    """
    try:
        info = verify_license_key(body.license_key, settings.LICENSE_PUBLIC_KEY)
    except LicenseError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    await _set_system_settings({LICENSE_KEY_SETTING: body.license_key.strip()}, str(user.user_id))
    logger.info(
        "License activated: licensee=%s devices=%s id=%s",
        info.licensee,
        info.devices,
        info.license_id,
    )
    return {
        "status": "ok",
        "licensee": info.licensee,
        "licensed_devices": info.devices,
        "unlimited": info.is_unlimited,
        "issued": info.issued,
        "license_id": info.license_id,
    }


@router.delete("/license", summary="Remove the stored license key")
async def remove_license(user=Depends(require_role("super_admin"))):
    """Clear the stored key and fall back to the free tier."""
    await _set_system_settings({LICENSE_KEY_SETTING: None}, str(user.user_id))
    logger.info("License key removed")
    return {"status": "ok"}
