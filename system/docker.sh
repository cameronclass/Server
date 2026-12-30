#!/usr/bin/env bash
set -euo pipefail

# ==============================================================================
# serverup — Official Docker CE, Compose v2.20+, Segmented Networks,
#            Caddy Bootstrap Config, Directories & Systemd Timers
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

RUNNING_CONTAINERS=$(docker ps -q 2>/dev/null | wc -l | tr -d ' ' || echo 0)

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
  systemctl enable --now docker >/dev/null
fi

docker info >/dev/null

ensure_network() {
  local name="$1" internal="${2:-false}"
  if ! docker network inspect "$name" >/dev/null 2>&1; then
    if [ "$internal" = true ]; then
      docker network create --driver bridge --internal "$name" >/dev/null
    else
      docker network create --driver bridge "$name" >/dev/null
    fi
  fi
}

ensure_network data-internal true
ensure_network data-app true
ensure_network edge-proxy false
ensure_network data-backup-egress false
ensure_network data-mail-internal true
ensure_network data-mail-egress false
ensure_network data-proxy-egress false

SERVER_USER="${SERVERUP_USER:-}"
if [ -z "$SERVER_USER" ] && [ -f /etc/serverup/server.conf ] && [ ! -L /etc/serverup/server.conf ]; then
  SERVER_USER=$(sed -n 's/^SERVERUP_USER=//p' /etc/serverup/server.conf | tail -n 1 | tr -d "\"'" || true)
fi

chown_if_user() {
  if [ -n "$SERVER_USER" ] && id "$SERVER_USER" >/dev/null 2>&1; then
    local grp p
    grp=$(id -gn "$SERVER_USER")
    for p in "$@"; do
      [ ! -L "$p" ] || { echo "Refusing symlink: ${p}" >&2; exit 1; }
    done
    chown -h "${SERVER_USER}:${grp}" "$@" 2>/dev/null || true
  fi
}

for _dp in "${DATA_DIR}" "${DATA_DIR}/backups" "${DATA_DIR}/credentials" "${DATA_DIR}/credentials/backup-ssh" "${DATA_DIR}/reports" "${DATA_DIR}/files" "${DATA_DIR}/projects" "${DATA_DIR}/caddy" "${DATA_DIR}/caddy/sites"; do
  [ ! -L "$_dp" ] || { echo "Refusing symlinked data path: ${_dp}" >&2; exit 1; }
done

mkdir -p \
  "${DATA_DIR}" \
  "${DATA_DIR}/backups" \
  "${DATA_DIR}/credentials" \
  "${DATA_DIR}/credentials/backup-ssh" \
  "${DATA_DIR}/reports" \
  "${DATA_DIR}/files" \
  "${DATA_DIR}/projects" \
  "${DATA_DIR}/caddy/sites" \
  /var/lib/openship/edge/sites-enabled \
  /var/lib/openship/edge/acme \
  /etc/letsencrypt/renewal-hooks/deploy \
  /opt/openship/static

# Seed bootstrap Caddyfile BEFORE compose_up so server-caddy always starts cleanly
if [ ! -e "${DATA_DIR}/caddy/Caddyfile" ] && [ ! -L "${DATA_DIR}/caddy" ] && [ ! -L "${DATA_DIR}/caddy/Caddyfile" ]; then
  python3 - "${DATA_DIR}/caddy/Caddyfile" <<'PY'
import os, pathlib, sys, tempfile
p = pathlib.Path(sys.argv[1])
if p.is_symlink() or p.parent.is_symlink():
    raise SystemExit(f"Refusing symlink: {p}")
fd, tmp = tempfile.mkstemp(prefix=".Caddyfile.", dir=str(p.parent))
try:
    os.fchmod(fd, 0o644)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write("# Managed by serverup — custom sites go in ~/Server/caddy/sites/*.caddy\nimport /etc/caddy/serverup/sites/*.caddy\n")
    pathlib.Path(tmp).replace(p)
except Exception:
    pathlib.Path(tmp).unlink(missing_ok=True)
    raise
PY
fi

chmod 700 "${DATA_DIR}" "${DATA_DIR}/backups" "${DATA_DIR}/credentials" "${DATA_DIR}/credentials/backup-ssh" "${DATA_DIR}/reports"
chown_if_user "${DATA_DIR}" "${DATA_DIR}/backups" "${DATA_DIR}/credentials" "${DATA_DIR}/credentials/backup-ssh" "${DATA_DIR}/reports" "${DATA_DIR}/files" "${DATA_DIR}/projects" "${DATA_DIR}/caddy" "${DATA_DIR}/caddy/sites" "${DATA_DIR}/caddy/Caddyfile"
rm -f /etc/profile.d/ssh-telegram-alert.sh

# Reconcile age key (always stored outside ./backups) & systemd timers
ENV_FILE="${DATA_DIR}/.env"
[ -f "$ENV_FILE" ] || ENV_FILE="${ROOT_DIR}/.env"
[ ! -L "$ENV_FILE" ] || { echo "Refusing symlinked env file: ${ENV_FILE}" >&2; exit 1; }
ACTIVE_PROFILES=""
if [ -f "$ENV_FILE" ]; then
  ACTIVE_PROFILES=$(sed -n 's/^COMPOSE_PROFILES=//p' "$ENV_FILE" | tail -n 1 | sed -e 's/^"//' -e 's/"$//' -e "s/^'//" -e "s/'$//" || true)
fi

has_profile() {
  case ",${ACTIVE_PROFILES}," in
    *",$1,"*) return 0 ;;
    *) return 1 ;;
  esac
}

AGE_KEY_FILE="${DATA_DIR}/.age-identity"
LEGACY_AGE_KEY="${DATA_DIR}/backups/.age-identity"
[ ! -L "$AGE_KEY_FILE" ] || { echo "Refusing symlinked age identity: ${AGE_KEY_FILE}" >&2; exit 1; }
[ ! -L "$LEGACY_AGE_KEY" ] || { echo "Refusing symlinked legacy age identity: ${LEGACY_AGE_KEY}" >&2; exit 1; }
if [ -f "$LEGACY_AGE_KEY" ] && [ ! -f "$AGE_KEY_FILE" ]; then
  umask 077
  mv "$LEGACY_AGE_KEY" "$AGE_KEY_FILE"
  chmod 600 "$AGE_KEY_FILE"
  chown_if_user "$AGE_KEY_FILE"
fi

if has_profile backup-cli && [ -f "$ENV_FILE" ]; then
  BACKUP_AGE_RECIPIENT=$(sed -n 's/^BACKUP_AGE_RECIPIENT=//p' "$ENV_FILE" | tail -n 1 | sed -e 's/^"//' -e 's/"$//' -e "s/^'//" -e "s/'$//" || true)
  if [ -z "$BACKUP_AGE_RECIPIENT" ]; then
    if ! command -v age-keygen >/dev/null 2>&1 && command -v apt-get >/dev/null 2>&1; then
      apt-get -o DPkg::Lock::Timeout=120 update -y >/dev/null 2>&1 || true
      apt-get -o DPkg::Lock::Timeout=120 install -y age >/dev/null 2>&1 || true
    fi
    umask 077
    [ -f "$AGE_KEY_FILE" ] || age-keygen -o "$AGE_KEY_FILE" >/dev/null 2>&1
    chmod 600 "$AGE_KEY_FILE"
    chown_if_user "$AGE_KEY_FILE"
    BACKUP_AGE_RECIPIENT=$(age-keygen -y "$AGE_KEY_FILE")
    python3 - "$ENV_FILE" "BACKUP_AGE_RECIPIENT" "$BACKUP_AGE_RECIPIENT" <<'PY'
import os, pathlib, sys, tempfile
p = pathlib.Path(sys.argv[1])
if p.is_symlink() or p.parent.is_symlink():
    raise SystemExit(f"Refusing symlinked env file: {p}")
key, val = sys.argv[2], sys.argv[3]
lines = p.read_text(encoding="utf-8").splitlines()
out, replaced = [], False
for line in lines:
    if line.startswith(key + "="):
        out.append(f"{key}={val}")
        replaced = True
    else:
        out.append(line)
if not replaced:
    out.append(f"{key}={val}")
fd, tmp = tempfile.mkstemp(prefix=f".{p.name}.", dir=str(p.parent))
try:
    os.fchmod(fd, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write("\n".join(out) + "\n")
    pathlib.Path(tmp).replace(p)
except Exception:
    pathlib.Path(tmp).unlink(missing_ok=True)
    raise
PY
    chown_if_user "$ENV_FILE"
  fi
fi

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

# Nightly encrypted CLI backup timer
if has_profile backup-cli; then
  cat > /etc/systemd/system/data-backup.service <<EOF
[Unit]
Description=Encrypted offsite backup for serverup stack
OnFailure=data-backup-failure.service
Requires=docker.service
After=docker.service

[Service]
Type=oneshot
EnvironmentFile=-/etc/serverup/server.conf
WorkingDirectory=${ROOT_DIR}
ExecStart=${ROOT_DIR}/stack/backup/run-backup.sh
TimeoutStartSec=6h
EOF

  cat > /etc/systemd/system/data-backup-failure.service <<EOF
[Unit]
Description=Report failed serverup backup

[Service]
Type=oneshot
EnvironmentFile=-/etc/serverup/server.conf
WorkingDirectory=${ROOT_DIR}
ExecStart=/usr/bin/env python3 ${ROOT_DIR}/stack/backup/backup-failure.py
EOF

  cat > /etc/systemd/system/data-backup.timer <<'EOF'
[Unit]
Description=Daily serverup backup

[Timer]
OnCalendar=*-*-* 03:00:00
Persistent=true
Unit=data-backup.service

[Install]
WantedBy=timers.target
EOF
fi

if command -v systemctl >/dev/null 2>&1 && [ -d /run/systemd/system ]; then
  systemctl daemon-reload
  systemctl enable --now server-hygiene.timer >/dev/null
  if has_profile backup-cli; then
    systemctl enable --now data-backup.timer >/dev/null
  else
    systemctl disable --now data-backup.timer >/dev/null 2>&1 || true
  fi
fi

echo "OK Docker, segmented networks, Caddy bootstrap, directories, and timers ready"
