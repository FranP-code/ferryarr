"""Extract URLs from free text: plain text, markdown, HTML anchors, BBCode."""

from __future__ import annotations

import html
import re

_HREF = re.compile(r"""(?:href|src)\s*=\s*["']([^"']+)["']""", re.IGNORECASE)
_URL = re.compile(r"""https?://[^\s<>"'`\[\]{}|\\^]+""", re.IGNORECASE)
_TRAILING = ".,;:!?'\"»…"
_PAIRS = {")": "(", "]": "[", "}": "{", ">": "<"}


def _trim(url: str) -> str:
    while url:
        last = url[-1]
        if last in _TRAILING or (last in _PAIRS and url.count(last) > url.count(_PAIRS[last])):
            url = url[:-1]
        elif url.endswith("&gt;") or url.endswith("&lt;"):
            url = url[:-4]
        else:
            break
    return url


def extract_urls(text: str) -> list[str]:
    """Every http(s) URL in ``text``, in order of first appearance, without duplicates."""
    candidates: list[tuple[int, str]] = []
    for m in _HREF.finditer(text):
        candidates.append((m.start(1), html.unescape(m.group(1))))
    for m in _URL.finditer(text):
        candidates.append((m.start(), html.unescape(m.group(0))))
    candidates.sort(key=lambda c: c[0])
    seen: set[str] = set()
    out: list[str] = []
    for _pos, raw in candidates:
        url = _trim(raw.strip())
        if not re.match(r"https?://[^/\s]+", url, re.IGNORECASE):
            continue
        key = _dedupe_key(url)
        if key in seen:
            continue
        seen.add(key)
        out.append(url)
    return out


def _dedupe_key(url: str) -> str:
    scheme, _, rest = url.partition("://")
    host, slash, path = rest.partition("/")
    key = f"{scheme.lower()}://{host.lower()}{slash}{path}"
    return key.rstrip("/") if not path else key
