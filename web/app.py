"""FastAPI web application serving the Burmese Video Recap Studio powered by recap-skill."""

from __future__ import annotations

import asyncio
import importlib.util
import json
import sys
from pathlib import Path
from typing import Any

from fastapi import Depends, FastAPI, File, Header, HTTPException, Query, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from web.config import (
    ALLOWED_ORIGINS,
    ALLOWED_VIDEO_EXTS,
    APP_ACCESS_TOKEN,
    AVAILABLE_VOICES,
    GEMINI_API_KEY,
    GEMINI_MODEL,
    INPUT_DIR,
    MAX_UPLOAD_MB,
    MODELS_DIR,
    SCRIPTS_DIR,
    WHISPER_DEVICE,
    WHISPER_MODEL,
    ensure_directories,
)
from web.jobs import ensure_safe_filename, job_manager
from web.translator import build_copy_prompt, load_skill_summary

# Ensure recap-skill/scripts is importable for environment diagnostics
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

ensure_directories()

app = FastAPI(
    title="Recap-Videos Studio (recap-skill)",
    version="1.0.0",
    description="Cloud-ready Burmese video recap studio powered by recap-skill.",
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=ALLOWED_ORIGINS,
    allow_credentials=("*" not in ALLOWED_ORIGINS),
    allow_methods=["*"],
    allow_headers=["*"],
)


def verify_access(
    x_access_token: str | None = Header(default=None),
    token: str | None = Query(default=None),
) -> None:
    """Optional token guard when APP_ACCESS_TOKEN is configured for cloud deployments."""
    if not APP_ACCESS_TOKEN:
        return
    supplied = (x_access_token or token or "").strip()
    if supplied != APP_ACCESS_TOKEN:
        raise HTTPException(status_code=401, detail="Invalid or missing access token.")


# --- Pydantic Request Schemas ---
class ChunkUploadInitRequest(BaseModel):
    filename: str
    total_size: int = Field(ge=1)


class FromInputRequest(BaseModel):
    filename: str


class Stage1Request(BaseModel):
    whisper_model: str = Field(default=WHISPER_MODEL)
    device: str = Field(default=WHISPER_DEVICE)
    max_keyframes: int = Field(default=12, ge=1, le=30)
    skip_asr: bool = False


class Stage2TranslateRequest(BaseModel):
    voice: str = "my-MM-NilarNeural"
    model: str = Field(default=GEMINI_MODEL)
    api_key: str | None = None
    include_keyframes: bool = True
    custom_instructions: str = ""


class Stage2SaveRequest(BaseModel):
    script: dict[str, Any]


class Stage3Request(BaseModel):
    voice: str = "my-MM-NilarNeural"
    base_rate: int = Field(default=4, ge=-10, le=30)
    max_rate: int = Field(default=30, ge=0, le=50)
    max_atempo: float = Field(default=1.28, ge=1.0, le=1.5)
    force: bool = False


class Stage4Request(BaseModel):
    bg_mode: str = Field(default="remove_vocals", pattern="^(remove_vocals|mute_bg|keep_original_bg)$")
    bg_volume: float = Field(default=0.32, ge=0.0, le=1.0)
    bg_idle_volume: float = Field(default=0.62, ge=0.0, le=1.0)
    vo_gain: float = Field(default=1.05, ge=0.5, le=2.0)


class BlurPreviewRequest(BaseModel):
    blur_box: str | None = None
    blur_sigma: int = Field(default=18, ge=4, le=50)


class Stage6Request(BaseModel):
    blur_subtitles: bool
    add_burmese_subtitles: bool
    blur_box: str | None = None
    blur_sigma: int = Field(default=18, ge=4, le=50)
    font_name: str | None = None


# --- Health & Skill Discovery ---
@app.get("/api/health")
def health_check() -> dict[str, Any]:
    from _media_utils import find_ffmpeg, find_ffprobe, find_myanmar_font  # type: ignore

    ffmpeg = find_ffmpeg()
    ffprobe = find_ffprobe()
    font_family, font_path = find_myanmar_font()
    uvr_model = MODELS_DIR / "UVR-MDX-NET-Inst_HQ_3.onnx"

    def _has(mod: str) -> bool:
        return importlib.util.find_spec(mod) is not None

    checks = {
        "ffmpeg": bool(ffmpeg),
        "ffprobe": bool(ffprobe),
        "edge_tts": _has("edge_tts"),
        "faster_whisper": _has("faster_whisper"),
        "onnxruntime": _has("onnxruntime"),
        "uvr_model": uvr_model.exists(),
        "opencv": _has("cv2"),
        "pillow": _has("PIL"),
        "myanmar_font": bool(font_path),
        "myanmar_font_name": font_family,
        "gemini_api_configured": bool(GEMINI_API_KEY),
        "auth_required": bool(APP_ACCESS_TOKEN),
    }
    return {
        "status": "ok",
        "checks": checks,
        "defaults": {
            "gemini_model": GEMINI_MODEL,
            "whisper_model": WHISPER_MODEL,
            "whisper_device": WHISPER_DEVICE,
            "max_upload_mb": MAX_UPLOAD_MB,
        },
        "voices": AVAILABLE_VOICES,
        "skill": load_skill_summary(),
    }


@app.get("/api/input-videos", dependencies=[Depends(verify_access)])
def list_input_videos() -> dict[str, Any]:
    ensure_directories()
    items = []
    for p in sorted(INPUT_DIR.iterdir()):
        if p.is_file() and p.suffix.lower() in ALLOWED_VIDEO_EXTS:
            items.append(
                {
                    "filename": p.name,
                    "size_mb": round(p.stat().st_size / (1024 * 1024), 2),
                }
            )
    return {"videos": items}


# --- Job Management ---
@app.get("/api/jobs", dependencies=[Depends(verify_access)])
def list_jobs() -> dict[str, Any]:
    return {"jobs": job_manager.list_jobs()}


@app.post("/api/jobs/upload/init", dependencies=[Depends(verify_access)])
def init_chunked_upload(req: ChunkUploadInitRequest) -> dict[str, Any]:
    if not req.filename.strip():
        raise HTTPException(status_code=400, detail="Missing filename.")
    ext = Path(req.filename).suffix.lower()
    if ext not in ALLOWED_VIDEO_EXTS:
        raise HTTPException(
            status_code=400,
            detail=f"Unsupported video type '{ext}'. Allowed: {', '.join(sorted(ALLOWED_VIDEO_EXTS))}",
        )
    max_bytes = MAX_UPLOAD_MB * 1024 * 1024
    if req.total_size > max_bytes:
        raise HTTPException(
            status_code=413,
            detail=f"File ({req.total_size / (1024 * 1024):.1f} MB) exceeds MAX_UPLOAD_MB ({MAX_UPLOAD_MB} MB).",
        )

    temp_job = job_manager.create_job(req.filename, Path("pending"))
    job_id = temp_job["id"]
    dest = job_manager.job_dir(job_id) / f"source{ext}"
    dest.write_bytes(b"")

    raw = job_manager._load_raw_job(job_id)
    raw["video_path"] = str(dest.resolve())
    raw["status"] = "uploading"
    job_manager._save_job(raw)
    job_manager.append_log(
        job_id,
        f"[Upload] Initialized chunked upload for {req.filename} ({req.total_size / (1024 * 1024):.2f} MB)",
    )
    return {"job_id": job_id, "filename": dest.name}


@app.post("/api/jobs/upload/{job_id}/chunk", dependencies=[Depends(verify_access)])
async def upload_video_chunk(
    job_id: str,
    offset: int = Query(..., ge=0),
    chunk: UploadFile = File(...),
) -> dict[str, Any]:
    try:
        raw = job_manager._load_raw_job(job_id)
    except (FileNotFoundError, ValueError) as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc

    dest = Path(raw["video_path"])
    if not dest.exists():
        raise HTTPException(status_code=404, detail="Upload target missing.")

    max_bytes = MAX_UPLOAD_MB * 1024 * 1024
    data = await chunk.read()
    if offset + len(data) > max_bytes:
        raise HTTPException(status_code=413, detail=f"File exceeds MAX_UPLOAD_MB ({MAX_UPLOAD_MB} MB).")

    with dest.open("r+b") as fh:
        fh.seek(offset)
        fh.write(data)

    return {"job_id": job_id, "received_bytes": offset + len(data)}


@app.post("/api/jobs/upload/{job_id}/complete", dependencies=[Depends(verify_access)])
def complete_chunked_upload(job_id: str) -> dict[str, Any]:
    try:
        raw = job_manager._load_raw_job(job_id)
    except (FileNotFoundError, ValueError) as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc

    dest = Path(raw["video_path"])
    if not dest.exists() or dest.stat().st_size == 0:
        job_manager.delete_job(job_id)
        raise HTTPException(status_code=400, detail="Uploaded video file is empty.")

    raw["status"] = "idle"
    job_manager._save_job(raw)
    size_mb = dest.stat().st_size / (1024 * 1024)
    job_manager.append_log(job_id, f"[Upload] Completed import ({size_mb:.2f} MB) -> {dest.name}")
    return {"job": job_manager.get_job(job_id)}


@app.post("/api/jobs/upload", dependencies=[Depends(verify_access)])
async def upload_video(file: UploadFile = File(...)) -> dict[str, Any]:
    if not file.filename:
        raise HTTPException(status_code=400, detail="Missing filename.")
    ext = Path(file.filename).suffix.lower()
    if ext not in ALLOWED_VIDEO_EXTS:
        raise HTTPException(
            status_code=400,
            detail=f"Unsupported video type '{ext}'. Allowed: {', '.join(sorted(ALLOWED_VIDEO_EXTS))}",
        )

    # Stream uploaded video directly to disk inside a dedicated job folder
    max_bytes = MAX_UPLOAD_MB * 1024 * 1024
    temp_job = job_manager.create_job(file.filename, Path("pending"))
    job_id = temp_job["id"]
    dest = job_manager.job_dir(job_id) / f"source{ext}"

    total = 0
    try:
        with dest.open("wb") as out_fh:
            while True:
                chunk = await file.read(1024 * 1024)
                if not chunk:
                    break
                total += len(chunk)
                if total > max_bytes:
                    raise HTTPException(
                        status_code=413,
                        detail=f"File exceeds MAX_UPLOAD_MB ({MAX_UPLOAD_MB} MB).",
                    )
                out_fh.write(chunk)
    except Exception:
        job_manager.delete_job(job_id)
        raise

    raw = job_manager._load_raw_job(job_id)
    raw["video_path"] = str(dest.resolve())
    job_manager._save_job(raw)
    job_manager.append_log(
        job_id,
        f"[Upload] Saved {file.filename} ({total / (1024 * 1024):.2f} MB) -> {dest.name}",
    )
    return {"job": job_manager.get_job(job_id)}


@app.post("/api/jobs/from-input", dependencies=[Depends(verify_access)])
def create_job_from_input(req: FromInputRequest) -> dict[str, Any]:
    try:
        job = job_manager.create_job_from_input(req.filename)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"job": job}


@app.get("/api/jobs/{job_id}", dependencies=[Depends(verify_access)])
def get_job(job_id: str) -> dict[str, Any]:
    try:
        return {"job": job_manager.get_job(job_id)}
    except (FileNotFoundError, ValueError) as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@app.delete("/api/jobs/{job_id}", dependencies=[Depends(verify_access)])
def delete_job(job_id: str) -> dict[str, Any]:
    try:
        job_manager.delete_job(job_id)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return {"deleted": job_id}


# --- Logs & Live SSE ---
@app.get("/api/jobs/{job_id}/logs", dependencies=[Depends(verify_access)])
def get_logs(job_id: str, limit: int = Query(default=300, ge=10, le=2000)) -> dict[str, Any]:
    try:
        job_manager.get_job(job_id)
    except (FileNotFoundError, ValueError) as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return {"lines": job_manager.read_logs(job_id, limit=limit)}


@app.get("/api/jobs/{job_id}/logs/stream", dependencies=[Depends(verify_access)])
async def stream_logs(job_id: str) -> StreamingResponse:
    try:
        job_manager.get_job(job_id)
    except (FileNotFoundError, ValueError) as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc

    queue = job_manager.subscribe_logs(job_id)

    async def event_gen():
        try:
            for existing in job_manager.read_logs(job_id, limit=200):
                yield f"data: {json.dumps({'line': existing})}\n\n"
            while True:
                try:
                    line = await asyncio.wait_for(queue.get(), timeout=15.0)
                    yield f"data: {json.dumps({'line': line})}\n\n"
                except asyncio.TimeoutError:
                    yield ": keep-alive\n\n"
        finally:
            job_manager.unsubscribe_logs(job_id, queue)

    return StreamingResponse(event_gen(), media_type="text/event-stream")


# --- Stage 1 ---
@app.post("/api/jobs/{job_id}/stage1", dependencies=[Depends(verify_access)])
async def run_stage1(job_id: str, req: Stage1Request) -> dict[str, Any]:
    try:
        job = job_manager.start_stage1(
            job_id=job_id,
            whisper_model=req.whisper_model,
            device=req.device,
            max_keyframes=req.max_keyframes,
            skip_asr=req.skip_asr,
        )
        return {"job": job}
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@app.get("/api/jobs/{job_id}/transcript", dependencies=[Depends(verify_access)])
def get_transcript(job_id: str) -> dict[str, Any]:
    jdir = job_manager.job_dir(job_id)
    path = jdir / "transcript.json"
    if not path.exists():
        raise HTTPException(status_code=404, detail="transcript.json not generated yet.")
    data = json.loads(path.read_text(encoding="utf-8"))
    kf_dir = jdir / "keyframes"
    keyframe_urls = (
        [f"/api/jobs/{job_id}/keyframes/{p.name}" for p in sorted(kf_dir.glob("*.jpg"))]
        if kf_dir.exists()
        else []
    )
    return {"transcript": data, "keyframe_urls": keyframe_urls}


# --- Stage 2 ---
@app.get("/api/jobs/{job_id}/stage2/prompt", dependencies=[Depends(verify_access)])
def get_stage2_prompt(
    job_id: str,
    voice: str = Query(default="my-MM-NilarNeural"),
    custom_instructions: str = Query(default=""),
) -> dict[str, Any]:
    path = job_manager.job_dir(job_id) / "transcript.json"
    if not path.exists():
        raise HTTPException(status_code=404, detail="Run Stage 1 before generating a Stage 2 prompt.")
    transcript = json.loads(path.read_text(encoding="utf-8"))
    return {
        "prompt": build_copy_prompt(
            transcript, voice=voice, custom_instructions=custom_instructions
        )
    }


@app.post("/api/jobs/{job_id}/stage2/translate", dependencies=[Depends(verify_access)])
async def run_stage2_translate(job_id: str, req: Stage2TranslateRequest) -> dict[str, Any]:
    try:
        job = job_manager.start_stage2_gemini(
            job_id=job_id,
            voice=req.voice,
            model=req.model,
            api_key=req.api_key,
            include_keyframes=req.include_keyframes,
            custom_instructions=req.custom_instructions,
        )
        return {"job": job}
    except RuntimeError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.get("/api/jobs/{job_id}/script", dependencies=[Depends(verify_access)])
def get_script(job_id: str) -> dict[str, Any]:
    path = job_manager.job_dir(job_id) / "recap_script.json"
    if not path.exists():
        raise HTTPException(status_code=404, detail="recap_script.json not created yet.")
    return {"script": json.loads(path.read_text(encoding="utf-8"))}


@app.put("/api/jobs/{job_id}/script", dependencies=[Depends(verify_access)])
def save_script(job_id: str, req: Stage2SaveRequest) -> dict[str, Any]:
    try:
        normalized, warnings = job_manager.save_stage2_script(job_id, req.script)
        return {"script": normalized, "warnings": warnings, "job": job_manager.get_job(job_id)}
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


# --- Stage 3 ---
@app.post("/api/jobs/{job_id}/stage3", dependencies=[Depends(verify_access)])
async def run_stage3(job_id: str, req: Stage3Request) -> dict[str, Any]:
    try:
        job = job_manager.start_stage3(
            job_id=job_id,
            voice=req.voice,
            base_rate=req.base_rate,
            max_rate=req.max_rate,
            max_atempo=req.max_atempo,
            force=req.force,
        )
        return {"job": job}
    except RuntimeError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@app.get("/api/jobs/{job_id}/manifest", dependencies=[Depends(verify_access)])
def get_manifest(job_id: str) -> dict[str, Any]:
    path = job_manager.job_dir(job_id) / "voiceover_manifest.json"
    if not path.exists():
        raise HTTPException(status_code=404, detail="voiceover_manifest.json not created yet.")
    data = json.loads(path.read_text(encoding="utf-8"))
    for seg in data.get("segments", []):
        clip_name = Path(seg.get("clip_path", "")).name
        if clip_name:
            seg["clip_url"] = f"/api/jobs/{job_id}/clips/{clip_name}"
    return {"manifest": data}


# --- Stage 4 ---
@app.post("/api/jobs/{job_id}/stage4", dependencies=[Depends(verify_access)])
async def run_stage4(job_id: str, req: Stage4Request) -> dict[str, Any]:
    try:
        job = job_manager.start_stage4(
            job_id=job_id,
            bg_mode=req.bg_mode,
            bg_volume=req.bg_volume,
            bg_idle_volume=req.bg_idle_volume,
            vo_gain=req.vo_gain,
        )
        return {"job": job}
    except RuntimeError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


# --- Stage 5 & 6 ---
@app.post("/api/jobs/{job_id}/stage5/blur-preview", dependencies=[Depends(verify_access)])
async def create_blur_preview(job_id: str, req: BlurPreviewRequest) -> dict[str, Any]:
    try:
        result = await job_manager.generate_blur_preview(
            job_id=job_id,
            blur_box=req.blur_box,
            blur_sigma=req.blur_sigma,
        )
        return result
    except RuntimeError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/api/jobs/{job_id}/stage6", dependencies=[Depends(verify_access)])
async def run_stage6(job_id: str, req: Stage6Request) -> dict[str, Any]:
    try:
        job = job_manager.start_stage6(
            job_id=job_id,
            blur_subtitles=req.blur_subtitles,
            add_burmese_subtitles=req.add_burmese_subtitles,
            blur_box=req.blur_box,
            blur_sigma=req.blur_sigma,
            font_name=req.font_name,
        )
        return {"job": job}
    except RuntimeError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


# --- Media Serving (Scoped to Job Directory / Output) ---
@app.get("/api/jobs/{job_id}/source", dependencies=[Depends(verify_access)])
def serve_source_video(job_id: str) -> FileResponse:
    job = job_manager.get_job(job_id)
    src = Path(job["video_path"]) if job.get("video_path") else None
    if not src or not src.exists():
        raise HTTPException(status_code=404, detail="Source video not found.")
    return FileResponse(src, media_type="video/mp4")


@app.get("/api/jobs/{job_id}/keyframes/{filename}", dependencies=[Depends(verify_access)])
def serve_keyframe(job_id: str, filename: str) -> FileResponse:
    safe = ensure_safe_filename(filename)
    path = job_manager.job_dir(job_id) / "keyframes" / safe
    if not path.exists():
        raise HTTPException(status_code=404, detail="Keyframe not found.")
    return FileResponse(path, media_type="image/jpeg")


@app.get("/api/jobs/{job_id}/clips/{filename}", dependencies=[Depends(verify_access)])
def serve_clip(job_id: str, filename: str) -> FileResponse:
    safe = ensure_safe_filename(filename)
    path = job_manager.job_dir(job_id) / "clips" / safe
    if not path.exists():
        raise HTTPException(status_code=404, detail="Audio clip not found.")
    return FileResponse(path, media_type="audio/wav")


@app.get("/api/jobs/{job_id}/audio-final", dependencies=[Depends(verify_access)])
def serve_audio_final(job_id: str) -> FileResponse:
    path = job_manager.job_dir(job_id) / "audio_final.wav"
    if not path.exists():
        raise HTTPException(status_code=404, detail="audio_final.wav not generated yet.")
    return FileResponse(path, media_type="audio/wav")


@app.get("/api/jobs/{job_id}/blur-preview", dependencies=[Depends(verify_access)])
def serve_blur_preview(job_id: str) -> FileResponse:
    path = job_manager.job_dir(job_id) / "preview_blur.jpg"
    if not path.exists():
        raise HTTPException(status_code=404, detail="Blur preview not generated yet.")
    return FileResponse(path, media_type="image/jpeg")


@app.get("/api/jobs/{job_id}/verify-frames/{filename}", dependencies=[Depends(verify_access)])
def serve_verify_frame(job_id: str, filename: str) -> FileResponse:
    safe = ensure_safe_filename(filename)
    path = job_manager.job_dir(job_id) / "verify_frames" / safe
    if not path.exists():
        raise HTTPException(status_code=404, detail="Verification frame not found.")
    return FileResponse(path, media_type="image/jpeg")


@app.get("/api/jobs/{job_id}/output", dependencies=[Depends(verify_access)])
def serve_output_video(job_id: str, download: bool = Query(default=False)) -> FileResponse:
    job = job_manager.get_job(job_id)
    out = Path(job["output_path"]) if job.get("output_path") else None
    if not out or not out.exists():
        raise HTTPException(status_code=404, detail="Rendered video not available yet.")
    if download:
        return FileResponse(
            out,
            media_type="video/mp4",
            filename=out.name,
            headers={"Content-Disposition": f'attachment; filename="{out.name}"'},
        )
    return FileResponse(out, media_type="video/mp4")


# --- Static Frontend ---
STATIC_DIR = Path(__file__).resolve().parent / "static"
STATIC_DIR.mkdir(parents=True, exist_ok=True)
app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")


@app.get("/")
def serve_index() -> FileResponse:
    return FileResponse(STATIC_DIR / "index.html", media_type="text/html")
