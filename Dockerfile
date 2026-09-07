# syntax=docker/dockerfile:1

# GlavaNet CRM - single image, runs server.py under a non-root user.
# Playwright/Chromium is baked in so vendor scrapers work out of the box.

FROM python:3.11-slim AS base

# --- System deps ---
# Playwright's Chromium needs a pile of shared libs. Rather than guessing
# the list, we let `playwright install --with-deps` handle it below, but
# we still need curl (healthcheck) and the base build tools for any
# pip packages that compile from source.
RUN apt-get update && apt-get install -y --no-install-recommends \
        curl \
        build-essential \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

# --- Python deps (cached layer: only reinstalls if requirements.txt changes) ---
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# --- Playwright browser + its OS-level dependencies ---
# --with-deps pulls in the same shared libs apt-get would, scoped to
# exactly what Chromium needs for this Playwright version.
RUN playwright install --with-deps chromium

# --- App code ---
COPY . .

# --- Non-root user ---
# The app writes to DATA_DIR at runtime; that directory is a mounted
# volume owned by this uid, set up in the entrypoint below.
RUN useradd --create-home --uid 1000 --shell /bin/bash appuser \
    && chown -R appuser:appuser /app

# --- Runtime data lives here inside the container ---
# Mapped to a host bind-mount via docker-compose so your existing
# backup.sh can operate on it directly from the host.
# CRM_DATA_DIR is the actual variable server.py reads (see env_loader.py /
# server.py) — CRM_DB_PATH, CRM_CATALOGS_DIR, CATALOG_STAGING_DIR, and
# SCRAPE_LOG_DIR all default relative to it, so setting just this one
# var is enough.
ENV CRM_DATA_DIR=/data
RUN mkdir -p /data && chown -R appuser:appuser /data
VOLUME ["/data"]

ENV PORT=5000
EXPOSE 5000

USER appuser

HEALTHCHECK --interval=30s --timeout=5s --start-period=15s --retries=3 \
    CMD curl -fsS "http://localhost:${PORT}/api/settings" || exit 1

# Use exec form so signals (SIGTERM on `docker stop`) reach Python directly
# instead of being swallowed by a shell.
CMD ["python", "server.py"]
