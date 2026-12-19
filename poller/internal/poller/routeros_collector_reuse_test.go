package poller

import "testing"

func TestRouterOSCollectorReuseIsOffByDefault(t *testing.T) {
	c := NewRouterOSCollector(nil, 0, 0)
	if c.sessions != nil {
		t.Fatal("a new collector must not keep connections unless reuse is enabled")
	}
	// Forget must be safe with no keeper.
	c.Forget("device-1")
}

func TestSchedulerEnablesRouterOSConnectionReuse(t *testing.T) {
	s := NewScheduler(nil, nil, nil, nil, 0, 0, 0, 0, 0, 0, 0)
	c := s.collectors["routeros"].(*RouterOSCollector)
	if c.sessions != nil {
		t.Fatal("reuse must be off until enabled")
	}
	s.EnableRouterOSConnectionReuse()
	if c.sessions == nil {
		t.Fatal("EnableRouterOSConnectionReuse did not enable reuse")
	}
}

func TestNilSessionKeeperKeepsNothing(t *testing.T) {
	var k *sessionKeeper
	if got := k.take("device-1", "key"); got != nil {
		t.Fatal("a nil keeper returned a connection")
	}
}
