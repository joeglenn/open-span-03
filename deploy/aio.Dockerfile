# All-in-one image: web (Caddy), API and PostgreSQL with pgvector in one container, for a
# single-host install with one `docker run`. The model servers stay outside (llama-server).
# The three-container stack (deploy/compose.yaml) is still the documented production setup;
# this image is assembled from the same API and web images, so nothing is built twice:
#
#   docker build -f backend/Dockerfile -t openspan03-api .
#   docker build -f frontend/Dockerfile -t openspan03-web .
#   docker build -f deploy/aio.Dockerfile -t openspan03-aio .
#
# (`./x aio` does the three builds.) Start and data layout: deploy/aio-start.sh, docs/aio.md.
ARG API_IMAGE=openspan03-api
ARG WEB_IMAGE=openspan03-web
ARG DB_IMAGE=pgvector/pgvector:1.0.0-pg17

FROM ${API_IMAGE} AS api
FROM ${WEB_IMAGE} AS web

# Same base as the compose stack's database (Debian trixie, like the API image), so the
# PostgreSQL and pgvector versions are the ones the migrations are tested against.
FROM ${DB_IMAGE}
# Runtime libraries of the API image: those of python:*-slim and the FFmpeg build's two.
RUN apt-get update \
    && apt-get install -y --no-install-recommends ca-certificates netbase tzdata \
        libbz2-1.0 libexpat1 libffi8 liblzma5 libncursesw6 libreadline8t64 libsqlite3-0 \
        libssl3t64 libuuid1 zlib1g libmpdec4 libdav1d7 libgnutls30t64 \
    && rm -rf /var/lib/apt/lists/* \
    && groupadd --system --gid 10001 openspan03 \
    && useradd --system --uid 10001 --gid openspan03 --no-create-home --home-dir /nonexistent \
        --shell /usr/sbin/nologin openspan03 \
    && mkdir -p /data \
    && chown openspan03:openspan03 /data
# Python (with ffmpeg and ffprobe) lives under /usr/local in the API image; the pgvector
# image keeps its entrypoint there too, and both trees are merged.
COPY --from=api /usr/local/ /usr/local/
COPY --from=api /opt/venv /opt/venv
COPY --from=api /app /app
COPY --from=api /usr/share/licenses/ffmpeg/ /usr/share/licenses/ffmpeg/
COPY --from=web /usr/bin/caddy /usr/bin/caddy
COPY --from=web /etc/caddy/Caddyfile /etc/caddy/Caddyfile
COPY --from=web /srv /srv
COPY LICENSE NOTICE /usr/share/doc/openspan03/
COPY deploy/aio-start.sh /usr/local/bin/openspan03-aio-start
ENV VIRTUAL_ENV=/opt/venv \
    PATH=/opt/venv/bin:/usr/lib/postgresql/17/bin:$PATH \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    XDG_CONFIG_HOME=/tmp/caddy \
    XDG_DATA_HOME=/tmp/caddy
WORKDIR /app
RUN chmod 0755 /usr/local/bin/openspan03-aio-start \
    && python -c "import openspan03.api.app" \
    && echo "a library the copied programs need and this image lacks fails the build:" \
    && ! ls /usr/local/bin/python3* /usr/local/bin/ff* /usr/local/lib/python3*/lib-dynload/*.so \
        | grep -v _tkinter | xargs ldd 2>/dev/null | grep 'not found' \
    && ffmpeg -hide_banner -version >/dev/null \
    && caddy validate --config /etc/caddy/Caddyfile --adapter caddyfile
USER 10001:10001
VOLUME /data
EXPOSE 8080
STOPSIGNAL SIGTERM
HEALTHCHECK --interval=10s --timeout=3s --start-period=120s --start-interval=2s --retries=3 \
    CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8080/readyz', timeout=2)"]
ENTRYPOINT ["openspan03-aio-start"]
