# Test and tooling image of the MCP server (./x mcp): the backend dev image (Python, ffmpeg,
# ruff, mypy, pytest) plus curl and the exact dependencies of clients/mcp/uv.lock.
# The package itself is not installed: its source is bind-mounted and put on PYTHONPATH,
# the backend source is not on the path (the package must not import it).
ARG BASE=osp03-dev-dev:latest
FROM ${BASE}
USER root
RUN apt-get update \
    && apt-get install -y --no-install-recommends curl jq \
    && rm -rf /var/lib/apt/lists/*
COPY clients/mcp/pyproject.toml clients/mcp/uv.lock /tmp/mcp/
RUN cd /tmp/mcp \
    && uv export --frozen --all-groups --no-emit-project --no-hashes -o /tmp/mcp/req.txt -q \
    && uv pip install --python /opt/venv/bin/python -q -r /tmp/mcp/req.txt \
    && rm -rf /tmp/mcp /tmp/uv-cache \
    && chmod -R a+rX /opt/venv
ENV PYTHONPATH=/src/clients/mcp/src
WORKDIR /src/clients/mcp
