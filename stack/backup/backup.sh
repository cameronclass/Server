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
keep_count=${KEEP_COUNT:-7}
mkdir -p "$BACKUP_DIR"

profile_enabled() {
  case ",${COMPOSE_PROFILES}," in
    *",$1,"*) return 0 ;;
    *) return 1 ;;
  esac
}

has_pg=0
has_valkey=0
has_s3=0
has_mail=0
has_sso=0
if [ -n "${COMPOSE_PROFILES:-}" ]; then
  profile_enabled postgres && [ -n "${POSTGRES_PASSWORD:-}" ] && has_pg=1
  profile_enabled valkey && [ -n "${VALKEY_PASSWORD:-${REDIS_PASSWORD:-}}" ] && has_valkey=1
  profile_enabled rustfs && [ -n "${S3_ACCESS_KEY:-}" ] && [ -n "${S3_SECRET_KEY:-}" ] && has_s3=1
  profile_enabled mail && [ -d /backup-sources/stalwart_data ] && [ -n "$(ls -A /backup-sources/stalwart_data 2>/dev/null || true)" ] && has_mail=1
  (profile_enabled passkeys || profile_enabled sso) && [ -d /backup-sources/pocket_id_data ] && [ -n "$(ls -A /backup-sources/pocket_id_data 2>/dev/null || true)" ] && has_sso=1
else
  [ -n "${POSTGRES_PASSWORD:-}" ] && has_pg=1
  [ -n "${VALKEY_PASSWORD:-${REDIS_PASSWORD:-}}" ] && has_valkey=1
  [ -n "${S3_ACCESS_KEY:-}" ] && [ -n "${S3_SECRET_KEY:-}" ] && has_s3=1
  [ -d /backup-sources/stalwart_data ] && [ -n "$(ls -A /backup-sources/stalwart_data 2>/dev/null || true)" ] && has_mail=1
  [ -d /backup-sources/pocket_id_data ] && [ -n "$(ls -A /backup-sources/pocket_id_data 2>/dev/null || true)" ] && has_sso=1
fi

notify() {
  [ -n "${TELEGRAM_BOT_TOKEN:-}" ] && [ -n "${TELEGRAM_CHAT_ID:-}" ] || return 0
  case "$TELEGRAM_BOT_TOKEN" in *[!0-9A-Za-z:_-]*|'') return 0 ;; esac
  printf 'url = "https://api.telegram.org/bot%s/sendMessage"\n' "$TELEGRAM_BOT_TOKEN" | \
    curl -fsS --max-time 15 -K - -X POST \
    --data-urlencode "chat_id=${TELEGRAM_CHAT_ID}" --data-urlencode "text=$1" >/dev/null 2>&1 || true
}
rotate_local() {
  preserve_date=""
  if [ "${offsite_failed:-0}" -eq 1 ]; then
    latest_offsite=$(ls -1t "$BACKUP_DIR"/backup_*.offsite-ok 2>/dev/null | head -n 1 || true)
    if [ -n "$latest_offsite" ]; then
      preserve_date=$(basename "$latest_offsite" .offsite-ok)
      preserve_date=${preserve_date#backup_}
    fi
  fi
  ls -1t "$BACKUP_DIR"/backup_*.bytes 2>/dev/null | tail -n +$((keep_count + 1)) | while IFS= read -r old_size; do
    [ -n "$old_size" ] || continue
    old_date=$(basename "$old_size" .bytes)
    old_date=${old_date#backup_}
    [ -n "$preserve_date" ] && [ "$old_date" = "$preserve_date" ] && continue
    rm -f "$BACKUP_DIR"/*_"$old_date".*.age "$BACKUP_DIR"/*_"$old_date".*.age.sha256 \
      "$BACKUP_DIR"/backup_"$old_date".offsite-ok "$old_size"
  done
}
finish() {
  status=$?
  if [ "$mode" = backup ] || [ "$status" -ne 0 ]; then rm -rf "$STAGING"; fi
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
trap finish EXIT
[ -n "${BACKUP_AGE_RECIPIENT:-}" ] || { echo 'BACKUP_AGE_RECIPIENT is required' >&2; exit 1; }
remote_path=${BACKUP_REMOTE_PATH:-/srv/backups/server}
case "$remote_path" in /*) ;; *) echo 'BACKUP_REMOTE_PATH must be absolute' >&2; exit 1 ;; esac
case "$remote_path" in *[!a-zA-Z0-9_./-]*|*..*) echo 'Unsafe BACKUP_REMOTE_PATH' >&2; exit 1 ;; esac

pg_port=${POSTGRES_PORT:-5432}
s3_url=${S3_ENDPOINT:-http://rustfs:9000}
valkey_host=${VALKEY_HOST:-${REDIS_HOST:-valkey}}
valkey_pass=${VALKEY_PASSWORD:-${REDIS_PASSWORD:-}}

if [ "$mode" = preflight ]; then
  source_bytes=0
  if [ -d /backup-sources ]; then
    source_bytes=$(du -sk /backup-sources/* 2>/dev/null | awk '{total += $1} END {printf "%.0f", total * 1024}')
  fi
  if [ -d /backup-config ]; then
    config_bytes=$(du -sk /backup-config | awk '{print $1 * 1024}')
    source_bytes=$((source_bytes + config_bytes))
  fi
  pg_bytes=0
  if [ "$has_pg" -eq 1 ]; then
    export PGPASSWORD="$POSTGRES_PASSWORD"
    pg_bytes=$(psql -X -At -h "$POSTGRES_HOST" -p "$pg_port" -U "$POSTGRES_USER" -d "$POSTGRES_DB" \
      -c 'SELECT COALESCE(sum(pg_database_size(oid)),0) FROM pg_database')
  fi
  s3_bytes=0
  if [ "$has_s3" -eq 1 ]; then
    export AWS_ACCESS_KEY_ID="$S3_ACCESS_KEY"
    export AWS_SECRET_ACCESS_KEY="$S3_SECRET_KEY"
    export AWS_DEFAULT_REGION=us-east-1
    bucket_list=$(aws --endpoint-url "$s3_url" s3 ls)
    s3_bytes=$(printf '%s\n' "$bucket_list" | awk '{print $3}' | while IFS= read -r bucket; do
      [ -n "$bucket" ] || continue
      aws --endpoint-url "$s3_url" s3 ls "s3://${bucket}/" --recursive --summarize | awk '/^Total Size:/ {print $3}'
    done | awk '{total += $1} END {printf "%.0f", total}')
  fi
  needed=$(((source_bytes + pg_bytes + s3_bytes) * 3 + 2 * 1024 * 1024 * 1024))
  free=$(( $(df -Pk "$BACKUP_DIR" | awk 'NR==2 {print $4}') * 1024 ))
  [ "$free" -ge "$needed" ] || { echo "Insufficient backup disk space: ${free} free, ${needed} required" >&2; exit 1; }
  trap - EXIT
  exit 0
fi

if [ "$mode" = snapshot-mail ]; then
  [ "${STALWART_OFFLINE:-}" = 1 ] || { echo 'Stop Stalwart before mail snapshot' >&2; exit 1; }
  [ ! -e "$STAGING" ] || { echo 'Mail snapshot already exists' >&2; exit 1; }
  mkdir -p "$STAGING"
  for volume in stalwart_etc stalwart_data; do
    source="/backup-sources/${volume}"
    [ -d "$source" ] || { echo "Missing ${source}" >&2; exit 1; }
    tar -cf "${STAGING}/mail_${volume}.tar" -C "$source" .
    tar -tf "${STAGING}/mail_${volume}.tar" >/dev/null
  done
  touch "$STAGING/mail-complete"
  trap - EXIT
  exit 0
fi

# Clean up any orphaned staging directories older than 24 hours
find "$BACKUP_DIR" -maxdepth 1 -type d -name '.staging-*' -mtime +0 -exec rm -rf {} + 2>/dev/null || true

mkdir -p "$STAGING"
if [ "$has_mail" -eq 1 ]; then
  [ -f "$STAGING/mail-complete" ] || { echo 'Offline mail snapshot is missing' >&2; exit 1; }
fi

MANIFEST="/tmp/serverup-artifacts-$$.list"
: > "$MANIFEST"

artifact() {
  source=$1
  name=$(basename "$source")
  case "$name" in
    ''|-*|*[!a-zA-Z0-9._-]*) echo "Unsafe artifact name: ${name}" >&2; exit 1 ;;
  esac
  STEP="encrypt ${name}"
  age -r "$BACKUP_AGE_RECIPIENT" -o "${BACKUP_DIR}/${name}.age" "$source"
  rm -f "$source"
  (cd "$BACKUP_DIR" && sha256sum "${name}.age" > "${name}.age.sha256")
  (cd "$BACKUP_DIR" && sha256sum -c "${name}.age.sha256" >/dev/null)
  printf '%s\n' "${BACKUP_DIR}/${name}.age" >> "$MANIFEST"
}

if [ "$has_pg" -eq 1 ]; then
  STEP=postgres
  export PGPASSWORD="$POSTGRES_PASSWORD"
  pg_isready -h "$POSTGRES_HOST" -p "$pg_port" -U "$POSTGRES_USER" -d "$POSTGRES_DB" >/dev/null
  pg_file="${BACKUP_DIR}/pg_all_databases_${DATE}.sql.gz"
  pg_dumpall -h "$POSTGRES_HOST" -p "$pg_port" -U "$POSTGRES_USER" | gzip -6 > "$pg_file"
  gzip -t "$pg_file"
  gzip -dc "$pg_file" | tail -n 20 | grep -qi 'PostgreSQL database cluster dump complete'
  artifact "$pg_file"
fi

if [ "$has_valkey" -eq 1 ]; then
  STEP=valkey
  export REDISCLI_AUTH="$valkey_pass"
  if [ -d /backup-sources/valkey_data ]; then
    valkey_rdb=/backup-sources/valkey_data/dump.rdb
  else
    valkey_rdb=/backup-sources/redis_data/dump.rdb
  fi
  # Wait if an automatic background save is already in progress
  wait_attempt=0
  while [ "$wait_attempt" -lt 30 ]; do
    pre_info=$(redis-cli -h "$valkey_host" INFO persistence || true)
    printf '%s\n' "$pre_info" | grep -q '^rdb_bgsave_in_progress:1' || break
    sleep 1
    wait_attempt=$((wait_attempt + 1))
  done
  started=$(date +%s)
  sleep 1
  response=$(redis-cli --raw -h "$valkey_host" BGSAVE)
  case "$response" in 'Background saving started'|'Background saving scheduled') ;; *) echo "Valkey BGSAVE failed: $response" >&2; exit 1 ;; esac
  attempt=0
  while [ "$attempt" -lt 120 ]; do
    info=$(redis-cli -h "$valkey_host" INFO persistence)
    if printf '%s\n' "$info" | grep -q '^rdb_bgsave_in_progress:0' &&
       printf '%s\n' "$info" | grep -q '^rdb_last_bgsave_status:ok' &&
       [ "$(printf '%s\n' "$info" | awk -F: '/^rdb_last_save_time:/ {gsub(/\r/, "", $2); print $2}')" -ge "$started" ]; then
      break
    fi
    sleep 1
    attempt=$((attempt + 1))
  done
  [ "$attempt" -lt 120 ] && [ -s "$valkey_rdb" ] || { echo 'Valkey RDB snapshot failed' >&2; exit 1; }
  rdb_file="${BACKUP_DIR}/valkey_${DATE}.rdb"
  cp "$valkey_rdb" "$rdb_file"
  artifact "$rdb_file"
fi

if [ "$has_s3" -eq 1 ]; then
  STEP=s3-list
  export AWS_ACCESS_KEY_ID="$S3_ACCESS_KEY"
  export AWS_SECRET_ACCESS_KEY="$S3_SECRET_KEY"
  export AWS_DEFAULT_REGION=us-east-1
  aws --endpoint-url "$s3_url" s3 ls > "$STAGING/buckets"
  awk '{print $3}' "$STAGING/buckets" | while IFS= read -r bucket; do
    [ -n "$bucket" ] || continue
    echo "Backing up S3 bucket ${bucket}"
    mkdir -p "$STAGING/s3-${bucket}"
    aws --endpoint-url "$s3_url" s3 sync "s3://${bucket}" "$STAGING/s3-${bucket}" >/dev/null
    tar -czf "${BACKUP_DIR}/s3_bucket_${bucket}_${DATE}.tar.gz" -C "$STAGING/s3-${bucket}" .
    artifact "${BACKUP_DIR}/s3_bucket_${bucket}_${DATE}.tar.gz"
    rm -rf "$STAGING/s3-${bucket}"
  done
fi

if [ -f "$STAGING/mail-complete" ]; then
  STEP=mail
  for volume in stalwart_etc stalwart_data; do
    source="${STAGING}/mail_${volume}.tar"
    [ -s "$source" ] || { echo "Missing mail snapshot: ${source}" >&2; exit 1; }
    mail_file="${BACKUP_DIR}/mail_${volume}_${DATE}.tar.gz"
    gzip -6 < "$source" > "$mail_file"
    tar -tzf "$mail_file" >/dev/null
    artifact "$mail_file"
    rm -f "$source"
  done
fi

if [ "$has_sso" -eq 1 ]; then
  STEP=sso-passkeys
  sso_file="${BACKUP_DIR}/sso_pocket_id_${DATE}.tar.gz"
  tar -czf "$sso_file" -C /backup-sources/pocket_id_data .
  tar -tzf "$sso_file" >/dev/null
  artifact "$sso_file"
fi

STEP=configuration
[ -f /backup-config/.env ] || { echo 'Missing /backup-config/.env recovery mount' >&2; exit 1; }
tar -czf "${BACKUP_DIR}/config_${DATE}.tar.gz" -C /backup-config .
artifact "${BACKUP_DIR}/config_${DATE}.tar.gz"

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
offsite_failed=0
offsite_s3() (
  set -e
  external_endpoint=${BACKUP_EXTERNAL_S3_ENDPOINT:?BACKUP_EXTERNAL_S3_ENDPOINT is required}
  external_key=${BACKUP_EXTERNAL_S3_ACCESS_KEY:?BACKUP_EXTERNAL_S3_ACCESS_KEY is required}
  external_secret=${BACKUP_EXTERNAL_S3_SECRET_KEY:?BACKUP_EXTERNAL_S3_SECRET_KEY is required}
  case "$external_endpoint" in https://*) ;; *) echo 'External S3 endpoint must use HTTPS' >&2; exit 1 ;; esac
  local_s3_fqdn="${SUBDOMAIN_S3:-s3}.${SERVER_DOMAIN:-}"
  case "$external_endpoint" in
    "$s3_url"|https://rustfs:*|https://garage:*|https://localhost*|https://127.0.0.1*|https://"${local_s3_fqdn}"|https://"${local_s3_fqdn}"[:/]*)
      echo 'External S3 endpoint points to this host' >&2; exit 1 ;;
  esac
  case "$BACKUP_EXTERNAL_S3_BUCKET" in *[!a-zA-Z0-9.-]*|'') echo 'Invalid external S3 bucket' >&2; exit 1 ;; esac
  upload_one_s3() {
    file=$1
    name=$(basename "$file")
    case "$name" in ''|-*|*[!a-zA-Z0-9._-]*) echo "Unsafe artifact filename: ${name}" >&2; exit 1 ;; esac
    AWS_ACCESS_KEY_ID="$external_key" AWS_SECRET_ACCESS_KEY="$external_secret" \
      AWS_DEFAULT_REGION="${BACKUP_EXTERNAL_S3_REGION:-us-east-1}" \
      aws --endpoint-url "$external_endpoint" s3 cp "$file" "s3://${BACKUP_EXTERNAL_S3_BUCKET}/${name}" >/dev/null
    AWS_ACCESS_KEY_ID="$external_key" AWS_SECRET_ACCESS_KEY="$external_secret" \
      AWS_DEFAULT_REGION="${BACKUP_EXTERNAL_S3_REGION:-us-east-1}" \
      aws --endpoint-url "$external_endpoint" s3 cp "${file}.sha256" "s3://${BACKUP_EXTERNAL_S3_BUCKET}/${name}.sha256" >/dev/null
    remote_size=$(AWS_ACCESS_KEY_ID="$external_key" AWS_SECRET_ACCESS_KEY="$external_secret" \
      AWS_DEFAULT_REGION="${BACKUP_EXTERNAL_S3_REGION:-us-east-1}" \
      aws --endpoint-url "$external_endpoint" s3api head-object --bucket "$BACKUP_EXTERNAL_S3_BUCKET" --key "$name" --query ContentLength --output text)
    local_size=$(wc -c < "$file" | tr -d ' ')
    [ "$remote_size" = "$local_size" ] || { echo "External S3 size mismatch: $name" >&2; exit 1; }
    local_hash=$(sha256sum "$file" | awk '{print $1}')
    remote_hash=$(AWS_ACCESS_KEY_ID="$external_key" AWS_SECRET_ACCESS_KEY="$external_secret" \
      AWS_DEFAULT_REGION="${BACKUP_EXTERNAL_S3_REGION:-us-east-1}" \
      aws --endpoint-url "$external_endpoint" s3 cp "s3://${BACKUP_EXTERNAL_S3_BUCKET}/${name}" - | sha256sum | awk '{print $1}')
    [ "$remote_hash" = "$local_hash" ] || { echo "External S3 SHA256 mismatch: $name" >&2; exit 1; }
  }
  if [ -n "${MANIFEST:-}" ] && [ -s "$MANIFEST" ]; then
    while IFS= read -r file; do
      [ -n "$file" ] && upload_one_s3 "$file"
    done < "$MANIFEST"
  else
    for file in "$BACKUP_DIR"/*_"$DATE".*.age; do
      upload_one_s3 "$file"
    done
  fi
)
offsite_ssh() (
  set -e
  remote_port=${BACKUP_REMOTE_PORT:-22}
  remote_user=${BACKUP_REMOTE_USER:-backup}
  case "$remote_port" in *[!0-9]*|'') echo 'Invalid remote port' >&2; exit 1 ;; esac
  case "$remote_user" in *[!a-zA-Z0-9_-]*|'') echo 'Invalid remote user' >&2; exit 1 ;; esac
  case "$BACKUP_REMOTE_HOST" in *[!a-zA-Z0-9.:-]*|'') echo 'Invalid remote host' >&2; exit 1 ;; esac
  src_key=/root/.ssh/id_ed25519
  [ -f "$src_key" ] || src_key=/root/.ssh/id_rsa
  [ -f "$src_key" ] || { echo 'No offsite SSH key' >&2; exit 1; }
  # Stage SSH key & known_hosts as root:root 0600 so keys created by UID 1000 pass OpenSSH root check
  ssh_tmp="/tmp/.ssh-backup-$$"
  trap 'rm -rf "$ssh_tmp"' EXIT
  mkdir -p "$ssh_tmp"
  chmod 700 "$ssh_tmp"
  cp "$src_key" "$ssh_tmp/id_key"
  chmod 600 "$ssh_tmp/id_key"
  known_opts="-o StrictHostKeyChecking=yes"
  if [ -f /root/.ssh/known_hosts ]; then
    cp /root/.ssh/known_hosts "$ssh_tmp/known_hosts"
    chmod 600 "$ssh_tmp/known_hosts"
    known_opts="-o StrictHostKeyChecking=yes -o UserKnownHostsFile=${ssh_tmp}/known_hosts"
  fi
  key="$ssh_tmp/id_key"
  remote="${remote_user}@${BACKUP_REMOTE_HOST}"
  # shellcheck disable=SC2086
  ssh -i "$key" -p "$remote_port" -o BatchMode=yes $known_opts -o ConnectTimeout=15 -o ServerAliveInterval=15 -o ServerAliveCountMax=3 -- "$remote" "mkdir -p '${remote_path}'"
  upload_one_ssh() {
    file=$1
    name=$(basename "$file")
    case "$name" in ''|-*|*[!a-zA-Z0-9._-]*) echo "Unsafe artifact filename: ${name}" >&2; exit 1 ;; esac
    # shellcheck disable=SC2086
    scp -i "$key" -P "$remote_port" -o BatchMode=yes $known_opts -o ConnectTimeout=15 -o ServerAliveInterval=15 -o ServerAliveCountMax=3 -- \
      "$file" "${file}.sha256" "${remote}:${remote_path}/"
    # shellcheck disable=SC2086
    ssh -i "$key" -p "$remote_port" -o BatchMode=yes $known_opts -o ConnectTimeout=15 -o ServerAliveInterval=15 -o ServerAliveCountMax=3 -- \
      "$remote" "cd '${remote_path}' && sha256sum -c '${name}.sha256'" >/dev/null
  }
  if [ -n "${MANIFEST:-}" ] && [ -s "$MANIFEST" ]; then
    while IFS= read -r file; do
      [ -n "$file" ] && upload_one_ssh "$file"
    done < "$MANIFEST"
  else
    for file in "$BACKUP_DIR"/*_"$DATE".*.age; do
      upload_one_ssh "$file"
    done
  fi
)

if [ -n "${BACKUP_EXTERNAL_S3_BUCKET:-}" ]; then
  offsite_s3 & destination_pid=$!
  if wait "$destination_pid"; then offsite_ok=1; else offsite_failed=1; fi
fi
if [ -n "${BACKUP_REMOTE_HOST:-}" ]; then
  offsite_ssh & destination_pid=$!
  if wait "$destination_pid"; then offsite_ok=1; else offsite_failed=1; fi
fi

STEP=retention
if [ "$offsite_ok" -eq 1 ]; then
  touch "${BACKUP_DIR}/backup_${DATE}.offsite-ok"
fi
rotate_local

trap - EXIT
rm -rf "$STAGING" "$MANIFEST"
if [ "$offsite_failed" -eq 1 ]; then
  notify "Backup DEGRADED on $(hostname): ${DATE}, at least one configured destination failed"
  echo 'Backup DEGRADED: configured destination failed' >&2
  exit 2
fi
if [ "$offsite_ok" -eq 1 ]; then
  notify "Backup OK on $(hostname): ${DATE}, ${run_bytes} encrypted bytes, local + offsite verified"
  echo "Backup OK: ${DATE}"
else
  notify "Backup DEGRADED on $(hostname): ${DATE}, local copy only; offsite not configured"
  echo "Backup DEGRADED: offsite not configured" >&2
  exit 2
fi
