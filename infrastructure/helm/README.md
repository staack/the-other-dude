# The Other Dude Helm chart 2.0

This release uses application tags `9.15.3` and locally built dependency images. Before installing the bundled services, follow the [dependency build procedure](../../docs/DEPLOYMENT.md#dependency-images) on the target architecture. Load the four verified images for the default configuration into every eligible node using the cluster runtime, or mirror them to a private registry and override `postgres.image`, `redis.image`, `openbao.image` and `wireguard.image` with the mirror repositories and verified tags or digests. The default `tod-local` names refer to preloaded images. External installations supply their own patched services.

The database and OpenBao requirements introduced with 9.12.4 still apply. Sites already on 9.12.4 or 9.12.5 can reuse their migrated storage. Review the following steps before updating an existing installation.

## Upgrade checklist

1. For bundled services, stop writers and complete the [TimescaleDB extension upgrade and offline OpenBao file-to-Raft migration](../../docs/DEPLOYMENT.md#existing-timescaledb-and-openbao-installations). Snapshot the stopped PVCs, and restore clones for a separate release. Mount a writable copy of the old file PVC at `/legacy` and an empty destination PVC at `/openbao/data` in an offline migration pod. Run `bao operator migrate` with the supplied migration HCL, then grant the OpenBao user (UID 100, GID 1000) ownership of the destination files. Attach that migrated PVC to the new StatefulSet and retain the original for rollback. Back up PostgreSQL and OpenBao. Preserve the original database passwords and application keys. Changing values alone does not update roles on an existing PostgreSQL volume.
2. Provision separate OpenBao tokens as described below. Remove `secrets.openbaoToken` and `secrets.baoUnsealKey` from values. Use a complete, protected override file with `helm upgrade --reset-values` to avoid carrying forward old values. Keep that file outside the chart.
3. If using an external database, provide all four URLs. Verify role membership and row-level security in PostgreSQL.
4. For WireGuard, confirm the nodes support kernel WireGuard and permit the forwarding sysctls and `NET_ADMIN`. This release removes privileged mode and the host TUN mount. Disable `wireguard.enabled` on clusters without these prerequisites if VPN functionality is unnecessary.
5. Validate in staging. Confirm migration success, API readiness, tenant isolation, poller activity and VPN routing. Review prior ConfigMaps and Helm history for credential exposure and rotate credentials as appropriate.

## OpenBao

For bundled OpenBao, initialize only a new empty store, retain recovery material in protected storage and unseal interactively. Enable the Transit engine at `transit/`. Use the same policies for an external instance.

Create two Kubernetes Secrets in the release namespace. Each must contain a key named `OPENBAO_TOKEN`. Provision them using your secret manager. For a release named `tod`, the defaults are as follows.

| Secret | Override | Required operations |
| --- | --- | --- |
| `tod-openbao-api` | `openbao.apiTokenSecret` | Create, update and read tenant Transit keys. Encrypt and decrypt tenant credentials and data. |
| `tod-openbao-poller` | `openbao.pollerTokenSecret` | Encrypt and decrypt tenant credentials using existing keys. No key administration. |

The default prefix is the chart's computed full name. Grant only the required tenant key paths. Keep root and unseal material out of workloads, chart values and shell arguments. On a new bundled installation, the API and poller may wait for these Secrets while OpenBao is initialized. Avoid waiting on all pods during that first bootstrap step. Restart the workloads after token rotation because the processes read tokens from their environment.

## Database

With bundled PostgreSQL, configure the four `secrets.db*Password` values. Use distinct passwords. The chart URL-encodes passwords for clients. The PostgreSQL 17 bootstrap script reads role passwords from Secret-backed environment variables through psql, leaving credentials out of the initialization ConfigMap.

For `postgres.enabled=false`, supply these fields in protected values.

| Field | URL form | Purpose |
| --- | --- | --- |
| `postgres.externalUrl` | `postgresql+asyncpg://admin:…@db/tod` | Schema migration only |
| `postgres.externalServiceUrl` | `postgresql+asyncpg://tod_service:…@db/tod` | Cross-tenant application work with explicit table privileges |
| `postgres.externalAppUrl` | `postgresql+asyncpg://app_user:…@db/tod` | Tenant transactions, with RLS enforced |
| `postgres.externalPollerUrl` | `postgres://poller_user:…@db/tod` | Cross-tenant polling |

Provide URL-encoded credentials and explicit login names containing letters, digits, underscores, dots or hyphens. The chart checks that login names differ. Actual role grants and RLS enforcement require database checks. Keep database URLs in protected values and restrict access to release records. Helm still stores supplied values and rendered Secrets in release history.

## Offline verification

Run `helm lint --strict .` and `python3 tests/check_chart.py` from this directory with Helm and PyYAML installed. The tests render synthetic values only and do not contact a cluster. They do not exercise PostgreSQL initialization, OpenBao policies or WireGuard startup.

For this patch, supply distinct `nats.apiPassword` and `nats.pollerPassword` on the bundled bus or separate external client URLs. Use `api.vpnSiteRoutes` for delegated site prefixes and `api.notificationDestinations` for approved tenant receivers. SSH host keys are pinned per device in the database; `api.sshKnownHostsConfigMap` is no longer read and can be removed from your values. See [trust settings in the deployment guide](../../docs/DEPLOYMENT.md#trust-settings-for-the-9124-security-patch).

### WireGuard recovery

Enabling WireGuard also provisions a separate claim for peer endpoint hints. It defaults to 64Mi and uses the WireGuard storage class. Set `wireguard.recoveryStorage` to match your provisioner’s minimum. Only the WireGuard pod mounts this cache. A lost cache requires peers to initiate the next handshake.
