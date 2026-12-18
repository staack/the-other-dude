// Observe only public WireGuard fields. Keep learned addresses off the API mount.
package main

import (
	"encoding/json"
	"errors"
	"fmt"
	"maps"
	"net/netip"
	"os"
	"os/exec"
	"path/filepath"
	"strconv"
	"strings"
	"time"
)

type peer struct {
	Key         string `json:"public_key"`
	Handshake   int64  `json:"last_handshake"`
	Started     int64  `json:"started_at"`
	Observed    int64  `json:"observed_at"`
	Retries     int    `json:"retries"`
	Attempts    int    `json:"attempts"`
	LastAttempt int64  `json:"last_attempt"`
}
type hint struct {
	Address string
	Seen    int64
}

const cache = "/var/lib/tod-wg/endpoints.json"

func load(path string, v any) {
	b, err := os.ReadFile(path)
	if err == nil {
		_ = json.Unmarshal(b, v)
	}
}

func save(path string, v any, mode os.FileMode) error {
	b, err := json.Marshal(v)
	if err != nil {
		return err
	}
	f, err := os.CreateTemp(filepath.Dir(path), ".wg-*")
	if err != nil {
		return err
	}
	defer os.Remove(f.Name())
	if _, err = f.Write(b); err == nil {
		err = f.Chmod(mode)
	}
	if closeErr := f.Close(); err == nil {
		err = closeErr
	}
	if err != nil {
		return err
	}
	return os.Rename(f.Name(), path)
}

func show(field string) (map[string]string, error) {
	out, err := exec.Command("wg", "show", "wg0", field).Output()
	if err != nil {
		return nil, err
	}
	m := map[string]string{}
	for _, line := range strings.Split(string(out), "\n") {
		if cols := strings.Fields(line); len(cols) == 2 {
			m[cols[0]] = cols[1]
		}
	}
	return m, nil
}

func usable(s string) bool {
	a, err := netip.ParseAddrPort(s)
	return err == nil && a.Port() != 0 && a.Addr().IsGlobalUnicast() && a.Addr().Zone() == ""
}

func (p peer) retry(addr string, h hint, keep string) (string, bool) {
	now := p.Observed
	if keep != "off" && keep != "0" || p.Retries >= 3 || now-p.LastAttempt < 30 {
		return "", false
	}
	if p.Handshake != 0 && now-p.Handshake < 180 {
		return "", false
	}
	if addr == "(none)" {
		if now-h.Seen < 0 || now-h.Seen > 900 || !usable(h.Address) {
			return "", false
		}
		return h.Address, true
	}
	// Never replace a live endpoint, even when it differs from the cached address.
	return "", usable(addr)
}

func kick(key, addr string) error {
	args := []string{"set", "wg0", "peer", key}
	if addr != "" {
		args = append(args, "endpoint", addr)
	}
	// Enabling keepalive sends an authenticated empty packet immediately.
	// Only peers with keepalive off reach here. Restore that policy straight away.
	if err := exec.Command("wg", append(args, "persistent-keepalive", "25")...).Run(); err != nil {
		return err
	}
	return exec.Command("wg", "set", "wg0", "peer", key, "persistent-keepalive", "off").Run()
}

func run(start int64) error {
	times, e := show("latest-handshakes")
	if e != nil {
		return e
	}
	endpoints, e := show("endpoints")
	if e != nil {
		return e
	}
	keep, e := show("persistent-keepalive")
	if e != nil {
		return e
	}
	now := time.Now().Unix()
	var old []peer
	load("/run/tod-peer-state.json", &old)
	prev := map[string]peer{}
	for _, p := range old {
		if p.Started == start {
			prev[p.Key] = p
		}
	}
	var saved map[string]hint
	load(cache, &saved)
	next := map[string]hint{}
	result := []peer{}
	for key, ts := range times {
		stamp, err := strconv.ParseInt(ts, 10, 64)
		if err != nil {
			return err
		}
		p := prev[key]
		if stamp > p.Handshake && now-stamp < 180 {
			p.Retries = 0
		}
		p.Key, p.Handshake, p.Started, p.Observed = key, stamp, start, now
		addr := endpoints[key]
		h := saved[key]
		if stamp > 0 && stamp <= now && usable(addr) {
			h = hint{addr, stamp}
		}
		if h.Seen > 0 && h.Seen <= now && now-h.Seen <= 900 {
			next[key] = h
		}
		if target, ok := p.retry(addr, h, keep[key]); ok {
			p.Retries++
			p.Attempts++
			p.LastAttempt = now
			if kick(key, target) != nil {
				fmt.Fprintln(os.Stderr, "WireGuard recovery request failed")
			}
		}
		result = append(result, p)
	}
	if !maps.Equal(saved, next) && save(cache, next, 0600) != nil {
		fmt.Fprintln(os.Stderr, "WireGuard endpoint cache unavailable")
	}
	return errors.Join(save("/run/tod-peer-state.json", result, 0600), save("/config/wg_status.json", result, 0644))
}

func main() {
	start, err := strconv.ParseInt(os.Getenv("TOD_WG_STARTED"), 10, 64)
	if err != nil || run(start) != nil {
		fmt.Fprintln(os.Stderr, "WireGuard status update failed")
		os.Exit(1)
	}
}
