// Package store provides database access for the poller service.
package store

import (
	"context"
	"errors"
	"fmt"

	"github.com/jackc/pgx/v5/pgxpool"
)

// Device represents a device row fetched from the devices table.
// The poller reads ALL devices across all tenants (no RLS applied to poller_user).
type Device struct {
	ID                          string
	TenantID                    string
	IPAddress                   string
	APIPort                     int
	APISSLPort                  int
	EncryptedCredentials        []byte  // legacy AES-256-GCM BYTEA
	EncryptedCredentialsTransit *string // OpenBao Transit ciphertext (TEXT, nullable)
	RouterOSVersion             *string
	MajorVersion                *int
	TLSMode                     string  // "auto", "portal_ca", "insecure" or "plain"
	CACertPEM                   *string // PEM-encoded CA cert (only populated when TLSMode = "portal_ca")
	SSHPort                     int     // SSH port for config backup (default 22)
	SSHHostKeyFingerprint       *string // TOFU SSH host key fingerprint (SHA256:base64)

	// Protocol discrimination
	DeviceType string // "routeros" (default) or "snmp"

	// SNMP-specific fields (only populated when DeviceType = "snmp")
	SNMPPort      int     // default 161
	SNMPVersion   *string // "v1", "v2c", "v3"
	SNMPProfileID *string // UUID -> snmp_profiles table

	// Credential profile (applies to both device types)
	CredentialProfileID                *string // UUID -> credential_profiles table
	ProfileEncryptedCredentials        []byte  // from credential_profiles (fallback)
	ProfileEncryptedCredentialsTransit *string // from credential_profiles (fallback)
}

// DeviceStore manages PostgreSQL connections for device data access.
type DeviceStore struct {
	pool *pgxpool.Pool
}

// NewDeviceStore creates a pgx connection pool and returns a DeviceStore.
//
// The databaseURL should use the poller_user role which has SELECT-only access
// to the devices table and is not subject to RLS policies.
func NewDeviceStore(ctx context.Context, databaseURL string) (*DeviceStore, error) {
	pool, err := pgxpool.New(ctx, databaseURL)
	if err != nil {
		return nil, fmt.Errorf("creating pgx pool: %w", err)
	}

	// Verify connectivity immediately.
	if err := pool.Ping(ctx); err != nil {
		pool.Close()
		return nil, fmt.Errorf("pinging database: %w", err)
	}

	return &DeviceStore{pool: pool}, nil
}

// FetchDevices returns all devices from the database.
//
// The query reads across all tenants intentionally — the poller_user role has
// SELECT-only access without RLS so it can poll all devices.
func (s *DeviceStore) FetchDevices(ctx context.Context) ([]Device, error) {
	const query = `
		SELECT
			d.id::text,
			d.tenant_id::text,
			d.ip_address,
			d.api_port,
			d.api_ssl_port,
			d.encrypted_credentials,
			d.encrypted_credentials_transit,
			d.routeros_version,
			d.routeros_major_version,
			d.tls_mode,
			ca.cert_pem,
			COALESCE(d.ssh_port, 22),
			d.ssh_host_key_fingerprint,
			COALESCE(d.device_type, 'routeros'),
			COALESCE(d.snmp_port, 161),
			d.snmp_version,
			d.snmp_profile_id::text,
			d.credential_profile_id::text,
			cp.encrypted_credentials,
			cp.encrypted_credentials_transit
		FROM devices d
		LEFT JOIN certificate_authorities ca
			ON d.tenant_id = ca.tenant_id
			AND d.tls_mode = 'portal_ca'
		LEFT JOIN credential_profiles cp
			ON d.credential_profile_id = cp.id AND d.tenant_id = cp.tenant_id
		WHERE (d.encrypted_credentials IS NOT NULL
		   OR d.encrypted_credentials_transit IS NOT NULL
		   OR d.credential_profile_id IS NOT NULL)
          AND NOT EXISTS (
            SELECT 1 FROM vpn_targets v WHERE v.alias = d.ip_address
              AND (v.device_id IS DISTINCT FROM d.id OR v.tenant_id <> d.tenant_id)
          )
	`

	rows, err := s.pool.Query(ctx, query)
	if err != nil {
		return nil, fmt.Errorf("querying devices: %w", err)
	}
	defer rows.Close()

	var devices []Device
	for rows.Next() {
		var d Device
		if err := rows.Scan(
			&d.ID,
			&d.TenantID,
			&d.IPAddress,
			&d.APIPort,
			&d.APISSLPort,
			&d.EncryptedCredentials,
			&d.EncryptedCredentialsTransit,
			&d.RouterOSVersion,
			&d.MajorVersion,
			&d.TLSMode,
			&d.CACertPEM,
			&d.SSHPort,
			&d.SSHHostKeyFingerprint,
			&d.DeviceType,
			&d.SNMPPort,
			&d.SNMPVersion,
			&d.SNMPProfileID,
			&d.CredentialProfileID,
			&d.ProfileEncryptedCredentials,
			&d.ProfileEncryptedCredentialsTransit,
		); err != nil {
			return nil, fmt.Errorf("scanning device row: %w", err)
		}
		devices = append(devices, d)
	}

	if err := rows.Err(); err != nil {
		return nil, fmt.Errorf("iterating device rows: %w", err)
	}

	return devices, nil
}

// GetDevice returns a single device by ID for interactive command execution.
func (s *DeviceStore) GetDevice(ctx context.Context, deviceID string) (Device, error) {
	const query = `
		SELECT
			d.id::text,
			d.tenant_id::text,
			d.ip_address,
			d.api_port,
			d.api_ssl_port,
			d.encrypted_credentials,
			d.encrypted_credentials_transit,
			d.routeros_version,
			d.routeros_major_version,
			d.tls_mode,
			ca.cert_pem,
			COALESCE(d.ssh_port, 22),
			d.ssh_host_key_fingerprint,
			COALESCE(d.device_type, 'routeros'),
			COALESCE(d.snmp_port, 161),
			d.snmp_version,
			d.snmp_profile_id::text,
			d.credential_profile_id::text,
			cp.encrypted_credentials,
			cp.encrypted_credentials_transit
		FROM devices d
		LEFT JOIN certificate_authorities ca
			ON d.tenant_id = ca.tenant_id
			AND d.tls_mode = 'portal_ca'
		LEFT JOIN credential_profiles cp
			ON d.credential_profile_id = cp.id AND d.tenant_id = cp.tenant_id
		WHERE d.id = $1
          AND NOT EXISTS (
            SELECT 1 FROM vpn_targets v WHERE v.alias = d.ip_address
              AND (v.device_id IS DISTINCT FROM d.id OR v.tenant_id <> d.tenant_id)
          )
	`
	var d Device
	err := s.pool.QueryRow(ctx, query, deviceID).Scan(
		&d.ID,
		&d.TenantID,
		&d.IPAddress,
		&d.APIPort,
		&d.APISSLPort,
		&d.EncryptedCredentials,
		&d.EncryptedCredentialsTransit,
		&d.RouterOSVersion,
		&d.MajorVersion,
		&d.TLSMode,
		&d.CACertPEM,
		&d.SSHPort,
		&d.SSHHostKeyFingerprint,
		&d.DeviceType,
		&d.SNMPPort,
		&d.SNMPVersion,
		&d.SNMPProfileID,
		&d.CredentialProfileID,
		&d.ProfileEncryptedCredentials,
		&d.ProfileEncryptedCredentialsTransit,
	)
	if err != nil {
		return Device{}, fmt.Errorf("querying device %s: %w", deviceID, err)
	}
	return d, nil
}

// ErrHostKeyConflict is returned when a different fingerprint is already pinned.
var ErrHostKeyConflict = errors.New("SSH host key already pinned to a different fingerprint")

// UpdateSSHHostKey stores the SSH host key fingerprint for TOFU verification.
// Called after a successful first-connect to persist the observed fingerprint.
//
// A pin is written once: the update only applies when no fingerprint is
// stored yet (NULL or empty, both of which the SSH callback treats as
// unpinned) or the stored one matches (re-verification).  A different key
// never replaces an existing pin here; replacing a pin is an explicit
// operator action (the API's accept-identity endpoint).
func (s *DeviceStore) UpdateSSHHostKey(ctx context.Context, deviceID string, fingerprint string) error {
	const query = `UPDATE devices
		SET ssh_host_key_fingerprint = $1,
		    ssh_host_key_first_seen = COALESCE(ssh_host_key_first_seen, NOW()),
		    ssh_host_key_last_verified = NOW()
		WHERE id = $2
		  AND (ssh_host_key_fingerprint IS NULL OR ssh_host_key_fingerprint = '' OR ssh_host_key_fingerprint = $1)`
	tag, err := s.pool.Exec(ctx, query, fingerprint, deviceID)
	if err != nil {
		return fmt.Errorf("updating SSH host key for device %s: %w", deviceID, err)
	}
	if tag.RowsAffected() == 0 {
		return fmt.Errorf("%w: device %s", ErrHostKeyConflict, deviceID)
	}
	return nil
}

// RecordSSHHostKeyMismatch stores the host key a device presented instead of
// its pinned one, so an operator can compare it and accept exactly that key.
//
// It only applies while the stored pin is still the one the connection
// compared against: a refusal that arrives after the pin was replaced says
// nothing about the new pin. The time is kept while the same key keeps being
// presented, and reset when a different one appears.
func (s *DeviceStore) RecordSSHHostKeyMismatch(ctx context.Context, deviceID, pinned, observed string) error {
	const query = `UPDATE devices
		SET ssh_host_key_changed_at = CASE
		        WHEN ssh_host_key_observed_fingerprint = $3::text
		            THEN COALESCE(ssh_host_key_changed_at, NOW())
		        ELSE NOW() END,
		    ssh_host_key_observed_fingerprint = $3::text
		WHERE id = $1
		  AND ssh_host_key_fingerprint = $2::text
		  AND $3::text <> $2::text`
	if _, err := s.pool.Exec(ctx, query, deviceID, pinned, observed); err != nil {
		return fmt.Errorf("recording SSH host key mismatch for device %s: %w", deviceID, err)
	}
	return nil
}

// ClearSSHHostKeyMismatch forgets a recorded mismatch after the device has
// presented its pinned key again. It writes nothing when none is recorded,
// which is the usual case.
func (s *DeviceStore) ClearSSHHostKeyMismatch(ctx context.Context, deviceID, pinned string) error {
	const query = `UPDATE devices
		SET ssh_host_key_observed_fingerprint = NULL,
		    ssh_host_key_changed_at = NULL,
		    ssh_host_key_last_verified = NOW()
		WHERE id = $1
		  AND ssh_host_key_fingerprint = $2::text
		  AND ssh_host_key_changed_at IS NOT NULL`
	if _, err := s.pool.Exec(ctx, query, deviceID, pinned); err != nil {
		return fmt.Errorf("clearing SSH host key mismatch for device %s: %w", deviceID, err)
	}
	return nil
}

// TLSPin returns the RouterOS API certificate fingerprint pinned for a device
// (SHA-256 of the SubjectPublicKeyInfo, hex), or "" when none is pinned.
//
// It is read on every pinned connection instead of being carried in Device,
// so a pin an operator has just cleared, or one another replica has just
// written, is honoured on the next connection.
func (s *DeviceStore) TLSPin(ctx context.Context, deviceID string) (string, error) {
	var pin *string
	err := s.pool.QueryRow(ctx, `SELECT tls_pin_fingerprint FROM devices WHERE id = $1`, deviceID).Scan(&pin)
	if err != nil {
		return "", fmt.Errorf("reading TLS pin for device %s: %w", deviceID, err)
	}
	if pin == nil {
		return "", nil
	}
	return *pin, nil
}

// RecordTLSPin pins fingerprint for a device that has no pin and returns the
// fingerprint that is pinned afterwards.
//
// Like the SSH host key, a pin is written once: the update only applies while
// the column is NULL or empty. A different key never replaces an existing pin
// here; replacing one is an explicit operator action in the API.
func (s *DeviceStore) RecordTLSPin(ctx context.Context, deviceID, fingerprint string) (string, error) {
	const query = `
		WITH pinned AS (
			UPDATE devices
			SET tls_pin_fingerprint = $1, tls_pin_first_seen = NOW()
			WHERE id = $2 AND (tls_pin_fingerprint IS NULL OR tls_pin_fingerprint = '')
			RETURNING tls_pin_fingerprint
		)
		SELECT COALESCE(
			(SELECT tls_pin_fingerprint FROM pinned),
			(SELECT tls_pin_fingerprint FROM devices WHERE id = $2)
		)`
	var stored *string
	if err := s.pool.QueryRow(ctx, query, fingerprint, deviceID).Scan(&stored); err != nil {
		return "", fmt.Errorf("recording TLS pin for device %s: %w", deviceID, err)
	}
	if stored == nil || *stored == "" {
		return "", fmt.Errorf("recording TLS pin for device %s: device not found", deviceID)
	}
	return *stored, nil
}

// Pool returns the underlying pgxpool.Pool for shared use by other subsystems
// (e.g., credential cache key_access_log inserts).
func (s *DeviceStore) Pool() *pgxpool.Pool {
	return s.pool
}

// Close closes the pgx connection pool.
func (s *DeviceStore) Close() {
	s.pool.Close()
}
