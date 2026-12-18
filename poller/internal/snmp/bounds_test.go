package snmp

import (
	"math"
	"testing"

	"github.com/gosnmp/gosnmp"
	"github.com/staack/the-other-dude/poller/internal/store"
	"github.com/staack/the-other-dude/poller/internal/vault"
)

func TestNumericBounds(t *testing.T) {
	for _, port := range []int{-1, 0, 65536} {
		if _, err := BuildSNMPClient(store.Device{SNMPPort: port}, &vault.SNMPCredential{Version: "v2c"}, DefaultSNMPConfig()); err == nil {
			t.Fatalf("accepted port %d", port)
		}
	}
	for _, value := range []any{-1, uint64(math.MaxUint32) + 1} {
		if _, width := pduToUint64(gosnmp.SnmpPDU{Type: gosnmp.Counter32, Value: value}); width != 0 {
			t.Fatal("invalid counter accepted")
		}
	}
	pdu := gosnmp.SnmpPDU{Type: gosnmp.Counter64, Value: uint64(math.MaxUint64)}
	if pduToInt(pdu) != 0 || pduToInt64(pdu) != 0 {
		t.Fatal("overflow in signed conversion")
	}
	if value, width := pduToUint64(pdu); value != math.MaxUint64 || width != 64 {
		t.Fatal("valid Counter64 discarded")
	}
}
