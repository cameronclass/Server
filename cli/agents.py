"""AI Agent Hub operations: 4-layer catalog, 24/7 loopback services, uninstall & safe Workspace."""

from __future__ import annotations

import os
from pathlib import Path
import re
import secrets
import socket
import subprocess
import time

try:
    import pwd
except ImportError:
    pwd = None

from cli import ui
from cli.catalog import (
    AI_TOOLS,
    ToolSpec,
    background_tools,
    detect_installed_tools,
    get_tool,
    ip_to_sslip,
    is_opsh_cloud_domain,
    is_temp_domain,
    is_valid_domain,
    normalize_domain,
    resolve_tool_binary,
    tools_by_layer,
)
from cli.engines import detect_public_ipv4
from cli.i18n import get_lang, t
from cli.skillshare import action_skillshare_menu, load_skillshare_ui_credentials
from cli.voice import action_voice_menu
from cli.webproxy import action_web_service_submenu, load_service_credentials
from cli.state import (
    REPO_ROOT,
    active_profiles,
    compute_effective_role,
    get_deploy_engine,
    get_security_settings,
    get_server_user,
    get_user_home,
    is_valid_repo_spec,
    load_server_state,
    read_env,
    save_server_state,
)
from cli.tailscale import teardown_serve_for_ids


def _run_agents_sh(
    repo_root: Path,
    args: list[str],
    *,
    capture: bool = True,
    env: dict[str, str] | None = None,
    progress: str = "",
) -> subprocess.CompletedProcess:
    cmd = ["bash", str(repo_root / "system/agents.sh"), *args]
    if progress:
        return ui.run_progress(progress, cmd, cwd=repo_root, env=env)
    res = subprocess.run(cmd, cwd=str(repo_root), stdin=subprocess.DEVNULL if capture else None, capture_output=capture, text=True, check=False, env=env)
    if res.returncode != 0:
        detail = (res.stderr or "").strip() or (res.stdout or "").strip() or f"Exit code {res.returncode}"
        raise RuntimeError(detail)
    return res


def _user_env_prefix(user: str, user_home: Path) -> list[str]:
    return [
        "runuser", "-u", user, "--", "env", "-i",
        f"HOME={user_home}", f"USER={user}", f"LOGNAME={user}",
        f"TERM={os.environ.get('TERM', 'xterm-256color')}",
        f"PATH={user_home}/.local/bin:{user_home}/.npm-global/bin:{user_home}/.cargo/bin:/usr/local/bin:/usr/bin:/bin",
    ]


def ensure_gh_auth(user: str) -> bool:
    """Ensure GitHub CLI is authenticated as <user>; runs interactive login outside spinners."""
    user_home = get_user_home(user)
    if not user_home:
        return False
    env_prefix = _user_env_prefix(user, user_home)
    chk = subprocess.run([*env_prefix, "gh", "auth", "status"], capture_output=True, text=True)
    if chk.returncode == 0:
        return True
    ui.info(t("ai_gh_login_hint"))
    res = subprocess.run([*env_prefix, "gh", "auth", "login", "--web", "-p", "https"])
    return res.returncode == 0


def get_tool_version(user: str, tool: ToolSpec) -> str:
    """Return short 1-line version string for an installed tool, or '' on timeout/error."""
    user_home = get_user_home(user) if user else None
    bin_path = resolve_tool_binary(tool, user_home)
    if not bin_path or not tool.version_cmd:
        return ""
    cmd = [*_user_env_prefix(user, user_home), str(bin_path), *tool.version_cmd] if (user and user_home and os.geteuid() == 0) else [str(bin_path), *tool.version_cmd]
    try:
        res = subprocess.run(cmd, capture_output=True, text=True, timeout=3, check=False)
        raw = (res.stdout or res.stderr or "").strip()
        first = raw.splitlines()[0].strip() if raw else ""
        return first[:48]
    except Exception:
        return ""


def get_service_state(tool_id: str) -> str:
    """Return 'active', 'inactive', or 'off' for a 24/7 AI service (systemd unit or Speaches container)."""
    if tool_id == "speaches":
        try:
            res = subprocess.run(
                ["docker", "inspect", "-f", "{{.State.Running}}", "serverup-speaches"],
                capture_output=True, text=True, timeout=5, check=False,
            )
            if res.returncode != 0:
                return "off"
            return "active" if res.stdout.strip() == "true" else "inactive"
        except Exception:
            return "off"
    unit = f"serverup-agent-{tool_id}.service"
    if not Path(f"/etc/systemd/system/{unit}").is_file():
        return "off"
    try:
        res = subprocess.run(["systemctl", "is-active", "--quiet", unit], capture_output=True, timeout=5, check=False)
        return "active" if res.returncode == 0 else "inactive"
    except Exception:
        return "inactive"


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


def _detect_tailscale_ipv4() -> str:
    try:
        out = subprocess.check_output(["ip", "-4", "addr", "show", "dev", "tailscale0"], text=True, stderr=subprocess.DEVNULL, timeout=3)
        m = re.search(r"inet\s+(100\.[0-9]+\.[0-9]+\.[0-9]+)/", out)
        return m.group(1) if m else ""
    except Exception:
        return ""


def _wait_for_port(port: int, host: str = "127.0.0.1", timeout_sec: float = 6.0) -> bool:
    deadline = time.monotonic() + timeout_sec
    while time.monotonic() < deadline:
        try:
            with socket.create_connection((host, port), timeout=0.35):
                return True
        except OSError:
            time.sleep(0.3)
    return False


def _run_as_user_interactive(user: str, cmd_args: list[str]) -> int:
    """Run a CLI command as <user> with inherited TTY so QR codes, URLs & logins work live."""
    user_home = get_user_home(user)
    if not user_home:
        return 1
    try:
        res = subprocess.run([*_user_env_prefix(user, user_home), *cmd_args], check=False)
        return res.returncode
    except KeyboardInterrupt:
        print()
        return 130


_AGENT_LOGIN_CMDS: dict[str, list[str]] = {
    "claude": ["claude", "auth", "login"],
    "codex": ["codex", "login"],
    "command-code": ["cmd", "login"],
    "agy": ["agy"],
    "opencode": ["opencode"],
    "omp": ["omp"],
}


def configure_agent_logins(user: str, installed_cli_ids: list[str]) -> None:
    """Optionally sign in to installed coding agents interactively before pairing remote shells."""
    eligible = [tid for tid in installed_cli_ids if tid in _AGENT_LOGIN_CMDS]
    if not eligible:
        return
    if not ui.confirm(t("ai_login_offer"), default=False):
        return
    lang = get_lang()
    opts: list[tuple[str, str, str]] = []
    for tid in eligible:
        tool = get_tool(tid)
        title = (tool.title_ru if lang == "ru" else tool.title_en) if tool else tid
        cmd_str = " ".join(_AGENT_LOGIN_CMDS[tid])
        opts.append((tid, title, cmd_str))
    chosen = ui.multiselect(t("ai_login_pick"), opts, selected=eligible)
    for tid in chosen:
        cmd = _AGENT_LOGIN_CMDS[tid]
        ui.step_header(t("ai_login_running", cmd=" ".join(cmd)))
        _run_as_user_interactive(user, cmd)


def configure_installed_shells(
    repo_root: Path,
    data_dir: Path,
    user: str,
    shell_ids: list[str],
    *,
    voice_backend: str = "",
    has_tinyasr: bool = False,
    ask_first: bool = True,
    tailscale_cb=None,
) -> None:
    """Interactive guided setup & live pairing for selected remote shells (T3 Code, Paseo, Orca)."""
    shells = [sid for sid in ("t3code", "paseo", "orca") if sid in shell_ids]
    if not shells:
        return
    voice = voice_backend or ("tinyasr" if has_tinyasr else "")
    names = ", ".join({"t3code": "T3 Code", "paseo": "Paseo", "orca": "Orca"}[s] for s in shells)
    if ask_first and not ui.confirm(t("ai_pair_offer", names=names), default=True):
        return

    for sid in shells:
        try:
            if sid == "t3code":
                ui.step_header("T3 Code")
                pick = ui.select(t("ai_pair_t3_prompt"), [
                    ("connect", t("ai_pair_t3_connect"), t("ai_pair_t3_connect_hint")),
                    ("local", t("ai_pair_t3_local"), t("ai_pair_t3_local_hint")),
                    ("skip", t("ai_pair_skip")),
                ], default=0, allow_cancel=True)
                if pick == "connect":
                    if get_service_state("t3code") != "off":
                        _run_agents_sh(repo_root, ["service", user, "t3code", "disable"], capture=True)
                    ui.info(t("ai_pair_t3_running"))
                    if _run_as_user_interactive(user, ["t3", "up"]) == 0:
                        ui.ok(t("ai_pair_done", name="T3 Code"))
                elif pick == "local":
                    with ui.Spinner(t("ai_svc_enabling", name="T3 Code")):
                        _run_agents_sh(repo_root, ["service", user, "t3code", "enable"], capture=True)
                    ui.ok(t("ai_svc_enabled", name="T3 Code"))

            elif sid == "paseo":
                ui.step_header("Paseo")
                pick = ui.select(t("ai_pair_paseo_prompt"), [
                    ("relay", ui.ico("pair", t("ai_pair_paseo_relay")), t("ai_pair_paseo_relay_hint")),
                    ("local", ui.ico("service", t("ai_pair_paseo_local")), t("ai_pair_paseo_local_hint")),
                    ("skip", ui.ico("back", t("ai_pair_skip")), ""),
                ], default=0, allow_cancel=True)
                if pick in ("relay", "local"):
                    paseo_env = dict(os.environ, PASEO_ENABLE_RELAY="on" if pick == "relay" else "keep")
                    with ui.Spinner(t("ai_svc_enabling", name="Paseo")):
                        _run_agents_sh(repo_root, ["service", user, "paseo", "enable"], capture=True, env=paseo_env)
                    ready = _wait_for_port(6767, timeout_sec=15.0)
                    rc = 0
                    if not ready:
                        ui.warn(t("ai_pair_paseo_not_ready"))
                    elif pick == "relay":
                        ui.info(t("ai_pair_paseo_qr"))
                        rc = _run_as_user_interactive(user, ["paseo", "daemon", "pair", "--relay"])
                        ui.dim(t("ai_pair_paseo_timeout_tip"))
                    if voice == "voice-asr":
                        ui.ok(t("ai_pair_speaches_auto", name="Paseo"))
                    elif voice == "speaches":
                        ui.ok(t("ai_pair_speaches_auto", name="Paseo"))
                    elif voice == "tinyasr":
                        ui.ok(t("ai_pair_tinyasr_auto", name="Paseo"))
                    if rc == 0 and ready:
                        ui.ok(t("ai_pair_done", name="Paseo"))

            elif sid == "orca":
                ui.step_header("Orca")
                pick = ui.select(t("ai_pair_orca_prompt"), [
                    ("server", t("ai_pair_orca_server"), t("ai_pair_orca_server_hint")),
                    ("ssh", t("ai_pair_orca_ssh"), t("ai_pair_orca_ssh_hint")),
                    ("skip", t("ai_pair_skip")),
                ], default=0, allow_cancel=True)
                if pick == "server":
                    ts_ip = _detect_tailscale_ipv4()
                    if not ts_ip and tailscale_cb is not None:
                        if ui.confirm(t("ai_pair_orca_need_ts"), default=True):
                            tailscale_cb()
                            ts_ip = _detect_tailscale_ipv4()
                    bind_ip = ts_ip or "127.0.0.1"
                    orca_env = dict(os.environ, ORCA_BIND_IP=bind_ip)
                    with ui.Spinner(t("ai_svc_enabling", name="Orca")):
                        _run_agents_sh(repo_root, ["service", user, "orca", "enable"], capture=True, env=orca_env)
                    _wait_for_port(6768, host=bind_ip, timeout_sec=6.0)
                    ui.info(t("ai_pair_orca_link", addr=bind_ip))
                    rc = _run_as_user_interactive(user, ["orca-ide", "pair", "--address", bind_ip])
                    if voice == "voice-asr":
                        ui.note_box("Orca + Voice ASR", [
                            t("ai_pair_orca_speaches_1"),
                            "  URL:   http://127.0.0.1:8765/v1",
                            "  Model: default",
                            "  Token: local",
                        ])
                    elif voice == "speaches":
                        ui.note_box("Orca + Speaches", [
                            t("ai_pair_orca_speaches_1"),
                            "  URL:   http://127.0.0.1:8766/v1",
                            "  Model: Systran/faster-whisper-small",
                            "  Token: local",
                        ])
                    elif voice == "tinyasr":
                        ui.note_box("Orca + TinyASR", [
                            t("ai_pair_orca_tinyasr_1"),
                            "  URL:   http://127.0.0.1:8765/v1",
                            "  Model: tinyasr-en-ru-uk",
                            "  Token: local",
                        ])
                    if rc == 0:
                        ui.ok(t("ai_pair_done", name="Orca"))
                elif pick == "ssh":
                    pub_ip = detect_public_ipv4() or "<VPS_IP>"
                    ui.note_box("Orca · SSH", [
                        t("ai_pair_orca_ssh_box1"),
                        f"  Host: {user}@{pub_ip}",
                        t("ai_pair_orca_ssh_box2"),
                    ])
        except Exception as exc:
            ui.warn(f"{sid}: {str(exc).splitlines()[-1] if str(exc) else 'error'}")


def _chown_user(path: Path, user: str) -> None:
    if not user or pwd is None or os.geteuid() != 0:
        return
    try:
        pw = pwd.getpwnam(user)
        os.chown(path, pw.pw_uid, pw.pw_gid)
    except Exception:
        pass


def _suggest_speaches_domains(data_dir: Path, pub_ip: str = "") -> tuple[str, str]:
    """Return (free_sslip_subdomain, custom_subdomain_suggestion) for Speaches in Openship."""
    cur_dom = normalize_domain(read_env(data_dir / ".env").get("SERVER_DOMAIN", ""))
    ip = pub_ip or detect_public_ipv4()
    free_dom = ""
    custom_dom = ""
    if cur_dom and is_temp_domain(cur_dom):
        free_dom = cur_dom if cur_dom.startswith("voice.") else f"voice.{cur_dom}"
    elif ip:
        free_dom = f"voice.{ip_to_sslip(ip)}"
    if cur_dom and is_valid_domain(cur_dom) and not is_temp_domain(cur_dom) and not is_opsh_cloud_domain(cur_dom):
        parts = cur_dom.split(".")
        base = ".".join(parts[1:]) if len(parts) >= 3 else cur_dom
        custom_dom = cur_dom if cur_dom.startswith("voice.") else f"voice.{base}"
    return free_dom, custom_dom


def _hash_caddy_password(password: str) -> str:
    """Hash a password with official caddy:2-alpine via stdin (never passes password in argv)."""
    res = subprocess.run(
        ["docker", "run", "--rm", "-i", "caddy:2-alpine", "caddy", "hash-password"],
        input=password,
        capture_output=True,
        text=True,
        timeout=180,
        check=False,
    )
    if res.returncode != 0:
        detail = (res.stderr or "").strip() or (res.stdout or "").strip() or f"Exit code {res.returncode}"
        raise RuntimeError(detail)
    hashed = (res.stdout or "").strip().splitlines()[-1].strip()
    if not hashed.startswith("$"):
        raise RuntimeError("Unexpected Caddy password hash output.")
    return hashed


def create_speaches_openship_bundle(
    data_dir: Path,
    domain: str,
    user: str = "",
    *,
    password_hash_fn=None,
) -> dict[str, str]:
    """Generate a password-protected Openship Compose bundle for Speaches in <data_dir>/speaches/."""
    bundle_dir = data_dir / "speaches"
    if bundle_dir.is_symlink():
        raise RuntimeError(f"Refusing symlinked directory: {bundle_dir}")
    bundle_dir.mkdir(parents=True, exist_ok=True)
    os.chmod(bundle_dir, 0o700)
    _chown_user(bundle_dir, user)

    ui_user = "admin"
    ui_password = secrets.token_urlsafe(15)
    api_key = f"sk-speaches-{secrets.token_hex(20)}"
    hash_fn = password_hash_fn or _hash_caddy_password
    ui_hash = hash_fn(ui_password)

    compose_text = (
        "services:\n"
        "  proxy:\n"
        "    image: caddy:2-alpine\n"
        "    restart: unless-stopped\n"
        "    depends_on:\n"
        "      - speaches\n"
        "    env_file:\n"
        "      - .env\n"
        "    volumes:\n"
        "      - ./Caddyfile:/etc/caddy/Caddyfile:ro\n"
        "    expose:\n"
        "      - \"8080\"\n"
        "\n"
        "  speaches:\n"
        "    image: ghcr.io/speaches-ai/speaches:latest-cpu\n"
        "    restart: unless-stopped\n"
        "    volumes:\n"
        "      - speaches-cache:/home/ubuntu/.cache/huggingface/hub\n"
        "    environment:\n"
        "      - LOOPBACK_HOST_URL=http://127.0.0.1:8000\n"
        "      - STT_MODEL_TTL=300\n"
        "      - TTS_MODEL_TTL=300\n"
        "      - WHISPER__INFERENCE_DEVICE=cpu\n"
        "      - WHISPER__COMPUTE_TYPE=int8\n"
        "      - PRELOAD_MODELS=[\"Systran/faster-whisper-small\"]\n"
        "    expose:\n"
        "      - \"8000\"\n"
        "\n"
        "volumes:\n"
        "  speaches-cache:\n"
    )
    caddyfile_text = (
        ":8080 {\n"
        "    @health path /health\n"
        "    handle @health {\n"
        "        reverse_proxy speaches:8000\n"
        "    }\n"
        "\n"
        "    @api_key {\n"
        "        path /v1/*\n"
        "        header Authorization \"Bearer {$SPEACHES_API_KEY}\"\n"
        "    }\n"
        "    handle @api_key {\n"
        "        reverse_proxy speaches:8000 {\n"
        "            header_up -Authorization\n"
        "        }\n"
        "    }\n"
        "\n"
        "    handle {\n"
        "        basic_auth {\n"
        f"            {ui_user} {ui_hash}\n"
        "        }\n"
        "        reverse_proxy speaches:8000 {\n"
        "            header_up -Authorization\n"
        "        }\n"
        "    }\n"
        "}\n"
    )
    env_text = f"SPEACHES_API_KEY={api_key}\n"
    creds_text = (
        f"Web UI: https://{domain}\n"
        f"Login:  {ui_user}\n"
        f"Pass:   {ui_password}\n"
        f"API:    https://{domain}/v1\n"
        f"Key:    {api_key}\n"
        "Model:  Systran/faster-whisper-small\n"
    )

    files: list[tuple[str, str, int]] = [
        ("docker-compose.yml", compose_text, 0o644),
        ("Caddyfile", caddyfile_text, 0o600),
        (".env", env_text, 0o600),
        ("credentials.txt", creds_text, 0o600),
    ]
    for fname, content, mode in files:
        target = bundle_dir / fname
        if target.is_symlink():
            raise RuntimeError(f"Refusing symlinked file: {target}")
        target.write_text(content, encoding="utf-8")
        os.chmod(target, mode)
        _chown_user(target, user)

    return {
        "dir": str(bundle_dir),
        "domain": domain,
        "ui_user": ui_user,
        "ui_password": ui_password,
        "api_key": api_key,
        "model": "Systran/faster-whisper-small",
        "creds_file": str(bundle_dir / "credentials.txt"),
    }


def _prompt_speaches_openship_domain(data_dir: Path) -> str:
    free_dom, custom_dom = _suggest_speaches_domains(data_dir)
    opts: list[tuple[str, str]] = []
    if free_dom:
        opts.append(("free", ui.ico("cloud", t("sp_dom_free", domain=free_dom))))
    if custom_dom:
        opts.append(("suggested", ui.ico("web", t("sp_dom_suggested", domain=custom_dom))))
    opts.append(("custom", ui.ico("web", t("sp_dom_custom"))))

    while True:
        pick = ui.select(t("sp_dom_prompt"), opts, default=0) or "custom"
        if pick == "free" and free_dom:
            return free_dom
        if pick == "suggested" and custom_dom:
            ip = detect_public_ipv4() or "<VPS_IP>"
            ui.info(t("dom_dns_hint", ip=ip))
            return custom_dom
        ip = detect_public_ipv4() or "<VPS_IP>"
        ui.info(t("dom_dns_hint", ip=ip))
        try:
            raw = ui.prompt_text(
                t("sp_dom_enter"),
                default=custom_dom or "",
                validator=lambda v: (
                    t("dom_opsh_cloud_err")
                    if is_opsh_cloud_domain(v)
                    else (None if is_valid_domain(normalize_domain(v)) else t("dom_err"))
                ),
            )
            return normalize_domain(raw)
        except ui.GoBack:
            continue


def _setup_speaches_for_openship(data_dir: Path, user: str) -> dict[str, str]:
    domain = _prompt_speaches_openship_domain(data_dir)
    with ui.Spinner(t("sp_openship_creating")):
        info = create_speaches_openship_bundle(data_dir, domain, user=user)
    ui.ok(t("sp_openship_ready", path=info["dir"]))
    ui.note_box(t("sp_openship_card_title"), [
        t("sp_openship_step1", path=info["dir"]),
        t("sp_openship_step2", domain=info["domain"]),
        t("sp_openship_step3", domain=info["domain"], user=info["ui_user"], password=info["ui_password"]),
        t("sp_openship_step4"),
        f"  URL:   https://{info['domain']}/v1",
        f"  Model: {info['model']}",
        f"  Key:   {info['api_key']}",
        "",
        t("sp_openship_saved", path=info["creds_file"]),
    ])
    return info


def apply_ai_setup(
    repo_root: Path,
    data_dir: Path,
    user: str,
    selected_tools: list[str],
    workspace_repo: str = "",
    *,
    interactive: bool = True,
    tailscale_cb=None,
) -> tuple[list[str], list[str]]:
    """Install agent foundation (including uv), RAM guardrails, selected tools & optional Workspace.
    When interactive=True, offers Openship template vs automatic local install for Speaches (if Openship active),
    and immediate guided sign-in and live pairing for T3 Code, Paseo & Orca.
    Returns (installed_ids, failed_ids). Never aborts whole run if one external installer fails.
    """
    projects_dir = str(get_security_settings(data_dir)["projects_dir"])
    st_cur = load_server_state(data_dir)
    guard_env = dict(os.environ, SERVERUP_DATA_DIR=str(data_dir), SERVER_ENV_FILE=str(data_dir / ".env"))
    if st_cur.get("earlyoom_avoid_extra"):
        guard_env["EARLYOOM_AVOID_EXTRA"] = str(st_cur["earlyoom_avoid_extra"])
    _run_agents_sh(repo_root, ["foundation", user, "--projects-dir", projects_dir], progress=t("ai_step_foundation"))

    _run_agents_sh(repo_root, ["guardrails", user], env=guard_env, progress=t("ai_step_guardrails"))

    installed: list[str] = []
    failed: list[str] = []

    for tool_id in selected_tools:
        tool = get_tool(tool_id)
        if not tool:
            continue
        title = tool.title_ru if get_lang() == "ru" else tool.title_en
        try:
            _run_agents_sh(repo_root, ["install", user, tool_id], progress=t("ai_installing_tool", name=title))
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
    has_web = bool(st.get("web_enabled")) or get_deploy_engine(data_dir) != "none" or bool(active_profiles(data_dir / ".env"))
    st["ai_tools"] = sorted(prev_tools)
    st["web_enabled"] = has_web
    st["agents_enabled"] = True
    st["user"] = user
    if "voice-asr" in installed or "speaches" in installed or "tinyasr" in installed:
        st["voice_enabled"] = True
    if "voice-asr" in installed:
        prev_tools.discard("speaches")
        prev_tools.discard("tinyasr")
        st["ai_tools"] = sorted(prev_tools)
        st.pop("speaches_mode", None)
        st.pop("speaches_domain", None)
    elif "speaches" in installed:
        st["speaches_mode"] = "local"
    if workspace_repo:
        st["workspace_repo"] = workspace_repo
    st["role"] = compute_effective_role(has_web=has_web, has_agents=True)
    save_server_state(data_dir, st, user=user)

    if interactive:
        cli_ids = {tool.id for tool in tools_by_layer("cli")}
        ui_ids = {tool.id for tool in tools_by_layer("ui")}
        ready_shells = [tid for tid in installed if tid in ui_ids]
        ready_cli = [tid for tid in installed if tid in cli_ids]
        if ready_shells:
            if ready_cli:
                configure_agent_logins(user, ready_cli)
            voice_backend = "voice-asr" if "voice-asr" in prev_tools else ("speaches" if "speaches" in prev_tools else ("tinyasr" if "tinyasr" in prev_tools else ""))
            configure_installed_shells(
                repo_root,
                data_dir,
                user,
                ready_shells,
                voice_backend=voice_backend,
                ask_first=True,
                tailscale_cb=tailscale_cb,
            )

    return installed, failed


def prompt_ai_selection(
    preselected: list[str] | None = None,
    *,
    quick: bool = False,
    include_voice_and_skills: bool = True,
) -> tuple[list[str], str, bool]:
    """4 crisp independent steps with full Esc step-back:
      Step 1: Terminal coding agents
      Step 2: Desktop / phone shells (T3 Code, Paseo, Orca)
      Step 3: Server voice engine (Speaches / TinyASR / None)  [when include_voice_and_skills]
      Step 4: Shared skills & rules (SkillShare)               [when include_voice_and_skills]
    Returns (selected_tool_ids, workspace_repo, needs_tailscale).
    """
    lang = get_lang()
    pre = set(preselected or [])

    cli_opts = [
        (tool.id, ui.ico("code", tool.title_ru if lang == "ru" else tool.title_en), tool.hint_ru if lang == "ru" else tool.hint_en)
        for tool in tools_by_layer("cli")
    ]
    shell_opts = [
        (tool.id, ui.ico("phone", tool.title_ru if lang == "ru" else tool.title_en), tool.hint_ru if lang == "ru" else tool.hint_en)
        for tool in tools_by_layer("ui")
    ]
    va_spec = get_tool("voice-asr")
    voice_opts: list[tuple[str, str, str]] = [
        ("voice-asr", ui.ico("voice", va_spec.title_ru if lang == "ru" else va_spec.title_en), va_spec.hint_ru if lang == "ru" else va_spec.hint_en) if va_spec else ("voice-asr", "Voice ASR (GigaAM v4 / TinyASR)", ""),
        ("none", ui.ico("cancel", t("ai_voice_none")), ""),
    ]

    picked_cli = [x for x in pre if x in {o[0] for o in cli_opts}]
    picked_shells = [x for x in pre if x in {o[0] for o in shell_opts}]
    picked_voice = "voice-asr" if ("voice-asr" in pre or "speaches" in pre or "tinyasr" in pre) else "none"
    want_skillshare = ("skillshare" in pre) or quick

    total_steps = 4 if include_voice_and_skills else 2
    step = 0
    while step < total_steps:
        if step == 0:
            picked_cli = ui.multiselect(t("ai_pick_cli"), cli_opts, selected=picked_cli)
            step = 1
        elif step == 1:
            try:
                picked_shells = ui.multiselect(t("ai_pick_shells"), shell_opts, selected=picked_shells)
                step = 2
            except ui.GoBack:
                step = 0
        elif step == 2:
            try:
                def_idx = next((i for i, o in enumerate(voice_opts) if o[0] == picked_voice), 0)
                picked_voice = ui.select(t("ai_pick_voice"), voice_opts, default=def_idx, allow_cancel=False) or "none"
                step = 3
            except ui.GoBack:
                step = 1
        elif step == 3:
            try:
                want_skillshare = ui.confirm(t("ai_pick_skillshare_ask"), default=want_skillshare)
                step = 4
            except ui.GoBack:
                step = 2

    if picked_shells and not picked_cli:
        ui.warn(t("ai_shell_needs_agent_warn"))

    extras: list[str] = []
    if include_voice_and_skills:
        if picked_voice in ("voice-asr", "speaches", "tinyasr"):
            extras.append(picked_voice)
        if want_skillshare:
            extras.append("skillshare")
    all_picked = list(dict.fromkeys(picked_cli + picked_shells + extras))
    needs_private_net = any((get_tool(tid) and get_tool(tid).needs_private_net) for tid in all_picked)
    return all_picked, "", needs_private_net


def agent_connect_lines(data_dir: Path, user: str = "") -> list[str]:
    """Return step-by-step desktop, phone, web & TinyASR connect guides for installed shells."""
    lang = get_lang()
    target_user = user or get_server_user(data_dir)
    user_home = get_user_home(target_user) if target_user else None
    st = load_server_state(data_dir)
    found = set(detect_installed_tools(user_home)) | set(st.get("ai_tools", []))
    lines: list[str] = []
    for tool in AI_TOOLS:
        if tool.id not in found:
            continue
        guide = tool.connect_ru if lang == "ru" else tool.connect_en
        if not guide:
            continue
        if lines:
            lines.append("")
        title = tool.title_ru if lang == "ru" else tool.title_en
        lines.append(f"  ◆ {title.split(' (', 1)[0]}")
        for step in guide:
            lines.append(f"    {step}")
    if st.get("speaches_mode") == "openship" and st.get("speaches_domain") and "speaches" not in found:
        sp_dom = str(st["speaches_domain"])
        if lines:
            lines.append("")
        lines.append("  ◆ Speaches (Openship)")
        lines.append(f"    {t('sp_openship_connect_url', domain=sp_dom)}")
        lines.append(f"    {t('sp_openship_saved', path=str(data_dir / 'speaches' / 'credentials.txt'))}")
    return lines


def agent_usage_lines(data_dir: Path, user: str = "", *, with_status: bool = False) -> list[str]:
    """Return concise 'how to start' lines for installed AI tools (optionally with versions & 24/7 state)."""
    lang = get_lang()
    target_user = user or get_server_user(data_dir)
    user_home = get_user_home(target_user) if target_user else None
    st = load_server_state(data_dir)
    found = set(detect_installed_tools(user_home)) | set(st.get("ai_tools", []))
    lines: list[str] = []
    for tool in AI_TOOLS:
        if tool.id not in found:
            continue
        base = tool.usage_ru if lang == "ru" else tool.usage_en
        if with_status:
            badges: list[str] = []
            ver = get_tool_version(target_user, tool)
            if ver:
                badges.append(ver)
            if tool.service_cmd or tool.service_port:
                svc = get_service_state(tool.id)
                port_tag = f"127.0.0.1:{tool.service_port}" if tool.service_port else "loopback"
                badges.append(f"24/7: {svc} ({port_tag})")
            suffix = f"  [{' · '.join(badges)}]" if badges else ""
            lines.append("  " + base + suffix)
        else:
            lines.append("  " + base)
    if st.get("speaches_mode") == "openship" and st.get("speaches_domain") and "speaches" not in found:
        lines.append(f"  Speaches (Openship) -> https://{st['speaches_domain']}  (API: https://{st['speaches_domain']}/v1)")
    if st.get("workspace_repo"):
        lines.append("  " + t("card_workspace_line", repo=st["workspace_repo"]))
    return lines


def action_manage_services(repo_root: Path, data_dir: Path, user: str) -> None:
    """Enable or disable loopback-only 24/7 systemd services for installed background AI tools."""
    user_home = get_user_home(user)
    st = load_server_state(data_dir)
    installed = set(detect_installed_tools(user_home)) | set(st.get("ai_tools", []))
    available = [tool for tool in background_tools() if tool.id in installed]
    if not available:
        ui.info(t("ai_svc_none"))
        return

    lang = get_lang()
    while True:
        opts: list[tuple[str, str, str]] = []
        for tool in available:
            state_lbl = get_service_state(tool.id)
            title = tool.title_ru if lang == "ru" else tool.title_en
            port_info = f"127.0.0.1:{tool.service_port}" if tool.service_port else "loopback"
            dot = "●" if state_lbl == "active" else "○"
            ic_name = "voice" if tool.id in ("voice-asr", "speaches", "tinyasr") else "service"
            opts.append((tool.id, f"{dot} {ui.ico(ic_name, title)} · {state_lbl}", t("ai_svc_hint", addr=port_info)))
        opts.append(("back", ui.ico("back", t("back")), ""))

        picked = ui.select(t("ai_svc_title"), opts, allow_cancel=True)
        if picked in (None, "back"):
            return
        tool_spec = get_tool(picked)
        tool_title = (tool_spec.title_ru if lang == "ru" else tool_spec.title_en) if tool_spec else picked
        cur = get_service_state(picked)
        try:
            if cur == "active":
                if ui.confirm(t("ai_svc_confirm_stop", name=tool_title), default=True):
                    with ui.Spinner(t("ai_svc_disabling", name=tool_title)):
                        _run_agents_sh(repo_root, ["service", user, picked, "disable"], capture=True)
                    teardown_serve_for_ids(data_dir, [picked], user=user)
                    ui.ok(t("ai_svc_disabled", name=tool_title))
            else:
                with ui.Spinner(t("ai_svc_enabling", name=tool_title)):
                    _run_agents_sh(repo_root, ["service", user, picked, "enable"], capture=True)
                ui.ok(t("ai_svc_enabled", name=tool_title))
        except ui.GoBack:
            continue


def action_uninstall_tool(repo_root: Path, data_dir: Path, user: str) -> None:
    """Cleanly uninstall one AI tool and its systemd unit without deleting user data folders."""
    while True:
        user_home = get_user_home(user)
        st = load_server_state(data_dir)
        installed = set(detect_installed_tools(user_home)) | set(st.get("ai_tools", []))
        lang = get_lang()
        opts: list[tuple[str, str]] = [
            (tool.id, ui.ico("remove", tool.title_ru if lang == "ru" else tool.title_en))
            for tool in AI_TOOLS if tool.id in installed
        ]
        if not opts:
            ui.info(t("ai_none_installed"))
            return
        opts.append(("back", ui.ico("back", t("back"))))

        picked = ui.select(t("ai_remove_prompt"), opts, allow_cancel=True)
        if picked in (None, "back"):
            return
        tool_spec = get_tool(picked)
        tool_title = (tool_spec.title_ru if lang == "ru" else tool_spec.title_en) if tool_spec else picked
        proj_dir = str(get_security_settings(data_dir)["projects_dir"])
        try:
            if not ui.confirm(t("ai_remove_confirm", name=tool_title, projects_dir=proj_dir), default=False):
                continue
        except ui.GoBack:
            continue
        with ui.Spinner(t("ai_removing_tool", name=tool_title)):
            _run_agents_sh(repo_root, ["uninstall", user, picked], capture=True)
        teardown_serve_for_ids(data_dir, [picked], user=user)
        st = load_server_state(data_dir)
        st["ai_tools"] = [x for x in st.get("ai_tools", []) if x != picked]
        save_server_state(data_dir, st, user=user)
        ui.ok(t("ai_removed_ok", name=tool_title))
        return


def action_agents_menu(repo_root: Path = REPO_ROOT, data_dir: Path | None = None) -> None:
    if os.geteuid() != 0:
        ui.err(t("need_root"))
        return
    data_dir = data_dir or repo_root
    user = get_server_user(data_dir)
    if not user:
        ui.err(t("ai_no_user"))
        return

    from cli.menus import install_tailscale

    while True:
        st = load_server_state(data_dir)
        user_home = get_user_home(user)
        found = set(detect_installed_tools(user_home)) | set(st.get("ai_tools", []))
        ui_found = [tid for tid in ("t3code", "paseo", "orca") if tid in found]
        bg_found = [tool for tool in background_tools() if tool.id in found]
        bg_active = sum(1 for tool in bg_found if get_service_state(tool.id) == "active")

        opts: list[tuple[str, str]] = [
            ("install", f"{'●' if found else '○'} {ui.ico('install', t('ai_menu_install'))} · {t('st_count', count=len(found)) if found else t('st_off')}"),
        ]
        if ui_found:
            shell_names = ", ".join({"t3code": "T3 Code", "paseo": "Paseo", "orca": "Orca"}[s] for s in ui_found)
            opts.append(("pair", f"● {ui.ico('pair', t('ai_menu_pair'))} · {shell_names}"))
        if "paseo" in found:
            p_dom = load_service_credentials(data_dir, "paseo").get("domain", "")
            opts.append(("web_paseo", f"{'●' if p_dom else '○'} {ui.ico('web', t('ai_menu_web_paseo'))} · {p_dom or t('st_off')}"))
        if "t3code" in found:
            t3_dom = load_service_credentials(data_dir, "t3code").get("domain", "")
            opts.append(("web_t3", f"{'●' if t3_dom else '○'} {ui.ico('web', t('ai_menu_web_t3'))} · {t3_dom or t('st_off')}"))
        if bg_found:
            opts.append(("services", f"{'●' if bg_active else '○'} {ui.ico('service', t('ai_menu_services'))} · {bg_active}/{len(bg_found)}"))
        v_dom = load_service_credentials(data_dir, "voice").get("domain", "") or load_service_credentials(data_dir, "speaches").get("domain", "")
        has_voice = "voice-asr" in found or "speaches" in found or "tinyasr" in found or bool(v_dom)
        voice_badge = v_dom or ("GigaAM / ONNX" if "voice-asr" in found else ("Speaches" if "speaches" in found else ("TinyASR" if "tinyasr" in found else t("st_off"))))
        opts.append(("voice", f"{'●' if has_voice else '○'} {ui.ico('voice', t('vc_menu_title'))} · {voice_badge}"))
        ss_creds = load_skillshare_ui_credentials(data_dir)
        ss_dom = ss_creds.get("SKILLSHARE_UI_DOMAIN", "").strip()
        ss_repo = str(st.get("skills_repo") or "").strip()
        ss_on = "skillshare" in found or bool(ss_dom) or bool(ss_repo)
        ss_badge = ss_dom or ss_repo or (t("st_on") if "skillshare" in found else t("st_off"))
        opts.append(("skillshare", f"{'●' if ss_on else '○'} {ui.ico('sync', t('ai_menu_skillshare'))} · {ss_badge}"))
        if found:
            opts.append(("status", ui.ico("status", t("ai_menu_status"))))
            opts.append(("remove", ui.ico("remove", t("ai_menu_remove"))))
        opts.append(("back", ui.ico("back", t("back"))))

        choice = ui.select(t("ai_menu_title"), opts, allow_cancel=True)
        if choice in (None, "back"):
            return
        try:
            if choice == "install":
                st = load_server_state(data_dir)
                picked, _, _ = prompt_ai_selection(preselected=st.get("ai_tools", []), quick=False, include_voice_and_skills=False)
                if picked:
                    apply_ai_setup(
                        repo_root, data_dir, user, picked,
                        interactive=True, tailscale_cb=install_tailscale,
                    )
                    ui.ok(t("ai_updated"))
                    connect_lines = agent_connect_lines(data_dir, user)
                    if connect_lines:
                        ui.note_box(t("ai_connect_title"), connect_lines)
            elif choice == "web_paseo":
                action_web_service_submenu(repo_root, data_dir, "paseo")
            elif choice == "web_t3":
                action_web_service_submenu(repo_root, data_dir, "t3code")
            elif choice == "voice":
                action_voice_menu(repo_root, data_dir)
            elif choice == "pair":
                st = load_server_state(data_dir)
                user_home = get_user_home(user)
                found = set(detect_installed_tools(user_home)) | set(st.get("ai_tools", []))
                ui_ids = [tid for tid in ("t3code", "paseo", "orca") if tid in found]
                cli_ids = [tool.id for tool in tools_by_layer("cli") if tool.id in found]
                if not ui_ids:
                    ui.info(t("ai_pair_none"))
                else:
                    if cli_ids:
                        configure_agent_logins(user, cli_ids)
                    voice_backend = "voice-asr" if "voice-asr" in found else ("speaches" if "speaches" in found else ("tinyasr" if "tinyasr" in found else ""))
                    configure_installed_shells(
                        repo_root, data_dir, user, ui_ids,
                        voice_backend=voice_backend,
                        ask_first=False,
                        tailscale_cb=install_tailscale,
                    )
            elif choice == "services":
                action_manage_services(repo_root, data_dir, user)
            elif choice == "skillshare":
                action_skillshare_menu(repo_root, data_dir)
            elif choice == "remove":
                action_uninstall_tool(repo_root, data_dir, user)
            elif choice == "status":
                lines = agent_usage_lines(data_dir, user, with_status=True)
                ui.note_box(t("ai_status_title"), lines or [t("ai_none_installed")])
                connect_lines = agent_connect_lines(data_dir, user)
                if connect_lines:
                    ui.note_box(t("ai_connect_title"), connect_lines)
        except ui.GoBack:
            continue
