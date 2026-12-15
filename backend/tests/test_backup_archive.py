"""Verify restore preflight accepts regular backups and rejects unsafe archive shapes."""

import hashlib
import importlib.util
import io
import tarfile
from pathlib import Path

import pytest

path = Path(__file__).resolve().parents[2] / "scripts/check_backup_archive.py"
spec = importlib.util.spec_from_file_location("check_backup_archive", path)
archive_check = importlib.util.module_from_spec(spec)
spec.loader.exec_module(archive_check)


def archive(entries):
    raw = io.BytesIO()
    with tarfile.open(fileobj=raw, mode="w:gz") as tar:
        for name, value in entries:
            member = tarfile.TarInfo(name)
            if isinstance(value, bytes):
                member.size = len(value)
                tar.addfile(member, io.BytesIO(value))
            else:
                member.type = value[0]
                tar.addfile(member)
    return raw.getvalue()


def backup(tmp_path, *, store=None, omit=None):
    root = "tod-backup-20261214-010203"
    payload = {
        "globals.sql": b"roles",
        "env": b"fixture",
        "database.dump": b"fixture",
        "git-store.absent": b"",
        "openbao-data.tar.gz": archive(store or [("./raft/raft.db", b"data")]),
    }
    records = [
        f"  {hashlib.sha256(data).hexdigest()}  ./{name}\n"
        for name, data in payload.items()
        if name != omit
    ]
    payload["MANIFEST"] = ("contents:\n" + "".join(records)).encode()
    file = tmp_path / "fixture.tar.gz"
    file.write_bytes(archive([(f"{root}/{name}", data) for name, data in payload.items()]))
    return file


def test_complete_archive_checksums_and_unpack(tmp_path):
    file = backup(tmp_path)
    expected = hashlib.sha256(file.read_bytes()).hexdigest()
    result = archive_check.verify(file, tmp_path, expected)
    assert result.name == "tod-backup-20261214-010203"
    assert (tmp_path / "bao/raft/raft.db").read_bytes() == b"data"


def test_archive_with_wrong_trusted_digest_fails_before_unpack(tmp_path):
    with pytest.raises(ValueError, match="trusted value"):
        archive_check.verify(backup(tmp_path), tmp_path, "0" * 64)
    assert not (tmp_path / "payload").exists()


def test_manifest_must_cover_every_file(tmp_path):
    with pytest.raises(ValueError, match="cover the exact payload"):
        archive_check.verify(backup(tmp_path, omit="database.dump"), tmp_path, None)


@pytest.mark.parametrize(
    "entry",
    [
        ("../outside", b"fixture"),
        ("/absolute", b"fixture"),
        ("entry", (tarfile.SYMTYPE,)),
        ("entry", (tarfile.LNKTYPE,)),
        ("entry", (tarfile.FIFOTYPE,)),
        ("entry", (tarfile.CHRTYPE,)),
    ],
)
def test_unsafe_members_are_rejected_in_either_layer(tmp_path, entry):
    file = backup(tmp_path, store=[entry])
    with pytest.raises(ValueError, match="unsafe"):
        archive_check.verify(file, tmp_path, None)
    with tarfile.open(fileobj=io.BytesIO(archive([entry])), mode="r:gz") as outer:
        with pytest.raises(ValueError, match="unsafe"):
            archive_check.unpack(outer, tmp_path / "outer", outer=True)
