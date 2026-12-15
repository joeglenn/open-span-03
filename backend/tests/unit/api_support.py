"""Shared setup of the API route tests: an app on the truth-computing fake backend."""

from __future__ import annotations

import json
import time
from collections.abc import Awaitable, Callable, Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import anyio
import httpx
import pytest
from fastapi.testclient import TestClient
from starlette.testclient import WebSocketTestSession
from starlette.types import Message
from starlette.websockets import WebSocketDisconnect

from openspan03.adapters.inference.memory_embedders import CaptionImageEmbedder, WordTextEmbedder
from openspan03.adapters.persistence.fake import InMemoryStore
from openspan03.api.app import EngineOverrides, create_app
from openspan03.api.problem import PROBLEM_MEDIA_TYPE
from openspan03.clock import SystemClock
from openspan03.config import Settings
from openspan03.domain.ask_rules import analyse
from openspan03.domain.models import Ask, new_id
from openspan03.ports.inference import ChatClient
from openspan03.ports.repositories import Store, UnitOfWork
from openspan03.services.auth import SETUP_CODE_FILE
from openspan03.services.stream_runtime import ASKS_CHANGED
from tests.runtime_support import FAST_CONFIG, T0, TruthBackend, make_truth_clip

PASSWORD = "correct horse battery"
RED_Q = "Is there a red square in the frame?"
BOXES_Q = "How many white boxes are in the strip at the bottom?"
TERMINAL = {"stopped", "failed"}


@dataclass
class Api:
    client: TestClient
    store: Store
    data_dir: Path
    backend: TruthBackend

    def read[T](self, fn: Callable[[UnitOfWork], Awaitable[T]]) -> T:
        async def run() -> T:
            async with self.store.unit_of_work() as uow:
                return await fn(uow)

        portal = self.client.portal
        assert portal is not None
        return portal.call(run)

    def write(self, fn: Callable[[UnitOfWork], Awaitable[None]]) -> None:
        async def run(uow: UnitOfWork) -> None:
            await fn(uow)
            await uow.commit()

        self.read(run)

    def login(self) -> None:
        code = (self.data_dir / SETUP_CODE_FILE).read_text().strip()
        r = self.client.post("/api/v1/auth/setup", json={"code": code, "password": PASSWORD})
        assert r.status_code == 201, r.text

    def upload(self, path: Path, *, filename: str = "clip.mp4") -> dict[str, Any]:
        with path.open("rb") as f:
            r = self.client.post("/api/v1/uploads", files={"file": (filename, f, "video/mp4")})
        assert r.status_code == 201, r.text
        body: dict[str, Any] = r.json()
        return body

    def file_stream(
        self, path: Path, *, name: str | None = None, filename: str = "clip.mp4"
    ) -> dict[str, Any]:
        """Upload, then create the `file` stream from it (it waits for its first ask)."""
        upload = self.upload(path, filename=filename)
        body = {"name": name or f"clip {new_id()[-8:]}", "kind": "file", "upload_id": upload["id"]}
        r = self.client.post("/api/v1/streams", json=body)
        assert r.status_code == 201, r.text
        stream: dict[str, Any] = r.json()
        return stream

    def add_ask(self, stream_id: str, question: str, *, enabled: bool = True) -> dict[str, Any]:
        r = self.client.post(
            f"/api/v1/streams/{stream_id}/asks", json={"question": question, "enabled": enabled}
        )
        assert r.status_code == 201, r.text
        body: dict[str, Any] = r.json()
        return body

    def seed_asks(self, stream_id: str, questions: tuple[str, ...]) -> list[str]:
        """Asks written to the store directly: the engine does not react (tests that start
        the run themselves, so every ask covers the whole clip)."""
        asks = [
            Ask(id=new_id(), stream_id=stream_id, question=q, spec=analyse(q).spec, position=i, created_at=T0)
            for i, q in enumerate(questions)
        ]

        async def add(uow: UnitOfWork) -> None:
            for a in asks:
                await uow.asks.add(a)

        self.write(add)
        return [a.id for a in asks]

    def status(self, stream_id: str) -> dict[str, Any]:
        r = self.client.get(f"/api/v1/streams/{stream_id}/status")
        assert r.status_code == 200, r.text
        body: dict[str, Any] = r.json()
        return body

    def wait_done(self, stream_id: str, timeout_s: float = 30.0) -> dict[str, Any]:
        deadline = time.monotonic() + timeout_s
        status: dict[str, Any] = {}
        while time.monotonic() < deadline:
            status = self.status(stream_id)
            if status["state"] in TERMINAL and status["reason"] != ASKS_CHANGED:
                return status
            time.sleep(0.05)
        raise AssertionError(f"stream {stream_id} did not finish: {status}")

    def run_clip(
        self, clip: Path, questions: tuple[str, ...] = (RED_Q, BOXES_Q)
    ) -> tuple[str, str, list[str]]:
        """A file stream with these asks, watched in batch to the end: (stream, run, asks)."""
        stream_id = self.file_stream(clip)["id"]
        ask_ids = self.seed_asks(stream_id, questions)
        r = self.client.post(f"/api/v1/streams/{stream_id}/start", json={"mode": "batch"})
        assert r.status_code == 200, r.text
        status = self.wait_done(stream_id)
        assert (status["state"], status["reason"]) == ("stopped", "end of media"), status
        return stream_id, status["run_id"], ask_ids


@pytest.fixture(name="make_store")
def make_store_fixture() -> Callable[[], Store]:
    """The store under test; the PostgreSQL module swaps in SqlStore."""
    return InMemoryStore


@pytest.fixture(name="clip", scope="module")
def clip_fixture(tmp_path_factory: pytest.TempPathFactory) -> Path:
    return make_truth_clip(tmp_path_factory.mktemp("clip") / "truth.mp4", seconds=4)


def make_api(
    data_dir: Path,
    store: Store,
    *,
    chat: ChatClient | None = None,
    high_detail: TruthBackend | None = None,
    **settings: Any,
) -> tuple[TestClient, TruthBackend]:
    """The app on the truth backend; memory on fake embedders and, if given, a fake deep
    model (none: answers from memory are extractive)."""
    backend = TruthBackend()
    app = create_app(
        Settings(fast_url="http://127.0.0.1:9", data_dir=data_dir, **settings),
        store=store,
        clock=SystemClock(),
        engine=EngineOverrides(
            decision_backend=backend,
            high_detail_backend=high_detail,
            runtime_config=FAST_CONFIG,
            memory_chat=lambda: chat,
            text_embedder=WordTextEmbedder(),
            image_embedder=CaptionImageEmbedder(),
        ),
    )
    return TestClient(app), backend


@pytest.fixture(name="api")
def api_fixture(tmp_path: Path, make_store: Callable[[], Store]) -> Iterator[Api]:
    store = make_store()
    client, backend = make_api(tmp_path, store)
    with client:
        a = Api(client, store, tmp_path, backend)
        a.login()
        yield a


def assert_problem(r: httpx.Response, status: int, code: str) -> dict[str, Any]:
    assert r.status_code == status, r.text
    assert r.headers["content-type"].startswith(PROBLEM_MEDIA_TYPE)
    body: dict[str, Any] = r.json()
    assert body["code"] == code, body
    return body


WS_TIMEOUT_S = 15.0  # longest wait for one WebSocket message: a regression fails, never hangs


def receive_json(ws: WebSocketTestSession, *, timeout_s: float = WS_TIMEOUT_S) -> Any:  # JSON
    """`ws.receive_json()` with a deadline: a failed assertion instead of a test hanging forever."""

    async def get() -> Message:
        with anyio.fail_after(timeout_s):
            message: Message = await ws._send_rx.receive()
            return message

    portal = ws.portal
    try:
        message = portal.call(get)
    except TimeoutError:
        raise AssertionError(f"no WebSocket message within {timeout_s:g} s") from None
    ws._raise_on_close(message)
    return json.loads(message["text"])


def close_code(ws: WebSocketTestSession, *, timeout_s: float = WS_TIMEOUT_S) -> int:
    """Read until the server closes the socket (within `timeout_s`); its close code."""
    deadline = time.monotonic() + timeout_s
    with pytest.raises(WebSocketDisconnect) as info:  # noqa: PT012  # drains until the close
        while True:
            receive_json(ws, timeout_s=max(0.01, deadline - time.monotonic()))
    return info.value.code


def is_end(message: dict[str, Any]) -> bool:
    return message["type"] == "status" and message["state"] in TERMINAL and message["reason"] != ASKS_CHANGED


def read_until_end(ws: WebSocketTestSession, *, limit: int = 2000) -> list[dict[str, Any]]:
    """Messages up to the run's final status (the socket itself stays open)."""
    out: list[dict[str, Any]] = []
    for _ in range(limit):
        out.append(receive_json(ws))
        if is_end(out[-1]):
            return out
    raise AssertionError("no final status")
