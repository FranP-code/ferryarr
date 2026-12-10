"""yt-dlp fallback: offline matching, resolve from a recorded info dict, download through a fake CLI."""

from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
from typing import Any

import httpx
import pytest

from ferryarr.hosts import ytdlp as ytdlp_mod
from ferryarr.hosts.base import (
    AuthRequired,
    CaptchaRequired,
    Offline,
    PluginContext,
    QuotaExceeded,
    RangeNotSupported,
    RemoteFile,
    Unsupported,
)
from ferryarr.hosts.registry import build_registry
from ferryarr.hosts.ytdlp import YtDlpPlugin, map_error, supported
from tests.hostfixtures import FIXTURES, collect, load

FAKE_BIN = FIXTURES / "ytdlp" / "bin"


@pytest.fixture
def plugin() -> YtDlpPlugin:
    return YtDlpPlugin(PluginContext(httpx.AsyncClient()))


@pytest.fixture
def fake_cli(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    log = tmp_path / "argv.log"
    monkeypatch.setenv("PATH", f"{FAKE_BIN}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setenv("FAKE_YTDLP_LOG", str(log))
    return log


def test_match_specific_extractors_only(plugin: YtDlpPlugin) -> None:
    assert plugin.match("https://archive.org/details/Countdow1960")
    assert plugin.match("https://www.youtube.com/watch?v=BaW_jenozKc")
    # Direct file links are the generic HTTP plugin's: only yt-dlp's GenericIE would claim them.
    assert not plugin.match("https://example.com/a.zip")
    assert not plugin.match("https://example.com/video.mp4")
    assert not plugin.match("http://127.0.0.1:8080/f/123/x.bin")
    # gofile is only "claimed" by yt-dlp's KnownPiracy extractor, which refuses it.
    assert not plugin.match("https://gofile.io/d/abc123")
    assert not plugin.match("ftp://example.com/a.zip")
    assert supported("https://archive.org/details/Countdow1960")  # cached path


def test_only_claims_urls_no_other_plugin_matched() -> None:
    registry = build_registry(httpx.AsyncClient())
    names = [p.name for p in registry.plugins]
    assert names.index("ytdlp") == len(names) - 2 and names[-1] == "http"
    # yt-dlp has extractors for Dropbox and Google Drive, but their own plugins come first.
    owned = {
        "dropbox": "https://www.dropbox.com/scl/fi/abc/x.csv?rlkey=y&dl=1",
        "pixeldrain": "https://pixeldrain.com/u/4m3c84ht",
    }
    for host, url in owned.items():
        plugin = registry.find(url)
        assert plugin is not None and plugin.name == host, (url, plugin and plugin.name)
    # Hosts implemented elsewhere: whatever owns them, it's not the fallback.
    for url in (
        "https://drive.google.com/file/d/0B9P1L--7Wd2vU3VUVlFnbTgtS2c/view",
        "https://drive.google.com/drive/folders/15uNXeRBIhVvZJIhL4yTw4IsStMhUaaxl",
        "https://mega.nz/file/2wAmAbBA#key",
        "https://www.mediafire.com/file/abc123/x.zip/file",
        "https://1fichier.com/?owilwri8303p58o3x72u",
        "https://gofile.io/d/b4Ds9u",
        "https://1drv.ms/u/s!abc",
    ):
        plugin = registry.find(url)
        assert plugin is not None and plugin.name != "ytdlp", url
    for url in ("https://archive.org/details/Countdow1960", "https://www.youtube.com/watch?v=BaW_jenozKc"):
        plugin = registry.find(url)
        assert plugin is not None and plugin.name == "ytdlp", url
    plugin = registry.find("https://example.com/a.zip")
    assert plugin is not None and plugin.name == "http"


async def test_resolve_from_recorded_info(plugin: YtDlpPlugin, monkeypatch: pytest.MonkeyPatch) -> None:
    info = json.loads(load("ytdlp", "archiveorg_video.json"))
    asked: list[str] = []

    def fake_extract(url: str) -> dict[str, Any]:
        asked.append(url)
        return info

    monkeypatch.setattr(plugin, "extract", fake_extract)
    (rf,) = await plugin.resolve("https://archive.org/details/Countdow1960")
    assert asked == ["https://archive.org/details/Countdow1960"]
    assert rf.name == "[Countdown Leader_ Technicolor Corporation].mp4"
    assert rf.size == 1471490
    assert rf.url == "https://archive.org/details/Countdow1960"
    assert not rf.supports_range
    assert rf.handle["id"] == "Countdow1960"


async def test_resolve_approx_size_is_unknown(plugin: YtDlpPlugin, monkeypatch: pytest.MonkeyPatch) -> None:
    info = {"_type": "video", "id": "x", "title": "Clip", "ext": "webm", "filesize_approx": 12345}
    monkeypatch.setattr(plugin, "extract", lambda _u: info)
    (rf,) = await plugin.resolve("https://www.youtube.com/watch?v=BaW_jenozKc")
    assert rf.name == "Clip.webm" and rf.size is None


async def test_resolve_playlist(plugin: YtDlpPlugin, monkeypatch: pytest.MonkeyPatch) -> None:
    info = {
        "_type": "playlist",
        "title": "Shorts: 1941/42",
        "entries": [
            {
                "id": "a",
                "title": "One",
                "ext": "mp4",
                "url": "https://archive.org/details/one",
                "filesize": 10,
            },
            None,
            {"id": "b", "title": "Two", "webpage_url": "https://archive.org/details/two"},
        ],
    }
    monkeypatch.setattr(plugin, "extract", lambda _u: info)
    files = await plugin.resolve("https://archive.org/details/collection")
    assert [(f.name, f.url, f.size, f.rel_path) for f in files] == [
        ("One.mp4", "https://archive.org/details/one", 10, "Shorts_ 1941_42"),
        ("Two", "https://archive.org/details/two", None, "Shorts_ 1941_42"),
    ]


async def test_resolve_errors_are_typed(plugin: YtDlpPlugin, monkeypatch: pytest.MonkeyPatch) -> None:
    def boom(_url: str) -> dict[str, Any]:
        raise RuntimeError("ERROR: [youtube] zzzzzzzzzzz: Video unavailable. This video is private")

    monkeypatch.setattr(plugin, "extract", boom)
    with pytest.raises(AuthRequired):
        await plugin.resolve("https://www.youtube.com/watch?v=zzzzzzzzzzz")


@pytest.mark.parametrize(
    ("message", "error"),
    [
        ("[youtube] x: This video is unavailable", Offline),
        ("[archive.org] x: HTTP Error 404: Not Found", Offline),
        ("[youtube] x: Sign in to confirm your age", AuthRequired),
        ("[youtube] x: Sign in to confirm you're not a bot", AuthRequired),
        ("[x] x: Please solve the captcha", CaptchaRequired),
        ("[x] x: HTTP Error 429: Too Many Requests", QuotaExceeded),
        ("Unsupported URL: https://example.com", Unsupported),
    ],
)
def test_map_error(message: str, error: type[Exception]) -> None:
    assert isinstance(map_error(message), error)


async def test_download_with_fake_cli(plugin: YtDlpPlugin, fake_cli: Path, tmp_path: Path) -> None:
    rf = RemoteFile(name="clip.mp4", url="https://archive.org/details/size/50000")
    dest = tmp_path / "pkg" / "clip.mp4.part"
    seen = await collect(plugin, rf, dest)
    assert dest.read_bytes() == bytes(i % 251 for i in range(50000))
    assert sum(seen) == 50000 and len(seen) == 4
    assert sorted(p.name for p in dest.parent.iterdir()) == ["clip.mp4.part"]  # temp dir cleaned up
    (argv,) = [json.loads(line) for line in fake_cli.read_text().splitlines()]
    assert argv[-2:] == ["--", rf.url]
    assert argv[argv.index("-f") + 1] == "b"
    assert "--no-playlist" in argv and "--ignore-config" in argv


async def test_download_error_is_typed(plugin: YtDlpPlugin, fake_cli: Path, tmp_path: Path) -> None:
    rf = RemoteFile(name="x.mp4", url="https://archive.org/details/fail/Video%20unavailable")
    with pytest.raises(Offline, match="Video unavailable"):
        await collect(plugin, rf, tmp_path / "x.part")
    assert not (tmp_path / "x.part").exists()


async def test_download_restarts_from_zero(plugin: YtDlpPlugin, tmp_path: Path) -> None:
    rf = RemoteFile(name="x.mp4", url="https://archive.org/details/size/10")
    with pytest.raises(RangeNotSupported):
        await collect(plugin, rf, tmp_path / "x.part", offset=5)


async def test_download_cancel_kills_cli(plugin: YtDlpPlugin, fake_cli: Path, tmp_path: Path) -> None:
    rf = RemoteFile(name="x.mp4", url="https://archive.org/details/hang")
    seen: list[int] = []
    task = asyncio.create_task(plugin.download(rf, tmp_path / "x.part", seen.append))
    for _ in range(200):
        if seen:
            break
        await asyncio.sleep(0.05)
    assert seen == [1]
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(task, 5)
    assert not list(tmp_path.glob(".ytdlp-*"))  # temp dir removed with the killed process


def test_cli_fallback(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ytdlp_mod.shutil, "which", lambda _name: None)
    assert ytdlp_mod._cli()[1:] == ["-m", "yt_dlp"]
