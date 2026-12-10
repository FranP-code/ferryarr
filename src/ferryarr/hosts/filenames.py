"""Filename from ``Content-Disposition`` (RFC 6266 / RFC 5987) or the URL, made filesystem-safe."""

from __future__ import annotations

import contextlib
import re
from pathlib import PurePosixPath
from urllib.parse import unquote, urlsplit

_UNSAFE = re.compile(r'[\x00-\x1f\x7f/\\:*?"<>|]')
MAX_NAME = 240


def sanitize_filename(name: str, fallback: str = "download") -> str:
    name = name.replace("\\", "/").split("/")[-1]
    name = _UNSAFE.sub("_", name).strip().strip(".")
    if not name or name in {".", ".."}:
        name = fallback
    if len(name.encode()) > MAX_NAME:
        stem, dot, ext = name.rpartition(".")
        if not dot or len(ext) > 16:
            stem, ext, dot = name, "", ""
        budget = MAX_NAME - len((dot + ext).encode())
        stem = stem.encode()[:budget].decode(errors="ignore")
        name = stem + dot + ext
    return name


_PARAM = re.compile(
    r""";\s*([!#$%&'*+.^_`|~0-9A-Za-z-]+)\s*=\s*("(?:[^"\\]|\\.)*"|[^;]*)""",
)


def _parse_params(header: str) -> dict[str, str]:
    params: dict[str, str] = {}
    for m in _PARAM.finditer(header):
        key, value = m.group(1).lower(), m.group(2).strip()
        if value.startswith('"') and value.endswith('"') and len(value) >= 2:
            value = re.sub(r"\\(.)", r"\1", value[1:-1])
        params.setdefault(key, value)
    return params


def _decode_ext_value(value: str) -> str | None:
    """RFC 5987 ext-value: charset'lang'pct-encoded."""
    parts = value.split("'", 2)
    if len(parts) != 3:
        return None
    charset, _lang, encoded = parts
    try:
        return unquote(encoded, encoding=charset or "utf-8", errors="strict")
    except (LookupError, UnicodeDecodeError):
        return unquote(encoded, encoding="latin-1")


def filename_from_content_disposition(header: str | None) -> str | None:
    """``filename*`` (RFC 5987, preferred per RFC 6266 section 4.3) or ``filename``."""
    if not header:
        return None
    params = _parse_params(header)
    if params.get("filename*"):
        decoded = _decode_ext_value(params["filename*"])
        if decoded:
            return decoded
    name = params.get("filename")
    if not name:
        return None
    if "%" in name and re.search(r"%[0-9A-Fa-f]{2}", name):
        # Common in the wild: percent-encoded UTF-8 in the plain parameter.
        with contextlib.suppress(UnicodeDecodeError):
            name = unquote(name, errors="strict")
    # Some servers send raw UTF-8 bytes that HTTP libraries decode as latin-1.
    with contextlib.suppress(UnicodeEncodeError, UnicodeDecodeError):
        name = name.encode("latin-1").decode("utf-8")
    return name or None


def filename_from_url(url: str) -> str | None:
    path = urlsplit(url).path
    last = PurePosixPath(unquote(path)).name
    return last or None


def pick_filename(content_disposition: str | None, final_url: str, original_url: str) -> str:
    name = (
        filename_from_content_disposition(content_disposition)
        or filename_from_url(final_url)
        or filename_from_url(original_url)
    )
    return sanitize_filename(name or "", fallback=urlsplit(original_url).hostname or "download")
