"""Provider exception details can contain API payloads. Keep them out of logs."""

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import pytest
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
    await auth.forgot_password(request, auth.ForgotPasswordRequest(email=address), db)
    assert "RuntimeError" in caplog.text
    assert address not in caplog.text and "provider echoed" not in caplog.text


@pytest.mark.asyncio
async def test_probe_failure_omits_exception_detail(caplog):
    db = AsyncMock()
    db.execute.side_effect = ValueError("sensitive profile contents")
    assert await device._decrypt_profile_credentials(db, uuid4(), uuid4()) is None
    assert "ValueError" in caplog.text
    assert "sensitive profile contents" not in caplog.text
