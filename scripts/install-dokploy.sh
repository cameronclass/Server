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

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"

if command -v docker >/dev/null 2>&1 && docker ps --format '{{.Names}}' | grep -Eq '^(openship-edge|server-caddy)$'; then
  echo "❌ Stop Openship or Caddy first — Dokploy/Traefik requires free ports 80 and 443." >&2
  exit 1
fi

# Docker Swarm mode (`docker swarm init`) rejects `"live-restore": true` in /etc/docker/daemon.json
if [ -f /etc/docker/daemon.json ] && grep -q '"live-restore"[[:space:]]*:[[:space:]]*true' /etc/docker/daemon.json; then
  echo "🔧 Disabling Docker live-restore (incompatible with Dokploy Swarm mode)..."
  python3 - <<'PY'
import json, pathlib
p = pathlib.Path("/etc/docker/daemon.json")
cfg = json.loads(p.read_text())
cfg.pop("live-restore", None)
p.write_text(json.dumps(cfg, indent=2) + "\n")
PY
  if command -v systemctl >/dev/null 2>&1 && systemctl is-active --quiet docker; then
    systemctl restart docker
  fi
fi

# Remove openship/caddy from COMPOSE_PROFILES so future `just up` or reboots never collide on 80/443
if [ -f "${ROOT_DIR}/.env" ]; then
  python3 - "${ROOT_DIR}/.env" <<'PY'
import pathlib, sys
p = pathlib.Path(sys.argv[1])
lines = []
for line in p.read_text().splitlines():
    if line.startswith("COMPOSE_PROFILES="):
        items = [x.strip() for x in line.split("=", 1)[1].split(",") if x.strip() not in ("", "openship", "caddy", "arcane", "komodo")]
        lines.append("COMPOSE_PROFILES=" + ",".join(items))
    else:
        lines.append(line)
p.write_text("\n".join(lines) + "\n")
PY
fi

echo "🚀 Installing Dokploy ${DOKPLOY_VERSION}..."
INSTALLER=$(mktemp)
trap 'rm -f -- "$INSTALLER"' EXIT
curl -fsSL --connect-timeout 10 --max-time 60 https://dokploy.com/install.sh -o "$INSTALLER"
DOKPLOY_VERSION="$DOKPLOY_VERSION" bash "$INSTALLER"
echo "✅ Dokploy ${DOKPLOY_VERSION} installed."
echo "🔒 Port 3000 is blocked by UFW/DOCKER-USER from the public internet."
echo "   Open initial setup safely via SSH tunnel from your computer:"
echo "   ssh -L 3000:127.0.0.1:3000 admin@YOUR_VPS_IP   # then open http://localhost:3000 and set an HTTPS domain"
