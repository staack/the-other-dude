"""Session invariants independent of live database and Redis services."""

import inspect
import uuid
from http.cookies import SimpleCookie
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from fastapi import HTTPException, Response

from app.config import settings
from app.routers import auth as routes
from app.services import auth


@pytest.mark.parametrize("days", [2, 14])
async def test_custom_token_cookie_and_revocation_lifetimes(monkeypatch, days):
    monkeypatch.setattr(settings, "JWT_ACCESS_TOKEN_EXPIRE_MINUTES", 6)
    monkeypatch.setattr(settings, "JWT_REFRESH_TOKEN_EXPIRE_DAYS", days)
    monkeypatch.setattr(settings, "CORS_ORIGINS", "https://one.test, https://two.test")
    user = SimpleNamespace(id=uuid.uuid4(), tenant_id=uuid.uuid4(), role="admin", is_active=True)
    result = Mock()
    result.scalar_one_or_none.return_value = user
    db = AsyncMock()
    db.execute.return_value = result
    redis = AsyncMock()
    redis.get.return_value = None
    response = Response()
    pair = await inspect.unwrap(routes.refresh_token)(
        request=None,
        response=response,
        db=db,
        redis=redis,
        refresh_token_cookie=auth.create_refresh_token(user.id),
    )
    cookies = SimpleCookie()
    for header in response.headers.getlist("set-cookie"):
        cookies.load(header)
    for kind, seconds in [("access", 360), ("refresh", days * 86400)]:
        cookie = cookies[f"{kind}_token"]
        if kind == "access":
            assert cookie.value == pair.access_token
        else:
            assert pair.refresh_token is None
            assert "refresh_token" not in pair.model_dump()
            assert cookie["path"] == "/api/auth/refresh"
        assert cookie["secure"] and cookie["httponly"]
        assert int(cookie["max-age"]) == seconds
        claims = auth.verify_token(cookie.value, expected_type=kind)
        assert claims["exp"] - claims["iat"] == seconds
    await auth.revoke_user_tokens(redis, str(user.id))
    assert redis.set.await_args.kwargs["ex"] == max(days, 7) * 86400


async def test_srp_verify_consumes_state_atomically(monkeypatch):
    redis = SimpleNamespace(getdel=AsyncMock(return_value=None))
    monkeypatch.setattr(routes, "get_redis", AsyncMock(return_value=redis))
    with pytest.raises(HTTPException) as exc:
        await inspect.unwrap(routes.srp_verify_endpoint)(
            request=None, body=SimpleNamespace(session_id="expired"), response=Response()
        )
    assert exc.value.status_code == 401
    redis.getdel.assert_awaited_once_with("srp:session:expired")
