"""yt-dlp fallback: any URL a specific yt-dlp extractor supports and no other plugin claims.

The registry puts this plugin after every host plugin and before the generic HTTP plugin. ``match`` only
claims URLs that a non-generic extractor recognises (offline: extractor URL patterns), so plain direct file
links stay with the generic HTTP plugin. ``resolve`` extracts metadata in-process (no download). ``download``
runs the ``yt-dlp`` CLI as a subprocess with a single-file format (``b``: no ffmpeg merge needed) and reports
progress from its progress template. yt-dlp can't append to ferryarr's ``.part``, so downloads restart from
zero (``RangeNotSupported``).
"""

from __future__ import annotations

import asyncio
import contextlib
import re
import shutil
import sys
import tempfile
from collections import OrderedDict
from collections.abc import Callable
from pathlib import Path
from typing import Any

from ferryarr.hosts.base import (
    AuthRequired,
    Capabilities,
    CaptchaRequired,
    HostError,
    HostPlugin,
    Offline,
    ProgressCallback,
    QuotaExceeded,
    RangeNotSupported,
    RemoteFile,
    TemporarilyUnavailable,
    Unsupported,
)
from ferryarr.hosts.filenames import sanitize_filename
from ferryarr.hosts.http import report

FORMAT = "b"  # best single file with audio and video: the image has no ffmpeg to merge streams
_MATCH_CACHE_SIZE = 512
_PROGRESS = re.compile(r"^FERRYARR (\d+|NA)\s*$")
# Extractors that "match" only to say a site is unsupported or to wrap other plugins' domains.
_SKIP_EXTRACTORS = {"Generic", "KnownPiracy", "KnownDRM"}

_OFFLINE = re.compile(
    r"unavailable|http error 40[34]|not found|has been (?:removed|deleted)|does not exist|no longer available"
)


class _QuietLogger:
    """Keeps yt-dlp's in-process extraction off stderr; errors come back as exceptions."""

    def debug(self, msg: str) -> None:
        return None

    warning = info = error = debug


_extractors: list[Any] | None = None
_match_cache: OrderedDict[str, bool] = OrderedDict()


def _load_extractors() -> list[Any]:
    global _extractors
    if _extractors is None:
        from yt_dlp.extractor import gen_extractor_classes

        _extractors = [ie for ie in gen_extractor_classes() if ie.ie_key() not in _SKIP_EXTRACTORS]
    return _extractors


def supported(url: str) -> bool:
    """True when a specific (non-generic) yt-dlp extractor claims ``url``. Cached (LRU)."""
    hit = _match_cache.get(url)
    if hit is not None:
        _match_cache.move_to_end(url)
        return hit
    ok = False
    if url.startswith(("http://", "https://")):
        ok = any(_suitable(ie, url) for ie in _load_extractors())
    _match_cache[url] = ok
    if len(_match_cache) > _MATCH_CACHE_SIZE:
        _match_cache.popitem(last=False)
    return ok


def _suitable(ie: Any, url: str) -> bool:
    try:
        return bool(ie.suitable(url))
    except Exception:  # a broken extractor regex must not break matching
        return False


def extract_info(url: str) -> dict[str, Any]:
    """yt-dlp metadata for ``url`` without downloading (blocking: call it in a thread)."""
    from yt_dlp import YoutubeDL

    opts: dict[str, Any] = {
        "quiet": True,
        "no_warnings": True,
        "skip_download": True,
        "noplaylist": False,
        "extract_flat": "in_playlist",
        "format": FORMAT,
        "ignoreconfig": True,
        "logger": _QuietLogger(),
    }
    with YoutubeDL(opts) as ydl:  # pyright: ignore[reportArgumentType] - yt-dlp types params as a TypedDict
        info = ydl.extract_info(url, download=False)
    return dict(ydl.sanitize_info(info) or {})


def map_error(text: str) -> HostError:
    """A typed error for a yt-dlp error message."""
    low = text.lower()
    if "captcha" in low:
        return CaptchaRequired(text)
    if "http error 429" in low or "too many requests" in low:
        return QuotaExceeded(text, 3600.0)
    if any(s in low for s in ("sign in", "login", "log in", "private", "members-only", "authentication")):
        return AuthRequired(text)
    if _OFFLINE.search(low):
        return Offline(text)
    if "unsupported url" in low:
        return Unsupported(text)
    if any(s in low for s in ("http error 5", "timed out", "temporarily", "connection reset")):
        return TemporarilyUnavailable(text, 120.0)
    return Unsupported(text)


def _name(info: dict[str, Any]) -> str:
    title = str(info.get("title") or info.get("id") or "video").replace("/", "_").replace("\\", "_")
    ext = str(info.get("ext") or "")
    if not ext and info.get("requested_downloads"):
        ext = str(info["requested_downloads"][0].get("ext") or "")
    return sanitize_filename(f"{title}.{ext}" if ext else title, fallback="video")


def _size(info: dict[str, Any]) -> int | None:
    # Exact sizes only: the engine checks the final size, so an approximation would fail the download.
    size = info.get("filesize")
    if size is None and info.get("requested_downloads"):
        size = info["requested_downloads"][0].get("filesize")
    return int(size) if isinstance(size, int | float) and size > 0 else None


def _cli() -> list[str]:
    exe = shutil.which("yt-dlp")
    return [exe] if exe else [sys.executable, "-m", "yt_dlp"]


class YtDlpPlugin(HostPlugin):
    name = "ytdlp"
    label = "yt-dlp"
    domains = ("*",)
    capabilities = Capabilities(folders=True, resume=False)
    per_hostname = True

    extract: Callable[[str], dict[str, Any]] = staticmethod(extract_info)

    def match(self, url: str) -> bool:
        return supported(url)

    async def resolve(self, url: str) -> list[RemoteFile]:
        try:
            info = await asyncio.to_thread(self.extract, url)
        except HostError:
            raise
        except Exception as exc:  # yt_dlp.utils.DownloadError and friends
            raise map_error(_clean(str(exc))) from exc
        if info.get("_type") in ("playlist", "multi_video"):
            title = str(info.get("title") or info.get("id") or "playlist")
            folder = sanitize_filename(title.replace("/", "_").replace("\\", "_"), fallback="playlist")
            out = []
            for entry in info.get("entries") or []:
                if not entry:
                    continue
                entry_url = entry.get("webpage_url") or entry.get("url")
                if not entry_url:
                    continue
                out.append(
                    RemoteFile(
                        name=_name(entry),
                        url=str(entry_url),
                        size=_size(entry),
                        rel_path=folder,
                        handle={"id": entry.get("id")},
                    )
                )
            return out
        return [
            RemoteFile(
                name=_name(info),
                url=str(info.get("webpage_url") or url),
                size=_size(info),
                handle={"id": info.get("id"), "extractor": info.get("extractor_key")},
            )
        ]

    async def download(
        self, remote_file: RemoteFile, dest_path: Path, progress: ProgressCallback, offset: int = 0
    ) -> None:
        if offset > 0:
            raise RangeNotSupported("yt-dlp downloads restart from zero")
        dest_path.parent.mkdir(parents=True, exist_ok=True)
        # yt-dlp treats a ".part" output name specially, so it writes to its own temp dir next to the target.
        with tempfile.TemporaryDirectory(prefix=".ytdlp-", dir=dest_path.parent) as tmp:
            out = Path(tmp) / "media"
            argv = [
                *_cli(),
                "--ignore-config",
                "--no-playlist",
                "--no-part",
                "--no-continue",
                "--force-overwrites",
                "--no-mtime",
                "--no-warnings",
                "--newline",
                "--progress",
                "--progress-template",
                "download:FERRYARR %(progress.downloaded_bytes)s",
                "-f",
                FORMAT,
                "-o",
                str(out),
                "--",
                remote_file.url,
            ]
            await self._run(argv, progress)
            await asyncio.to_thread(_move_result, out, dest_path)

    async def _run(self, argv: list[str], progress: ProgressCallback) -> None:
        proc = await asyncio.create_subprocess_exec(
            *argv,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            stdin=asyncio.subprocess.DEVNULL,
        )
        errors: list[str] = []  # "ERROR:" lines
        tail: list[str] = []  # the last other stderr lines, for errors yt-dlp doesn't prefix

        async def read_stdout() -> None:
            assert proc.stdout is not None
            done = 0
            async for raw in proc.stdout:
                m = _PROGRESS.match(raw.decode(errors="replace"))
                if m and m.group(1) != "NA":
                    n = int(m.group(1))
                    if n > done:
                        await report(progress, n - done)
                        done = n

        async def read_stderr() -> None:
            assert proc.stderr is not None
            async for raw in proc.stderr:
                line = raw.decode(errors="replace").strip()
                if line.startswith("ERROR:"):
                    errors.append(_clean(line))
                elif line:
                    tail.append(line)
                    del tail[:-5]

        try:
            await asyncio.gather(read_stdout(), read_stderr())
            rc = await proc.wait()
        except BaseException:
            with contextlib.suppress(ProcessLookupError):
                proc.kill()
            with contextlib.suppress(Exception):
                await proc.wait()
            raise
        if rc != 0:
            msg = errors[-1] if errors else (tail[-1] if tail else f"yt-dlp exited with {rc}")
            raise map_error(msg)


def _move_result(out: Path, dest_path: Path) -> None:
    """Move what yt-dlp wrote (``out``, or the only file in its temp dir) to ``dest_path``."""
    produced = out if out.exists() else next(out.parent.iterdir(), None)
    if produced is None or not produced.is_file():
        raise Unsupported("yt-dlp finished without writing a file")
    dest_path.unlink(missing_ok=True)
    shutil.move(str(produced), dest_path)


def _clean(text: str) -> str:
    text = re.sub(r"\x1b\[[0-9;]*m", "", text).strip()
    return re.sub(r"^ERROR:\s*", "", text)
