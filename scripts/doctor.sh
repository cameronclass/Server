#!/usr/bin/env bash
set -uo pipefail

# ==============================================================================
# Server v2 — Dynamic Health Diagnostics (inspects ONLY active COMPOSE_PROFILES)
# ==============================================================================

if [ "$(id -u)" -ne 0 ]; then
  echo 'Run sudo ./scripts/doctor.sh to inspect firewall, Docker and private state.' >&2
  exit 1
fi
if ! command -v timeout >/dev/null 2>&1; then
  echo 'GNU timeout is required (coreutils on supported Linux hosts).' >&2
  exit 1
fi

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
ENV_FILE="${ROOT_DIR}/.env"
FAILURES=0

get_var() {
  local val=""
  if [ -f "$ENV_FILE" ]; then
    val=$(sed -n "s/^${1}=//p" "$ENV_FILE" 2>/dev/null | tail -n 1 || true)
  fi
  printf '%s' "${val:-${2:-}}"
}

ACTIVE_PROFILES=$(get_var COMPOSE_PROFILES "openship,sso,postgres,valkey,whodb,databasus,rustfs,monitoring,mail")
has_profile() {
  case ",${ACTIVE_PROFILES}," in
    *",$1,"*) return 0 ;;
    *) return 1 ;;
  esac
}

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

echo "Server v2 diagnostics (active profiles: ${ACTIVE_PROFILES})"
uname -srm
run uptime || fail 'System uptime unavailable'
run free -h || fail 'Memory statistics unavailable'
run df -h / || fail 'Disk statistics unavailable'

if UFW_STATUS=$(run ufw status 2>/dev/null) && [[ "$UFW_STATUS" == *'Status: active'* ]]; then
  pass 'UFW active'
else
  fail 'UFW inactive or unreadable'
fi

if run systemctl is-active --quiet reaction 2>/dev/null; then
  pass 'Reaction IPS active (Rust)'
elif run fail2ban-client status sshd >/dev/null 2>&1; then
  pass 'Fail2Ban sshd jail active'
else
  fail 'Intrusion prevention (reaction or fail2ban) inactive'
fi

check 'Docker daemon' docker info
check 'Application data network (data-app)' docker network inspect data-app
check 'Edge proxy network (edge-proxy)' docker network inspect edge-proxy
run docker ps --format 'table {{.Names}}\t{{.Status}}\t{{.Ports}}' || fail 'Container inventory'
run docker stats --no-stream --format 'table {{.Name}}\t{{.MemUsage}}\t{{.CPUPerc}}' || fail 'Container metrics'

# Platform checks
if has_profile openship; then
  api_port=$(get_var OPENSHIP_API_PORT 4000)
  dash_port=$(get_var OPENSHIP_DASHBOARD_PORT 3001)
  http_check 'Openship API health' '200' curl -sS --connect-timeout 3 --max-time 8 -o /dev/null -w '%{http_code}' "http://127.0.0.1:${api_port}/api/health"
  http_check 'Openship Dashboard' '200 301 302 303 307 308' curl -sS --connect-timeout 3 --max-time 8 -o /dev/null -w '%{http_code}' "http://127.0.0.1:${dash_port}/login"
  check 'Openship OpenResty edge config' docker exec openship-edge openresty -t
fi
if has_profile caddy; then
  if [ "$(run docker inspect -f '{{.State.Running}}' server-caddy 2>/dev/null || echo false)" = true ]; then
    pass 'Caddy reverse proxy running'
  else
    fail 'Caddy reverse proxy running'
  fi
fi
if has_profile arcane; then
  arcane_port=$(get_var ARCANE_PORT 3552)
  http_check 'Arcane health' '200' curl -sS --connect-timeout 3 --max-time 8 -o /dev/null -w '%{http_code}' "http://127.0.0.1:${arcane_port}/api/health"
fi
if has_profile komodo; then
  komodo_port=$(get_var KOMODO_PORT 9120)
  http_check 'Komodo Core version' '200' curl -sS --connect-timeout 3 --max-time 8 -o /dev/null -w '%{http_code}' "http://127.0.0.1:${komodo_port}/version"
fi

# SSO checks
if has_profile sso; then
  pid_port=$(get_var POCKET_ID_PORT 1411)
  ta_port=$(get_var TINYAUTH_PORT 3010)
  http_check 'Pocket ID health' '200 204' curl -sS --connect-timeout 3 --max-time 8 -o /dev/null -w '%{http_code}' "http://127.0.0.1:${pid_port}/healthz"
  http_check 'Tinyauth health' '200' curl -sS --connect-timeout 3 --max-time 8 -o /dev/null -w '%{http_code}' "http://127.0.0.1:${ta_port}/api/healthz"
fi

# Data checks
if has_profile postgres; then
  check 'PostgreSQL 18 authenticated query' docker exec data-postgres sh -ec \
    'PGPASSWORD="$POSTGRES_PASSWORD" psql -X -h 127.0.0.1 -U "$POSTGRES_USER" -d "${POSTGRES_DB:-postgres}" -v ON_ERROR_STOP=1 -At -c "SELECT 1"'
fi
if has_profile valkey; then
  if VALKEY_PONG=$(run docker exec data-valkey sh -ec 'REDISCLI_AUTH="$VALKEY_PASSWORD" valkey-cli ping' 2>/dev/null) && [ "$VALKEY_PONG" = PONG ]; then
    pass 'Valkey 9 authenticated PONG'
  else
    fail 'Valkey 9 authentication or availability'
  fi
fi
if has_profile whodb; then
  whodb_port=$(get_var WHODB_PORT 8080)
  http_check 'WhoDB HTTP health' '200' curl -sS --connect-timeout 3 --max-time 8 -o /dev/null -w '%{http_code}' "http://127.0.0.1:${whodb_port}/health"
fi

# Storage checks
if has_profile rustfs; then
  http_check 'RustFS readiness' '200' docker exec data-rustfs curl -sS --connect-timeout 3 --max-time 8 -o /dev/null -w '%{http_code}' http://127.0.0.1:9000/health/ready
fi
if has_profile garage; then
  g_port=$(get_var GARAGE_ADMIN_PORT 3903)
  gui_port=$(get_var GARAGE_UI_PORT 3908)
  http_check 'Garage Admin health' '200' curl -sS --connect-timeout 3 --max-time 8 -o /dev/null -w '%{http_code}' "http://127.0.0.1:${g_port}/health"
  http_check 'Garage UI health' '200 301 302' curl -sS --connect-timeout 3 --max-time 8 -o /dev/null -w '%{http_code}' "http://127.0.0.1:${gui_port}/"
fi
if has_profile filebrowser; then
  fb_port=$(get_var FILEBROWSER_PORT 8085)
  http_check 'FileBrowser Quantum health' '200' curl -sS --connect-timeout 3 --max-time 8 -o /dev/null -w '%{http_code}' "http://127.0.0.1:${fb_port}/health"
fi

# Backup checks
if has_profile databasus; then
  db_b_port=$(get_var DATABASUS_PORT 4005)
  http_check 'Databasus UI' '200 301 302 303 307 308' curl -sS --connect-timeout 3 --max-time 8 -o /dev/null -w '%{http_code}' "http://127.0.0.1:${db_b_port}/"
fi
if has_profile backrest; then
  br_port=$(get_var BACKREST_PORT 9898)
  http_check 'Backrest UI' '200 301 302 303 307 308' curl -sS --connect-timeout 3 --max-time 8 -o /dev/null -w '%{http_code}' "http://127.0.0.1:${br_port}/"
fi
if has_profile zerobyte; then
  zb_port=$(get_var ZEROBYTE_PORT 4096)
  http_check 'Zerobyte UI' '200 301 302 303 307 308' curl -sS --connect-timeout 3 --max-time 8 -o /dev/null -w '%{http_code}' "http://127.0.0.1:${zb_port}/"
fi
if has_profile backup-cli; then
  check 'CLI Backup timer active' systemctl is-active --quiet data-backup.timer
  fresh_backup .bytes 'Local encrypted backup'
  if [ -n "$(get_var BACKUP_REMOTE_HOST "")" ] || [ -n "$(get_var BACKUP_EXTERNAL_S3_BUCKET "")" ]; then
    fresh_backup .offsite-ok 'Verified offsite backup'
  fi
  if BACKUP_RESULT=$(run systemctl show -p Result --value data-backup.service 2>/dev/null) && [ "$BACKUP_RESULT" = success ]; then
    pass 'Last CLI backup service result'
  else
    fail "Last CLI backup service result: ${BACKUP_RESULT:-unavailable}"
  fi
fi

# Monitoring checks
if has_profile monitoring; then
  beszel_port=$(get_var BESZEL_PORT 8090)
  dozzle_port=$(get_var DOZZLE_PORT 8082)
  cup_port=$(get_var CUP_PORT 8000)
  http_check 'Beszel health' '200' curl -sS --connect-timeout 3 --max-time 8 -o /dev/null -w '%{http_code}' "http://127.0.0.1:${beszel_port}/api/health"
  http_check 'Dozzle health' '200' curl -sS --connect-timeout 3 --max-time 8 -o /dev/null -w '%{http_code}' "http://127.0.0.1:${dozzle_port}/healthcheck"
  http_check 'Cup HTTP' '200 301 302' curl -sS --connect-timeout 3 --max-time 8 -o /dev/null -w '%{http_code}' "http://127.0.0.1:${cup_port}/"
fi
if has_profile beszel-agent; then
  if [ "$(run docker inspect -f '{{.State.Running}}' server-beszel-agent 2>/dev/null || echo false)" = true ]; then
    pass 'Beszel host agent running'
  else
    fail 'Beszel host agent running'
  fi
fi

# Mail checks
if has_profile mail; then
  http_check 'Stalwart liveness' '200' docker exec data-stalwart curl -sS --connect-timeout 3 --max-time 8 -o /dev/null -w '%{http_code}' http://127.0.0.1:8080/healthz/live
  for PORT in 25 465 587 993 4190; do
    check "Stalwart port $PORT published" docker port data-stalwart "$PORT"
  done
fi

# VPN & Proxy checks
if has_profile wg-easy; then
  wg_port=$(get_var WG_EASY_PORT 51821)
  http_check 'WireGuard UI (wg-easy)' '200 301 302' curl -sS --connect-timeout 3 --max-time 8 -o /dev/null -w '%{http_code}' "http://127.0.0.1:${wg_port}/"
fi
if has_profile proxy; then
  check 'GOST SOCKS5 listener' docker exec data-proxy nc -z -w 5 127.0.0.1 1080
  check 'GOST HTTP listener' docker exec data-proxy nc -z -w 5 127.0.0.1 1081
fi

printf 'Diagnostics finished: %s failed check(s).\n' "$FAILURES"
[ "$FAILURES" -eq 0 ]
