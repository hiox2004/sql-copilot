#!/bin/bash
# Set up the second sample database: Northwind (PostgreSQL port, pthom/northwind_psql, Ms-PL).
# Run from the repo root in Git Bash:
#     bash scripts/setup_northwind.sh
#
# What it does (idempotent; re-running is safe):
#   1. Downloads northwind.sql and LICENSE from a PINNED commit into data/external/northwind/ (gitignored)
#      and checks each file's SHA-256 before use. Nothing from upstream is committed to this repo.
#   2. Creates database `northwind` in the running t2sql-postgres container if it is missing.
#   3. Loads northwind.sql into it, but only into an empty database (the dump starts with DROP TABLE).
#   4. Applies data/schema_northwind/grants/copilot_ro.sql: the existing read-only role `copilot_ro`
#      gets CONNECT on northwind and SELECT only on non-personal columns. Nothing is written to `saas`.
#
# Role decision: the copilot_ro role is cluster-wide and already read-only with a 10 s statement
# timeout (infra/postgres/init/01_roles.sh). Reusing it means no second password in .env; its
# privileges are per database, so the column grants above are what limits it here.
#
# Trust model: the SHA-256 values below were computed on 2026-11-30 from the commit named below.
# Requires the container to be up:  docker compose -f infra/docker-compose.yml --env-file .env up -d
set -euo pipefail

NW_COMMIT="cd0ef28d66369fbe177778e604e4be0f153c9e5c"  # pthom/northwind_psql, default branch HEAD at pin time
BASE="https://raw.githubusercontent.com/pthom/northwind_psql/${NW_COMMIT}"
SQL_NAME="northwind.sql"
SQL_SHA="0ee30c01ba282f7194f38bf7f99cd6be0470b7ee5f67d0f7ca41fb058d735e0c"
LIC_NAME="LICENSE"
LIC_SHA="113e017bde8b63ce79bcdd00609039dab93bb846a561b8d28c999b6c4bd1906c"

CONTAINER="t2sql-postgres"
DB="northwind"
RO_ROLE="copilot_ro"
EXPECTED_TABLES=14
DOWNLOADS="data/external/northwind"
GRANTS="data/schema_northwind/grants/copilot_ro.sql"

mkdir -p "$DOWNLOADS"

verified() { # file expected_sha256
  [ -f "$1" ] && [ "$(sha256sum "$1" | cut -d' ' -f1)" = "$2" ]
}

fetch() { # name expected_sha256
  local dest="${DOWNLOADS}/$1"
  if verified "$dest" "$2"; then echo "ok (already downloaded): $dest"; return; fi
  echo "downloading $1 ..."
  curl -L --fail --retry 3 -sS -o "$dest.part" "${BASE}/$1"
  mv "$dest.part" "$dest"
  verified "$dest" "$2" || { echo "CHECKSUM MISMATCH for $dest: deleting it"; rm -f "$dest"; exit 1; }
  echo "verified: $dest"
}

# psql inside the container, as the admin role. Only the admin role runs setup; never generated SQL.
psql_admin() { docker exec -i "$CONTAINER" psql -X -v ON_ERROR_STOP=1 -U admin "$@"; }

fetch "$SQL_NAME" "$SQL_SHA"
fetch "$LIC_NAME" "$LIC_SHA"

[ "$(docker inspect -f '{{.State.Running}}' "$CONTAINER" 2>/dev/null)" = "true" ] \
  || { echo "container $CONTAINER is not running; start it first (see CLAUDE.md)"; exit 1; }

role_exists=$(psql_admin -d postgres -tAc "SELECT 1 FROM pg_roles WHERE rolname = '${RO_ROLE}'")
[ "$role_exists" = "1" ] || { echo "role ${RO_ROLE} is missing; it is created by infra/postgres/init/01_roles.sh"; exit 1; }

if [ "$(psql_admin -d postgres -tAc "SELECT 1 FROM pg_database WHERE datname = '${DB}'")" != "1" ]; then
  echo "creating database ${DB} ..."
  psql_admin -d postgres -c "CREATE DATABASE ${DB}"
fi

# Load only into an empty database. The dump drops and recreates its own tables, so a partial load
# is refused instead of being patched: drop the database by hand and re-run.
table_count=$(psql_admin -d "$DB" -tAc "SELECT count(*) FROM information_schema.tables WHERE table_schema = 'public'")
if [ "$table_count" = "0" ]; then
  echo "loading ${SQL_NAME} into ${DB} ..."
  psql_admin -d "$DB" < "${DOWNLOADS}/${SQL_NAME}"
elif [ "$table_count" = "$EXPECTED_TABLES" ]; then
  echo "${DB} already loaded (${table_count} tables)"
else
  echo "${DB} has ${table_count} tables, expected 0 or ${EXPECTED_TABLES}; refusing to guess. Drop the database and re-run."
  exit 1
fi

# Read-only access: CONNECT on this database, then the column grants. Role settings are cluster-wide
# and re-asserted here so this script does not depend on how the role was first created.
psql_admin -d postgres -v ro_user="$RO_ROLE" <<'SQL'
GRANT CONNECT ON DATABASE northwind TO :"ro_user";
ALTER ROLE :"ro_user" SET default_transaction_read_only = on;
ALTER ROLE :"ro_user" SET statement_timeout = '10s';
SQL
psql_admin -d "$DB" -v ro_user="$RO_ROLE" < "$GRANTS"

echo
echo "Done. Northwind is in database ${DB}; the read-only role is ${RO_ROLE}."
echo "Next: data/profiles/northwind.yaml, then the dictionary draft (see docs/audit/19-northwind-setup.md)."
