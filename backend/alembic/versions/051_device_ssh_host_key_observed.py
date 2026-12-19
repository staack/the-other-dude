"""Record the SSH host key a device presented instead of its pinned one.

Revision ID: 051
Revises: 050

The SSH host key of a device has been pinned on first use since revision 028.
When a device then presented a different key the connection was refused, but
nothing kept the refused key: accepting a new host key could only clear the
pin, and whatever answered next was trusted (TOD-SEC-001 follow-up). The
refused key is now recorded, shown to the operator, and accepting pins exactly
that key, as revision 050 does for the RouterOS API certificate.

Columns on devices, both nullable, both NULL for existing rows:

- ssh_host_key_observed_fingerprint: "SHA256:<base64>" of the key the device
  presented instead of ssh_host_key_fingerprint.
- ssh_host_key_changed_at: when that key was first presented. NULL while the
  device presents its pinned key.

Grants: the poller refuses the key (config backup, SSH relay, certificate
deployment), so it is the one that has to record it. poller_user holds SELECT
on devices and column UPDATE on the SSH host key and TLS pin columns
(revisions 048 and 050); it gets UPDATE on these two columns and nothing else.
The API refuses changed keys as well, since its SSH jobs now verify against
the same pin instead of a known_hosts file; tod_service and app_user already
hold table-level UPDATE on devices.
"""

from alembic import op

revision = "051"
down_revision = "050"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        "ALTER TABLE devices "
        "ADD COLUMN ssh_host_key_observed_fingerprint TEXT, "
        "ADD COLUMN ssh_host_key_changed_at TIMESTAMPTZ"
    )
    op.execute(
        "GRANT UPDATE (ssh_host_key_observed_fingerprint, ssh_host_key_changed_at) "
        "ON devices TO poller_user"
    )


def downgrade() -> None:
    op.execute(
        "REVOKE UPDATE (ssh_host_key_observed_fingerprint, ssh_host_key_changed_at) "
        "ON devices FROM poller_user"
    )
    op.execute(
        "ALTER TABLE devices "
        "DROP COLUMN ssh_host_key_changed_at, "
        "DROP COLUMN ssh_host_key_observed_fingerprint"
    )
