"""Universal password-protected HTTPS Web Subdomain engine for serverup services.

Supports SkillShare, Speaches (Web UI + Bearer /v1 API), Paseo Web, and T3 Code Web
across every host configuration:
  - Openship (openship-edge OpenResty + certbot :49180 + daily renew timer)
  - Dokploy (dokploy-traefik dynamic YAML + scoped UFW bridge rule)
  - Coolify (coolify-proxy Traefik YAML or Caddyfile + scoped UFW bridge rule)
  - Caddy + Docker (server-caddy snippet + scoped UFW bridge rule)
  - No platform (shared ~20 MB host-network serverup-edge-caddy OR zero-port SSH/Tailscale)
"""

from __future__ import annotations

from dataclasses import dataclass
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
    normalize_domain,
)
from cli.engines import detect_public_ipv4
from cli.i18n import get_lang, t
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

_OPENSHIP_EDGE_SITES = Path("/var/lib/openship/edge/sites-enabled")
_DOKPLOY_DYNAMIC_DIR = Path("/etc/dokploy/traefik/dynamic")
_COOLIFY_DYNAMIC_DIR = Path("/data/coolify/proxy/dynamic")
_STANDALONE_CADDY_NAME = "serverup-edge-caddy"
_LEGACY_STANDALONE_CADDY_NAME = "serverup-skillshare-caddy"
_RENEW_SVC_PATH = Path("/etc/systemd/system/serverup-edge-renew.service")
_RENEW_TMR_PATH = Path("/etc/systemd/system/serverup-edge-renew.timer")
_LEGACY_RENEW_SVC_PATH = Path("/etc/systemd/system/serverup-skillshare-renew.service")
_LEGACY_RENEW_TMR_PATH = Path("/etc/systemd/system/serverup-skillshare-renew.timer")


@dataclass(frozen=True)
class WebServiceSpec:
    id: str
    subdomain_prefix: str
    port: int
    title_en: str
    title_ru: str
    auth_realm: str
    creds_filename: str
    service_tool_id: str  # argument to system/agents.sh service <user> <id> enable
    install_tool_id: str  # argument to system/agents.sh install <user> <id>
    unit_name: str  # systemd unit or "" if docker container
    container_name: str = ""
    api_bearer: bool = False  # dual auth: Basic Auth on /, Bearer token on /v1/*, open /health
    host_env_var: str = ""
    origin_env_var: str = ""


WEB_SERVICES: dict[str, WebServiceSpec] = {
    "skillshare": WebServiceSpec(
        id="skillshare",
        subdomain_prefix="skills",
        port=19420,
        title_en="SkillShare Web UI",
        title_ru="Веб-панель SkillShare",
        auth_realm="SkillShare",
        creds_filename="skillshare-ui.env",
        service_tool_id="skillshare-ui",
        install_tool_id="skillshare",
        unit_name="serverup-agent-skillshare-ui.service",
        host_env_var="SKILLSHARE_UI_HOST",
        origin_env_var="SKILLSHARE_UI_ORIGIN",
    ),
    "voice": WebServiceSpec(
        id="voice",
        subdomain_prefix="voice",
        port=8765,
        title_en="Voice ASR Admin (GigaAM / TinyASR)",
        title_ru="Веб-админка голоса (GigaAM / TinyASR)",
        auth_realm="Voice ASR",
        creds_filename="voice-ui.env",
        service_tool_id="voice-asr",
        install_tool_id="voice-asr",
        unit_name="serverup-agent-voice-asr.service",
        api_bearer=True,
        host_env_var="VOICE_ASR_BIND_HOST",
    ),
    "speaches": WebServiceSpec(
        id="speaches",
        subdomain_prefix="voice",
        port=8766,
        title_en="Speaches Voice UI & API",
        title_ru="Веб-панель голоса Speaches",
        auth_realm="Speaches",
        creds_filename="speaches-ui.env",
        service_tool_id="speaches",
        install_tool_id="speaches",
        unit_name="",
        container_name="serverup-speaches",
        api_bearer=True,
        host_env_var="SPEACHES_BIND_HOST",
    ),
    "paseo": WebServiceSpec(
        id="paseo",
        subdomain_prefix="paseo",
        port=6767,
        title_en="Paseo Web",
        title_ru="Веб-панель Paseo",
        auth_realm="Paseo",
        creds_filename="paseo-ui.env",
        service_tool_id="paseo",
        install_tool_id="paseo",
        unit_name="serverup-agent-paseo.service",
        host_env_var="PASEO_BIND_HOST",
    ),
    "t3code": WebServiceSpec(
        id="t3code",
        subdomain_prefix="t3",
        port=3773,
        title_en="T3 Code Web",
        title_ru="Веб-панель T3 Code",
        auth_realm="T3 Code",
        creds_filename="t3code-ui.env",
        service_tool_id="t3code",
        install_tool_id="t3code",
        unit_name="serverup-agent-t3code.service",
        host_env_var="T3_BIND_HOST",
    ),
}


def get_web_service(service_id: str) -> WebServiceSpec:
    if service_id not in WEB_SERVICES:
        raise ValueError(f"Unknown web service: {service_id}")
    return WEB_SERVICES[service_id]


def _service_title(spec: WebServiceSpec) -> str:
    return spec.title_ru if get_lang() == "ru" else spec.title_en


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


def _creds_path(data_dir: Path, service_id: str) -> Path:
    spec = get_web_service(service_id)
    return data_dir / "credentials" / spec.creds_filename


def _env_prefix(service_id: str) -> str:
    return f"{service_id.upper()}_UI"


def save_service_credentials(
    data_dir: Path,
    service_id: str,
    *,
    domain: str,
    username: str,
    password: str,
    proxy_mode: str,
    api_key: str = "",
    bind_host: str = "127.0.0.1",
    user: str = "",
) -> Path:
    creds_dir = data_dir / "credentials"
    if creds_dir.is_symlink():
        raise RuntimeError(f"Refusing symlinked credentials directory: {creds_dir}")
    creds_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    os.chmod(creds_dir, 0o700)
    _chown_user(creds_dir, user)
    pfx = _env_prefix(service_id)
    lines = [
        f"{pfx}_DOMAIN={domain}",
        f"{pfx}_USER={username}",
        f"{pfx}_PASSWORD={password}",
        f"{pfx}_PROXY={proxy_mode}",
        f"{pfx}_BIND_HOST={bind_host}",
    ]
    if api_key:
        lines.append(f"{pfx}_API_KEY={api_key}")
    path = _creds_path(data_dir, service_id)
    _atomic_write(path, "\n".join(lines) + "\n", 0o600, user=user)
    return path


def load_service_credentials(data_dir: Path, service_id: str) -> dict[str, str]:
    path = _creds_path(data_dir, service_id)
    if not path.is_file() or path.is_symlink():
        return {}
    raw = read_env(path)
    pfx = _env_prefix(service_id)
    return {
        "domain": raw.get(f"{pfx}_DOMAIN", "").strip(),
        "username": raw.get(f"{pfx}_USER", "").strip(),
        "password": raw.get(f"{pfx}_PASSWORD", "").strip(),
        "proxy_mode": raw.get(f"{pfx}_PROXY", "").strip(),
        "api_key": raw.get(f"{pfx}_API_KEY", "").strip(),
        "bind_host": raw.get(f"{pfx}_BIND_HOST", "127.0.0.1").strip() or "127.0.0.1",
        "raw": raw,
    }


def clear_service_credentials(data_dir: Path, service_id: str) -> None:
    path = _creds_path(data_dir, service_id)
    if path.is_file() and not path.is_symlink():
        path.unlink(missing_ok=True)


def service_access_lines(data_dir: Path, service_id: str) -> list[str]:
    """Return formatted 'My links & passwords' block for one web service if configured."""
    spec = get_web_service(service_id)
    creds = load_service_credentials(data_dir, service_id)
    if not creds:
        return []
    proxy_mode = creds["proxy_mode"]
    domain = creds["domain"]
    username = creds["username"]
    password = creds["password"]
    api_key = creds["api_key"]
    heading = t("card_skillshare_heading") if service_id == "skillshare" else f"{_service_title(spec)}:"

    if proxy_mode == "local":
        sec = get_security_settings(data_dir)
        user = get_server_user(data_dir) or "admin"
        ssh_port = int(sec.get("ssh_port") or 22)
        port_flag = f"-p {ssh_port} " if ssh_port != 22 else ""
        host = detect_public_ipv4() or "<VPS_IP>"
        return [
            heading,
            f"  ssh {port_flag}-L {spec.port}:127.0.0.1:{spec.port} {user}@{host}  ->  http://127.0.0.1:{spec.port}",
        ]
    if not domain:
        return []
    lines = [
        heading,
        f"  {t('card_web_url')}:  https://{domain}" if spec.api_bearer else f"  https://{domain}",
    ]
    if username and password:
        lines.append(f"  {t('card_login')}:   {username}")
        lines.append(f"  {t('card_password')}:  {password}")
    if spec.api_bearer and api_key:
        lines.append(f"  {t('card_api_url')}:  https://{domain}/v1")
        lines.append(f"  API Key: {api_key}")
    return lines


def all_web_service_access_lines(data_dir: Path) -> list[str]:
    """Return combined 'My links & passwords' lines for ALL configured web subdomains."""
    out: list[str] = []
    for sid in ("skillshare", "voice", "speaches", "paseo", "t3code"):
        block = service_access_lines(data_dir, sid)
        if block:
            if out:
                out.append("")
            out.extend(block)
    return out


def _wait_for_port(port: int, host: str = "127.0.0.1", timeout_sec: float = 12.0) -> bool:
    deadline = time.monotonic() + timeout_sec
    while time.monotonic() < deadline:
        try:
            with socket.create_connection((host, port), timeout=0.4):
                return True
        except OSError:
            time.sleep(0.3)
    return False


def _container_running(name: str) -> bool:
    if not name or not shutil.which("docker"):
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


def is_web_service_running(service_id: str) -> bool:
    spec = get_web_service(service_id)
    if spec.container_name:
        return _container_running(spec.container_name)
    if spec.unit_name:
        try:
            return subprocess.run(
                ["systemctl", "is-active", "--quiet", spec.unit_name],
                capture_output=True, timeout=4, check=False,
            ).returncode == 0
        except Exception:
            return False
    return False


def detect_docker_bridge(network_name: str) -> tuple[str, str]:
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


def detect_edge_mode(data_dir: Path) -> str:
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


def proxy_label(proxy_mode: str) -> str:
    return {
        "openship": "Openship",
        "dokploy": "Dokploy (Traefik)",
        "coolify_traefik": "Coolify (Traefik)",
        "coolify_caddy": "Coolify (Caddy)",
        "caddy": "Caddy",
        "standalone_caddy": "Caddy (standalone)",
        "local": "SSH / Tailscale",
    }.get(proxy_mode, proxy_mode)


def _ufw_comment(service_id: str) -> str:
    return f"serverup:proxy-{service_id}"


def _ufw_clear_service_bridge_rules(service_id: str) -> None:
    if not shutil.which("ufw"):
        return
    tags = {_ufw_comment(service_id)}
    if service_id == "skillshare":
        tags.add("serverup:skillshare-bridge")
    try:
        out = subprocess.run(["ufw", "status", "numbered"], capture_output=True, text=True, timeout=8, check=False)
        if out.returncode != 0:
            return
        nums: list[int] = []
        for line in out.stdout.splitlines():
            if any(tag in line for tag in tags):
                m = re.match(r"^\[\s*(\d+)\]", line.strip())
                if m:
                    nums.append(int(m.group(1)))
        for num in sorted(nums, reverse=True):
            subprocess.run(["ufw", "--force", "delete", str(num)], capture_output=True, timeout=8, check=False)
    except Exception:
        pass


def _ufw_allow_service_bridge(service_id: str, port: int, subnet: str, gw: str) -> None:
    """Allow ONLY the internal Docker bridge subnet to reach <gw>:<port>/tcp when UFW is active."""
    _ufw_clear_service_bridge_rules(service_id)
    if not subnet or not gw or gw == "127.0.0.1" or not shutil.which("ufw"):
        return
    st = subprocess.run(["ufw", "status"], capture_output=True, text=True, timeout=5, check=False)
    if "Status: active" not in (st.stdout or ""):
        return
    subprocess.run(
        [
            "ufw", "allow", "from", subnet, "to", gw,
            "port", str(port), "proto", "tcp",
            "comment", _ufw_comment(service_id),
        ],
        capture_output=True, timeout=8, check=False,
    )


def suggest_service_domains(data_dir: Path, prefix: str, pub_ip: str = "") -> tuple[str, str]:
    """Return (free_sslip_subdomain, custom_subdomain_suggestion) for <prefix>.<domain>."""
    cur_dom = normalize_domain(read_env(data_dir / ".env").get("SERVER_DOMAIN", ""))
    ip = pub_ip or detect_public_ipv4()
    free_dom = ""
    custom_dom = ""
    if cur_dom and is_temp_domain(cur_dom):
        free_dom = cur_dom if cur_dom.startswith(f"{prefix}.") else f"{prefix}.{cur_dom}"
    elif ip:
        free_dom = f"{prefix}.{ip_to_sslip(ip)}"
    if cur_dom and is_valid_domain(cur_dom) and not is_temp_domain(cur_dom) and not is_opsh_cloud_domain(cur_dom):
        parts = cur_dom.split(".")
        base = ".".join(parts[1:]) if len(parts) >= 3 else cur_dom
        custom_dom = cur_dom if cur_dom.startswith(f"{prefix}.") else f"{prefix}.{base}"
    return free_dom, custom_dom


def _prompt_service_domain(data_dir: Path, spec: WebServiceSpec) -> str:
    free_dom, custom_dom = suggest_service_domains(data_dir, spec.subdomain_prefix)
    opts: list[tuple[str, str]] = []
    if free_dom:
        opts.append(("free", ui.ico("cloud", t("ss_dom_free", domain=free_dom))))
    if custom_dom:
        opts.append(("suggested", ui.ico("web", t("ss_dom_suggested", domain=custom_dom))))
    opts.append(("custom", ui.ico("web", t("ss_dom_custom"))))

    title = _service_title(spec)
    while True:
        pick = ui.select(t("wp_dom_prompt", name=title), opts, default=0) or "custom"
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
                t("wp_dom_enter", name=title),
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


def build_openship_service_vhost(
    domain: str,
    htpasswd_container_path: str,
    port: int,
    *,
    auth_realm: str = "Serverup",
    api_bearer_token: str = "",
) -> str:
    """Render an OpenResty HTTPS vhost with Basic Auth, WebSocket upgrade & optional Bearer /v1/ API."""
    proxy_common = (
        f"        proxy_pass http://127.0.0.1:{port};\n"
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
    )
    extra_locations = ""
    if api_bearer_token:
        extra_locations = (
            "    location = /health {\n"
            f"        proxy_pass http://127.0.0.1:{port}/health;\n"
            "    }\n"
            "\n"
            "    location ^~ /v1/ {\n"
            "        error_page 418 = @v1_bearer_ok;\n"
            f'        if ($http_authorization = "Bearer {api_bearer_token}") {{\n'
            "            return 418;\n"
            "        }\n"
            f'        auth_basic "{auth_realm}";\n'
            f"        auth_basic_user_file {htpasswd_container_path};\n"
            f"{proxy_common}"
            "    }\n"
            "\n"
            "    location @v1_bearer_ok {\n"
            f"{proxy_common}"
            "    }\n"
            "\n"
        )
        root_loc = (
            "    location / {\n"
            f'        auth_basic "{auth_realm}";\n'
            f"        auth_basic_user_file {htpasswd_container_path};\n"
            f"{proxy_common}"
            "    }\n"
        )
        server_auth = ""
    else:
        server_auth = (
            f'    auth_basic "{auth_realm}";\n'
            f"    auth_basic_user_file {htpasswd_container_path};\n\n"
        )
        root_loc = (
            "    location / {\n"
            f"{proxy_common}"
            "    }\n"
        )

    return (
        f"# Managed by serverup — password-protected {auth_realm} ({domain})\n"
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
        "    client_max_body_size 100m;\n"
        "\n"
        f"    ssl_certificate /etc/letsencrypt/live/{domain}/fullchain.pem;\n"
        f"    ssl_certificate_key /etc/letsencrypt/live/{domain}/privkey.pem;\n"
        "    ssl_protocols TLSv1.2 TLSv1.3;\n"
        "\n"
        f"{server_auth}"
        f"{extra_locations}"
        f"{root_loc}"
        "}\n"
    )


def build_traefik_service_yaml(
    service_id: str,
    domain: str,
    username: str,
    pw_hash: str,
    upstream_host: str,
    port: int,
    *,
    http_ep: str = "web",
    https_ep: str = "websecure",
    cert_resolver: str = "letsencrypt",
    api_bearer_token: str = "",
) -> str:
    """Render a Traefik v3 dynamic file-provider route with Basic Auth + optional Bearer /v1 API."""
    safe_user = f"{username}:{pw_hash}".replace("'", "''")
    pfx = f"serverup-{service_id}"
    extra_routers = ""
    if api_bearer_token:
        safe_tok = api_bearer_token.replace("`", "")
        extra_routers = (
            f"    {pfx}-health:\n"
            f"      rule: \"Host(`{domain}`) && Path(`/health`)\"\n"
            "      priority: 200\n"
            "      entryPoints:\n"
            f"        - {https_ep}\n"
            "      tls:\n"
            f"        certResolver: {cert_resolver}\n"
            f"      service: {pfx}-svc\n"
            f"    {pfx}-api:\n"
            f"      rule: \"Host(`{domain}`) && PathPrefix(`/v1/`) && Header(`Authorization`, `Bearer {safe_tok}`)\"\n"
            "      priority: 150\n"
            "      entryPoints:\n"
            f"        - {https_ep}\n"
            "      middlewares:\n"
            f"        - {pfx}-strip-auth\n"
            "      tls:\n"
            f"        certResolver: {cert_resolver}\n"
            f"      service: {pfx}-svc\n"
        )
    return (
        f"# Managed by serverup — password-protected {service_id} ({domain})\n"
        "http:\n"
        "  routers:\n"
        f"    {pfx}-http:\n"
        f"      rule: \"Host(`{domain}`)\"\n"
        "      entryPoints:\n"
        f"        - {http_ep}\n"
        "      middlewares:\n"
        f"        - {pfx}-redirect\n"
        f"      service: {pfx}-svc\n"
        f"{extra_routers}"
        f"    {pfx}-https:\n"
        f"      rule: \"Host(`{domain}`)\"\n"
        "      entryPoints:\n"
        f"        - {https_ep}\n"
        "      middlewares:\n"
        f"        - {pfx}-auth\n"
        f"        - {pfx}-strip-auth\n"
        "      tls:\n"
        f"        certResolver: {cert_resolver}\n"
        f"      service: {pfx}-svc\n"
        "  middlewares:\n"
        f"    {pfx}-redirect:\n"
        "      redirectScheme:\n"
        "        scheme: https\n"
        "        permanent: true\n"
        f"    {pfx}-auth:\n"
        "      basicAuth:\n"
        "        users:\n"
        f"          - '{safe_user}'\n"
        f"    {pfx}-strip-auth:\n"
        "      headers:\n"
        "        customRequestHeaders:\n"
        '          Authorization: ""\n'
        "  services:\n"
        f"    {pfx}-svc:\n"
        "      loadBalancer:\n"
        "        servers:\n"
        f'          - url: "http://{upstream_host}:{port}"\n'
    )


def build_caddy_service_snippet(
    domain: str,
    username: str,
    pw_hash: str,
    upstream_host: str,
    port: int,
    *,
    api_bearer_token: str = "",
) -> str:
    """Render a Caddyfile site block with bcrypt Basic Auth and optional Bearer /v1 API."""
    if api_bearer_token:
        return (
            f"# Managed by serverup — password-protected Web UI + Bearer API ({domain})\n"
            f"{domain} {{\n"
            "    @health path /health\n"
            "    handle @health {\n"
            f"        reverse_proxy {upstream_host}:{port}\n"
            "    }\n"
            "    @api_key {\n"
            "        path /v1/*\n"
            f'        header Authorization "Bearer {api_bearer_token}"\n'
            "    }\n"
            "    handle @api_key {\n"
            f"        reverse_proxy {upstream_host}:{port} {{\n"
            "            header_up -Authorization\n"
            "        }\n"
            "    }\n"
            "    handle {\n"
            "        basic_auth {\n"
            f"            {username} {pw_hash}\n"
            "        }\n"
            f"        reverse_proxy {upstream_host}:{port} {{\n"
            "            header_up -Authorization\n"
            "        }\n"
            "    }\n"
            "}\n"
        )
    return (
        f"# Managed by serverup — password-protected Web UI ({domain})\n"
        f"{domain} {{\n"
        "    basic_auth {\n"
        f"        {username} {pw_hash}\n"
        "    }\n"
        f"    reverse_proxy {upstream_host}:{port} {{\n"
        "        header_up -Authorization\n"
        "    }\n"
        "}\n"
    )


def _install_openship_renew_timer() -> None:
    svc = (
        "[Unit]\nDescription=Renew serverup Let's Encrypt certs via openship-edge\n\n"
        "[Service]\nType=oneshot\n"
        'ExecStart=/usr/bin/docker exec openship-edge certbot renew --http-01-port 49180 --deploy-hook "openresty -s reload"\n'
    )
    tmr = (
        "[Unit]\nDescription=Daily Let's Encrypt renewal for serverup web subdomains\n\n"
        "[Timer]\nOnCalendar=daily\nRandomizedDelaySec=2h\nPersistent=true\n\n"
        "[Install]\nWantedBy=timers.target\n"
    )
    # Retire legacy skillshare-only timer cleanly
    if _LEGACY_RENEW_TMR_PATH.is_file() or _LEGACY_RENEW_SVC_PATH.is_file():
        subprocess.run(["systemctl", "disable", "--now", "serverup-skillshare-renew.timer"], capture_output=True, timeout=10, check=False)
        _LEGACY_RENEW_TMR_PATH.unlink(missing_ok=True)
        _LEGACY_RENEW_SVC_PATH.unlink(missing_ok=True)
    _atomic_write(_RENEW_SVC_PATH, svc, 0o644)
    _atomic_write(_RENEW_TMR_PATH, tmr, 0o644)
    subprocess.run(["systemctl", "daemon-reload"], capture_output=True, timeout=10, check=False)
    subprocess.run(["systemctl", "enable", "--now", "serverup-edge-renew.timer"], capture_output=True, timeout=10, check=False)


def _maybe_remove_openship_renew_timer() -> None:
    remaining = list(_OPENSHIP_EDGE_SITES.glob("_serverup-*.conf")) if _OPENSHIP_EDGE_SITES.is_dir() else []
    if remaining:
        return
    for svc_p, tmr_p, name in (
        (_RENEW_SVC_PATH, _RENEW_TMR_PATH, "serverup-edge-renew.timer"),
        (_LEGACY_RENEW_SVC_PATH, _LEGACY_RENEW_TMR_PATH, "serverup-skillshare-renew.timer"),
    ):
        if tmr_p.is_file() or svc_p.is_file():
            subprocess.run(["systemctl", "disable", "--now", name], capture_output=True, timeout=10, check=False)
            tmr_p.unlink(missing_ok=True)
            svc_p.unlink(missing_ok=True)
    subprocess.run(["systemctl", "daemon-reload"], capture_output=True, timeout=10, check=False)


def _sync_standalone_edge_caddy(data_dir: Path, email: str, user: str = "") -> None:
    """Start, reload, or stop the shared lightweight serverup-edge-caddy container (~20 MB)."""
    edge_dir = data_dir / "edge-proxy"
    sites_dir = edge_dir / "sites"
    # Stop legacy single-site container if present
    if shutil.which("docker"):
        subprocess.run(["docker", "rm", "-f", _LEGACY_STANDALONE_CADDY_NAME], capture_output=True, timeout=10, check=False)
    snippets = sorted(sites_dir.glob("*.caddy")) if sites_dir.is_dir() else []
    if not snippets:
        if shutil.which("docker"):
            subprocess.run(["docker", "rm", "-f", _STANDALONE_CADDY_NAME], capture_output=True, timeout=15, check=False)
        return
    if edge_dir.is_symlink():
        raise RuntimeError(f"Refusing symlinked directory: {edge_dir}")
    edge_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    _chown_user(edge_dir, user)
    main_cf = edge_dir / "Caddyfile"
    _atomic_write(main_cf, f"{{\n    email {email}\n}}\n\nimport /etc/caddy/sites/*.caddy\n", 0o644, user=user)

    if _container_running(_STANDALONE_CADDY_NAME):
        r = subprocess.run(
            ["docker", "exec", _STANDALONE_CADDY_NAME, "caddy", "reload", "--config", "/etc/caddy/Caddyfile"],
            capture_output=True, text=True, timeout=15, check=False,
        )
        if r.returncode == 0:
            return
    subprocess.run(["docker", "rm", "-f", _STANDALONE_CADDY_NAME], capture_output=True, timeout=15, check=False)
    res = subprocess.run(
        [
            "docker", "run", "-d",
            "--name", _STANDALONE_CADDY_NAME,
            "--restart", "unless-stopped",
            "--network", "host",
            "--label", "com.serverup.managed=true",
            "--label", "com.serverup.tool=edge-proxy",
            "-v", f"{main_cf}:/etc/caddy/Caddyfile:ro",
            "-v", f"{sites_dir}:/etc/caddy/sites:ro",
            "-v", "serverup-edge-caddy-data:/data",
            "-v", "serverup-edge-caddy-config:/config",
            "caddy:2.9-alpine",
        ],
        capture_output=True, text=True, timeout=120, check=False,
    )
    if res.returncode != 0:
        raise RuntimeError((res.stderr or res.stdout or "Failed to start standalone Caddy").strip())


def _deploy_proxy_for_service(
    spec: WebServiceSpec,
    target_mode: str,
    data_dir: Path,
    domain: str,
    username: str,
    password: str,
    email: str,
    user: str,
    api_key: str = "",
) -> tuple[str, str]:
    """Deploy proxy route for one service; returns (certified_domain, bind_host)."""
    bind_host = "127.0.0.1"
    bridge_subnet = ""
    if target_mode == "caddy":
        bind_host, bridge_subnet = detect_docker_bridge("edge-proxy")
    elif target_mode == "dokploy":
        bind_host, bridge_subnet = detect_docker_bridge("dokploy-network")
    elif target_mode in ("coolify_traefik", "coolify_caddy"):
        bind_host, bridge_subnet = detect_docker_bridge("coolify")

    if target_mode == "openship":
        certified_domain = _issue_le_cert_via_openship_edge(domain, email)
        pw_hash = _hash_sha512_via_edge(password)
        ht_name = f"_serverup-{spec.id}.htpasswd"
        cf_name = f"_serverup-{spec.id}.conf"
        ht_host = _OPENSHIP_EDGE_SITES / ht_name
        cf_host = _OPENSHIP_EDGE_SITES / cf_name
        ht_in_edge = f"/usr/local/openresty/nginx/conf/sites-enabled/{ht_name}"

        _atomic_write(ht_host, f"{username}:{pw_hash}\n", 0o644)
        vhost = build_openship_service_vhost(
            certified_domain, ht_in_edge, spec.port, auth_realm=spec.auth_realm, api_bearer_token=api_key,
        )
        # 0600 root:root when Bearer token is embedded (OpenResty master reads .conf as root)
        _atomic_write(cf_host, vhost, 0o600 if api_key else 0o644)
        t_res = subprocess.run(["docker", "exec", "openship-edge", "openresty", "-t"], capture_output=True, text=True, timeout=15, check=False)
        if t_res.returncode != 0:
            cf_host.unlink(missing_ok=True)
            ht_host.unlink(missing_ok=True)
            raise RuntimeError((t_res.stderr or t_res.stdout or "openresty -t failed").strip())
        rel = subprocess.run(["docker", "exec", "openship-edge", "openresty", "-s", "reload"], capture_output=True, text=True, timeout=15, check=False)
        if rel.returncode != 0:
            raise RuntimeError((rel.stderr or rel.stdout or "openresty reload failed").strip())
        _install_openship_renew_timer()
        return certified_domain, "127.0.0.1"

    if target_mode == "dokploy":
        pw_hash = _hash_traefik_password(password)
        body = build_traefik_service_yaml(
            spec.id, domain, username, pw_hash, bind_host, spec.port,
            http_ep="web", https_ep="websecure", api_bearer_token=api_key,
        )
        _atomic_write(_DOKPLOY_DYNAMIC_DIR / f"serverup-{spec.id}.yml", body, 0o600 if api_key else 0o644)
        _ufw_allow_service_bridge(spec.id, spec.port, bridge_subnet, bind_host)
        return domain, bind_host

    if target_mode == "coolify_traefik":
        pw_hash = _hash_traefik_password(password)
        body = build_traefik_service_yaml(
            spec.id, domain, username, pw_hash, bind_host, spec.port,
            http_ep="http", https_ep="https", api_bearer_token=api_key,
        )
        _atomic_write(_COOLIFY_DYNAMIC_DIR / f"serverup-{spec.id}.yaml", body, 0o600 if api_key else 0o644)
        _ufw_allow_service_bridge(spec.id, spec.port, bridge_subnet, bind_host)
        return domain, bind_host

    if target_mode == "coolify_caddy":
        pw_hash = _hash_caddy_password(password, container_name="coolify-proxy")
        body = build_caddy_service_snippet(domain, username, pw_hash, bind_host, spec.port, api_bearer_token=api_key)
        _atomic_write(_COOLIFY_DYNAMIC_DIR / f"serverup-{spec.id}.caddy", body, 0o600 if api_key else 0o644)
        _ufw_allow_service_bridge(spec.id, spec.port, bridge_subnet, bind_host)
        return domain, bind_host

    if target_mode == "caddy":
        pw_hash = _hash_caddy_password(password, container_name="server-caddy")
        body = build_caddy_service_snippet(domain, username, pw_hash, bind_host, spec.port, api_bearer_token=api_key)
        _atomic_write(data_dir / "caddy" / "sites" / f"serverup-{spec.id}.caddy", body, 0o644, user=user)
        if spec.id == "skillshare":
            (data_dir / "caddy" / "sites" / "skillshare.caddy").unlink(missing_ok=True)
        subprocess.run(
            ["docker", "exec", "server-caddy", "caddy", "reload", "--config", "/etc/caddy/serverup/Caddyfile"],
            capture_output=True, timeout=15, check=False,
        )
        _ufw_allow_service_bridge(spec.id, spec.port, bridge_subnet, bind_host)
        return domain, bind_host

    # standalone_caddy (shared lightweight host-network container)
    pw_hash = _hash_caddy_password(password, container_name=_STANDALONE_CADDY_NAME if _container_running(_STANDALONE_CADDY_NAME) else "")
    sites_dir = data_dir / "edge-proxy" / "sites"
    sites_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    _chown_user(sites_dir, user)
    body = build_caddy_service_snippet(domain, username, pw_hash, "127.0.0.1", spec.port, api_bearer_token=api_key)
    _atomic_write(sites_dir / f"{spec.id}.caddy", body, 0o644, user=user)
    _sync_standalone_edge_caddy(data_dir, email, user=user)
    return domain, "127.0.0.1"


def teardown_service_proxy(data_dir: Path, service_id: str) -> None:
    """Remove proxy routes & UFW bridge rules for ONE web service."""
    removed_openship = False
    for p in (
        _OPENSHIP_EDGE_SITES / f"_serverup-{service_id}.conf",
        _OPENSHIP_EDGE_SITES / f"_serverup-{service_id}.htpasswd",
    ):
        if p.is_file() and not p.is_symlink():
            p.unlink(missing_ok=True)
            removed_openship = True
    if removed_openship and _container_running("openship-edge"):
        subprocess.run(["docker", "exec", "openship-edge", "openresty", "-s", "reload"], capture_output=True, timeout=15, check=False)
    _maybe_remove_openship_renew_timer()

    for route_p in (
        _DOKPLOY_DYNAMIC_DIR / f"serverup-{service_id}.yml",
        _COOLIFY_DYNAMIC_DIR / f"serverup-{service_id}.yaml",
        _COOLIFY_DYNAMIC_DIR / f"serverup-{service_id}.caddy",
    ):
        if route_p.is_file() and not route_p.is_symlink():
            route_p.unlink(missing_ok=True)

    caddy_files = [data_dir / "caddy" / "sites" / f"serverup-{service_id}.caddy"]
    if service_id == "skillshare":
        caddy_files.append(data_dir / "caddy" / "sites" / "skillshare.caddy")
    removed_caddy = False
    for cf in caddy_files:
        if cf.is_file() and not cf.is_symlink():
            cf.unlink(missing_ok=True)
            removed_caddy = True
    if removed_caddy and _container_running("server-caddy"):
        subprocess.run(
            ["docker", "exec", "server-caddy", "caddy", "reload", "--config", "/etc/caddy/serverup/Caddyfile"],
            capture_output=True, timeout=15, check=False,
        )

    st_site = data_dir / "edge-proxy" / "sites" / f"{service_id}.caddy"
    if st_site.is_file() and not st_site.is_symlink():
        st_site.unlink(missing_ok=True)
        email = read_env(data_dir / ".env").get("ACME_EMAIL", "").strip() or "admin@example.org"
        _sync_standalone_edge_caddy(data_dir, email)
    elif service_id == "skillshare" and shutil.which("docker"):
        subprocess.run(["docker", "rm", "-f", _LEGACY_STANDALONE_CADDY_NAME], capture_output=True, timeout=10, check=False)

    _ufw_clear_service_bridge_rules(service_id)


def teardown_all_web_proxies(data_dir: Path) -> None:
    """Tear down all managed web service proxies (called before switching hosting platforms)."""
    for sid in WEB_SERVICES:
        teardown_service_proxy(data_dir, sid)
    if shutil.which("docker"):
        subprocess.run(["docker", "rm", "-f", _STANDALONE_CADDY_NAME, _LEGACY_STANDALONE_CADDY_NAME], capture_output=True, timeout=15, check=False)


def verify_service_e2e(
    domain: str,
    username: str,
    password: str,
    *,
    api_key: str = "",
    attempts: int = 4,
    delay_sec: float = 2.0,
    run_fn=subprocess.run,
) -> tuple[bool, str]:
    """End-to-end live check through the real HTTPS subdomain:
    1) Unauthenticated GET / MUST return 401 (valid TLS + Basic Auth lock),
    2) Authenticated GET / (creds via curl -K - stdin, never argv) MUST return 200/301/302/304,
    3) If api_key is set, GET /v1/models with Bearer token via stdin MUST return 200.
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
            safe_u = username.replace("\\", "\\\\").replace('"', '\\"')
            safe_p = password.replace("\\", "\\\\").replace('"', '\\"')
            r_auth = run_fn(
                ["curl", "-sS", "--connect-timeout", "4", "--max-time", "8", "-K", "-", "-o", "/dev/null", "-w", "%{http_code}", url],
                input=f'user = "{safe_u}:{safe_p}"\n',
                capture_output=True, text=True, timeout=12, check=False,
            )
            code_auth = (r_auth.stdout or "").strip()
            if r_auth.returncode == 0 and code_auth in ("200", "301", "302", "304"):
                if not api_key:
                    return True, f"HTTPS 401 -> {code_auth}"
                api_url = f"https://{domain}/v1/models"
                # 3a) Unauthenticated /v1/models MUST be rejected (401)
                r_api_unauth = run_fn(
                    ["curl", "-sS", "--connect-timeout", "4", "--max-time", "8", "-o", "/dev/null", "-w", "%{http_code}", api_url],
                    capture_output=True, text=True, timeout=12, check=False,
                )
                code_api_unauth = (r_api_unauth.stdout or "").strip()
                # 3b) Browser Basic Auth on /v1/models MUST succeed (200) so Web UI works
                r_api_basic = run_fn(
                    ["curl", "-sS", "--connect-timeout", "4", "--max-time", "8", "-K", "-", "-o", "/dev/null", "-w", "%{http_code}", api_url],
                    input=f'user = "{safe_u}:{safe_p}"\n',
                    capture_output=True, text=True, timeout=12, check=False,
                )
                code_api_basic = (r_api_basic.stdout or "").strip()
                # 3c) External Bearer API key on /v1/models MUST succeed (200)
                safe_k = api_key.replace("\\", "\\\\").replace('"', '\\"')
                r_api = run_fn(
                    ["curl", "-sS", "--connect-timeout", "4", "--max-time", "8", "-K", "-", "-o", "/dev/null", "-w", "%{http_code}", api_url],
                    input=f'header = "Authorization: Bearer {safe_k}"\n',
                    capture_output=True, text=True, timeout=12, check=False,
                )
                code_api = (r_api.stdout or "").strip()
                if (
                    r_api_unauth.returncode == 0 and code_api_unauth == "401"
                    and r_api_basic.returncode == 0 and code_api_basic == "200"
                    and r_api.returncode == 0 and code_api == "200"
                ):
                    return True, f"HTTPS 401 -> {code_auth} · API Basic+Bearer 200"
                last_detail = f"API unauth={code_api_unauth or 'err'} basic={code_api_basic or 'err'} bearer={code_api or 'err'}"
            else:
                last_detail = f"auth HTTP {code_auth or 'error'}"
        else:
            err_hint = (r_unauth.stderr or "").strip().splitlines()[-1] if (r_unauth.stderr or "").strip() else ""
            last_detail = f"unauth HTTP {code_unauth or '000'}" + (f" ({err_hint[:80]})" if err_hint else "")
        if i + 1 < attempts:
            time.sleep(delay_sec)
    return False, last_detail


def _run_agents_sh(repo_root: Path, args: list[str], env: dict[str, str] | None = None) -> None:
    res = subprocess.run(
        ["bash", str(repo_root / "system/agents.sh"), *args],
        cwd=str(repo_root), stdin=subprocess.DEVNULL, capture_output=True, text=True, check=False, env=env,
    )
    if res.returncode != 0:
        raise RuntimeError((res.stderr or res.stdout or f"Exit code {res.returncode}").strip())


def _apply_harden_fw(repo_root: Path, data_dir: Path, user: str) -> None:
    env = dict(
        os.environ,
        SERVERUP_DATA_DIR=str(data_dir),
        SERVER_ENV_FILE=str(data_dir / ".env"),
        SERVERUP_USER=user,
        SERVERUP_SKIP_UPGRADE="1",
    )
    subprocess.run(["bash", str(repo_root / "system/harden.sh")], cwd=str(repo_root), capture_output=True, env=env, check=False)


def _sync_public_edge_flag(data_dir: Path, user: str) -> bool:
    """Update state['skillshare_ui_public'] (tracks whether standalone edge proxy needs 80/443 open)."""
    any_standalone = False
    for sid in WEB_SERVICES:
        c = load_service_credentials(data_dir, sid)
        if c.get("proxy_mode") == "standalone_caddy":
            any_standalone = True
            break
    st = load_server_state(data_dir)
    prev = bool(st.get("skillshare_ui_public"))
    if prev != any_standalone:
        st["skillshare_ui_public"] = any_standalone
        save_server_state(data_dir, st, user=user)
        return True
    return False


def _ensure_backend_running(
    repo_root: Path,
    user: str,
    user_home: Path,
    spec: WebServiceSpec,
    bind_host: str,
    origin_url: str = "",
) -> None:
    if spec.id == "skillshare":
        cfg = user_home / ".config" / "skillshare" / "config.yaml"
        if not cfg.is_file():
            from cli.github import _run_as_user
            _run_as_user(
                user, user_home,
                ["skillshare", "init", "--no-copy", "--all-targets", "--no-git", "--no-skill"],
                capture=True, timeout=30,
            )
    svc_env = dict(os.environ)
    if spec.host_env_var:
        svc_env[spec.host_env_var] = bind_host
    if spec.origin_env_var:
        svc_env[spec.origin_env_var] = origin_url
    _run_agents_sh(repo_root, ["service", user, spec.service_tool_id, "enable"], env=svc_env)
    if not _wait_for_port(spec.port, host=bind_host, timeout_sec=15.0):
        detail = ""
        if spec.unit_name:
            tail = subprocess.run(
                ["journalctl", "-u", spec.unit_name, "-n", "6", "--no-pager"],
                capture_output=True, text=True, timeout=5, check=False,
            )
            detail = (tail.stdout or tail.stderr or "").strip()
        raise RuntimeError(detail or f"{spec.title_en} failed to listen on {bind_host}:{spec.port}")


def restart_web_service(repo_root: Path, data_dir: Path, service_id: str) -> None:
    """Restart the backend daemon/container for a configured web service preserving bind/origin."""
    spec = get_web_service(service_id)
    user = get_server_user(data_dir)
    user_home = get_user_home(user) if user else None
    if not user or not user_home:
        raise RuntimeError(t("ai_no_user"))
    creds = load_service_credentials(data_dir, service_id)
    dom = creds.get("domain", "")
    proxy_mode = creds.get("proxy_mode", "")
    bind_host = "127.0.0.1"
    if proxy_mode == "caddy":
        bind_host, _ = detect_docker_bridge("edge-proxy")
    elif proxy_mode == "dokploy":
        bind_host, _ = detect_docker_bridge("dokploy-network")
    elif proxy_mode in ("coolify_traefik", "coolify_caddy"):
        bind_host, _ = detect_docker_bridge("coolify")
    with ui.Spinner(t("wp_starting_svc", name=_service_title(spec))):
        _ensure_backend_running(
            repo_root, user, user_home, spec, bind_host, origin_url=f"https://{dom}" if dom else "",
        )
    ui.ok(t("wp_restarted", name=_service_title(spec)))


def enable_web_service(
    repo_root: Path,
    data_dir: Path,
    service_id: str,
    *,
    rotate_password_only: bool = False,
) -> bool:
    """Enable password-protected HTTPS subdomain (or private local mode) for ANY registered web service."""
    if os.geteuid() != 0:
        ui.err(t("need_root"))
        return False
    spec = get_web_service(service_id)
    user = get_server_user(data_dir)
    user_home = get_user_home(user) if user else None
    if not user or not user_home:
        ui.err(t("ai_no_user"))
        return False

    # Ensure tool is installed before exposing its web UI
    if spec.install_tool_id == "speaches":
        if not shutil.which("docker"):
            ui.err("Docker is required for Speaches.")
            return False
    else:
        from cli.catalog import get_tool, resolve_tool_binary
        t_spec = get_tool(spec.install_tool_id)
        if t_spec and not resolve_tool_binary(t_spec, user_home):
            with ui.Spinner(t("ai_installing_tool", name=_service_title(spec))):
                _run_agents_sh(repo_root, ["install", user, spec.install_tool_id])

    if service_id == "voice":
        # Clean any legacy Speaches proxy on voice.<domain> first so OpenResty/Caddy/Traefik has zero conflict
        teardown_service_proxy(data_dir, "speaches")
        clear_service_credentials(data_dir, "speaches")

    cur_creds = load_service_credentials(data_dir, service_id)
    edge_mode = detect_edge_mode(data_dir)
    target_mode = edge_mode
    title = _service_title(spec)

    if edge_mode == "none":
        if rotate_password_only and cur_creds.get("proxy_mode") == "standalone_caddy":
            target_mode = "standalone_caddy"
        else:
            has_docker = bool(shutil.which("docker"))
            busy = check_ports_free([80, 443]) if has_docker else []
            if _container_running(_STANDALONE_CADDY_NAME) or _container_running(_LEGACY_STANDALONE_CADDY_NAME):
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
            target_mode = ui.select(t("wp_mode_prompt", name=title), opts, default=0) or "local"

    if target_mode == "local":
        teardown_service_proxy(data_dir, service_id)
        with ui.Spinner(t("wp_starting_svc", name=title)):
            _ensure_backend_running(repo_root, user, user_home, spec, "127.0.0.1", origin_url="")
        save_service_credentials(
            data_dir, service_id, domain="", username="", password="", proxy_mode="local", bind_host="127.0.0.1", user=user,
        )
        fw_changed = _sync_public_edge_flag(data_dir, user)
        st = load_server_state(data_dir)
        ai_tools = set(st.get("ai_tools", []))
        ai_tools.add(spec.install_tool_id)
        st["ai_tools"] = sorted(ai_tools)
        if service_id == "skillshare":
            st["skillshare_ui_enabled"] = True
            st.pop("skillshare_ui_domain", None)
        save_server_state(data_dir, st, user=user)
        if fw_changed:
            _apply_harden_fw(repo_root, data_dir, user)
        ui.ok(t("wp_local_ready", name=title, port=spec.port))
        lines = service_access_lines(data_dir, service_id)
        ui.note_box(title, [*lines[1:], "", f"  {t('ss_ui_saved_hint')}"])
        return True

    if rotate_password_only and cur_creds.get("domain"):
        domain = cur_creds["domain"]
    else:
        domain = _prompt_service_domain(data_dir, spec)

    username = "admin"
    password = secrets.token_urlsafe(14)
    api_key = f"sk-{service_id}-{secrets.token_hex(18)}" if spec.api_bearer else ""
    email = read_env(data_dir / ".env").get("ACME_EMAIL", "").strip() or f"admin@{domain}"

    with ui.Spinner(t("ss_ui_starting_ssl", domain=domain)):
        certified_domain, bind_host = _deploy_proxy_for_service(
            spec, target_mode, data_dir, domain, username, password, email, user, api_key=api_key,
        )

    with ui.Spinner(t("wp_starting_svc", name=title)):
        _ensure_backend_running(
            repo_root, user, user_home, spec, bind_host, origin_url=f"https://{certified_domain}",
        )

    save_service_credentials(
        data_dir, service_id,
        domain=certified_domain, username=username, password=password,
        proxy_mode=target_mode, api_key=api_key, bind_host=bind_host, user=user,
    )
    st = load_server_state(data_dir)
    ai_tools = set(st.get("ai_tools", []))
    ai_tools.add(spec.install_tool_id)
    st["ai_tools"] = sorted(ai_tools)
    if service_id == "skillshare":
        st["skillshare_ui_domain"] = certified_domain
        st["skillshare_ui_enabled"] = True
    elif service_id == "voice":
        st["voice_domain"] = certified_domain
        st["voice_enabled"] = True
        st.pop("speaches_domain", None)
    elif service_id == "speaches":
        st["speaches_domain"] = certified_domain
        st["voice_enabled"] = True
    save_server_state(data_dir, st, user=user)
    if _sync_public_edge_flag(data_dir, user):
        _apply_harden_fw(repo_root, data_dir, user)

    e2e_ok, e2e_detail = verify_service_e2e(certified_domain, username, password, api_key=api_key, attempts=4, delay_sec=2.0)
    if e2e_ok:
        ui.ok(t("ss_ui_e2e_ok", domain=certified_domain))
    else:
        ui.warn(t("ss_ui_e2e_warn", domain=certified_domain, detail=e2e_detail))

    ui.ok(t("wp_ready", name=title))
    card = [
        f"  {t('card_web_url')}:  https://{certified_domain}" if api_key else f"  https://{certified_domain}",
        f"  {t('card_login')}:   {username}",
        f"  {t('card_password')}:  {password}",
    ]
    if api_key:
        card.append(f"  {t('card_api_url')}:  https://{certified_domain}/v1")
        card.append(f"  API Key: {api_key}")
    card.extend([
        f"  {t('ss_ui_proxy_label')}:  {proxy_label(target_mode)}",
        "",
        f"  {t('ss_ui_saved_hint')}",
    ])
    ui.note_box(title, card)
    return True


def disable_web_service(repo_root: Path, data_dir: Path, service_id: str, *, stop_backend: bool = True) -> None:
    if os.geteuid() != 0:
        ui.err(t("need_root"))
        return
    spec = get_web_service(service_id)
    user = get_server_user(data_dir)
    title = _service_title(spec)
    with ui.Spinner(t("wp_stopping", name=title)):
        if stop_backend and user and service_id == "skillshare":
            try:
                _run_agents_sh(repo_root, ["service", user, spec.service_tool_id, "disable"])
            except Exception:
                pass
        elif user and spec.host_env_var and service_id != "skillshare":
            # Re-bind backend cleanly back to 127.0.0.1 without stopping Paseo/Speaches local functionality
            user_home = get_user_home(user)
            if user_home and is_web_service_running(service_id):
                try:
                    _ensure_backend_running(repo_root, user, user_home, spec, "127.0.0.1", origin_url="")
                except Exception:
                    pass
        teardown_service_proxy(data_dir, service_id)
        clear_service_credentials(data_dir, service_id)
        st = load_server_state(data_dir)
        if service_id == "skillshare":
            st["skillshare_ui_enabled"] = False
            st.pop("skillshare_ui_domain", None)
        elif service_id == "voice":
            st.pop("voice_domain", None)
        elif service_id == "speaches":
            st.pop("speaches_domain", None)
        save_server_state(data_dir, st, user=user)
        if user and _sync_public_edge_flag(data_dir, user):
            _apply_harden_fw(repo_root, data_dir, user)
    ui.ok(t("wp_disabled", name=title))


def _speaches_has_loopback_env() -> bool:
    """Verify serverup-speaches sets LOOPBACK_HOST_URL so Gradio never hairpins through Basic Auth."""
    if not shutil.which("docker"):
        return True
    try:
        r = subprocess.run(
            ["docker", "inspect", "-f", "{{range .Config.Env}}{{.}}\n{{end}}", "serverup-speaches"],
            capture_output=True, text=True, timeout=5, check=False,
        )
        return r.returncode == 0 and "LOOPBACK_HOST_URL=http://127.0.0.1:8000" in (r.stdout or "").splitlines()
    except Exception:
        return True


def rebind_all_web_services_after_engine_switch(repo_root: Path, data_dir: Path, user: str = "") -> int:
    """Migrate ALL enabled public web subdomains onto the newly active hosting platform."""
    target_user = user or get_server_user(data_dir)
    user_home = get_user_home(target_user) if target_user else None
    if not target_user or not user_home:
        return 0
    edge_mode = detect_edge_mode(data_dir)
    if edge_mode == "none":
        if shutil.which("docker") and not check_ports_free([80, 443]):
            edge_mode = "standalone_caddy"
        else:
            return 0

    migrated = 0
    for sid, spec in WEB_SERVICES.items():
        creds = load_service_credentials(data_dir, sid)
        domain = creds.get("domain", "")
        username = creds.get("username", "")
        password = creds.get("password", "")
        api_key = creds.get("api_key", "")
        if not (domain and username and password):
            continue
        prev_bind = creds.get("bind_host", "127.0.0.1")
        email = read_env(data_dir / ".env").get("ACME_EMAIL", "").strip() or f"admin@{domain}"
        certified_domain, bind_host = _deploy_proxy_for_service(
            spec, edge_mode, data_dir, domain, username, password, email, target_user, api_key=api_key,
        )
        # Zero-disruption: skip restarting an already-running backend if bind/origin/env are already valid
        needs_backend_restart = (
            not is_web_service_running(sid)
            or bind_host != prev_bind
            or (bool(spec.origin_env_var) and certified_domain != domain)
            or (sid == "speaches" and not _speaches_has_loopback_env())
        )
        if needs_backend_restart:
            _ensure_backend_running(
                repo_root, target_user, user_home, spec, bind_host, origin_url=f"https://{certified_domain}",
            )
        save_service_credentials(
            data_dir, sid,
            domain=certified_domain, username=username, password=password,
            proxy_mode=edge_mode, api_key=api_key, bind_host=bind_host, user=target_user,
        )
        ui.ok(t("wp_rebind_ok", name=_service_title(spec), domain=certified_domain, proxy=proxy_label(edge_mode)))
        migrated += 1

    if migrated and _sync_public_edge_flag(data_dir, target_user):
        _apply_harden_fw(repo_root, data_dir, target_user)
    return migrated


def run_all_web_services_doctor(
    repo_root: Path,
    data_dir: Path,
    *,
    auto_heal_prompt: bool = False,
) -> int:
    """Verify all configured 24/7 AI services and live HTTPS+Auth on EVERY enabled web subdomain."""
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

    for sid, spec in WEB_SERVICES.items():
        creds = load_service_credentials(data_dir, sid)
        domain = creds.get("domain", "")
        username = creds.get("username", "")
        password = creds.get("password", "")
        api_key = creds.get("api_key", "")
        if domain and username and password:
            if sid == "speaches" and not _speaches_has_loopback_env():
                ui.err(t("doc_wp_e2e_fail", name=_service_title(spec), domain=domain, detail="missing LOOPBACK_HOST_URL"))
                failures += 1
                continue
            ok, detail = verify_service_e2e(domain, username, password, api_key=api_key, attempts=2, delay_sec=1.5)
            if ok:
                ui.ok(t("doc_wp_e2e_ok", name=_service_title(spec), domain=domain))
            else:
                ui.err(t("doc_wp_e2e_fail", name=_service_title(spec), domain=domain, detail=detail))
                failures += 1
    return failures


def action_web_service_submenu(repo_root: Path, data_dir: Path, service_id: str) -> None:
    """Reusable interactive menu for managing a single service's HTTPS subdomain & password."""
    spec = get_web_service(service_id)
    title = _service_title(spec)
    while True:
        creds = load_service_credentials(data_dir, service_id)
        dom = creds.get("domain", "")
        proxy_mode = creds.get("proxy_mode", "")
        configured = bool(dom) or proxy_mode == "local"
        running = configured and is_web_service_running(service_id)
        badge = dom or (t("ss_ui_local_mode") if proxy_mode == "local" else "")

        opts: list[tuple[str, str]] = []
        if configured and not running:
            opts.append(("restart", ui.ico("sync", t("ss_act_web_restart"))))
        opts.append((
            "enable",
            f"{'●' if running else '○'} {ui.ico('web', t('ss_act_web_on') if not configured else t('ss_act_web_domain'))}"
            + (f" · {badge}" if badge else ""),
        ))
        if configured:
            opts.append(("creds", ui.ico("key", t("ss_act_web_creds"))))
            if dom:
                opts.append(("reset_pw", ui.ico("lock", t("ss_act_web_reset_pw"))))
            opts.append(("disable", ui.ico("remove", t("ss_act_web_off"))))
        opts.append(("back", ui.ico("back", t("back"))))

        choice = ui.select(title, opts, allow_cancel=True)
        if choice in (None, "back"):
            return
        try:
            if choice == "restart":
                restart_web_service(repo_root, data_dir, service_id)
                ui.pause()
            elif choice == "enable":
                enable_web_service(repo_root, data_dir, service_id, rotate_password_only=False)
                ui.pause()
            elif choice == "creds":
                lines = service_access_lines(data_dir, service_id)
                ui.note_box(title, lines[1:] if len(lines) > 1 else [t("st_off")])
                ui.pause()
            elif choice == "reset_pw":
                enable_web_service(repo_root, data_dir, service_id, rotate_password_only=True)
                ui.pause()
            elif choice == "disable":
                if ui.confirm(t("wp_disable_confirm", name=title), default=False):
                    disable_web_service(repo_root, data_dir, service_id)
        except ui.GoBack:
            continue
        except Exception as exc:
            ui.error_box(t("err_title"), str(exc))
            ui.pause()
