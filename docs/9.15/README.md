# TOD 9.15 setup guide

[View the illustrated walkthrough](screenshots.md). Use a test organization and synthetic inventory. The [roadmap](../ROADMAP.md) lists features still in development. Run the standard backend migration through schema 051 for stored Dude imports and VPN monitoring. Build the frontend from this branch to see the new controls.

## AI Agent Access

Use [scoped keys](../API.md#ai-agent-access) for authorized automation. Check [the complete method list](api-key-routes.md) for changes before upgrading. Protected routes without a listed scope require a user session. Review existing write grants, particularly enrollment and inventory edits with `devices:write`.

## Build the terminal tools

From the checkout root with Rust and Cargo installed, run the following commands.

```sh
cargo build --locked --release --manifest-path terminal/Cargo.toml
terminal/target/release/tod --help
```

The examples assume this binary is on your PATH as `tod`. Only the optional staging step needs an RKS executable.

## Log in with an SSH key

The terminal runs on the SSH gateway. Each operator uses a dedicated, restricted account for one TOD organization. The gateway authenticates to TOD over HTTPS. The operator only needs an SSH key and a verified host key. This does not change web sign-in or router access.

### Gateway administration

Use an isolated OpenSSH instance or a dedicated account with no other login path. Never assign the forced command to your normal maintenance account. Install the binary at an administrator-controlled path. For each operator, create a separate TOD API key scoped to **devices:read** and **alerts:read** in the target organization. Provision it through your secret manager as a regular file readable only by that gateway account (mode 0600 in a protected directory). Keep it out of shell arguments, logs and the checkout.

Example for a dedicated OpenSSH instance with one login. Replace the sample host, account, key path and organization UUID. Ensure the server accepts no client-supplied environment overrides such as `SSH_USER_AUTH`. Validate the isolated configuration with `sshd -t -f <config>` before starting it.

```text
AllowUsers tod-alice
AuthenticationMethods publickey
PubkeyAuthentication yes
PasswordAuthentication no
KbdInteractiveAuthentication no
ExposeAuthInfo yes
PermitTTY yes
DisableForwarding yes
PermitUserRC no
PermitUserEnvironment no
ForceCommand /usr/local/bin/tod tui --server https://monitor.example.org --tenant 00000000-0000-4000-8000-000000000001 --key-file /etc/tod/alice.key
```

Install the operator's **public** key in the account's authorized keys with the options `restrict,pty`. Keep the account's shell startup files and SSH configuration under administrative control. OpenSSH enforces authentication and command restrictions. The TUI additionally checks the authentication record supplied by OpenSSH and rejects missing or mixed methods and remote commands. Local processes with the gateway account's privileges can read its API key, so do not share that account or grant it shell access.

Verify a wrong key is refused and a valid key opens the terminal. To revoke access, remove the public key, terminate existing sessions and revoke the corresponding TOD key. The API sees the gateway key's identity and scopes. It does not inherit an operator's web session.

### Operator workstation

Verify the gateway fingerprint independently and provision its host key in known_hosts. Unlock a passphrase-protected identity in your local agent before connecting. The optional launcher uses OpenSSH in batch mode with strict host key checking, no forwarding and no local SSH config. Use `-p` for a custom port or `--known-hosts` for a dedicated trust file.

```sh
tod connect -i ~/.ssh/tod_alice tod-alice@monitor.example.org
```

A workstation with just OpenSSH can use the same gateway.

```sh
ssh -t -o BatchMode=yes -o IdentitiesOnly=yes -o PreferredAuthentications=publickey -o StrictHostKeyChecking=yes -i ~/.ssh/tod_alice tod-alice@monitor.example.org
```

Use **1** for devices, **2** for firing events, **/** to search devices and **Enter** to apply. Arrow keys select rows and change pages. **r** reloads, **t** toggles Beacon and Sonar, and **q** quits. Device totals cover the entire organization even during search. The selected row shows the last CPU and memory readings, uptime, model and last contact. Missing values appear as dashes. The gateway reads the organization fleet summary, so its API key needs **devices:read**. This scope check also applies to other API clients of the tenant fleet summary.

Both views reload every 30 seconds. Add `--refresh-seconds 60` to the forced command to change the interval (10–3600 seconds). Search entry and confirmation prompts pause the timer. Firing events include silenced alerts, so the count can differ from the unsilenced badge.

### Optional alert actions

The default gateway is read-only. To allow an operator to act on firing alerts, grant that account’s TOD API key **alerts:write** in addition to both read scopes and append `--allow-alert-actions` to its administrator-controlled forced command. Leave this flag off for read-only accounts.

Press **a** to acknowledge the selected alert or **s** to silence it for 60 minutes. Check the selected alert and press uppercase **Y** to confirm. Escape cancels. The command targets the selected event ID. If the outcome is uncertain, refresh before retrying. The API attributes acknowledgements to the user associated with the gateway key.

## Preview a device list from The Dude

Export the device list as a UTF-8 comma-separated CSV. Use a sanitized export containing only device names and individual IPv4 addresses. The parser accepts up to 500 devices and 2 MiB per batch. Empty names, invalid addresses and repeated names or addresses fail the batch. Extra columns are ignored. Only map trusted name and address columns.

```csv
Name,Address
Quarry AP,192.0.2.10
Core,192.0.2.1
```

Use the destination organization UUID shown under **Add Device → Add Multiple → The Dude import**. Run this in a private directory outside your checkout. The JSON contains inventory information.

```sh
umask 077
tod preview devices.csv --tenant "$ORG_ID" > review.json
```

Specify alternate headers with `--name Device --address IP`. For optional RKS staging, provide the absolute path to a trusted RKS executable supporting the version 1 JSON API. Remove `--search` to include the entire batch.

```sh
tod preview devices.csv --tenant "$ORG_ID" --rks /opt/rks/bin/rks --search Quarry > selected.json
```

If a sanitized CSV includes a dependency column, pass `--upstream Parent` to use the column named Parent. Each cell must be blank or contain one upstream IPv4 address in the same batch. Parent rows may follow children. The parser rejects loops, self-references and missing parents before staging. This is a dependency tree, separate from general map links. A filtered preview can reference a parent outside the selection. Bulk Add displays these hints for review and sends only names and IPs. Confirm dependencies separately in Fleet Health.

Each RKS run creates a fresh temporary database and notes directory, inserts records keyed by IP within that batch, verifies every row and optionally filters by name or address. The temporary directory is removed on normal exit. No personal Brain or shared RKS service is needed. RKS search here uses structured records and excludes the wildcard characters `%` and `_`.

1. Choose RouterOS or SNMP in **Add Device**, then **Add Multiple**. Use separate batches for different profiles or device types.
2. Open the JSON preview. The browser checks its organization and compares names and addresses with existing devices. The license estimate adds selected rows to the current **installation-wide** count. It assumes every selected device succeeds. Warnings for unavailable or invalid license information and projected overages are advisory. An unlimited license has no device ceiling. Hosted and managed services still require a commercial agreement at any count. These checks are a snapshot. Review the provenance and every target before sharing credentials with a device.
3. Select eligible rows and an appropriate credential profile. No rows are preselected. **Add** submits the selection through the existing Bulk Add API and can initiate network contact and monitoring.
4. Review per-device results. Successful additions persist if other rows fail. Reopen a preview to check inventory again before retrying. Remove source and preview files when finished.

Bulk Add transfers device names and IPv4 addresses. There is no automatic rollback. Use the separate topology workflow below for maps and monitoring definitions.

## Import a full The Dude database

This experimental reader was tested with a RouterOS 7.23.7 Dude export containing a gzip tar archive, a standalone SQLite user version 2 database and M2 objects. Other releases and object variants are unverified. Use a trusted copy of a Dude database export. RouterOS configuration scripts and ordinary router backups are different formats.

1. Choose a test organization. Copy its UUID from **Network Topology → The Dude maps**. Keep the original export private. It may contain stored credentials. Never upload it to the browser, attach it to an issue or put it in Git.
2. With Python 3.12+ and SQLite deserialize support, run the converter locally from the checkout root. Use a private directory outside the checkout. Replace the sample UUID and paths.

```sh
umask 077
tenant=00000000-0000-4000-8000-000000000001
python3 scripts/dude_export.py /private/path/backup --tenant "$tenant" > /private/path/layout.json
python3 scripts/dude_export.py /private/path/backup --tenant "$tenant" --devices-only > /private/path/devices.json
```

3. Inspect the JSON locally. Names and IPs are sensitive, and names could contain private text. The converter omits credential fields, communities, notification destinations, message bodies, scripts, labels, tool commands, files and history. It accepts up to 64 MiB compressed and expanded, 4,096 archive entries and 50,000 objects. Each device needs a single IPv4 address. The API accepts at most 500 devices and a 2 MiB layout. Unknown fields in the JSON and broken references fail validation.
4. As an organization administrator, open **layout.json** under **The Dude maps**. Preview sends the converted document to TOD for validation. Review the maps, links, submaps, polling settings, probe catalog, service assignments and notification transitions. **Save import** persists the complete layout for the organization. **Replace saved import** overwrites it. Retain the previous JSON privately if you may need to restore it. Organization viewers can see saved layouts. Map coordinates are diagram positions and links imply no upstream dependency.
5. For directly reachable devices, use **devices.json** in Bulk Add separately. For remote devices use [downstream monitoring](#downstream-monitoring) instead. Check routing, authorization and credentials first. Devices behind NAT need a reachable path from the poller and permission for that source address. Import creates no routes. Existing TOD readings appear on exact tenant, hostname and IP matches. A missing reading does not establish that a service is down.

### Probe and alert compatibility

The importer stores selected configuration fields. It never starts source checks, sends notifications or executes scripts. The source enabled state and retry settings describe The Dude. They do not change TOD polling. Link interface indexes do not transfer traffic history.

| Source | TOD behavior |
| --- | --- |
| Built-in CPU, memory and disk function probes | Exact availability, error and value expression triples map to TOD metric names. CPU and memory can show existing readings. |
| Ping and system uptime OID | Show TOD status and device uptime when available. These differ from ping replies and SNMP agent uptime. |
| TCP, custom SNMP, protocol dialogues and unsupported expressions | Review names, ports, OIDs and assignments. Rebuild conditions manually. |
| Email, logging, popup, flash and beep | Review definitions, map associations and transitions. Configure trusted delivery channels in TOD separately. |
| RouterOS commands, indirect calls and other Dude functions | No execution or source transfer. Unrecognized function probes require manual review. |

For a saved map, expand **Service assignments**. For an enabled, matched CPU, memory or disk service on the selected map, choose **Adapt for Alerts**. Enter a new warning threshold in percent and optionally choose an existing TOD channel. The rule uses the map retry count as consecutive TOD polls. Review the disabled rule in Alerts before enabling. This new threshold changes the semantics of an availability check. Changing the saved layout does not remove independently created rules. Repeated layout saves do not create rules.

To retest the original nine-device lab fixture privately, set `TOD_DUDE_TEST_ARCHIVE` to its local path and run `python -m pytest tests/unit/test_dude_export.py` from the backend environment. Remove temporary copies after testing.

## Downstream monitoring

Use one RouterOS 7 WireGuard peer as the gateway for a site's SNMP devices. This version supports individual private IPv4 targets, on-demand ICMP echo and SNMP v2c discovery, and scheduled SNMP polling on UDP 161. No software installation on the monitored devices is needed.

### Deployment

Deploy the API, poller, frontend and rebuilt WireGuard image together. Run migrations through 051 before starting the new poller. The Compose poller needs `WIREGUARD_GATEWAY=wireguard`, its normal network administration capability during startup, and a route for `10.10.0.0/16` through the WireGuard container. The gateway needs IP forwarding, its normal isolation rules and the same configuration volume as the API. The image starts an s6 service that reloads peers, updates a dedicated TOD-WG source NAT chain and publishes handshake status every ten seconds. Retire any external reload scripts that previously ran generated NAT commands.

The remote gateway initiates WireGuard to the reachable TOD server UDP endpoint. Verify that the peer has a recent handshake and that the site can reach the target. Existing peers should use the generated wg-portal interface and permit their tenant tunnel subnet. Review the interface name before applying commands on an existing installation. Do not expose SNMP to the internet.

### Add a target

1. As a tenant or global administrator, open **VPN → Downstream monitoring** and choose the gateway. Set the gateway's site in TOD first if downstream devices should inherit it.
2. Select a device from the saved Dude layout or enter its unique organization-wide name and private IPv4 address. Reserve the address. This updates TOD's WireGuard configuration and consumes one unused host address from the tenant /24. A repeat request for the same name, address and peer reuses the mapping.
3. Review the generated RouterOS rules and apply them on the gateway. They translate the assigned tunnel address to one target for UDP 161 and ICMP echo, and masquerade traffic to the site gateway. Use a read-only SNMP credential restricted to the gateway's LAN address. Review existing routing, firewall policy, return traffic and rule order. The generated rules append to the firewall and do not bypass earlier drops.
4. Allow the reload cycle to complete. Enter the community over the protected TOD connection and choose **Test ping and SNMP**. Verify the returned system name and object ID. ICMP may be filtered separately. Only a successful SNMP test enables **Enroll and start polling**. Enrollment contacts the device again and uses the normal encrypted credential store. Device licensing applies.
5. Verify recurring metrics in the fleet. The inventory uses the tunnel address. The Dude map retains the original IP and matches the enrolled device by tenant, binding and name. The gateway becomes the upstream dependency. While its offline alert is firing, downstream offline and recovery events remain recorded and duplicate notifications are suppressed. A stale handshake alone does not suppress an alert. Child alerts that fire before their parent can still notify.

### Addressing and removal

Each approved target gets a /32 in the gateway peer's AllowedIPs. A site using the same LAN addresses as another site receives different aliases. The server does not route the entire private subnet. The tenant /24 has 253 usable slots shared by gateway peers, monitoring targets and any existing device addresses after reserving the server address. The tunnel range itself cannot be a downstream LAN target. Use distinct names for devices with identical private addresses. This workflow does not perform subnet sweeps or automatically push firewall changes.

To retire a mapping, remove its enrolled device through normal inventory controls only if its data can be retired. Open **Remove mapping**, apply the tagged removal commands to the gateway and then release the address. Clean up all mappings before deleting a gateway or VPN. Preserve a backup before a schema downgrade. Remove released rules before reusing aliases.

### Lab verification

The 9.15 lab used one RouterOS 7.23.7 gateway and four downstream MikroTik routers. A separate poller container reached all four by ICMP and verified their SNMP system names, object IDs and uptime. Withdrawing one /32 stopped traffic to that alias. Restoring it recovered polling without restarting the peer. The test used disposable routing and NATS infrastructure. The database enrollment test used simulated discovery and credential encryption. No production devices were enrolled.

A second test enrolled the four routers in a staging tenant using OpenBao and the built-in WireGuard tunnel. The poller collected interface metrics every 20 seconds. We blocked SNMP traffic for 70 seconds at a time, two routers per test. The other pair kept reporting. With the offline rule set to fire after one failed poll, Mailpit received one offline message and one recovery message per router. All four resumed polling automatically. The tunnel ran on a private lab network. This test did not measure public internet performance.

An SNMP timeout across all requests used to advance **Last seen**. The poller now requires a reply. A partial response can keep a router online even when individual metrics are missing. If the router sends no replies, **Last seen** stays at the last successful poll.

## Forecast capacity

In **Fleet Health → Capacity forecast**, organization administrators can select a device to see CPU, memory and disk utilization. For receive and transmit estimates, select an interface and enter its actual link capacity in decimal Mbps. Selecting a different interface clears the previous speed.

Choose a planning threshold between 60% and 100% in five-point steps. The default is 90%. This view-only setting leaves alert rules untouched. The bars show daily averages, with gaps for missing days and a dashed threshold line.

The model uses the last 28 days of complete six-hour UTC buckets. A day needs at least three buckets. Estimates require 80% bucket coverage, 23 usable days, an observation in the latest bucket, a usable day within the first two days and no two consecutive missing days. Coverage describes buckets, not individual polls.

The forecast fits a straight line to daily means. It reports an existing threshold breach, stable or declining usage, or an uncertain trend when the fit is weak. A rising trend with R² of at least 0.60 yields an approximate time to the chosen utilization threshold, capped at a 90-day outlook. Short spikes can be hidden by averaging. The estimate is a planning aid and triggers no automated actions.

## Development checks

```sh
(cd frontend && npm test && npm run build)
cd terminal
cargo fmt --check
cargo clippy --locked --all-targets -- -D warnings
cargo test --locked
TOD_TEST_RKS=/opt/rks/bin/rks cargo test --locked --test preview -- --ignored
```


## WireGuard recovery in 9.15.3

The remote router initiates the tunnel. Keep its TOD endpoint reachable and retain the generated 25-second keepalive. After a first connection, the WireGuard service remembers the peer’s last authenticated numeric address and port for up to 15 minutes from the handshake. On restart it can try that address if the kernel has no endpoint. A current endpoint always takes precedence, including after NAT changes. An expired or unavailable hint requires the gateway to initiate again.

The service checks peers every five seconds. For a missing handshake or a handshake at least three minutes old, it can request a new handshake with a brief keepalive. It tries at most three times per outage, at least 30 seconds apart. A fresh handshake resets the retry budget. The attempt counter covers the current service run. TOD leaves any existing server-side keepalive policy alone.

In **System Health → Infrastructure**, check the peer’s handshake age and recovery attempts. Verify fresh interface samples on each downstream device separately. If the status feed is more than 20 seconds old, the UI marks it unavailable. If a peer stays stale, check the gateway’s UDP path, NAT mapping, keepalive and allowed addresses.

For 90 seconds after the WireGuard service starts, TOD defers new offline alerts for recently seen SNMP devices mapped to an enabled peer. Polling and device status updates continue. A failed poll after the grace period can raise an alert. Stale status data, unrelated devices and devices last seen at least two minutes ago receive normal alert evaluation. Existing alerts can still resolve.
