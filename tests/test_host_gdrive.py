"""Google Drive plugin: recorded fixtures (tests/fixtures/gdrive/) and the fake host's emulator."""

from __future__ import annotations

import hashlib
from pathlib import Path

import httpx
import pytest

from ferryarr.hosts.base import AuthRequired, Offline, PluginContext, QuotaExceeded, RemoteFile, Unsupported
from ferryarr.hosts.gdrive import GoogleDrivePlugin, parse_confirm_form, parse_folder, parse_url
from ferryarr.hosts.netguard import make_client
from tests.fakehost.emu_gdrive import QUOTA
from tests.hostfixtures import Fixture, Handler, Replay, bytes_response, collect, load

SMALL_ID = "0B9P1L--7Wd2vU3VUVlFnbTgtS2c"
BIG_ID = "1l_5RK28JRL19wpT22B-DY9We3TVXnnQQ"
ROOT = "15uNXeRBIhVvZJIhL4yTw4IsStMhUaaxl"  # gdown's public test folder
DEEP = "1oow464Z4Et95RAwtRZn6dLOFb_YYpLwL"  # deep_folder: folder_1/folder_1_1, folder_2, file.txt
DL = r"https://drive\.usercontent\.google\.com/download\?"


def plugin_for(replay: Replay) -> GoogleDrivePlugin:
    return GoogleDrivePlugin(replay.ctx())


def file_headers(name: str, size: int) -> dict[str, str]:
    return {
        "Content-Type": "application/octet-stream",
        "Content-Disposition": f'attachment; filename="{name}"',
        "Accept-Ranges": "bytes",
        "Content-Length": str(size),
    }


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        (f"https://drive.google.com/file/d/{SMALL_ID}/view?usp=sharing", ("file", SMALL_ID)),
        (f"https://drive.google.com/file/d/{SMALL_ID}", ("file", SMALL_ID)),
        (f"https://drive.google.com/open?id={SMALL_ID}", ("file", SMALL_ID)),
        (f"https://drive.google.com/uc?id={SMALL_ID}", ("file", SMALL_ID)),
        (f"https://drive.google.com/uc?export=download&id={SMALL_ID}", ("file", SMALL_ID)),
        (f"https://docs.google.com/uc?id={SMALL_ID}&export=download", ("file", SMALL_ID)),
        (f"https://drive.usercontent.google.com/download?id={SMALL_ID}&export=download", ("file", SMALL_ID)),
        (f"https://drive.google.com/drive/folders/{ROOT}", ("folder", ROOT)),
        (f"https://drive.google.com/drive/folders/{ROOT}?usp=sharing", ("folder", ROOT)),
        (f"https://drive.google.com/drive/u/0/folders/{ROOT}", ("folder", ROOT)),
        (f"https://drive.google.com/folderview?id={ROOT}", ("folder", ROOT)),
        ("https://drive.google.com/", None),
        ("https://drive.google.com/drive/my-drive", None),
        ("https://example.com/file/d/0B9P1L--7Wd2vU3VUVlFnbTgtS2c", None),
        ("https://mega.nz/file/abc#def", None),
    ],
)
def test_parse_url(url: str, expected: tuple[str, str] | None) -> None:
    assert parse_url(url) == expected


def test_match() -> None:
    p = GoogleDrivePlugin(PluginContext(client=httpx.AsyncClient()))
    assert p.match(f"https://drive.google.com/file/d/{SMALL_ID}/view")
    assert p.match(f"https://drive.google.com/drive/folders/{ROOT}")
    assert not p.match("https://www.dropbox.com/scl/fi/x/a.zip?dl=1")
    assert not p.match("https://drive.google.com/")
    # Docs editor links are claimed so they fail with a clear message instead of downloading HTML.
    assert p.match("https://docs.google.com/document/d/1abcdefghijklmnop/edit")


async def test_docs_editor_link_is_unsupported() -> None:
    p = plugin_for(Replay())
    with pytest.raises(Unsupported, match="Google Docs"):
        await p.resolve("https://docs.google.com/spreadsheets/d/1abcdefghijklmnop/edit")


async def test_resolve_small_file() -> None:
    replay = Replay([("HEAD", DL, Fixture("gdrive", "spam.txt", headers=file_headers("spam.txt", 5)))])
    (rf,) = await plugin_for(replay).resolve(f"https://drive.google.com/uc?id={SMALL_ID}")
    assert (rf.name, rf.size, rf.supports_range, rf.rel_path) == ("spam.txt", 5, True, "")
    assert rf.handle == {"id": SMALL_ID}
    q = httpx.URL(replay.urls("HEAD")[0]).params
    assert (q["id"], q["export"], q["confirm"]) == (SMALL_ID, "download", "t")


async def test_resolve_offline() -> None:
    replay = Replay(
        [
            ("HEAD", DL, lambda r: httpx.Response(404, headers={"Content-Type": "text/html"}, request=r)),
            ("GET", DL, Fixture("gdrive", "not_found.html", status=404)),
        ]
    )
    with pytest.raises(Offline):
        await plugin_for(replay).resolve(f"https://drive.google.com/file/d/{SMALL_ID}/view")


async def test_resolve_private_file_needs_account() -> None:
    def to_login(r: httpx.Request) -> httpx.Response:
        return httpx.Response(
            302, headers={"Location": "https://accounts.google.com/ServiceLogin?x=1"}, request=r
        )

    replay = Replay(
        [
            ("HEAD", DL, to_login),
            (
                "*",
                r"accounts\.google\.com",
                lambda r: httpx.Response(200, text="<html>Sign in</html>", request=r),
            ),
        ]
    )
    with pytest.raises(AuthRequired):
        await plugin_for(replay).resolve(f"https://drive.google.com/file/d/{SMALL_ID}/view")


def test_parse_virus_scan_form() -> None:
    fields = parse_confirm_form(load("gdrive", "virus_scan_warning.html").decode())
    assert fields is not None
    assert fields["id"] == BIG_ID
    assert fields["confirm"] == "t" and fields["export"] == "download"
    assert len(fields["uuid"]) == 36


def _big_route(data: bytes) -> object:
    """The usercontent endpoint for the big file: the interstitial unless the form's uuid is sent."""
    uuid = parse_confirm_form(load("gdrive", "virus_scan_warning.html").decode())["uuid"]  # type: ignore[index]

    def route(r: httpx.Request) -> httpx.Response:
        if r.url.params.get("uuid") != uuid:
            if r.method == "HEAD":
                return httpx.Response(200, headers={"Content-Type": "text/html; charset=utf-8"}, request=r)
            return Fixture("gdrive", "virus_scan_warning.html").response(r)
        headers = {"Content-Disposition": 'attachment; filename="fcn8s_from_caffe.npz"'}
        if r.method == "HEAD":
            return httpx.Response(
                200,
                headers={**headers, "Accept-Ranges": "bytes", "Content-Length": str(len(data))},
                request=r,
            )
        return bytes_response(r, data, headers=headers)

    return route


async def test_large_file_confirm_step(tmp_path: Path) -> None:
    """Acceptance: the "Virus scan warning" interstitial (recorded) is followed to the file."""
    data = bytes(range(256)) * 40
    replay = Replay([("*", DL, _big_route(data))])  # type: ignore[list-item]
    p = plugin_for(replay)
    (rf,) = await p.resolve(f"https://drive.google.com/file/d/{BIG_ID}/view?usp=sharing")
    assert (rf.name, rf.size) == ("fcn8s_from_caffe.npz", len(data))
    assert rf.handle["form"]["uuid"]
    dest = tmp_path / "big.part"
    seen = await collect(p, rf, dest)
    assert dest.read_bytes() == data and sum(seen) == len(data)


async def test_download_hits_interstitial_and_resubmits(tmp_path: Path) -> None:
    """A stored handle without the form fields still downloads: the plugin submits the form it gets."""
    data = b"x" * 3000
    replay = Replay([("*", DL, _big_route(data))])  # type: ignore[list-item]
    rf = RemoteFile(name="fcn8s_from_caffe.npz", url="u", size=len(data), handle={"id": BIG_ID})
    dest = tmp_path / "big.part"
    await collect(plugin_for(replay), rf, dest)
    assert dest.read_bytes() == data
    gets = [httpx.URL(u).params for u in replay.urls("GET")]
    assert "uuid" not in gets[0] and gets[-1]["uuid"]


async def test_quota_exceeded_html(tmp_path: Path) -> None:
    def quota(r: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200, headers={"Content-Type": "text/html; charset=utf-8"}, text=QUOTA, request=r
        )

    replay = Replay([("*", DL, quota)])
    p = plugin_for(replay)
    with pytest.raises(QuotaExceeded) as exc:
        await p.resolve(f"https://drive.google.com/uc?id={BIG_ID}")
    assert exc.value.retry_after and exc.value.retry_after >= 600
    rf = RemoteFile(name="f", url="u", size=10, handle={"id": BIG_ID})
    with pytest.raises(QuotaExceeded):
        await collect(p, rf, tmp_path / "f.part", offset=4)  # even for ranged requests (status 200)
    assert not (tmp_path / "f.part").exists()


async def test_download_resume_with_range(tmp_path: Path) -> None:
    data = bytes(range(200)) * 10
    replay = Replay(
        [("GET", DL, lambda r: bytes_response(r, data, headers=file_headers("a.bin", len(data))))]
    )
    rf = RemoteFile(name="a.bin", url="u", size=len(data), handle={"id": SMALL_ID}, supports_range=True)
    dest = tmp_path / "a.bin.part"
    dest.write_bytes(data[:700])
    await collect(plugin_for(replay), rf, dest, offset=700)
    assert dest.read_bytes() == data
    assert replay.requests[-1].headers["range"] == "bytes=700-"


def test_parse_folder_fixture() -> None:
    title, entries = parse_folder(load("gdrive", f"embeddedfolderview_{ROOT}.html").decode())
    assert title == "gdown"
    kinds = {e["name"]: e["kind"] for e in entries}
    assert kinds["deep_folder"] == "folder"
    assert kinds["spam.txt"] == "file"
    assert kinds["gdown.pptx"] == "file"
    assert kinds["gdown.docx"] == "gdoc" and kinds["gdown.xlsx"] == "gdoc"
    assert len(entries) == 16


def test_parse_folder_lists_all_100() -> None:
    """The embedded view lists every entry (the regular folder page only embeds the first 50)."""
    _title, entries = parse_folder(load("gdrive", "embeddedfolderview_100_files.html").decode())
    assert len(entries) == 100
    assert entries[0]["name"] == "file_00.txt" and entries[-1]["name"] == "file_99.txt"


async def test_resolve_folder_with_subfolders() -> None:
    sizes = {"15bpMH3clXwBJf9cdGpXIOgwKwHrg4T--": 0, "1T8RH3_FJMzShUfibltqBLCYvQN3QYWFG": 7}

    def head(r: httpx.Request) -> httpx.Response:
        size = sizes.get(r.url.params["id"], 3)
        return httpx.Response(200, headers=file_headers("file.txt", size), request=r)

    routes: list[tuple[str, str, Handler]] = [("HEAD", DL, head)]
    for fid in (
        DEEP,
        "1TMZoSAu4ecs_Q3GEEWfiyrQIPtj3DJAC",
        "1-Z2wzjaaqqB1lBiPXNGfgkICA2Pc9q_U",
        "1RRfB3nFcMtg_ibfCjoU6P6DbsrXkwnPF",
    ):
        pattern = rf"https://drive\.google\.com/embeddedfolderview\?id={fid}$"
        routes.append(("GET", pattern, Fixture("gdrive", f"embeddedfolderview_{fid}.html")))
    replay = Replay(routes)
    files = await plugin_for(replay).resolve(f"https://drive.google.com/drive/folders/{DEEP}?usp=sharing")
    got = sorted((f.rel_path, f.name, f.size) for f in files)
    assert got == [
        ("", "file.txt", 0),
        ("folder_1", "file.txt", 7),
        ("folder_1/folder_1_1", "file.txt", 3),
        ("folder_2", "file.txt", 3),
    ]
    assert all(f.online and f.handle["id"] for f in files)
    assert len({f.key for f in files}) == 4


async def test_resolve_folder_marks_google_docs_offline() -> None:
    def head(r: httpx.Request) -> httpx.Response:
        return httpx.Response(200, headers=file_headers("x", 5), request=r)

    def sub(r: httpx.Request) -> httpx.Response:  # every subfolder: empty
        return httpx.Response(200, text="<html><title>sub</title></html>", request=r)

    replay = Replay(
        [
            ("HEAD", DL, head),
            ("GET", rf"embeddedfolderview\?id={ROOT}$", Fixture("gdrive", f"embeddedfolderview_{ROOT}.html")),
            ("GET", r"embeddedfolderview", sub),
        ]
    )
    files = await plugin_for(replay).resolve(f"https://drive.google.com/drive/folders/{ROOT}")
    by_name = {f.name: f for f in files}
    assert not by_name["gdown.docx"].online
    assert by_name["gdown.docx"].error == "Google Docs files can't be downloaded"
    assert by_name["spam.txt"].online and by_name["spam.txt"].size == 5
    assert by_name["gdown.pptx"].online
    heads = {httpx.URL(u).params["id"] for u in replay.urls("HEAD")}
    assert "1TFYNzuZJTgNGzGmjraZ58ZVOh9_YoKeBnU-opWgXQL4" not in heads  # Google Docs aren't probed


async def test_resolve_folder_offline() -> None:
    replay = Replay([("GET", r"embeddedfolderview", Fixture("gdrive", "not_found.html", status=404))])
    with pytest.raises(Offline):
        await plugin_for(replay).resolve(f"https://drive.google.com/drive/folders/{ROOT}")


async def test_base_url_override_routes_everything() -> None:
    replay = Replay(
        [
            (
                "HEAD",
                r"^http://fake\.test/gd/download\?",
                Fixture("gdrive", "spam.txt", headers=file_headers("s", 5)),
            ),
        ]
    )
    p = GoogleDrivePlugin(replay.ctx(base_urls={"gdrive": "http://fake.test/gd"}))
    (rf,) = await p.resolve(f"https://drive.google.com/uc?id={SMALL_ID}")
    assert rf.size == 5


# --- against the fake host's emulator (the same one the CI e2e stack uses) -----------------------------
async def test_emulator_round_trip(fakehost: object, tmp_path: Path) -> None:
    port = fakehost.server_address[1]  # type: ignore[attr-defined]
    base = f"http://127.0.0.1:{port}"
    catalog = {
        "files": {
            "gdFileSmall0001": {"name": "Pelicula.2024.part1.rar", "size": 70_000},
            "gdFileBig000002": {"name": "Pelicula.2024.part2.rar", "size": 120_000, "confirm": True},
            "gdFileNested003": {"name": "extras.nfo", "size": 1_234},
            "gdFileQuota0004": {"name": "busy.bin", "size": 10, "quota": True},
        },
        "folders": {
            "gdFolderRoot001": {
                "name": "Pelicula",
                "files": ["gdFileSmall0001", "gdFileBig000002"],
                "folders": ["gdFolderSub0002"],
            },
            "gdFolderSub0002": {"name": "Extras", "files": ["gdFileNested003"], "folders": []},
        },
    }
    async with httpx.AsyncClient() as c:
        assert (await c.post(f"{base}/_catalog/gdrive", json=catalog)).status_code == 200
    async with make_client(allow_private=True, timeout=10, user_agent="test") as client:
        p = GoogleDrivePlugin(PluginContext(client=client, base_urls={"gdrive": f"{base}/gdrive"}))
        files = await p.resolve("https://drive.google.com/drive/folders/gdFolderRoot001?usp=sharing")
        got = sorted((f.rel_path, f.name, f.size) for f in files)
        assert got == [
            ("", "Pelicula.2024.part1.rar", 70_000),
            ("", "Pelicula.2024.part2.rar", 120_000),
            ("Extras", "extras.nfo", 1_234),
        ]
        from tests.fakehost.server import content

        for rf in files:
            dest = tmp_path / f"{rf.name}.part"
            # Resume the confirm file from the middle: the plugin must pass the interstitial with a Range.
            offset = 0
            if rf.name.endswith("part2.rar"):
                rf.handle.pop("form", None)
                offset = 50_000
                dest.write_bytes(content(rf.name, 0, offset))
            await collect(p, rf, dest, offset=offset)
            expected = content(rf.name, 0, rf.size or 0)
            assert hashlib.sha256(dest.read_bytes()).digest() == hashlib.sha256(expected).digest(), rf.name

        with pytest.raises(QuotaExceeded):
            await p.resolve("https://drive.google.com/uc?id=gdFileQuota0004")
        with pytest.raises(Offline):
            await p.resolve("https://drive.google.com/uc?id=gdFileMissing99")
        with pytest.raises(Offline):
            await p.resolve("https://drive.google.com/drive/folders/gdFolderMissing9")
