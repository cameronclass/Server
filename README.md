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

Log in to your new VPS as `root` and run one command:

```bash
curl -fsSL https://raw.githubusercontent.com/cameronclass/Server/main/install.sh | sudo bash
```

> Minimal image without `curl`? Run `apt update && apt install -y curl` first. Everything else (`git`, `python3`, `ca-certificates`) is installed automatically.

Manage **multiple servers from your Mac or Linux PC**? Install once locally:

```bash
curl -fsSL https://raw.githubusercontent.com/cameronclass/Server/main/install.sh | bash
```

Reopen the menu anytime with `sudo serverup` (on the VPS) or `serverup` (on your PC).

---

## How It Works

```text
┌  serverup v4.1.0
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

1. **Language + Server Passport** — picks `English` / `Русский`, displays an instant zero-dependency hardware passport, and offers an optional VPS speed test (`bench.sh` ~30s or `YABS` ~3m, skipped by default).
2. **Role** — stop at basic security, or include hosting, AI agents, or both. You only see questions relevant to your choice.
3. **Flexible SSH & IPS** — choose GitHub keys, a 30-second key creation guide, Zero-Trust Tailscale SSH (hides port 22 after verification), or reinforced password login; optional custom SSH port with dual-port staging, optional password-protected `sudo`, modern `ssh-audit` cryptography, and native `Fail2Ban` (default) or opt-in `CrowdSec`.
4. **Clean home layout** — program code stays in `/opt/serverup`; your data lives in `~/Server`, repositories in your chosen folder (`~/Github`, `~/Gitlab`, `~/Projects`, or custom), and optional skills/rules in `~/Workspace`. Updating `serverup` never touches your files.
5. **Done card** — prints every URL, password, and exact launch command so you know what to open next.

---

## What's Included

### Clean Terminal & MOTD (Optional)

- `zsh` + `Starship` + `zsh-autosuggestions` + `zsh-syntax-highlighting` (~15 MB, zero extra bloat).
- Live 2-second Nerd Font glyph check before choosing crisp Nerd Font icons (zero color emojis) vs universal plain-geometric symbols (`◆`, `❯`).
- Optional clean SSH welcome banner (MOTD) replacing Ubuntu MOTD clutter with the zero-dependency Server Passport.
- Recommended font on your computer: **JetBrainsMono Nerd Font** (`brew install --cask font-jetbrains-mono-nerd-font` on macOS).

### AI Agents Hub (Extensible 4-Layer Catalog)

| Layer | Tools | Purpose |
|---|---|---|
| **Terminal Coding Agents** | Claude Code, OpenAI Codex, OpenCode, Antigravity CLI (`agy` + `agy-swap`) | Code, refactor & debug directly in your projects |
| **Phone, Desktop & Web Apps** | [T3 Code](https://github.com/pingdotgg/t3code) (macOS, Windows, iOS, Android, web), Happy Coder | Control agents from your phone or desktop with diffs & alerts |
| **24/7 Messenger Assistants** | [Hermes Agent](https://github.com/NousResearch/hermes-agent), [OpenClaw](https://openclaw.ai) | Always-on assistants in Telegram, WhatsApp, Discord & Slack |
| **Skills, Rules & Savings** | [skillshare](https://github.com/runkids/skillshare), [RTK](https://github.com/rtk-ai/rtk), optional `~/Workspace` Git repo | One synced library across 45+ agents + 60–90% token compression |

- **Ready foundation:** installs Node.js 22 LTS, `uv` (fast Python/MCP runtime), GitHub CLI (`gh`), `jq`, and `ripgrep`.
- **Loopback 24/7 services & clean lifecycle:** toggle `systemd` services for T3 Code (`127.0.0.1:3773`), OpenCode (`127.0.0.1:4096`), OpenClaw (`loopback:18789`), and Hermes (`hermes gateway run`), check versions, or cleanly uninstall any tool without touching your data folders.
- **Automatic RAM guardrails:** scales a `systemd` user slice (`MemoryHigh` / `MemoryMax` / `CPUQuota`) + `earlyoom` to your exact VPS RAM, keeping ~500 MB free for OS and SSH so multi-agent sessions never freeze the machine.
- **Private by default:** remote UIs and 24/7 assistants never open public firewall ports; `serverup` offers `Tailscale` for safe private access from phone and laptop.

### Hosting Stack (Websites & Projects)

| Bundle | Best for | Idle RAM | Included |
|---|---|---|---|
| **Lite** | 2 GB RAM VPS *(auto-suggested)* | ~650 MB | Site deploy with HTTPS, shared login lock, PostgreSQL 18, Valkey 9, WhoDB, monitoring |
| **Standard** | 4 GB+ RAM VPS | ~1.0 GB | Lite + RustFS S3 file storage + Databasus web DB backups |
| **Maximum** | 4 GB+ with own mail & offsite DR | ~1.1 GB | Standard + Stalwart domain mail + nightly `age`-encrypted backups |
| **Clean Docker** | Custom Compose projects | ~300 MB | OS hardening + Docker + Compose only, no web panels |

Optional add-ons: `Tailscale`, `WireGuard VPN (wg-easy)`, `GOST v3 proxy`, `Pocket ID (FaceID / TouchID)`.

---

## Security Baseline

- **SSH:** 4 login modes (GitHub keys, 30s key creation guide, Tailscale Zero-Trust SSH, reinforced password), optional dual-port custom SSH staging (`sshd_config` + Ubuntu 24.04 `ssh.socket`), optional password-protected `sudo`, modern `ssh-audit` AEAD/EtM ciphers with conditional post-quantum KEX, live log verification, nested `Match` guard, automatic rollback.
- **Firewall:** UFW + `DOCKER-USER` chain (closes Docker's UFW bypass), boot conflict cleanup, verified directly in kernel `iptables`. Ports `80`/`443` stay closed unless hosting is enabled.
- **Intrusion Prevention & Audits:** Native `apt` `Fail2Ban` by default (zero third-party IPS repos) or opt-in `CrowdSec` with `DOCKER-USER` protection automatically synced after `ufw reload`, plus on-demand `Lynis` security audit (`Hardening Index X/100`).
- **Resilience & Least Privilege:** TCP BBR, `zram` + disk-checked 2 GB swap, `unattended-upgrades`, Docker log rotation, and isolated non-root execution for every AI tool, `uv`, `gh`, and `~/Workspace`.

---

## Everyday Tasks (Inside `sudo serverup`)

<details>
<summary><b>Update serverup without touching your data</b></summary>

Run `sudo serverup update` (or **Settings -> Update serverup**). Only `/opt/serverup` updates; `~/Server`, `~/Github`, and `~/Workspace` stay untouched.

</details>

<details>
<summary><b>Switch from temporary <code>sslip.io</code> to your own domain</b></summary>

1. Add DNS A-records at your registrar or Cloudflare: `@` and `*` -> `<VPS_IP>`.
2. Open `sudo serverup` -> **Websites, databases & files** -> **Switch domain**.

</details>

<details>
<summary><b>Upgrade admin panels to FaceID / TouchID (Pocket ID)</b></summary>

Open `sudo serverup` -> **Websites, databases & files** -> **Enable FaceID / TouchID login**, create your passkey at `https://auth.<domain>/setup`, and paste the OIDC credentials when prompted.

</details>

<details>
<summary><b>Connect a project to PostgreSQL, Valkey & S3 file storage</b></summary>

1. `sudo serverup` -> **Websites, databases & files** -> **Create a database** (saves `DATABASE_URL` to `~/Server/credentials/<name>.env`, `chmod 600`).
2. Attach your container to external Docker network `data-app`: `data-postgres:5432`, `data-valkey:6379`, `http://rustfs:9000`.

</details>

<details>
<summary><b>Health check, safe support report & local PC Docker builds</b></summary>

- `sudo serverup doctor` — verifies firewall, kernel `DOCKER-USER`, IPS, shell, RAM guardrails, and active services.
- `sudo serverup report` — saves a `chmod 600` summary in `~/Server/reports/` with zero IPs, domains, usernames, URLs, or secrets.
- On your PC: `serverup` -> **Build & push a local Docker app to a VPS** builds on your PC and streams straight over SSH.

</details>

---

## Repository Structure

```text
cli/       Bilingual CLI + extensible AI/web catalog (pure Python 3 stdlib)
system/    Host scripts (ssh.sh, harden.sh, shell.sh, agents.sh, docker.sh, routes.sh)
stack/     Modular Docker Compose stacks + backup/restore scripts
tests/     CLI, catalog, security regression, compose, and backup recovery tests
ADR.md     Architecture Decision Record capturing v4 design decisions
```

License: **[MIT](LICENSE)**
