package device

import (
	"context"
	"log/slog"
)

// HostKeyStore is where the SSH host key pin of a device lives. Every SSH
// connection the poller opens to a device (config backup, the SSH relay,
// certificate deployment) reports the outcome of its host key check here, so
// the three paths cannot drift apart. *store.DeviceStore satisfies it.
type HostKeyStore interface {
	// UpdateSSHHostKey pins fingerprint if the device has no pin yet, and
	// fails if a different one is pinned.
	UpdateSSHHostKey(ctx context.Context, deviceID string, fingerprint string) error
	// RecordSSHHostKeyMismatch stores the key a device presented instead of
	// the pinned one, for an operator to compare and accept.
	RecordSSHHostKeyMismatch(ctx context.Context, deviceID, pinned, observed string) error
	// ClearSSHHostKeyMismatch forgets a recorded mismatch once the device
	// has presented the pinned key again.
	ClearSSHHostKeyMismatch(ctx context.Context, deviceID, pinned string) error
}

// SettleHostKey records what a host key check found, after the connection
// attempt it belongs to.
//
//   - Refused (connErr is a host key mismatch): the presented fingerprint is
//     stored next to the pin. Nothing was sent to that key. Returns nil; the
//     caller already has connErr.
//   - Connected without a pin: the key is pinned. An error here means the
//     connection must not be used: either another connection pinned a
//     different key in the meantime, or the pin could not be stored and the
//     next connection would trust whatever it sees again.
//   - Connected on the pinned key: a mismatch recorded earlier is cleared.
//
// A failure to record or clear a mismatch is logged and not returned: it
// changes what the operator is shown, not what the poller trusts.
func SettleHostKey(ctx context.Context, hs HostKeyStore, deviceID, knownFingerprint, observedFingerprint string, connErr error) error {
	if connErr != nil {
		pinned, observed, ok := HostKeyMismatchOf(connErr)
		if !ok {
			return nil
		}
		slog.Warn("SSH host key changed; connection refused before authentication",
			"device_id", deviceID, "pinned", pinned, "observed", observed)
		if err := hs.RecordSSHHostKeyMismatch(ctx, deviceID, pinned, observed); err != nil {
			slog.Warn("could not record the refused SSH host key", "device_id", deviceID, "error", err)
		}
		return nil
	}
	if knownFingerprint == "" {
		if observedFingerprint == "" {
			return nil
		}
		if err := hs.UpdateSSHHostKey(ctx, deviceID, observedFingerprint); err != nil {
			return err
		}
		slog.Info("stored TOFU SSH host key", "device_id", deviceID, "fingerprint", observedFingerprint)
		return nil
	}
	if err := hs.ClearSSHHostKeyMismatch(ctx, deviceID, knownFingerprint); err != nil {
		slog.Debug("could not clear the recorded SSH host key mismatch", "device_id", deviceID, "error", err)
	}
	return nil
}
