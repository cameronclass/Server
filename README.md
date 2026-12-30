<div align="center">

# serverup

**Set up a hardened Linux VPS for websites, AI agents, or both — from one plain-language CLI.**

English · [Русский](README.ru.md)

[![Checks](https://github.com/cameronclass/Server/actions/workflows/check.yml/badge.svg)](https://github.com/cameronclass/Server/actions/workflows/check.yml)
![OS](https://img.shields.io/badge/OS-Ubuntu%2022%2F24%20%7C%20Debian%2012%2F13-blue)
![Deps](https://img.shields.io/badge/CLI-Python%203%20stdlib%20(zero%20deps)-2ea44f)
![License](https://img.shields.io/badge/License-MIT-gray)

</div>

---

## Quick Start

Log in to your VPS as `root` (or with `sudo`) and run:

```bash
curl -fsSL https://raw.githubusercontent.com/cameronclass/Server/main/install.sh | sudo bash
```

Pin a specific release tag:

```bash
curl -fsSL https://raw.githubusercontent.com/cameronclass/Server/v4.2.0/install.sh | sudo bash -s -- --version v4.2.0
```

Manage **multiple servers from your Mac or Linux PC**:

```bash
curl -fsSL https://raw.githubusercontent.com/cameronclass/Server/main/install.sh | bash
```

Reopen anytime with `sudo serverup` (VPS) or `serverup` (PC).

---

## How It Works

```text
┌  serverup v4.2.0
│
│  ╭─ Server passport ────────────────────────────────────────╮
│  │ ◆ System   Ubuntu 24.04 · 6.8.0 (x86_64 · kvm)           │
│  │ ◆ CPU      2 vCPU · Intel Xeon                           │
│  │ ◆ RAM      4.0 GB (3.4 GB free) · Swap 2.0 GB            │
│  │ ◆ Disk     40 GB (34 GB free · 15% used)                 │
│  │ ◆ Network  IPv4 203.0.113.10 · IPv6 no                   │
│  ╰──────────────────────────────────────────────────────────╯
│
◇  What are we setting up on this server?
│  ❯ 1. Basic security only
│         Safe SSH key login, your user, firewall, swap. Zero extra apps.
│    2. Websites & projects
│         Security, clean terminal, ~/Server & projects folder, ready hosting stack.
│    3. AI agents server
│         Security, clean terminal, projects & ~/Workspace, AI tools, phone apps & RAM guard.
│    4. Everything together (websites + AI agents)
│         Security, clean terminal, all folders, hosting stack and AI agents.
```

1. **Language + Server Passport + Brownfield Pre-Flight** — chooses `English` / `Русский`, displays an instant zero-dep hardware passport, and checks for existing services (busy ports, `nginx`/`apache2`/`caddy`, running Docker containers, `firewalld`/`nftables`, custom SSH configs, Btrfs/LXC) BEFORE changing anything.
2. **Role** — stop at basic security, or add websites, AI agents, or both.
3. **Flexible SSH & IPS** — GitHub keys, 30s local key guide, Zero-Trust Tailscale SSH, or reinforced password login; optional custom SSH port with dual-port staging; native `Fail2Ban` (default) or opt-in `CrowdSec`.
4. **Simple Hosting, Zero Bloat** — `Openship` is the default deploy engine with a **Fast Start (`lean`)** bundle out of the box (deploy engine + HTTPS only). Databases, S3, monitoring, mail, VPN, and `Tailscale` are strictly optional add-ons. Prefer another engine? Switch cleanly between **Openship**, **Caddy**, **Dokploy**, **Coolify**, and **Clean Docker** without deleting volumes.
5. **Clean home layout** — code stays in `/opt/serverup`; your live config & backups live in `~/Server`, repositories in `~/Github` (or `~/Gitlab` / `~/Projects` / custom), and optional skills in `~/Workspace`.

---

## Deploy Engines & Optional Extras

| Engine | Best for | Idle RAM | How it works |
|---|---|---|---|
| **Openship** *(default)* | Easy web deploys + optional serverup panels | ~350 MB | Web dashboard + automatic HTTPS; pairs cleanly with optional DB, S3 & monitoring |
| **Caddy + Docker** | Tiny 1–2 GB VPS & custom Compose apps | ~20 MB | Ultra-lightweight auto-HTTPS proxy (`~/Server/caddy/sites/*.caddy`) |
| **Dokploy** | Popular open-source Heroku/Vercel PaaS | ~450 MB | Docker Swarm + Traefik; panel `:3000` stays closed publicly by default |
| **Coolify** | Full self-hosted PaaS (4 GB+ VPS) | ~1.2 GB | Isolated `coolify-ssh` user (keeps `PermitRootLogin no`); panel `:8000` stays private |
| **Clean Docker** | Custom containers without web panels | ~150 MB | Hardened OS + Docker + Compose; ports `80`/`443` remain closed |

- **Fast Start (`lean`) is default:** start with just your deploy engine and add PostgreSQL 18, Valkey 9, WhoDB, Databasus, RustFS S3, Beszel, Dozzle, Cup, Stalwart mail, encrypted `age` backups, WireGuard VPN, or GOST proxy only when you actually need them.
- **Tailscale is strictly opt-in:** normal public HTTPS works without Tailscale. If you choose to connect Tailscale in **Add or remove features -> Tailscale**, you can toggle private `*.ts.net` HTTPS links (`tailscale serve`) for loopback panels and 24/7 AI services without ever opening public ports or Funnel.
- **Zero-data-loss engine switching:** **Add or remove features -> Switch deploy engine** stops the old engine, verifies ports `80`/`443`, keeps every Docker volume intact, and automatically rolls back if startup fails.

---

## AI Agents Hub & Clean Terminal

| Layer | Tools | Purpose |
|---|---|---|
| **Terminal Coding Agents** | Claude Code, OpenAI Codex, OpenCode, Antigravity CLI (`agy` + `agy-swap`) | Code, refactor & debug directly in your projects |
| **Phone, Desktop & Web Apps** | [T3 Code](https://github.com/pingdotgg/t3code), Happy Coder | Control agents from phone or desktop with diffs & alerts |
| **24/7 Messenger Assistants** | [Hermes Agent](https://github.com/NousResearch/hermes-agent), [OpenClaw](https://openclaw.ai) | Always-on assistants in Telegram, WhatsApp, Discord & Slack |
| **Skills, Rules & Savings** | [skillshare](https://github.com/runkids/skillshare), [RTK](https://github.com/rtk-ai/rtk), optional `~/Workspace` | Sync skills/rules/MCP across 45+ agents + 60–90% log compression |

- Installs Node.js 22 LTS, `uv`, GitHub CLI (`gh`), `jq`, and `ripgrep`.
- Scales `systemd` user-slice limits + `earlyoom` to your exact VPS RAM (keeping ~500 MB free for OS & SSH).
- Optional minimal terminal: `zsh` + `Starship` + autosuggestions + syntax highlighting (~15 MB), live Nerd Font check, and optional Server Passport MOTD.

---

## PC Fleet Mode & Day-2 Operations

- **From your Mac / Linux PC (`serverup`):** onboard fresh VPS hosts with your local `~/.ssh/id_ed25519` key (no GitHub account required), GitHub keys, or password mode; add existing VPS hosts without re-onboarding; run remote `status`, `doctor`, `update`, `panel`, `ssh`, local port tunnels (`ssh -N -L`), or build-and-push Docker images.
- **Day-2 Security (`sudo serverup` -> Settings -> Security & SSH):** switch between `Fail2Ban` and `CrowdSec`, change SSH port safely with dual-port live verification, or toggle the SSH MOTD banner.
- **Versioned updates:** `sudo serverup update` (or `serverup update --to v4.2.0`) updates code cleanly on both VPS and PC installs without touching `~/Server`, your projects, or `~/Workspace`.
- **Safe dirty-host support:** preserves external ports of pre-existing user Docker containers via `DOCKER_USER_EXTRA_PORTS`, respects external firewalls (`firewalld`/`nftables`), avoids restarting Docker when containers are running, and scopes Docker hygiene strictly to `serverup` containers.

---

## Repository Structure

```text
cli/           Bilingual pure-stdlib CLI (preflight, engines, tailscale, security, agents, remote)
system/        Host scripts (ssh.sh, harden.sh, docker.sh, engines.sh, routes.sh, shell.sh, agents.sh)
stack/         Modular Docker Compose stacks (Openship, Caddy, SSO, Postgres, Valkey, S3, Monitoring, Mail, Backup)
tests/         Unit, brownfield pre-flight, Tailscale, Compose, host hardening, and backup recovery tests
ADR.md         Architecture Decision Record
CHANGELOG.md   Release history
CONTRIBUTING.md Contribution & testing guide
```

License: **[MIT](LICENSE)**
