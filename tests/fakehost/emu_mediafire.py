"""Fake MediaFire for the fake host (stdlib only), served under ``/mediafire``.

Point the plugin at it with ``FERRYARR_HOST_BASE_URLS={"mediafire": "http://fakehost:8080/mediafire"}``.

Catalogue (``POST /_catalog/mediafire``)::

    {"files": {"<quickkey>": {"name": "...", "asset": "x.rar"} | {"name": "...", "size": 123}},
     "folders": {"<folder_key>": {"name": "...", "files": ["<quickkey>", ...], "folders": ["<key>", ...]}}}

Endpoints (the same shapes as the real API, see tests/fixtures/mediafire/):

- ``GET /api/1.5/file/get_info.php?quick_key=``
- ``GET /api/1.5/folder/get_info.php?folder_key=``
- ``GET /api/1.5/folder/get_content.php?folder_key=&content_type=files|folders&chunk=&chunk_size=``
- ``GET /file/<quickkey>``: the file page with ``id="downloadButton"`` (302 to an error page when unknown)
- ``GET /dl/<token>/<quickkey>/<name>``: the bytes, with Range
"""

from __future__ import annotations

import hashlib
import html
import secrets
from typing import Any
from urllib.parse import quote

_HASHES: dict[tuple[str, int], tuple[int, str]] = {}


def _error(h: Any, action: str, code: int, message: str) -> None:
    h.send_json(
        200,
        {
            "response": {
                "action": action,
                "message": message,
                "error": code,
                "result": "Error",
                "current_api_version": "1.5",
            }
        },
    )


def _ok(h: Any, action: str, body: dict[str, Any]) -> None:
    h.send_json(
        200, {"response": {"action": action, **body, "result": "Success", "current_api_version": "1.5"}}
    )


def _file_info(qk: str, entry: dict[str, Any]) -> dict[str, Any]:
    from server import entry_bytes  # pyright: ignore[reportMissingImports]

    key = (qk, id(entry))
    if key not in _HASHES:
        data = entry_bytes(entry)
        _HASHES[key] = (len(data), hashlib.sha256(data).hexdigest())
    size, digest = _HASHES[key]
    name = entry["name"]
    return {
        "quickkey": qk,
        "hash": digest,
        "filename": name,
        "size": str(size),
        "privacy": "public",
        "password_protected": "no",
        "mimetype": "application/octet-stream",
        "links": {"normal_download": f"https://www.mediafire.com/file/{qk}/{quote(name)}/file"},
    }


def handle(h: Any, method: str, rest: str, query: dict[str, str], catalog: dict[str, Any]) -> bool:
    from server import entry_bytes  # pyright: ignore[reportMissingImports]

    files: dict[str, Any] = catalog.get("files") or {}
    folders: dict[str, Any] = catalog.get("folders") or {}

    if rest == "/api/1.5/file/get_info.php":
        qk = query.get("quick_key", "")
        if qk not in files:
            _error(h, "file/get_info", 110, "Unknown or Invalid QuickKey")
        else:
            _ok(h, "file/get_info", {"file_info": _file_info(qk, files[qk])})
        return True

    if rest == "/api/1.5/folder/get_info.php":
        fk = query.get("folder_key", "")
        if fk not in folders:
            _error(h, "folder/get_info", 112, "Unknown or invalid FolderKey")
        else:
            f = folders[fk]
            info = {
                "folderkey": fk,
                "name": f["name"],
                "privacy": "public",
                "file_count": str(len(f.get("files", []))),
                "folder_count": str(len(f.get("folders", []))),
            }
            _ok(h, "folder/get_info", {"folder_info": info})
        return True

    if rest == "/api/1.5/folder/get_content.php":
        fk = query.get("folder_key", "")
        if fk not in folders:
            _error(h, "folder/get_content", 112, "Unknown or invalid FolderKey")
            return True
        ct = query.get("content_type", "files")
        chunk = max(1, int(query.get("chunk", "1")))
        size = max(1, int(query.get("chunk_size", "100")))
        if ct == "folders":
            items: list[dict[str, Any]] = [
                {"folderkey": k, "name": folders[k]["name"], "privacy": "public"}
                for k in folders[fk].get("folders", [])
                if k in folders
            ]
        else:
            items = [_file_info(q, files[q]) for q in folders[fk].get("files", []) if q in files]
        page = items[(chunk - 1) * size : chunk * size]
        more = "yes" if chunk * size < len(items) else "no"
        content = {
            "chunk_size": str(size),
            "content_type": ct,
            "chunk_number": str(chunk),
            "folderkey": fk,
            ct: page,
            "more_chunks": more,
        }
        _ok(h, "folder/get_content", {"folder_content": content})
        return True

    if rest.startswith("/file/"):
        qk = rest.split("/")[2]
        if qk not in files:
            h.send_response(302)
            h.send_header("Location", f"{h.base_url()}/mediafire/error.php?errno=320&origin=download")
            h.send_header("Content-Length", "0")
            h.end_headers()
            return True
        name = files[qk]["name"]
        link = f"{h.base_url()}/mediafire/dl/{secrets.token_hex(8)}/{qk}/{quote(name)}"
        h.send_text(
            200,
            '<html><body><div class="download_link" id="download_link">'
            f'<a class="input popsok" aria-label="Download file" href="{html.escape(link)}" '
            f'id="downloadButton" rel="nofollow">Download</a></div></body></html>',
        )
        return True

    if rest.startswith("/error.php"):
        h.send_text(404, '<h2 class="error_msg_title">Invalid or Deleted File.</h2>')
        return True

    if rest.startswith("/dl/"):
        parts = rest.split("/")
        qk = parts[3] if len(parts) > 3 else ""
        if qk not in files:
            h.send_text(404, "not found", "text/plain")
            return True
        entry = files[qk]
        h.send_blob(entry_bytes(entry), name=entry["name"], head=method == "HEAD")
        return True

    return False
