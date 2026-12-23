# Production image of the web front: the built app served by Caddy, which also proxies
# /api, /ws and the health endpoints to the API (deploy/Caddyfile).
# `docker build -f frontend/Dockerfile .` from the repo root; classic builder compatible.
ARG NODE_IMAGE=node:24.23.0-trixie-slim
ARG CADDY_IMAGE=caddy:2.11.9-alpine

FROM ${NODE_IMAGE} AS build
ENV CI=1 \
    COREPACK_ENABLE_DOWNLOAD_PROMPT=0 \
    COREPACK_HOME=/tmp/corepack \
    pnpm_config_store_dir=/tmp/pnpm-store
WORKDIR /src/frontend
COPY frontend/package.json frontend/pnpm-lock.yaml frontend/pnpm-workspace.yaml ./
RUN corepack pnpm install --frozen-lockfile --reporter=append-only
COPY frontend/ ./
COPY docs/openapi.json /src/docs/openapi.json
RUN corepack pnpm run build \
    && find dist -name '*.map' -delete

FROM ${CADDY_IMAGE} AS runtime
COPY deploy/Caddyfile /etc/caddy/Caddyfile
COPY --from=build /src/frontend/dist /srv
COPY LICENSE NOTICE /usr/share/doc/openspan03/
RUN caddy validate --config /etc/caddy/Caddyfile --adapter caddyfile
# Caddy keeps its state in XDG dirs; the compose file mounts tmpfs there and runs it
# as a non-root user (the listen port is above 1024).
ENV XDG_CONFIG_HOME=/config \
    XDG_DATA_HOME=/data
EXPOSE 8080
HEALTHCHECK --interval=10s --timeout=3s --start-period=10s --retries=3 \
    CMD ["wget", "-q", "-O", "/dev/null", "http://127.0.0.1:8080/index.html"]
