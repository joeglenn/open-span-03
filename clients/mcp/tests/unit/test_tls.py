"""TLS settings against a real server with a self-signed certificate: --insecure must hold for the
WebSocket (wait_for, live frames) as it does for the REST calls."""

import ssl
import subprocess
from pathlib import Path

import pytest
import websockets
from websockets.asyncio.server import ServerConnection

from openspan03_mcp.client import ApiClient
from openspan03_mcp.config import Config, Secret
from openspan03_mcp.errors import OpenSpan03Error
from tests.unit.fake_api import TOKEN


@pytest.fixture(name="cert")
def self_signed(tmp_path: Path) -> tuple[Path, Path]:
    cert, key = tmp_path / "c.pem", tmp_path / "k.pem"
    command = (
        f"openssl req -x509 -newkey rsa:2048 -nodes -days 2 -subj /CN=api.test -keyout {key} -out {cert}"
    )
    subprocess.run(command.split(), check=True, capture_output=True)
    return cert, key


async def test_insecure_skips_verification_for_rest_and_websocket(cert: tuple[Path, Path]) -> None:
    server_ssl = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    server_ssl.load_cert_chain(*cert)

    async def hello(ws: ServerConnection) -> None:
        await ws.send("hello")

    async with websockets.serve(hello, "127.0.0.1", 0, ssl=server_ssl) as server:
        url = f"https://127.0.0.1:{next(iter(server.sockets)).getsockname()[1]}"
        insecure = ApiClient(Config(base_url=url, token=Secret(TOKEN), tls_verify=False))
        async with insecure.ws_connect("/ws/runs/abc") as ws:
            assert await ws.recv() == "hello"
        # the TLS handshake passes; a WebSocket server then refuses the plain request (426)
        assert (await insecure.raw("GET", "/auth/me", ok=(426,))).status_code == 426
        await insecure.aclose()

        verifying = ApiClient(Config(base_url=url, token=Secret(TOKEN)))
        with pytest.raises(ssl.SSLCertVerificationError):
            async with verifying.ws_connect("/ws/runs/abc"):
                pass
        with pytest.raises(OpenSpan03Error, match="CERTIFICATE_VERIFY_FAILED"):
            await verifying.get("/auth/me")
        await verifying.aclose()
