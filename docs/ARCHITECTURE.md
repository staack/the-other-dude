# Architecture

## System Overview

TOD (The Other Dude) is a containerized MSP fleet management platform for MikroTik RouterOS devices. It uses a three-service architecture: a React frontend, a Python FastAPI backend, and a Go poller. All services communicate through PostgreSQL, Redis, and NATS JetStream. Multi-tenancy is enforced at the database level via PostgreSQL Row-Level Security (RLS).

```
┌─────────────┐     ┌─────────────────┐     ┌──────────────┐
│   Frontend   │────▶│   Backend API   │◀───▶│   Go Poller  │
│  React/nginx │     │    FastAPI       │     │  go-routeros │
└─────────────┘     └────────┬────────┘     └──────┬───────┘
                             │                      │
              ┌──────────────┼──────────────────────┤
              │              │                      │
     ┌────────▼──┐    ┌──────▼──────┐    ┌──────────▼──┐
     │   Redis    │    │ PostgreSQL  │    │    NATS      │
     │  locks,    │    │ 17 + Timescale│   │  JetStream   │
     │  cache     │    │ DB + RLS    │    │  pub/sub     │
     └───────────┘    └─────────────┘    └─────────────┘
                                                │
                                         ┌──────▼──────┐
                                         │  OpenBao     │
                                         │  Transit KMS │
                                         └─────────────┘
```

See the [9.13 interface notes](DESIGN.md) for shared assets, operations data sources and review coverage.

## Services

### Frontend (React / nginx)

- **Stack**: React 19, TypeScript, TanStack Router (file-based routing), TanStack Query (data fetching), Tailwind CSS 3.4, Vite
- **Production**: Static build served by nginx on port 80 (exposed as port 3000)
- **Development**: Vite dev server with hot module replacement
- **Design system**: Space Grotesk headings, IBM Plex Sans controls, IBM Plex Mono technical values and shared Beacon and Sonar color variables
- **Real-time**: Server-Sent Events (SSE) for live device status updates, alerts, and operation progress
- **Client-side encryption**: SRP-6a authentication flow with 2SKD key derivation; Emergency Kit PDF generation
- **UX features**: Command palette (Cmd+K), Framer Motion page transitions, collapsible sidebar, skeleton loaders
- **Memory limit**: 64MB

### Backend API (FastAPI)

- **Stack**: Python 3.12+, FastAPI 0.115+, SQLAlchemy 2.0 async, asyncpg, Gunicorn
- **Two database engines**:
  - `admin_engine` uses the dedicated `tod_service` login for authentication, bootstrap and shared jobs. The migration owner runs separately.
  - `app_engine` (non-superuser `app_user` role) -- used for all device/data routes, enforces RLS
- **Authentication**: JWT tokens (15min access, 7d refresh), SRP-6a zero-knowledge proof, RBAC (super_admin, admin, operator, viewer)
- **NATS subscribers**: Ten independent subscribers, each on its own NATS connection. Non-fatal startup -- API serves requests even if NATS is unavailable:
  - `nats_subscriber` -- device status events
  - `metrics_subscriber` -- device metrics (CPU, memory, interface counters)
  - `firmware_subscriber` -- firmware version events
  - `session_audit_subscriber` -- SSH session auditing
  - `config_change_subscriber` -- event-driven config backups
  - `push_rollback_subscriber` -- config push rollback and alerting
  - `config_snapshot_subscriber` -- config snapshot ingestion (Go poller -> PostgreSQL via Transit encryption)
  - `wireless_registration_subscriber` -- per-client wireless registration data
  - `interface_subscriber` -- device interface MAC resolution for link discovery
  - `link_discovery_subscriber` -- wireless link state machine (MAC-based AP/CPE pairing)
- **Background services**:
  - APScheduler: nightly config backups, daily firmware version checks, retention cleanup (24h cycle)
  - WinBox session reconciliation loop (60s cycle) -- detects orphaned sessions and cleans up Redis + tunnels
  - Signal trend detection loop (hourly) -- identifies sustained signal degradation across wireless clients
  - Site alert evaluation loop (5-minute cycle) -- evaluates geographic-scoped alert rules with hysteresis
- **OpenBao integration**: Provisions per-tenant Transit encryption keys on startup, dual-read fallback if OpenBao is unavailable
- **Startup sequence**: Migration job completes -> Configure logging -> Bootstrap first admin -> Start NATS subscribers (10) -> Ensure SSE streams -> Start schedulers -> Provision OpenBao keys -> Recover stale push operations -> Start background loops (reconciliation, trend detection, site alerts)
- **API documentation**: OpenAPI docs at `/docs` and `/redoc` (dev environment only)
- **Health endpoints**: `/health` (liveness), `/health/ready` (readiness -- checks PostgreSQL, Redis, NATS)
- **Middleware stack** (LIFO order): RequestID -> SecurityHeaders -> RateLimiting -> CORS -> Route handler
- **Memory limit**: 512MB

#### API Routers

The backend exposes 33 route groups under the `/api` prefix:

| Router | Purpose |
|--------|---------|
| `auth` | Login (SRP-6a + legacy), token refresh, registration |
| `tenants` | Tenant CRUD (super_admin only) |
| `users` | User management, RBAC |
| `devices` | Device CRUD, status, commands |
| `device_groups` | Logical device grouping |
| `device_tags` | Tagging and filtering |
| `metrics` | Time-series metrics (TimescaleDB) |
| `config_backups` | Configuration backup history |
| `config_editor` | Live RouterOS config editing |
| `firmware` | Firmware version tracking and upgrades |
| `alerts` | Alert rules and active alerts |
| `events` | Device event log |
| `device_logs` | RouterOS system logs |
| `templates` | Configuration templates |
| `clients` | Connected client devices |
| `topology` | Network topology (ReactFlow data) |
| `sse` | Server-Sent Events streams |
| `audit_logs` | Immutable audit trail |
| `reports` | PDF report generation (Jinja2 + weasyprint) |
| `api_keys` | API key management (mktp_ prefix) |
| `maintenance_windows` | Scheduled maintenance with alert suppression |
| `vpn` | WireGuard VPN management |
| `certificates` | Internal CA and device TLS certificates |
| `settings` | System settings (SMTP configuration, super_admin only) |
| `transparency` | KMS access event dashboard |
| `remote_access` | SSH remote access sessions |
| `winbox_remote` | WinBox browser-based remote sessions |
| `sites` | Site management (hierarchical device organization) |
| `sectors` | Sector definitions within sites (antenna/coverage zones) |
| `links` | Wireless link discovery and state tracking |
| `signal_history` | Per-client signal strength history and trends |
| `site_alerts` | Geographic-scoped alert rules and events |
| `config` | Config push operations (safe-mode protected) |

### Go Poller

- **Stack**: Go 1.26, go-routeros/v3, pgx/v5, nats.go
- **Polling model**: Synchronous per-device polling on a configurable interval (default 60s)
- **Device communication** uses the configured RouterOS API mode and port (8729 for TLS or 8728 for explicitly selected plain API by default).
- **TLS modes** range from [CA Verified to unverified TLS](SECURITY.md). Automatic mode never downgrades to plain API.
- **Distributed locking**: Redis locks prevent concurrent polling of the same device (safe for multi-instance deployment)
- **Circuit breaker**: Backs off from unreachable devices to avoid wasting poll cycles
- **Credential decryption**: OpenBao Transit with LRU cache (1024 entries, 5min TTL) to minimize KMS calls
- **Output**: Publishes poll results to NATS JetStream; the API's NATS subscribers process and persist them
- **Database access**: Uses `poller_user` role which bypasses RLS (needs cross-tenant device access)
- **VPN routing**: Adds static route to WireGuard gateway for reaching remote devices
- **Tunnel manager**: On-demand TCP proxy for WinBox connections; allocates ports from a configurable range (default 49000–49100), bound to localhost only, with idle-timeout cleanup
- **SSH relay**: WebSocket-to-SSH bridge serving browser-based terminal sessions; listens on port 8080, enforces per-user and per-device session limits
- **Memory limit**: 512MB

## Infrastructure Services

### PostgreSQL 17 + TimescaleDB

- **Image**: `tod-local/postgres` (PostgreSQL 17 and TimescaleDB 2.32.3)`
- **Row-Level Security (RLS)**: Enforces tenant isolation at the database level. All data tables have a `tenant_id` column; RLS policies filter by `current_setting('app.current_tenant')`
- **Database roles**:
  - `postgres` (schema owner) runs the migration job
  - `tod_service` runs shared API jobs with explicit data privileges and BYPASSRLS
  - `app_user` (non-superuser) -- RLS-enforced, used by API for data routes
  - `poller_user` -- bypasses RLS, used by Go poller for cross-tenant device access
- **TimescaleDB hypertables**: Time-series storage for device metrics (CPU, memory, interface traffic, etc.)
- **Migrations**: Alembic runs in a separate migration job before API startup
- **Initialization**: `scripts/init-postgres.sql` creates roles and enables extensions
- **Data volume**: `./docker-data/postgres`
- **Memory limit**: 512MB

### Redis

- **Image**: `tod-local/redis`
- **Uses**:
  - Distributed locking for the Go poller (prevents concurrent polling of the same device)
  - Rate limiting for login and refresh (5 and 10 requests per minute per IP, respectively)
  - Credential cache for OpenBao Transit responses
- **Data volume**: `./docker-data/redis`
- **Memory limit**: 128MB

### NATS JetStream

- **Image**: `nats:2.15.4-scratch`
- **Role**: Message bus between the Go poller and the Python API
- **Streams**: DEVICE_EVENTS (poll results, status changes), ALERT_EVENTS (SSE delivery), OPERATION_EVENTS (SSE delivery)
- **Durable consumers**: Ensure no message loss during API restarts
- **Monitoring port**: 8222 (internal). The API and poller have separate credentials and subject permissions.
- **Data volume**: `./docker-data/nats`
- **Memory limit**: 384MB

### OpenBao (HashiCorp Vault fork)

- **Image**: `tod-local/openbao`
- **Mode**: Single-node integrated Raft storage (`/openbao/data`), mounted to the `openbao_data` Docker volume. Data survives container restarts and `docker compose down`.
- **Data does NOT survive `docker compose down -v` or `docker volume prune`.** Separate named volumes hold bootstrap and service tokens. The database and Git store are bind mounts under `./docker-data/`. Because the keys below are what make the database readable, losing this volume renders every device credential, config backup body and audit log detail permanently undecryptable while leaving them intact on disk. See [Data Loss Failure Modes](DEPLOYMENT.md#data-loss-failure-modes).
- **Transit secrets engine**: Provides envelope encryption for device credentials, config backup contents and audit log details at rest
- **Per-tenant keys**: Each tenant gets a dedicated Transit encryption key (`tenant_{uuid}` for credentials, `tenant_{uuid}_data` for stored content). Keys are created non-exportable, so they cannot be backed up through the Transit API — only by copying the storage.
- **Init script**: `infrastructure/openbao/init.sh` enables Transit engine and creates initial keys. It refuses to initialise when `BAO_UNSEAL_KEY` is set but the storage is empty, which means the storage was lost rather than that this is a first run.
- **Tokens**: The bootstrap credential stays with OpenBao. Each client reads a separate, rotating token from its own read-only mount.
- **Memory limit**: 256MB

### WireGuard

- **Image**: `tod-local/wireguard:9.15.4` (pinned LinuxServer image with Alpine security updates)
- **Role**: VPN gateway for reaching RouterOS devices on remote networks
- **Port**: 51820/UDP
- **Routing**: API and Poller containers add static routes through the WireGuard container to reach device subnets (e.g., `10.10.0.0/16`)
- **Data volume**: `./docker-data/wireguard`
- **Memory limit**: 128MB

## Data Flow

### Device Polling Cycle

```
Go poller  -> PostgreSQL   Read devices with credentials or a profile
Go poller  -> Redis        Acquire the device lock
Go poller  -> OpenBao      Decrypt Transit credentials on a cache miss
Go poller  -> RouterOS     Query the configured API port
RouterOS   -> Go poller    Return device status and metrics
Go poller  -> NATS         Publish poll results
Go poller  -> Redis        Release the device lock
NATS       -> API          Deliver results to the subscriber
API        -> PostgreSQL   Store status and metrics
```

1. Poller reads devices with credentials or a credential profile from PostgreSQL.
2. Acquires a Redis distributed lock per device (prevents duplicate polling)
3. Decrypts device credentials via OpenBao Transit (LRU cache avoids repeated KMS calls)
4. Connects using the configured RouterOS API mode and port (TLS defaults to 8729)
5. Collects system info, interface stats, routing tables, and metrics
6. Publishes results to NATS JetStream
7. The poller releases the Redis lock after the poll.
8. The API subscriber independently stores results in PostgreSQL.

### Config Push (Safe Mode)

Used by template push. **Not** used by the config editor, whose
add/set/remove calls go straight over the binary API with no rollback -- see
`useConfigPanel.ts`.

```
API                                    RouterOS
 │                                        │
 ├──/system backup save──────────────────▶│  pre-push copy on device flash
 ├──sftp: upload script──────────────────▶│
 ├──ssh: enter Safe Mode (Ctrl-X)────────▶│  check for <SAFE>
 ├──estimate actions, refuse if > 100     │
 ├──/import inside Safe Mode─────────────▶│
 │            (wait 60s to settle)        │
 ├──check via a new connection───────────▶│
 ├──reachable:   Ctrl-X, release─────────▶│  changes kept
 └──unreachable: drop the session         │  undo tracked changes
```

Template push saves an unencrypted binary backup on device flash
(`portal-pre-push-<commit>.backup`, kept as the rollback point) and uploads the
script before entering Safe Mode. Once RouterOS confirms Safe Mode,
`SafeModeSession.import_rsc` refuses scripts estimated above 100 actions before
running `/import`. The estimate counts commands, not physical lines. If actual
changes exceed the undo buffer, rollback protection can be lost.

TOD requires explicit import success from RouterOS, then checks a fresh management connection after 60 seconds before committing.
Dropping the session lets RouterOS undo tracked changes. Check the resulting
configuration and services separately.

The API encrypts both backup files with the tenant data key before committing
either to Git. The viewer, change counts, preview and restore share a reader
that decrypts Transit revisions and accepts older plaintext.

Restore and rollback do not use Safe Mode, and both reboot the router
(`app/services/restore_service.py`). RouterOS refuses to import an export over a
running configuration at the first `add` for an object that exists, so:

- **Emergency and automatic rollback** load the binary backup saved before the
  push with `/system backup load`. The file name carries the pre-push commit, so
  a rollback loads that push's backup or nothing. If the file is not on the
  router, nothing is changed and a critical alert is raised.
- **Restore from history** resets the router and runs the stored export on the
  empty configuration (`/system reset-configuration no-defaults=yes
  skip-backup=yes keep-users=yes run-after-reset=...`). First
  `restore_script.management_problems` checks that the export configures TOD's
  address, a route back, the SSH and API services and certificates the router
  still has. A change to firewall sections, bridge filters, bridge NAT or interface
  lists also stops the restore before any reset. The comparison preserves rule order.
  The web client follows a background job with tenant-scoped status in Redis. A reset removes certificates and the SSH
  host key, so both are exported to flash beforehand and the post-reset script
  puts them back before importing. If the import fails, that script loads the
  pre-restore binary backup.

After either, TOD waits for the reboot, checks SSH on the known host key and a
RouterOS API login through the poller (which checks the pinned certificate),
compares the running export with the target, and records `committed`,
`reverted` or `failed` in `config_push_operations`. A restore cannot bring back
what an export omits: users (kept as they are), and passwords and keys RouterOS
hides in exports.

### Authentication (SRP-6a Zero-Knowledge Proof)

```
Browser -> API   POST /api/auth/srp/init
                 email
API -> Browser   session_id, salt, server_public, pbkdf2_salt, hkdf_salt
Browser          Derive the proof using the password and Secret Key
Browser -> API   POST /api/auth/srp/verify?cookie_only=true
                 email, session_id, client_public, client_proof
API -> Browser   server_proof, access_token and session cookies
```

The browser sends its public value and proof together in the second request.
The password and Secret Key remain in the browser during SRP sign-in. Legacy
sign-in sends an email and password to `POST /api/auth/login` for bcrypt
verification. Use HTTPS for both flows.

## Multi-Tenancy Model

- Every data table includes a `tenant_id` column
- PostgreSQL RLS policies filter rows by `current_setting('app.current_tenant')`
- The API sets tenant context (`SET app.current_tenant = ...`) on each database session
- `super_admin` role has NULL `tenant_id` and can access all tenants
- `poller_user` bypasses RLS intentionally (needs cross-tenant device access for polling)
- Tenant isolation is enforced at the database level, not the application level -- even a compromised API cannot leak cross-tenant data through `app_user` connections

## Sites & Sectors

The site management subsystem provides hierarchical device organization for tower-based wireless deployments.

- **Sites**: Named geographic locations (towers, POPs, huts) with optional latitude/longitude coordinates
- **Sectors**: Coverage zones within a site, representing individual antenna faces or radio segments. Each sector belongs to exactly one site and can have one or more devices assigned
- **Device assignment**: Devices are assigned to sectors, inheriting site membership. A device belongs to at most one sector at a time
- **Site health**: Aggregate health status is derived from the devices within a site's sectors -- if any device is down, the site status reflects it

## Wireless Link Discovery

MAC-based automatic detection of AP-to-CPE wireless links.

- **Interface subscriber**: Ingests device interface data from NATS, building a MAC-to-device lookup table
- **Wireless registration subscriber**: Processes per-client wireless registration events, capturing connected MACs and signal data
- **Link discovery subscriber**: Correlates AP registration tables with CPE interface MACs to identify links between managed devices
- **State machine**: Each discovered link transitions through states based on signal quality and reachability:
  - `discovered` -- initial detection, not yet confirmed
  - `active` -- confirmed bidirectional link with acceptable signal
  - `degraded` -- signal below threshold or intermittent connectivity
  - `down` -- link lost (device unreachable or deregistered)
  - `stale` -- no update received within the retention window
- **Automatic pairing**: When an AP's registration table contains a MAC belonging to a managed CPE, a link record is created without manual configuration

## Signal History & Trend Detection

Per-client signal strength tracking with automatic degradation alerting.

- **Signal history**: Records signal strength samples for each wireless client over time, stored in TimescaleDB for efficient time-range queries
- **Trend detection loop** (hourly): Analyzes recent signal history to identify sustained degradation. When a client's signal drops below threshold for a configurable window, the system creates a site alert event with rule type `signal_degradation`. Auto-resolves when signal recovers
- **Retention**: Signal history samples are subject to the same retention cleanup as other time-series data

## Site Alert Rules

Geographic-scoped alerting distinct from per-device alerts.

- **Rule types**: Configurable rules scoped to a site (e.g., "alert when more than N devices are down at site X", signal degradation thresholds)
- **Evaluation loop** (5-minute cycle): Evaluates all enabled site alert rules against current data
- **Hysteresis**: Rules require consecutive hits (default 2) before confirming an alert, preventing flapping from transient conditions
- **Event lifecycle**: Alert events are created when rules trigger and auto-resolved when conditions clear. Manual resolution is also supported
- **Separation from device alerts**: Site alerts operate independently from the per-device alert system, allowing operators to set geographic thresholds without duplicating device-level rules

## Security Layers

| Layer | Mechanism | Purpose |
|-------|-----------|---------|
| **Authentication** | SRP-6a | SRP sign-in sends a proof. Legacy sign-in sends the password to the API over HTTPS. |
| **Key Derivation** | 2SKD (PBKDF2 650K + HKDF + XOR) | Two-secret key derivation from password + secret key |
| **Encryption at Rest** | OpenBao Transit | Envelope encryption for device credentials |
| **Tenant Isolation** | PostgreSQL RLS | Database-level row filtering by tenant_id |
| **Access Control** | JWT + RBAC | Role-based permissions (super_admin, admin, operator, viewer) |
| **Rate Limiting** | Redis-backed | Per IP, 5 logins and 10 refreshes per minute |
| **TLS Certificates** | Internal CA | Certificate management and deployment to RouterOS devices |
| **Security Headers** | Middleware | CSP, SRI hashes on JS bundles, X-Frame-Options, etc. |
| **Secret Validation** | Startup check | Rejects known-insecure defaults in non-dev environments |

## Network Topology

Production uses the `tod` bridge and a separate internal `tod_remote_worker` network. The development override exposes data services on loopback. Production host bindings follow.

| Service | Internal Port | External Port | Protocol |
|---------|--------------|---------------|----------|
| Frontend | 80 | 3000 | HTTP |
| API | 8000 | 8001 | HTTP |
| PostgreSQL | 5432 | Internal only | TCP |
| Redis | 6379 | Internal only | TCP |
| NATS | 4222 | Internal only | TCP |
| NATS Monitor | 8222 | Internal only | HTTP |
| OpenBao | 8200 | Internal only | HTTP |
| WireGuard | 51820 | 51820 | UDP |
| Poller SSH Relay | 8080 | Internal only | HTTP/WebSocket |
| Poller WinBox Tunnels | 49000–49100 | 49000–49100 | TCP (localhost only) |

## File Structure

```
backend/                    FastAPI Python backend
  app/
    main.py                 Application entry point, lifespan, router registration
    config.py               Pydantic Settings configuration
    database.py             SQLAlchemy engines (service + app_user)
    models/                 SQLAlchemy ORM models
    routers/                FastAPI route handlers (33 modules)
    services/               Business logic, NATS subscribers, schedulers
    middleware/              Rate limiting, request ID, security headers
frontend/                   React TypeScript frontend
  src/
    routes/                 TanStack Router file-based routes
    components/             Reusable UI components
    lib/                    API client, crypto, utilities
poller/                     Go microservice for device polling
  main.go                   Entry point
  Dockerfile                Multi-stage build
  internal/
    tunnel/                 WinBox TCP proxy and port pool manager
    sshrelay/               WebSocket-to-SSH bridge for browser terminals
infrastructure/             Deployment configuration
  docker/                   Dockerfiles for api, frontend
  helm/                     Kubernetes Helm charts
  openbao/                  OpenBao init scripts
scripts/                    Database init scripts
docker-compose.yml          Infrastructure services (postgres, redis, nats, openbao, wireguard)
docker-compose.override.yml Application services for dev (api, poller, frontend)
```

## Running the Stack

Use the [installer](../QUICKSTART.md) for a fresh production stack or follow the [upgrade procedure](DEPLOYMENT.md#updating). The default Compose override is for development.

```bash
# Inspect a provisioned production installation
docker compose -f docker-compose.yml -f docker-compose.prod.yml --env-file .env.prod ps -a
```

## Container Memory Limits

| Service | Limit |
|---------|-------|
| PostgreSQL | 512MB |
| API | 512MB |
| Go Poller | 512MB |
| OpenBao | 256MB |
| Redis | 128MB |
| NATS | 384MB |
| WinBox worker | 1GB |
| WireGuard | 128MB |
| Frontend (nginx) | 64MB |
