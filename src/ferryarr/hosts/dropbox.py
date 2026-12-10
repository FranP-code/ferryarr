"""Dropbox shared links.

Verified (docs/host-research.md, section 5): ``https://www.dropbox.com/scl/fi/<id>/<name>?rlkey=..&dl=1``
redirects (302) to ``*.dl.dropboxusercontent.com`` and serves the file with Range support. The ``rlkey``
parameter must be kept. A browser User-Agent gets the HTML viewer instead of the file, so this plugin sends a
plain one. Dead links answer HTML with status 200, so HTML means offline.

Shared folder links (``/scl/fo/...``, legacy ``/sh/...``) with ``dl=1`` stream the whole folder as one zip
(status 200, no Range, name from Content-Disposition). They are downloaded as that single zip, without
resume; ferryarr's archive step extracts it.
"""

from __future__ import annotations

import re
from pathlib import Path
from urllib.parse import parse_qsl, unquote, urlencode, urlsplit, urlunsplit

import httpx

from ferryarr.hosts.base import (
    Capabilities,
    HostPlugin,
    Offline,
    ProgressCallback,
    RangeNotSupported,
    RemoteFile,
    TemporarilyUnavailable,
)
from ferryarr.hosts.filenames import filename_from_content_disposition, sanitize_filename
from ferryarr.hosts.http import is_html, raise_for_status, size_from_headers, stream_download

DEFAULT_BASE = "https://www.dropbox.com"
USER_AGENT = "ferryarr/1"  # not a browser UA: Dropbox serves its HTML viewer to browsers
_HOSTS = ("dropbox.com", "dropboxusercontent.com", "db.tt")
_FILE_PATH = re.compile(r"^/(?:scl/fi/[^/]+/[^/]+|s/[^/]+/[^/]+)/?$")
_FOLDER_PATH = re.compile(r"^/(?:scl/fo/[^/]+(?:/[^/]+)?|sh/[^/]+(?:/[^/]+)?)/?$")


def _host(url: str) -> str:
    return (urlsplit(url).hostname or "").lower()


def _on(host: str, domain: str) -> bool:
    return host == domain or host.endswith("." + domain)


def _is_folder(url: str) -> bool:
    return bool(_FOLDER_PATH.match(urlsplit(url).path))


def direct_url(url: str, base: str = DEFAULT_BASE) -> str:
    """The ``dl=1`` form of a shared link (every other query parameter kept), sent to ``base``."""
    parts = urlsplit(url)
    if _on(_host(url), "dropboxusercontent.com") or _on(_host(url), "db.tt"):
        return url
    query = [(k, v) for k, v in parse_qsl(parts.query, keep_blank_values=True) if k not in ("dl", "raw")]
    query.append(("dl", "1"))
    b = urlsplit(base)
    return urlunsplit((b.scheme, b.netloc, b.path.rstrip("/") + parts.path, urlencode(query), ""))


def name_from_url(url: str) -> str | None:
    """The last path segment: the file name in ``/scl/fi/<id>/<name>`` and ``/s/<id>/<name>``."""
    parts = [unquote(p) for p in urlsplit(url).path.split("/") if p]
    return parts[-1] if parts else None


class DropboxPlugin(HostPlugin):
    name = "dropbox"
    label = "Dropbox"
    domains = _HOSTS
    capabilities = Capabilities(folders=False, resume=True)

    def match(self, url: str) -> bool:
        host = _host(url)
        if _on(host, "dropboxusercontent.com") or _on(host, "db.tt"):
            return True
        if not _on(host, "dropbox.com"):
            return False
        path = urlsplit(url).path
        return bool(_FILE_PATH.match(path) or _FOLDER_PATH.match(path))

    def _url(self, url: str) -> str:
        return direct_url(url, self.ctx.base(self.name, DEFAULT_BASE))

    async def resolve(self, url: str) -> list[RemoteFile]:
        target = self._url(url)
        folder = _is_folder(url)
        headers = {"User-Agent": USER_AGENT, "Range": "bytes=0-0", "Accept-Encoding": "identity"}
        async with self.client.stream("GET", target, headers=headers) as resp:
            raise_for_status(resp)
            if is_html(resp):
                raise Offline("Dropbox answered with a web page: the link is invalid or was removed")
            cd = filename_from_content_disposition(resp.headers.get("content-disposition"))
            ranged = resp.status_code == 206 and resp.headers.get("content-range", "").startswith("bytes ")
            # A folder zip is generated on the fly: Content-Length is given, Range isn't honoured.
            size = size_from_headers(resp.headers)
        # Content-Disposition is often "filename=unspecified" for files: the URL path carries the real name.
        cd = cd if cd and cd.lower() != "unspecified" else None
        if folder:
            name = cd or (name_from_url(url) or "dropbox-folder") + ".zip"
        else:
            name = name_from_url(url) or cd or "dropbox-file"
        return [
            RemoteFile(
                name=sanitize_filename(name, fallback="dropbox-file"),
                url=url,
                size=size,
                supports_range=ranged,
                handle={"folder": folder},
            )
        ]

    async def download(
        self, remote_file: RemoteFile, dest_path: Path, progress: ProgressCallback, offset: int = 0
    ) -> None:
        if offset > 0 and not remote_file.supports_range:
            raise RangeNotSupported("Dropbox folder zips can't be resumed")

        async def check(resp: httpx.Response) -> None:
            if is_html(resp):
                await resp.aread()
                if resp.status_code >= 500:
                    raise TemporarilyUnavailable("Dropbox is busy", 60.0)
                raise Offline("Dropbox answered with a web page: the link is invalid or was removed")

        await stream_download(
            self.client,
            self._url(remote_file.url),
            dest_path,
            progress,
            offset,
            headers={"User-Agent": USER_AGENT},
            check=check,
        )
