# serverup

> [Русский](README.ru.md) · [Guide](GUIDE.md)

Sets up a fresh Ubuntu 22.04/24.04 or Debian 12/13 VPS in 5 minutes from one interactive CLI (`EN` / `RU`, pure Python 3, zero dependencies).

## Start directly on a new VPS

Log in as `root` and run:

```bash
curl -fsSL https://raw.githubusercontent.com/cameronclass/Server/main/install.sh | sudo bash
```

*(Minimal image without `curl`? Run `apt update && apt install -y curl` first. The installer handles `git`, `python3`, and `ca-certificates` automatically and opens the wizard right away.)*

Follow the wizard screens:
1. Pick a language (`English` / `Русский`).
2. Pick a preset or toggle modules with checkboxes:
   - `App Server` (4 GB+ RAM) — Openship deploy UI, PostgreSQL 18, Valkey 9, WhoDB, RustFS S3, Databasus backups, Beszel/Dozzle/Cup monitoring (~1 GB RAM).
   - `Lite Server` (2 GB RAM) — Openship, PostgreSQL 18, Valkey 9, WhoDB, and monitoring (~650 MB RAM, auto-suggested on 2 GB hosts).
   - `Base VPS` — OS hardening and Docker only, no domain needed (~300 MB RAM).
   - `Full` — App Server plus Stalwart Mail and nightly `age`-encrypted backups.
3. Pick browser access: instant free IP domain (`1-2-3-4.sslip.io`, zero DNS setup) or your own domain.

At the end, save the links and the generated admin gate password shown on screen. Reopen the menu anytime with:

```bash
sudo serverup
```

## Start from your PC (for multiple servers)

Install `serverup` once on macOS or Linux:

```bash
curl -fsSL https://raw.githubusercontent.com/cameronclass/Server/main/install.sh | bash
```

Pick `+ Set up a new server`. The CLI creates `admin`, imports your public keys from GitHub, proves key login in server logs, disables `root` and passwords, uploads `/opt/serverup`, and opens the wizard on the VPS.

## What is configured out of the box

- SSH: GitHub public keys only; `root` and password logins disabled after live log proof.
- Firewall: UFW + `DOCKER-USER` chain (containers cannot expose ports past UFW), verified in kernel `iptables`.
- Memory & network: `zram` + 2 GB swap (checks free disk first), TCP BBR, `Reaction` IPS (~6 MB RAM, Fail2Ban fallback).
- Operations: weekly rollback-safe Docker cleanup, `sudo serverup doctor`, and secret-free `sudo serverup report`.

Task recipes (custom domain, Passkeys, app databases, mail, backups): [GUIDE.md](GUIDE.md) · License: [MIT](LICENSE).
