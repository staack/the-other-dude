package snmp

import (
	"encoding/json"
	"fmt"
	"github.com/nats-io/nats.go"
	"github.com/staack/the-other-dude/poller/internal/bus"
	"github.com/staack/the-other-dude/poller/internal/store"
	"github.com/staack/the-other-dude/poller/internal/vault"
	"os"
	"testing"
	"time"
)

// Opt-in only. Use a private disposable NATS server and four pre-authorized aliases.
func TestWireGuardLab(t *testing.T) {
	if os.Getenv("TOD_TEST_WG_LAB") != "1" {
		t.Skip("requires an isolated lab")
	}
	var community string
	if _, err := fmt.Scanln(&community); err != nil {
		t.Fatal("expected community on stdin")
	}
	nc, err := nats.Connect(os.Getenv("TOD_TEST_NATS"))
	if err != nil {
		t.Fatal(err)
	}
	defer nc.Close()
	responder := bus.NewDiscoveryResponder(nc)
	if err = responder.Start(); err != nil {
		t.Fatal(err)
	}
	defer responder.Stop()
	for i := 0; i < 4; i++ {
		addr := fmt.Sprintf("10.10.91.%d", 254-i)
		body, _ := json.Marshal(bus.DiscoveryRequest{SitePing: true, IPAddress: addr, SNMPPort: 161, SNMPVersion: "v2c", Community: community})
		msg, err := nc.Request("device.discover.snmp", body, 12*time.Second)
		if err != nil {
			t.Fatal(err)
		}
		var result bus.DiscoveryResponse
		if json.Unmarshal(msg.Data, &result) != nil || result.Ping == nil || !*result.Ping || result.Error != "" || result.SysName != fmt.Sprintf("dude-r%d", i+1) || result.SysObjectID == "" {
			t.Fatalf("unexpected discovery at %s", addr)
		}
		g, err := BuildSNMPClient(store.Device{IPAddress: addr, SNMPPort: 161}, &vault.SNMPCredential{Version: "v2c", Community: community}, DefaultSNMPConfig())
		if err != nil {
			t.Fatal(err)
		}
		if err = g.Connect(); err != nil {
			t.Fatal(err)
		}
		response, err := g.Get([]string{"1.3.6.1.2.1.1.3.0", "1.3.6.1.2.1.1.5.0"})
		g.Conn.Close()
		if err != nil || len(response.Variables) != 2 || response.Variables[0].Value == nil || string(response.Variables[1].Value.([]byte)) != result.SysName {
			t.Fatalf("poll failed at %s", addr)
		}
		t.Log(addr, result.SysName, "uptime", response.Variables[0].Value)
	}
}
