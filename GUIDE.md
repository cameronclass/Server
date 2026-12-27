# serverup — Complete Guide

> [Русская версия (GUIDE.ru.md)](GUIDE.ru.md)

Step-by-step reference for fresh Ubuntu 22.04/24.04 or Debian 12/13 VPS hosts (KVM, 2 vCPU / 4 GB RAM+).

---

## 1. One-Time Preparation (Your Computer)

1. Generate an SSH key if you do not have one yet:
   ```bash
   ssh-keygen -t ed25519
   ```
2. Add the **public** key (`~/.ssh/id_ed25519.pub` — never the private file!) to [GitHub SSH keys](https://github.com/settings/keys). GitHub publishes your public keys at `https://github.com/<username>.keys`.
3. Clone this repository and install the `serverup` CLI globally:
   ```bash
   git clone https://github.com/<your-org>/serverup.git
   cd serverup
   ./install.sh
   ```

---

## 2. Setting Up a New VPS

Run `serverup` from any directory on your computer and choose **`+ Set up a new server`**.

What happens step by step:
1. You enter the VPS IP, a short name for your list, admin username (`admin`), SSH port (`22`), and your GitHub username.
2. `serverup` opens one temporary OpenSSH `ControlMaster` connection to `root` (so the hoster password is asked once and never stored), uploads `/opt/serverup`, installs the CLI, creates `admin`, and imports your verified GitHub public keys.
3. Before disabling `root` or passwords, `serverup` opens a fresh key-only SSH login as `admin` and verifies the exact `Accepted publickey` entry in the server's journal/auth log.
4. Once SSH is hardened, `serverup` launches the interactive onboarding menu on the VPS:
   - Pick **App Server**, **Base VPS (no domain)**, **Full Server**, or **Custom** checkboxes.
   - Pick optional add-ons (Tailscale, WireGuard, GOST proxy, encrypted backups, mail, Beszel agent).
   - Pick browser access: **instant free `1-2-3-4.sslip.io`** (auto-falls back to `nip.io` if Let's Encrypt rate-limits `sslip.io`) or **your own domain / DuckDNS**.
5. At completion, save the generated Tinyauth admin gate password from the summary card into your password manager.

---

## 3. Switching From Temporary `sslip.io` to Your Own Domain

Whenever you are ready to attach a real domain (e.g. `vps1.yourdomain.com` or `yourdomain.com`):
1. At your registrar or Cloudflare, add a wildcard DNS A-record: `*  →  <VPS_IP>` (and `@  →  <VPS_IP>` if using a root domain).
2. Run `serverup` → select your server → **Domain** → enter the new domain.
3. `serverup` updates `.env`, restarts services with the new URLs, and issues one clean SAN SSL certificate for all active subdomains.

---

## 4. Upgrading Admin Login to Passkeys (FaceID / TouchID)

By default, all admin panels (`db.`, `backup.`, `s3-console.`, `monitor.`, `logs.`, `updates.`, `vpn.`) work immediately with the auto-generated Tinyauth password, and Pocket ID stays off to save RAM.

To upgrade to Passkeys:
1. Run `serverup` → select your server → **Passkeys / FaceID & TouchID (Pocket ID)**.
2. `serverup` starts Pocket ID and issues SSL for `https://auth.<domain>`.
3. Open `https://auth.<domain>/setup`, register your Passkey, and create an OIDC Client (`Tinyauth`) with the Callback URL printed by the CLI (`https://login.<domain>/api/oauth/callback/pocketid`).
4. Paste `Client ID` and `Client Secret` back into the CLI prompt and confirm disabling the temporary password.

---

## 5. Connecting Your Apps to Shared PostgreSQL, Valkey & S3

1. Create an isolated PostgreSQL 18 database and role:
   - Run `serverup` → **Create isolated PostgreSQL database** → enter a name (e.g. `my_shop`).
   - Connection string is saved in `/opt/serverup/credentials/my_shop.env` (`chmod 600`).
2. Create an S3 bucket in RustFS:
   - Run `serverup` → **Create RustFS S3 bucket** → enter a bucket name (e.g. `media`).
   - Open `https://s3-console.<domain>` to create a bucket-scoped IAM key for your app.
3. Attach your application container to the external Docker network **`data-app`**:
   ```yaml
   services:
     app:
       image: your-app:latest
       networks: [default, data-app]
   networks:
     data-app:
       external: true
   ```
   Inside `data-app`, your app reaches PostgreSQL at `data-postgres:5432`, Valkey at `data-valkey:6379`, and RustFS at `http://rustfs:9000`.

---

## 6. Backups & Non-Destructive Recovery

- **Database UI (`https://backup.<domain>` — Databasus):** Connect PostgreSQL (`host: postgres`, `port: 5432`, credentials from `.env`) and add an **external** destination (Cloudflare R2, Backblaze B2, S3, Google Drive, SFTP). Never store backups on local `s3.<domain>` on the same disk.
- **Full Encrypted DR (`backup-cli`):**
  - Open `serverup` → **Backups & restore** → configure an external S3 bucket or remote SSH server (+ optional Telegram alerts).
  - Copy `/opt/serverup/.age-identity` to a safe place off the VPS — archives cannot be decrypted without it.
  - Restore tests unpack into a brand-new isolated container with `--network none`, leaving live databases untouched.

---

## 7. Mail (Stalwart + Bulwark Lite)

Mail requires a custom domain and open outbound port 25:
1. Enable `mail` via `serverup` → **Modules**.
2. Open `https://mail.<domain>`, finish the initial setup, and add the DNS records (`MX`, `SPF`, `DKIM`, `DMARC`) shown by Stalwart plus `PTR` (rDNS) at your VPS hoster.
3. Run `serverup` → **Mail: enable Bulwark Lite webmail** to activate webmail at `https://mail.<domain>/webmail/` (0 MB extra RAM).

---

## 8. Building Heavy Projects on Your PC (Optional)

By default, Openship builds directly on the VPS (supported by `zram` + 2 GB swap). For heavy Rust/Next.js monorepos, run `serverup` on your PC → **Build & ship local Docker image over SSH** — builds on your computer's CPU/RAM and streams the compressed image directly to the VPS over SSH without GitHub Actions or external registries.

---

## 9. Diagnostics & Redacted Support Reports

- **Live health check:** `serverup` → **Health check** (or `sudo serverup doctor`) checks UFW, boot persistence, kernel `DOCKER-USER` rules, IPS, Docker, and every active module.
- **Redacted report:** `serverup` → **Health check → Generate redacted report** (or `sudo serverup report`) writes a `chmod 600` summary to `reports/` with **zero IPs, domains, usernames, keys, or raw logs** — safe to share in issues or chats.
