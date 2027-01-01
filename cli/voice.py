"""Independent Voice & Models hub: Speaches (STT/TTS models + HTTPS Web/API) + TinyASR + Paseo switcher."""

from __future__ import annotations

import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import urllib.error
import urllib.parse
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
    is_web_service_running,
    load_service_credentials,
    service_access_lines,
)

# Verified CPU-friendly models from Speaches live registry
SPEACHES_STT_MODELS: tuple[tuple[str, str, str], ...] = (
    (
        "Systran/faster-whisper-small",
        "~500 MB · fast, RU/EN (2 GB+ RAM)",
        "~500 МБ · быстрая, русский и английский (от 2 ГБ памяти)",
    ),
    (
        "Systran/faster-whisper-medium",
        "~1.5 GB · higher accuracy for RU/EN (4 GB+ RAM)",
        "~1.5 ГБ · выше точность для русского (от 4 ГБ памяти)",
    ),
    (
        "deepdml/faster-whisper-large-v3-turbo-ct2",
        "~1.6 GB · best speed & quality for RU/EN (4–8 GB+ RAM)",
        "~1.6 ГБ · лучшая скорость и качество для русского (от 4–8 ГБ памяти)",
    ),
    (
        "Systran/faster-distil-whisper-large-v3",
        "~1.5 GB · fast English recognition",
        "~1.5 ГБ · быстрое распознавание английского",
    ),
)

SPEACHES_TTS_MODELS: tuple[tuple[str, str, str], ...] = (
    (
        "speaches-ai/Kokoro-82M-v1.0-ONNX-int8",
        "~100 MB · natural English TTS",
        "~100 МБ · естественная английская озвучка",
    ),
    (
        "speaches-ai/piper-ru_RU-dmitri-medium",
        "~65 MB · Russian male voice (Dmitri)",
        "~65 МБ · русский мужской голос (Дмитрий)",
    ),
    (
        "speaches-ai/piper-ru_RU-irina-medium",
        "~65 MB · Russian female voice (Irina)",
        "~65 МБ · русский женский голос (Ирина)",
    ),
)

_MODEL_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/-]{1,120}$")


def is_valid_model_id(raw: str) -> bool:
    s = raw.strip()
    return bool(_MODEL_ID_RE.fullmatch(s)) and ".." not in s and not s.startswith("/")


def _speaches_local_base(data_dir: Path) -> str:
    creds = load_service_credentials(data_dir, "speaches")
    host = creds.get("bind_host", "127.0.0.1") if creds else "127.0.0.1"
    return f"http://{host}:8766"


def list_installed_speaches_models(data_dir: Path) -> list[str]:
    """Query local Speaches /v1/models and return sorted installed model IDs."""
    url = f"{_speaches_local_base(data_dir)}/v1/models"
    try:
        with urllib.request.urlopen(url, timeout=4) as resp:
            payload = json.loads(resp.read(2 * 1024 * 1024).decode("utf-8", errors="replace"))
        items = payload.get("data") if isinstance(payload, dict) else []
        return sorted({str(m.get("id", "")).strip() for m in items if isinstance(m, dict) and m.get("id")})
    except Exception:
        return []


def download_speaches_model(data_dir: Path, model_id: str) -> None:
    """Download a model inside local Speaches via POST /v1/models/{model_id}."""
    if not is_valid_model_id(model_id):
        raise ValueError(f"Invalid model ID: {model_id}")
    encoded = urllib.parse.quote(model_id.strip(), safe="")
    url = f"{_speaches_local_base(data_dir)}/v1/models/{encoded}"
    req = urllib.request.Request(url, method="POST", data=b"")
    try:
        with urllib.request.urlopen(req, timeout=600) as resp:
            if resp.status >= 400:
                raise RuntimeError(f"Speaches returned HTTP {resp.status}")
    except urllib.error.HTTPError as exc:
        body = exc.read(512).decode("utf-8", errors="replace").strip()
        raise RuntimeError(f"HTTP {exc.code}: {body or exc.reason}") from exc


def delete_speaches_model(data_dir: Path, model_id: str) -> None:
    """Delete an installed model inside local Speaches via DELETE /v1/models/{model_id}."""
    if not is_valid_model_id(model_id):
        raise ValueError(f"Invalid model ID: {model_id}")
    encoded = urllib.parse.quote(model_id.strip(), safe="")
    url = f"{_speaches_local_base(data_dir)}/v1/models/{encoded}"
    req = urllib.request.Request(url, method="DELETE")
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            if resp.status >= 400:
                raise RuntimeError(f"Speaches returned HTTP {resp.status}")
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
    base_url: str = "http://127.0.0.1:8766/v1",
    api_key: str = "local",
    restart_service: bool = True,
) -> None:
    """Atomically switch Paseo's active dictation STT model in ~/.paseo/config.json."""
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


def _install_voice_engine(repo_root: Path, data_dir: Path, user: str) -> None:
    if os.geteuid() != 0:
        ui.err(t("need_root"))
        return
    lang = get_lang()
    pick = ui.select(t("vc_pick_engine"), [
        ("speaches", ui.ico("voice", "Speaches"), t("vc_eng_speaches_hint")),
        ("tinyasr", ui.ico("voice", "TinyASR"), t("vc_eng_tinyasr_hint")),
        ("back", ui.ico("back", t("back")), ""),
    ], default=0, allow_cancel=True)
    if pick in (None, "back"):
        return
    title = "Speaches" if pick == "speaches" else "TinyASR"
    _run_agents_sh(repo_root, ["install", user, pick], progress=t("ai_installing_tool", name=title))
    st = load_server_state(data_dir)
    ai_tools = set(st.get("ai_tools", []))
    ai_tools.add(pick)
    st["ai_tools"] = sorted(ai_tools)
    st["voice_enabled"] = True
    if pick == "speaches":
        st["speaches_mode"] = "local"
    save_server_state(data_dir, st, user=user)
    ui.ok(t("vc_engine_installed", name=title))
    if lang == "ru":
        ui.dim(t("vc_paseo_auto_hint"))


def _action_download_model(data_dir: Path) -> None:
    lang = get_lang()
    installed = set(list_installed_speaches_models(data_dir))
    opts: list[tuple[str, str, str]] = []
    for mid, en_h, ru_h in SPEACHES_STT_MODELS:
        dot = "●" if mid in installed else "○"
        opts.append((mid, f"{dot} {ui.ico('voice', mid)}", ru_h if lang == "ru" else en_h))
    for mid, en_h, ru_h in SPEACHES_TTS_MODELS:
        dot = "●" if mid in installed else "○"
        opts.append((mid, f"{dot} {ui.ico('play', mid)}", ru_h if lang == "ru" else en_h))
    opts.append(("__custom__", ui.ico("plus", t("vc_model_custom")), t("vc_model_custom_hint")))
    opts.append(("back", ui.ico("back", t("back")), ""))

    pick = ui.select(t("vc_download_prompt"), opts, allow_cancel=True)
    if pick in (None, "back"):
        return
    model_id = pick
    if pick == "__custom__":
        model_id = ui.prompt_text(
            t("vc_custom_id_prompt"),
            validator=lambda v: None if is_valid_model_id(v) else t("vc_custom_id_err"),
        ).strip()
    with ui.Spinner(t("vc_downloading", model=model_id)):
        download_speaches_model(data_dir, model_id)
    ui.ok(t("vc_downloaded", model=model_id))


def _action_switch_paseo_model(data_dir: Path, user: str, user_home: Path) -> None:
    models = list_installed_speaches_models(data_dir)
    if not models:
        ui.warn(t("vc_no_models_yet"))
        return
    cur = get_paseo_stt_config(user_home).get("model", "")
    opts: list[tuple[str, str]] = [
        (m, f"{'●' if m == cur else '○'} {ui.ico('voice', m)}")
        for m in models
    ]
    opts.append(("back", ui.ico("back", t("back"))))
    pick = ui.select(t("vc_switch_paseo_prompt"), opts, allow_cancel=True)
    if pick in (None, "back"):
        return
    base_url = f"{_speaches_local_base(data_dir)}/v1"
    with ui.Spinner(t("vc_switching_paseo", model=pick)):
        set_paseo_stt_model(user, user_home, pick, base_url=base_url)
    ui.ok(t("vc_switched_paseo", model=pick))


def _action_delete_model(data_dir: Path) -> None:
    models = list_installed_speaches_models(data_dir)
    if not models:
        ui.info(t("vc_no_models_yet"))
        return
    opts = [(m, ui.ico("remove", m)) for m in models] + [("back", ui.ico("back", t("back")))]
    pick = ui.select(t("vc_delete_prompt"), opts, allow_cancel=True)
    if pick in (None, "back"):
        return
    if not ui.confirm(t("vc_delete_confirm", model=pick), default=False):
        return
    with ui.Spinner(t("vc_deleting", model=pick)):
        delete_speaches_model(data_dir, pick)
    ui.ok(t("vc_deleted", model=pick))


def _show_voice_connect_card(data_dir: Path, user_home: Path | None) -> None:
    creds = load_service_credentials(data_dir, "speaches")
    dom = creds.get("domain", "")
    api_key = creds.get("api_key", "")
    cur_model = get_paseo_stt_config(user_home).get("model", "") or "Systran/faster-whisper-small"
    lines: list[str] = []
    if dom and api_key:
        lines.extend([
            t("vc_connect_public_head"),
            f"  URL:   https://{dom}/v1",
            f"  Key:   {api_key}",
            f"  Model: {cur_model}",
            "",
        ])
    lines.extend([
        t("vc_connect_local_head"),
        f"  URL:   {_speaches_local_base(data_dir)}/v1",
        "  Key:   local",
        f"  Model: {cur_model}",
    ])
    ui.note_box(t("vc_connect_title"), lines)


def action_voice_menu(repo_root: Path = REPO_ROOT, data_dir: Path | None = None) -> None:
    """Interactive Voice & Models hub: Speaches Web UI/API, model downloads, Paseo switcher & TinyASR."""
    d_dir = data_dir or resolve_data_dir(repo_root)
    user = get_server_user(d_dir)
    user_home = get_user_home(user) if user else None

    while True:
        st = load_server_state(d_dir)
        found = set(detect_installed_tools(user_home)) | set(st.get("ai_tools", []))
        has_speaches = "speaches" in found or is_web_service_running("speaches")
        has_tinyasr = "tinyasr" in found
        creds = load_service_credentials(d_dir, "speaches")
        sp_dom = creds.get("domain", "")
        sp_running = is_web_service_running("speaches")
        models = list_installed_speaches_models(d_dir) if sp_running else []
        paseo_model = get_paseo_stt_config(user_home).get("model", "")

        card_lines: list[str] = []
        if has_speaches:
            card_lines.append(f"{ui.icon('voice')}  Speaches ({'ON' if sp_running else 'OFF'}) · {t('vc_models_count', count=len(models))}")
        if has_tinyasr:
            card_lines.append(f"{ui.icon('voice')}  TinyASR (127.0.0.1:8765)")
        if sp_dom:
            card_lines.append(f"{ui.icon('web')}  https://{sp_dom}")
        if paseo_model:
            card_lines.append(f"{ui.icon('phone')}  Paseo: {paseo_model}")
        if card_lines:
            ui.note_box(t("vc_menu_title"), card_lines)

        opts: list[tuple[str, str]] = []
        if has_speaches:
            web_badge = sp_dom or (t("ss_ui_local_mode") if creds.get("proxy_mode") == "local" else t("st_off"))
            opts.append(("web", f"{'●' if sp_dom else '○'} {ui.ico('web', t('vc_act_web'))} · {web_badge}"))
            opts.append(("download", ui.ico("install", t("vc_act_download"))))
            opts.append(("paseo", ui.ico("phone", t("vc_act_paseo")) + (f" · {paseo_model}" if paseo_model else "")))
            if models:
                opts.append(("delete", ui.ico("remove", t("vc_act_delete"))))
            opts.append(("connect", ui.ico("key", t("vc_act_connect"))))
        opts.append((
            "engine",
            f"{'●' if (has_speaches or has_tinyasr) else '○'} {ui.ico('voice', t('vc_act_install'))}",
        ))
        opts.append(("back", ui.ico("back", t("back"))))

        choice = ui.select(t("vc_menu_title"), opts, allow_cancel=True)
        if choice in (None, "back"):
            return
        try:
            if choice == "web":
                action_web_service_submenu(repo_root, d_dir, "speaches")
            elif choice == "download":
                _action_download_model(d_dir)
                ui.pause()
            elif choice == "paseo":
                if user and user_home:
                    _action_switch_paseo_model(d_dir, user, user_home)
                else:
                    ui.err(t("ai_no_user"))
                ui.pause()
            elif choice == "delete":
                _action_delete_model(d_dir)
                ui.pause()
            elif choice == "connect":
                _show_voice_connect_card(d_dir, user_home)
                ui.pause()
            elif choice == "engine":
                if user:
                    _install_voice_engine(repo_root, d_dir, user)
                    ui.pause()
                else:
                    ui.err(t("ai_no_user"))
        except ui.GoBack:
            continue
        except Exception as exc:
            ui.error_box(t("err_title"), str(exc))
            ui.pause()
