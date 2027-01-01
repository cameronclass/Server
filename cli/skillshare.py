"""SkillShare hub: universal skills/rules repo sync + HTTPS/private Web UI (via cli.webproxy)."""

from __future__ import annotations

import os
from pathlib import Path
import re
import shutil
import subprocess

try:
    import pwd
except ImportError:
    pwd = None

from cli import ui
from cli.catalog import is_valid_repo_spec
from cli.i18n import t
from cli.state import (
    REPO_ROOT,
    get_security_settings,
    load_server_state,
    resolve_data_dir,
    save_server_state,
)
from cli.webproxy import (
    build_caddy_service_snippet,
    build_openship_service_vhost,
    build_traefik_service_yaml,
    clear_service_credentials,
    disable_web_service,
    enable_web_service,
    is_web_service_running,
    load_service_credentials,
    proxy_label,
    rebind_all_web_services_after_engine_switch,
    restart_web_service,
    run_all_web_services_doctor,
    save_service_credentials,
    service_access_lines,
    suggest_service_domains,
    teardown_service_proxy,
    verify_service_e2e,
)

SKILLSHARE_UI_PORT = 19420


def _chown_user(path: Path, user: str) -> None:
    if not user or pwd is None or os.geteuid() != 0:
        return
    try:
        pw = pwd.getpwnam(user)
        os.chown(path, pw.pw_uid, pw.pw_gid)
    except Exception:
        pass


# Thin backward-compatible facades delegating to cli.webproxy
def save_skillshare_ui_credentials(
    data_dir: Path, *, domain: str, username: str, password: str, proxy_mode: str, user: str = "",
) -> Path:
    return save_service_credentials(
        data_dir, "skillshare", domain=domain, username=username, password=password, proxy_mode=proxy_mode, user=user,
    )


def load_skillshare_ui_credentials(data_dir: Path) -> dict[str, str]:
    c = load_service_credentials(data_dir, "skillshare")
    return c.get("raw", {}) if c else {}


def clear_skillshare_ui_credentials(data_dir: Path) -> None:
    clear_service_credentials(data_dir, "skillshare")


def skillshare_ui_access_lines(data_dir: Path) -> list[str]:
    return service_access_lines(data_dir, "skillshare")


def _suggest_skillshare_domains(data_dir: Path, pub_ip: str = "") -> tuple[str, str]:
    return suggest_service_domains(data_dir, "skills", pub_ip=pub_ip)


def build_openship_skillshare_vhost(domain: str, htpasswd_container_path: str) -> str:
    return build_openship_service_vhost(domain, htpasswd_container_path, SKILLSHARE_UI_PORT, auth_realm="SkillShare")


def build_traefik_skillshare_yaml(
    domain: str, username: str, pw_hash: str, upstream_host: str,
    *, http_ep: str = "web", https_ep: str = "websecure", cert_resolver: str = "letsencrypt",
) -> str:
    return build_traefik_service_yaml(
        "skillshare", domain, username, pw_hash, upstream_host, SKILLSHARE_UI_PORT,
        http_ep=http_ep, https_ep=https_ep, cert_resolver=cert_resolver,
    )


def build_caddy_skillshare_snippet(domain: str, username: str, pw_hash: str, upstream_host: str) -> str:
    return build_caddy_service_snippet(domain, username, pw_hash, upstream_host, SKILLSHARE_UI_PORT)


def verify_skillshare_web_ui_e2e(
    domain: str, username: str, password: str, *, attempts: int = 4, delay_sec: float = 2.0, run_fn=subprocess.run,
) -> tuple[bool, str]:
    return verify_service_e2e(domain, username, password, attempts=attempts, delay_sec=delay_sec, run_fn=run_fn)


def teardown_skillshare_proxy(data_dir: Path) -> None:
    teardown_service_proxy(data_dir, "skillshare")


def rebind_skillshare_after_engine_switch(repo_root: Path, data_dir: Path, user: str = "") -> bool:
    return rebind_all_web_services_after_engine_switch(repo_root, data_dir, user=user) > 0


def run_skillshare_and_agents_doctor(repo_root: Path, data_dir: Path, *, auto_heal_prompt: bool = False) -> int:
    return run_all_web_services_doctor(repo_root, data_dir, auto_heal_prompt=auto_heal_prompt)


def enable_skillshare_web_ui(repo_root: Path, data_dir: Path, *, rotate_password_only: bool = False) -> bool:
    return enable_web_service(repo_root, data_dir, "skillshare", rotate_password_only=rotate_password_only)


def disable_skillshare_web_ui(repo_root: Path, data_dir: Path) -> None:
    disable_web_service(repo_root, data_dir, "skillshare")


def _run_agents_sh(repo_root: Path, args: list[str]) -> None:
    res = subprocess.run(
        ["bash", str(repo_root / "system/agents.sh"), *args],
        cwd=str(repo_root), stdin=subprocess.DEVNULL, capture_output=True, text=True, check=False,
    )
    if res.returncode != 0:
        raise RuntimeError((res.stderr or res.stdout or f"Exit code {res.returncode}").strip())


def _resolve_skills_repo_dir(data_dir: Path, user_home: Path, repo_spec: str = "") -> Path:
    st = load_server_state(data_dir)
    saved = str(st.get("skills_repo_dir") or "").strip()
    if saved and Path(saved).is_absolute():
        return Path(saved)
    tail = repo_spec.rstrip("/").rsplit("/", 1)[-1] if repo_spec else "skills-repo"
    if tail.endswith(".git"):
        tail = tail[:-4]
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}", tail):
        tail = "skills-repo"
    direct = user_home / tail
    if (direct / ".git").is_dir():
        return direct
    proj_dir = str(get_security_settings(data_dir).get("projects_dir") or "Github")
    return user_home / proj_dir / tail


def connect_skills_repo(repo_root: Path, data_dir: Path) -> bool:
    """Connect any GitHub skills/rules repo (plain skills repo OR full repo with install.sh)."""
    from cli.github import _get_gh_account, _resolve_actor, _run_as_user, setup_github_full

    actor = _resolve_actor(data_dir)
    if not actor:
        ui.err(t("ai_no_user"))
        return False
    user, user_home = actor

    gh_acct = _get_gh_account(user, user_home)
    if not gh_acct:
        ui.info(t("ss_need_gh"))
        if not setup_github_full(data_dir, force_login=True):
            return False

    st = load_server_state(data_dir)
    default_repo = str(st.get("skills_repo") or "").strip()
    repo_spec = ui.prompt_text(
        t("ss_repo_prompt"),
        default=default_repo,
        validator=lambda v: None if is_valid_repo_spec(v) else t("ai_repo_err"),
    )

    if os.geteuid() == 0 and not (shutil.which("skillshare") or (user_home / ".local/bin/skillshare").is_file()):
        with ui.Spinner(t("ai_installing_tool", name="SkillShare")):
            _run_agents_sh(repo_root, ["install", user, "skillshare"])

    target_dir = _resolve_skills_repo_dir(data_dir, user_home, repo_spec)
    if target_dir.is_symlink():
        raise RuntimeError(f"Refusing symlinked directory: {target_dir}")

    with ui.Spinner(t("ss_cloning", repo=repo_spec)):
        if (target_dir / ".git").is_dir():
            res = _run_as_user(user, user_home, ["git", "-C", str(target_dir), "pull", "--ff-only"], capture=True, timeout=45)
        else:
            target_dir.parent.mkdir(parents=True, exist_ok=True)
            _chown_user(target_dir.parent, user)
            if repo_spec.startswith(("https://", "git@")):
                res = _run_as_user(user, user_home, ["git", "clone", "--", repo_spec, str(target_dir)], capture=True, timeout=60)
            else:
                res = _run_as_user(user, user_home, ["gh", "repo", "clone", repo_spec, str(target_dir)], capture=True, timeout=60)
        if res.returncode != 0:
            raise RuntimeError((res.stderr or res.stdout or "clone failed").strip())

    rules_profile = str(st.get("skills_rules_profile") or "")
    installer = target_dir / "install.sh"
    if installer.is_file() and not installer.is_symlink():
        if ui.confirm(t("ss_run_installer_confirm", path=str(installer)), default=True):
            with ui.Spinner(t("ss_running_installer")):
                r_inst = _run_as_user(user, user_home, ["bash", str(installer)], capture=True, timeout=180)
            if r_inst.returncode != 0:
                raise RuntimeError((r_inst.stderr or r_inst.stdout or "install.sh failed").strip())
            update_rules_bin = user_home / ".local/bin/update-rules"
            if update_rules_bin.is_file():
                pick = ui.select(t("ss_rules_profile_prompt"), [
                    ("server", ui.ico("shield", t("ss_rules_server")), t("ss_rules_server_hint")),
                    ("main", ui.ico("terminal", t("ss_rules_main")), t("ss_rules_main_hint")),
                    ("skip", ui.ico("back", t("ai_pair_skip")), ""),
                ], default=0, allow_cancel=True)
                if pick in ("server", "main"):
                    rules_profile = pick
                    flag = "--server" if pick == "server" else "--main"
                    with ui.Spinner(t("ss_applying_rules")):
                        _run_as_user(user, user_home, [str(update_rules_bin), flag], capture=True, timeout=60)
    else:
        src_dir = target_dir / "skills" if (target_dir / "skills").is_dir() else target_dir
        with ui.Spinner(t("ai_skillshare_syncing")):
            _run_as_user(
                user, user_home,
                ["skillshare", "init", "--source", str(src_dir), "--no-copy", "--all-targets", "--no-git", "--no-skill"],
                capture=True, timeout=30,
            )
            _run_as_user(user, user_home, ["skillshare", "sync", "--all"], capture=True, timeout=60)

    st["skills_repo"] = repo_spec
    st["skills_repo_dir"] = str(target_dir)
    if rules_profile:
        st["skills_rules_profile"] = rules_profile
    ai_tools = set(st.get("ai_tools", []))
    ai_tools.add("skillshare")
    st["ai_tools"] = sorted(ai_tools)
    save_server_state(data_dir, st, user=user)
    ui.ok(t("ss_repo_connected", repo=repo_spec))
    return True


def sync_skills_and_rules(data_dir: Path) -> None:
    """Pull connected skills/rules repo (if any), run skillshare sync --all & update-rules."""
    from cli.github import _resolve_actor, _run_as_user

    actor = _resolve_actor(data_dir)
    if not actor:
        ui.err(t("ai_no_user"))
        return
    user, user_home = actor
    st = load_server_state(data_dir)
    repo_dir_str = str(st.get("skills_repo_dir") or "").strip()
    if repo_dir_str and (Path(repo_dir_str) / ".git").is_dir():
        with ui.Spinner(t("ss_pulling")):
            _run_as_user(user, user_home, ["git", "-C", repo_dir_str, "pull", "--ff-only"], capture=True, timeout=45)
    with ui.Spinner(t("ai_skillshare_syncing")):
        r = _run_as_user(user, user_home, ["skillshare", "sync", "--all"], capture=True, timeout=60)
        if r.returncode != 0:
            _run_as_user(user, user_home, ["skillshare", "sync"], capture=True, timeout=60)
    update_rules_bin = user_home / ".local/bin/update-rules"
    profile = str(st.get("skills_rules_profile") or "")
    if update_rules_bin.is_file() and profile in ("server", "main"):
        with ui.Spinner(t("ss_applying_rules")):
            _run_as_user(user, user_home, [str(update_rules_bin), f"--{profile}"], capture=True, timeout=60)
    ui.ok(t("ai_skillshare_synced"))


def action_skillshare_menu(repo_root: Path = REPO_ROOT, data_dir: Path | None = None) -> None:
    """Interactive SkillShare hub: universal HTTPS/private Web UI + skills/rules repo sync."""
    from cli.github import _resolve_actor, _run_as_user

    d_dir = data_dir or resolve_data_dir(repo_root)
    while True:
        st = load_server_state(d_dir)
        creds = load_service_credentials(d_dir, "skillshare")
        ui_dom = creds.get("domain", "")
        proxy_mode = creds.get("proxy_mode", "")
        ui_configured = bool(ui_dom) or proxy_mode == "local"
        ui_on = ui_configured and is_web_service_running("skillshare")
        repo = str(st.get("skills_repo") or "").strip()
        actor = _resolve_actor(d_dir)

        if ui_configured or repo:
            card_lines: list[str] = []
            if ui_dom:
                card_lines.append(f"{ui.icon('web')}  https://{ui_dom}  ({proxy_label(proxy_mode)} · {'ON' if ui_on else 'OFF'})")
            elif proxy_mode == "local":
                card_lines.append(f"{ui.icon('lock')}  {t('ss_ui_local_mode')}  ({'ON' if ui_on else 'OFF'})")
            if repo:
                card_lines.append(f"{ui.icon('github')}  {repo}")
            card_lines.append(f"{ui.icon('status')}  https://github.com/runkids/skillshare")
            ui.note_box(t("ss_menu_title"), card_lines)

        badge = ui_dom or (t("ss_ui_local_mode") if proxy_mode == "local" else "")
        opts: list[tuple[str, str]] = []
        if ui_configured and not ui_on:
            opts.append(("web_restart", ui.ico("sync", t("ss_act_web_restart"))))
        opts.append((
            "web_enable",
            f"{'●' if ui_on else '○'} {ui.ico('web', t('ss_act_web_on') if not ui_configured else t('ss_act_web_domain'))}"
            + (f" · {badge}" if badge else ""),
        ))
        if ui_configured:
            opts.append(("web_creds", ui.ico("key", t("ss_act_web_creds"))))
            if ui_dom:
                opts.append(("web_reset_pw", ui.ico("lock", t("ss_act_web_reset_pw"))))
            opts.append(("web_disable", ui.ico("remove", t("ss_act_web_off"))))

        opts.append((
            "repo",
            f"{'●' if repo else '○'} {ui.ico('github', t('ss_act_repo'))}" + (f" · {repo}" if repo else ""),
        ))
        opts.append(("sync", ui.ico("sync", t("ss_act_sync"))))
        opts.append(("doctor", ui.ico("check", t("ss_act_doctor"))))
        opts.append(("back", ui.ico("back", t("back"))))

        choice = ui.select(t("ss_menu_title"), opts, allow_cancel=True)
        if choice in (None, "back"):
            return
        try:
            if choice == "web_restart":
                restart_web_service(repo_root, d_dir, "skillshare")
                ui.pause()
            elif choice == "web_enable":
                enable_web_service(repo_root, d_dir, "skillshare", rotate_password_only=False)
                ui.pause()
            elif choice == "web_creds":
                lines = service_access_lines(d_dir, "skillshare")
                ui.note_box(t("card_skillshare_heading"), lines[1:] if len(lines) > 1 else [t("st_off")])
                ui.pause()
            elif choice == "web_reset_pw":
                enable_web_service(repo_root, d_dir, "skillshare", rotate_password_only=True)
                ui.pause()
            elif choice == "web_disable":
                if ui.confirm(t("ss_ui_disable_confirm"), default=False):
                    disable_web_service(repo_root, d_dir, "skillshare")
            elif choice == "repo":
                connect_skills_repo(repo_root, d_dir)
                ui.pause()
            elif choice == "sync":
                sync_skills_and_rules(d_dir)
                ui.pause()
            elif choice == "doctor":
                if actor:
                    _run_as_user(actor[0], actor[1], ["skillshare", "doctor"], capture=False, timeout=30)
                ui.pause()
        except ui.GoBack:
            continue
        except Exception as exc:
            ui.error_box(t("err_title"), str(exc))
            ui.pause()
