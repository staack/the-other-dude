# TOD 9.15 development guide

This guide covers the 9.15 branch only. Use a test organization and synthetic inventory. The [roadmap](../ROADMAP.md) lists features still in development. No extra database migration is required beyond the 9.14 schema (045). Build the frontend from this branch to see the new controls.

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

Use **1** for devices, **2** for firing events, **/** to search devices and **Enter** to apply. Arrow keys select rows and change pages. **r** reloads, **t** toggles Beacon and Sonar, and **q** quits. The client is read-only and refreshes on request. Firing events can include silenced alerts, so the count can differ from the unsilenced badge.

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

Each run creates a fresh temporary database and notes directory, inserts records keyed by IP within that batch, verifies every row and optionally filters by name or address. The temporary directory is removed on normal exit. No personal Brain or shared RKS service is needed. RKS search here uses structured records and excludes the wildcard characters `%` and `_`.

1. Choose RouterOS or SNMP in **Add Device**, then **Add Multiple**. Use separate batches for different profiles or device types.
2. Open the JSON preview. The browser checks its organization and compares names and addresses with existing devices. These checks are a snapshot. Review the provenance and every target before sharing credentials with a device.
3. Select eligible rows and an appropriate credential profile. No rows are preselected. **Add** submits the selection through the existing Bulk Add API and can initiate network contact and monitoring.
4. Review per-device results. Successful additions persist if other rows fail. Reopen a preview to check inventory again before retrying. Remove source and preview files when finished.

Only device names and IPv4 addresses transfer. Database archives, scripts, passwords, descriptions, map positions and probes are outside this preview. There is no automatic import rollback or preflight license calculation yet.

## Forecast capacity

In **Fleet Health → Capacity forecast**, organization administrators can select a device to see CPU, memory and disk utilization. For receive and transmit estimates, select an interface and enter its actual link capacity in decimal Mbps. Selecting a different interface clears the previous speed.

The model uses the last 28 days of complete six-hour UTC buckets. A day needs at least three buckets. Estimates require 80% bucket coverage, 23 usable days, an observation in the latest bucket, a usable day within the first two days and no two consecutive missing days. Coverage describes buckets, not individual polls.

The forecast fits a straight line to daily means. It reports an existing 90% threshold breach, stable or declining usage, or an uncertain trend when the fit is weak. A rising trend with R² of at least 0.60 yields an approximate time to 90% utilization, capped at a 90-day outlook. Short spikes can be hidden by averaging. The estimate is a planning aid and triggers no automated actions.

## Development checks

```sh
(cd frontend && npm test && npm run build)
cd terminal
cargo fmt --check
cargo clippy --locked --all-targets -- -D warnings
cargo test --locked
TOD_TEST_RKS=/opt/rks/bin/rks cargo test --locked --test preview -- --ignored
```
