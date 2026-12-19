"""Remove database privileges the poller never uses.

Revision ID: 048
Revises: 047

poller_user bypasses row-level security so it can poll every tenant. The Go
poller reads devices, credential_profiles, certificate_authorities,
snmp_profiles and vpn_targets, and writes devices (SSH host key columns),
ingest_gaps, poller_heartbeats and key_access_log. Telemetry, alerts and audit
events travel over NATS and are written by the API. Earlier revisions granted
the role ALL on ten more tables and INSERT on the metric hypertables.
"""

from alembic import op

revision = "048"
down_revision = "047"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        "REVOKE ALL ON audit_logs, alert_rules, alert_rule_channels, alert_events, "
        "notification_channels, firmware_versions, firmware_upgrade_jobs, config_templates, "
        "config_template_tags, template_push_jobs, config_backup_runs, device_certificates, "
        "sites, sectors, site_alert_rules, site_alert_events, device_interfaces, "
        "wireless_links, interface_metrics, health_metrics, wireless_metrics, "
        "wireless_registrations, rf_monitor_stats FROM poller_user"
    )


def downgrade() -> None:
    # Restore the grants made by revisions 003 to 035.
    op.execute(
        "GRANT ALL ON audit_logs, alert_rules, alert_rule_channels, alert_events, "
        "notification_channels, firmware_versions, firmware_upgrade_jobs, config_templates, "
        "config_template_tags, template_push_jobs TO poller_user"
    )
    op.execute(
        "GRANT SELECT ON config_backup_runs, device_certificates, sites, sectors, "
        "site_alert_rules, site_alert_events, device_interfaces, wireless_links TO poller_user"
    )
    op.execute(
        "GRANT SELECT, INSERT ON interface_metrics, health_metrics, wireless_metrics, "
        "wireless_registrations, rf_monitor_stats TO poller_user"
    )
