#!/usr/bin/env bash
set -euo pipefail

# ==============================================================================
# serverup — Official Docker CE, Segmented Networks, Directories & Systemd Timers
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

if ! command -v docker >/dev/null 2>&1; then
  # shellcheck source=/dev/null
  . /etc/os-release
  install -m 0755 -d /etc/apt/keyrings
  curl -fsSL --proto '=https' --tlsv1.2 "https://download.docker.com/linux/${ID}/gpg" -o /etc/apt/keyrings/docker.asc
  chmod a+r /etc/apt/keyrings/docker.asc
  cat > /etc/apt/sources.list.d/docker.sources <<EOF
Types: deb
URIs: https://download.docker.com/linux/${ID}
Suites: ${VERSION_CODENAME}
Components: stable
Architectures: $(dpkg --print-architecture)
Signed-By: /etc/apt/keyrings/docker.asc
EOF
  export DEBIAN_FRONTEND=noninteractive
  apt-get update -y >/dev/null
  apt-get install -y docker-ce docker-ce-cli containerd.io docker-buildx-plugin docker-compose-plugin >/dev/null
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

DATA_DIR="${SERVERUP_DATA_DIR:-$(python3 "${ROOT_DIR}/cli/state.py" --resolve-data-dir "$ROOT_DIR" 2>/dev/null || printf '%s' "$ROOT_DIR")}"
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

for _dp in "${DATA_DIR}" "${DATA_DIR}/backups" "${DATA_DIR}/credentials" "${DATA_DIR}/credentials/backup-ssh" "${DATA_DIR}/reports" "${DATA_DIR}/files" "${DATA_DIR}/projects"; do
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
  /var/lib/openship/edge/sites-enabled \
  /var/lib/openship/edge/acme \
  /etc/letsencrypt/renewal-hooks/deploy \
  /opt/openship/static

chmod 700 "${DATA_DIR}" "${DATA_DIR}/backups" "${DATA_DIR}/credentials" "${DATA_DIR}/credentials/backup-ssh" "${DATA_DIR}/reports"
chown_if_user "${DATA_DIR}" "${DATA_DIR}/backups" "${DATA_DIR}/credentials" "${DATA_DIR}/credentials/backup-ssh" "${DATA_DIR}/reports" "${DATA_DIR}/files" "${DATA_DIR}/projects"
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
      DEBIAN_FRONTEND=noninteractive apt-get update -y >/dev/null 2>&1 || true
      DEBIAN_FRONTEND=noninteractive apt-get install -y age >/dev/null 2>&1 || true
    fi
    umask 077
    [ -f "$AGE_KEY_FILE" ] || age-keygen -o "$AGE_KEY_FILE" >/dev/null 2>&1
    chmod 600 "$AGE_KEY_FILE"
    chown_if_user "$AGE_KEY_FILE"
    BACKUP_AGE_RECIPIENT=$(age-keygen -y "$AGE_KEY_FILE")
    python3 - "$ENV_FILE" "BACKUP_AGE_RECIPIENT" "$BACKUP_AGE_RECIPIENT" <<'PY'
import pathlib, sys
p = pathlib.Path(sys.argv[1])
key, val = sys.argv[2], sys.argv[3]
lines = p.read_text().splitlines()
out, replaced = [], False
for line in lines:
    if line.startswith(key + "="):
        out.append(f"{key}={val}")
        replaced = True
    else:
        out.append(line)
if not replaced:
    out.append(f"{key}={val}")
p.write_text("\n".join(out) + "\n")
PY
    chmod 600 "$ENV_FILE"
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

echo "OK Docker, segmented networks, directories, and timers ready"
