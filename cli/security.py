"""Day-2 Security & SSH menu: IPS switching, safe SSH port changes, MOTD & mail ports toggle."""

from __future__ import annotations

import os
from pathlib import Path
import re
import subprocess
import time

from cli import ui
from cli.actions import _data_env, detect_public_ipv4, require_root, run_cmd
from cli.catalog import is_valid_custom_ssh_port
from cli.engines import start_openship_with_fallback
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


def _detect_live_ssh_port(data_dir: Path) -> int:
    sec = get_security_settings(data_dir)
    if sec["ssh_port"]:
        return int(sec["ssh_port"])
    try:
        out = subprocess.check_output(["sshd", "-T"], text=True, stderr=subprocess.DEVNULL, timeout=4)
        for line in out.splitlines():
            p = line.split()
            if len(p) == 2 and p[0].lower() == "port" and p[1].isdigit():
                return int(p[1])
    except Exception:
        pass
    return 22


def _detect_tailscale_ipv4() -> str:
    try:
        out = subprocess.check_output(["ip", "-4", "addr", "show", "dev", "tailscale0"], text=True, stderr=subprocess.DEVNULL, timeout=3)
        m = re.search(r"inet\s+(100\.[0-9]+\.[0-9]+\.[0-9]+)/", out)
        return m.group(1) if m else ""
    except Exception:
        return ""


def _unit_active(unit: str) -> bool:
    try:
        return subprocess.run(["systemctl", "is-active", "--quiet", unit], capture_output=True, timeout=6).returncode == 0
    except OSError:
        return False


def switch_ips_engine(repo_root: Path, data_dir: Path, target_ips: str, user: str = "") -> str:
    """Switch between Fail2Ban and CrowdSec, then reconcile state.json with the live systemd unit."""
    if target_ips not in ("fail2ban", "crowdsec"):
        raise ValueError(f"Unsupported IPS engine: {target_ips}")
    target_user = user or get_server_user(data_dir)
    st = load_server_state(data_dir)
    st["ips_engine"] = target_ips
    save_server_state(data_dir, st, user=target_user)

    run_cmd(["bash", str(repo_root / "system/harden.sh")], cwd=repo_root, capture=True, env=_data_env(data_dir))

    actual = target_ips
    if target_ips == "crowdsec":
        cs_ok = _unit_active("crowdsec") and _unit_active("crowdsec-firewall-bouncer")
        if not cs_ok:
            actual = "fail2ban"
            st = load_server_state(data_dir)
            st["ips_engine"] = actual
            save_server_state(data_dir, st, user=target_user)
            ui.warn(t("sec_ips_fallback"))
    return actual


def change_ssh_port_safe(repo_root: Path, data_dir: Path, new_port: int, user: str = "") -> bool:
    """Dual-port staged SSH port change with live login verification and safe UFW retirement."""
    if not is_valid_custom_ssh_port(str(new_port)):
        raise ValueError(t("ob_ssh_port_err"))
    target_user = user or get_server_user(data_dir)
    if not target_user:
        ui.err(t("ai_no_user"))
        return False

    sec = get_security_settings(data_dir)
    cur_port = _detect_live_ssh_port(data_dir)
    if new_port == cur_port:
        ui.info(t("sec_port_same", port=cur_port))
        return True

    tailscale_only = bool(sec["ssh_tailscale_only"])
    auth_mode = str(sec["ssh_auth_mode"] or "key")

    stage_cmd = ["bash", str(repo_root / "system/ssh.sh"), "stage-port", str(new_port), str(cur_port)]
    if tailscale_only:
        stage_cmd.append("--tailscale-only")
    with ui.Spinner(t("ob_ssh_staging_port", port=new_port)):
        run_cmd(stage_cmd, cwd=repo_root, capture=True)

    since_ts = max(0, int(time.time()) - 2)
    host_ip = (_detect_tailscale_ipv4() if tailscale_only else detect_public_ipv4()) or "<VPS_IP>"
    ssh_cmd = f"ssh -p {new_port} {target_user}@{host_ip}" if new_port != 22 else f"ssh {target_user}@{host_ip}"
    ui.note_box(t("ob_ssh_test_title"), [t("ob_ssh_test_line1"), f"  {ssh_cmd}", t("ob_ssh_test_line2")])

    while True:
        ui.pause()
        res = run_cmd(
            ["bash", str(repo_root / "system/ssh.sh"), "verify-recent", target_user, str(since_ts), "--auth-mode", auth_mode, "--port", str(new_port)],
            cwd=repo_root, check=False, capture=True,
        )
        if res.returncode == 0:
            harden_cmd = [
                "bash", str(repo_root / "system/ssh.sh"), "harden", target_user,
                "--auth-mode", auth_mode, "--port", str(new_port), "--verified",
            ]
            if tailscale_only:
                harden_cmd.append("--tailscale-only")
            with ui.Spinner(t("rem_hardening_ssh")):
                run_cmd(harden_cmd, cwd=repo_root, capture=True)

            st = load_server_state(data_dir)
            st["ssh_port"] = new_port
            save_server_state(data_dir, st, user=target_user)

            retire_env = _data_env(data_dir)
            retire_env["SERVERUP_RETIRED_SSH_PORT"] = str(cur_port)
            with ui.Spinner(t("ob_step_harden")):
                run_cmd(["bash", str(repo_root / "system/harden.sh")], cwd=repo_root, capture=True, env=retire_env)

            active_engine = get_deploy_engine(data_dir)
            if active_engine == "coolify":
                run_cmd(["bash", str(repo_root / "system/engines.sh"), "coolify-ssh-sync", str(new_port)], cwd=repo_root, check=False, capture=True)
            elif active_engine == "openship":
                try:
                    env = read_env(data_dir / ".env")
                    start_openship_with_fallback(
                        repo_root, data_dir,
                        domain=env.get("SERVER_DOMAIN", ""),
                        email=env.get("ACME_EMAIL", ""),
                        user=target_user,
                    )
                except Exception:
                    pass
            ui.ok(t("sec_port_changed", port=new_port))
            return True

        pick = ui.select(t("ob_ssh_not_seen", user=target_user), [("retry", t("ob_ssh_retry")), ("cancel", t("cancel"))], default=0)
        if pick != "retry":
            run_cmd(["bash", str(repo_root / "system/ssh.sh"), "unstage"], cwd=repo_root, check=False, capture=True)
            rollback_env = _data_env(data_dir)
            rollback_env["SERVERUP_RETIRED_SSH_PORT"] = str(new_port)
            run_cmd(["bash", str(repo_root / "system/harden.sh")], cwd=repo_root, check=False, capture=True, env=rollback_env)
            ui.warn(t("sec_port_cancelled", port=cur_port))
            return False


def toggle_motd_banner(repo_root: Path, data_dir: Path, enable: bool, user: str = "") -> None:
    target_user = user or get_server_user(data_dir)
    if not target_user:
        ui.err(t("ai_no_user"))
        return
    flag = "--motd" if enable else "--no-motd"
    run_cmd(["bash", str(repo_root / "system/shell.sh"), target_user, flag, "--motd-only"], cwd=repo_root, capture=True)
    st = load_server_state(data_dir)
    st["motd_enabled"] = bool(enable)
    save_server_state(data_dir, st, user=target_user)


def toggle_mail_ports(repo_root: Path, data_dir: Path, enable: bool, user: str = "") -> bool:
    """Open or close TCP mail ports (25/465/587/993/4190) in UFW & DOCKER-USER for Openship mail."""
    sec = get_security_settings(data_dir)
    if sec["firewall_mode"] != "ufw":
        ui.warn(t("sec_mail_external_fw"))
        return False

    target_user = user or get_server_user(data_dir)
    prev_val = bool(sec["open_mail_ports"])
    st = load_server_state(data_dir)
    st["open_mail_ports"] = bool(enable)
    save_server_state(data_dir, st, user=target_user)

    try:
        run_cmd(["bash", str(repo_root / "system/harden.sh")], cwd=repo_root, capture=True, env=_data_env(data_dir))
    except Exception:
        st_rb = load_server_state(data_dir)
        st_rb["open_mail_ports"] = prev_val
        save_server_state(data_dir, st_rb, user=target_user)
        raise
    return True


def _live_ssh_flags() -> tuple[bool, bool]:
    """Return (root_closed, password_closed) from effective `sshd -T` output."""
    try:
        out = subprocess.check_output(["sshd", "-T"], text=True, stderr=subprocess.DEVNULL, timeout=5)
        lines = set(out.splitlines())
        return ("permitrootlogin no" in lines, "passwordauthentication no" in lines)
    except Exception:
        return (False, False)


def harden_ssh_interactive(repo_root: Path, data_dir: Path, user: str = "") -> bool:
    """Lock down SSH (close root & optionally passwords) safely from Day-2 Security menu."""
    target_user = user or get_server_user(data_dir)
    if not target_user:
        ui.err(t("ai_no_user"))
        return False
    mode = ui.select(t("sec_ssh_mode_prompt"), [
        ("key", ui.ico("key", t("sec_ssh_mode_key")), t("sec_ssh_mode_key_hint")),
        ("password", ui.ico("lock", t("sec_ssh_mode_pw")), t("sec_ssh_mode_pw_hint")),
        ("back", ui.ico("back", t("back")), ""),
    ], default=0, allow_cancel=True)
    if mode not in ("key", "password"):
        return False

    if mode == "key":
        uhome = get_user_home(target_user)
        auth_keys = (uhome / ".ssh/authorized_keys") if uhome else None
        if not auth_keys or not auth_keys.is_file() or not auth_keys.read_text(encoding="utf-8", errors="ignore").strip():
            ui.err(t("sec_ssh_no_keys", user=target_user))
            return False
        if os.environ.get("SUDO_USER") != target_user:
            if not ui.confirm(t("sec_ssh_confirm_key", user=target_user), default=False):
                return False

    sec = get_security_settings(data_dir)
    cmd = ["bash", str(repo_root / "system/ssh.sh"), "harden", target_user, "--auth-mode", mode, "--verified"]
    if sec.get("ssh_port"):
        cmd.extend(["--port", str(sec["ssh_port"])])
    if sec.get("ssh_tailscale_only"):
        cmd.append("--tailscale-only")
    with ui.Spinner(t("rem_hardening_ssh")):
        run_cmd(cmd, cwd=repo_root, capture=True)

    st = load_server_state(data_dir)
    st["ssh_auth_mode"] = mode
    save_server_state(data_dir, st, user=target_user)
    ui.ok(t("ob_ssh_locked_ok") if mode == "key" else t("ob_ssh_pw_locked_ok"))
    return True


def action_security_menu(repo_root: Path = REPO_ROOT, data_dir: Path | None = None) -> None:
    """Day-2 Settings -> Security & SSH submenu."""
    if not require_root():
        return
    d_dir = data_dir or resolve_data_dir(repo_root)
    user = get_server_user(d_dir)

    while True:
        sec = get_security_settings(d_dir)
        cur_ips = str(sec["ips_engine"])
        other_ips = "crowdsec" if cur_ips == "fail2ban" else "fail2ban"
        cur_port = _detect_live_ssh_port(d_dir)
        motd_on = bool(sec["motd_enabled"])
        mail_on = bool(sec["open_mail_ports"])
        root_closed, pw_closed = _live_ssh_flags()

        if root_closed and pw_closed:
            ssh_lbl = f"● {ui.ico('lock', t('sec_ssh_key_locked'))}"
        elif root_closed:
            ssh_lbl = f"● {ui.ico('lock', t('sec_ssh_pw_locked'))}"
        else:
            ssh_lbl = f"○ {ui.ico('lock', t('sec_ssh_root_open'))}"

        ips_lbl = "CrowdSec" if cur_ips == "crowdsec" else "Fail2Ban"
        other_lbl = "CrowdSec" if other_ips == "crowdsec" else "Fail2Ban"
        choice = ui.select(t("sec_menu_title"), [
            ("ssh", ssh_lbl),
            ("ips", f"● {ui.ico('shield', t('sec_switch_ips', current=ips_lbl, target=other_lbl))}"),
            ("port", f"● {ui.ico('port', t('sec_change_port', port=cur_port))}"),
            ("mail", f"{'●' if mail_on else '○'} {ui.ico('mail', t('sec_toggle_mail', state=t('sec_on') if mail_on else t('sec_off')))}"),
            ("motd", f"{'●' if motd_on else '○'} {ui.ico('terminal', t('sec_toggle_motd', state=t('sec_on') if motd_on else t('sec_off')))}"),
            ("back", ui.ico("back", t("back"))),
        ], allow_cancel=True)

        if choice in (None, "back"):
            return
        try:
            if choice == "ssh":
                harden_ssh_interactive(repo_root, d_dir, user=user)
            elif choice == "ips":
                with ui.Spinner(t("sec_switching_ips", target=other_ips)):
                    actual = switch_ips_engine(repo_root, d_dir, other_ips, user=user)
                if actual == other_ips:
                    ui.ok(t("sec_ips_done", engine=actual))
            elif choice == "port":
                raw = ui.prompt_text(
                    t("ob_ssh_port_prompt"),
                    default="2222" if cur_port == 22 else "22",
                    validator=lambda v: None if is_valid_custom_ssh_port(v) else t("ob_ssh_port_err"),
                )
                change_ssh_port_safe(repo_root, d_dir, int(raw), user=user)
            elif choice == "mail":
                with ui.Spinner(t("sec_updating_mail")):
                    changed = toggle_mail_ports(repo_root, d_dir, not mail_on, user=user)
                if changed:
                    ui.ok(t("sec_mail_done", state=t("sec_on") if not mail_on else t("sec_off")))
            elif choice == "motd":
                with ui.Spinner(t("sec_updating_motd")):
                    toggle_motd_banner(repo_root, d_dir, not motd_on, user=user)
                ui.ok(t("sec_motd_done", state=t("sec_on") if not motd_on else t("sec_off")))
        except ui.GoBack:
            continue
