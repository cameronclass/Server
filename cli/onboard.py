"""Interactive Approach-A VPS onboarding wizard (security, web, agents, full)."""

from __future__ import annotations

import os
from pathlib import Path
import subprocess
import time

try:
    import pwd
except ImportError:
    pwd = None

from cli import ui
from cli.actions import (
    compose_up,
    detect_public_ipv4,
    fetch_github_keys,
    prompt_domain_choice,
    require_root,
    run_cmd,
    run_doctor,
    show_access_card,
)
from cli.agents import apply_ai_setup, prompt_ai_selection
from cli.catalog import ALL_MODULES, DOMAIN_REQUIRED_PROFILES, PRESETS, resolve_preset_name
from cli.i18n import get_lang, t
from cli.menus import install_tailscale
from cli.state import (
    REPO_ROOT,
    detect_ram_mb,
    ensure_env_file,
    ensure_secrets,
    ensure_tinyauth_password,
    get_server_user,
    get_user_home,
    ip_to_sslip,
    is_temp_domain,
    is_valid_domain,
    is_valid_github_user,
    is_valid_linux_user,
    is_valid_ssh_pubkey,
    normalize_profiles,
    read_env,
    resolve_data_dir,
    save_server_state,
    set_env_vars,
    write_server_conf,
)


def _ssh_is_hardened() -> bool:
    sshd_cfg = Path("/etc/ssh/sshd_config")
    if not sshd_cfg.is_file():
        return False
    text = sshd_cfg.read_text(encoding="utf-8", errors="ignore")
    return "# BEGIN serverup hardening" in text or "# BEGIN server-template hardening" in text


def _detect_ssh_port() -> str:
    conn = os.environ.get("SSH_CONNECTION", "").split()
    if len(conn) >= 4 and conn[3].isdigit():
        return conn[3]
    try:
        out = subprocess.check_output(["sshd", "-T"], text=True, stderr=subprocess.DEVNULL, timeout=5)
        for line in out.splitlines():
            parts = line.split()
            if len(parts) == 2 and parts[0].lower() == "port" and parts[1].isdigit():
                return parts[1]
    except Exception:
        pass
    return "22"


def _list_regular_users() -> list[str]:
    if pwd is None:
        return []
    out: list[str] = []
    for entry in pwd.getpwall():
        if entry.pw_uid >= 1000 and entry.pw_name != "nobody" and is_valid_linux_user(entry.pw_name):
            if entry.pw_dir.startswith("/home/") and Path(entry.pw_dir).is_dir():
                out.append(entry.pw_name)
    return sorted(out)


def _local_ssh_setup(repo_root: Path, default_user: str = "") -> str:
    """Provision user with GitHub or manual SSH key, verify login, then lock SSH. Returns provisioned user or ''."""
    if _ssh_is_hardened():
        return ""
    if not ui.confirm(t("ob_ssh_check"), default=True):
        return ""

    user = ui.prompt_text(
        t("rem_user_prompt"),
        default=default_user or "admin",
        validator=lambda v: None if is_valid_linux_user(v) else t("ob_user_err"),
    )

    key_mode = ui.select(t("ob_ssh_key_mode"), [
        ("github", t("ob_ssh_mode_gh"), t("ob_ssh_mode_gh_hint")),
        ("paste", t("ob_ssh_mode_paste"), t("ob_ssh_mode_paste_hint")),
    ], default=0)

    provision_args = ["bash", str(repo_root / "system/ssh.sh"), "provision", user]
    if key_mode == "paste":
        pubkey = ui.prompt_text(
            t("ob_ssh_paste_prompt"),
            validator=lambda v: None if is_valid_ssh_pubkey(v) else t("ob_ssh_paste_err"),
        )
        provision_args += ["--key", pubkey]
    else:
        gh = ui.prompt_text(
            t("rem_gh_prompt"),
            validator=lambda v: None if is_valid_github_user(v) else t("rem_gh_err"),
        )
        try:
            with ui.Spinner(t("rem_fetching_keys", gh=gh)):
                keys = fetch_github_keys(gh)
            if not keys:
                ui.err(t("rem_no_keys", gh=gh))
                return ""
            ui.ok(t("rem_keys_found", count=len(keys), gh=gh))
        except Exception as exc:
            ui.error_box(t("err_title"), str(exc))
            return ""
        provision_args += ["--github", gh]

    with ui.Spinner(t("rem_provisioning", user=user)):
        run_cmd(provision_args, cwd=repo_root, capture=True)

    since_ts = max(0, int(time.time()) - 2)
    pub_ip = detect_public_ipv4() or "<VPS_IP>"
    ssh_port = _detect_ssh_port()
    ssh_cmd = f"ssh -p {ssh_port} {user}@{pub_ip}" if ssh_port != "22" else f"ssh {user}@{pub_ip}"

    ui.note_box(t("ob_ssh_test_title"), [t("ob_ssh_test_line1"), f"  {ssh_cmd}", t("ob_ssh_test_line2")])

    while True:
        ui.pause()
        verified = False
        try:
            with ui.Spinner(t("ob_ssh_checking_log")):
                res = run_cmd(
                    ["bash", str(repo_root / "system/ssh.sh"), "verify-recent", user, str(since_ts)],
                    cwd=repo_root, check=False, capture=True,
                )
                verified = res.returncode == 0
                if not verified:
                    raise RuntimeError("not seen")
        except Exception:
            verified = False

        if verified:
            with ui.Spinner(t("rem_hardening_ssh")):
                run_cmd(["bash", str(repo_root / "system/ssh.sh"), "harden", user, "--verified"], cwd=repo_root, capture=True)
            ui.ok(t("ob_ssh_locked_ok"))
            return user

        next_step = ui.select(
            t("ob_ssh_not_seen", user=user),
            [("retry", t("ob_ssh_retry")), ("skip", t("ob_ssh_skip"))],
            default=0,
        )
        if next_step != "retry":
            return user


def _resolve_target_user(
    *,
    provisioned_user: str,
    cli_user: str | None,
    role: str,
    non_interactive: bool,
) -> str:
    """Deterministic target user resolution: SSH user -> --user -> SUDO_USER/server.conf -> select/create."""
    for candidate in (provisioned_user, cli_user or "", get_server_user()):
        if candidate and is_valid_linux_user(candidate) and get_user_home(candidate):
            return candidate

    existing = _list_regular_users()
    if non_interactive:
        return existing[0] if existing else ""

    if role == "security" and not existing:
        return ""

    opts: list[tuple[str, str]] = [(u, f"{u} (/home/{u})") for u in existing]
    opts.append(("__new__", t("ob_target_user_create")))
    if role == "security":
        opts.append(("__skip__", t("ob_ssh_skip")))
    pick = ui.select(t("ob_target_user_prompt"), opts, default=0)
    if pick == "__skip__" or not pick:
        return ""
    if pick == "__new__":
        new_user = ui.prompt_text(t("rem_user_prompt"), default="admin",
                                  validator=lambda v: None if is_valid_linux_user(v) else t("ob_user_err"))
        run_cmd(["adduser", "--disabled-password", "--gecos", "", new_user], capture=True)
        run_cmd(["usermod", "-aG", "sudo", new_user], capture=True)
        return new_user
    return pick


def _trail_for_role(role: str) -> list[str]:
    if role == "security":
        return [t("trail_ssh"), t("trail_apply")]
    if role == "web":
        return [t("trail_ssh"), t("trail_shell"), t("trail_web"), t("trail_domain"), t("trail_apply")]
    if role == "agents":
        return [t("trail_ssh"), t("trail_shell"), t("trail_ai"), t("trail_apply")]
    return [t("trail_ssh"), t("trail_shell"), t("trail_web"), t("trail_ai"), t("trail_apply")]


def _folders_for_role(role: str, has_workspace: bool) -> list[str]:
    if role == "security":
        return ["Server"]
    if role == "web":
        return ["Server", "Github"]
    folders = ["Server", "Github"]
    if has_workspace:
        folders.append("Workspace")
    return folders


def run_onboard(
    repo_root: Path = REPO_ROOT,
    role: str | None = None,
    preset: str | None = None,
    user: str | None = None,
    non_interactive: bool = False,
) -> int:
    if not require_root():
        return 1

    ram_mb = detect_ram_mb()
    low_ram = 0 < ram_mb < 3000

    chosen_role = role or ("web" if preset else "")
    want_shell = False
    shell_style = "nerd"
    chosen_preset = resolve_preset_name(preset) if preset else ""
    profiles: list[str] = []
    domain = ""
    acme_email = ""
    ai_tools: list[str] = []
    workspace_repo = ""
    want_tailscale = False
    target_user = ""

    if not non_interactive:
        os_info = ""
        if Path("/etc/os-release").is_file():
            kv = read_env(Path("/etc/os-release"))
            os_info = f"{kv.get('ID', 'linux').title()} {kv.get('VERSION_ID', '')}".strip()
        subtitle = " · ".join(p for p in (f"{ram_mb} MB RAM" if ram_mb else "", os_info) if p)
        ui.intro(t("ob_title"), subtitle, clear=True)

        # Screen 1: Server Role (Approach A)
        if not chosen_role:
            chosen_role = ui.select(t("ob_role_prompt"), [
                ("security", t("role_security_title"), t("role_security_hint")),
                ("web", t("role_web_title"), t("role_web_hint")),
                ("agents", t("role_agents_title"), t("role_agents_hint")),
                ("full", t("role_full_title"), t("role_full_hint")),
            ], default=0) or "security"

        trail = _trail_for_role(chosen_role)
        has_web = chosen_role in ("web", "full")
        has_agents = chosen_role in ("agents", "full")

        # Step 1: Basic security & target user
        print(ui.bar())
        ui.progress_trail(trail, 0)
        default_ssh_user = user or get_server_user() or "admin"
        provisioned = _local_ssh_setup(repo_root, default_user=default_ssh_user)
        target_user = _resolve_target_user(
            provisioned_user=provisioned,
            cli_user=user,
            role=chosen_role,
            non_interactive=False,
        )

        # Step 2: Clean terminal shell (only for web / agents / full)
        if chosen_role != "security":
            print(ui.bar())
            ui.progress_trail(trail, 1)
            want_shell = ui.confirm(t("ob_shell_ask"), default=True)
            if want_shell:
                shell_style = ui.select(t("ob_shell_style_prompt"), [
                    ("nerd", t("ob_shell_nerd_title"), t("ob_shell_nerd_hint")),
                    ("plain", t("ob_shell_plain_title"), t("ob_shell_plain_hint")),
                ], default=0) or "nerd"

        # Step 3: Web stack & domain (only for web / full)
        if has_web:
            print(ui.bar())
            ui.progress_trail(trail, 2)
            if low_ram:
                ui.warn(t("ob_low_ram", ram=ram_mb))
            opt_std = ("standard", t("preset_standard_title"), t("preset_standard_hint"))
            opt_lite = ("lite", t("preset_lite_title"), t("preset_lite_hint"))
            opt_max = ("maximum", t("preset_maximum_title"), t("preset_maximum_hint"))
            opt_docker = ("docker-only", t("preset_docker_title"), t("preset_docker_hint"))
            opt_custom = ("custom", t("preset_custom_title"), t("preset_custom_hint"))
            preset_opts = [opt_lite, opt_std, opt_max, opt_docker, opt_custom] if low_ram else [opt_std, opt_lite, opt_max, opt_docker, opt_custom]
            chosen_preset = chosen_preset or (ui.select(t("ob_step_preset"), preset_opts, default=0) or "standard")

            if chosen_preset == "custom":
                lang = get_lang()
                mod_opts = [(k, ru if lang == "ru" else en) for k, en, ru in ALL_MODULES]
                profiles = normalize_profiles(ui.multiselect(t("preset_custom_title"), mod_opts, selected=PRESETS["lite" if low_ram else "standard"]))
            elif chosen_preset == "docker-only":
                profiles = []
            else:
                profiles = list(PRESETS.get(chosen_preset, PRESETS["standard"]))
                addon_opts = [
                    ("tailscale", t("addon_tailscale")),
                    ("wg-easy", t("addon_wg")),
                    ("proxy", t("addon_proxy")),
                ]
                if "backup-cli" not in profiles:
                    addon_opts.append(("backup-cli", t("addon_backup_cli")))
                if "mail" not in profiles and "openship" in profiles:
                    addon_opts.append(("mail", t("addon_mail")))
                if "monitoring" in profiles:
                    addon_opts.append(("beszel-agent", t("addon_beszel_agent")))
                picked_addons = ui.multiselect(t("ob_step_addons"), addon_opts, selected=[])
                if "tailscale" in picked_addons:
                    want_tailscale = True
                    picked_addons.remove("tailscale")
                profiles = normalize_profiles(profiles + picked_addons)

            if any(p in DOMAIN_REQUIRED_PROFILES for p in profiles):
                if chosen_role == "web":
                    print(ui.bar())
                    ui.progress_trail(trail, 3)
                domain = prompt_domain_choice()
                if "mail" in profiles and is_temp_domain(domain):
                    fix = ui.select(t("dom_mail_warn"), [
                        ("disable", t("dom_mail_disable", temp=domain)),
                        ("custom", t("dom_mail_custom")),
                    ])
                    if fix == "disable":
                        profiles = [p for p in profiles if p != "mail"]
                    else:
                        domain = ui.prompt_text(t("dom_enter"), validator=lambda v: None if (is_valid_domain(v) and not is_temp_domain(v)) else t("dom_err"))
                acme_email = ui.prompt_text(t("ob_email_prompt"), default=f"admin@{domain}")

        # Step 4: AI Agent Hub (only for agents / full)
        if has_agents:
            print(ui.bar())
            ui.progress_trail(trail, 3 if chosen_role == "full" else 2)
            ai_tools, workspace_repo, needs_private_net = prompt_ai_selection()
            if needs_private_net and not want_tailscale:
                want_tailscale = ui.confirm(t("ai_tailscale_offer"), default=True)

        # Final Plan Summary Card
        print(ui.bar())
        ui.progress_trail(trail, len(trail) - 1)
        folders = _folders_for_role(chosen_role, bool(workspace_repo))
        plan_lines = [
            f"{t('plan_role')}:    {t(f'role_{chosen_role}_title')}",
            f"{t('plan_user')}:    {target_user or 'root (fallback)'}",
            f"{t('plan_folders')}: {', '.join('~/' + f for f in folders) if target_user else str(repo_root)}",
        ]
        if want_shell:
            plan_lines.append(f"{t('plan_shell')}:  zsh + Starship ({shell_style})")
        if has_web:
            plan_lines.append(f"{t('plan_web')}:    {chosen_preset} ({', '.join(profiles) if profiles else 'docker'})")
            if domain:
                plan_lines.append(f"{t('plan_domain')}:   {domain}")
        if has_agents:
            plan_lines.append(f"{t('plan_ai')}:      {', '.join(ai_tools) if ai_tools else 'foundation + RAM guard'}")
            if workspace_repo:
                plan_lines.append(f"{t('plan_ws')}:     {workspace_repo}")
        if want_tailscale:
            plan_lines.append("+ Tailscale")

        ui.note_box(t("plan_title"), plan_lines)
        if not ui.confirm(t("plan_confirm"), default=True):
            ui.warn(t("cancel"))
            return 0
    else:
        chosen_role = chosen_role or "web"
        if chosen_role in ("web", "full"):
            chosen_preset = chosen_preset or ("lite" if low_ram else "standard")
            profiles = list(PRESETS.get(chosen_preset, PRESETS["standard"]))
        if user and (not is_valid_linux_user(user) or not get_user_home(user)):
            ui.err(f"Target user does not exist or is invalid: {user}")
            return 1
        target_user = _resolve_target_user(provisioned_user="", cli_user=user, role=chosen_role, non_interactive=True)

    has_web = chosen_role in ("web", "full")
    has_agents = chosen_role in ("agents", "full")

    if (want_shell or has_agents) and not target_user:
        ui.err(t("ai_no_user"))
        return 1

    # Resolve DATA_DIR (~/Server for non-root user, else repo_root fallback)
    user_home = get_user_home(target_user) if target_user else None
    if user_home and str(repo_root) in ("/opt/serverup", "/opt/server"):
        data_dir = user_home / "Server"
        write_server_conf(user=target_user, data_dir=data_dir, repo_root=repo_root)
    else:
        data_dir = resolve_data_dir(repo_root)

    if non_interactive and has_web and any(p in DOMAIN_REQUIRED_PROFILES for p in profiles):
        existing_dom = read_env(data_dir / ".env").get("SERVER_DOMAIN", "")
        if is_valid_domain(existing_dom):
            domain = existing_dom
        else:
            pub_ip = detect_public_ipv4()
            if pub_ip:
                domain = ip_to_sslip(pub_ip)
            else:
                ui.err(t("dom_err"))
                return 1
        acme_email = read_env(data_dir / ".env").get("ACME_EMAIL", "") or f"admin@{domain}"

    folders = _folders_for_role(chosen_role, bool(workspace_repo))
    run_env = dict(os.environ, SERVERUP_DATA_DIR=str(data_dir), SERVER_ENV_FILE=str(data_dir / ".env"))
    if target_user:
        run_env["SERVERUP_USER"] = target_user

    try:
        if target_user:
            with ui.Spinner(t("ob_step_folders")):
                run_cmd(
                    ["bash", str(repo_root / "system/shell.sh"), target_user, "--folders", ",".join(folders), "--folders-only"],
                    cwd=repo_root, capture=True,
                )

        if has_web:
            with ui.Spinner(t("ob_step_secrets")):
                env_path = ensure_env_file(data_dir, template_root=repo_root, user=target_user)
                set_env_vars(env_path, {
                    "COMPOSE_PROFILES": ",".join(profiles),
                    "SERVER_DOMAIN": domain,
                    "ACME_EMAIL": acme_email or (f"admin@{domain}" if domain else "admin@example.com"),
                    "TZ": "UTC",
                }, user=target_user)
                ensure_secrets(env_path, user=target_user)

        with ui.Spinner(t("ob_step_harden")):
            run_cmd(["bash", str(repo_root / "system/harden.sh")], cwd=repo_root, capture=True, env=run_env)

        if want_shell and target_user:
            with ui.Spinner(t("ob_step_shell")):
                run_cmd(
                    ["bash", str(repo_root / "system/shell.sh"), target_user, "--style", shell_style, "--folders", ",".join(folders)],
                    cwd=repo_root, capture=True,
                )

        if has_web:
            if "sso" in profiles:
                with ui.Spinner(t("ob_step_admin_pass")):
                    ensure_tinyauth_password(data_dir, template_root=repo_root, user=target_user)
            with ui.Spinner(t("ob_step_docker")):
                run_cmd(["bash", str(repo_root / "system/docker.sh")], cwd=repo_root, capture=True, env=run_env)
            if profiles:
                with ui.Spinner(t("ob_step_compose")):
                    compose_up(repo_root, data_dir, wait=True)
            if "openship" in profiles and domain:
                try:
                    with ui.Spinner(t("ob_step_routes")):
                        run_cmd(["bash", str(repo_root / "system/routes.sh")], cwd=repo_root, capture=True, env=run_env)
                except Exception as exc:
                    ui.warn(t("ob_routes_warn"))
                    ui.dim(str(exc).splitlines()[-1] if str(exc) else "")

        save_server_state(data_dir, {
            "role": chosen_role,
            "user": target_user,
            "shell": want_shell,
            "shell_style": shell_style if want_shell else "none",
            "web_enabled": has_web,
            "web_preset": chosen_preset if has_web else "",
            "agents_enabled": has_agents,
            "ai_tools": [],
            "workspace_repo": workspace_repo,
        }, user=target_user)

        if has_agents and target_user:
            apply_ai_setup(repo_root, data_dir, target_user, ai_tools, workspace_repo, interactive=(not non_interactive))

        if want_tailscale:
            ui.step_header(t("ob_step_tailscale"))
            install_tailscale()
    except Exception as exc:
        ui.error_box(t("err_title"), str(exc))
        return 1

    print(ui.bar())
    ui.step_header(t("ob_step_doctor"))
    run_doctor(repo_root, data_dir)

    print(ui.bar())
    show_access_card(repo_root, data_dir)

    age_key = data_dir / ".age-identity"
    if "backup-cli" in profiles and age_key.is_file():
        ui.warn(t("ob_age_warn", path=age_key))

    ui.outro(t("ob_done"))
    return 0
