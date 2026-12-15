# The Other Dude

**Self-hosted MikroTik fleet management.**

> **Warning**
> This software is in active development and testing. It is **not yet ready for production use**. APIs, database schemas, and features may change without notice. Use at your own risk.

TOD is a multi-tenant platform for managing RouterOS devices at scale. It replaces
the chaos of juggling WinBox sessions and SSH terminals across hundreds of routers
with a single, centralized web interface -- fleet visibility, configuration management,
real-time monitoring, and zero-knowledge security, all self-hosted on your infrastructure.

## 9.13 development preview

The [operations workspace](docs/USER-GUIDE.md#operations-preview) adds Line map, Shift log and Scope. Beacon and Sonar share the same layout in the portal and on the website. See the [design and review notes](docs/DESIGN.md). The installation commands below still target the released version.

---

## Key Features

- **Fleet Management** -- Dashboard with device health, uptime sparklines, virtual-scrolled fleet table, geographic map, and subnet discovery.
- **Configuration Push with Safe-Mode Rollback** -- Config restores and template pushes are applied inside a RouterOS safe-mode session: if the device stops answering, the router reverts the change itself, without rebooting. Batch config, templates, and git-backed version history with one-click restore. (Direct edits in the config editor are applied immediately and are not rolled back automatically.)
- **Real-Time Monitoring** -- Live CPU, memory, disk, and interface traffic via Server-Sent Events backed by NATS JetStream. Configurable alert rules with email, webhook, and Slack notifications.
- **Zero-Knowledge Security** -- 1Password-style architecture. SRP-6a authentication (server never sees your password), per-tenant envelope encryption via Transit KMS, Emergency Kit export.
- **Multi-Tenant with PostgreSQL RLS** -- Full organization isolation enforced at the database layer. Four roles: super_admin, admin, operator, viewer.
- **Internal Certificate Authority** -- Issue and deploy TLS certificates to RouterOS devices via SFTP. Three-tier TLS fallback for maximum compatibility.
- **Remote Access** -- WinBox TCP tunnels and browser-based SSH terminal for managing devices behind NAT. One-click connection through the WireGuard VPN overlay.
- **WireGuard VPN Onboarding** -- Create device + VPN peer in one transaction. Generates ready-to-paste RouterOS commands for devices behind NAT.
- **PDF Reports** -- Fleet summary, device detail, security audit, and performance reports generated server-side.
- **Command Palette UX** -- Cmd+K quick navigation, keyboard shortcuts, dark/light mode, smooth page transitions, and skeleton loaders throughout.

---

## Architecture

```
Routers
   ↓
Pollers (Go)
   ↓
NATS Event Bus
   ↓
API + TimescaleDB
   ↓
Web UI
```

---

## Tech Stack

| Layer | Technology |
|-------|------------|
| Frontend | React 19, TanStack Router + Query, Tailwind CSS, Vite |
| Backend | Python 3.12, FastAPI, SQLAlchemy 2.0 async, asyncpg |
| Poller | Go 1.25, go-routeros/v3, pgx/v5, nats.go |
| Database | PostgreSQL 17 + TimescaleDB, Row-Level Security |
| Cache / Locks | Redis 7 |
| Message Bus | NATS with JetStream |
| KMS | OpenBao (Transit secret engine) |
| VPN | WireGuard |
| Auth | SRP-6a (zero-knowledge), JWT |
| Reports | Jinja2 + WeasyPrint |

---

**Upgrading to 9.12.5?** Follow the [upgrade guide](docs/DEPLOYMENT.md#updating). Sites on 9.12.4 can keep their existing storage. Older releases require additional migration steps. Scheduled SSH backups now skip SNMP devices while monitoring continues.

## Quick Start

For a new install, use Git, Python 3.10+ and Docker with BuildKit and Compose v2. The wizard can pull the four application images. It builds missing PostgreSQL, Redis and OpenBao images locally. See [build requirements and offline installs](docs/DEPLOYMENT.md#dependency-images).

```bash
# Clone and run the setup wizard
git clone --branch v9.12.5 --depth 1 https://github.com/staack/the-other-dude.git && cd the-other-dude
python3 setup.py
```

The setup wizard handles everything interactively:

- Pre-flight checks (Docker, ports, RAM)
- Database password configuration
- Cryptographic key generation (JWT, encryption)
- Admin account creation
- SMTP configuration (optional)
- Domain and reverse proxy setup (Caddy, nginx, Apache, HAProxy, Traefik)
- Optional anonymous telemetry (opt-in, disabled by default)
- OpenBao (KMS) bootstrap
- Docker image builds
- Stack startup and health checks

For CI/CD or headless servers, pass `--non-interactive` with the required flags:

```bash
python3 setup.py --non-interactive \
    --postgres-password "$TOD_INSTALL_DB_PASSWORD" \
    --domain tod.example.com \
    --admin-email admin@example.com \
    --no-telemetry --yes
```

On first launch, the web UI walks you through enrolling your Secret Key, adding your
first organization, and onboarding your first device.

---

## Documentation

Full documentation is available at [theotherdude.net](https://theotherdude.net).

See the documentation site for screenshots and feature walkthroughs.

See [Firmware upgrades](docs/FIRMWARE.md) for automatic extra-package downloads, cache setup and upgrade limits.

---

## License

[Business Source License 1.1](LICENSE)

Free for self-hosted production use managing up to 250 devices with no limitations.
Deployments exceeding 250 managed devices require a commercial license. Offering
the Licensed Work as a hosted or managed service (SaaS) to third parties requires a
separate commercial agreement. See the LICENSE file for full terms.

For commercial licensing inquiries: [license@theotherdude.net](mailto:license@theotherdude.net)

For support: [support@theotherdude.net](mailto:support@theotherdude.net) — support inquiries are best-effort unless covered by a support license.

---

## The Name

"The Other Dude" -- because every network team needs one. When the network is down at 2 AM
and someone has to fix it, TOD is the other dude on the job. The Big Lebowski inspired,
the rug really ties the room together.
