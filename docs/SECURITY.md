# Security Model

## Overview

The Other Dude stores fleet records on infrastructure you control. SRP login keeps the password on the client. Legacy bcrypt login and password recovery use separate flows. Diagnostics are opt-in. Features such as Fleet Map make external requests independently of that choice.

The marketing site at theotherdude.net uses a self-hosted analytics pixel. Its page views are separate from the diagnostics setting in your installation.

## Authentication: SRP-6a Zero-Knowledge Proof

During SRP-6a login the browser proves knowledge of the password using a verifier held by the server. The browser sends a proof instead of the password. Legacy bcrypt login and password reset submit passwords to the API and require HTTPS for transport protection.

- **Two-Secret Key Derivation (2SKD):** Combines the user password with a 128-bit Secret Key using a multi-step derivation process, ensuring that compromise of either factor alone is insufficient.
- **Key derivation pipeline:** PBKDF2 with 650,000 iterations + HKDF expansion + XOR combination of both factors.
- **Secret Key format:** `A3-XXXXXX` (128-bit), kept in the Emergency Kit. To save a password-encrypted copy in browser IndexedDB, select **Remember this device** at enrollment or sign-in. The choice defaults off on new devices. A successful sign-in with a previously stored key upgrades historical raw records. **Settings → Password & Security → Forget this device** removes the saved copy for the current account. On an unremembered device, use the Emergency Kit for sign-in and sensitive account changes. The server never receives the Secret Key.
- **Emergency Kit:** Downloadable PDF containing the Secret Key for account recovery. Generated client-side.
- **Vault key decryption on login:** After successful SRP authentication, the client decrypts the user's vault key using the derived session key. This enables client-side decryption of encrypted data without the server ever handling the plaintext vault key.

### Session tokens

The default access token lifetime is 15 minutes and the default refresh token lifetime is 7 days. The API derives JWT expirations and cookie lifetimes from `JWT_ACCESS_TOKEN_EXPIRE_MINUTES` and `JWT_REFRESH_TOKEN_EXPIRE_DAYS`. The SRP handshake expires after 60 seconds in Redis and is consumed atomically on verification.

- **Browser sessions** use `?cookie_only=true` on `POST /api/auth/login` and `POST /api/auth/srp/verify` to keep the refresh token out of the JSON response. The access token remains available in JSON. The browser sends the HttpOnly refresh cookie to `POST /api/auth/refresh` without a request body. Cookie-based refresh never returns a refresh token in JSON.
- **API clients** that need JSON tokens can use the login or SRP verification endpoint without the cookie-only flag and submit `{"refresh_token":"…"}` on refresh. Requests with `Origin` or `Sec-Fetch-Mode` always suppress the JSON refresh token. Preserve these headers when proxying browser traffic. Accounts that require an SRP upgrade receive no usable refresh token until they complete the upgrade.
- **Logout** clears cookies and sets a per-user revocation timestamp in Redis for refresh tokens. Existing access tokens can remain valid until expiration. Issuing a new refresh token does not by itself revoke an older one.

### Authentication Flow

```
Browser -> API   POST /api/auth/srp/init
                 email
API -> Browser   session_id, salt, server_public, pbkdf2_salt, hkdf_salt
Browser          Derive the proof using the password and Secret Key
Browser -> API   POST /api/auth/srp/verify?cookie_only=true
                 email, session_id, client_public, client_proof
API -> Browser   server_proof, access_token and session cookies
```

## Credential Encryption

The API sends new RouterOS credentials and CA private keys to OpenBao Transit for encryption. Each tenant has a credential key and a separate data key. The API requests `aes256-gcm96` for new credential keys and stores the returned ciphertext. Older records can still use the legacy AES-256-GCM application key. The poller decrypts credentials at runtime.

## Tenant Isolation

Tenant isolation combines application authorization and PostgreSQL row-level security (RLS).

- **Tenant-scoped requests** use `app_user` with RLS. After validating a JWT or API key, the API sets `SET LOCAL app.current_tenant` for the current transaction.
- **Privileged operations** include a dedicated `super_admin` context for cross-tenant administration. The backend also uses separate privileged database sessions for tasks such as login and background work. These paths rely on application-level authorization and explicit tenant filters.
- **`poller_user` role:** Bypasses RLS by design — the polling service needs cross-tenant device access to poll all devices. This is an intentional security trade-off documented in the architecture.

## Role-Based Access Control (RBAC)

| Role | Scope | Capabilities |
|------|-------|-------------|
| `super_admin` | Global | Full system access, tenant management, user management across all tenants |
| `admin` | Tenant | Manage devices, users, settings, certificates within their tenant |
| `operator` | Tenant | Device operations, configuration changes, monitoring |
| `viewer` | Tenant | Read-only access to devices, metrics, and dashboards |

- RBAC is enforced at both the API middleware layer and database level.
- API keys require [explicit scopes](9.15/api-key-routes.md) and belong to one tenant. Personal and administrative routes require user sessions.
- API key tokens use the `mktp_` prefix and are stored as SHA-256 hashes (the plaintext token is shown once at creation and never stored).

## Internal Certificate Authority

TOD includes a per-tenant Internal Certificate Authority for managing TLS certificates on RouterOS devices:

- **Per-tenant CA:** Each tenant can generate its own self-signed Certificate Authority.
- **Device certificate lifecycle:** Certificates follow a state machine: `issued` -> `deploying` -> `deployed` -> `expiring`/`revoked`/`superseded`.
- **Deployment:** Certificates are deployed to devices via SFTP.
- **TLS (automatic)** pins the router's certificate on first use. The first successful login records the SHA-256 of the certificate's public key on the device. Every later connection (polling, commands, connection tests, certificate deployment) must present the same key before any credentials are sent. If the key differs, no login is sent, the device shows **certificate changed**, a critical alert is raised and polling stops until an operator compares the fingerprint and chooses **Accept new certificate** on the device page. Pinning cannot protect the very first connection, and an existing device is pinned by its first poll after upgrading. A certificate that a supplied CA verifies needs no pin.
- **TLS (skip certificate verification)** uses unverified TLS immediately and pins nothing. It sends the device's credentials to whatever answers on its address, so use it only where that is acceptable. Both TLS choices encrypt traffic and neither retries credentials over plain API.
- **Plain API (unencrypted)** sends credentials and commands in cleartext. It requires an explicit choice, such as selecting Plain in the adoption wizard. A failed TLS probe can suggest Plain after a separate check with disposable credentials. It does not switch the device automatically.

Accepting a new certificate or SSH host key (`POST /api/tenants/{tenant_id}/devices/{device_id}/accept-identity`) requires the operator role and a signed-in session. API keys are refused. An SSH host key is accepted by naming the fingerprint that was shown (`expected_ssh_fingerprint`): that key becomes the pin, the pin is never just cleared, and a different key that appears afterwards is refused again. Each acceptance is written to the audit log with the old and new fingerprints, as is each certificate pinned on first use by a poll.

Check the saved mode on the device detail page. Choosing Plain-Text there requires confirmation. To stop using plain API, switch to a TLS mode. Use **CA Verified** (`portal_ca`) with a provisioned certificate to require verification. It fails if the CA is missing or verification fails.

- **Key protection:** CA private keys are encrypted with AES-256-GCM before database storage. PEM key material is never logged or exposed via API responses.
- **Certificate rotation and revocation:** Supported via the certificate lifecycle state machine.

## Remote Access Security

TOD includes on-demand WinBox tunnels and browser-based SSH terminals for devices behind NAT.

- **Single-use session tokens:** SSH sessions are initiated with a short-lived token stored in Redis (`GETDEL`, 120-second TTL). The token is consumed on first use and cannot be replayed.
- **RBAC enforcement:** Opening a tunnel or starting an SSH session requires the `operator` role or higher. `viewer` accounts have no access to remote access features.
- **Audit trail:** Tunnel open/close events and SSH session start/end events are recorded in the audit log with device ID, user ID, source IP, and timestamp.
- **WinBox tunnel binding:** Inside the poller container each TCP proxy listens on all interfaces and has no login of its own. The production Compose file publishes the port range on host `127.0.0.1` only. Containers on the same Docker networks can reach the listeners. The WireGuard gateway drops connections that devices try to open toward them.
- **Idle-timeout cleanup:** Inactive tunnels are closed automatically after `TUNNEL_IDLE_TIMEOUT` seconds (default 300). SSH sessions time out after `SSH_IDLE_TIMEOUT` seconds (default 900). Resources are reclaimed immediately on disconnect.
- **WinBox Browser sessions:** WinBox sessions use single-use session IDs stored in Redis with a short TTL. The browser connects via a WebSocket proxy -- never directly to the device. Sessions follow a strict lifecycle (`creating` -> `active` -> `grace` -> `terminated`) with automatic cleanup at each stage. Device credentials are decrypted server-side via the OpenBao Transit engine and are never sent to the browser. Session creation allows 10 attempts per minute per user, including failed launches. A separate request limit allows 30 requests per minute per client IP. The per-user limit returns the remaining wait in the error and a `Retry-After` header. Closing a session does not reset the counters; duplicate-session checks and worker capacity limits still apply.

## Network Security

The migration job holds the schema owner credential. Shared API jobs run as `tod_service`, and tenant queries use the row-filtered `app_user` role. API and poller processes have separate NATS identities and separate OpenBao Transit tokens. Keep the bootstrap credential and unseal key in protected storage.

Every 30 seconds the scheduler checks for outstanding SSH host key changes reported by the API or poller. A mismatch raises a critical ssh_host_key_changed alert through the tenant’s notification channels. It resolves after the pinned key returns or an operator accepts the verified replacement. Always compare the fingerprint through a trusted independent channel.

Every SSH connection to a device uses one trust store: the host key pinned on first use and stored on the device row. The poller (config backups, the SSH relay, certificate deployment) and the Python API (manual backups, restore, rollback, template push, firmware upgrade) verify against it and refuse a changed key before authentication. The refused key's fingerprint is recorded and shown on the device page next to the pinned one. There is no `known_hosts` file.

Before upgrading, review [SSH host trust, notification destinations and site route allocations](DEPLOYMENT.md#trust-settings-for-the-9124-security-patch). Test restores with a separately recorded archive digest and confirm that historical credentials and configuration bodies decrypt. See [backup and restore](DEPLOYMENT.md#backup-and-restore).

- **RouterOS communication:** All device communication uses the RouterOS binary API over TLS (port 8729). RouterOS devices typically use self-signed certificates that no CA can verify, so the default mode pins each device's certificate on first use and refuses to log in to a different one. To also protect the first connection, use the Internal Certificate Authority feature to issue verified TLS certificates to your devices.
- **CORS enforcement:** Strict CORS policy in production, configured via `CORS_ORIGINS` environment variable.
- **Rate limits** allow 5 login attempts and 10 token refresh requests per minute per client IP.
- **Cookie security** uses HttpOnly and SameSite=Lax. The API sets Secure when every configured CORS origin uses HTTPS. For production, serve the UI and API over HTTPS and avoid mixing HTTP and HTTPS in `CORS_ORIGINS`.

## Data Protection

- **Config backups** use OpenBao Transit. Poller snapshots live in PostgreSQL. The API encrypts the text export and binary backup before committing either file to Git. If encryption fails, the backup fails. Older revisions may remain in plaintext. Protect the Git store, copies and decrypted downloads. The upgrade does not rewrite history.
- **Audit logs** retain searchable metadata such as actions and timestamps. The shared audit writer encrypts non-empty details via Transit. If encryption fails, it records an omission marker instead of the details. Older records may still contain plaintext details. The audit reader redacts configuration command and property values in JSON and CSV exports.
- **Subresource Integrity (SRI):** SHA-384 hashes on JavaScript bundles prevent tampering with frontend code.
- Content Security Policy limits which scripts and resources the browser can load.

### Outbound connections

The default frontend serves its JavaScript and styles locally. Depending on feature use, the installation can also contact these services.

- **Fleet Map** requests raster tiles through the bundled nginx proxy at `/osm-tiles/`. OpenStreetMap receives the server's public IP, tile coordinates, zoom and, when available, the referring site's origin (scheme, hostname and port). The displayed area can reveal approximate device locations. The browser draws the markers. The optional `/map-fonts/` proxy contacts `protomaps.github.io` for requested glyphs. Neither proxy forwards portal cookies or authorization headers. These requests are independent of telemetry.
- **Firmware** checks for RouterOS updates and downloads packages from MikroTik.
- **Notifications** send alerts to configured SMTP servers and webhook destinations.
- **Diagnostics** send operational metadata to a collector when the operator opts in.

### Telemetry

Telemetry is strictly opt-in. During `setup.py`, you are asked whether to enable anonymous diagnostics; it can also be toggled at any time by setting `TELEMETRY_ENABLED=false` in `.env.prod`. When enabled, TOD reports only operational metadata: setup step pass/fail status, step duration, OS, architecture, Python version, Docker version, and RAM (rounded). No IP addresses, hostnames, passwords, configuration contents, device data, or personally identifiable information (PII) is ever collected. The collector endpoint is configurable via `TELEMETRY_COLLECTOR_URL`.

## Security Headers

The bundled nginx frontend applies the browser policies below to the SPA and proxied API. Production API responses also include HSTS. Configure HSTS at your HTTPS reverse proxy to cover the entire site.

| Header | Value | Purpose |
|--------|-------|---------|
| `Strict-Transport-Security` | `max-age=31536000; includeSubDomains` | Force HTTPS connections |
| `X-Content-Type-Options` | `nosniff` | Prevent MIME-type sniffing |
| `X-Frame-Options` | `DENY` by default, `SAMEORIGIN` for Xpra | Only the Remote WinBox client allows same-origin framing |
| `Content-Security-Policy` | `script-src 'self'` and `frame-ancestors 'none'` by default | The Xpra client alone allows inline scripts, evaluation and same-origin framing |
| `Referrer-Policy` | `strict-origin-when-cross-origin` | Limit referrer information leakage |

## Audit Trail

The `audit_logs` table records events such as logins, configuration changes and device operations. Operators and administrators can view and export records for their tenant. Super administrators can select a tenant.

Audit writes are best effort. By default, `log_action()` uses a separate database session with a five-second lock timeout. When a caller sets `transactional=True`, the event shares its transaction and rolls back with the edit. A failed insert logs a warning and can leave a gap in the trail.

Event metadata, including timestamps, actions, resource IDs and source IP addresses, remains searchable in plaintext. See [Data Protection](#data-protection) for detail encryption and redaction. Treat JSON and CSV exports as sensitive.

Account deletion clears the user link, encrypted audit details and selected name and email fields on that user's events. Action records, resource IDs and source IP addresses can remain. Review their retention separately.

## Data Retention

| Data Type | Retention | Notes |
|-----------|-----------|-------|
| User accounts | Until deleted | Users can self-delete from Settings |
| Device metrics | 90 days | Purged by TimescaleDB retention policy |
| Configuration backups | Indefinite | Stored in git repositories on your server |
| Audit logs | Indefinite | Account deletion removes selected fields. See [Audit Trail](#audit-trail). |
| API keys | Until expiry or revocation | Cascade-deleted with user account |
| Encrypted key material | Until user deleted | Cascade-deleted with user account |
| Session JWTs | 15 min / 7 days by default | Redis stores a revocation timestamp for at least seven days on logout |
| Password reset tokens | 30 minutes | Auto-expire |
| SRP session state | Short-lived | Auto-expire in Redis |

## GDPR Compliance

TOD provides built-in tools for GDPR compliance:

- **Right of Access (Art. 15):** Users can view their account information on the Settings page.
- **Right to Data Portability (Art. 20):** Users can export account data and up to 1,000 recent audit entries in JSON format from Settings.
- **Right to Erasure (Art. 17):** Users can delete their account from Settings. The service attempts to record a deletion receipt and retains the audit metadata described above.
- **Right to Rectification (Art. 16):** Account information can be updated by the tenant administrator.

As a self-hosted application, the deployment operator is the data controller and is responsible for compliance with applicable data protection laws.

## WireGuard peer key access

Operators can create and remove peers. Only a human tenant administrator or global administrator can retrieve private peer configuration and key-bearing setup commands. Operator onboarding returns device and peer identifiers so an administrator can complete router setup. Each credential disclosure records the administrator, tenant and peer before the response is sent. Audit records contain no keys or commands.

## Acknowledgments

Thanks to the people who report security issues privately so they can be fixed before anyone else finds them.

- **@arhuman (KwalitAI)** reported four issues in November 2026: exposed and unauthenticated internal services in the Compose files ([GHSA-gwxf-45gh-5738](https://github.com/staack/the-other-dude/security/advisories/GHSA-gwxf-45gh-5738)), the sample JWT secret passing the production startup check ([GHSA-jpvm-p3vj-qrxg](https://github.com/staack/the-other-dude/security/advisories/GHSA-jpvm-p3vj-qrxg)), password changes without proof for SRP accounts ([GHSA-6wr4-pqh3-cv9r](https://github.com/staack/the-other-dude/security/advisories/GHSA-6wr4-pqh3-cv9r)) and API keys reaching routes outside their scopes ([GHSA-j59f-65cr-73f5](https://github.com/staack/the-other-dude/security/advisories/GHSA-j59f-65cr-73f5)).

To report a vulnerability, use [private vulnerability reporting](https://github.com/staack/the-other-dude/security/advisories/new).
