# Cloud-ready container for Recap-Videos Studio (powered by recap-skill)
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONUTF8=1 \
    HOST=0.0.0.0 \
    PORT=8000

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

WORKDIR /app

COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt

# Copy recap-skill and web application
COPY .agents ./.agents
COPY web ./web
COPY run_web.py ./

# Runtime storage directories (mount persistent volumes in cloud/VPS deployments)
RUN mkdir -p /app/input /app/work /app/output /app/models

EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=10s --start-period=20s --retries=3 \
  CMD curl -fsS "http://127.0.0.1:${PORT:-8000}/api/health" || exit 1

CMD ["sh", "-c", "uvicorn web.app:app --host 0.0.0.0 --port ${PORT:-8000} --proxy-headers --forwarded-allow-ips='*'"]
