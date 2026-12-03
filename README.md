---
title: Movie Recap Studio
emoji: 🎬
colorFrom: yellow
colorTo: red
sdk: docker
app_port: 7860
pinned: false
---

# Recap-Videos Studio (`recap-skill`)

Cloud-ready web application and CLI workspace for generating Burmese-language video recaps powered by the 6-stage `recap-skill` pipeline in `.agents/skills/recap-skill/`.

## Features

- **Stage 1 — Video Analysis & Language Detection:** Upload videos in the browser (or select from `input/`) and run `analyze_video.py` (`faster-whisper` + visual keyframes).
- **Stage 2 — Burmese Recap Translation & Interactive Editor:**
  - Auto-translate via **Gemini API** using `burmese-recap-style.md` and `pipeline-schemas.md` (with optional keyframe visual context).
  - **No-API-Key fallback:** Copy the full `recap-skill` prompt with one click and paste back `recap_script.json`.
  - Edit timestamps, Myanmar Unicode narration, and 1–2 line subtitles directly in the browser.
- **Stage 3 — Burmese Voiceover Synthesis:** Generate paced Edge-TTS narration (`my-MM-NilarNeural` / `my-MM-ThihaNeural`) and preview clips in the browser.
- **Stage 4 — Chronological Audio Sync & Vocal Removal:** Strip original spoken dialogue via UVR MDX-Net while keeping BGM & SFX (or mute background cleanly) and preview `audio_final.wav`.
- **Stage 5 — Mandatory Subtitle Consent Gate:** Explicit confirmation toggles for *Blur existing subtitles?* (with live `preview_blur.jpg` & blur-box calibration) and *Add Burmese subtitles?*.
- **Stage 6 — Conditional Rendering & MP4 Export:** Stream, inspect verification frames, and download the finished MP4.

## Project Structure

```text
Recap-Videos/
├── .agents/skills/recap-skill/   # 6-stage pipeline scripts & Burmese style references
├── web/
│   ├── app.py                    # FastAPI REST API + SSE live logs + static UI
│   ├── jobs.py                   # Persistent job manager & subprocess runner
│   ├── translator.py             # Stage 2 Gemini API + copy-prompt builder
│   ├── config.py                 # Env-driven cloud settings
│   └── static/                   # Single-page Web UI (HTML/CSS/JS)
├── run_web.py                    # One-command local launcher
├── Dockerfile                    # Cloud/container deployment image
├── docker-compose.yml            # VPS / Docker Compose deployment stack
├── .env.example                  # Configuration template
├── input/                        # Optional local source videos
├── models/                       # UVR vocal removal ONNX model cache
├── work/                         # Per-job intermediate files & job.json state
└── output/                       # Rendered Burmese recap MP4 exports
```

## Quick Start (Local)

1. Copy `.env.example` to `.env` and optionally add your `GEMINI_API_KEY`.
2. Activate `.venv` and ensure dependencies are installed:
   ```powershell
   .\.venv\Scripts\Activate.ps1
   pip install -r requirements.txt
   ```
3. Launch the web studio:
   ```powershell
   python run_web.py
   ```
4. Open **http://localhost:8000** in your browser.

## Deploying to GitHub + Vercel + Cloud Backend

> **Why split Frontend (Vercel) + Backend (Docker)?**
> Vercel serverless functions enforce a 4.5 MB request body limit, 250 MB bundle limit, and ephemeral storage — so heavy video uploads, Whisper ASR, UVR vocal removal, and FFmpeg MP4 rendering cannot run inside Vercel Functions directly. The cleanest setup hosts the **Web UI on Vercel** and the **Python/FFmpeg Docker backend on Railway, Render, Fly.io, or a VPS** — both auto-deploying from the same GitHub repository.

### 1. Push to GitHub
```bash
git remote add origin https://github.com/<your-username>/<your-repo>.git
git branch -M main
git push -u origin main
```

### 2. Deploy the Frontend on Vercel
1. Go to **vercel.com → Add New Project → Import your GitHub repo**.
2. Keep the default settings — `vercel.json` automatically deploys `web/static` with zero build step.
3. Click **Deploy**.

### 3. Deploy the Docker Backend (Railway / Render / Fly.io / VPS)
1. Create a new service from the **same GitHub repo** using the included `Dockerfile` (at least **4 vCPU & 4–8 GB RAM** recommended; set `WHISPER_DEVICE=cuda` if on GPU).
2. Set environment variables:
   - `GEMINI_API_KEY`: Enables one-click Stage 2 Burmese translation.
   - `APP_ACCESS_TOKEN`: Protects uploads and API endpoints on public URLs.
   - `ALLOWED_ORIGINS`: Your Vercel URL (e.g. `https://your-app.vercel.app`) or `*`.
   - `WHISPER_MODEL`: `small` (default) or `base` for faster CPU processing.
   - `MAX_UPLOAD_MB`: Maximum uploaded video size (default `1024`).
3. Copy your deployed backend HTTPS URL, open your Vercel site, click **⚙ Backend** in the top bar, paste the URL (and optional access token), and click **Save & Connect**.

### Docker Compose (Self-Hosted VPS / VM)

```bash
cp .env.example .env
# Edit .env: set GEMINI_API_KEY and APP_ACCESS_TOKEN (recommended for public servers)
docker compose up -d --build
```
