"""Interactive Day-2 menus & host tools: hosting platform, features, health, settings & ship."""

from __future__ import annotations

import hashlib
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile

from cli import VERSION, ui
from cli.actions import (
    _data_env,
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
from cli.engines import (
    _detect_ssh_client_ipv4,
    action_switch_engine_menu,
    enable_temp_panel_window,
    openship_change_domain,
    openship_reset_password,
    revoke_temp_panel_window,
    update_active_engine,
)
from cli.fleet import action_fleet_menu, get_fleet_badge
from cli.github import action_git_deploy_key, action_github_menu, get_github_badge
from cli.i18n import get_lang, set_lang, t
from cli.security import action_security_menu
from cli.state import (
    REPO_ROOT,
    get_deploy_engine,
    get_security_settings,
    get_server_user,
    get_user_home,
    is_server_configured,
    load_server_state,
    load_user_config,
    read_env,
    resolve_data_dir,
    save_server_state,
    save_user_config,
    set_env_vars,
)
from cli.sysinfo import run_benchmark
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


_LYNIS_NOISE_CODES = (
    "[LYNIS]",
    "[DEB-0810]",
    "[DEB-0811]",
    "[BOOT-5122]",
    "[AUTH-9262]",
    "[AUTH-9282]",
    "[AUTH-9286]",
)


def _is_crowdsec_active() -> bool:
    try:
        return all(
            subprocess.run(["systemctl", "is-active", "--quiet", unit], capture_output=True, timeout=4).returncode == 0
            for unit in ("crowdsec", "crowdsec-firewall-bouncer")
        )
    except (OSError, subprocess.SubprocessError):
        return False


def parse_lynis_summary(
    stdout: str,
    report_path: Path = Path("/var/log/lynis-report.dat"),
    *,
    crowdsec_active: bool = False,
) -> tuple[str, list[str]]:
    """Extract Lynis Hardening Index and prioritized actionable findings (filtering known VPS noise)."""
    score = ""
    m = re.search(r"Hardening index\s*:\s*(\d+)", stdout)
    if m:
        score = m.group(1)
    elif report_path.is_file():
        m2 = re.search(r"^hardening_index=(\d+)", report_path.read_text(encoding="utf-8", errors="ignore"), re.MULTILINE)
        if m2:
            score = m2.group(1)
    warnings: list[str] = []
    suggestions: list[str] = []
    for raw in stdout.splitlines():
        line = raw.strip()
        if len(line) <= 4 or not (line.startswith("* ") or line.startswith("! ")):
            continue
        item = line[2:].strip()
        if any(code in item for code in _LYNIS_NOISE_CODES):
            continue
        if crowdsec_active and "[DEB-0880]" in item:
            continue
        if line.startswith("! "):
            warnings.append(item)
        else:
            suggestions.append(item)
    return score, [*warnings, *suggestions][:8]


def action_security_audit() -> None:
    if not require_root():
        return
    if not shutil.which("lynis"):
        env = dict(os.environ, DEBIAN_FRONTEND="noninteractive")
        run_cmd(
            ["bash", "-c", "echo '[1/2] Updating package lists...'; apt-get -o DPkg::Lock::Timeout=120 update -y >/dev/null; echo '[2/2] Installing lynis...'; apt-get -o DPkg::Lock::Timeout=120 install -y lynis >/dev/null"],
            env=env,
            progress=t("lynis_installing"),
        )
    res = run_cmd(["lynis", "audit", "system", "--quick", "--no-colors"], check=False, progress=t("lynis_running"))
    crowdsec_on = _is_crowdsec_active()
    score, suggestions = parse_lynis_summary(res.stdout, crowdsec_active=crowdsec_on)
    lines = [t("lynis_score", score=score or "?"), t("lynis_vps_norm")]
    if crowdsec_on:
        lines.append(t("lynis_crowdsec_note"))
    if suggestions:
        lines.extend(["", t("lynis_suggestions"), *(f"  · {item}" for item in suggestions)])
    else:
        lines.append(t("lynis_clean"))
    lines.extend(["", t("lynis_report_path")])
    ui.note_box(t("lynis_title"), lines)


def action_benchmark() -> None:
    ui.step_header(t("bench_running"))
    ui.ok(t("bench_done")) if run_benchmark("quick") == 0 else ui.warn(t("bench_failed"))


def action_install_shell(repo_root: Path = REPO_ROOT, data_dir: Path | None = None) -> None:
    if not require_root():
        return
    d_dir = data_dir or resolve_data_dir(repo_root)
    user = get_server_user(d_dir)
    if not user:
        ui.err(t("ai_no_user"))
        return
    while True:
        style = ui.select(t("ob_shell_style_prompt", glyph="\uf07c"), [
            ("nerd", ui.ico("terminal", t("ob_shell_nerd_title")), t("ob_shell_nerd_hint")),
            ("plain", ui.ico("terminal", t("ob_shell_plain_title")), t("ob_shell_plain_hint")),
        ], default=0) or "nerd"
        try:
            want_motd = ui.confirm(t("ob_shell_motd_ask"), default=True)
            break
        except ui.GoBack:
            continue
    cmd = ["bash", str(repo_root / "system/shell.sh"), user, "--style", style, "--motd" if want_motd else "--no-motd"]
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


def _file_sha256(path: Path) -> str:
    if not path.is_file():
        return ""
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _apply_post_update_hardening(
    repo_root: Path,
    data_dir: Path,
    *,
    sshd_config_path: Path = Path("/etc/ssh/sshd_config"),
    run_harden: bool = True,
    run_ssh: bool = True,
    run_motd: bool = True,
) -> bool:
    """Apply changed OS hardening, MOTD, or serverup-managed SSH directives on a configured VPS."""
    if not (run_harden or run_ssh or run_motd):
        return False
    applied = False
    user = get_server_user(data_dir)
    harden_sh = repo_root / "system/harden.sh"
    if run_harden and harden_sh.is_file():
        run_env = _data_env(data_dir)
        if user:
            run_env["SERVERUP_USER"] = user
        run_cmd(["bash", str(harden_sh)], cwd=repo_root, env=run_env, progress=t("set_update_apply_os"))
        applied = True

    # Refresh SSH MOTD cleanly (silences default Ubuntu MOTD spam if MOTD is enabled)
    shell_sh = repo_root / "system/shell.sh"
    if run_motd and user and shell_sh.is_file() and load_server_state(data_dir).get("motd_enabled"):
        run_cmd(["bash", str(shell_sh), user, "--motd", "--motd-only"], cwd=repo_root, check=False, capture=True)
        applied = True

    ssh_sh = repo_root / "system/ssh.sh"
    if run_ssh and user and ssh_sh.is_file() and sshd_config_path.is_file():
        cfg_text = sshd_config_path.read_text(encoding="utf-8", errors="ignore")
        block_match = re.search(
            r"# BEGIN server(?:up|-template) hardening\n(.*?)# END server(?:up|-template) hardening",
            cfg_text,
            re.DOTALL,
        )
        if block_match:
            sec = get_security_settings(data_dir)
            auth_mode = str(sec.get("ssh_auth_mode") or "key")
            ssh_port = int(sec.get("ssh_port") or 0)
            ts_only = bool(sec.get("ssh_tailscale_only"))
            block = block_match.group(1)
            if re.search(r"^\s*PasswordAuthentication\s+yes\b", block, re.MULTILINE | re.IGNORECASE):
                auth_mode = "password"
            if ssh_port == 0:
                pm = re.search(r"^\s*Port\s+(\d+)\b", block, re.MULTILINE | re.IGNORECASE)
                if pm:
                    ssh_port = int(pm.group(1))
            harden_cmd = ["bash", str(ssh_sh), "harden", user, "--auth-mode", auth_mode, "--verified"]
            if ssh_port > 0:
                harden_cmd.extend(["--port", str(ssh_port)])
            if ts_only:
                harden_cmd.append("--tailscale-only")
            try:
                with ui.Spinner(t("set_update_apply_ssh")):
                    run_cmd(harden_cmd, cwd=repo_root, capture=True)
                applied = True
            except Exception as exc:
                ui.warn(t("set_update_ssh_skipped", err=str(exc)))
    return applied


def _verify_cli_imports(repo_root: Path) -> tuple[bool, str]:
    """Run an isolated import smoke test on the updated repo tree before accepting an update."""
    probe = subprocess.run(
        [sys.executable, "-c", "import sys; sys.path.insert(0, sys.argv[1]); import cli.main", str(repo_root)],
        capture_output=True, text=True, timeout=15, check=False,
    )
    if probe.returncode == 0:
        return True, ""
    detail = (probe.stderr or probe.stdout or f"exit {probe.returncode}").strip().splitlines()[-1]
    return False, detail


def _refresh_launcher_wrapper(repo_root: Path) -> None:
    """Keep /usr/local/bin/serverup (or ~/.local/bin/serverup) synced with independent bash `repair`."""
    candidates: list[Path] = []
    if str(repo_root) == "/opt/serverup" and os.geteuid() == 0:
        candidates.append(Path("/usr/local/bin/serverup"))
    elif repo_root == (Path.home() / ".serverup"):
        candidates.append(Path.home() / ".local/bin/serverup")
    for target in candidates:
        if not target.is_file() or target.is_symlink():
            continue
        cur = target.read_text(encoding="utf-8", errors="ignore")
        if 'if [ "${1:-}" = "repair" ]' in cur:
            continue
        wrapper = (
            "#!/usr/bin/env bash\n"
            "set -euo pipefail\n"
            f'export SERVERUP_HOME="{repo_root}"\n'
            f'if [ "${{1:-}}" = "repair" ] && [ -d "{repo_root}/.git" ]; then\n'
            '  ref="${SERVERUP_BRANCH:-main}"\n'
            f'  git -C "{repo_root}" -c core.fileMode=false fetch --depth 1 origin "$ref"\n'
            f'  git -C "{repo_root}" -c core.fileMode=false checkout -B "$ref" FETCH_HEAD\n'
            f'  chmod +x "{repo_root}/cli/main.py" "{repo_root}/install.sh" 2>/dev/null || true\n'
            f'  chmod +x "{repo_root}/system/"*.sh 2>/dev/null || true\n'
            f"""  python3 -c 'import sys; sys.path.insert(0, sys.argv[1]); import cli.main; print("OK serverup repaired -> v" + cli.VERSION)' "{repo_root}"\n"""
            "  exit 0\n"
            "fi\n"
            f'exec python3 "{repo_root}/cli/main.py" "$@"\n'
        )
        try:
            target.write_text(wrapper, encoding="utf-8")
            target.chmod(0o755)
        except OSError:
            pass


def _reconcile_active_agent_services(repo_root: Path, data_dir: Path, systemd_dir: Path = Path("/etc/systemd/system")) -> int:
    """Refresh all existing serverup-agent-*.service units when system/agents.sh changes."""
    user = get_server_user(data_dir)
    agents_sh = repo_root / "system/agents.sh"
    if not user or not agents_sh.is_file() or not systemd_dir.is_dir():
        return 0
    refreshed = 0
    for unit_path in sorted(systemd_dir.glob("serverup-agent-*.service")):
        tool_id = unit_path.name[len("serverup-agent-"):-len(".service")]
        if tool_id not in ("orca", "paseo", "t3code", "opencode", "tinyasr", "voice-asr", "skillshare-ui"):
            continue
        env = dict(os.environ)
        raw = unit_path.read_text(encoding="utf-8", errors="ignore")
        if tool_id == "orca":
            m = re.search(r"--bind\s+([0-9.]+)", raw)
            if m:
                env["ORCA_BIND_IP"] = m.group(1)
        elif tool_id == "paseo":
            m_p = re.search(r"PASEO_LISTEN=([0-9.]+):", raw)
            if m_p:
                env["PASEO_BIND_HOST"] = m_p.group(1)
        elif tool_id == "t3code":
            m_t3 = re.search(r"--host\s+([0-9.]+)", raw)
            if m_t3:
                env["T3_BIND_HOST"] = m_t3.group(1)
        elif tool_id == "voice-asr":
            m_va = re.search(r'VOICE_HOST=([0-9.]+)', raw)
            if m_va:
                env["VOICE_ASR_BIND_HOST"] = m_va.group(1)
        elif tool_id == "skillshare-ui":
            m_host = re.search(r"--host\s+([0-9.]+)", raw)
            m_orig = re.search(r"--trusted-origin\s+(https://\S+)", raw)
            if m_host:
                env["SKILLSHARE_UI_HOST"] = m_host.group(1)
            if m_orig:
                env["SKILLSHARE_UI_ORIGIN"] = m_orig.group(1)
        # Never interrupt live interactive AI sessions during routine `serverup update`
        if tool_id in ("orca", "paseo", "t3code", "opencode"):
            env["SERVERUP_NO_RESTART_ACTIVE"] = "1"
        r = subprocess.run(
            ["bash", str(agents_sh), "service", user, tool_id, "enable"],
            cwd=str(repo_root), stdin=subprocess.DEVNULL, capture_output=True, text=True, check=False, env=env,
        )
        if r.returncode == 0:
            refreshed += 1
    # Also reconcile Speaches container env (e.g., LOOPBACK_HOST_URL) without disrupting up-to-date instances
    if shutil.which("docker"):
        sp_chk = subprocess.run(
            ["docker", "inspect", "-f", "{{.State.Running}}", "serverup-speaches"],
            capture_output=True, text=True, timeout=5, check=False,
        )
        if sp_chk.returncode == 0 and sp_chk.stdout.strip() == "true":
            from cli.webproxy import load_service_credentials
            sp_bind = load_service_credentials(data_dir, "speaches").get("bind_host", "127.0.0.1")
            sp_env = dict(os.environ, SPEACHES_BIND_HOST=sp_bind, SERVERUP_NO_RESTART_ACTIVE="1")
            r_sp = subprocess.run(
                ["bash", str(agents_sh), "service", user, "speaches", "enable"],
                cwd=str(repo_root), stdin=subprocess.DEVNULL, capture_output=True, text=True, check=False, env=sp_env,
            )
            if r_sp.returncode == 0:
                refreshed += 1
    return refreshed


def run_post_update_hooks(
    repo_root: Path = REPO_ROOT,
    *,
    run_harden: bool = False,
    run_ssh: bool = False,
    run_motd: bool = False,
    run_agents: bool = False,
    run_webproxy: bool = False,
) -> int:
    """Execute post-update system/service/proxy reconciliation from a FRESH updated process."""
    if os.geteuid() != 0:
        return 0
    data_dir = resolve_data_dir(repo_root)
    if not is_server_configured(data_dir):
        return 0
    did_hard = _apply_post_update_hardening(
        repo_root,
        data_dir,
        run_harden=run_harden,
        run_ssh=run_ssh,
        run_motd=run_motd,
    )
    did_svc = 0
    if run_agents:
        with ui.Spinner(t("set_update_reconcile_svc")):
            did_svc = _reconcile_active_agent_services(repo_root, data_dir)
    did_proxy = 0
    if run_webproxy:
        try:
            from cli.webproxy import rebind_all_web_services_after_engine_switch
            did_proxy = rebind_all_web_services_after_engine_switch(repo_root, data_dir)
        except Exception as exc:
            ui.warn(t("ss_ui_rebind_warn", err=str(exc).splitlines()[-1] if str(exc) else "error"))
    if did_hard or did_svc or did_proxy:
        ui.ok(t("set_update_full_done"))
        if Path("/var/run/reboot-required").is_file():
            ui.warn(t("reboot_needed"))
    return 0


def action_self_update(
    repo_root: Path = REPO_ROOT,
    target_ref: str = "",
    *,
    apply_system: bool = True,
    force_system: bool = False,
) -> int:
    """Update code in /opt/serverup or ~/.serverup with import smoke-test + automatic rollback."""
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
    old_harden = _file_sha256(repo_root / "system/harden.sh")
    old_ssh = _file_sha256(repo_root / "system/ssh.sh")
    old_shell = _file_sha256(repo_root / "system/shell.sh")
    old_agents = _file_sha256(repo_root / "system/agents.sh")
    old_voice_srv = _file_sha256(repo_root / "system/voice_server.py")
    old_webproxy = _file_sha256(repo_root / "cli/webproxy.py")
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
            prev_res = run_cmd(
                ["git", "-C", str(repo_root), "rev-parse", "HEAD"],
                check=False, capture=True,
            )
            prev_sha = (prev_res.stdout or "").strip() if prev_res and prev_res.returncode == 0 else ""
            run_cmd(["git", "-C", str(repo_root), "-c", "core.fileMode=false", "fetch", "--depth", "1", "origin", ref], capture=True)
            if pinned or ref.startswith("v"):
                run_cmd(["git", "-C", str(repo_root), "-c", "core.fileMode=false", "checkout", "--detach", "FETCH_HEAD"], capture=True)
            else:
                run_cmd(["git", "-C", str(repo_root), "-c", "core.fileMode=false", "checkout", "-B", ref, "FETCH_HEAD"], capture=True)
            ok_imp, imp_err = _verify_cli_imports(repo_root)
            if not ok_imp:
                if prev_sha:
                    run_cmd(["git", "-C", str(repo_root), "-c", "core.fileMode=false", "checkout", "--force", prev_sha], check=False, capture=True)
                raise RuntimeError(t("set_update_rollback", old=old_ver, err=imp_err))
        else:
            with tempfile.TemporaryDirectory(prefix="serverup-upd-") as tmp:
                stage, backup = Path(tmp) / "src", Path(tmp) / "backup"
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
                    ok_imp, imp_err = _verify_cli_imports(repo_root)
                    if not ok_imp:
                        raise RuntimeError(t("set_update_rollback", old=old_ver, err=imp_err))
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

        for sh_file in [*repo_root.glob("install.sh"), *(repo_root / "system").glob("*.sh")]:
            sh_file.chmod(0o755)
        if (repo_root / "cli/main.py").is_file():
            (repo_root / "cli/main.py").chmod(0o755)
        _refresh_launcher_wrapper(repo_root)

    new_ver = _read_repo_version(repo_root)
    ui.ok(t("set_updated_ver", old=old_ver, new=new_ver) if new_ver != old_ver else t("set_updated"))

    if apply_system and os.geteuid() == 0:
        run_harden = force_system or (old_harden != _file_sha256(repo_root / "system/harden.sh"))
        run_ssh = force_system or (old_ssh != _file_sha256(repo_root / "system/ssh.sh"))
        run_motd = force_system or (old_shell != _file_sha256(repo_root / "system/shell.sh"))
        run_agents = force_system or (old_agents != _file_sha256(repo_root / "system/agents.sh")) or (old_voice_srv != _file_sha256(repo_root / "system/voice_server.py"))
        run_webproxy = force_system or (old_webproxy != _file_sha256(repo_root / "cli/webproxy.py"))
        main_py = repo_root / "cli/main.py"
        has_fresh_hook = main_py.is_file() and '"post-update"' in main_py.read_text(encoding="utf-8", errors="ignore")
        if has_fresh_hook and (run_harden or run_ssh or run_motd or run_agents or run_webproxy):
            # Spawn a FRESH subprocess of the newly updated code so post-update NEVER runs stale in-memory modules
            hook_env = dict(
                os.environ,
                SERVERUP_HOME=str(repo_root),
                SERVERUP_UPD_HARDEN="1" if run_harden else "0",
                SERVERUP_UPD_SSH="1" if run_ssh else "0",
                SERVERUP_UPD_MOTD="1" if run_motd else "0",
                SERVERUP_UPD_AGENTS="1" if run_agents else "0",
                SERVERUP_UPD_WEBPROXY="1" if run_webproxy else "0",
            )
            subprocess.run(
                [sys.executable, str(main_py), "--lang", get_lang(), "--internal", "post-update"],
                cwd=str(repo_root), env=hook_env, check=False,
            )
        else:
            run_post_update_hooks(
                repo_root,
                run_harden=run_harden,
                run_ssh=run_ssh,
                run_motd=run_motd,
                run_agents=run_agents,
                run_webproxy=run_webproxy,
            )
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


def build_web_menu_options(data_dir: Path) -> list[tuple[str, str, str]]:
    """Build strictly engine-filtered hosting menu options (zero 20m window duplication)."""
    engine = get_deploy_engine(data_dir)
    sec = get_security_settings(data_dir)
    opts: list[tuple[str, str, str]] = []
    if engine == "openship":
        opts.extend([
            ("update", ui.ico("update", t("web_act_update_openship")), ""),
            ("domain", ui.ico("web", t("web_act_domain")), ""),
            ("reset_pw", ui.ico("lock", t("web_act_reset_pw")), ""),
        ])
    elif engine in ("dokploy", "coolify"):
        if sec["panel_expose_active"]:
            opts.append(("panel_close", ui.ico("lock", t("eng_panel_close")), t("card_panel_window", until=sec["panel_expose_until_utc"], port=3000 if engine == "dokploy" else 8000)))
        elif sec["firewall_mode"] == "ufw":
            opts.append(("panel_open", ui.ico("key", t("eng_panel_open")), t("eng_panel_open_hint")))
        opts.append(("update", ui.ico("update", t("web_act_update_paas", engine=engine.title())), ""))
    elif engine == "caddy":
        opts.append(("update", ui.ico("update", t("web_act_update_caddy")), ""))
    opts.extend([("switch", ui.ico("port", t("feat_engine")), ""), ("back", ui.ico("back", t("back")), "")])
    return opts


def action_web_menu(repo_root: Path = REPO_ROOT, data_dir: Path | None = None) -> bool:
    d_dir = data_dir or resolve_data_dir(repo_root)
    user = get_server_user(d_dir)
    while True:
        choice = ui.select(t("web_menu_title"), build_web_menu_options(d_dir), allow_cancel=True)
        if choice in (None, "back"):
            return False
        try:
            if choice == "switch":
                action_switch_engine_menu(repo_root, d_dir)
                continue
            elif choice == "update":
                if require_root():
                    update_active_engine(repo_root, d_dir, user=user)
            elif choice == "domain":
                if require_root():
                    dom = openship_change_domain(repo_root, d_dir, user=user)
                    ui.ok(t("domain_switched", domain=dom))
                    show_access_card(repo_root, d_dir)
            elif choice == "reset_pw":
                if require_root():
                    openship_reset_password(repo_root, d_dir)
            elif choice == "panel_open":
                if require_root():
                    client_ip = _detect_ssh_client_ipv4()
                    if not client_ip and not ui.confirm(t("eng_panel_any_ip_confirm"), default=False):
                        continue
                    with ui.Spinner(t("eng_panel_opening")):
                        until = enable_temp_panel_window(repo_root, d_dir, user=user, minutes=20, src_ip=client_ip)
                    ui.ok(t("eng_panel_opened", until=until))
            elif choice == "panel_close":
                if require_root():
                    with ui.Spinner(t("eng_panel_closing")):
                        revoke_temp_panel_window(repo_root, d_dir, user=user)
                    ui.ok(t("eng_panel_closed"))
            return True
        except ui.GoBack:
            continue


def _detect_tailscale_ip() -> str:
    try:
        out = subprocess.check_output(["ip", "-4", "addr", "show", "dev", "tailscale0"], text=True, stderr=subprocess.DEVNULL, timeout=2)
        m = re.search(r"inet\s+(100\.[0-9]+\.[0-9]+\.[0-9]+)/", out)
        return m.group(1) if m else ""
    except Exception:
        return ""


def _status_dot(active: bool, label: str, detail: str = "", icon_name: str = "") -> str:
    dot = "●" if active else "○"
    body = ui.ico(icon_name, label) if icon_name else label
    return f"{dot} {body} · {detail}" if detail else f"{dot} {body}"


def action_features_menu(repo_root: Path = REPO_ROOT, data_dir: Path | None = None) -> bool:
    d_dir = data_dir or resolve_data_dir(repo_root)
    while True:
        st = load_server_state(d_dir)
        engine = get_deploy_engine(d_dir)
        eng_active = engine != "none" or bool(st.get("web_enabled"))
        eng_detail = engine.title() if engine != "none" else ("Docker" if st.get("web_enabled") else t("st_off"))

        ai_tools = list(st.get("ai_tools") or [])
        agent_only = [x for x in ai_tools if x not in ("voice-asr", "speaches", "tinyasr", "skillshare")]
        ai_active = bool(st.get("agents_enabled")) or bool(agent_only)
        ai_detail = t("st_count", count=len(agent_only)) if agent_only else (t("st_on") if ai_active else t("st_off"))

        from cli.skillshare import action_skillshare_menu, load_skillshare_ui_credentials
        from cli.voice import action_voice_menu
        from cli.webproxy import load_service_credentials

        v_dom = load_service_credentials(d_dir, "voice").get("domain", "") or load_service_credentials(d_dir, "speaches").get("domain", "")
        voice_active = bool(st.get("voice_enabled")) or bool(set(ai_tools) & {"voice-asr", "speaches", "tinyasr"}) or bool(v_dom)
        voice_detail = v_dom or ("GigaAM / ONNX" if "voice-asr" in ai_tools else ("Speaches" if "speaches" in ai_tools else ("TinyASR" if "tinyasr" in ai_tools else t("st_off"))))

        ss_dom = load_skillshare_ui_credentials(d_dir).get("SKILLSHARE_UI_DOMAIN", "").strip()
        ss_repo = str(st.get("skills_repo") or "").strip()
        ss_active = ("skillshare" in ai_tools) or bool(ss_dom) or bool(ss_repo)
        ss_detail = ss_dom or ss_repo or (t("st_on") if "skillshare" in ai_tools else t("st_off"))

        shell_active = bool(st.get("shell")) or bool(shutil.which("starship"))
        sh_style = str(st.get("shell_style") or "nerd")
        sh_detail = (t("plan_shell_nerd") if sh_style == "nerd" else t("plan_shell_plain")) if shell_active else t("st_off")

        ts_ip = _detect_tailscale_ip()
        ts_active = bool(ts_ip)
        ts_detail = ts_ip if ts_active else (t("st_installed_off") if shutil.which("tailscale") else t("st_off"))

        choice = ui.select(t("feat_menu_title"), [
            ("engine", _status_dot(eng_active, t("feat_engine"), eng_detail, "web")),
            ("ai", _status_dot(ai_active, t("feat_ai"), ai_detail, "ai")),
            ("voice", _status_dot(voice_active, t("feat_voice"), voice_detail, "voice")),
            ("skills", _status_dot(ss_active, t("feat_skills"), ss_detail, "sync")),
            ("shell", _status_dot(shell_active, t("feat_shell"), sh_detail, "terminal")),
            ("ts", _status_dot(ts_active, t("feat_tailscale"), ts_detail, "network")),
            ("back", ui.ico("back", t("back"))),
        ], allow_cancel=True)
        if choice in (None, "back"):
            return False
        try:
            if choice == "engine":
                action_switch_engine_menu(repo_root, d_dir)
                continue
            elif choice == "ai":
                if not require_root():
                    return True
                user = get_server_user(d_dir)
                if not user:
                    ui.err(t("ai_no_user"))
                    return True
                st = load_server_state(d_dir)
                picked, ws_repo, needs_ts = prompt_ai_selection(
                    preselected=st.get("ai_tools", []), include_voice_and_skills=False,
                )
                apply_ai_setup(repo_root, d_dir, user, picked, ws_repo, interactive=True)
                if needs_ts and ui.confirm(t("ai_tailscale_offer"), default=False):
                    install_tailscale()
                show_access_card(repo_root, d_dir)
                return True
            elif choice == "voice":
                action_voice_menu(repo_root, d_dir)
                continue
            elif choice == "skills":
                action_skillshare_menu(repo_root, d_dir)
                continue
            elif choice == "shell":
                action_install_shell(repo_root, d_dir)
                return True
            elif choice == "ts":
                action_tailscale_menu(repo_root, d_dir, install_cb=install_tailscale)
                continue
        except ui.GoBack:
            continue


def action_health_menu(repo_root: Path = REPO_ROOT, data_dir: Path | None = None) -> bool:
    d_dir = data_dir or resolve_data_dir(repo_root)
    while True:
        opts = [
            ("doctor", ui.ico("check", t("health_doctor"))),
            ("lynis", ui.ico("shield", t("health_lynis"))),
            ("bench", ui.ico("speed", t("health_bench"))),
        ]
        if shutil.which("docker"):
            opts.extend([
                ("stats", ui.ico("docker", t("health_stats"))),
                ("clean", ui.ico("clean", t("health_clean"))),
            ])
        opts.append(("back", ui.ico("back", t("back"))))
        choice = ui.select(t("health_menu"), opts, allow_cancel=True)
        if choice in (None, "back"):
            return False
        try:
            if choice == "doctor":
                if os.geteuid() != 0 and shutil.which("sudo"):
                    subprocess.run(["sudo", sys.executable, str(repo_root / "cli/main.py"), "--lang", get_lang(), "doctor"], check=False)
                else:
                    run_doctor(repo_root, d_dir)
            elif choice == "lynis":
                if os.geteuid() != 0 and shutil.which("sudo"):
                    res = subprocess.run(["sudo", sys.executable, str(repo_root / "cli/main.py"), "--lang", get_lang(), "--run-action", "lynis"], check=False)
                    if res.returncode == 42:
                        raise ui.UserExit()
                else:
                    action_security_audit()
            elif choice == "bench":
                action_benchmark()
            elif choice == "stats":
                run_cmd(["docker", "ps", "--format", "table {{.Names}}\t{{.Status}}\t{{.Ports}}"], check=False)
                print()
                run_cmd(["docker", "stats", "--no-stream", "--format", "table {{.Name}}\t{{.MemUsage}}\t{{.CPUPerc}}"], check=False)
            elif choice == "clean":
                if os.geteuid() != 0 and shutil.which("sudo"):
                    subprocess.run(["sudo", sys.executable, str(repo_root / "cli/main.py"), "--lang", get_lang(), "hygiene"], check=False)
                elif require_root():
                    with ui.Spinner(t("health_clean")):
                        run_docker_hygiene(d_dir)
            return True
        except ui.GoBack:
            continue


def action_settings_menu(repo_root: Path = REPO_ROOT, data_dir: Path | None = None) -> bool:
    d_dir = data_dir or resolve_data_dir(repo_root)
    while True:
        sec = get_security_settings(d_dir)
        ips_lbl = "CrowdSec" if sec.get("ips_engine") == "crowdsec" else "Fail2Ban"
        ssh_port = int(sec.get("ssh_port") or 22)
        sec_label = _status_dot(True, t("set_security"), f"{ips_lbl} · {t('plan_port', port=ssh_port)}", "shield")

        gh_acct = get_github_badge(d_dir)
        gh_label = _status_dot(bool(gh_acct), t("set_git_key"), f"@{gh_acct}" if gh_acct else t("st_not_connected"), "github")

        fl_badge = get_fleet_badge(d_dir)
        fl_label = _status_dot(bool(fl_badge), t("set_fleet"), fl_badge or t("st_not_connected"), "server")

        cur_ver = _read_repo_version(repo_root)
        lang_lbl = "Русский" if get_lang() == "ru" else "English"

        choice = ui.select(t("set_menu_title"), [
            ("security", sec_label),
            ("git", gh_label),
            ("fleet", fl_label),
            ("update", ui.ico("update", f"{t('set_update')} · v{cur_ver}")),
            ("lang", ui.ico("lang", f"{t('set_lang')} · {lang_lbl}")),
            ("back", ui.ico("back", t("back"))),
        ], allow_cancel=True)
        if choice in (None, "back"):
            return False
        try:
            if choice == "security":
                if os.geteuid() != 0 and shutil.which("sudo"):
                    res = subprocess.run(["sudo", sys.executable, str(repo_root / "cli/main.py"), "--lang", get_lang(), "--run-action", "security"], check=False)
                    if res.returncode == 42:
                        raise ui.UserExit()
                else:
                    action_security_menu(repo_root, d_dir)
                continue
            if choice == "update":
                if os.geteuid() != 0 and shutil.which("sudo"):
                    subprocess.run(["sudo", sys.executable, str(repo_root / "cli/main.py"), "--lang", get_lang(), "update"], check=False)
                else:
                    action_self_update(repo_root)
                return True
            elif choice == "lang":
                new_lang = ui.select(t("lang_prompt"), [("en", "English"), ("ru", "Русский")], allow_cancel=True)
                if new_lang:
                    set_lang(new_lang)
                    cfg = load_user_config()
                    cfg["lang"] = new_lang
                    save_user_config(cfg)
                continue
            elif choice == "git":
                if os.geteuid() != 0 and not shutil.which("gh") and shutil.which("sudo"):
                    res = subprocess.run(["sudo", sys.executable, str(repo_root / "cli/main.py"), "--lang", get_lang(), "github"], check=False)
                    if res.returncode == 42:
                        raise ui.UserExit()
                else:
                    action_github_menu(d_dir)
                continue
            elif choice == "fleet":
                if os.geteuid() != 0 and shutil.which("sudo"):
                    res = subprocess.run(["sudo", sys.executable, str(repo_root / "cli/main.py"), "--lang", get_lang(), "--run-action", "fleet"], check=False)
                    if res.returncode == 42:
                        raise ui.UserExit()
                else:
                    action_fleet_menu(repo_root, d_dir)
                continue
        except ui.GoBack:
            continue


def action_ship_local_image(default_target: str = "", port: int = 22) -> None:
    proj_dir = ui.prompt_text(t("ship_dir"), validator=lambda v: None if Path(v).expanduser().is_dir() else "Directory not found.")
    img = ui.prompt_text(t("ship_img"), validator=lambda v: None if re.fullmatch(r"[a-z0-9][a-z0-9._/-]*:[A-Za-z0-9._-]+", v) else "Format: app:tag")
    raw_target = ui.prompt_text(t("ship_target"), default=default_target, validator=lambda v: None if re.fullmatch(r"[A-Za-z0-9._@-]+(:[0-9]+)?", v) and not v.startswith("-") else "Format: admin@IP")
    target, ssh_port = raw_target, int(port)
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
