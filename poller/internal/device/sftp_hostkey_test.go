package device

import (
	"context"
	"crypto/ed25519"
	"crypto/rand"
	"errors"
	"net"
	"strconv"
	"testing"
	"time"

	"github.com/stretchr/testify/assert"
	"github.com/stretchr/testify/require"
	"golang.org/x/crypto/ssh"
)

// startTestSSHServer runs a real in-process SSH server that accepts any
// password, and returns its address and host key fingerprint. Using a genuine
// server means the host key callback is exercised through the actual handshake
// rather than called directly.
func startTestSSHServer(t *testing.T) (addr string, hostKeyFP string) {
	t.Helper()

	_, priv, err := ed25519.GenerateKey(rand.Reader)
	require.NoError(t, err)
	signer, err := ssh.NewSignerFromSigner(priv)
	require.NoError(t, err)

	cfg := &ssh.ServerConfig{
		PasswordCallback: func(ssh.ConnMetadata, []byte) (*ssh.Permissions, error) {
			return &ssh.Permissions{}, nil
		},
	}
	cfg.AddHostKey(signer)

	ln, err := net.Listen("tcp", "127.0.0.1:0")
	require.NoError(t, err)
	t.Cleanup(func() { _ = ln.Close() })

	go func() {
		for {
			conn, err := ln.Accept()
			if err != nil {
				return
			}
			go func() {
				sc, chans, reqs, err := ssh.NewServerConn(conn, cfg)
				if err != nil {
					_ = conn.Close()
					return
				}
				go ssh.DiscardRequests(reqs)
				go func() {
					for ch := range chans {
						_ = ch.Reject(ssh.Prohibited, "no channels in test server")
					}
				}()
				_ = sc
			}()
		}
	}()

	return ln.Addr().String(), computeFingerprint(signer.PublicKey())
}

func splitHostPort(t *testing.T, addr string) (string, int) {
	t.Helper()
	host, portStr, err := net.SplitHostPort(addr)
	require.NoError(t, err)
	port, err := strconv.Atoi(portStr)
	require.NoError(t, err)
	return host, port
}

func TestNewSSHClient_FirstConnectReportsObservedFingerprint(t *testing.T) {
	addr, wantFP := startTestSSHServer(t)
	host, port := splitHostPort(t, addr)

	client, observedFP, err := NewSSHClient(host, port, "u", "p", "", "", 5*time.Second)
	require.NoError(t, err)
	defer client.Close()

	assert.Equal(t, wantFP, observedFP, "TOFU first connect must report the host key it pinned")
}

func TestNewSSHClient_AcceptsMatchingHostKey(t *testing.T) {
	addr, fp := startTestSSHServer(t)
	host, port := splitHostPort(t, addr)

	client, _, err := NewSSHClient(host, port, "u", "p", "", fp, 5*time.Second)
	require.NoError(t, err)
	defer client.Close()
}

func TestNewSSHClient_RejectsMismatchedHostKey(t *testing.T) {
	// The point of the change: an SFTP upload to a device whose host key has
	// changed must fail rather than silently trusting the new key.
	addr, _ := startTestSSHServer(t)
	host, port := splitHostPort(t, addr)

	_, _, err := NewSSHClient(host, port, "u", "p", "",
		"SHA256:AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA=", 5*time.Second)
	require.Error(t, err)

	var sshErr *SSHError
	require.True(t, errors.As(err, &sshErr), "expected a classified SSHError, got %T", err)
	assert.Equal(t, ErrHostKeyMismatch, sshErr.Kind)
}

// fakeHostKeyStore records what SettleHostKey asks of the store.
type fakeHostKeyStore struct {
	pinned    []string
	recorded  [][2]string
	cleared   []string
	updateErr error
}

func (f *fakeHostKeyStore) UpdateSSHHostKey(_ context.Context, _ string, fp string) error {
	if f.updateErr != nil {
		return f.updateErr
	}
	f.pinned = append(f.pinned, fp)
	return nil
}

func (f *fakeHostKeyStore) RecordSSHHostKeyMismatch(_ context.Context, _, pinned, observed string) error {
	f.recorded = append(f.recorded, [2]string{pinned, observed})
	return nil
}

func (f *fakeHostKeyStore) ClearSSHHostKeyMismatch(_ context.Context, _, pinned string) error {
	f.cleared = append(f.cleared, pinned)
	return nil
}

// The refusal carries the key the device presented, through the wrapping the
// SSH library adds, so it can be recorded for the operator to accept.
func TestHostKeyMismatch_CarriesThePresentedKey(t *testing.T) {
	const pin = "SHA256:AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA"
	addr, serverFP := startTestSSHServer(t)
	host, port := splitHostPort(t, addr)

	_, observedFP, err := NewSSHClient(host, port, "u", "p", "", pin, 5*time.Second)
	require.Error(t, err)
	assert.Equal(t, serverFP, observedFP)
	pinned, observed, ok := HostKeyMismatchOf(err)
	require.True(t, ok)
	assert.Equal(t, pin, pinned)
	assert.Equal(t, serverFP, observed)

	// RunCommand wraps the error once more; the fingerprints must survive.
	_, _, err = RunCommand(context.Background(), host, port, "u", "p", "", 5*time.Second, pin, "/export")
	require.Error(t, err)
	pinned, observed, ok = HostKeyMismatchOf(err)
	require.True(t, ok, "RunCommand lost the refused key: %v", err)
	assert.Equal(t, pin, pinned)
	assert.Equal(t, serverFP, observed)

	_, _, ok = HostKeyMismatchOf(errors.New("dial tcp: connection refused"))
	assert.False(t, ok)
	_, _, ok = HostKeyMismatchOf(nil)
	assert.False(t, ok)
}

func TestSettleHostKey_RecordsARefusedKeyAndPinsNothing(t *testing.T) {
	const pin = "SHA256:AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA"
	addr, serverFP := startTestSSHServer(t)
	host, port := splitHostPort(t, addr)
	_, observedFP, err := NewSSHClient(host, port, "u", "p", "", pin, 5*time.Second)
	require.Error(t, err)

	hs := &fakeHostKeyStore{}
	require.NoError(t, SettleHostKey(context.Background(), hs, "dev", pin, observedFP, err))
	assert.Equal(t, [][2]string{{pin, serverFP}}, hs.recorded)
	assert.Empty(t, hs.pinned, "a refused key must never be pinned by the poller")
	assert.Empty(t, hs.cleared)
}

func TestSettleHostKey_OtherFailuresRecordNothing(t *testing.T) {
	hs := &fakeHostKeyStore{}
	require.NoError(t, SettleHostKey(context.Background(), hs, "dev", "SHA256:pin", "SHA256:pin",
		&SSHError{Kind: ErrAuthFailed, Message: "auth"}))
	assert.Empty(t, hs.recorded)
	assert.Empty(t, hs.pinned)
	assert.Empty(t, hs.cleared)
}

func TestSettleHostKey_FirstConnectPins(t *testing.T) {
	hs := &fakeHostKeyStore{}
	require.NoError(t, SettleHostKey(context.Background(), hs, "dev", "", "SHA256:seen", nil))
	assert.Equal(t, []string{"SHA256:seen"}, hs.pinned)
	assert.Empty(t, hs.cleared)

	// A pin that cannot be stored is the caller's reason to drop the connection.
	hs = &fakeHostKeyStore{updateErr: errors.New("another key is pinned")}
	require.Error(t, SettleHostKey(context.Background(), hs, "dev", "", "SHA256:seen", nil))
}

func TestSettleHostKey_PinnedKeySeenAgainClearsTheRecord(t *testing.T) {
	hs := &fakeHostKeyStore{}
	require.NoError(t, SettleHostKey(context.Background(), hs, "dev", "SHA256:pin", "SHA256:pin", nil))
	assert.Equal(t, []string{"SHA256:pin"}, hs.cleared)
	assert.Empty(t, hs.pinned)
	assert.Empty(t, hs.recorded)
}
