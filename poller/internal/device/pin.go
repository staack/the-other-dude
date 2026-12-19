package device

import (
	"context"
	"crypto/sha256"
	"crypto/x509"
	"encoding/hex"
	"errors"
	"fmt"
)

// Trust-on-first-use pinning for the RouterOS API certificate.
//
// A RouterOS API certificate is normally self-signed, so in "auto" mode no CA
// can say whether the peer is the router. The poller instead remembers the
// public key the router presented the first time it logged in and refuses to
// send credentials to any other key afterwards. The pin is the SHA-256 of the
// leaf certificate's SubjectPublicKeyInfo, so reissuing a certificate for the
// same key (a new validity period, a new serial) does not trip it.

// PinStore reads and records the pinned certificate fingerprint of a device.
// store.DeviceStore implements it.
type PinStore interface {
	// TLSPin returns the pinned fingerprint, or "" when the device has none.
	TLSPin(ctx context.Context, deviceID string) (string, error)
	// RecordTLSPin pins fingerprint if the device has no pin and returns the
	// fingerprint that is pinned afterwards. A different return value means
	// another pin was already there; it is never overwritten.
	RecordTLSPin(ctx context.Context, deviceID, fingerprint string) (string, error)
}

// Pins binds a PinStore to one device. Every RouterOS API connection in
// "auto" mode needs one; ConnectDevice refuses to connect without it.
type Pins struct {
	store    PinStore
	deviceID string
}

// DevicePins returns the pin handle for an enrolled device.
func DevicePins(store PinStore, deviceID string) *Pins {
	if store == nil {
		return nil
	}
	return &Pins{store: store, deviceID: deviceID}
}

// FirstContact is the pin handle for a device that has no database row yet
// (the onboarding probe). Nothing is pinned to compare against and nothing is
// recorded; the caller gets the fingerprint back and stores it with the device.
func FirstContact() *Pins {
	return &Pins{}
}

func (p *Pins) lookup(ctx context.Context) (string, error) {
	if p.store == nil {
		return "", nil
	}
	return p.store.TLSPin(ctx, p.deviceID)
}

func (p *Pins) record(ctx context.Context, fingerprint string) (string, error) {
	if p.store == nil {
		return fingerprint, nil
	}
	return p.store.RecordTLSPin(ctx, p.deviceID, fingerprint)
}

// CertChangedError reports that a device presented a certificate whose public
// key differs from the pinned one. No credentials were sent on that connection.
type CertChangedError struct {
	Address  string
	Pinned   string // SHA-256 of the pinned SubjectPublicKeyInfo, hex
	Observed string // SHA-256 of the presented SubjectPublicKeyInfo, hex
	// ObservedCert is the SHA-256 of the whole presented certificate, hex. It
	// is the value RouterOS prints as "fingerprint" in /certificate print, so
	// an operator can compare it on the router before accepting.
	ObservedCert string
}

func (e *CertChangedError) Error() string {
	return fmt.Sprintf("RouterOS API certificate of %s changed: public key %s is pinned, peer presented %s; nothing was sent",
		e.Address, e.Pinned, e.Observed)
}

// ErrPinUnavailable means the pin could not be read or recorded. The
// connection is refused: an unreadable pin must not turn into first use.
var ErrPinUnavailable = errors.New("pinned RouterOS certificate unavailable")

// TrustInfo says how the peer of an established connection was identified.
type TrustInfo struct {
	// Method is "plain", "ca", "insecure", "pin" (matched the stored pin) or
	// "first_use" (no pin existed; this connection recorded one).
	Method string
	// Fingerprint is the SHA-256 of the peer's SubjectPublicKeyInfo, hex.
	// Empty for plain connections.
	Fingerprint string
	// CertFingerprint is the SHA-256 of the whole leaf certificate, hex.
	CertFingerprint string
}

// TLS trust methods reported in TrustInfo.Method.
const (
	TrustPlain    = "plain"
	TrustCA       = "ca"
	TrustInsecure = "insecure"
	TrustPin      = "pin"
	TrustFirstUse = "first_use"
)

// SPKIFingerprint returns the pin value for a certificate: lower-case hex
// SHA-256 of its DER-encoded SubjectPublicKeyInfo.
func SPKIFingerprint(cert *x509.Certificate) string {
	sum := sha256.Sum256(cert.RawSubjectPublicKeyInfo)
	return hex.EncodeToString(sum[:])
}

// CertFingerprint returns lower-case hex SHA-256 of the whole certificate,
// the form RouterOS shows in /certificate print.
func CertFingerprint(cert *x509.Certificate) string {
	sum := sha256.Sum256(cert.Raw)
	return hex.EncodeToString(sum[:])
}
