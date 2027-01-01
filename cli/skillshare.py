"""SkillShare hub: universal skills/rules repo sync + password-protected HTTPS Web UI."""

from __future__ import annotations

import os
from pathlib import Path
import re
import secrets
import shutil
import socket
import subprocess
import tempfile
import time

try:
    import pwd
except ImportError:
    pwd = None

from cli import ui
from cli.catalog import (
    ip_to_sslip,
    is_opsh_cloud_domain,
    is_temp_domain,
    is_valid_domain,
    is_valid_repo_spec,
    normalize_domain,
)
from cli.engines import detect_public_ipv4
from cli.github import _get_gh_account, _resolve_actor, _run_as_user, setup_github_full
from cli.i18n import t
from cli.state import (
    REPO_ROOT,
    get_deploy_engine,
    get_security_settings,
    get_server_user,
    get_user_home,
    load_server_state,
    read_env,
    resolve_data_dir,
    save_server_state,
)

SKILLSHARE_UI_PORT = 19420
_OPENSHIP_EDGE_SITES = Path("/var/lib/openship/edge/sites-enabled")
_OPENSHIP_VHOST_NAME = "_serverup-skillshare.conf"
_OPENSHIP_HTPASSWD_NAME = "_serverup-skillshare.htpasswd"


def _chown_user(path: Path, user: str) -> None:
    if not user or pwd is None or os.geteuid() != 0:
        return
    try:
        pw = pwd.getpwnam(user)
        os.chown(path, pw.pw_uid, pw.pw_gid)
    except Exception:
        pass


def _atomic_write(path: Path, content: str, mode: int, user: str = "") -> None:
    if path.is_symlink() or path.parent.is_symlink():
        raise RuntimeError(f"Refusing symlinked path: {path}")
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(content)
        os.chmod(tmp_name, mode)
        if user:
            _chown_user(Path(tmp_name), user)
        os.replace(tmp_name, path)
    except Exception:
        Path(tmp_name).unlink(missing_ok=True)
        raise


def _creds_path(data_dir: Path) -> Path:
    return data_dir / "credentials" / "skillshare-ui.env"


def save_skillshare_ui_credentials(
    data_dir: Path,
    *,
    domain: str,
    username: str,
    password: str,
    proxy_mode: str,
    user: str = "",
) -> Path:
    creds_dir = data_dir / "credentials"
    if creds_dir.is_symlink():
        raise RuntimeError(f"Refusing symlinked credentials directory: {creds_dir}")
    creds_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    os.chmod(creds_dir, 0o700)
    _chown_user(creds_dir, user)
    body = (
        f"SKILLSHARE_UI_DOMAIN={domain}\n"
        f"SKILLSHARE_UI_USER={username}\n"
        f"SKILLSHARE_UI_PASSWORD={password}\n"
        f"SKILLSHARE_UI_PROXY={proxy_mode}\n"
    )
    path = _creds_path(data_dir)
    _atomic_write(path, body, 0o600, user=user)
    return path


def load_skillshare_ui_credentials(data_dir: Path) -> dict[str, str]:
    path = _creds_path(data_dir)
    if not path.is_file() or path.is_symlink():
        return {}
    return read_env(path)


def clear_skillshare_ui_credentials(data_dir: Path) -> None:
    path = _creds_path(data_dir)
    if path.is_file() and not path.is_symlink():
        path.unlink(missing_ok=True)


def skillshare_ui_access_lines(data_dir: Path) -> list[str]:
    """Return Access Card ('My links & passwords') lines for SkillShare Web UI if enabled."""
    creds = load_skillshare_ui_credentials(data_dir)
    domain = creds.get("SKILLSHARE_UI_DOMAIN", "").strip()
    username = creds.get("SKILLSHARE_UI_USER", "").strip()
    password = creds.get("SKILLSHARE_UI_PASSWORD", "").strip()
    if not domain:
        return []
    lines = [
        t("card_skillshare_heading"),
        f"  https://{domain}",
    ]
    if username and password:
        lines.append(f"  {t('card_login')}:   {username}")
        lines.append(f"  {t('card_password')}:  {password}")
    return lines


def _wait_for_port(port: int, host: str = "127.0.0.1", timeout_sec: float = 12.0) -> bool:
    deadline = time.monotonic() + timeout_sec
    while time.monotonic() < deadline:
        try:
            with socket.create_connection((host, port), timeout=0.4):
                return True
        except OSError:
            time.sleep(0.3)
    return False


def _detect_caddy_bridge_gw() -> str:
    """Return the host gateway IP on Docker's edge-proxy network for Caddy reverse_proxy."""
    try:
        r = subprocess.run(
            ["docker", "network", "inspect", "-f", "{{(index .IPAM.Config 0).Gateway}}", "edge-proxy"],
            capture_output=True, text=True, timeout=5, check=False,
        )
        gw = (r.stdout or "").strip()
        if re.fullmatch(r"(10|172\.(1[6-9]|2[0-9]|3[0-1]))\.[0-9]{1,3}\.[0-9]{1,3}", gw):
            return gw
    except Exception:
        pass
    return "127.0.0.1"


def _ensure_skillshare_config(user: str, user_home: Path) -> None:
    """Ensure ~/.config/skillshare/config.yaml exists so `skillshare ui` starts cleanly on fresh servers."""
    cfg = user_home / ".config" / "skillshare" / "config.yaml"
    if cfg.is_file():
        return
    _run_as_user(
        user,
        user_home,
        ["skillshare", "init", "--no-copy", "--all-targets", "--no-git", "--no-skill"],
        capture=True,
        timeout=30,
    )


def _is_ui_service_active() -> bool:
    try:
        return subprocess.run(
            ["systemctl", "is-active", "--quiet", "serverup-agent-skillshare-ui.service"],
            capture_output=True, timeout=4, check=False,
        ).returncode == 0
    except Exception:
        return False


def _detect_edge_mode(data_dir: Path) -> str:
    """Detect active HTTPS edge proxy: 'openship', 'caddy', or 'none'."""
    if _OPENSHIP_EDGE_SITES.is_dir():
        try:
            r = subprocess.run(
                ["docker", "inspect", "-f", "{{.State.Running}}", "openship-edge"],
                capture_output=True, text=True, timeout=5, check=False,
            )
            if r.returncode == 0 and r.stdout.strip() == "true":
                return "openship"
        except Exception:
            pass
    if get_deploy_engine(data_dir) == "caddy":
        try:
            r = subprocess.run(
                ["docker", "inspect", "-f", "{{.State.Running}}", "server-caddy"],
                capture_output=True, text=True, timeout=5, check=False,
            )
            if r.returncode == 0 and r.stdout.strip() == "true":
                return "caddy"
        except Exception:
            pass
    return "none"


def _suggest_skillshare_domains(data_dir: Path, pub_ip: str = "") -> tuple[str, str]:
    """Return (free_sslip_subdomain, custom_subdomain_suggestion) for SkillShare Web UI."""
    cur_dom = normalize_domain(read_env(data_dir / ".env").get("SERVER_DOMAIN", ""))
    ip = pub_ip or detect_public_ipv4()
    free_dom = ""
    custom_dom = ""
    if cur_dom and is_temp_domain(cur_dom):
        free_dom = cur_dom if cur_dom.startswith("skills.") else f"skills.{cur_dom}"
    elif ip:
        free_dom = f"skills.{ip_to_sslip(ip)}"
    if cur_dom and is_valid_domain(cur_dom) and not is_temp_domain(cur_dom) and not is_opsh_cloud_domain(cur_dom):
        parts = cur_dom.split(".")
        base = ".".join(parts[1:]) if len(parts) >= 3 else cur_dom
        custom_dom = cur_dom if cur_dom.startswith("skills.") else f"skills.{base}"
    return free_dom, custom_dom


def _prompt_skillshare_domain(data_dir: Path) -> str:
    free_dom, custom_dom = _suggest_skillshare_domains(data_dir)
    opts: list[tuple[str, str]] = []
    if free_dom:
        opts.append(("free", ui.ico("cloud", t("ss_dom_free", domain=free_dom))))
    if custom_dom:
        opts.append(("suggested", ui.ico("web", t("ss_dom_suggested", domain=custom_dom))))
    opts.append(("custom", ui.ico("web", t("ss_dom_custom"))))

    while True:
        pick = ui.select(t("ss_dom_prompt"), opts, default=0) or "custom"
        if pick == "free" and free_dom:
            return free_dom
        if pick == "suggested" and custom_dom:
            ip = detect_public_ipv4() or "<VPS_IP>"
            ui.info(t("dom_dns_hint", ip=ip))
            return custom_dom
        ip = detect_public_ipv4() or "<VPS_IP>"
        ui.info(t("dom_dns_hint", ip=ip))
        try:
            raw = ui.prompt_text(
                t("ss_dom_enter"),
                default=custom_dom or "",
                validator=lambda v: (
                    t("dom_opsh_cloud_err")
                    if is_opsh_cloud_domain(v)
                    else (None if is_valid_domain(normalize_domain(v)) else t("dom_err"))
                ),
            )
            return normalize_domain(raw)
        except ui.GoBack:
            continue


def _hash_sha512_via_edge(password: str) -> str:
    """Hash Basic Auth password via openssl inside openship-edge (stdin only, never argv)."""
    res = subprocess.run(
        ["docker", "exec", "-i", "openship-edge", "openssl", "passwd", "-6", "-stdin"],
        input=password + "\n",
        capture_output=True, text=True, timeout=15, check=False,
    )
    if res.returncode != 0:
        raise RuntimeError((res.stderr or res.stdout or "openssl passwd failed").strip())
    hashed = (res.stdout or "").strip().splitlines()[-1].strip()
    if not hashed.startswith("$6$"):
        raise RuntimeError("Unexpected SHA-512 password hash output.")
    return hashed


def _issue_le_cert_via_openship_edge(domain: str, email: str) -> str:
    """Issue a Let's Encrypt cert via openship-edge's built-in certbot on alt-port 49180.
    Automatically retries with <prefix>.<IP>.nip.io if an .sslip.io domain hits LE rate limits.
    Returns the certified domain name.
    """
    candidates = [domain]
    if domain.endswith(".sslip.io"):
        candidates.append(domain[:-len(".sslip.io")] + ".nip.io")

    last_err = ""
    for cand in candidates:
        cert_file = Path(f"/etc/letsencrypt/live/{cand}/fullchain.pem")
        if cert_file.is_file():
            return cand
        cmd = [
            "docker", "exec", "openship-edge",
            "certbot", "certonly", "--standalone", "--http-01-port", "49180",
            "--non-interactive", "--agree-tos", "--keep-until-expiring",
            "-m", email, "-d", cand,
        ]
        res = subprocess.run(cmd, capture_output=True, text=True, timeout=120, check=False)
        if res.returncode == 0 and cert_file.is_file():
            return cand
        last_err = (res.stderr or res.stdout or "certbot failed").strip()
        if "too many certificates" not in last_err.lower() and "rate limit" not in last_err.lower():
            break
    raise RuntimeError(last_err or f"Could not issue SSL certificate for {domain}")


def build_openship_skillshare_vhost(domain: str, htpasswd_container_path: str) -> str:
    """Render a clean OpenResty HTTPS vhost with Basic Auth + ACME renewal passthrough."""
    return (
        f"# Managed by serverup — password-protected SkillShare Web UI ({domain})\n"
        "server {\n"
        "    listen 80;\n"
        "    include openship-ipv6/http.[i]nc;\n"
        f"    server_name {domain};\n"
        "    server_tokens off;\n"
        "\n"
        "    location ^~ /.well-known/acme-challenge/ {\n"
        "        proxy_pass http://127.0.0.1:49180;\n"
        "        proxy_set_header Host $host;\n"
        "    }\n"
        "\n"
        "    location / {\n"
        "        return 301 https://$host$request_uri;\n"
        "    }\n"
        "}\n"
        "\n"
        "server {\n"
        "    listen 443 ssl;\n"
        "    include openship-ipv6/https.[i]nc;\n"
        f"    server_name {domain};\n"
        "    server_tokens off;\n"
        "\n"
        f"    ssl_certificate /etc/letsencrypt/live/{domain}/fullchain.pem;\n"
        f"    ssl_certificate_key /etc/letsencrypt/live/{domain}/privkey.pem;\n"
        "    ssl_protocols TLSv1.2 TLSv1.3;\n"
        "\n"
        '    auth_basic "SkillShare";\n'
        f"    auth_basic_user_file {htpasswd_container_path};\n"
        "\n"
        "    location / {\n"
        f"        proxy_pass http://127.0.0.1:{SKILLSHARE_UI_PORT};\n"
        "        proxy_http_version 1.1;\n"
        "        proxy_set_header Host $host;\n"
        "        proxy_set_header X-Real-IP $remote_addr;\n"
        "        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;\n"
        "        proxy_set_header X-Forwarded-Proto https;\n"
        '        proxy_set_header Authorization "";\n'
        "        proxy_set_header Upgrade $http_upgrade;\n"
        '        proxy_set_header Connection "upgrade";\n'
        "        proxy_read_timeout 3600s;\n"
        "        proxy_buffering off;\n"
        "    }\n"
        "}\n"
    )


def _deploy_openship_edge_vhost(domain: str, username: str, password: str, email: str) -> str:
    """Issue Let's Encrypt cert, write Basic Auth vhost into openship-edge, validate and reload."""
    certified_domain = _issue_le_cert_via_openship_edge(domain, email)
    pw_hash = _hash_sha512_via_edge(password)

    htpasswd_host = _OPENSHIP_EDGE_SITES / _OPENSHIP_HTPASSWD_NAME
    vhost_host = _OPENSHIP_EDGE_SITES / _OPENSHIP_VHOST_NAME
    htpasswd_in_edge = f"/usr/local/openresty/nginx/conf/sites-enabled/{_OPENSHIP_HTPASSWD_NAME}"

    # OpenResty workers run as nobody -> 0644 required for htpasswd (contains salted SHA-512 hash only)
    _atomic_write(htpasswd_host, f"{username}:{pw_hash}\n", 0o644)
    _atomic_write(vhost_host, build_openship_skillshare_vhost(certified_domain, htpasswd_in_edge), 0o644)

    test_res = subprocess.run(
        ["docker", "exec", "openship-edge", "openresty", "-t"],
        capture_output=True, text=True, timeout=15, check=False,
    )
    if test_res.returncode != 0:
        vhost_host.unlink(missing_ok=True)
        htpasswd_host.unlink(missing_ok=True)
        raise RuntimeError((test_res.stderr or test_res.stdout or "openresty -t failed").strip())

    rel = subprocess.run(
        ["docker", "exec", "openship-edge", "openresty", "-s", "reload"],
        capture_output=True, text=True, timeout=15, check=False,
    )
    if rel.returncode != 0:
        raise RuntimeError((rel.stderr or rel.stdout or "openresty reload failed").strip())
    return certified_domain


def _remove_openship_edge_vhost() -> None:
    vhost_host = _OPENSHIP_EDGE_SITES / _OPENSHIP_VHOST_NAME
    htpasswd_host = _OPENSHIP_EDGE_SITES / _OPENSHIP_HTPASSWD_NAME
    removed = False
    for p in (vhost_host, htpasswd_host):
        if p.is_file() and not p.is_symlink():
            p.unlink(missing_ok=True)
            removed = True
    if removed:
        subprocess.run(["docker", "exec", "openship-edge", "openresty", "-s", "reload"], capture_output=True, timeout=15, check=False)


def _deploy_caddy_vhost(
    data_dir: Path,
    domain: str,
    username: str,
    password: str,
    *,
    upstream_host: str = "host.docker.internal",
    user: str = "",
) -> str:
    res = subprocess.run(
        ["docker", "exec", "-i", "server-caddy", "caddy", "hash-password"],
        input=password, capture_output=True, text=True, timeout=20, check=False,
    )
    if res.returncode != 0:
        raise RuntimeError((res.stderr or res.stdout or "caddy hash-password failed").strip())
    pw_hash = (res.stdout or "").strip().splitlines()[-1].strip()
    caddy_site = data_dir / "caddy" / "sites" / "skillshare.caddy"
    body = (
        f"# Managed by serverup — password-protected SkillShare Web UI\n"
        f"{domain} {{\n"
        "    basic_auth {\n"
        f"        {username} {pw_hash}\n"
        "    }\n"
        f"    reverse_proxy {upstream_host}:{SKILLSHARE_UI_PORT} {{\n"
        "        header_up -Authorization\n"
        "    }\n"
        "}\n"
    )
    _atomic_write(caddy_site, body, 0o644, user=user)
    subprocess.run(
        ["docker", "exec", "server-caddy", "caddy", "reload", "--config", "/etc/caddy/serverup/Caddyfile"],
        capture_output=True, timeout=15, check=False,
    )
    return domain


def _remove_caddy_vhost(data_dir: Path) -> None:
    caddy_site = data_dir / "caddy" / "sites" / "skillshare.caddy"
    if caddy_site.is_file() and not caddy_site.is_symlink():
        caddy_site.unlink(missing_ok=True)
        subprocess.run(
            ["docker", "exec", "server-caddy", "caddy", "reload", "--config", "/etc/caddy/serverup/Caddyfile"],
            capture_output=True, timeout=15, check=False,
        )


def _run_agents_sh(repo_root: Path, args: list[str], env: dict[str, str] | None = None) -> None:
    res = subprocess.run(
        ["bash", str(repo_root / "system/agents.sh"), *args],
        cwd=str(repo_root), stdin=subprocess.DEVNULL, capture_output=True, text=True, check=False, env=env,
    )
    if res.returncode != 0:
        raise RuntimeError((res.stderr or res.stdout or f"Exit code {res.returncode}").strip())


def enable_skillshare_web_ui(repo_root: Path, data_dir: Path, *, rotate_password_only: bool = False) -> bool:
    """Enable password-protected HTTPS subdomain for SkillShare Web UI (Openship edge or Caddy)."""
    if os.geteuid() != 0:
        ui.err(t("need_root"))
        return False
    user = get_server_user(data_dir)
    user_home = get_user_home(user) if user else None
    if not user or not user_home:
        ui.err(t("ai_no_user"))
        return False

    edge_mode = _detect_edge_mode(data_dir)
    if edge_mode == "none":
        ui.warn(t("ss_ui_no_edge"))
        return False

    # Ensure skillshare CLI is installed
    has_ss = bool(shutil.which("skillshare") or (user_home / ".local/bin/skillshare").is_file())
    if not has_ss:
        with ui.Spinner(t("ai_installing_tool", name="SkillShare")):
            _run_agents_sh(repo_root, ["install", user, "skillshare"])

    cur_creds = load_skillshare_ui_credentials(data_dir)
    if rotate_password_only and cur_creds.get("SKILLSHARE_UI_DOMAIN"):
        domain = cur_creds["SKILLSHARE_UI_DOMAIN"]
    else:
        domain = _prompt_skillshare_domain(data_dir)

    username = "admin"
    password = secrets.token_urlsafe(14)
    email = read_env(data_dir / ".env").get("ACME_EMAIL", "").strip() or f"admin@{domain}"

    bind_host = "127.0.0.1" if edge_mode == "openship" else _detect_caddy_bridge_gw()
    with ui.Spinner(t("ss_ui_starting_ssl", domain=domain)):
        if edge_mode == "openship":
            certified_domain = _deploy_openship_edge_vhost(domain, username, password, email)
        else:
            certified_domain = _deploy_caddy_vhost(
                data_dir, domain, username, password, upstream_host=bind_host, user=user,
            )

    svc_env = dict(
        os.environ,
        SKILLSHARE_UI_HOST=bind_host,
        SKILLSHARE_UI_ORIGIN=f"https://{certified_domain}",
    )
    with ui.Spinner(t("ss_ui_starting_svc")):
        _ensure_skillshare_config(user, user_home)
        _run_agents_sh(repo_root, ["service", user, "skillshare-ui", "enable"], env=svc_env)
        if not _wait_for_port(SKILLSHARE_UI_PORT, host=bind_host, timeout_sec=12.0):
            tail = subprocess.run(
                ["journalctl", "-u", "serverup-agent-skillshare-ui.service", "-n", "6", "--no-pager"],
                capture_output=True, text=True, timeout=5, check=False,
            )
            raise RuntimeError((tail.stdout or tail.stderr or "SkillShare Web UI failed to start").strip())

    save_skillshare_ui_credentials(
        data_dir, domain=certified_domain, username=username, password=password, proxy_mode=edge_mode, user=user,
    )
    st = load_server_state(data_dir)
    ai_tools = set(st.get("ai_tools", []))
    ai_tools.add("skillshare")
    st["ai_tools"] = sorted(ai_tools)
    st["skillshare_ui_domain"] = certified_domain
    st["skillshare_ui_enabled"] = True
    save_server_state(data_dir, st, user=user)

    ui.ok(t("ss_ui_ready"))
    ui.note_box(t("card_skillshare_heading"), [
        f"  https://{certified_domain}",
        f"  {t('card_login')}:   {username}",
        f"  {t('card_password')}:  {password}",
        "",
        f"  {t('ss_ui_saved_hint')}",
    ])
    return True


def disable_skillshare_web_ui(repo_root: Path, data_dir: Path) -> None:
    if os.geteuid() != 0:
        ui.err(t("need_root"))
        return
    user = get_server_user(data_dir)
    with ui.Spinner(t("ss_ui_stopping")):
        if user:
            try:
                _run_agents_sh(repo_root, ["service", user, "skillshare-ui", "disable"])
            except Exception:
                pass
        _remove_openship_edge_vhost()
        _remove_caddy_vhost(data_dir)
        clear_skillshare_ui_credentials(data_dir)
        st = load_server_state(data_dir)
        st["skillshare_ui_enabled"] = False
        st.pop("skillshare_ui_domain", None)
        save_server_state(data_dir, st, user=user)
    ui.ok(t("ss_ui_disabled"))


def _resolve_skills_repo_dir(data_dir: Path, user_home: Path, repo_spec: str = "") -> Path:
    st = load_server_state(data_dir)
    saved = str(st.get("skills_repo_dir") or "").strip()
    if saved and Path(saved).is_absolute():
        return Path(saved)
    tail = repo_spec.rstrip("/").rsplit("/", 1)[-1] if repo_spec else "skills-repo"
    if tail.endswith(".git"):
        tail = tail[:-4]
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}", tail):
        tail = "skills-repo"
    direct = user_home / tail
    if (direct / ".git").is_dir():
        return direct
    proj_dir = str(get_security_settings(data_dir).get("projects_dir") or "Github")
    return user_home / proj_dir / tail


def connect_skills_repo(repo_root: Path, data_dir: Path) -> bool:
    """Connect any GitHub skills/rules repo (plain skills repo OR full repo with install.sh)."""
    actor = _resolve_actor(data_dir)
    if not actor:
        ui.err(t("ai_no_user"))
        return False
    user, user_home = actor

    gh_acct = _get_gh_account(user, user_home)
    if not gh_acct:
        ui.info(t("ss_need_gh"))
        if not setup_github_full(data_dir, force_login=True):
            return False

    st = load_server_state(data_dir)
    default_repo = str(st.get("skills_repo") or "").strip()
    repo_spec = ui.prompt_text(
        t("ss_repo_prompt"),
        default=default_repo,
        validator=lambda v: None if is_valid_repo_spec(v) else t("ai_repo_err"),
    )

    # Ensure skillshare is installed
    if os.geteuid() == 0 and not (shutil.which("skillshare") or (user_home / ".local/bin/skillshare").is_file()):
        with ui.Spinner(t("ai_installing_tool", name="SkillShare")):
            _run_agents_sh(repo_root, ["install", user, "skillshare"])

    target_dir = _resolve_skills_repo_dir(data_dir, user_home, repo_spec)
    if target_dir.is_symlink():
        raise RuntimeError(f"Refusing symlinked directory: {target_dir}")

    with ui.Spinner(t("ss_cloning", repo=repo_spec)):
        if (target_dir / ".git").is_dir():
            res = _run_as_user(user, user_home, ["git", "-C", str(target_dir), "pull", "--ff-only"], capture=True, timeout=45)
        else:
            target_dir.parent.mkdir(parents=True, exist_ok=True)
            _chown_user(target_dir.parent, user)
            if repo_spec.startswith(("https://", "git@")):
                res = _run_as_user(user, user_home, ["git", "clone", "--", repo_spec, str(target_dir)], capture=True, timeout=60)
            else:
                res = _run_as_user(user, user_home, ["gh", "repo", "clone", repo_spec, str(target_dir)], capture=True, timeout=60)
        if res.returncode != 0:
            raise RuntimeError((res.stderr or res.stdout or "clone failed").strip())

    rules_profile = str(st.get("skills_rules_profile") or "")
    installer = target_dir / "install.sh"
    if installer.is_file() and not installer.is_symlink():
        if ui.confirm(t("ss_run_installer_confirm", path=str(installer)), default=True):
            with ui.Spinner(t("ss_running_installer")):
                r_inst = _run_as_user(user, user_home, ["bash", str(installer)], capture=True, timeout=180)
            if r_inst.returncode != 0:
                raise RuntimeError((r_inst.stderr or r_inst.stdout or "install.sh failed").strip())
            update_rules_bin = user_home / ".local/bin/update-rules"
            if update_rules_bin.is_file():
                pick = ui.select(t("ss_rules_profile_prompt"), [
                    ("server", ui.ico("shield", t("ss_rules_server")), t("ss_rules_server_hint")),
                    ("main", ui.ico("terminal", t("ss_rules_main")), t("ss_rules_main_hint")),
                    ("skip", ui.ico("back", t("ai_pair_skip")), ""),
                ], default=0, allow_cancel=True)
                if pick in ("server", "main"):
                    rules_profile = pick
                    flag = "--server" if pick == "server" else "--main"
                    with ui.Spinner(t("ss_applying_rules")):
                        _run_as_user(user, user_home, [str(update_rules_bin), flag], capture=True, timeout=60)
    else:
        src_dir = target_dir / "skills" if (target_dir / "skills").is_dir() else target_dir
        with ui.Spinner(t("ai_skillshare_syncing")):
            _run_as_user(
                user,
                user_home,
                ["skillshare", "init", "--source", str(src_dir), "--no-copy", "--all-targets", "--no-git", "--no-skill"],
                capture=True,
                timeout=30,
            )
            _run_as_user(user, user_home, ["skillshare", "sync", "--all"], capture=True, timeout=60)

    st["skills_repo"] = repo_spec
    st["skills_repo_dir"] = str(target_dir)
    if rules_profile:
        st["skills_rules_profile"] = rules_profile
    ai_tools = set(st.get("ai_tools", []))
    ai_tools.add("skillshare")
    st["ai_tools"] = sorted(ai_tools)
    save_server_state(data_dir, st, user=user)
    ui.ok(t("ss_repo_connected", repo=repo_spec))
    return True


def sync_skills_and_rules(data_dir: Path) -> None:
    """Pull connected skills/rules repo (if any), run skillshare sync --all & update-rules."""
    actor = _resolve_actor(data_dir)
    if not actor:
        ui.err(t("ai_no_user"))
        return
    user, user_home = actor
    st = load_server_state(data_dir)
    repo_dir_str = str(st.get("skills_repo_dir") or "").strip()
    if repo_dir_str and (Path(repo_dir_str) / ".git").is_dir():
        with ui.Spinner(t("ss_pulling")):
            _run_as_user(user, user_home, ["git", "-C", repo_dir_str, "pull", "--ff-only"], capture=True, timeout=45)
    with ui.Spinner(t("ai_skillshare_syncing")):
        r = _run_as_user(user, user_home, ["skillshare", "sync", "--all"], capture=True, timeout=60)
        if r.returncode != 0:
            _run_as_user(user, user_home, ["skillshare", "sync"], capture=True, timeout=60)
    update_rules_bin = user_home / ".local/bin/update-rules"
    profile = str(st.get("skills_rules_profile") or "")
    if update_rules_bin.is_file() and profile in ("server", "main"):
        with ui.Spinner(t("ss_applying_rules")):
            _run_as_user(user, user_home, [str(update_rules_bin), f"--{profile}"], capture=True, timeout=60)
    ui.ok(t("ai_skillshare_synced"))


def action_skillshare_menu(repo_root: Path = REPO_ROOT, data_dir: Path | None = None) -> None:
    """Interactive SkillShare hub: password-protected HTTPS Web UI + skills/rules repo sync."""
    d_dir = data_dir or resolve_data_dir(repo_root)
    while True:
        st = load_server_state(d_dir)
        creds = load_skillshare_ui_credentials(d_dir)
        ui_dom = creds.get("SKILLSHARE_UI_DOMAIN", "").strip()
        ui_on = bool(ui_dom) and _is_ui_service_active()
        repo = str(st.get("skills_repo") or "").strip()
        actor = _resolve_actor(d_dir)

        if ui_dom or repo:
            card_lines: list[str] = []
            if ui_dom:
                card_lines.append(f"{ui.icon('web')}  https://{ui_dom}  ({'ON' if ui_on else 'OFF'})")
            if repo:
                card_lines.append(f"{ui.icon('github')}  {repo}")
            card_lines.append(f"{ui.icon('status')}  https://github.com/runkids/skillshare")
            ui.note_box(t("ss_menu_title"), card_lines)

        opts: list[tuple[str, str]] = [
            (
                "web_enable",
                f"{'●' if ui_on else '○'} {ui.ico('web', t('ss_act_web_on') if not ui_dom else t('ss_act_web_domain'))}"
                + (f" · {ui_dom}" if ui_dom else ""),
            ),
        ]
        if ui_dom:
            opts.append(("web_creds", ui.ico("key", t("ss_act_web_creds"))))
            opts.append(("web_reset_pw", ui.ico("lock", t("ss_act_web_reset_pw"))))
            opts.append(("web_disable", ui.ico("remove", t("ss_act_web_off"))))

        opts.append((
            "repo",
            f"{'●' if repo else '○'} {ui.ico('github', t('ss_act_repo'))}" + (f" · {repo}" if repo else ""),
        ))
        opts.append(("sync", ui.ico("sync", t("ss_act_sync"))))
        opts.append(("doctor", ui.ico("check", t("ss_act_doctor"))))
        opts.append(("back", ui.ico("back", t("back"))))

        choice = ui.select(t("ss_menu_title"), opts, allow_cancel=True)
        if choice in (None, "back"):
            return
        try:
            if choice == "web_enable":
                enable_skillshare_web_ui(repo_root, d_dir, rotate_password_only=False)
                ui.pause()
            elif choice == "web_creds":
                lines = skillshare_ui_access_lines(d_dir)
                ui.note_box(t("card_skillshare_heading"), lines[1:] if len(lines) > 1 else [t("st_off")])
                ui.pause()
            elif choice == "web_reset_pw":
                enable_skillshare_web_ui(repo_root, d_dir, rotate_password_only=True)
                ui.pause()
            elif choice == "web_disable":
                if ui.confirm(t("ss_ui_disable_confirm"), default=False):
                    disable_skillshare_web_ui(repo_root, d_dir)
            elif choice == "repo":
                connect_skills_repo(repo_root, d_dir)
                ui.pause()
            elif choice == "sync":
                sync_skills_and_rules(d_dir)
                ui.pause()
            elif choice == "doctor":
                if actor:
                    _run_as_user(actor[0], actor[1], ["skillshare", "doctor"], capture=False, timeout=30)
                ui.pause()
        except ui.GoBack:
            continue
        except Exception as exc:
            ui.error_box(t("err_title"), str(exc))
            ui.pause()
