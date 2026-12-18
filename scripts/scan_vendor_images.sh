#!/usr/bin/env bash
# Gate every upstream image used directly by Compose, including optional services.
set -euo pipefail
cd "$(dirname "$0")/.."
failed=0
# Mailpit now joins WireGuard in the local build and image scan.
for service in nats; do
    ref=$(awk -v service="$service" '
        /^  [a-zA-Z0-9_-]+:$/ { selected=($1 == service ":") }
        selected && $1 == "image:" { print $2 }
    ' docker-compose.yml docker-compose.observability.yml)
    if [[ ! "$ref" =~ ^[^[:space:]]+@sha256:[a-f0-9]{64}$ ]]; then
        echo "Expected one digest-pinned image for $service" >&2
        failed=1
        continue
    fi
    trivy image --image-src remote --platform linux/amd64 --scanners vuln,secret \
        --severity HIGH,CRITICAL --exit-code 1 "$ref" || failed=1
done
exit "$failed"
