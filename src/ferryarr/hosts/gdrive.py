"""Google Drive public files and folders (see docs/host-research.md, section 2).

Files download from ``drive.usercontent.google.com/download?id=<id>&export=download&confirm=t``. ``confirm=t``
skips the "can't scan for viruses" interstitial for large files; when Google still serves it (an HTML form
with ``confirm`` and ``uuid`` hidden inputs), the plugin submits the form and keeps its fields for later
requests. Every download response is checked by content type, not status: Google answers 200 with an HTML
page for the interstitial, for "Quota exceeded" and for other errors, even to ranged requests.

Folders are listed through ``drive.google.com/embeddedfolderview?id=<id>``, which lists every entry (the
regular folder page only embeds the first 50). Subfolders are walked recursively and keep their relative
path. The listing has no sizes, so files are probed with a HEAD request (bounded concurrency) when the folder
is small enough.
"""

from __future__ import annotations

import asyncio
import html
import re
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlencode, urlsplit

import httpx

from ferryarr.hosts.base import (
    AuthRequired,
    Capabilities,
    HostPlugin,
    Offline,
    ProgressCallback,
    QuotaExceeded,
    RemoteFile,
    TemporarilyUnavailable,
    Unsupported,
)
from ferryarr.hosts.filenames import filename_from_content_disposition, sanitize_filename
from ferryarr.hosts.http import is_html, raise_for_status, size_from_headers, stream_download

DRIVE = "https://drive.google.com"
USERCONTENT = "https://drive.usercontent.google.com"

QUOTA_WAIT = 3600.0  # Google says the quota may take up to 24 h to reset; retry hourly
MAX_DEPTH = 10
MAX_FILES = 2000
PROBE_LIMIT = 200  # probe sizes only for folders up to this many files
PROBE_CONCURRENCY = 8
MAX_HTML = 512 * 1024

_ID = r"[A-Za-z0-9_-]{10,}"
_FILE_PATH = re.compile(rf"^/(?:a/[^/]+/)?file/d/({_ID})")
_FOLDER_PATH = re.compile(rf"^/(?:a/[^/]+/)?drive/(?:u/\d+/)?(?:mobile/)?folders/({_ID})")
_DOCS_EDITOR = re.compile(r"^/(?:document|spreadsheets|presentation|forms|drawings)/(?:u/\d+/)?d/")
_ENTRY = re.compile(r'<div class="flip-entry" id="entry-([^"]+)"(.*?)(?=<div class="flip-entry" |\Z)', re.S)
_HREF = re.compile(r'<a href="([^"]+)"')
_TITLE = re.compile(r'<div class="flip-entry-title">([^<]*)</div>')
_PAGE_TITLE = re.compile(r"<title>([^<]*)</title>")
_FORM = re.compile(r'<form[^>]*id="download-form"[^>]*>(.*?)</form>', re.S)
_FORM_ACTION = re.compile(r'<form[^>]*id="download-form"[^>]*action="([^"]+)"')
_HIDDEN = re.compile(r'<input[^>]*type="hidden"[^>]*>')
_ATTR = re.compile(r'(name|value)="([^"]*)"')
_ERROR_CAPTION = re.compile(r'class="uc-error-(?:sub)?caption">(.*?)</p>', re.S)
_QUOTA = re.compile(r"quota exceeded|too many users have viewed or downloaded", re.I)


def parse_url(url: str) -> tuple[str, str] | None:
    """``("file" | "folder", id)`` for a Google Drive link, or None."""
    parts = urlsplit(url)
    host = (parts.hostname or "").lower()
    if host not in ("drive.google.com", "docs.google.com", "drive.usercontent.google.com"):
        return None
    q = {k: v[-1] for k, v in parse_qs(parts.query).items()}
    path = parts.path
    if m := _FOLDER_PATH.match(path):
        return "folder", m.group(1)
    if m := _FILE_PATH.match(path):
        return "file", m.group(1)
    file_id = q.get("id", "")
    if not re.fullmatch(_ID, file_id):
        return None
    if path in ("/folderview", "/embeddedfolderview"):
        return "folder", file_id
    if path in ("/uc", "/open", "/download", "/u/0/uc"):
        return "file", file_id
    return None


def parse_folder(page: str) -> tuple[str, list[dict[str, str]]]:
    """Parse an embedded folder view: ``(folder name, [{"id", "name", "kind"}])``.

    ``kind`` is ``folder``, ``file`` or ``gdoc`` (a Google-native document, which can't be downloaded).
    """
    t = _PAGE_TITLE.search(page)
    title = html.unescape(t.group(1)).strip() if t else ""
    entries: list[dict[str, str]] = []
    for m in _ENTRY.finditer(page):
        entry_id, body = m.group(1), m.group(2)
        href_m = _HREF.search(body)
        title_m = _TITLE.search(body)
        if not href_m or not title_m:
            continue
        href = html.unescape(href_m.group(1))
        path = urlsplit(href).path
        if _FOLDER_PATH.match(path):
            kind = "folder"
        elif _FILE_PATH.match(path):
            kind = "file"
        else:
            kind = (
                "gdoc"  # docs.google.com/document|spreadsheets|presentation/...: Google-native, no download
            )
        entries.append({"id": entry_id, "name": html.unescape(title_m.group(1)).strip(), "kind": kind})
    return title, entries


def parse_confirm_form(page: str) -> dict[str, str] | None:
    """The hidden fields of the "Virus scan warning" download form (id, export, confirm, uuid, at)."""
    form = _FORM.search(page)
    if not form:
        return None
    fields: dict[str, str] = {}
    for tag in _HIDDEN.findall(form.group(1)):
        attrs = dict(_ATTR.findall(tag))
        if "name" in attrs:
            fields[attrs["name"]] = html.unescape(attrs.get("value", ""))
    return fields or None


def classify_html(page: str, status: int) -> Exception:
    """The typed error for an HTML page served where a file was expected."""
    if _QUOTA.search(page):
        return QuotaExceeded("Google Drive: download quota exceeded for this file", QUOTA_WAIT)
    title_m = _PAGE_TITLE.search(page)
    title = html.unescape(title_m.group(1)).strip() if title_m else ""
    caption = " ".join(html.unescape(re.sub(r"<[^>]+>", "", c)).strip() for c in _ERROR_CAPTION.findall(page))
    text = f"{title} {caption}".strip()
    if status == 404 or "not found" in text.lower() or "does not exist" in text.lower():
        return Offline("Google Drive: file not found")
    if status in (401, 403) or re.search(r"sign in|access denied|you need access|permission", text, re.I):
        return AuthRequired("Google Drive: the file isn't shared publicly")
    if status >= 500:
        return TemporarilyUnavailable(f"Google Drive: HTTP {status}", 300.0)
    return Unsupported(f"Google Drive served a page instead of the file: {text or 'HTML'}"[:300])


class GoogleDrivePlugin(HostPlugin):
    name = "gdrive"
    label = "Google Drive"
    domains = ("drive.google.com", "docs.google.com", "drive.usercontent.google.com")
    capabilities = Capabilities(folders=True, resume=True)

    def match(self, url: str) -> bool:
        parts = urlsplit(url)
        host = (parts.hostname or "").lower()
        if host == "docs.google.com" and _DOCS_EDITOR.match(parts.path):
            return True  # claimed so the user gets a clear "unsupported" instead of an HTML page download
        return parse_url(url) is not None

    # --- endpoints ----------------------------------------------------------------------------------
    def _drive(self) -> str:
        return self.ctx.base(self.name, DRIVE)

    def _usercontent(self) -> str:
        return self.ctx.base(self.name, USERCONTENT, key="usercontent")

    def _download_url(self, file_id: str, extra: dict[str, str] | None = None) -> str:
        params = {"id": file_id, "export": "download", "confirm": "t", **(extra or {})}
        params["id"] = file_id
        return f"{self._usercontent()}/download?{urlencode(params)}"

    # --- resolve ------------------------------------------------------------------------------------
    async def resolve(self, url: str) -> list[RemoteFile]:
        parsed = parse_url(url)
        if parsed is None:
            raise Unsupported(
                "Google Docs, Sheets and Slides are not files: export them from Google first"
                if self.match(url)
                else "not a Google Drive file or folder link"
            )
        kind, item_id = parsed
        if kind == "file":
            return [await self._resolve_file(item_id)]
        return await self._resolve_folder(item_id)

    async def _resolve_file(
        self, file_id: str, rel_path: str = "", name_hint: str | None = None
    ) -> RemoteFile:
        resp = await self.client.head(self._download_url(file_id))
        form: dict[str, str] | None = None
        if "accounts.google.com" in (resp.url.host or ""):
            # Private files redirect to the Google sign-in page.
            raise AuthRequired("Google Drive: the file isn't shared publicly")
        if resp.status_code < 400 and is_html(resp):
            # HEAD of an interstitial or error page: fetch it to find out which.
            page_resp, page = await self._get_page(self._download_url(file_id))
            form = parse_confirm_form(page)
            if form is None:
                raise classify_html(page, page_resp.status_code)
            resp = await self.client.head(self._download_url(file_id, form))
        if resp.status_code >= 400:
            if resp.status_code == 404:
                raise Offline("Google Drive: file not found")
            if is_html(resp) and resp.status_code not in (401, 403):
                _r, page = await self._get_page(self._download_url(file_id))
                raise classify_html(page, resp.status_code)
            raise_for_status(resp)
        if is_html(resp):
            raise Unsupported("Google Drive served a page instead of the file")
        name = (
            filename_from_content_disposition(resp.headers.get("content-disposition")) or name_hint or file_id
        )
        handle: dict[str, Any] = {"id": file_id}
        if form:
            handle["form"] = {k: v for k, v in form.items() if k not in ("id",)}
        return RemoteFile(
            name=sanitize_filename(name),
            url=f"https://drive.google.com/file/d/{file_id}/view",
            size=size_from_headers(resp.headers),
            rel_path=rel_path,
            handle=handle,
            supports_range=resp.headers.get("accept-ranges", "").lower() == "bytes",
        )

    async def _get_page(self, url: str) -> tuple[httpx.Response, str]:
        async with self.client.stream("GET", url) as resp:
            body = b""
            async for chunk in resp.aiter_bytes():
                body += chunk
                if len(body) > MAX_HTML:
                    break
            return resp, body.decode("utf-8", errors="replace")

    async def _list(self, folder_id: str) -> tuple[str, list[dict[str, str]]]:
        resp = await self.client.get(f"{self._drive()}/embeddedfolderview", params={"id": folder_id})
        if resp.status_code == 404:
            raise Offline("Google Drive: folder not found")
        if resp.status_code in (401, 403) or "accounts.google.com" in (resp.url.host or ""):
            raise AuthRequired("Google Drive: the folder isn't shared publicly")
        raise_for_status(resp)
        return parse_folder(resp.text)

    async def _resolve_folder(self, folder_id: str) -> list[RemoteFile]:
        files: list[RemoteFile] = []
        seen: set[str] = set()

        async def walk(fid: str, rel: str, depth: int) -> None:
            if fid in seen or depth > MAX_DEPTH:
                return
            seen.add(fid)
            _title, entries = await self._list(fid)
            for e in entries:
                if len(files) >= MAX_FILES:
                    return
                name = sanitize_filename(e["name"] or e["id"])
                if e["kind"] == "folder":
                    await walk(e["id"], f"{rel}/{name}" if rel else name, depth + 1)
                elif e["kind"] == "gdoc":
                    files.append(
                        RemoteFile(
                            name=name,
                            url=f"https://drive.google.com/file/d/{e['id']}/view",
                            rel_path=rel,
                            handle={"id": e["id"]},
                            online=False,
                            error="Google Docs files can't be downloaded",
                        )
                    )
                else:
                    files.append(
                        RemoteFile(
                            name=name,
                            url=f"https://drive.google.com/file/d/{e['id']}/view",
                            rel_path=rel,
                            handle={"id": e["id"]},
                            supports_range=True,
                        )
                    )

        await walk(folder_id, "", 0)
        await self._probe_sizes([f for f in files if f.online])
        return files

    async def _probe_sizes(self, files: list[RemoteFile]) -> None:
        if not files or len(files) > PROBE_LIMIT:
            return
        sem = asyncio.Semaphore(PROBE_CONCURRENCY)

        async def probe(rf: RemoteFile) -> None:
            async with sem:
                try:
                    got = await self._resolve_file(rf.handle["id"], rf.rel_path, rf.name)
                except Offline as exc:
                    rf.online, rf.error = False, str(exc)
                    return
                except (AuthRequired, Unsupported) as exc:
                    rf.online, rf.error = False, str(exc)
                    return
                except (httpx.HTTPError, QuotaExceeded, TemporarilyUnavailable):
                    return  # size stays unknown; the download decides
                rf.size, rf.supports_range = got.size, got.supports_range
                if got.handle.get("form"):
                    rf.handle["form"] = got.handle["form"]

        await asyncio.gather(*(probe(f) for f in files))

    # --- download -----------------------------------------------------------------------------------
    async def download(
        self, remote_file: RemoteFile, dest_path: Path, progress: ProgressCallback, offset: int = 0
    ) -> None:
        file_id = remote_file.handle.get("id") or (parse_url(remote_file.url) or ("", ""))[1]
        if not file_id:
            raise Unsupported("Google Drive: no file id")
        form: dict[str, str] = dict(remote_file.handle.get("form") or {})
        for _attempt in range(2):
            interstitial: dict[str, str] = {}

            async def check(resp: httpx.Response, found: dict[str, str] = interstitial) -> None:
                if "accounts.google.com" in (resp.url.host or ""):
                    raise AuthRequired("Google Drive: the file isn't shared publicly")
                if not is_html(resp):
                    return
                body = b""
                async for chunk in resp.aiter_bytes():
                    body += chunk
                    if len(body) > MAX_HTML:
                        break
                page = body.decode("utf-8", errors="replace")
                fields = parse_confirm_form(page)
                if fields is None:
                    raise classify_html(page, resp.status_code)
                found.update(fields)
                raise _Interstitial

            try:
                await stream_download(
                    self.client, self._download_url(file_id, form), dest_path, progress, offset, check=check
                )
                return
            except _Interstitial:
                form = {k: v for k, v in interstitial.items() if k != "id"}
                remote_file.handle["form"] = form
        raise TemporarilyUnavailable("Google Drive kept answering with the virus-scan page", 300.0)


class _Interstitial(Exception):
    """The download answered with the "Virus scan warning" form; resubmit with its fields."""
