"""Config restore and rollback for RouterOS devices. Both reboot the router.

There are two operations, and neither imports an export over a running
configuration. That was the previous design and it cannot work: RouterOS stops
at the first ``add`` for an object that already exists
(``failure: already have such address``), which every router with an address
has.

Rollback (:func:`rollback_to_pre_push`)
    Emergency rollback and automatic rollback load the binary backup TOD saves
    on the router before every push (``portal-pre-push-<sha>.backup``) with
    ``/system backup load``. RouterOS swaps the whole configuration and
    reboots. Certificates, users and the SSH host key come back with it. If
    that file is not on the router, nothing is changed.

History restore (:func:`restore_config`)
    Restoring an older backup resets the router and runs the stored export on
    the empty configuration: ``/system reset-configuration no-defaults=yes
    skip-backup=yes keep-users=yes run-after-reset=<script>``. Before doing
    that TOD checks that the export would bring its own access back
    (app/services/restore_script.py) and refuses otherwise. A reset removes
    certificates and generates a new SSH host key, so both are exported to
    router flash first and the script puts them back. If the import fails
    after the reset, the script loads the pre-restore binary backup, and the
    router returns to where it was.

After either one TOD waits for the router to reboot and answer SSH on its known
host key, asks the poller to log in to the RouterOS API (which also checks the
pinned certificate), and records the operation as committed, reverted or
failed in config_push_operations. Callers raise the critical alert when the
result is not ``committed``.

Measured on RouterOS 7.23.7 (CHR): ``backup load`` came back in about 15
seconds, the reset path in about 25, and a failed import fell back to the
binary backup in about 40.

Not restored by a history restore, because an export does not contain them:
users and their passwords (kept as they are), passwords and keys RouterOS
hides in an export, and certificates that are not on the router any more.

Security policy:
  SSH connections verify the device against the host key pinned for it in
  the database (app/services/device_ssh.py), like every other SSH job. A
  router that answers with another host key while it is rebooting is treated
  as not back yet; no key is accepted on the way.
"""

import asyncio
import hashlib
import hmac
import logging
import re
import secrets
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.database import AdminAsyncSessionLocal
from app.models.alert import AlertEvent
from app.models.config_backup import ConfigPushOperation
from app.models.device import Device
from app.services import backup_service, device_ssh, routeros_proxy
from app.services.event_publisher import publish_event
from app.services.push_tracker import (
    OPERATION_TTL_SECONDS,
    begin_device_operation,
    clear_push,
    end_device_operation,
)
from app.services.restore_script import (
    CarriedCertificate,
    RestoreFacts,
    build_run_script,
    build_stage_script,
    issuers_first,
    comparable,
    management_problems,
    prepare_export,
    safe_name,
)
from app.services.safe_mode import check_reachability as _check_reachability

logger = logging.getLogger(__name__)

# Backups taken immediately before TOD changes a router. Each has a binary
# backup saved on the router at the same moment, named after its commit.
PRE_PUSH_TRIGGERS = ("pre-restore", "pre-template-push")

# Binary backup saved on the router before every push: the rollback point.
_PRE_PUSH_PREFIX = "portal-pre-push-"
# Everything a history restore stages on the router starts with this.
_STAGING_PREFIX = "portal-restore-"
_EXPORT_FILE = _STAGING_PREFIX + "export.rsc"
_RUN_FILE = _STAGING_PREFIX + "run.rsc"
_STAGE_FILE = _STAGING_PREFIX + "stage.rsc"
# A one-command script, for a command that carries a password.
_SECRET_SCRIPT = _STAGING_PREFIX + "cmd.rsc"
_RESULT_FILE = _STAGING_PREFIX + "result.txt"
_HOST_KEY_PREFIX = _STAGING_PREFIX + "hostkey"
_CERT_PREFIX = _STAGING_PREFIX + "cert-"

# Seconds between attempts to reach a rebooting router. Each attempt is a
# login, and RouterOS throttles those, so this is deliberately unhurried.
_POLL_SECONDS = 5
# A router counts as rebooted when its uptime is shorter than the time since
# the command was sent, give or take this much.
_UPTIME_SLACK_SECONDS = 10
# After a failed import the router loads the binary backup and reboots again.
_FALLBACK_GRACE_SECONDS = 20
# Logins the poller is asked for before the API check gives up.
_API_ATTEMPTS = 3
_API_RETRY_SECONDS = 4

_UPTIME = re.compile(r"^(?:(\d+)w)?(?:(\d+)d)?(\d+):(\d+):(\d+)$")
_SHA = re.compile(r"^[0-9a-f]{8,64}$")

# Indirection so tests can run the waits without waiting.
_sleep = asyncio.sleep
_now = time.monotonic


class RestoreRefused(Exception):
    """The operation was refused before anything on the router was changed."""


class RestoreBusy(RestoreRefused):
    """Another restore or rollback is already rebooting this device."""


class _DeviceCommandError(Exception):
    """RouterOS answered a command with an error."""


@dataclass
class _Target:
    device_id: str
    tenant_id: str
    hostname: str
    ip: str
    port: int
    username: str
    password: str
    private_key: str = ""


@dataclass
class _Probe:
    uptime_seconds: int
    identity: str
    result: str | None


async def _publish_push_progress(
    tenant_id: str,
    device_id: str,
    stage: str,
    message: str,
    push_op_id: str | None = None,
    error: str | None = None,
) -> None:
    """Publish config push progress event to NATS (fire-and-forget)."""
    payload = {
        "event_type": "config_push",
        "tenant_id": tenant_id,
        "device_id": device_id,
        "stage": stage,
        "message": message,
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "push_operation_id": push_op_id,
    }
    if error:
        payload["error"] = error
    await publish_event(f"config.push.{tenant_id}.{device_id}", payload)


# ---------------------------------------------------------------------------
# Router helpers
# ---------------------------------------------------------------------------


def pre_push_backup_name(commit_sha: str) -> str:
    """Name (without ``.backup``) of the router-side backup taken before a push.

    The name carries the commit of the export captured at the same moment, so a
    rollback to that commit loads exactly that file and nothing older.
    """
    if not _SHA.match(commit_sha):
        raise RestoreRefused("Backup version is not a commit SHA")
    return f"{_PRE_PUSH_PREFIX}{commit_sha[:8]}"


def _connect(target: _Target, timeout: int = 30, record_mismatch: bool = True):
    """SSH to the router, verified against its pinned host key (device_ssh)."""
    return device_ssh.connect(
        target.device_id,
        target.ip,
        record_mismatch=record_mismatch,
        port=target.port,
        username=target.username,
        password=target.password or None,
        client_keys=backup_service._ssh_client_keys(target.private_key),
        agent_path=None,
        config=None,
        preferred_auth=("publickey", "password"),
        connect_timeout=timeout,
    )


async def _run(conn, command: str, check: bool = True) -> str:
    """Run a command and return its output. Errors never quote the command."""
    result = await conn.run(command, check=False, timeout=60)
    output = str(result.stdout or "").replace("\r", "").strip()
    if check and result.exit_status != 0:
        raise _DeviceCommandError(output.splitlines()[-1][:200] if output else "command failed")
    return output


async def storage_prefix(conn) -> str:
    """Return ``flash/`` on routers whose root directory is a RAM disk.

    Small-flash boards keep only ``flash/`` across a reboot. A script named in
    ``run-after-reset`` has to survive one, so everything TOD stages goes
    there when the directory exists.
    """
    count = await _run(conn, ':put [:len [/file find name="flash"]]')
    return "flash/" if count.strip() == "1" else ""


async def _file_exists(conn, name: str) -> bool:
    return (await _run(conn, f':put [:len [/file find name="{name}"]]')).strip() == "1"


def pre_push_backup_password(device_id: str, commit_sha: str) -> str:
    """Password of the rollback point saved on a router before a push.

    The backup stays on the router after the push commits, and a binary backup
    holds every secret the router has. It is therefore encrypted, with a
    password only this installation can derive: an HMAC of the device and the
    push under the installation's credential key. Nothing is stored, and no
    two routers or pushes share a password.
    """
    message = f"tod-pre-push-backup:{device_id}:{commit_sha[:8]}".encode()
    return hmac.new(settings.get_encryption_key_bytes(), message, hashlib.sha256).hexdigest()[:40]


async def _import_script(conn, name: str, text: str):
    """Upload a script and run it, for commands that carry a secret.

    The SSH client logs every command line it sends. A password or passphrase
    goes into a file, which is uploaded over SFTP and imported, and the log
    shows only the import. The caller removes the file.
    """
    async with conn.start_sftp_client() as sftp:
        async with sftp.open(name, "wb") as f:
            await f.write(text.encode("utf-8"))
    return await conn.run(f'/import file-name="{name}"', check=False, timeout=60)


def _last_line(result) -> str:
    output = str(result.stdout or "").replace("\r", "").strip()
    return output.splitlines()[-1][:200] if output else "no reason given"


async def save_pre_push_backup(conn, device_id: str, commit_sha: str) -> str:
    """Save the rollback point on the router and return its file name.

    Older rollback points are removed first, so a router holds one: the state
    before the most recent push. It is left in place after the push commits,
    because automatic and emergency rollback load it, and it is encrypted (see
    pre_push_backup_password).
    """
    prefix = await storage_prefix(conn)
    name = prefix + pre_push_backup_name(commit_sha)
    await _run(
        conn,
        '/file remove [find type="backup" and name~"portal-(template-)?pre-push"]',
        check=False,
    )
    script = prefix + _SECRET_SCRIPT
    try:
        result = await _import_script(
            conn,
            script,
            f'/system backup save name="{name}" encryption=aes-sha256 '
            f"password={pre_push_backup_password(device_id, commit_sha)}\n",
        )
    finally:
        await _run(conn, f'/file remove [find name="{script}"]', check=False)
    if result.exit_status != 0:
        raise _DeviceCommandError(_last_line(result))
    file_name = f"{name}.backup"
    if not await _file_exists(conn, file_name):
        raise _DeviceCommandError("the router did not keep the pre-push backup file")
    return file_name


def _parse_uptime(value: str) -> int:
    match = _UPTIME.match(value.strip())
    if not match:
        raise ValueError("unrecognised uptime")
    weeks, days, hours, minutes, seconds = (int(part or 0) for part in match.groups())
    return ((weeks * 7 + days) * 24 + hours) * 3600 + minutes * 60 + seconds


async def _probe(target: _Target) -> _Probe:
    """Ask the router who it is, how long it has been up, and for a restore result."""
    # While a reset router has not been given its host key back yet it answers
    # with a fresh one. That is refused like any other foreign key, but it is
    # not a changed host key to show on the device page.
    async with _connect(target, timeout=10, record_mismatch=False) as conn:
        output = await _run(
            conn,
            ':put ("uptime=" . [/system resource get uptime]); '
            ':put ("identity=" . [/system identity get name]); '
            f':foreach f in=[/file find name~"{_RESULT_FILE}"] do='
            '{ :put ("result=" . [/file get $f contents]) }',
        )
    fields: dict[str, str] = {}
    for line in output.splitlines():
        key, sep, value = line.partition("=")
        if sep:
            fields.setdefault(key.strip(), value.strip())
    return _Probe(
        uptime_seconds=_parse_uptime(fields["uptime"]),
        identity=fields.get("identity", ""),
        result=fields.get("result"),
    )


def _rebooted(probe: _Probe, issued_at: float) -> bool:
    return probe.uptime_seconds < (_now() - issued_at) + _UPTIME_SLACK_SECONDS


async def _wait_for_reboot(target: _Target, issued_at: float, deadline: float) -> tuple[bool, str]:
    """Wait until the router answers SSH again after rebooting.

    Returns (True, identity), or (False, why) at the deadline. A router that
    answers without having rebooted has not run the command yet.
    """
    last = "no answer"
    while _now() < deadline:
        await _sleep(_POLL_SECONDS)
        try:
            probe = await _probe(target)
        except Exception as exc:
            last = f"no answer ({type(exc).__name__})"
            continue
        if _rebooted(probe, issued_at):
            return True, probe.identity
        last = "the router answers but has not restarted"
    return False, last


async def _wait_for_restore_result(
    target: _Target, issued_at: float, deadline: float
) -> tuple[str, str]:
    """Wait for the post-reset script to report.

    Returns ("ok", identity), ("failed", reason) or ("timeout", why). The
    router is reachable for a moment on a half-applied configuration while the
    script runs, so only the result file counts.
    """
    last = "no answer"
    while _now() < deadline:
        await _sleep(_POLL_SECONDS)
        try:
            probe = await _probe(target)
        except Exception as exc:
            last = f"no answer ({type(exc).__name__})"
            continue
        if not _rebooted(probe, issued_at):
            last = "the router answers but has not restarted"
        elif probe.result is None:
            last = "the router answers but the restore script reported no result"
        elif probe.result == "ok":
            return "ok", probe.identity
        else:
            return "failed", probe.result[:300]
    return "timeout", last


async def _wait_for_answer(target: _Target, deadline: float) -> bool:
    while _now() < deadline:
        try:
            await _probe(target)
            return True
        except Exception:
            await _sleep(_POLL_SECONDS)
    return False


async def _verify_api(device_id: str) -> tuple[str, str]:
    """Have the poller log in to the RouterOS API.

    Returns ("ok", ""), ("certificate_changed", detail) when the poller refused
    because the router now presents another certificate than the pinned one,
    or ("failed", detail).
    """
    error = ""
    for attempt in range(_API_ATTEMPTS):
        if attempt:
            await _sleep(_API_RETRY_SECONDS)
        reply = await routeros_proxy.execute_command(
            device_id, "/system/identity/print", timeout=10.0
        )
        if reply.get("success"):
            return "ok", ""
        error = str(reply.get("error") or "no reply")
        if "certificate" in error and "changed" in error:
            return "certificate_changed", error
    return "failed", error


# ---------------------------------------------------------------------------
# Records
# ---------------------------------------------------------------------------


async def _load_target(
    db_session: AsyncSession, device_id: str, tenant_id: str
) -> tuple[Device, _Target]:
    result = await db_session.execute(
        select(Device).where(Device.id == device_id, Device.tenant_id == tenant_id)
    )
    device = result.scalar_one_or_none()
    if device is None:
        raise backup_service.BackupInputError(f"Device {device_id!r} not found")

    # Device credentials first, then the attached credential profile, exactly
    # as the poller and the backup path do. Raises BackupInputError if neither.
    creds = await backup_service._backup_credentials(db_session, device)
    target = _Target(
        device_id=str(device_id),
        tenant_id=str(tenant_id),
        hostname=device.hostname or device.ip_address,
        ip=device.ip_address,
        port=device.ssh_port or 22,
        username=creds.get("username", ""),
        password=creds.get("password", ""),
        private_key=creds.get("private_key", ""),
    )
    return device, target


async def _open_push_op(device: Device, pre_backup_sha: str):
    """Insert the operation row and commit it before the router is touched.

    It is written on its own connection so that it survives whatever happens
    to the request: recover_stale_push_operations() resolves it if this
    process dies while the router is rebooting.
    """
    async with AdminAsyncSessionLocal() as session:
        push_op = ConfigPushOperation(
            device_id=device.id,
            tenant_id=device.tenant_id,
            pre_push_commit_sha=pre_backup_sha,
            # Revision 004 requires text. Only a nonempty name identifies a legacy timer.
            scheduler_name="",
            status="pending_verification",
        )
        session.add(push_op)
        await session.commit()
        return push_op.id


async def _update_push_op_status(
    push_op_id,
    new_status: str,
    db_session: AsyncSession,
) -> None:
    """Set status and completed_at on a ConfigPushOperation. The caller commits."""
    await db_session.execute(
        update(ConfigPushOperation)
        .where(ConfigPushOperation.id == push_op_id)  # type: ignore[arg-type]
        .values(
            status=new_status,
            completed_at=datetime.now(timezone.utc),
        )
    )


async def _close_push_op(push_op_id, status: str) -> None:
    async with AdminAsyncSessionLocal() as session:
        await _update_push_op_status(push_op_id, status, session)
        await session.commit()


async def raise_restore_alert(device_id: str, tenant_id: str, message: str) -> None:
    """Write the critical alert for a restore or rollback that did not commit."""
    async with AdminAsyncSessionLocal() as session:
        session.add(
            AlertEvent(
                device_id=device_id,
                tenant_id=tenant_id,
                status="firing",
                severity="critical",
                message=message[:1000],
            )
        )
        await session.commit()
    logger.info("Created restore alert for device %s", device_id)


class _DeviceOperation:
    """Hold the one-at-a-time mark for a device while it is being rebooted."""

    def __init__(self, device_id: str, offline_expected: bool = True):
        self._device_id = device_id
        self._offline_expected = offline_expected

    async def __aenter__(self) -> None:
        if not await begin_device_operation(self._device_id, self._offline_expected):
            raise RestoreBusy(
                "Another restore or rollback is already running on this device. "
                "Wait for it to finish."
            )

    async def __aexit__(self, exc_type, exc, tb) -> None:
        try:
            await end_device_operation(self._device_id)
        except Exception as release_err:
            logger.warning(
                "Could not clear the restore mark for device %s (%s); it expires in %ds",
                self._device_id,
                type(release_err).__name__,
                OPERATION_TTL_SECONDS,
            )


async def _finish(
    target: _Target,
    push_op_id,
    status: str,
    message: str,
    pre_backup_sha: str,
    method: str,
) -> dict:
    await _close_push_op(push_op_id, status)
    log = logger.info if status == "committed" else logger.error
    log("%s on device %s (%s): %s — %s", method, target.hostname, target.ip, status, message)
    await _publish_push_progress(
        target.tenant_id,
        target.device_id,
        status,
        message,
        push_op_id=str(push_op_id),
        error=None if status == "committed" else message,
    )
    return {
        "status": status,
        "message": message,
        "pre_backup_sha": pre_backup_sha,
        "method": method,
    }


async def _api_verdict(target: _Target, done: str) -> tuple[str, str]:
    """Turn the poller's login check into a status and a message."""
    api, detail = await _verify_api(target.device_id)
    if api == "ok":
        return "committed", done
    if api == "certificate_changed":
        return (
            "committed",
            f"{done} The router now presents a different API certificate than the one "
            "TOD has pinned, so polling is stopped until the new certificate is accepted "
            "on the device page.",
        )
    return (
        "failed",
        f"{done} The router answers SSH, but TOD could not log in to its RouterOS API "
        f"({detail[:200]}). The configuration was not changed back.",
    )


# ---------------------------------------------------------------------------
# Rollback: load the pre-push binary backup
# ---------------------------------------------------------------------------


async def rollback_to_pre_push(
    device_id: str,
    tenant_id: str,
    commit_sha: str,
    db_session: AsyncSession,
    automatic: bool = False,
) -> dict:
    """Return a router to the state before a push by loading its binary backup.

    Args:
        commit_sha: Commit of the export captured before that push. The binary
            backup saved at the same moment carries it in its file name.
        db_session: Session with the tenant context set, or a service session.
        automatic: True when the poller asked for it because the device went
            offline. That outage is not an expected reboot, so its offline
            alert is not held back.

    Returns:
        {"status": "committed" | "failed", "message", "pre_backup_sha", "method"}

    Raises:
        RestoreRefused: the backup is not on the router, the router cannot be
            reached, or its current configuration could not be saved first.
            Nothing was changed.
        BackupInputError: unknown device or no credentials.
    """
    device, target = await _load_target(db_session, device_id, tenant_id)
    backup_name = pre_push_backup_name(commit_sha)

    # The export captured with that binary backup: what the router should look
    # like afterwards. Not being able to read it does not stop a rollback.
    expected_export: str | None = None
    try:
        expected_export = (
            await backup_service.read_backup_file(db_session, tenant_id, device_id, commit_sha)
        ).decode()
    except Exception as exc:
        logger.info(
            "Pre-push export %s unreadable (%s); rollback will not be compared",
            commit_sha[:8],
            type(exc).__name__,
        )

    async with _DeviceOperation(target.device_id, offline_expected=not automatic):
        # The poller asks for a rollback on every poll while this key lives,
        # and the reboot below takes the device offline. One request is enough.
        await clear_push(target.device_id)
        await _publish_push_progress(
            target.tenant_id, target.device_id, "started", f"Rollback started for {target.hostname}"
        )

        try:
            async with _connect(target) as conn:
                backup_file = f"{await storage_prefix(conn)}{backup_name}.backup"
                present = await _file_exists(conn, backup_file)
        except device_ssh.HostKeyChangedError as exc:
            # Say which key answered and where to accept it, not just a class name.
            raise RestoreRefused(f"{exc} Nothing was changed.") from exc
        except Exception as exc:
            raise RestoreRefused(
                f"Could not reach {target.hostname} over SSH to roll it back "
                f"({type(exc).__name__}). Nothing was changed."
            ) from exc
        if not present:
            raise RestoreRefused(
                f"The pre-push backup {backup_file} is not on {target.hostname}, so there "
                "is nothing to roll back to. Nothing was changed. To return to an earlier "
                "configuration, restore a backup from history."
            )

        # Keep what is about to be replaced.
        try:
            pre_backup = await backup_service.run_backup(
                device_id=target.device_id,
                tenant_id=target.tenant_id,
                trigger_type="pre-rollback",
                db_session=db_session,
            )
        except backup_service.BackupInputError:
            raise
        except Exception as exc:
            raise RestoreRefused(
                f"Could not save the current configuration of {target.hostname} before "
                f"rolling back ({type(exc).__name__}). Nothing was changed."
            ) from exc
        pre_backup_sha = pre_backup["commit_sha"]

        push_op_id = await _open_push_op(device, pre_backup_sha)
        await _publish_push_progress(
            target.tenant_id,
            target.device_id,
            "pushing",
            f"Loading {backup_file} on {target.hostname}; the router will reboot",
            push_op_id=str(push_op_id),
        )

        issued_at = _now()
        refusal = None
        try:
            async with _connect(target) as conn:
                script = (await storage_prefix(conn)) + _SECRET_SCRIPT
                result = await _import_script(
                    conn,
                    script,
                    f'/system backup load name="{backup_file}" '
                    f'password="{pre_push_backup_password(target.device_id, commit_sha)}"\n',
                )
                if result.exit_status != 0:
                    refusal = _last_line(result)
                    await _run(conn, f'/file remove [find name="{script}"]', check=False)
        except Exception as exc:
            # The router drops the session as it reboots. Whether the load ran
            # is decided by whether it restarts.
            logger.info(
                "Session to %s ended while loading the backup (%s)",
                target.hostname,
                type(exc).__name__,
            )
        if refusal is not None:
            return await _finish(
                target,
                push_op_id,
                "failed",
                f"RouterOS refused to load {backup_file}: {refusal}. Nothing was changed.",
                pre_backup_sha,
                "backup_load",
            )

        await _publish_push_progress(
            target.tenant_id,
            target.device_id,
            "verifying",
            f"Waiting for {target.hostname} to reboot",
            push_op_id=str(push_op_id),
        )
        timeout = settings.CONFIG_RESTORE_REBOOT_TIMEOUT_SECONDS
        back, detail = await _wait_for_reboot(target, issued_at, issued_at + timeout)
        if not back:
            return await _finish(
                target,
                push_op_id,
                "failed",
                f"{target.hostname} did not come back within {timeout} seconds of loading "
                f"{backup_file} ({detail}). Its state is unknown; check it on site.",
                pre_backup_sha,
                "backup_load",
            )

        done = f"Rolled back: {target.hostname} loaded {backup_file}, rebooted and answers as {detail!r}"
        # One session: compare, and remove the script that carried the password.
        matches = await _compare_and_clean(target, expected_export)
        if matches is False:
            return await _finish(
                target,
                push_op_id,
                "failed",
                f"{target.hostname} loaded {backup_file} and rebooted, but its configuration "
                f"does not match the pre-push backup {commit_sha[:8]}. Compare the two in "
                "history.",
                pre_backup_sha,
                "backup_load",
            )
        done += (
            f", and its export matches the pre-push backup {commit_sha[:8]}." if matches else "."
        )
        status, message = await _api_verdict(target, done)
        return await _finish(target, push_op_id, status, message, pre_backup_sha, "backup_load")


# ---------------------------------------------------------------------------
# History restore: reset, then run the stored export
# ---------------------------------------------------------------------------


async def _gather_facts(
    conn, device: Device, target: _Target
) -> tuple[RestoreFacts, list[tuple[str, bool, str]], list[str]]:
    """Read what the pre-flight check needs from the running router.

    Returns the facts, the certificates to carry as (name, trusted,
    fingerprint) with issuers first, and the reasons some certificate cannot
    be carried.
    """
    version = await _run(conn, ":put [/system resource get version]")
    major = re.match(r"(\d+)\.", version)
    current_export = await _run(conn, "/export compact")
    listing = await _run(
        conn,
        ":foreach c in=[/certificate find] do={ :put ([/certificate get $c name] . "
        '"|" . [/certificate get $c trusted] . "|" . [/certificate get $c fingerprint] . '
        '"|" . [/certificate get $c skid] . "|" . [/certificate get $c akid]) }',
    )
    found: dict[str, tuple[bool, str]] = {}
    chain: list[tuple[str, str, str]] = []
    problems: list[str] = []
    for line in listing.splitlines():
        fields = [field.strip() for field in line.split("|")]
        if len(fields) != 5 or not fields[0]:
            continue
        name, trusted, fingerprint, skid, akid = fields
        if not safe_name(name):
            problems.append(
                f"certificate {name!r} has a name TOD will not put into a script; rename it"
            )
        elif not re.fullmatch(r"[0-9a-f]{64}", fingerprint):
            problems.append(
                f"certificate {name!r} is an unsigned template, which a reset would remove "
                "and TOD cannot carry across; sign or remove it"
            )
        elif name in found:
            problems.append(
                f"two certificates are named {name!r}; the backup could refer to either, "
                "so rename one"
            )
        else:
            found[name] = (trusted in ("true", "yes"), fingerprint)
            chain.append((name, skid, akid))
    # Issuers first, so that each PKCS#12 file finds its CA already present.
    certificates = [(name, *found[name]) for name in issuers_first(chain)]

    sockname = conn.get_extra_info("sockname")
    facts = RestoreFacts(
        mgmt_ip=target.ip,
        source_ip=sockname[0] if sockname else None,
        current_export=current_export,
        certificates={name for name, _, _ in certificates},
        ssh_port=target.port,
        api_port=device.api_port or 8728,
        api_ssl_port=device.api_ssl_port or 8729,
        tls_mode=device.tls_mode or "auto",
        routeros_major=int(major.group(1)) if major else None,
    )
    return facts, certificates, problems


async def _stage_restore(
    conn,
    target: _Target,
    pre_backup_sha: str,
    export_text: str,
    certificates: list[tuple[str, bool, str]],
) -> str:
    """Put everything the post-reset script needs on router flash.

    Returns the name of the script to hand to ``run-after-reset``. Nothing here
    changes the configuration.
    """
    prefix = await storage_prefix(conn)
    backup_file = await save_pre_push_backup(conn, target.device_id, pre_backup_sha)
    await _run(conn, f'/file remove [find name~"{_STAGING_PREFIX}"]', check=False)

    # The exports run from an uploaded script, not from command lines: the
    # passphrase protecting the exported keys must not reach the SSH client's
    # log, which records every command it sends.
    passphrase = secrets.token_hex(16)
    carried = [
        CarriedCertificate(
            name=name,
            file_name=f"{prefix}{_CERT_PREFIX}{index}.p12",
            trusted=trusted,
            fingerprint=fingerprint,
        )
        for index, (name, trusted, fingerprint) in enumerate(certificates)
    ]
    stage_file = prefix + _STAGE_FILE
    async with conn.start_sftp_client() as sftp:
        async with sftp.open(stage_file, "wb") as f:
            await f.write(
                build_stage_script(
                    host_key_prefix=prefix + _HOST_KEY_PREFIX,
                    certificates=carried,
                    passphrase=passphrase,
                ).encode("utf-8")
            )
    try:
        await _run(conn, f'/import file-name="{stage_file}"')
    except _DeviceCommandError as exc:
        raise _DeviceCommandError(
            f"the router could not export its host key and certificates: {exc}"
        ) from exc
    finally:
        await _run(conn, f'/file remove [find name="{stage_file}"]', check=False)

    listing = await _run(
        conn,
        f':foreach f in=[/file find name~"{_HOST_KEY_PREFIX}"] do={{ :put [/file get $f name] }}',
    )
    host_keys = [
        name.strip()
        for name in listing.splitlines()
        if name.strip() and not name.strip().endswith("_pub.pem")
    ]
    if not host_keys:
        raise _DeviceCommandError("the router did not export its SSH host key")
    for cert in carried:
        if not await _file_exists(conn, cert.file_name):
            raise _DeviceCommandError(f"certificate {cert.name!r} could not be exported")

    run_script = build_run_script(
        export_file=prefix + _EXPORT_FILE,
        result_file=prefix + _RESULT_FILE,
        backup_file=backup_file,
        host_key_files=host_keys,
        certificates=carried,
        passphrase=passphrase,
        backup_password=pre_push_backup_password(target.device_id, pre_backup_sha),
        staged_prefix=_STAGING_PREFIX,
    )
    async with conn.start_sftp_client() as sftp:
        async with sftp.open(prefix + _EXPORT_FILE, "wb") as f:
            await f.write(prepare_export(export_text).encode("utf-8"))
        async with sftp.open(prefix + _RUN_FILE, "wb") as f:
            await f.write(run_script.encode("utf-8"))
    return prefix + _RUN_FILE


async def _remove_staged_files(target: _Target) -> None:
    """Remove the script, the exported keys and the result file. Best effort."""
    try:
        async with _connect(target) as conn:
            await _run(conn, f'/file remove [find name~"{_STAGING_PREFIX}"]', check=False)
    except Exception as cleanup_err:
        logger.warning(
            "Could not remove restore files from %s (%s); they include exported keys",
            target.hostname,
            type(cleanup_err).__name__,
        )


async def _compare_and_clean(target: _Target, export_text: str | None) -> bool | None:
    """Compare the running configuration with an export, then remove staged files.

    Returns None when there is nothing to compare with or the configuration
    could not be read back.
    """
    try:
        async with _connect(target) as conn:
            current = await _run(conn, "/export compact") if export_text else ""
            await _run(conn, f'/file remove [find name~"{_STAGING_PREFIX}"]', check=False)
    except Exception as exc:
        logger.warning(
            "Could not re-read %s afterwards (%s); staged files may remain",
            target.hostname,
            type(exc).__name__,
        )
        return None
    if not export_text:
        return None
    return comparable(current) == comparable(export_text)


async def restore_config(
    device_id: str,
    tenant_id: str,
    commit_sha: str,
    db_session: AsyncSession,
    progress: Callable[[str], Awaitable[None]] | None = None,
) -> dict:
    """Restore a backup from history by resetting the router onto its export.

    The router reboots and its whole configuration is replaced.

    Returns:
        {"status": "committed" | "reverted" | "failed", "message",
         "pre_backup_sha", "method"}. ``reverted`` means the import failed
        after the reset and the router loaded its pre-restore backup.

    Raises:
        RestoreRefused: the export would not bring TOD's access back, or the
            router could not be prepared. Nothing was changed.
        BackupInputError: unknown device, credentials or backup version.
    """
    device, target = await _load_target(db_session, device_id, tenant_id)

    try:
        export_bytes = await backup_service.read_backup_file(
            db_session, tenant_id, device_id, commit_sha
        )
    except KeyError as exc:
        raise backup_service.BackupInputError(
            f"Backup version {commit_sha!r} not found for device {device_id!r}"
        ) from exc
    export_text = export_bytes.decode()

    async with _DeviceOperation(target.device_id):
        await clear_push(target.device_id)
        await _publish_push_progress(
            target.tenant_id,
            target.device_id,
            "started",
            f"Config restore started for {target.hostname}",
        )

        # ------------------------------------------------------------------
        # Would this export bring management back? Decide before any change.
        # ------------------------------------------------------------------
        try:
            async with _connect(target) as conn:
                facts, certificates, problems = await _gather_facts(conn, device, target)
        except device_ssh.HostKeyChangedError as exc:
            # Say which key answered and where to accept it, not just a class name.
            raise RestoreRefused(f"{exc} Nothing was changed.") from exc
        except Exception as exc:
            raise RestoreRefused(
                f"Could not reach {target.hostname} over SSH to prepare the restore "
                f"({type(exc).__name__}). Nothing was changed."
            ) from exc
        problems = management_problems(export_text, facts) + problems
        if problems:
            raise RestoreRefused(
                f"Restore refused: resetting {target.hostname} onto this backup would not "
                "bring TOD's access back: " + "; ".join(problems) + ". Nothing was changed."
            )

        # ------------------------------------------------------------------
        # Keep the current configuration: in history, and as the binary
        # backup the router falls back to if the import fails.
        # ------------------------------------------------------------------
        await _publish_push_progress(
            target.tenant_id,
            target.device_id,
            "backing_up",
            f"Creating pre-restore backup for {target.hostname}",
        )
        if progress:
            await progress("backing_up")
        pre_backup = await backup_service.run_backup(
            device_id=target.device_id,
            tenant_id=target.tenant_id,
            trigger_type="pre-restore",
            db_session=db_session,
        )
        pre_backup_sha = pre_backup["commit_sha"]
        logger.info("Pre-restore backup complete: %s", pre_backup_sha[:8])

        push_op_id = await _open_push_op(device, pre_backup_sha)
        method = "reset"

        # Staging and the reset share one SSH session. RouterOS 7.23.7 slows
        # and then refuses logins that follow each other quickly (seen after
        # about fifteen in half a minute), so this flow opens as few as it can.
        issued_at = None
        refusal = None
        try:
            async with _connect(target) as conn:
                run_file = await _stage_restore(
                    conn, target, pre_backup_sha, export_text, certificates
                )
                await _publish_push_progress(
                    target.tenant_id,
                    target.device_id,
                    "pushing",
                    f"Resetting {target.hostname} onto the backup; the router will reboot",
                    push_op_id=str(push_op_id),
                )
                issued_at = _now()
                result = await conn.run(
                    "/system reset-configuration no-defaults=yes skip-backup=yes "
                    f'keep-users=yes run-after-reset="{run_file}"',
                    check=False,
                    timeout=60,
                )
            if result.exit_status != 0:
                refusal = _last_line(result)
        except Exception as exc:
            if issued_at is None:
                # Nothing but files was written. Remove them, keys included.
                reason = str(exc) if isinstance(exc, _DeviceCommandError) else ""
                await _remove_staged_files(target)
                return await _finish(
                    target,
                    push_op_id,
                    "failed",
                    f"Could not prepare {target.hostname} for the restore "
                    f"({reason or type(exc).__name__}). Nothing was changed.",
                    pre_backup_sha,
                    method,
                )
            # The router drops the session as it reboots. Whether the reset
            # ran is decided by whether it restarts.
            logger.info(
                "Session to %s ended while resetting (%s)", target.hostname, type(exc).__name__
            )
        if refusal is not None:
            await _remove_staged_files(target)
            return await _finish(
                target,
                push_op_id,
                "failed",
                f"RouterOS refused the reset: {refusal}. Nothing was changed.",
                pre_backup_sha,
                method,
            )

        await _publish_push_progress(
            target.tenant_id,
            target.device_id,
            "verifying",
            f"Waiting for {target.hostname} to reboot and apply the backup",
            push_op_id=str(push_op_id),
        )
        timeout = settings.CONFIG_RESTORE_REBOOT_TIMEOUT_SECONDS
        deadline = issued_at + timeout
        if progress:
            await progress("verifying")
        outcome, detail = await _wait_for_restore_result(target, issued_at, deadline)

        if outcome == "timeout":
            return await _finish(
                target,
                push_op_id,
                "failed",
                f"{target.hostname} was reset but did not report back within {timeout} "
                f"seconds ({detail}). Its state is unknown; check it on site. The "
                f"pre-restore configuration is in history as {pre_backup_sha[:8]}.",
                pre_backup_sha,
                method,
            )

        if outcome == "failed":
            # The script has loaded the pre-restore binary backup and the
            # router is rebooting a second time.
            await _sleep(_FALLBACK_GRACE_SECONDS)
            back = await _wait_for_answer(target, max(deadline, _now() + 60))
            if back:
                await _remove_staged_files(target)
                return await _finish(
                    target,
                    push_op_id,
                    "reverted",
                    f"The backup did not import on {target.hostname} ({detail}). The router "
                    "loaded its pre-restore backup and is back on the configuration it had "
                    "before. It rebooted twice.",
                    pre_backup_sha,
                    method,
                )
            return await _finish(
                target,
                push_op_id,
                "failed",
                f"The backup did not import on {target.hostname} ({detail}) and the router "
                "has not answered since it started loading its pre-restore backup. "
                "Check it on site.",
                pre_backup_sha,
                method,
            )

        matches = await _compare_and_clean(target, export_text)
        done = f"Config restored: {target.hostname} was reset onto backup {commit_sha[:8]}"
        if matches:
            done += " and its export now matches that backup."
        elif matches is None:
            done += "; TOD could not re-read the configuration to compare it."
        else:
            done += (
                ", but its export differs from that backup. Compare the two in history; "
                "values RouterOS leaves out of an export are not restored."
            )
        status, message = await _api_verdict(target, done)
        return await _finish(target, push_op_id, status, message, pre_backup_sha, method)


# ---------------------------------------------------------------------------
# Recovery after an API restart
# ---------------------------------------------------------------------------


async def _remove_panic_scheduler(
    ip: str, username: str, password: str, scheduler_name: str, *, device_id
) -> bool:
    """Remove a legacy panic-revert scheduler left behind by an older version.

    No push installs a scheduler any more. This exists purely so that a device
    pushed to by a pre-safe-mode build, whose push operation is still pending
    when this build starts up, gets disarmed rather than left holding a timer
    that reboots it.

    Returns:
        True if a scheduler was found and removed, False otherwise.
    """
    try:
        async with device_ssh.connect(
            device_id,
            ip,
            username=username,
            password=password,
            connect_timeout=30,
        ) as conn:
            result = await conn.run(
                f'/system scheduler print where name="{scheduler_name}"',
                check=False,
            )
            if scheduler_name in result.stdout:
                await conn.run(
                    f'/system scheduler remove [find name="{scheduler_name}"]',
                    check=False,
                )
                return True
            return False  # Scheduler already gone (device reverted itself)
    except Exception as e:
        logger.error("Failed to remove panic scheduler from %s: %s", ip, e)
        return False


# An operation still pending after this long was interrupted. It is longer
# than any operation can run (the reboot wait plus about a minute).
_STALE_AFTER = timedelta(minutes=15)


async def recover_stale_push_operations(db_session: AsyncSession) -> None:
    """Resolve operations left pending by an API process that stopped mid-way.

    The router finishes a restore or rollback on its own once the command is
    sent, so what happened is read from the router: the result file a history
    restore leaves, and whether the router has restarted since the operation
    began.
    """
    cutoff = datetime.now(timezone.utc) - _STALE_AFTER

    result = await db_session.execute(
        select(ConfigPushOperation).where(
            ConfigPushOperation.status == "pending_verification",
            ConfigPushOperation.started_at < cutoff,
        )
    )
    stale_ops = result.scalars().all()

    if not stale_ops:
        logger.info("No stale push operations to recover")
        return

    logger.warning("Found %d stale push operations to recover", len(stale_ops))

    for op in stale_ops:
        try:
            dev_result = await db_session.execute(select(Device).where(Device.id == op.device_id))
            device = dev_result.scalar_one_or_none()
            if not device:
                logger.error("Device %s not found for stale op %s", op.device_id, op.id)
                await _update_push_op_status(op.id, "failed", db_session)
                continue

            creds = await backup_service._backup_credentials(db_session, device)
            target = _Target(
                device_id=str(op.device_id),
                tenant_id=str(op.tenant_id),
                hostname=device.hostname or device.ip_address,
                ip=device.ip_address,
                port=device.ssh_port or 22,
                username=creds.get("username", "admin"),
                password=creds.get("password", ""),
                private_key=creds.get("private_key", ""),
            )

            if op.scheduler_name:
                # Legacy op from a pre-safe-mode build: the device may still
                # hold a scheduler that will reboot it. Disarm it first.
                if await _check_reachability(
                    target.ip,
                    target.username,
                    target.password,
                    target.port,
                    device_id=target.device_id,
                ):
                    removed = await _remove_panic_scheduler(
                        target.ip,
                        target.username,
                        target.password,
                        op.scheduler_name,
                        device_id=target.device_id,
                    )
                    logger.info(
                        "Recovery: op %s — legacy panic-revert scheduler %s",
                        op.id,
                        "removed" if removed else "already gone",
                    )
                    status, note = "committed", "Recovered after API restart"
                else:
                    status, note = "failed", "Device unreachable during recovery after API restart"
            else:
                status, note = await _recover_outcome(target, op.started_at)

            logger.warning("Recovery: op %s on %s -> %s (%s)", op.id, target.hostname, status, note)
            await _update_push_op_status(op.id, status, db_session)
            await _publish_push_progress(
                target.tenant_id, target.device_id, status, note, push_op_id=str(op.id)
            )
            if status != "committed":
                await raise_restore_alert(
                    target.device_id,
                    target.tenant_id,
                    f"Config restore on {target.hostname} was interrupted by an API "
                    f"restart: {note}",
                )

        except Exception as e:
            logger.error("Recovery failed for op %s: %s", op.id, type(e).__name__)
            await _update_push_op_status(op.id, "failed", db_session)

    await db_session.commit()


async def _recover_outcome(target: _Target, started_at: datetime) -> tuple[str, str]:
    try:
        probe = await _probe(target)
    except Exception as exc:
        return (
            "failed",
            f"the router does not answer ({type(exc).__name__}); its state is unknown",
        )
    age = (datetime.now(timezone.utc) - started_at).total_seconds()
    if probe.result == "ok":
        await _remove_staged_files(target)
        return "committed", "the router reports that the backup was imported"
    if probe.result is not None:
        await _remove_staged_files(target)
        return (
            "reverted",
            f"the backup did not import ({probe.result[:200]}) and the router loaded "
            "its pre-restore backup",
        )
    if probe.uptime_seconds < age:
        return "committed", "the router restarted after the operation began and answers"
    return "failed", "the router never restarted, so nothing was changed"
