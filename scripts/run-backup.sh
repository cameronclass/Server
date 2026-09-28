#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$SCRIPT_DIR"

exec 9>/run/lock/server-backup.lock
flock -n 9 || { echo "Backup is already running" >&2; exit 1; }

docker inspect -f '{{.State.Running}}' data-backup | grep -qx true

stalwart_running=$(docker inspect -f '{{.State.Running}}' data-stalwart)
bulwark_running=$(docker inspect -f '{{.State.Running}}' data-bulwark)

restart_mail() {
  status=$?
  trap - EXIT
  if [ "$stalwart_running" = true ]; then
    docker compose start stalwart || status=1
  fi
  if [ "$bulwark_running" = true ]; then
    docker compose start bulwark || status=1
  fi
  exit "$status"
}
trap restart_mail EXIT

if [ "$bulwark_running" = true ]; then docker compose stop bulwark; fi
if [ "$stalwart_running" = true ]; then docker compose stop stalwart; fi

docker exec -e STALWART_OFFLINE=1 data-backup /backup.sh
