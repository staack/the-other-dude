# API Reference

## Overview

TOD exposes a REST API built with FastAPI. Interactive documentation is available at:

- Swagger UI: `http://<host>:<port>/docs` (dev environment only)
- ReDoc: `http://<host>:<port>/redoc` (dev environment only)

Both Swagger and ReDoc are disabled in staging/production environments.

## Authentication

### Sign-in and refresh

- For Secret Key sign-in, start the SRP handshake with `POST /api/auth/srp/init` and submit the proof to `POST /api/auth/srp/verify`.
- `POST /api/auth/login` is the password-only flow for eligible accounts. Use HTTPS for sign-in and recovery.
- Browser clients use `?cookie_only=true` on login or verification. Call `POST /api/auth/refresh` with the HttpOnly refresh cookie and no body. A browser request never needs a JSON refresh token.
- Non-browser clients can send `{"refresh_token":"…"}` to the refresh endpoint. Use `Authorization: Bearer <access_token>` for authenticated calls. Default lifetimes are 15 minutes for access and 7 days for refresh.
- `POST /api/auth/logout` clears the session cookie. See [session tokens](SECURITY.md#session-tokens) for rotation and browser header handling.

Use identifiers belonging to the selected tenant for sites, devices, rules and alerts. Before testing a notification channel, have the operator [approve its destination](DEPLOYMENT.md#trust-settings-for-the-9124-security-patch).

### API Key Authentication

### AI Agent Access

An organization or system administrator selects the organization and opens **Settings → Integrations → API Keys**. Use one short-lived key per agent and task. Copy the full value once into a secret manager or protected file (0600). Share only the secret reference with the agent. Keep it out of prompts, URLs, shell arguments and logs.

Send `Authorization: Bearer <key>` to the verified HTTPS origin. Use no session cookies. A key is bound to one organization, with explicit [per-operation scopes](9.15/api-key-routes.md). Write permissions do not include read permissions. Scopes apply across the organization. Review existing integrations before upgrading because unlisted protected routes now require an interactive user.

For enrollment use `devices:read` to list devices and credential profiles, then `devices:write` to POST to `/api/tenants/{tenant_id}/devices/bulk` with the approved `credential_profile_id`, `device_type` and `devices` array of hostname and IP address pairs. Check each result and confirm fresh polls. No router password is needed by the agent. See [AI Agent Access](https://theotherdude.net/docs.html#ai-agent-access) for the request example and scope table.

A missing, invalid, expired or revoked key returns 401. Missing permissions, an organization mismatch or a session-only operation return 403. Stop and check the grant. To rotate, provision and test a replacement, update the secret reference and revoke the original in API Keys. Revoke a suspected exposure immediately. Key management itself requires a user session.

## Endpoint Groups

Each example shows one operation. Replace the identifiers in braces with IDs from the same organization. Check the required role or API key scope before calling it. Some operations require a user session.

| Group | Example request |
|---|---|
| API keys | `GET /api/tenants/{tenant_id}/api-keys` |
| Alerts | `GET /api/tenants/{tenant_id}/alert-rules` |
| Audit logs | `GET /api/tenants/{tenant_id}/audit-logs` |
| Authentication | `POST /api/auth/srp/init` |
| Browser WinBox | `POST /api/tenants/{tenant_id}/devices/{device_id}/winbox-remote-sessions` |
| Certificates | `POST /api/certificates/ca` |
| Clients | `GET /api/tenants/{tenant_id}/devices/{device_id}/clients` |
| Config backups | `GET /api/tenants/{tenant_id}/devices/{device_id}/config/backups` |
| Config editor | `GET /api/tenants/{tenant_id}/devices/{device_id}/config-editor/browse` |
| Config history | `GET /api/tenants/{tenant_id}/devices/{device_id}/config-history` |
| Credential profiles | `GET /api/tenants/{tenant_id}/credential-profiles` |
| Device enrollment | `POST /api/tenants/{tenant_id}/devices/bulk` |
| Device groups | `GET /api/tenants/{tenant_id}/device-groups` |
| Device logs | `GET /api/tenants/{tenant_id}/devices/{device_id}/logs` |
| Device tags | `GET /api/tenants/{tenant_id}/device-tags` |
| Devices | `GET /api/tenants/{tenant_id}/devices` |
| Downstream targets | `GET /api/tenants/{tenant_id}/vpn/peers/{peer_id}/targets` |
| Event stream | `GET /api/tenants/{tenant_id}/events/stream` |
| Events | `GET /api/tenants/{tenant_id}/events` |
| Firmware | `GET /api/tenants/{tenant_id}/firmware/overview` |
| Fleet Health | `GET /api/tenants/{tenant_id}/operations` |
| Links | `GET /api/tenants/{tenant_id}/links` |
| Maintenance windows | `GET /api/tenants/{tenant_id}/maintenance-windows` |
| Metrics | `GET /api/tenants/{tenant_id}/devices/{device_id}/metrics/health` |
| Native WinBox | `POST /api/tenants/{tenant_id}/devices/{device_id}/winbox-session` |
| Network topology | `GET /api/tenants/{tenant_id}/topology` |
| Reports | `POST /api/tenants/{tenant_id}/reports/generate` |
| SMTP settings | `GET /api/settings/smtp` |
| SNMP profiles | `GET /api/tenants/{tenant_id}/snmp-profiles` |
| Sectors | `GET /api/tenants/{tenant_id}/sites/{site_id}/sectors` |
| Signal history | `GET /api/tenants/{tenant_id}/devices/{device_id}/signal-history` |
| Site alerts | `POST /api/tenants/{tenant_id}/sites/{site_id}/alert-rules` |
| Sites | `GET /api/tenants/{tenant_id}/sites` |
| System Health | `GET /api/system-health` |
| Templates | `GET /api/tenants/{tenant_id}/templates` |
| Tenants | `GET /api/tenants` |
| The Dude | `GET /api/tenants/{tenant_id}/dude` |
| Transparency | `GET /api/tenants/{tenant_id}/transparency-logs` |
| Users | `GET /api/tenants/{tenant_id}/users` |
| WireGuard | `GET /api/tenants/{tenant_id}/vpn` |
| Wireless issues | `GET /api/tenants/{tenant_id}/fleet/wireless-issues` |

## Health Checks

| Endpoint | Type | Description |
|----------|------|-------------|
| `GET /health` | Liveness | Always returns 200 if the API process is alive. Response includes `version`. |
| `GET /health/ready` | Readiness | Returns 200 only when PostgreSQL, Redis, and NATS are all healthy. Returns 503 otherwise. |
| `GET /api/health` | Liveness | Backward-compatible alias under `/api` prefix. |

### System Health (9.15)

`GET /api/system-health` requires `super_admin`. Results cover every organization. Select `view=services` (default), `api` or `poller` and `window=1h` (default), `6h`, `24h` or `7d`. The API runs fixed queries. It accepts no custom PromQL or destination.

The response status is `disabled` when monitoring is off, `unavailable` when every query failed, or `ready`. A ready response contains `end` and `step` in seconds and a `panels` object. Each panel holds series with a name and timestamp/value pairs. An empty array indicates no series. A null panel indicates a query failure. Non-finite samples become null. Endpoint and status tables always cover the last hour.

## Rate Limiting

- Per client IP per minute, 5 login attempts and 10 token refreshes
- General endpoints: no global rate limit (per-route limits may apply)

Rate limit violations return HTTP 429 with a JSON error body.

## Error Format

All error responses use a standard JSON format:

```json
{
  "detail": "Human-readable error message"
}
```

HTTP status codes follow REST conventions:

| Code | Meaning |
|------|---------|
| 400 | Bad request / validation error |
| 401 | Unauthorized (missing or expired token) |
| 403 | Forbidden (insufficient RBAC permissions) |
| 404 | Resource not found |
| 409 | Conflict (duplicate resource) |
| 422 | Unprocessable entity (Pydantic validation) |
| 429 | Rate limit exceeded |
| 500 | Internal server error |
| 503 | Service unavailable (readiness check failed) |

## RBAC Roles

Endpoints enforce role-based access control. The four roles in descending privilege order:

| Role | Scope | Description |
|------|-------|-------------|
| `super_admin` | Global (no tenant) | Full platform access, tenant management |
| `admin` | Tenant | Full access within their tenant |
| `operator` | Tenant | Device operations, config changes |
| `viewer` | Tenant | Read-only access |

## Sites

Manage tower/site locations and assign devices to them.

| Method | Endpoint | RBAC | Description |
|--------|----------|------|-------------|
| `GET` | `/api/tenants/{tenant_id}/sites` | viewer | List all sites with health rollup |
| `GET` | `/api/tenants/{tenant_id}/sites/{site_id}` | viewer | Get a single site with health rollup |
| `POST` | `/api/tenants/{tenant_id}/sites` | operator | Create a site |
| `PUT` | `/api/tenants/{tenant_id}/sites/{site_id}` | operator | Update a site |
| `DELETE` | `/api/tenants/{tenant_id}/sites/{site_id}` | admin | Delete a site |
| `POST` | `/api/tenants/{tenant_id}/sites/{site_id}/devices/{device_id}` | operator | Assign a device to a site |
| `DELETE` | `/api/tenants/{tenant_id}/sites/{site_id}/devices/{device_id}` | operator | Remove a device from a site |
| `POST` | `/api/tenants/{tenant_id}/sites/{site_id}/devices/bulk-assign` | operator | Bulk-assign devices to a site |

## Sectors

Manage radio sectors within a site and assign devices to them.

| Method | Endpoint | RBAC | Description |
|--------|----------|------|-------------|
| `GET` | `/api/tenants/{tenant_id}/sites/{site_id}/sectors` | viewer | List sectors for a site with device counts |
| `POST` | `/api/tenants/{tenant_id}/sites/{site_id}/sectors` | operator | Create a sector |
| `PUT` | `/api/tenants/{tenant_id}/sites/{site_id}/sectors/{sector_id}` | operator | Update a sector |
| `DELETE` | `/api/tenants/{tenant_id}/sites/{site_id}/sectors/{sector_id}` | admin | Delete a sector |
| `PUT` | `/api/tenants/{tenant_id}/devices/{device_id}/sector` | operator | Set or clear a device's sector assignment |

## Wireless Links

Read-only endpoints for wireless link topology, RF stats, and registrations.

| Method | Endpoint | RBAC | Description |
|--------|----------|------|-------------|
| `GET` | `/api/tenants/{tenant_id}/links` | viewer | List all wireless links (optional `state` and `device_id` query filters) |
| `GET` | `/api/tenants/{tenant_id}/devices/{device_id}/links` | viewer | List links where the device is AP or CPE |
| `GET` | `/api/tenants/{tenant_id}/sites/{site_id}/links` | viewer | List links where either side belongs to the site |
| `GET` | `/api/tenants/{tenant_id}/devices/{device_id}/registrations` | viewer | Latest wireless registration data per MAC |
| `GET` | `/api/tenants/{tenant_id}/devices/{device_id}/rf-stats` | viewer | Latest RF monitor stats per interface |
| `GET` | `/api/tenants/{tenant_id}/devices/{device_id}/unknown-clients` | viewer | Wireless clients whose MAC doesn't match any known device |

## Signal History

Time-bucketed signal strength trending for wireless clients.

| Method | Endpoint | RBAC | Description |
|--------|----------|------|-------------|
| `GET` | `/api/tenants/{tenant_id}/devices/{device_id}/signal-history` | viewer | Get signal history for a client MAC |

Query parameters:

- `mac_address` (required) -- client MAC address
- `range` -- time range: `24h`, `7d`, or `30d` (default `7d`)

## Site Alerts

Site-scoped alert rules and alert events.

### Alert Rules

| Method | Endpoint | RBAC | Description |
|--------|----------|------|-------------|
| `GET` | `/api/tenants/{tenant_id}/sites/{site_id}/alert-rules` | viewer | List alert rules (optional `sector_id` filter) |
| `GET` | `/api/tenants/{tenant_id}/sites/{site_id}/alert-rules/{rule_id}` | viewer | Get a single alert rule |
| `POST` | `/api/tenants/{tenant_id}/sites/{site_id}/alert-rules` | operator | Create an alert rule |
| `PUT` | `/api/tenants/{tenant_id}/sites/{site_id}/alert-rules/{rule_id}` | operator | Update an alert rule |
| `DELETE` | `/api/tenants/{tenant_id}/sites/{site_id}/alert-rules/{rule_id}` | operator | Delete an alert rule |

### Alert Events

| Method | Endpoint | RBAC | Description |
|--------|----------|------|-------------|
| `GET` | `/api/tenants/{tenant_id}/sites/{site_id}/alert-events` | viewer | List alert events (optional `state` filter, `limit` up to 200) |
| `POST` | `/api/tenants/{tenant_id}/alert-events/{event_id}/resolve` | operator | Resolve an active alert event |
| `GET` | `/api/tenants/{tenant_id}/alert-events/count` | viewer | Active alert event count (notification badge) |

## Config Backups

Device config backup timeline, restore, and schedule management. All routes are scoped under `/api/tenants/{tenant_id}/devices/{device_id}/config/`.

### Backup Timeline

| Method | Endpoint | RBAC | Description |
|--------|----------|------|-------------|
| `GET` | `.../config/backups` | viewer | List backup timeline for a device (newest first) |
| `POST` | `.../config/backups` | operator | Trigger a manual config backup |
| `POST` | `.../config/checkpoint` | operator | Create a checkpoint (named restore point) |
| `GET` | `.../config/backups/{commit_sha}/export` | viewer | Download export.rsc text for a backup version |
| `GET` | `.../config/backups/{commit_sha}/binary` | viewer | Download backup.bin for a backup version |

### Restore

| Method | Endpoint | RBAC | Description |
|--------|----------|------|-------------|
| `POST` | `.../config/preview-restore` | operator | Preview impact analysis before restoring a config version |
| `POST` | `.../config/restore` | operator | Restore a config version: resets the router and runs the stored export. **Reboots the router.** `409` with the reason if the export would not bring TOD's access back |
| `POST` | `.../config/emergency-rollback` | operator | Load the binary backup saved on the router before the most recent push. **Reboots the router.** `409` and a critical alert if that file is not on the router |

The synchronous restore and emergency rollback endpoints answer `200` with `status` `committed`, `reverted` (restore only: the export did not import and the router loaded its pre-restore backup) or `failed`, and a `message`. Anything but `committed` raises a critical alert. The request stays open while the router reboots, up to `CONFIG_RESTORE_REBOOT_TIMEOUT_SECONDS` plus about a minute.

### Background history restore

The web client uses `POST .../config/restore-jobs` with `{"commit_sha":"<revision>"}`. A `202` returns a job ID and queued status. Poll `GET .../config/restore-jobs/{job_id}` for progress. Both routes require operator access or a tenant key with `config:write`. States are `queued`, `preparing`, `backing_up`, `verifying` and a final `committed`, `reverted`, `failed` or `refused` with a message. Refusal before reset does not raise a restore failure alert.

Redis retains results for 24 hours. In-progress status expires after 15 minutes without an update. The API worker runs the job once and does not replay it after restart. A missing status does not establish the outcome. Inspect the device and history before starting another job.

### Schedules

| Method | Endpoint | RBAC | Description |
|--------|----------|------|-------------|
| `GET` | `.../config/schedules` | viewer | Get effective backup schedule (device override or tenant default) |
| `PUT` | `.../config/schedules` | operator | Create or update device-specific schedule override |

### Config Snapshot

| Method | Endpoint | RBAC | Description |
|--------|----------|------|-------------|
| `POST` | `.../config-snapshot/trigger` | operator | Trigger immediate config snapshot via the Go poller (NATS) |

## Remote Access

SSH terminal and WinBox tunnel sessions. All routes are scoped under `/api/tenants/{tenant_id}/devices/{device_id}/`. Requires operator role or above.

| Method | Endpoint | RBAC | Description |
|--------|----------|------|-------------|
| `POST` | `.../winbox-session` | operator | Open a WinBox tunnel (returns tunnel_id, host, port, winbox:// URI) |
| `DELETE` | `.../winbox-session/{tunnel_id}` | operator | Close a WinBox tunnel (idempotent) |
| `POST` | `.../ssh-session` | operator | Create a single-use SSH WebSocket session token (120s TTL) |
| `GET` | `.../sessions` | operator | List active WinBox tunnels and remote sessions for a device |

The single-use SSH token expires after 120 seconds. It authorises a subsequent WebSocket connection at `/ws/ssh?token=<token>`.

## WinBox Remote (Browser)

Xpra-based in-browser WinBox sessions. All routes are scoped under `/api/tenants/{tenant_id}/devices/{device_id}/winbox-remote-sessions/`. Requires operator role or above.

| Method | Endpoint | RBAC | Description |
|--------|----------|------|-------------|
| `POST` | `.../winbox-remote-sessions` | operator | Create a browser WinBox session |
| `GET` | `.../winbox-remote-sessions` | operator | List active sessions for a device |
| `GET` | `.../winbox-remote-sessions/{session_id}` | operator | Get session status |
| `DELETE` | `.../winbox-remote-sessions/{session_id}` | operator | Terminate a session (idempotent) |
| `GET` | `.../winbox-remote-sessions/{session_id}/xpra/{path}` | operator | Proxy Xpra HTML5 client files |
| `WS` | `.../winbox-remote-sessions/{session_id}/ws` | operator | WebSocket proxy (browser to Xpra worker) |

Session creation returns a `websocket_path` for the Xpra WebSocket connection. Sessions enforce idle timeout (default 600s) and max lifetime (default 7200s).

## Multi-Tenancy

Tenant isolation is enforced at the database level via PostgreSQL Row-Level Security (RLS). The `app_user` database role automatically filters all queries by the authenticated user's `tenant_id`. Super admins operate outside tenant scope.

## Organization operations (9.15)

Organization and system administrators use `/api/tenants/{tenant_id}/operations`. All device and snapshot references must belong to this organization.

| Request relative to Operations | Purpose |
|---|---|
| GET `?minutes=5` | Coverage age threshold of 1–1440 minutes, backup status, baseline state and correlated offline incidents |
| POST `/timeline` | Supply a JSON array of device UUIDs in the `devices` field, up to 10,000. Returns up to 200 events in descending time order. |
| PUT `/{device_id}/dependency` | Set `upstream_id` to a device UUID or null. Cycles return 409. |
| PUT `/{device_id}/baseline/{snapshot_id}` | Approve the latest snapshot. A superseded selection returns 409. |
| POST `/{device_id}/verify` | Open both files of the latest Transit-protected backup on the server. Returns 409 if verification cannot complete. |

## System inspection (9.15)

System administrators can use `GET /api/system-health/checks` for a point-in-time service, storage and backup readiness report. `GET /api/system-health/diagnostics` generates a ZIP containing the aggregate checks and a README. Both endpoints work without Prometheus and disable browser caching. Read `passed` and each check's `ok` value. HTTP success means the report was generated even if a service is down.
