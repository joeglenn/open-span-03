# Development and test image for the backend: Python, uv, ffmpeg (the same LGPL build
# as the API image, so tests run against the binary that ships).
# Dependencies come from backend/uv.lock; the source is bind-mounted at /src.
# Target "base" has no dependencies and is what `./x lock` uses to write uv.lock.
ARG UV_IMAGE=ghcr.io/astral-sh/uv:0.13.13
ARG PYTHON_IMAGE=python:3.15.2-slim-trixie

FROM ${UV_IMAGE} AS uv

# FFmpeg, LGPL-2.1-or-later, built from source (deploy/ffmpeg/build.sh). This stage
# depends only on the base image and deploy/ffmpeg, so it stays cached; it is identical
# in backend/Dockerfile and deploy/dev.Dockerfile, so the two images share its layers.
FROM ${PYTHON_IMAGE} AS ffmpeg
COPY deploy/ffmpeg/VERSION deploy/ffmpeg/SHA256 deploy/ffmpeg/ffmpeg-devel.asc deploy/ffmpeg/build.sh /tmp/ffmpeg/
RUN sh /tmp/ffmpeg/build.sh

FROM ${PYTHON_IMAGE} AS base

RUN apt-get update \
    && apt-get install -y --no-install-recommends libdav1d7 libgnutls30t64 \
    && rm -rf /var/lib/apt/lists/*
COPY --from=ffmpeg /opt/ffmpeg/bin/ffmpeg /opt/ffmpeg/bin/ffprobe /usr/local/bin/
COPY --from=ffmpeg /opt/ffmpeg/licenses/ /usr/share/licenses/ffmpeg/

COPY --from=uv /uv /uvx /usr/local/bin/

ENV UV_PROJECT_ENVIRONMENT=/opt/venv \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never \
    UV_CACHE_DIR=/tmp/uv-cache \
    VIRTUAL_ENV=/opt/venv \
    PATH=/opt/venv/bin:$PATH \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONPATH=/src/backend/src \
    HOME=/tmp

WORKDIR /src/backend

FROM base AS dev
COPY backend/pyproject.toml backend/uv.lock ./
RUN uv sync --locked --no-install-project --all-groups --all-extras \
    && rm -rf /tmp/uv-cache \
    && chmod -R a+rX /opt/venv
