"""SSH-based config capture service for RouterOS devices.

This service handles:
1. capture_export()       — SSH to device, run /export compact, return stdout text
2. capture_binary_backup() — SSH to device, trigger /system backup save, SFTP-download result
3. run_backup()            — Orchestrate a full backup: capture + git commit + DB record

All functions are async (asyncssh is asyncio-native).

Security policy:
    Automated SSH jobs require an administrator-verified OpenSSH known_hosts file.

pygit2 calls are synchronous C bindings and MUST be wrapped in run_in_executor.
See Pitfall 3 in 04-RESEARCH.md.

Phase 30: ALL backups (manual, scheduled, pre-restore) are encrypted via OpenBao
Transit (Tier 2) before git commit. The server retains decrypt capability for
on-demand viewing. Raw files in git are ciphertext; the API decrypts on GET.
"""

import asyncio
import base64
import io
import json
import logging
from datetime import datetime, timezone

import asyncssh
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from app.models.credential_profile import CredentialProfile

from app.config import settings
from app.database import AdminAsyncSessionLocal, set_tenant_context
from app.models.config_backup import ConfigBackupRun
from app.models.device import Device
from app.services import git_store
from app.services.crypto import decrypt_credentials_hybrid

logger = logging.getLogger(__name__)

# Fixed backup file name on device flash — overwrites on each run so files
# don't accumulate. See Pitfall 4 in 04-RESEARCH.md.
_BACKUP_NAME = "portal-backup"


class BackupInputError(ValueError):
    """A local validation message safe to return to the operator."""


def _ssh_client_keys(private_key: str) -> list:
    """Use only the stored key; never inherit keys from the API host."""
    if not private_key:
        return []
    try:
        return [asyncssh.import_private_key(private_key)]
    except Exception:
        raise BackupInputError("Stored SSH private key could not be loaded") from None


async def _resolve_ssh_credentials(
    transit, legacy, profile_transit, profile_legacy, tenant_id, *, decrypt=None
) -> dict:
    """Prefer an explicit device key, then a profile key, then API passwords.

    Keep each credential set intact: a profile's key must never be paired with
    a different device username or password. RouterOS API resolution is unchanged.
    """
    decrypt = decrypt or decrypt_credentials_hybrid

    async def load(transit, legacy):
        return json.loads(
            await decrypt(transit, legacy, str(tenant_id), settings.get_encryption_key_bytes())
        )

    device = await load(transit, legacy) if transit or legacy else None
    if device and device.get("private_key"):
        return device
    profile = (
        await load(profile_transit, profile_legacy) if profile_transit or profile_legacy else None
    )
    if profile and profile.get("private_key"):
        return profile
    if device or profile:
        return device or profile
    raise BackupInputError(
        "No stored SSH credentials; configure a device credential or SSH key profile"
    )


async def _backup_credentials(session: AsyncSession, device: Device) -> dict:
    """Resolve SSH keys independently of the device's API password."""
    profile = None
    if device.credential_profile_id:
        result = await session.execute(
            select(CredentialProfile).where(
                CredentialProfile.id == device.credential_profile_id,
                CredentialProfile.tenant_id == device.tenant_id,
            )
        )
        profile = result.scalar_one_or_none()
    return await _resolve_ssh_credentials(
        device.encrypted_credentials_transit,
        device.encrypted_credentials,
        profile.encrypted_credentials_transit if profile else None,
        profile.encrypted_credentials if profile else None,
        device.tenant_id,
    )


async def capture_export(
    ip: str,
    port: int = 22,
    username: str = "",
    password: str = "",
    private_key: str = "",
) -> str:
    """SSH to a RouterOS device and capture /export compact output.

    Args:
        ip:       Device IP address.
        port:     SSH port (default 22; RouterOS default is 22).
        username: SSH login username.
        password: SSH login password.

    Returns:
        The raw RSC text from /export compact (may include RouterOS header line).

    Raises:
        asyncssh.Error: On SSH connection or command execution failure.
    """
    async with asyncssh.connect(
        ip,
        port=port,
        username=username,
        password=password or None,
        client_keys=_ssh_client_keys(private_key),
        agent_path=None,
        config=None,
        preferred_auth=("publickey", "password"),
        known_hosts=settings.SSH_KNOWN_HOSTS,
        connect_timeout=30,
    ) as conn:
        result = await conn.run("/export compact", check=True)
        return result.stdout


async def capture_binary_backup(
    ip: str,
    port: int = 22,
    username: str = "",
    password: str = "",
    private_key: str = "",
) -> bytes:
    """SSH to a RouterOS device, create a binary backup, SFTP-download it, then clean up.

    Uses a fixed backup name ({_BACKUP_NAME}.backup) so the file overwrites
    on subsequent runs, preventing flash storage accumulation.

    The cleanup (removing the file from device flash) runs in a try/finally
    block so cleanup failures don't mask the actual backup error but are
    logged for observability. See Pitfall 4 in 04-RESEARCH.md.

    Args:
        ip:       Device IP address.
        port:     SSH port (default 22).
        username: SSH login username.
        password: SSH login password.

    Returns:
        Raw bytes of the binary backup file.

    Raises:
        asyncssh.Error: On SSH connection, command, or SFTP failure.
    """
    async with asyncssh.connect(
        ip,
        port=port,
        username=username,
        password=password or None,
        client_keys=_ssh_client_keys(private_key),
        agent_path=None,
        config=None,
        preferred_auth=("publickey", "password"),
        known_hosts=settings.SSH_KNOWN_HOSTS,
        connect_timeout=30,
    ) as conn:
        # Step 1: Trigger backup creation on device flash.
        await conn.run(
            f"/system backup save name={_BACKUP_NAME} dont-encrypt=yes",
            check=True,
        )

        buf = io.BytesIO()
        try:
            # Step 2: SFTP-download the backup file.
            async with conn.start_sftp_client() as sftp:
                async with sftp.open(f"{_BACKUP_NAME}.backup", "rb") as f:
                    buf.write(await f.read())
        finally:
            # Step 3: Remove backup file from device flash (best-effort cleanup).
            try:
                await conn.run(f"/file remove {_BACKUP_NAME}.backup", check=True)
            except Exception as cleanup_err:
                logger.warning(
                    "Failed to remove backup file from device %s: %s",
                    ip,
                    type(cleanup_err).__name__,
                )

        return buf.getvalue()


class BackupProtectionError(RuntimeError):
    """Backup data could not be safely encrypted or opened."""


async def read_backup_file(
    session: AsyncSession, tenant_id: str, device_id: str, commit_sha: str, *, binary: bool = False
) -> bytes:
    """Read a backup for an authorized device. Never return ciphertext to a consumer."""
    from app.services.crypto import decrypt_data_transit

    raw = await asyncio.to_thread(
        git_store.read_file,
        tenant_id,
        commit_sha,
        device_id,
        "backup.bin" if binary else "export.rsc",
    )
    tier = await session.scalar(
        select(ConfigBackupRun.encryption_tier).where(
            ConfigBackupRun.tenant_id == tenant_id,
            ConfigBackupRun.device_id == device_id,
            ConfigBackupRun.commit_sha == commit_sha,
        )
    )
    # A Git tree also contains earlier revisions of other devices. A missing
    # run row for this SHA must never turn a Transit envelope into a script.
    try:
        if tier not in (None, 2):
            raise ValueError("Unsupported backup encryption tier")
        if tier == 2 or raw.startswith(b"vault:"):
            plaintext = await decrypt_data_transit(raw.decode("ascii"), tenant_id)
            raw = base64.b64decode(plaintext, validate=True) if binary else plaintext.encode()
        if not binary:
            raw.decode("utf-8")
            if not raw.strip() or raw.lstrip().startswith(b"vault:") or b"\x00" in raw:
                raise ValueError("Invalid RouterOS export")
        return raw
    except Exception:
        raise BackupProtectionError(
            "Cannot open this backup. Check OpenBao and the backup integrity."
        ) from None


async def run_backup(
    device_id: str,
    tenant_id: str,
    trigger_type: str,
    db_session: AsyncSession | None = None,
) -> dict:
    """Orchestrate a full config backup for a device.

    Steps:
    1. Load device from DB (ip_address, encrypted_credentials).
    2. Decrypt credentials using crypto.decrypt_credentials().
    3. Capture /export compact and binary backup concurrently via asyncio.gather().
    4. Compute line delta vs the most recent export.rsc in git (None for first backup).
    5. Commit both files to the tenant's bare git repo (run_in_executor for pygit2).
    6. Insert ConfigBackupRun record with commit SHA, trigger type, line deltas.
    7. Return summary dict.

    Args:
        device_id:    Device UUID as string.
        tenant_id:    Tenant UUID as string.
        trigger_type: 'scheduled' | 'manual' | 'pre-restore'
        db_session:   Optional AsyncSession with RLS context already set.
                      If None, uses AdminAsyncSessionLocal (for scheduler context).

    Returns:
        Backup metadata, or a "skipped" reason for an ineligible scheduled device.

    Raises:
        ValueError:    If device not found or missing credentials.
        asyncssh.Error: On SSH/SFTP failure.
    """
    loop = asyncio.get_event_loop()
    ts = datetime.now(timezone.utc).isoformat()

    # -----------------------------------------------------------------------
    # Step 1: Load device from DB
    # -----------------------------------------------------------------------
    if db_session is not None:
        session = db_session
        should_close = False
    else:
        # Scheduler context: use admin session (cross-tenant; RLS bypassed)
        session = AdminAsyncSessionLocal()
        should_close = True

    started = False
    try:
        from sqlalchemy import select

        if should_close:
            # Admin session doesn't have RLS context — query directly.
            result = await session.execute(
                select(Device).where(
                    Device.id == device_id,  # type: ignore[arg-type]
                    Device.tenant_id == tenant_id,  # type: ignore[arg-type]
                )
            )
        else:
            result = await session.execute(
                select(Device).where(Device.id == device_id)  # type: ignore[arg-type]
            )

        device = result.scalar_one_or_none()
        if device is None:
            raise BackupInputError(f"Device {device_id!r} not found for tenant {tenant_id!r}")

        # Cron jobs hold device IDs until the next schedule reload. Check the
        # current row before resolving credentials for a stale job.
        if trigger_type == "scheduled" and device.device_type != "routeros":
            return {"skipped": "unsupported device type"}

        # Resolve device credentials or the attached profile just as the poller does.
        started = True
        creds = await _backup_credentials(session, device)
        ssh_username = creds.get("username", "")
        ssh_password = creds.get("password", "")
        ssh_private_key = creds.get("private_key", "")
        ssh_port = device.ssh_port or 22
        ip = device.ip_address

        hostname = device.hostname or ip

        # -----------------------------------------------------------------------
        # Step 3: Capture export and binary backup concurrently
        # -----------------------------------------------------------------------
        logger.info(
            "Starting %s backup for device %s (%s) tenant %s",
            trigger_type,
            hostname,
            ip,
            tenant_id,
        )

        export_text, binary_backup = await asyncio.gather(
            capture_export(
                ip,
                port=ssh_port,
                username=ssh_username,
                password=ssh_password,
                private_key=ssh_private_key,
            ),
            capture_binary_backup(
                ip,
                port=ssh_port,
                username=ssh_username,
                password=ssh_password,
                private_key=ssh_private_key,
            ),
        )

        # -----------------------------------------------------------------------
        # Step 4: Compute line delta vs prior version
        # -----------------------------------------------------------------------
        lines_added: int | None = None
        lines_removed: int | None = None

        prior_commits = await loop.run_in_executor(
            None, git_store.list_device_commits, tenant_id, device_id
        )

        if prior_commits:
            try:
                prior_export_bytes = await read_backup_file(
                    session, tenant_id, device_id, prior_commits[0]["sha"]
                )
                prior_text = prior_export_bytes.decode()
                lines_added, lines_removed = await loop.run_in_executor(
                    None, git_store.compute_line_delta, prior_text, export_text
                )
            except Exception as delta_err:
                logger.warning(
                    "Failed to compute line delta for device %s: %s",
                    device_id,
                    type(delta_err).__name__,
                )
                # Keep lines_added/lines_removed as None on error — non-fatal
        else:
            # First backup: all lines are "added", none removed
            all_lines = len(export_text.splitlines())
            lines_added = all_lines
            lines_removed = 0

        # -----------------------------------------------------------------------
        # Step 5: Encrypt ALL backups via Transit (Tier 2: OpenBao Transit)
        # -----------------------------------------------------------------------
        from app.services.crypto import encrypt_data_transit

        try:
            git_export_content = await encrypt_data_transit(export_text, tenant_id)
            encrypted_binary = await encrypt_data_transit(
                base64.b64encode(binary_backup).decode("ascii"), tenant_id
            )
            if not all(
                value.startswith("vault:v") for value in (git_export_content, encrypted_binary)
            ):
                raise ValueError("Missing Transit envelope")
            git_binary_content = encrypted_binary.encode("ascii")
            encryption_tier = 2
        except Exception:
            # Neither artifact may reach Git if either encryption fails.
            raise BackupProtectionError(
                "Backup encryption failed. Check OpenBao Transit and retry. No backup was saved."
            ) from None

        # -----------------------------------------------------------------------
        # Step 6: Commit to git (wrapped in run_in_executor — pygit2 is sync C bindings)
        # -----------------------------------------------------------------------
        commit_message = f"{trigger_type}: {hostname} ({ip}) at {ts}"

        commit_sha = await loop.run_in_executor(
            None,
            git_store.commit_backup,
            tenant_id,
            device_id,
            git_export_content,
            git_binary_content,
            commit_message,
        )

        logger.info(
            "Committed backup for device %s to git SHA %s (tier=%s)",
            device_id,
            commit_sha[:8],
            encryption_tier,
        )

        # -----------------------------------------------------------------------
        # Step 7: Insert ConfigBackupRun record
        # -----------------------------------------------------------------------
        if not should_close:
            # RLS-scoped session from API context — record directly
            backup_run = ConfigBackupRun(
                device_id=device.id,
                tenant_id=device.tenant_id,
                commit_sha=commit_sha,
                trigger_type=trigger_type,
                lines_added=lines_added,
                lines_removed=lines_removed,
                encryption_tier=encryption_tier,
            )
            session.add(backup_run)
            await session.flush()
        else:
            # Admin session — set tenant context before insert so RLS policy is satisfied
            async with AdminAsyncSessionLocal() as admin_session:
                await set_tenant_context(admin_session, str(device.tenant_id))
                backup_run = ConfigBackupRun(
                    device_id=device.id,
                    tenant_id=device.tenant_id,
                    commit_sha=commit_sha,
                    trigger_type=trigger_type,
                    lines_added=lines_added,
                    lines_removed=lines_removed,
                    encryption_tier=encryption_tier,
                )
                admin_session.add(backup_run)
                await admin_session.commit()

        return {
            "commit_sha": commit_sha,
            "trigger_type": trigger_type,
            "lines_added": lines_added,
            "lines_removed": lines_removed,
        }

    except Exception:
        # The caller rolls back failed backups. Preserve a timestamp independently
        # without retaining router output, credential material or error text.
        if started:
            await _record_failure(device_id, tenant_id)
        raise
    finally:
        if should_close:
            await session.close()


async def _record_failure(device_id: str, tenant_id: str) -> None:
    from sqlalchemy import text

    try:
        async with asyncio.timeout(3), AdminAsyncSessionLocal() as session:
            await session.execute(
                text("""
                UPDATE devices SET backup_failed_at=now()
                WHERE id=:device AND tenant_id=:tenant
            """),
                {"device": device_id, "tenant": tenant_id},
            )
            await session.commit()
    except Exception:
        logger.warning("Could not record backup failure timestamp")
