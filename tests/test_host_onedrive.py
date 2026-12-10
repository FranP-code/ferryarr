"""OneDrive: guest (badger) token, file + folder from recorded API answers, download, errors, SharePoint."""

from __future__ import annotations

import json
import secrets
from pathlib import Path

import httpx
import pytest

from ferryarr.hosts.base import AuthRequired, Offline
from ferryarr.hosts.onedrive import OneDrivePlugin, share_token
from tests.hostfixtures import Fixture, Replay, bytes_response, collect, load

FILE_URL = "https://1drv.ms/u/s!AhMqVPD44cDOhkSMHodSH4rhfb5u"
FOLDER_URL = "https://1drv.ms/f/s!AozfVVwtWWYoi1QkAhlIE-7aAaKV"
DATA = secrets.token_bytes(30_000)


def token_route(calls: list[str] | None = None):  # type: ignore[no-untyped-def]
    def handler(request: httpx.Request) -> httpx.Response:
        tok = secrets.token_urlsafe(24)
        if calls is not None:
            calls.append(tok)
        body = json.loads(load("onedrive", "badger_token.json"))
        body["token"] = tok
        return httpx.Response(200, json=body, request=request)

    return handler


def test_share_token() -> None:
    # The documented Graph example: https://onedrive.live.com/redir?resid=1231244193912!12&authKey=1201919!12921!1
    url = "https://onedrive.live.com/redir?resid=1231244193912!12&authKey=1201919!12921!1"
    assert share_token(url) == (
        "u!aHR0cHM6Ly9vbmVkcml2ZS5saXZlLmNvbS9yZWRpcj9yZXNpZD0xMjMxMjQ0MTkzOTEyITEyJmF1dGhLZXk9MTIwMTkxOSExMjkyMSEx"
    )


def test_match() -> None:
    plugin = OneDrivePlugin(Replay().ctx())
    assert plugin.match(FILE_URL)
    assert plugin.match(FOLDER_URL)
    assert plugin.match("https://onedrive.live.com/?cid=ABC&id=ABC!123&authkey=!xyz")
    assert plugin.match("https://contoso.sharepoint.com/:u:/g/personal/x/EabCdE?e=abc")
    assert not plugin.match("https://contoso.sharepoint.com/sites/x/Shared%20Documents")
    assert not plugin.match("https://onedrive.live.com/")
    assert not plugin.match("https://example.com/1drv.ms")


async def test_resolve_file_and_download(tmp_path: Path) -> None:
    item = json.loads(load("onedrive", "file_item.json"))
    item["size"] = len(DATA)

    def driveitem(request: httpx.Request) -> httpx.Response:
        assert request.headers["authorization"].startswith("Badger ")
        assert request.headers["prefer"] == "autoredeem"
        return httpx.Response(200, json=item, request=request)

    replay = Replay(
        [
            ("POST", r"api-badgerp\.svc\.ms/v1\.0/token", token_route()),
            ("GET", rf"/shares/{share_token(FILE_URL)}/driveitem$", driveitem),
            ("GET", r"_layouts/15/download\.aspx", lambda r: bytes_response(r, DATA)),
        ]
    )
    plugin = OneDrivePlugin(replay.ctx())
    (rf,) = await plugin.resolve(FILE_URL)
    assert rf.name == "model_mobilefacenet.pth"
    assert rf.size == len(DATA)
    assert rf.hash_type == "sha256" and rf.hash_value == item["file"]["hashes"]["sha256Hash"].lower()
    assert rf.supports_range
    dest = tmp_path / "f.part"
    dest.write_bytes(DATA[:500])
    await collect(plugin, rf, dest, offset=500)
    assert dest.read_bytes() == DATA
    dl = [r for r in replay.requests if "download.aspx" in str(r.url)]
    assert dl[-1].headers["range"] == "bytes=500-"
    assert "authorization" not in dl[-1].headers  # the download URL is pre-authenticated


async def test_resolve_folder() -> None:
    children = json.loads(load("onedrive", "folder_children.json"))
    children["value"].append({"id": "X!9", "name": "More", "folder": {"childCount": 3}})
    replay = Replay(
        [
            ("POST", r"/token$", token_route()),
            ("GET", r"/driveitem/children", lambda r: httpx.Response(200, json=children, request=r)),
            ("GET", r"/driveitem$", Fixture("onedrive", "folder_item.json")),
        ]
    )
    plugin = OneDrivePlugin(replay.ctx())
    files = await plugin.resolve(FOLDER_URL)
    online = [f for f in files if f.online]
    assert [(f.rel_path, f.name, f.size) for f in online] == [
        ("CVPR2024", "cvpr2024_image.pth.tar", 106504940),
        ("CVPR2024", "cvpr2024_video.pth.tar", 73599905),
    ]
    (sub,) = [f for f in files if not f.online]
    assert sub.name == "More" and "subfolder" in (sub.error or "")


async def test_folder_file_download_refreshes_url(tmp_path: Path) -> None:
    children = json.loads(load("onedrive", "folder_children.json"))
    for c in children["value"]:
        c["size"] = len(DATA)
    replay = Replay(
        [
            ("POST", r"/token$", token_route()),
            ("GET", r"/driveitem/children", lambda r: httpx.Response(200, json=children, request=r)),
            ("GET", r"/driveitem$", Fixture("onedrive", "folder_item.json")),
            (
                "GET",
                r"download\.aspx\?UniqueId=5c55df8c-592d-2066-8028-d50500000000",
                lambda r: bytes_response(r, DATA),
            ),
        ]
    )
    plugin = OneDrivePlugin(replay.ctx())
    files = await plugin.resolve(FOLDER_URL)
    video = next(f for f in files if f.name == "cvpr2024_video.pth.tar")
    await collect(plugin, video, tmp_path / "v.part")
    assert (tmp_path / "v.part").read_bytes() == DATA


async def test_not_found_is_offline() -> None:
    replay = Replay(
        [
            ("POST", r"/token$", token_route()),
            ("GET", r"/driveitem", Fixture("onedrive", "not_found.json", status=404)),
        ]
    )
    with pytest.raises(Offline):
        await OneDrivePlugin(replay.ctx()).resolve(FILE_URL)


async def test_unauthenticated_retries_token_once_then_auth_required() -> None:
    calls: list[str] = []
    replay = Replay(
        [
            ("POST", r"/token$", token_route(calls)),
            ("GET", r"/driveitem", Fixture("onedrive", "unauthenticated.json", status=401)),
        ]
    )
    with pytest.raises(AuthRequired):
        await OneDrivePlugin(replay.ctx()).resolve(FILE_URL)
    assert len(calls) == 2


async def test_sharepoint_anyone_link_and_sign_in(tmp_path: Path) -> None:
    url = "https://contoso.sharepoint.com/:u:/g/personal/x/EabCdE?e=abc"
    replay = Replay(
        [
            (
                "GET",
                r"contoso\.sharepoint\.com/:u:/.*download=1",
                lambda r: bytes_response(
                    r, DATA, headers={"Content-Disposition": 'attachment; filename="a.mkv"'}
                ),
            )
        ]
    )
    plugin = OneDrivePlugin(replay.ctx())
    (rf,) = await plugin.resolve(url)
    assert (rf.name, rf.size) == ("a.mkv", len(DATA))
    await collect(plugin, rf, tmp_path / "a.part")
    assert (tmp_path / "a.part").read_bytes() == DATA

    signin = Replay(
        [("GET", r"sharepoint", lambda r: httpx.Response(200, html="<html>Sign in</html>", request=r))]
    )
    with pytest.raises(AuthRequired):
        await OneDrivePlugin(signin.ctx()).resolve(url)
