"""pixeldrain: files (``/u/<id>``) and lists (``/l/<id>``) through the public JSON API.

Verified (docs/host-research.md, section 4): ``/api/file/<id>/info`` gives name, size and ``hash_sha256``;
``/api/list/<id>`` gives the list's files; ``/api/file/<id>?download`` serves the file with Range support.
Missing ids answer ``{"success": false, "value": "not_found"}`` (404). When a file uses too much bandwidth
pixeldrain turns anonymous downloads off until a captcha is solved (``file_rate_limited_captcha_required``):
that maps to ``CaptchaRequired``. An optional API key (Settings) is sent as HTTP basic auth with an empty
user name, like pixeldrain's own tools do.
"""

from __future__ import annotations

import base64
import contextlib
import json
import re
import time
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import httpx

from ferryarr.hosts.base import (
    AuthRequired,
    Capabilities,
    CaptchaRequired,
    HostPlugin,
    Offline,
    ProgressCallback,
    QuotaExceeded,
    RemoteFile,
    TemporarilyUnavailable,
    Unsupported,
)
from ferryarr.hosts.filenames import sanitize_filename
from ferryarr.hosts.http import is_html, parse_retry_after, stream_download

DEFAULT_BASE = "https://pixeldrain.com"
_HOSTS = ("pixeldrain.com", "pixeldra.in")
_FILE = re.compile(r"^/(?:u|api/file)/([A-Za-z0-9]+)(?:/info)?/?$")
_LIST = re.compile(r"^/(?:l|api/list)/([A-Za-z0-9]+)/?$")
_FS = re.compile(r"^/d/")
_CAPTCHA = re.compile(r"captcha|hotlink", re.IGNORECASE)
_QUOTA = re.compile(r"rate_limit|bandwidth|limit_reached|transfer_limit", re.IGNORECASE)


def _host_ok(url: str) -> bool:
    host = (urlsplit(url).hostname or "").lower()
    return any(host == h or host.endswith("." + h) for h in _HOSTS)


def _retry_after_reset(headers: httpx.Headers) -> float | None:
    reset = headers.get("x-ratelimit-reset")
    if reset and reset.isdigit():
        return max(1.0, float(reset) - time.time())
    return parse_retry_after(headers.get("retry-after"))


class PixeldrainPlugin(HostPlugin):
    name = "pixeldrain"
    label = "pixeldrain"
    domains = _HOSTS
    capabilities = Capabilities(folders=True, resume=True, account=True, captcha=True)
    credential_fields = ("api_key",)

    def match(self, url: str) -> bool:
        if not _host_ok(url):
            return False
        path = urlsplit(url).path
        return bool(_FILE.match(path) or _LIST.match(path) or _FS.match(path))

    @property
    def base(self) -> str:
        return self.ctx.base(self.name, DEFAULT_BASE)

    def _headers(self) -> dict[str, str]:
        key = self.ctx.creds(self.name).get("api_key")
        if not key:
            return {}
        token = base64.b64encode((":" + key).encode()).decode()
        return {"Authorization": "Basic " + token}

    async def _get_json(self, url: str) -> dict[str, Any]:
        resp = await self.client.get(url, headers=self._headers())
        data: dict[str, Any] = {}
        with contextlib.suppress(ValueError):
            parsed = resp.json()
            if isinstance(parsed, dict):
                data = parsed
        if resp.status_code >= 400 or data.get("success") is False:
            _raise_api_error(resp, data)
        return data

    async def resolve(self, url: str) -> list[RemoteFile]:
        path = urlsplit(url).path
        if _FS.match(path):
            raise Unsupported("pixeldrain filesystem links (/d/...) are not supported: share a file or list")
        m = _LIST.match(path)
        if m:
            data = await self._get_json(f"{self.base}/api/list/{m.group(1)}")
            return [self._remote(f) for f in data.get("files") or []]
        m = _FILE.match(path)
        if not m:
            raise Unsupported("not a pixeldrain file or list link")
        info = await self._get_json(f"{self.base}/api/file/{m.group(1)}/info")
        return [self._remote(info)]

    def _remote(self, info: dict[str, Any]) -> RemoteFile:
        fid = str(info["id"])
        rf = RemoteFile(
            name=sanitize_filename(str(info.get("name") or fid), fallback=fid),
            url=f"https://pixeldrain.com/u/{fid}",
            size=int(info["size"]) if info.get("size") is not None else None,
            handle={"id": fid},
            supports_range=True,
            hash_type="sha256" if info.get("hash_sha256") else None,
            hash_value=info.get("hash_sha256") or None,
        )
        availability = str(info.get("availability") or "")
        if availability or info.get("can_download") is False:
            rf.online = False
            msg = str(info.get("availability_message") or availability or "download disabled")
            rf.error = f"unsupported: captcha ({msg})" if _CAPTCHA.search(availability + msg) else msg
        return rf

    async def download(
        self, remote_file: RemoteFile, dest_path: Path, progress: ProgressCallback, offset: int = 0
    ) -> None:
        fid = remote_file.handle.get("id")
        if not fid:
            m = _FILE.match(urlsplit(remote_file.url).path)
            if not m:
                raise Unsupported("not a pixeldrain file link")
            fid = m.group(1)

        async def check(resp: httpx.Response) -> None:
            # Real downloads carry ``Content-Disposition: attachment`` (whatever the file type is); an HTML or
            # JSON body without it is an error page.
            if "attachment" in resp.headers.get("content-disposition", "").lower():
                return
            if is_html(resp) or resp.headers.get("content-type", "").startswith("application/json"):
                body = await resp.aread()
                data: dict[str, Any] = {}
                with contextlib.suppress(ValueError):
                    parsed = json.loads(body)
                    if isinstance(parsed, dict):
                        data = parsed
                _raise_api_error(resp, data, body.decode(errors="replace")[:500])

        try:
            await stream_download(
                self.client,
                f"{self.base}/api/file/{fid}?download",
                dest_path,
                progress,
                offset,
                headers=self._headers(),
                check=check,
            )
        except Unsupported as exc:
            # raise_for_status maps 401/403 to Unsupported; pixeldrain answers 403 behind its captcha wall.
            if "HTTP 401" in str(exc):
                raise AuthRequired(f"pixeldrain refused the API key ({exc})") from exc
            if "HTTP 403" in str(exc):
                raise CaptchaRequired(f"pixeldrain refused the download ({exc})") from exc
            raise


def _raise_api_error(resp: httpx.Response, data: dict[str, Any], text: str = "") -> None:
    value = str(data.get("value") or "")
    message = str(data.get("message") or "") or text or f"HTTP {resp.status_code}"
    what = f"{value}: {message}" if value else message
    if value == "not_found" or resp.status_code in (404, 410):
        raise Offline(what)
    if _CAPTCHA.search(value) or _CAPTCHA.search(message):
        raise CaptchaRequired(what)
    if resp.status_code == 429 or _QUOTA.search(value):
        raise QuotaExceeded(what, _retry_after_reset(resp.headers) or 3600.0)
    if resp.status_code == 401 or value in ("unauthorized", "authentication_required"):
        raise AuthRequired(what)
    if resp.status_code == 403:
        raise CaptchaRequired(what)
    if resp.status_code >= 500:
        raise TemporarilyUnavailable(what, _retry_after_reset(resp.headers) or 60.0)
    raise Unsupported(what)
