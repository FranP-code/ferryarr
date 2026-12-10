"""gofile: guests get AuthRequired (recorded error-notPremium); an account token lists and downloads."""

from __future__ import annotations

import secrets
from pathlib import Path

import httpx
import pytest

from ferryarr.hosts.base import AuthRequired, Offline, Unsupported
from ferryarr.hosts.gofile import GofilePlugin, content_id
from tests.hostfixtures import Fixture, Replay, bytes_response, collect

URL = "https://gofile.io/d/b4Ds9u"
DATA_A = secrets.token_bytes(4000)
DATA_B = secrets.token_bytes(2500)


def test_match() -> None:
    plugin = GofilePlugin(Replay().ctx())
    assert plugin.match(URL)
    assert plugin.match("https://gofile.io/d/b4Ds9u/")
    assert not plugin.match("https://gofile.io/")
    assert not plugin.match("https://example.com/d/b4Ds9u")
    assert content_id(URL) == "b4Ds9u"


async def test_no_token_needs_account() -> None:
    replay = Replay()
    plugin = GofilePlugin(replay.ctx())
    with pytest.raises(AuthRequired, match="premium"):
        await plugin.resolve(URL)
    assert replay.requests == []  # never hangs or hammers the API without a token


async def test_guest_token_is_not_premium() -> None:
    replay = Replay(
        [("GET", r"/contents/b4Ds9u", Fixture("gofile", "contents_not_premium.json", status=401))]
    )
    plugin = GofilePlugin(replay.ctx(creds={"token": secrets.token_hex(16)}))
    with pytest.raises(AuthRequired, match="premium"):
        await plugin.resolve(URL)


def _folder(token: str):  # type: ignore[no-untyped-def]
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.headers["authorization"] == f"Bearer {token}"
        if request.url.path.endswith("/contents/b4Ds9u"):
            data = {
                "type": "folder",
                "name": "root",
                "children": {
                    "a": {
                        "type": "file",
                        "name": "Movie.part1.rar",
                        "size": len(DATA_A),
                        "md5": "ab" * 16,
                        "link": "https://store1.gofile.io/download/web/a/Movie.part1.rar",
                    },
                    "s": {"type": "folder", "name": "Extras", "id": "sub1"},
                },
            }
        elif request.url.path.endswith("/contents/sub1"):
            data = {
                "type": "folder",
                "name": "Extras",
                "children": {
                    "b": {
                        "type": "file",
                        "name": "sample.mkv",
                        "size": len(DATA_B),
                        "link": "https://store1.gofile.io/download/web/b/sample.mkv",
                    }
                },
            }
        else:
            return httpx.Response(404, json={"status": "error-notFound", "data": {}}, request=request)
        return httpx.Response(200, json={"status": "ok", "data": data}, request=request)

    return handler


async def test_token_lists_folder_and_downloads(tmp_path: Path) -> None:
    token = secrets.token_hex(16)

    def blob(request: httpx.Request) -> httpx.Response:
        assert f"accountToken={token}" in request.headers["cookie"]
        return bytes_response(request, DATA_A if "part1" in request.url.path else DATA_B)

    replay = Replay([("GET", r"api\.gofile\.io/contents/", _folder(token)), ("GET", r"store1\.gofile", blob)])
    plugin = GofilePlugin(replay.ctx(creds={"token": token}))
    files = await plugin.resolve(URL)
    assert [(f.rel_path, f.name, f.size) for f in files] == [
        ("", "Movie.part1.rar", len(DATA_A)),
        ("Extras", "sample.mkv", len(DATA_B)),
    ]
    assert files[0].hash_type == "md5"
    await collect(plugin, files[1], tmp_path / "s.part")
    assert (tmp_path / "s.part").read_bytes() == DATA_B
    (tmp_path / "a.part").write_bytes(DATA_A[:100])
    await collect(plugin, files[0], tmp_path / "a.part", offset=100)
    assert (tmp_path / "a.part").read_bytes() == DATA_A


async def test_not_found() -> None:
    token = secrets.token_hex(16)
    replay = Replay([("GET", r"/contents/", _folder(token))])
    plugin = GofilePlugin(replay.ctx(creds={"token": token}))
    with pytest.raises(Offline):
        await plugin.resolve("https://gofile.io/d/nothere")


async def test_bad_link() -> None:
    plugin = GofilePlugin(Replay().ctx(creds={"token": secrets.token_hex(16)}))
    with pytest.raises(Unsupported):
        await plugin.resolve("https://gofile.io/")
