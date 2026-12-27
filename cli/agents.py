"""AI Agent Hub operations: 4-layer catalog installation, skillshare & safe two-phase Workspace linking."""

from __future__ import annotations

import os
from pathlib import Path
import subprocess

from cli import ui
from cli.catalog import AI_TOOLS, detect_installed_tools, get_tool, tools_by_layer
from cli.i18n import get_lang, t
from cli.state import (
    REPO_ROOT,
    active_profiles,
    compute_effective_role,
    get_server_user,
    get_user_home,
    is_valid_repo_spec,
    load_server_state,
    save_server_state,
)


def _run_agents_sh(repo_root: Path, args: list[str], *, capture: bool = True) -> subprocess.CompletedProcess:
    cmd = ["bash", str(repo_root / "system/agents.sh"), *args]
    res = subprocess.run(cmd, cwd=str(repo_root), capture_output=capture, text=True, check=False)
    if res.returncode != 0:
        detail = (res.stderr or "").strip() or (res.stdout or "").strip() or f"Exit code {res.returncode}"
        raise RuntimeError(detail)
    return res


def ensure_gh_auth(user: str) -> bool:
    """Ensure GitHub CLI is authenticated as <user>; runs interactive login outside spinners."""
    user_home = get_user_home(user)
    if not user_home:
        return False
    env_prefix = [
        "runuser", "-u", user, "--", "env", "-i",
        f"HOME={user_home}", f"USER={user}", f"LOGNAME={user}",
        f"TERM={os.environ.get('TERM', 'xterm-256color')}",
        f"PATH={user_home}/.local/bin:/usr/local/bin:/usr/bin:/bin",
    ]
    chk = subprocess.run([*env_prefix, "gh", "auth", "status"], capture_output=True, text=True)
    if chk.returncode == 0:
        return True
    ui.info(t("ai_gh_login_hint"))
    res = subprocess.run([*env_prefix, "gh", "auth", "login", "--web", "-p", "https"])
    return res.returncode == 0


def link_workspace_two_phase(
    repo_root: Path,
    user: str,
    repo_spec: str,
    *,
    has_skillshare: bool = False,
    interactive: bool = True,
) -> bool:
    """Two-phase safe Workspace linking:
    1) Validate & clone/pull into ~/Workspace (triggering TTY gh auth if needed),
    2) Inspect ~/Workspace/install.sh and ask explicit confirmation BEFORE executing it,
       or sync via skillshare if no installer exists.
    """
    if not is_valid_repo_spec(repo_spec):
        ui.err(t("ai_repo_err"))
        return False

    if not repo_spec.startswith(("https://", "git@")) and interactive:
        if not ensure_gh_auth(user):
            ui.warn(t("ai_gh_login_skipped"))
            return False

    try:
        with ui.Spinner(t("ai_ws_cloning", repo=repo_spec)):
            _run_agents_sh(repo_root, ["workspace-clone", user, repo_spec], capture=True)
    except Exception as exc:
        ui.warn(t("ai_ws_clone_fail", err=str(exc).splitlines()[-1] if str(exc) else "failed"))
        return False

    user_home = get_user_home(user)
    installer = (user_home / "Workspace" / "install.sh") if user_home else None

    if installer and installer.is_file() and not installer.is_symlink():
        if interactive and ui.confirm(t("ai_ws_run_installer", path=str(installer)), default=True):
            try:
                with ui.Spinner(t("ai_ws_running_installer")):
                    _run_agents_sh(repo_root, ["workspace-run-installer", user], capture=True)
                ui.ok(t("ai_ws_ready"))
            except Exception as exc:
                ui.warn(t("ai_ws_installer_fail", err=str(exc).splitlines()[-1] if str(exc) else "failed"))
        else:
            ui.dim(t("ai_ws_installer_skipped", path=str(installer)))
    elif has_skillshare:
        try:
            with ui.Spinner(t("ai_skillshare_syncing")):
                _run_agents_sh(repo_root, ["skillshare-sync", user], capture=True)
            ui.ok(t("ai_skillshare_synced"))
        except Exception as exc:
            ui.warn(str(exc).splitlines()[-1] if str(exc) else "skillshare sync skipped")
    else:
        ui.ok(t("ai_ws_ready"))
    return True


def apply_ai_setup(
    repo_root: Path,
    data_dir: Path,
    user: str,
    selected_tools: list[str],
    workspace_repo: str = "",
    *,
    interactive: bool = True,
) -> tuple[list[str], list[str]]:
    """Install agent foundation, RAM guardrails, selected tools & optional Workspace.
    Returns (installed_ids, failed_ids). Never aborts whole run if one external installer fails.
    """
    with ui.Spinner(t("ai_step_foundation")):
        _run_agents_sh(repo_root, ["foundation", user], capture=True)

    with ui.Spinner(t("ai_step_guardrails")):
        _run_agents_sh(repo_root, ["guardrails", user], capture=True)

    installed: list[str] = []
    failed: list[str] = []
    for tool_id in selected_tools:
        tool = get_tool(tool_id)
        if not tool:
            continue
        title = tool.title_ru if get_lang() == "ru" else tool.title_en
        try:
            with ui.Spinner(t("ai_installing_tool", name=title)):
                _run_agents_sh(repo_root, ["install", user, tool_id], capture=True)
            installed.append(tool_id)
        except Exception as exc:
            failed.append(tool_id)
            ui.warn(t("ai_tool_failed", name=title, err=str(exc).splitlines()[-1] if str(exc) else "error"))

    if workspace_repo:
        link_workspace_two_phase(
            repo_root,
            user,
            workspace_repo,
            has_skillshare=("skillshare" in installed or "skillshare" in selected_tools),
            interactive=interactive,
        )

    st = load_server_state(data_dir)
    prev_tools = set(st.get("ai_tools", []))
    prev_tools.update(installed)
    has_web = bool(st.get("web_enabled")) or bool(active_profiles(data_dir / ".env"))
    st["ai_tools"] = sorted(prev_tools)
    st["web_enabled"] = has_web
    st["agents_enabled"] = True
    st["user"] = user
    if workspace_repo:
        st["workspace_repo"] = workspace_repo
    st["role"] = compute_effective_role(has_web=has_web, has_agents=True)
    save_server_state(data_dir, st, user=user)
    return installed, failed


def prompt_ai_selection(preselected: list[str] | None = None) -> tuple[list[str], str, bool]:
    """3 plain-language prompts covering all 4 layers.
    Returns (selected_tool_ids, workspace_repo, needs_tailscale).
    """
    lang = get_lang()
    pre = set(preselected or [])

    # Screen 1: CLI coding agents
    cli_opts = [
        (tool.id, tool.title_ru if lang == "ru" else tool.title_en, tool.hint_ru if lang == "ru" else tool.hint_en)
        for tool in tools_by_layer("cli")
    ]
    picked_cli = ui.multiselect(t("ai_pick_cli"), cli_opts, selected=[x for x in pre if x in {o[0] for o in cli_opts}])
    if "agy" in picked_cli:
        if ui.confirm(t("ai_pick_agy_swap"), default=("agy-swap" in pre or True)):
            picked_cli.append("agy-swap")

    # Screen 2: Phone/web apps & 24/7 assistants
    app_tools = tools_by_layer("ui") + tools_by_layer("assistant")
    app_opts = [
        (tool.id, tool.title_ru if lang == "ru" else tool.title_en, tool.hint_ru if lang == "ru" else tool.hint_en)
        for tool in app_tools
    ]
    picked_apps = ui.multiselect(t("ai_pick_apps"), app_opts, selected=[x for x in pre if x in {o[0] for o in app_opts}])

    # Screen 3: Shared skills (skillshare), personal Workspace & RTK
    picked_skills: list[str] = []
    if ui.confirm(t("ai_pick_skillshare"), default=True):
        picked_skills.append("skillshare")

    workspace_repo = ""
    if ui.confirm(t("ai_pick_workspace"), default=False):
        workspace_repo = ui.prompt_text(
            t("ai_repo_prompt"),
            validator=lambda v: None if is_valid_repo_spec(v) else t("ai_repo_err"),
        )

    if ui.confirm(t("ai_pick_rtk"), default=("rtk" in pre)):
        picked_skills.append("rtk")

    all_picked = list(dict.fromkeys(picked_cli + picked_apps + picked_skills))
    needs_private_net = any((get_tool(tid) and get_tool(tid).needs_private_net) for tid in all_picked)
    return all_picked, workspace_repo, needs_private_net


def agent_usage_lines(data_dir: Path, user: str = "") -> list[str]:
    """Return concise 'how to start' lines for installed AI tools."""
    lang = get_lang()
    target_user = user or get_server_user(data_dir)
    user_home = get_user_home(target_user) if target_user else None
    st = load_server_state(data_dir)
    found = set(detect_installed_tools(user_home)) | set(st.get("ai_tools", []))
    lines: list[str] = []
    for tool in AI_TOOLS:
        if tool.id in found:
            lines.append("  " + (tool.usage_ru if lang == "ru" else tool.usage_en))
    if st.get("workspace_repo"):
        lines.append("  " + t("card_workspace_line", repo=st["workspace_repo"]))
    return lines


def action_agents_menu(repo_root: Path = REPO_ROOT, data_dir: Path | None = None) -> None:
    if os.geteuid() != 0:
        ui.err(t("need_root"))
        return
    data_dir = data_dir or repo_root
    user = get_server_user(data_dir)
    if not user:
        ui.err(t("ai_no_user"))
        return

    while True:
        choice = ui.select(t("ai_menu_title"), [
            ("install", t("ai_menu_install"), t("ai_menu_install_hint")),
            ("sync", t("ai_menu_sync"), t("ai_menu_sync_hint")),
            ("workspace", t("ai_menu_ws"), t("ai_menu_ws_hint")),
            ("status", t("ai_menu_status"), t("ai_menu_status_hint")),
            ("back", t("back")),
        ], allow_cancel=True)
        if choice in (None, "back"):
            return
        if choice == "install":
            st = load_server_state(data_dir)
            picked, ws_repo, _ = prompt_ai_selection(preselected=st.get("ai_tools", []))
            if picked or ws_repo:
                apply_ai_setup(repo_root, data_dir, user, picked, ws_repo, interactive=True)
                ui.ok(t("ai_updated"))
        elif choice == "sync":
            with ui.Spinner(t("ai_skillshare_syncing")):
                _run_agents_sh(repo_root, ["skillshare-sync", user], capture=True)
            ui.ok(t("ai_skillshare_synced"))
        elif choice == "workspace":
            st = load_server_state(data_dir)
            repo_spec = ui.prompt_text(
                t("ai_repo_prompt"),
                default=str(st.get("workspace_repo", "")),
                validator=lambda v: None if is_valid_repo_spec(v) else t("ai_repo_err"),
            )
            ok = link_workspace_two_phase(
                repo_root, user, repo_spec,
                has_skillshare=("skillshare" in set(st.get("ai_tools", []))),
                interactive=True,
            )
            if ok:
                st["workspace_repo"] = repo_spec
                save_server_state(data_dir, st, user=user)
        elif choice == "status":
            lines = agent_usage_lines(data_dir, user)
            ui.note_box(t("ai_status_title"), lines or [t("ai_none_installed")])
