#!/usr/bin/env bash
set -euo pipefail

# ==============================================================================
# Server v2 — Subdomain Route & Tinyauth Passkey Protection Synchronizer
# ==============================================================================
# - In `openship` mode: manages /var/lib/openship/edge/sites-enabled/zz-infra-*.conf
#   with Let's Encrypt webroot TLS + native Tinyauth `auth_request` for admin UIs.
# - In `caddy` mode: updates modules/proxy-caddy/Caddyfile.base (`admin_auth`)
#   and reloads Caddy (which auto-discovers all subdomains via Docker labels).
# ==============================================================================

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT_DIR"

PRINT_URLS=0
DRY_RUN=0
SKIP_TLS=0
while [ "$#" -gt 0 ]; do
  case "$1" in
    --print-urls) PRINT_URLS=1 ;;
    --dry-run)    DRY_RUN=1 ;;
    --skip-tls)   SKIP_TLS=1 ;;
    *) echo "Unknown flag: $1" >&2; exit 1 ;;
  esac
  shift
done

ENV_FILE="${SERVER_ENV_FILE:-${ROOT_DIR}/.env}"
if [ ! -f "$ENV_FILE" ]; then
  ENV_FILE="${ROOT_DIR}/.env.example"
fi

get_var() {
  local val
  val=$(sed -n "s/^${1}=//p" "$ENV_FILE" 2>/dev/null | tail -n 1 | sed -e 's/^"//' -e 's/"$//' -e "s/^'//" -e "s/'$//" || true)
  printf '%s' "${val:-${2:-}}"
}

SERVER_DOMAIN=$(get_var SERVER_DOMAIN example.com)
ACME_EMAIL=$(get_var ACME_EMAIL "admin@${SERVER_DOMAIN}")
ACTIVE_PROFILES=$(get_var COMPOSE_PROFILES "")

SUB_SERVER=$(get_var SUBDOMAIN_SERVER server)
SUB_AUTH=$(get_var SUBDOMAIN_AUTH auth)
SUB_LOGIN=$(get_var SUBDOMAIN_LOGIN login)
SUB_DB=$(get_var SUBDOMAIN_DB db)
SUB_BACKUP=$(get_var SUBDOMAIN_BACKUP backup)
SUB_FILES_BACKUP=$(get_var SUBDOMAIN_FILES_BACKUP files-backup)
SUB_S3=$(get_var SUBDOMAIN_S3 s3)
SUB_S3_CONSOLE=$(get_var SUBDOMAIN_S3_CONSOLE s3-console)
SUB_FILES=$(get_var SUBDOMAIN_FILES files)
SUB_MONITOR=$(get_var SUBDOMAIN_MONITOR monitor)
SUB_LOGS=$(get_var SUBDOMAIN_LOGS logs)
SUB_UPDATES=$(get_var SUBDOMAIN_UPDATES updates)
SUB_MAIL=$(get_var SUBDOMAIN_MAIL mail)
SUB_VPN=$(get_var SUBDOMAIN_VPN vpn)

TINYAUTH_PORT=$(get_var TINYAUTH_PORT 3010)
TINYAUTH_CLIENT_ID=$(get_var TINYAUTH_POCKETID_CLIENT_ID "")
TINYAUTH_USERS=$(get_var TINYAUTH_USERS "")
DISABLED_SUBS=$(get_var DISABLE_PUBLIC_SUBDOMAINS "")

has_profile() {
  case ",${ACTIVE_PROFILES}," in
    *",$1,"*) return 0 ;;
    *) return 1 ;;
  esac
}

is_route_disabled() {
  case ",${DISABLED_SUBS}," in
    *",$1,"*) return 0 ;;
    *) return 1 ;;
  esac
}

# Route tuple: "id|fqdn|host_port|caddy_upstream|protect|large_upload|unbuffered|label"
add_route() {
  local id="$1"
  if ! is_route_disabled "$id"; then
    ROUTES+=("$1|$2|$3|$4|$5|$6|$7|$8")
  fi
}

ROUTES=()
if has_profile openship; then
  add_route "server" "${SUB_SERVER}.${SERVER_DOMAIN}" "$(get_var OPENSHIP_DASHBOARD_PORT 3001)" "openship-dashboard:3001" 0 1 1 "Openship PaaS"
elif has_profile arcane; then
  add_route "server" "${SUB_SERVER}.${SERVER_DOMAIN}" "$(get_var ARCANE_PORT 3552)" "arcane:3552" 0 1 1 "Arcane Docker UI"
elif has_profile komodo; then
  add_route "server" "${SUB_SERVER}.${SERVER_DOMAIN}" "$(get_var KOMODO_PORT 9120)" "komodo-core:9120" 0 1 1 "Komodo Rust GitOps"
fi

if has_profile sso; then
  add_route "auth" "${SUB_AUTH}.${SERVER_DOMAIN}" "$(get_var POCKET_ID_PORT 1411)" "pocket-id:1411" 0 0 0 "Pocket ID (Passkeys)"
  add_route "login" "${SUB_LOGIN}.${SERVER_DOMAIN}" "${TINYAUTH_PORT}" "tinyauth:3000" 0 0 0 "Tinyauth Login Gate"
fi
if has_profile whodb; then
  add_route "db" "${SUB_DB}.${SERVER_DOMAIN}" "$(get_var WHODB_PORT 8080)" "whodb:8080" 1 0 0 "WhoDB (PG18 + Valkey)"
fi
if has_profile databasus; then
  add_route "backup" "${SUB_BACKUP}.${SERVER_DOMAIN}" "$(get_var DATABASUS_PORT 4005)" "databasus:4005" 1 1 1 "Databasus DB Backups"
fi
if has_profile backrest; then
  add_route "files-backup" "${SUB_FILES_BACKUP}.${SERVER_DOMAIN}" "$(get_var BACKREST_PORT 9898)" "backrest:9898" 1 1 1 "Backrest Volume Backups"
elif has_profile zerobyte; then
  add_route "files-backup" "${SUB_FILES_BACKUP}.${SERVER_DOMAIN}" "$(get_var ZEROBYTE_PORT 4096)" "zerobyte:4096" 1 1 1 "Zerobyte Backups"
fi
if has_profile rustfs; then
  add_route "s3" "${SUB_S3}.${SERVER_DOMAIN}" "$(get_var RUSTFS_S3_PORT 9000)" "rustfs:9000" 0 1 1 "RustFS S3 API"
  add_route "s3-console" "${SUB_S3_CONSOLE}.${SERVER_DOMAIN}" "$(get_var RUSTFS_CONSOLE_PORT 9001)" "rustfs:9001" 1 1 1 "RustFS Web Console"
elif has_profile garage; then
  add_route "s3" "${SUB_S3}.${SERVER_DOMAIN}" "$(get_var GARAGE_S3_PORT 3900)" "garage:3900" 0 1 1 "Garage S3 API"
  add_route "s3-console" "${SUB_S3_CONSOLE}.${SERVER_DOMAIN}" "$(get_var GARAGE_UI_PORT 3908)" "garage-ui:8080" 1 1 1 "Garage Web UI"
fi
if has_profile filebrowser; then
  add_route "files" "${SUB_FILES}.${SERVER_DOMAIN}" "$(get_var FILEBROWSER_PORT 8085)" "filebrowser:80" 1 1 1 "FileBrowser Quantum"
fi
if has_profile monitoring; then
  add_route "monitor" "${SUB_MONITOR}.${SERVER_DOMAIN}" "$(get_var BESZEL_PORT 8090)" "beszel:8090" 1 0 1 "Beszel Metrics"
  add_route "logs" "${SUB_LOGS}.${SERVER_DOMAIN}" "$(get_var DOZZLE_PORT 8082)" "dozzle:8080" 1 0 1 "Dozzle Live Logs"
  add_route "updates" "${SUB_UPDATES}.${SERVER_DOMAIN}" "$(get_var CUP_PORT 8000)" "cup:8000" 1 0 1 "Cup Container Updates"
fi
if has_profile mail; then
  add_route "mail" "${SUB_MAIL}.${SERVER_DOMAIN}" "$(get_var MAIL_HTTP_PORT 8088)" "stalwart:8080" 0 1 1 "Stalwart Mail + Bulwark Lite (/webmail/)"
fi
if has_profile wg-easy; then
  add_route "vpn" "${SUB_VPN}.${SERVER_DOMAIN}" "$(get_var WG_EASY_PORT 51821)" "wg-easy:51821" 1 0 1 "WireGuard VPN (wg-easy)"
fi

SSO_READY=0
if has_profile sso && { [ -n "$TINYAUTH_CLIENT_ID" ] || [ -n "$TINYAUTH_USERS" ]; }; then
  SSO_READY=1
fi

if [ "$PRINT_URLS" -eq 1 ]; then
  for entry in "${ROUTES[@]}"; do
    IFS='|' read -r _ fqdn _ _ protect _ _ label <<< "$entry"
    badge=""
    if [ "$protect" -eq 1 ]; then
      if [ "$SSO_READY" -eq 1 ]; then
        badge=" [Passkey SSO]"
      else
        badge=" [LOCKED 503 — awaiting Pocket ID setup]"
      fi
    fi
    printf '  • %-40s -> https://%s%s\n' "$label" "$fqdn" "$badge"
  done
  exit 0
fi

# Mode A: Caddy Reverse Proxy (writes gitignored caddy.d/zz-infra.caddy + restarts caddy-docker-proxy)
if has_profile caddy; then
  CADDY_DIR="${CADDY_RUNTIME_DIR:-${ROOT_DIR}/modules/proxy-caddy/caddy.d}"
  CADDY_RUNTIME="${CADDY_DIR}/zz-infra.caddy"
  if [ "$SSO_READY" -eq 1 ]; then
    CONTENT=$(cat <<'EOF'
# Managed by Server v2 (scripts/sync-routes.sh)
(admin_auth) {
	forward_auth tinyauth:3000 {
		uri /api/auth/caddy
		copy_headers Remote-User Remote-Name Remote-Email Remote-Groups
	}
}
EOF
)
  else
    CONTENT=$(cat <<'EOF'
# Managed by Server v2 (scripts/sync-routes.sh) — fail-closed until Passkey SSO is configured
(admin_auth) {
	respond "Passkey SSO setup required. Complete Pocket ID + Tinyauth setup (GUIDE.md Step 4) and run: sudo just routes" 503
}
EOF
)
  fi

  for entry in "${ROUTES[@]}"; do
    IFS='|' read -r id fqdn _ caddy_upstream protect _ _ _ <<< "$entry"
    if [ "$protect" -eq 1 ]; then
      CONTENT="${CONTENT}"$'\n\n'"${fqdn} {"$'\n\t'"import admin_auth"$'\n\t'"reverse_proxy ${caddy_upstream}"$'\n'"}"
    else
      CONTENT="${CONTENT}"$'\n\n'"${fqdn} {"$'\n\t'"reverse_proxy ${caddy_upstream}"$'\n'"}"
    fi
  done

  if [ "$DRY_RUN" -eq 1 ]; then
    echo "[dry-run] Would write ${CADDY_RUNTIME} (SSO_READY=${SSO_READY}, routes=${#ROUTES[@]})"
    for entry in "${ROUTES[@]}"; do
      IFS='|' read -r id fqdn _ caddy_upstream protect _ _ _ <<< "$entry"
      echo "[dry-run] Caddy route ${id}: https://${fqdn} -> ${caddy_upstream} (auth=${protect}/${SSO_READY})"
    done
    exit 0
  fi

  mkdir -p "$CADDY_DIR"
  printf '%s\n' "$CONTENT" > "$CADDY_RUNTIME"
  if docker ps --format '{{.Names}}' | grep -qx 'server-caddy'; then
    # Restart caddy-docker-proxy so it merges Caddyfile.base + caddy.d/*.caddy + user app Docker labels
    docker restart server-caddy >/dev/null
  fi
  echo "✅ Caddy routes synced (Passkey SSO active: ${SSO_READY})."
  if [ "$SSO_READY" -eq 0 ]; then
    echo "🔒 Protected admin subdomains return HTTP 503 until Pocket ID + Tinyauth OIDC is configured."
  fi
  exit 0
fi

# Mode B: Openship OpenResty Edge
if ! has_profile openship; then
  echo "ℹ️ Neither openship nor caddy profile is active; skipping edge route sync."
  exit 0
fi

if [ "$DRY_RUN" -eq 0 ] && [ "$EUID" -ne 0 ]; then
  echo "Run with sudo to write /var/lib/openship/edge/sites-enabled and issue TLS certs." >&2
  exit 1
fi

SITES_DIR="${OPENSHIP_SITES_DIR:-/var/lib/openship/edge/sites-enabled}"
ACME_DIR="${OPENSHIP_ACME_DIR:-/var/lib/openship/edge/acme}"
LE_LIVE="${OPENSHIP_LE_LIVE:-/etc/letsencrypt/live}"
RENEW_HOOK="${OPENSHIP_RENEW_HOOK:-/etc/letsencrypt/renewal-hooks/deploy/server-v2-openship-edge.sh}"

if [ "$DRY_RUN" -eq 0 ]; then
  mkdir -p "$SITES_DIR" "$ACME_DIR"
  # Remove stale managed vhosts FIRST so openresty -t never fails on retired certs
  rm -f "$SITES_DIR"/00-infra-ws.conf "$SITES_DIR"/zz-infra-*.conf

  # Persistent Certbot deploy hook so 60-day automatic renewals always reload openship-edge
  if [ -d "$(dirname "$RENEW_HOOK")" ]; then
    cat > "$RENEW_HOOK" <<'HOOK'
#!/usr/bin/env bash
set -euo pipefail
if command -v docker >/dev/null 2>&1 && docker ps --format '{{.Names}}' | grep -qx 'openship-edge'; then
  docker exec openship-edge openresty -t >/dev/null
  docker exec openship-edge openresty -s reload >/dev/null
fi
HOOK
    chmod 755 "$RENEW_HOOK"
  fi
fi

# Build list of all managed hostnames for port 80 ACME + HTTPS redirect
ALL_HOSTS=()
for entry in "${ROUTES[@]}"; do
  IFS='|' read -r _ fqdn _ _ _ _ _ _ <<< "$entry"
  ALL_HOSTS+=("$fqdn")
done

if [ "${#ALL_HOSTS[@]}" -eq 0 ]; then
  if [ "$DRY_RUN" -eq 0 ] && command -v docker >/dev/null 2>&1 && docker ps --format '{{.Names}}' | grep -qx 'openship-edge'; then
    docker exec openship-edge openresty -t >/dev/null && docker exec openship-edge openresty -s reload >/dev/null
  fi
  echo "ℹ️ No active public routes to sync (stale managed vhosts removed)."
  exit 0
fi

WS_MAP_CONF="${SITES_DIR}/00-infra-ws.conf"
ACME_CONF="${SITES_DIR}/zz-infra-acme.conf"
if [ "$DRY_RUN" -eq 1 ]; then
  echo "[dry-run] Would write ${ACME_CONF} for: ${ALL_HOSTS[*]}"
else
  cat > "$WS_MAP_CONF" <<'EOF'
# Managed by Server v2 (scripts/sync-routes.sh)
map $http_upgrade $server_v2_connection_upgrade {
    default upgrade;
    ''      '';
}
EOF
  cat > "$ACME_CONF" <<EOF
# Managed by Server v2 (scripts/sync-routes.sh)
server {
    listen 80;
    listen [::]:80;
    server_name ${ALL_HOSTS[*]};

    location ^~ /.well-known/acme-challenge/ {
        root /var/www/acme;
        default_type "text/plain";
        try_files \$uri =404;
    }

    location / {
        return 301 https://\$host\$request_uri;
    }
}
EOF
  if command -v docker >/dev/null 2>&1 && docker ps --format '{{.Names}}' | grep -qx 'openship-edge'; then
    docker exec openship-edge openresty -t >/dev/null && docker exec openship-edge openresty -s reload >/dev/null
  fi
fi

TLS_FAILURES=0
for entry in "${ROUTES[@]}"; do
  IFS='|' read -r id fqdn port _ protect large_upload unbuffered _ <<< "$entry"
  cert_dir="${LE_LIVE}/${fqdn}"

  if [ "$DRY_RUN" -eq 0 ] && [ "$SKIP_TLS" -eq 0 ] && [ ! -f "${cert_dir}/fullchain.pem" ]; then
    if ! command -v docker >/dev/null 2>&1 || ! docker ps --format '{{.Names}}' | grep -qx 'openship-edge'; then
      echo "⚠️ openship-edge is not running; cannot complete HTTP-01 challenge for ${fqdn}." >&2
      TLS_FAILURES=$((TLS_FAILURES + 1))
      continue
    fi
    echo "🔐 Issuing Let's Encrypt certificate for ${fqdn}..."
    if ! certbot certonly --webroot -w "$ACME_DIR" \
      --non-interactive --agree-tos --email "$ACME_EMAIL" \
      -d "$fqdn"; then
      echo "⚠️ Failed to issue TLS cert for ${fqdn} (check DNS A-record)." >&2
      TLS_FAILURES=$((TLS_FAILURES + 1))
      continue
    fi
  fi

  conf_file="${SITES_DIR}/zz-infra-${id}.conf"
  if [ "$DRY_RUN" -eq 1 ]; then
    echo "[dry-run] Would write ${conf_file} -> https://${fqdn} -> 127.0.0.1:${port} (auth=${protect}/${SSO_READY})"
    continue
  fi

  if [ ! -f "${cert_dir}/fullchain.pem" ]; then
    echo "⚠️ Skipping HTTPS vhost for ${fqdn} (certificate missing)." >&2
    continue
  fi

  # Fail-closed whenever a protected admin route does not yet have Passkey/Tinyauth configured
  if [ "$protect" -eq 1 ] && [ "$SSO_READY" -eq 0 ]; then
    cat > "$conf_file" <<EOF
# Managed by Server v2 (scripts/sync-routes.sh) — fail-closed until Passkey SSO is configured
server {
    listen 443 ssl;
    listen [::]:443 ssl;
    http2 on;
    server_name ${fqdn};

    ssl_certificate ${cert_dir}/fullchain.pem;
    ssl_certificate_key ${cert_dir}/privkey.pem;
    ssl_protocols TLSv1.2 TLSv1.3;
    ssl_session_cache shared:SSL:10m;
    ssl_session_timeout 10m;

    location / {
        default_type "text/plain; charset=utf-8";
        return 503 "Passkey SSO setup required. Complete Pocket ID + Tinyauth setup (GUIDE.md Step 4) and run: sudo just routes\n";
    }
}
EOF
    continue
  fi

  auth_block=""
  tinyauth_loc=""
  if [ "$protect" -eq 1 ] && [ "$SSO_READY" -eq 1 ]; then
    auth_block=$(cat <<'AUTH'
        auth_request /tinyauth;
        auth_request_set $redirection_url $upstream_http_x_tinyauth_location;
        auth_request_set $remote_user $upstream_http_remote_user;
        auth_request_set $remote_name $upstream_http_remote_name;
        auth_request_set $remote_email $upstream_http_remote_email;
        auth_request_set $remote_groups $upstream_http_remote_groups;
        error_page 401 403 =302 $redirection_url;
        proxy_set_header Remote-User $remote_user;
        proxy_set_header Remote-Name $remote_name;
        proxy_set_header Remote-Email $remote_email;
        proxy_set_header Remote-Groups $remote_groups;
AUTH
)
    tinyauth_loc=$(cat <<TINY
    location = /tinyauth {
        internal;
        proxy_pass http://127.0.0.1:${TINYAUTH_PORT}/api/auth/nginx;
        proxy_pass_request_body off;
        proxy_set_header Content-Length "";
        proxy_set_header X-Original-URL \$scheme://\$http_host\$request_uri;
        proxy_set_header X-Original-Method \$request_method;
        proxy_set_header X-Forwarded-Host "";
        proxy_set_header X-Forwarded-Uri "";
        proxy_set_header X-Forwarded-For \$proxy_add_x_forwarded_for;
        proxy_set_header X-Real-IP \$remote_addr;
    }
TINY
)
  fi

  extra_directives="    client_max_body_size 64m;"
  if [ "$large_upload" -eq 1 ]; then
    extra_directives=$'    client_max_body_size 0;\n    proxy_request_buffering off;\n    proxy_buffering off;'
  elif [ "$unbuffered" -eq 1 ]; then
    extra_directives=$'    client_max_body_size 64m;\n    proxy_buffering off;'
  fi

  cat > "$conf_file" <<EOF
# Managed by Server v2 (scripts/sync-routes.sh)
server {
    listen 443 ssl;
    listen [::]:443 ssl;
    http2 on;
    server_name ${fqdn};

    ssl_certificate ${cert_dir}/fullchain.pem;
    ssl_certificate_key ${cert_dir}/privkey.pem;
    ssl_protocols TLSv1.2 TLSv1.3;
    ssl_session_cache shared:SSL:10m;
    ssl_session_timeout 10m;

${extra_directives}

    location / {
${auth_block}
        proxy_pass http://127.0.0.1:${port};
        proxy_http_version 1.1;
        proxy_set_header Host \$http_host;
        proxy_set_header X-Real-IP \$remote_addr;
        proxy_set_header X-Forwarded-For \$proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto \$scheme;
        proxy_set_header Upgrade \$http_upgrade;
        proxy_set_header Connection \$server_v2_connection_upgrade;
        proxy_read_timeout 3600s;
    }

${tinyauth_loc}
}
EOF
done

if [ "$DRY_RUN" -eq 0 ] && command -v docker >/dev/null 2>&1 && docker ps --format '{{.Names}}' | grep -qx 'openship-edge'; then
  docker exec openship-edge openresty -t
  docker exec openship-edge openresty -s reload
  echo "✅ Openship OpenResty routes synced and reloaded."
fi

if [ "$SSO_READY" -eq 0 ]; then
  echo ""
  echo "🔒 Админки (db/backup/logs/monitor/updates/...) сейчас закрыты статусом HTTP 503 до настройки Passkeys."
  echo "   Откройте https://${SUB_AUTH}.${SERVER_DOMAIN}, создайте Passkey + OIDC-клиент для Tinyauth"
  echo "   (Callback: https://${SUB_LOGIN}.${SERVER_DOMAIN}/api/oauth/callback/pocketid),"
  echo "   пропишите CLIENT_ID/CLIENT_SECRET в .env и выполните: sudo just up && sudo just routes"
fi

[ "$TLS_FAILURES" -eq 0 ]
