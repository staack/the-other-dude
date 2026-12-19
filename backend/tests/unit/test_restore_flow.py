"""Flow decisions of rollback and history restore.

Both operations reboot the router, so what matters is what is decided before
the command is sent (refuse and change nothing) and what is recorded after it
(committed, reverted or failed). The router is a fake that records every
command; waits are replaced so nothing sleeps.
"""

import uuid
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from app.services import backup_service, restore_service
from app.services.restore_service import (
    RestoreBusy,
    RestoreRefused,
    _Probe,
    _Target,
    pre_push_backup_name,
)

SHA = "0123abcd" + "e" * 32
PRE_SHA = "feedc0de" + "1" * 32
BACKUP_FILE = "portal-pre-push-0123abcd.backup"

EXPORT = """# 2026-12-19 07:30:07 by RouterOS 7.23.7
/ip address
add address=172.31.251.11/24 interface=ether1 network=172.31.251.0
/ip route
add gateway=172.31.251.1
/ip service
set api-ssl certificate=api2
/system identity
set name=r-a
"""


CA_FP, LEAF_FP = "a" * 64, "b" * 64
# r-b lists the leaf before the CA that issued it (name|trusted|fingerprint|skid|akid).
CERTS = f"api2|false|{LEAF_FP}|SKID-LEAF|SKID-CA\nlocal-ca|true|{CA_FP}|SKID-CA|"


class FakeRouter:
    """An SSH endpoint that answers RouterOS commands from a table."""

    def __init__(self, files=(), flash=False, certs=None):
        self.files = set(files)
        self.flash = flash
        self.certs = certs or CERTS
        self.commands: list[str] = []  # command lines: what the SSH client logs
        self.script_lines: list[str] = []  # lines of uploaded scripts that were imported
        self.uploads: dict[str, bytes] = {}
        self.refuse: dict[str, str] = {}
        self.export = EXPORT
        self.connects: list[bool] = []  # record_mismatch of every connection

    def connect(self, target, timeout=30, record_mismatch=True):
        router = self
        self.connects.append(record_mismatch)

        class _Ctx:
            async def __aenter__(self):
                return router

            async def __aexit__(self, *_):
                return False

        return _Ctx()

    def get_extra_info(self, name):
        return ("172.31.251.129", 40000) if name == "sockname" else None

    async def run(self, command, check=False, timeout=None):
        self.commands.append(command)
        lines = [command]
        if command.startswith('/import file-name="'):
            # The uploaded script runs line by line and stops at the first error.
            lines = self.uploads[command.split('"')[1]].decode().splitlines()
            self.script_lines.extend(lines)
        output = ""
        for line in lines:
            for prefix, error in self.refuse.items():
                if line.startswith(prefix):
                    return SimpleNamespace(exit_status=1, stdout=error)
            output = self._answer(line)
        return SimpleNamespace(exit_status=0, stdout=output)

    def _answer(self, command):
        if command == ':put [:len [/file find name="flash"]]':
            return "1" if self.flash else "0"
        if command.startswith(':put [:len [/file find name="'):
            name = command.split('name="')[1].split('"')[0]
            return "1" if name in self.files else "0"
        if command.startswith("/system backup save name="):
            self.saved_with = command
            self.files.add(command.split('"')[1] + ".backup")
            return "Configuration backup saved"
        if command.startswith("/ip ssh export-host-key"):
            prefix = command.split('"')[1]
            self.files |= {f"{prefix}_rsa.pem", f"{prefix}_rsa_pub.pem"}
        if command.startswith(":foreach f in=[/file find name~"):
            needle = command.split('name~"')[1].split('"')[0]
            return "\n".join(sorted(f for f in self.files if needle in f))
        if command.startswith("/certificate export-certificate"):
            self.files.add(command.split('file-name="')[1].split('"')[0] + ".p12")
        if command.startswith(":foreach c in=[/certificate find]"):
            return self.certs
        if command == "/export compact":
            return self.export
        if command == ":put [/system resource get version]":
            return "7.23.7 (long-term)"
        if command.startswith("/system backup load"):
            return "System configuration restored, rebooting now"
        return ""

    def start_sftp_client(self):
        router = self

        class _File:
            def __init__(self, name):
                self.name = name

            async def __aenter__(self):
                return self

            async def __aexit__(self, *_):
                return False

            async def write(self, data):
                router.uploads[self.name] = data
                router.files.add(self.name)

        class _Sftp:
            async def __aenter__(self):
                return self

            async def __aexit__(self, *_):
                return False

            def open(self, name, mode):
                return _File(name)

        return _Sftp()

    def sent(self, prefix):
        """Commands the router ran, whether sent directly or from an uploaded script."""
        return [c for c in self.commands + self.script_lines if c.startswith(prefix)]


class Clock:
    def __init__(self):
        self.t = 1000.0

    def now(self):
        return self.t

    async def sleep(self, seconds):
        self.t += seconds


@pytest.fixture
def env(monkeypatch):
    """restore_service with the router, Redis, the database and the poller faked."""
    router = FakeRouter(files={BACKUP_FILE})
    clock = Clock()
    device = MagicMock()
    device.id = uuid.uuid4()
    device.tenant_id = uuid.uuid4()
    device.hostname = "r-a"
    device.ip_address = "172.31.251.11"
    device.ssh_port = 22
    device.api_port = 8728
    device.api_ssl_port = 8729
    device.tls_mode = "auto"
    target = _Target(
        device_id=str(device.id),
        tenant_id=str(device.tenant_id),
        hostname="r-a",
        ip="172.31.251.11",
        port=22,
        username="admin",
        password="pw",
    )
    e = SimpleNamespace(
        router=router,
        clock=clock,
        device=device,
        target=target,
        db=AsyncMock(),
        statuses=[],
        probes=[],
        run_backup=AsyncMock(return_value={"commit_sha": PRE_SHA}),
        begin=AsyncMock(return_value=True),
        end=AsyncMock(),
        clear_push=AsyncMock(),
        api=AsyncMock(return_value={"success": True, "data": [{"name": "r-a"}]}),
        open_op=AsyncMock(return_value=uuid.uuid4()),
    )

    async def close_op(op_id, status):
        e.statuses.append(status)

    async def probe(_target):
        item = e.probes.pop(0) if len(e.probes) > 1 else e.probes[0]
        if isinstance(item, Exception):
            raise item
        return item

    monkeypatch.setattr(restore_service, "_connect", router.connect)
    monkeypatch.setattr(restore_service, "_load_target", AsyncMock(return_value=(device, target)))
    monkeypatch.setattr(restore_service, "_open_push_op", e.open_op)
    monkeypatch.setattr(restore_service, "_close_push_op", close_op)
    monkeypatch.setattr(restore_service, "_publish_push_progress", AsyncMock())
    monkeypatch.setattr(restore_service, "_probe", probe)
    monkeypatch.setattr(restore_service, "_sleep", clock.sleep)
    monkeypatch.setattr(restore_service, "_now", clock.now)
    monkeypatch.setattr(restore_service, "begin_device_operation", e.begin)
    monkeypatch.setattr(restore_service, "end_device_operation", e.end)
    monkeypatch.setattr(restore_service, "clear_push", e.clear_push)
    monkeypatch.setattr(restore_service.backup_service, "run_backup", e.run_backup)
    monkeypatch.setattr(
        restore_service.backup_service,
        "read_backup_file",
        AsyncMock(return_value=EXPORT.encode()),
    )
    monkeypatch.setattr(restore_service.routeros_proxy, "execute_command", e.api)
    monkeypatch.setattr(restore_service.settings, "CONFIG_RESTORE_REBOOT_TIMEOUT_SECONDS", 60)
    return e


def _rollback(e, sha=SHA):
    return restore_service.rollback_to_pre_push(
        str(e.device.id), str(e.device.tenant_id), sha, e.db
    )


def _restore(e):
    return restore_service.restore_config(str(e.device.id), str(e.device.tenant_id), SHA, e.db)


UP = _Probe(uptime_seconds=5, identity="r-a", result=None)
NOT_REBOOTED = _Probe(uptime_seconds=90000, identity="r-a", result=None)


# --- Rollback ---------------------------------------------------------------


async def test_rollback_loads_the_backup_named_after_the_push_and_commits(env):
    env.probes = [ConnectionRefusedError(), UP]
    result = await _rollback(env)

    password = restore_service.pre_push_backup_password(str(env.device.id), SHA)
    assert env.router.sent("/system backup load") == [
        f'/system backup load name="{BACKUP_FILE}" password="{password}"'
    ]
    # The password travels in an uploaded script, which is removed afterwards.
    assert not any(password in command for command in env.router.commands)
    assert env.router.commands[-1] == '/file remove [find name~"portal-restore-"]'
    assert result["status"] == "committed" and result["method"] == "backup_load"
    assert "export matches the pre-push backup 0123abcd" in result["message"]
    assert result["pre_backup_sha"] == PRE_SHA
    assert env.statuses == ["committed"]
    # The state being replaced was saved, and not as a rollback target.
    assert env.run_backup.await_args.kwargs["trigger_type"] == "pre-rollback"
    assert "pre-rollback" not in restore_service.PRE_PUSH_TRIGGERS
    # The poller must not ask again while the router reboots.
    env.clear_push.assert_awaited_once_with(str(env.device.id))
    env.end.assert_awaited_once()


async def test_rollback_refuses_when_the_backup_is_not_on_the_router(env):
    env.router.files.clear()
    with pytest.raises(RestoreRefused, match="is not on r-a.*Nothing was changed"):
        await _rollback(env)

    assert env.router.sent("/system backup load") == []
    env.run_backup.assert_not_awaited()
    env.open_op.assert_not_awaited()
    env.end.assert_awaited_once()


async def test_rollback_does_not_load_another_push_s_backup(env):
    # A backup from an older push is on the router; this push's is not.
    with pytest.raises(RestoreRefused):
        await _rollback(env, sha="99999999" + "a" * 32)
    assert env.router.sent("/system backup load") == []


async def test_rollback_refuses_when_the_router_cannot_be_reached(env, monkeypatch):
    def unreachable(target, timeout=30, record_mismatch=True):
        raise OSError("no route")

    monkeypatch.setattr(restore_service, "_connect", unreachable)
    with pytest.raises(RestoreRefused, match="Could not reach r-a"):
        await _rollback(env)
    env.open_op.assert_not_awaited()


async def test_rollback_refused_for_a_changed_host_key_names_both_fingerprints(env, monkeypatch):
    """The operator is told which key answered and where to accept it."""
    from app.services.device_ssh import HostKeyChangedError

    def changed(target, timeout=30, record_mismatch=True):
        raise HostKeyChangedError(target.ip, "SHA256:pinned", "SHA256:presented")

    monkeypatch.setattr(restore_service, "_connect", changed)
    with pytest.raises(RestoreRefused) as refused:
        await _rollback(env)
    message = str(refused.value)
    assert "SHA256:pinned" in message and "SHA256:presented" in message
    assert "Nothing was changed." in message
    env.open_op.assert_not_awaited()


async def test_waiting_for_a_rebooting_router_does_not_record_a_changed_host_key(monkeypatch):
    """A reset router answers with a fresh host key until it is given its own
    back. That is refused like any foreign key, but it is the restore's own
    doing, so the wait must not put it on the device page as a change."""
    asked = []

    class _Conn:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_):
            return False

        async def run(self, command, check=False, timeout=None):
            return SimpleNamespace(exit_status=0, stdout="uptime=00:00:08\nidentity=r-a\n")

    def connect(device_id, host, **options):
        asked.append((device_id, host, options.get("record_mismatch")))
        return _Conn()

    monkeypatch.setattr(restore_service.device_ssh, "connect", connect)
    target = _Target(
        device_id="device-1",
        tenant_id="tenant-1",
        hostname="r-a",
        ip="192.0.2.1",
        port=22,
        username="admin",
        password="pw",
    )

    probe = await restore_service._probe(target)
    assert probe.uptime_seconds == 8 and probe.identity == "r-a"
    # Every other step of a restore records a changed key (the default).
    async with restore_service._connect(target):
        pass

    assert asked == [("device-1", "192.0.2.1", False), ("device-1", "192.0.2.1", True)]


async def test_rollback_refuses_when_the_current_config_cannot_be_saved(env):
    env.run_backup.side_effect = RuntimeError("sftp")
    with pytest.raises(RestoreRefused, match="Could not save the current configuration"):
        await _rollback(env)
    assert env.router.sent("/system backup load") == []


async def test_rollback_reads_the_backup_from_flash_when_the_router_has_one(env):
    env.router.flash = True
    env.router.files = {f"flash/{BACKUP_FILE}"}
    env.probes = [UP]
    await _rollback(env)
    assert env.router.sent("/system backup load")[0].startswith(
        f'/system backup load name="flash/{BACKUP_FILE}" password="'
    )
    assert '/import file-name="flash/portal-restore-cmd.rsc"' in env.router.commands


async def test_rollback_is_failed_when_routeros_refuses_the_load(env):
    env.router.refuse["/system backup load"] = "failure: backup file is broken"
    env.probes = [UP]
    result = await _rollback(env)
    assert result["status"] == "failed"
    assert (
        "backup file is broken" in result["message"] and "Nothing was changed" in result["message"]
    )
    assert env.statuses == ["failed"]


async def test_rollback_is_failed_when_the_router_does_not_come_back(env):
    env.probes = [TimeoutError()]
    result = await _rollback(env)
    assert result["status"] == "failed"
    assert "did not come back within 60 seconds" in result["message"]
    assert env.statuses == ["failed"]
    env.api.assert_not_awaited()


async def test_a_router_that_answers_without_rebooting_is_not_back(env):
    env.probes = [NOT_REBOOTED]
    result = await _rollback(env)
    assert result["status"] == "failed"
    assert "has not restarted" in result["message"]


async def test_rollback_is_failed_when_the_config_is_not_the_pre_push_one(env):
    """Rebooting is not the goal. The router has to be where it was before the push."""
    env.probes = [UP]
    env.router.export = EXPORT.replace("name=r-a", "name=r-a-templated")
    result = await _rollback(env)
    assert result["status"] == "failed"
    assert "does not match the pre-push backup 0123abcd" in result["message"]
    assert env.statuses == ["failed"]


async def test_rollback_goes_ahead_when_the_pre_push_export_cannot_be_read(env, monkeypatch):
    monkeypatch.setattr(
        restore_service.backup_service, "read_backup_file", AsyncMock(side_effect=KeyError("x"))
    )
    env.probes = [UP]
    result = await _rollback(env)
    assert result["status"] == "committed"
    assert "export matches" not in result["message"]
    # Only the pre-rollback backup's own exports; nothing to compare against.
    assert env.router.sent("/export compact") == []


async def test_rollback_is_failed_when_the_api_login_fails(env):
    env.probes = [UP]
    env.api.return_value = {"success": False, "error": "connection refused"}
    result = await _rollback(env)
    assert result["status"] == "failed"
    assert "could not log in to its RouterOS API" in result["message"]
    assert env.api.await_count == restore_service._API_ATTEMPTS


async def test_a_changed_certificate_is_reported_not_hidden(env):
    env.probes = [UP]
    env.api.return_value = {
        "success": False,
        "error": "device connection failed: RouterOS API certificate of 172.31.251.11:8729 "
        "changed: public key aa is pinned, peer presented bb; nothing was sent",
    }
    result = await _rollback(env)
    assert result["status"] == "committed"
    assert "different API certificate" in result["message"]
    assert env.api.await_count == 1


async def test_a_second_operation_on_the_same_device_is_refused(env):
    env.begin.return_value = False
    with pytest.raises(RestoreBusy):
        await _rollback(env)
    with pytest.raises(RestoreBusy):
        await _restore(env)
    assert env.router.commands == []
    env.end.assert_not_awaited()


def test_backup_name_rejects_anything_but_a_commit():
    assert pre_push_backup_name(SHA) == "portal-pre-push-0123abcd"
    for bad in ("", "../../x", 'a" ; /system reset', "ABCDEF12"):
        with pytest.raises(RestoreRefused):
            pre_push_backup_name(bad)


# --- History restore --------------------------------------------------------


async def test_restore_resets_onto_the_export_and_commits(env):
    env.probes = [
        ConnectionRefusedError(),
        _Probe(uptime_seconds=4, identity="MikroTik", result=None),  # script still running
        _Probe(uptime_seconds=9, identity="r-a", result="ok"),
    ]
    result = await _restore(env)

    assert env.router.sent("/system reset-configuration") == [
        "/system reset-configuration no-defaults=yes skip-backup=yes keep-users=yes "
        'run-after-reset="portal-restore-run.rsc"'
    ]
    assert result["status"] == "committed" and result["method"] == "reset"
    assert "export now matches" in result["message"]
    assert env.statuses == ["committed"]
    assert env.run_backup.await_args.kwargs["trigger_type"] == "pre-restore"

    # The fallback point is this restore's own pre-restore backup.
    script = env.router.uploads["portal-restore-run.rsc"].decode()
    backup_password = restore_service.pre_push_backup_password(str(env.device.id), PRE_SHA)
    assert (
        f'backup load name="portal-pre-push-feedc0de.backup" password="{backup_password}"' in script
    )
    assert f"password={backup_password}" in env.router.saved_with
    assert "encryption=aes-sha256" in env.router.saved_with
    assert '/ip ssh import-host-key private-key-file="portal-restore-hostkey_rsa.pem"' in script
    assert 'name="local-ca" trusted=yes' in script and 'name="api2" trusted=no' in script
    # The CA is imported before the certificate it issued, whatever order the
    # router listed them in, and each is named by fingerprint afterwards.
    assert script.index('name="local-ca" trusted=yes') < script.index('name="api2" trusted=no')
    assert f'/certificate set [find fingerprint="{LEAF_FP}"] name="api2" trusted=no' in script
    assert "_pub.pem" not in script
    assert env.router.uploads["portal-restore-export.rsc"].decode().endswith("set name=r-a\n")

    # Everything is staged before the reset, and the keys are removed after.
    reset_at = env.router.commands.index(env.router.sent("/system reset-configuration")[0])
    staged = env.router.sent("/import file-name=")
    assert staged == [
        '/import file-name="portal-restore-cmd.rsc"',  # saves the encrypted rollback point
        '/import file-name="portal-restore-stage.rsc"',  # exports host key and certificates
    ]
    assert all(env.router.commands.index(c) < reset_at for c in staged)
    assert env.router.commands[-1] == '/file remove [find name~"portal-restore-"]'

    # Host key and certificates are exported by an uploaded script. The
    # passphrase on the exported keys is in the two scripts and in no command
    # line, because the SSH client logs every command it sends.
    stage = env.router.uploads["portal-restore-stage.rsc"].decode()
    assert '/ip ssh export-host-key key-file-prefix="portal-restore-hostkey"' in stage
    assert '[find name="api2"] type=pkcs12' in stage
    passphrase = stage.split("export-passphrase=")[1].split()[0]
    assert len(passphrase) == 32 and f'passphrase="{passphrase}"' in script
    assert not any(
        secret in command
        for command in env.router.commands
        for secret in (passphrase, backup_password)
    )
    assert '/file remove [find name="portal-restore-stage.rsc"]' in env.router.commands


async def test_restore_refuses_an_export_without_management_before_any_change(env, monkeypatch):
    lacking = EXPORT.replace("172.31.251.11/24", "10.9.9.1/24").replace(
        "set api-ssl certificate=api2", "set api-ssl certificate=api2\nset ssh disabled=yes"
    )
    monkeypatch.setattr(
        restore_service.backup_service,
        "read_backup_file",
        AsyncMock(return_value=lacking.encode()),
    )
    with pytest.raises(RestoreRefused) as refused:
        await _restore(env)

    message = str(refused.value)
    assert "does not configure 172.31.251.11" in message
    assert "disables the SSH service" in message
    assert "Nothing was changed" in message
    env.run_backup.assert_not_awaited()
    env.open_op.assert_not_awaited()
    assert env.router.sent("/system reset-configuration") == []
    assert env.router.sent("/system backup save") == []
    assert env.router.uploads == {}


async def test_restore_refuses_a_certificate_it_cannot_carry(env):
    env.router.certs = CERTS + "\ntemplate|false|||"
    with pytest.raises(RestoreRefused, match="unsigned template"):
        await _restore(env)
    assert env.router.sent("/system reset-configuration") == []


async def test_restore_refuses_two_certificates_with_one_name(env):
    """The export names its certificate; with two of that name it could mean either."""
    env.router.certs = CERTS + f"\napi2|false|{'c' * 64}|SKID-X|"
    with pytest.raises(RestoreRefused, match="two certificates are named 'api2'"):
        await _restore(env)
    assert env.router.sent("/system reset-configuration") == []


async def test_restore_does_not_reset_when_staging_fails(env):
    env.router.refuse["/certificate export-certificate"] = "failure: key is not exportable"
    result = await _restore(env)
    assert result["status"] == "failed"
    assert "could not export its host key and certificates" in result["message"]
    assert "key is not exportable" in result["message"]
    assert "Nothing was changed" in result["message"]
    assert env.router.sent("/system reset-configuration") == []
    assert env.statuses == ["failed"]
    assert env.router.commands[-1] == '/file remove [find name~"portal-restore-"]'


async def test_restore_is_reverted_when_the_import_fails_after_the_reset(env):
    env.probes = [
        _Probe(uptime_seconds=6, identity="MikroTik", result="failed: no such item (line 4)"),
        _Probe(uptime_seconds=3, identity="r-a", result="failed: no such item (line 4)"),
    ]
    result = await _restore(env)
    assert result["status"] == "reverted"
    assert "no such item" in result["message"] and "rebooted twice" in result["message"]
    assert env.statuses == ["reverted"]
    env.api.assert_not_awaited()


async def test_restore_is_failed_when_the_script_never_reports(env):
    # Reachable, rebooted, but no result file: half-applied or stuck.
    env.probes = [_Probe(uptime_seconds=5, identity="MikroTik", result=None)]
    result = await _restore(env)
    assert result["status"] == "failed"
    assert "reported no result" in result["message"]
    assert PRE_SHA[:8] in result["message"]
    assert env.statuses == ["failed"]


async def test_restore_reports_a_configuration_that_differs(env):
    env.probes = [_Probe(uptime_seconds=5, identity="r-a", result="ok")]
    real_answer = env.router._answer
    calls = {"exports": 0}

    def answer(command):
        if command == "/export compact":
            calls["exports"] += 1
            if calls["exports"] > 1:  # the comparison after the restore
                return EXPORT.replace("name=r-a", "name=other")
        return real_answer(command)

    env.router._answer = answer
    result = await _restore(env)
    assert result["status"] == "committed"
    assert "differs from that backup" in result["message"]


async def test_restore_uses_flash_on_a_router_with_a_ram_disk_root(env):
    env.router.flash = True
    env.probes = [_Probe(uptime_seconds=5, identity="r-a", result="ok")]
    await _restore(env)
    assert env.router.sent("/system reset-configuration")[0].endswith(
        'run-after-reset="flash/portal-restore-run.rsc"'
    )
    script = env.router.uploads["flash/portal-restore-run.rsc"].decode()
    assert '/import file-name="flash/portal-restore-export.rsc"' in script
    assert 'backup load name="flash/portal-pre-push-feedc0de.backup"' in script


async def test_an_unknown_backup_version_is_an_input_error(env, monkeypatch):
    monkeypatch.setattr(
        restore_service.backup_service, "read_backup_file", AsyncMock(side_effect=KeyError("x"))
    )
    with pytest.raises(backup_service.BackupInputError):
        await _restore(env)
    env.begin.assert_not_awaited()


# --- Recovery ---------------------------------------------------------------


@pytest.mark.parametrize(
    ("probe", "age_minutes", "expected"),
    [
        (_Probe(60, "r-a", "ok"), 20, "committed"),
        (_Probe(60, "r-a", "failed: x"), 20, "reverted"),
        (_Probe(600, "r-a", None), 20, "committed"),  # restarted since the op began
        (_Probe(90000, "r-a", None), 20, "failed"),  # never restarted
        (OSError("down"), 20, "failed"),
    ],
)
async def test_recovery_reads_the_outcome_from_the_router(env, probe, age_minutes, expected):
    env.probes = [probe]
    started = datetime.now(timezone.utc) - timedelta(minutes=age_minutes)
    status, _note = await restore_service._recover_outcome(env.target, started)
    assert status == expected


# --- The rollback point and the expected reboot -----------------------------


async def test_saving_the_rollback_point_replaces_older_ones(env):
    env.router.files = {"portal-pre-push.backup", "portal-template-pre-push.backup"}
    name = await restore_service.save_pre_push_backup(env.router, "device-1", SHA)
    assert name == BACKUP_FILE
    assert env.router.commands[1:4] == [
        '/file remove [find type="backup" and name~"portal-(template-)?pre-push"]',
        '/import file-name="portal-restore-cmd.rsc"',
        '/file remove [find name="portal-restore-cmd.rsc"]',
    ]
    # Encrypted, because it stays on the router after the push commits.
    password = restore_service.pre_push_backup_password("device-1", SHA)
    assert env.router.script_lines == [
        f'/system backup save name="portal-pre-push-0123abcd" encryption=aes-sha256 password={password}'
    ]


def test_rollback_backup_password_is_per_device_and_per_push():
    one = restore_service.pre_push_backup_password("device-1", SHA)
    assert len(one) == 40 and one.isalnum()
    assert one == restore_service.pre_push_backup_password("device-1", SHA)
    assert one != restore_service.pre_push_backup_password("device-2", SHA)
    assert one != restore_service.pre_push_backup_password("device-1", PRE_SHA)


async def test_a_backup_the_router_did_not_keep_is_an_error(env):
    env.router._answer = lambda command: "0" if command.startswith(":put") else ""
    with pytest.raises(restore_service._DeviceCommandError):
        await restore_service.save_pre_push_backup(env.router, "device-1", SHA)


@pytest.mark.parametrize(
    ("text", "seconds"),
    [("00:00:15", 15), ("02:16:12", 8172), ("1d02:16:12", 94572), ("2w1d00:00:01", 1296001)],
)
def test_uptime_is_parsed_in_every_form_routeros_prints(text, seconds):
    assert restore_service._parse_uptime(text) == seconds


async def test_offline_alert_is_held_while_an_operator_s_restore_reboots_the_router(monkeypatch):
    from app.services import alert_evaluator, push_tracker

    maintenance = AsyncMock(return_value=True)
    monkeypatch.setattr(alert_evaluator, "_is_device_in_maintenance", maintenance)
    monkeypatch.setattr(push_tracker, "offline_expected", AsyncMock(return_value=True))
    await alert_evaluator.evaluate_offline("device", "tenant")
    maintenance.assert_not_awaited()  # returned before anything else was evaluated

    monkeypatch.setattr(push_tracker, "offline_expected", AsyncMock(return_value=False))
    await alert_evaluator.evaluate_offline("device", "tenant")
    maintenance.assert_awaited_once()


async def test_an_automatic_rollback_does_not_hold_the_offline_alert(env, monkeypatch):
    """That device went offline before the rollback, not because of it."""
    from app.services import push_tracker

    class Redis:
        def __init__(self):
            self.values = {}

        async def set(self, key, value, nx=False, ex=None):
            self.values[key] = value
            return True

        async def get(self, key):
            return self.values.get(key)

    redis = Redis()
    monkeypatch.setattr(push_tracker, "_get_redis", AsyncMock(return_value=redis))
    await push_tracker.begin_device_operation("d1")
    await push_tracker.begin_device_operation("d2", offline_expected=False)
    assert await push_tracker.offline_expected("d1") is True
    assert await push_tracker.offline_expected("d2") is False
    assert await push_tracker.offline_expected("d3") is False

    env.probes = [UP]
    await restore_service.rollback_to_pre_push(
        str(env.device.id), str(env.device.tenant_id), SHA, env.db, automatic=True
    )
    assert env.begin.await_args.args == (str(env.device.id), False)
    await _rollback(env)
    assert env.begin.await_args.args == (str(env.device.id), True)


async def test_a_redis_failure_does_not_hold_an_offline_alert(monkeypatch):
    from app.services import push_tracker

    monkeypatch.setattr(push_tracker, "_get_redis", AsyncMock(side_effect=OSError("down")))
    assert await push_tracker.offline_expected("device") is False
