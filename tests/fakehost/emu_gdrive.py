"""Fake Google Drive for the fake host (stdlib only), served under ``/gdrive``.

Point the plugin at it with ``FERRYARR_HOST_BASE_URLS={"gdrive": "http://fakehost:8080/gdrive"}``: both
``drive.google.com`` and ``drive.usercontent.google.com`` requests then land here.

Catalogue (``POST /_catalog/gdrive``)::

    {"files": {"<id>": {"name": str, "asset"?: str, "size"?: int, "confirm"?: bool, "quota"?: bool}},
     "folders": {"<id>": {"name": str, "files": [ids], "folders": [ids]}}}

- ``GET|HEAD /download?id=<id>&export=download&confirm=t`` serves the file (Range, Content-Disposition).
  Files with ``confirm: true`` answer the "Virus scan warning" form (like the real one) until the request
  carries the form's ``uuid``. ``quota: true`` answers the "Quota exceeded" page (HTTP 200, text/html).
- ``GET /embeddedfolderview?id=<id>`` lists a folder like the real embedded view.
"""

from __future__ import annotations

import hashlib
import html
from typing import Any

VIRUS_SCAN = (
    "<!DOCTYPE html><html><head><title>Google Drive - Virus scan warning</title>"
    '<meta http-equiv="content-type" content="text/html; charset=utf-8"/></head><body>'
    '<div class="uc-main"><div id="uc-text"><p class="uc-warning-caption">'
    "Google Drive can't scan this file for viruses.</p>"
    '<p class="uc-warning-subcaption"><span class="uc-name-size"><a href="/open?id={id}">{name}</a>'
    "</span> is too large for Google to scan for viruses. Would you still like to download this file?</p>"
    '<form id="download-form" action="{action}" method="get"><input type="submit" id="uc-download-link" '
    'value="Download anyway"/><input type="hidden" name="id" value="{id}"><input type="hidden" name="export" '
    'value="download"><input type="hidden" name="confirm" value="t"><input type="hidden" name="uuid" '
    'value="{uuid}"></form></div></div></body></html>'
)
QUOTA = (
    "<!DOCTYPE html><html><head><title>Google Drive - Quota exceeded</title></head><body>"
    '<p class="uc-error-caption">Sorry, you can\'t view or download this file at this time.</p>'
    '<p class="uc-error-subcaption">Too many users have viewed or downloaded this file recently. Please try '
    "accessing the file again later. If the file you are trying to access is particularly large or is shared "
    "with many people, it may take up to 24 hours to be able to view or download the file.</p></body></html>"
)
NOT_FOUND = (
    "<html><title>Error 404 (Not Found)!!1</title><p>The requested URL was not found on this server.</p>"
)


def _uuid(file_id: str) -> str:
    h = hashlib.sha256(file_id.encode()).hexdigest()
    return f"{h[:8]}-{h[8:12]}-{h[12:16]}-{h[16:20]}-{h[20:32]}"


def _folder_page(base: str, folder: dict[str, Any], catalog: dict[str, Any]) -> str:
    rows = []
    for sub in folder.get("folders", []):
        name = catalog.get("folders", {}).get(sub, {}).get("name", sub)
        rows.append((sub, f"https://drive.google.com/drive/folders/{sub}", name))
    for fid in folder.get("files", []):
        name = catalog.get("files", {}).get(fid, {}).get("name", fid)
        rows.append((fid, f"https://drive.google.com/file/d/{fid}/view?usp=drive_web", name))
    entries = "".join(
        f'<div class="flip-entry" id="entry-{eid}" tabindex="0" role="link"><div class="flip-entry-info">'
        f'<a href="{html.escape(href)}" target="_blank">'
        f'<div class="flip-entry-title">{html.escape(name)}</div>'
        '</a></div><div class="flip-entry-last-modified"><div>1/1/26</div></div></div>'
        for eid, href, name in rows
    )
    return (
        f"<!DOCTYPE html><html><head><title>{html.escape(folder.get('name', ''))}</title></head>"
        f'<body class="flip-embedded"><div class="flip-entries">{entries}</div></body></html>'
    )


def handle(h: Any, method: str, rest: str, query: dict[str, str], catalog: dict[str, Any]) -> bool:
    from server import entry_bytes  # type: ignore[import-not-found]  # the fake host's module

    if rest == "/embeddedfolderview" and method == "GET":
        folder = catalog.get("folders", {}).get(query.get("id", ""))
        if folder is None:
            h.send_text(404, NOT_FOUND)
            return True
        h.send_text(200, _folder_page(h.base_url(), folder, catalog))
        return True

    if rest in ("/download", "/uc") and method in ("GET", "HEAD"):
        file_id = query.get("id", "")
        entry = catalog.get("files", {}).get(file_id)
        if entry is None:
            h.send_text(404, "" if method == "HEAD" else NOT_FOUND)
            return True
        if entry.get("quota"):
            h.send_text(200, "" if method == "HEAD" else QUOTA)
            return True
        if entry.get("confirm") and query.get("uuid") != _uuid(file_id):
            if method == "HEAD":
                h.send_text(200, "")
            else:
                page = VIRUS_SCAN.format(
                    id=file_id,
                    name=html.escape(entry["name"]),
                    uuid=_uuid(file_id),
                    action=f"{h.base_url()}/gdrive/download",
                )
                h.send_text(200, page)
            return True
        h.send_blob(entry_bytes(entry), name=entry["name"], head=method == "HEAD")
        return True
    return False
