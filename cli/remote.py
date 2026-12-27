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
from cli.menus import action_check_github_keys, action_ship_local_image
from cli.i18n import get_lang, set_lang, t
from cli.state import (
    REPO_ROOT,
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
    "projects", "reports", "__pycache__", "openspec", "CONSTRAINTS.md", "GLOSSARY.md",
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


def _ssh_base_opts(port: int, control_path: str | None = None) -> list[str]:
    opts = [
        "-p", str(port),
        "-o", "StrictHostKeyChecking=accept-new",
        "-o", "ConnectTimeout=12",
        "-o", "ServerAliveInterval=15",
    ]
    if control_path:
        opts += ["-o", f"ControlPath={control_path}"]
    return opts


def _open_root_control_master(host: str, port: int, control_path: str) -> None:
    """Open a single OpenSSH ControlMaster connection so root password is asked at most once."""
    cmd = [
        "ssh", "-M", "-N", "-f",
        "-o", "ControlPersist=15m",
        *_ssh_base_opts(port, control_path),
        f"root@{host}",
    ]
    res = subprocess.run(cmd)
    if res.returncode != 0:
        raise RuntimeError(f"Could not connect to root@{host}:{port}.")


def _close_control_master(host: str, port: int, control_path: str) -> None:
    subprocess.run(
        ["ssh", "-O", "exit", *_ssh_base_opts(port, control_path), f"root@{host}"],
        capture_output=True,
    )


def _root_exec(host: str, port: int, control_path: str, remote_cmd: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["ssh", "-o", "BatchMode=yes", *_ssh_base_opts(port, control_path), f"root@{host}", remote_cmd],
        capture_output=True, text=True, check=True,
    )


def _upload_repo(repo_root: Path, host: str, port: int, control_path: str) -> None:
    with tempfile.TemporaryDirectory(prefix="serverup-upload-") as tmp:
        tarball = Path(tmp) / "serverup.tar.gz"
        _build_repo_tarball(repo_root, tarball)
        with open(tarball, "rb") as fh:
            res = subprocess.run(
                [
                    "ssh", "-o", "BatchMode=yes", *_ssh_base_opts(port, control_path),
                    f"root@{host}",
                    "mkdir -p /opt/serverup && tar --no-same-owner -xzf - -C /opt/serverup",
                ],
                stdin=fh, capture_output=True,
            )
            if res.returncode != 0:
                raise RuntimeError(res.stderr.decode("utf-8", errors="replace").strip() or "Upload failed.")


def onboard_remote_server(repo_root: Path = REPO_ROOT) -> None:
    cfg = load_user_config()
    ui.intro(t("rem_title"))

    # Step 1: Connection details
    ui.step_header(t("rem_step1"))
    host = ui.prompt_text(t("rem_host_prompt"), validator=lambda v: None if is_valid_host(v) else t("rem_host_err"))
    default_name = f"vps-{len(cfg.get('servers', [])) + 1}"
    name = ui.prompt_text(t("rem_name_prompt"), default=default_name)
    admin_user = ui.prompt_text(t("rem_user_prompt"), default=cfg.get("default_admin", "admin"),
                                validator=lambda v: None if is_valid_linux_user(v) else "Invalid username.")
    port_str = ui.prompt_text(t("rem_port_prompt"), default="22",
                              validator=lambda v: None if is_valid_port(v) else t("rem_port_err"))
    port = int(port_str)
    gh_user = ui.prompt_text(t("rem_gh_prompt"), default=cfg.get("github_user", ""),
                             validator=lambda v: None if is_valid_github_user(v) else t("rem_gh_err"))

    cfg["github_user"] = gh_user
    cfg["default_admin"] = admin_user
    save_user_config(cfg)

    # Step 2: Verify GitHub keys + SSH bootstrap via ControlMaster
    ui.step_header(t("rem_step2"))
    try:
        with ui.Spinner(t("rem_fetching_keys", gh=gh_user)):
            keys = fetch_github_keys(gh_user)
    except Exception as exc:
        ui.err(str(exc))
        return
    if not keys:
        ui.err(t("rem_no_keys", gh=gh_user))
        return
    ui.ok(t("rem_keys_found", count=len(keys), gh=gh_user))

    ui.info(t("rem_root_notice"))
    with tempfile.TemporaryDirectory(prefix="serverup-ctl-") as ctl_dir:
        control_path = str(Path(ctl_dir) / "root.sock")
        try:
            _open_root_control_master(host, port, control_path)
            ui.ok(t("rem_connecting", host=host, port=port))

            with ui.Spinner(t("rem_uploading")):
                _upload_repo(repo_root, host, port, control_path)

            with ui.Spinner(t("rem_installing")):
                _root_exec(host, port, control_path, "bash /opt/serverup/install.sh")

            with ui.Spinner(t("rem_provisioning", user=admin_user)):
                _root_exec(
                    host, port, control_path,
                    f"bash /opt/serverup/system/ssh.sh provision {shlex.quote(admin_user)} --github {shlex.quote(gh_user)}",
                )

            # Prove fresh key-only SSH login as admin_user AND confirm Accepted publickey in server logs
            remote_now = int(_root_exec(host, port, control_path, "date +%s").stdout.strip())
            since_ts = max(0, remote_now - 5)
            with ui.Spinner(t("rem_verifying_key", user=admin_user, host=host)):
                probe = subprocess.run(
                    [
                        "ssh", "-p", str(port),
                        "-o", "BatchMode=yes",
                        "-o", "PasswordAuthentication=no",
                        "-o", "KbdInteractiveAuthentication=no",
                        "-o", "PubkeyAuthentication=yes",
                        "-o", "StrictHostKeyChecking=accept-new",
                        "-o", "ConnectTimeout=12",
                        f"{admin_user}@{host}",
                        'printf "%s\n" "${SSH_CONNECTION:-}"',
                    ],
                    capture_output=True, text=True, timeout=20,
                )
                if probe.returncode != 0:
                    raise RuntimeError(t("rem_verify_failed", user=admin_user, host=host))
                parts = probe.stdout.strip().split()
                if len(parts) < 2:
                    raise RuntimeError(t("rem_verify_failed", user=admin_user, host=host))
                c_ip, c_port = parts[0], parts[1]
                _root_exec(
                    host, port, control_path,
                    f"bash /opt/serverup/system/ssh.sh verify-session {shlex.quote(admin_user)} {shlex.quote(c_ip)} {shlex.quote(c_port)} {since_ts}",
                )

            with ui.Spinner(t("rem_hardening_ssh")):
                _root_exec(
                    host, port, control_path,
                    f"bash /opt/serverup/system/ssh.sh harden {shlex.quote(admin_user)} --verified",
                )
        finally:
            _close_control_master(host, port, control_path)

    # Step 3-4: Hand over TTY directly to interactive serverup onboarding on the new VPS
    ui.info(t("rem_handoff", host=host))
    lang = get_lang()
    subprocess.run(
        [
            "ssh", "-t", "-p", str(port),
            "-o", "StrictHostKeyChecking=accept-new",
            f"{admin_user}@{host}",
            f"sudo serverup --lang {shlex.quote(lang)} --onboard --user {shlex.quote(admin_user)}",
        ],
    )

    # Read back final domain from DATA_DIR/.env (via /etc/serverup/server.conf or /opt/serverup fallback)
    domain = ""
    remote_dom_cmd = (
        "DATA_DIR=$(sed -n 's/^SERVERUP_DATA_DIR=//p' /etc/serverup/server.conf 2>/dev/null | tail -n 1); "
        "DATA_DIR=${DATA_DIR:-/opt/serverup}; "
        "sudo sed -n 's/^SERVER_DOMAIN=//p' \"$DATA_DIR/.env\" /opt/serverup/.env 2>/dev/null | tail -n 1"
    )
    probe_dom = subprocess.run(
        [
            "ssh", "-p", str(port), "-o", "BatchMode=yes", "-o", "ConnectTimeout=8",
            f"{admin_user}@{host}",
            remote_dom_cmd,
        ],
        capture_output=True, text=True,
    )
    if probe_dom.returncode == 0:
        domain = probe_dom.stdout.strip().strip("'\"")

    cfg = load_user_config()
    upsert_server(cfg, name=name, host=host, user=admin_user, port=port, domain=domain)
    save_user_config(cfg)
    ui.outro(t("rem_saved", name=name))


def open_remote_server(srv: dict) -> None:
    name = srv["name"]
    host = srv["host"]
    user = srv.get("user", "admin")
    port = int(srv.get("port", 22))
    lang = get_lang()

    choice = ui.select(t("rem_open_menu", name=name), [
        ("panel", t("rem_open_panel", name=name)),
        ("ssh", t("rem_open_ssh", user=user, host=host)),
        ("ship", t("pc_ship_image")),
        ("back", t("back")),
    ], allow_cancel=True)

    if choice == "panel":
        subprocess.run(["ssh", "-t", "-p", str(port), f"{user}@{host}", f"sudo serverup --lang {shlex.quote(lang)} --server"])
    elif choice == "ssh":
        subprocess.run(["ssh", "-p", str(port), f"{user}@{host}"])
    elif choice == "ship":
        action_ship_local_image(default_target=f"{user}@{host}", port=port)


def pc_settings_menu() -> None:
    while True:
        cfg = load_user_config()
        lang_label = "Русский" if get_lang() == "ru" else "English"
        gh_label = cfg.get("github_user") or "—"
        choice = ui.select(t("pc_settings_title"), [
            ("lang", t("pc_change_lang", lang=lang_label)),
            ("gh", t("pc_change_gh", gh=gh_label)),
            ("rm", t("pc_remove_server")),
            ("back", t("back")),
        ], allow_cancel=True)
        if choice in (None, "back"):
            return
        if choice == "lang":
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
                ui.info(f"  {ui.paint('●', ui.C.GREEN)} {s['name']:<14} {s['host']:<16} {ui.paint(dom, ui.C.DIM)}")
        else:
            ui.dim(t("pc_no_servers"))
        print(ui.bar())

        opts: list[tuple[str, str]] = [("new", t("pc_new_server"))]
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
                pc_settings_menu()
        except KeyboardInterrupt:
            ui.warn(t("cancel"))
        except Exception as exc:
            ui.error_box(t("err_title"), str(exc))
            ui.pause()
