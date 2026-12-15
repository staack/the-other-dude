package snmp

import (
	"strconv"
	"testing"

	"github.com/gosnmp/gosnmp"
	"github.com/stretchr/testify/assert"

	"github.com/staack/the-other-dude/poller/internal/device"
)

func TestMapInterfaceMetrics(t *testing.T) {
	// A partial ifXTable row overrides only the fields it contains.
	tables := map[string]map[string]map[string]gosnmp.SnmpPDU{
		"ifTable": {
			"1": {"ifDescr": {Value: "old"}, "ifOperStatus": {Value: 1}, "ifInOctets": {Value: uint32(7)}, "ifOutOctets": {Value: uint32(8)}},
			"2": {"ifDescr": {Value: "base"}, "ifOperStatus": {Value: 2}},
			"3": {"ifDescr": {Value: "partial"}},
			"4": {"ifOperStatus": {Value: 1}}, // no name
		},
		"ifXTable": {
			"1": {"ifName": {Type: gosnmp.OctetString, Value: []byte("new")}, "ifHCInOctets": {Value: uint64(1 << 33)}},
			"3": {"ifHCOutOctets": {Value: uint64(15)}},
			"5": {"ifName": {Value: "extended"}},
		},
	}
	assert.ElementsMatch(t, []device.InterfaceStats{
		{Name: "new", Running: true, RxBytes: 1 << 33, TxBytes: 8, Type: "ether"},
		{Name: "base", Type: "ether"},
		{Name: "partial", TxBytes: 15, Type: "ether"},
		{Name: "extended", Type: "ether"},
	}, mapInterfaceMetrics(tables))
	assert.Equal(t, []device.InterfaceStats{}, mapInterfaceMetrics(nil))
}

func BenchmarkMapInterfaceMetrics(b *testing.B) {
	tables := map[string]map[string]map[string]gosnmp.SnmpPDU{"ifTable": {}, "ifXTable": {}}
	for i := range 256 {
		idx := strconv.Itoa(i)
		tables["ifTable"][idx] = map[string]gosnmp.SnmpPDU{
			"ifDescr":      {Type: gosnmp.OctetString, Value: []byte("interface " + idx)},
			"ifOperStatus": {Value: 1},
			"ifInOctets":   {Value: uint32(i)},
			"ifOutOctets":  {Value: uint32(i)},
		}
		tables["ifXTable"][idx] = map[string]gosnmp.SnmpPDU{
			"ifName":        {Type: gosnmp.OctetString, Value: []byte("eth" + idx)},
			"ifHCInOctets":  {Value: uint64(i)},
			"ifHCOutOctets": {Value: uint64(i)},
		}
	}
	b.ReportAllocs()
	for b.Loop() {
		mapInterfaceMetrics(tables)
	}
}
