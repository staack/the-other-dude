# The Other Dude

**Fleet management platform for MikroTik RouterOS.**

Monitor routers, detect configuration drift, manage backups, and safely push configuration changes across hundreds of devices. Built for network engineers and service providers managing MikroTik fleets.

The Other Dude is a self-hosted, multi-tenant platform (one installation serves multiple organizations, each with fully isolated data) that gives you centralized visibility, configuration management, real-time monitoring, and role-based access control across your entire MikroTik fleet -- from a single pane of glass.

## 9.15.4

WireGuard can now retry a recently authenticated peer after a restart. **System Health → Infrastructure** shows handshake age and recovery attempts, even without Prometheus. See [WireGuard recovery and offline alerts](9.15/README.md#wireguard-recovery-in-9153).

[AI Agent Access](API.md#ai-agent-access) explains how to issue a scoped key, enroll devices with a saved profile and revoke access. Check the [API key permissions](9.15/api-key-routes.md) before upgrading existing integrations.

[Follow the illustrated walkthrough](9.15/screenshots.md) to review a device list, import maps from The Dude, monitor downstream devices over WireGuard and forecast capacity. The [setup guide](9.15/README.md) covers local conversion, optional RKS search and SSH key access to the terminal.

## Backup compatibility

Preview and Restore decrypt Git exports before use. If OpenBao cannot encrypt both backup files, the job stops before writing to Git. Check older copies for plaintext.

The [operations workspace](USER-GUIDE.md#operations-workspace) adds Line map, Shift log and Scope. Beacon and Sonar share the same layout in the portal and on the website. See the [design and review notes](DESIGN.md).

---

## Features

### Highlights

- **Router Fleet Monitoring** -- Real-time CPU, memory, disk, traffic, and wireless metrics across every device. Configurable alerts with email, Slack, and webhook notifications.
- **Configuration Drift Detection** -- Automated config snapshots with full version history and side-by-side diffs. Know when configs change and what changed.
- **Configuration pushes** — Template pushes require RouterOS to confirm a successful import and pass a fresh connection check before commit. TOD refuses imports estimated above 100 Safe Mode actions. Direct edits bypass Safe Mode. Restore and rollback reboot the router.
- **Backup management** — Compare revisions and import a compatible text export. [Check restore limits](website/docs/mikrotik-backup-solution.html#restore) before recovery.
- **Network Topology Visibility** -- Interactive topology map showing device interconnections and shared subnets.

---

### Fleet

- **Dashboard** -- At-a-glance fleet health with device counts, uptime sparklines, status breakdowns per organization, and an "APs Needing Attention" card highlighting wireless issues.
- **Device Management** -- Detailed device pages with system info, interfaces, routes, firewall rules, DHCP leases, and real-time resource metrics.
- **Fleet Table** -- Virtual-scrolled table that handles hundreds of devices without breaking a sweat.
- **Tower & Site Management** -- Organize devices by physical location. Sites represent towers or equipment rooms; sectors subdivide them by antenna direction with azimuth bearings. Health grid shows per-device CPU, memory, and uptime at a glance.
- **Wireless Link Discovery** -- Automatic AP-to-CPE link detection with real-time signal strength, CCQ, TX/RX rates, and a five-state health model (discovered, active, degraded, down, stale).
- **Signal History & Trend Detection** -- Per-client signal history charts with min/avg/max trends over 24-hour, 7-day, and 30-day windows. Color-banded thresholds highlight degradation at a glance.
- **Site-Level Alert Rules** -- Threshold-based alerts scoped to sites and sectors: device offline percentage, sector signal average, client drop detection, and signal degradation.
- **Fleet Map** -- Geographic map with status-colored markers and automatic clustering. Cluster colors reflect aggregate device health across a region.
- **Subnet Scanner** -- Discover new RouterOS devices on your network and onboard them in clicks.

### Configuration

- **Config Editor** -- Browse and edit RouterOS configuration sections with a structured command interface. Edits are applied directly to the device; for automatic rollback, use a template push under Safe Mode. A history restore resets and reboots the router.
- **Batch Config** -- Applies one config-editor change to each selected device in turn. This uses the config editor's path, *not* the template path: no pre-push backup, no safe mode, no automatic rollback, and it does not stop when a device fails. A change that breaks reachability lands on every device you selected and is reverted on none. Prefer a template push for anything that could affect the management path.
- **Bulk Commands** -- Execute arbitrary RouterOS commands across device groups.
- **Templates** -- Reusable configuration templates with variable substitution.
- **Simple Config** -- A Linksys/Ubiquiti-style simplified interface covering Internet, LAN/DHCP, WiFi, Port Forwarding, Firewall, DNS, and System settings. No RouterOS CLI knowledge required.
- **Config Backup & Diff** -- Git-backed configuration storage with full version history and side-by-side diffs. Restore any previous configuration; a restore resets and reboots the router.

### Monitoring

- **Network Topology** -- Interactive topology map showing device interconnections and shared subnets.
- **Real-Time Metrics** -- Live CPU, memory, disk, interface traffic, and wireless stats (client count, signal strength, CCQ (Client Connection Quality)) streamed in real time.
- **Alert Rules** -- Configurable threshold-based alerts for any metric (CPU > 90%, signal < -75 dBm, CCQ < 60%, interface down, uptime reset, etc.). Default wireless alert rules are seeded automatically for new tenants.
- **Notification Channels** -- Route alerts to email, webhooks, or Slack.
- **Audit Trail** -- Immutable log of every action taken in the portal, with user attribution and exportable records.
- **Transparency Dashboard** -- KMS (Key Management Service) access event monitoring for tenant admins (who accessed what encryption keys, when).
- **Reports** -- Generate PDF reports (fleet summary, device detail, security audit, performance) with Jinja2 + WeasyPrint.

### Security

- **Zero-Knowledge Architecture** -- 1Password-style hybrid design. SRP-6a uses a proof. Legacy sign-in sends the password to TOD over HTTPS. Two-secret key derivation ensures neither a stolen password nor a compromised database alone can expose your account.
- **Secret Key** -- A unique Secret Key (format `A3-XXXXXX`) generated at enrollment. Export it as an Emergency Kit PDF — you need it to log in from new devices.
- **OpenBao KMS** -- Per-tenant envelope encryption via Transit secret engine.
- **Internal Certificate Authority** -- Issue and deploy TLS certificates to RouterOS devices via SFTP. Automatic TLS fallback for devices that haven't yet been issued a certificate.
- **WireGuard VPN** -- Manage WireGuard tunnels for secure device access across NAT boundaries.
- **Credential Encryption** -- AES-256-GCM (Fernet) encryption of all stored device credentials at rest.
- **RBAC** (Role-Based Access Control) -- Four roles: `super_admin`, `admin`, `operator`, `viewer`. Database-level tenant isolation ensures one organization's data cannot bleed into another's.

### Administration

- **Multi-Tenancy** -- Full organization isolation with PostgreSQL RLS. Super admins manage all tenants; tenant admins see only their own devices and users.
- **User Management** -- Per-tenant user administration with role assignment.
- **API Keys** -- Generate API keys (prefixed `mktp_`) for automation and integrations. Keys are shown only once at creation.
- **Firmware Management** -- Track RouterOS versions across your fleet, plan upgrades, and push firmware updates.
- **Maintenance Windows** -- Schedule maintenance periods with automatic alert suppression.
- **Setup Wizard** -- Guided 3-step onboarding for first-time deployment. Supports `--non-interactive` mode for headless and CI/CD environments.

### UX

- **Command Palette** -- `Cmd+K` / `Ctrl+K` quick navigation (cmdk).
- **Keyboard Shortcuts** -- Vim-style sequence shortcuts (`g d` for dashboard, `g t` for topology, `[` to toggle sidebar).
- **Dark / Light Mode** -- Class-based theming with flicker-free initialization.
- **Page Transitions** -- Smooth route transitions with Framer Motion.
- **Skeleton Loaders** -- Shimmer-gradient loading states throughout the UI.

---

## Architecture

```
                         +-----------+
                         |  Frontend |
                         | React/nginx|
                         +-----+-----+
                               |
                          /api/ proxy
                               |
                         +-----v-----+
                         |    API    |
                         |  FastAPI  |
                         +--+--+--+--+
                            |  |  |
              +-------------+  |  +--------------+
              |                |                 |
        +-----v------+  +-----v-----+   +-------v-------+
        | PostgreSQL  |  |   Redis   |   |     NATS      |
        | TimescaleDB |  |  (locks,  |   |  JetStream    |
        |   (RLS)     |  |  caching) |   |  (pub/sub)    |
        +-----^------+  +-----^-----+   +-------^-------+
              |                |                 |
        +-----+-------+-------+---------+-------+
        |             Poller (Go)                |
        |  Polls RouterOS devices via binary API |
        |        port 8729 TLS                   |
        +----------------------------------------+
              |
     +--------v---------+
     |  RouterOS Fleet   |
     |  (your devices)   |
     +-------------------+
```

- **Frontend** serves the React SPA via nginx and proxies `/api/` to the backend.
- **API** handles all business logic, authentication, and database access with RLS-enforced tenant isolation.
- **Poller** is a Go microservice that polls RouterOS devices on a configurable interval using the RouterOS binary API, publishing results to NATS and persisting to PostgreSQL.
- **PostgreSQL + TimescaleDB** stores all relational data with hypertables for time-series metrics (efficient timestamped data storage).
- **Redis** provides distributed locks (one poller per device) and rate limiting.
- **NATS JetStream** delivers real-time events from the poller to the API and browser.
- **OpenBao** provides Transit secret engine for per-tenant envelope encryption (each organization's data encrypted under its own key).

---

## Tech Stack

| Layer | Technology |
|-------|-----------|
| Frontend | React 19, TanStack Router + Query, Tailwind CSS 3.4, Vite, Framer Motion |
| Backend | Python 3.12, FastAPI 0.115, SQLAlchemy 2.0 async, asyncpg, Pydantic v2 |
| Poller | Go 1.26, go-routeros/v3, pgx/v5, nats.go |
| Database | PostgreSQL 17 + TimescaleDB 2.32, Row-Level Security |
| Cache | Redis 7 |
| Message Bus | NATS with JetStream |
| KMS | OpenBao 2.7.3 (Transit secret engine) |
| VPN | WireGuard |
| Auth | SRP-6a (zero-knowledge password auth), JWT session tokens |
| Reports | Jinja2 + WeasyPrint (PDF generation) |
| Containerization | Docker Compose (dev, staging, production profiles) |

---

## Quick Start

New installations need Git, Python 3.10+ and Docker with BuildKit and Compose v2. The [Quick Start Guide](../QUICKSTART.md) covers local dependency builds. For existing installations, follow the [upgrade guide](DEPLOYMENT.md#updating) before starting new services.

```bash
# Clone and run the setup wizard
git clone --branch v9.15.4 --depth 1 https://github.com/staack/the-other-dude.git
cd the-other-dude
python3 setup.py
```

On fresh installs, the wizard stores the generated admin password as `FIRST_ADMIN_PASSWORD` in the protected `.env.prod`. Retrieve it privately. Configure HTTPS before signing in. A proxy selection writes an inactive draft to `proxy-drafts/` with loopback upstreams. Review the [web server instructions](https://theotherdude.net/docs.html#web-server) and [copyable agent tasks](https://theotherdude.net/agents/).

The setup wizard configures your database, generates encryption keys, initializes the secret management service (OpenBao), creates an optional reverse proxy draft, builds the Docker images, and starts everything. No manual `.env` editing required.

For CI/CD pipelines or headless servers, the wizard supports non-interactive mode:

```bash
python3 setup.py --non-interactive \
    --generate-postgres-password \
    --domain tod.example.com \
    --admin-email admin@example.com \
    --no-telemetry --yes
```

Available flags: `--non-interactive`, `--generate-postgres-password`, `--postgres-password`, `--admin-email`, `--admin-password`, `--domain`, `--smtp-host`, `--smtp-port`, `--smtp-user`, `--smtp-password`, `--smtp-from`, `--smtp-tls`, `--no-smtp-tls`, `--proxy caddy|nginx|apache|haproxy|traefik|skip`, `--telemetry`, `--no-telemetry`, `--yes`/`-y`. The wizard also handles EOFError gracefully when stdin is not a TTY.

Three environment profiles are available:

| Environment | Frontend | API | Notes |
|-------------|----------|-----|-------|
| Dev | `localhost:3000` | `localhost:8001` | Hot-reload, volume-mounted source |
| Staging | `localhost:3080` | `localhost:8081` | Built images, staging secrets |
| Production | `localhost:3000` | `localhost:8001` | Gunicorn workers, log rotation |

---

## Documentation

| Document | Description |
|----------|-------------|
| [Quick Start](../QUICKSTART.md) | Install and verify a new stack |
| [Deployment Guide](DEPLOYMENT.md) | Production deployment, TLS, backups |
| [Architecture](ARCHITECTURE.md) | System design, data flows, multi-tenancy |
| [Security Model](SECURITY.md) | Zero-knowledge auth, encryption, RLS, RBAC |
| [User Guide](USER-GUIDE.md) | End-user guide for all features |
| [API Reference](API.md) | REST API endpoints and authentication |
| [Configuration](CONFIGURATION.md) | Environment variables and tuning |

---

## Screenshots

See the [documentation site](https://theotherdude.net) for screenshots.

---

## Project Structure

```
backend/            Python FastAPI backend
frontend/           React TypeScript frontend
poller/             Go microservice for device polling
infrastructure/     Helm charts, Dockerfiles, OpenBao init
docs/               Documentation
docker-compose.yml  Base compose (infrastructure services)
docker-compose.override.yml   Dev overrides (hot-reload)
docker-compose.staging.yml    Staging profile
docker-compose.prod.yml       Production profile
docker-compose.observability.yml  Prometheus and native System Health (external Grafana files included)
```

---

## License

Business Source License 1.1. Self-hosted production use is free through 250 managed devices. Hosted or managed services for third parties require a separate agreement at any device count.

## Development plans

[9.15 development guide](9.15/README.md) · [Roadmap](ROADMAP.md) · The Dude import, RKS integration, a terminal user interface (TUI) and capacity forecasting.

## Maintaining agent instructions

Edit the task definitions in `scripts/build_agent_docs.py`. The manual uses paired HTML comments to place each task. Run `python3 scripts/build_agent_docs.py` after changing the release version, tasks, guide articles, deployment instructions or manual. Commit the regenerated manual, task index, versioned text files and both text exports. Run `python3 scripts/build_agent_docs.py --check` to catch stale copies. Keep prior version directories available for existing installations. For proxy changes see the [isolated smoke test](../infrastructure/reverse-proxy-examples/README.md#verification).
