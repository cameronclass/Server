#!/usr/bin/env python3
"""serverup — Entry point for PC control mode, VPS server mode, and subcommands."""

from __future__ import annotations

import argparse
import os
from pathlib import Path
import subprocess
import sys

# Ensure repo root is on sys.path whether invoked via symlink or direct path
_REPO_ROOT = Path(os.environ.get("SERVERUP_HOME") or Path(__file__).resolve().parents[1]).resolve()
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from cli import APP_NAME, VERSION  # noqa: E402
from cli import ui  # noqa: E402
from cli.actions import (  # noqa: E402
    action_backups,
    action_connect_passkeys,
    action_create_db,
    action_create_s3,
    action_extras,
    action_health,
    action_hygiene,
    action_mail_webmail,
    action_switch_domain,
    action_toggle_modules,
    generate_redacted_report,
    run_docker_hygiene,
    run_doctor,
    show_access_card,
)
from cli.i18n import get_lang, set_lang, t  # noqa: E402
from cli.onboard import run_onboard  # noqa: E402
from cli.remote import run_pc_dashboard  # noqa: E402
from cli.state import (  # noqa: E402
    REPO_ROOT,
    active_profiles,
    load_user_config,
    read_env,
    save_user_config,
)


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
    ui.intro(f"{APP_NAME} v{VERSION}")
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
    # Installed in standard VPS paths (/opt/serverup or /opt/server) or invoked as root with .env
    if str(REPO_ROOT) in ("/opt/serverup", "/opt/server"):
        return True
    if os.geteuid() == 0 and (REPO_ROOT / ".env").is_file():
        return True
    return False


def _server_status_line(repo_root: Path) -> str:
    env = read_env(repo_root / ".env")
    domain = env.get("SERVER_DOMAIN") or ("без домена" if get_lang() == "ru" else "base / no domain")
    profiles = active_profiles(repo_root / ".env")
    parts = [domain, f"{len(profiles)} mod"]
    try:
        st = os.statvfs("/")
        if st.f_blocks > 0:
            pct = int((st.f_blocks - st.f_bfree) * 100 / st.f_blocks)
            parts.append(f"disk {pct}%")
    except Exception:
        pass
    try:
        r = subprocess.run(["docker", "ps", "-q"], capture_output=True, text=True, timeout=3)
        if r.returncode == 0:
            cnt = len([l for l in r.stdout.splitlines() if l.strip()])
            parts.append(f"{cnt} containers")
    except Exception:
        pass
    return " · ".join(parts)


def run_server_dashboard(repo_root: Path = REPO_ROOT) -> int:
    # First run on a fresh VPS without .env -> go straight into onboarding wizard
    if not (repo_root / ".env").is_file():
        return run_onboard(repo_root)

    while True:
        subtitle = _server_status_line(repo_root)
        ui.intro(f"{APP_NAME} v{VERSION}", subtitle, clear=True)

        profiles = set(active_profiles(repo_root / ".env"))
        opts: list[tuple[str, str]] = [
            ("urls", t("srv_act_urls")),
            ("modules", t("srv_act_modules")),
            ("domain", t("srv_act_domain")),
            ("passkeys", t("srv_act_passkeys")),
            ("db", t("srv_act_db")),
            ("s3", t("srv_act_s3")),
        ]
        if "mail" in profiles:
            opts.append(("mail", t("srv_act_mail")))
        opts.extend([
            ("backup", t("srv_act_backup")),
            ("health", t("srv_act_health")),
            ("hygiene", t("srv_act_hygiene")),
            ("extras", t("srv_act_extras")),
            ("exit", t("exit")),
        ])

        choice = ui.select(t("srv_menu_prompt"), opts, allow_cancel=True)
        if choice in (None, "exit"):
            return 0
        try:
            if choice == "urls":
                show_access_card(repo_root)
            elif choice == "modules":
                action_toggle_modules(repo_root)
            elif choice == "domain":
                action_switch_domain(repo_root)
            elif choice == "passkeys":
                action_connect_passkeys(repo_root)
            elif choice == "db":
                action_create_db(repo_root)
            elif choice == "s3":
                action_create_s3(repo_root)
            elif choice == "mail":
                action_mail_webmail(repo_root)
            elif choice == "backup":
                action_backups(repo_root)
            elif choice == "health":
                action_health(repo_root)
            elif choice == "hygiene":
                action_hygiene(repo_root)
            elif choice == "extras":
                action_extras(repo_root)
        except KeyboardInterrupt:
            ui.warn(t("cancel"))
        except Exception as exc:
            ui.error_box(t("err_title"), str(exc))
        ui.pause()


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog=APP_NAME, description="Minimalist bilingual VPS bootstrap & management CLI")
    p.add_argument("--version", action="version", version=f"{APP_NAME} {VERSION}")
    p.add_argument("--lang", choices=("en", "ru"), help="Force UI language")
    p.add_argument("--server", action="store_true", help="Force VPS server dashboard mode")
    p.add_argument("--pc", action="store_true", help="Force PC server manager mode")
    p.add_argument("--onboard", action="store_true", help="Launch interactive VPS setup wizard")
    p.add_argument("--preset", choices=("base", "lite", "app", "full"), help="Preset for --onboard")
    p.add_argument("--non-interactive", action="store_true", help="Apply preset without prompts")
    p.add_argument("--internal", choices=("hygiene",), help=argparse.SUPPRESS)
    p.add_argument("command", nargs="?", choices=("urls", "doctor", "report", "hygiene", "status"), help="Optional direct command")
    return p


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    if args.internal == "hygiene":
        return run_docker_hygiene(REPO_ROOT)

    _ensure_language(args.lang)

    if args.command == "urls":
        show_access_card(REPO_ROOT)
        return 0
    if args.command == "doctor":
        return run_doctor(REPO_ROOT)
    if args.command == "report":
        path = generate_redacted_report(REPO_ROOT)
        ui.ok(t("report_saved", path=path))
        return 0
    if args.command == "hygiene":
        return run_docker_hygiene(REPO_ROOT)
    if args.command == "status":
        subprocess.run(["docker", "ps", "--format", "table {{.Names}}\t{{.Status}}\t{{.Ports}}"])
        return 0

    if args.onboard:
        return run_onboard(REPO_ROOT, preset=args.preset, non_interactive=args.non_interactive)

    if _is_server_mode(args):
        return run_server_dashboard(REPO_ROOT)

    return run_pc_dashboard(REPO_ROOT, local_onboard_cb=lambda: run_onboard(REPO_ROOT))


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        print()
        sys.exit(130)
