"""Run the migration environment offline with URL-encoded credentials."""

import runpy
from pathlib import Path
from unittest.mock import MagicMock

import pytest
from alembic import context
from alembic.config import Config


@pytest.mark.parametrize("source", ["DATABASE_URL", "TEST_DATABASE_URL"])
def test_alembic_preserves_encoded_password(monkeypatch, source):
    dsn = "postgresql+asyncpg://admin:a%2Bb%40%25%20%2F@postgres:5432/tod"
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.setenv(source, dsn)
    config = Config()
    monkeypatch.setattr(context, "config", config, raising=False)
    monkeypatch.setattr(context, "is_offline_mode", lambda: True)
    configure = MagicMock()
    monkeypatch.setattr(context, "configure", configure)
    monkeypatch.setattr(context, "begin_transaction", MagicMock())
    monkeypatch.setattr(context, "run_migrations", MagicMock())
    runpy.run_path(str(Path(__file__).parents[1] / "alembic" / "env.py"))
    assert configure.call_args.kwargs["url"] == dsn
    assert config.get_section("alembic")["sqlalchemy.url"] == dsn
