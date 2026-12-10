"""SSRF guard: private, loopback and link-local destinations are blocked unless ALLOW_PRIVATE_URLS."""

from __future__ import annotations

import socket

import httpx
import pytest

from ferryarr.hosts.base import PluginContext
from ferryarr.hosts.http import GenericHttpPlugin
from ferryarr.hosts.netguard import BlockedDestination, is_public_ip, make_client
from tests.conftest import FakeHost


@pytest.mark.parametrize(
    "addr",
    [
        "127.0.0.1",
        "10.1.2.3",
        "172.16.0.1",
        "192.168.1.10",
        "169.254.169.254",
        "0.0.0.0",
        "100.64.0.1",
        "::1",
        "fe80::1",
        "fd00::1",
        "::ffff:127.0.0.1",
        "::ffff:192.168.0.1",
        "224.0.0.1",
    ],
)
def test_private_addresses_are_not_public(addr: str) -> None:
    assert not is_public_ip(addr)


@pytest.mark.parametrize("addr", ["1.1.1.1", "8.8.8.8", "2606:4700:4700::1111"])
def test_public_addresses(addr: str) -> None:
    assert is_public_ip(addr)


@pytest.mark.parametrize("host", ["127.0.0.1", "localhost", "[::1]", "169.254.169.254"])
async def test_blocks_literal_and_localhost(host: str) -> None:
    async with make_client(allow_private=False, timeout=5, user_agent="t") as client:
        with pytest.raises(BlockedDestination):
            await client.get(f"http://{host}:9/x")


async def test_blocks_dns_name_resolving_to_private(monkeypatch: pytest.MonkeyPatch) -> None:
    real = socket.getaddrinfo

    def fake_getaddrinfo(host, port, *args, **kwargs):  # type: ignore[no-untyped-def]
        if host == "innocent.example.com":
            return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("192.168.7.7", port))]
        if host == "mixed.example.com":
            return [
                (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.215.14", port)),
                (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("10.0.0.5", port)),
            ]
        return real(host, port, *args, **kwargs)

    monkeypatch.setattr(socket, "getaddrinfo", fake_getaddrinfo)
    async with make_client(allow_private=False, timeout=5, user_agent="t") as client:
        with pytest.raises(BlockedDestination) as exc:
            await client.get("https://innocent.example.com/file.bin")
        assert exc.value.addr == "192.168.7.7"
        with pytest.raises(BlockedDestination):
            await client.get("https://mixed.example.com/file.bin")


async def test_blocks_redirect_to_private(fh: FakeHost) -> None:
    """A public URL that redirects to a private address is caught at connect time."""

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(302, headers={"Location": fh.url(10, "secret.bin")})

    # The first hop is mocked (public); the redirect target goes through the guarded transport.
    async with make_client(allow_private=False, timeout=5, user_agent="t") as client:
        guarded = client._transport

        class Router(httpx.AsyncBaseTransport):
            async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
                if request.url.host == "public.example.com":
                    return handler(request)
                return await guarded.handle_async_request(request)

        client._transport = Router()
        with pytest.raises(BlockedDestination):
            await client.get("https://public.example.com/dl")
    assert not fh.stats.gets


async def test_allow_private_urls_lifts_the_block(fh: FakeHost) -> None:
    url = fh.url(1234, "ok.bin")
    async with make_client(allow_private=False, timeout=5, user_agent="t") as client:
        with pytest.raises(BlockedDestination):
            await GenericHttpPlugin(PluginContext(client)).resolve(url)
    async with make_client(allow_private=True, timeout=5, user_agent="t") as client:
        (rf,) = await GenericHttpPlugin(PluginContext(client)).resolve(url)
        assert rf.size == 1234


async def test_engine_marks_blocked_link_failed(fh: FakeHost, tmp_path, harness_factory) -> None:
    from ferryarr.db.models import Link, LinkState
    from tests.conftest import make_settings, wait_for

    h = await harness_factory(make_settings(tmp_path, allow_private_urls=False))
    pid = h.engine.create_package("ssrf", [fh.url(10, "x.bin")])

    def link_state() -> Link | None:
        with h.sessions() as s:
            link = s.query(Link).filter_by(package_id=pid).one()
            return link if link.state == LinkState.failed else None

    link = await wait_for(link_state, what="link failed")
    assert "blocked destination" in (link.error or "")
    assert not fh.stats.gets and not fh.stats.heads
