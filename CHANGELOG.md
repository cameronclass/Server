# Changelog

All notable changes to `serverup` are documented in this file.

## [5.0.0] - 2026-12-30

### Changed (Breaking — Streamlined Single-Engine Architecture)
- **Single deploy platform choice (`openship` default, `dokploy`, `coolify`, `caddy`, `none`):** removed all 14 manual DIY Compose stacks (`PostgreSQL`, `Valkey`, `WhoDB`, `Databasus`, `RustFS`, `Beszel`, `Dozzle`, `Cup`, `Stalwart`, `Bulwark`, `Tinyauth`, `Pocket ID`, `wg-easy`, `GOST`, `backup-cli`), `system/routes.sh`, presets (`--preset`), and manual DB/S3/mail/passkey/backup CLI menus. Databases, backups, monitoring, S3, mail, and app templates are managed inside the chosen PaaS platform.
- **Official self-updating Openship lifecycle (`system/engines.sh`, `cli/engines.py`):** installs Openship via its official SHA256-verified installer (`https://get.openship.io`, `OPENSHIP_NO_LAUNCH=1`) under canonical `HOME=/root` and `OPENSHIP_HOME=/root/.openship`, starts via `openship up --public-url https://<domain> --managed-edge` with `OPENSHIP_BIND_ADDR=127.0.0.1`, safe one-time bootstrap (`openship-admin.env` `chmod 600` written only on initial install), native TTY `openship update` and `openship reset-admin-password`, volume-preserving `openship stop`, root-level `openship --json status` health checks with dynamic `ports.json`, and v4 collision guard.
- **Instant free HTTPS without Openship Cloud (`*.opsh.io`):** offers free `<IP>.sslip.io` HTTPS out of the box when you do not have a custom domain yet, automatically retries `<IP>.nip.io` on Let's Encrypt rate limits, falls back cleanly to loopback if both are rate-limited, and rejects Cloud-only `*.opsh.io` domains on self-hosted prompts.
- **Lean `compose.yml`, `.env.example` & CI:** `compose.yml` includes only `stack/caddy.yml` (~20 MB RAM, unpublished `:2019`); `.env.example` trimmed to 7 runtime keys; CI simplified to one fast `validate` job (`shellcheck`, `py_compile`, and full test suite).
- **CLI flags:** removed `--preset`; added `--domain` (validated pre-mutation, strips `https://`, implies `--role web --engine openship`).

### Added
- **Day-2 mail ports toggle (`cli/security.py`, `system/harden.sh`):** toggle TCP ports `25/465/587/993/4190` in `Settings -> Security & SSH` for Openship's built-in mail server (`serverup:mail` UFW rules + IPv4/IPv6 `DOCKER-USER` + external firewall guard).
- **Openship host-SSH sync & bridge allowance:** passes `--host-ssh-port` / `--host-ssh-user` (or `--no-host-control`), re-syncs Openship on Day-2 SSH port changes, and allows Openship's `openship_default` bridge under `SSH_TAILSCALE_ONLY=1`.
- **Legacy cleanup on upgrade:** `system/docker.sh` disables and removes stale v4 `data-backup.{timer,service}` units; `cli/remote.py` clears stale code folders before uploading tarballs.

## [4.2.0] - 2026-12-30

### Added
- Brownfield / dirty-server pre-flight (`cli/preflight.py`), multi-engine deploy switching (`openship`, `caddy`, `dokploy`, `coolify`, `none`) with rollback & 20-minute persistent systemd bootstrap window, strictly opt-in `Tailscale Serve` (`cli/tailscale.py`), Day-2 Security & SSH menu (`cli/security.py`), PC Fleet parity (`cli/remote.py`), and versioned packaging (`install.sh --version`, `serverup update --to`).

## [4.1.0] - 2026-12-29

### Added
- Instant zero-dependency Server Passport + optional `bench.sh` / `YABS` benchmarks.
- 4 flexible SSH modes (GitHub keys, 30s key creation guide, Tailscale Zero-Trust SSH, reinforced password), dual-port staging (`sshd_config` + Ubuntu 24.04 `ssh.socket`), modern `ssh-audit` cryptography, and Debian 13 `sshd-session`/`sshd-auth` verification.
- Native `Fail2Ban` default + opt-in `CrowdSec` (`DOCKER-USER` synced after `ufw reload`) + on-demand `Lynis` security audit.
- Live Nerd Font glyph test, zero-dep Server Passport MOTD, configurable projects folder (`~/Github`, `~/Gitlab`, `~/Projects`, custom), `uv` in AI foundation, loopback 24/7 systemd AI services, and clean AI tool uninstall.

## [4.0.0] - 2026-12-28

### Added
- Complete bilingual (`EN` / `RU`) pure-stdlib CLI (`serverup`) with Approach-A role onboarding (`security`, `web`, `agents`, `full`), code/data split (`/opt/serverup` vs `~/Server`), minimal `zsh + Starship` terminal, and extensible 4-layer AI Agents Hub with automatic RAM guardrails.
