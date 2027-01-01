"""Streamlined VPS onboarding wizard: passport, smart defaults, single hosting engine, AI agents."""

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
    DEPLOY_ENGINES,
    ENGINE_SPECS,
    get_engine,
    ip_to_sslip,
    is_opsh_cloud_domain,
    is_temp_domain,
    is_valid_custom_ssh_port,
    is_valid_domain,
    is_valid_email,
    is_valid_folder_name,
    is_valid_github_user,
    is_valid_linux_user,
    is_valid_repo_spec,
    is_valid_ssh_pubkey,
    normalize_domain,
)
from cli.engines import LOCAL_DOMAIN_SENTINEL, start_openship_with_fallback
from cli.github import is_github_authenticated, setup_github_full
from cli.i18n import get_lang, t
from cli.menus import install_tailscale
from cli.preflight import collect_preflight, evaluate_hard_blocks, resolve_preflight_interactive
from cli.state import (
    REPO_ROOT,
    detect_ram_mb,
    ensure_env_file,
    get_security_settings,
    get_server_user,
    get_user_home,
    load_server_state,
    read_env,
    resolve_data_dir,
    save_server_state,
    set_env_vars,
    write_server_conf,
)
from cli.sysinfo import collect_server_passport, format_passport_lines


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
    return sorted(
        e.pw_name for e in pwd.getpwall()
        if e.pw_uid >= 1000 and e.pw_name != "nobody" and is_valid_linux_user(e.pw_name)
        and e.pw_dir.startswith("/home/") and Path(e.pw_dir).is_dir()
    )


def _prompt_unix_password(prompt_key: str) -> str:
    while True:
        pw1 = ui.prompt_text(t(prompt_key), secret=True, validator=lambda v: None if len(v) >= 1 else t("ob_pw_short"))
        if pw1 == ui.prompt_text(t("ob_pw_confirm"), secret=True):
            return pw1
        ui.warn(t("ob_pw_mismatch"))


def _prompt_custom_ssh_port(current_port: int = 22) -> int | None:
    if not ui.confirm(t("ob_ssh_port_ask"), default=False):
        return None
    raw = ui.prompt_text(
        t("ob_ssh_port_prompt"),
        default="2222" if current_port == 22 else str(current_port),
        validator=lambda v: None if is_valid_custom_ssh_port(v) else t("ob_ssh_port_err"),
    )
    return None if int(raw) == current_port else int(raw)


def _run_provision_with_stdin(repo_root: Path, args: list[str], password: str = "") -> None:
    res = subprocess.run(args, cwd=str(repo_root), input=(password + "\n") if password else None, capture_output=True, text=True, check=False)
    if res.returncode != 0:
        raise RuntimeError((res.stderr or "").strip() or (res.stdout or "").strip() or f"Exit code {res.returncode}")


def _local_ssh_setup(repo_root: Path, default_user: str = "", *, auto_start: bool = False) -> dict[str, object]:
    """Configure flexible SSH (4 modes + custom port + sudo choice) with strict anti-lockout."""
    cur_port = int(_detect_ssh_port())
    result: dict[str, object] = {"changed": False, "user": "", "auth_mode": "key", "ssh_port": cur_port, "sudo_mode": "nopasswd", "tailscale_only": False}
    if _ssh_is_hardened():
        try:
            out = subprocess.check_output(["sshd", "-T"], text=True, stderr=subprocess.DEVNULL, timeout=4)
            if "passwordauthentication yes" in out.splitlines():
                result.update({"auth_mode": "password", "sudo_mode": "password"})
        except Exception:
            pass
        return result
    if not auto_start and not ui.confirm(t("ob_ssh_check"), default=True):
        return result

    user = ui.prompt_text(t("rem_user_prompt"), default=default_user or "admin", validator=lambda v: None if is_valid_linux_user(v) else t("ob_user_err"))
    result["user"] = user

    while True:
        mode = ui.select(t("ob_ssh_key_mode"), [
            ("github", t("ob_ssh_mode_gh"), t("ob_ssh_mode_gh_hint")),
            ("create", t("ob_ssh_mode_create"), t("ob_ssh_mode_create_hint")),
            ("tailscale", t("ob_ssh_mode_ts"), t("ob_ssh_mode_ts_hint")),
            ("password", t("ob_ssh_mode_pw"), t("ob_ssh_mode_pw_hint")),
        ], default=0) or "github"

        provision_args = ["bash", str(repo_root / "system/ssh.sh"), "provision", user]
        unix_pw, sudo_mode = "", "nopasswd"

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
            ui.note_box(t("ob_ssh_create_title"), [t("ob_ssh_create_line1"), "  ssh-keygen -t ed25519 && cat ~/.ssh/id_ed25519.pub", t("ob_ssh_create_line2")])
            pubkey = ui.prompt_text(t("ob_ssh_paste_prompt"), validator=lambda v: None if is_valid_ssh_pubkey(v) else t("ob_ssh_paste_err"))
            provision_args += ["--key", pubkey]
        elif mode == "tailscale":
            provision_args += ["--no-key"]
        elif mode == "password":
            ui.warn(t("ob_ssh_pw_warn"))
            unix_pw, sudo_mode = _prompt_unix_password("ob_pw_prompt"), "password"
            provision_args += ["--password-stdin"]

        if mode != "password":
            sudo_mode = ui.select(t("ob_sudo_prompt"), [
                ("nopasswd", t("ob_sudo_nopass"), t("ob_sudo_nopass_hint")),
                ("password", t("ob_sudo_pass"), t("ob_sudo_pass_hint")),
            ], default=0) or "nopasswd"
            if sudo_mode == "password":
                unix_pw = _prompt_unix_password("ob_sudo_pw_prompt")
                provision_args += ["--password-stdin"]

        with ui.Spinner(t("rem_provisioning", user=user)):
            _run_provision_with_stdin(repo_root, provision_args + ["--sudo-mode", sudo_mode], unix_pw)
        result["sudo_mode"] = sudo_mode

        if mode == "tailscale":
            ui.step_header(t("ob_step_tailscale"))
            ts_ip = _detect_tailscale_ipv4() if install_tailscale(ssh=True) else ""
            if ts_ip:
                ui.note_box(t("ob_ssh_ts_test_title"), [t("ob_ssh_test_line1"), f"  ssh {user}@{ts_ip}", t("ob_ssh_ts_test_line2")])
                if ui.confirm(t("ob_ssh_ts_confirm"), default=False):
                    with ui.Spinner(t("rem_hardening_ssh")):
                        run_cmd(["bash", str(repo_root / "system/ssh.sh"), "harden", user, "--auth-mode", "tailscale", "--verified"], cwd=repo_root, capture=True)
                    ui.ok(t("ob_ssh_ts_locked_ok"))
                    result.update({"changed": True, "auth_mode": "tailscale", "tailscale_only": True, "ssh_port": cur_port})
                    return result
            ui.warn(t("ob_ssh_ts_fallback"))
            if ui.select(t("ob_ssh_ts_next"), [("other", t("ob_ssh_ts_pick_other")), ("skip", t("ob_ssh_skip"))], default=0) == "other":
                continue
            return result

        if mode == "password":
            run_cmd(["bash", str(repo_root / "system/ssh.sh"), "stage-password"], cwd=repo_root, capture=True)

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
            verify_cmd = ["bash", str(repo_root / "system/ssh.sh"), "verify-recent", user, str(since_ts), "--auth-mode", auth_arg]
            if custom_port is not None:
                verify_cmd += ["--port", str(custom_port)]
            verified = False
            try:
                with ui.Spinner(t("ob_ssh_checking_log")):
                    verified = run_cmd(verify_cmd, cwd=repo_root, check=False, capture=True).returncode == 0
                    if not verified:
                        raise RuntimeError("not seen")
            except Exception:
                verified = False

            if verified:
                harden_cmd = ["bash", str(repo_root / "system/ssh.sh"), "harden", user, "--auth-mode", auth_arg]
                if custom_port is not None:
                    harden_cmd += ["--port", str(custom_port)]
                with ui.Spinner(t("rem_hardening_ssh")):
                    run_cmd(harden_cmd + ["--verified"], cwd=repo_root, capture=True)
                ui.ok(t("ob_ssh_pw_locked_ok") if auth_arg == "password" else t("ob_ssh_locked_ok"))
                result.update({"changed": True, "auth_mode": auth_arg, "ssh_port": int(test_port), "tailscale_only": False})
                return result

            if ui.select(t("ob_ssh_not_seen", user=user), [("retry", t("ob_ssh_retry")), ("skip", t("ob_ssh_skip"))], default=0) != "retry":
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
    return ui.prompt_text(t("ob_proj_dir_enter"), default="Projects", validator=lambda v: None if is_valid_folder_name(v) else t("ob_proj_dir_err"))


def _resolve_target_user(*, provisioned_user: str, cli_user: str | None, role: str, non_interactive: bool) -> str:
    for candidate in (provisioned_user, cli_user or "", get_server_user()):
        if candidate and is_valid_linux_user(candidate) and get_user_home(candidate):
            return candidate
    existing = _list_regular_users()
    if non_interactive:
        return existing[0] if existing else ""
    if role == "security" and not existing:
        return ""
    opts: list[tuple[str, str]] = [(u, f"{u} (/home/{u})") for u in existing] + [("__new__", t("ob_target_user_create"))]
    if role == "security":
        opts.append(("__skip__", t("ob_ssh_skip")))
    pick = ui.select(t("ob_target_user_prompt"), opts, default=0)
    if pick in ("__skip__", None):
        return ""
    if pick == "__new__":
        new_user = ui.prompt_text(t("rem_user_prompt"), default="admin", validator=lambda v: None if is_valid_linux_user(v) else t("ob_user_err"))
        run_cmd(["adduser", "--disabled-password", "--gecos", "", new_user], capture=True)
        run_cmd(["usermod", "-aG", "sudo", new_user], capture=True)
        return new_user
    return pick


def _folders_for_role(role: str, has_workspace: bool, projects_dir: str = "Github") -> list[str]:
    if role == "security":
        return ["Server"]
    p_dir = projects_dir if is_valid_folder_name(projects_dir) else "Github"
    folders = ["Server", p_dir]
    if role in ("agents", "full") and has_workspace:
        folders.append("Workspace")
    return folders


def _prompt_deploy_engine(ram_mb: int) -> str:
    lang = get_lang()
    opts = [(s.id, s.title_ru if lang == "ru" else s.title_en, s.hint_ru if lang == "ru" else s.hint_en) for s in ENGINE_SPECS]
    while True:
        picked = ui.select(t("ob_engine_prompt"), opts, default=0) or "openship"
        spec = get_engine(picked)
        if spec and ram_mb > 0 and ram_mb < spec.min_ram_mb:
            ui.warn(t("eng_low_ram", engine=picked, ram=ram_mb, min_ram=spec.min_ram_mb))
            if not ui.confirm(t("eng_low_ram_continue", engine=picked), default=False):
                continue
        return picked


def _prompt_terminal_style() -> tuple[bool, str, bool]:
    """Single compact prompt replacing 3 separate terminal/font/MOTD questions."""
    pick = ui.select(t("ob_term_prompt"), [
        ("nerd", t("ob_term_nerd_title", glyph="\uf07c"), t("ob_term_nerd_hint")),
        ("plain", t("ob_term_plain_title"), t("ob_term_plain_hint")),
        ("no", t("ob_term_no_title"), t("ob_term_no_hint")),
    ], default=0) or "nerd"
    if pick == "no":
        return False, "none", False
    return True, pick, True


def _build_tune_options(
    *,
    chosen_role: str,
    chosen_engine: str,
    ips_engine: str,
    projects_dir: str,
    acme_email: str,
    ai_tools: list[str],
    workspace_repo: str,
    want_tailscale: bool,
    ssh_tailscale_only: bool,
    want_shell: bool,
    want_motd: bool,
) -> tuple[list[tuple[str, str]], list[str]]:
    """Build optional Plan Card tune entries AND matching button preview labels (never advertises hidden items)."""
    has_web = chosen_role in ("web", "full")
    has_agents = chosen_role in ("agents", "full")
    ru = get_lang() == "ru"

    opts: list[tuple[str, str]] = [
        ("ips", t("plan_tune_ips", ips="CrowdSec" if ips_engine == "crowdsec" else "Fail2Ban")),
    ]
    tags: list[str] = ["CrowdSec"]

    if chosen_role != "security":
        opts.append(("proj", t("plan_tune_proj", folder=projects_dir)))
        tags.append("папка" if ru else "folder")
    if has_web and chosen_engine == "openship":
        opts.append(("email", t("plan_tune_email", email=acme_email)))
        tags.append("email")
    if has_agents:
        has_ss = "skillshare" in ai_tools
        has_rtk = "rtk" in ai_tools
        opts.append(("skillshare", t("plan_tune_skillshare", state=t("sec_on") if has_ss else t("sec_off"))))
        opts.append(("rtk", t("plan_tune_rtk", state=t("sec_on") if has_rtk else t("sec_off"))))
        opts.append(("ws", t("plan_tune_ws", repo=workspace_repo or "—")))
        tags.extend(["Workspace", "RTK"])
        if not ssh_tailscale_only:
            opts.append(("ts", t("plan_tune_ts", state=t("sec_on") if want_tailscale else t("sec_off"))))
            tags.append("Tailscale")
    if want_shell:
        opts.append(("motd", t("sec_toggle_motd", state=t("sec_on") if want_motd else t("sec_off"))))
        tags.append("MOTD")
    opts.append(("back", t("back")))
    return opts, tags


def run_onboard(
    repo_root: Path = REPO_ROOT,
    role: str | None = None,
    engine: str | None = None,
    domain: str | None = None,
    user: str | None = None,
    non_interactive: bool = False,
) -> int:
    if not require_root():
        return 1

    chosen_domain = ""
    if domain:
        norm = normalize_domain(domain)
        if is_opsh_cloud_domain(norm):
            ui.err(t("dom_opsh_cloud_err"))
            return 1
        if not is_valid_domain(norm):
            ui.err(t("dom_err"))
            return 1
        chosen_domain = norm

    pf = collect_preflight(repo_root, resolve_data_dir(repo_root))
    hard_blocks = evaluate_hard_blocks(pf)
    if hard_blocks:
        ui.error_box(t("pf_blocked_title"), "\n".join(hard_blocks))
        return 1

    ram_mb = detect_ram_mb()
    chosen_role = role or ("web" if (engine or chosen_domain) else "")
    chosen_engine = engine if engine in DEPLOY_ENGINES else ("openship" if chosen_domain else "")
    want_shell, shell_style, want_motd, projects_dir = False, "nerd", False, "Github"
    ips_engine, ssh_changed, ssh_auth_mode, sudo_mode, ssh_tailscale_only = "fail2ban", False, "key", "nopasswd", False
    ssh_port = int(_detect_ssh_port())
    acme_email, ai_tools, workspace_repo, want_tailscale, target_user = "", [], "", False, ""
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
        ui.intro(t("ob_title"), clear=True)
        ui.note_box(t("passport_title"), format_passport_lines(collect_server_passport(), get_lang()))

        pf_decisions = resolve_preflight_interactive(pf)
        if pf_decisions.get("abort"):
            ui.warn(t("cancel"))
            return 0

        # Step 1: Role
        if not chosen_role:
            chosen_role = ui.select(t("ob_role_prompt"), [
                ("security", t("role_security_title"), t("role_security_hint")),
                ("web", t("role_web_title"), t("role_web_hint")),
                ("agents", t("role_agents_title"), t("role_agents_hint")),
                ("full", t("role_full_title"), t("role_full_hint")),
            ], default=0) or "security"

        has_web, has_agents = chosen_role in ("web", "full"), chosen_role in ("agents", "full")

        # SSH setup ONLY when SSH is not already hardened (auto-starts directly for security-only role)
        ssh_res = (
            {"changed": False, "user": "", "auth_mode": "key", "ssh_port": ssh_port, "sudo_mode": "nopasswd", "tailscale_only": False}
            if pf_decisions.get("keep_ssh_config")
            else _local_ssh_setup(
                repo_root,
                default_user=user or get_server_user() or "admin",
                auto_start=(chosen_role == "security"),
            )
        )
        ssh_changed, ssh_auth_mode, ssh_port = bool(ssh_res["changed"]), str(ssh_res["auth_mode"]), int(ssh_res["ssh_port"])
        sudo_mode, ssh_tailscale_only = str(ssh_res["sudo_mode"]), bool(ssh_res["tailscale_only"])
        target_user = _resolve_target_user(provisioned_user=str(ssh_res["user"]), cli_user=user, role=chosen_role, non_interactive=False)

        # Step 2: Single hosting platform + address (only for web / full)
        if has_web:
            if pf_decisions.get("prefer_no_web_engine"):
                chosen_engine = "none"
            elif not chosen_engine:
                chosen_engine = _prompt_deploy_engine(ram_mb)
            if chosen_engine == "openship":
                if not chosen_domain:
                    chosen_domain = prompt_domain_choice()
                if chosen_domain == LOCAL_DOMAIN_SENTINEL:
                    chosen_domain = ""
                    acme_email = "admin@openship.local"
                elif is_temp_domain(chosen_domain):
                    acme_email = f"admin@{chosen_domain}"
                else:
                    acme_email = ui.prompt_text(
                        t("ob_email_prompt"),
                        default=f"admin@{chosen_domain}",
                        validator=lambda v: None if is_valid_email(v) else t("ob_email_err"),
                    )

        # Step 3: AI Agents (2 crisp prompts for agents / full)
        if has_agents:
            ai_tools, workspace_repo, needs_private_net = prompt_ai_selection(quick=True)
            if needs_private_net and not want_tailscale and not ssh_tailscale_only:
                want_tailscale = ui.confirm(t("ai_tailscale_offer"), default=False)

        # Step 4: One-question clean terminal setup (only for web / agents / full)
        if chosen_role != "security":
            want_shell, shell_style, want_motd = _prompt_terminal_style()

        # Final Plan Card with optional fine-tune submenu (zero extra screens by default)
        while True:
            folders = _folders_for_role(chosen_role, bool(workspace_repo), projects_dir)
            ips_lbl = "CrowdSec" if ips_engine == "crowdsec" else "Fail2Ban"
            auth_lbl = t(f"plan_auth_{ssh_auth_mode}") if ssh_auth_mode in ("key", "password", "tailscale") else ssh_auth_mode
            ssh_lbl = f"{auth_lbl} ({t('plan_port', port=ssh_port)})" + (f" · {t('plan_ts_only')}" if ssh_tailscale_only else "")
            plan_lines = [
                f"{t('plan_role')}:    {t(f'role_{chosen_role}_title')}",
                f"{t('plan_user')}:    {target_user or t('plan_user_root')}",
                f"{t('plan_security')}: {ssh_lbl} · {ips_lbl}",
                f"{t('plan_folders')}: {', '.join('~/' + f for f in folders) if target_user else str(repo_root)}",
            ]
            if want_shell:
                sh_style_lbl = t("plan_shell_nerd") if shell_style == "nerd" else t("plan_shell_plain")
                motd_suffix = f" + {t('plan_shell_motd')}" if want_motd else ""
                plan_lines.append(f"{t('plan_shell')}:  zsh + Starship ({sh_style_lbl}{motd_suffix})")
            if has_web:
                plan_lines.append(f"{t('plan_web')}:    {chosen_engine}")
                if chosen_engine == "openship" and chosen_domain:
                    plan_lines.append(f"{t('plan_domain')}:   https://{chosen_domain}")
                    plan_lines.append(f"Email:      {acme_email}")
            if has_agents:
                plan_lines.append(f"{t('plan_ai')}:      {', '.join(ai_tools) if ai_tools else t('plan_ai_base')}")
                if workspace_repo:
                    plan_lines.append(f"{t('plan_ws')}:     {workspace_repo}")
            if want_tailscale and not ssh_tailscale_only:
                plan_lines.append(t("plan_ts_extra"))
            ui.note_box(t("plan_title"), plan_lines)

            tune_opts, tune_tags = _build_tune_options(
                chosen_role=chosen_role,
                chosen_engine=chosen_engine,
                ips_engine=ips_engine,
                projects_dir=projects_dir,
                acme_email=acme_email,
                ai_tools=ai_tools,
                workspace_repo=workspace_repo,
                want_tailscale=want_tailscale,
                ssh_tailscale_only=ssh_tailscale_only,
                want_shell=want_shell,
                want_motd=want_motd,
            )

            action = ui.select(t("plan_action_prompt"), [
                ("go", t("plan_start")),
                ("tune", t("plan_tune", items=", ".join(tune_tags))),
                ("cancel", t("plan_cancel")),
            ], default=0, allow_cancel=True)
            if action == "go":
                break
            if action != "tune":
                ui.warn(t("cancel"))
                return 0

            t_pick = ui.select(t("plan_tune_title"), tune_opts, default=0, allow_cancel=True)
            if t_pick == "ips":
                ips_engine = ui.select(t("ob_ips_prompt"), [
                    ("fail2ban", t("ob_ips_f2b_title"), t("ob_ips_f2b_hint")),
                    ("crowdsec", t("ob_ips_cs_title"), t("ob_ips_cs_hint")),
                ], default=0 if ips_engine == "fail2ban" else 1) or "fail2ban"
            elif t_pick == "proj":
                projects_dir = _prompt_projects_dir()
            elif t_pick == "email":
                acme_email = ui.prompt_text(
                    t("ob_email_prompt"),
                    default=acme_email,
                    validator=lambda v: None if is_valid_email(v) else t("ob_email_err"),
                )
            elif t_pick == "skillshare":
                if "skillshare" in ai_tools:
                    ai_tools = [x for x in ai_tools if x != "skillshare"]
                else:
                    ai_tools = [*ai_tools, "skillshare"]
            elif t_pick == "rtk":
                if "rtk" in ai_tools:
                    ai_tools = [x for x in ai_tools if x != "rtk"]
                else:
                    ai_tools = [*ai_tools, "rtk"]
            elif t_pick == "ws":
                workspace_repo = ui.prompt_text(
                    t("ai_repo_prompt"),
                    default=workspace_repo,
                    validator=lambda v: None if (not v or is_valid_repo_spec(v)) else t("ai_repo_err"),
                )
            elif t_pick == "ts":
                want_tailscale = not want_tailscale
            elif t_pick == "motd":
                want_motd = not want_motd
    else:
        chosen_role = chosen_role or "web"
        if chosen_role in ("web", "full"):
            busy_80_443 = any(p in (80, 443) for p, _ in (pf.get("busy_web_ports") or []))
            if busy_80_443 and not engine and not chosen_domain and not pf_decisions.get("stop_host_proxies"):
                ui.warn(t("pf_busy_keep_hint"))
                chosen_engine = "none"
            else:
                chosen_engine = chosen_engine or "openship"
        else:
            chosen_engine = "none"
        if user and (not is_valid_linux_user(user) or not get_user_home(user)):
            ui.err(f"Target user does not exist or is invalid: {user}")
            return 1
        target_user = _resolve_target_user(provisioned_user="", cli_user=user, role=chosen_role, non_interactive=True)

    has_web, has_agents = chosen_role in ("web", "full"), chosen_role in ("agents", "full")
    chosen_engine = chosen_engine or "none"
    profiles = ["caddy"] if (has_web and chosen_engine == "caddy") else []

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

    if non_interactive and has_web and chosen_engine == "openship":
        if not chosen_domain:
            existing_dom = normalize_domain(read_env(data_dir / ".env").get("SERVER_DOMAIN", ""))
            if is_valid_domain(existing_dom) and not is_opsh_cloud_domain(existing_dom):
                chosen_domain = existing_dom
            else:
                pub_ip = detect_public_ipv4()
                if not pub_ip:
                    ui.err(t("dom_err"))
                    return 1
                chosen_domain = ip_to_sslip(pub_ip)
        acme_email = read_env(data_dir / ".env").get("ACME_EMAIL", "").strip() or f"admin@{chosen_domain}"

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
                run_cmd(["bash", str(repo_root / "system/shell.sh"), target_user, "--folders", ",".join(folders), "--folders-only"], cwd=repo_root, capture=True)

        prev_st, prev_sec = load_server_state(data_dir), get_security_settings(data_dir)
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
            "ssh_port": ssh_port if ssh_changed else (prev_sec["ssh_port"] if prev_sec["ssh_port"] else (ssh_port if ssh_port != 22 else 0)),
            "sudo_mode": sudo_mode if ssh_changed else (prev_sec["sudo_mode"] if prev_st.get("sudo_mode") else sudo_mode),
            "ssh_tailscale_only": ssh_tailscale_only if ssh_changed else bool(prev_st.get("ssh_tailscale_only", False)),
            "open_mail_ports": bool(prev_st.get("open_mail_ports", False)),
            "openship_bootstrapped": bool(prev_st.get("openship_bootstrapped", False)),
            "shell": want_shell if (not non_interactive or want_shell) else bool(prev_st.get("shell", False)),
            "shell_style": shell_style if want_shell else str(prev_st.get("shell_style", "none")),
            "motd_enabled": want_motd if not non_interactive else bool(prev_st.get("motd_enabled", False)),
            "web_enabled": has_web,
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
                    "SERVER_DOMAIN": chosen_domain if chosen_engine == "openship" else "",
                    "ACME_EMAIL": acme_email if chosen_engine == "openship" else "",
                }
                if not cur_env.get("TZ"):
                    env_updates["TZ"] = "UTC"
                if pf_decisions.get("earlyoom_avoid_extra"):
                    env_updates["EARLYOOM_AVOID_EXTRA"] = str(pf_decisions["earlyoom_avoid_extra"])
                set_env_vars(env_path, env_updates, user=target_user)

        run_cmd(["bash", str(repo_root / "system/harden.sh")], cwd=repo_root, env=run_env, progress=t("ob_step_harden"))

        if want_shell and target_user:
            shell_cmd = ["bash", str(repo_root / "system/shell.sh"), target_user, "--style", shell_style, "--folders", ",".join(folders), "--motd" if want_motd else "--no-motd"]
            run_cmd(shell_cmd, cwd=repo_root, progress=t("ob_step_shell"))

        if has_web:
            run_cmd(["bash", str(repo_root / "system/docker.sh")], cwd=repo_root, env=run_env, progress=t("ob_step_docker"))
            if chosen_engine == "openship":
                start_openship_with_fallback(repo_root, data_dir, chosen_domain, acme_email, user=target_user)
                if merged_state["ssh_tailscale_only"]:
                    run_cmd(["bash", str(repo_root / "system/harden.sh")], cwd=repo_root, capture=True, env={**run_env, "SERVERUP_SKIP_UPGRADE": "1"})
            elif chosen_engine == "caddy":
                with ui.Spinner(t("ob_step_engine", engine="Caddy")):
                    compose_up(repo_root, data_dir, wait=True)
            elif chosen_engine == "dokploy":
                with ui.Spinner(t("ob_step_engine", engine="Dokploy")):
                    run_cmd(["bash", str(repo_root / "system/engines.sh"), "dokploy-start"], cwd=repo_root, capture=True, env=run_env)
            elif chosen_engine == "coolify":
                active_ssh_port = str(merged_state["ssh_port"] or ssh_port or 22)
                with ui.Spinner(t("ob_step_engine", engine="Coolify")):
                    run_cmd(["bash", str(repo_root / "system/engines.sh"), "coolify-start"], cwd=repo_root, capture=True, env=run_env)
                    run_cmd(["bash", str(repo_root / "system/engines.sh"), "coolify-ssh-sync", active_ssh_port], cwd=repo_root, capture=True, env=run_env)
                    run_cmd(["bash", str(repo_root / "system/harden.sh")], cwd=repo_root, capture=True, env=run_env)

        if want_tailscale and not ssh_tailscale_only:
            ui.step_header(t("ob_step_tailscale"))
            install_tailscale()

        if has_agents and target_user:
            apply_ai_setup(
                repo_root, data_dir, target_user, ai_tools, workspace_repo,
                interactive=(not non_interactive), tailscale_cb=install_tailscale,
            )

        if not non_interactive and target_user and chosen_role in ("web", "agents", "full"):
            if not is_github_authenticated(target_user) and ui.confirm(t("gh_onboard_offer"), default=False):
                setup_github_full(data_dir)
    except Exception as exc:
        ui.error_box(t("err_title"), str(exc))
        return 1

    print(ui.bar())
    ui.step_header(t("ob_step_doctor"))
    run_doctor(repo_root, data_dir)

    print(ui.bar())
    show_access_card(repo_root, data_dir)
    ui.outro(t("ob_done"))
    return 0
