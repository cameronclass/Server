# Changelog

All notable changes to `serverup` are documented in this file.

## [4.2.0] - 2026-12-30

### Added
- **Brownfield / dirty-server pre-flight (`cli/preflight.py`):** read-only inspection before mutations (OS check, `dpkg --audit`, Podman guard, busy ports, host web proxies, non-serverup Docker external bindings via `DOCKER_USER_EXTRA_PORTS`, competing firewalls via `firewall_mode="external"`, Docker Swarm, Btrfs/LXC swap safety, custom SSH `Match`/`AllowUsers` guard, and `apt-get -o DPkg::Lock::Timeout=120`).
- **Multi-engine deploy (`cli/engines.py`, `system/engines.sh`, `stack/caddy.yml`):** `Openship` (default), `Caddy + Docker`, `Dokploy`, `Coolify`, and `Clean Docker (none)` with zero-data-loss engine switching, automatic rollback on port/startup errors, per-engine `doctor` checks, and a bounded 20-minute auto-expiring bootstrap window for Dokploy/Coolify panels.
- **Fast Start (`lean`) default & granular monitoring:** interactive web onboarding defaults to just the chosen deploy engine while keeping PostgreSQL, Valkey, WhoDB, Databasus, RustFS, Beszel, Dozzle, Cup, Stalwart mail, encrypted backups, WireGuard, GOST proxy, and Tailscale strictly optional. Legacy presets (`lite`, `standard`/`app`, `maximum`/`full`, `docker-only`/`base`) remain fully supported.
- **Strictly opt-in `Tailscale Serve` (`cli/tailscale.py`):** tailnet-only `*.ts.net` HTTPS publishing (`--https=<local_port>`, never `443`, never `funnel`, never `reset`) for loopback panels and 24/7 AI services, disabled by default.
- **Day-2 Security & SSH menu (`cli/security.py`):** switch IPS (`Fail2Ban` <-> `CrowdSec`) with live unit reconciliation, safely change SSH port with dual-port verification and UFW port retirement, and toggle SSH MOTD.
- **PC Fleet parity (`cli/remote.py`):** onboard VPS hosts with local `~/.ssh/id_ed25519` (auto-created if missing), GitHub keys, or password mode; custom initial login user and target SSH port; add existing VPS hosts; remote `status`, `doctor`, `update`, `tunnel`, `edit`, `panel`, `ssh`, and `ship`.
- **Versioned packaging & automatic CI:** `install.sh --version <tag>`, `serverup update --to <ref>` (root-free on PC installs, backup-and-swap rollback for non-git installs), split push/PR CI workflow (`fast-checks` + `docker-runtime`), and `CONTRIBUTING.md`.

### Fixed
- Scoped `run_docker_hygiene` strictly to `--filter label=com.docker.compose.project=serverup` so pre-existing user containers are never pruned.
- Relaxed `${SERVER_DOMAIN:?...}` to `${SERVER_DOMAIN:-localhost}` across included Compose stack files so domainless setups work without interpolation errors.
- Preserved custom `TZ`, secrets, `ips_engine`, `projects_dir`, `ai_tools`, and legacy local-first `DATA_DIR` on re-onboarding.
- Added `docker_gwbridge` and `tailscale0` `DOCKER-USER` exceptions and `br-coolify` SSH allowance for Coolify + Tailscale-only hosts.

## [4.1.0] - 2026-12-29

### Added
- Instant zero-dependency Server Passport + optional `bench.sh` / `YABS` benchmarks.
- 4 flexible SSH modes (GitHub keys, 30s key creation guide, Tailscale Zero-Trust SSH, reinforced password), dual-port staging (`sshd_config` + Ubuntu 24.04 `ssh.socket`), modern `ssh-audit` cryptography, and Debian 13 `sshd-session`/`sshd-auth` verification.
- Native `Fail2Ban` default + opt-in `CrowdSec` (`DOCKER-USER` synced after `ufw reload`) + on-demand `Lynis` security audit.
- Live Nerd Font glyph test, zero-dep Server Passport MOTD, configurable projects folder (`~/Github`, `~/Gitlab`, `~/Projects`, custom), `uv` in AI foundation, loopback 24/7 systemd AI services, and clean AI tool uninstall.

## [4.0.0] - 2026-12-28

### Added
- Complete bilingual (`EN` / `RU`) pure-stdlib CLI (`serverup`) with Approach-A role onboarding (`security`, `web`, `agents`, `full`), code/data split (`/opt/serverup` vs `~/Server`), minimal `zsh + Starship` terminal, and extensible 4-layer AI Agents Hub with automatic RAM guardrails.
