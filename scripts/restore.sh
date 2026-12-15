#!/usr/bin/env bash
#
# restore.sh -- Restore a TOD backup produced by scripts/backup.sh.
#
# The script ends by proving the restore worked rather than asserting it: it
# Transit-decrypts a real device credential and a real config backup body
# before printing success. A restore that brings services up but cannot read
# its own ciphertext is the failure mode this whole procedure exists to catch,
# and it is invisible until someone opens a device weeks later.
#
# Usage:
#   ./scripts/restore.sh ARCHIVE.tar.gz --sha256 EXPECTED [--force] [--help]
#
#   --sha256  Verify the archive against a digest from an independent trusted record.
#   --force   Overwrite an existing .env / .env.prod and existing data. Without
#             it the script refuses to clobber a populated install.
#
# Runs unattended: no prompts, non-zero exit on any failure.

set -euo pipefail
umask 077

PROJECT_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
PG_CONTAINER="${PG_CONTAINER:-tod_postgres}"
BAO_CONTAINER="${BAO_CONTAINER:-tod_openbao}"
GIT_STORE_DIR="${GIT_STORE_DIR:-${PROJECT_ROOT}/docker-data/git-store}"
# --env-file matters: compose interpolates ${BAO_UNSEAL_KEY} and ${OPENBAO_TOKEN}
# from .env by default, not from the per-service env_file. Without it OpenBao
# starts with an empty unseal key and cannot open the storage we just restored.
COMPOSE_FILES="${COMPOSE_FILES:--f docker-compose.yml -f docker-compose.prod.yml --env-file .env.prod}"
PG_READY_TIMEOUT="${PG_READY_TIMEOUT:-90}"
BAO_HEALTH_TIMEOUT="${BAO_HEALTH_TIMEOUT:-90}"

FORCE=0
EXPECTED_SHA256=
ARCHIVE=""

log()  { printf '  %s\n' "$*"; }
step() { printf '\n== %s\n' "$*"; }
warn() { printf 'WARNING: %s\n' "$*" >&2; }

die() {
    printf '\nRESTORE ABORTED: %s\n' "$1" >&2
    shift
    for line in "$@"; do printf '  %s\n' "$line" >&2; done
    exit 1
}

usage() { sed -n '2,20p' "${BASH_SOURCE[0]}" | sed 's/^#\{1,2\} \{0,1\}//'; exit 0; }

while [ $# -gt 0 ]; do
    case "$1" in
        --sha256) [ "$#" -ge 2 ] && [[ "$2" =~ ^[[:xdigit:]]{64}$ ]] || die "Expected 64 hexadecimal digits after --sha256."; EXPECTED_SHA256="$2"; shift 2 ;;
        --force) FORCE=1; shift ;;
        -h|--help) usage ;;
        -*) die "Unknown argument: $1" "Run with --help for usage." ;;
        *) ARCHIVE="$1"; shift ;;
    esac
done

[ -n "$ARCHIVE" ] || die "No archive given." "Usage: ./scripts/restore.sh ARCHIVE.tar.gz --sha256 EXPECTED"
[ -n "$EXPECTED_SHA256" ] || die "Supply --sha256 with the archive digest from a separately trusted record."
[ -f "$ARCHIVE" ] || die "Archive not found: ${ARCHIVE}"
ARCHIVE="$(cd "$(dirname "$ARCHIVE")" && pwd)/$(basename "$ARCHIVE")"

command -v docker >/dev/null 2>&1 || die "docker is not on PATH."

command -v python3 >/dev/null 2>&1 || die "Python 3 is required to verify the backup archive."
command -v git >/dev/null 2>&1 \
    || die "git is not on PATH." \
           "It is needed to read a config backup out of the git store, which is" \
           "half of the verification this script performs before reporting success."

compose() { ( cd "$PROJECT_ROOT" && eval docker compose "$COMPOSE_FILES" "$@" ); }

# ---------------------------------------------------------------------------
# Unpack and check the archive against its own manifest
# ---------------------------------------------------------------------------
step "Unpacking archive"
STAGING="$(mktemp -d)"
trap 'rm -rf "$STAGING"' EXIT
PAYLOAD="$(python3 "${PROJECT_ROOT}/scripts/check_backup_archive.py" "$ARCHIVE" "$STAGING" --sha256 "$EXPECTED_SHA256")" \
    || die "Archive verification failed before any services or target volumes were changed."
log "Verified payload checksums and staged archive contents."
if [ -d "$STAGING/bao/core" ]; then
    die "Legacy OpenBao file-backend archive. Restore it with the matching previous release, then follow the offline migration in docs/DEPLOYMENT.md."
fi
[ -f "$STAGING/bao/raft/raft.db" ] || die "OpenBao archive is missing the Raft database."

# ---------------------------------------------------------------------------
# Refuse to clobber a populated install unless told to
# ---------------------------------------------------------------------------
step "Checking the target"
if [ "$FORCE" -eq 0 ]; then
    for existing in "${PROJECT_ROOT}/.env.prod" "${PROJECT_ROOT}/.env"; do
        [ -f "$existing" ] && die "$(basename "$existing") already exists in ${PROJECT_ROOT}." \
            "Restoring would overwrite it, and its BAO_UNSEAL_KEY may be the only" \
            "copy that opens the OpenBao data currently on this host." \
            "Move it aside, or re-run with --force if you are certain."
    done
    if [ -d "$GIT_STORE_DIR" ] && [ -n "$(ls -A "$GIT_STORE_DIR" 2>/dev/null)" ]; then
        die "The git store at ${GIT_STORE_DIR} is not empty." \
            "It holds config backup contents that exist nowhere else." \
            "Move it aside, or re-run with --force."
    fi
fi

compose down --remove-orphans >/dev/null 2>&1 || true
log "Stack is down"

# ---------------------------------------------------------------------------
# Secrets first: compose needs them to interpolate, and OpenBao needs the
# unseal key on its very first start against the restored storage.
# ---------------------------------------------------------------------------
step "Restoring secrets"
# Overridable: a deployment whose compose reads .env rather than .env.prod
# must have its secrets restored to the file its compose actually loads.
ENV_TARGET="${ENV_TARGET:-${PROJECT_ROOT}/.env.prod}"
cp "${PAYLOAD}/env" "$ENV_TARGET"
chmod 600 "$ENV_TARGET"
log "Wrote $(basename "$ENV_TARGET")"

env_value() { sed -n "s/^${1}=//p" "$ENV_TARGET" | tail -1 | tr -d '\r'; }
# An already-exported value wins, so a deployment whose env file names the
# database something other than POSTGRES_DB can still be backed up.
POSTGRES_DB="${POSTGRES_DB:-$(env_value POSTGRES_DB)}"; POSTGRES_DB="${POSTGRES_DB:-tod}"
POSTGRES_USER="${POSTGRES_USER:-$(env_value POSTGRES_USER)}"; POSTGRES_USER="${POSTGRES_USER:-postgres}"

# ---------------------------------------------------------------------------
# Create the containers without starting them, so we can fill OpenBao's
# storage before its entrypoint ever looks at it. Starting it first would let
# init.sh initialise a fresh store and print new credentials, which is exactly
# the confusion this procedure is meant to prevent.
# ---------------------------------------------------------------------------
step "Creating containers"
compose create postgres openbao >/dev/null
log "postgres and openbao created (not started)"

bao_mount="$(docker inspect "$BAO_CONTAINER" \
    --format '{{range .Mounts}}{{if eq .Destination "/openbao/data"}}{{.Type}}|{{.Name}}|{{.Source}}{{end}}{{end}}')"
[ -n "$bao_mount" ] || die "Could not find OpenBao's /openbao/data mount."
bao_mount_type="${bao_mount%%|*}"
bao_rest="${bao_mount#*|}"
if [ "$bao_mount_type" = "volume" ]; then
    bao_target="${bao_rest%%|*}"
else
    bao_target="${bao_rest#*|}"
fi
log "OpenBao storage target: ${bao_mount_type} ${bao_target}"

HELPER_IMAGE="$(docker inspect "$PG_CONTAINER" --format '{{.Config.Image}}')"

if [ "$FORCE" -eq 0 ]; then
    docker run --rm --network none -v "${bao_target}:/dst:ro" "$HELPER_IMAGE" \
        sh -ec 'test -z "$(ls -A /dst)"' \
        || die "OpenBao destination ${bao_target} is already populated. Select a new volume before restoring."
    docker run --rm --network none --volumes-from "${PG_CONTAINER}:ro" "$HELPER_IMAGE" \
        sh -ec 'test ! -f /var/lib/postgresql/data/PG_VERSION' \
        || die "PostgreSQL destination is already initialized. Select a new data directory before restoring."
fi

# ---------------------------------------------------------------------------
# PostgreSQL
# ---------------------------------------------------------------------------
step "Starting PostgreSQL"
compose start postgres >/dev/null
deadline=$(( $(date +%s) + PG_READY_TIMEOUT ))
# The entrypoint uses a temporary socket-only server while initializing PGDATA.
until docker exec "$PG_CONTAINER" pg_isready -h 127.0.0.1 -U "$POSTGRES_USER" -d postgres >/dev/null 2>&1; do
    [ "$(date +%s)" -lt "$deadline" ] || die "PostgreSQL did not become ready in ${PG_READY_TIMEOUT}s."
    sleep 2
done
log "Ready"

source_ext="$(sed -n 's/^timescaledb_version: //p' "${PAYLOAD}/MANIFEST")"
target_ext="$(docker exec "$PG_CONTAINER" psql -XAt -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d postgres \
    -c "SELECT default_version FROM pg_available_extensions WHERE name='timescaledb'")"
if [ -n "$source_ext" ] && [ "$source_ext" != "$target_ext" ]; then
    die "Archive requires TimescaleDB ${source_ext}, target provides ${target_ext}." \
        "Restore using the matching image first, then follow the deployment upgrade procedure."
fi
step "Restoring OpenBao storage"
docker run --rm --network none \
    -v "${bao_target}:/dst" \
    -v "${STAGING}/bao:/in:ro" \
    "$HELPER_IMAGE" \
    sh -ec 'find /dst -mindepth 1 -maxdepth 1 -exec rm -rf {} +; cp -a /in/. /dst/; chown -R 100:1000 /dst' \
    || die "Failed to restore OpenBao storage into ${bao_target}."
log "Transit keys in place"

# ---------------------------------------------------------------------------
# The git store
# ---------------------------------------------------------------------------
step "Restoring the git store"
if [ -f "${PAYLOAD}/git-store.tar.gz" ]; then
    rm -rf "$GIT_STORE_DIR"
    mkdir -p "$GIT_STORE_DIR"
    cp -R "$STAGING/git/." "$GIT_STORE_DIR/"
    log "$(find "$GIT_STORE_DIR" -maxdepth 1 -name '*.git' | wc -l | tr -d ' ') tenant repositories"
else
    log "The archive recorded no git store -- skipping"
fi

step "Restoring roles"
# pg_dumpall emits separate CREATE and ALTER statements for each role. A
# fresh container already has the bootstrap roles. Skip only their exact
# CREATE statements, preserving attributes, memberships and passwords.
docker exec "$PG_CONTAINER" psql -XAt -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d postgres \
    -c "SELECT format('CREATE ROLE %I;', rolname) FROM pg_roles" > "$STAGING/existing-role-creates"
awk 'NR == FNR { existing[$0] = 1; next } !($0 in existing)' \
    "$STAGING/existing-role-creates" "${PAYLOAD}/globals.sql" > "$STAGING/roles.sql"
docker exec -i "$PG_CONTAINER" psql -Xq -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d postgres \
    < "$STAGING/roles.sql" >/dev/null 2>"$STAGING/roles-errors" \
    || die "Restoring database roles failed. Check the archived role definitions and target privileges."
log "Roles applied"

step "Restoring database '${POSTGRES_DB}'"
docker exec "$PG_CONTAINER" dropdb -U "$POSTGRES_USER" --maintenance-db=postgres --if-exists --force -- "$POSTGRES_DB"
docker exec "$PG_CONTAINER" createdb -U "$POSTGRES_USER" --maintenance-db=postgres -O "$POSTGRES_USER" -- "$POSTGRES_DB"
sql=(docker exec "$PG_CONTAINER" psql -X -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d "$POSTGRES_DB")
"${sql[@]}" -c "CREATE EXTENSION IF NOT EXISTS timescaledb" >/dev/null
"${sql[@]}" -c 'SELECT timescaledb_pre_restore()' >/dev/null
if ! docker exec -i "$PG_CONTAINER" pg_restore --exit-on-error -U "$POSTGRES_USER" -d "$POSTGRES_DB" \
        < "${PAYLOAD}/database.dump" > "$STAGING/pg_restore.log" 2>&1; then
    log_path="$(mktemp "${PROJECT_ROOT}/pg_restore-error.XXXXXXXX")"
    cp "$STAGING/pg_restore.log" "$log_path"
    die "Database restore failed. See ${log_path}. Keep the application stopped and retry from a clean target."
fi
"${sql[@]}" -c 'SELECT timescaledb_post_restore()' >/dev/null

psql_one() {
    "${sql[@]}" -Atc "$1"
}

# A restore that leaves no devices table has failed, whatever pg_restore said.
for table in devices tenants config_backup_runs system_settings; do
    [ "$(psql_one "SELECT to_regclass('public.${table}') IS NOT NULL")" = "t" ] \
        || die "Table '${table}' is missing after the restore." \
               "The dump did not apply. Check the pg_restore log above."
done
log "Schema present"
log "$(psql_one 'SELECT count(*) FROM devices') devices, $(psql_one 'SELECT count(*) FROM config_backup_runs') config backup runs, license $(psql_one "SELECT CASE WHEN EXISTS (SELECT 1 FROM system_settings WHERE key='license_key') THEN 'present' ELSE 'none' END")"

# ---------------------------------------------------------------------------
# OpenBao
# ---------------------------------------------------------------------------
step "Starting OpenBao"
compose start openbao >/dev/null
deadline=$(( $(date +%s) + BAO_HEALTH_TIMEOUT ))
until docker exec "$BAO_CONTAINER" wget -qO- http://127.0.0.1:8200/v1/sys/health 2>/dev/null \
        | grep -q '"sealed":false'; do
    [ "$(date +%s)" -lt "$deadline" ] \
        || die "OpenBao did not unseal within ${BAO_HEALTH_TIMEOUT}s." \
               "The restored BAO_UNSEAL_KEY does not open the restored storage," \
               "or the storage did not restore cleanly. Check 'docker logs ${BAO_CONTAINER}'." \
               "Do NOT let it re-initialise: that would orphan the ciphertext for good."
    sleep 2
done
log "Unsealed with the restored key"

# ---------------------------------------------------------------------------
# Verification -- the reason this script exists
#
# Everything above can succeed while leaving a portal that cannot read a single
# credential or config backup. Nothing below prints plaintext; it only reports
# whether the round trip worked.
# ---------------------------------------------------------------------------
step "Verifying the restore can actually decrypt"

transit_decrypt() {
    docker exec "$BAO_CONTAINER" \
        bao write -field=plaintext "transit/decrypt/$1" "ciphertext=$2" 2>/dev/null
}

# --- a device credential -------------------------------------------------
cred_row="$(psql_one "SELECT tenant_id::text || ' ' || encrypted_credentials_transit
                      FROM devices
                      WHERE encrypted_credentials_transit IS NOT NULL
                      LIMIT 1")"

if [ -z "$cred_row" ]; then
    warn "No device has Transit-encrypted credentials, so credential decryption"
    warn "could not be proven. This restore is UNVERIFIED on that point."
    cred_verified="not proven (no Transit credentials in the database)"
else
    if [ -n "$(transit_decrypt "tenant_${cred_row%% *}" "${cred_row#* }")" ]; then
        log "Device credential decrypted"
        cred_verified="verified"
    else
        die "A device credential could NOT be decrypted after the restore." \
            "The database and the Transit keys in this archive do not match." \
            "Every device credential in this restore is unreadable. Stop and" \
            "find the archive whose OpenBao data belongs with this database."
    fi
fi

# --- a config backup body -------------------------------------------------
# Only tier 2 runs are Transit-encrypted; tier 1 is client-side and NULL is
# plaintext, and claiming to have verified either would be a lie.
backup_row="$(psql_one "SELECT r.tenant_id::text || ' ' || r.device_id::text || ' ' || r.commit_sha
                        FROM config_backup_runs r
                        WHERE r.encryption_tier = 2
                        ORDER BY r.created_at DESC
                        LIMIT 1")"

if [ -z "$backup_row" ]; then
    warn "No Transit-encrypted config backup exists, so config backup decryption"
    warn "could not be proven. This restore is UNVERIFIED on that point."
    backup_verified="not proven (no tier-2 config backups in the database)"
else
    set -- $backup_row
    b_tenant="$1"; b_device="$2"; b_sha="$3"
    b_repo="${GIT_STORE_DIR}/${b_tenant}.git"

    [ -d "$b_repo" ] \
        || die "The database references a config backup for tenant ${b_tenant} but" \
               "${b_repo} is not in this archive." \
               "The config backup timeline restored without its contents."

    b_cipher="$(git --git-dir="$b_repo" show "${b_sha}:${b_device}/export.rsc" 2>/dev/null || true)"
    [ -n "$b_cipher" ] \
        || die "Commit ${b_sha} is recorded in the database but is not in the" \
               "restored git store for tenant ${b_tenant}." \
               "The database and the git store in this archive are inconsistent."

    if [ -n "$(transit_decrypt "tenant_${b_tenant}_data" "$b_cipher")" ]; then
        log "Config backup body decrypted (commit ${b_sha:0:8})"
        backup_verified="verified"
    else
        die "A config backup body could NOT be decrypted after the restore." \
            "The git store and the Transit keys in this archive do not match." \
            "Every config backup in this restore is unreadable."
    fi
fi

# ---------------------------------------------------------------------------
if [ -d "$STAGING/git" ]; then
    # Extraction deliberately ignores archive ownership. Assign the recreated
    # store to the API identity after verifying its contents as the operator.
    docker run --rm --network none -v "${GIT_STORE_DIR}:/git-store" "$HELPER_IMAGE" \
        chown -R 1001:1001 /git-store
fi
step "Restore complete"
log "Device credentials:  ${cred_verified}"
log "Config backups:      ${backup_verified}"
echo
log "Bring the rest of the stack up with:"
log "  docker compose ${COMPOSE_FILES} up -d"
echo
log "WireGuard's wg0.conf is derived state and is not in the archive. The API"
log "regenerates it from the database on startup, so bringing the stack up"
log "above completes the restore. On a release before that behaviour existed,"
log "save any tenant's VPN settings once to force a rewrite."
