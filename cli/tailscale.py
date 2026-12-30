"""Strictly opt-in Tailscale Serve manager for loopback panels and 24/7 AI services."""

from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import subprocess
from typing import Iterable

from cli import ui
from cli.catalog import background_tools, detect_installed_tools, get_tool
from cli.i18n import get_lang, t
from cli.state import (
    REPO_ROOT,
    active_profiles,
    get_deploy_engine,
    get_security_settings,
    get_server_user,
    get_user_home,
    is_valid_port,
    load_server_state,
    read_env,
    save_server_state,
)


def _run_ts(args: list[str], *, timeout: int = 12) -> subprocess.CompletedProcess:
    return subprocess.run(["tailscale", *args], capture_output=True, text=True, timeout=timeout, check=False)


def get_tailscale_status() -> dict[str, object]:
    """Return structured status from `tailscale status --json`; never raises."""
    base: dict[str, object] = {
        "installed": bool(shutil.which("tailscale")),
        "running": False,
        "dns_name": "",
        "cert_domains": [],
        "ipv4": "",
        "error": "",
    }
    if not base["installed"]:
        return base
    try:
        res = _run_ts(["status", "--json"], timeout=8)
    except Exception as exc:
        base["error"] = str(exc)
        return base
    if res.returncode != 0:
        base["error"] = (res.stderr or res.stdout or "").strip()
        return base
    try:
        data = json.loads(res.stdout)
    except json.JSONDecodeError:
        base["error"] = "invalid tailscale json"
        return base

    backend = str(data.get("BackendState", ""))
    certs = [str(c).rstrip(".") for c in (data.get("CertDomains") or []) if str(c).strip()]
    self_info = data.get("Self") or {}
    dns_name = str(self_info.get("DNSName", "")).rstrip(".")
    ips = [str(x) for x in (self_info.get("TailscaleIPs") or []) if str(x).startswith("100.")]
    base.update({
        "running": backend == "Running",
        "dns_name": dns_name or (certs[0] if certs else ""),
        "cert_domains": certs,
        "ipv4": ips[0] if ips else "",
    })
    return base


def _port_from_env(env: dict[str, str], key: str, default: int) -> int:
    raw = env.get(key, "").strip()
    return int(raw) if is_valid_port(raw) else default


def list_serve_targets(data_dir: Path) -> list[dict[str, object]]:
    """Return all loopback panels & 24/7 AI services eligible for opt-in Tailscale Serve."""
    env = read_env(data_dir / ".env")
    profiles = set(active_profiles(data_dir / ".env"))
    engine = get_deploy_engine(data_dir)
    sec = get_security_settings(data_dir)
    active_map = {int(e["port"]): str(e["id"]) for e in sec["tailscale_serve"]}  # type: ignore[index]

    candidates: list[tuple[str, str, str, int]] = []
    if engine == "dokploy":
        candidates.append(("dokploy", "Dokploy Panel", "Панель Dokploy", 3000))
    elif engine == "coolify":
        candidates.append(("coolify", "Coolify Panel", "Панель Coolify", 8000))
    elif engine == "openship":
        candidates.append(("openship", "Openship Dashboard", "Панель Openship", _port_from_env(env, "OPENSHIP_DASHBOARD_PORT", 3001)))

    if "whodb" in profiles:
        candidates.append(("whodb", "WhoDB (databases)", "WhoDB (базы данных)", _port_from_env(env, "WHODB_PORT", 8080)))
    if "databasus" in profiles:
        candidates.append(("databasus", "Databasus (DB backups)", "Databasus (бэкапы баз)", _port_from_env(env, "DATABASUS_PORT", 4005)))
    if "monitoring" in profiles or "beszel" in profiles:
        candidates.append(("beszel", "Beszel (metrics)", "Beszel (графики)", _port_from_env(env, "BESZEL_PORT", 8090)))
    if "monitoring" in profiles or "dozzle" in profiles:
        candidates.append(("dozzle", "Dozzle (logs)", "Dozzle (логи)", _port_from_env(env, "DOZZLE_PORT", 8082)))
    if "monitoring" in profiles or "cup" in profiles:
        candidates.append(("cup", "Cup (updates)", "Cup (обновления)", _port_from_env(env, "CUP_PORT", 8000)))
    if "wg-easy" in profiles:
        candidates.append(("wg-easy", "WireGuard UI", "Панель WireGuard", _port_from_env(env, "WG_EASY_PORT", 51821)))

    st = load_server_state(data_dir)
    user = get_server_user(data_dir)
    user_home = get_user_home(user) if user else None
    installed_ai = set(detect_installed_tools(user_home)) | set(st.get("ai_tools", []))
    for tool in background_tools():
        if tool.service_port and tool.id in installed_ai:
            candidates.append((tool.id, tool.title_en, tool.title_ru, tool.service_port))

    # Include any already-registered serve target even if service was stopped
    seen_ports: set[int] = set()
    out: list[dict[str, object]] = []
    for tid, label_en, label_ru, port in candidates:
        if port <= 0 or port == 443 or port in seen_ports:
            continue
        seen_ports.add(port)
        out.append({
            "id": tid,
            "label_en": label_en,
            "label_ru": label_ru,
            "port": port,
            "active": port in active_map,
        })
    for port, tid in sorted(active_map.items()):
        if port not in seen_ports:
            tool = get_tool(tid)
            out.append({
                "id": tid,
                "label_en": tool.title_en if tool else tid,
                "label_ru": tool.title_ru if tool else tid,
                "port": port,
                "active": True,
            })
    return out


def enable_serve_target(data_dir: Path, target_id: str, port: int, user: str = "") -> str:
    """Publish one loopback service privately over Tailscale HTTPS (`--https=<port>`, never 443/funnel)."""
    port_i = int(port)
    if port_i == 443 or not is_valid_port(str(port_i)):
        raise ValueError(f"Unsafe or invalid Tailscale Serve port: {port}")
    status = get_tailscale_status()
    if not status["running"]:
        raise RuntimeError(t("ts_not_running"))
    cert_domains = status["cert_domains"]
    if not isinstance(cert_domains, list) or not cert_domains:
        raise RuntimeError(t("ts_no_https"))

    res = _run_ts(["serve", "--bg", f"--https={port_i}", f"http://127.0.0.1:{port_i}"], timeout=20)
    if res.returncode != 0:
        detail = (res.stderr or res.stdout or "").strip() or "tailscale serve failed"
        raise RuntimeError(detail)

    st = load_server_state(data_dir)
    entries = [e for e in get_security_settings(data_dir)["tailscale_serve"] if int(e["port"]) != port_i]  # type: ignore[index]
    entries.append({"id": target_id, "port": port_i})
    st["tailscale_serve"] = entries
    save_server_state(data_dir, st, user=user or get_server_user(data_dir))
    dns = str(status["dns_name"] or cert_domains[0])
    return f"https://{dns}:{port_i}"


def disable_serve_target(
    data_dir: Path,
    *,
    target_id: str = "",
    port: int = 0,
    user: str = "",
    warn_only: bool = False,
) -> bool:
    """Revoke one Tailscale Serve port via `--https=<port> off` (NEVER `reset`) and prune state.json."""
    st = load_server_state(data_dir)
    entries = list(get_security_settings(data_dir)["tailscale_serve"])  # type: ignore[arg-type]
    matched = [
        e for e in entries
        if (port and int(e["port"]) == int(port)) or (target_id and str(e["id"]) == target_id)
    ]
    ports_to_off = sorted({int(e["port"]) for e in matched} | ({int(port)} if port else set()))
    remaining = [e for e in entries if int(e["port"]) not in ports_to_off]

    ok = True
    for p in ports_to_off:
        if not shutil.which("tailscale"):
            ok = False
            if warn_only:
                ui.warn(t("ts_teardown_warn", port=p))
            continue
        res = _run_ts(["serve", f"--https={p}", "off"], timeout=15)
        if res.returncode != 0:
            ok = False
            detail = (res.stderr or res.stdout or "").strip() or f"port {p}"
            if warn_only:
                ui.warn(t("ts_teardown_warn", port=f"{p} ({detail})"))
            else:
                raise RuntimeError(detail)

    if len(remaining) != len(entries):
        st["tailscale_serve"] = remaining
        save_server_state(data_dir, st, user=user or get_server_user(data_dir))
    return ok


def teardown_serve_for_ids(data_dir: Path, ids: Iterable[str], user: str = "") -> None:
    """Gracefully revoke opted-in Tailscale Serve routes for matching service/engine IDs (never aborts)."""
    wanted = {str(x).strip() for x in ids if str(x).strip()}
    if not wanted:
        return
    entries = list(get_security_settings(data_dir)["tailscale_serve"])  # type: ignore[arg-type]
    if not entries:
        return
    for entry in entries:
        if str(entry["id"]) in wanted:
            disable_serve_target(
                data_dir,
                target_id=str(entry["id"]),
                port=int(entry["port"]),
                user=user,
                warn_only=True,
            )


def format_active_serve_urls(data_dir: Path) -> list[str]:
    """Return Access Card lines for opted-in Tailscale Serve targets (zero subprocess calls if empty)."""
    entries = list(get_security_settings(data_dir)["tailscale_serve"])  # type: ignore[arg-type]
    if not entries:
        return []
    status = get_tailscale_status()
    host = str(status["dns_name"] or "<tailnet-host>")
    return [f"  {e['id']}: https://{host}:{e['port']}  [Tailscale]" for e in entries]


def check_tailscale_serve_doctor(data_dir: Path) -> int:
    """Verify configured opt-in Tailscale Serve routes and ensure Funnel is NEVER enabled."""
    entries = list(get_security_settings(data_dir)["tailscale_serve"])  # type: ignore[arg-type]
    if not entries:
        return 0
    if not shutil.which("tailscale"):
        ui.err("Tailscale Serve configured but tailscale binary missing")
        return 1
    res = _run_ts(["serve", "status", "--json"], timeout=10)
    if res.returncode != 0:
        ui.err("Tailscale Serve status unavailable")
        return 1
    try:
        data = json.loads(res.stdout or "{}")
    except json.JSONDecodeError:
        ui.err("Tailscale Serve returned non-JSON status")
        return 1

    failures = 0
    allow_funnel = data.get("AllowFunnel") or {}
    if isinstance(allow_funnel, dict) and any(bool(v) for v in allow_funnel.values()):
        ui.err("Tailscale Funnel is enabled (must stay disabled)")
        failures += 1
    else:
        ui.ok("Tailscale Funnel disabled (tailnet-only)")

    tcp = data.get("TCP") or {}
    web = data.get("Web") or {}
    active_ports: set[str] = {str(k) for k in tcp.keys()}
    for k in web.keys():
        if ":" in str(k):
            active_ports.add(str(k).rsplit(":", 1)[-1])
    for entry in entries:
        p_str = str(entry["port"])
        if p_str in active_ports:
            ui.ok(f"Tailscale Serve ({entry['id']}:{p_str})")
        else:
            ui.err(f"Tailscale Serve route missing ({entry['id']}:{p_str})")
            failures += 1
    return failures


def action_tailscale_menu(repo_root: Path = REPO_ROOT, data_dir: Path | None = None, *, install_cb=None) -> None:
    """Interactive strictly opt-in Tailscale & Tailscale Serve menu."""
    if os.geteuid() != 0:
        ui.err(t("need_root"))
        return
    d_dir = data_dir or repo_root
    user = get_server_user(d_dir)

    while True:
        status = get_tailscale_status()
        if not status["installed"] or not status["running"]:
            ui.info(t("ts_optional_intro"))
            pick = ui.select(t("ts_menu_title"), [
                ("install", t("ts_install_connect")),
                ("back", t("back")),
            ], allow_cancel=True)
            if pick == "install" and install_cb is not None:
                install_cb()
                continue
            return

        dns = str(status["dns_name"] or status["ipv4"] or "connected")
        https_ready = bool(status["cert_domains"])
        ui.info(t("ts_status_line", host=dns, https=t("yes") if https_ready else t("no")))
        if not https_ready:
            ui.warn(t("ts_no_https"))

        targets = list_serve_targets(d_dir)
        lang = get_lang()
        opts: list[tuple[str, str, str]] = []
        for item in targets:
            lbl = str(item["label_ru"] if lang == "ru" else item["label_en"])
            port = int(item["port"])
            badge = "[ON]" if item["active"] else "[OFF]"
            hint = f"https://{dns}:{port}" if (item["active"] and https_ready) else f"127.0.0.1:{port}"
            opts.append((f"toggle:{item['id']}:{port}:{1 if item['active'] else 0}", f"{lbl} {badge}", hint))
        opts.append(("reconnect", t("ts_reconnect"), ""))
        opts.append(("back", t("back"), ""))

        choice = ui.select(t("ts_serve_prompt"), opts, allow_cancel=True)
        if choice in (None, "back"):
            return
        if choice == "reconnect" and install_cb is not None:
            install_cb()
            continue
        if choice.startswith("toggle:"):
            _, tid, port_s, is_on = choice.split(":", 3)
            port_i = int(port_s)
            if is_on == "1":
                with ui.Spinner(t("ts_disabling", name=tid)):
                    disable_serve_target(d_dir, target_id=tid, port=port_i, user=user, warn_only=False)
                ui.ok(t("ts_disabled", name=tid))
            else:
                with ui.Spinner(t("ts_enabling", name=tid, port=port_i)):
                    url = enable_serve_target(d_dir, tid, port_i, user=user)
                ui.ok(t("ts_enabled", url=url))
