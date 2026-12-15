"""The egress proxy's refusals are visible in system status (review 2, finding 7)."""

from __future__ import annotations

import asyncio
from pathlib import Path

from openspan03.adapters.persistence.fake import InMemoryStore
from tests.unit.api_support import Api, make_api


def test_system_status_counts_what_the_egress_proxy_refused(tmp_path: Path) -> None:
    store = InMemoryStore()
    client, backend = make_api(tmp_path, store)
    with client:
        api = Api(client, store, tmp_path, backend)
        api.login()
        before = client.get("/api/v1/system/status").json()["egress"]
        assert before["cameras"]["refused_by_policy"] == 0
        assert before["pages"]["refused_by_policy"] == 0
        proxy = client.app.state.egress  # type: ignore[attr-defined]

        async def refused_connect() -> bytes:
            host, port = proxy.url.removeprefix("http://").split(":")
            reader, writer = await asyncio.open_connection(host, int(port))
            writer.write(b"CONNECT 169.254.169.254:443 HTTP/1.1\r\n\r\n")
            await writer.drain()
            data = await asyncio.wait_for(reader.read(200), 5)
            writer.close()
            return data

        assert client.portal is not None
        assert client.portal.call(refused_connect).startswith(b"HTTP/1.1 451")
        after = client.get("/api/v1/system/status").json()["egress"]
    assert after["cameras"]["refused_by_policy"] == 1
    assert after["cameras"]["last_refused_host"] == "169.254.169.254"
    assert "metadata" in after["cameras"]["last_refusal"]
    assert after["pages"]["refused_by_policy"] == 0
