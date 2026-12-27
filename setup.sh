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

# Ensure minimal Debian 12 / Ubuntu root images have curl, gpg, python3, openssl & sudo
# before running install_cli_tools and wizard.sh
ensure_bootstrap_prereqs() {
  local missing=()
  for bin in curl gpg python3 openssl sudo; do
    command -v "$bin" >/dev/null 2>&1 || missing+=("$bin")
  done
  if [ "${#missing[@]}" -gt 0 ] && command -v apt-get >/dev/null 2>&1; then
    echo "📦 Installing bootstrap prerequisites (${missing[*]})..."
    while fuser /var/lib/dpkg/lock-frontend >/dev/null 2>&1 || fuser /var/lib/apt/lists/lock >/dev/null 2>&1; do
      sleep 2
    done
    DEBIAN_FRONTEND=noninteractive apt-get update -y
    DEBIAN_FRONTEND=noninteractive apt-get install -y \
      sudo curl ca-certificates gnupg python3 openssl age
  fi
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

ensure_bootstrap_prereqs
install_cli_tools

# 1. Interactive (or preset) constructor wizard -> .env + secrets
bash "${SCRIPT_DIR}/bootstrap/wizard.sh" "$@"

# Verify domain was actually configured before touching OS/firewall
SERVER_DOMAIN=$(sed -n 's/^SERVER_DOMAIN=//p' .env | tail -n 1 | sed -e 's/^"//' -e 's/"$//' -e "s/^'//" -e "s/'$//" || true)
if [ -z "$SERVER_DOMAIN" ] || [ "$SERVER_DOMAIN" = "example.com" ]; then
  echo "❌ Укажите свой реальный SERVER_DOMAIN в .env и перезапустите sudo ./setup.sh" >&2
  exit 1
fi

# 2. OS security, zram + swap, Reaction (Rust IPS), UFW + DOCKER-USER
bash "${SCRIPT_DIR}/bootstrap/02-os-security.sh"

# 3. Docker Engine, log rotation, segmented networks & directories
bash "${SCRIPT_DIR}/bootstrap/03-docker.sh"

# 4. Reconcile age backup key (if backup-cli active) & systemd timers
bash "${SCRIPT_DIR}/scripts/sync-timers.sh"
ACTIVE_PROFILES=$(sed -n 's/^COMPOSE_PROFILES=//p' .env | tail -n 1 | sed -e 's/^"//' -e 's/"$//' -e "s/^'//" -e "s/'$//" || true)

# 5. Validate compose config and launch selected modules
echo ""
echo "🚀 Launching selected modules (${ACTIVE_PROFILES})..."
docker compose config -q
docker compose up -d --build --wait --wait-timeout 300

# 6. Configure HTTPS subdomain routes (+ Tinyauth Passkeys forward-auth)
bash "${SCRIPT_DIR}/scripts/sync-routes.sh" || echo "⚠️ SSL/route sync needs DNS A-records pointing to this VPS. Once DNS is ready, run: sudo just routes"

echo ""
echo "================================================================================"
echo "✅ Server v2 установлен и запущен!"
echo "================================================================================"
echo "🌐 Активные поддомены (убедитесь, что A-записи указывают на IP сервера):"
bash "${SCRIPT_DIR}/scripts/sync-routes.sh" --print-urls
echo ""
echo "👉 Следующие шаги:"
echo "   1. Создайте Passkey в https://auth.${SERVER_DOMAIN}, добавьте OIDC-клиент для Tinyauth"
echo "      (Callback: https://login.${SERVER_DOMAIN}/api/oauth/callback/pocketid),"
echo "      вставьте CLIENT_ID и CLIENT_SECRET в .env и выполните: sudo just up && sudo just routes"
echo "      (До этого момента админки db/backup/logs/monitor/updates безопасно закрыты статусом 503.)"
echo "   2. Для веб-почты Bulwark Lite внутри Stalwart выполните: sudo just mail-webmail"
if [[ ",${ACTIVE_PROFILES}," == *",backup-cli,"* ]] && [ -f "${SCRIPT_DIR}/.age-identity" ]; then
  echo "   ⚠️ ОБЯЗАТЕЛЬНО скопируйте приватный ключ бэкапов ${SCRIPT_DIR}/.age-identity себе на ПК!"
fi
echo "   3. Проверьте здоровье сервера: sudo just doctor"
echo "================================================================================"
