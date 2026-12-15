"""Bind monitoring references to tenants and serialize rule evaluation.

Revision ID: 043
Revises: 042
"""

import os

from alembic import op
import sqlalchemy as sa

revision = "043"
down_revision = "042"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("site_alert_rules", sa.Column("next_evaluation_at", sa.DateTime(timezone=True)))
    op.execute("""
        WITH ranked AS (
            SELECT id, row_number() OVER (
                PARTITION BY tenant_id, rule_id ORDER BY triggered_at DESC, id DESC
            ) AS position FROM site_alert_events WHERE state = 'active' AND rule_id IS NOT NULL
        )
        UPDATE site_alert_events e SET state = 'resolved', resolved_at = now()
        FROM ranked r WHERE e.id = r.id AND r.position > 1
    """)
    op.execute("""CREATE UNIQUE INDEX site_alert_one_active_per_rule
        ON site_alert_events (tenant_id, rule_id) WHERE state = 'active' AND rule_id IS NOT NULL""")

    # Existing mismatches remain available to the administrator for reconciliation.
    # New writes must meet the constraint immediately. Existing single-column FKs
    # retain their CASCADE/SET NULL actions on parent deletion.
    for table, key in (
        ("credential_profiles", "tenant_id, id"),
        ("sites", "tenant_id, id"),
        ("sectors", "tenant_id, site_id, id"),
    ):
        op.execute(f"ALTER TABLE {table} ADD CONSTRAINT uq_{table}_owner UNIQUE ({key})")
    for table, name, columns, parent in (
        (
            "devices",
            "device_credential_owner",
            "tenant_id, credential_profile_id",
            "credential_profiles (tenant_id, id)",
        ),
        ("site_alert_rules", "rule_site_owner", "tenant_id, site_id", "sites (tenant_id, id)"),
        (
            "site_alert_rules",
            "rule_sector_owner",
            "tenant_id, site_id, sector_id",
            "sectors (tenant_id, site_id, id)",
        ),
    ):
        op.execute(
            f"ALTER TABLE {table} ADD CONSTRAINT {name} FOREIGN KEY ({columns}) "
            f"REFERENCES {parent} DEFERRABLE INITIALLY DEFERRED NOT VALID"
        )
        op.execute(f"""DO $$ BEGIN
            ALTER TABLE {table} VALIDATE CONSTRAINT {name};
        EXCEPTION WHEN foreign_key_violation THEN
            RAISE WARNING 'Existing references require reconciliation before validating {name}';
        END $$""")

    # A system SNMP definition can serve any tenant. Tenant profiles stay private.
    op.execute("""CREATE FUNCTION tod_check_snmp_assignment() RETURNS trigger
        LANGUAGE plpgsql SET search_path = pg_catalog, public AS $$
        BEGIN
            IF NEW.snmp_profile_id IS NOT NULL AND NOT EXISTS (
                SELECT 1 FROM public.snmp_profiles p WHERE p.id = NEW.snmp_profile_id AND
                  ((p.tenant_id = NEW.tenant_id AND NOT p.is_system) OR
                   (p.tenant_id IS NULL AND p.is_system))
            ) THEN
                RAISE EXCEPTION 'SNMP profile unavailable' USING ERRCODE = '23503';
            END IF;
            RETURN NEW;
        END $$""")
    op.execute("""CREATE TRIGGER check_device_snmp_owner
        BEFORE INSERT OR UPDATE OF tenant_id, snmp_profile_id ON devices
        FOR EACH ROW EXECUTE FUNCTION tod_check_snmp_assignment()""")
    op.execute("""CREATE FUNCTION tod_keep_snmp_owner() RETURNS trigger
        LANGUAGE plpgsql SET search_path = pg_catalog AS $$
        BEGIN
            IF OLD.tenant_id IS DISTINCT FROM NEW.tenant_id OR OLD.is_system <> NEW.is_system THEN
                RAISE EXCEPTION 'SNMP profile ownership is immutable' USING ERRCODE = '23514';
            END IF;
            RETURN NEW;
        END $$""")
    op.execute("""CREATE TRIGGER keep_snmp_owner
        BEFORE UPDATE OF tenant_id, is_system ON snmp_profiles
        FOR EACH ROW EXECUTE FUNCTION tod_keep_snmp_owner()""")
    op.execute("DROP POLICY snmp_profiles_tenant_isolation ON snmp_profiles")
    op.execute("""CREATE POLICY snmp_system_read ON snmp_profiles FOR SELECT
        USING (tenant_id IS NULL AND is_system)""")
    op.execute("""CREATE POLICY snmp_tenant_access ON snmp_profiles
        USING (tenant_id IS NOT NULL AND NOT is_system AND
            (tenant_id::text = current_setting('app.current_tenant', true)
             OR current_setting('app.current_tenant', true) = 'super_admin'))""")

    conn = op.get_bind()
    roles = {"app_user", os.environ.get("TOD_MIGRATION_APP_ROLE") or "app_user"}
    for name in sorted(roles):
        role = conn.execute(
            sa.text("""
            SELECT rolsuper, rolbypassrls FROM pg_roles WHERE rolname = :name
        """),
            {"name": name},
        ).one()
        if role.rolsuper or role.rolbypassrls:
            raise RuntimeError("The configured application login must enforce row-level security")
        quoted = conn.dialect.identifier_preparer.quote_identifier(name)
        if name != "app_user":
            # Older bundled charts gave custom logins direct blanket grants.
            # Inherit current and future per-table grants defined by migrations.
            op.execute(f"GRANT app_user TO {quoted}")
        op.execute(f"ALTER DEFAULT PRIVILEGES IN SCHEMA public REVOKE ALL ON TABLES FROM {quoted}")
        op.execute(
            f"REVOKE ALL ON password_reset_tokens, system_settings, alembic_version FROM {quoted}"
        )


def downgrade() -> None:
    # Keep recovery tokens private. Restore the grants the 042 VPN code requires.
    op.execute("GRANT SELECT, INSERT, UPDATE ON system_settings TO app_user")
    op.execute("DROP POLICY snmp_tenant_access ON snmp_profiles")
    op.execute("DROP POLICY snmp_system_read ON snmp_profiles")
    op.execute("""CREATE POLICY snmp_profiles_tenant_isolation ON snmp_profiles
        USING (tenant_id IS NULL OR tenant_id::text = current_setting('app.current_tenant', true)
               OR current_setting('app.current_tenant', true) = 'super_admin')""")
    op.execute("DROP TRIGGER keep_snmp_owner ON snmp_profiles")
    op.execute("DROP FUNCTION tod_keep_snmp_owner()")
    op.execute("DROP TRIGGER check_device_snmp_owner ON devices")
    op.execute("DROP FUNCTION tod_check_snmp_assignment()")
    op.drop_constraint("rule_sector_owner", "site_alert_rules")
    op.drop_constraint("rule_site_owner", "site_alert_rules")
    op.drop_constraint("device_credential_owner", "devices")
    for table in ("credential_profiles", "sites", "sectors"):
        op.drop_constraint(f"uq_{table}_owner", table)
    op.drop_index("site_alert_one_active_per_rule", table_name="site_alert_events")
    op.drop_column("site_alert_rules", "next_evaluation_at")
