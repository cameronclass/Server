#!/usr/bin/env bash
set -euo pipefail

if [ "$#" -lt 1 ] || [ "$#" -gt 2 ]; then
  echo "Usage: sudo $0 <database_name> [username]" >&2
  exit 1
fi
if [ "$(id -u)" -ne 0 ]; then
  echo "Run with sudo: this helper needs Docker and private credential storage." >&2
  exit 1
fi
export LC_ALL=C
PROJECT_DB="$1"
PROJECT_USER="${2:-${PROJECT_DB}_user}"
for NAME in "$PROJECT_DB" "$PROJECT_USER"; do
  if [ "${#NAME}" -gt 63 ] || ! [[ "$NAME" =~ ^[a-z_][a-z0-9_]*$ ]]; then
    echo "Names must match ^[a-z_][a-z0-9_]*$ and fit 63 characters" >&2
    exit 1
  fi
done

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
SECRETS_DIR="${SCRIPT_DIR}/credentials"
SECRETS_FILE="${SECRETS_DIR}/${PROJECT_DB}.env"
umask 077
mkdir -p "$SECRETS_DIR"
chmod 700 "$SECRETS_DIR"
exec 9>"$SECRETS_DIR/.create.lock"
flock -n 9 || { echo 'Another database creation is running' >&2; exit 1; }
if [ -e "$SECRETS_FILE" ]; then
  echo "Credentials already exist: $SECRETS_FILE. Reconcile any partial creation before retrying; no changes made." >&2
  exit 1
fi
if ! docker ps --format '{{.Names}}' | grep -qx 'data-postgres'; then
  echo "PostgreSQL container data-postgres is not running" >&2
  exit 1
fi
pg() {
  docker exec -i data-postgres sh -ec '
    exec psql -X -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d "${POSTGRES_DB:-postgres}" "$@"
  ' sh "$@"
}
if [ "$(pg -At -c "SELECT (EXISTS (SELECT 1 FROM pg_roles WHERE rolname = '${PROJECT_USER}') OR EXISTS (SELECT 1 FROM pg_database WHERE datname = '${PROJECT_DB}'))::int")" != 0 ]; then
  echo "Database or role already exists; no changes made" >&2
  exit 1
fi

PROJECT_PASS="$(openssl rand -hex 24)"
# Persist before any SQL: even an ambiguous connection failure must not lose the password.
(set -o noclobber; printf 'DATABASE_URL=postgresql://%s:%s@data-postgres:5432/%s?schema=public\n' \
  "$PROJECT_USER" "$PROJECT_PASS" "$PROJECT_DB" > "$SECRETS_FILE")
chmod 600 "$SECRETS_FILE"
trap 'echo "Creation incomplete. Credentials retained at $SECRETS_FILE; inspect database/role state before retrying." >&2' ERR
pg >/dev/null <<SQL
CREATE ROLE "${PROJECT_USER}" LOGIN CONNECTION LIMIT 20 PASSWORD '${PROJECT_PASS}';
SQL
# No application can connect before PUBLIC access is revoked.
if ! pg >/dev/null <<SQL
CREATE DATABASE "${PROJECT_DB}" OWNER "${PROJECT_USER}" ALLOW_CONNECTIONS false;
SQL
then
  # Only this invocation created the role. DROP without CASCADE cannot remove owned data.
  if pg -c "DROP ROLE \"${PROJECT_USER}\";" >/dev/null; then
    rm -- "$SECRETS_FILE"
    echo 'Database creation failed; new role removed. It is safe to retry.' >&2
  else
    echo "Database creation outcome is uncertain; credentials retained at $SECRETS_FILE. Inspect state before retrying." >&2
  fi
  exit 1
fi
pg >/dev/null <<SQL
REVOKE CONNECT, TEMPORARY ON DATABASE template1 FROM PUBLIC;
REVOKE CONNECT ON DATABASE "${PROJECT_DB}" FROM PUBLIC;
ALTER DATABASE "${PROJECT_DB}" ALLOW_CONNECTIONS true;
SQL
trap - ERR
echo "Created ${PROJECT_DB} and ${PROJECT_USER}. Credentials: ${SECRETS_FILE}"
echo "Attach your application container (Openship / Arcane / Komodo / Compose) to data-app before using DATABASE_URL."
