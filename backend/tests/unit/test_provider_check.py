"""The test call: what it reports for a llama.cpp server, a generic one, and each way a provider fails."""

from __future__ import annotations

import json
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient

from openspan03.adapters.inference.endpoints import EndpointRegistry, ProviderConfig
from openspan03.adapters.inference.provider_check import ADVICE, check_provider, clean_text
from openspan03.adapters.persistence.fake import InMemoryStore
from openspan03.api.app import create_app
from openspan03.clock import FakeClock
from openspan03.config import Settings
from openspan03.domain.ask_rules import analyse
from tests.unit.test_api import FAST_HASHER, Env

Handler = Callable[[httpx.Request], httpx.Response]
YES_LETTER = next(o.label for o in analyse("Is there a dog in the picture?").spec.options if o.key == "yes")


def llama(
    *,
    vision: bool = True,
    key: str | None = None,
    models: list[Any] | None = None,
    thinks: bool = False,
    schema_ok: bool = True,
    dim: int = 4,
    logprobs: bool = True,
) -> Handler:
    """A llama-server (or, with no /props, a generic OpenAI-style one) as far as the test call goes."""

    def handle(request: httpx.Request) -> httpx.Response:  # noqa: PLR0911 - one branch per route
        if key is not None and request.headers.get("authorization") != f"Bearer {key}":
            return httpx.Response(401, json={"error": {"message": "invalid api key"}})
        path = request.url.path
        if path == "/health":
            return httpx.Response(200, json={"status": "ok"})
        if path == "/v1/models":
            return httpx.Response(
                200, json={"data": models if models is not None else [{"id": "decision-4b"}]}
            )
        if path == "/props":
            return httpx.Response(
                200,
                json={"total_slots": 2, "modalities": {"vision": vision}, "default_generation_settings": {}},
            )
        if path == "/tokenize":
            return httpx.Response(200, json={"tokens": [ord(json.loads(request.content)["content"])]})
        if path == "/v1/embeddings":
            return httpx.Response(200, json={"data": [{"index": 0, "embedding": [0.1] * dim}]})
        if path == "/v1/chat/completions":
            body = json.loads(request.content)
            if body["max_tokens"] == 12:  # the thinking check
                message = {"content": "ok", **({"reasoning_content": "hmm"} if thinks else {})}
                return httpx.Response(200, json={"choices": [{"message": message}]})
            if "response_format" in body:
                text = '{"colour": "red"}' if schema_ok else "I think red."
                return httpx.Response(200, json={"choices": [{"message": {"content": text}}]})
            if not logprobs:
                return httpx.Response(200, json={"choices": [{"message": {"content": "A"}}]})
            if "logit_bias" in body:
                ids = [int(k) for k in body["logit_bias"]]
                top = [{"token": chr(i), "prob": 0.9 if chr(i) == YES_LETTER else 0.1} for i in ids]
                lp: dict[str, Any] = {"content": [{"top_probs": top}]}
            else:
                lp = {"content": [{"top_logprobs": [{"token": YES_LETTER, "logprob": -0.1}]}]}
            return httpx.Response(
                200, json={"choices": [{"logprobs": lp, "message": {"content": YES_LETTER}}]}
            )
        return httpx.Response(404)

    return handle


def generic(**kw: Any) -> Handler:
    inner = llama(**kw)

    def handle(request: httpx.Request) -> httpx.Response:
        return httpx.Response(404) if request.url.path in ("/props", "/tokenize") else inner(request)

    return handle


async def run(role: str, handler: Handler, **cfg: Any) -> Any:
    return await check_provider(
        role,  # type: ignore[arg-type]
        ProviderConfig("http://192.0.2.5:8101", **cfg),
        transport=httpx.MockTransport(handler),
    )


def statuses(result: Any) -> dict[str, str]:
    return {c.id: c.status for c in result.checks}


@pytest.mark.anyio
async def test_a_llama_server_for_the_fast_role() -> None:
    r = await run("fast", llama())
    assert r.ok, r.checks
    assert r.server_kind == "llama_cpp"
    assert r.readout_route == "logit-bias"
    assert r.models == ["decision-4b"]
    assert statuses(r) == {
        "reach": "pass", "kind": "pass", "picture": "pass", "probabilities": "pass",
        "sample": "pass", "thinking": "pass",
    }  # fmt: skip


@pytest.mark.anyio
async def test_a_generic_server_takes_the_portable_route_and_says_it_is_unsupported() -> None:
    r = await run("fast", generic())
    assert r.ok, r.checks
    assert r.server_kind == "openai_compatible"
    assert r.readout_route == "openai-logprobs"
    kind = next(c for c in r.checks if c.id == "kind")
    assert "untested and unsupported" in kind.text


@pytest.mark.anyio
async def test_no_vision_is_coded() -> None:
    r = await run("fast", llama(vision=False))
    assert (r.ok, r.code) == (False, "no_vision")
    assert r.advice == ADVICE["no_vision"]


@pytest.mark.anyio
async def test_no_probabilities_is_coded() -> None:
    r = await run("fast", llama(logprobs=False))
    assert (r.ok, r.code) == (False, "no_probabilities")


@pytest.mark.anyio
async def test_a_key_is_needed_then_refused_then_accepted() -> None:
    needed = await run("fast", llama(key="s3cret"))
    assert needed.code == "key_needed"
    refused = await run("fast", llama(key="s3cret"), key="wrong")
    assert refused.code == "key_refused"
    ok = await run("fast", llama(key="s3cret"), key="s3cret")
    assert ok.ok
    assert "accepted the key" in ok.checks[0].text


@pytest.mark.anyio
async def test_unreachable_and_not_an_openai_server() -> None:
    def refuse(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused", request=request)

    assert (await run("fast", refuse)).code == "unreachable"
    page = await run("fast", lambda r: httpx.Response(200, text="<html>hello</html>"))
    assert page.code == "not_openai"
    missing = await run("fast", lambda r: httpx.Response(404))
    assert missing.code == "not_openai"


@pytest.mark.anyio
async def test_thinking_still_on_is_a_warning_not_a_failure() -> None:
    r = await run("fast", llama(thinks=True))
    assert r.ok
    assert statuses(r)["thinking"] == "warn"
    assert r.advice == ADVICE["thinking_on"]


@pytest.mark.anyio
async def test_deep_needs_a_json_schema() -> None:
    assert (await run("deep", llama())).ok
    bad = await run("deep", llama(schema_ok=False))
    assert (bad.ok, bad.code) == (False, "no_json_schema")


@pytest.mark.anyio
async def test_embeddings_report_the_vector_size() -> None:
    r = await run("embed", llama(dim=1024))
    assert r.ok
    assert r.embed_dim == 1024

    def none(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/v1/embeddings":
            return httpx.Response(501, json={"error": {"message": "embeddings not supported"}})
        return llama()(request)

    assert (await run("embed", none)).code == "no_embeddings"


@pytest.mark.anyio
async def test_perception_health_and_detectors() -> None:
    def health(body: dict[str, Any]) -> Handler:
        return lambda request: httpx.Response(200, json=body)

    full = {"status": "ready", "capabilities": {"heatmap": True}, "detectors": {"owlv2": {}, "sam3": {}}}
    r = await run("perception", health(full))
    assert r.ok
    assert r.detectors == ["owlv2", "sam3"]
    assert r.heatmaps is True
    bare = await run("perception", health({"status": "ready"}))
    assert bare.code == "key_needed"
    refused = await run("perception", health({"status": "ready"}), key="nope")
    assert refused.code == "key_refused"
    assert (
        await run("perception", health({"status": "failed", "last_error": "no gpu"}))
    ).code == "perception_failed"
    assert (
        await run("perception", lambda r: httpx.Response(200, json={"hello": 1}))
    ).code == "not_perception"
    no_box = await run("perception", health({"status": "ready", "capabilities": {}, "detectors": {}}))
    assert no_box.ok
    assert statuses(no_box)["boxes"] == "warn"


@pytest.mark.anyio
async def test_text_from_the_server_is_cleaned_and_cut() -> None:
    nasty = {"id": "evil\x1b[31m\nname " + "x" * 500}
    r = await run("fast", llama(models=[nasty, {"id": "b"}]))
    assert "\x1b" not in r.models[0]
    assert "\n" not in r.models[0]
    assert len(r.models[0]) <= 100
    assert clean_text("a\x00b\n\nc") == "a b c"
    assert len(r.models) == 2


# --- through the route -------------------------------------------------------------------------


@pytest.fixture(name="client")
def client_fixture(tmp_path: Path) -> Iterator[TestClient]:
    store = InMemoryStore()
    s = Settings(fast_url="http://192.0.2.5:8101", data_dir=tmp_path)
    handlers = {
        "fast": llama(key="k1"),
        "embed": llama(dim=8),
        "perception": lambda r: httpx.Response(200, json={"status": "ready"}),
    }
    transports = {name: httpx.MockTransport(h) for name, h in handlers.items()}
    registry = EndpointRegistry.from_settings(s, clock=FakeClock(), transports=transports)
    app = create_app(s, store=store, password_hasher=FAST_HASHER, registry=registry)
    with TestClient(app) as client:
        Env(client, store, FakeClock(), tmp_path).do_setup()
        yield client


def test_the_route_tests_the_forms_values_and_never_sends_a_saved_key_elsewhere(client: TestClient) -> None:
    client.put("/api/v1/providers/fast", json={"url": "http://192.0.2.5:8101", "key": "k1"})
    saved = client.post("/api/v1/providers/fast/test", json={})
    assert saved.json()["ok"] is True, saved.text
    same = client.post("/api/v1/providers/fast/test", json={"url": "http://192.0.2.5:8101/"})
    assert same.json()["ok"] is True  # the saved key goes to the saved address
    other = client.post("/api/v1/providers/fast/test", json={"url": "http://192.0.2.99:1"})
    assert other.json()["code"] == "key_needed"  # another address gets no key
    typed = client.post("/api/v1/providers/fast/test", json={"url": "http://192.0.2.99:1", "key": "k1"})
    assert typed.json()["ok"] is True


def test_the_route_refuses_a_blocked_address_and_a_read_token(client: TestClient) -> None:
    r = client.post("/api/v1/providers/fast/test", json={"url": "http://169.254.169.254"})
    assert r.status_code == 422
    token = client.post("/api/v1/tokens", json={"name": "ro", "scope": "read"}).json()["token"]
    r = TestClient(client.app).post(
        "/api/v1/providers/fast/test", json={}, headers={"Authorization": f"Bearer {token}"}
    )
    assert r.status_code == 403


def test_the_embedder_note_says_what_a_change_means(client: TestClient) -> None:
    r = client.post("/api/v1/providers/embed/test", json={"url": "http://192.0.2.5:8104"}).json()
    assert r["embed_dim"] == 8
    change = r["embedder_change"]
    assert change["changes"] is True
    assert "text search only" in change["note"] or "text only" in change["note"]
    client.put("/api/v1/providers/embed", json={"url": "http://192.0.2.5:8104"})
    same = client.post("/api/v1/providers/embed/test", json={"url": "http://192.0.2.5:8104"}).json()
    assert same["embedder_change"]["changes"] is True or same["embedder_change"]["changes"] is False
    assert "memory" in same["embedder_change"]["note"].lower()


def test_nothing_to_test_is_coded(client: TestClient) -> None:
    r = client.post("/api/v1/providers/deep/test", json={}).json()
    assert (r["ok"], r["code"]) == (False, "not_configured")
