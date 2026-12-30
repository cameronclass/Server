#!/usr/bin/env bash
set -euo pipefail

# ==============================================================================
# serverup — Stateless Root Primitives for Deploy Engines
#            (Openship official installer, Dokploy, Coolify)
# ==============================================================================
# Orchestration, port checks, state/env updates & rollback live in cli/engines.py.
# Usage:
#   sudo system/engines.sh openship-start [public_url] [admin_email] [ssh_port] [ssh_user]
#   sudo system/engines.sh openship-stop
#   sudo system/engines.sh openship-update
#   sudo system/engines.sh openship-reset-password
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
OPENSHIP_BIN=""
cleanup_tmp() {
  if [ -n "${TMP_INSTALLER:-}" ] && [ -f "$TMP_INSTALLER" ]; then
    rm -f "$TMP_INSTALLER"
  fi
}
trap cleanup_tmp EXIT

# Canonical root environment for official Openship CLI (avoids split-brain ~/.openship)
set_openship_env() {
  export HOME=/root
  export OPENSHIP_HOME="${OPENSHIP_HOME:-/root/.openship}"
}

find_openship_bin() {
  if [ -x "${OPENSHIP_HOME}/bin/openship" ]; then
    OPENSHIP_BIN="${OPENSHIP_HOME}/bin/openship"
    return 0
  fi
  if [ -x /usr/local/bin/openship ]; then
    OPENSHIP_BIN="/usr/local/bin/openship"
    return 0
  fi
  local found
  found=$(command -v openship 2>/dev/null || true)
  if [ -n "$found" ] && [ -x "$found" ]; then
    OPENSHIP_BIN="$found"
    return 0
  fi
  OPENSHIP_BIN=""
  return 1
}

ensure_openship_cli() {
  set_openship_env
  if find_openship_bin; then
    return 0
  fi
  TMP_INSTALLER=$(mktemp)
  curl -fsSL --proto '=https' --tlsv1.2 --connect-timeout 10 --max-time 60 \
    https://get.openship.io -o "$TMP_INSTALLER"
  HOME=/root OPENSHIP_HOME="$OPENSHIP_HOME" OPENSHIP_NO_LAUNCH=1 sh "$TMP_INSTALLER"
  find_openship_bin || {
    echo "Openship installer finished, but openship CLI binary was not found under ${OPENSHIP_HOME}/bin or PATH." >&2
    exit 1
  }
}

check_openship_v4_collision() {
  command -v docker >/dev/null 2>&1 || return 0
  local legacy_containers=""
  legacy_containers=$(docker ps -a --filter label=com.docker.compose.project=serverup --format '{{.Names}}' 2>/dev/null | grep -E '^openship(-|$)' || true)
  if [ -n "$legacy_containers" ]; then
    echo "Refusing silent Openship takeover: legacy serverup v4 Openship containers detected (${legacy_containers//$'\n'/, })." >&2
    echo "Back up your data and remove legacy v4 containers/volumes first, or stay on v4 via: serverup update --to v4.2.0" >&2
    exit 1
  fi
  if docker volume inspect openship-postgres >/dev/null 2>&1 && ! docker volume inspect openship_postgres_data >/dev/null 2>&1; then
    echo "Refusing silent Openship takeover: legacy v4 volume 'openship-postgres' exists without official 'openship_postgres_data'." >&2
    echo "Back up and migrate or remove 'openship-postgres' first, or stay on v4 via: serverup update --to v4.2.0" >&2
    exit 1
  fi
}

seed_openship_bind_addr() {
  local compose_dir="${OPENSHIP_HOME}/compose"
  local env_path="${compose_dir}/.env"
  mkdir -p "$compose_dir"
  chmod 700 "$compose_dir" 2>/dev/null || true
  if [ -L "$env_path" ]; then
    echo "Refusing symlinked Openship compose env: ${env_path}" >&2
    exit 1
  fi
  if [ ! -f "$env_path" ]; then
    (
      umask 077
      printf 'OPENSHIP_BIND_ADDR=127.0.0.1\n' > "$env_path"
    )
    chmod 600 "$env_path"
  elif ! grep -q '^OPENSHIP_BIND_ADDR=' "$env_path"; then
    printf '\nOPENSHIP_BIND_ADDR=127.0.0.1\n' >> "$env_path"
    chmod 600 "$env_path"
  fi
}

clean_legacy_v4_edge_configs() {
  local sites_dir="/var/lib/openship/edge/sites-enabled"
  [ -d "$sites_dir" ] || return 0
  rm -f "${sites_dir}/00-infra-ws.conf" "${sites_dir}"/zz-infra-*.conf 2>/dev/null || true
}

cmd_openship_start() {
  local public_url="${1:-}"
  local admin_email="${2:-}"
  local ssh_port="${3:-}"
  local ssh_user="${4:-}"

  command -v docker >/dev/null 2>&1 || { echo "Docker is required before starting Openship." >&2; exit 1; }

  if [ -n "$public_url" ]; then
    [[ "$public_url" =~ ^https://[A-Za-z0-9][A-Za-z0-9.-]*\.[A-Za-z]{2,}$ ]] || {
      echo "Invalid Openship public URL: ${public_url}" >&2
      exit 1
    }
  fi
  if [ -n "$admin_email" ]; then
    [[ "$admin_email" =~ ^[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}$ ]] || {
      echo "Invalid admin/ACME email: ${admin_email}" >&2
      exit 1
    }
  fi
  if [ -n "$ssh_port" ]; then
    [[ "$ssh_port" =~ ^[0-9]+$ ]] && (( 10#$ssh_port >= 1 && 10#$ssh_port <= 65535 )) || {
      echo "Invalid SSH port: ${ssh_port}" >&2
      exit 1
    }
  fi
  if [ -n "$ssh_user" ]; then
    [[ "$ssh_user" =~ ^[a-z_][a-z0-9_-]{0,31}$ ]] || {
      echo "Invalid SSH user: ${ssh_user}" >&2
      exit 1
    }
  fi

  set_openship_env
  check_openship_v4_collision
  ensure_openship_cli
  clean_legacy_v4_edge_configs

  # Determine whether this is a genuinely fresh Openship install BEFORE seeding bind addr
  local compose_yml="${OPENSHIP_HOME}/compose/docker-compose.yml"
  local env_path="${OPENSHIP_HOME}/compose/.env"
  local is_fresh=1
  if [ -f "$compose_yml" ]; then
    is_fresh=0
  elif [ -f "$env_path" ] && grep -Eqv '^[[:space:]]*(#|$|OPENSHIP_BIND_ADDR=)' "$env_path"; then
    is_fresh=0
  fi

  seed_openship_bind_addr

  local args=(up)
  if [ -n "$public_url" ]; then
    args+=(--public-url "$public_url" --managed-edge)
    if [ -n "$admin_email" ]; then
      args+=(--acme-email "$admin_email")
    fi
  fi

  if [ -n "$ssh_port" ] && [ -n "$ssh_user" ]; then
    args+=(--host-ssh-port "$ssh_port" --host-ssh-user "$ssh_user")
  elif [ -n "$ssh_port" ] && [ "${OPENSHIP_HOST_CONTROL:-0}" = "1" ]; then
    args+=(--host-ssh-port "$ssh_port")
  else
    args+=(--no-host-control)
  fi

  # NEVER pass --non-interactive or OPENSHIP_ADMIN_PASSWORD after initial bootstrap
  if [ "${OPENSHIP_BOOTSTRAP:-0}" = "1" ] && [ "$is_fresh" -eq 1 ] && [ -n "${OPENSHIP_ADMIN_PASSWORD:-}" ] && [ -n "$admin_email" ]; then
    args+=(--non-interactive --admin-email "$admin_email")
    HOME=/root OPENSHIP_HOME="$OPENSHIP_HOME" OPENSHIP_ADMIN_PASSWORD="$OPENSHIP_ADMIN_PASSWORD" "$OPENSHIP_BIN" "${args[@]}"
  else
    env -u OPENSHIP_ADMIN_PASSWORD HOME=/root OPENSHIP_HOME="$OPENSHIP_HOME" "$OPENSHIP_BIN" "${args[@]}"
  fi
  echo "OK Openship started"
}

cmd_openship_stop() {
  set_openship_env
  if find_openship_bin; then
    HOME=/root OPENSHIP_HOME="$OPENSHIP_HOME" "$OPENSHIP_BIN" stop >/dev/null 2>&1 || true
  fi
  if command -v docker >/dev/null 2>&1; then
    local cid
    for cid in $(
      {
        docker ps -q --filter label=com.docker.compose.project=openship 2>/dev/null || true
        docker ps -q --filter 'name=^openship-' 2>/dev/null || true
      } | awk '!seen[$0]++'
    ); do
      docker update --restart=no "$cid" >/dev/null 2>&1 || true
      docker stop "$cid" >/dev/null 2>&1 || true
    done
  fi
  echo "OK Openship stopped cleanly (volumes and ${OPENSHIP_HOME} preserved)"
}

cmd_openship_update() {
  set_openship_env
  ensure_openship_cli
  HOME=/root OPENSHIP_HOME="$OPENSHIP_HOME" "$OPENSHIP_BIN" update
}

cmd_openship_reset_password() {
  set_openship_env
  ensure_openship_cli
  HOME=/root OPENSHIP_HOME="$OPENSHIP_HOME" "$OPENSHIP_BIN" reset-admin-password
}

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
  openship-start)          cmd_openship_start "${1:-}" "${2:-}" "${3:-}" "${4:-}" ;;
  openship-stop)           cmd_openship_stop ;;
  openship-update)         cmd_openship_update ;;
  openship-reset-password) cmd_openship_reset_password ;;
  dokploy-stop)            cmd_dokploy_stop ;;
  dokploy-start)           cmd_dokploy_start ;;
  coolify-stop)            cmd_coolify_stop ;;
  coolify-start)           cmd_coolify_start ;;
  coolify-ssh-sync)        cmd_coolify_ssh_sync "${1:-22}" ;;
  *)
    echo "Usage: $0 {openship-start [url] [email] [ssh_port] [ssh_user]|openship-stop|openship-update|openship-reset-password|dokploy-stop|dokploy-start|coolify-stop|coolify-start|coolify-ssh-sync [port]}" >&2
    exit 64
    ;;
esac
