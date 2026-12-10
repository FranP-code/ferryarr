"""1fichier (and its mirror domains).

Free flow, verified 2026-12-10 from a residential connection:

1. ``GET https://1fichier.com/?<id>``: the page shows the name (``tier-name``) and a rounded size
   (``tier-feat``, e.g. ``44.76 GB``), a ``var ct = 60`` countdown and the form ``f1`` (no captcha markup).
2. After waiting ``ct`` seconds, ``POST`` the form (``dl_no_ssl=on``) with the same cookies: the answer holds
   a one-time direct link (``<a href="http://c-1.1fichier.com/c<n>" class="ok btn-general btn-orange">``).
3. The direct link serves the file with ``Content-Disposition``, ``Accept-Ranges: bytes`` and an exact size in
   ``Content-Range``.
4. After that, the page answers ``var ct = 60*60`` and "You must wait 60 minutes" (a per-IP cooldown between
   free downloads), mapped to ``QuotaExceeded(retry_after)``.

Missing files answer HTTP 404 with "The requested file does not exist". Captcha markup (none seen) maps to
``CaptchaRequired`` and password-protected files to ``AuthRequired``. Because each direct link is single-use
and the countdown restarts, every download attempt runs the whole flow; Range still resumes the ``.part``.

With an API key (premium account) the flow is ``POST https://api.1fichier.com/v1/download/get_token.cgi``
(``Authorization: Bearer <key>``) → ``url`` with no wait.
"""

from __future__ import annotations

import asyncio
import html
import re
from collections.abc import Awaitable, Callable
from pathlib import Path
from urllib.parse import parse_qsl, urlsplit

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
from ferryarr.hosts.http import is_html, raise_for_status, stream_download

SITE_DEFAULT = "https://1fichier.com"
API_DEFAULT = "https://api.1fichier.com"
MAX_INLINE_WAIT = 300.0  # longer countdowns are cooldowns: wait them out as QuotaExceeded

DOMAINS = (
    "1fichier.com",
    "alterupload.com",
    "cjoint.net",
    "desfichiers.com",
    "dfichiers.com",
    "megadl.fr",
    "mesfichiers.org",
    "piecejointe.net",
    "pjointe.com",
    "tenvoi.com",
    "dl4free.com",
)

_FILE_ID = re.compile(r"^[a-z0-9]{5,40}$", re.IGNORECASE)
_CT = re.compile(r"var\s+ct\s*=\s*([0-9*\s]+);")
_WAIT_MIN = re.compile(r"must wait\s+(\d+)\s*minutes?", re.IGNORECASE)
_NAME = re.compile(r'class="tier-name"[^>]*>([^<]+)<')
_SIZE = re.compile(r'class="tier-feat"[^>]*>\s*([\d.,]+)\s*([KMGT]?B)\s*<', re.IGNORECASE)
_DIRECT = re.compile(r'<a\s+href="(https?://[^"]+)"[^>]*class="ok btn-general btn-orange"', re.IGNORECASE)
_DIRECT_ALT = re.compile(r'href="(https?://[a-z0-9-]+\.1fichier\.com/c[^"]+)"', re.IGNORECASE)
_FORM = re.compile(r'<form[^>]*id="f1"[^>]*>(.*?)</form>', re.IGNORECASE | re.DOTALL)
_HIDDEN = re.compile(r'<input[^>]*type="hidden"[^>]*>', re.IGNORECASE)
_ATTR = re.compile(r'(name|value)="([^"]*)"', re.IGNORECASE)
_CAPTCHA = re.compile(
    r"g-recaptcha|hcaptcha|cf-turnstile|challenges\.cloudflare\.com/turnstile", re.IGNORECASE
)
_PASSWORD = re.compile(r'<input[^>]*name="pass"', re.IGNORECASE)
_NOT_FOUND = re.compile(r"requested file does not exist|has been deleted|could be deleted by its owner", re.I)

_UNITS = {"B": 1, "KB": 1024, "MB": 1024**2, "GB": 1024**3, "TB": 1024**4}

Sleep = Callable[[float], Awaitable[None]]


def file_id(url: str) -> str | None:
    parts = urlsplit(url)
    query = parts.query.split("&", 1)[0]
    if query and "=" not in query and _FILE_ID.match(query):
        return query.lower()
    # Subdomain form: https://<id>.1fichier.com/
    host = (parts.hostname or "").lower()
    for d in DOMAINS:
        if host.endswith("." + d):
            sub = host[: -len(d) - 1]
            if _FILE_ID.match(sub) and sub != "www":
                return sub
    q = dict(parse_qsl(parts.query))
    if q.get("id") and _FILE_ID.match(q["id"]):
        return q["id"].lower()
    return None


def countdown(page: str) -> float | None:
    m = _CT.search(page)
    if not m:
        return None
    total = 1.0
    for part in m.group(1).split("*"):
        part = part.strip()
        if not part.isdigit():
            return None
        total *= int(part)
    return total


def approx_size(page: str) -> int | None:
    m = _SIZE.search(page)
    if not m:
        return None
    value = float(m.group(1).replace(",", "."))
    return int(value * _UNITS[m.group(2).upper()])


def check_page(page: str, status: int, *, cooldown: bool = True) -> None:
    """Raise the typed error a 1fichier page stands for (offline, captcha, password, cooldown)."""
    if status == 404 or _NOT_FOUND.search(page):
        raise Offline("1fichier: the file does not exist or was deleted")
    if _CAPTCHA.search(page):
        raise CaptchaRequired("1fichier asks for a captcha")
    if _PASSWORD.search(page):
        raise AuthRequired("password-protected file")
    m = _WAIT_MIN.search(page) if cooldown else None
    if m:
        raise QuotaExceeded(
            f"1fichier: free downloads must wait {m.group(1)} minutes", int(m.group(1)) * 60.0
        )


class OneFichierPlugin(HostPlugin):
    name = "1fichier"
    label = "1fichier"
    domains = DOMAINS
    capabilities = Capabilities(folders=False, resume=True, account=True, captcha=True)
    credential_fields = ("api_key",)
    default_concurrency = 1

    sleep: Sleep = staticmethod(asyncio.sleep)  # injectable for tests

    def match(self, url: str) -> bool:
        host = (urlsplit(url).hostname or "").lower()
        if not any(host == d or host.endswith("." + d) for d in DOMAINS):
            return False
        return file_id(url) is not None

    def _page_url(self, url: str) -> str:
        fid = file_id(url)
        if fid is None:
            raise Unsupported("not a 1fichier file link")
        return f"{self.ctx.base(self.name, SITE_DEFAULT, 'site')}/?{fid}"

    async def _page(self, page_url: str, cookies: dict[str, str]) -> str:
        resp = await self.client.get(page_url, headers=_cookie_header(cookies))
        cookies.update(resp.cookies.items())
        text = resp.text
        check_page(text, resp.status_code)
        if resp.status_code >= 400:
            raise_for_status(resp)
        return text

    async def resolve(self, url: str) -> list[RemoteFile]:
        resp = await self.client.get(self._page_url(url))
        text = resp.text
        # A cooldown doesn't make the file offline: the download waits it out.
        check_page(text, resp.status_code, cooldown=False)
        if resp.status_code >= 400:
            raise_for_status(resp)
        m = _NAME.search(text)
        name = sanitize_filename(html.unescape(m.group(1)).strip()) if m else file_id(url) or "download"
        # The page only shows a rounded size: leave the exact size to the download (Content-Range).
        return [
            RemoteFile(
                name=name,
                url=url,
                size=None,
                supports_range=True,
                handle={"approx_size": approx_size(text)},
            )
        ]

    async def _api_url(self, url: str, key: str) -> str:
        api = self.ctx.base(self.name, API_DEFAULT, "api")
        resp = await self.client.post(
            f"{api}/v1/download/get_token.cgi",
            json={"url": f"https://1fichier.com/?{file_id(url)}"},
            headers={"Authorization": f"Bearer {key}"},
        )
        try:
            data = resp.json()
        except ValueError:
            data = {}
        if resp.status_code == 200 and data.get("status") == "OK" and data.get("url"):
            return str(data["url"])
        message = str(data.get("message") or f"HTTP {resp.status_code}")
        if resp.status_code in (401, 403) or "auth" in message.lower():
            raise AuthRequired(f"1fichier API key rejected: {message}")
        if "not found" in message.lower() or resp.status_code == 404:
            raise Offline(f"1fichier: {message}")
        if resp.status_code == 429 or "flood" in message.lower():
            raise QuotaExceeded(f"1fichier API: {message}", 300.0)
        raise TemporarilyUnavailable(f"1fichier API: {message}", 60.0)

    async def _free_url(self, url: str) -> tuple[str, dict[str, str]]:
        page_url = self._page_url(url)
        cookies: dict[str, str] = {}
        text = await self._page(page_url, cookies)
        wait = countdown(text)
        if wait is not None and wait > MAX_INLINE_WAIT:
            raise QuotaExceeded("1fichier: free downloads must wait", wait)
        form = _FORM.search(text)
        data: dict[str, str] = {}
        if form:
            for tag in _HIDDEN.findall(form.group(1)):
                attrs = {k.lower(): v for k, v in _ATTR.findall(tag)}
                if attrs.get("name"):
                    data[attrs["name"]] = html.unescape(attrs.get("value", ""))
        data["dl_no_ssl"] = "on"
        if wait:
            await self.sleep(wait + 1.0)
        resp = await self.client.post(page_url, data=data, headers=_cookie_header(cookies))
        cookies.update(resp.cookies.items())
        text = resp.text
        check_page(text, resp.status_code)
        m = _DIRECT.search(text) or _DIRECT_ALT.search(text)
        if not m:
            raise TemporarilyUnavailable("1fichier gave no download link after the wait", 120.0)
        return html.unescape(m.group(1)), cookies

    async def download(
        self, remote_file: RemoteFile, dest_path: Path, progress: ProgressCallback, offset: int = 0
    ) -> None:
        key = self.ctx.creds(self.name).get("api_key")
        cookies: dict[str, str] = {}
        if key:
            direct = await self._api_url(remote_file.url, key)
        else:
            direct, cookies = await self._free_url(remote_file.url)

        async def check(resp: httpx.Response) -> None:
            if is_html(resp):
                body = (await resp.aread()).decode(errors="replace")
                check_page(body, resp.status_code)
                raise TemporarilyUnavailable("1fichier served a page instead of the file", 120.0)

        await stream_download(
            self.client, direct, dest_path, progress, offset, headers=_cookie_header(cookies), check=check
        )


def _cookie_header(cookies: dict[str, str]) -> dict[str, str]:
    return {"Cookie": "; ".join(f"{k}={v}" for k, v in cookies.items())} if cookies else {}


__all__ = ["OneFichierPlugin", "approx_size", "check_page", "countdown", "file_id"]
