"""gofile.io folders (``https://gofile.io/d/<id>``).

Verified 2026-12-10 from a residential connection: a guest account (``POST https://api.gofile.io/accounts``)
is created fine, but ``GET /contents/<id>`` answers HTTP 401 ``{"status": "error-notPremium"}`` for guest
tokens (and ``error-token`` without one), also with the old website token. The site's own website token is
computed by an obfuscated script (``/js/wt.obf.js``) that we don't reverse engineer. So public folders need
an account token: paste yours (gofile profile page, "Account token") into this host's credentials. Without
one, links resolve to a clear ``AuthRequired`` state instead of hanging.

With a token, the API lists files (``name``, ``size``, ``md5``, ``link``) and subfolders (children ids), and
downloads need the ``accountToken`` cookie. Range works on the download servers.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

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
from ferryarr.hosts.http import is_html, stream_download

API_DEFAULT = "https://api.gofile.io"
_ID = re.compile(r"^/d/([A-Za-z0-9-]+)/?$")
MAX_FOLDERS = 200

NEEDS_ACCOUNT = (
    "gofile only lists folders for premium accounts: add a gofile account token in Settings → Hosts"
)


def content_id(url: str) -> str | None:
    m = _ID.match(urlsplit(url).path)
    return m.group(1) if m else None


class GofilePlugin(HostPlugin):
    name = "gofile"
    label = "gofile"
    domains = ("gofile.io",)
    capabilities = Capabilities(folders=True, resume=True, account=True)
    credential_fields = ("token",)

    def match(self, url: str) -> bool:
        host = (urlsplit(url).hostname or "").lower()
        return host in ("gofile.io", "www.gofile.io") and content_id(url) is not None

    def _token(self) -> str:
        token = self.ctx.creds(self.name).get("token")
        if not token:
            raise AuthRequired(NEEDS_ACCOUNT)
        return token

    async def _contents(self, cid: str, token: str) -> dict[str, Any]:
        url = f"{self.ctx.base(self.name, API_DEFAULT, 'api')}/contents/{cid}"
        resp = await self.client.get(url, headers={"Authorization": f"Bearer {token}"})
        try:
            body = resp.json()
        except ValueError:
            body = {}
        status = str(body.get("status") or "") if isinstance(body, dict) else ""
        if status == "ok":
            data = body.get("data")
            if isinstance(data, dict):
                return data
            raise Unsupported("gofile answered with unexpected JSON")
        _raise_status(resp.status_code, status)
        raise Unsupported(f"gofile: HTTP {resp.status_code}")  # pragma: no cover - _raise_status raises

    async def resolve(self, url: str) -> list[RemoteFile]:
        cid = content_id(url)
        if cid is None:
            raise Unsupported("not a gofile folder link")
        token = self._token()
        out: list[RemoteFile] = []
        queue: list[tuple[str, str]] = [(cid, "")]
        seen = 0
        while queue and seen < MAX_FOLDERS:
            folder_id, rel = queue.pop(0)
            seen += 1
            data = await self._contents(folder_id, token)
            if data.get("type") == "file":
                out.append(self._remote(data, rel, url))
                continue
            children = data.get("children") or {}
            if not isinstance(children, dict):
                children = {}
            for child in sorted(children.values(), key=lambda c: str(c.get("name") or "")):
                if not isinstance(child, dict):
                    continue
                if child.get("type") == "folder":
                    sub = f"{rel}/{child.get('name')}" if rel else str(child.get("name") or "folder")
                    queue.append((str(child.get("id") or child.get("code")), sub))
                else:
                    out.append(self._remote(child, rel, url))
        return out

    def _remote(self, item: dict[str, Any], rel: str, url: str) -> RemoteFile:
        md5 = item.get("md5")
        return RemoteFile(
            name=str(item.get("name") or "download"),
            url=url,
            size=int(item["size"]) if item.get("size") is not None else None,
            rel_path=rel,
            handle={"link": item.get("link")},
            supports_range=True,
            hash_type="md5" if md5 else None,
            hash_value=str(md5).lower() if md5 else None,
        )

    async def download(
        self, remote_file: RemoteFile, dest_path: Path, progress: ProgressCallback, offset: int = 0
    ) -> None:
        token = self._token()
        link = remote_file.handle.get("link")
        if not link:
            raise Unsupported("gofile gave no download link for this file")

        async def check(resp: httpx.Response) -> None:
            if is_html(resp):
                raise AuthRequired("gofile served a page instead of the file (token expired?)")

        await stream_download(
            self.client,
            str(link),
            dest_path,
            progress,
            offset,
            headers={"Cookie": f"accountToken={token}"},
            check=check,
        )


def _raise_status(code: int, status: str) -> None:
    if status in ("error-notPremium", "error-token", "error-auth"):
        raise AuthRequired(NEEDS_ACCOUNT if status != "error-auth" else "gofile rejected the account token")
    if status in ("error-notFound",) or code == 404:
        raise Offline("gofile: content not found")
    if status in ("error-passwordRequired", "error-passwordWrong"):
        raise AuthRequired("gofile folder is password-protected")
    if status == "error-rateLimit" or code == 429:
        raise QuotaExceeded("gofile rate limit", 300.0)
    if code >= 500:
        raise TemporarilyUnavailable(f"gofile: HTTP {code}", 60.0)
    if code in (401, 403):
        raise AuthRequired(f"gofile: {status or code}")
    raise Unsupported(f"gofile: {status or f'HTTP {code}'}")
