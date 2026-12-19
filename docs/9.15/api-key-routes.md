# API key permissions in TOD 9.15

Use the [agent access guide](../API.md#ai-agent-access) before issuing a key. Only the operations below accept an API key as authorization. Supply the organization UUID of the key for `{tenant_id}`. Other identifiers must belong to that organization. Read and write scopes are independent. Some reads, including firmware status and restore previews, require additional care because of the data returned.

## alerts:read

- `GET /api/tenants/{tenant_id}/alert-events/count`
- `GET /api/tenants/{tenant_id}/alert-rules`
- `GET /api/tenants/{tenant_id}/alerts/active-count`
- `GET /api/tenants/{tenant_id}/alerts`
- `GET /api/tenants/{tenant_id}/devices/{device_id}/alerts`
- `GET /api/tenants/{tenant_id}/notification-channels`
- `GET /api/tenants/{tenant_id}/sites/{site_id}/alert-events`
- `GET /api/tenants/{tenant_id}/sites/{site_id}/alert-rules/{rule_id}`
- `GET /api/tenants/{tenant_id}/sites/{site_id}/alert-rules`

## alerts:write

- `DELETE /api/tenants/{tenant_id}/alert-rules/{rule_id}`
- `DELETE /api/tenants/{tenant_id}/notification-channels/{channel_id}`
- `DELETE /api/tenants/{tenant_id}/sites/{site_id}/alert-rules/{rule_id}`
- `PATCH /api/tenants/{tenant_id}/alert-rules/{rule_id}/toggle`
- `POST /api/tenants/{tenant_id}/alert-events/{event_id}/resolve`
- `POST /api/tenants/{tenant_id}/alert-rules`
- `POST /api/tenants/{tenant_id}/alerts/{alert_id}/acknowledge`
- `POST /api/tenants/{tenant_id}/alerts/{alert_id}/silence`
- `POST /api/tenants/{tenant_id}/notification-channels/test-smtp`
- `POST /api/tenants/{tenant_id}/notification-channels/{channel_id}/test`
- `POST /api/tenants/{tenant_id}/notification-channels`
- `POST /api/tenants/{tenant_id}/sites/{site_id}/alert-rules`
- `PUT /api/tenants/{tenant_id}/alert-rules/{rule_id}`
- `PUT /api/tenants/{tenant_id}/notification-channels/{channel_id}`
- `PUT /api/tenants/{tenant_id}/sites/{site_id}/alert-rules/{rule_id}`

## config:read

- `GET /api/tenants/{tenant_id}/devices/{device_id}/config-editor/browse`
- `GET /api/tenants/{tenant_id}/devices/{device_id}/config-history`
- `GET /api/tenants/{tenant_id}/devices/{device_id}/config/backups/{commit_sha}/binary`
- `GET /api/tenants/{tenant_id}/devices/{device_id}/config/backups/{commit_sha}/export`
- `GET /api/tenants/{tenant_id}/devices/{device_id}/config/backups`
- `GET /api/tenants/{tenant_id}/devices/{device_id}/config/schedules`
- `GET /api/tenants/{tenant_id}/devices/{device_id}/config/{snapshot_id}/diff`
- `GET /api/tenants/{tenant_id}/devices/{device_id}/config/{snapshot_id}`
- `GET /api/tenants/{tenant_id}/templates/push-status/{rollout_id}`
- `GET /api/tenants/{tenant_id}/templates/{template_id}`
- `GET /api/tenants/{tenant_id}/templates`
- `POST /api/tenants/{tenant_id}/devices/{device_id}/config/preview-restore`
- `POST /api/tenants/{tenant_id}/templates/{template_id}/preview`

## config:write

- `DELETE /api/tenants/{tenant_id}/templates/{template_id}`
- `GET /api/tenants/{tenant_id}/devices/{device_id}/config/restore-jobs/{job_id}`
- `POST /api/tenants/{tenant_id}/devices/{device_id}/config-editor/add`
- `POST /api/tenants/{tenant_id}/devices/{device_id}/config-editor/execute`
- `POST /api/tenants/{tenant_id}/devices/{device_id}/config-editor/remove`
- `POST /api/tenants/{tenant_id}/devices/{device_id}/config-editor/set`
- `POST /api/tenants/{tenant_id}/devices/{device_id}/config-snapshot/trigger`
- `POST /api/tenants/{tenant_id}/devices/{device_id}/config/backups`
- `POST /api/tenants/{tenant_id}/devices/{device_id}/config/checkpoint`
- `POST /api/tenants/{tenant_id}/devices/{device_id}/config/emergency-rollback`
- `POST /api/tenants/{tenant_id}/devices/{device_id}/config/restore-jobs`
- `POST /api/tenants/{tenant_id}/devices/{device_id}/config/restore`
- `POST /api/tenants/{tenant_id}/templates/{template_id}/push`
- `POST /api/tenants/{tenant_id}/templates`
- `PUT /api/tenants/{tenant_id}/devices/{device_id}/config/schedules`
- `PUT /api/tenants/{tenant_id}/templates/{template_id}`

## devices:read

- `GET /api/tenants/{tenant_id}/credential-profiles/{profile_id}/devices`
- `GET /api/tenants/{tenant_id}/credential-profiles/{profile_id}`
- `GET /api/tenants/{tenant_id}/credential-profiles`
- `GET /api/tenants/{tenant_id}/device-groups`
- `GET /api/tenants/{tenant_id}/device-tags`
- `GET /api/tenants/{tenant_id}/devices/{device_id}/clients`
- `GET /api/tenants/{tenant_id}/devices/{device_id}/links`
- `GET /api/tenants/{tenant_id}/devices/{device_id}/metrics/health`
- `GET /api/tenants/{tenant_id}/devices/{device_id}/metrics/interfaces/list`
- `GET /api/tenants/{tenant_id}/devices/{device_id}/metrics/interfaces`
- `GET /api/tenants/{tenant_id}/devices/{device_id}/metrics/snmp/names`
- `GET /api/tenants/{tenant_id}/devices/{device_id}/metrics/snmp`
- `GET /api/tenants/{tenant_id}/devices/{device_id}/metrics/sparkline`
- `GET /api/tenants/{tenant_id}/devices/{device_id}/metrics/wireless/latest`
- `GET /api/tenants/{tenant_id}/devices/{device_id}/metrics/wireless`
- `GET /api/tenants/{tenant_id}/devices/{device_id}/registrations`
- `GET /api/tenants/{tenant_id}/devices/{device_id}/rf-stats`
- `GET /api/tenants/{tenant_id}/devices/{device_id}/signal-history`
- `GET /api/tenants/{tenant_id}/devices/{device_id}/unknown-clients`
- `GET /api/tenants/{tenant_id}/devices/{device_id}`
- `GET /api/tenants/{tenant_id}/devices`
- `GET /api/tenants/{tenant_id}/dude/bindings`
- `GET /api/tenants/{tenant_id}/dude`
- `GET /api/tenants/{tenant_id}/events`
- `GET /api/tenants/{tenant_id}/fleet/summary`
- `GET /api/tenants/{tenant_id}/fleet/wireless-issues`
- `GET /api/tenants/{tenant_id}/links`
- `GET /api/tenants/{tenant_id}/sites/{site_id}/links`
- `GET /api/tenants/{tenant_id}/sites/{site_id}/sectors`
- `GET /api/tenants/{tenant_id}/sites/{site_id}`
- `GET /api/tenants/{tenant_id}/sites`
- `GET /api/tenants/{tenant_id}/snmp-profiles/{profile_id}`
- `GET /api/tenants/{tenant_id}/snmp-profiles`
- `GET /api/tenants/{tenant_id}/topology`

## devices:write

- `DELETE /api/tenants/{tenant_id}/devices/{device_id}/groups/{group_id}`
- `DELETE /api/tenants/{tenant_id}/devices/{device_id}/tags/{tag_id}`
- `DELETE /api/tenants/{tenant_id}/sites/{site_id}/devices/{device_id}`
- `POST /api/tenants/{tenant_id}/device-groups`
- `POST /api/tenants/{tenant_id}/device-tags`
- `POST /api/tenants/{tenant_id}/devices/bulk-add`
- `POST /api/tenants/{tenant_id}/devices/bulk`
- `POST /api/tenants/{tenant_id}/devices/scan`
- `POST /api/tenants/{tenant_id}/devices/{device_id}/groups/{group_id}`
- `POST /api/tenants/{tenant_id}/devices/{device_id}/tags/{tag_id}`
- `POST /api/tenants/{tenant_id}/devices/{device_id}/test-connection`
- `POST /api/tenants/{tenant_id}/devices`
- `POST /api/tenants/{tenant_id}/sites/{site_id}/devices/bulk-assign`
- `POST /api/tenants/{tenant_id}/sites/{site_id}/devices/{device_id}`
- `POST /api/tenants/{tenant_id}/sites/{site_id}/sectors`
- `POST /api/tenants/{tenant_id}/sites`
- `PUT /api/tenants/{tenant_id}/device-groups/{group_id}`
- `PUT /api/tenants/{tenant_id}/device-tags/{tag_id}`
- `PUT /api/tenants/{tenant_id}/devices/{device_id}/sector`
- `PUT /api/tenants/{tenant_id}/devices/{device_id}`
- `PUT /api/tenants/{tenant_id}/sites/{site_id}/sectors/{sector_id}`
- `PUT /api/tenants/{tenant_id}/sites/{site_id}`

## firmware:write

- `GET /api/firmware/versions`
- `GET /api/tenants/{tenant_id}/firmware/overview`
- `GET /api/tenants/{tenant_id}/firmware/rollouts/{rollout_group_id}`
- `GET /api/tenants/{tenant_id}/firmware/upgrades/{job_id}`
- `GET /api/tenants/{tenant_id}/firmware/upgrades`
- `PATCH /api/tenants/{tenant_id}/device-groups/{group_id}/preferred-channel`
- `PATCH /api/tenants/{tenant_id}/devices/{device_id}/preferred-channel`
- `POST /api/tenants/{tenant_id}/firmware/mass-upgrade`
- `POST /api/tenants/{tenant_id}/firmware/rollouts/{rollout_group_id}/abort`
- `POST /api/tenants/{tenant_id}/firmware/rollouts/{rollout_group_id}/resume`
- `POST /api/tenants/{tenant_id}/firmware/upgrade`
- `POST /api/tenants/{tenant_id}/firmware/upgrades/{job_id}/cancel`
- `POST /api/tenants/{tenant_id}/firmware/upgrades/{job_id}/retry`
