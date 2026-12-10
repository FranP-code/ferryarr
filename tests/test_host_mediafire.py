"""MediaFire plugin against recorded (trimmed) responses and the fake host emulator."""

from __future__ import annotations

import base64
import hashlib
import json
from pathlib import Path

import httpx
import pytest

from ferryarr.hosts.base import CaptchaRequired, Offline, PluginContext, RemoteFile, TemporarilyUnavailable
from ferryarr.hosts.mediafire import FOLDER_BUCKET, MediafirePlugin, find_direct_link, parse_url
from tests.fakehost.server import Server, content
from tests.hostfixtures import Fixture, Replay, bytes_response, collect, load

API = r"https://www\.mediafire\.com/api/1\.5/"
PRESS_FOLDER = "h2tkt00f7s2sh"
PRESS_DOC = "j2tq12gr15jhq2r"
DOC_NAME = "MediaFire Press Release - Free iPad App.docx"
SUBFOLDERS = ["7esdeemmd7u7y", "0w487sxd11ws8", "hm236xz1zuyt8", "8a5gfqbkafk0d"]


def fx(name: str, **kw: object) -> Fixture:
    return Fixture("mediafire", name, **kw)  # type: ignore[arg-type]


def plugin(replay: Replay, **kw: object) -> MediafirePlugin:
    return MediafirePlugin(replay.ctx(**kw))  # type: ignore[arg-type]


# --- match ----------------------------------------------------------------------------------------------
@pytest.mark.parametrize(
    ("url", "expected"),
    [
        ("https://www.mediafire.com/file/j2tq12gr15jhq2r/Press.docx/file", ("file", "j2tq12gr15jhq2r")),
        ("https://www.mediafire.com/file/j2tq12gr15jhq2r", ("file", "j2tq12gr15jhq2r")),
        ("http://mediafire.com/file/j2tq12gr15jhq2r/Press.docx", ("file", "j2tq12gr15jhq2r")),
        ("https://www.mediafire.com/file_premium/j2tq12gr15jhq2r/x.zip", ("file", "j2tq12gr15jhq2r")),
        ("https://www.mediafire.com/download/j2tq12gr15jhq2r", ("file", "j2tq12gr15jhq2r")),
        ("https://www.mediafire.com/?j2tq12gr15jhq2r", ("key", "j2tq12gr15jhq2r")),
        ("https://www.mediafire.com/folder/h2tkt00f7s2sh/Press", ("folder", "h2tkt00f7s2sh")),
        ("https://www.mediafire.com/folder/h2tkt00f7s2sh", ("folder", "h2tkt00f7s2sh")),
        ("https://www.mediafire.com/#h2tkt00f7s2sh", ("folder", "h2tkt00f7s2sh")),
        ("https://download1234.mediafire.com/tok/j2tq12gr15jhq2r/Press.docx", ("file", "j2tq12gr15jhq2r")),
        ("https://www.mediafire.com/", None),
        ("https://www.mediafire.com/upgrade/", None),
        ("https://notmediafire.com/file/j2tq12gr15jhq2r", None),
        ("https://example.com/file/j2tq12gr15jhq2r", None),
        ("ftp://www.mediafire.com/file/j2tq12gr15jhq2r", None),
    ],
)
def test_parse_url(url: str, expected: tuple[str, str] | None) -> None:
    assert parse_url(url) == expected
    assert MediafirePlugin(PluginContext(httpx.AsyncClient())).match(url) is (expected is not None)


def test_find_direct_link_scrambled() -> None:
    real = "https://download9.mediafire.com/t/abc/f.zip"
    scrambled = base64.b64encode(real.encode()).decode()
    page = f'<a id="downloadButton" href="javascript:void(0)" data-scrambled-url="{scrambled}">x</a>'
    assert find_direct_link(page, "https://www.mediafire.com/file/abc") == real
    assert find_direct_link("<a id='other' href='/x'>", "https://www.mediafire.com/") is None


# --- resolve --------------------------------------------------------------------------------------------
async def test_resolve_file() -> None:
    replay = Replay(
        [("GET", API + r"file/get_info\.php\?.*quick_key=" + PRESS_DOC, fx("file_get_info.json"))]
    )
    (rf,) = await plugin(replay).resolve(f"https://www.mediafire.com/file/{PRESS_DOC}/x.docx/file")
    assert rf.name == DOC_NAME
    assert rf.size == 233373
    assert rf.hash_type == "sha256" and rf.hash_value and len(rf.hash_value) == 64
    assert rf.supports_range and rf.rel_path == ""
    assert rf.handle == {"quickkey": PRESS_DOC, "folder": False}
    assert "response_format=json" in replay.urls()[0]


async def test_resolve_offline() -> None:
    replay = Replay([("GET", API + r"file/get_info\.php", fx("file_get_info_error.json"))])
    with pytest.raises(Offline):
        await plugin(replay).resolve("https://www.mediafire.com/file/zzzzzzzzzzzzzzz/x/file")


async def test_bare_key_falls_back_to_folder() -> None:
    replay = Replay(
        [
            ("GET", API + r"file/get_info\.php", fx("file_get_info_error.json")),
            ("GET", API + r"folder/get_info\.php", fx("folder_get_info.json")),
            (
                "GET",
                API + rf"folder/get_content\.php\?folder_key={PRESS_FOLDER}&content_type=files",
                fx("folder_files.json"),
            ),
            (
                "GET",
                API + r"folder/get_content\.php\?folder_key=\w+&content_type=files",
                fx("paged_files_chunk2.json"),
            ),
            (
                "GET",
                API + r"folder/get_content\.php\?.*content_type=folders",
                fx("sub_7esdeemmd7u7y_folders.json"),
            ),
        ]
    )
    files = await plugin(replay).resolve(f"https://www.mediafire.com/?{PRESS_FOLDER}")
    assert [f.name for f in files] == [DOC_NAME]


async def test_resolve_folder_with_subfolders() -> None:
    routes: list[tuple[str, str, Fixture]] = [
        ("GET", API + rf"folder/get_info\.php\?folder_key={PRESS_FOLDER}", fx("folder_get_info.json")),
        (
            "GET",
            API + rf"folder/get_content\.php\?folder_key={PRESS_FOLDER}&content_type=files",
            fx("folder_files.json"),
        ),
        (
            "GET",
            API + rf"folder/get_content\.php\?folder_key={PRESS_FOLDER}&content_type=folders",
            fx("folder_folders.json"),
        ),
    ]
    for key in SUBFOLDERS:
        for ct in ("files", "folders"):
            routes.append(
                (
                    "GET",
                    API + rf"folder/get_content\.php\?folder_key={key}&content_type={ct}",
                    fx(f"sub_{key}_{ct}.json"),
                )
            )
    replay = Replay(routes)  # type: ignore[arg-type]
    p = plugin(replay)
    files = await p.resolve(f"https://www.mediafire.com/folder/{PRESS_FOLDER}/MediaFire+iOS")
    assert len(files) == 13
    assert sum(f.size or 0 for f in files) == 589700
    by_path = {(f.rel_path, f.name) for f in files}
    assert ("", DOC_NAME) in by_path
    assert ("Logos", "Blue_Blue-Flame.png") in by_path
    assert ("iPad Screenshots", "iPad Document Browser Shots.jpeg") in by_path
    assert {f.rel_path for f in files} == {
        "",
        "iPad Screenshots",
        "iPhone Screenshots",
        "Logos",
        "MediaFire Press Images",
    }
    assert all(f.handle["folder"] and f.hash_type == "sha256" for f in files)
    assert all(f.handle["folder_name"] == "MediaFire iOS Update Press Photos" for f in files)
    # Folder files share a stricter concurrency bucket (SPEC: 1 for MediaFire folders).
    assert {p.host_key_for(f) for f in files} == {FOLDER_BUCKET}
    assert p.default_limit(FOLDER_BUCKET) == 1
    assert p.default_limit("mediafire") is None


async def test_resolve_folder_pagination() -> None:
    key = "xzbwojivjihy2"
    replay = Replay(
        [
            ("GET", API + r"folder/get_info\.php", fx("folder_get_info.json")),
            (
                "GET",
                API + r"folder/get_content\.php\?.*content_type=files&chunk=1&",
                fx("paged_files_chunk1.json"),
            ),
            (
                "GET",
                API + r"folder/get_content\.php\?.*content_type=files&chunk=2&",
                fx("paged_files_chunk2.json"),
            ),
            (
                "GET",
                API + r"folder/get_content\.php\?.*content_type=folders",
                fx("sub_7esdeemmd7u7y_folders.json"),
            ),
        ]
    )
    files = await plugin(replay).resolve(f"https://www.mediafire.com/folder/{key}")
    assert len(files) == 5  # 3 from chunk 1 (more_chunks=yes) + 2 from chunk 2 (more_chunks=no)
    assert files[0].name == "x264_launcher.2012-02-23.TEST.rar"
    assert files[3].name == "x264_launcher.2023-06-24.source.txz.sig2"
    assert len([u for u in replay.urls() if "content_type=files" in u]) == 2


async def test_resolve_folder_offline() -> None:
    replay = Replay([("GET", API + r"folder/", fx("folder_get_content_error.json"))])
    with pytest.raises(Offline):
        await plugin(replay).resolve("https://www.mediafire.com/folder/3amsfgkvkw7dh")


# --- download -------------------------------------------------------------------------------------------
def _doc() -> RemoteFile:
    data = _payload()
    return RemoteFile(
        name=DOC_NAME,
        url=f"https://www.mediafire.com/file/{PRESS_DOC}/x/file",
        size=len(data),
        handle={"quickkey": PRESS_DOC, "folder": False},
        supports_range=True,
    )


def _payload() -> bytes:
    return content("mediafire-doc", 0, 50_000)


async def test_download_via_file_page(tmp_path: Path) -> None:
    data = _payload()
    replay = Replay(
        [
            ("GET", rf"https://www\.mediafire\.com/file/{PRESS_DOC}$", fx("file_page.html")),
            ("GET", r"https://download1234\.mediafire\.com/TOKEN/", lambda r: bytes_response(r, data)),
        ]
    )
    dest = tmp_path / "f.part"
    seen = await collect(plugin(replay), _doc(), dest)
    assert dest.read_bytes() == data and sum(seen) == len(data)
    assert replay.urls()[1].endswith(f"/{PRESS_DOC}/MediaFire+Press+Release+-+Free+iPad+App.docx")


async def test_download_resume_from_offset(tmp_path: Path) -> None:
    data = _payload()
    replay = Replay(
        [
            ("GET", rf"https://www\.mediafire\.com/file/{PRESS_DOC}$", fx("file_page.html")),
            ("GET", r"https://download1234\.mediafire\.com/TOKEN/", lambda r: bytes_response(r, data)),
        ]
    )
    dest = tmp_path / "f.part"
    dest.write_bytes(data[:20_000])
    await collect(plugin(replay), _doc(), dest, offset=20_000)
    assert dest.read_bytes() == data
    assert replay.requests[1].headers["range"] == "bytes=20000-"


async def test_download_refetches_page_on_expired_link(tmp_path: Path) -> None:
    data = _payload()
    calls = {"n": 0}

    def direct(r: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        if calls["n"] == 1:
            return httpx.Response(410, request=r)
        return bytes_response(r, data)

    replay = Replay(
        [
            ("GET", rf"https://www\.mediafire\.com/file/{PRESS_DOC}$", fx("file_page.html")),
            ("GET", r"https://download1234\.mediafire\.com/TOKEN/", direct),
        ]
    )
    dest = tmp_path / "f.part"
    await collect(plugin(replay), _doc(), dest)
    assert dest.read_bytes() == data
    assert len([u for u in replay.urls() if "/file/" in u]) == 2


async def test_download_deleted_file_page(tmp_path: Path) -> None:
    replay = Replay(
        [
            (
                "GET",
                r"/file/",
                lambda r: httpx.Response(
                    302,
                    headers={"Location": "https://www.mediafire.com/error.php?errno=320&origin=download"},
                    request=r,
                ),
            ),
            ("GET", r"/error\.php", fx("error_page.html", status=404)),
        ]
    )
    with pytest.raises(Offline):
        await collect(plugin(replay), _doc(), tmp_path / "f.part")


async def test_download_captcha_page(tmp_path: Path) -> None:
    page = '<html><form id="form_captcha"><div class="g-recaptcha" data-sitekey="x"></div></form></html>'
    replay = Replay(
        [
            (
                "GET",
                r"/file/",
                lambda r: httpx.Response(200, headers={"Content-Type": "text/html"}, text=page, request=r),
            )
        ]
    )
    with pytest.raises(CaptchaRequired):
        await collect(plugin(replay), _doc(), tmp_path / "f.part")


async def test_download_html_instead_of_file(tmp_path: Path) -> None:
    replay = Replay(
        [
            ("GET", rf"https://www\.mediafire\.com/file/{PRESS_DOC}$", fx("file_page.html")),
            (
                "GET",
                r"https://download1234\.mediafire\.com/",
                lambda r: httpx.Response(
                    200, headers={"Content-Type": "text/html"}, text="<html>busy</html>", request=r
                ),
            ),
        ]
    )
    dest = tmp_path / "f.part"
    with pytest.raises(TemporarilyUnavailable):
        await collect(plugin(replay), _doc(), dest)
    assert not dest.exists()


def test_fixture_page_is_trimmed() -> None:
    assert len(load("mediafire", "file_page.html")) < 4096


# --- fake host emulator round trip -------------------------------------------------------------------------
async def test_emulator_round_trip(fakehost: Server, tmp_path: Path) -> None:
    port = fakehost.server_address[1]
    root = f"http://127.0.0.1:{port}"
    catalog = {
        "files": {
            "qkmovie00000001": {"name": "Pelicula.2024.part1.rar", "size": 70_000},
            "qkmovie00000002": {"name": "Pelicula.2024.part2.rar", "size": 30_000},
            "qksub000000001": {"name": "Pelicula.2024.srt", "size": 1_000},
        },
        "folders": {
            "fkroot0000001": {
                "name": "Pelicula 2024",
                "files": ["qkmovie00000001", "qkmovie00000002"],
                "folders": ["fksubs0000001"],
            },
            "fksubs0000001": {"name": "Subs", "files": ["qksub000000001"]},
        },
    }
    async with httpx.AsyncClient() as admin:
        (await admin.post(f"{root}/_catalog/mediafire", content=json.dumps(catalog))).raise_for_status()
    async with httpx.AsyncClient(follow_redirects=True, timeout=10) as client:
        p = MediafirePlugin(PluginContext(client, base_urls={"mediafire": f"{root}/mediafire"}))
        files = await p.resolve("https://www.mediafire.com/folder/fkroot0000001/Pelicula")
        assert [(f.rel_path, f.name, f.size) for f in files] == [
            ("", "Pelicula.2024.part1.rar", 70_000),
            ("", "Pelicula.2024.part2.rar", 30_000),
            ("Subs", "Pelicula.2024.srt", 1_000),
        ]
        rf = files[0]
        expected = content("Pelicula.2024.part1.rar", 0, 70_000)
        assert rf.hash_value == hashlib.sha256(expected).hexdigest()
        dest = tmp_path / "a.part"
        dest.write_bytes(expected[:10_000])
        await collect(p, rf, dest, offset=10_000)
        assert dest.read_bytes() == expected
        (single,) = await p.resolve("https://www.mediafire.com/file/qksub000000001/Pelicula.2024.srt/file")
        assert single.handle == {"quickkey": "qksub000000001", "folder": False}
        with pytest.raises(Offline):
            await p.resolve("https://www.mediafire.com/file/qkmissing000001/x/file")
        with pytest.raises(Offline):
            await collect(
                p, RemoteFile(name="x", url="u", handle={"quickkey": "qkmissing000001"}), tmp_path / "x"
            )
