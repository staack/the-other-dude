package store_test

import (
	"context"
	"testing"

	"github.com/stretchr/testify/assert"
	"github.com/stretchr/testify/require"

	"github.com/staack/the-other-dude/poller/internal/store"
	"github.com/staack/the-other-dude/poller/internal/testutil"
)

func TestDeviceStore_FetchDevices_Integration(t *testing.T) {
	if testing.Short() {
		t.Skip("skipping integration test in short mode")
	}

	connStr, cleanup := testutil.SetupPostgres(t)
	defer cleanup()

	ctx := context.Background()
	tenantID := "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"
	dummyCreds := []byte("dummy-encrypted-credentials")
	v7 := "7.16"
	major7 := 7

	// Insert 3 devices WITH encrypted_credentials (should be returned).
	id1 := testutil.InsertTestDevice(t, connStr, store.Device{
		TenantID:             tenantID,
		IPAddress:            "192.168.1.1",
		APIPort:              8728,
		APISSLPort:           8729,
		EncryptedCredentials: dummyCreds,
		RouterOSVersion:      &v7,
		MajorVersion:         &major7,
	})
	id2 := testutil.InsertTestDevice(t, connStr, store.Device{
		TenantID:             tenantID,
		IPAddress:            "192.168.1.2",
		APIPort:              8728,
		APISSLPort:           8729,
		EncryptedCredentials: dummyCreds,
	})
	id3 := testutil.InsertTestDevice(t, connStr, store.Device{
		TenantID:             tenantID,
		IPAddress:            "192.168.1.3",
		APIPort:              8728,
		APISSLPort:           8729,
		EncryptedCredentials: dummyCreds,
	})

	// Insert 1 device WITHOUT encrypted_credentials (should be excluded).
	_ = testutil.InsertTestDevice(t, connStr, store.Device{
		TenantID:  tenantID,
		IPAddress: "192.168.1.99",
		APIPort:   8728,
		// EncryptedCredentials is nil -> excluded by FetchDevices WHERE clause
	})

	ds, err := store.NewDeviceStore(ctx, connStr)
	require.NoError(t, err)
	defer ds.Close()

	devices, err := ds.FetchDevices(ctx)
	require.NoError(t, err)
	assert.Len(t, devices, 3, "should return only devices with encrypted_credentials")

	// Collect returned IDs for verification.
	returnedIDs := make(map[string]bool)
	for _, d := range devices {
		returnedIDs[d.ID] = true
	}
	assert.True(t, returnedIDs[id1], "device 1 should be returned")
	assert.True(t, returnedIDs[id2], "device 2 should be returned")
	assert.True(t, returnedIDs[id3], "device 3 should be returned")

	// Verify fields on the device with version info.
	for _, d := range devices {
		if d.ID == id1 {
			assert.Equal(t, tenantID, d.TenantID)
			assert.Equal(t, "192.168.1.1", d.IPAddress)
			assert.Equal(t, 8728, d.APIPort)
			assert.Equal(t, 8729, d.APISSLPort)
			assert.Equal(t, dummyCreds, d.EncryptedCredentials)
			require.NotNil(t, d.RouterOSVersion)
			assert.Equal(t, "7.16", *d.RouterOSVersion)
			require.NotNil(t, d.MajorVersion)
			assert.Equal(t, 7, *d.MajorVersion)

			// New fields: verify COALESCE defaults for existing RouterOS devices.
			assert.Equal(t, "routeros", d.DeviceType, "COALESCE should default to routeros")
			assert.Equal(t, 161, d.SNMPPort, "COALESCE should default to 161")
			assert.Nil(t, d.SNMPVersion, "SNMPVersion should be nil for RouterOS devices")
			assert.Nil(t, d.SNMPProfileID, "SNMPProfileID should be nil for RouterOS devices")
			assert.Nil(t, d.CredentialProfileID, "CredentialProfileID should be nil when not linked")
			assert.Nil(t, d.ProfileEncryptedCredentials, "ProfileEncryptedCredentials should be nil when no profile linked")
			assert.Nil(t, d.ProfileEncryptedCredentialsTransit, "ProfileEncryptedCredentialsTransit should be nil when no profile linked")
		}
	}
}

func TestDeviceStore_GetDevice_Integration(t *testing.T) {
	if testing.Short() {
		t.Skip("skipping integration test in short mode")
	}

	connStr, cleanup := testutil.SetupPostgres(t)
	defer cleanup()

	ctx := context.Background()
	tenantID := "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"
	dummyCreds := []byte("dummy-encrypted-credentials")

	id := testutil.InsertTestDevice(t, connStr, store.Device{
		TenantID:             tenantID,
		IPAddress:            "10.0.0.1",
		APIPort:              8728,
		APISSLPort:           8729,
		EncryptedCredentials: dummyCreds,
	})

	ds, err := store.NewDeviceStore(ctx, connStr)
	require.NoError(t, err)
	defer ds.Close()

	// Happy path: existing device.
	d, err := ds.GetDevice(ctx, id)
	require.NoError(t, err)
	assert.Equal(t, id, d.ID)
	assert.Equal(t, tenantID, d.TenantID)
	assert.Equal(t, "10.0.0.1", d.IPAddress)
	assert.Equal(t, dummyCreds, d.EncryptedCredentials)

	// Sad path: nonexistent device.
	_, err = ds.GetDevice(ctx, "00000000-0000-0000-0000-000000000000")
	assert.Error(t, err)
}

func TestDeviceStore_FetchDevices_Empty_Integration(t *testing.T) {
	if testing.Short() {
		t.Skip("skipping integration test in short mode")
	}

	connStr, cleanup := testutil.SetupPostgres(t)
	defer cleanup()

	ctx := context.Background()

	ds, err := store.NewDeviceStore(ctx, connStr)
	require.NoError(t, err)
	defer ds.Close()

	devices, err := ds.FetchDevices(ctx)
	require.NoError(t, err)
	// FetchDevices returns nil slice when no rows exist (append on nil);
	// this is acceptable Go behavior. The important thing is no error.
	assert.Empty(t, devices, "should return empty result for empty database")
}

// A host-key pin is written once.  A later connection that presents a
// different key must not be able to overwrite the pin by re-running the
// first-connect path.
func TestDeviceStore_UpdateSSHHostKey_PinsOnce_Integration(t *testing.T) {
	if testing.Short() {
		t.Skip("skipping integration test in short mode")
	}

	connStr, cleanup := testutil.SetupPostgres(t)
	defer cleanup()
	ctx := context.Background()

	id := testutil.InsertTestDevice(t, connStr, store.Device{
		TenantID:             "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee",
		IPAddress:            "192.168.1.50",
		APIPort:              8728,
		APISSLPort:           8729,
		EncryptedCredentials: []byte("dummy"),
	})
	ds, err := store.NewDeviceStore(ctx, connStr)
	require.NoError(t, err)
	defer ds.Close()

	require.NoError(t, ds.UpdateSSHHostKey(ctx, id, "SHA256:first"))
	require.Error(t, ds.UpdateSSHHostKey(ctx, id, "SHA256:second"), "a different key must not replace the pin")
	require.NoError(t, ds.UpdateSSHHostKey(ctx, id, "SHA256:first")) // re-verification of the pin is fine

	dev, err := ds.GetDevice(ctx, id)
	require.NoError(t, err)
	require.NotNil(t, dev.SSHHostKeyFingerprint)
	assert.Equal(t, "SHA256:first", *dev.SSHHostKeyFingerprint)
}

// The RouterOS API certificate pin follows the same rule: recorded on first
// use, never replaced by the poller.
func TestDeviceStore_RecordTLSPin_PinsOnce_Integration(t *testing.T) {
	if testing.Short() {
		t.Skip("skipping integration test in short mode")
	}

	connStr, cleanup := testutil.SetupPostgres(t)
	defer cleanup()
	ctx := context.Background()

	id := testutil.InsertTestDevice(t, connStr, store.Device{
		TenantID:             "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee",
		IPAddress:            "192.168.1.51",
		APIPort:              8728,
		APISSLPort:           8729,
		EncryptedCredentials: []byte("dummy"),
	})
	ds, err := store.NewDeviceStore(ctx, connStr)
	require.NoError(t, err)
	defer ds.Close()

	pin, err := ds.TLSPin(ctx, id)
	require.NoError(t, err)
	assert.Empty(t, pin, "a new device has no pin")

	stored, err := ds.RecordTLSPin(ctx, id, "first")
	require.NoError(t, err)
	assert.Equal(t, "first", stored)

	stored, err = ds.RecordTLSPin(ctx, id, "second")
	require.NoError(t, err)
	assert.Equal(t, "first", stored, "a different key must not replace the pin")

	pin, err = ds.TLSPin(ctx, id)
	require.NoError(t, err)
	assert.Equal(t, "first", pin)

	_, err = ds.RecordTLSPin(ctx, "00000000-0000-0000-0000-000000000000", "x")
	require.Error(t, err, "pinning a device that does not exist must fail")
}

func TestMonitoringAliasOwnership(t *testing.T) {
	if testing.Short() {
		t.Skip("needs PostgreSQL")
	}
	conn, stop := testutil.SetupPostgres(t)
	defer stop()
	ctx := context.Background()
	ds, err := store.NewDeviceStore(ctx, conn)
	require.NoError(t, err)
	defer ds.Close()
	tenant := "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"
	guest := "bbbbbbbb-bbbb-cccc-dddd-eeeeeeeeeeee"
	addr := "10.10.1.254"
	device := store.Device{TenantID: tenant, IPAddress: addr, EncryptedCredentials: []byte("fixture")}
	id := testutil.InsertTestDevice(t, conn, device)
	device.TenantID = guest
	foreign := testutil.InsertTestDevice(t, conn, device)
	_, err = ds.Pool().Exec(ctx, "INSERT INTO vpn_targets(alias,device_id,tenant_id) VALUES($1,$2,$3)", addr, id, tenant)
	require.NoError(t, err)
	rows, err := ds.FetchDevices(ctx)
	require.NoError(t, err)
	require.Len(t, rows, 1)
	require.Equal(t, id, rows[0].ID)
	_, err = ds.GetDevice(ctx, foreign)
	require.Error(t, err)
}
