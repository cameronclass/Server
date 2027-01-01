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
        "label": "GigaAM v4 E2E (RU + EN)",
        "size_hint": "~250 MB",
        "desc": "Best Russian + English with punctuation (default)",
    },
    {
        "slug": "gigaam-v3-e2e-rnnt-int8",
        "model": "gigaam-v3-e2e-rnnt",
        "quantization": "int8",
        "subfolder": "",
        "default_lang": "",
        "label": "GigaAM v3 E2E (RU)",
        "size_hint": "~250 MB",
        "desc": "Top pure Russian accuracy with punctuation",
    },
    {
        "slug": "tinyasr-en-ru-uk-int8",
        "model": "istupakov/tinyasr-onnx",
        "quantization": "int8",
        "subfolder": "en-ru-uk",
        "default_lang": "ru",
        "label": "Telegram TinyASR (RU / EN / UK)",
        "size_hint": "~65 MB",
        "desc": "Ultra-fast and tiny footprint for any CPU",
    },
    {
        "slug": "gigaam-multilingual-v2-e2e-int8",
        "model": "gigaam-multilingual-v2-e2e-rnnt",
        "quantization": "int8",
        "subfolder": "",
        "default_lang": "",
        "label": "GigaAM Multilingual v2 (21 langs)",
        "size_hint": "~280 MB",
        "desc": "Multilingual GigaAM with punctuation",
    },
    {
        "slug": "parakeet-tdt-06b-v3-int8",
        "model": "nemo-parakeet-tdt-0.6b-v3",
        "quantization": "int8",
        "subfolder": "",
        "default_lang": "",
        "label": "NVIDIA Parakeet TDT v3 (25 langs)",
        "size_hint": "~620 MB",
        "desc": "High-accuracy European & Russian recognition",
    },
    {
        "slug": "whisper-podlodka-turbo-int8",
        "model": "onnx-community/whisper-podlodka-turbo-ONNX",
        "quantization": "int8",
        "subfolder": "",
        "default_lang": "",
        "label": "Whisper Podlodka Turbo (RU / EN)",
        "size_hint": "~850 MB",
        "desc": "Whisper Turbo fine-tuned on Russian & English",
    },
    {
        "slug": "t-one-ru",
        "model": "t-tech/t-one",
        "quantization": "",
        "subfolder": "",
        "default_lang": "",
        "label": "T-Tech T-one (RU)",
        "size_hint": "~180 MB",
        "desc": "Lightweight Russian CTC model by T-Bank",
    },
    {
        "slug": "whisper-small-int8",
        "model": "onnx-community/whisper-small",
        "quantization": "int8",
        "subfolder": "",
        "default_lang": "",
        "label": "Whisper Small (99 langs)",
        "size_hint": "~260 MB",
        "desc": "Classic multilingual Whisper ONNX",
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
        with self._lock:
            self._loaded_asr = asr
            self._loaded_slug = slug
            self._last_used = time.monotonic()
            self._ensure_vad_locked()
        st = _load_state()
        if not st.get("active_slug") or st["active_slug"] not in _installed_map():
            st["active_slug"] = slug
            _save_state(st)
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
    total_disk = sum(m["disk_bytes"] for m in models) + _dir_size_bytes(VAD_DIR)
    return {
        "active_slug": st.get("active_slug", ""),
        "loaded_slug": engine.loaded_slug(),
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
    return {"ok": True, "active_slug": slug}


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
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Voice ASR · serverup</title>
<style>
  :root {
    --bg: #0d1016; --card: #151a23; --card-2: #1b2230; --border: #252e3f;
    --text: #e9eef7; --muted: #8c98ad; --accent: #5b9dff; --ok: #38c984;
    --warn: #f0b44c; --err: #f06565; --radius: 14px;
  }
  * { box-sizing: border-box; }
  body {
    margin: 0; font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Inter, sans-serif;
    background: var(--bg); color: var(--text); line-height: 1.5;
  }
  .wrap { max-width: 960px; margin: 0 auto; padding: 24px 18px 64px; }
  header { display: flex; flex-wrap: wrap; justify-content: space-between; align-items: center; gap: 12px; margin-bottom: 22px; }
  h1 { font-size: 22px; margin: 0; font-weight: 650; letter-spacing: -0.02em; }
  .sub { color: var(--muted); font-size: 13px; margin-top: 2px; }
  .stats { display: flex; flex-wrap: wrap; gap: 8px; }
  .pill { background: var(--card); border: 1px solid var(--border); padding: 6px 11px; border-radius: 999px; font-size: 12px; color: var(--muted); display: inline-flex; align-items: center; gap: 6px; }
  .pill b { color: var(--text); font-weight: 600; }
  .dot { width: 8px; height: 8px; border-radius: 50%; background: var(--muted); }
  .dot.on { background: var(--ok); }
  .card { background: var(--card); border: 1px solid var(--border); border-radius: var(--radius); padding: 18px; margin-bottom: 16px; }
  .card-head { display: flex; justify-content: space-between; align-items: center; gap: 10px; margin-bottom: 14px; flex-wrap: wrap; }
  .card h2 { font-size: 15px; margin: 0; font-weight: 600; }
  .row { display: flex; flex-wrap: wrap; gap: 10px; align-items: center; }
  button, select, input[type="text"] {
    font: inherit; font-size: 13px; border-radius: 10px; border: 1px solid var(--border);
    background: var(--card-2); color: var(--text); padding: 8px 13px;
  }
  button { cursor: pointer; font-weight: 550; transition: opacity .15s, border-color .15s; }
  button:hover:not(:disabled) { border-color: var(--accent); }
  button:disabled { opacity: .45; cursor: not-allowed; }
  .btn-primary { background: var(--accent); color: #081222; border-color: var(--accent); }
  .btn-ok { background: rgba(56,201,132,.14); color: var(--ok); border-color: rgba(56,201,132,.35); }
  .btn-danger { background: rgba(240,101,101,.12); color: var(--err); border-color: rgba(240,101,101,.32); }
  .btn-rec.recording { background: var(--err); color: #fff; border-color: var(--err); }
  .model-list { display: grid; gap: 10px; }
  .model-item {
    background: var(--card-2); border: 1px solid var(--border); border-radius: 12px;
    padding: 12px 14px; display: flex; justify-content: space-between; align-items: center; gap: 12px; flex-wrap: wrap;
  }
  .model-item.active { border-color: var(--ok); }
  .m-title { font-weight: 600; font-size: 14px; display: flex; align-items: center; gap: 8px; flex-wrap: wrap; }
  .badge { font-size: 11px; padding: 2px 7px; border-radius: 999px; background: rgba(91,157,255,.15); color: var(--accent); }
  .badge.ok { background: rgba(56,201,132,.16); color: var(--ok); }
  .m-meta { font-size: 12px; color: var(--muted); margin-top: 3px; }
  .m-actions { display: flex; gap: 8px; flex-wrap: wrap; }
  .banner { padding: 10px 14px; border-radius: 10px; font-size: 13px; margin-bottom: 14px; display: none; }
  .banner.show { display: block; }
  .banner.info { background: rgba(91,157,255,.14); border: 1px solid rgba(91,157,255,.35); color: var(--text); }
  .banner.err { background: rgba(240,101,101,.14); border: 1px solid rgba(240,101,101,.35); color: #ffc6c6; }
  .results { display: grid; gap: 10px; margin-top: 14px; }
  .res-card { background: var(--card-2); border: 1px solid var(--border); border-radius: 12px; padding: 12px 14px; }
  .res-head { display: flex; justify-content: space-between; font-size: 12px; color: var(--muted); margin-bottom: 6px; gap: 8px; flex-wrap: wrap; }
  .res-text { font-size: 14px; white-space: pre-wrap; word-break: break-word; }
  .custom-grid { display: grid; grid-template-columns: 2fr 1fr 1fr auto; gap: 8px; margin-top: 10px; }
  @media (max-width: 680px) { .custom-grid { grid-template-columns: 1fr; } }
  code { background: var(--card-2); padding: 2px 6px; border-radius: 6px; font-size: 12px; color: var(--accent); }
  .api-box { font-size: 13px; color: var(--muted); display: grid; gap: 6px; }
  .hidden { display: none; }
</style>
</head>
<body>
<div class="wrap">
  <header>
    <div>
      <h1>Voice ASR</h1>
      <div class="sub">GigaAM v4 · Telegram TinyASR · Parakeet · ONNX Runtime</div>
    </div>
    <div class="stats">
      <span class="pill"><span class="dot" id="ramDot"></span><span id="ramLabel">Выгружена</span></span>
      <span class="pill">Диск: <b id="diskLabel">0 MB</b></span>
      <button id="unloadBtn" title="Освободить память прямо сейчас">Выгрузить из RAM</button>
    </div>
  </header>

  <div id="banner" class="banner"></div>

  <section class="card">
    <div class="card-head">
      <h2>Тест и сравнение моделей</h2>
      <span class="sub" id="testHint">Запишите голос или выберите аудиофайл</span>
    </div>
    <div class="row">
      <button id="recBtn" class="btn-primary btn-rec">Записать с микрофона</button>
      <label>
        <input id="fileInput" type="file" accept="audio/*,video/*" class="hidden">
        <button id="uploadBtn" type="button">Загрузить аудио</button>
      </label>
      <select id="langSelect">
        <option value="auto">Язык: Авто</option>
        <option value="ru">Русский (ru)</option>
        <option value="en">English (en)</option>
        <option value="uk">Українська (uk)</option>
      </select>
      <select id="targetSelect">
        <option value="active">Активная модель</option>
        <option value="compare">Сравнить все скачанные</option>
      </select>
    </div>
    <div id="results" class="results"></div>
  </section>

  <section class="card">
    <div class="card-head">
      <h2>Модели распознавания</h2>
      <span class="sub">Переключение активной модели сразу применяется в Paseo без перезапуска</span>
    </div>
    <div id="modelList" class="model-list"></div>

    <details style="margin-top:14px">
      <summary style="cursor:pointer;font-size:13px;color:var(--accent)">+ Добавить любую другую ONNX-модель (HuggingFace / onnx-asr)</summary>
      <div class="custom-grid">
        <input id="cModel" type="text" placeholder="Например: istupakov/qwen3-asr-0.6b-onnx">
        <select id="cQuant">
          <option value="int8">int8 (компактно)</option>
          <option value="fp16">fp16</option>
          <option value="">по умолчанию (fp32)</option>
          <option value="int4">int4</option>
        </select>
        <input id="cSub" type="text" placeholder="Subfolder (опционально)">
        <button id="cAddBtn" class="btn-primary" type="button">Скачать</button>
      </div>
    </details>
  </section>

  <section class="card">
    <div class="card-head"><h2>Подключение (OpenAI API)</h2></div>
    <div class="api-box">
      <div>Base URL: <code id="apiUrl"></code></div>
      <div>Model: <code>default</code> (всегда использует активную модель выше)</div>
      <div>API Key: возьмите в <code>serverup</code> → «Мои ссылки и пароли»</div>
    </div>
  </section>
</div>

<script>
const $ = (id) => document.getElementById(id);
let state = null;
let mediaRec = null;
let recChunks = [];
let pollTimer = null;

function fmtBytes(b) {
  if (!b) return '0 MB';
  if (b >= 1e9) return (b / 1e9).toFixed(2) + ' GB';
  return Math.max(1, Math.round(b / 1e6)) + ' MB';
}

function showBanner(msg, kind = 'info') {
  const el = $('banner');
  if (!msg) { el.className = 'banner'; el.textContent = ''; return; }
  el.className = 'banner show ' + kind;
  el.textContent = msg;
}

async function apiJson(url, opts = {}) {
  const r = await fetch(url, opts);
  const txt = await r.text();
  let data = {};
  try { data = JSON.parse(txt); } catch { data = { detail: txt }; }
  if (!r.ok) throw new Error(data.detail || ('HTTP ' + r.status));
  return data;
}

function render() {
  if (!state) return;
  $('apiUrl').textContent = window.location.origin + '/v1';
  $('diskLabel').textContent = fmtBytes(state.total_disk_bytes);

  const loaded = state.loaded_slug;
  $('ramDot').className = 'dot' + (loaded ? ' on' : '');
  $('ramLabel').textContent = loaded ? ('В RAM: ' + loaded) : ('RAM свободна (выгрузка через ' + Math.round(state.idle_unload_sec / 60) + ' мин)');
  $('unloadBtn').disabled = !loaded;

  const dl = state.download || {};
  if (dl.status === 'downloading') {
    showBanner('Скачиваем модель: ' + (dl.label || dl.slug) + '...', 'info');
    if (!pollTimer) pollTimer = setInterval(refreshState, 1800);
  } else {
    if (pollTimer) { clearInterval(pollTimer); pollTimer = null; }
    if (dl.status === 'error' && dl.error) showBanner('Ошибка загрузки: ' + dl.error, 'err');
    else if (dl.status === 'done') showBanner('Модель готова: ' + (dl.label || dl.slug), 'info');
  }

  const sel = $('targetSelect');
  const prevVal = sel.value;
  sel.innerHTML = '';
  const addOpt = (v, t) => { const o = document.createElement('option'); o.value = v; o.textContent = t; sel.appendChild(o); };
  addOpt('active', 'Активная модель');
  addOpt('compare', 'Сравнить все скачанные');
  for (const m of state.models) {
    if (m.installed) addOpt('slug:' + m.slug, m.label);
  }
  if ([...sel.options].some(o => o.value === prevVal)) sel.value = prevVal;

  const list = $('modelList');
  list.innerHTML = '';
  const busy = dl.status === 'downloading';
  for (const m of state.models) {
    const row = document.createElement('div');
    row.className = 'model-item' + (m.active ? ' active' : '');

    const info = document.createElement('div');
    const title = document.createElement('div');
    title.className = 'm-title';
    title.textContent = m.label;
    if (m.active) {
      const b = document.createElement('span'); b.className = 'badge ok'; b.textContent = 'Активная'; title.appendChild(b);
    } else if (m.installed) {
      const b = document.createElement('span'); b.className = 'badge'; b.textContent = 'Скачана'; title.appendChild(b);
    }
    const meta = document.createElement('div');
    meta.className = 'm-meta';
    const sizeText = m.installed ? fmtBytes(m.disk_bytes) : (m.size_hint || '');
    meta.textContent = [m.model, m.quantization, sizeText, m.desc].filter(Boolean).join(' · ');
    info.appendChild(title);
    info.appendChild(meta);

    const acts = document.createElement('div');
    acts.className = 'm-actions';
    if (!m.installed) {
      const btn = document.createElement('button');
      btn.className = 'btn-primary';
      btn.textContent = (busy && dl.slug === m.slug) ? 'Скачивается...' : 'Скачать';
      btn.disabled = busy;
      btn.onclick = () => startDownload({ slug: m.slug });
      acts.appendChild(btn);
    } else {
      if (!m.active) {
        const actBtn = document.createElement('button');
        actBtn.className = 'btn-ok';
        actBtn.textContent = 'Сделать активной';
        actBtn.onclick = () => activateModel(m.slug);
        acts.appendChild(actBtn);
      }
      const delBtn = document.createElement('button');
      delBtn.className = 'btn-danger';
      delBtn.textContent = 'Удалить';
      delBtn.disabled = busy;
      delBtn.onclick = () => deleteModel(m.slug, m.label);
      acts.appendChild(delBtn);
    }
    row.appendChild(info);
    row.appendChild(acts);
    list.appendChild(row);
  }
}

async function refreshState() {
  try {
    state = await apiJson('api/state');
    render();
  } catch (e) {
    showBanner('Ошибка связи с сервером: ' + e.message, 'err');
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
    showBanner(e.message, 'err');
  }
}

async function activateModel(slug) {
  try {
    await apiJson('api/models/activate', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ slug }),
    });
    showBanner('Активная модель переключена — Paseo использует её сразу.', 'info');
    await refreshState();
  } catch (e) { showBanner(e.message, 'err'); }
}

async function deleteModel(slug, label) {
  if (!confirm('Удалить модель «' + label + '» с сервера?')) return;
  try {
    await apiJson('api/models/delete', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ slug }),
    });
    showBanner('Удалено: ' + label, 'info');
    await refreshState();
  } catch (e) { showBanner(e.message, 'err'); }
}

async function sendAudio(blob, filename) {
  const resBox = $('results');
  resBox.innerHTML = '';
  const pending = document.createElement('div');
  pending.className = 'res-card';
  pending.textContent = 'Распознаём...';
  resBox.appendChild(pending);

  const sel = $('targetSelect').value;
  const fd = new FormData();
  fd.append('file', blob, filename);
  fd.append('language', $('langSelect').value);
  if (sel === 'compare') {
    fd.append('mode', 'compare');
  } else if (sel.startsWith('slug:')) {
    fd.append('mode', 'single');
    fd.append('slug', sel.slice(5));
  } else {
    fd.append('mode', 'active');
  }

  try {
    const data = await apiJson('api/transcribe', { method: 'POST', body: fd });
    resBox.innerHTML = '';
    for (const item of data.results || []) {
      const card = document.createElement('div');
      card.className = 'res-card';
      const head = document.createElement('div');
      head.className = 'res-head';
      const left = document.createElement('strong');
      left.style.color = 'var(--text)';
      left.textContent = item.label;
      const right = document.createElement('span');
      right.textContent = item.error ? 'Ошибка' : (item.elapsed_ms + ' мс · аудио ' + item.audio_sec + ' с · RTF ' + item.rtf);
      head.appendChild(left);
      head.appendChild(right);
      const body = document.createElement('div');
      body.className = 'res-text';
      body.textContent = item.error || item.text || '(тишина / пустой результат)';
      card.appendChild(head);
      card.appendChild(body);
      resBox.appendChild(card);
    }
    await refreshState();
  } catch (e) {
    resBox.innerHTML = '';
    showBanner('Ошибка распознавания: ' + e.message, 'err');
  }
}

$('uploadBtn').onclick = () => $('fileInput').click();
$('fileInput').onchange = (ev) => {
  const f = ev.target.files && ev.target.files[0];
  if (f) sendAudio(f, f.name);
  ev.target.value = '';
};

$('recBtn').onclick = async () => {
  if (mediaRec && mediaRec.state === 'recording') {
    mediaRec.stop();
    $('recBtn').classList.remove('recording');
    $('recBtn').textContent = 'Записать с микрофона';
    return;
  }
  try {
    const stream = await navigator.mediaDevices.getUserMedia({ audio: true });
    recChunks = [];
    mediaRec = new MediaRecorder(stream);
    mediaRec.ondataavailable = (e) => { if (e.data.size > 0) recChunks.push(e.data); };
    mediaRec.onstop = () => {
      stream.getTracks().forEach(t => t.stop());
      const blob = new Blob(recChunks, { type: mediaRec.mimeType || 'audio/webm' });
      sendAudio(blob, 'mic.webm');
    };
    mediaRec.start();
    $('recBtn').classList.add('recording');
    $('recBtn').textContent = 'Остановить запись';
  } catch (e) {
    showBanner('Нет доступа к микрофону: ' + e.message, 'err');
  }
};

$('unloadBtn').onclick = async () => {
  await apiJson('api/models/unload', { method: 'POST' });
  await refreshState();
};

$('cAddBtn').onclick = () => {
  const model = $('cModel').value.trim();
  if (!model) return;
  startDownload({ model, quantization: $('cQuant').value, subfolder: $('cSub').value.trim() });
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
