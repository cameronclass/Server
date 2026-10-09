#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$SCRIPT_DIR"

exec 9>"${SERVER_BACKUP_LOCK_FILE:-/run/lock/server-backup.lock}"
flock -n 9 || { echo "Backup is already running" >&2; exit 1; }

docker inspect -f '{{.State.Running}}' data-backup | grep -qx true
run_id=$(date +%Y-%m-%d_%H-%M-%S)
docker exec -e BACKUP_RUN_ID="$run_id" data-backup /backup.sh preflight

stalwart_running=$(docker inspect -f '{{.State.Running}}' data-stalwart)
bulwark_running=$(docker inspect -f '{{.State.Running}}' data-bulwark)
stalwart_stopped=0
bulwark_stopped=0
snapshot_active=0

restart_mail() {
  status=$?
  trap - EXIT
  if [ "$snapshot_active" -eq 1 ]; then
    # Wait for any in-container tar to release its lock before restarting RocksDB.
    if ! docker exec data-backup flock /tmp/backup.lock true; then
      echo 'Cannot confirm mail snapshot stopped; leaving mail offline' >&2
      exit 1
    fi
  fi
  if [ "$stalwart_stopped" -eq 1 ]; then
    docker compose start stalwart || status=1
    stalwart_stopped=0
  fi
  if [ "$bulwark_stopped" -eq 1 ]; then
    docker compose start bulwark || status=1
    bulwark_stopped=0
  fi
  exit "$status"
}
trap restart_mail EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

if [ "$bulwark_running" = true ]; then bulwark_stopped=1; docker compose stop bulwark; fi
if [ "$stalwart_running" = true ]; then stalwart_stopped=1; docker compose stop stalwart; fi
[ "$(docker inspect -f '{{.State.Running}}' data-stalwart)" = false ] || { echo 'Stalwart is still running' >&2; exit 1; }
[ "$(docker inspect -f '{{.State.Running}}' data-bulwark)" = false ] || { echo 'Bulwark is still running' >&2; exit 1; }

snapshot_active=1
docker exec -e BACKUP_RUN_ID="$run_id" -e STALWART_OFFLINE=1 data-backup /backup.sh snapshot-mail
snapshot_active=0
if [ "$stalwart_stopped" -eq 1 ]; then docker compose start stalwart; stalwart_stopped=0; fi
if [ "$bulwark_stopped" -eq 1 ]; then docker compose start bulwark; bulwark_stopped=0; fi

docker exec -e BACKUP_RUN_ID="$run_id" data-backup /backup.sh
