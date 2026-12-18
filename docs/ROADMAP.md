# 9.15 development

The [9.15 development guide](9.15/README.md) describes what works on this branch and how to test it. The sections below describe the wider goals for 9.15.

| Area | Working on 9.15 | Remaining work |
| --- | --- | --- |
| The Dude | CSV and database device previews, stored maps, probe and notification review, disabled metric rules | Additional export versions, protocol checks, channel translation, import history and rollback |
| VPN monitoring | Per-device WireGuard routes, overlapping LAN addresses, SNMP discovery, ping, Dude assignment and upstream notification suppression | Broader credential support and gateway automation |
| RKS | Optional per-run staging, verified read-back, upstream dependency review and search | Persistent mappings and comparison with PostgreSQL staging |
| Terminal | SSH key-only login, refreshing totals, device metrics and optional alert actions | Permission-aware System Health and guided import review |
| Capacity | Device and interface estimates, adjustable targets and history charts | Fleet-wide outlook and validation against longer field histories |

## Import from MikroTik The Dude

Goal: export an existing monitoring setup from The Dude, preview it in TOD, and bring selected objects into one organization without retyping the inventory.

- Support a guided device-list CSV import as the fallback. Map names, addresses and descriptions with explicit column mapping. The [MikroTik community explanation of CSV](https://forum.mikrotik.com/t/exporting-dude-data/100257) describes how the selected panel limits the exported fields.
- Investigate [The Dude database exports](https://forum.mikrotik.com/t/backup-dude/165985) separately. Test sanitized exports from multiple supported RouterOS versions before committing to a compatibility matrix. Identify the actual format from contents, reject unknown versions, and parse offline with strict size and resource limits. A RouterOS configuration export is a different input.
- Prioritize devices, groups, map positions, links and dependencies. Show which probes and alert thresholds translate, which require review, and which cannot be represented. Keep map coordinates separate from GPS coordinates. Never execute imported scripts or migrate stored credentials. Map devices to existing TOD credential profiles explicitly.
- Show a dry run with conflicts, duplicates, unsupported records, licensing limits and counts before writing to the live inventory. Keep monitoring and notifications inactive until approval. Make retries idempotent, audit the import, discard source files and provide a rollback for objects created by that import. Test cross-organization isolation, malformed files, partial failures and repeated imports.

### Probe and script compatibility

Separate [Dude expressions](https://forum.mikrotik.com/t/if-elseif-in-dude-device-labels-or-functions/103955) used in labels and function probes from [RouterOS scripts](https://help.mikrotik.com/docs/spaces/ROS/pages/47579229/Scripting). Translate a tested subset of read-only OID lookups, comparisons and conditions into TOD checks. Flag unsupported expressions and dependencies in the preview. Treat [ros_command](https://forum.mikrotik.com/t/how-to-pass-tcp-probe-result-json-into-function-probe-in-dude/271872), executable notifications and command-bearing tools as manual review items, including indirect calls. Never run them during parsing, preview or import.

## RKS integration

Use RKS to stage and search import data. Start with The Dude. A reader for each supported format will decode the export, then RKS will hold normalized records in a temporary store isolated by organization and import job.

- Match objects by source, type and ID. Resolve links after loading devices and flag missing references and duplicates in the preview.
- Keep credentials and executable content out of RKS. Discard the temporary store after the job. TOD will apply approved changes through its existing authorization checks and keep durable import mappings in PostgreSQL.
- Compare preview speed, resource use and retry behavior with PostgreSQL staging on the same sanitized exports.

## Terminal user interface (TUI)

Build a standalone Rust client for operators working in a terminal. Start with a keyboard-driven fleet overview, device search, active alerts and device details. Show System Health to system administrators. Support Beacon and Sonar color schemes.

Use a dedicated SSH gateway with public-key authentication. Keep TOD API credentials on the gateway and restrict each login to one organization. Operators should be able to monitor a fleet without running RKS locally. Gate alert changes on explicit permissions and add guided review of The Dude import previews.

## Capacity forecasting

Use storage, bandwidth and device utilization history to estimate when operating limits may be reached. Report sample coverage and uncertainty, and suppress predictions when observations are sparse or interrupted.


## 9.16 — Standalone remote polling agent

Support sites that cannot establish WireGuard or need local collection during WAN outages. Start with an outbound HTTPS connection, single-use enrollment and revocable per-site credentials. Restrict assignments to approved targets and read-only operations. Keep SNMP secrets local where possible. Add bounded buffering, replay deduplication, health reporting, outage grouping and explicit assignment from imported Dude layouts. Keep WireGuard available for sites that already have a compatible router.
