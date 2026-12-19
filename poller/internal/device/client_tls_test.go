package device

import (
	"crypto/tls"
	"strings"
	"testing"
	"time"
)

func TestRouterTLSModes(t *testing.T) {
	for _, pem := range [][]byte{nil, []byte("bad PEM")} {
		if buildTLSConfig(pem) != nil {
			t.Fatal("missing CA produced a TLS config")
		}
		_, _, err := ConnectDevice("127.0.0.1", 0, 0, "", "", time.Second, pem, "portal_ca", nil)
		if err == nil || !strings.Contains(err.Error(), "requires a valid CA") {
			t.Fatalf("expected strict CA rejection, got %v", err)
		}
	}
	verified := buildTLSConfig(selfSignedCAPEM(t))
	if verified == nil || verified.RootCAs == nil || verified.InsecureSkipVerify || verified.MinVersion != tls.VersionTLS12 {
		t.Fatal("invalid verified TLS policy")
	}
	_, _, err := ConnectDevice("127.0.0.1", 0, 0, "", "", time.Second, nil, "unknown", nil)
	if err == nil || !strings.Contains(err.Error(), "unsupported RouterOS TLS mode") {
		t.Fatalf("unknown TLS mode must fail before dialing: %v", err)
	}
}
