#!/usr/bin/env bash
set -euo pipefail

# ==============================================================================
# GameBis Rollback-Safe Nightly & On-Demand Docker/Server Hygiene
# - Acquires global-build.lock (non-blocking) so it NEVER collides with deploys
# - Keeps last 3 tagged SHA images per active service + all running image IDs
# - Caps BuildKit cache strictly at 3GB (preserves hot pnpm/Next/Nuxt cache)
# - NEVER deletes Docker volumes, databases, or active rollback images
# ==============================================================================

LOCK_DIR="${GAMEBIS_LOCK_DIR:-${HOME:?}/.local/state/gamebis/locks}"
LOG_FILE="${HOME:?}/logs/docker-hygiene.log"
KEEP_IMAGES="${KEEP_IMAGES:-3}"
KEEP_BUILD_CACHE="${KEEP_BUILD_CACHE:-3GB}"
KEEP_PRE_DEPLOY_DUMPS="${KEEP_PRE_DEPLOY_DUMPS:-5}"
PRE_DEPLOY_DIR="${HOME:?}/backups/portal2-pre-deploy"
REPO_DIR="${HOME:?}/Gamebis"

mkdir -p "$LOCK_DIR" "$(dirname "$LOG_FILE")"

exec 8>"$LOCK_DIR/global-build.lock"
if ! flock -n 8; then
  printf '[%s] [hygiene] Build lock busy; skipping run.\n' "$(date '+%Y-%m-%d %H:%M:%S')" >> "$LOG_FILE"
  exit 0
fi

{
  printf '[%s] === Starting rollback-safe hygiene ===\n' "$(date '+%Y-%m-%d %H:%M:%S')"

  # 1. Remove exited containers older than 1h
  docker container prune -f --filter "until=1h" || true

  # 2. Prune ONLY dangling (<none>) untagged layers — NEVER -a (which kills rollback images!)
  docker image prune -f || true

  # 3. Enforce per-service retention (newest N tagged SHA images + active image IDs)
  active_ids="$(docker ps -q | xargs -r docker inspect --format '{{.Image}}' 2>/dev/null | sort -u || true)"
  HYGIENE_REPOS="${HYGIENE_REPOS:-portal2gamebisru-api portal2gamebisru-admin-panel sellergamebisru-web supportgamebisru-web gamebis-nuxt designgamebisru-web digiseller-chat-bot}"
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

  # 4. Cap BuildKit cache strictly at KEEP_BUILD_CACHE while preserving hottest layers
  docker builder prune -f --reserved-space=1GB --max-used-space="$KEEP_BUILD_CACHE" || docker builder prune -f --keep-storage="$KEEP_BUILD_CACHE" || true

  # 5. Rotate portal2 pre-deploy PG dumps (keep newest N + delete >14d beyond newest 2)
  if [[ -d "$PRE_DEPLOY_DIR" ]]; then
    mapfile -t dumps < <(ls -1t "$PRE_DEPLOY_DIR"/portal2-*.dump 2>/dev/null || true)
    if [[ "${#dumps[@]}" -gt "$KEEP_PRE_DEPLOY_DUMPS" ]]; then
      for ((i=KEEP_PRE_DEPLOY_DUMPS; i<${#dumps[@]}; i++)); do
        rm -f "${dumps[$i]}"
      done
    fi
  fi

  # 6. Keep shared monorepo git object store compact
  if [[ -d "$REPO_DIR/.git" ]]; then
    git -C "$REPO_DIR" gc --auto --quiet 2>/dev/null || true
  fi

  printf '[%s] Disk: %s\n' "$(date '+%Y-%m-%d %H:%M:%S')" "$(df -h / | awk 'NR==2 {print $3"/"$2" ("$5", avail "$4")"}')"
} >> "$LOG_FILE" 2>&1

# Keep log file capped at last 500 lines
if [[ -f "$LOG_FILE" ]]; then
  tail -n 500 "$LOG_FILE" > "${LOG_FILE}.tmp" && mv "${LOG_FILE}.tmp" "$LOG_FILE"
fi
