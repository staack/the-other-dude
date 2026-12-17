"""Persist operator decisions and the last observed backup failure."""

from alembic import op

revision = "045"
down_revision = "044"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("""ALTER TABLE devices
        ADD COLUMN upstream_id uuid,
        ADD COLUMN approved_config_hash varchar(64),
        ADD COLUMN config_approved_at timestamptz,
        ADD COLUMN backup_failed_at timestamptz,
        ADD COLUMN verified_backup_sha text,
        ADD COLUMN backup_verified_at timestamptz,
        ADD CONSTRAINT devices_operations_key UNIQUE (tenant_id,id),
        ADD CONSTRAINT upstream_not_self CHECK (id <> upstream_id),
        ADD CONSTRAINT upstream_same_owner FOREIGN KEY (tenant_id,upstream_id)
          REFERENCES devices (tenant_id,id) ON DELETE SET NULL (upstream_id)""")
    op.execute(
        "CREATE INDEX devices_upstream ON devices(tenant_id,upstream_id) WHERE upstream_id IS NOT NULL"
    )
    op.execute(
        "CREATE INDEX operations_last_backup ON config_backup_runs(tenant_id,device_id,created_at DESC)"
    )
    op.execute("GRANT SELECT ON alembic_version, poller_heartbeats TO tod_service")


def downgrade():
    op.execute("REVOKE SELECT ON alembic_version, poller_heartbeats FROM tod_service")
    op.execute("DROP INDEX operations_last_backup")
    op.execute("""ALTER TABLE devices DROP CONSTRAINT upstream_same_owner,
        DROP CONSTRAINT devices_operations_key, DROP COLUMN upstream_id,
        DROP COLUMN approved_config_hash, DROP COLUMN config_approved_at,
        DROP COLUMN backup_failed_at, DROP COLUMN verified_backup_sha,
        DROP COLUMN backup_verified_at""")
