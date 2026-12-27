#!/usr/bin/env bash
set -euo pipefail

# ==============================================================================
# Server v2 — Systemd Timers & Encrypted Backup Key Reconciler
# ==============================================================================
# Idempotently called by `setup.sh`, `just modules`, and `just up` so toggling
# `backup-cli` on or off at any time manages the age key and systemd timers.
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

ENV_FILE="${ROOT_DIR}/.env"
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

set_env_var() {
  local key="$1" value="$2"
  [ -f "$ENV_FILE" ] || return 0
  python3 - "$ENV_FILE" "$key" "$value" <<'PY'
import pathlib, sys
p = pathlib.Path(sys.argv[1])
key, val = sys.argv[2], sys.argv[3]
lines = p.read_text().splitlines()
out = []
replaced = False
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
}

# 1. Keep private age decryption key OUTSIDE ./backups so backup containers
#    mounting ./backups RW never expose or upload the private key alongside ciphertexts.
AGE_KEY_FILE="${ROOT_DIR}/.age-identity"
LEGACY_AGE_KEY="${ROOT_DIR}/backups/.age-identity"
if [ -f "$LEGACY_AGE_KEY" ] && [ ! -f "$AGE_KEY_FILE" ]; then
  umask 077
  mv "$LEGACY_AGE_KEY" "$AGE_KEY_FILE"
  chmod 600 "$AGE_KEY_FILE"
  echo "🔐 Moved private age key from backups/.age-identity to ${AGE_KEY_FILE} (isolated from container mounts)."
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
    BACKUP_AGE_RECIPIENT=$(age-keygen -y "$AGE_KEY_FILE")
    set_env_var BACKUP_AGE_RECIPIENT "$BACKUP_AGE_RECIPIENT"
    echo "🔑 Created local age backup key: ${AGE_KEY_FILE} (copy this file outside the VPS!)"
  fi
fi

# 2. Weekly rollback-safe Docker hygiene timer
cat > /etc/systemd/system/server-hygiene.service <<EOF
[Unit]
Description=Rollback-safe Docker image and BuildKit cache hygiene
Requires=docker.service
After=docker.service

[Service]
Type=oneshot
WorkingDirectory=${ROOT_DIR}
ExecStart=${ROOT_DIR}/scripts/docker-hygiene.sh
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

# 3. Nightly encrypted CLI backup timer (reconciled on enable AND disable)
if has_profile backup-cli; then
  cat > /etc/systemd/system/data-backup.service <<EOF
[Unit]
Description=Encrypted offsite backup for Server stack
OnFailure=data-backup-failure.service
Requires=docker.service
After=docker.service

[Service]
Type=oneshot
WorkingDirectory=${ROOT_DIR}
ExecStart=${ROOT_DIR}/scripts/run-backup.sh
TimeoutStartSec=6h
EOF

  cat > /etc/systemd/system/data-backup-failure.service <<EOF
[Unit]
Description=Report failed Server stack backup

[Service]
Type=oneshot
WorkingDirectory=${ROOT_DIR}
ExecStart=${ROOT_DIR}/scripts/backup-failure.py
EOF

  cat > /etc/systemd/system/data-backup.timer <<'EOF'
[Unit]
Description=Daily Server stack backup

[Timer]
OnCalendar=*-*-* 03:00:00
Persistent=true
Unit=data-backup.service

[Install]
WantedBy=timers.target
EOF
  chmod +x "${ROOT_DIR}/scripts/run-backup.sh" "${ROOT_DIR}/scripts/backup-failure.py"
fi

chmod +x "${ROOT_DIR}/scripts/"*.sh "${ROOT_DIR}/bootstrap/"*.sh

if command -v systemctl >/dev/null 2>&1 && [ -d /run/systemd/system ]; then
  systemctl daemon-reload
  systemctl enable --now server-hygiene.timer
  if has_profile backup-cli; then
    systemctl enable --now data-backup.timer
  else
    systemctl disable --now data-backup.timer >/dev/null 2>&1 || true
  fi
fi
