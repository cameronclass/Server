"""Interactive Approach-A VPS onboarding wizard (passport, flexible security, shell, web, agents)."""

from __future__ import annotations

import os
from pathlib import Path
import re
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
from cli.catalog import (
    ALL_MODULES,
    DEPLOY_ENGINES,
    DOMAIN_REQUIRED_PROFILES,
    ENGINE_SPECS,
    PRESETS,
    get_engine,
    is_valid_custom_ssh_port,
    is_valid_email,
    is_valid_folder_name,
    resolve_preset_name,
    resolve_preset_profiles,
)
from cli.engines import shift_coolify_colliding_ports
from cli.i18n import get_lang, t
from cli.menus import install_tailscale
from cli.preflight import collect_preflight, evaluate_hard_blocks, resolve_preflight_interactive
from cli.state import (
    REPO_ROOT,
    detect_ram_mb,
    ensure_env_file,
    ensure_secrets,
    ensure_tinyauth_password,
    get_security_settings,
    get_server_user,
    get_user_home,
    ip_to_sslip,
    is_temp_domain,
    is_valid_domain,
    is_valid_github_user,
    is_valid_linux_user,
    is_valid_ssh_pubkey,
    load_server_state,
    normalize_profiles,
    read_env,
    resolve_data_dir,
    save_server_state,
    set_env_vars,
    write_server_conf,
)
from cli.sysinfo import collect_server_passport, format_passport_lines, run_benchmark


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


def _detect_tailscale_ipv4() -> str:
    try:
        out = subprocess.check_output(["ip", "-4", "addr", "show", "dev", "tailscale0"], text=True, stderr=subprocess.DEVNULL, timeout=3)
        m = re.search(r"inet\s+(100\.[0-9]+\.[0-9]+\.[0-9]+)/", out)
        return m.group(1) if m else ""
    except Exception:
        return ""


def _list_regular_users() -> list[str]:
    if pwd is None:
        return []
    out: list[str] = []
    for entry in pwd.getpwall():
        if entry.pw_uid >= 1000 and entry.pw_name != "nobody" and is_valid_linux_user(entry.pw_name):
            if entry.pw_dir.startswith("/home/") and Path(entry.pw_dir).is_dir():
                out.append(entry.pw_name)
    return sorted(out)


def _prompt_unix_password(prompt_key: str) -> str:
    while True:
        pw1 = ui.prompt_text(t(prompt_key), secret=True, validator=lambda v: None if len(v) >= 8 else t("ob_pw_short"))
        pw2 = ui.prompt_text(t("ob_pw_confirm"), secret=True)
        if pw1 == pw2:
            return pw1
        ui.warn(t("ob_pw_mismatch"))


def _prompt_custom_ssh_port(current_port: int = 22) -> int | None:
    if not ui.confirm(t("ob_ssh_port_ask"), default=False):
        return None
    default_p = "2222" if current_port == 22 else str(current_port)
    raw = ui.prompt_text(
        t("ob_ssh_port_prompt"),
        default=default_p,
        validator=lambda v: None if is_valid_custom_ssh_port(v) else t("ob_ssh_port_err"),
    )
    picked = int(raw)
    return None if picked == current_port else picked


def _run_provision_with_stdin(repo_root: Path, args: list[str], password: str = "") -> None:
    res = subprocess.run(
        args,
        cwd=str(repo_root),
        input=(password + "\n") if password else None,
        capture_output=True,
        text=True,
        check=False,
    )
    if res.returncode != 0:
        detail = (res.stderr or "").strip() or (res.stdout or "").strip() or f"Exit code {res.returncode}"
        raise RuntimeError(detail)


def _local_ssh_setup(repo_root: Path, default_user: str = "") -> dict[str, object]:
    """Configure flexible SSH (4 modes + custom port + sudo choice) with strict anti-lockout."""
    cur_port = int(_detect_ssh_port())
    result: dict[str, object] = {
        "changed": False,
        "user": "",
        "auth_mode": "key",
        "ssh_port": cur_port,
        "sudo_mode": "nopasswd",
        "tailscale_only": False,
    }
    if _ssh_is_hardened():
        try:
            out = subprocess.check_output(["sshd", "-T"], text=True, stderr=subprocess.DEVNULL, timeout=4)
            if "passwordauthentication yes" in out.splitlines():
                result["auth_mode"] = "password"
                result["sudo_mode"] = "password"
        except Exception:
            pass
        return result
    if not ui.confirm(t("ob_ssh_check"), default=True):
        return result

    user = ui.prompt_text(
        t("rem_user_prompt"),
        default=default_user or "admin",
        validator=lambda v: None if is_valid_linux_user(v) else t("ob_user_err"),
    )
    result["user"] = user

    while True:
        mode = ui.select(t("ob_ssh_key_mode"), [
            ("github", t("ob_ssh_mode_gh"), t("ob_ssh_mode_gh_hint")),
            ("create", t("ob_ssh_mode_create"), t("ob_ssh_mode_create_hint")),
            ("tailscale", t("ob_ssh_mode_ts"), t("ob_ssh_mode_ts_hint")),
            ("password", t("ob_ssh_mode_pw"), t("ob_ssh_mode_pw_hint")),
        ], default=0) or "github"

        provision_args = ["bash", str(repo_root / "system/ssh.sh"), "provision", user]
        unix_pw = ""
        sudo_mode = "nopasswd"

        if mode == "github":
            gh = ui.prompt_text(t("rem_gh_prompt"), validator=lambda v: None if is_valid_github_user(v) else t("rem_gh_err"))
            try:
                with ui.Spinner(t("rem_fetching_keys", gh=gh)):
                    keys = fetch_github_keys(gh)
                if not keys:
                    ui.err(t("rem_no_keys", gh=gh))
                    continue
                ui.ok(t("rem_keys_found", count=len(keys), gh=gh))
            except Exception as exc:
                ui.error_box(t("err_title"), str(exc))
                continue
            provision_args += ["--github", gh]
        elif mode == "create":
            ui.note_box(t("ob_ssh_create_title"), [
                t("ob_ssh_create_line1"),
                "  ssh-keygen -t ed25519 && cat ~/.ssh/id_ed25519.pub",
                t("ob_ssh_create_line2"),
            ])
            pubkey = ui.prompt_text(
                t("ob_ssh_paste_prompt"),
                validator=lambda v: None if is_valid_ssh_pubkey(v) else t("ob_ssh_paste_err"),
            )
            provision_args += ["--key", pubkey]
        elif mode == "tailscale":
            provision_args += ["--no-key"]
        elif mode == "password":
            ui.warn(t("ob_ssh_pw_warn"))
            unix_pw = _prompt_unix_password("ob_pw_prompt")
            sudo_mode = "password"
            provision_args += ["--password-stdin"]

        if mode != "password":
            sudo_pick = ui.select(t("ob_sudo_prompt"), [
                ("nopasswd", t("ob_sudo_nopass"), t("ob_sudo_nopass_hint")),
                ("password", t("ob_sudo_pass"), t("ob_sudo_pass_hint")),
            ], default=0) or "nopasswd"
            sudo_mode = sudo_pick
            if sudo_mode == "password":
                unix_pw = _prompt_unix_password("ob_sudo_pw_prompt")
                provision_args += ["--password-stdin"]

        provision_args += ["--sudo-mode", sudo_mode]
        with ui.Spinner(t("rem_provisioning", user=user)):
            _run_provision_with_stdin(repo_root, provision_args, unix_pw)

        result["sudo_mode"] = sudo_mode

        if mode == "tailscale":
            ui.step_header(t("ob_step_tailscale"))
            ts_ok = install_tailscale(ssh=True)
            ts_ip = _detect_tailscale_ipv4() if ts_ok else ""
            if ts_ip:
                ui.note_box(t("ob_ssh_ts_test_title"), [
                    t("ob_ssh_test_line1"),
                    f"  ssh {user}@{ts_ip}",
                    t("ob_ssh_ts_test_line2"),
                ])
                if ui.confirm(t("ob_ssh_ts_confirm"), default=False):
                    with ui.Spinner(t("rem_hardening_ssh")):
                        run_cmd(
                            ["bash", str(repo_root / "system/ssh.sh"), "harden", user, "--auth-mode", "tailscale", "--verified"],
                            cwd=repo_root, capture=True,
                        )
                    ui.ok(t("ob_ssh_ts_locked_ok"))
                    result.update({"changed": True, "auth_mode": "tailscale", "tailscale_only": True, "ssh_port": cur_port})
                    return result
            ui.warn(t("ob_ssh_ts_fallback"))
            fb = ui.select(t("ob_ssh_ts_next"), [("other", t("ob_ssh_ts_pick_other")), ("skip", t("ob_ssh_skip"))], default=0)
            if fb == "other":
                continue
            return result

        # Stage PasswordAuthentication yes temporarily if base image disabled it (cloud-init hosts)
        if mode == "password":
            run_cmd(["bash", str(repo_root / "system/ssh.sh"), "stage-password"], cwd=repo_root, capture=True)

        # Custom SSH port staging for github / create / password modes (None = preserve current port)
        custom_port = _prompt_custom_ssh_port(cur_port)
        if custom_port is not None:
            with ui.Spinner(t("ob_ssh_staging_port", port=custom_port)):
                run_cmd(["bash", str(repo_root / "system/ssh.sh"), "stage-port", str(custom_port), str(cur_port)], cwd=repo_root, capture=True)

        since_ts = max(0, int(time.time()) - 2)
        pub_ip = detect_public_ipv4() or "<VPS_IP>"
        test_port = str(custom_port) if custom_port is not None else str(cur_port)
        ssh_cmd = f"ssh -p {test_port} {user}@{pub_ip}" if test_port != "22" else f"ssh {user}@{pub_ip}"
        auth_arg = "password" if mode == "password" else "key"

        ui.note_box(t("ob_ssh_test_title"), [t("ob_ssh_test_line1"), f"  {ssh_cmd}", t("ob_ssh_test_line2")])

        while True:
            ui.pause()
            verified = False
            try:
                with ui.Spinner(t("ob_ssh_checking_log")):
                    verify_cmd = ["bash", str(repo_root / "system/ssh.sh"), "verify-recent", user, str(since_ts), "--auth-mode", auth_arg]
                    if custom_port is not None:
                        verify_cmd += ["--port", str(custom_port)]
                    res = run_cmd(verify_cmd, cwd=repo_root, check=False, capture=True)
                    verified = res.returncode == 0
                    if not verified:
                        raise RuntimeError("not seen")
            except Exception:
                verified = False

            if verified:
                harden_cmd = ["bash", str(repo_root / "system/ssh.sh"), "harden", user, "--auth-mode", auth_arg]
                if custom_port is not None:
                    harden_cmd += ["--port", str(custom_port)]
                harden_cmd.append("--verified")
                with ui.Spinner(t("rem_hardening_ssh")):
                    run_cmd(harden_cmd, cwd=repo_root, capture=True)
                ui.ok(t("ob_ssh_pw_locked_ok") if auth_arg == "password" else t("ob_ssh_locked_ok"))
                result.update({"changed": True, "auth_mode": auth_arg, "ssh_port": int(test_port), "tailscale_only": False})
                return result

            next_step = ui.select(
                t("ob_ssh_not_seen", user=user),
                [("retry", t("ob_ssh_retry")), ("skip", t("ob_ssh_skip"))],
                default=0,
            )
            if next_step != "retry":
                run_cmd(["bash", str(repo_root / "system/ssh.sh"), "unstage"], cwd=repo_root, check=False, capture=True)
                result.update({"changed": False, "auth_mode": auth_arg, "ssh_port": cur_port})
                return result


def _prompt_projects_dir() -> str:
    pick = ui.select(t("ob_proj_dir_prompt"), [
        ("Github", "~/Github", t("ob_proj_dir_gh_hint")),
        ("Gitlab", "~/Gitlab", t("ob_proj_dir_gl_hint")),
        ("Projects", "~/Projects", t("ob_proj_dir_gen_hint")),
        ("__custom__", t("ob_proj_dir_custom"), t("ob_proj_dir_custom_hint")),
    ], default=0) or "Github"
    if pick != "__custom__":
        return pick
    return ui.prompt_text(
        t("ob_proj_dir_enter"),
        default="Projects",
        validator=lambda v: None if is_valid_folder_name(v) else t("ob_proj_dir_err"),
    )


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


def _folders_for_role(role: str, has_workspace: bool, projects_dir: str = "Github") -> list[str]:
    if role == "security":
        return ["Server"]
    p_dir = projects_dir if is_valid_folder_name(projects_dir) else "Github"
    if role == "web":
        return ["Server", p_dir]
    folders = ["Server", p_dir]
    if has_workspace:
        folders.append("Workspace")
    return folders


def _prompt_deploy_engine(ram_mb: int) -> str:
    lang = get_lang()
    opts: list[tuple[str, str, str]] = []
    for spec in ENGINE_SPECS:
        title = spec.title_ru if lang == "ru" else spec.title_en
        hint = spec.hint_ru if lang == "ru" else spec.hint_en
        opts.append((spec.id, title, hint))
    while True:
        picked = ui.select(t("ob_engine_prompt"), opts, default=0) or "openship"
        spec = get_engine(picked)
        if spec and ram_mb > 0 and ram_mb < spec.min_ram_mb:
            ui.warn(t("eng_low_ram", engine=picked, ram=ram_mb, min_ram=spec.min_ram_mb))
            if not ui.confirm(t("eng_low_ram_continue", engine=picked), default=False):
                continue
        return picked


def run_onboard(
    repo_root: Path = REPO_ROOT,
    role: str | None = None,
    preset: str | None = None,
    engine: str | None = None,
    user: str | None = None,
    non_interactive: bool = False,
) -> int:
    if not require_root():
        return 1

    # Read-only brownfield pre-flight scan BEFORE any host mutation
    pf = collect_preflight(repo_root, resolve_data_dir(repo_root))
    hard_blocks = evaluate_hard_blocks(pf)
    if hard_blocks:
        ui.error_box(t("pf_blocked_title"), "\n".join(hard_blocks))
        return 1

    ram_mb = detect_ram_mb()
    low_ram = 0 < ram_mb < 3000

    chosen_role = role or ("web" if (preset or engine) else "")
    chosen_engine = engine if engine in DEPLOY_ENGINES else ""
    want_shell = False
    shell_style = "nerd"
    want_motd = False
    projects_dir = "Github"
    ips_engine = "fail2ban"
    ssh_changed = False
    ssh_auth_mode = "key"
    ssh_port = int(_detect_ssh_port())
    sudo_mode = "nopasswd"
    ssh_tailscale_only = False
    chosen_preset = resolve_preset_name(preset) if preset else ""
    profiles: list[str] = []
    domain = ""
    acme_email = ""
    ai_tools: list[str] = []
    workspace_repo = ""
    want_tailscale = False
    target_user = ""
    pf_decisions: dict[str, object] = {
        "firewall_mode": "external" if pf.get("competing_firewalls") else "ufw",
        "docker_user_extra_ports": list(pf.get("user_docker_ports") or []),
        "stop_host_proxies": [],
        "keep_ssh_config": False,
        "keep_existing_web_ports": True,
        "earlyoom_avoid_extra": "",
        "abort": False,
    }

    if not non_interactive:
        passport = collect_server_passport()
        ui.intro(t("ob_title"), clear=True)
        ui.note_box(t("passport_title"), format_passport_lines(passport, get_lang()))

        # Brownfield conflict resolution (only prompts when real conflicts exist)
        pf_decisions = resolve_preflight_interactive(pf)
        if pf_decisions.get("abort"):
            ui.warn(t("cancel"))
            return 0

        # Optional post-language hardware benchmark (defaults to skip)
        bench_pick = ui.select(t("bench_ob_prompt"), [
            ("skip", t("bench_skip_title"), t("bench_skip_hint")),
            ("quick", t("bench_quick_title"), t("bench_quick_hint")),
            ("full", t("bench_full_title"), t("bench_full_hint")),
        ], default=0) or "skip"
        if bench_pick in ("quick", "full"):
            ui.step_header(t("bench_running"))
            rc_b = run_benchmark(bench_pick)
            ui.ok(t("bench_done")) if rc_b == 0 else ui.warn(t("bench_failed"))
            ui.pause()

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

        # Step 1: Flexible security, SSH & IPS choice
        print(ui.bar())
        ui.progress_trail(trail, 0)
        default_ssh_user = user or get_server_user() or "admin"
        if pf_decisions.get("keep_ssh_config"):
            ssh_res: dict[str, object] = {
                "changed": False, "user": "", "auth_mode": "key",
                "ssh_port": ssh_port, "sudo_mode": "nopasswd", "tailscale_only": False,
            }
        else:
            ssh_res = _local_ssh_setup(repo_root, default_user=default_ssh_user)
        ssh_changed = bool(ssh_res["changed"])
        ssh_auth_mode = str(ssh_res["auth_mode"])
        ssh_port = int(ssh_res["ssh_port"])
        sudo_mode = str(ssh_res["sudo_mode"])
        ssh_tailscale_only = bool(ssh_res["tailscale_only"])
        target_user = _resolve_target_user(
            provisioned_user=str(ssh_res["user"]),
            cli_user=user,
            role=chosen_role,
            non_interactive=False,
        )

        ips_engine = ui.select(t("ob_ips_prompt"), [
            ("fail2ban", t("ob_ips_f2b_title"), t("ob_ips_f2b_hint")),
            ("crowdsec", t("ob_ips_cs_title"), t("ob_ips_cs_hint")),
        ], default=0) or "fail2ban"

        # Step 2: Projects folder & clean terminal shell (only for web / agents / full)
        if chosen_role != "security":
            print(ui.bar())
            ui.progress_trail(trail, 1)
            projects_dir = _prompt_projects_dir()
            want_shell = ui.confirm(t("ob_shell_ask"), default=True)
            if want_shell:
                shell_style = ui.select(t("ob_shell_style_prompt", glyph="\uf07c"), [
                    ("nerd", t("ob_shell_nerd_title"), t("ob_shell_nerd_hint")),
                    ("plain", t("ob_shell_plain_title"), t("ob_shell_plain_hint")),
                ], default=0) or "nerd"
                want_motd = ui.confirm(t("ob_shell_motd_ask"), default=True)

        # Step 3: Lean engine-first Web stack & domain (only for web / full)
        if has_web:
            print(ui.bar())
            ui.progress_trail(trail, 2)
            if low_ram:
                ui.warn(t("ob_low_ram", ram=ram_mb))

            if chosen_preset == "docker-only" or pf_decisions.get("prefer_no_web_engine"):
                chosen_engine = "none"
            elif not chosen_engine:
                chosen_engine = _prompt_deploy_engine(ram_mb)

            if chosen_engine == "none":
                chosen_preset = "docker-only"
                profiles = []
            elif chosen_engine in ("dokploy", "coolify"):
                chosen_preset = "lean"
                addon_opts = [
                    ("postgres", t("addon_postgres")),
                    ("valkey", t("addon_valkey")),
                    ("rustfs", t("addon_rustfs")),
                    ("tailscale", t("addon_tailscale")),
                    ("wg-easy", t("addon_wg")),
                    ("proxy", t("addon_proxy")),
                    ("backup-cli", t("addon_backup_cli")),
                ]
                picked_addons = ui.multiselect(t("ob_step_addons"), addon_opts, selected=[])
                if "tailscale" in picked_addons:
                    want_tailscale = True
                    picked_addons.remove("tailscale")
                profiles = normalize_profiles(picked_addons, deploy_engine=chosen_engine)
            else:
                # Openship (default) or Caddy: Lean fast-start is default (#1)
                opt_lean = ("lean", t("preset_lean_title", engine=chosen_engine.title()), t("preset_lean_hint"))
                opt_lite = ("lite", t("preset_lite_title"), t("preset_lite_hint"))
                opt_std = ("standard", t("preset_standard_title"), t("preset_standard_hint"))
                opt_max = ("maximum", t("preset_maximum_title"), t("preset_maximum_hint"))
                opt_custom = ("custom", t("preset_custom_title"), t("preset_custom_hint"))
                preset_opts = [opt_lean, opt_lite, opt_std, opt_max, opt_custom]
                chosen_preset = chosen_preset or (ui.select(t("ob_step_preset"), preset_opts, default=0) or "lean")

                if chosen_preset == "custom":
                    lang = get_lang()
                    mod_opts = [
                        (k, ru if lang == "ru" else en)
                        for k, en, ru in ALL_MODULES
                        if k not in ("openship", "caddy") or k == chosen_engine
                    ]
                    profiles = normalize_profiles(
                        ui.multiselect(t("preset_custom_title"), mod_opts, selected=[chosen_engine]),
                        deploy_engine=chosen_engine,
                    )
                else:
                    profiles = resolve_preset_profiles(chosen_preset, chosen_engine)
                    addon_opts = []
                    if "postgres" not in profiles:
                        addon_opts.append(("postgres", t("addon_postgres")))
                    if "rustfs" not in profiles:
                        addon_opts.append(("rustfs", t("addon_rustfs")))
                    if "monitoring" not in profiles:
                        addon_opts.append(("monitoring", t("addon_monitoring")))
                    addon_opts.extend([
                        ("tailscale", t("addon_tailscale")),
                        ("wg-easy", t("addon_wg")),
                        ("proxy", t("addon_proxy")),
                    ])
                    if "backup-cli" not in profiles:
                        addon_opts.append(("backup-cli", t("addon_backup_cli")))
                    if "mail" not in profiles and chosen_engine == "openship":
                        addon_opts.append(("mail", t("addon_mail")))
                    if "monitoring" in profiles:
                        addon_opts.append(("beszel-agent", t("addon_beszel_agent")))
                    picked_addons = ui.multiselect(t("ob_step_addons"), addon_opts, selected=[])
                    if "tailscale" in picked_addons:
                        want_tailscale = True
                        picked_addons.remove("tailscale")
                    profiles = normalize_profiles(profiles + picked_addons, deploy_engine=chosen_engine)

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
                acme_email = ui.prompt_text(
                    t("ob_email_prompt"),
                    default=f"admin@{domain}",
                    validator=lambda v: None if is_valid_email(v) else t("ob_email_err"),
                )

        # Step 4: AI Agent Hub (only for agents / full)
        if has_agents:
            print(ui.bar())
            ui.progress_trail(trail, 3 if chosen_role == "full" else 2)
            ai_tools, workspace_repo, needs_private_net = prompt_ai_selection()
            if needs_private_net and not want_tailscale and not ssh_tailscale_only:
                want_tailscale = ui.confirm(t("ai_tailscale_offer"), default=False)

        # Final Plan Summary Card
        print(ui.bar())
        ui.progress_trail(trail, len(trail) - 1)
        folders = _folders_for_role(chosen_role, bool(workspace_repo), projects_dir)
        ips_lbl = "CrowdSec" if ips_engine == "crowdsec" else "Fail2Ban"
        ssh_lbl = f"{ssh_auth_mode} (port {ssh_port})" + (" · Tailscale-only" if ssh_tailscale_only else "")
        plan_lines = [
            f"{t('plan_role')}:    {t(f'role_{chosen_role}_title')}",
            f"{t('plan_user')}:    {target_user or 'root (fallback)'}",
            f"{t('plan_security')}: {ssh_lbl} · {ips_lbl}",
            f"{t('plan_folders')}: {', '.join('~/' + f for f in folders) if target_user else str(repo_root)}",
        ]
        if want_shell:
            motd_tag = " + MOTD" if want_motd else ""
            plan_lines.append(f"{t('plan_shell')}:  zsh + Starship ({shell_style}{motd_tag})")
        if has_web:
            web_detail = f"{chosen_engine} / {chosen_preset}" + (f" ({', '.join(profiles)})" if profiles else "")
            plan_lines.append(f"{t('plan_web')}:    {web_detail}")
            if domain:
                plan_lines.append(f"{t('plan_domain')}:   {domain}")
        if has_agents:
            plan_lines.append(f"{t('plan_ai')}:      {', '.join(ai_tools) if ai_tools else 'foundation + RAM guard'}")
            if workspace_repo:
                plan_lines.append(f"{t('plan_ws')}:     {workspace_repo}")
        if want_tailscale and not ssh_tailscale_only:
            plan_lines.append("+ Tailscale (opt-in)")

        ui.note_box(t("plan_title"), plan_lines)
        if not ui.confirm(t("plan_confirm"), default=True):
            ui.warn(t("cancel"))
            return 0
    else:
        chosen_role = chosen_role or "web"
        if chosen_role in ("web", "full"):
            busy_80_443 = any(p in (80, 443) for p, _ in (pf.get("busy_web_ports") or []))
            if chosen_preset == "docker-only" or (busy_80_443 and not engine and not pf_decisions.get("stop_host_proxies")):
                if busy_80_443 and not engine and chosen_preset != "docker-only":
                    ui.warn(t("pf_busy_keep_hint"))
                chosen_engine = chosen_engine or "none"
                chosen_preset = "docker-only"
                profiles = []
            else:
                chosen_engine = chosen_engine or "openship"
                chosen_preset = chosen_preset or ("lean" if chosen_engine in ("dokploy", "coolify", "none") else ("lite" if low_ram else "standard"))
                profiles = resolve_preset_profiles(chosen_preset, chosen_engine)
        else:
            chosen_engine = "none"
        if user and (not is_valid_linux_user(user) or not get_user_home(user)):
            ui.err(f"Target user does not exist or is invalid: {user}")
            return 1
        target_user = _resolve_target_user(provisioned_user="", cli_user=user, role=chosen_role, non_interactive=True)

    has_web = chosen_role in ("web", "full")
    has_agents = chosen_role in ("agents", "full")
    if not chosen_engine:
        chosen_engine = "none"

    if (want_shell or has_agents) and not target_user:
        ui.err(t("ai_no_user"))
        return 1

    user_home = get_user_home(target_user) if target_user else None
    has_local_state = (repo_root / ".env").is_file() or (repo_root / "state.json").is_file()
    if has_local_state:
        data_dir = repo_root
    elif user_home and str(repo_root) in ("/opt/serverup", "/opt/server"):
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

    folders = _folders_for_role(chosen_role, bool(workspace_repo), projects_dir)
    run_env = dict(os.environ, SERVERUP_DATA_DIR=str(data_dir), SERVER_ENV_FILE=str(data_dir / ".env"))
    if target_user:
        run_env["SERVERUP_USER"] = target_user
    if pf_decisions.get("earlyoom_avoid_extra"):
        run_env["EARLYOOM_AVOID_EXTRA"] = str(pf_decisions["earlyoom_avoid_extra"])

    try:
        for proxy_unit in list(pf_decisions.get("stop_host_proxies") or []):
            run_cmd(["systemctl", "disable", "--now", str(proxy_unit)], check=False, capture=True)

        if target_user:
            with ui.Spinner(t("ob_step_folders")):
                run_cmd(
                    ["bash", str(repo_root / "system/shell.sh"), target_user, "--folders", ",".join(folders), "--folders-only"],
                    cwd=repo_root, capture=True,
                )

        # Persist canonical security, engine & layout state BEFORE system/harden.sh executes
        prev_st = load_server_state(data_dir)
        prev_sec = get_security_settings(data_dir)
        merged_state = {
            **prev_st,
            "role": chosen_role,
            "user": target_user,
            "deploy_engine": chosen_engine if has_web else str(prev_st.get("deploy_engine", "none")),
            "firewall_mode": str(pf_decisions.get("firewall_mode") or prev_sec["firewall_mode"]),
            "docker_user_extra_ports": list(pf_decisions.get("docker_user_extra_ports") or prev_sec["docker_user_extra_ports"]),
            "keep_existing_web_ports": bool(pf_decisions.get("keep_existing_web_ports", True)),
            "projects_dir": prev_sec["projects_dir"] if ((non_interactive or chosen_role == "security") and prev_st.get("projects_dir")) else projects_dir,
            "earlyoom_avoid_extra": str(pf_decisions.get("earlyoom_avoid_extra") or prev_st.get("earlyoom_avoid_extra", "")),
            "ips_engine": prev_sec["ips_engine"] if (non_interactive and prev_st.get("ips_engine")) else ips_engine,
            "ssh_auth_mode": ssh_auth_mode if ssh_changed else (prev_sec["ssh_auth_mode"] if prev_st.get("ssh_auth_mode") else ssh_auth_mode),
            "ssh_port": ssh_port if ssh_changed else (prev_sec["ssh_port"] if prev_sec["ssh_port"] else 0),
            "sudo_mode": sudo_mode if ssh_changed else (prev_sec["sudo_mode"] if prev_st.get("sudo_mode") else sudo_mode),
            "ssh_tailscale_only": ssh_tailscale_only if ssh_changed else bool(prev_st.get("ssh_tailscale_only", False)),
            "shell": want_shell if (not non_interactive or want_shell) else bool(prev_st.get("shell", False)),
            "shell_style": (shell_style if want_shell else str(prev_st.get("shell_style", "none"))),
            "motd_enabled": want_motd if not non_interactive else bool(prev_st.get("motd_enabled", False)),
            "web_enabled": has_web,
            "web_preset": chosen_preset if has_web else "",
            "agents_enabled": has_agents,
            "ai_tools": list(prev_st.get("ai_tools", [])),
            "workspace_repo": workspace_repo or str(prev_st.get("workspace_repo", "")),
            "tailscale_serve": list(prev_sec["tailscale_serve"]),
        }
        save_server_state(data_dir, merged_state, user=target_user)

        if has_web:
            with ui.Spinner(t("ob_step_secrets")):
                env_path = ensure_env_file(data_dir, template_root=repo_root, user=target_user)
                cur_env = read_env(env_path)
                env_updates: dict[str, str] = {
                    "DEPLOY_ENGINE": chosen_engine,
                    "COMPOSE_PROFILES": ",".join(profiles),
                    "SERVER_DOMAIN": domain,
                    "ACME_EMAIL": acme_email or (f"admin@{domain}" if domain else "admin@example.com"),
                }
                if not cur_env.get("TZ"):
                    env_updates["TZ"] = "UTC"
                if pf_decisions.get("earlyoom_avoid_extra"):
                    env_updates["EARLYOOM_AVOID_EXTRA"] = str(pf_decisions["earlyoom_avoid_extra"])
                set_env_vars(env_path, env_updates, user=target_user)
                ensure_secrets(env_path, user=target_user)
            if chosen_engine == "coolify":
                shift_coolify_colliding_ports(repo_root, data_dir, user=target_user)

        with ui.Spinner(t("ob_step_harden")):
            run_cmd(["bash", str(repo_root / "system/harden.sh")], cwd=repo_root, capture=True, env=run_env)

        if want_shell and target_user:
            shell_cmd = ["bash", str(repo_root / "system/shell.sh"), target_user, "--style", shell_style, "--folders", ",".join(folders)]
            shell_cmd.append("--motd" if want_motd else "--no-motd")
            with ui.Spinner(t("ob_step_shell")):
                run_cmd(shell_cmd, cwd=repo_root, capture=True)

        if has_web:
            if "sso" in profiles:
                with ui.Spinner(t("ob_step_admin_pass")):
                    ensure_tinyauth_password(data_dir, template_root=repo_root, user=target_user)
            with ui.Spinner(t("ob_step_docker")):
                run_cmd(["bash", str(repo_root / "system/docker.sh")], cwd=repo_root, capture=True, env=run_env)
            if profiles:
                with ui.Spinner(t("ob_step_compose")):
                    compose_up(repo_root, data_dir, wait=True)
            if chosen_engine == "dokploy":
                with ui.Spinner(t("ob_step_engine", engine="Dokploy")):
                    run_cmd(["bash", str(repo_root / "system/engines.sh"), "dokploy-start"], cwd=repo_root, capture=True, env=run_env)
            elif chosen_engine == "coolify":
                active_ssh_port = str(merged_state["ssh_port"] or ssh_port or 22)
                with ui.Spinner(t("ob_step_engine", engine="Coolify")):
                    run_cmd(["bash", str(repo_root / "system/engines.sh"), "coolify-start"], cwd=repo_root, capture=True, env=run_env)
                    run_cmd(["bash", str(repo_root / "system/engines.sh"), "coolify-ssh-sync", active_ssh_port], cwd=repo_root, capture=True, env=run_env)
                    run_cmd(["bash", str(repo_root / "system/harden.sh")], cwd=repo_root, capture=True, env=run_env)
            elif chosen_engine in ("openship", "caddy") and domain:
                try:
                    with ui.Spinner(t("ob_step_routes")):
                        run_cmd(["bash", str(repo_root / "system/routes.sh")], cwd=repo_root, capture=True, env=run_env)
                except Exception as exc:
                    ui.warn(t("ob_routes_warn"))
                    ui.dim(str(exc).splitlines()[-1] if str(exc) else "")

        if has_agents and target_user:
            apply_ai_setup(repo_root, data_dir, target_user, ai_tools, workspace_repo, interactive=(not non_interactive))

        if want_tailscale and not ssh_tailscale_only:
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
