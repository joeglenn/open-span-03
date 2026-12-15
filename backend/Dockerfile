# Production image of the API: `docker build -f backend/Dockerfile .` from the repo root.
# Written for the classic builder too (no heredocs, no cache mounts).
#
# - Dependencies come from backend/uv.lock (uv sync --locked --no-dev --extra webcams):
#   the extra is yt-dlp (Unlicense), the optional link resolver for page links.
# - Runs as a non-root user (uid 10001 unless the compose file says otherwise).
# - Start: database migrations, then uvicorn (see deploy/api-start.sh).
# - FFmpeg is a minimal LGPL-2.1-or-later build from source (stage ffmpeg). Open-Span-03
#   runs it as a separate program and does not link to it; see docs/licenses.md.
ARG UV_IMAGE=ghcr.io/astral-sh/uv:0.13.13
ARG PYTHON_IMAGE=python:3.15.2-slim-trixie

FROM ${UV_IMAGE} AS uv

# FFmpeg, LGPL-2.1-or-later, built from source (deploy/ffmpeg/build.sh). This stage
# depends only on the base image and deploy/ffmpeg, so it stays cached; it is identical
# in backend/Dockerfile and deploy/dev.Dockerfile, so the two images share its layers.
FROM ${PYTHON_IMAGE} AS ffmpeg
COPY deploy/ffmpeg/VERSION deploy/ffmpeg/SHA256 deploy/ffmpeg/ffmpeg-devel.asc deploy/ffmpeg/build.sh /tmp/ffmpeg/
RUN sh /tmp/ffmpeg/build.sh

FROM ${PYTHON_IMAGE} AS build
COPY --from=uv /uv /usr/local/bin/uv
ENV UV_PROJECT_ENVIRONMENT=/opt/venv \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never \
    UV_COMPILE_BYTECODE=1 \
    UV_NO_CACHE=1
WORKDIR /app
COPY backend/pyproject.toml backend/uv.lock ./
RUN uv sync --locked --no-dev --extra webcams --no-install-project
COPY backend/src ./src
RUN uv sync --locked --no-dev --extra webcams

FROM ${PYTHON_IMAGE} AS runtime
RUN apt-get update \
    && apt-get install -y --no-install-recommends libdav1d7 libgnutls30t64 \
    && rm -rf /var/lib/apt/lists/* \
    && groupadd --system --gid 10001 openspan03 \
    && useradd --system --uid 10001 --gid openspan03 --no-create-home --home-dir /nonexistent \
        --shell /usr/sbin/nologin openspan03 \
    && mkdir -p /data \
    && chown openspan03:openspan03 /data
ENV VIRTUAL_ENV=/opt/venv \
    PATH=/opt/venv/bin:$PATH \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    OPENSPAN03_DATA_DIR=/data
WORKDIR /app
COPY --from=build /opt/venv /opt/venv
COPY backend/alembic.ini ./alembic.ini
COPY backend/src ./src
COPY deploy/api-start.sh /usr/local/bin/openspan03-api-start
COPY deploy/log-config.json ./log-config.json
COPY demos/manifest.json demos/webcams.json demos/ATTRIBUTIONS.md ./demos/
COPY LICENSE NOTICE /usr/share/doc/openspan03/
COPY --from=ffmpeg /opt/ffmpeg/bin/ffmpeg /opt/ffmpeg/bin/ffprobe /usr/local/bin/
COPY --from=ffmpeg /opt/ffmpeg/licenses/ /usr/share/licenses/ffmpeg/
RUN python -m compileall -q /app/src \
    && chmod 0755 /usr/local/bin/openspan03-api-start \
    && python -c "import openspan03.api.app" \
    && ffmpeg -hide_banner -version >/dev/null
USER 10001:10001
EXPOSE 8000
HEALTHCHECK --interval=10s --timeout=3s --start-period=60s --retries=3 \
    CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/healthz', timeout=2)"]
CMD ["openspan03-api-start"]
