"""Deploy engine orchestrator: Openship (official), Dokploy, Coolify, Caddy, none + rollback & doctor."""

from __future__ import annotations

import datetime as dt
import ipaddress
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import urllib.request

from cli import APP_NAME, VERSION, ui
from cli.catalog import (
    DEPLOY_ENGINES,
    ENGINE_SPECS,
    get_engine,
    ip_to_sslip,
    is_opsh_cloud_domain,
    is_valid_domain,
    is_valid_email,
    normalize_domain,
)
from cli.i18n import get_lang, t
from cli.preflight import check_ports_free, discover_user_docker_ports
from cli.state import (
    REPO_ROOT,
    atomic_write_text,
    clear_openship_credentials,
    compute_effective_role,
    detect_ram_mb,
    ensure_env_file,
    generate_readable_password,
    get_deploy_engine,
    get_openship_home,
    get_openship_ports,
    get_security_settings,
    get_server_user,
    load_server_state,
    read_env,
    read_openship_credentials,
    save_openship_credentials,
    save_server_state,
    set_env_vars,
)
from cli.tailscale import teardown_serve_for_ids


def _run(
    cmd: list[str],
    *,
    cwd: Path | None = None,
    check: bool = True,
    env: dict[str, str] | None = None,
    progress: str = "",
) -> subprocess.CompletedProcess:
    if progress:
        return ui.run_progress(progress, cmd, cwd=cwd, env=env, check=check)
    res = subprocess.run(cmd, cwd=str(cwd) if cwd else None, stdin=subprocess.DEVNULL, capture_output=True, text=True, check=False, env=env)
    if check and res.returncode != 0:
        detail = (res.stderr or "").strip() or (res.stdout or "").strip() or f"Exit code {res.returncode}"
        raise RuntimeError(detail)
    return res


def _engine_display_name(engine_id: str, lang: str = "en") -> str:
    if engine_id == "none":
        return "не установлена" if lang == "ru" else "not installed"
    return {"openship": "Openship", "dokploy": "Dokploy", "coolify": "Coolify", "caddy": "Caddy"}.get(engine_id, engine_id)


def _data_env(data_dir: Path, user: str = "") -> dict[str, str]:
    env = dict(os.environ, SERVERUP_DATA_DIR=str(data_dir), SERVER_ENV_FILE=str(data_dir / ".env"))
    u = user or get_server_user(data_dir)
    if u:
        env["SERVERUP_USER"] = u
    return env


def _openship_env(data_dir: Path, user: str = "") -> dict[str, str]:
    env = _data_env(data_dir, user)
    env["HOME"] = "/root"
    env["OPENSHIP_HOME"] = str(get_openship_home())
    return env


def _find_openship_bin() -> str | None:
    ohome = get_openship_home()
    for candidate in (ohome / "bin" / "openship", Path("/usr/local/bin/openship")):
        try:
            if candidate.is_file() and os.access(candidate, os.X_OK):
                return str(candidate)
        except OSError:
            continue
    return shutil.which("openship")


def _compose_cmd(repo_root: Path, data_dir: Path, extra: list[str], *, check: bool = True) -> subprocess.CompletedProcess:
    env_path = ensure_env_file(data_dir, template_root=repo_root)
    cmd = ["docker", "compose", "--env-file", str(env_path), "-f", str(repo_root / "compose.yml"), *extra]
    return _run(cmd, cwd=repo_root, check=check, env=_data_env(data_dir))


def detect_public_ipv4() -> str:
    # Prefer a globally routable IPv4 directly on the host (instant & immune to outbound HTTP proxies)
    try:
        out = subprocess.check_output(["ip", "-4", "route", "get", "1.1.1.1"], text=True, timeout=3, stderr=subprocess.DEVNULL)
        m = re.search(r"src\s+((?:[0-9]{1,3}\.){3}[0-9]{1,3})", out)
        if m:
            addr = ipaddress.IPv4Address(m.group(1))
            if addr.is_global:
                return str(addr)
    except Exception:
        pass
    # NAT VPS (AWS / Alibaba / Oracle): local interface is RFC1918, so query external echo service
    for url in ("https://api.ipify.org", "https://ifconfig.me/ip"):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": f"{APP_NAME}/{VERSION}"})
            with urllib.request.urlopen(req, timeout=4) as resp:
                ip = resp.read().decode("ascii", errors="ignore").strip()
                if re.fullmatch(r"(?:[0-9]{1,3}\.){3}[0-9]{1,3}", ip):
                    return ip
        except Exception:
            continue
    return ""


def _validate_selfhosted_domain(raw: str) -> str | None:
    norm = normalize_domain(raw)
    if is_opsh_cloud_domain(norm):
        return t("dom_opsh_cloud_err")
    if not is_valid_domain(norm):
        return t("dom_err")
    return None


LOCAL_DOMAIN_SENTINEL = "__local__"


def prompt_domain_choice(current_domain: str = "", *, allow_local: bool = True) -> str:
    pub_ip = detect_public_ipv4()
    temp_dom = ip_to_sslip(pub_ip) if pub_ip else ""
    opts: list[tuple[str, str, str]] = []
    if temp_dom:
        opts.append(("temp", ui.ico("cloud", t("dom_temp_title", temp=temp_dom)), t("dom_temp_hint")))
    opts.append(("custom", ui.ico("web", t("dom_custom_title")), t("dom_custom_hint", ip=pub_ip or "VPS_IP")))
    if allow_local:
        opts.append(("local", ui.ico("lock", t("dom_local_title")), t("dom_local_hint")))
    while True:
        pick = ui.select(t("ob_step_domain"), opts, default=0)
        if pick == "temp" and temp_dom:
            return temp_dom
        if pick == "local":
            return LOCAL_DOMAIN_SENTINEL
        if pub_ip:
            ui.dim(t("dom_dns_hint", ip=pub_ip))
        default_dom = current_domain if (is_valid_domain(current_domain) and not is_opsh_cloud_domain(current_domain)) else ""
        try:
            entered = ui.prompt_text(t("dom_enter"), default=default_dom, validator=_validate_selfhosted_domain)
            return normalize_domain(entered)
        except ui.GoBack:
            continue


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
    if get_security_settings(data_dir)["firewall_mode"] != "ufw":
        raise RuntimeError("Temporary firewall panel window requires UFW firewall mode.")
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
            "Environment=PANEL_EXPOSE_ACTIVE=0\n"
            "Environment=PANEL_EXPOSE_SRC_IP=\n"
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


def _is_acme_rate_limit(msg: str) -> bool:
    return bool(re.search(r"rateLimited|too many certificates|rate limit", msg, re.IGNORECASE))


def _openship_ssh_args(data_dir: Path, user: str = "") -> tuple[str, str]:
    sec = get_security_settings(data_dir)
    ssh_port = str(sec["ssh_port"] or 22)
    target_user = user or get_server_user(data_dir)
    ssh_user = target_user if (target_user and sec["sudo_mode"] == "nopasswd") else ""
    return ssh_port, ssh_user


def _openship_install_exists(openship_home: Path) -> bool:
    """Return True if an existing Openship compose install or non-seed .env already exists."""
    try:
        if (openship_home / "compose" / "docker-compose.yml").is_file():
            return True
        env_file = openship_home / "compose" / ".env"
        if env_file.is_file() and not env_file.is_symlink():
            for raw in env_file.read_text(encoding="utf-8", errors="ignore").splitlines():
                line = raw.strip()
                if line and not line.startswith("#") and not line.startswith("OPENSHIP_BIND_ADDR="):
                    return True
    except OSError:
        return False
    return False


def start_openship_with_fallback(
    repo_root: Path,
    data_dir: Path,
    domain: str = "",
    email: str = "",
    user: str = "",
) -> dict[str, str]:
    """Start official Openship with one-time bootstrap guard and sslip.io -> nip.io -> loopback fallback."""
    target_user = user or get_server_user(data_dir)
    env_path = ensure_env_file(data_dir, template_root=repo_root, user=target_user)
    sec = get_security_settings(data_dir)
    is_fresh_bootstrap = (not bool(sec["openship_bootstrapped"])) and (not _openship_install_exists(get_openship_home()))

    norm_dom = normalize_domain(domain) if domain else ""
    eff_email = email.strip() or (f"admin@{norm_dom}" if norm_dom else "")
    ssh_port, ssh_user = _openship_ssh_args(data_dir, target_user)
    generated_pw = generate_readable_password(20) if (is_fresh_bootstrap and eff_email) else ""

    def _invoke(dom: str, mail: str) -> None:
        public_url = f"https://{dom}" if dom else ""
        cmd = ["bash", str(repo_root / "system/engines.sh"), "openship-start", public_url, mail, ssh_port, ssh_user]
        run_env = _openship_env(data_dir, target_user)
        if is_fresh_bootstrap and generated_pw and mail:
            run_env["OPENSHIP_BOOTSTRAP"] = "1"
            run_env["OPENSHIP_ADMIN_PASSWORD"] = generated_pw
        else:
            run_env.pop("OPENSHIP_BOOTSTRAP", None)
            run_env.pop("OPENSHIP_ADMIN_PASSWORD", None)
        _run(cmd, cwd=repo_root, env=run_env, progress=t("eng_step_start", engine="Openship"))

    final_dom = norm_dom
    final_email = eff_email
    mode = "https" if norm_dom else "loopback"

    try:
        _invoke(norm_dom, eff_email)
    except RuntimeError as first_err:
        if norm_dom.endswith(".sslip.io") and _is_acme_rate_limit(str(first_err)):
            nip_dom = norm_dom[:-len(".sslip.io")] + ".nip.io"
            ui.warn(t("eng_acme_nip_retry", domain=nip_dom))
            try:
                _invoke(nip_dom, eff_email)
                final_dom, mode = nip_dom, "https"
                set_env_vars(env_path, {"SERVER_DOMAIN": nip_dom}, user=target_user)
            except RuntimeError:
                ui.warn(t("eng_openship_loopback_fallback"))
                _invoke("", eff_email)
                final_dom, mode = "", "loopback"
                set_env_vars(env_path, {"SERVER_DOMAIN": ""}, user=target_user)
        else:
            raise

    st = load_server_state(data_dir)
    st["openship_bootstrapped"] = True
    save_server_state(data_dir, st, user=target_user)
    if is_fresh_bootstrap and generated_pw and final_email:
        save_openship_credentials(data_dir, final_email, generated_pw, user=target_user)
    return {"domain": final_dom, "email": final_email, "mode": mode}


def stop_engine_runtime(repo_root: Path, data_dir: Path, engine: str) -> None:
    """Stop active deploy engine cleanly without deleting Docker volumes or data directories."""
    if engine == "openship":
        _run(["bash", str(repo_root / "system/engines.sh"), "openship-stop"], cwd=repo_root, env=_openship_env(data_dir))
    elif engine == "caddy":
        _compose_cmd(repo_root, data_dir, ["--profile", "caddy", "stop", "caddy"], check=False)
    elif engine == "dokploy":
        _run(["bash", str(repo_root / "system/engines.sh"), "dokploy-stop"], cwd=repo_root)
    elif engine == "coolify":
        _run(["bash", str(repo_root / "system/engines.sh"), "coolify-stop"], cwd=repo_root)


def start_engine_runtime(repo_root: Path, data_dir: Path, engine: str, user: str = "") -> None:
    """Start target deploy engine and sync required host firewall/SSH hooks."""
    run_env = _data_env(data_dir, user)
    env_path = ensure_env_file(data_dir, template_root=repo_root, user=user)
    env = read_env(env_path)

    if engine == "openship":
        start_openship_with_fallback(
            repo_root, data_dir,
            domain=env.get("SERVER_DOMAIN", ""),
            email=env.get("ACME_EMAIL", ""),
            user=user,
        )
        if get_security_settings(data_dir)["ssh_tailscale_only"]:
            _run(["bash", str(repo_root / "system/harden.sh")], cwd=repo_root, env={**run_env, "SERVERUP_SKIP_UPGRADE": "1"})
    elif engine == "caddy":
        with ui.Spinner(t("eng_step_start", engine="Caddy")):
            _compose_cmd(repo_root, data_dir, ["--profile", "caddy", "up", "-d", "caddy"])
    elif engine == "dokploy":
        _run(["bash", str(repo_root / "system/engines.sh"), "dokploy-start"], cwd=repo_root, env=run_env, progress=t("eng_step_start", engine="Dokploy"))
    elif engine == "coolify":
        ssh_port = str(get_security_settings(data_dir)["ssh_port"] or 22)
        _run(["bash", str(repo_root / "system/engines.sh"), "coolify-start"], cwd=repo_root, env=run_env, progress=t("eng_step_start", engine="Coolify"))
        _run(["bash", str(repo_root / "system/engines.sh"), "coolify-ssh-sync", ssh_port], cwd=repo_root, env=run_env)
        _run(["bash", str(repo_root / "system/harden.sh")], cwd=repo_root, env={**run_env, "SERVERUP_SKIP_UPGRADE": "1"})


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
    domain: str = "",
    email: str = "",
) -> None:
    """Zero-data-loss deploy engine switch with pre-checks and guaranteed rollback on failure."""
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

    env_path = data_dir / ".env"
    old_env_raw = env_path.read_text(encoding="utf-8") if env_path.is_file() else None
    cur_env = read_env(env_path)
    local_only = (domain == LOCAL_DOMAIN_SENTINEL)
    target_domain = "" if local_only else (normalize_domain(domain) if domain else normalize_domain(cur_env.get("SERVER_DOMAIN", "")))
    target_email = email.strip() or cur_env.get("ACME_EMAIL", "").strip()

    # Validate or obtain domain BEFORE stopping old_engine or mutating .env
    if new_engine == "openship":
        if local_only:
            target_domain = ""
            if not is_valid_email(target_email):
                target_email = "admin@openship.local"
        else:
            if target_domain and is_opsh_cloud_domain(target_domain):
                raise ValueError(t("dom_opsh_cloud_err"))
            if not is_valid_domain(target_domain):
                if interactive:
                    chosen = prompt_domain_choice()
                    if chosen == LOCAL_DOMAIN_SENTINEL:
                        target_domain = ""
                        target_email = ui.prompt_text(
                            t("ob_email_prompt"),
                            default="admin@openship.local",
                            validator=lambda v: None if is_valid_email(v) else t("ob_email_err"),
                        )
                    else:
                        target_domain = chosen
                        target_email = ui.prompt_text(
                            t("ob_email_prompt"),
                            default=f"admin@{target_domain}",
                            validator=lambda v: None if is_valid_email(v) else t("ob_email_err"),
                        )
                else:
                    pub_ip = detect_public_ipv4()
                    if not pub_ip:
                        raise RuntimeError(t("dom_err"))
                    target_domain = ip_to_sslip(pub_ip)
                    target_email = target_email or f"admin@{target_domain}"
            elif not is_valid_email(target_email):
                target_email = f"admin@{target_domain}"

    state_path = data_dir / "state.json"
    old_state_raw = state_path.read_text(encoding="utf-8") if state_path.is_file() else None

    stop_engine_runtime(repo_root, data_dir, old_engine)
    if new_engine != "none":
        from cli.skillshare import teardown_skillshare_proxy
        teardown_skillshare_proxy(data_dir)

    try:
        busy = check_ports_free(_required_ports_for_engine(new_engine))
        if busy:
            desc = ", ".join(f":{p} ({proc})" for p, proc in busy)
            raise RuntimeError(t("eng_ports_busy", ports=desc))

        st = load_server_state(data_dir)
        st["deploy_engine"] = new_engine
        st["web_enabled"] = (new_engine != "none")
        st["panel_expose_until_utc"] = ""
        st["panel_expose_src_ip"] = ""
        st["role"] = compute_effective_role(has_web=bool(st["web_enabled"]), has_agents=bool(st.get("agents_enabled")))
        save_server_state(data_dir, st, user=target_user)

        env_path = ensure_env_file(data_dir, template_root=repo_root, user=target_user)
        env_updates = {
            "DEPLOY_ENGINE": new_engine,
            "COMPOSE_PROFILES": "caddy" if new_engine == "caddy" else "",
        }
        if new_engine == "openship":
            env_updates["SERVER_DOMAIN"] = target_domain
            env_updates["ACME_EMAIL"] = target_email
        set_env_vars(env_path, env_updates, user=target_user)

        run_env = _data_env(data_dir, target_user)
        _run(["bash", str(repo_root / "system/docker.sh")], cwd=repo_root, env=run_env, progress=t("ob_step_docker"))
        _run(["bash", str(repo_root / "system/harden.sh")], cwd=repo_root, env={**run_env, "SERVERUP_SKIP_UPGRADE": "1"}, progress=t("eng_step_fw"))
        start_engine_runtime(repo_root, data_dir, new_engine, user=target_user)
    except Exception:
        # Stop partially-started new_engine BEFORE restarting old_engine so :80/:443 are free
        try:
            stop_engine_runtime(repo_root, data_dir, new_engine)
        except Exception:
            pass
        if old_state_raw is not None:
            atomic_write_text(state_path, old_state_raw, mode=0o600, user=target_user)
        else:
            state_path.unlink(missing_ok=True)
        if old_env_raw is not None:
            atomic_write_text(env_path, old_env_raw, mode=0o600, user=target_user)
        else:
            env_path.unlink(missing_ok=True)
        _run(["bash", str(repo_root / "system/harden.sh")], cwd=repo_root, check=False, env=_data_env(data_dir, target_user))
        if old_engine != "none":
            try:
                start_engine_runtime(repo_root, data_dir, old_engine, user=target_user)
            except Exception:
                pass
        raise

    if old_engine != "none":
        teardown_serve_for_ids(data_dir, [old_engine], user=target_user)

    # Seamlessly migrate SkillShare Web UI proxy onto the newly active hosting platform if enabled
    try:
        from cli.skillshare import rebind_skillshare_after_engine_switch
        rebind_skillshare_after_engine_switch(repo_root, data_dir, target_user)
    except Exception as exc:
        ui.warn(t("ss_ui_rebind_warn", err=str(exc).splitlines()[-1] if str(exc) else "error"))


def update_active_engine(repo_root: Path, data_dir: Path, user: str = "") -> None:
    """Update the currently active deploy engine via its native mechanism (TTY for Openship)."""
    engine = get_deploy_engine(data_dir)
    if engine == "openship":
        res = subprocess.run(
            ["bash", str(repo_root / "system/engines.sh"), "openship-update"],
            cwd=str(repo_root),
            env=_openship_env(data_dir, user),
            check=False,
        )
        if res.returncode != 0:
            raise RuntimeError(f"Openship update exited with code {res.returncode}")
    elif engine == "caddy":
        with ui.Spinner(t("web_act_update_caddy")):
            _compose_cmd(repo_root, data_dir, ["--profile", "caddy", "pull", "caddy"])
            _compose_cmd(repo_root, data_dir, ["--profile", "caddy", "up", "-d", "caddy"])
        ui.ok(t("eng_caddy_updated"))
    elif engine in ("dokploy", "coolify"):
        ui.note_box(engine.title(), [t("eng_update_in_panel", engine=engine.title())])


def openship_change_domain(
    repo_root: Path,
    data_dir: Path,
    new_domain: str = "",
    new_email: str = "",
    user: str = "",
) -> str:
    """Switch Openship public domain cleanly without resetting existing admin credentials."""
    target_user = user or get_server_user(data_dir)
    env_path = ensure_env_file(data_dir, template_root=repo_root, user=target_user)
    cur_env = read_env(env_path)
    cur_dom = cur_env.get("SERVER_DOMAIN", "")
    old_env_raw = env_path.read_text(encoding="utf-8") if env_path.is_file() else None

    if not new_domain:
        if cur_dom and cur_dom != "example.com":
            ui.info(t("domain_current", domain=cur_dom))
        ip = detect_public_ipv4()
        if ip:
            ui.dim(t("dom_dns_hint", ip=ip))
        entered = ui.prompt_text(
            t("domain_new_prompt"),
            default="",
            validator=lambda v: None if not v.strip() else _validate_selfhosted_domain(v),
        )
        target_dom = normalize_domain(entered) if entered.strip() else normalize_domain(cur_dom)
    else:
        err = _validate_selfhosted_domain(new_domain)
        if err:
            raise ValueError(err)
        target_dom = normalize_domain(new_domain)

    if not is_valid_domain(target_dom):
        raise ValueError(t("dom_err"))

    cur_email = cur_env.get("ACME_EMAIL", "").strip()
    target_email = new_email.strip() or (
        f"admin@{target_dom}"
        if (not cur_email or cur_email == "admin@example.com" or (cur_dom and cur_email.endswith(f"@{cur_dom}")))
        else cur_email
    )

    set_env_vars(env_path, {"SERVER_DOMAIN": target_dom, "ACME_EMAIL": target_email}, user=target_user)
    try:
        res = start_openship_with_fallback(repo_root, data_dir, target_dom, target_email, user=target_user)
    except Exception:
        if old_env_raw is not None:
            atomic_write_text(env_path, old_env_raw, mode=0o600, user=target_user)
        raise
    return res["domain"] or target_dom


def openship_reset_password(repo_root: Path, data_dir: Path) -> None:
    """Run interactive `openship reset-admin-password` on live TTY and remove stale saved password."""
    res = subprocess.run(
        ["bash", str(repo_root / "system/engines.sh"), "openship-reset-password"],
        cwd=str(repo_root),
        env=_openship_env(data_dir),
        check=False,
    )
    if res.returncode != 0:
        raise RuntimeError(f"Openship password reset exited with code {res.returncode}")
    clear_openship_credentials(data_dir)
    ui.ok(t("eng_openship_pw_reset_ok"))


def engine_access_lines(repo_root: Path, data_dir: Path, user: str) -> list[str]:
    """Render engine-specific Access Card lines (HTTPS dashboard, credentials, or SSH tunnel)."""
    engine = get_deploy_engine(data_dir)
    env = read_env(data_dir / ".env")
    domain = normalize_domain(env.get("SERVER_DOMAIN", ""))
    sec = get_security_settings(data_dir)
    ssh_port = int(sec["ssh_port"] or 22)
    port_flag = f"-p {ssh_port} " if ssh_port != 22 else ""
    lines: list[str] = []

    if engine == "openship":
        _, dash_port = get_openship_ports()
        if is_valid_domain(domain):
            lines.append(t("card_web_heading"))
            lines.append(f"  Openship: https://{domain}")
        else:
            lines.append(t("card_paas_heading", engine="Openship"))
            lines.append(f"  ssh {port_flag}-L {dash_port}:127.0.0.1:{dash_port} {user}@<VPS_IP>  ->  http://127.0.0.1:{dash_port}")
        creds = read_openship_credentials(data_dir)
        if creds:
            lines.extend([
                "",
                t("card_login_heading"),
                f"  {t('card_user')}:  {creds[0]}",
                f"  {t('card_pass')}:  {creds[1]}",
            ])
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
        openship_bin = _find_openship_bin()
        if openship_bin:
            try:
                r = run_fn(
                    [openship_bin, "--json", "status"],
                    capture_output=True, text=True, timeout=15,
                    env=_openship_env(data_dir),
                )
                payload = json.loads(r.stdout or "{}") if r.returncode == 0 else {}
                if r.returncode == 0 and isinstance(payload, dict) and payload.get("reachable") is True:
                    ui.ok("Openship status (reachable)")
                else:
                    ui.err("Openship status (unreachable)")
                    extra_failures += 1
            except Exception:
                ui.err("Openship status (error)")
                extra_failures += 1
        else:
            api_port, dash_port = get_openship_ports()
            http_check_fn("Openship API", f"http://127.0.0.1:{api_port}/api/health")
            http_check_fn("Openship Dashboard", f"http://127.0.0.1:{dash_port}/login", ("200", "301", "302", "307", "308"))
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
    """Interactive menu to install or switch the active deploy engine without losing data volumes."""
    if os.geteuid() != 0:
        ui.err(t("need_root"))
        return
    d_dir = data_dir or repo_root
    user = get_server_user(d_dir)
    st = load_server_state(d_dir)
    current = get_deploy_engine(d_dir)
    has_existing = current != "none" or bool(st.get("web_enabled"))
    lang = get_lang()

    while True:
        st = load_server_state(d_dir)
        current = get_deploy_engine(d_dir)
        has_existing = current != "none" or bool(st.get("web_enabled"))

        if has_existing:
            cur_lbl = _engine_display_name(current, lang) if current != "none" else ("Чистый Docker" if lang == "ru" else "Clean Docker")
            ui.info(t("eng_current", engine=cur_lbl))

        opts: list[tuple[str, str, str]] = []
        for spec in ENGINE_SPECS:
            title = spec.title_ru if lang == "ru" else spec.title_en
            hint = spec.hint_ru if lang == "ru" else spec.hint_en
            is_active = has_existing and spec.id == current
            prefix = "● " if is_active else "○ "
            ic_name = "docker" if spec.id == "none" else "web"
            opts.append((f"eng:{spec.id}", f"{prefix}{ui.ico(ic_name, title)}", hint))
        opts.append(("back", ui.ico("back", t("back")), ""))

        choice = ui.select(t("eng_menu_title"), opts, allow_cancel=True)
        if choice in (None, "back") or not choice.startswith("eng:"):
            return
        target = choice.split(":", 1)[1]
        target_lbl = _engine_display_name(target, lang) if target != "none" else ("Чистый Docker" if lang == "ru" else "Clean Docker")
        if has_existing and target == current:
            ui.info(t("eng_already", engine=target_lbl))
            continue
        try:
            spec = get_engine(target)
            ram_mb = detect_ram_mb()
            if spec and ram_mb > 0 and ram_mb < spec.min_ram_mb:
                ui.warn(t("eng_low_ram", engine=target_lbl, ram=ram_mb, min_ram=spec.min_ram_mb))
                if not ui.confirm(t("eng_low_ram_continue", engine=target_lbl), default=False):
                    continue

            if not has_existing:
                if not ui.confirm(t("eng_install_confirm", engine=target_lbl), default=True):
                    continue
            else:
                old_lbl = _engine_display_name(current, lang) if current != "none" else ("Чистый Docker" if lang == "ru" else "Clean Docker")
                if not ui.confirm(t("eng_switch_confirm", old=old_lbl, new=target_lbl), default=True):
                    continue

            domain, email = "", ""
            if target == "openship":
                cur_env = read_env(d_dir / ".env")
                cur_dom = normalize_domain(cur_env.get("SERVER_DOMAIN", ""))
                if is_valid_domain(cur_dom) and not is_opsh_cloud_domain(cur_dom):
                    domain = cur_dom
                    email = cur_env.get("ACME_EMAIL", "").strip() or f"admin@{domain}"
                else:
                    while True:
                        domain = prompt_domain_choice()
                        default_mail = "admin@openship.local" if domain == LOCAL_DOMAIN_SENTINEL else f"admin@{domain}"
                        try:
                            email = ui.prompt_text(
                                t("ob_email_prompt"),
                                default=default_mail,
                                validator=lambda v: None if is_valid_email(v) else t("ob_email_err"),
                            )
                            break
                        except ui.GoBack:
                            continue
        except ui.GoBack:
            continue

        switch_engine(repo_root, d_dir, target, user=user, interactive=False, domain=domain, email=email)
        ui.ok(t("eng_switched", engine=target_lbl))
        from cli.actions import show_access_card
        show_access_card(repo_root, d_dir)
        return
