# ruff: noqa: PLR0911
"""The fake inference node of the fault-injection suite: no model, no GPU.

    python -m tests.fault.fake_node      # llama-style API on :9001, perception API on :9002

Fast, deep and embed share one llama-style app (`/v1/chat/completions`, `/v1/embeddings`,
`/health`, `/props`, `/v1/models`); perception has its own. The decisions are truth-free:
a yes/no ask answers yes for `flip_period_s` seconds, then no for as long, and so on, so a
live run has state changes whatever the footage shows (the frames are real, the answers are
not about them). Deep answers: `A` to every confirmation, JSON built from the schema for
everything with a `response_format`, a fixed sentence otherwise.

`POST /control {"flip_period_s": 20, "latency_ms": 40, "deep_latency_ms": 300}` changes the
behaviour; `GET /control` returns the counters (requests per kind, bytes of the last frame).
"""

from __future__ import annotations

import asyncio
import json
import math
import os
import time
from typing import Any

import uvicorn
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import Route

from tests import truth_server
from tests.contract import fake_llama, fake_perception
from tests.contract.fake_llama import FakeLlama
from tests.contract.fake_perception import FakePerception

KEY = "test-key"
CONFIRM_PREFIX = "You check another model's answer"
SENTENCE = "A person walks through the scene and stops near the middle."


def make_value(schema: dict[str, Any]) -> Any:
    """Some value that satisfies a (small) JSON schema."""
    if "const" in schema:
        return schema["const"]
    if "enum" in schema:
        return schema["enum"][0]
    if "anyOf" in schema:
        return make_value(schema["anyOf"][0])
    kind = schema.get("type")
    if isinstance(kind, list):
        kind = kind[0]
    if kind == "object":
        props = schema.get("properties", {})
        return {k: make_value(v) for k, v in props.items()}
    if kind == "array":
        item = make_value(schema.get("items", {"type": "string"}))
        return [item] * max(1, int(schema.get("minItems", 1)))
    if kind == "string":
        text = SENTENCE
        while len(text) < int(schema.get("minLength", 0)):
            text += " " + SENTENCE
        return text[: int(schema.get("maxLength", len(text)))]
    if kind == "boolean":
        return True
    if kind in ("integer", "number"):
        low, high = schema.get("minimum", 0), schema.get("maximum", 10)
        return int(min(max(1, low), high)) if kind == "integer" else float(min(max(0.5, low), high))
    return None


class Node(FakeLlama):
    def __init__(self) -> None:
        super().__init__(embed_dim=int(os.environ.get("NODE_EMBED_DIM", "1024")))
        fake_llama.KEY = KEY
        self.t0 = time.time()
        self.flip_period_s = float(os.environ.get("NODE_FLIP_PERIOD_S", "20"))
        self.latency_ms = float(os.environ.get("NODE_LATENCY_MS", "40"))
        self.deep_latency_ms = float(os.environ.get("NODE_DEEP_LATENCY_MS", "300"))
        self.counts: dict[str, int] = {}
        self.last_frame_bytes = 0
        self.app.router.routes.append(Route("/control", self.control, methods=["GET", "POST"]))
        truth_server.answer_labels = self.answer_labels

    def yes_now(self) -> bool:
        return int((time.time() - self.t0) / self.flip_period_s) % 2 == 0

    def answer_labels(self, task: dict[str, Any], jpeg: bytes) -> dict[str, float]:
        self.last_frame_bytes = len(jpeg)
        options = task["options"]
        keys = {o["key"]: o["label"] for o in options}
        if "yes" in keys and "no" in keys:
            want = keys["yes" if self.yes_now() else "no"]
        elif str(1 + self.yes_now()) in keys:
            want = keys[str(1 + self.yes_now())]
        else:
            want = options[0]["label"]
        return {
            o["label"]: (math.log(0.95) if o["label"] == want else math.log(0.05 / len(options)))
            for o in options
        }

    def count(self, kind: str) -> None:
        self.counts[kind] = self.counts.get(kind, 0) + 1

    async def control(self, request: Request) -> Response:
        if request.method == "POST":
            body = await request.json()
            for key in ("flip_period_s", "latency_ms", "deep_latency_ms"):
                if key in body:
                    setattr(self, key, float(body[key]))
            if "restart_clock" in body:
                self.t0 = time.time()
        return JSONResponse(
            {
                "counts": self.counts,
                "last_frame_bytes": self.last_frame_bytes,
                "t0": self.t0,
                "flip_period_s": self.flip_period_s,
                "latency_ms": self.latency_ms,
                "deep_latency_ms": self.deep_latency_ms,
            }
        )

    async def chat(self, request: Request) -> Response:
        if (denied := self._auth(request)) is not None:
            return denied
        body = await request.json()
        messages = body.get("messages") or []
        first = messages[0].get("content") if messages else ""
        if body.get("logprobs") or body.get("logit_bias"):
            self.count("decision")
            await asyncio.sleep(self.latency_ms / 1000)
            try:
                return JSONResponse(truth_server.completion(body))
            except (KeyError, IndexError, ValueError) as exc:
                return JSONResponse(
                    {"error": {"code": 400, "message": f"bad request: {exc}"}}, status_code=400
                )
        await asyncio.sleep(self.deep_latency_ms / 1000)
        if isinstance(first, str) and first.startswith(CONFIRM_PREFIX):
            self.count("confirm")
            return JSONResponse(self._reply("A"))
        if body.get("response_format") and not body.get("stream"):
            self.count("json")
            schema = body["response_format"].get("json_schema", {}).get("schema", {})
            return JSONResponse(self._reply(json.dumps(make_value(schema))))
        self.count("chat")
        self.reply = SENTENCE
        return await super().chat(request)

    def _reply(self, content: str) -> dict[str, Any]:
        return {
            "choices": [
                {"index": 0, "finish_reason": "stop", "message": {"role": "assistant", "content": content}}
            ],
            "model": self.model,
            "timings": {"prompt_n": 12, "prompt_ms": 5.0, "cache_n": 0},
        }

    async def embeddings(self, request: Request) -> Response:
        self.count("embed")
        return await super().embeddings(request)


async def serve() -> None:
    node = Node()
    fake_perception.KEY = KEY
    perception = FakePerception()
    servers = [
        uvicorn.Server(uvicorn.Config(app, host="0.0.0.0", port=port, log_level="warning"))  # noqa: S104
        for app, port in ((node.app, 9001), (perception.app, 9002))
    ]
    await asyncio.gather(*(s.serve() for s in servers))


if __name__ == "__main__":
    asyncio.run(serve())
