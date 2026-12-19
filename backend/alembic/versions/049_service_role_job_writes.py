"""Grant the service role the writes its own startup and rollback jobs issue.

Revision ID: 049
Revises: 048

Revision 044 gave tod_service SELECT and UPDATE on config_push_operations but
not INSERT, and SELECT only on certificate_authorities, device_certificates and
notification_channels. Two jobs that run on the service connection write there:

- Automatic rollback (push_rollback_subscriber) calls restore_config, which
  inserts the config_push_operations row. PostgreSQL refused it, so every
  automatic rollback stopped after the pre-restore backup.
- Startup credential migration (key_service.migrate_tenant_credentials) moves
  CA keys, device certificate keys and SMTP passwords to Transit and clears the
  legacy ciphertext. The unconditional clearing UPDATE was refused on every
  start, which aborted provisioning for each tenant.

The grants are limited to the columns those jobs set.
"""

from alembic import op

revision = "049"
down_revision = "048"
branch_labels = None
depends_on = None

_KEY_COLUMNS = "encrypted_private_key, encrypted_private_key_transit"


def upgrade() -> None:
    op.execute("GRANT INSERT ON config_push_operations TO tod_service")
    op.execute(
        f"GRANT UPDATE ({_KEY_COLUMNS}) ON certificate_authorities, device_certificates "
        "TO tod_service"
    )
    op.execute("GRANT UPDATE (smtp_password_transit) ON notification_channels TO tod_service")


def downgrade() -> None:
    op.execute("REVOKE UPDATE (smtp_password_transit) ON notification_channels FROM tod_service")
    op.execute(
        f"REVOKE UPDATE ({_KEY_COLUMNS}) ON certificate_authorities, device_certificates "
        "FROM tod_service"
    )
    op.execute("REVOKE INSERT ON config_push_operations FROM tod_service")
