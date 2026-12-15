"""Shared helpers of the template tests: a truth-free fake model, a test manifest, a
local HTTP server with Range support, and the app wired to them."""

from __future__ import annotations

import hashlib
import json
import math
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient

from openspan03.adapters.inference.memory_embedders import CaptionImageEmbedder, WordTextEmbedder
from openspan03.api.app import EngineOverrides, create_app
from openspan03.clock import SystemClock
from openspan03.config import Settings
from openspan03.domain.readout import readout_from_logprobs
from openspan03.ports.inference import DecisionRequest, DecisionResult
from openspan03.ports.repositories import Store
from tests.runtime_support import FAST_CONFIG

REPO = Path(__file__).resolve().parents[3]
MANIFEST = REPO / "demos" / "manifest.json"


@dataclass
class AnyAnswerBackend:
    """Answers every ask with a valid option, picked from the frame bytes and the probe
    (no truth: the answers on real footage mean nothing, but every ask gets one)."""

    calls: int = 0
    kinds: set[str] = field(default_factory=set)
    say_yes: set[str] = field(default_factory=set)  # probes always answered "yes"

    async def decide(self, request: DecisionRequest) -> DecisionResult:
        self.calls += 1
        readouts = []
        frame = request.images[-1]
        for spec in request.asks:
            self.kinds.add(spec.kind)
            labels = spec.labels()
            answerable = [o.label for o in spec.options if o.key != "abstain"]
            yes = next((o.label for o in spec.options if o.key == "yes"), None)
            pick = (
                yes
                if spec.probe in self.say_yes and yes is not None
                else answerable[
                    int(hashlib.sha256(frame[:4096] + spec.probe.encode()).hexdigest(), 16) % len(answerable)
                ]
            )
            logprobs = {
                label: (math.log(0.9) if label == pick else math.log(0.1 / (len(labels) - 1)))
                for label in labels
            }
            readouts.append(readout_from_logprobs(logprobs, labels))
        return DecisionResult(
            readouts=readouts,
            latency_ms=1.0,
            model="any-answer",
            abstained=[False] * len(readouts),
            prompt_tokens=[300] + [70] * (len(readouts) - 1),
        )


def make_template_api(
    data_dir: Path, store: Store, *, manifest: Path | None = None, clips_dir: Path | None = None
) -> tuple[TestClient, AnyAnswerBackend]:
    backend = AnyAnswerBackend()
    settings: dict[str, Any] = {"demo_clips_dir": clips_dir or data_dir / "demos"}
    if manifest is not None:
        settings["demos_manifest_file"] = manifest
    app = create_app(
        Settings(fast_url="http://127.0.0.1:9", data_dir=data_dir, **settings),
        store=store,
        clock=SystemClock(),
        engine=EngineOverrides(
            decision_backend=backend,
            runtime_config=FAST_CONFIG,
            memory_chat=lambda: None,
            text_embedder=WordTextEmbedder(),
            image_embedder=CaptionImageEmbedder(),
        ),
    )
    return TestClient(app), backend


def real_manifest() -> dict[str, Any]:
    data: dict[str, Any] = json.loads(MANIFEST.read_text())
    return data


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def write_manifest(
    tmp: Path, parts: dict[str, list[dict[str, Any]]], *, builds: dict[str, dict[str, Any]] | None = None
) -> Path:
    """The real manifest with the clips of the given templates replaced by `parts` (served
    by the local server), written to tmp/manifest.json."""
    data = real_manifest()
    for t in data["templates"]:
        if t["id"] in parts:
            t["clip"]["parts"] = parts[t["id"]]
            t["clip"]["build"] = (builds or {}).get(t["id"], {"kind": "copy"})
    path = tmp / "manifest.json"
    path.write_text(json.dumps(data))
    return path


@dataclass
class Served:
    """What the local server serves and saw. `extra` bytes are appended to every body
    (an oversized download); `ignore_range` answers 200 with the whole file."""

    files: dict[str, bytes] = field(default_factory=dict)
    requests: list[tuple[str, str | None]] = field(default_factory=list)  # (path, Range header)
    extra: bytes = b""
    ignore_range: bool = False
    redirect: dict[str, str] = field(default_factory=dict)
    cut_after: int | None = None  # close the connection after this many body bytes
    busy: int = 0  # answer this many requests with 429 (Retry-After: 0) first


@contextmanager
def http_server(served: Served) -> Iterator[str]:
    """A local HTTP server for `served`; yields its base URL."""

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: object) -> None:  # quiet
            return

        def do_GET(self) -> None:
            served.requests.append((self.path, self.headers.get("Range")))
            if served.busy > 0:
                served.busy -= 1
                self.send_response(429)
                self.send_header("Retry-After", "0")
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            if self.path in served.redirect:
                self.send_response(302)
                self.send_header("Location", served.redirect[self.path])
                self.end_headers()
                return
            body = served.files.get(self.path)
            if body is None:
                self.send_response(404)
                self.end_headers()
                return
            body += served.extra
            status, start = 200, 0
            header = self.headers.get("Range")
            if header and not served.ignore_range:
                first, _, last = header.removeprefix("bytes=").partition("-")
                start = int(first)
                end = int(last) if last else len(body) - 1
                body = body[start:] if served.extra else body[start : end + 1]
                status = 206
            self.send_response(status)
            if status == 206:
                self.send_header("Content-Range", f"bytes {start}-{start + len(body) - 1}/*")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            if served.cut_after is not None:
                self.wfile.write(body[: served.cut_after])
                self.wfile.flush()
                self.close_connection = True
                return
            self.wfile.write(body)

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, name="templates-test-http", daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)
