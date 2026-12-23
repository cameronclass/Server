#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$SCRIPT_DIR"

exec 9>"${SERVER_BACKUP_LOCK_FILE:-/run/lock/server-backup.lock}"
flock -n 9 || { echo "Backup is already running" >&2; exit 1; }

docker inspect -f '{{.State.Running}}' data-backup 2>/dev/null | grep -qx true || {
  echo 'Backup container data-backup is not running (enable backup-cli profile in .env).' >&2
  exit 1
}

run_id=$(date +%Y-%m-%d_%H-%M-%S)
docker exec -e BACKUP_RUN_ID="$run_id" data-backup /backup.sh preflight

stalwart_running=$(docker inspect -f '{{.State.Running}}' data-stalwart 2>/dev/null || echo false)
stalwart_stopped=0
snapshot_active=0

restart_mail() {
  status=$?
  trap - EXIT
  if [ "$snapshot_active" -eq 1 ]; then
    if ! docker exec data-backup flock /tmp/backup.lock true; then
      echo 'Cannot confirm mail snapshot stopped; leaving mail offline' >&2
      exit 1
    fi
  fi
  if [ "$stalwart_stopped" -eq 1 ]; then
    docker compose start stalwart || status=1
    stalwart_stopped=0
  fi
  exit "$status"
}
trap restart_mail EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

if [ "$stalwart_running" = true ]; then
  stalwart_stopped=1
  docker compose stop stalwart
  [ "$(docker inspect -f '{{.State.Running}}' data-stalwart)" = false ] || { echo 'Stalwart is still running' >&2; exit 1; }
  snapshot_active=1
  docker exec -e BACKUP_RUN_ID="$run_id" -e STALWART_OFFLINE=1 data-backup /backup.sh snapshot-mail
  snapshot_active=0
  docker compose start stalwart
  stalwart_stopped=0
fi

docker exec -e BACKUP_RUN_ID="$run_id" data-backup /backup.sh
