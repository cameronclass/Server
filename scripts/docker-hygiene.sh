#!/usr/bin/env bash
set -euo pipefail

# ==============================================================================
# Server v2 — Rollback-Safe Docker & BuildKit Hygiene
# ==============================================================================
# - Acquires non-blocking lock so it never collides with live deploys
# - Prunes only stopped containers (>1h) and dangling (<none>) layers
# - NEVER runs `docker image prune -a` or touches Docker volumes / rollback tags
# - Caps BuildKit cache cleanly (default: 3GB) for small VPS disks
# ==============================================================================

LOCK_FILE="${SERVER_HYGIENE_LOCK:-/run/lock/server-hygiene.lock}"
LOG_FILE="${SERVER_HYGIENE_LOG:-/var/log/server-hygiene.log}"
KEEP_IMAGES="${KEEP_IMAGES:-3}"
KEEP_BUILD_CACHE="${KEEP_BUILD_CACHE:-3GB}"
HYGIENE_REPOS="${HYGIENE_REPOS:-}"

mkdir -p "$(dirname "$LOCK_FILE")" "$(dirname "$LOG_FILE")"

exec 8>"$LOCK_FILE"
if ! flock -n 8; then
  printf '[%s] [hygiene] Lock busy; skipping run.\n' "$(date '+%Y-%m-%d %H:%M:%S')" >> "$LOG_FILE"
  exit 0
fi

{
  printf '[%s] === Starting rollback-safe Docker hygiene ===\n' "$(date '+%Y-%m-%d %H:%M:%S')"

  # 1. Remove exited containers older than 1h
  docker container prune -f --filter "until=1h" || true

  # 2. Prune ONLY dangling (<none>) untagged layers — keep rollback tags intact
  docker image prune -f || true

  # 3. Optional per-repo SHA tag retention (set HYGIENE_REPOS="app1 app2" in .env)
  if [ -n "$HYGIENE_REPOS" ]; then
    active_ids="$(docker ps -q | xargs -r docker inspect --format '{{.Image}}' 2>/dev/null | sort -u || true)"
    for repo in $HYGIENE_REPOS; do
      keep=0
      while IFS=$'\t' read -r img_id ref; do
        [[ -n "$ref" && "$ref" != *":<none>" && "$ref" != *":latest" && "$ref" != *":local" ]] || continue
        keep=$((keep + 1))
        if [[ $keep -le $KEEP_IMAGES ]]; then continue; fi
        if [[ -n "$active_ids" ]] && grep -Fxq "$img_id" <<<"$active_ids"; then continue; fi
        docker image rm "$ref" >/dev/null 2>&1 || true
      done < <(docker images --no-trunc "$repo" --format '{{.ID}}\t{{.Repository}}:{{.Tag}}' 2>/dev/null || true)
    done
  fi

  # 4. Cap BuildKit cache while preserving hottest layers
  docker builder prune -f --reserved-space=1GB --max-used-space="$KEEP_BUILD_CACHE" \
    || docker builder prune -f --keep-storage="$KEEP_BUILD_CACHE" || true

  printf '[%s] Disk: %s\n' "$(date '+%Y-%m-%d %H:%M:%S')" "$(df -h / | awk 'NR==2 {print $3"/"$2" ("$5", avail "$4")"}')"
} >> "$LOG_FILE" 2>&1

if [[ -f "$LOG_FILE" ]]; then
  tail -n 500 "$LOG_FILE" > "${LOG_FILE}.tmp" && mv "${LOG_FILE}.tmp" "$LOG_FILE"
fi
