"""An in-process fake llama-server (ASGI) that replays the golden fixtures.

Used with httpx.ASGITransport, so no socket is opened. `ScriptedTransport` wraps it
to inject transport failures (connection refused, read timeout) before a request
reaches the app.
"""

from __future__ import annotations

import asyncio
import copy
import hashlib
import json
import math
from collections import deque
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import httpx
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse, Response, StreamingResponse
from starlette.routing import Route

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "llama"
KEY = "test-key"


def fixture(case: str) -> dict[str, Any]:
    path = FIXTURES / f"qwen3.5-2b__{case}.json"
    data: dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))
    return data


def _unit(text: str, dim: int) -> list[float]:
    values: list[float] = []
    counter = 0
    while len(values) < dim:
        block = hashlib.sha256(f"{text}|{counter}".encode()).digest()
        values.extend((b - 127.5) / 127.5 for b in block)
        counter += 1
    values = values[:dim]
    norm = math.sqrt(sum(v * v for v in values))
    return [v / norm for v in values]


# A llama-server started without `--alias` (the usual way: `llama-server -m <file>`) reports the
# model FILE'S PATH as its id, in /v1/models and in /props. The fake did the same only with a bare
# file name, so a name with slashes (which the memory embedder's strict name shape refuses) never
# reached the app in any test, and notes were not written on a real install. Pass `model=` for an
# alias; the default is what the real server does.
REAL_MODEL_ID = "/srv/models/qwen3.5-2b/Qwen3.5-2B-Q4_K_M.gguf"


class FakeLlama:
    """Scriptable llama-server. Attributes may be changed between requests."""

    def __init__(self, *, model: str = REAL_MODEL_ID, embed_dim: int = 1024) -> None:
        self.model = model
        self.embed_dim = embed_dim
        self.requests: list[tuple[str, dict[str, Any]]] = []
        self.statuses: deque[int] = deque()  # next answers' HTTP status (error body)
        self.delay_s = 0.0
        self.health_status = 200
        self.health_delay_s = 0.0
        # /health slow only while a completion or embedding runs (a busy or shared GPU: the
        # real server answers its health check from the process that is computing).
        self.busy_health_delay_s = 0.0
        self.running = 0
        self.decision_case = "route_a_chat_logprobs"
        self.decision_cases: deque[str] = deque()  # overrides decision_case, one per request
        self.json_replies: deque[str] = deque()  # content for response_format requests
        self.reply = "Hello from the fake server."
        self.prompt_n: deque[int] = deque()  # timings.prompt_n per decision
        self.total_slots = 1
        self.sleeping = False
        self.multi_token_labels: set[str] = set()  # /tokenize answers two tokens for these
        self.app = Starlette(
            routes=[
                Route("/health", self.health, methods=["GET"]),
                Route("/props", self.props, methods=["GET"]),
                Route("/v1/models", self.models, methods=["GET"]),
                Route("/v1/chat/completions", self.chat, methods=["POST"]),
                Route("/v1/embeddings", self.embeddings, methods=["POST"]),
                Route("/tokenize", self.tokenize, methods=["POST"]),
            ]
        )

    def transport(self) -> httpx.AsyncBaseTransport:
        return httpx.ASGITransport(app=self.app)

    # --- routes ----------------------------------------------------------------------------

    def _auth(self, request: Request) -> Response | None:
        if request.headers.get("authorization") != f"Bearer {KEY}":
            return JSONResponse({"error": {"code": 401, "message": "Invalid API Key"}}, status_code=401)
        return None

    async def _scripted(self) -> Response | None:
        if self.delay_s:
            self.running += 1
            try:
                await asyncio.sleep(self.delay_s)
            finally:
                self.running -= 1
        if self.statuses:
            status = self.statuses.popleft()
            return JSONResponse({"error": {"code": status, "message": "Loading model"}}, status_code=status)
        return None

    async def health(self, request: Request) -> Response:
        if self.health_delay_s:
            await asyncio.sleep(self.health_delay_s)
        if self.busy_health_delay_s and self.running:
            await asyncio.sleep(self.busy_health_delay_s)
        if self.health_status == 200:
            return JSONResponse({"status": "ok"})
        return JSONResponse(
            {"error": {"code": 503, "message": "Loading model"}}, status_code=self.health_status
        )

    async def props(self, request: Request) -> Response:
        if (denied := self._auth(request)) is not None:
            return denied
        return JSONResponse(
            {
                "total_slots": self.total_slots,
                "model_path": self.model,
                "is_sleeping": self.sleeping,
                "default_generation_settings": {"n_ctx": 8192},
                "modalities": {"vision": True, "audio": False},
            }
        )

    async def models(self, request: Request) -> Response:
        if (denied := self._auth(request)) is not None:
            return denied
        return JSONResponse({"object": "list", "data": [{"id": self.model, "object": "model"}]})

    async def chat(self, request: Request) -> Response:
        if (denied := self._auth(request)) is not None:
            return denied
        body = await request.json()
        self.requests.append(("/v1/chat/completions", body))
        if (scripted := await self._scripted()) is not None:
            return scripted
        if body.get("stream"):
            return StreamingResponse(self._stream(), media_type="text/event-stream")
        if body.get("max_tokens") == 1 and body.get("logprobs"):
            return JSONResponse(self._decision(body))
        content = self.json_replies.popleft() if body.get("response_format") else self.reply
        return JSONResponse(
            {
                "choices": [
                    {
                        "index": 0,
                        "finish_reason": "stop",
                        "message": {"role": "assistant", "content": content},
                    }
                ],
                "model": self.model,
                "timings": {"prompt_n": 12, "prompt_ms": 5.0, "cache_n": 0},
            }
        )

    async def tokenize(self, request: Request) -> Response:
        if (denied := self._auth(request)) is not None:
            return denied
        body = await request.json()
        self.requests.append(("/tokenize", body))
        text = body["content"]
        if text in self.multi_token_labels:
            return JSONResponse({"tokens": [900, 901]})
        return JSONResponse({"tokens": [ord(c) - 33 for c in text]})  # Qwen3.5: "A" is 32

    def _decision(self, body: dict[str, Any]) -> dict[str, Any]:
        if body.get("post_sampling_probs"):
            case = "route_b_chat_logit_bias_post_sampling"
        elif self.decision_cases:
            case = self.decision_cases.popleft()
        else:
            case = self.decision_case
        response: dict[str, Any] = copy.deepcopy(fixture(case)["response"])
        response["model"] = self.model
        if self.prompt_n:
            response["timings"]["prompt_n"] = self.prompt_n.popleft()
        return response

    async def _stream(self) -> AsyncIterator[bytes]:
        words = self.reply.split(" ")
        yield b'data: {"choices":[{"index":0,"delta":{"role":"assistant","content":null}}]}\n\n'
        for i, word in enumerate(words):
            chunk = word if i == len(words) - 1 else word + " "
            event = {"choices": [{"index": 0, "delta": {"content": chunk}}]}
            yield f"data: {json.dumps(event)}\n\n".encode()
        yield b'data: {"choices":[{"index":0,"delta":{},"finish_reason":"stop"}]}\n\n'
        yield b"data: [DONE]\n\n"

    async def embeddings(self, request: Request) -> Response:
        if (denied := self._auth(request)) is not None:
            return denied
        body = await request.json()
        self.requests.append(("/v1/embeddings", body))
        if (scripted := await self._scripted()) is not None:
            return scripted
        texts = body["input"] if isinstance(body["input"], list) else [body["input"]]
        data = [
            {"object": "embedding", "index": i, "embedding": _unit(t, self.embed_dim)}
            for i, t in enumerate(texts)
        ]
        data.reverse()  # servers may answer out of order; clients sort by index
        return JSONResponse({"object": "list", "model": self.model, "data": data})


class ScriptedTransport(httpx.AsyncBaseTransport):
    """Raises the scripted transport errors first, then passes requests to `inner`."""

    def __init__(self, inner: httpx.AsyncBaseTransport) -> None:
        self.inner = inner
        self.failures: deque[type[httpx.TransportError]] = deque()
        self.calls = 0

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        self.calls += 1
        if self.failures:
            raise self.failures.popleft()("scripted", request=request)
        return await self.inner.handle_async_request(request)

    async def aclose(self) -> None:
        await self.inner.aclose()
