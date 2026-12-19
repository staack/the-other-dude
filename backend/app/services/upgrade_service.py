"""Firmware upgrade orchestration service.

Handles single-device and mass firmware upgrades with:
- Mandatory pre-upgrade config backup
- NPK download and SFTP upload to device
- Reboot trigger and reconnect polling
- Post-upgrade version verification
- Sequential mass rollout with pause-on-failure
- Scheduled upgrades via APScheduler DateTrigger

All DB operations use AdminAsyncSessionLocal to bypass RLS since upgrade
jobs may span multiple tenants and run in background asyncio tasks.
"""

import asyncio
import logging
import re
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

import asyncssh
from app.services import device_ssh
from app.services.backup_service import _ssh_client_keys, _resolve_ssh_credentials
from sqlalchemy import text

from app.database import AdminAsyncSessionLocal
from app.services.event_publisher import publish_event
from app.services.firmware_service import FirmwareInputError, normalize_routeros_version

logger = logging.getLogger(__name__)

# Maximum time to wait for a device to reconnect after reboot (seconds)
_RECONNECT_TIMEOUT = 300  # 5 minutes
_RECONNECT_POLL_INTERVAL = 15  # seconds
_INITIAL_WAIT = 60  # Wait before first reconnect attempt (boot cycle)


class _CleanupError(RuntimeError):
    """Generated list of staging files requiring removal before reboot."""


def _upgrade_reason(exc: Exception) -> str:
    if isinstance(exc, (FirmwareInputError, _CleanupError)):
        return str(exc)
    return type(exc).__name__


async def start_upgrade(job_id: str) -> None:
    """Execute a single device firmware upgrade.

    Lifecycle: pending -> downloading -> uploading -> rebooting -> verifying -> completed/failed

    This function is designed to run as a background asyncio.create_task or
    APScheduler job. It never raises — all errors are caught and recorded
    in the FirmwareUpgradeJob row.
    """
    try:
        await _run_upgrade(job_id)
    except Exception as exc:
        logger.error("Uncaught exception in firmware upgrade %s: %s", job_id, type(exc).__name__)
        await _update_job(
            job_id, status="failed", error_message="Unexpected firmware upgrade failure"
        )


async def _publish_upgrade_progress(
    tenant_id: str,
    device_id: str,
    job_id: str,
    stage: str,
    target_version: str,
    message: str,
    error: str | None = None,
) -> None:
    """Publish firmware upgrade progress event to NATS (fire-and-forget)."""
    payload = {
        "event_type": "firmware_progress",
        "tenant_id": tenant_id,
        "device_id": device_id,
        "job_id": job_id,
        "stage": stage,
        "target_version": target_version,
        "message": message,
        "timestamp": datetime.now(timezone.utc).isoformat(),
    }
    if error:
        payload["error"] = error
    await publish_event(f"firmware.progress.{tenant_id}.{device_id}", payload)


async def _run_upgrade(job_id: str) -> None:
    """Internal upgrade implementation."""

    # Step 1: Load job
    async with AdminAsyncSessionLocal() as session:
        result = await session.execute(
            text("""
                SELECT j.id, j.device_id, j.tenant_id, j.target_version,
                       j.architecture, j.channel, j.status, j.confirmed_major_upgrade,
                       d.ip_address, d.hostname, d.encrypted_credentials,
                       d.routeros_version, d.encrypted_credentials_transit,
                       COALESCE(d.ssh_port, 22), cp.encrypted_credentials,
                       cp.encrypted_credentials_transit
                FROM firmware_upgrade_jobs j
                JOIN devices d ON d.id = j.device_id AND d.tenant_id = j.tenant_id
                LEFT JOIN credential_profiles cp ON cp.id = d.credential_profile_id
                    AND cp.tenant_id = d.tenant_id
                WHERE j.id = CAST(:job_id AS uuid)
            """),
            {"job_id": job_id},
        )
        row = result.fetchone()

    if not row:
        logger.error("Upgrade job %s not found", job_id)
        return

    (
        _,
        device_id,
        tenant_id,
        target_version,
        architecture,
        channel,
        status,
        confirmed_major,
        ip_address,
        hostname,
        encrypted_credentials,
        current_version,
        encrypted_credentials_transit,
        ssh_port,
        profile_credentials,
        profile_credentials_transit,
    ) = row

    device_id = str(device_id)
    tenant_id = str(tenant_id)
    hostname = hostname or ip_address

    # Skip if already running or completed
    if status not in ("pending", "scheduled"):
        logger.info("Upgrade job %s already in status %s — skipping", job_id, status)
        return

    logger.info(
        "Starting firmware upgrade for %s (%s): %s -> %s",
        hostname,
        ip_address,
        current_version,
        target_version,
    )

    # The initial SELECT can race another worker, cancellation or an abort.
    if not await _update_job(
        job_id,
        expected=("pending", "scheduled"),
        status="downloading",
        started_at=datetime.now(timezone.utc),
    ):
        return
    await _publish_upgrade_progress(
        tenant_id,
        device_id,
        job_id,
        "downloading",
        target_version,
        f"Downloading firmware {target_version} for {hostname}",
    )

    # Step 3: Check major version upgrade confirmation
    if current_version and target_version:
        current_major = current_version.split(".")[0] if current_version else ""
        target_major = target_version.split(".")[0]
        if current_major != target_major and not confirmed_major:
            await _update_job(
                job_id,
                status="failed",
                error_message="Major version upgrade requires explicit confirmation",
            )
            await _publish_upgrade_progress(
                tenant_id,
                device_id,
                job_id,
                "failed",
                target_version,
                f"Major version upgrade requires explicit confirmation for {hostname}",
                error="Major version upgrade requires explicit confirmation",
            )
            return

    # Step 4: Mandatory config backup
    logger.info("Running mandatory pre-upgrade backup for %s", hostname)
    try:
        from app.services import backup_service

        backup_result = await backup_service.run_backup(
            device_id=device_id,
            tenant_id=tenant_id,
            trigger_type="pre-upgrade",
        )
        backup_sha = backup_result["commit_sha"]
        await _update_job(job_id, pre_upgrade_backup_sha=backup_sha)
        logger.info("Pre-upgrade backup complete: %s", backup_sha[:8])
    except Exception as backup_err:
        logger.error("Pre-upgrade backup failed for %s: %s", hostname, type(backup_err).__name__)
        await _update_job(
            job_id,
            status="failed",
            error_message=(
                "Pre-upgrade SSH backup failed. Check the device SSH port and credentials "
                "or SSH key profile; allow its SSH login before retrying."
            ),
        )
        await _publish_upgrade_progress(
            tenant_id,
            device_id,
            job_id,
            "failed",
            target_version,
            f"Pre-upgrade backup failed for {hostname}",
            error="Pre-upgrade SSH backup failed. Check SSH port and credentials or SSH key profile.",
        )
        return

    # Decrypt device credentials (dual-read: Transit preferred, legacy fallback)
    if not any(
        (
            encrypted_credentials_transit,
            encrypted_credentials,
            profile_credentials_transit,
            profile_credentials,
        )
    ):
        await _update_job(job_id, status="failed", error_message="Device has no stored credentials")
        await _publish_upgrade_progress(
            tenant_id,
            device_id,
            job_id,
            "failed",
            target_version,
            f"No stored credentials for {hostname}",
            error="Device has no stored credentials",
        )
        return

    try:
        from app.services.crypto import decrypt_credentials_hybrid

        creds = await _resolve_ssh_credentials(
            encrypted_credentials_transit,
            encrypted_credentials,
            profile_credentials_transit,
            profile_credentials,
            tenant_id,
            decrypt=decrypt_credentials_hybrid,
        )
        ssh_username = creds.get("username", "")
        ssh_password = creds.get("password", "")
        ssh_options = {
            "port": ssh_port,
            "private_key": creds.get("private_key", ""),
            # Every SSH connection of the upgrade is verified against the
            # host key pinned for this device (app/services/device_ssh.py).
            "device_id": device_id,
        }
    except Exception as cred_err:
        await _update_job(
            job_id,
            status="failed",
            error_message=f"Failed to decrypt credentials: {type(cred_err).__name__}",
        )
        await _publish_upgrade_progress(
            tenant_id,
            device_id,
            job_id,
            "failed",
            target_version,
            f"Failed to decrypt credentials for {hostname}",
            error=type(cred_err).__name__,
        )
        return

    # Refuse incomplete package upgrades before downloading, uploading or rebooting.
    # RouterOS requires matching versions for every installed package, even disabled ones.
    try:
        installed_packages = await _get_installed_packages(
            ip_address, ssh_username, ssh_password, **ssh_options
        )
        use_main, extra_names = _package_plan(installed_packages, architecture, target_version)
    except Exception as package_err:
        reason = _upgrade_reason(package_err)
        message = f"Firmware package pre-flight failed: {reason}"
        await _update_job(job_id, status="failed", error_message=message)
        await _publish_upgrade_progress(
            tenant_id,
            device_id,
            job_id,
            "failed",
            target_version,
            f"Firmware upgrade refused for {hostname}",
            error=message,
        )
        return

    # Step 5: Download NPK
    logger.info("Downloading firmware %s for %s/%s", target_version, architecture, channel)
    try:
        from app.services.firmware_service import download_extra_packages, download_firmware

        npk_paths = []
        if use_main:
            npk_paths.append(await download_firmware(architecture, channel, target_version))
        if extra_names:
            npk_paths.extend(
                await download_extra_packages(architecture, target_version, extra_names)
            )
        logger.info("Firmware package set cached: %s", npk_paths)
    except Exception as dl_err:
        logger.error("Firmware download failed: %s", _upgrade_reason(dl_err))
        await _update_job(
            job_id,
            status="failed",
            error_message=f"Firmware download failed: {_upgrade_reason(dl_err)}",
        )
        await _publish_upgrade_progress(
            tenant_id,
            device_id,
            job_id,
            "failed",
            target_version,
            f"Firmware download failed for {hostname}",
            error=_upgrade_reason(dl_err),
        )
        return

    # Step 6: Upload NPK to device via SFTP
    await _update_job(job_id, status="uploading")
    await _publish_upgrade_progress(
        tenant_id,
        device_id,
        job_id,
        "uploading",
        target_version,
        f"Uploading firmware to {hostname}",
    )

    try:
        if (
            await _get_installed_packages(ip_address, ssh_username, ssh_password, **ssh_options)
            != installed_packages
        ):
            raise FirmwareInputError(
                "Installed package inventory changed during download; retry the upgrade"
            )
        await _upload_packages(ip_address, ssh_username, ssh_password, npk_paths, **ssh_options)
    except Exception as upload_err:
        logger.error("NPK upload failed for %s: %s", hostname, _upgrade_reason(upload_err))
        await _update_job(
            job_id,
            status="failed",
            error_message=f"NPK upload failed: {_upgrade_reason(upload_err)}",
        )
        await _publish_upgrade_progress(
            tenant_id,
            device_id,
            job_id,
            "failed",
            target_version,
            f"NPK upload failed for {hostname}",
            error=_upgrade_reason(upload_err),
        )
        return

    # Step 7: Trigger reboot
    await _update_job(job_id, status="rebooting")
    await _publish_upgrade_progress(
        tenant_id,
        device_id,
        job_id,
        "rebooting",
        target_version,
        f"Rebooting {hostname} for firmware install",
    )
    try:
        async with device_ssh.connect(
            device_id,
            ip_address,
            port=ssh_port,
            username=ssh_username,
            password=ssh_password or None,
            client_keys=_ssh_client_keys(ssh_options["private_key"]),
            agent_path=None,
            config=None,
            preferred_auth=("publickey", "password"),
            connect_timeout=30,
        ) as conn:
            # RouterOS will install NPK on boot
            await conn.run("/system reboot", check=False)
            logger.info("Reboot command sent to %s", hostname)
    except Exception as reboot_err:
        # Device may drop connection during reboot — this is expected
        logger.info(
            "Device %s dropped connection after reboot command (expected): %s",
            hostname,
            type(reboot_err).__name__,
        )

    # Step 8: Wait for reconnect
    logger.info("Waiting %ds before polling %s for reconnect", _INITIAL_WAIT, hostname)
    await asyncio.sleep(_INITIAL_WAIT)

    reconnected = False
    elapsed = 0
    while elapsed < _RECONNECT_TIMEOUT:
        if await _check_ssh_reachable(ip_address, ssh_username, ssh_password, **ssh_options):
            reconnected = True
            break
        await asyncio.sleep(_RECONNECT_POLL_INTERVAL)
        elapsed += _RECONNECT_POLL_INTERVAL

    if not reconnected:
        logger.error("Device %s did not reconnect within %ds", hostname, _RECONNECT_TIMEOUT)
        await _update_job(
            job_id,
            status="failed",
            error_message=f"Device did not reconnect within {_RECONNECT_TIMEOUT // 60} minutes after reboot",
        )
        await _publish_upgrade_progress(
            tenant_id,
            device_id,
            job_id,
            "failed",
            target_version,
            f"Device {hostname} did not reconnect within {_RECONNECT_TIMEOUT // 60} minutes",
            error="Reconnect timeout",
        )
        return

    # Step 9: Verify upgrade
    await _update_job(job_id, status="verifying")
    await _publish_upgrade_progress(
        tenant_id,
        device_id,
        job_id,
        "verifying",
        target_version,
        f"Verifying firmware version on {hostname}",
    )
    try:
        actual_version = await _get_device_version(
            ip_address, ssh_username, ssh_password, **ssh_options
        )
        if normalize_routeros_version(actual_version) == normalize_routeros_version(
            target_version
        ) and normalize_routeros_version(actual_version):
            actual_packages = await _get_installed_packages(
                ip_address, ssh_username, ssh_password, **ssh_options
            )
            mismatches = [
                name
                for name in installed_packages
                if name not in actual_packages or actual_packages[name].version != target_version
            ]
            if mismatches:
                raise FirmwareInputError(
                    "Installed packages did not reach the target release: " + ", ".join(mismatches)
                )
            logger.info(
                "Firmware upgrade verified for %s: %s",
                hostname,
                actual_version,
            )
            await _update_job(
                job_id,
                status="completed",
                completed_at=datetime.now(timezone.utc),
            )
            await _publish_upgrade_progress(
                tenant_id,
                device_id,
                job_id,
                "completed",
                target_version,
                f"Firmware upgrade to {target_version} completed on {hostname}",
            )
        else:
            logger.error(
                "Version mismatch for %s: expected %s, got %s",
                hostname,
                target_version,
                actual_version,
            )
            await _update_job(
                job_id,
                status="failed",
                error_message=f"Expected {target_version} but got {actual_version}",
            )
            await _publish_upgrade_progress(
                tenant_id,
                device_id,
                job_id,
                "failed",
                target_version,
                f"Version mismatch on {hostname}: expected {target_version}, got {actual_version}",
                error=f"Expected {target_version} but got {actual_version}",
            )
    except Exception as verify_err:
        logger.error(
            "Post-upgrade verification failed for %s: %s", hostname, _upgrade_reason(verify_err)
        )
        await _update_job(
            job_id,
            status="failed",
            error_message=f"Post-upgrade verification failed: {_upgrade_reason(verify_err)}",
        )
        await _publish_upgrade_progress(
            tenant_id,
            device_id,
            job_id,
            "failed",
            target_version,
            f"Post-upgrade verification failed for {hostname}",
            error=_upgrade_reason(verify_err),
        )


async def start_mass_upgrade(rollout_group_id: str) -> dict:
    """Execute a sequential mass firmware upgrade.

    Processes upgrade jobs one at a time. If any device fails,
    all remaining jobs in the group are paused.

    Returns summary dict with completed/failed/paused counts.
    """
    async with AdminAsyncSessionLocal() as session:
        result = await session.execute(
            text("""
                SELECT j.id, j.status, d.hostname
                FROM firmware_upgrade_jobs j
                JOIN devices d ON d.id = j.device_id
                WHERE j.rollout_group_id = CAST(:group_id AS uuid)
                ORDER BY j.created_at ASC
            """),
            {"group_id": rollout_group_id},
        )
        jobs = result.fetchall()

    if not jobs:
        logger.warning("No jobs found for rollout group %s", rollout_group_id)
        return {"completed": 0, "failed": 0, "paused": 0}

    completed = 0
    failed_device = None

    for job_id, current_status, hostname in jobs:
        job_id_str = str(job_id)

        # Only process pending/scheduled jobs
        if current_status not in ("pending", "scheduled"):
            if current_status == "completed":
                completed += 1
            continue

        logger.info("Mass rollout: upgrading device %s (job %s)", hostname, job_id_str)
        await start_upgrade(job_id_str)

        # Check if it completed or failed
        async with AdminAsyncSessionLocal() as session:
            result = await session.execute(
                text("SELECT status FROM firmware_upgrade_jobs WHERE id = CAST(:id AS uuid)"),
                {"id": job_id_str},
            )
            row = result.fetchone()

        if row and row[0] == "completed":
            completed += 1
        elif row and row[0] == "failed":
            failed_device = hostname
            logger.error("Mass rollout paused: %s failed", hostname)
            break

    # Pause remaining jobs if one failed
    paused = 0
    if failed_device:
        async with AdminAsyncSessionLocal() as session:
            result = await session.execute(
                text("""
                    UPDATE firmware_upgrade_jobs
                    SET status = 'paused'
                    WHERE rollout_group_id = CAST(:group_id AS uuid)
                      AND status IN ('pending', 'scheduled')
                    RETURNING id
                """),
                {"group_id": rollout_group_id},
            )
            paused = len(result.fetchall())
            await session.commit()

    return {
        "completed": completed,
        "failed": 1 if failed_device else 0,
        "failed_device": failed_device,
        "paused": paused,
    }


def schedule_upgrade(job_id: str, scheduled_at: datetime) -> None:
    """Schedule a firmware upgrade for future execution via APScheduler."""
    from app.services.backup_scheduler import backup_scheduler

    backup_scheduler.add_job(
        start_upgrade,
        trigger="date",
        run_date=scheduled_at,
        args=[job_id],
        id=f"fw_upgrade_{job_id}",
        name=f"Firmware upgrade {job_id}",
        max_instances=1,
        replace_existing=True,
    )
    logger.info("Scheduled firmware upgrade %s for %s", job_id, scheduled_at)


def schedule_mass_upgrade(rollout_group_id: str, scheduled_at: datetime) -> None:
    """Schedule a mass firmware upgrade for future execution."""
    from app.services.backup_scheduler import backup_scheduler

    backup_scheduler.add_job(
        start_mass_upgrade,
        trigger="date",
        run_date=scheduled_at,
        args=[rollout_group_id],
        id=f"fw_mass_upgrade_{rollout_group_id}",
        name=f"Mass firmware upgrade {rollout_group_id}",
        max_instances=1,
        replace_existing=True,
    )
    logger.info("Scheduled mass firmware upgrade %s for %s", rollout_group_id, scheduled_at)


async def cancel_upgrade(job_id: str) -> bool:
    """Only cancel unclaimed work. Other processes may own the timer."""
    from app.services.backup_scheduler import backup_scheduler

    if not await _update_job(
        job_id,
        expected=("pending", "scheduled"),
        status="failed",
        error_message="Cancelled by operator",
        completed_at=datetime.now(timezone.utc),
    ):
        return False
    try:
        backup_scheduler.remove_job(f"fw_upgrade_{job_id}")
    except Exception as exc:
        logger.debug("No local timer removed for %s (%s)", job_id, type(exc).__name__)
    logger.info("Upgrade job %s cancelled", job_id.replace("\r", "").replace("\n", ""))
    return True


async def retry_failed_upgrade(job_id: str) -> bool:
    """Only the request that resets a failed job may enqueue it."""
    if not await _update_job(
        job_id,
        expected=("failed",),
        status="pending",
        error_message=None,
        started_at=None,
        completed_at=None,
    ):
        return False
    asyncio.create_task(start_upgrade(job_id))
    logger.info("Retrying upgrade job %s", job_id)
    return True


async def resume_mass_upgrade(rollout_group_id: str) -> bool:
    """Only launch a runner if this request actually resumed paused work."""
    async with AdminAsyncSessionLocal() as session:
        result = await session.execute(
            text("""
                UPDATE firmware_upgrade_jobs
                SET status = 'pending'
                WHERE rollout_group_id = CAST(:group_id AS uuid)
                  AND status = 'paused'
                RETURNING id
            """),
            {"group_id": rollout_group_id},
        )
        if not result.fetchall():
            return False
        await session.commit()

    asyncio.create_task(start_mass_upgrade(rollout_group_id))
    logger.info("Resuming mass rollout %s", rollout_group_id)
    return True


async def abort_mass_upgrade(rollout_group_id: str) -> int:
    """Abort all remaining jobs in a paused mass rollout."""
    async with AdminAsyncSessionLocal() as session:
        result = await session.execute(
            text("""
                UPDATE firmware_upgrade_jobs
                SET status = 'failed',
                    error_message = 'Aborted by operator',
                    completed_at = NOW()
                WHERE rollout_group_id = CAST(:group_id AS uuid)
                  AND status IN ('pending', 'scheduled', 'paused')
                RETURNING id
            """),
            {"group_id": rollout_group_id},
        )
        aborted = len(result.fetchall())
        await session.commit()

    logger.info("Aborted %d remaining jobs in rollout %s", aborted, rollout_group_id)
    return aborted


# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------


async def _update_job(job_id: str, *, expected: tuple[str, ...] = (), **kwargs) -> bool:
    """Return whether the job matched the requested transition at write time."""
    sets = []
    params: dict = {"job_id": job_id}

    allowed = {"status", "started_at", "completed_at", "error_message", "pre_upgrade_backup_sha"}
    if kwargs.keys() - allowed:
        raise ValueError("Unsupported job update field")
    for key, value in kwargs.items():
        param_name = f"v_{key}"
        if value is None and key in ("error_message", "started_at", "completed_at"):
            sets.append(f"{key} = NULL")
        else:
            sets.append(f"{key} = :{param_name}")
            params[param_name] = value

    if not sets:
        return False

    guard = ""
    if expected:
        keys = {f"prior_{i}": value for i, value in enumerate(expected)}
        params.update(keys)
        guard = "AND status IN (" + ", ".join(f":{k}" for k in keys) + ")"

    async with AdminAsyncSessionLocal() as session:
        result = await session.execute(
            text(f"""
                UPDATE firmware_upgrade_jobs
                SET {", ".join(sets)}
                WHERE id = CAST(:job_id AS uuid) {guard}
                RETURNING id
            """),
            params,
        )
        changed = result.scalar_one_or_none() is not None
        await session.commit()
        return changed


@dataclass(frozen=True)
class InstalledPackage:
    version: str
    bundled: bool | None = False


async def _get_installed_packages(
    ip: str, username: str, password: str, *, port: int = 22, private_key: str = "", device_id
) -> dict[str, InstalledPackage]:
    """Include disabled installed packages, exclude server-only available entries.

    Older RouterOS releases lack `available`; the fallback is false. RouterOS 6
    bundled subpackages must be covered by the main NPK, not uploaded twice.
    Refuse scheduled package changes rather than silently applying them on reboot.
    """
    command = (
        ":foreach p in=[/system package find] do={"
        ':local a false; :local b "unknown"; '
        ":do {:set a [/system package get $p available]} on-error={}; "
        ":do {:set b [/system package get $p bundled]} on-error={}; "
        ':put ([/system package get $p name]."|".[/system package get $p version]."|".'
        '$a."|".$b."|".[/system package get $p scheduled])}'
    )
    async with device_ssh.connect(
        device_id,
        ip,
        port=port,
        username=username,
        password=password or None,
        client_keys=_ssh_client_keys(private_key),
        agent_path=None,
        config=None,
        preferred_auth=("publickey", "password"),
        connect_timeout=30,
    ) as conn:
        result = await conn.run(command, check=True, timeout=30)
    packages = {}
    for line in result.stdout.splitlines():
        if not line.strip():
            continue
        fields = line.strip().split("|")
        if len(fields) != 5:
            raise FirmwareInputError("Could not parse installed package inventory")
        name, version, available, bundled, scheduled = fields
        if (
            not re.fullmatch(r"[a-z][a-z0-9-]*", name)
            or available not in ("true", "false")
            or bundled not in ("true", "false", "unknown")
        ):
            raise FirmwareInputError("Invalid installed package inventory")
        if available == "true":
            continue
        if not normalize_routeros_version(version) or name in packages:
            raise FirmwareInputError("Unknown or duplicate installed package")
        if scheduled:
            raise FirmwareInputError(
                f"Package {name} has a scheduled change; resolve it before upgrading"
            )
        packages[name] = InstalledPackage(
            normalize_routeros_version(version),
            None if bundled == "unknown" else bundled == "true",
        )
    if not packages:
        raise FirmwareInputError(
            "Could not determine installed packages; no files uploaded or reboot issued"
        )
    return packages


def _package_plan(
    packages: dict[str, InstalledPackage], architecture: str, target: str
) -> tuple[bool, set[str]]:
    from app.services.firmware_service import _validate_package_target

    _validate_package_target(architecture, target)
    main_names = {"routeros", f"routeros-{architecture}"}
    main = set(packages) & main_names
    if not main and "system" not in packages:
        raise FirmwareInputError("Installed inventory has no RouterOS system package")
    for name, package in packages.items():
        _validate_package_target(architecture, package.version)
        if package.version.startswith("6.") and name not in main and package.bundled is None:
            raise FirmwareInputError(
                f"Could not determine whether RouterOS 6 package {name} is bundled"
            )
    if any(p.version.split(".")[0] != target.split(".")[0] for p in packages.values()):
        raise FirmwareInputError(
            "Package-layout migration across major releases requires the RouterOS updater"
        )
    current = packages[next(iter(main))].version if main else packages["system"].version
    # 7.13 split wireless out of the main package. A names-only inventory cannot
    # choose a driver for hardware which previously used the bundled driver.
    current_minor = int(current.split(".")[1].split("rc")[0].split("beta")[0])
    target_minor = int(target.split(".")[1].split("rc")[0].split("beta")[0])
    if target.startswith("7.") and current_minor < 13 <= target_minor:
        raise FirmwareInputError(
            "The 7.13 wireless package migration requires the RouterOS updater"
        )
    extras = {name for name, p in packages.items() if name not in main and not p.bundled}
    if not main and any(p.bundled for p in packages.values()):
        raise FirmwareInputError("Bundled packages have no matching main package")
    return bool(main), extras


async def _upload_packages(
    ip: str,
    username: str,
    password: str,
    paths: list[str],
    *,
    port: int = 22,
    private_key: str = "",
    device_id,
) -> None:
    """Stage a complete set under non-NPK names before making it installable.

    Never overwrite pre-existing NPKs. On failure remove only files created by this
    attempt, and surface cleanup failures so a later reboot cannot silently install
    an incomplete set left behind by a broken transfer.
    """
    attempt = uuid.uuid4().hex
    async with device_ssh.connect(
        device_id,
        ip,
        port=port,
        username=username,
        password=password or None,
        client_keys=_ssh_client_keys(private_key),
        agent_path=None,
        config=None,
        preferred_auth=("publickey", "password"),
        connect_timeout=30,
    ) as conn:
        async with conn.start_sftp_client() as sftp:
            lock = "/.tod-firmware-upgrade"
            try:
                await sftp.mkdir(lock)
            except Exception as exc:
                raise FirmwareInputError(
                    "Could not reserve the firmware staging directory; another upgrade may be "
                    "running, or a previous attempt needs cleanup"
                ) from exc
            created = set()
            staged = []
            try:
                existing = await sftp.listdir("/")
                if any(name.endswith(".npk") for name in existing):
                    raise FirmwareInputError(
                        "Router already contains NPK files; remove or install them before upgrading"
                    )
                for index, path in enumerate(paths):
                    source = Path(path)
                    temporary = f"/.tod-{attempt}-{index}.part"
                    destination = f"/{source.name}"
                    created.add(temporary)
                    async with sftp.open(temporary, "wb") as remote:
                        with source.open("rb") as local:
                            while chunk := local.read(65536):
                                await remote.write(chunk)
                    if (await sftp.stat(temporary)).size != source.stat().st_size:
                        raise FirmwareInputError(f"Incomplete package upload: {source.name}")
                    staged.append((temporary, destination))
                for temporary, destination in staged:
                    # The server may rename successfully before the connection
                    # drops. Track both names before awaiting its acknowledgement.
                    created.add(destination)
                    try:
                        await sftp.rename(temporary, destination)
                    except asyncssh.SFTPFileAlreadyExists:
                        # An operator placed a file after our inventory. It isn't ours.
                        created.remove(destination)
                        raise
                    created.remove(temporary)
                await sftp.rmdir(lock)
            except BaseException as exc:
                failures = []
                for remote_path in sorted(created):
                    try:
                        await sftp.remove(remote_path)
                    except asyncssh.SFTPNoSuchFile:
                        pass
                    except Exception:
                        failures.append(remote_path)
                try:
                    await sftp.rmdir(lock)
                except asyncssh.SFTPNoSuchFile:
                    pass
                except Exception:
                    failures.append(lock)
                if failures:
                    raise _CleanupError(
                        "Upload failed and cleanup was incomplete; remove these files before "
                        "rebooting: " + ", ".join(failures)
                    ) from exc
                raise


async def _check_ssh_reachable(
    ip: str, username: str, password: str, *, port: int = 22, private_key: str = "", device_id
) -> bool:
    """Check if a device is reachable via SSH."""
    try:
        async with device_ssh.connect(
            device_id,
            ip,
            port=port,
            username=username,
            password=password or None,
            client_keys=_ssh_client_keys(private_key),
            agent_path=None,
            config=None,
            preferred_auth=("publickey", "password"),
            connect_timeout=15,
        ) as conn:
            await conn.run("/system identity print", check=True)
            return True
    except Exception:
        return False


async def _get_device_version(
    ip: str, username: str, password: str, *, port: int = 22, private_key: str = "", device_id
) -> str:
    """Get the current RouterOS version from a device via SSH."""
    async with device_ssh.connect(
        device_id,
        ip,
        port=port,
        username=username,
        password=password or None,
        client_keys=_ssh_client_keys(private_key),
        agent_path=None,
        config=None,
        preferred_auth=("publickey", "password"),
        connect_timeout=30,
    ) as conn:
        result = await conn.run("/system resource print", check=True)
        # Parse version from output: "version: 7.17 (stable)"
        for line in result.stdout.splitlines():
            if "version" in line.lower():
                parts = line.split(":", 1)
                if len(parts) == 2:
                    return parts[1].strip()
    return ""
