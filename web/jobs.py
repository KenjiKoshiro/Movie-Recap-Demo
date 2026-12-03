"""Persistent job manager and async subprocess runner for the 6-stage recap-skill pipeline."""

from __future__ import annotations

import asyncio
import json
import os
import re
import shutil
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from web.config import (
    ALLOWED_VIDEO_EXTS,
    INPUT_DIR,
    MODELS_DIR,
    OUTPUT_DIR,
    PYTHON_EXE,
    SCRIPTS_DIR,
    WORK_DIR,
)
from web.translator import translate_transcript_with_gemini, validate_and_normalize_script

SAFE_ID_RE = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9_-]{0,80}$")
SLUG_STRIP_RE = re.compile(r"[^a-zA-Z0-9_-]+")
BOX_LOG_RE = re.compile(r"box=\(?(\d+),\s*(\d+),\s*(\d+),\s*(\d+)\)?")


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def make_job_id(filename: str) -> str:
    stem = Path(filename).stem
    slug = SLUG_STRIP_RE.sub("_", stem).strip("_-").lower()[:36] or "video"
    short = uuid.uuid4().hex[:6]
    return f"{slug}_{short}"


def ensure_safe_id(job_id: str) -> str:
    if not SAFE_ID_RE.match(job_id):
        raise ValueError(f"Invalid job ID: {job_id}")
    return job_id


def ensure_safe_filename(name: str) -> str:
    if "/" in name or "\\" in name or ".." in name or not name.strip():
        raise ValueError(f"Invalid filename: {name}")
    return name


class JobManager:
    """Manages recap jobs persisted under WORK_DIR/<job_id>/job.json."""

    def __init__(self) -> None:
        self._locks: dict[str, asyncio.Lock] = {}
        self._tasks: dict[str, asyncio.Task[Any]] = {}
        self._subscribers: dict[str, list[asyncio.Queue[str]]] = {}

    def _lock_for(self, job_id: str) -> asyncio.Lock:
        if job_id not in self._locks:
            self._locks[job_id] = asyncio.Lock()
        return self._locks[job_id]

    def job_dir(self, job_id: str) -> Path:
        safe = ensure_safe_id(job_id)
        return WORK_DIR / safe

    def _job_file(self, job_id: str) -> Path:
        return self.job_dir(job_id) / "job.json"

    def _log_file(self, job_id: str) -> Path:
        return self.job_dir(job_id) / "pipeline.log"

    def _default_stages(self) -> dict[str, str]:
        return {
            "stage1": "pending",
            "stage2": "pending",
            "stage3": "pending",
            "stage4": "pending",
            "stage5": "pending",
            "stage6": "pending",
        }

    def create_job(self, source_name: str, video_path: Path) -> dict[str, Any]:
        job_id = make_job_id(source_name)
        jdir = self.job_dir(job_id)
        jdir.mkdir(parents=True, exist_ok=True)

        now = utc_now_iso()
        job = {
            "id": job_id,
            "title": Path(source_name).stem,
            "source_filename": source_name,
            "video_path": str(video_path.resolve()),
            "work_dir": str(jdir.resolve()),
            "created_at": now,
            "updated_at": now,
            "active_stage": None,
            "status": "idle",
            "error": None,
            "stages": self._default_stages(),
            "settings": {
                "whisper_model": "small",
                "voice": "my-MM-NilarNeural",
                "bg_mode": "remove_vocals",
                "bg_volume": 0.32,
                "bg_idle_volume": 0.62,
                "blur_subtitles": None,
                "add_burmese_subtitles": None,
                "blur_box": None,
                "blur_sigma": 18,
            },
            "output_path": None,
        }
        self._save_job(job)
        self.append_log(job_id, f"[Job] Created job '{job_id}' from {source_name}")
        return self.get_job(job_id)

    def create_job_from_input(self, filename: str) -> dict[str, Any]:
        safe_name = ensure_safe_filename(filename)
        src = (INPUT_DIR / safe_name).resolve()
        if not src.exists() or src.parent != INPUT_DIR.resolve():
            raise FileNotFoundError(f"Input video not found: {safe_name}")
        if src.suffix.lower() not in ALLOWED_VIDEO_EXTS:
            raise ValueError(f"Unsupported video format: {src.suffix}")
        return self.create_job(safe_name, src)

    def _save_job(self, job: dict[str, Any]) -> None:
        job["updated_at"] = utc_now_iso()
        jfile = self._job_file(job["id"])
        jfile.parent.mkdir(parents=True, exist_ok=True)
        tmp = jfile.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(job, indent=2, ensure_ascii=False), encoding="utf-8")
        tmp.replace(jfile)

    def _load_raw_job(self, job_id: str) -> dict[str, Any]:
        jfile = self._job_file(job_id)
        if not jfile.exists():
            raise FileNotFoundError(f"Job not found: {job_id}")
        return json.loads(jfile.read_text(encoding="utf-8"))

    def is_running(self, job_id: str) -> bool:
        task = self._tasks.get(job_id)
        return task is not None and not task.done()

    def get_job(self, job_id: str) -> dict[str, Any]:
        job = self._load_raw_job(job_id)
        jdir = self.job_dir(job_id)

        # Recover cleanly if server restarted mid-stage
        if job.get("status") == "running" and not self.is_running(job_id):
            job["status"] = "interrupted"
            job["active_stage"] = None
            for k, v in job.get("stages", {}).items():
                if v == "running":
                    job["stages"][k] = "error"
            self._save_job(job)

        # Attach live artifact inspection summary
        meta_file = jdir / "metadata.json"
        transcript_file = jdir / "transcript.json"
        script_file = jdir / "recap_script.json"
        manifest_file = jdir / "voiceover_manifest.json"
        audio_final = jdir / "audio_final.wav"
        bg_inst = jdir / "bg_instrumental.wav"
        blur_preview = jdir / "preview_blur.jpg"
        verify_dir = jdir / "verify_frames"
        out_path = Path(job["output_path"]) if job.get("output_path") else None

        artifacts: dict[str, Any] = {
            "has_metadata": meta_file.exists(),
            "has_transcript": transcript_file.exists(),
            "has_script": script_file.exists(),
            "has_manifest": manifest_file.exists(),
            "has_audio_final": audio_final.exists(),
            "has_bg_instrumental": bg_inst.exists(),
            "has_blur_preview": blur_preview.exists(),
            "has_output": bool(out_path and out_path.exists()),
            "keyframes": sorted(p.name for p in (jdir / "keyframes").glob("*.jpg"))
            if (jdir / "keyframes").exists()
            else [],
            "verify_frames": sorted(p.name for p in verify_dir.glob("*.jpg"))
            if verify_dir.exists()
            else [],
        }

        if meta_file.exists():
            try:
                artifacts["metadata"] = json.loads(meta_file.read_text(encoding="utf-8"))
            except Exception:
                pass

        if transcript_file.exists():
            try:
                tr = json.loads(transcript_file.read_text(encoding="utf-8"))
                artifacts["transcript_summary"] = {
                    "detected_language": tr.get("detected_language", "unknown"),
                    "language_probability": tr.get("language_probability", 0.0),
                    "segment_count": len(tr.get("segments", [])),
                    "duration": tr.get("duration", 0.0),
                }
            except Exception:
                pass

        if script_file.exists():
            try:
                sc = json.loads(script_file.read_text(encoding="utf-8"))
                artifacts["script_summary"] = {
                    "segment_count": len(sc.get("segments", [])),
                    "voice": sc.get("voice", "my-MM-NilarNeural"),
                    "source_language": sc.get("source_language", "unknown"),
                }
            except Exception:
                pass

        if manifest_file.exists():
            try:
                mf = json.loads(manifest_file.read_text(encoding="utf-8"))
                artifacts["manifest_summary"] = {
                    "segment_count": len(mf.get("segments", [])),
                    "overflow_count": mf.get("overflow_count", 0),
                    "voice": mf.get("voice", ""),
                }
            except Exception:
                pass

        if out_path and out_path.exists():
            artifacts["output_size_mb"] = round(out_path.stat().st_size / (1024 * 1024), 2)
            artifacts["output_filename"] = out_path.name

        enriched = dict(job)
        enriched["running"] = self.is_running(job_id)
        enriched["artifacts"] = artifacts
        return enriched

    def list_jobs(self) -> list[dict[str, Any]]:
        if not WORK_DIR.exists():
            return []
        jobs: list[dict[str, Any]] = []
        for child in WORK_DIR.iterdir():
            if child.is_dir() and (child / "job.json").exists():
                try:
                    jobs.append(self.get_job(child.name))
                except Exception:
                    continue
        jobs.sort(key=lambda j: j.get("updated_at", ""), reverse=True)
        return jobs

    def delete_job(self, job_id: str) -> None:
        safe = ensure_safe_id(job_id)
        if self.is_running(safe):
            raise RuntimeError("Cannot delete a job while a pipeline stage is actively running.")
        job = self._load_raw_job(safe)
        out_path = Path(job["output_path"]) if job.get("output_path") else None
        if out_path and out_path.exists() and out_path.parent.resolve() == OUTPUT_DIR.resolve():
            out_path.unlink(missing_ok=True)
        shutil.rmtree(self.job_dir(safe), ignore_errors=True)
        self._locks.pop(safe, None)
        self._tasks.pop(safe, None)
        self._subscribers.pop(safe, None)

    def append_log(self, job_id: str, line: str) -> None:
        text = line.rstrip("\r\n")
        if not text:
            return
        stamp = datetime.now().strftime("%H:%M:%S")
        formatted = f"[{stamp}] {text}"
        log_path = self._log_file(job_id)
        log_path.parent.mkdir(parents=True, exist_ok=True)
        with log_path.open("a", encoding="utf-8") as fh:
            fh.write(formatted + "\n")
        for q in list(self._subscribers.get(job_id, [])):
            try:
                q.put_nowait(formatted)
            except asyncio.QueueFull:
                pass

    def read_logs(self, job_id: str, limit: int = 300) -> list[str]:
        log_path = self._log_file(job_id)
        if not log_path.exists():
            return []
        lines = log_path.read_text(encoding="utf-8", errors="replace").splitlines()
        return lines[-limit:]

    def subscribe_logs(self, job_id: str) -> asyncio.Queue[str]:
        q: asyncio.Queue[str] = asyncio.Queue(maxsize=256)
        self._subscribers.setdefault(job_id, []).append(q)
        return q

    def unsubscribe_logs(self, job_id: str, q: asyncio.Queue[str]) -> None:
        subs = self._subscribers.get(job_id, [])
        if q in subs:
            subs.remove(q)

    def _start_background(self, job_id: str, stage_key: str, coro: Any) -> dict[str, Any]:
        if self.is_running(job_id):
            raise RuntimeError("Another stage is already running for this job.")

        job = self._load_raw_job(job_id)
        job["status"] = "running"
        job["active_stage"] = stage_key
        job["error"] = None
        job["stages"][stage_key] = "running"
        self._save_job(job)

        async def _runner() -> None:
            async with self._lock_for(job_id):
                try:
                    await coro
                except Exception as exc:
                    self.append_log(job_id, f"[ERROR] {stage_key} failed: {exc}")
                    cur = self._load_raw_job(job_id)
                    cur["status"] = "error"
                    cur["active_stage"] = None
                    cur["error"] = str(exc)
                    cur["stages"][stage_key] = "error"
                    self._save_job(cur)

        task = asyncio.create_task(_runner())
        self._tasks[job_id] = task
        return self.get_job(job_id)

    async def _run_script(
        self,
        job_id: str,
        script_name: str,
        args: list[str],
        allowed_exit_codes: set[int] | None = None,
    ) -> tuple[int, list[str]]:
        script_path = SCRIPTS_DIR / script_name
        if not script_path.exists():
            raise FileNotFoundError(f"recap-skill script not found: {script_path}")

        env = os.environ.copy()
        env["PYTHONUTF8"] = "1"
        env["PYTHONIOENCODING"] = "utf-8"

        cmd = [PYTHON_EXE, "-u", str(script_path), *args]
        self.append_log(job_id, f"$ python {script_name} " + " ".join(args))

        proc = await asyncio.create_subprocess_exec(
            *cmd,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
            env=env,
        )

        lines: list[str] = []
        assert proc.stdout is not None
        while True:
            raw = await proc.stdout.readline()
            if not raw:
                break
            line = raw.decode("utf-8", errors="replace").rstrip("\r\n")
            lines.append(line)
            self.append_log(job_id, line)

        rc = await proc.wait()
        ok_codes = allowed_exit_codes or {0}
        if rc not in ok_codes:
            tail = "\n".join(lines[-8:])
            raise RuntimeError(f"{script_name} exited with code {rc}.\n{tail}")
        return rc, lines

    # --- Stage 1: Video Analysis & Language Detection ---
    def start_stage1(
        self,
        job_id: str,
        whisper_model: str = "small",
        device: str = "cpu",
        max_keyframes: int = 12,
        skip_asr: bool = False,
    ) -> dict[str, Any]:
        job = self._load_raw_job(job_id)
        video_path = Path(job["video_path"])
        if not video_path.exists():
            raise FileNotFoundError(f"Source video missing: {video_path}")

        job["settings"]["whisper_model"] = whisper_model
        self._save_job(job)

        async def _work() -> None:
            args = [
                "--video",
                str(video_path),
                "--work-dir",
                str(self.job_dir(job_id)),
                "--whisper-model",
                whisper_model,
                "--device",
                device,
                "--max-keyframes",
                str(max_keyframes),
            ]
            if skip_asr:
                args.append("--skip-asr")
            await self._run_script(job_id, "analyze_video.py", args)

            cur = self._load_raw_job(job_id)
            cur["status"] = "idle"
            cur["active_stage"] = None
            cur["stages"]["stage1"] = "done"
            self._save_job(cur)
            self.append_log(job_id, "[Stage 1] Completed video analysis and language detection.")

        return self._start_background(job_id, "stage1", _work())

    # --- Stage 2: Burmese Recap Translation ---
    def start_stage2_gemini(
        self,
        job_id: str,
        voice: str = "my-MM-NilarNeural",
        model: str | None = None,
        api_key: str | None = None,
        include_keyframes: bool = True,
        custom_instructions: str = "",
    ) -> dict[str, Any]:
        jdir = self.job_dir(job_id)
        transcript_file = jdir / "transcript.json"
        if not transcript_file.exists():
            raise RuntimeError("Stage 1 must complete before Stage 2 (transcript.json missing).")

        job = self._load_raw_job(job_id)
        job["settings"]["voice"] = voice
        self._save_job(job)

        async def _work() -> None:
            transcript = json.loads(transcript_file.read_text(encoding="utf-8"))
            normalized, _ = await translate_transcript_with_gemini(
                transcript=transcript,
                work_dir=jdir,
                voice=voice,
                model=model,
                api_key=api_key,
                include_keyframes=include_keyframes,
                custom_instructions=custom_instructions,
                log_cb=lambda msg: self.append_log(job_id, msg),
            )
            script_file = jdir / "recap_script.json"
            script_file.write_text(
                json.dumps(normalized, indent=2, ensure_ascii=False), encoding="utf-8"
            )
            cur = self._load_raw_job(job_id)
            cur["status"] = "idle"
            cur["active_stage"] = None
            cur["stages"]["stage2"] = "done"
            # Downstream stages need re-running when script changes
            for downstream in ("stage3", "stage4", "stage6"):
                if cur["stages"][downstream] == "done":
                    cur["stages"][downstream] = "stale"
            self._save_job(cur)
            self.append_log(job_id, "[Stage 2] Saved recap_script.json.")

        return self._start_background(job_id, "stage2", _work())

    def save_stage2_script(self, job_id: str, script_data: dict[str, Any]) -> tuple[dict[str, Any], list[str]]:
        if self.is_running(job_id):
            raise RuntimeError("Cannot edit script while a stage is running.")
        job = self._load_raw_job(job_id)
        jdir = self.job_dir(job_id)
        normalized, warnings = validate_and_normalize_script(
            script_data, default_video_path=job["video_path"]
        )
        script_file = jdir / "recap_script.json"
        script_file.write_text(
            json.dumps(normalized, indent=2, ensure_ascii=False), encoding="utf-8"
        )
        job["settings"]["voice"] = normalized.get("voice", job["settings"]["voice"])
        job["stages"]["stage2"] = "done"
        for downstream in ("stage3", "stage4", "stage6"):
            if job["stages"][downstream] == "done":
                job["stages"][downstream] = "stale"
        self._save_job(job)
        self.append_log(
            job_id,
            f"[Stage 2] Saved edited Burmese script ({len(normalized['segments'])} segments).",
        )
        return normalized, warnings

    # --- Stage 3: Burmese Voiceover Synthesis ---
    def start_stage3(
        self,
        job_id: str,
        voice: str = "my-MM-NilarNeural",
        base_rate: int = 4,
        max_rate: int = 30,
        max_atempo: float = 1.28,
        force: bool = False,
    ) -> dict[str, Any]:
        jdir = self.job_dir(job_id)
        script_file = jdir / "recap_script.json"
        if not script_file.exists():
            raise RuntimeError("Stage 2 must complete before Stage 3 (recap_script.json missing).")

        job = self._load_raw_job(job_id)
        prev_voice = job["settings"].get("voice")
        voice_changed = prev_voice and prev_voice != voice
        job["settings"]["voice"] = voice
        self._save_job(job)

        async def _work() -> None:
            clips_dir = jdir / "clips"
            manifest_out = jdir / "voiceover_manifest.json"
            args = [
                "--script",
                str(script_file),
                "--out-dir",
                str(clips_dir),
                "--manifest-out",
                str(manifest_out),
                "--voice",
                voice,
                "--base-rate",
                str(base_rate),
                "--max-rate",
                str(max_rate),
                "--max-atempo",
                str(max_atempo),
            ]
            if force or voice_changed:
                args.append("--force")

            rc, _ = await self._run_script(
                job_id, "synthesize_voiceover.py", args, allowed_exit_codes={0, 2}
            )
            cur = self._load_raw_job(job_id)
            cur["status"] = "idle"
            cur["active_stage"] = None
            cur["stages"]["stage3"] = "done" if rc == 0 else "warning"
            for downstream in ("stage4", "stage6"):
                if cur["stages"][downstream] == "done":
                    cur["stages"][downstream] = "stale"
            self._save_job(cur)
            if rc == 0:
                self.append_log(job_id, "[Stage 3] All voiceover clips synthesized cleanly (0 overflows).")
            else:
                self.append_log(
                    job_id,
                    "[Stage 3][WARN] Voiceover completed with overflowing segments. "
                    "Tighten flagged lines in Stage 2 and re-synthesize, or proceed carefully.",
                )

        return self._start_background(job_id, "stage3", _work())

    # --- Stage 4: Chronological Audio Sync & Vocal Removal ---
    def start_stage4(
        self,
        job_id: str,
        bg_mode: str = "remove_vocals",
        bg_volume: float = 0.32,
        bg_idle_volume: float = 0.62,
        vo_gain: float = 1.05,
    ) -> dict[str, Any]:
        jdir = self.job_dir(job_id)
        manifest_file = jdir / "voiceover_manifest.json"
        if not manifest_file.exists():
            raise RuntimeError("Stage 3 must complete before Stage 4 (voiceover_manifest.json missing).")

        job = self._load_raw_job(job_id)
        job["settings"]["bg_mode"] = bg_mode
        job["settings"]["bg_volume"] = bg_volume
        job["settings"]["bg_idle_volume"] = bg_idle_volume
        self._save_job(job)

        async def _work() -> None:
            audio_out = jdir / "audio_final.wav"
            inst_wav = jdir / "bg_instrumental.wav"
            args = [
                "--video",
                str(job["video_path"]),
                "--manifest",
                str(manifest_file),
                "--out",
                str(audio_out),
                "--bg-volume",
                str(bg_volume),
                "--bg-idle-volume",
                str(bg_idle_volume),
                "--vo-gain",
                str(vo_gain),
            ]
            if bg_mode == "mute_bg":
                args.append("--mute-bg")
            elif bg_mode == "keep_original_bg":
                args.append("--keep-original-bg")
            elif inst_wav.exists() and inst_wav.stat().st_size > 4096:
                args.extend(["--bg-source", str(inst_wav)])
                self.append_log(job_id, "[Stage 4] Reusing existing vocal-removed instrumental track.")

            await self._run_script(job_id, "sync_audio.py", args)

            cur = self._load_raw_job(job_id)
            cur["status"] = "idle"
            cur["active_stage"] = None
            cur["stages"]["stage4"] = "done"
            if cur["stages"]["stage6"] == "done":
                cur["stages"]["stage6"] = "stale"
            self._save_job(cur)
            self.append_log(job_id, "[Stage 4] Synchronized audio_final.wav ready. Confirm Stage 5 options before rendering.")

        return self._start_background(job_id, "stage4", _work())

    # --- Stage 5: Subtitle Consent Gate & Blur Preview ---
    async def generate_blur_preview(
        self,
        job_id: str,
        blur_box: str | None = None,
        blur_sigma: int = 18,
    ) -> dict[str, Any]:
        if self.is_running(job_id):
            raise RuntimeError("Wait for the active pipeline stage to finish first.")

        job = self._load_raw_job(job_id)
        jdir = self.job_dir(job_id)
        preview_path = jdir / "preview_blur.jpg"
        dummy_audio = jdir / "audio_final.wav"
        dummy_manifest = jdir / "voiceover_manifest.json"
        dummy_out = OUTPUT_DIR / f"{job_id}_burmese_recap.mp4"

        args = [
            "--video",
            str(job["video_path"]),
            "--audio",
            str(dummy_audio),
            "--manifest",
            str(dummy_manifest),
            "--out",
            str(dummy_out),
            "--blur-subtitles",
            "yes",
            "--blur-sigma",
            str(blur_sigma),
            "--preview-blur",
            str(preview_path),
        ]
        if blur_box and blur_box.strip():
            args.extend(["--blur-box", blur_box.strip()])

        _, lines = await self._run_script(job_id, "render_recap.py", args)

        detected_box: list[int] | None = None
        for line in lines:
            m = BOX_LOG_RE.search(line)
            if m:
                detected_box = [int(m.group(i)) for i in range(1, 5)]

        cur = self._load_raw_job(job_id)
        if detected_box:
            cur["settings"]["blur_box"] = ",".join(str(v) for v in detected_box)
        cur["settings"]["blur_sigma"] = blur_sigma
        self._save_job(cur)

        return {
            "blur_box": detected_box,
            "blur_box_str": ",".join(str(v) for v in detected_box) if detected_box else blur_box,
            "preview_url": f"/api/jobs/{job_id}/blur-preview?t={int(datetime.now().timestamp())}",
        }

    # --- Stage 6: Conditional Rendering & MP4 Export ---
    def start_stage6(
        self,
        job_id: str,
        blur_subtitles: bool,
        add_burmese_subtitles: bool,
        blur_box: str | None = None,
        blur_sigma: int = 18,
        font_name: str | None = None,
    ) -> dict[str, Any]:
        jdir = self.job_dir(job_id)
        audio_final = jdir / "audio_final.wav"
        manifest_file = jdir / "voiceover_manifest.json"
        if not audio_final.exists() or not manifest_file.exists():
            raise RuntimeError("Stages 3 and 4 must complete before Stage 6 rendering.")

        job = self._load_raw_job(job_id)
        job["settings"]["blur_subtitles"] = blur_subtitles
        job["settings"]["add_burmese_subtitles"] = add_burmese_subtitles
        job["settings"]["blur_box"] = blur_box.strip() if blur_box else None
        job["settings"]["blur_sigma"] = blur_sigma
        job["stages"]["stage5"] = "done"
        self._save_job(job)

        out_mp4 = OUTPUT_DIR / f"{job_id}_burmese_recap.mp4"
        verify_dir = jdir / "verify_frames"

        async def _work() -> None:
            args = [
                "--video",
                str(job["video_path"]),
                "--audio",
                str(audio_final),
                "--manifest",
                str(manifest_file),
                "--out",
                str(out_mp4),
                "--blur-subtitles",
                "yes" if blur_subtitles else "no",
                "--add-burmese-subtitles",
                "yes" if add_burmese_subtitles else "no",
                "--blur-sigma",
                str(blur_sigma),
                "--verify-frames",
                str(verify_dir),
            ]
            if blur_subtitles and blur_box and blur_box.strip():
                args.extend(["--blur-box", blur_box.strip()])
            if font_name and font_name.strip():
                args.extend(["--font-name", font_name.strip()])

            await self._run_script(job_id, "render_recap.py", args)

            cur = self._load_raw_job(job_id)
            cur["status"] = "done"
            cur["active_stage"] = None
            cur["output_path"] = str(out_mp4.resolve())
            cur["stages"]["stage6"] = "done"
            self._save_job(cur)
            self.append_log(job_id, f"[Stage 6] Final Burmese recap MP4 ready: {out_mp4.name}")

        return self._start_background(job_id, "stage6", _work())


job_manager = JobManager()
