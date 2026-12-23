#!/usr/bin/env bash
set -euo pipefail

# ==============================================================================
# Server v2 — One-Command Modular VPS Bootstrap
# ==============================================================================
# Usage:
#   sudo ./setup.sh                     # Interactive constructor wizard + full setup
#   sudo ./setup.sh --preset default    # Non-interactive default Openship stack
#   sudo ./setup.sh --preset arcane-4gb # Ultra-light Caddy + Arcane stack
# ==============================================================================

if [ "$EUID" -ne 0 ]; then
  echo "❌ Запустите от root: sudo ./setup.sh" >&2
  exit 1
fi

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$SCRIPT_DIR"

[[ "$SCRIPT_DIR" != *[[:space:]]* ]] || {
  echo 'Install path must not contain whitespace (systemd units).' >&2
  exit 1
}

# Install lightweight `just` (Rust) & `gum` (Go) if missing for great CLI/TUI UX
install_cli_tools() {
  local arch
  arch=$(dpkg --print-architecture 2>/dev/null || uname -m)
  case "$arch" in
    amd64|x86_64) arch="x86_64" ;;
    arm64|aarch64) arch="aarch64" ;;
    *) return 0 ;;
  esac

  if ! command -v just >/dev/null 2>&1; then
    echo "⚡ Installing just (Rust task runner)..."
    curl -fsSL --connect-timeout 10 --max-time 45 https://just.systems/install.sh | bash -s -- --to /usr/local/bin >/dev/null 2>&1 || true
  fi

  if ! command -v gum >/dev/null 2>&1 && command -v apt-get >/dev/null 2>&1; then
    echo "🎨 Installing gum (TUI wizard)..."
    mkdir -p /etc/apt/keyrings
    if curl -fsSL --connect-timeout 10 --max-time 30 https://repo.charm.sh/apt/gpg.key | gpg --dearmor -o /etc/apt/keyrings/charm.gpg 2>/dev/null; then
      echo "deb [signed-by=/etc/apt/keyrings/charm.gpg] https://repo.charm.sh/apt/ * *" > /etc/apt/sources.list.d/charm.list
      DEBIAN_FRONTEND=noninteractive apt-get update -y >/dev/null 2>&1 || true
      DEBIAN_FRONTEND=noninteractive apt-get install -y gum >/dev/null 2>&1 || true
    fi
  fi
}

install_cli_tools

# 1. Interactive (or preset) constructor wizard -> .env + secrets
bash "${SCRIPT_DIR}/bootstrap/wizard.sh" "$@"

# Verify domain was actually configured before touching OS/firewall
SERVER_DOMAIN=$(sed -n 's/^SERVER_DOMAIN=//p' .env | tail -n 1 || true)
if [ -z "$SERVER_DOMAIN" ] || [ "$SERVER_DOMAIN" = "example.com" ]; then
  echo "❌ Укажите свой реальный SERVER_DOMAIN в .env и перезапустите sudo ./setup.sh" >&2
  exit 1
fi

# 2. OS security, zram + swap, Reaction (Rust IPS), UFW + DOCKER-USER
bash "${SCRIPT_DIR}/bootstrap/02-os-security.sh"

# 3. Docker Engine, log rotation, segmented networks & directories
bash "${SCRIPT_DIR}/bootstrap/03-docker.sh"

# 4. Generate local age key if backup-cli profile is active
ACTIVE_PROFILES=$(sed -n 's/^COMPOSE_PROFILES=//p' .env | tail -n 1 || true)
if [[ ",${ACTIVE_PROFILES}," == *",backup-cli,"* ]]; then
  BACKUP_AGE_RECIPIENT=$(sed -n 's/^BACKUP_AGE_RECIPIENT=//p' .env | tail -n 1 || true)
  if [ -z "$BACKUP_AGE_RECIPIENT" ]; then
    [ -f backups/.age-identity ] || age-keygen -o backups/.age-identity >/dev/null 2>&1
    chmod 600 backups/.age-identity
    BACKUP_AGE_RECIPIENT=$(age-keygen -y backups/.age-identity)
    sed -i "s/^BACKUP_AGE_RECIPIENT=.*/BACKUP_AGE_RECIPIENT=${BACKUP_AGE_RECIPIENT}/" .env
    echo "🔑 Created local age backup key: backups/.age-identity (save a copy outside this VPS!)"
  fi
fi

# 5. Validate compose config and launch selected modules
echo ""
echo "🚀 Launching selected modules (${ACTIVE_PROFILES})..."
docker compose config -q
docker compose up -d --build --wait --wait-timeout 300

# 6. Configure HTTPS subdomain routes (+ Tinyauth Passkeys forward-auth)
bash "${SCRIPT_DIR}/scripts/sync-routes.sh" || echo "⚠️ SSL/route sync needs DNS A-records pointing to this VPS. Once DNS is ready, run: sudo just routes"

# 7. Install systemd timers (nightly hygiene + backup-cli if active)
cat > /etc/systemd/system/server-hygiene.service <<EOF
[Unit]
Description=Rollback-safe Docker image and BuildKit cache hygiene
Requires=docker.service
After=docker.service

[Service]
Type=oneshot
WorkingDirectory=${SCRIPT_DIR}
ExecStart=${SCRIPT_DIR}/scripts/docker-hygiene.sh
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

if [[ ",${ACTIVE_PROFILES}," == *",backup-cli,"* ]]; then
  cat > /etc/systemd/system/data-backup.service <<EOF
[Unit]
Description=Encrypted offsite backup for Server stack
OnFailure=data-backup-failure.service
Requires=docker.service
After=docker.service

[Service]
Type=oneshot
WorkingDirectory=${SCRIPT_DIR}
ExecStart=${SCRIPT_DIR}/scripts/run-backup.sh
TimeoutStartSec=6h
EOF
  cat > /etc/systemd/system/data-backup-failure.service <<EOF
[Unit]
Description=Report failed Server stack backup

[Service]
Type=oneshot
WorkingDirectory=${SCRIPT_DIR}
ExecStart=${SCRIPT_DIR}/scripts/backup-failure.py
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
  chmod +x "${SCRIPT_DIR}/scripts/run-backup.sh" "${SCRIPT_DIR}/scripts/backup-failure.py"
fi

chmod +x "${SCRIPT_DIR}/scripts/"*.sh "${SCRIPT_DIR}/bootstrap/"*.sh
systemctl daemon-reload
systemctl enable --now server-hygiene.timer
if [[ ",${ACTIVE_PROFILES}," == *",backup-cli,"* ]]; then
  systemctl enable --now data-backup.timer
fi

echo ""
echo "================================================================================"
echo "✅ Server v2 установлен и запущен!"
echo "================================================================================"
echo "🌐 Активные поддомены (убедитесь, что A-записи указывают на IP сервера):"
bash "${SCRIPT_DIR}/scripts/sync-routes.sh" --print-urls
echo ""
echo "👉 Следующие 2 шага:"
echo "   1. Создайте Passkey в https://auth.${SERVER_DOMAIN}, добавьте OIDC-клиент для Tinyauth"
echo "      (Callback: https://login.${SERVER_DOMAIN}/api/oauth/callback/pocketid),"
echo "      вставьте CLIENT_ID и CLIENT_SECRET в .env и выполните: sudo just up && sudo just routes"
echo "   2. Для веб-почты Bulwark Lite внутри Stalwart выполните: sudo just mail-webmail"
echo "   3. Проверьте здоровье сервера: sudo just doctor"
echo "================================================================================"
