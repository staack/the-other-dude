# 9.15.2 security review

The review starts with the 306 open code scanning alerts on 9.15.1 at
`ddb564f`. Multiple tools can report the same operation. Each dismissal in
GitHub has a reason tied to the code. A successful scan means the tools ran.
It does not certify the absence of vulnerabilities.

## Changes on the patch branch

- Prevent raw exceptions from reaching logs, API errors and job records on the
  reviewed backup, firmware, device probe, template and remote access paths.
  Keep locally generated package diagnoses and cleanup instructions.
- Quote database identifiers in migration 002 with PostgreSQL's identifier
  formatter. This affects fresh installs and downgrades. Existing installs
  do not need to replay the migration.
- Allow only known job columns in background updates and bind the wireless
  link expiry interval as a parameter.
- Report WinBox cache and relay failures at debug level without the payload.

The poller already sets the TLS 1.2 minimum directly after creating the
fallback configuration, before the first dial (#579). Protocol version and
peer verification are separate controls.

## Operational risks retained for compatibility

| Area | Exposure and mitigation | Review again when |
| --- | --- | --- |
| RouterOS TLS (#580, #582) | Automatic mode can retry without verifying the peer. Explicit insecure mode skips verification. A network attacker could impersonate a device. Provision a trusted CA and select CA Verified for authenticated TLS. Automatic mode never retries in plaintext. | Changing defaults or certificate enrollment |
| Setup diagnostics (#2) | The embedded write-only collector token is public. Submissions can be forged. Keep submission opt-in, treat reports as untrusted and limit ingestion at the collector. | Changing collector permissions or seeing abuse |
| WinBox worker (#197) | The internal Xpra WebSocket carries session data without transport encryption. Keep it on an isolated, trusted service network. Do not publish worker ports. Terminate external TLS at the proxy. | Moving workers across hosts or trust boundaries |
| Poller startup (#259) | Route setup starts with elevated privileges before dropping to nobody. Restrict network administration capabilities and control the gateway setting. | Changing container privileges or VPN routing |
| Demo SQL (#270–273) | Sample hashes are public. Never seed live databases with the demo accounts. Use disposable, isolated environments. | Changing seed or provisioning scripts |
| Operator output (#457–473) | Setup can display contact and host metadata. Password fields show generation or presence only. Protect setup transcripts and redact metadata before sharing. | Adding configuration fields or support exports |
| Local tools and paths | The installer, MIB parser and Xpra rely on trusted binaries, configuration and local directories. Restrict write access and run installation from a trusted environment. | Allowing remote configuration of tool paths |
| Best-effort cleanup and notifications | A secondary close, disconnect, negative acknowledgement or probe failure can be ignored. Monitor delivery, redelivery and session cleanup. Reassess if successful teardown becomes necessary for correctness. | Changing message acknowledgement or resource ownership |

Keep real tradeoffs visible. Review dismissals again if the input source,
output encoding, deployment boundary or query construction changes.
