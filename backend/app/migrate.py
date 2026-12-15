"""Migration-container entry point. The serving API never receives this connection."""

import asyncio
import os

from alembic import command
from alembic.config import Config
from sqlalchemy import text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import create_async_engine, AsyncConnection


async def configure_runtime(connection: AsyncConnection) -> None:
    runtime = make_url(os.environ["TOD_SERVICE_DATABASE_URL"])
    name = runtime.username
    if not name or not runtime.password:
        raise ValueError("TOD_SERVICE_DATABASE_URL requires a dedicated login and password")

    if name == "tod_service":
        # Pass the password as a bound value. The procedural statement keeps the
        # generated ALTER ROLE out of the SQLAlchemy statement and error logs.
        await connection.execute(
            text("SELECT set_config('tod.runtime_password', :password, true)"),
            {"password": runtime.password},
        )
        await connection.execute(
            text("""DO $$ BEGIN
            EXECUTE format('ALTER ROLE tod_service LOGIN PASSWORD %L',
                           current_setting('tod.runtime_password'));
        END $$""")
        )
    else:
        # External database administrators provision their own login and password.
        # BYPASSRLS is a login attribute and cannot be inherited through a group.
        if not (
            await connection.execute(
                text("""
            SELECT rolcanlogin AND rolbypassrls AND NOT (rolsuper OR rolcreaterole OR rolcreatedb OR rolreplication)
            FROM pg_roles WHERE rolname = :name
        """),
                {"name": name},
            )
        ).scalar_one_or_none():
            raise ValueError(
                "External service login needs BYPASSRLS and no administrative role attributes"
            )
        quoted = connection.dialect.identifier_preparer.quote_identifier(name)
        await connection.execute(text(f"GRANT tod_service TO {quoted}"))


async def run() -> None:
    engine = create_async_engine(os.environ["DATABASE_URL"], hide_parameters=True)
    try:
        async with engine.begin() as connection:
            # Helm can start multiple migration init containers. Serialize their
            # Alembic version checks and role provisioning in the same transaction.
            await connection.execute(
                text("SELECT pg_advisory_xact_lock(hashtext('tod.schema-upgrade'))")
            )

            # New external databases can be created from template0, without
            # the extension the Timescale container enables on its default DB.
            await connection.execute(text("CREATE EXTENSION IF NOT EXISTS timescaledb"))

            def upgrade(sync_connection):
                config = Config("alembic.ini")
                config.attributes["connection"] = sync_connection
                command.upgrade(config, "head")

            await connection.run_sync(upgrade)
            await configure_runtime(connection)
    finally:
        await engine.dispose()


if __name__ == "__main__":
    asyncio.run(run())
