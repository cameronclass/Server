"""PC / Control-Host mode: manage your fleet and onboard fresh VPS hosts over SSH."""

from __future__ import annotations

import os
from pathlib import Path
import shlex
import subprocess
import tarfile
import tempfile

from cli import ui
from cli.actions import fetch_github_keys
from cli.catalog import is_valid_custom_ssh_port
from cli.i18n import get_lang, set_lang, t
from cli.menus import action_check_github_keys, action_self_update, action_ship_local_image
from cli.state import (
    REPO_ROOT,
    is_valid_domain,
    is_valid_github_user,
    is_valid_host,
    is_valid_linux_user,
    is_valid_port,
    load_user_config,
    save_user_config,
    upsert_server,
)

EXCLUDED_TOP = {
    ".git", ".env", ".age-identity", "state.json", "backups", "credentials", "files",
    "projects", "reports", "caddy", "__pycache__", "openspec", "CONSTRAINTS.md", "GLOSSARY.md",
}


def _build_repo_tarball(repo_root: Path, archive_path: Path) -> None:
    def _filter(info: tarfile.TarInfo) -> tarfile.TarInfo | None:
        parts = Path(info.name).parts
        if any(p in EXCLUDED_TOP or p == "__pycache__" or p.endswith(".pyc") for p in parts):
            return None
        return info

    with tarfile.open(archive_path, "w:gz") as tar:
        for child in sorted(repo_root.iterdir()):
            if child.name in EXCLUDED_TOP:
                continue
            tar.add(child, arcname=child.name, filter=_filter)


def _ssh_base_opts(port: int, control_path: str | None = None, identity_file: str = "") -> list[str]:
    opts = [
        "-p", str(port),
        "-o", "StrictHostKeyChecking=accept-new",
        "-o", "ConnectTimeout=12",
        "-o", "ServerAliveInterval=15",
    ]
    if identity_file:
        opts += ["-o", "IdentitiesOnly=yes", "-i", identity_file]
    if control_path:
        opts += ["-o", f"ControlPath={control_path}"]
    return opts


def _find_or_create_local_ssh_key() -> tuple[Path, str]:
    """Locate an existing local SSH public key or generate ~/.ssh/id_ed25519."""
    ssh_dir = Path.home() / ".ssh"
    for name in ("id_ed25519", "id_ecdsa", "id_rsa"):
        priv = ssh_dir / name
        pub = ssh_dir / f"{name}.pub"
        if priv.is_file() and pub.is_file():
            return priv, pub.read_text(encoding="utf-8").strip()
    ssh_dir.mkdir(parents=True, exist_ok=True)
    os.chmod(ssh_dir, 0o700)
    priv = ssh_dir / "id_ed25519"
    pub = ssh_dir / "id_ed25519.pub"
    subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-f", str(priv), "-N", ""], check=True)
    os.chmod(priv, 0o600)
    return priv, pub.read_text(encoding="utf-8").strip()


def _is_valid_ssh_user(value: str) -> bool:
    return value == "root" or is_valid_linux_user(value)


def _open_control_master(login_user: str, host: str, port: int, control_path: str) -> None:
    if not _is_valid_ssh_user(login_user) or not is_valid_host(host):
        raise ValueError("Invalid SSH login user or host.")
    cmd = [
        "ssh", "-M", "-N", "-f",
        "-o", "ControlPersist=15m",
        *_ssh_base_opts(port, control_path),
        "--", f"{login_user}@{host}",
    ]
    res = subprocess.run(cmd)
    if res.returncode != 0:
        raise RuntimeError(f"Could not connect to {login_user}@{host}:{port}.")


def _close_control_master(login_user: str, host: str, port: int, control_path: str) -> None:
    subprocess.run(
        ["ssh", "-O", "exit", *_ssh_base_opts(port, control_path), "--", f"{login_user}@{host}"],
        capture_output=True,
    )


def _ctl_exec(
    login_user: str,
    host: str,
    port: int,
    control_path: str,
    remote_cmd: str,
    *,
    stdin_text: str | None = None,
    check: bool = True,
) -> subprocess.CompletedProcess:
    wrapped = remote_cmd if login_user == "root" else f"sudo bash -c {shlex.quote(remote_cmd)}"
    return subprocess.run(
        ["ssh", "-o", "BatchMode=yes", *_ssh_base_opts(port, control_path), "--", f"{login_user}@{host}", wrapped],
        input=stdin_text, capture_output=True, text=True, check=check,
    )


def _upload_repo(repo_root: Path, login_user: str, host: str, port: int, control_path: str) -> None:
    with tempfile.TemporaryDirectory(prefix="serverup-upload-") as tmp:
        tarball = Path(tmp) / "serverup.tar.gz"
        _build_repo_tarball(repo_root, tarball)
        extract = "mkdir -p /opt/serverup && rm -rf /opt/serverup/stack /opt/serverup/system /opt/serverup/cli && tar --no-same-owner -xzf - -C /opt/serverup"
        if login_user != "root":
            extract = "sudo mkdir -p /opt/serverup && sudo rm -rf /opt/serverup/stack /opt/serverup/system /opt/serverup/cli && sudo tar --no-same-owner -xzf - -C /opt/serverup"
        with open(tarball, "rb") as fh:
            res = subprocess.run(
                ["ssh", "-o", "BatchMode=yes", *_ssh_base_opts(port, control_path), "--", f"{login_user}@{host}", extract],
                stdin=fh, capture_output=True,
            )
            if res.returncode != 0:
                raise RuntimeError(res.stderr.decode("utf-8", errors="replace").strip() or "Upload failed.")


def _prompt_unix_password() -> str:
    while True:
        pw1 = ui.prompt_text(t("ob_pw_prompt"), secret=True, validator=lambda v: None if len(v) >= 8 else t("ob_pw_short"))
        pw2 = ui.prompt_text(t("ob_pw_confirm"), secret=True)
        if pw1 == pw2:
            return pw1
        ui.warn(t("ob_pw_mismatch"))


def onboard_remote_server(repo_root: Path = REPO_ROOT) -> None:
    cfg = load_user_config()
    ui.intro(t("rem_title"))

    # Step 1: Connection details
    ui.step_header(t("rem_step1"))
    host = ui.prompt_text(t("rem_host_prompt"), validator=lambda v: None if is_valid_host(v) else t("rem_host_err"))
    default_name = f"vps-{len(cfg.get('servers', [])) + 1}"
    name = ui.prompt_text(t("rem_name_prompt"), default=default_name)
    login_user = ui.prompt_text(
        t("rem_init_user_prompt"),
        default="root",
        validator=lambda v: None if _is_valid_ssh_user(v) else t("ob_user_err"),
    )
    admin_user = ui.prompt_text(
        t("rem_user_prompt"),
        default=cfg.get("default_admin", "admin"),
        validator=lambda v: None if is_valid_linux_user(v) else t("ob_user_err"),
    )
    connect_port = int(ui.prompt_text(t("rem_port_prompt"), default="22", validator=lambda v: None if is_valid_port(v) else t("rem_port_err")))
    target_port = connect_port
    if ui.confirm(t("ob_ssh_port_ask"), default=False):
        target_port = int(ui.prompt_text(
            t("ob_ssh_port_prompt"),
            default="2222" if connect_port == 22 else str(connect_port),
            validator=lambda v: None if is_valid_custom_ssh_port(v) else t("ob_ssh_port_err"),
        ))

    auth_mode = ui.select(t("ob_ssh_key_mode"), [
        ("local", t("rem_auth_local"), t("rem_auth_local_hint")),
        ("github", t("ob_ssh_mode_gh"), t("ob_ssh_mode_gh_hint")),
        ("password", t("ob_ssh_mode_pw"), t("ob_ssh_mode_pw_hint")),
    ], default=0) or "local"

    identity_file = ""
    local_pubkey = ""
    gh_user = ""
    unix_pw = ""

    # Step 2: Prepare auth material
    ui.step_header(t("rem_step2"))
    if auth_mode == "local":
        priv, local_pubkey = _find_or_create_local_ssh_key()
        identity_file = str(priv)
        ui.ok(t("rem_local_key_ready", path=f"{priv}.pub"))
    elif auth_mode == "github":
        gh_user = ui.prompt_text(t("rem_gh_prompt"), default=cfg.get("github_user", ""),
                                 validator=lambda v: None if is_valid_github_user(v) else t("rem_gh_err"))
        cfg["github_user"] = gh_user
        with ui.Spinner(t("rem_fetching_keys", gh=gh_user)):
            keys = fetch_github_keys(gh_user)
        if not keys:
            ui.err(t("rem_no_keys", gh=gh_user))
            return
        ui.ok(t("rem_keys_found", count=len(keys), gh=gh_user))
    else:
        ui.warn(t("ob_ssh_pw_warn"))
        unix_pw = _prompt_unix_password()

    cfg["default_admin"] = admin_user
    save_user_config(cfg)

    ui.info(t("rem_root_notice"))
    final_port = connect_port
    with tempfile.TemporaryDirectory(prefix="serverup-ctl-") as ctl_dir:
        control_path = str(Path(ctl_dir) / "init.sock")
        try:
            _open_control_master(login_user, host, connect_port, control_path)
            ui.ok(t("rem_connecting", host=host, port=connect_port))

            with ui.Spinner(t("rem_uploading")):
                _upload_repo(repo_root, login_user, host, connect_port, control_path)

            with ui.Spinner(t("rem_installing")):
                _ctl_exec(login_user, host, connect_port, control_path, "SERVERUP_NO_RUN=1 bash /opt/serverup/install.sh")

            with ui.Spinner(t("rem_provisioning", user=admin_user)):
                if auth_mode == "local":
                    prov_cmd = f"bash /opt/serverup/system/ssh.sh provision {shlex.quote(admin_user)} --key {shlex.quote(local_pubkey)}"
                    _ctl_exec(login_user, host, connect_port, control_path, prov_cmd)
                elif auth_mode == "github":
                    prov_cmd = f"bash /opt/serverup/system/ssh.sh provision {shlex.quote(admin_user)} --github {shlex.quote(gh_user)}"
                    _ctl_exec(login_user, host, connect_port, control_path, prov_cmd)
                else:
                    prov_cmd = f"bash /opt/serverup/system/ssh.sh provision {shlex.quote(admin_user)} --password-stdin --sudo-mode password"
                    _ctl_exec(login_user, host, connect_port, control_path, prov_cmd, stdin_text=unix_pw + "\n")
                    _ctl_exec(login_user, host, connect_port, control_path, "bash /opt/serverup/system/ssh.sh stage-password")

            staged_ssh = (auth_mode == "password") or (target_port != connect_port)
            if target_port != connect_port:
                with ui.Spinner(t("ob_ssh_staging_port", port=target_port)):
                    _ctl_exec(login_user, host, connect_port, control_path,
                              f"bash /opt/serverup/system/ssh.sh stage-port {target_port} {connect_port}")

            remote_now = int(_ctl_exec(login_user, host, connect_port, control_path, "date +%s").stdout.strip())
            since_ts = max(0, remote_now - 5)

            try:
                if auth_mode in ("local", "github"):
                    with ui.Spinner(t("rem_verifying_key", user=admin_user, host=host)):
                        probe_cmd = [
                            "ssh", *_ssh_base_opts(target_port, identity_file=identity_file),
                            "-o", "BatchMode=yes",
                            "-o", "PasswordAuthentication=no",
                            "-o", "KbdInteractiveAuthentication=no",
                            "-o", "PubkeyAuthentication=yes",
                            "--", f"{admin_user}@{host}",
                            'printf "%s\\n" "${SSH_CONNECTION:-}"',
                        ]
                        probe = subprocess.run(probe_cmd, capture_output=True, text=True, timeout=20)
                        parts = probe.stdout.strip().split() if probe.returncode == 0 else []
                        if len(parts) < 2:
                            raise RuntimeError(t("rem_verify_failed", user=admin_user, host=host))
                        c_ip, c_port = parts[0], parts[1]
                        _ctl_exec(
                            login_user, host, connect_port, control_path,
                            f"bash /opt/serverup/system/ssh.sh verify-session {shlex.quote(admin_user)} {shlex.quote(c_ip)} {shlex.quote(c_port)} {since_ts}",
                        )
                    harden_cmd = f"bash /opt/serverup/system/ssh.sh harden {shlex.quote(admin_user)} --auth-mode key --verified"
                else:
                    ui.info(t("rem_pw_verify_hint", user=admin_user, host=host, port=target_port))
                    pw_probe = subprocess.run(["ssh", *_ssh_base_opts(target_port), "--", f"{admin_user}@{host}", "true"])
                    if pw_probe.returncode != 0:
                        raise RuntimeError(t("rem_verify_failed", user=admin_user, host=host))
                    _ctl_exec(
                        login_user, host, connect_port, control_path,
                        f"bash /opt/serverup/system/ssh.sh verify-recent {shlex.quote(admin_user)} {since_ts} --auth-mode password",
                    )
                    harden_cmd = f"bash /opt/serverup/system/ssh.sh harden {shlex.quote(admin_user)} --auth-mode password --verified"
            except Exception:
                if staged_ssh:
                    _ctl_exec(login_user, host, connect_port, control_path, "bash /opt/serverup/system/ssh.sh unstage", check=False)
                raise

            if target_port != connect_port:
                harden_cmd += f" --port {target_port}"
            with ui.Spinner(t("rem_hardening_ssh")):
                _ctl_exec(login_user, host, connect_port, control_path, harden_cmd)
            final_port = target_port
        finally:
            _close_control_master(login_user, host, connect_port, control_path)

    # Step 3-4: Hand over TTY directly to interactive serverup onboarding on the new VPS
    ui.info(t("rem_handoff", host=host))
    lang = get_lang()
    subprocess.run([
        "ssh", "-t", *_ssh_base_opts(final_port, identity_file=identity_file),
        "--", f"{admin_user}@{host}",
        f"sudo serverup --lang {shlex.quote(lang)} --onboard --user {shlex.quote(admin_user)}",
    ])

    domain = ""
    remote_dom_cmd = (
        "DATA_DIR=$(sed -n 's/^SERVERUP_DATA_DIR=//p' /etc/serverup/server.conf 2>/dev/null | tail -n 1); "
        "DATA_DIR=${DATA_DIR:-/opt/serverup}; "
        "sudo sed -n 's/^SERVER_DOMAIN=//p' \"$DATA_DIR/.env\" /opt/serverup/.env 2>/dev/null | tail -n 1"
    )
    probe_dom = subprocess.run(
        ["ssh", *_ssh_base_opts(final_port, identity_file=identity_file), "-o", "BatchMode=yes", "--", f"{admin_user}@{host}", remote_dom_cmd],
        capture_output=True, text=True,
    )
    if probe_dom.returncode == 0:
        domain = probe_dom.stdout.strip().strip("'\"")

    cfg = load_user_config()
    upsert_server(cfg, name=name, host=host, user=admin_user, port=final_port, domain=domain)
    save_user_config(cfg)
    ui.outro(t("rem_saved", name=name))


def add_existing_server() -> None:
    """Save an already-configured VPS into the local fleet list without re-onboarding."""
    cfg = load_user_config()
    host = ui.prompt_text(t("rem_host_prompt"), validator=lambda v: None if is_valid_host(v) else t("rem_host_err"))
    default_name = f"vps-{len(cfg.get('servers', [])) + 1}"
    name = ui.prompt_text(t("rem_name_prompt"), default=default_name)
    user = ui.prompt_text(
        t("rem_user_prompt"),
        default=cfg.get("default_admin", "admin"),
        validator=lambda v: None if (v == "root" or is_valid_linux_user(v)) else t("ob_user_err"),
    )
    port = int(ui.prompt_text(t("rem_port_prompt"), default="22", validator=lambda v: None if is_valid_port(v) else t("rem_port_err")))
    domain = ui.prompt_text(
        t("rem_domain_opt"),
        default="",
        validator=lambda v: None if (not v or is_valid_domain(v)) else t("dom_err"),
    )
    upsert_server(cfg, name=name, host=host, user=user, port=port, domain=domain)
    save_user_config(cfg)
    ui.ok(t("rem_saved", name=name))


def _edit_remote_server(srv: dict) -> dict:
    cfg = load_user_config()
    old_name = srv["name"]
    new_name = ui.prompt_text(t("rem_name_prompt"), default=old_name)
    new_host = ui.prompt_text(t("rem_host_prompt"), default=srv["host"], validator=lambda v: None if is_valid_host(v) else t("rem_host_err"))
    new_user = ui.prompt_text(
        t("rem_user_prompt"),
        default=srv.get("user", "admin"),
        validator=lambda v: None if _is_valid_ssh_user(v) else t("ob_user_err"),
    )
    new_port = int(ui.prompt_text(t("rem_port_prompt"), default=str(srv.get("port", 22)), validator=lambda v: None if is_valid_port(v) else t("rem_port_err")))
    new_dom = ui.prompt_text(t("rem_domain_opt"), default=str(srv.get("domain", "")),
                             validator=lambda v: None if (not v or is_valid_domain(v)) else t("dom_err"))
    cfg["servers"] = [s for s in cfg.get("servers", []) if s.get("name") != old_name]
    upsert_server(cfg, name=new_name, host=new_host, user=new_user, port=new_port, domain=new_dom, engine=str(srv.get("engine", "")))
    save_user_config(cfg)
    ui.ok(t("rem_updated", name=new_name))
    return {"name": new_name, "host": new_host, "user": new_user, "port": new_port, "domain": new_dom}


def _open_ssh_tunnel(user: str, host: str, ssh_port: int) -> None:
    port_pick = ui.select(t("rem_tunnel_prompt"), [
        ("3001", "Openship (127.0.0.1:3001)"),
        ("3000", "Dokploy (127.0.0.1:3000)"),
        ("8000", "Coolify (127.0.0.1:8000)"),
        ("6768", "Orca Server (127.0.0.1:6768)"),
        ("6767", "Paseo Web / Daemon (127.0.0.1:6767)"),
        ("3080", "CloudCLI Web IDE (127.0.0.1:3080)"),
        ("3773", "T3 Code (127.0.0.1:3773)"),
        ("4096", "OpenCode (127.0.0.1:4096)"),
        ("18789", "OpenClaw (127.0.0.1:18789)"),
        ("custom", t("rem_tunnel_custom")),
        ("back", t("back")),
    ], allow_cancel=True)
    if port_pick in (None, "back"):
        return
    if port_pick == "custom":
        port_pick = ui.prompt_text(t("rem_port_prompt"), validator=lambda v: None if is_valid_port(v) else t("rem_port_err"))
    if not _is_valid_ssh_user(user) or not is_valid_host(host):
        raise ValueError("Invalid saved SSH user or host.")
    p = int(port_pick)
    ui.info(t("rem_tunnel_open", port=p))
    subprocess.run(["ssh", "-N", "-L", f"{p}:127.0.0.1:{p}", "-p", str(ssh_port), "--", f"{user}@{host}"])


def open_remote_server(srv: dict) -> None:
    while True:
        name = srv["name"]
        host = str(srv["host"])
        user = str(srv.get("user", "admin"))
        port = int(srv.get("port", 22))
        if not _is_valid_ssh_user(user) or not is_valid_host(host) or not is_valid_port(str(port)):
            raise ValueError("Invalid saved server connection parameters.")
        lang = get_lang()

        choice = ui.select(t("rem_open_menu", name=name), [
            ("panel", t("rem_open_panel", name=name)),
            ("ssh", t("rem_open_ssh", user=user, host=host)),
            ("status", t("rem_act_status")),
            ("doctor", t("rem_act_doctor")),
            ("tunnel", t("rem_act_tunnel")),
            ("update", t("rem_act_update")),
            ("ship", t("pc_ship_image")),
            ("edit", t("rem_act_edit")),
            ("back", t("back")),
        ], allow_cancel=True)
        if choice in (None, "back"):
            return
        if choice == "panel":
            subprocess.run(["ssh", "-t", "-p", str(port), "--", f"{user}@{host}", f"sudo serverup --lang {shlex.quote(lang)} --server"])
        elif choice == "ssh":
            subprocess.run(["ssh", "-p", str(port), "--", f"{user}@{host}"])
        elif choice == "status":
            subprocess.run(["ssh", "-t", "-p", str(port), "--", f"{user}@{host}", f"sudo serverup --lang {shlex.quote(lang)} status"])
            ui.pause()
        elif choice == "doctor":
            subprocess.run(["ssh", "-t", "-p", str(port), "--", f"{user}@{host}", f"sudo serverup --lang {shlex.quote(lang)} doctor"])
            ui.pause()
        elif choice == "tunnel":
            _open_ssh_tunnel(user, host, port)
        elif choice == "update":
            subprocess.run(["ssh", "-t", "-p", str(port), "--", f"{user}@{host}", f"sudo serverup --lang {shlex.quote(lang)} update"])
            ui.pause()
        elif choice == "ship":
            action_ship_local_image(default_target=f"{user}@{host}", port=port)
            ui.pause()
        elif choice == "edit":
            srv = _edit_remote_server(srv)


def pc_settings_menu(repo_root: Path = REPO_ROOT) -> None:
    while True:
        cfg = load_user_config()
        lang_label = "Русский" if get_lang() == "ru" else "English"
        gh_label = cfg.get("github_user") or "—"
        choice = ui.select(t("pc_settings_title"), [
            ("update", t("pc_self_update")),
            ("lang", t("pc_change_lang", lang=lang_label)),
            ("gh", t("pc_change_gh", gh=gh_label)),
            ("rm", t("pc_remove_server")),
            ("back", t("back")),
        ], allow_cancel=True)
        if choice in (None, "back"):
            return
        if choice == "update":
            action_self_update(repo_root)
            ui.pause()
        elif choice == "lang":
            new_lang = ui.select(t("lang_prompt"), [("en", "English"), ("ru", "Русский")])
            if new_lang:
                set_lang(new_lang)
                cfg["lang"] = new_lang
                save_user_config(cfg)
        elif choice == "gh":
            gh = ui.prompt_text(t("rem_gh_prompt"), default=cfg.get("github_user", ""),
                                validator=lambda v: None if (not v or is_valid_github_user(v)) else t("rem_gh_err"))
            cfg["github_user"] = gh
            save_user_config(cfg)
        elif choice == "rm":
            servers = cfg.get("servers", [])
            if not servers:
                ui.info(t("pc_no_servers_remove"))
                continue
            opts = [(s["name"], f"{s['name']} ({s['host']})") for s in servers] + [("__back__", t("back"))]
            pick = ui.select(t("pc_remove_server"), opts, allow_cancel=True)
            if pick and pick != "__back__":
                cfg["servers"] = [s for s in servers if s["name"] != pick]
                save_user_config(cfg)
                ui.ok(t("pc_server_removed", name=pick))


def run_pc_dashboard(repo_root: Path = REPO_ROOT, local_onboard_cb=None) -> int:
    while True:
        cfg = load_user_config()
        servers = cfg.get("servers", [])
        ui.intro(t("pc_title"), clear=True)
        if servers:
            ui.info(t("pc_servers_heading"))
            for s in servers:
                dom = s.get("domain") or ("без домена" if get_lang() == "ru" else "no domain")
                ui.info(f"  {ui.paint('◆', ui.C.CYAN)} {s['name']:<14} {s['host']:<16} {ui.paint(dom, ui.C.DIM)}")
        else:
            ui.dim(t("pc_no_servers"))
        print(ui.bar())

        opts: list[tuple[str, str]] = [
            ("new", t("pc_new_server")),
            ("add", t("pc_add_existing")),
        ]
        for i, s in enumerate(servers):
            opts.append((f"srv:{i}", t("pc_open_server", name=s["name"], host=s["host"])))
        if os.uname().sysname == "Linux" and local_onboard_cb is not None:
            opts.append(("local", t("pc_local_server")))
        opts.extend([
            ("gh", t("pc_check_gh_keys")),
            ("ship", t("pc_ship_image")),
            ("settings", t("pc_settings")),
            ("exit", t("exit")),
        ])

        choice = ui.select(t("pc_action_prompt"), opts, allow_cancel=True)
        if choice in (None, "exit"):
            return 0
        try:
            if choice == "new":
                onboard_remote_server(repo_root)
                ui.pause()
            elif choice == "add":
                add_existing_server()
                ui.pause()
            elif choice.startswith("srv:"):
                idx = int(choice.split(":", 1)[1])
                open_remote_server(servers[idx])
            elif choice == "local" and local_onboard_cb is not None:
                local_onboard_cb()
                ui.pause()
            elif choice == "gh":
                action_check_github_keys()
                ui.pause()
            elif choice == "ship":
                action_ship_local_image()
                ui.pause()
            elif choice == "settings":
                pc_settings_menu(repo_root)
        except KeyboardInterrupt:
            ui.warn(t("cancel"))
        except Exception as exc:
            ui.error_box(t("err_title"), str(exc))
            ui.pause()
