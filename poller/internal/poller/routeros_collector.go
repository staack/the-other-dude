package poller

import (
	"context"
	"time"

	"github.com/staack/the-other-dude/poller/internal/bus"
	"github.com/staack/the-other-dude/poller/internal/store"
	"github.com/staack/the-other-dude/poller/internal/vault"
)

// RouterOSCollector implements Collector for MikroTik RouterOS devices.
// It wraps the existing PollDevice logic, preserving identical behavior.
// RouterOSCollector holds no locker: the scheduler owns per-device locking for
// every collector type, which is what cec645a set out to do.
type RouterOSCollector struct {
	credentialCache *vault.CredentialCache
	connTimeout     time.Duration
	cmdTimeout      time.Duration
	sessions        *sessionKeeper
}

// NewRouterOSCollector creates a RouterOSCollector with the given dependencies.
func NewRouterOSCollector(
	credentialCache *vault.CredentialCache,
	connTimeout time.Duration,
	cmdTimeout time.Duration,
) *RouterOSCollector {
	return &RouterOSCollector{
		credentialCache: credentialCache,
		connTimeout:     connTimeout,
		cmdTimeout:      cmdTimeout,
	}
}

// EnableConnectionReuse makes the collector keep the API connection of a
// successful poll for the next one (TOD-PERF-014). Without it, every poll
// dials, logs in and closes as before. Call it before polling starts.
func (c *RouterOSCollector) EnableConnectionReuse() {
	c.sessions = newSessionKeeper()
}

// Collect performs one RouterOS poll cycle. With connection reuse enabled, the
// API connection of a successful poll is kept for the next one; all other
// logic remains in worker.go.
func (c *RouterOSCollector) Collect(ctx context.Context, dev store.Device, pub *bus.Publisher) error {
	return pollDevice(ctx, dev, pub, c.credentialCache, c.connTimeout, c.cmdTimeout, c.sessions)
}

// Forget closes the connection kept for a device. The scheduler calls it when
// the device is removed or when another replica holds its poll lock.
func (c *RouterOSCollector) Forget(deviceID string) {
	c.sessions.forget(deviceID)
}

// Compile-time interface assertion.
var _ Collector = (*RouterOSCollector)(nil)
