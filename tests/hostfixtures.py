"""Replay recorded host responses (``tests/fixtures/<host>/``) through an ``httpx.MockTransport``.

A test builds a ``Replay`` with routes: ``(method, url-regex) -> handler``. A handler is either a
``Fixture`` (a recorded file, status and headers), or a callable taking the request and returning an
``httpx.Response``. Every request is recorded in ``replay.requests`` so tests can assert what was asked
(Range headers, query parameters). Unmatched requests fail loudly: plugin tests never reach the network.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx

from ferryarr.hosts.base import PluginContext

FIXTURES = Path(__file__).parent / "fixtures"


def fixture_path(host: str, name: str) -> Path:
    return FIXTURES / host / name


def load(host: str, name: str) -> bytes:
    return fixture_path(host, name).read_bytes()


@dataclass
class Fixture:
    host: str
    name: str
    status: int = 200
    headers: dict[str, str] = field(default_factory=dict)

    def response(self, request: httpx.Request) -> httpx.Response:
        body = load(self.host, self.name)
        headers = dict(self.headers)
        if "content-type" not in {k.lower() for k in headers}:
            headers["Content-Type"] = _guess_type(self.name)
        return httpx.Response(self.status, headers=headers, content=body, request=request)


def _guess_type(name: str) -> str:
    if name.endswith(".json"):
        return "application/json"
    if name.endswith((".html", ".htm")):
        return "text/html; charset=utf-8"
    return "application/octet-stream"


def bytes_response(
    request: httpx.Request, data: bytes, *, headers: dict[str, str] | None = None, ranges: bool = True
) -> httpx.Response:
    """Serve ``data`` honouring a ``Range: bytes=N-`` header (206) when ``ranges`` is true."""
    hdrs = {"Content-Type": "application/octet-stream", **(headers or {})}
    rng = request.headers.get("range")
    if ranges:
        hdrs["Accept-Ranges"] = "bytes"
    if ranges and rng:
        m = re.fullmatch(r"bytes=(\d+)-(\d*)", rng.strip())
        if m:
            start = int(m.group(1))
            end = int(m.group(2)) + 1 if m.group(2) else len(data)
            end = min(end, len(data))
            if start >= len(data):
                return httpx.Response(416, headers={"Content-Range": f"bytes */{len(data)}"}, request=request)
            hdrs["Content-Range"] = f"bytes {start}-{end - 1}/{len(data)}"
            return httpx.Response(206, headers=hdrs, content=data[start:end], request=request)
    return httpx.Response(200, headers=hdrs, content=data, request=request)


Handler = Fixture | Callable[[httpx.Request], httpx.Response]


class Replay:
    def __init__(self, routes: list[tuple[str, str, Handler]] | None = None) -> None:
        self.routes: list[tuple[str, re.Pattern[str], Handler]] = []
        self.requests: list[httpx.Request] = []
        for method, pattern, handler in routes or []:
            self.add(method, pattern, handler)

    def add(self, method: str, pattern: str, handler: Handler) -> Replay:
        self.routes.append((method.upper(), re.compile(pattern), handler))
        return self

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        url = str(request.url)
        for method, rx, handler in self.routes:
            if method in (request.method, "*") and rx.search(url):
                if isinstance(handler, Fixture):
                    return handler.response(request)
                return handler(request)
        raise AssertionError(f"unexpected request {request.method} {url}")

    def client(self, **kw: Any) -> httpx.AsyncClient:
        return httpx.AsyncClient(transport=httpx.MockTransport(self), follow_redirects=True, timeout=10, **kw)

    def ctx(
        self, *, base_urls: dict[str, str] | None = None, creds: dict[str, str] | None = None
    ) -> PluginContext:
        ctx = PluginContext(client=self.client(), base_urls=base_urls or {})
        if creds:
            ctx.credentials = lambda _name: dict(creds)
        return ctx

    def urls(self, method: str | None = None) -> list[str]:
        return [str(r.url) for r in self.requests if method is None or r.method == method]


async def collect(plugin: Any, remote_file: Any, dest: Path, offset: int = 0) -> list[int]:
    """Download ``remote_file`` to ``dest`` and return the progress increments."""
    seen: list[int] = []
    await plugin.download(remote_file, dest, seen.append, offset=offset)
    return seen
