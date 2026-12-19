package device

import (
	"crypto/ed25519"
	"crypto/rand"
	"errors"
	"fmt"
	"io"
	"net"
	"strings"
	"testing"
	"time"

	"github.com/stretchr/testify/assert"
	"github.com/stretchr/testify/require"
	"golang.org/x/crypto/ssh"
)

func TestClassifySSHError_AuthFailed(t *testing.T) {
	err := fmt.Errorf("ssh: unable to authenticate")
	kind := classifySSHError(err)
	assert.Equal(t, ErrAuthFailed, kind)
}

func TestClassifySSHError_HostKeyMismatch(t *testing.T) {
	err := fmt.Errorf("ssh: host key mismatch")
	kind := classifySSHError(err)
	assert.Equal(t, ErrHostKeyMismatch, kind)
}

func TestClassifySSHError_Timeout(t *testing.T) {
	err := &net.OpError{
		Op:  "dial",
		Err: &timeoutError{},
	}
	kind := classifySSHError(err)
	assert.Equal(t, ErrTimeout, kind)
}

func TestClassifySSHError_ConnectionRefused(t *testing.T) {
	err := fmt.Errorf("dial tcp 10.0.0.1:22: connection refused")
	kind := classifySSHError(err)
	assert.Equal(t, ErrConnectionRefused, kind)
}

func TestClassifySSHError_Unknown(t *testing.T) {
	err := fmt.Errorf("some random error")
	kind := classifySSHError(err)
	assert.Equal(t, ErrUnknown, kind)
}

func TestSSHError_Error(t *testing.T) {
	sshErr := &SSHError{
		Kind:    ErrAuthFailed,
		Err:     fmt.Errorf("underlying"),
		Message: "auth failed for device",
	}
	assert.Contains(t, sshErr.Error(), "auth failed for device")
	assert.Contains(t, sshErr.Error(), "underlying")
}

func TestSSHError_Unwrap(t *testing.T) {
	inner := fmt.Errorf("inner error")
	sshErr := &SSHError{
		Kind: ErrUnknown,
		Err:  inner,
	}
	assert.True(t, errors.Is(sshErr, inner))
}

func TestCommandResult_Fields(t *testing.T) {
	result := &CommandResult{
		Stdout:   "output",
		Stderr:   "err",
		ExitCode: 0,
	}
	require.NotNil(t, result)
	assert.Equal(t, "output", result.Stdout)
	assert.Equal(t, "err", result.Stderr)
	assert.Equal(t, 0, result.ExitCode)
}

func TestTOFUCallback_FirstConnect(t *testing.T) {
	cb, fpCh := tofuHostKeyCallback("")
	// Simulate first connect with any key
	key := generateTestPublicKey(t)
	err := cb("10.0.0.1:22", nil, key)
	assert.NoError(t, err, "first connect should accept any key")

	fp := <-fpCh
	assert.NotEmpty(t, fp, "should return a fingerprint")
	assert.Contains(t, fp, "SHA256:", "fingerprint should have SHA256 prefix")
}

func TestTOFUCallback_MatchingFingerprint(t *testing.T) {
	key := generateTestPublicKey(t)
	fp := computeFingerprint(key)

	cb, _ := tofuHostKeyCallback(fp)
	err := cb("10.0.0.1:22", nil, key)
	assert.NoError(t, err, "matching fingerprint should be accepted")
}

func TestTOFUCallback_MismatchedFingerprint(t *testing.T) {
	key := generateTestPublicKey(t)

	cb, _ := tofuHostKeyCallback("SHA256:AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA=")
	err := cb("10.0.0.1:22", nil, key)
	require.Error(t, err, "mismatched fingerprint should be rejected")

	var sshErr *SSHError
	require.True(t, errors.As(err, &sshErr))
	assert.Equal(t, ErrHostKeyMismatch, sshErr.Kind)
}

// generateTestPublicKey creates an ed25519 public key for testing.
func generateTestPublicKey(t *testing.T) ssh.PublicKey {
	t.Helper()
	_, priv, err := ed25519.GenerateKey(rand.Reader)
	require.NoError(t, err)
	pub, err := ssh.NewPublicKey(priv.Public())
	require.NoError(t, err)
	return pub
}

// timeoutError implements net.Error with Timeout() returning true.
type timeoutError struct{}

func (e *timeoutError) Error() string   { return "i/o timeout" }
func (e *timeoutError) Timeout() bool   { return true }
func (e *timeoutError) Temporary() bool { return false }

// x/crypto invokes HostKeyCallback on every key exchange, not just the first:
// handshakeTransport.enterKeyExchange runs for rekeys too. A long-lived relay
// session that rekeys must not wedge on a full fingerprint channel.
func TestTOFUCallback_DoesNotBlockOnRekey(t *testing.T) {
	key := generateTestPublicKey(t)
	fp := computeFingerprint(key)
	cb, _ := tofuHostKeyCallback(fp) // note: nobody drains the channel

	done := make(chan error, 3)
	go func() {
		for i := 0; i < 3; i++ {
			done <- cb("10.0.0.1:22", nil, key)
		}
	}()

	for i := 0; i < 3; i++ {
		select {
		case err := <-done:
			assert.NoError(t, err, "key exchange %d should be accepted", i+1)
		case <-time.After(3 * time.Second):
			t.Fatalf("host key callback blocked on key exchange %d — a rekey would hang the session", i+1)
		}
	}
}

// io.Copy is how the SSH session fills Stdout and Stderr. It uses the
// destination's ReadFrom when there is one, so the cap must hold on that path
// and not only for direct Write calls.
func TestCappedBuffer_LimitHoldsUnderIOCopy(t *testing.T) {
	guard := &outputLimit{hit: make(chan struct{})}
	buf := &cappedBuffer{limit: 1024, guard: guard}

	// LimitReader has no WriteTo, so io.Copy must go through the destination.
	src := io.LimitReader(strings.NewReader(strings.Repeat("/", 1<<20)), 1<<20)
	_, err := io.Copy(buf, src)

	require.ErrorIs(t, err, errOutputLimit)
	assert.LessOrEqual(t, len(buf.String()), 1024)
	select {
	case <-guard.hit:
	default:
		t.Fatal("overflow was not reported")
	}
}

func TestCappedBuffer_KeepsOutputWithinLimit(t *testing.T) {
	guard := &outputLimit{hit: make(chan struct{})}
	buf := &cappedBuffer{limit: 1024, guard: guard}

	_, err := io.Copy(buf, io.LimitReader(strings.NewReader("/system identity"), 64))

	require.NoError(t, err)
	assert.Equal(t, "/system identity", buf.String())
	select {
	case <-guard.hit:
		t.Fatal("limit reported for output within the cap")
	default:
	}
}
