#!/usr/bin/env python3
"""serverup — Entry point for PC fleet mode, VPS server dashboard, and direct commands."""

from __future__ import annotations

import argparse
import os
from pathlib import Path
import shutil
import subprocess
import sys

_REPO_ROOT = Path(os.environ.get("SERVERUP_HOME") or Path(__file__).resolve().parents[1]).resolve()
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from cli import APP_NAME, VERSION, ui
from cli.actions import (
    generate_redacted_report,
    run_docker_hygiene,
    run_doctor,
    show_access_card,
)
from cli.agents import action_agents_menu
from cli.catalog import DEPLOY_ENGINES
from cli.fleet import action_fleet_menu, run_fleet_sync
from cli.github import action_github_menu, get_github_badge
from cli.i18n import get_lang, set_lang, t
from cli.menus import (
    action_features_menu,
    action_health_menu,
    action_security_audit,
    action_self_update,
    action_settings_menu,
    action_web_menu,
)
from cli.security import action_security_menu
from cli.skillshare import action_skillshare_menu
from cli.voice import action_voice_menu
from cli.onboard import run_onboard
from cli.remote import run_pc_dashboard
from cli.state import (
    REPO_ROOT,
    active_profiles,
    detect_ram_mb,
    get_deploy_engine,
    get_security_settings,
    get_server_user,
    infer_server_role,
    is_server_configured,
    load_server_state,
    load_user_config,
    resolve_data_dir,
    save_user_config,
)
from cli.sysinfo import collect_server_passport, format_dashboard_passport, format_passport_lines


def _ensure_language(cli_lang: str | None) -> None:
    cfg = load_user_config()
    if cli_lang in ("en", "ru"):
        set_lang(cli_lang)
        if cfg.get("lang") != cli_lang:
            cfg["lang"] = cli_lang
            try:
                save_user_config(cfg)
            except OSError:
                pass
        return
    if cfg.get("lang") in ("en", "ru"):
        set_lang(cfg["lang"])
        return
    if not sys.stdin.isatty():
        set_lang("en")
        return
    ui.intro(f"{APP_NAME} v{VERSION}", clear=True)
    chosen = ui.select(t("lang_prompt"), [("en", "English"), ("ru", "Русский")], default=0) or "en"
    set_lang(chosen)
    cfg["lang"] = chosen
    try:
        save_user_config(cfg)
    except OSError:
        pass


def _is_server_mode(args: argparse.Namespace) -> bool:
    if args.server or args.onboard:
        return True
    if args.pc:
        return False
    if os.environ.get("SERVERUP_MODE") == "server":
        return True
    if os.uname().sysname != "Linux":
        return False
    if str(REPO_ROOT) in ("/opt/serverup", "/opt/server"):
        return True
    try:
        if os.geteuid() == 0 and is_server_configured(resolve_data_dir(REPO_ROOT)):
            return True
    except Exception:
        pass
    return False


def _has_web_surface(data_dir: Path) -> bool:
    st = load_server_state(data_dir)
    role = infer_server_role(data_dir)
    return (
        role in ("web", "full")
        or bool(st.get("web_enabled"))
        or get_deploy_engine(data_dir) != "none"
        or bool(active_profiles(data_dir / ".env"))
    )


def _has_voice_surface(data_dir: Path) -> bool:
    st = load_server_state(data_dir)
    tools = set(st.get("ai_tools") or [])
    return (
        bool(st.get("voice_enabled"))
        or bool(st.get("voice_domain"))
        or bool(st.get("speaches_domain"))
        or bool(tools & {"voice-asr", "speaches", "tinyasr"})
    )


def _has_skills_surface(data_dir: Path) -> bool:
    st = load_server_state(data_dir)
    tools = set(st.get("ai_tools") or [])
    return bool(st.get("skillshare_ui_enabled")) or bool(st.get("skills_repo")) or ("skillshare" in tools)


def _dashboard_passport(data_dir: Path) -> tuple[str, list[str]]:
    lang = get_lang()
    st = load_server_state(data_dir)
    sec = get_security_settings(data_dir)
    role = infer_server_role(data_dir)
    engine = get_deploy_engine(data_dir)
    user = get_server_user(data_dir)

    ips = "CrowdSec" if sec.get("ips_engine") == "crowdsec" else "Fail2Ban"
    port = int(sec.get("ssh_port") or 22)
    mode = str(sec.get("ssh_auth_mode") or "key")
    mode_lbl = t(f"plan_auth_{mode}") if mode in ("key", "password", "tailscale") else mode
    sec_summary = f"{mode_lbl} ({t('plan_port', port=port)}) · {ips}"
    if sec.get("ssh_tailscale_only"):
        sec_summary += f" · {t('plan_ts_only')}"

    active_labels = ["Защита" if lang == "ru" else "Security"]
    if st.get("shell") or shutil.which("starship"):
        active_labels.append("Терминал" if lang == "ru" else "Terminal")
    if _has_web_surface(data_dir):
        active_labels.append(engine.title() if engine != "none" else "Docker")
    if role in ("agents", "full") or st.get("agents_enabled"):
        active_labels.append("ИИ-агенты" if lang == "ru" else "AI Agents")
    if _has_voice_surface(data_dir):
        active_labels.append("Голос" if lang == "ru" else "Voice")
    if _has_skills_surface(data_dir):
        active_labels.append("SkillShare")
    try:
        ts_out = subprocess.check_output(["ip", "-4", "addr", "show", "dev", "tailscale0"], text=True, stderr=subprocess.DEVNULL, timeout=2)
        if "inet 100." in ts_out:
            active_labels.append("Tailscale")
    except Exception:
        pass
    gh_acct = get_github_badge(data_dir)
    if gh_acct:
        active_labels.append(f"GitHub @{gh_acct}")

    return format_dashboard_passport(
        collect_server_passport(),
        lang=lang,
        user=user,
        security_summary=sec_summary,
        active_summary=" · ".join(active_labels),
        reboot_required=Path("/var/run/reboot-required").is_file(),
    )


def build_main_menu_options(data_dir: Path) -> list[tuple[str, str, str]]:
    """Build dynamic plain-language main menu showing only active independent sections."""
    st = load_server_state(data_dir)
    role = infer_server_role(data_dir)
    has_web = _has_web_surface(data_dir)
    ai_only_tools = set(st.get("ai_tools") or []) - {"voice-asr", "speaches", "tinyasr", "skillshare"}
    has_agents = role in ("agents", "full") or bool(st.get("agents_enabled")) or bool(ai_only_tools)
    has_voice = _has_voice_surface(data_dir)
    has_skills = _has_skills_surface(data_dir)

    opts: list[tuple[str, str, str]] = []
    if has_web or has_agents or has_voice or has_skills:
        opts.append(("card", ui.ico("card", t("srv_act_card")), t("srv_act_card_hint")))
    if has_web:
        opts.append(("web", ui.ico("web", t("srv_act_web")), t("srv_act_web_hint")))
    if has_agents:
        opts.append(("ai", ui.ico("ai", t("srv_act_ai")), t("srv_act_ai_hint")))
    if has_voice:
        opts.append(("voice", ui.ico("voice", t("srv_act_voice")), t("srv_act_voice_hint")))
    if has_skills:
        opts.append(("skills", ui.ico("sync", t("srv_act_skills")), t("srv_act_skills_hint")))

    opts.extend([
        ("features", ui.ico("features", t("srv_act_features")), t("srv_act_features_hint")),
        ("health", ui.ico("health", t("srv_act_health")), t("srv_act_health_hint")),
        ("settings", ui.ico("settings", t("srv_act_settings")), t("srv_act_settings_hint")),
        ("exit", ui.ico("exit", t("exit")), ""),
    ])
    return opts


EXIT_QUIT = 42


def _run_elevated_action(repo_root: Path, action_name: str) -> None:
    if os.geteuid() != 0 and shutil.which("sudo"):
        res = subprocess.run(
            ["sudo", sys.executable, str(repo_root / "cli/main.py"), "--lang", get_lang(), "--run-action", action_name],
            check=False,
        )
        if res.returncode == EXIT_QUIT:
            raise ui.UserExit()
        return
    data_dir = resolve_data_dir(repo_root)
    try:
        if action_name == "web":
            action_web_menu(repo_root, data_dir)
        elif action_name == "ai":
            action_agents_menu(repo_root, data_dir)
        elif action_name == "voice":
            action_voice_menu(repo_root, data_dir)
        elif action_name == "skills":
            action_skillshare_menu(repo_root, data_dir)
        elif action_name == "features":
            action_features_menu(repo_root, data_dir)
        elif action_name == "lynis":
            action_security_audit()
        elif action_name == "security":
            action_security_menu(repo_root, data_dir)
        elif action_name == "fleet":
            action_fleet_menu(repo_root, data_dir)
    except ui.GoBack:
        return


def _elevate_exec_if_needed() -> None:
    if os.geteuid() != 0 and shutil.which("sudo"):
        os.execvp("sudo", ["sudo", sys.executable, str(Path(__file__).resolve()), *sys.argv[1:]])
def run_server_dashboard(repo_root: Path = REPO_ROOT) -> int:
    try:
        data_dir = resolve_data_dir(repo_root)
    except PermissionError:
        _elevate_exec_if_needed()
        ui.warn(t("perm_hint"))
        return 1
    except Exception as exc:
        ui.error_box(t("err_title"), str(exc))
        return 1

    if not is_server_configured(data_dir):
        _elevate_exec_if_needed()
        return run_onboard(repo_root)

    while True:
        try:
            st_cur = load_server_state(data_dir)
            if st_cur.get("shell_style") == "plain":
                ui.set_icon_mode("plain")
            box_title, box_lines = _dashboard_passport(data_dir)
            opts = build_main_menu_options(data_dir)
        except PermissionError:
            _elevate_exec_if_needed()
            ui.warn(t("perm_hint"))
            return 1

        ui.intro(f"{APP_NAME} v{VERSION}", clear=True)
        ui.note_box(box_title, box_lines)
        choice = ui.select(t("srv_menu_prompt"), opts, allow_cancel=True)
        if choice in (None, "exit"):
            return 0
        did_output = False
        try:
            if choice == "card":
                show_access_card(repo_root, data_dir)
                did_output = True
            elif choice == "web":
                if os.geteuid() != 0 and shutil.which("sudo"):
                    _run_elevated_action(repo_root, "web")
                else:
                    did_output = action_web_menu(repo_root, data_dir)
            elif choice == "ai":
                if os.geteuid() != 0 and shutil.which("sudo"):
                    _run_elevated_action(repo_root, "ai")
                else:
                    action_agents_menu(repo_root, data_dir)
            elif choice == "voice":
                if os.geteuid() != 0 and shutil.which("sudo"):
                    _run_elevated_action(repo_root, "voice")
                else:
                    action_voice_menu(repo_root, data_dir)
            elif choice == "skills":
                if os.geteuid() != 0 and shutil.which("sudo"):
                    _run_elevated_action(repo_root, "skills")
                else:
                    action_skillshare_menu(repo_root, data_dir)
            elif choice == "features":
                if os.geteuid() != 0 and shutil.which("sudo"):
                    _run_elevated_action(repo_root, "features")
                else:
                    did_output = action_features_menu(repo_root, data_dir)
            elif choice == "health":
                did_output = action_health_menu(repo_root, data_dir)
            elif choice == "settings":
                did_output = action_settings_menu(repo_root, data_dir)
        except ui.GoBack:
            did_output = False
        except KeyboardInterrupt:
            ui.warn(t("cancel"))
            did_output = True
        except PermissionError:
            ui.warn(t("perm_hint"))
            did_output = True
        except Exception as exc:
            ui.error_box(t("err_title"), str(exc))
            did_output = True
        if did_output:
            ui.pause()


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog=APP_NAME, description="Minimalist bilingual VPS bootstrap & management CLI")
    p.add_argument("--version", action="version", version=f"{APP_NAME} {VERSION}")
    p.add_argument("--lang", choices=("en", "ru"), help="Force UI language")
    p.add_argument("--server", action="store_true", help="Force VPS server dashboard mode")
    p.add_argument("--pc", action="store_true", help="Force PC server manager mode")
    p.add_argument("--onboard", action="store_true", help="Launch interactive VPS setup wizard")
    p.add_argument("--role", choices=("security", "web", "agents", "full"), help="Server role for --onboard")
    p.add_argument("--engine", choices=DEPLOY_ENGINES, help="Deploy engine for --onboard")
    p.add_argument("--domain", help="Public domain for Openship during --onboard")
    p.add_argument("--user", help="Target non-root Linux username for --onboard")
    p.add_argument("--to", dest="target_ref", default="", help="Target git tag or branch for `serverup update`")
    p.add_argument("--code-only", action="store_true", help="Update serverup code only (skip re-applying host security updates)")
    p.add_argument("--full", action="store_true", help="Force re-applying OS updates & security hardening during `serverup update`")
    p.add_argument("--non-interactive", action="store_true", help="Apply setup without prompts")
    p.add_argument("--internal", choices=("hygiene", "fleet-sync", "post-update"), help=argparse.SUPPRESS)
    p.add_argument("--run-action", choices=("web", "ai", "voice", "skills", "features", "lynis", "security", "fleet"), help=argparse.SUPPRESS)
    p.add_argument("command", nargs="?", choices=("urls", "doctor", "report", "hygiene", "status", "update", "github", "fleet"), help="Direct command")
    return p


def main(argv: list[str] | None = None) -> int:
    raw_argv = argv if argv is not None else sys.argv[1:]
    try:
        return _main_inner(argv)
    except ui.UserExit:
        return EXIT_QUIT if "--run-action" in raw_argv else 0
    except ui.GoBack:
        return 0
    except KeyboardInterrupt:
        print()
        ui.warn(t("cancel"))
        return 0


def _main_inner(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    if args.internal == "hygiene":
        return run_docker_hygiene(resolve_data_dir(REPO_ROOT))
    if args.internal == "fleet-sync":
        ok, _, _ = run_fleet_sync(resolve_data_dir(REPO_ROOT), pull=True, quiet=True)
        return 0 if ok else 1
    if args.internal == "post-update":
        from cli.menus import run_post_update_hooks
        _ensure_language(args.lang)
        return run_post_update_hooks(
            REPO_ROOT,
            run_harden=os.environ.get("SERVERUP_UPD_HARDEN") == "1",
            run_ssh=os.environ.get("SERVERUP_UPD_SSH") == "1",
            run_motd=os.environ.get("SERVERUP_UPD_MOTD") == "1",
            run_agents=os.environ.get("SERVERUP_UPD_AGENTS") == "1",
            run_webproxy=os.environ.get("SERVERUP_UPD_WEBPROXY") == "1",
        )

    _ensure_language(args.lang)

    if args.run_action:
        _run_elevated_action(REPO_ROOT, args.run_action)
        return 0

    if args.command == "update":
        if str(REPO_ROOT).startswith("/opt/") or not os.access(REPO_ROOT, os.W_OK):
            _elevate_exec_if_needed()
        return action_self_update(
            REPO_ROOT,
            target_ref=args.target_ref,
            apply_system=not args.code_only,
            force_system=args.full,
        )

    try:
        data_dir = resolve_data_dir(REPO_ROOT)
    except Exception as exc:
        ui.error_box(t("err_title"), str(exc))
        return 1

    if args.command == "github":
        if os.geteuid() != 0 and not shutil.which("gh"):
            _elevate_exec_if_needed()
        action_github_menu(data_dir)
        return 0
    if args.command == "fleet":
        if os.geteuid() != 0:
            _elevate_exec_if_needed()
        action_fleet_menu(REPO_ROOT, data_dir)
        return 0
    if args.command == "urls":
        show_access_card(REPO_ROOT, data_dir)
        return 0
    if args.command == "doctor":
        _elevate_exec_if_needed()
        return run_doctor(REPO_ROOT, data_dir)
    if args.command == "report":
        path = generate_redacted_report(data_dir)
        ui.ok(t("report_saved", path=path))
        return 0
    if args.command == "hygiene":
        _elevate_exec_if_needed()
        if os.geteuid() != 0:
            ui.err(t("need_root"))
            return 1
        return run_docker_hygiene(data_dir)
    if args.command == "status":
        box_title, box_lines = _dashboard_passport(data_dir)
        ui.intro(f"{APP_NAME} v{VERSION}")
        ui.note_box(box_title, box_lines)
        show_access_card(REPO_ROOT, data_dir)
        return 0

    if args.onboard:
        _elevate_exec_if_needed()
        return run_onboard(
            REPO_ROOT,
            role=args.role,
            engine=args.engine,
            domain=args.domain,
            user=args.user,
            non_interactive=args.non_interactive,
        )

    if _is_server_mode(args):
        return run_server_dashboard(REPO_ROOT)
    return run_pc_dashboard(REPO_ROOT, local_onboard_cb=lambda: run_onboard(REPO_ROOT))


if __name__ == "__main__":
    try:
        sys.exit(main())
    except ui.UserExit:
        sys.exit(0)
    except KeyboardInterrupt:
        print()
        sys.exit(130)
