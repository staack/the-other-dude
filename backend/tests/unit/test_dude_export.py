from pathlib import Path
import runpy
import pytest
import gzip
import json
import os

converter = runpy.run_path(str(Path(__file__).resolve().parents[3] / "scripts/dude_export.py"))


def test_expression():
    fields = {
        14030: b"cpu_usage_available()",
        14031: b'if(cpu_usage_available(), "", "down")',
        14032: b"cpu_usage()",
    }
    assert converter["expression"](fields) == "cpu"
    for body in (b"cpu_usage()+ros_command()", b"unknown()", b"cpu_usage();", b"/system restart"):
        assert converter["expression"]({**fields, 14032: body}) == "manual"


def test_binary(tmp_path):
    assert converter["decode"](b"M2\x01\x00\x00\x09\x01") == {1: 1}
    for blob in (b"M1", b"M2\x01", b"M2\x01\x00\x00\x21\x08bad", b"M2\x01\x00\x00\x7f"):
        with pytest.raises(ValueError):
            converter["decode"](blob)
    path = tmp_path / "broken"
    path.write_bytes(gzip.compress(b"invalid"))
    import tarfile

    with pytest.raises(tarfile.ReadError):
        converter["objects"](path)


@pytest.mark.skipif(not os.getenv("TOD_DUDE_TEST_ARCHIVE"), reason="private lab backup only")
def test_private_lab():
    tables = converter["objects"](Path(os.environ["TOD_DUDE_TEST_ARCHIVE"]))
    doc = converter["convert"](tables, "00000000-0000-4000-8000-000000000001")
    from app.schemas.dude import ImportDocument

    result = ImportDocument.model_validate_json(json.dumps(doc))
    assert [
        len(result.devices),
        len(result.maps),
        len(result.services),
        len(result.probes),
        len(result.notifications),
    ] == [9, 2, 38, 28, 6]
    assert sorted(len(m.links) for m in result.maps) == [0, 6]
    assert sorted(m.interval for m in result.maps) == [30, 60]
    assert sum(n.submap for m in result.maps for n in m.nodes) == 2
    assert sum(p.metric in ("cpu", "memory", "disk") for p in result.probes) == 3
    assert any(p.oid == "1.3.6.1.2.1.1.3.0" for p in result.probes)
    assert all(len(m.notifications) == 2 for m in result.maps)
    assert "@" not in json.dumps(doc)


def test_snapshot(tmp_path):
    import sqlite3
    import tarfile
    import io

    def integer(key, n):
        return key.to_bytes(3, "little") + b"\x08" + n.to_bytes(4, "little")

    def array(key, values):
        return (
            key.to_bytes(3, "little")
            + b"\x88"
            + len(values).to_bytes(2, "little")
            + b"".join(n.to_bytes(4, "little") for n in values)
        )

    def obj(kind, key, body):
        return (
            b"M2"
            + array(0xFF0001, [kind])
            + integer(0xFE0001, key)
            + b"\x10\x00\xfe\x21\x04Test"
            + body
        )

    conn = sqlite3.connect(":memory:")
    conn.execute("pragma user_version=2")
    conn.execute("create table objs(id integer primary key,obj blob)")
    base = 0x100000
    conn.executemany(
        "insert into objs values(?,?)",
        [
            (1, obj(15, 1, array(base + 8000, [0x010200C0]) + b"\x46\x1f\x10\x21\x06SECRET")),
            (
                2,
                obj(
                    10,
                    2,
                    integer(base + 25077, 30)
                    + integer(base + 25078, 5)
                    + integer(base + 25079, 3)
                    + array(base + 25081, []),
                ),
            ),
        ],
    )
    db = conn.serialize()
    conn.close()
    path = tmp_path / "backup"
    with tarfile.open(path, "w:gz") as archive:
        item = tarfile.TarInfo("dude.db")
        item.size = len(db)
        archive.addfile(item, io.BytesIO(db))
    result = converter["convert"](converter["objects"](path), "test")
    assert result["devices"][0]["ip"] == "192.0.2.1"
    assert result["maps"][0]["interval"] == 30
    assert "SECRET" not in json.dumps(result)
