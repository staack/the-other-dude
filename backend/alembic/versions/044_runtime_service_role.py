"""Grant the service role only the SQL operations used by privileged API work."""

from alembic import op

revision = "044"
down_revision = "043"
branch_labels = None
depends_on = None

# Human-facing tenant requests still use app_user and row-level policies.
# This separate login supports cross-tenant jobs, bootstrap and authentication.
PRIVILEGES = {
    "SELECT": (
        "tenants, users, devices, api_keys, password_reset_tokens, user_key_sets, key_access_log, "
        "system_settings, audit_logs, alert_rules, alert_rule_channels, alert_events, "
        "notification_channels, maintenance_windows, device_group_memberships, device_groups, "
        "device_tags, device_tag_assignments, config_templates, template_push_jobs, "
        "config_backup_runs, config_backup_schedules, config_push_operations, "
        "credential_profiles, certificate_authorities, device_certificates, "
        "sites, sectors, site_alert_rules, site_alert_events, vpn_config, vpn_peers, "
        "interface_metrics, health_metrics, wireless_metrics, wireless_registrations, rf_monitor_stats, "
        "snmp_metrics, device_interfaces, wireless_links, firmware_versions, firmware_upgrade_jobs, "
        "router_config_snapshots, router_config_diffs, router_config_changes"
    ),
    "INSERT": (
        "tenants, users, password_reset_tokens, user_key_sets, key_access_log, system_settings, audit_logs, "
        "alert_rules, alert_events, config_templates, config_backup_runs, site_alert_events, "
        "interface_metrics, health_metrics, wireless_metrics, wireless_registrations, rf_monitor_stats, "
        "snmp_metrics, device_interfaces, wireless_links, firmware_versions, "
        "router_config_snapshots, router_config_diffs, router_config_changes"
    ),
    "UPDATE": (
        "tenants, users, devices, password_reset_tokens, user_key_sets, api_keys, system_settings, "
        "audit_logs, alert_events, config_backup_runs, config_backup_schedules, config_push_operations, "
        "template_push_jobs, site_alert_rules, site_alert_events, device_interfaces, wireless_links, "
        "firmware_versions, firmware_upgrade_jobs"
    ),
    "DELETE": "tenants, users, user_key_sets, password_reset_tokens, router_config_snapshots, device_interfaces",
}


def upgrade() -> None:
    op.execute("""DO $$ BEGIN
        IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'tod_service') THEN
            CREATE ROLE tod_service NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION BYPASSRLS;
        END IF;
        IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'tod_service' AND rolbypassrls
            AND NOT (rolsuper OR rolcreatedb OR rolcreaterole OR rolreplication)) THEN
            RAISE EXCEPTION 'tod_service has unsafe role attributes';
        END IF;
    END $$""")
    op.execute("GRANT USAGE ON SCHEMA public TO tod_service")
    for capability, tables in PRIVILEGES.items():
        op.execute(f"GRANT {capability} ON {tables} TO tod_service")


def downgrade() -> None:
    for capability, tables in PRIVILEGES.items():
        op.execute(f"REVOKE {capability} ON {tables} FROM tod_service")
    op.execute("REVOKE USAGE ON SCHEMA public FROM tod_service")
    # Roles are cluster-wide. Other databases may use the same login.
