"""pixeldrain plugin against recorded API responses (tests/fixtures/pixeldrain/)."""

from __future__ import annotations

import base64
import hashlib
import json
import secrets
from pathlib import Path

import httpx
import pytest

from ferryarr.hosts.base import (
    AuthRequired,
    CaptchaRequired,
    Offline,
    QuotaExceeded,
    RangeNotSupported,
    RemoteFile,
    Unsupported,
)
from ferryarr.hosts.pixeldrain import PixeldrainPlugin
from tests.hostfixtures import Fixture, Replay, bytes_response, collect, load

DATA = bytes(range(256)) * 40  # 10240 bytes


def _fx(name: str, status: int = 200) -> Fixture:
    return Fixture("pixeldrain", name, status=status)


def _download_route(request: httpx.Request) -> httpx.Response:
    return bytes_response(
        request,
        DATA,
        headers={
            "Content-Disposition": 'attachment; filename="Xray-Linux.7z"',
            "Content-Type": "application/x-7z-compressed",
        },
    )


def test_match() -> None:
    p = PixeldrainPlugin(Replay().ctx())
    assert p.match("https://pixeldrain.com/u/4m3c84ht")
    assert p.match("https://pixeldrain.com/l/A8bgcg3f")
    assert p.match("https://pixeldrain.com/api/file/4m3c84ht?download")
    assert p.match("https://pixeldrain.com/api/file/4m3c84ht/info")
    assert p.match("https://pixeldra.in/u/4m3c84ht")
    assert p.match("https://pixeldrain.com/d/abc")
    assert not p.match("https://pixeldrain.com/")
    assert not p.match("https://example.com/u/4m3c84ht")
    assert not p.match("https://notpixeldrain.com/u/4m3c84ht")


async def test_resolve_file() -> None:
    replay = Replay([("GET", r"/api/file/4m3c84ht/info$", _fx("file_info.json"))])
    p = PixeldrainPlugin(replay.ctx())
    (rf,) = await p.resolve("https://pixeldrain.com/u/4m3c84ht")
    info = json.loads(load("pixeldrain", "file_info.json"))
    assert rf.name == "Xray-Linux.7z"
    assert rf.size == 30478890
    assert rf.supports_range
    assert rf.hash_type == "sha256" and rf.hash_value == info["hash_sha256"]
    assert rf.handle == {"id": "4m3c84ht"}
    assert rf.online
    assert "Authorization" not in replay.requests[0].headers


async def test_resolve_list() -> None:
    replay = Replay([("GET", r"/api/list/A8bgcg3f$", _fx("list.json"))])
    p = PixeldrainPlugin(replay.ctx())
    files = await p.resolve("https://pixeldrain.com/l/A8bgcg3f")
    assert [(f.name, f.size) for f in files] == [
        ("DAMI PEN - S.sut", 385024),
        ("DAMI PEN 4 - A.sut", 589824),
        ("DAMI PEN 4 - B.sut", 495616),
    ]
    assert all(f.rel_path == "" and f.hash_type == "sha256" and f.hash_value for f in files)
    assert [f.handle["id"] for f in files] == ["zQbfA7sK", "oxDEQ2UT", "scGfnaDe"]
    assert len({f.key for f in files}) == 3


async def test_base_url_override() -> None:
    replay = Replay([("GET", r"^http://fake\.test/pd/api/file/4m3c84ht/info$", _fx("file_info.json"))])
    p = PixeldrainPlugin(replay.ctx(base_urls={"pixeldrain": "http://fake.test/pd/"}))
    (rf,) = await p.resolve("https://pixeldrain.com/u/4m3c84ht")
    assert rf.size == 30478890


async def test_resolve_offline() -> None:
    replay = Replay([("GET", r"/api/", _fx("not_found.json", status=404))])
    p = PixeldrainPlugin(replay.ctx())
    with pytest.raises(Offline, match="not_found"):
        await p.resolve("https://pixeldrain.com/u/zzzzzzzz")
    with pytest.raises(Offline):
        await p.resolve("https://pixeldrain.com/l/zzzzzzzz")


async def test_resolve_captcha_file_is_marked_offline() -> None:
    replay = Replay([("GET", r"/info$", _fx("file_info_captcha.json"))])
    p = PixeldrainPlugin(replay.ctx())
    (rf,) = await p.resolve("https://pixeldrain.com/u/4m3c84ht")
    assert not rf.online
    assert rf.error is not None and rf.error.startswith("unsupported: captcha")


async def test_filesystem_links_unsupported() -> None:
    p = PixeldrainPlugin(Replay().ctx())
    with pytest.raises(Unsupported):
        await p.resolve("https://pixeldrain.com/d/abc")


async def test_download_and_resume(tmp_path: Path) -> None:
    replay = Replay([("GET", r"/api/file/4m3c84ht\?download$", _download_route)])
    p = PixeldrainPlugin(replay.ctx())
    rf = RemoteFile(name="Xray-Linux.7z", url="https://pixeldrain.com/u/4m3c84ht", handle={"id": "4m3c84ht"})
    dest = tmp_path / "x.part"
    dest.write_bytes(DATA[:4000])
    seen = await collect(p, rf, dest, offset=4000)
    assert dest.read_bytes() == DATA
    assert sum(seen) == len(DATA) - 4000
    assert replay.requests[-1].headers["range"] == "bytes=4000-"
    assert hashlib.sha256(dest.read_bytes()).hexdigest() == hashlib.sha256(DATA).hexdigest()


async def test_download_range_ignored(tmp_path: Path) -> None:
    replay = Replay([("GET", r"\?download$", lambda r: bytes_response(r, DATA, ranges=False))])
    p = PixeldrainPlugin(replay.ctx())
    rf = RemoteFile(name="x", url="https://pixeldrain.com/u/abc", handle={"id": "abc"})
    with pytest.raises(RangeNotSupported):
        await collect(p, rf, tmp_path / "x.part", offset=10)


async def test_download_captcha(tmp_path: Path) -> None:
    body = {"success": False, "value": "file_rate_limited_captcha_required", "message": "complete a captcha"}
    replay = Replay([("GET", r"\?download$", lambda r: httpx.Response(403, json=body, request=r))])
    p = PixeldrainPlugin(replay.ctx())
    rf = RemoteFile(name="x", url="https://pixeldrain.com/u/abc", handle={"id": "abc"})
    with pytest.raises(CaptchaRequired):
        await collect(p, rf, tmp_path / "x.part")


async def test_download_captcha_page_with_200(tmp_path: Path) -> None:
    def page(r: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200, headers={"Content-Type": "text/html"}, content=b"<html>please solve this captcha</html>"
        )

    p = PixeldrainPlugin(Replay([("GET", r"\?download$", page)]).ctx())
    rf = RemoteFile(name="x", url="https://pixeldrain.com/u/abc", handle={"id": "abc"})
    dest = tmp_path / "x.part"
    with pytest.raises(CaptchaRequired):
        await collect(p, rf, dest)
    assert not dest.exists()


async def test_download_html_file_with_attachment_is_fine(tmp_path: Path) -> None:
    html = b"<html>a real file</html>"

    def route(r: httpx.Request) -> httpx.Response:
        return bytes_response(
            r,
            html,
            headers={"Content-Type": "text/html", "Content-Disposition": 'attachment; filename="a.html"'},
        )

    p = PixeldrainPlugin(Replay([("GET", r"\?download$", route)]).ctx())
    rf = RemoteFile(name="a.html", url="https://pixeldrain.com/u/abc", handle={"id": "abc"})
    await collect(p, rf, tmp_path / "a.part")
    assert (tmp_path / "a.part").read_bytes() == html


async def test_download_rate_limited(tmp_path: Path) -> None:
    def route(r: httpx.Request) -> httpx.Response:
        return httpx.Response(429, headers={"Retry-After": "120"}, request=r)

    p = PixeldrainPlugin(Replay([("GET", r"\?download$", route)]).ctx())
    rf = RemoteFile(name="x", url="https://pixeldrain.com/u/abc", handle={"id": "abc"})
    with pytest.raises(QuotaExceeded) as exc:
        await collect(p, rf, tmp_path / "x.part")
    assert exc.value.retry_after == 120.0


async def test_api_key_sent_as_basic_auth(tmp_path: Path) -> None:
    key = secrets.token_hex(8)
    replay = Replay([("GET", r"/info$", _fx("file_info.json")), ("GET", r"\?download$", _download_route)])
    p = PixeldrainPlugin(replay.ctx(creds={"api_key": key}))
    (rf,) = await p.resolve("https://pixeldrain.com/u/4m3c84ht")
    await collect(p, rf, tmp_path / "x.part")
    expected = "Basic " + base64.b64encode(b":" + key.encode()).decode()
    assert [r.headers.get("authorization") for r in replay.requests] == [expected, expected]


async def test_bad_api_key(tmp_path: Path) -> None:
    replay = Replay([("GET", r"\?download$", lambda r: httpx.Response(401, request=r))])
    p = PixeldrainPlugin(replay.ctx(creds={"api_key": secrets.token_hex(8)}))
    rf = RemoteFile(name="x", url="https://pixeldrain.com/u/abc", handle={"id": "abc"})
    with pytest.raises(AuthRequired):
        await collect(p, rf, tmp_path / "x.part")
