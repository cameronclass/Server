# ==============================================================================
# Server v2 — Modular VPS Constructor CLI (https://github.com/casey/just)
# ==============================================================================

set shell := ["bash", "-euo", "pipefail", "-c"]
set dotenv-load := true

# Show available commands
default:
    @just --list

# Interactive setup / reconfigure modules and secrets
init:
    sudo ./setup.sh

# Toggle modules (re-run wizard, apply compose & routes)
modules:
    sudo ./bootstrap/wizard.sh
    sudo ./bootstrap/02-os-security.sh
    sudo docker compose up -d --build --remove-orphans
    sudo ./scripts/sync-routes.sh

# Start / update active modules from .env
up:
    sudo ./bootstrap/03-docker.sh
    sudo docker compose up -d --build --remove-orphans

# Stop all active modules
down:
    sudo docker compose down

# Sync HTTPS subdomain routes & Tinyauth Passkey protection
routes:
    sudo ./scripts/sync-routes.sh

# Print active subdomain URLs
urls:
    ./scripts/sync-routes.sh --print-urls

# Show running containers and live RAM/CPU usage
status:
    @docker ps --format "table {{.Names}}\t{{.Status}}\t{{.Ports}}"
    @echo ""
    @docker stats --no-stream --format "table {{.Name}}\t{{.MemUsage}}\t{{.CPUPerc}}"

# Run dynamic health diagnostics for active modules
doctor:
    sudo ./scripts/doctor.sh

# Tail logs for a specific service (e.g. `just logs openship-api`)
logs service:
    docker compose logs -f --tail=100 {{service}}

# Create an isolated PostgreSQL 18 database + role for a project
db name user="":
    sudo ./scripts/create-project-db.sh {{name}} {{user}}

# Create an S3 bucket in active storage (RustFS or Garage)
s3-bucket name:
    sudo ./scripts/s3-make-bucket.sh {{name}}

# Register Bulwark Lite webmail natively inside Stalwart v1.3.2 (/webmail/)
mail-webmail:
    sudo ./scripts/setup-bulwark-lite.sh

# Run encrypted CLI backup (requires `backup-cli` profile)
backup:
    sudo ./scripts/run-backup.sh

# Isolated non-destructive restore from an encrypted backup archive
restore file="" target="":
    sudo ./scripts/restore.sh {{file}} {{target}}

# Rollback-safe cleanup of unused Docker images & BuildKit cache
hygiene:
    sudo ./scripts/docker-hygiene.sh

# Generate a read-only GitHub/GitLab Deploy Key
git-ssh name="server":
    ./scripts/setup-git-ssh.sh {{name}}

# Optional: Build a heavy project on your PC/Mac and stream image over SSH (0 GitHub Actions)
ship dir image host platform="linux/amd64" cmd="":
    ./scripts/deploy-local-build.sh {{dir}} {{image}} {{host}} {{platform}} "{{cmd}}"

# Run all template tests locally (0 GitHub Actions minutes)
test:
    @if command -v shellcheck >/dev/null 2>&1; then shellcheck --severity=warning setup.sh bootstrap/*.sh scripts/*.sh backup/*.sh; fi
    python3 -B -m unittest discover -s tests -p 'test_compose.py' -v
    python3 -B -m unittest discover -s tests -p 'test_bootstrap.py' -v
    python3 -B -m unittest discover -s tests -p 'test_services.py' -v
    python3 -B -m unittest discover -s tests -p 'test_notifications.py' -v

# Optional: Install Tailscale for private zero-port admin access
install-tailscale:
    sudo ./scripts/install-tailscale.sh

# Optional (8+ GB VPS): Install Dokploy v0.31.13 + Traefik
install-dokploy:
    sudo ./scripts/install-dokploy.sh
