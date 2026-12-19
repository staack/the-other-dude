package device

import (
	"context"
	"crypto/ecdsa"
	"crypto/elliptic"
	"crypto/rand"
	"crypto/tls"
	"crypto/x509"
	"crypto/x509/pkix"
	"encoding/pem"
	"errors"
	"math/big"
	"net"
	"strings"
	"sync"
	"testing"
	"time"

	"github.com/go-routeros/routeros/v3/proto"
)

// fakeRouter is a RouterOS API-SSL listener. It completes the TLS handshake
// with its own certificate, accepts any login and records every sentence it
// is sent, so a test can assert whether credentials ever arrived.
type fakeRouter struct {
	port int
	cert *x509.Certificate

	mu        sync.Mutex
	sentences []string // "/login name=admin password=secret"
	conns     sync.WaitGroup
}

// waitIdle blocks until every accepted connection has been served to its end,
// so "no login arrived" is asserted after the server has finished reading.
func (f *fakeRouter) waitIdle() { f.conns.Wait() }

func (f *fakeRouter) received() []string {
	f.waitIdle()
	f.mu.Lock()
	defer f.mu.Unlock()
	return append([]string(nil), f.sentences...)
}

func (f *fakeRouter) loginsWith(password string) int {
	n := 0
	for _, s := range f.received() {
		if strings.HasPrefix(s, "/login") && strings.Contains(s, "password="+password) {
			n++
		}
	}
	return n
}

// testCA is a throwaway certificate authority.
type testCA struct {
	cert *x509.Certificate
	key  *ecdsa.PrivateKey
	pem  []byte
}

func newTestCA(t *testing.T) *testCA {
	t.Helper()
	key, err := ecdsa.GenerateKey(elliptic.P256(), rand.Reader)
	if err != nil {
		t.Fatal(err)
	}
	tmpl := &x509.Certificate{
		SerialNumber:          big.NewInt(1),
		Subject:               pkix.Name{CommonName: "pin-test-ca"},
		NotBefore:             time.Now().Add(-time.Hour),
		NotAfter:              time.Now().Add(time.Hour),
		IsCA:                  true,
		BasicConstraintsValid: true,
		KeyUsage:              x509.KeyUsageCertSign,
	}
	der, err := x509.CreateCertificate(rand.Reader, tmpl, tmpl, &key.PublicKey, key)
	if err != nil {
		t.Fatal(err)
	}
	cert, err := x509.ParseCertificate(der)
	if err != nil {
		t.Fatal(err)
	}
	return &testCA{cert: cert, key: key, pem: pem.EncodeToMemory(&pem.Block{Type: "CERTIFICATE", Bytes: der})}
}

// routerKeyPair returns a leaf certificate for 127.0.0.1: self-signed like a
// RouterOS default, or issued by ca when one is given.
func routerKeyPair(t *testing.T, ca *testCA) tls.Certificate {
	t.Helper()
	key, err := ecdsa.GenerateKey(elliptic.P256(), rand.Reader)
	if err != nil {
		t.Fatal(err)
	}
	return routerCertForKey(t, key, ca, 2)
}

func routerCertForKey(t *testing.T, key *ecdsa.PrivateKey, ca *testCA, serial int64) tls.Certificate {
	t.Helper()
	tmpl := &x509.Certificate{
		SerialNumber: big.NewInt(serial),
		Subject:      pkix.Name{CommonName: "fake-router"},
		NotBefore:    time.Now().Add(-time.Hour),
		NotAfter:     time.Now().Add(time.Hour),
		KeyUsage:     x509.KeyUsageDigitalSignature,
		ExtKeyUsage:  []x509.ExtKeyUsage{x509.ExtKeyUsageServerAuth},
		IPAddresses:  []net.IP{net.ParseIP("127.0.0.1")},
	}
	parent, signer := tmpl, key
	if ca != nil {
		parent, signer = ca.cert, ca.key
	}
	der, err := x509.CreateCertificate(rand.Reader, tmpl, parent, &key.PublicKey, signer)
	if err != nil {
		t.Fatal(err)
	}
	leaf, err := x509.ParseCertificate(der)
	if err != nil {
		t.Fatal(err)
	}
	return tls.Certificate{Certificate: [][]byte{der}, PrivateKey: key, Leaf: leaf}
}

func startFakeRouter(t *testing.T, cert tls.Certificate) *fakeRouter {
	t.Helper()
	ln, err := tls.Listen("tcp", "127.0.0.1:0", &tls.Config{
		Certificates: []tls.Certificate{cert},
		MinVersion:   tls.VersionTLS12,
	})
	if err != nil {
		t.Fatal(err)
	}
	f := &fakeRouter{port: ln.Addr().(*net.TCPAddr).Port, cert: cert.Leaf}
	t.Cleanup(func() { ln.Close() })
	go func() {
		for {
			c, err := ln.Accept()
			if err != nil {
				return
			}
			f.conns.Add(1)
			go func(c net.Conn) {
				defer f.conns.Done()
				defer c.Close()
				_ = c.SetDeadline(time.Now().Add(5 * time.Second))
				reader, writer := proto.NewReader(c), proto.NewWriter(c)
				for {
					sentence, err := reader.ReadSentence()
					if err != nil {
						return
					}
					line := sentence.Word
					for _, w := range sentence.List {
						line += " " + w.Key + "=" + w.Value
					}
					f.mu.Lock()
					f.sentences = append(f.sentences, line)
					f.mu.Unlock()
					writer.BeginSentence()
					writer.WriteWord("!done")
					if writer.EndSentence() != nil {
						return
					}
				}
			}(c)
		}
	}()
	return f
}

// memPins is an in-memory PinStore with the write-once rule of the real one.
type memPins struct {
	mu        sync.Mutex
	pins      map[string]string
	lookups   int
	records   int
	lookupErr error
	recordErr error
	// raced, when set, is what RecordTLSPin finds already pinned: another
	// connection won the first-use race.
	raced string
}

func newMemPins() *memPins { return &memPins{pins: map[string]string{}} }

func (m *memPins) TLSPin(_ context.Context, deviceID string) (string, error) {
	m.mu.Lock()
	defer m.mu.Unlock()
	m.lookups++
	if m.lookupErr != nil {
		return "", m.lookupErr
	}
	return m.pins[deviceID], nil
}

func (m *memPins) RecordTLSPin(_ context.Context, deviceID, fingerprint string) (string, error) {
	m.mu.Lock()
	defer m.mu.Unlock()
	m.records++
	if m.recordErr != nil {
		return "", m.recordErr
	}
	if m.raced != "" {
		m.pins[deviceID] = m.raced
	}
	if m.pins[deviceID] == "" {
		m.pins[deviceID] = fingerprint
	}
	return m.pins[deviceID], nil
}

func (m *memPins) pin(deviceID string) string {
	m.mu.Lock()
	defer m.mu.Unlock()
	return m.pins[deviceID]
}

const (
	pinTestUser = "admin"
	pinTestPass = "the-real-password"
	pinTestDev  = "dev-1"
)

func connectAuto(f *fakeRouter, ca []byte, mode string, pins *Pins) (TrustInfo, error) {
	c, info, err := ConnectDevice("127.0.0.1", f.port, 0, pinTestUser, pinTestPass, 3*time.Second, ca, mode, pins)
	CloseDevice(c)
	return info, err
}

// First connect in auto mode: nothing is pinned, so the poller logs in and
// records the public key it saw.
func TestAutoMode_PinsCertificateOnFirstUse(t *testing.T) {
	router := startFakeRouter(t, routerKeyPair(t, nil))
	store := newMemPins()

	for _, mode := range []string{"auto", ""} {
		deviceID := pinTestDev + mode
		info, err := connectAuto(router, nil, mode, DevicePins(store, deviceID))
		if err != nil {
			t.Fatalf("mode %q: first connect failed: %v", mode, err)
		}
		want := SPKIFingerprint(router.cert)
		if info.Method != TrustFirstUse || info.Fingerprint != want {
			t.Errorf("mode %q: trust = %+v, want first_use with %s", mode, info, want)
		}
		if info.CertFingerprint != CertFingerprint(router.cert) {
			t.Errorf("mode %q: certificate fingerprint = %s", mode, info.CertFingerprint)
		}
		if got := store.pin(deviceID); got != want {
			t.Errorf("mode %q: pinned %q, want %q", mode, got, want)
		}
	}
	if got := router.loginsWith(pinTestPass); got != 2 {
		t.Errorf("router saw %d logins, want 2", got)
	}
}

// A device whose certificate matches its pin is logged in to, and the pin is
// not written again.
func TestAutoMode_MatchingPinLogsIn(t *testing.T) {
	router := startFakeRouter(t, routerKeyPair(t, nil))
	store := newMemPins()
	store.pins[pinTestDev] = SPKIFingerprint(router.cert)

	info, err := connectAuto(router, nil, "auto", DevicePins(store, pinTestDev))
	if err != nil {
		t.Fatalf("connect with matching pin failed: %v", err)
	}
	if info.Method != TrustPin {
		t.Errorf("trust method = %q, want %q", info.Method, TrustPin)
	}
	if store.records != 0 {
		t.Errorf("pin was written %d times on a matching connect", store.records)
	}
	if got := router.loginsWith(pinTestPass); got != 1 {
		t.Errorf("router saw %d logins, want 1", got)
	}
}

// The finding itself: a peer with another key must not receive the login.
func TestAutoMode_ChangedCertificateNeverReceivesCredentials(t *testing.T) {
	original := startFakeRouter(t, routerKeyPair(t, nil))
	store := newMemPins()
	if _, err := connectAuto(original, nil, "auto", DevicePins(store, pinTestDev)); err != nil {
		t.Fatalf("first connect failed: %v", err)
	}
	pinned := store.pin(pinTestDev)

	// Something else now answers on the device's address.
	impostor := startFakeRouter(t, routerKeyPair(t, nil))
	for _, mode := range []string{"auto", ""} {
		info, err := connectAuto(impostor, nil, mode, DevicePins(store, pinTestDev))
		var changed *CertChangedError
		if !errors.As(err, &changed) {
			t.Fatalf("mode %q: want *CertChangedError, got %v", mode, err)
		}
		if changed.Pinned != pinned || changed.Observed != SPKIFingerprint(impostor.cert) ||
			changed.ObservedCert != CertFingerprint(impostor.cert) {
			t.Errorf("mode %q: error fingerprints = %+v", mode, changed)
		}
		if info.Fingerprint != SPKIFingerprint(impostor.cert) {
			t.Errorf("mode %q: observed fingerprint not reported: %+v", mode, info)
		}
	}

	if got := impostor.received(); len(got) != 0 {
		t.Fatalf("the impostor was sent %d sentence(s) after a certificate mismatch: %q", len(got), got)
	}
	if got := store.pin(pinTestDev); got != pinned {
		t.Errorf("pin changed from %q to %q without an operator", pinned, got)
	}
	if store.records != 1 {
		t.Errorf("pin written %d times, want once", store.records)
	}

	// The real device is still accepted afterwards.
	if _, err := connectAuto(original, nil, "auto", DevicePins(store, pinTestDev)); err != nil {
		t.Errorf("original device refused after an impostor was seen: %v", err)
	}
}

// The pin is on the public key: a reissued certificate for the same key is
// the same device, a new key is not.
func TestAutoMode_PinFollowsThePublicKey(t *testing.T) {
	key, err := ecdsa.GenerateKey(elliptic.P256(), rand.Reader)
	if err != nil {
		t.Fatal(err)
	}
	first := startFakeRouter(t, routerCertForKey(t, key, nil, 10))
	renewed := startFakeRouter(t, routerCertForKey(t, key, nil, 11))
	if CertFingerprint(first.cert) == CertFingerprint(renewed.cert) {
		t.Fatal("fixture: the two certificates are identical")
	}
	store := newMemPins()
	if _, err := connectAuto(first, nil, "auto", DevicePins(store, pinTestDev)); err != nil {
		t.Fatal(err)
	}
	info, err := connectAuto(renewed, nil, "auto", DevicePins(store, pinTestDev))
	if err != nil || info.Method != TrustPin {
		t.Fatalf("reissued certificate for the pinned key refused: %+v %v", info, err)
	}
}

// Without a way to read the pin there is no first use: the connection is
// refused before any login.
func TestAutoMode_UnreadablePinFailsClosed(t *testing.T) {
	router := startFakeRouter(t, routerKeyPair(t, nil))

	if _, err := connectAuto(router, nil, "auto", nil); !errors.Is(err, ErrPinUnavailable) {
		t.Errorf("auto mode without a pin store: want ErrPinUnavailable, got %v", err)
	}
	if DevicePins(nil, pinTestDev) != nil {
		t.Error("DevicePins(nil, ...) must be nil so auto mode refuses to connect")
	}

	store := newMemPins()
	store.lookupErr = errors.New("database is down")
	_, err := connectAuto(router, nil, "auto", DevicePins(store, pinTestDev))
	if !errors.Is(err, ErrPinUnavailable) {
		t.Errorf("failed pin lookup: want ErrPinUnavailable, got %v", err)
	}
	var changed *CertChangedError
	if errors.As(err, &changed) {
		t.Error("a failed pin lookup must not be reported as a changed certificate")
	}

	if got := router.received(); len(got) != 0 {
		t.Fatalf("router was sent %q although the pin could not be read", got)
	}
}

// Two first connects can race. The pin that reached the store first wins and
// the loser's connection is dropped rather than kept.
func TestAutoMode_FirstUseRaceKeepsTheStoredPin(t *testing.T) {
	router := startFakeRouter(t, routerKeyPair(t, nil))
	store := newMemPins()
	store.raced = strings.Repeat("ab", 32)

	c, _, err := ConnectDevice("127.0.0.1", router.port, 0, pinTestUser, pinTestPass, 3*time.Second, nil, "auto", DevicePins(store, pinTestDev))
	var changed *CertChangedError
	if c != nil || !errors.As(err, &changed) {
		t.Fatalf("want no client and *CertChangedError, got client=%v err=%v", c != nil, err)
	}
	if changed.Pinned != store.raced {
		t.Errorf("error names pin %q, want the stored one", changed.Pinned)
	}

	store = newMemPins()
	store.recordErr = errors.New("permission denied for table devices")
	c, _, err = ConnectDevice("127.0.0.1", router.port, 0, pinTestUser, pinTestPass, 3*time.Second, nil, "auto", DevicePins(store, pinTestDev))
	if c != nil || !errors.Is(err, ErrPinUnavailable) {
		t.Fatalf("a pin that cannot be stored must fail the connection: client=%v err=%v", c != nil, err)
	}
}

// "insecure" stays what it says: no pin is read, written or enforced.
func TestInsecureMode_IgnoresPins(t *testing.T) {
	router := startFakeRouter(t, routerKeyPair(t, nil))
	store := newMemPins()
	store.pins[pinTestDev] = strings.Repeat("00", 32) // would be a mismatch in auto mode

	for _, pins := range []*Pins{nil, DevicePins(store, pinTestDev)} {
		info, err := connectAuto(router, nil, "insecure", pins)
		if err != nil {
			t.Fatalf("insecure connect failed: %v", err)
		}
		if info.Method != TrustInsecure {
			t.Errorf("trust method = %q, want %q", info.Method, TrustInsecure)
		}
	}
	if store.lookups != 0 || store.records != 0 {
		t.Errorf("insecure mode touched the pin store: %d lookups, %d writes", store.lookups, store.records)
	}
	if got := router.loginsWith(pinTestPass); got != 2 {
		t.Errorf("router saw %d logins, want 2", got)
	}
}

// "portal_ca" stays strict: the CA decides, pins play no part, and a
// certificate the CA did not issue is refused before login.
func TestPortalCAMode_StaysStrictAndIgnoresPins(t *testing.T) {
	ca := newTestCA(t)
	issued := startFakeRouter(t, routerKeyPair(t, ca))
	selfSigned := startFakeRouter(t, routerKeyPair(t, nil))
	store := newMemPins()
	store.pins[pinTestDev] = strings.Repeat("00", 32)

	info, err := connectAuto(issued, ca.pem, "portal_ca", DevicePins(store, pinTestDev))
	if err != nil {
		t.Fatalf("CA-issued certificate refused in portal_ca mode: %v", err)
	}
	if info.Method != TrustCA {
		t.Errorf("trust method = %q, want %q", info.Method, TrustCA)
	}

	// Pinning the self-signed key must not make portal_ca accept it.
	store.pins[pinTestDev] = SPKIFingerprint(selfSigned.cert)
	_, err = connectAuto(selfSigned, ca.pem, "portal_ca", DevicePins(store, pinTestDev))
	if err == nil || !strings.Contains(err.Error(), "x509") {
		t.Fatalf("portal_ca accepted a certificate its CA did not issue: %v", err)
	}
	var changed *CertChangedError
	if errors.As(err, &changed) {
		t.Error("portal_ca reported a pin error")
	}
	if got := selfSigned.received(); len(got) != 0 {
		t.Fatalf("portal_ca sent %q to an unverified peer", got)
	}
	if store.lookups != 0 || store.records != 0 {
		t.Errorf("portal_ca touched the pin store: %d lookups, %d writes", store.lookups, store.records)
	}
}

// Auto mode with a CA that verifies the device needs no pin; with a CA that
// does not, it falls back to the pin and never to an unchecked login.
func TestAutoMode_WithCA(t *testing.T) {
	ca := newTestCA(t)
	issued := startFakeRouter(t, routerKeyPair(t, ca))
	store := newMemPins()

	info, err := connectAuto(issued, ca.pem, "auto", DevicePins(store, pinTestDev))
	if err != nil || info.Method != TrustCA {
		t.Fatalf("auto mode with a verifying CA: %+v %v", info, err)
	}
	if store.lookups != 0 || store.records != 0 {
		t.Errorf("a CA-verified connection used the pin store: %d lookups, %d writes", store.lookups, store.records)
	}

	selfSigned := startFakeRouter(t, routerKeyPair(t, nil))
	info, err = connectAuto(selfSigned, ca.pem, "auto", DevicePins(store, "dev-2"))
	if err != nil || info.Method != TrustFirstUse {
		t.Fatalf("auto mode, CA does not verify, no pin yet: %+v %v", info, err)
	}
	impostor := startFakeRouter(t, routerKeyPair(t, nil))
	_, err = connectAuto(impostor, ca.pem, "auto", DevicePins(store, "dev-2"))
	var changed *CertChangedError
	if !errors.As(err, &changed) {
		t.Fatalf("auto mode, CA does not verify, other key: want *CertChangedError, got %v", err)
	}
	if got := impostor.received(); len(got) != 0 {
		t.Fatalf("impostor was sent %q", got)
	}
}

// The onboarding probe has no device row: it reports the fingerprint it saw
// so the backend can pin it with the new device, and records nothing itself.
func TestProbeRouterOS_FirstContactReportsFingerprint(t *testing.T) {
	router := startFakeRouter(t, routerKeyPair(t, nil))

	res := ProbeRouterOS("127.0.0.1", router.port, 0, pinTestUser, pinTestPass, 3*time.Second, nil, "auto", FirstContact())
	if res.TLSFingerprint != SPKIFingerprint(router.cert) || res.TLSCertFingerprint != CertFingerprint(router.cert) {
		t.Errorf("probe fingerprints = %q / %q", res.TLSFingerprint, res.TLSCertFingerprint)
	}
	if got := router.loginsWith(pinTestPass); got != 1 {
		t.Errorf("router saw %d logins, want 1", got)
	}
}

// Test-connection on an enrolled device goes through the same check as a poll
// and names the cause instead of calling it a login or trust failure.
func TestProbeRouterOS_ChangedCertificateIsClassified(t *testing.T) {
	impostor := startFakeRouter(t, routerKeyPair(t, nil))
	store := newMemPins()
	store.pins[pinTestDev] = strings.Repeat("11", 32)

	res := ProbeRouterOS("127.0.0.1", impostor.port, 0, pinTestUser, pinTestPass, 3*time.Second, nil, "auto", DevicePins(store, pinTestDev))
	if res.OK || res.Stage != StageTLS || res.Reason != ReasonTLSCertChanged {
		t.Fatalf("probe result = ok:%v stage:%s reason:%s", res.OK, res.Stage, res.Reason)
	}
	if res.TLSFingerprint != SPKIFingerprint(impostor.cert) {
		t.Errorf("refused fingerprint not reported: %q", res.TLSFingerprint)
	}
	if res.SuggestedTLSMode != "" {
		t.Errorf("a changed certificate must not come with a suggestion to weaken the mode, got %q", res.SuggestedTLSMode)
	}
	if strings.Contains(res.Message, pinTestPass) || strings.Contains(res.Detail, pinTestPass) {
		t.Error("probe output contains the password")
	}
	if got := impostor.received(); len(got) != 0 {
		t.Fatalf("impostor was sent %q", got)
	}
}
