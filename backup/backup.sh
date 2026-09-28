#!/bin/sh
set -eu
# Alpine's ash supports pipefail.
# shellcheck disable=SC3040
set -o pipefail
umask 077

exec 9>/tmp/backup.lock
flock -n 9 || { echo 'Backup already running' >&2; exit 1; }

mode=${1:-backup}
case "$mode" in preflight|snapshot-mail|backup) ;; *) echo "Unknown backup mode: $mode" >&2; exit 1 ;; esac
DATE=${BACKUP_RUN_ID:-$(date +%Y-%m-%d_%H-%M-%S)}
case "$DATE" in *[!0-9_-]*|'') echo 'Invalid BACKUP_RUN_ID' >&2; exit 1 ;; esac
BACKUP_DIR=/backups
STEP=preflight
STAGING="${BACKUP_DIR}/.staging-${DATE}"
local_complete=0
mkdir -p "$BACKUP_DIR"

notify() {
  [ -n "${TELEGRAM_BOT_TOKEN:-}" ] && [ -n "${TELEGRAM_CHAT_ID:-}" ] || return 0
  printf 'url = "https://api.telegram.org/bot%s/sendMessage"\n' "$TELEGRAM_BOT_TOKEN" | \
    curl -fsS --max-time 15 -K - -X POST \
    --data-urlencode "chat_id=${TELEGRAM_CHAT_ID}" --data-urlencode "text=$1" >/dev/null 2>&1 || true
}
rotate_local() {
  ls -1t "$BACKUP_DIR"/backup_*.bytes | tail -n +$((keep_count + 1)) | while IFS= read -r old_size; do
    old_date=$(basename "$old_size" .bytes)
    old_date=${old_date#backup_}
    rm -f "$BACKUP_DIR"/*_"$old_date".*.age "$BACKUP_DIR"/*_"$old_date".*.age.sha256 \
      "$BACKUP_DIR"/backup_"$old_date".offsite-ok "$old_size"
  done
}
finish() {
  status=$?
  rm -rf "$STAGING"
  rm -f "$BACKUP_DIR"/*_"$DATE".sql.gz "$BACKUP_DIR"/*_"$DATE".tar.gz "$BACKUP_DIR"/*_"$DATE".rdb
  if [ "$local_complete" -eq 0 ]; then
    rm -f "$BACKUP_DIR"/*_"$DATE".*.age "$BACKUP_DIR"/*_"$DATE".*.age.sha256
  elif [ "$status" -ne 0 ]; then
    rotate_local || true
  fi
  if [ "$status" -ne 0 ]; then
    echo "Backup failed at ${STEP} (exit ${status})" >&2
    notify "Backup FAILED on $(hostname): ${STEP} (exit ${status})"
  fi
}
[ ! -e "${BACKUP_DIR}/backup_${DATE}.bytes" ] || { echo 'Backup run already exists' >&2; exit 1; }
if [ "$mode" = backup ]; then trap finish EXIT; fi
[ -n "${BACKUP_AGE_RECIPIENT:-}" ] || { echo 'BACKUP_AGE_RECIPIENT is required' >&2; exit 1; }
remote_path=${BACKUP_REMOTE_PATH:-/srv/backups/data-server}
case "$remote_path" in /*) ;; *) echo 'BACKUP_REMOTE_PATH must be absolute' >&2; exit 1 ;; esac
case "$remote_path" in *[!a-zA-Z0-9_./-]*|*..*) echo 'Unsafe BACKUP_REMOTE_PATH' >&2; exit 1 ;; esac

# Reserve twice the space used by the last run, with a 2 GiB floor.
# ponytail: sudden data growth can exceed this estimate; use source-size quotas if needed.
previous=0
last_size=$(ls -t "$BACKUP_DIR"/backup_*.bytes 2>/dev/null | head -n 1 || true)
[ -z "$last_size" ] || previous=$(cat "$last_size")
case "$previous" in *[!0-9]*|'') previous=0 ;; esac
minimum=$((2 * 1024 * 1024 * 1024))
needed=$((previous * 2))
[ "$needed" -ge "$minimum" ] || needed=$minimum
free=$(( $(df -Pk "$BACKUP_DIR" | awk 'NR==2 {print $4}') * 1024 ))
[ "$free" -ge "$needed" ] || { echo "Insufficient backup disk space: ${free} free, ${needed} required" >&2; exit 1; }

if [ "$mode" = preflight ]; then exit 0; fi
if [ "$mode" = snapshot-mail ]; then
  [ "${STALWART_OFFLINE:-}" = 1 ] || { echo 'Stop Stalwart before mail snapshot' >&2; exit 1; }
  [ ! -e "$STAGING" ] || { echo 'Mail snapshot already exists' >&2; exit 1; }
  mkdir "$STAGING"
  trap 'rm -rf "$STAGING"' EXIT
  for volume in stalwart_etc stalwart_data bulwark_settings bulwark_admin bulwark_admin_state; do
    source="/backup-sources/${volume}"
    [ -d "$source" ] || { echo "Missing ${source}" >&2; exit 1; }
    tar -cf "${STAGING}/mail_${volume}.tar" -C "$source" .
    tar -tf "${STAGING}/mail_${volume}.tar" >/dev/null
  done
  touch "$STAGING/mail-complete"
  trap - EXIT
  exit 0
fi
[ -f "$STAGING/mail-complete" ] || { echo 'Offline mail snapshot is missing' >&2; exit 1; }

artifact() {
  source=$1
  name=$(basename "$source")
  STEP="encrypt ${name}"
  age -r "$BACKUP_AGE_RECIPIENT" -o "${BACKUP_DIR}/${name}.age" "$source"
  rm -f "$source"
  (cd "$BACKUP_DIR" && sha256sum "${name}.age" > "${name}.age.sha256")
  (cd "$BACKUP_DIR" && sha256sum -c "${name}.age.sha256" >/dev/null)
}

STEP=postgres
export PGPASSWORD="${POSTGRES_PASSWORD:?POSTGRES_PASSWORD is required}"
pg_port=${POSTGRES_PORT:-5432}
pg_isready -h "$POSTGRES_HOST" -p "$pg_port" -U "$POSTGRES_USER" -d "$POSTGRES_DB" >/dev/null
pg_file="${BACKUP_DIR}/pg_all_databases_${DATE}.sql.gz"
pg_dumpall -h "$POSTGRES_HOST" -p "$pg_port" -U "$POSTGRES_USER" | gzip -6 > "$pg_file"
gzip -t "$pg_file"
gzip -dc "$pg_file" | tail -n 20 | grep -qi 'PostgreSQL database cluster dump complete'
artifact "$pg_file"

STEP=redis
export REDISCLI_AUTH="${REDIS_PASSWORD:?REDIS_PASSWORD is required}"
redis_host=${REDIS_HOST:-redis}
started=$(date +%s)
sleep 1
response=$(redis-cli --raw -h "$redis_host" BGSAVE)
case "$response" in 'Background saving started'|'Background saving scheduled') ;; *) echo "Redis BGSAVE failed: $response" >&2; exit 1 ;; esac
attempt=0
while [ "$attempt" -lt 120 ]; do
  info=$(redis-cli -h "$redis_host" INFO persistence)
  if printf '%s\n' "$info" | grep -q '^rdb_bgsave_in_progress:0' &&
     printf '%s\n' "$info" | grep -q '^rdb_last_bgsave_status:ok' &&
     [ "$(printf '%s\n' "$info" | awk -F: '/^rdb_last_save_time:/ {gsub(/\r/, "", $2); print $2}')" -ge "$started" ]; then
    break
  fi
  sleep 1
  attempt=$((attempt + 1))
done
[ "$attempt" -lt 120 ] && [ -s /backup-sources/redis_data/dump.rdb ] || { echo 'Redis RDB snapshot failed' >&2; exit 1; }
redis_file="${BACKUP_DIR}/redis_${DATE}.rdb"
cp /backup-sources/redis_data/dump.rdb "$redis_file"
artifact "$redis_file"

STEP=s3-list
export AWS_ACCESS_KEY_ID="${S3_ACCESS_KEY:?S3_ACCESS_KEY is required}"
export AWS_SECRET_ACCESS_KEY="${S3_SECRET_KEY:?S3_SECRET_KEY is required}"
export AWS_DEFAULT_REGION=us-east-1
s3_url=${S3_ENDPOINT:-http://rustfs:9000}
aws --endpoint-url "$s3_url" s3 ls > "$STAGING/buckets"
awk '$3 != "backups" {print $3}' "$STAGING/buckets" | while IFS= read -r bucket; do
  [ -n "$bucket" ] || continue
  echo "Backing up S3 bucket ${bucket}"
  mkdir -p "$STAGING/s3-${bucket}"
  aws --endpoint-url "$s3_url" s3 sync "s3://${bucket}" "$STAGING/s3-${bucket}" >/dev/null
  tar -czf "${BACKUP_DIR}/s3_bucket_${bucket}_${DATE}.tar.gz" -C "$STAGING/s3-${bucket}" .
  artifact "${BACKUP_DIR}/s3_bucket_${bucket}_${DATE}.tar.gz"
  rm -rf "$STAGING/s3-${bucket}"
done

STEP=mail
for volume in stalwart_etc stalwart_data bulwark_settings bulwark_admin bulwark_admin_state; do
  source="${STAGING}/mail_${volume}.tar"
  [ -s "$source" ] || { echo "Missing mail snapshot: ${source}" >&2; exit 1; }
  mail_file="${BACKUP_DIR}/mail_${volume}_${DATE}.tar.gz"
  gzip -6 < "$source" > "$mail_file"
  tar -tzf "$mail_file" >/dev/null
  artifact "$mail_file"
  rm -f "$source"
done

STEP=local-complete
keep_count=${KEEP_COUNT:-7}
case "$keep_count" in *[!0-9]*|'') echo 'Invalid KEEP_COUNT' >&2; exit 1 ;; esac
[ "$keep_count" -ge 1 ] || { echo 'KEEP_COUNT must be at least 1' >&2; exit 1; }
run_bytes=0
for file in "$BACKUP_DIR"/*_"$DATE".*.age; do
  [ -f "$file" ] || { echo 'No encrypted backup artifacts' >&2; exit 1; }
  size=$(wc -c < "$file" | tr -d ' ')
  run_bytes=$((run_bytes + size))
done
printf '%s\n' "$run_bytes" > "${BACKUP_DIR}/backup_${DATE}.bytes"
local_complete=1

STEP=offsite
offsite_ok=0
if [ -n "${BACKUP_EXTERNAL_S3_BUCKET:-}" ]; then
  external_endpoint=${BACKUP_EXTERNAL_S3_ENDPOINT:?BACKUP_EXTERNAL_S3_ENDPOINT is required}
  external_key=${BACKUP_EXTERNAL_S3_ACCESS_KEY:?BACKUP_EXTERNAL_S3_ACCESS_KEY is required}
  external_secret=${BACKUP_EXTERNAL_S3_SECRET_KEY:?BACKUP_EXTERNAL_S3_SECRET_KEY is required}
  case "$external_endpoint" in https://*) ;; *) echo 'External S3 endpoint must use HTTPS' >&2; exit 1 ;; esac
  case "$external_endpoint" in "$s3_url"|http://rustfs:*|http://localhost:*|http://127.0.0.1:*)
    echo 'External S3 endpoint points to this host' >&2; exit 1 ;;
  esac
  case "$BACKUP_EXTERNAL_S3_BUCKET" in *[!a-zA-Z0-9.-]*|'') echo 'Invalid external S3 bucket' >&2; exit 1 ;; esac
  for file in "$BACKUP_DIR"/*_"$DATE".*.age; do
    name=$(basename "$file")
    AWS_ACCESS_KEY_ID="$external_key" AWS_SECRET_ACCESS_KEY="$external_secret" \
      AWS_DEFAULT_REGION="${BACKUP_EXTERNAL_S3_REGION:-us-east-1}" \
      aws --endpoint-url "$external_endpoint" s3 cp "$file" "s3://${BACKUP_EXTERNAL_S3_BUCKET}/${name}" >/dev/null
    AWS_ACCESS_KEY_ID="$external_key" AWS_SECRET_ACCESS_KEY="$external_secret" \
      AWS_DEFAULT_REGION="${BACKUP_EXTERNAL_S3_REGION:-us-east-1}" \
      aws --endpoint-url "$external_endpoint" s3 cp "${file}.sha256" "s3://${BACKUP_EXTERNAL_S3_BUCKET}/${name}.sha256" >/dev/null
    remote_size=$(AWS_ACCESS_KEY_ID="$external_key" AWS_SECRET_ACCESS_KEY="$external_secret" \
      AWS_DEFAULT_REGION="${BACKUP_EXTERNAL_S3_REGION:-us-east-1}" \
      aws --endpoint-url "$external_endpoint" s3 ls "s3://${BACKUP_EXTERNAL_S3_BUCKET}/${name}" | awk '{print $3}')
    local_size=$(wc -c < "$file" | tr -d ' ')
    [ "$remote_size" = "$local_size" ] || { echo "External S3 size mismatch: $name" >&2; exit 1; }
    local_hash=$(sha256sum "$file" | awk '{print $1}')
    remote_hash=$(AWS_ACCESS_KEY_ID="$external_key" AWS_SECRET_ACCESS_KEY="$external_secret" \
      AWS_DEFAULT_REGION="${BACKUP_EXTERNAL_S3_REGION:-us-east-1}" \
      aws --endpoint-url "$external_endpoint" s3 cp "s3://${BACKUP_EXTERNAL_S3_BUCKET}/${name}" - | sha256sum | awk '{print $1}')
    [ "$remote_hash" = "$local_hash" ] || { echo "External S3 SHA256 mismatch: $name" >&2; exit 1; }
  done
  offsite_ok=1
fi
if [ -n "${BACKUP_REMOTE_HOST:-}" ]; then
  remote_port=${BACKUP_REMOTE_PORT:-22}
  remote_user=${BACKUP_REMOTE_USER:-backup}
  case "$remote_port" in *[!0-9]*|'') echo 'Invalid remote port' >&2; exit 1 ;; esac
  case "$remote_user" in *[!a-zA-Z0-9_-]*|'') echo 'Invalid remote user' >&2; exit 1 ;; esac
  case "$BACKUP_REMOTE_HOST" in *[!a-zA-Z0-9.:-]*|'') echo 'Invalid remote host' >&2; exit 1 ;; esac
  key=/root/.ssh/id_ed25519
  [ -f "$key" ] || key=/root/.ssh/id_rsa
  [ -f "$key" ] || { echo 'No offsite SSH key' >&2; exit 1; }
  remote="${remote_user}@${BACKUP_REMOTE_HOST}"
  ssh -i "$key" -p "$remote_port" -o BatchMode=yes -o StrictHostKeyChecking=yes "$remote" "mkdir -p '${remote_path}'"
  for file in "$BACKUP_DIR"/*_"$DATE".*.age; do
    scp -i "$key" -P "$remote_port" -o BatchMode=yes -o StrictHostKeyChecking=yes \
      "$file" "${file}.sha256" "${remote}:${remote_path}/"
    name=$(basename "$file")
    ssh -i "$key" -p "$remote_port" -o BatchMode=yes -o StrictHostKeyChecking=yes \
      "$remote" "cd '${remote_path}' && sha256sum -c '${name}.sha256'" >/dev/null
  done
  offsite_ok=1
fi

STEP=retention
if [ "$offsite_ok" -eq 1 ]; then
  touch "${BACKUP_DIR}/backup_${DATE}.offsite-ok"
fi
rotate_local

trap - EXIT
rm -rf "$STAGING"
if [ "$offsite_ok" -eq 1 ]; then
  notify "Backup OK on $(hostname): ${DATE}, ${run_bytes} encrypted bytes, local + offsite verified"
  echo "Backup OK: ${DATE}"
else
  notify "Backup DEGRADED on $(hostname): ${DATE}, local copy only; offsite not configured"
  echo "Backup DEGRADED: offsite not configured" >&2
  exit 2
fi
