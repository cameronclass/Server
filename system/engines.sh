#!/usr/bin/env bash
set -euo pipefail

# ==============================================================================
# serverup — Stateless Root Primitives for External Deploy Engines (Dokploy / Coolify)
# ==============================================================================
# Orchestration, port checks, state/env updates & rollback live in cli/engines.py.
# Usage:
#   sudo system/engines.sh dokploy-stop
#   sudo system/engines.sh dokploy-start
#   sudo system/engines.sh coolify-stop
#   sudo system/engines.sh coolify-start
#   sudo system/engines.sh coolify-ssh-sync [ssh_port]
# ==============================================================================

if [ "$EUID" -ne 0 ]; then
  echo "Run with sudo/root: sudo $0 <command>" >&2
  exit 1
fi

CMD="${1:-}"
shift || true

TMP_INSTALLER=""
cleanup_tmp() {
  if [ -n "${TMP_INSTALLER:-}" ] && [ -f "$TMP_INSTALLER" ]; then
    rm -f "$TMP_INSTALLER"
  fi
}
trap cleanup_tmp EXIT

ensure_live_restore_disabled() {
  local daemon_json="/etc/docker/daemon.json"
  if [ ! -f "$daemon_json" ]; then
    return 0
  fi
  local changed
  changed=$(python3 - "$daemon_json" <<'PY'
import json, pathlib, sys
p = pathlib.Path(sys.argv[1])
try:
    data = json.loads(p.read_text(encoding="utf-8"))
except Exception:
    print("0")
    raise SystemExit(0)
if isinstance(data, dict) and data.get("live-restore") is True:
    data["live-restore"] = False
    p.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    print("1")
else:
    print("0")
PY
)
  if [ "$changed" = "1" ] && command -v systemctl >/dev/null 2>&1; then
    systemctl restart docker
  fi
}

cmd_dokploy_stop() {
  # Disable Traefik watchdog timer first so systemd never resurrects dokploy-traefik on reboot
  if command -v systemctl >/dev/null 2>&1 && [ -d /run/systemd/system ]; then
    systemctl disable --now dokploy-traefik.timer dokploy-traefik.service >/dev/null 2>&1 || true
  fi
  if command -v docker >/dev/null 2>&1; then
    if docker inspect dokploy-traefik >/dev/null 2>&1; then
      docker update --restart=no dokploy-traefik >/dev/null 2>&1 || true
      docker stop dokploy-traefik >/dev/null 2>&1 || true
    fi
    local svc
    for svc in dokploy dokploy-postgres dokploy-redis; do
      if docker service inspect "$svc" >/dev/null 2>&1; then
        docker service scale "${svc}=0" >/dev/null 2>&1 || true
      fi
    done
  fi
  echo "OK Dokploy stopped cleanly (volumes and /etc/dokploy preserved)"
}

cmd_dokploy_start() {
  command -v docker >/dev/null 2>&1 || { echo "Docker is required before starting Dokploy." >&2; exit 1; }
  ensure_live_restore_disabled

  # Re-activate existing Dokploy installation without re-running upstream install.sh
  if docker service inspect dokploy >/dev/null 2>&1; then
    local svc
    for svc in dokploy-postgres dokploy-redis dokploy; do
      if docker service inspect "$svc" >/dev/null 2>&1; then
        docker service scale "${svc}=1" >/dev/null
      fi
    done
    if docker inspect dokploy-traefik >/dev/null 2>&1; then
      docker update --restart=always dokploy-traefik >/dev/null 2>&1 || true
      docker start dokploy-traefik >/dev/null 2>&1 || true
    fi
    if command -v systemctl >/dev/null 2>&1 && [ -d /run/systemd/system ]; then
      systemctl enable --now dokploy-traefik.timer >/dev/null 2>&1 || true
    fi
    echo "OK Dokploy re-activated"
    return 0
  fi

  # Guard against destroying a pre-existing unrelated Docker Swarm
  local swarm_state
  swarm_state=$(docker info --format '{{.Swarm.LocalNodeState}}' 2>/dev/null || echo inactive)
  if [ "$swarm_state" = "active" ]; then
    echo "Refusing fresh Dokploy install: an unrelated Docker Swarm is already active (upstream Dokploy installer resets Swarm)." >&2
    exit 1
  fi

  TMP_INSTALLER=$(mktemp)
  curl -fsSL --proto '=https' --tlsv1.2 --connect-timeout 10 --max-time 60 \
    https://dokploy.com/install.sh -o "$TMP_INSTALLER"
  ADVERTISE_ADDR=127.0.0.1 DOCKER_SWARM_INIT_ARGS="--listen-addr 127.0.0.1:2377" sh "$TMP_INSTALLER"
  echo "OK Dokploy installed (Swarm control plane bound to 127.0.0.1)"
}

cmd_coolify_stop() {
  if command -v docker >/dev/null 2>&1; then
    if [ -f /data/coolify/proxy/docker-compose.yml ]; then
      docker compose -f /data/coolify/proxy/docker-compose.yml down >/dev/null 2>&1 || true
    fi
    if [ -f /data/coolify/source/docker-compose.yml ]; then
      local args=(-f /data/coolify/source/docker-compose.yml)
      [ -f /data/coolify/source/docker-compose.prod.yml ] && args+=(-f /data/coolify/source/docker-compose.prod.yml)
      [ -f /data/coolify/source/.env ] && args=(--env-file /data/coolify/source/.env "${args[@]}")
      docker compose "${args[@]}" down >/dev/null 2>&1 || true
    fi
  fi
  echo "OK Coolify stopped cleanly (volumes and /data/coolify preserved)"
}

cmd_coolify_start() {
  command -v docker >/dev/null 2>&1 || { echo "Docker is required before starting Coolify." >&2; exit 1; }

  # Pre-create deterministic bridge name br-coolify so UFW can allow it cleanly on Tailscale-only SSH hosts
  if ! docker network inspect coolify >/dev/null 2>&1; then
    docker network create --driver bridge -o com.docker.network.bridge.name=br-coolify coolify >/dev/null
  fi

  if [ -f /data/coolify/source/docker-compose.yml ]; then
    local args=(-f /data/coolify/source/docker-compose.yml)
    [ -f /data/coolify/source/docker-compose.prod.yml ] && args+=(-f /data/coolify/source/docker-compose.prod.yml)
    [ -f /data/coolify/source/.env ] && args=(--env-file /data/coolify/source/.env "${args[@]}")
    docker compose "${args[@]}" up -d >/dev/null
    if [ -f /data/coolify/proxy/docker-compose.yml ]; then
      docker compose -f /data/coolify/proxy/docker-compose.yml up -d >/dev/null
    fi
    echo "OK Coolify re-activated"
    return 0
  fi

  TMP_INSTALLER=$(mktemp)
  curl -fsSL --proto '=https' --tlsv1.2 --connect-timeout 10 --max-time 60 \
    https://cdn.coollabs.io/coolify/install.sh -o "$TMP_INSTALLER"
  DO_NOT_TRACK=1 bash "$TMP_INSTALLER"
  echo "OK Coolify installed"
}

cmd_coolify_ssh_sync() {
  local ssh_port="${1:-22}"
  [[ "$ssh_port" =~ ^[0-9]+$ ]] && (( ssh_port >= 1 && ssh_port <= 65535 )) || {
    echo "Invalid SSH port: ${ssh_port}" >&2
    exit 1
  }

  local priv_key="/data/coolify/ssh/keys/id.root@host.docker.internal"
  if [ ! -f "$priv_key" ]; then
    echo "Coolify private key not found at ${priv_key}; skipping SSH bridge sync." >&2
    return 0
  fi

  # Upstream Coolify installer removes the .pub file immediately; derive it directly from the private key
  local pubkey
  pubkey=$(ssh-keygen -y -f "$priv_key")

  local svc_user="coolify-ssh"
  if ! id "$svc_user" >/dev/null 2>&1; then
    if command -v adduser >/dev/null 2>&1; then
      adduser --disabled-password --gecos '' "$svc_user" >/dev/null
    else
      useradd -m -s /bin/bash "$svc_user"
    fi
  fi

  getent group docker >/dev/null 2>&1 && usermod -aG docker "$svc_user" || true
  usermod -aG sudo "$svc_user" 2>/dev/null || true

  local sudoers_tmp
  sudoers_tmp=$(mktemp)
  printf '%s ALL=(ALL) NOPASSWD:ALL\n' "$svc_user" > "$sudoers_tmp"
  visudo -cf "$sudoers_tmp" >/dev/null
  install -m 440 "$sudoers_tmp" "/etc/sudoers.d/91-${svc_user}"
  rm -f "$sudoers_tmp"

  local svc_home svc_grp
  svc_home=$(getent passwd "$svc_user" | cut -d: -f6)
  svc_grp=$(id -gn "$svc_user")
  install -d -m 700 -o "$svc_user" -g "$svc_grp" "${svc_home}/.ssh"
  local restricted="from=\"172.16.0.0/12,10.0.0.0/8,127.0.0.1\",no-port-forwarding,no-X11-forwarding,no-agent-forwarding ${pubkey}"
  printf '%s\n' "$restricted" > "${svc_home}/.ssh/authorized_keys"
  chmod 600 "${svc_home}/.ssh/authorized_keys"
  chown "${svc_user}:${svc_grp}" "${svc_home}/.ssh/authorized_keys"

  # Update Coolify localhost record (id=0) to use coolify-ssh and configured SSH port if coolify-db is up
  if command -v docker >/dev/null 2>&1 && docker ps --format '{{.Names}}' | grep -qx 'coolify-db'; then
    docker exec -i coolify-db sh -ec \
      'psql -X -U "${POSTGRES_USER:-coolify}" -d "${POSTGRES_DB:-coolify}" -v ON_ERROR_STOP=1 -c "UPDATE servers SET \"user\" = '\''coolify-ssh'\'', port = $1 WHERE id = 0;"' \
      sh "$ssh_port" >/dev/null 2>&1 || true
  fi

  echo "OK Coolify localhost SSH synced to ${svc_user}:${ssh_port} (PermitRootLogin stays disabled)"
}

case "$CMD" in
  dokploy-stop)     cmd_dokploy_stop ;;
  dokploy-start)    cmd_dokploy_start ;;
  coolify-stop)     cmd_coolify_stop ;;
  coolify-start)    cmd_coolify_start ;;
  coolify-ssh-sync) cmd_coolify_ssh_sync "${1:-22}" ;;
  *)
    echo "Usage: $0 {dokploy-stop|dokploy-start|coolify-stop|coolify-start|coolify-ssh-sync [port]}" >&2
    exit 64
    ;;
esac
