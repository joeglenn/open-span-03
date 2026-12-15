"""Second security review: what a signed-in client (a session or a token) can pile up.

Every cap is a setting with a default far above what a home install needs, and an answer
with its own code when it is reached, so a script that loops cannot fill the database or
hold unlimited sockets.
"""

from __future__ import annotations

import asyncio
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from starlette.websockets import WebSocketDisconnect

from openspan03.adapters.persistence.fake import InMemoryStore
from openspan03.api.deps import WS_CLOSE_TOO_MANY
from openspan03.errors import RateLimited
from openspan03.services.memory import MemoryConfig, MemoryService
from tests.unit.api_support import Api, assert_problem, make_api
from tests.unit.test_memory_service import Env


@pytest.fixture
def small(tmp_path: Path) -> Iterator[Api]:
    store = InMemoryStore()
    client, backend = make_api(
        tmp_path,
        store,
        max_streams=2,
        max_asks_per_stream=2,
        max_api_tokens=2,
        max_webhooks=1,
        ws_max_per_credential=2,
        ws_max_total=3,
    )
    with client:
        api = Api(client, store, tmp_path, backend)
        api.login()
        yield api


def cam(n: int) -> dict[str, str]:
    return {"name": f"cam {n}", "kind": "rtsp", "uri": f"rtsp://cam{n}.example/x"}


def test_streams_per_install_are_capped(small: Api) -> None:
    for n in range(2):
        assert small.client.post("/api/v1/streams", json=cam(n)).status_code == 201
    assert_problem(small.client.post("/api/v1/streams", json=cam(3)), 409, "limit.streams")


def test_asks_per_stream_are_capped(small: Api) -> None:
    stream = small.client.post("/api/v1/streams", json=cam(1)).json()["id"]
    for q in ("Is there a red box?", "Is there a person?"):
        small.add_ask(stream, q)
    r = small.client.post(f"/api/v1/streams/{stream}/asks", json={"question": "Is it raining?"})
    assert_problem(r, 409, "limit.asks")
    other = small.client.post("/api/v1/streams", json=cam(2)).json()["id"]
    small.add_ask(other, "Is there a red box?")  # the cap is per stream


def test_tokens_are_capped(small: Api) -> None:
    for n in range(2):
        assert small.client.post("/api/v1/tokens", json={"name": f"t{n}"}).status_code == 201
    assert_problem(small.client.post("/api/v1/tokens", json={"name": "t3"}), 409, "limit.tokens")


def test_webhooks_are_capped(small: Api) -> None:
    body = {"name": "a", "url": "https://hooks.example.com/a"}
    assert small.client.post("/api/v1/webhooks", json=body).status_code == 201
    r = small.client.post("/api/v1/webhooks", json={**body, "name": "b"})
    assert_problem(r, 409, "limit.webhooks")


def test_open_sockets_are_capped_per_credential_and_released_on_close(small: Api) -> None:
    token = small.client.post("/api/v1/tokens", json={"name": "ws"}).json()["token"]
    headers = {"Authorization": f"Bearer {token}"}
    with small.client.websocket_connect("/ws/ping", headers=headers) as first:
        with small.client.websocket_connect("/ws/ping", headers=headers) as second:
            first.send_text("a")
            assert first.receive_text() == "pong"
            second.send_text("a")
            assert second.receive_text() == "pong"
            with (
                small.client.websocket_connect("/ws/ping", headers=headers) as third,
                pytest.raises(WebSocketDisconnect) as closed,
            ):
                third.receive_text()
            assert closed.value.code == WS_CLOSE_TOO_MANY
        # one closed: a new one fits again
        with small.client.websocket_connect("/ws/ping", headers=headers) as again:
            again.send_text("a")
            assert again.receive_text() == "pong"


def test_open_sockets_are_capped_for_the_whole_install(small: Api) -> None:
    secrets = [small.client.post("/api/v1/tokens", json={"name": f"w{n}"}).json()["token"] for n in range(2)]
    tokens = [{"Authorization": f"Bearer {secret}"} for secret in secrets]
    # two credentials of two sockets each, but the install holds three
    with (
        small.client.websocket_connect("/ws/ping", headers=tokens[0]),
        small.client.websocket_connect("/ws/ping", headers=tokens[0]),
        small.client.websocket_connect("/ws/ping", headers=tokens[1]),
        small.client.websocket_connect("/ws/ping", headers=tokens[1]) as fourth,
        pytest.raises(WebSocketDisconnect) as closed,
    ):
        fourth.receive_text()
    assert closed.value.code == WS_CLOSE_TOO_MANY


async def test_memory_searches_are_capped_and_the_cap_is_released() -> None:
    """Each search embeds the query and scans the notes: a loop of them is capped (429 `memory.busy`)."""
    env = Env(config=MemoryConfig(max_concurrent_searches=2))
    service = MemoryService(env.deps, env.config)
    gate = asyncio.Event()

    async def slow(*_a: object, **_k: object) -> object:
        await gate.wait()
        return "report"

    service.retriever.search_report = slow  # type: ignore[method-assign, assignment]
    filters: Any = object()
    running = [asyncio.create_task(service.search_report("q", filters)) for _ in range(2)]
    await asyncio.sleep(0.05)
    with pytest.raises(RateLimited) as busy:
        await service.search_report("q", filters)
    assert (busy.value.status, busy.value.code) == (429, "memory.busy")
    gate.set()
    done: list[Any] = list(await asyncio.gather(*running))
    assert done == ["report", "report"]
    again: Any = await service.search_report("q", filters)
    assert again == "report"
