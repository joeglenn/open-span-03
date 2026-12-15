"""A stand-in for the fast inference endpoint that answers from the pixels (tests only).

    python -m tests.truth_server [--host 0.0.0.0] [--port 8000]

Speaks enough of the OpenAI chat API for the app's portable readout route
(OPENSPAN03_READOUT_ROUTE=openai-logprobs): `GET /health`, `GET /v1/models`, and
`POST /v1/chat/completions` returning first-token `top_logprobs`. The answer is the
truth of the frame for the scene of tests/runtime_support.py (red square, white boxes):
yes/no questions get the red square, count questions the number of boxes, anything
else its first option. The end-to-end run (`./x e2e`) uses it so the Watch view runs on
the real backend with everything but the model.
"""

from __future__ import annotations

import argparse
import base64
import json
import math
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

from tests.runtime_support import truth_of

# A real llama-server reports its model file's path as the id (see tests/contract/fake_llama.py).
MODEL = "/models/truth/truth-q4_k_m.gguf"


def answer_labels(task: dict[str, Any], jpeg: bytes) -> dict[str, float]:
    """{option label: logprob} for one ask."""
    options = task["options"]
    keys = {o["key"]: o["label"] for o in options}
    red, boxes = truth_of(jpeg)
    if "yes" in keys and "no" in keys:
        want = keys["yes" if red else "no"]
    elif str(boxes) in keys:
        want = keys[str(boxes)]
    else:
        want = options[0]["label"]
    return {
        o["label"]: (math.log(0.95) if o["label"] == want else math.log(0.05 / len(options))) for o in options
    }


def completion(body: dict[str, Any]) -> dict[str, Any]:
    messages = body["messages"]
    images = [
        part["image_url"]["url"]
        for m in messages
        if isinstance(m.get("content"), list)
        for part in m["content"]
        if part.get("type") == "image_url"
    ]
    task_text = messages[-1]["content"]
    task = json.loads(task_text if isinstance(task_text, str) else task_text[0]["text"])
    jpeg = base64.b64decode(images[-1].split(",", 1)[1])
    logprobs = answer_labels(task, jpeg)
    best = max(logprobs, key=lambda k: logprobs[k])
    top = [{"token": k, "logprob": v, "bytes": list(k.encode())} for k, v in logprobs.items()]
    return {
        "id": "chatcmpl-truth",
        "object": "chat.completion",
        "model": MODEL,
        "choices": [
            {
                "index": 0,
                "finish_reason": "length",
                "message": {"role": "assistant", "content": best},
                "logprobs": {"content": [{"token": best, "logprob": logprobs[best], "top_logprobs": top}]},
            }
        ],
        "usage": {"prompt_tokens": 80, "completion_tokens": 1, "total_tokens": 81},
    }


# A llama-server without its image projector answers every picture request like this.
LLAMA_NO_MMPROJ = (
    "image input is not supported - hint: if this is unexpected, you may need to provide the mmproj"
)


class Handler(BaseHTTPRequestHandler):
    # (HTTP status, message): every chat request is refused with a llama.cpp-style error body
    # (`{"error": {"code", "message", "type"}}`) while this is set; None: it answers.
    refuse: tuple[int, str] | None = None

    def _json(self, status: int, payload: dict[str, Any]) -> None:
        data = json.dumps(payload).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self) -> None:  # http.server's naming
        if self.path == "/health":
            self._json(200, {"status": "ok"})
        elif self.path == "/v1/models":
            self._json(200, {"object": "list", "data": [{"id": MODEL, "object": "model"}]})
        else:
            self._json(404, {"error": {"message": "not found"}})

    def do_POST(self) -> None:  # http.server's naming
        if self.path != "/v1/chat/completions":
            self._json(404, {"error": {"message": "not found"}})
            return
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length)
        if self.refuse is not None:
            status, message = self.refuse
            self._json(
                status, {"error": {"code": status, "message": message, "type": "invalid_request_error"}}
            )
            return
        try:
            body = json.loads(raw)
            self._json(200, completion(body))
        except (KeyError, IndexError, ValueError) as exc:
            self._json(400, {"error": {"message": f"bad request: {exc}"}})

    def log_message(self, format: str, *args: object) -> None:  # http.server's signature
        return  # quiet


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8000)
    args = parser.parse_args(argv)
    ThreadingHTTPServer((args.host, args.port), Handler).serve_forever()


if __name__ == "__main__":
    main()
