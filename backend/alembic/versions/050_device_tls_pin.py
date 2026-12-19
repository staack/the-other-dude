"""Pin the RouterOS API certificate of a device on first use.

Revision ID: 050
Revises: 049

In "auto" TLS mode no CA can vouch for a router's self-signed certificate, so
the poller used to log in to whatever answered (TOD-SEC-001). It now records
the public key it sees on the first login and refuses to send credentials to a
different one, as it already does for SSH host keys (revision 028).

Columns on devices, all nullable, all NULL for existing rows (an existing
device is pinned by its first poll after the upgrade):

- tls_pin_fingerprint: SHA-256 of the pinned certificate's
  SubjectPublicKeyInfo, lower-case hex.
- tls_pin_first_seen: when that pin was recorded or accepted.
- tls_observed_fingerprint, tls_observed_cert_fingerprint, tls_cert_changed_at:
  set by the API while the device presents a different certificate than the
  pinned one, so the operator can compare before accepting. The second is the
  SHA-256 of the whole certificate, which RouterOS prints as "fingerprint".

Grants: revision 048 left poller_user with SELECT on devices and UPDATE on the
three SSH host key columns only. The poller writes the pin and nothing else
here, so it gets UPDATE on the two pin columns. The observed-certificate
columns are written by the API (tod_service and app_user already hold
table-level UPDATE on devices), never by the poller.
"""

from alembic import op

revision = "050"
down_revision = "049"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        "ALTER TABLE devices "
        "ADD COLUMN tls_pin_fingerprint TEXT, "
        "ADD COLUMN tls_pin_first_seen TIMESTAMPTZ, "
        "ADD COLUMN tls_observed_fingerprint TEXT, "
        "ADD COLUMN tls_observed_cert_fingerprint TEXT, "
        "ADD COLUMN tls_cert_changed_at TIMESTAMPTZ"
    )
    op.execute("GRANT UPDATE (tls_pin_fingerprint, tls_pin_first_seen) ON devices TO poller_user")


def downgrade() -> None:
    op.execute(
        "REVOKE UPDATE (tls_pin_fingerprint, tls_pin_first_seen) ON devices FROM poller_user"
    )
    op.execute(
        "ALTER TABLE devices "
        "DROP COLUMN tls_cert_changed_at, "
        "DROP COLUMN tls_observed_cert_fingerprint, "
        "DROP COLUMN tls_observed_fingerprint, "
        "DROP COLUMN tls_pin_first_seen, "
        "DROP COLUMN tls_pin_fingerprint"
    )
