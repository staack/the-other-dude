package device

import (
	"bytes"
	"context"
	"crypto/sha256"
	"encoding/base64"
	"errors"
	"fmt"
	"net"
	"strings"
	"sync"
	"time"

	"golang.org/x/crypto/ssh"
)

// SSHErrorKind classifies SSH connection and command errors.
type SSHErrorKind string

const (
	// ErrAuthFailed indicates the SSH credentials were rejected.
	ErrAuthFailed SSHErrorKind = "auth_failed"
	// ErrHostKeyMismatch indicates a TOFU host key verification failure.
	ErrHostKeyMismatch SSHErrorKind = "host_key_mismatch"
	// ErrTimeout indicates the connection or command timed out.
	ErrTimeout SSHErrorKind = "timeout"
	// ErrTruncatedOutput indicates the command timed out mid-stream, producing partial output.
	ErrTruncatedOutput SSHErrorKind = "truncated_output"
	// ErrOutputTooLarge indicates the device sent more output than the poller keeps.
	ErrOutputTooLarge SSHErrorKind = "output_too_large"
	// ErrConnectionRefused indicates the remote host refused the TCP connection.
	ErrConnectionRefused SSHErrorKind = "connection_refused"
	// ErrUnknown indicates an unclassified error.
	ErrUnknown SSHErrorKind = "unknown"
)

// SSHError wraps an SSH-related error with a classification kind.
type SSHError struct {
	Kind    SSHErrorKind
	Err     error
	Message string
	// Set by the host key check on ErrHostKeyMismatch: the pinned fingerprint
	// and the one the device presented instead. The presented one is what an
	// operator compares and accepts, so it has to survive the refusal.
	PinnedFingerprint   string
	ObservedFingerprint string
}

// Error implements the error interface.
func (e *SSHError) Error() string {
	if e.Err != nil {
		return fmt.Sprintf("%s: %s", e.Message, e.Err.Error())
	}
	return e.Message
}

// Unwrap returns the underlying error for errors.Is/As support.
func (e *SSHError) Unwrap() error {
	return e.Err
}

// maxCommandOutput bounds what one device can make the poller hold in memory
// for a single SSH command. A complete RouterOS export is far smaller, and the
// snapshot event that carries it is limited by the broker's message size.
const maxCommandOutput = 16 << 20

var errOutputLimit = errors.New("output limit reached")

// outputLimit is shared by a command's stdout and stderr buffers.
type outputLimit struct {
	once sync.Once
	hit  chan struct{}
}

// cappedBuffer keeps at most limit bytes and reports the first overflow.
//
// The buffer is a named field on purpose. Embedding bytes.Buffer would promote
// its ReadFrom method, and io.Copy (which the SSH session uses to fill Stdout
// and Stderr) prefers ReadFrom over Write, bypassing the limit entirely.
type cappedBuffer struct {
	buf   bytes.Buffer
	limit int
	guard *outputLimit
}

func (c *cappedBuffer) Write(p []byte) (int, error) {
	if c.buf.Len()+len(p) > c.limit {
		c.guard.once.Do(func() { close(c.guard.hit) })
		return 0, errOutputLimit
	}
	return c.buf.Write(p)
}

func (c *cappedBuffer) String() string {
	return c.buf.String()
}

// CommandResult holds the output of a remote SSH command execution.
type CommandResult struct {
	Stdout   string
	Stderr   string
	ExitCode int
	Duration time.Duration
}

// RunCommand executes a command on a remote device via SSH with TOFU host key verification.
//
// Parameters:
//   - privateKey: unencrypted PEM private key, or empty string for password-only auth.
//     When present it is offered before the password.
//   - knownFingerprint: empty string for first connect (TOFU accepts any key), or a
//     previously stored "SHA256:base64(...)" fingerprint for verification.
//   - command: the RouterOS CLI command to execute (e.g., "/export")
//
// Returns:
//   - result: command output (stdout, stderr, exit code, duration)
//   - observedFingerprint: the SSH host key fingerprint observed during connection
//   - err: classified SSHError on failure, nil on success
func RunCommand(ctx context.Context, ip string, port int, username, password, privateKey string,
	timeout time.Duration, knownFingerprint string, command string) (*CommandResult, string, error) {

	cb, fpCh := tofuHostKeyCallback(knownFingerprint)

	authMethods, err := SSHAuthMethods(password, privateKey)
	if err != nil {
		return nil, "", &SSHError{
			Kind:    ErrAuthFailed,
			Err:     err,
			Message: fmt.Sprintf("building SSH auth methods for %s", ip),
		}
	}

	config := &ssh.ClientConfig{
		User:            username,
		Auth:            authMethods,
		HostKeyCallback: cb,
		Timeout:         timeout,
	}

	addr := fmt.Sprintf("%s:%d", ip, port)

	// Context-aware dial
	var d net.Dialer
	conn, err := d.DialContext(ctx, "tcp", addr)
	if err != nil {
		return nil, "", &SSHError{
			Kind:    classifySSHError(err),
			Err:     err,
			Message: fmt.Sprintf("TCP dial to %s failed", addr),
		}
	}

	// SSH handshake over the raw connection
	sshConn, chans, reqs, err := ssh.NewClientConn(conn, addr, config)
	if err != nil {
		conn.Close()
		return nil, "", &SSHError{
			Kind:    classifySSHError(err),
			Err:     err,
			Message: fmt.Sprintf("SSH handshake to %s failed", addr),
		}
	}

	client := ssh.NewClient(sshConn, chans, reqs)
	defer client.Close()

	// Read the observed fingerprint (will be available after handshake)
	var observedFP string
	select {
	case fp := <-fpCh:
		observedFP = fp
	default:
		// Channel already drained or callback didn't fire (shouldn't happen)
	}

	session, err := client.NewSession()
	if err != nil {
		return nil, observedFP, &SSHError{
			Kind:    ErrUnknown,
			Err:     err,
			Message: "creating SSH session failed",
		}
	}
	defer session.Close()

	guard := &outputLimit{hit: make(chan struct{})}
	stdout := &cappedBuffer{limit: maxCommandOutput, guard: guard}
	stderr := &cappedBuffer{limit: maxCommandOutput / 16, guard: guard}
	session.Stdout = stdout
	session.Stderr = stderr

	start := time.Now()

	// Run with context cancellation for timeout detection
	done := make(chan error, 1)
	go func() {
		done <- session.Run(command)
	}()

	var runErr error
	select {
	case <-ctx.Done():
		// Context cancelled/timed out mid-execution
		session.Close()
		return &CommandResult{
				Stdout:   stdout.String(),
				Stderr:   stderr.String(),
				ExitCode: -1,
				Duration: time.Since(start),
			}, observedFP, &SSHError{
				Kind:    ErrTruncatedOutput,
				Err:     ctx.Err(),
				Message: "command timed out mid-execution, output may be truncated",
			}
	case <-guard.hit:
		// Stop reading now. Waiting for the command to end would leave the
		// device in control of how long the connection stays open.
		_ = session.Close()
		return nil, observedFP, &SSHError{
			Kind:    ErrOutputTooLarge,
			Err:     errOutputLimit,
			Message: fmt.Sprintf("command output from %s exceeded %d bytes", addr, maxCommandOutput),
		}
	case runErr = <-done:
	}

	duration := time.Since(start)

	result := &CommandResult{
		Stdout:   stdout.String(),
		Stderr:   stderr.String(),
		ExitCode: 0,
		Duration: duration,
	}

	if runErr != nil {
		// Check for exit status errors
		if exitErr, ok := runErr.(*ssh.ExitError); ok {
			result.ExitCode = exitErr.ExitStatus()
			return result, observedFP, nil // Non-zero exit is not an SSH error
		}
		return result, observedFP, &SSHError{
			Kind:    classifySSHError(runErr),
			Err:     runErr,
			Message: "SSH command execution failed",
		}
	}

	return result, observedFP, nil
}

// TOFUHostKeyCallback exposes the Trust-On-First-Use host key policy to SSH
// callers in other packages (the SSH relay), so there is exactly one host key
// verification implementation in the poller.
func TOFUHostKeyCallback(knownFingerprint string) (ssh.HostKeyCallback, chan string) {
	return tofuHostKeyCallback(knownFingerprint)
}

// tofuHostKeyCallback returns an SSH host key callback implementing Trust-On-First-Use.
//
// If knownFingerprint is empty, any key is accepted and its fingerprint is sent on the channel.
// If knownFingerprint matches the presented key, the connection is accepted.
// If knownFingerprint does not match, the connection is rejected with ErrHostKeyMismatch.
func tofuHostKeyCallback(knownFingerprint string) (ssh.HostKeyCallback, chan string) {
	fpCh := make(chan string, 1)

	// Non-blocking: x/crypto invokes this callback on every key exchange, and
	// handshakeTransport rekeys long-lived connections (the SSH relay holds
	// interactive sessions open). A blocking send would wedge the second rekey
	// once the caller has taken the fingerprint it wanted.
	report := func(fp string) {
		select {
		case fpCh <- fp:
		default:
		}
	}

	cb := func(hostname string, remote net.Addr, key ssh.PublicKey) error {
		fp := computeFingerprint(key)

		if knownFingerprint == "" {
			// First connect: accept and report fingerprint
			report(fp)
			return nil
		}

		report(fp)

		if fp != knownFingerprint {
			return &SSHError{
				Kind:                ErrHostKeyMismatch,
				Err:                 fmt.Errorf("expected %s, got %s", knownFingerprint, fp),
				Message:             fmt.Sprintf("host key mismatch for %s", hostname),
				PinnedFingerprint:   knownFingerprint,
				ObservedFingerprint: fp,
			}
		}

		return nil
	}

	return cb, fpCh
}

// HostKeyMismatchOf reports whether err is a refused host key, and if so which
// fingerprint was pinned and which one the device presented. It looks through
// the wrapping the SSH library and RunCommand add around the callback's error.
func HostKeyMismatchOf(err error) (pinned, observed string, ok bool) {
	for err != nil {
		if e, isSSH := err.(*SSHError); isSSH && e.Kind == ErrHostKeyMismatch && e.ObservedFingerprint != "" {
			return e.PinnedFingerprint, e.ObservedFingerprint, true
		}
		err = errors.Unwrap(err)
	}
	return "", "", false
}

// computeFingerprint computes the SSH host key fingerprint in the same format as ssh-keygen:
// "SHA256:" followed by the base64-encoded (no padding) SHA256 hash of the public key bytes.
func computeFingerprint(key ssh.PublicKey) string {
	h := sha256.Sum256(key.Marshal())
	return "SHA256:" + base64.RawStdEncoding.EncodeToString(h[:])
}

// classifySSHError inspects an error and returns the appropriate SSHErrorKind.
func classifySSHError(err error) SSHErrorKind {
	if err == nil {
		return ErrUnknown
	}

	errStr := err.Error()

	// Check for timeout (net.Error interface)
	var netErr net.Error
	if ok := errorAs(err, &netErr); ok && netErr.Timeout() {
		return ErrTimeout
	}

	if strings.Contains(errStr, "i/o timeout") {
		return ErrTimeout
	}

	if strings.Contains(errStr, "unable to authenticate") ||
		strings.Contains(errStr, "no supported methods remain") {
		return ErrAuthFailed
	}

	if strings.Contains(errStr, "host key") {
		return ErrHostKeyMismatch
	}

	if strings.Contains(errStr, "connection refused") {
		return ErrConnectionRefused
	}

	return ErrUnknown
}

// errorAs is a helper that wraps errors.As for interface targets.
func errorAs[T any](err error, target *T) bool {
	for err != nil {
		if t, ok := err.(T); ok {
			*target = t
			return true
		}
		if u, ok := err.(interface{ Unwrap() error }); ok {
			err = u.Unwrap()
		} else {
			return false
		}
	}
	return false
}
