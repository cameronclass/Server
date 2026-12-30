"""Read-only brownfield pre-flight inspection and safe conflict resolution."""

from __future__ import annotations

import glob
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import subprocess
from typing import Sequence

from cli import ui
from cli.catalog import is_valid_extra_port_rule
from cli.i18n import get_lang, t
from cli.state import (
    REPO_ROOT,
    SERVER_CONF_PATH,
    detect_ram_mb,
    get_openship_home,
    is_server_configured,
    load_server_state,
    read_env,
)

SUPPORTED_OS = frozenset({"ubuntu:22.04", "ubuntu:24.04", "debian:12", "debian:13"})
HOST_PROXY_UNITS = ("nginx", "apache2", "caddy", "haproxy", "traefik")
COMPETING_FIREWALL_UNITS = ("firewalld", "nftables", "netfilter-persistent", "iptables-persistent")
IPS_UNITS = ("crowdsec", "fail2ban", "reaction", "sshguard")
_APP_PROCS = frozenset({"node", "python3", "go", "gunicorn", "uvicorn", "pm2"})


def _run_quiet(cmd: Sequence[str], timeout: int = 4) -> subprocess.CompletedProcess | None:
    if not cmd or not shutil.which(cmd[0]):
        return None
    try:
        return subprocess.run(list(cmd), capture_output=True, text=True, timeout=timeout, check=False)
    except Exception:
        return None


def _check_os_support(os_release: Path = Path("/etc/os-release")) -> tuple[bool, str]:
    if not os_release.is_file():
        return True, "unknown"
    kv = read_env(os_release)
    pair = f"{kv.get('ID', '').lower()}:{kv.get('VERSION_ID', '')}"
    return (pair in SUPPORTED_OS), pair


def _read_mem_avail_mb(meminfo: Path = Path("/proc/meminfo")) -> int:
    if not meminfo.is_file():
        return 0
    for line in meminfo.read_text(encoding="utf-8", errors="ignore").splitlines():
        if line.startswith("MemAvailable:"):
            parts = line.split()
            if len(parts) >= 2 and parts[1].isdigit():
                return int(parts[1]) // 1024
    return detect_ram_mb(meminfo)


def _disk_free_mb(root_path: str = "/") -> int:
    try:
        st = os.statvfs(root_path)
        return int((st.f_bavail * st.f_frsize) // (1024 * 1024))
    except OSError:
        return 0


def _root_fstype() -> str:
    res = _run_quiet(["stat", "-f", "-c", "%T", "/"])
    return res.stdout.strip().lower() if (res and res.returncode == 0) else "unknown"


def _detect_container_virt() -> str:
    res = _run_quiet(["systemd-detect-virt", "-c"])
    if res and res.returncode == 0:
        out = res.stdout.strip().lower()
        return "" if out in ("", "none") else out
    return ""


def _active_units(units: Sequence[str]) -> list[str]:
    if not Path("/run/systemd/system").is_dir() or not shutil.which("systemctl"):
        return []
    found: list[str] = []
    for unit in units:
        res = _run_quiet(["systemctl", "is-active", "--quiet", unit], timeout=3)
        if res and res.returncode == 0:
            found.append(unit)
    return found


def check_ports_free(ports: Sequence[int]) -> list[tuple[int, str]]:
    """Return list of (port, listener_info) for ports currently bound on host via `ss -H -lntup`."""
    wanted = {int(p) for p in ports}
    if not wanted:
        return []
    res = _run_quiet(["ss", "-H", "-lntup"], timeout=5)
    if not res or res.returncode != 0:
        return []
    busy: dict[int, str] = {}
    for line in res.stdout.splitlines():
        parts = line.split()
        if len(parts) < 5:
            continue
        local = parts[4]
        port_s = local.rsplit(":", 1)[-1]
        if not port_s.isdigit():
            continue
        port = int(port_s)
        if port in wanted and port not in busy:
            proc = " ".join(parts[6:]) if len(parts) > 6 else "process"
            m = re.search(r'"([^"]+)"', proc)
            busy[port] = m.group(1) if m else proc[:32]
    return sorted(busy.items())


def inspect_ssh_config(sshd_config: Path = Path("/etc/ssh/sshd_config")) -> dict[str, object]:
    """Scan sshd_config + Include files for Match, AllowUsers/Groups, and existing hardening."""
    info: dict[str, object] = {
        "hardened_by_serverup": False,
        "hardened_externally": False,
        "has_match_or_allow": False,
        "complex_directives": [],
        "ports": [],
    }
    try:
        if not sshd_config.is_file():
            return info
        text = sshd_config.read_text(encoding="utf-8", errors="ignore")
    except OSError:
        return info
    if "# BEGIN serverup hardening" in text or "# BEGIN server-template hardening" in text:
        info["hardened_by_serverup"] = True

    complex_hits: list[str] = []
    visited: set[str] = set()

    def _walk(path: Path, depth: int = 0) -> None:
        rp = str(path)
        try:
            if depth > 16 or rp in visited or not path.is_file():
                return
            visited.add(rp)
            lines_raw = path.read_text(encoding="utf-8", errors="ignore").splitlines()
        except OSError:
            return
        for raw in lines_raw:
            try:
                parts = shlex.split(raw, comments=True)
            except ValueError:
                continue
            if not parts:
                continue
            head = parts[0].split("=", 1)[0].lower()
            if head in ("match", "allowusers", "allowgroups", "denyusers", "authorizedkeysfile"):
                complex_hits.append(f"{head} ({path.name})")
            elif head == "include":
                for pat in parts[1:]:
                    full = pat if Path(pat).is_absolute() else f"/etc/ssh/{pat}"
                    for child in sorted(glob.glob(full)):
                        _walk(Path(child), depth + 1)

    _walk(sshd_config)
    info["complex_directives"] = list(dict.fromkeys(complex_hits))
    info["has_match_or_allow"] = bool(complex_hits)

    ports: list[int] = []
    res = _run_quiet(["sshd", "-T"], timeout=4)
    if res and res.returncode == 0:
        lines = set(res.stdout.splitlines())
        if "permitrootlogin no" in lines and "passwordauthentication no" in lines:
            info["hardened_externally"] = not bool(info["hardened_by_serverup"])
        for line in res.stdout.splitlines():
            p = line.split()
            if len(p) == 2 and p[0].lower() == "port" and p[1].isdigit():
                ports.append(int(p[1]))
    info["ports"] = sorted(set(ports)) or [22]
    return info


def discover_user_docker_ports() -> tuple[list[str], list[str], bool, int]:
    """Inspect Docker for non-serverup external published ports, PaaS engines, Swarm, and running count."""
    if not shutil.which("docker"):
        return [], [], False, 0
    ver = _run_quiet(["docker", "--version"])
    if not ver or ver.returncode != 0 or "podman" in (ver.stdout + ver.stderr).lower():
        return [], [], False, 0

    swarm_res = _run_quiet(["docker", "info", "--format", "{{.Swarm.LocalNodeState}}"])
    swarm_active = bool(swarm_res and swarm_res.returncode == 0 and swarm_res.stdout.strip().lower() == "active")

    ps_res = _run_quiet(["docker", "ps", "-aq"], timeout=6)
    ids = [x.strip() for x in (ps_res.stdout.splitlines() if (ps_res and ps_res.returncode == 0) else []) if x.strip()]
    if not ids:
        return [], [], swarm_active, 0

    insp = _run_quiet(["docker", "inspect", *ids[:80]], timeout=8)
    if not insp or insp.returncode != 0:
        return [], [], swarm_active, 0
    try:
        items = json.loads(insp.stdout)
    except json.JSONDecodeError:
        return [], [], swarm_active, 0

    extra_ports: list[str] = []
    engines: set[str] = set()
    running = 0
    for c in items:
        if not isinstance(c, dict):
            continue
        name = str(c.get("Name", "")).lstrip("/")
        state = c.get("State") or {}
        is_running = bool(state.get("Running"))
        if is_running:
            running += 1
        if name == "openship-edge" and is_running:
            engines.add("openship")
        elif name == "server-caddy" and is_running:
            engines.add("caddy")
        elif name.startswith("dokploy") and is_running:
            engines.add("dokploy")
        elif name.startswith("coolify") and is_running:
            engines.add("coolify")

        labels = (c.get("Config") or {}).get("Labels") or {}
        if labels.get("com.docker.compose.project") in ("serverup", "openship"):
            continue
        if name.startswith(("dokploy", "coolify", "openship-", "server-caddy")):
            continue

        bindings = (c.get("HostConfig") or {}).get("PortBindings") or {}
        for cport_proto, entries in bindings.items():
            if not entries or "/" not in cport_proto:
                continue
            proto = cport_proto.split("/", 1)[1].lower()
            if proto not in ("tcp", "udp"):
                continue
            for b in entries:
                hip = str((b or {}).get("HostIp", "")).strip()
                hport = str((b or {}).get("HostPort", "")).strip()
                if not hport.isdigit() or hip in ("127.0.0.1", "::1"):
                    continue
                rule = f"{hport}/{proto}" if hip in ("", "0.0.0.0", "::") else f"{hip}:{hport}/{proto}"
                if is_valid_extra_port_rule(rule) and rule not in extra_ports:
                    extra_ports.append(rule)
    return sorted(extra_ports), sorted(engines), swarm_active, running


def _detect_running_app_procs() -> list[str]:
    res = _run_quiet(["ps", "-eo", "uid=,comm="], timeout=4)
    if not res or res.returncode != 0:
        return []
    found: set[str] = set()
    for line in res.stdout.splitlines():
        parts = line.split()
        if len(parts) == 2 and parts[0].isdigit() and int(parts[0]) >= 1000 and parts[1] in _APP_PROCS:
            found.add(parts[1])
    return sorted(found)


def collect_preflight(repo_root: Path = REPO_ROOT, data_dir: Path | None = None) -> dict[str, object]:
    """Gather purely read-only brownfield host diagnostics (degrades safely in containers/CI)."""
    d_dir = data_dir or repo_root
    os_ok, os_id = _check_os_support()
    dpkg_res = _run_quiet(["dpkg", "--audit"])
    dpkg_dirty = bool(dpkg_res and dpkg_res.stdout.strip())
    docker_ver = _run_quiet(["docker", "--version"])
    podman = bool(docker_ver and "podman" in (docker_ver.stdout + docker_ver.stderr).lower())

    user_ports, engines, swarm, running = discover_user_docker_ports()
    try:
        if (get_openship_home() / "compose" / "docker-compose.yml").is_file() and "openship" not in engines:
            engines.append("openship")
    except OSError:
        pass
    try:
        if Path("/data/coolify/source/docker-compose.yml").is_file() and "coolify" not in engines:
            engines.append("coolify")
    except OSError:
        pass
    try:
        if Path("/etc/dokploy").is_dir() and "dokploy" not in engines:
            engines.append("dokploy")
    except OSError:
        pass

    legacy_env = (repo_root / ".env").is_file() or (Path("/opt/server/.env").is_file() if str(repo_root) == "/opt/serverup" else False)
    existing_serverup = is_server_configured(d_dir) or legacy_env or SERVER_CONF_PATH.is_file()

    return {
        "os_supported": os_ok,
        "os_id": os_id,
        "dpkg_dirty": dpkg_dirty,
        "podman_detected": podman,
        "container_virt": _detect_container_virt(),
        "root_fstype": _root_fstype(),
        "disk_free_mb": _disk_free_mb("/"),
        "mem_total_mb": detect_ram_mb(),
        "mem_avail_mb": _read_mem_avail_mb(),
        "existing_serverup": existing_serverup,
        "existing_state": load_server_state(d_dir),
        "legacy_env_in_repo": (repo_root / ".env").is_file(),
        "busy_web_ports": check_ports_free([80, 443, 3000, 8000]),
        "host_proxies": _active_units(HOST_PROXY_UNITS),
        "detected_engines": sorted(set(engines)),
        "user_docker_ports": user_ports,
        "docker_swarm_active": swarm,
        "running_containers_count": running,
        "competing_firewalls": _active_units(COMPETING_FIREWALL_UNITS),
        "active_ips": _active_units(IPS_UNITS),
        "ssh": inspect_ssh_config(),
        "running_app_procs": _detect_running_app_procs(),
    }


def evaluate_hard_blocks(pf: dict[str, object]) -> list[str]:
    """Return fatal pre-flight blockers that MUST halt setup before any host mutation."""
    ru = get_lang() == "ru"
    blocks: list[str] = []
    if not pf.get("os_supported", True):
        os_id = pf.get("os_id", "unknown")
        blocks.append(
            f"ОС не поддерживается ({os_id}). Нужна Ubuntu 22.04/24.04 или Debian 12/13."
            if ru else f"Unsupported OS ({os_id}). Supported hosts: Ubuntu 22.04/24.04 or Debian 12/13."
        )
    if pf.get("dpkg_dirty"):
        blocks.append(
            "Пакетный менеджер dpkg в незавершённом состоянии. Сначала выполните: sudo dpkg --configure -a"
            if ru else "dpkg has interrupted packages. Run `sudo dpkg --configure -a` first."
        )
    if pf.get("podman_detected"):
        blocks.append(
            "Обнаружен Podman вместо Docker Engine (несовместим с Docker-стеком serverup)."
            if ru else "Podman shim detected instead of Docker CE (incompatible with serverup Docker stack)."
        )
    return blocks


def format_preflight_warnings(pf: dict[str, object], lang: str = "en") -> list[str]:
    """Return concise human-readable findings for any existing services/conflicts detected."""
    ru = lang == "ru"
    lines: list[str] = []
    if pf.get("host_proxies"):
        p_str = ", ".join(str(x) for x in pf["host_proxies"])
        lines.append(f"◆ Найдены веб-серверы на хосте: {p_str}" if ru else f"◆ Existing host web servers: {p_str}")
    busy_web = [(p, proc) for p, proc in (pf.get("busy_web_ports") or []) if p in (80, 443)]
    if busy_web and not pf.get("host_proxies"):
        b_str = ", ".join(f":{p} ({proc})" for p, proc in busy_web)
        lines.append(f"◆ Порты 80/443 уже заняты: {b_str}" if ru else f"◆ Ports 80/443 already busy: {b_str}")
    if pf.get("detected_engines"):
        e_str = ", ".join(str(x) for x in pf["detected_engines"])
        lines.append(f"◆ Найдены движки деплоя: {e_str}" if ru else f"◆ Existing deploy engines: {e_str}")
    if pf.get("user_docker_ports"):
        u_str = ", ".join(str(x) for x in pf["user_docker_ports"])
        lines.append(f"◆ Внешние порты ваших Docker-контейнеров: {u_str}" if ru else f"◆ Existing user Docker ports: {u_str}")
    if pf.get("competing_firewalls"):
        f_str = ", ".join(str(x) for x in pf["competing_firewalls"])
        lines.append(f"◆ Активный сторонний фаервол: {f_str}" if ru else f"◆ Active competing firewall: {f_str}")
    ssh = pf.get("ssh") or {}
    if isinstance(ssh, dict) and ssh.get("has_match_or_allow"):
        d_str = ", ".join(str(x) for x in (ssh.get("complex_directives") or [])[:3])
        lines.append(f"◆ Нестандартный конфиг SSH ({d_str}) — лучше оставить без изменений." if ru else f"◆ Custom SSH policy ({d_str}) — safest to keep untouched.")
    if pf.get("container_virt"):
        lines.append(f"◆ Контейнерный VPS ({pf['container_virt']}): swap/zram будут пропущены безопасно." if ru else f"◆ Container VPS ({pf['container_virt']}): swap/zram will be skipped safely.")
    mem_avail = int(pf.get("mem_avail_mb") or 0)
    if 0 < mem_avail < 1500:
        lines.append(f"▲ Свободно мало памяти: {mem_avail} МБ (для сайтов лучше Caddy или Чистый Docker)." if ru else f"▲ Low available RAM: {mem_avail} MB (prefer Caddy or Clean Docker for websites).")
    disk_mb = int(pf.get("disk_free_mb") or 0)
    if 0 < disk_mb < 5120:
        lines.append(f"▲ Свободно мало места на диске: {disk_mb / 1024:.1f} ГБ." if ru else f"▲ Low free disk space: {disk_mb / 1024:.1f} GB.")
    return lines


def resolve_preflight_interactive(pf: dict[str, object]) -> dict[str, object]:
    """Prompt simple human choices ONLY for real conflicts detected on this host."""
    decisions: dict[str, object] = {
        "firewall_mode": "ufw",
        "docker_user_extra_ports": [],
        "stop_host_proxies": [],
        "prefer_no_web_engine": False,
        "keep_ssh_config": False,
        "keep_existing_web_ports": True,
        "earlyoom_avoid_extra": "",
        "abort": False,
    }
    warnings = format_preflight_warnings(pf, get_lang())
    if not warnings:
        return decisions

    ui.note_box(t("pf_title"), warnings)

    if pf.get("competing_firewalls"):
        fw_str = ", ".join(str(x) for x in pf["competing_firewalls"])
        pick = ui.select(t("pf_fw_prompt", fw=fw_str), [
            ("external", t("pf_fw_keep"), t("pf_fw_keep_hint")),
            ("ufw", t("pf_fw_ufw"), t("pf_fw_ufw_hint")),
            ("abort", t("pf_abort"), ""),
        ], default=0) or "external"
        if pick == "abort":
            decisions["abort"] = True
            return decisions
        decisions["firewall_mode"] = pick

    if pf.get("user_docker_ports") and decisions["firewall_mode"] == "ufw":
        ports_list = list(pf["user_docker_ports"])
        if ui.confirm(t("pf_docker_ports_ask", ports=", ".join(ports_list)), default=True):
            decisions["docker_user_extra_ports"] = ports_list

    if pf.get("host_proxies"):
        proxies = list(pf["host_proxies"])
        pick_p = ui.select(t("pf_proxy_prompt", proxies=", ".join(proxies)), [
            ("keep", t("pf_proxy_keep"), t("pf_proxy_keep_hint")),
            ("stop", t("pf_proxy_stop"), t("pf_proxy_stop_hint")),
        ], default=0) or "keep"
        if pick_p == "stop":
            decisions["stop_host_proxies"] = proxies
        else:
            decisions["prefer_no_web_engine"] = True
    else:
        busy_web = [(p, proc) for p, proc in (pf.get("busy_web_ports") or []) if p in (80, 443)]
        if busy_web:
            b_str = ", ".join(f":{p} ({proc})" for p, proc in busy_web)
            pick_b = ui.select(t("pf_busy_ports_prompt", ports=b_str), [
                ("none", t("pf_busy_keep"), t("pf_busy_keep_hint")),
                ("continue", t("pf_busy_continue"), ""),
                ("abort", t("pf_abort"), ""),
            ], default=0) or "none"
            if pick_b == "abort":
                decisions["abort"] = True
                return decisions
            if pick_b == "none":
                decisions["prefer_no_web_engine"] = True

    ssh = pf.get("ssh") or {}
    if isinstance(ssh, dict) and (ssh.get("has_match_or_allow") or ssh.get("hardened_externally")):
        decisions["keep_ssh_config"] = ui.confirm(t("pf_ssh_keep_ask"), default=True)

    if pf.get("running_app_procs"):
        procs = list(pf["running_app_procs"])
        if ui.confirm(t("pf_apps_avoid_ask", procs=", ".join(procs)), default=True):
            decisions["earlyoom_avoid_extra"] = ",".join(procs)

    return decisions
