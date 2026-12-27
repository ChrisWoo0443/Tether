import asyncio

import httpx

from worker.transport import PerHostTransport


async def test_reuses_connections() -> None:
    connections = 0

    async def serve(reader, writer) -> None:
        nonlocal connections
        connections += 1
        try:
            while await reader.readuntil(b"\r\n\r\n"):
                writer.write(b"HTTP/1.1 200 OK\r\nContent-Length: 0\r\n\r\n")
        except (asyncio.IncompleteReadError, ConnectionError):
            writer.close()

    server = await asyncio.start_server(serve, "127.0.0.1", 0)
    url = f"http://127.0.0.1:{server.sockets[0].getsockname()[1]}/"
    async with server, httpx.AsyncClient(transport=PerHostTransport(httpx.Limits())) as client:
        await client.get(url)
        await client.get(url)

    assert connections == 1


async def test_https_hostnames_sharing_an_ip_get_separate_pools(monkeypatch) -> None:
    used = []

    async def fake_send(self, request):
        used.append(self)
        return httpx.Response(200)

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", fake_send)
    async with httpx.AsyncClient(transport=PerHostTransport(httpx.Limits())) as client:
        for hostname in ["one.example.com", "two.example.com", "one.example.com"]:
            await client.get("https://8.8.8.8/", extensions={"sni_hostname": hostname})

    assert used[0] is used[2]
    assert used[0] is not used[1]
