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

BULWARK_VERSION=$(sed -n 's/^BULWARK_LITE_VERSION=//p' .env 2>/dev/null | tail -n 1 | sed -e 's/^"//' -e 's/"$//' -e "s/^'//" -e "s/'$//" || true)
BULWARK_VERSION=${BULWARK_VERSION:-1.25.0}
SERVER_DOMAIN=$(sed -n 's/^SERVER_DOMAIN=//p' .env 2>/dev/null | tail -n 1 | sed -e 's/^"//' -e 's/"$//' -e "s/^'//" -e "s/'$//" || true)
SUB_MAIL=$(sed -n 's/^SUBDOMAIN_MAIL=//p' .env 2>/dev/null | tail -n 1 | sed -e 's/^"//' -e 's/"$//' -e "s/^'//" -e "s/'$//" || true)
SUB_MAIL=${SUB_MAIL:-mail}

if ! docker ps --format '{{.Names}}' | grep -qx 'data-stalwart'; then
  echo "❌ Stalwart container (data-stalwart) is not running." >&2
  exit 1
fi

STALWART_USER="${STALWART_ADMIN_USER:-}"
STALWART_PASS="${STALWART_ADMIN_PASSWORD:-}"
if [ -z "$STALWART_USER" ]; then
  read -r -p "Stalwart admin username [admin]: " STALWART_USER
  STALWART_USER=${STALWART_USER:-admin}
fi
if [ -z "$STALWART_PASS" ]; then
  read -r -s -p "Stalwart admin password: " STALWART_PASS
  echo ""
fi
[[ -n "$STALWART_PASS" ]] || { echo "Password is required." >&2; exit 1; }

RESOURCE_URL="https://github.com/bulwarkmail/webmail/releases/download/${BULWARK_VERSION}/bulwark-lite-stalwart.zip"
WEBMAIL_URI="https://${SUB_MAIL}.${SERVER_DOMAIN:-example.com}/webmail/"

PLAN_JSON=$(python3 - "$RESOURCE_URL" "$WEBMAIL_URI" <<'PY'
import json, sys
resource_url, redirect_uri = sys.argv[1], sys.argv[2]
ops = [
    {
        "@type": "upsert",
        "object": "OAuthClient",
        "matchOn": ["clientId"],
        "value": {
            "bulwark": {
                "clientId": "bulwark-webmail",
                "description": "Bulwark Lite Webmail",
                "redirectUris": {redirect_uri: True},
                "postLogoutRedirectUris": {redirect_uri: True},
            }
        },
    },
    {
        "@type": "upsert",
        "object": "Application",
        "matchOn": ["description"],
        "value": {
            "webmail": {
                "enable": True,
                "description": "Bulwark Webmail",
                "resourceUrl": resource_url,
                "urlPrefix": {"/webmail": True},
                "oauthClientId": "bulwark-webmail",
            }
        },
    },
    {
        "@type": "create",
        "object": "Action",
        "value": {
            "reload_apps": {
                "action": "updateApps",
            }
        },
    },
]
print("\n".join(json.dumps(op) for op in ops))
PY
)

echo "📦 Registering Bulwark Lite ${BULWARK_VERSION} inside Stalwart at /webmail/..."
printf '%s\n' "$PLAN_JSON" | docker exec -i \
  -e HOME=/tmp \
  -e STALWART_URL="http://127.0.0.1:8080" \
  -e STALWART_AUTH="basic" \
  -e STALWART_USER="$STALWART_USER" \
  -e STALWART_PASSWORD="$STALWART_PASS" \
  data-stalwart stalwart-cli apply --stdin --quiet

echo "✅ Bulwark Lite & OAuth client 'bulwark-webmail' registered! Open: ${WEBMAIL_URI}"
