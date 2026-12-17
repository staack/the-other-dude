# 9.15 plans

These features are planned for 9.15. They are unavailable in the 9.14 branch.

## Import from MikroTik The Dude

Goal: export an existing monitoring setup from The Dude, preview it in TOD, and bring selected objects into one organization without retyping the inventory.

- Support a guided device-list CSV import as the fallback. Map names, addresses and descriptions with explicit column mapping. The [MikroTik community explanation of CSV](https://forum.mikrotik.com/t/exporting-dude-data/100257) describes how the selected panel limits the exported fields.
- Investigate [The Dude database exports](https://forum.mikrotik.com/t/backup-dude/165985) separately. Test sanitized exports from multiple supported RouterOS versions before committing to a compatibility matrix. Identify the actual format from contents, reject unknown versions, and parse offline with strict size and resource limits. A RouterOS configuration export is a different input.
- Prioritize devices, groups, map positions, links and dependencies. Show which probes and alert thresholds translate, which require review, and which cannot be represented. Keep map coordinates separate from GPS coordinates. Never execute imported scripts or migrate stored credentials. Map devices to existing TOD credential profiles explicitly.
- Show a dry run with conflicts, duplicates, unsupported records, licensing limits and counts before any write. Keep monitoring and notifications inactive until approval. Make retries idempotent, audit the import, discard source files and provide a rollback for objects created by that import. Test cross-organization isolation, malformed files, partial failures and repeated imports.

### Probe and script compatibility

Separate [Dude expressions](https://forum.mikrotik.com/t/if-elseif-in-dude-device-labels-or-functions/103955) used in labels and function probes from [RouterOS scripts](https://help.mikrotik.com/docs/spaces/ROS/pages/47579229/Scripting). Translate a tested subset of read-only OID lookups, comparisons and conditions into TOD checks. Flag unsupported expressions and dependencies in the preview. Treat [ros_command](https://forum.mikrotik.com/t/how-to-pass-tcp-probe-result-json-into-function-probe-in-dude/271872), executable notifications and command-bearing tools as manual review items, including indirect calls. Never run them during parsing, preview or import.

## Capacity forecasting

Use storage, bandwidth and device utilization history to estimate when operating limits may be reached. Report sample coverage and uncertainty, and suppress predictions when observations are sparse or interrupted.
