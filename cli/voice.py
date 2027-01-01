"""Independent Voice & Models hub: lightweight ONNX Voice ASR (GigaAM v4, TinyASR, Parakeet) + Web Admin UI."""

from __future__ import annotations

import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import urllib.error
import urllib.request

from cli import ui
from cli.catalog import detect_installed_tools
from cli.i18n import get_lang, t
from cli.state import (
    REPO_ROOT,
    get_server_user,
    get_user_home,
    load_server_state,
    resolve_data_dir,
    save_server_state,
)
from cli.webproxy import (
    action_web_service_submenu,
    clear_service_credentials,
    enable_web_service,
    is_web_service_running,
    load_service_credentials,
    teardown_service_proxy,
)

_MODEL_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/-]{1,120}$")


def is_valid_model_id(raw: str) -> bool:
    s = raw.strip()
    return bool(_MODEL_ID_RE.fullmatch(s)) and ".." not in s and not s.startswith("/")


def _voice_local_base(data_dir: Path) -> str:
    creds = load_service_credentials(data_dir, "voice")
    host = creds.get("bind_host", "127.0.0.1") if creds else "127.0.0.1"
    return f"http://{host}:8765"


def fetch_voice_state(data_dir: Path) -> dict:
    """Query local Voice ASR /api/state (returns {} if stopped)."""
    url = f"{_voice_local_base(data_dir)}/api/state"
    try:
        with urllib.request.urlopen(url, timeout=4) as resp:
            data = json.loads(resp.read(2 * 1024 * 1024).decode("utf-8", errors="replace"))
            return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _voice_api_post(data_dir: Path, path: str, payload: dict, *, timeout: int = 30) -> dict:
    url = f"{_voice_local_base(data_dir)}{path}"
    req = urllib.request.Request(
        url,
        method="POST",
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read(1024 * 1024).decode("utf-8", errors="replace"))
    except urllib.error.HTTPError as exc:
        body = exc.read(512).decode("utf-8", errors="replace").strip()
        raise RuntimeError(f"HTTP {exc.code}: {body or exc.reason}") from exc


def get_paseo_stt_config(user_home: Path | None) -> dict[str, str]:
    """Read current Paseo dictation STT settings from ~/.paseo/config.json."""
    if not user_home:
        return {}
    cfg = user_home / ".paseo" / "config.json"
    if not cfg.is_file() or cfg.is_symlink():
        return {}
    try:
        data = json.loads(cfg.read_text(encoding="utf-8"))
        stt = data.get("features", {}).get("dictation", {}).get("stt", {})
        if isinstance(stt, dict):
            return {
                "provider": str(stt.get("provider", "")),
                "baseUrl": str(stt.get("baseUrl", "")),
                "model": str(stt.get("model", "")),
            }
    except Exception:
        pass
    return {}


def set_paseo_stt_model(
    user: str,
    user_home: Path,
    model_id: str,
    *,
    base_url: str = "http://127.0.0.1:8765/v1",
    api_key: str = "local",
    restart_service: bool = True,
) -> None:
    """Atomically update Paseo's dictation STT endpoint/model in ~/.paseo/config.json."""
    paseo_dir = user_home / ".paseo"
    cfg = paseo_dir / "config.json"
    if paseo_dir.is_symlink() or cfg.is_symlink():
        raise RuntimeError(f"Refusing symlinked Paseo config: {cfg}")
    paseo_dir.mkdir(parents=True, exist_ok=True)
    data: dict = {}
    if cfg.is_file():
        try:
            loaded = json.loads(cfg.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                data = loaded
        except Exception:
            data = {}
    data.setdefault("version", 1)
    features = data.setdefault("features", {})
    if not isinstance(features, dict):
        features = {}
        data["features"] = features
    dictation = features.setdefault("dictation", {})
    if not isinstance(dictation, dict):
        dictation = {}
        features["dictation"] = dictation
    dictation["stt"] = {
        "provider": "openai",
        "apiKey": api_key,
        "baseUrl": base_url,
        "model": model_id,
    }

    fd, tmp_name = tempfile.mkstemp(prefix=".config.", dir=str(paseo_dir))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(data, fh, indent=2, ensure_ascii=False)
            fh.write("\n")
        os.chmod(tmp_name, 0o600)
        if os.geteuid() == 0 and user:
            try:
                import pwd
                pw = pwd.getpwnam(user)
                os.chown(paseo_dir, pw.pw_uid, pw.pw_gid)
                os.chown(tmp_name, pw.pw_uid, pw.pw_gid)
            except Exception:
                pass
        os.replace(tmp_name, cfg)
    except Exception:
        Path(tmp_name).unlink(missing_ok=True)
        raise

    if restart_service and shutil.which("systemctl"):
        if subprocess.run(["systemctl", "is-active", "--quiet", "serverup-agent-paseo.service"], capture_output=True, check=False).returncode == 0:
            subprocess.run(["systemctl", "restart", "serverup-agent-paseo.service"], capture_output=True, timeout=15, check=False)


def _run_agents_sh(repo_root: Path, args: list[str], progress: str = "") -> None:
    cmd = ["bash", str(repo_root / "system/agents.sh"), *args]
    if progress:
        ui.run_progress(progress, cmd, cwd=repo_root)
        return
    res = subprocess.run(cmd, cwd=str(repo_root), stdin=subprocess.DEVNULL, capture_output=True, text=True, check=False)
    if res.returncode != 0:
        raise RuntimeError((res.stderr or res.stdout or f"Exit code {res.returncode}").strip())


def _fmt_mb(num_bytes: int) -> str:
    if not num_bytes:
        return "0 MB"
    if num_bytes >= 1_000_000_000:
        return f"{num_bytes / 1_000_000_000:.2f} GB"
    return f"{max(1, round(num_bytes / 1_000_000))} MB"


def _has_legacy_speaches(data_dir: Path, user_home: Path | None) -> bool:
    if is_web_service_running("speaches"):
        return True
    if user_home and (user_home / ".local/bin/speaches-server").is_file():
        return True
    if load_service_credentials(data_dir, "speaches"):
        return True
    st = load_server_state(data_dir)
    return "speaches" in (st.get("ai_tools") or [])


def _remove_legacy_speaches(repo_root: Path, data_dir: Path, user: str) -> None:
    with ui.Spinner(t("vc_removing_speaches")):
        teardown_service_proxy(data_dir, "speaches")
        clear_service_credentials(data_dir, "speaches")
        try:
            _run_agents_sh(repo_root, ["uninstall", user, "speaches"])
        except Exception:
            pass
        st = load_server_state(data_dir)
        st["ai_tools"] = [x for x in (st.get("ai_tools") or []) if x != "speaches"]
        st.pop("speaches_mode", None)
        st.pop("speaches_domain", None)
        save_server_state(data_dir, st, user=user)
    ui.ok(t("vc_speaches_removed"))


def install_voice_asr(repo_root: Path, data_dir: Path, user: str) -> bool:
    """Install lightweight ONNX Voice ASR (GigaAM v4 default) and remove legacy heavy Speaches."""
    if os.geteuid() != 0:
        ui.err(t("need_root"))
        return False
    had_speaches_web = bool(load_service_credentials(data_dir, "speaches").get("domain"))
    teardown_service_proxy(data_dir, "speaches")
    clear_service_credentials(data_dir, "speaches")

    _run_agents_sh(repo_root, ["install", user, "voice-asr"], progress=t("vc_installing_asr"))
    st = load_server_state(data_dir)
    ai_tools = [x for x in (st.get("ai_tools") or []) if x not in ("speaches", "tinyasr")]
    if "voice-asr" not in ai_tools:
        ai_tools.append("voice-asr")
    st["ai_tools"] = sorted(ai_tools)
    st["voice_enabled"] = True
    st.pop("speaches_mode", None)
    st.pop("speaches_domain", None)
    save_server_state(data_dir, st, user=user)
    ui.ok(t("vc_asr_ready"))

    if had_speaches_web and ui.confirm(t("vc_migrate_web_ask"), default=True):
        enable_web_service(repo_root, data_dir, "voice", rotate_password_only=False)
    return True


def _action_download_model(data_dir: Path) -> None:
    vstate = fetch_voice_state(data_dir)
    models = vstate.get("models") or []
    opts: list[tuple[str, str, str]] = []
    for m in models:
        dot = "●" if m.get("installed") else "○"
        size = _fmt_mb(m.get("disk_bytes", 0)) if m.get("installed") else m.get("size_hint", "")
        hint = " · ".join(x for x in (m.get("model", ""), m.get("quantization", ""), size, m.get("desc", "")) if x)
        opts.append((m["slug"], f"{dot} {ui.ico('voice', m.get('label', m['slug']))}", hint))
    opts.append(("__custom__", ui.ico("plus", t("vc_model_custom")), t("vc_model_custom_hint")))
    opts.append(("back", ui.ico("back", t("back")), ""))

    pick = ui.select(t("vc_download_prompt"), opts, allow_cancel=True)
    if pick in (None, "back"):
        return
    if pick == "__custom__":
        model_id = ui.prompt_text(
            t("vc_custom_id_prompt"),
            validator=lambda v: None if is_valid_model_id(v) else t("vc_custom_id_err"),
        ).strip()
        quant = ui.select(t("vc_quant_prompt"), [
            ("int8", "int8 (compact, fast CPU)"),
            ("fp16", "fp16"),
            ("", "default (fp32)"),
            ("int4", "int4 (ultra-small)"),
        ], default=0) or ""
        payload = {"model": model_id, "quantization": quant}
        lbl = model_id
    else:
        payload = {"slug": pick}
        lbl = pick

    _voice_api_post(data_dir, "/api/models/download", payload)
    import time as _time
    with ui.Spinner(t("vc_downloading", model=lbl)):
        for _ in range(300):
            _time.sleep(1.5)
            dl = fetch_voice_state(data_dir).get("download") or {}
            if dl.get("status") == "done":
                break
            if dl.get("status") == "error":
                raise RuntimeError(dl.get("error") or "download failed")
    ui.ok(t("vc_downloaded", model=lbl))


def _action_activate_model(data_dir: Path) -> None:
    vstate = fetch_voice_state(data_dir)
    installed = [m for m in (vstate.get("models") or []) if m.get("installed")]
    if not installed:
        ui.warn(t("vc_no_models_yet"))
        return
    opts = [
        (m["slug"], f"{'●' if m.get('active') else '○'} {ui.ico('voice', m.get('label', m['slug']))} · {_fmt_mb(m.get('disk_bytes', 0))}")
        for m in installed
    ]
    opts.append(("back", ui.ico("back", t("back"))))
    pick = ui.select(t("vc_switch_paseo_prompt"), opts, allow_cancel=True)
    if pick in (None, "back"):
        return
    _voice_api_post(data_dir, "/api/models/activate", {"slug": pick})
    ui.ok(t("vc_switched_live", model=pick))


def _action_delete_model(data_dir: Path) -> None:
    vstate = fetch_voice_state(data_dir)
    installed = [m for m in (vstate.get("models") or []) if m.get("installed")]
    if not installed:
        ui.info(t("vc_no_models_yet"))
        return
    opts = [
        (m["slug"], f"{ui.ico('remove', m.get('label', m['slug']))} · {_fmt_mb(m.get('disk_bytes', 0))}")
        for m in installed
    ] + [("back", ui.ico("back", t("back")))]
    pick = ui.select(t("vc_delete_prompt"), opts, allow_cancel=True)
    if pick in (None, "back"):
        return
    if not ui.confirm(t("vc_delete_confirm", model=pick), default=False):
        return
    _voice_api_post(data_dir, "/api/models/delete", {"slug": pick})
    ui.ok(t("vc_deleted", model=pick))


def _show_voice_connect_card(data_dir: Path) -> None:
    creds = load_service_credentials(data_dir, "voice")
    dom = creds.get("domain", "")
    api_key = creds.get("api_key", "")
    vstate = fetch_voice_state(data_dir)
    active_slug = vstate.get("active_slug", "gigaam-v4-e2e-rnnt-int8")
    lines: list[str] = []
    if dom and api_key:
        lines.extend([
            t("vc_connect_public_head"),
            f"  URL:   https://{dom}/v1",
            f"  Key:   {api_key}",
            f"  Model: default  ({active_slug})",
            "",
        ])
    lines.extend([
        t("vc_connect_local_head"),
        f"  URL:   {_voice_local_base(data_dir)}/v1",
        "  Key:   local",
        f"  Model: default  ({active_slug})",
    ])
    ui.note_box(t("vc_connect_title"), lines)


def action_voice_menu(repo_root: Path = REPO_ROOT, data_dir: Path | None = None) -> None:
    """Interactive Voice & Models hub: ONNX Voice ASR (GigaAM v4 / TinyASR / Parakeet) + Web Admin UI."""
    d_dir = data_dir or resolve_data_dir(repo_root)
    user = get_server_user(d_dir)
    user_home = get_user_home(user) if user else None

    while True:
        st = load_server_state(d_dir)
        found = set(detect_installed_tools(user_home)) | set(st.get("ai_tools", []))
        has_asr = "voice-asr" in found or is_web_service_running("voice")
        has_old_sp = _has_legacy_speaches(d_dir, user_home)
        creds = load_service_credentials(d_dir, "voice")
        v_dom = creds.get("domain", "")
        v_running = is_web_service_running("voice")
        vstate = fetch_voice_state(d_dir) if v_running else {}
        models = [m for m in (vstate.get("models") or []) if m.get("installed")]
        active_slug = vstate.get("active_slug", "")
        disk_str = _fmt_mb(int(vstate.get("total_disk_bytes") or 0))

        card_lines: list[str] = []
        if has_asr:
            card_lines.append(
                f"{ui.icon('voice')}  Voice ASR ({'ON' if v_running else 'OFF'}) · {t('vc_models_count', count=len(models))} · {disk_str}"
            )
            if active_slug:
                card_lines.append(f"{ui.icon('check')}  {t('vc_active_label')}: {active_slug}")
        if v_dom:
            card_lines.append(f"{ui.icon('web')}  https://{v_dom}")
        if has_old_sp:
            card_lines.append(f"{ui.icon('clean')}  {t('vc_legacy_speaches_note')}")
        if card_lines:
            ui.note_box(t("vc_menu_title"), card_lines)

        opts: list[tuple[str, str]] = []
        if has_asr:
            web_badge = v_dom or (t("ss_ui_local_mode") if creds.get("proxy_mode") == "local" else t("st_off"))
            opts.append(("web", f"{'●' if v_dom else '○'} {ui.ico('web', t('vc_act_web_admin'))} · {web_badge}"))
            opts.append(("download", ui.ico("install", t("vc_act_download"))))
            opts.append(("activate", ui.ico("voice", t("vc_act_switch")) + (f" · {active_slug}" if active_slug else "")))
            if models:
                opts.append(("delete", ui.ico("remove", t("vc_act_delete"))))
            opts.append(("connect", ui.ico("key", t("vc_act_connect"))))
        else:
            opts.append(("install", f"○ {ui.ico('install', t('vc_act_install_asr'))}"))
        if has_old_sp:
            opts.append(("rm_speaches", ui.ico("clean", t("vc_act_rm_speaches"))))
        opts.append(("back", ui.ico("back", t("back"))))

        choice = ui.select(t("vc_menu_title"), opts, allow_cancel=True)
        if choice in (None, "back"):
            return
        try:
            if choice == "install":
                if user:
                    install_voice_asr(repo_root, d_dir, user)
                    ui.pause()
                else:
                    ui.err(t("ai_no_user"))
            elif choice == "web":
                action_web_service_submenu(repo_root, d_dir, "voice")
            elif choice == "download":
                _action_download_model(d_dir)
                ui.pause()
            elif choice == "activate":
                _action_activate_model(d_dir)
                ui.pause()
            elif choice == "delete":
                _action_delete_model(d_dir)
                ui.pause()
            elif choice == "connect":
                _show_voice_connect_card(d_dir)
                ui.pause()
            elif choice == "rm_speaches":
                if user and ui.confirm(t("vc_rm_speaches_confirm"), default=True):
                    _remove_legacy_speaches(repo_root, d_dir, user)
                    ui.pause()
        except ui.GoBack:
            continue
        except Exception as exc:
            ui.error_box(t("err_title"), str(exc))
            ui.pause()
