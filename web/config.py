"""Environment-driven configuration for the Recap-Videos web application."""

from __future__ import annotations

import os
import sys
from pathlib import Path

from dotenv import load_dotenv

PROJECT_ROOT = Path(__file__).resolve().parent.parent
load_dotenv(PROJECT_ROOT / ".env")

SKILL_DIR = Path(
    os.getenv("RECAP_SKILL_DIR", str(PROJECT_ROOT / ".agents" / "skills" / "recap-skill"))
).resolve()
SCRIPTS_DIR = SKILL_DIR / "scripts"
REFERENCES_DIR = SKILL_DIR / "references"

DATA_DIR = Path(os.getenv("RECAP_DATA_DIR", str(PROJECT_ROOT))).resolve()
INPUT_DIR = Path(os.getenv("RECAP_INPUT_DIR", str(DATA_DIR / "input"))).resolve()
WORK_DIR = Path(os.getenv("RECAP_WORK_DIR", str(DATA_DIR / "work"))).resolve()
OUTPUT_DIR = Path(os.getenv("RECAP_OUTPUT_DIR", str(DATA_DIR / "output"))).resolve()
MODELS_DIR = Path(os.getenv("RECAP_MODELS_DIR", str(PROJECT_ROOT / "models"))).resolve()

GEMINI_API_KEY = os.getenv("GEMINI_API_KEY", "").strip()
GEMINI_MODEL = os.getenv("GEMINI_MODEL", "gemini-2.5-flash").strip()

WHISPER_MODEL = os.getenv("WHISPER_MODEL", "small").strip()
WHISPER_DEVICE = os.getenv("WHISPER_DEVICE", "cpu").strip()

MAX_UPLOAD_MB = int(os.getenv("MAX_UPLOAD_MB", "1024"))
ALLOWED_ORIGINS = [
    origin.strip()
    for origin in os.getenv("ALLOWED_ORIGINS", "*").split(",")
    if origin.strip()
]
APP_ACCESS_TOKEN = os.getenv("APP_ACCESS_TOKEN", "").strip()

HOST = os.getenv("HOST", "0.0.0.0")
PORT = int(os.getenv("PORT", "8000"))
PYTHON_EXE = sys.executable

ALLOWED_VIDEO_EXTS = {".mp4", ".mkv", ".mov", ".webm", ".avi", ".m4v"}
AVAILABLE_VOICES = [
    {
        "id": "my-MM-NilarNeural",
        "name": "Nilar (Female — Recommended)",
        "gender": "Female",
        "locale": "my-MM",
    },
    {
        "id": "my-MM-ThihaNeural",
        "name": "Thiha (Male)",
        "gender": "Male",
        "locale": "my-MM",
    },
]


def ensure_directories() -> None:
    """Create runtime data directories if they do not exist."""
    for d in (INPUT_DIR, WORK_DIR, OUTPUT_DIR, MODELS_DIR):
        d.mkdir(parents=True, exist_ok=True)
