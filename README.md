# The Other Dude

**Self-hosted MikroTik fleet management.**

> **Warning**
> This software is in active development and testing. It is **not yet ready for production use**. APIs, database schemas, and features may change without notice. Use at your own risk.

TOD is a multi-tenant platform for managing RouterOS devices at scale. It replaces
the chaos of juggling WinBox sessions and SSH terminals across hundreds of routers
with a single, centralized web interface -- fleet visibility, configuration management,
real-time monitoring, and role-based access control, all self-hosted on your infrastructure.

## 9.15.4

WireGuard can now retry a recently authenticated peer after a restart. **System Health → Infrastructure** shows handshake age and recovery attempts, even without Prometheus. See [WireGuard recovery and offline alerts](docs/9.15/README.md#wireguard-recovery-in-9153).

[AI Agent Access](docs/API.md#ai-agent-access) explains how to issue a scoped key, enroll devices with a saved profile and revoke access. Check the [API key permissions](docs/9.15/api-key-routes.md) before upgrading existing integrations.

[Follow the illustrated walkthrough](docs/9.15/screenshots.md) to review a device list, import maps from The Dude, monitor downstream devices over WireGuard and forecast capacity. The [setup guide](docs/9.15/README.md) covers local conversion, optional RKS search and SSH key access to the terminal.

System administrators can open **System Health** in Beacon or Sonar to monitor the API and poller across organizations. [Enable the Prometheus overlay](docs/DEPLOYMENT.md#monitoring-optional) with the API and frontend built from this branch. TOD has retired bundled Grafana. The three dashboard files remain available for external Grafana installations.

Open **Fleet Health** for organization-level coverage, backup verification, baseline drift and dependency-aware incidents. System administrators can run [upgrade checks and download aggregate diagnostics](docs/DEPLOYMENT.md#915-branch-upgrade-rehearsal) without Prometheus. Run migrations through schema 051 before starting the API. See [notification settings](docs/CONFIGURATION.md#system-notifications-915) and the [9.15 roadmap](docs/ROADMAP.md).

## Backup compatibility

Preview and Restore decrypt Git exports before use. If OpenBao cannot encrypt both backup files, the job stops before writing to Git. Check older copies for plaintext.

If you used bundled Grafana, [stop the old container and back up its data before upgrading](docs/DEPLOYMENT.md#monitoring-optional).

The [operations workspace](docs/USER-GUIDE.md#operations-workspace) adds Line map, Shift log and Scope. Beacon and Sonar share the same layout in the portal and on the website. See the [design and review notes](docs/DESIGN.md).

---

## Key Features

- **Fleet Management** -- Dashboard with device health, uptime sparklines, virtual-scrolled fleet table, geographic map, and subnet discovery.
- **Configuration pushes** — Template pushes require RouterOS to confirm a successful import and pass a fresh connection check before commit. TOD refuses imports estimated above 100 Safe Mode actions. Direct edits bypass Safe Mode. Restore and rollback reboot the router.
- **Real-Time Monitoring** -- Live CPU, memory, disk, and interface traffic via Server-Sent Events backed by NATS JetStream. Configurable alert rules with email, webhook, and Slack notifications.
- **Authentication** — SRP sign-in sends a proof. The legacy sign-in endpoint receives an email and password. Use HTTPS for both.
- **Multi-Tenant with PostgreSQL RLS** -- Full organization isolation enforced at the database layer. Four roles: super_admin, admin, operator, viewer.
- **Internal certificate authority** — Issue and deploy device certificates over SFTP. Select CA Verified to require certificate verification. Plain API requires an explicit choice.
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
| Poller | Go 1.26, go-routeros/v3, pgx/v5, nats.go |
| Database | PostgreSQL 17 + TimescaleDB, Row-Level Security |
| Cache / Locks | Redis 7 |
| Message Bus | NATS with JetStream |
| KMS | OpenBao (Transit secret engine) |
| VPN | WireGuard |
| Auth | SRP-6a (zero-knowledge), JWT |
| Reports | Jinja2 + WeasyPrint |

---

**Upgrading to 9.15.4?** Follow the [upgrade guide](docs/DEPLOYMENT.md#updating). Sites on 9.12.4 through 9.15.3 can keep their existing storage. Older releases require additional migration steps. Scheduled SSH backups skip SNMP devices while monitoring continues.

## Quick Start

For a new install, use Git, Python 3.10+ and Docker with BuildKit and Compose v2. The wizard can pull the four application images. It builds missing PostgreSQL, Redis, OpenBao and WireGuard images locally. See [build requirements and offline installs](docs/DEPLOYMENT.md#dependency-images).

```bash
# Clone and run the setup wizard
git clone --branch v9.15.4 --depth 1 https://github.com/staack/the-other-dude.git && cd the-other-dude
python3 setup.py
```

On fresh installs, the wizard stores the generated admin password as `FIRST_ADMIN_PASSWORD` in the protected `.env.prod`. Retrieve it privately. Configure HTTPS before signing in. A proxy selection writes an inactive draft to `proxy-drafts/` with loopback upstreams. Review the [web server instructions](https://theotherdude.net/docs.html#web-server) and [copyable agent tasks](https://theotherdude.net/agents/).

The setup wizard guides you through these steps.

- Pre-flight checks (Docker, ports, RAM)
- Database password configuration
- Cryptographic key generation (JWT, encryption)
- Admin account creation
- SMTP configuration (optional)
- Domain and optional reverse proxy draft (Caddy, nginx, Apache, HAProxy, Traefik)
- Optional anonymous telemetry (opt-in, disabled by default)
- OpenBao (KMS) bootstrap
- Docker image builds
- Stack startup and health checks

For CI/CD or headless servers, pass `--non-interactive` with the required flags:

```bash
python3 setup.py --non-interactive \
    --generate-postgres-password \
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

Self-hosted production use is free through 250 managed devices.
Deployments exceeding 250 managed devices require a commercial license. Offering
the Licensed Work as a hosted or managed service (SaaS) to third parties requires a
separate commercial agreement at any device count. See the LICENSE file for full terms.

For commercial licensing inquiries: [license@theotherdude.net](mailto:license@theotherdude.net)

For support: [support@theotherdude.net](mailto:support@theotherdude.net) — support inquiries are best-effort unless covered by a support license.

---

## The Name

"The Other Dude" -- because every network team needs one. When the network is down at 2 AM
and someone has to fix it, TOD is the other dude on the job. The Big Lebowski inspired,
the rug really ties the room together.
