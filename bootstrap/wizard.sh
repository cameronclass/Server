#!/usr/bin/env bash
set -euo pipefail

# ==============================================================================
# Server v2 — Interactive Constructor Wizard (gum TUI + plain bash fallback)
# ==============================================================================

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT_DIR"

NON_INTERACTIVE=0
PRESET=""
CLI_DOMAIN=""
CLI_EMAIL=""
while [ "$#" -gt 0 ]; do
  case "$1" in
    --non-interactive) NON_INTERACTIVE=1 ;;
    --preset) PRESET="${2:-}"; shift ;;
    --domain) CLI_DOMAIN="${2:-}"; shift ;;
    --email)  CLI_EMAIL="${2:-}"; shift ;;
    *) echo "Unknown option: $1" >&2; exit 1 ;;
  esac
  shift
done

HAS_GUM=0
if [ "$NON_INTERACTIVE" -eq 0 ] && [ -t 0 ] && [ -t 1 ] && command -v gum >/dev/null 2>&1; then
  HAS_GUM=1
fi

set_env_var() {
  local key="$1" value="$2"
  if grep -q "^${key}=" .env; then
    python3 -c '
import pathlib, sys
p = pathlib.Path(".env")
key, val = sys.argv[1], sys.argv[2]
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
' "$key" "$value"
  else
    printf '%s=%s\n' "$key" "$value" >> .env
  fi
}

get_env_var() {
  sed -n "s/^${1}=//p" .env 2>/dev/null | tail -n 1 | sed -e 's/^"//' -e 's/"$//' -e "s/^'//" -e "s/'$//" || true
}

ensure_secret() {
  local key="$1" mode="${2:-hex32}" current
  current=$(get_env_var "$key")
  case "$current" in
    ''|CHANGE_*|\"CHANGE_*|\'CHANGE_*)
      local val
      case "$mode" in
        hex8)   val=$(openssl rand -hex 8) ;;
        hex16)  val=$(openssl rand -hex 16) ;;
        hex32)  val=$(openssl rand -hex 32) ;;
        b6432)  val=$(openssl rand -base64 32 | tr -d '\n') ;;
        *)      val=$(openssl rand -hex 24) ;;
      esac
      set_env_var "$key" "$val"
      ;;
  esac
}

umask 077
if [ ! -f .env ]; then
  cp .env.example .env
  chmod 600 .env
  echo "✅ Created .env from .env.example"
elif [ -f .env.example ]; then
  # Backfill any missing keys from .env.example when user pre-created a minimal .env
  python3 -c '
import pathlib
ex = pathlib.Path(".env.example").read_text().splitlines()
cur_path = pathlib.Path(".env")
cur_lines = cur_path.read_text().splitlines()
existing = {l.split("=", 1)[0] for l in cur_lines if "=" in l and not l.lstrip().startswith("#")}
added = [l for l in ex if "=" in l and not l.lstrip().startswith("#") and l.split("=", 1)[0] not in existing]
if added:
    cur_path.write_text("\n".join(cur_lines + [""] + added) + "\n")
'
fi
chmod 600 .env

# 1. Domain & Email
CURRENT_DOMAIN="${CLI_DOMAIN:-$(get_env_var SERVER_DOMAIN)}"
CURRENT_EMAIL="${CLI_EMAIL:-$(get_env_var ACME_EMAIL)}"

if [ "$NON_INTERACTIVE" -eq 0 ] && [ -t 0 ] && [ -z "$CLI_DOMAIN" ]; then
  if [ "$HAS_GUM" -eq 1 ]; then
    gum style --border rounded --padding "0 2" --border-foreground 212 \
      "Server v2 — Модульный конструктор VPS (2 vCPU / 4 GB RAM)"
    CURRENT_DOMAIN=$(gum input --prompt "🌐 Домен сервера: " --value "${CURRENT_DOMAIN}" --placeholder "yourdomain.com")
    default_email="$CURRENT_EMAIL"
    if [ -z "$default_email" ] || [ "$default_email" = "admin@example.com" ]; then
      default_email="admin@${CURRENT_DOMAIN}"
    fi
    CURRENT_EMAIL=$(gum input --prompt "📧 Email для Let's Encrypt SSL: " --value "${default_email}" --placeholder "admin@${CURRENT_DOMAIN}")
  else
    echo "==================================================================="
    echo "  Server v2 — Модульный конструктор VPS"
    echo "==================================================================="
    read -r -p "🌐 Домен сервера [${CURRENT_DOMAIN}]: " input_domain
    CURRENT_DOMAIN=${input_domain:-$CURRENT_DOMAIN}
    default_email="$CURRENT_EMAIL"
    if [ -z "$default_email" ] || [ "$default_email" = "admin@example.com" ]; then
      default_email="admin@${CURRENT_DOMAIN}"
    fi
    read -r -p "📧 Email для Let's Encrypt SSL [${default_email}]: " input_email
    CURRENT_EMAIL=${input_email:-$default_email}
  fi
fi

if [[ -n "$CURRENT_DOMAIN" && "$CURRENT_DOMAIN" != "example.com" ]]; then
  [[ "$CURRENT_DOMAIN" =~ ^[a-zA-Z0-9][a-zA-Z0-9.-]*\.[a-zA-Z]{2,}$ ]] || {
    echo "❌ Некорректный SERVER_DOMAIN: $CURRENT_DOMAIN" >&2
    exit 1
  }
  set_env_var SERVER_DOMAIN "$CURRENT_DOMAIN"
  if [ -z "$CURRENT_EMAIL" ] || [ "$CURRENT_EMAIL" = "admin@example.com" ]; then
    CURRENT_EMAIL="admin@${CURRENT_DOMAIN}"
  fi
fi
if [ -n "$CURRENT_EMAIL" ]; then
  set_env_var ACME_EMAIL "$CURRENT_EMAIL"
fi

# 2. Choose Preset or Custom Modules
preset_profiles() {
  case "$1" in
    default)      echo "openship,sso,postgres,valkey,whodb,databasus,rustfs,monitoring,mail" ;;
    minimal)      echo "openship,sso,monitoring" ;;
    arcane-4gb)   echo "caddy,arcane,sso,postgres,valkey,whodb,databasus,garage,monitoring" ;;
    komodo-rust)  echo "caddy,komodo,sso,postgres,valkey,whodb,databasus,garage,monitoring" ;;
    *)            echo "" ;;
  esac
}

PREV_PROFILES=$(get_env_var COMPOSE_PROFILES)
SELECTED_PROFILES="$PREV_PROFILES"
BESZEL_KEY=$(get_env_var BESZEL_AGENT_KEY)
PRESERVE_BESZEL_AGENT=0
if [[ ",${PREV_PROFILES}," == *",beszel-agent,"* ]] || [ -n "$BESZEL_KEY" ]; then
  PRESERVE_BESZEL_AGENT=1
fi

if [ -n "$PRESET" ]; then
  SELECTED_PROFILES=$(preset_profiles "$PRESET")
  [[ -n "$SELECTED_PROFILES" ]] || { echo "Unknown preset: $PRESET" >&2; exit 1; }
elif [ "$NON_INTERACTIVE" -eq 0 ] && [ -t 0 ]; then
  MODE_CHOICE=""
  if [ "$HAS_GUM" -eq 1 ]; then
    MODE_CHOICE=$(gum choose --header "Выберите режим сборки сервера:" \
      "default      — Openship + Passkeys (PocketID/Tinyauth) + PG18 + Valkey9 + WhoDB + Databasus + RustFS + Monitoring + Stalwart Mail" \
      "minimal      — Только Openship + Passkeys + Monitoring (~550 MB RAM)" \
      "arcane-4gb   — Ультра-лёгкий Caddy + Arcane + Passkeys + PG18 + Valkey9 + WhoDB + Databasus + Garage + Monitoring" \
      "komodo-rust  — Rust GitOps: Caddy + Komodo + Passkeys + PG18 + Valkey9 + WhoDB + Databasus + Garage + Monitoring" \
      "custom       — Свой конструктор (выбрать каждый слот вручную)")
    MODE_CHOICE=$(awk '{print $1}' <<< "$MODE_CHOICE")
  else
    echo ""
    echo "Выберите пресет сборки:"
    echo "  1) default      — Openship + Passkeys + PG18 + Valkey9 + WhoDB + Databasus + RustFS + Monitoring + Mail"
    echo "  2) minimal      — Openship + Passkeys + Monitoring"
    echo "  3) arcane-4gb   — Caddy + Arcane + Passkeys + PG18 + Valkey9 + WhoDB + Databasus + Garage + Monitoring"
    echo "  4) komodo-rust  — Caddy + Komodo + Passkeys + PG18 + Valkey9 + WhoDB + Databasus + Garage + Monitoring"
    echo "  5) custom       — Выбрать каждый модуль вручную"
    read -r -p "Ваш выбор [1]: " choice
    case "${choice:-1}" in
      1) MODE_CHOICE=default ;;
      2) MODE_CHOICE=minimal ;;
      3) MODE_CHOICE=arcane-4gb ;;
      4) MODE_CHOICE=komodo-rust ;;
      5) MODE_CHOICE=custom ;;
      *) echo "Неверный выбор" >&2; exit 1 ;;
    esac
  fi

  if [ "$MODE_CHOICE" != "custom" ]; then
    SELECTED_PROFILES=$(preset_profiles "$MODE_CHOICE")
    if [ "$PRESERVE_BESZEL_AGENT" -eq 1 ]; then
      SELECTED_PROFILES="${SELECTED_PROFILES},beszel-agent"
    fi
  else
    profiles=()
    # Compute active extras from previous COMPOSE_PROFILES so `just modules` preserves user choices
    prev_extras=$(python3 -c '
import sys
known = ["sso","postgres","valkey","whodb","databasus","monitoring","beszel-agent","mail","filebrowser","backrest","zerobyte","backup-cli","wg-easy","proxy"]
cur = [x.strip() for x in sys.argv[1].split(",") if x.strip() in known]
print(",".join(cur) if cur else "sso,postgres,valkey,whodb,databasus,monitoring,mail")
' "$PREV_PROFILES")
    if [ "$HAS_GUM" -eq 1 ]; then
      plat=$(gum choose --header "1) Главная платформа деплоя (1 на выбор):" \
        "openship     — Openship v2.1.2 (минималистичный UI + OpenResty SSL)" \
        "caddy,arcane — Caddy v2 + Arcane v3.4 (ультра-лёгкий Docker/Compose UI)" \
        "caddy,komodo — Caddy v2 + Komodo v2.4 (Rust GitOps)" \
        "caddy        — Только Caddy v2 (без панели деплоя)")
      profiles+=("$(awk '{print $1}' <<< "$plat")")

      stor=$(gum choose --header "2) S3-хранилище (1 на выбор):" \
        "rustfs — RustFS 1.1.0 (Rust S3 + встроенная консоль)" \
        "garage — Garage v2.6.0 + Garage UI (ультра-лёгкий Rust S3)" \
        "none   — Без S3-хранилища")
      stor=$(awk '{print $1}' <<< "$stor")
      [ "$stor" != "none" ] && profiles+=("$stor")

      extras=$(gum choose --no-limit --header "3) Дополнительные модули (Пробел — выбрать, Enter — далее):" \
        --selected="$prev_extras" \
        "sso" "postgres" "valkey" "whodb" "databasus" "monitoring" "beszel-agent" "mail" \
        "filebrowser" "backrest" "zerobyte" "backup-cli" "wg-easy" "proxy" || true)
      while IFS= read -r item; do
        [ -n "$item" ] && profiles+=("$item")
      done <<< "$extras"
    else
      echo "1) Платформа: [1] openship  [2] caddy,arcane  [3] caddy,komodo  [4] caddy"
      read -r -p "Выбор [1]: " p_ch
      case "${p_ch:-1}" in
        1) profiles+=("openship") ;;
        2) profiles+=("caddy,arcane") ;;
        3) profiles+=("caddy,komodo") ;;
        4) profiles+=("caddy") ;;
      esac
      echo "2) S3: [1] rustfs  [2] garage  [3] none"
      read -r -p "Выбор [1]: " s_ch
      case "${s_ch:-1}" in
        1) profiles+=("rustfs") ;;
        2) profiles+=("garage") ;;
      esac
      read -r -p "3) Доп. модули через запятую [${prev_extras}]: " e_ch
      e_ch=${e_ch:-$prev_extras}
      [ -n "$e_ch" ] && profiles+=("$e_ch")
    fi
    SELECTED_PROFILES=$(IFS=,; echo "${profiles[*]}")
  fi
fi

# Deduplicate & validate mutually exclusive modules
SELECTED_PROFILES=$(python3 -c '
import sys
items = []
for part in sys.argv[1].split(","):
    part = part.strip()
    if part and part not in items:
        items.append(part)
if "openship" in items and "caddy" in items:
    raise SystemExit("ERROR: openship and caddy cannot both bind ports 80/443 simultaneously.")
if "rustfs" in items and "garage" in items:
    raise SystemExit("ERROR: pick either rustfs or garage for S3 storage, not both.")
if "backrest" in items and "zerobyte" in items:
    raise SystemExit("ERROR: pick either backrest or zerobyte for files-backup subdomain, not both.")
print(",".join(items))
' "$SELECTED_PROFILES")

set_env_var COMPOSE_PROFILES "$SELECTED_PROFILES"

# 3. Auto-generate strong secrets for any remaining placeholders
ensure_secret OPENSHIP_POSTGRES_PASSWORD hex16
ensure_secret OPENSHIP_BETTER_AUTH_SECRET hex32
ensure_secret OPENSHIP_INTERNAL_TOKEN hex32
ensure_secret ARCANE_ENCRYPTION_KEY b6432
ensure_secret KOMODO_DB_PASSWORD hex16
ensure_secret KOMODO_INIT_ADMIN_PASSWORD hex16
ensure_secret KOMODO_JWT_SECRET hex32
ensure_secret KOMODO_WEBHOOK_SECRET hex32
ensure_secret POCKET_ID_ENCRYPTION_KEY b6432
ensure_secret POSTGRES_PASSWORD hex16
ensure_secret VALKEY_PASSWORD hex16
ensure_secret WHODB_ENCRYPTION_KEY hex32
ensure_secret RUSTFS_ACCESS_KEY hex8
ensure_secret RUSTFS_SECRET_KEY hex16
ensure_secret GARAGE_RPC_SECRET hex32
ensure_secret GARAGE_ADMIN_TOKEN b6432
ensure_secret GARAGE_METRICS_TOKEN b6432
ensure_secret ZEROBYTE_APP_SECRET hex32
ensure_secret PROXY_PASSWORD hex16

echo "✅ Active modules (COMPOSE_PROFILES): ${SELECTED_PROFILES}"
echo "🔐 Secrets stored in ${ROOT_DIR}/.env (chmod 600)."
