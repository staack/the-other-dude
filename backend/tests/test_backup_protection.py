"""Backup confidentiality and restore regression tests with a real temporary Git store."""

import base64
import uuid
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from app.services import backup_service as backup, crypto, git_store, restore_service

pytestmark = pytest.mark.asyncio
EXPORT = "/system identity\nset name=lab\n"
BINARY = b"\x00\xfe\x01backup"


@pytest.fixture
def lab(tmp_path, monkeypatch):
    tenant, device = str(uuid.uuid4()), str(uuid.uuid4())
    row = SimpleNamespace(
        id=device,
        tenant_id=tenant,
        encrypted_credentials_transit="fixture",
        encrypted_credentials=None,
        hostname="lab",
        ip_address="192.0.2.33",
        device_type="routeros",
        ssh_port=2222,
    )
    db = MagicMock()
    db.execute = AsyncMock(return_value=MagicMock(scalar_one_or_none=MagicMock(return_value=row)))
    db.scalar = AsyncMock(return_value=2)
    db.flush = AsyncMock()
    monkeypatch.setattr(git_store.settings, "GIT_STORE_PATH", str(tmp_path))
    monkeypatch.setattr(backup, "_backup_credentials", AsyncMock(return_value={}))
    monkeypatch.setattr(backup, "capture_export", AsyncMock(return_value=EXPORT))
    monkeypatch.setattr(backup, "capture_binary_backup", AsyncMock(return_value=BINARY))
    return db, tenant, device


async def test_backup_pair_and_second_delta(lab, monkeypatch):
    db, tenant, device = lab
    encrypt = AsyncMock(side_effect=["vault:v1:rsc", "vault:v1:bin"] * 2)
    decrypt = AsyncMock(side_effect=[EXPORT, base64.b64encode(BINARY).decode(), EXPORT])
    monkeypatch.setattr(crypto, "encrypt_data_transit", encrypt)
    monkeypatch.setattr(crypto, "decrypt_data_transit", decrypt)
    first = await backup.run_backup(device, tenant, "manual", db)
    sha = first["commit_sha"]
    assert git_store.read_file(tenant, sha, device, "export.rsc") == b"vault:v1:rsc"
    assert git_store.read_file(tenant, sha, device, "backup.bin") == b"vault:v1:bin"
    assert await backup.read_backup_file(db, tenant, device, sha) == EXPORT.encode()
    assert await backup.read_backup_file(db, tenant, device, sha, binary=True) == BINARY
    second = await backup.run_backup(device, tenant, "pre-restore", db)
    assert second["lines_added"] == second["lines_removed"] == 0
    assert db.add.call_args.args[0].encryption_tier == 2
    decrypt.assert_awaited_with("vault:v1:rsc", tenant)


@pytest.mark.parametrize(
    "answers",
    [
        [RuntimeError("sensitive")],
        ["vault:v1:rsc", RuntimeError("sensitive")],
        ["vault:v1:rsc", "unprotected"],
    ],
)
async def test_encryption_failure_writes_neither_file(lab, monkeypatch, answers):
    db, tenant, device = lab
    commit = MagicMock()
    monkeypatch.setattr(git_store, "commit_backup", commit)
    monkeypatch.setattr(crypto, "encrypt_data_transit", AsyncMock(side_effect=answers))
    with pytest.raises(backup.BackupProtectionError, match="No backup was saved") as err:
        await backup.run_backup(device, tenant, "manual", db)
    assert "sensitive" not in str(err.value)
    commit.assert_not_called()
    db.add.assert_not_called()


async def test_legacy_pair_and_unmarked_transit(lab, monkeypatch):
    db, tenant, device = lab
    db.scalar.return_value = None
    sha = git_store.commit_backup(tenant, device, EXPORT, BINARY, "old")
    decrypt = AsyncMock(return_value=EXPORT)
    monkeypatch.setattr(crypto, "decrypt_data_transit", decrypt)
    assert await backup.read_backup_file(db, tenant, device, sha) == EXPORT.encode()
    assert await backup.read_backup_file(db, tenant, device, sha, binary=True) == BINARY
    decrypt.assert_not_awaited()
    sha = git_store.commit_backup(tenant, device, "vault:v1:old", BINARY, "missing metadata")
    assert await backup.read_backup_file(db, tenant, device, sha) == EXPORT.encode()
    decrypt.assert_awaited_once_with("vault:v1:old", tenant)


async def test_restore_stops_before_prebackup_or_ssh_on_bad_revision(lab, monkeypatch):
    db, tenant, device = lab
    sha = git_store.commit_backup(tenant, device, "vault:v1:bad", BINARY, "unreadable")
    monkeypatch.setattr(crypto, "decrypt_credentials_hybrid", AsyncMock(return_value="{}"))
    monkeypatch.setattr(
        crypto, "decrypt_data_transit", AsyncMock(side_effect=RuntimeError("private"))
    )
    monkeypatch.setattr(restore_service, "_publish_push_progress", AsyncMock())
    prebackup = AsyncMock()
    ssh = MagicMock()
    monkeypatch.setattr(backup, "run_backup", prebackup)
    monkeypatch.setattr(restore_service.device_ssh, "connect", ssh)
    with pytest.raises(backup.BackupProtectionError):
        await restore_service.restore_config(device, tenant, sha, db)
    prebackup.assert_not_awaited()
    ssh.assert_not_called()
