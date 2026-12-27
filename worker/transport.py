import httpx


class PerHostTransport(httpx.AsyncBaseTransport):
    """Connection reuse that never shares a TLS connection between hostnames.

    Pinned requests are addressed by IP, so httpx's own pool cannot tell hostnames apart.
    """

    def __init__(self, limits: httpx.Limits) -> None:
        self._limits = limits
        self._ssl_context = httpx.create_ssl_context()
        # shortcut: one pool per HTTPS hostname is kept until shutdown, evict idle ones
        # if a worker ever serves thousands of hostnames.
        self._pools: dict[str | None, httpx.AsyncHTTPTransport] = {}

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        secure = request.url.scheme == "https"
        hostname = request.extensions.get("sni_hostname") if secure else None
        pool = self._pools.get(hostname)
        if pool is None:
            pool = self._pools[hostname] = httpx.AsyncHTTPTransport(
                verify=self._ssl_context, limits=self._limits
            )
        return await pool.handle_async_request(request)

    async def aclose(self) -> None:
        for pool in self._pools.values():
            await pool.aclose()
