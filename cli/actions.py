"""Core server operations: Compose, access card, modules, domain, DB, S3, doctor, report & hygiene."""

from __future__ import annotations

import datetime as dt
import fcntl
import os
from pathlib import Path
import platform
import re
import secrets
import shutil
import subprocess
import tempfile
import urllib.request

from cli import APP_NAME, VERSION, ui
from cli.agents import agent_usage_lines
from cli.catalog import ALL_MODULES, DOMAIN_REQUIRED_PROFILES
from cli.engines import engine_access_lines, run_engine_doctor
from cli.i18n import get_lang, t
from cli.state import (
    REPO_ROOT,
    active_profiles,
    chown_to_server_user,
    compute_effective_role,
    ensure_env_file,
    ensure_secrets,
    ensure_tinyauth_password,
    get_deploy_engine,
    get_security_settings,
    get_server_user,
    infer_server_role,
    ip_to_sslip,
    is_temp_domain,
    is_valid_bucket,
    is_valid_domain,
    is_valid_pg_ident,
    load_server_state,
    normalize_profiles,
    read_admin_credentials,
    read_env,
    resolve_data_dir,
    save_server_state,
    set_env_vars,
)
from cli.tailscale import check_tailscale_serve_doctor, format_active_serve_urls, teardown_serve_for_ids


def require_root() -> bool:
    if os.geteuid() != 0:
        ui.err(t("need_root"))
        return False
    return True


def run_cmd(
    cmd: list[str],
    *,
    cwd: Path | None = None,
    check: bool = True,
    capture: bool = False,
    env: dict[str, str] | None = None,
    timeout: int | None = None,
) -> subprocess.CompletedProcess:
    res = subprocess.run(cmd, cwd=str(cwd) if cwd else None, check=False, capture_output=capture, text=True, env=env, timeout=timeout)
    if check and res.returncode != 0:
        detail = (res.stderr or "").strip() or (res.stdout or "").strip() or f"Exit code {res.returncode}: {' '.join(cmd[:3])}"
        raise RuntimeError(detail)
    return res


def _data_env(data_dir: Path) -> dict[str, str]:
    env = dict(os.environ, SERVERUP_DATA_DIR=str(data_dir), SERVER_ENV_FILE=str(data_dir / ".env"))
    user = get_server_user(data_dir)
    if user:
        env["SERVERUP_USER"] = user
    return env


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
    req = urllib.request.Request(f"https://github.com/{gh_user}.keys", headers={"User-Agent": f"{APP_NAME}/{VERSION}"})
    with urllib.request.urlopen(req, timeout=10) as resp:
        raw = resp.read(1024 * 1024).decode("utf-8", errors="replace")
    return [line.strip() for line in raw.splitlines() if line.strip()]


def compose_up(repo_root: Path = REPO_ROOT, data_dir: Path | None = None, wait: bool = False) -> None:
    d_dir = data_dir or resolve_data_dir(repo_root)
    env_path = ensure_env_file(d_dir, template_root=repo_root)
    if not active_profiles(env_path):
        return
    cmd = ["docker", "compose", "--env-file", str(env_path), "-f", str(repo_root / "compose.yml"), "up", "-d", "--build", "--remove-orphans"]
    if wait:
        cmd += ["--wait", "--wait-timeout", "300"]
    run_cmd(cmd, cwd=repo_root, capture=True, env=_data_env(d_dir))


def compose_down(repo_root: Path = REPO_ROOT, data_dir: Path | None = None) -> None:
    if not shutil.which("docker"):
        return
    d_dir = data_dir or resolve_data_dir(repo_root)
    env_path = d_dir / ".env"
    cmd = ["docker", "compose"]
    if env_path.is_file():
        cmd += ["--env-file", str(env_path)]
    cmd += ["-f", str(repo_root / "compose.yml"), "down"]
    run_cmd(cmd, cwd=repo_root, check=False, capture=True, env=_data_env(d_dir))


def prompt_domain_choice(current_domain: str = "") -> str:
    pub_ip = detect_public_ipv4()
    temp_dom = ip_to_sslip(pub_ip) if pub_ip else ""
    opts: list[tuple[str, str, str]] = []
    if temp_dom:
        opts.append(("temp", t("dom_temp_title", temp=temp_dom), t("dom_temp_hint")))
    opts.append(("custom", t("dom_custom_title"), t("dom_custom_hint", ip=pub_ip or "VPS_IP")))
    if ui.select(t("ob_step_domain"), opts, default=0) == "temp" and temp_dom:
        return temp_dom
    if pub_ip:
        ui.dim(t("dom_dns_hint", ip=pub_ip))
    default_dom = current_domain if is_valid_domain(current_domain) else ""
    return ui.prompt_text(t("dom_enter"), default=default_dom, validator=lambda v: None if is_valid_domain(v) else t("dom_err"))


def show_access_card(repo_root: Path = REPO_ROOT, data_dir: Path | None = None) -> None:
    d_dir = data_dir or resolve_data_dir(repo_root)
    env_path = d_dir / ".env"
    env, st, role = read_env(env_path), load_server_state(d_dir), infer_server_role(d_dir)
    profiles, user = active_profiles(env_path), (get_server_user(d_dir) or "admin")
    engine = get_deploy_engine(d_dir)

    lines: list[str] = engine_access_lines(repo_root, d_dir, user)
    if not lines:
        if st.get("web_preset") == "docker-only" or (engine == "none" and st.get("web_enabled")):
            proj_dir = str(st.get("projects_dir") or "Github")
            lines.append(t("card_docker_only", projects_dir=proj_dir))
        elif role == "security":
            lines.append(t("card_security_only"))

    ts_lines = format_active_serve_urls(d_dir)
    if ts_lines:
        if lines:
            lines.append("")
        lines.append(t("card_ts_serve_heading"))
        lines.extend(ts_lines)

    if "sso" in profiles:
        lines.append("")
        if env.get("TINYAUTH_POCKETID_CLIENT_ID"):
            lines.append(t("card_login_passkeys"))
        else:
            creds = read_admin_credentials(d_dir)
            if creds:
                lines.extend([
                    t("card_login_heading"),
                    f"  {t('card_user')}:  {creds[0]}",
                    f"  {t('card_pass')}:  {creds[1]}",
                    f"  ({t('card_pass_hint')})",
                ])
            elif env.get("TINYAUTH_USERS"):
                lines.append(f"{t('card_login_heading')} (.env)")
            else:
                lines.append(t("card_login_locked"))

    ai_lines = agent_usage_lines(d_dir, user)
    if ai_lines:
        if lines:
            lines.append("")
        lines.append(t("card_ai_heading", user=user))
        lines.extend(ai_lines)

    if st.get("shell_style") == "nerd":
        if lines:
            lines.append("")
        lines.append(t("card_font_tip"))

    if lines:
        lines.append("")
    lines.append(t("card_manage_tip"))
    ui.note_box(t("card_title"), lines)


def action_toggle_modules(repo_root: Path = REPO_ROOT, data_dir: Path | None = None) -> None:
    if not require_root():
        return
    d_dir = data_dir or resolve_data_dir(repo_root)
    user = get_server_user(d_dir)
    env_path = ensure_env_file(d_dir, template_root=repo_root, user=user)
    cur_engine = get_deploy_engine(d_dir)
    prev_profiles = set(active_profiles(env_path))
    lang = get_lang()
    external_paas = cur_engine in ("dokploy", "coolify")
    options = [
        (key, label_ru if lang == "ru" else label_en)
        for key, label_en, label_ru in ALL_MODULES
        if not (external_paas and key in ("openship", "caddy"))
    ]
    picked = normalize_profiles(
        ui.multiselect(t("feat_web_modules"), options, selected=active_profiles(env_path)),
        deploy_engine=cur_engine if external_paas else None,
    )
    if external_paas:
        picked = [p for p in picked if p not in ("sso", "passkeys")]

    new_engine = cur_engine if external_paas else (
        "openship" if "openship" in picked else ("caddy" if "caddy" in picked else "none")
    )

    env = read_env(env_path)
    domain = env.get("SERVER_DOMAIN", "")
    updates: dict[str, str] = {"COMPOSE_PROFILES": ",".join(picked), "DEPLOY_ENGINE": new_engine}

    if any(p in DOMAIN_REQUIRED_PROFILES for p in picked) and not is_valid_domain(domain):
        domain = prompt_domain_choice(domain)
        updates["SERVER_DOMAIN"] = domain
        if not env.get("ACME_EMAIL") or env.get("ACME_EMAIL") == "admin@example.com":
            updates["ACME_EMAIL"] = f"admin@{domain}"

    if "mail" in picked and (not domain or is_temp_domain(domain)):
        ui.warn(t("dom_mail_warn"))
        picked = [p for p in picked if p != "mail"]
        updates["COMPOSE_PROFILES"] = ",".join(picked)

    set_env_vars(env_path, updates, user=user)
    ensure_secrets(env_path, user=user)

    st = load_server_state(d_dir)
    has_web = bool(picked) or external_paas or st.get("web_preset") == "docker-only"
    st["deploy_engine"] = new_engine
    st["web_enabled"] = has_web
    st["role"] = compute_effective_role(has_web=has_web, has_agents=bool(st.get("agents_enabled")))
    save_server_state(d_dir, st, user=user)

    run_env = _data_env(d_dir)
    with ui.Spinner(t("ob_step_harden")):
        run_cmd(["bash", str(repo_root / "system/harden.sh")], cwd=repo_root, capture=True, env=run_env)
    if "sso" in picked:
        with ui.Spinner(t("ob_step_admin_pass")):
            ensure_tinyauth_password(d_dir, template_root=repo_root, user=user)
    if picked:
        with ui.Spinner(t("ob_step_docker")):
            run_cmd(["bash", str(repo_root / "system/docker.sh")], cwd=repo_root, capture=True, env=run_env)
        with ui.Spinner(t("ob_step_compose")):
            compose_up(repo_root, d_dir, wait=False)
        with ui.Spinner(t("ob_step_routes")):
            run_cmd(["bash", str(repo_root / "system/routes.sh")], cwd=repo_root, check=False, capture=True, env=run_env)
    else:
        compose_down(repo_root, d_dir)

    removed_ids = set(prev_profiles) - set(picked)
    if "monitoring" in removed_ids:
        for m_id in ("beszel", "dozzle", "cup"):
            if m_id not in picked:
                removed_ids.add(m_id)
    if removed_ids:
        teardown_serve_for_ids(d_dir, removed_ids, user=user)

    show_access_card(repo_root, d_dir)


def action_switch_domain(repo_root: Path = REPO_ROOT, data_dir: Path | None = None) -> None:
    if not require_root():
        return
    d_dir = data_dir or resolve_data_dir(repo_root)
    user = get_server_user(d_dir)
    env_path = ensure_env_file(d_dir, template_root=repo_root, user=user)
    env = read_env(env_path)
    current = env.get("SERVER_DOMAIN", "")
    if current and current != "example.com":
        ui.info(t("domain_current", domain=current))
    ip = detect_public_ipv4()
    if ip:
        ui.dim(t("dom_dns_hint", ip=ip))

    new_domain = ui.prompt_text(t("domain_new_prompt"), default="", validator=lambda v: None if (not v or is_valid_domain(v)) else t("dom_err"))
    target = new_domain or current
    if not is_valid_domain(target):
        ui.err(t("dom_err"))
        return
    if new_domain and new_domain != current:
        updates = {"SERVER_DOMAIN": new_domain}
        cur_email = env.get("ACME_EMAIL", "")
        if not cur_email or cur_email.endswith(f"@{current}") or cur_email == "admin@example.com":
            updates["ACME_EMAIL"] = f"admin@{new_domain}"
        set_env_vars(env_path, updates, user=user)
        with ui.Spinner(t("ob_step_compose")):
            compose_up(repo_root, d_dir, wait=False)

    with ui.Spinner(t("ob_step_routes")):
        run_cmd(["bash", str(repo_root / "system/routes.sh")], cwd=repo_root, capture=True, env=_data_env(d_dir))
    ui.ok(t("domain_switched", domain=read_env(env_path).get("SERVER_DOMAIN", target)))
    show_access_card(repo_root, d_dir)


def action_connect_passkeys(repo_root: Path = REPO_ROOT, data_dir: Path | None = None) -> None:
    if not require_root():
        return
    d_dir = data_dir or resolve_data_dir(repo_root)
    user = get_server_user(d_dir)
    env_path = ensure_env_file(d_dir, template_root=repo_root, user=user)
    env = read_env(env_path)
    domain = env.get("SERVER_DOMAIN", "")
    auth_sub = env.get("SUBDOMAIN_AUTH", "auth")
    login_sub = env.get("SUBDOMAIN_LOGIN", "login")
    if not is_valid_domain(domain):
        ui.err(t("dom_err"))
        return

    ui.info(t("pk_intro"))
    set_env_vars(env_path, {"COMPOSE_PROFILES": ",".join(normalize_profiles(active_profiles(env_path) + ["sso", "passkeys"]))}, user=user)
    ensure_secrets(env_path, user=user)
    with ui.Spinner(t("pk_starting", auth_sub=auth_sub, domain=domain)):
        compose_up(repo_root, d_dir, wait=True)
        run_cmd(["bash", str(repo_root / "system/routes.sh")], cwd=repo_root, capture=True, env=_data_env(d_dir))

    print(ui.bar())
    ui.info(t("pk_step1", auth_sub=auth_sub, domain=domain))
    ui.info(t("pk_step2"))
    ui.info(t("pk_callback", login_sub=login_sub, domain=domain))
    print(ui.bar())

    cid = ui.prompt_text(t("pk_cid"), validator=lambda v: None if v else "Required")
    csec = ui.prompt_text(t("pk_csec"), secret=True, validator=lambda v: None if v else "Required")
    drop_pass = ui.confirm(t("pk_drop_pass"), default=True)
    updates = {"TINYAUTH_POCKETID_CLIENT_ID": cid, "TINYAUTH_POCKETID_CLIENT_SECRET": csec, "TINYAUTH_OAUTH_AUTOREDIRECT": "pocketid"}
    if drop_pass:
        updates["TINYAUTH_USERS"] = ""
        (d_dir / "credentials" / "admin-panel.env").unlink(missing_ok=True)
    set_env_vars(env_path, updates, user=user)
    with ui.Spinner(t("ob_step_compose")):
        compose_up(repo_root, d_dir, wait=False)
        run_cmd(["bash", str(repo_root / "system/routes.sh")], cwd=repo_root, capture=True, env=_data_env(d_dir))
    ui.ok(t("pk_done"))


def create_project_database(
    db_name: str,
    db_user: str = "",
    data_dir: Path | None = None,
    *,
    repo_root: Path | None = None,
) -> Path:
    """Create isolated PostgreSQL 18 role + DB with 0600 credentials persisted before SQL."""
    target_dir = data_dir or repo_root or REPO_ROOT
    role = db_user or f"{db_name}_user"
    if not is_valid_pg_ident(db_name) or not is_valid_pg_ident(role):
        raise ValueError("Names must match ^[a-z_][a-z0-9_]*$ (max 63 chars).")
    if os.geteuid() != 0:
        raise PermissionError(t("need_root"))

    cred_dir = target_dir / "credentials"
    if target_dir.is_symlink() or cred_dir.is_symlink():
        raise RuntimeError(f"Refusing symlinked credentials path: {cred_dir}")
    cred_dir.mkdir(parents=True, exist_ok=True)
    dir_fd = os.open(str(cred_dir), os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
    try:
        os.fchmod(dir_fd, 0o700)
    finally:
        os.close(dir_fd)
    chown_to_server_user(cred_dir)
    secret_file = cred_dir / f"{db_name}.env"
    if secret_file.is_symlink():
        raise RuntimeError(f"Refusing symlinked secret file: {secret_file}")

    lock_override = os.environ.get("SERVER_DB_LOCK_FILE", "").strip()
    if lock_override:
        lock_file = Path(lock_override)
        lock_file.parent.mkdir(parents=True, exist_ok=True)
    else:
        run_lock_dir = Path("/run/serverup")
        try:
            run_lock_dir.mkdir(parents=True, exist_ok=True)
            os.chmod(run_lock_dir, 0o700)
            lock_file = run_lock_dir / "db-create.lock"
        except OSError:
            lock_file = Path(tempfile.gettempdir()) / f"serverup-db-{os.getuid()}.lock"

    lock_fd = os.open(str(lock_file), os.O_WRONLY | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0), 0o600)
    with os.fdopen(lock_fd, "w", encoding="utf-8") as lock_fh:
        try:
            fcntl.flock(lock_fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            raise RuntimeError("Another database creation is already running.") from exc
        if secret_file.exists():
            raise RuntimeError(f"Credentials already exist: {secret_file}")
        if "data-postgres" not in run_cmd(["docker", "ps", "--format", "{{.Names}}"], capture=True).stdout.splitlines():
            raise RuntimeError("PostgreSQL container data-postgres is not running.")

        def pg(sql: str | None = None, extra: list[str] | None = None) -> subprocess.CompletedProcess:
            return subprocess.run(
                ["docker", "exec", "-i", "data-postgres", "sh", "-ec",
                 'exec psql -X -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d "${POSTGRES_DB:-postgres}" "$@"',
                 "sh", *(extra or [])],
                input=sql, text=True, capture_output=True,
            )

        exists = pg(extra=["-At", "-c", f"SELECT (EXISTS (SELECT 1 FROM pg_roles WHERE rolname = '{role}') OR EXISTS (SELECT 1 FROM pg_database WHERE datname = '{db_name}'))::int"])
        if exists.returncode != 0 or exists.stdout.strip() != "0":
            raise RuntimeError("Database or role already exists; no changes made.")

        password = secrets.token_hex(24)
        open_flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
        fd = os.open(str(secret_file), open_flags, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(f"DATABASE_URL=postgresql://{role}:{password}@data-postgres:5432/{db_name}?schema=public\n")
        chown_to_server_user(secret_file)

        if pg(f'CREATE ROLE "{role}" LOGIN CONNECTION LIMIT 20 PASSWORD \'{password}\';\n').returncode != 0:
            raise RuntimeError(f"Role creation incomplete (credentials retained at {secret_file}).")
        if pg(f'CREATE DATABASE "{db_name}" OWNER "{role}" ALLOW_CONNECTIONS false;\n').returncode != 0:
            if pg(f'DROP ROLE "{role}";\n').returncode == 0:
                secret_file.unlink(missing_ok=True)
                raise RuntimeError("Database creation failed; new role cleaned up safely.")
            raise RuntimeError(f"Database creation uncertain; credentials retained at {secret_file}.")
        if pg(
            f'REVOKE CONNECT, TEMPORARY ON DATABASE template1 FROM PUBLIC;\n'
            f'REVOKE CONNECT ON DATABASE "{db_name}" FROM PUBLIC;\n'
            f'ALTER DATABASE "{db_name}" ALLOW_CONNECTIONS true;\n'
        ).returncode != 0:
            raise RuntimeError(f"Privilege lock failed; credentials retained at {secret_file}.")
    return secret_file


def action_create_db(data_dir: Path = REPO_ROOT) -> None:
    if not require_root():
        return
    name = ui.prompt_text(t("db_name_prompt"), validator=lambda v: None if is_valid_pg_ident(v) else "Use lowercase a-z, 0-9, _.")
    user = ui.prompt_text(t("db_user_prompt", default=f"{name}_user"), default=f"{name}_user",
                          validator=lambda v: None if is_valid_pg_ident(v) else "Invalid role name.")
    with ui.Spinner(f"PostgreSQL: {name}"):
        secret_file = create_project_database(name, user, data_dir)
    ui.ok(t("db_done", db=name, path=secret_file))
    ui.dim(t("db_network_hint"))


def create_s3_bucket(bucket: str) -> None:
    if not is_valid_bucket(bucket):
        raise ValueError("Invalid bucket name (lowercase a-z, 0-9, '.', '-'; 3-63 chars).")
    if os.geteuid() != 0:
        raise PermissionError(t("need_root"))
    running = set(run_cmd(["docker", "ps", "--format", "{{.Names}}"], capture=True).stdout.splitlines())
    if "data-rustfs" in running:
        run_cmd(["docker", "exec", "data-rustfs", "sh", "-ec",
                 'HOME=$(mktemp -d); chmod 700 "$HOME"; trap \'rm -rf "$HOME"\' EXIT; export HOME; '
                 'rc alias set local http://127.0.0.1:9000 "$RUSTFS_ACCESS_KEY" "$RUSTFS_SECRET_KEY" >/dev/null; '
                 'rc ls "local/$1" >/dev/null 2>&1 || rc mb "local/$1"', "sh", bucket], capture=True)
    elif "data-backup" in running:
        run_cmd(["docker", "exec", "data-backup", "sh", "-ec",
                 'export AWS_ACCESS_KEY_ID="$S3_ACCESS_KEY" AWS_SECRET_ACCESS_KEY="$S3_SECRET_KEY" AWS_DEFAULT_REGION=us-east-1; '
                 'aws --endpoint-url http://rustfs:9000 s3api head-bucket --bucket "$1" >/dev/null 2>&1 || '
                 'aws --endpoint-url http://rustfs:9000 s3 mb "s3://$1"', "sh", bucket], capture=True)
    else:
        raise RuntimeError("Neither data-rustfs nor data-backup container is running.")


def action_create_s3() -> None:
    if not require_root():
        return
    bucket = ui.prompt_text(t("s3_name_prompt"), validator=lambda v: None if is_valid_bucket(v) else "Invalid S3 bucket name.")
    with ui.Spinner(f"RustFS: {bucket}"):
        create_s3_bucket(bucket)
    ui.ok(t("s3_done", bucket=bucket))


def run_doctor(repo_root: Path = REPO_ROOT, data_dir: Path | None = None) -> int:
    if os.geteuid() != 0:
        ui.err(t("need_root"))
        return 1
    d_dir = data_dir or resolve_data_dir(repo_root)
    env, st, profiles = read_env(d_dir / ".env"), load_server_state(d_dir), set(active_profiles(d_dir / ".env"))
    failures = 0

    def check(label: str, cmd: list[str]) -> bool:
        nonlocal failures
        try:
            if subprocess.run(cmd, capture_output=True, text=True, timeout=15).returncode == 0:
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

    sec = get_security_settings(d_dir)
    if sec["firewall_mode"] == "external":
        ui.ok("External firewall mode (UFW & DOCKER-USER managed outside serverup)")
    else:
        try:
            ufw_out = subprocess.run(["ufw", "status"], capture_output=True, text=True, timeout=10)
            ufw_ok = ufw_out.returncode == 0 and "Status: active" in ufw_out.stdout
        except OSError:
            ufw_ok = False
        ui.ok("UFW active") if ufw_ok else (ui.err("UFW inactive"), (failures := failures + 1))
        check("UFW boot service enabled", ["systemctl", "is-enabled", "--quiet", "ufw"])
        if shutil.which("iptables"):
            ipt = subprocess.run(["iptables", "-S", "DOCKER-USER"], capture_output=True, text=True, timeout=10)
            ui.ok("Kernel DOCKER-USER chain active") if (ipt.returncode == 0 and "-A DOCKER-USER -j DROP" in ipt.stdout.splitlines()) else (ui.err("Kernel DOCKER-USER default DROP missing"), (failures := failures + 1))
    ips_ok = False
    try:
        if (
            subprocess.run(["systemctl", "is-active", "--quiet", "crowdsec"], capture_output=True, timeout=10).returncode == 0
            and subprocess.run(["systemctl", "is-active", "--quiet", "crowdsec-firewall-bouncer"], capture_output=True, timeout=10).returncode == 0
        ):
            ui.ok("CrowdSec IPS + firewall bouncer active")
            ips_ok = True
    except OSError:
        pass
    if not ips_ok:
        try:
            if shutil.which("fail2ban-client") and subprocess.run(["fail2ban-client", "status", "sshd"], capture_output=True, timeout=10).returncode == 0:
                ui.ok("Fail2Ban sshd jail active")
                ips_ok = True
        except OSError:
            pass
    if not ips_ok:
        try:
            if subprocess.run(["systemctl", "is-active", "--quiet", "reaction"], capture_output=True, timeout=10).returncode == 0:
                ui.ok("Reaction IPS active (legacy)")
                ips_ok = True
        except OSError:
            pass
    if not ips_ok:
        ui.err("Intrusion prevention inactive")
        failures += 1

    if st.get("shell"):
        check("Terminal shell (zsh)", ["which", "zsh"])
        check("Prompt (Starship)", ["which", "starship"])
    if st.get("agents_enabled"):
        check("RAM guard (earlyoom)", ["systemctl", "is-active", "--quiet", "earlyoom"])
        check("Node.js runtime", ["which", "node"])
        check("GitHub CLI (gh)", ["which", "gh"])
    if profiles or st.get("web_enabled") or sec["deploy_engine"] != "none":
        check("Docker daemon", ["docker", "info"])
    if profiles:
        check("Network: data-app", ["docker", "network", "inspect", "data-app"])
        check("Network: edge-proxy", ["docker", "network", "inspect", "edge-proxy"])
    failures += run_engine_doctor(d_dir, check, http_check, run_fn=subprocess.run)
    if "sso" in profiles:
        http_check("Tinyauth gate", f"http://127.0.0.1:{env.get('TINYAUTH_PORT', '3010')}/api/healthz")
    if "passkeys" in profiles:
        http_check("Pocket ID", f"http://127.0.0.1:{env.get('POCKET_ID_PORT', '1411')}/healthz", ("200", "204"))
    if "postgres" in profiles:
        check("PostgreSQL 18 query", ["docker", "exec", "data-postgres", "sh", "-ec",
              'PGPASSWORD="$POSTGRES_PASSWORD" psql -X -h 127.0.0.1 -U "$POSTGRES_USER" -d "${POSTGRES_DB:-postgres}" -v ON_ERROR_STOP=1 -At -c "SELECT 1"'])
    if "valkey" in profiles:
        v = subprocess.run(["docker", "exec", "data-valkey", "sh", "-ec", 'REDISCLI_AUTH="$VALKEY_PASSWORD" valkey-cli ping'], capture_output=True, text=True, timeout=15)
        ui.ok("Valkey 9 PONG") if (v.returncode == 0 and v.stdout.strip() == "PONG") else (ui.err("Valkey 9"), (failures := failures + 1))
    if "whodb" in profiles:
        http_check("WhoDB", f"http://127.0.0.1:{env.get('WHODB_PORT', '8080')}/health")
    if "rustfs" in profiles:
        http_check("RustFS readiness", "http://127.0.0.1:9000/health/ready", docker_container="data-rustfs")
    if "databasus" in profiles:
        http_check("Databasus", f"http://127.0.0.1:{env.get('DATABASUS_PORT', '4005')}/", ("200", "301", "302", "307", "308"))
    if "monitoring" in profiles or "beszel" in profiles:
        http_check("Beszel", f"http://127.0.0.1:{env.get('BESZEL_PORT', '8090')}/api/health")
    if "monitoring" in profiles or "dozzle" in profiles:
        http_check("Dozzle", f"http://127.0.0.1:{env.get('DOZZLE_PORT', '8082')}/healthcheck")
    if "monitoring" in profiles or "cup" in profiles:
        http_check("Cup", f"http://127.0.0.1:{env.get('CUP_PORT', '8000')}/", ("200", "301", "302"))
    if "mail" in profiles:
        http_check("Stalwart mail", "http://127.0.0.1:8080/healthz/live", docker_container="data-stalwart")
    if "wg-easy" in profiles:
        http_check("WireGuard UI", f"http://127.0.0.1:{env.get('WG_EASY_PORT', '51821')}/", ("200", "301", "302"))
    if "proxy" in profiles:
        check("GOST SOCKS5", ["docker", "exec", "data-proxy", "nc", "-z", "-w", "5", "127.0.0.1", "1080"])
        check("GOST HTTP", ["docker", "exec", "data-proxy", "nc", "-z", "-w", "5", "127.0.0.1", "1081"])
    if "backup-cli" in profiles:
        check("CLI backup timer", ["systemctl", "is-active", "--quiet", "data-backup.timer"])
    failures += check_tailscale_serve_doctor(d_dir)

    summary = f"Diagnostics finished: {failures} failed check(s)."
    ui.ok(summary) if failures == 0 else ui.err(summary)
    return 0 if failures == 0 else 1


def generate_redacted_report(data_dir: Path = REPO_ROOT) -> Path:
    reports_dir = data_dir / "reports"
    if data_dir.is_symlink() or reports_dir.is_symlink():
        raise RuntimeError(f"Refusing symlinked reports directory: {reports_dir}")
    reports_dir.mkdir(parents=True, exist_ok=True)
    os.chmod(reports_dir, 0o700)
    chown_to_server_user(reports_dir)

    os_label = "unknown"
    if Path("/etc/os-release").is_file():
        kv = read_env(Path("/etc/os-release"))
        os_label = f"{kv.get('ID', 'linux')} {kv.get('VERSION_ID', 'unknown')}"
    profiles, env, st = active_profiles(data_dir / ".env"), read_env(data_dir / ".env"), load_server_state(data_dir)
    domain = env.get("SERVER_DOMAIN", "")
    domain_kind = "none" if (not domain or domain == "example.com") else ("temporary (sslip/nip)" if is_temp_domain(domain) else "custom")

    def _safe_out(cmd: list[str], fallback: str = "unknown") -> str:
        try:
            return subprocess.check_output(cmd, text=True, timeout=4, stderr=subprocess.DEVNULL).strip() or fallback
        except Exception:
            return fallback

    docker_lines = [l for l in _safe_out(["docker", "ps", "--format", "{{.Status}}"], "").splitlines() if l.strip()]
    healthy = sum(1 for l in docker_lines if "Up " in l and "unhealthy" not in l)
    disk_pct = "unknown"
    try:
        stv = os.statvfs("/")
        if stv.f_blocks > 0:
            disk_pct = f"{int((stv.f_blocks - stv.f_bfree) * 100 / stv.f_blocks)}%"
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
        f"role: {infer_server_role(data_dir)}",
        f"deploy_engine: {get_deploy_engine(data_dir)}",
        f"firewall_mode: {get_security_settings(data_dir)['firewall_mode']}",
        f"shell_style: {st.get('shell_style', 'none')}",
        f"ai_tools_count: {len(st.get('ai_tools', []))}",
        f"tcp_congestion_control: {_safe_out(['sysctl', '-n', 'net.ipv4.tcp_congestion_control'])}",
        f"ufw: {'active' if 'Status: active' in _safe_out(['ufw', 'status'], '') else 'inactive'}",
        f"docker_user_chain: {'hardened' if '-A DOCKER-USER -j DROP' in _safe_out(['iptables', '-S', 'DOCKER-USER'], '').splitlines() else 'missing'}",
        f"domain_mode: {domain_kind}",
        f"active_profiles: {','.join(profiles) if profiles else 'base'}",
        f"containers_running: {healthy}/{len(docker_lines)}",
        "redaction: no IPs, hostnames, domains, usernames, repo URLs, keys, tokens, or raw logs included.",
    ]) + "\n"
    open_flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(str(out_file), open_flags, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write(content)
    chown_to_server_user(out_file)
    return out_file


def run_docker_hygiene(data_dir: Path = REPO_ROOT) -> int:
    keep_cache = os.environ.get("KEEP_BUILD_CACHE") or read_env(data_dir / ".env").get("KEEP_BUILD_CACHE") or "3GB"
    lock_path = Path(os.environ.get("SERVER_HYGIENE_LOCK") or "/run/serverup/hygiene.lock")
    backup_lock = Path(os.environ.get("SERVER_BACKUP_LOCK_FILE") or "/run/serverup/backup.lock")
    for lp in (lock_path, backup_lock):
        lp.parent.mkdir(parents=True, exist_ok=True)
        if str(lp.parent) == "/run/serverup":
            os.chmod(lp.parent, 0o700)
    with open(lock_path, "w") as lf, open(backup_lock, "w") as bf:
        try:
            fcntl.flock(lf.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            fcntl.flock(bf.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            return 0
        fcntl.flock(bf.fileno(), fcntl.LOCK_UN)
        subprocess.run(["docker", "container", "prune", "-f", "--filter", "until=1h", "--filter", "label=com.docker.compose.project=serverup"], capture_output=True)
        subprocess.run(["docker", "image", "prune", "-f"], capture_output=True)
        if subprocess.run(["docker", "builder", "prune", "-f", "--reserved-space=1GB", f"--max-used-space={keep_cache}"], capture_output=True).returncode != 0:
            subprocess.run(["docker", "builder", "prune", "-f", f"--keep-storage={keep_cache}"], capture_output=True)
    return 0
