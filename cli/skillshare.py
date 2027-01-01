"""SkillShare hub: universal skills/rules repo sync + HTTPS/private Web UI across all server setups."""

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
from cli.i18n import t
from cli.preflight import check_ports_free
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
_DOKPLOY_DYNAMIC_DIR = Path("/etc/dokploy/traefik/dynamic")
_DOKPLOY_ROUTE_FILE = _DOKPLOY_DYNAMIC_DIR / "serverup-skillshare.yml"
_COOLIFY_DYNAMIC_DIR = Path("/data/coolify/proxy/dynamic")
_COOLIFY_TRAEFIK_FILE = _COOLIFY_DYNAMIC_DIR / "serverup-skillshare.yaml"
_COOLIFY_CADDY_FILE = _COOLIFY_DYNAMIC_DIR / "serverup-skillshare.caddy"
_STANDALONE_CADDY_NAME = "serverup-skillshare-caddy"
_RENEW_SVC_PATH = Path("/etc/systemd/system/serverup-skillshare-renew.service")
_RENEW_TMR_PATH = Path("/etc/systemd/system/serverup-skillshare-renew.timer")
_UFW_BRIDGE_COMMENT = "serverup:skillshare-bridge"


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
    proxy_mode = creds.get("SKILLSHARE_UI_PROXY", "").strip()
    domain = creds.get("SKILLSHARE_UI_DOMAIN", "").strip()
    username = creds.get("SKILLSHARE_UI_USER", "").strip()
    password = creds.get("SKILLSHARE_UI_PASSWORD", "").strip()
    if proxy_mode == "local":
        sec = get_security_settings(data_dir)
        user = get_server_user(data_dir) or "admin"
        ssh_port = int(sec.get("ssh_port") or 22)
        port_flag = f"-p {ssh_port} " if ssh_port != 22 else ""
        host = detect_public_ipv4() or "<VPS_IP>"
        return [
            t("card_skillshare_heading"),
            f"  ssh {port_flag}-L {SKILLSHARE_UI_PORT}:127.0.0.1:{SKILLSHARE_UI_PORT} {user}@{host}  ->  http://127.0.0.1:{SKILLSHARE_UI_PORT}",
        ]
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


def _is_ui_service_active() -> bool:
    try:
        return subprocess.run(
            ["systemctl", "is-active", "--quiet", "serverup-agent-skillshare-ui.service"],
            capture_output=True, timeout=4, check=False,
        ).returncode == 0
    except Exception:
        return False


def _container_running(name: str) -> bool:
    if not shutil.which("docker"):
        return False
    try:
        r = subprocess.run(
            ["docker", "inspect", "-f", "{{.State.Running}}", name],
            capture_output=True, text=True, timeout=5, check=False,
        )
        return r.returncode == 0 and r.stdout.strip() == "true"
    except Exception:
        return False


def _container_image(name: str) -> str:
    try:
        r = subprocess.run(
            ["docker", "inspect", "-f", "{{.Config.Image}}", name],
            capture_output=True, text=True, timeout=5, check=False,
        )
        return (r.stdout or "").strip().lower() if r.returncode == 0 else ""
    except Exception:
        return ""


def _detect_docker_bridge(network_name: str) -> tuple[str, str]:
    """Return (gateway_ip, subnet_cidr) for a Docker bridge network, or ('127.0.0.1', '')."""
    try:
        r = subprocess.run(
            [
                "docker", "network", "inspect", "-f",
                "{{(index .IPAM.Config 0).Gateway}} {{(index .IPAM.Config 0).Subnet}}",
                network_name,
            ],
            capture_output=True, text=True, timeout=5, check=False,
        )
        parts = (r.stdout or "").strip().split()
        gw = parts[0] if parts else ""
        subnet = parts[1] if len(parts) >= 2 else ""
        if re.fullmatch(r"(10|172\.(1[6-9]|2[0-9]|3[0-1]))\.[0-9]{1,3}\.[0-9]{1,3}", gw):
            if not re.fullmatch(r"[0-9]{1,3}(?:\.[0-9]{1,3}){3}/[0-9]{1,2}", subnet):
                subnet = ""
            return gw, subnet
    except Exception:
        pass
    return "127.0.0.1", ""


def _detect_edge_mode(data_dir: Path) -> str:
    """Detect active HTTPS edge proxy: openship, dokploy, coolify_traefik, coolify_caddy, caddy, or none."""
    if _OPENSHIP_EDGE_SITES.is_dir() and _container_running("openship-edge"):
        return "openship"
    if _DOKPLOY_DYNAMIC_DIR.is_dir() and _container_running("dokploy-traefik"):
        return "dokploy"
    if _COOLIFY_DYNAMIC_DIR.is_dir() and _container_running("coolify-proxy"):
        img = _container_image("coolify-proxy")
        return "coolify_caddy" if "caddy" in img else "coolify_traefik"
    if get_deploy_engine(data_dir) == "caddy" and _container_running("server-caddy"):
        return "caddy"
    if _container_running("server-caddy"):
        return "caddy"
    return "none"


def _ufw_clear_bridge_rules() -> None:
    if not shutil.which("ufw"):
        return
    try:
        out = subprocess.run(["ufw", "status", "numbered"], capture_output=True, text=True, timeout=8, check=False)
        if out.returncode != 0:
            return
        nums: list[int] = []
        for line in out.stdout.splitlines():
            if _UFW_BRIDGE_COMMENT in line:
                m = re.match(r"^\[\s*(\d+)\]", line.strip())
                if m:
                    nums.append(int(m.group(1)))
        for num in sorted(nums, reverse=True):
            subprocess.run(["ufw", "--force", "delete", str(num)], capture_output=True, timeout=8, check=False)
    except Exception:
        pass


def _ufw_allow_bridge(subnet: str, gw: str) -> None:
    """Allow ONLY the internal Docker bridge subnet to reach <gw>:19420/tcp when UFW is active."""
    _ufw_clear_bridge_rules()
    if not subnet or not gw or gw == "127.0.0.1" or not shutil.which("ufw"):
        return
    st = subprocess.run(["ufw", "status"], capture_output=True, text=True, timeout=5, check=False)
    if "Status: active" not in (st.stdout or ""):
        return
    subprocess.run(
        [
            "ufw", "allow", "from", subnet, "to", gw,
            "port", str(SKILLSHARE_UI_PORT), "proto", "tcp",
            "comment", _UFW_BRIDGE_COMMENT,
        ],
        capture_output=True, timeout=8, check=False,
    )


def _ensure_skillshare_config(user: str, user_home: Path) -> None:
    """Ensure ~/.config/skillshare/config.yaml exists so `skillshare ui` starts cleanly on fresh servers."""
    cfg = user_home / ".config" / "skillshare" / "config.yaml"
    if cfg.is_file():
        return
    from cli.github import _run_as_user

    _run_as_user(
        user,
        user_home,
        ["skillshare", "init", "--no-copy", "--all-targets", "--no-git", "--no-skill"],
        capture=True,
        timeout=30,
    )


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


def _hash_traefik_password(password: str) -> str:
    """Hash Basic Auth password for Traefik (bcrypt via htpasswd, or salted APR1 via openssl)."""
    if shutil.which("htpasswd"):
        res = subprocess.run(
            ["htpasswd", "-niB", "admin"],
            input=password + "\n",
            capture_output=True, text=True, timeout=15, check=False,
        )
        if res.returncode == 0 and ":" in res.stdout:
            return res.stdout.strip().split(":", 1)[1].strip()
    res = subprocess.run(
        ["openssl", "passwd", "-apr1", "-stdin"],
        input=password + "\n",
        capture_output=True, text=True, timeout=15, check=False,
    )
    if res.returncode != 0:
        raise RuntimeError((res.stderr or res.stdout or "openssl passwd -apr1 failed").strip())
    hashed = (res.stdout or "").strip().splitlines()[-1].strip()
    if not hashed.startswith("$apr1$"):
        raise RuntimeError("Unexpected APR1 password hash output.")
    return hashed


def _hash_caddy_password(password: str, container_name: str = "") -> str:
    """Hash Basic Auth password with Caddy (inside existing container or ephemeral caddy:2.9-alpine)."""
    if container_name:
        cmd = ["docker", "exec", "-i", container_name, "caddy", "hash-password"]
    else:
        cmd = ["docker", "run", "--rm", "-i", "caddy:2.9-alpine", "caddy", "hash-password"]
    res = subprocess.run(cmd, input=password, capture_output=True, text=True, timeout=120, check=False)
    if res.returncode != 0:
        raise RuntimeError((res.stderr or res.stdout or "caddy hash-password failed").strip())
    hashed = (res.stdout or "").strip().splitlines()[-1].strip()
    if not hashed.startswith("$"):
        raise RuntimeError("Unexpected Caddy password hash output.")
    return hashed


def _issue_le_cert_via_openship_edge(domain: str, email: str) -> str:
    """Issue a Let's Encrypt cert via openship-edge's built-in certbot on alt-port 49180.
    Automatically retries with <prefix>.<IP>.nip.io if an .sslip.io domain hits LE rate limits.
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
    """Render an OpenResty HTTPS vhost with Basic Auth + ACME renewal passthrough."""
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


def build_traefik_skillshare_yaml(
    domain: str,
    username: str,
    pw_hash: str,
    upstream_host: str,
    *,
    http_ep: str = "web",
    https_ep: str = "websecure",
    cert_resolver: str = "letsencrypt",
) -> str:
    """Render a Traefik v3 dynamic file-provider route (Dokploy or Coolify) with Basic Auth + HTTPS."""
    safe_user = f"{username}:{pw_hash}".replace("'", "''")
    return (
        f"# Managed by serverup — password-protected SkillShare Web UI ({domain})\n"
        "http:\n"
        "  routers:\n"
        "    serverup-skillshare-http:\n"
        f"      rule: \"Host(`{domain}`)\"\n"
        "      entryPoints:\n"
        f"        - {http_ep}\n"
        "      middlewares:\n"
        "        - serverup-skillshare-redirect\n"
        "      service: serverup-skillshare-svc\n"
        "    serverup-skillshare-https:\n"
        f"      rule: \"Host(`{domain}`)\"\n"
        "      entryPoints:\n"
        f"        - {https_ep}\n"
        "      middlewares:\n"
        "        - serverup-skillshare-auth\n"
        "        - serverup-skillshare-strip-auth\n"
        "      tls:\n"
        f"        certResolver: {cert_resolver}\n"
        "      service: serverup-skillshare-svc\n"
        "  middlewares:\n"
        "    serverup-skillshare-redirect:\n"
        "      redirectScheme:\n"
        "        scheme: https\n"
        "        permanent: true\n"
        "    serverup-skillshare-auth:\n"
        "      basicAuth:\n"
        "        users:\n"
        f"          - '{safe_user}'\n"
        "    serverup-skillshare-strip-auth:\n"
        "      headers:\n"
        "        customRequestHeaders:\n"
        '          Authorization: ""\n'
        "  services:\n"
        "    serverup-skillshare-svc:\n"
        "      loadBalancer:\n"
        "        servers:\n"
        f'          - url: "http://{upstream_host}:{SKILLSHARE_UI_PORT}"\n'
    )


def build_caddy_skillshare_snippet(domain: str, username: str, pw_hash: str, upstream_host: str) -> str:
    """Render a Caddyfile site block with bcrypt Basic Auth and Authorization header stripping."""
    return (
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


def _install_openship_renew_timer() -> None:
    svc = (
        "[Unit]\nDescription=Renew serverup SkillShare Let's Encrypt cert via openship-edge\n\n"
        "[Service]\nType=oneshot\n"
        'ExecStart=/usr/bin/docker exec openship-edge certbot renew --http-01-port 49180 --deploy-hook "openresty -s reload"\n'
    )
    tmr = (
        "[Unit]\nDescription=Daily Let's Encrypt renewal for serverup SkillShare Web UI\n\n"
        "[Timer]\nOnCalendar=daily\nRandomizedDelaySec=2h\nPersistent=true\n\n"
        "[Install]\nWantedBy=timers.target\n"
    )
    _atomic_write(_RENEW_SVC_PATH, svc, 0o644)
    _atomic_write(_RENEW_TMR_PATH, tmr, 0o644)
    subprocess.run(["systemctl", "daemon-reload"], capture_output=True, timeout=10, check=False)
    subprocess.run(["systemctl", "enable", "--now", "serverup-skillshare-renew.timer"], capture_output=True, timeout=10, check=False)


def _remove_openship_renew_timer() -> None:
    if _RENEW_TMR_PATH.is_file() or _RENEW_SVC_PATH.is_file():
        subprocess.run(["systemctl", "disable", "--now", "serverup-skillshare-renew.timer"], capture_output=True, timeout=10, check=False)
        _RENEW_TMR_PATH.unlink(missing_ok=True)
        _RENEW_SVC_PATH.unlink(missing_ok=True)
        subprocess.run(["systemctl", "daemon-reload"], capture_output=True, timeout=10, check=False)


def _deploy_openship_edge_vhost(domain: str, username: str, password: str, email: str) -> str:
    certified_domain = _issue_le_cert_via_openship_edge(domain, email)
    pw_hash = _hash_sha512_via_edge(password)

    htpasswd_host = _OPENSHIP_EDGE_SITES / _OPENSHIP_HTPASSWD_NAME
    vhost_host = _OPENSHIP_EDGE_SITES / _OPENSHIP_VHOST_NAME
    htpasswd_in_edge = f"/usr/local/openresty/nginx/conf/sites-enabled/{_OPENSHIP_HTPASSWD_NAME}"

    # OpenResty workers run as nobody -> 0644 required for htpasswd (salted SHA-512 hash only)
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
    _install_openship_renew_timer()
    return certified_domain


def _deploy_traefik_route(
    route_file: Path,
    domain: str,
    username: str,
    password: str,
    upstream_host: str,
    *,
    http_ep: str,
    https_ep: str,
) -> str:
    pw_hash = _hash_traefik_password(password)
    body = build_traefik_skillshare_yaml(
        domain, username, pw_hash, upstream_host, http_ep=http_ep, https_ep=https_ep,
    )
    _atomic_write(route_file, body, 0o644)
    return domain


def _deploy_caddy_vhost(
    data_dir: Path,
    domain: str,
    username: str,
    password: str,
    *,
    upstream_host: str,
    user: str = "",
) -> str:
    pw_hash = _hash_caddy_password(password, container_name="server-caddy")
    caddy_site = data_dir / "caddy" / "sites" / "skillshare.caddy"
    body = build_caddy_skillshare_snippet(domain, username, pw_hash, upstream_host)
    _atomic_write(caddy_site, body, 0o644, user=user)
    subprocess.run(
        ["docker", "exec", "server-caddy", "caddy", "reload", "--config", "/etc/caddy/serverup/Caddyfile"],
        capture_output=True, timeout=15, check=False,
    )
    return domain


def _deploy_coolify_caddy_vhost(domain: str, username: str, password: str, *, upstream_host: str) -> str:
    pw_hash = _hash_caddy_password(password, container_name="coolify-proxy")
    body = build_caddy_skillshare_snippet(domain, username, pw_hash, upstream_host)
    _atomic_write(_COOLIFY_CADDY_FILE, body, 0o644)
    return domain


def _deploy_standalone_caddy(data_dir: Path, domain: str, username: str, password: str, email: str, user: str = "") -> str:
    """Start a lightweight host-network Caddy container strictly for SkillShare HTTPS on servers with no platform."""
    pw_hash = _hash_caddy_password(password)
    ss_dir = data_dir / "skillshare-proxy"
    if ss_dir.is_symlink():
        raise RuntimeError(f"Refusing symlinked directory: {ss_dir}")
    ss_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    _chown_user(ss_dir, user)
    caddyfile = ss_dir / "Caddyfile"
    body = f"{{\n    email {email}\n}}\n\n" + build_caddy_skillshare_snippet(domain, username, pw_hash, "127.0.0.1")
    _atomic_write(caddyfile, body, 0o644, user=user)

    subprocess.run(["docker", "rm", "-f", _STANDALONE_CADDY_NAME], capture_output=True, timeout=15, check=False)
    res = subprocess.run(
        [
            "docker", "run", "-d",
            "--name", _STANDALONE_CADDY_NAME,
            "--restart", "unless-stopped",
            "--network", "host",
            "--label", "com.serverup.managed=true",
            "--label", "com.serverup.tool=skillshare-proxy",
            "-v", f"{caddyfile}:/etc/caddy/Caddyfile:ro",
            "-v", "serverup-skillshare-caddy-data:/data",
            "-v", "serverup-skillshare-caddy-config:/config",
            "caddy:2.9-alpine",
        ],
        capture_output=True, text=True, timeout=120, check=False,
    )
    if res.returncode != 0:
        raise RuntimeError((res.stderr or res.stdout or "Failed to start standalone Caddy").strip())
    return domain


def teardown_skillshare_proxy(data_dir: Path) -> None:
    """Remove all serverup-managed SkillShare proxy configs, standalone container, UFW bridge rules & renew timer."""
    removed_openship = False
    for p in (_OPENSHIP_EDGE_SITES / _OPENSHIP_VHOST_NAME, _OPENSHIP_EDGE_SITES / _OPENSHIP_HTPASSWD_NAME):
        if p.is_file() and not p.is_symlink():
            p.unlink(missing_ok=True)
            removed_openship = True
    if removed_openship and _container_running("openship-edge"):
        subprocess.run(["docker", "exec", "openship-edge", "openresty", "-s", "reload"], capture_output=True, timeout=15, check=False)
    _remove_openship_renew_timer()

    for route_p in (_DOKPLOY_ROUTE_FILE, _COOLIFY_TRAEFIK_FILE, _COOLIFY_CADDY_FILE):
        if route_p.is_file() and not route_p.is_symlink():
            route_p.unlink(missing_ok=True)

    caddy_site = data_dir / "caddy" / "sites" / "skillshare.caddy"
    if caddy_site.is_file() and not caddy_site.is_symlink():
        caddy_site.unlink(missing_ok=True)
        if _container_running("server-caddy"):
            subprocess.run(
                ["docker", "exec", "server-caddy", "caddy", "reload", "--config", "/etc/caddy/serverup/Caddyfile"],
                capture_output=True, timeout=15, check=False,
            )

    if shutil.which("docker") and _container_running(_STANDALONE_CADDY_NAME):
        subprocess.run(["docker", "rm", "-f", _STANDALONE_CADDY_NAME], capture_output=True, timeout=15, check=False)
    elif shutil.which("docker"):
        subprocess.run(["docker", "rm", "-f", _STANDALONE_CADDY_NAME], capture_output=True, timeout=10, check=False)

    _ufw_clear_bridge_rules()


def _run_agents_sh(repo_root: Path, args: list[str], env: dict[str, str] | None = None) -> None:
    res = subprocess.run(
        ["bash", str(repo_root / "system/agents.sh"), *args],
        cwd=str(repo_root), stdin=subprocess.DEVNULL, capture_output=True, text=True, check=False, env=env,
    )
    if res.returncode != 0:
        raise RuntimeError((res.stderr or res.stdout or f"Exit code {res.returncode}").strip())


def verify_skillshare_web_ui_e2e(
    domain: str,
    username: str,
    password: str,
    *,
    attempts: int = 4,
    delay_sec: float = 2.0,
    run_fn=subprocess.run,
) -> tuple[bool, str]:
    """End-to-end check through the real HTTPS subdomain:
    1) Unauthenticated request MUST return 401 (proves valid TLS + Basic Auth lock),
    2) Authenticated request (creds via curl -K - stdin, never argv) MUST return 200/301/302/304.
    """
    if not domain or not shutil.which("curl"):
        return False, "curl unavailable"
    url = f"https://{domain}/"
    last_detail = ""
    for i in range(max(1, attempts)):
        r_unauth = run_fn(
            ["curl", "-sS", "--connect-timeout", "4", "--max-time", "8", "-o", "/dev/null", "-w", "%{http_code}", url],
            capture_output=True, text=True, timeout=12, check=False,
        )
        code_unauth = (r_unauth.stdout or "").strip()
        if r_unauth.returncode == 0 and code_unauth == "401":
            safe_user = username.replace("\\", "\\\\").replace('"', '\\"')
            safe_pass = password.replace("\\", "\\\\").replace('"', '\\"')
            r_auth = run_fn(
                [
                    "curl", "-sS", "--connect-timeout", "4", "--max-time", "8",
                    "-K", "-", "-o", "/dev/null", "-w", "%{http_code}", url,
                ],
                input=f'user = "{safe_user}:{safe_pass}"\n',
                capture_output=True, text=True, timeout=12, check=False,
            )
            code_auth = (r_auth.stdout or "").strip()
            if r_auth.returncode == 0 and code_auth in ("200", "301", "302", "304"):
                return True, f"HTTPS 401 -> 200 ({code_auth})"
            last_detail = f"auth HTTP {code_auth or 'error'}"
        else:
            err_hint = (r_unauth.stderr or "").strip().splitlines()[-1] if (r_unauth.stderr or "").strip() else ""
            last_detail = f"unauth HTTP {code_unauth or '000'}" + (f" ({err_hint[:80]})" if err_hint else "")
        if i + 1 < attempts:
            time.sleep(delay_sec)
    return False, last_detail


def _deploy_proxy_for_mode(
    target_mode: str,
    data_dir: Path,
    domain: str,
    username: str,
    password: str,
    email: str,
    user: str,
) -> tuple[str, str]:
    """Deploy SkillShare proxy for target_mode; returns (certified_domain, bind_host)."""
    bind_host = "127.0.0.1"
    bridge_subnet = ""
    if target_mode == "caddy":
        bind_host, bridge_subnet = _detect_docker_bridge("edge-proxy")
    elif target_mode == "dokploy":
        bind_host, bridge_subnet = _detect_docker_bridge("dokploy-network")
    elif target_mode in ("coolify_traefik", "coolify_caddy"):
        bind_host, bridge_subnet = _detect_docker_bridge("coolify")

    if target_mode == "openship":
        certified_domain = _deploy_openship_edge_vhost(domain, username, password, email)
    elif target_mode == "dokploy":
        certified_domain = _deploy_traefik_route(
            _DOKPLOY_ROUTE_FILE, domain, username, password, bind_host, http_ep="web", https_ep="websecure",
        )
        _ufw_allow_bridge(bridge_subnet, bind_host)
    elif target_mode == "coolify_traefik":
        certified_domain = _deploy_traefik_route(
            _COOLIFY_TRAEFIK_FILE, domain, username, password, bind_host, http_ep="http", https_ep="https",
        )
        _ufw_allow_bridge(bridge_subnet, bind_host)
    elif target_mode == "coolify_caddy":
        certified_domain = _deploy_coolify_caddy_vhost(domain, username, password, upstream_host=bind_host)
        _ufw_allow_bridge(bridge_subnet, bind_host)
    elif target_mode == "caddy":
        certified_domain = _deploy_caddy_vhost(
            data_dir, domain, username, password, upstream_host=bind_host, user=user,
        )
        _ufw_allow_bridge(bridge_subnet, bind_host)
    else:  # standalone_caddy
        certified_domain = _deploy_standalone_caddy(data_dir, domain, username, password, email, user=user)
    return certified_domain, bind_host


def rebind_skillshare_after_engine_switch(repo_root: Path, data_dir: Path, user: str = "") -> bool:
    """Migrate an enabled public SkillShare Web UI route onto the newly active hosting platform."""
    creds = load_skillshare_ui_credentials(data_dir)
    domain = creds.get("SKILLSHARE_UI_DOMAIN", "").strip()
    username = creds.get("SKILLSHARE_UI_USER", "").strip()
    password = creds.get("SKILLSHARE_UI_PASSWORD", "").strip()
    if not (domain and username and password):
        return False

    target_user = user or get_server_user(data_dir)
    user_home = get_user_home(target_user) if target_user else None
    if not target_user or not user_home:
        return False

    edge_mode = _detect_edge_mode(data_dir)
    if edge_mode == "none":
        if shutil.which("docker") and not check_ports_free([80, 443]):
            edge_mode = "standalone_caddy"
        else:
            return False

    email = read_env(data_dir / ".env").get("ACME_EMAIL", "").strip() or f"admin@{domain}"
    certified_domain, bind_host = _deploy_proxy_for_mode(
        edge_mode, data_dir, domain, username, password, email, target_user,
    )
    svc_env = dict(
        os.environ,
        SKILLSHARE_UI_HOST=bind_host,
        SKILLSHARE_UI_ORIGIN=f"https://{certified_domain}",
    )
    _ensure_skillshare_config(target_user, user_home)
    _run_agents_sh(repo_root, ["service", target_user, "skillshare-ui", "enable"], env=svc_env)
    _wait_for_port(SKILLSHARE_UI_PORT, host=bind_host, timeout_sec=10.0)
    save_skillshare_ui_credentials(
        data_dir, domain=certified_domain, username=username, password=password, proxy_mode=edge_mode, user=target_user,
    )
    st = load_server_state(data_dir)
    st["skillshare_ui_domain"] = certified_domain
    st["skillshare_ui_enabled"] = True
    st["skillshare_ui_public"] = (edge_mode == "standalone_caddy")
    save_server_state(data_dir, st, user=target_user)
    if edge_mode == "standalone_caddy":
        _apply_harden_fw(repo_root, data_dir, target_user)
    ui.ok(t("ss_ui_rebind_ok", domain=certified_domain, proxy=_proxy_label(edge_mode)))
    return True


def run_skillshare_and_agents_doctor(
    repo_root: Path,
    data_dir: Path,
    *,
    auto_heal_prompt: bool = False,
) -> int:
    """Verify all configured 24/7 AI services and live SkillShare HTTPS auth; optionally heal stopped units."""
    failures = 0
    dead_units: list[str] = []
    systemd_dir = Path("/etc/systemd/system")
    for unit_path in sorted(systemd_dir.glob("serverup-agent-*.service")):
        unit_name = unit_path.name
        tool_id = unit_name[len("serverup-agent-"):-len(".service")]
        active = subprocess.run(
            ["systemctl", "is-active", "--quiet", unit_name],
            capture_output=True, timeout=5, check=False,
        ).returncode == 0
        if active:
            ui.ok(t("doc_ai_svc_ok", name=tool_id))
        else:
            ui.err(t("doc_ai_svc_fail", name=tool_id))
            dead_units.append(unit_name)
            failures += 1

    if dead_units and auto_heal_prompt and ui._interactive_tty():
        if ui.confirm(t("doc_ai_heal_ask", count=len(dead_units)), default=True):
            restarted = 0
            for unit_name in dead_units:
                if subprocess.run(["systemctl", "restart", unit_name], capture_output=True, timeout=15, check=False).returncode == 0:
                    restarted += 1
            if restarted == len(dead_units):
                ui.ok(t("doc_ai_healed", count=restarted))
                failures -= restarted

    creds = load_skillshare_ui_credentials(data_dir)
    domain = creds.get("SKILLSHARE_UI_DOMAIN", "").strip()
    username = creds.get("SKILLSHARE_UI_USER", "").strip()
    password = creds.get("SKILLSHARE_UI_PASSWORD", "").strip()
    if domain and username and password:
        ok, detail = verify_skillshare_web_ui_e2e(domain, username, password, attempts=2, delay_sec=1.5)
        if ok:
            ui.ok(t("doc_ss_e2e_ok", domain=domain))
        else:
            ui.err(t("doc_ss_e2e_fail", domain=domain, detail=detail))
            failures += 1
    return failures


def _apply_harden_fw(repo_root: Path, data_dir: Path, user: str) -> None:
    env = dict(
        os.environ,
        SERVERUP_DATA_DIR=str(data_dir),
        SERVER_ENV_FILE=str(data_dir / ".env"),
        SERVERUP_USER=user,
        SERVERUP_SKIP_UPGRADE="1",
    )
    subprocess.run(["bash", str(repo_root / "system/harden.sh")], cwd=str(repo_root), capture_output=True, env=env, check=False)


def _proxy_label(proxy_mode: str) -> str:
    return {
        "openship": "Openship",
        "dokploy": "Dokploy (Traefik)",
        "coolify_traefik": "Coolify (Traefik)",
        "coolify_caddy": "Coolify (Caddy)",
        "caddy": "Caddy",
        "standalone_caddy": "Caddy (standalone)",
        "local": "SSH / Tailscale",
    }.get(proxy_mode, proxy_mode)


def enable_skillshare_web_ui(repo_root: Path, data_dir: Path, *, rotate_password_only: bool = False) -> bool:
    """Enable SkillShare Web UI on any server: Openship, Dokploy, Coolify, Caddy, standalone HTTPS, or private local."""
    if os.geteuid() != 0:
        ui.err(t("need_root"))
        return False
    user = get_server_user(data_dir)
    user_home = get_user_home(user) if user else None
    if not user or not user_home:
        ui.err(t("ai_no_user"))
        return False

    has_ss = bool(shutil.which("skillshare") or (user_home / ".local/bin/skillshare").is_file())
    if not has_ss:
        with ui.Spinner(t("ai_installing_tool", name="SkillShare")):
            _run_agents_sh(repo_root, ["install", user, "skillshare"])

    cur_creds = load_skillshare_ui_credentials(data_dir)
    edge_mode = _detect_edge_mode(data_dir)
    target_mode = edge_mode

    # When no hosting platform owns :80/:443, offer standalone HTTPS (if Docker + ports free) or private local mode
    if edge_mode == "none":
        if rotate_password_only and cur_creds.get("SKILLSHARE_UI_PROXY") == "standalone_caddy":
            target_mode = "standalone_caddy"
        else:
            has_docker = bool(shutil.which("docker"))
            busy = check_ports_free([80, 443]) if has_docker else []
            # Ignore our own standalone container if already running
            if _container_running(_STANDALONE_CADDY_NAME):
                busy = []
            opts: list[tuple[str, str, str]] = []
            if has_docker and not busy:
                opts.append(("standalone_caddy", ui.ico("web", t("ss_mode_https")), t("ss_mode_https_hint")))
            opts.append(("local", ui.ico("lock", t("ss_mode_local")), t("ss_mode_local_hint")))
            if not has_docker:
                ui.dim(t("ss_ui_no_docker_hint"))
            elif busy:
                desc = ", ".join(f":{p} ({proc})" for p, proc in busy)
                ui.dim(t("ss_ui_ports_busy_hint", ports=desc))
            target_mode = ui.select(t("ss_mode_prompt"), opts, default=0) or "local"

    if target_mode == "local":
        teardown_skillshare_proxy(data_dir)
        svc_env = dict(os.environ, SKILLSHARE_UI_HOST="127.0.0.1", SKILLSHARE_UI_ORIGIN="")
        with ui.Spinner(t("ss_ui_starting_svc")):
            _ensure_skillshare_config(user, user_home)
            _run_agents_sh(repo_root, ["service", user, "skillshare-ui", "enable"], env=svc_env)
            if not _wait_for_port(SKILLSHARE_UI_PORT, host="127.0.0.1", timeout_sec=12.0):
                tail = subprocess.run(
                    ["journalctl", "-u", "serverup-agent-skillshare-ui.service", "-n", "6", "--no-pager"],
                    capture_output=True, text=True, timeout=5, check=False,
                )
                raise RuntimeError((tail.stdout or tail.stderr or "SkillShare Web UI failed to start").strip())
        save_skillshare_ui_credentials(data_dir, domain="", username="", password="", proxy_mode="local", user=user)
        st = load_server_state(data_dir)
        ai_tools = set(st.get("ai_tools", []))
        ai_tools.add("skillshare")
        st["ai_tools"] = sorted(ai_tools)
        st["skillshare_ui_enabled"] = True
        st["skillshare_ui_public"] = False
        st.pop("skillshare_ui_domain", None)
        save_server_state(data_dir, st, user=user)
        _apply_harden_fw(repo_root, data_dir, user)
        ui.ok(t("ss_ui_local_ready"))
        lines = skillshare_ui_access_lines(data_dir)
        ui.note_box(t("card_skillshare_heading"), [*lines[1:], "", f"  {t('ss_ui_saved_hint')}"])
        return True

    if rotate_password_only and cur_creds.get("SKILLSHARE_UI_DOMAIN"):
        domain = cur_creds["SKILLSHARE_UI_DOMAIN"]
    else:
        domain = _prompt_skillshare_domain(data_dir)

    username = "admin"
    password = secrets.token_urlsafe(14)
    email = read_env(data_dir / ".env").get("ACME_EMAIL", "").strip() or f"admin@{domain}"

    with ui.Spinner(t("ss_ui_starting_ssl", domain=domain)):
        certified_domain, bind_host = _deploy_proxy_for_mode(
            target_mode, data_dir, domain, username, password, email, user,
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
        data_dir, domain=certified_domain, username=username, password=password, proxy_mode=target_mode, user=user,
    )
    st = load_server_state(data_dir)
    ai_tools = set(st.get("ai_tools", []))
    ai_tools.add("skillshare")
    st["ai_tools"] = sorted(ai_tools)
    st["skillshare_ui_domain"] = certified_domain
    st["skillshare_ui_enabled"] = True
    st["skillshare_ui_public"] = (target_mode == "standalone_caddy")
    save_server_state(data_dir, st, user=user)
    if target_mode == "standalone_caddy":
        _apply_harden_fw(repo_root, data_dir, user)

    e2e_ok, e2e_detail = verify_skillshare_web_ui_e2e(certified_domain, username, password, attempts=4, delay_sec=2.0)
    if e2e_ok:
        ui.ok(t("ss_ui_e2e_ok", domain=certified_domain))
    else:
        ui.warn(t("ss_ui_e2e_warn", domain=certified_domain, detail=e2e_detail))

    ui.ok(t("ss_ui_ready"))
    ui.note_box(t("card_skillshare_heading"), [
        f"  https://{certified_domain}",
        f"  {t('card_login')}:   {username}",
        f"  {t('card_password')}:  {password}",
        f"  {t('ss_ui_proxy_label')}:  {_proxy_label(target_mode)}",
        "",
        f"  {t('ss_ui_saved_hint')}",
    ])
    return True


def disable_skillshare_web_ui(repo_root: Path, data_dir: Path) -> None:
    if os.geteuid() != 0:
        ui.err(t("need_root"))
        return
    user = get_server_user(data_dir)
    st_before = load_server_state(data_dir)
    was_public = bool(st_before.get("skillshare_ui_public"))
    with ui.Spinner(t("ss_ui_stopping")):
        if user:
            try:
                _run_agents_sh(repo_root, ["service", user, "skillshare-ui", "disable"])
            except Exception:
                pass
        teardown_skillshare_proxy(data_dir)
        clear_skillshare_ui_credentials(data_dir)
        st = load_server_state(data_dir)
        st["skillshare_ui_enabled"] = False
        st["skillshare_ui_public"] = False
        st.pop("skillshare_ui_domain", None)
        save_server_state(data_dir, st, user=user)
        if was_public and user:
            _apply_harden_fw(repo_root, data_dir, user)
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
    from cli.github import _get_gh_account, _resolve_actor, _run_as_user, setup_github_full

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
    from cli.github import _resolve_actor, _run_as_user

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
    """Interactive SkillShare hub: universal HTTPS/private Web UI + skills/rules repo sync."""
    from cli.github import _resolve_actor, _run_as_user

    d_dir = data_dir or resolve_data_dir(repo_root)
    while True:
        st = load_server_state(d_dir)
        creds = load_skillshare_ui_credentials(d_dir)
        ui_dom = creds.get("SKILLSHARE_UI_DOMAIN", "").strip()
        proxy_mode = creds.get("SKILLSHARE_UI_PROXY", "").strip()
        ui_configured = bool(ui_dom) or proxy_mode == "local"
        ui_on = ui_configured and _is_ui_service_active()
        repo = str(st.get("skills_repo") or "").strip()
        actor = _resolve_actor(d_dir)

        if ui_configured or repo:
            card_lines: list[str] = []
            if ui_dom:
                card_lines.append(f"{ui.icon('web')}  https://{ui_dom}  ({_proxy_label(proxy_mode)} · {'ON' if ui_on else 'OFF'})")
            elif proxy_mode == "local":
                card_lines.append(f"{ui.icon('lock')}  {t('ss_ui_local_mode')}  ({'ON' if ui_on else 'OFF'})")
            if repo:
                card_lines.append(f"{ui.icon('github')}  {repo}")
            card_lines.append(f"{ui.icon('status')}  https://github.com/runkids/skillshare")
            ui.note_box(t("ss_menu_title"), card_lines)

        badge = ui_dom or (t("ss_ui_local_mode") if proxy_mode == "local" else "")
        opts: list[tuple[str, str]] = []
        if ui_configured and not ui_on:
            opts.append(("web_restart", ui.ico("sync", t("ss_act_web_restart"))))
        opts.append((
            "web_enable",
            f"{'●' if ui_on else '○'} {ui.ico('web', t('ss_act_web_on') if not ui_configured else t('ss_act_web_domain'))}"
            + (f" · {badge}" if badge else ""),
        ))
        if ui_configured:
            opts.append(("web_creds", ui.ico("key", t("ss_act_web_creds"))))
            if ui_dom:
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
            if choice == "web_restart":
                user = get_server_user(d_dir)
                if user:
                    bind_host = "127.0.0.1"
                    if proxy_mode == "caddy":
                        bind_host, _ = _detect_docker_bridge("edge-proxy")
                    elif proxy_mode == "dokploy":
                        bind_host, _ = _detect_docker_bridge("dokploy-network")
                    elif proxy_mode in ("coolify_traefik", "coolify_caddy"):
                        bind_host, _ = _detect_docker_bridge("coolify")
                    svc_env = dict(
                        os.environ,
                        SKILLSHARE_UI_HOST=bind_host,
                        SKILLSHARE_UI_ORIGIN=f"https://{ui_dom}" if ui_dom else "",
                    )
                    with ui.Spinner(t("ss_ui_starting_svc")):
                        _run_agents_sh(repo_root, ["service", user, "skillshare-ui", "enable"], env=svc_env)
                        _wait_for_port(SKILLSHARE_UI_PORT, host=bind_host, timeout_sec=12.0)
                    ui.ok(t("ss_ui_restarted"))
            elif choice == "web_enable":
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
