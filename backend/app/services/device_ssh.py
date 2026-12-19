"""SSH connections from the API to a device, verified against its pinned host key.

There is one SSH trust store for a device: ``devices.ssh_host_key_fingerprint``,
the key pinned on first use ("SHA256:<base64>", the format ``ssh-keygen -l``
prints). The poller has always used it. The API used a separate OpenSSH
``known_hosts`` file that only a host administrator could edit, so the two
could disagree, and accepting a new host key on the device page left every
API-side SSH job (manual backup, restore, rollback, template push, firmware
upgrade) failing. Every one of those now connects through :func:`connect`.

What a connection does with the device's host key:

- **Pinned and equal**: connect. A mismatch recorded earlier is cleared.
- **Pinned and different**: refuse during the handshake, before any
  authentication, record the presented fingerprint next to the pin
  (``ssh_host_key_observed_fingerprint``), and raise
  :class:`HostKeyChangedError`. An operator compares that fingerprint and
  accepts exactly that key through the accept-identity endpoint.
- **Not pinned yet**: connect and pin the key, as the poller does. If another
  connection pinned a different key in the meantime, the stored pin wins and
  this connection is closed.
- **Pin cannot be read or written**: refuse (:class:`HostKeyPinUnavailable`).

Both errors are ``asyncssh.HostKeyNotVerifiable``, so callers that catch
``asyncssh.Error`` keep working.
"""

import logging
from typing import Any, Optional

import asyncssh
from sqlalchemy import text

from app.database import AdminAsyncSessionLocal

logger = logging.getLogger(__name__)


class HostKeyChangedError(asyncssh.HostKeyNotVerifiable):
    """The device presented another SSH host key than the pinned one."""

    def __init__(self, host: str, pinned: str, observed: str) -> None:
        super().__init__(
            f"SSH host key of {host} changed: {pinned} is pinned, the device presented "
            f"{observed}. Nothing was sent to it. Compare the fingerprint with the "
            "router and accept the new host key on the device page."
        )
        self.host = host
        self.pinned = pinned
        self.observed = observed


class HostKeyPinUnavailable(asyncssh.HostKeyNotVerifiable):
    """The pinned host key could not be read or stored, so nothing is trusted."""


def _no_other_trust(host: str, addr: str, port: Optional[int]) -> tuple[list, list, list]:
    """known_hosts source that trusts nothing.

    A callable, because asyncssh replaces an empty ``known_hosts`` value with
    ``~/.ssh/known_hosts`` of the API's own user. With no key trusted here,
    every host key is put to ``validate_host_public_key`` below.
    """
    return [], [], []


async def _read_pin(device_id: str) -> Optional[str]:
    """The pinned fingerprint of a device, or None when it has none yet."""
    async with AdminAsyncSessionLocal() as session:
        result = await session.execute(
            text("SELECT ssh_host_key_fingerprint FROM devices WHERE id = CAST(:id AS uuid)"),
            {"id": device_id},
        )
        row = result.fetchone()
    if row is None:
        raise LookupError("device not found")
    return row[0] or None


async def _pin_first_use(device_id: str, fingerprint: str) -> bool:
    """Pin a key seen on a first connection. False if another key is pinned."""
    async with AdminAsyncSessionLocal() as session:
        result = await session.execute(
            text(
                """
                UPDATE devices
                SET ssh_host_key_fingerprint = CAST(:fp AS text),
                    ssh_host_key_first_seen = COALESCE(ssh_host_key_first_seen, NOW()),
                    ssh_host_key_last_verified = NOW()
                WHERE id = CAST(:id AS uuid)
                  AND (ssh_host_key_fingerprint IS NULL
                       OR ssh_host_key_fingerprint = ''
                       OR ssh_host_key_fingerprint = CAST(:fp AS text))
                """
            ),
            {"id": device_id, "fp": fingerprint},
        )
        await session.commit()
        return result.rowcount > 0


async def _record_mismatch(device_id: str, pinned: str, observed: str) -> None:
    """Store the key a device presented instead of the pinned one.

    Only while the stored pin is still the one this connection compared
    against. The time is kept while the same key keeps being presented.
    Same statement as the poller's ``RecordSSHHostKeyMismatch``.
    """
    async with AdminAsyncSessionLocal() as session:
        await session.execute(
            text(
                """
                UPDATE devices
                SET ssh_host_key_changed_at = CASE
                        WHEN ssh_host_key_observed_fingerprint = CAST(:observed AS text)
                            THEN COALESCE(ssh_host_key_changed_at, NOW())
                        ELSE NOW() END,
                    ssh_host_key_observed_fingerprint = CAST(:observed AS text)
                WHERE id = CAST(:id AS uuid)
                  AND ssh_host_key_fingerprint = CAST(:pinned AS text)
                  AND CAST(:observed AS text) <> CAST(:pinned AS text)
                """
            ),
            {"id": device_id, "pinned": pinned, "observed": observed},
        )
        await session.commit()


async def _clear_mismatch(device_id: str, pinned: str) -> None:
    """Forget a recorded mismatch: the device presented its pinned key again."""
    async with AdminAsyncSessionLocal() as session:
        await session.execute(
            text(
                """
                UPDATE devices
                SET ssh_host_key_observed_fingerprint = NULL,
                    ssh_host_key_changed_at = NULL,
                    ssh_host_key_last_verified = NOW()
                WHERE id = CAST(:id AS uuid)
                  AND ssh_host_key_fingerprint = CAST(:pinned AS text)
                  AND ssh_host_key_changed_at IS NOT NULL
                """
            ),
            {"id": device_id, "pinned": pinned},
        )
        await session.commit()


async def _open(
    device_id: str, host: str, record_mismatch: bool, options: dict[str, Any]
) -> asyncssh.SSHClientConnection:
    try:
        pinned = await _read_pin(device_id)
    except Exception as exc:
        raise HostKeyPinUnavailable(
            f"The pinned SSH host key of {host} could not be read ({type(exc).__name__}); "
            "not connecting."
        ) from None

    presented: list[str] = []

    class _PinnedClient(asyncssh.SSHClient):
        def validate_host_public_key(self, host, addr, port, key) -> bool:
            fingerprint = key.get_fingerprint("sha256")
            presented.append(fingerprint)
            return pinned is None or fingerprint == pinned

    try:
        conn = await asyncssh.connect(
            host,
            known_hosts=_no_other_trust,
            client_factory=_PinnedClient,
            **options,
        )
    except asyncssh.HostKeyNotVerifiable:
        observed = presented[-1] if presented else None
        if pinned is None or observed is None or observed == pinned:
            raise
        if record_mismatch:
            try:
                await _record_mismatch(device_id, pinned, observed)
            except Exception as exc:
                logger.warning(
                    "Could not record the refused SSH host key of %s (%s)",
                    host,
                    type(exc).__name__,
                )
        logger.warning(
            "SSH host key of %s (device %s) changed: pinned %s, presented %s; refused",
            host,
            device_id,
            pinned,
            observed,
        )
        raise HostKeyChangedError(host, pinned, observed) from None

    observed = presented[-1] if presented else None
    try:
        if pinned is None:
            if observed is None:
                raise HostKeyPinUnavailable(f"{host} presented no SSH host key that can be pinned.")
            try:
                stored = await _pin_first_use(device_id, observed)
            except Exception as exc:
                raise HostKeyPinUnavailable(
                    f"The SSH host key of {host} could not be pinned ({type(exc).__name__}); "
                    "connection closed."
                ) from None
            if not stored:
                # Another connection pinned a different key while this one
                # was being set up. The stored pin wins.
                current = None
                try:
                    current = await _read_pin(device_id)
                    if current and record_mismatch:
                        await _record_mismatch(device_id, current, observed)
                except Exception:
                    pass
                raise HostKeyChangedError(host, current or "another key", observed)
            logger.info(
                "Pinned SSH host key of %s (device %s) on first use: %s", host, device_id, observed
            )
        else:
            try:
                await _clear_mismatch(device_id, pinned)
            except Exception as exc:
                logger.debug("Could not clear the SSH host key mismatch (%s)", type(exc).__name__)
    except BaseException:
        conn.close()
        raise
    return conn


class _Connecting:
    """What ``asyncssh.connect`` returns: awaitable, and an async context manager."""

    def __init__(self, coro) -> None:
        self._coro = coro
        self._conn: Optional[asyncssh.SSHClientConnection] = None

    def __await__(self):
        return self._coro.__await__()

    async def __aenter__(self) -> asyncssh.SSHClientConnection:
        self._conn = await self._coro
        return self._conn

    async def __aexit__(self, *exc_info) -> bool:
        assert self._conn is not None
        return await self._conn.__aexit__(*exc_info)


def connect(
    device_id: Any, host: str, *, record_mismatch: bool = True, **options: Any
) -> _Connecting:
    """Open an SSH connection to a device, verified against its pinned host key.

    Use it like ``asyncssh.connect``: ``await`` it, or ``async with`` it.
    ``options`` are passed to ``asyncssh.connect`` (port, username, password,
    client_keys, connect_timeout and so on). ``known_hosts`` and
    ``client_factory`` are not accepted: the pin is the only trust there is.

    ``record_mismatch=False`` is for a caller that expects a foreign key for a
    moment (waiting for a router that is resetting and has not been given its
    host key back yet). The connection is refused all the same; it just does
    not show up on the device page as a changed host key.
    """
    for reserved in ("known_hosts", "client_factory"):
        if reserved in options:
            raise TypeError(f"device_ssh.connect() does not accept {reserved!r}")
    if not device_id:
        raise TypeError("device_ssh.connect() needs the device the host key is pinned for")
    return _Connecting(_open(str(device_id), host, record_mismatch, options))
