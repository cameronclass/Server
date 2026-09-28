#!/usr/bin/env bash
set -euo pipefail
umask 077

ROOT_DIR=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
cd "$ROOT_DIR"
BACKUPS_DIR="$ROOT_DIR/backups"
TARGET_FILE=${1:-}
stopped_services=()
workdir=$(mktemp -d)
s3_stage=
cleanup() {
  if ((${#stopped_services[@]})); then
    docker compose -f "$ROOT_DIR/docker-compose.yml" start "${stopped_services[@]}" || true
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
  identity=${BACKUP_AGE_IDENTITY:-$BACKUPS_DIR/.age-identity}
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
    tar -tzf "$source" > "$workdir/members"
    while IFS= read -r member; do
      case "$member" in
        /*|../*|*/../*|*/..) echo "Unsafe archive member: $member" >&2; exit 1 ;;
      esac
    done < "$workdir/members"
    ;;
  *.rdb)
    [[ "$(head -c 5 "$source")" == REDIS ]] || { echo 'Invalid Redis RDB header' >&2; exit 1; }
    ;;
  *) echo "Unsupported backup: $name" >&2; exit 1 ;;
esac

printf 'Verified archive: %s\n' "$name"
read -r -p "Restore this archive? Type yes: " answer
[[ "$answer" == yes ]] || exit 0

compose() { docker compose -f "$ROOT_DIR/docker-compose.yml" "$@"; }
stop_services() {
  local service id
  stopped_services=()
  for service in "$@"; do
    id=$(compose ps -q "$service")
    if [[ -n "$id" && $(docker inspect -f '{{.State.Running}}' "$id") == true ]]; then
      stopped_services+=("$service")
    fi
  done
  if ((${#stopped_services[@]})); then
    compose stop "${stopped_services[@]}"
  fi
}
start_services() {
  if ((${#stopped_services[@]})); then
    compose start "${stopped_services[@]}"
  fi
  stopped_services=()
}

restore_volume() {
  local volume=$1
  shift
  stop_services "$@"
  docker run --rm -v "$volume:/target" -v "$source:/archive:ro" alpine:3.22 sh -eu -c '
    umask 077
    [ ! -e /target/.restore-new ] && [ ! -e /target/.restore-old ] || {
      echo "Previous restore staging exists; inspect volume before retry" >&2; exit 1;
    }
    mkdir /target/.restore-new /target/.restore-old
    trap "rm -rf /target/.restore-new /target/.restore-old" EXIT
    tar -xzf /archive -C /target/.restore-new
    swapped=0
    rollback() {
      [ "$swapped" -eq 1 ] || return 0
      for item in /target/* /target/.[!.]* /target/..?*; do
        [ -e "$item" ] || [ -L "$item" ] || continue
        case "$item" in /target/.restore-new|/target/.restore-old) continue ;; esac
        mv "$item" /target/.restore-new/
      done
      for item in /target/.restore-old/* /target/.restore-old/.[!.]* /target/.restore-old/..?*; do
        { [ -e "$item" ] || [ -L "$item" ]; } && mv "$item" /target/ || true
      done
    }
    trap rollback EXIT
    swapped=1
    for item in /target/* /target/.[!.]* /target/..?*; do
      [ -e "$item" ] || [ -L "$item" ] || continue
      case "$item" in /target/.restore-new|/target/.restore-old) continue ;; esac
      mv "$item" /target/.restore-old/
    done
    for item in /target/.restore-new/* /target/.restore-new/.[!.]* /target/.restore-new/..?*; do
      { [ -e "$item" ] || [ -L "$item" ]; } && mv "$item" /target/ || true
    done
    rmdir /target/.restore-new
    trap - EXIT
  '
  start_services
  echo "Previous volume data retained in ${volume}:/target/.restore-old for manual rollback."
}

case "$name" in
  pg_all_databases_*.sql.gz)
    echo 'Full-cluster restore requires an empty isolated PostgreSQL cluster. No live data changed.' >&2
    exit 1
    ;;
  db_*.sql.gz)
    db=${name#db_}
    db=${db%_????-??-??_??-??-??.sql.gz}
    [[ "$db" =~ ^[a-z_][a-z0-9_]*$ ]] || { echo 'Unsafe database name' >&2; exit 1; }
    staging_db="restore_${db:0:30}_$(date +%s)"
    docker exec data-postgres psql -X -v ON_ERROR_STOP=1 -U postgres -d postgres -c "CREATE DATABASE \"$staging_db\""
    gzip -dc "$source" | docker exec -i data-postgres psql -X -v ON_ERROR_STOP=1 -U postgres -d "$staging_db"
    echo "Restored into staging database $staging_db. Inspect it before manual cutover."
    ;;
  redis_*.rdb)
    echo 'Redis RDB checksum and header verified. Automatic restore requires a validated RDB-to-AOF procedure for this Redis image; no live data changed.' >&2
    exit 1
    ;;
  mail_stalwart_etc_*.tar.gz) restore_volume data-stalwart-etc stalwart ;;
  mail_stalwart_data_*.tar.gz) restore_volume data-stalwart-data stalwart bulwark ;;
  mail_bulwark_settings_*.tar.gz) restore_volume data-bulwark-settings bulwark ;;
  mail_bulwark_admin_state_*.tar.gz) restore_volume data-bulwark-admin-state bulwark ;;
  mail_bulwark_admin_*.tar.gz) restore_volume data-bulwark-admin bulwark ;;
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
