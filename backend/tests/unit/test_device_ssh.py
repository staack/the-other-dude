"""API-side SSH is verified against the device's pinned host key (TOD-SEC-001).

The poller and the API used to have a trust store each: the pin in the
database, and a known_hosts file. Every API SSH connection now goes through
``device_ssh.connect`` and the pin. These tests run it against a real loopback
SSH server, so the check is exercised inside a real handshake.
"""

import base64
import hashlib
import pathlib
import re
from types import SimpleNamespace

import asyncssh
import pytest

from app.services import device_ssh

DEVICE = "512c8154-0000-4000-8000-000000000001"
OTHER_KEY = "SHA256:AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA"


def _openssh_fingerprint(key) -> str:
    """What ``ssh-keygen -l`` prints, computed without asyncssh's helper."""
    digest = hashlib.sha256(key.public_data).digest()
    return "SHA256:" + base64.b64encode(digest).decode().rstrip("=")


@pytest.fixture
def pins(monkeypatch):
    """The four statements device_ssh runs, against a dict instead of Postgres."""
    store = SimpleNamespace(pin=None, recorded=[], cleared=[], read_error=None, write_error=None)

    async def read_pin(device_id):
        assert device_id == DEVICE
        if store.read_error:
            raise store.read_error
        return store.pin

    async def pin_first_use(device_id, fingerprint):
        if store.write_error:
            raise store.write_error
        if store.pin in (None, fingerprint):
            store.pin = fingerprint
            return True
        return False

    async def record_mismatch(device_id, pinned, observed):
        store.recorded.append((pinned, observed))

    async def clear_mismatch(device_id, pinned):
        store.cleared.append(pinned)

    monkeypatch.setattr(device_ssh, "_read_pin", read_pin)
    monkeypatch.setattr(device_ssh, "_pin_first_use", pin_first_use)
    monkeypatch.setattr(device_ssh, "_record_mismatch", record_mismatch)
    monkeypatch.setattr(device_ssh, "_clear_mismatch", clear_mismatch)
    return store


@pytest.fixture
async def router():
    """A loopback SSH server that notes every connection and every login attempt."""
    seen = SimpleNamespace(connections=0, auth_attempts=0, fingerprint="", port=0)
    host_key = asyncssh.generate_private_key("ssh-rsa", key_size=2048)

    class Server(asyncssh.SSHServer):
        def connection_made(self, conn):
            seen.connections += 1

        def begin_auth(self, username):
            seen.auth_attempts += 1
            return True

        def password_auth_supported(self):
            return True

        def validate_password(self, username, password):
            return password == "secret"

    async def process(proc):
        proc.stdout.write("name: lab\n")
        proc.exit(0)

    async with asyncssh.listen(
        "127.0.0.1", 0, server_factory=Server, server_host_keys=[host_key], process_factory=process
    ) as server:
        seen.port = server.get_port()
        seen.fingerprint = _openssh_fingerprint(host_key)
        seen.host_key = host_key
        yield seen


def _options(router):
    return dict(port=router.port, username="admin", password="secret", connect_timeout=10)


async def _refused(error, router, **extra):
    """Connect, expecting a refusal. A connection that opens anyway is closed
    before the test fails, so a broken check fails here instead of leaving
    the loopback server waiting on it."""
    try:
        conn = await device_ssh.connect(DEVICE, "127.0.0.1", **extra, **_options(router))
    except error as exc:
        return exc
    conn.abort()
    pytest.fail(f"connected although {error.__name__} was expected")


async def test_pinned_key_connects_and_clears_an_old_mismatch(pins, router):
    pins.pin = router.fingerprint

    async with device_ssh.connect(DEVICE, "127.0.0.1", **_options(router)) as conn:
        result = await conn.run("/system identity print", check=True)

    assert "name: lab" in result.stdout
    assert pins.cleared == [router.fingerprint]
    assert pins.recorded == []
    assert pins.pin == router.fingerprint


async def test_changed_key_is_refused_before_any_login_and_recorded(pins, router):
    pins.pin = OTHER_KEY

    exc = await _refused(device_ssh.HostKeyChangedError, router)

    assert router.connections == 1
    assert router.auth_attempts == 0, "credentials were offered to an unpinned host key"
    # The key the device presented, in the format ssh-keygen prints, is what
    # the operator is shown and what accept pins.
    assert pins.recorded == [(OTHER_KEY, router.fingerprint)]
    assert exc.pinned == OTHER_KEY
    assert exc.observed == router.fingerprint
    assert router.fingerprint in str(exc) and OTHER_KEY in str(exc)
    # Refusing never changes the pin.
    assert pins.pin == OTHER_KEY
    assert pins.cleared == []
    # Existing handlers catch asyncssh errors; this must stay one.
    assert isinstance(exc, asyncssh.Error)


async def test_accepting_the_recorded_key_makes_the_same_connection_succeed(pins, router):
    """What the accept endpoint does to the row, and what the next job sees."""
    pins.pin = OTHER_KEY
    await _refused(device_ssh.HostKeyChangedError, router)
    _, shown = pins.recorded[-1]

    pins.pin = shown  # accept-identity pins exactly the recorded fingerprint

    conn = await device_ssh.connect(DEVICE, "127.0.0.1", **_options(router))
    try:
        assert (await conn.run("x", check=True)).stdout == "name: lab\n"
    finally:
        conn.close()
        await conn.wait_closed()
    assert router.auth_attempts == 1


async def test_a_wait_loop_can_refuse_without_recording(pins, router):
    pins.pin = OTHER_KEY

    await _refused(device_ssh.HostKeyChangedError, router, record_mismatch=False)

    assert pins.recorded == []
    assert router.auth_attempts == 0


async def test_first_connection_pins_the_key_it_saw(pins, router):
    async with device_ssh.connect(DEVICE, "127.0.0.1", **_options(router)):
        pass

    assert pins.pin == router.fingerprint
    assert pins.recorded == [] and pins.cleared == []


async def test_first_connection_loses_to_a_pin_written_meanwhile(pins, router, monkeypatch):
    """Two first connections saw different keys. The stored pin wins."""

    async def someone_else_pinned(device_id, fingerprint):
        pins.pin = OTHER_KEY
        return False

    monkeypatch.setattr(device_ssh, "_pin_first_use", someone_else_pinned)

    exc = await _refused(device_ssh.HostKeyChangedError, router)

    assert exc.pinned == OTHER_KEY and exc.observed == router.fingerprint
    assert pins.recorded == [(OTHER_KEY, router.fingerprint)]


async def test_unreadable_pin_means_no_connection_at_all(pins, router):
    pins.read_error = RuntimeError("database is down: postgresql://user:hunter2@db/tod")

    exc = await _refused(device_ssh.HostKeyPinUnavailable, router)

    assert router.connections == 0
    assert "hunter2" not in str(exc)
    assert isinstance(exc, asyncssh.Error)


async def test_a_pin_that_cannot_be_stored_closes_the_connection(pins, router):
    pins.write_error = RuntimeError("read-only transaction")

    await _refused(device_ssh.HostKeyPinUnavailable, router)

    assert pins.pin is None


async def test_the_api_users_own_known_hosts_is_not_a_second_trust_store(
    pins, router, tmp_path, monkeypatch
):
    """asyncssh falls back to ~/.ssh/known_hosts when given nothing to trust.
    A key listed there must not get past a different pin."""
    ssh_dir = tmp_path / ".ssh"
    ssh_dir.mkdir()
    (ssh_dir / "known_hosts").write_bytes(
        f"[127.0.0.1]:{router.port} ".encode() + router.host_key.export_public_key()
    )
    monkeypatch.setenv("HOME", str(tmp_path))
    pins.pin = OTHER_KEY

    await _refused(device_ssh.HostKeyChangedError, router)

    assert router.auth_attempts == 0


def test_callers_cannot_bring_their_own_trust(pins):
    with pytest.raises(TypeError):
        device_ssh.connect(DEVICE, "127.0.0.1", known_hosts=None)
    with pytest.raises(TypeError):
        device_ssh.connect(DEVICE, "127.0.0.1", client_factory=asyncssh.SSHClient)
    with pytest.raises(TypeError):
        device_ssh.connect(None, "127.0.0.1")


def test_every_api_ssh_connection_goes_through_the_pin():
    """A new SSH job that calls asyncssh.connect directly would bring back a
    second, unpinned path. device_ssh is the only module allowed to."""
    app_dir = pathlib.Path(device_ssh.__file__).resolve().parents[1]
    direct = re.compile(r"asyncssh\s*\.\s*(connect|create_connection|connect_reverse)\s*\(")
    offenders = []
    for path in sorted(app_dir.rglob("*.py")):
        if path.name == "device_ssh.py":
            continue
        source = path.read_text()
        if direct.search(source) or "known_hosts" in source:
            offenders.append(str(path.relative_to(app_dir)))
    assert offenders == []
