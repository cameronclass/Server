#!/usr/bin/env bash
set -euo pipefail

# ==============================================================================
# Register Bulwark Lite natively inside Stalwart v1.3.2 at /webmail/
# (0 MB extra Node.js RAM, same-origin — zero CORS configuration needed!)
# ==============================================================================

if [ "$EUID" -ne 0 ]; then
  echo "Run with sudo: sudo $0" >&2
  exit 1
fi

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT_DIR"

BULWARK_VERSION=$(sed -n 's/^BULWARK_LITE_VERSION=//p' .env 2>/dev/null | tail -n 1 || true)
BULWARK_VERSION=${BULWARK_VERSION:-1.25.0}
SERVER_DOMAIN=$(sed -n 's/^SERVER_DOMAIN=//p' .env 2>/dev/null | tail -n 1 || true)
SUB_MAIL=$(sed -n 's/^SUBDOMAIN_MAIL=//p' .env 2>/dev/null | tail -n 1 || true)
SUB_MAIL=${SUB_MAIL:-mail}

if ! docker ps --format '{{.Names}}' | grep -qx 'data-stalwart'; then
  echo "❌ Stalwart container (data-stalwart) is not running." >&2
  exit 1
fi

read -r -p "Stalwart admin username [admin]: " STALWART_USER
STALWART_USER=${STALWART_USER:-admin}
read -r -s -p "Stalwart admin password: " STALWART_PASS
echo ""
[[ -n "$STALWART_PASS" ]] || { echo "Password is required." >&2; exit 1; }

RESOURCE_URL="https://github.com/bulwarkmail/webmail/releases/download/${BULWARK_VERSION}/bulwark-lite-stalwart.zip"

echo "📦 Registering Bulwark Lite ${BULWARK_VERSION} inside Stalwart at /webmail/..."
docker exec -e STALWART_CLI_USER="$STALWART_USER" -e STALWART_CLI_PASS="$STALWART_PASS" data-stalwart sh -ec '
  stalwart-cli -u http://127.0.0.1:8080 -c "${STALWART_CLI_USER}:${STALWART_CLI_PASS}" \
    create Application \
    --field description="Bulwark Webmail" \
    --field resourceUrl="$1" \
    --field "urlPrefix={\"/webmail\":true}"
  stalwart-cli -u http://127.0.0.1:8080 -c "${STALWART_CLI_USER}:${STALWART_CLI_PASS}" \
    create Action/UpdateApps
' sh "$RESOURCE_URL"

echo "✅ Bulwark Lite registered! Open: https://${SUB_MAIL}.${SERVER_DOMAIN:-yourdomain.com}/webmail/"
echo "ℹ️ Ensure an OAuth public client 'bulwark-webmail' exists in Stalwart with redirect URI:"
echo "   https://${SUB_MAIL}.${SERVER_DOMAIN:-yourdomain.com}/webmail/"
