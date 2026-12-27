# serverup

> [Русская версия (README.ru.md)](README.ru.md) · [Full Guide (GUIDE.md)](GUIDE.md)

**serverup** is a minimalist, bilingual (`EN` / `RU`), zero-dependency CLI for turning a brand-new Linux VPS (Ubuntu 22.04/24.04, Debian 12/13; 2 vCPU / 4 GB RAM+) into a hardened, ready-to-use server in minutes.

One command works both on your **Mac / Linux PC** (to manage all your servers and onboard new ones over SSH) and directly on every **VPS**.

---

## Quick Start (3 Steps)

### 1. Install `serverup` on your computer (once)

Make sure your public SSH key is added to [GitHub SSH keys](https://github.com/settings/keys).

```bash
git clone https://github.com/<your-org>/serverup.git
cd serverup
./install.sh
```

### 2. Run `serverup` from any directory

```bash
serverup
```

Pick your language (`English` / `Русский`), select **`+ Set up a new server`**, and follow the guided steps:
1. Enter the VPS IP address from your hoster and your GitHub username.
2. Enter the hoster's `root` password **once** — `serverup` creates `admin`, imports your public keys from `https://github.com/<user>.keys`, proves live key login against the server auth logs, disables `root` and password logins safely, and uploads the stack.
3. Choose a server preset (or toggle modules with checkboxes):
   - **App Server (default)** — Openship PaaS, Tinyauth admin gate, PostgreSQL 18, Valkey 9, WhoDB, RustFS S3, Databasus backups, Beszel + Dozzle + Cup monitoring.
   - **Base VPS (no domain)** — OS hardening + Docker only (ideal for bots, agents, or VPN).
   - **Full Server** — App Server + Stalwart Mail (with Bulwark webmail) + `age`-encrypted nightly backups.
4. Choose browser access:
   - **Instant free domain (`1-2-3-4.sslip.io`, auto-fallback to `nip.io`)** — works immediately with zero DNS setup and a single SAN Let's Encrypt certificate.
   - **Your own domain or DuckDNS** — switch anytime later from the menu.

### 3. Open your server

At the end, `serverup` prints a clean card with all HTTPS links and an auto-generated admin gate password. Anytime later, run `serverup` on your PC (or `sudo serverup` on the VPS) to switch domains, upgrade admin login to **Passkeys (FaceID / TouchID)**, create isolated PostgreSQL databases, create S3 buckets, run backups, or generate a redacted diagnostic report.

---

## Direct VPS Setup (Without a PC)

If you are on a phone or hoster web console, log into the fresh VPS as `root`:

```bash
apt-get update && apt-get install -y git python3 curl ca-certificates
git clone https://github.com/<your-org>/serverup.git /opt/serverup
cd /opt/serverup && sudo ./install.sh && sudo serverup
```

---

## Built-in Security Baseline

- **SSH hardening:** GitHub public key import with format & fingerprint checks, home permission repair, log-verified `Accepted publickey` session proof, nested `Match` guard, automatic rollback on reload error.
- **Firewall (`UFW + DOCKER-USER`):** Multi-source SSH port discovery (`$SSH_CONNECTION` + `ss` + `sshd -T` + `ssh.socket`), boot conflict cleanup, closes Docker's UFW bypass via pre-DNAT `--ctorigdstport` rules, verified directly in kernel `iptables`.
- **Small-VPS resilience:** TCP BBR, `zram` (35% `zstd`) + disk-checked 2 GB swap, `unattended-upgrades`, Rust `Reaction` IPS (~6 MiB RAM, Fail2Ban fallback), Docker log rotation, weekly rollback-safe cache hygiene.
- **Segmented networks & DR backups:** Databases stay on internal networks; admin panels sit behind Tinyauth (fail-closed `503` if unconfigured); optional `age`-encrypted offsite S3/SSH backups with isolated `--network none` restore.

---

## Repository Structure

```text
cli/       Bilingual interactive CLI (pure Python 3 stdlib, zero external deps)
system/    4 host scripts (ssh.sh, harden.sh, docker.sh, routes.sh)
stack/     8 modular Docker Compose stacks (Openship, SSO, Data, S3, Backups, Monitoring, Mail, VPN)
tests/     Unit, compose, security regression, and isolated recovery tests
```

Full documentation: **[GUIDE.md](GUIDE.md)** · License: **[MIT](LICENSE)**.
