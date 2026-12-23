# Open-Span-03 perception service image.
#
#   docker build -f perception/Dockerfile perception                       # CPU
#   docker build -f perception/Dockerfile --build-arg TORCH_INDEX=cu128 perception   # CUDA (untested)
#
# TORCH_INDEX picks the PyTorch wheel index (cpu, cu126, cu128, ...): the CUDA wheels
# bundle the CUDA runtime, so the same slim Python base works; the host needs the
# NVIDIA driver and container toolkit (`--gpus all`). BASE_IMAGE may be swapped for
# another Python 3.11+ image.
#
# Targets: "runtime" (default, the service) and "dev" (adds pytest, ruff, mypy; used
# by `./x perception`). The model snapshot and the key are mounted at run time.
ARG BASE_IMAGE=python:3.11-slim-trixie

FROM ${BASE_IMAGE} AS base
ARG TORCH_INDEX=cpu
ARG TORCH_VERSION=2.14.1
ARG TORCHVISION_VERSION=0.29.1
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    HF_HUB_OFFLINE=1 \
    TRANSFORMERS_OFFLINE=1 \
    XFORMERS_DISABLED=1 \
    HOME=/tmp
RUN pip install --index-url "https://download.pytorch.org/whl/${TORCH_INDEX}" \
        "torch==${TORCH_VERSION}" "torchvision==${TORCHVISION_VERSION}"
COPY requirements.txt /opt/perception/requirements.txt
# requirements.txt is the hashed lock of requirements.in (torch is not in it: its index varies).
# shortcut: torch's own dependencies (numpy, pillow, filelock, fsspec, typing-extensions) come
# unhashed from the PyTorch index above and pass the hashed step when the versions match; lock the
# torch install too (a per-index lock file) if supply-chain pinning of those matters.
RUN pip install --require-hashes -r /opt/perception/requirements.txt

FROM base AS dev
COPY requirements-dev.txt /opt/perception/requirements-dev.txt
RUN pip install -r /opt/perception/requirements-dev.txt
WORKDIR /src
ENV PYTHONPATH=/src/src

FROM base AS runtime
COPY src /opt/perception/src
ENV PYTHONPATH=/opt/perception/src
USER 65534:65534
EXPOSE 8103
HEALTHCHECK --interval=10s --timeout=3s --start-period=120s --retries=3 \
    CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8103/health')"]
ENTRYPOINT ["python", "-m", "openspan03_perception"]
CMD ["--host", "0.0.0.0", "--port", "8103", "--key-file", "/run/secrets/inference_key", \
     "--model-dir", "/models/tipsv2", "--device", "auto"]
