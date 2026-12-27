#!/usr/bin/env bash
set -euo pipefail

# ==============================================================================
# Bootstrap 03 — Docker Engine, Log Rotation, Shared Networks & Host Dirs
# ==============================================================================

if [ "$EUID" -ne 0 ]; then
  echo "Run with sudo/root: sudo $0" >&2
  exit 1
fi

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT_DIR"

if ! command -v docker >/dev/null 2>&1; then
  echo "🐳 Installing Docker Engine from official repository..."
  # shellcheck source=/dev/null
  . /etc/os-release
  install -m 0755 -d /etc/apt/keyrings
  curl -fsSL "https://download.docker.com/linux/${ID}/gpg" -o /etc/apt/keyrings/docker.asc
  chmod a+r /etc/apt/keyrings/docker.asc
  printf 'deb [arch=%s signed-by=/etc/apt/keyrings/docker.asc] https://download.docker.com/linux/%s %s stable\n' \
    "$(dpkg --print-architecture)" "$ID" "$VERSION_CODENAME" > /etc/apt/sources.list.d/docker.list
  export DEBIAN_FRONTEND=noninteractive
  apt-get update -y
  apt-get install -y docker-ce docker-ce-cli containerd.io docker-buildx-plugin docker-compose-plugin
fi

mkdir -p /etc/docker
if [ ! -f /etc/docker/daemon.json ]; then
  cat > /etc/docker/daemon.json <<'EOF'
{
  "live-restore": true,
  "log-driver": "json-file",
  "log-opts": {
    "max-size": "10m",
    "max-file": "3"
  }
}
EOF
  systemctl restart docker
else
  systemctl enable --now docker
fi

docker info >/dev/null

ensure_network() {
  local name="$1"
  local internal="${2:-false}"
  if ! docker network inspect "$name" >/dev/null 2>&1; then
    if [ "$internal" = true ]; then
      docker network create --driver bridge --internal "$name" >/dev/null
    else
      docker network create --driver bridge "$name" >/dev/null
    fi
    echo "  + Created network: $name (internal=$internal)"
  fi
}

echo "🌐 Ensuring segmented Docker networks..."
ensure_network data-internal true
ensure_network data-app true
ensure_network edge-proxy false
ensure_network data-backup-egress false
ensure_network data-mail-internal true
ensure_network data-mail-egress false
ensure_network data-proxy-egress false

get_env_val() {
  local val=""
  if [ -f "${ROOT_DIR}/.env" ]; then
    val=$(sed -n "s/^${1}=//p" "${ROOT_DIR}/.env" | tail -n 1 | sed -e 's/^"//' -e 's/"$//' -e "s/^'//" -e "s/'$//" || true)
  fi
  printf '%s' "${val:-$2}"
}

PROJECTS_DIR=$(get_env_val ARCANE_PROJECTS_DIR "${ROOT_DIR}/projects")
KOMODO_DIR=$(get_env_val KOMODO_PERIPHERY_DIR "${ROOT_DIR}/komodo")
FILES_DIR=$(get_env_val FILEBROWSER_DATA_ROOT "${ROOT_DIR}/files")

echo "📁 Ensuring host directories..."
mkdir -p \
  "${ROOT_DIR}/backups" \
  "${ROOT_DIR}/credentials" \
  "${ROOT_DIR}/backup/ssh" \
  "${ROOT_DIR}/modules/proxy-caddy/caddy.d" \
  "$PROJECTS_DIR" \
  "$KOMODO_DIR" \
  "$FILES_DIR" \
  /var/lib/openship/edge/sites-enabled \
  /var/lib/openship/edge/acme \
  /etc/letsencrypt/renewal-hooks/deploy \
  /opt/openship/static

# FileBrowser Quantum runs as UID/GID 1000:1000 inside the container
if [ "$(stat -c '%u:%g' "$FILES_DIR" 2>/dev/null || echo '')" = "0:0" ]; then
  chown 1000:1000 "$FILES_DIR"
fi

# Ensure fail-closed `(admin_auth)` snippet exists before `docker compose up` in Caddy mode
CADDY_RUNTIME="${ROOT_DIR}/modules/proxy-caddy/caddy.d/zz-infra.caddy"
if [ ! -f "$CADDY_RUNTIME" ]; then
  cat > "$CADDY_RUNTIME" <<'EOF'
# Managed by Server v2 (scripts/sync-routes.sh) — fail-closed until Passkey SSO is synced
(admin_auth) {
	respond "Passkey SSO setup required. Complete Pocket ID + Tinyauth setup and run: sudo just routes" 503
}
EOF
fi

chmod 700 "${ROOT_DIR}/backups" "${ROOT_DIR}/credentials" "${ROOT_DIR}/backup/ssh"

# Remove legacy insecure SSH Telegram alert script if present
rm -f /etc/profile.d/ssh-telegram-alert.sh

echo "✅ Docker Engine, segmented networks, and directories ready."
