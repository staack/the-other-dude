"""Provider exception details can contain API payloads. Keep them out of logs."""

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import pytest
from starlette.background import BackgroundTasks
from starlette.requests import Request

from app.routers import auth
from app.services import device


@pytest.mark.asyncio
async def test_reset_failure_omits_address_and_token(monkeypatch, caplog):
    address = "private@example.com"
    db = AsyncMock()
    result = MagicMock()
    result.scalar_one_or_none.return_value = SimpleNamespace(
        id=uuid4(), email=address, is_active=True
    )
    db.execute.return_value = result

    async def fail(email, token):
        raise RuntimeError(f"provider echoed {email} {token}")

    monkeypatch.setattr(auth, "_send_reset_email", fail)
    monkeypatch.setattr(auth.limiter, "enabled", False)
    request = Request(
        {"type": "http", "method": "POST", "path": "/api/auth/forgot-password", "headers": []}
    )
    tasks = BackgroundTasks()
    await auth.forgot_password(request, auth.ForgotPasswordRequest(email=address), tasks, db)
    # Delivery runs after the response; nothing has been attempted or logged yet.
    assert "RuntimeError" not in caplog.text
    await tasks()
    assert "RuntimeError" in caplog.text
    assert address not in caplog.text and "provider echoed" not in caplog.text


@pytest.mark.asyncio
async def test_probe_failure_omits_exception_detail(caplog):
    db = AsyncMock()
    db.execute.side_effect = ValueError("sensitive profile contents")
    assert await device._decrypt_profile_credentials(db, uuid4(), uuid4()) is None
    assert "ValueError" in caplog.text
    assert "sensitive profile contents" not in caplog.text


def test_sensitive_fields_and_console_control_chars():
    from app.logging_config import _console_fields
    from app.services.audit_service import redact_config_details

    event = _console_fields(None, None, {"event": "one\r\ntwo\x1b"})
    assert event["event"] == r"one\r\ntwo\x1b"
    change = redact_config_details(
        "device_update", {"changes": {"password": "hidden", "hostname": "ok"}}
    )
    assert change["changes"] == {"password": "[redacted]", "hostname": "ok"}


def test_worker_address_boundaries():
    from app.services.winbox_remote import _session_path
    from app.routers.winbox_remote import _valid_xpra_port

    assert _session_path("test-id") == "/sessions/test-id"
    for value in ("", "../other", "x?y", "a/b"):
        with pytest.raises(ValueError):
            _session_path(value)
    assert _valid_xpra_port(10100) and _valid_xpra_port(10119)
    assert not any(map(_valid_xpra_port, (None, "10100", 9090, 10120)))
