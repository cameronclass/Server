"""Interactive Day-2 menus & host tools: websites, features, health, settings, mail, backups & ship."""

from __future__ import annotations

import json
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
    action_connect_passkeys,
    action_create_db,
    action_create_s3,
    action_switch_domain,
    action_toggle_modules,
    compose_up,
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
from cli.engines import action_switch_engine_menu
from cli.i18n import set_lang, t
from cli.security import action_security_menu
from cli.sysinfo import run_benchmark
from cli.state import (
    REPO_ROOT,
    active_profiles,
    atomic_write_text,
    chown_to_server_user,
    ensure_env_file,
    get_server_user,
    get_user_home,
    is_valid_bucket,
    load_server_state,
    load_user_config,
    normalize_profiles,
    read_env,
    resolve_data_dir,
    save_server_state,
    save_user_config,
    set_env_vars,
)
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


def parse_lynis_summary(stdout: str, report_path: Path = Path("/var/log/lynis-report.dat")) -> tuple[str, list[str]]:
    """Extract Lynis Hardening Index and top suggestions from stdout with lynis-report.dat fallback."""
    score = ""
    m = re.search(r"Hardening index\s*:\s*(\d+)", stdout)
    if m:
        score = m.group(1)
    elif report_path.is_file():
        m2 = re.search(r"^hardening_index=(\d+)", report_path.read_text(encoding="utf-8", errors="ignore"), re.MULTILINE)
        if m2:
            score = m2.group(1)
    suggestions: list[str] = []
    for raw in stdout.splitlines():
        line = raw.strip()
        if line.startswith("* ") and len(line) > 4:
            suggestions.append(line[2:].strip())
        elif line.startswith("! ") and len(line) > 4:
            suggestions.append(line[2:].strip())
    return score, suggestions[:6]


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
    score, suggestions = parse_lynis_summary(res.stdout)
    lines = [t("lynis_score", score=score or "?")]
    if suggestions:
        lines.append("")
        lines.append(t("lynis_suggestions"))
        lines.extend(f"  · {item}" for item in suggestions)
    else:
        lines.append(t("lynis_clean"))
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
    rc = run_benchmark(choice)
    if rc == 0:
        ui.ok(t("bench_done"))
    else:
        ui.warn(t("bench_failed"))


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
    cmd = ["bash", str(repo_root / "system/shell.sh"), user, "--style", style]
    cmd.append("--motd" if want_motd else "--no-motd")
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


def action_self_update(repo_root: Path = REPO_ROOT, target_ref: str = "") -> int:
    """Update code in /opt/serverup or ~/.serverup without touching DATA_DIR, ~/Github, or ~/Workspace."""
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
                stage = Path(tmp) / "src"
                backup = Path(tmp) / "backup"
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

        for sh_file in [*repo_root.glob("install.sh"), *(repo_root / "system").glob("*.sh"), *(repo_root / "stack/backup").glob("*.sh")]:
            sh_file.chmod(0o755)
        bf_py = repo_root / "stack/backup/backup-failure.py"
        if bf_py.is_file():
            bf_py.chmod(0o755)
        if (repo_root / "cli/main.py").is_file():
            (repo_root / "cli/main.py").chmod(0o755)

    new_ver = _read_repo_version(repo_root)
    if new_ver != old_ver:
        ui.ok(t("set_updated_ver", old=old_ver, new=new_ver))
    else:
        ui.ok(t("set_updated"))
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
        # Drop privileges to target user so root never creates/chmods/chowns inside user-owned ~/.ssh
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
        key_path = ssh_dir / key_name
        pub_path = Path(f"{key_path}.pub")
        if key_path.is_symlink() or pub_path.is_symlink():
            ui.err(f"Refusing symlink: {key_path}")
            return
        if not key_path.exists():
            run_cmd(["ssh-keygen", "-t", "ed25519", "-C", comment, "-f", str(key_path), "-N", ""], capture=True)
            os.chmod(key_path, 0o600)
        pub = subprocess.check_output(["ssh-keygen", "-y", "-P", "", "-f", str(key_path)], text=True).strip()
        atomic_write_text(pub_path, pub + "\n", mode=0o644, chown_owner=False)
    ui.note_box("Read-only GitHub Deploy Key", [pub, "", "GitHub -> Repo -> Settings -> Deploy keys (keep write access OFF)."])


def action_mail_webmail(repo_root: Path = REPO_ROOT, data_dir: Path | None = None) -> None:
    if not require_root():
        return
    d_dir = data_dir or resolve_data_dir(repo_root)
    env = read_env(ensure_env_file(d_dir, template_root=repo_root))
    domain, sub, ver = env.get("SERVER_DOMAIN", "example.com"), env.get("SUBDOMAIN_MAIL", "mail"), env.get("BULWARK_LITE_VERSION", "1.25.0")
    if "data-stalwart" not in run_cmd(["docker", "ps", "--format", "{{.Names}}"], capture=True).stdout.splitlines():
        ui.err("Stalwart container (data-stalwart) is not running.")
        return
    user = ui.prompt_text(t("mail_user_prompt"), default="admin")
    passwd = ui.prompt_text(t("mail_pass_prompt"), secret=True, validator=lambda v: None if v else "Required")
    webmail_uri = f"https://{sub}.{domain}/webmail/"
    ops = [
        {"@type": "upsert", "object": "OAuthClient", "matchOn": ["clientId"], "value": {"bulwark": {
            "clientId": "bulwark-webmail", "description": "Bulwark Lite Webmail",
            "redirectUris": {webmail_uri: True}, "postLogoutRedirectUris": {webmail_uri: True},
        }}},
        {"@type": "upsert", "object": "Application", "matchOn": ["description"], "value": {"webmail": {
            "enable": True, "description": "Bulwark Webmail",
            "resourceUrl": f"https://github.com/bulwarkmail/webmail/releases/download/{ver}/bulwark-lite-stalwart.zip",
            "urlPrefix": {"/webmail": True}, "oauthClientId": "bulwark-webmail",
        }}},
        {"@type": "create", "object": "Action", "value": {"reload_apps": {"action": "updateApps"}}},
    ]
    with ui.Spinner("Bulwark Lite -> Stalwart"):
        proc_env = dict(os.environ, STALWART_PASSWORD=passwd)
        res = subprocess.run(
            ["docker", "exec", "-i", "-e", "HOME=/tmp", "-e", "STALWART_URL=http://127.0.0.1:8080",
             "-e", "STALWART_AUTH=basic", "-e", f"STALWART_USER={user}", "-e", "STALWART_PASSWORD",
             "data-stalwart", "stalwart-cli", "apply", "--stdin", "--quiet"],
            input="\n".join(json.dumps(op) for op in ops) + "\n", text=True, capture_output=True, env=proc_env,
        )
        if res.returncode != 0:
            raise RuntimeError((res.stderr or "").strip() or "Failed to configure Bulwark Lite webmail in Stalwart.")
    ui.ok(t("mail_done", domain=domain))


def action_backups(repo_root: Path = REPO_ROOT, data_dir: Path | None = None) -> None:
    if not require_root():
        return
    d_dir = data_dir or resolve_data_dir(repo_root)
    user = get_server_user(d_dir)
    choice = ui.select(t("bkp_menu"), [
        ("cfg", t("bkp_cfg")), ("run", t("bkp_run")), ("restore", t("bkp_restore")), ("back", t("back")),
    ], allow_cancel=True)
    if choice in (None, "back"):
        return
    if choice == "run":
        run_cmd(["bash", str(repo_root / "stack/backup/run-backup.sh")], cwd=repo_root, check=False, env=_data_env(d_dir))
        return
    if choice == "restore":
        run_cmd(["bash", str(repo_root / "stack/backup/restore.sh")], cwd=repo_root, check=False, env=_data_env(d_dir))
        return

    env_path = ensure_env_file(d_dir, template_root=repo_root, user=user)
    dest = ui.select(t("bkp_dest_prompt"), [("s3", t("bkp_dest_s3")), ("ssh", t("bkp_dest_ssh")), ("tg", t("bkp_dest_tg"))])
    updates: dict[str, str] = {}
    if dest == "s3":
        updates["BACKUP_EXTERNAL_S3_ENDPOINT"] = ui.prompt_text("S3 HTTPS endpoint", validator=lambda v: None if v.startswith("https://") else "Must start with https://")
        updates["BACKUP_EXTERNAL_S3_BUCKET"] = ui.prompt_text("Bucket", validator=lambda v: None if is_valid_bucket(v) else "Invalid bucket")
        updates["BACKUP_EXTERNAL_S3_ACCESS_KEY"] = ui.prompt_text("Access key")
        updates["BACKUP_EXTERNAL_S3_SECRET_KEY"] = ui.prompt_text("Secret key", secret=True)
        updates["BACKUP_EXTERNAL_S3_REGION"] = ui.prompt_text("Region", default="us-east-1")
    elif dest == "ssh":
        updates["BACKUP_REMOTE_HOST"] = ui.prompt_text("Remote SSH host")
        updates["BACKUP_REMOTE_PORT"] = ui.prompt_text("Remote SSH port", default="22")
        updates["BACKUP_REMOTE_USER"] = ui.prompt_text("Remote SSH user", default="backup")
        updates["BACKUP_REMOTE_PATH"] = ui.prompt_text("Remote path", default="/srv/backups/serverup")
        ui.dim(f"SSH key path: {d_dir / 'credentials/backup-ssh/id_ed25519'} (chmod 600)")

    if dest == "tg" or ui.confirm("Telegram alerts?", default=False):
        updates["TELEGRAM_BOT_TOKEN"] = ui.prompt_text("Telegram Bot Token", secret=True)
        updates["TELEGRAM_CHAT_ID"] = ui.prompt_text("Telegram Chat ID")

    updates["COMPOSE_PROFILES"] = ",".join(normalize_profiles(active_profiles(env_path) + ["backup-cli"]))
    set_env_vars(env_path, updates, user=user)
    with ui.Spinner(t("ob_step_docker")):
        run_cmd(["bash", str(repo_root / "system/docker.sh")], cwd=repo_root, capture=True, env=_data_env(d_dir))
        compose_up(repo_root, d_dir, wait=False)
    ui.ok(t("bkp_saved"))


def action_web_menu(repo_root: Path = REPO_ROOT, data_dir: Path | None = None) -> bool:
    d_dir = data_dir or resolve_data_dir(repo_root)
    profiles = set(active_profiles(d_dir / ".env"))
    opts: list[tuple[str, str]] = [
        ("domain", t("web_act_domain")),
        ("db", t("web_act_db")),
        ("s3", t("web_act_s3")),
        ("passkeys", t("web_act_passkeys")),
    ]
    if "mail" in profiles:
        opts.append(("mail", t("web_act_mail")))
    opts.extend([("backup", t("web_act_backup")), ("back", t("back"))])
    choice = ui.select(t("web_menu_title"), opts, allow_cancel=True)
    if choice in (None, "back"):
        return False
    if choice == "domain":
        action_switch_domain(repo_root, d_dir)
    elif choice == "db":
        action_create_db(d_dir)
    elif choice == "s3":
        action_create_s3()
    elif choice == "passkeys":
        action_connect_passkeys(repo_root, d_dir)
    elif choice == "mail":
        action_mail_webmail(repo_root, d_dir)
    elif choice == "backup":
        action_backups(repo_root, d_dir)
    return True


def action_features_menu(repo_root: Path = REPO_ROOT, data_dir: Path | None = None) -> bool:
    d_dir = data_dir or resolve_data_dir(repo_root)
    choice = ui.select(t("feat_menu_title"), [
        ("engine", t("feat_engine")),
        ("web", t("feat_web_modules")),
        ("ai", t("feat_ai")),
        ("shell", t("feat_shell")),
        ("ts", t("feat_tailscale")),
        ("back", t("back")),
    ], allow_cancel=True)
    if choice in (None, "back"):
        return False
    if choice == "engine":
        action_switch_engine_menu(repo_root, d_dir)
    elif choice == "web":
        action_toggle_modules(repo_root, d_dir)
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
    opts = [
        ("doctor", t("health_doctor")),
        ("lynis", t("health_lynis")),
        ("bench", t("health_bench")),
    ]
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
    target = raw_target
    ssh_port = int(port)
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
