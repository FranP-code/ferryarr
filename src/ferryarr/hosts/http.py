"""Generic HTTP(S) direct links. Matches any http(s) URL, so it's registered last."""

from __future__ import annotations

import inspect
import re
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from pathlib import Path
from urllib.parse import urlsplit

import httpx

from ferryarr.hosts.base import (
    Capabilities,
    HostPlugin,
    Offline,
    ProgressCallback,
    QuotaExceeded,
    RangeNotSupported,
    RemoteFile,
    TemporarilyUnavailable,
    Unsupported,
)
from ferryarr.hosts.filenames import pick_filename

_CONTENT_RANGE = re.compile(r"bytes\s+(\d+)-(\d+)/(\d+|\*)")


def parse_retry_after(value: str | None) -> float | None:
    if not value:
        return None
    value = value.strip()
    if value.isdigit():
        return float(value)
    try:
        when = parsedate_to_datetime(value)
    except (TypeError, ValueError):
        return None
    if when.tzinfo is None:
        when = when.replace(tzinfo=UTC)
    return max(0.0, (when - datetime.now(UTC)).total_seconds())


def raise_for_status(resp: httpx.Response) -> None:
    code = resp.status_code
    if code in (404, 410):
        raise Offline(f"HTTP {code}")
    if code == 429:
        raise QuotaExceeded(f"HTTP {code}", parse_retry_after(resp.headers.get("retry-after")) or 60.0)
    if code == 503 and resp.headers.get("retry-after"):
        raise TemporarilyUnavailable(f"HTTP {code}", parse_retry_after(resp.headers.get("retry-after")))
    if code in (401, 403):
        # Many hosts answer 403 to hotlinking; retrying is pointless. Treat as permanent.
        raise Unsupported(f"HTTP {code}: access denied")
    resp.raise_for_status()


ResponseCheck = Callable[[httpx.Response], Awaitable[None]]
"""Inspects a download response before anything is written (raise a typed error to refuse it)."""


async def report(progress: ProgressCallback, n: int) -> None:
    result = progress(n)
    if inspect.isawaitable(result):
        await result


async def stream_download(
    client: httpx.AsyncClient,
    url: str,
    dest_path: Path,
    progress: ProgressCallback,
    offset: int = 0,
    *,
    headers: dict[str, str] | None = None,
    check: ResponseCheck | None = None,
) -> httpx.Response:
    """GET ``url`` into ``dest_path``, appending from ``offset`` with a Range request.

    Raises ``RangeNotSupported`` (before writing anything) if the server ignores the range, and the typed
    errors of ``raise_for_status``. ``check`` sees the response first (headers only) and may raise, for
    example on an HTML interstitial served with status 200.
    """
    hdrs = {"Accept-Encoding": "identity", **(headers or {})}
    if offset > 0:
        hdrs["Range"] = f"bytes={offset}-"
    async with client.stream("GET", url, headers=hdrs) as resp:
        if offset > 0 and resp.status_code == 416:
            # Requested range not satisfiable: the .part is already complete (or bigger).
            total = _total_from_416(resp)
            if total is not None and total == offset:
                return resp
            raise RangeNotSupported("HTTP 416 for the .part offset")
        raise_for_status(resp)
        if check is not None:
            await check(resp)
        mode = "wb"
        if offset > 0:
            if resp.status_code != 206:
                raise RangeNotSupported(f"server answered {resp.status_code} to a Range request")
            m = _CONTENT_RANGE.match(resp.headers.get("content-range", ""))
            if not m or int(m.group(1)) != offset:
                raise RangeNotSupported("Content-Range doesn't start at the .part offset")
            mode = "ab"
        with dest_path.open(mode) as fh:
            async for chunk in resp.aiter_bytes():
                fh.write(chunk)
                await report(progress, len(chunk))
        return resp


def size_from_headers(headers: httpx.Headers) -> int | None:
    size: int | None = None
    if headers.get("content-length") and "content-encoding" not in headers:
        size = int(headers["content-length"])
    cr = _CONTENT_RANGE.match(headers.get("content-range", ""))
    if cr and cr.group(3) != "*":
        size = int(cr.group(3))
    return size


def is_html(resp: httpx.Response) -> bool:
    return resp.headers.get("content-type", "").split(";")[0].strip().lower() in (
        "text/html",
        "application/xhtml+xml",
    )


class GenericHttpPlugin(HostPlugin):
    name = "http"
    label = "HTTP(S)"
    domains = ("*",)
    capabilities = Capabilities(folders=False, resume=True, needs_account=False)
    per_hostname = True

    def match(self, url: str) -> bool:
        parts = urlsplit(url)
        return parts.scheme in ("http", "https") and bool(parts.hostname)

    async def resolve(self, url: str) -> list[RemoteFile]:
        resp = await self.client.head(url)
        if resp.status_code in (405, 501) or (resp.status_code == 403 and resp.request.method == "HEAD"):
            resp = await self._probe_get(url)
        raise_for_status(resp)
        headers = resp.headers
        size = size_from_headers(headers)
        cr = _CONTENT_RANGE.match(headers.get("content-range", ""))
        name = pick_filename(headers.get("content-disposition"), str(resp.url), url)
        supports_range = headers.get("accept-ranges", "").lower() == "bytes" or bool(cr)
        return [RemoteFile(name=name, url=url, size=size, supports_range=supports_range)]

    async def _probe_get(self, url: str) -> httpx.Response:
        async with self.client.stream("GET", url, headers={"Range": "bytes=0-0"}) as resp:
            return resp

    async def download(
        self, remote_file: RemoteFile, dest_path: Path, progress: ProgressCallback, offset: int = 0
    ) -> None:
        await stream_download(self.client, remote_file.url, dest_path, progress, offset)


def _total_from_416(resp: httpx.Response) -> int | None:
    m = re.match(r"bytes\s+\*/(\d+)", resp.headers.get("content-range", ""))
    return int(m.group(1)) if m else None
