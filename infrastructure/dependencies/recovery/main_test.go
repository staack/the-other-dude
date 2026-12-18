package main

import "testing"

func TestRetry(t *testing.T) {
	const endpoint = "192.0.2.4:13231"
	saved := hint{endpoint, 990}
	p := peer{Observed: 1000}
	if dst, ok := p.retry("(none)", saved, "off"); !ok || dst != endpoint {
		t.Fatal("recent hint ignored")
	}
	if dst, ok := p.retry("192.0.2.5:1987", saved, "off"); !ok || dst != "" {
		t.Fatal("overrode a roaming peer")
	}
	for _, bad := range []hint{{endpoint, 99}, {endpoint, 1001}, {"example.net:443", 990}, {"127.0.0.1:1000", 990}, {"", 0}} {
		if _, ok := p.retry("(none)", bad, "off"); ok {
			t.Fatal("unsafe hint", bad)
		}
	}
	if _, ok := p.retry("(none)", saved, "25"); ok {
		t.Fatal("custom keepalive")
	}
	p.Handshake = 900
	if _, ok := p.retry(endpoint, saved, "off"); ok {
		t.Fatal("healthy peer")
	}
	p.Handshake = 800
	if _, ok := p.retry(endpoint, saved, "off"); !ok {
		t.Fatal("stale peer")
	}
	p.LastAttempt = 980
	if _, ok := p.retry(endpoint, saved, "off"); ok {
		t.Fatal("cooldown")
	}
	p.LastAttempt = 940
	p.Retries = 3
	if _, ok := p.retry(endpoint, saved, "off"); ok {
		t.Fatal("retry cap")
	}
}
