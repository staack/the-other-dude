"""Retain a single reviewed Dude topology per organization."""

from alembic import op

revision = "046"
down_revision = "045"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("""CREATE TABLE dude_imports (
        tenant_id uuid PRIMARY KEY REFERENCES tenants(id) ON DELETE CASCADE,
        document jsonb NOT NULL,
        CHECK (document->>'tenant' = tenant_id::text)
    )""")
    op.execute("ALTER TABLE dude_imports ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE dude_imports FORCE ROW LEVEL SECURITY")
    op.execute("""CREATE POLICY dude_owner ON dude_imports
        USING (tenant_id::text = current_setting('app.current_tenant', true))""")
    op.execute("REVOKE ALL ON dude_imports FROM app_user")
    op.execute("GRANT SELECT, INSERT, UPDATE ON dude_imports TO app_user")


def downgrade():
    op.drop_table("dude_imports")
