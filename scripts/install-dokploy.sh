#!/usr/bin/env bash
set -euo pipefail

# ==============================================================================
# Optional Platform Installer: Dokploy v0.31.13 (Recommended for 8+ GB RAM VPS)
# ==============================================================================

if [ "$EUID" -ne 0 ]; then
  echo "Run with sudo: sudo $0" >&2
  exit 1
fi

DOKPLOY_VERSION="${DOKPLOY_VERSION:-v0.31.13}"

MEM_MB=$(awk '/^MemTotal:/ {print int($2/1024)}' /proc/meminfo)
if [ "${MEM_MB:-0}" -lt 6000 ]; then
  echo "⚠️ Detected ${MEM_MB} MB RAM. Dokploy + Swarm uses ~1 GB idle and is recommended for 8+ GB VPS."
  read -r -p "Continue installing Dokploy ${DOKPLOY_VERSION} anyway? [y/N]: " ans
  [[ "$ans" =~ ^[Yy]$ ]] || exit 0
fi

if docker ps --format '{{.Names}}' | grep -Eq '^(openship-edge|server-caddy)$'; then
  echo "❌ Stop Openship or Caddy first — Dokploy/Traefik requires free ports 80 and 443." >&2
  exit 1
fi

echo "🚀 Installing Dokploy ${DOKPLOY_VERSION}..."
INSTALLER=$(mktemp)
trap 'rm -f -- "$INSTALLER"' EXIT
curl -fsSL --connect-timeout 10 --max-time 60 https://dokploy.com/install.sh -o "$INSTALLER"
DOKPLOY_VERSION="$DOKPLOY_VERSION" bash "$INSTALLER"
echo "✅ Dokploy ${DOKPLOY_VERSION} installed. Configure an HTTPS domain and restrict port 3000."
