import pytest

from app.url_guard import BlockedAddressError, resolve_public_address


@pytest.mark.parametrize(
    "url",
    [
        "http://127.0.0.1/hook",
        "http://localhost:6379/",
        "http://10.0.0.5/",
        "http://192.168.1.1/",
        "http://169.254.169.254/latest/meta-data",
        "http://[::1]/",
        "http://[::ffff:127.0.0.1]/",
        "http://0.0.0.0/",
    ],
)
async def test_internal_addresses_are_blocked(url: str) -> None:
    with pytest.raises(BlockedAddressError):
        await resolve_public_address(url, allowed_hosts=[])


async def test_public_address_is_returned_for_pinning() -> None:
    assert await resolve_public_address("https://8.8.8.8/hook", allowed_hosts=[]) == "8.8.8.8"


async def test_allowed_host_skips_the_check() -> None:
    assert await resolve_public_address("http://localhost/", allowed_hosts=["localhost"]) is None
