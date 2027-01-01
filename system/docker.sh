#!/usr/bin/env bash
set -euo pipefail

# ==============================================================================
# serverup — Official Docker CE, Compose v2.20+, Edge Network,
#            Caddy Bootstrap Config, Data Directories & Hygiene Timer
# ==============================================================================

if [ "$EUID" -ne 0 ]; then
  echo "Run with sudo/root: sudo $0" >&2
  exit 1
fi

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT_DIR"

[[ "$ROOT_DIR" != *[[:space:]]* ]] || {
  echo 'Install path must not contain whitespace (systemd units).' >&2
  exit 1
}

if command -v docker >/dev/null 2>&1 && docker --version 2>&1 | grep -qi podman; then
  echo "Podman shim detected instead of Docker Engine; aborting." >&2
  exit 1
fi

ensure_docker_apt_repo() {
  # shellcheck source=/dev/null
  . /etc/os-release
  install -m 0755 -d /etc/apt/keyrings
  curl -fsSL --proto '=https' --tlsv1.2 "https://download.docker.com/linux/${ID}/gpg" -o /etc/apt/keyrings/docker.asc
  chmod a+r /etc/apt/keyrings/docker.asc
  # Remove conflicting legacy docker.list entries that can trigger Signed-By errors
  rm -f /etc/apt/sources.list.d/docker.list
  cat > /etc/apt/sources.list.d/docker.sources <<EOF
Types: deb
URIs: https://download.docker.com/linux/${ID}
Suites: ${VERSION_CODENAME}
Components: stable
Architectures: $(dpkg --print-architecture)
Signed-By: /etc/apt/keyrings/docker.asc
EOF
}

compose_version_ok() {
  local ver major minor
  ver=$(docker compose version --short 2>/dev/null | sed 's/^v//' || true)
  [[ "$ver" =~ ^([0-9]+)\.([0-9]+) ]] || return 1
  major="${BASH_REMATCH[1]}"
  minor="${BASH_REMATCH[2]}"
  (( major > 2 || (major == 2 && minor >= 20) ))
}

export DEBIAN_FRONTEND=noninteractive
echo "[1/3] Checking Docker Engine & Compose..."
if ! command -v docker >/dev/null 2>&1; then
  ensure_docker_apt_repo
  apt-get -o DPkg::Lock::Timeout=120 update -y >/dev/null
  apt-get -o DPkg::Lock::Timeout=120 install -y docker-ce docker-ce-cli containerd.io docker-buildx-plugin docker-compose-plugin >/dev/null
elif ! compose_version_ok; then
  ensure_docker_apt_repo
  apt-get -o DPkg::Lock::Timeout=120 update -y >/dev/null
  apt-get -o DPkg::Lock::Timeout=120 install -y docker-compose-plugin docker-buildx-plugin >/dev/null
fi

DATA_DIR="${SERVERUP_DATA_DIR:-$(python3 "${ROOT_DIR}/cli/state.py" --resolve-data-dir "$ROOT_DIR" 2>/dev/null || printf '%s' "$ROOT_DIR")}"
SEC_JSON=$(python3 "${ROOT_DIR}/cli/state.py" --security-json "$DATA_DIR" 2>/dev/null || printf '{"deploy_engine":"none"}')
DEPLOY_ENGINE="${DEPLOY_ENGINE:-$(python3 -c 'import json,sys; print(json.loads(sys.argv[1]).get("deploy_engine","none"))' "$SEC_JSON")}"

SWARM_STATE=$(docker info --format '{{.Swarm.LocalNodeState}}' 2>/dev/null || echo inactive)
LIVE_RESTORE_VAL="true"
if [ "$DEPLOY_ENGINE" = "dokploy" ] || [ "$SWARM_STATE" = "active" ]; then
  LIVE_RESTORE_VAL="false"
fi

RUNNING_CONTAINERS=$({ docker ps -q 2>/dev/null || true; } | wc -l | tr -d ' ')

mkdir -p /etc/docker
if [ ! -f /etc/docker/daemon.json ]; then
  cat > /etc/docker/daemon.json <<EOF
{
  "live-restore": ${LIVE_RESTORE_VAL},
  "log-driver": "json-file",
  "log-opts": {
    "max-size": "10m",
    "max-file": "3"
  }
}
EOF
  if [ "${RUNNING_CONTAINERS:-0}" -eq 0 ] || [ "${SERVERUP_ALLOW_DOCKER_RESTART:-0}" = "1" ]; then
    systemctl restart docker
  else
    echo "Notice: /etc/docker/daemon.json created; skipping Docker restart because ${RUNNING_CONTAINERS} container(s) are running." >&2
  fi
else
  if [ "$LIVE_RESTORE_VAL" = "false" ]; then
    CHANGED=$(python3 - /etc/docker/daemon.json <<'PY'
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
    if [ "$CHANGED" = "1" ] && { [ "${RUNNING_CONTAINERS:-0}" -eq 0 ] || [ "${SERVERUP_ALLOW_DOCKER_RESTART:-0}" = "1" ]; }; then
      systemctl restart docker
    fi
  fi
fi

echo "[2/3] Configuring Docker daemon & edge-proxy network..."
systemctl enable --now docker >/dev/null
docker info >/dev/null

ensure_network() {
  local name="$1"
  if ! docker network inspect "$name" >/dev/null 2>&1; then
    docker network create --driver bridge "$name" >/dev/null
  fi
}

ensure_network edge-proxy

SERVER_USER="${SERVERUP_USER:-}"
if [ -z "$SERVER_USER" ] && [ -f /etc/serverup/server.conf ] && [ ! -L /etc/serverup/server.conf ]; then
  SERVER_USER=$(sed -n 's/^SERVERUP_USER=//p' /etc/serverup/server.conf | tail -n 1 | tr -d "\"'" || true)
fi

PREPARE_DATA_DIRS_PY='
import os, pathlib, sys, tempfile

base = pathlib.Path(sys.argv[1])
if base.is_symlink():
    raise SystemExit(f"Refusing symlinked DATA_DIR: {base}")

dirs_700 = [base, base / "credentials", base / "reports"]
dirs_all = [*dirs_700, base / "caddy", base / "caddy" / "sites"]
for dp in dirs_all:
    if dp.is_symlink():
        raise SystemExit(f"Refusing symlinked data path: {dp}")
    dp.mkdir(parents=True, exist_ok=True)

o_nofollow = getattr(os, "O_NOFOLLOW", 0)
o_dir = getattr(os, "O_DIRECTORY", 0)
for dp in dirs_700:
    fd = os.open(str(dp), os.O_RDONLY | o_nofollow | o_dir)
    try:
        os.fchmod(fd, 0o700)
    finally:
        os.close(fd)

caddyfile = base / "caddy" / "Caddyfile"
if not caddyfile.exists() and not caddyfile.is_symlink():
    if caddyfile.parent.is_symlink():
        raise SystemExit(f"Refusing symlink: {caddyfile.parent}")
    fd, tmp = tempfile.mkstemp(prefix=".Caddyfile.", dir=str(caddyfile.parent))
    try:
        os.fchmod(fd, 0o644)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write("# Managed by serverup — custom sites go in ~/Server/caddy/sites/*.caddy\nimport /etc/caddy/serverup/sites/*.caddy\n")
        pathlib.Path(tmp).replace(caddyfile)
    except Exception:
        pathlib.Path(tmp).unlink(missing_ok=True)
        raise
'

# Drop privileges to SERVER_USER when preparing user-owned DATA_DIR (eliminates root chmod/chown symlink TOCTOU)
if [ -n "$SERVER_USER" ] && id "$SERVER_USER" >/dev/null 2>&1; then
  USER_HOME=$(getent passwd "$SERVER_USER" | cut -d: -f6)
  if [[ "$DATA_DIR" == "${USER_HOME}"/* ]]; then
    runuser -u "$SERVER_USER" -- env -i HOME="$USER_HOME" USER="$SERVER_USER" PATH=/usr/local/bin:/usr/bin:/bin \
      python3 -c "$PREPARE_DATA_DIRS_PY" "$DATA_DIR"
  else
    python3 -c "$PREPARE_DATA_DIRS_PY" "$DATA_DIR"
  fi
else
  python3 -c "$PREPARE_DATA_DIRS_PY" "$DATA_DIR"
fi
rm -f /etc/profile.d/ssh-telegram-alert.sh

# Clean up stale v4 nightly backup systemd units when legacy backup stack is absent
if [ ! -f "${ROOT_DIR}/stack/backup/run-backup.sh" ]; then
  if command -v systemctl >/dev/null 2>&1 && [ -d /run/systemd/system ]; then
    systemctl disable --now data-backup.timer data-backup.service >/dev/null 2>&1 || true
  fi
  rm -f /etc/systemd/system/data-backup.timer \
        /etc/systemd/system/data-backup.service \
        /etc/systemd/system/data-backup-failure.service
fi

echo "[3/3] Preparing data directories & hygiene timer..."
# Weekly rollback-safe Docker hygiene timer
cat > /etc/systemd/system/server-hygiene.service <<EOF
[Unit]
Description=Rollback-safe Docker image and BuildKit cache hygiene
Requires=docker.service
After=docker.service

[Service]
Type=oneshot
EnvironmentFile=-/etc/serverup/server.conf
WorkingDirectory=${ROOT_DIR}
ExecStart=/usr/bin/env python3 ${ROOT_DIR}/cli/main.py --internal hygiene
EOF

cat > /etc/systemd/system/server-hygiene.timer <<'EOF'
[Unit]
Description=Weekly rollback-safe Docker hygiene

[Timer]
OnCalendar=Sun *-*-* 04:30:00
Persistent=true
Unit=server-hygiene.service

[Install]
WantedBy=timers.target
EOF

if command -v systemctl >/dev/null 2>&1 && [ -d /run/systemd/system ]; then
  systemctl daemon-reload
  systemctl enable --now server-hygiene.timer >/dev/null
fi

echo "OK Docker, edge-proxy network, Caddy bootstrap, directories, and hygiene timer ready"
