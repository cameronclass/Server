#!/usr/bin/env bash
set -euo pipefail
umask 077

# ==============================================================================
# Server v2 — Isolated Non-Destructive Recovery (PostgreSQL 18, Valkey 9, S3, Mail, Config)
# ==============================================================================

ROOT_DIR=$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)
cd "$ROOT_DIR"
DATA_DIR="${SERVERUP_DATA_DIR:-$(python3 "${ROOT_DIR}/cli/state.py" --resolve-data-dir "$ROOT_DIR" 2>/dev/null || printf '%s' "$ROOT_DIR")}"
export SERVERUP_DATA_DIR="$DATA_DIR"
BACKUPS_DIR="$DATA_DIR/backups"
[[ ! -L "$DATA_DIR" && ! -L "$BACKUPS_DIR" ]] || { echo 'Refusing symlinked backup directory' >&2; exit 1; }
TARGET_FILE=${1:-}
LOCK_FILE="${SERVER_BACKUP_LOCK_FILE:-/run/serverup/backup.lock}"
install -d -m 700 "$(dirname "$LOCK_FILE")" 2>/dev/null || mkdir -p "$(dirname "$LOCK_FILE")"
exec 9>"$LOCK_FILE"
flock -n 9 || { echo 'Backup or restore is already running' >&2; exit 1; }
mkdir -p "$BACKUPS_DIR"
restore_container=''
workdir=$(mktemp -d "${TMPDIR:-$BACKUPS_DIR}/server-restore.XXXXXX")
s3_stage=
cleanup() {
  status=$?
  if [[ "$status" != 0 && -n "$restore_container" ]]; then
    docker stop "$restore_container" >/dev/null || true
    echo "Restore failed; isolated target $restore_container retained for inspection." >&2
  fi
  rm -rf "$workdir"
  if [[ -n "$s3_stage" ]]; then rm -rf "$s3_stage"; fi
}
trap cleanup EXIT

if [[ -z "$TARGET_FILE" ]]; then
  mapfile -t files < <(find "$BACKUPS_DIR" -maxdepth 1 -type f -name '*.age' -print | sort -r)
  ((${#files[@]})) || { echo 'No encrypted backups found' >&2; exit 1; }
  printf '%s\n' 'Available backups:'
  printf '%s\n' "${files[@]}" | nl -w2 -s'. '
  read -r -p 'Choose backup number: ' choice
  [[ "$choice" =~ ^[0-9]+$ ]] && ((choice >= 1 && choice <= ${#files[@]})) || exit 1
  TARGET_FILE=${files[choice-1]}
fi
[[ -f "$TARGET_FILE" && -f "$TARGET_FILE.sha256" ]] || { echo 'Backup or checksum missing' >&2; exit 1; }
TARGET_FILE=$(realpath "$TARGET_FILE")
name=$(basename "$TARGET_FILE")
(cd "$(dirname "$TARGET_FILE")" && sha256sum -c "$name.sha256")

if [[ "$name" == *.age ]]; then
  default_identity="$DATA_DIR/.age-identity"
  [[ -r "$default_identity" ]] || default_identity="$ROOT_DIR/.age-identity"
  [[ -r "$default_identity" ]] || default_identity="$BACKUPS_DIR/.age-identity"
  identity=${BACKUP_AGE_IDENTITY:-$default_identity}
  [[ -r "$identity" ]] || { echo "Age identity unavailable: $identity" >&2; exit 1; }
  name=${name%.age}
  source="$workdir/$name"
  age -d -i "$identity" -o "$source" "$TARGET_FILE"
else
  source=$TARGET_FILE
fi

case "$name" in
  *.sql.gz)
    gzip -t "$source"
    if [[ "$name" == pg_all_databases_* ]]; then
      gzip -dc "$source" | tail -n 20 | grep -qi 'PostgreSQL database cluster dump complete'
    fi
    ;;
  *.tar.gz)
    python3 - "$source" <<'PY_ARCHIVE'
import pathlib, sys, tarfile
with tarfile.open(sys.argv[1], "r:gz") as archive:
    for member in archive:
        path = pathlib.PurePosixPath(member.name)
        if path.is_absolute() or ".." in path.parts:
            raise SystemExit("Unsafe archive member: " + member.name)
        if member.islnk():
            link = pathlib.PurePosixPath(member.linkname)
            if link.is_absolute() or ".." in link.parts:
                raise SystemExit("Unsafe archive member: " + member.name)
        elif not (member.isfile() or member.isdir()):
            raise SystemExit("Unsafe archive member: " + member.name)
PY_ARCHIVE
    ;;
  *.rdb)
    rdb_head=$(head -c 6 "$source")
    [[ "$rdb_head" == VALKEY || "${rdb_head:0:5}" == REDIS ]] || { echo 'Invalid Valkey/Redis RDB header' >&2; exit 1; }
    ;;
  *) echo "Unsupported backup: $name" >&2; exit 1 ;;
esac

printf 'Verified archive: %s\n' "$name"
read -r -p "Restore this archive? Type yes: " answer
[[ "$answer" == yes ]] || exit 0

target=${2:-restore-$(date +%Y%m%d%H%M%S)-$$}
[[ "$target" =~ ^(restore|audit)-[a-zA-Z0-9_-]+$ && ${#target} -le 60 ]] || {
  echo 'Target must be a new restore-* or audit-* name (maximum 60 characters)' >&2; exit 1;
}
new_volume() {
  if docker volume inspect "$target" >/dev/null 2>&1 || docker container inspect "$target" >/dev/null 2>&1; then
    echo "Target already exists: $target" >&2; exit 1
  fi
  docker volume create --label server.restore=true "$target" >/dev/null
}
service_image() {
  local svc="$1" profile="$2" env_file="${DATA_DIR:-$ROOT_DIR}/.env"
  [[ -f "$env_file" ]] || env_file="$ROOT_DIR/.env"
  [[ -f "$env_file" ]] || env_file="$ROOT_DIR/.env.example"
  COMPOSE_PROFILES="$profile" docker compose --env-file "$env_file" -f "$ROOT_DIR/compose.yml" config --format json | \
    python3 -c 'import json,sys; print(json.load(sys.stdin)["services"][sys.argv[1]]["image"])' "$svc"
}
restore_volume() {
  new_volume
  docker run --rm --network none -v "$target:/target" -v "$source:/archive:ro" alpine:3.24@sha256:294b683cb724975bec92580e1e685676bd4b50bda910ddb8c51d4cabeaec77e6 \
    sh -ec 'tar -xzf /archive -C /target'
  echo "Restored into new volume $target. Existing volumes are unchanged."
}

case "$name" in
  pg_all_databases_*.sql.gz|db_*.sql.gz)
    image=${RESTORE_POSTGRES_IMAGE:-$(service_image postgres postgres)}
    new_volume
    admin="restore_admin_$(date +%s)_$$"
    password=$(od -An -N24 -tx1 /dev/urandom | tr -d ' \n')
    # PostgreSQL 18+ mounts /var/lib/postgresql; older PG16/17 uses /var/lib/postgresql/data
    pg_mount="/var/lib/postgresql"
    case "$image" in
      *:1[0-7]|*:1[0-7][.-@]*) pg_mount="/var/lib/postgresql/data" ;;
    esac
    docker run -d --name "$target" --network none \
      -e POSTGRES_USER="$admin" -e POSTGRES_PASSWORD="$password" -e POSTGRES_DB=postgres \
      -v "$target:${pg_mount}" "$image" >/dev/null
    restore_container=$target
    ready=0
    for ((attempt=0; attempt<60; attempt++)); do
      if docker exec "$target" pg_isready -h 127.0.0.1 -U "$admin" -d postgres >/dev/null 2>&1; then ready=1; break; fi
      sleep 1
    done
    [[ "$ready" == 1 ]] || { echo 'Isolated PostgreSQL did not become ready' >&2; exit 1; }
    gzip -dc "$source" | docker exec -i "$target" psql -X -v ON_ERROR_STOP=1 -U "$admin" -d postgres
    docker exec "$target" psql -X -v ON_ERROR_STOP=1 -U "$admin" -d postgres -c '\l'
    echo "Restored into isolated container/volume $target. Inspect with: docker exec -it $target psql -U $admin -d postgres"
    ;;
  valkey_*.rdb|redis_*.rdb)
    image=${RESTORE_VALKEY_IMAGE:-${RESTORE_REDIS_IMAGE:-$(service_image valkey valkey)}}
    new_volume
    docker run --rm --network none -v "$target:/data" -v "$source:/archive:ro" "$image" sh -ec '
      if command -v valkey-check-rdb >/dev/null 2>&1; then
        valkey-check-rdb /archive
        owner="valkey:valkey"
      else
        redis-check-rdb /archive
        owner="redis:redis"
      fi
      cp /archive /data/dump.rdb
      printf "bind 127.0.0.1\ndir /data\nsave \"\"\nappendonly no\n" > /data/kv.conf
      chown -R "$owner" /data
    '
    srv_bin=$(docker run --rm --network none "$image" sh -ec 'command -v valkey-server || command -v redis-server')
    cli_bin=$(docker run --rm --network none "$image" sh -ec 'command -v valkey-cli || command -v redis-cli')
    docker run -d --name "$target" --network none -v "$target:/data" "$image" "$srv_bin" /data/kv.conf >/dev/null
    restore_container=$target
    ready=0
    for ((attempt=0; attempt<60; attempt++)); do
      if docker exec "$target" "$cli_bin" ping 2>/dev/null | grep -qx PONG; then ready=1; break; fi
      sleep 1
    done
    [[ "$ready" == 1 ]] || { echo 'Isolated Valkey/Redis did not become ready' >&2; exit 1; }
    docker exec "$target" "$cli_bin" CONFIG SET appendonly yes | grep -qx OK
    ready=0
    for ((attempt=0; attempt<60; attempt++)); do
      info=$(docker exec "$target" "$cli_bin" INFO persistence)
      if grep -q 'aof_rewrite_in_progress:0' <<< "$info" && grep -q 'aof_last_bgrewrite_status:ok' <<< "$info"; then ready=1; break; fi
      sleep 1
    done
    [[ "$ready" == 1 ]] || { echo 'Valkey/Redis AOF rewrite did not complete' >&2; exit 1; }
    docker exec "$target" sh -ec 'sed -i "s/^appendonly no$/appendonly yes/" /data/kv.conf'
    docker restart "$target" >/dev/null
    ready=0
    for ((attempt=0; attempt<60; attempt++)); do
      if docker exec "$target" "$cli_bin" ping 2>/dev/null | grep -qx PONG; then ready=1; break; fi
      sleep 1
    done
    [[ "$ready" == 1 ]] || { echo 'Restored Valkey/Redis did not restart with AOF' >&2; exit 1; }
    docker exec "$target" "$cli_bin" DBSIZE
    echo "Restored into isolated container/volume $target with AOF enabled. Existing Valkey/Redis is unchanged."
    ;;
  mail_*.tar.gz|sso_pocket_id_*.tar.gz) restore_volume ;;
  config_*.tar.gz)
    [[ ! -L "$BACKUPS_DIR/restored-config" ]] || { echo 'Refusing symlinked restored-config directory' >&2; exit 1; }
    destination="$BACKUPS_DIR/restored-config/$target"
    [[ ! -e "$destination" ]] || { echo 'Recovery directory already exists' >&2; exit 1; }
    mkdir -p "$destination"
    tar -xzf "$source" -C "$destination"
    echo "Recovered configuration into $destination; inspect before copying to a server."
    ;;
  s3_bucket_*.tar.gz)
    bucket=${name#s3_bucket_}
    bucket=${bucket%_????-??-??_??-??-??.tar.gz}
    [[ "$bucket" =~ ^[a-z0-9][a-z0-9.-]*$ ]] || { echo 'Unsafe bucket name' >&2; exit 1; }
    staging_bucket="restore-$(date +%s)-$$"
    s3_stage=$(mktemp -d "$BACKUPS_DIR/.restore-s3.XXXXXX")
    tar -xzf "$source" -C "$s3_stage"
    docker exec data-backup sh -ec '
      export AWS_ACCESS_KEY_ID="$S3_ACCESS_KEY" AWS_SECRET_ACCESS_KEY="$S3_SECRET_KEY" AWS_DEFAULT_REGION=us-east-1
      aws --endpoint-url http://rustfs:9000 s3 mb "s3://$1"
      aws --endpoint-url http://rustfs:9000 s3 sync "/backups/$2" "s3://$1"
    ' sh "$staging_bucket" "$(basename "$s3_stage")"
    echo "Restored $bucket into staging bucket $staging_bucket. Inspect it before manual cutover."
    ;;
  *) echo "Unsupported backup: $name" >&2; exit 1 ;;
esac
echo "Restore complete: $name"
