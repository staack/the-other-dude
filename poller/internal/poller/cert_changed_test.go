package poller

import (
	"encoding/json"
	"errors"
	"fmt"
	"testing"

	"github.com/stretchr/testify/assert"
	"github.com/stretchr/testify/require"

	"github.com/staack/the-other-dude/poller/internal/bus"
	"github.com/staack/the-other-dude/poller/internal/device"
	"github.com/staack/the-other-dude/poller/internal/store"
)

// A changed certificate must reach the API as its own kind of offline, with
// both fingerprints, or the operator sees an ordinary outage and has nothing
// to compare before accepting.
func TestConnectFailureEvent_CertificateChanged(t *testing.T) {
	dev := store.Device{ID: "dev-1", TenantID: "tenant-1"}
	err := fmt.Errorf("wrapped: %w", &device.CertChangedError{
		Address: "192.0.2.1:8729", Pinned: "aa", Observed: "bb", ObservedCert: "cc",
	})

	event := connectFailureEvent(dev, err)

	assert.Equal(t, "offline", event.Status)
	assert.Equal(t, bus.ErrorKindCertificateChanged, event.ErrorKind)
	assert.Equal(t, "aa", event.TLSPinnedFingerprint)
	assert.Equal(t, "bb", event.TLSObservedFingerprint)
	assert.Equal(t, "cc", event.TLSObservedCertFingerprint)

	raw, mErr := json.Marshal(event)
	require.NoError(t, mErr)
	var wire map[string]any
	require.NoError(t, json.Unmarshal(raw, &wire))
	assert.Equal(t, "certificate_changed", wire["error_kind"])
	assert.Equal(t, "bb", wire["tls_observed_fingerprint"])
}

// An ordinary connection failure stays a plain offline event: no error kind
// and no fingerprint fields on the wire.
func TestConnectFailureEvent_PlainOffline(t *testing.T) {
	event := connectFailureEvent(store.Device{ID: "dev-1", TenantID: "tenant-1"}, errors.New("connection refused"))

	assert.Equal(t, "offline", event.Status)
	assert.Empty(t, event.ErrorKind)

	raw, err := json.Marshal(event)
	require.NoError(t, err)
	assert.NotContains(t, string(raw), "error_kind")
	assert.NotContains(t, string(raw), "tls_")
}
