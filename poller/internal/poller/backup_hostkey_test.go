package poller

import (
	"context"
	"crypto/aes"
	"crypto/cipher"
	"crypto/ed25519"
	"crypto/rand"
	"crypto/sha256"
	"encoding/base64"
	"net"
	"strconv"
	"testing"
	"time"

	"github.com/alicebob/miniredis/v2"
	"github.com/redis/go-redis/v9"
	"github.com/stretchr/testify/assert"
	"github.com/stretchr/testify/require"
	"golang.org/x/crypto/ssh"

	"github.com/staack/the-other-dude/poller/internal/device"
	"github.com/staack/the-other-dude/poller/internal/store"
	"github.com/staack/the-other-dude/poller/internal/vault"
)

// hostKeyTestServer is a real SSH server that counts authentication attempts,
// so a test can show that a refused host key was sent no credentials.
type hostKeyTestServer struct {
	host        string
	port        int
	fingerprint string
	authTries   chan struct{}
}

func startHostKeyTestServer(t *testing.T) *hostKeyTestServer {
	t.Helper()
	_, priv, err := ed25519.GenerateKey(rand.Reader)
	require.NoError(t, err)
	signer, err := ssh.NewSignerFromSigner(priv)
	require.NoError(t, err)

	srv := &hostKeyTestServer{authTries: make(chan struct{}, 16)}
	cfg := &ssh.ServerConfig{
		PasswordCallback: func(ssh.ConnMetadata, []byte) (*ssh.Permissions, error) {
			srv.authTries <- struct{}{}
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
				_, chans, reqs, err := ssh.NewServerConn(conn, cfg)
				if err != nil {
					_ = conn.Close()
					return
				}
				go ssh.DiscardRequests(reqs)
				for ch := range chans {
					_ = ch.Reject(ssh.Prohibited, "no channels in test server")
				}
			}()
		}
	}()

	host, portStr, err := net.SplitHostPort(ln.Addr().String())
	require.NoError(t, err)
	srv.host = host
	srv.port, err = strconv.Atoi(portStr)
	require.NoError(t, err)
	sum := sha256.Sum256(signer.PublicKey().Marshal())
	srv.fingerprint = "SHA256:" + base64.RawStdEncoding.EncodeToString(sum[:])
	return srv
}

func legacyCredentials(t *testing.T, key []byte) []byte {
	t.Helper()
	block, err := aes.NewCipher(key)
	require.NoError(t, err)
	gcm, err := cipher.NewGCM(block)
	require.NoError(t, err)
	nonce := make([]byte, 12)
	_, err = rand.Read(nonce)
	require.NoError(t, err)
	return append(nonce, gcm.Seal(nil, nonce, []byte(`{"username":"admin","password":"secret"}`), nil)...)
}

// A backup tick against a device whose host key changed: the presented key is
// recorded against the pin, no password is offered, nothing is pinned, and the
// device goes into backoff. Once the row pins the presented key (an operator
// accepted it), the next tick connects.
func TestBackupTick_RefusedHostKeyIsRecordedAndAcceptedKeyResumes(t *testing.T) {
	srv := startHostKeyTestServer(t)
	mr, err := miniredis.Run()
	require.NoError(t, err)
	defer mr.Close()
	rc := redis.NewClient(&redis.Options{Addr: mr.Addr()})
	defer rc.Close()

	key := make([]byte, 32)
	_, err = rand.Read(key)
	require.NoError(t, err)

	oldPin := "SHA256:AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA"
	dev := store.Device{
		ID: "router", TenantID: "tenant", DeviceType: "routeros",
		IPAddress: srv.host, SSHPort: srv.port,
		EncryptedCredentials:  legacyCredentials(t, key),
		SSHHostKeyFingerprint: &oldPin,
	}
	hostKeys := newMockSSHHostKeyUpdater()
	getter := fakeDeviceGetter{dev: dev}
	bs := &BackupScheduler{
		devices:         getter,
		hostKeyStore:    hostKeys,
		credentialCache: vault.NewCredentialCache(8, time.Minute, nil, key, nil),
		redisClient:     rc,
		commandTimeout:  5 * time.Second,
		semaphore:       make(chan struct{}, 1),
	}
	state := &backupDeviceState{}
	ctx := context.Background()

	bs.executeBackupTick(ctx, dev, state)

	require.Equal(t, [][3]string{{"router", oldPin, srv.fingerprint}}, hostKeys.mismatches)
	assert.Empty(t, hostKeys.updatedKeys, "the poller must not pin a refused key")
	assert.Empty(t, hostKeys.cleared)
	assert.Equal(t, device.ErrHostKeyMismatch, state.lastErrorKind)
	assert.Equal(t, oldPin, state.refusedPin)
	assert.True(t, state.backoffUntil.After(time.Now()), "a refused host key must back off")
	select {
	case <-srv.authTries:
		t.Fatal("credentials were offered to a host key that was refused")
	default:
	}

	// Still the refused pin: the next tick is inside the backoff and does not dial.
	same := bs.refreshDevice(ctx, dev, state)
	bs.executeBackupTick(ctx, same, state)
	assert.Len(t, hostKeys.mismatches, 1)

	// The operator accepts the key that was shown: the row pins it.
	accepted := srv.fingerprint
	getter.dev.SSHHostKeyFingerprint = &accepted
	bs.devices = getter
	fresh := bs.refreshDevice(ctx, dev, state)
	require.True(t, state.backoffUntil.IsZero(), "an accepted key must end the backoff")

	bs.executeBackupTick(ctx, fresh, state)
	select {
	case <-srv.authTries:
	case <-time.After(5 * time.Second):
		t.Fatal("the accepted host key was not connected to")
	}
	// The test server runs no commands, so the tick still fails, but no
	// longer on the host key, and no new mismatch is recorded.
	assert.NotEqual(t, device.ErrHostKeyMismatch, state.lastErrorKind)
	assert.Len(t, hostKeys.mismatches, 1)
}
