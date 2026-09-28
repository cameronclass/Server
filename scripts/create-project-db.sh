#!/usr/bin/env bash
set -euo pipefail

if [ "$#" -lt 1 ] || [ "$#" -gt 2 ]; then
  echo "Usage: $0 <database_name> [username]" >&2
  exit 1
fi

PROJECT_DB="$1"
PROJECT_USER="${2:-${PROJECT_DB}_user}"
for NAME in "$PROJECT_DB" "$PROJECT_USER"; do
  if [ "${#NAME}" -gt 63 ] || ! [[ "$NAME" =~ ^[a-z_][a-z0-9_]*$ ]]; then
    echo "Names must match ^[a-z_][a-z0-9_]*$" >&2
    exit 1
  fi
done

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
SECRETS_DIR="${SCRIPT_DIR}/credentials"
SECRETS_FILE="${SECRETS_DIR}/${PROJECT_DB}.env"
if [ -e "$SECRETS_FILE" ]; then
  echo "Credentials file already exists: $SECRETS_FILE" >&2
  exit 1
fi
if ! docker ps --format '{{.Names}}' | grep -qx 'data-postgres'; then
  echo "PostgreSQL container data-postgres is not running" >&2
  exit 1
fi
if [ "$(docker exec data-postgres psql -X -v ON_ERROR_STOP=1 -At -U postgres -d postgres -c "SELECT (EXISTS (SELECT 1 FROM pg_roles WHERE rolname = '${PROJECT_USER}') OR EXISTS (SELECT 1 FROM pg_database WHERE datname = '${PROJECT_DB}'))::int")" != 0 ]; then
  echo "Database or role already exists; no changes made" >&2
  exit 1
fi

PROJECT_PASS="$(openssl rand -hex 24)"
docker exec -i data-postgres psql -X -v ON_ERROR_STOP=1 -U postgres -d postgres >/dev/null <<SQL
CREATE ROLE "${PROJECT_USER}" LOGIN PASSWORD '${PROJECT_PASS}';
CREATE DATABASE "${PROJECT_DB}" OWNER "${PROJECT_USER}";
REVOKE CONNECT ON DATABASE "${PROJECT_DB}" FROM PUBLIC;
SQL

umask 077
mkdir -p "$SECRETS_DIR"
chmod 700 "$SECRETS_DIR"
printf 'DATABASE_URL=postgresql://%s:%s@data-postgres:5432/%s?schema=public\n' \
  "$PROJECT_USER" "$PROJECT_PASS" "$PROJECT_DB" > "$SECRETS_FILE"
chmod 600 "$SECRETS_FILE"
echo "Created ${PROJECT_DB} and ${PROJECT_USER}. Credentials: ${SECRETS_FILE}"
echo "Attach the Dokploy application to data-app before using the connection."
