# TOD - The Other Dude — Deployment Guide

## Overview

TOD (The Other Dude) is a containerized fleet management platform for RouterOS devices. This guide covers Docker Compose deployment for production environments.

### Architecture

- **Backend API** (Python/FastAPI) -- REST API with JWT authentication and PostgreSQL RLS
- **Go Poller** -- Polls RouterOS devices via binary API, publishes events to NATS
- **Frontend** (React/nginx) -- Single-page application served by nginx (dynamic DNS resolver prevents 502 errors after API container restarts)
- **PostgreSQL + TimescaleDB** -- Primary database with time-series extensions
- **Redis** -- Distributed locking and rate limiting
- **NATS JetStream** -- Message bus for device events
- **OpenBao** -- Secrets management (Transit encryption for credentials, config backups, audit logs)
- **WireGuard** -- VPN gateway for isolated device networks
- **WinBox Worker** -- Xpra-based container for browser WinBox sessions (runs on linux/amd64, 1GB memory limit)

## Prerequisites

- Git, Python 3.10+ for setup, Docker Engine 24+ with BuildKit and Docker Compose v2
- At least 4GB RAM (2GB absolute minimum -- builds are memory-intensive)
- External SSD or fast storage recommended for Docker volumes
- Network access to RouterOS devices on ports 8728 (API) and 8729 (API-SSL)

## Quick Start

### Automated Setup (Recommended)

For a **new installation**, the setup wizard generates credentials, prepares local dependency images and initializes storage. Existing installations must follow [Updating](#updating) first. Budget time for the [local builds](#dependency-images) even with prebuilt application images.

```bash
git clone --branch v9.15.4 --depth 1 https://github.com/staack/the-other-dude.git tod
cd tod
python3 setup.py
```

On fresh installs, the wizard stores the generated admin password as `FIRST_ADMIN_PASSWORD` in the protected `.env.prod`. Retrieve it privately. Configure HTTPS before signing in. A proxy selection writes an inactive draft to `proxy-drafts/` with loopback upstreams. Review the [web server instructions](https://theotherdude.net/docs.html#web-server) and [copyable agent tasks](https://theotherdude.net/agents/).

For CI/CD pipelines or headless servers, the wizard supports non-interactive mode:

```bash
python3 setup.py --non-interactive \
    --generate-postgres-password \
    --domain tod.example.com \
    --admin-email admin@example.com \
    --no-telemetry --yes
```

Available flags: `--non-interactive`, `--generate-postgres-password`, `--postgres-password`, `--admin-email`, `--admin-password`, `--domain`, `--smtp-host`, `--smtp-port`, `--smtp-user`, `--smtp-password`, `--smtp-from`, `--smtp-tls`, `--no-smtp-tls`, `--proxy caddy|nginx|apache|haproxy|traefik|skip`, `--telemetry`, `--no-telemetry`, `--yes`/`-y`. The wizard also handles EOFError gracefully when stdin is not a TTY.

### Custom installations

Use `python3 setup.py --help` to review the options for unattended installs. Supply secret values through protected provisioning. Never commit the generated `.env.prod`, its backups or the SQL containing database passwords.

If you maintain your own provisioning, match these installer steps.

1. Prepare the [dependency images](#dependency-images) and a protected environment file. Use the same Compose project name for every command.
2. On a new database, provision separate migration, runtime, tenant and poller credentials. Match the initial SQL to the URLs below. Use the [installer-owned SQL directory](#existing-timescaledb-and-openbao-installations) and a read-only file mount.
3. Initialize only an empty new OpenBao store. Complete the bootstrap credential handoff and protect the unseal key before starting clients. For an existing store, preserve its keys and follow the offline migration instructions.
4. Run the migration service before the API. Check the migration exit status and verify API readiness, polling and a backup restore.

### Verify a production installation

```bash
docker compose -f docker-compose.yml -f docker-compose.prod.yml --env-file .env.prod ps -a
curl -fsS http://localhost:8001/health
curl -fsS http://localhost:8001/health/ready
```

The frontend listens on host port 3000 and the API on 8001. Restrict direct access and use your HTTPS reverse proxy for sign-in.

## Environment Configuration

### Required Variables

| Variable | Description | Example |
|----------|-------------|---------|
| `ENVIRONMENT` | Deployment environment | `production` |
| `JWT_SECRET_KEY` | JWT signing secret (min 32 chars) | `<generated>` |
| `CREDENTIAL_ENCRYPTION_KEY` | AES-256 key for device credentials (base64) | `<generated>` |
| `POSTGRES_PASSWORD` | PostgreSQL superuser password | `<strong-password>` |
| `DATABASE_URL` | Schema owner for the migration job | `<migration URL>` |
| `TOD_SERVICE_DATABASE_URL` | Separate runtime login for shared API jobs | `<service URL>` |
| `APP_USER_DATABASE_URL` / `POLLER_DATABASE_URL` | Tenant API and poller connections | `<separate URLs>` |
| `NATS_API_PASSWORD` / `NATS_POLLER_PASSWORD` | Distinct URL-safe messaging secrets | `<generated>` |
| `OPENBAO_TOKEN` / `BAO_UNSEAL_KEY` | Protected bootstrap and recovery material | `<installer-managed>` |
| `FIRST_ADMIN_EMAIL` | Initial admin account email | `admin@example.com` |
| `FIRST_ADMIN_PASSWORD` | Initial admin account password | `<strong-password>` |
| `WINBOX_WORKER_TOKEN` | Shared secret between the API and the WinBox worker (same value for both) | `<generated>` |

When a release adds a required variable, existing installs can add it without editing by hand:

```bash
python3 scripts/upgrade_env.py          # appends what is missing to .env.prod, backs the file up first
```

### Optional Variables

| Variable | Default | Description |
|----------|---------|-------------|
| `GUNICORN_WORKERS` | `2` | API worker process count |
| `DB_POOL_SIZE` | `5` | App database connection pool size |
| `DB_MAX_OVERFLOW` | `5` | Max overflow connections above pool |
| `DB_ADMIN_POOL_SIZE` | `2` | Admin database connection pool size |
| `DB_ADMIN_MAX_OVERFLOW` | `3` | Admin max overflow connections |
| `POLL_INTERVAL_SECONDS` | `60` | Device polling interval |
| `CONNECTION_TIMEOUT_SECONDS` | `10` | RouterOS connection timeout |
| `COMMAND_TIMEOUT_SECONDS` | `30` | RouterOS per-command timeout |
| `CIRCUIT_BREAKER_MAX_FAILURES` | `5` | Consecutive failures before backoff |
| `CIRCUIT_BREAKER_BASE_BACKOFF_SECONDS` | `30` | Initial backoff duration |
| `CIRCUIT_BREAKER_MAX_BACKOFF_SECONDS` | `900` | Maximum backoff (15 min) |
| `LOG_LEVEL` | `info` | Logging verbosity (`debug`/`info`/`warn`/`error`) |
| `CORS_ORIGINS` | `http://localhost:3000` | Comma-separated CORS origins |
| `TUNNEL_PORT_MIN` | `49000` | Start of WinBox tunnel port range |
| `TUNNEL_PORT_MAX` | `49100` | End of WinBox tunnel port range |
| `TUNNEL_IDLE_TIMEOUT` | `300` | WinBox tunnel idle timeout (seconds) |
| `SSH_RELAY_PORT` | `8080` | SSH relay HTTP server port |
| `SSH_IDLE_TIMEOUT` | `900` | SSH session idle timeout (seconds) |
| `SSH_MAX_SESSIONS` | `200` | Maximum concurrent SSH sessions |
| `SSH_MAX_PER_USER` | `10` | Maximum SSH sessions per user |
| `SSH_MAX_PER_DEVICE` | `20` | Maximum SSH sessions per device |

### Security Notes

- **Never use default secrets in production.** The application refuses to start if it detects known insecure defaults (like the dev JWT secret) in non-dev environments.
- **Credential encryption key** is used to encrypt RouterOS device passwords at rest. Losing this key means re-entering all device credentials.
- **CORS_ORIGINS** should be set to your actual domain in production.
- **RLS enforcement**: The app_user database role enforces row-level security. Tenants cannot access each other's data even with a compromised JWT.

## Storage Configuration

Most state is bind-mounted to the host filesystem under `./docker-data/`. Default locations are configured in `docker-compose.yml`:

- **PostgreSQL data**: `./docker-data/postgres`
- **Redis data**: `./docker-data/redis`
- **NATS data**: `./docker-data/nats`
- **Git store (config backups)**: `./docker-data/git-store`
- **Firmware cache**: `./docker-data/firmware-cache` (downloaded RouterOS firmware packages)

### Firmware cache in 9.11.0

The production API service in `docker-compose.prod.yml` mounts `./docker-data/firmware-cache:/data/firmware-cache`. The directory must be writable by container UID 1001; the installer creates it with that ownership. It stores main NPKs and extra-package archives.

Existing installations must update the Compose files from v9.11.0 and recreate the API container using their existing Compose and environment files. Pulling images alone does not add the mount. See [Firmware upgrades](FIRMWARE.md) for automatic package downloads and upgrade limits.

### OpenBao storage

Upgrade the API, poller, OpenBao startup script and Compose files together. Older application images cannot read the new token files. Back up the original environment and storage before recreating services. Keep the same Compose project name and volume names. Never start an existing deployment with blank credentials. The production and staging pollers now require a dedicated `POLLER_DATABASE_URL`.

On a fresh production installation, setup.py reads the initial credentials through a private file on the OpenBao-only `bao_bootstrap` volume. It atomically saves the pair to the owner-only `.env.prod`, recreates OpenBao and checks health before removing the file. On failure retain both volumes and retry setup. Do not paste keys into tickets or logs. For manual development or staging, capture `docker compose exec -T openbao cat /run/tod-bootstrap/init.json` directly into a protected secret store using the matching Compose options. Save `root_token` as `OPENBAO_TOKEN` and the first `unseal_keys_b64` entry as `BAO_UNSEAL_KEY` in the protected environment file. Verify a healthy recreation using that file before removing the handoff from the OpenBao container.

The API and poller mount separate read-only token volumes. OpenBao issues 24-hour service tokens at startup and refreshes them every six hours. Investigate refresh failures immediately. These identities can access tenant keys across the fleet within their policies. Application authorization still enforces tenant boundaries. Docker administrators can read the volumes and container environment. Restrict access to Docker, environment backups and historical logs. If credentials may have been exposed, arrange controlled rotation with a tested recovery path. The Compose OpenBao listener uses HTTP, so keep it on a trusted private network.

Preserve this volume during every upgrade:

- **OpenBao data**: the `openbao_data` **named Docker volume**, not a bind mount

That volume holds the Transit encryption keys. Device credentials, credential
profiles, config backup contents and audit log detail bodies are all stored as
ciphertext that only those keys can open, and the keys cannot be exported
through the Transit API — copying the storage is the only way to back them up.
Because it is a named volume rather than a bind mount, **`docker compose down -v`
and `docker volume prune` both destroy it** while leaving the database and the
git store fully intact on disk and permanently unreadable. See
[Data Loss Failure Modes](#data-loss-failure-modes).

To change storage locations, edit the volume mounts in `docker-compose.yml`.

## Resource Limits

Container memory limits are set in the base and production Compose files to prevent OOM crashes:

| Service | Memory Limit |
|---------|-------------|
| PostgreSQL | 512MB |
| Redis | 128MB |
| NATS | 384MB |
| API | 512MB |
| Poller | 512MB |
| Frontend | 64MB |
| OpenBao | 256MB |
| WireGuard | 128MB |
| WinBox Worker | 1GB |

Adjust under `deploy.resources.limits.memory` in `docker-compose.prod.yml`.

> **WinBox tunnels:** Production already binds the poller tunnel range to `127.0.0.1:49000-49100`. Keep it on loopback when adjusting the range to match `TUNNEL_PORT_MIN` and `TUNNEL_PORT_MAX`. Keep the SSH relay internal to the Compose network.

## API Documentation

The backend serves interactive API documentation at:

- **Swagger UI**: `http://localhost:8000/docs`
- **ReDoc**: `http://localhost:8000/redoc`

All endpoints include descriptions, request/response schemas, and authentication requirements.

## Kubernetes (Helm)

TOD includes a Helm chart for Kubernetes deployment at `infrastructure/helm/`.

### Prerequisites

- Kubernetes 1.28+
- Helm 3
- A StorageClass that supports ReadWriteOnce PersistentVolumeClaims

### Install

Prepare the [chart credentials and node images](../infrastructure/helm/README.md) first. Preload verified local images on each eligible node or set the image repositories to your trusted mirror. Protect the values file and keep it out of Git.

1. Create a values override file with your configuration:
   ```bash
   cp infrastructure/helm/values.yaml my-values.yaml
   # Edit my-values.yaml — at minimum set:
   #   secrets.jwtSecretKey, secrets.credentialEncryptionKey,
   #   secrets.dbPassword, secrets.dbServicePassword, secrets.dbAppPassword, secrets.dbPollerPassword,
   #   secrets.firstAdminPassword, ingress.host, nats.apiPassword, nats.pollerPassword
   ```

2. Install the chart:
   ```bash
   helm install tod infrastructure/helm -f my-values.yaml -n tod --create-namespace
   ```

3. Follow the [chart upgrade and credential instructions](../infrastructure/helm/README.md) for OpenBao initialization and separate application Secrets. Keep root and unseal credentials out of Helm values.

4. Verify:
   ```bash
   kubectl get pods -n tod
   kubectl port-forward -n tod svc/tod-api 8000:8000
   curl http://localhost:8000/health
   ```

### Services

The Helm chart deploys:

| Service | Type | Purpose |
|---------|------|---------|
| PostgreSQL (TimescaleDB) | StatefulSet | Primary database |
| Redis | Deployment | Cache |
| NATS JetStream | StatefulSet | Message queue |
| OpenBao | StatefulSet | Secrets management |
| API | Deployment | FastAPI backend |
| Frontend | Deployment | React SPA (nginx) |
| Poller | Deployment | Go device poller |
| WireGuard | Deployment | VPN gateway |
| WinBox Worker | Deployment | Browser-based WinBox sessions (Xpra) |

### Configuration

All configuration is in `values.yaml`. See `infrastructure/helm/values.yaml` for the full reference with comments. Key sections:

- `secrets.*` -- All secrets (must be overridden in production)
- `api.env.*` -- API environment settings
- `poller.env.*` -- Poller settings
- `ingress.*` -- Ingress routing and TLS
- `wireguard.*` -- VPN configuration (can be disabled with `wireguard.enabled: false`)

### Note on OpenBao

OpenBao must be manually unsealed after every pod restart. Auto-unseal is a planned future enhancement.

## Monitoring (Optional)

**System Health in 9.15** uses Prometheus directly through the TOD API. Bundled Grafana is permanently retired. Security findings in the server and signed Prometheus plugin prompted its removal in the previous release. The native page uses your existing login, and external Grafana dashboards remain available.

Use matching API and frontend versions for System Health. For a source deployment, include `-f docker-compose.build.yml` before the monitoring overlay and build the application services from this checkout.

**Before upgrading an existing Grafana deployment**, use the old Compose files and your usual project name and environment to run the following command. Skip this step if you never enabled the service.

```bash
docker compose -f docker-compose.yml -f docker-compose.prod.yml \
  -f docker-compose.observability.yml --env-file .env.prod stop grafana
```

Back up `docker-data/grafana/` after stopping the service. Changing Compose files alone can leave the old container running. If you already upgraded, check for the old `tod_grafana` container and stop it if still running. The new overlay does not use `GRAFANA_ADMIN_PASSWORD` or serve port 3001.

**Enable monitoring** with the production stack configured. Keep the overlay in subsequent Compose commands. Starting Prometheus alone leaves the API without its metrics connection. The second command can recreate the API service, so plan for a brief interruption.

```bash
docker compose -f docker-compose.yml -f docker-compose.prod.yml \
  -f docker-compose.observability.yml --env-file .env.prod build prometheus
docker compose -f docker-compose.yml -f docker-compose.prod.yml \
  -f docker-compose.observability.yml --env-file .env.prod up -d prometheus api
```

Open **System Health** as a system administrator. The overlay sets `PROMETHEUS_URL=http://prometheus:9090` on the API. Without the overlay, you can set this variable on the API to a trusted private Prometheus base URL with the same scrape jobs and metrics. Use a dedicated instance for TOD. The queries aggregate across the installation. Leave the variable unset to disable monitoring.

Check the API and poller targets at `http://127.0.0.1:9090/targets`. Prometheus binds to loopback and retains 15 days of metrics.

**Use your own Grafana.** Create a Prometheus data source named `Prometheus`. Use `http://127.0.0.1:9090` if Grafana runs directly on the same host. For a Grafana container on the same Compose network, use `http://prometheus:9090` as in the [provisioning examples](../infrastructure/observability/grafana/provisioning/). Keep metrics access private. Import the three [dashboard JSON files](../infrastructure/observability/grafana/dashboards/) for API Overview, Infrastructure and Poller Status.

### Exported Metrics

The API and poller export Prometheus metrics:

| Metric | Source | Description |
|--------|--------|-------------|
| `http_requests_total` | API | HTTP request count by method, path, status |
| `http_request_duration_seconds` | API | Request latency histogram |
| `mikrotik_poll_total` | Poller | Poll cycles by status (success/error/skipped) |
| `mikrotik_poll_duration_seconds` | Poller | Poll cycle duration histogram |
| `mikrotik_devices_active` | Poller | Number of devices being polled |
| `mikrotik_circuit_breaker_skips_total` | Poller | Polls skipped due to backoff |
| `mikrotik_nats_publish_total` | Poller | NATS publishes by subject and status |

## Maintenance

### Backup and Restore

TOD's data lives in four places. A backup missing any one of them restores a
portal that looks healthy and cannot read its own data:

| What | Where | Lose it and |
|------|-------|-------------|
| Devices, users, license, backup timeline | PostgreSQL | Everything is gone |
| Config backup **contents** | `./docker-data/git-store` | The timeline survives; every backup in it is unopenable. `config_backup_runs` stores only a commit SHA — the export.rsc and backup.bin are not in PostgreSQL |
| Transit encryption keys | `openbao_data` volume | Credentials, config backup bodies and audit details are undecryptable ciphertext |
| `BAO_UNSEAL_KEY`, `CREDENTIAL_ENCRYPTION_KEY` | `.env.prod` (gitignored, in no volume) | The OpenBao data above is a safe with no combination |

Use the supplied scripts rather than a bare `pg_dump`, which captures only the
first row of that table:

```bash
# Take a backup. Refuses rather than producing an archive it knows to be
# unrestorable: aborts if OpenBao is sealed or unreachable, if BAO_UNSEAL_KEY
# is missing, or if the database records config backups whose git store is not
# there. Stops OpenBao briefly for a consistent copy of the key store.
./scripts/backup.sh

# Restore. Ends by Transit-decrypting a real device credential and a real
# config backup body, and fails loudly if either cannot be read, rather than
# reporting success on a restore that silently cannot decrypt anything.
./scripts/restore.sh --sha256 "$TRUSTED_BACKUP_SHA256" backups/tod-backup-YYYYmmdd-HHMMSS.tar.gz
```

Record the SHA-256 printed by `backup.sh` in a protected, independent inventory when creating the archive. Retrieve that trusted value before restoring. Use a backup from a trusted operator. Database dumps execute SQL as the administrative role. The internal manifest checks consistency and can be replaced by anyone who can replace the archive. Restore validates the expected archive digest when supplied, checks every payload checksum, and permits only regular files and directories in the outer archive, Git store and Raft store. Python 3 is required. Repositories containing links or special files must be reviewed and archived as regular files before use.

The archive contains your unseal key and credential encryption key in
cleartext. Anyone holding it can decrypt every device credential and config
backup in it. Store it encrypted and off this host.

Two notes on what is not in the archive:

- **WireGuard's `wg0.conf`** is derived state, not backed up. The API
  regenerates it from the database on every startup, so bringing the stack up
  after a restore completes it. Before v10 that regeneration only happened when
  a tenant's VPN settings were saved, so a restore onto a fresh host produced a
  correct device inventory and a dead VPN with nothing to explain why.
- **Redis contents** are not backed up at all. See below for what that costs.

### Data Loss Failure Modes

These lose data. They are listed here so an operator reads them rather than
discovers them.

| Failure | Effect | Prevention |
|---------|--------|------------|
| `docker compose down -v` | Destroys `openbao_data`. Every credential, config backup body and audit detail becomes permanently undecryptable — while the database and git store survive intact, so nothing looks broken until a device fails to poll. Startup refuses to initialize empty storage when the original credentials are present | Never use `-v` on a production stack. Take a backup first |
| `docker volume prune` while the stack is down | Identical to the above, from a command whose purpose is to be safe | As above |
| Losing `.env.prod` | OpenBao can never be unsealed again; the Transit keys are unrecoverable even with a perfect volume backup | `backup.sh` includes it. Store the archive off-host |
| Backing up PostgreSQL only | Loses 100% of config backup contents, silently — the UI still lists every run | Use `backup.sh` |
| Redis loss or wipe | Redis runs with stock settings: RDB snapshots, no AOF, so a crash loses the most recent writes. WinBox session registry, the recent-push tracker that drives rollback, and alert flap-detection windows are all Redis-only and are all rebuildable. **The JWT revocation list is not**: wiping Redis makes every revoked refresh token valid again for up to 7 days | Rotate `JWT_SECRET_KEY` after any unplanned Redis loss |
| NATS JetStream retention | `DEVICE_EVENTS` is capped at 24h / 64MB with `DiscardOld`. An API outage that outlasts the backlog silently drops the oldest events while the poller reports success throughout. At roughly 20 devices, 64MB is on the order of ten hours | Restore API service within the retention window; raise `MaxBytes` for larger fleets |
| Host disk loss | Everything, including `.env.prod` | Off-host backups |

Gaps caused by the poller failing to deliver data — a NATS outage, a PostgreSQL
outage, or the poller process dying — are **recorded** in the `ingest_gaps`
table rather than silently absent. TOD does not attempt to recover the lost
samples; it records that they are missing, with the interval and the reason.

### Restart and Recovery Behaviour

Every production service carries `restart: unless-stopped`, so the stack is
configured to return on its own after a host reboot or a Docker daemon restart.
A plain restart (`docker compose restart`, or `down` without `-v` followed by
`up -d`) is not expected to lose committed data: devices, credentials, config
snapshots and license state are all on disk.

**Measured recovery time: 17 seconds.** Timed on a 10-container single-node
install by restarting the Docker daemon, which is what a host reboot does to
the stack:

| | |
|---|---|
| Docker daemon responsive | +16s |
| All containers running | +16s |
| API `/health/ready` returning 200 | **+17s** |

One case is much slower. If the NATS JetStream streams do not yet exist — a
genuine first boot, or a start after `./docker-data/nats` has been lost — the
API takes around **220 seconds** to begin serving. Roughly seven NATS
subscribers each retry the missing stream six times at five-second intervals,
sequentially, before giving up, and that happens during application startup
before the API accepts any request. The streams are created by the poller, so
this resolves itself once the poller has run; on an ordinary reboot the streams
are already on disk and the 17-second figure applies.

Before v10 the stack did not come back at all. `postgres` and `redis` carried
no restart policy, so a daemon restart left them stopped along with everything
that depends on them, and the API never returned. If you are running an older
compose file, add `restart: unless-stopped` to both.

`restart: on-failure` is **not** sufficient here, which is easy to get wrong. A
daemon restart stops containers cleanly, so they exit 0, and `on-failure` only
restarts a container that exited non-zero. Measured on the same host: with
`on-failure`, postgres, redis, NATS, the API and the frontend all stayed down
after a daemon restart. `unless-stopped` is the policy that returns.

The poller reconnects to both NATS and PostgreSQL without intervention —
unlimited reconnects with a 2s backoff for NATS, and a connection pool that
re-dials PostgreSQL. Any interval during which it could not deliver what it
collected is written to `ingest_gaps`, including the window it was not running
at all, which it reconstructs on startup from the last heartbeat it wrote.

`/health/ready` on the API and `/healthz` on the poller both report real
dependency state and return 503 when PostgreSQL, Redis or NATS is unreachable.
Neither returns a fixed value.

### Updating

If you enabled the bundled Grafana service, [stop it and back up its data](#monitoring-optional) before replacing the old Compose files.

TOD requires working OpenBao Transit for every new Git-backed backup, including the backup before a restore. Preserve your environment, database, Git history and OpenBao keys. Run a new backup and confirm the export opens and Preview shows the expected changes. Check schedules for failures after rollout.

Older Git history may contain plaintext if encryption previously failed. Upgrading does not rewrite it. Restrict access to the repository and its copies, encrypt their storage and review who had access. Rotate exposed credentials if needed. Rehearse recovery on an isolated router before depending on a backup.

Upgrading from 9.15.2 requires no database changes. Use the updated Compose file and rebuild the WireGuard image. Keep the remote gateway’s 25-second keepalive enabled. The new recovery cache starts empty, so confirm a fresh handshake and new downstream samples after rollout.

Before upgrading to 9.15.4, check that you have set `APP_BASE_URL` to the public frontend URL. Native WinBox uses its hostname for tunnel connections. The installer uses a built-in write-only token for optional diagnostics. No separate setup token is required.

**From 9.12.4 through 9.15.3 with migrations complete**, back up the running installation and retain the old images and settings. Prepare the [matching dependency images](#dependency-images), update the source and Compose files, and check any image overrides. Keep the existing data volumes and credentials. Skip the storage migration and go directly to [application rollout](#application-rollout). The Compose migration service must complete through schema 051 before the API and poller start. After signing in, check Line map, Shift log and Scope for a known device. After rollout, check that the API and poller schedule only RouterOS devices and that SNMP metrics still arrive.

**From versions before 9.12.4**, complete the storage and credential changes before starting the API or poller.

1. Before the outage, read the [storage migration](#existing-timescaledb-and-openbao-installations), [database roles](#database-roles-for-9124-upgrades) and [trust settings](#trust-settings-for-the-9124-security-patch). Prepare the dependency images and rehearse on copies.
2. Back up using the running version. In the new checkout, protect a copy of the existing installation environment file and run `python3 scripts/upgrade_env.py .env.prod` **before any new Compose command**. Check all four database URLs and the two NATS passwords. Set `TOD_VERSION=9.15.4` in the deployment file. Keep the previous environment file unchanged for rollback.
3. Migrate the storage copies during the outage. Set `TOD_OPENBAO_DATA_VOLUME` to the migrated destination before starting OpenBao. Confirm every data mount and the project name with `docker compose -f docker-compose.yml -f docker-compose.prod.yml --env-file .env.prod config --quiet` and a separate review of the resolved mounts in a private terminal.
4. Check extension versions and run the migration service through revision 051. Verify a fresh restore and historical decryption before reopening access. If verification fails, stop the new stack and restore the old images, configuration and original data together.

<a id="9124-security-rebuild"></a>

#### Dependency images

Use the `v9.15.4` source and matching `9.15.4` application image tags together. Confirm the API reports the same version after rollout. The tag workflow checks nine locally built images and two upstream images for HIGH and CRITICAL findings, including advisories without a fix. It archives the four application images and only publishes those application images on a matching tag push. A manual release-workflow run performs verification only.

The API uses Python 3.12 on Alpine 3.25 with locked musl wheels. Rebuild site-specific native extensions for that runtime. Newly generated RouterOS peer commands restrict the allowed address to the tenant subnet. Review existing router rules separately because the upgrade does not modify routers.

The installer builds PostgreSQL, Redis, OpenBao and WireGuard locally if absent, including when using prebuilt application images. These images use the `tod-local` namespace with registry pulls disabled. Build them before the outage. The OpenBao compile requires BuildKit, a Go module download and enough disk and memory for the build. Use a separate build host of the same architecture and transfer the verified images with `docker save` and `docker load` on smaller or disconnected systems. Preserve the archive and its trusted digest with the rollback materials.

```bash
set -eu
for service in postgres redis openbao wireguard; do
  docker build -f "infrastructure/dependencies/Dockerfile.$service" \
    -t "tod-local/$service:9.15.4" infrastructure/dependencies
  trivy image --image-src docker --scanners vuln,secret --severity HIGH,CRITICAL \
    --exit-code 1 "tod-local/$service:9.15.4"
done
```

For the optional development mail sink, run `docker compose --profile mail-testing up -d --build mailpit` to apply Alpine package updates over the pinned Mailpit image. Use `mailpit:1025` from Compose and view test messages at `http://localhost:8026`. Keep the published test ports on a private network. Skip this service for normal upgrades.

For 9.15.4, rebuild the WireGuard image and recreate its container with the updated Compose file. Deploy the matching API and frontend together. The new `wg_recovery` volume belongs only to WireGuard. It stores recent peer addresses and public identifiers, so restrict access. It contains no private keys and is disposable. A first deployment without cached addresses depends on the remote gateway initiating a handshake. Confirm recovery in [System Health](9.15/README.md#wireguard-recovery-in-9153) and check fresh samples before ending maintenance.

WireGuard now uses a local build of the pinned LinuxServer image with Alpine security updates for BusyBox. Build or preload `tod-local/wireguard:9.15.4` before upgrading. Keep your existing `docker-data/wireguard/` directory.

The TimescaleDB utilities and Prometheus 3.17.0 binaries use Go 1.27.5. Prometheus keeps its release web interface. The WinBox worker runs as a fixed, unprivileged user. Its runtime omits login and user-management utilities. Rebuild the image for updates.

The patched OpenBao server provides the OpenBao CLI and Transit API. The build excludes the optional web UI. Include `prometheus` in the build loop for [optional monitoring](#monitoring-optional). Keep the old data volumes and restart against copies during the rehearsal. The Alpine package repositories can change between builds. Scan each build and reuse the verified local image IDs for rollout.

#### Existing TimescaleDB and OpenBao installations

Schedule an outage, stop application writers and retain the previous source, image digests, protected environment file, Git store and original unseal material. Take a cold OpenBao backup and a PostgreSQL backup using the running version. Stop the original PostgreSQL and OpenBao services and snapshot or copy their volumes while stopped. Rehearse the following on copies before cutover. A rollback restores the saved data and old images together. Keep new writes disabled until verification completes.

**OpenBao.** The bundled 2.7.3 server uses single-node Raft with memory locking disabled. Disable host swap or encrypt it to protect sensitive memory. An existing file store needs an offline copy using `bao operator migrate`. Use a writable **clone** of the stopped file volume as the source because the tool writes a migration lock. Use an empty destination. The following example assumes Docker named volumes. Supply your actual cloned source and a new volume name, and run the commands from the new checkout. [OpenBao storage migration](https://openbao.org/docs/commands/operator/migrate/) · [OpenBao 2.7 release notes](https://openbao.org/docs/release-notes/2-7-0/)

```bash
(
  set -eu
  : "${LEGACY_CLONE:?Set the name of the offline copy of the old volume}"
  : "${NEW_RAFT_VOLUME:?Choose a new volume name}"
  docker volume inspect "$LEGACY_CLONE" >/dev/null
  if docker volume inspect "$NEW_RAFT_VOLUME" >/dev/null 2>&1; then exit 1; fi
  docker volume create "$NEW_RAFT_VOLUME" >/dev/null
  docker run --rm --network none --user 0:0 --entrypoint sh \
    -v "$LEGACY_CLONE:/legacy" -v "$NEW_RAFT_VOLUME:/openbao/data" \
    -v "$PWD/infrastructure/openbao/migrate-file.hcl:/migrate.hcl:ro" \
    tod-local/openbao:9.15.4 \
    -ec 'test -d /legacy/core; test -z "$(ls -A /openbao/data)"; bao operator migrate -config=/migrate.hcl; chown -R openbao:openbao /openbao/data'
)
```

Set `TOD_OPENBAO_DATA_VOLUME` in the protected installation environment file to the new volume name. Preserve the existing unseal key and bootstrap credential. Starting the upgraded server with the old file mount fails closed. Start only OpenBao, verify it unseals and decrypt a known historical Transit record. Preserve previous file-backend backups with their original release and image digests. Restore these backups to an isolated old-version installation before migrating. When restoring a new archive on the same host, explicitly select a fresh Raft volume and PostgreSQL data directory for the recovery project.

**Preserve historical metrics during verification.** A restored snapshot can contain whole chunks past their retention date. Scheduled jobs can remove those chunks before the first comparison. On a writable clone, make the first start with the old PostgreSQL image and `postgres -c timescaledb.max_background_workers=0`. Confirm the setting with `SHOW timescaledb.max_background_workers`. With application writers stopped, record the following query result outside the database for each database being upgraded. Pause only the active retention jobs on the clone.

```sql
SELECT job_id, hypertable_name, schedule_interval, next_start, config
FROM timescaledb_information.jobs
WHERE proc_name = 'policy_retention' AND scheduled
ORDER BY job_id;

SELECT alter_job(job_id, scheduled => false)
FROM timescaledb_information.jobs
WHERE proc_name = 'policy_retention' AND scheduled;
```

Stop the clone cleanly. Use the normal worker count on the upgraded image. Once counts and cold recovery are verified, resume only the recorded job IDs with `alter_job`. For each recorded ID, a one-day review window can be set in psql with `SELECT alter_job(:job_id, scheduled => true, next_start => now() + interval '1 day');` after setting the numeric `job_id` variable. Confirm the next run times and return to the site's intended schedules. The next run can remove expired data.

**PostgreSQL.** For the bundled upgrade from TimescaleDB 2.17.2 on PG 17, keep PostgreSQL major version 17 and attach a copy of the stopped data directory to the selected 2.32.3-pg17 image. Check extension release notes for your installed version and optional extensions. Start only PostgreSQL. For each database with TimescaleDB installed, issue the following as extension owner in a fresh connection, using your installation's Compose options and actual database name. Repeat for template databases containing the extension (including `template1` if applicable). [TimescaleDB Docker upgrade](https://www.tigerdata.com/docs/deploy/self-hosted/upgrades/upgrade-docker) · [Logical backup and restore](https://www.tigerdata.com/docs/deploy/self-hosted/backup-and-restore/logical-backup)

```bash
docker compose -f docker-compose.yml -f docker-compose.prod.yml --env-file .env.prod up -d postgres openbao
docker compose -f docker-compose.yml -f docker-compose.prod.yml --env-file .env.prod exec -T postgres \
  psql -X -v ON_ERROR_STOP=1 -U postgres -d tod -c 'ALTER EXTENSION timescaledb UPDATE'
```

Verify `pg_extension.extversion`, hypertable and chunk counts, historical rows, tenant isolation and scheduled job state. Make a new backup after both upgrades. Restore that backup into fresh storage and verify historical credentials and Git-backed configuration decrypt before enabling writers. For Helm, perform these checks in a separate release against cloned PVCs before upgrading the service that receives application traffic.

#### Application rollout

For the infrastructure port changes, replace both the base and production Compose files and recreate the affected services. Pulling images alone leaves the old bindings in place. Migrate host-side monitoring and backup clients before the switch. Verify the effective published ports with `docker compose -f docker-compose.yml -f docker-compose.prod.yml --env-file .env.prod ps`.

New setup runs put the generated PostgreSQL init script inside an installer-owned directory with mode `0700`. Only the individual file is mounted read-only to accommodate the container's PostgreSQL UID. Existing installs default to the old path. To migrate, run the following as the installer from the project root before recreating containers, then set `TOD_INIT_SQL_PATH=./docker-data/postgres-init/init.sql` in `.env.prod`.

```bash
install -d -m 0700 docker-data/postgres-init
install -m 0644 scripts/init-postgres-prod.sql docker-data/postgres-init/init.sql
```

After verifying the new mount and preserving a protected backup, retire the old credential-bearing SQL file. Existing installations also need to confirm `docker-data/wireguard/wg_confs` is owned by WireGuard UID 1000 and API GID 1001 with directory mode `2770` when using the supplied container identities. Avoid recursive permission changes.

Back up first, then update the source/Compose files from the release. For installations older than 9.12.2, the base Compose file sets PostgreSQL `max_connections=100` when its container starts; pulling images alone does not change an existing Compose definition. Review any explicit `DB_POOL_SIZE`, `DB_MAX_OVERFLOW`, `DB_ADMIN_POOL_SIZE` and `DB_ADMIN_MAX_OVERFLOW` overrides: they take precedence over the new defaults. Preserve custom deployment settings when updating Compose.

During the maintenance window, stop the old API and poller after backing up. After pulling or building the images, run the migration service and confirm it exits successfully before bringing up the stack. Enable downstream polling only after completing the [WireGuard deployment steps](9.15/README.md#deployment).

For prebuilt production images, use the same Compose and environment options as the installation. For the standard production layout, after the storage upgrades and recovery checks:

```bash
TOD_VERSION=9.15.4 docker compose -f docker-compose.yml -f docker-compose.prod.yml --env-file .env.prod pull api frontend poller winbox-worker
TOD_VERSION=9.15.4 docker compose -f docker-compose.yml -f docker-compose.prod.yml --env-file .env.prod run --rm migrate
TOD_VERSION=9.15.4 docker compose -f docker-compose.yml -f docker-compose.prod.yml --env-file .env.prod up -d
```

If the environment file pins `TOD_VERSION`, update it to the matching tag for future commands. Recreate services with the updated Compose definition so the database limit is applied. Do not remove or reinitialize the database volume.

For builds from source, update the release files first, then build the four application images one at a time with the source-build override:

```bash
TOD_VERSION=9.15.4 docker compose -f docker-compose.yml -f docker-compose.prod.yml -f docker-compose.build.yml --env-file .env.prod build api
TOD_VERSION=9.15.4 docker compose -f docker-compose.yml -f docker-compose.prod.yml -f docker-compose.build.yml --env-file .env.prod build poller
TOD_VERSION=9.15.4 docker compose -f docker-compose.yml -f docker-compose.prod.yml -f docker-compose.build.yml --env-file .env.prod build frontend
TOD_VERSION=9.15.4 docker compose -f docker-compose.yml -f docker-compose.prod.yml -f docker-compose.build.yml --env-file .env.prod build winbox-worker
TOD_VERSION=9.15.4 docker compose -f docker-compose.yml -f docker-compose.prod.yml -f docker-compose.build.yml --env-file .env.prod run --rm migrate
TOD_VERSION=9.15.4 docker compose -f docker-compose.yml -f docker-compose.prod.yml -f docker-compose.build.yml --env-file .env.prod up -d
```

When updating from before 9.12.0, `scripts/upgrade_env.py` adds the required `WINBOX_WORKER_TOKEN` to `.env.prod` if missing, backing the file up first. Use the same value in the API and worker. Remote WinBox uses `/api/`; custom reverse proxies must forward WebSocket upgrades there and no longer need a direct `/xpra/` route.

Installations older than 9.11.0 also need the API firmware-cache mount described under [Storage Configuration](#storage-configuration). Pulling images alone does not add that mount. The migration job applies Alembic revisions before the API starts.

### WinBox Binary Updates

The WinBox binary used by the WinBox Worker is downloaded and checksum-verified **at image build time only** -- never at runtime. Its version and expected SHA256 are pinned as build args in `winbox-worker/Dockerfile`:

```dockerfile
ARG WINBOX_VERSION=4.0.1
ARG WINBOX_SHA256=8ec2d08929fd434c4b88881f3354bdf60b057ecd2fb54961dd912df57e326a70
```

`docker build` downloads `https://download.mikrotik.com/routeros/winbox/${WINBOX_VERSION}/WinBox_Linux.zip` and runs `sha256sum -c` against the pinned hash before unzipping it into the image -- the build fails outright if the archive doesn't match. Nothing the worker container does at runtime touches the network for this; the binary that ships in the image is exactly the one that was built and scanned.

**Automated updates.** `.github/workflows/winbox-version-check.yml` runs weekly (and on manual `workflow_dispatch`). It renders MikroTik's download page (`mikrotik.com/download/winbox` -- there is no version API or feed; MikroTik does not publish one, so this is real browser automation, not a JSON lookup), and if a newer release exists:

1. Downloads that release's `WinBox_Linux.zip.sha256` (MikroTik publishes one alongside every download) and the archive itself, and verifies the archive matches the published checksum -- entirely independent of anything the Dockerfile does. A checksum mismatch aborts the run; no PR is opened for an archive this job couldn't verify itself.
2. Bumps `WINBOX_VERSION` / `WINBOX_SHA256` in `winbox-worker/Dockerfile` and opens a pull request.

**This PR does not merge itself.** It goes through the normal `ci.yml` pipeline like any other change: the `build` job builds the `winbox-worker` image with the new pin (which independently re-verifies the checksum via the Dockerfile's own `sha256sum -c`) and then runs `winbox-worker/scripts/smoke_test.sh` against the built image, which starts a real WinBox session and confirms the WinBox process is actually running inside the container -- not just that the image built. A version bump that breaks session startup fails that step and blocks the merge. A human still reviews and merges the PR.

**Pinning a version by hand.** If you don't trust the automated pipeline, or want to hold back a release, disable or ignore `winbox-version-check.yml` and edit the two `ARG` lines in `winbox-worker/Dockerfile` yourself. To get the checksum for any WinBox release without running the pipeline:

```bash
curl -fsSL "https://download.mikrotik.com/routeros/winbox/<version>/WinBox_Linux.zip.sha256"
```

That prints a single `<sha256>  WinBox_Linux.zip` line straight from MikroTik -- paste the hash into `WINBOX_SHA256` and the version into `WINBOX_VERSION`, then rebuild the `winbox-worker` image. The Dockerfile's own build-time verification catches a typo or a stale hash either way.

### Logs

```bash
# All services
docker compose -f docker-compose.yml -f docker-compose.prod.yml --env-file .env.prod logs -f

# Specific service
docker compose -f docker-compose.yml -f docker-compose.prod.yml --env-file .env.prod logs -f api

# Filter structured JSON logs with jq
docker compose -f docker-compose.yml -f docker-compose.prod.yml --env-file .env.prod logs api --no-log-prefix 2>&1 | jq 'select(.event != null)'

# View audit logs (config editor operations)
docker compose -f docker-compose.yml -f docker-compose.prod.yml --env-file .env.prod logs api --no-log-prefix 2>&1 | jq 'select(.event | startswith("routeros_"))'
```

### Graceful Shutdown

All services handle SIGTERM for graceful shutdown:

- **API (gunicorn)**: Finishes in-flight requests within `GUNICORN_GRACEFUL_TIMEOUT` (default 30s), then disposes database connection pools
- **Poller (Go)**: Cancels all device polling goroutines via context propagation, waits for in-flight polls to complete
- **Frontend (nginx)**: Stops accepting new connections and finishes serving active requests

```bash
# Graceful stop (sends SIGTERM, waits 30s)
docker compose -f docker-compose.yml -f docker-compose.prod.yml --env-file .env.prod stop

# Restart a single service
docker compose -f docker-compose.yml -f docker-compose.prod.yml --env-file .env.prod restart api
```

## Troubleshooting

| Issue | Solution |
|-------|----------|
| API won't start with secret error | Generate production secrets (see step 2 above) |
| Build crashes with OOM | Build images one at a time (see step 3 above) |
| Device shows offline | Check network access to device API port (8728/8729) |
| Health check fails | Check `docker compose -f docker-compose.yml -f docker-compose.prod.yml --env-file .env.prod logs api` for startup errors |
| Rate limited (429) | Wait 60 seconds or check Redis connectivity |
| Migration fails | Check `docker compose -f docker-compose.yml -f docker-compose.prod.yml --env-file .env.prod logs migrate` for Alembic errors |
| NATS subscriber won't start | Non-fatal -- API runs without NATS; check NATS container health |
| Poller circuit breaker active | Device unreachable; check `CIRCUIT_BREAKER_*` env vars to tune backoff |
| Frontend returns 502 after API restart | nginx caches upstream DNS at startup; the dynamic resolver (`resolver 127.0.0.11`) in `nginx-spa.conf` handles this automatically — if you see 502s, ensure the nginx config has not been overridden |

### Database pool settings when updating

The default API pool budget is 30 connections across the two production workers.
The base Compose file explicitly sets PostgreSQL `max_connections` to 100 on
startup, including when an existing data directory is used. Pull the updated source
and recreate services with the updated Compose files so the PostgreSQL setting is
applied. Existing `DB_POOL_SIZE`, `DB_MAX_OVERFLOW`, `DB_ADMIN_POOL_SIZE` and
`DB_ADMIN_MAX_OVERFLOW` environment values still override the new defaults; review
any custom values. See [Configuration](CONFIGURATION.md#database-connection-budget).
Do not remove or reinitialize the database volume. The pool setting itself needs no migration. The 9.12.4 upgrade also requires the database and storage steps above.

### Database roles for 9.12.4 upgrades

Before starting the patched Compose stack, run `python3 scripts/upgrade_env.py .env.prod` (use `.env.staging` for staging). The script preserves the existing migration URL and generates an independent `TOD_SERVICE_DATABASE_URL` for the same host and database. Supply an explicit runtime URL before running the script when a managed installation uses a separately provisioned login. Keep the generated URL and backup owner-readable.

The Compose `migrate` job and the Helm migration init container apply Alembic through the schema owner, install revision 044's explicit DML grants, and provision the `tod_service` login. The serving process starts after the migration succeeds, uses the service login for shared jobs, and continues to run tenant requests through the RLS application role. Restarting the migration job reapplies the configured service password. PostgreSQL role membership is cluster-wide. For several installations, use isolated clusters or configure database CONNECT privileges so each dedicated login reaches only its own database. For a custom service login, provision LOGIN and BYPASSRLS without schema ownership, database creation, role creation, replication or superuser rights. The migration grants it membership in the DML role. Use an isolated database or a trusted database administrator for external deployments. Keep the migration administrator credential in a protected deployment secret.

Revision 043 preserves historical alerts and resolves any duplicate active event for the same tenant and rule. For earlier invalid owner relationships, inspect any migration warnings and reconcile those records before validating the named foreign keys. Polling and rule evaluation check tenant ownership while those records are being reconciled.

### Trust settings for the 9.12.4 security patch

- Run `python3 scripts/upgrade_env.py .env.prod` before switching production images. For staging, use `.env.staging` and give the two database roles distinct, URL-safe passwords through `STAGING_APP_PASSWORD` and `STAGING_POLLER_PASSWORD`. The role passwords in both database URLs must match the database. The staging bootstrap applies on a fresh staging data directory. Migrate an existing staging database from its own verified backup. Verify its host bind resolves to `docker-data/staging-postgres`.
- Deploy the API, poller and NATS configuration together. The bundled bus uses separate API and poller credentials with subject permissions. Compose expects distinct URL-safe values for `NATS_API_PASSWORD` and `NATS_POLLER_PASSWORD`. For bundled Helm use `nats.apiPassword` and `nats.pollerPassword`. For external NATS use `nats.externalUrl` and `nats.externalPollerUrl` with equivalent service permissions. Restrict transport to a trusted private network or configure TLS externally.
- The Go poller and browser SSH relay use trust on first use. Confirm the first connection is to the intended router and investigate any later fingerprint mismatch. SSH backups, restores, rollbacks, upgrades and template pushes run by the Python API verify against the same pinned key, stored on the device row (`devices.ssh_host_key_fingerprint`); there is no separate `known_hosts` file any more, and `docker-data/ssh-trust`, `SSH_KNOWN_HOSTS` and the Helm value `api.sshKnownHostsConfigMap` are no longer read. A changed key is refused before any credentials are sent, by the poller and by the API alike. The key the device presented is shown on the device page next to the pinned one; an operator compares it with the router (for example `ssh-keyscan <address> | ssh-keygen -lf -` from a network you trust) and chooses **Accept new host key**, which pins exactly that key for both.
- For site-to-site WireGuard, configure `TOD_VPN_SITE_ROUTES` on the API as a JSON mapping from tenant UUIDs to arrays of non-overlapping CIDRs. Helm exposes the same mapping at `api.vpnSiteRoutes`. A peer can advertise only prefixes inside its tenant's allocation. Inventory existing site routes before rollout. Unapproved historical routes are omitted on config regeneration. The automatic peer /32s continue to work.
- Set `NOTIFICATION_DESTINATIONS` on the API to a JSON mapping from each tenant UUID to its approved receiver origins, such as `["https://hooks.slack.com",{"origin":"smtp://mail.example.org:587","addresses":["10.20.0.8"]}]`. Helm accepts this mapping at `api.notificationDestinations`. An approved DNS name uses public unicast addresses by default. Supply the receiver's exact approved addresses for a private host or to restrict a public host. An approved literal IP connects directly. Webhooks and channel SMTP connect to the checked address while retaining the configured name for TLS. Existing channels need approval before test or live delivery.
- The [optional monitoring overlay](#monitoring-optional) runs Prometheus on loopback. Back up any existing Grafana data separately. Keep the backup digest independently of the archive.
- The browser uses Secret Key sign-in by default. Choose legacy password-only sign-in for an account awaiting SRP enrollment or after password recovery. Sign in once on each previously enrolled browser to replace its historical raw Secret Key record with password-encrypted storage. Preserve the Emergency Kit when replacing devices or clearing browser data.

## 9.15 branch upgrade rehearsal

Build matching API and frontend images from source. Back up the installation before applying migration 045, which adds upstream relationships, baseline and backup evidence to devices, and read access to the schema revision and poller heartbeat for the service role. Migration 046 adds saved Dude imports and 047 adds downstream VPN targets. Apply 048 and 049 for database permissions, 050 for certificate pins and 051 for observed SSH keys. Verify router identities on a trusted network during first use. Historical backup failures are not reconstructed.

Open **System Health → Checks & diagnostics** as a system administrator. These checks also work without Prometheus. Review PostgreSQL, Redis, NATS, OpenBao health, the latest poller heartbeat (180 seconds), and Prometheus when configured. Database compatibility compares the current installation to the bundled PostgreSQL 17, TimescaleDB 2.32.3 and schema 051. A difference requires review. The check cannot certify an arbitrary future target.

The API measures the Git backup filesystem and flags free space below 2 GiB or 10%. Check container build space, the database volume and other hosts separately. The backup check flags RouterOS devices without a Transit-protected backup within 48 hours or with a more recent failure. Verify the files separately in Fleet Health. These checks never perform an upgrade or take an installation backup.

The diagnostic ZIP contains only aggregate checks, timings, version and timestamp. It excludes configuration, credentials, logs and device identities. Review it before sharing. No upload occurs automatically.
