"""Interactive step-by-step VPS onboarding wizard (runs on the Linux VPS)."""

from __future__ import annotations

import os
from pathlib import Path
import subprocess
import time

from cli import ui
from cli.actions import (
    compose_up,
    detect_public_ipv4,
    fetch_github_keys,
    install_tailscale,
    require_root,
    run_cmd,
    run_doctor,
    show_access_card,
)
from cli.i18n import get_lang, t
from cli.state import (
    ALL_MODULES,
    PRESETS,
    REPO_ROOT,
    detect_ram_mb,
    ensure_env_file,
    ensure_secrets,
    ensure_tinyauth_password,
    ip_to_sslip,
    is_temp_domain,
    is_valid_domain,
    is_valid_github_user,
    is_valid_linux_user,
    normalize_profiles,
    read_env,
    set_env_vars,
)


def _detect_system_tz() -> str:
    tz_file = Path("/etc/timezone")
    if tz_file.is_file():
        val = tz_file.read_text(encoding="utf-8", errors="ignore").strip()
        if val:
            return val
    return "UTC"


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


def _local_ssh_setup(repo_root: Path) -> None:
    if _ssh_is_hardened():
        return
    if not ui.confirm(t("ob_ssh_check"), default=True):
        return

    user = ui.prompt_text(
        t("rem_user_prompt"),
        default="admin",
        validator=lambda v: None if is_valid_linux_user(v) else "Invalid username.",
    )
    gh = ui.prompt_text(
        t("rem_gh_prompt"),
        validator=lambda v: None if is_valid_github_user(v) else t("rem_gh_err"),
    )

    try:
        with ui.Spinner(t("rem_fetching_keys", gh=gh)):
            keys = fetch_github_keys(gh)
        if not keys:
            ui.err(t("rem_no_keys", gh=gh))
            return
        ui.ok(t("rem_keys_found", count=len(keys), gh=gh))
    except Exception as exc:
        ui.error_box(t("err_title"), str(exc))
        return

    with ui.Spinner(t("rem_provisioning", user=user)):
        run_cmd(
            ["bash", str(repo_root / "system/ssh.sh"), "provision", user, "--github", gh],
            cwd=repo_root,
            capture=True,
        )

    since_ts = max(0, int(time.time()) - 2)
    pub_ip = detect_public_ipv4() or "<VPS_IP>"
    ssh_port = _detect_ssh_port()
    ssh_cmd = f"ssh -p {ssh_port} {user}@{pub_ip}" if ssh_port != "22" else f"ssh {user}@{pub_ip}"

    ui.note_box(
        t("ob_ssh_test_title"),
        [
            t("ob_ssh_test_line1"),
            f"  {ssh_cmd}",
            t("ob_ssh_test_line2"),
        ],
    )

    while True:
        ui.pause()
        verified = False
        try:
            with ui.Spinner(t("ob_ssh_checking_log")):
                res = run_cmd(
                    ["bash", str(repo_root / "system/ssh.sh"), "verify-recent", user, str(since_ts)],
                    cwd=repo_root,
                    check=False,
                    capture=True,
                )
                verified = res.returncode == 0
                if not verified:
                    raise RuntimeError("not seen")
        except Exception:
            verified = False

        if verified:
            with ui.Spinner(t("rem_hardening_ssh")):
                run_cmd(
                    ["bash", str(repo_root / "system/ssh.sh"), "harden", user, "--verified"],
                    cwd=repo_root,
                    capture=True,
                )
            ui.ok(t("ob_ssh_locked_ok"))
            return

        ui.warn(t("ob_ssh_not_seen", user=user))
        next_step = ui.select(
            t("ob_ssh_not_seen", user=user),
            [
                ("retry", t("ob_ssh_retry")),
                ("skip", t("ob_ssh_skip")),
            ],
            default=0,
        )
        if next_step != "retry":
            return


def run_onboard(repo_root: Path = REPO_ROOT, preset: str | None = None, non_interactive: bool = False) -> int:
    if not require_root():
        return 1

    env_path = ensure_env_file(repo_root)
    cur_env = read_env(env_path)
    want_tailscale = False
    trail = [t("trail_ssh"), t("trail_stack"), t("trail_domain"), t("trail_apply")]

    if not non_interactive:
        ram_mb = detect_ram_mb()
        subtitle = f"{ram_mb} MB RAM" if ram_mb > 0 else ""
        ui.intro(t("ob_title"), subtitle, clear=True)

        ui.progress_trail(trail, 0)
        _local_ssh_setup(repo_root)

        print(ui.bar())
        ui.progress_trail(trail, 1)

        low_ram = 0 < ram_mb < 3000
        if low_ram:
            ui.warn(t("ob_low_ram", ram=ram_mb))

        # Step 1: Preset or custom modules (2-line options with calm dim hints)
        opt_app = ("app", t("preset_app_title"), t("preset_app_hint"))
        opt_lite = ("lite", t("preset_lite_title"), t("preset_lite_hint"))
        opt_base = ("base", t("preset_base_title"), t("preset_base_hint"))
        opt_full = ("full", t("preset_full_title"), t("preset_full_hint"))
        opt_custom = ("custom", t("preset_custom_title"), t("preset_custom_hint"))
        preset_options = (
            [opt_lite, opt_base, opt_app, opt_full, opt_custom]
            if low_ram
            else [opt_app, opt_lite, opt_base, opt_full, opt_custom]
        )
        chosen_preset = preset or ui.select(t("ob_step_preset"), preset_options, default=0)

        if chosen_preset == "custom":
            lang = get_lang()
            opts = [(k, ru if lang == "ru" else en) for k, en, ru in ALL_MODULES]
            default_sel = PRESETS["lite"] if low_ram else PRESETS["app"]
            profiles = normalize_profiles(ui.multiselect(t("preset_custom_title"), opts, selected=default_sel))
        else:
            profiles = list(PRESETS.get(chosen_preset or "app", PRESETS["app"]))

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

        # Step 2: Browser access / domain (only if openship is active)
        domain = ""
        acme_email = cur_env.get("ACME_EMAIL", "")
        if "openship" in profiles:
            print(ui.bar())
            ui.progress_trail(trail, 2)
            pub_ip = detect_public_ipv4()
            temp_dom = ip_to_sslip(pub_ip) if pub_ip else ""

            dom_opts: list[tuple[str, str, str]] = []
            if temp_dom:
                dom_opts.append(("temp", t("dom_temp_title", temp=temp_dom), t("dom_temp_hint")))
            dom_opts.append(("custom", t("dom_custom_title"), t("dom_custom_hint", ip=pub_ip or "VPS_IP")))

            dom_choice = ui.select(t("ob_step_domain"), dom_opts, default=0)
            if dom_choice == "temp" and temp_dom:
                domain = temp_dom
            else:
                if pub_ip:
                    ui.dim(t("dom_dns_hint", ip=pub_ip))
                cur_dom = cur_env.get("SERVER_DOMAIN", "")
                default_dom = cur_dom if is_valid_domain(cur_dom) else ""
                domain = ui.prompt_text(t("dom_enter"), default=default_dom, validator=lambda v: None if is_valid_domain(v) else t("dom_err"))

            if "mail" in profiles and is_temp_domain(domain):
                ui.warn(t("dom_mail_warn"))
                fix = ui.select(t("dom_mail_warn"), [
                    ("disable", t("dom_mail_disable", temp=domain)),
                    ("custom", t("dom_mail_custom")),
                ])
                if fix == "disable":
                    profiles = [p for p in profiles if p != "mail"]
                else:
                    if pub_ip:
                        ui.dim(t("dom_dns_hint", ip=pub_ip))
                    domain = ui.prompt_text(t("dom_enter"), validator=lambda v: None if is_valid_domain(v) and not is_temp_domain(v) else t("dom_err"))

            default_email = acme_email if (acme_email and acme_email != "admin@example.com") else f"admin@{domain}"
            acme_email = ui.prompt_text(t("ob_email_prompt"), default=default_email)

        tz = ui.prompt_text(t("ob_tz_prompt"), default=cur_env.get("TZ") or _detect_system_tz())

        # Pre-apply Plan Summary Card
        print(ui.bar())
        ui.progress_trail(trail, 3)
        plan_lines = [
            f"{t('plan_preset')}:   {chosen_preset}",
            f"{t('plan_modules')}:  {', '.join(profiles) if profiles else 'base (OS + Docker)'}",
            f"{t('plan_domain')}:   {domain or '—'}",
            f"{t('plan_tz')}:  {tz}",
        ]
        if want_tailscale:
            plan_lines.append("+ Tailscale")
        ui.note_box(t("plan_title"), plan_lines)
        if not ui.confirm(t("plan_confirm"), default=True):
            ui.warn(t("cancel"))
            return 0
    else:
        profiles = list(PRESETS.get(preset or "app", PRESETS["app"]))
        domain = cur_env.get("SERVER_DOMAIN", "")
        if domain == "example.com":
            domain = ""
        acme_email = cur_env.get("ACME_EMAIL", f"admin@{domain}" if domain else "admin@example.com")
        tz = cur_env.get("TZ", "UTC")

    # Apply everything cleanly with numbered step counters
    total_steps = 3 + (1 if "sso" in profiles else 0) + (1 if profiles else 0) + (1 if ("openship" in profiles and domain) else 0)
    cur_step = 0

    def step_label(msg: str) -> str:
        nonlocal cur_step
        cur_step += 1
        return f"[{cur_step}/{total_steps}] {msg}"

    try:
        with ui.Spinner(step_label(t("ob_step_secrets"))):
            set_env_vars(env_path, {
                "COMPOSE_PROFILES": ",".join(profiles),
                "SERVER_DOMAIN": domain,
                "ACME_EMAIL": acme_email or "admin@example.com",
                "TZ": tz,
            })
            ensure_secrets(env_path)

        with ui.Spinner(step_label(t("ob_step_harden"))):
            run_cmd(["bash", str(repo_root / "system/harden.sh")], cwd=repo_root, capture=True)

        if "sso" in profiles:
            with ui.Spinner(step_label(t("ob_step_admin_pass"))):
                ensure_tinyauth_password(repo_root)

        with ui.Spinner(step_label(t("ob_step_docker"))):
            run_cmd(["bash", str(repo_root / "system/docker.sh")], cwd=repo_root, capture=True)

        if profiles:
            with ui.Spinner(step_label(t("ob_step_compose"))):
                compose_up(repo_root, wait=True)

        if "openship" in profiles and domain:
            try:
                with ui.Spinner(step_label(t("ob_step_routes"))):
                    run_cmd(["bash", str(repo_root / "system/routes.sh")], cwd=repo_root, capture=True)
            except Exception as exc:
                ui.warn(t("ob_routes_warn"))
                ui.dim(str(exc).splitlines()[-1] if str(exc) else "")

        if want_tailscale:
            ui.step_header(t("ob_step_tailscale"))
            install_tailscale()
    except Exception as exc:
        ui.error_box(t("err_title"), str(exc))
        return 1

    print(ui.bar())
    ui.step_header(t("ob_step_doctor"))
    run_doctor(repo_root)

    print(ui.bar())
    show_access_card(repo_root)

    age_key = repo_root / ".age-identity"
    if "backup-cli" in profiles and age_key.is_file():
        ui.warn(t("ob_age_warn", path=age_key))

    ui.outro(t("ob_done"))
    return 0
