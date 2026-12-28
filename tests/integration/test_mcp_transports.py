"""Start the real admin server and talk to it over both supported transports."""

import asyncio
import json
import os
import socket
import sys

import httpx
from fastmcp import Client
from fastmcp.client.transports import StdioTransport, StreamableHttpTransport

RESOURCES = {
    "deployguard://registry",
    "deployguard://policies",
    "deployguard://summary",
    "deployguard://incidents",
}


def server_env(tmp_path, **extra):
    env = {
        k: v for k, v in os.environ.items() if not k.startswith(("MCP_", "NEON_", "DEPLOYGUARD"))
    }
    return env | {"DEPLOYGUARD_HOME": str(tmp_path / "fresh")} | extra


async def exercise(client):
    async with client:
        tools = {tool.name for tool in await client.list_tools()}
        from deployguard import __version__

        assert client.server_info.version == __version__
        assert len(tools) == 62 and "wake_my_apps" in tools
        assert {"discover_deployments", "discover_github_deployments"} <= tools
        assert {str(r.uri) for r in await client.list_resources()} == RESOURCES
        registry = json.loads((await client.read_resource("deployguard://registry"))[0].text)
        assert registry == []
        reply = await client.call_tool("wake_project", {"slug": "fixture-13"})
        assert reply.data["status"] == "confirmation_required"


async def test_stdio_round_trip(tmp_path):
    transport = StdioTransport(
        sys.executable, ["-m", "deployguard.mcp.server"], env=server_env(tmp_path)
    )
    await asyncio.wait_for(exercise(Client(transport)), 90)


async def test_http_round_trip_needs_the_token(tmp_path):
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    env = server_env(
        tmp_path, MCP_TRANSPORT="http", MCP_HTTP_PORT=str(port), MCP_AUTH_TOKEN="round-trip-token"
    )
    server = await asyncio.create_subprocess_exec(
        sys.executable,
        "-m",
        "deployguard.mcp.server",
        env=env,
        stdout=asyncio.subprocess.DEVNULL,
        stderr=asyncio.subprocess.DEVNULL,
    )
    try:
        for _ in range(120):
            assert server.returncode is None
            try:
                _, writer = await asyncio.open_connection("127.0.0.1", port)
                writer.close()
                break
            except OSError:
                await asyncio.sleep(0.5)
        url = f"http://127.0.0.1:{port}/mcp"
        async with httpx.AsyncClient() as anonymous:
            for headers in ({}, {"Authorization": "Bearer wrong"}):
                assert (await anonymous.post(url, json={}, headers=headers)).status_code == 401
        transport = StreamableHttpTransport(
            url, headers={"Authorization": "Bearer round-trip-token"}
        )
        await asyncio.wait_for(exercise(Client(transport)), 60)
    finally:
        if server.returncode is None:
            server.terminate()
        await server.wait()
