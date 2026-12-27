# serverup — Task Recipes

> [Русский](GUIDE.ru.md) · [Quick Start](README.md)

Every task below runs from `sudo serverup` on the VPS (or `serverup` → your server on PC).

## 1. Put your public SSH key on GitHub (once)

1. Generate a key if needed: `ssh-keygen -t ed25519`.
2. Copy `~/.ssh/id_ed25519.pub` (never the private key without `.pub`) to [GitHub SSH keys](https://github.com/settings/keys).
3. GitHub exposes it at `https://github.com/<username>.keys`, which `serverup` imports automatically on every new VPS.

## 2. Switch from `sslip.io` to your own domain

1. At your DNS provider, point `* → <VPS_IP>` (plus `@ → <VPS_IP>` for a root domain).
2. Open `serverup` → **Domain** → enter the new domain.
3. `serverup` updates `.env`, restarts services, and issues one SAN SSL certificate for all subdomains.

## 3. Switch admin login to FaceID / TouchID (Passkeys)

Admin panels start with an auto-generated password in Tinyauth (saved in `credentials/admin-panel.env`). Pocket ID stays off until needed.

1. Open `serverup` → **Passkeys / FaceID & TouchID**.
2. Open `https://auth.<domain>/setup`, register your Passkey, and create an OIDC client named `Tinyauth` with callback `https://login.<domain>/api/oauth/callback/pocketid`.
3. Paste `Client ID` and `Client Secret` into the CLI prompt and confirm removing the temporary password.

## 4. Connect an app to PostgreSQL, Valkey, and S3

1. Create an isolated DB: `serverup` → **Create isolated PostgreSQL database** → credentials save to `credentials/<name>.env` (`chmod 600`).
2. Create an S3 bucket: `serverup` → **Create RustFS S3 bucket**, then create a scoped IAM key at `https://s3-console.<domain>`.
3. Attach your app container to external network `data-app`:
   - PostgreSQL: `data-postgres:5432`
   - Valkey: `data-valkey:6379`
   - RustFS S3: `http://rustfs:9000`

## 5. Backups and isolated restore

- Database UI (`https://backup.<domain>`): connect `postgres:5432` and pick an **external** target (R2, B2, S3, Drive, SFTP) — never local `s3.<domain>`.
- Encrypted nightly backups (`backup-cli`): `serverup` → **Backups & restore** → configure external S3 or SSH. Copy `/opt/serverup/.age-identity` off the VPS; without it, archives cannot be decrypted.
- Restore unpacks into a new `--network none` container and never touches live databases.

## 6. Mail (custom domain + open port 25 required)

1. Enable `mail` in `serverup` → **Modules**.
2. Finish setup at `https://mail.<domain>`, add the `MX`, `SPF`, `DKIM`, `DMARC` records Stalwart shows, and set `PTR` at your hoster.
3. Run `serverup` → **Mail: enable Bulwark Lite webmail** → webmail opens at `https://mail.<domain>/webmail/`.

## 7. Build heavy apps on your PC

On your PC, run `serverup` → **Build & ship local Docker image over SSH**. The image builds locally and streams to the VPS over SSH with zero CI minutes.

## 8. Check health or share a safe report

- `sudo serverup doctor` — checks UFW, boot service, kernel `DOCKER-USER`, IPS, Docker, and active modules.
- `sudo serverup report` — writes a `chmod 600` summary to `reports/` with zero IPs, domains, usernames, secrets, or logs.
