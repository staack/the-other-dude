// Package device handles RouterOS device connections and queries.
//
// probe.go implements a live connectivity probe that speaks the actual
// protocol -- TCP, then TLS, then a RouterOS API login -- rather than merely
// checking that a port is open.
//
// Why this exists: onboarding validation used to be a bare TCP connect. A
// RouterOS device with `api-ssl` enabled but `certificate=none` offers only
// anonymous-DH cipher suites, which Go's crypto/tls implements none of. The
// port is open, so the old check passed and the device onboarded green -- and
// then every subsequent poll failed forever, because polling goes through
// ConnectDevice, which cannot negotiate that handshake.
//
// The probe therefore runs ConnectDevice itself: the same function the poller
// uses. If the probe succeeds, a poll can succeed, because they are the same
// code path.

package device

import (
	"crypto/rand"
	"encoding/hex"
	"errors"
	"fmt"
	"net"
	"strings"
	"time"

	routeros "github.com/go-routeros/routeros/v3"
)

// ProbeStage identifies how far a probe got before failing.
type ProbeStage string

const (
	// StageTCP -- could not establish a TCP connection to the port at all.
	StageTCP ProbeStage = "tcp"
	// StageTLS -- TCP succeeded but the TLS handshake did not complete.
	StageTLS ProbeStage = "tls"
	// StageLogin -- transport succeeded but the RouterOS API login failed.
	StageLogin ProbeStage = "login"
	// StageQuery -- login succeeded but the identity query failed.
	StageQuery ProbeStage = "query"
	// StageDone -- the full handshake completed.
	StageDone ProbeStage = "done"
)

// ProbeReason is a stable machine-readable failure classification. The backend
// and UI branch on this; Message carries the human-facing text.
type ProbeReason string

const (
	ReasonOK                ProbeReason = "ok"
	ReasonUnreachable       ProbeReason = "unreachable"
	ReasonTimeout           ProbeReason = "timeout"
	ReasonTLSCipherMismatch ProbeReason = "tls_cipher_mismatch"
	ReasonTLSCertUntrusted  ProbeReason = "tls_cert_untrusted"
	ReasonTLSCertChanged    ProbeReason = "tls_cert_changed"
	ReasonTLSOther          ProbeReason = "tls_error"
	ReasonAuthFailed        ProbeReason = "auth_failed"
	ReasonProtocolError     ProbeReason = "protocol_error"
	ReasonUnknown           ProbeReason = "unknown"
)

// ProbeResult is the outcome of a live device probe.
type ProbeResult struct {
	OK      bool        `json:"ok"`
	Stage   ProbeStage  `json:"stage"`
	Reason  ProbeReason `json:"reason"`
	Message string      `json:"message"`
	Detail  string      `json:"detail,omitempty"`

	// TLSMode is the mode the probe was asked to use.
	TLSMode string `json:"tls_mode"`
	// SuggestedTLSMode is an alternative mode whose API answered when the
	// requested one did not.  It is learned without the real credentials, so
	// it means "the device speaks the API in this mode", not "login was
	// verified".  Empty when there is nothing to suggest.
	SuggestedTLSMode string `json:"suggested_tls_mode,omitempty"`

	// TLSFingerprint is the SHA-256 of the public key the device presented
	// (hex), when the connection was identified by a pinned certificate. On a
	// certificate change it is the key that was refused.
	TLSFingerprint string `json:"tls_fingerprint,omitempty"`
	// TLSCertFingerprint is the SHA-256 of that whole certificate, the value
	// RouterOS prints as "fingerprint".
	TLSCertFingerprint string `json:"tls_cert_fingerprint,omitempty"`

	// Identity fields, populated only on success.
	Identity  string `json:"identity,omitempty"`
	Version   string `json:"version,omitempty"`
	BoardName string `json:"board_name,omitempty"`

	ElapsedMS int64 `json:"elapsed_ms"`
}

// ProbeRouterOS performs a staged live probe of a RouterOS device.
//
// The stages are TCP reachability, then the full ConnectDevice path (TLS
// negotiation plus API login), then an identity query. Failure is attributed
// to the stage that failed and classified into a stable ProbeReason.
//
// The device need not exist in the database: all connection parameters are
// passed in, so this serves both onboarding validation and post-onboarding
// connection tests.
func ProbeRouterOS(
	ip string,
	sslPort, plainPort int,
	username, password string,
	timeout time.Duration,
	caCertPEM []byte,
	tlsMode string,
	pins *Pins,
) ProbeResult {
	started := time.Now()
	res := ProbeResult{TLSMode: tlsMode}
	finish := func(r ProbeResult) ProbeResult {
		r.ElapsedMS = time.Since(started).Milliseconds()
		return r
	}

	// Which port this mode will actually use.
	port := sslPort
	portLabel := "RouterOS SSL API"
	if tlsMode == "plain" {
		port = plainPort
		portLabel = "RouterOS API"
	}

	// Stage 1: TCP. Separates "nothing is listening" from "listening but
	// unusable" -- conflating those is what made the old error useless.
	if err := tcpCheck(ip, port, tcpStageTimeout(timeout)); err != nil {
		res.Stage = StageTCP
		res.Reason, res.Message = classifyTCPError(err, ip, port, portLabel)
		res.Detail = err.Error()
		return finish(res)
	}

	// Stage 2 and 3: TLS negotiation and API login, via the exact function the
	// poller uses. Succeeding here is what makes a green device pollable.
	client, trust, err := ConnectDevice(ip, sslPort, plainPort, username, password, timeout, caCertPEM, tlsMode, pins)
	res.TLSFingerprint = trust.Fingerprint
	res.TLSCertFingerprint = trust.CertFingerprint
	if err != nil {
		res.Stage, res.Reason, res.Message = classifyConnectError(err, ip, port, tlsMode)
		res.Detail = err.Error()

		// When TLS is the obstacle, find out whether the documented
		// workaround actually applies before recommending it.
		// Offer the plain-mode hint only for modes that are not pinned to CA
		// verification, and never with the real credentials: a throwaway login
		// is enough to learn that the plain API answers (see plainAPIAnswers).
		if (tlsMode == "auto" || tlsMode == "insecure") &&
			(res.Reason == ReasonTLSCipherMismatch || res.Reason == ReasonTLSOther) {
			if plainPort > 0 && plainAPIAnswers(ip, plainPort, timeout) {
				res.SuggestedTLSMode = "plain"
			}
		}
		return finish(res)
	}
	defer CloseDevice(client)

	// Stage 4: prove the API answers, not just that login was accepted.
	identity, version, board, qerr := queryIdentityTimeout(client, timeout)
	if qerr != nil {
		res.Stage = StageQuery
		res.Reason = ReasonProtocolError
		res.Message = fmt.Sprintf("Logged in to %s but the RouterOS API did not answer a system query: %s", ip, qerr)
		res.Detail = qerr.Error()
		return finish(res)
	}

	res.OK = true
	res.Stage = StageDone
	res.Reason = ReasonOK
	res.Identity = identity
	res.Version = version
	res.BoardName = board
	res.Message = fmt.Sprintf("Connected to %s and completed a RouterOS API login.", ip)
	return finish(res)
}

// maxTCPStageTimeout caps how long the probe waits for a bare TCP connect.
//
// A host that silently drops packets costs this much per probe, and
// bulk adoption probes devices sequentially inside a single HTTP request that
// gunicorn kills at 120s -- which rolls back the entire batch. Keeping the TCP
// stage short bounds that blast radius. TLS and login still get the full
// timeout, because by then the host has already answered.
const maxTCPStageTimeout = 3 * time.Second

// tcpStageTimeout returns the TCP-stage budget: capped, but never larger than
// the caller's overall timeout.
func tcpStageTimeout(overall time.Duration) time.Duration {
	if overall < maxTCPStageTimeout {
		return overall
	}
	return maxTCPStageTimeout
}

// tcpCheck dials the port and immediately closes it.
func tcpCheck(ip string, port int, timeout time.Duration) error {
	addr := net.JoinHostPort(ip, fmt.Sprint(port))
	conn, err := net.DialTimeout("tcp", addr, timeout)
	if err != nil {
		return err
	}
	return conn.Close()
}

// plainAPIAnswers reports whether the plain RouterOS API is listening on
// plainPort.  It is used only to describe an alternative, never as a silent
// fallback: auto mode's refusal to downgrade to plain text is deliberate.
//
// It logs in with throwaway credentials.  The device's auth-failure trap
// proves the port speaks the API, which is all the hint needs, and the
// operator's real username and password never cross the network in clear
// text unless they chose plain mode themselves.  SuggestedTLSMode therefore
// means "the plain API answered", not "plain mode was verified with your
// credentials"; the backend wording reflects that.
func plainAPIAnswers(ip string, plainPort int, timeout time.Duration) bool {
	token := make([]byte, 12)
	if _, err := rand.Read(token); err != nil {
		return false
	}
	throwaway := "tod-probe-" + hex.EncodeToString(token)
	client, _, err := ConnectDevice(ip, 0, plainPort, throwaway, throwaway, timeout, nil, "plain", nil)
	if err == nil {
		// An API that accepts anything still proves the port.
		CloseDevice(client)
		return true
	}
	_, reason, _ := classifyConnectError(err, ip, plainPort, "plain")
	return reason == ReasonAuthFailed
}

func isTimeout(err error) bool {
	var ne net.Error
	return errors.As(err, &ne) && ne.Timeout()
}

// queryIdentityTimeout bounds queryIdentity. A device that completes the login
// and then stops answering must end the probe, not hold it.
func queryIdentityTimeout(client *routeros.Client, timeout time.Duration) (identity, version, board string, err error) {
	type answer struct {
		identity, version, board string
		err                      error
	}
	done := make(chan answer, 1)
	go func() {
		i, v, b, e := queryIdentity(client)
		done <- answer{i, v, b, e}
	}()
	timer := time.NewTimer(timeout)
	defer timer.Stop()
	select {
	case a := <-done:
		return a.identity, a.version, a.board, a.err
	case <-timer.C:
		CloseDevice(client)
		return "", "", "", fmt.Errorf("no answer within %s", timeout)
	}
}

// queryIdentity fetches identity and version to confirm the API is usable.
func queryIdentity(client *routeros.Client) (identity, version, board string, err error) {
	if reply, rerr := client.Run("/system/identity/print"); rerr != nil {
		return "", "", "", rerr
	} else if len(reply.Re) > 0 {
		identity = reply.Re[0].Map["name"]
	}

	if reply, rerr := client.Run("/system/resource/print"); rerr == nil && len(reply.Re) > 0 {
		version = reply.Re[0].Map["version"]
		board = reply.Re[0].Map["board-name"]
	}
	return identity, version, board, nil
}

// classifyTCPError maps a dial failure to a reason and an actionable message.
func classifyTCPError(err error, ip string, port int, portLabel string) (ProbeReason, string) {
	s := strings.ToLower(err.Error())
	switch {
	case strings.Contains(s, "timeout") || strings.Contains(s, "i/o timeout") || strings.Contains(s, "deadline exceeded"):
		return ReasonTimeout, fmt.Sprintf(
			"Timed out connecting to %s:%d (%s). The address may be wrong, or a firewall may be dropping the connection.",
			ip, port, portLabel)
	case strings.Contains(s, "no route to host") || strings.Contains(s, "network is unreachable"):
		return ReasonUnreachable, fmt.Sprintf(
			"No route to %s. Check the address and that this host can reach the device's network.", ip)
	default:
		return ReasonUnreachable, fmt.Sprintf(
			"Nothing is listening on %s:%d (%s). Enable the service on the device, or correct the port.",
			ip, port, portLabel)
	}
}

// classifyConnectError maps a ConnectDevice failure to a stage, a reason, and a
// message that names both the cause and the remedy.
func classifyConnectError(err error, ip string, port int, tlsMode string) (ProbeStage, ProbeReason, string) {
	// A changed pinned certificate is decided by type, before any text
	// matching: its message must never be read as a login or trust failure.
	var changed *CertChangedError
	if errors.As(err, &changed) {
		return StageTLS, ReasonTLSCertChanged, fmt.Sprintf(
			"%s:%d presented a different certificate than the one pinned for this device, so no login was sent. "+
				"If the certificate was replaced on purpose, compare the fingerprint on the router and accept "+
				"the new certificate on the device page.", ip, port)
	}
	if errors.Is(err, ErrPinUnavailable) {
		return StageTLS, ReasonUnknown, fmt.Sprintf(
			"The pinned certificate for %s:%d could not be read, so no login was sent. Retry shortly.", ip, port)
	}

	s := strings.ToLower(err.Error())

	// Anonymous-DH: the defect this probe was written for. RouterOS with
	// api-ssl enabled and certificate=none offers only anonymous suites; Go's
	// crypto/tls implements none of them, so the server rejects the
	// ClientHello with a handshake_failure alert. InsecureSkipVerify cannot
	// help -- the failure is cipher negotiation, not certificate trust.
	isCipherMismatch := strings.Contains(s, "handshake failure") ||
		strings.Contains(s, "no cipher suite") ||
		strings.Contains(s, "unsupported cipher")
	if isCipherMismatch {
		return StageTLS, ReasonTLSCipherMismatch, fmt.Sprintf(
			"TLS handshake failed with %s:%d: no cipher overlap. This device almost certainly has api-ssl "+
				"enabled without a certificate, so it offers only anonymous-DH ciphers, which Go's TLS stack "+
				"cannot negotiate. Install a certificate on the device and set it on /ip/service api-ssl, "+
				"or onboard this device in plain mode.",
			ip, port)
	}

	switch {
	case strings.Contains(s, "x509") || strings.Contains(s, "certificate signed by unknown authority") ||
		strings.Contains(s, "certificate is not trusted") || strings.Contains(s, "certificate has expired") ||
		strings.Contains(s, "certificate is valid for"):
		return StageTLS, ReasonTLSCertUntrusted, fmt.Sprintf(
			"TLS handshake with %s:%d failed certificate verification: %s. "+
				"Check the device certificate, or use a TLS mode that does not require CA verification.",
			ip, port, err)

	case strings.Contains(s, "cannot log in") || strings.Contains(s, "incorrect login") || strings.Contains(s, "invalid user") ||
		strings.Contains(s, "invalid username") || strings.Contains(s, "password") ||
		strings.Contains(s, "not logged in") || strings.Contains(s, "login failed"):
		return StageLogin, ReasonAuthFailed, fmt.Sprintf(
			"Reached %s:%d but the RouterOS API rejected the login. Check the username and password, "+
				"and that the account has API access.", ip, port)

	// Every TLS-mode connect error is wrapped in text that contains "TLS", so
	// the specific causes (timeout, reset) are checked before the generic TLS
	// match or they would all be reported as TLS negotiation failures.
	case isTimeout(err) || strings.Contains(s, "timeout") || strings.Contains(s, "deadline exceeded"):
		return StageTLS, ReasonTimeout, fmt.Sprintf(
			"Connected to %s:%d but the handshake timed out before completing.", ip, port)

	case strings.Contains(s, "eof") || strings.Contains(s, "connection reset") ||
		strings.Contains(s, "broken pipe"):
		return StageTLS, ReasonProtocolError, fmt.Sprintf(
			"%s:%d accepted the connection then closed it without completing a handshake. "+
				"This port may not be the RouterOS API, or the service may be restricted by an "+
				"address list on the device.", ip, port)

	case strings.Contains(s, "tls") || strings.Contains(s, "protocol version") ||
		strings.Contains(s, "record header") || strings.Contains(s, "first record does not look like"):
		return StageTLS, ReasonTLSOther, fmt.Sprintf(
			"TLS negotiation with %s:%d failed: %s. If this device does not have api-ssl configured with a "+
				"certificate, try plain mode.", ip, port, err)

	default:
		return StageLogin, ReasonUnknown, fmt.Sprintf(
			"Could not complete a RouterOS API handshake with %s:%d (tls_mode=%s): %s", ip, port, tlsMode, err)
	}
}
