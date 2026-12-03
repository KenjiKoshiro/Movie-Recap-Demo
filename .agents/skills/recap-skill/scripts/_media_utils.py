"""Shared media, font, and FFmpeg helpers for recap-skill."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path
from typing import Any


def find_ffmpeg() -> str | None:
    """Resolve ffmpeg from PATH or imageio-ffmpeg fallback."""
    path = shutil.which("ffmpeg")
    if path:
        return path
    try:
        import imageio_ffmpeg  # type: ignore

        return imageio_ffmpeg.get_ffmpeg_exe()
    except Exception:
        return None


def find_ffprobe() -> str | None:
    """Resolve ffprobe from PATH or alongside ffmpeg."""
    path = shutil.which("ffprobe")
    if path:
        return path
    ffmpeg = find_ffmpeg()
    if ffmpeg:
        sibling = Path(ffmpeg).with_name(
            "ffprobe.exe" if os.name == "nt" else "ffprobe"
        )
        if sibling.exists():
            return str(sibling)
    return None


def find_myanmar_font() -> tuple[str, str | None]:
    """Return (font_family_name, font_file_path) for an installed Myanmar Unicode font."""
    candidates: list[tuple[str, list[str]]] = [
        (
            "Pyidaungsu",
            [
                r"C:\Windows\Fonts\Pyidaungsu-Regular.ttf",
                r"C:\Windows\Fonts\Pyidaungsu.ttf",
                str(Path.home() / r"AppData\Local\Microsoft\Windows\Fonts\Pyidaungsu-Regular.ttf"),
            ],
        ),
        (
            "Noto Sans Myanmar",
            [
                r"C:\Windows\Fonts\NotoSansMyanmar-Regular.ttf",
                str(Path.home() / r"AppData\Local\Microsoft\Windows\Fonts\NotoSansMyanmar-Regular.ttf"),
                "/usr/share/fonts/truetype/noto/NotoSansMyanmar-Regular.ttf",
            ],
        ),
        (
            "Myanmar Text",
            [
                r"C:\Windows\Fonts\mmrtext.ttf",
                r"C:\Windows\Fonts\mmrtextb.ttf",
            ],
        ),
    ]
    for family, paths in candidates:
        for p in paths:
            if Path(p).exists():
                return family, p
    return "Myanmar Text", None


def run_cmd(cmd: list[str], capture: bool = True) -> subprocess.CompletedProcess[str]:
    """Run a subprocess command cleanly with UTF-8 output."""
    return subprocess.run(
        cmd,
        check=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        capture_output=capture,
    )


def probe_media(media_path: str | Path) -> dict[str, Any]:
    """Probe media duration, video dimensions, fps, and audio presence."""
    media_str = str(media_path)
    ffprobe = find_ffprobe()
    if ffprobe:
        proc = run_cmd(
            [
                ffprobe,
                "-v",
                "error",
                "-print_format",
                "json",
                "-show_format",
                "-show_streams",
                media_str,
            ]
        )
        data = json.loads(proc.stdout)
        fmt = data.get("format", {})
        streams = data.get("streams", [])
        v_stream = next((s for s in streams if s.get("codec_type") == "video"), None)
        a_stream = next((s for s in streams if s.get("codec_type") == "audio"), None)

        fps = 30.0
        if v_stream:
            rate = v_stream.get("avg_frame_rate") or v_stream.get("r_frame_rate") or "30/1"
            if "/" in rate:
                num, den = rate.split("/", 1)
                if float(den) > 0:
                    fps = float(num) / float(den)
            else:
                fps = float(rate)

        duration = float(fmt.get("duration") or (v_stream or a_stream or {}).get("duration") or 0.0)
        return {
            "path": media_str,
            "duration": round(duration, 3),
            "width": int(v_stream["width"]) if v_stream else 0,
            "height": int(v_stream["height"]) if v_stream else 0,
            "fps": round(fps, 3),
            "has_video": v_stream is not None,
            "has_audio": a_stream is not None,
            "audio_sample_rate": int(a_stream.get("sample_rate", 48000)) if a_stream else 0,
        }

    # Fallback: use OpenCV for video metadata if ffprobe is missing
    import cv2  # type: ignore

    cap = cv2.VideoCapture(media_str)
    if not cap.isOpened():
        raise RuntimeError(f"Could not open media file: {media_str}")
    width = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH))
    height = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
    fps = float(cap.get(cv2.CAP_PROP_FPS)) or 30.0
    frames = float(cap.get(cv2.CAP_PROP_FRAME_COUNT))
    cap.release()
    duration = frames / fps if fps > 0 else 0.0
    return {
        "path": media_str,
        "duration": round(duration, 3),
        "width": width,
        "height": height,
        "fps": round(fps, 3),
        "has_video": width > 0 and height > 0,
        "has_audio": True,
        "audio_sample_rate": 48000,
    }


def probe_wav_duration(wav_path: str | Path) -> float:
    """Measure exact duration of a PCM WAV file using stdlib wave."""
    import wave

    with wave.open(str(wav_path), "rb") as wf:
        frames = wf.getnframes()
        rate = wf.getframerate()
        return frames / float(rate) if rate > 0 else 0.0


def escape_ffmpeg_filter_path(path: str | Path) -> str:
    """Escape a file path for FFmpeg filter arguments (Windows-safe)."""
    p = str(Path(path).resolve()).replace("\\", "/")
    p = p.replace(":", r"\:")
    p = p.replace("'", r"\'")
    return p


def format_ass_time(seconds: float) -> str:
    """Format seconds as H:MM:SS.cs for ASS subtitles."""
    total_cs = max(0, int(round(seconds * 100)))
    cs = total_cs % 100
    total_s = total_cs // 100
    s = total_s % 60
    total_m = total_s // 60
    m = total_m % 60
    h = total_m // 60
    return f"{h}:{m:02d}:{s:02d}.{cs:02d}"
