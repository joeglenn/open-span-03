# ruff: noqa: PT018
"""Saved model providers: stored with the key encrypted, applied without a restart, winning
over the environment for their role, reset to the environment, refused for the addresses an
inference server never has, and hidden from read-only tokens."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import replace
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient

from openspan03.adapters.inference.endpoints import EndpointRegistry
from openspan03.adapters.persistence.fake import InMemoryStore
from openspan03.api.app import create_app
from openspan03.clock import FakeClock
from openspan03.config import Settings
from tests.unit.test_api import FAST_HASHER, PASSWORD, Env, assert_problem, llama_transport

SECRET = "sk-test-0123456789"
Fixture = tuple[TestClient, EndpointRegistry, InMemoryStore]


def llama_everywhere() -> dict[str, httpx.AsyncBaseTransport]:
    return {
        name: llama_transport(model=f"{name}-model")
        for name in ("fast", "deep", "embed", "fast_hd", "perception")
    }


def make_app(data_dir: Path, store: InMemoryStore, **settings: Any) -> tuple[Any, EndpointRegistry]:
    s = Settings(data_dir=data_dir, **settings)
    registry = EndpointRegistry.from_settings(s, clock=FakeClock(), transports=llama_everywhere())
    return create_app(s, store=store, password_hasher=FAST_HASHER, registry=registry), registry


# What the fake DNS answers; a name that is not here does not resolve.
DNS = {
    "localhost": ["127.0.0.1"],
    "api.example.com": ["198.51.100.7"],
    "llm.home.test": ["192.0.2.30"],
    "169.254.169.254.nip.io": ["169.254.169.254"],  # a name that points at the metadata service
    "mixed.example.com": ["198.51.100.8", "169.254.169.254"],
}


def install_fake_dns(client: TestClient) -> list[str]:
    """The provider policy of the running app resolves through `DNS`; returns the names asked."""
    asked: list[str] = []

    async def resolver(host: str, port: int) -> list[str]:
        asked.append(host)
        if host not in DNS:
            raise OSError(f"no such name: {host}")
        return DNS[host]

    service = client.app.state.providers  # type: ignore[attr-defined]
    service.policy = replace(service.policy, resolver=resolver)
    return asked


@pytest.fixture(name="app")
def app_fixture(tmp_path: Path) -> Iterator[Fixture]:
    store = InMemoryStore()
    app, registry = make_app(
        tmp_path, store, fast_url="http://192.0.2.5:8101", deep_url="http://192.0.2.5:8102"
    )
    with TestClient(app) as client:
        Env(client, store, FakeClock(), tmp_path).do_setup()
        install_fake_dns(client)
        yield client, registry, store


def by_role(client: TestClient) -> dict[str, dict[str, Any]]:
    r = client.get("/api/v1/providers")
    assert r.status_code == 200, r.text
    return {p["role"]: p for p in r.json()["providers"]}


def test_environment_is_the_starting_point(app: Fixture) -> None:
    client, _, _ = app
    roles = by_role(client)
    assert list(roles) == ["fast", "deep", "embed", "fast_hd", "perception"]
    assert roles["fast"]["source"] == "environment"
    assert roles["fast"]["url"] == "http://192.0.2.5:8101"
    assert roles["fast"]["required"] is True
    assert roles["embed"]["source"] == "none"
    assert roles["embed"]["configured"] is False


def test_saving_applies_at_once_and_never_returns_the_key(app: Fixture) -> None:
    client, registry, store = app
    r = client.put(
        "/api/v1/providers/embed",
        json={"url": "http://192.0.2.7:8104/v1/", "key": SECRET, "model": "qwen3-embedding-0.6b"},
    )
    assert r.status_code == 200, r.text
    assert SECRET not in r.text
    body = r.json()
    assert (body["source"], body["has_key"], body["url"]) == ("saved", True, "http://192.0.2.7:8104")
    assert body["model"] == "qwen3-embedding-0.6b"
    endpoint = registry.get("embed")
    assert endpoint is not None
    assert endpoint.client.key == SECRET
    assert endpoint.client.base_url == "http://192.0.2.7:8104"
    assert endpoint.capabilities.model == "qwen3-embedding-0.6b"  # the admin's name wins
    assert body["state"] == "ready"  # probed before the answer
    assert SECRET not in client.get("/api/v1/providers").text
    assert SECRET not in client.get("/api/v1/system/status").text

    async def stored(uow: Any) -> Any:
        return await uow.settings.get("providers")

    raw = Env(client, store, FakeClock(), Path()).read(stored)
    assert SECRET not in str(raw)
    assert raw["embed"]["key_encrypted"]


def test_saved_wins_and_reset_returns_to_the_environment(app: Fixture) -> None:
    client, registry, _ = app
    r = client.put("/api/v1/providers/fast", json={"url": "http://192.0.2.9:9000", "model": "m1"})
    assert r.json()["source"] == "saved"
    fast = registry.get("fast")
    assert fast is not None
    assert fast.client.base_url == "http://192.0.2.9:9000"
    r = client.delete("/api/v1/providers/fast")
    assert r.status_code == 200
    assert (r.json()["source"], r.json()["url"]) == ("environment", "http://192.0.2.5:8101")
    fast = registry.get("fast")
    assert fast is not None
    assert fast.client.base_url == "http://192.0.2.5:8101"
    assert fast.model_override is None


def test_an_optional_role_can_be_switched_off_over_the_environment(app: Fixture) -> None:
    client, registry, _ = app
    assert registry.get("deep") is not None
    r = client.put("/api/v1/providers/deep", json={"url": None})
    assert r.status_code == 200
    assert (r.json()["source"], r.json()["configured"]) == ("saved", False)
    assert r.json()["environment_url"] == "http://192.0.2.5:8102"
    assert registry.get("deep") is None
    client.delete("/api/v1/providers/deep")
    assert registry.get("deep") is not None


def test_the_fast_model_cannot_be_switched_off(app: Fixture) -> None:
    client, registry, _ = app
    assert_problem(client.put("/api/v1/providers/fast", json={"url": None}), 422, "request.invalid")
    assert registry.get("fast") is not None


def test_the_saved_key_stays_only_for_the_same_address(app: Fixture) -> None:
    client, registry, _ = app
    client.put("/api/v1/providers/deep", json={"url": "http://192.0.2.6:1", "key": SECRET})
    r = client.put("/api/v1/providers/deep", json={"url": "http://192.0.2.6:1/", "model": "x"})
    assert r.json()["has_key"] is True  # same address, key not sent: kept
    r = client.put("/api/v1/providers/deep", json={"url": "http://192.0.2.7:1"})
    assert r.json()["has_key"] is False  # another address never receives the old key
    deep = registry.get("deep")
    assert deep is not None
    assert deep.client.key is None
    client.put("/api/v1/providers/deep", json={"url": "http://192.0.2.7:1", "key": SECRET})
    r = client.put("/api/v1/providers/deep", json={"url": "http://192.0.2.7:1", "key": ""})
    assert r.json()["has_key"] is False  # an empty key removes it


@pytest.mark.parametrize(
    ("url", "ok"),
    [
        ("http://127.0.0.1:8101", True),  # same machine
        ("http://localhost:8101", True),
        ("http://192.0.2.20:8101", True),  # private LAN
        ("https://api.example.com", True),
        ("http://169.254.169.254/latest", False),  # cloud metadata
        ("http://metadata.google.internal", False),
        ("http://0.0.0.0:80", False),
        ("http://224.0.0.1", False),
        ("ftp://host/x", False),
        ("http://user:pw@host:80", False),
        ("http://host:80/?token=1", False),
        ("not a url", False),
    ],
)
def test_address_policy(url: str, ok: bool, app: Fixture) -> None:
    client, _, _ = app
    r = client.put("/api/v1/providers/embed", json={"url": url})
    if ok:
        assert r.status_code == 200, r.text
    else:
        assert r.status_code == 422, r.text
        assert r.json()["code"] in {"url.rejected", "request.invalid"}


def test_a_model_name_is_checked(app: Fixture) -> None:
    client, _, _ = app
    assert_problem(
        client.put("/api/v1/providers/embed", json={"url": "http://192.0.2.1:1", "model": "a b"}),
        422,
        "request.invalid",
    )


def test_a_read_only_token_reads_without_keys_and_cannot_change(app: Fixture) -> None:
    client, _, _ = app
    client.put("/api/v1/providers/deep", json={"url": "http://192.0.2.6:1", "key": SECRET})
    token = client.post("/api/v1/tokens", json={"name": "ro", "scope": "read"}).json()["token"]
    headers = {"Authorization": f"Bearer {token}"}
    anon = TestClient(client.app)  # no session cookie: only the token
    r = anon.get("/api/v1/providers", headers=headers)
    assert r.status_code == 200
    assert SECRET not in r.text
    assert_problem(
        anon.put("/api/v1/providers/deep", json={"url": "http://192.0.2.8:1"}, headers=headers),
        403,
        "token.read_only",
    )
    assert_problem(anon.delete("/api/v1/providers/deep", headers=headers), 403, "token.read_only")


def test_saved_providers_come_back_after_a_restart(tmp_path: Path) -> None:
    store = InMemoryStore()
    app, _ = make_app(tmp_path, store, fast_url="http://192.0.2.5:8101")
    with TestClient(app) as client:
        Env(client, store, FakeClock(), tmp_path).do_setup()
        client.put("/api/v1/providers/perception", json={"url": "http://192.0.2.5:8103", "key": SECRET})
    app2, registry2 = make_app(tmp_path, store, fast_url="http://192.0.2.5:8101")
    with TestClient(app2) as client2:
        endpoint = registry2.get("perception")
        assert endpoint is not None
        assert endpoint.client.key == SECRET  # decrypted with the same secret key
        client2.post("/api/v1/auth/login", json={"username": "admin", "password": PASSWORD})
        assert by_role(client2)["perception"]["source"] == "saved"


# --- host names are resolved: the policy applies to every address a name gives -------------------


@pytest.mark.parametrize("name", ["169.254.169.254.nip.io", "mixed.example.com"])
def test_a_name_that_resolves_to_a_metadata_address_is_refused_and_nothing_is_saved(
    name: str, app: Fixture
) -> None:
    client, registry, _ = app
    r = client.put("/api/v1/providers/embed", json={"url": f"http://{name}:8104"})
    assert_problem(r, 422, "url.rejected")
    assert "169.254.169.254" in r.json()["detail"] and name in r.json()["detail"]
    assert by_role(client)["embed"]["source"] == "none"
    assert registry.get("embed") is None


def test_a_name_that_resolves_to_a_private_or_loopback_address_is_saved(app: Fixture) -> None:
    client, _, _ = app
    for name, ip in (("llm.home.test", "192.0.2.30"), ("localhost", "127.0.0.1")):
        r = client.put("/api/v1/providers/deep", json={"url": f"http://{name}:8102"})
        assert r.status_code == 200, r.text
        assert r.json()["address_warning"] is None, (name, ip)


def test_a_name_that_does_not_resolve_is_saved_with_a_warning(app: Fixture) -> None:
    """A provider may be down, or its name not known yet, when it is configured."""
    client, registry, _ = app
    r = client.put("/api/v1/providers/deep", json={"url": "http://not-yet.home.test:8102"})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["source"] == "saved" and body["url"] == "http://not-yet.home.test:8102"
    assert "not-yet.home.test" in body["address_warning"] and "saved anyway" in body["address_warning"]
    assert registry.get("deep") is not None
    assert by_role(client)["deep"]["address_warning"] is None  # only the answer to the save carries it


def test_an_address_written_as_numbers_needs_no_lookup(app: Fixture) -> None:
    client, _, _ = app
    asked = install_fake_dns(client)
    r = client.put("/api/v1/providers/deep", json={"url": "http://192.0.2.77:8102"})
    assert r.status_code == 200 and r.json()["address_warning"] is None
    assert asked == []


def test_the_test_call_resolves_too(app: Fixture) -> None:
    client, _, _ = app
    asked = install_fake_dns(client)
    assert_problem(
        client.post("/api/v1/providers/fast/test", json={"url": "http://169.254.169.254.nip.io:8101"}),
        422,
        "url.rejected",
    )
    assert asked == ["169.254.169.254.nip.io"]
    unresolved = client.post("/api/v1/providers/fast/test", json={"url": "http://not-yet.home.test:8101"})
    assert unresolved.status_code == 200, unresolved.text  # the test itself says what it finds
    saved_name = client.post("/api/v1/providers/fast/test", json={})  # what is in force: a literal address
    assert saved_name.status_code == 200
