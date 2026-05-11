# ATLAS Financiero · Cloud Run image
FROM python:3.11-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1

WORKDIR /app

# Install dependencies first for layer caching
COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt

# Copy application
COPY atlas/ ./atlas/
COPY bot/ ./bot/

# Cloud Run injects $PORT at runtime. We bind to it via Procfile/gunicorn.
ENV PORT=8080
EXPOSE 8080

# Concurrency=1 is enforced at the Cloud Run service level (see cloudbuild.yaml)
# to serialize all Sheet operations through a single instance.
CMD ["gunicorn", "--bind", ":8080", "--workers", "1", "--threads", "1", "--timeout", "60", "bot.server:app"]
