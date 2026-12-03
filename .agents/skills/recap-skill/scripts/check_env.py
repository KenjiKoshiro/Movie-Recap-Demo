"""Pre-flight environment checker for recap-skill."""

from __future__ import annotations

import importlib.util
from pathlib import Path
import sys

from _media_utils import find_ffmpeg, find_ffprobe, find_myanmar_font


def check_module(name: str) -> bool:
    return importlib.util.find_spec(name) is not None


def main() -> int:
    print("=== recap-skill Environment Check ===")
    print(f"Python:  {sys.version.split()[0]} ({sys.executable})")

    ffmpeg = find_ffmpeg()
    ffprobe = find_ffprobe()
    font_family, font_path = find_myanmar_font()
    uvr_model = Path(__file__).resolve().parents[4] / "models" / "UVR-MDX-NET-Inst_HQ_3.onnx"

    checks = [
        ("ffmpeg", ffmpeg is not None, ffmpeg or "MISSING -> winget install Gyan.FFmpeg (or pip install imageio-ffmpeg)"),
        ("ffprobe", ffprobe is not None, ffprobe or "MISSING -> winget install Gyan.FFmpeg"),
        ("edge-tts", check_module("edge_tts"), "installed" if check_module("edge_tts") else "MISSING -> pip install edge-tts"),
        ("faster-whisper", check_module("faster_whisper"), "installed" if check_module("faster_whisper") else "MISSING -> pip install faster-whisper"),
        ("onnxruntime", check_module("onnxruntime"), "installed" if check_module("onnxruntime") else "MISSING -> pip install onnxruntime"),
        ("UVR Vocal Removal", uvr_model.exists(), str(uvr_model) if uvr_model.exists() else "Will auto-download on first Stage 4 run"),
        ("opencv-python", check_module("cv2"), "installed" if check_module("cv2") else "MISSING -> pip install opencv-python"),
        ("pillow", check_module("PIL"), "installed" if check_module("PIL") else "MISSING -> pip install pillow"),
        ("numpy", check_module("numpy"), "installed" if check_module("numpy") else "MISSING -> pip install numpy"),
        ("Myanmar Unicode Font", font_path is not None, f"{font_family} ({font_path})" if font_path else "MISSING -> install Pyidaungsu or Noto Sans Myanmar"),
    ]

    missing_required = False
    for label, ok, detail in checks:
        status = "OK" if ok else "MISSING"
        print(f"[{status:7}] {label:22} : {detail}")
        if not ok and label in {"ffmpeg", "edge-tts", "opencv-python", "numpy"}:
            missing_required = True

    if missing_required:
        print("\nSome core tools are missing. Install them via:")
        print("  pip install -r requirements.txt")
        print("  winget install Gyan.FFmpeg")
        return 1

    print("\nCore pipeline environment is ready.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
