// Package device handles RouterOS device connections and queries.
package device

import (
	"crypto/tls"
	"crypto/x509"
	"fmt"
	"log/slog"
	"time"

	routeros "github.com/go-routeros/routeros/v3"
)

// buildTLSConfig returns nil when a verified connection cannot be configured.
// Only auto and explicit insecure mode may opt out of identity verification.
func buildTLSConfig(caCertPEM []byte) *tls.Config {
	pool := x509.NewCertPool()
	if !pool.AppendCertsFromPEM(caCertPEM) {
		return nil
	}
	return &tls.Config{RootCAs: pool, MinVersion: tls.VersionTLS12}
}

func unverifiedTLSConfig() *tls.Config {
	return &tls.Config{
		MinVersion:         tls.VersionTLS12,
		InsecureSkipVerify: true, //nolint:gosec // Explicit insecure mode or documented auto fallback.
	}
}

// ConnectDevice establishes a connection to a RouterOS device.
//
// Connection strategy is governed by tlsMode:
//
//   - "auto" (default): Try CA-verified TLS (if caCertPEM provided) ->
//     InsecureSkipVerify -> STOP. No plain-text fallback.
//   - "portal_ca": Try CA-verified TLS only (strict).
//   - "insecure": Skip directly to InsecureSkipVerify TLS (no CA check).
//   - "plain": Explicit opt-in for plain-text API connection.
//
// Callers must call CloseDevice when done.
func ConnectDevice(ip string, sslPort, plainPort int, username, password string, timeout time.Duration, caCertPEM []byte, tlsMode string) (*routeros.Client, error) {
	sslAddr := fmt.Sprintf("%s:%d", ip, sslPort)

	switch tlsMode {
	case "plain":
		// Explicit opt-in: plain-text connection only
		plainAddr := fmt.Sprintf("%s:%d", ip, plainPort)
		slog.Debug("connecting to RouterOS device (plain — explicit opt-in)", "address", plainAddr)
		client, err := routeros.DialTimeout(plainAddr, username, password, timeout)
		if err != nil {
			return nil, fmt.Errorf("plain-text connection to %s failed: %w", plainAddr, err)
		}
		slog.Debug("connected to RouterOS device (plain — explicit opt-in)", "address", plainAddr)
		return client, nil

	case "insecure":
		// Skip CA verification, go straight to InsecureSkipVerify
		insecureTLS := unverifiedTLSConfig()
		slog.Debug("connecting to RouterOS device (insecure TLS)", "address", sslAddr)
		client, err := routeros.DialTLSTimeout(sslAddr, username, password, insecureTLS, timeout)
		if err != nil {
			return nil, fmt.Errorf("insecure TLS connection to %s failed: %w", sslAddr, err)
		}
		slog.Debug("connected with insecure TLS", "address", sslAddr)
		return client, nil

	case "portal_ca":
		// Strict CA-verified TLS only
		verifiedTLS := buildTLSConfig(caCertPEM)
		if verifiedTLS == nil {
			return nil, fmt.Errorf("portal_ca mode requires a valid CA cert but none available for %s", sslAddr)
		}
		slog.Debug("connecting to RouterOS device (CA-verified TLS)", "address", sslAddr)
		client, err := routeros.DialTLSTimeout(sslAddr, username, password, verifiedTLS, timeout)
		if err != nil {
			return nil, fmt.Errorf("CA-verified TLS connection to %s failed: %w", sslAddr, err)
		}
		slog.Debug("connected with CA-verified TLS", "address", sslAddr)
		return client, nil

	default:
		// "auto" mode: CA-verified -> InsecureSkipVerify -> STOP (no plain-text)

		// Tier 1: CA-verified TLS (if CA cert available)
		if len(caCertPEM) > 0 {
			verifiedTLS := buildTLSConfig(caCertPEM)
			if verifiedTLS == nil {
				slog.Warn("invalid CA certificate in auto mode, trying unverified TLS", "address", sslAddr)
			} else {
				slog.Debug("connecting to RouterOS device (CA-verified TLS)", "address", sslAddr)
				client, err := routeros.DialTLSTimeout(sslAddr, username, password, verifiedTLS, timeout)
				if err == nil {
					slog.Debug("connected with CA-verified TLS", "address", sslAddr)
					return client, nil
				}
				slog.Debug("CA-verified TLS failed, trying insecure TLS", "address", sslAddr, "error", err)
			}
		}

		// Tier 2: InsecureSkipVerify TLS (fallback)
		insecureTLS := unverifiedTLSConfig()
		slog.Debug("connecting to RouterOS device (insecure TLS)", "address", sslAddr)
		client, err := routeros.DialTLSTimeout(sslAddr, username, password, insecureTLS, timeout)
		if err != nil {
			// NO plain-text fallback in auto mode — this is the key security change
			return nil, fmt.Errorf("TLS connection to %s failed (auto mode — no plain-text fallback): %w", sslAddr, err)
		}
		slog.Debug("connected with insecure TLS", "address", sslAddr)
		return client, nil
	}
}

// CloseDevice closes a RouterOS client connection. Safe to call on a nil client.
func CloseDevice(c *routeros.Client) {
	if c == nil {
		return
	}
	c.Close()
}
