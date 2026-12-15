"""Database engine, session factory, and dependency injection."""

import uuid
from collections.abc import AsyncGenerator
from typing import Optional

from sqlalchemy import text
from sqlalchemy.ext.asyncio import (
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from app.config import settings
from app.models.base import Base  # noqa: F401 — re-exported for backwards compat


# Dedicated DML-only cross-tenant service role for authentication and background jobs.
#
# hide_parameters=True: str(DBAPIError) otherwise embeds bound query parameters,
# and a device insert binds encrypted_credentials_transit -- so any unhandled
# DB error would write OpenBao Transit ciphertext straight into the server log.
# This redacts *parameter values* only; the SQL statement text is still logged
# in full, so errors stay diagnosable.
engine = create_async_engine(
    settings.DATABASE_URL,
    echo=settings.DEBUG,
    pool_pre_ping=True,
    pool_size=settings.DB_ADMIN_POOL_SIZE,
    max_overflow=settings.DB_ADMIN_MAX_OVERFLOW,
    hide_parameters=True,
)

# App user engine (enforces RLS — no superuser bypass)
app_engine = create_async_engine(
    settings.APP_USER_DATABASE_URL,
    echo=settings.DEBUG,
    pool_pre_ping=True,
    pool_size=settings.DB_POOL_SIZE,
    max_overflow=settings.DB_MAX_OVERFLOW,
    hide_parameters=True,
)

# Session factory for the app_user connection (RLS enforced)
AsyncSessionLocal = async_sessionmaker(
    app_engine,
    class_=AsyncSession,
    expire_on_commit=False,
    autocommit=False,
    autoflush=False,
)

# Privileged service session factory. Migrations run in a separate process.
AdminAsyncSessionLocal = async_sessionmaker(
    engine,
    class_=AsyncSession,
    expire_on_commit=False,
    autocommit=False,
    autoflush=False,
)


async def verify_runtime_database_roles() -> None:
    """Fail closed when a serving process receives an owner, DDL, or admin login."""
    for factory, needs_cross_tenant in ((AdminAsyncSessionLocal, True), (AsyncSessionLocal, False)):
        async with factory() as session:
            role = (
                await session.execute(
                    text("""
                SELECT rolbypassrls, rolsuper OR rolcreaterole OR rolcreatedb OR rolreplication
                    OR has_database_privilege(current_database(), 'CREATE')
                    OR EXISTS (SELECT 1 FROM pg_namespace n WHERE n.nspname !~ '^pg_(toast_)?temp_'
                               AND has_schema_privilege(n.oid, 'CREATE'))
                    OR EXISTS (SELECT 1 FROM pg_roles r WHERE r.rolname IN
                               ('pg_read_all_data', 'pg_write_all_data', 'pg_read_server_files',
                                'pg_write_server_files', 'pg_execute_server_program')
                               AND pg_has_role(r.oid, 'USAGE'))
                    OR EXISTS (SELECT 1 FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
                               WHERE n.nspname = 'public' AND c.relkind IN ('r', 'p', 'v', 'm')
                                 AND pg_has_role(c.relowner, 'USAGE'))
                    AS administrative
                FROM pg_roles WHERE rolname = current_user
            """)
                )
            ).one()
            if role.administrative or role.rolbypassrls != needs_cross_tenant:
                raise RuntimeError("Unexpected privileges on the configured runtime database login")


async def get_db() -> AsyncGenerator[AsyncSession, None]:
    """
    Dependency that yields an async database session using app_user (RLS enforced).

    The tenant context (SET LOCAL app.current_tenant) must be set by
    tenant_context middleware before any tenant-scoped queries.
    """
    async with AsyncSessionLocal() as session:
        try:
            yield session
            await session.commit()
        except Exception:
            await session.rollback()
            raise
        finally:
            await session.close()


async def get_admin_db() -> AsyncGenerator[AsyncSession, None]:
    """
    Dependency that yields an admin database session (bypasses RLS).
    USE ONLY for bootstrap operations and internal system tasks.
    """
    async with AdminAsyncSessionLocal() as session:
        try:
            yield session
            await session.commit()
        except Exception:
            await session.rollback()
            raise
        finally:
            await session.close()


async def set_tenant_context(session: AsyncSession, tenant_id: Optional[str]) -> None:
    """
    Set the PostgreSQL session variable for RLS enforcement.

    This MUST be called before any tenant-scoped query to activate RLS policies.
    Uses SET LOCAL so the context resets at transaction end.
    """
    if tenant_id:
        # Allow 'super_admin' as a special RLS context value for cross-tenant access.
        # Otherwise validate tenant_id is a valid UUID to prevent SQL injection.
        # SET LOCAL cannot use parameterized queries in PostgreSQL.
        if tenant_id != "super_admin":
            try:
                uuid.UUID(tenant_id)
            except ValueError:
                raise ValueError(f"Invalid tenant_id format: {tenant_id!r}")
        await session.execute(text(f"SET LOCAL app.current_tenant = '{tenant_id}'"))
    else:
        # For super_admin users: set empty string which will not match any tenant
        # The super_admin uses the admin engine which bypasses RLS
        await session.execute(text("SET LOCAL app.current_tenant = ''"))
