"""Core server operations: Caddy Compose, access card, doctor, redacted report & Docker hygiene."""

from __future__ import annotations

import datetime as dt
import fcntl
import os
from pathlib import Path
import platform
import shutil
import subprocess
import urllib.request

from cli import APP_NAME, VERSION, ui
from cli.agents import agent_connect_lines, agent_usage_lines
from cli.engines import (
    detect_public_ipv4,
    engine_access_lines,
    prompt_domain_choice,
    run_engine_doctor,
)
from cli.i18n import t
from cli.skillshare import run_skillshare_and_agents_doctor, skillshare_ui_access_lines
from cli.state import (
    REPO_ROOT,
    active_profiles,
    chown_to_server_user,
    ensure_env_file,
    get_deploy_engine,
    get_security_settings,
    get_server_user,
    infer_server_role,
    is_temp_domain,
    load_server_state,
    read_env,
    resolve_data_dir,
)
from cli.tailscale import check_tailscale_serve_doctor, format_active_serve_urls

__all__ = [
    "compose_down",
    "compose_up",
    "detect_public_ipv4",
    "fetch_github_keys",
    "generate_redacted_report",
    "prompt_domain_choice",
    "require_root",
    "run_cmd",
    "run_docker_hygiene",
    "run_doctor",
    "show_access_card",
]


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
    progress: str = "",
) -> subprocess.CompletedProcess:
    if progress:
        return ui.run_progress(progress, cmd, cwd=cwd, env=env, check=check)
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


def fetch_github_keys(gh_user: str) -> list[str]:
    req = urllib.request.Request(f"https://github.com/{gh_user}.keys", headers={"User-Agent": f"{APP_NAME}/{VERSION}"})
    with urllib.request.urlopen(req, timeout=10) as resp:
        raw = resp.read(1024 * 1024).decode("utf-8", errors="replace")
    return [line.strip() for line in raw.splitlines() if line.strip()]


def compose_up(repo_root: Path = REPO_ROOT, data_dir: Path | None = None, wait: bool = False) -> None:
    """Start Caddy service explicitly (never uses --remove-orphans)."""
    d_dir = data_dir or resolve_data_dir(repo_root)
    env_path = ensure_env_file(d_dir, template_root=repo_root)
    if get_deploy_engine(d_dir) != "caddy" and "caddy" not in active_profiles(env_path):
        return
    cmd = ["docker", "compose", "--env-file", str(env_path), "-f", str(repo_root / "compose.yml"), "--profile", "caddy", "up", "-d", "caddy"]
    if wait:
        cmd += ["--wait", "--wait-timeout", "120"]
    run_cmd(cmd, cwd=repo_root, capture=True, env=_data_env(d_dir))


def compose_down(repo_root: Path = REPO_ROOT, data_dir: Path | None = None) -> None:
    """Stop Caddy service cleanly without removing volumes or foreign containers."""
    if not shutil.which("docker"):
        return
    d_dir = data_dir or resolve_data_dir(repo_root)
    env_path = d_dir / ".env"
    cmd = ["docker", "compose"]
    if env_path.is_file():
        cmd += ["--env-file", str(env_path)]
    cmd += ["-f", str(repo_root / "compose.yml"), "--profile", "caddy", "stop", "caddy"]
    run_cmd(cmd, cwd=repo_root, check=False, capture=True, env=_data_env(d_dir))


def show_access_card(repo_root: Path = REPO_ROOT, data_dir: Path | None = None) -> None:
    d_dir = data_dir or resolve_data_dir(repo_root)
    st, role = load_server_state(d_dir), infer_server_role(d_dir)
    sec = get_security_settings(d_dir)
    user = get_server_user(d_dir) or "admin"
    engine = get_deploy_engine(d_dir)

    lines: list[str] = []
    ssh_port = int(sec.get("ssh_port") or 22)
    ssh_host = ""
    if sec.get("ssh_tailscale_only"):
        try:
            out = subprocess.check_output(["ip", "-4", "addr", "show", "dev", "tailscale0"], text=True, stderr=subprocess.DEVNULL, timeout=3)
            for part in out.split():
                if part.startswith("100.") and "/" in part:
                    ssh_host = part.split("/", 1)[0]
                    break
        except Exception:
            pass
    if not ssh_host:
        ssh_host = detect_public_ipv4() or "<VPS_IP>"
    ssh_cmd = f"ssh -p {ssh_port} {user}@{ssh_host}" if ssh_port != 22 else f"ssh {user}@{ssh_host}"
    lines.append(t("card_ssh_heading"))
    lines.append(f"  {ssh_cmd}")
    if sec.get("ssh_auth_mode") == "key":
        lines.append(f"  {t('card_ssh_key_hint')}")
    if os.geteuid() == 0 and not os.environ.get("SUDO_USER") and user != "root":
        lines.append(f"  {t('card_ssh_root_tip')}")

    eng_lines = engine_access_lines(repo_root, d_dir, user)
    if eng_lines:
        lines.append("")
        lines.extend(eng_lines)
    elif engine == "none" and (st.get("web_enabled") or role in ("web", "full")):
        proj_dir = str(st.get("projects_dir") or "Github")
        lines.append("")
        lines.append(t("card_docker_only", projects_dir=proj_dir))
    elif role == "security":
        lines.append("")
        lines.append(t("card_security_only"))

    ss_lines = skillshare_ui_access_lines(d_dir)
    if ss_lines:
        if lines:
            lines.append("")
        lines.extend(ss_lines)

    ts_lines = format_active_serve_urls(d_dir)
    if ts_lines:
        if lines:
            lines.append("")
        lines.append(t("card_ts_serve_heading"))
        lines.extend(ts_lines)

    ai_lines = agent_usage_lines(d_dir, user)
    if ai_lines:
        if lines:
            lines.append("")
        lines.append(t("card_ai_heading", user=user))
        lines.extend(ai_lines)

    connect_lines = agent_connect_lines(d_dir, user)
    if connect_lines:
        if lines:
            lines.append("")
        lines.append(t("ai_connect_heading"))
        lines.extend(connect_lines)

    if st.get("shell_style") == "nerd":
        if lines:
            lines.append("")
        lines.append(t("card_font_tip"))

    if lines:
        lines.append("")
    lines.append(t("card_manage_tip"))
    ui.note_box(t("card_title"), lines)


def run_doctor(repo_root: Path = REPO_ROOT, data_dir: Path | None = None) -> int:
    if os.geteuid() != 0:
        ui.err(t("need_root"))
        return 1
    d_dir = data_dir or resolve_data_dir(repo_root)
    st = load_server_state(d_dir)
    sec = get_security_settings(d_dir)
    engine = str(sec["deploy_engine"])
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

    if sec["firewall_mode"] == "external":
        ui.ok(t("doc_fw_external"))
    else:
        try:
            ufw_out = subprocess.run(["ufw", "status"], capture_output=True, text=True, timeout=10)
            ufw_ok = ufw_out.returncode == 0 and "Status: active" in ufw_out.stdout
        except OSError:
            ufw_ok = False
        ui.ok(t("doc_ufw_ok")) if ufw_ok else (ui.err(t("doc_ufw_fail")), (failures := failures + 1))
        check(t("doc_ufw_boot"), ["systemctl", "is-enabled", "--quiet", "ufw"])
        if shutil.which("iptables"):
            ipt = subprocess.run(["iptables", "-S", "DOCKER-USER"], capture_output=True, text=True, timeout=10)
            ui.ok(t("doc_docker_user_ok")) if (ipt.returncode == 0 and "-A DOCKER-USER -j DROP" in ipt.stdout.splitlines()) else (ui.err(t("doc_docker_user_fail")), (failures := failures + 1))

    if shutil.which("sshd"):
        try:
            sshd_res = subprocess.run(["sshd", "-T"], capture_output=True, text=True, timeout=8)
            if sshd_res.returncode == 0:
                ssh_lines = sshd_res.stdout.splitlines()
                ssh_set = set(ssh_lines)
                if "permitrootlogin no" in ssh_set:
                    ui.ok(t("doc_ssh_root_closed"))
                elif any(line.startswith("permitrootlogin ") for line in ssh_lines):
                    ui.warn(t("doc_ssh_root_open"))
                ssh_port = next(
                    (line.split()[1] for line in ssh_lines if line.startswith("port ") and len(line.split()) == 2),
                    "22",
                )
                if "passwordauthentication no" in ssh_set:
                    ui.ok(t("doc_ssh_key_only", port=ssh_port))
                elif "passwordauthentication yes" in ssh_set:
                    ui.ok(t("doc_ssh_pw_mode", port=ssh_port))
        except OSError:
            pass

    if Path("/etc/apt/apt.conf.d/20auto-upgrades").is_file():
        ui.ok(t("doc_updates_ok"))

    ips_ok = False
    try:
        if (
            subprocess.run(["systemctl", "is-active", "--quiet", "crowdsec"], capture_output=True, timeout=10).returncode == 0
            and subprocess.run(["systemctl", "is-active", "--quiet", "crowdsec-firewall-bouncer"], capture_output=True, timeout=10).returncode == 0
        ):
            ui.ok(t("doc_ips_crowdsec"))
            ips_ok = True
    except OSError:
        pass
    if not ips_ok:
        try:
            if shutil.which("fail2ban-client") and subprocess.run(["fail2ban-client", "status", "sshd"], capture_output=True, timeout=10).returncode == 0:
                ui.ok(t("doc_ips_fail2ban"))
                ips_ok = True
        except OSError:
            pass
    if not ips_ok:
        try:
            if subprocess.run(["systemctl", "is-active", "--quiet", "reaction"], capture_output=True, timeout=10).returncode == 0:
                ui.ok(t("doc_ips_reaction"))
                ips_ok = True
        except OSError:
            pass
    if not ips_ok:
        ui.err(t("doc_ips_fail"))
        failures += 1

    if st.get("shell"):
        check(t("doc_shell_zsh"), ["which", "zsh"])
        check(t("doc_shell_starship"), ["which", "starship"])
    if st.get("agents_enabled"):
        check(t("doc_ram_guard"), ["systemctl", "is-active", "--quiet", "earlyoom"])
        check(t("doc_node"), ["which", "node"])
        check(t("doc_gh"), ["which", "gh"])
    if st.get("web_enabled") or engine != "none":
        check(t("doc_docker"), ["docker", "info"])
    if engine == "caddy":
        check(t("doc_edge_net"), ["docker", "network", "inspect", "edge-proxy"])
    failures += run_engine_doctor(d_dir, check, http_check, run_fn=subprocess.run)
    failures += run_skillshare_and_agents_doctor(repo_root, d_dir, auto_heal_prompt=True)
    failures += check_tailscale_serve_doctor(d_dir)

    if Path("/var/run/reboot-required").is_file():
        ui.warn(t("reboot_needed"))

    if failures == 0:
        ui.ok(t("doc_summary_ok"))
    else:
        ui.err(t("doc_summary_fail", count=failures))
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
    env, st, sec = read_env(data_dir / ".env"), load_server_state(data_dir), get_security_settings(data_dir)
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
        f"deploy_engine: {sec['deploy_engine']}",
        f"firewall_mode: {sec['firewall_mode']}",
        f"open_mail_ports: {sec['open_mail_ports']}",
        f"shell_style: {st.get('shell_style', 'none')}",
        f"ai_tools_count: {len(st.get('ai_tools', []))}",
        f"tcp_congestion_control: {_safe_out(['sysctl', '-n', 'net.ipv4.tcp_congestion_control'])}",
        f"ufw: {'active' if 'Status: active' in _safe_out(['ufw', 'status'], '') else 'inactive'}",
        f"docker_user_chain: {'hardened' if '-A DOCKER-USER -j DROP' in _safe_out(['iptables', '-S', 'DOCKER-USER'], '').splitlines() else 'missing'}",
        f"domain_mode: {domain_kind}",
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
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    if str(lock_path.parent) == "/run/serverup":
        os.chmod(lock_path.parent, 0o700)
    with open(lock_path, "w") as lf:
        try:
            fcntl.flock(lf.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            return 0
        subprocess.run(["docker", "container", "prune", "-f", "--filter", "until=1h", "--filter", "label=com.docker.compose.project=serverup"], capture_output=True)
        subprocess.run(["docker", "image", "prune", "-f"], capture_output=True)
        if subprocess.run(["docker", "builder", "prune", "-f", "--reserved-space=1GB", f"--max-used-space={keep_cache}"], capture_output=True).returncode != 0:
            subprocess.run(["docker", "builder", "prune", "-f", f"--keep-storage={keep_cache}"], capture_output=True)
    return 0
