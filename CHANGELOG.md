# Changelog

All notable changes to `serverup` are documented in this file.

## [5.8.1] - 2027-01-01

### Improved
- **Compact 1-line AI tool picker & clean AI menu (`cli/ui.py`, `cli/catalog.py`, `cli/agents.py`, `cli/i18n.py`):** stripped verbose multi-line descriptions and parentheses from all AI agents, remote shells, TinyASR, assistants, and hosting platforms; `ui.multiselect` now aligns short tags into a clean 2-column single-line list; AI menu shows live `●`/`○` indicators (tool counts, active 24/7 services, Workspace state) and hides irrelevant actions; AI tool installation now streams live progress (`0-100%` + active output line).

## [5.8.0] - 2027-01-01

### Improved
- **Anti-hang protection & persistent error logs (`cli/ui.py`, `cli/engines.py`):** closed `stdin` (`DEVNULL`) on all background/progress commands so upstream installers can never silently freeze waiting for input, added a live stall hint (`Ctrl+C to cancel`) + 5-min idle / 15-min total timeout watchdog, and automatically save full failure output to `~/Server/logs/serverup-last-error.log`.
- **No-domain local/Tailscale Openship option (`cli/engines.py`, `cli/onboard.py`, `cli/i18n.py`):** added an explicit **No domain · local / Tailscale only** option alongside `sslip.io` and custom domains for faster setup with zero Let's Encrypt dependency.

## [5.7.3] - 2027-01-01

### Improved
- **Clean hosting platform install & live step progress (`cli/engines.py`, `cli/onboard.py`, `cli/i18n.py`):** never shows raw `none` or `[active]` tags (uses colored `●`/`○` dots and asks «Install Openship now?» on fresh installs), replaces the blind single outer spinner with live per-step progress (`Docker` -> `Firewall` -> `Openship` downloading & starting), skips redundant `apt upgrade` during firewall sync, and immediately displays the Access Card (HTTPS URL, login email, and generated password) right when installation finishes.

## [5.7.2] - 2027-01-01

### Added
- **Day-2 SSH lockdown control (`cli/security.py`):** **Settings -> Security & SSH** now shows live SSH status (`root open — lock down`, `key only, root disabled`, or `password, root disabled`) and lets you close `root` & password login cleanly in one click if SSH locking was skipped during initial setup.

## [5.7.1] - 2027-01-01

### Improved
- **Fast smart `serverup update` (`cli/menus.py`, `cli/main.py`):** compares SHA-256 hashes of `system/harden.sh`, `system/ssh.sh`, and `system/shell.sh` before and after updating — skips OS/firewall/SSH re-runs completely when only CLI/UI code changed (2-second updates), automatically applies only the system script that actually changed, and supports `serverup update --full` when you explicitly want to force an OS/security refresh.

## [5.7.0] - 2027-01-01

### Improved
- **Live status indicators (`●` green / `○` gray) across all menus (`cli/ui.py`, `cli/menus.py`, `cli/security.py`, `cli/main.py`, `cli/i18n.py`):** every toggleable or installable feature (hosting platform, AI agents count, terminal style, Tailscale + live IP, Security IPS/port, GitHub account, mail ports, SSH login passport) now displays a live colored status dot and concise active state directly in the menu — plus Tailscale appears in the dashboard passport when connected.

## [5.6.0] - 2027-01-01

### Improved
- **Detailed live Server Passport in `serverup` dashboard & SSH MOTD (`cli/sysinfo.py`, `cli/main.py`):** shows user, OS/virt, public IPv4, CPU + live load, RAM used/total + %, Disk used/total + free, uptime, SSH mode/port, IPS guard, active modules, and connected GitHub account inside one pixel-aligned box (fixed 1-char top-right border alignment in MOTD).
- **Truly clean SSH login (`system/shell.sh`, `cli/menus.py`):** disables ALL default Ubuntu MOTD noise scripts (`00-header`, `50-landscape-sysinfo`, `88-esm-announce`, `90-updates-available`, `91-release-upgrade`, etc.) leaving only the clean `serverup` passport, and automatically refreshes MOTD during `serverup update`.
- **Zero parenthetical clutter across all menus (`cli/i18n.py`):** stripped remaining noisy parenthetical hints from PC, remote, AI, and settings menus.

## [5.5.0] - 2027-01-01

### Improved
- **Live 0–100% progress & active status line (`cli/ui.py`, `cli/actions.py`):** long-running steps (system hardening, updates, Docker, shell, Lynis, `gh` install) now stream live compact progress (`[████░░░░░░] 40%` + active output line) under the spinner and settle into one clean line.
- **Run plain `serverup` without `sudo` (`cli/main.py`, `cli/menus.py`):** opening `serverup` works directly without `sudo`, elevating via `sudo` automatically only when you run an admin action (prompting for your sudo password right at that step if required).
- **State-aware GitHub hub (`cli/github.py`, `cli/menus.py`):** Settings shows the active account (`GitHub · @user`), and the GitHub menu displays current account status with add/switch/logout account controls.
- **Minimalist menus (`cli/i18n.py`, `cli/menus.py`, `cli/sysinfo.py`):** removed `YABS` (one-click `bench.sh` only), removed safe-report & timezone items from menus, and stripped noisy parenthetical hints from menu labels.

## [5.4.0] - 2027-01-01

### Added
- **Full GitHub & Git access hub (`cli/github.py`, `sudo serverup github`, Settings -> GitHub & Git access, and onboarding prompt):**
  - **Full GitHub access (20-sec browser device code):** installs official GitHub CLI (`gh`) if missing, signs in via `gh auth login --web` (compatible with Ubuntu's `gh 2.45+` and newer), generates a dedicated per-server `~/.ssh/id_ed25519` key (symlink-safe, `chmod 600`), pins GitHub's official Ed25519 host key, automatically uploads the key to GitHub (`gh ssh-key add`), enables both SSH (`git_protocol=ssh`) and HTTPS (`gh auth setup-git`) clone/push, auto-populates global Git `user.name` and `noreply` `user.email` from your GitHub profile, and verifies live SSH auth.
  - **Manual write SSH key (no GitHub token):** generates & displays the server key, configures Git commit identity, and verifies live SSH access.
  - **Read-only Deploy Key & live status check:** scoped single-repo pull key and one-click GitHub connection diagnostics.

## [5.3.0] - 2027-01-01

### Improved
- **Deeper VPS hardening (`system/harden.sh`, `system/ssh.sh`):** configures stronger SHA-512 password hashing rounds in `/etc/login.defs` (`AUTH-9230`, zero password-length restrictions), restricts `/boot/grub/grub.cfg` to `600`, disables unused legacy filesystems (`cramfs`/`freevxfs`/`jffs2`/`hfs`/`hfsplus`/`udf`), adds extra safe `sysctl` hardening (`bpf_jit_harden`, `randomize_va_space`, `secure_redirects`, `bootp_relay`), installs `debsums`, `apt-show-versions`, and bounded `auditd` (skipped safely inside containers), tightens SSH (`Compression no`, `PermitUserEnvironment no`, `UseDNS no`), and notifies clearly when `/var/run/reboot-required` is present after updates.
- **Clean Lynis audit summary (`cli/menus.py`):** filters cloud-VPS inapplicable corporate prompts (`BOOT-5122` GRUB password, `AUTH-9262` password-strength PAM, `AUTH-9282`/`AUTH-9286` forced password expiry) while keeping actionable security items (`KRNL-5830` reboot needed, vulnerable packages, real warnings) upfront.
- **Instant `Esc` + `q` exit (`cli/ui.py`, `cli/i18n.py`):** rewrote `_read_key()` with non-blocking `select()` so standalone `Esc` exits `serverup` cleanly on the first press alongside `q`/`й` across all menus, multiselects, and Yes/No prompts (without interfering with arrow keys or text inputs).
- **Streamlined Russian & English Security UX (`cli/i18n.py`, `cli/onboard.py`, `cli/actions.py`):** rewrote onboarding copy in plain human language, removed the redundant "Set up SSH?" confirmation when choosing **Basic security only**, localized the Plan Card and `doctor` health checks completely (adding live SSH root/key/port and auto-update status checks), and added a clear root-session exit reminder on the final Access Card.

## [5.2.4] - 2027-01-01

### Improved
- **One-command server update (`sudo serverup update`):** on configured VPS hosts, `sudo serverup update` (and **Settings -> Update serverup**) now updates `serverup` code AND automatically applies the latest OS updates, kernel/firewall hardening (`system/harden.sh`), and safely refreshes `serverup`-managed SSH hardening (preserving existing auth mode, port, and Tailscale settings; skipping externally managed SSH). Added `--code-only` flag to update CLI files without touching host settings.
- **Instant `q` exit from any choice prompt (`cli/ui.py`, `cli/main.py`, `cli/i18n.py`):** pressing `q` (or `й` on Russian layout) during any menu, list, multiselect, or Yes/No choice now exits `serverup` cleanly with code `0` (while typing `q` inside text/password input fields continues to work normally, and `Esc` still navigates back).

## [5.2.3] - 2027-01-01

### Improved
- **Stronger out-of-the-box OS, kernel & SSH hardening (`system/harden.sh`, `system/ssh.sh`):** applies non-interactive OS package upgrades (`NEEDRESTART_MODE=a`, `--force-confold`) during setup so stock VPS images start patched (`PKGS-7392`), installs `libpam-tmpdir` for per-user private temp directories (`DEB-0280`), adds safe kernel/network `sysctl` hardening, disables core dumps, restricts system cron permissions, disables unused legacy protocols (`dccp`/`sctp`/`rds`/`tipc`), sets legal banners (`/etc/issue`, `/etc/issue.net`), and tightens SSH (`PermitEmptyPasswords no`, `HostbasedAuthentication no`, `IgnoreRhosts yes`, `LogLevel VERBOSE`, `ClientAliveInterval 300`, `ClientAliveCountMax 2`, `TCPKeepAlive no`, `Banner /etc/issue.net`) while keeping Docker forwarding, Tailscale loose `rp_filter`, and SSH TCP forwarding intact.
- **Smarter Lynis audit summary (`cli/menus.py`, `cli/i18n.py`):** prioritizes real warnings (`!`) over suggestions, hides headless-VPS package noise (`LYNIS`, `DEB-0810`, `DEB-0811`), automatically suppresses the Fail2Ban false positive (`DEB-0880`) when CrowdSec is active, shows realistic VPS score context (`70-85 / 100`), and prints the full report path.

### Changed
- **Removed 8-character password minimum (`cli/onboard.py`, `cli/remote.py`, `system/ssh.sh`, `cli/i18n.py`):** allows any non-empty password chosen by the server owner instead of enforcing an artificial 8-character limit.

## [5.2.2] - 2027-01-01

### Improved
- **Clear SSH login command on the Access Card (`cli/actions.py`, `cli/i18n.py`):** always prints the exact `ssh <user>@<IP>` (or `ssh -p <port> ...`) command at the top of the final Access Card with a plain-language note explaining that GitHub SSH keys are downloaded onto the server and require zero extra PC configuration.

## [5.2.1] - 2027-01-01

### Fixed
- **Plan Card tune button label (`cli/onboard.py`, `cli/i18n.py`):** dynamically generates the preview list inside **Customize details (...)** from the options actually active for the selected role (so choosing **Basic security only** displays `Customize details (CrowdSec)` instead of promising folder/email/Workspace/RTK/MOTD).
- **Versionless Quick Start (`README.md`, `README.ru.md`):** removed the long `--version` command from the main Quick Start so the single default command always installs the latest release from `main`.

## [5.2.0] - 2027-01-01

### Changed & Added (Focused 3-Shell Lineup + Immediate Interactive Setup & Pairing)
- **Focused remote shells (`cli/catalog.py`, `system/agents.sh`):** kept ONLY **T3 Code**, **Paseo**, and **Orca** (removed CloudCLI & Happy to keep the choice clean).
- **Immediate post-install setup & live pairing (`cli/agents.py`, `cli/onboard.py`):** right after installing one or multiple shells (`T3 Code`, `Paseo`, `Orca`), `serverup` now offers optional agent sign-in (`claude auth login`, `codex login`, `cmd login`, etc.) and immediately runs guided interactive setup for every selected shell:
  - **T3 Code:** live `t3 up` (T3 Connect pairing) or local 24/7 loopback service (`:3773`).
  - **Paseo:** starts 24/7 loopback daemon (`PASEO_HOME=~/.paseo`, `:6767`), auto-wires TinyASR if installed, and runs `paseo daemon pair --relay` live so you can scan the QR code immediately.
  - **Orca:** starts headless Orca server bound safely to your Tailscale IP (or `127.0.0.1`, strictly blocking `0.0.0.0`) and runs `orca-ide pair` live, or displays ready SSH host details for Orca Desktop.
- **Day-2 re-pairing (`AI agents & apps -> Connect & pair apps`):** re-run QR codes, pairing links, or agent logins anytime after onboarding.
- **Tailscale ordering fix (`cli/onboard.py`):** installs Tailscale before interactive AI setup when selected, so Orca detects the live Tailscale IP on the first pass.

## [5.1.1] - 2026-12-30

### Changed (100% Free & Open-Source Remote Shells)
- **Removed HAPI** (paid native mobile apps) and replaced it with two actively maintained 100% free open-source shells:
  - **CloudCLI (`@cloudcli-ai/cloudcli`, loopback `:3080`):** lightweight web/mobile IDE with file editor, Git, built-in terminal (works with OMP & Command Code), and automatic **TinyASR** voice wiring (`VOICE_API_BASE_URL=http://127.0.0.1:8765/v1`).
  - **Happy (`slopus/happy`, MIT):** 100% free native iOS, Android, desktop & web apps with E2E encrypted relay (supports Claude, Codex, Antigravity, OpenCode & ACP).
- All 5 shells (**Orca, Paseo, CloudCLI, T3 Code, Happy**) now ship with 100% free open-source clients and built-in PC/phone connection guides.

## [5.1.0] - 2026-12-30

### Added & Changed (AI Agents Hub, 4 Cross-Platform Shells & Local TinyASR Voice)
- **Curated 6 terminal coding agents (`cli/catalog.py`, `system/agents.sh`):** Claude Code (`claude`), OpenAI Codex (`codex`), Antigravity CLI (`agy`), OpenCode (`opencode`), **OMP / Oh My Pi (`omp`)**, and **Command Code (`cmd`)** (removed `agy-swap`).
- **4 cross-platform desktop/mobile/web shells (`cli/catalog.py`, `system/agents.sh`, `cli/tailscale.py`, `cli/remote.py`):** **Orca** (headless `orca-ide` server, loopback `:6768`), **Paseo** (`@getpaseo/cli` daemon, loopback `:6767`), **HAPI** (`@twsxtd/hapi` hub + Telegram Mini App, loopback `:3006`), and **T3 Code** (`t3`, loopback `:3773`) — replacing legacy `happy`. All loopback ports are protected in `DOCKER_USER` denylist and exposed via PC SSH tunnel & opt-in Tailscale Serve.
- **Local CPU Speech-to-Text (`tinyasr`):** installs `lattelix/tinyasr-openai` (zero-npm-dep Node.js + SHA-256 verified Telegram `en-ru-uk` TinyASR WASM model + `ffmpeg`, ~36 MB disk, ~100 MB RAM, strictly loopback `127.0.0.1:8765`), auto-starts its systemd service, and automatically configures Paseo (`~/.paseo/config.json`) while keeping Orca and HAPI one paste away.
- **Built-in Desktop & Mobile Connection Guides (`cli/agents.py`, `cli/actions.py`):** automatically prints step-by-step PC, iOS/Android, web, and TinyASR voice pairing instructions on the final Access Card and in **AI agents & apps -> Status & connect guide**.
- **2-step streamlined AI onboarding (`cli/agents.py`, `cli/onboard.py`):** collapsed 6–7 sequential AI prompts into 2 clean multiselects, auto-enabling `skillshare` by default and moving `skillshare`/`RTK`/`Workspace`/`Tailscale` toggles into the Plan Card's **Customize details** submenu (also fixed Russian `Отмена` button label).

## [5.0.1] - 2026-12-30

### Fixed
- **Ubuntu 24.04 `iptables-restore` (`nf_tables` v1.8.10) crash in `system/harden.sh`:** fixed negated conntrack syntax from `! -m conntrack --ctstate DNAT` to `-m conntrack ! --ctstate DNAT` across `docker0`, `br-+`, and `docker_gwbridge`, and added real `iptables-restore --test` / `ip6tables-restore --test` verification to GitHub Actions CI.
- **Public IPv4 detection on proxied VPS (`cli/engines.py`):** `detect_public_ipv4()` now prefers a globally routable host IPv4 (`ip -4 route get 1.1.1.1`) before querying external echo services, keeping `sslip.io` aligned with the server's real public IP.

### Improved (Onboarding UX & Visual Polish)
- **Clean full-screen launch (`install.sh`, `cli/ui.py`, `cli/main.py`):** clears scrollback (`\033[2J\033[3J\033[H`) right before launching `serverup` so installer output disappears cleanly.
- **Airy visual spacing (`cli/ui.py`):** adds vertical breathing lines between prompts, boxes, and multi-line options so questions and answers never visually collide.
- **4-step streamlined wizard (`cli/onboard.py`, `cli/preflight.py`):** cut first-run onboarding from 12 prompts down to 4 crisp steps by removing upfront benchmark/IPS/projects-folder/temp-email friction, collapsing 3 terminal/font/MOTD prompts into 1 single choice, silently preserving already-hardened SSH, suppressing false-alarm conflict boxes on clean hosts, and exposing optional tweaks (`CrowdSec`, custom folder, email, MOTD) behind a single **Customize details** button on the final Plan Card.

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
