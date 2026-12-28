# syntax=docker/dockerfile:1.7
# Multi-stage build: dependencies in a builder, slim runtime image for the API.

FROM python:3.13-slim AS builder
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1
WORKDIR /app
RUN apt-get update \
    && apt-get install -y --no-install-recommends build-essential libpq-dev \
    && rm -rf /var/lib/apt/lists/*
COPY requirements.txt .
RUN pip install --prefix=/install -r requirements.txt

FROM python:3.13-slim AS runtime
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PATH="/usr/local/bin:${PATH}"
WORKDIR /app
# /data: upload folders owned by the app user, so new Docker volumes mounted there are writable.
RUN apt-get update \
    && apt-get install -y --no-install-recommends libpq5 curl \
    && rm -rf /var/lib/apt/lists/* \
    && useradd --create-home --shell /bin/bash app \
    && mkdir -p /data/media /data/private && chown -R app:app /data
COPY --from=builder /install /usr/local
COPY --chown=app:app . /app
# Pre-collect static assets so Django admin works under DEBUG=False without
# requiring an extra release step. SECRET_KEY is only needed to import settings.
RUN SECRET_KEY=build-time DEBUG=True python manage.py collectstatic --noinput
USER app
EXPOSE 8000
# Readiness probe — load balancers should hit /health/ready/, but a curl-based
# HEALTHCHECK lets `docker ps` and orchestrators see container health.
HEALTHCHECK --interval=30s --timeout=5s --start-period=15s --retries=3 \
    CMD curl -fsS http://127.0.0.1:8000/health/live/ || exit 1
CMD ["gunicorn", "vrcrides.wsgi:application", \
     "--bind", "0.0.0.0:8000", \
     "--workers", "3", \
     "--threads", "2", \
     "--timeout", "60", \
     "--access-logfile", "-", \
     "--error-logfile", "-"]
