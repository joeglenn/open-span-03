"""The real MCP server (a subprocess) against the real backend, over stdio and over streamable HTTP."""

import os
import socket
import subprocess
import sys
import time
from pathlib import Path

import httpx
import pytest
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from mcp.client.streamable_http import streamable_http_client

from tests.integration.conftest import SRC
from tests.integration.flow import Agent, drive

READ_TOOLS = {
    "list_streams",
    "list_public_cams",
    "list_camera_templates",
    "list_asks",
    "get_answers",
    "wait_for",
    "recent_events",
    "get_frame",
    "search_memory",
    "system_status",
}


def server_env(api_url: str, token_file: Path) -> dict[str, str]:
    return {
        "PATH": os.environ.get("PATH", ""),
        "PYTHONPATH": str(SRC),
        "OPENSPAN03_URL": api_url,
        "OPENSPAN03_API_TOKEN_FILE": str(token_file),
    }


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


@pytest.mark.usefixtures("real_clip")
async def test_flow_over_stdio(
    api_url: str,
    token: str,
    token_file: Path,
    rtsp_url: str,
    streams_to_delete: list[str],
    out_dir: Path | None,
    tmp_path: Path,
) -> None:
    errlog = (tmp_path / "server.stderr").open("w+")
    params = StdioServerParameters(
        command=sys.executable, args=["-m", "openspan03_mcp"], env=server_env(api_url, token_file)
    )
    async with stdio_client(params, errlog=errlog) as (read, write), ClientSession(read, write) as session:
        await session.initialize()
        agent = Agent(session, token, out_dir)
        await drive(agent, rtsp_url, streams_to_delete)
        agent.save("flow-stdio")
    errlog.seek(0)
    assert token not in errlog.read(), "the token must never reach the server's own log"


@pytest.mark.usefixtures("real_clip")
async def test_flow_over_streamable_http(
    api_url: str,
    token: str,
    token_file: Path,
    rtsp_url: str,
    streams_to_delete: list[str],
    out_dir: Path | None,
    tmp_path: Path,
) -> None:
    port = free_port()
    secret = tmp_path / "http-token"
    secret.write_text("mcp-http-bearer-token-for-the-test\n")
    log = (tmp_path / "http.log").open("w+")
    proc = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "openspan03_mcp",
            "--transport",
            "http",
            "--host",
            "0.0.0.0",
            "--port",
            str(port),
            "--http-token-file",
            str(secret),
        ],
        env=server_env(api_url, token_file),
        stdout=log,
        stderr=log,
    )
    url = f"http://127.0.0.1:{port}/mcp"
    try:
        for _ in range(60):
            try:
                httpx.get(url, timeout=1)
                break
            except httpx.TransportError:
                time.sleep(0.5)
        # it listens beyond this machine, so it demands its own bearer token
        assert httpx.post(url, json={}, timeout=5).status_code == 401
        assert (
            httpx.post(url, json={}, headers={"Authorization": "Bearer wrong"}, timeout=5).status_code == 401
        )
        headers = {"Authorization": "Bearer mcp-http-bearer-token-for-the-test"}
        async with (
            httpx.AsyncClient(headers=headers, timeout=60) as http_client,
            streamable_http_client(url, http_client=http_client) as (read, write, _),
            ClientSession(read, write) as session,
        ):
            await session.initialize()
            agent = Agent(session, token, out_dir)
            await drive(agent, rtsp_url, streams_to_delete)
            agent.save("flow-http")
    finally:
        proc.terminate()
        proc.wait(timeout=15)
    log.seek(0)
    text = log.read()
    assert token not in text and "mcp-http-bearer-token" not in text


async def test_read_only_server_over_stdio_cannot_write(
    api_url: str, token: str, token_file: Path, rtsp_url: str
) -> None:
    params = StdioServerParameters(
        command=sys.executable,
        args=["-m", "openspan03_mcp", "--read-only"],
        env=server_env(api_url, token_file),
    )
    async with stdio_client(params) as (read, write), ClientSession(read, write) as session:
        await session.initialize()
        names = {t.name for t in (await session.list_tools()).tools}
        assert names == READ_TOOLS
        agent = Agent(session, token)
        assert (await agent.call("system_status"))["fast_model_up"] is True
        result = await session.call_tool("add_stream", {"url": rtsp_url})
        assert result.isError
    with httpx.Client(base_url=api_url + "/api/v1", headers={"Authorization": f"Bearer {token}"}) as c:
        assert not any(s["name"].startswith("rtsp/") for s in c.get("/streams").json())  # nothing was created


def test_check_command_and_bad_token(api_url: str, token_file: Path, tmp_path: Path) -> None:
    env = {**server_env(api_url, token_file)}
    ok = subprocess.run(
        [sys.executable, "-m", "openspan03_mcp", "--check"],
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert ok.returncode == 0 and '"ok": true' in ok.stdout and '"via": "token"' in ok.stdout
    bad = tmp_path / "bad"
    bad.write_text("osp_not_a_real_token_value\n")
    run = subprocess.run(
        [sys.executable, "-m", "openspan03_mcp", "--check"],
        env={**env, "OPENSPAN03_API_TOKEN_FILE": str(bad)},
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert (
        run.returncode == 1
        and "auth.required" in run.stderr
        and "osp_not_a_real" not in run.stderr + run.stdout
    )


@pytest.mark.parametrize("flag", ["--insecure"])
def test_insecure_flag_is_accepted(api_url: str, token_file: Path, flag: str) -> None:
    run = subprocess.run(
        [sys.executable, "-m", "openspan03_mcp", flag, "--check"],
        env=server_env(api_url, token_file),
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert run.returncode == 0
