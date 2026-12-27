"""Day-2 server operations: URLs, modules, domain switch, Passkeys, DB, S3,
mail webmail, backups, doctor, redacted report, hygiene, Tailscale, Git SSH, ship."""

from __future__ import annotations

import datetime as dt
import fcntl
import json
import os
from pathlib import Path
import platform
import re
import secrets
import shutil
import socket
import subprocess
import sys
import tempfile
import urllib.request

from cli import APP_NAME, VERSION
from cli.i18n import get_lang, set_lang, t
from cli.state import (
    ALL_MODULES,
    REPO_ROOT,
    active_profiles,
    ensure_env_file,
    ensure_secrets,
    ensure_tinyauth_password,
    is_temp_domain,
    is_valid_bucket,
    is_valid_domain,
    is_valid_pg_ident,
    load_user_config,
    normalize_profiles,
    read_admin_credentials,
    read_env,
    save_user_config,
    set_env_vars,
)
from cli import ui


def require_root() -> bool:
    if os.geteuid() != 0:
        ui.err(t("need_root"))
        return False
    return True


def run_cmd(cmd: list[str], *, cwd: Path | None = None, check: bool = True, capture: bool = False,
            env: dict[str, str] | None = None, timeout: int | None = None) -> subprocess.CompletedProcess:
    res = subprocess.run(
        cmd,
        cwd=str(cwd) if cwd else None,
        check=False,
        capture_output=capture,
        text=True,
        env=env,
        timeout=timeout,
    )
    if check and res.returncode != 0:
        detail = (res.stderr or "").strip() or (res.stdout or "").strip() or f"Exit code {res.returncode}: {' '.join(cmd[:3])}"
        raise RuntimeError(detail)
    return res


def detect_public_ipv4() -> str:
    for url in ("https://api.ipify.org", "https://ifconfig.me/ip"):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": f"{APP_NAME}/{VERSION}"})
            with urllib.request.urlopen(req, timeout=4) as resp:
                ip = resp.read().decode("ascii", errors="ignore").strip()
                if re.fullmatch(r"(?:[0-9]{1,3}\.){3}[0-9]{1,3}", ip):
                    return ip
        except Exception:
            continue
    try:
        out = subprocess.check_output(["ip", "-4", "route", "get", "1.1.1.1"], text=True, timeout=3)
        m = re.search(r"src\s+((?:[0-9]{1,3}\.){3}[0-9]{1,3})", out)
        if m:
            return m.group(1)
    except Exception:
        pass
    return ""


def fetch_github_keys(gh_user: str) -> list[str]:
    url = f"https://github.com/{gh_user}.keys"
    req = urllib.request.Request(url, headers={"User-Agent": f"{APP_NAME}/{VERSION}"})
    with urllib.request.urlopen(req, timeout=10) as resp:
        raw = resp.read(1024 * 1024).decode("utf-8", errors="replace")
    return [line.strip() for line in raw.splitlines() if line.strip()]


def compose_up(repo_root: Path = REPO_ROOT, wait: bool = False) -> None:
    env_path = ensure_env_file(repo_root)
    profiles = active_profiles(env_path)
    if not profiles:
        return
    cmd = ["docker", "compose", "-f", str(repo_root / "compose.yml"), "up", "-d", "--build", "--remove-orphans"]
    if wait:
        cmd += ["--wait", "--wait-timeout", "300"]
    run_cmd(cmd, cwd=repo_root, capture=True)


def show_access_card(repo_root: Path = REPO_ROOT) -> None:
    env_path = ensure_env_file(repo_root)
    env = read_env(env_path)
    domain = env.get("SERVER_DOMAIN", "")
    profiles = active_profiles(env_path)

    lines: list[str] = []
    if "openship" not in profiles or not domain or domain == "example.com":
        lines.append(t("card_domainless"))
    else:
        res = run_cmd(
            ["bash", str(repo_root / "system/routes.sh"), "--print-urls"],
            cwd=repo_root, check=False, capture=True,
        )
        for line in res.stdout.splitlines():
            if line.strip():
                lines.append(line.strip())

    if "sso" in profiles:
        lines.append("")
        if env.get("TINYAUTH_POCKETID_CLIENT_ID"):
            lines.append(t("card_login_passkeys"))
        else:
            creds = read_admin_credentials(repo_root)
            if creds:
                lines.append(t("card_login_heading"))
                lines.append(f"  {t('card_user')}:  {creds[0]}")
                lines.append(f"  {t('card_pass')}:  {creds[1]}")
                lines.append(f"  ({t('card_pass_hint')})")
            elif env.get("TINYAUTH_USERS"):
                lines.append(f"{t('card_login_heading')} configured in .env")
            else:
                lines.append(t("card_login_locked"))

    ui.note_box(t("card_title"), lines or [t("card_domainless")])


def action_toggle_modules(repo_root: Path = REPO_ROOT) -> None:
    if not require_root():
        return
    env_path = ensure_env_file(repo_root)
    current = active_profiles(env_path)
    lang = get_lang()
    options = [(key, label_ru if lang == "ru" else label_en) for key, label_en, label_ru in ALL_MODULES]
    picked = normalize_profiles(ui.multiselect(t("srv_act_modules"), options, selected=current))

    domain = read_env(env_path).get("SERVER_DOMAIN", "")
    if "mail" in picked and (not domain or is_temp_domain(domain)):
        ui.warn(t("dom_mail_warn"))
        picked = [p for p in picked if p != "mail"]

    set_env_vars(env_path, {"COMPOSE_PROFILES": ",".join(picked)})
    ensure_secrets(env_path)

    with ui.Spinner(t("ob_step_harden")):
        run_cmd(["bash", str(repo_root / "system/harden.sh")], cwd=repo_root, capture=True)
    if "sso" in picked:
        with ui.Spinner(t("ob_step_admin_pass")):
            ensure_tinyauth_password(repo_root)
    with ui.Spinner(t("ob_step_docker")):
        run_cmd(["bash", str(repo_root / "system/docker.sh")], cwd=repo_root, capture=True)
    if picked:
        with ui.Spinner(t("ob_step_compose")):
            compose_up(repo_root, wait=False)
    else:
        run_cmd(["docker", "compose", "-f", str(repo_root / "compose.yml"), "down"], cwd=repo_root, check=False, capture=True)
    with ui.Spinner(t("ob_step_routes")):
        run_cmd(["bash", str(repo_root / "system/routes.sh")], cwd=repo_root, check=False, capture=True)

    show_access_card(repo_root)


def action_switch_domain(repo_root: Path = REPO_ROOT) -> None:
    if not require_root():
        return
    env_path = ensure_env_file(repo_root)
    env = read_env(env_path)
    current = env.get("SERVER_DOMAIN", "")
    if current and current != "example.com":
        ui.info(t("domain_current", domain=current))

    ip = detect_public_ipv4()
    if ip:
        ui.dim(t("dom_dns_hint", ip=ip))

    def _validate(val: str) -> str | None:
        if not val:
            return None
        return None if is_valid_domain(val) else t("dom_err")

    new_domain = ui.prompt_text(t("domain_new_prompt"), default="", validator=_validate)
    target = new_domain or current
    if not is_valid_domain(target):
        ui.err(t("dom_err"))
        return

    if new_domain and new_domain != current:
        updates = {"SERVER_DOMAIN": new_domain}
        cur_email = env.get("ACME_EMAIL", "")
        if not cur_email or cur_email.endswith(f"@{current}") or cur_email == "admin@example.com":
            updates["ACME_EMAIL"] = f"admin@{new_domain}"
        set_env_vars(env_path, updates)
        with ui.Spinner(t("ob_step_compose")):
            compose_up(repo_root, wait=False)

    with ui.Spinner(t("ob_step_routes")):
        res = run_cmd(["bash", str(repo_root / "system/routes.sh")], cwd=repo_root, check=False, capture=True)
        if res.returncode != 0:
            raise RuntimeError(res.stderr.strip() or res.stdout.strip() or "Route sync failed")

    final_domain = read_env(env_path).get("SERVER_DOMAIN", target)
    ui.ok(t("domain_switched", domain=final_domain))
    show_access_card(repo_root)


def action_connect_passkeys(repo_root: Path = REPO_ROOT) -> None:
    if not require_root():
        return
    env_path = ensure_env_file(repo_root)
    env = read_env(env_path)
    domain = env.get("SERVER_DOMAIN", "")
    if not is_valid_domain(domain):
        ui.err(t("dom_err"))
        return

    ui.info(t("pk_intro"))
    profiles = normalize_profiles(active_profiles(env_path) + ["sso", "passkeys"])
    set_env_vars(env_path, {"COMPOSE_PROFILES": ",".join(profiles)})
    ensure_secrets(env_path)

    with ui.Spinner(t("pk_starting", domain=domain)):
        compose_up(repo_root, wait=True)
        run_cmd(["bash", str(repo_root / "system/routes.sh")], cwd=repo_root, capture=True)

    print(ui.bar())
    ui.info(t("pk_step1", domain=domain))
    ui.info(t("pk_step2"))
    ui.info(t("pk_callback", domain=domain))
    print(ui.bar())

    cid = ui.prompt_text(t("pk_cid"), validator=lambda v: None if v else "Required")
    csec = ui.prompt_text(t("pk_csec"), secret=True, validator=lambda v: None if v else "Required")
    drop_pass = ui.confirm(t("pk_drop_pass"), default=True)

    updates = {
        "TINYAUTH_POCKETID_CLIENT_ID": cid,
        "TINYAUTH_POCKETID_CLIENT_SECRET": csec,
        "TINYAUTH_OAUTH_AUTOREDIRECT": "pocketid",
    }
    if drop_pass:
        updates["TINYAUTH_USERS"] = ""
    set_env_vars(env_path, updates)

    if drop_pass:
        cred_file = repo_root / "credentials" / "admin-panel.env"
        if cred_file.exists():
            cred_file.unlink()

    with ui.Spinner(t("ob_step_compose")):
        compose_up(repo_root, wait=False)
        run_cmd(["bash", str(repo_root / "system/routes.sh")], cwd=repo_root, capture=True)

    ui.ok(t("pk_done"))


def create_project_database(db_name: str, db_user: str = "", repo_root: Path = REPO_ROOT) -> Path:
    """Create isolated PostgreSQL 18 role + DB with 0600 credentials persisted before SQL."""
    role = db_user or f"{db_name}_user"
    if not is_valid_pg_ident(db_name) or not is_valid_pg_ident(role):
        raise ValueError("Names must match ^[a-z_][a-z0-9_]*$ (max 63 chars).")
    if os.geteuid() != 0:
        raise PermissionError(t("need_root"))

    cred_dir = repo_root / "credentials"
    cred_dir.mkdir(parents=True, exist_ok=True)
    os.chmod(cred_dir, 0o700)
    secret_file = cred_dir / f"{db_name}.env"

    with open(cred_dir / ".create.lock", "w", encoding="utf-8") as lock_fh:
        try:
            fcntl.flock(lock_fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            raise RuntimeError("Another database creation is already running.") from exc

        if secret_file.exists():
            raise RuntimeError(f"Credentials already exist: {secret_file}")

        ps = run_cmd(["docker", "ps", "--format", "{{.Names}}"], capture=True)
        if "data-postgres" not in ps.stdout.splitlines():
            raise RuntimeError("PostgreSQL container data-postgres is not running.")

        def pg(sql: str | None = None, extra: list[str] | None = None) -> subprocess.CompletedProcess:
            cmd = [
                "docker", "exec", "-i", "data-postgres", "sh", "-ec",
                'exec psql -X -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d "${POSTGRES_DB:-postgres}" "$@"',
                "sh", *(extra or []),
            ]
            return subprocess.run(cmd, input=sql, text=True, capture_output=True)

        exists = pg(extra=["-At", "-c", f"SELECT (EXISTS (SELECT 1 FROM pg_roles WHERE rolname = '{role}') OR EXISTS (SELECT 1 FROM pg_database WHERE datname = '{db_name}'))::int"])
        if exists.returncode != 0 or exists.stdout.strip() != "0":
            raise RuntimeError("Database or role already exists; no changes made.")

        password = secrets.token_hex(24)
        fd = os.open(str(secret_file), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(f"DATABASE_URL=postgresql://{role}:{password}@data-postgres:5432/{db_name}?schema=public\n")

        res_role = pg(f'CREATE ROLE "{role}" LOGIN CONNECTION LIMIT 20 PASSWORD \'{password}\';\n')
        if res_role.returncode != 0:
            raise RuntimeError(f"Role creation incomplete (credentials retained at {secret_file}).")

        res_db = pg(f'CREATE DATABASE "{db_name}" OWNER "{role}" ALLOW_CONNECTIONS false;\n')
        if res_db.returncode != 0:
            drop = pg(f'DROP ROLE "{role}";\n')
            if drop.returncode == 0:
                secret_file.unlink(missing_ok=True)
                raise RuntimeError("Database creation failed; new role cleaned up safely.")
            raise RuntimeError(f"Database creation uncertain; credentials retained at {secret_file}.")

        res_priv = pg(
            f'REVOKE CONNECT, TEMPORARY ON DATABASE template1 FROM PUBLIC;\n'
            f'REVOKE CONNECT ON DATABASE "{db_name}" FROM PUBLIC;\n'
            f'ALTER DATABASE "{db_name}" ALLOW_CONNECTIONS true;\n'
        )
        if res_priv.returncode != 0:
            raise RuntimeError(f"Privilege lock failed; credentials retained at {secret_file}.")

    return secret_file


def action_create_db(repo_root: Path = REPO_ROOT) -> None:
    if not require_root():
        return
    name = ui.prompt_text(t("db_name_prompt"), validator=lambda v: None if is_valid_pg_ident(v) else "Use lowercase a-z, 0-9, _ (max 63 chars).")
    user = ui.prompt_text(t("db_user_prompt", default=f"{name}_user"), default=f"{name}_user",
                          validator=lambda v: None if is_valid_pg_ident(v) else "Invalid role name.")
    with ui.Spinner(f"PostgreSQL: {name}"):
        secret_file = create_project_database(name, user, repo_root)
    ui.ok(t("db_done", db=name, path=secret_file))
    ui.dim(t("db_network_hint"))


def create_s3_bucket(bucket: str) -> None:
    if not is_valid_bucket(bucket):
        raise ValueError("Invalid bucket name (lowercase a-z, 0-9, '.', '-'; 3-63 chars).")
    if os.geteuid() != 0:
        raise PermissionError(t("need_root"))
    ps = run_cmd(["docker", "ps", "--format", "{{.Names}}"], capture=True)
    running = set(ps.stdout.splitlines())
    if "data-rustfs" in running:
        run_cmd([
            "docker", "exec", "data-rustfs", "sh", "-ec",
            'export HOME=/tmp; rc alias set local http://127.0.0.1:9000 "$RUSTFS_ACCESS_KEY" "$RUSTFS_SECRET_KEY" >/dev/null; '
            'rc ls "local/$1" >/dev/null 2>&1 || rc mb "local/$1"',
            "sh", bucket,
        ], capture=True)
    elif "data-backup" in running:
        run_cmd([
            "docker", "exec", "data-backup", "sh", "-ec",
            'export AWS_ACCESS_KEY_ID="$S3_ACCESS_KEY" AWS_SECRET_ACCESS_KEY="$S3_SECRET_KEY" AWS_DEFAULT_REGION=us-east-1; '
            'aws --endpoint-url http://rustfs:9000 s3api head-bucket --bucket "$1" >/dev/null 2>&1 || '
            'aws --endpoint-url http://rustfs:9000 s3 mb "s3://$1"',
            "sh", bucket,
        ], capture=True)
    else:
        raise RuntimeError("Neither data-rustfs nor data-backup container is running.")


def action_create_s3(repo_root: Path = REPO_ROOT) -> None:
    if not require_root():
        return
    bucket = ui.prompt_text(t("s3_name_prompt"), validator=lambda v: None if is_valid_bucket(v) else "Invalid S3 bucket name.")
    with ui.Spinner(f"RustFS: {bucket}"):
        create_s3_bucket(bucket)
    ui.ok(t("s3_done", bucket=bucket))


def action_mail_webmail(repo_root: Path = REPO_ROOT) -> None:
    if not require_root():
        return
    env = read_env(ensure_env_file(repo_root))
    domain = env.get("SERVER_DOMAIN", "example.com")
    sub = env.get("SUBDOMAIN_MAIL", "mail")
    ver = env.get("BULWARK_LITE_VERSION", "1.25.0")

    ps = run_cmd(["docker", "ps", "--format", "{{.Names}}"], capture=True)
    if "data-stalwart" not in ps.stdout.splitlines():
        ui.err("Stalwart container (data-stalwart) is not running.")
        return

    user = ui.prompt_text(t("mail_user_prompt"), default="admin")
    passwd = ui.prompt_text(t("mail_pass_prompt"), secret=True, validator=lambda v: None if v else "Required")

    resource_url = f"https://github.com/bulwarkmail/webmail/releases/download/{ver}/bulwark-lite-stalwart.zip"
    webmail_uri = f"https://{sub}.{domain}/webmail/"
    ops = [
        {
            "@type": "upsert", "object": "OAuthClient", "matchOn": ["clientId"],
            "value": {"bulwark": {
                "clientId": "bulwark-webmail", "description": "Bulwark Lite Webmail",
                "redirectUris": {webmail_uri: True}, "postLogoutRedirectUris": {webmail_uri: True},
            }},
        },
        {
            "@type": "upsert", "object": "Application", "matchOn": ["description"],
            "value": {"webmail": {
                "enable": True, "description": "Bulwark Webmail",
                "resourceUrl": resource_url, "urlPrefix": {"/webmail": True}, "oauthClientId": "bulwark-webmail",
            }},
        },
        {"@type": "create", "object": "Action", "value": {"reload_apps": {"action": "updateApps"}}},
    ]
    payload = "\n".join(json.dumps(op) for op in ops) + "\n"
    with ui.Spinner("Bulwark Lite -> Stalwart"):
        subprocess.run(
            [
                "docker", "exec", "-i", "-e", "HOME=/tmp",
                "-e", "STALWART_URL=http://127.0.0.1:8080",
                "-e", "STALWART_AUTH=basic",
                "-e", f"STALWART_USER={user}",
                "-e", f"STALWART_PASSWORD={passwd}",
                "data-stalwart", "stalwart-cli", "apply", "--stdin", "--quiet",
            ],
            input=payload, text=True, check=True, capture_output=True,
        )
    ui.ok(t("mail_done", domain=domain))


def action_backups(repo_root: Path = REPO_ROOT) -> None:
    if not require_root():
        return
    choice = ui.select(t("bkp_menu"), [
        ("cfg", t("bkp_cfg")),
        ("run", t("bkp_run")),
        ("restore", t("bkp_restore")),
        ("back", t("back")),
    ], allow_cancel=True)
    if choice in (None, "back"):
        return
    if choice == "run":
        run_cmd(["bash", str(repo_root / "stack/backup/run-backup.sh")], cwd=repo_root, check=False)
        return
    if choice == "restore":
        run_cmd(["bash", str(repo_root / "stack/backup/restore.sh")], cwd=repo_root, check=False)
        return

    env_path = ensure_env_file(repo_root)
    dest = ui.select(t("bkp_dest_prompt"), [
        ("s3", t("bkp_dest_s3")),
        ("ssh", t("bkp_dest_ssh")),
        ("tg", t("bkp_dest_tg")),
    ])
    updates: dict[str, str] = {}
    if dest == "s3":
        updates["BACKUP_EXTERNAL_S3_ENDPOINT"] = ui.prompt_text("External S3 HTTPS endpoint (e.g. https://...r2.cloudflarestorage.com)", validator=lambda v: None if v.startswith("https://") else "Must start with https://")
        updates["BACKUP_EXTERNAL_S3_BUCKET"] = ui.prompt_text("Bucket name", validator=lambda v: None if is_valid_bucket(v) else "Invalid bucket")
        updates["BACKUP_EXTERNAL_S3_ACCESS_KEY"] = ui.prompt_text("Access key")
        updates["BACKUP_EXTERNAL_S3_SECRET_KEY"] = ui.prompt_text("Secret key", secret=True)
        updates["BACKUP_EXTERNAL_S3_REGION"] = ui.prompt_text("Region", default="us-east-1")
    elif dest == "ssh":
        updates["BACKUP_REMOTE_HOST"] = ui.prompt_text("Remote SSH host")
        updates["BACKUP_REMOTE_PORT"] = ui.prompt_text("Remote SSH port", default="22")
        updates["BACKUP_REMOTE_USER"] = ui.prompt_text("Remote SSH user", default="backup")
        updates["BACKUP_REMOTE_PATH"] = ui.prompt_text("Remote backup path", default="/srv/backups/serverup")
        ui.dim(f"Place SSH private key in {repo_root / 'credentials/backup-ssh/id_ed25519'} (chmod 600).")

    if dest == "tg" or ui.confirm("Configure Telegram backup notifications?", default=False):
        updates["TELEGRAM_BOT_TOKEN"] = ui.prompt_text("Telegram Bot Token", secret=True)
        updates["TELEGRAM_CHAT_ID"] = ui.prompt_text("Telegram Chat ID")

    profiles = normalize_profiles(active_profiles(env_path) + ["backup-cli"])
    updates["COMPOSE_PROFILES"] = ",".join(profiles)
    set_env_vars(env_path, updates)
    with ui.Spinner(t("ob_step_docker")):
        run_cmd(["bash", str(repo_root / "system/docker.sh")], cwd=repo_root, capture=True)
        compose_up(repo_root, wait=False)
    ui.ok(t("bkp_saved"))


def run_doctor(repo_root: Path = REPO_ROOT) -> int:
    """Dynamic diagnostics inspecting active modules + kernel firewall rules."""
    if os.geteuid() != 0:
        ui.err(t("need_root"))
        return 1
    env = read_env(repo_root / ".env")
    profiles = set(active_profiles(repo_root / ".env"))
    failures = 0

    def check(label: str, cmd: list[str]) -> bool:
        nonlocal failures
        try:
            r = subprocess.run(cmd, capture_output=True, text=True, timeout=15)
            if r.returncode == 0:
                ui.ok(label)
                return True
        except Exception:
            pass
        ui.err(label)
        failures += 1
        return False

    def http_check(label: str, url: str, allowed: tuple[str, ...] = ("200",), docker_container: str | None = None) -> None:
        nonlocal failures
        cmd = ["curl", "-sS", "--connect-timeout", "3", "--max-time", "8", "-o", "/dev/null", "-w", "%{http_code}", url]
        if docker_container:
            cmd = ["docker", "exec", docker_container, *cmd]
        try:
            r = subprocess.run(cmd, capture_output=True, text=True, timeout=15)
            code = r.stdout.strip()
            if r.returncode == 0 and code in allowed:
                ui.ok(f"{label} (HTTP {code})")
                return
            ui.err(f"{label} (HTTP {code or 'unavailable'})")
        except Exception:
            ui.err(f"{label} (timeout)")
        failures += 1

    # 1. Host firewall, kernel chains, IPS, Docker
    ufw_out = subprocess.run(["ufw", "status"], capture_output=True, text=True, timeout=10)
    if ufw_out.returncode == 0 and "Status: active" in ufw_out.stdout:
        ui.ok("UFW active")
    else:
        ui.err("UFW inactive")
        failures += 1

    check("UFW boot service enabled", ["systemctl", "is-enabled", "--quiet", "ufw"])
    if shutil.which("iptables"):
        ipt = subprocess.run(["iptables", "-S", "DOCKER-USER"], capture_output=True, text=True, timeout=10)
        if ipt.returncode == 0 and "-A DOCKER-USER -j DROP" in ipt.stdout.splitlines():
            ui.ok("Kernel DOCKER-USER chain active")
        else:
            ui.err("Kernel DOCKER-USER default DROP missing")
            failures += 1

    if subprocess.run(["systemctl", "is-active", "--quiet", "reaction"], capture_output=True).returncode == 0:
        ui.ok("Reaction IPS active (Rust)")
    elif subprocess.run(["fail2ban-client", "status", "sshd"], capture_output=True).returncode == 0:
        ui.ok("Fail2Ban sshd jail active")
    else:
        ui.err("Intrusion prevention (reaction / fail2ban) inactive")
        failures += 1

    check("Docker daemon", ["docker", "info"])
    check("Network: data-app", ["docker", "network", "inspect", "data-app"])
    check("Network: edge-proxy", ["docker", "network", "inspect", "edge-proxy"])

    # 2. Active stack checks
    if "openship" in profiles:
        http_check("Openship API", f"http://127.0.0.1:{env.get('OPENSHIP_API_PORT', '4000')}/api/health")
        http_check("Openship Dashboard", f"http://127.0.0.1:{env.get('OPENSHIP_DASHBOARD_PORT', '3001')}/login", ("200", "301", "302", "307", "308"))
        check("Openship OpenResty config", ["docker", "exec", "openship-edge", "openresty", "-t"])
    if "sso" in profiles:
        http_check("Tinyauth gate", f"http://127.0.0.1:{env.get('TINYAUTH_PORT', '3010')}/api/healthz")
    if "passkeys" in profiles:
        http_check("Pocket ID", f"http://127.0.0.1:{env.get('POCKET_ID_PORT', '1411')}/healthz", ("200", "204"))
    if "postgres" in profiles:
        check("PostgreSQL 18 query", [
            "docker", "exec", "data-postgres", "sh", "-ec",
            'PGPASSWORD="$POSTGRES_PASSWORD" psql -X -h 127.0.0.1 -U "$POSTGRES_USER" -d "${POSTGRES_DB:-postgres}" -v ON_ERROR_STOP=1 -At -c "SELECT 1"',
        ])
    if "valkey" in profiles:
        v = subprocess.run(["docker", "exec", "data-valkey", "sh", "-ec", 'REDISCLI_AUTH="$VALKEY_PASSWORD" valkey-cli ping'], capture_output=True, text=True, timeout=15)
        if v.returncode == 0 and v.stdout.strip() == "PONG":
            ui.ok("Valkey 9 PONG")
        else:
            ui.err("Valkey 9 auth/availability")
            failures += 1
    if "whodb" in profiles:
        http_check("WhoDB", f"http://127.0.0.1:{env.get('WHODB_PORT', '8080')}/health")
    if "rustfs" in profiles:
        http_check("RustFS readiness", "http://127.0.0.1:9000/health/ready", docker_container="data-rustfs")
    if "databasus" in profiles:
        http_check("Databasus", f"http://127.0.0.1:{env.get('DATABASUS_PORT', '4005')}/", ("200", "301", "302", "307", "308"))
    if "monitoring" in profiles:
        http_check("Beszel", f"http://127.0.0.1:{env.get('BESZEL_PORT', '8090')}/api/health")
        http_check("Dozzle", f"http://127.0.0.1:{env.get('DOZZLE_PORT', '8082')}/healthcheck")
        http_check("Cup", f"http://127.0.0.1:{env.get('CUP_PORT', '8000')}/", ("200", "301", "302"))
    if "beszel-agent" in profiles:
        r = subprocess.run(["docker", "inspect", "-f", "{{.State.Running}}", "server-beszel-agent"], capture_output=True, text=True)
        if r.returncode == 0 and r.stdout.strip() == "true":
            ui.ok("Beszel host agent")
        else:
            ui.err("Beszel host agent")
            failures += 1
    if "mail" in profiles:
        http_check("Stalwart mail liveness", "http://127.0.0.1:8080/healthz/live", docker_container="data-stalwart")
    if "wg-easy" in profiles:
        http_check("WireGuard UI", f"http://127.0.0.1:{env.get('WG_EASY_PORT', '51821')}/", ("200", "301", "302"))
    if "proxy" in profiles:
        check("GOST SOCKS5", ["docker", "exec", "data-proxy", "nc", "-z", "-w", "5", "127.0.0.1", "1080"])
        check("GOST HTTP", ["docker", "exec", "data-proxy", "nc", "-z", "-w", "5", "127.0.0.1", "1081"])
    if "backup-cli" in profiles:
        check("CLI backup timer", ["systemctl", "is-active", "--quiet", "data-backup.timer"])

    summary = f"Diagnostics finished: {failures} failed check(s)."
    ui.ok(summary) if failures == 0 else ui.err(summary)
    return 0 if failures == 0 else 1


def generate_redacted_report(repo_root: Path = REPO_ROOT) -> Path:
    """Create a chmod 600 diagnostic report with ZERO IPs, hostnames, domains, usernames, or secrets."""
    reports_dir = repo_root / "reports"
    reports_dir.mkdir(parents=True, exist_ok=True)
    os.chmod(reports_dir, 0o700)

    os_label = "unknown"
    os_release = Path("/etc/os-release")
    if os_release.is_file():
        kv = read_env(os_release)
        os_label = f"{kv.get('ID', 'linux')} {kv.get('VERSION_ID', 'unknown')}"

    profiles = active_profiles(repo_root / ".env")
    env = read_env(repo_root / ".env")
    domain = env.get("SERVER_DOMAIN", "")
    domain_kind = "none"
    if domain and domain != "example.com":
        domain_kind = "temporary (sslip/nip)" if is_temp_domain(domain) else "custom"

    bbr = "unknown"
    try:
        bbr = subprocess.check_output(["sysctl", "-n", "net.ipv4.tcp_congestion_control"], text=True, timeout=3).strip()
    except Exception:
        pass

    ufw_state = "unknown"
    try:
        r = subprocess.run(["ufw", "status"], capture_output=True, text=True, timeout=5)
        ufw_state = "active" if "Status: active" in r.stdout else "inactive"
    except Exception:
        pass

    docker_user_state = "unknown"
    try:
        r = subprocess.run(["iptables", "-S", "DOCKER-USER"], capture_output=True, text=True, timeout=5)
        docker_user_state = "hardened" if "-A DOCKER-USER -j DROP" in r.stdout.splitlines() else "missing"
    except Exception:
        pass

    containers_total = containers_healthy = 0
    try:
        r = subprocess.run(["docker", "ps", "--format", "{{.Status}}"], capture_output=True, text=True, timeout=5)
        if r.returncode == 0:
            lines = [l for l in r.stdout.splitlines() if l.strip()]
            containers_total = len(lines)
            containers_healthy = sum(1 for l in lines if "Up " in l and "unhealthy" not in l)
    except Exception:
        pass

    disk_pct = "unknown"
    try:
        st = os.statvfs("/")
        used = st.f_blocks - st.f_bfree
        if st.f_blocks > 0:
            disk_pct = f"{int(used * 100 / st.f_blocks)}%"
    except Exception:
        pass

    now = dt.datetime.now(dt.timezone.utc).strftime("%Y%m%d-%H%M%S")
    out_file = reports_dir / f"serverup-report-{now}.txt"
    content = "\n".join([
        f"{APP_NAME} redacted diagnostic report",
        f"version: {VERSION}",
        f"generated_utc: {now}",
        f"os: {os_label}",
        f"arch: {platform.machine()}",
        f"disk_root_used: {disk_pct}",
        f"tcp_congestion_control: {bbr}",
        f"ufw: {ufw_state}",
        f"docker_user_chain: {docker_user_state}",
        f"domain_mode: {domain_kind}",
        f"active_profiles: {','.join(profiles) if profiles else 'base'}",
        f"containers_running: {containers_healthy}/{containers_total}",
        "redaction: no IPs, hostnames, domains, usernames, keys, tokens, or raw logs included.",
    ]) + "\n"

    fd = os.open(str(out_file), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write(content)
    return out_file


def action_health(repo_root: Path = REPO_ROOT) -> None:
    choice = ui.select(t("health_menu"), [
        ("doctor", t("health_doctor")),
        ("report", t("health_report")),
        ("back", t("back")),
    ], allow_cancel=True)
    if choice == "doctor":
        run_doctor(repo_root)
    elif choice == "report":
        path = generate_redacted_report(repo_root)
        ui.ok(t("report_saved", path=path))


def run_docker_hygiene(repo_root: Path = REPO_ROOT) -> int:
    """Rollback-safe Docker & BuildKit cache pruning (never deletes volumes or rollback tags)."""
    env = read_env(repo_root / ".env")
    keep_cache = os.environ.get("KEEP_BUILD_CACHE") or env.get("KEEP_BUILD_CACHE") or "3GB"
    lock_path = Path(os.environ.get("SERVER_HYGIENE_LOCK") or "/run/lock/server-hygiene.lock")
    backup_lock = Path(os.environ.get("SERVER_BACKUP_LOCK_FILE") or "/run/lock/server-backup.lock")
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    backup_lock.parent.mkdir(parents=True, exist_ok=True)

    with open(lock_path, "w") as lf, open(backup_lock, "w") as bf:
        try:
            fcntl.flock(lf.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            fcntl.flock(bf.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            return 0
        fcntl.flock(bf.fileno(), fcntl.LOCK_UN)

        subprocess.run(["docker", "container", "prune", "-f", "--filter", "until=1h", "--filter", "label!=com.docker.compose.project=serverup"], capture_output=True)
        subprocess.run(["docker", "image", "prune", "-f"], capture_output=True)
        r = subprocess.run(["docker", "builder", "prune", "-f", "--reserved-space=1GB", f"--max-used-space={keep_cache}"], capture_output=True)
        if r.returncode != 0:
            subprocess.run(["docker", "builder", "prune", "-f", f"--keep-storage={keep_cache}"], capture_output=True)
    return 0


def action_hygiene(repo_root: Path = REPO_ROOT) -> None:
    if not require_root():
        return
    choice = ui.select(t("hygiene_menu"), [
        ("stats", t("hygiene_stats")),
        ("run", t("hygiene_run")),
        ("back", t("back")),
    ], allow_cancel=True)
    if choice == "stats":
        run_cmd(["docker", "ps", "--format", "table {{.Names}}\t{{.Status}}\t{{.Ports}}"], check=False)
        print()
        run_cmd(["docker", "stats", "--no-stream", "--format", "table {{.Name}}\t{{.MemUsage}}\t{{.CPUPerc}}"], check=False)
    elif choice == "run":
        with ui.Spinner(t("hygiene_run")):
            run_docker_hygiene(repo_root)


def install_tailscale() -> None:
    if not require_root():
        return
    if not shutil.which("tailscale"):
        with tempfile.NamedTemporaryFile(prefix="ts-install-", suffix=".sh", delete=False) as tf:
            installer = tf.name
        try:
            run_cmd(["curl", "-fsSL", "--proto", "=https", "--tlsv1.2", "--connect-timeout", "10", "--max-time", "60",
                     "https://tailscale.com/install.sh", "-o", installer], capture=True)
            run_cmd(["sh", installer])
        finally:
            Path(installer).unlink(missing_ok=True)
    run_cmd(["tailscale", "up"])


def action_git_deploy_key() -> None:
    key_name = ui.prompt_text("Deploy key name", default="serverup", validator=lambda v: None if re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}", v) else "Invalid key name.")
    ssh_dir = Path.home() / ".ssh"
    ssh_dir.mkdir(parents=True, exist_ok=True)
    os.chmod(ssh_dir, 0o700)
    key_path = ssh_dir / key_name
    if key_path.is_symlink():
        ui.err(f"Refusing symlink: {key_path}")
        return
    if not key_path.exists():
        run_cmd(["ssh-keygen", "-t", "ed25519", "-C", f"serverup-{key_name}-{socket.gethostname()}", "-f", str(key_path), "-N", ""], capture=True)
        os.chmod(key_path, 0o600)
    pub = subprocess.check_output(["ssh-keygen", "-y", "-P", "", "-f", str(key_path)], text=True).strip()
    Path(f"{key_path}.pub").write_text(pub + "\n", encoding="utf-8")
    ui.note_box("Read-only GitHub Deploy Key", [
        pub,
        "",
        "Add to GitHub -> Repo -> Settings -> Deploy keys (keep write access OFF).",
    ])


def action_ship_local_image(default_target: str = "") -> None:
    proj_dir = ui.prompt_text(t("ship_dir"), validator=lambda v: None if Path(v).expanduser().is_dir() else "Directory not found.")
    img = ui.prompt_text(t("ship_img"), validator=lambda v: None if re.fullmatch(r"[a-z0-9][a-z0-9._/-]*:[A-Za-z0-9._-]+", v) else "Format: app:tag")
    target = ui.prompt_text(t("ship_target"), default=default_target, validator=lambda v: None if re.fullmatch(r"[A-Za-z0-9._@-]+(:[0-9]+)?", v) and not v.startswith("-") else "Format: admin@IP")
    plat = ui.prompt_text(t("ship_plat"), default="linux/amd64")
    remote_cmd = ui.prompt_text(t("ship_cmd"), default="")

    proj = str(Path(proj_dir).expanduser().resolve())
    build_cmd = ["docker", "buildx", "build", "--platform", plat, "--load", "-t", img, proj]
    if subprocess.run(["docker", "buildx", "version"], capture_output=True).returncode != 0:
        build_cmd = ["docker", "build", "--platform", plat, "-t", img, proj]
    with ui.Spinner(f"Building {img} ({plat})"):
        run_cmd(build_cmd, capture=True)

    remote_load = "docker info >/dev/null 2>&1 && docker load || sudo -n docker load"
    with ui.Spinner(f"Streaming {img} -> {target}"):
        p1 = subprocess.Popen(["docker", "save", img], stdout=subprocess.PIPE)
        p2 = subprocess.Popen(["gzip", "-3"], stdin=p1.stdout, stdout=subprocess.PIPE)
        assert p1.stdout is not None and p2.stdout is not None
        p1.stdout.close()
        p3 = subprocess.Popen(["ssh", "--", target, f"set -euo pipefail; gunzip | ({remote_load})"], stdin=p2.stdout)
        p2.stdout.close()
        rc3, rc2, rc1 = p3.wait(), p2.wait(), p1.wait()
        if any(code != 0 for code in (rc1, rc2, rc3)):
            raise RuntimeError("Failed to stream Docker image over SSH.")

    if remote_cmd:
        run_cmd(["ssh", "--", target, remote_cmd])
    ui.ok(t("ship_done", img=img, host=target))


def action_extras(repo_root: Path = REPO_ROOT) -> None:
    choice = ui.select(t("extras_menu"), [
        ("ts", t("extras_ts")),
        ("git", t("extras_git")),
        ("lang", t("extras_lang")),
        ("back", t("back")),
    ], allow_cancel=True)
    if choice == "ts":
        install_tailscale()
    elif choice == "git":
        action_git_deploy_key()
    elif choice == "lang":
        new_lang = ui.select(t("lang_prompt"), [("en", "English"), ("ru", "Русский")])
        if new_lang:
            set_lang(new_lang)
            cfg = load_user_config()
            cfg["lang"] = new_lang
            save_user_config(cfg)


def action_check_github_keys() -> None:
    cfg = load_user_config()
    gh = ui.prompt_text(t("rem_gh_prompt"), default=cfg.get("github_user", ""))
    if not gh:
        return
    try:
        with ui.Spinner(t("rem_fetching_keys", gh=gh)):
            keys = fetch_github_keys(gh)
        if not keys:
            ui.warn(t("gh_check_none", gh=gh))
            return
        lines = [f"{i}. {k.split()[0]}  {k.split()[1][:20]}..." for i, k in enumerate(keys, 1) if len(k.split()) >= 2]
        ui.note_box(f"{t('gh_check_title')} ({gh})", lines)
        cfg["github_user"] = gh
        save_user_config(cfg)
    except Exception as exc:
        ui.err(str(exc))
