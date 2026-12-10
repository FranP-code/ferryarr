"""OneDrive public sharing links: personal (``1drv.ms``, ``onedrive.live.com``) and SharePoint "anyone" links.

Personal links (verified 2026-12-10 from a residential connection): the old anonymous
``api.onedrive.com/v1.0/shares/<token>/root`` answers 401 ``unauthenticated`` for every link. The OneDrive web
app now gets a guest "badger" token (``POST https://api-badgerp.svc.ms/v1.0/token`` with its public app id)
and calls ``https://my.microsoftpersonalcontent.com/_api/v2.0/shares/<u!token>/driveitem`` with
``Authorization: Badger <token>`` and ``Prefer: autoredeem``. The item carries ``name``, ``size``,
``file.hashes.sha256Hash`` and a pre-authenticated ``@content.downloadUrl`` (no auth header needed, Range ok,
it expires after a while, so it is fetched again right before each download). Folders list their children with
``.../driveitem/children`` (paged with ``@odata.nextLink``). Subfolders of a shared folder can't be addressed
anonymously (``drives/<id>/items/<id>`` answers 403), so they show up as an offline entry with a hint.

SharePoint business links work only when the owner shared them with "anyone": then ``?download=1`` serves the
file. Otherwise SharePoint answers with a sign-in page, reported as ``AuthRequired``.
"""

from __future__ import annotations

import base64
import time
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

import httpx

from ferryarr.hosts.base import (
    AuthRequired,
    Capabilities,
    HostPlugin,
    Offline,
    ProgressCallback,
    RemoteFile,
    TemporarilyUnavailable,
    Unsupported,
)
from ferryarr.hosts.filenames import pick_filename
from ferryarr.hosts.http import is_html, raise_for_status, size_from_headers, stream_download

API_DEFAULT = "https://my.microsoftpersonalcontent.com/_api/v2.0"
TOKEN_DEFAULT = "https://api-badgerp.svc.ms/v1.0"  # noqa: S105 - a URL, not a secret
# The public app id the OneDrive web app uses to get a guest token. Not a secret.
BADGER_APP_ID = "5cbed6ac-a083-4e14-b191-b4ba07653de2"
TOKEN_TTL = 30 * 60.0  # refresh well before the advertised expiry
MAX_PAGES = 200
MAX_DEPTH = 8

SUBFOLDER_HINT = "OneDrive subfolders can't be listed without an account: paste the subfolder's own link"

PERSONAL_HOSTS = ("1drv.ms", "onedrive.live.com", "onedrive.com")


def share_token(url: str) -> str:
    """The Graph "encoded sharing URL": ``u!`` + unpadded base64url of the link."""
    return "u!" + base64.urlsafe_b64encode(url.encode()).decode().rstrip("=")


def _host(url: str) -> str:
    return (urlsplit(url).hostname or "").lower()


def _is_sharepoint(url: str) -> bool:
    return _host(url).endswith(".sharepoint.com")


def _with_download(url: str) -> str:
    parts = urlsplit(url)
    q = [(k, v) for k, v in parse_qsl(parts.query, keep_blank_values=True) if k != "download"]
    q.append(("download", "1"))
    return urlunsplit((parts.scheme, parts.netloc, parts.path, urlencode(q), ""))


class OneDrivePlugin(HostPlugin):
    name = "onedrive"
    label = "OneDrive"
    domains = ("1drv.ms", "onedrive.live.com", "*.sharepoint.com")
    capabilities = Capabilities(folders=True, resume=True)

    def __init__(self, ctx: Any) -> None:
        super().__init__(ctx)
        self._token: str | None = None
        self._token_at = 0.0

    # --- matching -----------------------------------------------------------------------------------
    def match(self, url: str) -> bool:
        parts = urlsplit(url)
        if parts.scheme not in ("http", "https"):
            return False
        host = _host(url)
        if host in PERSONAL_HOSTS or host.endswith(".onedrive.live.com"):
            return host != "onedrive.live.com" or bool(parts.query or parts.path.strip("/"))
        return host.endswith(".sharepoint.com") and "/:" in parts.path  # sharing links: /:u:/, /:f:/, ...

    # --- personal API -------------------------------------------------------------------------------
    @property
    def _api(self) -> str:
        return self.ctx.base(self.name, API_DEFAULT, "api")

    async def _badger(self, *, fresh: bool = False) -> str:
        if self._token and not fresh and time.monotonic() - self._token_at < TOKEN_TTL:
            return self._token
        url = self.ctx.base(self.name, TOKEN_DEFAULT, "token") + "/token"
        resp = await self.client.post(url, json={"appId": BADGER_APP_ID})
        if resp.status_code >= 400:
            raise TemporarilyUnavailable(f"OneDrive guest token: HTTP {resp.status_code}", 60.0)
        try:
            token = str(resp.json()["token"])
        except (ValueError, KeyError, TypeError) as exc:
            raise TemporarilyUnavailable("OneDrive guest token: unexpected answer", 60.0) from exc
        self._token, self._token_at = token, time.monotonic()
        return token

    async def _get(self, url: str, params: dict[str, str] | None = None) -> dict[str, Any]:
        for attempt in range(2):
            token = await self._badger(fresh=attempt > 0)
            resp = await self.client.get(
                url,
                params=params,
                headers={"Authorization": f"Badger {token}", "Prefer": "autoredeem"},
            )
            if resp.status_code == 401 and attempt == 0:
                continue  # the guest token may have expired: get a new one once
            _raise_api_error(resp)
            try:
                data = resp.json()
            except ValueError as exc:
                raise Unsupported("OneDrive answered with something that isn't JSON") from exc
            if not isinstance(data, dict):
                raise Unsupported("OneDrive answered with unexpected JSON")
            return data
        raise AuthRequired("OneDrive refused the guest token")  # pragma: no cover - loop always returns

    async def _children(self, url: str) -> list[dict[str, Any]]:
        items: list[dict[str, Any]] = []
        next_url: str | None = url
        params: dict[str, str] | None = {"$top": "200"}
        for _ in range(MAX_PAGES):
            if not next_url:
                break
            page = await self._get(next_url, params)
            items.extend(x for x in page.get("value", []) if isinstance(x, dict))
            next_url = page.get("@odata.nextLink")
            params = None  # the next link carries its own query
        return items

    def _remote(self, item: dict[str, Any], share: str, parent: str, rel: str, link: str) -> RemoteFile:
        hashes = (item.get("file") or {}).get("hashes") or {}
        sha256 = hashes.get("sha256Hash")
        return RemoteFile(
            name=str(item.get("name") or "download"),
            url=link,
            size=int(item["size"]) if item.get("size") is not None else None,
            rel_path=rel,
            handle={"kind": "personal", "share": share, "item_id": item.get("id"), "parent": parent},
            supports_range=True,
            hash_type="sha256" if sha256 else None,
            hash_value=sha256.lower() if sha256 else None,
        )

    async def _resolve_personal(self, url: str) -> list[RemoteFile]:
        share = share_token(url)
        root_url = f"{self._api}/shares/{share}/driveitem"
        root = await self._get(root_url)
        if "folder" not in root:
            return [self._remote(root, share, "", "", url)]
        out: list[RemoteFile] = []
        base_rel = str(root.get("name") or "")
        for child in await self._children(root_url + "/children"):
            if "folder" in child:
                name = str(child.get("name") or "folder")
                out.append(
                    RemoteFile(
                        name=name,
                        url=url,
                        rel_path=base_rel,
                        online=False,
                        error=SUBFOLDER_HINT,
                    )
                )
                continue
            out.append(self._remote(child, share, "root", base_rel, url))
        return out

    async def _download_url(self, remote_file: RemoteFile) -> str:
        h = remote_file.handle
        share, item_id, parent = h.get("share"), h.get("item_id"), h.get("parent")
        if not share:
            raise Unsupported("missing OneDrive share handle")
        root_url = f"{self._api}/shares/{share}/driveitem"
        item: dict[str, Any] | None = None
        if not parent:
            item = await self._get(root_url)
        else:
            item = next(
                (c for c in await self._children(root_url + "/children") if c.get("id") == item_id), None
            )
        if item is None:
            raise Offline("the file is no longer in the shared OneDrive folder")
        dl = item.get("@content.downloadUrl")
        if not dl:
            raise AuthRequired("OneDrive gave no download URL (the owner may have blocked downloads)")
        return str(dl)

    # --- SharePoint ---------------------------------------------------------------------------------
    async def _resolve_sharepoint(self, url: str) -> list[RemoteFile]:
        dl = _with_download(url)
        async with self.client.stream("GET", dl, headers={"Range": "bytes=0-0"}) as resp:
            if is_html(resp) or resp.status_code in (401, 403):
                raise AuthRequired("SharePoint link needs a sign-in (only 'anyone' links work)")
            raise_for_status(resp)
            size = size_from_headers(resp.headers)
            name = pick_filename(resp.headers.get("content-disposition"), str(resp.url), url)
            ranged = resp.status_code == 206 or resp.headers.get("accept-ranges", "").lower() == "bytes"
        return [
            RemoteFile(name=name, url=url, size=size, supports_range=ranged, handle={"kind": "sharepoint"})
        ]

    # --- interface ----------------------------------------------------------------------------------
    async def resolve(self, url: str) -> list[RemoteFile]:
        if _is_sharepoint(url):
            return await self._resolve_sharepoint(url)
        return await self._resolve_personal(url)

    async def download(
        self, remote_file: RemoteFile, dest_path: Path, progress: ProgressCallback, offset: int = 0
    ) -> None:
        if remote_file.handle.get("kind") == "sharepoint":
            url = _with_download(remote_file.url)
        else:
            url = await self._download_url(remote_file)

        async def check(resp: httpx.Response) -> None:
            if is_html(resp):
                raise AuthRequired("OneDrive served a sign-in page instead of the file")

        await stream_download(self.client, url, dest_path, progress, offset, check=check)


def _raise_api_error(resp: httpx.Response) -> None:
    if resp.status_code < 400:
        return
    code, message = "", ""
    try:
        err = resp.json().get("error") or {}
        code, message = str(err.get("code") or ""), str(err.get("message") or "")
    except (ValueError, AttributeError):
        pass
    detail = f"{code}: {message}" if code else f"HTTP {resp.status_code}"
    if resp.status_code == 404 or code == "itemNotFound" or "no longer exists" in message.lower():
        raise Offline(f"OneDrive: {detail}")
    if resp.status_code in (401, 403):
        raise AuthRequired(f"OneDrive: {detail}")
    raise_for_status(resp)
