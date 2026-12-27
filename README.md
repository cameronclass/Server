<div align="center">

# serverup

**Turn a fresh Linux VPS into a hardened, self-hosted server in 5 minutes — from one interactive CLI.**

English · [Русский](README.ru.md)

[![Checks](https://github.com/cameronclass/Server/actions/workflows/check.yml/badge.svg)](https://github.com/cameronclass/Server/actions/workflows/check.yml)
![OS](https://img.shields.io/badge/OS-Ubuntu%2022%2F24%20%7C%20Debian%2012%2F13-blue)
![Deps](https://img.shields.io/badge/CLI-Python%203%20stdlib%20(zero%20deps)-2ea44f)
![License](https://img.shields.io/badge/License-MIT-gray)

</div>

---

## Quick Start

Log in to your fresh VPS as `root` and run:

```bash
curl -fsSL https://raw.githubusercontent.com/cameronclass/Server/main/install.sh | sudo bash
```

> Minimal image without `curl`? Run `apt update && apt install -y curl` first. Everything else (`git`, `python3`, `ca-certificates`) is installed automatically.

Want to manage **multiple servers from your Mac or Linux PC**? Install once locally:

```bash
curl -fsSL https://raw.githubusercontent.com/cameronclass/Server/main/install.sh | bash
```

After setup, reopen the interactive menu anytime with `sudo serverup` (on the VPS) or `serverup` (on your PC).

---

## How It Works

```text
┌  serverup v3.0.0
│  ● SSH ── ◆ Stack ── ○ Domain ── ○ Apply
│
◇  Choose server type
│  ❯ 1. App Server  (4 GB+ RAM)
│         Openship, PG18, Valkey, WhoDB, RustFS S3, Databasus, monitoring (~1 GB)
│    2. Lite Server  (2 GB RAM)
│         Openship, PG18, Valkey, WhoDB, monitoring — skips RustFS & Databasus (~650 MB)
│    3. Base VPS  (no domain)
│         OS hardening, UFW/DOCKER-USER, BBR, zram, Docker only (~300 MB)
```

1. **Language (`EN` / `RU`)** — picked once and remembered.
2. **SSH lockdown** — creates `admin`, imports your public SSH keys from `github.com/<user>.keys`, verifies a real `Accepted publickey` login in the server logs, and only then disables `root` and password logins (auto-rollback if `sshd` fails).
3. **Stack & RAM check** — auto-detects server RAM (recommends `Lite` on 2 GB VPS), lets you pick a preset or toggle modules with checkboxes.
4. **Instant HTTPS** — pick a free zero-DNS domain (`1-2-3-4.sslip.io`, auto-fallback to `nip.io`), your own domain, or domainless `Base` mode. Issues one shared SAN Let's Encrypt certificate and prints a clean card with all URLs and the generated admin gate password.

---

## What's Included

### Presets

| Preset | Best for | Idle RAM | Included |
|---|---|---|---|
| **Base** | Bots, agents, VPN, clean Docker host | ~300 MB | OS hardening + UFW/`DOCKER-USER` + BBR + zram/swap + Reaction IPS + Docker |
| **Lite** | Small 2 GB RAM VPS | ~650 MB | Base + Openship + Tinyauth + PostgreSQL 18 + Valkey 9 + WhoDB + Monitoring |
| **App** *(default)* | 4 GB+ production web apps | ~1.0 GB | Lite + RustFS S3 + Databasus DB backups |
| **Full** | 4 GB+ with own mail & offsite DR | ~1.1 GB | App + Stalwart Mail + `age`-encrypted nightly backups |

### Modules

| Layer | Tool | Role | Typical RAM |
|---|---|---|---|
| **Deploy** | [Openship](https://github.com/oblien/openship) v2.1 | Git & Docker Compose PaaS + OpenResty Edge | ~460 MB |
| **Admin Gate** | [Tinyauth](https://github.com/steveiliop56/tinyauth) v5.2 | Shared login door for all admin panels (auto-password out of the box) | ~26 MB |
| **Passkeys** *(opt)* | [Pocket ID](https://github.com/pocket-id/pocket-id) v3.3 | Upgrade admin login to FaceID / TouchID | ~53 MB |
| **Data** | PostgreSQL 18 + Valkey 9 + WhoDB | Shared DB, Redis-compatible cache, 2-in-1 web UI | ~11–100 MB |
| **S3 Storage** | [RustFS](https://github.com/rustfs/rustfs) 1.1 | S3-compatible object storage + web console | ~176 MB |
| **Backups** | Databasus + `backup-cli` | DB backup UI + `age`-encrypted offsite S3/SSH & isolated `--network none` restore | ~150 MB / ~5 MB |
| **Monitoring** | Beszel + Dozzle + Cup | Metrics & Telegram alerts, live container logs, image update tracker | ~99 MB |
| **Mail** *(opt)* | Stalwart v1.3 + Bulwark Lite | Rust mail server + zero-RAM webmail at `/webmail/` *(custom domain)* | ~16 MB |
| **VPN / Proxy** *(opt)* | Tailscale, wg-easy v15, GOST v3 | Private mesh access, WireGuard UI, SOCKS5/HTTP proxy | ~15–35 MB |

---

## Security Baseline

- **SSH:** GitHub public keys validated with `ssh-keygen`, home directory permission fix, live `Accepted publickey` log proof, nested `Match` guard, automatic rollback.
- **Firewall:** UFW + `DOCKER-USER` chain (closes Docker's UFW bypass via `--ctorigdstport`), boot conflict cleanup, verified directly in kernel `iptables`.
- **Resilience:** TCP BBR, `zram` (35% `zstd`) + disk-checked 2 GB swap, `unattended-upgrades`, Rust `Reaction` IPS (~6 MB RAM, Fail2Ban fallback), Docker log rotation, weekly rollback-safe cache hygiene.
- **Network isolation:** Databases stay on internal Docker networks (`data-internal` / `data-app`); admin routes fail closed (`503`) if no login is configured.

---

## Everyday Tasks (All Inside `sudo serverup`)

<details>
<summary><b>Add your SSH public key to GitHub (one-time)</b></summary>

1. Create a key if you don't have one: `ssh-keygen -t ed25519`.
2. Add `~/.ssh/id_ed25519.pub` (never the private key without `.pub`) to [GitHub SSH keys](https://github.com/settings/keys).
3. GitHub publishes public keys at `https://github.com/<username>.keys`, which `serverup` imports automatically on every new VPS.

</details>

<details>
<summary><b>Switch from temporary <code>sslip.io</code> to your own domain</b></summary>

1. Add a wildcard DNS record at your registrar or Cloudflare: `* → <VPS_IP>` (and `@ → <VPS_IP>` for a root domain).
2. Run `sudo serverup` → **Domain** → enter your domain.
3. `serverup` updates `.env`, restarts containers with new URLs, and issues one SAN SSL certificate.

</details>

<details>
<summary><b>Upgrade admin login to FaceID / TouchID (Passkeys)</b></summary>

1. Run `sudo serverup` → **Passkeys / FaceID & TouchID**.
2. Open `https://auth.<domain>/setup`, register a Passkey, and create an OIDC client `Tinyauth` with callback `https://login.<domain>/api/oauth/callback/pocketid`.
3. Paste `Client ID` and `Client Secret` into the CLI prompt and confirm disabling the temporary password.

</details>

<details>
<summary><b>Connect your app to shared PostgreSQL, Valkey, and RustFS S3</b></summary>

1. Create an isolated DB: `sudo serverup` → **Create isolated PostgreSQL database** (saves `DATABASE_URL` to `credentials/<name>.env`, `chmod 600`).
2. Create an S3 bucket: `sudo serverup` → **Create RustFS S3 bucket**, then create a bucket-scoped IAM key in `https://s3-console.<domain>`.
3. Attach your app container to external network `data-app`:
   - PostgreSQL: `data-postgres:5432`
   - Valkey: `data-valkey:6379`
   - RustFS S3: `http://rustfs:9000`

</details>

<details>
<summary><b>Backups, isolated restore, and mail</b></summary>

- **DB backups (`https://backup.<domain>`):** connect `postgres:5432` and send copies to an **external** target (Cloudflare R2, B2, S3, Google Drive, SFTP) — never local `s3.<domain>`.
- **Full encrypted backups (`backup-cli`):** `sudo serverup` → **Backups & restore**. Copy `/opt/serverup/.age-identity` off the VPS — archives cannot be decrypted without it. Restore always runs in an isolated `--network none` container.
- **Mail (`mail`):** enable via **Modules** (requires a custom domain and open port 25), configure DNS (`MX`, `SPF`, `DKIM`, `DMARC`, `PTR`), then enable `/webmail/` via **Mail: enable Bulwark Lite webmail**.

</details>

<details>
<summary><b>Health checks, redacted report, and local PC image builds</b></summary>

- `sudo serverup doctor` — verifies UFW, boot persistence, kernel `DOCKER-USER`, IPS, Docker, and every active module.
- `sudo serverup report` — saves a `chmod 600` summary in `reports/` with zero IPs, domains, usernames, keys, or logs.
- **Heavy project builds:** run `serverup` on your PC → **Build & ship local Docker image over SSH** (builds on your PC's CPU/RAM and streams straight to the VPS with zero CI minutes).

</details>

---

## Repository Structure

```text
cli/       Bilingual interactive CLI (pure Python 3 stdlib, zero external deps)
system/    4 host scripts (ssh.sh, harden.sh, docker.sh, routes.sh)
stack/     8 modular Docker Compose stacks + custom Dockerfiles & DR backup scripts
tests/     CLI, compose, security regression, and isolated PG18/Valkey9 recovery tests
```

License: **[MIT](LICENSE)**
