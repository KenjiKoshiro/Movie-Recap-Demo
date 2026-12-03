# Cloud-ready container for Recap-Videos Studio (Hugging Face Spaces, Railway, Render, VPS)
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONUTF8=1 \
    HOST=0.0.0.0 \
    PORT=7860 \
    HOME=/home/user \
    HF_HOME=/home/user/.cache/huggingface \
    XDG_CACHE_HOME=/home/user/.cache

# Install FFmpeg, Myanmar Unicode fonts (Noto Sans Myanmar for libass), and OpenCV runtime libs
RUN apt-get update && apt-get install -y --no-install-recommends \
    ffmpeg \
    fonts-noto-core \
    fontconfig \
    libgl1 \
    libglib2.0-0 \
    curl \
    && fc-cache -fv \
    && rm -rf /var/lib/apt/lists/*

# Non-root user (UID 1000) required by Hugging Face Docker Spaces
RUN useradd -m -u 1000 user

WORKDIR /app

COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt

# Copy recap-skill and web application
COPY .agents ./.agents
COPY web ./web
COPY run_web.py ./

# Create writable runtime directories owned by non-root user
RUN mkdir -p /app/input /app/work /app/output /app/models /home/user/.cache/huggingface \
    && chown -R user:user /app /home/user

USER user

EXPOSE 7860

HEALTHCHECK --interval=30s --timeout=10s --start-period=25s --retries=3 \
  CMD curl -fsS "http://127.0.0.1:${PORT:-7860}/api/health" || exit 1

CMD ["sh", "-c", "uvicorn web.app:app --host 0.0.0.0 --port ${PORT:-7860} --proxy-headers --forwarded-allow-ips='*'"]
