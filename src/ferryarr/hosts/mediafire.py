"""MediaFire: files and folders (docs/host-research.md section 1).

- Resolve through the public JSON API (``api/1.5``): ``file/get_info`` gives name, size and a SHA-256;
  ``folder/get_content`` lists files and subfolders in chunks of 100 (``more_chunks``).
- Download: fetch the file page right before downloading (each fetch mints a new, short-lived direct URL),
  take the ``downloadButton`` link and stream it with Range resume. Re-resolve once if the direct link is
  refused.
"""

from __future__ import annotations

import base64
import binascii
import html
import re
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, quote, urljoin, urlsplit

import httpx

from ferryarr.hosts.base import (
    AuthRequired,
    Capabilities,
    CaptchaRequired,
    HostError,
    HostPlugin,
    Offline,
    ProgressCallback,
    RemoteFile,
    TemporarilyUnavailable,
    Unsupported,
)
from ferryarr.hosts.http import is_html, raise_for_status, stream_download

DEFAULT_BASE = "https://www.mediafire.com"
FOLDER_BUCKET = "mediafire:folder"
CHUNK_SIZE = 100
MAX_CHUNKS = 1000
MAX_DEPTH = 32

_HOST = re.compile(r"^(?:[a-z0-9-]+\.)*mediafire\.com$", re.IGNORECASE)
_KEY = r"([a-zA-Z0-9]{8,20})"
_FILE_PATH = re.compile(rf"^/(?:file|file_premium|download|view)/{_KEY}(?:/|$)")
_FOLDER_PATH = re.compile(rf"^/folder/{_KEY}(?:/|$)")
_DIRECT_PATH = re.compile(rf"^/[^/]+/{_KEY}/[^/]+$")  # downloadNNN.mediafire.com/<token>/<quickkey>/<name>
_BARE_KEY = re.compile(rf"^{_KEY}$")
_BUTTON = re.compile(r"""<a\b[^>]*\bid\s*=\s*["']downloadButton["'][^>]*>""", re.IGNORECASE)
_ATTR = r"""\b{}\s*=\s*["']([^"']*)["']"""
_CAPTCHA = re.compile(r"""g-recaptcha|h-captcha|cf-turnstile|id=["']form_captcha["']""", re.IGNORECASE)
_HEX64 = re.compile(r"^[0-9a-fA-F]{64}$")
_RETRY_AFTER = 60.0


def parse_url(url: str) -> tuple[str, str] | None:
    """``("file" | "folder" | "key", key)`` for a MediaFire URL, or None.

    ``key`` means a bare ``mediafire.com/?<key>`` link, which may be a file or a folder.
    """
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https") or not _HOST.match(parts.hostname or ""):
        return None
    path = parts.path or "/"
    if m := _FILE_PATH.match(path):
        return "file", m.group(1)
    if m := _FOLDER_PATH.match(path):
        return "folder", m.group(1)
    host = (parts.hostname or "").lower()
    if host.startswith("download") and (m := _DIRECT_PATH.match(path)):
        return "file", m.group(1)
    if path in ("/", "/download.php", "/i/", "/imageview.php") and parts.query:
        q = parts.query.split("&", 1)[0]
        if m := _BARE_KEY.match(q):
            return "key", m.group(1)
        qs = parse_qs(parts.query)
        for name in ("quickkey", "qk"):
            if qs.get(name) and (m := _BARE_KEY.match(qs[name][0])):
                return "file", m.group(1)
    if path == "/" and parts.fragment and (m := _BARE_KEY.match(parts.fragment)):
        return "folder", m.group(1)
    return None


def find_direct_link(page: str, page_url: str) -> str | None:
    """The direct download URL from a file page's ``downloadButton`` anchor."""
    m = _BUTTON.search(page)
    if not m:
        return None
    tag = m.group(0)
    scrambled = re.search(_ATTR.format("data-scrambled-url"), tag, re.IGNORECASE)
    if scrambled:
        try:
            decoded = base64.b64decode(scrambled.group(1), validate=False).decode()
        except (binascii.Error, UnicodeDecodeError):
            decoded = ""
        if decoded.startswith(("http://", "https://")):
            return decoded
    href = re.search(_ATTR.format("href"), tag, re.IGNORECASE)
    if href:
        link = html.unescape(href.group(1)).strip()
        if link and not link.startswith(("#", "javascript:")):
            return urljoin(page_url, link)
    return None


def _check_page_without_link(page: str, resp: httpx.Response) -> None:
    """Explain a file page that has no download link (always raises)."""
    text = page.lower()
    if "error.php" in str(resp.url) or "invalid or deleted file" in text:
        raise Offline("MediaFire: invalid or deleted file")
    if _CAPTCHA.search(page):
        raise CaptchaRequired("MediaFire asks for a captcha")
    if "passwordprompt" in text.replace(" ", "") and "downloadbutton" not in text:
        raise AuthRequired("MediaFire file is password-protected")
    if "dangerous" in text:
        raise Unsupported("MediaFire flagged this file as dangerous and holds it behind a warning page")
    raise TemporarilyUnavailable("MediaFire file page has no download link", _RETRY_AFTER)


class MediafirePlugin(HostPlugin):
    name = "mediafire"
    label = "MediaFire"
    domains = ("mediafire.com",)
    capabilities = Capabilities(folders=True, resume=True)

    # --- config ---------------------------------------------------------------------------------------
    @property
    def base(self) -> str:
        return self.ctx.base(self.name, DEFAULT_BASE)

    @property
    def api(self) -> str:
        return self.ctx.base_urls.get(f"{self.name}.api", "").rstrip("/") or f"{self.base}/api/1.5"

    def match(self, url: str) -> bool:
        return parse_url(url) is not None

    def host_key_for(self, remote_file: RemoteFile) -> str:
        return FOLDER_BUCKET if remote_file.handle.get("folder") else self.name

    def default_limit(self, host_key: str) -> int | None:
        return 1 if host_key == FOLDER_BUCKET else self.default_concurrency

    # --- API ------------------------------------------------------------------------------------------
    async def _call(self, endpoint: str, **params: Any) -> dict[str, Any]:
        resp = await self.client.get(f"{self.api}/{endpoint}", params={**params, "response_format": "json"})
        if resp.status_code >= 500 or resp.status_code == 429:
            raise_for_status(resp)
        try:
            data = resp.json()["response"]
        except (ValueError, KeyError, TypeError):
            raise_for_status(resp)
            raise HostError(
                f"MediaFire API {endpoint}: unexpected answer (HTTP {resp.status_code})"
            ) from None
        if data.get("result") != "Success":
            code, message = data.get("error"), data.get("message") or "error"
            if code in (110, 112):  # Unknown or invalid QuickKey / FolderKey
                raise Offline(f"MediaFire: {message}")
            raise HostError(f"MediaFire API {endpoint}: {message} (error {code})")
        return data

    # --- resolve --------------------------------------------------------------------------------------
    async def resolve(self, url: str) -> list[RemoteFile]:
        parsed = parse_url(url)
        if parsed is None:
            raise Unsupported("not a MediaFire link")
        kind, key = parsed
        if kind == "folder":
            return await self._resolve_folder(key)
        try:
            return [await self._resolve_file(key)]
        except Offline:
            if kind != "key":
                raise
            return await self._resolve_folder(key)  # a bare ?<key> link that is a folder

    async def _resolve_file(self, quickkey: str) -> RemoteFile:
        info = (await self._call("file/get_info.php", quick_key=quickkey)).get("file_info") or {}
        if info.get("password_protected") == "yes":
            raise AuthRequired("MediaFire file is password-protected")
        if info.get("privacy") == "private":
            raise AuthRequired("MediaFire file is private")
        return self._remote_file(info, rel_path="", folder=False)

    async def _resolve_folder(self, folder_key: str) -> list[RemoteFile]:
        info = (await self._call("folder/get_info.php", folder_key=folder_key)).get("folder_info") or {}
        folder_name = str(info.get("name") or folder_key)
        files: list[RemoteFile] = []
        seen: set[str] = set()

        async def walk(key: str, rel: str, depth: int) -> None:
            if key in seen or depth > MAX_DEPTH:
                return
            seen.add(key)
            for entry in await self._list(key, "files"):
                if entry.get("password_protected") == "yes" or entry.get("privacy") == "private":
                    rf = self._remote_file(entry, rel_path=rel, folder=True)
                    rf.online, rf.error = False, "needs account: password-protected or private"
                    files.append(rf)
                    continue
                files.append(self._remote_file(entry, rel_path=rel, folder=True))
            for sub in await self._list(key, "folders"):
                name = str(sub.get("name") or sub.get("folderkey"))
                await walk(str(sub["folderkey"]), f"{rel}/{name}" if rel else name, depth + 1)

        await walk(folder_key, "", 0)
        for rf in files:
            rf.handle["folder_name"] = folder_name
        return files

    async def _list(self, folder_key: str, content_type: str) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        for chunk in range(1, MAX_CHUNKS + 1):
            data = await self._call(
                "folder/get_content.php",
                folder_key=folder_key,
                content_type=content_type,
                chunk=chunk,
                chunk_size=CHUNK_SIZE,
            )
            content = data.get("folder_content") or {}
            out.extend(content.get(content_type) or [])
            if content.get("more_chunks") != "yes":
                break
        return out

    def _remote_file(self, info: dict[str, Any], *, rel_path: str, folder: bool) -> RemoteFile:
        quickkey = str(info["quickkey"])
        name = str(info.get("filename") or quickkey)
        size = int(info["size"]) if str(info.get("size", "")).isdigit() else None
        digest = str(info.get("hash") or "")
        links = info.get("links") or {}
        url = links.get("normal_download") or f"{DEFAULT_BASE}/file/{quickkey}/{quote(name)}/file"
        return RemoteFile(
            name=name,
            url=url,
            size=size,
            rel_path=rel_path,
            handle={"quickkey": quickkey, "folder": folder},
            supports_range=True,
            hash_type="sha256" if _HEX64.match(digest) else None,
            hash_value=digest.lower() if _HEX64.match(digest) else None,
        )

    # --- download -------------------------------------------------------------------------------------
    async def direct_link(self, quickkey: str) -> str:
        """Fetch the file page and return a fresh direct download URL."""
        resp = await self.client.get(f"{self.base}/file/{quickkey}")
        if resp.status_code in (404, 410) or "error.php" in str(resp.url):
            raise Offline("MediaFire: invalid or deleted file")
        raise_for_status(resp)
        page = resp.text
        link = find_direct_link(page, str(resp.url))
        if link is None:
            _check_page_without_link(page, resp)
        assert link is not None
        return link

    async def download(
        self, remote_file: RemoteFile, dest_path: Path, progress: ProgressCallback, offset: int = 0
    ) -> None:
        quickkey = remote_file.handle.get("quickkey")
        if not quickkey:
            parsed = parse_url(remote_file.url)
            if parsed is None:
                raise Unsupported("not a MediaFire link")
            quickkey = parsed[1]
        expects_html = remote_file.name.lower().endswith((".htm", ".html", ".xhtml"))

        async def check(resp: httpx.Response) -> None:
            if is_html(resp) and not expects_html:
                raise TemporarilyUnavailable("MediaFire served a web page instead of the file", _RETRY_AFTER)

        for attempt in range(2):
            link = await self.direct_link(str(quickkey))
            try:
                await stream_download(self.client, link, dest_path, progress, offset, check=check)
                return
            except (Offline, Unsupported):
                # The direct link expired or was refused (403/410): fetch a new one, once.
                if attempt == 1:
                    raise
