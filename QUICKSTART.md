# Quick Start

For a new installation, follow the steps below. For an existing installation, [follow the upgrade instructions for your current version](docs/DEPLOYMENT.md#updating) before starting the new services.

## Prerequisites

- **Docker Engine 24+** with BuildKit and **Docker Compose** (v2+)
- **Python 3.10+** (for the setup wizard)
- **Git**

## Install

```bash
git clone --branch v9.15.0 --depth 1 https://github.com/staack/the-other-dude.git
cd the-other-dude
python3 setup.py
```

On fresh installs, the wizard stores the generated admin password as `FIRST_ADMIN_PASSWORD` in the protected `.env.prod`. Retrieve it privately. Configure HTTPS before signing in. A proxy selection writes an inactive draft to `proxy-drafts/` with loopback upstreams. Review the [web server instructions](https://theotherdude.net/docs.html#web-server) and [copyable agent tasks](https://theotherdude.net/agents/).

The wizard completes these steps on the application host.

1. Generates production credentials and writes `.env.prod`.
2. Builds missing local PostgreSQL, Redis, OpenBao and WireGuard images. The first build needs network access and can take several minutes. Smaller hosts can [preload verified builds](docs/DEPLOYMENT.md#dependency-images).
3. Initializes OpenBao, pulls or builds the four application images and runs migrations.
4. Starts the stack and checks readiness.

Protect `.env.prod` and its backups. Follow the [backup and restore procedure](docs/DEPLOYMENT.md#backup-and-restore) before you rely on stored credentials.

## First Login

Once the stack is running:

1. Open the URL shown by the setup wizard in your browser.
2. Log in with the admin credentials created during setup.
3. Enroll in Secret Key sign-in. Use HTTPS for initial login and recovery.
4. **Save your Emergency Kit PDF.** You need this to log in from new browsers or devices.
5. Follow the Setup Wizard to create your first organization and add your first device.

## Adding Your First Device

You need:

- The device's **management IP address**
- **API port** — default is 8729 (the RouterOS API-SSL service must be enabled: IP > Services > api-ssl)
- **RouterOS credentials** — a username and password with API access

The platform connects to devices using the RouterOS binary API over TLS. No SNMP configuration is needed.

## What's Next

- [User Guide](docs/USER-GUIDE.md) — full walkthrough of all features
- [Deployment Guide](docs/DEPLOYMENT.md) — production deployment, TLS, backups
- [Configuration](docs/CONFIGURATION.md) — environment variables and tuning
- [Architecture](docs/ARCHITECTURE.md) — system design and data flows
