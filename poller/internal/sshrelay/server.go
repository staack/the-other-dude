package sshrelay

import (
	"context"
	"encoding/json"
	"fmt"
	"log/slog"
	"net"
	"net/http"
	"strconv"
	"strings"
	"sync"
	"time"

	"github.com/google/uuid"
	"github.com/redis/go-redis/v9"
	"github.com/staack/the-other-dude/poller/internal/bus"
	"github.com/staack/the-other-dude/poller/internal/device"
	"github.com/staack/the-other-dude/poller/internal/store"
	"github.com/staack/the-other-dude/poller/internal/vault"
	"golang.org/x/crypto/ssh"
	"nhooyr.io/websocket"
)

// TokenPayload is the JSON structure stored in Redis for a single-use SSH session token.
type TokenPayload struct {
	DeviceID  string `json:"device_id"`
	TenantID  string `json:"tenant_id"`
	UserID    string `json:"user_id"`
	SourceIP  string `json:"source_ip"`
	Cols      int    `json:"cols"`
	Rows      int    `json:"rows"`
	CreatedAt int64  `json:"created_at"`
}

// Server is the SSH relay WebSocket server. It validates single-use Redis tokens,
// dials SSH to the target device, and bridges WebSocket ↔ SSH PTY.
type Server struct {
	redis        *redis.Client
	credCache    *vault.CredentialCache
	deviceStore  *store.DeviceStore
	publisher    *bus.Publisher
	sessions     map[string]*Session
	pending      map[string]*Session
	mu           sync.Mutex
	idleTime     time.Duration
	maxSessions  int
	maxPerUser   int
	maxPerDevice int
	cancel       context.CancelFunc

	// probes are the dependency checks reported by /healthz, keyed by the name
	// that appears in the response body.
	probes map[string]HealthProbe
}

// HealthProbe reports whether one dependency is currently reachable. A nil
// error means healthy; the error text is surfaced in the /healthz body so an
// operator can see which dependency failed without reading container logs.
type HealthProbe func(context.Context) error

// healthProbeTimeout bounds the whole /healthz check. It is shorter than the
// container healthcheck's own timeout so a hung dependency reports as down
// rather than as a timed-out probe.
const healthProbeTimeout = 3 * time.Second

// Config holds tunable limits for the SSH relay server.
type Config struct {
	IdleTimeout  time.Duration
	MaxSessions  int
	MaxPerUser   int
	MaxPerDevice int
}

// NewServer creates and starts a new SSH relay server.
func NewServer(rc *redis.Client, cc *vault.CredentialCache, ds *store.DeviceStore, pub *bus.Publisher, cfg Config) *Server {
	ctx, cancel := context.WithCancel(context.Background())
	s := &Server{
		redis:        rc,
		credCache:    cc,
		deviceStore:  ds,
		publisher:    pub,
		sessions:     make(map[string]*Session),
		idleTime:     cfg.IdleTimeout,
		maxSessions:  cfg.MaxSessions,
		maxPerUser:   cfg.MaxPerUser,
		maxPerDevice: cfg.MaxPerDevice,
		cancel:       cancel,
		probes:       make(map[string]HealthProbe),
	}

	// Only probe dependencies that were actually supplied, so a Server built
	// with partial dependencies does not report itself permanently degraded.
	if rc != nil {
		s.probes["redis"] = func(ctx context.Context) error { return rc.Ping(ctx).Err() }
	}
	if ds != nil && ds.Pool() != nil {
		s.probes["postgres"] = func(ctx context.Context) error { return ds.Pool().Ping(ctx) }
	}
	if pub != nil && pub.Conn() != nil {
		s.probes["nats"] = func(context.Context) error {
			// The nats.go client reconnects on its own; what matters for the
			// health report is whether it is connected right now, because every
			// JetStream publish attempted while it is not is dropped.
			if conn := pub.Conn(); !conn.IsConnected() {
				return fmt.Errorf("not connected (%s)", conn.Status())
			}
			return nil
		}
	}

	go s.idleLoop(ctx)
	return s
}

// Handler returns the HTTP handler for the SSH relay server.
func (s *Server) Handler() http.Handler {
	mux := http.NewServeMux()
	mux.HandleFunc("/ws/ssh", s.handleSSH)
	mux.HandleFunc("/healthz", s.handleHealth)
	return mux
}

// Shutdown cancels the idle loop and closes all active sessions.
func (s *Server) Shutdown() {
	s.cancel()
	s.mu.Lock()
	for _, sess := range s.sessions {
		sess.cancel()
	}
	s.mu.Unlock()
}

// handleHealth reports the live state of the poller's dependencies.
//
// It previously returned {"status":"ok"} unconditionally, which meant the
// container healthcheck stayed green while the poller was disconnected from
// NATS and silently discarding every metric sample it collected.
func (s *Server) handleHealth(w http.ResponseWriter, r *http.Request) {
	ctx, cancel := context.WithTimeout(r.Context(), healthProbeTimeout)
	defer cancel()

	checks := make(map[string]string, len(s.probes))
	healthy := true
	for name, probe := range s.probes {
		if err := probe(ctx); err != nil {
			checks[name] = "down: " + err.Error()
			healthy = false
			continue
		}
		checks[name] = "ok"
	}

	status, code := "ok", http.StatusOK
	if !healthy {
		status, code = "degraded", http.StatusServiceUnavailable
	}

	w.Header().Set("Content-Type", "application/json")
	w.WriteHeader(code)
	if err := json.NewEncoder(w).Encode(map[string]any{
		"status": status,
		"checks": checks,
	}); err != nil {
		slog.Warn("failed to write health response", "error", err)
	}
}

func (s *Server) handleSSH(w http.ResponseWriter, r *http.Request) {
	token := r.URL.Query().Get("token")
	if token == "" {
		http.Error(w, "missing token", http.StatusUnauthorized)
		return
	}

	// Validate single-use token via Redis GETDEL
	payload, err := s.validateToken(r.Context(), token)
	if err != nil {
		slog.Warn("ssh: token validation failed", "err", err)
		http.Error(w, "unauthorized", http.StatusUnauthorized)
		return
	}

	// Check session limits before upgrading
	reservation := &Session{ID: uuid.NewString(), UserID: payload.UserID, DeviceID: payload.DeviceID}
	if err := s.reserve(reservation); err != nil {
		http.Error(w, err.Error(), http.StatusTooManyRequests)
		return
	}

	defer func() {
		s.mu.Lock()
		delete(s.pending, reservation.ID)
		s.mu.Unlock()
	}()
	// Upgrade to WebSocket
	ws, err := websocket.Accept(w, r, &websocket.AcceptOptions{
		OriginPatterns: []string{"*"}, // nginx handles origin validation
	})
	if err != nil {
		slog.Error("ssh: websocket upgrade failed", "err", err)
		return
	}
	ws.SetReadLimit(1 << 20)

	// Extract source IP (nginx sets X-Real-IP, fall back to X-Forwarded-For then RemoteAddr)
	sourceIP := r.Header.Get("X-Real-IP")
	if sourceIP == "" {
		if xff := r.Header.Get("X-Forwarded-For"); xff != "" {
			// Use last entry (closest proxy)
			parts := strings.Split(xff, ",")
			sourceIP = strings.TrimSpace(parts[len(parts)-1])
		}
	}
	if sourceIP == "" {
		sourceIP = r.RemoteAddr
	}

	// Look up device
	dev, err := s.deviceStore.GetDevice(r.Context(), payload.DeviceID)
	if err != nil {
		slog.Error("ssh: device lookup failed", "device_id", payload.DeviceID, "err", err)
		ws.Close(websocket.StatusInternalError, "device not found")
		return
	}

	// Verify device belongs to the tenant in the token
	if dev.TenantID != payload.TenantID {
		slog.Warn("ssh: tenant mismatch", "device_tenant", dev.TenantID, "token_tenant", payload.TenantID)
		ws.Close(websocket.StatusPolicyViolation, "unauthorized")
		return
	}

	// Decrypt credentials — may carry an SSH private key as well as a password.
	creds, err := s.credCache.GetSSHCredentials(
		dev.ID,
		payload.TenantID,
		dev.EncryptedCredentialsTransit,
		dev.EncryptedCredentials,
		dev.ProfileEncryptedCredentialsTransit,
		dev.ProfileEncryptedCredentials,
	)
	if err != nil {
		slog.Error("ssh: credential decryption failed", "device_id", payload.DeviceID, "err", err)
		ws.Close(websocket.StatusInternalError, "credential error")
		return
	}

	authMethods, err := device.SSHAuthMethods(creds.Password, creds.PrivateKey)
	if err != nil {
		slog.Error("ssh: building auth methods failed", "device_id", payload.DeviceID, "err", err)
		ws.Close(websocket.StatusInternalError, "credential error")
		return
	}

	// SSH dial, verifying the device host key against the fingerprint pinned on
	// first connect. This is an operator's interactive terminal onto a
	// customer's router, so an unverified host key would leave the session open
	// to transparent interception.
	var knownFingerprint string
	if dev.SSHHostKeyFingerprint != nil {
		knownFingerprint = *dev.SSHHostKeyFingerprint
	}
	hostKeyCB, fpCh := device.TOFUHostKeyCallback(knownFingerprint)

	sshAddr := sshAddress(dev)
	sshClient, err := ssh.Dial("tcp", sshAddr, &ssh.ClientConfig{
		User:            creds.Username,
		Auth:            authMethods,
		HostKeyCallback: hostKeyCB,
		Timeout:         10 * time.Second,
	})

	var observedFP string
	select {
	case fp := <-fpCh:
		observedFP = fp
	default:
	}

	if err != nil {
		// A refused host key is recorded next to the pin for the operator
		// to compare. Nothing was sent to it.
		_ = device.SettleHostKey(r.Context(), s.deviceStore, dev.ID, knownFingerprint, observedFP, err)
		slog.Error("ssh: dial failed", "device_id", payload.DeviceID, "addr", sshAddr, "err", err)
		if _, _, changed := device.HostKeyMismatchOf(err); changed {
			ws.Close(websocket.StatusInternalError, "ssh host key changed")
			return
		}
		ws.Close(websocket.StatusInternalError, "ssh connection failed")
		return
	}

	// TOFU: pin the host key on first connect. If it cannot be pinned (a
	// different key was pinned meanwhile, or the write failed) the terminal
	// is not opened over a key nothing vouches for.
	if pinErr := device.SettleHostKey(r.Context(), s.deviceStore, dev.ID, knownFingerprint, observedFP, nil); pinErr != nil {
		slog.Warn("ssh: failed to store SSH host key", "device_id", dev.ID, "err", pinErr)
		sshClient.Close()
		ws.Close(websocket.StatusInternalError, "ssh host key could not be pinned")
		return
	}

	sshSess, err := sshClient.NewSession()
	if err != nil {
		sshClient.Close()
		ws.Close(websocket.StatusInternalError, "ssh session failed")
		return
	}

	cols, rows := payload.Cols, payload.Rows
	if cols <= 0 {
		cols = 80
	}
	if rows <= 0 {
		rows = 24
	}

	if err := sshSess.RequestPty("xterm-256color", rows, cols, ssh.TerminalModes{
		ssh.ECHO: 1,
	}); err != nil {
		sshSess.Close()
		sshClient.Close()
		ws.Close(websocket.StatusInternalError, "pty request failed")
		return
	}

	stdin, _ := sshSess.StdinPipe()
	stdout, _ := sshSess.StdoutPipe()
	stderr, _ := sshSess.StderrPipe()

	if err := sshSess.Shell(); err != nil {
		sshSess.Close()
		sshClient.Close()
		ws.Close(websocket.StatusInternalError, "shell start failed")
		return
	}

	ctx, cancel := context.WithCancel(context.Background())

	sess := &Session{
		ID:         reservation.ID,
		DeviceID:   payload.DeviceID,
		TenantID:   payload.TenantID,
		UserID:     payload.UserID,
		SourceIP:   sourceIP,
		StartTime:  time.Now(),
		LastActive: time.Now().UnixNano(),
		sshClient:  sshClient,
		sshSession: sshSess,
		ptyCols:    cols,
		ptyRows:    rows,
		cancel:     cancel,
	}

	s.mu.Lock()
	delete(s.pending, reservation.ID)
	s.sessions[sess.ID] = sess
	s.mu.Unlock()

	slog.Info("ssh session started",
		"session_id", sess.ID,
		"device_id", payload.DeviceID,
		"tenant_id", payload.TenantID,
		"user_id", payload.UserID,
		"source_ip", sourceIP,
	)

	// Bridge WebSocket ↔ SSH (blocks until session ends)
	bridge(ctx, cancel, ws, sshSess, stdin, stdout, stderr, &sess.LastActive)

	// Cleanup
	ws.Close(websocket.StatusNormalClosure, "session ended")
	sshSess.Close()
	sshClient.Close()

	s.mu.Lock()
	delete(s.sessions, sess.ID)
	s.mu.Unlock()

	endTime := time.Now()
	duration := endTime.Sub(sess.StartTime)
	slog.Info("ssh session ended",
		"session_id", sess.ID,
		"device_id", payload.DeviceID,
		"duration", duration.String(),
	)

	s.publishSessionEnd(sess, endTime, "normal")
}

// validateToken performs a Redis GETDEL to atomically consume a single-use token.
func (s *Server) validateToken(ctx context.Context, token string) (*TokenPayload, error) {
	key := "ssh:token:" + token
	val, err := s.redis.GetDel(ctx, key).Result()
	if err != nil {
		return nil, fmt.Errorf("token not found or expired")
	}
	var payload TokenPayload
	if err := json.Unmarshal([]byte(val), &payload); err != nil {
		return nil, fmt.Errorf("invalid token payload")
	}
	return &payload, nil
}

// checkLimits returns an error if any session limit would be exceeded.
func (s *Server) checkLimits(userID, deviceID string) error {
	s.mu.Lock()
	defer s.mu.Unlock()

	return s.checkLimitsLocked(userID, deviceID)
}

func (s *Server) reserve(sess *Session) error {
	s.mu.Lock()
	defer s.mu.Unlock()
	if err := s.checkLimitsLocked(sess.UserID, sess.DeviceID); err != nil {
		return err
	}
	if s.pending == nil {
		s.pending = make(map[string]*Session)
	}
	s.pending[sess.ID] = sess
	return nil
}

func (s *Server) checkLimitsLocked(userID, deviceID string) error {
	if len(s.sessions)+len(s.pending) >= s.maxSessions {
		return fmt.Errorf("max sessions exceeded")
	}

	userCount := 0
	deviceCount := 0
	for _, pool := range []map[string]*Session{s.sessions, s.pending} {
		for _, sess := range pool {
			if sess.UserID == userID {
				userCount++
			}
			if sess.DeviceID == deviceID {
				deviceCount++
			}
		}
	}
	if userCount >= s.maxPerUser {
		return fmt.Errorf("max sessions per user exceeded")
	}
	if deviceCount >= s.maxPerDevice {
		return fmt.Errorf("max sessions per device exceeded")
	}
	return nil
}

func (s *Server) idleLoop(ctx context.Context) {
	ticker := time.NewTicker(30 * time.Second)
	defer ticker.Stop()
	for {
		select {
		case <-ctx.Done():
			return
		case <-ticker.C:
			s.cleanupIdle()
		}
	}
}

func (s *Server) cleanupIdle() {
	s.mu.Lock()
	var toCancel []*Session
	for _, sess := range s.sessions {
		if sess.IdleDuration() > s.idleTime {
			toCancel = append(toCancel, sess)
		}
	}
	s.mu.Unlock()

	for _, sess := range toCancel {
		slog.Info("ssh session idle timeout", "session_id", sess.ID)
		sess.cancel()
		s.publishSessionEnd(sess, time.Now(), "idle_timeout")
	}
}

// publishSessionEnd publishes an audit.session.end event via NATS JetStream.
// Errors are logged but never block session cleanup.
func (s *Server) publishSessionEnd(sess *Session, endTime time.Time, reason string) {
	if s.publisher == nil {
		return
	}

	ctx, cancel := context.WithTimeout(context.Background(), 5*time.Second)
	defer cancel()

	event := bus.SessionEndEvent{
		SessionID: sess.ID,
		UserID:    sess.UserID,
		TenantID:  sess.TenantID,
		DeviceID:  sess.DeviceID,
		StartTime: sess.StartTime.Format(time.RFC3339),
		EndTime:   endTime.Format(time.RFC3339),
		SourceIP:  sess.SourceIP,
		Reason:    reason,
	}

	if err := s.publisher.PublishSessionEnd(ctx, event); err != nil {
		slog.Error("failed to publish session end event",
			"session_id", sess.ID,
			"error", err,
		)
	}
}

// SessionList returns active SSH sessions for a given device (used by admin APIs).
func (s *Server) SessionList(deviceID string) []map[string]interface{} {
	s.mu.Lock()
	defer s.mu.Unlock()
	var out []map[string]interface{}
	for _, sess := range s.sessions {
		if sess.DeviceID == deviceID {
			out = append(out, map[string]interface{}{
				"session_id":   sess.ID,
				"idle_seconds": int(sess.IdleDuration().Seconds()),
				"created_at":   sess.StartTime.Format(time.RFC3339),
			})
		}
	}
	return out
}

// sshAddress honors the device override, including IPv6 hosts.
func sshAddress(dev store.Device) string {
	port := dev.SSHPort
	if port == 0 {
		port = 22
	}
	return net.JoinHostPort(dev.IPAddress, strconv.Itoa(port))
}
