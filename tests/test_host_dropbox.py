"""Dropbox plugin: the redirect chain and headers recorded from the real host, replayed (no network)."""

from __future__ import annotations

from pathlib import Path

import httpx
import pytest

from ferryarr.hosts.base import Offline, RangeNotSupported, RemoteFile
from ferryarr.hosts.dropbox import USER_AGENT, DropboxPlugin, direct_url
from tests.hostfixtures import Fixture, Replay, bytes_response, collect

SHARE = (
    "https://www.dropbox.com/scl/fi/fileid0001/DrivAerNetPlusPlus_Cd_8k_Updated.csv"
    "?rlkey=shared-link-key&st=abc&dl=0"
)
CDN = "https://uc0123456789abcdef.dl.dropboxusercontent.com/cd/0/get/TOKEN/file?dl=1"
DATA = b"Design,Cd\n" + b"".join(f"row{i},0.{i:04d}\n".encode() for i in range(2000))
FOLDER = "https://www.dropbox.com/scl/fo/folderid0001/h?rlkey=folder-link-key&dl=0"


def _share_route(request: httpx.Request) -> httpx.Response:
    # Recorded: www.dropbox.com answers 302 (text/html, small body) to the content host.
    return httpx.Response(
        302, headers={"Location": CDN, "Content-Type": "text/html; charset=utf-8"}, request=request
    )


def _cdn_route(request: httpx.Request) -> httpx.Response:
    # Recorded headers: application/binary, accept-ranges, Content-Disposition with the real name or
    # "unspecified" (both seen), 206 + content-range on ranged requests.
    return bytes_response(
        request,
        DATA,
        headers={
            "Content-Type": "application/binary",
            "Content-Disposition": "attachment; filename=unspecified",
        },
    )


def _replay() -> Replay:
    return Replay(
        [
            ("GET", r"^https://www\.dropbox\.com/scl/fi/", _share_route),
            ("GET", r"dropboxusercontent", _cdn_route),
        ]
    )


def test_match() -> None:
    p = DropboxPlugin(Replay().ctx())
    assert p.match(SHARE)
    assert p.match("https://www.dropbox.com/s/abc123/movie.mkv?dl=0")
    assert p.match("https://dropbox.com/scl/fi/abc/x.zip?rlkey=y")
    assert p.match("https://dl.dropboxusercontent.com/s/abc123/movie.mkv")
    assert p.match(FOLDER)
    assert p.match("https://www.dropbox.com/sh/abc/def?dl=0")
    assert not p.match("https://www.dropbox.com/")
    assert not p.match("https://www.dropbox.com/home/Documents")
    assert not p.match("https://example.com/scl/fi/abc/x.zip")


def test_direct_url_keeps_rlkey() -> None:
    url = direct_url(SHARE)
    assert url.startswith("https://www.dropbox.com/scl/fi/fileid0001/DrivAerNetPlusPlus_Cd_8k_Updated.csv?")
    assert "rlkey=shared-link-key" in url and "st=abc" in url
    assert url.endswith("dl=1") and "dl=0" not in url
    assert direct_url(SHARE, "http://fake.test/dbx").startswith("http://fake.test/dbx/scl/fi/")


async def test_resolve_follows_redirects() -> None:
    replay = _replay()
    p = DropboxPlugin(replay.ctx())
    (rf,) = await p.resolve(SHARE)
    assert rf.name == "DrivAerNetPlusPlus_Cd_8k_Updated.csv"  # from the URL, not "unspecified"
    assert rf.size == len(DATA)
    assert rf.supports_range
    assert rf.url == SHARE
    first, second = replay.requests
    assert "dl=1" in str(first.url)
    assert first.headers["range"] == "bytes=0-0"
    # A browser UA gets the HTML viewer: every request carries the plain UA.
    assert first.headers["user-agent"] == USER_AGENT == second.headers["user-agent"]
    assert "Mozilla" not in USER_AGENT


async def test_dead_link_html_is_offline() -> None:
    replay = Replay([("GET", r"dropbox\.com", Fixture("dropbox", "invalid_link.html"))])
    p = DropboxPlugin(replay.ctx())
    with pytest.raises(Offline):
        await p.resolve("https://www.dropbox.com/scl/fi/zzzzzzzz/x.bin?rlkey=zzzz&dl=1")


async def test_download_and_resume(tmp_path: Path) -> None:
    replay = _replay()
    p = DropboxPlugin(replay.ctx())
    rf = RemoteFile(name="x.csv", url=SHARE, size=len(DATA), supports_range=True)
    dest = tmp_path / "x.part"
    dest.write_bytes(DATA[:1000])
    seen = await collect(p, rf, dest, offset=1000)
    assert dest.read_bytes() == DATA
    assert sum(seen) == len(DATA) - 1000
    cdn_req = replay.requests[-1]
    assert cdn_req.headers["range"] == "bytes=1000-"
    assert cdn_req.headers["user-agent"] == USER_AGENT


async def test_download_html_is_offline(tmp_path: Path) -> None:
    replay = Replay([("GET", r"dropbox\.com", Fixture("dropbox", "invalid_link.html"))])
    p = DropboxPlugin(replay.ctx())
    rf = RemoteFile(name="x.csv", url=SHARE, supports_range=True)
    dest = tmp_path / "x.part"
    with pytest.raises(Offline):
        await collect(p, rf, dest)
    assert not dest.exists()


async def test_folder_link_is_one_zip(tmp_path: Path) -> None:
    zipdata = b"PK\x03\x04" + bytes(500)

    def folder_cdn(request: httpx.Request) -> httpx.Response:
        # Recorded: the folder zip is 200 (Range ignored) with a Content-Disposition name.
        return bytes_response(
            request,
            zipdata,
            ranges=False,
            headers={
                "Content-Type": "application/zip",
                "Content-Disposition": 'attachment; filename="pretrain.zip"',
            },
        )

    replay = Replay(
        [
            (
                "GET",
                r"^https://www\.dropbox\.com/scl/fo/",
                lambda r: httpx.Response(302, headers={"Location": CDN}, request=r),
            ),
            ("GET", r"dropboxusercontent", folder_cdn),
        ]
    )
    p = DropboxPlugin(replay.ctx())
    (rf,) = await p.resolve(FOLDER)
    assert rf.name == "pretrain.zip"
    assert rf.size == len(zipdata)
    assert not rf.supports_range
    with pytest.raises(RangeNotSupported):
        await collect(p, rf, tmp_path / "f.part", offset=10)
    await collect(p, rf, tmp_path / "f.part")
    assert (tmp_path / "f.part").read_bytes() == zipdata
