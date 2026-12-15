"""Verify a TOD backup and unpack regular files and directories into a private staging area."""

import argparse
import hashlib
import os
import re
import shutil
import tarfile
from pathlib import Path, PurePosixPath

REQUIRED = {"database.dump", "globals.sql", "openbao-data.tar.gz", "env", "MANIFEST"}
OPTIONAL = {"git-store.tar.gz", "git-store.absent"}


def unpack(archive, destination, *, outer=False):
    destination.mkdir(mode=0o700)
    seen = set()
    for member in archive:
        path = PurePosixPath(member.name)
        if (
            path.is_absolute()
            or ".." in path.parts
            or "\\" in member.name
            or any(ord(char) < 32 for char in member.name)
            or not (
                member.isdir() or member.type in (tarfile.REGTYPE, tarfile.AREGTYPE)
            )
            or path in seen
        ):
            raise ValueError("unsafe, duplicate or unsupported archive member")
        if outer:
            if not path.parts or not re.fullmatch(
                r"tod-backup-[0-9]{8}-[0-9]{6}", path.parts[0]
            ):
                raise ValueError("invalid backup directory")
            if member.isdir() and len(path.parts) != 1:
                raise ValueError("unexpected outer directory")
            if not member.isdir() and (
                len(path.parts) != 2 or path.name not in REQUIRED | OPTIONAL
            ):
                raise ValueError("unexpected outer file")
        seen.add(path)
        target = destination.joinpath(*path.parts)
        if member.isdir():
            target.mkdir(parents=True, exist_ok=True)
        else:
            target.parent.mkdir(parents=True, exist_ok=True)
            with archive.extractfile(member) as source, target.open("xb") as output:
                shutil.copyfileobj(source, output)
            target.chmod(0o700 if member.mode & 0o111 else 0o600)


def verify(archive_path, staging, expected):
    with archive_path.open("rb") as source:
        if expected:
            if not re.fullmatch(r"[0-9a-fA-F]{64}", expected):
                raise ValueError("invalid expected SHA-256")
            if digest(source) != expected.lower():
                raise ValueError("archive SHA-256 differs from the trusted value")
            source.seek(0)
        with tarfile.open(fileobj=source, mode="r:gz") as archive:
            unpack(archive, staging / "payload", outer=True)

    roots = list((staging / "payload").iterdir())
    if len(roots) != 1:
        raise ValueError("expected one backup directory")
    payload = roots[0]
    files = {p.name for p in payload.iterdir()}
    if not REQUIRED <= files or len(files & OPTIONAL) != 1:
        raise ValueError("incomplete backup payload")

    checks = {}
    with (payload / "MANIFEST").open(encoding="utf-8") as manifest:
        for line in manifest:
            if line.rstrip("\n") == "contents:":
                break
        for line in manifest:
            match = re.fullmatch(r"  ([a-f0-9]{64})  \./([a-zA-Z0-9.\-]+)\n?", line)
            if not match or match[2] in checks:
                raise ValueError("malformed or duplicate manifest entry")
            checks[match[2]] = match[1]
    if checks.keys() != files - {"MANIFEST"}:
        raise ValueError("manifest does not cover the exact payload")
    for name, expected_hash in checks.items():
        with (payload / name).open("rb") as source:
            if digest(source) != expected_hash:
                raise ValueError(f"checksum mismatch for {name}")
    for name, target in [("openbao-data.tar.gz", "bao"), ("git-store.tar.gz", "git")]:
        if name in files:
            with tarfile.open(payload / name, mode="r:gz") as archive:
                unpack(archive, staging / target)
    return payload


def digest(source):
    result = hashlib.sha256()
    for chunk in iter(lambda: source.read(1024 * 1024), b""):
        result.update(chunk)
    return result.hexdigest()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    parser.add_argument("staging", type=Path)
    parser.add_argument("--sha256")
    args = parser.parse_args()
    os.umask(0o077)
    try:
        print(verify(args.archive, args.staging, args.sha256))
    except (OSError, ValueError, EOFError, tarfile.TarError) as error:
        parser.exit(1, f"Backup verification failed: {error}\n")
