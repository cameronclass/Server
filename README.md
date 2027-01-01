<div align="center">

# serverup

**Set up a hardened Linux VPS with one self-updating hosting platform, AI agents, or both — from one plain-language CLI.**

English · [Русский](README.ru.md)

[![Checks](https://github.com/cameronclass/Server/actions/workflows/check.yml/badge.svg)](https://github.com/cameronclass/Server/actions/workflows/check.yml)
![OS](https://img.shields.io/badge/OS-Ubuntu%2022%2F24%20%7C%20Debian%2012%2F13-blue)
![Deps](https://img.shields.io/badge/CLI-Python%203%20stdlib%20(zero%20deps)-2ea44f)
![License](https://img.shields.io/badge/License-MIT-gray)

</div>

---

## Quick Start

Log in to your VPS as `root` (or with `sudo`) and run (always installs the latest version):

```bash
curl -fsSL https://raw.githubusercontent.com/cameronclass/Server/main/install.sh | sudo bash
```

Manage **multiple servers from your Mac or Linux PC**:

```bash
curl -fsSL https://raw.githubusercontent.com/cameronclass/Server/main/install.sh | bash
```

Reopen anytime with `sudo serverup` (VPS) or `serverup` (PC).

---

## How It Works

```text
┌  serverup v5.2.2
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
│         Security, clean terminal, ~/Server & projects folder, one hosting platform.
│    3. AI agents server
│         Security, clean terminal, projects, AI tools, phone apps, voice & RAM guard.
│    4. Everything together (hosting + AI agents)
│         Security, clean terminal, all folders, one hosting platform and AI agents.
```

1. **Language + Server Passport + Brownfield Pre-Flight** — chooses `English` / `Русский`, displays a zero-dep hardware passport, and checks existing services (busy ports, `nginx`/`apache2`/`caddy`, running Docker containers, `firewalld`/`nftables`, custom SSH configs, Btrfs/LXC) BEFORE changing anything.
2. **Role** — stop at basic security, or add a hosting platform, AI agents, or both.
3. **Flexible SSH & Firewall** — GitHub keys, 30s local key guide, Zero-Trust Tailscale SSH, or reinforced password login; optional custom SSH port with dual-port staging; `UFW + DOCKER-USER` IPv4/IPv6 hardening; native `Fail2Ban` (default) or opt-in `CrowdSec`.
4. **One Hosting Platform, Zero Manual Bloat** — pick ONE official platform (**Openship** default, **Dokploy**, **Coolify**, **Caddy**, or **Clean Docker**). Databases, backups, monitoring, S3, mail, and app templates live inside your chosen platform's dashboard — no hand-rolled duplicate containers to maintain.
5. **Clean home layout** — immutable code lives in `/opt/serverup`; your config & credentials live in `~/Server`, code repositories in `~/Github` (or `~/Gitlab` / `~/Projects` / custom), and shared agent skills are managed via SkillShare.

---

## Hosting Platforms (Choose One)

| Platform | Best for | Idle RAM | How `serverup` manages it |
|---|---|---|---|
| **Openship** *(default)* | All-in-one apps, DBs, built-in mail, backups & MCP | ~350 MB | Official SHA256-verified installer (`get.openship.io`), instant free `<IP>.sslip.io` HTTPS or custom domain, native `openship update`, `openship --json status`, `openship reset-admin-password` |
| **Dokploy** | Popular open-source Heroku/Vercel PaaS | ~450 MB | Official installer; Swarm bound to `127.0.0.1`; panel `:3000` closed publicly by default |
| **Coolify** | Full self-hosted PaaS (4 GB+ VPS) | ~1.2 GB | Official installer + isolated `coolify-ssh` user (keeps `PermitRootLogin no`); panel `:8000` closed publicly |
| **Caddy + Docker** | Tiny 1–2 GB VPS & custom Compose apps | ~20 MB | Minimal `compose.yml` (`stack/caddy.yml`) with auto-HTTPS (`~/Server/caddy/sites/*.caddy`) |
| **Clean Docker** | Custom containers without web panels | ~150 MB | Hardened OS + Docker + Compose; ports `80`/`443` remain closed |

- **No domain yet?** Openship's `*.opsh.io` subdomains require Openship Cloud. For standalone VPS hosts, `serverup` offers an instant free `<IP>.sslip.io` HTTPS address (with automatic `<IP>.nip.io` retry on Let's Encrypt rate limits) so you can open the dashboard in your browser immediately and switch to your own domain anytime in **Hosting platform -> Change Openship domain**.
- **Built-in mail ready:** Openship includes a full mail server; toggle TCP ports `25/465/587/993/4190` cleanly in **Settings -> Security & SSH** whenever you need them.
- **Zero-data-loss switching:** **Hosting platform -> Switch hosting platform** stops the old platform without deleting volumes, verifies free ports, and automatically rolls back if startup fails.
- **Tailscale is strictly opt-in:** normal public HTTPS works without Tailscale. If you choose to connect Tailscale in **Add or remove features -> Tailscale**, you can toggle private `*.ts.net` HTTPS links (`tailscale serve`) for loopback panels and 24/7 AI services without ever opening public ports or Funnel.

---

## AI Agents Hub & Clean Terminal

| Layer | Tools | Purpose |
|---|---|---|
| **Terminal Coding Agents** | Claude Code, OpenAI Codex, Antigravity CLI (`agy`), OpenCode, [OMP](https://github.com/can1357/oh-my-pi), [Command Code](https://commandcode.ai) | Code, refactor & debug directly in your projects |
| **Desktop, Phone & Web Shells** | [T3 Code](https://github.com/pingdotgg/t3code), [Paseo](https://github.com/getpaseo/paseo), [Orca](https://github.com/stablyai/orca) | 100% free open-source apps on Mac, Windows, Linux, iOS, Android & web with guided pairing plus 1-click password-protected HTTPS subdomains (`paseo.` / `t3.`) |
| **Voice & Models Hub** | [Speaches](https://github.com/speaches-ai/speaches) (`127.0.0.1:8766`, Docker) or [TinyASR](https://github.com/dkaraush/tinyasr) (`127.0.0.1:8765`, ~100 MB) | Independent menu: 1-click HTTPS Web UI & Bearer `/v1` API (`voice.<IP>.sslip.io` or custom subdomain), download/delete Whisper/Kokoro/Piper models, switch active Paseo model in 1 click |
| **Shared Skills & Rules** | [SkillShare](https://github.com/runkids/skillshare) | Independent menu: GitHub skills/rules repo hub and 1-click password-protected HTTPS Web UI (`skills.<IP>.sslip.io` or custom subdomain), saved in **My links & passwords** |

- Installs Node.js 22 LTS, `uv`, GitHub CLI (`gh`), `jq`, and `ripgrep`.
- Scales `systemd` user-slice limits + `earlyoom` to your exact VPS RAM (keeping ~500 MB free for OS & SSH).
- Optional minimal terminal: `zsh` + `Starship` + autosuggestions + syntax highlighting + [lazyssh](https://github.com/Adembc/lazyssh) (interactive SSH picker), live Nerd Font check, and optional Server Passport MOTD.

---

## PC Fleet Mode & Day-2 Operations

- **From your Mac / Linux PC (`serverup`):** onboard fresh VPS hosts with your local `~/.ssh/id_ed25519` key (no GitHub account required), GitHub keys, or password mode; add existing VPS hosts without re-onboarding; run remote `status`, `doctor`, `update`, `panel`, `ssh`, local port tunnels (`ssh -N -L`), or build-and-push Docker images.
- **Day-2 Security (`sudo serverup` -> Settings -> Security & SSH):** switch `Fail2Ban` <-> `CrowdSec`, safely change SSH port with dual-port verification (re-syncs Openship/Coolify SSH bridges automatically), toggle mail ports (`25/465/587/993/4190`), or toggle the SSH MOTD banner.
- **One-command update (`sudo serverup update`):** updates `serverup` to the latest version and automatically applies OS & SSH security updates when changed (keeps `~/Server` and projects untouched; add `--code-only` for CLI code only).
- **Full GitHub & Git access (`sudo serverup github`):** signs in via 20-second GitHub device code (`gh`), creates and uploads a dedicated per-server SSH key automatically, enables both SSH & HTTPS Git clone/push, and sets your Git commit name & noreply email (manual write SSH key and read-only Deploy Key are also included).
- **Private SSH Server Fleet (`serverup fleet`):** links your own private GitHub repository (`servers.conf` + `keys/*.pub` — zero private keys ever leave a host), registers each server under your chosen shortcut (`ssh vps-1`, `ssh prod-eu`), syncs authorized fleet public keys inside a safe fenced block, and keeps all servers updated automatically once a day (plus manual sync anytime).
- **Direct CLI commands:** `sudo serverup --onboard --engine openship --domain server.example.org --non-interactive`, `sudo serverup status`, `sudo serverup doctor`, `sudo serverup urls`, `sudo serverup report`, `sudo serverup github`, `sudo serverup update`.
- **Safe on dirty hosts:** preserves pre-existing user Docker container ports (`DOCKER_USER_EXTRA_PORTS`), respects external firewalls (`firewalld`/`nftables`), refuses silent takeover of legacy v4 Openship containers/volumes, and scopes Docker hygiene strictly to `serverup` containers.

---

## Repository Structure

```text
cli/             Bilingual pure-stdlib CLI (preflight, engines, tailscale, security, agents, remote)
system/          Host scripts (ssh.sh, harden.sh, docker.sh, engines.sh, shell.sh, agents.sh)
stack/caddy.yml  Minimal Caddy Compose stack (used only for Caddy + Docker engine)
tests/           Unit, pre-flight, Tailscale, Compose, and host hardening tests
ADR.md           Architecture Decision Record
CHANGELOG.md     Release history
CONTRIBUTING.md  Contribution & testing guide
```

License: **[MIT](LICENSE)**
