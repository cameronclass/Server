#!/usr/bin/env bash
set -euo pipefail

# ==============================================================================
# Optional Offload Helper: Build Docker Image on Your PC/Mac -> Ship over SSH
# ==============================================================================
# By default, Openship builds projects directly on your VPS.
# Use this script when a heavy project (large Next.js/Rust/monorepo) needs your
# local computer's CPU/RAM — zero GitHub Actions minutes & zero external registry!
#
# Usage:
#   ./scripts/deploy-local-build.sh <project_dir> <image:tag> <user@vps_host> [platform] [remote_cmd]
#
# Examples:
#   ./scripts/deploy-local-build.sh ../my-site my-site:latest admin@1.2.3.4
#   ./scripts/deploy-local-build.sh ../my-site my-site:v2 admin@1.2.3.4 linux/amd64 "docker restart my-site"
# ==============================================================================

if [ "$#" -lt 3 ] || [ "$#" -gt 5 ]; then
  echo "Usage: $0 <project_dir> <image:tag> <user@vps_host> [platform=linux/amd64] [remote_cmd]" >&2
  exit 1
fi

PROJECT_DIR="$1"
IMAGE_TAG="$2"
REMOTE_HOST="$3"
PLATFORM="${4:-linux/amd64}"
REMOTE_CMD="${5:-}"

[[ -d "$PROJECT_DIR" ]] || { echo "❌ Project directory not found: $PROJECT_DIR" >&2; exit 1; }
[[ "$REMOTE_HOST" != -* && "$REMOTE_HOST" =~ ^[a-zA-Z0-9._@-]+(:[0-9]+)?$ ]] || {
  echo "❌ Invalid SSH target (expected user@host): $REMOTE_HOST" >&2; exit 1;
}
[[ "$IMAGE_TAG" =~ ^[a-z0-9][a-z0-9._/-]*:[a-zA-Z0-9._-]+$ ]] || {
  echo "❌ Invalid image:tag format (example: my-app:latest): $IMAGE_TAG" >&2
  exit 1
}
[[ "$PLATFORM" =~ ^[a-z0-9]+/[a-z0-9/]+$ ]] || {
  echo "❌ Invalid platform (example: linux/amd64 or linux/arm64): $PLATFORM" >&2
  exit 1
}

for cmd in docker ssh; do
  command -v "$cmd" >/dev/null || { echo "❌ Missing prerequisite on local machine: $cmd" >&2; exit 1; }
done

echo "🔨 [1/3] Building ${IMAGE_TAG} locally for ${PLATFORM} (using your computer's CPU/RAM)..."
if docker buildx version >/dev/null 2>&1; then
  docker buildx build --platform "$PLATFORM" --load -t "$IMAGE_TAG" "$PROJECT_DIR"
else
  docker build --platform "$PLATFORM" -t "$IMAGE_TAG" "$PROJECT_DIR"
fi

echo "🚀 [2/3] Streaming compressed image over SSH to ${REMOTE_HOST} (no registry / no GitHub Actions)..."
REMOTE_LOAD='docker info >/dev/null 2>&1 && docker load || sudo -n docker load'
if command -v zstd >/dev/null 2>&1 && ssh -o BatchMode=yes -o ConnectTimeout=10 -- "$REMOTE_HOST" 'command -v zstd >/dev/null 2>&1' 2>/dev/null; then
  docker save "$IMAGE_TAG" | zstd -T0 -3 | ssh -- "$REMOTE_HOST" "set -euo pipefail; zstd -d | (${REMOTE_LOAD})"
else
  docker save "$IMAGE_TAG" | gzip -3 | ssh -- "$REMOTE_HOST" "set -euo pipefail; gunzip | (${REMOTE_LOAD})"
fi

if [ -n "$REMOTE_CMD" ]; then
  echo "🔄 [3/3] Running remote restart command on ${REMOTE_HOST}..."
  ssh -- "$REMOTE_HOST" "$REMOTE_CMD"
else
  echo "✅ [3/3] Image ${IMAGE_TAG} is loaded on ${REMOTE_HOST}!"
  echo "   In Openship (or Compose), deploy/redeploy using image: ${IMAGE_TAG} (pull policy: never / local)."
fi
