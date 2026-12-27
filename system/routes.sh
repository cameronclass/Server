#!/usr/bin/env bash
set -euo pipefail

# ==============================================================================
# serverup — Openship OpenResty Subdomain Routes, Single SAN TLS & Tinyauth Gate
# ==============================================================================
# Features:
#   - Clean no-op in domainless `base` mode (no SERVER_DOMAIN or openship inactive)
#   - Single multi-domain (SAN) Let's Encrypt cert (fast + gentle on sslip.io limits)
#   - Optional automatic sslip.io -> nip.io fallback on Let's Encrypt rate limit
#   - Fail-closed HTTP 503 on protected admin routes if Tinyauth has neither
#     TINYAUTH_USERS nor TINYAUTH_POCKETID_CLIENT_ID configured
# ==============================================================================

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT_DIR"

PRINT_URLS=0
DRY_RUN=0
SKIP_TLS=0
ALLOW_NIP_FALLBACK=1
while [ "$#" -gt 0 ]; do
  case "$1" in
    --print-urls)        PRINT_URLS=1 ;;
    --dry-run)           DRY_RUN=1 ;;
    --skip-tls)          SKIP_TLS=1 ;;
    --no-nip-fallback)   ALLOW_NIP_FALLBACK=0 ;;
    *) echo "Unknown flag: $1" >&2; exit 1 ;;
  esac
  shift
done

DATA_DIR="${SERVERUP_DATA_DIR:-$(python3 "${ROOT_DIR}/cli/state.py" --resolve-data-dir "$ROOT_DIR" 2>/dev/null || printf '%s' "$ROOT_DIR")}"
export SERVERUP_DATA_DIR="$DATA_DIR"
ENV_FILE="${SERVER_ENV_FILE:-${DATA_DIR}/.env}"
if [ ! -f "$ENV_FILE" ]; then
  ENV_FILE="${ROOT_DIR}/.env"
fi
if [ ! -f "$ENV_FILE" ]; then
  ENV_FILE="${ROOT_DIR}/.env.example"
fi

get_var() {
  local val
  val=$(sed -n "s/^${1}=//p" "$ENV_FILE" 2>/dev/null | tail -n 1 | sed -e 's/^"//' -e 's/"$//' -e "s/^'//" -e "s/'$//" || true)
  printf '%s' "${val:-${2:-}}"
}

set_env_var() {
  [ ! -L "$ENV_FILE" ] || { echo "Refusing symlinked env file: ${ENV_FILE}" >&2; exit 1; }
  python3 - "$ENV_FILE" "$1" "$2" <<'PY'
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
  chmod 600 "$ENV_FILE" 2>/dev/null || true
}

SERVER_DOMAIN=$(get_var SERVER_DOMAIN "")
ACME_EMAIL=$(get_var ACME_EMAIL "")
ACTIVE_PROFILES=$(get_var COMPOSE_PROFILES "")

has_profile() {
  case ",${ACTIVE_PROFILES}," in
    *",$1,"*) return 0 ;;
    *) return 1 ;;
  esac
}

if ! has_profile openship || [ -z "$SERVER_DOMAIN" ] || [ "$SERVER_DOMAIN" = "example.com" ]; then
  if [ "$PRINT_URLS" -eq 1 ]; then
    exit 0
  fi
  SITES_DIR="${OPENSHIP_SITES_DIR:-/var/lib/openship/edge/sites-enabled}"
  if [ "$DRY_RUN" -eq 0 ] && [ "$EUID" -eq 0 ] && [ -d "$SITES_DIR" ]; then
    rm -f "$SITES_DIR"/00-infra-ws.conf "$SITES_DIR"/zz-infra-*.conf
  fi
  echo "OK no public web routes active (base / domainless mode)"
  exit 0
fi

if [ -z "$ACME_EMAIL" ] || [ "$ACME_EMAIL" = "admin@example.com" ]; then
  ACME_EMAIL="admin@${SERVER_DOMAIN}"
fi

# Strict fail-closed validation of untrusted DATA_DIR/.env values before generating OpenResty vhosts
validate_domain() {
  [[ "$1" =~ ^[A-Za-z0-9][A-Za-z0-9.-]*\.[A-Za-z]{2,}$ && "$1" != *..* && "${#1}" -le 253 ]] || {
    echo "Invalid SERVER_DOMAIN: $1" >&2; exit 1
  }
}
validate_subdomain() {
  [[ "$1" =~ ^[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?$ ]] || {
    echo "Invalid subdomain label: $1" >&2; exit 1
  }
}
validate_port() {
  [[ "$1" =~ ^[0-9]+$ ]] && ((10#$1 >= 1 && 10#$1 <= 65535)) || {
    echo "Invalid host port: $1" >&2; exit 1
  }
}

validate_domain "$SERVER_DOMAIN"

SUB_SERVER=$(get_var SUBDOMAIN_SERVER server)
SUB_AUTH=$(get_var SUBDOMAIN_AUTH auth)
SUB_LOGIN=$(get_var SUBDOMAIN_LOGIN login)
SUB_DB=$(get_var SUBDOMAIN_DB db)
SUB_BACKUP=$(get_var SUBDOMAIN_BACKUP backup)
SUB_S3=$(get_var SUBDOMAIN_S3 s3)
SUB_S3_CONSOLE=$(get_var SUBDOMAIN_S3_CONSOLE s3-console)
SUB_MONITOR=$(get_var SUBDOMAIN_MONITOR monitor)
SUB_LOGS=$(get_var SUBDOMAIN_LOGS logs)
SUB_UPDATES=$(get_var SUBDOMAIN_UPDATES updates)
SUB_MAIL=$(get_var SUBDOMAIN_MAIL mail)
SUB_VPN=$(get_var SUBDOMAIN_VPN vpn)

for _sub in "$SUB_SERVER" "$SUB_AUTH" "$SUB_LOGIN" "$SUB_DB" "$SUB_BACKUP" "$SUB_S3" "$SUB_S3_CONSOLE" "$SUB_MONITOR" "$SUB_LOGS" "$SUB_UPDATES" "$SUB_MAIL" "$SUB_VPN"; do
  validate_subdomain "$_sub"
done

TINYAUTH_PORT=$(get_var TINYAUTH_PORT 3010)
validate_port "$TINYAUTH_PORT"
TINYAUTH_CLIENT_ID=$(get_var TINYAUTH_POCKETID_CLIENT_ID "")
TINYAUTH_USERS=$(get_var TINYAUTH_USERS "")
DISABLED_SUBS=$(get_var DISABLE_PUBLIC_SUBDOMAINS "")

is_route_disabled() {
  case ",${DISABLED_SUBS}," in
    *",$1,"*) return 0 ;;
    *) return 1 ;;
  esac
}

build_routes() {
  ROUTES=()
  add_route() {
    local id="$1" fqdn="$2" port="$3"
    validate_port "$port"
    if ! is_route_disabled "$id"; then
      ROUTES+=("$1|$2|$3|$4|$5|$6|$7")
    fi
  }
  # Tuple: id|fqdn|host_port|protect|large_upload|unbuffered|label
  add_route "server" "${SUB_SERVER}.${SERVER_DOMAIN}" "$(get_var OPENSHIP_DASHBOARD_PORT 3001)" 0 1 1 "Openship"
  if has_profile passkeys; then
    add_route "auth" "${SUB_AUTH}.${SERVER_DOMAIN}" "$(get_var POCKET_ID_PORT 1411)" 0 0 0 "Pocket ID (Passkeys)"
  fi
  if has_profile sso; then
    add_route "login" "${SUB_LOGIN}.${SERVER_DOMAIN}" "${TINYAUTH_PORT}" 0 0 0 "Tinyauth Login"
  fi
  if has_profile whodb; then
    add_route "db" "${SUB_DB}.${SERVER_DOMAIN}" "$(get_var WHODB_PORT 8080)" 1 0 0 "WhoDB (PG18 + Valkey)"
  fi
  if has_profile databasus; then
    add_route "backup" "${SUB_BACKUP}.${SERVER_DOMAIN}" "$(get_var DATABASUS_PORT 4005)" 1 1 1 "Databasus Backups"
  fi
  if has_profile rustfs; then
    add_route "s3" "${SUB_S3}.${SERVER_DOMAIN}" "$(get_var RUSTFS_S3_PORT 9000)" 0 1 1 "RustFS S3 API"
    add_route "s3-console" "${SUB_S3_CONSOLE}.${SERVER_DOMAIN}" "$(get_var RUSTFS_CONSOLE_PORT 9001)" 1 1 1 "RustFS Console"
  fi
  if has_profile monitoring; then
    add_route "monitor" "${SUB_MONITOR}.${SERVER_DOMAIN}" "$(get_var BESZEL_PORT 8090)" 1 0 1 "Beszel Metrics"
    add_route "logs" "${SUB_LOGS}.${SERVER_DOMAIN}" "$(get_var DOZZLE_PORT 8082)" 1 0 1 "Dozzle Logs"
    add_route "updates" "${SUB_UPDATES}.${SERVER_DOMAIN}" "$(get_var CUP_PORT 8000)" 1 0 1 "Cup Updates"
  fi
  if has_profile mail; then
    add_route "mail" "${SUB_MAIL}.${SERVER_DOMAIN}" "$(get_var MAIL_HTTP_PORT 8088)" 0 1 1 "Stalwart Mail + Webmail"
  fi
  if has_profile wg-easy; then
    add_route "vpn" "${SUB_VPN}.${SERVER_DOMAIN}" "$(get_var WG_EASY_PORT 51821)" 1 0 1 "WireGuard VPN"
  fi
}

SSO_READY=0
AUTH_MODE="locked"
if has_profile sso; then
  if [ -n "$TINYAUTH_CLIENT_ID" ]; then
    SSO_READY=1
    AUTH_MODE="passkeys"
  elif [ -n "$TINYAUTH_USERS" ]; then
    SSO_READY=1
    AUTH_MODE="password"
  fi
fi

build_routes

if [ "$PRINT_URLS" -eq 1 ]; then
  for entry in "${ROUTES[@]}"; do
    IFS='|' read -r _ fqdn _ protect _ _ label <<< "$entry"
    badge=""
    if [ "$protect" -eq 1 ]; then
      case "$AUTH_MODE" in
        passkeys) badge=" [Passkey SSO]" ;;
        password) badge=" [Admin Login]" ;;
        *)        badge=" [LOCKED 503]" ;;
      esac
    fi
    printf '  %-28s https://%s%s\n' "$label" "$fqdn" "$badge"
  done
  exit 0
fi

if [ "$DRY_RUN" -eq 0 ] && [ "$EUID" -ne 0 ]; then
  echo "Run with sudo to manage OpenResty routes and TLS certificates." >&2
  exit 1
fi

SITES_DIR="${OPENSHIP_SITES_DIR:-/var/lib/openship/edge/sites-enabled}"
ACME_DIR="${OPENSHIP_ACME_DIR:-/var/lib/openship/edge/acme}"
LE_LIVE="${OPENSHIP_LE_LIVE:-/etc/letsencrypt/live}"
RENEW_HOOK="${OPENSHIP_RENEW_HOOK:-/etc/letsencrypt/renewal-hooks/deploy/serverup-openship-edge.sh}"

write_acme_vhost() {
  local all_hosts=() entry _ fqdn
  for entry in "${ROUTES[@]}"; do
    IFS='|' read -r _ fqdn _ _ _ _ _ <<< "$entry"
    all_hosts+=("$fqdn")
  done
  cat > "${SITES_DIR}/00-infra-ws.conf" <<'EOF'
# Managed by serverup (system/routes.sh)
map $http_upgrade $serverup_connection_upgrade {
    default upgrade;
    ''      '';
}
EOF
  cat > "${SITES_DIR}/zz-infra-acme.conf" <<EOF
# Managed by serverup (system/routes.sh)
server {
    listen 80;
    listen [::]:80;
    server_name ${all_hosts[*]};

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
}

issue_san_cert() {
  local cert_name="serverup-${SERVER_DOMAIN}"
  local domain_args=() entry _ fqdn
  for entry in "${ROUTES[@]}"; do
    IFS='|' read -r _ fqdn _ _ _ _ _ <<< "$entry"
    domain_args+=(-d "$fqdn")
  done

  local cert_log
  cert_log=$(mktemp)
  local rc=0
  certbot certonly --webroot -w "$ACME_DIR" \
    --cert-name "$cert_name" \
    --expand --keep-until-expiring \
    --non-interactive --agree-tos --email "$ACME_EMAIL" \
    "${domain_args[@]}" >"$cert_log" 2>&1 || rc=$?

  if [ "$rc" -ne 0 ]; then
    cat "$cert_log" >&2
    if [ "$ALLOW_NIP_FALLBACK" -eq 1 ] && [[ "$SERVER_DOMAIN" == *.sslip.io ]] && \
       grep -Eqi 'rateLimited|too many certificates' "$cert_log"; then
      rm -f "$cert_log"
      local nip_domain="${SERVER_DOMAIN%.sslip.io}.nip.io"
      echo "sslip.io hit Let's Encrypt rate limit; falling back automatically to ${nip_domain}..." >&2
      SERVER_DOMAIN="$nip_domain"
      set_env_var SERVER_DOMAIN "$SERVER_DOMAIN"
      if [[ "$ACME_EMAIL" == *.sslip.io ]]; then
        ACME_EMAIL="admin@${SERVER_DOMAIN}"
        set_env_var ACME_EMAIL "$ACME_EMAIL"
      fi
      build_routes
      write_acme_vhost
      if command -v docker >/dev/null 2>&1; then
        SERVERUP_DATA_DIR="$DATA_DIR" docker compose -f "${ROOT_DIR}/compose.yml" --env-file "$ENV_FILE" up -d --no-build >/dev/null 2>&1 || true
      fi
      ALLOW_NIP_FALLBACK=0
      issue_san_cert
      return $?
    fi
    rm -f "$cert_log"
    return "$rc"
  fi
  rm -f "$cert_log"
  return 0
}

if [ "$DRY_RUN" -eq 1 ]; then
  echo "[dry-run] SAN cert: serverup-${SERVER_DOMAIN} (${#ROUTES[@]} routes, auth=${AUTH_MODE})"
  for entry in "${ROUTES[@]}"; do
    IFS='|' read -r id fqdn port protect _ _ _ <<< "$entry"
    echo "[dry-run] zz-infra-${id}.conf -> https://${fqdn} -> 127.0.0.1:${port} (auth=${protect}/${SSO_READY})"
  done
  exit 0
fi

mkdir -p "$SITES_DIR" "$ACME_DIR"
rm -f "$SITES_DIR"/00-infra-ws.conf "$SITES_DIR"/zz-infra-*.conf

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

if [ "${#ROUTES[@]}" -eq 0 ]; then
  if command -v docker >/dev/null 2>&1 && docker ps --format '{{.Names}}' | grep -qx 'openship-edge'; then
    docker exec openship-edge openresty -t >/dev/null && docker exec openship-edge openresty -s reload >/dev/null
  fi
  echo "OK no active routes (stale managed vhosts removed)"
  exit 0
fi

write_acme_vhost

SAN_CERT_DIR="${LE_LIVE}/serverup-${SERVER_DOMAIN}"
if [ "$SKIP_TLS" -eq 0 ]; then
  if ! command -v docker >/dev/null 2>&1 || ! docker ps --format '{{.Names}}' | grep -qx 'openship-edge'; then
    echo "openship-edge is not running; cannot complete ACME HTTP-01 challenge." >&2
    exit 1
  fi
  issue_san_cert
  SAN_CERT_DIR="${LE_LIVE}/serverup-${SERVER_DOMAIN}"
fi

for entry in "${ROUTES[@]}"; do
  IFS='|' read -r id fqdn port protect large_upload unbuffered _ <<< "$entry"
  cert_dir="$SAN_CERT_DIR"
  if [ ! -f "${cert_dir}/fullchain.pem" ] && [ -f "${LE_LIVE}/${fqdn}/fullchain.pem" ]; then
    cert_dir="${LE_LIVE}/${fqdn}"
  fi
  if [ ! -f "${cert_dir}/fullchain.pem" ]; then
    echo "Certificate missing for ${fqdn} (${cert_dir})" >&2
    exit 1
  fi

  conf_file="${SITES_DIR}/zz-infra-${id}.conf"

  if [ "$protect" -eq 1 ] && [ "$SSO_READY" -eq 0 ]; then
    cat > "$conf_file" <<EOF
# Managed by serverup (system/routes.sh) — fail-closed until admin login is configured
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
        return 503 "Admin login not configured. Run: sudo serverup\n";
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
# Managed by serverup (system/routes.sh)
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
        proxy_set_header Connection \$serverup_connection_upgrade;
        proxy_read_timeout 3600s;
    }

${tinyauth_loc}
}
EOF
done

if command -v docker >/dev/null 2>&1 && docker ps --format '{{.Names}}' | grep -qx 'openship-edge'; then
  docker exec openship-edge openresty -t >/dev/null
  docker exec openship-edge openresty -s reload >/dev/null
fi

echo "OK routes synced (${#ROUTES[@]} routes, domain=${SERVER_DOMAIN}, auth=${AUTH_MODE})"
