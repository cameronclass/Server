"""Interactive Day-2 menus & host tools: hosting platform, features, health, settings & ship."""

from __future__ import annotations

import os
from pathlib import Path
import re
import shutil
import socket
import subprocess
import tempfile

from cli import VERSION, ui
from cli.actions import (
    _data_env,
    fetch_github_keys,
    generate_redacted_report,
    require_root,
    run_cmd,
    run_docker_hygiene,
    run_doctor,
    show_access_card,
)
from cli.agents import apply_ai_setup, prompt_ai_selection
from cli.catalog import is_valid_git_ref
from cli.engines import (
    _detect_ssh_client_ipv4,
    action_switch_engine_menu,
    enable_temp_panel_window,
    openship_change_domain,
    openship_reset_password,
    revoke_temp_panel_window,
    update_active_engine,
)
from cli.i18n import set_lang, t
from cli.security import action_security_menu
from cli.state import (
    REPO_ROOT,
    atomic_write_text,
    get_deploy_engine,
    get_security_settings,
    get_server_user,
    get_user_home,
    is_server_configured,
    load_server_state,
    load_user_config,
    read_env,
    resolve_data_dir,
    save_server_state,
    save_user_config,
    set_env_vars,
)
from cli.sysinfo import run_benchmark
from cli.tailscale import action_tailscale_menu

DEFAULT_REPO_URL = "https://github.com/cameronclass/Server.git"


def install_tailscale(*, ssh: bool = False) -> bool:
    if not require_root():
        return False
    if not shutil.which("tailscale"):
        with tempfile.NamedTemporaryFile(prefix="ts-install-", suffix=".sh", delete=False) as tf:
            installer = tf.name
        try:
            run_cmd(["curl", "-fsSL", "--proto", "=https", "--tlsv1.2", "--connect-timeout", "10", "--max-time", "60",
                     "https://tailscale.com/install.sh", "-o", installer], capture=True)
            run_cmd(["sh", installer])
        finally:
            Path(installer).unlink(missing_ok=True)
    cmd = ["tailscale", "up", "--ssh"] if ssh else ["tailscale", "up"]
    res = run_cmd(cmd, check=False)
    return res.returncode == 0


_LYNIS_NOISE_CODES = (
    "[LYNIS]",
    "[DEB-0810]",
    "[DEB-0811]",
    "[BOOT-5122]",
    "[AUTH-9262]",
    "[AUTH-9282]",
    "[AUTH-9286]",
)


def _is_crowdsec_active() -> bool:
    try:
        return all(
            subprocess.run(["systemctl", "is-active", "--quiet", unit], capture_output=True, timeout=4).returncode == 0
            for unit in ("crowdsec", "crowdsec-firewall-bouncer")
        )
    except (OSError, subprocess.SubprocessError):
        return False


def parse_lynis_summary(
    stdout: str,
    report_path: Path = Path("/var/log/lynis-report.dat"),
    *,
    crowdsec_active: bool = False,
) -> tuple[str, list[str]]:
    """Extract Lynis Hardening Index and prioritized actionable findings (filtering known VPS noise)."""
    score = ""
    m = re.search(r"Hardening index\s*:\s*(\d+)", stdout)
    if m:
        score = m.group(1)
    elif report_path.is_file():
        m2 = re.search(r"^hardening_index=(\d+)", report_path.read_text(encoding="utf-8", errors="ignore"), re.MULTILINE)
        if m2:
            score = m2.group(1)
    warnings: list[str] = []
    suggestions: list[str] = []
    for raw in stdout.splitlines():
        line = raw.strip()
        if len(line) <= 4 or not (line.startswith("* ") or line.startswith("! ")):
            continue
        item = line[2:].strip()
        if any(code in item for code in _LYNIS_NOISE_CODES):
            continue
        if crowdsec_active and "[DEB-0880]" in item:
            continue
        if line.startswith("! "):
            warnings.append(item)
        else:
            suggestions.append(item)
    return score, [*warnings, *suggestions][:8]


def action_security_audit() -> None:
    if not require_root():
        return
    if not shutil.which("lynis"):
        with ui.Spinner(t("lynis_installing")):
            env = dict(os.environ, DEBIAN_FRONTEND="noninteractive")
            run_cmd(["apt-get", "-o", "DPkg::Lock::Timeout=120", "update", "-y"], capture=True, env=env)
            run_cmd(["apt-get", "-o", "DPkg::Lock::Timeout=120", "install", "-y", "lynis"], capture=True, env=env)
    with ui.Spinner(t("lynis_running")):
        res = run_cmd(["lynis", "audit", "system", "--quick", "--no-colors"], check=False, capture=True)
    crowdsec_on = _is_crowdsec_active()
    score, suggestions = parse_lynis_summary(res.stdout, crowdsec_active=crowdsec_on)
    lines = [t("lynis_score", score=score or "?"), t("lynis_vps_norm")]
    if crowdsec_on:
        lines.append(t("lynis_crowdsec_note"))
    if suggestions:
        lines.extend(["", t("lynis_suggestions"), *(f"  · {item}" for item in suggestions)])
    else:
        lines.append(t("lynis_clean"))
    lines.extend(["", t("lynis_report_path")])
    ui.note_box(t("lynis_title"), lines)


def action_benchmark() -> None:
    choice = ui.select(t("bench_prompt"), [
        ("quick", t("bench_quick_title"), t("bench_quick_hint")),
        ("full", t("bench_full_title"), t("bench_full_hint")),
        ("back", t("back")),
    ], default=0, allow_cancel=True)
    if choice not in ("quick", "full"):
        return
    ui.step_header(t("bench_running"))
    ui.ok(t("bench_done")) if run_benchmark(choice) == 0 else ui.warn(t("bench_failed"))


def action_install_shell(repo_root: Path = REPO_ROOT, data_dir: Path | None = None) -> None:
    if not require_root():
        return
    d_dir = data_dir or resolve_data_dir(repo_root)
    user = get_server_user(d_dir)
    if not user:
        ui.err(t("ai_no_user"))
        return
    style = ui.select(t("ob_shell_style_prompt", glyph="\uf07c"), [
        ("nerd", t("ob_shell_nerd_title"), t("ob_shell_nerd_hint")),
        ("plain", t("ob_shell_plain_title"), t("ob_shell_plain_hint")),
    ], default=0) or "nerd"
    want_motd = ui.confirm(t("ob_shell_motd_ask"), default=True)
    cmd = ["bash", str(repo_root / "system/shell.sh"), user, "--style", style, "--motd" if want_motd else "--no-motd"]
    with ui.Spinner(t("ob_step_shell")):
        run_cmd(cmd, cwd=repo_root, capture=True)
    st = load_server_state(d_dir)
    st["shell"] = True
    st["shell_style"] = style
    st["motd_enabled"] = want_motd
    save_server_state(d_dir, st, user=user)
    if style == "nerd":
        ui.dim(t("card_font_tip"))


def _read_repo_version(repo_root: Path) -> str:
    init_file = repo_root / "cli" / "__init__.py"
    if init_file.is_file():
        m = re.search(r'VERSION\s*=\s*["\']([^"\']+)["\']', init_file.read_text(encoding="utf-8", errors="ignore"))
        if m:
            return m.group(1)
    return VERSION


def _apply_post_update_hardening(
    repo_root: Path,
    data_dir: Path,
    *,
    sshd_config_path: Path = Path("/etc/ssh/sshd_config"),
) -> bool:
    """Apply updated OS hardening and safely refresh serverup-managed SSH directives on a configured VPS."""
    harden_sh = repo_root / "system/harden.sh"
    if not harden_sh.is_file():
        return False
    user = get_server_user(data_dir)
    run_env = _data_env(data_dir)
    if user:
        run_env["SERVERUP_USER"] = user

    with ui.Spinner(t("set_update_apply_os")):
        run_cmd(["bash", str(harden_sh)], cwd=repo_root, capture=True, env=run_env)

    ssh_sh = repo_root / "system/ssh.sh"
    if user and ssh_sh.is_file() and sshd_config_path.is_file():
        cfg_text = sshd_config_path.read_text(encoding="utf-8", errors="ignore")
        block_match = re.search(
            r"# BEGIN server(?:up|-template) hardening\n(.*?)# END server(?:up|-template) hardening",
            cfg_text,
            re.DOTALL,
        )
        if block_match:
            sec = get_security_settings(data_dir)
            auth_mode = str(sec.get("ssh_auth_mode") or "key")
            ssh_port = int(sec.get("ssh_port") or 0)
            ts_only = bool(sec.get("ssh_tailscale_only"))
            block = block_match.group(1)
            if re.search(r"^\s*PasswordAuthentication\s+yes\b", block, re.MULTILINE | re.IGNORECASE):
                auth_mode = "password"
            if ssh_port == 0:
                pm = re.search(r"^\s*Port\s+(\d+)\b", block, re.MULTILINE | re.IGNORECASE)
                if pm:
                    ssh_port = int(pm.group(1))
            harden_cmd = ["bash", str(ssh_sh), "harden", user, "--auth-mode", auth_mode, "--verified"]
            if ssh_port > 0:
                harden_cmd.extend(["--port", str(ssh_port)])
            if ts_only:
                harden_cmd.append("--tailscale-only")
            try:
                with ui.Spinner(t("set_update_apply_ssh")):
                    run_cmd(harden_cmd, cwd=repo_root, capture=True)
            except Exception as exc:
                ui.warn(t("set_update_ssh_skipped", err=str(exc)))
    return True


def action_self_update(
    repo_root: Path = REPO_ROOT,
    target_ref: str = "",
    *,
    apply_system: bool = True,
) -> int:
    """Update code in /opt/serverup or ~/.serverup and re-apply host security hardening on configured VPS."""
    needs_root = str(repo_root).startswith("/opt/") or not os.access(repo_root, os.W_OK)
    if needs_root and not require_root():
        return 1

    repo_url = os.environ.get("SERVERUP_REPO_URL", DEFAULT_REPO_URL)
    pinned = (target_ref or os.environ.get("SERVERUP_VERSION", "")).strip()
    ref = pinned or os.environ.get("SERVERUP_BRANCH", "main").strip() or "main"
    if not is_valid_git_ref(ref):
        ui.err(t("set_bad_ref", ref=ref))
        return 1

    old_ver = _read_repo_version(repo_root)
    code_items = (
        "cli", "system", "stack", "compose.yml", ".env.example", "install.sh",
        "README.md", "README.ru.md", "ADR.md", "CHANGELOG.md", "CONTRIBUTING.md", "LICENSE",
    )

    with ui.Spinner(t("set_update")):
        if (repo_root / ".git").is_dir():
            dirty = run_cmd(
                ["git", "-C", str(repo_root), "-c", "core.fileMode=false", "status", "--porcelain", "--untracked-files=no"],
                check=False, capture=True,
            )
            if dirty and dirty.returncode == 0 and (dirty.stdout or "").strip():
                raise RuntimeError(t("set_dirty_tree"))
            run_cmd(["git", "-C", str(repo_root), "-c", "core.fileMode=false", "fetch", "--depth", "1", "origin", ref], capture=True)
            if pinned or ref.startswith("v"):
                run_cmd(["git", "-C", str(repo_root), "-c", "core.fileMode=false", "checkout", "--detach", "FETCH_HEAD"], capture=True)
            else:
                run_cmd(["git", "-C", str(repo_root), "-c", "core.fileMode=false", "checkout", "-B", ref, "FETCH_HEAD"], capture=True)
        else:
            with tempfile.TemporaryDirectory(prefix="serverup-upd-") as tmp:
                stage, backup = Path(tmp) / "src", Path(tmp) / "backup"
                backup.mkdir()
                run_cmd(["git", "clone", "--depth", "1", "--branch", ref, repo_url, str(stage)], capture=True)
                swapped: list[str] = []
                try:
                    for item in code_items:
                        src, dst = stage / item, repo_root / item
                        if not src.exists():
                            continue
                        if dst.exists():
                            shutil.move(str(dst), str(backup / item))
                        swapped.append(item)
                        if src.is_dir():
                            shutil.copytree(src, dst)
                        else:
                            shutil.copy2(src, dst)
                except Exception:
                    for item in reversed(swapped):
                        dst, old = repo_root / item, backup / item
                        if dst.is_dir():
                            shutil.rmtree(dst, ignore_errors=True)
                        elif dst.exists():
                            dst.unlink(missing_ok=True)
                        if old.exists():
                            shutil.move(str(old), str(dst))
                    raise

        for sh_file in [*repo_root.glob("install.sh"), *(repo_root / "system").glob("*.sh")]:
            sh_file.chmod(0o755)
        if (repo_root / "cli/main.py").is_file():
            (repo_root / "cli/main.py").chmod(0o755)

    new_ver = _read_repo_version(repo_root)
    ui.ok(t("set_updated_ver", old=old_ver, new=new_ver) if new_ver != old_ver else t("set_updated"))

    if apply_system and os.geteuid() == 0:
        data_dir = resolve_data_dir(repo_root)
        if is_server_configured(data_dir) and _apply_post_update_hardening(repo_root, data_dir):
            ui.ok(t("set_update_full_done"))
            if Path("/var/run/reboot-required").is_file():
                ui.warn(t("reboot_needed"))
    return 0


def action_change_timezone(data_dir: Path = REPO_ROOT) -> None:
    if not require_root():
        return
    user = get_server_user(data_dir)
    cur = read_env(data_dir / ".env").get("TZ") or "UTC"
    tz = ui.prompt_text(t("set_tz_prompt"), default=cur, validator=lambda v: None if re.fullmatch(r"[A-Za-z0-9_/+.-]{2,64}", v) else "Invalid timezone.")
    run_cmd(["timedatectl", "set-timezone", tz], check=False, capture=True)
    if (data_dir / ".env").is_file():
        set_env_vars(data_dir / ".env", {"TZ": tz}, user=user)
    ui.ok(t("set_tz_done", tz=tz))


def action_git_deploy_key(data_dir: Path = REPO_ROOT) -> None:
    key_name = ui.prompt_text("Deploy key name", default="serverup", validator=lambda v: None if re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}", v) else "Invalid key name.")
    user = get_server_user(data_dir)
    user_home = get_user_home(user) if user else None
    comment = f"serverup-{key_name}-{socket.gethostname()}"

    if os.geteuid() == 0 and user and user_home:
        script = (
            'set -euo pipefail; '
            'ssh_dir="$HOME/.ssh"; '
            '[ ! -L "$ssh_dir" ] || { echo "Refusing symlink: $ssh_dir" >&2; exit 1; }; '
            'mkdir -p "$ssh_dir" && chmod 700 "$ssh_dir"; '
            'key="$ssh_dir/$1"; pub="${key}.pub"; '
            '[ ! -L "$key" ] && [ ! -L "$pub" ] || { echo "Refusing symlink: $key" >&2; exit 1; }; '
            'if [ ! -e "$key" ]; then ssh-keygen -q -t ed25519 -C "$2" -f "$key" -N ""; chmod 600 "$key"; fi; '
            'ssh-keygen -y -P "" -f "$key" > "${pub}.tmp" && chmod 644 "${pub}.tmp" && mv "${pub}.tmp" "$pub"; '
            'cat "$pub"'
        )
        res = run_cmd([
            "runuser", "-u", user, "--", "env", "-i",
            f"HOME={user_home}", f"USER={user}", "PATH=/usr/local/bin:/usr/bin:/bin",
            "bash", "-c", script, "--", key_name, comment,
        ], capture=True)
        pub = res.stdout.strip()
    else:
        ssh_dir = (user_home or Path.home()) / ".ssh"
        if ssh_dir.is_symlink():
            ui.err(f"Refusing symlink: {ssh_dir}")
            return
        ssh_dir.mkdir(parents=True, exist_ok=True)
        os.chmod(ssh_dir, 0o700)
        key_path, pub_path = ssh_dir / key_name, ssh_dir / f"{key_name}.pub"
        if key_path.is_symlink() or pub_path.is_symlink():
            ui.err(f"Refusing symlink: {key_path}")
            return
        if not key_path.exists():
            run_cmd(["ssh-keygen", "-t", "ed25519", "-C", comment, "-f", str(key_path), "-N", ""], capture=True)
            os.chmod(key_path, 0o600)
        pub = subprocess.check_output(["ssh-keygen", "-y", "-P", "", "-f", str(key_path)], text=True).strip()
        atomic_write_text(pub_path, pub + "\n", mode=0o644, chown_owner=False)
    ui.note_box("Read-only GitHub Deploy Key", [pub, "", "GitHub -> Repo -> Settings -> Deploy keys (keep write access OFF)."])


def build_web_menu_options(data_dir: Path) -> list[tuple[str, str, str]]:
    """Build strictly engine-filtered hosting menu options (zero 20m window duplication)."""
    engine = get_deploy_engine(data_dir)
    sec = get_security_settings(data_dir)
    opts: list[tuple[str, str, str]] = []
    if engine == "openship":
        opts.extend([
            ("update", t("web_act_update_openship"), ""),
            ("domain", t("web_act_domain"), ""),
            ("reset_pw", t("web_act_reset_pw"), ""),
        ])
    elif engine in ("dokploy", "coolify"):
        if sec["panel_expose_active"]:
            opts.append(("panel_close", t("eng_panel_close"), t("card_panel_window", until=sec["panel_expose_until_utc"], port=3000 if engine == "dokploy" else 8000)))
        elif sec["firewall_mode"] == "ufw":
            opts.append(("panel_open", t("eng_panel_open"), t("eng_panel_open_hint")))
        opts.append(("update", t("web_act_update_paas", engine=engine.title()), ""))
    elif engine == "caddy":
        opts.append(("update", t("web_act_update_caddy"), ""))
    opts.extend([("switch", t("feat_engine"), ""), ("back", t("back"), "")])
    return opts


def action_web_menu(repo_root: Path = REPO_ROOT, data_dir: Path | None = None) -> bool:
    d_dir = data_dir or resolve_data_dir(repo_root)
    user = get_server_user(d_dir)
    choice = ui.select(t("web_menu_title"), build_web_menu_options(d_dir), allow_cancel=True)
    if choice in (None, "back"):
        return False
    if choice == "switch":
        action_switch_engine_menu(repo_root, d_dir)
    elif choice == "update":
        if require_root():
            update_active_engine(repo_root, d_dir, user=user)
    elif choice == "domain":
        if require_root():
            dom = openship_change_domain(repo_root, d_dir, user=user)
            ui.ok(t("domain_switched", domain=dom))
            show_access_card(repo_root, d_dir)
    elif choice == "reset_pw":
        if require_root():
            openship_reset_password(repo_root, d_dir)
    elif choice == "panel_open":
        if require_root():
            client_ip = _detect_ssh_client_ipv4()
            if not client_ip and not ui.confirm(t("eng_panel_any_ip_confirm"), default=False):
                return False
            with ui.Spinner(t("eng_panel_opening")):
                until = enable_temp_panel_window(repo_root, d_dir, user=user, minutes=20, src_ip=client_ip)
            ui.ok(t("eng_panel_opened", until=until))
    elif choice == "panel_close":
        if require_root():
            with ui.Spinner(t("eng_panel_closing")):
                revoke_temp_panel_window(repo_root, d_dir, user=user)
            ui.ok(t("eng_panel_closed"))
    return True


def action_features_menu(repo_root: Path = REPO_ROOT, data_dir: Path | None = None) -> bool:
    d_dir = data_dir or resolve_data_dir(repo_root)
    choice = ui.select(t("feat_menu_title"), [
        ("engine", t("feat_engine")),
        ("ai", t("feat_ai")),
        ("shell", t("feat_shell")),
        ("ts", t("feat_tailscale")),
        ("back", t("back")),
    ], allow_cancel=True)
    if choice in (None, "back"):
        return False
    if choice == "engine":
        action_switch_engine_menu(repo_root, d_dir)
    elif choice == "ai":
        if not require_root():
            return True
        user = get_server_user(d_dir)
        if not user:
            ui.err(t("ai_no_user"))
            return True
        st = load_server_state(d_dir)
        picked, ws_repo, needs_ts = prompt_ai_selection(preselected=st.get("ai_tools", []))
        apply_ai_setup(repo_root, d_dir, user, picked, ws_repo, interactive=True)
        if needs_ts and ui.confirm(t("ai_tailscale_offer"), default=False):
            install_tailscale()
        show_access_card(repo_root, d_dir)
    elif choice == "shell":
        action_install_shell(repo_root, d_dir)
    elif choice == "ts":
        action_tailscale_menu(repo_root, d_dir, install_cb=install_tailscale)
        return False
    return True


def action_health_menu(repo_root: Path = REPO_ROOT, data_dir: Path | None = None) -> bool:
    d_dir = data_dir or resolve_data_dir(repo_root)
    opts = [("doctor", t("health_doctor")), ("lynis", t("health_lynis")), ("bench", t("health_bench"))]
    if shutil.which("docker"):
        opts.extend([("stats", t("health_stats")), ("clean", t("health_clean"))])
    opts.extend([("report", t("health_report")), ("back", t("back"))])
    choice = ui.select(t("health_menu"), opts, allow_cancel=True)
    if choice in (None, "back"):
        return False
    if choice == "doctor":
        run_doctor(repo_root, d_dir)
    elif choice == "lynis":
        action_security_audit()
    elif choice == "bench":
        action_benchmark()
    elif choice == "stats":
        run_cmd(["docker", "ps", "--format", "table {{.Names}}\t{{.Status}}\t{{.Ports}}"], check=False)
        print()
        run_cmd(["docker", "stats", "--no-stream", "--format", "table {{.Name}}\t{{.MemUsage}}\t{{.CPUPerc}}"], check=False)
    elif choice == "clean":
        if require_root():
            with ui.Spinner(t("health_clean")):
                run_docker_hygiene(d_dir)
    elif choice == "report":
        ui.ok(t("report_saved", path=generate_redacted_report(d_dir)))
    return True


def action_settings_menu(repo_root: Path = REPO_ROOT, data_dir: Path | None = None) -> bool:
    d_dir = data_dir or resolve_data_dir(repo_root)
    cur_tz = read_env(d_dir / ".env").get("TZ") or "UTC"
    choice = ui.select(t("set_menu_title"), [
        ("security", t("set_security")),
        ("update", t("set_update")),
        ("tz", t("set_tz", tz=cur_tz)),
        ("lang", t("set_lang")),
        ("git", t("set_git_key")),
        ("back", t("back")),
    ], allow_cancel=True)
    if choice in (None, "back"):
        return False
    if choice == "security":
        action_security_menu(repo_root, d_dir)
        return False
    if choice == "update":
        action_self_update(repo_root)
    elif choice == "tz":
        action_change_timezone(d_dir)
    elif choice == "lang":
        new_lang = ui.select(t("lang_prompt"), [("en", "English"), ("ru", "Русский")])
        if new_lang:
            set_lang(new_lang)
            cfg = load_user_config()
            cfg["lang"] = new_lang
            save_user_config(cfg)
    elif choice == "git":
        action_git_deploy_key(d_dir)
    return True


def action_ship_local_image(default_target: str = "", port: int = 22) -> None:
    proj_dir = ui.prompt_text(t("ship_dir"), validator=lambda v: None if Path(v).expanduser().is_dir() else "Directory not found.")
    img = ui.prompt_text(t("ship_img"), validator=lambda v: None if re.fullmatch(r"[a-z0-9][a-z0-9._/-]*:[A-Za-z0-9._-]+", v) else "Format: app:tag")
    raw_target = ui.prompt_text(t("ship_target"), default=default_target, validator=lambda v: None if re.fullmatch(r"[A-Za-z0-9._@-]+(:[0-9]+)?", v) and not v.startswith("-") else "Format: admin@IP")
    target, ssh_port = raw_target, int(port)
    if ":" in raw_target:
        host_part, port_part = raw_target.rsplit(":", 1)
        if port_part.isdigit() and 1 <= int(port_part) <= 65535:
            target, ssh_port = host_part, int(port_part)
    plat = ui.prompt_text(t("ship_plat"), default="linux/amd64")
    remote_cmd = ui.prompt_text(t("ship_cmd"), default="")
    proj = str(Path(proj_dir).expanduser().resolve())
    build_cmd = ["docker", "buildx", "build", "--platform", plat, "--load", "-t", img, proj]
    if subprocess.run(["docker", "buildx", "version"], capture_output=True).returncode != 0:
        build_cmd = ["docker", "build", "--platform", plat, "-t", img, proj]
    with ui.Spinner(f"Building {img} ({plat})"):
        run_cmd(build_cmd, capture=True)
    remote_load = "docker info >/dev/null 2>&1 && docker load || sudo -n docker load"
    ssh_opts = ["-p", str(ssh_port)]
    with ui.Spinner(f"Streaming {img} -> {target}:{ssh_port}"):
        p1 = subprocess.Popen(["docker", "save", img], stdout=subprocess.PIPE)
        p2 = subprocess.Popen(["gzip", "-3"], stdin=p1.stdout, stdout=subprocess.PIPE)
        assert p1.stdout is not None and p2.stdout is not None
        p1.stdout.close()
        p3 = subprocess.Popen(["ssh", *ssh_opts, "--", target, f"set -euo pipefail; gunzip | ({remote_load})"], stdin=p2.stdout)
        p2.stdout.close()
        if any(code != 0 for code in (p3.wait(), p2.wait(), p1.wait())):
            raise RuntimeError("Failed to stream Docker image over SSH.")
    if remote_cmd:
        run_cmd(["ssh", *ssh_opts, "--", target, remote_cmd])
    ui.ok(t("ship_done", img=img, host=target))


def action_check_github_keys() -> None:
    cfg = load_user_config()
    gh = ui.prompt_text(t("rem_gh_prompt"), default=cfg.get("github_user", ""))
    if not gh:
        return
    try:
        with ui.Spinner(t("rem_fetching_keys", gh=gh)):
            keys = fetch_github_keys(gh)
        if not keys:
            ui.warn(t("gh_check_none", gh=gh))
            return
        lines = [f"{i}. {k.split()[0]}  {k.split()[1][:20]}..." for i, k in enumerate(keys, 1) if len(k.split()) >= 2]
        ui.note_box(f"{t('gh_check_title')} ({gh})", lines)
        cfg["github_user"] = gh
        save_user_config(cfg)
    except Exception as exc:
        ui.err(str(exc))
