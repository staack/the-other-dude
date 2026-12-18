"""Tenant-local monitoring aliases for downstream devices."""

from alembic import op

revision = "047"
down_revision = "046"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("ALTER TABLE vpn_peers ADD CONSTRAINT vpn_peer_owner UNIQUE(tenant_id,id)")
    op.execute("""CREATE TABLE vpn_targets(
        id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
        tenant_id uuid NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
        peer_id uuid NOT NULL,
        name varchar(128) NOT NULL,
        address varchar(15) NOT NULL,
        alias varchar(15) NOT NULL UNIQUE,
        device_id uuid UNIQUE,
        UNIQUE(peer_id,address),
        FOREIGN KEY (tenant_id,peer_id) REFERENCES vpn_peers(tenant_id,id),
        FOREIGN KEY (tenant_id,device_id) REFERENCES devices(tenant_id,id) ON DELETE SET NULL (device_id)
    )""")
    op.execute("ALTER TABLE vpn_targets ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE vpn_targets FORCE ROW LEVEL SECURITY")
    op.execute("""CREATE POLICY vpn_target_owner ON vpn_targets
        USING (tenant_id::text=current_setting('app.current_tenant',true))""")
    op.execute("REVOKE ALL ON vpn_targets FROM app_user")
    op.execute("GRANT SELECT,INSERT,UPDATE,DELETE ON vpn_targets TO app_user")
    op.execute("GRANT SELECT ON vpn_targets TO tod_service")
    op.execute("GRANT SELECT(alias,device_id,tenant_id) ON vpn_targets TO poller_user")
    op.execute("CREATE POLICY vpn_poll_read ON vpn_targets FOR SELECT TO poller_user USING(true)")


def downgrade():
    op.drop_table("vpn_targets")
    op.execute("ALTER TABLE vpn_peers DROP CONSTRAINT vpn_peer_owner")
