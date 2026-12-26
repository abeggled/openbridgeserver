# ---------------------------------------------------------------------------
# open bridge server — Multi-Stage Dockerfile (3 stages)
# Stage 1 (node-builder):   npm ci + vite/vitepress build → gui_dist/ + frontend_dist/ + help_dist/
# Stage 2 (py-builder):     pip install Python deps
# Stage 3 (runtime):        python:3.14-slim, copies all artefacts
#
# Target: Linux x86_64 and ARM64 (Cortex-A72 / Raspberry Pi 4)
# ---------------------------------------------------------------------------

# ── Stage 1: build Vue Admin-GUI + Visu-Frontend + Help site ────────────────
FROM node:26-slim AS node-builder
ARG VITE_INSTANCE_NAME=
ARG VITE_INSTANCE_COLOR=amber
ENV VITE_INSTANCE_NAME=${VITE_INSTANCE_NAME}
ENV VITE_INSTANCE_COLOR=${VITE_INSTANCE_COLOR}

# Admin-GUI (gui/ → ../gui_dist)
WORKDIR /gui-src
COPY gui/package.json gui/package-lock.json ./
RUN npm ci --prefer-offline
COPY gui/ ./
RUN npm run build
# Output: /gui_dist

# Visu-Frontend (frontend/ → ../frontend_dist)
WORKDIR /visu-src
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci --prefer-offline
COPY frontend/ ./
RUN npm run build
# Output: /frontend_dist

# Help site (help/ → ../help_dist)
WORKDIR /help-src
COPY help/package.json help/package-lock.json ./
RUN npm ci --prefer-offline
COPY help/ ./
RUN npm run build
# Output: /help_dist


# ── Stage 2: Python dependency builder ─────────────────────────────────────
FROM python:3.14-slim AS py-builder

WORKDIR /build

RUN apt-get update && apt-get install -y --no-install-recommends \
        gcc \
        libffi-dev \
        libssl-dev \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.txt .
RUN pip install --no-cache-dir --prefix=/install -r requirements.txt


# ── Stage 3: runtime image ──────────────────────────────────────────────────
FROM python:3.14-slim AS runtime

# Version stamp — passed via --build-arg OBS_VERSION=<ver> by CI and build-local.sh.
# Falls back to "dev-version" so plain `docker build .` still works.
ARG OBS_VERSION=dev-version

LABEL org.opencontainers.image.title="open bridge server" \
      org.opencontainers.image.description="Open-Source Multiprotocol Server for Building Automation" \
      org.opencontainers.image.licenses="MIT"

RUN apt-get update && apt-get install -y --no-install-recommends \
        iputils-ping \
    && rm -rf /var/lib/apt/lists/*

# Python packages from builder
COPY --from=py-builder /install /usr/local

# Application source
WORKDIR /app
COPY obs/ ./obs/
COPY scripts/obs-admin /usr/local/bin/obs-admin
COPY docker-entrypoint.sh /usr/local/bin/docker-entrypoint.sh
RUN chmod +x /usr/local/bin/obs-admin /usr/local/bin/docker-entrypoint.sh
# Stamp the version into the image without touching the working tree
RUN echo "$OBS_VERSION" > ./obs/version

# Built Admin-GUI (served by FastAPI from /app/gui_dist)
COPY --from=node-builder /gui_dist ./gui_dist/

# Built Visu SPA (served by FastAPI from /app/frontend_dist under /visu/)
COPY --from=node-builder /frontend_dist ./frontend_dist/

# Built Help site (served by FastAPI from /app/help_dist under /help/)
COPY --from=node-builder /help_dist ./help_dist/

# Pre-create data directory — volume mount inherits this, preventing SQLite errors
RUN mkdir -p /data

# Data volume — DB files, ringbuffer disk, optional config.yaml
VOLUME ["/data"]

# Runtime defaults — overridable via env or mounted /data/config.yaml
ENV OBS_DATABASE__PATH=/data/obs.db \
    OBS_CONFIG=/data/config.yaml

# Tells OBS how it was installed (obs/core/platform_info.py)
ENV OBS_INSTALL_KIND=docker

EXPOSE 8080

# The entrypoint generates the per-instance JWT secret on first start and then
# execs whatever command it is given, so `docker compose run obs obs-admin ...`
# keeps working unchanged. (`docker exec` bypasses the entrypoint entirely —
# obs-admin needs no JWT secret, it only touches the SQLite file.)
ENTRYPOINT ["/usr/local/bin/docker-entrypoint.sh"]
CMD ["python", "-m", "obs"]
