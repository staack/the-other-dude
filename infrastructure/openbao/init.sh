#!/bin/sh
# OpenBao Transit initialization script
# Handles first-run init, sealed unseal, and already-unsealed cases

set -e

export BAO_ADDR="http://127.0.0.1:8200"

# ---------------------------------------------------------------------------
# Guard: refuse to re-initialise over storage that should already exist.
#
# Holding a real unseal key for an uninitialised store is never a legitimate
# first run. It means one of two things, and both need a human:
#
#   - the storage was destroyed (`docker compose down -v`, `docker volume
#     prune`), or
#   - the container is pointed at the wrong path.
#
# A genuine first run has no unseal key: .env.example ships it empty, and
# setup.py writes the PLACEHOLDER_RUN_SETUP sentinel until
# the real value is captured, so both read as "no key yet".
# ---------------------------------------------------------------------------
refuse_if_storage_was_lost() {
    # A padded key is still a key. Unseal keys are base64 with no inner spaces.
    _unseal_key="$(printf '%s' "${BAO_UNSEAL_KEY:-}" | tr -d '[:space:]')"

    if [ -z "$_unseal_key" ] || [ "$_unseal_key" = "PLACEHOLDER_RUN_SETUP" ]; then
        return 0
    fi

    cat >&2 <<'GUARD'

═══════════════════════════════════════════════════════════════════════
  REFUSING TO INITIALISE — OpenBao storage is empty but you hold a key
═══════════════════════════════════════════════════════════════════════

BAO_UNSEAL_KEY is set, so this deployment has been initialised before.
The storage at /openbao/data is empty, so that storage is gone or this
container is mounted on the wrong path.

Initialising now would create NEW Transit keys. Every device credential,
config backup body and audit log detail already in your database is
encrypted with the OLD keys and would become permanently unreadable.

Preserve the original environment file and backups.

  Storage destroyed (`docker compose down -v`, `docker volume prune`)?
      Restore it:  ./scripts/restore.sh <your-backup.tar.gz> --sha256 <trusted-digest>

  Wrong mount path?
      Check the openbao volume in docker-compose.yml against where your
      data actually lives, then restart.

  Deliberately starting over, and accepting that all existing encrypted
  data becomes unreadable?
      Clear BAO_UNSEAL_KEY and OPENBAO_TOKEN in your .env file and
      restart. Both are meaningless against a new store.

═══════════════════════════════════════════════════════════════════════

GUARD
    return 1
}

# Sourcing this file for tests defines the functions above without running the
# initialisation flow, which needs a live OpenBao.
if [ -n "${OPENBAO_INIT_SOURCE_ONLY:-}" ]; then
    return 0 2>/dev/null || exit 0
fi

umask 077
fail() { echo "OpenBao: $1" >&2; exit 1; }
missing() { [ -z "$1" ] || [ "$1" = PLACEHOLDER_RUN_SETUP ]; }

# bao status exits 2 for sealed or uninitialized stores. Network errors
# and malformed responses must never be interpreted as a fresh installation.
attempts=0
while :; do
    rc=0
    status=$(bao status -format=json 2>/dev/null) || rc=$?
    case "$rc" in 0|2) break ;; esac
    attempts=$((attempts + 1))
    [ "$attempts" -lt 45 ] || fail "server unavailable"
    sleep 1
done
boolean() {
    printf '%s\n' "$status" | sed -n "s/.*\"$1\"[[:space:]]*:[[:space:]]*\\([a-z]*\\).*/\\1/p"
}
initialized=$(boolean initialized)
sealed=$(boolean sealed)
base=${TOD_RUN_DIR:-/run}
dir="$base/tod-bootstrap"
handoff="$dir/init.json"
mkdir -p "$dir"
chmod 700 "$dir"
case "$initialized:$sealed" in
    false:true)
        refuse_if_storage_was_lost || exit 1
        missing "${BAO_TOKEN:-}" || fail "existing token with empty storage"
        [ ! -e "$handoff" ] || fail "existing handoff with empty storage"
        (set -C; bao operator init -key-shares=1 -key-threshold=1 -format=json > "$handoff") ||
            fail "initialization failed, preserve the bootstrap volume for recovery"
        ;;
    true:true|true:false) ;;
    *) fail "unexpected storage status" ;;
esac

# An interrupted installation may restart before setup saves the environment.
if missing "${BAO_UNSEAL_KEY:-}" || missing "${BAO_TOKEN:-}"; then
    [ -s "$handoff" ] || fail "missing bootstrap credentials, restore the original environment"
    key=$(awk '/"unseal_keys_b64"/ {getline; gsub(/[ ",\r\t]/,""); print; exit}' "$handoff")
    token=$(awk -F'"' '/"root_token"/ {print $4; exit}' "$handoff")
    missing "${BAO_UNSEAL_KEY:-}" || [ "$BAO_UNSEAL_KEY" = "$key" ] || fail "conflicting key"
    missing "${BAO_TOKEN:-}" || [ "$BAO_TOKEN" = "$token" ] || fail "conflicting token"
    BAO_UNSEAL_KEY=$key
    BAO_TOKEN=$token
fi
missing "$BAO_TOKEN" && fail "missing token"
missing "$BAO_UNSEAL_KEY" && fail "missing key"
export BAO_TOKEN
if [ "$sealed" = true ]; then
    # Keep the unseal key out of process arguments.
    printf '%s' "$BAO_UNSEAL_KEY" | bao write sys/unseal key=- >/dev/null 2>&1 ||
        fail "unseal failed"
fi
unset BAO_UNSEAL_KEY key token

# A single-node Raft store elects its leader after unseal. A sealed-state
# transition alone does not make the node ready for policy and token writes.
attempts=0
until wget -qO /dev/null "$BAO_ADDR/v1/sys/health" 2>/dev/null; do
    attempts=$((attempts + 1))
    [ "$attempts" -lt 60 ] || fail "unsealed node did not become active"
    sleep 1
done

bao secrets enable transit 2>/dev/null ||
    bao secrets list -format=json | grep -q '"transit/"' || fail "Transit unavailable"

bao policy write api-policy - <<'POLICY'
path "transit/keys/tenant_*" {
  capabilities = ["create", "read", "update"]
  allowed_parameters = { "type" = ["aes256-gcm96"] }
}
path "transit/decrypt/tenant_*" {
  capabilities = ["update"]
}
path "transit/encrypt/tenant_*" {
  capabilities = ["update"]
}
POLICY
bao policy write poller-policy - <<'POLICY'
path "transit/decrypt/tenant_*" {
  capabilities = ["update"]
}
path "transit/encrypt/tenant_*" {
  capabilities = ["update"]
}
POLICY

# Each read-only consumer sees only its own directory. Rename within that
# directory so readers cannot observe a partial token during rotation.
issue() (
    dest="$base/tod-$1"
    tmp="$dest/.next"
    trap 'rm -f "$tmp"' EXIT
    bao token create -policy="$1-policy" -no-default-policy -renewable=false \
        -ttl=24h -field=token > "$tmp" || exit 1
    [ -s "$tmp" ] && chmod 0444 "$tmp" && mv -f "$tmp" "$dest/token"
)
issue api && issue poller || fail "service token issuance failed"
(
    while sleep 21600; do
        until issue api && issue poller; do
            echo "OpenBao service token refresh failed, retrying in 5 minutes" >&2
            sleep 300
        done
    done
) &
echo "OpenBao Transit initialization complete"
