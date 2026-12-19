"""The service role must hold the grants its own background jobs need.

Revision 044 left tod_service without INSERT on config_push_operations and
without UPDATE on the credential columns that startup migration rewrites.
PostgreSQL then refused automatic rollback and, once the legacy-ciphertext
clearing ran unconditionally, tenant provisioning on every start.
"""

from unittest.mock import MagicMock, patch
from uuid import uuid4

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

pytestmark = pytest.mark.integration


@pytest.mark.asyncio
async def test_service_role_grants_cover_rollback_and_credential_migration(admin_engine):
    async with admin_engine.connect() as db:
        row = (
            await db.execute(
                text("""
            SELECT
                has_table_privilege('tod_service', 'config_push_operations',
                    'INSERT') AS push_insert,
                has_column_privilege('tod_service', 'certificate_authorities',
                    'encrypted_private_key', 'UPDATE') AS ca_legacy,
                has_column_privilege('tod_service', 'certificate_authorities',
                    'encrypted_private_key_transit', 'UPDATE') AS ca_transit,
                has_column_privilege('tod_service', 'device_certificates',
                    'encrypted_private_key', 'UPDATE') AS cert_legacy,
                has_column_privilege('tod_service', 'device_certificates',
                    'encrypted_private_key_transit', 'UPDATE') AS cert_transit,
                has_column_privilege('tod_service', 'notification_channels',
                    'smtp_password_transit', 'UPDATE') AS channel_transit,
                has_table_privilege('tod_service', 'certificate_authorities', 'UPDATE') AS ca_table,
                has_table_privilege('tod_service', 'device_certificates', 'UPDATE') AS cert_table,
                has_table_privilege('tod_service', 'notification_channels',
                    'UPDATE') AS channel_table
        """)
            )
        ).one()
    assert all(
        (
            row.push_insert,
            row.ca_legacy,
            row.ca_transit,
            row.cert_legacy,
            row.cert_transit,
            row.channel_transit,
        )
    )
    # The grants stay limited to the columns the jobs set.
    assert not any((row.ca_table, row.cert_table, row.channel_table))


@pytest.mark.asyncio
async def test_credential_migration_statements_run_as_the_service_role(admin_engine):
    """Every statement of the startup migration must pass the privilege check."""
    from app.services import key_service

    async with AsyncSession(admin_engine) as session:
        await session.execute(text("SET LOCAL ROLE tod_service"))
        with patch("app.services.openbao_service.get_openbao_service", return_value=MagicMock()):
            counts = await key_service.migrate_tenant_credentials(session, uuid4())
        await session.rollback()

    assert counts == {"devices": 0, "cas": 0, "certs": 0, "channels": 0, "errors": 0}
