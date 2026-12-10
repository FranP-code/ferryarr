"""SSRF guard.

Every outgoing connection made by host plugins goes through ``GuardedBackend``: the destination host is
resolved, every resolved address is checked, and the socket connects to a vetted address. Checking at
connect time (not just on the pasted URL) also covers redirects and DNS names that resolve to private
addresses. ``FERRYARR_ALLOW_PRIVATE_URLS=true`` turns it off.
"""

from __future__ import annotations

import asyncio
import ipaddress
import socket
import ssl
from collections.abc import Iterable
from typing import Any

import certifi
import httpcore
import httpx
from httpcore._backends.anyio import AnyIOBackend


class BlockedDestination(httpx.ConnectError):
    """The destination resolves to a private, loopback, link-local or otherwise internal address."""

    def __init__(self, host: str, addr: str) -> None:
        super().__init__(f"blocked destination {host} ({addr}): private address")
        self.host = host
        self.addr = addr


def is_public_ip(addr: str) -> bool:
    ip = ipaddress.ip_address(addr)
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    return ip.is_global and not ip.is_multicast


async def resolve_host(host: str, port: int) -> list[str]:
    host = host.strip("[]")
    try:
        ipaddress.ip_address(host)
        return [host]
    except ValueError:
        pass
    loop = asyncio.get_running_loop()
    infos = await loop.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    seen: list[str] = []
    for *_ignored, sockaddr in infos:
        addr = str(sockaddr[0])
        if addr not in seen:
            seen.append(addr)
    return seen


async def check_host(host: str, port: int = 443) -> list[str]:
    """Resolve ``host`` and raise ``BlockedDestination`` if any address isn't public."""
    try:
        addrs = await resolve_host(host, port)
    except OSError as exc:
        raise httpx.ConnectError(f"cannot resolve {host}: {exc}") from exc
    for addr in addrs:
        if not is_public_ip(addr):
            raise BlockedDestination(host, addr)
    return addrs


class GuardedBackend(httpcore.AsyncNetworkBackend):
    def __init__(self) -> None:
        self._inner = AnyIOBackend()

    async def connect_tcp(
        self,
        host: str,
        port: int,
        timeout: float | None = None,
        local_address: str | None = None,
        socket_options: Iterable[Any] | None = None,
    ) -> httpcore.AsyncNetworkStream:
        addrs = await check_host(host, port)
        last: Exception | None = None
        for addr in addrs:
            try:
                return await self._inner.connect_tcp(
                    addr, port, timeout=timeout, local_address=local_address, socket_options=socket_options
                )
            except (httpcore.ConnectError, httpcore.ConnectTimeout) as exc:
                last = exc
        assert last is not None
        raise last

    async def connect_unix_socket(
        self, path: str, timeout: float | None = None, socket_options: Iterable[Any] | None = None
    ) -> httpcore.AsyncNetworkStream:  # pragma: no cover - never used by plugins
        raise httpcore.ConnectError("unix sockets are not allowed")

    async def sleep(self, seconds: float) -> None:
        await self._inner.sleep(seconds)


class GuardedTransport(httpx.AsyncHTTPTransport):
    def __init__(self, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        # certifi's CA bundle, like a plain httpx client (the OS store can be empty, e.g. uv Python on macOS).
        ctx = ssl.create_default_context(cafile=certifi.where())
        self._pool = httpcore.AsyncConnectionPool(ssl_context=ctx, network_backend=GuardedBackend())


def make_client(*, allow_private: bool, timeout: float, user_agent: str) -> httpx.AsyncClient:
    """The shared HTTP client for host plugins."""
    transport: httpx.AsyncBaseTransport = httpx.AsyncHTTPTransport() if allow_private else GuardedTransport()
    return httpx.AsyncClient(
        transport=transport,
        timeout=httpx.Timeout(timeout, connect=min(timeout, 15.0)),
        follow_redirects=True,
        headers={"User-Agent": user_agent},
        trust_env=False,
    )
