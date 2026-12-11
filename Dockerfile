# Production container for GenAI Pro Agent (GitHub Actions / GCP Cloud Run Job)
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    UV_LINK_MODE=copy \
    UV_COMPILE_BYTECODE=1

# System runtime dependencies (ffmpeg for video/animation encoding)
RUN apt-get update && apt-get install -y --no-install-recommends \
    ffmpeg \
    ca-certificates \
    && rm -rf /var/lib/apt/lists/*

# Install uv from official distroless binary image
COPY --from=ghcr.io/astral-sh/uv:latest /uv /uvx /usr/local/bin/

WORKDIR /app

# Install locked Python dependencies (+ GCP extras for Cloud Run Storage & Cloud Trace)
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev --extra gcp

# Headless Chromium for the animated HTML/SVG visual engine (shared path readable by non-root user)
ENV PLAYWRIGHT_BROWSERS_PATH=/ms-playwright
RUN uv run --no-sync playwright install --with-deps chromium \
    && rm -rf /var/lib/apt/lists/*

# Copy application source & static brand assets
COPY main.py reel_main.py ./
COPY src/ ./src/
COPY assets/ ./assets/
COPY data/ ./data/

# Run as non-root user for production/Cloud Run hardening
RUN useradd --create-home --shell /bin/bash appuser \
    && mkdir -p /app/drafts \
    && chown -R appuser:appuser /app

USER appuser

ENTRYPOINT ["uv", "run", "--no-sync", "python", "main.py"]
