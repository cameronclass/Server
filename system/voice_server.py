#!/usr/bin/env python3
"""serverup Voice ASR — Ultra-light ONNX Speech-to-Text server (GigaAM v4, TinyASR, Parakeet, Whisper)
with OpenAI-compatible /v1/audio/transcriptions API and minimalist built-in Web Admin UI.
"""

from __future__ import annotations

import asyncio
import gc
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import threading
import time
from typing import Any

from fastapi import FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import HTMLResponse, JSONResponse, PlainTextResponse
import uvicorn

DATA_DIR = Path(os.environ.get("VOICE_DATA_DIR") or (Path.home() / ".local" / "share" / "serverup-voice")).resolve()
MODELS_DIR = DATA_DIR / "models"
VAD_DIR = DATA_DIR / "vad"
STATE_FILE = DATA_DIR / "state.json"
IDLE_UNLOAD_SEC = max(30, int(os.environ.get("VOICE_IDLE_UNLOAD_SEC") or "300"))
MAX_UPLOAD_BYTES = 50 * 1024 * 1024

DEFAULT_PRESETS: list[dict[str, str]] = [
    {
        "slug": "gigaam-v4-e2e-rnnt-int8",
        "model": "gigaam-v4-e2e-rnnt",
        "quantization": "int8",
        "subfolder": "",
        "default_lang": "",
        "label": "GigaAM v4",
        "size_hint": "~250 МБ",
        "desc": "RU + EN · пунктуация",
    },
    {
        "slug": "gigaam-v3-e2e-rnnt-int8",
        "model": "gigaam-v3-e2e-rnnt",
        "quantization": "int8",
        "subfolder": "",
        "default_lang": "",
        "label": "GigaAM v3",
        "size_hint": "~250 МБ",
        "desc": "RU · пунктуация",
    },
    {
        "slug": "tinyasr-en-ru-uk-int8",
        "model": "istupakov/tinyasr-onnx",
        "quantization": "int8",
        "subfolder": "en-ru-uk",
        "default_lang": "ru",
        "label": "Telegram TinyASR",
        "size_hint": "~65 МБ",
        "desc": "RU / EN / UK · сверхлёгкая",
    },
    {
        "slug": "gigaam-multilingual-v2-e2e-int8",
        "model": "gigaam-multilingual-v2-e2e-rnnt",
        "quantization": "int8",
        "subfolder": "",
        "default_lang": "",
        "label": "GigaAM Multilingual v2",
        "size_hint": "~280 МБ",
        "desc": "21 язык · пунктуация",
    },
    {
        "slug": "parakeet-tdt-06b-v3-int8",
        "model": "nemo-parakeet-tdt-0.6b-v3",
        "quantization": "int8",
        "subfolder": "",
        "default_lang": "",
        "label": "NVIDIA Parakeet v3",
        "size_hint": "~620 МБ",
        "desc": "25 языков",
    },
    {
        "slug": "whisper-podlodka-turbo-int8",
        "model": "onnx-community/whisper-podlodka-turbo-ONNX",
        "quantization": "int8",
        "subfolder": "",
        "default_lang": "",
        "label": "Whisper Podlodka Turbo",
        "size_hint": "~850 МБ",
        "desc": "RU + EN",
    },
    {
        "slug": "t-one-ru",
        "model": "t-tech/t-one",
        "quantization": "",
        "subfolder": "",
        "default_lang": "",
        "label": "T-Tech T-one",
        "size_hint": "~180 МБ",
        "desc": "RU · лёгкая",
    },
    {
        "slug": "whisper-small-int8",
        "model": "onnx-community/whisper-small",
        "quantization": "int8",
        "subfolder": "",
        "default_lang": "",
        "label": "Whisper Small",
        "size_hint": "~260 МБ",
        "desc": "99 языков",
    },
]

_MODEL_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/-]{1,120}$")
_SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{1,80}$")
_VALID_QUANTS = {"", "int8", "fp16", "fp32", "int4", "uint8", "q4", "quantized"}
_VALID_SUBFOLDER_RE = re.compile(r"^[A-Za-z0-9._/-]{0,64}$")


def _make_slug(model: str, quantization: str = "", subfolder: str = "") -> str:
    raw = f"{model}-{subfolder}-{quantization}".lower()
    slug = re.sub(r"[^a-z0-9._-]+", "-", raw).strip("-._")
    return slug[:80] or "custom-model"


def _dir_size_bytes(path: Path) -> int:
    total = 0
    if not path.is_dir():
        return 0
    for root, _, files in os.walk(path):
        for fn in files:
            try:
                total += (Path(root) / fn).stat().st_size
            except OSError:
                pass
    return total


def _process_ram_mb() -> int:
    try:
        for line in Path("/proc/self/status").read_text(encoding="utf-8", errors="ignore").splitlines():
            if line.startswith("VmRSS:"):
                kb = int(line.split()[1])
                return max(1, round(kb / 1024))
    except Exception:
        pass
    return 0


def _atomic_write_json(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(data, fh, indent=2, ensure_ascii=False)
            fh.write("\n")
        os.chmod(tmp_name, 0o600)
        os.replace(tmp_name, path)
    except Exception:
        Path(tmp_name).unlink(missing_ok=True)
        raise


def _load_state() -> dict[str, Any]:
    if STATE_FILE.is_file():
        try:
            d = json.loads(STATE_FILE.read_text(encoding="utf-8"))
            if isinstance(d, dict):
                return d
        except Exception:
            pass
    return {"active_slug": "gigaam-v4-e2e-rnnt-int8", "custom_models": []}


def _save_state(state: dict[str, Any]) -> None:
    _atomic_write_json(STATE_FILE, state)


def _installed_map() -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    if not MODELS_DIR.is_dir():
        return out
    for child in sorted(MODELS_DIR.iterdir()):
        meta_file = child / "meta.json"
        if child.is_dir() and meta_file.is_file():
            try:
                meta = json.loads(meta_file.read_text(encoding="utf-8"))
                if isinstance(meta, dict) and meta.get("slug"):
                    meta["disk_bytes"] = _dir_size_bytes(child)
                    out[meta["slug"]] = meta
            except Exception:
                continue
    return out


def _catalog_entries() -> list[dict[str, Any]]:
    st = _load_state()
    installed = _installed_map()
    by_slug: dict[str, dict[str, Any]] = {}
    for item in DEFAULT_PRESETS:
        by_slug[item["slug"]] = dict(item)
    for item in st.get("custom_models", []):
        if isinstance(item, dict) and item.get("slug"):
            by_slug[item["slug"]] = dict(item)
    for slug, meta in installed.items():
        if slug not in by_slug:
            by_slug[slug] = {
                "slug": slug,
                "model": meta.get("model", slug),
                "quantization": meta.get("quantization", ""),
                "subfolder": meta.get("subfolder", ""),
                "default_lang": meta.get("default_lang", ""),
                "label": meta.get("label", meta.get("model", slug)),
                "size_hint": "",
                "desc": "Custom ONNX model",
            }
    active_slug = st.get("active_slug", "")
    if active_slug not in installed and installed:
        active_slug = next(iter(installed))
        st["active_slug"] = active_slug
        _save_state(st)

    result: list[dict[str, Any]] = []
    for slug, entry in by_slug.items():
        inst = installed.get(slug)
        entry["installed"] = bool(inst)
        entry["active"] = (slug == active_slug)
        entry["disk_bytes"] = inst["disk_bytes"] if inst else 0
        result.append(entry)
    return result


class EngineManager:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._loaded_slug: str = ""
        self._loaded_asr: Any = None
        self._vad: Any = None
        self._last_used: float = 0.0
        self._download_lock = threading.Lock()
        self._download_job: dict[str, Any] = {"status": "idle", "slug": "", "label": "", "error": ""}
        t_idle = threading.Thread(target=self._idle_loop, daemon=True)
        t_idle.start()

    def _idle_loop(self) -> None:
        while True:
            time.sleep(30)
            with self._lock:
                if self._loaded_asr is not None and (time.monotonic() - self._last_used) >= IDLE_UNLOAD_SEC:
                    self._unload_locked()

    def _unload_locked(self) -> None:
        self._loaded_asr = None
        self._loaded_slug = ""
        gc.collect()

    def unload(self) -> None:
        with self._lock:
            self._unload_locked()

    def loaded_slug(self) -> str:
        with self._lock:
            return self._loaded_slug

    def download_status(self) -> dict[str, Any]:
        with self._download_lock:
            return dict(self._download_job)

    def _ensure_vad_locked(self) -> Any:
        if self._vad is not None:
            return self._vad
        try:
            import onnx_asr
            DATA_DIR.mkdir(parents=True, exist_ok=True)
            # onnx-asr treats an existing local_dir as offline=True; never pre-create an empty dir
            if VAD_DIR.exists() and not any(VAD_DIR.rglob("*.onnx")):
                shutil.rmtree(VAD_DIR, ignore_errors=True)
            self._vad = onnx_asr.load_vad("silero-vad", path=str(VAD_DIR))
        except Exception:
            self._vad = None
        return self._vad

    def _load_spec_locked(self, meta: dict[str, Any]) -> Any:
        slug = meta["slug"]
        if self._loaded_slug == slug and self._loaded_asr is not None:
            self._last_used = time.monotonic()
            return self._loaded_asr
        self._unload_locked()
        import onnx_asr
        model_dir = MODELS_DIR / slug
        kwargs: dict[str, Any] = {"path": str(model_dir)}
        if meta.get("quantization"):
            kwargs["quantization"] = meta["quantization"]
        if meta.get("subfolder"):
            kwargs["subfolder"] = meta["subfolder"]
        asr = onnx_asr.load_model(meta["model"], **kwargs)
        self._loaded_asr = asr
        self._loaded_slug = slug
        self._last_used = time.monotonic()
        return asr

    def download_model_sync(self, spec: dict[str, str]) -> dict[str, Any]:
        import onnx_asr
        slug = spec["slug"]
        MODELS_DIR.mkdir(parents=True, exist_ok=True)
        model_dir = MODELS_DIR / slug
        had_meta = (model_dir / "meta.json").is_file()
        # onnx-asr switches to offline=True whenever local_dir already exists; ensure fresh dir for download
        if model_dir.exists() and not had_meta:
            shutil.rmtree(model_dir, ignore_errors=True)
        kwargs: dict[str, Any] = {"path": str(model_dir)}
        if spec.get("quantization"):
            kwargs["quantization"] = spec["quantization"]
        if spec.get("subfolder"):
            kwargs["subfolder"] = spec["subfolder"]
        try:
            # Trigger download into model_dir & validate ONNX model loads cleanly on CPU
            asr = onnx_asr.load_model(spec["model"], **kwargs)
        except Exception:
            if not had_meta:
                shutil.rmtree(model_dir, ignore_errors=True)
            raise
        model_dir.mkdir(parents=True, exist_ok=True)
        meta = {
            "slug": slug,
            "model": spec["model"],
            "quantization": spec.get("quantization", ""),
            "subfolder": spec.get("subfolder", ""),
            "default_lang": spec.get("default_lang", ""),
            "label": spec.get("label", spec["model"]),
            "desc": spec.get("desc", ""),
        }
        _atomic_write_json(model_dir / "meta.json", meta)
        st = _load_state()
        if not st.get("active_slug") or st["active_slug"] not in _installed_map():
            st["active_slug"] = slug
            _save_state(st)
        is_active = (st.get("active_slug") == slug)
        with self._lock:
            self._ensure_vad_locked()
            if is_active:
                self._loaded_asr = asr
                self._loaded_slug = slug
                self._last_used = time.monotonic()
            else:
                # Release non-active newly downloaded model immediately so RAM stays lean
                del asr
                gc.collect()
        return meta

    def start_download(self, spec: dict[str, str]) -> None:
        with self._download_lock:
            if self._download_job.get("status") == "downloading":
                raise HTTPException(status_code=409, detail="Another model download is already running.")
            self._download_job = {
                "status": "downloading",
                "slug": spec["slug"],
                "label": spec.get("label", spec["model"]),
                "error": "",
            }

        def _worker() -> None:
            try:
                self.download_model_sync(spec)
                with self._download_lock:
                    self._download_job = {
                        "status": "done",
                        "slug": spec["slug"],
                        "label": spec.get("label", spec["model"]),
                        "error": "",
                    }
            except Exception as exc:
                shutil.rmtree(MODELS_DIR / spec["slug"], ignore_errors=True)
                with self._download_lock:
                    self._download_job = {
                        "status": "error",
                        "slug": spec["slug"],
                        "label": spec.get("label", spec["model"]),
                        "error": str(exc)[:300],
                    }

        threading.Thread(target=_worker, daemon=True).start()

    def transcribe_wav(self, wav_path: Path, slug: str, language: str = "") -> tuple[str, float]:
        installed = _installed_map()
        if slug not in installed:
            raise HTTPException(status_code=404, detail=f"Model not installed: {slug}")
        meta = installed[slug]
        req_lang = (language or "").strip().lower()
        if req_lang in ("auto", ""):
            req_lang = meta.get("default_lang", "")
        if "tinyasr" in meta.get("model", "").lower() and not req_lang:
            req_lang = "ru"

        t0 = time.monotonic()
        with self._lock:
            asr = self._load_spec_locked(meta)
            vad = self._ensure_vad_locked()
            rec_kwargs: dict[str, Any] = {}
            if req_lang:
                rec_kwargs["language"] = req_lang
            text = ""
            try:
                if vad is not None:
                    segs = list(asr.with_vad(vad).recognize(str(wav_path), **rec_kwargs))
                    text = " ".join(
                        (s.text if hasattr(s, "text") else str(s)).strip()
                        for s in segs
                        if (s.text if hasattr(s, "text") else str(s)).strip()
                    ).strip()
            except Exception:
                text = ""
            if not text:
                try:
                    raw = asr.recognize(str(wav_path), **rec_kwargs)
                except Exception:
                    # Retry without language kwarg if a model ignores/rejects explicit language
                    raw = asr.recognize(str(wav_path))
                if isinstance(raw, str):
                    text = raw.strip()
                elif hasattr(raw, "text"):
                    text = str(raw.text).strip()
                else:
                    text = " ".join(str(x).strip() for x in raw).strip()
            self._last_used = time.monotonic()
        elapsed_ms = round((time.monotonic() - t0) * 1000.0, 1)
        return text, elapsed_ms


engine = EngineManager()
app = FastAPI(title="serverup Voice ASR", docs_url="/docs", redoc_url=None)


def _convert_to_wav16k(src_bytes: bytes, suffix: str = ".audio") -> tuple[Path, float]:
    """Convert any audio format (.webm, .ogg, .m4a, .mp3, .wav) into 16kHz mono PCM WAV via ffmpeg."""
    in_fd, in_name = tempfile.mkstemp(prefix="voice-in-", suffix=suffix)
    out_fd, out_name = tempfile.mkstemp(prefix="voice-out-", suffix=".wav")
    os.close(out_fd)
    in_path, out_path = Path(in_name), Path(out_name)
    try:
        with os.fdopen(in_fd, "wb") as fh:
            fh.write(src_bytes)
        res = subprocess.run(
            [
                "ffmpeg", "-y", "-nostdin", "-loglevel", "error",
                "-i", str(in_path),
                "-ac", "1", "-ar", "16000", "-c:a", "pcm_s16le",
                str(out_path),
            ],
            capture_output=True, text=True, timeout=120, check=False,
        )
        if res.returncode != 0 or not out_path.is_file() or out_path.stat().st_size < 44:
            out_path.unlink(missing_ok=True)
            raise HTTPException(status_code=400, detail=f"Audio decode failed: {(res.stderr or 'invalid audio').strip()[:200]}")
        # 16kHz * 2 bytes/sample = 32000 bytes/sec (minus 44-byte WAV header)
        duration_sec = max(0.0, (out_path.stat().st_size - 44) / 32000.0)
        return out_path, round(duration_sec, 2)
    finally:
        in_path.unlink(missing_ok=True)


def _resolve_requested_slug(requested_model: str) -> str:
    installed = _installed_map()
    if not installed:
        raise HTTPException(status_code=503, detail="No ASR models installed yet. Download a model first.")
    st = _load_state()
    active = st.get("active_slug", "")
    if active not in installed:
        active = next(iter(installed))
    req = (requested_model or "").strip()
    if not req or req in ("default", "whisper-1", "tinyasr-en-ru-uk", "Systran/faster-whisper-small"):
        return active
    if req in installed:
        return req
    for slug, meta in installed.items():
        if meta.get("model") == req:
            return slug
    return active


@app.get("/health")
def health() -> dict[str, Any]:
    st = _load_state()
    return {
        "status": "ok",
        "active_model": st.get("active_slug", ""),
        "loaded_model": engine.loaded_slug(),
        "installed_count": len(_installed_map()),
    }


@app.get("/v1/models")
def v1_models() -> dict[str, Any]:
    installed = _installed_map()
    st = _load_state()
    active = st.get("active_slug", "")
    now = int(time.time())
    data = [{"id": "default", "object": "model", "created": now, "owned_by": f"active:{active}"}]
    for slug, meta in installed.items():
        data.append({"id": slug, "object": "model", "created": now, "owned_by": meta.get("model", "onnx-asr")})
    return {"object": "list", "data": data}


@app.post("/v1/audio/transcriptions")
async def v1_transcriptions(
    file: UploadFile = File(...),
    model: str = Form("default"),
    language: str = Form(""),
    response_format: str = Form("json"),
    prompt: str = Form(""),
) -> Any:
    _ = prompt
    raw = await file.read(MAX_UPLOAD_BYTES + 1)
    if len(raw) > MAX_UPLOAD_BYTES:
        raise HTTPException(status_code=413, detail="Audio file exceeds 50 MB limit.")
    if not raw:
        raise HTTPException(status_code=400, detail="Empty audio upload.")
    suffix = Path(file.filename or "audio.wav").suffix[:10] or ".audio"
    wav_path, dur_sec = await asyncio.to_thread(_convert_to_wav16k, raw, suffix)
    try:
        slug = _resolve_requested_slug(model)
        text, elapsed_ms = await asyncio.to_thread(engine.transcribe_wav, wav_path, slug, language)
    finally:
        wav_path.unlink(missing_ok=True)

    fmt = (response_format or "json").strip().lower()
    if fmt == "text":
        return PlainTextResponse(text)
    if fmt == "verbose_json":
        return JSONResponse({"text": text, "duration": dur_sec, "model": slug, "elapsed_ms": elapsed_ms})
    return JSONResponse({"text": text})


@app.get("/api/state")
def api_state() -> dict[str, Any]:
    models = _catalog_entries()
    st = _load_state()
    active_slug = st.get("active_slug", "")
    loaded_slug = engine.loaded_slug()
    by_slug = {m["slug"]: m for m in models}
    total_disk = sum(m["disk_bytes"] for m in models) + _dir_size_bytes(VAD_DIR)
    return {
        "active_slug": active_slug,
        "active_label": by_slug[active_slug]["label"] if active_slug in by_slug else active_slug,
        "loaded_slug": loaded_slug,
        "loaded_label": by_slug[loaded_slug]["label"] if loaded_slug in by_slug else loaded_slug,
        "ram_mb": _process_ram_mb(),
        "idle_unload_sec": IDLE_UNLOAD_SEC,
        "total_disk_bytes": total_disk,
        "download": engine.download_status(),
        "models": models,
    }


@app.post("/api/models/download")
async def api_download(request: Request) -> dict[str, Any]:
    body = await request.json()
    slug = str(body.get("slug") or "").strip()
    model = str(body.get("model") or "").strip()
    quant = str(body.get("quantization") or "").strip()
    subfolder = str(body.get("subfolder") or "").strip()
    label = str(body.get("label") or "").strip()
    default_lang = str(body.get("default_lang") or "").strip()

    preset_map = {p["slug"]: p for p in DEFAULT_PRESETS}
    if slug and slug in preset_map and not model:
        spec = dict(preset_map[slug])
    else:
        if not _MODEL_ID_RE.fullmatch(model) or ".." in model or model.startswith("/"):
            raise HTTPException(status_code=400, detail="Invalid model ID.")
        if quant not in _VALID_QUANTS:
            raise HTTPException(status_code=400, detail=f"Unsupported quantization: {quant}")
        if not _VALID_SUBFOLDER_RE.fullmatch(subfolder) or ".." in subfolder:
            raise HTTPException(status_code=400, detail="Invalid subfolder.")
        if not slug:
            slug = _make_slug(model, quant, subfolder)
        if not _SLUG_RE.fullmatch(slug):
            raise HTTPException(status_code=400, detail="Invalid model slug.")
        spec = {
            "slug": slug,
            "model": model,
            "quantization": quant,
            "subfolder": subfolder,
            "default_lang": default_lang,
            "label": label or f"{model}" + (f" ({quant})" if quant else ""),
            "size_hint": "",
            "desc": "Custom ONNX model",
        }
        st = _load_state()
        customs = [c for c in st.get("custom_models", []) if isinstance(c, dict) and c.get("slug") != slug]
        if slug not in preset_map:
            customs.append(spec)
            st["custom_models"] = customs
            _save_state(st)

    engine.start_download(spec)
    return {"ok": True, "slug": spec["slug"]}


@app.post("/api/models/activate")
async def api_activate(request: Request) -> dict[str, Any]:
    body = await request.json()
    slug = str(body.get("slug") or "").strip()
    if slug not in _installed_map():
        raise HTTPException(status_code=404, detail="Model is not installed.")
    st = _load_state()
    st["active_slug"] = slug
    _save_state(st)
    # Immediately free the previous model from RAM so two models are never held in memory
    if engine.loaded_slug() and engine.loaded_slug() != slug:
        engine.unload()
    return {"ok": True, "active_slug": slug, "ram_mb": _process_ram_mb()}


@app.post("/api/models/delete")
async def api_delete(request: Request) -> dict[str, Any]:
    body = await request.json()
    slug = str(body.get("slug") or "").strip()
    if not _SLUG_RE.fullmatch(slug):
        raise HTTPException(status_code=400, detail="Invalid slug.")
    target = (MODELS_DIR / slug).resolve()
    if target.parent != MODELS_DIR.resolve():
        raise HTTPException(status_code=400, detail="Invalid path.")
    if engine.loaded_slug() == slug:
        engine.unload()
    shutil.rmtree(target, ignore_errors=True)
    st = _load_state()
    st["custom_models"] = [c for c in st.get("custom_models", []) if isinstance(c, dict) and c.get("slug") != slug]
    remaining = _installed_map()
    if st.get("active_slug") == slug:
        st["active_slug"] = next(iter(remaining), "")
    _save_state(st)
    return {"ok": True, "active_slug": st["active_slug"]}


@app.post("/api/models/unload")
def api_unload() -> dict[str, Any]:
    engine.unload()
    return {"ok": True}


@app.post("/api/transcribe")
async def api_transcribe(
    file: UploadFile = File(...),
    mode: str = Form("active"),
    slug: str = Form(""),
    language: str = Form("auto"),
) -> dict[str, Any]:
    raw = await file.read(MAX_UPLOAD_BYTES + 1)
    if len(raw) > MAX_UPLOAD_BYTES:
        raise HTTPException(status_code=413, detail="Audio file exceeds 50 MB limit.")
    if not raw:
        raise HTTPException(status_code=400, detail="Empty audio upload.")
    suffix = Path(file.filename or "audio.webm").suffix[:10] or ".webm"
    wav_path, dur_sec = await asyncio.to_thread(_convert_to_wav16k, raw, suffix)
    installed = _installed_map()
    if not installed:
        wav_path.unlink(missing_ok=True)
        raise HTTPException(status_code=503, detail="No models installed.")

    if mode == "compare":
        targets = list(installed.keys())
    elif slug and slug in installed:
        targets = [slug]
    else:
        targets = [_resolve_requested_slug("default")]

    results: list[dict[str, Any]] = []
    try:
        for t_slug in targets:
            meta = installed[t_slug]
            try:
                text, elapsed_ms = await asyncio.to_thread(engine.transcribe_wav, wav_path, t_slug, language)
                rtf = round((elapsed_ms / 1000.0) / dur_sec, 2) if dur_sec > 0 else 0.0
                results.append({
                    "slug": t_slug,
                    "label": meta.get("label", t_slug),
                    "text": text,
                    "elapsed_ms": elapsed_ms,
                    "audio_sec": dur_sec,
                    "rtf": rtf,
                    "error": "",
                })
            except Exception as exc:
                results.append({
                    "slug": t_slug,
                    "label": meta.get("label", t_slug),
                    "text": "",
                    "elapsed_ms": 0,
                    "audio_sec": dur_sec,
                    "rtf": 0,
                    "error": str(exc)[:240],
                })
    finally:
        wav_path.unlink(missing_ok=True)
    return {"audio_sec": dur_sec, "results": results}


_ADMIN_HTML = r"""<!doctype html>
<html lang="ru">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover">
<title>Голос</title>
<style>
  :root {
    color-scheme: light dark;
    --bg: #f5f5f7;
    --bar: rgba(245, 245, 247, 0.78);
    --surface: #ffffff;
    --surface-hover: #f9f9fb;
    --fill: rgba(118, 118, 128, 0.12);
    --fill-strong: rgba(118, 118, 128, 0.2);
    --sep: rgba(60, 60, 67, 0.12);
    --label: #1d1d1f;
    --label-2: #6e6e73;
    --label-3: #86868b;
    --accent: #007aff;
    --accent-soft: rgba(0, 122, 255, 0.11);
    --green: #34c759;
    --green-soft: rgba(52, 199, 89, 0.14);
    --red: #ff3b30;
    --red-soft: rgba(255, 59, 48, 0.12);
    --shadow-card: 0 1px 2px rgba(0, 0, 0, 0.04), 0 0 0 0.5px rgba(0, 0, 0, 0.05);
    --shadow-seg: 0 1px 3px rgba(0, 0, 0, 0.12), 0 0.5px 1px rgba(0, 0, 0, 0.08);
    --shadow-toast: 0 10px 30px rgba(0, 0, 0, 0.12), 0 0 0 0.5px rgba(0, 0, 0, 0.06);
    --seg-active: #ffffff;
    --radius-lg: 16px;
    --radius-md: 11px;
  }
  @media (prefers-color-scheme: dark) {
    :root:not([data-theme="light"]) {
      --bg: #000000;
      --bar: rgba(14, 14, 16, 0.78);
      --surface: #1c1c1e;
      --surface-hover: #252528;
      --fill: rgba(118, 118, 128, 0.24);
      --fill-strong: rgba(118, 118, 128, 0.34);
      --sep: rgba(84, 84, 88, 0.42);
      --label: #f5f5f7;
      --label-2: #98989d;
      --label-3: #636366;
      --accent: #0a84ff;
      --accent-soft: rgba(10, 132, 255, 0.18);
      --green: #30d158;
      --green-soft: rgba(48, 209, 88, 0.18);
      --red: #ff453a;
      --red-soft: rgba(255, 69, 58, 0.18);
      --shadow-card: 0 1px 2px rgba(0, 0, 0, 0.4), 0 0 0 0.5px rgba(255, 255, 255, 0.07);
      --shadow-seg: 0 2px 6px rgba(0, 0, 0, 0.45);
      --shadow-toast: 0 12px 32px rgba(0, 0, 0, 0.55), 0 0 0 0.5px rgba(255, 255, 255, 0.1);
      --seg-active: #3a3a3c;
    }
  }
  :root[data-theme="dark"] {
    color-scheme: dark;
    --bg: #000000;
    --bar: rgba(14, 14, 16, 0.78);
    --surface: #1c1c1e;
    --surface-hover: #252528;
    --fill: rgba(118, 118, 128, 0.24);
    --fill-strong: rgba(118, 118, 128, 0.34);
    --sep: rgba(84, 84, 88, 0.42);
    --label: #f5f5f7;
    --label-2: #98989d;
    --label-3: #636366;
    --accent: #0a84ff;
    --accent-soft: rgba(10, 132, 255, 0.18);
    --green: #30d158;
    --green-soft: rgba(48, 209, 88, 0.18);
    --red: #ff453a;
    --red-soft: rgba(255, 69, 58, 0.18);
    --shadow-card: 0 1px 2px rgba(0, 0, 0, 0.4), 0 0 0 0.5px rgba(255, 255, 255, 0.07);
    --shadow-seg: 0 2px 6px rgba(0, 0, 0, 0.45);
    --shadow-toast: 0 12px 32px rgba(0, 0, 0, 0.55), 0 0 0 0.5px rgba(255, 255, 255, 0.1);
    --seg-active: #3a3a3c;
  }
  :root[data-theme="light"] {
    color-scheme: light;
  }

  * { box-sizing: border-box; -webkit-tap-highlight-color: transparent; }
  ::selection { background: var(--accent-soft); color: var(--label); }

  body {
    margin: 0;
    background: var(--bg);
    color: var(--label);
    font-family: -apple-system, BlinkMacSystemFont, "SF Pro Text", "SF Pro Display", "Helvetica Neue", sans-serif;
    font-size: 15px;
    line-height: 1.45;
    -webkit-font-smoothing: antialiased;
    -moz-osx-font-smoothing: grayscale;
  }

  .topbar {
    position: sticky;
    top: 0;
    z-index: 20;
    background: var(--bar);
    backdrop-filter: saturate(180%) blur(20px);
    -webkit-backdrop-filter: saturate(180%) blur(20px);
    border-bottom: 0.5px solid var(--sep);
  }
  .topbar-inner {
    max-width: 680px;
    margin: 0 auto;
    padding: 12px 20px;
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 12px;
  }
  .brand { display: flex; align-items: center; gap: 10px; min-width: 0; }
  .brand-mark {
    width: 30px;
    height: 30px;
    border-radius: 8px;
    background: var(--accent);
    color: #ffffff;
    display: grid;
    place-items: center;
    flex-shrink: 0;
  }
  .brand-title {
    font-size: 17px;
    font-weight: 600;
    letter-spacing: -0.02em;
    margin: 0;
    white-space: nowrap;
  }
  .status-bar { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; justify-content: flex-end; }
  .chip {
    display: inline-flex;
    align-items: center;
    gap: 6px;
    height: 30px;
    padding: 0 11px;
    border-radius: 999px;
    border: none;
    background: var(--fill);
    color: var(--label-2);
    font: inherit;
    font-size: 12.5px;
    font-weight: 500;
    font-variant-numeric: tabular-nums;
    white-space: nowrap;
  }
  .chip-btn { cursor: pointer; transition: background .18s ease, color .18s ease; }
  .chip-btn:hover:not(:disabled) { background: var(--fill-strong); color: var(--label); }
  .chip-btn:disabled { cursor: default; opacity: .75; }
  .chip-icon {
    width: 30px;
    height: 30px;
    padding: 0;
    display: grid;
    place-items: center;
  }
  .dot {
    width: 7px;
    height: 7px;
    border-radius: 50%;
    background: var(--label-3);
    transition: background .2s ease;
  }
  .dot.on { background: var(--green); }

  .toast-wrap {
    position: fixed;
    top: 66px;
    left: 50%;
    transform: translateX(-50%) translateY(-10px);
    z-index: 40;
    pointer-events: none;
    opacity: 0;
    transition: opacity .22s ease, transform .22s cubic-bezier(.22, 1, .36, 1);
  }
  .toast-wrap.show { opacity: 1; transform: translateX(-50%) translateY(0); }
  .toast {
    display: inline-flex;
    align-items: center;
    gap: 8px;
    max-width: min(520px, calc(100vw - 32px));
    padding: 9px 15px;
    border-radius: 999px;
    background: var(--surface);
    color: var(--label);
    box-shadow: var(--shadow-toast);
    font-size: 13px;
    font-weight: 500;
  }
  .toast.err { color: var(--red); }

  .main {
    max-width: 680px;
    margin: 0 auto;
    padding: 24px 20px 72px;
    display: flex;
    flex-direction: column;
    gap: 28px;
  }

  .section-head {
    display: flex;
    align-items: center;
    justify-content: space-between;
    padding: 0 14px 8px;
  }
  .section-title {
    margin: 0;
    font-size: 12px;
    font-weight: 600;
    letter-spacing: 0.04em;
    text-transform: uppercase;
    color: var(--label-2);
  }
  .section-meta {
    font-size: 12px;
    color: var(--label-3);
    font-variant-numeric: tabular-nums;
  }

  .group {
    background: var(--surface);
    border-radius: var(--radius-lg);
    box-shadow: var(--shadow-card);
    overflow: hidden;
  }

  .test-bar {
    padding: 16px;
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 12px;
    flex-wrap: wrap;
  }
  .test-primary { display: flex; align-items: center; gap: 10px; }
  .test-options { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; }

  button, select, input {
    font: inherit;
    color: inherit;
  }
  button:focus-visible, select:focus-visible, input:focus-visible {
    outline: 2px solid var(--accent);
    outline-offset: 2px;
  }

  .btn-rec {
    display: inline-flex;
    align-items: center;
    gap: 8px;
    height: 38px;
    padding: 0 16px;
    border-radius: 999px;
    border: none;
    background: var(--red);
    color: #ffffff;
    font-size: 14px;
    font-weight: 600;
    letter-spacing: -0.01em;
    cursor: pointer;
    transition: transform .15s ease, opacity .15s ease, box-shadow .2s ease;
    font-variant-numeric: tabular-nums;
  }
  .btn-rec:hover:not(:disabled) { opacity: .92; }
  .btn-rec:active:not(:disabled) { transform: scale(0.97); }
  .btn-rec.recording {
    box-shadow: 0 0 0 5px var(--red-soft);
    animation: rec-pulse 1.5s ease-in-out infinite;
  }
  @keyframes rec-pulse {
    0%, 100% { box-shadow: 0 0 0 3px var(--red-soft); }
    50% { box-shadow: 0 0 0 8px var(--red-soft); }
  }

  .btn-soft {
    display: inline-flex;
    align-items: center;
    gap: 6px;
    height: 38px;
    padding: 0 14px;
    border-radius: 999px;
    border: none;
    background: var(--fill);
    color: var(--label);
    font-size: 14px;
    font-weight: 500;
    cursor: pointer;
    transition: background .15s ease;
  }
  .btn-soft:hover:not(:disabled) { background: var(--fill-strong); }
  .btn-soft:disabled { opacity: .45; cursor: not-allowed; }

  .segmented {
    display: inline-flex;
    padding: 2.5px;
    border-radius: 9px;
    background: var(--fill);
  }
  .seg-btn {
    height: 28px;
    padding: 0 11px;
    border: none;
    border-radius: 7px;
    background: transparent;
    color: var(--label-2);
    font-size: 13px;
    font-weight: 500;
    cursor: pointer;
    transition: background .16s ease, color .16s ease, box-shadow .16s ease;
  }
  .seg-btn.active {
    background: var(--seg-active);
    color: var(--label);
    box-shadow: var(--shadow-seg);
  }
  .seg-btn:disabled { opacity: .4; cursor: not-allowed; }

  .lang-select {
    height: 33px;
    padding: 0 26px 0 11px;
    border: none;
    border-radius: 9px;
    background: var(--fill);
    color: var(--label);
    font-size: 13px;
    font-weight: 500;
    cursor: pointer;
    appearance: none;
    -webkit-appearance: none;
    background-image: linear-gradient(45deg, transparent 50%, var(--label-2) 50%),
                      linear-gradient(135deg, var(--label-2) 50%, transparent 50%);
    background-position: calc(100% - 13px) 14px, calc(100% - 8px) 14px;
    background-size: 5px 5px, 5px 5px;
    background-repeat: no-repeat;
  }

  .results {
    border-top: 0.5px solid var(--sep);
  }
  .results.empty { display: none; }
  .res-row {
    padding: 14px 16px;
    border-top: 0.5px solid var(--sep);
  }
  .res-row:first-child { border-top: none; }
  .res-head {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 10px;
    margin-bottom: 6px;
  }
  .res-model {
    font-size: 13px;
    font-weight: 600;
    color: var(--label-2);
    display: inline-flex;
    align-items: center;
    gap: 8px;
  }
  .res-meta {
    display: inline-flex;
    align-items: center;
    gap: 8px;
    font-size: 12px;
    color: var(--label-3);
    font-variant-numeric: tabular-nums;
  }
  .res-fast {
    color: var(--green);
    background: var(--green-soft);
    padding: 1px 7px;
    border-radius: 999px;
    font-weight: 600;
  }
  .res-text {
    font-size: 15px;
    line-height: 1.5;
    color: var(--label);
    white-space: pre-wrap;
    word-break: break-word;
  }
  .res-text.muted { color: var(--label-2); }
  .res-text.err { color: var(--red); }

  .row-item {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 12px;
    min-height: 58px;
    padding: 11px 16px;
    border-top: 0.5px solid var(--sep);
    transition: background .14s ease;
  }
  .row-item:first-child { border-top: none; }
  .row-select {
    flex: 1;
    min-width: 0;
    display: flex;
    align-items: center;
    gap: 13px;
    padding: 0;
    border: none;
    background: transparent;
    text-align: left;
    cursor: pointer;
  }
  .row-select:disabled { cursor: default; }
  .row-item.selectable:hover { background: var(--surface-hover); }

  .radio {
    width: 22px;
    height: 22px;
    border-radius: 50%;
    border: 1.5px solid var(--sep);
    display: grid;
    place-items: center;
    flex-shrink: 0;
    color: #ffffff;
    transition: background .16s ease, border-color .16s ease;
  }
  .radio.on {
    background: var(--accent);
    border-color: var(--accent);
  }
  .row-info { min-width: 0; flex: 1; }
  .row-title {
    font-size: 15px;
    font-weight: 500;
    color: var(--label);
    letter-spacing: -0.01em;
    display: flex;
    align-items: center;
    gap: 8px;
  }
  .row-sub {
    font-size: 12.5px;
    color: var(--label-2);
    margin-top: 1px;
    font-variant-numeric: tabular-nums;
    white-space: nowrap;
    overflow: hidden;
    text-overflow: ellipsis;
  }

  .tag-active {
    font-size: 11.5px;
    font-weight: 600;
    color: var(--green);
    background: var(--green-soft);
    padding: 2px 8px;
    border-radius: 999px;
  }

  .row-actions {
    display: flex;
    align-items: center;
    gap: 6px;
    flex-shrink: 0;
  }
  .btn-pill {
    height: 30px;
    padding: 0 13px;
    border: none;
    border-radius: 999px;
    background: var(--accent-soft);
    color: var(--accent);
    font-size: 13px;
    font-weight: 600;
    cursor: pointer;
    transition: background .15s ease, opacity .15s ease;
  }
  .btn-pill:hover:not(:disabled) { background: var(--accent); color: #ffffff; }
  .btn-pill:disabled { opacity: .45; cursor: not-allowed; }
  .btn-pill.solid { background: var(--accent); color: #ffffff; }
  .btn-pill.solid:hover:not(:disabled) { opacity: .9; }
  .btn-pill.danger { background: var(--red-soft); color: var(--red); }
  .btn-pill.danger:hover:not(:disabled) { background: var(--red); color: #ffffff; }

  .icon-btn {
    width: 30px;
    height: 30px;
    border: none;
    border-radius: 50%;
    background: transparent;
    color: var(--label-3);
    display: grid;
    place-items: center;
    cursor: pointer;
    transition: background .15s ease, color .15s ease;
  }
  .icon-btn:hover:not(:disabled) { background: var(--fill); color: var(--label); }
  .icon-btn.del:hover:not(:disabled) { background: var(--red-soft); color: var(--red); }
  .icon-btn:disabled { opacity: .35; cursor: not-allowed; }

  .custom-toggle {
    width: 100%;
    min-height: 48px;
    padding: 10px 16px;
    border: none;
    border-top: 0.5px solid var(--sep);
    background: transparent;
    color: var(--accent);
    font-size: 14px;
    font-weight: 500;
    display: flex;
    align-items: center;
    gap: 8px;
    cursor: pointer;
    text-align: left;
  }
  .custom-toggle:hover { background: var(--surface-hover); }
  .custom-form {
    padding: 0 16px 16px;
    display: grid;
    grid-template-columns: 1fr 112px 120px auto;
    gap: 8px;
  }
  .custom-form.hidden { display: none; }
  .custom-form .btn-pill { height: 36px; padding: 0 16px; }
  .field {
    height: 36px;
    padding: 0 12px;
    border-radius: var(--radius-md);
    border: 0.5px solid var(--sep);
    background: var(--bg);
    color: var(--label);
    font-size: 13.5px;
    min-width: 0;
  }
  .field::placeholder { color: var(--label-3); }

  .kv-row {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 12px;
    min-height: 46px;
    padding: 10px 16px;
    border-top: 0.5px solid var(--sep);
  }
  .kv-row:first-child { border-top: none; }
  .kv-key { font-size: 14px; color: var(--label-2); flex-shrink: 0; }
  .kv-val {
    display: flex;
    align-items: center;
    gap: 6px;
    min-width: 0;
    font-size: 13.5px;
    font-family: ui-monospace, "SF Mono", Menlo, monospace;
    color: var(--label);
  }
  .kv-code {
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
  }

  .empty-row {
    padding: 20px 16px;
    font-size: 14px;
    color: var(--label-2);
  }
  .spin {
    width: 14px;
    height: 14px;
    border: 2px solid var(--fill-strong);
    border-top-color: var(--accent);
    border-radius: 50%;
    animation: spin .75s linear infinite;
    flex-shrink: 0;
  }
  @keyframes spin { to { transform: rotate(360deg); } }
  .hidden { display: none; }

  @media (max-width: 600px) {
    .topbar-inner { padding: 10px 14px; }
    .main { padding: 18px 14px 56px; gap: 22px; }
    .custom-form { grid-template-columns: 1fr; }
    .test-bar { padding: 14px; }
    .chip-disk { display: none; }
  }
</style>
</head>
<body>

<header class="topbar">
  <div class="topbar-inner">
    <div class="brand">
      <div class="brand-mark" aria-hidden="true">
        <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">
          <path d="M12 2a3 3 0 0 0-3 3v7a3 3 0 0 0 6 0V5a3 3 0 0 0-3-3Z"/>
          <path d="M19 10v2a7 7 0 0 1-14 0v-2"/>
          <line x1="12" y1="19" x2="12" y2="22"/>
        </svg>
      </div>
      <h1 class="brand-title">Голос</h1>
    </div>
    <div class="status-bar">
      <button id="ramBtn" class="chip chip-btn" type="button" title="Освободить память">
        <span class="dot" id="ramDot"></span>
        <span id="ramLabel">RAM · …</span>
      </button>
      <span class="chip chip-disk" id="diskLabel">0 МБ</span>
      <button id="themeBtn" class="chip chip-btn chip-icon" type="button" aria-label="Сменить тему"></button>
    </div>
  </div>
</header>

<div id="toastWrap" class="toast-wrap" role="status" aria-live="polite">
  <div id="toast" class="toast"></div>
</div>

<main class="main">
  <section>
    <div class="section-head">
      <h2 class="section-title">Проверка</h2>
      <span class="section-meta" id="activeSummary"></span>
    </div>
    <div class="group">
      <div class="test-bar">
        <div class="test-primary">
          <button id="recBtn" class="btn-rec" type="button">
            <svg id="recIcon" width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.1" stroke-linecap="round" stroke-linejoin="round">
              <path d="M12 2a3 3 0 0 0-3 3v7a3 3 0 0 0 6 0V5a3 3 0 0 0-3-3Z"/>
              <path d="M19 10v2a7 7 0 0 1-14 0v-2"/>
            </svg>
            <span id="recText">Записать</span>
          </button>
          <input id="fileInput" type="file" accept="audio/*,video/*" class="hidden">
          <button id="uploadBtn" class="btn-soft" type="button">
            <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round">
              <path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4"/>
              <polyline points="17 8 12 3 7 8"/>
              <line x1="12" y1="3" x2="12" y2="15"/>
            </svg>
            <span>Файл</span>
          </button>
        </div>
        <div class="test-options">
          <div class="segmented" role="group" aria-label="Режим проверки">
            <button id="modeActive" class="seg-btn active" type="button" aria-pressed="true">Активная</button>
            <button id="modeCompare" class="seg-btn" type="button" aria-pressed="false">Сравнить</button>
          </div>
          <select id="langSelect" class="lang-select" aria-label="Язык">
            <option value="auto">Авто</option>
            <option value="ru">RU</option>
            <option value="en">EN</option>
            <option value="uk">UK</option>
          </select>
        </div>
      </div>
      <div id="results" class="results empty"></div>
    </div>
  </section>

  <section>
    <div class="section-head">
      <h2 class="section-title">Установлены</h2>
      <span class="section-meta" id="installedCount"></span>
    </div>
    <div id="installedList" class="group">
      <div class="empty-row">Загрузка…</div>
    </div>
  </section>

  <section>
    <div class="section-head">
      <h2 class="section-title">Каталог</h2>
    </div>
    <div class="group">
      <div id="catalogList"></div>
      <button id="customToggle" class="custom-toggle" type="button" aria-expanded="false">
        <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round">
          <line x1="12" y1="5" x2="12" y2="19"/>
          <line x1="5" y1="12" x2="19" y2="12"/>
        </svg>
        <span>Другая модель с HuggingFace</span>
      </button>
      <div id="customForm" class="custom-form hidden">
        <input id="cModel" class="field" type="text" placeholder="owner/model-onnx">
        <select id="cQuant" class="field" aria-label="Квантизация">
          <option value="int8">int8</option>
          <option value="fp16">fp16</option>
          <option value="">fp32</option>
          <option value="int4">int4</option>
        </select>
        <input id="cSub" class="field" type="text" placeholder="Подпапка">
        <button id="cAddBtn" class="btn-pill solid" type="button">Скачать</button>
      </div>
    </div>
  </section>

  <section>
    <div class="section-head">
      <h2 class="section-title">API</h2>
    </div>
    <div class="group">
      <div class="kv-row">
        <span class="kv-key">Адрес</span>
        <div class="kv-val">
          <span id="apiUrl" class="kv-code"></span>
          <button id="copyUrlBtn" class="icon-btn" type="button" aria-label="Скопировать адрес" title="Скопировать"></button>
        </div>
      </div>
      <div class="kv-row">
        <span class="kv-key">Модель</span>
        <div class="kv-val"><span>default</span></div>
      </div>
    </div>
  </section>
</main>

<script>
const $ = (id) => document.getElementById(id);
let state = null;
let testMode = 'active';
let mediaRec = null;
let recChunks = [];
let recTimer = null;
let recStart = 0;
let pollTimer = null;
let toastTimer = null;
let confirmDelSlug = '';

const SVG = {
  check: '<svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="3" stroke-linecap="round" stroke-linejoin="round"><polyline points="20 6 9 17 4 12"/></svg>',
  trash: '<svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><polyline points="3 6 5 6 21 6"/><path d="M19 6l-1 14a2 2 0 0 1-2 2H8a2 2 0 0 1-2-2L5 6"/><path d="M10 11v6"/><path d="M14 11v6"/><path d="M9 6V4a1 1 0 0 1 1-1h4a1 1 0 0 1 1 1v2"/></svg>',
  copy: '<svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><rect x="9" y="9" width="13" height="13" rx="2"/><path d="M5 15H4a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h9a2 2 0 0 1 2 2v1"/></svg>',
  sun: '<svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round"><circle cx="12" cy="12" r="4"/><path d="M12 2v2M12 20v2M4.93 4.93l1.41 1.41M17.66 17.66l1.41 1.41M2 12h2M20 12h2M6.34 17.66l-1.41 1.41M19.07 4.93l-1.41 1.41"/></svg>',
  moon: '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round"><path d="M21 12.79A9 9 0 1 1 11.21 3 7 7 0 0 0 21 12.79z"/></svg>',
  mic: '<path d="M12 2a3 3 0 0 0-3 3v7a3 3 0 0 0 6 0V5a3 3 0 0 0-3-3Z"/><path d="M19 10v2a7 7 0 0 1-14 0v-2"/>',
  stop: '<rect x="6" y="6" width="12" height="12" rx="2.5" fill="currentColor" stroke="none"/>',
};

function fmtBytes(b) {
  if (!b) return '0 МБ';
  if (b >= 1e9) return (b / 1e9).toFixed(2) + ' ГБ';
  return Math.max(1, Math.round(b / 1e6)) + ' МБ';
}

function fmtClock(sec) {
  const m = Math.floor(sec / 60);
  const s = sec % 60;
  return m + ':' + String(s).padStart(2, '0');
}

function applyTheme(pref) {
  const root = document.documentElement;
  if (pref === 'light' || pref === 'dark') root.setAttribute('data-theme', pref);
  else root.removeAttribute('data-theme');
  const isDark = pref === 'dark' || (!pref && window.matchMedia('(prefers-color-scheme: dark)').matches);
  $('themeBtn').innerHTML = isDark ? SVG.sun : SVG.moon;
}

$('themeBtn').onclick = () => {
  const cur = document.documentElement.getAttribute('data-theme');
  const isDark = cur === 'dark' || (!cur && window.matchMedia('(prefers-color-scheme: dark)').matches);
  const next = isDark ? 'light' : 'dark';
  try { localStorage.setItem('voice-theme', next); } catch {}
  applyTheme(next);
};

try { applyTheme(localStorage.getItem('voice-theme') || ''); } catch { applyTheme(''); }
$('copyUrlBtn').innerHTML = SVG.copy;

function toast(msg, kind = 'info', sticky = false) {
  clearTimeout(toastTimer);
  const wrap = $('toastWrap');
  const box = $('toast');
  box.className = 'toast' + (kind === 'err' ? ' err' : '');
  box.innerHTML = '';
  if (kind === 'load') {
    const sp = document.createElement('span');
    sp.className = 'spin';
    box.appendChild(sp);
  }
  const span = document.createElement('span');
  span.textContent = msg;
  box.appendChild(span);
  wrap.classList.add('show');
  if (!sticky) {
    toastTimer = setTimeout(() => wrap.classList.remove('show'), 3200);
  }
}

function hideToast() {
  clearTimeout(toastTimer);
  $('toastWrap').classList.remove('show');
}

async function copyText(str) {
  try {
    await navigator.clipboard.writeText(str);
    toast('Скопировано');
  } catch {
    toast('Не удалось скопировать', 'err');
  }
}

async function apiJson(url, opts = {}) {
  const r = await fetch(url, opts);
  const txt = await r.text();
  let data = {};
  try { data = JSON.parse(txt); } catch { data = { detail: txt }; }
  if (!r.ok) throw new Error(data.detail || ('HTTP ' + r.status));
  return data;
}

function setMode(m) {
  testMode = m;
  $('modeActive').classList.toggle('active', m === 'active');
  $('modeActive').setAttribute('aria-pressed', String(m === 'active'));
  $('modeCompare').classList.toggle('active', m === 'compare');
  $('modeCompare').setAttribute('aria-pressed', String(m === 'compare'));
}

$('modeActive').onclick = () => setMode('active');
$('modeCompare').onclick = () => setMode('compare');

function render() {
  if (!state) return;
  const apiUrl = window.location.origin + '/v1';
  $('apiUrl').textContent = apiUrl;
  $('copyUrlBtn').onclick = () => copyText(apiUrl);
  $('diskLabel').textContent = fmtBytes(state.total_disk_bytes);

  const loaded = Boolean(state.loaded_slug);
  $('ramDot').className = 'dot' + (loaded ? ' on' : '');
  const ramText = state.ram_mb ? (state.ram_mb + ' МБ') : (loaded ? 'в памяти' : 'свободна');
  $('ramLabel').textContent = loaded ? ('RAM · ' + ramText) : ('RAM · ' + ramText);
  $('ramBtn').disabled = !loaded;
  $('ramBtn').title = loaded ? ('Освободить память (' + (state.loaded_label || state.loaded_slug) + ')') : 'Модель не в памяти';

  const installed = state.models.filter((m) => m.installed);
  const catalog = state.models.filter((m) => !m.installed);

  $('activeSummary').textContent = state.active_label || '';
  $('installedCount').textContent = installed.length ? (installed.length + ' шт.') : '';
  $('modeCompare').disabled = installed.length < 2;
  if (installed.length < 2 && testMode === 'compare') setMode('active');

  const dl = state.download || {};
  const busy = dl.status === 'downloading';
  if (busy) {
    toast('Загрузка: ' + (dl.label || dl.slug) + '…', 'load', true);
    if (!pollTimer) pollTimer = setInterval(refreshState, 1600);
  } else {
    if (pollTimer) {
      clearInterval(pollTimer);
      pollTimer = null;
      if (dl.status === 'error' && dl.error) toast('Ошибка загрузки: ' + dl.error, 'err');
      else if (dl.status === 'done') toast('Готово: ' + (dl.label || dl.slug));
      else hideToast();
    }
  }

  const instBox = $('installedList');
  instBox.innerHTML = '';
  if (!installed.length) {
    const empty = document.createElement('div');
    empty.className = 'empty-row';
    empty.textContent = 'Нет установленных моделей';
    instBox.appendChild(empty);
  } else {
    for (const m of installed) {
      const row = document.createElement('div');
      row.className = 'row-item' + (m.active ? '' : ' selectable');

      const selBtn = document.createElement('button');
      selBtn.type = 'button';
      selBtn.className = 'row-select';
      selBtn.disabled = m.active;
      selBtn.onclick = () => activateModel(m.slug, m.label);

      const radio = document.createElement('span');
      radio.className = 'radio' + (m.active ? ' on' : '');
      if (m.active) radio.innerHTML = SVG.check;

      const info = document.createElement('div');
      info.className = 'row-info';
      const title = document.createElement('div');
      title.className = 'row-title';
      title.textContent = m.label;
      if (m.active) {
        const tag = document.createElement('span');
        tag.className = 'tag-active';
        tag.textContent = 'Активна';
        title.appendChild(tag);
      }
      const sub = document.createElement('div');
      sub.className = 'row-sub';
      sub.textContent = [m.desc, fmtBytes(m.disk_bytes)].filter(Boolean).join(' · ');
      info.appendChild(title);
      info.appendChild(sub);

      selBtn.appendChild(radio);
      selBtn.appendChild(info);

      const acts = document.createElement('div');
      acts.className = 'row-actions';
      if (confirmDelSlug === m.slug) {
        const yes = document.createElement('button');
        yes.type = 'button';
        yes.className = 'btn-pill danger';
        yes.textContent = 'Удалить';
        yes.disabled = busy;
        yes.onclick = () => deleteModel(m.slug, m.label);
        const no = document.createElement('button');
        no.type = 'button';
        no.className = 'btn-pill';
        no.textContent = 'Отмена';
        no.onclick = () => { confirmDelSlug = ''; render(); };
        acts.appendChild(yes);
        acts.appendChild(no);
      } else {
        const del = document.createElement('button');
        del.type = 'button';
        del.className = 'icon-btn del';
        del.disabled = busy;
        del.title = 'Удалить';
        del.setAttribute('aria-label', 'Удалить ' + m.label);
        del.innerHTML = SVG.trash;
        del.onclick = () => { confirmDelSlug = m.slug; render(); };
        acts.appendChild(del);
      }

      row.appendChild(selBtn);
      row.appendChild(acts);
      instBox.appendChild(row);
    }
  }

  const catBox = $('catalogList');
  catBox.innerHTML = '';
  for (const m of catalog) {
    const row = document.createElement('div');
    row.className = 'row-item';

    const info = document.createElement('div');
    info.className = 'row-info';
    const title = document.createElement('div');
    title.className = 'row-title';
    title.textContent = m.label;
    const sub = document.createElement('div');
    sub.className = 'row-sub';
    sub.textContent = [m.desc, m.size_hint].filter(Boolean).join(' · ');
    info.appendChild(title);
    info.appendChild(sub);

    const acts = document.createElement('div');
    acts.className = 'row-actions';
    const btn = document.createElement('button');
    btn.type = 'button';
    btn.className = 'btn-pill';
    const isThisDl = busy && dl.slug === m.slug;
    btn.textContent = isThisDl ? 'Загрузка…' : 'Скачать';
    btn.disabled = busy;
    btn.onclick = () => startDownload({ slug: m.slug });
    acts.appendChild(btn);

    row.appendChild(info);
    row.appendChild(acts);
    catBox.appendChild(row);
  }
}

async function refreshState() {
  try {
    state = await apiJson('api/state');
    render();
  } catch (e) {
    toast('Нет связи с сервером: ' + e.message, 'err');
  }
}

async function startDownload(payload) {
  try {
    await apiJson('api/models/download', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
    });
    await refreshState();
  } catch (e) {
    toast(e.message, 'err');
  }
}

async function activateModel(slug, label) {
  confirmDelSlug = '';
  try {
    await apiJson('api/models/activate', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ slug }),
    });
    toast('Активна: ' + label);
    await refreshState();
  } catch (e) {
    toast(e.message, 'err');
  }
}

async function deleteModel(slug, label) {
  confirmDelSlug = '';
  try {
    await apiJson('api/models/delete', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ slug }),
    });
    toast('Удалена: ' + label);
    await refreshState();
  } catch (e) {
    toast(e.message, 'err');
  }
}

async function sendAudio(blob, filename) {
  const resBox = $('results');
  resBox.classList.remove('empty');
  resBox.innerHTML = '';
  const pending = document.createElement('div');
  pending.className = 'res-row';
  const pTxt = document.createElement('div');
  pTxt.className = 'res-text muted';
  pTxt.textContent = 'Распознаём…';
  pending.appendChild(pTxt);
  resBox.appendChild(pending);

  const fd = new FormData();
  fd.append('file', blob, filename);
  fd.append('language', $('langSelect').value);
  fd.append('mode', testMode);

  try {
    const data = await apiJson('api/transcribe', { method: 'POST', body: fd });
    const items = data.results || [];
    const validTimes = items.filter((i) => !i.error && i.elapsed_ms > 0).map((i) => i.elapsed_ms);
    const fastest = items.length > 1 && validTimes.length ? Math.min(...validTimes) : -1;

    resBox.innerHTML = '';
    for (const item of items) {
      const row = document.createElement('div');
      row.className = 'res-row';

      const head = document.createElement('div');
      head.className = 'res-head';

      const left = document.createElement('span');
      left.className = 'res-model';
      left.textContent = item.label;
      if (fastest > 0 && !item.error && item.elapsed_ms === fastest) {
        const badge = document.createElement('span');
        badge.className = 'res-fast';
        badge.textContent = 'Быстрее';
        left.appendChild(badge);
      }

      const right = document.createElement('div');
      right.className = 'res-meta';
      const timing = document.createElement('span');
      timing.textContent = item.error ? 'Ошибка' : (Math.round(item.elapsed_ms) + ' мс');
      right.appendChild(timing);
      if (item.text) {
        const cp = document.createElement('button');
        cp.type = 'button';
        cp.className = 'icon-btn';
        cp.title = 'Скопировать';
        cp.setAttribute('aria-label', 'Скопировать текст');
        cp.innerHTML = SVG.copy;
        cp.onclick = () => copyText(item.text);
        right.appendChild(cp);
      }

      head.appendChild(left);
      head.appendChild(right);

      const body = document.createElement('div');
      body.className = 'res-text' + (item.error ? ' err' : (!item.text ? ' muted' : ''));
      body.textContent = item.error || item.text || 'Речь не обнаружена';

      row.appendChild(head);
      row.appendChild(body);
      resBox.appendChild(row);
    }
    await refreshState();
  } catch (e) {
    resBox.innerHTML = '';
    resBox.classList.add('empty');
    toast(e.message, 'err');
  }
}

$('uploadBtn').onclick = () => $('fileInput').click();
$('fileInput').onchange = (ev) => {
  const f = ev.target.files && ev.target.files[0];
  if (f) sendAudio(f, f.name);
  ev.target.value = '';
};

function stopRecUi() {
  clearInterval(recTimer);
  recTimer = null;
  $('recBtn').classList.remove('recording');
  $('recIcon').innerHTML = SVG.mic;
  $('recText').textContent = 'Записать';
}

$('recBtn').onclick = async () => {
  if (mediaRec && mediaRec.state === 'recording') {
    mediaRec.stop();
    stopRecUi();
    return;
  }
  try {
    const stream = await navigator.mediaDevices.getUserMedia({ audio: true });
    recChunks = [];
    mediaRec = new MediaRecorder(stream);
    mediaRec.ondataavailable = (e) => { if (e.data.size > 0) recChunks.push(e.data); };
    mediaRec.onstop = () => {
      stream.getTracks().forEach((tr) => tr.stop());
      const blob = new Blob(recChunks, { type: mediaRec.mimeType || 'audio/webm' });
      sendAudio(blob, 'mic.webm');
    };
    mediaRec.start();
    recStart = Date.now();
    $('recBtn').classList.add('recording');
    $('recIcon').innerHTML = SVG.stop;
    $('recText').textContent = '0:00';
    recTimer = setInterval(() => {
      $('recText').textContent = fmtClock(Math.floor((Date.now() - recStart) / 1000));
    }, 500);
  } catch (e) {
    toast('Нет доступа к микрофону', 'err');
  }
};

$('ramBtn').onclick = async () => {
  try {
    await apiJson('api/models/unload', { method: 'POST' });
    toast('Память освобождена');
    await refreshState();
  } catch (e) {
    toast(e.message, 'err');
  }
};

$('customToggle').onclick = () => {
  const form = $('customForm');
  const open = form.classList.toggle('hidden');
  $('customToggle').setAttribute('aria-expanded', String(!open));
  if (!open) $('cModel').focus();
};

$('cAddBtn').onclick = () => {
  const model = $('cModel').value.trim();
  if (!model) { $('cModel').focus(); return; }
  startDownload({ model, quantization: $('cQuant').value, subfolder: $('cSub').value.trim() });
  $('cModel').value = '';
  $('cSub').value = '';
};

refreshState();
</script>
</body>
</html>
"""


@app.get("/", response_class=HTMLResponse)
def index() -> HTMLResponse:
    return HTMLResponse(_ADMIN_HTML)


def main() -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    MODELS_DIR.mkdir(parents=True, exist_ok=True)
    host = os.environ.get("VOICE_HOST", "127.0.0.1")
    port = int(os.environ.get("VOICE_PORT", "8765"))
    uvicorn.run(app, host=host, port=port, log_level="warning")


if __name__ == "__main__":
    main()
