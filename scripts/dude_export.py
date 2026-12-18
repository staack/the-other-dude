"""Offline RouterOS The Dude DB v2 to TOD migration document. Python 3.12+."""

import argparse
import io
import gzip
import ipaddress
import json
import sqlite3
import tarfile
import uuid
from pathlib import Path

LIMIT = 64 * 1024 * 1024
NAME = 0xFE0010


def decode(data):
    if data[:2] != b"M2":
        raise ValueError("Expected M2 object")
    pos = 2
    fields = {}

    def take(size):
        nonlocal pos
        pos += size
        if pos > len(data):
            raise ValueError("Truncated M2 field")
        return data[pos - size : pos]

    def number(size):
        return int.from_bytes(take(size), "little")

    while pos < len(data):
        key = number(3)
        tag = number(1)
        kind = tag & 0xF8
        short = tag & 1
        if kind == 0:
            value = bool(short)
        elif kind == 8:
            value = number(1 if short else 4)
        elif kind == 16:
            value = number(8)
        elif kind == 24:
            value = take(16)
        elif kind in (32, 40, 48):
            value = take(number(1 if short else 2))
        elif kind in (136, 144):
            value = [number(4 if kind == 136 else 8) for _ in range(number(2))]
        elif kind in (160, 168, 176):
            value = [take(number(2)) for _ in range(number(2))]
        else:
            raise ValueError(f"Unsupported field {tag}")
        if key in fields:
            raise ValueError("Duplicate field")
        fields[key] = value
    return fields


def objects(path):
    # Never extract paths or connect SQLite to a caller-controlled file name.
    if path.stat().st_size > LIMIT:
        raise ValueError("Large archive")
    with gzip.open(path, "rb") as stream:
        raw = stream.read(LIMIT + 1)
    if len(raw) > LIMIT:
        raise ValueError("Large archive")
    with tarfile.open(fileobj=io.BytesIO(raw), mode="r:") as archive:
        databases = []
        for count, member in enumerate(archive):
            if count >= 4096 or member.name in ("dude.db-wal", "dude.db-journal"):
                raise ValueError("Not a standalone snapshot")
            if member.name == "dude.db":
                if member.sparse is not None or member.size > LIMIT:
                    raise ValueError("Unsupported database member")
                databases.append(member)
        if len(databases) != 1 or not databases[0].isreg():
            raise ValueError("Missing database")
        db = archive.extractfile(databases[0]).read()
    # SQLite deserialize needs rollback journal mode for a standalone snapshot.
    if db[:16] != b"SQLite format 3\0" or db[18:20] not in (b"\2\2", b"\1\1"):
        raise ValueError("Invalid database")
    conn = sqlite3.connect(":memory:")
    try:
        conn.setconfig(sqlite3.SQLITE_DBCONFIG_DEFENSIVE, True)
        conn.deserialize(db[:18] + b"\1\1" + db[20:])
        conn.execute("PRAGMA trusted_schema=OFF")
        conn.execute("PRAGMA query_only=ON")
        conn.setlimit(sqlite3.SQLITE_LIMIT_LENGTH, 2**20)
        conn.setlimit(sqlite3.SQLITE_LIMIT_ATTACHED, 0)
        budget = iter(range(10000))
        conn.set_progress_handler(lambda: next(budget, None) is None, 1000)
        if (
            conn.execute("pragma user_version").fetchone() != (2,)
            or not conn.execute(
                "SELECT 1 FROM pragma_table_list WHERE schema='main' AND name='objs' AND type='table'"
            ).fetchone()
        ):
            raise ValueError("Unsupported Dude database")
        tables = {}
        for index, (key, blob) in enumerate(
            conn.execute("select id,obj from main.objs")
        ):
            if index >= 50000:
                raise ValueError("Too many objects")
            fields = decode(blob)
            (kind,) = fields[0xFF0001]
            if kind in (10, 13, 15, 17, 24, 31, 74):
                table = tables.setdefault(kind, {})
                if key != fields[0xFE0001] or key in table:
                    raise ValueError("Invalid object id")
                table[key] = {
                    i - 0x100000 if i < 0xFE0000 else i: a for i, a in fields.items()
                }
        return tables
    finally:
        conn.close()


def expression(fields):
    # Recognize complete triples only. No interpreter, substring matching or eval.
    actual = tuple(fields[i] for i in range(14030, 14033))
    for metric, condition, value in [
        ("cpu", b"cpu_usage_available()", b"cpu_usage()"),
        ("memory", b"mem_size() > 0", b"mem_usage()"),
        ("disk", b"hdd_size() > 0", b"hdd_usage()"),
    ]:
        if actual == (condition, b"if(" + condition + b', "", "down")', value):
            return metric
    return "manual"


def convert(tables, tenant):
    def named(key, f):
        return dict(id=key, name=f[NAME].decode("utf-8"))

    def entries(t):
        return tables.get(t, {}).items()

    def signed(n):
        return n if n < 2**31 else n - 2**32

    devices = []
    for k, f in entries(15):
        (addr,) = f[8000]
        devices.append(
            dict(
                **named(k, f), ip=str(ipaddress.IPv4Address(addr.to_bytes(4, "little")))
            )
        )
    probes = []
    for k, f in entries(13):
        kind = {1: "ping", 3: "tcp", 5: "snmp", 8: "expression"}.get(f[14000], "manual")
        probes.append(
            dict(
                **named(k, f),
                kind=kind,
                port=f[14002],
                oid=".".join(map(str, f[14020])),
                metric=expression(f) if kind == "expression" else None,
                dialogue=any(f[i] for i in range(14010, 14017)),
            )
        )
    notifications = [
        dict(
            **named(k, f),
            kind={1: "email", 3: "popup", 4: "flash", 5: "beep", 10: "log"}.get(
                f[16001], "manual"
            ),
            enabled=f[16000],
            port=f[16005],
            transitions=f[16021],
        )
        for k, f in entries(24)
    ]
    services = [
        dict(
            id=k,
            device=f[12001],
            probe=f[12003],
            enabled=f[12000],
            notifications=f[12009],
        )
        for k, f in entries(17)
    ]
    maps = {
        k: dict(
            **named(k, f),
            interval=f[25077],
            timeout=f[25078],
            attempts=f[25079],
            notifications=f[25081],
            nodes=[],
            links=[],
        )
        for k, f in entries(10)
    }
    for k, f in entries(74):
        m = maps[f[24000]]
        if f[24002] == 1:
            link = tables[31][f[24029]]
            m["links"].append(
                dict(
                    id=f[24029],
                    source=f[24027],
                    target=f[24028],
                    interface=link[22002] if link[22000] == 1 else None,
                )
            )
        elif f[24002] == 0 and f[24003] in (0, 2):
            m["nodes"].append(
                dict(
                    id=k,
                    ref=f[24004],
                    submap=f[24003] == 2,
                    x=signed(f[24005]),
                    y=signed(f[24006]),
                )
            )
        else:
            raise ValueError("Unsupported map item")
    return dict(
        format="tod-dude-v2",
        tenant=str(tenant),
        devices=devices,
        probes=probes,
        services=services,
        notifications=notifications,
        maps=list(maps.values()),
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    parser.add_argument("--tenant", type=uuid.UUID, required=True)
    parser.add_argument(
        "--devices-only",
        action="store_true",
        help="Emit a v1 Bulk Add preview instead of a topology",
    )
    args = parser.parse_args()
    try:
        result = convert(objects(args.archive), args.tenant)
        if args.devices_only:
            result = dict(
                format="tod-dude-v1",
                tenant=str(args.tenant),
                devices=[
                    dict(hostname=d["name"], ip_address=d["ip"])
                    for d in result["devices"]
                ],
            )
        payload = json.dumps(result, ensure_ascii=False)
        if len(payload.encode("utf8")) > 2**21:
            raise ValueError("Preview too large")
        print(payload)
    except Exception:
        parser.error(
            "Invalid, oversized or unsupported Dude export. No preview generated."
        )
