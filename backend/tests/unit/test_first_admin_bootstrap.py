"""First-admin bootstrap runs once per API worker and must tolerate losing the race."""

from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from sqlalchemy.exc import IntegrityError

from app import main


def _session(commit_error: Exception | None = None) -> AsyncMock:
    session = AsyncMock()
    session.add = MagicMock()
    result = MagicMock()
    result.scalar_one_or_none.return_value = None  # no users yet
    session.execute.return_value = result
    if commit_error is not None:
        session.commit.side_effect = commit_error
    factory = MagicMock()
    factory.return_value.__aenter__ = AsyncMock(return_value=session)
    factory.return_value.__aexit__ = AsyncMock(return_value=False)
    session.factory = factory
    return session


def _settings() -> MagicMock:
    return MagicMock(FIRST_ADMIN_EMAIL="admin@example.org", FIRST_ADMIN_PASSWORD="fixture-password")


@pytest.mark.asyncio
async def test_second_worker_losing_the_insert_race_still_starts():
    """Both gunicorn workers see an empty table; the loser must not abort startup."""
    duplicate = IntegrityError("INSERT INTO users", {}, Exception("users_email_key"))
    session = _session(commit_error=duplicate)

    with (
        patch.object(main, "settings", _settings()),
        patch("app.database.AdminAsyncSessionLocal", session.factory),
        patch("app.services.auth.hash_password", return_value="hash"),
    ):
        await main.bootstrap_first_admin()

    session.commit.assert_awaited_once()
    session.rollback.assert_awaited_once()


@pytest.mark.asyncio
async def test_first_worker_creates_the_admin():
    session = _session()

    with (
        patch.object(main, "settings", _settings()),
        patch("app.database.AdminAsyncSessionLocal", session.factory),
        patch("app.services.auth.hash_password", return_value="hash"),
    ):
        await main.bootstrap_first_admin()

    session.add.assert_called_once()
    session.commit.assert_awaited_once()
    session.rollback.assert_not_awaited()
