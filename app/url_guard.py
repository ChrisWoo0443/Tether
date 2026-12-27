import asyncio
import ipaddress
import socket

import httpx


class BlockedAddressError(ValueError):
    pass


async def resolve_public_address(url: str, allowed_hosts: list[str]) -> str | None:
    """Return the address to connect to, or None for an allow-listed host."""
    parsed = httpx.URL(url)
    host = parsed.raw_host.decode("ascii")
    if host in allowed_hosts:
        return None
    infos = await asyncio.get_running_loop().getaddrinfo(
        host, parsed.port, type=socket.SOCK_STREAM
    )
    addresses = [info[4][0] for info in infos]
    for address in addresses:
        ip = ipaddress.ip_address(address)
        if not ip.is_global or ip.is_multicast:
            raise BlockedAddressError(f"{host} resolves to a non-public address")
    return addresses[0]
