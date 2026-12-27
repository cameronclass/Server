"""Interactive step-by-step VPS onboarding wizard (runs on the Linux VPS)."""

from __future__ import annotations

import os
from pathlib import Path
import subprocess

from cli import ui
from cli.actions import (
    compose_up,
    detect_public_ipv4,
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


def _optional_local_ssh_setup(repo_root: Path) -> None:
    if _ssh_is_hardened():
        return
    if not ui.confirm(t("ob_ssh_check"), default=False):
        return
    user = ui.prompt_text(t("rem_user_prompt"), default="admin", validator=lambda v: None if is_valid_linux_user(v) else "Invalid username.")
    gh = ui.prompt_text(t("rem_gh_prompt"), validator=lambda v: None if is_valid_github_user(v) else t("rem_gh_err"))
    with ui.Spinner(t("rem_provisioning", user=user)):
        run_cmd(["bash", str(repo_root / "system/ssh.sh"), "provision", user, "--github", gh], cwd=repo_root, capture=True)
    ui.warn(f"Keep this window open! Test 'ssh {user}@<VPS_IP>' in a second terminal, then run:")
    ui.info(f"  sudo {repo_root / 'system/ssh.sh'} harden {user}")


def run_onboard(repo_root: Path = REPO_ROOT, preset: str | None = None, non_interactive: bool = False) -> int:
    if not require_root():
        return 1

    env_path = ensure_env_file(repo_root)
    cur_env = read_env(env_path)
    want_tailscale = False

    if not non_interactive:
        ui.intro(t("ob_title"))
        _optional_local_ssh_setup(repo_root)

        # Step 1: Preset or custom modules
        chosen_preset = preset or ui.select(
            t("ob_step_preset"),
            [
                ("app", t("preset_app")),
                ("base", t("preset_base")),
                ("full", t("preset_full")),
                ("custom", t("preset_custom")),
            ],
            default=0,
        )
        if chosen_preset == "custom":
            lang = get_lang()
            opts = [(k, ru if lang == "ru" else en) for k, en, ru in ALL_MODULES]
            profiles = normalize_profiles(ui.multiselect(t("preset_custom"), opts, selected=PRESETS["app"]))
        else:
            profiles = list(PRESETS.get(chosen_preset or "app", PRESETS["app"]))

            # Step 2: Optional add-ons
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

        # Step 3: Browser access / domain (only if openship is active)
        domain = ""
        acme_email = cur_env.get("ACME_EMAIL", "")
        if "openship" in profiles:
            pub_ip = detect_public_ipv4()
            temp_dom = ip_to_sslip(pub_ip) if pub_ip else ""

            dom_opts: list[tuple[str, str]] = []
            if temp_dom:
                dom_opts.append(("temp", t("dom_temp", temp=temp_dom)))
            dom_opts.append(("custom", t("dom_custom")))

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
    else:
        profiles = list(PRESETS.get(preset or "app", PRESETS["app"]))
        domain = cur_env.get("SERVER_DOMAIN", "")
        if domain == "example.com":
            domain = ""
        acme_email = cur_env.get("ACME_EMAIL", f"admin@{domain}" if domain else "admin@example.com")
        tz = cur_env.get("TZ", "UTC")

    # Apply everything cleanly
    ui.step_header(t("ob_applying"))
    with ui.Spinner(t("ob_step_secrets")):
        updates = {
            "COMPOSE_PROFILES": ",".join(profiles),
            "SERVER_DOMAIN": domain,
            "ACME_EMAIL": acme_email or "admin@example.com",
            "TZ": tz,
        }
        set_env_vars(env_path, updates)
        ensure_secrets(env_path)

    with ui.Spinner(t("ob_step_harden")):
        run_cmd(["bash", str(repo_root / "system/harden.sh")], cwd=repo_root, capture=True)

    if "sso" in profiles:
        with ui.Spinner(t("ob_step_admin_pass")):
            ensure_tinyauth_password(repo_root)

    with ui.Spinner(t("ob_step_docker")):
        run_cmd(["bash", str(repo_root / "system/docker.sh")], cwd=repo_root, capture=True)

    if profiles:
        with ui.Spinner(t("ob_step_compose")):
            compose_up(repo_root, wait=True)

    routes_ok = True
    if "openship" in profiles and domain:
        try:
            with ui.Spinner(t("ob_step_routes")):
                run_cmd(["bash", str(repo_root / "system/routes.sh")], cwd=repo_root, capture=True)
        except subprocess.CalledProcessError:
            routes_ok = False
            ui.warn(t("ob_routes_warn"))

    if want_tailscale:
        ui.step_header(t("ob_step_tailscale"))
        install_tailscale()

    ui.step_header(t("ob_step_doctor"))
    run_doctor(repo_root)

    print(ui.bar())
    show_access_card(repo_root)

    age_key = repo_root / ".age-identity"
    if "backup-cli" in profiles and age_key.is_file():
        ui.warn(t("ob_age_warn", path=age_key))

    ui.outro(t("ob_done"))
    return 0 if routes_ok else 0
