"""Deploy engine orchestrator: openship, caddy, dokploy, coolify, none + rollback & doctor."""

from __future__ import annotations

import datetime as dt
import ipaddress
import os
from pathlib import Path
import re
import subprocess

from cli import ui
from cli.catalog import DEPLOY_ENGINES, ENGINE_SPECS, get_engine
from cli.i18n import get_lang, t
from cli.preflight import check_ports_free, discover_user_docker_ports
from cli.state import (
    REPO_ROOT,
    active_profiles,
    atomic_write_text,
    compute_effective_role,
    detect_ram_mb,
    ensure_env_file,
    ensure_secrets,
    ensure_tinyauth_password,
    get_deploy_engine,
    get_security_settings,
    get_server_user,
    load_server_state,
    normalize_profiles,
    read_env,
    save_server_state,
    set_env_vars,
)
from cli.tailscale import teardown_serve_for_ids


def _run(cmd: list[str], *, cwd: Path | None = None, check: bool = True, env: dict[str, str] | None = None) -> subprocess.CompletedProcess:
    res = subprocess.run(cmd, cwd=str(cwd) if cwd else None, capture_output=True, text=True, check=False, env=env)
    if check and res.returncode != 0:
        detail = (res.stderr or "").strip() or (res.stdout or "").strip() or f"Exit code {res.returncode}"
        raise RuntimeError(detail)
    return res


def _data_env(data_dir: Path, user: str = "") -> dict[str, str]:
    env = dict(os.environ, SERVERUP_DATA_DIR=str(data_dir), SERVER_ENV_FILE=str(data_dir / ".env"))
    u = user or get_server_user(data_dir)
    if u:
        env["SERVERUP_USER"] = u
    return env


def _compose_cmd(repo_root: Path, data_dir: Path, extra: list[str], *, check: bool = True) -> subprocess.CompletedProcess:
    env_path = ensure_env_file(data_dir, template_root=repo_root)
    cmd = ["docker", "compose", "--env-file", str(env_path), "-f", str(repo_root / "compose.yml"), *extra]
    return _run(cmd, cwd=repo_root, check=check, env=_data_env(data_dir))


def shift_coolify_colliding_ports(repo_root: Path, data_dir: Path, user: str = "") -> list[str]:
    """Shift default CUP_PORT (8000->8004) and WHODB_PORT (8080->8084) before Coolify binds them."""
    env_path = ensure_env_file(data_dir, template_root=repo_root, user=user)
    env = read_env(env_path)
    updates: dict[str, str] = {}
    changes: list[str] = []
    if env.get("CUP_PORT", "8000") in ("", "8000"):
        updates["CUP_PORT"] = "8004"
        changes.append("CUP_PORT: 8000 -> 8004")
    if env.get("WHODB_PORT", "8080") in ("", "8080"):
        updates["WHODB_PORT"] = "8084"
        changes.append("WHODB_PORT: 8080 -> 8084")
    if updates:
        set_env_vars(env_path, updates, user=user)
        profs = set(active_profiles(env_path))
        if profs & {"cup", "monitoring", "whodb"}:
            _compose_cmd(repo_root, data_dir, ["up", "-d", "--remove-orphans"], check=False)
    return changes


def _strict_ipv4(raw: str) -> str:
    try:
        ip = ipaddress.IPv4Address(raw.strip())
        return str(ip) if (str(ip) == raw.strip() and not ip.is_loopback and not ip.is_unspecified) else ""
    except ValueError:
        return ""


def _detect_ssh_client_ipv4() -> str:
    parts = os.environ.get("SSH_CONNECTION", "").split()
    if parts:
        ip = _strict_ipv4(parts[0])
        if ip:
            return ip
    # Fallback when sudo strips SSH_CONNECTION
    try:
        res = subprocess.run(["who", "-m", "--ips"], capture_output=True, text=True, timeout=3, check=False)
        if res.returncode == 0 and res.stdout.strip():
            for tok in re.findall(r"[0-9]+\.[0-9]+\.[0-9]+\.[0-9]+", res.stdout):
                ip = _strict_ipv4(tok)
                if ip:
                    return ip
    except Exception:
        pass
    return ""


def enable_temp_panel_window(
    repo_root: Path,
    data_dir: Path,
    user: str = "",
    minutes: int = 20,
    *,
    src_ip: str = "",
    systemd_dir: Path = Path("/etc/systemd/system"),
) -> str:
    """Open a bounded 20-minute auto-expiring firewall window backed by a persistent systemd timer."""
    until_dt = dt.datetime.now(dt.timezone.utc) + dt.timedelta(minutes=max(1, int(minutes)))
    until_str = until_dt.strftime("%Y-%m-%dT%H:%M:%SZ")
    on_calendar = until_dt.strftime("%Y-%m-%d %H:%M:%S UTC")
    resolved_ip = _strict_ipv4(src_ip) if src_ip else _detect_ssh_client_ipv4()

    target_user = user or get_server_user(data_dir)
    st = load_server_state(data_dir)
    st["panel_expose_until_utc"] = until_str
    st["panel_expose_src_ip"] = resolved_ip
    save_server_state(data_dir, st, user=target_user)

    svc_path = systemd_dir / "serverup-panel-close.service"
    tmr_path = systemd_dir / "serverup-panel-close.timer"
    run_env = _data_env(data_dir, target_user)
    try:
        svc_body = (
            "[Unit]\nDescription=Revoke temporary serverup PaaS bootstrap window\n\n"
            "[Service]\nType=oneshot\n"
            f"Environment=SERVERUP_DATA_DIR={data_dir}\n"
            f"Environment=SERVER_ENV_FILE={data_dir / '.env'}\n"
            f"ExecStart=/usr/bin/env bash {repo_root / 'system/harden.sh'}\n"
        )
        tmr_body = (
            "[Unit]\nDescription=Auto-close temporary serverup PaaS bootstrap window\n\n"
            "[Timer]\n"
            f"OnCalendar={on_calendar}\n"
            "Persistent=true\n"
            "AccuracySec=10s\n\n"
            "[Install]\nWantedBy=timers.target\n"
        )
        atomic_write_text(svc_path, svc_body, mode=0o644, chown_owner=False)
        atomic_write_text(tmr_path, tmr_body, mode=0o644, chown_owner=False)
        _run(["systemctl", "daemon-reload"])
        _run(["systemctl", "enable", "--now", "serverup-panel-close.timer"])
        _run(["bash", str(repo_root / "system/harden.sh")], cwd=repo_root, env=run_env)
    except Exception:
        st_rb = load_server_state(data_dir)
        st_rb["panel_expose_until_utc"] = ""
        st_rb["panel_expose_src_ip"] = ""
        save_server_state(data_dir, st_rb, user=target_user)
        _run(["systemctl", "disable", "--now", "serverup-panel-close.timer"], check=False)
        svc_path.unlink(missing_ok=True)
        tmr_path.unlink(missing_ok=True)
        _run(["systemctl", "daemon-reload"], check=False)
        _run(["bash", str(repo_root / "system/harden.sh")], cwd=repo_root, check=False, env=run_env)
        raise
    return until_str


def revoke_temp_panel_window(repo_root: Path, data_dir: Path, user: str = "") -> None:
    st = load_server_state(data_dir)
    st["panel_expose_until_utc"] = ""
    st["panel_expose_src_ip"] = ""
    save_server_state(data_dir, st, user=user or get_server_user(data_dir))
    _run(["bash", str(repo_root / "system/harden.sh")], cwd=repo_root, env=_data_env(data_dir, user))


def stop_engine_runtime(repo_root: Path, data_dir: Path, engine: str) -> None:
    """Stop the active deploy engine without deleting any Docker volumes or data directories."""
    if engine in ("openship", "caddy"):
        _compose_cmd(repo_root, data_dir, ["--profile", engine, "stop"], check=False)
    elif engine == "dokploy":
        _run(["bash", str(repo_root / "system/engines.sh"), "dokploy-stop"], cwd=repo_root)
    elif engine == "coolify":
        _run(["bash", str(repo_root / "system/engines.sh"), "coolify-stop"], cwd=repo_root)


def start_engine_runtime(repo_root: Path, data_dir: Path, engine: str, user: str = "") -> None:
    """Start target deploy engine and sync routes/SSH keys."""
    run_env = _data_env(data_dir, user)
    env_path = ensure_env_file(data_dir, template_root=repo_root, user=user)
    profs = active_profiles(env_path)

    if engine in ("openship", "caddy"):
        if profs:
            _compose_cmd(repo_root, data_dir, ["up", "-d", "--build", "--remove-orphans", "--wait", "--wait-timeout", "300"])
        _run(["bash", str(repo_root / "system/routes.sh")], cwd=repo_root, check=False, env=run_env)
    elif engine == "dokploy":
        if profs:
            _compose_cmd(repo_root, data_dir, ["up", "-d", "--remove-orphans"], check=False)
        else:
            _compose_cmd(repo_root, data_dir, ["down"], check=False)
        _run(["bash", str(repo_root / "system/engines.sh"), "dokploy-start"], cwd=repo_root, env=run_env)
    elif engine == "coolify":
        if profs:
            _compose_cmd(repo_root, data_dir, ["up", "-d", "--remove-orphans"], check=False)
        else:
            _compose_cmd(repo_root, data_dir, ["down"], check=False)
        ssh_port = str(get_security_settings(data_dir)["ssh_port"] or 22)
        _run(["bash", str(repo_root / "system/engines.sh"), "coolify-start"], cwd=repo_root, env=run_env)
        _run(["bash", str(repo_root / "system/engines.sh"), "coolify-ssh-sync", ssh_port], cwd=repo_root, env=run_env)
        _run(["bash", str(repo_root / "system/harden.sh")], cwd=repo_root, env=run_env)
    else:
        if profs:
            _compose_cmd(repo_root, data_dir, ["up", "-d", "--remove-orphans"], check=False)
        else:
            _compose_cmd(repo_root, data_dir, ["down"], check=False)
        _run(["bash", str(repo_root / "system/routes.sh")], cwd=repo_root, check=False, env=run_env)


def _required_ports_for_engine(engine: str) -> list[int]:
    if engine in ("openship", "caddy"):
        return [80, 443]
    if engine == "dokploy":
        return [80, 443, 3000]
    if engine == "coolify":
        return [80, 443, 8000, 6001, 6002]
    return []


def switch_engine(
    repo_root: Path,
    data_dir: Path,
    new_engine: str,
    user: str = "",
    *,
    interactive: bool = True,
) -> None:
    """Zero-data-loss deploy engine switch with port verification and automatic rollback on failure."""
    if new_engine not in DEPLOY_ENGINES:
        raise ValueError(f"Unsupported deploy engine: {new_engine}")
    old_engine = get_deploy_engine(data_dir)
    target_user = user or get_server_user(data_dir)
    if new_engine == old_engine:
        return

    spec = get_engine(new_engine)
    ram_mb = detect_ram_mb()
    if interactive and spec and ram_mb > 0 and ram_mb < spec.min_ram_mb:
        ui.warn(t("eng_low_ram", engine=new_engine, ram=ram_mb, min_ram=spec.min_ram_mb))
        if not ui.confirm(t("eng_low_ram_continue", engine=new_engine), default=False):
            return

    if new_engine == "dokploy" and not Path("/etc/dokploy").is_dir():
        _, _, swarm_active, _ = discover_user_docker_ports()
        if swarm_active:
            raise RuntimeError(t("eng_swarm_conflict"))

    state_path = data_dir / "state.json"
    env_path = ensure_env_file(data_dir, template_root=repo_root, user=target_user)
    old_state_raw = state_path.read_text(encoding="utf-8") if state_path.is_file() else None
    old_env_raw = env_path.read_text(encoding="utf-8") if env_path.is_file() else None
    shifted_ports: list[str] = []

    if new_engine == "coolify":
        shifted_ports = shift_coolify_colliding_ports(repo_root, data_dir, user=target_user)
        for line in shifted_ports:
            ui.dim(f"Port shifted for Coolify: {line}")

    if old_engine != new_engine:
        stop_engine_runtime(repo_root, data_dir, old_engine)

    try:
        busy = check_ports_free(_required_ports_for_engine(new_engine))
        if busy:
            desc = ", ".join(f":{p} ({proc})" for p, proc in busy)
            raise RuntimeError(t("eng_ports_busy", ports=desc))

        old_profs = active_profiles(env_path)
        new_profs = normalize_profiles(old_profs, deploy_engine=new_engine)
        if new_engine in ("dokploy", "coolify", "none"):
            new_profs = [p for p in new_profs if p not in ("sso", "passkeys")]

        st = load_server_state(data_dir)
        st["deploy_engine"] = new_engine
        st["web_enabled"] = (new_engine != "none") or bool(new_profs)
        st["panel_expose_until_utc"] = ""
        st["panel_expose_src_ip"] = ""
        st["role"] = compute_effective_role(has_web=bool(st["web_enabled"]), has_agents=bool(st.get("agents_enabled")))
        save_server_state(data_dir, st, user=target_user)

        set_env_vars(env_path, {
            "DEPLOY_ENGINE": new_engine,
            "COMPOSE_PROFILES": ",".join(new_profs),
        }, user=target_user)
        ensure_secrets(env_path, user=target_user)
        if "sso" in new_profs:
            ensure_tinyauth_password(data_dir, template_root=repo_root, user=target_user)

        run_env = _data_env(data_dir, target_user)
        _run(["bash", str(repo_root / "system/docker.sh")], cwd=repo_root, env=run_env)
        _run(["bash", str(repo_root / "system/harden.sh")], cwd=repo_root, env=run_env)
        start_engine_runtime(repo_root, data_dir, new_engine, user=target_user)
    except Exception:
        # Roll back state, env, firewall, shifted ports, and restart previous engine cleanly
        if old_state_raw is not None:
            atomic_write_text(state_path, old_state_raw, mode=0o600, user=target_user)
        else:
            state_path.unlink(missing_ok=True)
        if old_env_raw is not None:
            atomic_write_text(env_path, old_env_raw, mode=0o600, user=target_user)
        if shifted_ports:
            _compose_cmd(repo_root, data_dir, ["up", "-d", "--remove-orphans"], check=False)
        _run(["bash", str(repo_root / "system/harden.sh")], cwd=repo_root, check=False, env=_data_env(data_dir, target_user))
        if old_engine != new_engine:
            try:
                start_engine_runtime(repo_root, data_dir, old_engine, user=target_user)
            except Exception:
                pass
        raise

    if old_engine != new_engine and old_engine != "none":
        teardown_serve_for_ids(data_dir, [old_engine], user=target_user)


def engine_access_lines(repo_root: Path, data_dir: Path, user: str) -> list[str]:
    """Render engine-specific Access Card lines (public URLs or safe SSH tunnel commands)."""
    engine = get_deploy_engine(data_dir)
    env = read_env(data_dir / ".env")
    domain = env.get("SERVER_DOMAIN", "")
    sec = get_security_settings(data_dir)
    ssh_port = int(sec["ssh_port"] or 22)
    port_flag = f"-p {ssh_port} " if ssh_port != 22 else ""
    lines: list[str] = []

    if engine in ("openship", "caddy") and domain and domain != "example.com":
        res = _run(["bash", str(repo_root / "system/routes.sh"), "--print-urls"], cwd=repo_root, check=False, env=_data_env(data_dir, user))
        urls = [l.strip() for l in res.stdout.splitlines() if l.strip()]
        if urls:
            lines.append(t("card_web_heading"))
            lines.extend(f"  {u}" for u in urls)
        if engine == "caddy":
            lines.append(t("card_caddy_sites", path=str(data_dir / "caddy/sites")))
    elif engine == "caddy":
        lines.append(t("card_caddy_sites", path=str(data_dir / "caddy/sites")))
    elif engine == "dokploy":
        lines.append(t("card_paas_heading", engine="Dokploy"))
        lines.append(f"  ssh {port_flag}-L 3000:127.0.0.1:3000 {user}@<VPS_IP>  ->  http://127.0.0.1:3000")
        if sec["panel_expose_active"]:
            lines.append(t("card_panel_window", until=sec["panel_expose_until_utc"], port=3000))
    elif engine == "coolify":
        lines.append(t("card_paas_heading", engine="Coolify"))
        lines.append(f"  ssh {port_flag}-L 8000:127.0.0.1:8000 {user}@<VPS_IP>  ->  http://127.0.0.1:8000")
        if sec["panel_expose_active"]:
            lines.append(t("card_panel_window", until=sec["panel_expose_until_utc"], port=8000))
    return lines


def run_engine_doctor(data_dir: Path, check_fn, http_check_fn, *, run_fn=subprocess.run) -> int:
    """Run health checks tailored to the active deploy engine; returns only direct failures."""
    engine = get_deploy_engine(data_dir)
    env = read_env(data_dir / ".env")
    extra_failures = 0

    def _container_running(label: str, name: str) -> None:
        nonlocal extra_failures
        try:
            r = run_fn(["docker", "inspect", "-f", "{{.State.Running}}", name], capture_output=True, text=True, timeout=10)
            if r.returncode == 0 and r.stdout.strip().lower() == "true":
                ui.ok(label)
                return
        except Exception:
            pass
        ui.err(label)
        extra_failures += 1

    if engine == "openship":
        http_check_fn("Openship API", f"http://127.0.0.1:{env.get('OPENSHIP_API_PORT', '4000')}/api/health")
        http_check_fn("Openship Dashboard", f"http://127.0.0.1:{env.get('OPENSHIP_DASHBOARD_PORT', '3001')}/login", ("200", "301", "302", "307", "308"))
        check_fn("Openship OpenResty config", ["docker", "exec", "openship-edge", "openresty", "-t"])
    elif engine == "caddy":
        _container_running("Caddy container running", "server-caddy")
        check_fn("Caddy config valid", ["docker", "exec", "server-caddy", "caddy", "validate", "--config", "/etc/caddy/serverup/Caddyfile"])
    elif engine == "dokploy":
        http_check_fn("Dokploy panel", "http://127.0.0.1:3000/", ("200", "301", "302", "307", "308"))
        _container_running("Dokploy Traefik running", "dokploy-traefik")
    elif engine == "coolify":
        http_check_fn("Coolify panel", "http://127.0.0.1:8000/api/health", ("200", "301", "302", "401"))
        _container_running("Coolify Proxy running", "coolify-proxy")
    return extra_failures


def action_switch_engine_menu(repo_root: Path = REPO_ROOT, data_dir: Path | None = None) -> None:
    """Interactive menu to switch deploy engines or manage the 20-minute PaaS setup window."""
    if os.geteuid() != 0:
        ui.err(t("need_root"))
        return
    d_dir = data_dir or repo_root
    user = get_server_user(d_dir)
    current = get_deploy_engine(d_dir)
    sec = get_security_settings(d_dir)
    lang = get_lang()

    ui.info(t("eng_current", engine=current))
    opts: list[tuple[str, str, str]] = []
    for spec in ENGINE_SPECS:
        title = spec.title_ru if lang == "ru" else spec.title_en
        hint = spec.hint_ru if lang == "ru" else spec.hint_en
        mark = " [active]" if spec.id == current else ""
        opts.append((f"eng:{spec.id}", f"{title}{mark}", hint))

    if current in ("dokploy", "coolify"):
        if sec["panel_expose_active"]:
            opts.append(("panel:close", t("eng_panel_close"), t("card_panel_window", until=sec["panel_expose_until_utc"], port=3000 if current == "dokploy" else 8000)))
        else:
            opts.append(("panel:open", t("eng_panel_open"), t("eng_panel_open_hint")))
    opts.append(("back", t("back"), ""))

    choice = ui.select(t("eng_menu_title"), opts, allow_cancel=True)
    if choice in (None, "back"):
        return
    if choice == "panel:open":
        client_ip = _detect_ssh_client_ipv4()
        if not client_ip:
            if not ui.confirm(t("eng_panel_any_ip_confirm"), default=False):
                return
        with ui.Spinner(t("eng_panel_opening")):
            until = enable_temp_panel_window(repo_root, d_dir, user=user, minutes=20, src_ip=client_ip)
        ui.ok(t("eng_panel_opened", until=until))
        return
    if choice == "panel:close":
        with ui.Spinner(t("eng_panel_closing")):
            revoke_temp_panel_window(repo_root, d_dir, user=user)
        ui.ok(t("eng_panel_closed"))
        return
    if choice.startswith("eng:"):
        target = choice.split(":", 1)[1]
        if target == current:
            ui.info(t("eng_already", engine=current))
            return
        spec = get_engine(target)
        ram_mb = detect_ram_mb()
        if spec and ram_mb > 0 and ram_mb < spec.min_ram_mb:
            ui.warn(t("eng_low_ram", engine=target, ram=ram_mb, min_ram=spec.min_ram_mb))
            if not ui.confirm(t("eng_low_ram_continue", engine=target), default=False):
                return
        if not ui.confirm(t("eng_switch_confirm", old=current, new=target), default=True):
            return
        with ui.Spinner(t("eng_switching", old=current, new=target)):
            switch_engine(repo_root, d_dir, target, user=user, interactive=False)
        ui.ok(t("eng_switched", engine=target))
