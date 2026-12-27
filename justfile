# ==============================================================================
# Server v2 — Modular VPS Constructor CLI (https://github.com/casey/just)
# ==============================================================================

set shell := ["bash", "-euo", "pipefail", "-c"]
set positional-arguments := true

# Show available commands
default:
    @just --list

# Interactive setup / reconfigure modules and secrets
init:
    sudo ./setup.sh

# Toggle modules (re-run wizard, reconcile firewall/timers, apply compose & routes)
modules:
    sudo ./bootstrap/wizard.sh
    sudo ./bootstrap/02-os-security.sh
    sudo ./bootstrap/03-docker.sh
    sudo ./scripts/sync-timers.sh
    sudo docker compose up -d --build --remove-orphans
    sudo ./scripts/sync-routes.sh

# Start / update active modules from .env
up:
    sudo ./bootstrap/03-docker.sh
    sudo ./scripts/sync-timers.sh
    sudo docker compose up -d --build --remove-orphans

# Stop all active modules
down:
    sudo docker compose down

# Sync HTTPS subdomain routes & Tinyauth Passkey protection
routes:
    sudo ./scripts/sync-routes.sh

# Print active subdomain URLs
urls:
    sudo ./scripts/sync-routes.sh --print-urls

# Show running containers and live RAM/CPU usage
status:
    @sudo docker ps --format "table {{{{.Names}}\t{{{{.Status}}\t{{{{.Ports}}"
    @echo ""
    @sudo docker stats --no-stream --format "table {{{{.Name}}\t{{{{.MemUsage}}\t{{{{.CPUPerc}}"

# Run dynamic health diagnostics for active modules
doctor:
    sudo ./scripts/doctor.sh

# Tail logs for a specific service (e.g. `just logs openship-api`)
logs service:
    sudo docker compose logs -f --tail=100 "$1"

# Create an isolated PostgreSQL 18 database + role for a project
db name user="":
    if [ -n "$2" ]; then sudo ./scripts/create-project-db.sh "$1" "$2"; else sudo ./scripts/create-project-db.sh "$1"; fi

# Create an S3 bucket in active storage (RustFS or Garage)
s3-bucket name:
    sudo ./scripts/s3-make-bucket.sh "$1"

# Register Bulwark Lite webmail natively inside Stalwart v1.3.2 (/webmail/)
mail-webmail:
    sudo ./scripts/setup-bulwark-lite.sh

# Run encrypted CLI backup (requires `backup-cli` profile)
backup:
    sudo ./scripts/run-backup.sh

# Isolated non-destructive restore from an encrypted backup archive
restore file="" target="":
    sudo ./scripts/restore.sh "$1" "$2"

# Rollback-safe cleanup of unused Docker images & BuildKit cache
hygiene:
    sudo ./scripts/docker-hygiene.sh

# Generate a read-only GitHub/GitLab Deploy Key
git-ssh name="server":
    ./scripts/setup-git-ssh.sh "$1"

# Optional: Build a heavy project on your PC/Mac and stream image over SSH (0 GitHub Actions)
ship dir image host platform="linux/amd64" cmd="":
    ./scripts/deploy-local-build.sh "$1" "$2" "$3" "${4:-linux/amd64}" "$5"

# Run fast static & unit tests locally (0 GitHub Actions minutes, 0 containers started)
test:
    @if command -v shellcheck >/dev/null 2>&1; then shellcheck --severity=warning setup.sh bootstrap/*.sh scripts/*.sh backup/*.sh; else echo "⚠️ shellcheck not installed; skipping shell lint" >&2; fi
    python3 -B -m unittest discover -s tests -p 'test_compose.py' -v
    python3 -B -m unittest discover -s tests -p 'test_bootstrap.py' -v
    python3 -B -m unittest discover -s tests -p 'test_services.py' -v
    python3 -B -m unittest discover -s tests -p 'test_notifications.py' -v

# Run full container runtime & isolated PG18/Valkey9 recovery tests locally
test-docker: test
    COMPOSE_PROFILES=backup-cli,proxy,mail docker compose --env-file .env.example -p server-check build --pull --no-cache backup proxy stalwart
    TEST_BACKUP_IMAGE=server-check-backup:latest python3 -B tests/test_backup.py -v
    TEST_PROXY_IMAGE=server-check-proxy:latest python3 -B tests/test_runtime.py -v

# Optional: Install Tailscale for private zero-port admin access
install-tailscale:
    sudo ./scripts/install-tailscale.sh

# Optional (8+ GB VPS): Install Dokploy v0.31.13 + Traefik
install-dokploy:
    sudo ./scripts/install-dokploy.sh
