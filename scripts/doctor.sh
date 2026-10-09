#!/usr/bin/env bash
set -uo pipefail

if [ "$(id -u)" -ne 0 ]; then
  echo 'Run sudo ./scripts/doctor.sh to inspect firewall, Docker and private backup state.' >&2
  exit 1
fi
if ! command -v timeout >/dev/null 2>&1; then
  echo 'GNU timeout is required (coreutils on the supported Linux hosts).' >&2
  exit 1
fi
ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
FAILURES=0
run() { timeout --signal=TERM --kill-after=2s 15s "$@"; }
pass() { printf 'PASS %s\n' "$1"; }
fail() { printf 'FAIL %s\n' "$1"; FAILURES=$((FAILURES + 1)); }
check() {
  local label="$1"
  shift
  if run "$@" >/dev/null 2>&1; then pass "$label"; else fail "$label"; fi
}
http_check() {
  local label="$1" allowed="$2" status
  shift 2
  if status=$(run "$@" 2>/dev/null) && [[ " $allowed " == *" $status "* ]]; then
    pass "$label (HTTP $status)"
  else
    fail "$label (HTTP ${status:-unavailable}; expected $allowed)"
  fi
}
fresh_backup() {
  local pattern="$1" label="$2" file newest=0 modified now
  now=$(date +%s)
  for file in "$ROOT_DIR"/backups/backup_*"$pattern"; do
    [ -f "$file" ] || continue
    modified=$(stat -c %Y "$file") || continue
    [ "$modified" -le "$now" ] || continue
    if [ "$modified" -gt "$newest" ]; then newest="$modified"; fi
  done
  if [ "$newest" -gt 0 ] && [ "$((now - newest))" -le 93600 ]; then
    pass "$label (less than 26 hours old)"
  else
    fail "$label (no completed copy in the last 26 hours)"
  fi
}

echo 'Server diagnostics (read-only; each external probe is bounded to 15 seconds)'
uname -srm
run uptime || fail 'System uptime unavailable'
run free -h || fail 'Memory statistics unavailable'
run df -h / || fail 'Disk statistics unavailable'

if UFW_STATUS=$(run ufw status 2>/dev/null) && [[ "$UFW_STATUS" == *'Status: active'* ]]; then
  pass 'UFW active'
else
  fail 'UFW inactive or unreadable'
fi
check 'Fail2Ban sshd jail' fail2ban-client status sshd
check 'Docker daemon' docker info
check 'Dokploy network' docker network inspect dokploy-network
check 'Application data network' docker network inspect data-app
run docker ps --format 'table {{.Names}}\t{{.Status}}\t{{.Ports}}' || fail 'Container inventory'
run docker stats --no-stream --format 'table {{.Name}}\t{{.MemUsage}}\t{{.CPUPerc}}' || fail 'Container metrics'

check 'PostgreSQL authenticated query' docker exec data-postgres sh -ec \
  'PGPASSWORD="$POSTGRES_PASSWORD" psql -X -h 127.0.0.1 -U "$POSTGRES_USER" -d "${POSTGRES_DB:-postgres}" -v ON_ERROR_STOP=1 -At -c "SELECT 1"'
if REDIS_PONG=$(run docker exec data-redis sh -ec 'REDISCLI_AUTH="$REDIS_PASSWORD" redis-cli ping' 2>/dev/null) && [ "$REDIS_PONG" = PONG ]; then
  pass 'Redis authenticated PONG'
else
  fail 'Redis authentication or availability'
fi
http_check 'RustFS readiness' '200' docker exec data-rustfs curl -sS --connect-timeout 3 --max-time 8 -o /dev/null -w '%{http_code}' http://127.0.0.1:9000/health/ready
http_check 'WhoDB HTTP' '200 301 302 303 307 308' curl -sS --connect-timeout 3 --max-time 8 -o /dev/null -w '%{http_code}' http://127.0.0.1:8080/
http_check 'Stalwart liveness' '200' docker exec data-stalwart curl -sS --connect-timeout 3 --max-time 8 -o /dev/null -w '%{http_code}' http://127.0.0.1:8080/healthz/live
check 'Bulwark health endpoint' docker exec data-bulwark wget --no-verbose --timeout=8 --tries=1 --spider http://127.0.0.1:3000/api/health
http_check 'Dokploy HTTP' '200 301 302 303 307 308' curl -sS --connect-timeout 3 --max-time 8 -o /dev/null -w '%{http_code}' http://127.0.0.1:3000/
check 'GOST SOCKS5 listener (not an authentication test)' docker exec data-proxy nc -z -w 5 127.0.0.1 1080
check 'GOST HTTP listener (not an authentication test)' docker exec data-proxy nc -z -w 5 127.0.0.1 1081

check 'Backup timer active' systemctl is-active --quiet data-backup.timer
fresh_backup .bytes 'Local backup'
fresh_backup .offsite-ok 'Verified offsite backup'
if BACKUP_RESULT=$(run systemctl show -p Result --value data-backup.service 2>/dev/null) && [ "$BACKUP_RESULT" = success ]; then
  pass 'Last backup service result'
else
  fail "Last backup service result: ${BACKUP_RESULT:-unavailable}"
fi
if grep -qE '^BACKUP_REMOTE_HOST=.+$|^BACKUP_EXTERNAL_S3_BUCKET=.+$' "$ROOT_DIR/.env" 2>/dev/null; then
  pass 'Offsite destination configured (delivery checked separately)'
else
  fail 'Offsite destination missing'
fi

for PORT in 25 465 587 993 4190; do
  check "Stalwart port $PORT published (not an external reachability test)" docker port data-stalwart "$PORT"
done
for PORT in 1080 1081; do
  check "GOST port $PORT published" docker port data-proxy "$PORT"
done
printf 'Diagnostics finished: %s failed check(s).\n' "$FAILURES"
[ "$FAILURES" -eq 0 ]
